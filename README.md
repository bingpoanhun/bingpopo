<img src="assets/icon.png" width="96" alt="冰魄魄方舟 图标">

# 冰魄魄方舟（ShadowFrost / bingpopo）

> B 站 UP 主 / 收藏夹 **追更归档器**（命令行，无人值守）+ **冰魄魄方舟（ShadowFrost）** 桌面下载器（PySide6 + Fluent Design）。
>
> 作者 [冰魄暗魂 / ShadowFrost](https://space.bilibili.com/2662258) · [GitHub @bingpoanhun](https://github.com/bingpoanhun) · [仓库源码](https://github.com/bingpoanhun/bingpopo)

你告诉它盯谁（UP 主空间 / 收藏夹），它按间隔去扫：有新投稿、新收藏就自动入队下载；收藏夹里某条内容消失了，账本里记为 `deleted`，**已经下载到本地的文件原样保留**。下载按「一期一个文件夹」的归档布局落盘，每期带 `info.json` 元数据快照，每个追更项根目录自动维护一份 `索引.md`。只想听声音的追更目标可以开**音频模式**（`bingpopo add <链接> --audio-only`）：只下音频（默认 `.m4a`，也可选 `mp3` / `flac`）+ 封面，不下载视频。

> 定位一句话：Bili23-Downloader 是「你贴链接、它帮你下」；bingpopo 是「盯着你关注的人和收藏夹，有新就自动下、被删了也留底」的后台服务。同一仓库里还有一位桌面搭档 **冰魄魄方舟（ShadowFrost，包名 `bingpopo-gui`）**：贴链接解析 / 选画质下载 / 浏览收藏夹，适合手动下单个视频；追更归档交给 CLI（或 GUI 里的「追更」页，见下文）。

---

## 作者与链接

| 项目 | 地址 |
|---|---|
| 作者 | 冰魄暗魂 / ShadowFrost |
| B 站主页 | https://space.bilibili.com/2662258 |
| GitHub 主页 | https://github.com/bingpoanhun |
| 源码仓库 | https://github.com/bingpoanhun/bingpopo |
| 问题反馈 | https://github.com/bingpoanhun/bingpopo/issues |

---

## 与 Bili23-Downloader 的区别

| | Bili23-Downloader | bingpopo |
|---|---|---|
| 使用方式 | 手动贴链接、解析、下载 | 添加 UP 主 / 收藏夹，定时轮询、自动入队 |
| 核心场景 | 我想下载某个视频 | 追更 + 归档（收藏夹被删也留有账本与文件） |
| 界面 | 桌面 GUI | 命令行（适合常驻后台、计划任务、小主机）；同仓库的 冰魄魄方舟（ShadowFrost）提供桌面端，并可打开「追更」页操作同一份账本 |
| 去重与增量 | 以任务为中心 | SQLite 账本，按 `(watch, bvid, cid, page)` 唯一约束去重；UP 主遇已知即停，收藏夹全量比对 |
| 归档产物 | 视频文件 | 按年月归档的期目录 + `info.json` 元数据快照 + watch 级 `索引.md` |
| 失败恢复 | 手动重试 | 失败自动下一轮重试（上限 3 次）；分块断点续传；进程中断自恢复 |
| 通知 | — | 通用 webhook，每轮汇总 POST JSON |
| 代码关系 | — | **独立实现**，未复用其代码；部分设计思路参考，故本项目可用 MIT |

---

## 功能（v1）

- **追更目标**：UP 主空间（`space.bilibili.com/<mid>`）、收藏夹（`.../favlist?fid=<id>`、`.../medialist/detail/ml<id>`）；其他链接明确拒绝并提示。
- **默认只追新**：`add` 默认把当前可见内容记为「已见」（基线），**不下载历史**；之后的新投稿 / 新收藏才入队。想连当前可见内容一起补下用 `add --backfill`。
- **轮询**：`once` 单轮；`run` 常驻循环（Ctrl-C / Ctrl-Break 干净退出）。
  - UP 主：按发布时间从新到旧，遇到账本里已有的 bvid 即停；新投稿的**所有分P**都入队。
  - 收藏夹：翻页拉全量；新条目入队；本轮完整拉取成功时，账本里已有但列表里消失的条目标 `deleted`（文件保留）。
- **下载**：DASH 最高可用画质（可配 qn / 编码）→ 视频+音频多线程分块下载（断点续传）→ ffmpeg 无损封装 mp4/mkv → 弹幕 XML、字幕 SRT、封面原图；默认同时下 2 个条目。
- **音频模式（只要声音 + 封面，多音频格式）**：`bingpopo add <链接> --audio-only` 给某个追更项开「音频模式」（不想每次写也可以把 config 的 `download.audio_only` 设成 `true` 当默认；已有追更项用 `bingpopo mode <id> audio|video` 切换）。
  - 下载时**跳过视频流**：不挑视频、不下载视频、不 merge；用 `pick_audio` 取最佳音频流（按码率最高，含 B 站更高码率的 **Hi-Res 无损（FLAC）** / **杜比全景声（ec-3）** 音轨；也可用 `download.audio_quality` 指定 30280 / 30232 / 30216 / 30250 / 30251 等音质 id）。
  - **输出格式可选**（`download.audio_format`，用 `bingpopo config download.audio_format mp3|flac|m4a` 或追更页下拉切换）：
    - `m4a`（**默认**）：原流直接落盘，**不重编码、不需要 ffmpeg**（AAC / 杜比 ec-3 原样存进 MP4 容器）；
    - `mp3`：ffmpeg `libmp3lame` 320k（CBR）转码；
    - `flac`：ffmpeg `flac` 无损编码（源已经是 FLAC 时不重编码直接落盘）。
  - **扩展名按音轨 codecs 定**：AAC → `.m4a`、FLAC（Hi-Res 无损）→ `.flac`（**`m4a` / `flac` 两档遇到 FLAC 原流都直接落 `.flac`，不重编码**）、杜比 ec-3 → `.m4a`（ec-3 放 MP4 容器合法）。
  - **体积量级**：只下音频通常只有同一条视频体积的几分之一到十几分之一——实测同一条 109 秒视频（`BV1fd4y117xT`）：4K HEVC 视频流 72.9 MB → 最佳音频流 30280 直存 `.m4a` 4.3 MB（约 1/17）；另一条 213 秒视频最佳音频流直存 `.m4a` 为 5.4 MB。
  - **弹幕 / 字幕跳过**（音频用不上），**封面照下**；`info.json` 标注 `"mode": "audio_only"`，`stream` 里只有 `audio` 并写上 `codec`（aac / flac / ec-3）与 `format`（最终落盘格式 m4a / flac / mp3）；`索引.md` 照常生成并多一行「模式：仅音频」。
  - 老视频没有 DASH 音频流（只有合成流 `durl`）时：整段下到临时文件，`m4a` 档用 ffmpeg `-c copy` 只抽音轨，`mp3` / `flac` 档按所选格式转码。
  - 多P 每 P 一个音频文件：目录模板、文件名规则（`{title}` / `P{p:02d} {part}` / 乱名回退 `P{p:02d}`）完全同普通追更项，扩展名跟着格式/音轨 codecs 走（文件名模板里写了 `.mp4` / `.mkv` 会被换成目标扩展名）。
  - `bingpopo list` 的「模式」列显示 `音频` / `视频`；`status` 每行带 `音频模式` / `视频模式`（`--json` 里是 `audio_only: true/false`）。
- **归档布局**：`<downloads>/<watch名>/<YYYY-MM>/<YYYY-MM-DD> <标题> [<bvid>]/`；单P 文件名 `{title}.mp4`；多P 默认 `P{NN} {part}.mp4`，若分P名是 B 站自动生成的乱名（空、与标题相同、纯数字、`video_xxx`、UUID/32位hex、≥16位含数字的随机串）则只用 `P{NN}.mp4`；每期目录写 `info.json`。
- **索引**：每个 watch 根目录一份 `索引.md`（日期 | 标题 | BV | 状态），每次 `once`/`run` 有变化自动重写；`bingpopo index [--watch N] [--all]` 可手动重建（默认跳过停用的 watch，`--all` 包含停用项，`--watch N` 指定项无论是否停用都建）；`deleted` 条目单列「已消失（本地留底）」区块。
- **账本**：SQLite（`watches` / `items`），状态 `pending → downloading → done / failed / deleted`，失败下一轮重试，最多 3 次。
- **命名模板**：`{title}` `{part}` `{p}` `{bvid}` `{up}` `{watch}` `{date}` `{year}` `{month}` `{day}` `{cid}`（支持 `{p:02d}` 这类格式规范）。
- **通知**：配置 `notify.webhook_url` 后，每轮有新完成 / 新 deleted 时 POST 一次汇总 JSON；不配置不发。
- **登录**：`bingpopo login` 终端扫码（附 PNG），Cookie 保存到数据目录；不登录也能追公开内容（收藏夹需要登录）。
- **日志**：`<data-dir>/logs/bingpopo.log`（滚动）+ 控制台（stderr）。

---

## 安装

要求：Python ≥ 3.10；ffmpeg（在 `PATH` 中，或用环境变量 `BINGPOPO_FFMPEG` 指定可执行文件）。**命令行运行时零第三方依赖**（纯标准库）。

```bash
pip install .                # 或开发模式：pip install -e ".[dev]"
bingpopo --version
```

Windows 上如果没有 ffmpeg：下载 ffmpeg 解压后把 `ffmpeg.exe` 所在目录加入 PATH，或 `set BINGPOPO_FFMPEG=D:\tools\ffmpeg\bin\ffmpeg.exe`。

### 冰魄魄方舟（ShadowFrost）桌面下载器

同仓库的 `bingpopo_gui` 是一个基于 **PySide6 + qfluentwidgets** 的 Fluent Design 桌面应用，面向「手动下视频」的场景：

- **解析**：BV/av 号、视频链接、b23.tv 短链、分P、番剧 ep/ss
- **下载**：选画质（8K / 杜比视界 / HDR / 4K / 1080P60 …）、编码（AVC/HEVC/AV1）、音质、MP4/MKV；多线程分块 + 断点续传 + 暂停继续 + 多任务并行 + 全局限速
- **收藏**：收藏夹 / 订阅合集 / 稍后再看 / 历史记录，虚拟化卡片网格（QListView + 模型 + 自绘 delegate，参考 Bili23 的列表实现）；每页 40 条、分页结果短时缓存 + 下一页预取 + 封面内存 LRU/磁盘缓存 + keep-alive 连接池
- **追更**（v1.3 起）：侧边栏「追更」分栏，复用 CLI 的 `store / scheduler / watchlist / core` 后端操作同一份账本：
  - 粘贴 UP 主空间链接或收藏夹链接添加追更项；可勾「音频模式（只下音频 + 封面）」「补下当前可见（backfill）」
  - 「音频格式」下拉（m4a 原流直存 / mp3 320k / flac 无损）：切换即写入 `config.json` 的 `download.audio_format`，之后下载的音频按所选格式保存
  - 每项可勾选启用/停用、切换音频模式；选中后「删除选中」
  - 「立即扫一轮」跑一轮 `run_round`（扫描 + 下载）；「常驻轮询：开/关」按所选间隔（5 分钟 ~ 6 小时）自动跑；「重建索引」重写全部 `索引.md`
  - 顶部账本统计（追更项 / 已下 / 待下 / 失败 / 已消失）与一行运行状态/日志；下方「已消失（本地留底）」列出被删收藏的本地文件
  - 「打开下载目录」「打开 索引.md」直达归档产物；登录态直接用 GUI 的扫码登录（共用同一个 CookieJar），并把 cookies 同步到追更数据目录供命令行使用
- **其它**：扫码登录、深/浅色主题、任务队列持久化、可执行文件打包

GUI 运行需要额外依赖（CLI 不需要）：

```bash
pip install -e ".[gui]"       # 安装 PySide6 与 PySide6-Fluent-Widgets
bingpopo-gui                  # 或 python -m bingpopo_gui
```

也可以 `pip install ".[gui]"` 装正式版。ffmpeg 与 CLI 相同：放 `PATH`，或放在程序目录的 `ffmpeg/ffmpeg.exe`。

**数据目录（首次运行自动迁移）**

| 用途 | 位置 | 说明 |
|---|---|---|
| GUI 自身设置 / 任务 / 登录态 / 封面缓存 | `%LOCALAPPDATA%\bingpopo-gui\` | `settings.json`、`cookies.json`、`history.json`、`tasks.json`、`cover_cache/`、`qr_tmp.png`；可用环境变量 `BINGPOPO_GUI_DATA_DIR` 覆盖 |
| 追更账本 / 配置 / 下载 / 日志 | `%LOCALAPPDATA%\bingpopo\`（与 CLI 完全相同） | `state.db`、`config.json`、`downloads/`、`logs/`；和命令行 `bingpopo` 共用，CLI 里 `bingpopo status` 能看到 GUI 追更页的账本 |

旧版「冰魄的B站视频下载助手」的 `settings.json / cookies.json / history.json / tasks.json` 会在首次启动时**自动复制**到 `%LOCALAPPDATA%\bingpopo-gui\`（只补缺失文件，不删除旧目录），用户不用重新登录或重设下载目录。

**与 CLI 的关系**：同一个仓库、同一位作者、同一份数据约定。GUI 是下载器（解析 / 选画质 / 收藏夹浏览 / 手动下载）；CLI 是常驻后台的追更归档器；GUI 的「追更」页复用 CLI 的 `store / scheduler / watchlist / core` 后端操作同一份账本，两边看到的是同一批追更项与已消失留底。

### 打包 Windows 桌面版（PyInstaller）

仓库自带 onedir 打包与冒烟脚本，需系统 Python 3.11（已装 PySide6 / PySide6-Fluent-Widgets / PyInstaller）；ffmpeg 复用本机已有的 `ffmpeg.exe`：

```bash
I:\python311\python.exe packaging\build_gui.py
I:\python311\python.exe packaging\smoke_gui.py "I:\冰魄的软件\冰魄魄方舟\冰魄魄方舟.exe"
```

- `packaging/build_gui.py`：以 `packaging/entry_gui.py` 为入口打 `--onedir --windowed` 包（带 `app.ico`，含 `bingpopo`、`bingpopo_gui` 与 qfluentwidgets 资源，排除 QtWebEngine / numpy / scipy 等大件）；输出到 `dist\冰魄魄方舟\`，部署到 `I:\冰魄的软件\冰魄魄方舟\`，建快捷方式 `I:\冰魄的软件\冰魄魄方舟.lnk`（旧 `冰魄魄GUI` 目录与 `冰魄魄 GUI.lnk` 改名保留/清掉，不留两个），并打 `dist\shadowfrost-v<版本>-win64.zip`（含 ffmpeg，作 GitHub Release 附件）。
- `packaging/entry_gui.py`：双击入口；支持 `--version`（窗口模式可用 `BINGPOPO_VERSION_OUT` 指定输出文件），并把同目录 `ffmpeg\ffmpeg.exe` 设为 `BINGPOPO_FFMPEG`。
- `packaging/smoke_gui.py <exe>`：在隔离的 `%LOCALAPPDATA%` / `%TEMP%` 下验证 `--version`、启动 GUI 核对标题 `冰魄魄方舟 v<版本>`、观察数秒后用 `WM_CLOSE` 正常退出。

---

## 快速开始

```bash
bingpopo login                                   # 扫码登录（可选；收藏夹必需）
bingpopo status                                  # 登录是否有效、追更项与账本统计
bingpopo add https://space.bilibili.com/2        # 追一个 UP 主：当前投稿记为已见，之后有新才下
bingpopo add https://space.bilibili.com/2 --audio-only          # 音频模式：只要声音 + 封面，不下视频
bingpopo config download.audio_format mp3        # 音频输出格式：m4a（默认，原流直存）/ mp3（320k）/ flac（无损）
bingpopo add "https://space.bilibili.com/12345/favlist?fid=67890"   # 追一个收藏夹
bingpopo add https://space.bilibili.com/2 --backfill   # 例外：把当前可见内容全部补下
bingpopo list
bingpopo mode 1 video                            # 切换追更项模式：audio（音频模式）↔ video（默认）
bingpopo once                                    # 扫一轮并下载新条目
bingpopo run --interval 1200                     # 常驻：每 20 分钟一轮，Ctrl-C 退出
bingpopo index                                   # 手动重建启用 watch 的 索引.md（--all 包含停用项）
bingpopo remove 1                                # 移除追更项（账本删除，文件保留）
```

### 默认只追新（基线）

`add <链接>` 会先拉一次当前列表并记成**基线**（UP 主记「最新一条投稿的发布时间」，收藏夹记「当前全部 bvid 集合」）：

- 基线内的内容**不入队、不下载**；
- 添加之后出现的**新投稿（含其所有分P）/ 新收藏**才入队下载；
- 收藏夹基线内旧收藏之后被删，也不会进「已消失（本地留底）」（它们从未入账）；
- 如果添加时网络失败（或用了 `--no-fetch`），watch 以「基线待建立」状态加入：**首次成功轮询时把当时可见内容记为已见（不入队不下载）**，之后照常追新。

想连当前可见内容一起补下（把历史全入队）用：

```bash
bingpopo add <链接> --backfill                   # 不记基线；下一轮 once 把当前可见条目全部入队
bingpopo once --scan-only                        # 只扫描入账，不下载；可先观察会入队什么
```

`add` 默认会联网获取 UP 名 / 收藏夹名作为追更名（同时用作下载子目录名）；`--name 名字` 可自定义；`--no-fetch` 完全离线（不解析名称、不抓初始列表，基线待首次轮询建立，名称用 `--name` 或默认 `UP_<mid>` / `收藏夹_<media_id>`）。

### 命令一览

| 命令 | 说明 |
|---|---|
| `login` | 扫码登录，Cookie 保存到 `<data-dir>/cookies.json` |
| `status [--json] [--offline]` | 显示登录是否有效、追更项、账本统计 |
| `add <url> [--name N] [--backfill] [--no-fetch] [--audio-only]` | 添加 UP 主空间或收藏夹；默认只记基线、不下载历史；`--audio-only` = 音频模式（只下音频 + 封面，不下视频；输出格式看 `download.audio_format`：m4a 默认 / mp3 / flac；不带这个开关时用 config 的 `download.audio_only` 作默认，带了以开关为准） |
| `list [--json]` | 列出追更项（「模式」列：音频 / 视频） |
| `mode <id> <audio\|video>` | 切换追更项下载模式：`audio` = 音频模式（只下音频 + 封面，格式看 `download.audio_format`），`video` = 视频 + 音频（默认）。只影响之后的下载，已下载的文件不转换、不删除 |
| `remove <id>` | 移除追更项与账本（不删已下载文件） |
| `index [--watch N] [--all]` | 重建 watch 根目录下的 `索引.md`：默认只重建启用的 watch；`--all` 包含停用（enabled=0）项；`--watch N` 只重建指定项（无论是否停用） |
| `once [--scan-only]` | 扫描一轮并下载；有追更项扫描失败时退出码 1（其余项仍会继续处理） |
| `run [--interval S] [--scan-only]` | 常驻循环；首次立即扫一轮；Ctrl-C / Ctrl-Break 干净退出（退出码 0） |
| `config [<键> <值>]` | 不带参数：显示数据目录与当前生效配置；带 `节.键 值`（如 `config download.audio_format mp3`）：校验后写入 `config.json`，非法值拒绝且不写入 |

全局选项：`--data-dir DIR`（放在子命令前后均可），或环境变量 `BINGPOPO_DATA_DIR`。

---

## 数据目录

默认位置：

- Windows：`%LOCALAPPDATA%\bingpopo\`
- macOS：`~/Library/Application Support/bingpopo/`
- 其它：`$XDG_DATA_HOME/bingpopo` 或 `~/.local/share/bingpopo/`

结构：

```
<data-dir>/
├── config.json     配置（首次运行自动生成默认配置）
├── cookies.json    登录 Cookie（由 login 写入，请勿提交或外泄）
├── state.db        SQLite 账本（watches / items）
├── downloads/      下载根目录（默认布局见下）
└── logs/
    └── bingpopo.log   DEBUG 级滚动日志（2MB × 3）；控制台只显示 INFO 以上
```

### 归档布局（默认下载结构）

```
downloads/
└── 碧诗/                                      # <watch 名>/
    ├── 索引.md                                # watch 级索引（自动维护）
    ├── 2026-07/                               # <YYYY-MM>/（投稿发布月份）
    │   └── 2026-07-12 帮不帮？ [BV1ujNV6qEXg]/  # <YYYY-MM-DD> <标题> [<bvid>]/
    │       ├── P01.mp4                        # 多P：分P名是乱名（video_xxx/UUID 等）→ P{NN}.mp4
    │       ├── P02 幕后花絮.mp4               # 正常自定义分P名 → P{NN} {part}.mp4
    │       ├── info.json                      # 该期元数据快照（多P 时每P 在 pages 数组）
    │       ├── P01.danmaku.xml                # 弹幕（可选）
    │       ├── P01.srt                        # 字幕（可选）
    │       └── P01.cover.jpg                  # 封面（可选）
    └── 2026-06/
        └── 2026-06-01 某个单P视频 [BV1xxxxxxxxx]/
            ├── 某个单P视频.mp4                # 单P：{title}.mp4
            ├── info.json
            └── 某个单P视频.cover.jpg
```

- 日期全部来自投稿发布时间 `pubdate`（本地时区）；`pubdate` 缺失时退回当前日期。
- 旧版本/自定义模板下载的文件不会被移动或删除；新布局只影响之后的下载。
- 修改 `download.template` / `download.filename` 可自定义布局，详见下文。

#### 音频模式（`--audio-only` / `mode <id> audio`）的落盘差异

目录结构和上面完全一样，只有这几点不同：

```
downloads/碧诗/2026-07/2026-07-12 帮不帮？ [BV1ujNV6qEXg]/
├── P01.m4a                    # 多P：每P一个音频文件（默认 m4a；mp3 / flac 档为 .mp3 / .flac）
├── P02 幕后花絮.m4a
├── info.json                  # 带 "mode": "audio_only"，stream 里只有 audio（含 codec/format）
└── P01.cover.jpg              # 封面照下（每P与对应音频文件同目录同名）
```

- **输出格式**看 `download.audio_format`（默认 `m4a`）：`m4a` 原流直存不重编码、不需要 ffmpeg；`mp3` 用 ffmpeg `libmp3lame -b:a 320k`；`flac` 用 ffmpeg `flac` 无损编码。`download.container`（mp4/mkv）对音频模式无效；文件名模板里写了 `.mp4`/`.mkv`/`.m4a`/`.mp3`/`.flac` 都会换成目标扩展名。
- **扩展名按音轨 `codecs` 判定**：AAC（`mp4a.*`）→ `.m4a`；FLAC（`flac`，B 站 Hi-Res 无损音轨）→ 在 `m4a` / `flac` 档都**直接落 `.flac`、不重编码**；杜比（`ec-3`）→ `.m4a`（ec-3 放 MP4 容器合法）。`pick_audio` 默认按码率最高取流，所以有 Hi-Res / 杜比音轨时会自动选到它们。
- 不产出 `.danmaku.xml` / `.srt`；封面 `.cover.jpg` 照下（`download.cover=false` 时仍按配置不抓）。
- `m4a` 档的 DASH 音频流（fMP4）原样直存，**不重编码、不用 ffmpeg**；实测真实 B 站视频（213 秒）最佳音频流 30280 直存 `.m4a` 为 5.4MB，`ffprobe` 识别为 `mov,mp4,m4a` 容器、AAC-LC 48kHz 立体声，全片解码无错误。体积量级：同一条 109 秒视频（`BV1fd4y117xT`）4K HEVC 视频流 72.9 MB → 最佳音频流 30280 直存 `.m4a` 4.3 MB（约 1/17）。
- 需要转码时（`mp3` 档、`flac` 档遇到 AAC 源）：原流先下到 `<成品名>.src.m4s`，ffmpeg 转完写 `<成品名>.converting` 再原子改名，临时文件清理；转换失败该条目记失败（下一轮重试），不留半截成品。
- 老视频没有 DASH 音频流（只有合成流 `durl`）时：整段下到 `<成品名>.durl.mp4` → `m4a` 档 `ffmpeg -map 0:a:0 -c copy` 只抽音轨（不重编码）；`mp3` / `flac` 档按所选格式转码 → 删临时文件。

**多P 文件名规则**（`download.filename` 留空时的自动命名）：`P{NN} {part}`，但如果分P名被判为「乱名」则省略 `{part}`，只用 `P{NN}`。判为乱名的规则（`archive.is_meaningful_part_name`）：

1. 空或全空白；
2. 与视频标题相同（上传者没单独给分P起名）；
3. 纯数字（如 `1`、`002`、`20240101`）；
4. `video_xxx` / `video-xxx` 形式（B 站自动生成，如 `video_9d999842-78bb-...-mu0-...`）；
5. UUID（带/不带连字符、大小写、花括号）或 32 位十六进制串；
6. 长随机串：长度 ≥ 16、只含 `[0-9A-Za-z_+/=-]`（无空格/中文/标点）且至少含一个数字。

其余（中文名、`Part 2 幕后花絮`、`OP`、`P2`、带空格的长英文名等）视为正常分P名，保留在文件名里。索引标题里也同样会隐藏乱名分P名。

### 索引.md

每个 watch 根目录自动维护，自由格式 Markdown，固定列为 `日期 | 标题 | BV | 状态`：

```markdown
# 碧诗 · 追更索引

- 类型：UP主空间（space 2）
- 追更 ID：1
- 启用：是
- 更新时间：2026-12-31 23:59:00
- 条目：11（已下 10 / 待下 0 / 失败 1 / 已消失 0）

## 条目

| 日期 | 标题 | BV | 状态 |
| --- | --- | --- | --- |
| 2026-07-12 | 帮不帮？ · P02 | BV1ujNV6qEXg | 已下 |
| 2026-07-01 | 新视频 | BV1yyyyyyyyy | 待下 |
| 2026-06-20 | 失败视频 | BV1zzzzzzzzz | 失败 |

## 已消失（本地留底）

| 日期 | 标题 | BV | 状态 |
| --- | --- | --- | --- |
| 2025-12-01 | 被删的收藏 | BV1xxxxxxxxx | 已消失 |
```

- 状态：`已下`（done）/ `待下`（pending、downloading）/ `失败`（failed）/ `已消失`（deleted，单独区块）。
- 音频模式的追更项在头部多一行 `- 模式：仅音频（只下音频 + 封面，不下视频）`（紧跟在 `- 启用` 之后），其余列与区块不变。
- 正常条目按日期倒序；多P条目每P一行，标题后附 `· P{NN}`，分P名正常时再附 ` {part}`（乱名不显示）。
- 每次 `once` / `run` 里账本有变化（新入队、完成、失败、deleted、中断恢复）就重写对应 watch 的索引；`bingpopo index [--watch N] [--all]` 可随时手动重建：
  - 默认只重建**启用**（enabled=1）的 watch，**跳过停用的 watch**（其索引文件保持原样）；
  - `--all` 强制包含停用的 watch；
  - `--watch N` 只重建指定 ID，无论它是否停用。
- `add` 时会先生成一份空索引，让归档目录立即可见。

### info.json（每期文件夹一份）

写入/合并到成品所在目录的 `info.json`。单P 时该页字段同时平铺到顶层；多P 时每页信息在 `pages` 数组里。拿不到的字段不写。

```json
{
  "bvid": "BV1ujNV6qEXg",
  "aid": 123456789,
  "title": "帮不帮？",
  "parts": 2,
  "url": "https://www.bilibili.com/video/BV1ujNV6qEXg",
  "watch": {"id": 1, "name": "碧诗", "kind": "up"},
  "up": {"name": "碧诗", "mid": 2},
  "pubdate": 1783878096,
  "pubdate_text": "2026-07-12 20:21:36",
  "cover": "http://i0.hdslb.com/bfs/archive/xxx.jpg",
  "pages": [
    {
      "page": 1, "parts": 2, "cid": 39891898365,
      "part": "video_9d999842-...", "duration": 11,
      "url": "https://www.bilibili.com/video/BV1ujNV6qEXg?p=1",
      "file": "P01.mp4",
      "downloaded_at": "2026-12-31 23:58:10",
      "fetched_at": "2026-12-31 23:58:10",
      "stream": {"video": {"quality": 80, "codec": "hevc", "width": 1080, "height": 1920, "fps": 24, "bandwidth": 2340000},
                 "audio": {"id": 30280, "bandwidth": 89000}},
      "extras": {"danmaku": "P01.danmaku.xml", "subtitle": "P01.srt", "cover": "P01.cover.jpg"}
    },
    {"page": 2, "...": "同结构"}
  ],
  "updated_at": "2026-12-31 23:58:12"
}
```

单P 时顶层还会平铺 `page / parts / cid / part / duration / url / file / stream / extras / mode / downloaded_at / fetched_at`。已存在成品再次触发下载时也会补齐/刷新 `info.json`（上次记下的 `stream` 选流信息会保留，不会被复用时的空值抹掉）。

**音频模式条目**：顶层与 `pages` 每页都带 `"mode": "audio_only"`，`file` 是实际落盘文件（默认 `.m4a`；mp3 / flac 档或 Hi-Res FLAC 原流会不同），`stream` 里只有 `audio`、没有 `video`，`audio` 额外写 `codec`（`aac` / `flac` / `ec-3`）与 `format`（最终落盘格式 `m4a` / `flac` / `mp3`），`extras` 只有 `cover`（没有 danmaku/subtitle）：

```json
{
  "mode": "audio_only",
  "file": "标题.flac",
  "stream": {"audio": {"id": 30251, "bandwidth": 1500000, "codecs": "flac",
                       "codec": "flac", "format": "flac"}},
  "extras": {"cover": "标题.cover.jpg"}
}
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
    "audio_only": false,
    "audio_format": "m4a",
    "template": "{year}-{month}/{year}-{month}-{day} {title} [{bvid}]",
    "filename": "",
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
| `download.audio_quality` | `0` | 音质 id：`0` 最高码率（30280=192K、30232=132K、30216=64K，账号有权限时含 30250=杜比全景声、30251=Hi-Res 无损、30380=杜比 ec-3） |
| `download.container` | `"mp4"` | `mp4` 或 `mkv`（音频模式不受它影响，扩展名按音轨 codecs 与 `download.audio_format` 定） |
| `download.audio_only` | `false` | 音频模式默认值：`true` 时 `add` 不带 `--audio-only` 也按音频模式新建追更项；带 `--audio-only` 以开关为准；已有追更项用 `mode <id> audio\|video` 切换 |
| `download.audio_format` | `"m4a"` | 音频模式输出格式：`m4a`（默认，原流直存不重编码）/ `mp3`（ffmpeg libmp3lame 320k）/ `flac`（ffmpeg flac 无损，源已是 FLAC 时直接落盘）；用 `bingpopo config download.audio_format mp3` 或追更页「音频格式」下拉修改；原流是 FLAC（Hi-Res）时 `m4a` / `flac` 都直接落 `.flac` |
| `download.template` | 归档布局（见上） | 相对 `<下载根>/<watch 名>/` 的**目录模板**，可含 `/` 分多级；空串 = 直接放 watch 根目录 |
| `download.filename` | `""` | **文件名模板**；留空自动：单P `{title}`，多P `P{p:02d} {part}` |
| `download.danmaku` / `subtitle` / `cover` | `true` | 是否保存弹幕 XML / 字幕 SRT / 封面原图（与视频同目录同名） |
| `download.max_retries` | `3` | 下载失败（含需要登录、风控）的最大尝试次数 |
| `poll.interval` | `1200` | `run` 的默认轮询间隔（秒）；`--interval` 可覆盖 |
| `poll.space_page_size` | `30` | UP 主投稿列表每页条数 |
| `poll.max_space_pages` | `3` | UP 主单轮最多翻几页（用于补漏；遇到账本已有的 bvid 即停） |
| `poll.fav_page_size` | `20` | 收藏夹每页条数 |
| `poll.max_fav_pages` | `100` | 收藏夹单轮最多翻几页；未拉完时不作 deleted 判定、也不建立基线 |
| `poll.page_delay_s` | `0.2` | 展开分P / 翻页之间的礼貌延时（秒） |
| `notify.webhook_url` | `""` | 通用 webhook 地址；留空不发 |

### 命名模板

模板分两级：

1. **`download.template`（目录）**：相对 `<下载根>/<watch 名>/` 的目录路径。默认 `{year}-{month}/{year}-{month}-{day} {title} [{bvid}]`，即 `<YYYY-MM>/<YYYY-MM-DD> <标题> [<bvid>]/`。
2. **`download.filename`（文件名）**：留空自动 —— **单P** `{title}`；**多P** 正常分P名用 `P{p:02d} {part}`，乱名（规则见「归档布局 → 多P 文件名规则」）只用 `P{p:02d}`；也可显式指定（所有条目共用，不再套用自动规则）。

可用变量（两级模板都能用）：

| 变量 | 含义 |
|---|---|
| `{title}` | 视频标题 |
| `{part}` | 分P标题 |
| `{p}` | 分P序号（从 1 起）；可写格式规范，如 `{p:02d}` → `01` |
| `{bvid}` | BV 号 |
| `{up}` | UP 名 |
| `{watch}` | 追更名 |
| `{date}` | 投稿日期 `YYYY-MM-DD`（= `{year}-{month}-{day}`） |
| `{year}` | 投稿年份，如 `2026` |
| `{month}` | 投稿月份（补零），如 `07` |
| `{day}` | 投稿日（补零），如 `12` |
| `{cid}` | 分P cid（下载前可能为空） |

- 变量值在代入前会做 Windows 文件名清洗（`\ / : * ? " < > |` → `_`）；模板字面里的非法字符/`..` 也会被清洗，不会逃出 `<下载根>/<watch 名>/`。
- 例 1（默认）：`{year}-{month}/{year}-{month}-{day} {title} [{bvid}]` + 自动文件名 → `2026-07/2026-07-12 帮不帮？ [BV1ujNV6qEXg]/帮不帮？.mp4`（单P）或 `.../P02 xxx.mp4`（多P）。
- 例 2：`template="{up}/{year}"`、`filename="{date} - {title}"` → `某UP/2026/2026-07-12 - 标题.mp4`。
- 例 3：老式扁平布局：`template=""`、`filename="{title}"` → `<watch 名>/<标题>.mp4`。

### 账本与状态

`watches`：`id / kind(up|fav) / target_id / name / added_at / enabled / audio_only / baseline / last_poll_at / last_error`。`audio_only` 为 `1` 表示该追更项处于音频模式（只下音频 + 封面，格式看 `download.audio_format`），默认 `0`（视频模式）。`baseline` 为 JSON：UP 主 `{"pubdate": N}`、收藏夹 `{"bvids": [...]}`，或 `{"pending": true}` 表示「基线待建立」。

`items`：`watch_id / bvid / cid / page / parts / title / part / up_name / up_mid / cover / pubdate / duration / status / file_path / error / attempts / first_seen / last_seen / downloaded_at`，唯一约束 `(watch_id, bvid, cid, page)`。

```
pending ──> downloading ──> done
                │
                └──> failed ──(下一轮重试，attempts 上限 max_retries)──> failed（不再重试）
收藏夹条目在完整拉取成功但本轮列表不可见：任意非 deleted 状态 ──> deleted（保留 file_path）
```

- 服务启动 / 每轮开始时，上次进程中断遗留的 `downloading` 会转为 `failed`（`attempts` 不增加）并在本轮重试。
- 下载时如果成品文件已存在且非空，直接视为成功并补附属文件与 `info.json`，不重复下载。
- 收藏夹里 `deleted` 的条目如果之后又出现：账本保持 `deleted`（视为已归档，文件还在），不会重新下载。
- 旧版本 state.db 自动迁移（`items.up_mid`、`watches.audio_only` 列）：旧库打开即补列，已有追更项默认视频模式（`audio_only=0`），无需手工操作。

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
      "file_path": "C:\\...\\downloads\\某UP\\2026-12\\2026-12-31 新视频 [BV1xx411c7mD]\\新视频.mp4",
      "time": "2026-12-31 12:00:00"
    },
    {
      "event": "deleted", "watch": "我的收藏夹", "watch_id": 2,
      "bvid": "BV1yy411c7mD", "cid": 456, "page": 1,
      "title": "被删的收藏", "up": "某UP", "status": "deleted",
      "file_path": "C:\\...\\downloads\\我的收藏夹\\2026-11\\...\\被删的收藏.mp4",
      "time": "2026-12-31 12:00:00"
    }
  ],
  "timestamp": "2026-12-31 12:00:05",
  "source": "bingpopo"
}
```

`count` 为本轮 `items` 总数；每条 `event` 为 `completed` 或 `deleted`。POST 失败只记日志，不影响本轮结果。

---

## 已知限制（v1）

- 只支持 UP 主空间与收藏夹两类目标；单个视频、番剧、合集/列表页、b23.tv 短链会被拒绝并提示。
- UP 主按「遇到账本已有 bvid 即停」增量：已入库视频**之后新增的分P**不会自动补下。
- 基线只代表添加时刻的列表：`add` 之后新上传的内容才下载；想补下当前可见内容用 `add --backfill`。
- 收藏夹条目非常多（超过 `poll.max_fav_pages` 页）时：拿不到完整列表 → 不建立基线（保持 `pending`）也不做 deleted 判定；需调大页数上限或 `--backfill`。
- 不删除、不移动、不改名本地文件；`remove` 只删账本；模板改动只影响之后的新下载，旧布局文件原样保留。
- 未登录可下公开内容，但画质/收藏夹受账号权限限制；不绕过付费或大会员限制。
- 音频模式默认只保存音频原流（AAC `.m4a`，不重编码不改码率）；需要 mp3 / flac 时设 `download.audio_format`（ffmpeg 转码）；想选音质用 `download.audio_quality`（30280/30232/30216/30250/30251…，`0` 取码率最高）。没有 DASH 音频流的老视频（只有 `durl` 合成流）仍需 ffmpeg 抽音轨，且会先下完整段合成流。
- 音频模式切换（`mode` / `--audio-only`）或修改 `download.audio_format` 只影响之后的下载：已下载的文件（`.mp4` / `.m4a` / `.mp3` / `.flac`）不转换、不删除；同一追更项中途切格式/模式，旧条目保留原文件。
- 通知只有通用 webhook，未内置各 IM 的专用格式。

---

## 开发与测试

运行全部测试（含 GUI 离屏测试，需要安装 `[gui]` 依赖）：

```bash
pip install -e ".[gui,dev]"
pytest
```

GUI 测试使用 `QT_QPA_PLATFORM=offscreen` 与临时数据目录（不会碰真实 Cookie / 任务）。


```bash
pip install -e ".[gui,dev]"
pytest                      # 全套测试（含 GUI 离屏回归），全部 mock，不联网
```

- 源码：`bingpopo/`（`core.py` 接口与下载内核、`store.py` SQLite 账本、`watchlist.py` 链接识别与基线、`scheduler.py` 轮询/下载调度、`archive.py` 归档布局（`info.json` / `索引.md` / 分P乱名判定）、`notify.py` webhook、`cli.py` 命令行、`config.py` 配置与路径、`qr.py` 纯标准库二维码）。
- 测试：`tests/` 用 `FakeClient` / `FakeDownloader` 模拟接口与下载，覆盖账本去重、增量检测、默认/待建立基线、收藏夹 deleted 标记、未拉全不误标、重试上限、归档布局与模板、分P乱名判定与文件名回退、`info.json`、`索引.md` 生成/按需重写/`index` 默认跳过停用项、下载流水线、音频模式（`--audio-only` 参数与 config 默认值、`mode` 切换、只下音频不 merge、`.m4a` 默认命名、`audio_format` m4a/mp3/flac 与 codec→扩展名（AAC→.m4a / FLAC→.flac / ec-3→.m4a）、Hi-Res FLAC 不重编码、真实 ffmpeg 转 mp3/flac 后可解码、`config` 命令改格式与非法值拒绝、多P、`durl` 抽音轨/转码回退、无音频报错、`info.json` 的 `mode`/`stream.codec`/`format`、`索引.md` 模式行、旧库 `watches.audio_only` 迁移）、webhook（本地 HTTP 服务）、CLI 参数与各命令。

---

## 免责声明

本工具仅供个人学习、研究与个人内容备份使用。请只下载你有权访问和保存的内容，并遵守哔哩哔哩用户协议及当地法律法规；**不绕过任何付费墙、大会员限制或地区限制**。请勿用于二次分发、商业用途或任何侵权场景。使用本工具产生的一切后果由使用者自行承担。

## 致谢与许可

部分设计灵感来自 [Bili23-Downloader](https://github.com/ScottSloan/Bili23-Downloader)（GPL-3.0，收藏页虚拟列表 / 封面缓存方案参考了它的公开源码结构）；本项目为独立实现，未复用其代码，故以 MIT 许可发布。

[MIT License](LICENSE) © 2026 冰魄暗魂 / ShadowFrost · https://space.bilibili.com/2662258
