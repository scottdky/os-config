"""External Python discovery uses the same registered bundles as YAML."""

import pytest

from lib.config import ConfigSnapshot, ConfigSource
from lib.orchestration import build_operation_registry


def test_external_python_selected_once_and_removed_with_configuration(tmp_path):
    plugin = tmp_path / 'example'
    plugin.mkdir()
    (plugin / 'example.py').write_text('''
from lib.operations import OperationBase
class ExampleOperation(OperationBase):
    def __init__(self):
        super().__init__('example', 'install', {})
    def prompt_missing_values(self, *args):
        return {}
    def apply(self, *args):
        return False
''')
    source = ConfigSource(str(plugin / 'config.yaml'), 'plugin', {}, 'example', str(plugin))
    root = ConfigSource(str(tmp_path / 'config.yaml'), 'root', {'plugins': {'example': str(plugin)}})
    snapshot = ConfigSnapshot([source, source, root])
    for _ in range(2):
        registry = build_operation_registry(snapshot)
        assert set(registry['example']) == {'install'}
        assert registry['example']['install'].pluginName == 'example'
    assert 'example' not in build_operation_registry(ConfigSnapshot())


def test_external_python_conflicting_yaml_operation_is_reported(tmp_path):
    plugin = tmp_path / 'example'
    plugin.mkdir()
    (plugin / 'example.py').write_text('''
from lib.operations import OperationBase
class ExampleOperation(OperationBase):
    def __init__(self):
        super().__init__('example', 'install', {})
    def prompt_missing_values(self, *args):
        return {}
    def apply(self, *args):
        return False
''')
    snapshot = ConfigSnapshot([
        ConfigSource(str(plugin / 'config.yaml'), 'plugin',
                     {'example': {'file_operations': {'install': []}}}, 'example', str(plugin)),
        ConfigSource(str(tmp_path / 'config.yaml'), 'root', {'plugins': {'example': str(plugin)}}),
    ])
    with pytest.raises(ValueError, match='Duplicate operation discovered: example.install'):
        build_operation_registry(snapshot)
