# 归档布局与元数据

## 默认目录结构

```
downloads/
└── 碧诗/                                      # <追更名>/
    ├── 索引.md                                # 追更项索引，自动维护
    ├── 2026-07/                               # <YYYY-MM>/，按投稿发布月份
    │   └── 2026-07-12 帮不帮？ [BV1ujNV6qEXg]/  # <YYYY-MM-DD> <标题> [<bvid>]/
    │       ├── P01.mp4                        # 多P：分P名是乱名时 → P{NN}.mp4
    │       ├── P02 幕后花絮.mp4               # 正常分P名 → P{NN} {part}.mp4
    │       ├── info.json                      # 这一期的元数据快照
    │       ├── P01.danmaku.xml                # 弹幕（可选）
    │       ├── P01.srt                        # 字幕（可选）
    │       └── P01.cover.jpg                  # 封面（可选）
    └── 2026-06/
        └── 2026-06-01 某个单P视频 [BV1xxxxxxxxx]/
            ├── 某个单P视频.mp4                # 单P：{title}.mp4
            ├── info.json
            └── 某个单P视频.cover.jpg
```

- 日期来自投稿发布时间 `pubdate`（本地时区），`pubdate` 缺失时用当前日期。
- 目录模板和文件名模板可以在 `config.json` 里改，变量和例子见 [CONFIG.md](CONFIG.md)。
- 旧版本或旧模板下载的文件不会被移动、改名或删除，新模板只影响之后的下载。

## 音频模式的落盘差异

音频模式（`add --audio-only` 或 `mode <id> audio`）的目录结构和上面一样，区别在这几点：

```
downloads/碧诗/2026-07/2026-07-12 帮不帮？ [BV1ujNV6qEXg]/
├── P01.m4a                    # 多P：每P一个音频文件（默认 m4a，mp3 / flac 档为 .mp3 / .flac）
├── P02 幕后花絮.m4a
├── info.json                  # 带 "mode": "audio_only"，stream 里只有 audio
└── P01.cover.jpg              # 封面照下，与对应音频同目录同名
```

- 格式看 `download.audio_format`：`m4a` 是 DASH 音频原流直存，不重编码、不需要 ffmpeg；`mp3` 用 `libmp3lame -b:a 320k`；`flac` 用 ffmpeg 无损编码。`download.container` 对音频模式无效，文件名模板里的 `.mp4` / `.mkv` / `.m4a` / `.mp3` / `.flac` 都会被换成目标扩展名。
- 扩展名按音轨 `codecs` 判定：AAC（`mp4a.*`）→ `.m4a`；FLAC（B 站 Hi-Res 无损音轨）→ 在 `m4a` 和 `flac` 两档都直接落 `.flac`，不重编码；杜比（`ec-3`）→ `.m4a`。`pick_audio` 默认取码率最高的音轨，有 Hi-Res 或杜比音轨时会自动选到。
- 不生成 `.danmaku.xml` 和 `.srt`，封面 `.cover.jpg` 照常保存（`download.cover=false` 时仍按配置不抓）。
- 需要转码时（`mp3` 档，或 `flac` 档遇到 AAC 源）：原流先下到 `<成品名>.src.m4s`，ffmpeg 转完写 `<成品名>.converting`，再原子改名为成品；转换失败该条目记失败，下一轮重试，不留半截成品。
- 老视频没有 DASH 音频流（只有 `durl` 合成流）时：整段下到 `<成品名>.durl.mp4`；`m4a` 档用 `ffmpeg -map 0:a:0 -c copy` 只抽音轨，`mp3` / `flac` 档按所选格式转码，之后删除临时文件。
- 多P视频每个分P一个音频文件，命名规则和普通追更项一样。

## 多P 文件名规则

`download.filename` 留空时，多P 文件名为 `P{NN} {part}`；如果分P名被判为乱名，只用 `P{NN}`。判为乱名的情况（`archive.is_meaningful_part_name`）：

1. 空或全空白；
2. 与视频标题相同（上传者没单独给分P起名）；
3. 纯数字，如 `1`、`002`、`20240101`；
4. `video_xxx` / `video-xxx` 形式（B 站自动生成，如 `video_9d999842-78bb-...`）；
5. UUID（带不带连字符、大小写、花括号）或 32 位十六进制串；
6. 长随机串：长度不少于 16、只含 `[0-9A-Za-z_+/=-]`（没有空格、中文、标点）且至少含一个数字。

其余情况（中文名、`Part 2 幕后花絮`、`OP`、`P2`、带空格的长英文名）视为正常分P名，保留在文件名里。`索引.md` 的标题列也按同样规则隐藏乱名分P名。

## 索引.md

每个追更项根目录一份，固定列为 `日期 | 标题 | BV | 状态`：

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

- 状态：`已下`（done）、`待下`（pending / downloading）、`失败`（failed）、`已消失`（deleted，单独一块）。
- 音频模式的追更项在头部多一行 `- 模式：仅音频（只下音频 + 封面，不下视频）`，放在 `- 启用` 之后。
- 正常条目按日期倒序；多P 每个分P一行，标题后附 `· P{NN}`，分P名正常时再附 ` {part}`，乱名不显示。
- `once` / `run` 里只要数据库有变化（新入队、完成、失败、已消失、中断恢复）就重写对应追更项的索引；`bingpopo index` 可以手动重建：默认只重建启用项，跳过停用项；`--all` 包含停用项；`--watch N` 只重建指定 ID。
- `add` 时先生成一份空索引，归档目录立刻可见。

## info.json

写到成品所在目录的 `info.json`。单P时该页字段也平铺到顶层；多P时每页信息在 `pages` 数组里。拿不到的字段不写。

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

单P时顶层还会平铺 `page / parts / cid / part / duration / url / file / stream / extras / mode / downloaded_at / fetched_at`。成品已存在、再次触发下载时会补齐或刷新 `info.json`，已有的 `stream` 信息会保留，不会被空值覆盖。

音频模式条目在顶层和每个 `pages` 元素里都带 `"mode": "audio_only"`，`file` 是实际落盘文件，`stream` 里只有 `audio`，额外包含 `codec`（`aac` / `flac` / `ec-3`）和 `format`（`m4a` / `flac` / `mp3`），`extras` 只有 `cover`：

```json
{
  "mode": "audio_only",
  "file": "标题.flac",
  "stream": {"audio": {"id": 30251, "bandwidth": 1500000, "codecs": "flac",
                       "codec": "flac", "format": "flac"}},
  "extras": {"cover": "标题.cover.jpg"}
}
```
