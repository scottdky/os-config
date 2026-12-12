#!/usr/bin/env python3
"""Project-level orchestration CLI across operation modules."""

from __future__ import annotations

from lib.config import load_config_snapshot
from lib.managers import interactive_create_manager, get_single_selection
from lib.orchestration import (
    build_operation_registry,
    choose_custom_operations,
    parse_orchestrations_from_config,
    resolve_operations,
    run_operations_with_manager,
)


def run_install_cli() -> None:
    """Select a target, then run recipes against it until the user exits."""

    configSnapshot = load_config_snapshot()
    registry = build_operation_registry(configSnapshot)
    definedOrchestrations = parse_orchestrations_from_config(configSnapshot.as_dict())

    choices = list(definedOrchestrations.keys())
    customLabel = 'custom (manual operation selection)'
    choices.append(customLabel)

    manager = interactive_create_manager()
    if manager is None:
        print('No target selected. Exiting.')
        return

    with manager as mgr:
        while True:
            selectedIdx = get_single_selection(choices, 'Select orchestration to run:', addExit='Exit')
            if selectedIdx is None:
                print('Exiting installer.')
                return

            selectedChoice = choices[selectedIdx]

            if selectedChoice == customLabel:
                operations = choose_custom_operations(registry)
                if not operations:
                    print('No operations selected. Returning to orchestration menu.')
                    continue
                selectedName = 'custom'
            else:
                specs = definedOrchestrations.get(selectedChoice, [])
                operations = resolve_operations(specs, registry)
                if not operations:
                    print(f'Orchestration {selectedChoice} has no valid operations. Exiting.')
                    return
                selectedName = selectedChoice

            preflight_failed = False
            for op in operations:
                compatible, error_msg = op.is_manager_compatible(mgr)
                if not compatible:
                    print(f"Error: Operation '{op.name}' is incompatible with the selected manager.")
                    if error_msg:
                        print(f"  Reason: {error_msg}")
                    preflight_failed = True

            if preflight_failed:
                print("Recipe is incompatible with this target. Returning to orchestration menu.")
                continue

            report = run_operations_with_manager(mgr, operations, selectedName, configSnapshot=configSnapshot)
            if report.hasErrors or report.hasFatal:
                print('Operation errors reported. Exiting installer.')
                return


def main() -> None:
    """Report connection failures without a traceback at the command-line entry point."""
    try:
        run_install_cli()
    except ConnectionError as exc:
        print(f'Error: {exc}')
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
