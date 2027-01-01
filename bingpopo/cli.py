"""命令行入口：``bingpopo <命令>``。"""
from __future__ import annotations

import argparse
import datetime
import json
import logging
import logging.handlers
import os
import sys
import time
import unicodedata

from . import __version__, archive, qr
from .config import (ConfigError, DEFAULT_CONFIG, Paths, load_config,
                     resolve_data_dir, save_config, validate_config)
from .core import BiliClient
from .scheduler import Scheduler
from .store import DuplicateWatch, Store
from .watchlist import (
    KIND_TEXT,
    WatchError,
    capture_baseline,
    classify_url,
    default_watch_name,
    pending_baseline_json,
    resolve_watch_name,
)

log = logging.getLogger("bingpopo.cli")


# --------------------------------------------------------------------------
# 基础设施
# --------------------------------------------------------------------------

def _relax_console_encoding():
    """避免 Windows 重定向输出遇到生僻字/表情时 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(errors="replace")
        except Exception:
            pass


def setup_logging(paths, console_level=logging.INFO):
    """日志同时写 <data-dir>/logs/bingpopo.log（DEBUG，滚动）与控制台（stderr，INFO）。"""
    logger = logging.getLogger("bingpopo")
    logger.setLevel(logging.DEBUG)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                            "%Y-%m-%d %H:%M:%S")
    try:
        paths.logs.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(
            str(paths.logs / "bingpopo.log"), maxBytes=2 * 1024 * 1024,
            backupCount=3, encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    except OSError:
        pass
    ch = logging.StreamHandler(sys.stderr)
    ch.setLevel(console_level)
    ch.setFormatter(fmt)
    logger.addHandler(ch)
    logger.propagate = False


def make_client(paths: Paths) -> BiliClient:
    """构造带 Cookie 的客户端（未登录也能用，公开内容仍可访问）。"""
    client = BiliClient(cookie_path=str(paths.cookies))
    try:
        client.load_cookies()
    except Exception as e:
        log.debug("加载 Cookie 失败：%s", e)
    return client


def _w(text) -> int:
    """终端显示宽度（东亚全角字符算 2）。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
               for ch in str(text))


def pad(text, width) -> str:
    text = str(text)
    return text + " " * max(0, width - _w(text))


# --------------------------------------------------------------------------
# 命令实现
# --------------------------------------------------------------------------

def cmd_login(args, paths: Paths, cfg, store: Store) -> int:
    client = make_client(paths)
    print("正在申请登录二维码…")
    for _refresh in range(3):
        try:
            url, key = client.fetch_qr()
        except Exception as e:
            print("获取二维码失败：%s" % e)
            return 1
        png_path = paths.root / "login_qr.png"
        try:
            matrix = qr.make_matrix(url)
            print("\n请用手机 B 站 App 扫码登录：\n")
            for line in qr.render_terminal(matrix, border=2):
                print(line)
            qr.write_png(matrix, str(png_path), scale=8, border=4)
            print("\n二维码图片：%s（终端不易扫时打开图片）" % png_path)
        except Exception as e:
            print("二维码渲染失败：%s" % e)
            return 1
        print("等待扫码…（Ctrl-C 取消）")
        for _ in range(180):
            try:
                st, msg = client.poll_qr(key)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                log.debug("轮询扫码状态失败：%s", e)
                time.sleep(3)
                continue
            if st == "confirmed":
                print("登录成功：%s（mid=%s）" % (client.nick or "未知", client.mid or "?"))
                print("Cookie 已保存：%s" % paths.cookies)
                try:
                    if png_path.is_file():
                        os.remove(png_path)
                except OSError:
                    pass
                return 0
            if st == "expired":
                print("二维码已失效，重新获取…")
                break
            if st == "scanned":
                print(msg)
            time.sleep(2)
        else:
            print("等待超时，重新获取二维码…")
    print("登录未完成，请重新运行 `bingpopo login`。")
    return 1


def cmd_status(args, paths: Paths, cfg, store: Store) -> int:
    cookie_exists = paths.cookies.is_file()
    client = make_client(paths)
    logged_in = False
    uname = ""
    mid = 0
    vip = 0
    if not args.offline:
        try:
            nav = client.get_nav()
        except Exception as e:
            log.debug("查询登录态失败：%s", e)
            nav = None
        if nav:
            logged_in = True
            uname = nav.get("uname") or ""
            mid = nav.get("mid") or 0
            vip = nav.get("vipStatus") or 0

    watches = store.list_watches()
    counts = store.counts()

    if args.json:
        data = {
            "data_dir": str(paths.root),
            "config_path": str(paths.config),
            "db_path": str(paths.db),
            "cookies_path": str(paths.cookies),
            "login": {
                "checked": not args.offline,
                "logged_in": logged_in if not args.offline else None,
                "cookie_file": cookie_exists,
                "uname": uname,
                "mid": mid,
                "vip": bool(vip),
            },
            "watches": [
                {
                    "id": w["id"], "kind": w["kind"], "target_id": w["target_id"],
                    "name": w["name"], "enabled": bool(w["enabled"]),
                    "audio_only": bool(w.get("audio_only")),
                    "added_at": w["added_at"],
                    "last_poll_at": w["last_poll_at"], "last_error": w["last_error"],
                    "stats": store.watch_stats(w["id"]),
                }
                for w in watches
            ],
            "items": counts,
        }
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    print("数据目录：%s" % paths.root)
    print("配置文件：%s" % paths.config)
    print("数据库：%s" % paths.db)
    print("Cookie 文件：%s（%s）" % (paths.cookies, "存在" if cookie_exists else "不存在"))
    if args.offline:
        print("登录状态：%s" % ("Cookie 文件存在（未联网校验）" if cookie_exists else "未登录"))
    elif logged_in:
        print("登录状态：已登录 · %s（mid=%s%s）" % (uname, mid, "，大会员" if vip else ""))
    elif cookie_exists:
        print("登录状态：未登录或 Cookie 已失效（请重新运行 bingpopo login）")
    else:
        print("登录状态：未登录（仅公开内容可用；收藏夹与高清画质需要登录）")

    enabled_n = sum(1 for w in watches if w["enabled"])
    print("追更项：%d 个（启用 %d）" % (len(watches), enabled_n))
    for w in watches:
        stats = store.watch_stats(w["id"])
        total = sum(stats.values())
        line = "  #%d [%s] %s  目标 %s %s  %s  %s  条目 %d（done %d / pending %d / failed %d / deleted %d）" % (
            w["id"], KIND_TEXT.get(w["kind"], w["kind"]), w["name"],
            "space" if w["kind"] == "up" else "fav", w["target_id"],
            "启用" if w["enabled"] else "停用",
            "音频模式" if w.get("audio_only") else "视频模式",
            total,
            stats.get("done", 0), stats.get("pending", 0),
            stats.get("failed", 0), stats.get("deleted", 0),
        )
        if w["last_error"]:
            line += "  最近错误：%s" % w["last_error"]
        print(line)
    if not watches:
        print("  （空）用 `bingpopo add <链接>` 添加")
    if counts:
        print("条目统计：" + "  ".join("%s=%d" % (k, counts[k]) for k in sorted(counts)))
    else:
        print("条目统计：无")
    return 0


def cmd_add(args, paths: Paths, cfg, store: Store) -> int:
    try:
        info = classify_url(args.url)
    except WatchError as e:
        print("无法添加：%s" % e)
        return 2
    kind, target = info["kind"], info["target_id"]
    existing = store.get_watch_by_target(kind, target)
    if existing:
        print("已在追更列表中：#%d %s（%s %s）" % (
            existing["id"], existing["name"], KIND_TEXT[kind], target))
        return 1

    # 音频模式：--audio-only 优先；没带 flag 时用 config 的 download.audio_only 作默认
    audio_only = args.audio_only
    if audio_only is None:
        audio_only = bool((cfg.get("download") or {}).get("audio_only", False))

    name = (args.name or "").strip() or None
    client = None
    need_name = not name and not args.no_fetch
    need_baseline = not args.backfill and not args.no_fetch
    if need_name or need_baseline:
        client = make_client(paths)
    if need_name:
        name = resolve_watch_name(client, kind, target)
    if not name:
        name = default_watch_name(kind, target)

    # 默认：把当前可见条目记为基线（只追之后的新内容）；--backfill：不记基线，下一轮全量入队
    baseline = ""
    baseline_state = "backfill"   # backfill / ok / pending
    baseline_warning = ""
    if not args.backfill:
        if args.no_fetch:
            baseline = pending_baseline_json()
            baseline_state = "pending"
        else:
            try:
                baseline = json.dumps(
                    capture_baseline(client, kind, target, cfg.get("poll")),
                    ensure_ascii=False)
                baseline_state = "ok"
            except Exception as e:
                baseline = pending_baseline_json()
                baseline_state = "pending"
                baseline_warning = str(e)

    try:
        wid = store.add_watch(kind, target, name, baseline=baseline,
                              audio_only=audio_only)
    except DuplicateWatch as e:
        print("已在追更列表中：#%d" % e.existing_id)
        return 1

    watch = store.get_watch(wid)
    idx = None
    try:
        root = archive.watch_root(archive.downloads_root(paths.root, cfg), watch)
        idx = archive.write_index(watch, [], root)
    except Exception as e:
        log.debug("初始化索引失败：%s", e)

    target_text = "%s %s" % ("space" if kind == "up" else "fav", target)
    audio_fmt = str((cfg.get("download") or {}).get("audio_format") or "m4a").lower()
    audio_ext = {"mp3": ".mp3", "flac": ".flac"}.get(audio_fmt, ".m4a")
    mode_note = ("；音频模式：只下音频（%s）+ 封面，不下视频" % audio_ext) if audio_only else ""
    if baseline_state == "backfill":
        print("已添加 #%d [%s] %s（目标 %s）%s；--backfill：下一轮 `bingpopo once` 会把当前可见条目全部入队下载。"
              % (wid, KIND_TEXT[kind], name, target_text, mode_note))
    elif baseline_state == "ok":
        print("已添加 #%d [%s] %s（目标 %s）%s；已把当前可见条目记为已见，之后的新投稿 / 新收藏才会入队下载。"
              % (wid, KIND_TEXT[kind], name, target_text, mode_note))
    else:
        print("已添加 #%d [%s] %s（目标 %s）%s；基线待建立：首次成功轮询时把当时可见内容记为已见（不入队不下载）。"
              % (wid, KIND_TEXT[kind], name, target_text, mode_note))
        if baseline_warning:
            print("提示：暂时无法获取当前列表（%s），已按“基线待建立”处理。" % baseline_warning)
    if idx is not None:
        print("初始索引：%s" % idx)
    if baseline_state == "backfill":
        print("提示：只想追添加之后的新内容，去掉 --backfill 重新添加即可（默认只记基线）。")
    if audio_only:
        print("提示：音频模式只保存音频（%s）和封面（不抓弹幕/字幕）；"
              "用 `bingpopo config download.audio_format mp3|flac` 可换输出格式，"
              "用 `bingpopo mode %d video` 可切回视频模式。" % (audio_ext, wid))
    return 0


def cmd_index(args, paths: Paths, cfg, store: Store) -> int:
    root = archive.downloads_root(paths.root, cfg)
    if args.watch is not None:
        # 指定 --watch 时照旧：无论是否停用都重建
        w = store.get_watch(args.watch)
        if not w:
            print("没有 id=%d 的追更项" % args.watch)
            return 1
        watches = [w]
    else:
        all_watches = store.list_watches()
        if not all_watches:
            print("追更列表为空，没有可生成的索引。")
            return 0
        watches = [w for w in all_watches if args.all or w["enabled"]]
        if not watches:
            print("没有启用的追更项；如需包含已停用（enabled=0）的追更项请加 --all。")
            return 0
    for w in watches:
        items = store.items_by_watch(w["id"])
        path = archive.write_index(w, items, archive.watch_root(root, w))
        print("已重建索引：%s（%d 条条目）" % (path, len(items)))
    return 0


def cmd_list(args, paths: Paths, cfg, store: Store) -> int:
    watches = store.list_watches()
    if args.json:
        data = []
        for w in watches:
            row = dict(w)
            row["enabled"] = bool(row.get("enabled"))
            row["audio_only"] = bool(row.get("audio_only"))
            row["stats"] = store.watch_stats(w["id"])
            data.append(row)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    if not watches:
        print("追更列表为空。用 `bingpopo add <空间或收藏夹链接>` 添加。")
        return 0
    headers = ["ID", "类型", "名称", "目标", "启用", "模式", "条目（done/deleted）", "添加时间"]
    rows = []
    for w in watches:
        stats = store.watch_stats(w["id"])
        total = sum(stats.values())
        rows.append([
            str(w["id"]),
            KIND_TEXT.get(w["kind"], w["kind"]),
            w["name"],
            "%s %s" % ("space" if w["kind"] == "up" else "fav", w["target_id"]),
            "是" if w["enabled"] else "否",
            "音频" if w.get("audio_only") else "视频",
            "%d（%d/%d）" % (total, stats.get("done", 0), stats.get("deleted", 0)),
            w["added_at"],
        ])
    widths = [max([_w(h)] + [_w(r[i]) for r in rows]) for i, h in enumerate(headers)]

    def fmt(cols):
        return "  ".join(pad(c, widths[i]) for i, c in enumerate(cols)).rstrip()

    print(fmt(headers))
    print(fmt(["-" * w for w in widths]))
    for r in rows:
        print(fmt(r))
    return 0


def cmd_remove(args, paths: Paths, cfg, store: Store) -> int:
    w = store.get_watch(args.id)
    if not w:
        print("没有 id=%d 的追更项" % args.id)
        return 1
    n = store.count_items(w["id"])
    store.remove_watch(w["id"])
    print("已移除 #%d [%s] %s（同时删除账本 %d 条；已下载的文件保留在磁盘上）" % (
        w["id"], KIND_TEXT.get(w["kind"], w["kind"]), w["name"], n))
    return 0


def cmd_mode(args, paths: Paths, cfg, store: Store) -> int:
    """切换追更项的下载模式：audio = 只下音频（按 download.audio_format，默认 .m4a）+ 封面；video = 视频 + 音频。"""
    w = store.get_watch(args.id)
    if not w:
        print("没有 id=%d 的追更项" % args.id)
        return 1
    audio_only = args.mode == "audio"
    if bool(w.get("audio_only")) == audio_only:
        print("#%d [%s] %s 已经是%s模式，无需修改。" % (
            w["id"], KIND_TEXT.get(w["kind"], w["kind"]), w["name"],
            "音频" if audio_only else "视频"))
        return 0
    store.set_watch_audio_only(w["id"], audio_only)
    if audio_only:
        audio_fmt = str((cfg.get("download") or {}).get("audio_format") or "m4a").lower()
        audio_ext = {"mp3": ".mp3", "flac": ".flac"}.get(audio_fmt, ".m4a")
        print("已切换 #%d [%s] %s 为音频模式：之后的新条目只下音频（%s）+ 封面，不下视频、不抓弹幕/字幕。"
              % (w["id"], KIND_TEXT.get(w["kind"], w["kind"]), w["name"], audio_ext))
    else:
        print("已切换 #%d [%s] %s 为视频模式：之后的新条目下载视频 + 音频并封装。"
              % (w["id"], KIND_TEXT.get(w["kind"], w["kind"]), w["name"]))
    print("提示：只影响之后的下载；已下载的文件不转换、不删除。")
    return 0


def print_round(res) -> None:
    print("—— 本轮结果 ——")
    print("追更项：%d 个（成功扫描 %d）" % (res.watches, res.scanned))
    print("新入队：%d   新完成：%d   新删除（收藏夹留底）：%d   下载失败：%d" % (
        res.enqueued, len(res.completed), len(res.deleted), len(res.failed)))
    if res.new_items:
        print("新入队明细：")
        for it in res.new_items:
            print("  + [%s] %s P%d %s" % (
                it.get("watch_name") or "", it.get("bvid") or "",
                it.get("page") or 1, it.get("title") or ""))
    if res.completed:
        print("新完成明细：")
        for it in res.completed:
            print("  ✓ [%s] %s P%d %s → %s" % (
                it.get("watch_name") or "", it.get("bvid") or "",
                it.get("page") or 1, it.get("title") or "", it.get("file_path") or ""))
    if res.deleted:
        print("新删除明细（本地文件保留）：")
        for it in res.deleted:
            print("  ✗ [%s] %s %s（%s）" % (
                it.get("watch_name") or "", it.get("bvid") or "",
                it.get("title") or "", it.get("file_path") or "无本地文件"))
    if res.failed:
        print("下载失败明细：")
        for it in res.failed:
            print("  ! [%s] %s P%d %s：%s" % (
                it.get("watch_name") or "", it.get("bvid") or "",
                it.get("page") or 1, it.get("title") or "", it.get("error") or ""))
    if res.errors:
        print("轮询错误：")
        for e in res.errors:
            print("  ! %s" % e)
    if res.aborted:
        print("本轮提前中止：%s" % res.aborted)


def cmd_once(args, paths: Paths, cfg, store: Store) -> int:
    sched = Scheduler(store, cfg, client=make_client(paths), data_dir=paths.root)
    try:
        res = sched.run_round(scan_only=args.scan_only)
    except KeyboardInterrupt:
        print("\n已中断。")
        return 130
    print_round(res)
    return 0 if res.ok else 1


def _install_windows_ctrl_break():
    """Windows 下 Ctrl-Break 默认直接杀进程；改为 KeyboardInterrupt 让 run 干净退出。"""
    if os.name != "nt":
        return
    try:
        import signal
        sig = getattr(signal, "SIGBREAK", None)
        if sig is not None:
            signal.signal(sig, signal.default_int_handler)
    except (ValueError, OSError, AttributeError):
        pass


def cmd_run(args, paths: Paths, cfg, store: Store) -> int:
    _install_windows_ctrl_break()
    interval = args.interval
    if interval is None:
        interval = int((cfg.get("poll") or {}).get("interval", 1200))
    interval = max(0, int(interval))
    sched = Scheduler(store, cfg, client=make_client(paths), data_dir=paths.root)
    print("开始常驻轮询：每 %d 秒一轮（%s），Ctrl-C 退出。" % (
        interval, "仅扫描不下载" if args.scan_only else "扫描并下载"))
    log.info("run 启动 interval=%ss scan_only=%s", interval, args.scan_only)
    while True:
        try:
            res = sched.run_round(scan_only=args.scan_only)
            print_round(res)
            nxt = datetime.datetime.now() + datetime.timedelta(seconds=interval)
            print("下一轮：%s（%d 秒后）" % (nxt.strftime("%Y-%m-%d %H:%M:%S"), interval))
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\n已停止（Ctrl-C）。")
            log.info("run 停止")
            return 0
        except Exception:
            log.exception("本轮发生未预期异常，%d 秒后重试", interval)
            try:
                time.sleep(interval)
            except KeyboardInterrupt:
                print("\n已停止（Ctrl-C）。")
                log.info("run 停止")
                return 0


def _parse_config_value(default_value, raw):
    """按默认值类型解析命令行里的配置值（bool / int / float / str）。"""
    if isinstance(default_value, bool):
        s = str(raw).strip().lower()
        if s in ("true", "1", "yes", "on"):
            return True
        if s in ("false", "0", "no", "off"):
            return False
        raise ValueError("需要 true / false，收到 %r" % raw)
    if isinstance(default_value, int):
        try:
            return int(str(raw).strip())
        except ValueError:
            raise ValueError("需要整数，收到 %r" % raw)
    if isinstance(default_value, float):
        try:
            return float(str(raw).strip())
        except ValueError:
            raise ValueError("需要数字，收到 %r" % raw)
    return str(raw)


def cmd_config(args, paths: Paths, cfg, store: Store) -> int:
    """显示当前配置；``config <节.键> <值>`` 修改配置并写回 config.json。"""
    if args.key:
        if args.value is None:
            print("用法：bingpopo config <配置项> <值>  例如：bingpopo config download.audio_format mp3")
            return 2
        parts = args.key.split(".")
        if len(parts) != 2:
            print("配置项需写成 节.键，例如 download.audio_format（audio_format 可取 m4a / mp3 / flac）")
            return 2
        sec, key = parts
        defaults = DEFAULT_CONFIG.get(sec) or {}
        if key not in defaults:
            names = "、".join("%s.%s" % (s, k) for s in DEFAULT_CONFIG for k in DEFAULT_CONFIG[s])
            print("没有这个配置项：%s（可用：%s）" % (args.key, names))
            return 2
        try:
            val = _parse_config_value(defaults[key], args.value)
        except ValueError as e:
            print("配置值无效：%s" % e)
            return 2
        old = (cfg.get(sec) or {}).get(key)
        cfg.setdefault(sec, {})[key] = val
        try:
            validate_config(cfg)
        except ConfigError as e:
            print("配置值无效：%s" % e)
            return 1
        save_config(paths, cfg)
        print("已更新 %s：%r → %r（已写入 %s）" % (args.key, old, val, paths.config))
    print("数据目录：%s" % paths.root)
    print("配置文件：%s" % paths.config)
    print("当前生效配置：")
    print(json.dumps(cfg, ensure_ascii=False, indent=2))
    return 0


# --------------------------------------------------------------------------
# 参数解析
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    data_parent = argparse.ArgumentParser(add_help=False)
    data_parent.add_argument(
        "--data-dir", default=argparse.SUPPRESS, metavar="DIR",
        help="数据目录（默认 %%LOCALAPPDATA%%\\bingpopo，可用 BINGPOPO_DATA_DIR 覆盖）")

    parser = argparse.ArgumentParser(
        prog="bingpopo",
        description="冰魄魄 — B 站 UP 主 / 收藏夹追更归档器：无人值守地跟踪更新、自动下载、被删留底。",
        epilog="作者 冰魄暗魂 · B站 space.bilibili.com/2662258 · GitHub github.com/bingpoanhun",
    )
    parser.add_argument(
        "--data-dir", default=None, metavar="DIR",
        help="数据目录（默认 %%LOCALAPPDATA%%\\bingpopo，可用 BINGPOPO_DATA_DIR 覆盖）")
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    sub = parser.add_subparsers(dest="command", metavar="<命令>")

    p = sub.add_parser("login", parents=[data_parent], help="扫码登录 B 站并保存 Cookie")
    p.set_defaults(func=cmd_login)

    p = sub.add_parser("status", parents=[data_parent],
                       help="查看登录状态、追更项与账本统计")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.add_argument("--offline", action="store_true", help="不联网校验 Cookie")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("add", parents=[data_parent],
                       help="添加 UP 主空间或收藏夹（默认只记当前可见内容为已见，之后有新才下）")
    p.add_argument("url", help="space.bilibili.com/<mid> 或 .../favlist?fid=<id> 或 .../medialist/detail/ml<id>")
    p.add_argument("--name", help="自定义追更名（同时用作下载子目录名）")
    p.add_argument("--backfill", action="store_true",
                   help="把当前可见条目全部入队补下（默认只把当前可见内容记为基线，之后有新才下）")
    p.add_argument("--no-fetch", action="store_true",
                   help="不联网：不解析名称、不抓初始列表；首次轮询时自动把当时可见内容记为基线")
    p.add_argument("--audio-only", action="store_true", default=None,
                   help="音频模式：该追更项只下音频（按 download.audio_format 输出 m4a/mp3/flac，默认 .m4a）"
                        "+ 封面，不下视频、不抓弹幕/字幕"
                        "（不带此开关时用 config 的 download.audio_only 作默认）")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("list", parents=[data_parent], help="列出追更项")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("mode", parents=[data_parent],
                       help="切换追更项的下载模式：audio = 只下音频 + 封面；video = 视频 + 音频")
    p.add_argument("id", type=int, help="追更项 ID")
    p.add_argument("mode", choices=("audio", "video"), help="audio 或 video")
    p.set_defaults(func=cmd_mode)

    p = sub.add_parser("remove", parents=[data_parent],
                       help="移除追更项（删除账本，不删已下载文件）")
    p.add_argument("id", type=int, help="追更项 ID")
    p.set_defaults(func=cmd_remove)

    p = sub.add_parser("index", parents=[data_parent],
                       help="重建 watch 根目录下的 索引.md（每次 once/run 有变化会自动重写；默认跳过停用项）")
    p.add_argument("--watch", type=int, default=None, metavar="N",
                   help="只重建指定追更项 ID 的索引（无论是否停用；默认重建全部启用的）")
    p.add_argument("--all", action="store_true",
                   help="包含已停用（enabled=0）的追更项（默认跳过停用项）")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("once", parents=[data_parent], help="扫描一轮并下载本轮新条目")
    p.add_argument("--scan-only", action="store_true", help="只扫描入账，不下载")
    p.set_defaults(func=cmd_once)

    p = sub.add_parser("run", parents=[data_parent],
                       help="常驻循环：按间隔反复扫描/下载，Ctrl-C 退出")
    p.add_argument("--interval", type=int, default=None,
                   help="轮询间隔秒数（默认取 config.json 的 poll.interval，1200）")
    p.add_argument("--scan-only", action="store_true", help="只扫描入账，不下载")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("config", parents=[data_parent],
                       help="显示或修改配置：config <配置项> <值>（如 config download.audio_format mp3）")
    p.add_argument("key", nargs="?", help="配置项（节.键），如 download.audio_format")
    p.add_argument("value", nargs="?", help="新值，如 mp3 / flac / m4a")
    p.set_defaults(func=cmd_config)

    return parser


def main(argv=None) -> int:
    _relax_console_encoding()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        paths = Paths(resolve_data_dir(getattr(args, "data_dir", None)))
        paths.ensure()
        setup_logging(paths)
        cfg = load_config(paths)
    except ConfigError as e:
        print("配置错误：%s" % e)
        return 1
    except OSError as e:
        print("无法准备数据目录：%s" % e)
        return 1
    store = Store(paths.db)
    try:
        return int(args.func(args, paths, cfg, store) or 0)
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
