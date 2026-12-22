"""Render offline QR codes for the short ASCII URLs used by Camp Atlas."""

# Adapted from the QR Code generator library (Python), version 1.8.0.
# Copyright (c) Project Nayuki. (MIT License)
# https://www.nayuki.io/page/qr-code-generator-library
#
# Permission is hereby granted, free of charge, to any person obtaining a copy of
# this software and associated documentation files (the "Software"), to deal in
# the Software without restriction, including without limitation the rights to
# use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of
# the Software, and to permit persons to whom the Software is furnished to do so,
# subject to the following conditions:
# - The above copyright notice and this permission notice shall be included in
#   all copies or substantial portions of the Software.
# - The Software is provided "as is", without warranty of any kind, express or
#   implied, including but not limited to the warranties of merchantability,
#   fitness for a particular purpose and noninfringement. In no event shall the
#   authors or copyright holders be liable for any claim, damages or other
#   liability, whether in an action of contract, tort or otherwise, arising from,
#   out of or in connection with the Software or the use or other dealings in the
#   Software.

from collections import deque
from collections.abc import Iterable
from io import BytesIO
from itertools import chain

from PIL import Image


# QR Model 2, error correction level M. In versions 1–7 all blocks within
# each version have the same length. Index 0 is unused.
# Each entry gives total data codewords, block count, and parity bytes per block.
_BLOCKS = (
    (0, 0, 0),
    (16, 1, 10),
    (28, 1, 16),
    (44, 1, 26),
    (64, 2, 18),
    (86, 2, 24),
    (108, 4, 16),
    (124, 4, 18),
)
_ALIGNMENT = ((), (), (6, 18), (6, 22), (6, 26), (6, 30), (6, 34), (6, 22, 38))
_MAX_BYTES = _BLOCKS[-1][0] - 2
_QUIET_ZONE = 4
_PIXELS_PER_MODULE = 8

_MASKS = (
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
)


def qr_png(text: str) -> bytes:
    """Return a black-on-white QR PNG for 1–122 ASCII bytes, encoded literally."""
    if not 1 <= len(text) <= _MAX_BYTES:
        raise ValueError(f"QR payload must be between 1 and {_MAX_BYTES} ASCII bytes")
    if not text.isascii():
        raise ValueError("QR payload must be ASCII")

    payload = text.encode("ascii")
    version = next(v for v in range(1, len(_BLOCKS)) if len(payload) <= _BLOCKS[v][0] - 2)
    code = _QrCode(version, _codewords(payload, version))

    matrix = Image.frombytes(
        "L", (code.size, code.size), bytes(0 if cell else 255 for row in code.modules for cell in row)
    )
    edge = code.size + 2 * _QUIET_ZONE
    image = Image.new("L", (edge, edge), 255)
    image.paste(matrix, (_QUIET_ZONE, _QUIET_ZONE))
    edge *= _PIXELS_PER_MODULE
    image = image.resize((edge, edge), Image.Resampling.NEAREST)
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _codewords(payload: bytes, version: int) -> bytes:
    data_words, block_count, ecc_words = _BLOCKS[version]
    # Four mode bits, eight length bits, the literal bytes, and four terminator bits.
    header = (0b0100 << 8) | len(payload)
    packed = (header << (len(payload) * 8)) | int.from_bytes(payload, "big")
    data = bytearray((packed << 4).to_bytes(len(payload) + 2, "big"))
    for index in range(data_words - len(data)):
        data.append(0xEC if index % 2 == 0 else 0x11)

    block_size = data_words // block_count
    blocks = [data[offset:offset + block_size] for offset in range(0, data_words, block_size)]
    divisor = _reed_solomon_divisor(ecc_words)
    parity = [_reed_solomon_remainder(block, divisor) for block in blocks]
    return bytes(value for column in chain(zip(*blocks), zip(*parity)) for value in column)


def _gf_multiply(x: int, y: int) -> int:
    product = 0
    for shift in range(7, -1, -1):
        product = (product << 1) ^ ((product >> 7) * 0x11D)
        product ^= ((y >> shift) & 1) * x
    return product


def _reed_solomon_divisor(degree: int) -> bytearray:
    # Coefficients of the generator polynomial, without its leading 1.
    result = bytearray(degree)
    result[-1] = 1
    root = 1
    for _ in range(degree):
        for index in range(degree):
            result[index] = _gf_multiply(result[index], root)
            if index + 1 < degree:
                result[index] ^= result[index + 1]
        root = _gf_multiply(root, 2)
    return result


def _reed_solomon_remainder(data: bytearray, divisor: bytearray) -> bytearray:
    result = bytearray(len(divisor))
    for value in data:
        factor = value ^ result.pop(0)
        result.append(0)
        for index, coefficient in enumerate(divisor):
            result[index] ^= _gf_multiply(coefficient, factor)
    return result


def _bit(value: int, index: int) -> bool:
    return bool((value >> index) & 1)


class _QrCode:
    def __init__(self, version: int, codewords: bytes) -> None:
        self.size = version * 4 + 17
        self.modules = [[False] * self.size for _ in range(self.size)]
        self._function = [[False] * self.size for _ in range(self.size)]
        self._draw_functions(version)
        self._draw_codewords(codewords)

        best_mask = 0
        lowest_score = float("inf")
        for mask in range(len(_MASKS)):
            self._apply_mask(mask)
            self._draw_format(mask)
            score = self._penalty()
            if score < lowest_score:
                best_mask, lowest_score = mask, score
            self._apply_mask(mask)  # XOR restores the original data modules.
        self._apply_mask(best_mask)
        self._draw_format(best_mask)

    def _set_function(self, x: int, y: int, dark: bool) -> None:
        self.modules[y][x] = dark
        self._function[y][x] = True

    def _draw_functions(self, version: int) -> None:
        for index in range(self.size):
            self._set_function(6, index, index % 2 == 0)
            self._set_function(index, 6, index % 2 == 0)

        for x, y in ((3, 3), (self.size - 4, 3), (3, self.size - 4)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    xx, yy = x + dx, y + dy
                    if 0 <= xx < self.size and 0 <= yy < self.size:
                        self._set_function(xx, yy, max(abs(dx), abs(dy)) not in (2, 4))

        positions = _ALIGNMENT[version]
        finder_corners = {(6, 6), (6, self.size - 7), (self.size - 7, 6)}
        for x in positions:
            for y in positions:
                if (x, y) not in finder_corners:
                    for dy in range(-2, 3):
                        for dx in range(-2, 3):
                            self._set_function(x + dx, y + dy, max(abs(dx), abs(dy)) != 1)

        self._draw_format(0)  # Reserve the format modules before placing data.
        if version >= 7:
            self._draw_version(version)

    def _draw_format(self, mask: int) -> None:
        # The two error correction level bits for M are zero.
        remainder = mask
        for _ in range(10):
            remainder = (remainder << 1) ^ ((remainder >> 9) * 0x537)
        bits = ((mask << 10) | remainder) ^ 0x5412

        for index in range(6):
            self._set_function(8, index, _bit(bits, index))
        self._set_function(8, 7, _bit(bits, 6))
        self._set_function(8, 8, _bit(bits, 7))
        self._set_function(7, 8, _bit(bits, 8))
        for index in range(9, 15):
            self._set_function(14 - index, 8, _bit(bits, index))
        for index in range(8):
            self._set_function(self.size - 1 - index, 8, _bit(bits, index))
        for index in range(8, 15):
            self._set_function(8, self.size - 15 + index, _bit(bits, index))
        self._set_function(8, self.size - 8, True)

    def _draw_version(self, version: int) -> None:
        remainder = version
        for _ in range(12):
            remainder = (remainder << 1) ^ ((remainder >> 11) * 0x1F25)
        bits = (version << 12) | remainder
        for index in range(18):
            x, y = self.size - 11 + index % 3, index // 3
            self._set_function(x, y, _bit(bits, index))
            self._set_function(y, x, _bit(bits, index))

    def _draw_codewords(self, data: bytes) -> None:
        index = 0
        bit_count = len(data) * 8
        # Place bits in alternating vertical passes, two columns at a time.
        for column in range(self.size - 1, 0, -2):
            right = column if column > 6 else column - 1  # Skip the timing column.
            upward = ((right + 1) & 2) == 0
            rows = range(self.size - 1, -1, -1) if upward else range(self.size)
            for y in rows:
                for x in (right, right - 1):
                    if not self._function[y][x] and index < bit_count:
                        self.modules[y][x] = _bit(data[index // 8], 7 - index % 8)
                        index += 1
        assert index == bit_count

    def _apply_mask(self, mask: int) -> None:
        matches = _MASKS[mask]
        for y in range(self.size):
            for x in range(self.size):
                if not self._function[y][x] and matches(x, y):
                    self.modules[y][x] = not self.modules[y][x]

    def _penalty(self) -> int:
        modules = self.modules
        # Score repeated colors, finder-like runs, uniform 2×2 squares, and color balance.
        score = sum(self._line_penalty(line) for line in chain(modules, zip(*modules)))
        for top, bottom in zip(modules, modules[1:]):
            for x in range(self.size - 1):
                if top[x] == top[x + 1] == bottom[x] == bottom[x + 1]:
                    score += 3
        dark = sum(sum(row) for row in modules)
        total = self.size ** 2
        balance_penalty = (abs(dark * 20 - total * 10) + total - 1) // total - 1
        return score + balance_penalty * 10

    def _line_penalty(self, line: Iterable[bool]) -> int:
        score = 0
        dark = False
        length = 0
        runs = deque([0] * 7, maxlen=7)
        for cell in line:
            if cell == dark:
                length += 1
                if length == 5:
                    score += 3
                elif length > 5:
                    score += 1
            else:
                runs.appendleft(length + (self.size if runs[0] == 0 else 0))
                if not dark:
                    score += 40 * _finder_like_runs(runs)
                dark, length = cell, 1
        if dark:
            runs.appendleft(length)
            length = 0
        runs.appendleft(length + self.size)
        return score + 40 * _finder_like_runs(runs)


def _finder_like_runs(runs: deque[int]) -> int:
    # A 1:1:3:1:1 pattern bordered by light modules on both sides.
    near, unit, white, center, other_white, other_dark, far = runs
    if unit == 0 or not (white == other_white == other_dark == unit and center == unit * 3):
        return 0
    return int(near >= unit * 4 and far >= unit) + int(far >= unit * 4 and near >= unit)
