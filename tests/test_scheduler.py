import datetime
import json
from pathlib import Path

import pytest

from biliwatch.core import BiliClient, BiliError, LoginRequired, RateLimited
from biliwatch.scheduler import Scheduler
from helpers import FakeClient, FakeDownloader, build_scheduler, items_by_bvid


# --------------------------------------------------------------------------
# UP 主：首次全量入队、所有分P、增量、遇已知即停、翻页补漏、基线
# --------------------------------------------------------------------------

def test_up_first_scan_enqueues_all_pages_then_downloads(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV1AAAAAAAA1", "最老视频", created=100)
    client.add_space_video(1, "BV1BBBBBBBB2", "两P视频", created=200, pages=2)
    client.add_space_video(1, "BV1CCCCCCCC3", "最新视频", created=300)
    wid = store.add_watch("up", "1", "测试UP")

    sched, captured, dl = build_scheduler(store, cfg, client, data_dir)
    res = sched.run_round()

    assert res.watches == 1 and res.scanned == 1
    assert res.enqueued == 4
    assert len(res.completed) == 4 and res.failed == [] and res.errors == []
    assert len(dl.calls) == 4
    assert client.pagelist_calls == ["BV1CCCCCCCC3", "BV1BBBBBBBB2", "BV1AAAAAAAA1"]
    assert client.space_calls[0]["order"] == "pubdate"
    # 分P：两P视频两行、parts=2，各自 page/cid 不同
    rows_b = items_by_bvid(store, wid, "BV1BBBBBBBB2")
    assert sorted(r["page"] for r in rows_b) == [1, 2]
    assert all(r["parts"] == 2 for r in rows_b)
    assert len({r["cid"] for r in rows_b}) == 2
    # 全部 done，路径落在 <data-dir>/downloads/<watch名>/ 下
    rows = store.items_by_watch(wid)
    assert all(r["status"] == "done" for r in rows)
    assert all(Path(r["file_path"]).is_file() or r["file_path"].endswith(".mp4") for r in rows)
    assert str(data_dir / "downloads" / "测试UP") in rows[0]["file_path"]
    # 未配置 webhook → 不推送
    assert captured == []


def test_up_second_round_only_new_and_stops_at_known(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV1AAAAAAAA1", "老视频", created=100)
    client.add_space_video(1, "BV1BBBBBBBB2", "较新", created=200)
    store.add_watch("up", "1", "测试UP")
    sched, captured, dl = build_scheduler(store, cfg, client, data_dir)

    res1 = sched.run_round()
    assert res1.enqueued == 2
    assert len(dl.calls) == 2

    # 没有新投稿：不再入队、不再下载
    res2 = sched.run_round()
    assert res2.enqueued == 0 and res2.completed == []
    assert len(dl.calls) == 2
    assert len(client.space_calls) == 2  # 每轮只请求第 1 页

    # 来了一个新投稿（多P）
    client.add_space_video(1, "BV1CCCCCCCC3", "新视频", created=300, pages=2)
    res3 = sched.run_round()
    assert [r["bvid"] for r in res3.new_items] == ["BV1CCCCCCCC3", "BV1CCCCCCCC3"]
    assert res3.enqueued == 2
    assert len(res3.completed) == 2
    assert len(dl.calls) == 4
    # 新视频只做了 1 次 pagelist；老视频不会再做 pagelist
    assert client.pagelist_calls.count("BV1CCCCCCCC3") == 1
    assert client.pagelist_calls.count("BV1BBBBBBBB2") == 1


def test_up_stops_at_known_and_skips_older_unknown(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV_OLDER", "更老但账本没有", created=100)
    client.add_space_video(1, "BV_KNOWN", "账本已有", created=200)
    client.add_space_video(1, "BV_NEW", "新投稿", created=300)
    wid = store.add_watch("up", "1", "测试UP")
    store.add_item(wid, "BV_KNOWN", cid=1, page=1, title="账本已有")
    sched, _captured, dl = build_scheduler(store, cfg, client, data_dir)

    res = sched.run_round()
    assert [r["bvid"] for r in res.new_items] == ["BV_NEW"]
    assert client.pagelist_calls == ["BV_NEW"]
    assert "BV_OLDER" not in client.pagelist_calls
    assert len(client.space_calls) == 1


def test_up_pages_through_multiple_pages_when_all_new(store, cfg, data_dir):
    cfg["poll"]["space_page_size"] = 2
    cfg["poll"]["max_space_pages"] = 3
    client = FakeClient()
    for i in range(1, 6):
        client.add_space_video(1, "BV_PAGE_%d" % i, "视频%d" % i, created=100 + i)
    store.add_watch("up", "1", "测试UP")
    sched, _captured, dl = build_scheduler(store, cfg, client, data_dir)

    res = sched.run_round()
    assert res.enqueued == 5
    assert [c["pn"] for c in client.space_calls] == [1, 2, 3]

    # 再来一个新视频：第 1 页 [新, 视频5] → 遇到已知即停，不再翻页
    client.add_space_video(1, "BV_PAGE_NEW", "新视频", created=999)
    client.space_calls.clear()
    res2 = sched.run_round()
    assert res2.enqueued == 1
    assert [c["pn"] for c in client.space_calls] == [1]


def test_up_pagelist_failure_falls_back_to_single_page(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV1AAAAAAAA1", "视频", created=100)
    client.fail_pagelist.add("BV1AAAAAAAA1")
    wid = store.add_watch("up", "1", "测试UP")
    sched, _captured, _dl = build_scheduler(store, cfg, client, data_dir)

    res = sched.run_round()
    assert res.enqueued == 1
    rows = store.items_by_watch(wid)
    assert len(rows) == 1
    assert rows[0]["page"] == 1 and rows[0]["cid"] == 0 and rows[0]["parts"] == 1
    assert rows[0]["status"] == "done"


def test_up_baseline_skips_existing_content(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV_OLD1", "旧1", created=100)
    client.add_space_video(1, "BV_OLD2", "旧2", created=200)
    wid = store.add_watch("up", "1", "测试UP",
                          baseline=json.dumps({"pubdate": 200, "bvid": "BV_OLD2"}))
    sched, _captured, _dl = build_scheduler(store, cfg, client, data_dir)

    res = sched.run_round()
    assert res.enqueued == 0
    assert store.count_items(wid) == 0

    client.add_space_video(1, "BV_NEW", "新视频", created=300)
    res2 = sched.run_round()
    assert [r["bvid"] for r in res2.new_items] == ["BV_NEW"]
    assert [r["bvid"] for r in res2.completed] == ["BV_NEW"]


# --------------------------------------------------------------------------
# 收藏夹：全量入队、新增、deleted 标记、未拉全不误标、接口错误
# --------------------------------------------------------------------------

def test_fav_scan_new_and_deleted_marking(store, cfg, data_dir):
    client = FakeClient()
    client.add_fav(7, "BV_FAV_A", "收藏A")
    client.add_fav(7, "BV_FAV_B", "收藏B")
    client.add_fav(7, "BV_FAV_C", "收藏C")
    wid = store.add_watch("fav", "7", "我的收藏")
    sched, captured, dl = build_scheduler(
        store, cfg, client, data_dir, webhook_url="http://example.invalid/hook")

    res1 = sched.run_round()
    assert res1.enqueued == 3 and len(res1.completed) == 3
    assert res1.deleted == []
    assert len(captured) == 1
    payload1 = captured[0][1]
    assert payload1["event"] == "round" and payload1["count"] == 3
    assert {i["event"] for i in payload1["items"]} == {"completed"}
    assert {i["bvid"] for i in payload1["items"]} == {"BV_FAV_A", "BV_FAV_B", "BV_FAV_C"}
    c_before = items_by_bvid(store, wid, "BV_FAV_C")[0]

    # C 被删除，D 新收藏
    client.favs[7] = [x for x in client.favs[7] if x["bvid"] != "BV_FAV_C"]
    client.add_fav(7, "BV_FAV_D", "收藏D")
    res2 = sched.run_round()

    assert [r["bvid"] for r in res2.new_items] == ["BV_FAV_D"]
    assert [r["bvid"] for r in res2.completed] == ["BV_FAV_D"]
    assert [r["bvid"] for r in res2.deleted] == ["BV_FAV_C"]
    c_after = store.get_item(c_before["id"])
    assert c_after["status"] == "deleted"
    assert c_after["file_path"] == c_before["file_path"] != ""  # 文件路径保留
    assert c_after["downloaded_at"] == c_before["downloaded_at"]
    # A/B 不受影响
    assert items_by_bvid(store, wid, "BV_FAV_A")[0]["status"] == "done"
    assert items_by_bvid(store, wid, "BV_FAV_B")[0]["status"] == "done"

    # webhook：第二轮汇总 1 completed + 1 deleted
    assert len(captured) == 2
    url, payload2 = captured[1]
    assert url == "http://example.invalid/hook"
    assert payload2["event"] == "round" and payload2["count"] == 2
    assert payload2["completed"] == 1 and payload2["deleted"] == 1
    pairs = {(i["event"], i["bvid"]) for i in payload2["items"]}
    assert pairs == {("completed", "BV_FAV_D"), ("deleted", "BV_FAV_C")}
    deleted_item = [i for i in payload2["items"] if i["event"] == "deleted"][0]
    assert deleted_item["watch"] == "我的收藏"
    assert deleted_item["file_path"] == c_before["file_path"]

    # 第三轮无变化：不重复删除、不重复推送、不重复下载
    calls_before = len(dl.calls)
    res3 = sched.run_round()
    assert res3.enqueued == 0 and res3.deleted == [] and res3.completed == []
    assert len(captured) == 2
    assert len(dl.calls) == calls_before


def test_fav_skips_baseline_bvids(store, cfg, data_dir):
    client = FakeClient()
    client.add_fav(7, "BV_KEEP1", "旧收藏1")
    client.add_fav(7, "BV_KEEP2", "旧收藏2")
    wid = store.add_watch("fav", "7", "收藏",
                          baseline=json.dumps({"bvids": ["BV_KEEP1", "BV_KEEP2"]}))
    sched, _captured, _dl = build_scheduler(store, cfg, client, data_dir)
    res = sched.run_round()
    assert res.enqueued == 0 and store.count_items(wid) == 0
    # 基线里的条目之后被删也不标 deleted（它们从未入账）
    client.favs[7] = []
    res2 = sched.run_round()
    assert res2.deleted == []


def test_fav_incomplete_fetch_does_not_mark_deleted(store, cfg, data_dir):
    wid = store.add_watch("fav", "7", "收藏夹")
    z = store.add_item(wid, "BV_OLD_Z", cid=1, page=1, title="旧条目")
    store.mark_done(z, "z.mp4")
    client = FakeClient()
    for i in range(5):
        client.add_fav(7, "BV_FAV_%d" % i)
    cfg["poll"]["fav_page_size"] = 2
    cfg["poll"]["max_fav_pages"] = 1
    sched, _captured, _dl = build_scheduler(store, cfg, client, data_dir)

    # 5 条 / 每页 2 条，只拉 1 页 → 未拉全 → 不能判 deleted
    res = sched.run_round()
    assert res.enqueued == 2
    assert res.deleted == []
    assert store.get_item(z)["status"] == "done"

    # 放宽页数后拉全 → 账本里不在列表中的 Z 被标 deleted
    cfg["poll"]["fav_page_size"] = 20
    cfg["poll"]["max_fav_pages"] = 10
    res2 = sched.run_round()
    assert res2.enqueued == 3
    assert [r["bvid"] for r in res2.deleted] == ["BV_OLD_Z"]
    assert store.get_item(z)["status"] == "deleted"
    assert store.get_item(z)["file_path"] == "z.mp4"


def test_fav_fetch_error_keeps_ledger_and_other_watches_still_polled(store, cfg, data_dir):
    fav = store.add_watch("fav", "7", "坏收藏")
    z = store.add_item(fav, "BV_OLD_Z", cid=1, page=1, title="旧条目")
    store.mark_done(z, "z.mp4")
    client = FakeClient()
    client.raise_fav = BiliError("模拟收藏夹接口错误")
    client.add_space_video(1, "BV_UP_1", "UP视频", created=100)
    up = store.add_watch("up", "1", "好UP")
    sched, _captured, _dl = build_scheduler(store, cfg, client, data_dir)

    res = sched.run_round()
    assert len(res.errors) == 1 and "模拟收藏夹接口错误" in res.errors[0]
    assert res.aborted == ""
    assert res.scanned == 1
    assert store.get_item(z)["status"] == "done"  # 没有误标 deleted
    assert [r["bvid"] for r in res.new_items] == ["BV_UP_1"]  # 另一个 watch 照常
    assert store.count_items(up) == 1
    assert store.get_watch(fav)["last_error"] == "模拟收藏夹接口错误"


def test_fav_error_does_not_trigger_webhook(store, cfg, data_dir):
    store.add_watch("fav", "7", "坏收藏")
    client = FakeClient()
    client.raise_fav = BiliError("挂了")
    sched, captured, _dl = build_scheduler(
        store, cfg, client, data_dir, webhook_url="http://example.invalid/hook")
    res = sched.run_round()
    assert res.errors and captured == []


# --------------------------------------------------------------------------
# 重试、scan_only、登录失效/风控、空扫描
# --------------------------------------------------------------------------

def test_failed_retry_up_to_limit(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV_FAIL", "会失败", created=100)
    wid = store.add_watch("up", "1", "测试UP")
    dl = FakeDownloader(fail_bvids={"BV_FAIL"})
    sched, _captured, _dl = build_scheduler(store, cfg, client, data_dir, downloader=dl)

    for expected_attempts in (1, 2, 3):
        res = sched.run_round()
        assert len(res.failed) == 1
        row = store.items_by_watch(wid)[0]
        assert row["status"] == "failed"
        assert row["attempts"] == expected_attempts
        assert "模拟下载失败" in row["error"]

    assert len(dl.calls) == 3
    # 第 4 轮：attempts 已达上限，不再重试
    res4 = sched.run_round()
    assert res4.failed == [] and res4.completed == []
    assert len(dl.calls) == 3
    assert store.items_by_watch(wid)[0]["status"] == "failed"


def test_failed_then_success_clears_error(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV_FLAKY", "偶发失败", created=100)
    wid = store.add_watch("up", "1", "测试UP")
    dl = FakeDownloader(fail_times=1)
    sched, _captured, _dl = build_scheduler(store, cfg, client, data_dir, downloader=dl)

    res1 = sched.run_round()
    assert len(res1.failed) == 1
    row = store.items_by_watch(wid)[0]
    assert row["status"] == "failed" and row["attempts"] == 1

    res2 = sched.run_round()
    assert len(res2.completed) == 1 and res2.failed == []
    row = store.items_by_watch(wid)[0]
    assert row["status"] == "done" and row["error"] == ""
    assert row["attempts"] == 1
    assert row["downloaded_at"]


def test_scan_only_enqueues_without_download(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV1AAAAAAAA1", "视频", created=100, pages=2)
    wid = store.add_watch("up", "1", "测试UP")
    sched, _captured, dl = build_scheduler(store, cfg, client, data_dir)

    res = sched.run_round(scan_only=True)
    assert res.enqueued == 2 and res.completed == []
    assert dl.calls == []
    assert {r["status"] for r in store.items_by_watch(wid)} == {"pending"}

    res2 = sched.run_round()
    assert res2.enqueued == 0 and len(res2.completed) == 2
    assert len(dl.calls) == 2


def test_login_required_during_download_stops_remaining(store, cfg, data_dir):
    cfg["download"]["concurrency"] = 1
    client = FakeClient()
    client.add_space_video(1, "BV_A", "A", created=100)
    client.add_space_video(1, "BV_B", "B", created=200)
    wid = store.add_watch("up", "1", "测试UP")

    class LoginFailDownloader(FakeDownloader):
        def __call__(self, watch, item):
            self.calls.append({"bvid": item["bvid"]})
            raise LoginRequired("请先登录")

    dl = LoginFailDownloader()
    sched, _captured, _dl = build_scheduler(store, cfg, client, data_dir, downloader=dl)
    res = sched.run_round()
    assert len(dl.calls) == 1
    assert len(res.failed) == 1 and res.failed[0]["attempts"] == 1
    assert "需要登录" in res.aborted
    statuses = sorted(r["status"] for r in store.items_by_watch(wid))
    assert statuses == ["failed", "pending"]


def test_rate_limited_during_scan_aborts_round(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV_A", "A", created=100)
    client.add_space_video(2, "BV_B", "B", created=100)
    client.raise_space = RateLimited("触发风控（-352）")
    store.add_watch("up", "1", "UP1")
    store.add_watch("up", "2", "UP2")
    sched, _captured, dl = build_scheduler(store, cfg, client, data_dir)

    res = sched.run_round()
    assert len(res.errors) == 1 and "风控" in res.errors[0]
    assert "风控" in res.aborted
    assert len(client.space_calls) == 1  # 风控后不再请求下一个 watch
    assert dl.calls == []


def test_empty_round_and_disabled_watch(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV_A", "A", created=100)
    wid = store.add_watch("up", "1", "停用的UP")
    store.set_watch_enabled(wid, False)
    sched, _captured, dl = build_scheduler(store, cfg, client, data_dir)

    res = sched.run_round()
    assert res.watches == 0 and res.enqueued == 0 and client.space_calls == []
    assert len(sched.run_round.__self__.store.items_to_download(3)) == 0


def test_webhook_not_sent_without_url(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV1AAAAAAAA1", "视频", created=100)
    store.add_watch("up", "1", "测试UP")
    sched, captured, _dl = build_scheduler(store, cfg, client, data_dir)
    res = sched.run_round()
    assert len(res.completed) == 1
    assert captured == []


def test_webhook_failure_does_not_break_round(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV1AAAAAAAA1", "视频", created=100)
    store.add_watch("up", "1", "测试UP")
    cfg["notify"]["webhook_url"] = "http://example.invalid/hook"

    def bad_webhook(url, payload):
        return False, "HTTP 500"

    sched = Scheduler(store, cfg, client=client, data_dir=data_dir,
                      downloader=FakeDownloader(), webhook=bad_webhook)
    res = sched.run_round()
    assert len(res.completed) == 1
    assert res.errors == []


# --------------------------------------------------------------------------
# 输出路径 / 命名模板 / 下载流水线
# --------------------------------------------------------------------------

def _item(**kw):
    base = {
        "id": 1, "watch_id": 1, "bvid": "BV1AAAAAAAA1", "aid": 1, "cid": 123,
        "page": 1, "parts": 1, "title": "标题", "part": "标题",
        "up_name": "某UP", "cover": "", "pubdate": 1700000000, "duration": 60,
    }
    base.update(kw)
    return base


def test_output_path_default_single_and_multipart(store, cfg, data_dir):
    wid = store.add_watch("up", "1", "测试UP")
    watch = store.get_watch(wid)
    sched = Scheduler(store, cfg, client=FakeClient(), data_dir=data_dir)

    single = sched.output_path(watch, _item(title="标题/带:非法?字符"))
    assert single == data_dir / "downloads" / "测试UP" / "标题_带_非法_字符.mp4"

    # 多P：默认模板没有 {p}/{part} → 自动追加 /{p} {part}
    multi = sched.output_path(watch, _item(title="多P视频", parts=3, page=2, part="第二段"))
    assert multi == data_dir / "downloads" / "测试UP" / "多P视频" / "2 第二段.mp4"


def test_output_path_custom_template_and_safety(store, cfg, data_dir):
    wid = store.add_watch("up", "1", "测试UP")
    watch = store.get_watch(wid)
    sched = Scheduler(store, cfg, client=FakeClient(), data_dir=data_dir)

    cfg["download"]["template"] = "{date} {up} - {title} [{bvid}]"
    date = datetime.datetime.fromtimestamp(1700000000).strftime("%Y-%m-%d")
    p = sched.output_path(watch, _item(title="标题", up_name="某UP"))
    assert p == data_dir / "downloads" / "测试UP" / ("%s 某UP - 标题 [BV1AAAAAAAA1].mp4" % date)

    # 模板里的 .. / 绝对路径片段不会逃出 watch 目录
    cfg["download"]["template"] = "../../{title}"
    p2 = sched.output_path(watch, _item(title="标题"))
    root = (data_dir / "downloads" / "测试UP").resolve()
    assert str(p2.resolve()).startswith(str(root))

    # 容器 mkv
    cfg["download"]["template"] = "{bvid}"
    cfg["download"]["container"] = "mkv"
    p3 = sched.output_path(watch, _item())
    assert p3.name == "BV1AAAAAAAA1.mkv"


class StreamClient(FakeClient):
    """在 FakeClient 基础上补齐 get_streams / download_file / 附属文件。"""

    def __init__(self):
        super().__init__()
        self.stream_calls = []
        self.downloads = []
        self.extras = []

    def get_streams(self, bvid=None, cid=None, **kw):
        self.stream_calls.append((bvid, cid))
        return {
            "videos": [
                {"id": 80, "codec": "hevc", "url": "http://v/hevc-80", "bandwidth": 1},
                {"id": 64, "codec": "avc", "url": "http://v/avc-64", "bandwidth": 1},
                {"id": 80, "codec": "avc", "url": "http://v/avc-80", "bandwidth": 1},
            ],
            "audios": [
                {"id": 30216, "bandwidth": 10, "url": "http://a/64"},
                {"id": 30280, "bandwidth": 30, "url": "http://a/192"},
            ],
            "durl": "",
            "duration": 60,
        }

    def download_file(self, url, save_path, threads=8, referer="", **kw):
        self.downloads.append((url, save_path))
        path = Path(save_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"data:" + url.encode("utf-8"))
        return "ok"

    def fetch_danmaku_xml(self, cid, save_path):
        Path(save_path).write_text("<i></i>", encoding="utf-8")
        self.extras.append(("danmaku", cid))
        return save_path

    def fetch_subtitle(self, bvid, cid, save_path, aid=None):
        Path(save_path).write_text("1\n", encoding="utf-8")
        self.extras.append(("subtitle", cid))
        return save_path

    def fetch_cover(self, url, save_path):
        Path(save_path).write_text("jpg", encoding="utf-8")
        self.extras.append(("cover", url))
        return save_path


def test_download_item_pipeline_with_fake_streams(store, cfg, data_dir, monkeypatch):
    wid = store.add_watch("up", "1", "测试UP")
    watch = store.get_watch(wid)
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=0, page=1, title="标题",
                         part="标题", up_name="某UP", cover="http://c/cover.jpg",
                         pubdate=1700000000)
    cfg["download"]["quality"] = 80
    cfg["download"]["codec"] = "avc"
    client = StreamClient()

    merge_calls = []

    def fake_merge(video_path, audio_path, out_path, container="mp4", extra_inputs=None):
        merge_calls.append({"video": video_path, "audio": audio_path,
                            "out": out_path, "container": container})
        assert Path(video_path).is_file()
        if audio_path:
            assert Path(audio_path).is_file()
        Path(out_path).write_bytes(b"merged")
        return True, "ok"

    monkeypatch.setattr(BiliClient, "merge", staticmethod(fake_merge))
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)

    item = store.get_item(iid)
    out = sched.download_item(watch, item)

    # cid 从 pagelist 补全并写回账本
    assert client.pagelist_calls == ["BV1AAAAAAAA1"]
    assert store.get_item(iid)["cid"] != 0
    assert client.stream_calls == [("BV1AAAAAAAA1", store.get_item(iid)["cid"])]
    # 选流：qn=80 里优先 avc；音频取最高码率 30280
    assert [u for u, _ in client.downloads] == ["http://v/avc-80", "http://a/192"]
    assert len(merge_calls) == 1
    assert merge_calls[0]["audio"] is not None
    assert merge_calls[0]["out"] == out == str(data_dir / "downloads" / "测试UP" / "标题.mp4")
    assert Path(out).read_bytes() == b"merged"
    # 临时流文件已清理
    assert not Path(out + ".video.m4s").exists()
    assert not Path(out + ".audio.m4s").exists()
    # 附属文件与视频同目录同名
    stem = str(Path(out).with_suffix(""))
    assert Path(stem + ".danmaku.xml").is_file()
    assert Path(stem + ".srt").is_file()
    assert Path(stem + ".cover.jpg").is_file()
    assert ("danmaku", store.get_item(iid)["cid"]) in client.extras

    # 成品已存在时再次下载：不重新取流/下载，直接复用并补附属文件
    n_dl, n_stream = len(client.downloads), len(client.stream_calls)
    res = sched.run_round()
    assert len(res.completed) == 1
    assert len(client.downloads) == n_dl
    assert len(client.stream_calls) == n_stream
    assert store.get_item(iid)["status"] == "done"


def test_download_item_durl_fallback(store, cfg, data_dir, monkeypatch):
    wid = store.add_watch("up", "1", "测试UP")
    watch = store.get_watch(wid)
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=123, page=1, title="老视频")
    client = StreamClient()

    def durl_streams(bvid=None, cid=None, **kw):
        return {"videos": [], "audios": [], "durl": "http://durl/mp4", "duration": 10}

    client.get_streams = durl_streams
    cfg["download"]["danmaku"] = False
    cfg["download"]["subtitle"] = False
    cfg["download"]["cover"] = False
    called = []

    def fail_merge(*a, **k):
        called.append(1)
        return False, "should not be called"

    monkeypatch.setattr(BiliClient, "merge", staticmethod(fail_merge))
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)
    out = sched.download_item(watch, store.get_item(iid))
    assert called == []
    assert client.downloads == [("http://durl/mp4", out)]
    assert Path(out).is_file()


def test_download_item_no_stream_raises(store, cfg, data_dir):
    wid = store.add_watch("up", "1", "测试UP")
    watch = store.get_watch(wid)
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=123, page=1, title="坏视频")
    client = StreamClient()
    client.get_streams = lambda bvid=None, cid=None, **kw: {"videos": [], "audios": [], "durl": ""}
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)
    with pytest.raises(BiliError) as ei:
        sched.download_item(watch, store.get_item(iid))
    assert "没有可用的视频流" in str(ei.value)
