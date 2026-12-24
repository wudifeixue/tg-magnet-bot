import base64

import pytest

from app import classify as K
from app.magnets import find, only_v2

H = "08ada5a7a6183aae1e09d831df6748d566095a10"
H2 = "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c"


@pytest.mark.parametrize("text", [
    f"magnet:?xt=urn:btih:{H}",
    f"看这个 magnet:?xt=urn:btih:{H.upper()}&dn=Sintel，不错",
    "magnet:?xt=urn:btih:" + base64.b32encode(bytes.fromhex(H)).decode(),
    f"magnet:?dn=x&amp;xt=urn:btih:{H}&amp;tr=udp://a.b:80",
    f"magnet:?xt=urn:btih:{H[:22]}\n{H[22:]}",           # 复制时被换行截断
    f"ｍａｇｎｅｔ：？ｘｔ＝ｕｒｎ：ｂｔｉｈ：{H}",                 # 全角
    f"magnet:?xt=urn:btih:\u200b{H}",                    # 零宽字符
    f"磁力：{H}", f"特征码{H}。", f"btih:{H}",             # 只有哈希
    f"（magnet:?xt=urn:btih:{H}）",
])
def test_finds_one(text):
    assert list(find(text)) == [H]


def test_order_dedupe_and_params():
    got = find(f"1. magnet:?xt=urn:btih:{H2}&dn=Big%20Buck\n2. {H}\n3. magnet:?xt=urn:btih:{H2.upper()}&tr=udp%3A%2F%2Ft.co%3A1&tr=javascript:x")
    assert list(got) == [H2, H]
    assert got[H2].name == "Big Buck" and got[H2].trackers == ["udp://t.co:1"]
    assert got[H2].link(["udp://x:1"]).count("&tr=") == 2


@pytest.mark.parametrize("text", [
    "", None, "今晚吃什么", f"https://github.com/a/b/commit/{H}", f"sha256 {H}{H[:24]}", "magnet:?xt=urn:btih:abc123", f"{H}ff",
])
def test_ignores(text):
    assert find(text) == {}


def test_v2_only():
    assert only_v2("magnet:?xt=urn:btmh:1220" + "ab" * 32) == 1
    assert only_v2(f"magnet:?xt=urn:btih:{H}&xt=urn:btmh:1220" + "ab" * 32) == 0


GB, MB = 1 << 30, 1 << 20


@pytest.mark.parametrize("name,files,want", [
    ("Oppenheimer.2023.2160p.BluRay.x265", [("a/m.mkv", 40 * GB), ("a/m.srt", 1000)], "电影"),
    ("Some.Show.S01.1080p", [("a/S01E01.mkv", GB), ("a/S01E02.mkv", GB)], "剧集"),
    ("狂飙 全39集", [(f"a/{i:02d}.mp4", GB) for i in range(1, 40)], "剧集"),
    ("课程", [(f"a/{i:02d}.讲解.mp4", GB) for i in range(1, 6)], "剧集"),
    ("[Lilith-Raws] Sousou no Frieren - 05 [Baha][1080p]", [("x.mkv", GB)], "动漫"),
    ("holiday.mp4", [("holiday.mp4", GB)], "视频"),
    ("周杰伦专辑", [(f"a/{i}.flac", 30 * MB) for i in range(10)], "音乐"),
    ("photos", [(f"{i}.jpg", MB) for i in range(50)], "图片"),
    ("ubuntu-26.04.iso", [("ubuntu-26.04.iso", 3 * GB)], "软件"),
    ("三体.epub", [("三体.epub", MB)], "电子书"),
    ("x.rar", [("x.rar", GB)], "压缩包"),
    ("??", [("data.bin", GB)], "其他"),
])
def test_category(name, files, want):
    assert K.category(name, files) == want


def test_wanted_drops_only_junk():
    files = [("m/movie.mkv", GB), ("m/movie.chs.srt", 9000), ("m/最新地址.url", 100), ("m/看片必读.txt", 900), ("m/病毒.exe", MB),
             ("m/poster.jpg", 200_000), ("m/empty.dat", 0), ("m/_____padding_file_0_", 5000), ("m/讲义.pdf", 2 * MB)]
    assert K.wanted(files) == [True, True, False, False, False, False, False, False, True]
    soft = [("setup.exe", GB), ("readme.txt", 100), ("官网.url", 90)]
    assert K.wanted(soft) == [True, True, False]
    assert K.wanted([("只有.url", 90)]) == [True]


@pytest.mark.parametrize("raw,want", [
    ("【高清剧集网 www.DDHDTV.com】狂飙[全39集]", "狂飙[全39集]"),
    ("www.UIndex.org    -    Some Movie 2024", "Some Movie 2024"),
    ("hhd800.com@ABC-123.mp4", "ABC-123"),
    ("[电影天堂www.dytt89.com]流浪地球2-2023_HD国语.mp4", "流浪地球2-2023_HD国语"),
    ("Monsters.Inc.2001.1080p.BluRay.mkv", "Monsters.Inc.2001.1080p.BluRay"),
    ("Sintel", "Sintel"), ("www.site.com", "www.site.com"),
])
def test_clean(raw, want):
    assert K.clean(raw) == want


def test_small_helpers():
    assert sorted(["第10集", "第2集", "第1集"], key=K.natural) == ["第1集", "第2集", "第10集"]
    assert len(K.safe("超" * 200).encode()) <= 120 and "/" not in K.safe("a/b:c")
    assert (K.human(1536), K.human(5 * GB), K.clock(3725), K.clock(65)) == ("2 KB", "5.0 GB", "1:02:05", "1:05")
