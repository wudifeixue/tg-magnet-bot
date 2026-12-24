"""和 Telegram 打交道：连接、限速、重试"""
import asyncio
import logging
import time
from collections import deque

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from aiogram.types import FSInputFile

from . import config as C, db

log = logging.getLogger("tg")
UPLOAD_TIMEOUT = 4 * 3600


def connect(local=C.LOCAL):
    api = TelegramAPIServer.from_base(C.TG_LOCAL if local else C.TG_CLOUD, is_local=local)
    return Bot(C.TOKEN or "0:missing", session=AiohttpSession(api=api))


async def leave_cloud():
    """换到本地 Bot API 之前，必须先从官方云端登出一次，不然收不到消息"""
    mark = f"cloud-logout:{C.TOKEN.split(':')[0]}"
    if db.get(mark):
        return
    cloud = connect(local=False)
    try:
        await cloud.log_out()
        log.info("已从官方云端 API 登出，改用本地 API")
    except TelegramNetworkError:
        raise
    except TelegramAPIError as e:  # 之前已经登出过
        log.info("云端登出：%s", e)
    finally:
        await cloud.session.close()
    db.put(mark, int(time.time()))


class Pace:
    """群里每分钟最多约 20 条，自己先匀着发，免得被限流"""

    def __init__(self, per_minute=C.PER_MINUTE):
        self.n, self.times, self.lock = per_minute, deque(), asyncio.Lock()

    def spare(self):
        now = time.monotonic()
        while self.times and now - self.times[0] > 60:
            self.times.popleft()
        return self.n - len(self.times)

    async def wait(self):
        async with self.lock:
            while self.spare() <= 0:
                await asyncio.sleep(max(0.1, 60 - (time.monotonic() - self.times[0])))
            self.times.append(time.monotonic())


pace = Pace()


async def call(method, *a, group=False, **kw):
    """带限速和重试的调用。group=True 表示会在群里冒一条消息"""
    for n in range(12):
        if group:
            await pace.wait()
        try:
            return await method(*a, **kw)
        except TelegramRetryAfter as e:
            log.info("被限流，等 %s 秒", e.retry_after)
            await asyncio.sleep(e.retry_after + 1)
        except (TelegramNetworkError, TelegramServerError) as e:
            if n >= 6:
                raise
            log.warning("网络出错，稍后重试：%s", e)
            await asyncio.sleep(min(60, 5 * 2 ** n))
    raise RuntimeError("Telegram 一直限流")


def attach(path):
    """本地 API 直接读磁盘上的文件，不用再传一遍；云端 API 才需要上传"""
    return path.absolute().as_uri() if C.LOCAL else FSInputFile(path)


def link(msg):
    """群消息的链接（群成员点得开）"""
    return f"https://t.me/c/{str(C.GROUP).removeprefix('-100')}/{msg}"
