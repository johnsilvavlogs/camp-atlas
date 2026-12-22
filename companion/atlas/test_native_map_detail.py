"""Verify native map tile cores, neighboring texels and partial edges."""

from io import BytesIO
import unittest
from unittest.mock import patch

from PIL import Image

from build_native_atlas import DETAIL_TILE_SIZE, overview_level, read_detail_tile


class NativeTileTests(unittest.TestCase):
    def test_clipped_tiles_keep_their_true_neighbours_and_outer_edge(self):
        size = DETAIL_TILE_SIZE
        height, width = size + 3, size + 5

        def pixel(x, y):
            return x % 251, y % 241, (x ^ y) % 253, 1 + (x + y) % 255

        source = Image.new('RGBA', (width, height))
        source.putdata([pixel(x, y) for y in range(height) for x in range(width)])
        for top in (0, size):
            for left in (0, size):
                with self.subTest(left=left, top=top):
                    # Extraction strips are aligned to game texture blocks and can start before the map.
                    strip = Image.new('RGBA', (width + 8, min(size, height - top) + 16))
                    start = max(0, top - 1)
                    stop = min(height, top + size + 1)
                    strip.paste(source.crop((0, start, width, stop)), (4, 4 + start - top))
                    tile = read_detail_tile(strip, left, top, width, height, 4, 4)
                    xs = [min(max(x, 0), width - 1) for x in range(left - 1, min(left + size, width) + 1)]
                    ys = [min(max(y, 0), height - 1) for y in range(top - 1, min(top + size, height) + 1)]
                    expected = bytes(channel for y in ys for x in xs for channel in pixel(x, y))
                    self.assertEqual(tile.size, (len(xs), len(ys)))
                    self.assertEqual(tile.tobytes(), expected)

    def test_only_the_core_determines_whether_a_tile_is_empty(self):
        size = DETAIL_TILE_SIZE
        source = Image.new('RGBA', (size + 1, 2), (42, 11, 67, 0))
        source.putpixel((size - 1, 0), (255, 0, 0, 255))
        self.assertIsNone(read_detail_tile(source, size, 0, size + 1, 2, 0, 0))
        source.putpixel((size, 1), (0, 0, 0, 1))
        self.assertIsNotNone(read_detail_tile(source, size, 0, size + 1, 2, 0, 0))

    def test_overview_keeps_equal_resolution_and_pixels_from_the_published_artwork(self):
        side = DETAIL_TILE_SIZE
        source = Image.new("RGBA", (side + 2, side + 1), (15, 29, 44, 0))
        # This bottom pixel is a real gutter for the crop above it.
        source.putpixel((side - 1, side), (141, 102, 73, 125))
        source.putpixel((side - 1, side - 1), (112, 96, 50, 241))
        decoded = BytesIO()
        source.save(decoded, format="WEBP", lossless=True, exact=True)
        decoded.seek(0)
        crops = []

        def capture(tile, _work, *, method):
            self.assertEqual(method, 4)
            crops.append(tile)
            return f"overview-{len(crops)}" if tile is not None else None

        with patch("build_native_atlas.save_tile", side_effect=capture):
            result = overview_level(decoded, None, mip=2, size=source.size)

        self.assertEqual(result, {"mip": 2, "width": side + 2, "height": side + 1,
                                  "cols": 2, "rows": 2, "tiles": ["overview-1", None, "overview-3", None]})
        self.assertEqual(crops[0].size, (side + 2, side + 2))
        self.assertEqual(crops[0].getpixel((side, side + 1)), source.getpixel((side - 1, side)))
        self.assertEqual(crops[2].size, (side + 2, 3))
        self.assertEqual(crops[2].getpixel((side, 0)), source.getpixel((side - 1, side - 1)))


if __name__ == '__main__':
    unittest.main()
