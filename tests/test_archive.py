"""归档布局：模板、info.json、索引.md。"""
import datetime
import json

from biliwatch.archive import (
    build_index_markdown,
    downloads_root,
    pubdate_text,
    watch_root,
    write_index,
    write_info,
)
from biliwatch.core import fmt_template


def _d(ts):
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


# --------------------------------------------------------------------------
# 模板
# --------------------------------------------------------------------------

def test_fmt_template_supports_format_specs_and_drops_unknown():
    ctx = {"p": 2, "title": "标题", "year": "2026"}
    assert fmt_template("{year} P{p:02d} {title}", ctx) == "2026 P02 标题"
    assert fmt_template("{nope} {title}", ctx) == " 标题"
    assert fmt_template("{p:03d}", ctx) == "002"
    assert fmt_template("{p:bad}", ctx) == "2"        # 非法格式规范回退 str
    assert fmt_template("{p:02d}", {}) == ""          # 缺 key 不报错
    assert fmt_template("", ctx) == ""
    assert fmt_template("{title}", {"title": "a{b}"}) == "a{b}"  # 值里的花括号不二次解析


# --------------------------------------------------------------------------
# 目录根
# --------------------------------------------------------------------------

def test_downloads_root_and_watch_root(tmp_path):
    data = tmp_path / "data"
    assert downloads_root(data, {}) == data / "downloads"
    assert downloads_root(None, {"download": {"dir": str(tmp_path / "custom")}}) == tmp_path / "custom"
    root = tmp_path / "downloads"
    assert watch_root(root, {"name": "测试UP"}) == root / "测试UP"
    assert watch_root(root, {"name": "a/b:c"}) == root / "a_b_c"


def test_pubdate_text():
    assert pubdate_text(1700000000) == datetime.datetime.fromtimestamp(1700000000).strftime(
        "%Y-%m-%d %H:%M:%S")
    assert pubdate_text(0) == "" and pubdate_text(None) == "" and pubdate_text("x") == ""


# --------------------------------------------------------------------------
# info.json
# --------------------------------------------------------------------------

def test_write_info_single_flattens_page_fields(tmp_path):
    folder = tmp_path / "ep"
    video = {
        "bvid": "BV1", "aid": 1, "title": "标题", "parts": 1,
        "url": "https://www.bilibili.com/video/BV1",
        "watch": {"id": 1, "name": "W", "kind": "up"},
    }
    page = {
        "page": 1, "parts": 1, "cid": 111,
        "url": "https://www.bilibili.com/video/BV1",
        "file": "标题.mp4", "downloaded_at": "t1", "fetched_at": "t2",
        "extras": {"cover": "标题.cover.jpg"},
        "stream": {"video": {"quality": 80, "codec": "hevc"}},
    }
    path = write_info(folder, video, page)
    assert path == folder / "info.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["bvid"] == "BV1" and doc["title"] == "标题"
    assert doc["cid"] == 111 and doc["page"] == 1 and doc["parts"] == 1
    assert doc["file"] == "标题.mp4" and doc["downloaded_at"] == "t1"
    assert doc["fetched_at"] == "t2" and doc["updated_at"]
    assert doc["extras"] == {"cover": "标题.cover.jpg"}
    assert doc["stream"]["video"]["codec"] == "hevc"
    assert len(doc["pages"]) == 1 and doc["pages"][0]["cid"] == 111

    # 同页再次写入（刷新）不会产生重复页
    write_info(folder, video, dict(page, downloaded_at="t3"))
    doc2 = json.loads(path.read_text(encoding="utf-8"))
    assert len(doc2["pages"]) == 1
    assert doc2["pages"][0]["downloaded_at"] == "t3"
    assert doc2["downloaded_at"] == "t3"


def test_write_info_multipart_merges_pages_without_flatten(tmp_path):
    folder = tmp_path / "ep2"
    video = {
        "bvid": "BV2", "title": "两P", "parts": 2,
        "url": "https://www.bilibili.com/video/BV2",
        "watch": {"id": 1, "name": "W", "kind": "up"},
    }
    p1 = {"page": 1, "parts": 2, "cid": 1, "url": "https://www.bilibili.com/video/BV2?p=1",
          "file": "P01 a.mp4", "downloaded_at": "t", "fetched_at": "t"}
    p2 = {"page": 2, "parts": 2, "cid": 2, "url": "https://www.bilibili.com/video/BV2?p=2",
          "file": "P02 b.mp4", "downloaded_at": "t", "fetched_at": "t"}
    write_info(folder, video, p1)
    # 只有 1 页但 parts=2：仍不平铺（还没下完）
    doc1 = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert "cid" not in doc1 and len(doc1["pages"]) == 1

    write_info(folder, video, p2)
    doc = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert [p["page"] for p in doc["pages"]] == [1, 2]
    assert [p["file"] for p in doc["pages"]] == ["P01 a.mp4", "P02 b.mp4"]
    assert "cid" not in doc and "file" not in doc
    assert doc["parts"] == 2


def test_write_info_recovers_from_corrupt_existing_file(tmp_path):
    folder = tmp_path / "ep3"
    folder.mkdir()
    (folder / "info.json").write_text("{bad json", encoding="utf-8")
    video = {"bvid": "BV3", "title": "t", "parts": 1, "url": "u", "watch": {"id": 1, "name": "W", "kind": "up"}}
    page = {"page": 1, "parts": 1, "cid": 9, "url": "u", "file": "t.mp4",
            "downloaded_at": "t", "fetched_at": "t"}
    write_info(folder, video, page)
    doc = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert doc["bvid"] == "BV3" and doc["cid"] == 9 and len(doc["pages"]) == 1


# --------------------------------------------------------------------------
# 索引.md
# --------------------------------------------------------------------------

def _watch():
    return {"id": 3, "kind": "up", "target_id": "123", "name": "某UP", "enabled": 1}


def _items():
    return [
        {"id": 1, "bvid": "BV_OLD", "page": 1, "parts": 1, "title": "旧视频", "part": "",
         "pubdate": 1600000000, "status": "done", "first_seen": "2026-01-01 00:00:00"},
        {"id": 2, "bvid": "BV_NEW", "page": 1, "parts": 1, "title": "新|视频", "part": "",
         "pubdate": 1700000000, "status": "pending", "first_seen": "2026-01-01 00:00:00"},
        {"id": 3, "bvid": "BV_FAIL", "page": 1, "parts": 1, "title": "失败视频", "part": "",
         "pubdate": 1650000000, "status": "failed", "first_seen": "2026-01-01 00:00:00"},
        {"id": 4, "bvid": "BV_MULTI", "page": 2, "parts": 3, "title": "多P视频", "part": "第二段",
         "pubdate": 1660000000, "status": "done", "first_seen": "2026-01-01 00:00:00"},
        {"id": 5, "bvid": "BV_GONE", "page": 1, "parts": 1, "title": "被删的", "part": "",
         "pubdate": 1610000000, "status": "deleted", "first_seen": "2026-01-01 00:00:00"},
        {"id": 6, "bvid": "BV_DL", "page": 1, "parts": 1, "title": "下载中的", "part": "",
         "pubdate": 0, "status": "downloading", "first_seen": "2026-02-02 10:00:00"},
    ]


def test_build_index_markdown_sections_order_status_and_escape():
    text = build_index_markdown(_watch(), _items(), now="2026-12-31 12:00:00")
    assert text.startswith("# 某UP · 追更索引\n")
    assert "- 类型：UP主空间（space 123）" in text
    assert "- 追更 ID：3" in text and "- 启用：是" in text
    assert "- 更新时间：2026-12-31 12:00:00" in text
    assert "- 条目：6（已下 2 / 待下 2 / 失败 1 / 已消失 1）" in text
    assert "| 日期 | 标题 | BV | 状态 |" in text

    active, gone = text.split("## 已消失（本地留底）", 1)
    # 正常区块按日期倒序：BV_DL(pubdate 0 回退 first_seen) > BV_NEW > BV_MULTI > BV_FAIL > BV_OLD
    expected_order = [
        "| 2026-02-02 | 下载中的 | BV_DL | 待下 |",
        "| %s | 新\\|视频 | BV_NEW | 待下 |" % _d(1700000000),
        "| %s | 多P视频 · P02 第二段 | BV_MULTI | 已下 |" % _d(1660000000),
        "| %s | 失败视频 | BV_FAIL | 失败 |" % _d(1650000000),
        "| %s | 旧视频 | BV_OLD | 已下 |" % _d(1600000000),
    ]
    positions = [active.index(row) for row in expected_order]
    assert positions == sorted(positions)
    assert "BV_GONE" not in active
    assert active.count("| 待下 |") == 2

    # deleted 单独区块
    assert "| %s | 被删的 | BV_GONE | 已消失 |" % _d(1610000000) in gone


def test_build_index_markdown_empty_sections():
    text = build_index_markdown(_watch(), [], now="2026-12-31 12:00:00")
    assert "- 条目：0（已下 0 / 待下 0 / 失败 0 / 已消失 0）" in text
    assert "（暂无条目）" in text
    assert "## 已消失（本地留底）" in text and "（暂无）" in text


def test_build_index_markdown_fav_watch_header():
    watch = {"id": 9, "kind": "fav", "target_id": "777", "name": "我的收藏", "enabled": 0}
    text = build_index_markdown(watch, [], now="t")
    assert "# 我的收藏 · 追更索引" in text
    assert "- 类型：收藏夹（fav 777）" in text
    assert "- 启用：否" in text


def test_write_index_creates_root_and_file(tmp_path):
    root = tmp_path / "downloads" / "某UP"
    path = write_index(_watch(), _items(), root, now="2026-12-31 12:00:00")
    assert path == root / "索引.md"
    assert path.read_text(encoding="utf-8") == build_index_markdown(
        _watch(), _items(), now="2026-12-31 12:00:00")
    # 重建会覆盖
    write_index(_watch(), [], root)
    assert "（暂无条目）" in path.read_text(encoding="utf-8")
