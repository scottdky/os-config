#!/usr/bin/env python3
"""Save read-only settings; the first-boot completion service requests the reboot."""

import sys
import subprocess
import os

def enable_ro() -> None:
    for serviceName, description in (
        ('splashscreen_install.service', 'Splashscreen installation'),
        ('os-config-expand.service', 'Filesystem expansion'),
    ):
        serviceResult = subprocess.run(
            ['systemctl', 'is-failed', '--quiet', serviceName], check=False,
        )
        if serviceResult.returncode == 0:
            raise RuntimeError(f'{description} failed; read-only setup stopped.')

    # 1. Update /etc/fstab to 'ro' for root and boot filesystems
    print("Updating /etc/fstab...")
    try:
        with open("/etc/fstab", "r", encoding="utf-8") as f:
            lines = f.readlines()

        changed = False
        out_lines = []
        for line in lines:
            line_str = line.strip()
            if not line_str or line_str.startswith("#"):
                out_lines.append(line)
                continue

            parts = line_str.split()
            if len(parts) >= 4 and parts[1] in ("/", "/boot", "/boot/firmware"):
                opts = [opt for opt in parts[3].split(",") if opt not in ("rw", "defaults")]
                if "ro" not in opts:
                    opts.insert(0, "ro")
                if parts[3] != ",".join(opts):
                    parts[3] = ",".join(opts)
                    line = " ".join(parts) + "\n"
                    changed = True
            out_lines.append(line)

        if changed:
            with open("/etc/fstab", "w", encoding="utf-8") as f:
                f.writelines(out_lines)
    except Exception as e:
        print(f"Error modifying fstab: {e}")
        raise

    # Refresh systemd's generated mount units, including on a retry after a write.
    subprocess.run(['systemctl', 'daemon-reload'], check=True)

    # 2. Append ro and noswap to cmdline.txt
    print("Updating cmdline.txt...")
    for cmd_path in ["/boot/firmware/cmdline.txt", "/boot/cmdline.txt"]:
        if os.path.exists(cmd_path):
            try:
                with open(cmd_path, "r", encoding="utf-8") as f:
                    cmd_contents = f.read().strip()

                cmds = [token for token in cmd_contents.split() if token != "rw"]
                for t in ["fastboot", "noswap", "ro"]:
                    if t not in cmds:
                        cmds.append(t)

                if cmds != cmd_contents.split():
                    with open(cmd_path, "w", encoding="utf-8") as f:
                        f.write(" ".join(cmds) + "\n")
            except Exception as e:
                print(f"Error modifying {cmd_path}: {e}")
                raise

    # 3. Disable this service so it only runs once
    print("Disabling enable-ro-fs.service...")
    subprocess.run(["systemctl", "disable", "enable-ro-fs.service"], check=True)

    print("Read-only boot settings saved.", flush=True)

if __name__ == "__main__":
    enable_ro()
    sys.exit(0)
