# Transparent kiosk cursor

`transparent.cursor` is an original, single-frame Xcursor file containing one
transparent ARGB pixel, with nominal size 24 and hotspot (0, 0). The kiosk installer
installs it as `left_ptr` and links the common cursor names to it. No external theme
package is required.

To reproduce the 68-byte file, pack these unsigned 32-bit values in little-endian
order (file header, table of contents, image header, and transparent pixel):

```python
import struct
values = [0x72756358, 16, 0x10000, 1, 0xfffd0002, 24, 28,
          36, 0xfffd0002, 24, 1, 1, 1, 0, 0, 0, 0]
cursor = struct.pack('<17I', *values)
```
