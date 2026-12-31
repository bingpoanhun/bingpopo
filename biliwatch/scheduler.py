"""轮询调度与下载流水线。

一轮（``run_round``）分三步：

1. 扫描（每个启用的追更项）：
   * UP 主：``get_space_videos(order='pubdate')`` 从新到旧，遇到账本里已有的 bvid 即停；
     新投稿的每个分P（``get_pagelist``）都入账为 pending。
   * 收藏夹：翻页拉全量；新条目入账；**仅当确认拉全**时，账本里已有但本轮没看到的
     条目标 deleted（保留 file_path）。
2. 下载（非 scan_only 时）：pending 与 attempts 未达上限的 failed 条目，
   并发 ``download.concurrency`` 个；失败累加 attempts，达到 ``max_retries`` 后不再重试。
3. 通知：本轮有新完成 / 新 deleted 且配置了 webhook 时 POST 一次汇总 JSON。
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import queue
import threading
import time
from pathlib import Path

from . import notify
from .core import (
    BiliClient,
    BiliError,
    LoginRequired,
    RateLimited,
    fmt_template,
    pick_audio,
    pick_video,
    sanitize_filename,
)
from .watchlist import fetch_all_fav_items

log = logging.getLogger(__name__)


def _load_json(text):
    if not text:
        return {}
    try:
        d = json.loads(text)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


class RoundResult:
    """一轮扫描/下载的汇总，供 CLI 输出与测试断言。"""

    def __init__(self):
        self.watches = 0        # 启用的追更项数量
        self.scanned = 0        # 成功扫描的追更项数量
        self.new_items = []     # 本轮新入账的条目（dict 列表）
        self.completed = []     # 本轮新完成（dict 列表）
        self.failed = []        # 本轮下载失败（dict 列表）
        self.deleted = []       # 本轮新判定 deleted（dict 列表）
        self.errors = []        # 扫描追更项时的错误信息
        self.aborted = ""       # 触发本轮提前中止的原因（登录失效 / 风控）

    @property
    def ok(self):
        return not self.errors

    @property
    def enqueued(self):
        return len(self.new_items)


class Scheduler:
    def __init__(self, store, config, client=None, data_dir=None,
                 downloader=None, webhook=None):
        self.store = store
        self.cfg = config or {}
        self.client = client if client is not None else BiliClient()
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.downloader = downloader or self.download_item
        self.webhook = webhook or notify.send
        self._abort_round = False

    # ------------------------------------------------------------------ 配置

    def _dl_cfg(self):
        return self.cfg.get("download") or {}

    def _poll_cfg(self):
        return self.cfg.get("poll") or {}

    def download_root(self) -> Path:
        d = str(self._dl_cfg().get("dir") or "").strip()
        if d:
            return Path(os.path.expanduser(d))
        if self.data_dir is not None:
            return self.data_dir / "downloads"
        return Path.cwd() / "downloads"

    # ------------------------------------------------------------------ 一轮

    def run_round(self, scan_only=False) -> RoundResult:
        res = RoundResult()
        self._abort_round = False
        recovered = self.store.recover_interrupted()
        if recovered:
            log.info("上次中断遗留 %d 个 downloading 条目，已转为 failed 待重试", recovered)
        watches = self.store.list_watches(enabled_only=True)
        res.watches = len(watches)

        for w in watches:
            if self._abort_round:
                break
            try:
                if w["kind"] == "up":
                    new, deleted = self._poll_up(w)
                else:
                    new, deleted = self._poll_fav(w)
                res.new_items.extend(new)
                res.deleted.extend(deleted)
                res.scanned += 1
                self.store.mark_watch_polled(w["id"], error="")
            except Exception as e:
                msg = "[%s] %s" % (w["name"], e)
                log.warning("轮询失败 %s：%s", w["name"], e)
                res.errors.append(msg)
                self.store.mark_watch_polled(w["id"], error=str(e))
                if isinstance(e, (LoginRequired, RateLimited)):
                    self._abort_round = True
                    res.aborted = str(e)

        if not scan_only and not self._abort_round:
            self._download_phase(res)

        if res.completed or res.deleted:
            self._notify(res)
        return res

    # ------------------------------------------------------------------ 扫描

    def _expand_pages(self, bvid, title):
        """取分P列表；取不到时按单P入队（cid=0，下载时再解析）。"""
        try:
            pages = self.client.get_pagelist(bvid=bvid) or []
        except (LoginRequired, RateLimited):
            raise
        except Exception as e:
            log.warning("获取 %s 分P 失败：%s（按单P入队）", bvid, e)
            pages = []
        if not pages:
            return [{"index": 1, "cid": 0, "title": title, "duration": 0}]
        return pages

    def _enqueue_video(self, watch, it, pages, pubdate=None):
        rows = []
        total = max(1, len(pages))
        title = it.get("title") or ""
        up_name = it.get("up") or ""
        cover = it.get("cover") or ""
        aid = int(it.get("aid") or 0)
        pub = int(pubdate if pubdate is not None else (it.get("pubdate") or 0))
        for pg in pages:
            idx = int(pg.get("index") or 1)
            rid = self.store.add_item(
                watch_id=watch["id"],
                bvid=it["bvid"],
                aid=aid,
                cid=int(pg.get("cid") or 0),
                page=idx,
                parts=total,
                title=title,
                part=pg.get("title") or "",
                up_name=up_name or watch["name"],
                cover=cover,
                pubdate=pub,
                duration=int(pg.get("duration") or it.get("duration") or 0),
            )
            if rid:
                row = self.store.get_item(rid)
                rows.append(row)
                log.info("新条目 [%s] %s P%d %s", watch["name"], it["bvid"], idx, title or pg.get("title") or "")
        return rows

    def _poll_up(self, watch):
        mid = int(watch["target_id"])
        pc = self._poll_cfg()
        ps = max(1, int(pc.get("space_page_size", 30)))
        max_pages = max(1, int(pc.get("max_space_pages", 3)))
        delay = float(pc.get("page_delay_s", 0.2))
        baseline = _load_json(watch.get("baseline"))
        base_pub = int(baseline.get("pubdate") or 0)

        new_rows = []
        pagelist_calls = 0
        for pn in range(1, max_pages + 1):
            data = self.client.get_space_videos(mid, pn=pn, ps=ps, order="pubdate")
            items = data.get("items") or []
            if not items:
                break
            stopped = False
            for it in items:
                bvid = it.get("bvid") or ""
                if not bvid:
                    continue
                created = int(it.get("created") or 0)
                if base_pub and created <= base_pub:
                    stopped = True
                    break
                if self.store.bvid_known(watch["id"], bvid):
                    stopped = True
                    break
                if pagelist_calls and delay > 0:
                    time.sleep(delay)
                pages = self._expand_pages(bvid, it.get("title") or "")
                pagelist_calls += 1
                new_rows.extend(self._enqueue_video(watch, it, pages, pubdate=created))
            if stopped:
                break
            total = int(data.get("count") or 0)
            if total and pn * ps >= total:
                break
        return new_rows, []

    def _poll_fav(self, watch):
        media_id = int(watch["target_id"])
        pc = self._poll_cfg()
        ps = max(1, int(pc.get("fav_page_size", 20)))
        max_pages = max(1, int(pc.get("max_fav_pages", 100)))
        delay = float(pc.get("page_delay_s", 0.2))

        items, complete = fetch_all_fav_items(
            self.client, media_id, page_size=ps, max_pages=max_pages, delay=delay)

        baseline = _load_json(watch.get("baseline"))
        base_bvids = set(baseline.get("bvids") or [])
        ledger = self.store.items_by_watch(watch["id"])
        known_bvids = {r["bvid"] for r in ledger}
        seen = set()
        new_rows = []
        pagelist_calls = 0
        for it in items:
            bvid = it.get("bvid") or ""
            if not bvid:
                continue
            seen.add(bvid)
            if bvid in known_bvids or bvid in base_bvids:
                continue
            if pagelist_calls and delay > 0:
                time.sleep(delay)
            pages = self._expand_pages(bvid, it.get("title") or "")
            pagelist_calls += 1
            new_rows.extend(self._enqueue_video(watch, it, pages))
            known_bvids.add(bvid)

        deleted_rows = []
        if complete:
            for row in ledger:
                if row["bvid"] not in seen:
                    if row["status"] != "deleted" and self.store.mark_deleted(row["id"]):
                        deleted_rows.append(self.store.get_item(row["id"]))
                        log.info("收藏夹条目已消失（本地文件保留）[%s] %s %s",
                                 watch["name"], row["bvid"], row["title"])
                elif row["status"] != "deleted":
                    self.store.touch_last_seen(row["id"])
        else:
            log.warning("收藏夹 [%s] 未完整拉取（超过 max_fav_pages=%d），本轮不做 deleted 判定",
                        watch["name"], max_pages)
        return new_rows, deleted_rows

    # ------------------------------------------------------------------ 下载

    def _download_phase(self, res: RoundResult):
        cfg = self._dl_cfg()
        max_retries = max(1, int(cfg.get("max_retries", 3)))
        items = self.store.items_to_download(max_retries)
        if not items:
            return
        concurrency = max(1, int(cfg.get("concurrency", 2)))
        concurrency = min(concurrency, len(items))
        log.info("本轮待下载 %d 个条目，并发 %d", len(items), concurrency)

        q = queue.Queue()
        for it in items:
            q.put(it)
        lock = threading.Lock()
        abort = threading.Event()

        def worker():
            while not abort.is_set():
                try:
                    item = q.get_nowait()
                except queue.Empty:
                    return
                self._process_item(item, res, lock, abort)

        threads = [threading.Thread(target=worker, name="bili-watch-dl-%d" % i, daemon=True)
                   for i in range(concurrency)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def _process_item(self, item, res, lock, abort):
        watch = self.store.get_watch(item["watch_id"])
        if not watch:
            return
        self.store.mark_downloading(item["id"])
        log.info("开始下载 [%s] %s P%s %s",
                 watch["name"], item["bvid"], item["page"], item["title"])
        try:
            path = self.downloader(watch, item)
        except LoginRequired as e:
            self._fail_item(item, res, lock, "需要登录：%s" % e, abort, "需要登录：%s" % e)
        except RateLimited as e:
            self._fail_item(item, res, lock, "风控/限流：%s" % e, abort, "风控/限流：%s" % e)
        except Exception as e:
            self._fail_item(item, res, lock, str(e) or type(e).__name__, None)
        else:
            self.store.mark_done(item["id"], path)
            row = self.store.get_item(item["id"])
            with lock:
                res.completed.append(row)
            log.info("下载完成 [%s] %s P%s → %s",
                     watch["name"], item["bvid"], item["page"], path)

    def _fail_item(self, item, res, lock, msg, abort, reason=None):
        max_retries = max(1, int(self._dl_cfg().get("max_retries", 3)))
        attempts = self.store.mark_failed(item["id"], msg)
        row = self.store.get_item(item["id"])
        with lock:
            res.failed.append(row)
        if attempts >= max_retries:
            log.error("下载失败（%d/%d 次，不再重试）%s：%s",
                      attempts, max_retries, item["bvid"], msg)
        else:
            log.warning("下载失败（%d/%d 次，下一轮重试）%s：%s",
                        attempts, max_retries, item["bvid"], msg)
        if abort is not None and reason:
            if not abort.is_set():
                res.aborted = reason
            abort.set()
            log.warning("本轮剩余下载中止：%s", reason)

    def download_item(self, watch, item) -> str:
        """下载单个条目并返回成品路径；失败抛异常（由调度层记账）。"""
        cfg = self._dl_cfg()
        bvid = item["bvid"]
        cid = int(item.get("cid") or 0)
        page = int(item.get("page") or 1)
        if not cid:
            cid = self._resolve_cid(item, page)
        out_path = self.output_path(watch, item)
        if out_path.is_file() and out_path.stat().st_size > 0:
            self._extras(item, cid, out_path)
            return str(out_path)

        streams = self.client.get_streams(bvid=bvid, cid=cid)
        video = pick_video(streams, want_qn=int(cfg.get("quality") or 0),
                           want_codec=str(cfg.get("codec") or "auto"))
        audio = pick_audio(streams, want_id=int(cfg.get("audio_quality") or 0))
        referer = "https://www.bilibili.com/video/" + bvid
        threads = max(1, int(cfg.get("threads") or 8))
        container = str(cfg.get("container") or "mp4")
        out_path.parent.mkdir(parents=True, exist_ok=True)

        if video:
            v_tmp = str(out_path) + ".video.m4s"
            a_tmp = str(out_path) + ".audio.m4s"
            self.client.download_file(video["url"], v_tmp, threads=threads, referer=referer)
            if audio:
                self.client.download_file(audio["url"], a_tmp, threads=threads, referer=referer)
            ok, msg = BiliClient.merge(v_tmp, a_tmp if audio else None, str(out_path),
                                       container=container)
            if not ok:
                raise BiliError(msg)
            for p in (v_tmp, a_tmp):
                try:
                    if os.path.isfile(p):
                        os.remove(p)
                except OSError as e:
                    log.debug("清理临时流文件失败 %s: %s", p, e)
        elif streams.get("durl"):
            self.client.download_file(streams["durl"], str(out_path), threads=threads,
                                      referer=referer)
        else:
            raise BiliError("没有可用的视频流（可能需要登录 / 大会员，或视频已失效）")

        self._extras(item, cid, out_path)
        return str(out_path)

    def _resolve_cid(self, item, page):
        bvid = item["bvid"]
        pages = self.client.get_pagelist(bvid=bvid) or []
        for pg in pages:
            if int(pg.get("index") or 0) == page and pg.get("cid"):
                cid = int(pg["cid"])
                self.store.update_item_cid(item["id"], cid)
                return cid
        if page == 1 and pages and pages[0].get("cid"):
            cid = int(pages[0]["cid"])
            self.store.update_item_cid(item["id"], cid)
            return cid
        raise BiliError("无法获取 cid（分P 列表为空，视频可能已失效）")

    def output_path(self, watch, item) -> Path:
        """按命名模板计算成品路径：<下载根>/<watch 名>/<模板>。"""
        cfg = self._dl_cfg()
        root = self.download_root() / sanitize_filename(watch["name"], 80)
        tpl = str(cfg.get("template") or "{title}")
        page = int(item.get("page") or 1)
        parts = int(item.get("parts") or 1)
        if parts > 1 and "{p}" not in tpl and "{part}" not in tpl:
            tpl = tpl.rstrip("/") + "/{p} {part}"
        pubdate = int(item.get("pubdate") or 0)
        if pubdate > 0:
            date = datetime.datetime.fromtimestamp(pubdate).strftime("%Y-%m-%d")
        else:
            date = datetime.datetime.now().strftime("%Y-%m-%d")
        ctx = {
            "title": sanitize_filename(item.get("title") or item.get("bvid") or "untitled"),
            "part": sanitize_filename(item.get("part") or ""),
            "p": page,
            "bvid": sanitize_filename(item.get("bvid") or ""),
            "up": sanitize_filename(item.get("up_name") or ""),
            "watch": sanitize_filename(watch["name"]),
            "date": date,
            "cid": item.get("cid") or "",
        }
        rel = fmt_template(tpl, ctx)
        comps = []
        for comp in str(rel).replace("\\", "/").split("/"):
            comp = sanitize_filename(comp, 120).strip(" .")
            if comp and comp not in (".", ".."):
                comps.append(comp)
        if not comps:
            comps = [sanitize_filename(item.get("bvid") or "untitled", 120)]
        ext = ".mkv" if str(cfg.get("container") or "mp4").lower() == "mkv" else ".mp4"
        if not comps[-1].lower().endswith((".mp4", ".mkv")):
            comps[-1] += ext
        return root.joinpath(*comps)

    def _extras(self, item, cid, out_path):
        """附属文件：弹幕 XML / 字幕 SRT / 封面原图（失败不影响条目状态）。"""
        cfg = self._dl_cfg()
        stem = os.path.splitext(str(out_path))[0]
        bvid = item.get("bvid") or ""
        if cfg.get("danmaku", True) and cid:
            path = stem + ".danmaku.xml"
            if not os.path.isfile(path):
                try:
                    self.client.fetch_danmaku_xml(cid, path)
                except Exception as e:
                    log.debug("弹幕抓取失败 %s: %s", bvid, e)
        if cfg.get("subtitle", True) and cid:
            path = stem + ".srt"
            if not os.path.isfile(path):
                try:
                    self.client.fetch_subtitle(bvid, cid, path, aid=item.get("aid") or None)
                except Exception as e:
                    log.debug("字幕抓取失败 %s: %s", bvid, e)
        if cfg.get("cover", True) and item.get("cover"):
            if not any(os.path.isfile(stem + ".cover" + ext)
                       for ext in (".jpg", ".png", ".webp", ".avif")):
                try:
                    self.client.fetch_cover(item["cover"], stem + ".cover.jpg")
                except Exception as e:
                    log.debug("封面抓取失败 %s: %s", bvid, e)

    # ------------------------------------------------------------------ 通知

    def _notify(self, res: RoundResult):
        url = str((self.cfg.get("notify") or {}).get("webhook_url") or "").strip()
        if not url:
            return
        payload = notify.build_payload(res.completed, res.deleted)
        try:
            ok, detail = self.webhook(url, payload)
        except Exception as e:
            log.warning("Webhook 发送异常：%s", e)
            return
        if ok:
            log.info("已推送 webhook：%d 条事件", payload["count"])
        else:
            log.warning("Webhook 发送失败：%s", detail)
