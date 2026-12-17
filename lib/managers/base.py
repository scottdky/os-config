"""Base manager abstractions and shared host-side helpers."""

import os
import re
import shlex
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import Any

from lib.managed_block import replace_managed_block
from .util import get_single_selection

DEFAULT_MOUNT_PATH = '/tmp/os_image'

@dataclass(frozen=True)
class TargetUser:
    """An account resolved on the target, never on the installer computer."""
    name: str
    uid: int
    gid: int
    home: PurePosixPath


@dataclass(frozen=True)
class FileMetadata:
    """Numeric ownership and permission bits read from a target path."""
    uid: int
    gid: int
    mode: int

@dataclass
class CommandResult:
    """Normalized command execution result.

    Additional info (multi-line): this wraps command output in a stable
    project-local shape while preserving backward compatibility for existing
    tuple-unpacking code paths.
    """
    stdout: str
    stderr: str
    returnCode: int

    def __iter__(self):
        """Allow tuple-style unpacking: stdout, stderr, code = result."""
        yield self.stdout
        yield self.stderr
        yield self.returnCode


class CommandExecutionError(RuntimeError):
    """Raised when a command returns a non-zero exit status.

    Args:
        command (str): Command that was executed.
        sudo (bool): Whether command executed with elevated privileges.
        commandResult (CommandResult): Result payload from command execution.
        errorPrefix (str | None): Optional context prefix for the message.
    """

    def __init__(self, command: str, sudo: bool, commandResult: CommandResult, errorPrefix: str | None = None) -> None:
        output = '\n'.join(part.strip() for part in (commandResult.stderr, commandResult.stdout) if part.strip())
        prefix = f'{errorPrefix}: ' if errorPrefix else ''
        message = (
            f"{prefix}Command failed (code={commandResult.returnCode}, sudo={sudo}): {command}"
            f"\n{output or 'No output was produced.'}"
        )
        super().__init__(message)
        self.command = command
        self.sudo = sudo
        self.commandResult = commandResult


class BaseManager:
    """Base class defining the common interface for all managers"""

    def __init__(self, allowInteractiveSudo: bool = True) -> None:
        """Initialize shared manager state.

        Args:
            allowInteractiveSudo (bool): Default policy for whether local sudo
                validation may prompt interactively via ``sudo -v``.
        """
        self.allowInteractiveSudo = allowInteractiveSudo
        self._operationLogs: list[Any] = []
        self._backed_up_files: set[str] = set()
        self._selectedImageUser: str | None = None

    def resolve_user(self, userName: str | None = None) -> TargetUser:
        """Read an account's IDs and home from the target at execution time.

        Args:
            userName: Explicit target account. None uses the login account on
                live targets, or prompts for an account on an offline image.

        Returns:
            TargetUser: Fresh account information, including its primary GID.
        """
        if userName is None:
            if self.is_os_image():
                if self._selectedImageUser is not None:
                    probe = self.run(f'getent passwd {shlex.quote(self._selectedImageUser)}')
                    if probe.returnCode == 0:
                        return self._parse_user(probe.stdout.strip())
                    self._selectedImageUser = None
                if self._selectedImageUser is None:
                    records = self.run_or_raise('getent passwd').stdout.splitlines()
                    users = [self._parse_user(record) for record in records]
                    names = [user.name for user in users if 1000 <= user.uid < 65534]
                    if not names:
                        raise ValueError('No ordinary target accounts found; create an account or set target.user.')
                    selected = get_single_selection(names, 'Select the target account for home-directory setup:')
                    if selected is None:
                        raise ValueError('No target account selected.')
                    self._selectedImageUser = names[selected]
                userName = self._selectedImageUser
            else:
                userName = self.run_or_raise('id -un').stdout.strip()
        self._validate_account_name(userName)
        result = self.run_or_raise(f'getent passwd {shlex.quote(userName)}',
                                   errorPrefix=f'Could not find target user {userName}')
        return self._parse_user(result.stdout.strip())

    @staticmethod
    def _validate_account_name(name: str) -> None:
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*\$?', name):
            raise ValueError(f'Expected a target account/group name, got {name!r}.')

    @staticmethod
    def _parse_user(record: str) -> TargetUser:
        fields = record.split(':')
        if len(fields) != 7 or not fields[2].isdigit() or not fields[3].isdigit() or not fields[5].startswith('/'):
            raise ValueError(f'Invalid target account record: {record!r}')
        return TargetUser(fields[0], int(fields[2]), int(fields[3]), PurePosixPath(fields[5]))

    def resolve_group(self, groupName: str) -> int:
        """Look up a named group's numeric ID on the target."""
        self._validate_account_name(groupName)
        result = self.run_or_raise(f'getent group {shlex.quote(groupName)}',
                                   errorPrefix=f'Could not find target group {groupName}')
        fields = result.stdout.strip().split(':')
        if len(fields) != 4 or not fields[2].isdigit():
            raise ValueError(f'Invalid target group record for {groupName}.')
        return int(fields[2])

    def ensure_user_group(self, user: TargetUser, groupName: str) -> bool:
        """Add a target account to a supplementary group only when needed."""
        self._validate_account_name(groupName)
        userName = shlex.quote(user.name)
        groups = self.run_or_raise(f'id -Gn {userName}').stdout.split()
        if groupName in groups:
            return False
        self.run_or_raise(f'usermod -aG {shlex.quote(groupName)} {userName}', sudo=True)
        return True

    @staticmethod
    def target_path(path: str | PurePosixPath, user: TargetUser | None = None) -> PurePosixPath:
        """Expand ~/ using the selected target account and require an absolute path."""
        value = str(path)
        if value == '~' or value.startswith('~/'):
            if user is None:
                raise ValueError('A target account is required to expand ~/ paths.')
            value = str(user.home / value[2:].lstrip('/')) if value != '~' else str(user.home)
        result = PurePosixPath(value)
        if not result.is_absolute() or '..' in result.parts:
            raise ValueError(f'Use an absolute target path or ~/ path without ..: {path!r}')
        return result

    def file_metadata(self, path: str | PurePosixPath) -> FileMetadata | None:
        """Read target ownership and mode, or return None when the path is absent."""
        path = str(self.target_path(path))
        quotedPath = shlex.quote(path)
        command = f"stat -Lc '%u %g %a' -- {quotedPath}"
        result = self.run(command, sudo=True)
        if result.returnCode != 0:
            # Host/SFTP existence checks cannot see inside another UID's 0700
            # home. Distinguish a missing target path from a failed stat there.
            absent = self.run(f'test ! -e {quotedPath} && test ! -L {quotedPath}', sudo=True)
            if absent.returnCode == 0:
                return None
            raise CommandExecutionError(command, True, result)
        uid, gid, mode = result.stdout.split()
        return FileMetadata(int(uid), int(gid), int(mode, 8))

    @staticmethod
    def _parse_mode(mode: str | None) -> int | None:
        if mode is None:
            return None
        if not isinstance(mode, str) or not re.fullmatch(r'[0-7]{3,4}', mode):
            raise ValueError('Use a quoted octal mode such as "0644".')
        return int(mode, 8)

    def _set_metadata(self, path: PurePosixPath, desired: FileMetadata) -> bool:
        current = self.file_metadata(path)
        if current is None:
            raise FileNotFoundError(f'Target path was not created: {path}')
        changed = False
        quotedPath = shlex.quote(str(path))
        if (current.uid, current.gid) != (desired.uid, desired.gid):
            self.run_or_raise(f'chown {desired.uid}:{desired.gid} -- {quotedPath}', sudo=True)
            changed = True
            # chown can clear setuid/setgid; restore the requested mode afterwards.
            current = self.file_metadata(path)
        if current is None or current.mode != desired.mode:
            self.run_or_raise(f'chmod {desired.mode:o} -- {quotedPath}', sudo=True)
            changed = True
        return changed

    def ensure_directory(self, path: str | PurePosixPath, *, owner: TargetUser | None = None,
                         mode: str | None = None, parentOwner: TargetUser | None = None) -> bool:
        """Create directories and set metadata only on explicitly managed paths.

        Args:
            path: Absolute target directory.
            owner: Owner of this directory; None preserves an existing owner.
            mode: Optional quoted octal mode; new directories default to 0755.
            parentOwner: Owner of newly created ancestors inside this account's
                home. Ancestors outside that home are created as root.

        Returns:
            bool: Whether directories or their metadata changed.
        """
        path = self.target_path(path)
        desiredMode = self._parse_mode(mode)
        parentOwner = parentOwner or owner
        previous = self.file_metadata(path)
        if previous is not None:
            self.run_or_raise(f'test -d {shlex.quote(str(path))}', sudo=True)
            desired = FileMetadata(owner.uid if owner else previous.uid, owner.gid if owner else previous.gid,
                                   desiredMode if desiredMode is not None else previous.mode)
            return self._set_metadata(path, desired)
        if path == path.parent:
            raise FileNotFoundError('Target root directory is unavailable.')
        self.ensure_directory(path.parent, parentOwner=parentOwner)
        self.run_or_raise(f'mkdir -- {shlex.quote(str(path))}', sudo=True)
        if owner is None and parentOwner and path.is_relative_to(parentOwner.home):
            owner = parentOwner
        self._set_metadata(path, FileMetadata(owner.uid if owner else 0, owner.gid if owner else 0,
                                             desiredMode if desiredMode is not None else 0o755))
        return True

    def ensure_symlink(self, link: str | PurePosixPath, target: str | PurePosixPath, *, owner: TargetUser) -> bool:
        """Create a target-side symbolic link without replacing existing content.

        Args:
            link: Location of the link, absolute or relative to the user's home with ~/.
            target: Absolute destination, or ~/ path, to store in the link.
            owner: Target account that creates the link.

        Returns:
            bool: True if created; False if the exact requested link already exists.
        """
        link = self.target_path(link, owner)
        target = self.target_path(target, owner)
        quotedLink = shlex.quote(str(link))

        # readlink returns the destination stored in a symbolic link, even a broken one.
        existing = self.run(f'readlink -- {quotedLink}', sudo=True)
        if existing.returnCode == 0 and existing.stdout.rstrip('\n') == str(target):
            return False

        # Both checks must pass: no ordinary file/directory (-e), and no symlink (-L).
        # Checking links separately prevents overwriting a broken link.
        absent = self.run(f'test ! -e {quotedLink} && test ! -L {quotedLink}', sudo=True)
        if absent.returnCode != 0:
            raise ValueError(f'{link} already exists and is not a link to {target}; migrate it first.')

        # Create the parent if needed, then the symbolic link as the target user.
        # -s means symbolic; -T prevents treating an existing directory as a container.
        self.ensure_directory(link.parent, parentOwner=owner)
        self.run_as_user(owner, 'ln', '-sT', '--', target, link)
        return True

    def write_managed_file(self, path: str | PurePosixPath, content: str, *, owner: TargetUser | str | None = None,
                           group: str | None = None, mode: str | None = None, executable: bool = False,
                           append: bool = False, parentOwner: TargetUser | None = None,
                           blockId: str | None = None) -> bool:
        """Write text and ensure target ownership/mode, even when text is unchanged.

        Args:
            path: Absolute target file path.
            content: Replacement text, or a complete block to append.
            owner: Target account or name; None preserves ownership on existing
                files and uses root for new files. An owner supplies its primary GID.
            group: Optional target group name overriding the owner's primary GID.
            mode: Quoted octal permissions; preserve existing mode or use 0644.
            executable: Add all three execute bits to the selected mode.
            append: Use the same complete-block rules as append().
            parentOwner: Selected home account, independent of a file owner override.
            blockId: Replace this marked block instead of the whole file. Cannot
                be combined with append; markers use hash comments.

        Returns:
            bool: Whether content, directories, ownership, or mode changed.
        """
        path = self.target_path(path)
        desiredMode = self._parse_mode(mode)
        if not isinstance(content, str):
            raise ValueError('Managed file content must be text.')
        if append and blockId is not None:
            raise ValueError('Use either append or blockId, not both.')
        if isinstance(owner, str):
            owner = self.resolve_user(owner)
        previous = self.file_metadata(path)
        uid = owner.uid if owner else (previous.uid if previous else 0)
        gid = self.resolve_group(group) if group is not None else (owner.gid if owner else (previous.gid if previous else 0))
        if desiredMode is None:
            desiredMode = previous.mode if previous else 0o644
        desired = FileMetadata(uid, gid, desiredMode | (0o111 if executable else 0))
        quotedPath = shlex.quote(str(path))
        original = self.run_or_raise(f'cat -- {quotedPath}', sudo=True).stdout if previous else None
        updated = self.append_text(original or '', content) if append else content
        if blockId is not None:
            updated = replace_managed_block(original or '', content, blockId)
        changed = self.ensure_directory(path.parent, parentOwner=parentOwner or owner)
        if original != updated:
            self.write_file(str(path), updated, sudo=True)
            if self.run_or_raise(f'cat -- {quotedPath}', sudo=True).stdout != updated:
                raise IOError(f'Could not verify written target file: {path}')
            changed = True
        changed |= self._set_metadata(path, desired)
        return changed

    def install_file(self, source: str | Path, path: str | PurePosixPath, **options: Any) -> bool:
        """Install a local text file using write_managed_file's ownership options."""
        return self.write_managed_file(path, Path(source).read_text(encoding='utf-8'), **options)

    def is_raspi_os(self) -> bool:
        """Check if the target is running Raspberry Pi OS.

        In 32-bit systems os-release will show Raspian, but on 64-bit systems
        every key is Debian, including the URL. Therefore, we check for
        what we really care about: the presence of raspi-config, which is
        unique to Raspberry Pi OS.
        """
        return self.exists('/usr/bin/raspi-config')

    def is_os_image(self) -> bool:
        """Check if the target is an OS image (img file or sdcard)"""
        return False # Default to False; override in relevant manager subclasses

    def get_boot_file_path(self, fname: str) -> str:
        """
        Get the correct path to a Raspberry Pi boot configuration file (e.g., config.txt or cmdline.txt).

        Additional info (multi-line): In Debian Bookworm and later, the boot partition is
        mounted at /boot/firmware. In older versions (like Bullseye), it was at /boot.

        Args:
            fname (str): The filename to search for (e.g., 'config.txt', 'cmdline.txt')

        Returns:
            str: The exact path to the target's active config file.

        Raises:
            FileNotFoundError: If the file cannot be found in known locations.
        """
        if self.exists(f'/boot/firmware/{fname}'):
            return f'/boot/firmware/{fname}'
        if self.exists(f'/boot/{fname}'):
            return f'/boot/{fname}'

        raise FileNotFoundError(f"Could not locate Raspberry Pi {fname} in /boot/firmware or /boot")

    def systemd_unmask(self, serviceName: str, sudo: bool = False) -> bool:
        """Unmask a systemd service.

        Args:
            serviceName (str): Name of the service (e.g. 'hwclock.service').
            sudo (bool): Whether to run as sudo.

        Returns:
            bool: True if the command succeeded.
        """
        res = self.run(f"systemctl unmask {serviceName}", sudo=sudo)
        return res.returnCode == 0

    def systemd_mask(self, serviceName: str, sudo: bool = False) -> bool:
        """Mask a systemd service.

        Args:
            serviceName (str): Name of the service (e.g. 'hwclock.service').
            sudo (bool): Whether to run as sudo.

        Returns:
            bool: True if the command succeeded.
        """
        res = self.run(f"systemctl mask {serviceName}", sudo=sudo)
        return res.returnCode == 0

    def systemd_enable(self, serviceName: str, servicePath: str | None = None, targetName: str = "sysinit.target", now: bool = False, sudo: bool = False) -> bool:
        """Enable a systemd service by name.

        Note: The BaseManager implementation uses systemctl. Subclasses (like offline ImageManager) may override this to use file links directly.

        Args:
            serviceName (str): Name of the service (e.g. 'hwclock.service').
            servicePath (str | None): Absolute target path of the unit file (used by offline overrides).
            targetName (str): Systemd target to hook into. (used by offline overrides).
            now (bool): Whether to pass --now to start the service immediately.
            sudo (bool): Whether to run as sudo.

        Returns:
            bool: True if the command succeeded.
        """
        nowFlag = " --now" if now else ""
        res = self.run(f"systemctl enable{nowFlag} {serviceName}", sudo=sudo)
        return res.returnCode == 0

    def systemd_disable(self, serviceName: str, targetName: str = "sysinit.target", now: bool = False, sudo: bool = False) -> bool:
        """Disable a systemd service by name.

        Args:
            serviceName (str): Name of the service (e.g. 'hwclock.service').
            targetName (str): Systemd target it hooks into. (used by offline overrides).
            now (bool): Whether to pass --now to stop the service immediately.
            sudo (bool): Whether to run as sudo.

        Returns:
            bool: True if the command succeeded.
        """
        nowFlag = " --now" if now else ""
        res = self.run(f"systemctl disable{nowFlag} {serviceName}", sudo=sudo)
        return res.returnCode == 0

    def systemd_is_enabled(self, serviceName: str, sudo: bool = False) -> bool:
        """Check if a systemd service is enabled.

        Args:
            serviceName (str): Name of the service (e.g. 'hwclock.service').
            sudo (bool): Whether to run as sudo.

        Returns:
            bool: True if the service is enabled.
        """
        res = self.run(f"systemctl is-enabled {serviceName}", sudo=sudo)
        return res.returnCode == 0

    def systemd_is_active(self, serviceName: str, sudo: bool = False) -> bool:
        """Check if a systemd service is currently active.

        Args:
            serviceName (str): Name of the service (e.g. 'hwclock.service').
            sudo (bool): Whether to run as sudo.

        Returns:
            bool: True if the service is active.
        """
        res = self.run(f"systemctl is-active {serviceName}", sudo=sudo)
        return res.returnCode == 0

    def is_pkg_installed(self, name: str) -> bool:
        """Check if a Debian package is currently installed."""
        res = self.run(f"dpkg-query -W -f='${{Status}}' {shlex.quote(name)} 2>/dev/null", sudo=False)
        return "install ok installed" in res.stdout

    @contextmanager
    def network_access(self):
        """Provide networking for downloads; running targets already have it."""
        yield

    def install_pkg(self, name: str) -> bool:
        """Installs a Debian package if it is not already installed.

        Args:
            name (str): Name of the package to install.

        Returns:
            bool: True if the package was newly installed, False if it was already present.

        Raises:
            RuntimeError: If the underlying installation command fails.
        """
        if self.is_pkg_installed(name):
            return False
        with self.network_access():
            self.run_or_raise(f"DEBIAN_FRONTEND=noninteractive apt-get install -y {shlex.quote(name)}", sudo=True,
                              errorPrefix=f'Failed to install package {name}')
        return True

    def remove_pkg(self, name: str, purge: bool = False) -> bool:
        """Removes a Debian package if it is currently installed.

        Args:
            name (str): Name of the package to remove.
            purge (bool): Whether to purge configuration files.

        Returns:
            bool: True if the package was removed, False if it was not installed.

        Raises:
            RuntimeError: If the underlying removal command fails.
        """
        if not self.is_pkg_installed(name):
            return False
        purgeFlag = "--purge " if purge else ""
        res = self.run(f"DEBIAN_FRONTEND=noninteractive apt-get remove -y {purgeFlag}{shlex.quote(name)}", sudo=True)
        if res.returnCode != 0:
            raise RuntimeError(f"Failed to remove package {name}: {res.stderr}")
        return True

    def log_operation(self, operationRecord: Any) -> None:
        """Append one operation record to manager-owned operation logs.

        Args:
            operationRecord (object): Structured operation result payload.
        """
        self._operationLogs.append(operationRecord)

    def get_operation_logs(self) -> list[Any]:
        """Return a shallow copy of accumulated operation logs.

        Returns:
            list[object]: Operation records in insertion order.
        """
        return list(self._operationLogs)

    def clear_operation_logs(self) -> None:
        """Clear accumulated operation logs for a fresh pipeline run."""
        self._operationLogs.clear()

    def run(self, command: str, sudo: bool = False) -> CommandResult:
        """Execute a command.

        Additional info (multi-line): concrete subclasses implement this to
        run commands in their respective execution contexts and return the
        standard output, standard error, and exit status.

        Args:
            command (str): Command to execute.
            sudo (bool): Whether to run with elevated privileges, if
                supported by the concrete manager.

        Returns:
            CommandResult: Standardized command output and exit status.
        """
        raise NotImplementedError

    def run_or_raise(self, command: str, sudo: bool = False, errorPrefix: str | None = None) -> CommandResult:
        """Execute a command and raise when the exit status is non-zero.

        Additional info (multi-line): this provides a concise exception-style
        flow for operation code that otherwise repeats return-code checks.

        Args:
            command (str): Command to execute.
            sudo (bool): Whether to run with elevated privileges.
            errorPrefix (str | None): Optional message prefix for raised errors.

        Returns:
            CommandResult: Successful command result.

        Raises:
            CommandExecutionError: Command returned a non-zero exit status.
        """
        commandResult = self.run(command, sudo=sudo)
        if commandResult.returnCode != 0:
            raise CommandExecutionError(command, sudo, commandResult, errorPrefix)
        return commandResult

    def run_as_user(self, user: TargetUser | str, *args: str | PurePosixPath,
                    cwd: str | PurePosixPath | None = None, env: dict[str, str] | None = None,
                    check: bool = True) -> CommandResult:
        """Execute command arguments as an account on the target.

        Calls the concrete manager's run method, so account switching happens
        inside SSH or the image/SD-card chroot, never on the preparation host.

        Args:
            user: Resolved target account, or a name to resolve on the target.
            args: Program and separate arguments; shell syntax is treated literally.
            cwd: Optional absolute target directory or ~/ path.
            env: Optional environment values overriding the default HOME and PATH.
            check: Raise CommandExecutionError on failure; False returns the result.

        Returns:
            CommandResult: Output and exit status from the target command.
        """
        # Resolve names using the target account database, not the host's users.
        if isinstance(user, str):
            user = self.resolve_user(user)
        if not args:
            raise ValueError('run_as_user requires a program and optional arguments.')

        # Quote individual arguments and change directory inside the target shell.
        command = shlex.join(str(arg) for arg in args)
        if cwd is not None:
            directory = self.target_path(cwd, user)
            command = f'cd {shlex.quote(str(directory))} && exec {command}'

        # Supply the target home and a predictable command search path.
        environment = {'HOME': str(user.home), 'PATH': '/usr/local/bin:/usr/bin:/bin'}
        environment.update(env or {})
        for name in environment:
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name):
                raise ValueError(f'Invalid environment variable name: {name!r}')
        assignments = [f'{name}={value}' for name, value in environment.items()]

        # Root performs the account switch; the requested program runs as that user.
        command = shlex.join(['runuser', '-u', user.name, '--', 'env', *assignments,
                             '/bin/sh', '-c', command])
        return self.run_or_raise(command, sudo=True) if check else self.run(command, sudo=True)

    def exists(self, remotePath: str) -> bool:
        """Check if file/directory exists"""
        raise NotImplementedError

    def put(self, localPath: str, remotePath: str, sudo: bool = False) -> None:
        """Upload or copy a file to the target.

        Additional info (multi-line): concrete subclasses provide the
        implementation for copying data from the host to the target
        environment (local filesystem, SSH target, or chroot filesystem).

        Args:
            localPath (str): Path to the source file on the host
                filesystem.
            remotePath (str): Destination path as it should appear on the
                target.
            sudo (bool): Whether to use elevated privileges when writing
                the file on the target, if supported.
        """
        raise NotImplementedError

    def get(self, remotePath: str, localPath: str, sudo: bool = False) -> None:
        """Download a file from the target to local filesystem.

        Args:
            remotePath (str): Source path on target.
            localPath (str): Destination path on local filesystem.
            sudo (bool): Whether to use elevated privileges for reading.
        """
        raise NotImplementedError

    def read_file(self, remotePath: str, sudo: bool = False) -> str:
        """Read file content and return as string.

        Args:
            remotePath (str): Path to file on target.
            sudo (bool): Whether to use elevated privileges.

        Returns:
            str: File content or empty string on error.
        """
        commandResult = self.run(f'cat {shlex.quote(remotePath)}', sudo=sudo)
        return commandResult.stdout if commandResult.returnCode == 0 else ''

    def write_file(self, remotePath: str, content: str, sudo: bool = False) -> None:
        """Replace entire contents of a file.

        Args:
            remotePath (str): Path to the target file.
            content (str): New content to write.
            sudo (bool): Whether to use elevated privileges.
        """
        fd, tempPath = tempfile.mkstemp()
        try:
            with os.fdopen(fd, 'w') as f:
                f.write(content)
            self.put(tempPath, remotePath, sudo=sudo)
        finally:
            if os.path.exists(tempPath):
                os.remove(tempPath)

    def backup_file(self, remotePath: str, backupExt: str = '.bak', sudo: bool = False) -> None:
        """Create a backup of a file if it hasn't been backed up yet during this run.

        Additional info (multi-line): To prevent sequential operations from overwriting
        the original pristine backup with intermediate modified states, this method
        tracks backed-up files in a set and only creates the backup once per file path.

        Args:
            remotePath (str): Path to the target file.
            backupExt (str): Backup extension to append to the filename.
            sudo (bool): Whether to use elevated privileges.
        """
        if not backupExt or remotePath in self._backed_up_files or not self.exists(remotePath):
            return

        existing_content = self.read_file(remotePath, sudo=sudo)
        backupPath = f"{remotePath}{backupExt}"
        self.write_file(backupPath, existing_content, sudo=sudo)
        self._backed_up_files.add(remotePath)

    def append(self, remotePath: str, content: str | list[str], sudo: bool = False) -> bool:
        """Append each complete string only if it is not already present.

        A multiline string is one block: its lines and blank lines stay together.
        List items are independent strings, so join a list of shell statements
        with newlines before passing it as one block. For a single-line string,
        a matching commented line is uncommented instead of appending a new line.

        Args:
            remotePath (str): Path to the target file on the remote system.
            content (str | list[str]): One text block or a list of independent blocks.
            sudo (bool, optional): Whether to use elevated privileges. Defaults to False.

        Returns:
            bool: True if the file changed, False if no update was needed.
        """
        existing_content = self.read_file(remotePath, sudo=sudo) if self.exists(remotePath) else ''
        updated = self.append_text(existing_content, content)
        if updated == existing_content:
            return False
        self.write_file(remotePath, updated, sudo=sudo)
        return True

    @staticmethod
    def append_text(existing_content: str, content: str | list[str]) -> str:
        """Return text with complete blocks appended or matching single lines uncommented."""
        blocks = [content] if isinstance(content, str) else content
        updated = existing_content

        for text in blocks:
            if not text.strip():
                continue
            block = text if text.endswith('\n') else text + '\n'
            separated = updated if not updated or updated.endswith('\n') else updated + '\n'
            # Require whole lines, and recognize a block at EOF without a newline.
            if '\n' + block in '\n' + separated:
                continue

            line = text.removesuffix('\n')
            if '\n' not in line:
                pattern = re.compile(r'^[^\S\n]*#[^\S\n]*' + re.escape(line) + r'[^\S\n]*$', re.MULTILINE)
                uncommented, count = pattern.subn(lambda match: line, updated, count=1)
                if count:
                    updated = uncommented
                    continue

            updated = separated + block

        return updated

    def sed(self, remotePath: str, before: str, after: str, useRegex: bool = False,
            limit: int = 0, backup: str = '.bak', sudo: bool = False) -> None:
        """Perform in-place search and replace on a file (like sed -i)."""
        if not self.exists(remotePath):
            #print(f"File not found: {remotePath}")
            return

        existing_content = self.read_file(remotePath, sudo=sudo)
        if not existing_content:
            #print(f"Could not read file: {remotePath}")
            return

        if useRegex:
            newContent = re.sub(before, after, existing_content, count=0 if limit == 0 else limit)
        else:
            if limit == 0:
                newContent = existing_content.replace(before, after)
            else:
                newContent = existing_content.replace(before, after, limit)

        if newContent == existing_content:
            #print(f"No changes made to {remotePath} (pattern not found)")
            return

        if backup:
            self.backup_file(remotePath, backupExt=backup, sudo=sudo)

        fd, tempPath = tempfile.mkstemp()
        try:
            with os.fdopen(fd, 'w') as f:
                f.write(newContent)
            self.put(tempPath, remotePath, sudo=sudo)
            #print(f"Modified {remotePath}")
        finally:
            if os.path.exists(tempPath):
                os.remove(tempPath)

    def set_config_line(self, remotePath: str, line: str, enable: bool = True, backup: str = '.bak', sudo: bool = False) -> bool:
        """
        Enables or disables a configuration line in a file by commenting / uncommenting.

        Additional info (multi-line): This intelligently looks for the exact line (ignoring leading/trailing
        whitespace and comment characters) and sets it to the desired state. If enable is True and the line
        is missing, it will be added. If enable is False and the line is missing, no action is taken.

        Args:
            remotePath (str): Path to the target file.
            line (str): The configuration line to manage (without comments, e.g. 'dtparam=spi=on').
            enable (bool): True to uncomment/add the line, False to comment it out.
            backup (str): Backup extension to use before modifying, or empty to skip backing up.
            sudo (bool): Whether to use elevated privileges.

        Returns:
            bool: True if a change was made, False if the line was already in the desired state or file didn't exist when trying to disable.
        """
        if not self.exists(remotePath):
            if not enable:
                return False
            existing_content = ''
        else:
            existing_content = self.read_file(remotePath, sudo=sudo)

        existing_lines = existing_content.splitlines() if existing_content else []
        modified = False

        escape_line = re.escape(line.strip())
        pattern = re.compile(r'^\s*#?\s*' + escape_line + r'\s*$')

        found = False
        target_line = line.strip() if enable else f"#{line.strip()}"

        for i, existing_line in enumerate(existing_lines):
            if pattern.match(existing_line):
                found = True
                if existing_lines[i].strip() != target_line:
                    existing_lines[i] = target_line
                    modified = True
                break

        if not found and enable:
            existing_lines.append(target_line)
            modified = True

        if modified:
            if backup:
                self.backup_file(remotePath, backupExt=backup, sudo=sudo)

            new_content = '\n'.join(existing_lines) + '\n'
            self.write_file(remotePath, new_content, sudo=sudo)

        return modified

    def run_local(self, command: str, sudo: bool = False,
                allowInteractiveSudo: bool | None = None) -> CommandResult:
        """Run a shell command on the host system."""
        def _exec(commandArgs: list[str]) -> CommandResult:
            result = subprocess.run(commandArgs, capture_output=True, text=True, check=False)
            return CommandResult(result.stdout, result.stderr, result.returncode)

        effectiveAllowInteractiveSudo = self.allowInteractiveSudo if allowInteractiveSudo is None else allowInteractiveSudo

        try:
            if not sudo:
                return _exec(['bash', '-lc', command])

            sudoCheckResult = self.validate_sudo(allowInteractiveSudo=effectiveAllowInteractiveSudo)
            if sudoCheckResult.returnCode != 0:
                return sudoCheckResult

            return _exec(['sudo', '-n', 'bash', '-lc', command])
        except Exception as e:
            return CommandResult('', str(e), 1)

    def validate_sudo(self, allowInteractiveSudo: bool | None = None) -> CommandResult:
        """Validate local sudo availability for privileged host commands."""
        def _exec(commandArgs: list[str]) -> CommandResult:
            result = subprocess.run(commandArgs, capture_output=True, text=True, check=False)
            return CommandResult(result.stdout, result.stderr, result.returncode)

        effectiveAllowInteractiveSudo = self.allowInteractiveSudo if allowInteractiveSudo is None else allowInteractiveSudo

        try:
            if effectiveAllowInteractiveSudo:
                # Sudo decides whether to prompt; only its exit status matters.
                refreshResult = subprocess.run(['sudo', '-v'], check=False)
                if refreshResult.returncode != 0:
                    return CommandResult('', 'sudo authentication failed (sudo -v)', refreshResult.returncode)

            return _exec(['sudo', '-n', 'true'])
        except Exception as e:
            return CommandResult('', str(e), 1)

    def _ensure_local_directory(self, path: str, sudo: bool = False) -> CommandResult:
        """Ensure a host-side directory exists."""
        if not path:
            return CommandResult('', 'Directory path is required', 1)

        if sudo:
            return self.run_local(f'mkdir -p {shlex.quote(path)}', sudo=True)

        try:
            os.makedirs(path, exist_ok=True)
            return CommandResult('', '', 0)
        except Exception as e:
            return CommandResult('', str(e), 1)

    def _remove_local_directory(self, path: str, sudo: bool = False) -> CommandResult:
        """Remove a host-side directory if it exists and is empty."""
        if not path or not os.path.exists(path):
            return CommandResult('', '', 0)

        if sudo:
            return self.run_local(f'rmdir {shlex.quote(path)}', sudo=True)

        try:
            os.rmdir(path)
            return CommandResult('', '', 0)
        except Exception as e:
            return CommandResult('', str(e), 1)

    def _put_local(self, localPath: str, remotePath: str, sudo: bool = False,
                   base_dir: str | None = None, ensure_dir_when_not_sudo: bool = False,
                   label: str | None = None) -> None:
        """Helper for local-style copy (localhost or chroot filesystem)."""
        if base_dir:
            relPath = remotePath[1:] if remotePath.startswith('/') else remotePath
            destPath = os.path.join(base_dir, relPath)
        else:
            destPath = remotePath

        try:
            if ensure_dir_when_not_sudo:
                destDir = os.path.dirname(destPath)
                if destDir:
                    mkdirResult = self._ensure_local_directory(destDir, sudo=sudo)
                    if mkdirResult.returnCode != 0:
                        context = f" {label}" if label else ''
                        #print(f"Error creating destination directory{context}: {mkdirResult.stderr}")
                        return

            if sudo:
                _, stderr, code = self.run_local(
                    f'cp {shlex.quote(localPath)} {shlex.quote(destPath)}',
                    sudo=True
                )
                
                # Fallback for FUSE root-squash issues where root environment cannot read user files
                if code != 0:
                    tmpPath = None
                    try:
                        fd, tmpPath = tempfile.mkstemp()
                        os.close(fd)
                        
                        shutil.copyfile(localPath, tmpPath)
                        
                        _, fallback_stderr, fallback_code = self.run_local(
                            f'cp {shlex.quote(tmpPath)} {shlex.quote(destPath)}',
                            sudo=True
                        )
                        if fallback_code != 0:
                            context = f" {label}" if label else ''
                            #print(f"Error copying file via fallback{context}: {fallback_stderr}")
                            return
                    finally:
                        if tmpPath and os.path.exists(tmpPath):
                            os.unlink(tmpPath)
            else:
                shutil.copy2(localPath, destPath)

            suffix = f" ({label})" if label else ''
            # print(f"Copied {localPath} -> {remotePath}{suffix}")
        except Exception as e:
            context = f" {label}" if label else ''
            # Return a CommandResult for consistency with other exception handlers
            return CommandResult('', f"Error copying file{context}: {e}", 1)

    def close(self) -> None:
        """Clean up resources"""
        return

    def __enter__(self) -> "BaseManager":
        return self

    def __exit__(self, exc_type: type | None, exc_val: BaseException | None, exc_tb: TracebackType | None) -> None:
        self.close()


__all__ = ['DEFAULT_MOUNT_PATH', 'TargetUser', 'FileMetadata', 'CommandResult', 'CommandExecutionError', 'BaseManager']
