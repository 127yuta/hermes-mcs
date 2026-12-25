"""The demo favicon as a dependency-free raster of demo.svg, so a tab opened on a plain file
(NOTICE.txt, the print preview) still finishes its fallback request for /favicon.ico.

The mark is a rounded square in deep teal, two white brackets and a mint plus — every shape is
axis-aligned, so coverage is exact subpixel arithmetic rather than a drawing library. The ICO
container holds uncompressed 32-bit bitmaps (the original, universally read form).
"""
import struct

# The shapes of demo.svg in its 40x40 viewBox, as axis-aligned rectangles (x0, y0, x1, y1).
_TEAL = (0x10, 0x2F, 0x3C)
_MINT = (0x65, 0xE3, 0xBE)
_BRACKETS = [(7, 8, 14, 32), (14, 17, 19, 23), (26, 8, 33, 32), (21, 17, 26, 23)]
_PLUS = [(17, 12, 23, 28), (12, 17, 28, 23)]
_RADIUS = 10


def _inside_rounded(px, py):
    if not (0 <= px < 40 and 0 <= py < 40):
        return False
    cx = min(max(px, _RADIUS), 40 - _RADIUS)
    cy = min(max(py, _RADIUS), 40 - _RADIUS)
    return (px - cx) ** 2 + (py - cy) ** 2 <= _RADIUS ** 2


def _cover(x, y, size):
    """The RGBA of one output pixel, mixing 4x4 subpixels in the 40x40 vector space."""
    acc = [0, 0, 0, 0]
    for sy in range(4):
        for sx in range(4):
            px = (x + (sx + 0.5) / 4) * 40 / size
            py = (y + (sy + 0.5) / 4) * 40 / size
            if not _inside_rounded(px, py):
                continue
            if any(x0 <= px < x1 and y0 <= py < y1 for x0, y0, x1, y1 in _PLUS):
                color = (*_MINT, 255)
            elif any(x0 <= px < x1 and y0 <= py < y1 for x0, y0, x1, y1 in _BRACKETS):
                color = (255, 255, 255, 255)
            else:
                color = (*_TEAL, 255)
            for channel in range(4):
                acc[channel] += color[channel]
    return bytes(value // 16 for value in acc)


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
