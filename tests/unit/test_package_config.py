"""Package contribution and override rules, without target or filesystem access."""

import pytest

from lib.config import ConfigSnapshot, ConfigSource
from lib.package_config import resolve_package_plan

pytestmark = pytest.mark.unit


def source(layer, packages, plugin=None):
    path = f'/{layer}/{plugin + "/" if plugin else ""}config.yaml'
    return ConfigSource(path, layer, {'packages': packages}, plugin)


def test_only_selected_plugins_contribute_and_duplicates_keep_sources():
    snapshot = ConfigSnapshot([
        source('core', {'apt': ['git', 'curl']}),
        source('plugin', {'apt': ['curl', 'screen']}, 'bash_util'),
        source('plugin', {'apt': ['nginx']}, 'web'),
        source('root', {'apt': ['htop', 'git']}),
    ])
    plan = resolve_package_plan(snapshot, ['bash_util', 'bash_util'])
    configs = plan.operation_config('apt')
    assert configs['apt'] == ['git', 'curl', 'screen', 'htop']
    assert len(configs['packageSources']['curl']) == 2
    assert len(configs['packageSources']['git']) == 2
    assert 'plugin bash_util (/plugin/bash_util/config.yaml)' in configs['packageSources']['curl']
    assert resolve_package_plan(snapshot).operation_config('apt')['apt'] == ['git', 'curl', 'htop']


@pytest.mark.parametrize('root, expected', [
    ([], ['git', 'curl', 'screen']),
    ({}, ['git', 'curl', 'screen']),
    (['htop'], ['git', 'curl', 'screen', 'htop']),
    ({'add': ['htop'], 'remove': ['curl', 'unknown']}, ['git', 'screen', 'htop']),
    ({'remove': ['git'], 'add': ['git']}, ['curl', 'screen', 'git']),
    ({'replace': ['nano']}, ['nano']),
    ({'replace': []}, []),
])
def test_root_package_rules(root, expected):
    snapshot = ConfigSnapshot([
        source('core', {'apt': ['git', 'curl']}),
        source('plugin', {'apt': ['screen']}, 'bash_util'),
        source('root', {'apt': root}),
    ])
    assert resolve_package_plan(snapshot, ['bash_util']).operation_config('apt')['apt'] == expected


def test_each_kind_resolves_independently_and_only_when_selected():
    snapshot = ConfigSnapshot([
        source('core', {'apt': ['git'], 'pip': ['requests>=2']}),
        source('root', {'apt': {'replace': []}, 'pip': {'add': ['urllib3<3']}}),
    ])
    plan = resolve_package_plan(snapshot)
    assert plan.operation_config('apt')['apt'] == []
    assert plan.operation_config('pip')['pip'] == ['requests>=2', 'urllib3<3']
    invalidPip = ConfigSnapshot([source('root', {'apt': ['git'], 'pip': None})])
    assert resolve_package_plan(invalidPip, kinds=['apt']).operation_config('apt')['apt'] == ['git']


def test_pip_normalizes_names_deduplicates_and_keeps_distinct_constraints():
    snapshot = ConfigSnapshot([
        source('core', {'pip': ['My_Package[SECURITY]>=1', 'requests>=2']}),
        source('plugin', {'pip': ['my-package[security] >= 1', 'requests<3']}, 'one'),
        source('plugin', {'pip': ['requests==1']}, 'inactive'),
    ])
    configs = resolve_package_plan(snapshot, ['one']).operation_config('pip')
    assert configs['pip'] == ['my-package[security]>=1', 'requests>=2', 'requests<3']
    assert len(configs['packageSources']['my-package[security]>=1']) == 2


def test_pip_remove_by_normalized_name_removes_all_variants_before_adding():
    snapshot = ConfigSnapshot([
        source('core', {'pip': ['My_Package[security]>=1; python_version < "3.12"']}),
        source('plugin', {'pip': ['my.package @ https://example.org/pkg.whl', 'other>=1']}, 'one'),
        source('root', {'pip': {'add': ['MY-package==3'], 'remove': ['my_package']}}),
    ])
    configs = resolve_package_plan(snapshot, ['one']).operation_config('pip')
    assert configs['pip'] == ['other>=1', 'my-package==3']
    assert configs['packageSources']['my-package==3'] == ['root (/root/config.yaml)']


def test_pip_markers_and_conflicts_are_preserved_for_target_resolver():
    snapshot = ConfigSnapshot([
        source('core', {'pip': ['example==1; python_version < "3.10"']}),
        source('plugin', {'pip': ['example==2; python_version < "3.10"']}, 'one'),
    ])
    requirements = resolve_package_plan(snapshot, ['one']).operation_config('pip')['pip']
    assert requirements == ['example==1; python_version < "3.10"', 'example==2; python_version < "3.10"']


@pytest.mark.parametrize('value, match', [
    (None, 'expected a list'),
    ('git', 'expected a list'),
    ([1], 'non-empty strings'),
    ([''], 'non-empty strings'),
    (['--allow-unauthenticated'], 'invalid apt package name'),
    ({'replace': [], 'add': []}, 'cannot be combined'),
    ({'replace': [], 'remove': []}, 'cannot be combined'),
    ({'append': []}, 'unknown package actions'),
    ({'add': None}, 'expected a list'),
    ({'remove': 'git'}, 'expected a list'),
])
def test_invalid_root_config_has_source_and_key_in_error(value, match):
    with pytest.raises(ValueError, match=match) as error:
        resolve_package_plan(ConfigSnapshot([source('root', {'apt': value})]))
    assert 'root (/root/config.yaml): packages.apt' in str(error.value)


@pytest.mark.parametrize('value', [['--upgrade'], ['requests=>2'], {'remove': ['requests>=2']},
                                   {'remove': ['requests[security]']}, {'remove': ['requests; os_name=="posix"']}])
def test_invalid_pip_requirements_and_removal_selectors(value):
    with pytest.raises(ValueError, match='packages.pip'):
        resolve_package_plan(ConfigSnapshot([source('root', {'pip': value})]))


@pytest.mark.parametrize('layer, plugin', [('core', None), ('plugin', 'one')])
def test_only_root_can_remove_or_replace(layer, plugin):
    with pytest.raises(ValueError, match='belong in root config'):
        resolve_package_plan(ConfigSnapshot([source(layer, {'apt': {'replace': []}}, plugin)]), ['one'])


def test_inactive_and_unowned_plugin_package_documents_are_ignored():
    snapshot = ConfigSnapshot([
        source('plugin', {'apt': None}, 'inactive'),
        source('plugin', {'apt': ['shared-package']}),
        source('root', {'apt': ['git']}),
    ])
    assert resolve_package_plan(snapshot, ['one']).operation_config('apt')['apt'] == ['git']


def test_plan_and_operation_copies_do_not_mutate_snapshot_or_other_runs():
    snapshot = ConfigSnapshot([
        source('core', {'apt': ['git']}),
        source('plugin', {'apt': ['screen']}, 'bash_util'),
    ])
    original = snapshot.sources
    plan = resolve_package_plan(snapshot, ['bash_util'])
    configs = plan.operation_config('apt')
    configs['apt'].clear()
    configs['packageSources']['git'].clear()
    assert plan.operation_config('apt')['apt'] == ['git', 'screen']
    assert plan.operation_config('apt')['packageSources']['git']
    assert resolve_package_plan(snapshot).operation_config('apt')['apt'] == ['git']
    assert snapshot.sources == original


def test_multiple_core_and_plugin_files_contribute_without_changing_other_list_rules():
    snapshot = ConfigSnapshot([
        ConfigSource('/core/config.yaml', 'core', {'packages': {'apt': ['git']}, 'custom_files': {'files': ['one']}}),
        source('core', {'apt': ['curl']}),
        source('plugin', {'apt': ['screen']}, 'bash_util'),
        source('plugin', {'apt': ['cdargs']}, 'bash_util'),
        ConfigSource('/config.yaml', 'root', {'custom_files': {'files': ['two']}}),
    ])
    assert snapshot.get_section('custom_files')['files'] == ['two']
    assert resolve_package_plan(snapshot, ['bash_util']).operation_config('apt')['apt'] == ['git', 'curl', 'screen', 'cdargs']
