#!/usr/bin/env python3
"""Expand the prepared image's final ext4 partition on deployment boot."""

import os
import subprocess
import sys


SERVICE_NAME = 'os-config-expand.service'


def expand_filesystem(partitionNumber: int) -> None:
    """Grow the selected partition on the running Pi's root disk, then its filesystem."""
    rootDevice = os.path.realpath(subprocess.check_output(
        ['findmnt', '-n', '-o', 'SOURCE', '/'], text=True,
    ).strip())
    diskName = subprocess.check_output(['lsblk', '-n', '-o', 'PKNAME', rootDevice], text=True).strip()
    if not diskName:
        raise RuntimeError(f'Could not determine the root disk from {rootDevice}.')

    diskPath = f'/dev/{diskName}'
    separator = 'p' if diskName[-1].isdigit() else ''
    partitionPath = f'{diskPath}{separator}{partitionNumber}'
    filesystemType = subprocess.check_output(
        ['blkid', '-s', 'TYPE', '-o', 'value', partitionPath], text=True,
    ).strip()
    if filesystemType != 'ext4':
        raise RuntimeError(f'Deployment expansion requires ext4; {partitionPath} is {filesystemType}.')

    print(f'Expanding partition {partitionNumber} on {diskPath}...')
    growResult = subprocess.run(
        ['growpart', '--update=on', '--fudge', '0', diskPath, str(partitionNumber)], check=False,
    )
    # growpart returns 1 when the partition already occupies the available space.
    if growResult.returncode not in (0, 1):
        growResult.check_returncode()

    print(f'Expanding the filesystem on {partitionPath}...')
    subprocess.run(['resize2fs', partitionPath], check=True)
    subprocess.run(['systemctl', 'disable', SERVICE_NAME], check=True)
    print('Deployment filesystem expansion complete.')


if __name__ == '__main__':
    expand_filesystem(int(sys.argv[1]))
