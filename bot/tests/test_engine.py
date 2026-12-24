import json
import time
from collections import namedtuple
from types import SimpleNamespace as NS

import pytest

from app import config as C, db, engine as E, intake

GB = 1 << 30
A, B, D, X = ("a" * 40, "b" * 40, "d" * 40, "e" * 40)


class FakeTorrents:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        async def f(*a):
            self.calls.append((name, *a))
        return f


@pytest.fixture
def eng():
    for t in ("batches", "items", "jobs", "sent", "traffic"):
        db.run(f"DELETE FROM {t}")
    return E.Engine(FakeTorrents(), None, None)


def job(h, state="done", used=0, size=GB, **kw):
    kw = dict(hash=h, title=h[:3], category="电影", size=size, files="[]", dir=f"电影/{h[:3]}", state=state, on_disk=1, used=used, rank=1) | kw
    db.run(f"INSERT INTO jobs({','.join(kw)}) VALUES({','.join('?' * len(kw))})", *kw.values())


def disk(monkeypatch, start):
    """剩余空间：每删一个 1 GB 的任务就多 1 GB"""
    usage = namedtuple("u", "total used free")
    monkeypatch.setattr(E.shutil, "disk_usage", lambda _: usage(0, 0, start + GB * db.one("SELECT count(*) n FROM jobs WHERE on_disk=0")["n"]))


async def test_makes_room_oldest_first_and_only_as_needed(eng, monkeypatch):
    job(A, used=30), job(B, used=10), job(D, used=20), job(X, state="held", used=1)
    disk(monkeypatch, C.MIN_FREE + 2 * C.LIMIT)
    assert await eng.make_room(2 * GB, {})
    assert [c[1] for c in eng.qb.calls] == [B, D]          # 最久没用的先删，够了就停
    assert db.job(A)["on_disk"] and db.job(X)["on_disk"]   # 还没发出去的不能删


async def test_no_room_even_after_clearing(eng, monkeypatch):
    job(A), job(X, state="sending")
    disk(monkeypatch, C.MIN_FREE)
    assert not await eng.make_room(5 * GB, {})
    assert db.job(X)["on_disk"]


async def test_room_counts_what_is_still_downloading(eng, monkeypatch):
    job(A, state="downloading")
    disk(monkeypatch, C.MIN_FREE + 2 * C.LIMIT + 3 * GB)
    assert await eng.make_room(GB, {A: NS(amount_left=2 * GB)})
    assert not await eng.make_room(GB, {A: NS(amount_left=2.5 * GB)})


def test_seed_cap():
    assert E.seed_cap(3 * GB) == 3 * GB and E.seed_cap(80 * GB) == 10 * GB  # 分享率 1 和 10 GB，取小的


async def test_seeding_limits(eng):
    now = time.time()
    job(A, seeding=1, finished=now, size=50 * GB), job(B, seeding=1, finished=now - 24 * 3600 - 1), job(D, state="downloading"), job(X, seeding=1, finished=now)
    t = lambda up, st="uploading": NS(uploaded=up, state=st)
    await eng.limit_seeding({A: t(10 * GB), B: t(5), D: t(GB, "downloading"), X: t(GB // 2)})
    assert {c[:2] for c in eng.qb.calls} == {("stop", A), ("stop", B), ("throttle", D)}  # 到量、到点、下载途中到量
    assert [db.job(h)["seeding"] for h in (A, B, X)] == [0, 0, 1]
    assert db.one("SELECT bytes FROM traffic WHERE kind='seed'")["bytes"] == 10 * GB + 5 + GB + GB // 2


def batch():
    return db.run("INSERT INTO batches(chat,user,added) VALUES(-1,1,0)").lastrowid


def states():
    return [(i["hash"], i["state"]) for i in db.q("SELECT * FROM items ORDER BY id")]


def test_known_magnets(eng):
    b = batch()
    job(A), job(B, state="downloading"), job(D, state="failed", complete=1), job(X, state="failed", complete=0)
    db.run("INSERT INTO sent VALUES(?,?,?,?,?,?,?)", A, "x#0", 1, "document", "F", "", 1)
    for h in (A, B, D, X, "0" * 40):
        intake.add_item(b, [h], "", "")
    assert states() == [(A, "resend"),        # 发过：直接重发
                        (B, "job"),           # 正在下：跟着它
                        (D, "job"),           # 下完但没发成：接着发
                        (None, "finding"),    # 没下成：重新下
                        (None, "finding")]    # 新的
    assert db.job(D)["state"] == "sending" and db.job(X) is None


def test_same_magnet_twice_in_a_batch(eng):
    b = batch()
    intake.add_item(b, [A], "", "")
    intake.add_item(b, [B, A], "", "", ocr=1)  # 截图里的候选包含同一个
    assert len(states()) == 1
    assert json.loads(db.one("SELECT cands FROM items")["cands"]) == [A]


async def test_cancel_keeps_job_others_want(eng):
    b1, b2 = batch(), batch()
    job(A, state="downloading")
    intake.add_item(b1, [A], "", ""), intake.add_item(b2, [A], "", "")
    i1, i2 = db.q("SELECT * FROM items ORDER BY id")
    await eng.cancel(i1)
    assert db.job(A)["state"] == "downloading"
    await eng.cancel(i2)
    assert db.job(A)["state"] == "cancelled" and ("delete", A) in eng.qb.calls
