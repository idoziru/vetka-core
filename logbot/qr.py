"""QR-код ссылки генератора (LOG-74) без внешних сервисов и новых зависимостей: байтовый режим, уровень коррекции M,
версии 1–6 (до 106 байт — ссылке vetka хватает с запасом), картинка — PNG в оттенках серого.

Алгоритм — по ISO/IEC 18004: данные → кодовые слова с дополнением → коррекция Рида — Соломона по блокам →
перемежение → укладка змейкой → маска с наименьшим штрафом → биты формата. Матрица на каждой из восьми масок совпала с
эталонной библиотекой qrcodegen (Nayuki) 1.8.0 на тех же версии и маске; хеши эталона — в `core/tests/test_qr.py`.
Подсчёт штрафа упрощён и в редких случаях выбирает другую маску, чем эталон: обе дают правильный код.
"""

from __future__ import annotations

import struct
import zlib

# версия → (кодовых слов коррекции на блок, [(блоков, данных в блоке), ...]) для уровня M
_BLOCKS = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
           6: (16, [(4, 27)])}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34]}
_M = 0  # биты уровня M в поле формата


def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree: int) -> list[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data: list[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


def _version(n: int) -> int:
    for v, (_, groups) in _BLOCKS.items():
        if n <= sum(b * d for b, d in groups) - 2:  # 4 бита режима + 8 бит длины ≤ 2 кодовых слова
            return v
    raise ValueError("qr: text too long")


def _codewords(data: bytes, version: int) -> list[int]:
    ecc_len, groups = _BLOCKS[version]
    capacity = sum(b * d for b, d in groups)
    bits = [0, 1, 0, 0] + [(len(data) >> i) & 1 for i in range(7, -1, -1)]
    for byte in data:
        bits += [(byte >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, capacity * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(words) < capacity:
        words.append(pad)
        pad ^= 0xEC ^ 0x11
    blocks, at = [], 0
    for count, size in groups:
        for _ in range(count):
            blocks.append(words[at:at + size])
            at += size
    divisor = _rs_divisor(ecc_len)
    eccs = [_rs_remainder(b, divisor) for b in blocks]
    out = []
    for i in range(max(len(b) for b in blocks)):
        out += [b[i] for b in blocks if i < len(b)]
    for i in range(ecc_len):
        out += [e[i] for e in eccs]
    return out


_MASKS = (lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
          lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
          lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
          lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0)


class _Grid:
    def __init__(self, version: int):
        self.size = n = version * 4 + 17
        self.dark = [[False] * n for _ in range(n)]
        self.fixed = [[False] * n for _ in range(n)]
        for i in range(n):
            self.set(6, i, i % 2 == 0)
            self.set(i, 6, i % 2 == 0)
        for x, y in ((3, 3), (n - 4, 3), (3, n - 4)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    if 0 <= x + dx < n and 0 <= y + dy < n:
                        self.set(x + dx, y + dy, max(abs(dx), abs(dy)) not in (2, 4))
        pos = _ALIGN[version]
        for i, ax in enumerate(pos):
            for j, ay in enumerate(pos):
                if (i, j) in ((0, 0), (0, len(pos) - 1), (len(pos) - 1, 0)):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.set(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
        self.format(0)

    def set(self, x: int, y: int, dark: bool) -> None:
        self.dark[y][x] = dark
        self.fixed[y][x] = True

    def format(self, mask: int) -> None:
        data = _M << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        bit = [(bits >> i) & 1 == 1 for i in range(15)]
        n = self.size
        for i in range(6):
            self.set(8, i, bit[i])
        self.set(8, 7, bit[6])
        self.set(8, 8, bit[7])
        self.set(7, 8, bit[8])
        for i in range(9, 15):
            self.set(14 - i, 8, bit[i])
        for i in range(8):
            self.set(n - 1 - i, 8, bit[i])
        for i in range(8, 15):
            self.set(8, n - 15 + i, bit[i])
        self.set(8, n - 8, True)

    def place(self, words: list[int]) -> None:
        n, i, total = self.size, 0, len(words) * 8
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(n):
                for j in range(2):
                    x = right - j
                    y = n - 1 - vert if ((right + 1) & 2) == 0 else vert
                    if not self.fixed[y][x] and i < total:
                        self.dark[y][x] = (words[i >> 3] >> (7 - (i & 7))) & 1 == 1
                        i += 1
            right -= 2

    def masked(self, mask: int) -> list[list[bool]]:
        fn = _MASKS[mask]
        return [[d ^ (not f and fn(x, y)) for x, (d, f) in enumerate(zip(row, frow))]
                for y, (row, frow) in enumerate(zip(self.dark, self.fixed))]


def _penalty(m: list[list[bool]]) -> int:
    n, score = len(m), 0
    lines = m + [list(col) for col in zip(*m)]
    finder = ([True, False, True, True, True, False, True, False, False, False, False],
              [False, False, False, False, True, False, True, True, True, False, True])
    for line in lines:
        run = 1
        for a, b in zip(line, line[1:]):
            if a == b:
                run += 1
            else:
                score += run - 2 if run >= 5 else 0
                run = 1
        score += run - 2 if run >= 5 else 0
        for i in range(n - 10):
            if line[i:i + 11] in finder:
                score += 40
    for y in range(n - 1):
        for x in range(n - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                score += 3
    dark = sum(map(sum, m))
    score += (abs(dark * 20 - n * n * 10) + n * n - 1) // (n * n) * 10 - 10 if dark * 20 != n * n * 10 else 0
    return score


def matrix(text: str, mask: int | None = None) -> list[list[bool]]:
    """Модули QR-кода: `True` — тёмный. `mask` — для сверки с эталоном; по умолчанию — с наименьшим штрафом."""
    data = text.encode("utf-8")
    version = _version(len(data))
    grid = _Grid(version)
    grid.place(_codewords(data, version))
    best = None
    for m in range(8) if mask is None else (mask,):
        grid.format(m)
        cand = grid.masked(m)
        score = _penalty(cand)
        if best is None or score < best[0]:
            best = (score, m, cand)
    grid.format(best[1])
    return grid.masked(best[1])


def png(text: str, scale: int = 8, border: int = 4) -> bytes:
    """PNG QR-кода: чёрное на белом, поле `border` модулей, модуль — `scale` пикселей."""
    m = matrix(text)
    side = (len(m) + 2 * border) * scale
    rows = []
    for y in range(side):
        my = y // scale - border
        line = bytearray(side)
        for x in range(side):
            mx = x // scale - border
            line[x] = 0 if 0 <= my < len(m) and 0 <= mx < len(m) and m[my][mx] else 255
        rows.append(b"\x00" + bytes(line))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    head = struct.pack(">IIBBBBB", side, side, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
            + chunk(b"IEND", b""))
