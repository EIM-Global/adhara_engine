"""SQLite persistence: brand voices, writers, sessions (conversations), drafts and the
built-in knowledge base. One file under DATA_DIR; safe for a single container."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS brand_voices (
  id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, data TEXT NOT NULL,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS writers (
  id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, data TEXT NOT NULL,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, title TEXT NOT NULL, brand_voice_id TEXT, writer_id TEXT,
  brief TEXT NOT NULL, options TEXT NOT NULL, system_prompt TEXT NOT NULL,
  messages TEXT NOT NULL, transcript TEXT NOT NULL,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS drafts (
  id TEXT PRIMARY KEY, session_id TEXT, title TEXT NOT NULL, slug TEXT NOT NULL,
  data TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
  published_url TEXT, published_at REAL, publish_result TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS kb_docs (
  id TEXT PRIMARY KEY, title TEXT NOT NULL, source TEXT, text TEXT NOT NULL,
  created_at REAL NOT NULL);
"""


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:80] or "post"


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.execute("PRAGMA journal_mode=WAL")

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ── profiles (brand voices and writers share a shape) ─────────
    def _list_profiles(self, table: str) -> list[dict]:
        with self.tx() as c:
            rows = c.execute(f"SELECT * FROM {table} ORDER BY name").fetchall()
        return [{"id": r["id"], "name": r["name"], **json.loads(r["data"])} for r in rows]

    def _get_profile(self, table: str, key: str) -> dict | None:
        with self.tx() as c:
            r = c.execute(f"SELECT * FROM {table} WHERE id=? OR lower(name)=lower(?)", (key, key)).fetchone()
        return {"id": r["id"], "name": r["name"], **json.loads(r["data"])} if r else None

    def _upsert_profile(self, table: str, prefix: str, data: dict) -> dict:
        data = dict(data)
        name = (data.pop("name", "") or "").strip()
        if not name:
            raise ValueError("name is required")
        pid = data.pop("id", None)
        data = {k: v for k, v in data.items() if v not in (None, "")}
        now = time.time()
        with self.tx() as c:
            existing = None
            if pid:
                existing = c.execute(f"SELECT id FROM {table} WHERE id=?", (pid,)).fetchone()
            if not existing:
                existing = c.execute(f"SELECT id FROM {table} WHERE lower(name)=lower(?)", (name,)).fetchone()
            if existing:
                c.execute(f"UPDATE {table} SET name=?, data=?, updated_at=? WHERE id=?",
                          (name, json.dumps(data), now, existing["id"]))
                pid = existing["id"]
            else:
                pid = new_id(prefix)
                c.execute(f"INSERT INTO {table} VALUES (?,?,?,?,?)", (pid, name, json.dumps(data), now, now))
        return self._get_profile(table, pid)  # type: ignore[return-value]

    def _delete(self, table: str, pid: str) -> bool:
        with self.tx() as c:
            return c.execute(f"DELETE FROM {table} WHERE id=?", (pid,)).rowcount > 0

    def list_brand_voices(self): return self._list_profiles("brand_voices")
    def get_brand_voice(self, key: str): return self._get_profile("brand_voices", key)
    def upsert_brand_voice(self, data: dict): return self._upsert_profile("brand_voices", "bv", data)
    def delete_brand_voice(self, pid: str): return self._delete("brand_voices", pid)
    def list_writers(self): return self._list_profiles("writers")
    def get_writer(self, key: str): return self._get_profile("writers", key)
    def upsert_writer(self, data: dict): return self._upsert_profile("writers", "wr", data)
    def delete_writer(self, pid: str): return self._delete("writers", pid)

    # ── sessions ──────────────────────────────────────────────────
    def _session(self, r: sqlite3.Row, full: bool) -> dict:
        d = {"id": r["id"], "title": r["title"], "brand_voice_id": r["brand_voice_id"],
             "writer_id": r["writer_id"], "brief": json.loads(r["brief"]),
             "options": json.loads(r["options"]), "created_at": r["created_at"],
             "updated_at": r["updated_at"]}
        if full:
            d["system_prompt"] = r["system_prompt"]
            d["messages"] = json.loads(r["messages"])
            d["transcript"] = json.loads(r["transcript"])
        return d

    def create_session(self, title: str, brand_voice_id: str | None, writer_id: str | None,
                       brief: dict, options: dict, system_prompt: str) -> dict:
        sid, now = new_id("ses"), time.time()
        with self.tx() as c:
            c.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (sid, title, brand_voice_id, writer_id, json.dumps(brief), json.dumps(options),
                       system_prompt, "[]", "[]", now, now))
        return self.get_session(sid)  # type: ignore[return-value]

    def get_session(self, sid: str, full: bool = True) -> dict | None:
        with self.tx() as c:
            r = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        return self._session(r, full) if r else None

    def list_sessions(self) -> list[dict]:
        with self.tx() as c:
            rows = c.execute("SELECT * FROM sessions ORDER BY updated_at DESC").fetchall()
        return [self._session(r, False) for r in rows]

    def save_session_state(self, sid: str, messages: list, transcript: list) -> None:
        with self.tx() as c:
            c.execute("UPDATE sessions SET messages=?, transcript=?, updated_at=? WHERE id=?",
                      (json.dumps(messages), json.dumps(transcript), time.time(), sid))

    def delete_session(self, sid: str) -> bool:
        return self._delete("sessions", sid)

    # ── drafts ────────────────────────────────────────────────────
    def _draft(self, r: sqlite3.Row) -> dict:
        return {"id": r["id"], "session_id": r["session_id"], "title": r["title"], "slug": r["slug"],
                **json.loads(r["data"]), "status": r["status"], "revision": r["revision"],
                "published_url": r["published_url"], "published_at": r["published_at"],
                "publish_result": json.loads(r["publish_result"]) if r["publish_result"] else None,
                "created_at": r["created_at"], "updated_at": r["updated_at"]}

    def save_draft(self, session_id: str | None, fields: dict, draft_id: str | None = None) -> dict:
        title = fields["title"].strip()
        slug = slugify(fields.get("slug") or title)
        data = {k: fields.get(k) for k in ("excerpt", "meta_description", "tags", "body_markdown",
                                          "author", "sources") if fields.get(k) is not None}
        now = time.time()
        with self.tx() as c:
            row = c.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone() if draft_id else None
            if row:
                merged = {**json.loads(row["data"]), **data}
                status = "draft" if row["status"] != "published" else "changed"
                c.execute("UPDATE drafts SET title=?, slug=?, data=?, status=?, revision=revision+1, "
                          "updated_at=? WHERE id=?", (title, slug, json.dumps(merged), status, now, row["id"]))
                draft_id = row["id"]
            else:
                draft_id = new_id("dft")
                c.execute("INSERT INTO drafts (id, session_id, title, slug, data, status, revision, "
                          "created_at, updated_at) VALUES (?,?,?,?,?,?,1,?,?)",
                          (draft_id, session_id, title, slug, json.dumps(data), "draft", now, now))
        return self.get_draft(draft_id)  # type: ignore[arg-type,return-value]

    def get_draft(self, did: str) -> dict | None:
        with self.tx() as c:
            r = c.execute("SELECT * FROM drafts WHERE id=?", (did,)).fetchone()
        return self._draft(r) if r else None

    def list_drafts(self, session_id: str | None = None) -> list[dict]:
        with self.tx() as c:
            if session_id:
                rows = c.execute("SELECT * FROM drafts WHERE session_id=? ORDER BY updated_at DESC",
                                 (session_id,)).fetchall()
            else:
                rows = c.execute("SELECT * FROM drafts ORDER BY updated_at DESC").fetchall()
        return [self._draft(r) for r in rows]

    def mark_published(self, did: str, url: str | None, result: dict) -> dict:
        with self.tx() as c:
            c.execute("UPDATE drafts SET status='published', published_url=?, published_at=?, "
                      "publish_result=?, updated_at=? WHERE id=?",
                      (url, time.time(), json.dumps(result), time.time(), did))
        return self.get_draft(did)  # type: ignore[return-value]

    def delete_draft(self, did: str) -> bool:
        return self._delete("drafts", did)

    # ── knowledge base documents ─────────────────────────────────
    def add_kb_doc(self, title: str, text: str, source: str | None = None) -> dict:
        did = new_id("kb")
        with self.tx() as c:
            c.execute("INSERT INTO kb_docs VALUES (?,?,?,?,?)", (did, title, source, text, time.time()))
        return {"id": did, "title": title, "source": source, "chars": len(text)}

    def list_kb_docs(self) -> list[dict]:
        with self.tx() as c:
            rows = c.execute("SELECT id, title, source, length(text) AS chars, created_at FROM kb_docs "
                             "ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def get_kb_doc(self, did: str) -> dict | None:
        with self.tx() as c:
            r = c.execute("SELECT * FROM kb_docs WHERE id=?", (did,)).fetchone()
        return dict(r) if r else None

    def all_kb_docs(self) -> list[dict[str, Any]]:
        with self.tx() as c:
            return [dict(r) for r in c.execute("SELECT * FROM kb_docs").fetchall()]

    def delete_kb_doc(self, did: str) -> bool:
        return self._delete("kb_docs", did)
