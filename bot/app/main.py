"""启动：连 Telegram 和 qBittorrent，跑起几个循环"""
import asyncio
import logging
import shutil

from aiogram import Dispatcher
from aiogram.exceptions import TelegramUnauthorizedError
from aiogram.types import BotCommand

from . import config as C, db, telegram
from .engine import Engine
from .intake import Intake
from .panel import Panel
from .sender import Sender
from .torrents import Torrents

log = logging.getLogger("main")


async def until_ok(what, fn):
    """别的容器可能还没起来，等它"""
    while True:
        try:
            return await fn()
        except TelegramUnauthorizedError:
            log.error("Telegram 不认：检查 .env 里的 BOT_TOKEN%s", " 和 TELEGRAM_API_ID / TELEGRAM_API_HASH" if C.LOCAL else "")
            await asyncio.sleep(25)
        except Exception as e:
            log.warning("等 %s：%r", what, e)
            await asyncio.sleep(5)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    if not C.TOKEN or not C.GROUP:
        raise SystemExit("请在 .env 里填 BOT_TOKEN 和 GROUP_ID")
    shutil.rmtree(C.TMP, ignore_errors=True)
    C.TMP.mkdir(parents=True, exist_ok=True)
    db.run("UPDATE batches SET busy=0, note='（中途重启过，没看完的截图请再发一次）' WHERE busy=1")

    bot = telegram.connect()
    me = await until_ok("Bot API", bot.get_me)
    if C.LOCAL:  # 先确认本地能用，再登出云端：万一 api_id 填错，还能退回去
        await until_ok("云端登出", telegram.leave_cloud)
        db.run("UPDATE jobs SET state='sending' WHERE state='held'")  # 之前因为超过 50 MB 压着的，现在能发了
    torrents = Torrents()
    await until_ok("qBittorrent", torrents.setup)

    panel, sender = Panel(bot), Sender(bot)
    engine = Engine(torrents, sender, panel.ask)
    panel.engine, panel.sender = engine, sender
    intake = Intake(bot, me, panel, engine)
    await until_ok("群信息", intake.check_rights)
    await bot.set_my_commands([BotCommand(command="status", description="进度、硬盘和流量"),
                               BotCommand(command="cancel", description="取消你那批没弄完的"),
                               BotCommand(command="help", description="怎么用")])
    log.info("已启动 @%s，单文件上限 %s MB", me.username, C.LIMIT >> 20)

    dp = Dispatcher()
    dp.message.register(intake.on_message)
    dp.callback_query.register(intake.on_button)
    dp.my_chat_member.register(intake.check_rights)  # 被设为管理员时马上知道
    loops = [asyncio.create_task(x.loop()) for x in (engine, sender, panel)]
    try:
        await dp.start_polling(bot, allowed_updates=["message", "callback_query", "my_chat_member"])
    finally:
        for t in loops:
            t.cancel()


if __name__ == "__main__":
    asyncio.run(main())
