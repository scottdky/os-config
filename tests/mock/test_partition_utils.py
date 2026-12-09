"""Partition geometry and offline mounts, with all host commands mocked."""

from contextlib import nullcontext
import shlex
from unittest.mock import Mock

import pytest

from lib import partition_utils as partitions
from lib.managers.base import CommandResult
from lib.managers.image import ImageFileManager, SDCardManager


pytestmark = pytest.mark.mock


@pytest.mark.parametrize('disk, expected', [
    ('/dev/loop7', '/dev/loop7p3'), ('/dev/mmcblk0', '/dev/mmcblk0p3'),
    ('/dev/nvme0n1', '/dev/nvme0n1p3'), ('/dev/sdb', '/dev/sdb3'),
])
def test_partition_creation_formats_the_correct_device(monkeypatch, disk, expected):
    monkeypatch.setattr(partitions, 'target_block_device', lambda mgr: nullcontext(disk))
    commands = []

    def run_local(command, sudo=False):
        commands.append(command)
        if command.endswith('unit B print'):
            table = f'BYT;\n{disk}:8000000000B:scsi:512:512:msdos::;\n2:1048576B:2499999999B:2498951424B:ext4::;\n'
            if any('mkpart' in cmd for cmd in commands):
                table += '3:2500853760B:3500853759B:1000000000B:ext4::;\n'
            return CommandResult(table, '', 0)
        return CommandResult('', '', 0)

    manager = Mock(run_local=run_local)
    assert partitions.add_partition(manager, 'home', 1000) == expected
    assert f'parted -s {disk} mkpart primary ext4 2500853760B 3500853759B' in commands
    assert commands[-1] == f'mkfs.ext4 -F -L home {expected}'


@pytest.mark.parametrize('fsckStatus', [0, 1, 4])
def test_resize_uses_bytes_and_stops_after_failed_filesystem_check(monkeypatch, fsckStatus):
    monkeypatch.setattr(partitions, 'target_block_device', lambda mgr: nullcontext('/dev/mmcblk0'))
    commands = []

    def run_local(command, sudo=False):
        commands.append(command)
        if command == 'parted -sm /dev/mmcblk0 unit B print':
            return CommandResult('BYT;\n/dev/mmcblk0:8000000000B:scsi:512:512:msdos::;\n'
                                 '2:545259520B:3112173567B:2566914048B:ext4::;\n', '', 0)
        if command.startswith('e2fsck '):
            return CommandResult('', 'filesystem check result', fsckStatus)
        return CommandResult('', '', 0)

    manager = Mock(run_local=run_local)
    if fsckStatus == 4:
        with pytest.raises(RuntimeError, match='e2fsck'):
            partitions.expand_partition(manager, 2, 250)
        assert not any(command.startswith('resize2fs ') for command in commands)
    else:
        partitions.expand_partition(manager, 2, 250)
        assert commands[-1] == 'resize2fs /dev/mmcblk0p2'
    assert 'parted -s /dev/mmcblk0 resizepart 2 3362173951B' in commands


def test_format_failure_stops_partition_creation(monkeypatch):
    monkeypatch.setattr(partitions, 'target_block_device', lambda mgr: nullcontext('/dev/sdb'))
    monkeypatch.setattr(partitions, '_read_partition_table', Mock(side_effect=[
        {'size': 8000000000, 'sector_size': 512, 'partitions': {2: {'start': 1048576, 'end': 2500000000}}},
        {'partitions': {2: {}, 3: {}}},
    ]))

    def run_local(command, sudo=False):
        return CommandResult('', 'format failed', 1 if command.startswith('mkfs.') else 0)

    with pytest.raises(RuntimeError, match='format failed'):
        partitions.add_partition(Mock(run_local=run_local), 'home', 1000)


@pytest.mark.parametrize('currentSize, expectedChange', [(2566914048, True), (5000000000, False), (6000000000, None)])
def test_total_resize_uses_partition_size_not_disk_offset(monkeypatch, currentSize, expectedChange):
    monkeypatch.setattr(partitions, 'target_block_device', lambda mgr: nullcontext('/dev/loop7'))
    commands = []
    start = 545259520

    def run_local(command, sudo=False):
        commands.append(command)
        if command.endswith('unit B print'):
            return CommandResult('BYT;\n/dev/loop7:8000000000B:scsi:512:512:msdos::;\n'
                                 f'2:{start}B:{start + currentSize - 1}B:{currentSize}B:ext4::;\n', '', 0)
        return CommandResult('', '', 0)

    manager = Mock(run_local=run_local)
    if expectedChange is None:
        with pytest.raises(ValueError, match='Shrinking partitions is not supported'):
            partitions.expand_partition(manager, 2, target_size_mb=5000)
    else:
        assert partitions.expand_partition(manager, 2, target_size_mb=5000) is expectedChange
    if expectedChange:
        assert 'parted -s /dev/loop7 resizepart 2 5545259519B' in commands
        assert commands[-2:] == ['e2fsck -p -f /dev/loop7p2', 'resize2fs /dev/loop7p2']
    else:
        assert len(commands) == 1


def test_mount_identifier_is_resolved_on_host_without_chroot_proc():
    manager = Mock(mountPath='/tmp/prepared image')
    manager.run_local.return_value = CommandResult('/dev/loop7p2\n', '', 0)

    assert partitions.resolve_partition_num(manager, {'mount': '/'}) == 2
    manager.run.assert_not_called()
    manager.run_local.assert_called_once_with(
        "findmnt -n -o SOURCE --mountpoint '/tmp/prepared image/'", sudo=True,
    )


@pytest.mark.parametrize('mounted', [False, True])
def test_image_metadata_reuses_mounted_loop_without_detaching_it(mounted):
    manager = Mock(spec=ImageFileManager)
    manager.imagePath = '/tmp/prepared image.img'
    manager.mountPath = '/tmp/prepared root'
    commands = []

    def run_local(command, sudo=False):
        commands.append(command)
        if command.startswith('findmnt '):
            return CommandResult('/dev/loop7p2\n' if mounted else '', '', 0 if mounted else 1)
        if command.startswith('lsblk '):
            return CommandResult('loop7\n', '', 0)
        if command.startswith('losetup -P'):
            return CommandResult('/dev/loop8\n', '', 0)
        return CommandResult('', '', 0)

    manager.run_local = run_local
    with partitions.target_block_device(manager) as disk:
        assert disk == ('/dev/loop7' if mounted else '/dev/loop8')
    if mounted:
        assert not any(command.startswith('losetup ') for command in commands)
    else:
        assert commands[-2:] == ["losetup -P -f --show '/tmp/prepared image.img'", 'losetup -d /dev/loop8']


@pytest.mark.parametrize('source', ['LABEL=home', 'UUID=home-id', 'PARTUUID=disk-03'])
def test_existing_data_partitions_mount_inside_target_from_its_own_disk(mock_manager, monkeypatch, source):
    mock_manager.mountPath = mock_manager.tmp_path
    mock_manager._mountedByUs = {}
    mock_manager.write_file('/etc/fstab',
                            f'PARTUUID=disk-02 / ext4 defaults 0 1\n{source} /home ext4 defaults 0 2\n'
                            'LABEL=data /data ext4 defaults 0 2\ntmpfs /tmp tmpfs defaults 0 0\n')
    monkeypatch.setattr(partitions, 'get_partitions', lambda mgr: [
        {'name': 'loop7p3', 'label': 'home', 'uuid': 'home-id', 'partuuid': 'disk-03'},
        {'name': 'loop7p4', 'label': 'data'},
    ])
    mounted = {}
    mountCommands = []

    def run_local(command, sudo=False):
        args = shlex.split(command)
        target = args[-1]
        if args[0] == 'findmnt':
            return CommandResult(mounted.get(target, ''), '', 0 if target in mounted else 1)
        if args[0] == 'mount':
            mounted[target] = args[-2]
            mountCommands.append(args)
        return CommandResult('', '', 0)

    monkeypatch.setattr(mock_manager, 'run_local', run_local)
    partitions.mount_data_partitions(mock_manager)
    partitions.mount_data_partitions(mock_manager)

    assert mountCommands == [
        ['mount', '-o', 'rw', '/dev/loop7p3', f'{mock_manager.mountPath}/home'],
        ['mount', '-o', 'rw', '/dev/loop7p4', f'{mock_manager.mountPath}/data'],
    ]


def test_copy_failure_unmounts_temporary_partition_and_reports_error(mock_manager, monkeypatch):
    mock_manager.mountPath = mock_manager.tmp_path
    commands = []

    def run_local(command, sudo=False):
        commands.append(shlex.split(command))
        return CommandResult('', 'copy failed', 1 if command.startswith('rsync ') else 0)

    monkeypatch.setattr(mock_manager, 'run_local', run_local)
    with pytest.raises(RuntimeError, match='copy failed'):
        partitions.copy_partition_contents(mock_manager, '/dev/loop7p3', 'home', '/home')

    assert commands[-1] == ['umount', f'{mock_manager.mountPath}/mnt/tmp_migrate_home']
    assert commands[-2] == ['rsync', '-aHAX', '--numeric-ids', f'{mock_manager.mountPath}/home/',
                            f'{mock_manager.mountPath}/mnt/tmp_migrate_home/']


def test_manager_mounts_data_on_open_and_after_partition_changes(monkeypatch):
    monkeypatch.setattr(ImageFileManager, 'validate_sudo', lambda self: CommandResult('', '', 0))
    manager = ImageFileManager('/tmp/image.img')
    events = []
    monkeypatch.setattr(manager, '_validate_target', lambda: None)
    monkeypatch.setattr(manager, '_perform_mount', lambda: events.append('root mounted'))
    monkeypatch.setattr(manager, '_setup_qemu', lambda: events.append('qemu ready'))
    monkeypatch.setattr(manager, '_undo_ldpreload_hack', lambda: None)
    monkeypatch.setattr(manager, '_perform_unmount', lambda **kwargs: CommandResult('', '', 0))
    monkeypatch.setattr(manager, '_is_mount_active', lambda: False)
    monkeypatch.setattr(partitions, 'mount_data_partitions', lambda mgr: events.append('data mounted'))

    manager.__enter__()
    with manager.temporarily_unmounted():
        events.append('partition changes')

    assert events == ['root mounted', 'qemu ready', 'data mounted', 'partition changes',
                      'root mounted', 'qemu ready', 'data mounted']


@pytest.mark.parametrize('unmountStatus, stillMounted', [(1, False), (0, True)])
def test_manager_stops_before_geometry_changes_if_unmount_fails(monkeypatch, unmountStatus, stillMounted):
    monkeypatch.setattr(ImageFileManager, 'validate_sudo', lambda self: CommandResult('', '', 0))
    manager = ImageFileManager('/tmp/image.img')
    monkeypatch.setattr(manager, '_undo_ldpreload_hack', lambda: None)
    monkeypatch.setattr(manager, '_perform_unmount', lambda **kwargs: CommandResult('', 'busy', unmountStatus))
    monkeypatch.setattr(manager, '_is_mount_active', lambda: stillMounted)

    with pytest.raises(RuntimeError, match='Cannot change partitions'):
        with manager.temporarily_unmounted():
            pytest.fail('Partition changes must not run while mounted.')
