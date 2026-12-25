"""把下好的东西发到群里；发过的直接用 file_id 重发，不花流量"""
import asyncio
import logging
import shutil
import time
from collections import Counter

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNetworkError, TelegramServerError
from aiogram.types import FSInputFile, ReplyParameters

from . import classify as K, config as C, db, media
from .telegram import UPLOAD_TIMEOUT, attach, call

log = logging.getLogger("sender")
PACK_OVER = 10  # 视频以外的文件超过这么多个，就打成一个 zip 发，免得刷屏
PACK_OVER_VIDEO = 3  # 视频种子里附带的，多半是各种语言的字幕
PACK_OVER_AUDIO = 30


def plan(j):
    """一个任务要发哪些：[(方式, [文件…])]"""
    listed = db.files(j)
    files = sorted((n for n, _, want in listed if want), key=K.natural)
    videos = [n for n in files if K.kind(n) == "video"]
    rest = [n for n in files if K.kind(n) != "video"]
    if all(K.kind(n) == "audio" for n in rest):
        limit = PACK_OVER_AUDIO
    elif K.main_kind([(n, s) for n, s, _ in listed]) == "video":
        limit = PACK_OVER_VIDEO
    else:
        limit = PACK_OVER
    out = [("video", [n]) for n in videos]
    return out + ([("zip", rest)] if len(rest) > limit else [("file", [n]) for n in rest])


def fits(j):
    """当前的单文件上限发不发得了（云端 API 只有 50 MB）"""
    sizes = {n: s for n, s, _ in db.files(j)}
    return C.LOCAL or all(sum(sizes[n] for n in names) <= C.LIMIT for _, names in plan(j))


class Sender:
    def __init__(self, bot):
        self.bot = bot
        self.now = {}  # hash -> (第几个, 共几个)
        self.wake = asyncio.Event()
        self.strikes = Counter()

    async def loop(self):
        while True:
            # 重发很快，插到前面
            i = db.one("SELECT * FROM items WHERE state='resend' ORDER BY id LIMIT 1")
            j = None if i else db.one("SELECT * FROM jobs WHERE state='sending' ORDER BY finished LIMIT 1")
            try:
                if i:
                    await self.resend(i)
                elif j:
                    await self.post(j)
                else:
                    self.wake.clear()
                    try:
                        await asyncio.wait_for(self.wake.wait(), 2)
                    except TimeoutError:
                        pass
            except (TelegramNetworkError, TelegramServerError) as e:
                log.warning("连不上 Telegram，过会儿接着发：%s", e)
                await asyncio.sleep(15)
            except Exception as e:
                log.exception("发送出错")
                self._strike(i, j, e)
                await asyncio.sleep(5)

    def _strike(self, i, j, e):
        """同一个任务连着出三次怪错就放弃它，别把后面的都堵住"""
        key = f"item{i['id']}" if i else j["hash"]
        self.strikes[key] += 1
        if self.strikes[key] < 3:
            return
        del self.strikes[key]
        if i:
            db.set_item(i["id"], state="dead")
        else:
            db.set_job(j["hash"], state="failed", error=f"发送出错：{e}"[:300], used=time.time())

    # ---------- 首次发送 ----------
    async def post(self, j):
        h = j["hash"]
        if not fits(j):
            db.set_job(h, state="held")
            return
        root, tmp = C.DOWNLOADS / j["dir"], C.TMP / h[:12]
        units, errors = plan(j), []
        self.reply = self._reply_for(h)
        try:
            for k, (how, names) in enumerate(units, 1):
                if db.job(h)["state"] != "sending":  # 中途被取消
                    return
                self.now[h] = (k, len(units))
                try:
                    if how == "video":
                        await self._video(j, root, names[0], tmp)
                    elif how == "file":
                        await self._file(j, root / names[0], names[0], tmp)
                    else:
                        z = tmp / (K.safe(j["title"], 100) + ".zip")
                        await asyncio.to_thread(media.pack, [root / n for n in names], root, z)
                        what = "字幕" if all(K.kind(n) == "sub" for n in names) else "文件"
                        await self._file(j, z, z.name, tmp, f"{len(names)} 个{what}打包")
                except (TelegramNetworkError, TelegramServerError):
                    raise  # Telegram 连不上：状态不变，过会儿接着发
                except (OSError, RuntimeError, TelegramAPIError) as e:
                    log.warning("发送失败 %s: %r", names[0], e)
                    errors.append(f"{names[0].split('/')[-1]}：{e}")
        finally:
            self.now.pop(h, None)
            shutil.rmtree(tmp, ignore_errors=True)
        if db.job(h)["state"] != "sending":
            return
        if errors:
            db.set_job(h, state="failed", error=f"{len(errors)} 个文件没发出去：{errors[0]}"[:300])
        else:
            db.set_job(h, state="done", error=None, used=time.time())

    @staticmethod
    def _reply_for(h):
        """只要了这一个、或者那批早就结束了：第一条直接回复当时的消息，好让对方知道"""
        b = db.one("SELECT b.*, (SELECT count(*) FROM items WHERE batch=b.id) n FROM items i JOIN batches b ON b.id=i.batch "
                   "WHERE i.hash=? AND i.state='job' ORDER BY i.id DESC LIMIT 1", h)
        return b["trigger"] if b and b["chat"] == C.GROUP and (b["closed"] or b["n"] == 1) else None

    def _caption(self, j, name, *info):
        """标题 / 单个文件名 / 时长大小 / 分类标签"""
        own = K.clean(name.split("/")[-1])
        head = [j["title"]] if own in j["title"] or len(plan(j)) == 1 else [own, "📁 " + j["title"]]
        tail = " · ".join(x for x in info if x)
        return "\n".join([*(x[:300] for x in head), f"{tail}  #{j['category']}".strip()])[:1020]

    async def _video(self, j, root, name, tmp):
        done = [r["piece"] for r in db.q("SELECT piece FROM sent WHERE hash=?", j["hash"])]
        if name + "@end" in done:
            return
        if any(p.startswith(name + "#") for p in done):  # 之前就是按普通文件发的，接着发剩下的分卷
            return await self._file(j, root / name, name, tmp)
        ends = [float(p.rsplit("@", 1)[1]) for p in done if p.startswith(name + "@")]  # 断点续发
        src = root / name
        try:
            async for c in media.clips(src, tmp, max(ends, default=0.0), len(ends)):
                size = c.path.stat().st_size
                part = "" if c.whole else f"第 {c.n} 段 {K.clock(c.start)}–{K.clock(c.end)}，全长"
                cap = self._caption(j, name, f"{part} {K.clock(c.total)}".strip(), K.human(size),
                                    f"{min(c.width, c.height)}p")
                last = c.end >= c.total - 0.5
                await self._send("video", j, name + ("@end" if last else f"@{c.end:.3f}"), size, cap, attach(c.path),
                                 supports_streaming=True, duration=c.duration, width=c.width, height=c.height,
                                 thumbnail=FSInputFile(c.thumb) if c.thumb else None)
        except media.NotPlayable:
            await self._file(j, src, name, tmp)

    async def _file(self, j, path, name, tmp, info=""):
        size = path.stat().st_size
        parts = max(1, -(-size // C.LIMIT))
        for k in range(parts):
            piece = f"{name}#{k}"
            if db.one("SELECT 1 FROM sent WHERE hash=? AND piece=?", j["hash"], piece):
                continue
            if parts == 1:
                await self._send("document", j, piece, size, self._caption(j, name, info, K.human(size)), attach(path))
                continue
            tmp.mkdir(parents=True, exist_ok=True)
            vol = tmp / f"{path.name}.{k + 1:03d}"
            await asyncio.to_thread(media.slice_file, path, vol, k)
            try:
                cap = self._caption(j, name, info, f"分卷 {k + 1}/{parts}，全下完用 7-Zip 打开 .001")
                await self._send("document", j, piece, vol.stat().st_size, cap, attach(vol))
            finally:
                vol.unlink(missing_ok=True)

    async def _send(self, how, j, piece, size, caption, file, **kw):
        m = await call(getattr(self.bot, f"send_{how}"), C.GROUP, file, caption=caption, group=True,
                       message_thread_id=self._thread(j["hash"]), reply_parameters=self._take_reply(),
                       request_timeout=UPLOAD_TIMEOUT, **kw)
        db.add_traffic("tg", size)
        kind, f = next((k, getattr(m, k)) for k in ("video", "audio", "animation", "voice", "document") if getattr(m, k, None))
        db.run("INSERT OR REPLACE INTO sent VALUES(?,?,(SELECT coalesce(max(seq),0)+1 FROM sent WHERE hash=?),?,?,?,?)",
               j["hash"], piece, j["hash"], kind, f.file_id, caption, m.message_id)
        db.run("UPDATE items SET msg=? WHERE hash=? AND state='job' AND msg IS NULL", m.message_id, j["hash"])

    def _take_reply(self):
        r, self.reply = self.reply, None
        return ReplyParameters(message_id=r, allow_sending_without_reply=True) if r else None

    @staticmethod
    def _thread(h):
        b = db.one("SELECT b.* FROM items i JOIN batches b ON b.id=i.batch WHERE i.hash=? AND b.chat=? ORDER BY i.id DESC", h, C.GROUP)
        return b["thread"] if b else None

    # ---------- 重发 ----------
    async def resend(self, i):
        h, first = i["hash"], None
        b = db.one("SELECT b.*, (SELECT count(*) FROM items WHERE batch=b.id) n FROM batches b WHERE id=?", i["batch"])
        in_group = b["chat"] == C.GROUP
        self.reply = b["trigger"] if in_group and b["n"] == 1 else None
        for r in db.q("SELECT * FROM sent WHERE hash=? ORDER BY seq", h):
            if db.one("SELECT state FROM items WHERE id=?", i["id"])["state"] != "resend":
                return  # 中途被取消
            try:
                m = await call(getattr(self.bot, f"send_{r['kind']}"), C.GROUP, r["file_id"], caption=r["caption"], group=True,
                               message_thread_id=b["thread"] if in_group else None, reply_parameters=self._take_reply())
            except TelegramBadRequest as e:
                log.warning("file_id 失效，重新来过 %s: %s", h, e)
                db.run("DELETE FROM sent WHERE hash=?", h)
                again(h, i["id"])
                return
            first = first or m.message_id
        db.set_item(i["id"], state="resent", msg=first)
        db.set_job(h, used=time.time())


def again(h, item):
    """这个种子得重新弄一遍：文件还在就直接发，不在就重新下"""
    j = db.job(h)
    if j and j["complete"] and j["on_disk"]:
        db.set_job(h, state="sending", error=None)
        db.set_item(item, state="job", hash=h)
    else:
        db.run("DELETE FROM jobs WHERE hash=?", h)
        db.set_item(item, state="finding", hash=None, cold=0, added=time.time())
