"""从聊天文字里找磁力链接"""
import base64
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, quote

HEX = "[0-9a-fA-F]"
B32 = "[A-Za-z2-7]"
# 有些 app 复制出来的长链接中间会带换行或空格，所以每个字符后面允许一个空白
BTIH = re.compile(rf"btih:\s*((?:{HEX}\s?){{39}}{HEX}|(?:{B32}\s?){{31}}{B32})(?![0-9A-Za-z])", re.I)
MAGNET = re.compile(r"magnet:\?[^\s<>\"'`，。；、）】》」]+", re.I)
BARE = re.compile(rf"(?<![0-9A-Za-z])({HEX}{{40}})(?![0-9A-Za-z])")
URL = re.compile(r"https?://\S+", re.I)
INVISIBLE = re.compile("[\u200b-\u200f\u2060\ufeff\u00ad]")
FULLWIDTH = {c + 0xFEE0: c for c in [*range(48, 58), *range(65, 91), *range(97, 123), *map(ord, ":?=&%")]}


@dataclass
class Magnet:
    hash: str
    name: str = ""
    trackers: list = field(default_factory=list)

    def link(self, extra=()):
        out = f"magnet:?xt=urn:btih:{self.hash}"
        if self.name:
            out += "&dn=" + quote(self.name, safe="")
        return out + "".join("&tr=" + quote(t, safe="") for t in dict.fromkeys([*self.trackers, *extra]))


def normalize(h):
    """40 位十六进制或 32 位 base32 -> 小写十六进制"""
    h = re.sub(r"\s", "", h)
    return h.lower() if len(h) == 40 else base64.b32decode(h.upper()).hex()


def find(text):
    """返回按出现顺序去重后的 {hash: Magnet}。完整磁力、只有 btih:、只有 40 位哈希都认"""
    text = INVISIBLE.sub("", text or "").translate(FULLWIDTH).replace("&amp;", "&")
    hits = {}  # hash -> (位置, Magnet)
    for m in MAGNET.finditer(text):
        got = BTIH.search(m[0])
        if not got:
            continue
        params = parse_qsl(m[0].split("?", 1)[1])
        mag = Magnet(normalize(got[1]), next((v for k, v in params if k == "dn"), ""),
                     [v for k, v in params if k.startswith("tr") and re.match(r"(https?|udp|wss?)://", v)])
        old = hits.setdefault(mag.hash, (m.start(), mag))[1]
        old.name = old.name or mag.name
        old.trackers = list(dict.fromkeys(old.trackers + mag.trackers))
    for m in BTIH.finditer(text):
        h = normalize(m[1])
        hits.setdefault(h, (m.start(), Magnet(h)))
    # 单独的 40 位哈希。网址里的不算（多半是 git commit）
    for m in BARE.finditer(URL.sub(lambda u: " " * len(u[0]), text)):
        h = m[1].lower()
        hits.setdefault(h, (m.start(), Magnet(h)))
    return {h: mag for h, (_, mag) in sorted(hits.items(), key=lambda kv: kv[1][0])}


def only_v2(text):
    """只有 BT v2 哈希（btmh）的磁力，目前不支持"""
    return sum(1 for m in MAGNET.findall(text or "") if "btmh:" in m.lower() and not BTIH.search(m))
