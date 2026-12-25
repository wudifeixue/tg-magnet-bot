[English](README.md) | **简体中文**

# 磁力下载 bot

在群里 @bot 发磁力链接、截图，或者直接转发聊天记录 → 自动挑出磁力 → 排队下载 → 归类 → 下好一个往群里发一个。

## 能做什么

- **什么都能认**：文字磁力、只有 40 位哈希的、被换行截断的、截图里的、文本文件里的（txt、html、json 等）。一次几十个也行，重复的自动去掉
- **下过的秒发**：以前发过的磁力直接用 Telegram 上的文件重发，不重新下载，也不花流量
- **能直接看**：视频封装成可以边下边播的 mp4，超过 2 GB 的按时间切段，每段都能单独播
- **自动归类**：电影 / 剧集 / 动漫 / 音乐 / 图片 / 电子书 / 软件…，每条带标签，弄完后发一份分类清单
- **控制流量**：做种有上限，到了就停；`/status` 能看本月上传了多少、大约多少钱
- **硬盘自理**：不够用时从最久没用的开始删。没发出去的不删；删掉的以后照样能重发
- 没人做种的先让位，在后台挂 24 小时，有资源了自动发。断电重启后接着干，不会重复发

## 安装（Linux，需要 Docker 和 Docker Compose）

```bash
git clone https://github.com/wudifeixue/tg-magnet-bot && cd tg-magnet-bot
mkdir -p data/bot data/qbittorrent data/tgapi downloads
cp .env.example .env && chmod 600 .env
nano .env                      # 至少填 BOT_TOKEN、GROUP_ID、PUID、PGID
docker compose up -d --build
docker compose logs -f bot     # 看到“已启动 @xxx”就好了
```

还有两步只能你自己在 Telegram 上做：

1. **把 bot 设成群管理员**（权限随便给一个就行）。不设的话，Telegram 只保证它收得到 `/命令` 和对它的回复，@ 它的消息和转发的聊天记录都可能收不到
2. **申请 api_id 和 api_hash**：用手机号登录 https://my.telegram.org → API development tools，填进 `.env`，再执行一次 `docker compose up -d`。
   Telegram 官方接口单个文件最多 50 MB，填了才能发到 2 GB。没填之前大文件会先下好存着，填好后自动补发

## 用法

| 想做什么 | 怎么做 |
| --- | --- |
| 下载 | 群里 @bot，附上磁力或截图。两分钟内接着发的不用再 @ |
| 转发聊天记录 | 选中消息转发到群里，附言写 @bot |
| 下别人发的 | 回复那条消息 @bot，或者说「@bot 把上面的都下了」（往前找 10 分钟） |
| 私聊 | 群成员可以直接把磁力发给 bot，下好了照样发到群里 |
| 看进度 | `/status`，或者「@bot 进度」 |
| 取消 | 「@bot 取消」停掉自己那批，「@bot 取消 3 5」只停第 3 和第 5 个 |
| 重试 | 把磁力再发一次 |

只有这个群和群里的人能用。取消别人的任务、批准超大任务，要群管理员。

## 流量怎么算

GCP 下载免费，往外传收费。往外传有两部分：

- **发到群里**：文件多大就传多少，大头在这里
- **做种**：每个磁力传够文件本身大小、满 24 小时、或满 10 GB，先到哪个停哪个。下载途中传出去的也算

单个任务超过 `CONFIRM_ABOVE_GB`（默认 50 GB）会先在群里问，群管理员点了才下。其他设置见 `.env.example`，改完执行 `docker compose up -d` 生效。

## 需要知道的

- 视频画面不重新编码，画质不变。第一条音轨如果是手机放不了的格式（AC3、DTS 等）会转成 AAC，其他音轨能放进 mp4 的原样保留
- 切段从关键帧开始，相邻两段可能重叠几秒
- mkv 里的内嵌字幕不会带上，单独的字幕文件会发
- WMV、RMVB 这类老格式按普通文件发，要下载后看
- 视频种子里的网址、exe、小图片、txt 当广告略过，清单里会写略过了几个
- 视频附带的字幕等文件超过 3 个，会打成一个 zip。其他种子里视频以外的文件超过 10 个才打包。全是音乐的话，超过 30 首才打包
- 其他超过 2 GB 的文件切成 `.001 .002 …`，全下完用 7-Zip 打开 `.001`
- 截图认出来的哈希会先去 BT 网络核对，确认存在才下
- 放行 6881 端口（TCP 和 UDP）后，冷门资源更容易连上，不放行也能用
- 云厂商会处理版权投诉，下载没有授权的内容可能导致服务器被停

## 维护

```bash
docker compose logs -f bot                       # 看日志
git pull && docker compose up -d --build         # 更新
docker compose restart                           # 重启
```

`data/` 是数据库和各服务的状态，`downloads/` 是下载的文件（按分类放）。删掉 `data/bot` 会忘记以前发过什么，不影响群里已有的文件。

跑测试：

```bash
docker build -t magnet-bot bot
docker run --rm -v ./bot:/srv -w /srv magnet-bot sh -c "pip install -q pytest pytest-asyncio && python -m pytest -q -p no:cacheprovider"
```
