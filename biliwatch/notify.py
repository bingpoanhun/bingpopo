"""通用 webhook 通知：把一轮里新完成 / 新 deleted 的条目汇总 POST 成 JSON。"""
from __future__ import annotations

import datetime
import json
import urllib.error
import urllib.request

from . import __version__

USER_AGENT = "bili-watch/%s" % __version__


def _entry(row: dict, event: str) -> dict:
    return {
        "event": event,
        "watch": row.get("watch_name") or "",
        "watch_id": row.get("watch_id"),
        "bvid": row.get("bvid") or "",
        "cid": int(row.get("cid") or 0),
        "page": int(row.get("page") or 1),
        "title": row.get("title") or "",
        "up": row.get("up_name") or "",
        "status": row.get("status") or "",
        "file_path": row.get("file_path") or "",
        "time": row.get("downloaded_at") or row.get("last_seen") or "",
    }


def build_payload(completed, deleted, now=None) -> dict:
    """组装 webhook 正文：``event=round``，``count`` 为本轮条目总数，``items`` 逐条带 event。"""
    items = [_entry(r, "completed") for r in (completed or [])]
    items += [_entry(r, "deleted") for r in (deleted or [])]
    return {
        "event": "round",
        "count": len(items),
        "completed": len(completed or []),
        "deleted": len(deleted or []),
        "items": items,
        "timestamp": now or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "bili-watch",
    }


def send(url, payload, timeout=10):
    """POST JSON 到 webhook。返回 ``(ok, detail)``，任何异常都转成失败而不是抛出。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": USER_AGENT,
            "Accept": "application/json, */*",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = resp.getcode() or 0
            resp.read(256)
            return (200 <= code < 300), "HTTP %s" % code
    except urllib.error.HTTPError as e:
        return False, "HTTP %s" % e.code
    except Exception as e:  # URLError / 超时 / 无效 URL 等
        return False, "%s: %s" % (type(e).__name__, e)
