<img src="assets/icon.png" width="88" alt="Bingpopo Ark">

# Bingpopo Ark

[简体中文](README.md) | English

[![CI](https://github.com/bingpoanhun/bingpopo/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/bingpoanhun/bingpopo/actions/workflows/ci.yml)
![release](https://img.shields.io/github/v/release/bingpoanhun/bingpopo?label=release)
![stars](https://img.shields.io/github/stars/bingpoanhun/bingpopo)
![version](https://img.shields.io/badge/version-1.5.0-58a6ff)
![license](https://img.shields.io/badge/license-MIT-3da639)
![platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-6e7781)
![python](https://img.shields.io/badge/python-%3E%3D3.10-3776ab)

A command-line watch-and-archive tool (`bingpopo`) for Bilibili creator pages and favorites folders, plus a desktop downloader (`bingpopo_gui`) in the same repo. Give it a creator or favorites URL and it scans on an interval; new uploads and new favorites are downloaded automatically. If an item in a favorites folder is deleted, the local file stays and the index marks it as gone.

## Who it's for

- **Following creators and keeping a local backup**: add a creator's space link to the watchlist and every new upload is downloaded automatically under `downloads/<watch name>/<YYYY-MM>/`, with video, danmaku, subtitles and cover per your selection—no more checking the page by hand.
- **Favorites folders that keep growing, and links that may go dead**: add a public favorites folder to the watchlist; new favorites are scanned and downloaded each round, and if an item is deleted the local file stays while `索引.md` and the database mark it as gone, so you can see what is missing.
- **ASMR only, without the video**: switch to audio mode in the Parse page or CLI to download only audio and cover (m4a passthrough, or mp3 320k / flac), skipping video, danmaku and subtitles; an hour of audio takes tens of MB instead of the whole video.

## Screenshots

![Parse page](docs/screenshots/parse.png)
Parse page: paste a video link to get the part list, quality / codec / audio / container options and extra files.

![Download page](docs/screenshots/download.png)
Download page: active and finished tasks in two columns, with parallel task stats and progress bars.

![Favorites page](docs/screenshots/favorites.png)
Favorites page: card grid of a public favorites folder with search, sort and batch queueing.

![Archive page](docs/screenshots/archive.png)
Archive page: watchlist entries, status summary at the top and items marked as gone (kept locally).

![Audio options](docs/screenshots/audio.png)
Audio dropdown: auto, 192K, 132K, 64K, Dolby Atmos and Hi-Res lossless.

![Settings page](docs/screenshots/settings.png)
Settings page: download parameters, with a saved hint at the bottom right.

## What it does

- Polls a creator page or favorites folder on an interval and downloads new uploads or new favorites
- Keeps local files when a favorites item disappears, and marks it as gone in `索引.md` and the SQLite database
- Audio mode downloads only audio and cover (m4a passthrough by default, mp3 320k or flac optional) and skips video, danmaku and subtitles
- Manually resolves BV / av ids, video links, b23.tv short links, parts and bangumi ep / ss, with multi-threaded chunks, resume, pause/resume and a global speed limit
- Browses favorites folders, subscribed collections, Watch Later and history, with per-page cache and queue-to-download
- The desktop watch page and the CLI share one database, config and download directory; `bingpopo status` and `bingpopo list` show entries added in the GUI
- Archives to `downloads/<watch name>/<YYYY-MM>/<YYYY-MM-DD> <title> [<bvid>]/` with `info.json` and optional danmaku / subtitles / cover
- Retries failed downloads up to 3 times; resumes interrupted tasks after restart; sends one summary JSON to `notify.webhook_url` when items finish or disappear

## Install

**Desktop (Windows)**: download `bingpopo-ark-v1.5.0-win64.zip` from [Releases](https://github.com/bingpoanhun/bingpopo/releases/latest), unzip and run `冰魄魄方舟.exe`. The onedir bundle ships its own ffmpeg and does not need Python installed.

**CLI**: requires Python 3.10+ and ffmpeg (on `PATH`, or pointed to by `BINGPOPO_FFMPEG`; without ffmpeg, m4a passthrough audio still works, video muxing needs it).

```bash
pip install .
bingpopo --version
```

Run the desktop app from source:

```bash
pip install -e ".[gui]"
bingpopo-gui          # or python -m bingpopo_gui
```

## Quick start

```bash
bingpopo login                                # QR login; needed for favorites, optional for creator pages
bingpopo add https://space.bilibili.com/2     # current uploads become the baseline; only new ones get downloaded
bingpopo once                                 # scan once and download
bingpopo run --interval 1200                  # stay running, one round every 20 minutes
```

Desktop: unzip and double-click the exe, then paste a video link on the Parse page or a creator / favorites link on the Archive page.

## Docs

Docs are in Chinese:

- [CLI reference](docs/CLI.md): subcommands, options, baseline rules, development and tests
- [Desktop app](docs/GUI.md): the six pages, data directory and packaging
- [Config](docs/CONFIG.md): `config.json` fields, naming templates, `state.db` schema and webhook
- [Archive layout](docs/ARCHIVE.md): directory layout, audio-mode differences, part naming, `索引.md` and `info.json`
- [Limits](docs/LIMITS.md): known limits and scope of use

## License and credits

Released under the [MIT](LICENSE) license. Some design ideas come from the public implementation of [Bili23-Downloader](https://github.com/ScottSloan/Bili23-Downloader) (GPL-3.0); the code here is written independently and does not reuse its source.

Author: [冰魄暗魂 / ShadowFrost](https://space.bilibili.com/2662258) · [GitHub](https://github.com/bingpoanhun) · Report issues in [Issues](https://github.com/bingpoanhun/bingpopo/issues). Changelog in [更新日志.txt](更新日志.txt).

This tool is for personal backup of content you have the right to access. Follow the Bilibili terms of service, do not redistribute or use it commercially, and do not bypass paywalls, premium membership or region limits.
