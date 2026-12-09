import pytest
from contextlib import contextmanager
import json
from unittest.mock import Mock
from core.deployment import DEPLOYMENT_HOLD_PATH
from core.partition import PartitionOperation
from lib.managers.base import CommandResult


@pytest.fixture(autouse=True)
def mock_expansion_dependencies(mock_manager, monkeypatch):
    """Keep partition discovery and package/system commands away from the host."""
    monkeypatch.setattr('core.partition.get_last_partition', lambda mgr: (2, {'fstype': 'ext4'}))
    monkeypatch.setattr(mock_manager, 'run_local', Mock(return_value=CommandResult('', '', 0)))
    monkeypatch.setattr(mock_manager, 'install_pkg', Mock(return_value=False))

@pytest.mark.parametrize('targetKind', ['image', 'sdcard'])
def test_partition_operation(mock_manager, monkeypatch, targetKind):
    mock_manager.is_os_image = lambda: True
    if targetKind == 'image':
        mock_manager.imagePath = "/fake/image.img"
    else:
        mock_manager.devicePath = "/dev/fakecard"
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'console=tty1 rootwait resize\n')

    import core.partition as cp
    expandImage = Mock()
    expandPartition = Mock()
    monkeypatch.setattr(cp, 'expand_image_file', expandImage)
    monkeypatch.setattr(cp, 'expand_partition', expandPartition)
    monkeypatch.setattr(cp, 'add_partition', lambda mgr, lbl, size_mb, fs: "/dev/loop99")
    monkeypatch.setattr(cp, 'resolve_partition_num', lambda mgr, p: 2)
    monkeypatch.setattr(cp, 'is_last_partition', lambda mgr, num: True)
    monkeypatch.setattr(cp, 'check_partition_exists', lambda mgr, lbl: False)

    # Empty fstab to start
    mock_manager.write_file('/etc/fstab', '')

    op = PartitionOperation()

    configs = {
        'image_expand_mb': 100,
        'resize_partitions': [
            {'label': 'rootfs', 'size_mb': 200}
        ],
        'add_partitions': [
            {'label': 'data', 'size_mb': 300, 'fs': 'ext4', 'copy_source': ''}
        ]
    }

    record = op.apply(mock_manager, configs)
    assert record.changed is True
    assert mock_manager.exists(DEPLOYMENT_HOLD_PATH)
    assert mock_manager.read_file('/boot/firmware/cmdline.txt') == 'console=tty1 rootwait\n'
    expandPartition.assert_called_once_with(mock_manager, 2, size_mb=200)
    if targetKind == 'image':
        expandImage.assert_called_once_with(mock_manager, 100)
    else:
        expandImage.assert_not_called()

    # Verify fstab had the data partition added
    fstab_content = mock_manager.read_file('/etc/fstab')
    assert 'LABEL=data' in fstab_content
    assert '/data' in fstab_content

    # Idempotency relies on check_partition_exists and not doing sizes if already done.
    # We will simulate check_partition_exists = True
    monkeypatch.setattr(cp, 'check_partition_exists', lambda mgr, lbl: True)
    configs['image_expand_mb'] = 0
    configs['resize_partitions'] = []

    record2 = op.apply(mock_manager, configs)
    assert record2.changed is False


@pytest.mark.parametrize('targetKind', ['image', 'sdcard'])
def test_zero_resize_keeps_preparation_size(mock_manager, monkeypatch, targetKind):
    import core.partition as cp

    if targetKind == 'image':
        mock_manager.imagePath = '/fake/image.img'
    else:
        mock_manager.devicePath = '/dev/fakecard'
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'console=tty1 rootwait resize\n')
    monkeypatch.setattr(cp, 'resolve_partition_num', lambda mgr, partition: 2)
    expandPartition = Mock()
    monkeypatch.setattr(cp, 'expand_partition', expandPartition)

    result = PartitionOperation().apply(mock_manager, {
        'resize_partitions': [{'partition_num': 2, 'size_mb': 0}],
    })

    assert result.changed is True
    assert result.errors == []
    expandPartition.assert_not_called()
    assert mock_manager.exists(DEPLOYMENT_HOLD_PATH)
    assert mock_manager.exists('/etc/systemd/system/os-config-expand.service')
    assert not mock_manager.exists('/usr/lib/raspi-config/init_resize.sh')


@pytest.mark.parametrize('sizeConfig', [{}, {'size_mb': 0}, {'size_mb': -1}])
def test_new_partitions_require_preparation_size_before_any_changes(mock_manager, monkeypatch, sizeConfig):
    import core.partition as cp

    originalText = 'console=tty1 rootwait resize\n'
    mock_manager.write_file('/boot/firmware/cmdline.txt', originalText)
    addPartition = Mock()
    monkeypatch.setattr(cp, 'add_partition', addPartition)

    with pytest.raises(ValueError, match='positive size_mb for preparation'):
        PartitionOperation().apply(mock_manager, {'add_partitions': [{'label': 'data', **sizeConfig}]})

    addPartition.assert_not_called()
    assert mock_manager.read_file('/boot/firmware/cmdline.txt') == originalText
    assert not mock_manager.exists(DEPLOYMENT_HOLD_PATH)


def test_empty_partition_lists_still_disable_stock_expansion(mock_manager):
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'console=tty1 rootwait resize\n')

    result = PartitionOperation().apply(mock_manager, {})

    assert result.changed is True
    assert result.errors == []
    assert mock_manager.read_file('/boot/firmware/cmdline.txt') == 'console=tty1 rootwait\n'
    assert mock_manager.exists(DEPLOYMENT_HOLD_PATH)


@pytest.mark.parametrize('labels, expectedNumber', [([], 2), (['home'], 3), (['home', 'data'], 4)])
def test_expansion_target_is_selected_after_all_partitions_are_created(mock_manager, monkeypatch, labels, expectedNumber):
    import core.partition as cp
    import lib.partition_utils as partitionUtils

    partitions = [{'name': 'loop0p1', 'fstype': 'vfat'}, {'name': 'loop0p2', 'fstype': 'ext4'}]

    def add_partition(mgr, label, size_mb, fs):
        deviceName = f'loop0p{len(partitions) + 1}'
        partitions.append({'name': deviceName, 'fstype': fs, 'label': label})
        return f'/dev/{deviceName}'

    monkeypatch.setattr(cp, 'add_partition', add_partition)
    monkeypatch.setattr(cp, 'check_partition_exists', lambda mgr, label: False)
    monkeypatch.setattr(cp, 'get_last_partition', partitionUtils.get_last_partition)
    monkeypatch.setattr(partitionUtils, 'get_partitions', lambda mgr: partitions)
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'console=tty1 rootwait resize\n')
    mock_manager.write_file('/etc/fstab', '')

    PartitionOperation().apply(mock_manager, {
        'add_partitions': [{'label': label, 'size_mb': 1000} for label in labels],
    })

    serviceText = mock_manager.read_file('/etc/systemd/system/os-config-expand.service')
    assert f'/usr/local/bin/expand_filesystem.py {expectedNumber}\n' in serviceText
    assert not any(command.startswith(('growpart ', 'resize2fs ')) for command, _ in mock_manager.run_history)


def test_partition_creation_failure_does_not_stage_expansion_of_wrong_partition(mock_manager, monkeypatch):
    monkeypatch.setattr('core.partition.check_partition_exists', lambda mgr, label: False)
    monkeypatch.setattr('core.partition.add_partition', Mock(side_effect=RuntimeError('No free space')))
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'console=tty1 rootwait resize\n')

    with pytest.raises(RuntimeError, match='Error creating partition data'):
        PartitionOperation().apply(mock_manager, {'add_partitions': [{'label': 'data', 'size_mb': 1000}]})

    assert not mock_manager.exists('/etc/systemd/system/os-config-expand.service')


def test_unsupported_final_filesystem_is_reported_during_preparation(mock_manager, monkeypatch):
    monkeypatch.setattr('core.partition.get_last_partition', lambda mgr: (4, {'fstype': 'f2fs'}))
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'console=tty1 rootwait resize\n')

    with pytest.raises(ValueError, match='final partition must use ext4'):
        PartitionOperation().apply(mock_manager, {})

    assert not mock_manager.exists('/etc/systemd/system/os-config-expand.service')


def test_partition_metadata_waits_for_newly_attached_device(mock_manager, monkeypatch):
    import lib.partition_utils as partitionUtils

    events = []
    partitions = [{'name': 'loop0p2', 'fstype': 'ext4'}]

    @contextmanager
    def attached_device(mgr):
        events.append('attach')
        yield '/dev/loop0'
        events.append('detach')

    def run_local(command, sudo=False):
        events.append(command.split()[0])
        if command.startswith('lsblk '):
            return CommandResult(json.dumps({'blockdevices': [{'children': partitions}]}), '', 0)
        return CommandResult('', '', 0)

    monkeypatch.setattr(partitionUtils, 'target_block_device', attached_device)
    monkeypatch.setattr(mock_manager, 'run_local', run_local)

    assert partitionUtils.get_partitions(mock_manager) == partitions
    assert events == ['attach', 'udevadm', 'lsblk', 'detach']
