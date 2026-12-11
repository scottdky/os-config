"""Selected recipe package plans, using a fake target and plugin operations."""

import shlex
from unittest.mock import Mock

import pytest

from core.packages import AptPackagesOperation, PipPackagesOperation
from lib.config import ConfigSnapshot, ConfigSource
from lib.managers import CommandResult
from lib.operations import OperationAbortedError, OperationBase, OperationLogRecord, OperationPipeline
from lib.orchestration import OperationSpec, resolve_operations, run_operations_with_manager
from lib.package_config import resolve_package_plan

pytestmark = pytest.mark.mock


class PluginOperation(OperationBase):
    def __init__(self, cancel=False):
        # Ownership comes from the Python package, not this freely chosen label.
        super().__init__('shell_tools', 'install', {})
        self.cancel = cancel
        self.applied = False

    def gather_config(self, mgr, *, configSnapshot=None):
        if self.cancel:
            raise OperationAbortedError('cancelled plugin')
        return super().gather_config(mgr, configSnapshot=configSnapshot)

    def prompt_missing_values(self, mgr, configsToPrompt, allConfigs):
        return {}

    def apply(self, mgr, configs):
        self.applied = True
        mgr.run('plugin-install')
        return OperationLogRecord(self.name, True)


@pytest.fixture
def package_snapshot(monkeypatch):
    monkeypatch.setattr(PluginOperation, '__module__', 'plugins.bash_util.operations')
    return ConfigSnapshot([
        ConfigSource('/core/config.yaml', 'core', {'packages': {'apt': ['git'], 'pip': ['requests>=2']}}),
        ConfigSource('/plugins/bash_util/config.yaml', 'plugin',
                     {'packages': {'apt': ['screen'], 'pip': ['requests<3']}}, 'bash_util'),
        ConfigSource('/plugins/unused/config.yaml', 'plugin',
                     {'packages': {'apt': ['unused'], 'pip': ['requests==1']}}, 'unused'),
        ConfigSource('/config.yaml', 'root', {'packages': {'apt': {'add': ['curl'], 'remove': ['git']}}}),
    ])


def test_recipe_resolves_once_before_execution_and_keeps_recipe_order(mock_manager, package_snapshot, monkeypatch):
    plugin = PluginOperation()
    registry = {'packages': {'apt': AptPackagesOperation(), 'pip': PipPackagesOperation()},
                'shell_tools': {'install': plugin}}
    operations = resolve_operations([OperationSpec('packages', 'apt'), OperationSpec('packages', 'pip'),
                                     OperationSpec('shell_tools', 'install')], registry)
    resolver = Mock(wraps=resolve_package_plan)
    monkeypatch.setattr('lib.operations.resolve_package_plan', resolver)
    loader = Mock(return_value=package_snapshot)
    monkeypatch.setattr('lib.operations.load_config_snapshot', loader)
    report = run_operations_with_manager(mock_manager, operations, 'install_shell')

    loader.assert_called_once_with()
    resolver.assert_called_once_with(package_snapshot, {'bash_util'}, ['apt', 'pip'])
    installs = [cmd for cmd, _ in mock_manager.run_history if 'install' in cmd]
    assert installs[0].endswith('apt-get install -y screen')
    assert installs[1].endswith('apt-get install -y curl')
    assert shlex.split(installs[2]) == ['pip3', 'install', '--break-system-packages', '--', 'requests>=2', 'requests<3']
    assert installs[3] == 'plugin-install'
    assert not report.hasErrors


def test_next_recipe_does_not_inherit_previous_plugin_selection(mock_manager, package_snapshot):
    apt = AptPackagesOperation()
    run_operations_with_manager(mock_manager, [apt, PluginOperation()], 'with_plugin', configSnapshot=package_snapshot)
    mock_manager.run_history.clear()
    run_operations_with_manager(mock_manager, [apt], 'core_only', configSnapshot=package_snapshot)
    assert not any('screen' in cmd for cmd, _ in mock_manager.run_history)
    assert any('install -y curl' in cmd for cmd, _ in mock_manager.run_history)


def test_cancelled_plugin_does_not_contribute_packages(mock_manager, package_snapshot):
    plugin = PluginOperation(cancel=True)
    report = run_operations_with_manager(mock_manager, [AptPackagesOperation(), plugin], 'cancel',
                                         configSnapshot=package_snapshot)
    assert not plugin.applied
    assert not report.hasErrors
    assert not any('screen' in cmd for cmd, _ in mock_manager.run_history)


def test_content_only_run_does_not_resolve_or_install_packages(mock_manager, package_snapshot, monkeypatch):
    resolver = Mock(side_effect=AssertionError('must not plan packages'))
    monkeypatch.setattr('lib.operations.resolve_package_plan', resolver)
    plugin = PluginOperation()
    run_operations_with_manager(mock_manager, [plugin], 'update', configSnapshot=package_snapshot)
    resolver.assert_not_called()
    assert mock_manager.run_history == [('plugin-install', False)]


def test_invalid_package_config_stops_all_execution(mock_manager):
    snapshot = ConfigSnapshot([ConfigSource('/config.yaml', 'root', {'packages': {'apt': {'remove': 'git'}}})])
    plugin = PluginOperation()
    with pytest.raises(ValueError, match='packages.apt.remove'):
        run_operations_with_manager(mock_manager, [plugin, AptPackagesOperation()], 'invalid', configSnapshot=snapshot)
    assert not plugin.applied
    assert mock_manager.run_history == []


def test_pip_conflict_reports_sources_and_stops_later_plugin(mock_manager, package_snapshot, monkeypatch):
    conflicting = ConfigSnapshot([
        ConfigSource('/core/config.yaml', 'core', {'packages': {'pip': ['requests==1']}}),
        ConfigSource('/plugins/bash_util/config.yaml', 'plugin', {'packages': {'pip': ['requests==2']}}, 'bash_util'),
    ])
    def run(command, sudo=False):
        mock_manager.run_history.append((command, sudo))
        return CommandResult('', 'ResolutionImpossible: conflicting dependencies', 1)

    monkeypatch.setattr(mock_manager, 'run', run)
    plugin = PluginOperation()
    report = run_operations_with_manager(mock_manager, [PipPackagesOperation(), plugin], 'conflict',
                                         configSnapshot=conflicting)
    assert report.hasErrors
    assert not plugin.applied
    assert len(mock_manager.run_history) == 1
    assert shlex.split(mock_manager.run_history[0][0])[4:] == ['requests==1', 'requests==2']
    error = report.records[0].errors[0]
    assert 'ResolutionImpossible' in error
    assert '/core/config.yaml' in error and '/plugins/bash_util/config.yaml' in error
    assert 'unused' not in error


def test_direct_package_execute_uses_core_and_root_only(mock_manager, package_snapshot):
    AptPackagesOperation().execute(mock_manager, configSnapshot=package_snapshot)
    assert not any('screen' in cmd for cmd, _ in mock_manager.run_history)
    assert any('install -y curl' in cmd for cmd, _ in mock_manager.run_history)


def test_selected_package_operation_defined_in_plugin_contributes_its_packages(mock_manager, package_snapshot, monkeypatch):
    class PluginPackages(AptPackagesOperation):
        pass

    monkeypatch.setattr(PluginPackages, '__module__', 'plugins.bash_util.operations')
    run_operations_with_manager(mock_manager, [PluginPackages()], 'install', configSnapshot=package_snapshot)
    assert any('install -y screen' in cmd for cmd, _ in mock_manager.run_history)


def test_cancelled_operation_does_not_disable_another_operation_from_same_plugin(mock_manager, package_snapshot):
    plugin = PluginOperation()
    run_operations_with_manager(mock_manager, [PluginOperation(cancel=True), AptPackagesOperation(), plugin],
                                'install', configSnapshot=package_snapshot)
    assert plugin.applied
    assert any('install -y screen' in cmd for cmd, _ in mock_manager.run_history)


def test_repeated_operation_instance_keeps_each_prepared_configuration(mock_manager, package_snapshot):
    class RepeatedOperation(PluginOperation):
        def __init__(self):
            super().__init__()
            self.prepared = 0
            self.appliedValues = []

        def gather_config(self, mgr, *, configSnapshot=None):
            self.prepared += 1
            return {'value': self.prepared}

        def apply(self, mgr, configs):
            self.appliedValues.append(configs['value'])
            return OperationLogRecord(self.name, True)

    operation = RepeatedOperation()
    run_operations_with_manager(mock_manager, [operation, AptPackagesOperation(), operation], 'repeat',
                                configSnapshot=package_snapshot)
    assert operation.appliedValues == [1, 2]
    assert any('install -y curl' in cmd for cmd, _ in mock_manager.run_history)


def test_standalone_package_pipeline_uses_same_rules(mock_manager, package_snapshot, monkeypatch):
    monkeypatch.setattr('sys.argv', ['packages.py', 'all'])
    monkeypatch.setattr('lib.operations.load_config_snapshot', lambda: package_snapshot)
    pipeline = OperationPipeline([AptPackagesOperation(), PipPackagesOperation()], managerFactory=lambda: mock_manager)
    report = pipeline.run_cli('packages')
    assert not report.hasErrors
    pipCommands = [shlex.split(cmd) for cmd, _ in mock_manager.run_history if cmd.startswith('pip3')]
    assert pipCommands == [['pip3', 'install', '--break-system-packages', '--', 'requests>=2']]
    assert not any('screen' in cmd for cmd, _ in mock_manager.run_history)
