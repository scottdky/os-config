#!/usr/bin/env python3
"""Make OS Root Filesystem Readonly.

Configures Raspberry Pi OS to mount as Readonly at boot. Leaves
an initialization script that applies the RO flags on the next boot
on first boot, before automatic completion removes the hold marker and reboots.
"""
import sys
import os
import shlex
from pathlib import Path
from typing import Any

sys.path.append(str(Path(__file__).resolve().parents[1])) # PROJECT_ROOT
from lib.managers import BaseManager, TargetUser
from lib.operations import OperationBase, OperationLogRecord, OperationPipeline
from lib.fstab import Fstab
from core.deployment import prepare_deployment, install_first_boot_task


class ReadonlyOperation(OperationBase):
    """Operation class for setting up a read-only filesystem."""

    READONLY = 'readonly'
    usesTargetUser = True
    REQUIRED_CONFIGS = {}

    def __init__(self) -> None:
        super().__init__(moduleName='readonly', name=self.READONLY, requiredConfigs=self.REQUIRED_CONFIGS)

    def is_manager_compatible(self, mgr: BaseManager) -> tuple[bool, str]:
        # Only Raspberry Pi OS creates the conditions necessary for these exact changes
        if not mgr.is_raspi_os():
            return False, "Target OS is not Raspberry Pi OS."
        # This setup must be run as an offline image or chroot, doing this mid-air on a running Pi is dicey.
        # But we could optionally relax this later if needed.
        if not mgr.is_os_image():
            return False, "Target must be a mounted OS image."

        return super().is_manager_compatible(mgr)

    def prompt_missing_values(self, mgr: BaseManager, configsToPrompt: dict[str, Any], allConfigs: dict[str, Any]) -> dict[str, Any]:
        """Prompt user for missing configuration values."""
        return {}

    def _setup_swap(self, mgr: BaseManager) -> bool:
        """Disable Trixie's rpi-swap before the prepared image boots."""
        configPath = '/etc/rpi/swap.conf.d/99-os-config-readonly.conf'
        content = '# Disable swap for the read-only OS.\n[Main]\nMechanism=none\n'
        if mgr.read_file(configPath, sudo=True) == content:
            return False

        mgr.run_or_raise('install -d -m 755 /etc/rpi/swap.conf.d', sudo=True)
        mgr.write_file(configPath, content, sudo=True)
        mgr.run_or_raise(f'chmod 644 {configPath}', sudo=True)
        if mgr.read_file(configPath, sudo=True) != content:
            raise RuntimeError('Could not save the rpi-swap disable configuration.')
        return True

    def _setup_packages(self, mgr: BaseManager) -> bool:
        changed = False

        # Turn swap off before removal if present
        if mgr.is_pkg_installed('dphys-swapfile'):
            mgr.run('dphys-swapfile swapoff', sudo=True)

        for pkg in ['triggerhappy', 'logrotate', 'dphys-swapfile', 'rsyslog']:
            changed |= mgr.remove_pkg(pkg, purge=True)

        for pkg in ['busybox-syslogd', 'chrony']:
            changed |= mgr.install_pkg(pkg)

        return changed

    def _move_and_link(self, mgr: BaseManager, target: str, link_dest: str) -> bool:
        """Helper to move a target to a backup cleanly and symlink to a volatile destination.
        Example target: /var/lib/dhcp
        Example link_dest: /tmp/dhcp
        """
        changed = False
        link_parent = os.path.dirname(link_dest) # To check /tmp exists or other mounts

        # If it is already a symlink, assume we're good
        chk_link = mgr.run(f"test -L {shlex.quote(target)}", sudo=True)
        if chk_link.returnCode == 0:
            return False

        chk_exists = mgr.file_metadata(target) is not None
        if chk_exists:
            target_bck = f"{target}.bck"
            mgr.run_or_raise(f"mv {shlex.quote(target)} {shlex.quote(target_bck)}", sudo=True)

            # Since some systemd setups might fail to start if the symlinked location
            # doesn't exist *before* they start, making the symlink just point to /tmp
            # is best, since /tmp is reliably built before networking starts
            mgr.run_or_raise(f"ln -s {shlex.quote(link_dest)} {shlex.quote(target)}", sudo=True)
            changed = True
        else:
            # Maybe the dir does not exist, just create the symlink directly
            mgr.run_or_raise(f"ln -s {shlex.quote(link_dest)} {shlex.quote(target)}", sudo=True)
            changed = True

        return changed

    def _setup_symlinks(self, mgr: BaseManager, targetUser: TargetUser) -> bool:
        changed = False

        changed |= self._move_and_link(mgr, '/var/lib/dhcp', '/tmp')
        changed |= self._move_and_link(mgr, '/var/lib/dhcpcd5', '/tmp')

        # Handle spool and cron together before /var/spool is replaced
        if not (mgr.run('test -L /var/spool', sudo=True).returnCode == 0):
            if mgr.exists('/var/spool/cron'):
                mgr.run('mkdir -p /etc/crontab_spool', sudo=True)
                mgr.run('cp -R /var/spool/cron/* /etc/crontab_spool/ 2>/dev/null || true', sudo=True)
            changed |= self._move_and_link(mgr, '/var/spool', '/tmp')
            mgr.run('ln -s /etc/crontab_spool /var/spool/cron', sudo=True)

        changed |= self._setup_resolver(mgr)

        # specific chrony temp fix
        chrony_dest = '/etc/systemd/system/chronyd.service'
        if mgr.exists(chrony_dest):
            if 'PrivateTmp=yes' in mgr.read_file(chrony_dest, sudo=True):
                mgr.sed(chrony_dest, 'PrivateTmp=yes', 'PrivateTmp=no', sudo=True)
                changed = True

        # Fix systemd timesyncd conflict configuration
        timesyncd_conf = '/lib/systemd/system/systemd-timesyncd.service.d/disable-with-time-daemon.conf'
        if mgr.exists(timesyncd_conf):
            if mgr.set_config_line(timesyncd_conf, 'ConditionFileIsExecutable=!/usr/sbin/chronyd', enable=False, sudo=True):
                changed = True

        # Manage chromium
        chromium_cfg = str(targetUser.home / '.config' / 'chromium')
        if mgr.run(f'test -d {shlex.quote(chromium_cfg)}', sudo=True).returnCode == 0:
            changed |= self._move_and_link(mgr, chromium_cfg, '/tmp')

        return changed

    def _setup_resolver(self, mgr: BaseManager) -> bool:
        """Keep DNS writable using the file generated by the target's network manager."""
        target = ('/run/NetworkManager/resolv.conf' if mgr.exists('/usr/sbin/NetworkManager')
                  else '/tmp/dhcpcd.resolv.conf')
        current = mgr.run('readlink /etc/resolv.conf', sudo=True)
        if current.returnCode == 0 and current.stdout.strip() == target:
            return False
        # Preserve an original regular file; replace old dhcpcd links on Trixie.
        if current.returnCode != 0 and mgr.exists('/etc/resolv.conf') and not mgr.exists('/etc/resolv.conf.bck'):
            mgr.run_or_raise('mv /etc/resolv.conf /etc/resolv.conf.bck', sudo=True)
        mgr.run_or_raise(f'ln -sfn {target} /etc/resolv.conf', sudo=True,
                         errorPrefix='Failed to configure read-only DNS')
        return True

    def _setup_fstab(self, mgr: BaseManager) -> bool:
        """ Setup tmpfs mounts in fstab for directories we want to be volatile.

        These mounts keep the directories writable after the deployment
        service configures read-only boot and reboots."""
        changed = False

        # setup the tmpfs directories.
        # Also, contrary to the various articles on read-only system, we don't need a tmpfs mount for
        # /run or /var/run. /run is already a tmpfs mount in debian-jessie and /var/run is symlinked to it.
        mounts = [
            ('/tmp', 'tmpfs', 'defaults,nosuid,nodev,noatime,mode=1777'),
            ('/var/log', 'tmpfs', 'defaults,nosuid,nodev,noatime,mode=0755'),
            ('/var/tmp', 'tmpfs', 'defaults,nosuid,nodev,noatime,mode=0755'),
            ('/var/lib/systemd', 'tmpfs', 'defaults,nosuid,nodev,noatime,mode=0755'),
            # preserve timestamps of sudo usage
            ('/var/lib/sudo', 'tmpfs', 'defaults,nosuid,nodev,noatime,mode=0755'),
        ]

        # fix time update issues with chrony by making its lib dir tmpfs
        if mgr.exists('/var/lib/chrony'):
            mounts.append(('/var/lib/chrony', 'tmpfs', 'nosuid,nodev'))

        # samba - these are needed for samba to start (smbd, nmbd)
        if mgr.exists('/var/lib/samba'):
            mounts.extend([
                ('/var/lib/samba', 'tmpfs', 'defaults,nosuid,nodev,noatime,mode=0755'),
                ('/var/cache/samba', 'tmpfs', 'defaults,nosuid,nodev,noatime,mode=0755'),
                ('/run/samba', 'tmpfs', 'defaults,nosuid,nodev,noatime,mode=0755'),
                ('/var/lib/samba/private', 'tmpfs', 'defaults,nosuid,nodev,noatime,mode=0755'),
                ('/var/log/samba', 'tmpfs', 'defaults,nosuid,nodev,noatime,mode=0755'),
            ])

        fstab = Fstab()
        fstab.load(mgr)

        # Build list of active mount points
        mounted_dirs = [line.parts['mount'] for line in fstab.lines if line.parts]

        has_changes = False
        for target, fstype, options in mounts:
            if target not in mounted_dirs:
                # Add the new line for the mount
                # FstabLine parses: device, mount, fstype, options, dump, fsck
                new_line_str = f"tmpfs\t{target}\t{fstype}\t{options}\t0\t0"
                # Need to use the fstab line constructor properly
                from lib.fstab import FstabLine
                fstab.lines.append(FstabLine(new_line_str))
                has_changes = True

        if has_changes:
            fstab.save(mgr)
            changed = True

        return changed

    def _add_bash_commands(self, mgr: BaseManager, targetUser: TargetUser | None = None) -> bool:
        """Install root-owned rw/ro scripts and update the selected user's sudoers file."""
        changed = False
        targetUser = targetUser or mgr.resolve_user()

        for mode in ('ro', 'rw'):
            script = f"""#!/bin/bash
set -e

mount -o remount,{mode} /
if mountpoint -q /boot/firmware; then
    mount -o remount,{mode} /boot/firmware
elif mountpoint -q /boot; then
    mount -o remount,{mode} /boot
fi
"""
            scriptPath = f'/usr/local/bin/{mode}'
            changed |= mgr.write_managed_file(scriptPath, script, owner='root', mode='0700')

        # Sudoers edit
        sudoers_file = f'/etc/sudoers.d/010_{targetUser.name}-nopasswd'
        if mgr.file_metadata(sudoers_file) is not None:
            content = mgr.run_or_raise(f'cat -- {shlex.quote(sudoers_file)}', sudo=True).stdout
            unrestricted = f'{targetUser.name} ALL=(ALL) NOPASSWD: ALL'
            content = '\n'.join('#' + line if line.strip() == unrestricted else line
                                for line in content.split('\n'))
            content = mgr.append_text(content, f'{targetUser.name} ALL=(ALL) NOPASSWD: '
                                      '/sbin/halt, /sbin/reboot, /usr/local/bin/rw, /usr/local/bin/ro')
            changed |= mgr.write_managed_file(sudoers_file, content, owner='root', mode='0440')

        return changed

    def _setup_prompt(self, mgr: BaseManager, targetUser: TargetUser) -> bool:
        """Setup custom bash prompt indicating readonly/readwrite state."""
        changed = False

        prompt_script = [
            '',
            '# custom prompt via python:',
            'prompt_command() { export PS1=$(~/.bash_prompt.py); }',
            'export PROMPT_COMMAND=prompt_command',
            '',
            '# save all cmds to history - http://northernmost.org/blog/flush-bash_history-after-each-command/',
            "export PROMPT_COMMAND='history -a; '$PROMPT_COMMAND",
            ''
        ]

        tgt_script = targetUser.home / '.bash_prompt.py'
        src_script = Path(__file__).resolve().parent / 'resources' / 'bash_prompt.py'

        changed |= mgr.install_file(src_script, tgt_script, owner=targetUser, mode='0755')

        bashrc_file = str(targetUser.home / '.bashrc')
        if mgr.file_metadata(bashrc_file) is not None:
            bashrc_content = mgr.run_or_raise(f'cat -- {shlex.quote(bashrc_file)}', sudo=True).stdout
            if bashrc_content and 'prompt_command' not in bashrc_content:
                bashrc_content = mgr.append_text(bashrc_content, '\n'.join(prompt_script))
            changed |= mgr.write_managed_file(bashrc_file, bashrc_content, owner=targetUser)

        return changed

    def _install_first_boot_service(self, mgr: BaseManager) -> bool:
        changed = prepare_deployment(mgr)

        # Write payload
        srcScript = Path(__file__).resolve().parents[1] / 'core' / 'resources' / 'enable_ro_fs.py'
        srcService = Path(__file__).resolve().parents[1] / 'core' / 'resources' / 'enable-ro-fs.service'

        tgtScript = '/usr/local/bin/enable_ro_fs.py'
        tgtService = '/etc/systemd/system/enable-ro-fs.service'

        contentScriptLocal = srcScript.read_text(encoding='utf-8')
        contentScriptTarget = mgr.read_file(tgtScript, sudo=True)
        if contentScriptLocal != contentScriptTarget:
            mgr.put(str(srcScript), tgtScript, sudo=True)
            mgr.run(f'chmod +x {tgtScript}', sudo=True)
            changed = True

        contentServiceLocal = srcService.read_text(encoding='utf-8')
        contentServiceTarget = mgr.read_file(tgtService, sudo=True)
        if contentServiceLocal != contentServiceTarget:
            mgr.put(str(srcService), tgtService, sudo=True)
            mgr.systemd_disable('enable-ro-fs.service', targetName='sysinit.target', sudo=True)
            mgr.systemd_enable('enable-ro-fs.service', servicePath=tgtService,
                               targetName='multi-user.target', sudo=True)
            changed = True

        changed |= install_first_boot_task(mgr, 'enable-ro-fs.service')
        return changed

    def apply(self, mgr: BaseManager, configs: dict[str, Any]) -> OperationLogRecord:
        """Apply Readonly configuration.

        Args:
            mgr (BaseManager): Active manager instance.
            configs (dict[str, Any]): Resolved config values.

        Returns:
            OperationLogRecord: Result record.
        """
        changed = False
        errors: list[str] = []

        print("Setting up Read-Only filesystem pre-requisites...")

        try:
            targetUser = mgr.resolve_user(configs.get('user'))
            changed |= self._setup_swap(mgr)
            # Disable cloud-init - OS Builder handles provisioning; cloud-init must not repeat it.
            changed |= mgr.write_managed_file('/etc/cloud/cloud-init.disabled', '', owner='root', mode='0644')

            # Disable automatic package maintenance timers
            for timer in ('apt-daily.timer', 'apt-daily-upgrade.timer'):
                if mgr.systemd_is_enabled(timer, sudo=True):
                    if not mgr.systemd_disable(timer, targetName='timers.target', sudo=True):
                        raise RuntimeError(f'Could not disable {timer}.')
                    changed = True

            changed |= self._setup_packages(mgr)
            changed |= self._setup_symlinks(mgr, targetUser)
            changed |= self._setup_fstab(mgr)
            changed |= self._add_bash_commands(mgr, targetUser)
            changed |= self._setup_prompt(mgr, targetUser)
            changed |= self._install_first_boot_service(mgr)
        except Exception as e:
            errors.append(f"Failed configuring read-only pre-requisites: {str(e)}")

        currentState = (
            "Read-only setup staged for automatic first-boot completion and reboot."
            if not errors else "Read-Only configuration failed."
        )

        if changed:
            print("...Done configuring read-only stages.")

        return OperationLogRecord(self.READONLY, changed, None, currentState, errors)

if __name__ == '__main__':
    run_pipeline = OperationPipeline([ReadonlyOperation()])
    run_pipeline.run_cli('Configure Read-Only Filesystem Stage')
