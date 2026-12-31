"""CLI 参数解析与各命令的端到端（离线）行为。"""
import json
from pathlib import Path

import pytest

from biliwatch import cli
from biliwatch.store import Store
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
    a = p.parse_args(["add", "space.bilibili.com/1", "--baseline", "--name", "名字", "--data-dir", "Z"])
    assert a.url == "space.bilibili.com/1" and a.baseline is True
    assert a.name == "名字" and a.data_dir == "Z" and a.no_fetch is False


def test_help_and_version(capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(["--help"])
    assert ei.value.code == 0
    out = capsys.readouterr().out
    for cmd in ("login", "status", "add", "list", "remove", "once", "run", "config"):
        assert cmd in out
    code, out, _ = run(capsys)  # 无子命令 → 打印帮助
    assert code == 0 and "usage: bili-watch" in out
    with pytest.raises(SystemExit) as ei:
        cli.main(["--version"])
    assert ei.value.code == 0
    assert "bili-watch 1.0.0" in capsys.readouterr().out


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

    st = Store(data_dir / "state.db")
    w = st.get_watch(1)
    assert w["kind"] == "up" and w["target_id"] == "12345" and w["name"] == "某UP"
    assert w["baseline"] == "" and w["enabled"] == 1
    st.close()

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
        raise AssertionError("--no-fetch 且给了 --name 时不应创建 BiliClient")

    monkeypatch.setattr(cli, "make_client", boom)
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add",
                       "space.bilibili.com/42", "--name", "自定义名字", "--no-fetch")
    assert code == 0 and "自定义名字" in out

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add",
                       "space.bilibili.com/43", "--no-fetch")
    assert code == 0 and "UP_43" in out


def test_add_baseline_records_current_state(monkeypatch, capsys, data_dir):
    client = _fake_client()
    client.add_space_video(99, "BV_OLD_1", "旧视频1", created=1000, up="基线UP")
    client.add_space_video(99, "BV_OLD_2", "旧视频2", created=2000, up="基线UP")
    monkeypatch.setattr(cli, "make_client", lambda paths: client)

    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add",
                       "space.bilibili.com/99", "--baseline")
    assert code == 0 and "基线" in out and "基线UP" in out
    st = Store(data_dir / "state.db")
    w = st.get_watch(1)
    assert json.loads(w["baseline"]) == {"pubdate": 2000, "bvid": "BV_OLD_2"}
    assert st.count_items(1) == 0
    st.close()


def test_add_baseline_failure_returns_1(monkeypatch, capsys, data_dir):
    from biliwatch.core import BiliError

    class BadClient(FakeClient):
        def get_space_videos(self, *a, **k):
            if k.get("ps") == 1:
                raise BiliError("接口挂了")
            return super().get_space_videos(*a, **k)

    client = BadClient()
    client.add_space_video(99, "BV_OLD_1", "旧视频1", created=1000, up="基线UP")
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    code, out, _ = run(capsys, "--data-dir", str(data_dir), "add",
                       "space.bilibili.com/99", "--baseline")
    assert code == 1 and "获取基线失败" in out and "接口挂了" in out
    st = Store(data_dir / "state.db")
    assert st.list_watches() == []
    st.close()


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
    assert (data_dir / "logs" / "bili-watch.log").is_file()


def test_once_scan_only_and_dedup_on_second_run(monkeypatch, capsys, data_dir):
    client = _fake_client()
    client.add_space_video(1, "BV1AAAAAAAA1", "新视频", created=100, up="UP1", pages=2)
    monkeypatch.setattr(cli, "make_client", lambda paths: client)
    d = str(data_dir)

    code, out, _ = run(capsys, "--data-dir", d, "add", "space.bilibili.com/1", "--name", "UP1", "--no-fetch")
    assert code == 0

    code, out, _ = run(capsys, "--data-dir", d, "once", "--scan-only")
    assert code == 0
    assert "新入队：2" in out
    assert "+ [UP1] BV1AAAAAAAA1 P1 新视频" in out
    assert "+ [UP1] BV1AAAAAAAA1 P2 新视频" in out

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
    from biliwatch.core import BiliError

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
    monkeypatch.setenv("BILI_WATCH_DATA_DIR", str(env_dir))
    code, out, _ = run(capsys, "status", "--offline")
    assert code == 0
    assert "数据目录：%s" % env_dir in out
    assert (env_dir / "config.json").is_file()
    assert (env_dir / "state.db").is_file()


def test_cli_data_dir_overrides_environment(monkeypatch, capsys, tmp_path):
    env_dir = tmp_path / "envdata"
    cli_dir = tmp_path / "clidata"
    monkeypatch.setenv("BILI_WATCH_DATA_DIR", str(env_dir))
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
