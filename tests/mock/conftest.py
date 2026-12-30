import os
import shutil
import shlex
import stat
from pathlib import Path
import pytest
from lib.managers.base import BaseManager, CommandResult

class MockManager(BaseManager):
    """A MockManager that redirects all filesystem operations to a local tmp_path."""
    def __init__(self, tmp_path):
        super().__init__()
        self.tmp_path = str(tmp_path)
        self.run_history = []
        self.mock_run_results = {} # map command -> CommandResult
        self.sudo_history = []
        # Target IDs are independent of the host running pytest.
        self.accounts = {
            'root': 'root:x:0:0:root:/root:/bin/bash',
            'pi': 'pi:x:1000:1000:Pi:/home/pi:/bin/bash',
        }
        self.groups = {'root': 0, 'pi': 1000, 'video': 44, 'staff': 50}
        self.memberships = {'pi': {'pi'}}
        self.fileOwners = {}
        self.enabledServices = set()
        self._selectedImageUser = 'pi'

    def _resolve_path(self, remotePath: str) -> str:
        remotePath = str(remotePath)
        # Strip leading slash and join with tmp_path
        if remotePath.startswith("/"):
            remotePath = remotePath[1:]
        return os.path.join(self.tmp_path, remotePath)

    def exists(self, remotePath: str) -> bool:
        return os.path.exists(self._resolve_path(remotePath))

    def put(self, localPath: str, remotePath: str, sudo: bool = False) -> None:
        dest = self._resolve_path(remotePath)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(localPath, dest)

    def get(self, remotePath: str, localPath: str, sudo: bool = False) -> None:
        src = self._resolve_path(remotePath)
        shutil.copy2(src, localPath)

    def run(self, command: str, sudo: bool = False) -> CommandResult:
        self.run_history.append((command, sudo))
        if sudo:
            self.sudo_history.append(command)

        if command in self.mock_run_results:
            return self.mock_run_results[command]
        args = shlex.split(command)
        if args and args[0] == 'sha256sum':
            import hashlib
            path = Path(self._resolve_path(args[-1]))
            if not path.exists():
                return CommandResult('', 'No such file', 1)
            return CommandResult(hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + args[-1], '', 0)
        if args[:2] == ['getent', 'passwd']:
            account = self.accounts.get(args[2], '') if len(args) > 2 else '\n'.join(self.accounts.values())
            return CommandResult(account, '', 0 if account else 2)
        if args[:2] == ['getent', 'group']:
            name = args[2]
            return CommandResult(f'{name}:x:{self.groups[name]}:' if name in self.groups else '', '',
                                 0 if name in self.groups else 2)
        if args == ['id', '-un']:
            return CommandResult('pi\n', '', 0)
        if args[:2] == ['id', '-Gn']:
            return CommandResult(' '.join(sorted(self.memberships.get(args[-1], set()))), '', 0)
        if args[:2] == ['usermod', '-aG']:
            self.memberships.setdefault(args[-1], set()).add(args[2])
            return CommandResult('', '', 0)
        if args and args[0] == 'stat':
            path = self._resolve_path(args[-1])
            if not os.path.exists(path):
                return CommandResult('', 'No such file', 1)
            uid, gid = self.fileOwners.get(args[-1], (0, 0))
            mode = stat.S_IMODE(os.stat(path).st_mode)
            output = f'{uid} {gid} {mode:o}' if '%u %g %a' in args else f'{mode:o}'
            return CommandResult(output, '', 0)
        if args and args[0] == 'chown' and all(value.isdigit() for value in args[1].split(':')):
            self.fileOwners[args[-1]] = tuple(int(value) for value in args[1].split(':'))
            return CommandResult('', '', 0)
        if args and args[0] == 'chmod' and args[1].isdigit():
            os.chmod(self._resolve_path(args[-1]), int(args[1], 8))
            return CommandResult('', '', 0)
        if args[:2] == ['mkdir', '--']:
            os.mkdir(self._resolve_path(args[-1]))
            return CommandResult('', '', 0)
        if args[:2] == ['test', '-d']:
            return CommandResult('', '', 0 if os.path.isdir(self._resolve_path(args[-1])) else 1)
        if args[:3] == ['test', '!', '-e']:
            return CommandResult('', '', 1 if os.path.lexists(self._resolve_path(args[3])) else 0)
        if args[:2] == ['systemctl', 'is-enabled']:
            return CommandResult('', '', 0 if args[-1] in self.enabledServices else 1)
        if args[:2] == ['systemctl', 'enable']:
            self.enabledServices.add(args[-1])
            return CommandResult('', '', 0)
        if args[:2] == ['systemctl', 'disable']:
            self.enabledServices.discard(args[-1])
            return CommandResult('', '', 0)

        # Read only within the temporary mock target, including quoted paths.
        if args and args[0] == 'cat':
            filepath = args[-1]
            if os.path.exists(self._resolve_path(filepath)):
                with open(self._resolve_path(filepath), 'r') as f:
                    return CommandResult(f.read(), "", 0)
            return CommandResult("", "File not found", 1)

        # By default, assume command succeeds
        return CommandResult("Mocked output", "", 0)

    # Added so we don't accidentally do bad host side ops
    def validate_sudo(self, allowInteractiveSudo=None):
        return CommandResult("", "", 0)

    from contextlib import contextmanager
    @contextmanager
    def temporarily_unmounted(self):
        yield

@pytest.fixture
def mock_manager(tmp_path):
    # Setup some basic expected mock directories that most tools assume
    os.makedirs(os.path.join(tmp_path, "etc"), exist_ok=True)
    os.makedirs(os.path.join(tmp_path, "boot/firmware"), exist_ok=True)
    os.makedirs(os.path.join(tmp_path, "usr/bin"), exist_ok=True)

    manager = MockManager(tmp_path)

    # Pre-populate raspi-config trigger
    with open(os.path.join(tmp_path, "usr/bin/raspi-config"), "w") as f:
        f.write("# Dummy raspi-config for is_raspi_os")
    os.chmod(os.path.join(tmp_path, "usr/bin/raspi-config"), 0o755)

    return manager
