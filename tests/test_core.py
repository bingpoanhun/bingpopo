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
