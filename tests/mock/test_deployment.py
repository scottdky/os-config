"""Finalization removes the target marker and tolerates an absent marker."""

from pathlib import Path

import pytest
import yaml

from core.deployment import (
    DEPLOYMENT_HOLD_PATH, DeploymentFinalizeOperation, create_deployment_hold, prepare_deployment,
)
from lib.managers.base import CommandExecutionError, CommandResult
from lib.orchestration import build_operation_registry, parse_orchestrations_from_config, resolve_operations


pytestmark = pytest.mark.mock


def test_create_hold_preserves_existing_marker(mock_manager):
    assert create_deployment_hold(mock_manager) is True
    assert 'finalize_readonly' in mock_manager.read_file(DEPLOYMENT_HOLD_PATH)

    customText = 'Preparation still in progress; splash installation needs another boot.\n'
    mock_manager.write_file(DEPLOYMENT_HOLD_PATH, customText)
    assert create_deployment_hold(mock_manager) is False
    assert mock_manager.read_file(DEPLOYMENT_HOLD_PATH) == customText


def test_create_hold_reports_unsuccessful_write(mock_manager, monkeypatch):
    monkeypatch.setattr(mock_manager, 'write_file', lambda *args, **kwargs: None)

    with pytest.raises(RuntimeError, match='Could not create the deployment hold marker'):
        create_deployment_hold(mock_manager)


@pytest.mark.parametrize('cmdlinePath', ['/boot/firmware/cmdline.txt', '/boot/cmdline.txt'])
def test_prepare_removes_resize_and_preserves_other_boot_arguments(mock_manager, cmdlinePath):
    originalText = 'console=tty1 root=PARTUUID=1234-02 rootwait resize quiet custom=resize\n'
    expectedText = 'console=tty1 root=PARTUUID=1234-02 rootwait quiet custom=resize\n'
    mock_manager.write_file(cmdlinePath, originalText)
    # An existing hold marker must not prevent removal of the stock resize flag.
    mock_manager.write_file(DEPLOYMENT_HOLD_PATH, 'Preparation in progress.\n')

    assert prepare_deployment(mock_manager) is True
    assert mock_manager.read_file(cmdlinePath) == expectedText
    assert mock_manager.read_file(f'{cmdlinePath}.bck') == originalText
    assert mock_manager.read_file(DEPLOYMENT_HOLD_PATH) == 'Preparation in progress.\n'

    assert prepare_deployment(mock_manager) is False
    assert mock_manager.read_file(f'{cmdlinePath}.bck') == originalText


def test_prepare_creates_hold_without_rewriting_already_prepared_cmdline(mock_manager):
    cmdlinePath = '/boot/firmware/cmdline.txt'
    originalText = 'console=tty1   root=PARTUUID=1234-02 rootwait\n'
    mock_manager.write_file(cmdlinePath, originalText)

    assert prepare_deployment(mock_manager) is True
    assert mock_manager.read_file(cmdlinePath) == originalText
    assert not mock_manager.exists(f'{cmdlinePath}.bck')
    assert mock_manager.exists(DEPLOYMENT_HOLD_PATH)


def test_prepare_stops_if_boot_argument_write_fails(mock_manager, monkeypatch):
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'console=tty1 rootwait resize\n')
    monkeypatch.setattr(mock_manager, 'write_file', lambda *args, **kwargs: None)

    with pytest.raises(RuntimeError, match='Could not disable automatic expansion'):
        prepare_deployment(mock_manager)

    assert not mock_manager.exists(DEPLOYMENT_HOLD_PATH)


@pytest.mark.parametrize('isImage', [True, False])
def test_finalize_removes_marker_and_can_be_repeated(mock_manager, monkeypatch, capsys, isImage):
    monkeypatch.setattr(mock_manager, 'is_os_image', lambda: isImage)
    mock_manager.write_file(DEPLOYMENT_HOLD_PATH, 'Preparation in progress.\n')
    markerPath = Path(mock_manager._resolve_path(DEPLOYMENT_HOLD_PATH))
    originalRun = mock_manager.run

    def remove_marker(command, sudo=False):
        result = originalRun(command, sudo=sudo)
        if command == f'rm -- {DEPLOYMENT_HOLD_PATH}':
            markerPath.unlink()
        return result

    monkeypatch.setattr(mock_manager, 'run', remove_marker)
    operation = DeploymentFinalizeOperation()
    assert operation.is_manager_compatible(mock_manager) == (True, '')

    result = operation.apply(mock_manager, {})
    assert result.changed is True
    assert not markerPath.exists()
    assert (f'rm -- {DEPLOYMENT_HOLD_PATH}', True) in mock_manager.run_history
    capsys.readouterr()

    mock_manager.run_history.clear()
    repeatedResult = operation.apply(mock_manager, {})
    assert repeatedResult.changed is False
    assert repeatedResult.errors == []
    assert mock_manager.run_history == []
    assert f'No deployment hold marker at {DEPLOYMENT_HOLD_PATH}' in capsys.readouterr().out


def test_finalize_stops_if_removal_fails(mock_manager, capsys):
    mock_manager.write_file(DEPLOYMENT_HOLD_PATH, 'Preparation in progress.\n')
    mock_manager.mock_run_results[f'rm -- {DEPLOYMENT_HOLD_PATH}'] = CommandResult('', 'Read-only filesystem', 1)

    with pytest.raises(CommandExecutionError, match='Could not remove deployment hold marker'):
        DeploymentFinalizeOperation().apply(mock_manager, {})

    assert mock_manager.exists(DEPLOYMENT_HOLD_PATH)
    assert 'Removed' not in capsys.readouterr().out


def test_core_finalize_recipe_resolves_only_finalization(projectRoot):
    coreConfig = yaml.safe_load((Path(projectRoot) / 'core/config.yaml').read_text())
    recipes = parse_orchestrations_from_config(coreConfig)
    operations = resolve_operations(recipes['finalize_readonly'], build_operation_registry())

    assert len(operations) == 1
    assert isinstance(operations[0], DeploymentFinalizeOperation)
