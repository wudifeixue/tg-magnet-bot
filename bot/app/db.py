"""状态都放 SQLite，重启后接着干"""
import json
import sqlite3
import time

from . import config as C

C.DATA.mkdir(parents=True, exist_ok=True)
con = sqlite3.connect(C.DATA / "magnet.db", isolation_level=None)
con.row_factory = sqlite3.Row
con.execute("PRAGMA journal_mode=WAL")
con.executescript("""
-- 一次 @bot 是一批。busy：还有截图没认完
CREATE TABLE IF NOT EXISTS batches(
    id INTEGER PRIMARY KEY, chat INTEGER, thread INTEGER, trigger INTEGER, user INTEGER,
    panel INTEGER, shown TEXT DEFAULT '', note TEXT DEFAULT '', busy INTEGER DEFAULT 0,
    closed INTEGER DEFAULT 0, added REAL);
-- 一批里的一条磁力。cands：可能的哈希（文字里的只有一个，截图里的可能有几个）
-- state：finding 找资源 / job 跟着任务走 / resend 待重发 / resent / dead 没资源 / cancelled
CREATE TABLE IF NOT EXISTS items(
    id INTEGER PRIMARY KEY, batch INTEGER, pos INTEGER, cands TEXT, magnet TEXT, label TEXT, ocr INTEGER DEFAULT 0,
    hash TEXT, state TEXT, cold INTEGER DEFAULT 0, msg INTEGER, added REAL);
CREATE INDEX IF NOT EXISTS items_batch ON items(batch);
CREATE INDEX IF NOT EXISTS items_hash ON items(hash);
-- 一个种子一条，不管多少人要。files：[[路径, 大小, 要不要发], …]
-- state：confirm 太大等确认 / queued / downloading / sending / held 等开通大文件 / done / failed / cancelled
CREATE TABLE IF NOT EXISTS jobs(
    hash TEXT PRIMARY KEY, magnet TEXT, name TEXT, title TEXT, category TEXT, size INTEGER, files TEXT, dir TEXT,
    state TEXT, cold INTEGER DEFAULT 0, error TEXT, rank INTEGER, complete INTEGER DEFAULT 0,
    on_disk INTEGER DEFAULT 0, seeding INTEGER DEFAULT 0, uploaded INTEGER DEFAULT 0, added REAL, finished REAL, used REAL);
-- 发到群里的每一条，留着 file_id 以后直接重发
CREATE TABLE IF NOT EXISTS sent(
    hash TEXT, piece TEXT, seq INTEGER, kind TEXT, file_id TEXT, caption TEXT, msg INTEGER, PRIMARY KEY(hash, piece));
CREATE TABLE IF NOT EXISTS traffic(month TEXT, kind TEXT, bytes INTEGER, PRIMARY KEY(month, kind));
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
""")


def q(sql, *a):
    return con.execute(sql, a).fetchall()


def one(sql, *a):
    return con.execute(sql, a).fetchone()


def run(sql, *a):
    return con.execute(sql, a)


def _set(table, key, value, kw):
    con.execute(f"UPDATE {table} SET {', '.join(k + '=?' for k in kw)} WHERE {key}=?", (*kw.values(), value))


def set_job(h, **kw):
    _set("jobs", "hash", h, kw)


def set_item(i, **kw):
    _set("items", "id", i, kw)


def set_batch(i, **kw):
    _set("batches", "id", i, kw)


def job(h):
    return one("SELECT * FROM jobs WHERE hash=?", h) if h else None


def files(j):
    return json.loads(j["files"] or "[]")


def add_traffic(kind, n):
    if n > 0:
        run("INSERT INTO traffic VALUES(?,?,?) ON CONFLICT(month,kind) DO UPDATE SET bytes=bytes+excluded.bytes",
            time.strftime("%Y-%m"), kind, int(n))


def get(k):
    r = one("SELECT v FROM kv WHERE k=?", k)
    return r and r["v"]


def put(k, v):
    run("INSERT OR REPLACE INTO kv VALUES(?,?)", k, str(v))
