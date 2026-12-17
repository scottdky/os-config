"""Expected missing files are quiet; unexpected command failures still raise."""

from unittest.mock import Mock

import pytest

from lib.managers.base import CommandExecutionError, CommandResult
from lib.managers.local import LocalManager
from lib.managers.remote import SSHManager
from lib.operations import OperationLogRecord, OperationRunReport, _print_report


@pytest.fixture(params=['local', 'ssh'])
def manager(request):
    if request.param == 'local':
        mgr = LocalManager()
        mgr.run_local = Mock()
        return mgr, mgr.run_local

    # Fake only the SSH connection; keep the actual run() implementation.
    mgr = SSHManager.__new__(SSHManager)
    mgr.connect_kwargs = {}
    mgr.client = Mock()
    results = Mock()

    def execute(command):
        result = results(command)
        stdin, stdout, stderr = Mock(), Mock(), Mock()
        stdout.read.return_value = result.stdout.encode()
        stderr.read.return_value = result.stderr.encode()
        stdout.channel.recv_exit_status.return_value = result.returnCode
        return stdin, stdout, stderr

    mgr.client.exec_command.side_effect = execute
    return mgr, results


def test_missing_file_probe_is_silent(manager, capsys):
    mgr, results = manager
    results.side_effect = [CommandResult('', 'stat: No such file or directory', 1), CommandResult('', '', 0)]
    assert mgr.file_metadata('/home/pi/.ssh/config') is None
    assert capsys.readouterr().out == ''


def test_unexpected_stat_failure_still_raises(manager, capsys):
    mgr, results = manager
    results.side_effect = [CommandResult('', 'Permission denied', 1), CommandResult('', '', 1)]
    with pytest.raises(CommandExecutionError, match='Permission denied'):
        mgr.file_metadata('/home/pi/.ssh/config')
    assert capsys.readouterr().out == ''


def test_run_preserves_failure_details_and_run_or_raise_reports_them(manager):
    mgr, results = manager
    results.return_value = CommandResult('', 'command failed', 7)
    result = mgr.run('false')
    assert result.returnCode == 7 and result.stderr == 'command failed'
    with pytest.raises(CommandExecutionError, match='command failed'):
        mgr.run_or_raise('false')


@pytest.mark.parametrize('changes', [[True], [False], [True, False]])
def test_summary_only_prints_headings_with_matching_records(changes, capsys):
    records = [OperationLogRecord(f'op{index}', changed) for index, changed in enumerate(changes)]
    _print_report(OperationRunReport(records=records))
    output = capsys.readouterr().out
    assert ('These operations did not result in any changes:' in output) == (False in changes)
    assert ('The following changes were made:' in output) == (True in changes)
