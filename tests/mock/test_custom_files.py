import pytest
import os
import shlex
import stat
import subprocess
from pathlib import Path

from core.custom_files import CustomFilesOperation
from lib.managers.base import CommandResult

def test_custom_files_no_files(mock_manager):
    op = CustomFilesOperation()
    record = op.apply(mock_manager, {"files": []})
    assert record.changed is False

def test_custom_files_create_new(mock_manager, tmp_path):
    # Setup some source file
    source_path = os.path.join(tmp_path, "local_source.txt")
    with open(source_path, "w") as f:
        f.write("local content")

    op = CustomFilesOperation()
    configs = {
        "files": [
            {
                "target": "/etc/custom1.txt",
                "content": "direct content\n"
            },
            {
                "target": "/etc/custom2.txt",
                "local_source": source_path
            }
        ]
    }

    # First apply
    record = op.apply(mock_manager, configs)
    assert record.changed is True

    # Verify content
    assert mock_manager.read_file("/etc/custom1.txt") == "direct content\n"
    assert mock_manager.read_file("/etc/custom2.txt") == "local content"

    # Second apply (idempotency)
    record2 = op.apply(mock_manager, configs)
    assert record2.changed is False

def test_custom_files_executable_and_service(mock_manager):
    op = CustomFilesOperation()
    configs = {
        "files": [
            {
                "target": "/usr/local/bin/test_script",
                "content": "#!/bin/sh\necho hi",
                "executable": True,
            },
            {
                "target": "/etc/systemd/system/test_service.service",
                "content": "[Unit]\nDescription=Test",
                "enable_service": True
            }
        ]
    }
    record = op.apply(mock_manager, configs)
    assert record.changed is True

    # Check that commands were run to chmod and systemd enable
    chmod_run = any(cmd for cmd, _ in mock_manager.run_history if "chmod +x" in cmd and "/usr/local/bin/test_script" in cmd)
    assert chmod_run

    enable_run = any(cmd for cmd, _ in mock_manager.run_history if "systemctl enable" in cmd and "test_service" in cmd)
    assert enable_run


@pytest.mark.parametrize("useSource", [False, True])
@pytest.mark.parametrize("executable, expectedMode", [(False, 0o644), (True, 0o755)])
def test_custom_files_mode_repairs_permissions(mock_manager, monkeypatch, tmp_path, useSource, executable, expectedMode):
    originalRun = mock_manager.run

    def run_with_local_permissions(command, sudo=False):
        result = originalRun(command, sudo=sudo)
        args = shlex.split(command)
        if args[0] in ("stat", "chmod"):
            # Exercise actual permissions only on the mock target's temporary files.
            args[-1] = mock_manager._resolve_path(args[-1])
            completed = subprocess.run(args, capture_output=True, text=True)
            return CommandResult(completed.stdout, completed.stderr, completed.returncode)
        return result

    monkeypatch.setattr(mock_manager, "run", run_with_local_permissions)
    target = "/home/pi/custom aliases"
    content = "alias ll='ls -alF'\n"
    entry = {"target": target, "mode": "0644", "executable": executable}
    if useSource:
        sourcePath = tmp_path / "source.txt"
        sourcePath.write_text(content)
        sourcePath.chmod(0o600)
        entry["local_source"] = str(sourcePath)
    else:
        entry["content"] = content
    configs = {"files": [entry]}
    op = CustomFilesOperation()
    targetPath = Path(mock_manager._resolve_path(target))

    record = op.apply(mock_manager, configs)
    assert record.changed and not record.errors
    assert targetPath.read_text() == content
    assert stat.S_IMODE(targetPath.stat().st_mode) == expectedMode
    chmodCalls = [call for call in mock_manager.run_history if call[0].startswith("chmod ")]

    record = op.apply(mock_manager, configs)
    assert not record.changed and not record.errors
    assert [call for call in mock_manager.run_history if call[0].startswith("chmod ")] == chmodCalls

    # Restore permissions even when file content is already correct.
    targetPath.chmod(0o600)
    record = op.apply(mock_manager, configs)
    assert record.changed and not record.errors
    assert stat.S_IMODE(targetPath.stat().st_mode) == expectedMode


@pytest.mark.parametrize("mode", [644, "0648", "u=rw", "", True])
def test_custom_files_invalid_mode_preserves_existing_file(mock_manager, mode):
    target = "/etc/existing.conf"
    mock_manager.write_file(target, "keep this")
    record = CustomFilesOperation().apply(mock_manager, {
        "files": [{"target": target, "content": "replacement", "mode": mode}]
    })
    assert not record.changed
    assert "quoted octal" in record.errors[0]
    assert mock_manager.read_file(target) == "keep this"


@pytest.mark.parametrize("failedCommand", ["stat -c %a", "chmod 644"])
def test_custom_files_permission_failure_skips_service_enable(mock_manager, failedCommand):
    target = "/etc/systemd/system/site.service"
    content = "[Service]\nExecStart=/usr/bin/true\n"
    mock_manager.write_file(target, content)
    mock_manager.mock_run_results[f"stat -c %a {target}"] = CommandResult("600\n", "", 0)
    mock_manager.mock_run_results[f"{failedCommand} {target}"] = CommandResult("", "Permission denied", 1)
    record = CustomFilesOperation().apply(mock_manager, {
        "files": [{"target": target, "content": content, "mode": "0644", "enable_service": True}]
    })
    assert not record.changed
    assert "Could not set permissions" in record.errors[0]
    assert "Permission denied" in record.errors[0]
    assert not any("systemctl enable" in command for command, _ in mock_manager.run_history)
