# 桌面版：冰魄魄方舟（Bingpopo Ark）

桌面端基于 PySide6 和 qfluentwidgets，包名 `bingpopo_gui`。它负责手动下载：贴链接解析、选画质、下单个视频、浏览收藏夹、管理下载队列；侧边栏的「追更」页复用命令行那套后端，读写同一份数据库、配置和下载目录。

## 安装与运行

Windows 直接下载 Release 里的 `bingpopo-ark-v1.5.0-win64.zip`，解压后运行 `冰魄魄方舟.exe`。压缩包里带 ffmpeg，不需要另外装 Python。

从源码运行：

```bash
pip install -e ".[gui]"
bingpopo-gui          # 或 python -m bingpopo_gui
```

ffmpeg 的查找顺序和命令行一致：`PATH`，程序目录下的 `ffmpeg/ffmpeg.exe`，或环境变量 `BINGPOPO_FFMPEG`。

## 页面

### 解析

支持 BV / av 号、视频链接、b23.tv 短链、分P、番剧 ep / ss。解析后列出分P或剧集，可以勾选，再选：

- 画质：8K、杜比视界、HDR、4K、1080P 60 等，默认自动（最高）
- 编码：AVC / HEVC / AV1 / 自动
- 音质：自动（最佳）、192K、132K、64K、杜比全景声、Hi-Res 无损
- 封装：MP4 / MKV
- 附加文件：封面、弹幕、字幕

### 下载

多线程分块下载、断点续传、暂停继续、多任务并行、全局限速。任务列表分「下载中」和「已完成」两栏，每行显示标题、画质、大小、进度、速度和状态；任务写盘保存，重启软件后仍在，跑了一半的任务会自动续下。目标文件已存在时按设置处理（默认跳过）。

### 收藏

分收藏夹、订阅合集、稍后再看、历史记录。卡片网格展示封面，每页 40 条；分页结果有短时缓存，并预取下一页；封面走内存 LRU 与磁盘缓存，下载走按 host 分桶的 keep-alive 连接池。底部支持按收藏时间排序、搜索当前收藏夹、全选 / 反选、加入下载队列、立即下载。

### 追更

和命令行共用同一份数据：粘贴 UP 主空间或收藏夹链接即可添加追更项，可勾「音频模式（只下音频 + 封面）」和「补下当前可见（backfill）」。

- 每项可以勾选启用或停用、切换音频模式、删除选中项。
- 「立即扫一轮」跑一轮扫描和下载；「常驻轮询：开 / 关」按所选间隔（5 分钟到 6 小时）自动跑；「重建索引」重写全部 `索引.md`。
- 「音频格式」下拉切换 m4a（原流直存）/ mp3 320k / flac（无损），切换后写入 `config.json` 的 `download.audio_format`。
- 顶部显示追更项数量、已下、待下、失败、已消失统计和一行运行状态。
- 下方「已消失（本地留底）」列出被删收藏的条目标题、BV、UP 主和本地文件。
- 「打开下载目录」「打开 索引.md」直接打开归档产物；登录用 GUI 的扫码登录，Cookie 会同步到追更数据目录供命令行使用。

### 设置

分外观、下载、文件与媒体、行为与账号四组。外观包含主题（深色 / 浅色 / 跟随系统）和字号；下载包含下载路径、线程数、同时任务数、限速、默认画质、编码、音质、封装格式、同名文件处理。保存后主题和字号即时生效。

### 关于

版本号、作者主页等。

## 数据目录

| 用途 | 位置 | 内容 |
| --- | --- | --- |
| 桌面端自身数据 | `%LOCALAPPDATA%\bingpopo-gui\` | `settings.json`、`cookies.json`、`history.json`、`tasks.json`、`cover_cache/`、`qr_tmp.png`；可用环境变量 `BINGPOPO_GUI_DATA_DIR` 覆盖 |
| 追更数据 | `%LOCALAPPDATA%\bingpopo\` | `state.db`、`config.json`、`downloads/`、`logs/`；与命令行完全相同 |

旧版「冰魄的B站视频下载助手」的 `settings.json` / `cookies.json` / `history.json` / `tasks.json` 会在首次启动时复制到 `%LOCALAPPDATA%\bingpopo-gui\`，只补缺失文件，不动旧目录。

## 打包 Windows 桌面版

仓库自带 PyInstaller onedir 打包脚本，需要系统 Python 3.11，并已装 PySide6、PySide6-Fluent-Widgets、PyInstaller：

```bash
I:\python311\python.exe packaging\build_gui.py
I:\python311\python.exe packaging\smoke_gui.py "I:\冰魄的软件\冰魄魄方舟\冰魄魄方舟.exe"
```

- `packaging/build_gui.py`：以 `packaging/entry_gui.py` 为入口打 `--onedir --windowed` 包，带 `app.ico`，收集 `bingpopo`、`bingpopo_gui` 与 qfluentwidgets 资源，排除 QtWebEngine、numpy、scipy 等大件；输出到 `dist\冰魄魄方舟\`，部署到 `I:\冰魄的软件\冰魄魄方舟\`，创建快捷方式，并打 `dist\bingpopo-ark-v<版本>-win64.zip`（含 ffmpeg，作为 Release 附件）。
- `packaging/entry_gui.py`：双击入口，支持 `--version`（窗口模式下可用 `BINGPOPO_VERSION_OUT` 指定输出文件），并把同目录 `ffmpeg\ffmpeg.exe` 设为 `BINGPOPO_FFMPEG`。
- `packaging/smoke_gui.py <exe>`：在隔离的 `%LOCALAPPDATA%` 和 `%TEMP%` 下验证 `--version`、启动 GUI 核对标题 `冰魄魄方舟 v<版本>`、观察数秒后发送 `WM_CLOSE` 正常退出。
