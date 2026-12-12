"""Replace an identified block in a text file without changing surrounding text."""

import re


def replace_managed_block(original: str, content: str, blockId: str) -> str:
    """Insert or replace one block delimited by os-config comment markers.

    Args:
        original: Existing file contents.
        content: Desired contents between the markers.
        blockId: Stable identifier containing letters, digits, dots, underscores or hyphens.

    Returns:
        str: Updated file contents. Duplicate, reversed or incomplete markers
        raise ValueError so callers can leave the original file untouched.
    """
    if not isinstance(blockId, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', blockId):
        raise ValueError('block_id must contain only letters, digits, dots, underscores or hyphens.')
    begin = f'# BEGIN os-config:{blockId}'
    end = f'# END os-config:{blockId}'
    if any(line.strip().startswith(('# BEGIN os-config:', '# END os-config:')) for line in content.splitlines()):
        raise ValueError('Block content must not contain os-config markers.')
    lines = original.splitlines(keepends=True)
    ranges: dict[str, tuple[int, int]] = {}
    active: tuple[str, int] | None = None
    for index, line in enumerate(lines):
        marker = line.strip()
        if not marker.startswith(('# BEGIN os-config:', '# END os-config:')):
            continue
        match = re.fullmatch(r'# (BEGIN|END) os-config:([A-Za-z0-9_.-]+)', marker)
        if match is None:
            raise ValueError(f'Malformed block marker: {marker!r}.')
        kind, name = match.groups()
        if kind == 'BEGIN':
            if active is not None or name in ranges:
                raise ValueError(f'Nested or duplicate markers for block {name!r}.')
            active = (name, index)
        else:
            if active is None or active[0] != name:
                raise ValueError(f'Unmatched or overlapping markers for block {name!r}.')
            ranges[name] = (active[1], index)
            active = None
    if active is not None:
        raise ValueError(f'Missing end marker for block {active[0]!r}.')
    block = begin + '\n' + content + ('\n' if content and not content.endswith('\n') else '') + end
    if blockId not in ranges:
        separator = '\n' if original and not original.endswith('\n') else ''
        return original + separator + block + '\n'
    start, finish = ranges[blockId]
    # Preserve whether the existing closing marker ended with a newline.
    ending = '\n' if lines[finish].endswith('\n') else ''
    return ''.join(lines[:start]) + block + ending + ''.join(lines[finish + 1:])
