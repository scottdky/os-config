"""
Utility functions for partition and filesystem management.
Requires `run_local()` available on the provided manager instance for host-side commands.
"""

import json
import logging
import os
import re
import shlex
from contextlib import contextmanager
from typing import Any, Generator

from lib.managers.image import BaseImageManager, ImageFileManager, SDCardManager
from lib.fstab import Fstab

logger = logging.getLogger(__name__)

def _run_local(mgr: BaseImageManager, command: str, allowedCodes: tuple[int, ...] = (0,)) -> str:
    """Run a host-side partition command, stopping on an unsuccessful exit status."""
    result = mgr.run_local(command, sudo=True)
    if result.returnCode not in allowedCodes:
        raise RuntimeError(f'{command} failed: {result.stderr}')
    return result.stdout.strip()


def partition_device_path(device: str, partitionNumber: int) -> str:
    """Build a partition path for loop, MMC, NVMe, or USB/SATA disks."""
    separator = 'p' if device[-1].isdigit() else ''
    return f'{device}{separator}{partitionNumber}'

def _get_target_path(mgr: BaseImageManager) -> str:
    if isinstance(mgr, ImageFileManager):
        return mgr.imagePath
    elif isinstance(mgr, SDCardManager):
        return mgr.devicePath
    else:
        raise ValueError("Provided manager must be an ImageFileManager or SDCardManager")

@contextmanager
def target_block_device(mgr: BaseImageManager) -> Generator[str, None, None]:
    targetPath = _get_target_path(mgr)
    
    if isinstance(mgr, SDCardManager):
        yield targetPath
        return

    # Reuse the image's mounted loop device. A temporary loop device's names
    # cease to be usable when that device is detached.
    mountedRoot = mgr.run_local(
        f'findmnt -n -o SOURCE --mountpoint {shlex.quote(mgr.mountPath)}', sudo=True,
    )
    if mountedRoot.returnCode == 0:
        diskName = _run_local(mgr, f'lsblk -n -o PKNAME {shlex.quote(mountedRoot.stdout.strip())}')
        if not diskName:
            raise RuntimeError('Could not determine the mounted image disk.')
        yield f'/dev/{diskName}'
        return
        
    res = mgr.run_local(f"losetup -P -f --show {shlex.quote(targetPath)}", sudo=True)
    if res.returnCode != 0:
        raise RuntimeError(f"Failed to attach image to loop device: {res.stderr}")
    
    loop_dev = res.stdout.strip()
    try:
        yield loop_dev
    finally:
        mgr.run_local(f"losetup -d {loop_dev}", sudo=True)

def _align_up(value: int, alignment: int = 1024 * 1024) -> int:
    return (value + alignment - 1) // alignment * alignment


def _read_partition_table(mgr: BaseImageManager, path: str) -> dict[str, Any]:
    """Read exact byte boundaries; end is the first byte after a partition."""
    output = _run_local(mgr, f'parted -sm {shlex.quote(path)} unit B print')
    rows = [line.rstrip(';').split(':') for line in output.splitlines() if line and line != 'BYT;']
    disk = rows[0]
    partitions = {
        int(row[0]): {'start': int(row[1].removesuffix('B')), 'end': int(row[2].removesuffix('B')) + 1}
        for row in rows[1:] if row[0].isdigit()
    }
    if not partitions:
        raise RuntimeError(f'No partitions found on {path}.')
    return {'size': int(disk[1].removesuffix('B')), 'sector_size': int(disk[3]), 'partitions': partitions}


def plan_partition_size(mgr: BaseImageManager, resizes: list[dict], additions: list[dict]) -> tuple[int, set[int]]:
    """Calculate required capacity and resizes already satisfied, before changes.

    Additions must contain only partitions that do not already exist. Partition
    sizes use decimal MB, rounded up to sectors; new starts align to 1 MiB.
    """
    if not resizes and not additions:
        return 0, set()
    table = _read_partition_table(mgr, _get_target_path(mgr))
    partitions = {number: dict(partition) for number, partition in table['partitions'].items()}
    last = max(partitions, key=lambda number: partitions[number]['end'])
    unchanged = set()
    for resize in resizes:
        number = resize['num']
        partition = partitions[number]
        current_size = partition['end'] - partition['start']
        target_mb = resize.get('target_size_mb')
        requested = int(target_mb * 1_000_000) if target_mb is not None else current_size + int(resize.get('size_mb', 0) * 1_000_000)
        requested = _align_up(requested, table['sector_size'])
        if requested < current_size:
            raise ValueError('Shrinking partitions is not supported; target_size_mb must be at least the current size.')
        if requested == current_size:
            unchanged.add(number)
            continue
        if number != last:
            raise ValueError(
                f'Cannot resize partition {number}: other partitions follow it. '
                'Resize root on a fresh image before creating /home and /data.'
            )
        partition['end'] = partition['start'] + requested

    end = partitions[last]['end']
    for partition in additions:
        end = _align_up(end) + _align_up(int(partition['size_mb'] * 1_000_000), table['sector_size'])
    required_size = _align_up(end) if additions or len(unchanged) < len(resizes) else end
    if isinstance(mgr, SDCardManager) and required_size > table['size']:
        raise ValueError(
            f'SD card is too small for the requested layout: need {required_size:,} bytes, '
            f'have {table["size"]:,} bytes.'
        )
    return required_size, unchanged


def ensure_image_size(mgr: BaseImageManager, required_size: int) -> int:
    """Grow an image to the required byte size; never shrink or resize a card."""
    if not isinstance(mgr, ImageFileManager) or required_size == 0:
        return 0
    current_size = os.path.getsize(mgr.imagePath)
    if current_size >= required_size:
        return 0
    _run_local(mgr, f'truncate -s {required_size} {shlex.quote(mgr.imagePath)}')
    return required_size - current_size

def get_partitions(mgr: BaseImageManager) -> list[dict[str, Any]]:
    with target_block_device(mgr) as device:
        # A newly attached loop device needs udev to populate filesystem metadata.
        res = mgr.run_local('udevadm settle', sudo=True)
        if res.returnCode != 0:
            raise RuntimeError(f'Failed to wait for partition metadata: {res.stderr}')
        cmd = f"lsblk -J -b -o NAME,SIZE,FSTYPE,LABEL,UUID,PARTUUID,PARTLABEL,TYPE,MOUNTPOINT {shlex.quote(device)}"
        res = mgr.run_local(cmd, sudo=True)
        if res.returnCode != 0:
            raise RuntimeError(f"Failed to read partition info: {res.stderr}")
        
        data = json.loads(res.stdout)
        if "blockdevices" in data and len(data["blockdevices"]) > 0:
            dev_info = data["blockdevices"][0]
            if "children" in dev_info:
                return dev_info["children"]
        return []

def resolve_partition_num(mgr: BaseImageManager, identifier: dict) -> int:
    """Resolve partition number directly from identifier dict using 'partition_num', 'label' or 'mount'."""
    if 'partition_num' in identifier:
        return int(identifier['partition_num'])
        
    if 'mount' in identifier:
        mountpoint = identifier['mount']
        targetMount = f"{mgr.mountPath}/{mountpoint.lstrip('/')}"
        res = mgr.run_local(f'findmnt -n -o SOURCE --mountpoint {shlex.quote(targetMount)}', sudo=True)
        if res.returnCode == 0 and res.stdout.strip():
            src_dev = res.stdout.strip()
            match = re.search(r'p?(\d+)$', src_dev)
            if match:
                return int(match.group(1))

    if 'label' in identifier:
        lbl = identifier['label']
        for p in get_partitions(mgr):
            if p.get('label') == lbl or p.get('partlabel') == lbl:
                match = re.search(r'p?(\d+)$', p.get('name', ''))
                if match:
                    return int(match.group(1))
                    
    raise ValueError(f"Could not resolve partition for {identifier}")

def get_last_partition(mgr: BaseImageManager) -> tuple[int, dict[str, Any]]:
    """Return the last partition's number and metadata for the supported ordered layout."""
    numberedPartitions = []
    for partition in get_partitions(mgr):
        match = re.search(r'p?(\d+)$', partition.get('name', ''))
        if match:
            numberedPartitions.append((int(match.group(1)), partition))

    if not numberedPartitions:
        raise RuntimeError("No partitions found on the target disk.")

    return max(numberedPartitions, key=lambda entry: entry[0])


def get_last_partition_num(mgr: BaseImageManager) -> int:
    """Return the last partition number for the supported ordered layout."""
    return get_last_partition(mgr)[0]


def is_last_partition(mgr: BaseImageManager, part_num: int) -> bool:
    """Check whether the specified partition is last."""
    return part_num == get_last_partition_num(mgr)

def check_partition_exists(mgr: BaseImageManager, label: str) -> bool:
    for p in get_partitions(mgr):
        if p.get('label') == label or p.get('partlabel') == label:
            return True
    return False

def add_partition(mgr: BaseImageManager, label: str, size_mb: int = 0, fs: str = 'ext4') -> str:
    """Returns the new block device identifier (e.g. dev/loop0p3)"""
    with target_block_device(mgr) as device:
        table = _read_partition_table(mgr, device)
        start = _align_up(max(partition['end'] for partition in table['partitions'].values()))
        if size_mb > 0:
            end = start + _align_up(int(size_mb * 1_000_000), table['sector_size'])
        else:
            end = table['size'] // table['sector_size'] * table['sector_size']
        if end > table['size'] or end <= start:
            raise RuntimeError('Not enough space at the end of the device for the new partition.')

        part_cmd = f"parted -s {shlex.quote(device)} mkpart primary {shlex.quote(fs)} {start}B {end - 1}B"
        _run_local(mgr, part_cmd)
            
        _run_local(mgr, 'udevadm settle')
        
        part_num = max(_read_partition_table(mgr, device)['partitions'])
        partition_path = partition_device_path(device, part_num)

        if fs == 'f2fs':
            _run_local(mgr, f'mkfs.f2fs -f -l {shlex.quote(label)} {shlex.quote(partition_path)}')
        else:
            _run_local(mgr, f'mkfs.ext4 -F -L {shlex.quote(label)} {shlex.quote(partition_path)}')
            
        return partition_path

def expand_partition(mgr: BaseImageManager, partition_number: int, size_mb: int = 0,
                     target_size_mb: int | None = None) -> bool:
    """Grow a partition by an increment or to a total size in decimal MB."""
    if target_size_mb is None and size_mb == 0 and isinstance(mgr, ImageFileManager):
        raise RuntimeError("Full volume expansion is handled by the deployment expansion service.")

    with target_block_device(mgr) as device:
        if target_size_mb is not None or size_mb > 0:
            table = _read_partition_table(mgr, device)
            partition = table['partitions'].get(partition_number)
            if partition is None:
                raise ValueError(f'Partition {partition_number} was not found on {device}.')
            start = partition['start']
            current_size = partition['end'] - start
            requested = int(target_size_mb * 1_000_000) if target_size_mb is not None else current_size + int(size_mb * 1_000_000)
            target_size = _align_up(requested, table['sector_size'])
            if target_size == current_size:
                return False
            if target_size < current_size:
                raise ValueError('Shrinking partitions is not supported; target_size_mb must be at least the current size.')
            new_end = start + target_size - 1
            res = mgr.run_local(f'parted -s {shlex.quote(device)} resizepart {partition_number} {new_end}B', sudo=True)
        else:
            res = mgr.run_local(f"parted -s {device} resizepart {partition_number} 100%", sudo=True)
            
        if res.returnCode != 0:
            raise RuntimeError(f"Failed to expand partition {partition_number}: {res.stderr}")
        
        _run_local(mgr, 'udevadm settle')
        
        partition_path = partition_device_path(device, partition_number)
        
        # e2fsck status 1 means errors were corrected successfully.
        _run_local(mgr, f'e2fsck -p -f {shlex.quote(partition_path)}', allowedCodes=(0, 1))
        res3 = mgr.run_local(f"resize2fs {partition_path}", sudo=True)
        if res3.returnCode != 0:
            raise RuntimeError(f"Failed to resize filesystem on {partition_path}: {res3.stderr}")
        return True


def find_partition_device(partitions: list[dict[str, Any]], source: str) -> str:
    """Resolve an fstab source using only partitions on the selected image/card.

    Args:
        partitions (list): Metadata returned by get_partitions.
        source (str): Device path, LABEL, UUID, or PARTUUID from fstab.

    Returns:
        str: The current host device path.
    """
    for partition in partitions:
        devicePath = f"/dev/{partition['name']}"
        if source == devicePath or any(
            source == f'{tag}={partition.get(field)}'
            for tag, field in (('LABEL', 'label'), ('UUID', 'uuid'), ('PARTUUID', 'partuuid'))
        ):
            return devicePath
    raise ValueError(f'Partition {source} was not found on the selected image/card.')


def mount_data_partitions(mgr: BaseImageManager) -> None:
    """Mount configured home/data partitions for offline edits, using the target fstab.

    Mount commands run on the host. No additional chroot runtime binds are needed.

    Args:
        mgr (BaseImageManager): Open image/card manager with QEMU already configured.
    """
    fstab = Fstab()
    fstab.load(mgr)
    entries = [line.parts for line in fstab.lines if line.parts and line.parts['mount'] in ('/home', '/data')]
    if not entries:
        return
    partitions = get_partitions(mgr)
    for entry in entries:
        devicePath = find_partition_device(partitions, entry['device'])
        mountPath = f"{mgr.mountPath}{entry['mount']}"
        result = mgr.run_local(f'findmnt -n -o SOURCE --mountpoint {shlex.quote(mountPath)}', sudo=True)
        if result.returnCode == 0:
            if result.stdout.strip() != devicePath:
                raise RuntimeError(f'{mountPath} is already mounted from a different partition.')
            continue
        _run_local(mgr, f'mkdir -p {shlex.quote(mountPath)}')
        _run_local(mgr, f'mount -o rw {shlex.quote(devicePath)} {shlex.quote(mountPath)}')


def copy_partition_contents(mgr: BaseImageManager, devicePath: str, label: str, source: str) -> None:
    """Copy target files to a new partition before it covers the original directory.

    Host rsync preserves ownership, hard links, ACLs, and extended attributes.
    A copy failure stops preparation; the temporary mount is always released.

    Args:
        mgr (BaseImageManager): Open target manager.
        devicePath (str): Current host device for the new partition.
        label (str): Partition label, used to name the temporary mount directory.
        source (str): Source directory inside the target OS.
    """
    sourcePath = f"{mgr.mountPath}/{source.lstrip('/')}"
    temporaryPath = f'{mgr.mountPath}/mnt/tmp_migrate_{label}'
    _run_local(mgr, f'mkdir -p {shlex.quote(temporaryPath)}')
    _run_local(mgr, f'mount {shlex.quote(devicePath)} {shlex.quote(temporaryPath)}')
    try:
        _run_local(mgr, f'rsync -aHAX --numeric-ids {shlex.quote(sourcePath + "/")} {shlex.quote(temporaryPath + "/")}')
    finally:
        _run_local(mgr, f'umount {shlex.quote(temporaryPath)}')
    _run_local(mgr, f'rmdir {shlex.quote(temporaryPath)}')
