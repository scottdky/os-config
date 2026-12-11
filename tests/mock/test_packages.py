import pytest
import shlex
from contextlib import contextmanager
from core.packages import AptPackagesOperation, PipPackagesOperation
from lib.managers.base import CommandResult

def test_apt_packages_operation(mock_manager):
    installed_pkgs = set()
    original_run = mock_manager.run
    def mock_run(command, sudo=False):
        if command.startswith("dpkg-query -W -f='${Status}'"):
            pkg = command.split()[-2].strip("'")
            if pkg in installed_pkgs:
                return CommandResult("install ok installed", "", 0)
            return CommandResult("", "", 0)
        if "apt-get install" in command:
            pkg = command.split()[-1]
            installed_pkgs.add(pkg)
            return CommandResult("", "", 0)
        return original_run(command, sudo)
    mock_manager.run = mock_run

    op = AptPackagesOperation()

    # First install
    record = op.apply(mock_manager, {"apt": ["vim", "curl"]})
    assert record.changed is True
    assert "vim" in installed_pkgs
    assert "curl" in installed_pkgs

    # Second should be idempotency
    record2 = op.apply(mock_manager, {"apt": ["vim", "curl"]})
    assert record2.changed is False

def test_pip_packages_operation(mock_manager):
    # Pip is strictly blind right now
    op = PipPackagesOperation()
    record = op.apply(mock_manager, {"pip": ["pytest", "requests"]})
    assert record.changed is True

    # No true idempotency in current code if the pip command runs every time
    # Check that the PIP commands ran
    commands = [(shlex.split(cmd), sudo) for cmd, sudo in mock_manager.run_history if cmd.startswith('pip3 install')]
    assert commands == [(['pip3', 'install', '--break-system-packages', '--', 'pytest', 'requests'], True)]


def test_pip_quotes_requirements_and_uses_one_network_context(mock_manager, monkeypatch):
    events = []

    @contextmanager
    def network_access():
        events.append('enter')
        yield
        events.append('exit')

    monkeypatch.setattr(mock_manager, 'network_access', network_access)
    requirements = ['requests[security]>=2,<3; python_version < "3.12"',
                    'example @ https://example.org/a.whl?one=1&two=2']
    record = PipPackagesOperation().apply(mock_manager, {'pip': requirements})
    assert not record.errors
    assert events == ['enter', 'exit']
    command, sudo = mock_manager.run_history[0]
    assert shlex.split(command)[4:] == [
        'requests[security]<3,>=2; python_version < "3.12"', requirements[1],
    ]
    assert sudo


@pytest.mark.parametrize('operation, config', [
    (AptPackagesOperation, {'apt': [None]}),
    (AptPackagesOperation, {'apt': ['--allow-unauthenticated']}),
    (PipPackagesOperation, {'pip': ['--upgrade']}),
    (PipPackagesOperation, {'pip': None}),
])
def test_invalid_explicit_package_settings_never_run_commands(mock_manager, operation, config):
    record = operation().apply(mock_manager, config)
    assert record.errors
    assert not record.changed
    assert mock_manager.run_history == []


@pytest.mark.parametrize('operation, config, commandStart', [
    (AptPackagesOperation, {'apt': ['missing-package']}, 'DEBIAN_FRONTEND='),
    (PipPackagesOperation, {'pip': ['missing-package']}, 'pip3 install'),
])
@pytest.mark.parametrize('stdout, stderr', [('', 'package not found'), ('repository unavailable', ''), ('', '')])
def test_package_failure_includes_package_exit_status_and_available_output(mock_manager, monkeypatch,
                                                                        operation, config, commandStart, stdout, stderr):
    def run(command, sudo=False):
        if command.startswith(commandStart):
            return CommandResult(stdout, stderr, 100)
        return CommandResult('', '', 1)

    monkeypatch.setattr(mock_manager, 'run', run)
    record = operation().apply(mock_manager, config)

    assert not record.changed
    assert record.currentState == 'Completed with errors.'
    assert len(record.errors) == 1
    assert 'missing-package' in record.errors[0]
    assert 'code=100' in record.errors[0]
    assert (stderr or stdout or 'No output was produced.') in record.errors[0]
