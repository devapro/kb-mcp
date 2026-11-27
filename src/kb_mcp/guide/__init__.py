"""Agent guidance, generated from the single source files in this package (`kb_mcp/guide/`).

Files: `instructions.md`, `tools.yaml`, `fragments.yaml`, `skill.md`, `templates/*.md`.
Placeholders `{read_trigger}`, `{save_trigger}`, `{save_action}`, `{reminder}`, `{save_modes}` are filled here;
other braces in the texts are left alone.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from kb_mcp.errors import VALIDATION, KBError

GUIDE_DIR = Path(__file__).parent
TEMPLATE_DIR = GUIDE_DIR / "templates"
TEMPLATE_TYPES = ("plan", "decision", "result")
MODES = ("offer", "auto")
SKILL_DESCRIPTION = (
    "Use the kb knowledge base MCP tools. Call kb_context before planning, debugging or a new feature, and when "
    "the user mentions past work. Save a plan, decision or result at checkpoints: plan approved, option chosen, "
    "root cause found, task done. Covers project resolution, search, save modes, templates."
)

_PLACEHOLDER = re.compile(r"\{(read_trigger|save_trigger|save_action|reminder|save_modes)\}")


@lru_cache(maxsize=None)
def _yaml(name: str) -> dict[str, Any]:
    return yaml.safe_load((GUIDE_DIR / name).read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _text(name: str) -> str:
    return (GUIDE_DIR / name).read_text(encoding="utf-8")


def _mode(save_mode: str) -> str:
    return save_mode if save_mode in MODES else "offer"


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def _fill(text: str, mode: str, save_modes: str | None = None) -> str:
    frag = _yaml("fragments.yaml")
    values = {
        "read_trigger": _one_line(frag["read_trigger"]),
        "save_trigger": _one_line(frag["save_trigger"]),
        "save_action": _one_line(frag["save_action"][mode]),
        "reminder": _one_line(frag["reminder"][mode]),
        "save_modes": save_modes if save_modes is not None else frag["save_modes"][mode],
    }
    return _PLACEHOLDER.sub(lambda m: values[m.group(1)], text)


def template(type_name: str) -> str | None:
    """Body template for a document type (`plan`, `decision`, `result`), or None if the type has none."""
    path = TEMPLATE_DIR / f"{type_name}.md"
    return path.read_text(encoding="utf-8").strip("\n") + "\n" if path.is_file() else None


def checkpoint_reminder(save_mode: str) -> str:
    """One-line checkpoint reminder appended to kb_context / kb_search results."""
    return _one_line(_yaml("fragments.yaml")["reminder"][_mode(save_mode)])


def instructions(save_mode: str) -> str:
    """Server `instructions` for InitializeResult (<= 1,500 chars, triggers first)."""
    return _fill(_text("instructions.md"), _mode(save_mode)).strip()


def tool_description(tool: str, save_mode: str) -> str:
    """Description for one MCP tool (<= 1,000 chars). Unknown tool -> KeyError."""
    entry = _yaml("tools.yaml")[tool]
    return _fill(_one_line(entry["description"]), _mode(save_mode))


def param_description(tool: str, param: str) -> str:
    """Description of one tool parameter ("" if unknown)."""
    entry = _yaml("tools.yaml").get(tool) or {}
    return _one_line((entry.get("params") or {}).get(param, ""))


def tool_names() -> list[str]:
    return list(_yaml("tools.yaml"))


def _skill_sections() -> tuple[str, dict[str, str]]:
    """Split skill.md into (preamble incl. title, {section key: text}); key = heading text before ':'."""
    preamble: list[str] = []
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in _text("skill.md").splitlines():
        if line.startswith("## "):
            key = line[3:].split(":")[0].strip().lower()
            current = sections.setdefault(key, [])
        if current is None:
            preamble.append(line)
        else:
            current.append(line)
    return "\n".join(preamble).strip("\n"), {k: "\n".join(v).strip("\n") + "\n" for k, v in sections.items()}


def section_names() -> list[str]:
    return [*TEMPLATE_TYPES, *_skill_sections()[1]]


def _skill_body(mode: str | None) -> str:
    """Skill body; mode None = static (documents both modes)."""
    frag = _yaml("fragments.yaml")
    blocks = frag["save_modes"]["static" if mode is None else mode]
    text = _text("skill.md").strip("\n") + "\n"
    return _fill(text, mode or "offer", save_modes=blocks)


def guide_text(section: str | None = None, save_mode: str = "offer") -> str:
    """Content for the kb_guide tool: the full skill body, or one template/section."""
    if not section:
        return _skill_body(_mode(save_mode))
    tpl = template(section) if section in TEMPLATE_TYPES else None
    if tpl is not None:
        return tpl
    _, sections = _skill_sections()
    key = section.strip().lower()
    if key in sections:
        return _fill(sections[key], _mode(save_mode))
    raise KBError(
        VALIDATION,
        f"Unknown guide section '{section}'",
        hint="Omit section for the full guide, or use one of the listed sections.",
        sections=section_names(),
    )


def render_skill_md() -> str:
    body = _skill_body(None)
    return f"---\nname: kb\ndescription: {json.dumps(SKILL_DESCRIPTION, ensure_ascii=False)}\n---\n\n{body}"


def build_skill(out_dir: Path) -> list[Path]:
    """Write SKILL.md and references/*.md into out_dir; return the written paths."""
    out_dir = Path(out_dir)
    refs = out_dir / "references"
    refs.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    skill = out_dir / "SKILL.md"
    skill.write_text(render_skill_md(), encoding="utf-8")
    written.append(skill)
    for name in TEMPLATE_TYPES:
        path = refs / f"{name}.md"
        header = (
            f"# {name} template\n\n"
            f'Use as the `body` of kb_create(type="{name}"); keep these `## ` headings exactly.\n\n'
        )
        path.write_text(header + (template(name) or ""), encoding="utf-8")
        written.append(path)
    return written
