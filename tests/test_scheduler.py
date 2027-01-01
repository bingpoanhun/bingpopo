import datetime
import json
from pathlib import Path

import pytest

from bingpopo.core import BiliClient, BiliError, LoginRequired, RateLimited
from bingpopo.scheduler import Scheduler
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


def _archive_dir(data_dir, watch_name, title, bvid, pubdate):
    dt = datetime.datetime.fromtimestamp(pubdate)
    return (data_dir / "downloads" / watch_name / dt.strftime("%Y-%m")
            / ("%s %s [%s]" % (dt.strftime("%Y-%m-%d"), title, bvid)))


def test_output_path_default_archive_layout(store, cfg, data_dir):
    wid = store.add_watch("up", "1", "测试UP")
    watch = store.get_watch(wid)
    sched = Scheduler(store, cfg, client=FakeClient(), data_dir=data_dir)
    dt = datetime.datetime.fromtimestamp(1700000000)

    # 单P：<downloads>/<watch>/<YYYY-MM>/<YYYY-MM-DD> <标题> [<bvid>]/<标题>.mp4
    single = sched.output_path(watch, _item(title="标题/带:非法?字符"))
    assert single == (data_dir / "downloads" / "测试UP" / dt.strftime("%Y-%m")
                      / ("%s 标题_带_非法_字符 [BV1AAAAAAAA1]" % dt.strftime("%Y-%m-%d"))
                      / "标题_带_非法_字符.mp4")

    # 多P：同一期文件夹内 P{p:02d} {part}.mp4
    multi = sched.output_path(watch, _item(title="多P视频", parts=3, page=2, part="第二段"))
    assert multi == _archive_dir(data_dir, "测试UP", "多P视频", "BV1AAAAAAAA1", 1700000000) / "P02 第二段.mp4"
    multi1 = sched.output_path(watch, _item(title="多P视频", parts=3, page=1, part="第一段"))
    assert multi1.parent == multi.parent
    assert multi1.name == "P01 第一段.mp4"

    # 三个时间占位符来自 pubdate（本地时间）
    assert sched._template_ctx(watch, _item())["year"] == dt.strftime("%Y")
    assert sched._template_ctx(watch, _item())["month"] == dt.strftime("%m")
    assert sched._template_ctx(watch, _item())["day"] == dt.strftime("%d")


def test_output_path_custom_template_and_safety(store, cfg, data_dir):
    wid = store.add_watch("up", "1", "测试UP")
    watch = store.get_watch(wid)
    sched = Scheduler(store, cfg, client=FakeClient(), data_dir=data_dir)

    cfg["download"]["template"] = "{date} {up} - {title} [{bvid}]"
    date = datetime.datetime.fromtimestamp(1700000000).strftime("%Y-%m-%d")
    p = sched.output_path(watch, _item(title="标题", up_name="某UP"))
    assert p == (data_dir / "downloads" / "测试UP" / ("%s 某UP - 标题 [BV1AAAAAAAA1]" % date)
                 / "标题.mp4")

    # 模板里的 .. / 绝对路径片段不会逃出 watch 目录
    cfg["download"]["template"] = "../../{title}"
    p2 = sched.output_path(watch, _item(title="标题"))
    root = (data_dir / "downloads" / "测试UP").resolve()
    assert str(p2.resolve()).startswith(str(root))

    # 容器 mkv：默认文件名仍是 {title}
    cfg["download"]["template"] = "{bvid}"
    cfg["download"]["container"] = "mkv"
    p3 = sched.output_path(watch, _item())
    assert p3.parent == data_dir / "downloads" / "测试UP" / "BV1AAAAAAAA1"
    assert p3.name == "标题.mkv"

    # 显式 filename 模板 + 格式化占位符 {p:02d} + {year}/{month}/{day}
    cfg["download"]["template"] = "{year}/{month}"
    cfg["download"]["filename"] = "{day}-P{p:02d} {title}"
    cfg["download"]["container"] = "mp4"
    dt = datetime.datetime.fromtimestamp(1700000000)
    p4 = sched.output_path(watch, _item(title="标题", parts=2, page=3, part="x"))
    assert p4 == (data_dir / "downloads" / "测试UP" / dt.strftime("%Y") / dt.strftime("%m")
                  / ("%s-P03 标题.mp4" % dt.strftime("%d")))

    # 空 template = 直接放在 watch 根目录
    cfg["download"]["template"] = ""
    cfg["download"]["filename"] = ""
    p5 = sched.output_path(watch, _item(title="标题"))
    assert p5 == data_dir / "downloads" / "测试UP" / "标题.mp4"


def test_output_path_multipart_junk_part_name_falls_back_to_pnn(store, cfg, data_dir):
    wid = store.add_watch("up", "1", "测试UP")
    watch = store.get_watch(wid)
    sched = Scheduler(store, cfg, client=FakeClient(), data_dir=data_dir)
    folder = _archive_dir(data_dir, "测试UP", "帮不帮？", "BV1ujNV6qEXg", 1700000000)

    junk_parts = [
        "video_9d999842-78bb-4f2d-b7aa-b68276372a35_mu0-1hc-6tx4k-7sk",
        "9d999842-78bb-4f2d-b7aa-b68276372a35",
        "9d99984278bb4f2db7aab68276372a35",
        "a8f3k2m9x7q1w5e4r6t0",
        "1",
        "   ",
        "帮不帮？",   # 与视频标题相同
    ]
    for i, part in enumerate(junk_parts, 1):
        p = sched.output_path(watch, _item(title="帮不帮？", bvid="BV1ujNV6qEXg",
                                           parts=10, page=i, part=part))
        assert p == folder / ("P%02d.mp4" % i), part

    # 正常自定义分P名仍保留 P{NN} {part}
    p = sched.output_path(watch, _item(title="帮不帮？", bvid="BV1ujNV6qEXg",
                                       parts=10, page=2, part="幕后花絮"))
    assert p == folder / "P02 幕后花絮.mp4"
    # 显式 filename 模板不受自动规则影响
    cfg["download"]["filename"] = "P{p:02d}-{part}"
    p2 = sched.output_path(watch, _item(title="帮不帮？", bvid="BV1ujNV6qEXg",
                                        parts=10, page=2, part="幕后花絮"))
    assert p2 == folder / "P02-幕后花絮.mp4"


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
                         part="标题", up_name="某UP", up_mid=1, aid=12345,
                         cover="http://c/cover.jpg", pubdate=1700000000, duration=60)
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
    folder = _archive_dir(data_dir, "测试UP", "标题", "BV1AAAAAAAA1", 1700000000)

    # 归档布局：.../<YYYY-MM>/<YYYY-MM-DD> 标题 [BV]/标题.mp4
    assert Path(out) == folder / "标题.mp4"
    # cid 从 pagelist 补全并写回账本
    cid = store.get_item(iid)["cid"]
    assert client.pagelist_calls == ["BV1AAAAAAAA1"] and cid != 0
    assert client.stream_calls == [("BV1AAAAAAAA1", cid)]
    # 选流：qn=80 里优先 avc；音频取最高码率 30280
    assert [u for u, _ in client.downloads] == ["http://v/avc-80", "http://a/192"]
    assert len(merge_calls) == 1
    assert merge_calls[0]["audio"] is not None
    assert merge_calls[0]["out"] == out
    assert Path(out).read_bytes() == b"merged"
    # 临时流文件已清理
    assert not Path(out + ".video.m4s").exists()
    assert not Path(out + ".audio.m4s").exists()
    # 附属文件与视频同目录同名
    stem = str(Path(out).with_suffix(""))
    assert Path(stem + ".danmaku.xml").is_file()
    assert Path(stem + ".srt").is_file()
    assert Path(stem + ".cover.jpg").is_file()
    assert ("danmaku", cid) in client.extras

    # info.json：单P 时页字段平铺到顶层，同时保留 pages 数组
    info_path = folder / "info.json"
    assert info_path.is_file()
    info = json.loads(info_path.read_text(encoding="utf-8"))
    assert info["bvid"] == "BV1AAAAAAAA1"
    assert info["aid"] == 12345
    assert info["cid"] == cid
    assert info["page"] == 1 and info["parts"] == 1
    assert info["part"] == "标题" and info["title"] == "标题"
    assert info["up"] == {"name": "某UP", "mid": 1}
    assert info["watch"] == {"id": wid, "name": "测试UP", "kind": "up"}
    assert info["url"] == "https://www.bilibili.com/video/BV1AAAAAAAA1"
    assert info["pubdate"] == 1700000000 and info["pubdate_text"]
    assert info["duration"] == 60
    assert info["file"] == "标题.mp4"
    assert info["downloaded_at"] and info["fetched_at"] and info["updated_at"]
    assert info["stream"]["video"]["quality"] == 80
    assert info["stream"]["video"]["codec"] == "avc"
    assert info["stream"]["audio"]["id"] == 30280
    assert info["extras"] == {"danmaku": "标题.danmaku.xml",
                              "subtitle": "标题.srt",
                              "cover": "标题.cover.jpg"}
    assert len(info["pages"]) == 1 and info["pages"][0]["cid"] == cid
    assert info["cover"] == "http://c/cover.jpg"

    # 成品已存在时再次下载：不重新取流/下载，直接复用并补齐 info.json
    n_dl, n_stream = len(client.downloads), len(client.stream_calls)
    res = sched.run_round()
    assert len(res.completed) == 1
    assert len(client.downloads) == n_dl
    assert len(client.stream_calls) == n_stream
    assert store.get_item(iid)["status"] == "done"
    # 本轮账本有变化 → 重写了 watch 根目录的 索引.md
    index_path = data_dir / "downloads" / "测试UP" / "索引.md"
    assert index_path.is_file()
    index_text = index_path.read_text(encoding="utf-8")
    assert "# 测试UP · 追更索引" in index_text
    assert "| 日期 | 标题 | BV | 状态 |" in index_text
    assert "| %s | 标题 | BV1AAAAAAAA1 | 已下 |" % datetime.datetime.fromtimestamp(
        1700000000).strftime("%Y-%m-%d") in index_text
    assert "已消失（本地留底）" in index_text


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


# --------------------------------------------------------------------------
# 音频模式：只下音频（.m4a）+ 封面，不取视频流、不 merge
# --------------------------------------------------------------------------

def test_output_path_audio_only_uses_m4a(store, cfg, data_dir):
    sched = Scheduler(store, cfg, client=FakeClient(), data_dir=data_dir)
    wa = store.get_watch(store.add_watch("up", "1", "音频UP", audio_only=True))
    wv = store.get_watch(store.add_watch("up", "2", "视频UP"))
    folder = _archive_dir(data_dir, "音频UP", "标题", "BV1AAAAAAAA1", 1700000000)

    # 单P：{title}.m4a；同名视频 watch 仍 .mp4（互不影响）
    assert sched.output_path(wa, _item(title="标题")) == folder / "标题.m4a"
    assert sched.output_path(wv, _item(title="标题")) == _archive_dir(
        data_dir, "视频UP", "标题", "BV1AAAAAAAA1", 1700000000) / "标题.mp4"

    # 多P：仍按 P{p:02d} {part} 规则，扩展名 .m4a；乱名分P只留 P{NN}.m4a
    assert sched.output_path(wa, _item(title="标题", parts=2, page=2, part="第二段")) == \
        folder / "P02 第二段.m4a"
    assert sched.output_path(wa, _item(title="标题", parts=2, page=1, part="标题")) == \
        folder / "P01.m4a"

    # 容器设为 mkv 也不影响音频模式：固定 .m4a
    cfg["download"]["container"] = "mkv"
    assert sched.output_path(wa, _item(title="标题")).name == "标题.m4a"
    # 文件名模板里写了视频扩展名 → 替换成 .m4a（不会出现 标题.mp4.m4a）
    cfg["download"]["filename"] = "{title}.mp4"
    assert sched.output_path(wa, _item(title="标题")).name == "标题.m4a"
    cfg["download"]["filename"] = "{title}.mkv"
    assert sched.output_path(wa, _item(title="标题")).name == "标题.m4a"
    # 视频 watch 的显式模板行为不变
    cfg["download"]["filename"] = "{title}"
    assert sched.output_path(wv, _item(title="标题")).name == "标题.mkv"


def test_audio_only_download_skips_video_and_merge(store, cfg, data_dir, monkeypatch):
    wid = store.add_watch("up", "1", "测试UP", audio_only=True)
    watch = store.get_watch(wid)
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=0, page=1, title="标题",
                         part="标题", up_name="某UP", up_mid=1, aid=12345,
                         cover="http://c/cover.jpg", pubdate=1700000000, duration=60)
    cfg["download"]["quality"] = 80
    cfg["download"]["codec"] = "avc"
    client = StreamClient()
    merge_calls = []

    def fake_merge(*a, **k):
        merge_calls.append((a, k))
        return False, "音频模式不应调用 merge"

    monkeypatch.setattr(BiliClient, "merge", staticmethod(fake_merge))
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)

    out = sched.download_item(watch, store.get_item(iid))
    folder = _archive_dir(data_dir, "测试UP", "标题", "BV1AAAAAAAA1", 1700000000)

    # 输出 .m4a；没有 merge、没有任何视频流下载
    assert Path(out) == folder / "标题.m4a"
    assert merge_calls == []
    assert [u for u, _ in client.downloads] == ["http://a/192"]  # pick_audio 取最高码率 30280
    assert client.downloads[0][1] == out
    assert Path(out).read_bytes() == b"data:http://a/192"
    assert not Path(out + ".video.m4s").exists() and not Path(out + ".audio.m4s").exists()
    # cid 仍从 pagelist 补全并写回账本
    cid = store.get_item(iid)["cid"]
    assert cid != 0 and client.stream_calls == [("BV1AAAAAAAA1", cid)]
    # 音频模式跳过弹幕/字幕，封面照下
    assert client.extras == [("cover", "http://c/cover.jpg")]
    stem = str(folder / "标题")
    assert Path(stem + ".cover.jpg").is_file()
    assert not Path(stem + ".danmaku.xml").exists() and not Path(stem + ".srt").exists()

    # info.json：mode=audio_only + 只有 audio 流信息（含 codec/format）+ 文件名 .m4a
    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert info["mode"] == "audio_only"
    assert info["file"] == "标题.m4a"
    assert info["stream"] == {"audio": {"id": 30280, "bandwidth": 30,
                                         "codec": "aac", "format": "m4a"}}
    assert "video" not in info["stream"]
    assert info["extras"] == {"cover": "标题.cover.jpg"}
    assert info["pages"][0]["mode"] == "audio_only"
    assert info["pages"][0]["file"] == "标题.m4a"

    # 再跑一轮（成品已存在）：直接复用，不再取流/下载，状态置 done、索引照写
    res = sched.run_round()
    assert len(res.completed) == 1 and res.failed == []
    assert [u for u, _ in client.downloads] == ["http://a/192"]
    assert len(client.stream_calls) == 1
    assert store.get_item(iid)["status"] == "done"
    assert store.get_item(iid)["file_path"] == out
    info2 = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert info2["mode"] == "audio_only"
    assert info2["stream"] == {"audio": {"id": 30280, "bandwidth": 30,
                                        "codec": "aac", "format": "m4a"}}  # 复用时保留选流信息
    index_text = (data_dir / "downloads" / "测试UP" / "索引.md").read_text(encoding="utf-8")
    assert "模式：仅音频" in index_text
    assert "| 标题 | BV1AAAAAAAA1 | 已下 |" in index_text


def test_audio_only_audio_quality_preference(store, cfg, data_dir):
    wid = store.add_watch("up", "1", "测试UP", audio_only=True)
    watch = store.get_watch(wid)
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=123, page=1, title="挑音质",
                         cover="http://c/x.jpg", pubdate=1700000000)
    cfg["download"]["audio_quality"] = 30216
    client = StreamClient()
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)
    out = sched.download_item(watch, store.get_item(iid))
    assert [u for u, _ in client.downloads] == ["http://a/64"]
    info = json.loads((Path(out).parent / "info.json").read_text(encoding="utf-8"))
    assert info["stream"]["audio"]["id"] == 30216


def test_audio_only_multipart_each_page_m4a_and_info(store, cfg, data_dir, monkeypatch):
    wid = store.add_watch("up", "1", "音频UP", audio_only=True)
    watch = store.get_watch(wid)
    i1 = store.add_item(wid, "BV1AAAAAAAA1", cid=11, page=1, parts=2, title="两P音频",
                        part="第一段", up_name="某UP", up_mid=1, aid=42,
                        pubdate=1700000000, duration=30, cover="http://c/x.jpg")
    i2 = store.add_item(wid, "BV1AAAAAAAA1", cid=22, page=2, parts=2, title="两P音频",
                        part="第二段", up_name="某UP", up_mid=1, aid=42,
                        pubdate=1700000000, duration=40, cover="http://c/x.jpg")
    client = StreamClient()

    def fail_merge(*a, **k):
        raise AssertionError("音频模式不应 merge")

    monkeypatch.setattr(BiliClient, "merge", staticmethod(fail_merge))
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)

    out1 = sched.download_item(watch, store.get_item(i1))
    out2 = sched.download_item(watch, store.get_item(i2))
    folder = _archive_dir(data_dir, "音频UP", "两P音频", "BV1AAAAAAAA1", 1700000000)
    assert Path(out1) == folder / "P01 第一段.m4a"
    assert Path(out2) == folder / "P02 第二段.m4a"
    # 每 P 各下一次音频流（2 次，无视频流）
    assert [u for u, _ in client.downloads] == ["http://a/192", "http://a/192"]

    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert info["mode"] == "audio_only"
    assert [p["file"] for p in info["pages"]] == ["P01 第一段.m4a", "P02 第二段.m4a"]
    assert [p["mode"] for p in info["pages"]] == ["audio_only", "audio_only"]
    assert all(p["stream"] == {"audio": {"id": 30280, "bandwidth": 30,
                                         "codec": "aac", "format": "m4a"}}
               for p in info["pages"])
    assert [p["extras"] for p in info["pages"]] == [
        {"cover": "P01 第一段.cover.jpg"}, {"cover": "P02 第二段.cover.jpg"}]
    # 每 P 自己的封面，不抓弹幕/字幕
    assert Path(str(folder / "P01 第一段") + ".cover.jpg").is_file()
    assert Path(str(folder / "P02 第二段") + ".cover.jpg").is_file()
    assert not list(folder.glob("*.danmaku.xml")) and not list(folder.glob("*.srt"))


def test_audio_only_durl_fallback_extracts_audio(store, cfg, data_dir, monkeypatch):
    """老视频没有 DASH 音频流、只有合成流（durl）：下合成流后用 ffmpeg 只抽音轨（不重编码）。"""
    wid = store.add_watch("up", "1", "测试UP", audio_only=True)
    watch = store.get_watch(wid)
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=123, page=1, title="老视频",
                         cover="http://c/old.jpg")
    client = StreamClient()
    client.get_streams = lambda bvid=None, cid=None, **kw: {
        "videos": [{"id": 32, "codec": "avc", "url": "http://v/32", "bandwidth": 1}],
        "audios": [], "durl": "http://durl/mp4", "duration": 10,
    }
    calls = []

    def fake_merge(video_path, audio_path, out_path, container="mp4", extra_inputs=None):
        calls.append({"video": video_path, "audio": audio_path, "out": out_path,
                      "container": container})
        assert video_path is None  # 只抽音轨，不封装视频
        assert Path(audio_path).read_bytes() == b"data:http://durl/mp4"
        Path(out_path).write_bytes(b"extracted-audio")
        return True, "ok"

    monkeypatch.setattr(BiliClient, "merge", staticmethod(fake_merge))
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)
    out = sched.download_item(watch, store.get_item(iid))

    assert out.endswith(".m4a") and Path(out).read_bytes() == b"extracted-audio"
    assert len(calls) == 1 and calls[0]["out"] == out and calls[0]["container"] == "mp4"
    # 视频流没被下载；只下了 durl 合成流到临时文件
    assert [u for u, _ in client.downloads] == ["http://durl/mp4"]
    assert client.downloads[0][1] == out + ".durl.mp4"
    assert not Path(out + ".durl.mp4").exists()  # 临时文件已清理
    info = json.loads((Path(out).parent / "info.json").read_text(encoding="utf-8"))
    assert info["mode"] == "audio_only" and "stream" not in info
    assert info["extras"] == {"cover": "老视频.cover.jpg"}


def test_audio_only_without_any_audio_raises(store, cfg, data_dir):
    wid = store.add_watch("up", "1", "测试UP", audio_only=True)
    watch = store.get_watch(wid)
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=123, page=1, title="只有视频")
    client = StreamClient()
    client.get_streams = lambda bvid=None, cid=None, **kw: {
        "videos": [{"id": 80, "codec": "avc", "url": "http://v/80", "bandwidth": 1}],
        "audios": [], "durl": "", "duration": 10,
    }
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)
    with pytest.raises(BiliError) as ei:
        sched.download_item(watch, store.get_item(iid))
    assert "没有可用的音频流" in str(ei.value)
    assert client.downloads == []
    assert store.get_item(iid)["status"] == "pending"  # download_item 本身不改状态，由调度层记账


# --------------------------------------------------------------------------
# 默认基线（pending）与索引.md / info.json
# --------------------------------------------------------------------------

def test_up_pending_baseline_first_poll_records_and_enqueues_nothing(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV_OLD1", "旧1", created=100)
    client.add_space_video(1, "BV_OLD2", "旧2", created=200)
    wid = store.add_watch("up", "1", "测试UP", baseline=json.dumps({"pending": True}))
    sched, _captured, dl = build_scheduler(store, cfg, client, data_dir)

    res = sched.run_round()
    assert res.enqueued == 0 and dl.calls == []
    assert store.count_items(wid) == 0
    baseline = json.loads(store.get_watch(wid)["baseline"])
    assert baseline == {"pubdate": 200, "bvid": "BV_OLD2"}

    # 基线建立后，新投稿才入队
    client.add_space_video(1, "BV_NEW", "新视频", created=300)
    res2 = sched.run_round()
    assert [r["bvid"] for r in res2.new_items] == ["BV_NEW"]
    assert [r["bvid"] for r in res2.completed] == ["BV_NEW"]


def test_up_pending_baseline_empty_channel_then_first_video_is_new(store, cfg, data_dir):
    client = FakeClient()
    wid = store.add_watch("up", "1", "新UP", baseline=json.dumps({"pending": True}))
    sched, _captured, _dl = build_scheduler(store, cfg, client, data_dir)
    res = sched.run_round()
    assert res.enqueued == 0
    assert json.loads(store.get_watch(wid)["baseline"]) == {"pubdate": 0, "bvid": ""}

    client.add_space_video(1, "BV_FIRST", "首个投稿", created=500)
    res2 = sched.run_round()
    assert [r["bvid"] for r in res2.new_items] == ["BV_FIRST"]


def test_fav_pending_baseline_records_bvids_no_download(store, cfg, data_dir):
    client = FakeClient()
    client.add_fav(7, "BV_A", "旧A")
    client.add_fav(7, "BV_B", "旧B")
    wid = store.add_watch("fav", "7", "收藏夹", baseline=json.dumps({"pending": True}))
    sched, _captured, dl = build_scheduler(store, cfg, client, data_dir)

    res = sched.run_round()
    assert res.enqueued == 0 and dl.calls == [] and store.count_items(wid) == 0
    baseline = json.loads(store.get_watch(wid)["baseline"])
    assert set(baseline["bvids"]) == {"BV_A", "BV_B"}

    client.add_fav(7, "BV_C", "新C")
    res2 = sched.run_round()
    assert [r["bvid"] for r in res2.new_items] == ["BV_C"]
    # 基线里的旧收藏不会被当作新条目
    assert all(r["bvid"] != "BV_A" for r in res2.new_items)


def test_fav_pending_baseline_incomplete_stays_pending(store, cfg, data_dir):
    client = FakeClient()
    for i in range(3):
        client.add_fav(7, "BV_%d" % i)
    cfg["poll"]["fav_page_size"] = 1
    cfg["poll"]["max_fav_pages"] = 1
    wid = store.add_watch("fav", "7", "收藏夹", baseline=json.dumps({"pending": True}))
    sched, _captured, _dl = build_scheduler(store, cfg, client, data_dir)

    res = sched.run_round()
    assert res.enqueued == 0 and store.count_items(wid) == 0
    assert json.loads(store.get_watch(wid)["baseline"]) == {"pending": True}

    cfg["poll"]["max_fav_pages"] = 10
    res2 = sched.run_round()
    assert res2.enqueued == 0 and store.count_items(wid) == 0
    assert len(json.loads(store.get_watch(wid)["baseline"])["bvids"]) == 3


def test_index_written_only_when_round_changes_something(store, cfg, data_dir, monkeypatch):
    from bingpopo import archive

    calls = []
    orig = archive.write_index

    def spy(watch, items, root, now=None):
        calls.append((watch["id"], len(items)))
        return orig(watch, items, root, now=now)

    monkeypatch.setattr(archive, "write_index", spy)
    client = FakeClient()
    client.add_space_video(1, "BV_A", "视频A", created=100)
    wid = store.add_watch("up", "1", "测试UP")
    sched, _captured, _dl = build_scheduler(store, cfg, client, data_dir)

    res1 = sched.run_round()   # 新入队 + 下载完成 → 有变化
    assert res1.changed_watches == {wid}
    assert calls == [(wid, 1)]
    index_path = data_dir / "downloads" / "测试UP" / "索引.md"
    assert index_path.is_file()

    res2 = sched.run_round()   # 无变化 → 不重写
    assert res2.changed_watches == set()
    assert len(calls) == 1

    client.add_space_video(1, "BV_B", "视频B", created=200)
    sched.run_round()
    assert calls[-1] == (wid, 2)
    assert len(calls) == 2


def test_index_lists_deleted_in_separate_section(store, cfg, data_dir):
    client = FakeClient()
    client.add_fav(7, "BV_KEEP", "留下的", pubdate=2000)
    client.add_fav(7, "BV_GONE", "被删的", pubdate=1000)
    store.add_watch("fav", "7", "我的收藏")
    sched, _captured, _dl = build_scheduler(store, cfg, client, data_dir)
    sched.run_round()

    client.favs[7] = [x for x in client.favs[7] if x["bvid"] != "BV_GONE"]
    res = sched.run_round()
    assert [r["bvid"] for r in res.deleted] == ["BV_GONE"]

    text = (data_dir / "downloads" / "我的收藏" / "索引.md").read_text(encoding="utf-8")
    active_part, gone_part = text.split("## 已消失（本地留底）", 1)
    assert "| BV_KEEP | 已下 |" in active_part
    assert "BV_GONE" not in active_part
    assert "| BV_GONE | 已消失 |" in gone_part
    assert "已消失 1" in text


def test_scan_only_writes_index_with_pending_items(store, cfg, data_dir):
    client = FakeClient()
    client.add_space_video(1, "BV1AAAAAAAA1", "待下视频", created=100, pages=2)
    store.add_watch("up", "1", "测试UP")
    sched, _captured, dl = build_scheduler(store, cfg, client, data_dir)

    res = sched.run_round(scan_only=True)
    assert res.enqueued == 2 and dl.calls == []
    text = (data_dir / "downloads" / "测试UP" / "索引.md").read_text(encoding="utf-8")
    assert "| 日期 | 标题 | BV | 状态 |" in text
    assert "待下 2" in text
    assert text.count("| 待下 |") == 2
    assert "BV1AAAAAAAA1" in text
    assert "P01" in text and "P02" in text


def test_multipart_download_merges_info_pages(store, cfg, data_dir, monkeypatch):
    wid = store.add_watch("up", "1", "测试UP")
    watch = store.get_watch(wid)
    i1 = store.add_item(wid, "BV1AAAAAAAA1", cid=11, page=1, parts=2, title="两P视频",
                        part="第一段", up_name="某UP", up_mid=1, aid=42,
                        pubdate=1700000000, duration=30)
    i2 = store.add_item(wid, "BV1AAAAAAAA1", cid=22, page=2, parts=2, title="两P视频",
                        part="第二段", up_name="某UP", up_mid=1, aid=42,
                        pubdate=1700000000, duration=40)
    client = StreamClient()

    def fake_merge(video_path, audio_path, out_path, container="mp4", extra_inputs=None):
        Path(out_path).write_bytes(b"merged")
        return True, "ok"

    monkeypatch.setattr(BiliClient, "merge", staticmethod(fake_merge))
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)

    out1 = sched.download_item(watch, store.get_item(i1))
    out2 = sched.download_item(watch, store.get_item(i2))
    folder = _archive_dir(data_dir, "测试UP", "两P视频", "BV1AAAAAAAA1", 1700000000)
    assert Path(out1) == folder / "P01 第一段.mp4"
    assert Path(out2) == folder / "P02 第二段.mp4"
    assert Path(out1).is_file() and Path(out2).is_file()
    # 两P 共处同一期文件夹，info.json 合并 pages
    assert out1 != out2
    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert info["bvid"] == "BV1AAAAAAAA1" and info["parts"] == 2
    assert "cid" not in info            # 多P 不平铺页字段
    assert [p["page"] for p in info["pages"]] == [1, 2]
    assert [p["cid"] for p in info["pages"]] == [11, 22]
    assert [p["file"] for p in info["pages"]] == ["P01 第一段.mp4", "P02 第二段.mp4"]
    assert info["pages"][0]["url"].endswith("?p=1")
    assert info["pages"][1]["url"].endswith("?p=2")
    assert info["pages"][1]["part"] == "第二段"
    assert info["pages"][1]["duration"] == 40


# --------------------------------------------------------------------------
# 音频模式：多音频格式（m4a 默认 / mp3 / flac）与按 codec 定扩展名
# --------------------------------------------------------------------------

def _audio_client(audios):
    """返回一个 StreamClient，audios 完全由测试指定（仍记录 get_streams 调用）。"""
    c = StreamClient()
    streams = {
        "videos": [{"id": 80, "codec": "avc", "url": "http://v/80", "bandwidth": 1}],
        "audios": audios, "durl": "", "duration": 60,
    }

    def get_streams(bvid=None, cid=None, **kw):
        c.stream_calls.append((bvid, cid))
        return streams

    c.get_streams = get_streams
    return c


def _audio_item(store, title="标题"):
    wid = store.add_watch("up", "1", "测试UP", audio_only=True)
    watch = store.get_watch(wid)
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=123, page=1, title=title,
                         cover="http://c/x.jpg", pubdate=1700000000, duration=60)
    return watch, iid


def test_output_path_audio_format_sets_extension(store, cfg, data_dir):
    sched = Scheduler(store, cfg, client=FakeClient(), data_dir=data_dir)
    wid = store.add_watch("up", "1", "音频UP", audio_only=True)
    wa = store.get_watch(wid)
    folder = _archive_dir(data_dir, "音频UP", "标题", "BV1AAAAAAAA1", 1700000000)

    # 默认 audio_format=m4a：与旧版一致
    assert sched.output_path(wa, _item(title="标题")) == folder / "标题.m4a"
    # mp3 / flac 档：默认扩展名跟着换，模板里写的视频扩展名也一起换
    cfg["download"]["audio_format"] = "mp3"
    assert sched.output_path(wa, _item(title="标题")) == folder / "标题.mp3"
    cfg["download"]["filename"] = "{title}.mp4"
    assert sched.output_path(wa, _item(title="标题")).name == "标题.mp3"
    cfg["download"]["filename"] = ""
    cfg["download"]["audio_format"] = "flac"
    assert sched.output_path(wa, _item(title="标题")).name == "标题.flac"
    # 下载时按音轨 codecs 显式传 audio_ext 优先于配置（如 m4a 档遇到 FLAC 音轨）
    cfg["download"]["audio_format"] = "m4a"
    assert sched.output_path(wa, _item(title="标题"), audio_ext=".flac").name == "标题.flac"
    # 视频 watch 不受 audio_format 影响
    wv = store.get_watch(store.add_watch("up", "2", "视频UP"))
    cfg["download"]["audio_format"] = "mp3"
    assert sched.output_path(wv, _item(title="标题")).name == "标题.mp4"


def test_audio_only_hi_res_flac_stream_saves_flac_without_transcode(store, cfg, data_dir, monkeypatch):
    """Hi-Res 无损音轨（codecs=flac）：m4a / flac 档都直接落 .flac，不调用转码。"""
    watch, iid = _audio_item(store, "无损音频")
    audios = [
        {"id": 30280, "bandwidth": 30, "codecs": "mp4a.40.2", "url": "http://a/aac"},
        {"id": 30251, "bandwidth": 200, "codecs": "flac", "url": "http://a/flac"},
    ]
    calls = []

    def fail_transcode(*a, **k):
        calls.append(a)
        raise AssertionError("Hi-Res FLAC 原流不应重编码")

    monkeypatch.setattr("bingpopo.scheduler.transcode_audio", fail_transcode)
    for fmt in ("m4a", "flac"):
        calls.clear()
        client = _audio_client(audios)
        cfg["download"]["audio_format"] = fmt
        sched = Scheduler(store, cfg, client=client, data_dir=data_dir)
        if fmt == "flac":
            # 清掉上一轮成品，验证两个档位都真实走下载路径
            for f in _archive_dir(data_dir, "测试UP", "无损音频", "BV1AAAAAAAA1", 1700000000).glob("无损音频.*"):
                f.unlink()
        out = sched.download_item(watch, store.get_item(iid))
        folder = _archive_dir(data_dir, "测试UP", "无损音频", "BV1AAAAAAAA1", 1700000000)
        assert Path(out) == folder / "无损音频.flac"
        assert calls == []
        # pick_audio 取最高码率 → 选的是 Hi-Res FLAC 那条
        assert [u for u, _ in client.downloads] == ["http://a/flac"]
        assert client.downloads[0][1] == out
        info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
        assert info["file"] == "无损音频.flac"
        assert info["stream"]["audio"]["id"] == 30251
        assert info["stream"]["audio"]["codecs"] == "flac"
        assert info["stream"]["audio"]["codec"] == "flac"
        assert info["stream"]["audio"]["format"] == "flac"

    # 复跑（成品 .flac 已存在）：默认 m4a 档先按 .m4a 找不到，取流后按 codecs 认出 .flac 已存在 → 复用
    cfg["download"]["audio_format"] = "m4a"
    client = _audio_client(audios)
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)
    out2 = sched.download_item(watch, store.get_item(iid))
    assert Path(out2).name == "无损音频.flac"
    assert client.downloads == []
    assert client.stream_calls == [("BV1AAAAAAAA1", 123)]


def test_audio_only_dolby_ec3_stream_saves_m4a(store, cfg, data_dir, monkeypatch):
    """杜比音轨（ec-3）落 .m4a（MP4 容器合法），m4a 档原流直存；info 写 codec=ec-3。"""
    watch, iid = _audio_item(store, "杜比音频")
    audios = [
        {"id": 30280, "bandwidth": 30, "codecs": "mp4a.40.2", "url": "http://a/aac"},
        {"id": 30250, "bandwidth": 300, "codecs": "ec-3", "url": "http://a/dolby"},
    ]
    monkeypatch.setattr("bingpopo.scheduler.transcode_audio",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应转码")))
    client = _audio_client(audios)
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)
    out = sched.download_item(watch, store.get_item(iid))
    folder = _archive_dir(data_dir, "测试UP", "杜比音频", "BV1AAAAAAAA1", 1700000000)
    assert Path(out) == folder / "杜比音频.m4a"
    assert [u for u, _ in client.downloads] == ["http://a/dolby"]
    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert info["stream"]["audio"] == {"id": 30250, "bandwidth": 300, "codecs": "ec-3",
                                       "codec": "ec-3", "format": "m4a"}


def test_audio_only_mp3_format_downloads_raw_then_transcodes(store, cfg, data_dir, monkeypatch):
    """audio_format=mp3：原流先下到临时文件，ffmpeg 转 320k mp3，临时文件清理。"""
    watch, iid = _audio_item(store, "转mp3")
    cfg["download"]["audio_format"] = "mp3"
    audios = [{"id": 30280, "bandwidth": 30, "codecs": "mp4a.40.2", "url": "http://a/aac"}]
    client = _audio_client(audios)
    calls = []

    def fake_transcode(src, out_path, fmt):
        calls.append((src, out_path, fmt, Path(src).read_bytes()))
        Path(out_path).write_bytes(b"mp3-encoded")
        return True, "ok"

    monkeypatch.setattr("bingpopo.scheduler.transcode_audio", fake_transcode)
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)
    out = sched.download_item(watch, store.get_item(iid))
    folder = _archive_dir(data_dir, "测试UP", "转mp3", "BV1AAAAAAAA1", 1700000000)
    assert Path(out) == folder / "转mp3.mp3"
    assert len(calls) == 1
    src, dst, fmt, raw = calls[0]
    assert fmt == "mp3" and dst == out and src == out + ".src.m4s"
    assert raw == b"data:http://a/aac"          # 下载的是原始音频流
    assert Path(out).read_bytes() == b"mp3-encoded"
    assert not Path(src).exists()               # 临时流清理
    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert info["file"] == "转mp3.mp3"
    assert info["stream"]["audio"]["codec"] == "aac"
    assert info["stream"]["audio"]["format"] == "mp3"
    # 成品已在 → 复跑直接复用（.mp3 扩展名与 audio_format 一致）
    n_dl = len(client.downloads)
    out2 = sched.download_item(watch, store.get_item(iid))
    assert out2 == out and len(client.downloads) == n_dl


def test_audio_only_flac_format_from_aac_transcodes(store, cfg, data_dir, monkeypatch):
    """audio_format=flac + AAC 原流：需要转成无损 flac，落 .flac。"""
    watch, iid = _audio_item(store, "转flac")
    cfg["download"]["audio_format"] = "flac"
    audios = [{"id": 30280, "bandwidth": 30, "codecs": "mp4a.40.2", "url": "http://a/aac"}]
    client = _audio_client(audios)
    calls = []

    def fake_transcode(src, out_path, fmt):
        calls.append((Path(src).read_bytes(), fmt))
        Path(out_path).write_bytes(b"flac-encoded")
        return True, "ok"

    monkeypatch.setattr("bingpopo.scheduler.transcode_audio", fake_transcode)
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)
    out = sched.download_item(watch, store.get_item(iid))
    assert Path(out).name == "转flac.flac"
    assert calls == [(b"data:http://a/aac", "flac")]
    info = json.loads((Path(out).parent / "info.json").read_text(encoding="utf-8"))
    assert info["stream"]["audio"]["codec"] == "aac"
    assert info["stream"]["audio"]["format"] == "flac"


def test_audio_only_transcode_failure_raises_and_cleans_temp(store, cfg, data_dir, monkeypatch):
    watch, iid = _audio_item(store, "转码失败")
    cfg["download"]["audio_format"] = "mp3"
    client = _audio_client([{"id": 30280, "bandwidth": 30, "codecs": "mp4a.40.2",
                             "url": "http://a/aac"}])
    monkeypatch.setattr("bingpopo.scheduler.transcode_audio",
                        lambda src, out, fmt: (False, "转码失败：boom"))
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)
    with pytest.raises(BiliError) as ei:
        sched.download_item(watch, store.get_item(iid))
    assert "转码失败" in str(ei.value)
    folder = _archive_dir(data_dir, "测试UP", "转码失败", "BV1AAAAAAAA1", 1700000000)
    assert not (folder / "转码失败.mp3").exists()
    assert not (folder / "转码失败.mp3.src.m4s").exists()


def test_audio_only_durl_fallback_transcodes_to_mp3(store, cfg, data_dir, monkeypatch):
    """老视频 durl 回退 + audio_format=mp3：抽音轨后转 mp3，落 .mp3。"""
    wid = store.add_watch("up", "1", "测试UP", audio_only=True)
    watch = store.get_watch(wid)
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=123, page=1, title="老视频")
    cfg["download"]["audio_format"] = "mp3"
    client = _audio_client([])
    client.get_streams = lambda bvid=None, cid=None, **kw: {
        "videos": [], "audios": [], "durl": "http://durl/mp4", "duration": 10,
    }
    calls = []

    def fake_transcode(src, out_path, fmt):
        calls.append((Path(src).read_bytes(), out_path, fmt))
        Path(out_path).write_bytes(b"mp3-from-durl")
        return True, "ok"

    monkeypatch.setattr("bingpopo.scheduler.transcode_audio", fake_transcode)
    sched = Scheduler(store, cfg, client=client, data_dir=data_dir)
    out = sched.download_item(watch, store.get_item(iid))
    assert out.endswith("老视频.mp3") and Path(out).read_bytes() == b"mp3-from-durl"
    assert calls == [(b"data:http://durl/mp4", out, "mp3")]
    assert [u for u, _ in client.downloads] == ["http://durl/mp4"]
    assert not Path(out + ".durl.mp4").exists()
