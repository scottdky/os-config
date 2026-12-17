"""Link creation preserves existing files and handles broken links explicitly."""

from pathlib import PurePosixPath
from unittest.mock import Mock

import pytest

from lib.managers.base import BaseManager, CommandResult, TargetUser


USER = TargetUser('pi', 1201, 1301, PurePosixPath('/home/pi'))


def test_existing_correct_link_is_unchanged_even_if_destination_is_missing():
    mgr = BaseManager()
    mgr.run = Mock(return_value=CommandResult('/data/config\n', '', 0))
    mgr.run_as_user = Mock()
    assert not mgr.ensure_symlink('~/config', '/data/config', owner=USER)
    mgr.run_as_user.assert_not_called()


@pytest.mark.parametrize('existing', [CommandResult('', '', 1), CommandResult('/other\n', '', 0)])
def test_existing_file_or_conflicting_link_is_preserved(existing):
    mgr = BaseManager()
    mgr.run = Mock(side_effect=[existing, CommandResult('', '', 1)])
    mgr.run_as_user = Mock()
    with pytest.raises(ValueError, match='migrate it first'):
        mgr.ensure_symlink('~/config', '/data/config', owner=USER)
    mgr.run_as_user.assert_not_called()


def test_missing_link_is_created_as_target_account():
    mgr = BaseManager()
    mgr.run = Mock(side_effect=[CommandResult('', '', 1), CommandResult('', '', 0)])
    mgr.ensure_directory = Mock()
    mgr.run_as_user = Mock()
    assert mgr.ensure_symlink('~/config', '/data/config', owner=USER)
    mgr.ensure_directory.assert_called_once_with(USER.home, parentOwner=USER)
    mgr.run_as_user.assert_called_once_with(USER, 'ln', '-sT', '--', PurePosixPath('/data/config'), USER.home / 'config')
