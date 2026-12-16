#!/usr/bin/env python3

"""Utilities for operation configuration loading and prompting.

Additional info (multi-line): this module defines the contract between
operation schemas (``REQUIRED_CONFIGS`` in Python modules) and YAML values
(``config.yaml`` hierarchy).

REQUIRED_CONFIGS field schema (per key):
        - ``type`` (str, optional): cast hint for prompted input. Supported aliases:
            bool/int/float/str.
        - ``prompt`` (str, optional): prompt text. May include ``{default}``.
        - ``default`` (Any, optional): static fallback used when YAML key is missing.
        - ``secure`` (bool, optional): if true, prompt using hidden input with
            confirmation (for secrets like passwords).

YAML value rules (per operation section):
        - Key present with value -> use that value.
        - Key present with ``null`` -> explicit None value.
        - Key missing -> unresolved; if key exists in REQUIRED_CONFIGS and no static
            default applies, it is reported as missing and prompted later.

Resolution flow:
    1) Load a ``ConfigSnapshot`` once for an installer session or standalone run.
    2) ``resolve_config_values``: copy an operation's values from the snapshot,
       apply static defaults, and report missing keys (no prompting).
    3) Operation layer prompts unresolved keys (``OperationBase.prompt_missing_values``).
"""

from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Literal, Optional
import yaml
from yaml.parser import ParserError
from yaml.scanner import ScannerError

CONFIG_FILE = 'config.yaml'


@dataclass(frozen=True)
class ConfigSource:
    """One YAML file before merging, with its place in the configuration hierarchy.

    ``path`` is the absolute discovery path, preserving plugin ownership when
    the file is a symlink. ``pluginName`` is the name in root ``plugins`` or the
    directory immediately beneath plugins; it is None for core, root, and a
    shared plugins/config.yaml file.
    ``pluginPath`` records the plugin directory, including external locations.
    """

    path: str
    layer: Literal['core', 'plugin', 'root']
    values: Dict[str, Any] = field(repr=False)
    pluginName: str | None = None
    pluginPath: str | None = None


class ConfigSnapshot:
    """A loaded configuration, independent of later file edits or caller mutations.

    Sources are retained in precedence order for inspection and future
    source-specific resolution. Accessors return independent copies; operation
    prompting and execution cannot modify another operation's settings.
    """

    def __init__(self, sources: Iterable[ConfigSource] = ()) -> None:
        self._sources = tuple(deepcopy(source) for source in sources)
        self._mergedConfig: Dict[str, Any] = {}
        for source in self._sources:
            _deep_merge(self._mergedConfig, deepcopy(source.values))

    @property
    def sources(self) -> tuple[ConfigSource, ...]:
        """Return the original source documents and metadata in load order."""
        return deepcopy(self._sources)

    def as_dict(self) -> Dict[str, Any]:
        """Return a copy of the complete merged configuration."""
        return deepcopy(self._mergedConfig)

    def get_section(self, operation: str) -> Dict[str, Any]:
        """Return an independent operation section, or {} for a non-mapping."""
        section = self._mergedConfig.get(operation, {})
        return deepcopy(section) if isinstance(section, dict) else {}


BOOL_TRUE = {"true", "yes", "on", "1"}
BOOL_FALSE = {"false", "no", "off", "0"}

TYPE_ALIASES = {
    "bool": "bool", "boolean": "bool",
    "int": "int", "integer": "int",
    "float": "float", "number": "float",
    "str": "str", "string": "str",
    # "list": "list", "seq": "list", "sequence": "list",
    # "dict": "dict", "map": "dict",
}

def _norm(s: str) -> str:
    return str(s).strip().lower()

def _parse_bool(s: str) -> bool:
    n = _norm(s)
    if n in BOOL_TRUE: return True
    if n in BOOL_FALSE: return False
    raise ValueError(f"expected boolean (true/yes/on/1 or false/no/off/0), got '{s}'")

def _parse_int(s: str) -> int:
    return int(str(s).strip())

def _parse_float(s: str) -> float:
    return float(str(s).strip())

CASTERS = {
    "bool": _parse_bool,
    "int": _parse_int,
    "float": _parse_float,
    "str": str,
}

def _cast_value(value: str, typeName: Optional[str]) -> Any:
    """Convert a string value to a specified type.

    If typeName is None, it will attempt to infer the type (bool, int, float, str).

    Args:
        value (str): The string value to convert.
        typeName (Optional[str]): The target type as a string. Supported types are
                                  "bool", "int", "float", "str". If None, type will be inferred.

    Returns:
        Any: The converted value in the specified or inferred type.

    Raises:
        ValueError: If the conversion fails for the specified type.
    """
    if typeName:
        t = TYPE_ALIASES.get(typeName.lower())
        if t in CASTERS:
            try:
                return CASTERS[t](value)
            except Exception as e:
                raise ValueError(f"Could not convert '{value}' to {t}: {e}") from e
        # Unknown type -> fall back to inference
    # Inference: bool -> int -> float -> str
    try:
        return _parse_bool(value)
    except ValueError:
        pass
    try:
        return int(str(value).strip())
    except ValueError:
        pass
    try:
        return float(str(value).strip())
    except ValueError:
        return value

def _get_project_root() -> str:
    """Returns the absolute path to the project root."""
    # This file is in lib/config.py, so root is parent of parent
    return str(Path(__file__).resolve().parents[1])

def _find_config_files() -> list[str]:
    """Find in-tree configs in precedence order: core, alphabetical plugins, then root.

    Paths within core and plugins are sorted alphabetically relative to their
    search root. Preserve discovery paths so a symlink's destination does not
    change its precedence or source plugin.
    """
    rootPath = Path(_get_project_root())
    foundFiles: list[Path] = []

    for searchRoot in (rootPath / 'core', rootPath / 'plugins'):
        if searchRoot.exists():
            foundFiles.extend(sorted(
                searchRoot.rglob(CONFIG_FILE),
                key=lambda path: path.relative_to(searchRoot).as_posix(),
            ))

    rootConfig = rootPath / CONFIG_FILE
    if rootConfig.exists():
        foundFiles.append(rootConfig)

    return [str(path) for path in foundFiles]

def _deep_merge(base: Dict[str, Any], update: Dict[str, Any]) -> None:
    """Recursively merge update dict into base dict. Returns nothing, modifies base in place."""
    for k, v in update.items():
        if k in base and isinstance(base[k], dict) and isinstance(v, dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v

def _read_config_file(path: str | Path) -> Dict[str, Any] | None:
    """Read one settings mapping, reporting unreadable or invalid YAML."""
    try:
        with open(path, 'r', encoding='utf-8') as stream:
            data = yaml.safe_load(stream) or {}
    except (OSError, ParserError, ScannerError) as exc:
        print(f'Warning: Failed to load config file {path}: {exc}')
        return None
    if not isinstance(data, dict):
        raise ValueError(f'Configuration file {path} must contain a mapping.')
    return data


def _external_plugin_paths(rootPath: Path, rootValues: Dict[str, Any]) -> dict[str, Path]:
    """Resolve root plugins: entries against the project directory, never the CWD."""
    configured = rootValues.get('plugins', {})
    if not isinstance(configured, dict):
        raise ValueError('Root plugins must be a mapping of plugin names to directories.')
    paths = {}
    for name, directory in configured.items():
        if (not isinstance(name, str) or not name.strip()
                or not isinstance(directory, str) or not directory.strip()):
            raise ValueError('Each root plugins entry needs a name and a directory path.')
        path = (rootPath / Path(directory).expanduser()).absolute()
        if not path.is_dir():
            raise ValueError(f'Plugin directory for {name!r} does not exist: {path}')
        paths[name] = path
    return paths


def load_config_snapshot() -> ConfigSnapshot:
    """Read YAML once, merging core, alphabetical plugins, then root settings.

    Root is read first to locate external plugin directories, but its values are
    merged last. Explicit locations replace an in-tree plugin with the same name.
    External locations supply YAML and resources; the operation registry also
    loads their optional <plugin-name>.py entrypoints.
    """
    rootPath = Path(_get_project_root())
    rootConfig = rootPath / CONFIG_FILE
    rootValues = _read_config_file(rootConfig) if rootConfig.exists() else None
    pluginPaths = _external_plugin_paths(rootPath, rootValues or {})
    sources: list[ConfigSource] = []

    for fpath in _find_config_files():
        relativePath = Path(fpath).relative_to(rootPath)
        pluginName = None
        pluginPath = None
        layer: Literal['core', 'plugin', 'root']
        if relativePath == Path(CONFIG_FILE):
            continue  # Already read; append after all plugin sources.
        if relativePath.parts[0] == 'core':
            layer = 'core'
        else:
            layer = 'plugin'
            if len(relativePath.parts) > 2:
                pluginName = relativePath.parts[1]
                if pluginName in pluginPaths:
                    continue
                pluginPath = str(rootPath / 'plugins' / pluginName)
        values = _read_config_file(fpath)
        if values is not None:
            sources.append(ConfigSource(fpath, layer, values, pluginName, pluginPath))

    for pluginName, pluginPath in pluginPaths.items():
        for path in sorted(pluginPath.rglob(CONFIG_FILE)):
            values = _read_config_file(path)
            if values is not None:
                sources.append(ConfigSource(str(path), 'plugin', values, pluginName, str(pluginPath)))

    # External and in-tree plugin configs share the same alphabetical order.
    def source_order(source: ConfigSource) -> tuple[int, str]:
        if source.layer == 'core':
            return 0, str(Path(source.path).relative_to(rootPath / 'core'))
        if source.pluginPath is not None:
            return 1, f'{source.pluginName}/{Path(source.path).relative_to(source.pluginPath).as_posix()}'
        return 1, str(Path(source.path).relative_to(rootPath / 'plugins'))

    sources.sort(key=source_order)
    if rootValues is not None:
        sources.append(ConfigSource(str(rootConfig), 'root', rootValues))

    return ConfigSnapshot(sources)


def _load_and_merge_configs() -> Dict[str, Any]:
    """Load a fresh snapshot and return its merged values for legacy callers."""
    return load_config_snapshot().as_dict()


def load_merged_config() -> Dict[str, Any]:
    """Load fresh YAML and return the fully merged configuration tree.

    Use ``load_config_snapshot`` when multiple operations should share one load.

    Returns:
        Dict[str, Any]: Merged config values from all discovered config files.
    """
    return _load_and_merge_configs()

def load_config(operation: str, requiredConfigs: Optional[Dict[str, Any]] = None,
                *, configSnapshot: ConfigSnapshot | None = None) -> Dict[str, Any]:
    """Load merged YAML configuration for one operation section.

    Additional info (multi-line): this function only reads and returns values
    from config files. It does not prompt users and does not inject schema
    metadata into returned values.

    Args:
        operation (str): Section name to load from YAML hierarchy.
        requiredConfigs (Dict[str, Any], optional): Unused compatibility
            parameter retained for legacy callers.
        configSnapshot: Already loaded configuration. Without one, load fresh
            YAML for this call; there is no process-global cache.

    Returns:
        Dict[str, Any]: Values found under the operation section.
    """
    _ = requiredConfigs
    if configSnapshot is None:
        configSnapshot = load_config_snapshot()
    return configSnapshot.get_section(operation)


def _with_schema_defaults(requiredConfigs: Dict[str, Any], configValues: Dict[str, Any]) -> Dict[str, Any]:
    """Apply non-None schema defaults to missing keys.

    Args:
        requiredConfigs (Dict[str, Any]): Schema metadata by key.
        configValues (Dict[str, Any]): Existing config values.

    Returns:
        Dict[str, Any]: New config dict with schema defaults applied.
    """
    resolvedConfig = deepcopy(configValues)

    for key, schema in requiredConfigs.items():
        if key in resolvedConfig:
            continue

        defaultValue = schema.get('default')
        if defaultValue is not None:
            resolvedConfig[key] = deepcopy(defaultValue)

    return resolvedConfig


def get_missing_required_keys(requiredConfigs: Dict[str, Any], configValues: Dict[str, Any]) -> list[str]:
    """Return required keys that still need user input.

    Args:
        requiredConfigs (Dict[str, Any]): Schema metadata by key.
        configValues (Dict[str, Any]): Current resolved values.

    Returns:
        list[str]: Required keys that are unresolved.
    """
    missingKeys: list[str] = []

    for key in requiredConfigs:
        if key not in configValues:
            missingKeys.append(key)
            continue

        value = configValues.get(key)
        if isinstance(value, str) and value == '':
            missingKeys.append(key)

    return missingKeys


def resolve_config_values(operation: str, requiredConfigs: Dict[str, Any],
                          overrides: Dict[str, Any] | None = None, *,
                          configSnapshot: ConfigSnapshot | None = None) -> tuple[Dict[str, Any], list[str]]:
    """Resolve operation config values without prompting.

    Additional info (multi-line): this function is intended for pre-mount
    planning. It merges YAML values with optional programmatic overrides,
    applies static schema defaults, and reports unresolved required keys.

    Args:
        operation (str): Section name in config.yaml.
        requiredConfigs (Dict[str, Any]): Schema dict for the operation.
        overrides (Dict[str, Any] | None): Optional in-memory overrides.
        configSnapshot: Reuse this loaded configuration instead of reading YAML.

    Returns:
        tuple[Dict[str, Any], list[str]]: Resolved values and unresolved required keys.
    """
    configValues = load_config(operation, configSnapshot=configSnapshot)

    if overrides:
        configValues.update(overrides)

    resolvedValues = _with_schema_defaults(requiredConfigs, configValues)
    missingKeys = get_missing_required_keys(requiredConfigs, resolvedValues)
    return resolvedValues, missingKeys

def get_config_value(configs: Optional[Dict[str, Any]], key: str, default: Any) -> Any:
    """Get a configuration value for a specific key.

    Args:
        configs (Optional[Dict[str, Any]]): The configuration dictionary.
        key (str): The key for which the value is being requested.
        default (Any): Default value to return if the key is not found.

    If configs is None or does not contain the key, it will return the default value,
    else it will return the value from the configs dictionary.

    Returns:
        Any: The value for the specified key, either from the config file or the default value.
    """
    if configs:
        return configs.get(key, default)
    else:
        return default

# Example usage:
if __name__ == "__main__":
    config = load_config('serialport')
    print(config)
