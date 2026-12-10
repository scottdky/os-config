# Custom Files Module

The `custom_files.files` operation writes individual configuration files and
scripts to the selected target. Each entry either copies a file from the computer
running the installer (`local_source`) or writes text supplied in YAML (`content`).

The source can be a user-supplied file anywhere on that computer, including a file
in this repository's resources. There is no separate concept of a "core file" in
this operation. It does not create Python environments or install packages; use
the package operations for package installation.

## Usage & Properties

List the files under `custom_files.files`, then select `custom_files: [files]` in
an orchestration. Settings alone do not execute the operation.

```yaml
custom_files:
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
    - target: /home/pi/.bashrc
      action: append
      content: |
        alias ll='ls -alF'
        if [ -r /usr/share/doc/cdargs/examples/cdargs-bash.sh ]; then
          . /usr/share/doc/cdargs/examples/cdargs-bash.sh
        fi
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
- `target`: (Required String) The absolute destination path on the target, whether
  it is an image, an SD card, a local Pi, or a Pi reached over SSH.
- `action`: (Optional String) `replace` (default) overwrites the file when its
  contents differ. `append` adds the supplied text as a complete block, unless
  that exact block is already present. Both actions support `content` and `local_source`.
- `content`: (Optional String) Multi-line string literal representing the file contents.
- `local_source`: (Optional String) A source file on the **installer computer**.
  Prefer an absolute path. Relative paths use the installer's working directory,
  not the YAML file's directory. Provide `content` OR `local_source`, not both.
- `mode`: (Optional String) File permissions in quoted octal form, such as `"0644"`
  for a readable configuration file or `"0755"` for an executable script. Quote
  the value so YAML does not interpret it as a number. Permissions are checked
  even when content has not changed. Without `mode`, copying determines permissions;
  newly written inline files can be readable only by root on local/image targets.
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

The operation uses the shared manager's `append()` helper. For a single line,
that helper also uncomments an existing matching line. Multiline blocks are
checked intact; their individual lines are never uncommented or omitted.

There is no merge, directory-tree copy, or configurable ownership option.
The content comparison assumes text files, so binary-file updates are not
currently supported reliably. On local/SSH targets, create destination parent
directories beforehand or choose a directory that already exists.

Permission checks use the target's `stat` and `chmod` commands through its manager.
On images, these use the existing chroot/QEMU setup; no additional runtime mounts,
network access, or running services are needed.

For shell customization, append aliases and the command that sources cdargs' Bash
helper to `.bashrc`. [config_example.yaml](../config_example.yaml) includes this
setup, Screen settings, and a mapping for a user-supplied cdargs bookmark file. Run `packages.apt` before
`custom_files.files` in the recipe when the configuration needs those packages.
