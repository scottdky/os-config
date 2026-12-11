"""Resolve core, selected-plugin, and root package requests during run preparation."""

from collections.abc import Iterable
from dataclasses import dataclass, field
import re
from typing import Any, Literal

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from lib.config import ConfigSnapshot, ConfigSource

PackageKind = Literal['apt', 'pip']
APT_NAME = re.compile(r'[a-z0-9][a-z0-9+.-]*(?::[a-z0-9][a-z0-9-]*)?')


@dataclass
class PackageRequest:
    """One requirement and the configuration files requesting it."""

    text: str
    name: str
    sources: list[str] = field(default_factory=list)


@dataclass
class PackagePlan:
    """Final requests for the package operations selected in one run."""

    requests: dict[PackageKind, list[PackageRequest]]

    def operation_config(self, kind: PackageKind) -> dict[str, Any]:
        """Return independent settings and source labels for an atomic operation."""
        requests = self.requests[kind]
        return {
            kind: [request.text for request in requests],
            'packageSources': {request.text: list(request.sources) for request in requests},
        }


def parse_package_list(value: Any, kind: PackageKind, context: str, *, removal: bool = False) -> list[PackageRequest]:
    """Validate package entries, preserving pip markers for evaluation on the target.

    Removal entries must be names, without versions, extras, URLs, or markers.
    Apt entries are Debian package names, optionally qualified with :architecture.
    Pip additions accept named PEP 508 requirements, including URLs and markers.
    """
    if not isinstance(value, list):
        raise ValueError(f'{context}: expected a list of package strings, got {type(value).__name__}.')
    requests = []
    for entry in value:
        if not isinstance(entry, str) or not entry.strip():
            raise ValueError(f'{context}: package entries must be non-empty strings, got {entry!r}.')
        entry = entry.strip()
        if kind == 'apt':
            if not APT_NAME.fullmatch(entry):
                raise ValueError(f'{context}: invalid apt package name {entry!r}; use name or name:architecture.')
            requests.append(PackageRequest(entry, entry))
            continue
        try:
            requirement = Requirement(entry)
        except InvalidRequirement as exc:
            raise ValueError(f'{context}: invalid pip requirement {entry!r}: {exc}') from exc
        if removal and (requirement.extras or requirement.specifier or requirement.url or requirement.marker):
            raise ValueError(f'{context}: remove pip packages by project name only, got {entry!r}.')
        requirement.name = canonicalize_name(requirement.name)
        requirement.extras = {canonicalize_name(extra) for extra in requirement.extras}
        requests.append(PackageRequest(str(requirement), requirement.name))
    return requests


def _source_label(source: ConfigSource) -> str:
    owner = f'plugin {source.pluginName}' if source.layer == 'plugin' else source.layer
    return f'{owner} ({source.path})'


def _apply_source(requests: dict[str, PackageRequest], source: ConfigSource, kind: PackageKind) -> None:
    """Apply one contributing file; only root files can remove or replace requests."""
    if 'packages' not in source.values:
        return
    label = _source_label(source)
    section = source.values['packages']
    if not isinstance(section, dict):
        raise ValueError(f'{label}: packages must be a mapping.')
    if kind not in section:
        return
    value = section[kind]
    context = f'{label}: packages.{kind}'
    removals: list[PackageRequest] = []
    replace = False
    if isinstance(value, dict):
        if source.layer != 'root':
            raise ValueError(f'{context}: core and plugin packages must be lists; add/remove/replace belong in root config.')
        unknown = value.keys() - {'add', 'remove', 'replace'}
        if unknown:
            raise ValueError(f'{context}: unknown package actions: {", ".join(sorted(map(str, unknown)))}.')
        replace = 'replace' in value
        if replace and len(value) != 1:
            raise ValueError(f'{context}: replace cannot be combined with add or remove.')
        removals = parse_package_list(value.get('remove', []), kind, f'{context}.remove', removal=True)
        action = 'replace' if replace else 'add'
        additions = parse_package_list(value.get(action, []), kind, f'{context}.{action}')
    else:
        additions = parse_package_list(value, kind, context)

    if replace:
        requests.clear()
    removedNames = {request.name for request in removals}
    for key in list(requests):
        if requests[key].name in removedNames:
            del requests[key]
    for request in additions:
        existing = requests.setdefault(request.text, request)
        if label not in existing.sources:
            existing.sources.append(label)


def resolve_package_plan(configSnapshot: ConfigSnapshot, selectedPlugins: Iterable[str] = (),
                         kinds: Iterable[PackageKind] = ('apt', 'pip')) -> PackagePlan:
    """Combine contributing files once, retaining requirements and their sources.

    Generic configuration merging is deliberately bypassed for packages. Core
    files contribute first, then selected plugins in snapshot order, then root.
    Different pip constraints remain separate arguments for one target-side pip
    invocation; no host-side marker evaluation or version selection occurs here.
    """
    selectedPlugins = set(selectedPlugins)
    sources = configSnapshot.sources
    # Snapshots already retain core -> alphabetical plugins -> root order.
    contributing = [source for source in sources
                    if source.layer != 'plugin' or source.pluginName in selectedPlugins]
    resolved: dict[PackageKind, list[PackageRequest]] = {}
    for kind in dict.fromkeys(kinds):
        requests: dict[str, PackageRequest] = {}
        for source in contributing:
            _apply_source(requests, source, kind)
        resolved[kind] = list(requests.values())
    return PackagePlan(resolved)
