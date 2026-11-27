"""Pure body-editing logic for `kb_update` (DESIGN section 10.3)."""

from __future__ import annotations

import re
from typing import Any

from kb_mcp.docmodel import Heading, headings
from kb_mcp.errors import AMBIGUOUS_SECTION, EDIT_MISMATCH, VALIDATION, KBError

_EDIT_KEYS = {"old", "new", "expected_replacements"}
_INSERT_KEYS = {"text", "after_line", "after_heading", "at"}
_ANCHORS = ("after_line", "after_heading", "at")


def _bad(message: str, hint: str | None = None, **data: Any) -> KBError:
    return KBError(VALIDATION, message, hint, **data)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _validate_edits(edits: Any) -> list[dict]:
    if edits is None:
        return []
    if not isinstance(edits, list):
        raise _bad("`edits` must be a list of {old, new, expected_replacements}")
    for i, e in enumerate(edits):
        if not isinstance(e, dict):
            raise _bad(f"edits[{i}] must be an object")
        extra = set(e) - _EDIT_KEYS
        if extra:
            raise _bad(f"edits[{i}] has unknown keys {sorted(extra)}", "allowed keys: old, new, expected_replacements")
        for k in ("old", "new"):
            if k not in e:
                raise _bad(f"edits[{i}] is missing `{k}`")
            if not isinstance(e[k], str):
                raise _bad(f"edits[{i}].{k} must be a string")
        if e["old"] == "":
            raise _bad(f"edits[{i}].old must not be empty", "use `inserts` to add text")
        n = e.get("expected_replacements", 1)
        if not _is_int(n) or n < 0:
            raise _bad(f"edits[{i}].expected_replacements must be a non-negative integer")
    return edits


def _validate_inserts(inserts: Any) -> list[dict]:
    if inserts is None:
        return []
    if not isinstance(inserts, list):
        raise _bad("`inserts` must be a list")
    for i, ins in enumerate(inserts):
        if not isinstance(ins, dict):
            raise _bad(f"inserts[{i}] must be an object")
        extra = set(ins) - _INSERT_KEYS
        if extra:
            raise _bad(f"inserts[{i}] has unknown keys {sorted(extra)}", "allowed keys: text and one of after_line, after_heading, at")
        if "text" not in ins:
            raise _bad(f"inserts[{i}] is missing `text`")
        if not isinstance(ins["text"], str):
            raise _bad(f"inserts[{i}].text must be a string")
        given = [k for k in _ANCHORS if ins.get(k) is not None]
        if len(given) != 1:
            raise _bad(
                f"inserts[{i}] needs exactly one of after_line / after_heading / at (got {len(given)})",
                'e.g. {"text": "...", "after_heading": "Progress"} or {"text": "...", "at": "end"}',
            )
        key = given[0]
        v = ins[key]
        if key == "after_line" and (not _is_int(v) or v < 0):
            raise _bad(f"inserts[{i}].after_line must be a non-negative integer")
        if key == "after_heading" and (not isinstance(v, str) or not v.strip()):
            raise _bad(f"inserts[{i}].after_heading must be a non-empty string")
        if key == "at" and v != "end":
            raise _bad(f'inserts[{i}].at must be "end"')
    return inserts


def _block(text: str) -> list[str]:
    return text.rstrip("\n").split("\n")


def _heading_lines(lines: list[str]) -> set[int]:
    return {h.line for h in headings("\n".join(lines))}


def _insert_at(lines: list[str], pos: int, block: list[str]) -> None:
    """Insert block so it starts at index `pos`; keep a blank line before a following heading."""
    followed_by_heading = pos < len(lines) and pos in _heading_lines(lines)
    if followed_by_heading:
        block = [*block, ""]
    lines[pos:pos] = block


# --- heading specs -------------------------------------------------------------------------------------------------

_COMP_RE = re.compile(r"^(#{1,6})\s*(.*)$")


def _parse_spec(spec: str) -> list[tuple[int | None, str]]:
    comps: list[tuple[int | None, str]] = []
    for raw in spec.split("::"):
        raw = raw.strip()
        m = _COMP_RE.match(raw)
        level, text = (len(m.group(1)), m.group(2).strip()) if m else (None, raw)
        if not text:
            raise _bad(f"empty heading component in {spec!r}", 'use e.g. "Progress", "## Progress" or "Phases::Phase 2"')
        comps.append((level, text))
    return comps


def _chains(hs: list[Heading]) -> list[list[Heading]]:
    """For each heading, its ancestors (strictly lower level), outermost first."""
    stack: list[Heading] = []
    out: list[list[Heading]] = []
    for h in hs:
        while stack and stack[-1].level >= h.level:
            stack.pop()
        out.append(list(stack))
        stack.append(h)
    return out


def _comp_matches(comp: tuple[int | None, str], h: Heading) -> bool:
    level, text = comp
    return (level is None or level == h.level) and h.text.strip().casefold() == text.casefold()


def _find_heading(lines: list[str], spec: str) -> tuple[Heading | None, list[Heading], list[str]]:
    """Return (match, all headings, all heading paths); raises AMBIGUOUS_SECTION on several matches."""
    comps = _parse_spec(spec)
    hs = headings("\n".join(lines))
    chains = _chains(hs)
    paths = ["::".join([a.text for a in c] + [h.text]) for h, c in zip(hs, chains)]
    matches: list[int] = []
    for idx, (h, chain) in enumerate(zip(hs, chains)):
        if not _comp_matches(comps[-1], h):
            continue
        ci = 0
        for a in chain:
            if ci < len(comps) - 1 and _comp_matches(comps[ci], a):
                ci += 1
        if ci == len(comps) - 1:
            matches.append(idx)
    if len(matches) > 1:
        raise KBError(
            AMBIGUOUS_SECTION,
            f"heading {spec!r} matches {len(matches)} sections",
            'use a path to disambiguate, e.g. "Parent::Heading"',
            candidates=[paths[i] for i in matches],
        )
    if matches:
        return hs[matches[0]], hs, paths
    return None, hs, paths


def _insert_after_heading(lines: list[str], spec: str, text: str) -> None:
    h, hs, paths = _find_heading(lines, spec)
    block = _block(text)
    if h is None:
        comps = _parse_spec(spec)
        if len(comps) > 1:
            raise KBError(
                EDIT_MISMATCH,
                f"heading path {spec!r} not found",
                "use one of `available`, or a single heading name to create a new section",
                available=paths,
            )
        level, name = comps[0]
        while lines and not lines[-1].strip():
            lines.pop()
        new = ([""] if lines else []) + ["#" * (level or 2) + " " + name, ""]
        if block[0] == "":
            new.pop()
        lines.extend(new + block)
        lines.append("")
        return
    end = len(lines)
    for other in hs:
        if other.line > h.line and other.level <= h.level:
            end = other.line
            break
    anchor = h.line
    for i in range(end - 1, h.line, -1):
        if lines[i].strip():
            anchor = i
            break
    if anchor == h.line and block[0] != "":
        block = ["", *block]
    _insert_at(lines, anchor + 1, block)


def _insert_at_end(lines: list[str], text: str) -> None:
    anchor = -1
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].strip():
            anchor = i
            break
    _insert_at(lines, anchor + 1, _block(text))


def apply_changes(body: str, edits: list[dict] | None = None, inserts: list[dict] | None = None) -> str:
    """Apply line inserts, heading/end inserts, then text edits to `body`; return the new body."""
    edits = _validate_edits(edits)
    inserts = _validate_inserts(inserts)
    lines = body.split("\n")

    line_inserts = [(ins["after_line"], i, ins) for i, ins in enumerate(inserts) if ins.get("after_line") is not None]
    for n, _, _ in line_inserts:
        if n > len(lines):
            raise _bad(
                f"after_line {n} is out of range (body has {len(lines)} lines)",
                f"use 0..{len(lines)}; 0 inserts at the top",
            )
    for n, _, ins in sorted(line_inserts, key=lambda t: (t[0], t[1]), reverse=True):
        _insert_at(lines, n, _block(ins["text"]))

    for ins in inserts:
        if ins.get("after_line") is not None:
            continue
        if ins.get("after_heading") is not None:
            _insert_after_heading(lines, ins["after_heading"], ins["text"])
        else:
            _insert_at_end(lines, ins["text"])

    result = "\n".join(lines)
    if not body.endswith("\n"):
        result = result.rstrip("\n")

    for e in edits:
        old, new = e["old"], e["new"]
        expected = e.get("expected_replacements", 1)
        count = result.count(old)
        if count != expected:
            raise KBError(
                EDIT_MISMATCH,
                f"`old` text found {count} time(s), expected {expected}",
                "re-read the document; make `old` unique or set expected_replacements",
                actual=count,
                old=old[:80],
            )
        result = result.replace(old, new)
    return result
