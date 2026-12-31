"""webhook 通知：payload 结构 + 真实本地 HTTP POST。"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from biliwatch import notify


def _row(**kw):
    base = {
        "watch_id": 1, "watch_name": "测试UP", "bvid": "BV1AAAAAAAA1",
        "cid": 1001, "page": 1, "title": "标题", "up_name": "某UP",
        "status": "done", "file_path": "/data/downloads/测试UP/标题.mp4",
        "downloaded_at": "2026-12-31 12:00:00", "last_seen": "2026-12-31 12:00:01",
    }
    base.update(kw)
    return base


def test_build_payload_shape():
    completed = [_row(), _row(bvid="BV1BBBBBBBB2", page=2)]
    deleted = [_row(bvid="BV1CCCCCCCC3", status="deleted", downloaded_at=None,
                    last_seen="2026-12-31 13:00:00")]
    payload = notify.build_payload(completed, deleted, now="2026-12-31 13:00:00")
    assert payload["event"] == "round"
    assert payload["count"] == 3
    assert payload["completed"] == 2 and payload["deleted"] == 1
    assert payload["timestamp"] == "2026-12-31 13:00:00"
    assert payload["source"] == "bili-watch"
    events = [i["event"] for i in payload["items"]]
    assert events == ["completed", "completed", "deleted"]
    first = payload["items"][0]
    assert first["watch"] == "测试UP" and first["bvid"] == "BV1AAAAAAAA1"
    assert first["file_path"] == "/data/downloads/测试UP/标题.mp4"
    assert first["time"] == "2026-12-31 12:00:00"
    assert first["title"] == "标题" and first["up"] == "某UP"
    deleted_item = payload["items"][2]
    assert deleted_item["status"] == "deleted"
    assert deleted_item["time"] == "2026-12-31 13:00:00"  # 无 downloaded_at 时退回 last_seen


def test_build_payload_empty():
    payload = notify.build_payload([], [])
    assert payload["count"] == 0 and payload["items"] == []


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.received.append({
            "path": self.path,
            "content_type": self.headers.get("Content-Type"),
            "user_agent": self.headers.get("User-Agent"),
            "json": json.loads(body.decode("utf-8")),
        })
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


def test_send_posts_json_to_local_server():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    srv.received = []
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        url = "http://127.0.0.1:%d/hook" % srv.server_address[1]
        payload = notify.build_payload([_row()], [])
        ok, detail = notify.send(url, payload, timeout=5)
        assert ok is True and detail == "HTTP 200"
        assert len(srv.received) == 1
        got = srv.received[0]
        assert got["path"] == "/hook"
        assert "application/json" in got["content_type"]
        assert got["user_agent"].startswith("bili-watch/")
        assert got["json"] == payload
    finally:
        srv.shutdown()
        srv.server_close()


def test_send_returns_false_when_server_returns_500():
    class Fail(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(500)
            self.end_headers()

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Fail)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        url = "http://127.0.0.1:%d/hook" % srv.server_address[1]
        ok, detail = notify.send(url, {"event": "round", "count": 0, "items": []}, timeout=5)
        assert ok is False and detail == "HTTP 500"
    finally:
        srv.shutdown()
        srv.server_close()


def test_send_returns_false_on_connection_error():
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # 端口立即释放，连接会被拒绝
    ok, detail = notify.send("http://127.0.0.1:%d/hook" % port,
                             {"event": "round"}, timeout=2)
    assert ok is False
    assert "Error" in detail or "HTTP" in detail
