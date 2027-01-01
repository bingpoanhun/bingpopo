"""B 站接口客户端与下载内核（纯 Python 标准库 + ffmpeg）。

提供：
  * Cookie 读写、扫码登录（qrcode generate / poll）、登录态查询
  * WBI 签名接口：UP 主投稿列表、分 P 列表、收藏夹内容
  * DASH 流列表获取与选流（``pick_video`` / ``pick_audio``）
  * 多线程分块下载、断点续传、自动重试
  * ffmpeg 无损封装（``BiliClient.merge``）
  * 附属内容：封面原图、弹幕 XML、字幕 JSON→SRT

协议基准：2026-10 实测可用的公开 Web 接口；老 playurl 接口无需 WBI 签名。
"""
from __future__ import annotations

import base64
import hashlib
import http.cookiejar
import json
import logging
import math
import os
import queue
import random
import re
import shutil
import string
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

log = logging.getLogger(__name__)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

API = "https://api.bilibili.com"
REFERER = "https://www.bilibili.com/"

# 画质 id → 文本
QN_TEXT = {
    127: "8K", 126: "杜比视界", 125: "HDR", 120: "4K", 116: "1080P60",
    112: "1080P+", 80: "1080P", 74: "720P60", 64: "720P", 32: "480P",
    16: "360P", 6: "240P",
}
# 音质 id → 文本
AQ_TEXT = {30216: "64K", 30232: "132K", 30280: "192K",
           30250: "杜比全景声", 30251: "Hi-Res 无损", 30380: "杜比"}
CODEC_TEXT = {"avc": "AVC (H.264)", "hevc": "HEVC (H.265)", "av1": "AV1"}
AUDIO_ORDER = [30280, 30232, 30216]

# WBI 签名重排表（B 站前端固定表）
MIXIN_TAB = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43,
             5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16,
             24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59,
             6, 63, 57, 62, 11, 36, 20, 34, 44, 52]

# 单块连续多久没有「正常大小的数据」就算停滞（慢速滴流）；
# socket 超时抓不到滴流（每次都有几个字节），只能自己卡这个闸。
BLOCK_STALL_SECS = 45
BLOCK_ALIVE_BYTES = 4096


class BiliError(Exception):
    """通用接口/下载错误。"""


class RateLimited(BiliError):
    """风控/限流（-352、412、HTML 拦截页）。"""


class LoginRequired(BiliError):
    """需要登录。"""


class Cancelled(Exception):
    """任务被取消（stop_check 触发）。"""


class RateLimiter:
    """全局下载限速（简化令牌桶，所有线程共享一个速率）。"""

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
        return "%.2f GB" % (n / 1024 ** 3)
    if n >= 1024 ** 2:
        return "%.1f MB" % (n / 1024 ** 2)
    if n >= 1024:
        return "%.0f KB" % (n / 1024)
    return "%d B" % n


def fmt_duration(sec):
    try:
        sec = int(sec or 0)
    except Exception:
        return "—"
    if sec <= 0:
        return "—"
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if h:
        return "%d:%02d:%02d" % (h, m, s)
    return "%d:%02d" % (m, s)


def sanitize_filename(name, maxlen=120):
    """Windows 文件名清洗：非法字符、控制字符、首尾空格点。"""
    name = str(name or "").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    name = re.sub(r'[\\/:*?"<>|]', "_", name)
    name = "".join(ch for ch in name if ord(ch) >= 32)
    name = re.sub(r"\s{2,}", " ", name).strip(" .")
    if len(name) > maxlen:
        name = name[:maxlen].rstrip(" .")
    return name or "untitled"


def fmt_template(tpl, ctx):
    """模板替换：支持 ``{key}`` 与 ``{key:spec}``（如 ``{p:02d}``）；未知占位符替换为空串。"""
    def repl(m):
        key, spec = m.group(1), m.group(2)
        if key not in ctx:
            return ""
        val = ctx[key]
        if spec:
            try:
                return format(val, spec)
            except (TypeError, ValueError):
                return str(val)
        return str(val)

    return _PLACEHOLDER_RE.sub(repl, str(tpl or ""))


_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)(?::([^{}]*))?\}")


def find_ffmpeg():
    """定位 ffmpeg：环境变量 BINGPOPO_FFMPEG 优先，其次 PATH。"""
    env = os.environ.get("BINGPOPO_FFMPEG")
    if env and os.path.isfile(env):
        return env
    return shutil.which("ffmpeg")


# --------------------------------------------------------------------------
# 音频模式：输出格式与扩展名（AAC→.m4a / FLAC→.flac / 杜比 ec-3→.m4a）
# --------------------------------------------------------------------------

# 音频模式可选输出格式：m4a（默认，原流直存）/ mp3（libmp3lame 320k）/ flac（无损）
AUDIO_FORMATS = ("m4a", "mp3", "flac")


def normalize_audio_format(value):
    """配置值 → 小写格式名；未知/空回退默认 m4a。"""
    fmt = str(value or "").strip().lower()
    return fmt if fmt in AUDIO_FORMATS else "m4a"


def audio_codec_kind(codecs):
    """把 DASH 音轨 codecs 字符串归类：aac / flac / ec-3（杜比）。未知按 aac。"""
    c = str(codecs or "").strip().lower()
    if c.startswith("flac"):
        return "flac"
    if "ec-3" in c or "eac3" in c or c.startswith("ac-3"):
        return "ec-3"
    return "aac"


def audio_ext_for(codecs, audio_format="m4a"):
    """按音轨 codecs + 输出格式决定落盘扩展名。

    * 原流是 FLAC（Hi-Res 无损）：m4a / flac 档都直接落 ``.flac``（不重编码）；
    * 杜比（ec-3）：``.m4a``（ec-3 放 MP4 容器合法），m4a 档原样直存；
    * 其余 AAC：m4a 档 ``.m4a``；mp3 档 ``.mp3``；flac 档 ``.flac``。
    """
    fmt = normalize_audio_format(audio_format)
    if fmt == "m4a":
        return ".flac" if audio_codec_kind(codecs) == "flac" else ".m4a"
    return ".%s" % fmt


def audio_out_format(codecs, audio_format="m4a"):
    """最终文件格式标签（m4a / flac / mp3），写进 info.json 的 stream.audio.format。"""
    return audio_ext_for(codecs, audio_format).lstrip(".")


def audio_needs_transcode(codecs, audio_format="m4a"):
    """该音轨落到目标格式是否需要 ffmpeg 重编码。"""
    fmt = normalize_audio_format(audio_format)
    kind = audio_codec_kind(codecs)
    if fmt == "m4a":
        return False                      # 原流直存（AAC / ec-3 → .m4a，FLAC → .flac）
    if fmt == "flac":
        return kind != "flac"             # 源已是 FLAC 就不再编码
    return True                           # mp3 一定重编码（libmp3lame 320k）


def _headers(referer=REFERER):
    try:
        u = urllib.parse.urlsplit(referer or "")
        origin = ("%s://%s" % (u.scheme, u.netloc)
                  if u.scheme and u.netloc else "https://www.bilibili.com")
    except ValueError:
        origin = "https://www.bilibili.com"
    return {
        "User-Agent": UA,
        "Referer": referer,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Origin": origin,
    }


def _web_dm_params():
    """Web 前端访问空间接口时附带的反爬指纹参数（未登录必需）。

    B 站 /x/space/wbi/arc/search 对未登录请求会校验 dm_* 参数，
    只带 WBI 签名会被判为风险流量（-352 / HTTP 412）。
    数值分布仿照 yt-dlp 对 bili-user-fingerprint 的还原。
    """
    def _b64(lo, hi):
        s = "".join(random.choices(string.printable, k=random.randint(lo, hi)))
        return base64.b64encode(s.encode())[:-2].decode()

    w, h = random.choice([(1920, 1080), (1366, 768), (1536, 864),
                          (1280, 720), (2560, 1440), (1440, 900), (1600, 900)])
    rnd, rnd2 = math.floor(114 * random.random()), math.floor(514 * random.random())
    top = random.randint(0, 100)
    return {
        "dm_img_list": "[]",
        "dm_img_str": _b64(16, 64),
        "dm_cover_img_str": _b64(32, 128),
        "dm_img_inter": json.dumps({
            "ds": [],
            "wh": [2 * w + 2 * h + 3 * rnd, 4 * w - h + rnd, rnd],
            "of": [3 * top + rnd2, 4 * top + 2 * rnd2, rnd2],
        }, separators=(",", ":")),
    }


def _req(url, referer):
    req = urllib.request.Request(url)
    for k, v in _headers(referer).items():
        req.add_header(k, v)
    return req


# --------------------------------------------------------------------------
# 客户端
# --------------------------------------------------------------------------

class BiliClient:
    def __init__(self, cookie_path=None):
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cj))
        self.cookie_path = cookie_path
        self.nick = None
        self.mid = None
        self.vip = 0
        self._lock = threading.Lock()
        self._wbi_key = ""
        self._fp_done = False

    # ---------------- 底层 ----------------

    def _get(self, url, referer=REFERER, timeout=25, binary=False, expect_html=False):
        req = urllib.request.Request(url)
        for k, v in _headers(referer).items():
            req.add_header(k, v)
        try:
            resp = self.opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code == 412:
                raise RateLimited("接口返回 412（需要签名/风控），稍后再试")
            if e.code in (403, 451):
                raise BiliError("无权限访问（可能地区限制）HTTP %s" % e.code)
            raise
        body = resp.read()
        headers = resp.headers
        code = resp.getcode()
        enc = (headers.get("Content-Encoding") or "").lower()
        if enc == "deflate":
            try:
                body = zlib.decompress(body, -15)
            except Exception:
                try:
                    body = zlib.decompress(body)
                except Exception:
                    pass
        elif enc == "gzip":
            import gzip
            try:
                body = gzip.decompress(body)
            except Exception:
                pass
        if binary:
            return code, body, headers
        text = body.decode("utf-8", "replace")
        if not expect_html and text[:300].lstrip().startswith("<"):
            raise RateLimited("接口返回 HTML（风控拦截页），稍等几分钟再试")
        return code, text, headers

    def _api(self, url, referer=REFERER, allow_codes=()):
        """请求 JSON 接口。

        ``allow_codes``：额外视为可接受的非 0 返回码，返回原始 dict 而不抛错。
        仅用于「业务上仍可继续」的场景，例如未登录时 nav 返回 -101 但
        ``data.wbi_img`` 仍在（公开接口签名需要它）。
        """
        with self._lock:
            code, text, _ = self._get(url, referer=referer)
        try:
            d = json.loads(text)
        except Exception:
            raise BiliError("接口返回无法解析（可能被限流）")
        rc = d.get("code")
        if rc == -352:
            raise RateLimited("触发风控（-352），请等 5~10 分钟再试")
        if rc in allow_codes:
            return d
        if rc in (-101, -400) and "登录" in str(d.get("message")):
            raise LoginRequired(d.get("message") or "需要登录")
        if rc != 0:
            raise BiliError("接口错误 code=%s %s" % (rc, d.get("message") or ""))
        return d

    # ---------------- cookie ----------------

    def _set_cookie(self, name, value, domain=".bilibili.com"):
        ck = http.cookiejar.Cookie(
            version=0, name=name, value=value, port=None, port_specified=False,
            domain=domain, domain_specified=True,
            domain_initial_dot=domain.startswith("."),
            path="/", path_specified=True, secure=True, expires=None,
            discard=False, comment=None, comment_url=None, rest={},
            rfc2109=False)
        self.cj.set_cookie(ck)

    def load_cookies(self, path=None):
        path = path or self.cookie_path
        if not path or not os.path.isfile(path):
            return False
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            log.debug("读取 cookie 文件失败 %s: %s", path, e)
            return False
        if isinstance(data, dict):
            data = data.get("cookies") or []
        n = 0
        for item in data:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            value = item.get("value")
            if not name:
                continue
            dom = item.get("domain") or ".bilibili.com"
            try:
                self._set_cookie(name, value, dom)
                n += 1
            except Exception as e:
                log.debug("设置 cookie 失败 %r: %s", name, e)
        return n > 0

    def save_cookies(self, path=None):
        path = path or self.cookie_path
        if not path:
            return
        out = []
        for ck in self.cj:
            if "bilibili" not in (ck.domain or ""):
                continue
            out.append({"name": ck.name, "value": ck.value,
                        "domain": ck.domain, "path": ck.path or "/"})
        try:
            d = os.path.dirname(path)
            if d:
                os.makedirs(d, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=1)
        except Exception as e:
            log.warning("保存 cookie 失败 %s: %s", path, e)

    def fetch_fingerprint(self):
        """buvid3 / buvid4 + 主站访问（降低触发风控的概率）。"""
        try:
            d = self._api(API + "/x/frontend/finger/spi")
            data = d.get("data") or {}
            if data.get("b_3"):
                self._set_cookie("buvid3", data["b_3"])
            if data.get("b_4"):
                self._set_cookie("buvid4", data["b_4"])
        except Exception as e:
            log.debug("取风控指纹失败: %s", e)
        try:
            self._get("https://www.bilibili.com/", expect_html=True)
        except Exception as e:
            log.debug("取风控指纹(主站访问)失败: %s", e)

    def get_nav(self):
        """登录态：未登录返回 None。"""
        try:
            d = self._api(API + "/x/web-interface/nav")
        except BiliError as e:
            log.debug("nav 请求失败: %s", e)
            return None
        data = d.get("data") or {}
        if not data.get("isLogin"):
            return None
        self.nick = data.get("uname")
        self.mid = data.get("mid")
        self.vip = data.get("vipStatus") or 0
        return data

    # ---------------- 扫码登录 ----------------

    def fetch_qr(self):
        """申请登录二维码，返回 (二维码内容 URL, qrcode_key)。"""
        self.fetch_fingerprint()
        d = self._api("https://passport.bilibili.com/x/passport-login/web/qrcode/generate")
        data = d.get("data") or {}
        url, key = data.get("url"), data.get("qrcode_key")
        if not (url and key):
            raise BiliError("二维码接口返回异常")
        return url, key

    def poll_qr(self, key):
        """轮询扫码状态：返回 (状态, 提示)。

        状态：waiting / scanned / expired / confirmed。
        确认成功时会保存 cookie 并刷新登录信息。
        """
        d = self._api("https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
                      "?qrcode_key=" + urllib.parse.quote(key))
        data = d.get("data") or {}
        code = data.get("code")
        if code == 0:
            jump = data.get("url") or ""
            if jump:
                try:
                    self._get(jump)
                except Exception as e:
                    log.debug("登录跳转访问失败: %s", e)
            self.save_cookies()
            self.get_nav()
            return "confirmed", "登录成功"
        if code == 86090:
            return "scanned", "已扫码，请在手机上确认"
        if code == 86038:
            return "expired", "二维码已失效"
        return "waiting", "请用手机 B 站扫码"

    # ---------------- WBI 签名 / UP 主空间 ----------------

    def _ensure_fingerprint(self):
        """无 buvid3 时补一次风控指纹（未登录+新数据目录调 WBI 接口否则容易 412/-352）。"""
        if self._fp_done:
            return
        self._fp_done = True
        if any(ck.name == "buvid3" for ck in self.cj):
            return
        self.fetch_fingerprint()

    def _load_wbi_key(self):
        if self._wbi_key:
            return self._wbi_key
        self._ensure_fingerprint()
        # 未登录时 nav 返回 code=-101（账号未登录），但 data.wbi_img 仍在。
        # 公开接口（UP 主空间投稿 get_space_videos 等 WBI 签名接口）不需要登录，
        # 所以这里放行 -101，只从 data.wbi_img 取密钥；真正没有 wbi_img 才报错。
        d = self._api(API + "/x/web-interface/nav", allow_codes=(-101,))
        rc = d.get("code")
        w = (d.get("data") or {}).get("wbi_img") or {}
        img = (w.get("img_url") or "").rsplit("/", 1)[-1].split(".")[0]
        sub = (w.get("sub_url") or "").rsplit("/", 1)[-1].split(".")[0]
        if not img or not sub or len(img) + len(sub) < 64:
            if rc in (-101, -400):
                raise LoginRequired(d.get("message") or "需要登录")
            raise BiliError("获取 WBI 签名密钥失败（nav code=%s %s）"
                            % (rc, d.get("message") or ""))
        self._wbi_key = "".join((img + sub)[i] for i in MIXIN_TAB)[:32]
        return self._wbi_key

    def _api_wbi(self, url, params, referer=REFERER, retries=4):
        """带 WBI 签名的 GET。

        未登录访问空间接口时 B 站风控偶发 HTTP 412 / code -352，这里短暂等待后重试
        （每次重试重新生成 wts 与签名）。
        """
        attempts = max(1, int(retries))
        last = None
        for attempt in range(attempts):
            key = self._load_wbi_key()
            p = {}
            for k, v in params.items():
                s = str(v)
                p[k] = "".join(ch for ch in s if ch not in "!'()*")
            p["wts"] = int(time.time())
            q = urllib.parse.urlencode(sorted(p.items()))
            p["w_rid"] = hashlib.md5((q + key).encode()).hexdigest()
            full = url + "?" + urllib.parse.urlencode(sorted(p.items()))
            try:
                return self._api(full, referer=referer)
            except RateLimited as e:
                last = e
                if attempt + 1 >= attempts:
                    raise
                wait = 1.5 * (attempt + 1)
                log.debug("WBI 接口触发风控，%.1fs 后重试（%d/%d）：%s",
                          wait, attempt + 1, attempts, e)
                time.sleep(wait)
        raise last

    @staticmethod
    def _len_to_sec(txt):
        try:
            parts = [int(x) for x in str(txt).split(":")]
            sec = 0
            for x in parts:
                sec = sec * 60 + x
            return sec
        except Exception:
            return 0

    def get_space_videos(self, mid, pn=1, ps=30, order="pubdate", keyword=""):
        """UP 主空间投稿（WBI 签名 + Web 指纹参数，未登录可用）。

        ``order``: pubdate（最新）/ click / stow。
        """
        params = {"mid": int(mid), "ps": int(ps), "pn": int(pn),
                  "order": order, "platform": "web", "tid": 0,
                  "keyword": keyword or "",
                  "web_location": "333.1387", "special_type": "", "index": 0}
        params.update(_web_dm_params())
        d = self._api_wbi(API + "/x/space/wbi/arc/search", params,
                          referer="https://space.bilibili.com/%s/video" % mid)
        data = d.get("data") or {}
        lst = data.get("list") or {}
        vlist = lst.get("vlist") or []
        page = data.get("page") or {}
        out = []
        for v in vlist:
            out.append({
                "bvid": v.get("bvid") or "",
                "aid": v.get("aid") or 0,
                "title": re.sub(r"<[^>]+>", "", v.get("title") or ""),
                "cover": (v.get("pic") or "").replace("http://", "https://", 1),
                "duration": self._len_to_sec(v.get("length") or 0),
                "up": v.get("author") or "",
                "up_id": int(mid),
                "play": v.get("play") or 0,
                "created": v.get("created") or 0,
            })
        return {"items": out, "count": page.get("count") or 0,
                "pn": int(pn), "ps": int(ps)}

    # ---------------- 分 P / 收藏夹 ----------------

    def get_pagelist(self, bvid=None, aid=None):
        """分 P 列表（收藏夹、空间投稿只有 bvid 时用来补 cid）。"""
        q = ("bvid=" + bvid) if bvid else ("aid=%d" % aid)
        d = self._api(API + "/x/player/pagelist?" + q,
                      referer="https://www.bilibili.com/video/" + (bvid or ("av%d" % aid)))
        out = []
        for i, p in enumerate(d.get("data") or [], 1):
            out.append({"index": p.get("page") or i, "cid": p.get("cid"),
                        "title": p.get("part") or ("P%d" % i),
                        "duration": p.get("duration") or 0})
        return out

    def get_fav_items(self, media_id, pn=1, ps=20, keyword="", order="mtime"):
        """收藏夹内容（默认按收藏时间倒序）。"""
        url = (API + "/x/v3/fav/resource/list?media_id=%s&pn=%d&ps=%d"
               "&platform=web&order=%s&type=0&tid=0" % (media_id, pn, ps, order))
        if keyword:
            url += "&keyword=" + urllib.parse.quote(keyword)
        d = self._api(url)
        data = d.get("data") or {}
        out = []
        for m in data.get("medias") or []:
            up = m.get("upper") or {}
            out.append({
                "aid": m.get("id"),
                "bvid": m.get("bvid") or m.get("bv_id"),
                "title": m.get("title") or "",
                "cover": (m.get("cover") or "").replace("http://", "https://", 1),
                "duration": m.get("duration") or 0,
                "pubdate": m.get("pubtime") or m.get("ctime") or 0,
                "up": up.get("name") or "",
                "up_mid": up.get("mid") or 0,
                "intro": m.get("intro") or "",
            })
        info = data.get("info") or {}
        return {
            "items": out,
            "has_more": bool(data.get("has_more")),
            "title": info.get("title") or "",
            "total": info.get("media_count") or 0,
        }

    # ---------------- 播放流 ----------------

    def get_streams(self, bvid=None, cid=None, ep_id=None, aid=None):
        """取 DASH 全部可用流（不选，交给 pick_video/pick_audio）。"""
        if ep_id:
            url = (API + "/pgc/player/web/playurl?ep_id=%s&cid=%s"
                   "&qn=127&fnval=4048&fnver=0&fourk=1" % (ep_id, cid))
            ref = "https://www.bilibili.com/bangumi/play/ep%s" % ep_id
        else:
            q = ("bvid=" + bvid) if bvid else ("avid=%d" % aid)
            url = (API + "/x/player/playurl?%s&cid=%s"
                   "&qn=127&fnval=4048&fnver=0&fourk=1" % (q, cid))
            ref = "https://www.bilibili.com/video/" + (bvid or ("av%d" % aid))
        d = self._api(url, referer=ref)
        data = d.get("data") or d.get("result") or {}
        dash = data.get("dash") or {}
        videos = []
        for v in dash.get("video") or []:
            codecs = v.get("codecs") or ""
            codec = "hevc" if codecs.startswith(("hev", "hvc")) else (
                "av1" if codecs.startswith("av01") else "avc")
            videos.append({
                "id": v.get("id"),
                "codec": codec,
                "codecs": codecs,
                "width": v.get("width"),
                "height": v.get("height"),
                "fps": v.get("frameRate") or v.get("fps") or "",
                "bandwidth": v.get("bandwidth") or 0,
                "url": v.get("baseUrl") or v.get("base_url") or "",
                "backup": (v.get("backupUrl") or v.get("backup_url") or [])[:1],
                "size": v.get("size") or 0,
            })
        audios = []
        all_audios = list(dash.get("audio") or [])
        dolby = dash.get("dolby") or {}
        if isinstance(dolby, dict):
            all_audios += list(dolby.get("audio") or [])
        for a in all_audios:
            if not isinstance(a, dict):
                continue
            audios.append({
                "id": a.get("id"),
                "bandwidth": a.get("bandwidth") or 0,
                "codecs": a.get("codecs") or "",
                "url": a.get("baseUrl") or a.get("base_url") or "",
            })
        # durl 回退（老视频/无 DASH）
        durl = data.get("durl") or []
        accept = data.get("accept_quality") or []
        support = data.get("support_formats") or []
        return {
            "videos": videos,
            "audios": audios,
            "durl": durl[0].get("url") if durl else "",
            "durl_size": durl[0].get("size") if durl else 0,
            "accept_quality": accept,
            "support": [{"id": f.get("quality"),
                         "desc": f.get("new_description") or f.get("display_desc")}
                        for f in support],
            "duration": data.get("timelength", 0) // 1000 if data.get("timelength") else 0,
        }

    # ---------------- 下载 ----------------

    @staticmethod
    def _probe_size(url, referer=REFERER):
        try:
            req = urllib.request.Request(url)
            for k, v in _headers(referer).items():
                req.add_header(k, v)
            req.add_header("Range", "bytes=0-0")
            resp = urllib.request.urlopen(req, timeout=20)
            cr = resp.headers.get("Content-Range") or ""
            resp.close()
            m = re.search(r"/(\d+)$", cr)
            if m:
                return int(m.group(1))
        except Exception as e:
            log.debug("探测文件大小(Range)失败: %s", e)
        try:
            req = urllib.request.Request(url, method="HEAD")
            for k, v in _headers(referer).items():
                req.add_header(k, v)
            resp = urllib.request.urlopen(req, timeout=20)
            n = int(resp.headers.get("Content-Length") or 0)
            resp.close()
            return n
        except Exception as e:
            log.debug("探测文件大小(HEAD)失败: %s", e)
            return 0

    @classmethod
    def download_file(cls, url, save_path, threads=8, referer=REFERER,
                      progress_cb=None, stop_check=None, retries=3, limiter=None):
        """多线程分块下载（断点续传）。返回 'ok' / 'skip'；取消抛 Cancelled。"""
        if os.path.isfile(save_path) and os.path.getsize(save_path) > 0:
            return "skip"
        os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
        total = cls._probe_size(url, referer)
        tmp = save_path + ".part"
        meta_path = tmp + ".meta"
        if total <= 0:
            # 拿不到大小 → 单线程顺序下载
            return cls._download_seq(url, save_path, referer, progress_cb, stop_check,
                                     limiter=limiter)
        # 分块表（从 meta 恢复）
        pieces = []
        try:
            if os.path.isfile(meta_path) and os.path.getsize(tmp) == total:
                with open(meta_path, encoding="utf-8") as f:
                    meta = json.load(f)
                if meta.get("url_size") == total:
                    pieces = [(int(a), int(b)) for a, b in meta.get("done") or []]
        except Exception as e:
            log.debug("读取断点元数据失败: %s", e)
            pieces = []
        # 续传绝不能清空已有内容：'wb' 会把之前下载好的块抹成全零，
        # 但下面 todo 已按 pieces 跳过这些块 -> 输出文件出现大片 0x00 却报成功。
        resume = bool(pieces) and os.path.isfile(tmp) and os.path.getsize(tmp) == total
        with open(tmp, "r+b" if resume else "wb") as f:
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
                    req.add_header("Range", "bytes=%d-%d" % (start, end))
                    resp = urllib.request.urlopen(req, timeout=30)
                    fh = open(tmp, "r+b")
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
                                    "传输停滞 %d 秒（慢速滴流），本块重试"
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
                        raise IOError("块不完整 %d/%d" % (got, end - start + 1))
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

        # 固定 worker 池（而不是每块起一个线程）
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
                with open(meta_path, "w", encoding="utf-8") as f:
                    json.dump({"url_size": total, "done": done_blocks,
                               "time": time.time()}, f)
            except Exception as e:
                log.debug("写入断点元数据失败: %s", e)
            raise Cancelled()
        if err[0] is not None:
            try:
                with open(meta_path, "w", encoding="utf-8") as f:
                    json.dump({"url_size": total, "done": done_blocks,
                               "time": time.time()}, f)
            except Exception as e:
                log.debug("写入断点元数据失败: %s", e)
            raise BiliError("下载失败：%s" % err[0])
        if len(done_blocks) < len(blocks):
            raise BiliError("下载未完成（%d/%d 块）" % (len(done_blocks), len(blocks)))
        try:
            os.replace(tmp, save_path)
            if os.path.isfile(meta_path):
                os.remove(meta_path)
        except Exception as e:
            raise BiliError("写入文件失败：%s" % e)
        return "ok"

    @classmethod
    def _download_seq(cls, url, save_path, referer=REFERER, progress_cb=None,
                      stop_check=None, limiter=None):
        tmp = save_path + ".part"
        got = 0
        with urllib.request.urlopen(_req(url, referer), timeout=30) as resp, \
                open(tmp, "wb") as f:
            total = int(resp.headers.get("Content-Length") or 0)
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
        return "ok"

    # ---------------- 附属文件 ----------------

    def fetch_cover(self, url, save_path):
        """封面原图（去掉 @ 缩放参数）。返回实际路径或 None。"""
        if not url:
            return None
        clean = re.sub(r"@[^/]*$", "", url)
        if not clean.startswith("http"):
            clean = "https:" + clean
        try:
            code, body, hdr = self._get(clean, binary=True)
            ext = ".jpg"
            ct = (hdr.get("Content-Type") or "").lower()
            if "png" in ct:
                ext = ".png"
            elif "webp" in ct:
                ext = ".webp"
            elif "avif" in ct:
                ext = ".avif"
            path = os.path.splitext(save_path)[0] + ext
            with open(path, "wb") as f:
                f.write(body)
            return path
        except Exception as e:
            log.debug("抓取封面失败 %s: %s", url, e)
            return None

    def fetch_danmaku_xml(self, cid, save_path):
        """弹幕 XML（接口返回 deflate/gzip，已由 _get 解压）。返回路径或 None。"""
        try:
            code, body, hdr = self._get("https://comment.bilibili.com/%d.xml" % int(cid),
                                        binary=True)
            if not body:
                return None
            if not body.lstrip().startswith(b"<"):
                return None
            with open(save_path, "wb") as f:
                f.write(body)
            return save_path
        except Exception as e:
            log.debug("抓取弹幕失败 cid=%s: %s", cid, e)
            return None

    def fetch_subtitle(self, bvid, cid, save_path, aid=None):
        """字幕：优先中文，转 SRT。返回路径或 None。"""
        try:
            url = (API + "/x/player/wbi/v2?bvid=%s&cid=%s" % (bvid, cid)) if bvid else (
                API + "/x/player/wbi/v2?aid=%s&cid=%s" % (aid, cid))
            d = self._api(url, referer="https://www.bilibili.com/video/%s" % (bvid or ""))
            subs = ((d.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
            if not subs:
                return None
            pick = None
            for s in subs:
                if s.get("lan") in ("ai-zh", "zh-CN", "zh-Hans"):
                    pick = s
                    break
            pick = pick or subs[0]
            su = pick.get("subtitle_url") or ""
            if su.startswith("//"):
                su = "https:" + su
            if not su:
                return None
            code, text, _ = self._get(su)
            data = json.loads(text)
            body = data.get("body") or []
            if not body:
                return None
            lines = []
            for i, item in enumerate(body, 1):
                lines.append(str(i))
                lines.append("%s --> %s" % (_srt_ts(item.get("from", 0)),
                                            _srt_ts(item.get("to", 0))))
                lines.append(str(item.get("content") or "").strip())
                lines.append("")
            with open(save_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            return save_path
        except Exception as e:
            log.debug("抓取字幕失败 bvid=%s cid=%s: %s", bvid, cid, e)
            return None

    # ---------------- 合并 ----------------

    @staticmethod
    def merge(video_path, audio_path, out_path, container="mp4", extra_inputs=None):
        """ffmpeg 无损封装。返回 (ok, msg)。"""
        ff = find_ffmpeg()
        if not ff:
            return False, "找不到 ffmpeg（请安装并加入 PATH，或设置 BINGPOPO_FFMPEG）"
        cmd = [ff, "-y"]
        idx = 0
        v_idx = a_idx = None
        if video_path:
            cmd += ["-i", video_path]
            v_idx = idx
            idx += 1
        if audio_path:
            cmd += ["-i", audio_path]
            a_idx = idx
            idx += 1
        for extra in (extra_inputs or []):
            cmd += ["-i", extra]
            idx += 1
        if v_idx is not None:
            cmd += ["-map", "%d:v:0" % v_idx]
        if a_idx is not None:
            cmd += ["-map", "%d:a:0" % a_idx]
        cmd += ["-c", "copy"]
        if container == "mkv" or os.path.splitext(out_path)[1].lower() == ".mkv":
            cmd += ["-f", "matroska"]
        else:
            cmd += ["-movflags", "+faststart", "-f", "mp4"]
        # 先写 .merging 再改名：合并中途被打断时目标文件不会出现，
        # 否则“文件存在且非空就跳过”会把半截 mp4 当成已完成。
        tmp_out = out_path + ".merging"
        cmd += [tmp_out]
        try:
            flags = 0
            if os.name == "nt":
                flags = subprocess.CREATE_NO_WINDOW
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               creationflags=flags, timeout=1800)
            if p.returncode != 0:
                msg = p.stdout.decode("utf-8", "replace")[-300:]
                try:
                    if os.path.exists(tmp_out):
                        os.remove(tmp_out)
                except OSError as e:
                    log.debug("清理合并临时文件失败: %s", e)
                return False, "合并失败：" + msg.replace("\n", " ")
            try:
                os.replace(tmp_out, out_path)
            except OSError as e:
                return False, "写入成品失败：%s" % e
            return True, "ok"
        except Exception as e:
            try:
                if os.path.exists(tmp_out):
                    os.remove(tmp_out)
            except OSError as e2:
                log.debug("清理合并临时文件失败: %s", e2)
            return False, "合并异常：%s" % e


def transcode_audio(src_path, out_path, audio_format):
    """把已下载的音频流（或 durl 临时文件）转成 mp3 / flac / m4a。返回 (ok, msg)。

    * ``mp3``：``libmp3lame -b:a 320k``
    * ``flac``：``flac`` 无损编码
    * ``m4a``：``-c:a copy`` 封进 MP4（不重编码；直接落盘不经过这里）
    先写 ``<out>.converting`` 再原子改名，中途失败不会留下半截成品。
    """
    ff = find_ffmpeg()
    if not ff:
        return False, "找不到 ffmpeg（请安装并加入 PATH，或设置 BINGPOPO_FFMPEG）"
    fmt = normalize_audio_format(audio_format)
    if fmt == "mp3":
        codec_args = ["-c:a", "libmp3lame", "-b:a", "320k", "-f", "mp3"]
    elif fmt == "flac":
        codec_args = ["-c:a", "flac", "-f", "flac"]
    else:
        codec_args = ["-c:a", "copy", "-movflags", "+faststart", "-f", "mp4"]
    tmp_out = out_path + ".converting"
    cmd = [ff, "-y", "-i", src_path, "-vn", "-map", "0:a:0"] + codec_args + [tmp_out]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           creationflags=flags, timeout=1800)
        if p.returncode != 0:
            msg = p.stdout.decode("utf-8", "replace")[-300:]
            try:
                if os.path.exists(tmp_out):
                    os.remove(tmp_out)
            except OSError as e:
                log.debug("清理转换临时文件失败: %s", e)
            return False, "音频转换失败：" + msg.replace("\n", " ")
        try:
            os.replace(tmp_out, out_path)
        except OSError as e:
            return False, "写入音频成品失败：%s" % e
        return True, "ok"
    except Exception as e:
        try:
            if os.path.exists(tmp_out):
                os.remove(tmp_out)
        except OSError as e2:
            log.debug("清理转换临时文件失败: %s", e2)
        return False, "音频转换异常：%s" % e


def _srt_ts(sec):
    try:
        sec = float(sec)
    except Exception:
        sec = 0.0
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = int(sec % 60)
    ms = int((sec - int(sec)) * 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


# --------------------------------------------------------------------------
# 选流
# --------------------------------------------------------------------------

def pick_video(streams, want_qn=0, want_codec="auto"):
    """按画质 + 编码偏好选流。want_qn=0 表示最高画质；want_codec=auto 时优先 HEVC。"""
    vids = streams.get("videos") or []
    if not vids:
        return None
    ids = sorted({v["id"] for v in vids}, reverse=True)
    target = want_qn or ids[0]
    if target not in ids:
        lower = [i for i in ids if i <= target]
        target = lower[0] if lower else ids[-1]
    cand = [v for v in vids if v["id"] == target]
    if want_codec and want_codec != "auto":
        prefer = [v for v in cand if v["codec"] == want_codec]
        if prefer:
            cand = prefer
    order = {"hevc": 0, "avc": 1, "av1": 2}
    cand.sort(key=lambda v: order.get(v["codec"], 9))
    return cand[0]


def pick_audio(streams, want_id=0):
    """按音质 id 选音轨；want_id=0 或不存在时取码率最高的一条。

    ``streams["audios"]`` 里已包含 dash.audio 与 dash.dolby.audio 的全部音轨
    （30216 64K / 30232 132K / 30280 192K / 30250 杜比全景声 / 30251 Hi-Res 无损 /
    30380 杜比 ec-3），所以按 bandwidth 取最大自然会把更高码率的杜比/Hi-Res 音轨选进来。
    """
    auds = streams.get("audios") or []
    if not auds:
        return None
    if want_id:
        for a in auds:
            if a.get("id") == want_id:
                return a
    return max(auds, key=lambda a: a.get("bandwidth") or 0)
