import json

import pytest

from biliwatch.watchlist import (
    WatchError,
    capture_baseline,
    classify_url,
    default_watch_name,
    fetch_all_fav_items,
    is_pending_baseline,
    pending_baseline_json,
    resolve_watch_name,
)
from helpers import FakeClient


@pytest.mark.parametrize("url,kind,target", [
    ("https://space.bilibili.com/12345", "up", "12345"),
    ("https://space.bilibili.com/12345/video", "up", "12345"),
    ("https://space.bilibili.com/12345/upload/video", "up", "12345"),
    ("space.bilibili.com/12345/video?tid=0&page=1", "up", "12345"),
    ("  https://space.bilibili.com/12345/dynamic  ", "up", "12345"),
    ("https://space.bilibili.com/12345/favlist?fid=67890", "fav", "67890"),
    ("https://space.bilibili.com/12345/favlist?fid=67890&type=all", "fav", "67890"),
    ("https://space.bilibili.com/12345/favlist?type=all&fid=67890", "fav", "67890"),
    ("https://www.bilibili.com/medialist/detail/ml67890", "fav", "67890"),
    ("https://www.bilibili.com/medialist/detail/ml67890?type=1", "fav", "67890"),
    ("space.bilibili.com/123/favlist?fid=456#/", "fav", "456"),
])
def test_classify_supported(url, kind, target):
    info = classify_url(url)
    assert info["kind"] == kind
    assert info["target_id"] == target
    assert info["url"] == url.strip()


@pytest.mark.parametrize("url", [
    "",
    "   ",
    "https://www.bilibili.com/video/BV1xx411c7mD",
    "https://www.bilibili.com/video/BV1xx411c7mD/?p=2",
    "https://www.bilibili.com/video/av170001",
    "https://www.bilibili.com/bangumi/play/ep123456",
    "https://b23.tv/abcdefg",
    "https://space.bilibili.com/12345/lists/678?type=season",
    "https://space.bilibili.com/12345/favlist",
    "随便写点什么",
    "123456",
])
def test_classify_rejected(url):
    with pytest.raises(WatchError) as ei:
        classify_url(url)
    msg = str(ei.value)
    assert "仅支持" in msg or "请输入" in msg or "fid" in msg


def test_reject_video_message_mentions_supported_kinds():
    with pytest.raises(WatchError) as ei:
        classify_url("https://www.bilibili.com/video/BV1xx411c7mD")
    msg = str(ei.value)
    assert "视频" in msg
    assert "space.bilibili.com" in msg
    assert "favlist" in msg


def test_default_watch_name():
    assert default_watch_name("up", "123") == "UP_123"
    assert default_watch_name("fav", "456") == "收藏夹_456"


def test_resolve_watch_name_up_and_fav():
    client = FakeClient()
    client.add_space_video(1, "BV1AAAAAAAA1", up="某位UP")
    assert resolve_watch_name(client, "up", "1") == "某位UP"
    client.fav_titles[7] = "我的收藏夹"
    assert resolve_watch_name(client, "fav", "7") == "我的收藏夹"


def test_resolve_watch_name_returns_none_on_error():
    class Boom(FakeClient):
        def get_space_videos(self, *a, **k):
            raise RuntimeError("网络不通")

        def get_fav_items(self, *a, **k):
            raise RuntimeError("网络不通")

    assert resolve_watch_name(Boom(), "up", "1") is None
    assert resolve_watch_name(Boom(), "fav", "7") is None


def test_fetch_all_fav_items_paginates():
    client = FakeClient()
    for i in range(45):
        client.add_fav(7, "BV1%09d" % i, title="视频%d" % i)
    items, complete = fetch_all_fav_items(client, 7, page_size=20, max_pages=10, delay=0)
    assert len(items) == 45
    assert complete is True
    assert [c["pn"] for c in client.fav_calls] == [1, 2, 3]


def test_fetch_all_fav_items_incomplete_when_max_pages_hit():
    client = FakeClient()
    for i in range(45):
        client.add_fav(7, "BV1%09d" % i)
    items, complete = fetch_all_fav_items(client, 7, page_size=20, max_pages=2, delay=0)
    assert len(items) == 40
    assert complete is False


def test_capture_baseline_up_and_fav():
    client = FakeClient()
    client.add_space_video(1, "BV1AAAAAAAA1", created=111)
    client.add_space_video(1, "BV1BBBBBBBB2", created=222)
    assert capture_baseline(client, "up", "1") == {"pubdate": 222, "bvid": "BV1BBBBBBBB2"}

    client.add_fav(7, "BV1CCCCCCCC3")
    client.add_fav(7, "BV1DDDDDDDD4")
    assert capture_baseline(client, "fav", "7") == {"bvids": ["BV1DDDDDDDD4", "BV1CCCCCCCC3"]}


def test_capture_baseline_empty():
    client = FakeClient()
    assert capture_baseline(client, "up", "1") == {"pubdate": 0, "bvid": ""}
    assert capture_baseline(client, "fav", "7") == {"bvids": []}


def test_capture_baseline_fav_incomplete_raises():
    client = FakeClient()
    for i in range(5):
        client.add_fav(7, "BV1%09d" % i)
    with pytest.raises(WatchError) as ei:
        capture_baseline(client, "fav", "7", {"fav_page_size": 2, "max_fav_pages": 1})
    assert "未拉全" in str(ei.value) and "max_fav_pages" in str(ei.value)


def test_pending_baseline_helpers():
    text = pending_baseline_json()
    assert json.loads(text) == {"pending": True}
    assert is_pending_baseline(text) is True
    assert is_pending_baseline("") is False
    assert is_pending_baseline(None) is False
    assert is_pending_baseline("not json") is False
    assert is_pending_baseline('{"pubdate": 0}') is False
    assert is_pending_baseline('{"bvids": ["BV1"]}') is False
    assert is_pending_baseline("[]") is False
