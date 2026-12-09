"""Hold image deployment during preparation, then finalize by removing the marker."""

from pathlib import Path
from typing import Any

from lib.cmdline import Cmdline
from lib.managers import BaseManager
from lib.operations import OperationBase, OperationLogRecord


DEPLOYMENT_HOLD_PATH = '/etc/os-config/hold-deployment'

DEPLOYMENT_HOLD_TEXT = """\
Deployment is on hold while this image is being prepared.

While this file exists, postpone final filesystem expansion
and read-only activation. Other preparation scripts may run.

After preparation, shut down the Pi and capture the image.
Run install.py against the captured image and select
finalize_image to remove this file.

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


def install_expansion_service(mgr: BaseManager, partitionNumber: int) -> bool:
    """Stage expansion of the final partition without executing it during preparation.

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
    return changed or not wasEnabled


class DeploymentFinalizeOperation(OperationBase):
    """Allow installed deployment scripts to run on the target's next boot."""

    def __init__(self) -> None:
        super().__init__(moduleName='deployment', name='finalize', requiredConfigs={})

    def is_manager_compatible(self, mgr: BaseManager) -> tuple[bool, str]:
        """Finalize an offline image or SD card."""
        if not mgr.is_os_image():
            return False, 'Finalization requires an offline OS image or SD card.'
        return True, ''

    def prompt_missing_values(self, mgr: BaseManager, configsToPrompt: dict[str, Any],
                              allConfigs: dict[str, Any]) -> dict[str, Any]:
        """No settings are needed to remove the marker."""
        return {}

    def apply(self, mgr: BaseManager, configs: dict[str, Any]) -> OperationLogRecord:
        """Remove the marker, or report its absence without treating it as an error.

        Uses the manager's existing minimal chroot profile: removing a file
        needs no service, network, or additional runtime mounts.
        """
        markerPresent = mgr.exists(DEPLOYMENT_HOLD_PATH)
        if markerPresent:
            mgr.run_or_raise(f'rm -- {DEPLOYMENT_HOLD_PATH}', sudo=True,
                             errorPrefix='Could not remove deployment hold marker')
            print(f'Removed {DEPLOYMENT_HOLD_PATH}. Installed deployment scripts may run on the next boot.')
        else:
            print(f'No deployment hold marker at {DEPLOYMENT_HOLD_PATH}. Nothing to remove.')

        return OperationLogRecord(
            operationName=self.name,
            changed=markerPresent,
            previousState={'markerPresent': markerPresent},
            currentState={'markerPresent': False},
        )
