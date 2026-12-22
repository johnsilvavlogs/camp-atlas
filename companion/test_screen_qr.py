"""Regression tests for the invite code's literal payload and scan-friendly PNG."""

from hashlib import sha256
from io import BytesIO
import unittest

from PIL import Image, ImageChops

from screen_qr import qr_png


TOKEN = "aZ9-_" * 8 + "bY8"
HTTP_INVITE = f"http://192.168.100.220:48744/#connect={TOKEN}&view=atlas"
HTTPS_INVITE = f"https://192.168.100.220:65535/#connect={TOKEN}&view=party"


class ScreenQrTests(unittest.TestCase):
    def test_png_has_four_white_modules_and_crisp_black_and_white_pixels(self):
        with Image.open(BytesIO(qr_png(HTTP_INVITE))) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.mode, "L")
            self.assertEqual(image.size, (392, 392))
            self.assertEqual(set(image.tobytes()), {0, 255})
            self.assertEqual(ImageChops.invert(image).getbbox(), (32, 32, 360, 360))
            modules = image.resize((49, 49), Image.Resampling.NEAREST)
            self.assertEqual(image.tobytes(), modules.resize(image.size, Image.Resampling.NEAREST).tobytes())

    def test_http_and_maximum_length_https_match_reference_module_matrices(self):
        extended = HTTPS_INVITE + "&test="
        maximum = extended + "x" * (122 - len(extended))
        # Reference matrices from qrcodegen 1.8.0, raw byte mode, level M,
        # all eight masks evaluated. Hashes exclude the border and raster scale.
        for payload, side, expected in (
            (HTTP_INVITE, 41, "8bd68f754ee1acb21929174b8ff4124f7c727e225fc6d3f852d4a40dc836d803"),
            (HTTPS_INVITE, 41, "aee017b06790ca2225f7efdd5e34fcd4b57e7190a27fcbc02d2c60292a07b0c7"),
            (maximum, 45, "5a9a35cc27863e572f38ff19c08da682a0149924e02cd4698fbaa52f6e304b63"),
        ):
            with self.subTest(length=len(payload)), Image.open(BytesIO(qr_png(payload))) as image:
                self.assertEqual(image.size, ((side + 8) * 8,) * 2)
                pixels = image.load()
                cells = bytes(pixels[(x + 4) * 8, (y + 4) * 8] == 0 for y in range(side) for x in range(side))
                self.assertEqual(sha256(cells).hexdigest(), expected)

    def test_payloads_outside_the_supported_range_fail_clearly(self):
        for payload in ("", "x" * 123):
            with self.subTest(length=len(payload)), self.assertRaisesRegex(ValueError, "between 1 and 122"):
                qr_png(payload)
        with self.assertRaisesRegex(ValueError, "^QR payload must be ASCII$"):
            qr_png("https://example.invalid/café")


if __name__ == "__main__":
    unittest.main()
