"""每批一条进度消息，弄完后发一份分类清单"""
import asyncio
import logging
import re
import shutil
import time
from html import escape

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup, LinkPreviewOptions, ReplyParameters

from . import classify as K, config as C, db
from .telegram import call, link, pace

log = logging.getLogger("panel")
HTML = {"parse_mode": "HTML", "link_preview_options": LinkPreviewOptions(is_disabled=True)}
SHOW = 30  # 进度消息最多列多少条
SETTLED = {"done", "failed", "cancelled", "held", "confirm"}


def pairs(batch):
    """[(磁力, 任务或 None)]"""
    return [(i, db.job(i["hash"]) if i["state"] in ("job", "resend", "resent") else None)
            for i in db.q("SELECT * FROM items WHERE batch=? ORDER BY pos", batch)]


def settled(i, j):
    """这条是不是不用再等了（没资源、卡住的也算，它们会在后台继续挂着）"""
    if i["state"] == "finding":
        return bool(i["cold"])
    if i["state"] != "job":
        return i["state"] != "resend"
    return j is not None and (j["state"] in SETTLED or bool(j["cold"]))


def title(i, j):
    s = j["title"] if j else i["label"] or f"{(i['hash'] or '')[:12]}…"
    s = escape(s if len(s) <= 60 else s[:58] + "…")
    return f'<a href="{link(i["msg"])}">{s}</a>' if i["msg"] else s


def reason(i, j):
    """(图标, 说明)"""
    st = i["state"]
    if st == "finding":
        return ("❄️", "暂时没人做种，先挂着等") if i["cold"] else ("🔍", "截图认出来的，正在核对" if i["ocr"] else "找资源中")
    if st == "dead":
        return "❌", "没人做种" + ("，也可能是截图里的哈希没认准" if i["ocr"] else "，拿不到文件")
    if st in ("cancelled", "resend", "resent") or j is None:
        return {"cancelled": ("✖️", "已取消"), "resend": ("♻️", "以前下过，马上重发"), "resent": ("♻️", "")}.get(st, ("⏳", ""))
    return {"confirm": ("⚠️", f"{K.human(j['size'])}，等管理员确认"), "queued": ("⏳", ""), "downloading": ("⬇️", ""),
            "sending": ("📤", "发送中"), "held": ("⏸", "下好了，等开通大文件后自动发"), "done": ("✅", ""),
            "failed": ("❌", escape(j["error"] or "")), "cancelled": ("✖️", "已取消")}[j["state"]]


class Panel:
    def __init__(self, bot):
        self.bot, self.engine, self.sender = bot, None, None

    # ---------- 进度 ----------
    def line(self, i, j):
        icon, why = reason(i, j)
        if j and i["state"] == "job":
            if j["state"] == "downloading":
                done, speed, eta = self.engine.live.get(j["hash"], (0, 0, 0))
                if j["cold"]:
                    icon, why = "❄️", f"卡在 {done:.0%}，没人传了，继续挂着"
                else:
                    why = " · ".join(x for x in (f"{done:.0%}", f"{K.human(speed)}/s" if speed else "", K.left(eta) and "剩 " + K.left(eta)) if x)
            elif j["state"] == "sending" and j["hash"] in self.sender.now:
                k, n = self.sender.now[j["hash"]]
                why = f"发送中 {k}/{n}" if n > 1 else "发送中"
            elif j["state"] == "queued":
                why = K.human(j["size"])
        return f"{icon} {i['pos']}. {title(i, j)}" + (f" · {why}" if why else "")

    def render(self, b):
        rows = pairs(b["id"])
        waiting = [r for r in rows if not settled(*r)]
        shown = rows if len(rows) <= SHOW else waiting[:SHOW]
        out = [f"<b>📥 {len(rows)} 个任务，弄完 {len(rows) - len(waiting)} 个</b>"] if rows else []
        out += [self.line(*r) for r in shown]
        if len(shown) < len(waiting):
            out.append(f"…还有 {len(waiting) - len(shown)} 个在排队")
        if b["note"]:
            out += ["", escape(b["note"])]
        kb = [[Btn(text="✖️ 取消没弄完的", callback_data=f"x:{b['id']}")]] if waiting else []
        return "\n".join(out).strip() or "🔎 收到，看一下…", InlineKeyboardMarkup(inline_keyboard=kb)

    async def open(self, bid):
        b = db.one("SELECT * FROM batches WHERE id=?", bid)
        text, kb = self.render(b)
        m = await call(self.bot.send_message, b["chat"], text, reply_markup=kb, group=b["chat"] < 0, message_thread_id=b["thread"],
                       reply_parameters=ReplyParameters(message_id=b["trigger"], allow_sending_without_reply=True), **HTML)
        db.set_batch(bid, panel=m.message_id, shown=text)

    async def refresh(self, b):
        text, kb = self.render(b)
        if not b["panel"] or text == b["shown"]:
            return
        if b["chat"] < 0 and pace.spare() < 4:
            return  # 名额留给发文件
        db.set_batch(b["id"], shown=text)
        await self.edit(b, text, kb)

    async def edit(self, b, text, kb=None):
        try:
            await call(self.bot.edit_message_text, text, chat_id=b["chat"], message_id=b["panel"], reply_markup=kb,
                       group=b["chat"] < 0, **HTML)
        except TelegramBadRequest as e:
            if "not modified" not in str(e):
                log.warning("刷新进度失败：%s", e)

    async def loop(self):
        while True:
            for b in db.q("SELECT * FROM batches WHERE closed=0 AND panel IS NOT NULL ORDER BY id"):
                try:
                    rows = pairs(b["id"])
                    if rows and not b["busy"] and all(settled(*r) for r in rows):
                        await self.close(b, rows)
                    else:
                        await self.refresh(b)
                except Exception:
                    log.exception("进度消息出错")
            await asyncio.sleep(C.PANEL_EVERY)

    # ---------- 收尾 ----------
    async def close(self, b, rows):
        db.set_batch(b["id"], closed=1)
        sent = [r for r in rows if r[0]["msg"]]
        if len(rows) == 1 and sent and b["chat"] == C.GROUP and not b["note"]:
            return await self.remove(b)  # 只有一个：文件已经回复给他了，不用再说一遍
        pages = split(self.summary(b, rows))
        if len(rows) == 1:
            return await self.edit(b, pages[0])
        for page in pages:
            await call(self.bot.send_message, b["chat"], page, group=b["chat"] < 0, message_thread_id=b["thread"],
                       reply_parameters=ReplyParameters(message_id=b["trigger"], allow_sending_without_reply=True), **HTML)
        await self.remove(b)

    async def remove(self, b):
        try:
            await self.bot.delete_message(b["chat"], b["panel"])
        except TelegramAPIError as e:
            log.info("进度消息删不掉：%s", e)

    @staticmethod
    def summary(b, rows):
        ok = [(i, j) for i, j in rows if i["msg"]]
        out = [f"<b>✅ 弄完了，发了 {len(ok)}/{len(rows)} 个</b>" + (f"，共 {K.human(sum(j['size'] for _, j in ok if j))}" if ok else "")]
        for cat in K.ORDER:
            group = [(i, j) for i, j in ok if j and j["category"] == cat]
            if group:
                out += ["", f"{K.ICON[cat]} <b>{cat}</b>"]
                out += [f"{i['pos']}. {title(i, j)} · {K.human(j['size'])}" + ("（重发）" if i["state"] == "resent" else "") for i, j in group]
        rest = [(i, j) for i, j in rows if not i["msg"]]
        if rest:
            out += ["", "<b>没发出来的</b>"]
            for i, j in rest:
                icon, why = reason(i, j)
                if j and j["cold"] and j["state"] == "downloading":
                    icon, why = "❄️", "下到一半没人传了，继续挂着"
                out.append(f"{icon} {i['pos']}. {title(i, j)}" + (f" · {why}" if why else ""))
            if any(r.startswith("❄️") for r in out):
                out.append(f"❄️ 的会在后台再挂 {C.META_HARD / 3600:.0f} 小时，有资源了自动发到群里")
        skipped = sum(1 for _, j in ok if j for f in db.files(j) if not f[2])
        if skipped:
            out += ["", f"略过了 {skipped} 个广告、空文件和小图片"]
        return "\n".join(out + (["", escape(b["note"])] if b["note"] else []))

    # ---------- 太大的先问一声 ----------
    async def ask(self, j):
        b = db.one("SELECT b.* FROM items i JOIN batches b ON b.id=i.batch WHERE i.id=?", j["rank"])
        text = (f"⚠️ <b>{escape(j['title'][:200])}</b> 有 {K.human(j['size'])}，发到群里大约要 "
                f"${j['size'] / C.GB * C.USD_PER_GB:.1f} 流量费。\n群管理员点一下「下载」才会开始。")
        kb = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="✅ 下载", callback_data=f"y:{j['hash']}"),
                                                    Btn(text="不要了", callback_data=f"n:{j['hash']}")]])
        same = b and b["chat"] == C.GROUP
        await call(self.bot.send_message, C.GROUP, text, reply_markup=kb, group=True, message_thread_id=b["thread"] if same else None,
                   reply_parameters=ReplyParameters(message_id=b["trigger"], allow_sending_without_reply=True) if same else None, **HTML)

    # ---------- /status ----------
    def status(self):
        jobs = db.q("SELECT * FROM jobs WHERE state IN('downloading','sending','queued') ORDER BY state='queued', rank")
        n = {s: sum(j["state"] == s for j in jobs) for s in ("downloading", "sending", "queued")}
        finding = db.one("SELECT count(*) n FROM items WHERE state='finding'")["n"]
        out = [f"⬇️ 下载 {n['downloading']} · 📤 发送 {n['sending']} · ⏳ 排队 {n['queued']} · 🔍 找资源 {finding}"]
        for j in jobs[:12]:
            fake = {"state": "job", "pos": 0, "msg": None, "label": "", "hash": j["hash"], "cold": 0, "ocr": 0}
            out.append(self.line(fake, j).replace(" 0. ", " ", 1))
        disk = shutil.disk_usage(C.DOWNLOADS)
        kept = db.one("SELECT count(*) n FROM jobs WHERE on_disk=1 AND state='done'")["n"]
        seeding = db.one("SELECT count(*) n FROM jobs WHERE seeding=1")["n"]
        use = {r["kind"]: r["bytes"] for r in db.q("SELECT * FROM traffic WHERE month=?", time.strftime("%Y-%m"))}
        tg, seed = use.get("tg", 0), use.get("seed", 0)
        return "\n".join([*out, "", f"💾 硬盘剩 {K.human(disk.free)}，存着 {kept} 个旧任务，{seeding} 个在做种",
                          f"📡 本月上传 {K.human(tg + seed)}（发群 {K.human(tg)}，做种 {K.human(seed)}），约 ${(tg + seed) / C.GB * C.USD_PER_GB:.2f}"])


def split(text, limit=3800):
    """按行切成多条消息。Telegram 上限 4096 字，HTML 标签不算"""
    pages, page, size = [], [], 0
    for ln in text.split("\n"):
        n = len(re.sub(r"<[^>]+>", "", ln)) + 1
        if page and size + n > limit:
            pages.append("\n".join(page))
            page, size = [], 0
        page.append(ln)
        size += n
    return pages + ["\n".join(page)]
