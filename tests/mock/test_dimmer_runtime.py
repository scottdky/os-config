"""Exercise the installed dimmer script without Wayland or real brightness writes."""

import json
from pathlib import Path
import runpy
from unittest.mock import Mock

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / 'core/resources/startdimmer.py'


@pytest.fixture
def dimmerRuntime(tmp_path, monkeypatch):
    original_iterdir = Path.iterdir
    original_exists = Path.exists
    monkeypatch.setattr(Path, 'iterdir', lambda p: iter([Path('/sys/class/backlight/test')])
                        if str(p) == '/sys/class/backlight' else original_iterdir(p))
    monkeypatch.setattr(Path, 'exists', lambda p: True
                        if str(p) == '/sys/class/backlight' else original_exists(p))
    config = tmp_path / '.config/kiosk/dimmer.json'
    config.parent.mkdir(parents=True)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setattr('signal.signal', Mock())
    brightness = Mock()
    monkeypatch.setattr('subprocess.run', brightness)
    child = Mock()
    child.poll.return_value = None
    launch = Mock(return_value=child)
    monkeypatch.setattr('subprocess.Popen', launch)
    return config, child, launch, brightness


def test_settings_reload_invalid_read_and_disable(dimmerRuntime, monkeypatch):
    config, child, launch, brightness = dimmerRuntime
    config.write_text(json.dumps({'brightness_percent': 15, 'timeout_seconds': 300}))
    updates = iter([
        '{"brightness_percent":25,"timeout_seconds":120}',
        '{incomplete json',
        '{"brightness_percent":25,"timeout_seconds":0}',
    ])

    def sleep(seconds):
        try:
            config.write_text(next(updates))
        except StopIteration:
            raise SystemExit(0)

    monkeypatch.setattr('time.sleep', sleep)
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(SCRIPT), run_name='__main__')
    assert result.value.code == 0
    commands = [entry.args[0] for entry in launch.call_args_list]
    assert commands == [
        ['/usr/bin/swayidle', '-w', 'timeout', '300',
         '/usr/bin/brightnessctl --class=backlight --min-value=1 set 15%', 'resume', '/usr/bin/brightnessctl --class=backlight set 100%'],
        ['/usr/bin/swayidle', '-w', 'timeout', '120',
         '/usr/bin/brightnessctl --class=backlight --min-value=1 set 25%', 'resume', '/usr/bin/brightnessctl --class=backlight set 100%'],
    ]
    assert child.terminate.call_count == 2
    brightness.assert_called_with(['/usr/bin/brightnessctl', '--class=backlight', 'set', '100%'], check=True, timeout=5)


@pytest.mark.parametrize('content', [None, '{}', 'not json',
    '{"brightness_percent":true,"timeout_seconds":300}',
    '{"brightness_percent":101,"timeout_seconds":300}',
    '{"brightness_percent":15,"timeout_seconds":-1}',
])
def test_missing_or_invalid_startup_config_uses_defaults(dimmerRuntime, monkeypatch, content):
    config, child, launch, brightness = dimmerRuntime
    if content is not None:
        config.write_text(content)
    monkeypatch.setattr('time.sleep', Mock(side_effect=SystemExit(0)))
    with pytest.raises(SystemExit):
        runpy.run_path(str(SCRIPT), run_name='__main__')
    assert launch.call_args.args[0][3:5] == ['300', '/usr/bin/brightnessctl --class=backlight --min-value=1 set 15%']
    child.terminate.assert_called_once()


def test_swayidle_failure_is_reported(dimmerRuntime, monkeypatch, capsys):
    config, child, launch, brightness = dimmerRuntime
    child.poll.return_value = 1
    child.returncode = 1
    monkeypatch.setattr('time.sleep', Mock())
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(SCRIPT), run_name='__main__')
    assert result.value.code == 1
    assert 'swayidle exited with status 1' in capsys.readouterr().err
    brightness.assert_called_with(['/usr/bin/brightnessctl', '--class=backlight', 'set', '100%'], check=True, timeout=5)


def test_no_backlight_does_not_touch_leds(dimmerRuntime, monkeypatch, capsys):
    config, child, launch, brightness = dimmerRuntime
    monkeypatch.setattr(Path, 'iterdir', lambda p: iter([]))
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(SCRIPT), run_name='__main__')
    assert result.value.code == 0
    launch.assert_not_called()
    brightness.assert_not_called()
    assert 'No backlight device found' in capsys.readouterr().err
