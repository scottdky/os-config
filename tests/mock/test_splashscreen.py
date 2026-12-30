import pytest
from pathlib import Path
from core.splashscreen import SplashscreenOperation
from lib.managers.base import CommandResult
from lib.operations import OperationAbortedError
from lib.config import ConfigSnapshot, ConfigSource


@pytest.mark.parametrize('root_override, expected', [
    (None, '/plugins/myplugin/resources/splash.png'),
    ('images/custom.png', '/builder/images/custom.png'),
    ('/shared/custom.png', '/shared/custom.png'),
])
def test_configured_image_source(mock_manager, monkeypatch, tmp_path, root_override, expected):
    monkeypatch.chdir(tmp_path)
    sources = [ConfigSource('/plugins/myplugin/resources/config.yaml', 'plugin',
                            {'splashscreen': {'image_path': 'resources/splash.png'}},
                            'myplugin', '/plugins/myplugin')]
    root = {} if root_override is None else {'splashscreen': {'image_path': root_override}}
    sources.append(ConfigSource('/builder/config.yaml', 'root', root))
    result = SplashscreenOperation().gather_config(mock_manager, configSnapshot=ConfigSnapshot(sources))
    assert result['image_path'] == expected


def test_prompted_relative_image_keeps_working_directory(mock_manager, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'chosen.png').write_bytes(b'example')
    monkeypatch.setattr('builtins.input', lambda _: 'chosen.png')
    snapshot = ConfigSnapshot([
        ConfigSource('/plugins/myplugin/config.yaml', 'plugin',
                     {'splashscreen': {'image_path': 'resources/splash.png'}},
                     'myplugin', '/plugins/myplugin'),
        ConfigSource('/builder/config.yaml', 'root', {'splashscreen': {'image_path': ''}}),
    ])
    result = SplashscreenOperation().gather_config(mock_manager, configSnapshot=snapshot)
    assert result['image_path'] == 'chosen.png'

def test_splashscreen_prompt_missing(mock_manager, monkeypatch):
    op = SplashscreenOperation()

    # Needs valid image path on the host system to pass local file check
    # Let's create a fake image on the host or mock os.path.isfile
    monkeypatch.setattr('os.path.isfile', lambda p: True)

    # Mock inputs
    inputs = iter(['/path/to/my/image.png'])
    monkeypatch.setattr('builtins.input', lambda _: next(inputs))

    result = op.prompt_missing_values(mock_manager, {'image_path': {}}, {})
    assert result == {'image_path': '/path/to/my/image.png'}

def test_splashscreen_prompt_aborted(mock_manager, monkeypatch):
    op = SplashscreenOperation()
    monkeypatch.setattr('os.path.isfile', lambda p: False)

    inputs = iter([''])
    monkeypatch.setattr('builtins.input', lambda _: next(inputs))

    with pytest.raises(OperationAbortedError, match="No image path provided and no existing image found"):
        op.prompt_missing_values(mock_manager, {'image_path': {}}, {})

def test_splashscreen_apply(mock_manager, monkeypatch):
    op = SplashscreenOperation()

    # We don't have to mock `os.path.isfile` here because `apply` doesn't check it;
    # it just calls `mgr.put()`, but we SHOULD put an empty cmdline.txt because loadCmdlineFile expects one.
    mock_manager.write_file('/boot/firmware/cmdline.txt', 'console=tty1 root=PARTUUID=1234\n')
    mock_manager.write_file('/boot/firmware/config.txt', '')

    # Mock manager doesn't run systemd_enable normally, but BaseManager implements it via `run(systemctl)` and `ln -s`

    # mock put for file
    original_put = mock_manager.put
    def mock_put(local_path, remote_path, sudo=False):
        if local_path == '/fake/host/path.png':
            mock_manager.write_file(remote_path, 'fake_png_data')
        else:
            original_put(local_path, remote_path, sudo=sudo)

    monkeypatch.setattr(mock_manager, 'put', mock_put)

    record = op.apply(mock_manager, {'image_path': '/fake/host/path.png'})

    assert record.changed is True
    for package in ('plymouth', 'plymouth-themes'):
        assert any(f'apt-get install -y {package}' == command.split('DEBIAN_FRONTEND=noninteractive ')[-1]
                   for command, _ in mock_manager.run_history)

    # Verify cmdline was updated
    cmdline = mock_manager.read_file('/boot/firmware/cmdline.txt')
    assert 'quiet' in cmdline
    assert 'splash' in cmdline
    assert 'vt.global_cursor_default=0' in cmdline

    # Verify config was updated
    config = mock_manager.read_file('/boot/firmware/config.txt')
    assert 'disable_splash=1' in config

    # Verify files created
    assert mock_manager.exists('/usr/share/plymouth/themes/custom-splash/custom-splash.plymouth')
    assert mock_manager.exists('/usr/share/plymouth/themes/custom-splash/custom-splash.script')

    # Verify install script and service were deployed
    assert mock_manager.exists('/usr/local/bin/splashscreen_install.sh')
    assert mock_manager.exists('/etc/systemd/system/splashscreen_install.service')


def test_package_failure_stops_before_first_boot_is_staged(mock_manager, monkeypatch):
    def fail_install(package):
        raise RuntimeError('Package download failed')
    monkeypatch.setattr(mock_manager, 'install_pkg', fail_install)
    with pytest.raises(RuntimeError, match='Package download failed'):
        SplashscreenOperation().apply(mock_manager, {'image_path': '/example.png'})
    assert not mock_manager.exists('/etc/systemd/system/splashscreen_install.service')


@pytest.mark.parametrize('failure', [None, 'plymouth', 'plymouth-themes'])
@pytest.mark.parametrize('original', ['# Keep this comment\nupdate_initramfs=all\n', None])
def test_offline_packages_restore_initramfs_setting(mock_manager, monkeypatch, failure, original):
    config = '/etc/initramfs-tools/update-initramfs.conf'
    target = Path(mock_manager.tmp_path) / config.lstrip('/')
    monkeypatch.setattr(mock_manager, 'is_os_image', lambda: True)
    if original is not None:
        mock_manager.write_managed_file(config, original, mode='0600')

    # Run only the removal against the temporary target; never the host config.
    run = mock_manager.run
    def run_command(command, sudo=False):
        if command == f'rm -f -- {config}':
            target.unlink(missing_ok=True)
            return CommandResult('', '', 0)
        return run(command, sudo)
    monkeypatch.setattr(mock_manager, 'run', run_command)

    packages = []
    def install(package):
        packages.append(package)
        assert target.read_text() == (original or '') + '\nupdate_initramfs=no\n'
        if package == failure:
            raise RuntimeError('Package setup failed')
        return True
    monkeypatch.setattr(mock_manager, 'install_pkg', install)

    if failure:
        with pytest.raises(RuntimeError, match='Package setup failed'):
            SplashscreenOperation()._install_packages(mock_manager)
    else:
        SplashscreenOperation()._install_packages(mock_manager)
        assert packages == ['plymouth', 'plymouth-themes']
    if original is None:
        assert not target.exists()
    else:
        assert target.read_text() == original
        assert target.stat().st_mode & 0o777 == 0o600
    assert not any('mount ' in command for command, _ in mock_manager.run_history)


def test_live_package_install_does_not_suppress_initramfs(mock_manager, monkeypatch):
    config = '/etc/initramfs-tools/update-initramfs.conf'
    mock_manager.write_file(config, 'update_initramfs=yes\n')
    def install(package):
        assert mock_manager.read_file(config) == 'update_initramfs=yes\n'
        return False
    monkeypatch.setattr(mock_manager, 'install_pkg', install)
    SplashscreenOperation()._install_packages(mock_manager)


def test_first_boot_splash_runs_without_package_downloads(tmp_path):
    import os
    import subprocess

    # Stand-ins allow theme setup and service disabling, but reject any apt call.
    log = tmp_path / 'commands'
    tools = tmp_path / 'bin'
    tools.mkdir()
    for name in ('plymouth-set-default-theme', 'systemctl', 'apt-get'):
        command = tools / name
        command.write_text('#!/bin/sh\nprintf "%s\\n" "' + name + ' $*" >> "$COMMAND_LOG"\n'
                           + ('exit 99\n' if name == 'apt-get' else 'exit 0\n'))
        command.chmod(0o755)
    theme = tmp_path / 'theme'
    theme.mkdir()
    (theme / 'custom-splash.plymouth').touch()
    resources = Path(__file__).resolve().parents[2] / 'core/resources'
    script = (resources / 'splashscreen_install.sh').read_text().replace(
        '/usr/share/plymouth/themes/custom-splash', str(theme))
    result = subprocess.run(['/bin/bash', '-e'], input=script, text=True, capture_output=True,
                            env={**os.environ, 'PATH': str(tools), 'COMMAND_LOG': str(log)})
    assert result.returncode == 0, result.stderr
    assert log.read_text().splitlines() == [
        'plymouth-set-default-theme -R custom-splash',
        'systemctl disable splashscreen_install.service',
    ]
    assert 'network-online.target' not in (resources / 'splashscreen_install.service').read_text()
