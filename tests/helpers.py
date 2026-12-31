"""测试替身：不联网的 FakeClient 与 FakeDownloader。"""
from __future__ import annotations

from pathlib import Path

from biliwatch.core import BiliError
from biliwatch.scheduler import Scheduler


def _cid(bvid, page):
    return 1000 + sum(ord(c) for c in bvid) * 10 + int(page)


class FakeClient:
    """模拟 BiliClient 的接口层，数据存在内存 dict 里。"""

    def __init__(self):
        self.space = {}          # mid -> [video, ...] 新到旧
        self.favs = {}           # media_id -> [fav_item, ...]
        self.fav_titles = {}     # media_id -> 标题
        self.pagelists = {}      # bvid -> [page, ...]
        self.nav = None
        self.space_calls = []
        self.fav_calls = []
        self.pagelist_calls = []
        self.fail_pagelist = set()
        self.raise_space = None
        self.raise_fav = None
        self.raise_pagelist = None

    # --- 造数据 ---

    def add_space_video(self, mid, bvid, title="视频", created=None, pages=1,
                        up="测试UP", cover="", duration=60):
        if created is None:
            items = self.space.get(int(mid), [])
            created = (max([it["created"] for it in items]) if items else 1000) + 100
        if pages > 1 or bvid not in self.pagelists:
            self.pagelists[bvid] = [
                {"index": i, "cid": _cid(bvid, i), "title": "P%d" % i, "duration": 30}
                for i in range(1, pages + 1)
            ]
        video = {
            "bvid": bvid, "aid": sum(ord(c) for c in bvid), "title": title,
            "cover": cover, "duration": duration, "up": up, "up_id": int(mid),
            "play": 1, "created": created,
        }
        self.space.setdefault(int(mid), []).insert(0, video)
        return video

    def add_fav(self, media_id, bvid, title="收藏视频", up="测试UP", pubdate=100,
                cover="", insert_at=0):
        item = {
            "aid": sum(ord(c) for c in bvid), "bvid": bvid, "title": title,
            "cover": cover, "duration": 60, "pubdate": pubdate,
            "up": up, "up_mid": 1, "intro": "",
        }
        self.favs.setdefault(int(media_id), []).insert(insert_at, item)
        return item

    # --- BiliClient 接口 ---

    def get_space_videos(self, mid, pn=1, ps=30, order="pubdate", keyword=""):
        self.space_calls.append({"mid": int(mid), "pn": pn, "ps": ps, "order": order})
        if self.raise_space:
            raise self.raise_space
        items = list(self.space.get(int(mid), []))
        start = (pn - 1) * ps
        return {"items": items[start:start + ps], "count": len(items), "pn": pn, "ps": ps}

    def get_fav_items(self, media_id, pn=1, ps=20, keyword="", order="mtime"):
        self.fav_calls.append({"media_id": int(media_id), "pn": pn, "ps": ps})
        if self.raise_fav:
            raise self.raise_fav
        items = list(self.favs.get(int(media_id), []))
        start = (pn - 1) * ps
        chunk = items[start:start + ps]
        return {
            "items": chunk,
            "has_more": start + ps < len(items),
            "title": self.fav_titles.get(int(media_id), "收藏夹%d" % media_id),
            "total": len(items),
        }

    def get_pagelist(self, bvid=None, aid=None):
        self.pagelist_calls.append(bvid)
        if self.raise_pagelist:
            raise self.raise_pagelist
        if bvid in self.fail_pagelist:
            raise BiliError("模拟分P接口失败")
        pages = self.pagelists.get(bvid)
        if pages is not None:
            return [dict(p) for p in pages]
        return [{"index": 1, "cid": _cid(bvid, 1), "title": "P1", "duration": 10}]

    def get_nav(self):
        return self.nav


class FakeDownloader:
    """记录调度层传下来的 (watch, item)；可按 bvid 或前 N 次模拟失败。"""

    def __init__(self, out_dir=None, fail_bvids=None, fail_times=0):
        self.calls = []
        self.out_dir = Path(out_dir) if out_dir else None
        self.fail_bvids = set(fail_bvids or [])
        self.fail_times = fail_times
        self._fail_count = 0
        self.path_fn = None

    def __call__(self, watch, item):
        self.calls.append({
            "watch_id": watch["id"], "item_id": item["id"],
            "bvid": item["bvid"], "page": item["page"],
        })
        if item["bvid"] in self.fail_bvids:
            raise BiliError("模拟下载失败")
        if self._fail_count < self.fail_times:
            self._fail_count += 1
            raise BiliError("模拟临时失败")
        if self.path_fn is not None:
            return str(self.path_fn(watch, item))
        base = self.out_dir if self.out_dir else Path(".")
        return str(base / ("%s_p%s.mp4" % (item["bvid"], item["page"])))


def build_scheduler(store, cfg, client, data_dir, downloader=None, webhook_url=""):
    """构造 Scheduler，并把 webhook 换成记录器；返回 (scheduler, captured, downloader)。"""
    downloader = downloader or FakeDownloader()
    captured = []

    def fake_webhook(url, payload):
        captured.append((url, payload))
        return True, "HTTP 200"

    if webhook_url:
        cfg.setdefault("notify", {})["webhook_url"] = webhook_url
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir,
                      downloader=downloader, webhook=fake_webhook)
    if hasattr(downloader, "path_fn"):
        downloader.path_fn = sched.output_path
    return sched, captured, downloader


def items_by_bvid(store, watch_id, bvid):
    return [r for r in store.items_by_watch(watch_id) if r["bvid"] == bvid]
