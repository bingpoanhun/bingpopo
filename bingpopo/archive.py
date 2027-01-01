"""归档布局：每期文件夹的 ``info.json`` 元数据快照与每个 watch 根目录的 ``索引.md``。

目录约定（默认模板）::

    <下载根>/<watch 名>/
    ├── 索引.md                                  # 每次有变化后自动重写；`bingpopo index [--all]` 可重建（默认跳过停用 watch）
    └── <YYYY-MM>/
        └── <YYYY-MM-DD> <标题> [<bvid>]/        # 一期视频一个文件夹
            ├── <标题>.mp4                       # 单P
            ├── P01 <分P名>.mp4                  # 多P（每P一个文件，同处一期文件夹）
            ├── info.json                        # 该期元数据快照（多P时每页信息在 pages 数组）
            └── ....danmaku.xml / .srt / .cover.jpg

音频模式（watch 的 ``audio_only=1``）目录结构相同，成品为音频文件（默认 ``.m4a``；按
``download.audio_format`` 可输出 mp3 / flac，按音轨 codecs 定扩展名：AAC→``.m4a``、
FLAC→``.flac``、杜比 ec-3→``.m4a``），弹幕/字幕不抓，封面照下，``info.json`` 里带
``"mode": "audio_only"`` 与 ``stream.audio.codec/format``。
"""
from __future__ import annotations

import datetime
import json
import os
import re
from pathlib import Path

from .core import sanitize_filename
from .store import now_iso

INDEX_NAME = "索引.md"
INFO_NAME = "info.json"

# 分P名“乱名”判定（用于多P文件名与索引显示）
_UUID_RE = re.compile(
    r"^\{?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}?$", re.I)
_HEX32_RE = re.compile(r"^[0-9a-f]{32}$", re.I)
_VIDEO_ID_RE = re.compile(r"^video[_-][0-9a-z_-]+$", re.I)
# 长随机串：>=16 位，只含字母/数字/下划线/连字符/加号/斜杠/等号，且至少含一个数字
_RANDOM_TOKEN_RE = re.compile(r"^(?=[0-9A-Za-z_+/=-]{16,}$)(?=.*\d)[0-9A-Za-z_+/=-]+$")


def is_meaningful_part_name(part, title="") -> bool:
    """判断分P名是否有意义（False = B 站自动生成的乱名 / 无效名，应省略）。

    判为 False 的规则（满足任一条）：
      1. 空或全空白；
      2. 与视频标题相同（上传者没单独给分P起名）；
      3. 纯数字（``1``、``002``、``20240101``）；
      4. ``video_xxx`` / ``video-xxx`` 形式（B 站自动生成，
         如 ``video_9d999842-78bb-4f2d-b7aa-b68276372a35_mu0-1hc-6tx4k-7sk``）；
      5. UUID（带不带连字符、大小写、花括号均可）或 32 位十六进制串；
      6. 长随机串：长度 >= 16、只含 ``[0-9A-Za-z_+/=-]``（无空格/中文/标点）且至少含一个数字。
    其余（中文名、带空格的英文名、OP/ED/P2 这类短名等）视为有意义。
    """
    s = str(part or "").strip()
    if not s:
        return False
    if title and s == str(title).strip():
        return False
    if s.isdigit():
        return False
    if _UUID_RE.match(s) or _HEX32_RE.match(s):
        return False
    if _VIDEO_ID_RE.match(s):
        return False
    if _RANDOM_TOKEN_RE.match(s):
        return False
    return True

STATUS_TEXT = {
    "done": "已下",
    "pending": "待下",
    "downloading": "待下",
    "failed": "失败",
    "deleted": "已消失",
}


def downloads_root(data_dir, cfg) -> Path:
    """下载根目录：config.download.dir 优先，否则 <data-dir>/downloads。"""
    d = str(((cfg or {}).get("download") or {}).get("dir") or "").strip()
    if d:
        return Path(os.path.expanduser(d))
    if data_dir is None:
        return Path.cwd() / "downloads"
    return Path(data_dir) / "downloads"


def watch_root(downloads, watch) -> Path:
    """某个 watch 的根目录：<下载根>/<watch 名（清洗后）>。"""
    return Path(downloads) / sanitize_filename(watch["name"], 80)


def pubdate_text(pubdate):
    """投稿时间戳 -> 本地时间字符串；无效时返回空串。"""
    try:
        ts = int(pubdate or 0)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------
# info.json
# --------------------------------------------------------------------------

def write_info(folder, video: dict, page: dict) -> Path:
    """把一页（分P）的元数据合并进 ``<folder>/info.json``。

    * ``video`` 是视频级字段（bvid / aid / title / up / watch / pubdate / pages …）
    * ``page`` 是分P级字段（page / cid / part / duration / file / stream / extras …）
    * 单P视频（``parts <= 1`` 且只有一页）会把分P字段同时平铺到顶层，方便直接读取。
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / INFO_NAME

    existing = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = {}

    pages = {}
    for p in existing.get("pages") or []:
        if isinstance(p, dict) and p.get("page") is not None:
            try:
                pages[int(p["page"])] = p
            except (TypeError, ValueError):
                pass
    page = dict(page)
    page["page"] = int(page.get("page") or 1)
    old_page = pages.get(page["page"]) or {}
    if "stream" not in page and isinstance(old_page.get("stream"), dict):
        # 已有成品再次触发（不重新取流/下载）时别把上次记下的选流信息抹掉
        page["stream"] = old_page["stream"]
    pages[page["page"]] = page

    doc = dict(video)
    doc["pages"] = [pages[k] for k in sorted(pages)]
    doc["updated_at"] = now_iso()

    if len(doc["pages"]) == 1 and int(video.get("parts") or 1) <= 1:
        flat = doc["pages"][0]
        for k in ("page", "parts", "cid", "part", "duration", "url", "file",
                  "stream", "extras", "mode", "downloaded_at", "fetched_at"):
            if k in flat:
                doc[k] = flat[k]

    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


# --------------------------------------------------------------------------
# 索引.md
# --------------------------------------------------------------------------

def _date_of(row) -> str:
    try:
        pub = int(row.get("pubdate") or 0)
    except (TypeError, ValueError):
        pub = 0
    if pub > 0:
        return datetime.datetime.fromtimestamp(pub).strftime("%Y-%m-%d")
    seen = str(row.get("first_seen") or "")
    if len(seen) >= 10:
        return seen[:10]
    return "—"


def _title_of(row) -> str:
    raw_title = str(row.get("title") or row.get("bvid") or "")
    title = raw_title.replace("\r", " ").replace("\n", " ").strip()
    try:
        parts = int(row.get("parts") or 1)
    except (TypeError, ValueError):
        parts = 1
    if parts > 1:
        title += " · P%02d" % int(row.get("page") or 1)
        part = str(row.get("part") or "").replace("\r", " ").replace("\n", " ").strip()
        # 乱名（UUID / video_xxx / 与标题相同等）不显示在索引标题里
        if part and part != raw_title and is_meaningful_part_name(part, raw_title):
            title += " " + part
    title = title.replace("|", "\\|") or "（无标题）"
    return title


def _table(rows):
    lines = ["| 日期 | 标题 | BV | 状态 |", "| --- | --- | --- | --- |"]
    for r in rows:
        status = STATUS_TEXT.get(r.get("status") or "", r.get("status") or "")
        lines.append("| %s | %s | %s | %s |" % (
            _date_of(r), _title_of(r), r.get("bvid") or "", status))
    return lines


def build_index_markdown(watch, items, now=None) -> str:
    """生成某个 watch 的 索引.md 文本。

    正常条目按日期倒序；``deleted`` 条目单独放进「已消失（本地留底）」区块。
    列固定为：日期 | 标题 | BV | 状态。
    """
    items = list(items or [])
    active = [r for r in items if (r.get("status") or "") != "deleted"]
    gone = [r for r in items if (r.get("status") or "") == "deleted"]
    sort_key = lambda r: (_date_of(r), int(r.get("id") or 0))  # noqa: E731
    active.sort(key=sort_key, reverse=True)
    gone.sort(key=sort_key, reverse=True)

    counts = {"done": 0, "todo": 0, "failed": 0, "deleted": len(gone)}
    for r in active:
        st = r.get("status") or ""
        if st == "done":
            counts["done"] += 1
        elif st == "failed":
            counts["failed"] += 1
        else:
            counts["todo"] += 1

    kind = "UP主空间" if watch.get("kind") == "up" else "收藏夹"
    target = "%s %s" % ("space" if watch.get("kind") == "up" else "fav",
                        watch.get("target_id") or "")
    lines = [
        "# %s · 追更索引" % (watch.get("name") or ""),
        "",
        "- 类型：%s（%s）" % (kind, target),
        "- 追更 ID：%d" % int(watch.get("id") or 0),
        "- 启用：%s" % ("是" if watch.get("enabled", 1) else "否"),
    ]
    if watch.get("audio_only"):
        lines.append("- 模式：仅音频（只下音频 + 封面，不下视频）")
    lines += [
        "- 更新时间：%s" % (now or now_iso()),
        "- 条目：%d（已下 %d / 待下 %d / 失败 %d / 已消失 %d）" % (
            len(items), counts["done"], counts["todo"], counts["failed"], counts["deleted"]),
        "",
        "## 条目",
        "",
    ]
    if active:
        lines.extend(_table(active))
    else:
        lines.append("（暂无条目）")

    lines += ["", "## 已消失（本地留底）", ""]
    if gone:
        lines.extend(_table(gone))
    else:
        lines.append("（暂无）")
    lines.append("")
    return "\n".join(lines)


def write_index(watch, items, root, now=None) -> Path:
    """把索引写到 ``<root>/索引.md``（原子替换）。"""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / INDEX_NAME
    text = build_index_markdown(watch, items, now=now)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path
