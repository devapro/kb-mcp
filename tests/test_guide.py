"""Guidance budgets, repeated triggers, skill staleness and drift against the real tool schemas."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from kb_mcp import guide
from kb_mcp.errors import VALIDATION, KBError

ROOT = Path(__file__).resolve().parent.parent
COMMITTED_SKILL = ROOT / "skill" / "kb"
MODES = ("offer", "auto")
TOOLS = [
    "kb_resolve_project", "kb_projects", "kb_project_create", "kb_project_update", "kb_context", "kb_search",
    "kb_list", "kb_get", "kb_create", "kb_update", "kb_delete", "kb_restore", "kb_guide",
]
EVENTS = ["plan approved", "chose between options", "root cause found", "task finished"]


def test_tool_set_is_the_13_tools():
    assert sorted(guide.tool_names()) == sorted(TOOLS)


@pytest.mark.parametrize("mode", MODES)
def test_instructions_budget_and_triggers(mode):
    text = guide.instructions(mode)
    assert len(text) <= 1500
    head = text[:512]
    for needle in ("kb_context", "kb_resolve_project", "plan approved", "chose between options",
                   "root cause found", "task finished"):
        assert needle in head, needle
    assert "kb_guide" in text[-60:]


@pytest.mark.parametrize("mode", MODES)
def test_tool_descriptions_budget(mode):
    for tool in TOOLS:
        desc = guide.tool_description(tool, mode)
        assert 20 < len(desc) <= 1000, tool
        assert "{" not in desc.replace("{\"", "") or "{read_trigger}" not in desc


def test_unknown_tool_raises_and_unknown_param_empty():
    with pytest.raises(KeyError):
        guide.tool_description("kb_nope", "offer")
    assert guide.param_description("kb_get", "nope") == ""
    assert guide.param_description("kb_nope", "id") == ""


@pytest.mark.parametrize("mode", MODES)
def test_triggers_repeated_in_key_tools(mode):
    for tool in ("kb_context", "kb_search", "kb_create"):
        desc = guide.tool_description(tool, mode)
        assert "plan approved" in desc and "root cause found" in desc, tool
        assert "💾" in desc, tool
    for tool in ("kb_context", "kb_search"):
        assert "past work" in guide.tool_description(tool, mode)


def test_checkpoint_reminder_shapes():
    offer = guide.checkpoint_reminder("offer")
    auto = guide.checkpoint_reminder("auto")
    for line in (offer, auto):
        assert "\n" not in line and line.startswith("💾")
    assert re.search(r'💾 Save <type> ".*" → <project>\? \(y/n\)', offer)
    assert re.search(r'💾 Saved <type> ".*" \(id <id>\) — say "undo" to delete', auto)
    assert offer != auto
    assert '💾 Save decision "JWT over sessions" → billing-api? (y/n)' in guide.instructions("offer")
    assert '💾 Saved decision "…" (id …) — say "undo" to delete' in guide.instructions("auto")


def test_skill_md_format():
    text = guide.render_skill_md()
    m = re.match(r"---\n(.*?)\n---\n\n(.*)", text, re.S)
    assert m
    fm = yaml.safe_load(m.group(1))
    assert fm["name"] == "kb"
    assert len(fm["description"]) <= 400
    assert fm["description"].startswith("Use the kb")
    assert len(m.group(2).splitlines()) <= 300
    assert "offer" in m.group(2) and "auto" in m.group(2)


def test_skill_staleness(tmp_path):
    written = guide.build_skill(tmp_path)
    assert {p.relative_to(tmp_path).as_posix() for p in written} == {
        "SKILL.md", "references/plan.md", "references/decision.md", "references/result.md"}
    for p in written:
        rel = p.relative_to(tmp_path)
        committed = COMMITTED_SKILL / rel
        assert committed.is_file(), f"{committed} missing: run `uv run kb-mcp build-skill`"
        assert committed.read_bytes() == p.read_bytes(), f"{committed} is stale: run `uv run kb-mcp build-skill`"
    again = tmp_path / "again"
    guide.build_skill(again)
    assert (again / "SKILL.md").read_bytes() == (tmp_path / "SKILL.md").read_bytes()


def test_references_keep_template_headings(tmp_path):
    guide.build_skill(tmp_path)
    for name in ("plan", "decision", "result"):
        ref = (tmp_path / "references" / f"{name}.md").read_text(encoding="utf-8")
        for line in guide.template(name).splitlines():
            if line.startswith("## "):
                assert line in ref.splitlines()


@pytest.mark.parametrize("mode", MODES)
def test_guide_text(mode):
    full = guide.guide_text(None, mode)
    assert f"Active mode: **{mode}**" in full
    assert "{save_modes}" not in full
    assert guide.guide_text("plan") == guide.template("plan")
    assert "## Findings" in guide.guide_text("result")
    assert "kb_resolve_project" in guide.guide_text("projects", mode)
    with pytest.raises(KBError) as e:
        guide.guide_text("bogus")
    assert e.value.code == VALIDATION
    assert "plan" in e.value.data["sections"] and "save" in e.value.data["sections"]


# ---------------------------------------------------------------- drift

def _all_texts() -> list[str]:
    texts = [(guide.GUIDE_DIR / n).read_text(encoding="utf-8") for n in
             ("instructions.md", "skill.md", "fragments.yaml", "tools.yaml")]
    texts.append(guide.render_skill_md())
    for mode in MODES:
        texts.append(guide.instructions(mode))
        texts.append(guide.checkpoint_reminder(mode))
        texts.append(guide.guide_text(None, mode))
        for tool in TOOLS:
            texts.append(guide.tool_description(tool, mode))
    for tool in TOOLS:
        for param in (guide._yaml("tools.yaml")[tool].get("params") or {}):
            texts.append(guide.param_description(tool, param))
    return texts


def _call_args(text: str, start: int) -> list[str]:
    """Top-level argument names of the call whose '(' is at text[start]."""
    depth, quote, i, buf, args = 0, None, start, "", []
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c in "([{":
            depth += 1
            if depth > 1:
                buf += c
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                args.append(buf)
                break
            buf += c
        elif c == "," and depth == 1:
            args.append(buf)
            buf = ""
        elif depth >= 1:
            buf += c
        i += 1
    names = []
    for a in args:
        a = a.strip()
        m = re.match(r"([a-z_]+)\s*(=|$)", a)
        if m:
            names.append(m.group(1))
        elif a:
            names.append(None)  # prose or placeholder: reported below
    return names


def test_all_kb_tokens_are_tools():
    for text in _all_texts():
        for tok in set(re.findall(r"\bkb_[a-z_]+", text)):
            assert tok in TOOLS, f"unknown tool name {tok!r} in guide text"


async def _real_schemas(tmp_path) -> dict[str, set[str]]:
    from kb_mcp.config import Settings
    from kb_mcp.core import KB
    from kb_mcp.server import build_mcp

    settings = Settings(data_dir=tmp_path / "data", index_path=tmp_path / "idx" / "index.sqlite")
    kb = KB(settings)
    try:
        mcp = build_mcp(kb, settings)
        tools = await mcp.list_tools()
    finally:
        kb.close()
    out = {}
    for t in tools:
        schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)
        out[t.name] = set((schema or {}).get("properties", {}))
    return out


async def test_drift_against_real_schemas(tmp_path):
    schemas = await _real_schemas(tmp_path)
    assert set(schemas) == set(TOOLS)
    source = guide._yaml("tools.yaml")
    for tool, params in schemas.items():
        # forward: every real parameter is described, and tools.yaml lists nothing else
        for p in params:
            assert guide.param_description(tool, p), f"{tool}.{p} has no param description"
        assert set(source[tool].get("params") or {}) <= params, f"tools.yaml has unknown params for {tool}"
    # call-like text: kb_xxx(a, b=...) must use real parameter names
    for text in _all_texts():
        for m in re.finditer(r"\b(kb_[a-z_]+)\(", text):
            tool = m.group(1)
            for name in _call_args(text, m.end() - 1):
                assert name is not None, f"non-parameter argument in call to {tool}"
                assert name in schemas[tool], f"{tool}({name}) is not a real parameter"
