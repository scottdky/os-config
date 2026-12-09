"""Sudo authentication flow without invoking sudo or mounting an image."""

import subprocess
from unittest.mock import Mock, call

import pytest

from lib.managers.base import BaseManager
from lib.managers.image import ImageFileManager


pytestmark = pytest.mark.mock


def test_image_manager_leaves_authentication_to_sudo_on_terminal(monkeypatch):
    run = Mock(side_effect=[
        subprocess.CompletedProcess(['sudo', '-v'], 0),
        subprocess.CompletedProcess(['sudo', '-n', 'true'], 0, '', ''),
    ])
    monkeypatch.setattr(subprocess, 'run', run)

    ImageFileManager(imagePath='/unused/test.img')

    assert run.call_args_list == [
        call(['sudo', '-v'], check=False),
        call(['sudo', '-n', 'true'], capture_output=True, text=True, check=False),
    ]


@pytest.mark.parametrize('allow_interactive,override', [(False, None), (True, False)])
@pytest.mark.parametrize('returncode,message', [
    (0, ''),
    (1, 'An unfamiliar or translated sudo error'),
])
def test_noninteractive_sudo_never_prompts(monkeypatch, allow_interactive, override, returncode, message):
    run = Mock(return_value=subprocess.CompletedProcess(['sudo', '-n', 'true'], returncode, '', message))
    monkeypatch.setattr(subprocess, 'run', run)

    result = BaseManager(allowInteractiveSudo=allow_interactive).validate_sudo(allowInteractiveSudo=override)

    assert result.returnCode == returncode
    assert result.stderr == message
    run.assert_called_once_with(['sudo', '-n', 'true'], capture_output=True, text=True, check=False)


def test_failed_authentication_stops_image_manager_creation(monkeypatch):
    run = Mock(side_effect=[
        subprocess.CompletedProcess(['sudo', '-v'], 1),
    ])
    monkeypatch.setattr(subprocess, 'run', run)

    with pytest.raises(RuntimeError, match='Sudo validation failed: sudo authentication failed'):
        ImageFileManager(imagePath='/unused/test.img')

    run.assert_called_once_with(['sudo', '-v'], check=False)
