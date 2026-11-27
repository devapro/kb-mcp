"""Project registry (`projects.yaml`) and server-side project resolution."""

from __future__ import annotations

import copy
import difflib
import logging
import os
import posixpath
import re
from pathlib import Path
from typing import Any

import yaml

from .errors import PROJECT_UNKNOWN, VALIDATION, KBError
from .fsutil import atomic_write

log = logging.getLogger(__name__)

GLOBAL = "global"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_KNOWN_KEYS = ("git_remote", "subpath", "dirs")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_PORT_RE = re.compile(r":\d*$")


def is_valid_slug(slug: str) -> bool:
    """True when `slug` matches the slug regex and is not the reserved `global`."""
    return isinstance(slug, str) and bool(SLUG_RE.match(slug)) and slug != GLOBAL


def normalize_remote(url: str) -> str:
    """Normalize a git remote to `host/path` (host lowercased, path case kept)."""
    rest = (url or "").strip()
    if _SCHEME_RE.match(rest):
        rest = _SCHEME_RE.sub("", rest, count=1)
        authority, _, path = rest.partition("/")
        authority = authority.rsplit("@", 1)[-1]
        host = _PORT_RE.sub("", authority)
    else:
        head, sep, tail = rest.partition("/")
        if ":" in head:  # scp form: [user@]host:path
            head = head.rsplit("@", 1)[-1]
            host, _, first = head.partition(":")
            path = first + (sep + tail if sep else "")
        else:
            host = head.rsplit("@", 1)[-1]
            path = tail
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    path = path.strip("/")
    host = host.lower()
    return f"{host}/{path}" if path else host


def normalize_dir(path: str) -> str:
    """expanduser + normpath + strip trailing '/' (no resolve: the path may live on another machine)."""
    p = os.path.normpath(os.path.expanduser(path.strip()))
    return p if p == "/" else p.rstrip("/")


def _norm_subpath(sub: str | None) -> str:
    if not sub:
        return ""
    p = posixpath.normpath(sub.strip().replace("\\", "/"))
    return "" if p in (".", "/") else p.strip("/")


def _comps(path: str) -> list[str]:
    return [c for c in path.split("/") if c]


def _is_prefix(prefix: list[str], full: list[str]) -> bool:
    return len(prefix) <= len(full) and full[: len(prefix)] == prefix


def _join(dir_: str, sub: str) -> str:
    return normalize_dir(posixpath.join(dir_, sub)) if sub else normalize_dir(dir_)


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9._-]+", "-", text.lower()).strip("-._")
    return s or ""


def _extras(matcher: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in matcher.items() if k not in _KNOWN_KEYS}


def _dirs_only(matcher: dict[str, Any]) -> bool:
    return set(matcher) == {"dirs"}


class ProjectRegistry:
    """Registry of projects backed by `data_dir/projects.yaml`."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "projects.yaml"
        self._data: dict[str, dict[str, Any]] = {}
        self._sig: tuple[int, int] | None = None
        self.load()

    # ---- persistence -------------------------------------------------

    def _stat_sig(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def reload_if_changed(self) -> bool:
        """Reload when projects.yaml's mtime/size changed; True if a reload happened."""
        if self._stat_sig() == self._sig:
            return False
        self.load()
        return True

    def load(self) -> None:
        """Load the YAML; invalid content logs a warning and keeps the previous state."""
        sig = self._stat_sig()
        self._sig = sig
        if sig is None:
            self._data = {}
            return
        try:
            raw = yaml.safe_load(self.path.read_text(encoding="utf-8"))
            if raw is None:
                raw = {}
            if not isinstance(raw, dict):
                raise ValueError("top level must be a mapping of slug -> project")
        except (yaml.YAMLError, ValueError, OSError, UnicodeDecodeError) as exc:
            log.warning("projects.yaml is invalid, keeping previous registry state: %s", exc)
            return
        data: dict[str, dict[str, Any]] = {}
        for slug, entry in raw.items():
            slug = str(slug)
            if entry is None:
                entry = {}
            if not isinstance(entry, dict):
                log.warning("projects.yaml: entry %r is not a mapping, ignored", slug)
                continue
            entry = dict(entry)
            match = entry.get("match")
            if match is None:
                match = []
            if not isinstance(match, list):
                log.warning("projects.yaml: %r has invalid 'match', ignored", slug)
                match = []
            entry["match"] = [dict(m) for m in match if isinstance(m, dict)]
            if not isinstance(entry.get("meta"), dict):
                entry["meta"] = {}
            if not isinstance(entry.get("description"), str):
                entry["description"] = "" if entry.get("description") is None else str(entry["description"])
            data[slug] = entry
        self._data = data

    def save(self) -> None:
        """Write the registry atomically in human-readable block style, preserving unknown keys."""
        out: dict[str, Any] = {}
        for slug, entry in self._data.items():
            e = copy.deepcopy(entry)
            ordered: dict[str, Any] = {"description": e.pop("description", "")}
            ordered["match"] = e.pop("match", [])
            ordered["meta"] = e.pop("meta", {})
            ordered.update(e)
            out[slug] = ordered
        text = yaml.safe_dump(
            out, sort_keys=False, allow_unicode=True, default_flow_style=False, width=120
        ) if out else "{}\n"
        atomic_write(self.path, text)
        self._sig = self._stat_sig()

    # ---- lookups -----------------------------------------------------

    def _folder_slugs(self) -> set[str]:
        root = self.data_dir / "projects"
        if not root.is_dir():
            return set()
        return {p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")}

    def slugs(self) -> list[str]:
        """Registry slugs plus implicit ones (folders under projects/), sorted."""
        return sorted(set(self._data) | self._folder_slugs())

    def exists(self, slug: str) -> bool:
        """True for `global`, a registered slug, or an existing projects/<slug>/ folder."""
        if slug == GLOBAL or slug in self._data:
            return True
        if not slug or "/" in slug or slug.startswith("."):
            return False
        return (self.data_dir / "projects" / slug).is_dir()

    def get(self, slug: str) -> dict[str, Any] | None:
        """Project info dict, or None when unknown."""
        if slug in self._data:
            e = self._data[slug]
            return {
                "slug": slug,
                "description": e.get("description", ""),
                "match": copy.deepcopy(e.get("match", [])),
                "meta": copy.deepcopy(e.get("meta", {})),
                "registered": True,
            }
        if self.exists(slug) and slug != GLOBAL:
            return {"slug": slug, "description": "", "match": [], "meta": {}, "registered": False}
        return None

    def all(self) -> list[dict[str, Any]]:
        """get() for every slug in slugs()."""
        return [p for s in self.slugs() if (p := self.get(s)) is not None]

    # ---- resolution --------------------------------------------------

    def _score_matcher(
        self,
        m: dict[str, Any],
        remote: str | None,
        dir_: str | None,
        subpath: str,
        extra: dict[str, Any],
    ) -> tuple[int, int, str, str] | None:
        for k, v in _extras(m).items():
            if k not in extra or str(extra[k]) != str(v):
                return None
        if m.get("git_remote"):
            if not remote or normalize_remote(str(m["git_remote"])).lower() != remote.lower():
                return None
            msub = _comps(_norm_subpath(m.get("subpath")))
            if not _is_prefix(msub, _comps(subpath)):
                return None
            reason = f"git_remote {normalize_remote(str(m['git_remote']))}"
            if msub:
                reason += f" subpath {'/'.join(msub)}"
            return (3, len(msub), "git_remote", reason)
        if m.get("dirs"):
            if not dir_:
                return None
            loc = _comps(_join(dir_, subpath))
            best = -1
            best_dir = ""
            for d in m["dirs"]:
                dc = _comps(normalize_dir(str(d)))
                if _is_prefix(dc, loc) and len(dc) > best:
                    best, best_dir = len(dc), str(d)
            if best < 0:
                return None
            return (2, best, "dirs", f"dir {best_dir}")
        extras = _extras(m)
        if extras:
            return (1, len(extras), "extra", "extra " + ", ".join(f"{k}={v}" for k, v in extras.items()))
        return None

    def resolve(
        self,
        git_remote: str | None = None,
        dir: str | None = None,  # noqa: A002 - binding name from INTERFACES.md
        subpath: str | None = None,
        project: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resolve client observations to a project; never guesses."""
        result: dict[str, Any] = {
            "status": "unknown",
            "project": None,
            "matched_by": None,
            "candidates": [],
            "suggested_slug": None,
            "dir_added": None,
        }
        if project:
            if self.exists(project):
                result.update(status="matched", project=project, matched_by="explicit")
                return result
            result["suggested_slug"] = project if is_valid_slug(project) and not self.exists(project) else None
            result["candidates"] = self._candidates(project, None)
            return result

        remote = normalize_remote(git_remote) if git_remote else None
        sub = _norm_subpath(subpath)
        dir_n = normalize_dir(dir) if dir else None
        extra = extra or {}

        scored: list[tuple[tuple[int, int], str, str, str, dict[str, Any]]] = []
        for slug, entry in self._data.items():
            best = None
            for m in entry.get("match", []):
                s = self._score_matcher(m, remote, dir_n, sub, extra)
                if s and (best is None or (s[0], s[1]) > (best[0][0], best[0][1])):
                    best = (s, m)
            if best:
                s, m = best
                scored.append(((s[0], s[1]), slug, s[2], s[3], m))

        if scored:
            top = max(sc[0] for sc in scored)
            winners = [sc for sc in scored if sc[0] == top]
            if len(winners) > 1:
                result["status"] = "ambiguous"
                result["candidates"] = [
                    {"slug": slug, "description": self._data[slug].get("description", ""), "reason": reason}
                    for _, slug, _, reason, _ in winners
                ]
                return result
            _, slug, by, _, matcher = winners[0]
            result.update(status="matched", project=slug, matched_by=by)
            if by == "git_remote" and dir_n:
                result["dir_added"] = self._add_dir_if_new(slug, _join(dir_n, _norm_subpath(matcher.get("subpath"))))
            return result

        result["suggested_slug"] = self._suggest_slug(remote, sub, dir_n)
        result["candidates"] = self._candidates(result["suggested_slug"] or "", remote)
        return result

    def _add_dir_if_new(self, slug: str, location: str) -> str | None:
        entry = self._data[slug]
        for m in entry["match"]:
            for d in m.get("dirs") or []:
                if normalize_dir(str(d)) == location:
                    return None
        for m in entry["match"]:
            if _dirs_only(m):
                m["dirs"].append(location)
                break
        else:
            entry["match"].append({"dirs": [location]})
        self.save()
        return location

    def _suggest_slug(self, remote: str | None, sub: str, dir_n: str | None) -> str | None:
        owner = ""
        base = ""
        if remote:
            parts = _comps(remote)[1:]
            if parts:
                base = _slugify(parts[-1])
                owner = _slugify(parts[-2]) if len(parts) > 1 else ""
        if not base and sub:
            parts = _comps(sub)
            base = _slugify(parts[-1])
            owner = _slugify(parts[-2]) if len(parts) > 1 else ""
        if not base and dir_n:
            parts = _comps(dir_n)
            if parts:
                base = _slugify(parts[-1])
                owner = _slugify(parts[-2]) if len(parts) > 1 else ""
        if not base:
            return None
        if not is_valid_slug(base) or self.exists(base):
            pass
        else:
            return base
        stem = base
        if owner and is_valid_slug(f"{owner}-{base}"):
            stem = f"{owner}-{base}"
            if not self.exists(stem):
                return stem
        if not is_valid_slug(stem):
            stem = "project"
        n = 2
        while not is_valid_slug(f"{stem}-{n}") or self.exists(f"{stem}-{n}"):
            n += 1
        return f"{stem}-{n}"

    def _candidates(self, name: str, remote: str | None) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        seen: set[str] = set()
        if remote:
            for slug, entry in self._data.items():
                for m in entry.get("match", []):
                    if m.get("git_remote") and normalize_remote(str(m["git_remote"])).lower() == remote.lower():
                        out.append({"slug": slug, "description": entry.get("description", ""),
                                    "reason": f"same git remote {remote}"})
                        seen.add(slug)
                        break
        if name:
            pool = self.slugs()
            for slug in difflib.get_close_matches(name.lower(), pool, n=5, cutoff=0.5):
                if slug not in seen:
                    out.append({"slug": slug, "description": (self.get(slug) or {}).get("description", ""),
                                "reason": "similar slug"})
                    seen.add(slug)
            for slug, entry in self._data.items():
                if slug in seen:
                    continue
                words = re.findall(r"[\w.-]+", entry.get("description", "").lower())
                if difflib.get_close_matches(name.lower(), words, n=1, cutoff=0.75):
                    out.append({"slug": slug, "description": entry.get("description", ""),
                                "reason": "similar description"})
                    seen.add(slug)
        return out[:5]

    # ---- mutation ----------------------------------------------------

    def create(
        self,
        slug: str,
        description: str,
        git_remote: str | None = None,
        dir: str | None = None,  # noqa: A002
        subpath: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Register a new project (creates projects/<slug>/)."""
        if not is_valid_slug(slug):
            raise KBError(VALIDATION, f"invalid project slug {slug!r}",
                          "use lowercase letters, digits, '.', '_' or '-' (starting with a letter/digit); 'global' is reserved")
        if slug in self._data:
            raise KBError(VALIDATION, f"project {slug!r} already exists",
                          "pick another slug or use kb_project_update")
        if not isinstance(description, str) or not description.strip():
            raise KBError(VALIDATION, "description must be non-empty", "describe the project in one line")
        if subpath and not git_remote:
            raise KBError(VALIDATION, "subpath requires git_remote", "pass git_remote together with subpath")
        match: list[dict[str, Any]] = []
        if git_remote:
            m: dict[str, Any] = {"git_remote": normalize_remote(git_remote)}
            if _norm_subpath(subpath):
                m["subpath"] = _norm_subpath(subpath)
            match.append(m)
        if dir:
            match.append({"dirs": [normalize_dir(dir)]})
        self._data[slug] = {
            "description": description.strip(),
            "match": match,
            "meta": copy.deepcopy(meta) if meta else {},
        }
        (self.data_dir / "projects" / slug).mkdir(parents=True, exist_ok=True)
        self.save()
        return self.get(slug)  # type: ignore[return-value]

    @staticmethod
    def _normalize_matcher(m: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(m, dict):
            raise KBError(VALIDATION, "a matcher must be a mapping", "e.g. {git_remote: ...} or {dir: ...}")
        m = dict(m)
        if "dir" in m:
            d = m.pop("dir")
            dirs = list(m.get("dirs") or [])
            dirs.append(d)
            m["dirs"] = dirs
        if "dirs" in m:
            dirs = m["dirs"]
            if isinstance(dirs, str):
                dirs = [dirs]
            uniq: list[str] = []
            for d in dirs:
                n = normalize_dir(str(d))
                if n not in uniq:
                    uniq.append(n)
            m["dirs"] = uniq
        if m.get("git_remote"):
            m["git_remote"] = normalize_remote(str(m["git_remote"]))
        elif "git_remote" in m:
            del m["git_remote"]
        if "subpath" in m:
            sp = _norm_subpath(m["subpath"])
            if sp:
                m["subpath"] = sp
            else:
                del m["subpath"]
        if not m or (m.get("dirs") == [] and len(m) == 1):
            raise KBError(VALIDATION, "empty matcher", "give git_remote, dir(s) or extra keys")
        return m

    @staticmethod
    def _same_matcher(a: dict[str, Any], b: dict[str, Any]) -> bool:
        def key(m: dict[str, Any]) -> dict[str, Any]:
            k = dict(m)
            if "git_remote" in k:
                k["git_remote"] = str(k["git_remote"]).lower()
            return k
        return key(a) == key(b)

    def update(
        self,
        slug: str,
        description: str | None = None,
        add_match: dict[str, Any] | None = None,
        remove_match: dict[str, Any] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Update a registered (or implicit, which gets registered) project."""
        if slug not in self._data:
            if not self.exists(slug) or slug == GLOBAL:
                raise KBError(PROJECT_UNKNOWN, f"unknown project {slug!r}",
                              "list projects with kb_projects or create one with kb_project_create")
            self._data[slug] = {"description": "", "match": [], "meta": {}}
        entry = self._data[slug]
        if description is not None:
            if not description.strip():
                raise KBError(VALIDATION, "description must be non-empty")
            entry["description"] = description.strip()
        if add_match:
            m = self._normalize_matcher(add_match)
            if _dirs_only(m):
                for ex in entry["match"]:
                    if _dirs_only(ex):
                        for d in m["dirs"]:
                            if d not in [normalize_dir(str(x)) for x in ex["dirs"]]:
                                ex["dirs"].append(d)
                        break
                else:
                    entry["match"].append(m)
            elif not any(self._same_matcher(ex, m) for ex in entry["match"]):
                entry["match"].append(m)
        if remove_match:
            m = self._normalize_matcher(remove_match)
            removed = False
            if _dirs_only(m):
                for ex in list(entry["match"]):
                    if _dirs_only(ex):
                        keep = [d for d in ex["dirs"] if normalize_dir(str(d)) not in m["dirs"]]
                        if len(keep) != len(ex["dirs"]):
                            removed = True
                            if keep:
                                ex["dirs"] = keep
                            else:
                                entry["match"].remove(ex)
            else:
                for ex in list(entry["match"]):
                    if self._same_matcher(ex, m):
                        entry["match"].remove(ex)
                        removed = True
                        break
            if not removed:
                raise KBError(VALIDATION, "matcher to remove not found", "check the project's current matchers with kb_projects")
        if meta:
            for k, v in meta.items():
                if v is None:
                    entry["meta"].pop(k, None)
                else:
                    entry["meta"][k] = copy.deepcopy(v)
        self.save()
        return self.get(slug)  # type: ignore[return-value]

    def rename(self, old: str, new: str) -> None:
        """Rename the registry entry only; the caller moves the folder."""
        if not self.exists(old) or old == GLOBAL:
            raise KBError(PROJECT_UNKNOWN, f"unknown project {old!r}", "list projects with kb_projects")
        if not is_valid_slug(new):
            raise KBError(VALIDATION, f"invalid project slug {new!r}",
                          "use lowercase letters, digits, '.', '_' or '-'; 'global' is reserved")
        if self.exists(new):
            raise KBError(VALIDATION, f"project {new!r} already exists", "pick a free slug")
        if old not in self._data:
            return
        self._data = {(new if k == old else k): v for k, v in self._data.items()}
        self.save()
