"""CLI 参数解析与各命令的端到端（离线）行为。"""
import json
from pathlib import Path

import pytest

from bingpopo import __version__, cli
from bingpopo.store import Store
from helpers import FakeClient


def run(capsys, *args):
    """调用 cli.main 并返回 (退出码, stdout, stderr)。"""
    code = cli.main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _fake_client(nav=None):
    client = FakeClient()
    client.nav = nav
    return client


# --------------------------------------------------------------------------
# 参数解析
# --------------------------------------------------------------------------

def test_parser_global_data_dir_before_and_after_subcommand():
    p = cli.build_parser()
    a = p.parse_args(["--data-dir", "X", "once"])
    assert a.command == "once" and a.data_dir == "X" and a.scan_only is False
    a = p.parse_args(["once", "--data-dir", "Y", "--scan-only"])
    assert a.command == "once" and a.data_dir == "Y" and a.scan_only is True
    a = p.parse_args(["run"])
    assert a.command == "run" and a.interval is None and a.data_dir is None
    a = p.parse_args(["run", "--interval", "60"])
    assert a.interval == 60
    a = p.parse_args(["add", "space.bilibili.com/1", "--backfill", "--name", "名字", "--data-dir", "Z"])
    assert a.url == "space.bilibili.com/1" and a.backfill is True
    assert a.name == "名字" and a.data_dir == "Z" and a.no_fetch is False
    a = p.parse_args(["add", "space.bilibili.com/1"])
    assert a.backfill is False and a.no_fetch is False and a.name is None
    a = p.parse_args(["index", "--watch", "3", "--data-dir", "I"])
    assert a.command == "index" and a.watch == 3 and a.data_dir == "I" and a.all is False
    a = p.parse_args(["index"])
    assert a.command == "index" and a.watch is None and a.all is False
    a = p.parse_args(["index", "--all"])
    assert a.all is True and a.watch is None
    a = p.parse_args(["index", "--watch", "2", "--all"])
    assert a.watch == 2 and a.all is True
    with pytest.raises(SystemExit):  # 旧 --baseline 已移除（默认即基线）
        p.parse_args(["add", "space.bilibili.com/1", "--baseline"])


def test_help_and_version(capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(["--help"])
    assert ei.value.code == 0
    out = capsys.readouterr().out
    for cmd in ("login", "status", "add", "list", "remove", "index", "once", "run", "config"):
        assert cmd in out
    with pytest.raises(SystemExit) as ei:
        cli.main(["add", "--help"])
    assert ei.value.code == 0
    add_help = capsys.readouterr().out
    assert "--backfill" in add_help and "--baseline" not in add_help and "--no-fetch" in add_help
    with pytest.raises(SystemExit) as ei:
        cli.main(["index", "--help"])
    index_help = capsys.readouterr().out
    assert "--all" in index_help and "--watch" in index_help and "停用" in index_help
    code, out, _ = run(capsys)  # 无子命令 → 打印帮助
    assert code == 0 and "usage: bingpopo" in out
    with pytest.raises(SystemExit) as ei:
        cli.main(["--version"])
    assert ei.value.code == 0
    assert ("bingpopo " + __version__) in capsys.readouterr().out


# --------------------------------------------------------------------------
# add / list / remove
# --------------------------------------------------------------------------

def test_add_rejects_unsupported_url_but_initialises_data_dir(capsys, data_dir):
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add",
                       "https://www.bilibili.com/video/BV1xx411c7mD")
    assert code == 2
    assert "无法添加" in out and "仅支持" in out
    assert (data_dir / "config.json").is_file()
    assert (data_dir / "state.db").is_file()
    assert (data_dir / "logs").is_dir()


def test_add_up_list_remove_roundtrip(monkeypatch, capsys, data_dir):
    client = _fake_client()
    client.add_space_video(12345, "BV1AAAAAAAA1", "视频1", created=100, up="某UP")
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    d = str(data_dir)

    code, out, _ = run(capsys, "--data-dir", d, "add", "https://space.bilibili.com/12345/video")
    assert code == 0
    assert "已添加 #1 [UP主] 某UP" in out and "space 12345" in out
    assert "已把当前可见条目记为已见" in out
    assert "初始索引：" in out

    st = Store(data_dir / "state.db")
    w = st.get_watch(1)
    assert w["kind"] == "up" and w["target_id"] == "12345" and w["name"] == "某UP"
    # 默认把当前可见内容记为基线，不下载旧内容
    assert json.loads(w["baseline"]) == {"pubdate": 100, "bvid": "BV1AAAAAAAA1"}
    assert w["enabled"] == 1 and st.count_items(1) == 0
    st.close()
    index_path = data_dir / "downloads" / "某UP" / "索引.md"
    assert index_path.is_file()
    assert "（暂无条目）" in index_path.read_text(encoding="utf-8")

    # 重复添加（不同链接形式指向同一 mid）→ 退出码 1
    code, out, _ = run(capsys, "--data-dir", d, "add", "space.bilibili.com/12345")
    assert code == 1 and "已在追更列表" in out

    code, out, _ = run(capsys, "--data-dir", d, "list")
    assert code == 0
    assert "某UP" in out and "UP主" in out and "space 12345" in out and "是" in out

    code, out, _ = run(capsys, "--data-dir", d, "list", "--json")
    rows = json.loads(out)
    assert len(rows) == 1 and rows[0]["name"] == "某UP" and rows[0]["enabled"] is True
    assert rows[0]["stats"] == {}

    code, out, _ = run(capsys, "--data-dir", d, "remove", "1")
    assert code == 0 and "已移除 #1" in out and "保留" in out
    code, out, _ = run(capsys, "--data-dir", d, "remove", "1")
    assert code == 1 and "没有 id=1" in out
    code, out, _ = run(capsys, "--data-dir", d, "list")
    assert "追更列表为空" in out


def test_add_fav_and_name_resolution(monkeypatch, capsys, data_dir):
    client = _fake_client()
    client.fav_titles[777] = "我的收藏夹"
    client.add_fav(777, "BV1AAAAAAAA1", "收藏视频")
    monkeypatch.setattr(cli, "make_client", lambda paths: client)

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add",
                       "https://space.bilibili.com/123/favlist?fid=777&type=all")
    assert code == 0
    assert "已添加 #1 [收藏夹] 我的收藏夹" in out and "fav 777" in out

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add",
                       "https://www.bilibili.com/medialist/detail/ml777")
    assert code == 1 and "已在追更列表" in out

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add",
                       "https://www.bilibili.com/medialist/detail/ml888")
    assert code == 0 and "收藏夹888" in out  # 无标题时回退默认名


def test_add_with_name_and_no_fetch_never_touches_client(monkeypatch, capsys, data_dir):
    def boom(paths):
        raise AssertionError("--no-fetch 时不应创建 BiliClient")

    monkeypatch.setattr(cli, "make_client", boom)
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add",
                       "space.bilibili.com/42", "--name", "自定义名字", "--no-fetch")
    assert code == 0 and "自定义名字" in out
    assert "基线待建立" in out

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add",
                       "space.bilibili.com/43", "--no-fetch")
    assert code == 0 and "UP_43" in out

    # --no-fetch 的 watch 先记「基线待建立」，首次轮询再落基线
    st = Store(data_dir / "state.db")
    assert json.loads(st.get_watch(1)["baseline"]) == {"pending": True}
    assert st.count_items(1) == 0
    st.close()


def test_add_default_records_baseline_without_downloading_history(monkeypatch, capsys, data_dir):
    client = _fake_client()
    client.add_space_video(99, "BV_OLD_1", "旧视频1", created=1000, up="基线UP")
    client.add_space_video(99, "BV_OLD_2", "旧视频2", created=2000, up="基线UP")
    monkeypatch.setattr(cli, "make_client", lambda paths: client)

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add", "space.bilibili.com/99")
    assert code == 0 and "基线UP" in out and "已把当前可见条目记为已见" in out
    st = Store(data_dir / "state.db")
    w = st.get_watch(1)
    assert json.loads(w["baseline"]) == {"pubdate": 2000, "bvid": "BV_OLD_2"}
    assert st.count_items(1) == 0
    st.close()

    # 默认基线：下一轮扫描不把旧内容入队
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "once", "--scan-only")
    assert code == 0 and "新入队：0" in out

    # 之后的新投稿才入队
    client.add_space_video(99, "BV_NEW", "新视频", created=3000, up="基线UP")
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "once", "--scan-only")
    assert code == 0 and "新入队：1" in out and "BV_NEW" in out
    assert "BV_OLD_1" not in out and "BV_OLD_2" not in out


def test_add_backfill_enqueues_current_visible_items(monkeypatch, capsys, data_dir):
    client = _fake_client()
    client.add_space_video(99, "BV_OLD_1", "旧视频1", created=1000, up="补下UP")
    client.add_space_video(99, "BV_OLD_2", "旧视频2", created=2000, up="补下UP")
    monkeypatch.setattr(cli, "make_client", lambda paths: client)

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add",
                       "space.bilibili.com/99", "--backfill")
    assert code == 0 and "--backfill" in out and "补下UP" in out
    st = Store(data_dir / "state.db")
    w = st.get_watch(1)
    assert w["baseline"] == ""  # 不记基线 → 当前可见内容全部按新条目处理
    st.close()

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "once", "--scan-only")
    assert code == 0 and "新入队：2" in out
    assert "BV_OLD_1" in out and "BV_OLD_2" in out


def test_add_baseline_failure_falls_back_to_pending_baseline(monkeypatch, capsys, data_dir):
    from bingpopo.core import BiliError

    class BadClient(FakeClient):
        def __init__(self):
            super().__init__()
            self.ps1_calls = 0

        def get_space_videos(self, *a, **k):
            if k.get("ps") == 1:
                self.ps1_calls += 1
                if self.ps1_calls >= 2:  # 第 1 次用于解析 UP 名，第 2 次（抓基线）失败
                    raise BiliError("接口挂了")
            return super().get_space_videos(*a, **k)

    client = BadClient()
    client.add_space_video(99, "BV_OLD_1", "旧视频1", created=1000, up="基线UP")
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add", "space.bilibili.com/99")
    assert code == 0
    assert "基线待建立" in out and "接口挂了" in out and "基线UP" in out
    st = Store(data_dir / "state.db")
    w = st.get_watch(1)
    assert json.loads(w["baseline"]) == {"pending": True}
    assert st.count_items(1) == 0
    st.close()


def test_add_fav_default_baseline_captures_bvids(monkeypatch, capsys, data_dir):
    client = _fake_client()
    client.fav_titles[777] = "我的收藏夹"
    client.add_fav(777, "BV_A", "收藏A")
    client.add_fav(777, "BV_B", "收藏B")
    monkeypatch.setattr(cli, "make_client", lambda paths: client)

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add",
                       "https://space.bilibili.com/123/favlist?fid=777")
    assert code == 0 and "已把当前可见条目记为已见" in out
    st = Store(data_dir / "state.db")
    assert set(json.loads(st.get_watch(1)["baseline"])["bvids"]) == {"BV_A", "BV_B"}
    assert st.count_items(1) == 0
    st.close()

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "once", "--scan-only")
    assert code == 0 and "新入队：0" in out


# --------------------------------------------------------------------------
# status
# --------------------------------------------------------------------------

def test_status_offline(capsys, data_dir):
    d = str(data_dir)
    code, out, _ = run(capsys, "--data-dir", d, "status", "--offline")
    assert code == 0
    assert "登录状态：未登录" in out
    assert "Cookie 文件：%s（不存在）" % (data_dir / "cookies.json") in out
    assert "追更项：0 个" in out and "条目统计：无" in out

    (data_dir / "cookies.json").write_text("[]", encoding="utf-8")
    code, out, _ = run(capsys, "--data-dir", d, "status", "--offline")
    assert code == 0 and "Cookie 文件存在（未联网校验）" in out


def test_status_online_logged_in(monkeypatch, capsys, data_dir):
    client = _fake_client(nav={"isLogin": True, "uname": "测试号", "mid": 42, "vipStatus": 1})
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    st = Store(data_dir / "state.db")
    wid = st.add_watch("up", "123", "某UP")
    iid = st.add_item(wid, "BV1AAAAAAAA1", cid=1, page=1, title="t")
    st.mark_done(iid, "x.mp4")
    st.close()

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "status")
    assert code == 0
    assert "登录状态：已登录 · 测试号（mid=42，大会员）" in out
    assert "追更项：1 个（启用 1）" in out
    assert "#1 [UP主] 某UP" in out
    assert "条目 1（done 1 / pending 0 / failed 0 / deleted 0）" in out
    assert "done=1" in out

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "status", "--json")
    data = json.loads(out)
    assert data["login"]["logged_in"] is True and data["login"]["uname"] == "测试号"
    assert data["login"]["mid"] == 42 and data["login"]["vip"] is True
    assert data["watches"][0]["name"] == "某UP"
    assert data["watches"][0]["stats"] == {"done": 1}
    assert data["items"] == {"done": 1}


def test_status_cookie_expired(monkeypatch, capsys, data_dir):
    monkeypatch.setattr(cli, "make_client", lambda paths: _fake_client(nav=None))
    (data_dir / "cookies.json").write_text("[]", encoding="utf-8")
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "status")
    assert code == 0
    assert "未登录或 Cookie 已失效" in out


# --------------------------------------------------------------------------
# once / run
# --------------------------------------------------------------------------

def test_once_with_no_watches(capsys, data_dir):
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "once")
    assert code == 0
    assert "追更项：0 个（成功扫描 0）" in out
    assert "新入队：0" in out
    assert (data_dir / "logs" / "bingpopo.log").is_file()


def test_once_scan_only_and_dedup_on_second_run(monkeypatch, capsys, data_dir):
    client = _fake_client()
    client.add_space_video(1, "BV1AAAAAAAA1", "新视频", created=100, up="UP1", pages=2)
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    d = str(data_dir)

    code, out, _ = run(capsys, "--data-dir", d, "add", "space.bilibili.com/1", "--name", "UP1", "--backfill")
    assert code == 0

    code, out, _ = run(capsys, "--data-dir", d, "once", "--scan-only")
    assert code == 0
    assert "新入队：2" in out
    assert "+ [UP1] BV1AAAAAAAA1 P1 新视频" in out
    assert "+ [UP1] BV1AAAAAAAA1 P2 新视频" in out
    # scan-only 也会重写索引（状态：待下）
    index_text = (data_dir / "downloads" / "UP1" / "索引.md").read_text(encoding="utf-8")
    assert "待下 2" in index_text

    st = Store(data_dir / "state.db")
    rows = st.items_by_watch(1)
    assert len(rows) == 2 and {r["status"] for r in rows} == {"pending"}
    assert {r["page"] for r in rows} == {1, 2}
    st.close()

    # 再扫一轮：账本已有 → 不重复入队
    code, out, _ = run(capsys, "--data-dir", d, "once", "--scan-only")
    assert code == 0 and "新入队：0" in out


def test_once_no_new_items_does_not_try_download(monkeypatch, capsys, data_dir):
    client = _fake_client()
    client.add_space_video(1, "BV1AAAAAAAA1", "已有视频", created=100, up="UP1")
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    st = Store(data_dir / "state.db")
    wid = st.add_watch("up", "1", "UP1")
    iid = st.add_item(wid, "BV1AAAAAAAA1", cid=1, page=1, title="已有视频")
    st.mark_done(iid, "x.mp4")
    st.close()

    # 若误入下载阶段会走真实网络（临时目录没有 Cookie，必然失败），这里应完全跳过
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "once")
    assert code == 0
    assert "新入队：0" in out and "新完成：0" in out and "下载失败：0" in out


def test_once_reports_poll_error_with_exit_code_1(monkeypatch, capsys, data_dir):
    from bingpopo.core import BiliError

    client = _fake_client()
    client.raise_space = BiliError("模拟接口错误")
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    st = Store(data_dir / "state.db")
    st.add_watch("up", "1", "坏UP")
    st.close()

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "once")
    assert code == 1
    assert "轮询错误" in out and "模拟接口错误" in out
    assert "追更项：1 个（成功扫描 0）" in out


def test_once_pending_baseline_establishes_on_first_poll(monkeypatch, capsys, data_dir):
    client = _fake_client()
    client.add_space_video(1, "BV_OLD", "旧视频", created=100, up="UP1")
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    d = str(data_dir)

    code, out, _ = run(capsys, "--data-dir", d, "add", "space.bilibili.com/1",
                       "--name", "UP1", "--no-fetch")
    assert code == 0 and "基线待建立" in out

    code, out, _ = run(capsys, "--data-dir", d, "once", "--scan-only")
    assert code == 0 and "新入队：0" in out
    st = Store(data_dir / "state.db")
    assert json.loads(st.get_watch(1)["baseline"]) == {"pubdate": 100, "bvid": "BV_OLD"}
    assert st.count_items(1) == 0
    st.close()

    # 基线落定后，新视频才入队
    client.add_space_video(1, "BV_NEW", "新视频", created=200, up="UP1")
    code, out, _ = run(capsys, "--data-dir", d, "once", "--scan-only")
    assert code == 0 and "新入队：1" in out and "BV_NEW" in out


def test_index_command_rebuilds_all_and_selected(monkeypatch, capsys, data_dir):
    client = _fake_client()
    client.add_space_video(1, "BV1AAAAAAAA1", "视频A", created=100, up="UP1")
    client.add_fav(7, "BV2BBBBBBBB2", "收藏B", pubdate=200)
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    d = str(data_dir)
    run(capsys, "--data-dir", d, "add", "space.bilibili.com/1", "--name", "UP1", "--backfill")
    run(capsys, "--data-dir", d, "add", "https://space.bilibili.com/3/favlist?fid=7",
        "--name", "收藏夹7", "--backfill")
    code, out, _ = run(capsys, "--data-dir", d, "once", "--scan-only")
    assert code == 0 and "新入队：2" in out

    up_index = data_dir / "downloads" / "UP1" / "索引.md"
    fav_index = data_dir / "downloads" / "收藏夹7" / "索引.md"
    up_index.unlink()
    fav_index.unlink()

    code, out, _ = run(capsys, "--data-dir", d, "index")
    assert code == 0 and "已重建索引" in out
    assert str(up_index) in out and str(fav_index) in out
    assert up_index.is_file() and fav_index.is_file()
    text = up_index.read_text(encoding="utf-8")
    assert "BV1AAAAAAAA1" in text and "待下" in text and "# UP1 · 追更索引" in text
    assert "BV2BBBBBBBB2" in fav_index.read_text(encoding="utf-8")

    up_index.unlink()
    fav_index.unlink()
    code, out, _ = run(capsys, "--data-dir", d, "index", "--watch", "1")
    assert code == 0 and str(up_index) in out and str(fav_index) not in out
    assert up_index.is_file() and not fav_index.exists()

    code, out, _ = run(capsys, "--data-dir", d, "index", "--watch", "99")
    assert code == 1 and "没有 id=99" in out


def test_index_command_empty_watches(capsys, data_dir):
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "index")
    assert code == 0 and "追更列表为空" in out


def test_index_command_skips_disabled_by_default_and_all_includes(capsys, data_dir):
    st = Store(data_dir / "state.db")
    w1 = st.add_watch("up", "1", "启用UP")
    w2 = st.add_watch("up", "2", "停用UP")
    st.add_item(w1, "BV_ACTIVE", cid=1, page=1, title="启用项")
    st.add_item(w2, "BV_DISABLED", cid=2, page=1, title="停用项")
    st.set_watch_enabled(w2, False)
    st.close()

    active_idx = data_dir / "downloads" / "启用UP" / "索引.md"
    disabled_idx = data_dir / "downloads" / "停用UP" / "索引.md"
    disabled_idx.parent.mkdir(parents=True, exist_ok=True)
    disabled_idx.write_text("OLD-SENTINEL", encoding="utf-8")

    # 默认：只重建启用的 watch，停用项及其索引原样不动
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "index")
    assert code == 0
    assert str(active_idx) in out and str(disabled_idx) not in out
    assert active_idx.is_file() and "BV_ACTIVE" in active_idx.read_text(encoding="utf-8")
    assert disabled_idx.read_text(encoding="utf-8") == "OLD-SENTINEL"

    # --all：包含停用项
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "index", "--all")
    assert code == 0
    assert str(active_idx) in out and str(disabled_idx) in out
    text = disabled_idx.read_text(encoding="utf-8")
    assert "BV_DISABLED" in text and "停用UP" in text and "- 启用：否" in text

    # --watch N：指定了就不管是否停用，照旧重建
    disabled_idx.unlink()
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "index", "--watch", "2")
    assert code == 0 and str(disabled_idx) in out and str(active_idx) not in out
    assert disabled_idx.is_file() and "BV_DISABLED" in disabled_idx.read_text(encoding="utf-8")


def test_index_command_only_disabled_watches_without_all(capsys, data_dir):
    st = Store(data_dir / "state.db")
    wid = st.add_watch("up", "1", "停用UP")
    st.set_watch_enabled(wid, False)
    st.close()
    idx = data_dir / "downloads" / "停用UP" / "索引.md"

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "index")
    assert code == 0
    assert "没有启用的追更项" in out and "--all" in out
    assert not idx.exists()

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "index", "--all")
    assert code == 0 and str(idx) in out
    assert idx.is_file()

    # --watch 指定停用项也能建
    idx.unlink()
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "index", "--watch", "1")
    assert code == 0 and idx.is_file()


def test_run_exits_cleanly_on_keyboard_interrupt(monkeypatch, capsys, data_dir):
    client = _fake_client()
    monkeypatch.setattr(cli, "make_client", lambda paths: client)

    def fake_sleep(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.time, "sleep", fake_sleep)
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "run", "--interval", "5")
    assert code == 0
    assert "开始常驻轮询：每 5 秒一轮" in out
    assert "下一轮：" in out
    assert "已停止（Ctrl-C）" in out


def test_run_uses_config_interval(monkeypatch, capsys, data_dir):
    client = _fake_client()
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    slept = []

    def fake_sleep(seconds):
        slept.append(seconds)
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.time, "sleep", fake_sleep)
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "run")
    assert code == 0 and slept == [1200]
    assert "每 1200 秒一轮" in out


# --------------------------------------------------------------------------
# login（mock 掉扫码轮询，不联网）
# --------------------------------------------------------------------------

class _FakeLoginClient(FakeClient):
    def __init__(self, poll_results=None, fail_fetch=False):
        super().__init__()
        self.nick = "测试号"
        self.mid = 42
        self.poll_results = list(poll_results or [("confirmed", "登录成功")])
        self.fail_fetch = fail_fetch
        self.qr_keys = []
        self.qr_count = 0

    def fetch_qr(self):
        if self.fail_fetch:
            raise RuntimeError("无法连接扫码接口")
        self.qr_count += 1
        key = "KEY%d" % self.qr_count
        self.qr_keys.append(key)
        return "https://example.com/qr?key=%s" % key, key

    def poll_qr(self, key):
        return self.poll_results.pop(0) if self.poll_results else ("confirmed", "登录成功")


def test_login_qr_flow_with_fake_client(monkeypatch, capsys, data_dir):
    client = _FakeLoginClient([("scanned", "已扫码，请在手机上确认"), ("confirmed", "登录成功")])
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    sleeps = []
    monkeypatch.setattr(cli.time, "sleep", lambda s: sleeps.append(s))

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "login")
    assert code == 0
    assert "请用手机 B 站 App 扫码登录" in out
    assert "二维码图片：" in out
    assert "已扫码，请在手机上确认" in out
    assert "登录成功：测试号（mid=42）" in out
    assert "Cookie 已保存" in out
    assert client.qr_keys == ["KEY1"]
    assert sleeps == [2]  # scanned 之后等 2 秒再轮询
    assert not (data_dir / "login_qr.png").exists()  # 登录成功后清理二维码图片


def test_login_refreshes_expired_qr(monkeypatch, capsys, data_dir):
    client = _FakeLoginClient([("expired", "二维码已失效"), ("confirmed", "登录成功")])
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "login")
    assert code == 0
    assert client.qr_count == 2
    assert "二维码已失效，重新获取" in out
    assert "登录成功：测试号" in out


def test_login_fetch_qr_failure_returns_1(monkeypatch, capsys, data_dir):
    client = _FakeLoginClient(fail_fetch=True)
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "login")
    assert code == 1
    assert "获取二维码失败" in out and "无法连接扫码接口" in out


# --------------------------------------------------------------------------
# config / 环境变量 / 配置错误
# --------------------------------------------------------------------------

def test_config_command(capsys, data_dir):
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "config")
    assert code == 0
    assert "数据目录：%s" % data_dir in out
    assert '"max_retries": 3' in out and '"webhook_url": ""' in out


def test_data_dir_from_environment(monkeypatch, capsys, tmp_path):
    env_dir = tmp_path / "envdata"
    monkeypatch.setenv("BINGPOPO_DATA_DIR", str(env_dir))
    code, out, _ = run(capsys, "status", "--offline")
    assert code == 0
    assert "数据目录：%s" % env_dir in out
    assert (env_dir / "config.json").is_file()
    assert (env_dir / "state.db").is_file()


def test_cli_data_dir_overrides_environment(monkeypatch, capsys, tmp_path):
    env_dir = tmp_path / "envdata"
    cli_dir = tmp_path / "clidata"
    monkeypatch.setenv("BINGPOPO_DATA_DIR", str(env_dir))
    code, out, _ = run(capsys, "--data-dir", str(cli_dir), "status", "--offline")
    assert code == 0
    assert "数据目录：%s" % cli_dir in out
    assert not env_dir.exists()


def test_broken_config_returns_1(capsys, tmp_path):
    d = tmp_path / "bad"
    d.mkdir()
    (d / "config.json").write_text("{not json", encoding="utf-8")
    code, out, _ = run(capsys, "--data-dir", str(d), "list")
    assert code == 1 and "配置错误" in out


def test_invalid_config_value_returns_1(capsys, tmp_path):
    d = tmp_path / "badval"
    d.mkdir()
    (d / "config.json").write_text('{"download": {"concurrency": 0}}', encoding="utf-8")
    code, out, _ = run(capsys, "--data-dir", str(d), "list")
    assert code == 1 and "download.concurrency" in out


def test_unknown_command_exits_with_error(capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(["bogus"])
    assert ei.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


# --------------------------------------------------------------------------
# 音频模式：--audio-only / mode / list / status / config 默认值
# --------------------------------------------------------------------------

def test_parser_audio_only_and_mode(capsys):
    p = cli.build_parser()
    a = p.parse_args(["add", "space.bilibili.com/1", "--audio-only"])
    assert a.command == "add" and a.audio_only is True
    a = p.parse_args(["add", "space.bilibili.com/1"])
    assert a.audio_only is None            # 未带 flag → 用 config 的 download.audio_only 作默认
    a = p.parse_args(["add", "space.bilibili.com/1", "--audio-only", "--backfill"])
    assert a.audio_only is True and a.backfill is True
    a = p.parse_args(["mode", "3", "audio", "--data-dir", "X"])
    assert a.command == "mode" and a.id == 3 and a.mode == "audio" and a.data_dir == "X"
    assert p.parse_args(["mode", "3", "video"]).mode == "video"
    with pytest.raises(SystemExit):
        p.parse_args(["mode", "3", "mp3"])

    with pytest.raises(SystemExit):
        cli.main(["add", "--help"])
    add_help = capsys.readouterr().out
    assert "--audio-only" in add_help
    with pytest.raises(SystemExit):
        cli.main(["mode", "--help"])
    mode_help = capsys.readouterr().out
    assert "audio" in mode_help and "video" in mode_help


def test_add_audio_only_flag_sets_mode_and_list_shows_it(monkeypatch, capsys, data_dir):
    client = _fake_client()
    client.add_space_video(12345, "BV1AAAAAAAA1", "视频1", created=100, up="某UP")
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    d = str(data_dir)

    code, out, _ = run(capsys, "--data-dir", d, "add",
                       "https://space.bilibili.com/12345/video", "--audio-only")
    assert code == 0
    assert "已添加 #1 [UP主] 某UP" in out
    assert "音频模式：只下音频（.m4a）+ 封面，不下视频" in out
    assert "已把当前可见条目记为已见" in out
    assert "bingpopo mode 1 video" in out

    st = Store(data_dir / "state.db")
    try:
        w = st.get_watch(1)
        assert w["audio_only"] == 1 and w["kind"] == "up" and w["name"] == "某UP"
        assert json.loads(w["baseline"]) == {"pubdate": 100, "bvid": "BV1AAAAAAAA1"}
    finally:
        st.close()
    # 初始索引标注音频模式
    index_text = (data_dir / "downloads" / "某UP" / "索引.md").read_text(encoding="utf-8")
    assert "模式：仅音频" in index_text

    code, out, _ = run(capsys, "--data-dir", d, "list")
    assert code == 0
    lines = out.splitlines()
    assert lines[0].split()[:6] == ["ID", "类型", "名称", "目标", "启用", "模式"]
    data_row = [ln for ln in lines if ln.startswith("1 ")][0]
    assert "音频" in data_row and "视频" not in data_row

    code, out, _ = run(capsys, "--data-dir", d, "list", "--json")
    rows = json.loads(out)
    assert rows[0]["audio_only"] is True and rows[0]["name"] == "某UP"

    code, out, _ = run(capsys, "--data-dir", d, "status", "--offline")
    assert code == 0 and "音频模式" in out
    code, out, _ = run(capsys, "--data-dir", d, "status", "--json", "--offline")
    data = json.loads(out)
    assert data["watches"][0]["audio_only"] is True

    # 不带 --audio-only 的追更项：模式列显示「视频」
    code, out, _ = run(capsys, "--data-dir", d, "add",
                       "https://space.bilibili.com/54321", "--name", "视频UP", "--no-fetch")
    assert code == 0 and "音频模式" not in out
    code, out, _ = run(capsys, "--data-dir", d, "list")
    row2 = [ln for ln in out.splitlines() if ln.startswith("2 ")][0]
    assert "视频" in row2 and "音频" not in row2


def test_add_audio_only_default_from_config_and_flag_priority(monkeypatch, capsys, data_dir):
    def boom(paths):
        raise AssertionError("--no-fetch 时不应创建 BiliClient")

    monkeypatch.setattr(cli, "make_client", boom)
    d = str(data_dir)

    # config 默认 audio_only=true → 不带 flag 也按音频模式加
    (data_dir / "config.json").write_text(
        json.dumps({"download": {"audio_only": True}}), encoding="utf-8")
    code, out, _ = run(capsys, "--data-dir", d, "add", "space.bilibili.com/1",
                       "--name", "默认音频", "--no-fetch")
    assert code == 0 and "音频模式" in out

    # config 默认 false → 默认视频；显式 --audio-only 仍然生效（flag 优先）
    (data_dir / "config.json").write_text(
        json.dumps({"download": {"audio_only": False}}), encoding="utf-8")
    code, out, _ = run(capsys, "--data-dir", d, "add", "space.bilibili.com/2",
                       "--name", "默认视频", "--no-fetch")
    assert code == 0 and "音频模式" not in out
    code, out, _ = run(capsys, "--data-dir", d, "add", "space.bilibili.com/3",
                       "--name", "显式音频", "--no-fetch", "--audio-only")
    assert code == 0 and "音频模式" in out

    st = Store(data_dir / "state.db")
    try:
        modes = {w["name"]: w["audio_only"] for w in st.list_watches()}
        assert modes == {"默认音频": 1, "默认视频": 0, "显式音频": 1}
    finally:
        st.close()


def test_mode_command_switches_between_audio_and_video(capsys, data_dir):
    d = str(data_dir)
    st = Store(data_dir / "state.db")
    st.add_watch("up", "1", "某UP")
    st.close()

    code, out, _ = run(capsys, "--data-dir", d, "mode", "1", "audio")
    assert code == 0
    assert "已切换 #1 [UP主] 某UP 为音频模式" in out and "不转换、不删除" in out
    st = Store(data_dir / "state.db")
    assert st.get_watch(1)["audio_only"] == 1
    st.close()
    code, out, _ = run(capsys, "--data-dir", d, "list")
    row = [ln for ln in out.splitlines() if ln.startswith("1 ")][0]
    assert "音频" in row

    # 已经是音频模式 → 提示无需修改，退出码 0
    code, out, _ = run(capsys, "--data-dir", d, "mode", "1", "audio")
    assert code == 0 and "已经是音频模式" in out

    # 切回视频模式
    code, out, _ = run(capsys, "--data-dir", d, "mode", "1", "video")
    assert code == 0 and "为视频模式" in out
    st = Store(data_dir / "state.db")
    assert st.get_watch(1)["audio_only"] == 0
    st.close()
    code, out, _ = run(capsys, "--data-dir", d, "mode", "1", "video")
    assert code == 0 and "已经是视频模式" in out

    code, out, _ = run(capsys, "--data-dir", d, "mode", "99", "audio")
    assert code == 1 and "没有 id=99" in out


def test_invalid_audio_only_config_returns_1(capsys, tmp_path):
    d = tmp_path / "badbool"
    d.mkdir()
    (d / "config.json").write_text('{"download": {"audio_only": "yes"}}', encoding="utf-8")
    code, out, _ = run(capsys, "--data-dir", str(d), "list")
    assert code == 1 and "download.audio_only" in out


# --------------------------------------------------------------------------
# 音频输出格式：download.audio_format 配置校验 + `bingpopo config` 修改
# --------------------------------------------------------------------------

def test_audio_format_default_and_invalid_config(capsys, tmp_path):
    d = tmp_path / "fmt_default"
    code, out, _ = run(capsys, "--data-dir", str(d), "config")
    assert code == 0
    assert '"audio_format": "m4a"' in out and '"audio_only": false' in out

    bad = tmp_path / "fmt_bad"
    bad.mkdir()
    (bad / "config.json").write_text('{"download": {"audio_format": "wav"}}',
                                     encoding="utf-8")
    code, out, _ = run(capsys, "--data-dir", str(bad), "list")
    assert code == 1 and "download.audio_format" in out
    assert "m4a / mp3 / flac" in out


def test_config_command_sets_audio_format(capsys, data_dir):
    d = str(data_dir)
    code, out, _ = run(capsys, "--data-dir", d, "config",
                       "download.audio_format", "mp3")
    assert code == 0
    assert "已更新 download.audio_format" in out and "'mp3'" in out
    assert '"audio_format": "mp3"' in out
    saved = json.loads((data_dir / "config.json").read_text(encoding="utf-8"))
    assert saved["download"]["audio_format"] == "mp3"

    # 重新读取（后续命令生效）
    code, out, _ = run(capsys, "--data-dir", d, "config")
    assert code == 0 and '"audio_format": "mp3"' in out

    # 切 flac 再切回 m4a
    code, out, _ = run(capsys, "--data-dir", d, "config",
                       "download.audio_format", "flac")
    assert code == 0 and '"audio_format": "flac"' in out
    code, out, _ = run(capsys, "--data-dir", d, "config",
                       "download.audio_format", "m4a")
    assert code == 0 and '"audio_format": "m4a"' in out

    # 非法值：拒绝且不写入
    code, out, _ = run(capsys, "--data-dir", d, "config",
                       "download.audio_format", "wav")
    assert code == 1 and "download.audio_format" in out
    saved = json.loads((data_dir / "config.json").read_text(encoding="utf-8"))
    assert saved["download"]["audio_format"] == "m4a"

    # 其他类型：布尔 / 整数 / 未知键 / 缺值 / 格式错误
    code, out, _ = run(capsys, "--data-dir", d, "config",
                       "download.audio_only", "true")
    assert code == 0 and '"audio_only": true' in out
    code, out, _ = run(capsys, "--data-dir", d, "config",
                       "download.concurrency", "4")
    assert code == 0 and '"concurrency": 4' in out
    code, out, _ = run(capsys, "--data-dir", d, "config",
                       "download.concurrency", "abc")
    assert code == 2 and "需要整数" in out
    code, out, _ = run(capsys, "--data-dir", d, "config", "download.nope", "1")
    assert code == 2 and "没有这个配置项" in out
    code, out, _ = run(capsys, "--data-dir", d, "config", "audio_format")
    assert code == 2 and "用法" in out
    code, out, _ = run(capsys, "--data-dir", d, "config", "audio_format", "mp3")
    assert code == 2 and "节.键" in out
    # 配置未被非法修改
    saved = json.loads((data_dir / "config.json").read_text(encoding="utf-8"))
    assert saved["download"]["audio_format"] == "m4a"
    assert saved["download"]["concurrency"] == 4 and saved["download"]["audio_only"] is True


def test_add_audio_only_message_reflects_audio_format(monkeypatch, capsys, data_dir):
    monkeypatch.setattr(cli, "make_client", lambda paths: (_ for _ in ()).throw(
        AssertionError("--no-fetch 不应联网")))
    d = str(data_dir)
    (data_dir / "config.json").write_text(
        json.dumps({"download": {"audio_format": "mp3"}}), encoding="utf-8")
    code, out, _ = run(capsys, "--data-dir", d, "add", "space.bilibili.com/9",
                       "--name", "mp3音频", "--audio-only", "--no-fetch")
    assert code == 0
    assert "音频模式：只下音频（.mp3）+ 封面，不下视频" in out
    assert "download.audio_format" in out


def test_version_numbers_in_sync():
    """CLI 包、GUI 包、pyproject 三处版本号一致（GUI 窗口标题直接用包版本）。"""
    from pathlib import Path
    from bingpopo import __version__ as cli_ver
    from bingpopo_gui import __version__ as gui_ver
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert cli_ver == gui_ver
    assert 'version = "%s"' % gui_ver in pyproject
