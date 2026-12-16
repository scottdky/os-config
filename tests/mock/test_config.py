import os
import sys
import pytest
import yaml
from unittest.mock import MagicMock, patch

# Add project root to sys.path so we can import lib
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))

from lib import config

pytestmark = pytest.mark.mock


@pytest.fixture
def clean_env(tmp_path):
    """Setup a temporary directory structure for config testing."""
    root = tmp_path
    core_dir = root / "core"
    core_dir.mkdir()
    plugins_dir = root / "plugins" / "myplugin"
    plugins_dir.mkdir(parents=True)

    with patch("lib.config._get_project_root", return_value=str(root)):
        yield root


def test_find_config_files(clean_env):
    """Core loads before alphabetical plugins, with root always last."""
    root = clean_env
    expected = [
        "core/config.yaml",
        "core/nested/config.yaml",
        "plugins/alpha/nested/config.yaml",
        "plugins/myplugin/config.yaml",
        "plugins/zeta/config.yaml",
        "config.yaml",
    ]
    # Create in reverse order to ensure discovery does not use creation order.
    for name in reversed(expected):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    files = config._find_config_files()

    assert files == [str(root / name) for name in expected]


def test_deep_merge():
    """Test deep merge logic."""
    base = {
        "network": {
            "ssid": "base",
            "pass": "base",
            "ip": "1.1.1.1"
        },
        "tools": ["vim", "git"]
    }

    update = {
        "network": {
            "ssid": "update"
        },
        "tools": ["nano"]
    }

    config._deep_merge(base, update)

    assert base["network"]["ssid"] == "update"
    assert base["network"]["pass"] == "base"
    assert base["network"]["ip"] == "1.1.1.1"
    assert base["tools"] == ["nano"]


@pytest.mark.parametrize("include_root", [False, True])
def test_config_override_hierarchy(clean_env, include_root):
    """Test full config loading hierarchy."""
    root = clean_env

    plugin_config = {
        "test_section": {
            "plugin_val": "plugin",
            "common_val": "plugin"
        },
        "custom_files": {"files": [{"target": "/home/pi/.screenrc"}]},
    }
    with open(root / "plugins/myplugin/config.yaml", "w", encoding="utf-8") as f:
        yaml.dump(plugin_config, f)

    core_config = {
        "test_section": {
            "core_val": "core",
            "common_val": "core",
            "root_val": "core_override"
        },
        "custom_files": {"files": []},
    }
    with open(root / "core/config.yaml", "w", encoding="utf-8") as f:
        yaml.dump(core_config, f)

    root_config = {
        "test_section": {
            "root_val": "root",
            "common_val": "root"
        }
    }
    if include_root:
        with open(root / "config.yaml", "w", encoding="utf-8") as f:
            yaml.dump(root_config, f)

    full_config = config._load_and_merge_configs()
    section = full_config["test_section"]

    assert section["plugin_val"] == "plugin"
    assert section["core_val"] == "core"
    assert section["root_val"] == ("root" if include_root else "core_override")
    assert section["common_val"] == ("root" if include_root else "plugin")
    assert full_config["custom_files"]["files"] == [{"target": "/home/pi/.screenrc"}]


def test_later_alphabetical_plugin_overrides_earlier_plugin(clean_env):
    """Plugin name controls conflicts even when files have different depths."""
    for name, value in [("zeta/nested", "zeta"), ("alpha", "alpha")]:
        path = clean_env / "plugins" / name / "config.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(yaml.safe_dump({"example": {"value": value}}), encoding="utf-8")

    assert config.load_config("example") == {"value": "zeta"}


def test_external_configs_merge_with_local_plugins_then_root_and_are_read_once(clean_env):
    external = clean_env / 'separate-repository'
    resources = external / 'resources'
    resources.mkdir(parents=True)
    documents = [
        (clean_env / 'core/config.yaml', {'example': {'value': 'core', 'core': True}}),
        (clean_env / 'plugins/myplugin/config.yaml', {'example': {'value': 'local', 'local': True}}),
        (resources / 'config.yaml', {'example': {'value': 'external', 'external': True}}),
        (clean_env / 'config.yaml', {'plugins': {'zeta': str(external)}, 'example': {'root': True}}),
    ]
    for path, values in documents:
        path.write_text(yaml.safe_dump(values), encoding='utf-8')

    with patch('lib.config.yaml.safe_load', wraps=yaml.safe_load) as parse:
        snapshot = config.load_config_snapshot()
        assert parse.call_count == len(documents)
    assert [source.path for source in snapshot.sources] == [str(path) for path, _ in documents]
    assert snapshot.get_section('example') == {'value': 'external', 'core': True, 'local': True,
                                             'external': True, 'root': True}
    pluginSource = snapshot.sources[2]
    assert (pluginSource.pluginName, pluginSource.pluginPath) == ('zeta', str(external))

    # The explicit name, rather than the repository's directory name, determines order.
    rootValues = {'plugins': {'alpha': str(external)}}
    (clean_env / 'config.yaml').write_text(yaml.safe_dump(rootValues), encoding='utf-8')
    assert config.load_config('example')['value'] == 'local'
    rootValues['example'] = {'value': 'root'}
    (clean_env / 'config.yaml').write_text(yaml.safe_dump(rootValues), encoding='utf-8')
    assert config.load_config('example')['value'] == 'root'


def test_external_path_replaces_local_plugin_and_is_relative_to_project(clean_env, monkeypatch):
    external = clean_env / 'separate-repository'
    external.mkdir()
    (external / 'config.yaml').write_text('example: {external: true}\n', encoding='utf-8')
    (clean_env / 'plugins/myplugin/config.yaml').write_text('example: {old_local: true}\n', encoding='utf-8')
    (clean_env / 'config.yaml').write_text('plugins: {myplugin: separate-repository}\n', encoding='utf-8')
    monkeypatch.chdir(clean_env / 'core')

    snapshot = config.load_config_snapshot()
    assert snapshot.get_section('example') == {'external': True}
    assert [source.path for source in snapshot.sources] == [str(external / 'config.yaml'),
                                                          str(clean_env / 'config.yaml')]


@pytest.mark.parametrize('plugins, message', [
    ([], 'mapping'),
    (None, 'mapping'),
    ({'example': 123}, 'directory path'),
    ({'': 'core'}, 'name'),
    ({'example': 'missing-directory'}, 'does not exist'),
])
def test_invalid_external_plugin_settings_are_reported(clean_env, plugins, message):
    (clean_env / 'config.yaml').write_text(yaml.safe_dump({'plugins': plugins}), encoding='utf-8')
    with pytest.raises(ValueError, match=message):
        config.load_config_snapshot()


def test_invalid_yaml_is_reported_and_skipped(clean_env, capsys):
    invalid = clean_env / 'plugins/myplugin/config.yaml'
    invalid.write_text('example: [\n', encoding='utf-8')
    (clean_env / 'core/config.yaml').write_text('example: {value: core}\n', encoding='utf-8')
    snapshot = config.load_config_snapshot()
    assert snapshot.get_section('example') == {'value': 'core'}
    assert len(snapshot.sources) == 1
    assert f'Warning: Failed to load config file {invalid}' in capsys.readouterr().out


def test_symlink_destination_does_not_change_precedence(clean_env):
    """A plugin config linked outside its directory still overrides core."""
    source = clean_env / "shared.yaml"
    source.write_text("example: {value: plugin}\n", encoding="utf-8")
    (clean_env / "plugins/myplugin/config.yaml").symlink_to(source)
    (clean_env / "core/config.yaml").write_text("example: {value: core}\n", encoding="utf-8")

    assert config.load_config("example") == {"value": "plugin"}


def test_installer_lists_root_recipes_from_another_working_directory(clean_env, monkeypatch):
    """Root recipes reach the installer menu alongside inherited core recipes."""
    import install

    (clean_env / "core/config.yaml").write_text(
        "orchestrations:\n  basic_pi:\n    hostname: [hostname]\n",
        encoding="utf-8",
    )
    (clean_env / "config.yaml").write_text(
        "orchestrations:\n  image_test:\n    core: [partition]\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(clean_env / "core")
    seenChoices = []

    def select_recipe(choices, *args, **kwargs):
        seenChoices.extend(choices)
        return None

    monkeypatch.setattr(install, "get_single_selection", select_recipe)
    # Use a fake target and exit at the menu without running any operations.
    monkeypatch.setattr(install, "interactive_create_manager", MagicMock())
    install.run_install_cli()

    assert "basic_pi" in seenChoices
    assert "image_test" in seenChoices


def test_load_config_returns_yaml_values(monkeypatch):
    """Test that load_config returns YAML values without prompting."""

    def mock_input(_):
        raise RuntimeError("Input should not be called")

    monkeypatch.setattr('builtins.input', mock_input)

    test_config_data = {
        "op1": {
            "key1": "provided",
            "key2": "default"
        }
    }

    snapshot = config.ConfigSnapshot([config.ConfigSource("<test>", "root", test_config_data)])
    with patch("lib.config.load_config_snapshot", return_value=snapshot):
        res = config.load_config("op1")
        assert res["key1"] == "provided"
        assert res["key2"] == "default"


def test_resolve_config_values_reports_missing_required_keys():
    """Test pre-prompt resolution and missing-key detection."""
    required_configs = {
        "hostname": {"type": "str", "prompt": "Enter hostname"},
        "username": {"type": "str", "prompt": "Enter username"},
        "locale": {"type": "str", "default": "en_US.UTF-8"},
    }
    test_config_data = {
        "op_resolve": {
            "hostname": "my-host"
        }
    }

    snapshot = config.ConfigSnapshot([config.ConfigSource("<test>", "root", test_config_data)])
    with patch("lib.config.load_config_snapshot", return_value=snapshot):
        values, missing = config.resolve_config_values("op_resolve", required_configs)

    assert values["hostname"] == "my-host"
    assert values["locale"] == "en_US.UTF-8"
    assert missing == ["username"]


def test_config_null_no_prompt(monkeypatch):
    """Test that explicit null in config results in None value without prompting."""

    def mock_input(_):
        raise RuntimeError("Input should not be called")

    monkeypatch.setattr('builtins.input', mock_input)

    test_config_data = {
        "op_null": {
            "key1": None,
            "key2": "default"
        }
    }

    snapshot = config.ConfigSnapshot([config.ConfigSource("<test>", "root", test_config_data)])
    with patch("lib.config.load_config_snapshot", return_value=snapshot):
        res = config.load_config("op_null")
        assert res["key1"] is None
        assert res["key2"] == "default"


def test_snapshot_preserves_sources_and_isolates_returned_values(clean_env):
    documents = [
        ("core/config.yaml", "core", None, {"example": {"value": "core", "nested": {"items": ["core"]}}}),
        ("plugins/myplugin/config.yaml", "plugin", "myplugin", {"example": {"value": "plugin"}}),
        ("config.yaml", "root", None, {"example": {"value": "root"}}),
    ]
    for name, _, _, values in documents:
        (clean_env / name).write_text(yaml.safe_dump(values), encoding="utf-8")

    snapshot = config.load_config_snapshot()
    assert [(s.path, s.layer, s.pluginName, s.values) for s in snapshot.sources] == [
        (str(clean_env / name), layer, plugin, values) for name, layer, plugin, values in documents
    ]
    expected = {"value": "root", "nested": {"items": ["core"]}}
    assert snapshot.get_section("example") == expected

    # A prompt, operation, or caller inspecting a source cannot alter the snapshot.
    snapshot.get_section("example")["nested"]["items"].append("operation")
    snapshot.as_dict()["example"]["value"] = "caller"
    snapshot.sources[0].values["example"]["nested"]["items"].clear()
    assert snapshot.get_section("example") == expected
    assert snapshot.sources[0].values == documents[0][3]


def test_snapshot_reads_files_once_and_explicit_reload_sees_edits(clean_env):
    path = clean_env / "config.yaml"
    path.write_text("example: {value: original}\n", encoding="utf-8")
    with patch("lib.config.yaml.safe_load", wraps=yaml.safe_load) as parse:
        snapshot = config.load_config_snapshot()
        path.write_text("example: {value: edited}\n", encoding="utf-8")

        for _ in range(3):
            assert config.load_config("example", configSnapshot=snapshot) == {"value": "original"}
            values, missing = config.resolve_config_values("example", {}, configSnapshot=snapshot)
            assert values == {"value": "original"} and missing == []
        assert parse.call_count == 1

        assert config.load_config_snapshot().get_section("example") == {"value": "edited"}
        assert parse.call_count == 2
        # Legacy direct calls remain fresh; only an explicitly shared snapshot is reused.
        assert config.load_config("example") == {"value": "edited"}
        assert parse.call_count == 3


def test_snapshot_preserves_plugin_source_for_symlink(clean_env):
    source = clean_env / "external.yaml"
    source.write_text("example: {value: linked}\n", encoding="utf-8")
    link = clean_env / "plugins/myplugin/config.yaml"
    link.symlink_to(source)

    snapshot = config.load_config_snapshot()
    assert len(snapshot.sources) == 1
    document = snapshot.sources[0]
    assert (document.path, document.layer, document.pluginName) == (str(link), "plugin", "myplugin")
    assert snapshot.get_section("example") == {"value": "linked"}


def test_empty_snapshot_and_mutable_defaults_do_not_leak(monkeypatch):
    snapshot = config.ConfigSnapshot()
    monkeypatch.setattr(config, "load_config_snapshot", MagicMock(side_effect=AssertionError("Unexpected file load")))
    defaults = {"items": {"default": ["default"]}, "missing": {"type": "str"}}
    overrides = {"nested": {"value": "original"}}

    values, missing = config.resolve_config_values("example", defaults, overrides, configSnapshot=snapshot)
    assert missing == ["missing"]
    values["items"].append("operation")
    values["nested"]["value"] = "changed"
    assert defaults["items"]["default"] == ["default"]
    assert overrides == {"nested": {"value": "original"}}
    assert snapshot.as_dict() == {}


def test_partition_uses_snapshot_partition_section(mock_manager, monkeypatch):
    from core.partition import PartitionOperation

    snapshot = config.ConfigSnapshot([
        config.ConfigSource("<test>", "root", {
            "core": {"unrelated": True},
            "partition": {"add_partitions": [{"label": "data", "size_mb": 512}]},
        }),
    ])
    monkeypatch.setattr(config, "load_config_snapshot", MagicMock(side_effect=AssertionError("Unexpected file load")))
    values = PartitionOperation().gather_config(mock_manager, configSnapshot=snapshot)
    assert values == {"add_partitions": [{"label": "data", "size_mb": 512}]}
    values["add_partitions"][0]["size_mb"] = 1024
    assert snapshot.get_section("partition")["add_partitions"][0]["size_mb"] == 512


def test_installer_reuses_snapshot_across_recipes_despite_file_edits(clean_env, mock_manager, monkeypatch):
    import install
    from lib.operations import OperationBase, OperationLogRecord

    path = clean_env / "config.yaml"
    path.write_text(
        "orchestrations:\n  configure:\n    example: [first, second]\n"
        "example:\n  value: original\n  nested: [original]\n",
        encoding="utf-8",
    )
    (clean_env / "core/config.yaml").write_text("example: {inherited: core}\n", encoding="utf-8")
    seen = []

    class SessionOperation(OperationBase):
        def __init__(self, name):
            super().__init__("example", name, {})

        def prompt_missing_values(self, mgr, configsToPrompt, allConfigs):
            return {}

        def apply(self, mgr, configs):
            seen.append((self.name, configs["value"], list(configs["nested"]), configs["inherited"]))
            configs["nested"].append("changed by operation")
            path.write_text("example: {value: edited}\n", encoding="utf-8")
            return OperationLogRecord(self.name, False)

    monkeypatch.setattr(install, "build_operation_registry", lambda configSnapshot: {
        "example": {name: SessionOperation(name) for name in ("first", "second")},
    })
    monkeypatch.setattr(install, "interactive_create_manager", lambda: mock_manager)
    selections = iter([0, 0, None])

    def select(choices, *args, **kwargs):
        assert choices[0] == "configure"
        return next(selections)

    monkeypatch.setattr(install, "get_single_selection", select)
    with patch("lib.config.yaml.safe_load", wraps=yaml.safe_load) as parse:
        install.run_install_cli()
        assert parse.call_count == 2  # Each file once, across both recipes and all operations.

    assert seen == [
        (name, "original", ["original"], "core")
        for name in ("first", "second", "first", "second")
    ]
