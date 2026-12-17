import pytest
import io
import shlex
import subprocess
from types import SimpleNamespace
from lib.managers.remote import SSHManager
from lib.managers.base import CommandExecutionError, CommandResult
import paramiko
import socket
from core.deployment import DEPLOYMENT_HOLD_PATH, DeploymentFinalizeOperation

@pytest.fixture
def ssh_manager(monkeypatch):
    monkeypatch.setattr('lib.managers.base.BaseManager.validate_sudo', lambda self: CommandResult("", "", 0))
    class MockSSHClient:
        def __init__(self):
            self.closed = False
            self.connect_calls = []
            self.sftp_closed = False

            def mock_sftp_close(s):
                self.sftp_closed = True

            self.sftp_mock = type('obj', (), {'put': lambda self, s, d: None, 'get': lambda self, s, d: None, 'close': mock_sftp_close})()

        def set_missing_host_key_policy(self, policy):
            pass
        def connect(self, **kwargs):
            self.connect_calls.append(kwargs)
        def close(self):
            self.closed = True
        def open_sftp(self):
            return self.sftp_mock
        def exec_command(self, cmd):
            class MockInput(io.StringIO):
                def close(self):
                    self.submitted = self.getvalue()
                    super().close()

            stdin = MockInput()
            self.last_stdin = stdin

            def exit_status():
                assert stdin.closed, 'SSH input must send EOF before waiting for sudo.'
                return 0

            stdout = SimpleNamespace(channel=SimpleNamespace(recv_exit_status=exit_status),
                                     read=lambda: b'out')
            stderr = type('obj', (), {'read': lambda *args, **kwargs: b"err"})()
            return (stdin, stdout, stderr)

    monkeypatch.setattr(paramiko, 'SSHClient', MockSSHClient)

    mgr = SSHManager(hostName="dummy", userName="pi")
    return mgr

def test_ssh_manager_connect(ssh_manager, monkeypatch):
    with ssh_manager as m:
        assert m.client.connect_calls
        assert m.sftp is not None
        mock_client = m.client
    assert mock_client.closed
    assert mock_client.sftp_closed


@pytest.mark.parametrize('password', [None, 'pi-test-password'])
def test_finalize_over_ssh_only_removes_marker(ssh_manager, monkeypatch, password):
    if password is not None:
        ssh_manager.connect_kwargs['password'] = password
    files = {DEPLOYMENT_HOLD_PATH}
    commands = []
    original_exec = ssh_manager.client.exec_command

    def stat(path):
        if path not in files:
            raise FileNotFoundError(path)
        return object()

    def exec_command(command):
        commands.append(command)
        args = shlex.split(command)
        sudo_options = ['-S', '-p', ''] if password is not None else ['-n']
        assert args[:-1] == ['sudo', *sudo_options, '--', '/bin/bash', '-c']
        assert args[-1] == f'exec </dev/null\nrm -- {DEPLOYMENT_HOLD_PATH}'
        stdin, stdout, stderr = original_exec(command)
        original_exit_status = stdout.channel.recv_exit_status

        def authenticated_exit_status():
            result = original_exit_status()
            assert stdin.submitted == (password + '\n' if password else '')
            files.remove(DEPLOYMENT_HOLD_PATH)
            return result

        stdout.channel.recv_exit_status = authenticated_exit_status
        return stdin, stdout, stderr

    monkeypatch.setattr(ssh_manager.client.sftp_mock, 'stat', stat, raising=False)
    monkeypatch.setattr(ssh_manager.client, 'exec_command', exec_command)
    with ssh_manager as manager:
        operation = DeploymentFinalizeOperation()
        assert operation.is_manager_compatible(manager) == (True, '')
        assert operation.apply(manager, {}).changed
        assert not operation.apply(manager, {}).changed

    assert not files
    assert len(commands) == 1


def test_ssh_name_resolution_failure_is_actionable_and_closes_client(ssh_manager, monkeypatch):
    ssh_manager.connect_kwargs['password'] = 'example-secret'

    def fail_lookup(**kwargs):
        raise socket.gaierror(socket.EAI_AGAIN, 'Temporary failure in name resolution')

    monkeypatch.setattr(ssh_manager.client, 'connect', fail_lookup)

    with pytest.raises(ConnectionError) as error:
        with ssh_manager:
            pytest.fail('Cannot enter a session when hostname lookup fails.')

    assert "Cannot resolve SSH hostname 'dummy'" in str(error.value)
    assert '.local hostname or its IP address' in str(error.value)
    assert 'Temporary failure in name resolution' in str(error.value)
    assert 'example-secret' not in str(error.value)
    assert ssh_manager.client.closed
    assert ssh_manager.sftp is None

def test_ssh_manager_run(ssh_manager, monkeypatch):
    calls = []
    original_exec = ssh_manager.client.exec_command
    def mock_exec_command(cmd):
        calls.append(cmd)
        return original_exec(cmd)

    monkeypatch.setattr(ssh_manager.client, 'exec_command', mock_exec_command)

    result = ssh_manager.run("echo hello")
    assert result.returnCode == 0
    assert result.stdout == "out"
    assert result.stderr == "err"

    assert len(calls) == 1
    assert "echo hello" in calls[0]
    assert ssh_manager.client.last_stdin.submitted == ''


def test_ssh_sudo_password_only_goes_to_stdin(ssh_manager, monkeypatch, capsys):
    password = " spaces '$; password "
    ssh_manager.connect_kwargs['password'] = password
    commands = []
    original_exec = ssh_manager.client.exec_command

    def exec_command(command):
        commands.append(command)
        return original_exec(command)

    monkeypatch.setattr(ssh_manager.client, 'exec_command', exec_command)
    ssh_manager.run('cat; printf done', sudo=True)

    assert ssh_manager.client.last_stdin.submitted == password + '\n'
    assert password not in commands[0]
    assert password not in capsys.readouterr().out

    # Simulate passwordless sudo leaving the password unread. Execute only
    # the harmless child shell, without sudo or any SSH connection.
    args = shlex.split(commands[0])
    child = subprocess.run(args[args.index('/bin/bash'):], input=password + '\n',
                           text=True, capture_output=True, timeout=5, check=True)
    assert child.stdout == 'done'


@pytest.mark.parametrize('password, error', [
    (None, 'sudo: a password is required\n'),
    ('wrong-password', 'sudo: no password was provided\nsudo: 1 incorrect password attempt\n'),
])
def test_finalize_ssh_sudo_failure_reports_error(
        ssh_manager, monkeypatch, password, error):
    if password is not None:
        ssh_manager.connect_kwargs['password'] = password
    original_exec = ssh_manager.client.exec_command

    def exec_command(command):
        args = shlex.split(command)
        assert args[1] == ('-S' if password is not None else '-n')
        stdin, stdout, stderr = original_exec(command)
        original_exit_status = stdout.channel.recv_exit_status

        def failed_exit_status():
            original_exit_status()  # Checks that input was closed.
            assert stdin.submitted == (password + '\n' if password else '')
            return 1

        stdout.channel.recv_exit_status = failed_exit_status
        stderr.read = lambda: error.encode()
        return stdin, stdout, stderr

    monkeypatch.setattr(ssh_manager.client.sftp_mock, 'stat', lambda path: object(), raising=False)
    monkeypatch.setattr(ssh_manager.client, 'exec_command', exec_command)
    with ssh_manager as manager:
        with pytest.raises(CommandExecutionError, match='Could not remove deployment hold marker') as exc:
            DeploymentFinalizeOperation().apply(manager, {})

    assert error.strip() in str(exc.value)

def test_ssh_manager_put_get(ssh_manager, monkeypatch):
    mock_sftp = type('obj', (), {'put_calls': [], 'get_calls': [], 'put': lambda self, s, d: self.put_calls.append((s, d)), 'get': lambda self, s, d: self.get_calls.append((s, d))})()
    ssh_manager.sftp = mock_sftp

    monkeypatch.setattr(ssh_manager, 'run', lambda cmd, sudo=False: CommandResult("","",0))

    ssh_manager.put('/src', '/dst')
    assert ('/src', '/dst') in mock_sftp.put_calls

    ssh_manager.get('/src', '/dst')
    assert ('/src', '/dst') in mock_sftp.get_calls

def test_ssh_manager_write_file(ssh_manager, monkeypatch):
    calls = []
    monkeypatch.setattr(ssh_manager, 'run', lambda cmd, sudo=False: calls.append((cmd, sudo)) or CommandResult("","",0))

    from unittest.mock import MagicMock
    ssh_manager.sftp = MagicMock()
    destination = ssh_manager.sftp.open.return_value.__enter__.return_value
    ssh_manager.write_file('/path', 'content', sudo=True)
    move = next(shlex.split(cmd) for cmd, sudo in calls if cmd.startswith('mv ') and sudo)
    assert move[:2] == ['mv', '--']
    assert move[2].startswith('/tmp/os-config-') and move[3] == '/path'
    assert ssh_manager.sftp.open.call_args.args[1] == 'wx'
    assert destination.method_calls[0].args == (0o600,)
    assert destination.method_calls[0][0] == 'chmod'
    destination.write.assert_called_once_with(b'content')
