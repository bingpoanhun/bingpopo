"""追更目标：链接识别、命名、初始基线、收藏夹全量拉取。"""
from __future__ import annotations

import re
import time

KIND_TEXT = {"up": "UP主", "fav": "收藏夹"}

_RE_SPACE = re.compile(r"(?:https?://)?space\.bilibili\.com/(\d+)", re.I)
_RE_FAV_FID = re.compile(r"[?&]fid=(\d+)")
_RE_MEDIALIST = re.compile(r"(?:https?://)?(?:www\.)?bilibili\.com/medialist/detail/ml(\d+)", re.I)


class WatchError(Exception):
    """链接类型不支持或无法识别。"""


def classify_url(text) -> dict:
    """把用户输入的链接归为两类追更目标之一。

    支持：
      * UP 主空间：``space.bilibili.com/<mid>``、``space.bilibili.com/<mid>/video``、
        ``space.bilibili.com/<mid>/upload/video`` 等
      * 收藏夹：``.../favlist?fid=<media_id>``、``.../medialist/detail/ml<media_id>``

    其它（视频、番剧、短链、合集列表等）一律抛 WatchError 并说明原因。
    返回 ``{'kind': 'up'|'fav', 'target_id': '<数字串>', 'url': 原文}``。
    """
    raw = (text or "").strip()
    if not raw:
        raise WatchError("请输入链接")
    if "\n" in raw:
        raw = raw.splitlines()[0].strip()

    # 收藏夹必须在空间之前判断：favlist 链接本身也在 space.bilibili.com 下
    if "favlist" in raw.lower():
        m = _RE_FAV_FID.search(raw)
        if m:
            return {"kind": "fav", "target_id": m.group(1), "url": raw}
        raise WatchError("收藏夹链接缺少 fid 参数（应形如 https://space.bilibili.com/<mid>/favlist?fid=<id>）")

    m = _RE_MEDIALIST.search(raw)
    if m:
        return {"kind": "fav", "target_id": m.group(1), "url": raw}

    # 合集/列表页（space.bilibili.com/<mid>/lists/...）不是 UP 主投稿流，明确拒绝
    if "/lists/" in raw.lower():
        raise WatchError(
            "暂不支持合集/列表链接：v1 仅支持 UP 主空间链接（space.bilibili.com/<mid>）"
            "和收藏夹链接（.../favlist?fid=<id> 或 .../medialist/detail/ml<id>）"
        )

    m = _RE_SPACE.search(raw)
    if m:
        return {"kind": "up", "target_id": m.group(1), "url": raw}

    # 给出具体一点的拒绝原因
    if re.search(r"(BV[0-9A-Za-z]{10})", raw) or re.search(r"/video/av\d+", raw, re.I):
        what = "单个视频链接"
    elif "bangumi" in raw.lower():
        what = "番剧/影视链接"
    elif "b23.tv" in raw.lower():
        what = "b23.tv 短链"
    elif "medialist" in raw.lower() or "/lists/" in raw.lower():
        what = "合集/列表链接"
    else:
        what = "该链接"
    raise WatchError(
        "暂不支持%s：v1 仅支持 UP 主空间链接（space.bilibili.com/<mid>）"
        "和收藏夹链接（.../favlist?fid=<id> 或 .../medialist/detail/ml<id>）" % what
    )


def default_watch_name(kind, target_id) -> str:
    return ("UP_%s" if kind == "up" else "收藏夹_%s") % target_id


def resolve_watch_name(client, kind, target_id):
    """尝试从接口获取 UP 名 / 收藏夹名；失败返回 None（调用方回退默认名）。"""
    try:
        if kind == "up":
            data = client.get_space_videos(int(target_id), pn=1, ps=1, order="pubdate")
            for it in data.get("items") or []:
                name = (it.get("up") or "").strip()
                if name:
                    return name
        elif kind == "fav":
            data = client.get_fav_items(int(target_id), pn=1, ps=1)
            name = (data.get("title") or "").strip()
            if name:
                return name
    except Exception:
        return None
    return None


def fetch_all_fav_items(client, media_id, page_size=20, max_pages=100, delay=0.0):
    """翻页拉取收藏夹全部条目，返回 ``(items, complete)``。

    ``complete`` 只有在确认没有下一页（``has_more`` 为假）时才为 True；
    达到 ``max_pages`` 仍未拉完时返回 False —— 调用方据此决定是否可以做
    “账本里有、本轮没看到 → deleted” 的判定，避免误标。
    """
    items = []
    complete = False
    for pn in range(1, int(max_pages) + 1):
        if pn > 1 and delay:
            time.sleep(delay)
        data = client.get_fav_items(int(media_id), pn=pn, ps=int(page_size))
        batch = data.get("items") or []
        items.extend(batch)
        if not data.get("has_more"):
            complete = True
            break
        if not batch:
            break
    return items, complete


def capture_baseline(client, kind, target_id, poll_cfg=None) -> dict:
    """记录“添加时已存在的内容”，使 `add --baseline` 之后只追更真正的新内容。

    * UP 主：记录当前最新投稿的 ``pubdate``；轮询遇到 ``created <= pubdate`` 即停。
    * 收藏夹：记录当前全部 bvid；这些 bvid 不算新条目（也不做删除留底）。
    """
    poll_cfg = poll_cfg or {}
    if kind == "up":
        data = client.get_space_videos(int(target_id), pn=1, ps=1, order="pubdate")
        items = data.get("items") or []
        if not items:
            return {"pubdate": 0, "bvid": ""}
        return {"pubdate": int(items[0].get("created") or 0), "bvid": items[0].get("bvid") or ""}
    if kind == "fav":
        items, _complete = fetch_all_fav_items(
            client,
            int(target_id),
            page_size=int(poll_cfg.get("fav_page_size", 20)),
            max_pages=int(poll_cfg.get("max_fav_pages", 100)),
            delay=float(poll_cfg.get("page_delay_s", 0.2)),
        )
        return {"bvids": [it["bvid"] for it in items if it.get("bvid")]}
    raise ValueError("unknown kind: %r" % (kind,))
