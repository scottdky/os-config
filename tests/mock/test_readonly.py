from pathlib import Path
import configparser
import os
import subprocess
import shlex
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
    mock_manager.enabledServices.update({'apt-daily.timer', 'apt-daily-upgrade.timer'})

    # Create some files it expects to configure/test
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'console=tty1 rootwait resize\n')
    mock_manager.write_file('/etc/fstab', 'proc /proc proc defaults 0 0\n')
    mock_manager.write_file('/var/lib/dhcp', 'dhcpdata')
    mock_manager.write_file('/home/pi/.bashrc', '# bashrc')
    chrony_path = '/etc/systemd/system/chronyd.service'
    timesyncd_path = '/lib/systemd/system/systemd-timesyncd.service.d/disable-with-time-daemon.conf'
    sudoers_path = '/etc/sudoers.d/010_pi-nopasswd'
    mock_manager.write_file(chrony_path, '[Service]\nPrivateTmp=yes\n')
    mock_manager.write_file(timesyncd_path, '[Unit]\nConditionFileIsExecutable=!/usr/sbin/chronyd\n')
    mock_manager.write_file(sudoers_path, 'pi ALL=(ALL) NOPASSWD: ALL\n')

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
    assert 'automatic first-boot' in record.currentState
    assert mock_manager.exists('/etc/cloud/cloud-init.disabled')
    for timer in ('apt-daily.timer', 'apt-daily-upgrade.timer'):
        assert (f'systemctl disable {timer}', True) in mock_manager.run_history

    # Stage automatic read-only setup while applications remain held.
    assert mock_manager.exists(DEPLOYMENT_HOLD_PATH)
    assert mock_manager.read_file('/boot/firmware/cmdline.txt') == 'console=tty1 rootwait\n'
    serviceContent = mock_manager.read_file('/etc/systemd/system/enable-ro-fs.service')
    assert f'ConditionPathExists={DEPLOYMENT_HOLD_PATH}' in serviceContent

    swapConfig = configparser.ConfigParser()
    swapConfig.read_string(mock_manager.read_file('/etc/rpi/swap.conf.d/99-os-config-readonly.conf'))
    assert swapConfig['Main']['Mechanism'] == 'none'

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

    # Exercise all three former calls using the unsupported match argument.
    assert mock_manager.read_file(chrony_path) == '[Service]\nPrivateTmp=no\n'
    assert mock_manager.read_file(timesyncd_path) == '[Unit]\n#ConditionFileIsExecutable=!/usr/sbin/chronyd\n'
    sudoers_content = mock_manager.read_file(sudoers_path)
    assert sudoers_content == (
        '#pi ALL=(ALL) NOPASSWD: ALL\n'
        'pi ALL=(ALL) NOPASSWD: /sbin/halt, /sbin/reboot, /usr/local/bin/rw, /usr/local/bin/ro\n'
    )

    # Test idempotency (partially, because we don't correctly sim 'test -L' resolving to true the second time, but let's see)
    def mock_run_idempotent(command, sudo=False):
        if command == 'readlink /etc/resolv.conf':
            return CommandResult('/tmp/dhcpcd.resolv.conf\n', '', 0)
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
    assert not record2.errors
    assert mock_manager.read_file(sudoers_path) == sudoers_content


@pytest.mark.parametrize('previous', [None, '[Main]\nMechanism=zram+file\n'])
def test_readonly_disables_rpi_swap_without_changing_vendor_config(mock_manager, previous):
    configPath = '/etc/rpi/swap.conf.d/99-os-config-readonly.conf'
    vendorConfig = '[Main]\nMechanism=auto\n[File]\nPath=/var/swap\n'
    mock_manager.write_file('/etc/rpi/swap.conf', vendorConfig)
    if previous is not None:
        mock_manager.write_file(configPath, previous)

    op = ReadonlyOperation()
    assert op._setup_swap(mock_manager)
    mergedConfig = configparser.ConfigParser()
    mergedConfig.read_string(mock_manager.read_file('/etc/rpi/swap.conf'))
    mergedConfig.read_string(mock_manager.read_file(configPath))
    assert mergedConfig['Main']['Mechanism'] == 'none'
    assert mock_manager.read_file('/etc/rpi/swap.conf') == vendorConfig

    # Image preparation writes settings; it never stops the host's swap or loops.
    assert not any(command.startswith(('swapoff ', 'losetup ', 'systemctl '))
                   for command, _ in mock_manager.run_history)
    mock_manager.run_history.clear()
    assert not op._setup_swap(mock_manager)
    assert all(command.startswith('cat ') for command, _ in mock_manager.run_history)


def test_readonly_stops_when_swap_configuration_is_not_saved(mock_manager, monkeypatch):
    monkeypatch.setattr(mock_manager, 'write_file', lambda *args, **kwargs: None)
    op = ReadonlyOperation()
    with patch.object(op, '_setup_packages') as packages:
        record = op.apply(mock_manager, {})

    assert record.errors and '99-os-config-readonly.conf' in record.errors[0]
    packages.assert_not_called()


@pytest.mark.parametrize('previous', ['regular', 'missing', '/tmp/dhcpcd.resolv.conf', '/run/NetworkManager/resolv.conf'])
def test_readonly_uses_networkmanager_dns_and_repairs_old_link(mock_manager, monkeypatch, previous):
    mock_manager.write_file('/usr/sbin/NetworkManager', '')
    resolver = Path(mock_manager._resolve_path('/etc/resolv.conf'))
    if previous == 'regular':
        resolver.write_text('nameserver 192.0.2.1\n')
    elif previous != 'missing':
        resolver.symlink_to(previous)

    def run(command, sudo=False):
        assert sudo
        args = shlex.split(command)
        if args[0] == 'mv':
            args[1:] = [mock_manager._resolve_path(path) for path in args[1:]]
        else:
            assert args[0] in ['readlink', 'ln']
            args[-1] = mock_manager._resolve_path(args[-1])
        result = subprocess.run(args, capture_output=True, text=True, check=False)
        return CommandResult(result.stdout, result.stderr, result.returncode)

    monkeypatch.setattr(mock_manager, 'run', run)
    op = ReadonlyOperation()
    assert op._setup_resolver(mock_manager) == (previous != '/run/NetworkManager/resolv.conf')
    assert resolver.is_symlink()
    assert resolver.readlink() == Path('/run/NetworkManager/resolv.conf')
    assert not op._setup_resolver(mock_manager)
    if previous == 'regular':
        assert resolver.with_name('resolv.conf.bck').read_text() == 'nameserver 192.0.2.1\n'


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

    expectedCalls = [
        call(['systemctl', 'is-failed', '--quiet', 'splashscreen_install.service'], check=False),
        call(['systemctl', 'is-failed', '--quiet', 'os-config-expand.service'], check=False),
    ]
    if failedPath != '/etc/fstab':
        expectedCalls.append(call(['systemctl', 'daemon-reload'], check=True))
    assert runMock.call_args_list == expectedCalls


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


@pytest.mark.parametrize('failedStep', [None, 'disable'])
def test_readonly_transition_disables_service_without_rebooting(failedStep, capsys):
    transitionCommands = {
        'disable': ['systemctl', 'disable', 'enable-ro-fs.service'],
    }
    commands = []

    def run_command(command, check=False):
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
            assert commands[-1] == transitionCommands['disable']
            assert 'Read-only boot settings saved.' in capsys.readouterr().out
    assert not any('reboot' in command for command in commands)
    assert not any(command[0] == 'mount' for command in commands)


def test_first_boot_reload_failure_keeps_setup_pending():
    # Even an already-written fstab needs a reload when retrying failed setup.
    fileMock = mock_open(read_data='PARTUUID=root / ext4 ro,noatime 0 1\n')
    commands = []
    def run(command, **kwargs):
        commands.append(command)
        if command == ['systemctl', 'daemon-reload']:
            raise subprocess.CalledProcessError(1, command)
        return SimpleNamespace(returncode=1)

    with patch.object(enable_ro_fs, 'open', fileMock, create=True), \
         patch.object(enable_ro_fs.subprocess, 'run', side_effect=run):
        with pytest.raises(subprocess.CalledProcessError):
            enable_ro_fs.enable_ro()
    assert commands[-1] == ['systemctl', 'daemon-reload']
    assert ['systemctl', 'disable', 'enable-ro-fs.service'] not in commands
    fileMock().writelines.assert_not_called()


def test_readonly_boot_settings_remove_conflicting_rw_flags():
    files = {
        '/etc/fstab': mock_open(read_data=(
            'PARTUUID=root / ext4 ro,rw,noatime 0 1\n'
            'PARTUUID=boot /boot/firmware vfat defaults 0 2\n'
        )),
        '/boot/firmware/cmdline.txt': mock_open(read_data=(
            'console=tty1 root=PARTUUID=root ro rootwait rw quiet\n'
        )),
    }
    with patch.object(enable_ro_fs, 'open', side_effect=lambda path, *a, **kw: files[path](*a, **kw), create=True), \
         patch.object(enable_ro_fs.os.path, 'exists', side_effect=lambda path: path in files), \
         patch.object(enable_ro_fs.subprocess, 'run') as runMock:
        runMock.return_value.returncode = 1
        enable_ro_fs.enable_ro()

    savedFstab = ''.join(files['/etc/fstab']().writelines.call_args.args[0])
    assert savedFstab == (
        'PARTUUID=root / ext4 ro,noatime 0 1\n'
        'PARTUUID=boot /boot/firmware vfat ro 0 2\n'
    )
    files['/boot/firmware/cmdline.txt']().write.assert_called_once_with(
        'console=tty1 root=PARTUUID=root ro rootwait quiet fastboot noswap\n'
    )


@pytest.mark.parametrize('mode', ['ro', 'rw'])
@pytest.mark.parametrize('bootMount', ['/boot/firmware', '/boot', 'none'])
@pytest.mark.parametrize('failedMount', ['', '/', '/boot/firmware'])
def test_remount_commands_show_errors_and_only_change_root_and_boot(
        mock_manager, tmp_path, mode, bootMount, failedMount):
    ReadonlyOperation()._add_bash_commands(mock_manager)
    commandDir = tmp_path / 'commands'
    commandDir.mkdir()
    mountLog = tmp_path / 'mount.log'
    stubs = {
        'mount': '''#!/bin/bash
printf '%s\n' "$*" >> "$MOUNT_LOG"
if [ "$3" = "$FAILED_MOUNT" ]; then
    echo "mount: $3: mount point is busy." >&2
    exit 32
fi
''',
        'mountpoint': '''#!/bin/bash
[ "$2" = "$BOOT_MOUNT" ]
''',
    }
    for name, content in stubs.items():
        path = commandDir / name
        path.write_text(content)
        path.chmod(0o755)

    # The generated scripts use fake mount commands; no host mounts change.
    result = subprocess.run(
        ['/bin/bash', mock_manager._resolve_path(f'/usr/local/bin/{mode}')],
        env={**os.environ, 'PATH': str(commandDir), 'MOUNT_LOG': str(mountLog),
             'FAILED_MOUNT': failedMount, 'BOOT_MOUNT': bootMount},
        text=True, capture_output=True, check=False, timeout=5,
    )
    expected = [f'-o remount,{mode} /']
    if failedMount != '/' and bootMount != 'none':
        expected.append(f'-o remount,{mode} {bootMount}')
    assert mountLog.read_text().splitlines() == expected
    if failedMount == '/' or failedMount == bootMount:
        assert result.returncode == 32
        assert f'mount: {failedMount}: mount point is busy.' in result.stderr
    else:
        assert result.returncode == 0
        assert result.stderr == ''
