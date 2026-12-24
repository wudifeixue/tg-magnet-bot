"""从截图里认磁力链接。

哈希有 40 位，认错一位就全废，而它本身又没有校验位。所以这里不只取一个最可能的结果，
而是用识别模型每一步的概率做「长度必须正好 40 位、只能是十六进制」的束搜索，给出几个候选。
后面拿候选去 BT 网络里问文件信息：只有真哈希能问到，等于自带校验。
"""
import base64
import logging
import re
import threading
from dataclasses import dataclass

import cv2
import numpy as np

log = logging.getLogger("ocr")
HEXS, B32S = "0123456789abcdef", "abcdefghijklmnopqrstuvwxyz234567"
# 形近字：模型认成左边时，按右边算
LOOKS = {"O": "0", "o": "0", "Q": "0", "l": "1", "I": "1", "i": "1", "|": "1", "!": "1", "L": "1", "s": "5", "S": "5",
         "z": "2", "Z": "2", "g": "9", "q": "9", "G": "6", "T": "7", "t": "f", "Б": "6", "З": "3", "О": "0", "о": "0",
         "а": "a", "А": "a", "В": "b", "с": "c", "С": "c", "е": "e", "Е": "e", "€": "e", "£": "e"}
LOOKS32 = {"0": "o", "1": "i", "8": "b", "9": "g", "|": "i", "!": "i"}
START = re.compile(r"b\s?[t7f]\s?[i1l!|j]\s?[hn]\s?[:;.,]?")
BEAM, MAX_CANDS = 48, 8


@dataclass
class Line:
    x: float
    y: float
    w: float
    h: float
    probs: np.ndarray  # 每一步 × 每个字符 的概率
    chars: list        # [(字符, 第几步)]


class Reader:
    def __init__(self):
        from rapidocr import RapidOCR
        self.eng = RapidOCR(params={"Global.log_level": "error", "Global.use_cls": False,
                                    "EngineConfig.onnxruntime.intra_op_num_threads": 2})
        self.det, self.rec = self.eng._load_det_model(), self.eng._load_rec_model()
        self.table = self.rec.postprocess_op.character  # 0 是空白符
        index = {}
        for k, c in enumerate(self.table):
            index.setdefault(c, k)
        self.cols = {name: self._columns(index, letters, looks)
                     for name, letters, looks in (("hex", HEXS, LOOKS), ("b32", B32S, LOOKS32))}
        self.lock = threading.Lock()

    @staticmethod
    def _columns(index, letters, looks):
        """每个目标字符对应模型输出里的哪些列：大小写算同一个，形近字打折扣算进来"""
        cols = []
        for c in letters:
            own = [(index[x], 1.0) for x in {c, c.upper()} if x in index]
            own += [(index[x], 0.6) for x, to in looks.items() if to == c and x in index and x.lower() not in letters]
            cols.append(own)
        return cols

    def lines(self, img):
        img, record = self.eng.preprocess_img(img)
        crops, det = self.eng.detect_and_crop(img, record)
        out = []
        for box, crop in zip(det.boxes, crops):
            probs = self._run(crop)
            best = probs.argmax(1)
            keep = [t for t in range(len(best)) if best[t] and (t == 0 or best[t] != best[t - 1])]
            chars = [(self.table[best[t]], t) for t in keep]
            if chars:
                (x0, y0), (x1, y1) = box.min(0), box.max(0)
                out.append(Line(x0, y0, x1 - x0, y1 - y0, probs, chars))
        return out

    def _run(self, crop):
        ratio = max(crop.shape[1] / crop.shape[0], 320 / 48)
        return self.rec.session(self.rec.resize_norm_img(crop, ratio)[None].astype(np.float32))[0]

    def read(self, data):
        """图片字节 -> (磁力列表, 没截全的条数)。每条磁力是 [(哈希, 可信度), …]，按可信度从高到低"""
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("图片打不开")
        with self.lock:
            lines = self.lines(img)
        found, cut = [], 0
        for block in blocks(lines):
            got, short = self._scan(block)
            found += got
            cut += short
        return found, cut

    def _scan(self, block):
        """在一段（可能换行的）文字里找磁力"""
        flat = [(c, li, t) for li, ln in enumerate(block) for c, t in ln.chars]
        text = "".join(c if len(c) == 1 else "?" for c, _, _ in flat).lower().replace("：", ":")
        spans = [(m.end(), True) for m in START.finditer(text)]
        used = [(a - 25, a + 45) for a, _ in spans]
        # 没有 btih: 前缀、单独一串 40 位哈希的
        for m in re.finditer(r"[0-9a-foilsqgz]{39,41}", text):
            clear = (m.start() == 0 or not text[m.start() - 1].isalnum()) and not text[m.end():m.end() + 1].isalnum()
            if clear and sum(c in HEXS for c in m[0]) >= 36 and not any(a <= m.start() <= b for a, b in used):
                spans.append((m.start(), False))
        out, cut = [], 0
        for start, prefixed in sorted(spans):
            end = start
            while end < len(text) and (text[end].isascii() and text[end].isalnum() or text[end] in "|! "):
                if text.startswith("magnet", end):
                    break
                end += 1
            body = text[start:end].replace(" ", "")
            if len(body) < 30:
                cut += prefixed and len(body) >= 6
                continue
            hexish = sum(c in HEXS or c in LOOKS for c in body[:40]) / min(len(body), 40)
            kind, size = ("b32", 32) if hexish < .85 and len(body) < 37 else ("hex", 40)
            if len(body) < size - 3:
                cut += prefixed
                continue
            cands = self._decode(block, flat, start, end, kind, size)
            if cands:
                out.append(cands)
        return out, cut

    def _decode(self, block, flat, start, end, kind, size):
        """把哈希跨越的几行概率接起来做束搜索"""
        end = min(end, start + size + 4)
        pieces = []
        for li in range(flat[start][1], flat[end - 1][1] + 1):
            ts = [t for _, l, t in flat[start:end] if l == li]
            if not ts:
                continue
            probs = block[li].probs
            before = [t for _, l, t in flat[:start] if l == li]
            after = [t for _, l, t in flat[end:] if l == li]
            a = (before[-1] + 1) if before else 0
            b = after[0] if after else len(probs)
            pieces.append(self._squeeze(probs[a:b], self.cols[kind]))
            pieces.append(np.array([[1.0] + [0.0] * len(self.cols[kind])]))  # 换行处断开，免得两行首尾相同的字符被并掉
        cands = beam(np.concatenate(pieces), size)
        letters = HEXS if kind == "hex" else B32S
        out = {}
        for ids, p in cands:
            s = "".join(letters[i] for i in ids)
            h = s if kind == "hex" else base64.b32decode(s.upper()).hex()
            out[h] = out.get(h, 0) + p
        return sorted(out.items(), key=lambda kv: -kv[1])[:MAX_CANDS]

    @staticmethod
    def _squeeze(probs, cols):
        """全字表的概率 -> 只剩 [空白, 目标字符…]"""
        out = np.empty((len(probs), len(cols) + 1))
        out[:, 0] = probs[:, 0]
        for k, own in enumerate(cols, 1):
            out[:, k] = sum(probs[:, c] * w for c, w in own)
        out += 1e-5
        return out / out.sum(1, keepdims=True)


def beam(p, size):
    """CTC 前缀束搜索，只留长度正好为 size 的结果"""
    beams = {(): (1.0, 0.0)}  # 前缀 -> (以空白结尾, 以字符结尾)
    for row in p:
        nxt = {}
        live = [k for k in range(1, len(row)) if row[k] > 1e-3]
        for pre, (pb, pn) in beams.items():
            b, n = nxt.get(pre, (0.0, 0.0))
            nxt[pre] = (b + (pb + pn) * row[0], n + (pn * row[pre[-1] + 1] if pre else 0.0))
            if len(pre) == size:
                continue
            for k in live:
                new = pre + (k - 1,)
                b, n = nxt.get(new, (0.0, 0.0))
                nxt[new] = (b, n + (pb if pre and pre[-1] == k - 1 else pb + pn) * row[k])
        top = sorted(nxt.items(), key=lambda kv: -sum(kv[1]))[:BEAM]
        total = sum(sum(v) for _, v in top)
        beams = {k: (b / total, n / total) for k, (b, n) in top}
    done = [(pre, sum(v)) for pre, v in beams.items() if len(pre) == size]
    total = sum(v for _, v in done)
    return [(pre, v / total) for pre, v in done] if total else []


def blocks(lines):
    """把上下紧挨、左边对齐的行接成一段，长链接换行后才能拼回来"""
    left = sorted(lines, key=lambda l: (l.y, l.x))
    out = []
    while left:
        chain = [left.pop(0)]
        while True:
            a = chain[-1]
            near = [b for b in left if 0 < b.y - a.y < 2.2 * max(a.h, b.h) and abs(b.x - a.x) < 1.2 * a.h
                    and .6 < b.h / a.h < 1.7]
            if not near:
                break
            nxt = min(near, key=lambda b: b.y)
            chain.append(nxt)
            left.remove(nxt)
        out.append(chain)
    return out
