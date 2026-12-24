"""下载流水线：找资源 → 排队 → 下载 → 交给发送 → 限量做种 → 空间不够时清旧文件"""
import asyncio
import json
import logging
import shutil
import time
from pathlib import Path

from . import classify as K, config as C, db, magnets
from .sender import again
from .torrents import BROKEN, DONE_STATES

log = logging.getLogger("engine")


class Engine:
    def __init__(self, torrents, sender, ask):
        self.qb, self.sender, self.ask = torrents, sender, ask
        self.live = {}      # hash -> (进度, 速度, 剩余秒数)
        self.moved = {}     # hash -> (已下字节, 上次有进展的时间)
        self.throttled = set()

    async def loop(self):
        down = False
        while True:
            try:
                await self.tick()
                down = False
            except Exception as e:
                if not down:
                    log.exception("流水线出错，稍后重试")
                else:
                    log.warning("流水线还没恢复：%r", e)
                down = True
            await asyncio.sleep(C.POLL)

    async def tick(self):
        infos = await self.qb.all()
        await self.find(infos)
        await self.follow(infos)
        await self.start(infos)
        await self.limit_seeding(infos)

    # ---------- 找资源 ----------
    async def find(self, infos):
        items, wanted, now = db.q("SELECT * FROM items WHERE state='finding' ORDER BY id"), set(), time.time()
        for i in items:
            cands = json.loads(i["cands"])
            hit = next((h for h in cands if db.job(h)), None)
            if not hit:
                for h in cands:
                    t = infos.get(h)
                    if t is None:
                        await self.qb.probe(h, magnets.Magnet(h, trackers=self._trackers(i)).link(C.TRACKERS))
                    elif self.qb.has_meta(t):
                        await self.new_job(h, t, i)
                        hit = h
                        break
            if hit:
                join(i["id"], hit)
            elif now - i["added"] > C.META_HARD:
                db.set_item(i["id"], state="dead", hash=cands[0])
            else:
                wanted.update(cands)
                if now - i["added"] > C.META_SOFT and not i["cold"]:
                    db.set_item(i["id"], cold=1)
        for h in infos:  # 清掉不再需要的候选
            if h not in wanted and not db.job(h):
                await self.qb.delete(h)

    @staticmethod
    def _trackers(i):
        found = magnets.find(i["magnet"] or "")
        return next(iter(found.values())).trackers if found else []

    async def new_job(self, h, t, i):
        """拿到文件信息了：归类、挑文件、定目录"""
        listed = sorted(await self.qb.files(h))
        pairs = [(n, s) for _, n, s in listed]
        keep = K.wanted(pairs)
        size = sum(s for (_, s), k in zip(pairs, keep) if k)
        cat, title = K.category(t.name, pairs), K.clean(t.name)
        folder = f"{cat}/{K.safe(title)} [{h[:6]}]"
        await self.qb.accept(h, [idx for (idx, _, _), k in zip(listed, keep) if not k],
                             seed_cap(size) / max(size, 1))
        big = size > C.CONFIRM_ABOVE
        db.run("INSERT INTO jobs(hash,magnet,name,title,category,size,files,dir,state,rank,added) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               h, i["magnet"], t.name, title, cat, size,
               json.dumps([[n, s, int(k)] for (n, s), k in zip(pairs, keep)], ensure_ascii=False),
               folder, "confirm" if big else "queued", i["id"], time.time())
        log.info("找到 %s（%s，%s）", title, cat, K.human(size))
        if big:
            await self.ask(db.job(h))

    # ---------- 下载 ----------
    async def in_place(self, j, t):
        """文件是不是在归类后的目录里。qBittorrent 的移动是异步的，没挪完就开始下的话，它启动时的自检会把移动取消掉，
        所以只认实际路径：没到位就再挪一次，下一轮再看"""
        home = C.DOWNLOADS / j["dir"]
        if Path(t.save_path) == home:
            return True
        if t.state != "moving":
            await self.qb.place(j["hash"], home)
        return False

    async def follow(self, infos):
        now = time.time()
        for j in db.q("SELECT * FROM jobs WHERE state='downloading'"):
            h, t = j["hash"], infos.get(j["hash"])
            if t is None:  # qBittorrent 丢了这个任务，从头再找
                log.warning("qBittorrent 里没有 %s 了，重新添加", j["title"])
                self._redo(j)
                continue
            if t.state in BROKEN:
                self.fail(j, "写文件出错" if t.state == "error" else "文件被删了")
                continue
            if t.progress >= 1 and t.amount_left == 0 and t.state in DONE_STATES:
                if not await self.in_place(j, t):
                    continue
                self._drop(h)
                db.set_job(h, state="sending", complete=1, seeding=1, cold=0, finished=now, used=now)
                log.info("下完了 %s", j["title"])
                self.sender.wake.set()
                continue
            self.live[h] = (t.progress, t.dlspeed, t.eta)
            got, since = self.moved.get(h, (None, now))
            if t.completed != got:
                self.moved[h] = (t.completed, now)
                if j["cold"]:
                    db.set_job(h, cold=0)
            elif now - since > C.STALL_HARD:
                await self.qb.stop(h)
                self.fail(j, f"没人做种了，停在 {t.progress:.0%}")
            elif now - since > C.STALL_SOFT and not j["cold"]:
                db.set_job(h, cold=1)  # 让出位置，但继续挂着

    async def start(self, infos):
        busy = db.one("SELECT count(*) n FROM jobs WHERE state='downloading' AND cold=0")["n"]
        for j in db.q("SELECT * FROM jobs WHERE state='queued' ORDER BY rank"):
            if busy >= C.SLOTS:
                return
            if j["hash"] not in infos:
                self._redo(j)
                continue
            if not await self.in_place(j, infos[j["hash"]]):
                continue
            if not await self.make_room(j["size"], infos):
                if db.one("SELECT 1 FROM jobs WHERE state IN('downloading','sending')"):
                    return  # 等前面的弄完，就有旧文件可以清了
                self.fail(j, f"硬盘放不下（{K.human(j['size'])}）")
                continue
            db.set_job(j["hash"], state="downloading", on_disk=1, cold=0)
            self.moved[j["hash"]] = (None, time.time())
            await self.qb.start(j["hash"])
            busy += 1

    def fail(self, j, why):
        log.warning("失败 %s：%s", j["title"], why)
        self._drop(j["hash"])
        db.set_job(j["hash"], state="failed", error=why, cold=0, used=time.time())

    def _redo(self, j):
        self._drop(j["hash"])
        for i in db.q("SELECT id FROM items WHERE hash=? AND state='job'", j["hash"]):
            db.set_item(i["id"], state="finding", hash=None, cold=0, added=time.time())
        db.run("DELETE FROM jobs WHERE hash=?", j["hash"])

    def _drop(self, h):
        self.live.pop(h, None)
        self.moved.pop(h, None)

    # ---------- 硬盘 ----------
    async def make_room(self, need, infos):
        """不够就从最久没用的开始删。只删已经发到群里的（重发靠 file_id，不需要本地文件）和失败的"""
        while True:
            pending = sum(infos[j["hash"]].amount_left for j in db.q("SELECT hash FROM jobs WHERE state='downloading'")
                          if j["hash"] in infos)
            spare = shutil.disk_usage(C.DOWNLOADS).free - pending - C.MIN_FREE - 2 * C.LIMIT  # 切视频、打包要临时占地方
            if spare >= need:
                return True
            old = db.one("SELECT * FROM jobs WHERE on_disk=1 AND state IN('done','failed','cancelled') ORDER BY used LIMIT 1")
            if not old:
                return False
            log.info("腾地方，删掉旧文件 %s（%s）", old["title"], K.human(old["size"]))
            await self.erase(old)

    async def erase(self, j):
        await self.qb.delete(j["hash"])
        await asyncio.to_thread(shutil.rmtree, C.DOWNLOADS / j["dir"], True)
        db.set_job(j["hash"], on_disk=0, seeding=0)
        self.throttled.discard(j["hash"])

    # ---------- 做种上限 ----------
    async def limit_seeding(self, infos):
        now = time.time()
        for j in db.q("SELECT * FROM jobs WHERE on_disk=1"):
            h, t = j["hash"], infos.get(j["hash"])
            if t is None:
                continue
            if t.uploaded > j["uploaded"]:
                db.add_traffic("seed", t.uploaded - j["uploaded"])
                db.set_job(h, uploaded=t.uploaded)
            full = t.uploaded >= seed_cap(j["size"])
            if j["state"] == "downloading":
                if full and h not in self.throttled:
                    log.info("下载途中上传已到上限，掐掉上传 %s", j["title"])
                    await self.qb.throttle(h)
                    self.throttled.add(h)
            elif j["seeding"] and (full or now - (j["finished"] or 0) >= C.SEED_HOURS * 3600 or t.state in ("stoppedUP", "pausedUP")):
                await self.qb.stop(h)
                db.set_job(h, seeding=0)
                log.info("停止做种 %s，共上传 %s", j["title"], K.human(t.uploaded))

    # ---------- 用户操作 ----------
    async def cancel(self, i):
        """取消一条。别人也要的话只是不再算他的，任务继续"""
        db.set_item(i["id"], state="cancelled")
        j = db.job(i["hash"])
        if not j or j["state"] in ("done", "failed", "cancelled") or \
                db.one("SELECT 1 FROM items WHERE hash=? AND state='job'", j["hash"]):
            return
        db.set_job(j["hash"], state="cancelled", used=time.time())
        self._drop(j["hash"])
        await self.erase(db.job(j["hash"]))

    def approve(self, h):
        return db.run("UPDATE jobs SET state='queued' WHERE hash=? AND state='confirm'", h).rowcount


def seed_cap(size):
    """一个任务最多往外传多少"""
    return min(C.SEED_BYTES, C.SEED_RATIO * size)


def join(item, h):
    """这条磁力对应的种子已经有任务了，跟上它"""
    i, j = db.one("SELECT * FROM items WHERE id=?", item), db.job(h)
    if db.one("SELECT 1 FROM items WHERE batch=? AND hash=? AND id<>?", i["batch"], h, item):
        db.run("DELETE FROM items WHERE id=?", item)  # 同一批里重复的（比如文字和截图各一份）
        return
    db.set_item(item, hash=h, state="job", cold=0)
    if j["state"] == "done":
        if db.one("SELECT 1 FROM sent WHERE hash=?", h):
            db.set_item(item, state="resend")
        else:
            again(h, item)
    elif j["state"] in ("failed", "cancelled"):
        again(h, item)
