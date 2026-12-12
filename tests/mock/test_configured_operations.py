"""Operation factories receive the installer's existing snapshot."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.custom_files import CustomFilesOperation
from lib.config import ConfigSnapshot
from lib import orchestration


def test_registry_factory_uses_shared_snapshot_and_rejects_duplicates(monkeypatch):
    snapshot = ConfigSnapshot()
    factory = Mock(return_value=[CustomFilesOperation()])
    module = SimpleNamespace(__name__='plugins.example', get_operations=factory)
    monkeypatch.setattr(orchestration, '_import_operation_modules', lambda name: [module] if name == 'plugins' else [])
    monkeypatch.setattr(orchestration, 'load_config_snapshot', Mock(side_effect=AssertionError('unexpected reload')))
    monkeypatch.setattr(orchestration, '_iter_operation_subclasses', lambda base: [])
    assert list(orchestration.build_operation_registry(snapshot)['custom_files']) == ['files']
    factory.assert_called_once_with(snapshot)
    factory.return_value = [CustomFilesOperation(), CustomFilesOperation()]
    with pytest.raises(ValueError, match='Duplicate operation'):
        orchestration.build_operation_registry(snapshot)


@pytest.mark.parametrize('result', [None, {}, [object()]])
def test_registry_rejects_invalid_factory_results(monkeypatch, result):
    module = SimpleNamespace(__name__='plugins.example', get_operations=lambda snapshot: result)
    monkeypatch.setattr(orchestration, '_import_operation_modules', lambda name: [module] if name == 'plugins' else [])
    with pytest.raises(ValueError, match='must return a list of operations'):
        orchestration.build_operation_registry(ConfigSnapshot())
