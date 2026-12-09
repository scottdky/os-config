import pytest
from contextlib import contextmanager
import json
from pathlib import Path
import shlex
import shutil
from unittest.mock import Mock
from core.deployment import DEPLOYMENT_HOLD_PATH
from core.partition import PartitionOperation
from lib.managers.base import CommandResult
from lib.partition_utils import get_partitions


@pytest.fixture(autouse=True)
def mock_expansion_dependencies(mock_manager, monkeypatch):
    """Keep partition discovery and package/system commands away from the host."""
    monkeypatch.setattr('core.partition.get_last_partition', lambda mgr: (2, {'fstype': 'ext4'}))
    mock_manager.mountPath = mock_manager.tmp_path
    mock_manager._mountedByUs = {}
    partitions = [
        {'name': 'loop7p2', 'fstype': 'ext4', 'label': 'rootfs'},
        {'name': 'loop7p3', 'fstype': 'ext4', 'label': 'home'},
        {'name': 'loop7p4', 'fstype': 'ext4', 'label': 'data'},
    ]
    monkeypatch.setattr('core.partition.get_partitions', lambda mgr: partitions)
    monkeypatch.setattr('lib.partition_utils.get_partitions', lambda mgr: partitions)
    monkeypatch.setattr(mock_manager, 'run_local',
                        lambda cmd, sudo=False: CommandResult('', '', 1 if cmd.startswith('findmnt ') else 0))
    monkeypatch.setattr(mock_manager, 'install_pkg', Mock(return_value=False))
    monkeypatch.setattr('core.partition.plan_partition_size', lambda mgr, resizes, additions: (0, set()))
    monkeypatch.setattr('core.partition.ensure_image_size', lambda mgr, size: 0)

@pytest.mark.parametrize('targetKind', ['image', 'sdcard'])
def test_partition_operation(mock_manager, monkeypatch, targetKind):
    mock_manager.is_os_image = lambda: True
    if targetKind == 'image':
        mock_manager.imagePath = "/fake/image.img"
    else:
        mock_manager.devicePath = "/dev/fakecard"
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'console=tty1 rootwait resize\n')

    import core.partition as cp
    ensureImage = Mock(return_value=100 if targetKind == 'image' else 0)
    expandPartition = Mock()
    monkeypatch.setattr(cp, 'ensure_image_size', ensureImage)
    monkeypatch.setattr(cp, 'plan_partition_size', lambda mgr, resizes, additions: (6000000000, set()))
    monkeypatch.setattr(cp, 'expand_partition', expandPartition)
    monkeypatch.setattr(cp, 'add_partition', lambda mgr, lbl, size_mb, fs: "/dev/loop99")
    monkeypatch.setattr(cp, 'resolve_partition_num', lambda mgr, p: 2)
    monkeypatch.setattr(cp, 'check_partition_exists', lambda mgr, lbl: False)

    # Empty fstab to start
    mock_manager.write_file('/etc/fstab', '')

    op = PartitionOperation()

    configs = {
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
    ensureImage.assert_called_once_with(mock_manager, 6000000000)

    # Verify fstab had the data partition added
    fstab_content = mock_manager.read_file('/etc/fstab')
    assert 'LABEL=data' in fstab_content
    assert '/data' in fstab_content

    # Idempotency relies on check_partition_exists and not doing sizes if already done.
    # We will simulate check_partition_exists = True
    monkeypatch.setattr(cp, 'check_partition_exists', lambda mgr, lbl: True)
    ensureImage.return_value = 0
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


def test_total_root_resize_happens_before_home_creation(mock_manager, monkeypatch):
    import core.partition as cp

    mock_manager.write_file('/boot/firmware/cmdline.txt', 'rootwait resize\n')
    mock_manager.write_file('/etc/fstab', '')
    monkeypatch.setattr(cp, 'resolve_partition_num', lambda mgr, p: 2)
    monkeypatch.setattr(cp, 'check_partition_exists', lambda mgr, label: False)
    events = []
    monkeypatch.setattr(cp, 'expand_partition', lambda mgr, num, **kwargs: events.append((num, kwargs)) or True)
    monkeypatch.setattr(cp, 'add_partition', lambda mgr, label, **kwargs: events.append(label))

    record = PartitionOperation().apply(mock_manager, {
        'resize_partitions': [{'mount': '/', 'target_size_mb': 5000}],
        'add_partitions': [{'label': 'home', 'size_mb': 2000}, {'label': 'data', 'size_mb': 1000}],
    })

    assert events == [(2, {'target_size_mb': 5000}), 'home', 'data']
    assert 'Resized partition 2 to 5000MB' in record.currentState


def test_total_root_resize_rejects_existing_later_partitions_before_changes(mock_manager, monkeypatch):
    monkeypatch.setattr('core.partition.resolve_partition_num', lambda mgr, p: 2)
    monkeypatch.setattr('core.partition.plan_partition_size', Mock(side_effect=ValueError('Resize root on a fresh image')))
    ensureImage = Mock()
    monkeypatch.setattr('core.partition.ensure_image_size', ensureImage)

    with pytest.raises(ValueError, match='Resize root on a fresh image'):
        PartitionOperation().apply(mock_manager, {
            'resize_partitions': [{'mount': '/', 'target_size_mb': 5000}],
        })

    assert not mock_manager.exists(DEPLOYMENT_HOLD_PATH)
    ensureImage.assert_not_called()


def test_repeat_layout_skips_existing_partitions_and_satisfied_root_resize(mock_manager, monkeypatch):
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'rootwait\n')
    monkeypatch.setattr('core.partition.resolve_partition_num', lambda mgr, p: 2)
    monkeypatch.setattr('core.partition.check_partition_exists', lambda mgr, label: True)
    plan = Mock(return_value=(8546942976, {2}))
    monkeypatch.setattr('core.partition.plan_partition_size', plan)
    resize = Mock()
    create = Mock()
    monkeypatch.setattr('core.partition.expand_partition', resize)
    monkeypatch.setattr('core.partition.add_partition', create)

    record = PartitionOperation().apply(mock_manager, {
        'resize_partitions': [{'mount': '/', 'target_size_mb': 5000}],
        'add_partitions': [{'label': 'home', 'size_mb': 2000}, {'label': 'data', 'size_mb': 1000}],
    })

    assert plan.call_args.args[2] == []
    resize.assert_not_called()
    create.assert_not_called()
    assert 'already at its requested size' in record.currentState


@pytest.mark.parametrize('sizes', [{'target_size_mb': 0}, {'target_size_mb': 5000, 'size_mb': 1000}])
def test_invalid_total_resize_settings_are_rejected_before_changes(mock_manager, sizes):
    with pytest.raises(ValueError):
        PartitionOperation().apply(mock_manager, {'resize_partitions': [{'mount': '/', **sizes}]})
    assert not mock_manager.exists(DEPLOYMENT_HOLD_PATH)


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
    monkeypatch.setattr(cp, 'get_partitions', lambda mgr: partitions)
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

    # The autouse fixture replaces this lookup for operation tests.
    monkeypatch.setattr(partitionUtils, 'get_partitions', get_partitions)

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


def test_later_home_edits_reach_new_partition_and_survive_reopening(mock_manager, monkeypatch):
    """Simulate mounts with directory links so actual file writes exercise the workflow."""
    import core.partition as cp

    rootPath = Path(mock_manager.mountPath)
    volumePath = rootPath / 'home-volume'
    volumePath.mkdir()
    mock_manager.write_file('/home/pi/.bash_aliases', 'original aliases')
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'rootwait resize\n')
    mock_manager.write_file('/etc/fstab', 'PARTUUID=disk-02 / ext4 defaults 0 1\n')
    mounted = {}

    def run_local(command, sudo=False):
        args = shlex.split(command)
        target = Path(args[-1])
        if args[0] == 'findmnt':
            return CommandResult(mounted.get(str(target), ''), '', 0 if str(target) in mounted else 1)
        if args[0] == 'mkdir':
            target.mkdir(parents=True, exist_ok=True)
        elif args[0] == 'mount':
            assert args[-2] == '/dev/loop7p3'  # Not the old creation-time loop device.
            target.rename(target.with_name(target.name + '.underlying'))
            target.symlink_to(volumePath, target_is_directory=True)
            mounted[str(target)] = args[-2]
        elif args[0] == 'rsync':
            shutil.copytree(args[-2], args[-1], dirs_exist_ok=True)
        elif args[0] == 'umount':
            target.unlink()
            target.with_name(target.name + '.underlying').rename(target)
            del mounted[str(target)]
        elif args[0] == 'rmdir':
            target.rmdir()
        return CommandResult('', '', 0)

    monkeypatch.setattr(mock_manager, 'run_local', run_local)
    monkeypatch.setattr(cp, 'check_partition_exists', lambda mgr, label: False)
    monkeypatch.setattr(cp, 'add_partition', lambda *args, **kwargs: '/dev/loop99p3')
    monkeypatch.setattr(cp, 'get_last_partition', lambda mgr: (3, {'fstype': 'ext4'}))

    record = cp.PartitionOperation().apply(mock_manager, {
        'add_partitions': [{'label': 'home', 'size_mb': 1000, 'copy_source': '/home'}],
    })
    assert not record.errors
    mock_manager.write_file('/home/pi/.bash_aliases', 'configured aliases')
    assert (volumePath / 'pi/.bash_aliases').read_text() == 'configured aliases'
    assert (rootPath / 'home.underlying/pi/.bash_aliases').read_text() == 'original aliases'

    run_local(f'umount {shlex.quote(str(rootPath / "home"))}')
    cp.mount_data_partitions(mock_manager)
    assert mock_manager.read_file('/home/pi/.bash_aliases') == 'configured aliases'
