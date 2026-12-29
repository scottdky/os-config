"""Deployment expansion uses the boot disk and stops before read-only activation on failure."""

import subprocess
from unittest.mock import Mock

import pytest

from core.deployment import DEPLOYMENT_HOLD_PATH, install_expansion_service
from core.resources import expand_filesystem


pytestmark = pytest.mark.mock


@pytest.mark.parametrize('diskName, partitionNumber', [('mmcblk0', 2), ('mmcblk0', 3), ('mmcblk0', 4), ('sda', 4)])
@pytest.mark.parametrize('growStatus', [0, 1])
def test_expansion_grows_selected_partition_then_disables_service(monkeypatch, diskName, partitionNumber, growStatus):
    separator = 'p' if diskName[-1].isdigit() else ''
    rootDevice = f'/dev/{diskName}{separator}2'
    partitionPath = f'/dev/{diskName}{separator}{partitionNumber}'
    monkeypatch.setattr(expand_filesystem.subprocess, 'check_output', Mock(side_effect=[rootDevice, diskName, 'ext4']))
    commands = []

    def run_command(command, check=False):
        commands.append(command)
        status = growStatus if command[0] == 'growpart' else 0
        return subprocess.CompletedProcess(command, status)

    monkeypatch.setattr(expand_filesystem.subprocess, 'run', run_command)
    expand_filesystem.expand_filesystem(partitionNumber)

    assert commands == [
        ['growpart', '--update=on', '--fudge', '0', f'/dev/{diskName}', str(partitionNumber)],
        ['resize2fs', partitionPath],
        ['systemctl', 'disable', 'os-config-expand.service'],
    ]


@pytest.mark.parametrize('failedCommand', ['growpart', 'resize2fs'])
def test_expansion_failure_stops_and_leaves_service_enabled(monkeypatch, failedCommand):
    monkeypatch.setattr(expand_filesystem.subprocess, 'check_output',
                        Mock(side_effect=['/dev/mmcblk0p2', 'mmcblk0', 'ext4']))
    commands = []

    def run_command(command, check=False):
        commands.append(command)
        result = subprocess.CompletedProcess(command, 2 if command[0] == failedCommand else 0)
        if check:
            result.check_returncode()
        return result

    monkeypatch.setattr(expand_filesystem.subprocess, 'run', run_command)
    with pytest.raises(subprocess.CalledProcessError):
        expand_filesystem.expand_filesystem(4)

    assert commands[-1][0] == failedCommand
    assert not any(command[0] == 'systemctl' for command in commands)


def test_unsupported_filesystem_stops_before_partition_changes(monkeypatch):
    monkeypatch.setattr(expand_filesystem.subprocess, 'check_output',
                        Mock(side_effect=['/dev/mmcblk0p2', 'mmcblk0', 'f2fs']))
    runCommand = Mock()
    monkeypatch.setattr(expand_filesystem.subprocess, 'run', runCommand)

    with pytest.raises(RuntimeError, match='requires ext4'):
        expand_filesystem.expand_filesystem(4)
    runCommand.assert_not_called()


def test_staging_expansion_installs_tools_and_service_without_running_it(mock_manager, monkeypatch):
    installPackage = Mock(return_value=False)
    enableService = Mock(return_value=True)
    monkeypatch.setattr(mock_manager, 'install_pkg', installPackage)
    monkeypatch.setattr(mock_manager, 'systemd_enable', enableService)

    assert install_expansion_service(mock_manager, 4) is True
    serviceText = mock_manager.read_file('/etc/systemd/system/os-config-expand.service')
    assert f'ConditionPathExists={DEPLOYMENT_HOLD_PATH}' in serviceText
    assert 'Before=enable-ro-fs.service' in serviceText
    assert '/usr/local/bin/expand_filesystem.py 4\n' in serviceText
    assert [call.args[0] for call in installPackage.call_args_list] == ['cloud-guest-utils', 'e2fsprogs']
    enableService.assert_any_call(
        'os-config-expand.service', servicePath='/etc/systemd/system/os-config-expand.service',
        targetName='multi-user.target', sudo=True,
    )
    monkeypatch.setattr(mock_manager, 'systemd_is_enabled', Mock(return_value=True))
    assert install_expansion_service(mock_manager, 4) is False
    assert not any(command.startswith(('growpart ', 'resize2fs ')) for command, _ in mock_manager.run_history)
