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
    for serviceName in ('os-config-expand.service', 'enable-ro-fs.service', 'splashscreen_install.service'):
        content = (resourceDir / serviceName).read_text().replace('@PARTITION_NUMBER@', '4')
        (tmp_path / serviceName).write_text(content)
        (wantsDir / serviceName).symlink_to(tmp_path / serviceName)

    commandEnv = dict(os.environ, SYSTEMD_UNIT_PATH=f'{tmp_path}:/usr/lib/systemd/system', LC_ALL='C')
    result = subprocess.run(
        ['systemd-analyze', 'verify', '--man=no', 'multi-user.target'],
        env=commandEnv, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
