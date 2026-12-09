"""Partition management operation for the OS Config pipeline.

This operation allows expanding the raw disk image, resizing existing partitions
(if they are the trailing partition), and creating new formatted partitions to
distribute custom file layouts like /home or /data.
"""

import sys
from pathlib import Path
from typing import Any

# Ensure project root is in sys.path
sys.path.append(str(Path(__file__).resolve().parents[1])) # PROJECT_ROOT

from lib.operations import OperationBase, OperationLogRecord
from lib.managers.base import BaseManager
from lib.config import load_config
from lib.fstab import Fstab, FstabLine
from core.deployment import prepare_deployment, install_expansion_service
from lib.partition_utils import (
    expand_image_file,
    expand_partition,
    add_partition,
    resolve_partition_num,
    get_last_partition,
    get_partitions,
    find_partition_device,
    copy_partition_contents,
    mount_data_partitions,
    is_last_partition,
    check_partition_exists
)

class PartitionOperation(OperationBase):
    """Modify disk topology and partition limits."""

    def __init__(self) -> None:
        super().__init__(
            moduleName="core",
            name="partition",
            requiredConfigs={}
        )

    def gather_config(self, mgr: BaseManager) -> dict[str, Any]:
        """Load partition settings from the merged YAML configuration."""
        return load_config('partition')

    def prompt_missing_values(self, mgr: BaseManager, configsToPrompt: dict[str, Any], allConfigs: dict[str, Any]) -> dict[str, Any]:
        """Prompt for any missing config values."""
        return configsToPrompt

    def is_manager_compatible(self, mgr: BaseManager) -> tuple[bool, str]:
        if not mgr.is_os_image():
            return False, "Partition operations are only supported on unmounted Image/SD blocks."
        return True, ""

    def apply(self, mgr: BaseManager, configs: dict[str, Any]) -> OperationLogRecord | bool:
        # Preparation must not consume the card's remaining capacity.
        for partition in configs.get('add_partitions', []):
            if partition.get('size_mb', 0) <= 0:
                raise ValueError('Each new partition requires a positive size_mb for preparation.')
        for partition in configs.get('resize_partitions', []):
            if partition.get('size_mb', 0) < 0:
                raise ValueError('Preparation resize size_mb must be zero or positive.')
            if 'target_size_mb' in partition:
                if 'size_mb' in partition:
                    raise ValueError('Use either size_mb or target_size_mb for a resize, not both.')
                if partition['target_size_mb'] <= 0:
                    raise ValueError('Preparation target_size_mb must be positive.')

        logs = []

        # -----------------------------------------------------
        # PHASE 0: Resolve Identifiers
        # -----------------------------------------------------
        # We must figure out what partition numbers map to "mount: /", "label: data"
        # BEFORE we unmount the system!
        resolved_resizes = []
        for p in configs.get('resize_partitions', []):
            try:
                part_num = resolve_partition_num(mgr, p)
                resolved_resizes.append({
                    "num": part_num,
                    "size_mb": p.get('size_mb', 0),
                    "target_size_mb": p.get('target_size_mb'),
                })
            except Exception as e:
                raise RuntimeError(f"Could not resolve resize for {p}: {e}") from e

        for p in resolved_resizes:
            if p['target_size_mb'] is not None and not is_last_partition(mgr, p['num']):
                raise ValueError(
                    f"Cannot resize partition {p['num']}: other partitions follow it. "
                    "Resize root on a fresh image before creating /home and /data."
                )

        changed = prepare_deployment(mgr)

        # -----------------------------------------------------
        # PHASE 1: Disk Geometry (Unmounted)
        # -----------------------------------------------------
        new_partitions = []
        with mgr.temporarily_unmounted():
            # 1. Expand the raw .img file
            expand_amount = configs.get('image_expand_mb', 0)
            if expand_amount > 0 and hasattr(mgr, 'imagePath'):
                expand_image_file(mgr, expand_amount)
                changed = True
                logs.append(f"Expanded image file by {expand_amount}MB")

            # 2. Resize Existing Partitions
            for res_p in resolved_resizes:
                part_num = res_p["num"]
                target_size = res_p["target_size_mb"]
                if target_size is None and res_p["size_mb"] == 0:
                    print(f"Keeping partition {part_num} at its preparation size; full expansion is reserved for deployment.")
                    continue

                if not is_last_partition(mgr, part_num):
                    logs.append(f"Ignored resize: partition {part_num} is not the last partition.")
                    continue

                try:
                    if target_size is not None:
                        resized = expand_partition(mgr, part_num, target_size_mb=target_size)
                        if not resized:
                            logs.append(f"Partition {part_num} is already {target_size}MB.")
                            continue
                        description = f'to {target_size}MB'
                    else:
                        expand_partition(mgr, part_num, size_mb=res_p["size_mb"])
                        description = f"by {res_p['size_mb']}MB"
                    changed = True
                    logs.append(f"Resized partition {part_num} {description}")
                except Exception as e:
                    raise RuntimeError(f"Error resizing partition {part_num}: {e}") from e

            # 3. Add New Partitions
            for p in configs.get('add_partitions', []):
                label = p.get('label')
                if not label:
                    raise ValueError('Each new partition requires a label.')

                if check_partition_exists(mgr, label):
                    logs.append(f"Create skipped: partition '{label}' already exists.")
                    continue

                try:
                    size_mb = p.get('size_mb', 0)
                    fs = p.get('fs', 'ext4')

                    add_partition(mgr, label, size_mb=size_mb, fs=fs)

                    new_partitions.append({
                        "label": label,
                        "fs": fs,
                        "copy_source": p.get('copy_source')
                    })
                    changed = True
                    logs.append(f"Created partition '{label}' ({size_mb}MB, {fs})")
                except Exception as e:
                    raise RuntimeError(f"Error creating partition {label}: {e}") from e

            # Select only after every requested partition has been created.
            targetPartitionNum, targetPartition = get_last_partition(mgr)
            if targetPartition.get('fstype') != 'ext4':
                raise ValueError('The final partition must use ext4 for deployment expansion.')

        # -----------------------------------------------------
        # PHASE 2: Filesystem Integration (Remounted)
        # -----------------------------------------------------
        if not new_partitions:
            changed |= install_expansion_service(mgr, targetPartitionNum)
            return OperationLogRecord(self.name, changed, currentState='\n'.join(logs))

        fstab = Fstab()
        fstab.load(mgr)
        # Remounting can assign a different loop number from partition creation.
        partitions = get_partitions(mgr)

        for p in new_partitions:
            label = p["label"]

            # Step A: Data copying for special locations (like /home)
            if p["copy_source"]:
                devicePath = find_partition_device(partitions, f'LABEL={label}')
                copy_partition_contents(mgr, devicePath, label, p['copy_source'])

            # Step B: Register in /etc/fstab
            # Ensure it's not already in fstab from a previous broken run
            device_str = f"LABEL={label}"
            if not any(l.parts and l.parts.get('device') == device_str for l in fstab.lines):
                new_line = f"LABEL={label}\t/{label}\t{p['fs']}\tdefaults,noatime\t0\t2"
                fstab.lines.append(FstabLine(new_line))

        fstab.save(mgr)
        mount_data_partitions(mgr)
        changed |= install_expansion_service(mgr, targetPartitionNum)

        return OperationLogRecord(self.name, changed, currentState='\n'.join(logs))


if __name__ == '__main__':
    from lib.operations import OperationPipeline

    pipeline = OperationPipeline([PartitionOperation()])
    pipeline.run_cli("Partition and Filesystem Configuration")
