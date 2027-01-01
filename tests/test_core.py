"""BiliClient 接口层测试：WBI 密钥、未登录可用/不可用接口（全部离线 mock）。"""
from __future__ import annotations

import hashlib
import json
import urllib.parse

import pytest

from bingpopo.core import (
    API, BiliClient, BiliError, LoginRequired, MIXIN_TAB, RateLimited, _headers,
)

IMG = "7cd084941338484aae1ad9425b84077c"
SUB = "4932caff0ff746eab6f01bf08b70ac45"
WBI_IMG = {
    "img_url": "https://i0.hdslb.com/bfs/wbi/%s.png" % IMG,
    "sub_url": "https://i0.hdslb.com/bfs/wbi/%s.png" % SUB,
}


def expected_key(img=IMG, sub=SUB):
    return "".join((img + sub)[i] for i in MIXIN_TAB)[:32]


def nav_not_logged_in(with_wbi=True):
    data = {"isLogin": False}
    if with_wbi:
        data["wbi_img"] = WBI_IMG
    return {"code": -101, "message": "账号未登录", "data": data}


FINGERPRINT_OK = {"code": 0, "message": "0", "data": {"b_3": "BUV3-TEST", "b_4": "BUV4-TEST"}}
# fetch_fingerprint 会先取 /x/frontend/finger/spi，再访问一次主站首页
DEFAULT_ROUTES = [
    (API + "/x/frontend/finger/spi", FINGERPRINT_OK),
    ("https://www.bilibili.com/", {"code": 0}),
]


def make_client(monkeypatch, routes, fingerprint=True):
    """构造 BiliClient，把 `_get` 换成按 URL 前缀返回假响应的路由表。"""
    calls = []
    all_routes = list(routes) + (DEFAULT_ROUTES if fingerprint else [])

    def fake_get(self, url, referer=None, timeout=25, binary=False, expect_html=False):
        calls.append(url)
        for prefix, payload in all_routes:
            if url.startswith(prefix):
                if isinstance(payload, Exception):
                    raise payload
                return 200, json.dumps(payload, ensure_ascii=False), {}
        raise AssertionError("未预期的请求：%s" % url)

    monkeypatch.setattr(BiliClient, "_get", fake_get)
    client = BiliClient()
    client.calls = calls
    return client


# ---------------- _load_wbi_key ----------------

def test_load_wbi_key_accepts_not_logged_in_nav_with_wbi_img(monkeypatch):
    """未登录 nav 返回 -101 但带 wbi_img：仍能取到 WBI 密钥，不抛 LoginRequired。"""
    client = make_client(monkeypatch, [(API + "/x/web-interface/nav", nav_not_logged_in())])
    assert client._load_wbi_key() == expected_key()
    assert client._load_wbi_key() == expected_key()      # 命中缓存
    nav_calls = [u for u in client.calls if "/x/web-interface/nav" in u]
    assert len(nav_calls) == 1
    # 新客户端没有 buvid3：自动补了风控指纹 cookie
    assert any(ck.name == "buvid3" for ck in client.cj)


def test_ensure_fingerprint_skipped_when_buvid3_present(monkeypatch):
    client = make_client(
        monkeypatch,
        [(API + "/x/web-interface/nav", nav_not_logged_in())],
        fingerprint=False,
    )
    client._set_cookie("buvid3", "ALREADY-THERE")
    client._load_wbi_key()
    assert not any("/x/frontend/finger/spi" in u for u in client.calls)


def test_ensure_fingerprint_runs_only_once_per_client(monkeypatch):
    client = make_client(monkeypatch, [(API + "/x/web-interface/nav", nav_not_logged_in())])
    client._ensure_fingerprint()
    client._ensure_fingerprint()
    spi_calls = [u for u in client.calls if "/x/frontend/finger/spi" in u]
    assert len(spi_calls) == 1


def test_load_wbi_key_raises_login_required_when_no_wbi_img(monkeypatch):
    """nav -101 且确实没有 wbi_img：才报 LoginRequired。"""
    payload = {"code": -101, "message": "账号未登录", "data": {"isLogin": False}}
    client = make_client(monkeypatch, [(API + "/x/web-interface/nav", payload)])
    with pytest.raises(LoginRequired):
        client._load_wbi_key()


def test_load_wbi_key_raises_bili_error_on_nav_code_without_wbi_img(monkeypatch):
    """nav 返回其它非 0 码且没有 wbi_img：抛通用 BiliError。"""
    payload = {"code": -404, "message": "啥都木有", "data": None}
    client = make_client(monkeypatch, [(API + "/x/web-interface/nav", payload)])
    with pytest.raises(BiliError) as ei:
        client._load_wbi_key()
    assert not isinstance(ei.value, LoginRequired)


def test_load_wbi_key_still_raises_rate_limited(monkeypatch):
    """-352 风控不受 allow_codes 影响。"""
    payload = {"code": -352, "message": "风控校验失败", "data": {"wbi_img": WBI_IMG}}
    client = make_client(monkeypatch, [(API + "/x/web-interface/nav", payload)])
    with pytest.raises(RateLimited):
        client._load_wbi_key()


# ---------------- 未登录可用的公开接口 ----------------

def test_get_space_videos_works_when_not_logged_in(monkeypatch):
    """未登录（nav -101）也能拉 UP 主空间投稿：nav → 拿 wbi key → 签名请求投稿接口。"""
    search_payload = {
        "code": 0, "message": "0",
        "data": {
            "list": {"vlist": [{
                "bvid": "BV1xx411c7mD", "aid": 12345,
                "title": "<em>测试</em>投稿", "pic": "http://i0.hdslb.com/a.jpg",
                "length": "1:02", "author": "测试UP", "play": 7,
                "created": 1700000000,
            }]},
            "page": {"count": 1},
        },
    }
    routes = [
        (API + "/x/web-interface/nav", nav_not_logged_in()),
        (API + "/x/space/wbi/arc/search", search_payload),
    ]
    client = make_client(monkeypatch, routes)
    data = client.get_space_videos(2, pn=1, ps=1, order="pubdate")

    assert data["count"] == 1
    item = data["items"][0]
    assert item["bvid"] == "BV1xx411c7mD"
    assert item["title"] == "测试投稿"          # HTML 标签被清掉
    assert item["up"] == "测试UP"
    assert item["up_id"] == 2
    assert item["cover"] == "https://i0.hdslb.com/a.jpg"
    assert item["duration"] == 62

    search_urls = [u for u in client.calls if "/x/space/wbi/arc/search" in u]
    assert len(search_urls) == 1
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(search_urls[0]).query)
    assert qs["mid"] == ["2"] and qs["order"] == ["pubdate"]
    assert qs["wts"] and qs["w_rid"]             # 带上了 WBI 签名参数


def test_get_space_videos_sends_dm_fingerprint_params_and_valid_wbi_signature(monkeypatch):
    """未登录调空间接口必须带 Web 指纹参数，且 w_rid 覆盖全部参数（否则 -352/412）。"""
    search_payload = {"code": 0, "data": {"list": {"vlist": []}, "page": {"count": 0}}}
    routes = [
        (API + "/x/web-interface/nav", nav_not_logged_in()),
        (API + "/x/space/wbi/arc/search", search_payload),
    ]
    client = make_client(monkeypatch, routes)
    client.get_space_videos(2, pn=1, ps=30, order="pubdate")

    search_url = [u for u in client.calls if "/x/space/wbi/arc/search" in u][0]
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(search_url).query,
                               keep_blank_values=True)
    assert qs["web_location"] == ["333.1387"]
    assert qs["dm_img_list"] == ["[]"]
    assert qs["dm_img_str"][0] and qs["dm_cover_img_str"][0]
    inter = json.loads(qs["dm_img_inter"][0])
    assert set(inter) == {"ds", "wh", "of"} and inter["ds"] == []

    # w_rid 必须覆盖全部参数（含 dm_*）：按签名算法重算比对
    got_rid = qs.pop("w_rid")[0]
    p = {k: "".join(ch for ch in v[0] if ch not in "!'()*")
         for k, v in sorted(qs.items())}
    query = urllib.parse.urlencode(sorted(p.items()))
    expected = hashlib.md5((query + client._load_wbi_key()).encode()).hexdigest()
    assert got_rid == expected


def test_headers_origin_follows_referer():
    assert _headers("https://space.bilibili.com/2/video")["Origin"] == "https://space.bilibili.com"
    assert _headers()["Origin"] == "https://www.bilibili.com"


def test_api_wbi_retries_on_rate_limited(monkeypatch):
    """空间接口偶发 412/-352 时应重试并成功，且每次重试重新签名。"""
    monkeypatch.setattr("bingpopo.core.time.sleep", lambda s: None)
    search_urls = []
    search_payload = {
        "code": 0, "message": "0",
        "data": {"list": {"vlist": [{"bvid": "BV1retry00001", "aid": 1,
                                     "title": "重试成功", "author": "测试UP",
                                     "created": 1700000000}]},
                 "page": {"count": 1}},
    }

    def fake_get(self, url, referer=None, timeout=25, binary=False, expect_html=False):
        if url.startswith(API + "/x/frontend/finger/spi"):
            return 200, json.dumps(FINGERPRINT_OK), {}
        if url.startswith("https://www.bilibili.com/"):
            return 200, json.dumps({"code": 0}), {}
        if url.startswith(API + "/x/web-interface/nav"):
            return 200, json.dumps(nav_not_logged_in(), ensure_ascii=False), {}
        if url.startswith(API + "/x/space/wbi/arc/search"):
            search_urls.append(url)
            if len(search_urls) == 1:
                raise RateLimited("接口返回 412（需要签名/风控），稍后再试")
            if len(search_urls) == 2:
                return 200, json.dumps({"code": -352, "message": "风控校验失败"}), {}
            return 200, json.dumps(search_payload, ensure_ascii=False), {}
        raise AssertionError("未预期请求：%s" % url)

    monkeypatch.setattr(BiliClient, "_get", fake_get)
    client = BiliClient()
    data = client.get_space_videos(2, pn=1, ps=1)
    assert len(search_urls) == 3
    assert data["items"][0]["bvid"] == "BV1retry00001"


def test_api_wbi_gives_up_after_retries(monkeypatch):
    """重试用尽仍被风控：照旧抛 RateLimited（不吞错）。"""
    monkeypatch.setattr("bingpopo.core.time.sleep", lambda s: None)
    calls = []

    def fake_get(self, url, referer=None, timeout=25, binary=False, expect_html=False):
        if url.startswith(API + "/x/frontend/finger/spi"):
            return 200, json.dumps(FINGERPRINT_OK), {}
        if url.startswith("https://www.bilibili.com/"):
            return 200, json.dumps({"code": 0}), {}
        if url.startswith(API + "/x/web-interface/nav"):
            return 200, json.dumps(nav_not_logged_in(), ensure_ascii=False), {}
        if url.startswith(API + "/x/space/wbi/arc/search"):
            calls.append(url)
            return 200, json.dumps({"code": -352, "message": "风控校验失败"}), {}
        raise AssertionError("未预期请求：%s" % url)

    monkeypatch.setattr(BiliClient, "_get", fake_get)
    client = BiliClient()
    with pytest.raises(RateLimited):
        client._api_wbi(API + "/x/space/wbi/arc/search", {"mid": 2}, retries=3)
    assert len(calls) == 3


# ---------------- 仍需登录的接口保持原样报错 ----------------

def test_get_fav_items_still_requires_login_when_not_logged_in(monkeypatch):
    payload = {"code": -101, "message": "账号未登录", "data": {"medias": []}}
    client = make_client(monkeypatch, [(API + "/x/v3/fav/resource/list", payload)])
    with pytest.raises(LoginRequired):
        client.get_fav_items(123)
    # 不再兜底：没有把 -101 吞掉
    assert client.calls, "应实际请求了收藏夹接口"


def test_api_default_still_raises_login_required(monkeypatch):
    payload = {"code": -101, "message": "账号未登录", "data": {"wbi_img": WBI_IMG}}
    client = make_client(monkeypatch, [(API + "/x/web-interface/nav", payload)])
    with pytest.raises(LoginRequired):
        client._api(API + "/x/web-interface/nav")


# --------------------------------------------------------------------------
# 音频模式：格式选择 / codec→扩展名 / ffmpeg 转码（真实 ffmpeg，缺了跳过）
# --------------------------------------------------------------------------

def test_audio_codec_to_ext_mapping():
    from bingpopo.core import (audio_codec_kind, audio_ext_for, audio_needs_transcode,
                               audio_out_format, normalize_audio_format)
    # 默认 m4a 档：AAC → .m4a，FLAC（Hi-Res）→ .flac 不重编码，杜比 ec-3 → .m4a
    assert audio_codec_kind("mp4a.40.2") == "aac"
    assert audio_codec_kind("mp4a.40.5") == "aac"
    assert audio_codec_kind("flac") == "flac"
    assert audio_codec_kind("ec-3") == "ec-3"
    assert audio_codec_kind("") == "aac"
    assert audio_ext_for("mp4a.40.2", "m4a") == ".m4a"
    assert audio_ext_for("flac", "m4a") == ".flac"
    assert audio_ext_for("ec-3", "m4a") == ".m4a"
    # flac 档：AAC → .flac 需转码；原流 FLAC → .flac 不转码
    assert audio_ext_for("mp4a.40.2", "flac") == ".flac"
    assert audio_needs_transcode("mp4a.40.2", "flac") is True
    assert audio_needs_transcode("flac", "flac") is False
    assert audio_needs_transcode("ec-3", "flac") is True
    # mp3 档：一律 .mp3 需转码（含 FLAC 原流）
    assert audio_ext_for("mp4a.40.2", "mp3") == ".mp3"
    assert audio_ext_for("flac", "mp3") == ".mp3"
    assert audio_ext_for("ec-3", "mp3") == ".mp3"
    assert audio_needs_transcode("mp4a.40.2", "mp3") is True
    assert audio_needs_transcode("flac", "mp3") is True
    assert audio_needs_transcode("ec-3", "mp3") is True
    # m4a 档永不转码（原流直存）
    assert audio_needs_transcode("mp4a.40.2", "m4a") is False
    assert audio_needs_transcode("flac", "m4a") is False
    assert audio_needs_transcode("ec-3", "m4a") is False
    # 格式名归一化：空 / 非法回退默认 m4a
    assert normalize_audio_format("") == "m4a"
    assert normalize_audio_format("MP3") == "mp3"
    assert normalize_audio_format("wav") == "m4a"
    assert audio_out_format("flac", "m4a") == "flac"
    assert audio_out_format("mp4a.40.2", "mp3") == "mp3"


def test_pick_audio_prefers_highest_bandwidth_including_dolby_and_hires():
    from bingpopo.core import pick_audio
    src = {"audios": [
        {"id": 30216, "bandwidth": 64000, "codecs": "mp4a.40.2", "url": "64"},
        {"id": 30280, "bandwidth": 192000, "codecs": "mp4a.40.2", "url": "192"},
        {"id": 30251, "bandwidth": 1500000, "codecs": "flac", "url": "hires"},
        {"id": 30250, "bandwidth": 448000, "codecs": "ec-3", "url": "dolby"},
    ]}
    assert pick_audio(src)["id"] == 30251            # 码率最高 = Hi-Res 无损
    assert pick_audio(src, want_id=30250)["codecs"] == "ec-3"   # 可指定杜比
    assert pick_audio(src, want_id=999)["id"] == 30251          # 不存在回退最高码率
    src2 = {"audios": [{"id": 30280, "bandwidth": 192000, "codecs": "mp4a.40.2"},
                       {"id": 30250, "bandwidth": 300000, "codecs": "ec-3"}]}
    assert pick_audio(src2)["id"] == 30250           # 杜比码率高出 192K 时默认就选杜比
    assert pick_audio({"audios": []}) is None


def _ffprobe_next_to(ffmpeg):
    import shutil
    cand = shutil.which("ffprobe")
    if cand:
        return cand
    p = ffmpeg.rsplit(".", 1)[0] + ".exe"
    return p if p != ffmpeg and __import__("os").path.isfile(p) else None


def _ffprobe_stream(path, ffprobe):
    import subprocess
    r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a:0",
                        "-show_entries", "stream=codec_name,bit_rate,channels,sample_rate",
                        "-of", "json", str(path)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)["streams"][0]


def _ffmpeg_decodes_clean(path, ffmpeg):
    import subprocess
    r = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-f", "null", "-"],
                       capture_output=True, text=True, timeout=120)
    return r.returncode == 0 and not (r.stderr or "").strip()


def test_transcode_audio_real_ffmpeg_mp3_and_flac(tmp_path):
    """真实 ffmpeg：AAC 源 → mp3（libmp3lame 320k）/ flac（无损），产物可解码播放。"""
    import subprocess
    from bingpopo.core import find_ffmpeg, transcode_audio
    ff = find_ffmpeg()
    if not ff:
        pytest.skip("本机没有 ffmpeg")
    ffprobe = _ffprobe_next_to(ff)
    if not ffprobe:
        pytest.skip("本机没有 ffprobe")
    src = tmp_path / "src.m4a"
    r = subprocess.run([ff, "-y", "-v", "error", "-f", "lavfi",
                        "-i", "sine=frequency=440:duration=1.5",
                        "-c:a", "aac", "-b:a", "128k", str(src)],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and src.stat().st_size > 0, r.stderr

    mp3 = tmp_path / "out.mp3"
    ok, msg = transcode_audio(str(src), str(mp3), "mp3")
    assert ok, msg
    assert mp3.is_file() and mp3.stat().st_size > 0
    assert not (tmp_path / "out.mp3.converting").exists()
    st = _ffprobe_stream(mp3, ffprobe)
    assert st["codec_name"] == "mp3"
    assert int(st["bit_rate"]) // 1000 in range(315, 325)   # CBR 320k
    assert _ffmpeg_decodes_clean(mp3, ff)

    flac = tmp_path / "out.flac"
    ok, msg = transcode_audio(str(src), str(flac), "flac")
    assert ok, msg
    assert flac.is_file() and flac.stat().st_size > 0
    assert _ffprobe_stream(flac, ffprobe)["codec_name"] == "flac"
    assert _ffmpeg_decodes_clean(flac, ff)

    # 不存在的输入：返回失败、不留半截成品
    bad = tmp_path / "bad.mp3"
    ok, msg = transcode_audio(str(tmp_path / "missing.m4a"), str(bad), "mp3")
    assert not ok and msg
    assert not bad.exists() and not (tmp_path / "bad.mp3.converting").exists()
