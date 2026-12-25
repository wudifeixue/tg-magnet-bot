"""看懂群里的消息：谁 @ 了 bot、要的是哪些磁力。

转发聊天记录时，Telegram 会把它拆成一条条单独的消息，附言（@bot）是最先到的那条。所以：
- @ 之后等消息停下来再一起处理，附言后面跟着转发的都算进来
- @ 之前同一个人刚发的也算
- 回复某条消息并 @bot，就处理那条
"""
import asyncio
import json
import logging
import re
import time
from collections import deque
from pathlib import Path

from aiogram.exceptions import TelegramAPIError

from . import config as C, db, magnets
from .engine import join
from .telegram import call

log = logging.getLogger("intake")
TEXT_FILES = {".txt", ".md", ".html", ".htm", ".json", ".csv", ".log"}
WANT = re.compile(r"上面|以上|楼上|前面|刚才|刚刚|这些|这个|这几|全部|都要|下载|下一下|都下|帮.{0,4}下|搬|拉一下|download|\bdl\b", re.I)
STATUS = re.compile(r"^(进度|状态|到哪了|下到哪|怎么样了|好了吗|好了没|status)", re.I)
CANCEL = re.compile(r"^(取消|停下|停止|不要了|别下了|cancel|stop)\s*([\d\s,，、]*)$", re.I)
HELP = re.compile(r"^(帮助|怎么用|用法|help|\?|？)$", re.I)
GUIDE = """把磁力链接发给我，我下载好会逐个发到群里。

• 群里 @我，附上磁力链接或截图，一次几十个也行
• 把聊天记录转发到群里并 @我，我自己从里面挑磁力
• 回复别人的消息并 @我，就下那条里的
• 私聊我也行，下好了照样发到群里
• 以前下过的会直接重发

@我 说「进度」看进度，说「取消」停掉你那批，「取消 3 5」只停第 3 和第 5 个"""


def text_of(m):
    parts = [m.text or m.caption or ""]
    parts += [e.url for e in (m.entities or m.caption_entities or []) if e.url]
    return "\n".join(parts)


def image_of(m):
    if m.photo:
        return m.photo[-1].file_id
    d = m.document
    if d and (d.mime_type or "").startswith("image/") and (d.file_size or 0) < 20 << 20:
        return d.file_id


def textfile_of(m):
    d = m.document
    if d and Path(d.file_name or "").suffix.lower() in TEXT_FILES and (d.file_size or 0) < 5 << 20:
        return d.file_id


def useful(m):
    """里面可能有磁力：图片、文本文件，或者文字里就有"""
    return bool(image_of(m) or textfile_of(m) or magnets.find(text_of(m)))


def who(m):
    return m.sender_chat.id if m.sender_chat else m.from_user.id if m.from_user else 0


class Pending:
    """正在收集的一批消息"""

    def __init__(self, trigger, quiet):
        self.trigger, self.quiet = trigger, quiet  # quiet：不是直接 @ 的，没找到东西就别出声
        self.msgs = {}   # message_id -> (消息, 是不是明确要处理的)
        self.timer = None
        self.since = time.monotonic()

    def add(self, m, explicit=True):
        self.msgs[m.message_id] = (m, explicit or self.msgs.get(m.message_id, (0, False))[1])


class Intake:
    def __init__(self, bot, me, panel, engine):
        self.bot, self.me, self.panel, self.engine = bot, me, panel, engine
        self.recent = deque(maxlen=500)  # 群里最近的消息
        self.used = deque(maxlen=5000)   # 已经处理过的，免得同一条下两遍
        self.open, self.attention, self.members = {}, {}, {}
        self.reader = None
        self.sees_all = True  # 看不看得到没 @ 我的消息
        self.tasks = set()

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    # ---------- 收消息 ----------
    async def on_message(self, m):
        group = m.chat.id == C.GROUP
        if not group and (m.chat.type != "private" or not await self.allowed(m)):
            return
        key, now = (m.chat.id, who(m)), time.monotonic()
        if group:
            self.recent.append((now, m))
        called = not group or self.mentioned(m)
        replied = group and self.is_me(m.reply_to_message)
        if (called or replied) and not magnets.find(text_of(m)) and await self.talk(m):
            return
        if called:
            p = self.open.get(key)
            if not p:
                p = self.open[key] = Pending(m, quiet=False)
            p.quiet = False
            p.add(m)
            r = m.reply_to_message
            target = r and not self.is_me(r) and useful(r)
            if target:  # 指名要处理那一条
                p.add(r)
                self.album(p, r)
            if group:
                self.album(p, m)
                for t, x in self.recent:
                    if not target and now - t < C.LOOKBACK and who(x) == key[1] and (x.chat.id, x.message_id) not in self.used:
                        p.add(x, explicit=False)
                self.attention[key] = now + C.ATTENTION
        elif (replied or key in self.open or self.attention.get(key, 0) > now) and useful(m):
            p = self.open.get(key)
            if not p:
                p = self.open[key] = Pending(m, quiet=True)
            p.add(m)
        else:
            return
        if p.timer:
            p.timer.cancel()
        wait = C.QUIET if now - p.since < 60 else 0
        p.timer = self.spawn(self.later(key, p, wait))

    def album(self, p, m):
        """一组图片里只有一张带文字，把同组的都带上"""
        if m.media_group_id:
            for _, x in self.recent:
                if x.media_group_id == m.media_group_id:
                    p.add(x)

    async def later(self, key, p, wait):
        await asyncio.sleep(wait)
        self.open.pop(key, None)
        try:
            await asyncio.shield(self.spawn(self.process(p)))
        except Exception:
            log.exception("处理消息出错")

    def is_me(self, m):
        return bool(m and m.from_user and m.from_user.id == self.me.id)

    def mentioned(self, m):
        """有没有 @ 我"""
        text = (m.text or m.caption or "").lower()
        if f"@{self.me.username.lower()}" in text:
            return True
        return any(e.type == "text_mention" and e.user and e.user.id == self.me.id for e in (m.entities or m.caption_entities or []))

    async def check_rights(self, *_):
        """群管理员或关了隐私模式，才收得到别人转发的消息"""
        c = await self.bot.get_chat_member(C.GROUP, self.me.id)
        self.sees_all = bool(self.me.can_read_all_group_messages) or c.status == "administrator"
        if self.sees_all:
            log.info("能看到群里的全部消息")
        else:
            log.warning("bot 不是群管理员：Telegram 只保证它收得到 /命令 和对它的回复，群里的磁力和转发的聊天记录可能看不到")

    async def allowed(self, m):
        """私聊只服务群成员，不然全网谁都能拿这台服务器下东西"""
        uid, now = m.from_user.id, time.monotonic()
        ok, until = self.members.get(uid, (False, 0))
        if until < now:
            try:
                c = await self.bot.get_chat_member(C.GROUP, uid)
                ok = c.status in ("creator", "administrator", "member") or bool(getattr(c, "is_member", False))
            except TelegramAPIError as e:
                log.info("查不到 %s 是不是群成员：%s", uid, e)
                ok = False
            self.members[uid] = (ok, now + (600 if ok else 30))
        if not ok:
            await call(self.bot.send_message, m.chat.id, "我只给群成员用。你在群里的话，直接在群里 @我 就行。")
        return ok

    async def admin(self, uid):
        try:
            return (await self.bot.get_chat_member(C.GROUP, uid)).status in ("creator", "administrator")
        except TelegramAPIError:
            return False

    # ---------- 对话 ----------
    async def talk(self, m):
        """不带磁力的几句固定话。返回 True 表示已经答完"""
        said = re.sub(rf"@{re.escape(self.me.username)}", "", m.text or "", flags=re.I).strip()
        said = re.sub(r"^/(\w+)", r"\1", said)
        if HELP.match(said) or said == "start":
            await self.reply(m, GUIDE)
        elif STATUS.match(said):
            await self.reply(m, self.panel.status(), html=True)
        elif c := CANCEL.match(said):
            await self.cancel(m, [int(x) for x in re.findall(r"\d+", c[2])])
        else:
            return False
        return True

    async def reply(self, m, text, html=False):
        await call(m.reply, text, group=m.chat.id < 0, parse_mode="HTML" if html else None, disable_web_page_preview=True)

    async def cancel(self, m, numbers):
        r, uid = m.reply_to_message, who(m)
        b = r and db.one("SELECT * FROM batches WHERE chat=? AND panel=?", m.chat.id, r.message_id)
        b = b or db.one("SELECT * FROM batches WHERE chat=? AND user=? AND closed=0 ORDER BY id DESC", m.chat.id, uid)
        if not b:
            return await self.reply(m, "你现在没有在跑的任务。要停别人的，回复那条进度消息说「取消」（限管理员）。")
        if b["user"] != uid and not await self.admin(uid):
            return await self.reply(m, "这是别人的任务，只有他自己或管理员能取消。")
        await self.reply(m, f"取消了 {await self.stop(b['id'], numbers)} 个")

    async def stop(self, bid, numbers=()):
        n = 0
        for i in db.q("SELECT * FROM items WHERE batch=? AND state IN('finding','job','resend') ORDER BY pos", bid):
            j = db.job(i["hash"]) if i["state"] == "job" else None
            if (numbers and i["pos"] not in numbers) or (j and j["state"] in ("done", "failed", "cancelled")):
                continue
            await self.engine.cancel(i)
            n += 1
        return n

    async def on_button(self, c):
        act, _, arg = (c.data or "").partition(":")
        note, uid = None, c.from_user.id
        if act == "x":
            b = db.one("SELECT * FROM batches WHERE id=?", int(arg))
            if b and (b["user"] == uid or await self.admin(uid)):
                note = f"取消了 {await self.stop(b['id'])} 个"
            else:
                note = "只有发起的人或管理员能取消"
        elif act in ("y", "n"):
            if not await self.admin(uid):
                return await c.answer("要群管理员来点", show_alert=True)
            if act == "y":
                note = "好，开始下" if self.engine.approve(arg) else "这个已经处理过了"
            else:
                for i in db.q("SELECT * FROM items WHERE hash=? AND state='job'", arg):
                    await self.engine.cancel(i)
                note = "好，不下了"
            try:
                await c.message.edit_reply_markup(reply_markup=None)
            except TelegramAPIError:
                pass
        await c.answer(note)

    # ---------- 找磁力 ----------
    async def process(self, p):
        msgs = [p.msgs[k] for k in sorted(p.msgs)]
        self.used.extend((m.chat.id, m.message_id) for m, _ in msgs)
        found, v2 = {}, 0
        for m, _ in msgs:
            text = text_of(m)
            if f := textfile_of(m):
                text += "\n" + (await self.download(f)).decode(errors="replace")
            found |= {h: x for h, x in magnets.find(text).items() if h not in found}
            v2 += magnets.only_v2(text)
        images = [(image_of(m), sure) for m, sure in msgs if image_of(m)]
        if not found and not images and not p.quiet and p.trigger.chat.id == C.GROUP and WANT.search(text_of(p.trigger)):
            # “@bot 把上面的都下了”：往前找别人发的
            now = time.monotonic()
            for t, m in self.recent:
                if now - t < C.LOOKBACK and (m.chat.id, m.message_id) not in self.used and (got := magnets.find(text_of(m))):
                    found |= got
                    self.used.append((m.chat.id, m.message_id))
        if not found and not images:
            if not p.quiet:
                await self.reply(p.trigger, self.nothing(p, v2))
            return

        read = None
        if not found and (p.quiet or not any(sure for _, sure in images)):
            read = await self.read_all(images)  # 没人明确说要处理这些图：先悄悄看，有磁力才出声
            if not read[0]:
                if not p.quiet:
                    await self.reply(p.trigger, self.nothing(p, v2))
                return
        t = p.trigger
        bid = db.run("INSERT INTO batches(chat,thread,trigger,user,busy,note,added) VALUES(?,?,?,?,?,?,?)", t.chat.id,
                     t.message_thread_id if t.is_topic_message else None, t.message_id, who(t), int(bool(images and not read)),
                     f"🔎 正在看 {len(images)} 张截图" if images and not read else "", time.time()).lastrowid
        for h, mag in found.items():
            add_item(bid, [h], mag.link(), mag.name or h[:12] + "…")
        await self.panel.open(bid)
        try:
            cands, blank, cut = read or await self.read_all(images, bid)
        finally:
            db.set_batch(bid, busy=0, note="")
        for c in cands:
            add_item(bid, c, "", c[0][:12] + "…", ocr=1)
        note = [f"有 {blank} 张图里没找到磁力"] if blank else []
        note += [f"截图里有 {cut} 条磁力没截全，认不了"] if cut else []
        note += [f"有 {v2} 条是纯 BT v2 磁力，暂时下不了"] if v2 else []
        db.set_batch(bid, note="；".join(note))
        if not db.one("SELECT 1 FROM items WHERE batch=?", bid):
            b = db.one("SELECT * FROM batches WHERE id=?", bid)
            db.set_batch(bid, closed=1)
            await self.panel.edit(b, "；".join(note) + "。\n最好直接发文字版磁力，或者截清楚、截完整一点。")

    def nothing(self, p, v2):
        if v2:
            return "这是纯 BT v2 磁力，暂时下不了。"
        text = "没看到磁力链接。"
        if p.trigger.chat.id != C.GROUP:
            text += "把磁力、截图或聊天记录发给我就行。"
        else:
            text += "把磁力、截图或聊天记录发过来就行，两分钟内不用再 @我。" if self.sees_all else \
                "把磁力或截图和 @我 放在同一条消息里，或者回复那条消息 @我。\n（要让我看懂转发的聊天记录，请群主把我设成管理员）"
        return text

    async def read_all(self, images, bid=None):
        """认一批截图 -> ([候选哈希…], 没磁力的张数, 没截全的条数)。认出一张就先入库一张"""
        out, blank, cut = [], 0, 0
        for k, (fid, sure) in enumerate(images, 1):
            try:
                data = await self.download(fid)
                found, short = await asyncio.to_thread(self.read, data)
            except Exception as e:
                log.warning("截图处理失败：%r", e)
                found, short = [], 0
            got = [[h for h, p in c if p > 1e-4] or [c[0][0]] for c in found]
            blank += sure and not got and not short
            cut += short
            if bid:
                for c in got:
                    add_item(bid, c, "", c[0][:12] + "…", ocr=1)
                left = len(images) - k
                db.set_batch(bid, note=f"🔎 还有 {left} 张截图在看" if left else "")
            else:
                out += got
        return out, blank, cut

    def read(self, data):
        if self.reader is None:
            from .ocr import Reader
            self.reader = Reader()
        return self.reader.read(data)

    async def download(self, file_id):
        f = await call(self.bot.get_file, file_id)
        data = (await self.bot.download_file(f.file_path)).read()
        if C.LOCAL:
            Path(f.file_path).unlink(missing_ok=True)  # 本地 API 会一直留着，看完就删
        return data


def add_item(bid, cands, magnet, label, ocr=0):
    """入库。同一批里重复的不加，以前下过的直接接上"""
    for i in db.q("SELECT cands FROM items WHERE batch=?", bid):
        if set(json.loads(i["cands"])) & set(cands):
            return
    pos = db.one("SELECT coalesce(max(pos),0)+1 n FROM items WHERE batch=?", bid)["n"]
    i = db.run("INSERT INTO items(batch,pos,cands,magnet,label,ocr,state,added) VALUES(?,?,?,?,?,?,'finding',?)",
               bid, pos, json.dumps(cands), magnet, label, ocr, time.time()).lastrowid
    if known := next((h for h in cands if db.job(h)), None):
        join(i, known)
