"""Stage automatic first-boot setup and hold applications until the next boot."""

from pathlib import Path

from lib.cmdline import Cmdline
from lib.managers import BaseManager


DEPLOYMENT_HOLD_PATH = '/etc/os-config/hold-deployment'

DEPLOYMENT_HOLD_TEXT = """\
First-boot setup is pending.

Scale and the kiosk stay stopped while this file exists.
The first boot completes the installed setup tasks, saves any requested
read-only settings, removes this file, and automatically reboots.
If setup fails, this file remains so the next boot can retry.

Only the file's presence matters; its contents are explanatory.
"""


def create_deployment_hold(mgr: BaseManager) -> bool:
    """Create the preparation marker, leaving an existing marker unchanged."""
    if mgr.exists(DEPLOYMENT_HOLD_PATH):
        return False

    mgr.write_file(DEPLOYMENT_HOLD_PATH, DEPLOYMENT_HOLD_TEXT, sudo=True)
    if not mgr.exists(DEPLOYMENT_HOLD_PATH):
        raise RuntimeError('Could not create the deployment hold marker.')
    return True


def prepare_deployment(mgr: BaseManager) -> bool:
    """Disable PiOS automatic partition expansion and create the hold marker.

    Trixie's initramfs expands the root partition when cmdline.txt contains
    the standalone 'resize' token. Editing that file needs no initramfs rebuild
    or additional chroot runtime mounts.
    """
    cmdlinePath = mgr.get_boot_file_path('cmdline.txt')
    originalText = mgr.read_file(cmdlinePath, sudo=True)
    if not originalText.strip():
        raise RuntimeError(f'Could not read boot arguments from {cmdlinePath}.')

    cmdline = Cmdline(originalText)
    changed = cmdline.remove('resize')
    if changed:
        mgr.backup_file(cmdlinePath, backupExt='.bck', sudo=True)
        newText = cmdline.contents() + '\n'
        mgr.write_file(cmdlinePath, newText, sudo=True)
        if mgr.read_file(cmdlinePath, sudo=True) != newText:
            raise RuntimeError(f'Could not disable automatic expansion in {cmdlinePath}.')

    changed |= create_deployment_hold(mgr)
    return changed


def install_first_boot_task(mgr: BaseManager, serviceName: str) -> bool:
    """Require an installed setup task before completing first boot and rebooting."""
    changed = create_deployment_hold(mgr)
    resourceDir = Path(__file__).resolve().parent / 'resources'
    for name, target in (
        ('complete_first_boot.py', '/usr/local/bin/complete_first_boot.py'),
        ('os-config-first-boot.service', '/etc/systemd/system/os-config-first-boot.service'),
    ):
        changed |= mgr.write_managed_file(target, (resourceDir / name).read_text(), owner='root', mode='0644')

    # Each selected operation registers itself; unselected tasks are not required.
    dependency = f'[Unit]\nRequires={serviceName}\nAfter={serviceName}\n'
    changed |= mgr.write_managed_file(
        f'/etc/systemd/system/os-config-first-boot.service.d/{serviceName}.conf',
        dependency, owner='root', mode='0644')
    if not mgr.systemd_is_enabled('os-config-first-boot.service', sudo=True):
        if not mgr.systemd_enable('os-config-first-boot.service',
                                  servicePath='/etc/systemd/system/os-config-first-boot.service',
                                  targetName='multi-user.target', sudo=True):
            raise RuntimeError('Could not enable automatic first-boot completion.')
        changed = True
    return changed


def install_expansion_service(mgr: BaseManager, partitionNumber: int) -> bool:
    """Stage expansion of the final partition on the first boot.

    Installs growpart and resize2fs through the existing package manager using
    the current minimal chroot profile. Actual disk expansion runs on the Pi.
    """
    changed = False
    for packageName in ('cloud-guest-utils', 'e2fsprogs'):
        changed |= mgr.install_pkg(packageName)

    resourceDir = Path(__file__).resolve().parent / 'resources'
    scriptContent = (resourceDir / 'expand_filesystem.py').read_text(encoding='utf-8')
    serviceContent = (resourceDir / 'os-config-expand.service').read_text(encoding='utf-8')
    serviceContent = serviceContent.replace('@PARTITION_NUMBER@', str(partitionNumber))
    servicePath = '/etc/systemd/system/os-config-expand.service'
    for targetPath, content in (
        ('/usr/local/bin/expand_filesystem.py', scriptContent),
        (servicePath, serviceContent),
    ):
        if mgr.read_file(targetPath, sudo=True) != content:
            mgr.write_file(targetPath, content, sudo=True)
            if mgr.read_file(targetPath, sudo=True) != content:
                raise RuntimeError(f'Could not install {targetPath}.')
            changed = True

    enabledPath = '/etc/systemd/system/multi-user.target.wants/os-config-expand.service'
    wasEnabled = mgr.run(f'test -L {enabledPath}', sudo=True).returnCode == 0
    if not mgr.systemd_enable('os-config-expand.service', servicePath=servicePath,
                              targetName='multi-user.target', sudo=True):
        raise RuntimeError('Could not enable the deployment expansion service.')
    changed |= install_first_boot_task(mgr, 'os-config-expand.service')
    return changed or not wasEnabled
