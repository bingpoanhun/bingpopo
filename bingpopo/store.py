"""SQLite 账本：追更项（watches）与条目（items）。

状态机::

    pending ──> downloading ──> done
                    │
                    └──> failed ──(下一轮重试，attempts 上限 max_retries)──> failed
    收藏夹条目在完整拉取成功但条目消失时：任意非 deleted 状态 ──> deleted（保留 file_path）

数据库默认使用 WAL，单连接 + 进程内锁，供下载线程共享。
"""
from __future__ import annotations

import datetime
import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 3

_SCHEMA = """
CREATE TABLE IF NOT EXISTS watches (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT    NOT NULL CHECK (kind IN ('up', 'fav')),
    target_id     TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    added_at      TEXT    NOT NULL,
    enabled       INTEGER NOT NULL DEFAULT 1,
    audio_only    INTEGER NOT NULL DEFAULT 0,
    baseline      TEXT    NOT NULL DEFAULT '',
    last_poll_at  TEXT    NOT NULL DEFAULT '',
    last_error    TEXT    NOT NULL DEFAULT '',
    UNIQUE (kind, target_id)
);

CREATE TABLE IF NOT EXISTS items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id      INTEGER NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
    bvid          TEXT    NOT NULL,
    aid           INTEGER NOT NULL DEFAULT 0,
    cid           INTEGER NOT NULL DEFAULT 0,
    page          INTEGER NOT NULL DEFAULT 1,
    parts         INTEGER NOT NULL DEFAULT 1,
    title         TEXT    NOT NULL DEFAULT '',
    part          TEXT    NOT NULL DEFAULT '',
    up_name       TEXT    NOT NULL DEFAULT '',
    up_mid        INTEGER NOT NULL DEFAULT 0,
    cover         TEXT    NOT NULL DEFAULT '',
    pubdate       INTEGER NOT NULL DEFAULT 0,
    duration      INTEGER NOT NULL DEFAULT 0,
    status        TEXT    NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'downloading', 'done', 'failed', 'deleted')),
    file_path     TEXT    NOT NULL DEFAULT '',
    error         TEXT    NOT NULL DEFAULT '',
    attempts      INTEGER NOT NULL DEFAULT 0,
    first_seen    TEXT    NOT NULL,
    last_seen     TEXT    NOT NULL,
    downloaded_at TEXT,
    UNIQUE (watch_id, bvid, cid, page)
);

CREATE INDEX IF NOT EXISTS idx_items_watch_bvid ON items (watch_id, bvid);
CREATE INDEX IF NOT EXISTS idx_items_status ON items (status);

PRAGMA user_version = %d;
""" % SCHEMA_VERSION


class DuplicateWatch(Exception):
    """同一目标（kind + target_id）已在追更列表中。"""

    def __init__(self, existing_id):
        super().__init__("watch already exists: id=%s" % existing_id)
        self.existing_id = existing_id


def now_iso() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Store:
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(_SCHEMA)
            self.conn.commit()
            self._ensure_columns()

    def _ensure_columns(self):
        """旧版本 state.db 的轻量迁移（新增列）。"""
        cols = {r["name"] for r in self._all("PRAGMA table_info(items)")}
        if "up_mid" not in cols:
            self._run("ALTER TABLE items ADD COLUMN up_mid INTEGER NOT NULL DEFAULT 0")
        wcols = {r["name"] for r in self._all("PRAGMA table_info(watches)")}
        if "audio_only" not in wcols:
            self._run("ALTER TABLE watches ADD COLUMN audio_only INTEGER NOT NULL DEFAULT 0")

    def close(self):
        with self._lock:
            try:
                self.conn.close()
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------ 基础

    def _all(self, sql, params=()):
        with self._lock:
            cur = self.conn.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]

    def _one(self, sql, params=()):
        with self._lock:
            cur = self.conn.execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row else None

    def _run(self, sql, params=()):
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    # ------------------------------------------------------------------ watches

    def add_watch(self, kind, target_id, name, baseline="", audio_only=False) -> int:
        """新增追更项；重复时抛 DuplicateWatch。

        ``audio_only=True``：该追更项开启音频模式（只下音频 .m4a + 封面，不下视频）。
        """
        if kind not in ("up", "fav"):
            raise ValueError("kind must be 'up' or 'fav'")
        target_id = str(target_id)
        try:
            cur = self._run(
                "INSERT INTO watches (kind, target_id, name, added_at, baseline, audio_only) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (kind, target_id, name, now_iso(), baseline or "",
                 1 if audio_only else 0),
            )
        except sqlite3.IntegrityError:
            existing = self.get_watch_by_target(kind, target_id)
            raise DuplicateWatch(existing["id"] if existing else 0)
        return int(cur.lastrowid)

    def get_watch(self, watch_id):
        return self._one("SELECT * FROM watches WHERE id = ?", (int(watch_id),))

    def get_watch_by_target(self, kind, target_id):
        return self._one(
            "SELECT * FROM watches WHERE kind = ? AND target_id = ?",
            (kind, str(target_id)),
        )

    def list_watches(self, enabled_only=False):
        sql = "SELECT * FROM watches"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id"
        return self._all(sql)

    def remove_watch(self, watch_id) -> bool:
        cur = self._run("DELETE FROM watches WHERE id = ?", (int(watch_id),))
        return cur.rowcount > 0

    def set_watch_enabled(self, watch_id, enabled) -> None:
        self._run(
            "UPDATE watches SET enabled = ? WHERE id = ?",
            (1 if enabled else 0, int(watch_id)),
        )

    def set_watch_audio_only(self, watch_id, audio_only) -> None:
        """切换追更项的下载模式（音频模式 / 视频模式）。

        只影响之后下载的条目：已完成的文件不转换、不删除。
        """
        self._run(
            "UPDATE watches SET audio_only = ? WHERE id = ?",
            (1 if audio_only else 0, int(watch_id)),
        )

    def mark_watch_polled(self, watch_id, error="") -> None:
        self._run(
            "UPDATE watches SET last_poll_at = ?, last_error = ? WHERE id = ?",
            (now_iso(), error or "", int(watch_id)),
        )

    def set_watch_baseline(self, watch_id, baseline) -> None:
        self._run(
            "UPDATE watches SET baseline = ? WHERE id = ?",
            (baseline or "", int(watch_id)),
        )

    # ------------------------------------------------------------------ items

    def add_item(
        self,
        watch_id,
        bvid,
        cid=0,
        page=1,
        title="",
        part="",
        up_name="",
        up_mid=0,
        cover="",
        pubdate=0,
        duration=0,
        aid=0,
        parts=1,
        status="pending",
    ):
        """入账一个条目；同 (watch_id, bvid, cid, page) 已存在时返回 None。"""
        now = now_iso()
        cur = self._run(
            "INSERT OR IGNORE INTO items "
            "(watch_id, bvid, aid, cid, page, parts, title, part, up_name, up_mid, cover, "
            " pubdate, duration, status, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(watch_id), bvid, int(aid or 0), int(cid or 0), int(page or 1),
                int(parts or 1), title or "", part or "", up_name or "", int(up_mid or 0),
                cover or "", int(pubdate or 0), int(duration or 0), status, now, now,
            ),
        )
        if cur.rowcount <= 0:
            return None
        return int(cur.lastrowid)

    def _item_query(self, where, params=(), order="ORDER BY i.id", limit=""):
        sql = (
            "SELECT i.*, w.name AS watch_name, w.kind AS watch_kind "
            "FROM items i JOIN watches w ON w.id = i.watch_id "
            + where + " " + order + " " + limit
        )
        return self._all(sql, params)

    def get_item(self, item_id):
        rows = self._item_query("WHERE i.id = ?", (int(item_id),))
        return rows[0] if rows else None

    def items_by_watch(self, watch_id, status=None):
        if status:
            return self._item_query(
                "WHERE i.watch_id = ? AND i.status = ?", (int(watch_id), status)
            )
        return self._item_query("WHERE i.watch_id = ?", (int(watch_id),))

    def items_by_status(self, status):
        """按状态列出全部条目（新到旧）；GUI 的「已消失（本地留底）」列表用它。"""
        return self._item_query(
            "WHERE i.status = ?", (str(status),), order="ORDER BY i.id DESC"
        )

    def bvid_known(self, watch_id, bvid) -> bool:
        row = self._one(
            "SELECT 1 AS x FROM items WHERE watch_id = ? AND bvid = ? LIMIT 1",
            (int(watch_id), bvid),
        )
        return row is not None

    def count_items(self, watch_id) -> int:
        row = self._one(
            "SELECT COUNT(*) AS n FROM items WHERE watch_id = ?", (int(watch_id),)
        )
        return int(row["n"]) if row else 0

    def watch_stats(self, watch_id) -> dict:
        rows = self._all(
            "SELECT status, COUNT(*) AS n FROM items WHERE watch_id = ? GROUP BY status",
            (int(watch_id),),
        )
        return {r["status"]: int(r["n"]) for r in rows}

    def counts(self) -> dict:
        rows = self._all("SELECT status, COUNT(*) AS n FROM items GROUP BY status")
        return {r["status"]: int(r["n"]) for r in rows}

    def items_to_download(self, max_retries):
        """待下载：pending 以及 attempts 未到上限的 failed。"""
        return self._item_query(
            "WHERE i.status IN ('pending', 'failed') AND i.attempts < ?",
            (int(max_retries),),
        )

    def update_item_cid(self, item_id, cid) -> None:
        self._run("UPDATE items SET cid = ? WHERE id = ?", (int(cid), int(item_id)))

    def mark_downloading(self, item_id) -> None:
        self._run(
            "UPDATE items SET status = 'downloading', error = '', last_seen = ? WHERE id = ?",
            (now_iso(), int(item_id)),
        )

    def mark_done(self, item_id, file_path, downloaded_at=None) -> None:
        now = now_iso()
        self._run(
            "UPDATE items SET status = 'done', file_path = ?, error = '', "
            "downloaded_at = ?, last_seen = ? WHERE id = ?",
            (str(file_path), downloaded_at or now, now, int(item_id)),
        )

    def mark_failed(self, item_id, error) -> int:
        """记一次失败并累加 attempts，返回累加后的 attempts。"""
        now = now_iso()
        with self._lock:
            self.conn.execute(
                "UPDATE items SET status = 'failed', error = ?, attempts = attempts + 1, "
                "last_seen = ? WHERE id = ?",
                (str(error or "")[:1000], now, int(item_id)),
            )
            self.conn.commit()
            row = self.conn.execute(
                "SELECT attempts FROM items WHERE id = ?", (int(item_id),)
            ).fetchone()
        return int(row["attempts"]) if row else 0

    def mark_deleted(self, item_id) -> bool:
        """标记收藏夹条目已消失；保留 file_path / downloaded_at。"""
        cur = self._run(
            "UPDATE items SET status = 'deleted', last_seen = ? "
            "WHERE id = ? AND status != 'deleted'",
            (now_iso(), int(item_id)),
        )
        return cur.rowcount > 0

    def touch_last_seen(self, item_id, ts=None) -> None:
        self._run(
            "UPDATE items SET last_seen = ? WHERE id = ?",
            (ts or now_iso(), int(item_id)),
        )

    def recover_interrupted(self) -> int:
        """上次进程中断时卡在 downloading 的条目转为 failed（下一轮会重试）。"""
        rows = self._all("SELECT id FROM items WHERE status = 'downloading'")
        if rows:
            self._run(
                "UPDATE items SET status = 'failed', error = '上次运行中断' "
                "WHERE status = 'downloading'"
            )
        return len(rows)

    def stuck_downloading_watch_ids(self):
        """当前卡在 downloading 状态的条目所属的 watch id 集合。"""
        rows = self._all("SELECT DISTINCT watch_id FROM items WHERE status = 'downloading'")
        return {int(r["watch_id"]) for r in rows}
