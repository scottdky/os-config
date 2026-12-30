#!/usr/bin/python3

import json
import signal
import subprocess
import sys
import time
from pathlib import Path

CONFIG = Path.home() / ".config/kiosk/dimmer.json"
BACKLIGHTS = Path('/sys/class/backlight')
DEFAULTS = (15, 300)
child = None
last_error = None


def log(message):
    print("Screen dimmer: " + message, file=sys.stderr, flush=True)


def read_settings():
    global last_error
    try:
        with CONFIG.open(encoding="utf-8") as stream:
            settings = json.load(stream)

        brightness = settings["brightness_percent"]
        timeout = settings["timeout_seconds"]

        if type(brightness) is not int or not 0 <= brightness <= 100:
            raise ValueError("brightness_percent must be an integer from 0 to 100")
        if type(timeout) is not int or not 0 <= timeout <= 86400:
            raise ValueError("timeout_seconds must be an integer from 0 to 86400")

        last_error = None
        return brightness, timeout
    except (OSError, ValueError, KeyError, TypeError) as error:
        message = str(error)
        if message != last_error:
            log("Cannot read settings; keeping previous values: " + message)
            last_error = message
        return None


def restore_brightness():
    try:
        subprocess.run(
            ["/usr/bin/brightnessctl", "--class=backlight", "set", "100%"],
            check=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as error:
        log("Cannot restore brightness: " + str(error))


def stop_dimmer():
    global child
    if child is not None:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        child = None


def apply_settings(settings):
    global child
    stop_dimmer()
    restore_brightness()

    brightness, timeout = settings
    if timeout == 0:
        return

    # Keep at least one hardware brightness step so the screen stays recoverable.
    dim_command = "/usr/bin/brightnessctl --class=backlight --min-value=1 set {}%".format(brightness)
    child = subprocess.Popen([
        "/usr/bin/swayidle", "-w",
        "timeout", str(timeout), dim_command,
        "resume", "/usr/bin/brightnessctl --class=backlight set 100%",
    ])


def terminate(signum, frame):
    raise SystemExit(0)


signal.signal(signal.SIGTERM, terminate)
signal.signal(signal.SIGINT, terminate)

# HDMI monitors generally expose no backlight here. Never fall back to Pi LEDs.
if not BACKLIGHTS.exists() or not any(BACKLIGHTS.iterdir()):
    log('No backlight device found; screen dimming is unavailable.')
    sys.exit(0)

try:
    active_settings = read_settings() or DEFAULTS
    apply_settings(active_settings)

    while True:
        time.sleep(1)

        if child is not None and child.poll() is not None:
            raise RuntimeError(
                "swayidle exited with status {}".format(child.returncode)
            )

        new_settings = read_settings()
        if new_settings is not None and new_settings != active_settings:
            apply_settings(new_settings)
            active_settings = new_settings
except (OSError, RuntimeError) as error:
    log(str(error))
    sys.exit(1)
finally:
    stop_dimmer()
    restore_brightness()
