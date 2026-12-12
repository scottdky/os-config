"""Managed blocks must update in place and reject ambiguous boundaries."""

import pytest

from lib.managed_block import replace_managed_block


@pytest.mark.parametrize('original', ['', 'unmanaged', 'unmanaged\n', 'unmanaged\n\n'])
def test_insert_and_repeat_block(original):
    updated = replace_managed_block(original, 'first\n\nsecond', 'site.shell')
    assert updated.startswith(original)
    assert updated.endswith('# BEGIN os-config:site.shell\nfirst\n\nsecond\n# END os-config:site.shell\n')
    assert replace_managed_block(updated, 'first\n\nsecond', 'site.shell') == updated


@pytest.mark.parametrize('ending', ['', '\n'])
def test_update_block_preserves_surroundings_and_other_blocks(ending):
    original = 'before\n# BEGIN os-config:one\nold\n# END os-config:one\nafter'
    original = replace_managed_block(original, 'leave alone', 'two').rstrip('\n') + ending
    updated = replace_managed_block(original, 'new\n', 'one')
    assert updated == original.replace('\nold\n', '\nnew\n')
    assert replace_managed_block(updated, 'new\n', 'one') == updated


@pytest.mark.parametrize('original', [
    '# BEGIN os-config:one\nold',
    '# END os-config:one\n',
    '# END os-config:one\n# BEGIN os-config:one\n',
    '# BEGIN os-config:one\n# END os-config:one\n# BEGIN os-config:one\n# END os-config:one\n',
    '# BEGIN os-config:one\n# BEGIN os-config:two\n# END os-config:two\n# END os-config:one\n',
    '# BEGIN os-config:two\n# BEGIN os-config:one\n# END os-config:one\n# END os-config:two\n',
    '# BEGIN os-config:one\n# END os-config:two\n',
    '# BEGIN os-config:one extra\n',
])
def test_malformed_markers_rejected(original):
    with pytest.raises(ValueError, match='marker'):
        replace_managed_block(original, 'new', 'one')


@pytest.mark.parametrize('blockId', [None, '', 2, 'has spaces', 'id\nnew line'])
def test_invalid_block_id(blockId):
    with pytest.raises(ValueError, match='block_id'):
        replace_managed_block('', 'text', blockId)


def test_content_cannot_inject_markers():
    with pytest.raises(ValueError, match='content'):
        replace_managed_block('', '# BEGIN os-config:two\n', 'one')


def test_empty_content_clears_body_but_retains_markers():
    original = '# BEGIN os-config:one\nold\n# END os-config:one'
    assert replace_managed_block(original, '', 'one') == '# BEGIN os-config:one\n# END os-config:one'
