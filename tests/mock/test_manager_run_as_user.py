"""Shared account switching delegates execution to the concrete target manager."""

from pathlib import PurePosixPath
import shlex
from unittest.mock import Mock

import pytest

from lib.managers.base import BaseManager, CommandExecutionError, CommandResult, TargetUser
from lib.managers.image import ImageFileManager, SDCardManager
from lib.managers.local import LocalManager
from lib.managers.remote import SSHManager


USER = TargetUser('pi', 1201, 1301, PurePosixPath('/home/pi'))


def test_quotes_arguments_environment_and_target_working_directory():
    mgr = BaseManager()
    mgr.run = Mock(return_value=CommandResult('done', '', 0))
    result = mgr.run_as_user(USER, 'printf', '%s', '$(touch unwanted); a b',
                             cwd='~/working dir', env={'EXAMPLE': 'value with spaces'})
    args = shlex.split(mgr.run.call_args.args[0])
    assert args[:5] == ['runuser', '-u', 'pi', '--', 'env']
    assert 'HOME=/home/pi' in args
    assert 'EXAMPLE=value with spaces' in args
    assert not any(arg.startswith('GIT_') for arg in args)
    assert args[-1] == "cd '/home/pi/working dir' && exec printf %s '$(touch unwanted); a b'"
    assert mgr.run.call_args.kwargs == {'sudo': True}
    assert result.stdout == 'done'


def test_name_is_resolved_on_target():
    mgr = BaseManager()
    mgr.run = Mock(side_effect=[CommandResult('pi:x:1201:1301:Pi:/srv/pi:/bin/bash', '', 0),
                               CommandResult('', '', 0)])
    mgr.run_as_user('pi', 'id', '-u')
    assert mgr.run.call_args_list[0].args == ('getent passwd pi',)
    assert 'HOME=/srv/pi' in shlex.split(mgr.run.call_args.args[0])


def test_failure_raises_unless_check_is_disabled():
    mgr = BaseManager()
    failure = CommandResult('', 'failed', 7)
    mgr.run = Mock(return_value=failure)
    with pytest.raises(CommandExecutionError) as exc:
        mgr.run_as_user(USER, 'false')
    assert exc.value.commandResult.returnCode == 7
    assert mgr.run_as_user(USER, 'false', check=False) is failure


def test_local_manager_uses_existing_execution_path():
    mgr = LocalManager()
    mgr.run_local = Mock(return_value=CommandResult('', '', 0))
    mgr.run_as_user(USER, 'id', '-u')
    assert shlex.split(mgr.run_local.call_args.args[0])[:3] == ['runuser', '-u', 'pi']
    assert mgr.run_local.call_args.kwargs == {'sudo': True}


def test_ssh_switches_account_inside_remote_command():
    mgr = SSHManager('example', userName='admin')
    mgr.client = Mock()
    stdin, stdout, stderr = Mock(), Mock(), Mock()
    stdout.read.return_value = b'1201\n'
    stderr.read.return_value = b''
    stdout.channel.recv_exit_status.return_value = 0
    mgr.client.exec_command.return_value = (stdin, stdout, stderr)
    assert mgr.run_as_user(USER, 'id', '-u').stdout == '1201\n'
    args = shlex.split(mgr.client.exec_command.call_args.args[0])
    assert args[:5] == ['sudo', '-n', '--', '/bin/bash', '-c']
    assert shlex.split(args[-1].split('\n', 1)[1])[:3] == ['runuser', '-u', 'pi']


@pytest.mark.parametrize('managerClass', [ImageFileManager, SDCardManager])
def test_image_and_card_switch_account_inside_chroot(managerClass):
    mgr = managerClass.__new__(managerClass)
    mgr.mountPath = '/mounted image'
    mgr.defaultChrootUser = 'another-user'
    mgr._qemuStaticBinary = 'qemu-aarch64-static'
    mgr.run_local = Mock(return_value=CommandResult('', '', 0))
    mgr.run_as_user(USER, '/home/pi/env/bin/python', '-V')
    args = shlex.split(mgr.run_local.call_args.args[0])
    assert args[:5] == ['chroot', '/mounted image', '/usr/bin/qemu-aarch64-static', '/bin/bash', '-lc']
    assert shlex.split(args[-1])[:5] == ['runuser', '-u', 'pi', '--', 'env']
    assert mgr.run_local.call_args.kwargs == {'sudo': True}


def test_invalid_environment_name_or_empty_command_is_rejected():
    mgr = BaseManager()
    mgr.run = Mock()
    with pytest.raises(ValueError, match='requires a program'):
        mgr.run_as_user(USER)
    with pytest.raises(ValueError, match='environment variable name'):
        mgr.run_as_user(USER, 'true', env={'--bad': 'value'})
    mgr.run.assert_not_called()
