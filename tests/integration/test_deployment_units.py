"""Validate startup ordering with systemd-analyze; no services or devices are started."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest


pytestmark = pytest.mark.integration


def test_deployment_service_ordering(tmp_path, projectRoot):
    if not shutil.which('systemd-analyze'):
        pytest.skip('systemd-analyze is unavailable')

    # A minimal boot graph retains the dependencies relevant to these services.
    targetUnits = {
        'sysinit.target': 'Wants=local-fs.target\nAfter=local-fs.target\n',
        'basic.target': 'Requires=sysinit.target\nAfter=sysinit.target\n',
        'local-fs.target': 'DefaultDependencies=no\nBefore=sysinit.target\n',
        'network.target': '',
        'network-online.target': 'After=network.target\n',
        'multi-user.target': 'Requires=basic.target\nAfter=basic.target\n',
        'shutdown.target': 'DefaultDependencies=no\n',
    }
    for name, settings in targetUnits.items():
        (tmp_path / name).write_text(f'[Unit]\nDescription=Test {name}\n{settings}')

    wantsDir = tmp_path / 'multi-user.target.wants'
    wantsDir.mkdir()
    resourceDir = Path(projectRoot) / 'core/resources'
    taskNames = ('os-config-expand.service', 'enable-ro-fs.service', 'splashscreen_install.service')
    for serviceName in (*taskNames, 'os-config-first-boot.service', 'kiosk.service'):
        content = (resourceDir / serviceName).read_text().replace('@PARTITION_NUMBER@', '4')
        if serviceName == 'kiosk.service':
            # Verify the real dependency graph without requiring Cage on the host.
            content = content.replace('{{USER}}', 'root').replace('{{UID}}', '0')
            content = content.replace('/usr/bin/cage -d -- "{{STARTKIOSK}}"', '/bin/true')
        (tmp_path / serviceName).write_text(content)
        (wantsDir / serviceName).symlink_to(tmp_path / serviceName)

    dependencyDir = tmp_path / 'os-config-first-boot.service.d'
    dependencyDir.mkdir()
    for name in taskNames:
        (dependencyDir / f'{name}.conf').write_text(f'[Unit]\nRequires={name}\nAfter={name}\n')

    commandEnv = dict(os.environ, SYSTEMD_UNIT_PATH=f'{tmp_path}:/usr/lib/systemd/system', LC_ALL='C')
    result = subprocess.run(
        ['systemd-analyze', 'verify', '--man=no', 'multi-user.target'],
        env=commandEnv, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('persistentHold, bootHold, allowed', [
    (True, False, False),  # Setup pending or failed.
    (False, True, False),  # Setup succeeded but reboot has not happened.
    (False, False, True),  # Normal boot.
])
def test_kiosk_conditions_block_setup_boot(tmp_path, projectRoot, persistentHold, bootHold, allowed):
    if not shutil.which('systemd-analyze'):
        pytest.skip('systemd-analyze is unavailable')
    for path, present in (
        ('etc/os-config/hold-deployment', persistentHold),
        ('run/os-config-setup-boot', bootHold),
    ):
        if present:
            file = tmp_path / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
    service = (Path(projectRoot) / 'core/resources/kiosk.service').read_text()
    # The condition subcommand evaluates host paths even with --root; redirect
    # these paths to the isolated fixture without touching the host's /etc or /run.
    conditions = [line.replace('=!/', f'=!{tmp_path}/')
                  for line in service.splitlines() if line.startswith('Condition')]
    result = subprocess.run(['systemd-analyze', 'condition', *conditions],
                            capture_output=True, text=True, check=False)
    assert (result.returncode == 0) == allowed, result.stderr
