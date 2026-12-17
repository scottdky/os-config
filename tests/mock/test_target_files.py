"""Target identities and file metadata must never come from the installer host."""

import shlex
import subprocess
from pathlib import Path, PurePosixPath
from unittest.mock import Mock

import pytest

from core.custom_files import CustomFilesOperation
from core.kiosk import KioskOperation, ScreenDimmerOperation
from core.readonly import ReadonlyOperation
from core.serialport import HardwareUart
from lib.config import ConfigSnapshot, ConfigSource
from lib.managers import BaseManager, BaseImageManager, CommandExecutionError, CommandResult, FileMetadata, TargetUser
from lib.operations import OperationBase, run_operations_with_manager


@pytest.fixture
def targetUser(mock_manager):
    mock_manager.accounts['operator'] = 'operator:x:2101:3102:Operator:/srv/operator home:/bin/bash'
    return mock_manager.resolve_user('operator')


def test_resolve_user_uses_target_ids_home_and_primary_group(mock_manager, targetUser):
    assert targetUser == TargetUser('operator', 2101, 3102, PurePosixPath('/srv/operator home'))
    assert ('getent passwd operator', False) in mock_manager.run_history
    mock_manager.accounts['operator'] = 'operator:x:2102:3103:Operator:/srv/new-home:/bin/bash'
    assert mock_manager.resolve_user('operator') == TargetUser('operator', 2102, 3103, PurePosixPath('/srv/new-home'))


def test_live_default_uses_unprivileged_target_login(mock_manager):
    assert mock_manager.resolve_user().name == 'pi'
    assert ('id -un', False) in mock_manager.run_history


def test_home_expansion_stays_under_the_selected_account(mock_manager, targetUser):
    assert mock_manager.target_path('~//settings', targetUser) == targetUser.home / 'settings'
    assert mock_manager.target_path('~', targetUser) == targetUser.home
    with pytest.raises(ValueError, match='without ..'):
        mock_manager.target_path('~/../settings', targetUser)


def test_image_default_prompts_once_but_reloads_account_data(mock_manager, monkeypatch, targetUser):
    mock_manager.is_os_image = lambda: True
    mock_manager._selectedImageUser = None
    select = Mock(side_effect=lambda names, title: names.index('operator'))
    monkeypatch.setattr('lib.managers.base.get_single_selection', select)
    assert mock_manager.resolve_user() == targetUser
    mock_manager.accounts['operator'] = 'operator:x:4101:5102:Operator:/srv/changed:/bin/bash'
    assert mock_manager.resolve_user().uid == 4101
    assert select.call_count == 1
    assert not any(command == 'id -un' for command, _ in mock_manager.run_history)


def test_account_lookup_runs_inside_image_chroot(monkeypatch):
    # Construct without mounts or sudo; retain the real image command routing.
    manager = object.__new__(BaseImageManager)
    BaseManager.__init__(manager)
    manager.mountPath = '/tmp/example-image'
    manager.defaultChrootUser = None
    manager._qemuStaticBinary = 'qemu-aarch64-static'
    run = Mock(return_value=CommandResult('operator:x:2101:3102::/srv/operator:/bin/bash', '', 0))
    monkeypatch.setattr(manager, 'run_local', run)
    assert manager.resolve_user('operator').uid == 2101
    command = shlex.split(run.call_args.args[0])
    assert command[:2] == ['chroot', '/tmp/example-image']
    assert command[-1] == 'getent passwd operator'
    assert run.call_args.kwargs == {'sudo': True}


@pytest.mark.parametrize('name', ['', 1000, '-invalid', 'user;command'])
def test_invalid_account_name_is_rejected(mock_manager, name):
    with pytest.raises(ValueError, match='account/group name'):
        mock_manager.resolve_user(name)


def test_nested_user_directories_do_not_reown_system_ancestors(mock_manager, targetUser):
    path = targetUser.home / 'bin' / 'scripts'
    assert mock_manager.ensure_directory(path, owner=targetUser, mode='0755')
    for directory in [targetUser.home, targetUser.home / 'bin', path]:
        assert mock_manager.file_metadata(directory) == FileMetadata(2101, 3102, 0o755)
    assert mock_manager.file_metadata('/srv').uid == 0
    assert not mock_manager.ensure_directory(path, owner=targetUser, mode='0755')
    assert not any('chown -R' in command for command, _ in mock_manager.run_history)


def test_ownership_repaired_without_rewriting_correct_text(mock_manager, monkeypatch, targetUser):
    path = targetUser.home / 'settings'
    assert mock_manager.write_managed_file(path, 'setting=1\n', owner=targetUser, mode='0600')
    mock_manager.fileOwners[str(path)] = (1000, 1000)
    write = Mock(wraps=mock_manager.write_file)
    monkeypatch.setattr(mock_manager, 'write_file', write)
    assert mock_manager.write_managed_file(path, 'setting=1\n', owner=targetUser, mode='0600')
    assert mock_manager.file_metadata(path) == FileMetadata(2101, 3102, 0o600)
    write.assert_not_called()
    assert not mock_manager.write_managed_file(path, 'setting=1\n', owner=targetUser, mode='0600')


def test_system_file_preserves_owner_group_and_mode_on_update(mock_manager):
    mock_manager.write_file('/etc/existing', 'old')
    mock_manager.fileOwners['/etc/existing'] = (4500, 4600)
    Path(mock_manager._resolve_path('/etc/existing')).chmod(0o640)
    assert mock_manager.write_managed_file('/etc/existing', 'new')
    assert mock_manager.file_metadata('/etc/existing') == FileMetadata(4500, 4600, 0o640)
    assert mock_manager.write_managed_file('/etc/new', 'new')
    assert mock_manager.file_metadata('/etc/new') == FileMetadata(0, 0, 0o644)


def test_custom_files_mix_owners_without_changing_home_expansion(mock_manager, targetUser):
    config = {'user': 'operator', 'files': [
        {'target': '~/.config/tool/user.yaml', 'content': 'user: yes'},
        {'target': '~/.config/tool/root.yaml', 'owner': 'root', 'content': 'locked: yes'},
        {'target': '~/shared', 'group': 'staff', 'content': 'shared'},
        {'target': '~/.other', 'user': 'pi', 'content': 'other user'},
        {'target': '/etc/tool/settings', 'owner': 'root', 'content': 'system'},
    ]}
    op = CustomFilesOperation()
    record = op.apply(mock_manager, config)
    assert record.changed and not record.errors
    assert mock_manager.file_metadata(targetUser.home / '.config/tool/user.yaml') == FileMetadata(2101, 3102, 0o644)
    assert mock_manager.file_metadata(targetUser.home / '.config/tool/root.yaml') == FileMetadata(0, 0, 0o644)
    assert mock_manager.file_metadata(targetUser.home / '.config/tool').uid == 2101
    assert mock_manager.file_metadata(targetUser.home / 'shared').gid == 50
    assert mock_manager.file_metadata('/home/pi/.other').uid == 1000
    assert mock_manager.file_metadata('/etc/tool/settings').uid == 0
    assert not mock_manager.exists('/root/.config/tool/root.yaml')
    repeated = op.apply(mock_manager, config)
    assert not repeated.changed and not repeated.errors


def test_offline_system_files_do_not_prompt_for_home_account(mock_manager, monkeypatch):
    mock_manager.is_os_image = lambda: True
    monkeypatch.setattr(mock_manager, 'resolve_user', Mock(side_effect=AssertionError('Unexpected user lookup')))
    record = CustomFilesOperation().apply(mock_manager, {'files': [{'target': '/etc/example', 'content': 'value'}]})
    assert record.changed and not record.errors


@pytest.mark.parametrize('option', [{'owner': 'missing'}, {'group': 'missing'}])
def test_unknown_owner_or_group_fails_before_writing(mock_manager, option):
    with pytest.raises(CommandExecutionError):
        mock_manager.write_managed_file('/etc/not-created', 'text', **option)
    assert not mock_manager.exists('/etc/not-created')


def test_read_failure_does_not_overwrite_existing_file(mock_manager):
    mock_manager.write_file('/etc/existing', 'keep')
    mock_manager.mock_run_results['cat -- /etc/existing'] = CommandResult('', 'Permission denied', 1)
    with pytest.raises(CommandExecutionError, match='Permission denied'):
        mock_manager.write_managed_file('/etc/existing', 'new')
    assert mock_manager.read_file('/etc/existing') == 'keep'


def test_failed_copy_cannot_be_reported_as_success(mock_manager, monkeypatch):
    monkeypatch.setattr(mock_manager, 'write_file', lambda *args, **kwargs: None)
    with pytest.raises(CommandExecutionError):
        mock_manager.write_managed_file('/etc/missing', 'new')


def test_protected_home_uses_target_metadata_not_host_visibility(mock_manager, monkeypatch, targetUser):
    path = targetUser.home / 'private'
    mock_manager.write_managed_file(path, 'existing', owner=targetUser, mode='0600')
    mock_manager.ensure_directory(targetUser.home, owner=targetUser, mode='0700')
    # Model the desktop or SFTP account being unable to stat inside this home.
    monkeypatch.setattr(mock_manager, 'exists', lambda path: False)
    assert not mock_manager.write_managed_file(path, 'existing', owner=targetUser)
    assert mock_manager.write_managed_file(path, 'updated', owner=targetUser)
    assert mock_manager.file_metadata(path) == FileMetadata(2101, 3102, 0o600)
    assert mock_manager.file_metadata(targetUser.home) == FileMetadata(2101, 3102, 0o700)


@pytest.mark.parametrize('operation', [CustomFilesOperation, KioskOperation, ScreenDimmerOperation, ReadonlyOperation, HardwareUart])
def test_account_config_inheritance_without_early_lookup(mock_manager, monkeypatch, operation):
    op = operation()
    monkeypatch.setattr(mock_manager, 'resolve_user', Mock(side_effect=AssertionError('Early account lookup')))
    for values, expected in [({}, 'operator'), ({'user': 'other'}, 'other'), ({'user': None}, None)]:
        snapshot = ConfigSnapshot([ConfigSource('/root/config.yaml', 'root', {
            'target': {'user': 'operator'}, op.moduleName: {'loading_style': 'spinner', 'enable_uart': True, **values},
        })])
        assert op.gather_config(mock_manager, configSnapshot=snapshot)['user'] == expected


def test_account_resolved_after_earlier_rename_in_same_recipe(mock_manager):
    class RenameOperation(OperationBase):
        def __init__(self):
            super().__init__('example', 'rename', {})

        def prompt_missing_values(self, *args):
            return {}

        def apply(self, mgr, configs):
            mgr.accounts['renamed'] = 'renamed:x:2101:3102::/srv/renamed:/bin/bash'
            return True

    snapshot = ConfigSnapshot([ConfigSource('/root/config.yaml', 'root', {
        'target': {'user': 'renamed'},
        'custom_files': {'files': [{'target': '~/settings', 'content': 'ok'}]},
    })])
    report = run_operations_with_manager(mock_manager, [RenameOperation(), CustomFilesOperation()], 'example',
                                         configSnapshot=snapshot)
    assert not report.hasErrors
    assert mock_manager.file_metadata('/srv/renamed/settings') == FileMetadata(2101, 3102, 0o644)


def test_kiosk_and_dimmer_render_target_account_and_repair_ownership(mock_manager, monkeypatch, targetUser):
    monkeypatch.setattr(mock_manager, 'install_pkg', lambda name: False)
    kiosk = KioskOperation()
    assert kiosk._setup_services(mock_manager, {'user': 'operator'})
    service = mock_manager.read_file('/etc/systemd/system/kiosk.service')
    assert 'User=operator\n' in service
    assert '/run/user/2101/bus' in service
    assert '"/srv/operator home/bin/scripts/startkiosk.sh"' in service
    assert '{{' not in service and '/home/pi' not in service and '/run/user/1000' not in service
    assert mock_manager.file_metadata('/etc/systemd/system/kiosk.service') == FileMetadata(0, 0, 0o644)
    script = mock_manager.read_file(str(targetUser.home / 'bin/scripts/startkiosk.sh'))
    assert "SCRIPTS_DIR='/srv/operator home/bin/scripts'" in script
    checked = subprocess.run(['bash', '-n'], input=script, text=True, capture_output=True)
    assert checked.returncode == 0, checked.stderr
    assert not kiosk._setup_services(mock_manager, {'user': 'operator'})

    dimmer = ScreenDimmerOperation()
    record = dimmer.apply(mock_manager, {'user': 'operator'})
    assert record.changed and not record.errors
    assert 'video' in mock_manager.memberships['operator']
    for name, mode in [('startkiosk.sh', 0o755), ('startdimmer.py', 0o755), ('loading.html', 0o644)]:
        assert mock_manager.file_metadata(targetUser.home / 'bin/scripts' / name) == FileMetadata(2101, 3102, mode)
    configPath = targetUser.home / '.config/kiosk/dimmer.json'
    assert mock_manager.file_metadata(configPath) == FileMetadata(2101, 3102, 0o644)
    repeated = dimmer.apply(mock_manager, {'user': 'operator'})
    assert not repeated.changed and not repeated.errors
    mock_manager.fileOwners[str(targetUser.home / 'bin/scripts/startdimmer.py')] = (0, 0)
    mock_manager.fileOwners[str(configPath)] = (0, 0)
    repaired = dimmer.apply(mock_manager, {'user': 'operator'})
    assert repaired.changed and not repaired.errors
    assert mock_manager.file_metadata(configPath) == FileMetadata(2101, 3102, 0o644)


def test_readonly_uses_selected_account_for_prompt_and_sudoers(mock_manager, monkeypatch, targetUser):
    bashrc = str(targetUser.home / '.bashrc')
    policy = '/etc/sudoers.d/010_operator-nopasswd'
    mock_manager.write_file(bashrc, '# User settings\n')
    mock_manager.write_file(policy, 'operator ALL=(ALL) NOPASSWD: ALL\n')
    mock_manager.write_file('/etc/sudoers.d/010_pi-nopasswd', 'pi ALL=(ALL) NOPASSWD: ALL\n')
    op = ReadonlyOperation()
    assert op._setup_prompt(mock_manager, targetUser)
    assert mock_manager.file_metadata(bashrc).uid == 2101
    assert mock_manager.file_metadata(targetUser.home / '.bash_prompt.py') == FileMetadata(2101, 3102, 0o755)
    assert not op._setup_prompt(mock_manager, targetUser)
    assert op._add_bash_commands(mock_manager, targetUser)
    assert mock_manager.read_file(policy).startswith('#operator ALL=(ALL) NOPASSWD: ALL\n')
    assert mock_manager.file_metadata(policy) == FileMetadata(0, 0, 0o440)
    assert mock_manager.file_metadata('/usr/local/bin/rw') == FileMetadata(0, 0, 0o700)
    assert mock_manager.read_file('/etc/sudoers.d/010_pi-nopasswd') == 'pi ALL=(ALL) NOPASSWD: ALL\n'
    assert not op._add_bash_commands(mock_manager, targetUser)
    chromium = str(targetUser.home / '.config/chromium')
    Path(mock_manager._resolve_path(chromium)).mkdir(parents=True)
    quotedChromium = shlex.quote(chromium)
    mock_manager.mock_run_results[f'test -L {quotedChromium}'] = CommandResult('', '', 1)
    monkeypatch.setattr(mock_manager, 'exists', lambda path: False)
    op._setup_symlinks(mock_manager, targetUser)
    assert (f'mv {quotedChromium} {shlex.quote(chromium + ".bck")}', True) in mock_manager.run_history


def test_serial_group_uses_selected_user_and_skips_lookup_when_disabled(mock_manager, monkeypatch, targetUser):
    mock_manager.write_file('/boot/firmware/config.txt', 'enable_uart=0\n')
    op = HardwareUart()
    assert op.apply(mock_manager, {'user': 'operator', 'enable_uart': True}).changed
    assert 'dialout' in mock_manager.memberships['operator']
    assert 'dialout' not in mock_manager.memberships['pi']
    assert not op.apply(mock_manager, {'user': 'operator', 'enable_uart': True}).changed
    monkeypatch.setattr(mock_manager, 'resolve_user', Mock(side_effect=AssertionError('Unexpected lookup')))
    assert op.apply(mock_manager, {'enable_uart': False}).changed
