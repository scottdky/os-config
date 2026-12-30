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

The loader reads files named `config.yaml` beneath `core/` first, then beneath
`plugins/`, and finally root `config.yaml`. Within core and plugins, relative
file paths are sorted alphabetically, so plugin directories load in alphabetical
order. Later files override earlier values; root `config.yaml` has highest
priority, regardless of directory depth.

For configuration/resource bundles kept outside this repository, point root
`config.yaml` at their directories:

```yaml
plugins:
  myplugin: /absolute/path/to/myplugin
```

Here `myplugin` is a placeholder for your plugin's name, not a supplied plugin.
Replace the name and path with your actual plugin name and directory. This entry
registers that directory so OS Builder can load the plugin's configuration and
optional Python operations.
Each directory is searched recursively for `config.yaml`, including under
`resources/`. Relative directory paths start at the OS builder project directory,
regardless of the current working directory. Explicit locations replace in-tree
configuration for the same plugin name. All plugin configurations merge in
alphabetical plugin-name order, and root values still override them. Root YAML
is read once to locate these directories and its values are merged last.

The mapping loads configurations and resources, including named file operations.
If the bundle contains `<plugin-name>.py` (for example, `myplugin/myplugin.py`),
the registry also imports its concrete `OperationBase` subclasses with no-argument
constructors. Only register trusted plugin directories: Python imports execute
code on the installer computer. Registration does not run recipes or migrate
legacy operations. Relative resource paths retain their bundle directory, and package
requirements still contribute only when that bundle has a selected operation.

Mappings merge recursively. Scalars and ordinary lists replace earlier values,
including the entire `custom_files.files` list. Omitted keys retain inherited
values; `[]` clears an ordinary inherited list and `null` replaces an inherited
value with an explicit null. Operations may reject null when a value is required.
Package lists are the exception: core and selected plugins contribute packages,
and root can add, remove, or replace them. See [package rules](core/packages.md).

The installer reads and merges YAML once at startup. The recipe menu and every
recipe run in that session use the same configuration snapshot. Restart the
installer to pick up edited YAML files. Standalone module CLIs load one snapshot
for their selected operation or `all` run.

Both CLI paths use the same runner: gather and validate selected operations'
settings, resolve any selected package operations, then execute in recipe order.
Only plugins with an operation remaining in the run contribute packages;
cancelled plugin operations do not contribute. Each operation gets an independent
copy of its settings, so prompts or changes to nested lists cannot affect the
snapshot or another operation. Cancelling an individual operation skips that
operation; other preparation errors prevent the entire selected run from
executing.

The example describes the current interfaces. Partitioning is optional and is not in `basic_pi`.

The account password prompt accepts Enter to keep the existing password. New
passwords require confirmation. PiOS accounts still awaiting initial user setup
require a new password before login is enabled.

### Target accounts and file ownership

Set `target.user` to an existing account on the target, for example:

```yaml
target:
  user: pi

kiosk:
  user: display  # Optional override for kiosk and screen dimmer.

custom_files:
  files:
    - target: "~/.config/example/settings.yaml"
      content: "enabled: true\n"
    - target: "~/.config/example/managed.yaml"
      owner: root  # Still inside pi's home; this does not change ~/ to /root.
      content: "managed: true\n"
```

Account-aware operations inherit this shared setting. Their section's `user`
overrides it; custom-file entries can also supply their own `user`. Missing keys
inherit, while explicit `null` chooses automatic account selection: the target's
login account for SSH/local operation, or an account menu for an offline image.
Image account selection is remembered for that manager session, but account IDs
and the home directory are looked up again when needed.

The manager obtains UID, primary GID, and home with `getent passwd` on the target.
It does not use the desktop's account database or assume that UID equals GID.
`target.user` does not create or rename an account. If a recipe renames a user,
put that operation before account-dependent operations and configure the final
name. Account lookup happens during execution, after earlier operations run.

Kiosk, screen dimmer, read-only home/sudoers setup, serial UART group membership,
and custom files use this account handling. Existing account-management settings
under `hostname` retain their own meaning. Read-only setup updates an existing
`/etc/sudoers.d/010_<username>-nopasswd`; it does not rewrite unrelated sudoers rules.

For custom files, `owner` and `group` override ownership without changing the
account used for `~/` expansion. An explicit owner supplies its primary group
unless `group` overrides it. Files within the selected home default to that user;
other existing files keep their ownership, and new system files default to root.
New files default to mode `0644`; existing permissions are preserved unless
`mode` is supplied. Use `mode: "0600"` for private files. Ownership and permissions
are repaired even if content is already correct. See [custom files](core/custom_files.md)
for parent-directory behavior and absolute image paths without a selected account.

Account and metadata commands use the existing minimal chroot/QEMU setup. They
need no additional `/proc`, `/sys`, or `/run` binds and no network access. The
broader runtime mount profile is not needed for these file/account commands;
package installation retains its existing network handling. Mock tests cover
different target IDs, group overrides, nonstandard homes, repeat runs, and command
routing into the image. Real-image validation should check numeric ownership
after installation and kiosk startup after boot, including an account whose UID
is not 1000.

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

### Automatic First Boot

Run the full installation against an image or SD card, then boot the Pi.
There is no separate finalization menu step. The selected setup operations
register their first-boot services and create `/etc/os-config/hold-deployment`.
This file holds Scale and the kiosk, not the setup services.

Plymouth (the splash display software) is installed during the image/SD-card build,
using the builder's network access. On the first boot, the final partition expands,
splash setup selects the theme and rebuilds the boot images, and read-only setup
saves the mount settings. Only selected operations run. These setup tasks require
no internet access or working Wi-Fi connection. The custom splash is available on
the next boot.

During offline Plymouth installation, the builder temporarily sets
`update_initramfs=no` in the target image's `/etc/initramfs-tools/update-initramfs.conf`.
This prevents package setup from rebuilding the boot image using host hardware.
The original file is restored even if package installation fails. No host `/sys`
mount is added; the explicit rebuild runs on the Pi during first boot.

To verify offline completion, boot a fresh prepared card without Ethernet or a
working Wi-Fi connection. It should complete setup, reboot automatically, and
start the local kiosk/application with root read-only. This offline test remains
necessary even if the same sequence has already passed with networking available.

`os-config-first-boot.service` requires the registered tasks to succeed, then
removes the hold file and requests a reboot. A temporary file in `/run` keeps
applications stopped until that reboot. On failure the persistent hold remains;
check the setup service journals, correct the problem, and reboot to retry.
Successful setup services disable themselves but keep their files for diagnostics.

Both partition and read-only setup remove the standalone `resize` token from
the target's `cmdline.txt`, disabling [PiOS Trixie's automatic partition
expansion](https://github.com/RPi-Distro/raspberrypi-sys-mods/blob/pios/trixie/initramfs-tools/scripts/local-premount/resize_early).
Other boot arguments are preserved, and the original file is backed up as
`cmdline.txt.bck`. Our expansion service grows the final partition instead.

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
partition must use ext4. On the first boot, the service finds
the running Pi's root disk, grows the selected partition with
[growpart](https://manpages.debian.org/trixie/cloud-guest-utils/growpart.1.en.html),
then grows its filesystem with
[resize2fs](https://man7.org/linux/man-pages/man8/resize2fs.8.html). Earlier
partitions keep their preparation sizes. The service disables itself after
success, without requesting another reboot.

Read-only activation waits for expansion and splash setup and stops on failure.
These services are enabled under `multi-user.target`, so their
normal boot dependencies do not conflict with an earlier startup target.

The first boot finishes expansion and splash setup,
saves the read-only settings for `/` and `/boot/firmware`, and automatically
reboots once. That restart mounts both filesystems read-only from startup;
`/home` and `/data` remain writable. The read-only service disables itself
before the completion service requests the restart, so subsequent boots do not repeat it.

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

*   **Overriding an Ordinary List:** Redefining a list in a higher-priority file replaces the inherited list. Package lists have separate rules below.
    ```yaml
    # If a lower-priority config defines custom files:

    # Root config.yaml:
    custom_files:
      files: []
    # Result: no custom files are requested.
    ```

*   **Empty Lists and Mappings:** `[]` replaces an ordinary inherited list with an empty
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
Whenever the corresponding package operation runs, its requests combine the
core defaults, the plugins selected in that run, and the root configuration.
Simply placing a plugin on disk or mentioning it in an unselected recipe does
not activate its packages. Include `packages: [apt, pip]` in an installation
recipe, before the plugin operations that need those packages. An update-only
recipe can omit both package operations.

A root list **adds** to inherited packages. To remove requests or replace the
whole set, use explicit actions:

```yaml
# Root config.yaml
packages:
  apt:
    add: [jq, unzip]
    remove: [wget]
  pip:
    remove: [requests]
    add: ["requests>=2.32,<3"]
```

Removal runs before addition and only removes direct installation requests; it
does not uninstall anything or prohibit dependencies. For a complete replacement,
use `apt: {replace: [curl]}`; use `replace: []` to request none. `replace` cannot
be combined with `add` or `remove`. Plain `[]` adds nothing and retains inherited
requests. **Existing root package lists now add rather than replace**; wrap an
old list in `replace:` to preserve its previous behavior.

Pip removals match project names regardless of case, hyphens, underscores, or
dots. Distinct version requirements are passed together in one pip invocation;
pip resolves them on the target and reports incompatible requirements. Package
failures include their configuration sources and stop later recipe operations.
Virtual environments remain the responsibility of dedicated application
installation operations. See [packages](core/packages.md) for worked examples
using a defined fictional plugin and for the supported requirement syntax.

Use `custom_files.files` to copy your own individual text files from the installer
computer or write inline YAML content to target files. Sources may be inside this
repository or anywhere else on that computer; see [custom files](core/custom_files.md).

For example, use `action: append` to add a configuration block to an existing
text file. Append skips a complete text block that is already present. Without
an `action`, custom files replace whole files, as does explicit `action: replace`.
Use `action: block` with a stable `block_id` to update a section of a shared
file in place. See [custom files](core/custom_files.md) for marker behavior.

## Cross-Module Orchestration CLI

Use the project-level orchestration runner:

```bash
python install.py
```

This CLI:
- Loads merged config from `core/**/config.yaml`, `plugins/**/config.yaml`, and root `config.yaml`
- Discovers Python operations under `core` and `plugins`, and named file operations declared in YAML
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

### Sharing Configuration in Python

`run_operations_with_manager()` is the shared runner for the installer and
standalone CLIs. Without a snapshot argument it loads configuration once for
that run. You can also load a snapshot explicitly and pass it to each run:

```python
from core.hostname import HostnameOperation
from core.region import TimezoneOperation
from lib.config import load_config_snapshot
from lib.operations import run_operations_with_manager

def configure_target(mgr):  # mgr is an already-open target manager.
    snapshot = load_config_snapshot()
    return run_operations_with_manager(
        mgr,
        [HostnameOperation(), TimezoneOperation()],
        "basic_setup",
        configSnapshot=snapshot,
    )
```

The runner remains importable from `lib.orchestration` as well.
`snapshot.sources` retains each YAML document's original values, discovery path,
layer (`core`, `plugin`, or `root`), and plugin directory name when applicable.
`snapshot.as_dict()` returns the merged tree, and `snapshot.get_section(name)`
returns one section. All three return independent copies.

`build_operation_registry(snapshot)` uses that same snapshot. It discovers
Python operation classes with no-argument constructors, then calls core's
`configured_file_operations(snapshot)` to register named file lists declared
under `<section>.file_operations`. Duplicate module/operation names are rejected,
including collisions between Python and YAML operations. Registration does not
reload YAML or access the target.

External Python entrypoints are loaded only from bundles registered in root
`plugins` that supplied YAML. Their operations receive the bundle's package owner
automatically. Removing a bundle from a later snapshot removes its operations
from that registry, even if Python previously imported the module.

A configuration-only bundle needs no Python module or `__init__.py`. Its
`config.yaml` can be anywhere below `plugins/<bundle>/` or an external directory
registered in root `plugins`, including `resources/`.
The first config declaring a section's `file_operations` establishes that
section's source directory and package owner. Later overrides and new operation
names added to that section retain both. Relative sources use the bundle
directory; for a section first declared in core or root YAML, they use that
config's directory. See [named file operations](core/custom_files.md#named-file-operations)
for a complete example using a fictional bundle.

`CustomFilesOperation()` still implements `custom_files.files`. The same class
also accepts `moduleName`, `name`, and keyword-only `sourceBase` and `pluginName`
to execute a named file list. There is one file implementation for both forms;
no per-bundle subclass or factory is needed. Each operation gathers settings
from the runner's snapshot before execution.

Direct `operation.execute(mgr)` and `operation.gather_config(mgr)` calls still
work and load fresh YAML. Both accept `configSnapshot=snapshot` to reuse a load.
`execute_with_config(mgr, values)` continues to execute explicitly supplied
settings without loading YAML. Account-aware operations may still prompt for an
image account if no `user` was supplied. The `load_config()` and
`resolve_config_values()` helpers also accept `configSnapshot`; there is no
process-global cache.

Package planning uses the snapshot's original source documents, without reading
or merging YAML again. The runner reads `pluginName` from selected operations,
once prompting is complete. Python operations initialize that attribute from
their class location under `plugins.<directory>`; configured file operations
receive it from their declaring configuration bundle. The runner then
calls `resolve_package_plan` from `lib.package_config` once per run. Both apt and
pip receive copies of the resulting lists and source labels. The snapshot's
generic `as_dict()` and `get_section()` views remain the ordinary merged YAML;
they are not a recipe's final package plan.

Direct package-operation `execute`/`gather_config` calls include core and root
requests only, since they have no selected plugin operations. Use the shared
runner with the full operation list to include plugins. `execute_with_config`
continues to accept explicitly resolved lists. Only generic package operations
set `packageKind` (`apt` or `pip`); their inherited `gather_config` also accepts
the runner's `packagePlan`. Application operations that create venvs do not set it.

An operation that overrides `gather_config` must accept the optional keyword-only
`configSnapshot` argument and pass it through to the configuration helpers.
For example, the partition operation uses
`load_config('partition', configSnapshot=configSnapshot)` because its settings
section differs from its operation module name. Most operations only need to
implement `prompt_missing_values` and `apply`, and inherit snapshot handling.

For a core or plugin operation that manages an account's files, set
`usesTargetUser = True` on the operation class. The inherited `gather_config`
then supplies `configs['user']` from the operation section or `target.user`.
Resolve the account in `apply`, not in the constructor or configuration gathering:

```python
def apply(self, mgr, configs):
    targetUser = mgr.resolve_user(configs.get('user'))
    changed = mgr.ensure_directory(targetUser.home / 'bin', owner=targetUser, mode='0755')
    changed |= mgr.install_file(
        sourceScript, targetUser.home / 'bin' / 'example', owner=targetUser, mode='0755',
    )
    return changed
```

`TargetUser` contains `name`, `uid`, `gid`, and `home` (a `PurePosixPath`). Both
`install_file(source, path, ...)` and `write_managed_file(path, content, ...)`
return whether anything changed and check metadata even when text matches.
They support `owner` (a target username or `TargetUser`), `group` (a target group
name), `mode`, `executable`, `append`, and `blockId`. Pass `blockId` to replace a
managed hash-comment block; it cannot be combined with `append`. Sources must be UTF-8 text. Resolve
`~/` with `mgr.target_path(path, targetUser)` before calling these helpers.

For a root-owned file inside a user's home, pass `owner='root'` and
`parentOwner=targetUser`; newly created home subdirectories still belong to the
user. `ensure_directory` changes metadata on the directory explicitly requested,
but preserves existing ancestor directories and never recursively changes their
contents. `mgr.ensure_user_group(targetUser, 'video')` adds a supplementary group
only if missing. These helpers work through the selected manager on local, SSH,
image, and SD-card targets. The older low-level `put`, `write_file`, and `append`
methods retain their existing transfer behavior; use the managed helpers when
ownership must be controlled.

To execute a program as that account, use the shared manager helper:

```python
targetUser = mgr.resolve_user(configs.get('user'))
result = mgr.run_as_user(targetUser, 'git', 'pull', '--ff-only', cwd='~/bin/myapp')
```

`run_as_user(user, *args, cwd=None, env=None, check=True)` accepts a `TargetUser`
or a target username. Pass the program and its arguments separately; they are
quoted as literal arguments, not interpreted as shell syntax. The helper sets
the target account's `HOME` and a predictable `PATH`. Optional `env` values
override or extend these defaults. Failures raise `CommandExecutionError` unless
`check=False`, which returns the command result for inspection.

The helper uses the concrete manager's existing `run(..., sudo=True)` method.
Root switches accounts with `runuser`, then the program runs as the selected
user. On images and SD cards, this happens inside the existing chroot/QEMU
environment using the target's accounts. No additional runtime mounts are added;
operations needing downloads still use `mgr.network_access()`. Tests mock local,
SSH, image, and SD-card execution; actual commands under QEMU still need target
integration testing. Git-specific environment settings belong to the calling
operation rather than the manager.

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
