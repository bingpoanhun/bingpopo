<img src="assets/icon.png" width="88" alt="冰魄魄方舟">

# 冰魄魄方舟（Bingpopo Ark）

简体中文 | [English](README.en.md)

[![CI](https://github.com/bingpoanhun/bingpopo/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/bingpoanhun/bingpopo/actions/workflows/ci.yml)
![release](https://img.shields.io/github/v/release/bingpoanhun/bingpopo?label=release)
![stars](https://img.shields.io/github/stars/bingpoanhun/bingpopo)
![version](https://img.shields.io/badge/version-1.5.0-58a6ff)
![license](https://img.shields.io/badge/license-MIT-3da639)
![platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-6e7781)
![python](https://img.shields.io/badge/python-%3E%3D3.10-3776ab)

B 站 UP 主空间与收藏夹的命令行追更归档器（`bingpopo`），附带同仓库的桌面下载器（`bingpopo_gui`）。你给它一个 UP 主或收藏夹链接，它按间隔去扫，有新投稿、新收藏就自动下载；收藏夹里某条内容被删了，本地文件仍然保留，索引里标为已消失。

## 谁适合用

- **追更 UP 主，想留一份本地备份**：把 UP 主空间链接加进追更，之后每有新投稿就自动下载到 `downloads/<追更名>/<YYYY-MM>/`，视频、弹幕、字幕、封面按你的勾选一起存档，不用每次手动翻主页。
- **收藏夹越存越多，怕哪天点开变成「已失效」**：把公开收藏夹加进追更，每轮扫一遍新收藏并下载；哪条被删了，本地文件还在，`索引.md` 和数据库里会标成已消失，能看出缺的是哪条。
- **只想听 ASMR，不想下整段视频**：解析页或命令行切到音频模式，只下音频和封面（m4a 原流直存，也可转 mp3 320k 或 flac），跳过视频流、弹幕和字幕，一个小时的音频只占几十 MB。

## 界面

![解析页](docs/screenshots/parse.png)
解析页：粘贴视频链接后显示分 P 列表、画质 / 编码 / 音质 / 封装选项和附加文件勾选。

![下载页](docs/screenshots/download.png)
下载页：分下载中与已完成两栏，显示并行任务统计与进度条。

![收藏页](docs/screenshots/favorites.png)
收藏页：公开收藏夹的卡片网格，支持搜索、排序与批量入队。

![追更页](docs/screenshots/archive.png)
追更页：追更项列表、顶部状态统计和已消失（本地留底）条目。

![音质下拉](docs/screenshots/audio.png)
音质下拉：可选自动、192K、132K、64K、杜比全景声与 Hi-Res 无损。

![设置页](docs/screenshots/settings.png)
设置页：下载参数配置，右下角提示已保存。

## 能做什么

- 按间隔轮询 UP 主空间或收藏夹，发现新投稿或新收藏后自动下载
- 收藏夹条目失效后保留本地文件，并在 `索引.md` 与 SQLite 数据库中标记为已消失
- 音频模式只下音频与封面（默认 m4a 原流直存，可切 mp3 320k 或 flac），跳过视频流、弹幕与字幕
- 手动解析 BV / av 号、视频链接、b23.tv 短链、分 P 与番剧 ep / ss，支持多线程分块、断点续传、暂停继续与全局限速
- 浏览收藏夹、订阅合集、稍后再看与历史记录，按页缓存并加入下载队列
- 桌面端追更页与命令行共用同一份数据库、配置与下载目录，`bingpopo status` 和 `bingpopo list` 可以直接看到 GUI 里添加的追更项
- 按 `downloads/<追更名>/<YYYY-MM>/<YYYY-MM-DD> <标题> [<bvid>]/` 归档，附带 `info.json` 以及可选的弹幕 / 字幕 / 封面
- 下载失败最多重试 3 次；重启后自动续下中断的任务；有新完成或新消失条目时向 `notify.webhook_url` 发送一次汇总 JSON

## 安装

**桌面版（Windows）**：从 [Releases](https://github.com/bingpoanhun/bingpopo/releases/latest) 下载 `bingpopo-ark-v1.5.0-win64.zip`，解压后运行 `冰魄魄方舟.exe`。包是 onedir 打包，自带 ffmpeg，不需要装 Python。

**命令行**：需要 Python 3.10 及以上和 ffmpeg（放在 PATH 里，或用环境变量 `BINGPOPO_FFMPEG` 指定路径；没装 ffmpeg 时 m4a 原流音频仍可直存，视频封装需要它）。

```bash
pip install .
bingpopo --version
```

桌面版从源码运行：

```bash
pip install -e ".[gui]"
bingpopo-gui          # 或 python -m bingpopo_gui
```

## 快速开始

```bash
bingpopo login                                # 扫码登录；收藏夹需要，UP 主空间可跳过
bingpopo add https://space.bilibili.com/2     # 当前投稿记为已见，之后有新才下载
bingpopo once                                 # 扫一轮并下载
bingpopo run --interval 1200                  # 常驻，每 20 分钟一轮
```

桌面版解压后双击 exe，在「解析」页粘贴视频链接，或在「追更」页粘贴 UP 主空间 / 收藏夹链接。

## 文档

- [命令行参考](docs/CLI.md)：子命令、参数、基线规则、开发与测试
- [桌面端说明](docs/GUI.md)：六个页面的功能、数据目录与打包方法
- [配置说明](docs/CONFIG.md)：`config.json` 字段、命名模板、`state.db` 结构与 webhook
- [归档布局](docs/ARCHIVE.md)：目录结构、音频模式落盘差异、分 P 命名、`索引.md` 与 `info.json`
- [限制与免责](docs/LIMITS.md)：已知限制与使用边界

## 协议与致谢

本项目以 [MIT](LICENSE) 许可发布。部分设计参考了 [Bili23-Downloader](https://github.com/ScottSloan/Bili23-Downloader)（GPL-3.0）的公开实现，代码为独立编写，未复用其源码。

作者：[冰魄暗魂 / ShadowFrost](https://space.bilibili.com/2662258) · [GitHub](https://github.com/bingpoanhun) · 问题反馈请到 [Issues](https://github.com/bingpoanhun/bingpopo/issues)。更新记录见 [更新日志.txt](更新日志.txt)。

本工具仅用于个人备份自己有权访问的内容，请遵守 B 站用户协议，不要用于二次分发或商业用途，也不绕过付费、大会员或地区限制。
