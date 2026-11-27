from __future__ import annotations

import pytest

from kb_mcp import textnorm as t


def test_russian_lemmas():
    assert t.norm_word("авторизация") == t.norm_word("авторизации")
    assert t.norm_word("токенами") == t.norm_word("токены") == "токен"
    assert t.norm_word("отказались") == "отказаться"


def test_yo_folding():
    assert t.norm_word("ёлка") == "елка"
    assert t.norm_word("Ёлка") == t.norm_word("елка")


def test_english_stems():
    assert t.norm_word("authorize") == t.norm_word("Authorization")
    assert t.norm_word("refactoring") == t.norm_word("refactor")


def test_mixed_tokens_and_split():
    assert t.norm_word("jwt2") == "jwt2"
    assert t.words("kb_update jwt2, foo-bar") == ["kb", "update", "jwt2", "foo", "bar"]
    assert t.normalize("kb_update") == "kb updat"
    assert t.norm_set("Токены tokens") == {"токен", "token"}


def test_build_fts_query_words_and_phrases():
    q = t.build_fts_query('auth "token refresh"')
    assert '"token refresh"' in q
    assert '"auth"*' in q
    assert "title_n" in q and "body" in q


@pytest.mark.parametrize("raw", ["", "   ", '""', "***", '"', "^", "()", "-", ":"])
def test_build_fts_query_empty(raw):
    assert t.build_fts_query(raw) is None


@pytest.mark.parametrize("raw", ["NOT", "AND (", "-foo", "col:val", 'a "b', "NEAR(a b)", "a OR b"])
def test_build_fts_query_quotes_operators(raw):
    q = t.build_fts_query(raw)
    assert q is not None
    # every operator word appears only inside quotes
    import re

    stripped = re.sub(r'"[^"]*"\*?', "", q)
    for op in ("NOT", "AND", "NEAR"):
        assert op not in stripped.replace("OR", "")


def test_make_snippet_window():
    body = "word " * 100 + "needle here " + "tail " * 100
    s = t.make_snippet(body, "needle", width=40)
    assert "needle" in s
    assert s.startswith("…") and s.endswith("…")
    assert len(s) < 70


def test_make_snippet_inflected_and_prefix():
    assert "авторизации" in t.make_snippet("Мы делаем авторизации пользователей.", "авторизация")
    assert "refactoring" in t.make_snippet("x " * 50 + "refactoring plan", "refact", width=30)


def test_make_snippet_fallback():
    body = "alpha beta gamma " * 30
    s = t.make_snippet(body, "zzz", width=20)
    assert s.startswith("alpha beta gamma") and s.endswith("…")
    assert t.make_snippet("short", "zzz") == "short"


def test_similarity():
    assert t.similarity("Auth plan", "Auth plan") == 1.0
    assert t.similarity("Auth plan", "Database backup schedule") < 0.4
    assert t.similarity("План миграции базы", "Плана миграции баз") > 0.8
    assert t.similarity("", "x") == 0.0


def test_token_similarity():
    assert t.token_similarity("Phase 1 results", "Phase 1 results") == 1.0
    assert t.token_similarity("Phase 1 results", "Phase 2 results") == 0.5
    assert t.token_similarity("JWT вместо сессий", "JWT вместо сессии") == 1.0
    assert t.token_similarity("", "x") == 0.0 and t.token_similarity("x", "!!") == 0.0
