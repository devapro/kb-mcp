"""Derived SQLite FTS5 index (disposable; rebuilt from the Markdown files).

Not thread-safe by itself: the caller (core.KB) serializes access with its lock.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from . import textnorm

# Bump when the schema or the normalization changes (a mismatch drops and recreates everything).
SCHEMA_VERSION = 1

_LOW_STATUSES = ("superseded", "archived")

_COLUMNS = (
    "id", "project", "type", "path", "title", "summary", "status", "tags", "pinned", "links",
    "source", "created", "updated", "version", "mtime", "size", "deleted", "deleted_at",
    "original_path",
)

_SCHEMA = """
CREATE TABLE docs (
    rowid INTEGER PRIMARY KEY,
    id TEXT UNIQUE NOT NULL,
    project TEXT NOT NULL,
    type TEXT,
    path TEXT UNIQUE NOT NULL,
    title TEXT,
    summary TEXT,
    status TEXT,
    tags TEXT NOT NULL DEFAULT '[]',
    pinned INTEGER NOT NULL DEFAULT 0,
    links TEXT NOT NULL DEFAULT '{}',
    source TEXT NOT NULL DEFAULT '{}',
    created TEXT,
    updated TEXT,
    version TEXT,
    mtime REAL NOT NULL DEFAULT 0,
    size INTEGER NOT NULL DEFAULT 0,
    deleted INTEGER NOT NULL DEFAULT 0,
    deleted_at TEXT,
    original_path TEXT,
    body TEXT NOT NULL DEFAULT ''
);
CREATE INDEX docs_project ON docs(project);
CREATE INDEX docs_updated ON docs(updated);
CREATE VIRTUAL TABLE docs_fts USING fts5(
    title, tags, summary, body, title_n, tags_n, summary_n, body_n,
    tokenize='unicode61 remove_diacritics 2'
);
"""


def _rec_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "project": row["project"],
        "type": row["type"],
        "path": row["path"],
        "title": row["title"],
        "summary": row["summary"],
        "status": row["status"],
        "tags": json.loads(row["tags"] or "[]"),
        "pinned": bool(row["pinned"]),
        "links": json.loads(row["links"] or "{}"),
        "source": json.loads(row["source"] or "{}"),
        "created": row["created"],
        "updated": row["updated"],
        "version": row["version"],
        "mtime": row["mtime"],
        "size": row["size"],
        "deleted": bool(row["deleted"]),
        "deleted_at": row["deleted_at"],
        "original_path": row["original_path"],
    }


def _as_list(value: str | list[str] | None) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        return [value]
    return list(value)


class Index:
    def __init__(self, db_path: Path) -> None:
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._ensure_schema()

    # -- lifecycle -----------------------------------------------------------------------------

    def _ensure_schema(self) -> None:
        db = self._db
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            has = db.execute(
                "SELECT count(*) FROM sqlite_master WHERE name IN ('docs','docs_fts')"
            ).fetchone()[0]
            if has == 2:
                return
        names = [
            r[0]
            for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        # dropping the virtual table first removes its shadow tables
        for name in sorted(names, key=lambda n: n != "docs_fts"):
            try:
                db.execute(f'DROP TABLE IF EXISTS "{name}"')
            except sqlite3.DatabaseError:
                pass
        db.executescript(_SCHEMA)
        db.execute(f"PRAGMA user_version={int(SCHEMA_VERSION)}")
        db.commit()

    def close(self) -> None:
        try:
            self._db.close()
        except sqlite3.Error:
            pass

    def clear(self) -> None:
        with self._db:
            self._db.execute("DELETE FROM docs_fts")
            self._db.execute("DELETE FROM docs")

    # -- writes --------------------------------------------------------------------------------

    def _evict(self, where: str, arg: str) -> None:
        for row in self._db.execute(f"SELECT rowid FROM docs WHERE {where}=?", (arg,)).fetchall():
            self._db.execute("DELETE FROM docs_fts WHERE rowid=?", (row[0],))
            self._db.execute("DELETE FROM docs WHERE rowid=?", (row[0],))

    def upsert(self, rec: dict, body: str) -> None:
        body = body or ""
        with self._db:
            self._evict("id", rec["id"])
            self._evict("path", rec["path"])
            tags = [str(t) for t in (rec.get("tags") or [])]
            values = {
                "id": rec["id"],
                "project": rec.get("project") or "",
                "type": rec.get("type"),
                "path": rec["path"],
                "title": rec.get("title") or "",
                "summary": rec.get("summary") or "",
                "status": rec.get("status"),
                "tags": json.dumps(tags, ensure_ascii=False),
                "pinned": 1 if rec.get("pinned") else 0,
                "links": json.dumps(rec.get("links") or {}, ensure_ascii=False),
                "source": json.dumps(rec.get("source") or {}, ensure_ascii=False),
                "created": rec.get("created"),
                "updated": rec.get("updated"),
                "version": rec.get("version"),
                "mtime": float(rec.get("mtime") or 0.0),
                "size": int(rec.get("size") if rec.get("size") is not None else len(body)),
                "deleted": 1 if rec.get("deleted") else 0,
                "deleted_at": rec.get("deleted_at"),
                "original_path": rec.get("original_path"),
                "body": body,
            }
            cols = ", ".join(values)
            marks = ", ".join("?" for _ in values)
            cur = self._db.execute(
                f"INSERT INTO docs ({cols}) VALUES ({marks})", tuple(values.values())
            )
            if not values["deleted"]:
                title, summary = values["title"], values["summary"]
                tags_text = " ".join(tags)
                self._db.execute(
                    "INSERT INTO docs_fts(rowid, title, tags, summary, body, title_n, tags_n,"
                    " summary_n, body_n) VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        cur.lastrowid, title, tags_text, summary, body,
                        textnorm.normalize(title), textnorm.normalize(tags_text),
                        textnorm.normalize(summary), textnorm.normalize(body),
                    ),
                )

    def remove_path(self, path: str) -> None:
        with self._db:
            self._evict("path", path)

    # -- point reads ---------------------------------------------------------------------------

    def get(self, id: str) -> dict | None:
        row = self._db.execute("SELECT * FROM docs WHERE id=?", (id,)).fetchone()
        return _rec_from_row(row) if row else None

    def get_by_path(self, path: str) -> dict | None:
        row = self._db.execute("SELECT * FROM docs WHERE path=?", (path,)).fetchone()
        return _rec_from_row(row) if row else None

    def body(self, id: str) -> str | None:
        row = self._db.execute("SELECT body FROM docs WHERE id=?", (id,)).fetchone()
        return row[0] if row else None

    def file_states(self) -> dict[str, tuple[float, int]]:
        return {
            r[0]: (r[1], r[2])
            for r in self._db.execute("SELECT path, mtime, size FROM docs").fetchall()
        }

    def ids_for_prefix(self, path_prefix: str) -> list[str]:
        n = len(path_prefix)
        return [
            r[0]
            for r in self._db.execute(
                "SELECT id FROM docs WHERE substr(path, 1, ?)=? ORDER BY path", (n, path_prefix)
            ).fetchall()
        ]

    # -- filters -------------------------------------------------------------------------------

    @staticmethod
    def _filters(
        *,
        projects: list[str] | None = None,
        type: str | None = None,
        status: str | list[str] | None = None,
        exclude_status: list[str] | None = None,
        tags: list[str] | None = None,
        pinned: bool | None = None,
        deleted: bool = False,
    ) -> tuple[list[str], list[Any]]:
        where = ["d.deleted=?"]
        args: list[Any] = [1 if deleted else 0]
        if projects is not None:
            if projects:
                where.append(f"d.project IN ({','.join('?' * len(projects))})")
                args.extend(projects)
            else:
                where.append("0")
        if type is not None:
            where.append("d.type=?")
            args.append(type)
        st = _as_list(status)
        if st is not None:
            if st:
                where.append(f"d.status IN ({','.join('?' * len(st))})")
                args.extend(st)
            else:
                where.append("0")
        if exclude_status:
            where.append(
                f"(d.status IS NULL OR d.status NOT IN ({','.join('?' * len(exclude_status))}))"
            )
            args.extend(exclude_status)
        for tag in tags or []:
            where.append("EXISTS (SELECT 1 FROM json_each(d.tags) WHERE value=?)")
            args.append(tag)
        if pinned is not None:
            where.append("d.pinned=?")
            args.append(1 if pinned else 0)
        return where, args

    # -- search / list -------------------------------------------------------------------------

    def search(
        self,
        query: str,
        *,
        projects: list[str] | None = None,
        type: str | None = None,
        status: str | list[str] | None = None,
        tags: list[str] | None = None,
        limit: int = 10,
    ) -> list[dict]:
        fts = textnorm.build_fts_query(query)
        if fts is None:
            return []
        where, args = self._filters(projects=projects, type=type, status=status, tags=tags)
        low = ",".join(f"'{s}'" for s in _LOW_STATUSES)
        sql = (
            "SELECT d.*, bm25(docs_fts, 10, 5, 3, 1, 10, 5, 3, 1) * "
            f"(CASE WHEN d.status IN ({low}) THEN 0.5 ELSE 1.0 END) AS score "
            "FROM docs_fts JOIN docs d ON d.rowid = docs_fts.rowid "
            f"WHERE docs_fts MATCH ? AND {' AND '.join(where)} "
            "ORDER BY score, d.updated DESC LIMIT ?"
        )
        try:
            rows = self._db.execute(sql, [fts, *args, max(0, int(limit))]).fetchall()
        except sqlite3.OperationalError:
            return []
        hits = []
        for row in rows:
            rec = _rec_from_row(row)
            rec["snippet"] = textnorm.make_snippet(row["body"], query)
            rec["score"] = row["score"]
            hits.append(rec)
        return hits

    def list(
        self,
        *,
        projects: list[str] | None = None,
        type: str | None = None,
        status: str | list[str] | None = None,
        exclude_status: list[str] | None = None,
        tags: list[str] | None = None,
        pinned: bool | None = None,
        deleted: bool = False,
        sort: str = "updated",
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict], int]:
        where, args = self._filters(
            projects=projects, type=type, status=status, exclude_status=exclude_status,
            tags=tags, pinned=pinned, deleted=deleted,
        )
        order = {
            "updated": "d.updated DESC, d.title COLLATE NOCASE",
            "created": "d.created DESC, d.title COLLATE NOCASE",
            "title": "lower(d.title), d.path",
        }.get(sort)
        if order is None:
            raise ValueError(f"unknown sort: {sort}")
        cond = " AND ".join(where)
        total = self._db.execute(f"SELECT count(*) FROM docs d WHERE {cond}", args).fetchone()[0]
        rows = self._db.execute(
            f"SELECT d.* FROM docs d WHERE {cond} ORDER BY {order}, d.id LIMIT ? OFFSET ?",
            [*args, max(0, int(limit)), max(0, int(offset))],
        ).fetchall()
        return [_rec_from_row(r) for r in rows], total

    def counts(self, projects: list[str] | None = None) -> dict[str, dict[str, int]]:
        where, args = self._filters(projects=projects)
        out: dict[str, dict[str, int]] = {}
        for r in self._db.execute(
            f"SELECT d.project, d.type, count(*) FROM docs d WHERE {' AND '.join(where)} "
            "GROUP BY d.project, d.type",
            args,
        ).fetchall():
            out.setdefault(r[0], {})[r[1]] = r[2]
        return out

    def top_tags(self, projects: list[str] | None = None, limit: int = 10) -> list[tuple[str, int]]:
        where, args = self._filters(projects=projects)
        rows = self._db.execute(
            "SELECT j.value AS tag, count(*) AS n FROM docs d, json_each(d.tags) j "
            f"WHERE {' AND '.join(where)} GROUP BY j.value ORDER BY n DESC, tag LIMIT ?",
            [*args, max(0, int(limit))],
        ).fetchall()
        return [(r[0], r[1]) for r in rows]
