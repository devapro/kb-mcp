from __future__ import annotations

import sqlite3

import pytest

from kb_mcp import index as index_mod
from kb_mcp.index import Index


def rec(id, title, *, project="p1", type="note", path=None, summary="", status="active", tags=(),
        pinned=False, created="2026-01-01T00:00:00Z", updated="2026-01-01T00:00:00Z", deleted=False,
        mtime=1.0, size=10, **kw):
    return {
        "id": id, "project": project, "type": type,
        "path": path or f"projects/{project}/{type}s/{id}.md",
        "title": title, "summary": summary, "status": status, "tags": list(tags), "pinned": pinned,
        "links": {}, "source": {}, "created": created, "updated": updated, "version": "v" + id,
        "mtime": mtime, "size": size, "deleted": deleted, "deleted_at": None, "original_path": None, **kw,
    }


@pytest.fixture
def idx(tmp_path):
    i = Index(tmp_path / "sub" / "index.sqlite")
    yield i
    i.close()


@pytest.fixture
def corpus(idx):
    idx.upsert(rec("a", "Авторизация пользователей", tags=["auth", "безопасность"],
                   updated="2026-03-01T00:00:00Z", created="2026-01-03T00:00:00Z"),
               "Описание процесса авторизации через JWT.")
    idx.upsert(rec("b", "Токены", type="knowledge", tags=["auth"], updated="2026-02-01T00:00:00Z",
                   created="2026-01-02T00:00:00Z"),
               "Работа с токенами доступа и refresh токенами.")
    idx.upsert(rec("c", "Auth overview", project="global", type="plan", pinned=True,
                   updated="2026-01-15T00:00:00Z", created="2026-01-01T00:00:00Z"),
               "Authorization flow for the API. Use kb_update to change docs. Refactoring is planned.")
    idx.upsert(rec("d", "Billing", project="p2", type="decision", status="done", tags=["billing"],
                   updated="2026-04-01T00:00:00Z"),
               "Invoices are generated nightly. The Authorization header is required.")
    return idx


def ids(hits):
    return [h["id"] for h in hits]


def test_russian_inflection(corpus):
    assert "a" in ids(corpus.search("авторизации"))
    assert "a" in ids(corpus.search("авторизация"))
    assert "b" in ids(corpus.search("токенами"))
    assert "b" in ids(corpus.search("токены"))
    assert "b" in ids(corpus.search("ТОКЕН"))


def test_english_stem(corpus):
    assert "c" in ids(corpus.search("authorize"))
    assert set(ids(corpus.search("authorize"))) >= {"c", "d"}


def test_prefix_and_identifier(corpus):
    assert "c" in ids(corpus.search("refact"))
    assert "c" in ids(corpus.search("kb_upd"))
    assert "c" in ids(corpus.search("kb_update"))


def test_phrase(corpus):
    assert ids(corpus.search('"authorization flow"')) == ["c"]
    assert "c" not in ids(corpus.search('"flow authorization"'))
    assert "c" not in ids(corpus.search('"header flow"'))


def test_title_beats_body(idx):
    idx.upsert(rec("t", "Caching strategy"), "Nothing relevant here at all.")
    idx.upsert(rec("u", "Other"), "We discuss caching strategy in the body only.")
    assert ids(idx.search("caching"))[:2] == ["t", "u"]


def test_superseded_ranks_lower(idx):
    idx.upsert(rec("s", "Cache design", status="superseded"), "cache design notes")
    idx.upsert(rec("x", "Cache design", status="active"), "cache design notes")
    hits = idx.search("cache design")
    assert ids(hits) == ["x", "s"]
    assert hits[0]["score"] < hits[1]["score"] < 0
    idx.upsert(rec("y", "Cache design", status="archived"), "cache design notes")
    assert ids(idx.search("cache design"))[0] == "x"


def test_filters(corpus):
    assert set(ids(corpus.search("authorization", projects=["p2"]))) == {"d"}
    assert set(ids(corpus.search("authorization", projects=["p2", "global"]))) == {"c", "d"}
    assert ids(corpus.search("авторизация токены", type="knowledge")) == ["b"]
    assert ids(corpus.search("authorization", status="done")) == ["d"]
    assert set(ids(corpus.search("authorization", status=["done", "active"]))) == {"c", "d"}
    assert set(ids(corpus.search("авторизация токен", tags=["auth"]))) == {"a", "b"}
    assert ids(corpus.search("авторизация токен", tags=["auth", "безопасность"])) == ["a"]
    assert corpus.search("authorization", projects=[]) == []
    assert len(corpus.search("authorization", limit=1)) == 1


def test_hit_shape_and_snippet(corpus):
    hit = corpus.search("токенами")[0]
    assert hit["id"] == "b" and hit["tags"] == ["auth"] and hit["pinned"] is False
    assert "токенами" in hit["snippet"]
    assert isinstance(hit["score"], float)
    assert "refactoring" in corpus.search("refact")[0]["snippet"].lower()


def test_deleted_excluded_and_listed(corpus):
    corpus.upsert(rec("b", "Токены", type="knowledge", deleted=True, deleted_at="2026-05-01T00:00:00Z",
                      original_path="projects/p1/knowledge/b.md", path=".trash/2026-05-01/b.md"),
                  "Работа с токенами")
    assert "b" not in ids(corpus.search("токены"))
    page, total = corpus.list()
    assert "b" not in ids(page)
    page, total = corpus.list(deleted=True)
    assert ids(page) == ["b"] and total == 1
    got = corpus.get("b")
    assert got["deleted"] is True and got["original_path"] == "projects/p1/knowledge/b.md"
    assert corpus.body("b") == "Работа с токенами"
    # restoring puts it back in FTS
    corpus.upsert(rec("b", "Токены"), "Работа с токенами")
    assert "b" in ids(corpus.search("токены"))
    assert corpus.list(deleted=True)[1] == 0


def test_upsert_replaces_by_id(idx):
    idx.upsert(rec("a", "Old title"), "oldword")
    idx.upsert(rec("a", "New title"), "newword")
    assert idx.search("oldword") == []
    assert ids(idx.search("newword")) == ["a"]
    assert idx.list()[1] == 1
    assert idx.get("a")["title"] == "New title"


def test_upsert_evicts_by_path(idx):
    idx.upsert(rec("a", "First", path="projects/p1/notes/x.md"), "firstbody")
    idx.upsert(rec("b", "Second", path="projects/p1/notes/x.md"), "secondbody")
    assert idx.get("a") is None
    assert idx.search("firstbody") == []
    assert ids(idx.search("secondbody")) == ["b"]
    assert idx.get_by_path("projects/p1/notes/x.md")["id"] == "b"


def test_remove_path(idx):
    idx.upsert(rec("a", "Zed"), "zedbody")
    idx.remove_path("projects/p1/notes/a.md")
    assert idx.get("a") is None and idx.search("zedbody") == [] and idx.list()[1] == 0
    idx.remove_path("nonexistent")  # no error


def test_list_sorts_paging_total(corpus):
    page, total = corpus.list(sort="updated")
    assert total == 4 and ids(page) == ["d", "a", "b", "c"]
    assert ids(corpus.list(sort="created")[0])[:3] == ["a", "b", "c"]
    assert [r["title"] for r in corpus.list(sort="title")[0]] == [
        "Auth overview", "Billing", "Авторизация пользователей", "Токены"]
    page, total = corpus.list(sort="updated", limit=2, offset=1)
    assert ids(page) == ["a", "b"] and total == 4
    page, total = corpus.list(limit=2, offset=3)
    assert ids(page) == ["c"] and total == 4
    with pytest.raises(ValueError):
        corpus.list(sort="bogus")


def test_list_title_case_insensitive(idx):
    idx.upsert(rec("1", "banana"), "")
    idx.upsert(rec("2", "Apple"), "")
    idx.upsert(rec("3", "cherry"), "")
    assert [r["title"] for r in idx.list(sort="title")[0]] == ["Apple", "banana", "cherry"]


def test_list_filters(corpus):
    assert ids(corpus.list(projects=["p2"])[0]) == ["d"]
    assert set(ids(corpus.list(projects=["p1", "global"])[0])) == {"a", "b", "c"}
    assert ids(corpus.list(type="plan")[0]) == ["c"]
    assert ids(corpus.list(status="done")[0]) == ["d"]
    assert set(ids(corpus.list(status=["done", "active"])[0])) == {"a", "b", "c", "d"}
    assert set(ids(corpus.list(exclude_status=["done"])[0])) == {"a", "b", "c"}
    assert set(ids(corpus.list(tags=["auth"])[0])) == {"a", "b"}
    assert ids(corpus.list(tags=["auth", "безопасность"])[0]) == ["a"]
    assert ids(corpus.list(pinned=True)[0]) == ["c"]
    assert set(ids(corpus.list(pinned=False)[0])) == {"a", "b", "d"}


def test_exclude_status_with_null(idx):
    idx.upsert(rec("n", "No status", status=None), "x")
    assert ids(idx.list(exclude_status=["done"])[0]) == ["n"]


def test_counts(corpus):
    assert corpus.counts() == {"p1": {"note": 1, "knowledge": 1}, "global": {"plan": 1},
                               "p2": {"decision": 1}}
    assert corpus.counts(["p2"]) == {"p2": {"decision": 1}}
    corpus.upsert(rec("d", "Billing", project="p2", type="decision", deleted=True), "")
    assert corpus.counts(["p2"]) == {}


def test_top_tags(corpus):
    assert corpus.top_tags() == [("auth", 2), ("billing", 1), ("безопасность", 1)]
    assert corpus.top_tags(["p2"]) == [("billing", 1)]
    assert corpus.top_tags(limit=1) == [("auth", 2)]


def test_file_states(corpus):
    corpus.upsert(rec("z", "Gone", deleted=True, path=".trash/z.md", mtime=5.5, size=7), "")
    states = corpus.file_states()
    assert states[".trash/z.md"] == (5.5, 7)
    assert states["projects/p1/notes/a.md"] == (1.0, 10)
    assert len(states) == 5


def test_ids_for_prefix(corpus):
    assert ids_set(corpus.ids_for_prefix("projects/p1/")) == {"a", "b"}
    assert corpus.ids_for_prefix("projects/p1") != []
    assert corpus.ids_for_prefix("nothing/") == []
    assert corpus.ids_for_prefix("projects/p%") == []  # LIKE wildcards are not special


def ids_set(x):
    return set(x)


def test_body_get(corpus):
    assert corpus.body("a").startswith("Описание")
    assert corpus.body("nope") is None
    assert corpus.get("nope") is None
    r = corpus.get("c")
    assert r["pinned"] is True and r["links"] == {} and isinstance(r["tags"], list)


def test_rec_roundtrip(idx):
    r = rec("r", "T", tags=["x", "y"], links={"supersedes": ["q"]}, source={"agent": "claude"})
    idx.upsert(r, "b")
    assert idx.get("r") == r


HOSTILE = ["NOT", "AND (", "*", '"', "-foo", "col:val", "^", "title:x", "NEAR(a b, 2)", "a OR",
           "(((", ")", "'", "; DROP TABLE docs", '"unterminated phrase', "{}", "OR OR", "\\", "%", "",
           "   ", "title_n : foo", "\x00", "a*b", "-", "+"]


@pytest.mark.parametrize("q", HOSTILE)
def test_hostile_queries_never_raise(corpus, q):
    assert isinstance(corpus.search(q), list)
    assert corpus.list()[1] == 4


def test_operator_words_are_literal(idx):
    idx.upsert(rec("1", "Not here"), "alpha")
    idx.upsert(rec("2", "other"), "beta")
    assert ids(idx.search("NOT alpha")) != []  # treated as words, not an operator


def test_user_version_mismatch_rebuilds(tmp_path):
    path = tmp_path / "i.sqlite"
    i = Index(path)
    i.upsert(rec("a", "Keep"), "body")
    i.close()
    i = Index(path)
    assert i.get("a") is not None  # same version persists
    i.close()
    db = sqlite3.connect(path)
    db.execute(f"PRAGMA user_version={index_mod.SCHEMA_VERSION + 7}")
    db.commit()
    db.close()
    i = Index(path)
    assert i.get("a") is None and i.list()[1] == 0
    i.upsert(rec("a", "Again"), "again body")
    assert ids(i.search("again")) == ["a"]
    i.close()
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == index_mod.SCHEMA_VERSION
    db.close()


def test_clear(corpus):
    corpus.clear()
    assert corpus.list()[1] == 0 and corpus.search("authorization") == []
    corpus.upsert(rec("a", "Back"), "back")
    assert ids(corpus.search("back")) == ["a"]


def test_other_thread_usable(idx):
    import threading

    idx.upsert(rec("a", "Thr"), "thread body")
    out = []
    th = threading.Thread(target=lambda: out.append(idx.search("thread")))
    th.start()
    th.join()
    assert ids(out[0]) == ["a"]
