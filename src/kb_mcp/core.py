"""The KB service: validation, error hints, result shapes and the Markdown <-> index sync.

The MCP tools in `server.py` are thin wrappers over `KB` methods. Every public method runs under one
`RLock` (sync tools run in worker threads; the watcher calls `handle_changes` from another thread).
"""

from __future__ import annotations

import functools
import logging
import os
import re
import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import edits as edits_mod
from . import guide
from .config import Settings
from .docmodel import (
    DEFAULT_STATUS,
    PROTECTED_KEYS,
    STATUSES,
    FrontmatterError,
    TypeDef,
    first_h1,
    load_types,
    missing_headings,
    new_id,
    now_iso,
    parse,
    serialize,
    slugify,
    today,
    version_of,
)
from .errors import (
    DUPLICATE,
    MISSING_HEADINGS,
    NOT_FOUND,
    PROJECT_UNKNOWN,
    VALIDATION,
    VERSION_CONFLICT,
    KBError,
)
from .fsutil import atomic_write
from .index import Index
from .projects import GLOBAL, SLUG_RE, ProjectRegistry, is_valid_slug
from .textnorm import similarity, token_similarity

log = logging.getLogger(__name__)

# Strong duplicate (token Jaccard over lemmas, `textnorm.token_similarity`):
# (title >= TITLE_DUP and summary >= SUMMARY_WITH_TITLE_DUP) or summary >= SUMMARY_DUP.
# Token-based on purpose: "Phase 1 results"/"Phase 2 results" must not collide (char ratios say 0.93).
TITLE_DUP = 0.8
SUMMARY_WITH_TITLE_DUP = 0.5
SUMMARY_DUP = 0.9
WEAK_DUP = 0.35
MTIME_NEWER_SECS = 60

SCOPES = ("project+global", "project", "global", "all")
SORTS = ("updated", "created", "title")
LOW_STATUSES = ["superseded", "archived"]
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

NO_HITS_HINT = (
    "No hits. Try 2–3 rephrasings: synonyms, the other language (RU↔EN), shorter or partial words; then scope='all'."
)


def _locked(fn):
    @functools.wraps(fn)
    def wrapper(self: KB, *args, **kwargs):
        with self._lock:
            self.projects.reload_if_changed()
            return fn(self, *args, **kwargs)

    return wrapper


def _bad(message: str, hint: str | None = None, **data: Any) -> KBError:
    return KBError(VALIDATION, message, hint, **data)


def _iso_from_mtime(mtime: float) -> str:
    return datetime.fromtimestamp(mtime, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(value: str) -> float | None:
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
    except ValueError:
        return None


def _cut(text: str | None, n: int = 140) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n].rstrip() + "…"


def _clean_tags(tags: Any) -> list[str]:
    if tags is None:
        return []
    if not isinstance(tags, list) or not all(isinstance(t, str) and t.strip() for t in tags):
        raise _bad("tags must be a list of non-empty strings", "e.g. tags=['auth','jwt']")
    out: list[str] = []
    for t in tags:
        if t.strip() not in out:
            out.append(t.strip())
    return out


def _clean_links(links: Any) -> dict[str, list[str]]:
    if links is None:
        return {}
    if not isinstance(links, dict):
        raise _bad("links must be an object of key -> list of ids", "e.g. links={'supersedes': ['<id>']}")
    out: dict[str, list[str]] = {}
    for k, v in links.items():
        if not isinstance(k, str) or not k or not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise _bad("links must map a key to a list of id strings", "e.g. links={'supersedes': ['<id>']}")
        if v:
            out[k] = list(v)
    return out


def _lenient_links(value: Any) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(v, str):
                v = [v]
            if isinstance(k, str) and isinstance(v, list):
                items = [x for x in v if isinstance(x, str)]
                if items:
                    out[k] = items
    return out


def _lenient_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [str(t) for t in value if isinstance(t, (str, int, float)) and str(t).strip()]
    return []


def _ts(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


class KB:
    """Knowledge-base service over a data dir of Markdown files and a derived SQLite index."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir = settings.data_dir
        self.index = Index(settings.index_path)
        self.projects = ProjectRegistry(settings.data_dir)
        self.types: dict[str, TypeDef] = load_types(settings.data_dir)
        self.folder_to_type = {td.folder: td.name for td in self.types.values()}
        self._lock = threading.RLock()
        self.invalid: dict[str, str] = {}
        self._invalid_stat: dict[str, tuple[float, int]] = {}

    # ------------------------------------------------------------------ paths

    def _abs(self, rel: str) -> Path:
        return self.data_dir / rel

    def _rel(self, path: Path) -> str:
        return Path(path).relative_to(self.data_dir).as_posix()

    def _derive_live(self, rel: str) -> tuple[str, str] | None:
        parts = rel.split("/")
        if not rel.endswith(".md") or any(p.startswith(".") or not p for p in parts):
            return None
        if parts[0] == "projects":
            if len(parts) < 4 or not is_valid_slug(parts[1]) or not SLUG_RE.match(parts[1]):
                return None
            folder, project = parts[2], parts[1]
        elif parts[0] == GLOBAL:
            if len(parts) < 3:
                return None
            folder, project = parts[1], GLOBAL
        else:
            return None
        type_name = self.folder_to_type.get(folder)
        return (project, type_name) if type_name else None

    def derive(self, rel: str) -> tuple[str, str, bool, str | None, str | None] | None:
        """(project, type, deleted, original_path, deleted_at) for a data-dir-relative path, or None."""
        if not rel.endswith(".md"):
            return None
        parts = rel.split("/")
        if parts[0] == ".trash":
            if len(parts) < 3 or not _DATE_RE.match(parts[1]):
                return None
            original = "/".join(parts[2:])
            inner = self._derive_live(original)
            if inner is None:
                return None
            return inner[0], inner[1], True, original, f"{parts[1]}T00:00:00Z"
        live = self._derive_live(rel)
        if live is None:
            log.debug("not indexed: %s", rel)
            return None
        return live[0], live[1], False, None, None

    def _unique_rel(self, rel: str) -> str:
        base = rel[:-3]
        cand, n = rel, 2
        while self._abs(cand).exists():
            cand = f"{base}-{n}.md"
            n += 1
        return cand

    def _doc_rel(self, project: str, type_name: str, title: str) -> str:
        folder = self.types[type_name].folder
        prefix = GLOBAL if project == GLOBAL else f"projects/{project}"
        return self._unique_rel(f"{prefix}/{folder}/{today()}-{slugify(title)}.md")

    # ------------------------------------------------------------------ records and sync

    def _build_rec(
        self,
        meta: dict[str, Any],
        body: str,
        rel: str,
        project: str,
        type_name: str,
        version: str,
        mtime: float,
        size: int,
        deleted: bool = False,
        deleted_at: str | None = None,
        original_path: str | None = None,
    ) -> dict[str, Any]:
        stem = Path(rel).stem
        title = meta.get("title")
        if not isinstance(title, str) or not title.strip():
            title = first_h1(body) or stem
        summary = meta.get("summary")
        status = meta.get("status")
        created = _ts(meta.get("created"))
        updated = _ts(meta.get("updated")) or created or _iso_from_mtime(mtime)
        # Hand edits keep the old frontmatter `updated`; index the file mtime instead when it is clearly newer.
        # (Index only: the file is never rewritten for this. Server writes set both together, so they stay within 60 s.)
        fm_dt = _parse_ts(updated)
        if fm_dt is not None and mtime - fm_dt > MTIME_NEWER_SECS:
            updated = _iso_from_mtime(mtime)
        source = meta.get("source")
        return {
            "id": str(meta["id"]),
            "project": project,
            "type": type_name,
            "path": rel,
            "title": title,
            "summary": summary if isinstance(summary, str) else "",
            "status": status if status in STATUSES else DEFAULT_STATUS,
            "tags": _lenient_tags(meta.get("tags")),
            "pinned": bool(meta.get("pinned")),
            "links": _lenient_links(meta.get("links")),
            "source": source if isinstance(source, dict) else {},
            "created": created or updated,
            "updated": updated,
            "version": version,
            "mtime": mtime,
            "size": size,
            "deleted": deleted,
            "deleted_at": deleted_at,
            "original_path": original_path,
        }

    def _index_written(
        self,
        rel: str,
        meta: dict[str, Any],
        body: str,
        project: str,
        type_name: str,
        **trash: Any,
    ) -> dict[str, Any]:
        """Write meta+body to `rel` atomically and index it from the bytes just written."""
        data = serialize(meta, body).encode("utf-8")
        path = self._abs(rel)
        atomic_write(path, data)
        return self._index_bytes(rel, meta, body, project, type_name, data, **trash)

    def _index_bytes(
        self, rel: str, meta: dict[str, Any], body: str, project: str, type_name: str, data: bytes, **trash: Any
    ) -> dict[str, Any]:
        st = os.stat(self._abs(rel))
        rec = self._build_rec(
            meta, body, rel, project, type_name, version_of(data), st.st_mtime, st.st_size, **trash
        )
        self.index.upsert(rec, body)
        self.invalid.pop(rel, None)
        self._invalid_stat.pop(rel, None)
        return rec

    def _sync_file(self, abs_path: Path) -> str:
        rel = self._rel(abs_path)
        derived = self.derive(rel)
        if derived is None:
            if self.index.get_by_path(rel):
                self.index.remove_path(rel)
            self.invalid.pop(rel, None)
            self._invalid_stat.pop(rel, None)
            return "ignored"
        project, type_name, deleted, original_path, deleted_at = derived
        try:
            data = abs_path.read_bytes()
            st = os.stat(abs_path)
        except FileNotFoundError:
            self.index.remove_path(rel)
            self.invalid.pop(rel, None)
            self._invalid_stat.pop(rel, None)
            return "ignored"
        version = version_of(data)
        row = self.index.get_by_path(rel)
        if (
            row
            and row["version"] == version
            and row["project"] == project
            and row["type"] == type_name
            and row["deleted"] == deleted
        ):
            if (row["mtime"], row["size"]) != (st.st_mtime, st.st_size):
                row["mtime"], row["size"] = st.st_mtime, st.st_size
                self.index.upsert(row, self.index.body(row["id"]) or "")
            self.invalid.pop(rel, None)
            return "unchanged"
        try:
            doc = parse(data.decode("utf-8"))
        except (FrontmatterError, UnicodeDecodeError) as err:
            self.invalid[rel] = str(err)
            self._invalid_stat[rel] = (st.st_mtime, st.st_size)
            log.warning("invalid frontmatter in %s: %s", rel, err)
            self.index.remove_path(rel)
            return "invalid"
        self.invalid.pop(rel, None)
        self._invalid_stat.pop(rel, None)
        meta, body = dict(doc.meta), doc.body
        changed = False
        injected = False
        if not meta.get("id"):
            injected = changed = True
            meta["id"] = new_id()
            if not (isinstance(meta.get("title"), str) and meta["title"].strip()):
                meta["title"] = first_h1(body) or abs_path.stem
            if not isinstance(meta.get("summary"), str):
                meta["summary"] = ""
            created = _ts(meta.get("created"))
            meta["created"] = created or _iso_from_mtime(st.st_mtime)
            meta["updated"] = _ts(meta.get("updated")) or meta["created"]
        else:
            meta["id"] = str(meta["id"])
            other = self.index.get(meta["id"])
            if other and other["path"] != rel and self._abs(other["path"]).is_file():
                other_abs = self._abs(other["path"])
                if self._file_id(other_abs) == meta["id"]:
                    try:
                        other_mtime = os.stat(other_abs).st_mtime
                    except OSError:
                        other_mtime = st.st_mtime
                    if st.st_mtime < other_mtime and self._reassign_id(other_abs):
                        # This file is the older one and keeps the id; the newer copy gets a fresh one.
                        log.warning(
                            "duplicate id %s in %s and %s: kept by older %s, new id for %s",
                            meta["id"], rel, other["path"], rel, other["path"],
                        )
                    else:
                        log.warning(
                            "duplicate id %s in %s (also %s): assigning a new id to %s",
                            meta["id"], rel, other["path"], rel,
                        )
                        meta["id"] = new_id()
                        changed = True
        if changed:
            data = serialize(meta, body).encode("utf-8")
            atomic_write(abs_path, data)
        self._index_bytes(
            rel, meta, body, project, type_name, data, deleted=deleted, deleted_at=deleted_at, original_path=original_path
        )
        return "injected" if injected else "indexed"

    def _reassign_id(self, abs_path: Path) -> bool:
        """Give `abs_path` a fresh id (rewrites the file) and re-index it; False if it could not be done."""
        try:
            doc = parse(abs_path.read_text(encoding="utf-8"))
        except (OSError, FrontmatterError, UnicodeDecodeError):
            return False
        meta = dict(doc.meta)
        meta["id"] = new_id()
        try:
            atomic_write(abs_path, serialize(meta, doc.body).encode("utf-8"))
        except OSError:
            return False
        self.index.remove_path(self._rel(abs_path))
        self._sync_file(abs_path)
        return True

    @staticmethod
    def _file_id(path: Path) -> str | None:
        try:
            value = parse(path.read_text(encoding="utf-8")).meta.get("id")
        except (OSError, FrontmatterError, UnicodeDecodeError):
            return None
        return str(value) if value else None

    def _reload_types(self) -> None:
        self.types = load_types(self.data_dir)
        self.folder_to_type = {td.folder: td.name for td in self.types.values()}

    def _walk_md(self) -> Iterable[Path]:
        for root, dirs, files in os.walk(self.data_dir):
            at_top = Path(root) == self.data_dir
            dirs[:] = [d for d in dirs if not d.startswith(".") or (at_top and d == ".trash")]
            for name in files:
                if name.endswith(".md") and not name.startswith("."):
                    yield Path(root) / name

    def _scan_all(self, force: bool = False) -> dict[str, int]:
        self.projects.reload_if_changed()
        self._reload_types()
        states = self.index.file_states()
        seen: set[str] = set()
        seen_invalid: set[str] = set()
        stats = {"indexed": 0, "removed": 0, "injected": 0, "invalid": 0}
        for path in self._walk_md():
            rel = self._rel(path)
            if self.derive(rel) is None:
                continue
            seen.add(rel)
            try:
                st = os.stat(path)
            except FileNotFoundError:
                continue
            sig = (st.st_mtime, st.st_size)
            if not force:
                if states.get(rel) == sig:
                    continue
                if rel in self.invalid and self._invalid_stat.get(rel) == sig:
                    seen_invalid.add(rel)
                    continue
            result = self._sync_file(path)
            if result == "indexed":
                stats["indexed"] += 1
            elif result == "injected":
                stats["indexed"] += 1
                stats["injected"] += 1
        for rel in states:
            if rel not in seen and self.index.get_by_path(rel):
                self.index.remove_path(rel)
                stats["removed"] += 1
        for rel in list(self.invalid):
            if rel not in seen:
                self.invalid.pop(rel, None)
                self._invalid_stat.pop(rel, None)
        stats["invalid"] = len(self.invalid)
        return stats

    @_locked
    def scan_all(self) -> dict[str, int]:
        return self._scan_all()

    @_locked
    def reindex(self) -> dict[str, int]:
        self.index.clear()
        self.invalid.clear()
        self._invalid_stat.clear()
        return self._scan_all(force=True)

    @_locked
    def handle_changes(self, paths: Iterable[str | Path]) -> None:
        need_scan = False
        for raw in paths:
            path = Path(raw)
            try:
                rel = self._rel(path)
            except ValueError:
                try:
                    rel = path.resolve().relative_to(self.data_dir.resolve()).as_posix()
                    path = self.data_dir / rel
                except (ValueError, OSError):
                    continue
            parts = rel.split("/")
            if rel == "projects.yaml":
                self.projects.reload_if_changed()
                continue
            if rel == "kb.yaml":
                self._reload_types()
                self._scan_all(force=True)
                need_scan = False
                continue
            start = 1 if parts[0] == ".trash" else 0
            if any(p.startswith(".") for p in parts[start:]):
                continue
            if rel.endswith(".md"):
                if path.exists():
                    self._sync_file(path)
                else:
                    self.index.remove_path(rel)
                    self.invalid.pop(rel, None)
                    self._invalid_stat.pop(rel, None)
            elif path.is_dir() or not path.exists():
                need_scan = True
        if need_scan:
            self._scan_all()

    def close(self) -> None:
        with self._lock:
            self.index.close()

    # ------------------------------------------------------------------ validation helpers

    @staticmethod
    def _unknown_project(project: Any) -> KBError:
        return KBError(
            PROJECT_UNKNOWN,
            f"Unknown project '{project}'",
            hint="Call kb_resolve_project with git_remote/dir, or kb_projects to list projects; "
            "ask the user before creating one with kb_project_create.",
        )

    def _need_project(self, project: str | None) -> str:
        if not project or not isinstance(project, str) or not self.projects.exists(project):
            raise self._unknown_project(project)
        return project

    def _need_type(self, type_name: Any) -> TypeDef:
        if not isinstance(type_name, str) or type_name not in self.types:
            raise _bad(f"Unknown type '{type_name}'", f"Valid types: {', '.join(self.types)}")
        return self.types[type_name]

    @staticmethod
    def _need_status(status: Any) -> str:
        if status not in STATUSES:
            raise _bad(f"Invalid status '{status}'", f"Valid statuses: {', '.join(STATUSES)}")
        return status

    def _scope_projects(self, project: str | None, scope: str) -> tuple[list[str] | None, str, str | None]:
        if scope not in SCOPES:
            raise _bad(f"Invalid scope '{scope}'", f"Valid scopes: {', '.join(SCOPES)}")
        note = None
        if scope in ("project+global", "project") and not project:
            return None, "all", "no project given; searched all projects"
        if scope in ("project+global", "project"):
            self._need_project(project)
        if scope == "project+global":
            return ([project, GLOBAL] if project != GLOBAL else [GLOBAL]), scope, note  # type: ignore[list-item]
        if scope == "project":
            return [project], scope, note  # type: ignore[list-item]
        if scope == "global":
            return [GLOBAL], scope, note
        return None, scope, note

    def _all_docs(self, **kw: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        offset = 0
        while True:
            page, total = self.index.list(limit=500, offset=offset, **kw)
            out.extend(page)
            offset += len(page)
            if not page or offset >= total:
                return out

    def _not_found(self, id_: str, hint: str | None = None) -> KBError:
        return KBError(
            NOT_FOUND,
            f"No document with id {id_}",
            hint=hint or "Find it with kb_search or kb_list; trashed docs: kb_list(deleted=true).",
        )

    def _load(self, id_: str, live: bool) -> tuple[dict[str, Any], dict[str, Any], str, str]:
        """(rec, meta, body, version) from the CURRENT file bytes; re-syncs the index when it is stale."""
        rec = self.index.get(id_) if isinstance(id_, str) else None
        if rec is None:
            raise self._not_found(id_)
        if live and rec["deleted"]:
            raise self._not_found(id_, "It is in the trash; kb_restore(id) first.")
        path = self._abs(rec["path"])
        if not path.is_file():
            self._sync_file(path)
            raise self._not_found(id_)
        data = path.read_bytes()
        if version_of(data) != rec["version"]:
            self._sync_file(path)
            rec = self.index.get_by_path(rec["path"])
            if rec is None or rec["id"] != id_:
                raise self._not_found(id_)
            data = path.read_bytes()
        doc = parse(data.decode("utf-8"))
        return rec, doc.meta, doc.body, version_of(data)

    # ------------------------------------------------------------------ projects

    @_locked
    def resolve_project(self, git_remote=None, dir=None, subpath=None, project=None, extra=None) -> dict:
        res = self.projects.resolve(git_remote=git_remote, dir=dir, subpath=subpath, project=project, extra=extra)
        if res.get("status") == "unknown":
            res["hint"] = (
                "Ask the user: link this location to an existing project (kb_project_update with add_match) "
                "or create one (kb_project_create). Do not guess."
            )
        elif res.get("status") == "ambiguous":
            res["hint"] = "Ask the user which project; then link this location with kb_project_update add_match."
        return res

    def _docs_info(self, counts: dict[str, int] | None) -> dict[str, Any]:
        by_type = dict(counts or {})
        return {"total": sum(by_type.values()), "by_type": by_type}

    @_locked
    def list_projects(self) -> dict:
        counts = self.index.counts()
        items = []
        for p in self.projects.all():
            items.append(
                {
                    "slug": p["slug"],
                    "description": p.get("description", ""),
                    "registered": p.get("registered", False),
                    "docs": self._docs_info(counts.get(p["slug"])),
                    "match": p.get("match", []),
                    "meta": p.get("meta", {}),
                }
            )
        return {"projects": items, "global": {"docs": self._docs_info(counts.get(GLOBAL))}}

    @_locked
    def create_project(self, slug, description, git_remote=None, dir=None, subpath=None, meta=None) -> dict:
        return self.projects.create(slug, description, git_remote=git_remote, dir=dir, subpath=subpath, meta=meta)

    @_locked
    def update_project(
        self, slug, description=None, add_match=None, remove_match=None, meta=None, rename_to=None
    ) -> dict:
        target = slug
        if rename_to:
            if slug == GLOBAL or not self.projects.exists(slug):
                raise self._unknown_project(slug)
            self.projects.rename(slug, rename_to)
            src = self.data_dir / "projects" / slug
            dst = self.data_dir / "projects" / rename_to
            if src.is_dir():
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(src, dst)
            trash = self.data_dir / ".trash"
            if trash.is_dir():
                for day in trash.iterdir():
                    tsrc = day / "projects" / slug
                    tdst = day / "projects" / rename_to
                    if tsrc.is_dir() and not tdst.exists():
                        os.replace(tsrc, tdst)
            self._scan_all()
            target = rename_to
        if any(v is not None for v in (description, add_match, remove_match, meta)) or not rename_to:
            result = self.projects.update(
                target, description=description, add_match=add_match, remove_match=remove_match, meta=meta
            )
        else:
            result = self.projects.get(target) or {}
        if rename_to:
            result = dict(result, renamed_from=slug)
        return result

    # ------------------------------------------------------------------ context

    @_locked
    def context(self, project: str) -> str:
        self._need_project(project)
        reminder = guide.checkpoint_reminder(self.settings.save_mode)
        info = self.projects.get(project) or {}
        desc = info.get("description") or ""
        counts = self.index.counts([project]).get(project, {})
        total = sum(counts.values())
        parts = []
        for name, td in self.types.items():
            if counts.get(name):
                parts.append(f"{td.folder} {counts[name]}")
        header = project + (f" — {desc}" if desc else "") + f" · {total} {'doc' if total == 1 else 'docs'}"
        if parts:
            header += f" ({', '.join(parts)})"
        lines = [header]
        if total == 0:
            lines.append("No docs yet.")

        scope = [project] if project == GLOBAL else [project, GLOBAL]
        shown: set[str] = set()

        def date(rec: dict[str, Any]) -> str:
            return (rec.get("updated") or "")[:10]

        pinned = self.index.list(projects=scope, pinned=True, sort="updated", limit=10)[0]
        if pinned:
            lines.append("PINNED:")
            for r in pinned:
                shown.add(r["id"])
                pre = "global · " if r["project"] == GLOBAL and project != GLOBAL else ""
                lines.append(f"- [{r['id']}] {pre}{r['type']} · {r['title']} — {(_cut(r['summary']) or '(no summary)')}")
        plans = []
        if "plan" in self.types:
            for st in ("draft", "active"):
                plans += self.index.list(projects=[project], type="plan", status=st, sort="updated", limit=10)[0]
            plans.sort(key=lambda r: r["updated"] or "", reverse=True)
            plans = plans[:10]
        if plans:
            lines.append("ACTIVE PLANS:")
            for r in plans:
                shown.add(r["id"])
                lines.append(f"- [{r['id']}] {r['title']} — {r['status']} · {date(r)} — {(_cut(r['summary']) or '(no summary)')}")
        recent_all = self.index.list(
            projects=[project], exclude_status=LOW_STATUSES, sort="updated", limit=40
        )[0]
        recent = [r for r in recent_all if r["id"] not in shown][:10]
        if recent:
            lines.append("RECENT:")
            for r in recent:
                lines.append(f"- [{r['id']}] {r['type']} · {r['title']} · {date(r)} — {(_cut(r['summary']) or '(no summary)')}")
        tags = self.index.top_tags([project], limit=10)
        if tags:
            lines.append("TOP TAGS: " + " ".join(f"{t}({n})" for t, n in tags))
        hk = []
        missing = [r for r in self._all_docs(projects=scope) if not (r["summary"] or "").strip()]
        if missing:
            listed = "; ".join(f"[{r['id']}] {_cut(r['title'], 60)}" for r in missing[:5])
            hk.append(f"{len(missing)} doc{'s' if len(missing) != 1 else ''} missing summary: {listed}")
        prefixes = (f"projects/{project}/", f"{GLOBAL}/") if project != GLOBAL else (f"{GLOBAL}/",)
        bad = sorted(p for p in self.invalid if p.startswith(prefixes))
        if bad:
            hk.append(f"{len(bad)} file{'s' if len(bad) != 1 else ''} with invalid frontmatter: " + ", ".join(bad))
        if hk:
            lines.append("HOUSEKEEPING: " + " · ".join(hk))
        lines.append(reminder)
        return "\n".join(lines)

    # ------------------------------------------------------------------ search / list / get

    @_locked
    def search(self, query, project=None, scope="project+global", type=None, status=None, tags=None, limit=10) -> dict:
        if not isinstance(query, str) or not query.strip():
            raise _bad("query must not be empty", "pass a few keywords, e.g. 'jwt refresh token'")
        projects, eff_scope, note = self._scope_projects(project, scope)
        if type is not None:
            self._need_type(type)
        if status is not None:
            self._need_status(status)
        tag_list = _clean_tags(tags) or None
        limit = max(1, min(int(limit), 50))
        hits = self.index.search(
            query, projects=projects, type=type, status=status, tags=tag_list, limit=limit
        )
        out = {
            "hits": [
                {
                    "id": h["id"],
                    "title": h["title"],
                    "type": h["type"],
                    "project": h["project"],
                    "status": h["status"],
                    "summary": h["summary"],
                    "snippet": h.get("snippet", ""),
                    "updated": h["updated"],
                    "tags": h["tags"],
                }
                for h in hits
            ],
            "scope": eff_scope,
            "project": project,
            "reminder": guide.checkpoint_reminder(self.settings.save_mode),
        }
        if note:
            out["note"] = note
        if not hits:
            out["hint"] = NO_HITS_HINT
        return out

    @_locked
    def list_docs(
        self, project=None, scope="project+global", type=None, status=None, tags=None, deleted=False,
        sort="updated", limit=20, offset=0,
    ) -> dict:
        if sort not in SORTS:
            raise _bad(f"Invalid sort '{sort}'", f"Valid sorts: {', '.join(SORTS)}")
        projects, eff_scope, note = self._scope_projects(project, scope)
        if type is not None:
            self._need_type(type)
        if status is not None:
            self._need_status(status)
        tag_list = _clean_tags(tags) or None
        limit = max(1, min(int(limit), 100))
        offset = max(0, int(offset))
        page, total = self.index.list(
            projects=projects, type=type, status=status, tags=tag_list, deleted=bool(deleted),
            sort=sort, limit=limit, offset=offset,
        )
        items = []
        for r in page:
            item = {k: r[k] for k in ("id", "title", "type", "project", "status", "summary", "updated", "tags", "pinned")}
            if deleted:
                item.update(deleted_at=r["deleted_at"], original_path=r["original_path"], path=r["path"])
            items.append(item)
        out = {"items": items, "total": total, "offset": offset, "limit": limit, "scope": eff_scope}
        if note:
            out["note"] = note
        return out

    @_locked
    def get(self, id, line_numbers=False) -> dict:
        rec, meta, body, version = self._load(id, live=False)
        out_meta = dict(meta)
        out_meta["project"] = rec["project"]
        out_meta["type"] = rec["type"]
        if rec["deleted"]:
            out_meta.update(deleted=True, deleted_at=rec["deleted_at"], original_path=rec["original_path"])
        if line_numbers:
            body = "\n".join(f"{n:>4}\t{line}" for n, line in enumerate(body.split("\n"), 1))
        return {"id": rec["id"], "meta": out_meta, "body": body, "version": version, "path": rec["path"]}

    # ------------------------------------------------------------------ create

    def _need_live_ids(self, ids: list[str], what: str) -> None:
        for i in ids:
            r = self.index.get(i)
            if r is None or r["deleted"]:
                raise KBError(
                    NOT_FOUND,
                    f"No document with id {i} ({what})",
                    hint="Find it with kb_search or kb_list; trashed docs: kb_list(deleted=true).",
                )

    def _mark_superseded(self, ids: list[str], skip: str | None = None) -> list[str]:
        done = []
        for i in ids:
            if i == skip:
                continue
            rec, meta, body, _ = self._load(i, live=True)
            meta = dict(meta)
            meta["status"] = "superseded"
            meta["updated"] = now_iso()
            self._index_written(rec["path"], meta, body, rec["project"], rec["type"])
            done.append(i)
        return done

    @_locked
    def create(
        self, project, type, title, summary, body, tags=None, status="active", links=None, pinned=False,
        source=None, confirm_new=False, machine=None,
    ) -> dict:
        self._need_project(project)
        typedef = self._need_type(type)
        if not isinstance(title, str) or not title.strip():
            raise _bad("title must not be empty", "give a short descriptive title")
        title = title.strip()
        if not isinstance(summary, str) or not summary.strip():
            raise _bad("summary must not be empty", "summary is required: 1–2 sentences saying what this is and the outcome")
        summary = summary.strip()
        self._need_status(status)
        tag_list = _clean_tags(tags)
        link_map = _clean_links(links)
        if not isinstance(body, str):
            raise _bad("body must be a string")
        body = body.replace("\r\n", "\n").strip("\n")
        if source is not None and not isinstance(source, dict):
            raise _bad("source must be an object", "e.g. source={'agent': 'claude-code'}")
        missing = missing_headings(body, typedef.required_headings)
        if missing:
            raise KBError(
                MISSING_HEADINGS,
                f"Body of a '{type}' needs these headings: {', '.join(missing)}",
                hint="Structure the body with these headings (template included).",
                missing=missing,
                template=typedef.template,
            )
        supersedes = link_map.get("supersedes", [])
        self._need_live_ids(supersedes, "links.supersedes")

        strong = self._strong_duplicates(project, type, title, summary)
        if strong and not confirm_new and not supersedes:
            raise KBError(
                DUPLICATE,
                f"{len(strong)} similar document(s) already exist in this project",
                hint="Update one of these (kb_get, then kb_update), or create with links.supersedes=[id] if this "
                "replaces it, or confirm_new=true if it is genuinely different.",
                matches=strong,
            )
        strong_ids = {m["id"] for m in strong}
        possible = self._weak_duplicates(project, title, summary, exclude=set(supersedes) | (strong_ids if not (confirm_new or supersedes) else set()))

        now = now_iso()
        meta: dict[str, Any] = {"id": new_id(), "title": title, "summary": summary, "status": status}
        if tag_list:
            meta["tags"] = tag_list
        if pinned:
            meta["pinned"] = True
        if link_map:
            meta["links"] = link_map
        src = {k: v for k, v in (source or {}).items() if v not in (None, "", [], {})}
        if machine:
            src["machine"] = machine
        if src:
            meta["source"] = src
        meta["created"] = meta["updated"] = now
        rel = self._doc_rel(project, type, title)
        rec = self._index_written(rel, meta, body, project, type)
        superseded = self._mark_superseded(supersedes, skip=meta["id"])
        return {
            "id": meta["id"],
            "version": rec["version"],
            "path": rel,
            "possible_duplicates": possible,
            "superseded": superseded,
            "size": {"before": 0, "after": len(body), "delta": len(body)},
        }

    def _strong_duplicates(self, project: str, type_name: str, title: str, summary: str) -> list[dict[str, Any]]:
        out = []
        for r in self._all_docs(projects=[project], type=type_name, exclude_status=LOW_STATUSES):
            st = token_similarity(title, r["title"] or "")
            ss = token_similarity(summary, r["summary"] or "")
            if (st >= TITLE_DUP and ss >= SUMMARY_WITH_TITLE_DUP) or ss >= SUMMARY_DUP:
                out.append(
                    {
                        "id": r["id"],
                        "title": r["title"],
                        "summary": r["summary"],
                        "status": r["status"],
                        "updated": r["updated"],
                        "similarity": round(max(st, ss), 3),
                    }
                )
        out.sort(key=lambda m: m["similarity"], reverse=True)
        return out

    def _weak_duplicates(self, project: str, title: str, summary: str, exclude: set[str]) -> list[dict[str, Any]]:
        out = []
        for h in self.index.search(f"{title} {summary}", projects=[project], limit=10):
            if h["id"] in exclude or h["status"] in LOW_STATUSES:
                continue
            if max(similarity(title, h["title"] or ""), similarity(summary, h["summary"] or "")) < WEAK_DUP:
                continue
            out.append({k: h[k] for k in ("id", "title", "type", "status", "summary")})
            if len(out) == 3:
                break
        return out

    # ------------------------------------------------------------------ update

    def _check_version(self, expected: Any, version: str, meta: dict[str, Any], body: str) -> None:
        if expected != version:
            raise KBError(
                VERSION_CONFLICT,
                "Document changed since you read it",
                hint="Re-read with kb_get and re-apply your edits to the current text.",
                current_version=version,
                meta=meta,
                body=body,
            )

    @_locked
    def update(self, id, expected_version, edits=None, inserts=None, meta=None) -> dict:
        if not edits and not inserts and not meta:
            raise _bad("nothing to update", "pass edits, inserts and/or meta")
        if meta is not None and not isinstance(meta, dict):
            raise _bad("meta must be an object")
        rec, old_meta, old_body, version = self._load(id, live=True)
        self._check_version(expected_version, version, old_meta, old_body)
        body = edits_mod.apply_changes(old_body, edits, inserts) if (edits or inserts) else old_body
        new_meta = dict(old_meta)
        project, type_name = rec["project"], rec["type"]
        new_sup: list[str] = []
        for key, value in (meta or {}).items():
            if not isinstance(key, str) or not key:
                raise _bad("meta keys must be non-empty strings")
            if key in PROTECTED_KEYS:
                raise _bad(f"meta key '{key}' is managed automatically and cannot be set", "omit id/created/updated")
            if key in ("title", "summary"):
                if not isinstance(value, str) or not value.strip():
                    raise _bad(f"{key} must be a non-empty string")
                new_meta[key] = value.strip()
            elif key == "status":
                new_meta[key] = self._need_status(value)
            elif key == "tags":
                new_meta[key] = _clean_tags(value)
            elif key == "pinned":
                if not isinstance(value, bool):
                    raise _bad("pinned must be true or false")
                new_meta[key] = value
            elif key == "links":
                if not isinstance(value, dict):
                    raise _bad("links must be an object of key -> list of ids (null removes a key)")
                cur = _lenient_links(new_meta.get("links"))
                for lk, lv in value.items():
                    if lv is None:
                        cur.pop(lk, None)
                    elif isinstance(lv, list) and all(isinstance(x, str) for x in lv):
                        if lv:
                            cur[lk] = list(lv)
                        else:
                            cur.pop(lk, None)
                    else:
                        raise _bad("links values must be lists of id strings or null")
                new_meta["links"] = cur
                new_sup = [x for x in cur.get("supersedes", []) if x not in _lenient_links(old_meta.get("links")).get("supersedes", [])]
            elif key == "source":
                if not isinstance(value, dict):
                    raise _bad("source must be an object")
                new_meta[key] = value
            elif key == "type":
                self._need_type(value)
                type_name = value
            elif key == "project":
                self._need_project(value)
                project = value
            elif value is None:
                new_meta.pop(key, None)
            else:
                new_meta[key] = value
        self._need_live_ids(new_sup, "links.supersedes")
        for k in ("tags", "links", "source"):
            if k in new_meta and not new_meta[k]:
                del new_meta[k]
        if "pinned" in new_meta and not new_meta["pinned"]:
            del new_meta["pinned"]
        new_meta["updated"] = now_iso()

        old_rel = rec["path"]
        new_rel = old_rel
        moved = (project, type_name) != (rec["project"], rec["type"])
        if moved:
            prefix = GLOBAL if project == GLOBAL else f"projects/{project}"
            new_rel = self._unique_rel(f"{prefix}/{self.types[type_name].folder}/{Path(old_rel).name}")
        out_rec = self._index_written(new_rel, new_meta, body, project, type_name)
        if moved:
            try:
                self._abs(old_rel).unlink()
            except FileNotFoundError:
                pass
        self._mark_superseded(new_sup, skip=rec["id"])
        out = {
            "id": rec["id"],
            "version": out_rec["version"],
            "path": new_rel,
            "size": {"before": len(old_body), "after": len(body), "delta": len(body) - len(old_body)},
        }
        if moved:
            out["moved_from"] = old_rel
        return out

    # ------------------------------------------------------------------ delete / restore

    @_locked
    def delete(self, id, expected_version) -> dict:
        rec, meta, body, version = self._load(id, live=True)
        self._check_version(expected_version, version, meta, body)
        old_rel = rec["path"]
        trash_rel = self._unique_rel(f".trash/{today()}/{old_rel}")
        dst = self._abs(trash_rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(self._abs(old_rel), dst)
        data = dst.read_bytes()
        self._index_bytes(
            trash_rel, meta, body, rec["project"], rec["type"], data,
            deleted=True, deleted_at=now_iso(), original_path=old_rel,
        )
        return {"id": rec["id"], "deleted": True, "trash_path": trash_rel, "hint": "kb_restore(id) brings it back."}

    @_locked
    def restore(self, id) -> dict:
        rec, meta, body, version = self._load(id, live=False)
        if not rec["deleted"]:
            raise _bad("Document is not in the trash", "only trashed docs can be restored; see kb_list(deleted=true)")
        original = rec["original_path"] or (self.derive(rec["path"]) or (None, None, None, None))[3]
        if not original:
            raise _bad("Original location unknown", "re-create the document with kb_create")
        target = self._unique_rel(original)
        dst = self._abs(target)
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(self._abs(rec["path"]), dst)
        derived = self.derive(target)
        project, type_name = (derived[0], derived[1]) if derived else (rec["project"], rec["type"])
        self._index_bytes(target, meta, body, project, type_name, dst.read_bytes())
        return {"id": rec["id"], "path": target, "version": version}
