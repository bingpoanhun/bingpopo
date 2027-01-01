# 配置、数据目录与通知

## 数据目录

默认位置：

- Windows：`%LOCALAPPDATA%\bingpopo\`
- macOS：`~/Library/Application Support/bingpopo/`
- 其它：`$XDG_DATA_HOME/bingpopo` 或 `~/.local/share/bingpopo/`

用 `--data-dir DIR` 或环境变量 `BINGPOPO_DATA_DIR` 覆盖。桌面端另用自己的 `%LOCALAPPDATA%\bingpopo-gui\`，详见 [GUI.md](GUI.md)。

```
<数据目录>/
├── config.json     配置，首次运行生成默认值
├── cookies.json    登录 Cookie，由 login 写入，不要提交或外泄
├── state.db        SQLite 数据库（watches / items 两张表）
├── downloads/      下载根目录，布局见 ARCHIVE.md
└── logs/
    └── bingpopo.log   滚动日志（2MB × 3）
```

## config.json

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
| --- | --- | --- |
| `download.dir` | `""` | 下载根目录；留空为 `<数据目录>/downloads`，也可以写绝对路径 |
| `download.concurrency` | `2` | 同时下载的条目数，单个条目内部按分P串行 |
| `download.threads` | `8` | 单个文件的分块下载线程数 |
| `download.quality` | `0` | 画质 qn：`0` 取最高可用；`80`=1080P、`64`=720P、`32`=480P、`16`=360P |
| `download.codec` | `auto` | `auto`、`avc`、`hevc`、`av1` |
| `download.audio_quality` | `0` | 音质 id：`0` 取码率最高（30280=192K、30232=132K、30216=64K；账号有权限时还有 30250=杜比全景声、30251=Hi-Res 无损、30380=杜比 ec-3） |
| `download.container` | `mp4` | `mp4` 或 `mkv`；音频模式以音轨 codecs 和 `audio_format` 决定扩展名 |
| `download.audio_only` | `false` | 音频模式的默认值：`true` 时 `add` 不带 `--audio-only` 也按音频模式新建 |
| `download.audio_format` | `m4a` | 音频模式输出格式：`m4a` 原流直存不重编码；`mp3` 用 libmp3lame 320k；`flac` 用 ffmpeg flac 无损编码；源是 Hi-Res FLAC 时 `m4a` 和 `flac` 两档都直接落 `.flac` |
| `download.template` | 见默认值 | 目录模板，相对于 `<下载根>/<追更名>/`，可以含 `/` 分多级；空串表示直接放追更根目录 |
| `download.filename` | `""` | 文件名模板；留空自动命名，单P `{title}`，多P `P{p:02d} {part}` |
| `download.danmaku` / `subtitle` / `cover` | `true` | 是否保存弹幕 XML、字幕 SRT、封面原图 |
| `download.max_retries` | `3` | 下载失败（含需要登录、触发风控）的最大尝试次数 |
| `poll.interval` | `1200` | `run` 的默认轮询间隔（秒），`--interval` 可覆盖 |
| `poll.space_page_size` | `30` | UP 主投稿列表每页条数 |
| `poll.max_space_pages` | `3` | UP 主单轮最多翻几页，遇到库里已有的 bvid 就停 |
| `poll.fav_page_size` | `20` | 收藏夹每页条数 |
| `poll.max_fav_pages` | `100` | 收藏夹单轮最多翻几页；没拉全时不做已消失判断，也不建立基线 |
| `poll.page_delay_s` | `0.2` | 展开分P和翻页之间的延时（秒） |
| `notify.webhook_url` | `""` | webhook 地址，留空不发送 |

改配置可以用 `bingpopo config <节.键> <值>`（非法值会被拒绝，不写入），也可以直接编辑 `config.json` 或桌面端设置页。旧版 `config.json` 缺的新键会在读取时补默认值。

## 命名模板

模板分两级：

1. `download.template`（目录）：相对 `<下载根>/<追更名>/`。默认 `{year}-{month}/{year}-{month}-{day} {title} [{bvid}]`，即 `<YYYY-MM>/<YYYY-MM-DD> <标题> [<bvid>]/`。
2. `download.filename`（文件名）：留空自动命名——单P 用 `{title}`；多P 分P名正常时用 `P{p:02d} {part}`，乱名只用 `P{p:02d}`（乱名规则见 [ARCHIVE.md](ARCHIVE.md)）。显式填写后所有条目共用，不再套用自动规则。

两级模板都可以用这些变量：

| 变量 | 含义 |
| --- | --- |
| `{title}` | 视频标题 |
| `{part}` | 分P标题 |
| `{p}` | 分P序号（从 1 开始），支持格式规范，如 `{p:02d}` → `01` |
| `{bvid}` | BV 号 |
| `{up}` | UP 名 |
| `{watch}` | 追更名 |
| `{date}` | 投稿日期 `YYYY-MM-DD` |
| `{year}` / `{month}` / `{day}` | 投稿年、月、日（月、日补零） |
| `{cid}` | 分P cid（下载前可能为空） |

变量值在代入前会清洗 Windows 非法字符（`\ / : * ? " < > |` → `_`），模板字面里的非法字符和 `..` 也会被清洗，不会写到追更目录之外。

例子：

- 默认：`2026-07/2026-07-12 帮不帮？ [BV1ujNV6qEXg]/帮不帮？.mp4`
- `template="{up}/{year}"`、`filename="{date} - {title}"`：`某UP/2026/2026-07-12 - 标题.mp4`
- 扁平布局：`template=""`、`filename="{title}"`：`<追更名>/<标题>.mp4`

## state.db 结构

`watches` 表：`id / kind(up|fav) / target_id / name / added_at / enabled / audio_only / baseline / last_poll_at / last_error`。

- `audio_only` 为 1 表示该追更项处于音频模式，格式看 `download.audio_format`。
- `baseline` 是 JSON：UP 主为 `{"pubdate": N}`，收藏夹为 `{"bvids": [...]}`，`{"pending": true}` 表示基线待建立。

`items` 表：`watch_id / bvid / cid / page / parts / title / part / up_name / up_mid / cover / pubdate / duration / status / file_path / error / attempts / first_seen / last_seen / downloaded_at`，唯一约束 `(watch_id, bvid, cid, page)`。

状态流转：

```
pending ──> downloading ──> done
                │
                └──> failed ──(下一轮重试，最多 max_retries 次)──> failed（不再重试）
收藏夹条目在完整拉取成功但本轮列表里不可见：任意非 deleted 状态 ──> deleted（保留 file_path）
```

- 启动或每轮开始时，上次进程中断留下的 `downloading` 转为 `failed`（`attempts` 不增加），本轮重试。
- 收藏夹里 `deleted` 的条目之后又出现，仍然保持 `deleted`，不会重新下载（文件还在）。
- 旧版 `state.db` 打开时自动补 `items.up_mid`、`watches.audio_only` 列，已有追更项默认视频模式。

## Webhook

配置 `notify.webhook_url` 后，每轮有新完成或新标记已消失的条目时 POST 一次汇总 JSON；没有事件不发送，未配置也不发。POST 失败只记日志，不影响本轮结果。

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

`count` 是本轮 `items` 的条数，每条 `event` 为 `completed` 或 `deleted`。
