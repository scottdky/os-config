"""Exercise the shell cleanup flow with fake mount, sudo, and device commands."""

import os
from pathlib import Path
import subprocess

import pytest


pytestmark = pytest.mark.mock


@pytest.mark.parametrize('failUnmount', [False, True])
def test_unmounts_all_partitions_before_detaching_loop(tmp_path, projectRoot, failUnmount):
    fakeCommands = r'''
sudo() { "$@"; }
lsof() { return 1; }
rmdir() { :; }
findmnt() {
    case "$*" in
        *SOURCE*) printf '%s\n' /dev/loop7p2 /dev/loop7p3 /dev/loop7p4 ;;
        *TARGET*) printf '%s\n' "$PARTITION_TEST_MOUNT" "$PARTITION_TEST_MOUNT/home" "$PARTITION_TEST_MOUNT/data" ;;
    esac
}
umount() {
    printf 'unmount %s\n' "$1"
    [[ "$1" != "$PARTITION_TEST_FAILURE" ]]
}
losetup() { printf 'detach %s\n' "$2"; }
source "$1" "$PARTITION_TEST_MOUNT" force
'''
    environment = dict(os.environ, PARTITION_TEST_MOUNT=str(tmp_path),
                       PARTITION_TEST_FAILURE=f'{tmp_path}/home' if failUnmount else '')
    result = subprocess.run(['bash', '-c', fakeCommands, 'test-unmount', f'{projectRoot}/os/unmnt_image.sh'],
                            env=environment, text=True, capture_output=True, check=False)
    events = [line for line in result.stdout.splitlines() if line.startswith(('unmount ', 'detach '))]
    if failUnmount:
        assert result.returncode != 0
        assert events == [f'unmount {tmp_path}/home']
    else:
        assert result.returncode == 0, result.stderr
        assert events == [f'unmount {tmp_path}/home', f'unmount {tmp_path}/data',
                          f'unmount {tmp_path}', 'detach /dev/loop7']


@pytest.mark.parametrize('script', ['lib_mount_common.sh', 'unmnt_image.sh'])
def test_mount_script_syntax(projectRoot, script):
    result = subprocess.run(['bash', '-n', str(Path(projectRoot) / 'os' / script)],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
