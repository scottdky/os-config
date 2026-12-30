import pytest
from core.kiosk import KioskOperation, ScreenDimmerOperation
from lib.managers.base import CommandResult
from pathlib import Path


def test_transparent_cursor_can_be_loaded():
    """Check the bundled binary with the real cursor loader when available."""
    import ctypes
    import ctypes.util
    library = ctypes.util.find_library('Xcursor')
    if library is None:
        pytest.skip('libXcursor is not installed on the test host')

    class Image(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint32) for name in
                    ('version', 'size', 'width', 'height', 'xhot', 'yhot', 'delay')] + [
                        ('pixels', ctypes.POINTER(ctypes.c_uint32))]

    loader = ctypes.CDLL(library)
    loader.XcursorFilenameLoadImage.argtypes = [ctypes.c_char_p, ctypes.c_int]
    loader.XcursorFilenameLoadImage.restype = ctypes.POINTER(Image)
    loader.XcursorImageDestroy.argtypes = [ctypes.POINTER(Image)]
    cursor = loader.XcursorFilenameLoadImage(b'core/resources/transparent.cursor', 24)
    assert cursor
    try:
        assert (cursor.contents.width, cursor.contents.height) == (1, 1)
        assert cursor.contents.pixels[0] == 0
    finally:
        loader.XcursorImageDestroy(cursor)

def test_kiosk_operation(mock_manager):
    # Setup compatibility flags
    mock_manager.is_os_image = lambda: True
    mock_manager.is_raspi_os = lambda: True

    # Read real local resources existence
    base_path = Path('core/resources')
    kiosk_service_data = ((base_path / 'kiosk.service').read_text(encoding='utf-8')
                          .replace('{{USER}}', 'pi').replace('{{UID}}', '1000')
                          .replace('{{STARTKIOSK}}', '/home/pi/bin/scripts/startkiosk.sh'))
    loading_spinner_data = (base_path / 'loading_spinner.html').read_text(encoding='utf-8')
    loading_black_data = (base_path / 'loading_black.html').read_text(encoding='utf-8')
    loading_text_data = (base_path / 'loading_text.html').read_text(encoding='utf-8').replace('{{LOADING_TEXT}}', 'System Online!')
    startkiosk_data = ((base_path / 'startkiosk.sh').read_text(encoding='utf-8')
                       .replace('{{SCRIPTS_DIR}}', '/home/pi/bin/scripts'))

    # Ensure pkg installs pretend to succeed
    original_run = mock_manager.run
    def mock_run(command, sudo=False):
        if command == 'DEBIAN_FRONTEND=noninteractive apt-get install -y xcursor-transparent-theme':
            return CommandResult('', 'E: Unable to locate package xcursor-transparent-theme', 100)
        if command.startswith("dpkg-query -W -f='${Status}'"):
            # pkg not installed initially
            return CommandResult("", "", 0)
        return original_run(command, sudo)
    mock_manager.run = mock_run

    op = KioskOperation()
    record = op.apply(mock_manager, {})

    assert record.changed is True
    assert not record.errors
    assert mock_manager.read_file("/etc/systemd/system/kiosk.service") == kiosk_service_data
    assert 'XCURSOR_THEME=os-config-transparent' in kiosk_service_data
    assert (Path(mock_manager.tmp_path) / 'usr/local/share/icons/os-config-transparent/cursors/left_ptr').read_bytes() == (base_path / 'transparent.cursor').read_bytes()
    assert mock_manager.read_file("/home/pi/bin/scripts/loading.html") == loading_spinner_data
    assert mock_manager.read_file("/home/pi/bin/scripts/startkiosk.sh") == startkiosk_data
    assert any('systemctl enable kiosk.service' in cmd for cmd, _ in mock_manager.run_history)

    # Test loading style 'text' substitution logic
    record_text = op.apply(mock_manager, {'loading_style': 'text', 'loading_text': 'System Online!'})
    assert record_text.changed is True
    assert mock_manager.read_file("/home/pi/bin/scripts/loading.html") == loading_text_data

    # Test loading style 'black'
    record_black = op.apply(mock_manager, {'loading_style': 'black'})
    assert record_black.changed is True
    assert mock_manager.read_file("/home/pi/bin/scripts/loading.html") == loading_black_data

    # Idempotency relies on read_file matching local resources
    # Because we mocked run above but not put, put still writes.
    # Let's override run so dpkg-query returns installed
    def mock_run_installed(command, sudo=False):
        if command.startswith('sha256sum '):
            import hashlib
            digest = hashlib.sha256((base_path / 'transparent.cursor').read_bytes()).hexdigest()
            return CommandResult(digest + '  ' + command.split()[-1], '', 0)
        if command.startswith("dpkg-query -W -f='${Status}'"):
            if 'xserver-xorg' in command or 'xinit' in command:
                return CommandResult("", "", 0) # Not installed
            return CommandResult("install ok installed", "", 0)
        return original_run(command, sudo)
    mock_manager.run = mock_run_installed

    record2 = op.apply(mock_manager, {'loading_style': 'black'})
    assert record2.changed is False
    assert not record2.errors

def test_kiosk_prompting(mock_manager, monkeypatch):
    op = KioskOperation()

    # Test prompting for entirely missing config (user selects 1 for spinner)
    monkeypatch.setattr(op, 'prompt_menu_value', lambda prompt, choices, default: 1)

    configs_to_prompt = {'loading_style': op.REQUIRED_CONFIGS['loading_style']}
    ans = op.prompt_missing_values(mock_manager, configs_to_prompt, {})
    assert ans == {'loading_style': 'spinner'}

    # Test prompting when user selects 'text' and text property is missing
    monkeypatch.setattr(op, 'prompt_menu_value', lambda prompt, choices, default: 2) # 2 = 'text'
    monkeypatch.setattr(op, '_prompt_text_value', lambda prompt, default: "Custom Load")

    ans2 = op.prompt_missing_values(mock_manager, configs_to_prompt, {})
    assert ans2 == {'loading_style': 'text', 'loading_text': 'Custom Load'}

def test_screen_dimmer_operation(mock_manager):
    # Setup compatibility flags
    mock_manager.is_os_image = lambda: True
    mock_manager.is_raspi_os = lambda: True

    # Read real resource
    base_path = Path('core/resources')
    startdimmer_data = (base_path / 'startdimmer.py').read_text(encoding='utf-8')

    original_run = mock_manager.run
    def mock_run(command, sudo=False):
        if command.startswith("dpkg-query -W -f='${Status}'"):
            return CommandResult("", "", 0) # Not installed
        return original_run(command, sudo)
    mock_manager.run = mock_run

    op = ScreenDimmerOperation()
    record = op.apply(mock_manager, {})

    assert record.changed is True
    assert mock_manager.read_file("/home/pi/bin/scripts/startdimmer.py") == startdimmer_data
    assert mock_manager.read_file('/home/pi/.config/kiosk/dimmer.json') == (
        base_path / 'dimmer.json').read_text(encoding='utf-8')

    # Idempotency
    def mock_run_installed(command, sudo=False):
        if command.startswith('sha256sum '):
            import hashlib
            digest = hashlib.sha256((base_path / 'transparent.cursor').read_bytes()).hexdigest()
            return CommandResult(digest + '  ' + command.split()[-1], '', 0)
        if command.startswith("dpkg-query -W -f='${Status}'"):
            return CommandResult("install ok installed", "", 0)
        return original_run(command, sudo)

    mock_manager.run = mock_run_installed
    record2 = op.apply(mock_manager, {})
    assert record2.changed is False
    assert not record2.errors

    # Reinstallation must preserve settings saved by the application.
    customSettings = '{"brightness_percent": 25, "timeout_seconds": 120}\n'
    mock_manager.write_file('/home/pi/.config/kiosk/dimmer.json', customSettings)
    record3 = op.apply(mock_manager, {})
    assert not record3.errors
    assert mock_manager.read_file('/home/pi/.config/kiosk/dimmer.json') == customSettings
