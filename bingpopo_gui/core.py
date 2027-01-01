# -*- coding: utf-8 -*-
"""
冰魄魄方舟（Bingpopo Ark / bingpopo-gui）· 下载内核
================================================================
使用纯 Python 标准库 + ffmpeg 实现：

  · 解析：BV/av 号、视频链接、b23.tv 短链、分P、番剧 ep/ss
  · 流：playurl(fnval=4048) DASH 分离流，画质 8K/4K/HDR/杜比视界/1080P60…
        编码 AVC/HEVC/AV1 可选；音轨 64K/132K/192K/杜比/Hi-Res 可选
  · 下载：多线程分块 + 断点续传 + 自动重试 + 进度/速度回调
  · 合并：ffmpeg -c copy 无损封装 mp4/mkv
  · 附属：封面原图、弹幕 XML（deflate 解压）、字幕 JSON→SRT
  · 命名：模板 {title}/{up}/{bvid}/{p}/{qn}/{date}，目录分类模板
  · 历史：记录已完成条目，重复下载可跳过

协议基准：2026-10 实测（登录态有效；老 playurl 接口无需 WBI 签名）
================================================================
"""
import hashlib
import http.client
import http.cookiejar
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib


# ---------- 静默失败留痕（2026-11-09 屎山清理·第一段） ----------
_DIAG_LOG = 'bingpopo_gui_core'


def diag_exc(where, exc=None):
    """把被 except 吞掉的异常写进诊断日志；只记录，不改变原有控制流。

    这些 except 原来只有 pass，于是「设置没保存 / 任务没写盘 / 文件删不掉」
    在界面上毫无痕迹，用户只觉得「怎么又丢了」。日志默认落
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

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36')

API = 'https://api.bilibili.com'
REFERER = 'https://www.bilibili.com/'

# 画质 id → 文本
QN_TEXT = {
    127: '8K', 126: '杜比视界', 125: 'HDR', 120: '4K', 116: '1080P60',
    112: '1080P+', 80: '1080P', 74: '720P60', 64: '720P', 32: '480P',
    16: '360P', 6: '240P',
}
# 音质 id → 文本
AQ_TEXT = {30216: '64K', 30232: '132K', 30280: '192K',
           30250: '杜比全景声', 30251: 'Hi-Res 无损', 30380: '杜比'}
CODEC_TEXT = {'avc': 'AVC (H.264)', 'hevc': 'HEVC (H.265)', 'av1': 'AV1'}
AUDIO_ORDER = [30280, 30232, 30216]

# WBI 签名重排表（B站前端固定表）
MIXIN_TAB = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43,
             5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16,
             24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59,
             6, 63, 57, 62, 11, 36, 20, 34, 44, 52]


# 单块连续多久没有「正常大小的数据」就算停滞（慢速滴流）；
# socket 超时抓不到滴流（每次都有几个字节），只能自己卡这个闸。
BLOCK_STALL_SECS = 45
BLOCK_ALIVE_BYTES = 4096


class BiliError(Exception):
    """通用接口错误"""


class RateLimited(BiliError):
    """风控/限流"""


class LoginRequired(BiliError):
    """需要登录"""


class Cancelled(Exception):
    """任务被用户取消"""


class RateLimiter:
    """全局下载限速（简化令牌桶，所有线程共享一个速率）"""

    def __init__(self, bytes_per_sec=0):
        self.rate = float(bytes_per_sec or 0)
        self.lock = threading.Lock()
        self.start = time.time()
        self.sent = 0

    def consume(self, n):
        if self.rate <= 0:
            return
        with self.lock:
            self.sent += n
            expected = self.sent / self.rate
            actual = time.time() - self.start
        wait = expected - actual
        if wait > 0.02:
            time.sleep(min(wait, 1.5))


# --------------------------------------------------------------------------
# 工具函数
# --------------------------------------------------------------------------

def fmt_size(n):
    n = float(n or 0)
    if n >= 1024 ** 3:
        return '%.2f GB' % (n / 1024 ** 3)
    if n >= 1024 ** 2:
        return '%.1f MB' % (n / 1024 ** 2)
    if n >= 1024:
        return '%.0f KB' % (n / 1024)
    return '%d B' % n


def fmt_duration(sec):
    try:
        sec = int(sec or 0)
    except Exception:
        return '—'
    if sec <= 0:
        return '—'
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if h:
        return '%d:%02d:%02d' % (h, m, s)
    return '%d:%02d' % (m, s)


def sanitize_filename(name, maxlen=120):
    """Windows 文件名清洗：非法字符、控制字符、首尾空格点"""
    name = str(name or '').replace('\r', ' ').replace('\n', ' ').replace('\t', ' ')
    name = re.sub(r'[\\/:*?"<>|]', '_', name)
    name = ''.join(ch for ch in name if ord(ch) >= 32)
    name = re.sub(r'\s{2,}', ' ', name).strip(' .')
    if len(name) > maxlen:
        name = name[:maxlen].rstrip(' .')
    return name or 'untitled'


def fmt_template(tpl, ctx):
    """模板替换：{title} {up} {bvid} {p} {qn} {date} {codec}"""
    out = str(tpl or '')
    for k, v in ctx.items():
        out = out.replace('{%s}' % k, str(v))
    out = re.sub(r'\{[a-zA-Z_]+\}', '', out)
    return out


def find_ffmpeg():
    """工具目录优先，其次 PATH"""
    for p in (os.path.join(BASE_DIR, 'ffmpeg', 'ffmpeg.exe'),
              os.path.join(BASE_DIR, 'ffmpeg', 'ffmpeg')):
        if os.path.isfile(p):
            return p
    return shutil.which('ffmpeg')


def _headers(referer=REFERER):
    return {
        'User-Agent': UA,
        'Referer': referer,
        'Accept': '*/*',
        'Accept-Language': 'zh-CN,zh;q=0.9',
        'Origin': 'https://www.bilibili.com',
    }


# --------------------------------------------------------------------------
# 客户端
# --------------------------------------------------------------------------

# 封面 CDN 常用主机（B 站图片会分流到 i0/i1/i2）
COVER_POOL_HOSTS = ('i0.hdslb.com', 'i1.hdslb.com', 'i2.hdslb.com')
# TLS 握手在 CPython 里会持有 GIL 约 25~40ms；同一时刻只让一个线程握手，
# 避免 8 个封面线程同时握手把 GUI 主线程卡 0.3s+。
_CONNECT_LOCK = threading.Lock()


class _KeepAlivePool:
    """线程安全的 HTTPS keep-alive 连接池（按 host 分桶）。"""

    def __init__(self, max_idle_per_host=8, idle_ttl=50):
        self._lock = threading.Lock()
        self._idle = {}
        self.max_idle_per_host = max_idle_per_host
        self.idle_ttl = idle_ttl

    def acquire(self, host, timeout=15):
        now = time.time()
        with self._lock:
            lst = self._idle.get(host) or []
            while lst:
                conn, ts = lst.pop()
                if now - ts <= self.idle_ttl and conn.sock is not None:
                    conn._from_pool = True
                    return conn
                try:
                    conn.close()
                except Exception:
                    pass
        conn = http.client.HTTPSConnection(host, timeout=timeout)
        conn._from_pool = False
        return conn

    def release(self, host, conn):
        conn._from_pool = False
        with self._lock:
            lst = self._idle.setdefault(host, [])
            if len(lst) < self.max_idle_per_host:
                lst.append((conn, time.time()))
                return
        try:
            conn.close()
        except Exception:
            pass

    def close_all(self):
        with self._lock:
            for lst in self._idle.values():
                for conn, _ in lst:
                    try:
                        conn.close()
                    except Exception:
                        pass
            self._idle.clear()


class BiliClient:
    def __init__(self, cookie_path=None):
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cj))
        self.cookie_path = cookie_path
        self.nick = None
        self.mid = None
        self.vip = 0
        # 仅供需要互斥的调用方复用；HTTP 请求本身不再串行（CookieJar 自带锁）。
        self._lock = threading.Lock()
        self._wbi_key = ''

    # ---------------- 底层 ----------------

    def _get(self, url, referer=REFERER, timeout=25, binary=False):
        req = urllib.request.Request(url)
        for k, v in _headers(referer).items():
            req.add_header(k, v)
        try:
            resp = self.opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code == 412:
                raise RateLimited('接口返回 412（需要签名/风控），稍后再试')
            if e.code in (403, 451):
                raise BiliError('无权限访问（可能地区限制）HTTP %s' % e.code)
            raise
        body = resp.read()
        headers = resp.headers
        code = resp.getcode()
        enc = (headers.get('Content-Encoding') or '').lower()
        if enc == 'deflate':
            try:
                body = zlib.decompress(body, -15)
            except Exception:
                try:
                    body = zlib.decompress(body)
                except Exception:
                    pass
        elif enc == 'gzip':
            import gzip
            try:
                body = gzip.decompress(body)
            except Exception:
                pass
        if binary:
            return code, body, headers
        text = body.decode('utf-8', 'replace')
        if text[:300].lstrip().startswith('<'):
            raise RateLimited('接口返回 HTML（风控拦截页），稍等几分钟再试')
        return code, text, headers

    def get_pooled(self, url, timeout=15):
        """抓公开静态资源（封面）：走共享 keep-alive HTTPS 连接池。

        实测（2026-01，本机 Python 3.11）：每次新建 HTTPS 连接做 TLS 握手会
        持有 GIL 约 25~40ms；8 个封面线程同时握手会把 GUI 主线程卡 0.3s。
        连接池复用连接，握手在 _CONNECT_LOCK 下串行（每次最多卡 ~25ms）；
        启动时 prewarm_cover_connections() 先把常用封面 CDN 的连接建好。
        """
        p = urllib.parse.urlparse(url)
        host = p.hostname
        if p.scheme != 'https' or not host:
            code, body, hdr = self._get(url, binary=True, timeout=timeout)
            return body
        pool = getattr(self, 'cover_pool', None)
        if pool is None:
            pool = _KeepAlivePool()
            self.cover_pool = pool
        path = p.path or '/'
        if p.query:
            path += '?' + p.query
        headers = {
            'User-Agent': UA,
            'Referer': REFERER,
            'Accept': '*/*',
            'Connection': 'keep-alive',
        }
        last_err = None
        for attempt in (0, 1):
            conn = pool.acquire(host, timeout=timeout)
            reused = getattr(conn, '_from_pool', False)
            try:
                if not reused:
                    with _CONNECT_LOCK:
                        if conn.sock is None:
                            conn.connect()      # TLS 握手串行做，避免并发握手卡 UI
                conn.request('GET', path, headers=headers)
                resp = conn.getresponse()
                body = resp.read()
                status = resp.status
                if resp.will_close:
                    try:
                        conn.close()
                    except Exception:
                        pass
                else:
                    pool.release(host, conn)
                if status != 200:
                    raise BiliError('封面抓取失败 HTTP %s' % status)
                return body
            except Exception as e:
                last_err = e
                try:
                    conn.close()
                except Exception:
                    pass
                # 复用的旧连接可能已被服务端关掉：换新连接再试一次
        raise last_err

    def prewarm_cover_connections(self, hosts=None, per_host=4):
        """在后台线程提前建立封面 CDN 的 keep-alive 连接（GUI 启动时调用）。"""
        hosts = hosts or COVER_POOL_HOSTS
        pool = getattr(self, 'cover_pool', None)
        if pool is None:
            pool = _KeepAlivePool()
            self.cover_pool = pool
        for host in hosts:
            for _ in range(per_host):
                try:
                    conn = http.client.HTTPSConnection(host, timeout=10)
                    with _CONNECT_LOCK:
                        conn.connect()
                    pool.release(host, conn)
                except Exception as e:
                    diag_exc('预热封面连接', e)
                time.sleep(0.05)

    def _api(self, url, referer=REFERER):
        # 不再用全局锁把接口请求串行化：封面、下一页预取、列表刷新可以并行。
        # urllib 的 CookieJar 自带 _cookies_lock，读 cookie 是线程安全的。
        code, text, _ = self._get(url, referer=referer)
        try:
            d = json.loads(text)
        except Exception:
            raise BiliError('接口返回无法解析（可能被限流）')
        rc = d.get('code')
        if rc == -352:
            raise RateLimited('触发风控（-352），请等 5~10 分钟再试')
        if rc in (-101, -400) and '登录' in str(d.get('message')):
            raise LoginRequired(d.get('message') or '需要登录')
        if rc != 0:
            raise BiliError('接口错误 code=%s %s' % (rc, d.get('message') or ''))
        return d

    # ---------------- cookie ----------------

    def _set_cookie(self, name, value, domain='.bilibili.com'):
        ck = http.cookiejar.Cookie(
            version=0, name=name, value=value, port=None, port_specified=False,
            domain=domain, domain_specified=True,
            domain_initial_dot=domain.startswith('.'),
            path='/', path_specified=True, secure=True, expires=None,
            discard=False, comment=None, comment_url=None, rest={},
            rfc2109=False)
        self.cj.set_cookie(ck)

    def load_cookies(self, path=None):
        path = path or self.cookie_path
        if not path or not os.path.isfile(path):
            return False
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            return False
        if isinstance(data, dict):
            data = data.get('cookies') or []
        n = 0
        for item in data:
            if not isinstance(item, dict):
                continue
            name = item.get('name')
            value = item.get('value')
            if not name:
                continue
            dom = item.get('domain') or '.bilibili.com'
            try:
                self._set_cookie(name, value, dom)
                n += 1
            except Exception:
                pass
        return n > 0

    def save_cookies(self, path=None):
        path = path or self.cookie_path
        if not path:
            return
        out = []
        for ck in self.cj:
            if 'bilibili' not in (ck.domain or ''):
                continue
            out.append({'name': ck.name, 'value': ck.value,
                        'domain': ck.domain, 'path': ck.path or '/'})
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(out, f, ensure_ascii=False, indent=1)
        except Exception as e:
            diag_exc('save_cookies:创建目录', e)

    def fetch_fingerprint(self):
        """buvid3 / buvid4 + 主站访问"""
        try:
            d = self._api(API + '/x/frontend/finger/spi')
            data = d.get('data') or {}
            if data.get('b_3'):
                self._set_cookie('buvid3', data['b_3'])
            if data.get('b_4'):
                self._set_cookie('buvid4', data['b_4'])
        except Exception as e:
            diag_exc('取风控指纹', e)
        try:
            self._get('https://www.bilibili.com/')
        except Exception as e:
            diag_exc('取风控指纹(退避)', e)

    def get_nav(self):
        """登录态：未登录返回 None"""
        try:
            d = self._api(API + '/x/web-interface/nav')
        except BiliError:
            return None
        data = d.get('data') or {}
        if not data.get('isLogin'):
            return None
        self.nick = data.get('uname')
        self.mid = data.get('mid')
        self.vip = data.get('vipStatus') or 0
        return data

    # ---------------- 扫码登录 ----------------

    def fetch_qr(self):
        self.fetch_fingerprint()
        d = self._api('https://passport.bilibili.com/x/passport-login/web/qrcode/generate')
        data = d.get('data') or {}
        url, key = data.get('url'), data.get('qrcode_key')
        if not (url and key):
            raise BiliError('二维码接口返回异常')
        return url, key

    def poll_qr(self, key):
        d = self._api('https://passport.bilibili.com/x/passport-login/web/qrcode/poll'
                      '?qrcode_key=' + urllib.parse.quote(key))
        data = d.get('data') or {}
        code = data.get('code')
        if code == 0:
            jump = data.get('url') or ''
            if jump:
                try:
                    self._get(jump)
                except Exception:
                    pass
            self.save_cookies()
            self.get_nav()
            return 'confirmed', '登录成功'
        if code == 86090:
            return 'scanned', '已扫码，请在手机上确认'
        if code == 86038:
            return 'expired', '二维码已失效'
        return 'waiting', '请用手机 B 站扫码'

    # ---------------- 解析输入 ----------------

    def parse_input(self, text):
        """识别输入类型，返回 dict(kind, ...)"""
        raw = (text or '').strip()
        if not raw:
            raise BiliError('请输入链接或编号')
        # 多条链接：取第一条
        if '\n' in raw:
            raw = raw.splitlines()[0].strip()
        # b23.tv 短链
        m = re.search(r'(https?://)?b23\.tv/[0-9A-Za-z]+', raw)
        if m:
            url = m.group(0)
            if not url.startswith('http'):
                url = 'https://' + url
            try:
                req = urllib.request.Request(url, headers=_headers())
                resp = self.opener.open(req, timeout=20)
                raw = resp.geturl()
            except Exception as e:
                raise BiliError('短链解析失败：%s' % e)
        pno = 0
        mp = re.search(r'[?&]p=(\d+)', raw)
        if mp:
            pno = int(mp.group(1))
        # 番剧
        m = re.search(r'/bangumi/play/(ep|ss)(\d+)', raw)
        if m:
            return {'kind': 'bangumi', 'sub': m.group(1),
                    'id': int(m.group(2)), 'raw': raw}
        # BV
        m = re.search(r'(BV[0-9A-Za-z]{10})', raw)
        if m:
            return {'kind': 'video', 'bvid': m.group(1), 'p': pno, 'raw': raw}
        # av
        m = re.search(r'/video/av(\d+)', raw, re.I) or re.match(r'^av(\d+)$', raw, re.I)
        if m:
            return {'kind': 'video', 'aid': int(m.group(1)), 'p': pno, 'raw': raw}
        # 收藏夹
        m = re.search(r'(?:fid=|ml)(\d+)', raw)
        if m and ('favlist' in raw or 'medialist' in raw):
            return {'kind': 'fav', 'media_id': int(m.group(1)), 'raw': raw}
        # 空间
        m = re.search(r'space\.bilibili\.com/(\d+)', raw)
        if m:
            return {'kind': 'space', 'mid': int(m.group(1)), 'raw': raw}
        # 纯数字：当成 av 号
        if re.match(r'^\d+$', raw):
            return {'kind': 'video', 'aid': int(raw), 'p': pno, 'raw': raw}
        raise BiliError('无法识别的链接：%s' % raw[:60])

    # ---------------- 视频信息 ----------------

    def get_video_info(self, bvid=None, aid=None):
        q = ('?bvid=' + bvid) if bvid else ('?aid=%d' % aid)
        d = self._api(API + '/x/web-interface/view' + q)
        v = d.get('data') or {}
        if not v.get('bvid'):
            raise BiliError('视频信息为空（可能已失效）')
        pages = []
        for i, p in enumerate(v.get('pages') or [], 1):
            pages.append({
                'index': p.get('page') or i,
                'cid': p.get('cid'),
                'title': p.get('part') or ('P%d' % i),
                'duration': p.get('duration') or 0,
            })
        # 合集（ugc_season）：把其它分集也收集进来
        season = (v.get('ugc_season') or {}).get('sections') or []
        extra = []
        for sec in season:
            for ep in (sec.get('episodes') or []):
                arc = ep.get('arc') or {}
                extra.append({
                    'bvid': arc.get('bvid') or ep.get('bvid'),
                    'title': ep.get('title') or arc.get('title'),
                    'duration': arc.get('duration') or 0,
                    'aid': arc.get('aid') or ep.get('aid'),
                })
        return {
            'kind': 'video',
            'bvid': v.get('bvid'),
            'aid': v.get('aid'),
            'title': v.get('title') or '未命名',
            'cover': (v.get('pic') or '').replace('http://', 'https://', 1),
            'owner': (v.get('owner') or {}).get('name') or '',
            'owner_mid': (v.get('owner') or {}).get('mid') or 0,
            'desc': v.get('desc') or '',
            'duration': v.get('duration') or 0,
            'pubdate': v.get('pubdate') or 0,
            'pages': pages or [{'index': 1, 'cid': v.get('cid'),
                                'title': v.get('title'), 'duration': v.get('duration')}],
            'season': extra,
        }

    def get_bangumi_info(self, sub, sid):
        """番剧：ep 号直接查播放信息，ss 号取剧集表"""
        if sub == 'ep':
            d = self._api(API + '/pgc/view/web/season?ep_id=%d' % sid)
        else:
            d = self._api(API + '/pgc/view/web/season?season_id=%d' % sid)
        data = d.get('data') or d.get('result') or {}
        eps = data.get('episodes') or []
        if not eps:
            raise BiliError('番剧信息为空（可能已下架/地区限制）')
        items = []
        for e in eps:
            dur = e.get('duration') or 0
            try:
                dur = int(dur)
                if dur > 100000:      # 番剧接口给的是毫秒
                    dur //= 1000
            except Exception:
                dur = 0
            items.append({
                'ep_id': e.get('id'),
                'cid': e.get('cid'),
                'bvid': e.get('bvid'),
                'aid': e.get('aid'),
                'title': e.get('title') or '',
                'long_title': e.get('long_title') or '',
                'duration': dur,
            })
        return {
            'kind': 'bangumi',
            'season_id': data.get('season_id') or sid,
            'title': data.get('title') or data.get('season_title') or '番剧',
            'cover': (data.get('cover') or '').replace('http://', 'https://', 1),
            'owner': data.get('up_name') or '番剧',
            'desc': data.get('evaluate') or '',
            'episodes': items,
            'duration': 0,
            'pubdate': data.get('pub_time') or 0,
        }

    # ---------------- 播放流 ----------------

    def get_streams(self, bvid=None, cid=None, ep_id=None, aid=None):
        """取 DASH 全部可用流（不选，交给 UI）"""
        if ep_id:
            url = (API + '/pgc/player/web/playurl?ep_id=%s&cid=%s'
                   '&qn=127&fnval=4048&fnver=0&fourk=1' % (ep_id, cid))
            ref = 'https://www.bilibili.com/bangumi/play/ep%s' % ep_id
        else:
            q = ('bvid=' + bvid) if bvid else ('avid=%d' % aid)
            url = (API + '/x/player/playurl?%s&cid=%s'
                   '&qn=127&fnval=4048&fnver=0&fourk=1' % (q, cid))
            ref = 'https://www.bilibili.com/video/' + (bvid or ('av%d' % aid))
        d = self._api(url, referer=ref)
        data = d.get('data') or d.get('result') or {}
        dash = data.get('dash') or {}
        videos = []
        for v in dash.get('video') or []:
            codecs = v.get('codecs') or ''
            codec = 'hevc' if codecs.startswith(('hev', 'hvc')) else (
                'av1' if codecs.startswith('av01') else 'avc')
            videos.append({
                'id': v.get('id'),
                'codec': codec,
                'codecs': codecs,
                'width': v.get('width'),
                'height': v.get('height'),
                'fps': v.get('frameRate') or v.get('fps') or '',
                'bandwidth': v.get('bandwidth') or 0,
                'url': v.get('baseUrl') or v.get('base_url') or '',
                'backup': (v.get('backupUrl') or v.get('backup_url') or [])[:1],
                'size': v.get('size') or 0,
            })
        audios = []
        all_audios = list(dash.get('audio') or [])
        dolby = dash.get('dolby') or {}
        if isinstance(dolby, dict):
            all_audios += list(dolby.get('audio') or [])
        for a in all_audios:
            if not isinstance(a, dict):
                continue
            audios.append({
                'id': a.get('id'),
                'bandwidth': a.get('bandwidth') or 0,
                'codecs': a.get('codecs') or '',
                'url': a.get('baseUrl') or a.get('base_url') or '',
            })
        # durl 回退（老视频/无 DASH）
        durl = data.get('durl') or []
        accept = data.get('accept_quality') or []
        support = data.get('support_formats') or []
        return {
            'videos': videos,
            'audios': audios,
            'durl': durl[0].get('url') if durl else '',
            'durl_size': durl[0].get('size') if durl else 0,
            'accept_quality': accept,
            'support': [{'id': f.get('quality'), 'desc': f.get('new_description') or f.get('display_desc')}
                        for f in support],
            'duration': data.get('timelength', 0) // 1000 if data.get('timelength') else 0,
        }

    # ---------------- WBI 签名 / UP 主空间 ----------------

    def _load_wbi_key(self):
        if self._wbi_key:
            return self._wbi_key
        d = self._api(API + '/x/web-interface/nav')
        w = (d.get('data') or {}).get('wbi_img') or {}
        img = (w.get('img_url') or '').rsplit('/', 1)[-1].split('.')[0]
        sub = (w.get('sub_url') or '').rsplit('/', 1)[-1].split('.')[0]
        self._wbi_key = ''.join((img + sub)[i] for i in MIXIN_TAB)[:32]
        return self._wbi_key

    def _api_wbi(self, url, params, referer=REFERER):
        """带 WBI 签名的 GET"""
        key = self._load_wbi_key()
        p = {}
        for k, v in params.items():
            s = str(v)
            p[k] = ''.join(ch for ch in s if ch not in "!'()*")
        p['wts'] = int(time.time())
        q = urllib.parse.urlencode(sorted(p.items()))
        p['w_rid'] = hashlib.md5((q + key).encode()).hexdigest()
        full = url + '?' + urllib.parse.urlencode(sorted(p.items()))
        return self._api(full, referer=referer)

    @staticmethod
    def _len_to_sec(txt):
        try:
            parts = [int(x) for x in str(txt).split(':')]
            sec = 0
            for x in parts:
                sec = sec * 60 + x
            return sec
        except Exception:
            return 0

    def get_space_videos(self, mid, pn=1, ps=30, order='pubdate', keyword=''):
        """UP 主空间投稿（WBI 签名）。order: pubdate/click/stow"""
        params = {'mid': int(mid), 'ps': int(ps), 'pn': int(pn),
                  'order': order, 'platform': 'web', 'tid': 0,
                  'keyword': keyword or ''}
        d = self._api_wbi(API + '/x/space/wbi/arc/search', params,
                          referer='https://space.bilibili.com/%s/video' % mid)
        data = d.get('data') or {}
        lst = data.get('list') or {}
        vlist = lst.get('vlist') or []
        page = data.get('page') or {}
        out = []
        for v in vlist:
            out.append({
                'bvid': v.get('bvid') or '',
                'aid': v.get('aid') or 0,
                'title': re.sub(r'<[^>]+>', '', v.get('title') or ''),
                'cover': (v.get('pic') or '').replace('http://', 'https://', 1),
                'duration': self._len_to_sec(v.get('length') or 0),
                'up': v.get('author') or '',
                'up_id': int(mid),
                'play': v.get('play') or 0,
                'created': v.get('created') or 0,
                'cover_raw': v.get('pic') or '',
            })
        return {'items': out, 'count': page.get('count') or 0,
                'pn': int(pn), 'ps': int(ps)}

    # ---------------- 收藏夹 / 分P ----------------

    def get_pagelist(self, bvid=None, aid=None):
        """分P 列表（收藏夹等只有 bvid 时用来补 cid）"""
        q = ('bvid=' + bvid) if bvid else ('aid=%d' % aid)
        d = self._api(API + '/x/player/pagelist?' + q,
                      referer='https://www.bilibili.com/video/' + (bvid or ('av%d' % aid)))
        out = []
        for i, p in enumerate(d.get('data') or [], 1):
            out.append({'index': p.get('page') or i, 'cid': p.get('cid'),
                        'title': p.get('part') or ('P%d' % i),
                        'duration': p.get('duration') or 0})
        return out

    def get_fav_folders(self, mid=None):
        """我的收藏夹列表"""
        mid = mid or self.mid
        if not mid:
            raise LoginRequired('请先登录再查看收藏夹')
        d = self._api(API + '/x/v3/fav/folder/created/list-all?up_mid=%s' % mid)
        out = []
        for f in (d.get('data') or {}).get('list') or []:
            out.append({
                'id': f.get('id'), 'fid': f.get('fid'),
                'title': f.get('title') or '收藏夹',
                'count': f.get('media_count') or 0,
            })
        return out

    def get_fav_items(self, media_id, pn=1, ps=20, keyword='', order='mtime'):
        """收藏夹内容（keyword 走服务端搜索）"""
        url = (API + '/x/v3/fav/resource/list?media_id=%s&pn=%d&ps=%d'
               '&platform=web&order=%s&type=0&tid=0' % (media_id, pn, ps, order))
        if keyword:
            url += '&keyword=' + urllib.parse.quote(keyword)
        d = self._api(url)
        data = d.get('data') or {}
        out = []
        for m in data.get('medias') or []:
            up = m.get('upper') or {}
            out.append({
                'aid': m.get('id'), 'bvid': m.get('bvid') or m.get('bv_id'),
                'title': m.get('title') or '',
                'cover': (m.get('cover') or '').replace('http://', 'https://', 1),
                'duration': m.get('duration') or 0,
                'pubdate': m.get('pubtime') or m.get('ctime') or 0,
                'up': up.get('name') or '',
                'up_mid': up.get('mid') or 0,
                'intro': m.get('intro') or '',
            })
        info = data.get('info') or {}
        return {
            'items': out,
            'has_more': bool(data.get('has_more')),
            'title': info.get('title') or '',
            'total': info.get('media_count') or 0,
        }

    def get_toview(self):
        """稍后再看（一次性全量）"""
        d = self._api(API + '/x/v2/history/toview')
        data = d.get('data') or {}
        out = []
        for it in data.get('list') or []:
            out.append({
                'bvid': it.get('bvid') or '',
                'cid': it.get('cid') or 0,
                'aid': it.get('aid') or 0,
                'title': it.get('title') or '',
                'cover': (it.get('pic') or '').replace('http://', 'https://', 1),
                'duration': it.get('duration') or 0,
                'pubdate': it.get('pubdate') or 0,
                'up': (it.get('owner') or {}).get('name') or '',
                'up_id': (it.get('owner') or {}).get('mid') or 0,
                'progress': it.get('progress') or 0,
            })
        return out

    def get_history(self, cursor=None, business=''):
        """历史记录（游标分页；直播卡片跳过）"""
        cursor = cursor or {}
        url = (API + '/x/web-interface/history/cursor?max=%s&view_at=%s&business=%s'
               % (cursor.get('max', 0), cursor.get('view_at', 0), business))
        d = self._api(url)
        data = d.get('data') or {}
        out = []
        for it in data.get('list') or []:
            hist = it.get('history') or {}
            biz = hist.get('business') or ''
            if biz == 'live':
                continue
            bvid = hist.get('bvid') or ''
            if not bvid:
                continue
            out.append({
                'bvid': bvid,
                'cid': hist.get('cid') or 0,
                'aid': hist.get('oid') or 0,
                'title': it.get('title') or '',
                'cover': (it.get('cover') or '').replace('http://', 'https://', 1),
                'duration': it.get('duration') or 0,
                'up': it.get('author_name') or '',
                'up_id': it.get('author_mid') or 0,
                'pubdate': it.get('view_at') or 0,
                'view_at': it.get('view_at') or 0,
            })
        return {'items': out, 'cursor': data.get('cursor') or {}}

    def get_collected_favs(self, mid=None, pn=1, ps=20):
        """收藏的收藏夹 = 订阅合集"""
        mid = mid or self.mid
        if not mid:
            raise LoginRequired('请先登录')
        url = (API + '/x/v3/fav/folder/collected/list?up_mid=%s&pn=%d&ps=%d'
               % (mid, pn, ps))
        d = self._api(url)
        data = d.get('data') or {}
        out = []
        for f in data.get('list') or []:
            out.append({
                'id': f.get('id'),
                'title': f.get('title') or '',
                'count': f.get('media_count') or 0,
                'cover': (f.get('cover') or '').replace('http://', 'https://', 1),
                'up': (f.get('upper') or {}).get('name') or '',
            })
        return {'items': out, 'has_more': bool(data.get('has_more')),
                'total': data.get('count') or 0}

    # ---------------- 下载 ----------------

    @staticmethod
    def _probe_size(url, referer=REFERER):
        try:
            req = urllib.request.Request(url)
            for k, v in _headers(referer).items():
                req.add_header(k, v)
            req.add_header('Range', 'bytes=0-0')
            resp = urllib.request.urlopen(req, timeout=20)
            cr = resp.headers.get('Content-Range') or ''
            resp.close()
            m = re.search(r'/(\d+)$', cr)
            if m:
                return int(m.group(1))
        except Exception as e:
            if not isinstance(e, FileNotFoundError):
                diag_exc('_probe_size:读取文件', e)
        try:
            req = urllib.request.Request(url, method='HEAD')
            for k, v in _headers(referer).items():
                req.add_header(k, v)
            resp = urllib.request.urlopen(req, timeout=20)
            n = int(resp.headers.get('Content-Length') or 0)
            resp.close()
            return n
        except Exception:
            return 0

    @classmethod
    def download_file(cls, url, save_path, threads=8, referer=REFERER,
                      progress_cb=None, stop_check=None, retries=3, limiter=None):
        """多线程分块下载（断点续传）。返回 'ok' / 'skip'；取消抛 Cancelled"""
        if os.path.isfile(save_path) and os.path.getsize(save_path) > 0:
            return 'skip'
        os.makedirs(os.path.dirname(save_path) or '.', exist_ok=True)
        total = cls._probe_size(url, referer)
        tmp = save_path + '.part'
        meta_path = tmp + '.meta'
        if total <= 0:
            # 拿不到大小 → 单线程顺序下载
            return cls._download_seq(url, save_path, referer, progress_cb, stop_check,
                                     limiter=limiter)
        # 分块表（从 meta 恢复）
        pieces = []
        try:
            if os.path.isfile(meta_path) and os.path.getsize(tmp) == total:
                with open(meta_path, encoding='utf-8') as f:
                    meta = json.load(f)
                if meta.get('url_size') == total:
                    pieces = [(int(a), int(b)) for a, b in meta.get('done') or []]
        except Exception:
            pieces = []
        # 续传绝不能清空已有内容：'wb' 会把之前下载好的块抹成全零，
        # 但下面 todo 已按 pieces 跳过这些块 -> 输出文件出现大片 0x00 却报成功。
        resume = bool(pieces) and os.path.isfile(tmp) and os.path.getsize(tmp) == total
        with open(tmp, 'r+b' if resume else 'wb') as f:
            if not resume:
                f.truncate(total)
            else:
                f.seek(0, os.SEEK_END)
        threads = max(1, int(threads))
        chunk = max(1024 * 1024, min(8 * 1024 * 1024, total // (threads * 4) or total))
        blocks = []
        pos = 0
        while pos < total:
            end = min(pos + chunk, total) - 1
            blocks.append((pos, end))
            pos = end + 1
        done_blocks = []
        lock = threading.Lock()
        bytes_lock = threading.Lock()
        done_bytes = [0]
        err = [None]
        stop_flag = threading.Event()

        # 已完成块（续传）
        for b in blocks:
            if b in pieces:
                done_blocks.append(b)
                done_bytes[0] += b[1] - b[0] + 1
        todo = [b for b in blocks if b not in pieces]

        def worker(b):
            if stop_flag.is_set():
                return
            if stop_check and stop_check():
                stop_flag.set()
                return
            start, end = b
            last_err = None
            for attempt in range(retries):
                try:
                    req = urllib.request.Request(url)
                    for k, v in _headers(referer).items():
                        req.add_header(k, v)
                    req.add_header('Range', 'bytes=%d-%d' % (start, end))
                    resp = urllib.request.urlopen(req, timeout=30)
                    fh = open(tmp, 'r+b')
                    fh.seek(start)
                    got = 0
                    last_t = time.time()
                    try:
                        while got < end - start + 1:
                            if stop_flag.is_set() or (stop_check and stop_check()):
                                stop_flag.set()
                                raise Cancelled()
                            buf = resp.read(262144)
                            if not buf:
                                break
                            if len(buf) >= BLOCK_ALIVE_BYTES:
                                last_t = time.time()
                            elif time.time() - last_t > BLOCK_STALL_SECS:
                                raise IOError(
                                    '传输停滞 %d 秒（慢速滴流），本块重试'
                                    % BLOCK_STALL_SECS)
                            fh.write(buf)
                            got += len(buf)
                            with bytes_lock:
                                done_bytes[0] += len(buf)
                                cur_bytes = done_bytes[0]
                            if limiter:
                                limiter.consume(len(buf))
                            if progress_cb:
                                progress_cb(cur_bytes, total)
                    finally:
                        fh.close()
                        resp.close()
                    if got < end - start + 1:
                        raise IOError('块不完整 %d/%d' % (got, end - start + 1))
                    with lock:
                        done_blocks.append(b)
                    return
                except Cancelled:
                    stop_flag.set()
                    return
                except Exception as e:
                    last_err = e
                    time.sleep(1.2 * (attempt + 1))
            err[0] = last_err

        # 固定 worker 池：旧实现每块起一个线程再轮询存活数量，
        # 1000+ 块时会创建上千个 Thread 对象、每次判断都遍历整张表（O(n²)）。
        work_q = queue.Queue()
        for b in todo:
            work_q.put(b)

        def _pump():
            while True:
                try:
                    b = work_q.get_nowait()
                except queue.Empty:
                    return
                if stop_flag.is_set():
                    return
                worker(b)

        n_workers = max(1, min(int(threads), max(1, len(todo))))
        pool = [threading.Thread(target=_pump, daemon=True) for _ in range(n_workers)]
        for t in pool:
            t.start()
        for t in pool:
            t.join()
        if stop_flag.is_set():
            try:
                with open(meta_path, 'w', encoding='utf-8') as f:
                    json.dump({'url_size': total, 'done': done_blocks,
                               'time': time.time()}, f)
            except Exception as e:
                diag_exc('download_file:写入文件', e)
            raise Cancelled()
        if err[0] is not None:
            try:
                with open(meta_path, 'w', encoding='utf-8') as f:
                    json.dump({'url_size': total, 'done': done_blocks,
                               'time': time.time()}, f)
            except Exception as e:
                diag_exc('download_file:写入文件', e)
            raise BiliError('下载失败：%s' % err[0])
        if len(done_blocks) < len(blocks):
            raise BiliError('下载未完成（%d/%d 块）' % (len(done_blocks), len(blocks)))
        try:
            os.replace(tmp, save_path)
            if os.path.isfile(meta_path):
                os.remove(meta_path)
        except Exception as e:
            raise BiliError('写入文件失败：%s' % e)
        return 'ok'

    @classmethod
    def _download_seq(cls, url, save_path, referer=REFERER, progress_cb=None,
                      stop_check=None, limiter=None):
        tmp = save_path + '.part'
        got = 0
        last = time.time()
        with urllib.request.urlopen(_req(url, referer), timeout=30) as resp, open(tmp, 'wb') as f:
            total = int(resp.headers.get('Content-Length') or 0)
            while True:
                if stop_check and stop_check():
                    raise Cancelled()
                buf = resp.read(262144)
                if not buf:
                    break
                f.write(buf)
                got += len(buf)
                if limiter:
                    limiter.consume(len(buf))
                if progress_cb:
                    progress_cb(got, total or got)
        os.replace(tmp, save_path)
        return 'ok'

    # ---------------- 附属文件 ----------------

    def fetch_cover(self, url, save_path):
        """封面原图（去掉 @ 参数）"""
        if not url:
            return None
        clean = re.sub(r'@[^/]*$', '', url)
        if not clean.startswith('http'):
            clean = 'https:' + clean
        try:
            code, body, hdr = self._get(clean, binary=True)
            ext = '.jpg'
            ct = (hdr.get('Content-Type') or '').lower()
            if 'png' in ct:
                ext = '.png'
            elif 'webp' in ct:
                ext = '.webp'
            elif 'avif' in ct:
                ext = '.avif'
            path = os.path.splitext(save_path)[0] + ext
            with open(path, 'wb') as f:
                f.write(body)
            return path
        except Exception:
            return None

    def fetch_danmaku_xml(self, cid, save_path):
        """弹幕 XML（评论接口返回 deflate/gzip，已由 _get 解压）"""
        try:
            code, body, hdr = self._get('https://comment.bilibili.com/%d.xml' % int(cid),
                                        binary=True)
            if not body:
                return None
            if not body.lstrip().startswith(b'<'):
                return None
            with open(save_path, 'wb') as f:
                f.write(body)
            return save_path
        except Exception:
            return None

    def fetch_subtitle(self, bvid, cid, save_path, aid=None):
        """字幕：优先中文，转 SRT"""
        try:
            url = (API + '/x/player/wbi/v2?bvid=%s&cid=%s' % (bvid, cid)) if bvid else (
                API + '/x/player/wbi/v2?aid=%s&cid=%s' % (aid, cid))
            d = self._api(url, referer='https://www.bilibili.com/video/%s' % (bvid or ''))
            subs = ((d.get('data') or {}).get('subtitle') or {}).get('subtitles') or []
            if not subs:
                return None
            pick = None
            for s in subs:
                if s.get('lan') in ('ai-zh', 'zh-CN', 'zh-Hans'):
                    pick = s
                    break
            pick = pick or subs[0]
            su = pick.get('subtitle_url') or ''
            if su.startswith('//'):
                su = 'https:' + su
            if not su:
                return None
            code, text, _ = self._get(su)
            data = json.loads(text)
            body = data.get('body') or []
            if not body:
                return None
            lines = []
            for i, item in enumerate(body, 1):
                lines.append(str(i))
                lines.append('%s --> %s' % (_srt_ts(item.get('from', 0)),
                                            _srt_ts(item.get('to', 0))))
                lines.append(str(item.get('content') or '').strip())
                lines.append('')
            with open(save_path, 'w', encoding='utf-8') as f:
                f.write('\n'.join(lines))
            return save_path
        except Exception:
            return None

    # ---------------- 合并 ----------------

    @staticmethod
    def merge(video_path, audio_path, out_path, container='mp4', extra_inputs=None):
        """ffmpeg 无损封装。返回 (ok, msg)"""
        ff = find_ffmpeg()
        if not ff:
            return False, '找不到 ffmpeg'
        cmd = [ff, '-y']
        idx = 0
        v_idx = a_idx = None
        if video_path:
            cmd += ['-i', video_path]
            v_idx = idx
            idx += 1
        if audio_path:
            cmd += ['-i', audio_path]
            a_idx = idx
            idx += 1
        for extra in (extra_inputs or []):
            cmd += ['-i', extra]
            idx += 1
        if v_idx is not None:
            cmd += ['-map', '%d:v:0' % v_idx]
        if a_idx is not None:
            cmd += ['-map', '%d:a:0' % a_idx]
        cmd += ['-c', 'copy']
        if container == 'mkv' or os.path.splitext(out_path)[1].lower() == '.mkv':
            cmd += ['-f', 'matroska']
        else:
            cmd += ['-movflags', '+faststart', '-f', 'mp4']
        # 先写 .merging 再改名：合并中途被打断时目标文件不会出现，
        # 否则“文件存在且非空就跳过”会把半截 mp4 当成已完成。
        tmp_out = out_path + '.merging'
        cmd += [tmp_out]
        try:
            flags = 0
            if os.name == 'nt':
                flags = subprocess.CREATE_NO_WINDOW
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               creationflags=flags, timeout=1800)
            if p.returncode != 0:
                msg = p.stdout.decode('utf-8', 'replace')[-300:]
                try:
                    if os.path.exists(tmp_out):
                        os.remove(tmp_out)
                except OSError as e:
                    diag_exc('merge:删除文件', e)
                return False, '合并失败：' + msg.replace('\n', ' ')
            try:
                os.replace(tmp_out, out_path)
            except OSError as e:
                return False, '写入成品失败：%s' % e
            return True, 'ok'
        except Exception as e:
            try:
                if os.path.exists(tmp_out):
                    os.remove(tmp_out)
            except OSError as e:
                diag_exc('merge:删除文件', e)
            return False, '合并异常：%s' % e


def _req(url, referer):
    req = urllib.request.Request(url)
    for k, v in _headers(referer).items():
        req.add_header(k, v)
    return req


def _srt_ts(sec):
    try:
        sec = float(sec)
    except Exception:
        sec = 0.0
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = int(sec % 60)
    ms = int((sec - int(sec)) * 1000)
    return '%02d:%02d:%02d,%03d' % (h, m, s, ms)


# --------------------------------------------------------------------------
# 选流
# --------------------------------------------------------------------------

def pick_video(streams, want_qn=0, want_codec='auto'):
    """按画质 + 编码偏好选流。want_qn=0 表示最高画质"""
    vids = streams.get('videos') or []
    if not vids:
        return None
    ids = sorted({v['id'] for v in vids}, reverse=True)
    target = want_qn or ids[0]
    if target not in ids:
        lower = [i for i in ids if i <= target]
        target = lower[0] if lower else ids[-1]
    cand = [v for v in vids if v['id'] == target]
    if want_codec and want_codec != 'auto':
        prefer = [v for v in cand if v['codec'] == want_codec]
        if prefer:
            cand = prefer
    order = {'hevc': 0, 'avc': 1, 'av1': 2}
    cand.sort(key=lambda v: order.get(v['codec'], 9))
    return cand[0]


def pick_audio(streams, want_id=0):
    auds = streams.get('audios') or []
    if not auds:
        return None
    if want_id:
        for a in auds:
            if a.get('id') == want_id:
                return a
    return max(auds, key=lambda a: a.get('bandwidth') or 0)


def estimate_size(bandwidth, duration):
    try:
        return int(float(bandwidth) * float(duration) / 8)
    except Exception:
        return 0