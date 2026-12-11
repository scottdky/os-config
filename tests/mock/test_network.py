import pytest
import shlex
import subprocess
from pathlib import Path
from core.network import SSHOperation, WiFiOperation
from lib.managers.base import CommandResult


PROFILE = '''[connection]
id=os-config-wifi
uuid=6ee2f8cb-c252-533c-8d74-56275ca326ad
type=wifi

[wifi]
mode=infrastructure
ssid=TestNetwork

[wifi-security]
key-mgmt=wpa-psk
psk=TestPassword

[ipv4]
method=auto

[ipv6]
method=auto
'''


@pytest.fixture
def wifi_image(mock_manager):
    """Stage image files; only the rfkill file-editing loop runs in a temp directory."""
    mock_manager.is_os_image = lambda: True
    mock_manager.is_raspi_os = lambda: True
    mock_manager.write_file('/boot/firmware/cmdline.txt',
                            'console=serial0,115200 root=PARTUUID=abc-02 rw rootwait '
                            'cfg80211.ieee80211_regdom=GB quiet\n')
    mock_manager.nmcli_result = CommandResult(PROFILE, '', 0)
    original_run = mock_manager.run

    def run(command, sudo=False):
        if command in mock_manager.mock_run_results:
            mock_manager.run_history.append((command, sudo))
            return mock_manager.mock_run_results[command]
        if command.startswith('nmcli --offline '):
            mock_manager.run_history.append((command, sudo))
            return mock_manager.nmcli_result
        if command.startswith('for path in /var/lib/systemd/rfkill/'):
            mock_manager.run_history.append((command, sudo))
            script = command.replace('/var/lib/systemd/rfkill/',
                                     mock_manager._resolve_path('/var/lib/systemd/rfkill/'))
            result = subprocess.run(['sh', '-c', script], capture_output=True, text=True, check=False)
            return CommandResult(result.stdout, result.stderr, result.returncode)
        return original_run(command, sudo)

    mock_manager.run = run
    return mock_manager

def test_ssh_operation_image_raspi(mock_manager):
    mock_manager.is_os_image = lambda: True
    mock_manager.is_raspi_os = lambda: True

    # mock exists properly
    _files = set(['/boot/firmware'])
    mock_manager.exists = lambda path: path in _files

    original_run = mock_manager.run
    def mock_run(cmd, sudo=False):
        mock_manager.run_history.append((cmd, sudo))
        if cmd == 'touch /boot/firmware/ssh':
            _files.add('/boot/firmware/ssh')
            return CommandResult("", "", 0)
        return original_run(cmd, sudo)
    mock_manager.run = mock_run

    op = SSHOperation()

    # Not enabled yet
    record = op.apply(mock_manager, {"ssh": "enabled"})
    assert record.changed is True
    assert any(cmd for cmd, _ in mock_manager.run_history if 'touch /boot/firmware/ssh' in cmd)

    # Idempotency
    record2 = op.apply(mock_manager, {"ssh": "enabled"})
    assert record2.changed is False

def test_ssh_operation_disable(mock_manager):
    mock_manager.is_os_image = lambda: True
    mock_manager.is_raspi_os = lambda: True

    _files = set(['/boot/firmware', '/boot/firmware/ssh'])
    mock_manager.exists = lambda path: path in _files

    original_run = mock_manager.run
    def mock_run(cmd, sudo=False):
        mock_manager.run_history.append((cmd, sudo))
        if 'rm -f' in cmd and '/boot/firmware/ssh' in cmd:
            if '/boot/firmware/ssh' in _files:
                _files.remove('/boot/firmware/ssh')
            return CommandResult("", "", 0)
        return original_run(cmd, sudo)
    mock_manager.run = mock_run

    op = SSHOperation()
    record = op.apply(mock_manager, {"ssh": "disabled"})

    assert record.changed is True
    assert any(cmd for cmd, _ in mock_manager.run_history if 'rm -f /boot/firmware/ssh' in cmd)

def test_wifi_operation_image_raspi(wifi_image):
    mock_manager = wifi_image
    mock_manager.write_file('/var/lib/systemd/rfkill/platform-wifi:wlan', '1\n')
    mock_manager.write_file('/var/lib/systemd/rfkill/platform-bt:bluetooth', '1\n')
    mock_manager.write_file(WiFiOperation.NM_STATE_PATH,
                           '[main]\nNetworkingEnabled=false\nWirelessEnabled=false\nWWANEnabled=false\n')
    op = WiFiOperation()
    configs = {
        "wifi_country": "US",
        "wifi_ssid": "TestNetwork",
        "wifi_password": "TestPassword"
    }

    record = op.apply(mock_manager, configs)
    assert record.changed is True
    assert not record.errors
    assert mock_manager.read_file(WiFiOperation.CONNECTION_PATH) == PROFILE
    assert Path(mock_manager._resolve_path(WiFiOperation.CONNECTION_PATH)).stat().st_mode & 0o777 == 0o600
    assert mock_manager.read_file('/boot/firmware/cmdline.txt') == (
        'console=serial0,115200 root=PARTUUID=abc-02 rw rootwait quiet cfg80211.ieee80211_regdom=US\n')
    state = mock_manager.read_file(WiFiOperation.NM_STATE_PATH)
    assert 'NetworkingEnabled=true' in state
    assert 'WirelessEnabled=true' in state
    assert 'WWANEnabled=false' in state
    assert mock_manager.read_file('/var/lib/systemd/rfkill/platform-wifi:wlan') == '0\n'
    assert mock_manager.read_file('/var/lib/systemd/rfkill/platform-bt:bluetooth') == '1\n'
    history = [cmd for cmd, _ in mock_manager.run_history]
    assert f'chown root:root {WiFiOperation.CONNECTION_PATH} && chmod 600 {WiFiOperation.CONNECTION_PATH}' in history
    assert not any('wpa_supplicant.conf' in cmd or cmd.startswith(('iw ', 'rfkill ', 'systemctl ', 'raspi-config '))
                   for cmd in history)
    assert 'TestPassword' not in str(record)
    assert op.apply(mock_manager, configs).changed is False

@pytest.mark.parametrize("is_image,is_raspi", [(True, True), (True, False), (False, True), (False, False)])
def test_network_ssh_four_states(is_image, is_raspi, mock_manager):
    mock_manager.is_os_image = lambda: is_image
    mock_manager.is_raspi_os = lambda: is_raspi

    original_run = mock_manager.run
    def mock_run(command, sudo=False):
        if command == 'systemctl is-enabled ssh':
            return CommandResult('disabled\n', '', 1)
        if command == 'systemctl is-active ssh':
            return CommandResult('inactive\n', '', 1)
        if command == 'raspi-config nonint get_ssh':
            return CommandResult('1\n', '', 0)
        return original_run(command, sudo)
    mock_manager.run = mock_run

    op = SSHOperation()
    op.apply(mock_manager, {"ssh": "enabled"})
    history = [cmd for cmd, _ in mock_manager.run_history]

    if is_image and is_raspi:
        assert 'touch /boot/firmware/ssh' in history
    elif is_image and not is_raspi:
        assert 'ln -s /lib/systemd/system/ssh.service /etc/systemd/system/multi-user.target.wants/ssh.service' in history
    elif is_raspi:
        assert 'raspi-config nonint do_ssh 0' in history
    else:
        assert 'systemctl enable --now ssh' in history

@pytest.mark.parametrize("is_image,is_raspi", [(True, True), (True, False), (False, True), (False, False)])
def test_network_wifi_four_states(is_image, is_raspi, wifi_image):
    mock_manager = wifi_image
    mock_manager.is_os_image = lambda: is_image
    mock_manager.is_raspi_os = lambda: is_raspi

    original_run = mock_manager.run
    def mock_run(cmd, sudo=False):
        if cmd.startswith('grep ') and 'country=' in cmd:
            return CommandResult("", "", 1)
        if cmd == 'raspi-config nonint get_wifi_country':
            return CommandResult("", "", 1)
        if cmd == 'iw reg get | grep "country" | head -n 1':
            return CommandResult("", "", 1)
        return original_run(cmd, sudo)
    mock_manager.run = mock_run

    op = WiFiOperation()
    record = op.apply(mock_manager, {"wifi_country": "US", "wifi_ssid": "Test-Network", "wifi_password": "supersecret"})
    assert not record.errors
    history = [cmd for cmd, _ in mock_manager.run_history]

    if is_image:
        assert any(cmd.startswith('nmcli --offline connection add ') for cmd in history)
        assert mock_manager.read_file(WiFiOperation.CONNECTION_PATH) == PROFILE
        if not is_raspi:
            assert mock_manager.read_file(WiFiOperation.COUNTRY_PATH) == 'options cfg80211 ieee80211_regdom=US\n'
    elif is_raspi:
        assert 'raspi-config nonint do_wifi_country US' in history
        assert 'raspi-config nonint do_wifi_ssid_passphrase Test-Network supersecret' in history
    else:
        assert 'iw reg set US' in history
        assert 'nmcli device wifi connect Test-Network password supersecret' in history


def test_wifi_preserves_special_characters(wifi_image):
    ssid = "  café's / wifi;$HOME  "
    password = " a'b\\c;$HOME `word` "
    record = WiFiOperation().apply(wifi_image, {
        'wifi_country': 'us', 'wifi_ssid': ssid, 'wifi_password': password})
    assert not record.errors
    command = next(cmd for cmd, _ in wifi_image.run_history if cmd.startswith('nmcli --offline '))
    args = shlex.split(command)
    assert args[args.index('ssid') + 1] == ssid
    assert args[args.index('wifi-sec.psk') + 1] == password
    assert password not in str(record)


@pytest.mark.parametrize('password', ['', None])
def test_wifi_open_network(wifi_image, password):
    wifi_image.nmcli_result = CommandResult(PROFILE.replace(
        '[wifi-security]\nkey-mgmt=wpa-psk\npsk=TestPassword\n\n', ''), '', 0)
    record = WiFiOperation().apply(wifi_image, {
        'wifi_country': 'US', 'wifi_ssid': 'OpenNetwork', 'wifi_password': password})
    assert not record.errors
    command = next(cmd for cmd, _ in wifi_image.run_history if cmd.startswith('nmcli --offline '))
    assert 'wifi-sec' not in command
    assert '[wifi-security]' not in wifi_image.read_file(WiFiOperation.CONNECTION_PATH)


def test_wifi_prompt_preserves_spaces_and_accepts_open_network(wifi_image, monkeypatch):
    monkeypatch.setattr('builtins.input', lambda prompt: ' My Network ')
    monkeypatch.setattr('getpass.getpass', lambda prompt: ' my password ')
    op = WiFiOperation()
    values = op.prompt_missing_values(wifi_image, {'wifi_ssid': '', 'wifi_password': ''}, {})
    assert values == {'wifi_ssid': ' My Network ', 'wifi_password': ' my password '}
    assert not any(cmd.startswith('iwgetid') for cmd, _ in wifi_image.run_history)
    monkeypatch.setattr('lib.config.load_config', lambda module, **kwargs: {
        'wifi_country': 'US', 'wifi_ssid': 'OpenNetwork', 'wifi_password': ''})
    monkeypatch.setattr('getpass.getpass', lambda prompt: '')
    assert op.gather_config(wifi_image)['wifi_password'] == ''


@pytest.mark.parametrize('saved, expected', [('Office', 'Office'), (r'\sOffice\\Wi-Fi\s', ' Office\\Wi-Fi ')])
@pytest.mark.parametrize('hostCanSeeProfile', [True, False])
def test_wifi_prompt_uses_saved_image_ssid(wifi_image, monkeypatch, saved, expected, hostCanSeeProfile):
    content = PROFILE.replace('ssid=TestNetwork', f'ssid={saved}')
    wifi_image.write_file(WiFiOperation.CONNECTION_PATH, content)
    if not hostCanSeeProfile:
        # Model a root-owned 0700 directory: the host cannot stat the file,
        # while a privileged read inside the target succeeds.
        original_exists = wifi_image.exists
        monkeypatch.setattr(wifi_image, 'exists',
                            lambda path: False if path == WiFiOperation.CONNECTION_PATH else original_exists(path))
        wifi_image.mock_run_results[f'cat {WiFiOperation.CONNECTION_PATH}'] = CommandResult(content, '', 0)
    prompts = []
    monkeypatch.setattr('builtins.input', lambda prompt: prompts.append(prompt) or '')

    values = WiFiOperation().prompt_missing_values(wifi_image, {'wifi_ssid': ''}, {})

    assert values == {'wifi_ssid': expected}
    assert prompts == [f'Enter Wi-Fi SSID (press Enter to keep default: {expected}): ']
    assert (f'cat {WiFiOperation.CONNECTION_PATH}', True) in wifi_image.run_history
    assert not any(cmd.startswith('iwgetid') for cmd, _ in wifi_image.run_history)


def test_wifi_repeat_does_not_rewrite_profile_hidden_from_host(wifi_image, monkeypatch):
    op = WiFiOperation()
    configs = {'wifi_country': 'US', 'wifi_ssid': 'TestNetwork', 'wifi_password': 'TestPassword'}
    assert op.apply(wifi_image, configs).changed
    original_exists = wifi_image.exists
    monkeypatch.setattr(wifi_image, 'exists',
                        lambda path: False if path == WiFiOperation.CONNECTION_PATH else original_exists(path))
    wifi_image.mock_run_results[f'cat {WiFiOperation.CONNECTION_PATH}'] = CommandResult(PROFILE, '', 0)

    def unexpected_write(*args, **kwargs):
        pytest.fail('Unchanged Wi-Fi configuration should not be rewritten.')

    monkeypatch.setattr(wifi_image, 'write_file', unexpected_write)
    record = op.apply(wifi_image, configs)
    assert not record.changed
    assert not record.errors


def test_wifi_prompt_without_saved_ssid_has_no_empty_default(wifi_image, monkeypatch):
    prompts = []
    monkeypatch.setattr('builtins.input', lambda prompt: prompts.append(prompt) or 'Office')

    values = WiFiOperation().prompt_missing_values(wifi_image, {'wifi_ssid': ''}, {})

    assert values == {'wifi_ssid': 'Office'}
    assert prompts == ['Enter Wi-Fi SSID: ']


def test_wifi_image_missing_nmcli_is_clear_failure(wifi_image):
    wifi_image.mock_run_results['command -v nmcli'] = CommandResult('', '', 1)
    record = WiFiOperation().apply(wifi_image, {
        'wifi_country': 'US', 'wifi_ssid': 'TestNetwork', 'wifi_password': 'TestPassword'})
    assert record.fatal
    assert not record.changed
    assert 'requires NetworkManager (nmcli) in the target OS' in record.errors[0]
    assert not wifi_image.exists(WiFiOperation.CONNECTION_PATH)


def test_wifi_profile_failure_preserves_previous_settings_and_hides_password(wifi_image, capsys):
    wifi_image.write_file(WiFiOperation.CONNECTION_PATH, PROFILE)
    password = 'supersecret'
    wifi_image.nmcli_result = CommandResult('', f'Invalid psk {password}', 2)
    record = WiFiOperation().apply(wifi_image, {
        'wifi_country': 'US', 'wifi_ssid': 'OtherNetwork', 'wifi_password': password})
    assert record.fatal
    assert not record.changed
    assert 'Failed to generate NetworkManager Wi-Fi profile (exit 2)' in record.errors[0]
    assert password not in str(record) + capsys.readouterr().out
    assert wifi_image.read_file(WiFiOperation.CONNECTION_PATH) == PROFILE
    assert WiFiOperation.get_current_wifi_country(wifi_image) == 'GB'


def test_wifi_image_detects_failed_write(wifi_image, monkeypatch):
    monkeypatch.setattr(wifi_image, 'write_file', lambda *args, **kwargs: None)
    record = WiFiOperation().apply(wifi_image, {
        'wifi_country': 'US', 'wifi_ssid': 'TestNetwork', 'wifi_password': 'TestPassword'})
    assert record.fatal
    assert 'Failed to write Wi-Fi settings' in record.errors[0]


@pytest.mark.parametrize('field,value', [
    ('wifi_country', 'USA'), ('wifi_country', 'U;'),
    ('wifi_ssid', ''), ('wifi_ssid', 'é' * 17), ('wifi_password', 12345678),
    ('wifi_password', 'short'), ('wifi_password', 'x' * 64),
])
def test_wifi_invalid_config_rejected_before_changes(wifi_image, field, value):
    configs = {'wifi_country': 'US', 'wifi_ssid': 'TestNetwork', 'wifi_password': 'TestPassword'}
    configs[field] = value
    with pytest.raises(ValueError, match=field):
        WiFiOperation().apply(wifi_image, configs)
    assert not wifi_image.exists(WiFiOperation.CONNECTION_PATH)
