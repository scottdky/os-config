"""Migration tests for the optional, locally developed bash_util plugin."""

from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest
import yaml

from lib.config import ConfigSnapshot, ConfigSource
from lib.orchestration import build_operation_registry, parse_orchestrations_from_config, resolve_operations
from lib.operations import run_operations_with_manager
from lib.package_config import resolve_package_plan

bashUtil = pytest.importorskip('plugins.bash_util.bash_util', reason='Optional bash_util plugin is not installed')


@pytest.fixture
def plugin_source():
    path = bashUtil.BASE_PATH / 'config.yaml'
    return ConfigSource(str(path), 'plugin', yaml.safe_load(path.read_text()), 'bash_util')


def test_configured_plugin_discovery_and_root_added_operation(plugin_source, mock_manager, monkeypatch):
    snapshot = ConfigSnapshot([plugin_source, ConfigSource('<root>', 'root', {
        'target': {'user': 'pi'},
        'bash_util': {'operations': {'my_shortcuts': [
            {'target': '~/.bashrc', 'action': 'block', 'block_id': 'site.shortcuts',
             'content': "alias gst='git status'\n"},
        ]}},
        'orchestrations': {'update_shortcuts': {'bash_util': ['my_shortcuts']}},
    })])
    # Discovery must not reread YAML or resolve target accounts.
    monkeypatch.setattr('lib.orchestration.load_config_snapshot', Mock(side_effect=AssertionError('reload')))
    registry = build_operation_registry(snapshot)
    assert set(registry['bash_util']) == set(snapshot.get_section('bash_util')['operations'])
    recipes = parse_orchestrations_from_config(snapshot.as_dict())
    operations = resolve_operations(recipes['update_shortcuts'], registry)
    report = run_operations_with_manager(mock_manager, operations, 'update_shortcuts', configSnapshot=snapshot)
    assert report.changed and not report.hasErrors
    assert "alias gst='git status'" in mock_manager.read_file('/home/pi/.bashrc')
    assert not mock_manager.exists('/home/pi/.screenrc')
    assert not mock_manager.exists('/home/pi/.bash_aliascore')
    # Configured instances still identify their package-contributing plugin.
    assert type(operations[0]).__module__.startswith('plugins.bash_util.')


def test_shipped_recipes_are_repeatable_and_updates_do_not_install_packages(plugin_source, mock_manager):
    snapshot = ConfigSnapshot([plugin_source, ConfigSource('<root>', 'root', {'target': {'user': 'pi'}})])
    registry = build_operation_registry(snapshot)
    recipes = parse_orchestrations_from_config(snapshot.as_dict())
    install = resolve_operations(recipes['bash_install'], registry)
    assert install[0].packageKind == 'apt'
    update = resolve_operations(recipes['bash_update'], registry)
    assert all(operation.packageKind is None for operation in update)
    mock_manager.write_file('/home/pi/.bashrc', '# Keep my settings\n')
    mock_manager.write_file('/home/pi/.cdargs', 'existing bookmarks\n')
    report = run_operations_with_manager(mock_manager, update, 'bash_update', configSnapshot=snapshot)
    assert report.changed and not report.hasErrors
    second = run_operations_with_manager(mock_manager, update, 'bash_update', configSnapshot=snapshot)
    assert not second.changed and not second.hasErrors
    bashrc = mock_manager.read_file('/home/pi/.bashrc')
    assert bashrc.startswith('# Keep my settings\n')
    assert bashrc.count('# BEGIN os-config:') == 2
    assert mock_manager.read_file('/home/pi/.cdargs') == 'existing bookmarks\n'
    assert not any('apt ' in command or 'pip ' in command for command, _ in mock_manager.run_history)
    for content in [bashrc, mock_manager.read_file('/home/pi/.bash_aliascore')]:
        checked = subprocess.run(['bash', '-n'], input=content, text=True, capture_output=True)
        assert checked.returncode == 0, checked.stderr
    assert resolve_package_plan(snapshot, ['bash_util']).operation_config('apt')['apt'] == ['screen', 'cdargs']
    assert resolve_package_plan(snapshot).operation_config('apt')['apt'] == []


def test_root_override_sources_are_plugin_relative_and_bookmarks_update(plugin_source, mock_manager,
                                                                      tmp_path, monkeypatch):
    pluginDir = tmp_path / 'plugin'
    pluginDir.mkdir()
    (pluginDir / 'bookmarks.txt').write_text('first bookmarks\n')
    monkeypatch.setattr(bashUtil, 'BASE_PATH', pluginDir)
    cwd = tmp_path / 'elsewhere'
    cwd.mkdir()
    (cwd / 'bookmarks.txt').write_text('wrong source\n')
    monkeypatch.chdir(cwd)
    snapshot = ConfigSnapshot([plugin_source, ConfigSource('<root>', 'root', {
        'bash_util': {'user': 'pi', 'operations': {'reload_cdargs': [
            {'target': '~/.cdargs', 'local_source': 'bookmarks.txt', 'mode': '0600'},
        ]}},
    })])
    operation = build_operation_registry(snapshot)['bash_util']['reload_cdargs']
    assert not operation.execute(mock_manager, configSnapshot=snapshot).errors
    assert mock_manager.read_file('/home/pi/.cdargs') == 'first bookmarks\n'
    (pluginDir / 'bookmarks.txt').write_text('updated bookmarks\n')
    assert operation.execute(mock_manager, configSnapshot=snapshot).changed
    assert mock_manager.read_file('/home/pi/.cdargs') == 'updated bookmarks\n'
    assert not mock_manager.exists('/home/pi/.bashrc')


def test_per_file_user_owner_and_group_override_on_image(plugin_source, mock_manager, monkeypatch):
    monkeypatch.setattr(mock_manager, 'is_os_image', lambda: True)
    mock_manager.accounts['pi'] = 'pi:x:2100:2200:Pi:/srv/pi:/bin/bash'
    mock_manager.accounts['other'] = 'other:x:3100:3200:Other:/srv/other:/bin/bash'
    snapshot = ConfigSnapshot([plugin_source, ConfigSource('<root>', 'root', {
        'target': {'user': 'pi'},
        'bash_util': {'operations': {'mixed_files': [
            {'target': '~/first', 'content': 'user file'},
            {'target': '~/private/admin.conf', 'owner': 'root', 'group': 'staff', 'content': 'root file'},
            {'target': '~/second', 'user': 'other', 'content': 'other user file'},
        ]}},
    })])
    operation = build_operation_registry(snapshot)['bash_util']['mixed_files']
    result = operation.execute(mock_manager, configSnapshot=snapshot)
    assert result.changed and not result.errors
    assert mock_manager.fileOwners['/srv/pi/first'] == (2100, 2200)
    assert mock_manager.fileOwners['/srv/pi/private/admin.conf'] == (0, 50)
    assert mock_manager.fileOwners['/srv/pi/private'] == (2100, 2200)
    assert mock_manager.fileOwners['/srv/other/second'] == (3100, 3200)


@pytest.mark.parametrize('operations', [[], None, {'bad': {}}, {'bad': None}, {'': []}, {1: []}])
def test_invalid_operation_definitions_rejected(operations):
    snapshot = ConfigSnapshot([ConfigSource('<root>', 'root', {'bash_util': {'operations': operations}})])
    with pytest.raises(ValueError, match='bash_util'):
        bashUtil.get_operations(snapshot)
