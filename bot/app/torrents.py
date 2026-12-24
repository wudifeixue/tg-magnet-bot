"""qBittorrent 的薄封装"""
import asyncio

import qbittorrentapi

from . import config as C

PROBE = "probe"  # 只是在问文件信息、还没决定下载的，打这个标签
DONE_STATES = {"uploading", "stalledUP", "forcedUP", "queuedUP", "stoppedUP", "pausedUP"}
BROKEN = {"error", "missingFiles"}


class Torrents:
    def __init__(self, url=C.QBT_URL):
        self.api = qbittorrentapi.Client(host=url, REQUESTS_ARGS={"timeout": 30})

    async def _do(self, fn, *a, **kw):
        return await asyncio.to_thread(lambda: getattr(self.api, fn)(*a, **kw))

    async def setup(self):
        """每次启动都写一遍，保证做种上限一定生效：就算 bot 挂了，qBittorrent 自己也会停"""
        await self._do("app_set_preferences", prefs={
            "queueing_enabled": False, "dht": True, "pex": True, "lsd": False,
            "up_limit": C.UPLOAD_SPEED,
            "max_ratio_enabled": True, "max_ratio": C.SEED_RATIO,
            "max_seeding_time_enabled": True, "max_seeding_time": int(C.SEED_HOURS * 60),
            "max_inactive_seeding_time_enabled": False,
            "share_limits_mode": "MatchAny",  # 任意一个上限先到就停
            "max_ratio_act": 0,  # 0 = 停止
            "add_trackers_enabled": False, "preallocate_all": False, "incomplete_files_ext": False,
            # 单位是字节。系统默认只有 208 KB，满速下载时 UDP 会丢包、连接断开，只有一个做种者的任务要干等一两分钟
            "socket_receive_buffer_size": 4 << 20,
        })

    async def all(self):
        return {t.hash: t for t in await self._do("torrents_info")}

    async def probe(self, h, link):
        """只问文件信息，拿到就停，不下内容"""
        try:
            await self._do("torrents_add", urls=link, save_path=str(C.TMP / "probe"), stop_condition="MetadataReceived",
                           use_auto_torrent_management=False, content_layout="Original", tags=PROBE)
        except qbittorrentapi.Conflict409Error:
            pass  # 已经加过了

    async def files(self, h):
        return [(f.index, f.name, f.size) for f in await self._do("torrents_files", torrent_hash=h)]

    async def accept(self, h, skip, ratio):
        """决定要下了：不要的文件不下载，设好做种上限"""
        if skip:
            await self._do("torrents_file_priority", torrent_hash=h, file_ids=skip, priority=0)
        await self._do("torrents_set_share_limits", ratio_limit=round(ratio, 4), seeding_time_limit=int(C.SEED_HOURS * 60),
                       inactive_seeding_time_limit=-1, share_limit_action="Stop", share_limits_mode="MatchAny",
                       torrent_hashes=h)
        await self._do("torrents_remove_tags", tags=PROBE, torrent_hashes=h)

    async def place(self, h, folder):
        await self._do("torrents_set_location", location=str(folder), torrent_hashes=h)

    async def start(self, h):
        await self._do("torrents_start", torrent_hashes=h)

    async def stop(self, h):
        await self._do("torrents_stop", torrent_hashes=h)

    async def throttle(self, h):
        """下载途中上传已经到上限：掐到 1 KB/s，不影响继续下"""
        await self._do("torrents_set_upload_limit", limit=1024, torrent_hashes=h)

    async def delete(self, h):
        await self._do("torrents_delete", delete_files=True, torrent_hashes=h)

    @staticmethod
    def has_meta(t):
        known = t.get("has_metadata")
        return known if known is not None else t.state not in ("metaDL", "forcedMetaDL") and t.size > 0
