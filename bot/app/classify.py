"""归类、挑出该发的文件、把标题里的广告去掉"""
import re
from collections import Counter
from pathlib import PurePosixPath

TYPES = {
    "video": "mp4 mkv avi mov m4v ts m2ts mts flv webm wmv mpg mpeg rmvb rm vob 3gp ogv",
    "audio": "mp3 flac m4a wav ape ogg opus aac wma dsf dff m4b cue",
    "image": "jpg jpeg png gif webp bmp tif tiff heic avif psd",
    "book": "pdf epub mobi azw azw3 djvu cbz cbr fb2",
    "app": "exe msi dmg pkg apk iso img xapk ipa deb rpm appimage nsp xci",
    "archive": "zip rar 7z tar gz xz bz2 zst 001",
    "sub": "srt ass ssa sub idx vtt sup",
}
KIND = {"." + e: k for k, es in TYPES.items() for e in es.split()}
LINKS = {".url", ".lnk", ".website", ".webloc", ".desktop"}
# 视频种子里的这些基本都是广告或病毒
VIDEO_JUNK = LINKS | {".html", ".htm", ".mht", ".mhtml", ".chm", ".exe", ".msi", ".apk", ".bat", ".cmd", ".scr", ".com",
                      ".vbs", ".js", ".ps1", ".jar"}
SMALL_EXTRA = {".txt", ".nfo", ".md", ".sfv", ".md5", ".torrent"}
ICON = {"电影": "🎬", "剧集": "📺", "动漫": "🌸", "视频": "🎞", "音乐": "🎵", "图片": "🖼", "电子书": "📚", "软件": "💿",
        "压缩包": "📦", "其他": "📄"}
ORDER = list(ICON)

EPISODE = re.compile(r"S\d{1,2}[ ._-]?E\d{1,3}|\bS\d{2}\b|\bEP?\d{2,3}\b|\bSeason[ ._]?\d|第\s*[\d一二三四五六七八九十百]+\s*[集季回]|"
                     r"[全共]\s*\d+\s*集", re.I)
ANIME = re.compile(r"^\[[^\]]+\].*(\[\d{2,3}(v\d|\s*END)?\]|\s-\s\d{2,3}\b)|字幕组|字幕社|字幕組|动漫|動漫|动画|番剧|新番|\bOVA\b|"
                   r"第\s*\d+\s*[话話]", re.I)
MOVIE = re.compile(r"(?<!\d)(19[3-9]\d|20[0-4]\d)(?!\d)")
QUALITY = re.compile(r"2160p|1080[pi]|720p|480p|\b4K\b|Blu-?Ray|BD-?Rip|WEB-?DL|WEB-?Rip|HDTV|REMUX|DVD-?Rip|HD-?Rip|[xh]\.?26[45]|HEVC",
                     re.I)
TLD = "com|net|org|cc|la|xyz|me|tv|vip|top|club|info|co|in|to|cn|site|live|pw|win|us|ws|app|icu|fun|link|one|pro|biz"
SITE = rf"(?:https?://)?(?:[\w-]+\.)+(?:{TLD})(?![\w.])"


def ext(name):
    return PurePosixPath(name).suffix.lower()


def kind(name):
    return KIND.get(ext(name), "other")


def is_padding(name):
    return "_____padding_file" in name or "/.pad/" in "/" + name


def natural(s):
    """第 2 集排在第 10 集前面"""
    return [(0, int(x), "") if x.isdigit() else (1, 0, x.lower()) for x in re.split(r"(\d+)", s) if x]


def main_kind(files):
    """按体积看这个种子主要是什么"""
    by = Counter()
    for name, size in files:
        if not is_padding(name):
            by[kind(name)] += size
    return by.most_common(1)[0][0] if by else "other"


def wanted(files):
    """[(路径, 大小)] -> 每个文件要不要发。只丢广告、空文件和视频种子里的零碎，其余都发"""
    video = main_kind(files) == "video"
    out = []
    for name, size in files:
        e = ext(name)
        junk = not size or is_padding(name) or e in LINKS
        if video:
            junk = junk or e in VIDEO_JUNK or (size < 5 << 20 and (e in SMALL_EXTRA or kind(name) == "image"))
        out.append(not junk)
    return out if any(out) else [size > 0 and not is_padding(n) for n, size in files]


def category(name, files):
    main = main_kind(files)
    if main != "video":
        return {"audio": "音乐", "image": "图片", "book": "电子书", "app": "软件", "archive": "压缩包"}.get(main, "其他")
    videos = [n for n, _ in files if kind(n) == "video"]
    names = [name] + [PurePosixPath(n).name for n in videos]
    if any(ANIME.search(n) for n in names):
        return "动漫"
    numbered = [n for n in names[1:] if re.match(r"\D{0,3}\d{1,3}\D", n)]
    if any(EPISODE.search(n) for n in names) or len(numbered) >= 4:
        return "剧集"
    if "电影" in name or (len(videos) <= 3 and any(MOVIE.search(n) and QUALITY.search(n) for n in names)):
        return "电影"
    return "视频"


def clean(name):
    """去掉标题里的网址广告和扩展名"""
    s = PurePosixPath(name).stem if kind(name) != "other" else name
    s = re.sub(rf"[\[【(（][^\[\]【】()（）]*{SITE}[^\[\]【】()（）]*[\]】)）]", " ", s, flags=re.I)
    s = re.sub(rf"^\s*{SITE}\s*[-_@—–~ ]+", "", s, flags=re.I)
    s = re.sub(rf"[-_@—–~ ]+{SITE}\s*$", "", s, flags=re.I)
    s = re.sub(r"\s{2,}", " ", s).strip(" .-_@")
    return s or name


def safe(name, limit=120):
    """能当文件名的版本，按字节截断（中文一个字占 3 字节）"""
    s = re.sub(r'[\x00-\x1f/\\:*?"<>|]+', " ", name).strip(" .") or "未命名"
    return s.encode()[:limit].decode(errors="ignore").strip(" .") or "未命名"


def human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {u}" if u in ("B", "KB") else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.2f} TB"


def clock(sec):
    sec = int(sec)
    h, m, s = sec // 3600, sec // 60 % 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def left(sec):
    """剩余时间，说人话"""
    if not 0 < sec < 86400 * 30:
        return ""
    if sec < 90:
        return "不到 2 分钟"
    return f"{sec / 60:.0f} 分钟" if sec < 5400 else f"{sec / 3600:.1f} 小时"
