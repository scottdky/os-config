"""Automatic image capacity, without mounts or privileged commands."""

from pathlib import Path
import shlex
from unittest.mock import Mock

import pytest

from lib import partition_utils as partitions
from lib.managers.base import CommandResult
from lib.managers.image import ImageFileManager, SDCardManager


pytestmark = pytest.mark.mock


@pytest.mark.parametrize('originalRootSize', [1000000000, 2566914048, 4000000000])
def test_layout_size_comes_from_requested_sizes_and_existing_boot(monkeypatch, originalRootSize):
    table = {'size': 545259520 + originalRootSize, 'sector_size': 512, 'partitions': {
        1: {'start': 8388608, 'end': 545259520},
        2: {'start': 545259520, 'end': 545259520 + originalRootSize},
    }}
    monkeypatch.setattr(partitions, '_read_partition_table', lambda *args: table)
    manager = Mock(spec=ImageFileManager, imagePath='/unused/image.img')

    required, unchanged = partitions.plan_partition_size(
        manager, [{'num': 2, 'target_size_mb': 5000}],
        [{'label': 'home', 'size_mb': 2000}, {'label': 'data', 'size_mb': 1000}],
    )

    assert required == 8546942976
    assert unchanged == set()
    assert table['partitions'][2]['end'] == 545259520 + originalRootSize


def test_completed_layout_accepts_unchanged_root_before_other_partitions(monkeypatch):
    table = {'size': 8546942976, 'sector_size': 512, 'partitions': {
        1: {'start': 8388608, 'end': 545259520},
        2: {'start': 545259520, 'end': 5545259520},
        3: {'start': 5545918464, 'end': 7545918464},
        4: {'start': 7546601472, 'end': 8546601472},
    }}
    monkeypatch.setattr(partitions, '_read_partition_table', lambda *args: table)
    manager = Mock(spec=ImageFileManager, imagePath='/unused/image.img')

    assert partitions.plan_partition_size(manager, [{'num': 2, 'target_size_mb': 5000}], []) == (8546601472, {2})
    with pytest.raises(ValueError, match='other partitions follow it'):
        partitions.plan_partition_size(manager, [{'num': 2, 'target_size_mb': 6000}], [])
    with pytest.raises(ValueError, match='Shrinking partitions is not supported'):
        partitions.plan_partition_size(manager, [{'num': 2, 'target_size_mb': 4000}], [])


@pytest.mark.parametrize('cardSize', [8000000000, 16000000000])
def test_card_capacity_is_checked_without_resizing_card(monkeypatch, cardSize):
    table = {'size': cardSize, 'sector_size': 512, 'partitions': {
        1: {'start': 8388608, 'end': 545259520},
        2: {'start': 545259520, 'end': 3112173568},
    }}
    monkeypatch.setattr(partitions, '_read_partition_table', lambda *args: table)
    manager = Mock(spec=SDCardManager, devicePath='/dev/unused')
    resizes = [{'num': 2, 'target_size_mb': 5000}]
    additions = [{'size_mb': 2000}, {'size_mb': 1000}]

    if cardSize < 8546942976:
        with pytest.raises(ValueError, match='SD card is too small.*need.*have'):
            partitions.plan_partition_size(manager, resizes, additions)
    else:
        required, _ = partitions.plan_partition_size(manager, resizes, additions)
        assert partitions.ensure_image_size(manager, required) == 0
    manager.run_local.assert_not_called()


def test_additive_resize_and_sector_rounding_are_included(monkeypatch):
    table = {'size': 3112173568, 'sector_size': 512, 'partitions': {
        2: {'start': 545259520, 'end': 3112173568},
    }}
    monkeypatch.setattr(partitions, '_read_partition_table', lambda *args: table)
    manager = Mock(spec=ImageFileManager, imagePath='/unused/image.img')

    required, unchanged = partitions.plan_partition_size(manager, [{'num': 2, 'size_mb': 250}], [])

    assert 3362173952 <= required < 3362173952 + 1048576
    assert required % 1048576 == 0
    assert unchanged == set()


@pytest.mark.parametrize('initialSize', [1024, 4096, 8192])
def test_image_grows_only_by_missing_bytes_and_preserves_existing_space(tmp_path, initialSize):
    image = tmp_path / 'test image.img'
    with image.open('wb') as stream:
        stream.write(b'keep')
        stream.truncate(initialSize)
    manager = Mock(spec=ImageFileManager, imagePath=str(image))

    def run_local(command, sudo=False):
        args = shlex.split(command)
        assert args == ['truncate', '-s', '4096', str(image)]
        with Path(args[-1]).open('r+b') as stream:
            stream.truncate(int(args[2]))
        return CommandResult('', '', 0)

    manager.run_local.side_effect = run_local
    assert partitions.ensure_image_size(manager, 4096) == max(0, 4096 - initialSize)
    assert partitions.ensure_image_size(manager, 4096) == 0
    assert image.stat().st_size == max(initialSize, 4096)
    with image.open('rb') as stream:
        assert stream.read(4) == b'keep'
    assert manager.run_local.call_count == (1 if initialSize < 4096 else 0)
