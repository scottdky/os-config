#!/usr/bin/env python3
"""Apply custom_files.files and named file operations declared in configuration."""
import sys
from pathlib import Path
from typing import Any

# Ensure project root is in sys.path
sys.path.append(str(Path(__file__).resolve().parents[1])) # PROJECT_ROOT

from lib.config import ConfigSnapshot, ConfigSource
from lib.managers import BaseManager
from lib.operations import OperationBase, OperationLogRecord, OperationPipeline


class CustomFilesOperation(OperationBase):
    """Write one file list, using optional source-directory and plugin metadata.

    With no arguments this remains the existing custom_files.files operation.
    Other module/name pairs select that section's file_operations[name] list.
    """

    usesTargetUser = True
    FILES = 'files'
    REQUIRED_CONFIGS = {}

    def __init__(self, moduleName: str = 'custom_files', name: str = FILES, *,
                 sourceBase: Path | None = None, pluginName: str | None = None) -> None:
        super().__init__(moduleName, name, self.REQUIRED_CONFIGS)
        self.sourceBase = sourceBase
        if pluginName is not None:
            self.pluginName = pluginName

    def prompt_missing_values(self, mgr: BaseManager, configsToPrompt: dict[str, Any],
                              allConfigs: dict[str, Any]) -> dict[str, Any]:
        return {}

    def files_from_config(self, configs: dict[str, Any]) -> Any:
        """Read the legacy file list or this operation's named list."""
        if (self.moduleName, self.name) == ('custom_files', self.FILES):
            return configs.get(self.FILES, [])
        return configs.get('file_operations', {}).get(self.name, [])

    def apply(self, mgr: BaseManager, configs: dict[str, Any]) -> OperationLogRecord:
        """Apply only this operation's files and report per-file errors.

        Args:
            mgr: Target manager, including SSH or an offline image/card.
            configs: Settings already resolved from the shared config snapshot.

        Returns:
            OperationLogRecord: Whether files changed and any errors encountered.
        """
        changed = False
        errors: list[str] = []
        files = self.files_from_config(configs)
        if not isinstance(files, list):
            return OperationLogRecord(self.name, False, None, 'Failed',
                                      [f'Invalid files format. Expected list, got {type(files).__name__}'])
        if not files:
            return OperationLogRecord(self.name, False, None, 'No files configured', [])

        for cfg in files:
            if not isinstance(cfg, dict) or not cfg.get('target'):
                errors.append("Skipping file entry missing 'target' attribute.")
                continue
            target = cfg['target']
            action = cfg.get('action', 'replace')
            try:
                if action not in ('replace', 'append', 'block'):
                    raise ValueError("Invalid action: use 'replace', 'append' or 'block'.")
                if action == 'block' and not cfg.get('block_id'):
                    raise ValueError("The block action requires a non-empty 'block_id'.")
                if action != 'block' and 'block_id' in cfg:
                    raise ValueError("'block_id' requires action: block.")
                source = cfg.get('local_source')
                if source is not None and 'content' in cfg:
                    raise ValueError("Provide either 'content' or 'local_source', not both.")
                if source is not None:
                    sourcePath = Path(source)
                    if self.sourceBase is not None:
                        sourcePath = self.sourceBase / sourcePath
                    content = sourcePath.read_text(encoding='utf-8')
                else:
                    content = cfg.get('content')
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
                    parentOwner=targetUser, blockId=cfg.get('block_id'),
                )
                if cfg.get('enable_service') and path.suffix == '.service':
                    if not mgr.systemd_is_enabled(path.name, sudo=True):
                        if not mgr.systemd_enable(path.name, servicePath=str(path), sudo=True):
                            raise RuntimeError(f'Could not enable service {path.name}.')
                        changed = True
            except Exception as exc:
                errors.append(f"Could not {action} '{target}': {exc}")

        state = f'Completed with {len(errors)} errors.' if errors else 'Processed files list.'
        return OperationLogRecord(self.name, changed, None, state, errors)


def configured_file_operations(configSnapshot: ConfigSnapshot) -> list[CustomFilesOperation]:
    """Create named file operations from the already loaded configuration.

    A section's first file_operations declaration determines its source directory
    and plugin owner. Later overrides, including newly added names, retain these.

    Args:
        configSnapshot: Shared settings, including original source locations.

    Returns:
        list[CustomFilesOperation]: Instances ready for the operation registry.
    """
    origins: dict[str, ConfigSource] = {}
    for source in configSnapshot.sources:
        for moduleName, section in source.values.items():
            if moduleName == 'orchestrations' or not isinstance(section, dict) or 'file_operations' not in section:
                continue
            if not isinstance(moduleName, str) or not moduleName.strip():
                raise ValueError('File-operation section names must be non-empty strings.')
            origins.setdefault(moduleName, source)

    operations = []
    for moduleName, origin in origins.items():
        section = configSnapshot.get_section(moduleName)
        if 'file_operations' not in section:
            continue
        filesByName = section['file_operations']
        if not isinstance(filesByName, dict):
            raise ValueError(f'{moduleName}.file_operations must be a mapping of names to file lists.')
        sourceBase = Path(origin.path).parent
        if origin.pluginPath is not None:
            sourceBase = Path(origin.pluginPath)
        elif origin.pluginName is not None:
            sourceBase = next(parent for parent in Path(origin.path).parents
                              if parent.name == origin.pluginName and parent.parent.name == 'plugins')
        for name, files in filesByName.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f'{moduleName}.file_operations names must be non-empty strings.')
            if not isinstance(files, list):
                raise ValueError(f'{moduleName}.file_operations.{name} must be a list of files; use [] for no files.')
            operations.append(CustomFilesOperation(moduleName, name, sourceBase=sourceBase, pluginName=origin.pluginName))
    return operations


if __name__ == '__main__':
    pipeline = OperationPipeline([CustomFilesOperation()])
    pipeline.run_cli('Inject custom configuration files')
