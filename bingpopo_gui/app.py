# -*- coding: utf-8 -*-
"""
冰魄魄方舟（Bingpopo Ark）· B 站视频下载助手
================================================================
界面栈：PySide6 + qfluentwidgets
内核复用 bingpopo_gui/core.py（纯标准库）+ ffmpeg

功能：解析 / 下载 / 收藏（收藏夹·订阅合集·稍后再看·历史记录）/ 追更 / 设置 / 扫码登录
================================================================
"""
import base64
import datetime
import hashlib
import heapq
import json
import os
import re
import shutil
import sys
import threading
import time
from collections import OrderedDict

from PySide6.QtCore import (Qt, QTimer, Signal, QObject, QSize, QUrl,
                            QAbstractListModel, QModelIndex, QRectF)
from PySide6.QtGui import (QPixmap, QIcon, QColor, QImage, QFont, QDesktopServices,
                           QPainter, QPainterPath, QPen, QFontMetrics)
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout,
                               QLabel, QFrame, QSizePolicy, QTableWidgetItem,
                               QAbstractItemView, QHeaderView, QFileDialog,
                               QDialog, QListWidgetItem, QStackedWidget,
                               QListView, QStyledItemDelegate, QStyleOptionViewItem)


# ---------- 静默失败留痕 ----------
_DIAG_LOG = 'bingpopo_gui'


def diag_exc(where, exc=None):
    """把被 except 吞掉的异常写进诊断日志；只记录，不改变原有控制流。

    被 except 静默吞掉的异常写进诊断日志，排查「设置没保存 / 任务没写盘 /
    文件删不掉」时有据可查。日志默认落
    %LOCALAPPDATA%\\bingpopo-gui_diag\\<模块名>.log，可用 BINGPO_DIAG_DIR 覆盖。
    """
    try:
        import datetime
        import os
        base = os.environ.get('BINGPO_DIAG_DIR') or os.path.join(
            os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'),
            'bingpopo-gui_diag')
        os.makedirs(base, exist_ok=True)
        with open(os.path.join(base, _DIAG_LOG + '.log'), 'a', encoding='utf-8') as f:
            f.write('%s [%s] %s\n' % (
                datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), where,
                ('%s: %s' % (type(exc).__name__, exc)) if exc is not None else '-'))
    except Exception:
        pass        # 记录失败也不能再抛，否则把原来的容错也毁了


if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from bingpopo import config as bp_config
from bingpopo_gui import __version__ as APP_VERSION
from bingpopo_gui import core
from bingpopo_gui.core import (BiliClient, BiliError, Cancelled, QN_TEXT,
                               fmt_size, fmt_duration, sanitize_filename,
                               fmt_template, pick_video, pick_audio,
                               estimate_size, RateLimiter)
from bingpopo_gui.archive_page import ArchivePage

try:
    from bingpopo_gui import qr_std
except Exception:
    qr_std = None

from qfluentwidgets import (FluentWindow, NavigationItemPosition, FluentIcon,
                            setTheme, Theme, setThemeColor, SubtitleLabel,
                            TitleLabel, BodyLabel, CaptionLabel,
                            LineEdit, PrimaryPushButton, PushButton, ComboBox,
                            CheckBox, ProgressBar, TableWidget, CardWidget,
                            SettingCardGroup, SettingCard, PushSettingCard,
                            SwitchSettingCard, InfoBar, InfoBarPosition,
                            SmoothScrollArea, ListWidget,
                            Pivot, SegmentedWidget, TransparentToolButton,
                            FlowLayout, isDarkTheme)

APP_TITLE = '冰魄魄方舟'
APP_EN_TITLE = 'Bingpopo Ark'
APP_ID = 'bingpopo-gui'
APP_SUBTITLE = 'B 站视频下载助手'
APP_GITHUB = 'https://github.com/bingpoanhun/bingpopo'
APP_AUTHOR_URL = 'https://space.bilibili.com/2662258'
BVD_NAV_FONT_SIZE = 22
BVD_NAV_ICON_SIZE = 28
BVD_NAV_ROW_HEIGHT = 56
BVD_NAV_INDICATOR_HEIGHT = 24

# 改名前的个人版数据目录名；首次启动自动复制到新目录（不删除旧目录）
LEGACY_DATA_DIR_NAME = '冰魄的B站视频下载助手'
MIGRATED_FILES = ('settings.json', 'cookies.json', 'history.json', 'tasks.json')


def migrate_legacy_data(new_dir=None, legacy_dir=None):
    """首次启动：把旧数据目录里的设置/cookie/历史/任务复制到新目录（不删旧）。

    数据目录固定为 ``%LOCALAPPDATA%\\bingpopo-gui``（可用 BINGPOPO_GUI_DATA_DIR 覆盖），
    旧目录是 ``%LOCALAPPDATA%\\冰魄的B站视频下载助手``。只复制新目录里还不存在的文件，
    复制失败只写诊断日志，不影响启动。返回实际复制的文件名列表。
    """
    local = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    if new_dir is None:
        new_dir = (os.environ.get('BINGPOPO_GUI_DATA_DIR')
                   or os.path.join(local, APP_ID))
    if legacy_dir is None:
        legacy_dir = os.path.join(local, LEGACY_DATA_DIR_NAME)
    copied = []
    if (os.path.abspath(new_dir) == os.path.abspath(legacy_dir)
            or not os.path.isdir(legacy_dir)):
        return copied
    try:
        os.makedirs(new_dir, exist_ok=True)
    except OSError as e:
        diag_exc('migrate_legacy_data:创建新目录', e)
        return copied
    for name in MIGRATED_FILES:
        src = os.path.join(legacy_dir, name)
        dst = os.path.join(new_dir, name)
        if os.path.isfile(src) and not os.path.exists(dst):
            try:
                shutil.copy2(src, dst)
                copied.append(name)
            except OSError as e:
                diag_exc('migrate_legacy_data:复制 %s' % name, e)
    return copied


DATA_DIR = (os.environ.get('BINGPOPO_GUI_DATA_DIR')
            or os.path.join(os.environ.get('LOCALAPPDATA') or BASE_DIR, APP_ID))
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except OSError as e:
    diag_exc('创建数据目录', e)
MIGRATED_FILES_COPIED = migrate_legacy_data(DATA_DIR)
# 追更账本的目录与命令行 bingpopo 完全一致（默认 %LOCALAPPDATA%\bingpopo，GUI 与 CLI 共用）
ARCHIVE_DATA_DIR = bp_config.resolve_data_dir()
SETTINGS_PATH = os.path.join(DATA_DIR, 'settings.json')
COOKIES_PATH = os.path.join(DATA_DIR, 'cookies.json')
HISTORY_PATH = os.path.join(DATA_DIR, 'history.json')
QR_TMP = os.path.join(DATA_DIR, 'qr_tmp.png')
COVER_CACHE_DIR = os.path.join(DATA_DIR, 'cover_cache')
ICO_PATH = os.path.join(BASE_DIR, 'assets', 'app.ico')
if not os.path.isfile(ICO_PATH):
    ICO_PATH = os.path.join(BASE_DIR, 'app.ico')

_DEFAULT_DOWNLOAD_DIR = os.path.join(os.path.expanduser('~'), 'Videos', 'B站视频')

DEFAULT_SETTINGS = {
    'download_dir': _DEFAULT_DOWNLOAD_DIR,
    'name_tpl': '{date} {title}',
    'dir_tpl': '{up}_{uid}',
    'quality': '自动（最高）',
    'codec': '自动',
    'audio': '自动（最佳）',
    'container': 'MP4',
    'threads': 8,
    'parallel': 2,
    'rate_limit': '不限',
    'with_video': True,
    'with_audio': True,
    'with_cover': True,
    'with_danmaku': True,
    'with_subtitle': False,
    'dup_action': '跳过',
    'notify': True,
    'open_after': False,
    'auto_select': '只选当前视频',
    'clip_monitor': False,
    'clip_interval': '1.5 秒',
    'theme': '深色',
    'remember_window': True,
    'window_geo': '',
}

QUALITY_CHOICES = ['自动（最高）', '8K', '杜比视界', 'HDR', '4K',
                   '1080P60', '1080P+', '1080P', '720P60', '720P', '480P', '360P']
QN_BY_TEXT = {'8K': 127, '杜比视界': 126, 'HDR': 125, '4K': 120,
              '1080P60': 116, '1080P+': 112, '1080P': 80,
              '720P60': 74, '720P': 64, '480P': 32, '360P': 16}
CODEC_CHOICES = ['自动', 'HEVC (H.265)', 'AVC (H.264)', 'AV1']
CODEC_BY_TEXT = {'自动': 'auto', 'HEVC (H.265)': 'hevc',
                 'AVC (H.264)': 'avc', 'AV1': 'av1'}
AUDIO_CHOICES = ['自动（最佳）', '192K', '132K', '64K', '杜比全景声', 'Hi-Res 无损']
AQ_BY_TEXT = {'自动（最佳）': 0, '192K': 30280, '132K': 30232, '64K': 30216,
              '杜比全景声': 30250, 'Hi-Res 无损': 30251}
CONTAINER_CHOICES = ['MP4', 'MKV']
RATE_CHOICES = ['不限', '1 MB/s', '2 MB/s', '5 MB/s', '10 MB/s', '20 MB/s']
RATE_BYTES = {'不限': 0, '1 MB/s': 1024 ** 2, '2 MB/s': 2 * 1024 ** 2,
              '5 MB/s': 5 * 1024 ** 2, '10 MB/s': 10 * 1024 ** 2,
              '20 MB/s': 20 * 1024 ** 2}
DUP_CHOICES = ['跳过', '覆盖', '自动改名']
AUTO_SELECT_CHOICES = ['只选当前视频', '全选', '全不选']
CLIP_INTERVAL_CHOICES = ['1.0 秒', '1.5 秒', '3.0 秒', '5.0 秒']
FAV_ORDER = {'按收藏时间': 'mtime', '按投稿时间': 'pubtime', '按播放量': 'view'}
# 收藏夹列表/页缓存的有效期（秒）与最多缓存的页数（用于切回复用 + 下一页预取）
FAV_CACHE_TTL = 120
FAV_CACHE_MAX = 24
FAV_PAGE_SIZE = 40          # B 站 fav/resource/list 接口实测上限 40（与 Bili23 一致）；6542 条只需 164 页


TASKS_PATH = os.path.join(DATA_DIR, 'tasks.json')




def friendly_error(msg):
    """把底层异常翻译成人话"""
    m = str(msg or '')
    low = m.lower()
    # 分块下载阶段的报错单独区分：B 站 CDN 会间歇性对分块请求回 403/404，
    # 那不是「视频不存在」，误报会把用户引到错方向，也吃掉一次重试机会。
    if any(k in m for k in ('下载失败', '下载未完成', '块不完整')):
        for code in ('403', '404', '416', '429', '500', '502', '503', '504'):
            if code in m:
                return '下载通道被CDN拒绝（HTTP %s），已自动重试' % code
        if 'timed out' in low or 'timeout' in low:
            return '下载超时（网络或代理不稳），已自动重试'
        if '块不完整' in m or '下载未完成' in m:
            return '下载被中断（网络不稳），已自动重试'
        if 'connection' in low or 'reset' in low:
            return '连接被中断，已自动重试'
        return '下载失败：%s' % m[:60]
    if '412' in m:
        return '触发B站风控（412），等几分钟再来'
    if '403' in m:
        return '没有权限（大会员专享/地区限制）'
    if '404' in m:
        return '视频不存在或已被删除'
    if 'timed out' in low or 'timeout' in low:
        return '网络超时，检查代理'
    if 'connection' in low:
        return '连接中断，检查网络'
    if 'ffmpeg' in low:
        return 'ffmpeg 合并失败（文件可能已损坏）'
    if 'not found' in low or 'no such file' in low:
        return '文件路径不存在或权限不足'
    return m[:80]


# 单个任务的最多尝试次数与退避秒数（失败后先让位给别的任务，不再占着并发位）
MAX_TRIES = 4
RETRY_DELAYS = (5, 20, 60)
# running 任务多久没有心跳就算停滞（秒）；合并阶段只跑 ffmpeg，给更宽裕的时间
STALL_LIMIT = 150
MERGE_STALL_LIMIT = 900


def normalize_task(t):
    """补齐下载所需字段。

    任务列表是跨版本持久化的：旧版本写下的条目可能没有 audio_id/qn/container，
    直接取键会 KeyError，把 4 次重试机会全烧掉，用户只看到一个看不懂的报错。
    """
    t['kind'] = t.get('kind') or 'video'
    t['bvid'] = t.get('bvid') or ''
    t['cid'] = t.get('cid') or None
    t['ep_id'] = t.get('ep_id')
    t['qn'] = t.get('qn') or 0
    t['codec'] = t.get('codec') or 'auto'
    t['audio_id'] = t.get('audio_id') or 0
    t['container'] = t.get('container') or 'mp4'
    t['save_path'] = t.get('save_path') or ''
    return t


def task_retry_plan(t, now=None):
    """任务失败/停滞后的处置：写回 tries/retry_at/msg，返回 'wait' 或 'fail'。

    处罚只是「退避重排」：把任务放回等待队列并记下可重试时间，
    这样它不会继续占着并发位，其它任务可以接着下。
    """
    now = time.time() if now is None else now
    tries = int(t.get('tries') or 0) + 1
    t['tries'] = tries
    t['speed'] = ''
    if tries < MAX_TRIES:
        delay = RETRY_DELAYS[min(tries - 1, len(RETRY_DELAYS) - 1)]
        t['status'] = 'wait'
        t['retry_at'] = now + delay
        t['retry_delay'] = delay
        return 'wait'
    t['status'] = 'fail'
    t['retry_at'] = 0
    return 'fail'


def load_tasks():
    """读取任务列表；损坏时留存原件并尝试恢复原子写入前的备份。"""
    data = None
    load_error = None
    try:
        with open(TASKS_PATH, encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    except Exception as e:
        load_error = e
        broken = '%s.broken_%s' % (
            TASKS_PATH, datetime.datetime.now().strftime('%Y%m%d_%H%M%S'))
        try:
            os.replace(TASKS_PATH, broken)
        except Exception as move_error:
            diag_exc('load_tasks:保留损坏文件', move_error)
        backup = TASKS_PATH + '.bak'
        try:
            with open(backup, encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, list):
                raise ValueError('tasks backup is not a list')
            with open(TASKS_PATH, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False)
            diag_exc('load_tasks:从备份恢复（主文件损坏）', load_error)
        except Exception as backup_error:
            diag_exc('load_tasks:主文件和备份均不可读', backup_error)
            data = []
    if not isinstance(data, list):
        diag_exc('load_tasks:任务文件不是列表', ValueError('tasks root is not a list'))
        return []
    out = []
    for t in data:
        if not isinstance(t, dict) or 'id' not in t:
            continue
        status = t.get('status')
        if not t.get('user_paused') and status in ('running', 'stall', 'pause',
                                                   'wait', 'queued'):
            t['status'] = 'wait'
        elif status in ('running', 'stall'):
            t['status'] = 'pause'
        elif status == 'fail' and not t.get('last_error'):
            t['status'] = 'wait'
            t['tries'] = 0
            t['msg'] = ''
        t.pop('_stalled', None)
        t['beat'] = 0
        t['retry_at'] = 0
        out.append(t)
    return out


_TASKS_LOCK = threading.Lock()


def save_tasks(tasks):
    """原子写任务列表：多个任务线程会同时调用，直接 open('w') 可能写出半截 JSON"""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        keep = tasks[-800:]
        tmp = TASKS_PATH + '.tmp'
        backup = TASKS_PATH + '.bak'
        with _TASKS_LOCK:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(keep, f, ensure_ascii=False)
            if os.path.isfile(TASKS_PATH):
                # 先把最近一次有效文件做成可恢复备份，再原子替换主文件。
                shutil.copy2(TASKS_PATH, backup)
            os.replace(tmp, TASKS_PATH)
    except Exception as e:
        diag_exc('save_tasks:替换/重命名文件', e)


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    try:
        if os.path.exists(SETTINGS_PATH):
            with open(SETTINGS_PATH, encoding='utf-8') as f:
                s.update(json.load(f))
    except Exception as e:
        if not isinstance(e, FileNotFoundError):
            diag_exc('load_settings:读取文件', e)
    # 1.01 迁移：目录模板默认改成 作者名_UID
    if not s.get('_dir_migrated'):
        s['dir_tpl'] = s.get('dir_tpl') or '{up}_{uid}'
        s['_dir_migrated'] = True
    # 1.03 迁移：文件名默认加投稿日期前缀
    if not s.get('_date_migrated'):
        if (s.get('name_tpl') or '{title}').strip() in ('{title}', ''):
            s['name_tpl'] = '{date} {title}'
        s['_date_migrated'] = True
    return s


def save_settings(s):
    try:
        with open(SETTINGS_PATH, 'w', encoding='utf-8') as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
    except Exception as e:
        diag_exc('save_settings:写入文件', e)


def load_history():
    try:
        with open(HISTORY_PATH, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def save_history(h):
    try:
        with open(HISTORY_PATH, 'w', encoding='utf-8') as f:
            json.dump(h, f, ensure_ascii=False, indent=1)
    except Exception as e:
        diag_exc('save_history:写入文件', e)


# ==========================================================================
# 信号总线
# ==========================================================================

class Bus(QObject):
    status = Signal(str)
    parsed = Signal(dict)
    parse_err = Signal(str)
    cover = Signal(str, bytes)
    login = Signal(dict)
    fav_folders = Signal(list)
    fav_items = Signal(dict, int)
    collected = Signal(dict)
    toview = Signal(list)
    history = Signal(dict, bool)
    qr_error = Signal(str)
    finished_task = Signal(int)
    space_more = Signal(dict, int)


BUS = Bus()


# ==========================================================================
# 封面加载
# ==========================================================================

class CoverLoader(QObject):
    """封面加载：内存 LRU + 磁盘缓存 + 常驻后台工作线程（v1.4.0 重构）。

    旧版（≤1.3.1）在 UI 线程做三件重活，实测把界面拖出明显卡顿：
      1. request() 里同步 os.path.isfile/读盘并同步 emit → 切回看过的页时 20 张封面
         在 UI 线程里连环解码，一帧卡 0.5s+；
      2. 12 个网络线程一边抓图，UI 线程一边逐张入队/解码，抢 GIL 导致 20 张封面
         入队 0.44s、178 张（稍后再看）连卡 4s；
      3. 每张封面在 UI 线程从 PNG 解码（约 8ms/张）。
    现在：request()/request_many() 只查内存 + 入队（微秒级）；磁盘读取、网络抓取、
    PNG 解码全在工作线程，结果以 QImage 走 Qt 队列信号回 UI 线程，UI 只做
    QPixmap.fromImage + 存内存 LRU（256 张）。同一 (url, 尺寸) 只排一次任务，
    多张卡片共享结果。
    """
    loaded = Signal(str, QImage)
    failed = Signal(str)
    _done = Signal(str, str, int, int, QImage)   # 工作线程 → UI 线程
    _failed = Signal(str, str, int, int)
    MAX_WORKERS = 8
    MAX_MEM_ITEMS = 256
    DISK_TTL_SECONDS = 30 * 86400
    FAIL_BACKOFF_SECONDS = 60

    def __init__(self, client, parent=None, cache_dir=None):
        super().__init__(parent)
        self.client = client
        self.pending = set()            # 等待中的卡片 key
        self.cache = OrderedDict()      # (url, w, h) -> QPixmap（只在 UI 线程读写）
        self._waiters = {}              # (url, w, h) -> [key, ...]
        self._waiting_keys = {}         # key -> (url, w, h)
        self._failed_until = {}         # (url, w, h) -> 失败后暂缓重试的时间戳
        self._queue = []
        self._seq = 0
        self._cv = threading.Condition()
        self._workers = []
        self._closed = False
        self._disk_dir = cache_dir or COVER_CACHE_DIR
        try:
            os.makedirs(self._disk_dir, exist_ok=True)
        except OSError as e:
            diag_exc('CoverLoader:创建封面缓存目录', e)
        # 清理过期缓存放到后台线程，别占启动时间
        threading.Thread(target=self._prune_disk_cache, name='cover-prune',
                         daemon=True).start()
        self._done.connect(self._on_done)
        self._failed.connect(self._on_failed)

    @staticmethod
    def _resize_url(url, w, h):
        return re.sub(r'@[^/]*$', '', url) + '@%dw_%dh_1c.png' % (w, h)

    def _disk_path(self, url, w, h):
        hsh = hashlib.sha1(('%s|%dx%d' % (url, w, h)).encode('utf-8')).hexdigest()
        return os.path.join(self._disk_dir, hsh + '.png')

    def _prune_disk_cache(self):
        try:
            now = time.time()
            for name in os.listdir(self._disk_dir):
                if not name.endswith('.png'):
                    continue
                p = os.path.join(self._disk_dir, name)
                try:
                    if now - os.path.getmtime(p) > self.DISK_TTL_SECONDS:
                        os.remove(p)
                except OSError as e:
                    diag_exc('CoverLoader:清理过期封面', e)
        except OSError as e:
            diag_exc('CoverLoader:遍历封面缓存', e)

    # ---------- UI 线程接口 ----------

    def lookup(self, url, w, h):
        """只查内存 LRU（QPixmap）；命中则刷新热度。不碰磁盘、不发信号。"""
        pk = (url, int(w), int(h))
        with self._cv:
            pix = self.cache.get(pk)
            if pix is not None:
                self.cache.move_to_end(pk)
            return pix

    def request(self, key, url, size=(128, 72), priority=0):
        self.request_many([(key, url, size)], priority=priority)

    def request_many(self, requests, priority=0):
        """一次提交多张封面：只做内存查表 + 入队，不做磁盘/网络 I/O。

        requests: [(key, url, size=(w, h)), ...]。命中内存的 key 会在释放锁后
        立即 emit loaded；正在等待同一 (url, 尺寸) 的请求会合并共享一次下载。
        """
        if not requests:
            return
        now = time.time()
        hits = []
        added = False
        with self._cv:
            for key, url, size in requests:
                if not url:
                    continue
                w, h = int(size[0]), int(size[1])
                pk = (url, w, h)
                pix = self.cache.get(pk)
                if pix is not None:
                    self.cache.move_to_end(pk)
                    hits.append((key, pix.toImage()))
                    continue
                if key in self._waiting_keys:
                    continue
                if now < self._failed_until.get(pk, 0):
                    continue
                ws = self._waiters.get(pk)
                if ws is not None:
                    ws.append(key)
                    self._waiting_keys[key] = pk
                    continue
                self._waiters[pk] = [key]
                self._waiting_keys[key] = pk
                self.pending.add(key)
                self._seq += 1
                heapq.heappush(self._queue, (int(priority), self._seq,
                                             key, url, w, h))
                added = True
            if added:
                self._ensure_workers_locked()
                self._cv.notify_all()
        for key, image in hits:
            self.loaded.emit(key, image)

    def _ensure_workers_locked(self):
        self._workers = [t for t in self._workers if t.is_alive()]
        while len(self._workers) < self.MAX_WORKERS:
            t = threading.Thread(target=self._worker_loop,
                                 name='cover-worker-%d' % len(self._workers),
                                 daemon=True)
            t.start()
            self._workers.append(t)

    # ---------- 工作线程 ----------

    def _worker_loop(self):
        while True:
            with self._cv:
                while not self._queue and not self._closed:
                    self._cv.wait(0.5)
                if self._closed and not self._queue:
                    return
                if not self._queue:
                    continue
                _, _, key, url, w, h = heapq.heappop(self._queue)
            try:
                image = self._fetch_image(url, w, h)
            except Exception as e:
                diag_exc('CoverLoader:抓取封面', e)
                image = None
            if image is not None and not image.isNull():
                self._done.emit(key, url, w, h, image)
            else:
                self._failed.emit(key, url, w, h)

    def _fetch_image(self, url, w, h):
        """工作线程：磁盘缓存 → 网络；返回已解码的 QImage（失败返回 None）。"""
        path = self._disk_path(url, w, h)
        data = None
        try:
            if os.path.isfile(path):
                with open(path, 'rb') as f:
                    data = f.read()
                if data[:4] != b'\x89PNG':
                    data = None
        except OSError as e:
            diag_exc('CoverLoader:读磁盘缓存', e)
            data = None
        if data is None:
            target = self._resize_url(url, w, h)
            pooled = getattr(self.client, 'get_pooled', None)
            if pooled is not None:
                body = pooled(target, timeout=15)
            else:
                code, body, hdr = self.client._get(target, binary=True)
            if not body or body[:4] != b'\x89PNG':
                return None
            data = body
            try:
                tmp = '%s.%s.tmp' % (path, threading.get_ident())
                with open(tmp, 'wb') as f:
                    f.write(body)
                os.replace(tmp, path)
            except OSError as e:
                diag_exc('CoverLoader:写入磁盘缓存', e)
        image = QImage()
        if not image.loadFromData(data):
            return None
        return image

    # ---------- 回 UI 线程 ----------

    def _on_done(self, key, url, w, h, image):
        pk = (url, int(w), int(h))
        pix = QPixmap.fromImage(image)
        with self._cv:
            keys = self._waiters.pop(pk, [key])
            for k in keys:
                self._waiting_keys.pop(k, None)
                self.pending.discard(k)
            if not pix.isNull():
                self.cache[pk] = pix
                self.cache.move_to_end(pk)
                while len(self.cache) > self.MAX_MEM_ITEMS:
                    self.cache.popitem(last=False)
        if pix.isNull():
            return
        for k in keys:
            self.loaded.emit(k, image)

    def _on_failed(self, key, url, w, h):
        pk = (url, int(w), int(h))
        keys = [key]
        with self._cv:
            keys = self._waiters.pop(pk, [key])
            for k in keys:
                self._waiting_keys.pop(k, None)
                self.pending.discard(k)
            # 失败后暂缓重试，避免重绘时每帧都重新发请求
            self._failed_until[pk] = time.time() + self.FAIL_BACKOFF_SECONDS
        for k in keys:
            self.failed.emit(k)

    def shutdown(self):
        with self._cv:
            self._closed = True
            self._cv.notify_all()


def png_to_pixmap(data):
    img = QImage()
    if img.loadFromData(data):
        return QPixmap.fromImage(img)
    return QPixmap()


def _install_larger_native_navigation():
    """在不替换 Fluent 导航结构的前提下放大原生导航项。"""
    from PySide6.QtCore import QPoint, QRect, QRectF, Qt
    from PySide6.QtGui import QColor, QCursor, QPainter
    from qfluentwidgets import isDarkTheme
    from qfluentwidgets.common.color import autoFallbackThemeColor
    from qfluentwidgets.components.navigation.navigation_widget import (
        NavigationPushButton, NavigationTreeWidget, NavigationWidget, drawIcon)

    if getattr(NavigationWidget, '_bvd_large_nav_installed', False):
        return

    original_set_compacted = NavigationWidget.setCompacted
    original_paint_event = NavigationPushButton.paintEvent
    original_indicator_rect = NavigationWidget.indicatorRect

    def set_compacted(widget, is_compacted):
        is_menu_row = (isinstance(widget, NavigationTreeWidget) or
                       (isinstance(widget, NavigationPushButton) and
                        bool(widget.text().strip())))
        if not is_menu_row:
            return original_set_compacted(widget, is_compacted)
        widget.isCompacted = bool(is_compacted)
        width = 40 if is_compacted else widget.EXPAND_WIDTH
        widget.setFixedSize(width, BVD_NAV_ROW_HEIGHT)
        widget.update()

    def indicator_rect(widget):
        is_menu_row = (isinstance(widget, NavigationTreeWidget) or
                       (isinstance(widget, NavigationPushButton) and
                        bool(widget.text().strip())))
        if not is_menu_row:
            return original_indicator_rect(widget)
        margins = widget._margins()
        return QRectF(margins.left(),
                      (widget.height() - BVD_NAV_INDICATOR_HEIGHT) / 2,
                      3, BVD_NAV_INDICATOR_HEIGHT)

    def paint_event(widget, event):
        if not widget.text().strip():
            return original_paint_event(widget, event)

        painter = QPainter(widget)
        painter.setRenderHints(QPainter.Antialiasing |
                               QPainter.TextAntialiasing |
                               QPainter.SmoothPixmapTransform)
        painter.setPen(Qt.NoPen)
        if widget.isPressed:
            painter.setOpacity(0.7)
        if not widget.isEnabled():
            painter.setOpacity(0.4)

        brightness = 255 if isDarkTheme() else 0
        margins = widget._margins()
        left_padding, right_padding = margins.left(), margins.right()
        global_rect = QRect(widget.mapToGlobal(QPoint()), widget.size())
        if widget._canDrawIndicator():
            painter.setBrush(QColor(brightness, brightness, brightness,
                                    6 if widget.isEnter else 10))
            painter.drawRoundedRect(widget.rect(), 5, 5)
            painter.setBrush(autoFallbackThemeColor(
                widget.lightIndicatorColor, widget.darkIndicatorColor))
            painter.drawRoundedRect(widget.indicatorRect(), 1.5, 1.5)
        elif (((widget.isEnter and global_rect.contains(QCursor.pos())) or
               widget.isAboutSelected) and widget.isEnabled()):
            painter.setBrush(QColor(brightness, brightness, brightness,
                                    6 if widget.isAboutSelected else 10))
            painter.drawRoundedRect(widget.rect(), 5, 5)

        icon_size = BVD_NAV_ICON_SIZE
        icon_left = ((widget.width() - icon_size) / 2 if widget.isCompacted
                     else 10 + left_padding)
        drawIcon(widget._icon, painter,
                 QRectF(icon_left, (widget.height() - icon_size) / 2,
                        icon_size, icon_size))

        if widget.isCompacted:
            return

        painter.setFont(widget.font())
        painter.setPen(widget.textColor())
        text_left = 10 + icon_size + 14 + left_padding
        painter.drawText(
            QRectF(text_left, 0,
                   widget.width() - 13 - text_left - right_padding,
                   widget.height()), Qt.AlignVCenter, widget.text())

    NavigationWidget.setCompacted = set_compacted
    NavigationWidget.indicatorRect = indicator_rect
    NavigationPushButton.paintEvent = paint_event
    NavigationWidget._bvd_large_nav_installed = True


# ==========================================================================
# 主窗口
# ==========================================================================

class MainWindow(FluentWindow):
    def __init__(self):
        super().__init__()
        _install_larger_native_navigation()
        self.settings = load_settings()
        self.history = load_history()
        self.client = BiliClient(COOKIES_PATH)
        self.loader = CoverLoader(self.client, self)
        self.loader.loaded.connect(self._on_cover)
        self.tasks = load_tasks()
        self.task_seq = max([t.get('id') or 0 for t in self.tasks] + [0])
        self.stop_flags = {}
        self.logged_nav = None
        self.limiter = RateLimiter(
            RATE_BYTES.get(self.settings.get('rate_limit', '不限'), 0))
        self._last_clip = ''
        self._cover_widgets = {}

        self.setWindowTitle('%s v%s' % (APP_TITLE, APP_VERSION))
        try:
            if os.path.isfile(ICO_PATH):
                self.setWindowIcon(QIcon(ICO_PATH))
        except Exception:
            pass
        self.resize(1720, 1060)
        # 保留 Fluent 原生导航、折叠按钮与选中指示条；条目样式在创建后设置。
        try:
            self.navigationInterface.show()
            self.navigationInterface.setExpandWidth(320)
            self.navigationInterface.setMinimumExpandWidth(700)
            QTimer.singleShot(0, self._center_if_offscreen)
        except Exception:
            pass

        self.parse_page = ParsePage(self)
        self.dl_page = DownloadPage(self)
        self.fav_page = FavPage(self)
        self.archive_page = ArchivePage(self, data_dir=ARCHIVE_DATA_DIR,
                                        cookies_path=COOKIES_PATH)
        self.set_page = SettingsPage(self)
        self.about_page = AboutPage(self)

        self.addSubInterface(self.parse_page, FluentIcon.SEARCH, '解析')
        self.addSubInterface(self.dl_page, FluentIcon.DOWNLOAD, '下载')
        self.addSubInterface(self.fav_page, FluentIcon.HEART, '收藏')
        self.addSubInterface(self.archive_page, FluentIcon.SYNC, '追更')
        self.addSubInterface(self.set_page, FluentIcon.SETTING, '设置')
        self.addSubInterface(self.about_page, FluentIcon.INFO, '关于',
                             NavigationItemPosition.BOTTOM)
        # 页面按钮建好后再逐个套样式；Fluent 自绘文字必须用控件级 font 简写。
        from qfluentwidgets import NavigationPushButton
        _nav_buttons = [
            button for button in self.navigationInterface.findChildren(
                NavigationPushButton)
            if hasattr(button, 'text') and button.text().strip()
        ]
        for _nav_index, _nav_button in enumerate(_nav_buttons):
            _nav_name = 'bvdNavItem%d' % _nav_index
            _nav_button.setObjectName(_nav_name)
            _nav_button.setProperty('bvdNavIconSize', BVD_NAV_ICON_SIZE)
            _nav_button.setStyleSheet(
                '#%s{font: 600 %dpx "Microsoft YaHei UI";}' %
                (_nav_name, BVD_NAV_FONT_SIZE))
            _nav_button.style().unpolish(_nav_button)
            _nav_button.style().polish(_nav_button)
            _nav_button.update()
            _nav_parent = _nav_button.parent()
            if hasattr(_nav_parent, 'setCompacted'):
                _nav_parent.setCompacted(False)
        # 只设置展开宽度不会展开；明确展开，并保留折叠入口。
        QTimer.singleShot(0, lambda: self.navigationInterface.expand(useAni=False))


        BUS.status.connect(self.on_status)
        BUS.cover.connect(self._on_cover_signal)


        # 统一字号：页面级 QSS 只覆盖字号，不影响全局配色
        _page_qss = """
            BodyLabel{font-size:17px;}
            CaptionLabel{font-size:14px;}
            LineEdit{font-size:17px;min-height:38px;}
            ComboBox{font-size:17px;min-height:38px;}
            CheckBox{font-size:17px;min-height:30px;}
            PushButton{font-size:16px;min-height:34px;}
            PrimaryPushButton{font-size:16px;min-height:34px;}
            TableWidget{font-size:15px;}
            ListWidget{font-size:15px;}
        """
        for _pg in (self.parse_page, self.dl_page, self.fav_page,
                    self.archive_page, self.set_page, self.about_page):
            try:
                _pg.setStyleSheet(_page_qss)
            except Exception:
                pass
        try:
            from qfluentwidgets import qconfig
            qconfig.themeChanged.connect(self.on_theme_changed)
        except Exception:
            pass

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(500)

        self.clip_timer = QTimer(self)
        self.clip_timer.timeout.connect(self.check_clipboard)
        self.clip_timer.start(1500)

        QTimer.singleShot(0, self.boot)

    def _center_if_offscreen(self):
        try:
            scr = QApplication.primaryScreen().availableGeometry()
            fg = self.frameGeometry()
            if scr.contains(fg.center()) and fg.width() <= scr.width():
                return
            if fg.width() > scr.width() or fg.height() > scr.height():
                self.resize(min(1360, scr.width() - 80), min(900, scr.height() - 80))
            self.move(scr.center().x() - self.width() // 2,
                      scr.center().y() - self.height() // 2)
        except Exception:
            pass

    def on_theme_changed(self, *a):
        try:
            self.fav_page.apply_theme()
        except Exception:
            pass
        try:
            rows = list(self.dl_page.run_rows.values()) + list(self.dl_page.done_rows.values())
            for row in rows:
                row.apply_theme()
                row.update_task(row.task)
        except Exception:
            pass

    def closeEvent(self, e):
        try:
            if self.settings.get('remember_window'):
                self.settings['window_geo'] = base64.b64encode(
                    bytes(self.saveGeometry().data())).decode('ascii')
                save_settings(self.settings)
        except Exception:
            pass
        try:
            self.loader.shutdown()
        except Exception as e:
            diag_exc('closeEvent:停止封面线程', e)
        try:
            self.archive_page.shutdown()
        except Exception as e:
            diag_exc('closeEvent:关闭追更页', e)
        super().closeEvent(e)

    # ---------- 通用 ----------

    def on_status(self, text):
        try:
            self.parse_page.status_label.setText(text)
        except Exception:
            pass

    def toast(self, text, ok=True):
        try:
            InfoBar.success('', text, duration=2600, position=InfoBarPosition.TOP_RIGHT,
                            parent=self) if ok else InfoBar.error(
                '', text, duration=3200, position=InfoBarPosition.TOP_RIGHT, parent=self)
        except Exception:
            pass

    def _on_cover_signal(self, key, data):
        self._on_cover(key, data)

    def _on_cover(self, key, image):
        if image is None:
            return
        try:
            if image.isNull():
                return
        except Exception:
            return
        pix = QPixmap.fromImage(image)
        if pix.isNull():
            return
        if key.startswith('TH'):
            try:
                generation, row = key[2:].split(':', 1)
                self.parse_page.set_thumb(int(row), pix, int(generation))
            except Exception:
                pass
            return
        if key.startswith('FD'):
            try:
                self.fav_page.set_folder_cover(key, pix)
            except Exception:
                pass
            return
        if key.startswith('F'):
            # 收藏页卡片模型（虚拟列表）：只刷新对应的行
            try:
                self.fav_page.model.on_cover_loaded(key)
            except Exception:
                pass
            return
        for w in self._cover_widgets.get(key, []):
            try:
                w.setPixmap(pix)
            except Exception:
                pass

    def bind_cover(self, key, label):
        self._cover_widgets.setdefault(key, []).append(label)

    # ---------- 启动 ----------

    def boot(self):
        if self.client.load_cookies(COOKIES_PATH):
            threading.Thread(target=self._check_login, daemon=True).start()
            # 后台预热封面 CDN 的 keep-alive 连接：TLS 握手在后台串行完成，
            # 进收藏页时直接复用，不再在 UI 线程抢 GIL。
            threading.Thread(target=self.client.prewarm_cover_connections,
                             daemon=True).start()
        geo = self.settings.get('window_geo') or ''
        if self.settings.get('remember_window') and len(geo) > 60:
            try:
                self.restoreGeometry(base64.b64decode(geo))
                # 分辨率/缩放变化后旧坐标可能落到屏幕外，落到屏幕外就居中重开
                from PySide6.QtWidgets import QApplication as _QA
                r = self.frameGeometry()
                visible = False
                for scr in _QA.screens():
                    if scr.availableGeometry().intersects(r):
                        visible = True
                        break
                if not visible:
                    self.resize(1720, 1060)
                    scr = _QA.primaryScreen().availableGeometry()
                    self.move(scr.center().x() - self.width() // 2,
                              scr.center().y() - self.height() // 2)
            except Exception:
                pass

    def _check_login(self):
        try:
            nav = self.client.get_nav()
            if nav:
                BUS.login.emit(nav)
        except Exception:
            pass

    def check_clipboard(self):
        if not self.settings.get('clip_monitor'):
            return
        try:
            txt = QApplication.clipboard().text()
        except Exception:
            return
        if not txt or txt == self._last_clip:
            return
        self._last_clip = txt
        t = txt.strip()
        if re.search(r'(bilibili\.com|b23\.tv)', t) and len(t) < 400:
            self.parse_page.set_url(t)
            self.parse_page.do_parse()

    # ---------- 任务调度 ----------

    def reap_stalled(self, now=None):
        """把长时间没有心跳的 running 任务退回队列，避免它们永久占住并发位。"""
        now = time.time() if now is None else now
        freed = 0
        for t in self.tasks:
            if t.get('status') != 'running':
                continue
            limit = MERGE_STALL_LIMIT if t.get('stage') == 'merge' else STALL_LIMIT
            beat = float(t.get('beat') or 0)
            if not beat or now - beat <= limit:
                continue
            t['_stalled'] = True
            ev = self.stop_flags.get(t['id'])
            if ev is not None:
                ev.set()
            t['msg'] = '下载停滞超过 %d 秒' % limit
            t['last_error'] = t['msg']
            if task_retry_plan(t, now) == 'wait':
                BUS.status.emit('停滞重排（%d 秒后重试）：%s'
                                % (t['retry_delay'], (t['title'] or '')[:24]))
            else:
                t['msg'] = '下载多次停滞，已停止（可手动重试）'
                BUS.status.emit('停滞失败：%s' % (t['title'] or '')[:26])
            freed += 1
        return freed

    def tick(self):
        now = time.time()
        self.reap_stalled(now)
        running = sum(1 for t in self.tasks if t['status'] == 'running')
        limit = max(1, int(self.settings.get('parallel') or 2))
        cooling = now < float(getattr(self, '_cdn_backoff_until', 0) or 0)
        if running < limit and not cooling:
            for t in self.tasks:
                if t['status'] == 'wait' and float(t.get('retry_at') or 0) <= now:
                    self.start_task(t)
                    break
        self.dl_page.refresh(self.tasks)
        self._save_tick = getattr(self, '_save_tick', 0) + 1
        if self._save_tick % 6 == 0:
            save_tasks(self.tasks)

    def start_task(self, t):
        t['status'] = 'running'
        t['speed'] = ''
        t['beat'] = time.time()
        t['stage'] = 'start'
        t['retry_at'] = 0
        t.pop('_stalled', None)
        ev = threading.Event()
        self.stop_flags[t['id']] = ev
        threading.Thread(target=self.run_task, args=(t, ev), daemon=True).start()

    def run_task(self, t, ev):
        tid = t['id']
        try:
            normalize_task(t)
            ref = 'https://www.bilibili.com/video/%s' % (t.get('bvid') or '')
            tmpdir = os.path.join(os.path.dirname(t['save_path']), '.bvd_tmp')
            os.makedirs(tmpdir, exist_ok=True)
            vpath = os.path.join(tmpdir, '%d.v.m4s' % tid)
            apath = os.path.join(tmpdir, '%d.a.m4s' % tid)
        except Exception as e:
            # 目录/路径初始化也必须进入任务终态处理，不能让线程直接死掉并占住并发位。
            t['msg'] = friendly_error(e)
            t['last_error'] = str(e)[:300]
            t['status'] = 'fail'
            t['speed'] = ''
            self.stop_flags.pop(tid, None)
            save_tasks(self.tasks)
            return
        try:
            if not t.get('cid'):
                pages = self.client.get_pagelist(t['bvid'])
                if not pages:
                    raise BiliError('拿不到分P信息')
                t['cid'] = pages[0]['cid']
            BUS.status.emit('获取播放地址：%s' % t['title'][:40])
            if t['kind'] == 'bangumi':
                st = self.client.get_streams(ep_id=t['ep_id'], cid=t['cid'])
            else:
                st = self.client.get_streams(bvid=t['bvid'], cid=t['cid'])
            want_v = bool(self.settings.get('with_video', True))
            want_a = bool(self.settings.get('with_audio', True))
            v = pick_video(st, t['qn'], t['codec']) if want_v else None
            a = pick_audio(st, t['audio_id']) if want_a else None
            if not v and not a:
                raise BiliError('没有可用的流（检查媒体选项）')
            dur = st.get('duration') or 0
            src = v or a
            t['size'] = src.get('size') or estimate_size(src['bandwidth'], dur)
            state = {'last_t': time.time(), 'last_b': 0, 'beat_b': 0}
            # 心跳：tick() 里的停滞看门狗靠它判断线程是否还活着
            t['stage'] = 'download'
            t['beat'] = time.time()

            def cb(done, total):
                # 心跳只在「真有进展」时刷新：慢速滴流每秒也会回调，
                # 无条件刷新会让 150 秒的停滞看门狗永不触发，任务永远停在 99%。
                if done - state.get('beat_b', 0) >= 262144:
                    state['beat_b'] = done
                    t['beat'] = time.time()
                now = time.time()
                if now - state['last_t'] >= 0.4:
                    dt = now - state['last_t']
                    spd = (done - state['last_b']) / dt if dt > 0 else 0
                    state['last_t'], state['last_b'] = now, done
                    t['progress'] = min(0.86, (done / total if total else 0) * 0.86)
                    t['speed'] = fmt_size(spd) + '/s' if spd > 0 else ''

            if v:
                core.BiliClient.download_file(
                    v['url'], vpath, threads=int(self.settings.get('threads') or 8),
                    referer=ref, progress_cb=cb, stop_check=ev.is_set,
                    limiter=self.limiter)
            if a:
                BUS.status.emit('下载音轨：%s' % t['title'][:40])
                t['stage'] = 'download'
                t['beat'] = time.time()

                def cb2(done, total):
                    if done - state.get('beat_b', 0) >= 262144:
                        state['beat_b'] = done
                        t['beat'] = time.time()
                    t['progress'] = 0.86 + min(0.09, (done / total if total else 0) * 0.09)
                core.BiliClient.download_file(
                    a['url'], apath, threads=4, referer=ref, progress_cb=cb2,
                    stop_check=ev.is_set, limiter=self.limiter)
            BUS.status.emit('合并：%s' % t['title'][:40])
            t['stage'] = 'merge'
            t['beat'] = time.time()
            t['progress'] = 0.96
            # 不再提前删除旧成品：merge 内部写 .merging 成功后才覆盖，
            # 合并失败时旧文件还在，不会白丢一次下载。
            ok, msg = core.BiliClient.merge(
                vpath if v else None, apath if a else None, t['save_path'],
                container=t['container'])
            if not ok:
                raise BiliError(msg)
            t['stage'] = 'post'
            t['beat'] = time.time()
            for p in (vpath, apath):
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except Exception as e:
                    diag_exc('run_task:删除文件', e)
            try:
                for f in os.listdir(tmpdir):
                    os.remove(os.path.join(tmpdir, f))
                os.rmdir(tmpdir)
            except Exception as e:
                diag_exc('run_task:删除文件', e)
            base = os.path.splitext(t['save_path'])[0]
            if t.get('with_cover'):
                cov = t.get('cover') or ''
                if cov:
                    self.client.fetch_cover(cov, base + '.jpg')
            if t.get('with_danmaku') and t.get('cid'):
                self.client.fetch_danmaku_xml(t['cid'], base + '.xml')
            if t.get('with_subtitle') and t.get('cid'):
                self.client.fetch_subtitle(t.get('bvid'), t['cid'], base + '.srt')
            t['status'] = 'done'
            t['progress'] = 1.0
            t['speed'] = ''
            BUS.status.emit('完成：%s' % os.path.basename(t['save_path']))
            self._record_history(t)
            if self.settings.get('notify'):
                try:
                    import winsound
                    winsound.MessageBeep(0x40)
                except Exception as e:
                    diag_exc('下载任务', e)
            if self.settings.get('open_after'):
                try:
                    os.startfile(os.path.dirname(t['save_path']))
                except Exception as e:
                    diag_exc('下载任务收尾', e)
        except Cancelled:
            # 看门狗已经写好状态（退避重排/失败）时不要覆盖成暂停
            if not t.get('_stalled'):
                t['status'] = 'pause'
            t['speed'] = ''
        except Exception as e:
            t['msg'] = friendly_error(e)
            t['last_error'] = str(e)[:300]
            if task_retry_plan(t) == 'wait':
                BUS.status.emit('重试(%d/%d)，%d 秒后：%s —— %s' % (
                    t['tries'], MAX_TRIES, t['retry_delay'],
                    (t['title'] or '')[:20], t['msg']))
                # 被拒/超时说明对端在压我们，全局缓一缓，别把整条队列拖垮
                if any(k in t['msg'] for k in ('CDN', '超时', '中断', '连接', '风控')):
                    self._cdn_backoff_until = time.time() + 20
            else:
                BUS.status.emit('失败：%s —— %s' % ((t['title'] or '')[:30], t['msg']))
        finally:
            t['stage'] = ''
            self.stop_flags.pop(tid, None)
            save_tasks(self.tasks)

    def _record_history(self, t):
        try:
            key = t.get('ep_id') or ('%s-%s' % (t.get('bvid'), t.get('cid')))
            self.history[str(key)] = {
                'title': t['title'], 'path': t['save_path'],
                'time': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            }
            save_history(self.history)
        except Exception:
            pass

    # ---------- 添加任务 ----------

    def make_path(self, it):
        s = self.settings
        title = it.get('title') or 'video'
        up = it.get('up') or 'unknown'
        ts = it.get('pubdate') or 0
        date_s = ''
        if ts:
            try:
                date_s = datetime.datetime.fromtimestamp(int(ts)).strftime('%Y.%m.%d')
            except Exception:
                date_s = ''
        if not date_s:
            date_s = datetime.datetime.now().strftime('%Y.%m.%d')
        ctx = {
            'title': title, 'up': up, 'uid': it.get('up_id') or '',
            'bvid': it.get('bvid') or '',
            'p': it.get('index') or 1,
            'qn': s.get('quality', '').replace('自动（最高）', ''),
            'codec': s.get('codec', ''),
            'date': date_s,
        }
        if it.get('kind') == 'bangumi':
            # 番剧固定按剧名建目录，文件名用 集标题
            ctx['title'] = it.get('series') or title
            name = fmt_template('{title}', {'title': title})
            sub = it.get('series') or ctx['title']
        else:
            name_ctx = dict(ctx)
            main = it.get('main_title') or ''
            if main and main != title:
                name_ctx['title'] = '%s - P%s %s' % (main, it.get('index') or 1, title)
            name = fmt_template(s.get('name_tpl') or '{title}', name_ctx)
            sub = fmt_template(s.get('dir_tpl') or '', ctx)
        name = sanitize_filename(name)
        sub = (sub.strip().strip('_').strip() or '') if sub.strip() else ''
        sub = sanitize_filename(sub) if sub else ''
        folder = os.path.join(s.get('download_dir') or '.', sub) if sub else (
            s.get('download_dir') or '.')
        ext = '.mkv' if s.get('container') == 'MKV' else '.mp4'
        # Windows 路径长度保护（260 字符上限）
        full = os.path.join(folder, name + ext)
        while len(full) > 235 and len(name) > 12:
            name = name[:-4]
            full = os.path.join(folder, name + ext)
        return full

    @staticmethod
    def unique_path(path):
        base, ext = os.path.splitext(path)
        n = 1
        while os.path.exists('%s (%d)%s' % (base, n, ext)):
            n += 1
        return '%s (%d)%s' % (base, n, ext)

    def add_tasks(self, items, start_now=False):
        if not items:
            self.toast('没有勾选任何条目', ok=False)
            return
        s = self.settings
        qn = QN_BY_TEXT.get(s.get('quality'), 0)
        codec = CODEC_BY_TEXT.get(s.get('codec'), 'auto')
        audio_id = AQ_BY_TEXT.get(s.get('audio'), 0)
        container = 'mkv' if s.get('container') == 'MKV' else 'mp4'
        dup = s.get('dup_action', '跳过')
        added = skipped = 0
        for it in items:
            path = self.make_path(it)
            if os.path.exists(path):
                if dup == '跳过':
                    skipped += 1
                    continue
                if dup == '自动改名':
                    path = self.unique_path(path)
            self.task_seq += 1
            self.tasks.append({
                'id': self.task_seq, 'title': it.get('title') or '',
                'kind': it.get('kind') or 'video',
                'bvid': it.get('bvid'), 'cid': it.get('cid'),
                'ep_id': it.get('ep_id'), 'index': it.get('index'),
                'up': it.get('up') or '', 'cover': it.get('cover') or '',
                'qn': qn, 'codec': codec, 'audio_id': audio_id,
                'container': container, 'save_path': path,
                'with_cover': bool(s.get('with_cover')),
                'with_danmaku': bool(s.get('with_danmaku')),
                'with_subtitle': bool(s.get('with_subtitle')),
                'size': 0, 'progress': 0.0, 'speed': '',
                'status': 'wait', 'msg': '',
            })
            added += 1
        save_tasks(self.tasks)
        msg = '已加入 %d 个任务' % added
        if skipped:
            msg += '，%d 个已存在已跳过' % skipped
        self.toast(msg)
        if start_now:
            self.tick()

    def save_opt_defaults(self):
        s = self.settings
        s['quality'] = self.parse_page.cb_q.currentText()
        s['codec'] = self.parse_page.cb_c.currentText()
        s['audio'] = self.parse_page.cb_a.currentText()
        s['container'] = self.parse_page.cb_k.currentText()
        s['with_video'] = self.parse_page.ck_video.isChecked()
        s['with_audio'] = self.parse_page.ck_audio.isChecked()
        s['with_cover'] = self.parse_page.ck_cover.isChecked()
        s['with_danmaku'] = self.parse_page.ck_dm.isChecked()
        s['with_subtitle'] = self.parse_page.ck_sub.isChecked()
        save_settings(s)


# ==========================================================================
# 解析页
# ==========================================================================

class ParsePage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.setObjectName('ParsePage')
        self.info = None
        self.items = []
        self._thumbs = {}
        self._parse_request_id = 0
        self._thumb_generation = 0
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 20, 28, 20)
        outer.setSpacing(12)
        self._build_header(outer)
        self._build_link_card(outer)
        self._build_info_card(outer)
        self._build_workspace(outer)
        self._bind_option_autosave()
        self._update_selection_ui()

    def _build_header(self, outer):
        head = QHBoxLayout()
        head.addWidget(TitleLabel('解析与下载', self))
        head.addStretch(1)
        self.status_label = CaptionLabel('就绪', self)
        self.status_label.setTextColor(QColor('#8a93a3'), QColor('#8a93a3'))
        head.addWidget(self.status_label)
        self.login_label = CaptionLabel('未登录', self)
        head.addSpacing(8)
        head.addWidget(self.login_label)
        self.btn_login = PushButton('登录', self)
        self.btn_login.clicked.connect(self._open_login)
        head.addSpacing(6)
        head.addWidget(self.btn_login)
        outer.addLayout(head)

    def _build_link_card(self, outer):
        # 第一步：输入链接并解析。
        url_card = CardWidget(self)
        url_lay = QVBoxLayout(url_card)
        url_lay.setContentsMargins(18, 12, 18, 12)
        url_lay.setSpacing(8)
        url_head = QHBoxLayout()
        url_head.addWidget(SubtitleLabel('视频链接', url_card))
        url_head.addWidget(CaptionLabel(
            '投稿视频、番剧、UP 主空间均可；粘贴后按回车解析', url_card))
        url_head.addStretch(1)
        url_lay.addLayout(url_head)
        input_row = QHBoxLayout()
        self.url_edit = LineEdit(url_card)
        self.url_edit.setPlaceholderText(
            '粘贴 BV / av / 视频链接 / b23.tv 短链 / 番剧 ep·ss / 分P链接')
        self.url_edit.setClearButtonEnabled(True)
        self.url_edit.returnPressed.connect(self.do_parse)
        input_row.addWidget(self.url_edit, 1)
        self.btn_paste = PushButton('粘贴', url_card)
        self.btn_paste.clicked.connect(self.paste)
        input_row.addWidget(self.btn_paste)
        self.btn_parse = PrimaryPushButton('解析链接', url_card)
        self.btn_parse.clicked.connect(self.do_parse)
        input_row.addWidget(self.btn_parse)
        url_lay.addLayout(input_row)
        outer.addWidget(url_card)

    def _build_info_card(self, outer):
        # 第二步：展示解析结果，保留封面、标题和元信息。
        self.info_card = CardWidget(self)
        il = QHBoxLayout(self.info_card)
        il.setContentsMargins(16, 12, 16, 12)
        il.setSpacing(16)
        self.cover_label = QLabel(self.info_card)
        self.cover_label.setFixedSize(212, 120)
        self.cover_label.setStyleSheet('background:#11151d;border-radius:8px;')
        self.cover_label.setScaledContents(True)
        il.addWidget(self.cover_label)
        right = QVBoxLayout()
        right.setSpacing(6)
        self.title_label = SubtitleLabel('', self.info_card)
        self.title_label.setWordWrap(True)
        right.addWidget(self.title_label)
        self.meta_label = CaptionLabel('', self.info_card)
        self.meta_label.setTextColor(QColor('#9aa4b2'), QColor('#9aa4b2'))
        right.addWidget(self.meta_label)
        self.desc_label = CaptionLabel('', self.info_card)
        self.desc_label.setTextColor(QColor('#6b7484'), QColor('#6b7484'))
        self.desc_label.setWordWrap(True)
        right.addWidget(self.desc_label)
        right.addStretch(1)
        il.addLayout(right, 1)
        self.info_card.hide()
        outer.addWidget(self.info_card)

    def _build_workspace(self, outer):
        # 第三步：左侧选内容，右侧确认下载方案。
        workspace = QHBoxLayout()
        workspace.setSpacing(12)
        self.list_card = CardWidget(self)
        list_lay = QVBoxLayout(self.list_card)
        list_lay.setContentsMargins(14, 12, 14, 12)
        list_lay.setSpacing(8)
        list_head = QHBoxLayout()
        list_head.addWidget(SubtitleLabel('内容列表', self.list_card))
        self.selection_label = CaptionLabel('尚未解析', self.list_card)
        list_head.addWidget(self.selection_label)
        list_head.addStretch(1)
        self.btn_sel_all = PushButton('全选', self.list_card)
        self.btn_sel_all.clicked.connect(self.select_all)
        self.btn_sel_all.hide()
        list_head.addWidget(self.btn_sel_all)
        self.btn_sel_inv = PushButton('反选', self.list_card)
        self.btn_sel_inv.clicked.connect(self.invert_all)
        self.btn_sel_inv.hide()
        list_head.addWidget(self.btn_sel_inv)
        self.btn_more = PushButton('加载更多投稿', self.list_card)
        self.btn_more.clicked.connect(self.load_more)
        self.btn_more.hide()
        list_head.addWidget(self.btn_more)
        list_lay.addLayout(list_head)

        self.list_stack = QStackedWidget(self.list_card)
        self.empty_view = QWidget(self.list_stack)
        self.empty_view.setStyleSheet('background:transparent;')
        empty_lay = QVBoxLayout(self.empty_view)
        empty_lay.setContentsMargins(28, 24, 28, 24)
        empty_lay.addStretch(1)
        self.empty_title = SubtitleLabel('粘贴 B 站链接后开始解析', self.empty_view)
        self.empty_title.setAlignment(Qt.AlignCenter)
        empty_lay.addWidget(self.empty_title)
        self.empty_hint = CaptionLabel(
            '解析完成后，可在这里勾选分P、番剧集或投稿。下载选项在右侧。',
            self.empty_view)
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setAlignment(Qt.AlignCenter)
        empty_lay.addWidget(self.empty_hint)
        empty_lay.addStretch(1)

        self.table = TableWidget(self.list_stack)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setWordWrap(False)
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(['选择', '封面', 'P/集', '标题', '时长'])
        self.table.verticalHeader().setDefaultSectionSize(58)
        self.table.setIconSize(QSize(88, 50))
        self.table.setFont(QFont('Microsoft YaHei UI', 11))
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.itemChanged.connect(self._item_changed)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 48)
        hh.setSectionResizeMode(1, QHeaderView.Fixed)
        self.table.setColumnWidth(1, 100)
        hh.setSectionResizeMode(2, QHeaderView.Fixed)
        self.table.setColumnWidth(2, 56)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.Fixed)
        self.table.setColumnWidth(4, 88)
        self.list_stack.addWidget(self.empty_view)
        self.list_stack.addWidget(self.table)
        self.list_stack.setCurrentWidget(self.empty_view)
        list_lay.addWidget(self.list_stack, 1)
        workspace.addWidget(self.list_card, 1)

        self.plan_card = CardWidget(self)
        self.plan_card.setFixedWidth(372)
        plan_lay = QVBoxLayout(self.plan_card)
        plan_lay.setContentsMargins(18, 14, 18, 14)
        plan_lay.setSpacing(8)
        plan_lay.addWidget(SubtitleLabel('下载方案', self.plan_card))
        plan_tip = CaptionLabel('只影响本次新建的任务；已加入队列的设置不变。',
                                self.plan_card)
        plan_tip.setWordWrap(True)
        plan_lay.addWidget(plan_tip)
        self.cb_q = self._combo(self.plan_card, QUALITY_CHOICES, '画质', plan_lay)
        self.cb_c = self._combo(self.plan_card, CODEC_CHOICES, '编码', plan_lay)
        self.cb_a = self._combo(self.plan_card, AUDIO_CHOICES, '音质', plan_lay)
        self.cb_k = self._combo(self.plan_card, CONTAINER_CHOICES, '封装格式', plan_lay)
        s = self.app.settings
        self.cb_q.setCurrentText(s.get('quality', QUALITY_CHOICES[0]))
        self.cb_c.setCurrentText(s.get('codec', CODEC_CHOICES[0]))
        self.cb_a.setCurrentText(s.get('audio', AUDIO_CHOICES[0]))
        self.cb_k.setCurrentText(s.get('container', CONTAINER_CHOICES[0]))
        plan_lay.addWidget(CaptionLabel('媒体流', self.plan_card))
        media_row = QHBoxLayout()
        self.ck_video = CheckBox('视频', self.plan_card)
        self.ck_audio = CheckBox('音轨', self.plan_card)
        self.ck_video.setChecked(bool(s.get('with_video', True)))
        self.ck_audio.setChecked(bool(s.get('with_audio', True)))
        media_row.addWidget(self.ck_video)
        media_row.addWidget(self.ck_audio)
        media_row.addStretch(1)
        plan_lay.addLayout(media_row)
        plan_lay.addWidget(CaptionLabel('附加文件', self.plan_card))
        self.ck_cover = CheckBox('封面', self.plan_card)
        self.ck_dm = CheckBox('弹幕 XML', self.plan_card)
        self.ck_sub = CheckBox('字幕 SRT', self.plan_card)
        self.ck_cover.setChecked(bool(s.get('with_cover')))
        self.ck_dm.setChecked(bool(s.get('with_danmaku')))
        self.ck_sub.setChecked(bool(s.get('with_subtitle')))
        for ck in (self.ck_cover, self.ck_dm, self.ck_sub):
            plan_lay.addWidget(ck)
        self.plan_selection = CaptionLabel('等待解析后选择内容', self.plan_card)
        self.plan_selection.setTextColor(QColor('#5c6672'), QColor('#8a93a3'))
        plan_lay.addWidget(self.plan_selection)
        self.btn_add = PushButton('加入下载队列', self.plan_card)
        self.btn_add.clicked.connect(lambda: self.enqueue(False))
        self.btn_now = PrimaryPushButton('开始下载', self.plan_card)
        self.btn_now.clicked.connect(lambda: self.enqueue(True))
        self.btn_add.setEnabled(False)
        self.btn_now.setEnabled(False)
        plan_lay.addWidget(self.btn_add)
        plan_lay.addWidget(self.btn_now)
        plan_lay.addStretch(1)
        workspace.addWidget(self.plan_card)
        outer.addLayout(workspace, 1)

    def _bind_option_autosave(self):
        self._opt_timer = QTimer(self)
        self._opt_timer.setSingleShot(True)
        self._opt_timer.timeout.connect(self._save_opts_now)
        for cb in (self.cb_q, self.cb_c, self.cb_a, self.cb_k):
            cb.currentTextChanged.connect(self._opt_changed)
        for ck in (self.ck_video, self.ck_audio, self.ck_cover, self.ck_dm, self.ck_sub):
            ck.stateChanged.connect(self._opt_changed)

    def _opt_changed(self, *a):
        self._opt_timer.start(400)

    def _save_opts_now(self):
        try:
            self.app.save_opt_defaults()
        except Exception:
            pass

    def _open_login(self):
        try:
            self.app.fav_page.open_login()
        except Exception as e:
            self.app.toast('打开登录失败：%s' % e, ok=False)

    def _combo(self, parent, values, label, layout):
        lay = QVBoxLayout()
        lay.setSpacing(2)
        lb = CaptionLabel(label, parent)
        lb.setTextColor(QColor('#8a93a3'), QColor('#8a93a3'))
        lay.addWidget(lb)
        cb = ComboBox(parent)
        cb.addItems(values)
        cb.setFixedWidth(300)
        lay.addWidget(cb)
        layout.addLayout(lay)
        return cb

    def _update_selection_ui(self):
        total = len(self.items)
        selected = sum(1 for it in self.items if it.get('checked'))
        self.selection_label.setText(
            '已选 %d / %d' % (selected, total) if total else '尚未解析')
        if total:
            self.plan_selection.setText('已选 %d 项' % selected)
            self.empty_title.setText('没有可下载的条目')
            self.empty_hint.setText('检查链接类型，或确认投稿/番剧仍可访问。')
            self.list_stack.setCurrentWidget(self.table)
        else:
            self.plan_selection.setText('等待解析后选择内容')
            self.empty_title.setText('粘贴 B 站链接后开始解析')
            self.empty_hint.setText(
                '支持投稿视频、番剧和 UP 主空间；解析后在这里选择要下载的内容。')
            self.list_stack.setCurrentWidget(self.empty_view)
        self.btn_add.setText('加入下载队列' + ('（%d）' % selected if selected else ''))
        self.btn_now.setText('开始下载' + ('（%d）' % selected if selected else ''))
        self.btn_add.setEnabled(selected > 0)
        self.btn_now.setEnabled(selected > 0)

    # ---------- 动作 ----------

    def set_url(self, t):
        self.url_edit.setText(t)

    def paste(self):
        t = QApplication.clipboard().text()
        if t:
            self.url_edit.setText(t.strip()[:400])

    def do_parse(self):
        if not self.btn_parse.isEnabled():
            return
        text = self.url_edit.text().strip()
        if not text:
            self.app.toast('先粘贴一个链接', ok=False)
            return
        self._parse_request_id += 1
        request_id = self._parse_request_id
        self.btn_parse.setEnabled(False)
        self.status_label.setText('正在解析…')
        threading.Thread(target=self._parse_worker, args=(text, request_id),
                         daemon=True).start()

    def _parse_worker(self, text, request_id):
        try:
            r = self.app.client.parse_input(text)
            if r['kind'] == 'video':
                info = self.app.client.get_video_info(bvid=r.get('bvid'),
                                                      aid=r.get('aid'))
                info['_want_p'] = r.get('p') or 0
            elif r['kind'] == 'bangumi':
                info = self.app.client.get_bangumi_info(r['sub'], r['id'])
                info['_want_ep'] = r['id'] if r['sub'] == 'ep' else 0
            elif r['kind'] == 'space':
                res = self.app.client.get_space_videos(r['mid'], pn=1, ps=50)
                items = res.get('items') or []
                info = {
                    'kind': 'space', 'mid': r['mid'], 'page': 1,
                    'count': res.get('count') or 0, 'loaded': len(items),
                    'title': ((items[0].get('up') if items else 'UP 主')
                              + ' 的全部投稿'),
                    'owner': items[0].get('up') if items else '',
                    'owner_mid': r['mid'],
                    'cover': items[0].get('cover') if items else '',
                    'desc': '共 %d 个投稿，已加载前 %d 个' % (
                        res.get('count') or 0, len(items)),
                    'duration': 0, 'pubdate': 0, 'pages': [],
                    'space_items': items, '_want_p': 0,
                }
            else:
                raise BiliError('暂不支持该类型（投稿视频、番剧、UP主空间）')
            info['_request_id'] = request_id
            BUS.parsed.emit(info)
        except Exception as e:
            BUS.parse_err.emit(str(e))

    def on_parsed(self, info):
        request_id = info.get('_request_id')
        if request_id is not None and request_id != self._parse_request_id:
            return
        info = dict(info)
        info.pop('_request_id', None)
        self._thumb_generation = request_id or (self._thumb_generation + 1)
        self._thumbs = {}
        self.info = info
        self.btn_parse.setEnabled(True)
        self.title_label.setText(info.get('title') or '')
        if info.get('kind') == 'bangumi':
            meta = '番剧 · %s · 共 %d 集' % (info.get('owner') or '',
                                          len(info.get('episodes') or []))
        else:
            meta = '%s · %s · %s · %d P' % (
                info.get('owner') or '', fmt_duration(info.get('duration')),
                info.get('bvid') or '', len(info.get('pages') or []))
        self.meta_label.setText(meta)
        desc = re.sub(r'\s+', ' ', info.get('desc') or '')
        self.desc_label.setText(desc[:150] + ('…' if len(desc) > 150 else ''))
        self.info_card.show()

        self.items = []
        if info.get('kind') == 'space':
            for it in info.get('space_items') or []:
                self.items.append({
                    'kind': 'video', 'bvid': it.get('bvid'), 'cid': None,
                    'title': it.get('title') or '',
                    'duration': it.get('duration') or 0,
                    'index': len(self.items) + 1,
                    'pubdate': it.get('created') or 0,
                    'up': it.get('up') or '', 'up_id': it.get('up_id') or 0,
                    'cover': it.get('cover') or '', 'checked': True,
                })
            self.render_table()
            self._update_more_btn()
            self.status_label.setText(
                '共 %d 个投稿，已加载 %d 个' % (info.get('count') or 0,
                                              len(self.items)))
            cov = info.get('cover') or ''
            if cov:
                self.app.loader.request('parse_cover', cov, size=(212, 120))
            return
        if info.get('kind') == 'bangumi':
            want_ep = info.get('_want_ep') or 0
            for i, e in enumerate(info.get('episodes') or []):
                num = e.get('title') or str(i + 1)
                title = ('第%s集 %s' % (num, e.get('long_title') or '')).strip()
                self.items.append({
                    'kind': 'bangumi', 'ep_id': e.get('ep_id'),
                    'bvid': e.get('bvid'), 'cid': e.get('cid'),
                    'title': title, 'duration': e.get('duration') or 0,
                    'index': i + 1, 'series': info.get('title') or '',
                    'pubdate': info.get('pubdate') or 0,
                    'up': info.get('owner') or '',
                    'up_id': info.get('owner_mid') or 0,
                    'cover': info.get('cover') or '',
                    'checked': (not want_ep) or (e.get('ep_id') == want_ep),
                })
            if not any(it['checked'] for it in self.items) and self.items:
                self.items[0]['checked'] = True
        else:
            pages = info.get('pages') or []
            want_p = info.get('_want_p') or 0
            for i, p in enumerate(pages):
                title = p.get('title') or ('P%d' % (i + 1))
                if len(pages) == 1:
                    title = info.get('title')
                self.items.append({
                    'kind': 'video', 'bvid': info.get('bvid'),
                    'cid': p.get('cid'), 'title': title,
                    'duration': p.get('duration') or 0,
                    'index': p.get('index') or i + 1,
                    'main_title': info.get('title') or '',
                    'pubdate': info.get('pubdate') or 0,
                    'up': info.get('owner') or '',
                    'up_id': info.get('owner_mid') or 0,
                    'cover': info.get('cover') or '',
                    'checked': True if not want_p else (p.get('index') == want_p),
                })
        mode = self.app.settings.get('auto_select', '只选当前视频')
        if mode == '全选':
            for it in self.items:
                it['checked'] = True
        elif mode == '全不选':
            for it in self.items:
                it['checked'] = False
        self.render_table()
        self._update_more_btn()

        cov = info.get('cover') or ''
        if cov:
            self.app.loader.request('parse_cover', cov, size=(212, 120))
        self.status_label.setText('解析完成')

    def _update_more_btn(self):
        info = self.info or {}
        has_multiple = len(self.items) > 1
        self.btn_sel_all.setVisible(has_multiple)
        self.btn_sel_inv.setVisible(has_multiple)
        if info.get('kind') == 'space' and (info.get('loaded') or 0) < (info.get('count') or 0):
            self.btn_more.show()
        else:
            self.btn_more.hide()

    def select_all(self):
        for it in self.items:
            it['checked'] = True
        self.render_table()

    def invert_all(self):
        for it in self.items:
            it['checked'] = not it.get('checked')
        self.render_table()

    def load_more(self):
        info = self.info or {}
        if info.get('kind') != 'space':
            return
        mid = info.get('mid')
        pn = (info.get('page') or 1) + 1
        self.btn_more.setEnabled(False)
        self.btn_more.setText('加载中…')

        def work():
            try:
                res = self.app.client.get_space_videos(mid, pn=pn, ps=50)
                BUS.space_more.emit(res, pn)
            except Exception as e:
                BUS.status.emit('加载更多失败：%s' % e)
                BUS.space_more.emit({}, pn)
        threading.Thread(target=work, daemon=True).start()

    def on_space_more(self, res, pn):
        try:
            self.btn_more.setEnabled(True)
            self.btn_more.setText('加载更多')
        except Exception:
            pass
        items = res.get('items') or []
        if not items:
            try:
                self.btn_more.hide()
            except Exception:
                pass
            return
        for it in items:
            self.items.append({
                'kind': 'video', 'bvid': it.get('bvid'), 'cid': None,
                'title': it.get('title') or '',
                'duration': it.get('duration') or 0,
                'index': len(self.items) + 1,
                'pubdate': it.get('created') or 0,
                'up': it.get('up') or '', 'up_id': it.get('up_id') or 0,
                'cover': it.get('cover') or '', 'checked': False,
            })
        if self.info:
            self.info['page'] = pn
            self.info['loaded'] = len(self.items)
        self.render_table()
        self._update_more_btn()
        self.status_label.setText('已加载 %d / %d 个' % (
            len(self.items), (self.info or {}).get('count') or 0))

    def render_table(self):
        self._thumbs = getattr(self, '_thumbs', {})
        tv = self.table
        tv.blockSignals(True)
        try:
            tv.setRowCount(len(self.items))
            for i, it in enumerate(self.items):
                chk = QTableWidgetItem()
                chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                chk.setCheckState(Qt.Checked if it.get('checked') else Qt.Unchecked)
                tv.setItem(i, 0, chk)
                cover_item = QTableWidgetItem()
                cached = self._thumbs.get(it.get('cover') or '')
                if cached is not None and not cached.isNull():
                    cover_item.setIcon(QIcon(cached))
                tv.setItem(i, 1, cover_item)
                idx = QTableWidgetItem(str(it.get('index') or i + 1))
                idx.setTextAlignment(Qt.AlignCenter)
                tv.setItem(i, 2, idx)
                tv.setItem(i, 3, QTableWidgetItem(it.get('title') or ''))
                dur = QTableWidgetItem(fmt_duration(it.get('duration')))
                dur.setTextAlignment(Qt.AlignCenter)
                tv.setItem(i, 4, dur)
        finally:
            tv.blockSignals(False)
        self.list_stack.setCurrentWidget(self.table if self.items else self.empty_view)
        self._update_selection_ui()
        self.load_thumbs()

    def load_thumbs(self):
        """异步请求封面；请求键含解析代次，旧请求不能污染新列表。"""
        self._thumbs = getattr(self, '_thumbs', {})
        seen = set()
        n = 0
        for i, it in enumerate(self.items):
            url = it.get('cover') or ''
            if not url or url in seen or url in self._thumbs:
                continue
            seen.add(url)
            key = 'TH%d:%d' % (self._thumb_generation, i)
            self.app.loader.request(key, url, size=(88, 50))
            n += 1
            if n >= 60:
                break

    def set_thumb(self, row, pix, generation=None):
        if generation is not None and generation != self._thumb_generation:
            return False
        url = ''
        if 0 <= row < len(self.items):
            url = self.items[row].get('cover') or ''
        self._thumbs = getattr(self, '_thumbs', {})
        if url:
            self._thumbs[url] = pix
        for i, it in enumerate(self.items):
            if i == row or (url and (it.get('cover') or '') == url):
                item = self.table.item(i, 1)
                if item is not None:
                    item.setIcon(QIcon(pix))
        return bool(url)

    def _item_changed(self, item):
        if item.column() == 0 and 0 <= item.row() < len(self.items):
            self.items[item.row()]['checked'] = (item.checkState() == Qt.Checked)
            self._update_selection_ui()

    def enqueue(self, start_now):
        picked = [it for it in self.items if it.get('checked')]
        if not picked:
            self.app.toast('没有勾选任何条目', ok=False)
            return
        self.app.save_opt_defaults()
        self.app.add_tasks(picked, start_now)
        self.app.switchTo(self.app.dl_page)


# ==========================================================================
# 下载页
# ==========================================================================

class TaskRow(QFrame):
    """下载任务行：封面 + 标题 + 标签 + 进度条 + 状态 + 操作"""

    pauseClicked = Signal(int)
    retryClicked = Signal(int)
    deleteClicked = Signal(int)

    def __init__(self, task, app, parent=None):
        super().__init__(parent)
        self.task = task
        self.app = app
        self.tid = task['id']
        self.setFixedHeight(96)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(12)

        self.cover = QLabel(self)
        self.cover.setFixedSize(128, 72)
        self.cover.setScaledContents(True)
        lay.addWidget(self.cover)
        key = 'T%d' % self.tid
        self.app.bind_cover(key, self.cover)
        if task.get('cover'):
            self.app.loader.request(key, task['cover'], size=(128, 72))

        mid = QVBoxLayout()
        mid.setSpacing(4)
        self.title = BodyLabel(os.path.basename(task.get('save_path') or ''), self)
        self.title.setToolTip(task.get('save_path') or '')
        self.title.setStyleSheet('background:transparent;font-size:17px;')
        mid.addWidget(self.title)

        self.meta = CaptionLabel('', self)
        self.meta.setStyleSheet('background:transparent;font-size:14px;')
        mid.addWidget(self.meta)

        self.bar = ProgressBar(self)
        self.bar.setFixedHeight(6)
        self.bar.setTextVisible(False)
        mid.addWidget(self.bar)
        lay.addLayout(mid, 1)

        self.state = CaptionLabel('', self)
        self.state.setFixedWidth(92)
        self.state.setAlignment(Qt.AlignCenter)
        self.state.setStyleSheet('background:transparent;')
        lay.addWidget(self.state)

        self.btn_action = TransparentToolButton(FluentIcon.PAUSE, self)
        self.btn_action.setFixedSize(34, 34)
        self.btn_action.clicked.connect(self._on_action)
        lay.addWidget(self.btn_action)
        self.btn_del = TransparentToolButton(FluentIcon.DELETE, self)
        self.btn_del.setFixedSize(34, 34)
        self.btn_del.clicked.connect(lambda: self.deleteClicked.emit(self.tid))
        lay.addWidget(self.btn_del)

        self.apply_theme()
        self.update_task(task)
        try:
            # setTextColor(浅色主题色, 深色主题色)——顺序写反会让两种主题下都看不清
            self.title.setTextColor(QColor('#12161c'), QColor('#f2f5f9'))
            self.meta.setTextColor(QColor('#5c6672'), QColor('#a8b3c2'))
        except Exception:
            pass

    def apply_theme(self):
        dark = isDarkTheme()
        bg = '#1b1f27' if dark else '#f5f6f8'
        border = '1px solid #262c36' if dark else '1px solid #e3e6ea'
        self.setStyleSheet(
            'TaskRow{background:%s;border:%s;border-radius:8px;}' % (bg, border))
        self.cover.setStyleSheet(
            'background:%s;border-radius:6px;' % ('#11151d' if dark else '#dfe3e8'))

    def _on_action(self):
        if self.task.get('status') == 'running':
            self.pauseClicked.emit(self.tid)
        else:
            self.retryClicked.emit(self.tid)

    def update_task(self, t):
        self.task = t
        st = t.get('status')
        prog = int((t.get('progress') or 0) * 100)
        self.bar.setValue(prog)
        qn = t.get('qn') or 0
        qn_txt = QN_TEXT.get(qn, '') if qn else '最高'
        codec = (t.get('codec') or 'auto').upper()
        size = fmt_size(t.get('size')) if (t.get('size') or 0) > 0 else ''
        spd = t.get('speed') or ''
        if st == 'fail' and (t.get('msg') or ''):
            err = str(t.get('msg'))[:70]
            self.meta.setText('失败原因：%s' % err)
            self.meta.setToolTip(str(t.get('msg')))
        else:
            parts = [('%s %s' % (qn_txt, codec)).strip()]
            if not size:
                # 还没开始下：显示「排队中」比「0 B · 0%」有用得多
                parts.append('已暂停' if st == 'pause' else '排队中')
            else:
                parts.append(size)
            parts.append('%d%%' % prog)
            if spd:
                parts.append(spd)
            self.meta.setText(' · '.join(parts))
        label = {'wait': '等待', 'running': '下载中', 'done': '完成',
                 'fail': '失败', 'skip': '已存在', 'pause': '已暂停'}.get(st, st)
        color = {'done': '#51cf66', 'fail': '#ff6b6b', 'running': '#58a6ff',
                 'pause': '#ffd43b'}.get(st, '#8a93a3' if isDarkTheme() else '#5c6672')
        self.state.setText(label)
        try:
            self.state.setTextColor(QColor(color), QColor(color))
        except Exception:
            pass
        if st == 'running':
            self.btn_action.setIcon(FluentIcon.PAUSE)
            self.btn_action.setToolTip('暂停')
        elif st in ('done', 'skip'):
            self.btn_action.setIcon(FluentIcon.SYNC)
            self.btn_action.setToolTip('重新下载')
        else:
            self.btn_action.setIcon(FluentIcon.PLAY)
            self.btn_action.setToolTip('继续')


class DownloadPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.setObjectName('DownloadPage')
        self.run_rows = {}
        self.done_rows = {}
        self.sort_mode = '添加顺序'
        self._run_order = []
        self._done_order = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 20, 28, 20)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.addWidget(TitleLabel('下载管理', self))
        self.count_label = CaptionLabel('', self)
        head.addSpacing(10)
        head.addWidget(self.count_label)
        head.addStretch(1)
        head.addWidget(CaptionLabel('排序', self))
        self.sort_box = ComboBox(self)
        self.sort_box.addItems(['添加顺序', '名称', '大小', '进度', '状态'])
        self.sort_box.setFixedWidth(124)
        self.sort_box.currentTextChanged.connect(lambda v: self.app.sort_tasks(v))
        head.addWidget(self.sort_box)
        lay.addLayout(head)

        metrics = QHBoxLayout()
        metrics.setSpacing(10)
        self.metric_values = {}
        metric_specs = (
            ('total', '全部任务'), ('running', '下载中'),
            ('waiting', '等待 / 暂停'), ('failed', '失败待处理'),
            ('done', '已完成'),
        )
        for key, label in metric_specs:
            card = CardWidget(self)
            card.setMinimumHeight(76)
            card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            card_lay = QVBoxLayout(card)
            card_lay.setContentsMargins(14, 8, 14, 8)
            card_lay.setSpacing(0)
            value = SubtitleLabel('0', card)
            value.setStyleSheet('font-size:22px;font-weight:700;')
            caption = CaptionLabel(label, card)
            card_lay.addWidget(value)
            card_lay.addWidget(caption)
            self.metric_values[key] = value
            metrics.addWidget(card, 1)
        lay.addLayout(metrics)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_start = PrimaryPushButton('全部开始', self)
        self.btn_start.clicked.connect(self.app.resume_all)
        bar.addWidget(self.btn_start)
        self.btn_pause = PushButton('全部暂停', self)
        self.btn_pause.clicked.connect(self.app.pause_all)
        bar.addWidget(self.btn_pause)
        self.btn_clear = PushButton('清空已完成', self)
        self.btn_clear.clicked.connect(self.clear_done)
        bar.addWidget(self.btn_clear)
        self.btn_dir = PushButton('打开下载目录', self)
        self.btn_dir.clicked.connect(self.open_dir)
        bar.addWidget(self.btn_dir)
        bar.addStretch(1)
        lay.addLayout(bar)

        # 两栏切换
        self.pivot = Pivot(self)
        self.pivot.addItem('running', '下载中', lambda: self.stack.setCurrentIndex(0))
        self.pivot.addItem('done', '已完成', lambda: self.stack.setCurrentIndex(1))
        lay.addWidget(self.pivot)

        self.stack = QStackedWidget(self)
        self.run_scroll, self.run_box, self.run_empty, self.run_empty_title, \
            self.run_empty_button = self._make_area(
                self.stack, '队列还是空的', '解析视频或番剧后，选择“加入下载队列”即可从这里管理。',
                '去解析视频')
        self.done_scroll, self.done_box, self.done_empty, self.done_empty_title, \
            self.done_empty_button = self._make_area(
                self.stack, '还没有完成任务', '下载完成后会保存在这里，可按名称、大小或状态排序。')
        self.stack.addWidget(self.run_scroll)
        self.stack.addWidget(self.done_scroll)
        lay.addWidget(self.stack, 1)
        self.pivot.setCurrentItem('running')

        foot = QHBoxLayout()
        self.foot_label = CaptionLabel('等待任务', self)
        foot.addWidget(self.foot_label)
        foot.addStretch(1)
        self.progress = ProgressBar(self)
        self.progress.setFixedWidth(320)
        self.progress.setTextVisible(False)
        foot.addWidget(self.progress)
        lay.addLayout(foot)

    def _make_area(self, parent, title, description, button_text=None):
        area = SmoothScrollArea(parent)
        area.setWidgetResizable(True)
        area.setStyleSheet('QScrollArea{background:transparent;border:none;}')
        host = QWidget()
        host.setStyleSheet('background:transparent;')
        box = QVBoxLayout(host)
        box.setContentsMargins(2, 2, 8, 2)
        box.setSpacing(8)

        empty = CardWidget(host)
        empty.setMinimumHeight(220)
        empty.setMaximumWidth(680)
        empty_lay = QVBoxLayout(empty)
        empty_lay.setContentsMargins(28, 24, 28, 24)
        empty_lay.addStretch(1)
        title_label = SubtitleLabel(title, empty)
        title_label.setAlignment(Qt.AlignCenter)
        empty_lay.addWidget(title_label)
        hint = CaptionLabel(description, empty)
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignCenter)
        empty_lay.addWidget(hint)
        button = None
        if button_text:
            button = PrimaryPushButton(button_text, empty)
            button.clicked.connect(lambda: self.app.switchTo(self.app.parse_page))
            empty_lay.addWidget(button, 0, Qt.AlignHCenter)
        empty_lay.addStretch(1)
        box.addWidget(empty, 0, Qt.AlignHCenter)
        box.addStretch(1)
        area.setWidget(host)
        return area, box, empty, title_label, button

    def _ordered(self, tasks):
        items = list(tasks)
        mode = self.sort_mode
        if mode == '名称':
            items.sort(key=lambda t: os.path.basename(t.get('save_path') or '').casefold())
        elif mode == '大小':
            items.sort(key=lambda t: float(t.get('size') or 0), reverse=True)
        elif mode == '进度':
            items.sort(key=lambda t: float(t.get('progress') or 0), reverse=True)
        elif mode == '状态':
            order = {'running': 0, 'wait': 1, 'pause': 2, 'fail': 3, 'done': 4, 'skip': 5}
            items.sort(key=lambda t: order.get(t.get('status'), 9))
        else:
            items.sort(key=lambda t: t.get('id') or 0)
        return items

    def set_sort(self, mode):
        choices = ('添加顺序', '名称', '大小', '进度', '状态')
        self.sort_mode = mode if mode in choices else '添加顺序'
        self.refresh(self.app.tasks)

    def _fill(self, tasks, box, rows, order_attr):
        desired = [t['id'] for t in tasks]
        old_order = getattr(self, order_attr)
        needs_layout = desired != old_order or any(tid not in rows for tid in desired)
        for index, t in enumerate(tasks):
            tid = t['id']
            row = rows.get(tid)
            if row is None:
                row = TaskRow(t, self.app, box.parentWidget())
                row.pauseClicked.connect(self.app.pause_task)
                row.retryClicked.connect(self.app.retry_task)
                row.deleteClicked.connect(self.remove_task)
                rows[tid] = row
            if needs_layout:
                box.removeWidget(row)
                box.insertWidget(index, row)
            row.update_task(t)
        for tid in list(rows.keys()):
            if tid not in desired:
                row = rows.pop(tid)
                box.removeWidget(row)
                row.deleteLater()
        if needs_layout:
            setattr(self, order_attr, desired)

    def refresh(self, tasks):
        ordered = self._ordered(tasks)
        run = [t for t in ordered if t.get('status') not in ('done', 'skip')]
        done = [t for t in ordered if t.get('status') in ('done', 'skip')]
        self._fill(run, self.run_box, self.run_rows, '_run_order')
        self._fill(done, self.done_box, self.done_rows, '_done_order')
        self.run_empty.setVisible(not run)
        self.done_empty.setVisible(not done)
        try:
            self.pivot.setItemText('running', '下载中 %d' % len(run))
            self.pivot.setItemText('done', '已完成 %d' % len(done))
        except Exception:
            pass
        counts = {
            'total': len(tasks),
            'running': sum(1 for t in tasks if t.get('status') == 'running'),
            'waiting': sum(1 for t in tasks if t.get('status') in ('wait', 'pause')),
            'failed': sum(1 for t in tasks if t.get('status') == 'fail'),
            'done': len(done),
        }
        for key, count in counts.items():
            self.metric_values[key].setText(str(count))
        self.btn_start.setEnabled(any(t.get('status') in ('wait', 'pause', 'fail')
                                      for t in tasks))
        self.btn_pause.setEnabled(any(t.get('status') in ('running', 'wait')
                                      for t in tasks))
        self.btn_clear.setEnabled(bool(done))
        self.count_label.setText('共 %d 个 · 完成 %d' % (len(tasks), len(done)))
        if tasks:
            avg = sum(t.get('progress') or 0 for t in tasks) / len(tasks)
            self.progress.setValue(int(avg * 100))
            running = sum(1 for t in tasks if t['status'] == 'running')
            self.foot_label.setText('运行 %d · 已完成 %d / %d' % (
                running, len(done), len(tasks)))
        else:
            self.progress.setValue(0)
            self.foot_label.setText('等待任务')


    def remove_task(self, tid):
        for t in list(self.app.tasks):
            if t['id'] == tid:
                if t['status'] == 'running':
                    ev = self.app.stop_flags.get(tid)
                    if ev:
                        ev.set()
                self.app.tasks.remove(t)
                break
        save_tasks(self.app.tasks)

    def clear_done(self):
        self.app.tasks = [t for t in self.app.tasks
                          if t.get('status') not in ('done', 'skip')]
        save_tasks(self.app.tasks)

    def open_dir(self):
        d = self.app.settings.get('download_dir') or '.'
        try:
            os.makedirs(d, exist_ok=True)
            os.startfile(d)
        except Exception as e:
            self.app.toast('打开目录失败：%s' % e, ok=False)


# ==========================================================================
# 收藏页卡片：QListView + QAbstractListModel + 自绘 delegate（虚拟化）
# ==========================================================================
# 参考 Bili23-Downloader 的收藏夹列表（EntryListView + PosterListItemDelegate）：
# 数据留在模型里，屏幕只绘制可见的几张卡片；翻页/切收藏夹用 model reset 换数据，
# 不再为每张卡建 5 个 QWidget、不再每次切换都销毁重建控件。

FAV_CARD_W = 232
FAV_CARD_H = 206
FAV_ITEM_W = 244
FAV_ITEM_H = 214
FAV_COVER_W = 216
FAV_COVER_H = 121


def fav_card_colors(dark, checked=False):
    """卡片配色（深/浅两套；测试断言对比度用同一来源）。"""
    if dark:
        return {
            'card': '#16273c' if checked else '#1b1f27',
            'border': '#58a6ff' if checked else '#00000000',
            'cover': '#11151d',
            'title': '#e6e9ee',
            'up': '#a8b3c2',
        }
    return {
        'card': '#e8f1fb' if checked else '#f5f6f8',
        'border': '#58a6ff' if checked else '#00000000',
        'cover': '#dfe3e8',
        'title': '#1b1f27',
        'up': '#5c6672',
    }


class FavListModel(QAbstractListModel):
    """收藏/稍后再看/历史 列表模型。封面与勾选状态都按行存。"""

    ItemRole = Qt.UserRole + 1
    CheckedRole = Qt.UserRole + 2

    def __init__(self, loader, parent=None):
        super().__init__(parent)
        self._loader = loader
        self._items = []
        self._checked = set()
        self._generation = 0
        self._pending = []          # [(key, url, size)] 等下一拍统一提交
        self._requested = set()     # 本代已提交过的 (url, w, h)
        self._flush_scheduled = False

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return len(self._items)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._items)):
            return None
        item = self._items[index.row()]
        if role == Qt.DisplayRole:
            return item.get('title') or ''
        if role == self.ItemRole:
            return item
        if role == self.CheckedRole:
            return index.row() in self._checked
        return None

    def items(self):
        return self._items

    def checked_set(self):
        return set(self._checked)

    def set_items(self, items):
        self.beginResetModel()
        self._items = list(items or [])
        self._checked = set()
        self._generation += 1
        self._pending = []
        self._requested = set()
        self.endResetModel()

    def clear(self):
        self.set_items([])

    def toggle(self, row):
        if not (0 <= row < len(self._items)):
            return False
        on = row not in self._checked
        self.set_checked(row, on)
        return on

    def set_checked(self, row, on):
        if not (0 <= row < len(self._items)):
            return
        if on:
            self._checked.add(row)
        else:
            self._checked.discard(row)
        idx = self.index(row)
        if idx.isValid():
            self.dataChanged.emit(idx, idx, [self.CheckedRole])

    def set_checked_set(self, rows):
        self._checked = set(r for r in rows if 0 <= r < len(self._items))
        if self._items:
            self.dataChanged.emit(self.index(0), self.index(len(self._items) - 1),
                                  [self.CheckedRole])

    # ---------- 封面 ----------

    def cover_pixmap(self, row, pixel_size):
        """绘制时调用：命中内存返回 QPixmap；否则登记请求（下一拍批量提交）。"""
        if not (0 <= row < len(self._items)):
            return None
        url = self._items[row].get('cover') or ''
        if not url:
            return None
        w, h = int(pixel_size[0]), int(pixel_size[1])
        pix = self._loader.lookup(url, w, h)
        if pix is not None:
            return pix
        if (url, w, h) not in self._requested:
            self._requested.add((url, w, h))
            self._pending.append(('F%d:%d' % (self._generation, row), url, (w, h)))
            self._schedule_flush()
        return None

    def _schedule_flush(self):
        if self._flush_scheduled:
            return
        self._flush_scheduled = True
        QTimer.singleShot(0, self._flush_covers)

    def _flush_covers(self):
        self._flush_scheduled = False
        reqs, self._pending = self._pending, []
        if reqs:
            self._loader.request_many(reqs)

    def on_cover_loaded(self, key):
        """loader.loaded 回到 UI 线程后调用：刷新对应行。"""
        if not key.startswith('F'):
            return
        try:
            gen_s, row_s = key[1:].split(':', 1)
            gen, row = int(gen_s), int(row_s)
        except ValueError:
            return
        if gen != self._generation or not (0 <= row < len(self._items)):
            return
        idx = self.index(row)
        if idx.isValid():
            self.dataChanged.emit(idx, idx, [Qt.DecorationRole])


class FavItemDelegate(QStyledItemDelegate):
    """收藏页卡片自绘（对应旧 VideoCard 的视觉：封面+时长角标+勾选圆标+标题+UP）。"""

    MARGIN = 6

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self._model = model
        self._fonts = {}

    def _font(self, px, bold=False):
        key = (px, bold)
        pair = self._fonts.get(key)
        if pair is None:
            f = QFont('Microsoft YaHei UI')
            f.setPixelSize(int(px))
            if bold:
                f.setWeight(QFont.DemiBold)
            pair = (f, QFontMetrics(f))
            self._fonts[key] = pair
        return pair

    def sizeHint(self, option, index):
        return QSize(FAV_ITEM_W, FAV_ITEM_H)

    def paint(self, painter, option, index):
        item = index.data(FavListModel.ItemRole)
        if not item:
            return
        checked = bool(index.data(FavListModel.CheckedRole))
        dark = isDarkTheme()
        col = fav_card_colors(dark, checked)
        painter.save()
        painter.setRenderHints(QPainter.Antialiasing |
                               QPainter.SmoothPixmapTransform)

        card = QRectF(option.rect).adjusted(self.MARGIN, self.MARGIN,
                                            -self.MARGIN, -self.MARGIN)
        # 卡片底 + 选中描边
        path = QPainterPath()
        path.addRoundedRect(card, 10, 10)
        painter.fillPath(path, QColor(col['card']))
        if checked:
            painter.setPen(QPen(QColor(col['border']), 2))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)

        # 封面（圆角裁剪；没加载好时画占位底色）
        cov = QRectF(card.left() + 8, card.top() + 8, FAV_COVER_W, FAV_COVER_H)
        device = painter.device()
        dpr = device.devicePixelRatioF() if device is not None else 1.0
        if not dpr or dpr <= 0:
            dpr = 1.0
        pw = max(1, int(round(FAV_COVER_W * dpr)))
        ph = max(1, int(round(FAV_COVER_H * dpr)))
        pix = self._model.cover_pixmap(index.row(), (pw, ph))
        cover_path = QPainterPath()
        cover_path.addRoundedRect(cov, 6, 6)
        painter.save()
        painter.setClipPath(cover_path)
        if pix is not None and not pix.isNull():
            pix.setDevicePixelRatio(pw / float(FAV_COVER_W))
            painter.drawPixmap(cov.toRect(), pix)
        else:
            painter.fillRect(cov, QColor(col['cover']))
        painter.restore()

        # 时长角标
        dur = fmt_duration(item.get('duration'))
        if dur and dur != '—':
            font, fm = self._font(11)
            painter.setFont(font)
            tw = fm.horizontalAdvance(dur) + 10
            badge = QRectF(cov.right() - tw - 6, cov.bottom() - 24, tw, 18)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, 180))
            painter.drawRoundedRect(badge, 4, 4)
            painter.setPen(QColor('#ffffff'))
            painter.drawText(badge, Qt.AlignCenter, dur)

        # 勾选圆标
        if checked:
            cr = QRectF(cov.left() + 6, cov.top() + 6, 22, 22)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor('#58a6ff'))
            painter.drawEllipse(cr)
            font, fm = self._font(14, bold=True)
            painter.setFont(font)
            painter.setPen(QColor('#0d1117'))
            painter.drawText(cr, Qt.AlignCenter, '✓')

        # 标题（两行）
        title = item.get('title') or ''
        if len(title) > 34:
            title = title[:34] + '…'
        font, fm = self._font(16)
        painter.setFont(font)
        painter.setPen(QColor(col['title']))
        t_rect = QRectF(card.left() + 8, cov.bottom() + 4, FAV_COVER_W, 38)
        painter.drawText(t_rect,
                         Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, title)

        # UP 主
        up = item.get('up') or ''
        if len(up) > 14:
            up = up[:14] + '…'
        font, fm = self._font(14)
        painter.setFont(font)
        painter.setPen(QColor(col['up']))
        u_rect = QRectF(card.left() + 8, cov.bottom() + 42, FAV_COVER_W, 20)
        painter.drawText(u_rect, Qt.AlignLeft | Qt.AlignVCenter,
                         fm.elidedText(up, Qt.ElideRight, int(u_rect.width())))
        painter.restore()


class FavListView(QListView):
    """收藏卡片流式网格：只绘制可见卡片，滚轮像素步长调小（参考 Bili23）。"""

    rowClicked = Signal(int)
    rowDoubleClicked = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListView.ListMode)
        self.setFlow(QListView.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListView.Adjust)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QListView.NoSelection)
        self.setEditTriggers(QListView.NoEditTriggers)
        self.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSpacing(0)
        self.setMouseTracking(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setStyleSheet('QListView{background:transparent;border:none;}')

    def updateGeometries(self):
        super().updateGeometries()
        # 按像素滚动 + UniformItemSizes 会把单步步长算成一整张卡片（214px），
        # 滚一格跳一大截；压到 35px 与 Bili23 一致，滚动顺滑。
        self.verticalScrollBar().setSingleStep(35)

    def _row_at(self, pos):
        idx = self.indexAt(pos)
        return idx.row() if idx.isValid() else -1

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            row = self._row_at(e.position().toPoint())
            if row >= 0:
                self.rowClicked.emit(row)
                e.accept()
                return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            row = self._row_at(e.position().toPoint())
            if row >= 0:
                self.rowDoubleClicked.emit(row)
                e.accept()
                return
        super().mouseDoubleClickEvent(e)


class FavPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.setObjectName('FavPage')
        self.cat = 'fav'
        self.folders = []
        self.collected = []
        self.side_items = []
        self.items = []
        self.checked = set()
        self.media_id = None
        self.page = 1
        self.hist_cursor = {}
        self.toview_count = 0
        self._fav_request_seq = 0
        self._collected_request_seq = 0
        self._page_cache = {}          # (media_id, cat, pn, kw, order) -> (ts, res)
        self._cache_lock = threading.Lock()
        self._folders_cache = None     # (ts, folders)
        self._prefetching = set()
        self._loaded_once = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 20, 28, 20)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.addWidget(TitleLabel('收藏', self))
        self.name_label = CaptionLabel('', self)
        self.name_label.setTextColor(QColor('#5c6672'), QColor('#8a93a3'))
        head.addSpacing(10)
        head.addWidget(self.name_label)
        head.addStretch(1)
        self.btn_refresh = PushButton('刷新', self)
        self.btn_refresh.clicked.connect(lambda: self.load_folders(force=True))
        head.addWidget(self.btn_refresh)
        lay.addLayout(head)

        self.seg = SegmentedWidget(self)
        self.seg.addItem('fav', '收藏夹', onClick=lambda: self.switch_cat('fav'))
        self.seg.addItem('collected', '订阅合集', onClick=lambda: self.switch_cat('collected'))
        self.seg.addItem('toview', '稍后再看', onClick=lambda: self.switch_cat('toview'))
        self.seg.addItem('history', '历史记录', onClick=lambda: self.switch_cat('history'))
        self.seg.setCurrentItem('fav')
        lay.addWidget(self.seg)

        body = QHBoxLayout()
        body.setSpacing(10)

        self.side = ListWidget(self)
        self.side.setFixedWidth(252)
        self.side.setIconSize(QSize(44, 44))
        self.side.itemClicked.connect(self.on_side_click)
        body.addWidget(self.side)

        right = QVBoxLayout()
        right.setSpacing(8)
        # 卡片网格改成 QListView 虚拟化列表（参考 Bili23）：只绘制可见卡片，
        # 切收藏夹/翻页用 model reset，不再逐张建/删 QWidget。
        self.model = FavListModel(self.app.loader, self)
        self.list_view = FavListView(self)
        self.list_view.setModel(self.model)
        self.delegate = FavItemDelegate(self.model, self.list_view)
        self.list_view.setItemDelegate(self.delegate)
        self.list_view.rowClicked.connect(self._on_card_click)
        self.list_view.rowDoubleClicked.connect(self._on_card_double)
        self.scroll = self.list_view      # 兼容旧属性名（滚动词条/外部引用）
        right.addWidget(self.list_view, 1)

        bottom = QHBoxLayout()
        self.btn_prev = PushButton('上一页', self)
        self.btn_prev.clicked.connect(self.prev_page)
        bottom.addWidget(self.btn_prev)
        self.btn_next = PushButton('下一页', self)
        self.btn_next.clicked.connect(self.next_page)
        bottom.addWidget(self.btn_next)
        self.page_label = CaptionLabel('第 1 页', self)
        self.page_label.setTextColor(QColor('#8a93a3'), QColor('#8a93a3'))
        bottom.addSpacing(8)
        bottom.addWidget(self.page_label)
        self.count_label = CaptionLabel('', self)
        self.count_label.setTextColor(QColor('#58a6ff'), QColor('#58a6ff'))
        bottom.addSpacing(10)
        bottom.addWidget(self.count_label)
        bottom.addStretch(1)
        self.order_box = ComboBox(self)
        self.order_box.addItems(list(FAV_ORDER.keys()))
        self.order_box.setFixedWidth(130)
        self.order_box.currentTextChanged.connect(lambda v: self.load_page(1))
        bottom.addWidget(self.order_box)
        self.search_edit = LineEdit(self)
        self.search_edit.setPlaceholderText('搜索这个收藏夹')
        self.search_edit.setFixedWidth(170)
        self.search_edit.returnPressed.connect(lambda: self.load_page(1))
        bottom.addWidget(self.search_edit)
        self.btn_all = PushButton('全选', self)
        self.btn_all.clicked.connect(self.check_all)
        bottom.addWidget(self.btn_all)
        self.btn_inv = PushButton('反选', self)
        self.btn_inv.clicked.connect(self.invert)
        bottom.addWidget(self.btn_inv)
        self.btn_add = PushButton('加入下载', self)
        self.btn_add.clicked.connect(lambda: self.enqueue(False))
        bottom.addWidget(self.btn_add)
        self.btn_now = PrimaryPushButton('立即下载', self)
        self.btn_now.clicked.connect(lambda: self.enqueue(True))
        bottom.addWidget(self.btn_now)
        right.addLayout(bottom)
        body.addLayout(right, 1)
        lay.addLayout(body, 1)

        BUS.fav_folders.connect(self.on_folders)
        BUS.collected.connect(self.on_collected)
        BUS.fav_items.connect(self.on_items)
        BUS.toview.connect(self.on_toview)
        BUS.history.connect(self.on_history)

    # ---------- 数据 ----------

    def showEvent(self, e):
        """首次进入收藏页才加载（避免启动时发无关请求）。"""
        super().showEvent(e)
        self.ensure_loaded()

    def ensure_loaded(self):
        """登录后首次进入收藏页：拉文件夹并选中第一个收藏夹。"""
        if not self.app.logged_nav or self._loaded_once:
            return
        self._loaded_once = True
        if self.cat == 'fav':
            if self.folders:
                self.build_side()
                self.select_side(0)
            else:
                self.load_folders()

    def load_folders(self, force=False):
        if not self.app.logged_nav:
            self.app.toast('收藏夹需要登录：右上角「登录」扫码', ok=False)
            return
        if force:
            with self._cache_lock:
                self._page_cache.clear()
            self._folders_cache = None
        cached = self._folders_cache
        if cached and time.time() - cached[0] < FAV_CACHE_TTL:
            self.on_folders(cached[1])
            return
        self.app.toast('正在加载收藏夹…')
        threading.Thread(target=self._folders_worker, daemon=True).start()

    def _folders_worker(self):
        try:
            folders = self.app.client.get_fav_folders()
            self._folders_cache = (time.time(), folders)
            BUS.fav_folders.emit(folders)
        except Exception as e:
            self.app.toast('收藏夹加载失败：%s' % e, ok=False)

    def on_folders(self, folders):
        self.folders = folders
        self._loaded_once = True
        if not folders:
            self.app.toast('这个账号还没有收藏夹', ok=False)
            return
        if self.cat == 'fav':
            self.build_side()
            self.select_side(0)
        # 不在进入收藏夹时预取订阅合集和 12 个收藏夹封面。
        # 这些请求与当前页面无关，会拖慢首屏，还可能把风控额度消耗在无用数据上。

    def _folder_covers_worker(self, folders):
        """取前 12 个收藏夹的首个视频封面当缩略图"""
        for f in folders[:12]:
            try:
                res = self.app.client.get_fav_items(f['id'], pn=1, ps=1)
                items = res.get('items') or []
                if items and items[0].get('cover'):
                    self.app.loader.request('FD%d' % f['id'], items[0]['cover'],
                                            size=(88, 88), priority=2)
            except Exception as e:
                diag_exc('载入收藏夹封面', e)
            time.sleep(0.25)

    def set_folder_cover(self, key, pix):
        try:
            mid = int(key[2:])
        except Exception:
            return
        for i, f in enumerate(self.side_items):
            if f.get('id') == mid and i < self.side.count():
                self.side.item(i).setIcon(QIcon(pix))

    def _collected_worker(self):
        try:
            res = self.app.client.get_collected_favs(ps=50)
            BUS.collected.emit(res)
        except Exception as e:
            diag_exc('载入合集封面', e)

    def on_collected(self, res):
        previous_id = self.media_id
        self.collected = res.get('items') or []
        if self.cat == 'collected':
            self.build_side()
            # 第一次进入时选第一项；刷新时保留原合集，避免跳回第一项。
            target = next((i for i, item in enumerate(self.side_items)
                           if item.get('id') == previous_id), 0)
            if self.collected:
                self.select_side(target)

    def switch_cat(self, cat):
        self.cat = cat
        self._fav_request_seq += 1
        self.items = []
        self.checked = set()
        self._clear_grid()
        self.page = 1
        self.hist_cursor = {}
        self.build_side()
        if cat == 'fav':
            if self.folders:
                self.select_side(0)
            else:
                self.load_folders()
        elif cat == 'collected':
            if self.collected:
                self.select_side(0)
            else:
                threading.Thread(target=self._collected_worker, daemon=True).start()
        elif cat == 'toview':
            threading.Thread(target=self._toview_worker, daemon=True).start()
        elif cat == 'history':
            threading.Thread(target=self._history_worker, args=(None,),
                             daemon=True).start()

    def build_side(self):
        self.side.clear()
        self.side_items = []
        if self.cat == 'fav':
            self.side_items = list(self.folders)
        elif self.cat == 'collected':
            self.side_items = list(self.collected)
        for i, f in enumerate(self.side_items):
            item = QListWidgetItem('%s · %d' % (f.get('title') or '',
                                                f.get('count') or 0))
            item.setSizeHint(QSize(230, 52))
            self.side.addItem(item)
        self.apply_side_theme()

    def apply_side_theme(self):
        color = QColor('#e6e9ee' if isDarkTheme() else '#1b1f27')
        for row in range(self.side.count()):
            self.side.item(row).setForeground(color)

    def on_side_click(self, item):
        idx = self.side.row(item)
        self.select_side(idx)

    def select_side(self, idx):
        if not (0 <= idx < len(self.side_items)):
            return
        f = self.side_items[idx]
        self.media_id = f.get('id')
        self.name_label.setText('%s · %d 个视频' % (f.get('title') or '',
                                                  f.get('count') or 0))
        self.side.setCurrentRow(idx)
        self.load_page(1)

    @staticmethod
    def _page_key(media_id, category, pn, kw, order):
        return (media_id, category, int(pn), kw or '', order or 'mtime')

    def _remember_page(self, key, res):
        with self._cache_lock:
            self._page_cache[key] = (time.time(), res)
            while len(self._page_cache) > FAV_CACHE_MAX:
                oldest = min(self._page_cache,
                             key=lambda k: self._page_cache[k][0])
                self._page_cache.pop(oldest, None)

    def _cached_page(self, key):
        with self._cache_lock:
            item = self._page_cache.get(key)
        if item and time.time() - item[0] < FAV_CACHE_TTL:
            return item[1]
        return None

    def load_page(self, pn):
        if self.cat not in ('fav', 'collected') or not self.media_id:
            return
        pn = max(1, int(pn))
        kw = self.search_edit.text().strip()
        order = FAV_ORDER.get(self.order_box.currentText(), 'mtime')
        self.page = pn
        self._fav_request_seq += 1
        request_seq = self._fav_request_seq
        media_id = self.media_id
        category = self.cat
        self.page_label.setText('第 %d 页 · 加载中…' % pn)
        self._clear_grid()
        self.items = []
        self.checked.clear()
        self._update_count()
        cached = self._cached_page(self._page_key(media_id, category, pn, kw, order))
        if cached is not None:
            # 短时缓存命中：不重发请求、不闪「加载中」，直接上屏
            res = dict(cached)
            res['_media_id'] = media_id
            res['_category'] = category
            res['_request_seq'] = request_seq
            self.on_items(res, pn)
            return
        threading.Thread(target=self._items_worker,
                         args=(media_id, category, pn, kw, order, request_seq),
                         daemon=True).start()

    def _items_worker(self, media_id, category, pn, kw, order, request_seq):
        try:
            key = self._page_key(media_id, category, pn, kw, order)
            res = self.app.client.get_fav_items(media_id, pn=pn, ps=FAV_PAGE_SIZE,
                                                keyword=kw, order=order)
            if res.get('items'):
                self._remember_page(key, res)
            res = dict(res)
            res['_media_id'] = media_id
            res['_category'] = category
            res['_request_seq'] = request_seq
            BUS.fav_items.emit(res, pn)
        except Exception as e:
            BUS.status.emit('内容加载失败：%s' % e)

    def _prefetch_next(self, media_id, category, pn, kw, order):
        """后台预取下一页，放到缓存里；只有翻页时缓存命中才真正受益。"""
        nxt = int(pn) + 1
        key = self._page_key(media_id, category, nxt, kw, order)
        if key in self._prefetching or self._cached_page(key) is not None:
            return
        self._prefetching.add(key)

        def work():
            try:
                res = self.app.client.get_fav_items(media_id, pn=nxt,
                                                    ps=FAV_PAGE_SIZE,
                                                    keyword=kw, order=order)
                if res.get('items'):
                    self._remember_page(key, res)
            except Exception as e:
                diag_exc('预取下一页收藏', e)
            finally:
                self._prefetching.discard(key)
        threading.Thread(target=work, daemon=True).start()

    def _toview_worker(self):
        try:
            items = self.app.client.get_toview()
            BUS.toview.emit(items)
        except Exception as e:
            self.app.toast('稍后再看加载失败：%s' % e, ok=False)

    def _history_worker(self, cursor):
        try:
            res = self.app.client.get_history(cursor)
            BUS.history.emit(res, bool(cursor))
        except Exception as e:
            self.app.toast('历史记录加载失败：%s' % e, ok=False)

    def on_items(self, res, page):
        if res.get('_request_seq') is not None:
            if (res.get('_request_seq') != self._fav_request_seq or
                    res.get('_media_id') != self.media_id or
                    res.get('_category') != self.cat):
                return
        self.items = res.get('items') or []
        self.checked = set()
        self.render('第 %d 页 · 共 %d 个' % (page, res.get('total') or 0))
        if (res.get('has_more') and self.cat in ('fav', 'collected')
                and self.media_id):
            kw = self.search_edit.text().strip()
            order = FAV_ORDER.get(self.order_box.currentText(), 'mtime')
            self._prefetch_next(self.media_id, self.cat, page, kw, order)

    def on_toview(self, items):
        self.toview_count = len(items)
        self.items = items
        self.checked = set()
        self.render('稍后再看 · 共 %d 个' % len(items))

    def on_history(self, res, append):
        items = res.get('items') or []
        self.hist_cursor = res.get('cursor') or {}
        if append:
            self.items += items
        else:
            self.items = items
            self.checked = set()
        self.render('历史记录 · 已加载 %d 条' % len(self.items))

    # ---------- 卡片网格 ----------

    def _clear_grid(self):
        """清空卡片网格：模型 reset（虚拟列表里旧卡片自然全部消失）。

        v1.3.1 之前是 FlowLayout 里逐张 takeAt 摘 widget；现在没有逐张卡片控件，
        一次 reset 就清干净，且不会再出现旧收藏夹卡片残留。
        """
        self.model.clear()

    def apply_theme(self):
        """主题切换：侧栏文字 + 卡片重绘（委托按当前主题取色）。"""
        self.apply_side_theme()
        try:
            self.list_view.viewport().update()
        except Exception:
            pass

    def render(self, page_text):
        self.items = list(self.items or [])
        self.model.set_items(self.items)
        self.checked = {i for i in self.checked
                        if 0 <= i < len(self.items)}
        if self.checked:
            self.model.set_checked_set(self.checked)
        self.page_label.setText(page_text)
        self._update_count()

    def _update_count(self):
        self.count_label.setText('已选 %d 个' % len(self.checked))

    def _on_card_click(self, idx):
        if not (0 <= idx < len(self.items)):
            return
        on = self.model.toggle(idx)
        if on:
            self.checked.add(idx)
        else:
            self.checked.discard(idx)
        self._update_count()

    def _on_card_toggle(self, idx, checked):
        """兼容旧调用：按给定勾选态设置某张卡。"""
        if not (0 <= idx < len(self.items)):
            return
        if checked:
            self.checked.add(idx)
        else:
            self.checked.discard(idx)
        self.model.set_checked(idx, bool(checked))
        self._update_count()

    def _on_card_double(self, idx):
        if not (0 <= idx < len(self.items)):
            return
        self.checked = {idx}
        self._apply_checked()
        self.enqueue(True)

    def _apply_checked(self):
        self.model.set_checked_set(self.checked)
        self.checked = self.model.checked_set()
        self._update_count()

    def check_all(self):
        self.checked = set(range(len(self.items)))
        self._apply_checked()

    def invert(self):
        self.checked = set(range(len(self.items))) - self.checked
        self._apply_checked()

    def prev_page(self):
        if self.cat == 'history':
            self.app.toast('历史记录只能往后翻', ok=False)
            return
        if self.cat == 'toview':
            self.app.toast('稍后再看已全部列出')
            return
        self.load_page(max(1, self.page - 1))

    def next_page(self):
        if self.cat == 'history':
            threading.Thread(target=self._history_worker, args=(self.hist_cursor,),
                             daemon=True).start()
        elif self.cat == 'toview':
            self.app.toast('稍后再看已全部列出')
        else:
            self.load_page(self.page + 1)

    def enqueue(self, start_now):
        picked = [self.items[i] for i in sorted(self.checked)
                  if 0 <= i < len(self.items)]
        if not picked:
            self.app.toast('没有勾选任何视频', ok=False)
            return
        items = []
        for i, it in enumerate(picked):
            items.append({
                'kind': 'video', 'bvid': it.get('bvid'), 'cid': None,
                'title': it.get('title') or '', 'duration': it.get('duration') or 0,
                'index': i + 1, 'up': it.get('up') or '',
                'up_id': it.get('up_id') or 0,
                'pubdate': it.get('pubdate') or 0,
                'cover': it.get('cover') or '',
            })
        self.app.add_tasks(items, start_now)
        if not start_now:
            self.app.switchTo(self.app.dl_page)

    # ---------- 登录 ----------

    def open_login(self):
        LoginDialog(self.app, self).exec()


# ==========================================================================
# 登录对话框
# ==========================================================================

class LoginDialog(QDialog):
    # 后台线程不能直接动控件（Qt 只允许主线程），统一用信号排队回主线程
    _tip_sig = Signal(str)
    _qr_sig = Signal(QImage)
    _login_success_sig = Signal(dict)

    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.setWindowTitle('扫码登录')
        self.setFixedSize(380, 470)
        self.alive = True
        self._tip_sig.connect(self._on_tip)
        self._qr_sig.connect(self._on_qr)
        self._login_success_sig.connect(self._on_login_success)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(10)
        title = SubtitleLabel('用手机 B 站 App 扫码', self)
        title.setAlignment(Qt.AlignCenter)
        lay.addWidget(title)
        self.qr_label = QLabel(self)
        self.qr_label.setFixedSize(280, 280)
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setStyleSheet('background:#ffffff;border-radius:10px;')
        lay.addWidget(self.qr_label, 0, Qt.AlignHCenter)
        self.tip = CaptionLabel('正在获取二维码…', self)
        self.tip.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.tip)
        lay.addStretch(1)
        btn = PushButton('关闭', self)
        btn.clicked.connect(self.close)
        lay.addWidget(btn, 0, Qt.AlignHCenter)
        threading.Thread(target=self.start, daemon=True).start()

    def _on_tip(self, text):
        try:
            self.tip.setText(text)
        except RuntimeError:
            pass   # 对话框已关闭

    def _on_login_success(self, nav):
        # 登录结果和关闭动作都在 GUI 线程执行，扫码窗口自动收起。
        BUS.login.emit(nav)
        self._tip_sig.emit('登录成功')
        self.accept()

    def _on_qr(self, img):
        try:
            pix = QPixmap.fromImage(img)
            if not pix.isNull():
                self.qr_label.setPixmap(pix.scaled(260, 260, Qt.KeepAspectRatio,
                                                   Qt.SmoothTransformation))
        except RuntimeError:
            pass

    def start(self):
        try:
            url, key = self.app.client.fetch_qr()
        except Exception as e:
            self._tip_sig.emit('获取二维码失败：%s' % e)
            return
        if not qr_std:
            self._tip_sig.emit('缺少 qr_std 模块')
            return
        try:
            qr_std.qr_png(url, QR_TMP, scale=8, border=2)
            self._qr_sig.emit(QImage(QR_TMP))
            self._tip_sig.emit('请用手机 B 站扫码')
        except Exception as e:
            self._tip_sig.emit('二维码渲染失败：%s' % e)
            return
        tries = 0
        while self.alive and tries < 180:
            tries += 1
            try:
                st, msg = self.app.client.poll_qr(key)
            except Exception:
                time.sleep(3)
                continue
            self._tip_sig.emit(msg)
            if st == 'confirmed':
                nav = self.app.client.get_nav()
                if nav:
                    self._login_success_sig.emit(nav)
                break
            if st == 'expired':
                self._tip_sig.emit('二维码失效，关闭后重试')
                break
            time.sleep(2)

    def closeEvent(self, e):
        self.alive = False
        super().closeEvent(e)


class ComboRow(SettingCard):
    """带下拉的设置行（SettingCard + ComboBox，值用 .comboBox 取）"""

    def __init__(self, icon, title, content, values, current=None, parent=None):
        super().__init__(icon, title, content, parent)
        self.comboBox = ComboBox(self)
        self.comboBox.addItems(values)
        if current in values:
            self.comboBox.setCurrentText(current)
        self.comboBox.setFixedWidth(160)
        self.hBoxLayout.addWidget(self.comboBox, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(16)


# ==========================================================================
# 设置页
# ==========================================================================

class SettingsPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.setObjectName('SettingsPage')
        s = app.settings
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 20, 28, 16)
        outer.setSpacing(10)
        outer.addWidget(TitleLabel('设置', self))

        self.section_keys = ('appearance', 'download', 'media', 'behavior')
        labels = ('外观', '下载', '文件与媒体', '行为与账号')
        self.pivot = Pivot(self)
        self.stack = QStackedWidget(self)
        self.section_pages = {}
        self._section_layouts = {}
        self._section_bodies = {}
        for key in self.section_keys:
            scroll = SmoothScrollArea(self.stack)
            scroll.setWidgetResizable(True)
            scroll.setStyleSheet('QScrollArea{background:transparent;border:none;}')
            body = QWidget(scroll)
            body.setStyleSheet('background:transparent;')
            layout = QVBoxLayout(body)
            layout.setContentsMargins(0, 0, 8, 0)
            layout.setSpacing(18)
            scroll.setWidget(body)
            self.stack.addWidget(scroll)
            self.section_pages[key] = scroll
            self._section_bodies[key] = body
            self._section_layouts[key] = layout
        for key, label in zip(self.section_keys, labels):
            self.pivot.addItem(key, label)
        self.pivot.currentItemChanged.connect(self._on_section_changed)
        self.pivot.setCurrentItem('appearance')
        outer.addWidget(self.pivot)
        outer.addWidget(self.stack, 1)

        # 外观
        bl = self._section_layouts['appearance']
        body = self._section_bodies['appearance']
        g0 = SettingCardGroup('外观', body)
        self.cb_theme = self._combo_card(
            g0, '主题', '深色 / 浅色 / 跟随系统，切换后立即生效',
            ['深色', '浅色', '跟随系统'], s.get('theme', '深色'))
        try:
            _cur_scale = int(float(s.get('ui_scale') or '1.0') * 100)
        except Exception:
            _cur_scale = 100
        self.cb_scale = self._combo_card(
            g0, '界面缩放', '整体等比放大，重启软件后生效（4K 屏建议 130%~150%）',
            ['100%', '115%', '130%', '150%', '175%'], '%d%%' % _cur_scale)
        bl.addWidget(g0)

        # 下载参数
        bl = self._section_layouts['download']
        body = self._section_bodies['download']
        g1 = SettingCardGroup('下载参数', body)
        self.card_dir = PushSettingCard(
            '选择文件夹', FluentIcon.FOLDER, '下载路径',
            s.get('download_dir') or '', g1)
        self.card_dir.clicked.connect(self.choose_dir)
        g1.addSettingCard(self.card_dir)
        self.cb_threads = self._combo_card(g1, '线程', '单个任务的分块下载线程数',
                                           ['2', '4', '6', '8', '12', '16'],
                                           str(s.get('threads', 8)))
        self.cb_parallel = self._combo_card(g1, '同时任务数', '几个任务同时下载（建议 2）',
                                            ['1', '2', '3', '4'],
                                            str(s.get('parallel', 2)))
        self.cb_rate = self._combo_card(g1, '限速', '全局下载限速', RATE_CHOICES,
                                        s.get('rate_limit', '不限'))
        self.cb_q = self._combo_card(g1, '画质', '默认下载画质（解析页可临时改）',
                                     QUALITY_CHOICES, s.get('quality'))
        self.cb_c = self._combo_card(g1, '编码', 'AVC 兼容性好，HEVC 体积小',
                                     CODEC_CHOICES, s.get('codec'))
        self.cb_a = self._combo_card(g1, '音质', '默认音轨', AUDIO_CHOICES,
                                     s.get('audio'))
        self.cb_k = self._combo_card(g1, '封装格式', '输出容器', CONTAINER_CHOICES,
                                     s.get('container'))
        self.cb_dup = self._combo_card(g1, '同名文件', '目标已存在时怎么处理',
                                       DUP_CHOICES, s.get('dup_action', '跳过'))
        bl.addWidget(g1)

        # 文件与附属媒体
        bl = self._section_layouts['media']
        body = self._section_bodies['media']
        g2 = SettingCardGroup('下载内容', body)
        self.sw_video = SwitchSettingCard(FluentIcon.VIDEO, '下载视频流',
                                          '关闭后只保留音频', parent=g2)
        self.sw_audio = SwitchSettingCard(FluentIcon.MUSIC, '下载音轨', '', parent=g2)
        self.sw_cover = SwitchSettingCard(FluentIcon.PHOTO, '保存封面', '', parent=g2)
        self.sw_dm = SwitchSettingCard(FluentIcon.CHAT, '保存弹幕 XML', '', parent=g2)
        self.sw_sub = SwitchSettingCard(FluentIcon.FONT, '保存字幕 SRT', '', parent=g2)
        self.sw_video.setChecked(bool(s.get('with_video', True)))
        self.sw_audio.setChecked(bool(s.get('with_audio', True)))
        self.sw_cover.setChecked(bool(s.get('with_cover', True)))
        self.sw_dm.setChecked(bool(s.get('with_danmaku', True)))
        self.sw_sub.setChecked(bool(s.get('with_subtitle', False)))
        for card in (self.sw_video, self.sw_audio, self.sw_cover, self.sw_dm,
                     self.sw_sub):
            g2.addSettingCard(card)
        bl.addWidget(g2)

        g3 = SettingCardGroup('命名与目录', body)
        self.card_tpl = SettingCard(
            FluentIcon.EDIT, '文件名模板',
            '{date} 投稿日期；{title} 标题；{up} 作者', g3)
        self.le_tpl = LineEdit(self.card_tpl)
        self.le_tpl.setText(s.get('name_tpl') or '{date} {title}')
        self.le_tpl.setFixedWidth(280)
        self.card_tpl.hBoxLayout.addWidget(self.le_tpl, 0, Qt.AlignRight)
        self.card_tpl.hBoxLayout.addSpacing(16)
        g3.addSettingCard(self.card_tpl)
        self.card_dtpl = SettingCard(
            FluentIcon.FOLDER_ADD, '分类目录模板',
            '默认 {up}_{uid} = UP 主名_UID；留空 = 平铺', g3)
        self.le_dtpl = LineEdit(self.card_dtpl)
        self.le_dtpl.setText(s.get('dir_tpl') or '')
        self.le_dtpl.setFixedWidth(280)
        self.card_dtpl.hBoxLayout.addWidget(self.le_dtpl, 0, Qt.AlignRight)
        self.card_dtpl.hBoxLayout.addSpacing(16)
        g3.addSettingCard(self.card_dtpl)
        bl.addWidget(g3)

        # 行为与账号
        bl = self._section_layouts['behavior']
        body = self._section_bodies['behavior']
        g4 = SettingCardGroup('操作习惯', body)
        self.cb_auto = self._combo_card(
            g4, '解析后自动选择', '投稿、番剧、收藏夹和空间列表统一使用',
            AUTO_SELECT_CHOICES, s.get('auto_select', '只选当前视频'))
        self.sw_clip = SwitchSettingCard(FluentIcon.COPY, '剪贴板监控',
                                         '复制 B 站链接自动解析', parent=g4)
        self.sw_clip.setChecked(bool(s.get('clip_monitor')))
        self.sw_notify = SwitchSettingCard(FluentIcon.RINGER, '完成通知', '', parent=g4)
        self.sw_notify.setChecked(bool(s.get('notify', True)))
        self.sw_open = SwitchSettingCard(FluentIcon.FOLDER, '完成后打开目录', '', parent=g4)
        self.sw_open.setChecked(bool(s.get('open_after')))
        self.sw_geo = SwitchSettingCard(FluentIcon.FIT_PAGE, '记住窗口位置和大小', '', parent=g4)
        self.sw_geo.setChecked(bool(s.get('remember_window', True)))
        for card in (self.sw_clip, self.sw_notify, self.sw_open, self.sw_geo):
            g4.addSettingCard(card)
        bl.addWidget(g4)

        g5 = SettingCardGroup('账号', body)
        self.card_acc = SettingCard(FluentIcon.PEOPLE, '当前账号', '未登录', g5)
        self.btn_acc = PushButton('扫码登录', self.card_acc)
        self.btn_acc.clicked.connect(lambda: self.app.fav_page.open_login())
        self.card_acc.hBoxLayout.addWidget(self.btn_acc, 0, Qt.AlignRight)
        self.card_acc.hBoxLayout.addSpacing(16)
        g5.addSettingCard(self.card_acc)
        self.card_logout = PushSettingCard(
            '退出登录', FluentIcon.CANCEL, '退出登录', '清空本地 Cookie', g5)
        self.card_logout.clicked.connect(self.logout)
        g5.addSettingCard(self.card_logout)
        bl.addWidget(g5)

        for layout in self._section_layouts.values():
            layout.addStretch(1)

        btn_row = QHBoxLayout()
        btn_save = PrimaryPushButton('保存设置', self)
        btn_save.clicked.connect(self.save)
        btn_row.addWidget(btn_save)
        btn_data = PushButton('打开数据目录', self)
        btn_data.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(DATA_DIR)))
        btn_row.addWidget(btn_data)
        btn_row.addStretch(1)
        self.save_tip = CaptionLabel('', self)
        self.save_tip.setTextColor(QColor('#51cf66'), QColor('#51cf66'))
        btn_row.addWidget(self.save_tip)
        outer.addLayout(btn_row)

    def _on_section_changed(self, key):
        if key in self.section_keys:
            self.stack.setCurrentIndex(self.section_keys.index(key))

    def select_section(self, key):
        if key in self.section_keys:
            self.pivot.setCurrentItem(key)
            self.stack.setCurrentIndex(self.section_keys.index(key))

    def _combo_card(self, group, title, content, values, current):
        card = ComboRow(FluentIcon.SETTING, title, content, values, current, group)
        group.addSettingCard(card)
        return card

    def choose_dir(self):
        d = QFileDialog.getExistingDirectory(self, '选择下载目录',
                                             self.app.settings.get('download_dir') or '')
        if d:
            self.app.settings['download_dir'] = d
            self.card_dir.setContent(d)

    def logout(self):
        try:
            self.app.client.cj.clear()
        except Exception:
            pass
        try:
            if os.path.exists(COOKIES_PATH):
                os.remove(COOKIES_PATH)
        except Exception as e:
            diag_exc('logout:删除文件', e)
        try:
            archive_cookies = str(self.app.archive_page.service.paths.cookies)
            if os.path.exists(archive_cookies):
                os.remove(archive_cookies)
        except Exception as e:
            diag_exc('logout:删除追更 cookie', e)
        self.app.logged_nav = None
        self.app.parse_page.login_label.setText('未登录')
        self.app.parse_page.btn_login.setText('登录')
        self.card_acc.setContent('未登录')
        self.app.toast('已退出登录')

    def save(self):
        s = self.app.settings
        s['download_dir'] = self.app.settings.get('download_dir')
        s['name_tpl'] = self.le_tpl.text().strip() or '{date} {title}'
        s['dir_tpl'] = self.le_dtpl.text().strip()
        s['threads'] = int(self.cb_threads.comboBox.currentText() or 8)
        s['parallel'] = int(self.cb_parallel.comboBox.currentText() or 2)
        s['rate_limit'] = self.cb_rate.comboBox.currentText()
        s['quality'] = self.cb_q.comboBox.currentText()
        s['codec'] = self.cb_c.comboBox.currentText()
        s['audio'] = self.cb_a.comboBox.currentText()
        s['container'] = self.cb_k.comboBox.currentText()
        s['dup_action'] = self.cb_dup.comboBox.currentText()
        s['auto_select'] = self.cb_auto.comboBox.currentText()
        s['with_video'] = self.sw_video.isChecked()
        s['with_audio'] = self.sw_audio.isChecked()
        s['with_cover'] = self.sw_cover.isChecked()
        s['with_danmaku'] = self.sw_dm.isChecked()
        s['with_subtitle'] = self.sw_sub.isChecked()
        s['clip_monitor'] = self.sw_clip.isChecked()
        s['notify'] = self.sw_notify.isChecked()
        s['open_after'] = self.sw_open.isChecked()
        s['remember_window'] = self.sw_geo.isChecked()
        theme_name = self.cb_theme.comboBox.currentText()
        s['theme'] = theme_name
        try:
            sc = self.cb_scale.comboBox.currentText().replace('%', '')
            s['ui_scale'] = str(int(sc) / 100.0)
        except Exception:
            s['ui_scale'] = '1.0'
        save_settings(s)
        _map = {'深色': Theme.DARK, '浅色': Theme.LIGHT, '跟随系统': Theme.AUTO}
        try:
            setTheme(_map.get(theme_name, Theme.DARK))
        except Exception:
            pass
        try:
            self.app.limiter.rate = RATE_BYTES.get(s['rate_limit'], 0)
        except Exception:
            pass
        # 同步解析页
        p = self.app.parse_page
        p.cb_q.setCurrentText(s['quality'])
        p.cb_c.setCurrentText(s['codec'])
        p.cb_a.setCurrentText(s['audio'])
        p.cb_k.setCurrentText(s['container'])
        p.ck_video.setChecked(s['with_video'])
        p.ck_audio.setChecked(s['with_audio'])
        p.ck_cover.setChecked(s['with_cover'])
        p.ck_dm.setChecked(s['with_danmaku'])
        p.ck_sub.setChecked(s['with_subtitle'])
        self.save_tip.setText('已保存')
        QTimer.singleShot(1800, lambda: self.save_tip.setText(''))


# ==========================================================================
# 关于页
# ==========================================================================

class AboutPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.setObjectName('AboutPage')
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 20, 28, 20)
        lay.setSpacing(10)
        lay.addWidget(TitleLabel('关于', self))
        card = CardWidget(self)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(24, 20, 24, 20)
        cl.setSpacing(8)
        cl.addWidget(SubtitleLabel('冰魄魄方舟（Bingpopo Ark）  v%s' % APP_VERSION, card))
        cl.addWidget(CaptionLabel(
            'B 站视频下载助手 · Fluent 版 · PySide6 + qfluentwidgets', card))
        creator = PushButton('打开创作者主页：冰魄暗魂 / ShadowFrost', card)
        creator.setToolTip('打开 B 站创作者主页')
        creator.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl(APP_AUTHOR_URL)))
        cl.addWidget(creator, 0, Qt.AlignLeft)
        repo = PushButton('打开 GitHub 仓库：bingpoanhun/bingpopo', card)
        repo.setToolTip('下载器 + 追更归档器同一仓库')
        repo.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(APP_GITHUB)))
        cl.addWidget(repo, 0, Qt.AlignLeft)
        lines = [
            '解析：BV 号 / av 号 / 视频链接 / b23.tv 短链 / 分P / 番剧 ep·ss',
            '画质：8K、杜比视界、HDR、4K、1080P60、1080P+、1080P、720P60…',
            '编码：AVC / HEVC / AV1 任选；音质：64K/132K/192K/杜比/Hi-Res',
            '下载：多线程分块 + 断点续传 + 暂停继续 + 多任务并行 + 全局限速',
            '收藏：收藏夹 / 订阅合集 / 稍后再看 / 历史记录，封面卡片列表',
            '追更：粘贴 UP 主空间 / 收藏夹链接，自动追更下载并留底已消失条目',
            '附属：封面原图、弹幕 XML、字幕 SRT；ffmpeg 无损合并 MP4/MKV',
            '命名：{title} {up} {bvid} {p} {qn} {date}，支持分类目录',
        ]
        for t in lines:
            lb = BodyLabel('· ' + t, card)
            cl.addWidget(lb)
        cl.addSpacing(10)
        cl.addWidget(CaptionLabel('数据目录：%s' % DATA_DIR, card))
        lay.addWidget(card)
        lay.addStretch(1)


# ==========================================================================
# MainWindow 扩展
# ==========================================================================

def _on_login(self, nav):
    self.logged_nav = nav
    name = nav.get('uname') or '账号'
    vip = ' · 大会员' if nav.get('vipStatus') else ''
    self.parse_page.login_label.setText('已登录 · %s%s' % (name, vip))
    self.parse_page.btn_login.setText('切换账号')
    try:
        self.set_page.card_acc.setContent('%s（UID %s）%s' % (name, nav.get('mid'), vip))
    except Exception:
        pass
    try:
        if self.fav_page.isVisible():
            self.fav_page.ensure_loaded()
    except Exception as e:
        diag_exc('登录后加载收藏页', e)
    try:
        # 把 GUI 登录态同步给追更数据目录（终端里的 bingpopo 也直接可用）
        self.archive_page.sync_cookies()
        if self.archive_page.isVisible():
            self.archive_page.refresh_ui()
    except Exception as e:
        diag_exc('登录后同步追更登录态', e)


def _sort_tasks(self, mode):
    self.dl_page.set_sort(mode)


def _pause_task(self, tid):
    for t in self.tasks:
        if t['id'] == tid:
            # 记下“是用户按的暂停”，重启后才不会被自动继续下
            t['user_paused'] = True
            ev = self.stop_flags.get(tid)
            if ev:
                ev.set()
            elif t['status'] == 'wait':
                t['status'] = 'pause'
            break


def _retry_task(self, tid):
    for t in self.tasks:
        if t['id'] == tid:
            t['tries'] = 0
            t['retry_at'] = 0
            t.pop('_stalled', None)
            t['user_paused'] = False
            if t['status'] == 'done':
                t['progress'] = 0.0
                t['status'] = 'wait'
                try:
                    if os.path.exists(t['save_path']):
                        os.remove(t['save_path'])
                except Exception as e:
                    diag_exc('_retry_task:删除文件', e)
            else:
                t['status'] = 'wait'
            break


def _resume_all(self):
    for t in self.tasks:
        if t['status'] in ('pause', 'fail'):
            t['status'] = 'wait'
            t['tries'] = 0
            t['retry_at'] = 0
            t.pop('_stalled', None)
        if t['status'] == 'wait':
            t['user_paused'] = False
    self.toast('已恢复任务')


def _pause_all(self):
    for t in self.tasks:
        if t['status'] in ('running', 'wait'):
            t['user_paused'] = True
        if t['status'] == 'running':
            ev = self.stop_flags.get(t['id'])
            if ev:
                ev.set()
        elif t['status'] == 'wait':
            t['status'] = 'pause'


MainWindow.on_login = _on_login
MainWindow.pause_task = _pause_task
MainWindow.retry_task = _retry_task
MainWindow.sort_tasks = _sort_tasks
MainWindow.resume_all = _resume_all
MainWindow.pause_all = _pause_all


# ==========================================================================
# main
# ==========================================================================

def main():
    if '--selftest' in sys.argv:
        _selftest()
        return
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    # 封面等工作线程做网络 I/O 时，默认 5ms 的 GIL 切换间隔会让 UI 线程每次抢
    # GIL 最多等几十毫秒（实测 20 张封面入队被拖到 0.44s）。压到 1ms，界面
    # 抢回控制权的延迟降到个位数毫秒。
    try:
        sys.setswitchinterval(0.001)
    except Exception:
        pass
    # 4K 屏：整体等比放大（字体、控件、间距一起放大）
    try:
        _scale = str(load_settings().get('ui_scale') or '1.0')
        if _scale not in ('1', '1.0', ''):
            os.environ['QT_SCALE_FACTOR'] = _scale
    except Exception:
        pass
    app = QApplication(sys.argv)
    try:
        if os.path.isfile(ICO_PATH):
            app.setWindowIcon(QIcon(ICO_PATH))
    except Exception:
        pass
    _theme_map = {'深色': Theme.DARK, '浅色': Theme.LIGHT, '跟随系统': Theme.AUTO}
    setTheme(_theme_map.get(load_settings().get('theme', '深色'), Theme.DARK))
    setThemeColor('#58a6ff')
    try:
        app.setFont(QFont('Microsoft YaHei UI', 13))
    except Exception:
        pass
    w = MainWindow()
    BUS.parsed.connect(w.parse_page.on_parsed)
    BUS.parse_err.connect(
        lambda msg: (w.parse_page.btn_parse.setEnabled(True),
                     w.parse_page.status_label.setText('解析失败：%s' % msg),
                     w.toast('解析失败：%s' % msg, ok=False)))
    BUS.login.connect(lambda nav: MainWindow.on_login(w, nav))
    BUS.space_more.connect(w.parse_page.on_space_more)
    w.show()
    arg = next((a for a in sys.argv[1:] if not a.startswith('-')), '')
    if arg:
        QTimer.singleShot(800, lambda: (w.parse_page.set_url(arg),
                                        w.parse_page.do_parse()))
    app.exec()


def _selftest():
    out = []
    import traceback
    tmp = os.path.join(DATA_DIR, '_selftest')
    try:
        os.makedirs(tmp, exist_ok=True)
        out.append('BASE_DIR = %s' % BASE_DIR)
        out.append('ffmpeg = %s' % core.find_ffmpeg())
        c = BiliClient(COOKIES_PATH)
        out.append('cookies = %s' % c.load_cookies(COOKIES_PATH))
        nav = c.get_nav()
        out.append('nav = %s' % ((nav or {}).get('uname')))
        info = c.get_video_info(bvid='BV1fd4y117xT')
        out.append('title = %s' % info['title'])
        cid = info['pages'][0]['cid']
        st = c.get_streams(bvid='BV1fd4y117xT', cid=cid)
        out.append('streams = %d video / %d audio' % (len(st['videos']), len(st['audios'])))
        v = pick_video(st, 16, 'avc')
        a = pick_audio(st)
        vp = os.path.join(tmp, 'v.m4s')
        ap = os.path.join(tmp, 'a.m4s')
        r1 = BiliClient.download_file(v['url'], vp, threads=4,
                                      referer='https://www.bilibili.com/video/BV1fd4y117xT')
        out.append('dl video = %s %d' % (r1, os.path.getsize(vp)))
        r2 = BiliClient.download_file(a['url'], ap, threads=4,
                                      referer='https://www.bilibili.com/video/BV1fd4y117xT')
        out.append('dl audio = %s %d' % (r2, os.path.getsize(ap)))
        op = os.path.join(tmp, 'out.mp4')
        ok, msg = BiliClient.merge(vp, ap, op)
        out.append('merge = %s %s %d' % (ok, msg, os.path.getsize(op) if os.path.exists(op) else 0))
        out.append('=== SELFTEST OK ===')
    except Exception as e:
        out.append('=== SELFTEST FAIL === %r' % e)
        out.append(traceback.format_exc())
    try:
        with open(os.path.join(DATA_DIR, 'selftest.log'), 'w', encoding='utf-8') as f:
            f.write('\n'.join(out))
    except Exception as e:
        if not isinstance(e, FileNotFoundError):
            diag_exc('_selftest:读取文件', e)


if __name__ == '__main__':
    main()
