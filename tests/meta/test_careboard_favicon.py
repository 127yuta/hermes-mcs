"""Exercise the demo favicon raster with pure byte checks, no browser or image library."""
import importlib.util
from pathlib import Path
import struct
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/development/careboard_demo/favicon.py"
SPEC = importlib.util.spec_from_file_location("careboard_favicon", SCRIPT)
favicon = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(favicon)


def images(data):
    """Each ICO entry as (size, pixels), pixels keyed by top-down (x, y)."""
    count, = struct.unpack("<H", data[4:6])
    result = []
    for index in range(count):
        entry = data[6 + 16 * index:6 + 16 * (index + 1)]
        width, height, length, offset = entry[0], entry[1], *struct.unpack("<II", entry[8:16])
        header = struct.unpack("<IiiHHIIiiII", data[offset:offset + 40])
        assert header[1] == width and header[2] == height * 2 and header[4] == 32
        pixels = {}
        raw = data[offset + 40:offset + length]
        for y in range(height):
            for x in range(width):
                at = ((height - 1 - y) * width + x) * 4
                b, g, r, a = raw[at:at + 4]
                pixels[x, y] = (r, g, b, a)
        result.append((width, pixels))
    return result


class IconFormat(unittest.TestCase):
    def test_container_is_a_deterministic_ico_with_both_sizes(self):
        first = favicon.icon_bytes()
        self.assertEqual(first, favicon.icon_bytes())
        self.assertEqual(struct.unpack("<HHH", first[:6]), (0, 1, 2))
        self.assertEqual([size for size, _ in images(first)], [16, 32])

    def test_and_masks_are_empty_and_offsets_do_not_overlap(self):
        data = favicon.icon_bytes()
        for size, _ in images(data):
            stride = (size + 31) // 32 * 4
            entry = data[6:22] if size == 16 else data[22:38]
            length, offset = struct.unpack("<II", entry[8:16])
            xor = size * size * 4
            self.assertEqual(data[offset + 40 + xor:offset + length], bytes(stride * size))


class IconPicture(unittest.TestCase):
    def test_mark_matches_the_demo_svg_shapes(self):
        sized = dict(images(favicon.icon_bytes()))
        pixels = sized[32]
        navy, teal = (0x10, 0x2F, 0x3C, 255), (0, 0x6D, 0x63, 255)
        self.assertEqual(pixels[0, 0][3], 0)
        self.assertEqual(pixels[16, 5], navy)  # roof
        self.assertEqual(pixels[16, 14], navy)  # head
        self.assertEqual(pixels[16, 20], teal)  # body
        self.assertEqual(pixels[6, 18], teal)  # arm
        self.assertEqual(pixels[16, 10], (255, 255, 255, 255))

    def test_mark_is_symmetric_at_both_sizes(self):
        for size, pixels in images(favicon.icon_bytes()):
            for (x, y), color in pixels.items():
                self.assertEqual(color, pixels[size - 1 - x, y])


if __name__ == "__main__":
    unittest.main()
