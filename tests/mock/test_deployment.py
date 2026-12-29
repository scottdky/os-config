"""Automatic first boot registers selected tasks and holds applications until reboot."""

from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest
import yaml

from core.deployment import (
    DEPLOYMENT_HOLD_PATH, create_deployment_hold, prepare_deployment, install_first_boot_task,
)
from core.resources import complete_first_boot
from lib.orchestration import build_operation_registry, parse_orchestrations_from_config


pytestmark = pytest.mark.mock


def test_create_hold_preserves_existing_marker(mock_manager):
    assert create_deployment_hold(mock_manager) is True
    assert 'automatically reboots' in mock_manager.read_file(DEPLOYMENT_HOLD_PATH)
    mock_manager.write_file(DEPLOYMENT_HOLD_PATH, 'Setup pending.\n')
    assert create_deployment_hold(mock_manager) is False
    assert mock_manager.read_file(DEPLOYMENT_HOLD_PATH) == 'Setup pending.\n'


def test_create_hold_reports_unsuccessful_write(mock_manager, monkeypatch):
    monkeypatch.setattr(mock_manager, 'write_file', lambda *args, **kwargs: None)
    with pytest.raises(RuntimeError, match='Could not create the deployment hold marker'):
        create_deployment_hold(mock_manager)


@pytest.mark.parametrize('cmdlinePath', ['/boot/firmware/cmdline.txt', '/boot/cmdline.txt'])
def test_prepare_removes_only_stock_resize(mock_manager, cmdlinePath):
    original = 'console=tty1 rootwait resize quiet custom=resize\n'
    mock_manager.write_file(cmdlinePath, original)
    assert prepare_deployment(mock_manager)
    assert mock_manager.read_file(cmdlinePath) == 'console=tty1 rootwait quiet custom=resize\n'
    assert mock_manager.read_file(f'{cmdlinePath}.bck') == original
    assert not prepare_deployment(mock_manager)


def test_prepare_stops_if_boot_argument_write_fails(mock_manager, monkeypatch):
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'console=tty1 rootwait resize\n')
    monkeypatch.setattr(mock_manager, 'write_file', lambda *args, **kwargs: None)
    with pytest.raises(RuntimeError, match='Could not disable automatic expansion'):
        prepare_deployment(mock_manager)
    assert not mock_manager.exists(DEPLOYMENT_HOLD_PATH)


def test_first_boot_registers_only_selected_tasks(mock_manager):
    assert install_first_boot_task(mock_manager, 'os-config-expand.service')
    assert install_first_boot_task(mock_manager, 'enable-ro-fs.service')
    directory = '/etc/systemd/system/os-config-first-boot.service.d'
    assert 'Requires=os-config-expand.service' in mock_manager.read_file(f'{directory}/os-config-expand.service.conf')
    assert 'After=enable-ro-fs.service' in mock_manager.read_file(f'{directory}/enable-ro-fs.service.conf')
    assert not mock_manager.exists(f'{directory}/splashscreen_install.service.conf')
    assert mock_manager.exists(DEPLOYMENT_HOLD_PATH)
    assert not install_first_boot_task(mock_manager, 'enable-ro-fs.service')


def test_no_manual_finalization_recipe_or_operation(projectRoot):
    config = yaml.safe_load((Path(projectRoot) / 'core/config.yaml').read_text())
    assert 'finalize_readonly' not in parse_orchestrations_from_config(config)
    assert 'deployment' not in build_operation_registry()


@pytest.mark.parametrize('failedStep', [None, 'disable', 'reboot'])
def test_completion_holds_this_boot_and_releases_next_boot(tmp_path, monkeypatch, failedStep):
    hold = tmp_path / 'hold-deployment'
    bootHold = tmp_path / 'setup-boot'
    hold.write_text('Setup pending.\n')
    monkeypatch.setattr(complete_first_boot, 'HOLD_PATH', hold)
    monkeypatch.setattr(complete_first_boot, 'BOOT_HOLD_PATH', bootHold)
    monkeypatch.setattr(complete_first_boot.os, 'sync', Mock())
    commands = []

    def run(command, check):
        commands.append(command)
        assert bootHold.exists(), 'Applications must remain blocked before requesting reboot'
        if command[1] == failedStep:
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(complete_first_boot.subprocess, 'run', run)
    if failedStep:
        with pytest.raises(subprocess.CalledProcessError):
            complete_first_boot.complete_first_boot()
        assert hold.read_text() == 'Setup pending.\n'
        assert commands[-1] == ['systemctl', 'enable', 'os-config-first-boot.service']
    else:
        complete_first_boot.complete_first_boot()
        assert not hold.exists()
        assert commands == [
            ['systemctl', 'disable', 'os-config-first-boot.service'],
            ['systemctl', 'reboot', '--no-block'],
        ]
    assert bootHold.exists()


def test_completion_does_not_remove_hold_if_boot_guard_fails(tmp_path, monkeypatch):
    hold = tmp_path / 'hold'
    hold.write_text('pending')
    monkeypatch.setattr(complete_first_boot, 'HOLD_PATH', hold)
    monkeypatch.setattr(complete_first_boot, 'BOOT_HOLD_PATH', tmp_path / 'missing' / 'boot')
    run = Mock()
    monkeypatch.setattr(complete_first_boot.subprocess, 'run', run)
    with pytest.raises(FileNotFoundError):
        complete_first_boot.complete_first_boot()
    assert hold.exists()
    run.assert_not_called()
