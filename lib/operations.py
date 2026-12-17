from __future__ import annotations

import sys
import argparse
import getpass
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Ensure project root is in sys.path
sys.path.append(str(Path(__file__).resolve().parents[1])) # PROJECT_ROOT

from lib.config import ConfigSnapshot, load_config_snapshot, resolve_config_values
from lib.managers import BaseManager, get_single_selection, interactive_create_manager
from lib.package_config import PackageKind, PackagePlan, resolve_package_plan

class OperationAbortedError(Exception):
    """Raised when an operation is intentionally aborted by the user."""
    pass


@dataclass
class OperationLogRecord:
    """Structured result for one operation execution.

    Additional info (multi-line): this is the operation-level payload used by
    the current pipeline and future orchestration/reporting layers.

    Args:
        operationName (str): Name of the operation that produced this record.
        changed (bool): Whether the operation changed target state.
        previousState (Any | None): Value/state before the operation.
        currentState (Any | None): Value/state after the operation.
        errors (list[str]): Non-fatal errors captured by the operation.
        fatal (bool): Whether this record reflects a fatal uncaught exception.
    """
    operationName: str
    changed: bool
    previousState: Any | None = None
    currentState: Any | None = None
    errors: list[str] = field(default_factory=list)
    fatal: bool = False

    def summary(self) -> str:
        """Generate a concise summary of this operation record."""
        if self.fatal:
            return f"Failed with error: {self.errors[0] if self.errors else 'Unknown error'}"
        if self.changed:
            return f"Changed from '{self.previousState}' to '{self.currentState}'"
        return "No change"


@dataclass
class OperationRunReport:
    """Aggregate report for one pipeline run.

    Args:
        records (list[OperationLogRecord]): Operation records in execution order.
        selectedOperation (str): Operation selected by user or 'all'.
    """
    records: list[OperationLogRecord] = field(default_factory=list)
    selectedOperation: str = ''

    @property
    def changed(self) -> bool:
        """Return True when any operation changed target state."""
        return any(record.changed for record in self.records)

    @property
    def hasErrors(self) -> bool:
        """Return True when any operation recorded one or more errors."""
        return any(record.errors for record in self.records)

    @property
    def hasFatal(self) -> bool:
        """Return True when any operation record is marked fatal."""
        return any(record.fatal for record in self.records)

class OperationBase(ABC):
    """Base class for one concrete operation.

    Additional info (multi-line): each operation owns one config schema (in the
    same dict shape expected by `lib.config`) and one execution path. Use
    `OperationPipeline` to compose multiple operations.

    Args:
        moduleName (str): Top-level config section to read.
        name (str): Operation name used in CLI selection.
        requiredConfigs (dict[str, dict[str, object]]): Config schema used by
            `resolve_config_values` and operation-level prompting.
    """

    # Generic package operations receive the run's resolved package plan.
    packageKind: PackageKind | None = None
    # Account-aware operations inherit target.user but resolve IDs only in apply().
    usesTargetUser: bool = False

    def __init__(self, moduleName: str, name: str, requiredConfigs: dict[str, dict[str, object]]) -> None:
        self.moduleName = moduleName
        self.name = name
        self.requiredConfigs = requiredConfigs
        modulePath = type(self).__module__
        # Configured file operations override this with their YAML bundle's owner.
        self.pluginName: str | None = modulePath.split('.')[1] if modulePath.startswith('plugins.') else None

    def is_manager_compatible(self, mgr: BaseManager) -> tuple[bool, str]:
        """Check if this operation can be executed by the given manager.

        Args:
            mgr (BaseManager): Target manager instance.

        Returns:
            tuple[bool, str]: True and empty string if compatible, or False and an error message if incompatible.
        """
        return True, ""

    def gather_config(self, mgr: BaseManager, *, configSnapshot: ConfigSnapshot | None = None,
                      packagePlan: PackagePlan | None = None) -> dict[str, Any]:
        """Resolve and prompt config for this operation.

        Args:
            mgr (BaseManager): Active manager instance.
            configSnapshot: Shared configuration for this run. Direct calls
                without a snapshot read fresh YAML.
            packagePlan: Package requirements already resolved by the runner.
                Direct package calls resolve core and root contributions only.

        Returns:
            dict[str, Any]: Resolved config values for this operation.
        """
        if self.usesTargetUser and configSnapshot is None:
            configSnapshot = load_config_snapshot()
        if self.packageKind is not None:
            if packagePlan is None:
                if configSnapshot is None:
                    configSnapshot = load_config_snapshot()
                packagePlan = resolve_package_plan(configSnapshot, kinds=[self.packageKind])
            allConfigsRaw = packagePlan.operation_config(self.packageKind)
            missingKeysRaw = []
        else:
            allConfigsRaw, missingKeysRaw = resolve_config_values(
                self.moduleName, self.requiredConfigs, configSnapshot=configSnapshot,
            )
        allConfigs: dict[str, Any] = dict(allConfigsRaw)
        if self.usesTargetUser and configSnapshot is not None:
            allConfigs.setdefault('user', configSnapshot.get_section('target').get('user'))
        missingKeys = list(missingKeysRaw)

        if missingKeys:
            configsToPrompt = {key: allConfigs.get(key) for key in missingKeys}
            promptedValues = self.prompt_missing_values(mgr, configsToPrompt, allConfigs)
            if not isinstance(promptedValues, dict):
                raise ValueError('prompt_missing_values must return a dict[str, Any] of prompted values')
            allConfigs.update(promptedValues)

        self.validate_config_values(allConfigs)
        return allConfigs

    @abstractmethod
    def prompt_missing_values(self, mgr: BaseManager, configsToPrompt: dict[str, Any], allConfigs: dict[str, Any]) -> dict[str, Any]:
        """Prompt and collect missing values.

        Additional info (multi-line): subclasses own prompting behavior
        (text/menu/secure) for unresolved keys and must return key-value pairs
        to merge into resolved config.

        Args:
            mgr (BaseManager): Active manager instance.
            configsToPrompt (dict[str, Any]): Unresolved keys that need prompts.
            allConfigs (dict[str, Any]): Currently resolved configuration.

        Returns:
            dict[str, Any]: Prompted key-value pairs.
        """
        raise NotImplementedError

    def validate_config_values(self, allConfigs: dict[str, Any]) -> None:
        """Validate final prompted values.

        Args:
            allConfigs (dict[str, Any]): Config values to validate.

        Raises:
            ValueError: If required values remain unresolved.
        """
        missingRequired = []
        for key in self.requiredConfigs:
            if key not in allConfigs:
                missingRequired.append(key)
                continue
            value = allConfigs.get(key)
            if value is None:
                missingRequired.append(key)
            elif isinstance(value, str) and value == '':
                missingRequired.append(key)

        if missingRequired:
            joined = ', '.join(missingRequired)
            raise ValueError(f'Missing required config values: {joined}')

    def execute(self, mgr: BaseManager, *, configSnapshot: ConfigSnapshot | None = None) -> OperationLogRecord:
        """Resolve config then apply this operation.

        Args:
            mgr (BaseManager): Active manager instance.
            configSnapshot: Optional shared configuration for a direct call.

        Returns:
            OperationLogRecord: Structured operation execution record.
        """
        allConfigs = self.gather_config(mgr, configSnapshot=configSnapshot)
        return self.execute_with_config(mgr, allConfigs)

    def execute_with_config(self, mgr: BaseManager, allConfigs: dict[str, Any]) -> OperationLogRecord:
        """Apply this operation using pre-resolved config.

        Args:
            mgr (BaseManager): Active manager instance.
            allConfigs (dict[str, Any]): Pre-resolved config values.

        Returns:
            OperationLogRecord: Structured operation execution record.
        """
        rawResult = self.apply(mgr, allConfigs)
        if isinstance(rawResult, OperationLogRecord):
            result = rawResult
            if result.operationName == '':
                result.operationName = self.name
        else:
            result = OperationLogRecord(operationName=self.name, changed=bool(rawResult))

        mgr.log_operation(result)
        return result

    @abstractmethod
    def apply(self, mgr: BaseManager, configs: dict[str, Any]) -> OperationLogRecord | bool:
        """Apply this operation using resolved config.

        Args:
            mgr (BaseManager): Active manager instance.
            configs (dict[str, Any]): Final resolved config values.

        Returns:
            OperationLogRecord | bool: Structured execution record.

            Additional info (multi-line): bool is temporarily allowed for
            backward compatibility with operations not yet migrated to
            `OperationLogRecord`.
        """
        raise NotImplementedError

    @staticmethod
    def _get_prompt_text(prompt: str, defaultValue: str = '') -> str:
        """Construct prompt text where a default value is specified."""
        if '{default}' in prompt:
            prompt = prompt.format(default=defaultValue)
        if not prompt.endswith(': '):
            prompt += ': '
        return prompt

    @staticmethod
    def _prompt_text_value(prompt: str, defaultValue: str = '') -> str:
        """Prompt for a non-secure value and cast to schema type."""
        return input(OperationBase._get_prompt_text(prompt, defaultValue))

    @staticmethod
    def _prompt_secure_value(prompt: str, allowEmpty: bool = False) -> str:
        """Prompt for a secret, confirming new values and optionally accepting Enter."""
        prompt = OperationBase._get_prompt_text(prompt, '')

        while True:
            value = getpass.getpass(prompt)
            if value == '':
                if allowEmpty:
                    return ''
                print('Error: a string value is required.')
                continue
            if value == getpass.getpass('Confirm value: '):
                return value
            print('Error: Values do not match. Please try again.')

    @staticmethod
    def prompt_menu_value(prompt: str, choices: list[str], defaultValue: str = '') -> int:
        """Prompt for a value using menu selection."""
        prompt = OperationBase._get_prompt_text(prompt, defaultValue)
        sel = get_single_selection(choices, prompt, False)
        return sel if sel is not None else -1


class OperationPipeline:
    """Compose one or more operations behind a shared CLI entrypoint."""

    def __init__(self, operations: list[OperationBase], managerFactory: Callable[[], BaseManager | None] = interactive_create_manager) -> None:
        if not operations:
            raise ValueError('OperationPipeline requires at least one operation')
        self.operations = operations
        self.managerFactory = managerFactory

    def run_cli(self, parserDescription: str) -> OperationRunReport:
        """Run operation selection and execute one or all operations.

        Args:
            parserDescription (str): Description shown by argparse help.

        Returns:
            OperationRunReport: Aggregate report for selected operation(s).
        """
        operationNames = [operation.name for operation in self.operations]
        choices = operationNames if len(operationNames) == 1 else [*operationNames, 'all']

        parser = argparse.ArgumentParser(description=parserDescription)
        parser.add_argument(
            'operation',
            nargs='?',
            choices=choices,
            help='Operation to perform (if omitted, interactive menu is shown)',
        )
        args = parser.parse_args()

        selectedOperation = args.operation
        if selectedOperation is None:
            selectedIdx = get_single_selection(choices, 'Select operation to perform:')
            if selectedIdx is None:
                print('No operation selected. Exiting.')
                return OperationRunReport(records=[], selectedOperation='')
            selectedOperation = choices[selectedIdx]

        manager = self.managerFactory()
        if manager is None:
            print('No manager selected. Exiting.')
            return OperationRunReport(records=[], selectedOperation=selectedOperation)

        with manager as mgr:
            if selectedOperation == 'all':
                selectedOperations = list(self.operations)
            else:
                selectedOperations = [op for op in self.operations if op.name == selectedOperation]
                if not selectedOperations:
                    print(f'Unknown operation: {selectedOperation}')
                    return OperationRunReport(records=[], selectedOperation=selectedOperation)
                selectedOperations = selectedOperations[:1]

            try:
                return run_operations_with_manager(mgr, selectedOperations, selectedOperation)
            except ValueError as exc:
                # Keep the standalone CLI's existing configuration-error exit code.
                print(f"\nConfiguration Error: {exc}")
                sys.exit(1)


def run_operations_with_manager(mgr: BaseManager, operations: list[OperationBase], selectedName: str, *,
                                configSnapshot: ConfigSnapshot | None = None) -> OperationRunReport:
    """Prepare every operation from one snapshot, then execute in order.

    Both CLI entrypoints use this runner. A caller can reuse a snapshot across
    recipes; otherwise this run loads one before gathering any operation.
    Cancellation skips only the cancelled operation. Other preparation errors
    prevent all execution, and fatal errors are logged before being re-raised.
    Package contributions are resolved once after other operations prepare, so
    cancelled plugins do not contribute. Execution retains recipe order; a
    package installation failure stops the remaining operations.

    Args:
        mgr (BaseManager): Active manager context.
        operations (list[OperationBase]): Operations to execute in order.
        selectedName (str): Recipe or standalone selection used in the report.
        configSnapshot: Loaded configuration to reuse, or None to load once.

    Returns:
        OperationRunReport: Aggregate operation report.

    Raises:
        Exception: Re-raises uncaught operation exceptions after fatal log.
    """

    mgr.clear_operation_logs()
    currentOperationName = selectedName

    try:
        if configSnapshot is None:
            configSnapshot = load_config_snapshot()
        preparedOperations: list[tuple[int, OperationBase, dict[str, Any]]] = []
        packageOperations: list[tuple[int, OperationBase]] = []
        for index, operation in enumerate(operations):
            if operation.packageKind is not None:
                packageOperations.append((index, operation))
                continue
            currentOperationName = operation.name
            try:
                preparedConfigs = operation.gather_config(mgr, configSnapshot=configSnapshot)
                preparedOperations.append((index, operation, preparedConfigs))
            except OperationAbortedError as abortEx:
                mgr.log_operation(OperationLogRecord(currentOperationName, False, None, f"Skipped: {abortEx}", [], False))
                continue

        if packageOperations:
            currentOperationName = 'packages'
            # Cancelled plugin operations do not contribute requirements.
            activeOperations = [op for _, op, _ in preparedOperations] + [op for _, op in packageOperations]
            selectedPlugins = {
                operation.pluginName
                for operation in activeOperations
                if operation.pluginName is not None
            }
            packageKinds = [op.packageKind for _, op in packageOperations if op.packageKind is not None]
            packagePlan = resolve_package_plan(configSnapshot, selectedPlugins, packageKinds)
            for index, operation in packageOperations:
                currentOperationName = operation.name
                preparedConfigs = operation.gather_config(mgr, configSnapshot=configSnapshot, packagePlan=packagePlan)
                preparedOperations.append((index, operation, preparedConfigs))

        for _, operation, preparedConfigs in sorted(preparedOperations, key=lambda item: item[0]):
            currentOperationName = operation.name
            record = operation.execute_with_config(mgr, preparedConfigs)
            if operation.packageKind is not None and record.errors:
                break
    except (Exception, KeyboardInterrupt) as exc:
        fatalRecord = OperationLogRecord(currentOperationName, False, None, None, [str(exc)], True)
        mgr.log_operation(fatalRecord)
        report = OperationRunReport(records=_collect_log_records(mgr.get_operation_logs()), selectedOperation=selectedName)
        _print_report(report)
        raise

    report = OperationRunReport(records=_collect_log_records(mgr.get_operation_logs()), selectedOperation=selectedName)
    _print_report(report)
    return report


def _collect_log_records(rawLogs: list[Any]) -> list[OperationLogRecord]:
    """Filter manager logs to operation log records."""

    return [entry for entry in rawLogs if isinstance(entry, OperationLogRecord)]


def _print_report(report: OperationRunReport) -> None:
    """Print a shared summary for recipe and standalone execution."""

    if not report.records:
        print('No operations executed.')
        return

    records = report.records
    changed = sum(1 for record in records if record.changed)
    errors = [err for record in records for err in record.errors]

    print('\nOperation summary:')
    print(f'{changed} changes of {len(report.records)} operations.')
    if changed:
        print("The following changes were made:")
        for record in records:
            if record.changed:
                print(f"- {record.operationName}: {record.summary()}")
    if any(not record.changed for record in records):
        print("These operations did not result in any changes:")
        for record in records:
            if not record.changed:
                print(f"- {record.operationName}: {record.summary()}")
    if errors:
        print('Encountered errors during operation setup:')
        for record in records:
            if record.errors:
                for error in record.errors:
                    print(f'- {record.operationName}: {error}')

__all__ = ['OperationLogRecord', 'OperationRunReport', 'OperationBase', 'OperationPipeline',
           'OperationAbortedError', 'run_operations_with_manager']
