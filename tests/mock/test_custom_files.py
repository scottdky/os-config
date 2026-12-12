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


@pytest.mark.parametrize('useSource', [False, True])
def test_custom_files_block_update_and_ownership(mock_manager, tmp_path, useSource):
    mock_manager.accounts['pi'] = 'pi:x:2100:2200:Pi:/home/pi:/bin/bash'
    target = '/home/pi/.screenrc'
    mock_manager.write_file(target, 'startup_message off\n')
    entry = {'target': '~/.screenrc', 'action': 'block', 'block_id': 'site.screen', 'mode': '0600'}
    source = tmp_path / 'settings.txt'
    source.write_text('scrollback 10000\n')
    entry.update({'local_source': str(source)} if useSource else {'content': 'scrollback 10000\n'})
    configs = {'user': 'pi', 'files': [entry]}
    operation = CustomFilesOperation()
    record = operation.apply(mock_manager, configs)
    assert record.changed and not record.errors
    assert mock_manager.fileOwners[target] == (2100, 2200)
    assert not operation.apply(mock_manager, configs).changed
    source.write_text('scrollback 20000\n')
    if not useSource:
        entry['content'] = 'scrollback 20000\n'
    assert operation.apply(mock_manager, configs).changed
    result = mock_manager.read_file(target)
    assert result.startswith('startup_message off\n')
    assert result.count('# BEGIN os-config:site.screen') == 1
    assert 'scrollback 20000' in result and 'scrollback 10000' not in result


@pytest.mark.parametrize('entry', [
    {'action': 'block', 'block_id': 'site.shell'},
    {'action': 'block'},
    {'action': 'block', 'block_id': 'invalid id'},
    {'action': 'replace', 'block_id': 'site.shell'},
])
def test_invalid_block_leaves_file_and_permissions_untouched(mock_manager, entry):
    target = '/etc/site.conf'
    original = '# BEGIN os-config:site.shell\nunterminated\n'
    mock_manager.write_file(target, original)
    record = CustomFilesOperation().apply(mock_manager, {'files': [
        dict(entry, target=target, content='new', mode='0600'),
    ]})
    assert record.errors and not record.changed
    assert mock_manager.read_file(target) == original
    assert not any(command.startswith(('chmod ', 'chown ', 'mkdir ')) for command, _ in mock_manager.run_history)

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


@pytest.mark.parametrize("useSource", [False, True])
@pytest.mark.parametrize("trailingNewline", [False, True])
def test_custom_files_append_preserves_shell_block(mock_manager, tmp_path, useSource, trailingNewline):
    target = "/home/pi/.bashrc"
    original = "if true; then\n  echo existing\nfi" + ("\n" if trailingNewline else "")
    block = (
        "alias ll='ls -alF'\n\n"
        "if [ -r /usr/share/doc/cdargs/examples/cdargs-bash.sh ]; then\n"
        "  . /usr/share/doc/cdargs/examples/cdargs-bash.sh\n"
        "fi\n"
    )
    mock_manager.write_file(target, original)
    entry = {"target": target, "action": "append"}
    if useSource:
        source = tmp_path / "bash_additions.sh"
        source.write_text(block)
        entry["local_source"] = str(source)
    else:
        entry["content"] = block
    configs = {"files": [entry]}
    op = CustomFilesOperation()

    record = op.apply(mock_manager, configs)
    assert record.changed and not record.errors
    expected = original.rstrip("\n") + "\n" + block
    assert mock_manager.read_file(target) == expected
    # Check shell syntax on stdin without executing any of the configuration.
    checked = subprocess.run(["bash", "-n"], input=expected, text=True, capture_output=True)
    assert checked.returncode == 0, checked.stderr

    record = op.apply(mock_manager, configs)
    assert not record.changed and not record.errors
    assert mock_manager.read_file(target) == expected


@pytest.mark.parametrize("original", [None, "", "foobar\n"])
def test_custom_files_append_new_lines(mock_manager, original):
    target = "/etc/custom.conf"
    if original is not None:
        mock_manager.write_file(target, original)
    record = CustomFilesOperation().apply(mock_manager, {
        "files": [{"target": target, "action": "append", "content": "bar"}]
    })
    assert record.changed and not record.errors
    assert mock_manager.read_file(target) == (original or "") + "bar\n"


def test_custom_files_append_uses_shared_single_line_uncomment(mock_manager):
    target = "/etc/custom.conf"
    mock_manager.write_file(target, "# bar\n")
    configs = {"files": [{"target": target, "action": "append", "content": "bar\n"}]}
    op = CustomFilesOperation()
    record = op.apply(mock_manager, configs)
    assert record.changed and not record.errors
    assert mock_manager.read_file(target) == "bar\n"
    record = op.apply(mock_manager, configs)
    assert not record.changed and not record.errors


@pytest.mark.parametrize("original", ["before\nblock", "before\nblock\nafter\n"])
def test_custom_files_append_skips_existing_block(mock_manager, original):
    target = "/etc/custom.conf"
    mock_manager.write_file(target, original)
    record = CustomFilesOperation().apply(mock_manager, {
        "files": [{"target": target, "action": "append", "content": "block\n"}]
    })
    assert not record.changed and not record.errors
    assert mock_manager.read_file(target) == original


@pytest.mark.parametrize("action", [None, "replace"])
def test_custom_files_replace_existing_file(mock_manager, action):
    target = "/etc/custom.conf"
    mock_manager.write_file(target, "original\n")
    entry = {"target": target, "content": "replacement\n"}
    if action is not None:
        entry["action"] = action
    record = CustomFilesOperation().apply(mock_manager, {"files": [entry]})
    assert record.changed and not record.errors
    assert mock_manager.read_file(target) == "replacement\n"


def test_custom_files_invalid_action_preserves_existing_file(mock_manager):
    target = "/etc/custom.conf"
    mock_manager.write_file(target, "original\n")
    record = CustomFilesOperation().apply(mock_manager, {
        "files": [{"target": target, "action": "apend", "content": "replacement"}]
    })
    assert not record.changed
    assert "Invalid action" in record.errors[0]
    assert mock_manager.read_file(target) == "original\n"


def test_custom_files_append_missing_source_reports_error(mock_manager, tmp_path):
    target = "/etc/custom.conf"
    mock_manager.write_file(target, "original\n")
    record = CustomFilesOperation().apply(mock_manager, {
        "files": [{"target": target, "action": "append", "local_source": str(tmp_path / "missing.txt")}]
    })
    assert not record.changed
    assert "Could not append '/etc/custom.conf'" in record.errors[0]
    assert "missing.txt" in record.errors[0]
    assert mock_manager.read_file(target) == "original\n"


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
    assert stat.S_IMODE(Path(mock_manager._resolve_path('/usr/local/bin/test_script')).stat().st_mode) == 0o755

    enable_run = any(cmd for cmd, _ in mock_manager.run_history if "systemctl enable" in cmd and "test_service" in cmd)
    assert enable_run


@pytest.mark.parametrize("useSource", [False, True])
@pytest.mark.parametrize("executable, expectedMode", [(False, 0o644), (True, 0o755)])
@pytest.mark.parametrize("action", ["replace", "append"])
def test_custom_files_mode_repairs_permissions(mock_manager, monkeypatch, tmp_path, useSource, executable, expectedMode, action):
    target = "/home/pi/custom aliases"
    content = "alias ll='ls -alF'\n"
    entry = {"target": target, "action": action, "mode": "0644", "executable": executable}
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


@pytest.mark.parametrize("failedCommand", ["stat -Lc '%u %g %a' --", "chmod 644 --"])
def test_custom_files_permission_failure_skips_service_enable(mock_manager, failedCommand):
    target = "/etc/systemd/system/site.service"
    content = "[Service]\nExecStart=/usr/bin/true\n"
    mock_manager.write_file(target, content)
    mock_manager.mock_run_results[f"{failedCommand} {target}"] = CommandResult("", "Permission denied", 1)
    record = CustomFilesOperation().apply(mock_manager, {
        "files": [{"target": target, "content": content, "mode": "0644", "enable_service": True}]
    })
    assert not record.changed
    assert "Could not replace" in record.errors[0]
    assert "Permission denied" in record.errors[0]
    assert not any("systemctl enable" in command for command, _ in mock_manager.run_history)
