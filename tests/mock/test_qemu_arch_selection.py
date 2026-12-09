"""Mock tests for architecture-based QEMU selection."""

import os
import shlex
import sys
from unittest import mock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))
from lib.managers import BaseImageManager, CommandResult


class _DummyImageManager(BaseImageManager):
    """Minimal concrete subclass for method-level tests."""

    def _validate_target(self) -> None:
        return

    def _perform_mount(self) -> None:
        return


@pytest.mark.mock
class TestQemuArchSelection:
    """Test architecture detection and QEMU binary selection."""

    @staticmethod
    def _create_manager() -> _DummyImageManager:
        manager = _DummyImageManager.__new__(_DummyImageManager)
        manager.mountPath = '/tmp/os_image'
        manager._qemuStaticBinary = 'qemu-arm-static'
        return manager

    def test_detect_qemu_binary_aarch64(self):
        """AArch64 ELF should select qemu-aarch64-static."""
        manager = self._create_manager()

        with mock.patch.object(
            manager,
            'run_local',
            return_value=CommandResult('  Machine:                           AArch64\n', '', 0),
        ):
            binary = manager._detect_qemu_static_binary()

        assert binary == 'qemu-aarch64-static'

    def test_detect_qemu_binary_arm(self):
        """ARM ELF should select qemu-arm-static."""
        manager = self._create_manager()

        with mock.patch.object(
            manager,
            'run_local',
            return_value=CommandResult('  Machine:                           ARM\n', '', 0),
        ):
            binary = manager._detect_qemu_static_binary()

        assert binary == 'qemu-arm-static'

    def test_detect_qemu_binary_fallback_on_error(self):
        """Detection failure should fallback to qemu-arm-static."""
        manager = self._create_manager()

        with mock.patch.object(
            manager,
            'run_local',
            return_value=CommandResult('', 'readelf failed', 1),
        ):
            binary = manager._detect_qemu_static_binary()

        assert binary == 'qemu-arm-static'

    def test_run_uses_selected_qemu_binary(self):
        """run() should execute chroot with the selected QEMU binary path."""
        manager = self._create_manager()
        manager.defaultChrootUser = None

        capturedCommand = {'value': ''}

        def fakerun_local(command: str, sudo: bool = False, allowInteractiveSudo=None):
            capturedCommand['value'] = command
            return CommandResult('', '', 0)

        with mock.patch.object(manager, 'run_local', side_effect=fakerun_local):
            manager.run('echo ok', sudo=True)

        assert '/usr/bin/qemu-arm-static' in capturedCommand['value']

    @pytest.mark.parametrize('arch', ['arm', 'aarch64'])
    @pytest.mark.parametrize('legacy_available', [False, True])
    def test_setup_copies_and_uses_available_static_executable(self, arch, legacy_available):
        """Use modern names, preferring the legacy static binary when present."""
        manager = self._create_manager()
        manager.mountPath = '/tmp/Pi image'
        manager.defaultChrootUser = None
        legacy = f'qemu-{arch}-static'
        modern = f'qemu-{arch}'
        selected = legacy if legacy_available else modern
        paths = {modern: f'/usr/bin/{modern}'}
        if legacy_available:
            paths[legacy] = f'/usr/bin/{legacy}'
        destPath = f'{manager.mountPath}/usr/bin/{selected}'

        with mock.patch.object(manager, '_detect_qemu_static_binary', return_value=legacy), \
             mock.patch('lib.managers.image.shutil.which', side_effect=paths.get), \
             mock.patch.object(manager, '_ensure_local_directory', return_value=CommandResult('', '', 0)), \
             mock.patch.object(manager, 'run_local', return_value=CommandResult('  LOAD 0x000000\n', '', 0)) as run:
            manager._setup_qemu()
            manager.run('echo ok', sudo=True)

        assert manager._qemuStaticBinary == selected
        run.assert_any_call(f'cp -L /usr/bin/{selected} {shlex.quote(destPath)}', sudo=True)
        assert f'/usr/bin/{selected} /bin/bash' in run.call_args.args[0]

    def test_missing_qemu_stops_setup_with_package_guidance(self):
        manager = self._create_manager()
        with mock.patch.object(manager, '_detect_qemu_static_binary', return_value='qemu-aarch64-static'), \
             mock.patch('lib.managers.image.shutil.which', return_value=None), \
             mock.patch.object(manager, 'run_local') as run:
            with pytest.raises(RuntimeError, match='install qemu-user qemu-user-binfmt'):
                manager._setup_qemu()

        run.assert_not_called()

    def test_dynamic_qemu_is_rejected_before_copy(self):
        manager = self._create_manager()
        with mock.patch.object(manager, '_detect_qemu_static_binary', return_value='qemu-aarch64-static'), \
             mock.patch('lib.managers.image.shutil.which', side_effect=[None, '/usr/bin/qemu-aarch64']), \
             mock.patch.object(manager, '_ensure_local_directory') as mkdir, \
             mock.patch.object(manager, 'run_local', return_value=CommandResult('  INTERP 0x000318\n', '', 0)):
            with pytest.raises(RuntimeError, match='dynamically linked'):
                manager._setup_qemu()

        mkdir.assert_not_called()

    def test_copy_failure_stops_setup(self):
        manager = self._create_manager()
        with mock.patch.object(manager, '_detect_qemu_static_binary', return_value='qemu-aarch64-static'), \
             mock.patch('lib.managers.image.shutil.which', return_value='/usr/bin/qemu-aarch64-static'), \
             mock.patch.object(manager, '_ensure_local_directory', return_value=CommandResult('', '', 0)), \
             mock.patch.object(manager, 'run_local', side_effect=[
                 CommandResult('  LOAD 0x000000\n', '', 0),
                 CommandResult('', 'copy failed', 1),
             ]):
            with pytest.raises(RuntimeError, match='Could not copy QEMU into the image: copy failed'):
                manager._setup_qemu()

    def test_failed_qemu_setup_closes_mount_without_running_target_commands(self):
        manager = self._create_manager()
        with mock.patch.object(manager, '_setup_qemu', side_effect=RuntimeError('Missing QEMU')), \
             mock.patch.object(manager, 'close') as close, \
             mock.patch('lib.partition_utils.mount_data_partitions') as mountData:
            with pytest.raises(RuntimeError, match='Missing QEMU'):
                manager.__enter__()

        close.assert_called_once_with()
        mountData.assert_not_called()
