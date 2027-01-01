"""轮询调度与下载流水线。

一轮（``run_round``）分三步：

1. 扫描（每个启用的追更项）：
   * UP 主：``get_space_videos(order='pubdate')`` 从新到旧，遇到账本里已有的 bvid 即停；
     新投稿的每个分P（``get_pagelist``）都入账为 pending。基线（``baseline``）支持
     ``{"pubdate": N}`` 与 ``{"pending": true}``（首次成功轮询时把可见内容记为基线）。
   * 收藏夹：翻页拉全量；新条目入账；**仅当确认拉全**时，账本里已有但本轮没看到的
     条目标 deleted（保留 file_path）。基线 ``{"bvids": [...]}`` 或 ``{"pending": true}``。
2. 下载（非 scan_only 时）：pending 与 attempts 未达上限的 failed 条目，
   并发 ``download.concurrency`` 个；失败累加 attempts，达到 ``max_retries`` 后不再重试。
   成品按归档布局落盘（见 ``archive.py``），每期文件夹写 ``info.json``。
   追更项开了音频模式（``add --audio-only`` / ``mode <id> audio``，watches.audio_only=1）时
   只走音频：跳过视频流（不 pick_video、不下载视频、不 merge），``pick_audio`` 取最佳音频流
      直接落盘（``download.audio_format``：``m4a`` 默认原流直存 / ``mp3`` libmp3lame 320k /
      ``flac`` 无损；扩展名按音轨 codecs 定：AAC→``.m4a``、FLAC→``.flac``、杜比 ec-3→``.m4a``；
      原流已是 FLAC 时 m4a/flac 都直接落 ``.flac`` 不重编码），弹幕/字幕不抓、封面照下，
      ``info.json`` 标注 ``mode=audio_only`` 与 ``stream.audio.codec/format``。
3. 通知 + 索引：有新完成 / 新 deleted 且配置了 webhook 时 POST 一次汇总 JSON；
   对账本有变化的 watch 重写其根目录的 ``索引.md``。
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

from . import archive, notify
from .core import (
    BiliClient,
    BiliError,
    LoginRequired,
    RateLimited,
    audio_codec_kind,
    audio_ext_for,
    audio_needs_transcode,
    audio_out_format,
    fmt_template,
    normalize_audio_format,
    pick_audio,
    pick_video,
    sanitize_filename,
    transcode_audio,
)
from .store import now_iso
from .watchlist import fetch_all_fav_items, is_pending_baseline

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
        self.changed_watches = set()  # 本轮账本有变化、需要重写 索引.md 的 watch id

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
        return archive.downloads_root(self.data_dir, self.cfg)

    # ------------------------------------------------------------------ 一轮

    def run_round(self, scan_only=False) -> RoundResult:
        res = RoundResult()
        self._abort_round = False
        stuck = self.store.stuck_downloading_watch_ids()
        recovered = self.store.recover_interrupted()
        if recovered:
            log.info("上次中断遗留 %d 个 downloading 条目，已转为 failed 待重试", recovered)
            res.changed_watches.update(stuck)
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
                if new or deleted:
                    res.changed_watches.add(w["id"])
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

        self._refresh_indexes(res)
        return res

    # ------------------------------------------------------------------ 索引

    def write_watch_index(self, watch):
        """重写某个 watch 根目录下的 索引.md，返回路径。"""
        items = self.store.items_by_watch(watch["id"])
        root = archive.watch_root(self.download_root(), watch)
        return archive.write_index(watch, items, root)

    def _refresh_indexes(self, res: RoundResult):
        """本轮账本有变化的 watch 重写索引；失败只记日志，不影响本轮结果。"""
        for wid in sorted(res.changed_watches):
            watch = self.store.get_watch(wid)
            if not watch:
                continue
            try:
                self.write_watch_index(watch)
            except Exception as e:
                log.warning("更新索引失败 [%s]：%s", watch["name"], e)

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
        up_mid = int(it.get("up_mid") or 0)
        if not up_mid and watch.get("kind") == "up":
            try:
                up_mid = int(watch.get("target_id") or 0)
            except (TypeError, ValueError):
                up_mid = 0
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
                up_mid=up_mid,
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
        baseline_text = watch.get("baseline") or ""
        baseline = _load_json(baseline_text)
        pending = is_pending_baseline(baseline_text)
        base_pub = int(baseline.get("pubdate") or 0)

        new_rows = []
        pagelist_calls = 0
        for pn in range(1, max_pages + 1):
            data = self.client.get_space_videos(mid, pn=pn, ps=ps, order="pubdate")
            items = data.get("items") or []
            if pending:
                # “待建立基线”：首次成功轮询把当前可见内容记为已见，不入队不下载
                if pn == 1:
                    top = items[0] if items else {}
                    new_base = {"pubdate": int(top.get("created") or 0),
                                "bvid": top.get("bvid") or ""}
                    text = json.dumps(new_base, ensure_ascii=False)
                    self.store.set_watch_baseline(watch["id"], text)
                    watch["baseline"] = text
                    log.info("UP [%s] 已建立初始基线（最新投稿 %s，pubdate=%s），本轮不入队",
                             watch["name"], new_base["bvid"] or "无", new_base["pubdate"])
                return [], []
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

        baseline_text = watch.get("baseline") or ""
        if is_pending_baseline(baseline_text):
            # “待建立基线”：首次完整拉取成功时把当前 bvid 全集记为基线，不入队
            if not complete:
                log.warning("收藏夹 [%s] 未拉全（超过 max_fav_pages=%d），暂不建立基线，本轮不入队",
                            watch["name"], max_pages)
                return [], []
            bvids = [it["bvid"] for it in items if it.get("bvid")]
            text = json.dumps({"bvids": bvids}, ensure_ascii=False)
            self.store.set_watch_baseline(watch["id"], text)
            watch["baseline"] = text
            log.info("收藏夹 [%s] 已建立初始基线（%d 条），本轮不入队", watch["name"], len(bvids))
            return [], []
        baseline = _load_json(baseline_text)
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

        threads = [threading.Thread(target=worker, name="bingpopo-dl-%d" % i, daemon=True)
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
        log.info("开始下载 [%s] %s P%s %s%s",
                 watch["name"], item["bvid"], item["page"], item["title"],
                 "（音频模式）" if watch.get("audio_only") else "")
        try:
            path = self.downloader(watch, item)
        except LoginRequired as e:
            self._fail_item(item, res, lock, "需要登录：%s" % e, abort, "需要登录：%s" % e)
        except RateLimited as e:
            self._fail_item(item, res, lock, "风控/限流：%s" % e, abort, "风控/限流：%s" % e)
        except Exception as e:
            self._fail_item(item, res, lock, str(e) or type(e).__name__, None)
        else:
            self.store.mark_done(item["id"], path, downloaded_at=now_iso())
            row = self.store.get_item(item["id"])
            with lock:
                res.completed.append(row)
                res.changed_watches.add(item["watch_id"])
            log.info("下载完成 [%s] %s P%s → %s",
                     watch["name"], item["bvid"], item["page"], path)

    def _fail_item(self, item, res, lock, msg, abort, reason=None):
        max_retries = max(1, int(self._dl_cfg().get("max_retries", 3)))
        attempts = self.store.mark_failed(item["id"], msg)
        row = self.store.get_item(item["id"])
        with lock:
            res.failed.append(row)
            res.changed_watches.add(item["watch_id"])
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
        """下载单个条目并返回成品路径；失败抛异常（由调度层记账）。

        成功后在成品所在目录写/更新 ``info.json`` 元数据快照（弹幕/字幕/封面也落在这里）。

        音频模式（``watch["audio_only"]``）：不取视频流、不 merge；弹幕/字幕不抓，封面照下；
        ``info.json`` 写 ``mode=audio_only`` 与 ``stream.audio.codec/format``。输出格式看
        ``download.audio_format``（m4a 默认原流直存 / mp3 libmp3lame 320k / flac 无损），
        扩展名按音轨 codecs 定：AAC→``.m4a``、FLAC→``.flac``、杜比 ec-3→``.m4a``；
        原流已是 FLAC（Hi-Res 无损）时 m4a / flac 档都直接落 ``.flac`` 不重编码。
        """
        cfg = self._dl_cfg()
        bvid = item["bvid"]
        cid = int(item.get("cid") or 0)
        page = int(item.get("page") or 1)
        if not cid:
            cid = self._resolve_cid(item, page)
        audio_only = bool(watch.get("audio_only"))
        mode = "audio_only" if audio_only else None
        out_path = self.output_path(watch, item)
        if out_path.is_file() and out_path.stat().st_size > 0:
            extras = self._extras(item, cid, out_path, audio_only=audio_only)
            self._write_info(watch, item, cid, out_path, extras=extras, mode=mode)
            return str(out_path)

        streams = self.client.get_streams(bvid=bvid, cid=cid)
        referer = "https://www.bilibili.com/video/" + bvid
        threads = max(1, int(cfg.get("threads") or 8))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        stream_info = {}

        if audio_only:
            fmt = normalize_audio_format(cfg.get("audio_format"))
            audio = pick_audio(streams, want_id=int(cfg.get("audio_quality") or 0))
            if audio and audio.get("url"):
                codecs = audio.get("codecs") or ""
                # 扩展名按音轨 codecs 定（FLAC / 杜比音轨可能不在默认扩展名上）
                out_path = self.output_path(
                    watch, item, audio_ext=audio_ext_for(codecs, fmt))
                if out_path.is_file() and out_path.stat().st_size > 0:
                    # 断点续跑：成品已在（例如 Hi-Res 音轨落成 .flac）直接复用
                    extras = self._extras(item, cid, out_path, audio_only=True)
                    self._write_info(watch, item, cid, out_path, extras=extras, mode=mode)
                    return str(out_path)
                log.info("音频模式 [%s] %s P%s：只下音频流（id=%s codecs=%s → %s），跳过视频流",
                         watch["name"], bvid, page, audio.get("id"), codecs or "-",
                         out_path.name)
                if audio_needs_transcode(codecs, fmt):
                    # 需要换格式（mp3 / flac）：先下原始音频流到临时文件，再 ffmpeg 转换
                    raw_tmp = str(out_path) + ".src.m4s"
                    self.client.download_file(audio["url"], raw_tmp, threads=threads,
                                              referer=referer)
                    ok, msg = transcode_audio(raw_tmp, str(out_path), fmt)
                    try:
                        if os.path.isfile(raw_tmp):
                            os.remove(raw_tmp)
                    except OSError as e:
                        log.debug("清理临时流文件失败 %s: %s", raw_tmp, e)
                    if not ok:
                        raise BiliError(msg)
                else:
                    # 原流直存（AAC / ec-3 → .m4a，FLAC → .flac）：不重编码、不改码率
                    self.client.download_file(audio["url"], str(out_path), threads=threads,
                                              referer=referer)
                stream_info = self._stream_info(None, audio, audio_format=fmt)
            elif streams.get("durl"):
                # 老视频只有合成流（durl）：整段下到临时文件，再只抽音轨
                # （m4a 档 -c copy 不重编码；mp3 / flac 档按 audio_format 转码）
                log.info("音频模式 [%s] %s P%s：无 DASH 音频流，从合成流抽取音轨（%s）",
                         watch["name"], bvid, page, fmt)
                durl_tmp = str(out_path) + ".durl.mp4"
                self.client.download_file(streams["durl"], durl_tmp, threads=threads,
                                          referer=referer)
                if fmt in ("mp3", "flac"):
                    ok, msg = transcode_audio(durl_tmp, str(out_path), fmt)
                else:
                    ok, msg = BiliClient.merge(None, durl_tmp, str(out_path), container="mp4")
                try:
                    if os.path.isfile(durl_tmp):
                        os.remove(durl_tmp)
                except OSError as e:
                    log.debug("清理临时流文件失败 %s: %s", durl_tmp, e)
                if not ok:
                    raise BiliError(msg)
            else:
                raise BiliError("没有可用的音频流（可能需要登录 / 大会员，或视频已失效）")
            extras = self._extras(item, cid, out_path, audio_only=True)
            self._write_info(watch, item, cid, out_path, stream_info=stream_info,
                             extras=extras, mode=mode)
            return str(out_path)

        video = pick_video(streams, want_qn=int(cfg.get("quality") or 0),
                           want_codec=str(cfg.get("codec") or "auto"))
        audio = pick_audio(streams, want_id=int(cfg.get("audio_quality") or 0))
        container = str(cfg.get("container") or "mp4")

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
            stream_info = self._stream_info(video, audio)
        elif streams.get("durl"):
            self.client.download_file(streams["durl"], str(out_path), threads=threads,
                                      referer=referer)
        else:
            raise BiliError("没有可用的视频流（可能需要登录 / 大会员，或视频已失效）")

        extras = self._extras(item, cid, out_path)
        self._write_info(watch, item, cid, out_path, stream_info=stream_info, extras=extras)
        return str(out_path)

    @staticmethod
    def _stream_info(video, audio, audio_format=None):
        """整理写入 info.json 的选流信息（只保留能拿到的字段）。

        ``audio_format`` 非 None（音频模式）时给 ``stream.audio`` 额外写
        ``codec``（aac / flac / ec-3）与 ``format``（最终落盘格式 m4a / flac / mp3）。
        """
        info = {}
        if video:
            vs = {}
            if video.get("id") is not None:
                vs["quality"] = video.get("id")
            for k in ("codec", "codecs", "width", "height", "fps", "bandwidth"):
                if video.get(k):
                    vs[k] = video.get(k)
            if vs:
                info["video"] = vs
        if audio:
            au = {}
            for k in ("id", "bandwidth", "codecs"):
                if audio.get(k):
                    au[k] = audio.get(k)
            if audio_format is not None:
                codecs = audio.get("codecs") or ""
                au["codec"] = audio_codec_kind(codecs)
                au["format"] = audio_out_format(codecs, audio_format)
            if au:
                info["audio"] = au
        return info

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

    def _template_ctx(self, watch, item):
        """模板变量：{title} {part} {p} {bvid} {up} {watch} {date} {year} {month} {day} {cid}。"""
        pubdate = int(item.get("pubdate") or 0)
        dt = datetime.datetime.fromtimestamp(pubdate) if pubdate > 0 else datetime.datetime.now()
        return {
            "title": sanitize_filename(item.get("title") or item.get("bvid") or "untitled"),
            "part": sanitize_filename(item.get("part") or ""),
            "p": int(item.get("page") or 1),
            "bvid": sanitize_filename(item.get("bvid") or ""),
            "up": sanitize_filename(item.get("up_name") or ""),
            "watch": sanitize_filename(watch["name"]),
            "date": dt.strftime("%Y-%m-%d"),
            "year": dt.strftime("%Y"),
            "month": dt.strftime("%m"),
            "day": dt.strftime("%d"),
            "cid": item.get("cid") or "",
        }

    def output_path(self, watch, item, audio_ext=None) -> Path:
        """按归档模板计算成品路径。

        ``<下载根>/<watch 名>/<download.template>/<download.filename 或自动命名>``

        * 默认 template：``{year}-{month}/{year}-{month}-{day} {title} [{bvid}]``
        * filename 留空时自动：单P ``{title}``；多P ``P{p:02d} {part}``
        * 扩展名：普通追更项 ``.mp4`` / ``.mkv``（跟 download.container）；
          音频模式按 ``download.audio_format`` 默认 ``.m4a`` / ``.mp3`` / ``.flac``，
          指定 ``audio_ext`` 时用它（下载时按音轨 codecs 定：AAC→.m4a、FLAC→.flac、ec-3→.m4a）
        """
        cfg = self._dl_cfg()
        root = archive.watch_root(self.download_root(), watch)
        ctx = self._template_ctx(watch, item)

        rel = fmt_template(str(cfg.get("template") or ""), ctx)
        comps = []
        for comp in str(rel).replace("\\", "/").split("/"):
            comp = comp.strip()
            if not comp:
                continue
            comp = sanitize_filename(comp, 120).strip(" .")
            if comp and comp not in (".", ".."):
                comps.append(comp)
        base_dir = root.joinpath(*comps) if comps else root

        fname_tpl = str(cfg.get("filename") or "").strip()
        if not fname_tpl:
            if int(item.get("parts") or 1) > 1:
                # 分P名是乱名（UUID / video_xxx / 纯数字 / 与标题相同 / 空）→ 只用 P{NN}
                if archive.is_meaningful_part_name(item.get("part"), item.get("title")):
                    fname_tpl = "P{p:02d} {part}"
                else:
                    fname_tpl = "P{p:02d}"
            else:
                fname_tpl = "{title}"
        fname = fmt_template(fname_tpl, ctx)
        fname = sanitize_filename(str(fname).replace("/", "_").replace("\\", "_"), 120)
        if watch.get("audio_only"):
            # 音频模式扩展名：默认按 download.audio_format（.m4a/.mp3/.flac），
            # 下载时按音轨 codecs 传入 audio_ext；模板里写成视频/音频扩展名都换成目标扩展名
            ext = audio_ext or audio_ext_for("", cfg.get("audio_format"))
            base, tail = os.path.splitext(fname)
            if tail.lower() in (".mp4", ".mkv", ".m4a", ".m4s", ".mp3", ".flac"):
                fname = base + ext
            else:
                fname += ext
        else:
            ext = ".mkv" if str(cfg.get("container") or "mp4").lower() == "mkv" else ".mp4"
            if not fname.lower().endswith((".mp4", ".mkv")):
                fname += ext
        return base_dir / fname

    def _write_info(self, watch, item, cid, out_path, stream_info=None, extras=None,
                    mode=None):
        """把该条目的元数据快照合并进成品所在目录的 info.json。

        ``mode="audio_only"`` 时顶层与每页都写 ``"mode": "audio_only"``（音频模式标记）。
        """
        row = self.store.get_item(item["id"]) or dict(item)
        bvid = row.get("bvid") or item.get("bvid") or ""
        title = row.get("title") or bvid
        parts = int(row.get("parts") or 1)
        page_no = int(row.get("page") or 1)
        up_name = row.get("up_name") or ""
        up_mid = int(row.get("up_mid") or 0)
        if not up_mid and watch.get("kind") == "up":
            try:
                up_mid = int(watch.get("target_id") or 0)
            except (TypeError, ValueError):
                up_mid = 0
        base_url = "https://www.bilibili.com/video/%s" % bvid
        page_url = base_url if parts <= 1 else "%s?p=%d" % (base_url, page_no)

        video = {
            "bvid": bvid,
            "title": title,
            "parts": parts,
            "url": base_url,
            "watch": {"id": int(watch["id"]), "name": watch["name"], "kind": watch["kind"]},
        }
        if mode:
            video["mode"] = mode
        aid = int(row.get("aid") or 0)
        if aid > 0:
            video["aid"] = aid
        up = {}
        if up_name:
            up["name"] = up_name
        if up_mid:
            up["mid"] = up_mid
        if up:
            video["up"] = up
        pubdate = int(row.get("pubdate") or 0)
        if pubdate > 0:
            video["pubdate"] = pubdate
            video["pubdate_text"] = archive.pubdate_text(pubdate)
        if row.get("cover"):
            video["cover"] = row["cover"]

        page_doc = {
            "page": page_no,
            "parts": parts,
            "cid": int(cid or row.get("cid") or 0),
            "url": page_url,
            "file": Path(out_path).name,
            "downloaded_at": row.get("downloaded_at") or now_iso(),
            "fetched_at": now_iso(),
        }
        if row.get("part"):
            page_doc["part"] = row["part"]
        if int(row.get("duration") or 0) > 0:
            page_doc["duration"] = int(row["duration"])
        if mode:
            page_doc["mode"] = mode
        if stream_info:
            page_doc["stream"] = stream_info
        if extras:
            page_doc["extras"] = extras
        try:
            archive.write_info(Path(out_path).parent, video, page_doc)
        except OSError as e:
            log.warning("写入 info.json 失败 %s：%s", out_path, e)

    @staticmethod
    def _cover_existing(stem):
        for ext in (".jpg", ".png", ".webp", ".avif"):
            path = stem + ".cover" + ext
            if os.path.isfile(path):
                return path
        return None

    def _extras(self, item, cid, out_path, audio_only=False):
        """附属文件：弹幕 XML / 字幕 SRT / 封面原图（失败不影响条目状态）。

        音频模式（``audio_only=True``）：弹幕/字幕用不上，跳过；封面照下。
        返回 ``{类型: 文件名}``（相对成品所在目录），用于写入 info.json。
        """
        cfg = self._dl_cfg()
        stem = os.path.splitext(str(out_path))[0]
        bvid = item.get("bvid") or ""
        out = {}
        if not audio_only and cfg.get("danmaku", True) and cid:
            path = stem + ".danmaku.xml"
            if not os.path.isfile(path):
                try:
                    self.client.fetch_danmaku_xml(cid, path)
                except Exception as e:
                    log.debug("弹幕抓取失败 %s: %s", bvid, e)
            if os.path.isfile(path):
                out["danmaku"] = os.path.basename(path)
        if not audio_only and cfg.get("subtitle", True) and cid:
            path = stem + ".srt"
            if not os.path.isfile(path):
                try:
                    self.client.fetch_subtitle(bvid, cid, path, aid=item.get("aid") or None)
                except Exception as e:
                    log.debug("字幕抓取失败 %s: %s", bvid, e)
            if os.path.isfile(path):
                out["subtitle"] = os.path.basename(path)
        if cfg.get("cover", True):
            found = self._cover_existing(stem)
            if not found and item.get("cover"):
                try:
                    got = self.client.fetch_cover(item["cover"], stem + ".cover.jpg")
                    if got and os.path.isfile(got):
                        found = got
                except Exception as e:
                    log.debug("封面抓取失败 %s: %s", bvid, e)
                if not found:
                    found = self._cover_existing(stem)
            if found:
                out["cover"] = os.path.basename(found)
        return out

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
