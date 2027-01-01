# 命令行使用（bingpopo）

`bingpopo` 是仓库里的命令行部分：盯着 UP 主空间或收藏夹，有新投稿、新收藏就自动下载，内容被删了本地文件仍然保留。只用 Python 标准库，Python 3.10 及以上。

## 安装

```bash
pip install .              # 正式安装
pip install -e ".[dev]"    # 开发模式，带 pytest
bingpopo --version
```

ffmpeg 用于把 DASH 视频流和音频流封装成 mp4/mkv。把它放进 PATH，或者用环境变量 `BINGPOPO_FFMPEG` 指向可执行文件：

```bash
set BINGPOPO_FFMPEG=D:\tools\ffmpeg\bin\ffmpeg.exe
```

音频模式默认的 m4a 是原流直存，不调用 ffmpeg，也不重编码。

## 命令

| 命令 | 说明 |
| --- | --- |
| `login` | 终端扫码登录，Cookie 保存到 `<数据目录>/cookies.json` |
| `status [--json] [--offline]` | 查看登录是否有效、追更项和下载统计 |
| `add <url> [--name N] [--backfill] [--no-fetch] [--audio-only]` | 添加 UP 主空间或收藏夹。默认只把当前可见内容记为基线，不下载历史；`--audio-only` 开启音频模式；`--backfill` 把当前可见内容全部入队；`--no-fetch` 离线添加，不解析名称也不拉初始列表 |
| `list [--json]` | 列出追更项（含「音频 / 视频」模式列） |
| `mode <id> <audio\|video>` | 切换追更项的下载模式，只影响之后的下载，已下载的文件不动 |
| `remove <id>` | 移除追更项和对应记录，不删本地文件 |
| `index [--watch N] [--all]` | 重建 `索引.md`。默认只重建启用的追更项，`--all` 包含停用项，`--watch N` 只重建指定项 |
| `once [--scan-only]` | 扫描一轮并下载。有追更项扫描失败时退出码为 1，其余项继续处理；`--scan-only` 只扫描入队，不下载 |
| `run [--interval S] [--scan-only]` | 常驻轮询，启动后立即扫一轮，Ctrl-C / Ctrl-Break 干净退出（退出码 0） |
| `config [<键> <值>]` | 不带参数时显示数据目录和当前配置；带 `节.键 值` 时校验后写入 `config.json`，非法值会被拒绝 |

`--data-dir DIR` 可以放在子命令前后，也可以用环境变量 `BINGPOPO_DATA_DIR` 指定数据目录。

## 默认只追新

`add <链接>` 会先拉一次当前列表，记成基线：UP 主记「最新一条投稿的发布时间」，收藏夹记「当前全部 bvid」。

- 基线里的内容不入队，也不下载。
- 基线之后出现的新投稿（含所有分P）或新收藏才入队。
- 收藏夹基线里的旧条目之后被删，不算「已消失」，因为它们从未入过库。
- 添加时如果网络失败，或者用了 `--no-fetch`，追更项以「基线待建立」状态加入；第一次成功轮询时把当时可见的内容记为已见，之后照常追新。

想把当前可见内容一起补下：

```bash
bingpopo add <链接> --backfill        # 不记基线，下一轮 once 全部入队
bingpopo once --scan-only             # 先看会入队哪些，不下载
```

`add` 默认联网取 UP 名或收藏夹名作为追更名（同时用作下载子目录名），`--name` 可以自定义；`--no-fetch` 完全离线，名称回退为 `UP_<mid>` 或 `收藏夹_<media_id>`。

## 追更与下载行为

- UP 主：投稿按发布时间从新到旧翻页，遇到数据库里已有的 bvid 就停，单轮最多翻 `poll.max_space_pages` 页；新投稿的所有分P一起入队。
- 收藏夹：翻页拉全量，新条目入队；只有本轮完整拉取成功时，才会把库里已有但列表里消失的条目标成已消失。没拉全时不建立基线，也不做已消失判断。
- 下载：按 `download.quality` / `download.codec` / `download.audio_quality` 选 DASH 流，分块多线程下载，支持断点续传；之后用 ffmpeg 无损封装成 mp4 或 mkv，同时保存弹幕 XML、字幕 SRT、封面原图（可分别关闭）。
- 失败：下一轮自动重试，最多 `download.max_retries` 次；进程中断留下的 downloading 记录在下次启动时转为失败并重试。
- 已存在的成品文件（非空）直接视为完成，补齐附属文件和 `info.json`，不重复下载。
- 日志写到 `<数据目录>/logs/bingpopo.log`（滚动日志，2MB × 3），控制台只输出 INFO 及以上。

数据目录、配置项、数据库结构和 webhook 见 [CONFIG.md](CONFIG.md)；目录布局和 `索引.md` / `info.json` 格式见 [ARCHIVE.md](ARCHIVE.md)。

## 开发与测试

```bash
pip install -e ".[gui,dev]"
pytest
```

测试全部使用 mock，不联网；GUI 测试用 `QT_QPA_PLATFORM=offscreen` 和临时数据目录，不会读写真实 Cookie 和任务。

源码结构：

- `bingpopo/core.py`：接口与下载内核
- `bingpopo/store.py`：SQLite 数据库
- `bingpopo/watchlist.py`：链接识别与基线
- `bingpopo/scheduler.py`：轮询与下载调度
- `bingpopo/archive.py`：归档布局、`info.json`、`索引.md`、分P乱名判定
- `bingpopo/notify.py`：webhook
- `bingpopo/cli.py`：命令行入口
- `bingpopo/config.py`：配置与路径
- `bingpopo/qr.py`：纯标准库二维码
- `bingpopo_gui/`：桌面端，见 [GUI.md](GUI.md)
