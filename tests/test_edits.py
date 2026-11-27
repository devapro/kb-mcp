from __future__ import annotations

import pytest

from kb_mcp.edits import apply_changes
from kb_mcp.errors import AMBIGUOUS_SECTION, EDIT_MISMATCH, VALIDATION, KBError

DOC = "# Title\n\n## Goal\ng1\ng2\n\n## Phases\np\n\n### Phase 1\na\n\n### Phase 2\nb\n\n## Notes\nn"


def ins(**kw):
    return [kw]


def err(body, edits=None, inserts=None) -> KBError:
    with pytest.raises(KBError) as ei:
        apply_changes(body, edits, inserts)
    return ei.value


def test_noop():
    assert apply_changes(DOC) == DOC


def test_after_line_basic_and_bounds():
    assert apply_changes("a\nb\nc", inserts=ins(text="X", after_line=1)) == "a\nX\nb\nc"
    assert apply_changes("a\nb", inserts=ins(text="X", after_line=0)) == "X\na\nb"
    assert apply_changes("a\nb", inserts=ins(text="X", after_line=2)) == "a\nb\nX"


def test_after_line_out_of_range():
    assert err("a\nb", inserts=ins(text="X", after_line=3)).code == VALIDATION
    assert err("a", inserts=ins(text="X", after_line=-1)).code == VALIDATION


def test_after_line_same_n_keeps_order():
    out = apply_changes("a\nb", inserts=[
        {"text": "X1", "after_line": 1}, {"text": "X2", "after_line": 1}, {"text": "X3", "after_line": 1}])
    assert out == "a\nX1\nX2\nX3\nb"


def test_after_line_numbers_refer_to_original():
    out = apply_changes("a\nb\nc", inserts=[
        {"text": "T", "after_line": 1}, {"text": "TOP", "after_line": 0}, {"text": "E", "after_line": 3}])
    assert out == "TOP\na\nT\nb\nc\nE"


def test_after_line_blank_before_following_heading():
    out = apply_changes("a\n## H\nb", inserts=ins(text="X", after_line=1))
    assert out == "a\nX\n\n## H\nb"


def test_after_heading_appends_at_end_of_section_with_blank_before_next():
    out = apply_changes(DOC, inserts=ins(text="g3", after_heading="Goal"))
    assert out == DOC.replace("g2\n\n## Phases", "g2\ng3\n\n## Phases")


def test_after_heading_includes_subsections():
    out = apply_changes(DOC, inserts=ins(text="NEW", after_heading="Phases"))
    assert "b\nNEW\n\n## Notes" in out


def test_after_heading_last_section_and_no_blank_before_next_gets_one():
    assert apply_changes("## A\nx", inserts=ins(text="y", after_heading="A")) == "## A\nx\ny"
    assert apply_changes("## A\nx\n## B\nz", inserts=ins(text="y", after_heading="A")) == "## A\nx\ny\n\n## B\nz"


def test_empty_section():
    out = apply_changes("## A\n\n## B\nz", inserts=ins(text="y", after_heading="A"))
    assert out == "## A\n\ny\n\n## B\nz"
    assert apply_changes("## A", inserts=ins(text="y", after_heading="A")) == "## A\n\ny"


def test_heading_level_hint():
    body = "# Notes\nt\n## Notes\nu"
    assert err(body, inserts=ins(text="x", after_heading="Notes")).code == AMBIGUOUS_SECTION
    assert apply_changes(body, inserts=ins(text="x", after_heading="## Notes")) == "# Notes\nt\n## Notes\nu\nx"


def test_case_insensitive_match():
    out = apply_changes("## Progress\nx", inserts=ins(text="y", after_heading="progress"))
    assert out == "## Progress\nx\ny"


def test_path_disambiguates():
    body = "## Phases\n### Phase 2\na\n## Later\n### Phase 2\nb"
    out = apply_changes(body, inserts=ins(text="X", after_heading="Later::Phase 2"))
    assert out == "## Phases\n### Phase 2\na\n## Later\n### Phase 2\nb\nX"
    out = apply_changes(body, inserts=ins(text="X", after_heading="## Phases::### Phase 2"))
    assert out == "## Phases\n### Phase 2\na\nX\n## Later\n### Phase 2\nb".replace("a\nX\n##", "a\nX\n\n##")
    assert apply_changes(DOC, inserts=ins(text="Q", after_heading="Phases::Phase 2")).count("b\nQ\n\n## Notes") == 1


def test_duplicate_heading_ambiguous_with_candidates():
    body = "## Phases\n### Phase 2\na\n## Later\n### Phase 2\nb"
    e = err(body, inserts=ins(text="X", after_heading="Phase 2"))
    assert e.code == AMBIGUOUS_SECTION
    assert e.data["candidates"] == ["Phases::Phase 2", "Later::Phase 2"]
    assert e.hint


def test_missing_single_heading_created_at_end():
    out = apply_changes("# T\n\ntext", inserts=ins(text="done", after_heading="Progress"))
    assert out == "# T\n\ntext\n\n## Progress\n\ndone"
    out = apply_changes("text", inserts=ins(text="done", after_heading="### Deep"))
    assert out == "text\n\n### Deep\n\ndone"


def test_missing_heading_in_empty_body():
    assert apply_changes("", inserts=ins(text="x", after_heading="Progress")) == "## Progress\n\nx"


def test_created_heading_reused_by_next_insert():
    out = apply_changes("t", inserts=[{"text": "a", "after_heading": "P"}, {"text": "b", "after_heading": "P"}])
    assert out == "t\n\n## P\n\na\nb"


def test_missing_multi_component_mismatch_with_available():
    e = err(DOC, inserts=ins(text="x", after_heading="Phases::Phase 9"))
    assert e.code == EDIT_MISMATCH
    assert "Title::Phases::Phase 2" in e.data["available"]
    assert "Title" in e.data["available"]
    assert "Title::Goal" in e.data["available"]


def test_headings_in_code_fences_ignored():
    body = "## A\n```\n## B\n```\nx\n## C\nz"
    assert apply_changes(body, inserts=ins(text="y", after_heading="A")) == "## A\n```\n## B\n```\nx\ny\n\n## C\nz"
    out = apply_changes(body, inserts=ins(text="y", after_heading="B"))
    assert out.endswith("\n\n## B\n\ny")  # created, since the fenced one is not a heading


def test_at_end():
    assert apply_changes("a\nb", inserts=ins(text="X", at="end")) == "a\nb\nX"
    assert apply_changes("", inserts=ins(text="X", at="end")) == "X"


def test_leading_newline_makes_blank_line():
    assert apply_changes("a\nb", inserts=ins(text="\nX", after_line=1)) == "a\n\nX\nb"
    assert apply_changes("a", inserts=ins(text="\nX", at="end")) == "a\n\nX"
    assert apply_changes("## A\nx", inserts=ins(text="\ny", after_heading="A")) == "## A\nx\n\ny"
    assert apply_changes("## A", inserts=ins(text="\ny", after_heading="A")) == "## A\n\ny"


def test_trailing_newlines_stripped():
    assert apply_changes("a\nb", inserts=ins(text="X\n\n\n", after_line=1)) == "a\nX\nb"


def test_edits_basic_and_count_mismatch():
    assert apply_changes("foo bar", edits=[{"old": "foo", "new": "baz"}]) == "baz bar"
    e = err("x x", edits=[{"old": "x", "new": "y"}])
    assert e.code == EDIT_MISMATCH
    assert e.data["actual"] == 2
    e = err("abc", edits=[{"old": "zzz", "new": "y"}])
    assert e.data["actual"] == 0
    assert e.data["old"] == "zzz"


def test_old_truncated_in_error():
    assert len(err("abc", edits=[{"old": "q" * 200, "new": "y"}]).data["old"]) == 80


def test_deliberate_multi_replace():
    assert apply_changes("x x", edits=[{"old": "x", "new": "y", "expected_replacements": 2}]) == "y y"
    assert err("x x x", edits=[{"old": "x", "new": "y", "expected_replacements": 2}]).data["actual"] == 3


def test_edits_sequential():
    out = apply_changes("a", edits=[{"old": "a", "new": "b"}, {"old": "b", "new": "c"}])
    assert out == "c"


def test_empty_old_validation():
    assert err("a", edits=[{"old": "", "new": "x"}]).code == VALIDATION


def test_combined_order():
    body = "## A\nx\n## B\ny"
    out = apply_changes(
        body,
        edits=[{"old": "INS-HEAD", "new": "ih"}, {"old": "INS-LINE", "new": "il"}, {"old": "y", "new": "Y"}],
        inserts=[
            {"text": "INS-HEAD", "after_heading": "A"},
            {"text": "INS-LINE", "after_line": 2},
            {"text": "END", "at": "end"},
        ],
    )
    # line insert (against original: after "x"), then heading insert at end of section A, then end, then edits
    assert out == "## A\nx\nil\nih\n\n## B\nY\nEND"


def test_edit_failure_leaves_error_even_after_inserts():
    e = err("a", edits=[{"old": "nope", "new": "x"}], inserts=ins(text="b", at="end"))
    assert e.code == EDIT_MISMATCH


@pytest.mark.parametrize(
    "inserts",
    [
        [{"text": "x"}],
        [{"text": "x", "after_line": 1, "at": "end"}],
        [{"text": "x", "after_line": 1, "after_heading": "A"}],
        [{"after_line": 1}],
        [{"text": 5, "after_line": 1}],
        [{"text": "x", "after_line": "1"}],
        [{"text": "x", "after_line": True}],
        [{"text": "x", "at": "start"}],
        [{"text": "x", "after_heading": ""}],
        [{"text": "x", "after_heading": "::"}],
        [{"text": "x", "at": "end", "bogus": 1}],
        ["nope"],
        {"text": "x", "at": "end"},
    ],
)
def test_insert_shape_validation(inserts):
    assert err("a\nb", inserts=inserts).code == VALIDATION


@pytest.mark.parametrize(
    "edits",
    [
        [{"old": "a"}],
        [{"new": "a"}],
        [{"old": "a", "new": 1}],
        [{"old": "a", "new": "b", "expected_replacements": "1"}],
        [{"old": "a", "new": "b", "expected_replacements": -1}],
        [{"old": "a", "new": "b", "extra": 1}],
        ["x"],
        {"old": "a", "new": "b"},
    ],
)
def test_edit_shape_validation(edits):
    assert err("a", edits=edits).code == VALIDATION
