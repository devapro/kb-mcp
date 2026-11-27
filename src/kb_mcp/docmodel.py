"""Document model: frontmatter parse/serialize, version hash, ids, slugs, headings, type definitions."""

from __future__ import annotations

import datetime as _dt
import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from ulid import ULID

log = logging.getLogger(__name__)

STATUSES: tuple[str, ...] = ("draft", "active", "done", "superseded", "archived")
DEFAULT_STATUS = "active"
KEY_ORDER = ("id", "title", "summary", "status", "tags", "pinned", "links", "source", "created", "updated")
PROTECTED_KEYS = frozenset({"id", "created", "updated"})

DEFAULT_TYPES: dict[str, str] = {
    "plan": "plans",
    "decision": "decisions",
    "result": "results",
    "note": "notes",
    "knowledge": "knowledge",
}

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_FM_RE = re.compile(r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|\Z)", re.S | re.M)
_ISO_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_TIMESTAMP_KEYS = ("created", "updated")


class FrontmatterError(ValueError):
    """Invalid YAML, or frontmatter that is not a mapping."""


@dataclass
class Doc:
    meta: dict[str, Any]
    body: str
    has_frontmatter: bool


def _convert(value: Any) -> Any:
    """Convert datetime/date values (recursively) to ISO strings."""
    if isinstance(value, _dt.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(_dt.timezone.utc)
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, _dt.date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _convert(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_convert(v) for v in value]
    return value


def parse(text: str) -> Doc:
    """Split a file into frontmatter and canonical body. Raises FrontmatterError."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.startswith("﻿"):
        text = text[1:]
    m = _FM_RE.match(text)
    if not m:
        return Doc(meta={}, body=text.strip("\n"), has_frontmatter=False)
    try:
        data = yaml.safe_load(m.group(1))
    except yaml.YAMLError as e:
        raise FrontmatterError(f"invalid YAML frontmatter: {e}") from e
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise FrontmatterError("frontmatter must be a mapping")
    meta = {str(k): _convert(v) for k, v in data.items()}
    return Doc(meta=meta, body=text[m.end():].strip("\n"), has_frontmatter=True)


class _Timestamp(str):
    """Marker: an ISO timestamp string emitted as an unquoted YAML timestamp scalar."""


class _Dumper(yaml.SafeDumper):
    """SafeDumper whose top-level mapping is always block style (nested leaf collections stay flow)."""

    _top_done = False

    def represent_mapping(self, tag, mapping, flow_style=None):
        if not self._top_done:
            self._top_done = True
            flow_style = False
        return super().represent_mapping(tag, mapping, flow_style)


_Dumper.add_representer(
    _Timestamp, lambda d, v: d.represent_scalar("tag:yaml.org,2002:timestamp", str(v))
)


def serialize(meta: dict[str, Any], body: str) -> str:
    """Render `---\\n{yaml}---\\n\\n{body}\\n`; KEY_ORDER keys first, then the others in existing order."""
    ordered: dict[str, Any] = {k: meta[k] for k in KEY_ORDER if k in meta}
    for k, v in meta.items():
        if k not in ordered:
            ordered[k] = v
    for k in _TIMESTAMP_KEYS:
        v = ordered.get(k)
        if isinstance(v, str) and _ISO_TS_RE.match(v):
            ordered[k] = _Timestamp(v)
    if ordered:
        dumped = yaml.dump(
            ordered, Dumper=_Dumper, sort_keys=False, allow_unicode=True,
            default_flow_style=None, width=1000,
        )
    else:
        dumped = ""
    out = f"---\n{dumped}---\n"
    body = body.strip("\n")
    if body:
        out += f"\n{body}\n"
    return out


def version_of(data: bytes | str) -> str:
    """First 12 hex chars of the sha256 of the content."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()[:12]


def new_id() -> str:
    """New ULID string."""
    return str(ULID())


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")


def slugify(title: str, max_len: int = 60) -> str:
    """Lowercase slug keeping Unicode letters/digits; "untitled" if nothing remains."""
    s = re.sub(r"[\W_]+", "-", title.lower()).strip("-")
    if len(s) > max_len:
        if s[max_len] == "-":
            s = s[:max_len]
        else:
            cut = s[:max_len]
            idx = cut.rfind("-")
            s = cut[:idx] if idx > 0 else cut
        s = s.strip("-")
    return s or "untitled"


@dataclass(frozen=True)
class Heading:
    line: int
    level: int
    text: str


_ATX_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def headings(body: str) -> list[Heading]:
    """ATX headings of a body, skipping fenced code blocks."""
    out: list[Heading] = []
    fence: tuple[str, int] | None = None
    for i, line in enumerate(body.split("\n")):
        fm = _FENCE_RE.match(line)
        if fence is not None:
            if fm and fm.group(1)[0] == fence[0] and len(fm.group(1)) >= fence[1] and not fm.group(2).strip():
                fence = None
            continue
        if fm and not (fm.group(1)[0] == "`" and "`" in fm.group(2)):
            fence = (fm.group(1)[0], len(fm.group(1)))
            continue
        m = _ATX_RE.match(line)
        if not m:
            continue
        text = (m.group(2) or "").strip()
        text = re.sub(r"(?:^|[ \t]+)#+$", "", text).strip()
        out.append(Heading(line=i, level=len(m.group(1)), text=text))
    return out


def first_h1(body: str) -> str | None:
    for h in headings(body):
        if h.level == 1:
            return h.text
    return None


def _norm_heading(text: str) -> str:
    t = text.strip()
    if t.endswith(":"):
        t = t[:-1].rstrip()
    return t.casefold()


def missing_headings(body: str, required: list[str]) -> list[str]:
    """Required heading texts not present (any level, case-insensitive, trailing colon ignored)."""
    present = {_norm_heading(h.text) for h in headings(body)}
    return [r for r in required if _norm_heading(r) not in present]


@dataclass(frozen=True)
class TypeDef:
    name: str
    folder: str
    template: str | None
    required_headings: list[str]


def _required_from_template(template: str | None) -> list[str]:
    if not template:
        return []
    return [h.text for h in headings(template) if h.level == 2]


def _default_types() -> dict[str, TypeDef]:
    from kb_mcp import guide

    out: dict[str, TypeDef] = {}
    for name, folder in DEFAULT_TYPES.items():
        tpl = guide.template(name)
        out[name] = TypeDef(name, folder, tpl, _required_from_template(tpl))
    return out


def _apply_overrides(types: dict[str, TypeDef], data: Any) -> dict[str, TypeDef]:
    if data is None:
        return types
    if not isinstance(data, dict):
        raise ValueError("kb.yaml must be a mapping")
    section = data.get("types")
    if section is None:
        return types
    if not isinstance(section, dict):
        raise ValueError("`types` must be a mapping")
    out = dict(types)
    for name, spec in section.items():
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise ValueError(f"invalid type name: {name!r}")
        if not isinstance(spec, dict):
            raise ValueError(f"type {name!r} must be a mapping")
        unknown = set(spec) - {"folder", "template"}
        if unknown:
            raise ValueError(f"type {name!r}: unknown keys {sorted(unknown)}")
        existing = out.get(name)
        folder = spec.get("folder", existing.folder if existing else None)
        if not isinstance(folder, str) or not _NAME_RE.match(folder):
            raise ValueError(f"type {name!r}: invalid or missing folder {folder!r}")
        template = spec.get("template", existing.template if existing else None)
        if template is not None and not isinstance(template, str):
            raise ValueError(f"type {name!r}: template must be a string")
        if isinstance(template, str):
            template = template.strip("\n") + "\n" if template.strip() else None
        out[name] = TypeDef(name, folder, template, _required_from_template(template))
    return out


def load_types(data_dir: Path) -> dict[str, TypeDef]:
    """Default types plus optional `kb.yaml` additions/overrides (invalid file -> defaults + warning)."""
    types = _default_types()
    path = Path(data_dir) / "kb.yaml"
    if not path.is_file():
        return types
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return _apply_overrides(types, data)
    except (yaml.YAMLError, ValueError, OSError) as e:
        log.warning("ignoring invalid %s: %s", path, e)
        return types
