"""配置，全部来自 .env"""
import os
from pathlib import Path

env = os.environ.get
GB = 1024 ** 3


def num(name, default):
    return float(env(name) or default)


TOKEN = env("BOT_TOKEN") or ""
GROUP = int(env("GROUP_ID") or 0)
# 填了 api_id / api_hash 就走本地 Bot API（单文件 2 GB），没填就走官方云端（单文件 50 MB）
LOCAL = bool(env("TELEGRAM_API_ID") and env("TELEGRAM_API_HASH"))
TG_LOCAL = env("TG_LOCAL_API") or "http://tgapi:8081"
TG_CLOUD = env("TG_CLOUD_API") or "https://api.telegram.org"
LIMIT = int(num("PART_MB", 1950) * 1024 ** 2) if LOCAL else 49 * 1024 ** 2

QBT_URL = env("QBT_URL") or "http://qbittorrent:8080"
DOWNLOADS = Path(env("DOWNLOADS") or "/downloads")
DATA = Path(env("DATA") or "/data")
TMP = DOWNLOADS / ".tmp"

SLOTS = int(num("DOWNLOAD_SLOTS", 3))
MIN_FREE = num("MIN_FREE_GB", 20) * GB
CONFIRM_ABOVE = num("CONFIRM_ABOVE_GB", 50) * GB

# 做种：三个上限，先到哪个停哪个
SEED_HOURS = num("SEED_HOURS", 24)
SEED_BYTES = num("SEED_GB", 10) * GB
SEED_RATIO = num("SEED_RATIO", 1)
UPLOAD_SPEED = int(num("UPLOAD_SPEED_MB", 5) * 1024 ** 2)
USD_PER_GB = num("USD_PER_GB", 0.12)

# 多久找不到资源 / 没进度，就先让位给后面的（继续挂着）；再过多久彻底放弃
META_SOFT, META_HARD = num("META_SOFT_MIN", 20) * 60, num("META_HARD_HOURS", 24) * 3600
STALL_SOFT, STALL_HARD = num("STALL_SOFT_MIN", 10) * 60, num("STALL_HARD_HOURS", 24) * 3600

POLL = num("POLL_SEC", 4)
PANEL_EVERY = num("PANEL_SEC", 12)
QUIET = num("QUIET_SEC", 3)          # 一批消息停下来多久后开始处理
ATTENTION = num("ATTENTION_SEC", 120)  # @ 过之后多久内，同一个人发的不用再 @
LOOKBACK = num("LOOKBACK_SEC", 600)    # @ 的时候往前翻多久
PER_MINUTE = int(num("GROUP_MSG_PER_MIN", 18))  # Telegram 限制每个群约 20 条/分钟

TRACKERS = [t for t in (env("TRACKERS") or "").replace(",", " ").split() if "://" in t]
