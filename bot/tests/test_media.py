import subprocess

import pytest

from app import config as C, media


def ff(*a):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, a)], check=True)


async def collect(src, tmp, **kw):
    out = []
    async for c in media.clips(src, tmp, **kw):
        info = await media.probe(c.path)
        out.append((c, c.path.name, c.path.stat().st_size, [s["codec_name"] for s in info["streams"]], media.faststart(c.path)))
    return out


async def test_split_is_playable_and_complete(tmp_path):
    src = tmp_path / "片子.mkv"
    ff("-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=20", "-f", "lavfi", "-i", "sine=d=20", "-vf", "noise=alls=60:allf=t", "-c:v", "libx264",
       "-preset", "ultrafast", "-g", 25, "-b:v", "4M", "-maxrate", "4M", "-bufsize", "4M", "-c:a", "ac3", src)
    got = await collect(src, tmp_path / "t")
    assert len(got) >= 3 and [g[1] for g in got[:2]] == ["片子.第1段.mp4", "片子.第2段.mp4"]
    assert all(size <= C.LIMIT and codecs == ["h264", "aac"] and fast for _, _, size, codecs, fast in got)
    assert got[0][0].start == 0 and got[-1][0].end == pytest.approx(got[-1][0].total)
    assert all(a[0].end == pytest.approx(b[0].start) for a, b in zip(got, got[1:]))
    rest = await collect(src, tmp_path / "t", resume_at=got[0][0].end, resume_n=1)  # 断点续发
    assert [g[1] for g in rest] == [g[1] for g in got[1:]]


async def test_ready_mp4_is_sent_untouched(tmp_path):
    src = tmp_path / "a.mp4"
    base = ("-f", "lavfi", "-i", "testsrc2=s=160x120:r=10:d=2", "-c:v", "libx264", "-preset", "ultrafast")
    ff(*base, "-movflags", "+faststart", src)
    assert (await collect(src, tmp_path / "t"))[0][0].path == src
    ff(*base, src)  # 索引在末尾：要重新封装才能边下边播
    c, name, _, _, fast = (await collect(src, tmp_path / "t"))[0]
    assert c.path != src and name == "a.mp4" and fast and src.exists()


async def test_not_a_video(tmp_path):
    (tmp_path / "x.mp4").write_bytes(b"0" * 1000)
    with pytest.raises(media.NotPlayable):
        await collect(tmp_path / "x.mp4", tmp_path / "t")


async def test_audio_policy(tmp_path):
    """第一条能放就原样发；不能放只转它，其余音轨原样留着"""
    def make(name, *codecs):
        src = tmp_path / name
        ff("-f", "lavfi", "-i", "testsrc2=s=160x120:r=10:d=2", "-f", "lavfi", "-i", "sine=d=2", "-map", "0:v", *["-map", "1:a"] * len(codecs),
           "-c:v", "libx264", "-preset", "ultrafast", *sum((["-c:a:%d" % k, c] for k, c in enumerate(codecs)), []), "-strict", "-2", "-movflags", "+faststart", src)
        return src
    src = make("a.mp4", "aac", "ac3")
    assert (await collect(src, tmp_path / "t"))[0][0].path == src
    assert (await collect(make("b.mkv", "ac3", "eac3", "dca", "aac"), tmp_path / "t"))[0][3] == ["h264", "aac", "eac3", "aac"]
    assert (await collect(make("c.mkv"), tmp_path / "t"))[0][3] == ["h264"]
