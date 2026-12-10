# OS Config

Multi-location OS management for localhost, remote SSH, and ARM images/SD cards.

## Setup

### Linux Host Packages

For the full image/SD-card preparation workflow on Ubuntu 26.04 or Debian 13
(Trixie), install these packages on the **Linux preparation computer**:

```bash
sudo apt-get update
sudo apt-get install \
  python3 python3-venv ca-certificates \
  sudo bash coreutils mawk sed ncurses-bin \
  util-linux mount udev procps \
  binutils parted e2fsprogs rsync lsof \
  qemu-user qemu-user-binfmt
```

Many of the basic system utilities will already be installed.

| Packages | Used for |
|---|---|
| `python3`, `python3-venv`, `ca-certificates` | Run the installer, create its Python environment, and download dependencies over HTTPS |
| `sudo`, `bash`, `coreutils`, `mawk`, `sed` | Run privileged commands and the image mount/unmount scripts; provide file utilities and `chroot` |
| `ncurses-bin` | Provide `tput` for the interactive terminal menu |
| `util-linux`, `mount`, `udev` | Attach images as loop devices, inspect and mount partitions, and wait for device changes |
| `parted`, `e2fsprogs` | Create/resize partitions and create, check, or resize ext4 filesystems |
| `rsync` | Copy existing files into new partitions while preserving ownership and permissions |
| `lsof`, `procps` | Find and stop processes holding mounts open during forced cleanup |
| `binutils` | Provide `readelf` to identify the target architecture and check the QEMU executable |
| `qemu-user`, `qemu-user-binfmt` | Execute ARM programs from the Pi image, including programs launched by other ARM programs |

QEMU runs the image's existing ARM binaries; **no ARM cross-compiler is needed**.
On these releases, `qemu-user` provides static executables named `qemu-aarch64`
(64-bit ARM) and `qemu-arm` (32-bit ARM); see the
[Ubuntu package file list](https://packages.ubuntu.com/resolute-updates/amd64/qemu-user/filelist).
On older Debian/Ubuntu releases, use `qemu-user-static` in place of the two QEMU
packages above. The installer accepts both naming conventions and requires a
statically linked executable.

These are host dependencies. The YAML `packages.apt` settings install packages
into the selected target OS, so they do not replace this host setup when working
on an image or SD card.

Optional host packages:

- `wget` and `xz-utils`: download and extract PiOS `.img.xz` files; also used by
  the integration test setup helper's download option.
- `dosfstools`: create the FAT boot partition when the integration test setup
  helper builds a minimal test image. Not needed to mount an existing PiOS image.
- `f2fs-tools`: create partitions configured with `fs: f2fs`. The default ext4
  layout does not need this package; the final partition must remain ext4 for
  deployment expansion.

Install only the optional packages you intend to use, for example:

```bash
sudo apt-get install wget xz-utils dosfstools
```

### Python Environment

Create a virtual environment and install the Python dependencies:

```bash
python3 -m venv env
source env/bin/activate
python -m pip install -r requirements.txt
```

Run the installer from this environment as your normal user with sudo privileges;
it requests sudo authentication when needed.
For SSH targets, the password entered when connecting is also used for remote
sudo. Enter the account password even when using an SSH key if sudo requires it.

## Operations

Choose operations individually or run a named recipe (an orchestration). Operation
settings control how a selected operation runs; settings alone do not select it.
More operations can be added via plugins.

### Core Operations

| Module | Operation names used in recipes | Purpose |
|---|---|---|
| `hostname` | `hostname`, `username`, `password` | Hostname and existing user account |
| `region` | `timezone`, `locale` | Regional settings |
| `network` | `ssh`, `wifi` | Remote access and wireless networking |
| `serialport` | `hardware_uart`, `bluetooth_mapping`, `serial_console` | Serial ports and Bluetooth mapping |
| `hardware` | `spi`, `i2c`, `power_toggle`, `udev`, `custom_config` | Hardware interfaces, rules, and boot settings |
| `rtc` | `rtc` | External real-time clock and Chrony |
| `packages` | `apt`, `pip` | OS and Python packages |
| `custom_files` | `files` | Configuration files and scripts |
| `splashscreen` | `splashscreen` | Custom boot image |
| `kiosk` | `kiosk`, `screendimmer` | Browser display and screen dimming |
| `readonly` | `readonly` | Read-only filesystem setup |
| `mount_usb` | `Mount USB Service` | Automatic USB-drive mounting |
| `core` | `partition` | Image expansion and partition layout |
| `deployment` | `finalize` | Remove the deployment hold marker from an image, SD card, or running Pi |

Most modules use a settings section with the same name. The partition operation
is an exception: use `core: [partition]` in a recipe, but `partition:` for settings.

## Configuration

Start with [core/config.yaml](core/config.yaml) for basic headless PiOS setup. Its
`basic_pi` recipe sets the hostname, changes the existing user's password, sets
the timezone/locale, enables SSH, installs basic utilities, and applies any
configured custom files. The defaults use US English and America/Chicago.
When PiOS initial user setup is still pending, the password operation also runs
PiOS's user-configuration helper to enable the login shell and clear the setup
wizard and SSH warning. The account can keep the name `pi`. Later password
changes leave the account's shell and boot settings alone.
Separate built-in recipes cover the remaining core operations, including
partitioning, hardware, display, and read-only setup. They are available even
without a root `config.yaml`; only the recipe selected in `install.py` runs.

[config_example.yaml](config_example.yaml) documents every core operation and its
settings, with optional recipes for hardware, display, and other features. Copy
it to root `config.yaml` and edit it for your Pi. The example itself is not loaded
automatically. Lines starting with `#` are YAML comments.

The loader reads root `config.yaml` and files named `config.yaml` beneath `core/`
and `plugins/`. Deeper files load first, then shallower files override matching
settings; root `config.yaml` has highest priority. This is currently based on
directory depth, not a separate core-versus-plugin priority rule.

The example describes the current interfaces. Partitioning is optional and is not in `basic_pi`.

The account password prompt accepts Enter to keep the existing password. New
passwords require confirmation. PiOS accounts still awaiting initial user setup
require a new password before login is enabled.

Select the `wifi` orchestration to configure wireless networking. For PiOS Trixie
images and SD cards, it saves a NetworkManager connection, sets the Wi-Fi country,
and enables the saved radio state. The Pi connects automatically when it boots;
no separate first-boot setup script or Raspberry Pi Imager customization is needed.
This uses the target OS's `nmcli --offline`, which does not contact a running
NetworkManager service. See the [NetworkManager offline command documentation](https://networkmanager.dev/docs/api/latest/nmcli.html).

Set `network.wifi_country` and `network.wifi_ssid` in YAML, or enter the SSID when
prompted. On images, the saved os-config Wi-Fi profile supplies the SSID default.
An omitted or empty `wifi_password` prompts securely; use `null` for an
open network, or leave the password prompt empty. Password-protected connections
use WPA Personal. The saved credentials are in
`/etc/NetworkManager/system-connections/os-config-wifi.nmconnection`, readable only
by root. Rerunning `wifi` replaces that profile. On a running Pi, `wifi` applies
the connection immediately through `raspi-config`.

### Finalizing a Prepared Image

The built-in `finalize_readonly` recipe runs only `deployment.finalize`. Select it
in `install.py` against the captured image after the preparation boots finish.
It also works on a mounted SD card or a running Pi, locally or over SSH.
It removes `/etc/os-config/hold-deployment` from the target. If the marker is
absent, it prints that fact and makes no change. Removing the marker does not
execute any startup scripts immediately.

Partition and read-only setup create this marker with explanatory text:

```text
Deployment is on hold while this image is being prepared.

While this file exists, postpone final filesystem expansion
and read-only activation. Other preparation scripts may run.

After preparation, shut down the Pi and capture the image.
Run install.py against the captured image and select
finalize_readonly to remove this file.

Only this file's presence matters; its contents are explanatory.
```

The read-only startup service skips activation while the marker exists.
Both partition and read-only setup remove the standalone `resize` token from
the target's `cmdline.txt`, disabling [PiOS Trixie's automatic partition
expansion](https://github.com/RPi-Distro/raspberrypi-sys-mods/blob/pios/trixie/initramfs-tools/scripts/local-premount/resize_early).
Other boot arguments are preserved, and the original file is backed up as
`cmdline.txt.bck`. Finalization does not restore PiOS's root-partition expansion.

Run the `partitions` recipe before preparation boots even if keeping the stock
layout: empty partition lists still perform this preparation. New partitions
require a positive `size_mb`; a resize entry with `size_mb: 0` leaves the existing
partition unchanged during preparation on both images and SD cards. Positive
resize amounts still add the requested preparation space. To grow to a total size
instead, use `target_size_mb: 5000` for a 5 GB partition (decimal MB), without a
`size_mb` entry. Shrinking is not supported. Resize root on a fresh image before
creating `/home` and `/data`; existing later partitions cannot be moved by this
operation. Image capacity is calculated automatically from the existing partition
table, requested resizes, and new partitions, including alignment gaps. Existing
unused space is reused; an image that is already large enough is left at its
current size. SD cards are checked for sufficient capacity before changes begin.
The old `image_expand_mb` setting is no longer used.

All partition sizes in YAML use decimal MB (1 MB = 1,000,000 bytes). New partitions
start on 1 MiB boundaries and sizes are rounded up to whole sectors. Repeating
`target_size_mb` requests and existing partition definitions does not grow the
image again. A positive `size_mb` in a resize entry still requests additional
space on each run.

When creating a separate `/home`, set `copy_source: /home` to preserve the
existing user files. Setup copies those files before mounting the new partition
at `/home`, so subsequent operations edit the new partition. The image/card
manager also mounts `/home` and `/data` from the target's fstab when reopening
the target. Labels and UUIDs are resolved within that image/card, not globally
across other attached disks. The original source directory remains underneath
the new mount; setup does not delete it.

Partition mounting and copying run on the host, using `mount`, `findmnt`,
`lsblk`, and `rsync`. Install `rsync` on the preparation computer when using
`copy_source`. These commands use the host's existing device information and
keep the current minimal chroot profile; they need no additional `/proc`,
`/sys`, or `/run` binds. Mock tests cover copying followed by later edits,
reopening, device selection, resizing, and unmount failures. Actual image/SD
mounting and the complete Pi boot sequence still need integration testing.

After partition creation, setup selects the final partition in the supported
`/`, `/home`, `/data` order and installs `os-config-expand.service`. The final
partition must use ext4. On the next boot after finalization, the service finds
the running Pi's root disk, grows the selected partition with
[growpart](https://manpages.debian.org/trixie/cloud-guest-utils/growpart.1.en.html),
then grows its filesystem with
[resize2fs](https://man7.org/linux/man-pages/man8/resize2fs.8.html). Earlier
partitions keep their preparation sizes. The service disables itself after
success, without requesting another reboot.

Read-only activation waits for expansion and stops if expansion failed. Both
services honor the hold marker. Splash installation remains available during
preparation. These services are enabled under `multi-user.target`, so their
normal boot dependencies do not conflict with an earlier startup target.

After finalization, the deployment boot finishes expansion and splash setup,
saves the read-only settings for `/` and `/boot/firmware`, and automatically
reboots once. That restart mounts both filesystems read-only from startup;
`/home` and `/data` remain writable. The read-only service disables itself
before requesting the restart, so subsequent boots do not repeat it.

The `sudo rw` and `sudo ro` commands change root and the mounted boot partition
for the current session. They report mount failures and stop on an error. A
running process with a file open for writing on root can prevent `sudo ro`
from switching root back to read-only.

Read-only preparation disables Trixie's `rpi-swap` by writing
`/etc/rpi/swap.conf.d/99-os-config-readonly.conf` with `[Main]` and
`Mechanism=none`. This disables both zram swap and its `/var/swap` disk backing
file on the next boot. An active backing file can keep root busy even when
`lsof` shows no process writing to it. The operation also retains removal of
the older `dphys-swapfile` package. No additional YAML setting is needed.
See the [rpi-swap configuration documentation](https://github.com/raspberrypi/rpi-swap/blob/main/man/man5/swap.conf.5).

Preparation installs `cloud-guest-utils` and `e2fsprogs` using the existing
package manager and minimal chroot profile. Package installation needs working
QEMU/network access, but expansion itself executes only on the Pi. During package
downloads, the image manager temporarily copies the host's DNS settings into the
image and restores its original resolver file or symlink afterward. Read-only
setup on Trixie links `/etc/resolv.conf` to `/run/NetworkManager/resolv.conf`, which
NetworkManager supplies at boot (see its
[DNS configuration documentation](https://www.networkmanager.dev/docs/api/latest/NetworkManager.conf.html)). No additional
runtime mounts are introduced. Mock tests cover target selection, command
ordering, and failures. An optional integration test uses `systemd-analyze` to
check the service dependency graph; that check has not yet run successfully in
the development sandbox. The complete preparation/capture/deployment sequence still needs Pi hardware
testing, including root-only, separate-home, and separate-data layouts.

### Configuration Format

Example `config.yaml`:

```yaml
# Root config.yaml
serialport:
    baudrate: 115200

network:
    wifi_ssid: "MyHomeNetwork"
```

If a required key is missing or an empty string for a selected operation, the
script prompts for it at runtime. Optional settings use the operation's defaults.

```yaml
network:
    wifi_ssid: "MyHomeNetwork"
    # wifi_password omitted -> prompted when network operation runs
```

### Advanced Configuration

*   **Overriding a List:** Lists are replaced, not merged. Redefining a list in a higher-priority file will completely overwrite the deeper one.
    ```yaml
    # If core/config.yaml has packages.apt: [vim, git]:

    # Root config.yaml:
    packages:
      apt:
        - nano
        - curl
    # Result: packages.apt = [nano, curl]
    ```

*   **Empty Lists and Mappings:** `[]` replaces an inherited list with an empty
    list. `{}` merges into an inherited mapping, so it does not clear that mapping.
*   **Null Values:** `null` loads as Python `None`. It does not request a prompt
    and may be rejected for required settings. Omit a required key or use `""`
    when you want a prompt instead.

### Overriding Keys

To override a value from a lower-precedence config file, simply define the key in your higher-precedence `config.yaml`.

**Original (core/config.yaml):**
```yaml
network:
    wifi_ssid: "DefaultSSID"
```

**Override (root config.yaml):**
```yaml
network:
    wifi_ssid: "MyHomeNetwork"
    wifi_password: "" # Prompt instead of using an inherited password.
```

Result: the SSID is "MyHomeNetwork", and the Wi-Fi operation prompts for a password.

### Packages and Custom Files

Use `packages.apt` for OS programs and `packages.pip` for global Python packages.
Use `custom_files.files` to copy your own individual text files from the installer
computer or write inline YAML content to target files. Sources may be inside this
repository or anywhere else on that computer; see [custom files](core/custom_files.md).

For example, install `cdargs` through apt, then append its Bash integration and
your aliases to `/home/pi/.bashrc` using `action: append`. The complete example
demonstrates this and Screen configuration while preserving existing content.
Append skips a complete text block that is already present. Without an `action`,
custom files replace whole files, as does explicit `action: replace`.

`plugins/bash_util/bash_util.py` holds the legacy Bash helpers for later plugin
migration. They use the manager API, but still need registered operations, YAML
settings, target home paths, and the missing alias/bookmark source files. The
current examples use `packages` and `custom_files` for Bash customization.

`plugins/scale/scale.py` holds the original Fabric script for later migration.
It still depends on Fabric and the obsolete `lib.fsutils` helper. Neither legacy
script is registered or imported by operation discovery; moving them does not
add operations to the installer menu.

## Cross-Module Orchestration CLI

Use the project-level orchestration runner:

```bash
python install.py
```

This CLI:
- Loads merged config from `core/**/config.yaml`, `plugins/**/config.yaml`, and root `config.yaml`
- Dynamically discovers available operations from `OperationBase` subclasses under `core` and `plugins`
- Selects the target first: local, SSH, image file, or SD card
- Lists orchestration names in merged configuration order
- Provides a `custom (manual operation selection)` option to select multiple operations interactively
- Runs two phases: gather all required configs first, then execute all selected operations
- Returns to the recipe menu after each successful run, keeping the same target open until Exit

Recipes with the same name merge across config files. A different name adds a
menu entry, even if it selects the same operations. For example, a root recipe
named `create_partitions` appears alongside the built-in `partitions` recipe;
both use the merged `partition:` settings.

An orchestration is a named, ordered recipe. Only the selected recipe runs.
Recipes in the complete example collectively cover all core operations; they
are not automatically chained together. Add their module entries to one recipe
to combine them, with partition work first and read-only setup last.

Custom selection behavior:
- In custom multi-select mode, press Enter with no selected operations to return to the main menu.

Discovery notes:
- New operation classes are discovered automatically if they subclass `OperationBase` and support no-arg construction.
- Duplicate operation keys (`moduleName.name`) are rejected at startup with a clear error.

### Orchestration YAML Shapes

Preferred shape:

```yaml
orchestrations:
    genSetup:
        hostname: [hostname, username]
        region: [timezone]
```

Shorthand shape (also supported):

```yaml
genSetup:
    - hostname:
            - hostname
            - username
    - region:
            - timezone
```

Validation rules:
- If `orchestrations` exists, it must be a mapping.
- Each module entry in an explicit orchestration must map to a non-empty string or non-empty list of strings.
- Invalid explicit orchestration entries fail fast with a `ValueError` that includes orchestration/module context.
