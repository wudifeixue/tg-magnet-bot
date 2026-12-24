"""视频处理：封装成手机上能直接播的 mp4，超过单文件上限就按时间切段。画面不重新编码"""
import asyncio
import json
import logging
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import config as C

log = logging.getLogger("media")
PLAYABLE = {"h264", "hevc", "av1", "vp9", "mpeg4"}
AUDIO_OK = {"aac", "mp3"}  # 手机普遍能放的
AUDIO_FITS = AUDIO_OK | {"ac3", "eac3", "flac", "opus", "alac"}  # mp4 里装得下的


@dataclass
class Clip:
    path: Path
    n: int           # 第几段
    start: float
    end: float
    total: float     # 整个视频的时长
    whole: bool      # 没切段
    duration: int
    width: int
    height: int
    thumb: Path | None


async def run(*cmd):
    p = await asyncio.create_subprocess_exec("nice", "-n", "15", *map(str, cmd), stdin=asyncio.subprocess.DEVNULL,
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await p.communicate()
    except asyncio.CancelledError:
        p.kill()
        raise
    if p.returncode:
        raise RuntimeError(f"{cmd[0]}：" + (err.decode(errors="replace").strip().splitlines() or ["未知错误"])[-1])
    return out.decode(errors="replace")


async def probe(path):
    return json.loads(await run("ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", path))


def faststart(path):
    """mp4 的索引在不在文件开头（在开头才能边下边播）"""
    with open(path, "rb") as f:
        while head := f.read(8):
            if len(head) < 8:
                return False
            size, name = int.from_bytes(head[:4], "big"), head[4:]
            if name == b"moov":
                return True
            if name == b"mdat" or size == 0:
                return False
            if size == 1:
                size = int.from_bytes(f.read(8), "big") - 8
            f.seek(size - 8, 1)
    return False


def audio_args(streams):
    """Telegram 只放第一条音轨，所以只保证这一条能放：手机放不了的（AC3、DTS…）转成 AAC。
    其他音轨原样留着，下载下来用播放器可以切。转码很吃 CPU，能不转就不转。返回 (ffmpeg 参数, 是不是完全不用动)"""
    tracks = [s for s in streams if s["codec_type"] == "audio"]
    if not tracks:
        return [], True
    main = next((k for k, s in enumerate(tracks) if s.get("disposition", {}).get("default")), 0)
    fine = tracks[main]["codec_name"] in AUDIO_OK
    args = ["-map", f"0:a:{main}", "-c:a", "copy"]
    for k, s in enumerate(tracks):
        if k != main and s["codec_name"] in AUDIO_FITS:
            args += ["-map", f"0:a:{k}"]
    if not fine:
        args += ["-c:a:0", "aac", "-aac_coder:a:0", "fast", "-b:a:0", "192k", "-ac:a:0", "2"]
    return [*args, "-disposition:a", "0", "-disposition:a:0", "default"], fine and main == 0


async def _cut(src, dst, start, length, audio, tag):
    """从 start 起取 length 秒。从前一个关键帧开始，所以段间可能重叠几秒，但不会缺"""
    await run("ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", src,
              "-map", "0:V:0", *audio, "-sn", "-dn", "-map_chapters", "-1", "-c:v", "copy", *tag,
              "-max_muxing_queue_size", "4096", "-movflags", "+faststart", "-fs", C.LIMIT, dst)


async def _thumb(src, dst, at):
    try:
        await run("ffmpeg", "-v", "error", "-y", "-ss", f"{at:.2f}", "-i", src, "-frames:v", "1",
                  "-vf", "scale=320:320:force_original_aspect_ratio=decrease", "-q:v", "4", dst)
        return dst if dst.stat().st_size else None
    except (RuntimeError, OSError):
        return None


class NotPlayable(Exception):
    """没法封装成 mp4，按普通文件发"""


async def clips(src, tmp, resume_at=0.0, resume_n=0):
    """逐段给出能发的视频。临时文件在取下一段时删掉"""
    try:
        info = await probe(src)
        v = next(s for s in info["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic"))
        dur = float(info["format"]["duration"])
    except (RuntimeError, StopIteration, KeyError, ValueError):
        raise NotPlayable from None
    if v["codec_name"] not in PLAYABLE or dur <= 0:
        raise NotPlayable
    audio, simple = audio_args(info["streams"])
    size = src.stat().st_size
    tmp.mkdir(parents=True, exist_ok=True)
    thumb = tmp / "thumb.jpg"

    ready = (simple and size <= C.LIMIT and src.suffix.lower() == ".mp4" and "mp4" in info["format"]["format_name"]
             and (v["codec_name"] != "hevc" or v.get("codec_tag_string") == "hvc1") and faststart(src))
    if ready and not resume_n:  # 本来就能直接播，原样发
        yield Clip(src, 1, 0, dur, dur, True, int(dur), v["width"], v["height"], await _thumb(src, thumb, dur * .1))
        thumb.unlink(missing_ok=True)
        return

    tag = ["-tag:v", "hvc1"] if v["codec_name"] == "hevc" else []
    whole = size <= C.LIMIT * 0.97 and not resume_n
    length = dur if whole else dur * C.LIMIT * 0.93 / size
    start, n = resume_at, resume_n
    while start < dur - 0.5 or n == 0:
        n += 1
        span = min(length, dur - start)
        out = tmp / "part.mp4"
        try:
            for _ in range(12):
                await _cut(src, out, start, span, audio, tag)
                if out.stat().st_size < C.LIMIT * 0.99:
                    break
                whole, span = False, span * 0.8  # 这一段码率偏高，切短一点重来
                length = span
            else:
                raise RuntimeError("视频切不到大小限制以内")
            got = await probe(out)
            pic = next(s for s in got["streams"] if s["codec_type"] == "video")
        except (RuntimeError, StopIteration) as e:
            log.warning("视频处理失败 %s: %s", src.name, e)
            out.unlink(missing_ok=True)
            if n == 1:
                raise NotPlayable from None
            raise RuntimeError(f"切第 {n} 段时出错：{e}") from None
        named = out.rename(tmp / (f"{src.stem}.mp4" if whole else f"{src.stem}.第{n}段.mp4"))
        try:
            yield Clip(named, n, start, start + span, dur, whole, int(float(got["format"]["duration"])),
                       pic["width"], pic["height"], await _thumb(named, thumb, span * .1))
        finally:
            named.unlink(missing_ok=True)
            thumb.unlink(missing_ok=True)
        start += span


def pack(files, root, dst):
    """很多小文件打成一个包（不压缩，只是归拢）"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_STORED, strict_timestamps=False) as z:
        for f in files:
            z.write(f, f.relative_to(root))


def slice_file(src, dst, k):
    """切出第 k 卷（从 0 数）"""
    left = C.LIMIT
    with open(src, "rb") as r, open(dst, "wb") as w:
        r.seek(k * C.LIMIT)
        while left and (buf := r.read(min(left, 8 << 20))):
            w.write(buf)
            left -= len(buf)
