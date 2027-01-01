# -*- coding: utf-8 -*-
"""「追更」页：在 GUI 里管理 bingpopo 的追更账本（复用 CLI 的 store / scheduler / watchlist）。

数据目录与命令行 ``bingpopo`` 完全一致（``bingpopo.config.resolve_data_dir()``：
默认 ``%LOCALAPPDATA%\\bingpopo``，可用 ``BINGPOPO_DATA_DIR`` 覆盖）：
账本 ``state.db``、配置 ``config.json``、下载 ``downloads/``、日志 ``logs/``。
登录态直接复用 GUI 的 ``BiliClient``（同一个 CookieJar），并把 GUI 的 cookies.json
同步一份到追更数据目录，这样终端里运行 ``bingpopo once/status`` 也是已登录状态。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView,
                               QMessageBox, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from qfluentwidgets import (BodyLabel, CaptionLabel, CardWidget, CheckBox,
                            ComboBox, LineEdit, PrimaryPushButton, PushButton,
                            TableWidget, TitleLabel, isDarkTheme)

from bingpopo import archive as bp_archive
from bingpopo import config as bp_config
from bingpopo import core as bp_core
from bingpopo import store as bp_store
from bingpopo import watchlist as bp_watchlist
from bingpopo.scheduler import Scheduler
from bingpopo.watchlist import (KIND_TEXT, WatchError, capture_baseline,
                                classify_url, default_watch_name,
                                pending_baseline_json, resolve_watch_name)

from bingpopo_gui import core as gui_core

# 常驻轮询间隔选项（秒）
POLL_INTERVAL_CHOICES = [
    ('5 分钟', 300), ('10 分钟', 600), ('20 分钟', 1200),
    ('30 分钟', 1800), ('1 小时', 3600), ('2 小时', 7200), ('6 小时', 21600),
]

# 音频模式输出格式（写 config 的 download.audio_format）
AUDIO_FORMAT_CHOICES = [
    ('m4a（原流直存）', 'm4a'),
    ('mp3（320k）', 'mp3'),
    ('flac（无损）', 'flac'),
]


def translate_error(e):
    """GUI 内核异常 → bingpopo.core 异常（调度器按后者做 isinstance 判断）。"""
    if isinstance(e, bp_core.BiliError):
        return e
    if isinstance(e, gui_core.RateLimited):
        return bp_core.RateLimited(str(e))
    if isinstance(e, gui_core.LoginRequired):
        return bp_core.LoginRequired(str(e))
    if isinstance(e, gui_core.BiliError):
        return bp_core.BiliError(str(e))
    if isinstance(e, gui_core.Cancelled):
        return bp_core.Cancelled(str(e))
    return e


class ArchiveClient:
    """把 GUI 的 BiliClient 包成 bingpopo 调度器可用的客户端（共享同一份登录态）。"""

    def __init__(self, client):
        self._client = client

    def _invoke(self, name, *args, **kwargs):
        try:
            return getattr(self._client, name)(*args, **kwargs)
        except Exception as e:
            mapped = translate_error(e)
            if mapped is e:
                raise
            raise mapped from e

    def get_space_videos(self, mid, pn=1, ps=30, order='pubdate', keyword=''):
        return self._invoke('get_space_videos', mid, pn=pn, ps=ps,
                            order=order, keyword=keyword)

    def get_fav_items(self, media_id, pn=1, ps=20, keyword='', order='mtime'):
        return self._invoke('get_fav_items', media_id, pn=pn, ps=ps,
                            keyword=keyword, order=order)

    def get_pagelist(self, bvid=None, aid=None):
        return self._invoke('get_pagelist', bvid=bvid, aid=aid)

    def get_streams(self, bvid=None, cid=None, ep_id=None, aid=None):
        return self._invoke('get_streams', bvid=bvid, cid=cid,
                            ep_id=ep_id, aid=aid)

    def download_file(self, url, save_path, threads=8, referer=None, **kwargs):
        if referer is None:
            referer = gui_core.REFERER
        try:
            return gui_core.BiliClient.download_file(
                url, save_path, threads=threads, referer=referer, **kwargs)
        except Exception as e:
            mapped = translate_error(e)
            if mapped is e:
                raise
            raise mapped from e

    def fetch_cover(self, url, save_path):
        return self._invoke('fetch_cover', url, save_path)

    def fetch_danmaku_xml(self, cid, save_path):
        return self._invoke('fetch_danmaku_xml', cid, save_path)

    def fetch_subtitle(self, bvid, cid, save_path, aid=None):
        return self._invoke('fetch_subtitle', bvid, cid, save_path, aid=aid)


def sync_cookies_to_archive(gui_cookies, archive_cookies):
    """把 GUI 的 cookies.json 同步到追更数据目录（CLI 也用它登录）。

    只在 GUI 的 cookies 比追更目录里新时才覆盖；返回是否复制成功。
    """
    try:
        if not os.path.isfile(gui_cookies):
            return False
        newer = (not os.path.isfile(archive_cookies) or
                 os.path.getmtime(gui_cookies) > os.path.getmtime(archive_cookies))
        if not newer:
            return False
        os.makedirs(os.path.dirname(archive_cookies) or '.', exist_ok=True)
        shutil.copy2(gui_cookies, archive_cookies)
        return True
    except OSError:
        return False


def _ensure_cli_ffmpeg():
    """GUI 的 find_ffmpeg() 可能只在程序目录找到 ffmpeg；让 bingpopo.core 也用它。"""
    if not os.environ.get('BINGPOPO_FFMPEG'):
        try:
            path = gui_core.find_ffmpeg()
        except Exception:
            path = None
        if path:
            os.environ['BINGPOPO_FFMPEG'] = path


class ArchiveService:
    """追更账本 / 配置 / 调度器的服务层（不依赖 Qt，便于单测）。"""

    def __init__(self, client, data_dir=None, log_to_file=True):
        _ensure_cli_ffmpeg()
        self.data_dir = Path(data_dir) if data_dir else bp_config.resolve_data_dir()
        self.paths = bp_config.Paths(self.data_dir)
        self.paths.ensure()
        self.cfg = bp_config.load_config(self.paths)
        self.store = bp_store.Store(self.paths.db)
        self.client = ArchiveClient(client)
        self._log_ready = False
        if log_to_file:
            self._setup_logging()

    def _setup_logging(self):
        logger = logging.getLogger('bingpopo')
        logger.setLevel(logging.INFO)
        if not any(getattr(h, '_bingpopo_gui', False) for h in logger.handlers):
            try:
                fh = logging.FileHandler(self.paths.logs / 'bingpopo.log',
                                         encoding='utf-8')
                fh.setFormatter(logging.Formatter(
                    '%(asctime)s %(levelname)s %(message)s'))
                fh._bingpopo_gui = True
                logger.addHandler(fh)
            except OSError:
                pass

    def reload_config(self):
        self.cfg = bp_config.load_config(self.paths)
        return self.cfg

    def save_config(self):
        bp_config.save_config(self.paths, self.cfg)

    def scheduler(self):
        return Scheduler(self.store, self.cfg, client=self.client,
                         data_dir=self.paths.root)

    def download_root(self):
        return bp_archive.downloads_root(self.paths.root, self.cfg)

    def snapshots(self):
        watches = self.store.list_watches()
        counts = self.store.counts()
        deleted = self.store.items_by_status('deleted')
        stats = {w['id']: self.store.watch_stats(w['id']) for w in watches}
        return {'watches': watches, 'counts': counts,
                'deleted': deleted, 'stats': stats}

    def add_watch(self, text, audio_only=False, backfill=False):
        """添加追更项：默认把当前可见内容记为基线（只追之后的新内容）。"""
        info = classify_url(text)
        kind, target = info['kind'], info['target_id']
        existing = self.store.get_watch_by_target(kind, target)
        if existing:
            raise bp_store.DuplicateWatch(existing['id'])

        name = None
        baseline = ''
        state = 'backfill'
        warning = ''
        if kind == 'fav' and not backfill:
            # 先探一下收藏夹元信息（名称 / 总数），避免对巨大收藏夹翻几百页建基线
            probe = self.client.get_fav_items(int(target), pn=1, ps=1)
            name = (probe.get('title') or '').strip() or None
            total = int(probe.get('total') or 0)
            poll = self.cfg.get('poll') or {}
            limit = (int(poll.get('fav_page_size') or 20) *
                     int(poll.get('max_fav_pages') or 100))
            if total > limit:
                baseline = pending_baseline_json()
                state = 'pending'
                warning = ('收藏夹共 %d 条，超过基线上限 %d；已按「基线待建立」处理'
                           % (total, limit))
            else:
                try:
                    baseline = json.dumps(
                        capture_baseline(self.client, kind, target, poll),
                        ensure_ascii=False)
                    state = 'ok'
                except Exception as e:
                    baseline = pending_baseline_json()
                    state = 'pending'
                    warning = str(e)
        elif not backfill:
            try:
                name = resolve_watch_name(self.client, kind, target)
                baseline = json.dumps(
                    capture_baseline(self.client, kind, target,
                                     self.cfg.get('poll')),
                    ensure_ascii=False)
                state = 'ok'
            except Exception as e:
                baseline = pending_baseline_json()
                state = 'pending'
                warning = str(e)
        else:
            try:
                name = resolve_watch_name(self.client, kind, target)
            except Exception:
                name = None

        name = (name or '').strip() or default_watch_name(kind, target)
        wid = self.store.add_watch(kind, target, name, baseline=baseline,
                                   audio_only=bool(audio_only))
        watch = self.store.get_watch(wid)
        try:
            root = bp_archive.watch_root(self.download_root(), watch)
            bp_archive.write_index(watch, [], root)
        except OSError:
            pass
        return {'id': wid, 'name': name, 'kind': kind, 'target_id': target,
                'audio_only': bool(audio_only), 'state': state,
                'warning': warning}

    def remove_watch(self, watch_id):
        return self.store.remove_watch(watch_id)

    def set_enabled(self, watch_id, enabled):
        self.store.set_watch_enabled(watch_id, bool(enabled))

    def set_audio_only(self, watch_id, audio_only):
        self.store.set_watch_audio_only(watch_id, bool(audio_only))

    def rebuild_indexes(self):
        sched = self.scheduler()
        done = 0
        errors = []
        for w in self.store.list_watches():
            try:
                sched.write_watch_index(w)
                done += 1
            except Exception as e:
                errors.append('%s: %s' % (w.get('name'), e))
        return done, errors

    def index_path(self, watch):
        root = bp_archive.watch_root(self.download_root(), watch)
        return root / bp_archive.INDEX_NAME

    def run_round(self, scan_only=False):
        self.reload_config()
        return self.scheduler().run_round(scan_only=scan_only)


def format_round(res):
    """把 RoundResult 汇总成一行中文状态。"""
    parts = ['扫描 %d/%d 项' % (res.scanned, res.watches),
             '新入账 %d' % len(res.new_items),
             '完成 %d' % len(res.completed),
             '失败 %d' % len(res.failed),
             '已消失 %d' % len(res.deleted)]
    if res.errors:
        parts.append('错误 %d（%s）' % (len(res.errors),
                                     res.errors[0][:60]))
    if res.aborted:
        parts.append('中止：%s' % res.aborted[:60])
    return '本轮：' + ' · '.join(parts)


class ArchivePage(QWidget):
    """追更页：追更项表格 + 一轮 / 常驻轮询 / 重建索引 + 账本统计 + 已消失留底。"""

    sig_round_done = Signal(int, str, bool)   # 请求序号, 汇总文本, 成功?
    sig_refresh = Signal()
    sig_status = Signal(str)
    sig_add_done = Signal(int, str, bool)     # 请求序号, 文本, 成功?
    sig_simple_done = Signal(int, str, bool)

    WATCH_COLS = ['启用', '名称', '类型', '目标 ID', '音频模式',
                  '已下 / 条目', '上次扫描', '错误']
    DELETED_COLS = ['标题', 'BV', 'UP 主', '本地留底文件']

    def __init__(self, app, data_dir=None, cookies_path=None, parent=None):
        super().__init__(parent)
        self.app = app
        self.setObjectName('ArchivePage')
        self._cookies_path = cookies_path or ''
        self.service = ArchiveService(app.client, data_dir=data_dir)
        self._filling = False
        self._busy = False
        self._loop_enabled = False
        self._seq = 0
        self._log_handler = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 20, 28, 20)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.addWidget(TitleLabel('追更', self))
        self.dir_label = CaptionLabel('数据目录：%s' % self.service.paths.root, self)
        self.dir_label.setTextColor(QColor('#5c6672'), QColor('#8a93a3'))
        head.addSpacing(12)
        head.addWidget(self.dir_label)
        head.addStretch(1)
        self.btn_open_dir = PushButton('打开下载目录', self)
        self.btn_open_dir.clicked.connect(self.open_download_dir)
        head.addWidget(self.btn_open_dir)
        self.btn_open_index = PushButton('打开 索引.md', self)
        self.btn_open_index.clicked.connect(self.open_index_md)
        head.addWidget(self.btn_open_index)
        lay.addLayout(head)

        # ---------- 添加追更项 ----------
        add_card = CardWidget(self)
        al = QVBoxLayout(add_card)
        al.setContentsMargins(16, 12, 16, 12)
        al.setSpacing(8)
        row1 = QHBoxLayout()
        self.url_edit = LineEdit(add_card)
        self.url_edit.setPlaceholderText(
            '粘贴 UP 主空间链接（space.bilibili.com/123）或收藏夹链接（...favlist?fid=456）')
        row1.addWidget(self.url_edit, 1)
        self.ck_audio = CheckBox('音频模式（只下音频 + 封面）', add_card)
        self.ck_audio.setToolTip('只下音频流 + 封面，不下视频、不抓弹幕/字幕；'
                                 '输出格式用下方「音频格式」选择（m4a / mp3 / flac）')
        row1.addWidget(self.ck_audio)
        self.ck_backfill = CheckBox('补下当前可见（backfill）', add_card)
        self.ck_backfill.setToolTip('默认只把当前可见内容记为基线、之后的新内容才下载；勾上则下一轮把当前可见内容全部入队')
        row1.addWidget(self.ck_backfill)
        self.btn_add = PrimaryPushButton('添加', add_card)
        self.btn_add.clicked.connect(self.add_watch)
        row1.addWidget(self.btn_add)
        al.addLayout(row1)
        lay.addWidget(add_card)

        # ---------- 操作按钮 ----------
        ctrl_card = CardWidget(self)
        cl = QVBoxLayout(ctrl_card)
        cl.setContentsMargins(16, 12, 16, 12)
        cl.setSpacing(8)
        row2 = QHBoxLayout()
        self.btn_once = PrimaryPushButton('立即扫一轮', ctrl_card)
        self.btn_once.clicked.connect(self.run_once)
        row2.addWidget(self.btn_once)
        self.btn_loop = PushButton('常驻轮询：关', ctrl_card)
        self.btn_loop.clicked.connect(self.toggle_loop)
        row2.addWidget(self.btn_loop)
        row2.addWidget(CaptionLabel('间隔', ctrl_card))
        self.cb_interval = ComboBox(ctrl_card)
        self.cb_interval.addItems([name for name, _ in POLL_INTERVAL_CHOICES])
        self.cb_interval.setFixedWidth(130)
        self.cb_interval.currentTextChanged.connect(self.on_interval_changed)
        row2.addWidget(self.cb_interval)
        row2.addWidget(CaptionLabel('音频格式', ctrl_card))
        self.cb_audio_format = ComboBox(ctrl_card)
        self.cb_audio_format.addItems([name for name, _ in AUDIO_FORMAT_CHOICES])
        self.cb_audio_format.setFixedWidth(140)
        self.cb_audio_format.setToolTip('音频模式的输出格式（写进 config.json 的 download.audio_format）：\n'
                                        'm4a = 原流直接保存不重编码（默认）\n'
                                        'mp3 = 转成 320k mp3\n'
                                        'flac = 转成无损 flac（原流本身是 FLAC 时直接保存）')
        self.cb_audio_format.currentTextChanged.connect(self.on_audio_format_changed)
        row2.addWidget(self.cb_audio_format)
        self.btn_index = PushButton('重建索引', ctrl_card)
        self.btn_index.clicked.connect(self.rebuild_index)
        row2.addWidget(self.btn_index)
        self.btn_delete = PushButton('删除选中', ctrl_card)
        self.btn_delete.clicked.connect(self.delete_selected)
        row2.addWidget(self.btn_delete)
        row2.addStretch(1)
        self.stats_label = CaptionLabel('', ctrl_card)
        self.stats_label.setTextColor(QColor('#58a6ff'), QColor('#58a6ff'))
        row2.addWidget(self.stats_label)
        cl.addLayout(row2)
        self.status_label = CaptionLabel('就绪', ctrl_card)
        self.status_label.setTextColor(QColor('#5c6672'), QColor('#a8b3c2'))
        self.status_label.setWordWrap(True)
        cl.addWidget(self.status_label)
        lay.addWidget(ctrl_card)

        # ---------- 追更列表 ----------
        self.table = TableWidget(self)
        self.table.setColumnCount(len(self.WATCH_COLS))
        self.table.setHorizontalHeaderLabels(self.WATCH_COLS)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setStretchLastSection(True)
        for col, width in ((0, 56), (1, 220), (2, 76), (3, 120),
                           (4, 86), (5, 100), (6, 150)):
            self.table.setColumnWidth(col, width)
        self.table.itemChanged.connect(self._on_table_item_changed)
        lay.addWidget(self.table, 3)

        # ---------- 已消失（本地留底） ----------
        del_head = QHBoxLayout()
        del_head.addWidget(BodyLabel('已消失（本地留底）', self))
        del_head.addStretch(1)
        lay.addLayout(del_head)
        self.deleted_table = TableWidget(self)
        self.deleted_table.setColumnCount(len(self.DELETED_COLS))
        self.deleted_table.setHorizontalHeaderLabels(self.DELETED_COLS)
        self.deleted_table.setBorderVisible(True)
        self.deleted_table.setBorderRadius(8)
        self.deleted_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.deleted_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.deleted_table.verticalHeader().setDefaultSectionSize(34)
        self.deleted_table.verticalHeader().setVisible(False)
        self.deleted_table.horizontalHeader().setStretchLastSection(True)
        for col, width in ((0, 320), (1, 130), (2, 160)):
            self.deleted_table.setColumnWidth(col, width)
        self.deleted_table.setMinimumHeight(110)
        lay.addWidget(self.deleted_table, 2)

        self.sig_round_done.connect(self._on_round_done)
        self.sig_refresh.connect(self.refresh_ui)
        self.sig_status.connect(self._set_status)
        self.sig_add_done.connect(self._on_add_done)
        self.sig_simple_done.connect(self._on_simple_done)

        self._loop_timer = QTimer(self)
        self._loop_timer.setSingleShot(True)
        self._loop_timer.timeout.connect(self._on_loop_timeout)

        self._sync_interval_combo()
        self._sync_audio_format_combo()
        self._attach_log_bridge()
        self.sync_cookies()
        self.refresh_ui()

    # ---------- 基础 ----------

    def _set_status(self, text):
        try:
            self.status_label.setText(text)
        except Exception:
            pass

    def _attach_log_bridge(self):
        """把 bingpopo 日志的最新一行搬到状态栏（后台线程 → Qt 信号）。"""
        logger = logging.getLogger('bingpopo')
        page = self

        class _Handler(logging.Handler):
            def emit(self, record):
                try:
                    msg = record.getMessage()
                    page.sig_status.emit('%s %s' % (time.strftime('%H:%M:%S'), msg))
                except Exception:
                    pass

        handler = _Handler()
        handler.setLevel(logging.INFO)
        handler._bingpopo_gui = True
        logger.addHandler(handler)
        self._log_handler = handler

    def shutdown(self):
        try:
            self._loop_timer.stop()
        except Exception:
            pass
        if self._log_handler is not None:
            try:
                logging.getLogger('bingpopo').removeHandler(self._log_handler)
            except Exception:
                pass
        try:
            self.service.store.close()
        except Exception:
            pass

    def sync_cookies(self):
        """把 GUI 登录态（cookies.json）同步给 CLI 的追更数据目录。"""
        try:
            if self._cookies_path:
                return sync_cookies_to_archive(
                    self._cookies_path, str(self.service.paths.cookies))
        except Exception:
            pass
        return False

    def showEvent(self, e):
        super().showEvent(e)
        self.sync_cookies()
        self.refresh_ui()

    def _sync_interval_combo(self):
        interval = int((self.service.cfg.get('poll') or {}).get('interval') or 1200)
        best = min(POLL_INTERVAL_CHOICES, key=lambda kv: abs(kv[1] - interval))
        self._filling = True
        try:
            self.cb_interval.setCurrentText(best[0])
        finally:
            self._filling = False

    def interval_seconds(self):
        name = self.cb_interval.currentText()
        for label, sec in POLL_INTERVAL_CHOICES:
            if label == name:
                return sec
        return 1200

    def on_interval_changed(self, _text):
        if self._filling:
            return
        sec = self.interval_seconds()
        try:
            self.service.cfg.setdefault('poll', {})['interval'] = sec
            self.service.save_config()
        except Exception as e:
            self._set_status('保存轮询间隔失败：%s' % e)
            return
        if self._loop_enabled:
            self._loop_timer.start(sec * 1000)
        self._set_status('轮询间隔已设为 %s' % self.cb_interval.currentText())

    def _sync_audio_format_combo(self):
        fmt = str((self.service.cfg.get('download') or {}).get('audio_format') or 'm4a').lower()
        best = next((name for name, key in AUDIO_FORMAT_CHOICES if key == fmt),
                    AUDIO_FORMAT_CHOICES[0][0])
        self._filling = True
        try:
            self.cb_audio_format.setCurrentText(best)
        finally:
            self._filling = False

    def audio_format(self):
        name = self.cb_audio_format.currentText()
        for label, key in AUDIO_FORMAT_CHOICES:
            if label == name:
                return key
        return 'm4a'

    def on_audio_format_changed(self, _text):
        if self._filling:
            return
        fmt = self.audio_format()
        try:
            self.service.cfg.setdefault('download', {})['audio_format'] = fmt
            self.service.save_config()
        except Exception as e:
            self._set_status('保存音频格式失败：%s' % e)
            return
        self._set_status('音频模式输出格式已设为 %s（写进 config.json 的 download.audio_format）'
                         % fmt)

    # ---------- 刷新 ----------

    def refresh_ui(self):
        try:
            snap = self.service.snapshots()
        except Exception as e:
            self._set_status('读取账本失败：%s' % e)
            return
        watches = snap['watches']
        counts = snap['counts']
        deleted = snap['deleted']
        stats = snap['stats']

        self._filling = True
        try:
            self.table.setRowCount(len(watches))
            for row, w in enumerate(watches):
                enabled = self._check_item('', checked=bool(w.get('enabled')))
                enabled.setData(Qt.UserRole, w['id'])
                self.table.setItem(row, 0, enabled)
                name_item = self._text_item(w.get('name') or '')
                name_item.setData(Qt.UserRole, w['id'])
                self.table.setItem(row, 1, name_item)
                self.table.setItem(row, 2, self._text_item(
                    KIND_TEXT.get(w.get('kind'), w.get('kind') or '')))
                self.table.setItem(row, 3, self._text_item(
                    str(w.get('target_id') or '')))
                audio = self._check_item('', checked=bool(w.get('audio_only')))
                audio.setData(Qt.UserRole, w['id'])
                self.table.setItem(row, 4, audio)
                st = stats.get(w['id']) or {}
                total = sum(st.values())
                self.table.setItem(row, 5, self._text_item(
                    '%d / %d' % (int(st.get('done') or 0), total)))
                self.table.setItem(row, 6, self._text_item(
                    w.get('last_poll_at') or '—'))
                self.table.setItem(row, 7, self._text_item(
                    (w.get('last_error') or '')[:80]))

            self.deleted_table.setRowCount(len(deleted))
            for row, it in enumerate(deleted):
                self.deleted_table.setItem(row, 0, self._text_item(
                    it.get('title') or ''))
                self.deleted_table.setItem(row, 1, self._text_item(
                    it.get('bvid') or ''))
                self.deleted_table.setItem(row, 2, self._text_item(
                    it.get('up_name') or ''))
                path = it.get('file_path') or ''
                exists = bool(path) and os.path.isfile(path)
                if path:
                    hint = path if exists else path + '（文件不在本地）'
                else:
                    hint = '未下载（仅账本留底）'
                self.deleted_table.setItem(row, 3, self._text_item(hint))
        finally:
            self._filling = False

        enabled_n = sum(1 for w in watches if w.get('enabled'))
        self.stats_label.setText(
            '追更项 %d（启用 %d） · 已下 %d · 待下 %d · 失败 %d · 已消失 %d' % (
                len(watches), enabled_n, int(counts.get('done') or 0),
                int(counts.get('pending', 0)) + int(counts.get('downloading', 0)),
                int(counts.get('failed') or 0), int(counts.get('deleted') or 0)))

    def _text_item(self, text):
        item = QTableWidgetItem(str(text or ''))
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        item.setForeground(QColor('#e6e9ee' if isDarkTheme() else '#1b1f27'))
        return item

    def _check_item(self, text, checked):
        item = QTableWidgetItem(text)
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable |
                      Qt.ItemIsUserCheckable)
        item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        return item

    def _on_table_item_changed(self, item):
        if self._filling:
            return
        row, col = item.row(), item.column()
        if col not in (0, 4):
            return
        wid = item.data(Qt.UserRole)
        if wid is None:
            return
        try:
            if col == 0:
                self.service.set_enabled(int(wid), item.checkState() == Qt.Checked)
            else:
                self.service.set_audio_only(int(wid), item.checkState() == Qt.Checked)
        except Exception as e:
            self._set_status('更新追更项失败：%s' % e)
            return
        self.refresh_ui()

    def selected_watch_id(self):
        rows = self.table.selectionModel().selectedRows()
        if rows:
            item = self.table.item(rows[0].row(), 1)
            if item is not None:
                return item.data(Qt.UserRole)
        row = self.table.currentRow()
        if 0 <= row < self.table.rowCount():
            item = self.table.item(row, 1)
            if item is not None:
                return item.data(Qt.UserRole)
        return None

    # ---------- 添加 / 删除 ----------

    def add_watch(self):
        text = self.url_edit.text().strip()
        if not text:
            self._set_status('先粘贴 UP 主空间或收藏夹链接')
            return
        audio_only = self.ck_audio.isChecked()
        backfill = self.ck_backfill.isChecked()
        self._seq += 1
        seq = self._seq
        self._set_status('正在添加追更项…')

        def work():
            try:
                res = self.service.add_watch(text, audio_only=audio_only,
                                             backfill=backfill)
                state_text = {'ok': '已记下当前可见内容为基线，之后的新内容才下载',
                              'backfill': 'backfill：下一轮会把当前可见内容全部入队',
                              'pending': '基线待建立：首次成功轮询时把当时可见内容记为已见'}[res['state']]
                msg = '已添加 #%d「%s」（%s %s）· %s' % (
                    res['id'], res['name'], KIND_TEXT.get(res['kind'], res['kind']),
                    res['target_id'], state_text)
                if res['warning']:
                    msg += ' · 提示：%s' % res['warning']
                self.sig_add_done.emit(seq, msg, True)
            except bp_store.DuplicateWatch as e:
                self.sig_add_done.emit(seq, '已在追更列表中（#%d）' % e.existing_id,
                                       False)
            except WatchError as e:
                self.sig_add_done.emit(seq, '无法添加：%s' % e, False)
            except Exception as e:
                self.sig_add_done.emit(seq, '添加失败：%s' % e, False)

        threading.Thread(target=work, daemon=True).start()

    def _on_add_done(self, seq, msg, ok):
        self._set_status(msg)
        if ok:
            try:
                self.url_edit.clear()
            except Exception:
                pass
        try:
            self.app.toast(msg, ok=ok)
        except Exception:
            pass
        self.refresh_ui()

    def delete_selected(self):
        wid = self.selected_watch_id()
        if wid is None:
            self._set_status('先在列表里选中一个追更项')
            return
        watch = self.service.store.get_watch(int(wid))
        if not watch:
            self._set_status('该追更项已不存在')
            return
        answer = QMessageBox.question(
            self, '删除追更项',
            '从追更列表删除 #%d「%s」？\n账本里它的记录会一起移除，已下载到本地的文件保留不动。'
            % (watch['id'], watch['name']),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        self.service.remove_watch(int(wid))
        self._set_status('已删除追更项「%s」' % watch['name'])
        self.refresh_ui()

    # ---------- 一轮 / 常驻轮询 ----------

    def run_once(self):
        self._run_round_async()

    def _run_round_async(self):
        if self._busy:
            self._set_status('上一轮还在进行中…')
            return
        self._busy = True
        self._seq += 1
        seq = self._seq
        self._set_status('正在扫描 / 下载…')
        try:
            self.btn_once.setEnabled(False)
        except Exception:
            pass

        def work():
            ok = True
            try:
                res = self.service.run_round(scan_only=False)
                text = format_round(res)
            except Exception as e:
                ok = False
                text = '本轮失败：%s' % e
            self.sig_round_done.emit(seq, text, ok)

        threading.Thread(target=work, daemon=True).start()

    def _on_round_done(self, seq, text, ok):
        self._busy = False
        try:
            self.btn_once.setEnabled(True)
        except Exception:
            pass
        self._set_status(text)
        if not ok:
            try:
                self.app.toast(text, ok=False)
            except Exception:
                pass
        self.refresh_ui()
        if self._loop_enabled:
            self._loop_timer.start(self.interval_seconds() * 1000)

    def toggle_loop(self):
        if self._loop_enabled:
            self._stop_loop()
        else:
            self._start_loop()

    def _start_loop(self):
        self._loop_enabled = True
        self.btn_loop.setText('常驻轮询：开')
        self._set_status('常驻轮询已开启，间隔 %s；关闭窗口前记得关掉或等本轮结束'
                         % self.cb_interval.currentText())
        self._run_round_async()

    def _stop_loop(self):
        self._loop_enabled = False
        self._loop_timer.stop()
        self.btn_loop.setText('常驻轮询：关')
        self._set_status('常驻轮询已关闭')

    def _on_loop_timeout(self):
        if self._loop_enabled and not self._busy:
            self._run_round_async()

    # ---------- 索引 / 打开 ----------

    def rebuild_index(self):
        self._seq += 1
        seq = self._seq
        self._set_status('正在重建索引…')

        def work():
            try:
                done, errors = self.service.rebuild_indexes()
                if errors:
                    self.sig_simple_done.emit(
                        seq, '重建索引 %d 项，%d 项失败：%s' % (
                            done, len(errors), errors[0]), False)
                else:
                    self.sig_simple_done.emit(seq, '已重建 %d 个追更项的 索引.md' % done, True)
            except Exception as e:
                self.sig_simple_done.emit(seq, '重建索引失败：%s' % e, False)

        threading.Thread(target=work, daemon=True).start()

    def _on_simple_done(self, seq, msg, ok):
        self._set_status(msg)
        if ok:
            try:
                self.app.toast(msg)
            except Exception:
                pass
        self.refresh_ui()

    def open_download_dir(self):
        try:
            root = self.service.download_root()
            os.makedirs(root, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))
            self._set_status('已打开下载目录：%s' % root)
        except Exception as e:
            self._set_status('打开下载目录失败：%s' % e)

    def open_index_md(self):
        wid = self.selected_watch_id()
        watch = None
        if wid is not None:
            watch = self.service.store.get_watch(int(wid))
        if watch is None:
            watches = self.service.store.list_watches()
            watch = watches[0] if watches else None
        if watch is None:
            self._set_status('还没有追更项，也没有 索引.md')
            return
        try:
            path = self.service.index_path(watch)
            if not path.is_file():
                self.service.scheduler().write_watch_index(watch)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
            self._set_status('已打开索引：%s' % path)
        except Exception as e:
            self._set_status('打开索引失败：%s' % e)
