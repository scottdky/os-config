# Custom Files Module

The `custom_files.files` operation writes individual configuration files and
scripts to the selected target. Each entry either copies a file from the computer
running the installer (`local_source`) or writes text supplied in YAML (`content`).

The source can be a user-supplied file anywhere on that computer, including a file
in this repository's resources. There is no separate concept of a "core file" in
this operation. It does not create Python environments or install packages; use
the package operations for package installation.

## Named file operations

For separate, selectable file lists, put them under `<section>.file_operations`.
Core creates an operation for each name. A bundle can consist entirely of
configuration and resources: it does not need a Python file or `__init__.py`.

For example, `site_tools` is a fictional bundle supplying a site configuration
file and shell shortcuts. It could have this layout:

```text
plugins/site_tools/
  resources/
    config.yaml
    site.conf
```

Its `resources/config.yaml` could contain:

```yaml
packages:
  apt: [screen]

site_tools:
  # user: pi  # Otherwise inherit target.user or discover the target account.
  file_operations:
    settings:
      - target: "~/.config/site.conf"
        local_source: resources/site.conf
        mode: "0644"
    shortcuts:
      - target: "~/.bashrc"
        action: block
        block_id: site.shortcuts
        content: |
          alias gst='git status'

orchestrations:
  install_site_tools:
    packages: [apt]
    site_tools: [settings, shortcuts]
  update_shortcuts:
    site_tools: [shortcuts]
```

The `update_shortcuts` recipe processes only that file list. It does not run
`settings`, `custom_files.files`, or package installation. Selecting a bundle's
operation makes that bundle's package requirements eligible when the recipe
also includes the corresponding `packages` operation. Unselected bundles do
not contribute packages.

Root `config.yaml` can override a named list or add a new operation under the
same section's `file_operations`. Mappings merge; each file list is replaced
as a whole. An empty list disables that operation's work without removing its
files or existing managed blocks. Names are available in the installer menu on
the next session. Python-operation names, including `custom_files.files`, cannot
be redeclared as named file operations.

The first config declaring a section's `file_operations` establishes its source
directory and package owner. Later configurations can change values or add
operations without changing that association. In the example, relative sources
always start at `plugins/site_tools/`, even for lists overridden or added in root
YAML. If a section is first declared in core or root YAML, relative sources use
that config file's directory and there is no plugin package contribution.
Use separate section names for bundles that should contribute packages
independently. A section name need not match its bundle directory name.

Each file entry supports all properties below. Account precedence is the entry's
`user`, then `<section>.user`, then `target.user`. Source and target paths have
separate meanings: `local_source` is on the installer computer; `target` and
`~/` refer to the selected target computer or mounted image.

## Usage & Properties

List the files under `custom_files.files`, then select `custom_files: [files]` in
an orchestration. Settings alone do not execute the operation.

```yaml
target:
  user: pi  # Account on the target; no UID/GID needs to be configured.

custom_files:
  # user: another_user  # Optional override; an individual file can override it too.
  files:
    # Example 1: Basic Inline Content (Usually configs/INI)
    - target: /etc/my-custom-config.conf
      content: |-
        [Settings]
        Mode=Dark
        Timeout=60
      executable: false
      mode: "0644"

    # Example 2: Copy your own script from the installer computer.
    - target: /usr/local/bin/site-startup
      local_source: /absolute/path/to/site-startup.sh
      executable: true
      mode: "0755"

    # Example 3: Append shell setup, preserving the existing .bashrc.
    - target: "~/.bashrc"
      action: append
      content: |
        alias ll='ls -alF'
        if [ -r /usr/share/doc/cdargs/examples/cdargs-bash.sh ]; then
          . /usr/share/doc/cdargs/examples/cdargs-bash.sh
        fi
      mode: "0644"

    # A root-owned file inside the selected account's home.
    - target: "~/.config/site/managed.conf"
      owner: root
      content: "managed=true\n"
      mode: "0644"

    # Example 4: Full systemd automatic bootstrap
    - target: /etc/systemd/system/my-service.service
      content: |-
        [Unit]
        Description=My Custom Service

        [Service]
        ExecStart=/usr/local/bin/site-startup
        Restart=always

        [Install]
        WantedBy=multi-user.target
      enable_service: true
      mode: "0644"

orchestrations:
  site_files:
    custom_files: [files]
```

### Supported Keys:
- `target`: (Required String) An absolute destination path or a `~/` path in the
  selected account's home on the target. `~otheruser` and `..` are not supported.
- `user`: (Optional String) Account used to expand `~/` and determine default
  ownership within that home. Overrides `custom_files.user`, which overrides
  `target.user`. Missing settings inherit; explicit `null` selects automatic
  account discovery. An `owner` override does not change this account or path.
- `owner`: (Optional String) Target username to own this file. When supplied,
  its primary group is also used unless `group` overrides it. With no override,
  files inside the selected account's home belong to that account. Other existing
  files preserve their owner/group; new files default to root ownership.
- `group`: (Optional String) Target group name overriding the default group.
- `action`: (Optional String) `replace` (default) overwrites the file when its
  contents differ. `append` adds the supplied text as a complete block, unless
  that exact block is already present. `block` inserts or updates a marked block,
  preserving surrounding text. All actions support `content` and `local_source`.
- `block_id`: (Required for `action: block`, otherwise omit) Stable identifier
  using letters, digits, dots, underscores or hyphens. Use a different ID for
  each separately managed block within a file.
- `content`: (Optional String) Multi-line string literal representing the file contents.
- `local_source`: (Optional String) A source file on the **installer computer**.
  For the legacy `custom_files.files` list, relative paths use the installer's
  working directory. Named file operations use the source directory described
  above. Absolute paths work with either form. Provide `content` OR
  `local_source`, not both.
- `mode`: (Optional String) File permissions in quoted octal form, such as `"0644"`
  for a readable configuration file or `"0755"` for an executable script. Quote
  the value so YAML does not interpret it as a number. Permissions are checked
  even when content has not changed. Without `mode`, existing permissions are
  preserved and new files use `0644`, whether copied or supplied as inline text.
- `executable`: (Optional Bool) Add execute permission. With `mode`, add execute
  permission for owner, group, and others to the specified mode.
- `enable_service`: (Optional Bool) When `target` ends with `.service`, ask the
  manager to enable it for boot. This does not start the service immediately or
  explicitly reload the live systemd daemon. Offline managers configure links.

### File Behavior

By default, each entry replaces a complete file. Use `action: append` to preserve
existing content and add a block at the end, creating the file if it is missing.
Append preserves blank lines and repeated lines within the block, and adds a
newline when needed to keep the block on separate lines. Repeating the same
configuration does not append the same block again. Editing the configured block
appends the new version; it does not remove or update an older version.

Use `action: block` when changed text should replace the earlier version:

```yaml
custom_files:
  files:
    - target: "~/.bashrc"
      action: block
      block_id: site.shortcuts
      content: |
        alias gst='git status'
      mode: "0644"
```

This surrounds the content with `# BEGIN os-config:site.shortcuts` and
`# END os-config:site.shortcuts`. Keep the ID unchanged to update the same
block. Content outside the markers is preserved; unchanged content is not
rewritten. Duplicate, incomplete, nested, overlapping, or malformed markers
cause an error before writing that file. These markers require a file format
that accepts hash comments. Removing the YAML entry does not delete the block.
Existing unmarked text is preserved and is not automatically adopted or removed.

The operation shares the text-building logic used by the manager's `append()`
helper. For a single line, it also uncomments an existing matching line. Multiline blocks are
checked intact; their individual lines are never uncommented or omitted.

There is no merge or directory-tree copy. Source files must be UTF-8 text;
binary files are not supported.

Ownership and permissions are checked even when content is unchanged. Parent
directories are created as needed. New directories within the selected home
belong to that account, even for a root-owned file inside it. New ancestors outside
that home belong to root. Existing parent directories retain their metadata.

Account lookup uses the target's `getent`, never the installer's user database.
With no configured user, live targets use their login account; `~/` on an image
prompts for an account. Absolute image paths without a configured user do not
trigger an account prompt and follow the preserve-existing/root-for-new rule.
Use `~/`, configure `user`, or set `owner` explicitly for user files in an image.

Metadata checks use the target's `stat`, `chown`, and `chmod` through its manager.
On images, these use the existing chroot/QEMU setup; no additional runtime mounts,
network access, or running services are needed.

For shell customization, append aliases and the command that sources cdargs' Bash
helper to `.bashrc`. [config_example.yaml](../config_example.yaml) includes this
setup, Screen settings, and a mapping for a user-supplied cdargs bookmark file. Run `packages.apt` before
`custom_files.files` in the recipe when the configuration needs those packages.
