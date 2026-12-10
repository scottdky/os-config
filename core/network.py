#!/usr/bin/env python3
"""SSH and Wi-Fi configuration for target systems.

Additional info (multi-line): This module provides an Operation class that
follows the same operation-pipeline pattern as `hostname.py`. It resolves
configuration values from merged YAML, prompts for missing values, validates
the final config, and applies changes via a manager instance.

Usage:
    # Standalone - run as script
    python network.py            # Interactive operation menu (ssh)
    python network.py ssh        # Only manage SSH

    # Programmatic
    from lib.managers import create_manager
    from core.network import SSHOperation

    with create_manager('ssh', hostName='192.168.1.100', userName='pi') as mgr:
        SSHOperation().execute(mgr)
"""
import sys
import shlex
import configparser
import io
import re
import uuid
from pathlib import Path
from typing import Any

# pylint: disable=wrong-import-position
sys.path.append(str(Path(__file__).resolve().parents[1])) # PROJECT_ROOT
from lib.managers import BaseManager, CommandResult
from lib.cmdline import Cmdline
from lib.operations import OperationBase, OperationLogRecord, OperationPipeline
# pylint: enable=wrong-import-position


class SSHOperation(OperationBase):
    """Operation class for enabling or disabling SSH on the target.

    The operation reads a single config key `ssh` which should be a string
    value of either `enabled` or `disabled`. If missing, the user is prompted
    interactively with the current state as the default.
    """

    SSH = 'ssh'
    REQUIRED_CONFIGS = {
        'type': 'boolean',  # Accept boolean True/False or strings 'enabled'/'disabled'
        'prompt': 'Enable SSH on target? (Y/n) (default: {default})',
    }

    def __init__(self) -> None:
        requiredConfigs: dict[str, dict[str, Any]] = {self.SSH: self.REQUIRED_CONFIGS}
        super().__init__(moduleName='network', name=self.SSH, requiredConfigs=requiredConfigs)

    def prompt_missing_values(self, mgr: BaseManager, configsToPrompt: dict[str, Any], allConfigs: dict[str, Any]) -> dict[str, Any]:
        """
        Prompt for missing SSH config value.

        Args:
            mgr (BaseManager): Active manager instance.
            configsToPrompt (dict[str, Any]): Unresolved keys to prompt.

        Returns:
            dict[str, Any]: Prompted values for unresolved keys.
        """
        if self.SSH not in configsToPrompt:
            return {}

        currState = SSHOperation.get_current_ssh_state(mgr)
        prompt = self.REQUIRED_CONFIGS['prompt']
        raw = self._prompt_text_value(prompt, currState).strip()
        if not raw:
            return {self.SSH: currState}
        answer = SSHOperation._normalize_state(raw)
        return {self.SSH: answer}

    def apply(self, mgr: BaseManager, configs: dict[str, Any]) -> OperationLogRecord:
        """
        Apply SSH enable/disable change.

        Args:
            mgr (BaseManager): Active manager instance.
            configs (dict[str, Any]): Resolved config values.

        Returns:
            OperationLogRecord: SSH operation record.
        """
        newState = SSHOperation._normalize_state(configs[self.SSH])
        oldState = SSHOperation.get_current_ssh_state(mgr)
        return SSHOperation.set_ssh(mgr, oldState, newState)

    @staticmethod
    def get_current_ssh_state(mgr: BaseManager) -> str:
        """
        Determine whether SSH is currently enabled on the target.

        Args:
            mgr (BaseManager): Manager instance for command execution.

        Returns:
            str: `enabled` or `disabled`.
        """
        isImage = mgr.is_os_image()
        isRaspi = mgr.is_raspi_os()

        if isImage and isRaspi:
            if mgr.exists('/boot/ssh') or mgr.exists('/boot/firmware/ssh'):
                return 'enabled'
            return 'disabled'

        elif isImage and not isRaspi:
            if mgr.exists('/etc/systemd/system/multi-user.target.wants/ssh.service'):
                return 'enabled'
            return 'disabled'

        else:
            if mgr.systemd_is_enabled('ssh', sudo=False):
                return 'enabled'

            if mgr.systemd_is_active('ssh', sudo=False):
                return 'enabled'

            return 'disabled'

    @staticmethod
    def _normalize_state(val: Any) -> str:
        """Normalize boolean/string-like input to 'enabled' or 'disabled'.

        Accepts booleans, numbers, and common truthy/falsey strings.
        """
        # booleans
        if isinstance(val, bool):
            return 'enabled' if val else 'disabled'
        # numbers (non-zero => enabled)
        if isinstance(val, (int, float)):
            return 'enabled' if val != 0 else 'disabled'
        # strings
        s = str(val).strip().lower()
        if s in ('1', 'true', 'yes', 'y', 'enabled', 'on', 'active'):
            return 'enabled'
        if s in ('0', 'false', 'no', 'n', 'disabled', 'off', 'inactive'):
            return 'disabled'
        # default fallback to disabled
        return 'disabled'

    @staticmethod
    def set_ssh(mgr: BaseManager, oldState: str, newState: str) -> OperationLogRecord:
        """
        Enable or disable SSH on the target system.

        Args:
            mgr (BaseManager): Manager instance for command execution.
            oldState (str): Current state (`enabled` or `disabled`).
            newState (str): Desired state (`enabled` or `disabled`).

        Returns:
            OperationLogRecord: SSH operation record.
        """
        currentState = oldState
        changed = False
        errors: list[str] = []

        if oldState == newState:
            print(f"SSH is already {newState}, no change needed.")
            return OperationLogRecord(SSHOperation.SSH, changed, oldState, currentState, errors)

        isImage = mgr.is_os_image()
        isRaspi = mgr.is_raspi_os()
        cmdResult = None

        if isImage and isRaspi:
            sshPath = '/boot/firmware/ssh' if mgr.exists('/boot/firmware') else '/boot/ssh'
            if newState == 'enabled':
                cmdResult = mgr.run(f'touch {sshPath}', sudo=True)
            else:
                cmdResult = mgr.run(f'rm -f {sshPath}', sudo=True)

        elif isImage and not isRaspi:
            symlink = '/etc/systemd/system/multi-user.target.wants/ssh.service'
            target = '/lib/systemd/system/ssh.service'
            if newState == 'enabled':
                cmdResult = mgr.run(f'ln -s {target} {symlink}', sudo=True)
            else:
                cmdResult = mgr.run(f'rm -f {symlink}', sudo=True)

        elif not isImage and isRaspi:
            arg = 0 if newState == 'enabled' else 1
            cmdResult = mgr.run(f'raspi-config nonint do_ssh {arg}', sudo=True)

        else:
            if newState == 'enabled':
                success = mgr.systemd_enable('ssh', now=True, sudo=True)
            else:
                success = mgr.systemd_disable('ssh', now=True, sudo=True)

            # Form dummy command result for following check block
            cmdResult = type('obj', (object,), {'returnCode': 0 if success else 1, 'stderr': 'systemd manager action failed'})()

        if cmdResult and cmdResult.returnCode == 0:
            verified = SSHOperation.get_current_ssh_state(mgr)
            if verified == newState:
                changed = True
                currentState = verified
                print(f"Set SSH state: {oldState} -> {newState}")
            else:
                errMsg = f'SSH state verification failed: expected {newState}, got {verified}'
                errors.append(errMsg)
                print(errMsg)
        else:
            stderr = cmdResult.stderr if cmdResult else "No command executed"
            errMsg = stderr.strip() if stderr.strip() else f'Failed to set SSH state to {newState}'
            errors.append(errMsg)
            print(f"Error setting SSH state: {stderr}")

        return OperationLogRecord(SSHOperation.SSH, changed, oldState, currentState, errors)


class WiFiOperation(OperationBase):
    """Operation class for configuring Wi-Fi on the target.

    Sets the Wi-Fi country and connection, saving them for boot on offline images.
    """

    WIFI = 'wifi'
    CONNECTION_PATH = '/etc/NetworkManager/system-connections/os-config-wifi.nmconnection'
    NM_STATE_PATH = '/var/lib/NetworkManager/NetworkManager.state'
    COUNTRY_PATH = '/etc/modprobe.d/os-config-wifi.conf'
    REQUIRED_CONFIGS = {
        'wifi_country': {
            'type': 'str',
            'prompt': 'Enter Wi-Fi Country Code (e.g. US, GB) (press Enter to keep default: {default})',
        },
        'wifi_ssid': {
            'type': 'str',
            'prompt': 'Enter Wi-Fi SSID (press Enter to keep default: {default})',
        },
        'wifi_password': {
            'type': 'str',
            'prompt': 'Enter Wi-Fi password (leave empty for an open network): ',
        }
    }

    def __init__(self) -> None:
        super().__init__(moduleName='network', name=self.WIFI, requiredConfigs=self.REQUIRED_CONFIGS)

    def prompt_missing_values(self, mgr: BaseManager, configsToPrompt: dict[str, Any], allConfigs: dict[str, Any]) -> dict[str, Any]:
        """Prompt for missing Wi-Fi config values."""
        results = {}

        if 'wifi_country' in configsToPrompt:
            currCountry = WiFiOperation.get_current_wifi_country(mgr)
            prompt = self.REQUIRED_CONFIGS['wifi_country']['prompt']
            ans = self._prompt_text_value(prompt, currCountry).strip()
            results['wifi_country'] = ans if ans else currCountry

        if 'wifi_ssid' in configsToPrompt:
            currSsid = WiFiOperation.get_current_wifi_ssid(mgr)
            prompt = self.REQUIRED_CONFIGS['wifi_ssid']['prompt'] if currSsid else 'Enter Wi-Fi SSID'
            ans = self._prompt_text_value(prompt, currSsid)
            results['wifi_ssid'] = ans if ans else currSsid

        if 'wifi_password' in configsToPrompt:
            prompt = self.REQUIRED_CONFIGS['wifi_password']['prompt']
            import getpass
            ans = getpass.getpass(prompt)
            results['wifi_password'] = ans

        return results

    def validate_config_values(self, allConfigs: dict[str, Any]) -> None:
        """A blank password is valid for an open network."""
        country = allConfigs.get('wifi_country')
        ssid = allConfigs.get('wifi_ssid')
        password = allConfigs.get('wifi_password')
        if not isinstance(country, str) or not re.fullmatch(r'[A-Za-z]{2}', country.strip()):
            raise ValueError('wifi_country must be a two-letter country code, such as US or GB.')
        if not isinstance(ssid, str) or not 1 <= len(ssid.encode('utf-8')) <= 32:
            raise ValueError('wifi_ssid must contain between 1 and 32 UTF-8 bytes.')
        if password is not None and not isinstance(password, str):
            raise ValueError('wifi_password must be a quoted string, or null for an open network.')
        if password and not (8 <= len(password.encode('utf-8')) <= 63 or
                             re.fullmatch(r'[0-9A-Fa-f]{64}', password)):
            raise ValueError('wifi_password must be 8–63 bytes or a 64-digit hexadecimal WPA key.')

    def apply(self, mgr: BaseManager, configs: dict[str, Any]) -> OperationLogRecord:
        """Apply Wi-Fi changes."""
        self.validate_config_values(configs)
        country = configs['wifi_country'].strip().upper()
        ssid = configs['wifi_ssid']
        password = configs.get('wifi_password') or ''

        oldCountry = WiFiOperation.get_current_wifi_country(mgr)
        oldState = f"Country: {oldCountry}"

        return WiFiOperation.set_wifi(mgr, country, ssid, password, oldState)

    @staticmethod
    def get_current_wifi_country(mgr: BaseManager) -> str:
        """Get current Wi-Fi country code."""
        isImage = mgr.is_os_image()
        isRaspi = mgr.is_raspi_os()

        if isImage and isRaspi:
            cmdline = mgr.read_file(mgr.get_boot_file_path('cmdline.txt'), sudo=True)
            for token in cmdline.split():
                if token.startswith('cfg80211.ieee80211_regdom='):
                    return token.split('=', 1)[1]
            return ''
        elif not isImage and isRaspi:
            res = mgr.run('raspi-config nonint get_wifi_country', sudo=True)
            if res.returnCode == 0:
                return res.stdout.strip()
            return ''
        elif not isImage and not isRaspi:
            res = mgr.run('iw reg get | grep "country" | head -n 1', sudo=True)
            if res.returnCode == 0 and res.stdout.strip():
                # E.g. "country US: DFS-FCC"
                return res.stdout.strip().split()[1].replace(':', '')
            return ''
        else:
            if mgr.exists(WiFiOperation.COUNTRY_PATH):
                content = mgr.read_file(WiFiOperation.COUNTRY_PATH, sudo=True)
                match = re.search(r'\bieee80211_regdom=([A-Z]{2})\b', content)
                if match:
                    return match.group(1)
            return ''

    @staticmethod
    def get_current_wifi_ssid(mgr: BaseManager) -> str:
        """Read the saved SSID on images, or the active SSID on a running target."""
        if mgr.is_os_image():
            # The profile directory is root-only. An unprivileged host-side
            # exists() check can report a saved profile as missing.
            content = mgr.read_file(WiFiOperation.CONNECTION_PATH, sudo=True)
            if not content:
                return ''
            profile = configparser.ConfigParser(interpolation=None)
            profile.read_string(content)
            ssid = profile.get('wifi', 'ssid', fallback='')
            # NetworkManager keyfiles use GLib string escapes, including \s for spaces.
            escapes = {'s': ' ', 'n': '\n', 't': '\t', 'r': '\r', '\\': '\\'}
            return re.sub(r'\\([sntr\\])', lambda match: escapes[match.group(1)], ssid)
        res = mgr.run('iwgetid -r', sudo=False)
        if res.returnCode == 0:
            return res.stdout.strip()
        return ''

    @staticmethod
    def _write_if_changed(mgr: BaseManager, path: str, content: str) -> bool:
        if mgr.read_file(path, sudo=True) == content:
            return False
        mgr.write_file(path, content, sudo=True)
        if mgr.read_file(path, sudo=True) != content:
            raise RuntimeError(f'Failed to write Wi-Fi settings to {path}.')
        return True

    @staticmethod
    def _run_credentials(mgr: BaseManager, command: str, password: str, context: str) -> CommandResult:
        """Report command failures without including credentials or profile contents."""
        result = mgr.run(command, sudo=True)
        if result.returnCode != 0:
            detail = result.stderr.strip() or 'No diagnostic output.'
            if password:
                detail = detail.replace(password, '<redacted>').replace(shlex.quote(password), '<redacted>')
            raise RuntimeError(f'{context} (exit {result.returnCode}): {detail}')
        return result

    @staticmethod
    def _configure_image(mgr: BaseManager, country: str, ssid: str, password: str) -> bool:
        """Save a NetworkManager profile and boot settings without using radio hardware."""
        available = mgr.run('command -v nmcli', sudo=True)
        if available.returnCode != 0:
            raise RuntimeError('Wi-Fi image setup requires NetworkManager (nmcli) in the target OS. '
                               'Raspberry Pi OS Trixie Lite includes it.')
        mgr.run_or_raise(
            f"grep -q '^{country}[[:space:]]' /usr/share/zoneinfo/iso3166.tab",
            sudo=True, errorPrefix=f'Cannot validate Wi-Fi country {country} in the target OS')

        # Offline nmcli formats and escapes the connection without contacting
        # NetworkManager. A stable UUID avoids creating a new profile on each run.
        args = ['nmcli', '--offline', 'connection', 'add', 'type', 'wifi',
                'con-name', 'os-config-wifi', 'ssid', ssid,
                'connection.uuid', str(uuid.uuid5(uuid.NAMESPACE_URL, 'os-config/wifi/' + ssid)),
                'connection.autoconnect', 'yes', 'wifi.mode', 'infrastructure',
                'ipv4.method', 'auto', 'ipv6.method', 'auto']
        if password:
            args += ['wifi-sec.key-mgmt', 'wpa-psk', 'wifi-sec.psk', password]
        result = WiFiOperation._run_credentials(
            mgr, shlex.join(args), password, 'Failed to generate NetworkManager Wi-Fi profile')
        if not result.stdout.strip():
            raise RuntimeError('nmcli returned an empty Wi-Fi profile.')

        # NetworkManager requires root-only access to profiles containing secrets.
        mgr.run_or_raise('install -d -m 700 /etc/NetworkManager/system-connections', sudo=True)
        path = WiFiOperation.CONNECTION_PATH
        if mgr.exists(path):
            mgr.run_or_raise(f'chmod 600 {path}', sudo=True)
        changed = WiFiOperation._write_if_changed(mgr, path, result.stdout)
        mgr.run_or_raise(f'chown root:root {path} && chmod 600 {path}', sudo=True)

        if mgr.is_raspi_os():
            path = mgr.get_boot_file_path('cmdline.txt')
            content = mgr.read_file(path, sudo=True)
            if not content.strip():
                raise RuntimeError(f'Cannot read boot command line from {path}.')
            cmdline = Cmdline(content)
            for token in cmdline.find('cfg80211.ieee80211_regdom='):
                cmdline.remove(token)
            cmdline.add(f'cfg80211.ieee80211_regdom={country}')
            changed |= WiFiOperation._write_if_changed(mgr, path, cmdline.contents() + '\n')
        else:
            changed |= WiFiOperation._write_if_changed(
                mgr, WiFiOperation.COUNTRY_PATH, f'options cfg80211 ieee80211_regdom={country}\n')

        # Save the same radio state that raspi-config enables on a running Pi.
        # Only target files are changed; no rfkill/iw/systemctl command is run.
        state = configparser.ConfigParser(interpolation=None)
        state.optionxform = str
        if mgr.exists(WiFiOperation.NM_STATE_PATH):
            state.read_string(mgr.read_file(WiFiOperation.NM_STATE_PATH, sudo=True))
        if not state.has_section('main'):
            state.add_section('main')
        state['main']['NetworkingEnabled'] = 'true'
        state['main']['WirelessEnabled'] = 'true'
        content = io.StringIO()
        state.write(content, space_around_delimiters=False)
        changed |= WiFiOperation._write_if_changed(mgr, WiFiOperation.NM_STATE_PATH, content.getvalue())
        unblocked = mgr.run_or_raise(
            'for path in /var/lib/systemd/rfkill/*:wlan; do '
            '[ -f "$path" ] || continue; '
            'if [ "$(cat "$path")" != 0 ]; then '
            'printf "0\\n" > "$path" || exit 1; printf "%s\\n" "$path"; fi; done',
            sudo=True, errorPrefix='Failed to clear saved Wi-Fi radio blocks')
        return changed or bool(unblocked.stdout.strip())

    @staticmethod
    def set_wifi(mgr: BaseManager, country: str, ssid: str, password: str, oldState: str) -> OperationLogRecord:
        """Set Wi-Fi configuration."""
        changed = False
        errors: list[str] = []
        isImage = mgr.is_os_image()
        isRaspi = mgr.is_raspi_os()

        try:
            if isImage:
                changed = WiFiOperation._configure_image(mgr, country, ssid, password)

            elif not isImage and isRaspi:
                # Live Pi
                if country:
                    mgr.run_or_raise(f"raspi-config nonint do_wifi_country {shlex.quote(country)}", sudo=True, errorPrefix='Failed to set Pi Wi-Fi country')
                    changed = True
                if ssid:
                    cmd = f"raspi-config nonint do_wifi_ssid_passphrase {shlex.quote(ssid)} {shlex.quote(password)}"
                    WiFiOperation._run_credentials(mgr, cmd, password, 'Failed to set Pi Wi-Fi credentials')
                    changed = True

            elif not isImage and not isRaspi:
                # Live Debian
                if country:
                    mgr.run_or_raise(f"iw reg set {shlex.quote(country)}", sudo=True, errorPrefix='Failed to set Debian Wi-Fi country')
                    changed = True
                if ssid:
                    if password:
                        cmd = f"nmcli device wifi connect {shlex.quote(ssid)} password {shlex.quote(password)}"
                    else:
                        cmd = f"nmcli device wifi connect {shlex.quote(ssid)}"
                    WiFiOperation._run_credentials(mgr, cmd, password, 'Failed to set Debian Wi-Fi credentials')
                    changed = True

        except Exception as e:
            errors.append(str(e))
            print(f"Error configuring Wi-Fi: {e}")
            return OperationLogRecord(WiFiOperation.WIFI, changed, oldState, oldState, errors, fatal=True)

        newCountry = WiFiOperation.get_current_wifi_country(mgr)
        newState = f"Country: {newCountry}, SSID: {ssid}"
        if isImage:
            print(f"Wi-Fi {'saved' if changed else 'already configured'} for {ssid!r}; "
                  'the target will connect when it boots.')

        return OperationLogRecord(WiFiOperation.WIFI, changed, oldState, newState, errors)

if __name__ == '__main__':
    pipeline = OperationPipeline([SSHOperation(), WiFiOperation()])
    pipeline.run_cli('Configure network settings (SSH, Wi-Fi)')
