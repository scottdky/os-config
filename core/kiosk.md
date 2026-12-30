# Kiosk Webserver Implementation Guide

When using the `kiosk` operation, the system is configured to launch a Wayland-based Chromium browser on boot in a restricted UI environment via `cage`. For the browser to have local content to display, a corresponding local webserver is expected to be provisioned.

## Decoupled Architecture

The kiosk setup operates independently of the webserver. When the interface (`kiosk.service`) boots, it initially displays a local HTML loading screen (`loading.html`) rather than pointing directly to `http://localhost`.

This loading screen polls `http://localhost` until the server responds, then redirects to the web application. The request uses `no-cors` because the loading page is a local file. It detects reachability, not application health: any HTTP response, including an error page, triggers navigation. Connection failures leave the loading screen in place and retry.

### Customizing the Loading Screen

You can configure the style of the `loading.html` page using the `kiosk` properties in your `config.yaml`:

```yaml
kiosk:
  # user: pi  # Optional override of target.user.
  loading_style: "spinner" # Options: black, spinner, text
  loading_text: "System Starting..." # Only used if loading_style is 'text'
```

If these keys are missing, the interactive installer will prompt you to select your preferred loading style.

Kiosk and screen dimmer inherit `target.user`. Set it to an existing account name,
or leave it null to select an account from the image. The operation reads that
account's UID, primary GID, and home directory from the image. Scripts and the
loading page are installed under its `~/bin/scripts`; the system service remains
root-owned. The rendered service uses the selected username and `/run/user/<UID>`,
and the startup script uses the selected home. No desktop UID is copied into the image.
Screen dimmer adds the same account to `video` only when membership is missing.

The installer supplies a transparent cursor theme used only by `kiosk.service`.
It hides the pointer, including when a maintenance mouse is connected. The small
bundled Xcursor asset needs no X11 server or cursor-hiding background process.
Cursor hiding still needs verification on the target Cage/Chromium installation.

## Screen dimmer settings

`kiosk.screendimmer` installs `startdimmer.py` under the selected user's
`~/bin/scripts`, and seeds `~/.config/kiosk/dimmer.json` from
`core/resources/dimmer.json`. The JSON file belongs to that user with mode `0644`.
Reinstallation preserves existing settings while repairing ownership and mode.

The defaults are `brightness_percent: 15` and `timeout_seconds: 300`. The Python
script checks the JSON every second and restarts its `swayidle` process when the
settings change. A timeout of zero disables dimming and restores full brightness.
Invalid settings retain the previous values; startup uses defaults if necessary.
The app should save valid JSON atomically and use its ro/rw handling when changing
this file on a read-only root filesystem.

The kiosk launcher starts the Python script in the background. If `swayidle`
exits unexpectedly, the script logs the failure and exits; restart kiosk to start
the dimmer again. Brightness commands select only the `backlight` device class,
never the Pi's LEDs. With no backlight device, the script logs a message and exits
without changing brightness. HDMI dimming is not implemented by this method.
Test idle dimming and touch wake-up with the Raspberry Pi 7-inch DSI display;
testing so far used HDMI and therefore did not validate DSI backlight control.

## Implementing the Webserver Plugin

A future plugin must provision the actual webserver codebase, manage its dependencies, and configure its own systemd service. The `kiosk` operation no longer manages a shared `webserver.service`.

### 1. The Webserver Service

Your plugin should create and install its own unique systemd unit (e.g., `my-web-app.service`) that runs early in the boot process. You do not need to link it functionally to `kiosk.service` because Chromium will patiently wait on the local loading screen until your service comes online.

### 2. Execution Context & Constraints

- **User Context**: Configure the webserver service to run as its intended target account and install its files with that account's ownership. The shared manager helpers resolve account details on the target.
- **Port 80 Constraint**: By default, the Kiosk UI redirects to `http://localhost:80`. An unprivileged webserver account needs a way to serve that port. Options include:
  1. **Nginx Reverse Proxy**: Install `nginx` to listen on port 80 and forward requests to your webserver's unprivileged port (e.g., `8080`).
  2. **Port Forwarding**: Add an `iptables` rule to route port `80` traffic to port `8080`.
  3. **Capability Binding**: Use `setcap 'cap_net_bind_service=+ep'` on the webserver binary (like node or python) so it can bind port 80 natively.
