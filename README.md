# bili-watch

B 站 UP 主 / 收藏夹 **追更归档器**（命令行，无人值守）。

你告诉它盯谁（UP 主空间 / 收藏夹），它按间隔去扫：有新投稿、新收藏就自动入队下载；收藏夹里某条内容消失了，账本里记为 `deleted`，**已经下载到本地的文件原样保留**。

> 定位一句话：Bili23-Downloader 是「你贴链接、它帮你下」；bili-watch 是「盯着你关注的人和收藏夹，有新就自动下、被删了也留底」的后台服务。v1 只有 CLI，无 GUI。

---

## 与 Bili23-Downloader 的区别

| | Bili23-Downloader | bili-watch |
|---|---|---|
| 使用方式 | 手动贴链接、解析、下载 | 添加 UP 主 / 收藏夹，定时轮询、自动入队 |
| 核心场景 | 我想下载某个视频 | 追更 + 归档（收藏夹被删也留有账本与文件） |
| 界面 | 桌面 GUI | 命令行（适合常驻后台、计划任务、小主机） |
| 去重与增量 | 以任务为中心 | SQLite 账本，按 `(watch, bvid, cid, page)` 唯一约束去重；UP 主遇已知即停，收藏夹全量比对 |
| 失败恢复 | 手动重试 | 失败自动下一轮重试（上限 3 次）；分块断点续传；进程中断自恢复 |
| 通知 | — | 通用 webhook，每轮汇总 POST JSON |
| 代码关系 | — | **独立实现**，未复用其代码；部分设计思路参考，故本项目可用 MIT |

---

## 功能（v1）

- **追更目标**：UP 主空间（`space.bilibili.com/<mid>`）、收藏夹（`.../favlist?fid=<id>`、`.../medialist/detail/ml<id>`）；其他链接明确拒绝并提示。
- **轮询**：`once` 单轮；`run` 常驻循环（Ctrl-C / Ctrl-Break 干净退出）。
  - UP 主：按发布时间从新到旧，遇到账本里已有的 bvid 即停；新投稿的**所有分P**都入队。
  - 收藏夹：翻页拉全量；新条目入队；本轮完整拉取成功时，账本里已有但列表里消失的条目标 `deleted`（文件保留）。
- **下载**：DASH 最高可用画质（可配 qn / 编码）→ 视频+音频多线程分块下载（断点续传）→ ffmpeg 无损封装 mp4/mkv → 弹幕 XML、字幕 SRT、封面原图；默认同时下 2 个条目。
- **账本**：SQLite（`watches` / `items`），状态 `pending → downloading → done / failed / deleted`，失败下一轮重试，最多 3 次。
- **命名模板**：`{title}` `{part}` `{p}` `{bvid}` `{up}` `{watch}` `{date}` `{cid}`。
- **通知**：配置 `notify.webhook_url` 后，每轮有新完成 / 新 deleted 时 POST 一次汇总 JSON；不配置不发。
- **登录**：`bili-watch login` 终端扫码（附 PNG），Cookie 保存到数据目录；不登录也能追公开内容（收藏夹需要登录）。
- **日志**：`<data-dir>/logs/bili-watch.log`（滚动）+ 控制台（stderr）。

---

## 安装

要求：Python ≥ 3.10；ffmpeg（在 `PATH` 中，或用环境变量 `BILI_WATCH_FFMPEG` 指定可执行文件）。**运行时零第三方依赖**（纯标准库）。

```bash
pip install .                # 或开发模式：pip install -e ".[dev]"
bili-watch --version
```

Windows 上如果没有 ffmpeg：下载 ffmpeg 解压后把 `ffmpeg.exe` 所在目录加入 PATH，或 `set BILI_WATCH_FFMPEG=D:\tools\ffmpeg\bin\ffmpeg.exe`。

---

## 快速开始

```bash
bili-watch login                                   # 扫码登录（可选；收藏夹必需）
bili-watch status                                  # 登录是否有效、追更项与账本统计
bili-watch add https://space.bilibili.com/2        # 追一个 UP 主
bili-watch add "https://space.bilibili.com/12345/favlist?fid=67890"   # 追一个收藏夹
bili-watch list
bili-watch once                                    # 扫一轮并下载新条目
bili-watch run --interval 1200                     # 常驻：每 20 分钟一轮，Ctrl-C 退出
bili-watch remove 1                                # 移除追更项（账本删除，文件保留）
```

**关于首次扫描**：直接 `add` 之后第一次 `once` 会把当前可见的条目都当作新条目入队下载（UP 主默认最多看最新 3 页 × 30 条，收藏夹是全部条目）。如果只想追「添加之后的新内容」，用：

```bash
bili-watch add <链接> --baseline                   # 记录当前已有内容为基线，旧内容不入队、不下载
bili-watch once --scan-only                        # 只扫描入账，不下载；可先观察会入队什么
```

`add` 默认会联网获取 UP 名 / 收藏夹名作为追更名（同时用作下载子目录名）；`--name 名字` 可自定义，`--no-fetch` 不联网直接用 `--name` 或默认名（`UP_<mid>` / `收藏夹_<media_id>`）。

### 命令一览

| 命令 | 说明 |
|---|---|
| `login` | 扫码登录，Cookie 保存到 `<data-dir>/cookies.json` |
| `status [--json] [--offline]` | 显示登录是否有效、追更项、账本统计 |
| `add <url> [--name N] [--baseline] [--no-fetch]` | 添加 UP 主空间或收藏夹 |
| `list [--json]` | 列出追更项 |
| `remove <id>` | 移除追更项与账本（不删已下载文件） |
| `once [--scan-only]` | 扫描一轮并下载；有追更项扫描失败时退出码 1（其余项仍会继续处理） |
| `run [--interval S] [--scan-only]` | 常驻循环；首次立即扫一轮；Ctrl-C / Ctrl-Break 干净退出（退出码 0） |
| `config` | 显示数据目录与当前生效配置 |

全局选项：`--data-dir DIR`（放在子命令前后均可），或环境变量 `BILI_WATCH_DATA_DIR`。

---

## 数据目录

默认位置：

- Windows：`%LOCALAPPDATA%\bili-watch\`
- macOS：`~/Library/Application Support/bili-watch/`
- 其它：`$XDG_DATA_HOME/bili-watch` 或 `~/.local/share/bili-watch/`

结构：

```
<data-dir>/
├── config.json     配置（首次运行自动生成默认配置）
├── cookies.json    登录 Cookie（由 login / 扫码写入，请勿提交或外泄）
├── state.db        SQLite 账本（watches / items）
├── downloads/      下载根目录（默认 <data-dir>/downloads/<watch名>/...）
└── logs/
    └── bili-watch.log   DEBUG 级滚动日志（2MB × 3）；控制台只显示 INFO 以上
```

---

## 配置说明（config.json）

完整默认值：

```json
{
  "download": {
    "dir": "",
    "concurrency": 2,
    "threads": 8,
    "quality": 0,
    "codec": "auto",
    "audio_quality": 0,
    "container": "mp4",
    "template": "{title}",
    "danmaku": true,
    "subtitle": true,
    "cover": true,
    "max_retries": 3
  },
  "poll": {
    "interval": 1200,
    "space_page_size": 30,
    "max_space_pages": 3,
    "fav_page_size": 20,
    "max_fav_pages": 100,
    "page_delay_s": 0.2
  },
  "notify": {
    "webhook_url": ""
  }
}
```

| 字段 | 默认 | 说明 |
|---|---|---|
| `download.dir` | `""` | 下载根目录；留空 = `<data-dir>/downloads`；也可写绝对路径 |
| `download.concurrency` | `2` | 同时下载的条目数（每个条目内部按分P串行） |
| `download.threads` | `8` | 单个文件的分块下载线程数 |
| `download.quality` | `0` | 画质 qn：`0` 最高可用；`80`=1080P、`64`=720P、`32`=480P、`16`=360P |
| `download.codec` | `"auto"` | `auto`（优先 HEVC）/ `avc` / `hevc` / `av1` |
| `download.audio_quality` | `0` | 音质 id：`0` 最高码率（30280=192K、30232=132K、30216=64K） |
| `download.container` | `"mp4"` | `mp4` 或 `mkv` |
| `download.template` | `"{title}"` | 相对 `<下载根>/<watch 名>/` 的命名模板，可含 `/` 分目录 |
| `download.danmaku` / `subtitle` / `cover` | `true` | 是否保存弹幕 XML / 字幕 SRT / 封面原图（与视频同目录同名） |
| `download.max_retries` | `3` | 下载失败（含需要登录、风控）的最大尝试次数 |
| `poll.interval` | `1200` | `run` 的默认轮询间隔（秒）；`--interval` 可覆盖 |
| `poll.space_page_size` | `30` | UP 主投稿列表每页条数 |
| `poll.max_space_pages` | `3` | UP 主单轮最多翻几页（用于补漏；遇到账本已有的 bvid 即停） |
| `poll.fav_page_size` | `20` | 收藏夹每页条数 |
| `poll.max_fav_pages` | `100` | 收藏夹单轮最多翻几页；未拉完时不作 deleted 判定 |
| `poll.page_delay_s` | `0.2` | 展开分P / 翻页之间的礼貌延时（秒） |
| `notify.webhook_url` | `""` | 通用 webhook 地址；留空不发 |

### 命名模板

可用变量：`{title}` 视频标题、`{part}` 分P标题、`{p}` 分P序号、`{bvid}`、`{up}` UP 名、`{watch}` 追更名、`{date}` 发布日期（`YYYY-MM-DD`）、`{cid}`。

- 每个变量值在代入前会做 Windows 文件名清洗（`\ / : * ? " < > |` → `_`）。
- 默认模板 `{title}`；**多P视频**若模板里没有 `{p}`/`{part}`，会自动追加 `/{p} {part}`，例如 `downloads/碧诗/帮不帮？/1 xxx.mp4`。
- 例：`"{date} {up} - {title} [{bvid}]"` → `2026-12-31 某UP - 某标题 [BV1xx].mp4`。
- 模板中的 `..` 等路径片段会被清洗，不会逃出 `<下载根>/<watch 名>/`。

### 账本与状态

`watches`：`id / kind(up|fav) / target_id / name / added_at / enabled / baseline / last_poll_at / last_error`。

`items`：`watch_id / bvid / cid / page / parts / title / part / up_name / cover / pubdate / duration / status / file_path / error / attempts / first_seen / last_seen / downloaded_at`，唯一约束 `(watch_id, bvid, cid, page)`。

```
pending ──> downloading ──> done
                │
                └──> failed ──(下一轮重试，attempts 上限 max_retries)──> failed（不再重试）
收藏夹条目在完整拉取成功但本轮列表不可见：任意非 deleted 状态 ──> deleted（保留 file_path）
```

- 服务启动 / 每轮开始时，上次进程中断遗留的 `downloading` 会转为 `failed`（`attempts` 不增加）并在本轮重试。
- 下载时如果成品文件已存在且非空，直接视为成功并补附属文件，不重复下载。
- 收藏夹里 `deleted` 的条目如果之后又出现：账本保持 `deleted`（视为已归档，文件还在），不会重新下载。

### Webhook

每轮有新完成 / 新 deleted 时 POST 一次（无事件不 POST；未配置 URL 不 POST）：

```json
{
  "event": "round",
  "count": 2,
  "completed": 1,
  "deleted": 1,
  "items": [
    {
      "event": "completed", "watch": "某UP", "watch_id": 1,
      "bvid": "BV1xx411c7mD", "cid": 123, "page": 1,
      "title": "新视频", "up": "某UP", "status": "done",
      "file_path": "C:\\...\\downloads\\某UP\\新视频.mp4",
      "time": "2026-12-31 12:00:00"
    },
    {
      "event": "deleted", "watch": "我的收藏夹", "watch_id": 2,
      "bvid": "BV1yy411c7mD", "cid": 456, "page": 1,
      "title": "被删的收藏", "up": "某UP", "status": "deleted",
      "file_path": "C:\\...\\downloads\\我的收藏夹\\被删的收藏.mp4",
      "time": "2026-12-31 12:00:00"
    }
  ],
  "timestamp": "2026-12-31 12:00:05",
  "source": "bili-watch"
}
```

`count` 为本轮 `items` 总数；每条 `event` 为 `completed` 或 `deleted`。POST 失败只记日志，不影响本轮结果。

---

## 已知限制（v1）

- 只支持 UP 主空间与收藏夹两类目标；单个视频、番剧、合集/列表页、b23.tv 短链会被拒绝并提示。
- UP 主按「遇到账本已有 bvid 即停」增量：已入库视频**之后新增的分P**不会自动补下。
- 首次添加后第一轮会把当前可见条目全部入队（UP 主默认最多 3 页）；用 `add --baseline` 或 `once --scan-only` 控制。
- 收藏夹 deleted 判定只在一轮完整拉取成功时生效（超过 `max_fav_pages` 视为未拉全，本轮不判定）；UP 主不做 deleted 判定。
- 不删除、不移动本地文件；`remove` 只删账本。
- 未登录可下公开内容，但画质/收藏夹受账号权限限制；不绕过付费或大会员限制。
- 通知只有通用 webhook，未内置各 IM 的专用格式。

---

## 开发与测试

```bash
pip install -e ".[dev]"
pytest                      # 102 个测试，全部 mock，不联网
```

- 源码：`biliwatch/`（`core.py` 接口与下载内核、`store.py` SQLite 账本、`watchlist.py` 链接识别、`scheduler.py` 轮询/下载调度、`notify.py` webhook、`cli.py` 命令行、`config.py` 配置与路径、`qr.py` 纯标准库二维码）。
- 测试：`tests/` 用 `FakeClient` / `FakeDownloader` 模拟接口与下载，覆盖账本去重、增量检测、收藏夹 deleted 标记、未拉全不误标、重试上限、命名模板、下载流水线、webhook（本地 HTTP 服务）、CLI 参数与各命令。

---

## 免责声明

本工具仅供个人学习、研究与个人内容备份使用。请只下载你有权访问和保存的内容，并遵守哔哩哔哩用户协议及当地法律法规；**不绕过任何付费墙、大会员限制或地区限制**。请勿用于二次分发、商业用途或任何侵权场景。使用本工具产生的一切后果由使用者自行承担。

## 致谢与许可

部分设计灵感来自 [Bili23-Downloader](https://github.com/ScottSloan/Bili23-Downloader)（GPL-3.0）；本项目为独立实现，未复用其代码，故以 MIT 许可发布。

[MIT License](LICENSE) © 2026 冰魄
