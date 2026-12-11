# Packages

The `packages.apt` and `packages.pip` operations install software on the selected
target: local Linux, remote Linux over SSH, or an image/SD card. Apt requires a
Debian-family target. Pip installs into the target's global Python environment
using `pip3 install --break-system-packages`. Install `python3-pip` through apt
first if the target does not already provide it.

## Selecting packages and plugins

Package settings alone do not run anything. An installation recipe selects the
package operations and then the plugin operations that need them.

The examples below use **`example_app`**, a fictional plugin for a small
reporting application. It defines two operations: `install` copies the application
and its initial configuration to the target; `update_config` refreshes only the
application's configuration files. These operations illustrate the configuration
rules and are not included in this repository.

```yaml
# Root config.yaml — assumes the fictional example_app plugin is implemented.
orchestrations:
  install_example_app:
    packages: [apt, pip]
    example_app: [install]
  update_example_app_config:
    example_app: [update_config]
```

`install_example_app` includes the plugin's package contributions because it
selects an `example_app` operation and the package operations.
`update_example_app_config` runs no generic package installation.

For each selected package operation, preparation combines:

1. All core package defaults.
2. Packages from plugins with an operation selected in this run.
3. Root package additions, removals, or replacement.

A plugin on disk or in an unselected recipe contributes nothing. A cancelled
plugin operation contributes nothing unless another operation from that plugin
remains selected. Manual operation selection uses the same rules. A recipe that
only selects `packages` uses core and root requests, without any plugins.

Plugin identity comes from the operation class's Python module:
`plugins.example_app.operations` belongs to the `example_app` directory, even if its
operation's `moduleName` differs. Put its contributions under
`plugins/example_app/config.yaml` (or a nested config in that directory). A shared
`plugins/config.yaml` has no plugin owner and contributes no packages. Concrete
operation classes must be defined under `plugins.<directory>` to be attributed
automatically; importing a core operation alone does not activate a plugin.

Core files contribute first, then selected plugin files in the loader's
alphabetical order, then root. Duplicate requests install once. Source filenames
are retained for error reports. Other configuration sections continue to use
normal recursive mapping merging and list replacement, including inactive
plugins' non-package settings.

## Lists add packages

Core and plugin files use lists. For this example, assume these core defaults
and dependencies for the fictional reporting application:

```yaml
# core/config.yaml
packages:
  apt: [git, curl]
  pip: ["requests>=2"]
```

```yaml
# plugins/example_app/config.yaml
packages:
  apt: [curl, jq, unzip]
  pip: ["requests<3"]
```

```yaml
# Root config.yaml
packages:
  apt: [htop]
```

If an `example_app` operation and both package operations are selected, apt receives
`[git, curl, jq, unzip, htop]`. Pip receives both `requests>=2` and
`requests<3`, in a single command. Without an `example_app` operation, apt receives
`[git, curl, htop]` and pip receives only `requests>=2`.

## Root actions

Only root configuration can use `add`, `remove`, or `replace`.

| Root value for `apt` or `pip` | Effect |
|---|---|
| Omitted, `[]`, or `{}` | Keep inherited requests; add nothing |
| `[package, ...]` | Add these requests |
| `{add: [...], remove: [...]}` | Remove inherited requests by name, then add |
| `{replace: [...]}` | Discard all inherited requests and use this list |
| `{replace: []}` | Request no packages for that package manager |

`add` and `remove` can appear individually or together. `replace` must appear
alone. Unknown actions, non-list action values, `null`, and invalid package
entries are configuration errors. Errors in selected package settings prevent
all recipe operations from executing. Inactive plugins and unselected package
managers are not validated for package planning.

For the core and plugin examples above:

```yaml
packages:
  apt:
    remove: [curl, jq]
    add: [htop]
  pip:
    remove: [requests]
    add: ["requests==2.32.3"]
```

With `example_app` selected, apt receives `[git, unzip, htop]`. Pip receives only
`requests==2.32.3`: the root removal discards both inherited constraints before
adding the new one. Removing an absent name is harmless.

Removal means **do not request installation**. It does not uninstall an existing
package, prevent another package manager from installing the same software, or
block a dependency pulled in by another package. Root is allowed to remove a
package a plugin needs; the root configuration author must keep that plugin's
remaining requirements sufficient.

To preserve an old root list's replacement behavior, change:

```yaml
packages:
  apt: [curl, git]
```

to:

```yaml
packages:
  apt:
    replace: [curl, git]
```

This package-specific change does not alter ordinary lists such as
`custom_files.files` or the operation lists in recipes.

## Apt and pip requirements

Apt accepts package names, optionally qualified with an architecture, such as
`curl` or `libc6:arm64`. Matching and removal use that exact name. CLI flags,
paths, and version pins are not supported in the apt list.

Pip accepts named [PEP 508 requirements](https://packaging.pypa.io/en/stable/requirements.html):

```yaml
packages:
  pip:
    - requests
    - "requests>=2.32,<3"
    - "requests[security]>=2"
    - 'importlib-metadata; python_version < "3.10"'
    - "my-package @ https://example.org/my_package-1.0-py3-none-any.whl"
```

Quote requirements containing YAML punctuation. Pip options (`-r`, `--upgrade`,
`--index-url`, `-e`) and unnamed file/URL entries are not supported in this list.
Names are normalized: `My_Package`, `my.package`, and `my-package` identify the
same project. Exact normalized requirements are deduplicated; different extras,
version constraints, URLs, or markers are retained. A pip `remove` entry must
contain only the project name and removes all its variants.

The installer's `packaging` Python dependency parses and validates these
requirement strings and normalizes their names. It runs in the installer's Python
environment; it does not install packages or choose which versions to install.

All requirements are shell-quoted and sent to **one** target-side pip invocation.
Markers are evaluated on the target, not on the preparation computer. Pip's
[dependency resolver](https://pip.pypa.io/en/stable/topics/dependency-resolution/)
chooses versions satisfying all applicable requests and reports incompatible
constraints. Plugin ordering never silently chooses a winning version.

A package installation error includes the requirement sources and stops the
remaining recipe operations. Put package operations before dependent plugin
operations. Earlier completed operations are not rolled back. A successful pip
command is currently reported as a change even if pip finds everything installed.

## Preparation and execution

The installer loads YAML once per session. Each selected run resolves package
contributions once from those saved source documents after other operations have
gathered their settings. Apt and pip receive final lists; they do not merge YAML.
Different recipes in the same session get independent package plans.

The same behavior applies to the shared Python runner and standalone package
CLI. Direct package `execute`/`gather_config` calls include core and root only;
use the shared runner with selected plugin operations to include their packages.
Low-level `execute_with_config` accepts already resolved lists.

Virtual environments and application-specific Python dependencies belong to a
dedicated installation operation. For example, if `example_app` needs an isolated
Python environment, its `install` operation would create the venv and install
its Python dependencies there, instead of declaring them in `packages.pip`.

Both package operations retain the existing manager `network_access()` context
and current image/chroot runtime profile. No additional runtime mounts are
introduced. Unit and mock tests cover resolution, command quoting, batching,
selection, and failures; actual apt/pip resolution and image/SSH installation
require integration testing against a target.
