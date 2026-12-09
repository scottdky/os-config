from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import call, mock_open, patch
import pytest
from core.deployment import DEPLOYMENT_HOLD_PATH
from core.readonly import ReadonlyOperation
from core.resources import enable_ro_fs
from lib.managers.base import CommandResult

def test_readonly_operation(mock_manager):
    mock_manager.is_os_image = lambda: True
    mock_manager.is_raspi_os = lambda: True

    # Create some files it expects to configure/test
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'console=tty1 rootwait resize\n')
    mock_manager.write_file('/etc/fstab', 'proc /proc proc defaults 0 0\n')
    mock_manager.write_file('/var/lib/dhcp', 'dhcpdata')
    mock_manager.write_file('/home/pi/.bashrc', '# bashrc')

    Path(mock_manager.tmp_path, 'var/spool/cron').mkdir(parents=True, exist_ok=True)

    original_run = mock_manager.run
    installed_pkgs = set(['dphys-swapfile']) # It will see this and run swapoff

    def mock_run(command, sudo=False):
        if command.startswith("dpkg-query -W -f='${Status}'"):
            pkg = command.split()[-2].strip("'")
            if pkg in installed_pkgs:
                return CommandResult("install ok installed", "", 0)
            return CommandResult("", "", 0)

        # Override test -L appropriately
        if command.startswith("test -L "):
            return CommandResult("", "", 1) # Return 1 (false) so it creates the symlink

        return original_run(command, sudo)

    mock_manager.run = mock_run

    op = ReadonlyOperation()
    record = op.apply(mock_manager, {})

    assert record.changed is True
    assert not record.errors
    assert 'finalize_image' in record.currentState

    # Stage the read-only service, but hold its execution during preparation.
    assert mock_manager.exists(DEPLOYMENT_HOLD_PATH)
    assert mock_manager.read_file('/boot/firmware/cmdline.txt') == 'console=tty1 rootwait\n'
    serviceContent = mock_manager.read_file('/etc/systemd/system/enable-ro-fs.service')
    assert f'ConditionPathExists=!{DEPLOYMENT_HOLD_PATH}' in serviceContent

    # Check that swapoff ran
    assert any(cmd for cmd, _ in mock_manager.run_history if 'dphys-swapfile swapoff' in cmd)

    # Check that it installed some packages
    assert any(cmd for cmd, _ in mock_manager.run_history if 'apt-get install -y busybox-syslogd' in cmd)

    # Check fstab added tmpfs
    fstab_content = mock_manager.read_file('/etc/fstab')
    assert 'tmpfs\t/tmp\ttmpfs' in fstab_content
    assert 'tmpfs\t/var/log\ttmpfs' in fstab_content

    # Check custom bash prompt added
    bashrc_content = mock_manager.read_file('/home/pi/.bashrc')
    assert 'prompt_command' in bashrc_content

    # Test idempotency (partially, because we don't correctly sim 'test -L' resolving to true the second time, but let's see)
    def mock_run_idempotent(command, sudo=False):
        if command.startswith("dpkg-query -W -f='${Status}'"):
            pkg = command.split()[-2].strip("'")
            if pkg in ['busybox-syslogd', 'chrony']:
                return CommandResult("install ok installed", "", 0)
            return CommandResult("", "", 0) # Not installed for those it removed
        if command.startswith("test -L "):
            return CommandResult("", "", 0) # Already a symlink
        return original_run(command, sudo)

    mock_manager.run = mock_run_idempotent
    record2 = op.apply(mock_manager, {})
    assert record2.changed is False


def test_first_boot_readonly_preserves_other_mounts():
    fstabText = (
        "PARTUUID=root / ext4 defaults,noatime 0 1\n"
        "PARTUUID=boot /boot/firmware vfat defaults 0 2\n"
        "LABEL=home /home ext4 defaults,noatime 0 2\n"
        "LABEL=data /data ext4 rw,noatime 0 2\n"
        "LABEL=shared /shared vfat defaults 0 2\n"
        "tmpfs /tmp tmpfs defaults,mode=1777 0 0\n"
    )
    fileMock = mock_open(read_data=fstabText)
    with patch.object(enable_ro_fs, 'open', fileMock, create=True), \
         patch.object(enable_ro_fs.os.path, 'exists', return_value=False), \
         patch.object(enable_ro_fs.subprocess, 'run') as runMock:
        runMock.return_value.returncode = 1
        enable_ro_fs.enable_ro()

    savedText = ''.join(fileMock().writelines.call_args.args[0])
    mounts = {line.split()[1]: line.split()[3].split(',') for line in savedText.splitlines()}
    assert 'ro' in mounts['/']
    assert 'ro' in mounts['/boot/firmware']
    for line in fstabText.splitlines(keepends=True)[2:]:
        assert line in savedText


@pytest.mark.parametrize('failedPath', ['/etc/fstab', '/boot/firmware/cmdline.txt'])
def test_first_boot_readonly_stops_on_write_failure(failedPath):
    fileContents = {
        '/etc/fstab': 'PARTUUID=root / ext4 defaults,noatime 0 1\n',
        '/boot/firmware/cmdline.txt': 'console=tty1 root=PARTUUID=root rootwait\n',
    }

    def open_target(path, mode='r', **kwargs):
        if path == failedPath and mode == 'w':
            raise OSError('write failed')
        return mock_open(read_data=fileContents[path])()

    with patch.object(enable_ro_fs, 'open', side_effect=open_target, create=True), \
         patch.object(enable_ro_fs.os.path, 'exists', side_effect=lambda path: path in fileContents), \
         patch.object(enable_ro_fs.subprocess, 'run') as runMock:
        runMock.return_value.returncode = 1
        with pytest.raises(OSError, match='write failed'):
            enable_ro_fs.enable_ro()

    assert runMock.call_args_list == [
        call(['systemctl', 'is-failed', '--quiet', 'splashscreen_install.service'], check=False),
        call(['systemctl', 'is-failed', '--quiet', 'os-config-expand.service'], check=False),
    ]


def test_first_boot_readonly_stops_after_splash_failure():
    with patch.object(enable_ro_fs, 'open', create=True) as fileMock, \
         patch.object(enable_ro_fs.subprocess, 'run') as runMock:
        runMock.return_value.returncode = 0
        with pytest.raises(RuntimeError, match='Splashscreen installation failed'):
            enable_ro_fs.enable_ro()

    fileMock.assert_not_called()
    runMock.assert_called_once_with(
        ['systemctl', 'is-failed', '--quiet', 'splashscreen_install.service'], check=False
    )


def test_readonly_stops_after_expansion_failure():
    with patch.object(enable_ro_fs, 'open', create=True) as fileMock, \
         patch.object(enable_ro_fs.subprocess, 'run') as runMock:
        runMock.side_effect = [
            SimpleNamespace(returncode=1),
            SimpleNamespace(returncode=0),
        ]
        with pytest.raises(RuntimeError, match='Filesystem expansion failed'):
            enable_ro_fs.enable_ro()

    fileMock.assert_not_called()
    assert runMock.call_count == 2


@pytest.mark.parametrize('failedStep', [None, 'disable', 'boot', 'root'])
def test_readonly_transition_reports_success_only_after_remounts(failedStep, capsys):
    transitionCommands = {
        'disable': ['systemctl', 'disable', 'enable-ro-fs.service'],
        'boot': ['mount', '-o', 'remount,ro', '/boot/firmware'],
        'root': ['mount', '-o', 'remount,ro', '/'],
    }
    commands = []

    def run_command(command, check=False):
        # Completion must not be announced while any command is still pending.
        assert 'Transition complete.' not in capsys.readouterr().out
        commands.append(command)
        failed = command == transitionCommands.get(failedStep)
        status = 1 if command[1] == 'is-failed' or failed else 0
        result = subprocess.CompletedProcess(command, status)
        if check:
            result.check_returncode()
        return result

    with patch.object(enable_ro_fs, 'open', mock_open(read_data='PARTUUID=root / ext4 defaults 0 1\n'), create=True), \
         patch.object(enable_ro_fs.os.path, 'exists', return_value=False), \
         patch.object(enable_ro_fs.subprocess, 'run', side_effect=run_command):
        if failedStep:
            with pytest.raises(subprocess.CalledProcessError):
                enable_ro_fs.enable_ro()
            assert commands[-1] == transitionCommands[failedStep]
            assert 'Transition complete.' not in capsys.readouterr().out
        else:
            enable_ro_fs.enable_ro()
            assert commands[-3:] == list(transitionCommands.values())
            assert 'Transition complete.' in capsys.readouterr().out
