import os
import sys
import pytest

# Add project root to sys.path so we can import lib
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))

from lib.managers import LocalManager, BaseImageManager, ImageFileManager, SDCardManager, DEFAULT_MOUNT_PATH

pytestmark = pytest.mark.unit


@pytest.fixture
def local_manager(tmp_path):
    """Fixture to provide a LocalManager instance working in a temporary directory."""
    manager = LocalManager()
    yield manager, tmp_path
    manager.close()


def test_run_simple_command(local_manager):
    """Test 'run': Verify simple command execution."""
    manager, _ = local_manager
    stdout, stderr, code = manager.run("echo 'hello world'")
    assert code == 0
    assert "hello world" in stdout.strip()
    assert stderr == ""


def test_put_file(local_manager):
    """Test 'put': Verify file copying."""
    manager, tmp_path = local_manager
    source_file = tmp_path / "source.txt"
    dest_file = tmp_path / "dest.txt"

    source_content = "some content"
    source_file.write_text(source_content)

    manager.put(str(source_file), str(dest_file))

    assert dest_file.exists()
    assert dest_file.read_text() == source_content


def test_exists(local_manager):
    """Test 'exists': Verify file existence checks."""
    manager, tmp_path = local_manager
    test_file = tmp_path / "test_exists.txt"

    assert not manager.exists(str(test_file))

    test_file.touch()
    assert manager.exists(str(test_file))


def test_append_new_lines_list(local_manager):
    """Test 'append': Append new lines (list inputs)."""
    manager, tmp_path = local_manager
    target_file = tmp_path / "config.txt"
    initial_content = "line1\nline2\n"
    target_file.write_text(initial_content)

    lines_to_append = ["line3", "line4"]
    manager.append(str(target_file), lines_to_append)

    expected_content = "line1\nline2\nline3\nline4\n"
    assert target_file.read_text() == expected_content


def test_append_ignores_existing_lines(local_manager):
    """Test 'append': Append ignores already existing lines."""
    manager, tmp_path = local_manager
    target_file = tmp_path / "config.txt"
    initial_content = "line1\nline2\n"
    target_file.write_text(initial_content)

    manager.append(str(target_file), ["line1", "line3"])

    expected_content = "line1\nline2\nline3\n"
    assert target_file.read_text() == expected_content


def test_append_uncomment_logic(local_manager):
    """Test 'append': Verify that commented lines are uncommented."""
    manager, tmp_path = local_manager
    target_file = tmp_path / "config.txt"

    target_file.write_text("# my_config=true\nother=value\n")
    manager.append(str(target_file), "my_config=true")
    assert target_file.read_text() == "my_config=true\nother=value\n"

    target_file.write_text("#my_config=true\n")
    manager.append(str(target_file), "my_config=true")
    assert target_file.read_text() == "my_config=true\n"

    target_file.write_text("    # my_config=true\n")
    manager.append(str(target_file), "my_config=true")
    assert target_file.read_text() == "my_config=true\n"


def test_append_creates_file_if_missing(local_manager):
    """Test 'append': Verify it handles non-existent files (should append to empty)."""
    manager, tmp_path = local_manager
    target_file = tmp_path / "new_config.txt"

    manager.append(str(target_file), "line1")

    assert target_file.exists()
    assert target_file.read_text() == "line1\n"


@pytest.mark.parametrize("as_list", [False, True])
@pytest.mark.parametrize("trailing_newline", [False, True])
def test_append_preserves_complete_block_and_skips_repeat(local_manager, monkeypatch, as_list, trailing_newline):
    manager, tmp_path = local_manager
    target = tmp_path / "bashrc"
    original = "if true; then\n  echo original\nfi" + ("\n" if trailing_newline else "")
    # A commented match and another 'fi' must not alter the new block.
    original = "# alias ll='ls -alF'\n\n" + original
    target.write_text(original)
    block = "alias ll='ls -alF'\n\nif true; then\n  echo added\nfi\n"
    content = [block] if as_list else block

    assert manager.append(str(target), content) is True
    expected = original.rstrip("\n") + "\n" + block
    assert target.read_text() == expected

    def unexpected_write(*args, **kwargs):
        pytest.fail("Repeating append must not write the file again")

    monkeypatch.setattr(manager, "write_file", unexpected_write)
    assert manager.append(str(target), content) is False
    assert target.read_text() == expected


@pytest.mark.parametrize("existing", ["before\nfirst\nsecond", "before\nfirst\nsecond\nafter\n"])
def test_append_recognizes_existing_block_anywhere(local_manager, existing):
    manager, tmp_path = local_manager
    target = tmp_path / "config"
    target.write_text(existing)
    assert manager.append(str(target), "first\nsecond\n") is False
    assert target.read_text() == existing


def test_append_list_keeps_items_independent(local_manager):
    manager, tmp_path = local_manager
    target = tmp_path / "config"
    target.write_text("line1\nother\n# line2\n")
    content = ["line1", "line2", "line3", "line3"]
    assert manager.append(str(target), content) is True
    assert target.read_text() == "line1\nother\nline2\nline3\n"
    assert manager.append(str(target), content) is False


@pytest.mark.parametrize("trailing_newline", ["", "\n"])
def test_append_single_line_uncomments_without_removing_blank_lines(local_manager, trailing_newline):
    manager, tmp_path = local_manager
    target = tmp_path / "config"
    target.write_text("before\n\n  # key=value\n\nafter\n")
    assert manager.append(str(target), "key=value" + trailing_newline) is True
    assert target.read_text() == "before\n\nkey=value\n\nafter\n"
    assert manager.append(str(target), "key=value" + trailing_newline) is False


@pytest.mark.parametrize("content", ["", "\n", [], ["", " \n"]])
def test_append_empty_content_does_not_create_file(local_manager, content):
    manager, tmp_path = local_manager
    target = tmp_path / "missing"
    assert manager.append(str(target), content) is False
    assert not target.exists()


def test_default_mount_path_constant_used_everywhere():
    """Mount defaults should be centralized through DEFAULT_MOUNT_PATH."""
    assert BaseImageManager.__init__.__defaults__[0] == DEFAULT_MOUNT_PATH
    assert ImageFileManager.__init__.__defaults__[0] == DEFAULT_MOUNT_PATH
    assert SDCardManager.__init__.__defaults__[0] == DEFAULT_MOUNT_PATH
    assert SDCardManager.from_interactive_selection.__defaults__[0] == DEFAULT_MOUNT_PATH


def test_base_image_close_skips_unmount_when_keep_mounted_true():
    """keepMounted=True should skip unmount on close."""
    manager = BaseImageManager.__new__(BaseImageManager)
    manager.mountPath = DEFAULT_MOUNT_PATH
    manager.keepMounted = True
    manager._mountedByUs = {'root': True}

    unmountCalled = {'value': False}

    def fake_unmount():
        unmountCalled['value'] = True

    manager._unmount = fake_unmount
    manager.close()

    assert unmountCalled['value'] is False


def test_base_image_close_does_not_unmount_tracked_false():
    """Default close should NOT unmount when mount target is active but _mountedByUs is falsey."""
    manager = BaseImageManager.__new__(BaseImageManager)
    manager.mountPath = DEFAULT_MOUNT_PATH
    manager.keepMounted = False
    manager._mountedByUs = {'root': False}

    unmountCalled = {'value': False}

    def fake_unmount():
        unmountCalled['value'] = True

    manager._unmount = fake_unmount
    manager._is_mount_active = lambda: True
    manager.close()

    assert unmountCalled['value'] is False


def test_base_image_unmount_non_interactive_failure_skips_prompt():
    """Non-interactive unmount failures should not prompt; mount remains active."""
    manager = BaseImageManager.__new__(BaseImageManager)
    manager.mountPath = DEFAULT_MOUNT_PATH
    manager._mountedByUs = {'root': True}
    manager._hackApplied = False

    promptCalled = {'value': False}

    manager._undo_ldpreload_hack = lambda: None
    manager._attempt_unmount = lambda forceUnmount=False: False
    manager._supports_interactive_unmount_prompt = lambda: False

    def fake_prompt():
        promptCalled['value'] = True

    manager._prompt_and_retry_unmount = fake_prompt

    manager._unmount()

    assert promptCalled['value'] is False


def test_base_image_unmount_interactive_failure_prompts_user_flow():
    """Interactive unmount failures should enter prompt/retry flow."""
    manager = BaseImageManager.__new__(BaseImageManager)
    manager.mountPath = DEFAULT_MOUNT_PATH
    manager._mountedByUs = {'root': True}
    manager._hackApplied = False

    promptCalled = {'value': False}

    manager._undo_ldpreload_hack = lambda: None
    manager._attempt_unmount = lambda forceUnmount=False: False
    manager._supports_interactive_unmount_prompt = lambda: True

    def fake_prompt():
        promptCalled['value'] = True

    manager._prompt_and_retry_unmount = fake_prompt

    manager._unmount()

    assert promptCalled['value'] is True
