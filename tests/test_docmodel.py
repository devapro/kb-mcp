from __future__ import annotations

import pytest

from kb_mcp import docmodel as dm


def test_roundtrip_canonical_unicode_and_unknown_keys():
    meta = {
        "id": "01ABC",
        "title": "План миграции: «шаг 1»",
        "summary": "Résumé — naïve ✓",
        "status": "active",
        "tags": ["a", "б"],
        "pinned": False,
        "created": "2026-11-27T14:03:00Z",
        "updated": "2026-11-28T09:00:00Z",
        "zeta": {"x": 1},
        "alpha": "custom",
    }
    body = "# Заголовок\n\nТекст с unicode ✓\n\n- item"
    text = dm.serialize(meta, body)
    assert "created: 2026-11-27T14:03:00Z\n" in text
    assert "updated: 2026-11-28T09:00:00Z\n" in text
    assert "План миграции" in text  # readable, not escaped
    doc = dm.parse(text)
    assert doc.meta == meta
    assert isinstance(doc.meta["created"], str)
    assert doc.body == body
    assert doc.has_frontmatter
    assert dm.serialize(doc.meta, doc.body) == text


def test_key_order():
    meta = {"zzz": 1, "updated": "2026-01-01T00:00:00Z", "title": "T", "id": "I", "aaa": 2, "status": "draft"}
    text = dm.serialize(meta, "b")
    keys = [ln.split(":")[0] for ln in text.split("\n")[1:] if ":" in ln]
    assert keys == ["id", "title", "status", "updated", "zzz", "aaa"]


def test_no_frontmatter():
    doc = dm.parse("\n\n# Hi\n\ntext\n\n")
    assert doc.meta == {}
    assert doc.body == "# Hi\n\ntext"
    assert not doc.has_frontmatter


def test_empty_frontmatter():
    doc = dm.parse("---\n---\n\nbody\n")
    assert doc.meta == {}
    assert doc.body == "body"
    assert doc.has_frontmatter


def test_invalid_yaml_raises():
    with pytest.raises(dm.FrontmatterError):
        dm.parse("---\nkey: [unclosed\n---\n\nbody\n")


def test_list_frontmatter_raises():
    with pytest.raises(dm.FrontmatterError):
        dm.parse("---\n- a\n- b\n---\n\nbody\n")


def test_crlf():
    doc = dm.parse("---\r\ntitle: T\r\n---\r\n\r\nline1\r\nline2\r\n")
    assert doc.meta == {"title": "T"}
    assert doc.body == "line1\nline2"


def test_datetime_and_date_converted():
    doc = dm.parse("---\ncreated: 2026-11-27T14:03:00Z\nd: 2026-11-27\nz: 2026-11-27T16:03:00+02:00\n---\nx\n")
    assert doc.meta["created"] == "2026-11-27T14:03:00Z"
    assert doc.meta["d"] == "2026-11-27"
    assert doc.meta["z"] == "2026-11-27T14:03:00Z"


def test_empty_body():
    text = dm.serialize({"title": "T"}, "")
    assert text == "---\ntitle: T\n---\n"
    doc = dm.parse(text)
    assert doc.body == ""
    assert doc.meta == {"title": "T"}


def test_version_of():
    v = dm.version_of("abc")
    assert len(v) == 12 and all(c in "0123456789abcdef" for c in v)
    assert v == dm.version_of("abc") == dm.version_of(b"abc")
    assert v != dm.version_of("abd")


def test_new_id():
    ids = {dm.new_id() for _ in range(100)}
    assert len(ids) == 100
    assert all(len(i) == 26 for i in ids)


def test_now_and_today():
    assert dm.now_iso().endswith("Z") and len(dm.now_iso()) == 20
    assert len(dm.today()) == 10


@pytest.mark.parametrize(
    "title,expected",
    [
        ("Auth refactor plan", "auth-refactor-plan"),
        ("План миграции", "план-миграции"),
        ("  Hello,   World!!  ", "hello-world"),
        ("a_b/c.d", "a-b-c-d"),
        ("", "untitled"),
        ("!!!", "untitled"),
    ],
)
def test_slugify(title, expected):
    assert dm.slugify(title) == expected


def test_slugify_long():
    s = dm.slugify("word " * 40)
    assert len(s) <= 60
    assert not s.endswith("-")
    assert all(p == "word" for p in s.split("-"))
    assert len(dm.slugify("x" * 100)) == 60


def test_headings_skip_fences_and_closing_hashes():
    body = "# One #\n```\n# not\n```\ntext\n~~~python\n## nope\n~~~\n## Two ##  \n#nospace\n### Three"
    hs = dm.headings(body)
    assert [(h.line, h.level, h.text) for h in hs] == [(0, 1, "One"), (8, 2, "Two"), (10, 3, "Three")]


def test_headings_longer_fence_needs_matching_close():
    body = "````\n```\n# inside\n````\n# out"
    assert [h.text for h in dm.headings(body)] == ["out"]


def test_first_h1():
    assert dm.first_h1("text\n## a\n# Title\n# Other") == "Title"
    assert dm.first_h1("## a") is None
    assert dm.first_h1("```\n# x\n```") is None


def test_missing_headings():
    body = "# Goal:\n\n### approach\n\n## Other"
    assert dm.missing_headings(body, ["Goal", "Approach", "Phases"]) == ["Phases"]
    assert dm.missing_headings(body, ["goal:"]) == []


def test_load_types_defaults(tmp_path):
    types = dm.load_types(tmp_path)
    assert set(types) == set(dm.DEFAULT_TYPES)
    assert types["plan"].folder == "plans"
    assert types["plan"].required_headings == ["Goal", "Approach", "Phases", "Open questions"]
    assert types["plan"].template
    assert types["note"].required_headings == []
    assert types["note"].template is None
    assert types["decision"].required_headings
    assert types["result"].required_headings


def test_load_types_kb_yaml_adds_and_overrides(tmp_path):
    (tmp_path / "kb.yaml").write_text(
        "types:\n"
        "  runbook:\n    folder: runbooks\n    template: |\n      ## Steps\n      1. x\n\n      ## Rollback\n"
        "  plan:\n    template: |\n      ## Only\n      text\n",
        encoding="utf-8",
    )
    types = dm.load_types(tmp_path)
    assert types["runbook"].folder == "runbooks"
    assert types["runbook"].required_headings == ["Steps", "Rollback"]
    assert types["plan"].folder == "plans"
    assert types["plan"].required_headings == ["Only"]
    assert "note" in types


@pytest.mark.parametrize(
    "content",
    [
        "types: [a: b",
        "types: 5",
        "types:\n  Bad Name:\n    folder: x\n",
        "types:\n  runbook:\n    template: x\n",  # new type without folder
        "types:\n  x:\n    folder: ok\n    bogus: 1\n",
    ],
)
def test_load_types_invalid_kb_yaml_falls_back(tmp_path, caplog, content):
    (tmp_path / "kb.yaml").write_text(content, encoding="utf-8")
    types = dm.load_types(tmp_path)
    assert set(types) == set(dm.DEFAULT_TYPES)
    assert types["plan"].required_headings == ["Goal", "Approach", "Phases", "Open questions"]
    assert any(r.levelname == "WARNING" for r in caplog.records)
