**English** | [简体中文](README.zh-CN.md)

# Telegram magnet bot

Mention the bot in your group with magnet links, screenshots, or a forwarded chat log. It picks out every magnet, downloads them in order, sorts them by category, and posts each one to the group as soon as it is ready.

## Features

- **Finds magnets in almost anything**: plain text, bare 40-character hashes, links broken across lines, screenshots, and text files (.txt, .html, .json and similar). Send dozens at once; duplicates are dropped
- **Instant re-sends**: a magnet that was posted before is sent again from Telegram's own copy, with no new download and no traffic
- **Plays in the chat**: videos are packaged as streamable MP4. Anything over 2 GB is split by time, and every part plays on its own
- **Sorted automatically**: movies, series, anime, music, pictures, e-books, software and more. Every post is tagged, and each batch ends with a list grouped by category
- **Traffic under control**: seeding stops at a limit, and `/status` shows this month's upload and roughly what it cost
- **Looks after the disk**: when space runs low, the least recently used files go first. Files that haven't been posted yet are never deleted, and deleted ones can still be re-sent
- Magnets with no seeders step aside and keep waiting in the background for 24 hours. After a power cut or reboot the bot carries on where it stopped, without posting anything twice

The bot replies in Chinese. It understands commands in both Chinese and English.

## Install (Linux with Docker and Docker Compose)

```bash
git clone https://github.com/wudifeixue/tg-magnet-bot && cd tg-magnet-bot
mkdir -p data/bot data/qbittorrent data/tgapi downloads
cp .env.example .env && chmod 600 .env
nano .env                      # at least BOT_TOKEN, GROUP_ID, PUID and PGID
docker compose up -d --build
docker compose logs -f bot     # ready when it says "已启动 @your_bot"
```

Two more steps that only you can do in Telegram:

1. **Make the bot a group admin** (any single permission is enough). Telegram only guarantees `/commands` and replies to bots that aren't admins, so without this it can miss your mentions and forwarded chat logs
2. **Get an api_id and api_hash**: sign in at https://my.telegram.org with your phone number, open API development tools, put both values in `.env`, and run `docker compose up -d` again.
   Telegram's public Bot API limits uploads to 50 MB per file; with these values the limit is 2 GB. Until then, larger files are downloaded and held, then sent automatically once the values are set

## Usage

| To | Do this |
| --- | --- |
| Download | Mention the bot in the group and attach magnets or screenshots. Whatever you send in the next two minutes counts too |
| Forward a chat log | Select the messages, forward them to the group, and mention the bot in the comment |
| Download what someone else posted | Reply to their message and mention the bot, or say `@bot download` to collect the magnets from the last 10 minutes |
| Use a private chat | Group members can send magnets straight to the bot. The files still go to the group |
| Check progress | `/status` or `@bot status` |
| Cancel | `@bot cancel` stops your own batch, `@bot cancel 3 5` stops only items 3 and 5 |
| Retry | Send the magnet again |

Only this group and its members can use the bot. Cancelling someone else's task or approving an oversized one takes a group admin.

## Traffic

On Google Cloud, downloads are free and uploads are billed. Uploads come from two places:

- **Posting to the group**: each file is uploaded once at its full size. This is most of the traffic
- **Seeding**: a magnet stops seeding when it has uploaded its own size, after 24 hours, or at 10 GB, whichever comes first. Data uploaded while still downloading counts too

A task larger than `CONFIRM_ABOVE_GB` waits until a group admin approves it.

## Settings

Set these in `.env`, then run `docker compose up -d` to apply.

| Variable | Default | Meaning |
| --- | --- | --- |
| `BOT_TOKEN` | required | Token from @BotFather |
| `GROUP_ID` | required | ID of the group, starting with `-100` |
| `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` | empty | Needed to send files over 50 MB |
| `SEED_HOURS`, `SEED_GB`, `SEED_RATIO` | 24, 10, 1 | Seeding limits per magnet. The first one reached stops it |
| `UPLOAD_SPEED_MB` | 5 | BitTorrent upload speed limit in MB/s |
| `USD_PER_GB` | 0.12 | Price used for the cost estimate |
| `CONFIRM_ABOVE_GB` | 50 | Tasks above this size need a group admin's approval |
| `DOWNLOAD_SLOTS` | 3 | How many magnets download at the same time |
| `MIN_FREE_GB` | 20 | Disk space to keep free |
| `TRACKERS` | a public list | Extra trackers, separated by spaces |
| `PUID`, `PGID` | 1000 | Output of `id -u` and `id -g` |
| `TZ` | UTC | Your time zone, for example `Asia/Shanghai` |

## Good to know

- Video is never re-encoded, so the picture stays as it was. If the first audio track is in a format phones can't play (AC3, DTS and the like), it is converted to AAC. Other tracks are kept as they are if MP4 supports them
- Parts start at a keyframe, so neighbouring parts may overlap by a few seconds
- Subtitles embedded in an MKV are not carried over. Separate subtitle files are sent
- Old formats such as WMV and RMVB are sent as plain files, to be downloaded before watching
- In video torrents, web links, .exe files, small pictures and .txt files are skipped as ads. The final list says how many
- Extra files that come with a video, such as subtitles, are packed into one zip when there are more than 3. In other torrents, non-video files are packed when there are more than 10. If they are all music, the limit is 30
- Other files over 2 GB are split into `.001 .002 …`. Download all of them and open `.001` with 7-Zip
- A hash read from a screenshot is checked on the BitTorrent network first, and only downloaded if it exists
- Opening port 6881 (TCP and UDP) makes rare torrents easier to reach. The bot also works without it
- Cloud providers act on copyright complaints. Downloading content without permission can get your server suspended

## Maintenance

```bash
docker compose logs -f bot                       # logs
git pull && docker compose up -d --build         # update
docker compose restart                           # restart
```

`data/` holds the database and the state of each service. `downloads/` holds the files, in one folder per category (folder names are in Chinese). Deleting `data/bot` makes the bot forget what it has posted; files already in the group are not affected.

Run the tests:

```bash
docker build -t magnet-bot bot
docker run --rm -v ./bot:/srv -w /srv magnet-bot sh -c "pip install -q pytest pytest-asyncio && python -m pytest -q -p no:cacheprovider"
```
