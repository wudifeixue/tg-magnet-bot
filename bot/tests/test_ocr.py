import io

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from app.ocr import HEXS, Reader, beam

H1, H2 = "08ada5a7a6183aae1e09d831df6748d566095a10", "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c"


def shot(paras, width=620, size=24, bg="#0e1621", fg="#6ab3f3"):
    f = ImageFont.load_default(size)
    im = Image.new("RGB", (width, 1200), bg)
    d, y = ImageDraw.Draw(im), 40
    for p in paras:
        while p:
            n = len(p)
            while d.textlength(p[:n], font=f) > width - 90:
                n -= 1
            d.text((40, y), p[:n], font=f, fill=fg)
            p, y = p[n:], y + size * 1.4
        y += 50
    b = io.BytesIO()
    im.save(b, "JPEG", quality=80)
    return b.getvalue()


@pytest.fixture(scope="module")
def reader():
    return Reader()


def test_reads_wrapped_magnets(reader):
    got, cut = reader.read(shot([f"look: magnet:?xt=urn:btih:{H1}&dn=Sintel&tr=udp://a.b:80", "hello world 2024", f"magnet:?xt=urn:btih:{H2.upper()}", H1[::-1]]))
    assert [c[0][0] for c in got] == [H1, H2, H1[::-1]] and cut == 0


def test_truncated_and_plain(reader):
    assert reader.read(shot([f"magnet:?xt=urn:btih:{H1[:25]}..."])) == ([], 1)
    assert reader.read(shot(["nothing to see here", "order 1234567890"], bg="#fff", fg="#000")) == ([], 0)
    with pytest.raises(ValueError):
        reader.read(b"not an image")


def test_beam_keeps_repeats_and_length():
    def row(best, p=.9):
        r = np.full(17, (1 - p) / 16)
        r[0 if best is None else HEXS.index(best) + 1] = p
        return r
    p = np.array([row(x) for x in ("a", "a", None, "a", "3", None, "f")])  # aa 中间有空白才算两个
    assert "".join(HEXS[i] for i in beam(p, 4)[0][0]) == "aa3f"
    assert all(len(ids) == 5 for ids, _ in beam(p, 5))
