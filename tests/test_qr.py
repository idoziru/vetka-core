"""LOG-74: QR-код ссылки генератора — свой кодер без зависимостей (`qr.py`). Эталон — хеши матриц qrcodegen (Nayuki)
1.8.0 на тех же тексте, версии и маске; PNG — корректная картинка с нужным размером."""

import hashlib
import struct
import zlib

import pytest

from logbot import qr

GOLDEN = [("https://vetka.day/?l=k7f3", 2, "ec02880da248dedb2857e8f0c819688ddca19dcae1ecc97abb05a76ebf122371"),
          ("https://t.me/vetka_day_bot?start=l_k7f3", 6, "9acd68008d3153440cd42b16ed8c0682852bcd04aa2b18d4cee2dbd5b77b7d46"),
          ("https://t.me/vetka_voice_bot?start=l_abcdefgh", 3,
           "e9d1ebf3cbfbc77a5597de5bf14edafe4c23b6feb7a4a7481e0fca7cf4187866")]


def bits(m) -> str:
    return "".join("1" if c else "0" for row in m for c in row)


@pytest.mark.parametrize("text,mask,sha", GOLDEN)
def test_matrix_matches_reference(text, mask, sha):
    assert hashlib.sha256(bits(qr.matrix(text, mask)).encode()).hexdigest() == sha


def test_versions_and_limit():
    assert len(qr.matrix("a")) == 21 and len(qr.matrix("x" * 15)) == 25 and len(qr.matrix("r" * 106)) == 41
    with pytest.raises(ValueError):
        qr.matrix("r" * 107)


def test_finder_patterns_and_auto_mask():
    m = qr.matrix("https://vetka.day/?l=k7f3")
    n = len(m)
    for x0, y0 in ((0, 0), (n - 7, 0), (0, n - 7)):
        ring = [m[y0][x0 + i] for i in range(7)] + [m[y0 + 6][x0 + i] for i in range(7)]
        assert all(ring) and m[y0 + 1][x0 + 1] is False and m[y0 + 3][x0 + 3] is True
    assert m[n - 8][8] is True  # тёмный модуль


def test_png():
    data = qr.png("https://vetka.day/?l=k7f3", scale=4, border=4)
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    assert width == height == (25 + 8) * 4
    idat = data[data.index(b"IDAT") + 4:data.index(b"IEND") - 8]
    raw = zlib.decompress(idat)
    assert len(raw) == height * (width + 1)
    assert raw[1] == 255 and raw[(4 * 4) * (width + 1) + 1 + 4 * 4] == 0  # поле белое, угол кода тёмный
