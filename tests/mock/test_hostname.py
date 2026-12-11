from pathlib import Path
import shlex

import pytest
from core.hostname import HostnameOperation, UsernameOperation, PasswordOperation
from lib.managers.base import CommandResult
from lib.config import ConfigSnapshot, ConfigSource
from lib.orchestration import run_operations_with_manager

def test_hostname_operation_offline_image(mock_manager):
    # Mock offline image
    mock_manager.is_os_image = lambda: True

    mock_manager.write_file('/etc/hostname', 'oldhost\n')
    mock_manager.write_file('/etc/hosts', '127.0.0.1\tlocalhost\n127.0.1.1\toldhost\n')

    op = HostnameOperation()
    record = op.apply(mock_manager, {"hostname": "newhost"})
    assert record.changed is True
    assert mock_manager.read_file('/etc/hostname').strip() == 'newhost'
    assert 'newhost' in mock_manager.read_file('/etc/hosts')
    assert 'oldhost' not in mock_manager.read_file('/etc/hosts')

    # Test idempotency
    record = op.apply(mock_manager, {"hostname": "newhost"})
    assert record.changed is False

def test_hostname_operation_live_pi(mock_manager):
    mock_manager.is_os_image = lambda: False
    mock_manager.is_raspi_os = lambda: True

    # Mock current hostname command
    mock_manager.mock_run_results['cat /etc/hostname'] = CommandResult('oldhost\n', '', 0)

    op = HostnameOperation()
    record = op.apply(mock_manager, {"hostname": "newhost"})

    # We expect raspi-config to have been run
    assert any(cmd for cmd, _ in mock_manager.run_history if 'raspi-config nonint do_hostname newhost' in cmd)
    # The manager's sed commands for hostname might not run directly inside if live pi, it relies on raspi-config
    # Our mock cat still returns 'oldhost', so the verify check will fail and mark it as error, but let's change mock run results
    # so the verification passes.

def test_hostname_operation_live_pi_verify(mock_manager):
    mock_manager.is_os_image = lambda: False
    mock_manager.is_raspi_os = lambda: True

    call_count = [0]
    def mock_run(command, sudo=False):
        if command == 'cat /etc/hostname':
            call_count[0] += 1
            if call_count[0] == 1:
                return CommandResult('oldhost\n', '', 0)
            else:
                return CommandResult('newhost\n', '', 0)
        return CommandResult('', '', 0)

    mock_manager.run = mock_run

    op = HostnameOperation()
    record = op.apply(mock_manager, {"hostname": "newhost"})
    assert record.changed is True
    assert not record.errors

def test_username_operation(mock_manager):
    # Mock getent passwd
    mock_manager.mock_run_results["getent passwd | awk -F: '$3 >= 1000 && $3 < 65534 {print $1}'"] = CommandResult("olduser\n", "", 0)

    op = UsernameOperation()
    record = op.apply(mock_manager, {"username": "newuser"})

    assert record.changed is True
    assert any(cmd for cmd, _ in mock_manager.run_history if 'usermod -m -l newuser -d /home/newuser olduser' in cmd)

    # Idempotency
    mock_manager.mock_run_results["getent passwd | awk -F: '$3 >= 1000 && $3 < 65534 {print $1}'"] = CommandResult("newuser\n", "", 0)
    record2 = op.apply(mock_manager, {"username": "newuser"})
    assert record2.changed is False

def test_password_operation(mock_manager):
    mock_manager.mock_run_results["getent passwd | awk -F: '$3 >= 1000 && $3 < 65534 {print $1}'"] = CommandResult("testuser\n", "", 0)

    op = PasswordOperation()
    record = op.apply(mock_manager, {"password": "newpass"})

    assert record.changed is True
    assert any(cmd for cmd, _ in mock_manager.run_history if "printf '%s\\n' testuser:newpass | chpasswd" in cmd)
    assert not any('userconf-pi/userconf' in cmd for cmd, _ in mock_manager.run_history)
    # Passwords don't have standard idempotency checks via chpasswd

@pytest.mark.parametrize('userName', ['pi', 'scott'])
def test_password_prompt_names_current_user(mock_manager, monkeypatch, userName):
    monkeypatch.setattr(UsernameOperation, 'get_current_user', lambda mgr: userName)
    prompts = []
    monkeypatch.setattr('getpass.getpass', lambda prompt: prompts.append(prompt) or 'newpass')

    result = PasswordOperation().prompt_missing_values(mock_manager, {'password': {}}, {})

    assert result == {'password': 'newpass'}
    assert prompts == [f'Enter password for user ({userName}) (press Enter to keep current password): ',
                       'Confirm value: ']


def test_password_enter_keeps_existing_password(mock_manager, monkeypatch):
    monkeypatch.setattr(UsernameOperation, 'get_current_user', lambda mgr: 'pi')
    snapshot = ConfigSnapshot([ConfigSource('<test>', 'root', {'hostname': {'password': ''}})])
    prompts = []
    monkeypatch.setattr('getpass.getpass', lambda prompt: prompts.append(prompt) or '')

    report = run_operations_with_manager(mock_manager, [PasswordOperation()], 'password', configSnapshot=snapshot)

    assert len(prompts) == 1
    assert len(report.records) == 1
    assert not report.records[0].changed
    assert not report.records[0].errors
    assert 'Password unchanged for user pi' in report.records[0].currentState
    assert not any('chpasswd' in cmd or 'userconf-pi' in cmd for cmd, _ in mock_manager.run_history)


def test_password_pending_pios_setup_requires_new_password(mock_manager, monkeypatch):
    mock_manager.is_raspi_os = lambda: True
    mock_manager.write_file('/etc/ssh/sshd_config.d/rename_user.conf', 'pending')
    monkeypatch.setattr(UsernameOperation, 'get_current_user', lambda mgr: 'pi')
    answers = iter(['', 'newpass', 'mismatch', 'newpass', 'newpass'])
    prompts = []
    monkeypatch.setattr('getpass.getpass', lambda prompt: prompts.append(prompt) or next(answers))

    result = PasswordOperation().prompt_missing_values(mock_manager, {'password': ''}, {})

    assert result == {'password': 'newpass'}
    assert prompts == ['Enter password for user (pi): ', 'Enter password for user (pi): ',
                       'Confirm value: ', 'Enter password for user (pi): ', 'Confirm value: ']


@pytest.mark.parametrize('shell, clearBanner', [('/bin/bash', True), ('/usr/sbin/nologin', True), ('/bin/bash', False)])
def test_password_completes_pending_pios_setup_and_verifies_result(mock_manager, monkeypatch, shell, clearBanner):
    marker = '/etc/ssh/sshd_config.d/rename_user.conf'
    mock_manager.write_file(marker, 'Banner /usr/share/userconf-pi/sshd_banner\n')
    mock_manager.write_file('/usr/lib/userconf-pi/userconf', '#!/bin/sh\n')
    commands = []
    password = "a'quoted$pass\\word"

    def run(command, sudo=False):
        commands.append(command)
        if command.startswith('/usr/lib/userconf-pi/userconf '):
            assert shlex.split(command) == ['/usr/lib/userconf-pi/userconf', 'pi', 'pi', '']
            assert sudo
            assert commands[0].endswith('| chpasswd')
            if clearBanner:
                Path(mock_manager._resolve_path(marker)).unlink()
        if command == 'getent passwd pi':
            return CommandResult(f'pi:x:1000:1000::/home/pi:{shell}\n', '', 0)
        return CommandResult('', '', 0)

    monkeypatch.setattr(mock_manager, 'run', run)
    if shell == '/bin/bash' and clearBanner:
        record = PasswordOperation.set_pass(mock_manager, 'pi', password)
        assert record.changed and not record.errors
        assert password not in str(record)
    else:
        with pytest.raises(RuntimeError, match='did not enable bash and clear'):
            PasswordOperation.set_pass(mock_manager, 'pi', password)
    assert shlex.split(commands[0]) == ['printf', '%s\\n', f'pi:{password}', '|', 'chpasswd']


def test_password_does_not_enable_login_when_password_change_fails(mock_manager, monkeypatch):
    mock_manager.write_file('/etc/ssh/sshd_config.d/rename_user.conf', 'pending')
    commands = []

    def run(command, sudo=False):
        commands.append(command)
        return CommandResult('', 'password update failed', 1)

    monkeypatch.setattr(mock_manager, 'run', run)
    record = PasswordOperation.set_pass(mock_manager, 'pi', 'newpass')

    assert not record.changed
    assert record.errors == ['password update failed']
    assert len(commands) == 1


def test_missing_initial_user_setup_helper_reports_failure(mock_manager):
    mock_manager.write_file('/etc/ssh/sshd_config.d/rename_user.conf', 'pending')
    with pytest.raises(RuntimeError, match='userconf is missing'):
        PasswordOperation.set_pass(mock_manager, 'pi', 'newpass')

@pytest.mark.parametrize("is_image,is_raspi", [(True, True), (True, False), (False, True), (False, False)])
def test_hostname_four_states(is_image, is_raspi, mock_manager):
    mock_manager.is_os_image = lambda: is_image
    mock_manager.is_raspi_os = lambda: is_raspi

    mock_manager.write_file('/etc/hostname', 'testhost\n')
    mock_manager.write_file('/etc/hosts', '127.0.1.1\ttesthost\n')

    # Mock cat so we ensure it doesn't fail on verify
    original_run = mock_manager.run
    call_count = [0]
    def mock_run(command, sudo=False):
        if command == 'cat /etc/hostname':
            call_count[0] += 1
            if call_count[0] == 1:
                return CommandResult('testhost\n', '', 0)
            return CommandResult('newhost\n', '', 0)
        return original_run(command, sudo=sudo)
    mock_manager.run = mock_run

    op = HostnameOperation()
    op.apply(mock_manager, {"hostname": "newhost"})

    history = [cmd for cmd, _ in mock_manager.run_history]

    if is_image:
        assert mock_manager.read_file('/etc/hostname').strip() == 'newhost'
        assert 'newhost' in mock_manager.read_file('/etc/hosts')
    elif is_raspi:
        assert 'raspi-config nonint do_hostname newhost' in history
    else:
        assert 'hostnamectl set-hostname newhost' in history
        # verify sed also fired for hosts
        assert 'newhost' in mock_manager.read_file('/etc/hosts')
