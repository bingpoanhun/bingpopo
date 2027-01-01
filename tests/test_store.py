import pytest

from bingpopo.store import DuplicateWatch, Store


def _watch(store, kind="up", target="1", name="测试UP", baseline=""):
    return store.add_watch(kind, target, name, baseline=baseline)


def test_add_watch_and_get(store):
    wid = _watch(store, baseline='{"pubdate": 1}')
    w = store.get_watch(wid)
    assert w["kind"] == "up" and w["target_id"] == "1" and w["name"] == "测试UP"
    assert w["enabled"] == 1 and w["baseline"] == '{"pubdate": 1}'
    assert w["added_at"] and w["last_poll_at"] == ""
    assert store.get_watch_by_target("up", "1")["id"] == wid
    assert store.get_watch_by_target("up", 1)["id"] == wid  # target_id 按字符串比较
    assert store.get_watch_by_target("fav", "1") is None
    assert store.get_watch(9999) is None


def test_add_watch_duplicate_raises_with_existing_id(store):
    wid = _watch(store, "fav", "777", "收藏")
    with pytest.raises(DuplicateWatch) as ei:
        store.add_watch("fav", "777", "换个名字")
    assert ei.value.existing_id == wid
    # 同 target_id 不同类型不算重复
    assert _watch(store, "up", "777", "UP777") != wid


def test_add_watch_rejects_unknown_kind(store):
    with pytest.raises(ValueError):
        store.add_watch("video", "1", "x")


def test_watch_audio_only_default_and_toggle(store):
    # 默认视频模式（旧调用方式不传 audio_only 也照旧）
    wid = _watch(store)
    assert store.get_watch(wid)["audio_only"] == 0

    wid2 = store.add_watch("fav", "777", "音频收藏", baseline="", audio_only=True)
    w2 = store.get_watch(wid2)
    assert w2["audio_only"] == 1 and w2["kind"] == "fav" and w2["name"] == "音频收藏"
    assert [w["audio_only"] for w in store.list_watches()] == [0, 1]

    store.set_watch_audio_only(wid, True)
    assert store.get_watch(wid)["audio_only"] == 1
    store.set_watch_audio_only(wid, False)
    assert store.get_watch(wid)["audio_only"] == 0
    # 切换只动 audio_only，其它字段不受影响
    assert store.get_watch(wid2)["audio_only"] == 1 and store.get_watch(wid)["name"] == "测试UP"
    # 重复添加判定不受 audio_only 影响
    with pytest.raises(DuplicateWatch):
        store.add_watch("up", "1", "重名", audio_only=True)


def test_list_watches_and_toggle(store):
    a = _watch(store, "up", "1", "A")
    b = _watch(store, "fav", "2", "B")
    store.set_watch_enabled(b, False)
    assert [w["id"] for w in store.list_watches()] == [a, b]
    assert [w["id"] for w in store.list_watches(enabled_only=True)] == [a]
    store.set_watch_enabled(b, True)
    assert len(store.list_watches(enabled_only=True)) == 2


def test_mark_watch_polled(store):
    wid = _watch(store)
    store.mark_watch_polled(wid, error="boom")
    w = store.get_watch(wid)
    assert w["last_poll_at"] and w["last_error"] == "boom"
    store.mark_watch_polled(wid, error="")
    assert store.get_watch(wid)["last_error"] == ""


def test_remove_watch_cascades_items(store):
    wid = _watch(store)
    store.add_item(wid, "BV1AAAAAAAA1", cid=1, page=1, title="t")
    store.add_item(wid, "BV1AAAAAAAA1", cid=2, page=2, title="t")
    assert store.count_items(wid) == 2
    assert store.remove_watch(wid) is True
    assert store.count_items(wid) == 0
    assert store.items_to_download(3) == []
    assert store.remove_watch(wid) is False


def test_add_item_dedupe_by_watch_bvid_cid_page(store):
    wid = _watch(store)
    assert store.add_item(wid, "BV1AAAAAAAA1", cid=11, page=1, title="t") is not None
    # 完全相同 → 忽略
    assert store.add_item(wid, "BV1AAAAAAAA1", cid=11, page=1, title="t2") is None
    # 同 bvid 同 page 但 cid 不同（极端情况）→ 也是新行（唯一键含 cid）
    assert store.add_item(wid, "BV1AAAAAAAA1", cid=99, page=1, title="t") is not None
    # 同 bvid 不同 page → 新行
    assert store.add_item(wid, "BV1AAAAAAAA1", cid=12, page=2, title="t") is not None
    # 不同 watch 同 bvid → 新行
    wid2 = _watch(store, "up", "2", "另一个UP")
    assert store.add_item(wid2, "BV1AAAAAAAA1", cid=11, page=1, title="t") is not None
    assert store.count_items(wid) == 3
    assert store.count_items(wid2) == 1


def test_add_item_defaults_and_fields(store):
    wid = _watch(store)
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=11, page=2, parts=3, title="标题",
                         part="第二P", up_name="UP", up_mid=4321, cover="http://c",
                         pubdate=123, duration=60, aid=99)
    row = store.get_item(iid)
    assert row["status"] == "pending" and row["attempts"] == 0 and row["file_path"] == ""
    assert row["parts"] == 3 and row["part"] == "第二P" and row["aid"] == 99
    assert row["up_mid"] == 4321
    assert row["watch_name"] == "测试UP" and row["watch_kind"] == "up"
    assert row["first_seen"] and row["last_seen"] and row["downloaded_at"] is None


def test_mark_done_accepts_explicit_downloaded_at(store):
    wid = _watch(store)
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=1, page=1)
    store.mark_done(iid, "/x.mp4", downloaded_at="2026-01-02 03:04:05")
    row = store.get_item(iid)
    assert row["downloaded_at"] == "2026-01-02 03:04:05" and row["status"] == "done"


def test_stuck_downloading_watch_ids(store):
    wid = _watch(store)
    other = _watch(store, "fav", "7", "收藏")
    a = store.add_item(wid, "BV1AAAAAAAA1", cid=1, page=1)
    store.add_item(other, "BV1BBBBBBBB2", cid=2, page=1)
    assert store.stuck_downloading_watch_ids() == set()
    store.mark_downloading(a)
    assert store.stuck_downloading_watch_ids() == {wid}


def test_migrates_items_table_without_up_mid(tmp_path):
    import sqlite3

    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
        CREATE TABLE watches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            target_id TEXT NOT NULL,
            name TEXT NOT NULL,
            added_at TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            baseline TEXT NOT NULL DEFAULT '',
            last_poll_at TEXT NOT NULL DEFAULT '',
            last_error TEXT NOT NULL DEFAULT '',
            UNIQUE (kind, target_id)
        );
        CREATE TABLE items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            watch_id INTEGER NOT NULL,
            bvid TEXT NOT NULL,
            aid INTEGER NOT NULL DEFAULT 0,
            cid INTEGER NOT NULL DEFAULT 0,
            page INTEGER NOT NULL DEFAULT 1,
            parts INTEGER NOT NULL DEFAULT 1,
            title TEXT NOT NULL DEFAULT '',
            part TEXT NOT NULL DEFAULT '',
            up_name TEXT NOT NULL DEFAULT '',
            cover TEXT NOT NULL DEFAULT '',
            pubdate INTEGER NOT NULL DEFAULT 0,
            duration INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            file_path TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 0,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            downloaded_at TEXT,
            UNIQUE (watch_id, bvid, cid, page)
        );
    """)
    conn.execute(
        "INSERT INTO watches (kind, target_id, name, added_at) VALUES ('up', '1', '旧UP', '2026-01-01 00:00:00')")
    conn.commit()
    conn.close()

    s = Store(db)
    try:
        cols = [r["name"] for r in s._all("PRAGMA table_info(items)")]
        assert "up_mid" in cols
        iid = s.add_item(1, "BV1AAAAAAAA1", cid=1, page=1, up_mid=55)
        assert s.get_item(iid)["up_mid"] == 55
        assert s.get_watch(1)["name"] == "旧UP"
    finally:
        s.close()
    # 再次打开不重复迁移、数据还在
    s2 = Store(db)
    try:
        assert s2.get_item(1)["up_mid"] == 55
    finally:
        s2.close()


def test_migrates_watches_table_without_audio_only(tmp_path):
    """v1.0.x 的 state.db（watches 没有 audio_only 列）：打开时自动补列，旧 watch 默认视频模式。"""
    import sqlite3

    db = tmp_path / "old_v101.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
        CREATE TABLE watches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            target_id TEXT NOT NULL,
            name TEXT NOT NULL,
            added_at TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            baseline TEXT NOT NULL DEFAULT '',
            last_poll_at TEXT NOT NULL DEFAULT '',
            last_error TEXT NOT NULL DEFAULT '',
            UNIQUE (kind, target_id)
        );
        CREATE TABLE items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            watch_id INTEGER NOT NULL,
            bvid TEXT NOT NULL,
            aid INTEGER NOT NULL DEFAULT 0,
            cid INTEGER NOT NULL DEFAULT 0,
            page INTEGER NOT NULL DEFAULT 1,
            parts INTEGER NOT NULL DEFAULT 1,
            title TEXT NOT NULL DEFAULT '',
            part TEXT NOT NULL DEFAULT '',
            up_name TEXT NOT NULL DEFAULT '',
            up_mid INTEGER NOT NULL DEFAULT 0,
            cover TEXT NOT NULL DEFAULT '',
            pubdate INTEGER NOT NULL DEFAULT 0,
            duration INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            file_path TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 0,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            downloaded_at TEXT,
            UNIQUE (watch_id, bvid, cid, page)
        );
    """)
    conn.execute(
        "INSERT INTO watches (kind, target_id, name, added_at) VALUES ('up', '1', '旧UP', '2026-01-01 00:00:00')")
    conn.execute(
        "INSERT INTO watches (kind, target_id, name, added_at) VALUES ('fav', '7', '旧收藏', '2026-01-01 00:00:00')")
    conn.commit()
    conn.close()

    s = Store(db)
    try:
        wcols = [r["name"] for r in s._all("PRAGMA table_info(watches)")]
        assert "audio_only" in wcols
        # 旧 watch 默认视频模式，原有数据都在
        assert [w["audio_only"] for w in s.list_watches()] == [0, 0]
        assert s.get_watch(1)["name"] == "旧UP" and s.get_watch(2)["kind"] == "fav"
        # 迁移后新增音频模式 watch、切换旧 watch 都可用
        wid = s.add_watch("up", "2", "新音频UP", audio_only=True)
        assert s.get_watch(wid)["audio_only"] == 1
        s.set_watch_audio_only(1, True)
        assert s.get_watch(1)["audio_only"] == 1
        assert s._one("PRAGMA user_version")["user_version"] == 3
    finally:
        s.close()
    # 再次打开不重复迁移、值保留
    s2 = Store(db)
    try:
        assert s2.get_watch(1)["audio_only"] == 1
        assert s2.get_watch(2)["audio_only"] == 0
        assert s2.count_items(1) == 0
    finally:
        s2.close()


def test_bvid_known(store):
    wid = _watch(store)
    assert store.bvid_known(wid, "BV1AAAAAAAA1") is False
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=1, page=1)
    assert store.bvid_known(wid, "BV1AAAAAAAA1") is True
    store.mark_done(iid, "/tmp/x.mp4")
    assert store.bvid_known(wid, "BV1AAAAAAAA1") is True
    other = _watch(store, "up", "2", "B")
    assert store.bvid_known(other, "BV1AAAAAAAA1") is False


def test_download_selection_and_retry_limit(store):
    wid = _watch(store)
    p = store.add_item(wid, "BV_PENDING", cid=1, page=1)
    f = store.add_item(wid, "BV_FAILED", cid=2, page=1)
    d = store.add_item(wid, "BV_DONE", cid=3, page=1)
    x = store.add_item(wid, "BV_DELETED", cid=4, page=1)
    dl = store.add_item(wid, "BV_DOWNLOADING", cid=5, page=1)
    store.mark_done(d, "/a.mp4")
    store.mark_deleted(x)
    store.mark_downloading(dl)
    assert [r["id"] for r in store.items_to_download(3)] == [p, f]  # downloading 不会被选中

    # failed 每轮 +1；attempts 到 3 后不再被选中
    assert store.mark_failed(f, "第一次失败") == 1
    row = store.get_item(f)
    assert row["status"] == "failed" and row["error"] == "第一次失败"
    assert [r["id"] for r in store.items_to_download(3)] == [p, f]
    assert store.mark_failed(f, "第二次失败") == 2
    assert [r["id"] for r in store.items_to_download(3)] == [p, f]
    assert store.mark_failed(f, "第三次失败") == 3
    assert [r["id"] for r in store.items_to_download(3)] == [p]
    assert store.get_item(f)["status"] == "failed"  # 仍为 failed，不再重试


def test_mark_done_clears_error_and_sets_time(store):
    wid = _watch(store)
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=1, page=1)
    store.mark_failed(iid, "err")
    store.mark_done(iid, "/x/y.mp4")
    row = store.get_item(iid)
    assert row["status"] == "done" and row["error"] == ""
    assert row["file_path"] == "/x/y.mp4" and row["downloaded_at"]
    assert store.items_to_download(3) == []


def test_mark_deleted_keeps_file_and_is_idempotent(store):
    wid = _watch(store, "fav", "7", "收藏夹")
    iid = store.add_item(wid, "BV1AAAAAAAA1", cid=1, page=1, title="t")
    store.mark_done(iid, "/downloads/a.mp4")
    assert store.mark_deleted(iid) is True
    row = store.get_item(iid)
    assert row["status"] == "deleted"
    assert row["file_path"] == "/downloads/a.mp4"
    assert row["downloaded_at"]
    assert store.mark_deleted(iid) is False  # 幂等
    assert store.items_to_download(3) == []


def test_recover_interrupted(store):
    wid = _watch(store)
    a = store.add_item(wid, "BV1AAAAAAAA1", cid=1, page=1)
    b = store.add_item(wid, "BV1BBBBBBBB2", cid=2, page=1)
    store.mark_downloading(a)
    store.mark_downloading(b)
    assert store.recover_interrupted() == 2
    assert store.get_item(a)["status"] == "failed"
    assert store.get_item(a)["error"] == "上次运行中断"
    assert store.get_item(a)["attempts"] == 0
    assert store.recover_interrupted() == 0


def test_stats_and_counts(store):
    w1 = _watch(store, "up", "1", "A")
    w2 = _watch(store, "fav", "2", "B")
    a = store.add_item(w1, "BV1AAAAAAAA1", cid=1, page=1)
    b = store.add_item(w1, "BV1BBBBBBBB2", cid=2, page=1)
    c = store.add_item(w2, "BV1CCCCCCCC3", cid=3, page=1)
    store.mark_done(a, "a.mp4")
    store.mark_deleted(b)
    assert store.watch_stats(w1) == {"done": 1, "deleted": 1}
    assert store.watch_stats(w2) == {"pending": 1}
    assert store.counts() == {"done": 1, "deleted": 1, "pending": 1}
    assert store.get_item(c)["status"] == "pending"


def test_persists_across_reopen(tmp_path):
    db = tmp_path / "state.db"
    s1 = Store(db)
    wid = s1.add_watch("up", "1", "名字")
    iid = s1.add_item(wid, "BV1AAAAAAAA1", cid=5, page=1, title="t")
    s1.mark_done(iid, "/x.mp4")
    s1.close()
    s2 = Store(db)
    try:
        assert s2.get_watch(wid)["name"] == "名字"
        assert s2.get_item(iid)["status"] == "done"
        assert s2.get_item(iid)["file_path"] == "/x.mp4"
        assert s2.counts() == {"done": 1}
    finally:
        s2.close()

def test_items_by_status_lists_newest_first(store):
    wid = store.add_watch("up", "1", "测试UP")
    a = store.add_item(wid, "BV1", title="第一条")
    b = store.add_item(wid, "BV2", title="第二条")
    store.mark_deleted(a)
    rows = store.items_by_status("deleted")
    assert [r["id"] for r in rows] == [a]
    assert rows[0]["title"] == "第一条"
    assert store.items_by_status("done") == []
