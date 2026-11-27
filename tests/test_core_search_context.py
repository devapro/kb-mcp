from __future__ import annotations

import json

from kb_mcp import guide
from tests.conftest import mk


def test_search_scopes(kb):
    kb.create_project("other", "Other")
    mk(kb, "Local jwt", summary="local doc about tokens", project="demo")
    mk(kb, "Global jwt", summary="global doc about tokens", project="global")
    mk(kb, "Other jwt", summary="other doc about tokens", project="other")

    def titles(**kw):
        return {h["title"] for h in kb.search("tokens", **kw)["hits"]}

    assert titles(project="demo") == {"Local jwt", "Global jwt"}
    assert titles(project="demo", scope="project") == {"Local jwt"}
    assert titles(project="demo", scope="global") == {"Global jwt"}
    assert titles(project="demo", scope="all") == {"Local jwt", "Global jwt", "Other jwt"}
    res = kb.search("tokens")
    assert res["scope"] == "all" and "no project given" in res["note"] and len(res["hits"]) == 3
    assert res["reminder"] == guide.checkpoint_reminder(kb.settings.save_mode)
    json.dumps(res)
    hit = kb.search("tokens", project="demo")["hits"][0]
    assert set(hit) == {"id", "title", "type", "project", "status", "summary", "snippet", "updated", "tags"}


def test_search_filters_and_hint(kb):
    mk(kb, "Tagged", summary="alpha topic", tags=["a", "b"], type="note")
    mk(kb, "Other type", summary="alpha topic too", type="knowledge")
    assert len(kb.search("alpha", project="demo", type="knowledge")["hits"]) == 1
    assert len(kb.search("alpha", project="demo", tags=["a", "b"])["hits"]) == 1
    assert len(kb.search("alpha", project="demo", status="done")["hits"]) == 0
    miss = kb.search("nothinghere", project="demo")
    assert miss["hits"] == [] and "rephrasings" in miss["hint"]
    assert len(kb.search("alpha", project="demo", limit=999)["hits"]) == 2


def test_search_ru_en(kb):
    mk(kb, "Авторизация", summary="Описание авторизации пользователей", body="Вход токены доступа", type="knowledge")
    mk(kb, "Authorization", summary="How to authorize requests", body="x", type="note")
    assert kb.search("авторизация", project="demo")["hits"]
    assert kb.search("токенами", project="demo")["hits"]
    assert any(h["title"] == "Authorization" for h in kb.search("authorize", project="demo")["hits"])


def test_list_docs(kb):
    for i in range(3):
        mk(kb, f"Doc {'abc'[i]}{i} unlike{i * 'z'}", summary=f"s{i} " + "q" * (i * 5 + 1), pinned=(i == 0))
    res = kb.list_docs(project="demo", limit=2)
    assert res["total"] == 3 and len(res["items"]) == 2 and res["scope"] == "project+global"
    assert set(res["items"][0]) == {"id", "title", "type", "project", "status", "summary", "updated", "tags", "pinned"}
    assert kb.list_docs(project="demo", sort="title")["items"][0]["title"].startswith("Doc a")
    assert kb.list_docs(project="demo", offset=2)["items"].__len__() == 1
    assert kb.list_docs()["note"]


def test_context_format(kb):
    kb.update_project("demo", description="Payments backend")
    assert "No docs yet." in kb.context("demo") and kb.context("demo").endswith(guide.checkpoint_reminder("offer"))
    kb.create_project("p2", "other")
    g = mk(kb, "Postgres tips", summary="Global pinned tip", type="knowledge", project="global", pinned=True)
    p = mk(kb, "JWT over sessions", summary="Use JWT access tokens " + "long " * 60, type="note", pinned=True)
    pl = mk(kb, "Auth rollout", summary="Move from cookies", type="plan", status="draft", tags=["auth", "jwt"])
    done = mk(kb, "Old plan", summary="finished stuff", type="plan", status="done", tags=["auth"])
    old = mk(kb, "Superseded thing", summary="obsolete material", status="superseded")
    for i in range(10):
        mk(kb, f"Result {i} {'xyz'[i % 3]}{i}", summary=f"recent {i} " + "r" * (i + 1), type="note", tags=["stripe"])
    mk(kb, "No summary", type="note", summary="x")
    nos = kb.index.get(mk(kb, "Missing sum", summary="x")["id"])
    path = kb.data_dir / nos["path"]
    path.write_text(path.read_text().replace("summary: x", "summary: ''"))
    kb.handle_changes([path])
    ctx = kb.context("demo")
    lines = ctx.split("\n")
    assert lines[0].startswith("demo — Payments backend · ")
    assert "plans 2" in lines[0] and "notes " in lines[0]
    assert lines.index("PINNED:") < lines.index("ACTIVE PLANS:") < lines.index("RECENT:")
    assert f"- [{g['id']}] global · knowledge · Postgres tips — Global pinned tip" in ctx
    pin_line = [ln for ln in lines if ln.startswith(f"- [{p['id']}]")][0]
    assert pin_line.endswith("…") and len(pin_line) < 260
    assert any(ln.startswith(f"- [{pl['id']}] Auth rollout — draft · ") for ln in lines)
    assert f"[{done['id']}]" in ctx and f"[{old['id']}]" not in ctx  # done plan in RECENT, superseded hidden
    plan_section = ctx.split("ACTIVE PLANS:")[1].split("RECENT:")[0]
    assert done["id"] not in plan_section
    recent = ctx.split("RECENT:")[1].split("TOP TAGS")[0]
    assert pl["id"] not in recent and p["id"] not in recent
    assert "TOP TAGS: stripe(10)" in ctx and "auth(2)" in ctx
    assert "HOUSEKEEPING: 1 doc missing summary: [" in ctx
    assert lines[-1] == guide.checkpoint_reminder("offer")


def test_context_budget(kb):
    for i in range(12):
        mk(kb, f"Topic number {i} {'abcdefghijkl'[i]}{i}", summary=f"Short summary {i} " + "w" * (i * 3 + 1),
           pinned=(i < 3))
    assert len(kb.context("demo")) < 3000
