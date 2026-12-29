#!/usr/bin/env python3
"""Finish successful setup and reboot before allowing applications to start."""

from pathlib import Path
import os
import subprocess


HOLD_PATH = Path('/etc/os-config/hold-deployment')
BOOT_HOLD_PATH = Path('/run/os-config-setup-boot')


def complete_first_boot() -> None:
    # /run is cleared by reboot. Keep applications blocked during this boot,
    # even after removing the persistent hold file.
    BOOT_HOLD_PATH.touch()
    holdText = HOLD_PATH.read_text()
    HOLD_PATH.unlink()
    os.sync()

    try:
        subprocess.run(['systemctl', 'disable', 'os-config-first-boot.service'], check=True)
        print('OS setup complete. Rebooting before starting applications...', flush=True)
        subprocess.run(['systemctl', 'reboot', '--no-block'], check=True)
    except subprocess.CalledProcessError:
        # Preserve the hold if systemd rejects the completion/reboot request.
        HOLD_PATH.write_text(holdText)
        subprocess.run(['systemctl', 'enable', 'os-config-first-boot.service'], check=True)
        raise


if __name__ == '__main__':
    complete_first_boot()
