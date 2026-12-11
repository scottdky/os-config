#!/usr/bin/env python3
"""Manage generic package installations.

Installs the package lists resolved during run preparation, without prompting.

Usage: Configure 'packages' root in config.yaml.
"""
import sys
import shlex
from pathlib import Path
from typing import Any

# Ensure project root is in sys.path
sys.path.append(str(Path(__file__).resolve().parents[1])) # PROJECT_ROOT

from lib.managers import BaseManager
from lib.operations import OperationBase, OperationLogRecord, OperationPipeline
from lib.package_config import parse_package_list


def _package_sources(configs: dict[str, Any], packages: list[str]) -> str:
    """Include requesting files when reporting a failed package installation."""
    sources = configs.get('packageSources', {})
    details = [f'{package}: {", ".join(sources[package])}' for package in packages if package in sources]
    return f'\nRequested by: {"; ".join(details)}' if details else ''


class AptPackagesOperation(OperationBase):
    """Operation class for installing apt packages from config."""

    APT = 'apt'
    packageKind = 'apt'
    REQUIRED_CONFIGS = {}

    def __init__(self) -> None:
        super().__init__(moduleName='packages', name=self.APT, requiredConfigs=self.REQUIRED_CONFIGS)

    def prompt_missing_values(self, mgr: BaseManager, configsToPrompt: dict[str, Any], allConfigs: dict[str, Any]) -> dict[str, Any]:
        return {}

    def apply(self, mgr: BaseManager, configs: dict[str, Any]) -> OperationLogRecord:
        changed = False
        errors: list[str] = []
        try:
            pkgs = [request.text for request in parse_package_list(configs.get(self.APT, []), 'apt', 'packages.apt')]
        except ValueError as exc:
            return OperationLogRecord(self.APT, False, None, "Failed", [str(exc)])

        if not pkgs:
            return OperationLogRecord(self.APT, False, None, "No apt packages specified in config", [])

        installed_list = []
        for pkg in pkgs:
            try:
                # BaseManager.install_pkg returns True if it modified the system
                if mgr.install_pkg(str(pkg)):
                    changed = True
                    installed_list.append(str(pkg))
            except Exception as e:
                errors.append(f"Failed installing {pkg}: {e}{_package_sources(configs, [pkg])}")

        state = f"Installed {len(installed_list)} apt packages." if installed_list else "All requested apt packages already present."
        if errors:
            state = "Completed with errors."

        return OperationLogRecord(self.APT, changed, None, state, errors)


class PipPackagesOperation(OperationBase):
    """Operation class for installing pip packages from config."""

    PIP = 'pip'
    packageKind = 'pip'
    REQUIRED_CONFIGS = {}

    def __init__(self) -> None:
        super().__init__(moduleName='packages', name=self.PIP, requiredConfigs=self.REQUIRED_CONFIGS)

    def prompt_missing_values(self, mgr: BaseManager, configsToPrompt: dict[str, Any], allConfigs: dict[str, Any]) -> dict[str, Any]:
        return {}

    def apply(self, mgr: BaseManager, configs: dict[str, Any]) -> OperationLogRecord:
        changed = False
        errors: list[str] = []
        try:
            pkgs = [request.text for request in parse_package_list(configs.get(self.PIP, []), 'pip', 'packages.pip')]
        except ValueError as exc:
            return OperationLogRecord(self.PIP, False, None, "Failed", [str(exc)])

        if not pkgs:
            return OperationLogRecord(self.PIP, False, None, "No pip packages specified in config", [])

        try:
            # One resolver invocation keeps every version constraint in effect.
            # Markers are evaluated by pip on the target, never on the host.
            command = shlex.join(['pip3', 'install', '--break-system-packages', '--', *pkgs])
            with mgr.network_access():
                mgr.run_or_raise(command, sudo=True, errorPrefix='Failed to install pip requirements')
            changed = True
            state = f"Completed pip install for {len(pkgs)} requirements."
        except Exception as exc:
            errors.append(f"Error installing {', '.join(pkgs)}: {exc}{_package_sources(configs, pkgs)}")
            state = "Completed with errors."

        return OperationLogRecord(self.PIP, changed, None, state, errors)


if __name__ == '__main__':
    pipeline = OperationPipeline([AptPackagesOperation(), PipPackagesOperation()])
    pipeline.run_cli('Install generic software packages via Apt/Pip')
