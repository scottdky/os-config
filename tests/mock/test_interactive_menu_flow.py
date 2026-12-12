"""Mock tests for interactive menu back/exit behavior."""

import os
import sys
from unittest import mock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))
import install
from lib.config import ConfigSnapshot, ConfigSource
from lib.managers import factory as cmd_manager
from lib.managers import SDCardManager
from lib.operations import OperationLogRecord, OperationRunReport


class _FakeTerminalMenu:
    """Simple terminal menu stub returning pre-seeded selections."""

    _responses: list[int | None] = []

    def __init__(self, options, title=None):
        self.options = options
        self.title = title

    def show(self):
        if not _FakeTerminalMenu._responses:
            return None
        return _FakeTerminalMenu._responses.pop(0)


@pytest.mark.mock
class TestInteractiveMenuFlow:
    """Validate abort/exit flow in interactive menus."""

    def test_sdcard_abort_option_returns_none(self):
        """Choosing explicit abort in SD card picker should return None."""
        devices = [{
            'device': '/dev/sdb',
            'size': '16G',
            'vendor': 'Vendor',
            'model': 'Model',
            'mounted': False,
            'mountpoints': []
        }]

        with mock.patch.object(SDCardManager, 'detect_usb_devices', return_value=devices), \
             mock.patch('simple_term_menu.TerminalMenu', _FakeTerminalMenu):
            _FakeTerminalMenu._responses = [1]  # index 1 = "Abort (back to main menu)"
            manager = SDCardManager.from_interactive_selection()

        assert manager is None

    def test_main_menu_exit_option_returns_none(self):
        """Choosing Exit in main menu should return None without errors."""
        with mock.patch('simple_term_menu.TerminalMenu', _FakeTerminalMenu):
            _FakeTerminalMenu._responses = [4]  # index 4 = "Exit"
            manager = cmd_manager.interactive_create_manager()

        assert manager is None


@pytest.fixture
def installer_session(monkeypatch):
    """Installer with fake target and operations; no mounts or OS changes."""
    operation = mock.Mock(name='operation')
    operation.is_manager_compatible.return_value = (True, '')
    snapshot = ConfigSnapshot([ConfigSource('<test>', 'root', {
        'orchestrations': {
            'prepare': {'test': ['operation']},
            'configure': {'test': ['operation']},
        },
    })])
    monkeypatch.setattr(install, 'load_config_snapshot', mock.Mock(return_value=snapshot))
    monkeypatch.setattr(install, 'build_operation_registry', lambda configSnapshot: {'test': {'operation': operation}})
    manager = mock.MagicMock(name='target')
    manager.__enter__.return_value = manager
    selectTarget = mock.Mock(return_value=manager)
    runRecipe = mock.Mock(return_value=OperationRunReport())
    monkeypatch.setattr(install, 'interactive_create_manager', selectTarget)
    monkeypatch.setattr(install, 'run_operations_with_manager', runRecipe)
    return manager, selectTarget, runRecipe, operation


@pytest.mark.mock
def test_installer_selects_target_first_and_reuses_it(installer_session, monkeypatch):
    manager, selectTarget, runRecipe, operation = installer_session
    selections = iter([0, 1, None])

    def select_recipe(choices, *args, **kwargs):
        selectTarget.assert_called_once_with()
        manager.__enter__.assert_called_once_with()
        manager.__exit__.assert_not_called()
        assert choices[:2] == ['prepare', 'configure']
        return next(selections)

    monkeypatch.setattr(install, 'get_single_selection', select_recipe)
    install.run_install_cli()

    install.load_config_snapshot.assert_called_once_with()
    assert runRecipe.call_args_list == [
        mock.call(manager, [operation], 'prepare', configSnapshot=install.load_config_snapshot.return_value),
        mock.call(manager, [operation], 'configure', configSnapshot=install.load_config_snapshot.return_value),
    ]
    manager.__exit__.assert_called_once_with(None, None, None)


@pytest.mark.mock
def test_installer_target_cancel_exits_before_recipe_menu(installer_session, monkeypatch):
    manager, selectTarget, runRecipe, _ = installer_session
    selectTarget.return_value = None
    menu = mock.Mock()
    monkeypatch.setattr(install, 'get_single_selection', menu)

    install.run_install_cli()

    menu.assert_not_called()
    manager.__enter__.assert_not_called()
    runRecipe.assert_not_called()


@pytest.mark.mock
def test_installer_connection_failure_exits_cleanly(installer_session, monkeypatch, capsys):
    manager, _, runRecipe, _ = installer_session
    manager.__enter__.side_effect = ConnectionError("Cannot resolve SSH hostname 'testpi'.")
    menu = mock.Mock()
    monkeypatch.setattr(install, 'get_single_selection', menu)

    with pytest.raises(SystemExit) as error:
        install.main()

    assert error.value.code == 1
    assert capsys.readouterr().out == "Error: Cannot resolve SSH hostname 'testpi'.\n"
    menu.assert_not_called()
    runRecipe.assert_not_called()


@pytest.mark.mock
def test_installer_custom_cancel_and_incompatible_recipe_return_to_menu(installer_session, monkeypatch):
    manager, selectTarget, runRecipe, operation = installer_session
    operation.is_manager_compatible.side_effect = [(False, 'Unsupported target'), (True, '')]
    menu = mock.Mock(side_effect=[2, 0, 1, None])
    monkeypatch.setattr(install, 'get_single_selection', menu)
    monkeypatch.setattr(install, 'choose_custom_operations', lambda registry: [])

    install.run_install_cli()

    selectTarget.assert_called_once_with()
    runRecipe.assert_called_once_with(manager, [operation], 'configure', configSnapshot=install.load_config_snapshot.return_value)
    manager.__exit__.assert_called_once_with(None, None, None)


@pytest.mark.mock
@pytest.mark.parametrize('raises_error', [False, True])
def test_installer_error_stops_session_and_closes_target(installer_session, monkeypatch, raises_error):
    manager, _, runRecipe, _ = installer_session
    menu = mock.Mock(return_value=0)
    monkeypatch.setattr(install, 'get_single_selection', menu)
    if raises_error:
        runRecipe.side_effect = RuntimeError('Operation failed')
        with pytest.raises(RuntimeError, match='Operation failed'):
            install.run_install_cli()
    else:
        runRecipe.return_value = OperationRunReport(records=[
            OperationLogRecord('operation', False, errors=['Operation failed']),
        ])
        install.run_install_cli()

    menu.assert_called_once()
    runRecipe.assert_called_once()
    manager.__exit__.assert_called_once()
