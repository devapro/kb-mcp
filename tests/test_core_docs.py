from __future__ import annotations

import threading

import pytest

from kb_mcp.errors import KBError
from tests.conftest import body_for, mk


def err(fn, *a, **k) -> KBError:
    with pytest.raises(KBError) as ei:
        fn(*a, **k)
    return ei.value


def test_round_trip(kb):
    r = mk(kb, "Alpha note", body="line one\nline two")
    assert set(r) == {"id", "version", "path", "possible_duplicates", "superseded", "size"}
    assert r["size"] == {"before": 0, "after": 17, "delta": 17}
    assert r["path"].startswith("projects/demo/notes/") and r["path"].endswith("-alpha-note.md")
    g = kb.get(r["id"])
    assert g["version"] == r["version"] and g["body"] == "line one\nline two"
    assert g["meta"]["project"] == "demo" and g["meta"]["type"] == "note"
    u = kb.update(r["id"], r["version"], edits=[{"old": "two", "new": "2"}], meta={"tags": ["x"]})
    assert u["size"] == {"before": 17, "after": 15, "delta": -2}
    assert kb.get(r["id"])["body"] == "line one\nline 2"
    d = kb.delete(r["id"], u["version"])
    assert d["deleted"] and d["trash_path"].startswith(".trash/") and d["trash_path"].endswith(r["path"])
    assert not (kb.data_dir / r["path"]).exists()
    assert kb.get(r["id"])["meta"]["deleted"] is True
    rs = kb.restore(r["id"])
    assert rs["path"] == r["path"] and (kb.data_dir / r["path"]).exists()
    assert kb.get(r["id"])["body"] == "line one\nline 2"


def test_validation_errors(kb):
    assert err(kb.create, project="demo", type="note", title="t", summary="", body="x").code == "VALIDATION"
    assert "summary is required" in err(kb.create, project="demo", type="note", title="t", summary=" ", body="x").hint
    assert err(kb.create, project="nope", type="note", title="t", summary="s", body="x").code == "PROJECT_UNKNOWN"
    assert err(kb.create, project="demo", type="zzz", title="t", summary="s", body="x").code == "VALIDATION"
    assert err(kb.create, project="demo", type="note", title="", summary="s", body="x").code == "VALIDATION"
    e = err(kb.create, project="demo", type="note", title="t", summary="s", body="x", status="weird")
    assert e.code == "VALIDATION"
    assert err(kb.create, project="demo", type="note", title="t", summary="s", body="x", tags="a").code == "VALIDATION"
    assert err(kb.get, "nope").code == "NOT_FOUND"
    assert err(kb.list_docs, sort="bad").code == "VALIDATION"
    assert err(kb.search, "").code == "VALIDATION"
    assert err(kb.search, "x", scope="bad").code == "VALIDATION"
    assert err(kb.context, "nope").code == "PROJECT_UNKNOWN"


def test_missing_headings_and_freeform(kb):
    e = err(kb.create, project="demo", type="plan", title="P", summary="s", body="just text")
    assert e.code == "MISSING_HEADINGS"
    d = e.to_dict()
    assert "Goal" in d["missing"] and d["template"] and d["hint"]
    mk(kb, "A plan", type="plan")
    mk(kb, "Free", type="note", body="anything")
    mk(kb, "Know", type="knowledge", body="anything")


@pytest.mark.parametrize(
    "t1,t2",
    [
        ("Auth refactor plan", "Auth refactoring plan"),
        ("План миграции базы данных", "План миграции базы"),
    ],
)
def test_strong_duplicate_titles(kb, t1, t2):
    mk(kb, t1, type="note", summary="Same summary for both titles")
    e = err(mk, kb, t2, type="note", summary="Same summary for both titles", confirm_new=False)
    assert e.code == "DUPLICATE" and e.data["matches"][0]["title"] == t1
    assert "confirm_new" in e.hint


def test_strong_duplicate_summary(kb):
    mk(kb, "First title", summary="Exactly the same summary text here")
    assert err(mk, kb, "Second one", summary="Exactly the same summary text here", confirm_new=False).code == "DUPLICATE"


SERIES = [
    ("Phase 1 results", "Load test of phase 1: p95 120 ms at 200 rps, no errors",
     "Phase 2 results", "Load test of phase 2: p95 95 ms at 400 rps, two timeouts"),
    ("Deploy plan v2", "Rollout steps for the v2 deploy: canary then full, rollback via flag",
     "Deploy plan v3", "Rollout steps for the v3 deploy: blue green switch, DNS cutover at night"),
    ("Benchmark results for Postgres", "Postgres 16 insert throughput measured with pgbench on c5.xlarge",
     "Benchmark results for MySQL", "MySQL 8 sysbench oltp read write numbers on the same instance"),
    ("Auth refactor plan", "Split the auth module into token and session services",
     "Billing refactor plan", "Move invoice generation out of the payments monolith"),
]


@pytest.mark.parametrize("t1,s1,t2,s2", SERIES)
def test_series_docs_not_duplicates(kb, t1, s1, t2, s2):
    mk(kb, t1, summary=s1, confirm_new=False)
    mk(kb, t2, summary=s2, confirm_new=False)


@pytest.mark.parametrize(
    "t1,s1,t2,s2",
    [
        ("Same title", "Same summary of the thing", "Same title", "Same summary of the thing"),
        ("JWT instead of sessions", "We chose JWT tokens over server side sessions for the API",
         "Use JWT instead of sessions", "We chose JWT tokens over server side sessions for the API."),
        ("JWT вместо сессий", "Выбрали JWT для авторизации API", "JWT вместо сессии", "Выбрали JWT для авторизации API"),
    ],
)
def test_true_duplicates_blocked(kb, t1, s1, t2, s2):
    mk(kb, t1, summary=s1, confirm_new=False)
    e = err(mk, kb, t2, summary=s2, confirm_new=False)
    assert e.code == "DUPLICATE" and 0.8 <= e.data["matches"][0]["similarity"] <= 1.0


@pytest.mark.parametrize(
    "t1,t2",
    [("Auth refactor plan", "Billing refactor plan"), ("Redis caching decision", "Postgres indexing decision")],
)
def test_not_duplicates(kb, t1, t2):
    mk(kb, t1, confirm_new=False)
    mk(kb, t2, confirm_new=False)


def test_same_title_other_type_ok(kb):
    mk(kb, "Same title", type="note", confirm_new=False)
    mk(kb, "Same title", type="knowledge", confirm_new=False)


def test_confirm_new_and_supersedes(kb):
    a = mk(kb, "Cache design")
    b = mk(kb, "Cache design", confirm_new=True)
    assert b["id"] != a["id"] and b["path"].endswith("-2.md")
    c = mk(kb, "Cache design", confirm_new=False, links={"supersedes": [a["id"]]})
    assert c["superseded"] == [a["id"]]
    assert kb.get(a["id"])["meta"]["status"] == "superseded"
    assert err(mk, kb, "Other", links={"supersedes": ["missing"]}, confirm_new=False).code == "NOT_FOUND"


def test_possible_duplicates_weak(kb):
    mk(kb, "Postgres connection pooling", summary="How pgbouncer pooling works in production setups")
    r = mk(kb, "Connection pooling notes", summary="Tuning pooling for postgres under load", confirm_new=False)
    assert r["possible_duplicates"]
    assert set(r["possible_duplicates"][0]) == {"id", "title", "type", "status", "summary"}


def test_update_inserts_and_line_numbers(kb):
    r = mk(kb, "Lines", body="a\nb\nc")
    g = kb.get(r["id"], line_numbers=True)
    assert g["body"].split("\n")[1] == "   2\tb"
    u = kb.update(r["id"], r["version"], inserts=[{"text": "X", "after_line": 2}])
    assert kb.get(r["id"])["body"] == "a\nb\nX\nc"
    u2 = kb.update(r["id"], u["version"], inserts=[{"text": "end", "at": "end"}])
    assert kb.get(r["id"])["body"].endswith("end")
    assert err(kb.update, r["id"], u2["version"]).code == "VALIDATION"
    assert err(kb.update, r["id"], u2["version"], edits=[{"old": "zzz", "new": "q"}]).code == "EDIT_MISMATCH"


def test_version_conflict_after_external_edit(kb):
    r = mk(kb, "Ext", body="orig")
    p = kb.data_dir / r["path"]
    p.write_text(p.read_text().replace("orig", "changed"))
    e = err(kb.update, r["id"], r["version"], meta={"pinned": True})
    assert e.code == "VERSION_CONFLICT"
    d = e.to_dict()
    assert d["body"] == "changed" and d["current_version"] != r["version"] and d["meta"]["title"] == "Ext"
    assert err(kb.delete, r["id"], r["version"]).code == "VERSION_CONFLICT"
    kb.update(r["id"], d["current_version"], meta={"pinned": True})


def test_meta_moves_keep_id(kb):
    kb.create_project("other", "Other")
    r = mk(kb, "Movable", type="note")
    u = kb.update(r["id"], r["version"], meta={"type": "knowledge"})
    assert u["moved_from"] == r["path"] and "/knowledge/" in u["path"]
    assert not (kb.data_dir / r["path"]).exists() and kb.get(r["id"])["meta"]["type"] == "knowledge"
    u2 = kb.update(r["id"], u["version"], meta={"project": "other", "status": "done"})
    assert u2["path"].startswith("projects/other/knowledge/")
    assert kb.get(r["id"])["meta"]["project"] == "other"
    assert kb.list_docs(project="demo", scope="project")["total"] == 0
    assert err(kb.update, r["id"], u2["version"], meta={"project": "zzz"}).code == "PROJECT_UNKNOWN"
    assert err(kb.update, r["id"], u2["version"], meta={"type": "zzz"}).code == "VALIDATION"


def test_protected_and_bad_meta(kb):
    r = mk(kb, "Prot")
    for key in ("id", "created", "updated"):
        assert err(kb.update, r["id"], r["version"], meta={key: "x"}).code == "VALIDATION"
    assert err(kb.update, r["id"], r["version"], meta={"title": ""}).code == "VALIDATION"
    assert err(kb.update, r["id"], r["version"], meta={"status": "bad"}).code == "VALIDATION"
    assert err(kb.update, r["id"], r["version"], meta={"pinned": "yes"}).code == "VALIDATION"


def test_links_merge_and_custom_keys(kb):
    a, b = mk(kb, "Aaa topic"), mk(kb, "Bbb other")
    r = mk(kb, "Linker", links={"related": [a["id"]]})
    u = kb.update(r["id"], r["version"], meta={"links": {"depends": [b["id"]], "x": ["1"]}, "custom": 5})
    meta = kb.get(r["id"])["meta"]
    assert meta["links"] == {"related": [a["id"]], "depends": [b["id"]], "x": ["1"]} and meta["custom"] == 5
    u = kb.update(r["id"], u["version"], meta={"links": {"x": None, "related": None}, "custom": None})
    meta = kb.get(r["id"])["meta"]
    assert meta["links"] == {"depends": [b["id"]]} and "custom" not in meta
    u = kb.update(r["id"], u["version"], meta={"links": {"supersedes": [a["id"]]}})
    assert kb.get(a["id"])["meta"]["status"] == "superseded"
    assert err(kb.update, r["id"], u["version"], meta={"links": {"supersedes": ["nope"]}}).code == "NOT_FOUND"


def test_delete_trash_layout_listing_search(kb):
    r = mk(kb, "Trashme", summary="searchable zebra summary", body="zebra body")
    assert kb.search("zebra")["hits"]
    d = kb.delete(r["id"], r["version"])
    assert d["trash_path"].split("/")[2:] == r["path"].split("/")
    assert not kb.search("zebra")["hits"]
    items = kb.list_docs(project="demo", deleted=True)["items"]
    assert items[0]["id"] == r["id"] and items[0]["original_path"] == r["path"] and items[0]["deleted_at"]
    assert kb.list_docs(project="demo")["total"] == 0
    e = err(kb.update, r["id"], r["version"], meta={"pinned": True})
    assert e.code == "NOT_FOUND" and "kb_restore" in e.hint
    assert err(kb.delete, r["id"], r["version"]).code == "NOT_FOUND"
    assert err(kb.restore, "nope").code == "NOT_FOUND"


def test_restore_suffix_on_clash_and_not_trashed(kb):
    r = mk(kb, "Clash")
    assert err(kb.restore, r["id"]).code == "VALIDATION"
    kb.delete(r["id"], r["version"])
    p = kb.data_dir / r["path"]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("---\nid: OTHER1\ntitle: Occupant\nsummary: s\n---\n\nx\n")
    rs = kb.restore(r["id"])
    assert rs["path"] == r["path"][:-3] + "-2.md" and (kb.data_dir / rs["path"]).exists()


def test_two_deletes_same_day_suffix(kb):
    a = mk(kb, "Same name", confirm_new=True)
    kb.delete(a["id"], a["version"])
    b = mk(kb, "Same name", confirm_new=True)
    assert b["path"] == a["path"]
    d = kb.delete(b["id"], b["version"])
    assert d["trash_path"].endswith("-2.md")


def test_source_machine_override(kb):
    r = mk(kb, "Src", source={"machine": "agent-said", "agent": "cc", "empty": ""}, machine="hdr", confirm_new=True)
    assert kb.get(r["id"])["meta"]["source"] == {"machine": "hdr", "agent": "cc"}
    r2 = mk(kb, "Src2", source={"machine": "agent-said"}, confirm_new=True)
    assert kb.get(r2["id"])["meta"]["source"] == {"machine": "agent-said"}


def test_global_docs_and_pinned(kb):
    r = mk(kb, "Global thing", project="global", pinned=True)
    assert r["path"].startswith("global/notes/")
    assert kb.get(r["id"])["meta"]["project"] == "global"


def test_threads(kb):
    errors = []

    def work(i):
        try:
            for j in range(5):
                mk(kb, f"Thread {i} doc {j} {'abcdefghij'[i]}{j}qq", summary=f"summary {i}-{j} " + "w" * (i * 7 + j * 3), confirm_new=True)
        except Exception as e:  # pragma: no cover
            errors.append(e)

    ts = [threading.Thread(target=work, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors
    assert kb.list_docs(project="demo", scope="project", limit=100)["total"] == 30
