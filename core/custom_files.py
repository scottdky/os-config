#!/usr/bin/env python3
"""Manage injection of custom configuration files into the system.

Allows providing raw configuration files dynamically from config.yaml directly
into the image. Bypasses standard CLI required_configs logic.

Usage: Configure the 'custom_files.files' list in config.yaml.
"""
import sys
from pathlib import Path
from typing import Any

# Ensure project root is in sys.path
sys.path.append(str(Path(__file__).resolve().parents[1])) # PROJECT_ROOT

from lib.managers import BaseManager
from lib.operations import OperationBase, OperationLogRecord, OperationPipeline


class CustomFilesOperation(OperationBase):
    usesTargetUser = True
    FILES = 'files'
    REQUIRED_CONFIGS = {}

    def __init__(self) -> None:
        super().__init__(moduleName='custom_files', name=self.FILES, requiredConfigs=self.REQUIRED_CONFIGS)

    def prompt_missing_values(self, mgr: BaseManager, configsToPrompt: dict[str, Any], allConfigs: dict[str, Any]) -> dict[str, Any]:
        return {}

    def apply(self, mgr: BaseManager, configs: dict[str, Any]) -> OperationLogRecord:
        changed = False
        errors: list[str] = []
        files = configs.get(self.FILES, [])

        if not files:
            return OperationLogRecord(self.FILES, False, None, "No custom files configured", [])

        if not isinstance(files, list):
            errors.append(f"Invalid custom files format. Expected list, got {type(files).__name__}")
            return OperationLogRecord(self.FILES, False, None, "Failed", errors)

        for cfg in files:
            if not isinstance(cfg, dict) or not cfg.get('target'):
                errors.append("Skipping file entry missing 'target' attribute.")
                continue
            target = cfg['target']
            action = cfg.get('action', 'replace')
            if action not in ('replace', 'append'):
                errors.append(f"Invalid action for '{target}': use 'replace' or 'append'.")
                continue
            try:
                source = cfg.get('local_source')
                if source is not None and 'content' in cfg:
                    raise ValueError("Provide either 'content' or 'local_source', not both.")
                content = Path(source).read_text(encoding='utf-8') if source is not None else cfg.get('content')
                if not isinstance(content, str):
                    raise ValueError("Provide text in 'content' or a text file in 'local_source'.")
                userName = cfg.get('user', configs.get('user'))
                targetUser = None
                if str(target).startswith('~') or userName is not None or not mgr.is_os_image():
                    targetUser = mgr.resolve_user(userName)
                path = mgr.target_path(target, targetUser)
                defaultOwner = targetUser if targetUser and path.is_relative_to(targetUser.home) else None
                changed |= mgr.write_managed_file(
                    path, content, owner=cfg.get('owner', defaultOwner), group=cfg.get('group'),
                    mode=cfg.get('mode'), executable=cfg.get('executable', False), append=action == 'append',
                    parentOwner=targetUser,
                )
                if cfg.get('enable_service') and path.suffix == '.service':
                    if not mgr.systemd_is_enabled(path.name, sudo=True):
                        if not mgr.systemd_enable(path.name, servicePath=str(path), sudo=True):
                            raise RuntimeError(f'Could not enable service {path.name}.')
                        changed = True
            except Exception as e:
                errors.append(f"Could not {action} '{target}': {e}")

        state = "Processed custom files list."
        if errors:
            state = f"Completed with {len(errors)} warnings."

        return OperationLogRecord(self.FILES, changed, None, state, errors)


if __name__ == '__main__':
    pipeline = OperationPipeline([CustomFilesOperation()])
    pipeline.run_cli('Inject custom configuration files')
