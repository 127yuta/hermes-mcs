"""The demo favicon as a dependency-free raster of demo.svg, so a tab opened on a plain file
(NOTICE.txt, the print preview) still finishes its fallback request for /favicon.ico.

The ICO uses a simplified symmetric outline of the 256-unit mark for 16 and 32 px.
"""
import struct

_NAVY = (0x10, 0x2F, 0x3C, 255)
_TEAL = (0, 0x6D, 0x63, 255)


def _color(x, y):
    """Sample one half of the roof, person and supporting arms, mirrored at x=128."""
    x = abs(x - 128)
    if max(x - 76, 0) ** 2 + max(abs(y - 128) - 76, 0) ** 2 > 52 ** 2:
        return (0, 0, 0, 0)
    if x ** 2 + (y - 115) ** 2 <= 16 ** 2:
        return _NAVY
    # Rounded segment from the peak to the eave.
    t = min(1, max(0, (80 * x + 65 * (y - 44)) / (80 ** 2 + 65 ** 2)))
    if (x - 80 * t) ** 2 + (y - 44 - 65 * t) ** 2 <= 11.5 ** 2:
        return _NAVY
    if x <= 34 and 139 + x ** 2 / 120 <= y <= 196 - x - x ** 2 / 100:
        return _TEAL
    if y >= 142:
        radius = (x / 80) ** 2 + ((y - 142) / 69) ** 2
        if 0.72 <= radius <= 1.33:
            return _TEAL
    elif (x - 80) ** 2 + (y - 142) ** 2 <= 11.5 ** 2:
        return _TEAL
    return (255, 255, 255, 255)


def _cover(x, y, size):
    """Average 4x4 samples per pixel."""
    samples = [_color((x + (sx + 0.5) / 4) * 256 / size, (y + (sy + 0.5) / 4) * 256 / size)
               for sy in range(4) for sx in range(4)]
    return bytes(sum(channel) // 16 for channel in zip(*samples))


def _bitmap(size):
    """One ICO image: BITMAPINFOHEADER, bottom-up BGRA pixels and an empty AND mask."""
    rows = []
    for y in range(size - 1, -1, -1):
        row = bytearray()
        for x in range(size):
            r, g, b, a = _cover(x, y, size)
            row += bytes((b, g, r, a))
        rows.append(bytes(row))
    xor = b"".join(rows)
    mask_stride = (size + 31) // 32 * 4
    mask = bytes(mask_stride * size)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, len(xor) + len(mask), 0, 0, 0, 0)
    return header + xor + mask


def icon_bytes(sizes=(16, 32)):
    """The ICO file: one directory and each size's bitmap payload."""
    images = [_bitmap(size) for size in sizes]
    offsets, cursor = [], 6 + 16 * len(images)
    for image in images:
        offsets.append(cursor)
        cursor += len(image)
    directory = struct.pack("<HHH", 0, 1, len(images))
    for size, image, offset in zip(sizes, images, offsets):
        directory += struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(image), offset)
    return directory + b"".join(images)


if __name__ == "__main__":
    import sys
    with open(sys.argv[1], "xb") as output:
        output.write(icon_bytes())
