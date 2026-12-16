"""Core registers file operations from config without per-bundle Python code."""

from unittest.mock import Mock

import pytest
import yaml

from core.custom_files import CustomFilesOperation
from core.packages import AptPackagesOperation, PipPackagesOperation
from lib.config import ConfigSnapshot, ConfigSource
from lib.operations import OperationAbortedError, run_operations_with_manager
from lib.package_config import resolve_package_plan
from lib import orchestration


def test_registry_uses_shared_snapshot_and_preserves_legacy_entry(monkeypatch, mock_manager):
    snapshot = ConfigSnapshot([ConfigSource('/config.yaml', 'root', {
        'custom_files': {'files': [{'target': '/etc/legacy', 'content': 'legacy'}],
                         'file_operations': {'extra': [{'target': '/etc/extra', 'content': 'extra'}]}},
        'ordinary': {'operations': {'not_a_file_operation': []}},
        'orchestrations': {'file_operations': {'custom_files': ['extra']}},
    })])
    monkeypatch.setattr(orchestration, 'load_config_snapshot', Mock(side_effect=AssertionError('unexpected reload')))
    registry = orchestration.build_operation_registry(snapshot)
    assert set(registry['custom_files']) == {'files', 'extra'}
    assert 'ordinary' not in registry and 'orchestrations' not in registry
    assert registry['custom_files']['extra'].execute(mock_manager, configSnapshot=snapshot).changed
    assert mock_manager.read_file('/etc/extra') == 'extra'
    assert not mock_manager.exists('/etc/legacy')
    assert registry['custom_files']['files'].execute(mock_manager, configSnapshot=snapshot).changed
    assert mock_manager.read_file('/etc/legacy') == 'legacy'


@pytest.mark.parametrize('location', ['in_tree', 'external', 'external_symlink'])
def test_nested_config_only_bundle_loads_once_and_keeps_origin_on_root_overrides(
        tmp_path, monkeypatch, mock_manager, location):
    project = tmp_path / 'project'
    project.mkdir()
    bundle = project / 'plugins/example' if location == 'in_tree' else tmp_path / 'separate-repository'
    resources = bundle / 'resources'
    resources.mkdir(parents=True)
    if location == 'external_symlink':
        link = project / 'linked-bundle'
        link.symlink_to(bundle, target_is_directory=True)
        bundle = link
    (resources / 'config.yaml').write_text(yaml.safe_dump({
        'shell_tools': {'file_operations': {
            'aliases': [{'target': '~/old', 'content': 'replaced by root'}],
            'untouched': [],
        }},
    }))
    (resources / 'aliases.txt').write_text('from the bundle\n')
    (project / 'config.yaml').write_text(yaml.safe_dump({
        'plugins': {} if location == 'in_tree' else {'example': str(bundle)},
        'target': {'user': 'pi'},
        'shell_tools': {'file_operations': {
            'aliases': [{'target': '~/.aliases', 'local_source': 'resources/aliases.txt'}],
            'extra': [{'target': '~/extra', 'local_source': 'resources/aliases.txt'}],
        }},
    }))
    monkeypatch.setattr('lib.config._get_project_root', lambda: str(project))
    monkeypatch.chdir(tmp_path)
    parser = Mock(wraps=yaml.safe_load)
    monkeypatch.setattr('lib.config.yaml.safe_load', parser)
    snapshot = orchestration.load_config_snapshot()
    registry = orchestration.build_operation_registry(snapshot)
    assert parser.call_count == 2
    assert set(registry['shell_tools']) == {'aliases', 'extra', 'untouched'}
    for name in ['aliases', 'extra']:
        operation = registry['shell_tools'][name]
        assert type(operation) is CustomFilesOperation
        assert operation.sourceBase == bundle
        assert operation.pluginName == 'example'  # Namespace need not match directory name.
        assert not operation.execute(mock_manager, configSnapshot=snapshot).errors
    assert mock_manager.read_file('/home/pi/.aliases') == 'from the bundle\n'
    assert mock_manager.read_file('/home/pi/extra') == 'from the bundle\n'
    assert not mock_manager.exists('/home/pi/old')
    assert not list(resources.parent.rglob('*.py'))
    assert parser.call_count == 2


@pytest.mark.parametrize('layer', ['core', 'root'])
def test_non_plugin_groups_use_declaring_config_directory(tmp_path, monkeypatch, mock_manager, layer):
    sourceDir = tmp_path / 'settings'
    sourceDir.mkdir()
    (sourceDir / 'content.txt').write_text('local settings')
    source = ConfigSource(str(sourceDir / 'config.yaml'), layer, {
        'site': {'file_operations': {'install': [{'target': '/etc/site', 'local_source': 'content.txt'}]}},
    })
    monkeypatch.chdir(tmp_path)
    snapshot = ConfigSnapshot([source])
    operation = orchestration.build_operation_registry(snapshot)['site']['install']
    assert operation.pluginName is None
    assert not operation.execute(mock_manager, configSnapshot=snapshot).errors
    assert mock_manager.read_file('/etc/site') == 'local settings'


def test_selected_config_operations_contribute_packages_and_root_can_modify_them(mock_manager, monkeypatch):
    snapshot = ConfigSnapshot([
        ConfigSource('/core/config.yaml', 'core', {'packages': {'apt': ['git'], 'pip': ['requests>=2']}}),
        ConfigSource('/plugins/example/resources/config.yaml', 'plugin', {
            'packages': {'apt': ['screen', 'cdargs'], 'pip': ['PyYAML>=6']},
            'shell_tools': {'file_operations': {}},
        }, 'example'),
        ConfigSource('/plugins/unused/resources/config.yaml', 'plugin', {
            'packages': {'apt': ['unused'], 'pip': ['unused']},
            'other': {'file_operations': {'install': []}},
        }, 'unused'),
        ConfigSource('/config.yaml', 'root', {
            'packages': {'apt': {'add': ['curl'], 'remove': ['cdargs']}, 'pip': {'remove': ['pyyaml']}},
            'shell_tools': {'file_operations': {'added_at_root': []}},
        }),
    ])
    operation = orchestration.build_operation_registry(snapshot)['shell_tools']['added_at_root']
    resolver = Mock(wraps=resolve_package_plan)
    monkeypatch.setattr('lib.operations.resolve_package_plan', resolver)
    report = run_operations_with_manager(mock_manager, [AptPackagesOperation(), PipPackagesOperation(), operation],
                                         'selected', configSnapshot=snapshot)
    assert not report.hasErrors
    resolver.assert_called_once_with(snapshot, {'example'}, ['apt', 'pip'])
    commands = '\n'.join(command for command, _ in mock_manager.run_history)
    assert 'install -y screen' in commands and 'install -y curl' in commands
    assert 'cdargs' not in commands and 'unused' not in commands and 'PyYAML' not in commands
    mock_manager.run_history.clear()
    resolver.reset_mock()
    run_operations_with_manager(mock_manager, [AptPackagesOperation()], 'core_only', configSnapshot=snapshot)
    resolver.assert_called_once_with(snapshot, set(), ['apt'])
    assert not any('screen' in command for command, _ in mock_manager.run_history)


def test_cancelled_config_operation_does_not_contribute_packages(mock_manager, monkeypatch):
    snapshot = ConfigSnapshot([ConfigSource('/plugins/example/config.yaml', 'plugin', {
        'packages': {'apt': ['screen']}, 'example': {'file_operations': {'install': []}},
    }, 'example')])
    operation = orchestration.build_operation_registry(snapshot)['example']['install']
    monkeypatch.setattr(operation, 'gather_config', Mock(side_effect=OperationAbortedError('cancelled')))
    run_operations_with_manager(mock_manager, [AptPackagesOperation(), operation], 'cancelled', configSnapshot=snapshot)
    assert not any('screen' in command for command, _ in mock_manager.run_history)


@pytest.mark.parametrize('definitions', [[], None, {'bad': {}}, {'bad': None}, {'': []}, {1: []}])
def test_invalid_file_operation_definitions_rejected(definitions):
    snapshot = ConfigSnapshot([ConfigSource('/config.yaml', 'root', {'site': {'file_operations': definitions}})])
    with pytest.raises(ValueError, match='site.file_operations'):
        orchestration.build_operation_registry(snapshot)


@pytest.mark.parametrize('moduleName, name', [('custom_files', 'files'), ('hostname', 'hostname')])
def test_configured_operations_cannot_shadow_python_operations(moduleName, name):
    snapshot = ConfigSnapshot([ConfigSource('/config.yaml', 'root', {moduleName: {'file_operations': {name: []}}})])
    with pytest.raises(ValueError, match='Duplicate operation'):
        orchestration.build_operation_registry(snapshot)


def test_later_plugin_overrides_values_without_reassigning_section_owner():
    sources = [ConfigSource(f'/plugins/{name}/config.yaml', 'plugin', {
        'shared': {'file_operations': {'install': [{'target': '/etc/shared', 'content': name}]}},
    }, name) for name in ['one', 'two']]
    snapshot = ConfigSnapshot(sources)
    operation = orchestration.build_operation_registry(snapshot)['shared']['install']
    assert operation.pluginName == 'one'
    assert str(operation.sourceBase) == '/plugins/one'
    assert operation.files_from_config(snapshot.get_section('shared')) == [{'target': '/etc/shared', 'content': 'two'}]
