"""Shared configuration-driven text-file operations for core and plugins."""

from pathlib import Path
from typing import Any

from lib.managers import BaseManager
from lib.operations import OperationBase, OperationLogRecord


class FileListOperation(OperationBase):
    """Apply a configured list of files using the target account and managed writer.

    Subclasses can override files_from_config to select their own list. Relative
    local sources use sourceBase when provided, or the installer's working directory.
    """

    usesTargetUser = True

    def __init__(self, moduleName: str, name: str, sourceBase: Path | None = None) -> None:
        super().__init__(moduleName, name, {})
        self.sourceBase = sourceBase

    def prompt_missing_values(self, mgr: BaseManager, configsToPrompt: dict[str, Any],
                              allConfigs: dict[str, Any]) -> dict[str, Any]:
        return {}

    def files_from_config(self, configs: dict[str, Any]) -> Any:
        """Select the file entries; subclasses may store lists under operation names."""
        return configs.get('files', [])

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
