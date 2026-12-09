# OS Config

Multi-location OS management for localhost, remote SSH, and ARM images/SD cards.

## Setup

Create a virtual environment and install dependencies:

```bash
python3 -m venv env
source env/bin/activate
pip install -r requirements.txt
```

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
| `deployment` | `finalize` | Remove the deployment hold marker from a prepared image |

Most modules use a settings section with the same name. The partition operation
is an exception: use `core: [partition]` in a recipe, but `partition:` for settings.

## Configuration

Start with [core/config.yaml](core/config.yaml) for basic headless PiOS setup. Its
`basic_pi` recipe sets the hostname, changes the existing user's password, sets
the timezone/locale, enables SSH, installs basic utilities, and applies any
configured custom files. The defaults use US English and America/Chicago.

[config_example.yaml](config_example.yaml) documents every core operation and its
settings, with optional recipes for hardware, display, and other features. Copy
it to root `config.yaml` and edit it for your Pi. The example itself is not loaded
automatically. Lines starting with `#` are YAML comments.

The loader reads root `config.yaml` and files named `config.yaml` beneath `core/`
and `plugins/`. Deeper files load first, then shallower files override matching
settings; root `config.yaml` has highest priority. This is currently based on
directory depth, not a separate core-versus-plugin priority rule.

The example describes the current interfaces. Offline Wi-Fi provisioning for
current PiOS still needs updating. Partitioning is optional and is not in `basic_pi`.

### Finalizing a Prepared Image

The built-in `finalize_image` recipe runs only `deployment.finalize`. Select it
in `install.py` against the captured image after the preparation boots finish.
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
finalize_image to remove this file.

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
resize amounts still add the requested preparation space.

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

Preparation installs `cloud-guest-utils` and `e2fsprogs` using the existing
package manager and minimal chroot profile. Package installation needs working
QEMU/network access, but expansion itself executes only on the Pi. No additional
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

For example, install `cdargs` through apt, then configure its Bash integration and
your aliases through `/home/pi/.bash_aliases`. The complete example demonstrates
this and Screen configuration without changing `.bashrc`. Custom files replace
whole files; they do not append to or merge existing shell configuration.

`core/bash_util/bash_util.py` is legacy migration code adapted to the manager API,
but it is not registered as an operation and does not read the old `bash_util`
settings. The old `install` and `bash_util` YAML sections have been replaced in
the examples by `packages`, `custom_files`, and explicit recipe entries.

## Cross-Module Orchestration CLI

Use the project-level orchestration runner:

```bash
python install.py
```

This CLI:
- Loads merged config from `core/**/config.yaml`, `plugins/**/config.yaml`, and root `config.yaml`
- Dynamically discovers available operations from `OperationBase` subclasses under `core` and `plugins`
- Lists orchestration names defined in config
- Provides a `custom (manual operation selection)` option to select multiple operations interactively
- Runs two phases: gather all required configs first, then execute all selected operations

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
