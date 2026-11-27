from __future__ import annotations

import os

import pytest

from kb_mcp.errors import KBError
from kb_mcp.docmodel import parse
from tests.conftest import mk


def write(kb, rel, text):
    p = kb.data_dir / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_inject_via_scan_all(kb):
    write(kb, "projects/demo/notes/h1.md", "# From heading\n\nbody text\n")
    write(kb, "projects/demo/notes/stem-only.md", "no heading here\n")
    write(kb, "projects/demo/notes/keep.md", "---\ntitle: Kept\ncustom: 1\n---\n\nhello\n")
    stats = kb.scan_all()
    assert stats["injected"] == 3 and stats["indexed"] == 3
    titles = {i["title"] for i in kb.list_docs(project="demo")["items"]}
    assert titles == {"From heading", "stem-only", "Kept"}
    meta = parse((kb.data_dir / "projects/demo/notes/keep.md").read_text()).meta
    assert meta["id"] and meta["custom"] == 1 and meta["title"] == "Kept" and meta["summary"] == ""
    assert kb.scan_all() == {"indexed": 0, "removed": 0, "injected": 0, "invalid": 0}


def test_inject_via_handle_changes(kb):
    p = write(kb, "projects/demo/plans/new.md", "# Hand plan\n\nx\n")
    kb.handle_changes([p])
    items = kb.list_docs(project="demo")["items"]
    assert items[0]["title"] == "Hand plan" and items[0]["type"] == "plan"
    assert "id:" in p.read_text()


def test_copied_file_gets_new_id(kb):
    r = mk(kb, "Orig", body="x")
    src = kb.data_dir / r["path"]
    dup = write(kb, "projects/demo/notes/copy.md", src.read_text())
    kb.handle_changes([dup])
    assert kb.list_docs(project="demo")["total"] == 2
    assert parse(dup.read_text()).meta["id"] != r["id"]
    assert kb.get(r["id"])["path"] == r["path"]


def test_invalid_yaml_housekeeping_and_recovery(kb):
    p = write(kb, "projects/demo/notes/bad.md", "---\ntitle: [unclosed\n---\n\nbody\n")
    stats = kb.scan_all()
    assert stats["invalid"] == 1 and kb.list_docs(project="demo")["total"] == 0
    ctx = kb.context("demo")
    assert "HOUSEKEEPING" in ctx and "projects/demo/notes/bad.md" in ctx
    assert kb.scan_all()["invalid"] == 1  # unchanged file stays invalid
    p.write_text("---\ntitle: Fixed\nsummary: ok\n---\n\nbody\n")
    kb.handle_changes([p])
    assert not kb.invalid and kb.list_docs(project="demo")["total"] == 1
    assert "invalid frontmatter" not in kb.context("demo")


def test_deleted_by_hand(kb):
    a, b = mk(kb, "Aaa one"), mk(kb, "Bbb two")
    (kb.data_dir / a["path"]).unlink()
    assert kb.scan_all()["removed"] == 1
    assert kb.list_docs(project="demo")["total"] == 1
    p = kb.data_dir / b["path"]
    p.unlink()
    kb.handle_changes([p])
    assert kb.list_docs(project="demo")["total"] == 0


def test_self_write_is_noop(kb):
    r = mk(kb, "Selfie")
    p = kb.data_dir / r["path"]
    before = (p.read_bytes(), os.stat(p).st_mtime_ns, kb.index.get(r["id"]))
    assert kb._sync_file(p) == "unchanged"
    kb.handle_changes([p])
    assert (p.read_bytes(), os.stat(p).st_mtime_ns, kb.index.get(r["id"])) == before
    u = kb.update(r["id"], r["version"], meta={"pinned": True})
    assert kb._sync_file(p) == "unchanged" and kb.index.get(r["id"])["version"] == u["version"]


def test_hand_edit_resync(kb):
    r = mk(kb, "Editme", body="old")
    p = kb.data_dir / r["path"]
    p.write_text(p.read_text().replace("old", "brandnewword"))
    kb.handle_changes([p])
    assert kb.search("brandnewword")["hits"][0]["id"] == r["id"]


def test_projects_yaml_hand_edit(kb):
    (kb.data_dir / "projects.yaml").write_text("demo: {description: Demo project}\nhand:\n  description: Hand made\n")
    kb.handle_changes([kb.data_dir / "projects.yaml"])
    assert kb.projects.exists("hand")
    assert "hand" in {p["slug"] for p in kb.list_projects()["projects"]}


def test_implicit_project_folder(kb):
    write(kb, "projects/implicit/notes/n.md", "# N\n")
    kb.scan_all()
    assert kb.projects.exists("implicit")
    r = mk(kb, "In implicit", project="implicit")
    assert r["path"].startswith("projects/implicit/notes/")
    entry = [p for p in kb.list_projects()["projects"] if p["slug"] == "implicit"][0]
    assert entry["registered"] is False and entry["docs"]["total"] == 2


def test_ignored_paths(kb):
    for rel in ("README.md", "projects/demo/unknown-folder/x.md", "projects/demo/notes/.hidden.md", "other/x.md"):
        write(kb, rel, "# x\n")
    assert kb.scan_all()["indexed"] == 0
    kb.handle_changes([kb.data_dir / "README.md", "/nonexistent/elsewhere.md"])


def test_folder_moved_by_hand(kb):
    r = mk(kb, "Folder doc")
    os.replace(kb.data_dir / "projects/demo", kb.data_dir / "projects/renamed-by-hand")
    kb.handle_changes([kb.data_dir / "projects/demo"])
    got = kb.get(r["id"])
    assert got["path"].startswith("projects/renamed-by-hand/") and got["meta"]["project"] == "renamed-by-hand"


def test_reindex(kb):
    r = mk(kb, "Reidx")
    kb.index.clear()
    assert kb.list_docs(project="demo")["total"] == 0
    assert kb.reindex()["indexed"] == 1
    assert kb.get(r["id"])["version"] == r["version"]


def test_project_rename(kb):
    r = mk(kb, "Moves along", summary="rename zebrafish content", body="zebrafish")
    t = mk(kb, "Trashed one", confirm_new=True)
    d = kb.delete(t["id"], t["version"])
    out = kb.update_project("demo", rename_to="renamed", description="New desc")
    assert out["slug"] == "renamed" and out["renamed_from"] == "demo" and out["description"] == "New desc"
    assert not (kb.data_dir / "projects/demo").exists()
    got = kb.get(r["id"])
    assert got["path"].startswith("projects/renamed/") and got["meta"]["project"] == "renamed"
    assert kb.search("zebrafish", project="renamed")["hits"][0]["id"] == r["id"]
    trashed = kb.list_docs(project="renamed", deleted=True)["items"]
    assert trashed[0]["id"] == t["id"] and "projects/renamed/" in trashed[0]["path"]
    assert kb.restore(t["id"])["path"].startswith("projects/renamed/")
    with pytest.raises(KBError) as e:
        kb.update_project("nope", rename_to="x")
    assert e.value.code == "PROJECT_UNKNOWN"
    kb.create_project("taken", "t")
    with pytest.raises(KBError) as e:
        kb.update_project("renamed", rename_to="taken")
    assert e.value.code == "VALIDATION"


def test_resolve_hints_and_list_projects(kb):
    unknown = kb.resolve_project(git_remote="git@github.com:acme/zzz.git")
    assert unknown["status"] == "unknown" and "kb_project_create" in unknown["hint"]
    assert kb.resolve_project(project="demo")["status"] == "matched"
    kb.create_project("a", "A", dir="/work/x")
    kb.create_project("b", "B", dir="/work/x")
    amb = kb.resolve_project(dir="/work/x")
    assert amb["status"] == "ambiguous" and "add_match" in amb["hint"]
    mk(kb, "One")
    mk(kb, "Two thing", type="knowledge", project="global")
    lp = kb.list_projects()
    demo = [p for p in lp["projects"] if p["slug"] == "demo"][0]
    assert demo["docs"] == {"total": 1, "by_type": {"note": 1}} and demo["registered"]
    assert lp["global"]["docs"]["total"] == 1


def _copy_with_mtime(kb, r, rel, mtime):
    src = kb.data_dir / r["path"]
    dup = write(kb, rel, src.read_text())
    os.utime(dup, (mtime, mtime))
    return dup


def _set_mtime(path, mtime):
    os.utime(path, (mtime, mtime))


@pytest.mark.parametrize("copy_first", [True, False])
def test_full_reindex_original_keeps_id(kb, copy_first):
    r = mk(kb, "Orig", body="x")
    orig = kb.data_dir / r["path"]
    base = orig.stat().st_mtime
    # "a-" sorts before the dated original filename; "z-" after it
    rel = "projects/demo/notes/" + ("0000-copy.md" if copy_first else "zzzz-copy.md")
    dup = _copy_with_mtime(kb, r, rel, base + 100)
    kb.reindex()
    assert parse(orig.read_text()).meta["id"] == r["id"]
    new_id = parse(dup.read_text()).meta["id"]
    assert new_id != r["id"]
    assert kb.get(r["id"])["path"] == r["path"] and kb.get(new_id)["path"] == rel
    assert kb.reindex()["indexed"] == 2  # stable on a second rebuild
    assert parse(dup.read_text()).meta["id"] == new_id and kb.get(r["id"])["path"] == r["path"]


def test_sync_of_older_file_rewrites_newer_copy(kb):
    r = mk(kb, "Orig", body="x")
    orig = kb.data_dir / r["path"]
    base = orig.stat().st_mtime
    dup = _copy_with_mtime(kb, r, "projects/demo/notes/0000-copy.md", base + 100)
    kb.reindex()
    # Index the copy under the original id by hand-reverting it, then touch the (older) original.
    _set_mtime(orig, base - 50)
    kb.handle_changes([orig])
    assert parse(orig.read_text()).meta["id"] == r["id"]
    assert parse(dup.read_text()).meta["id"] != r["id"]
    assert kb.get(r["id"])["path"] == r["path"]
    # watcher echo of the rewritten copy is a no-op
    before = dup.read_bytes()
    kb.handle_changes([dup, orig])
    assert dup.read_bytes() == before and kb.list_docs(project="demo")["total"] == 2


def test_watcher_older_copy_keeps_id_newer_original_rewritten(kb):
    r = mk(kb, "Orig", body="x")
    orig = kb.data_dir / r["path"]
    base = orig.stat().st_mtime
    dup = _copy_with_mtime(kb, r, "projects/demo/notes/copy.md", base - 500)  # copy is OLDER
    kb.handle_changes([dup])
    assert parse(dup.read_text()).meta["id"] == r["id"]
    assert parse(orig.read_text()).meta["id"] != r["id"]
    assert kb.get(r["id"])["path"] == "projects/demo/notes/copy.md"
    assert kb.list_docs(project="demo")["total"] == 2


def test_hand_edit_bumps_indexed_updated_only(kb):
    a = mk(kb, "Old one", body="x")
    b = mk(kb, "Hand edited", body="y")
    pa, pb = kb.data_dir / a["path"], kb.data_dir / b["path"]
    # make both files claim an old `updated`
    for p in (pa, pb):
        meta = parse(p.read_text())
        text = p.read_text().replace(meta.meta["updated"], "2020-01-01T00:00:00Z")
        p.write_text(text)
    _set_mtime(pa, 1577836800)  # 2020-01-01: consistent with frontmatter
    pb.write_text(pb.read_text() + "\nedited\n")
    _set_mtime(pb, 1577836800 + 3600)  # edited an hour later
    before = pb.read_bytes()
    kb.handle_changes([pa, pb])
    assert pb.read_bytes() == before
    items = kb.list_docs(project="demo", sort="updated")["items"]
    assert items[0]["title"] == "Hand edited" and items[0]["updated"] == "2020-01-01T01:00:00Z"
    assert items[1]["updated"] == "2020-01-01T00:00:00Z"
    assert "Hand edited" in kb.context("demo").split("RECENT")[1].splitlines()[1]
    assert kb.get(b["id"])["meta"]["updated"] == "2020-01-01T00:00:00Z"  # kb_get: file's own frontmatter
    # small drift (< 60 s) is ignored
    _set_mtime(pa, 1577836800 + 30)
    kb.handle_changes([pa])
    assert kb.index.get(a["id"])["updated"] == "2020-01-01T00:00:00Z"


def test_context_header_singular(kb):
    mk(kb, "Only", body="x")
    assert "· 1 doc " in kb.context("demo") or "· 1 doc\n" in kb.context("demo")
