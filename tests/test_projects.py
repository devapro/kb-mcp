from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest
import yaml

from kb_mcp.errors import PROJECT_UNKNOWN, VALIDATION, KBError
from kb_mcp.projects import (
    GLOBAL,
    ProjectRegistry,
    is_valid_slug,
    normalize_dir,
    normalize_remote,
)


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    return d


@pytest.fixture
def reg(data_dir: Path) -> ProjectRegistry:
    return ProjectRegistry(data_dir)


def write_yaml(reg: ProjectRegistry, obj) -> None:
    reg.path.write_text(yaml.safe_dump(obj, sort_keys=False), encoding="utf-8")
    st = reg.path.stat()
    os.utime(reg.path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))


# ---------------------------------------------------------------- normalize

@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://github.com/acme/billing-api.git", "github.com/acme/billing-api"),
        ("http://example.com:8080/acme/repo", "example.com/acme/repo"),
        ("ssh://git@host:22/a/b", "host/a/b"),
        ("git@github.com:acme/billing-api.git", "github.com/acme/billing-api"),
        ("host.io:acme/repo", "host.io/acme/repo"),
        ("https://user:pw@GitHub.com:443/Acme/Billing-API.git/", "github.com/Acme/Billing-API"),
        ("git://github.com/acme/x.git", "github.com/acme/x"),
        ("https://github.com/acme/x/", "github.com/acme/x"),
        ("GITHUB.COM/Acme/X", "github.com/Acme/X"),
    ],
)
def test_normalize_remote(url, expected):
    assert normalize_remote(url) == expected


def test_normalize_dir():
    assert normalize_dir("/a/b/") == "/a/b"
    assert normalize_dir("/a/./b/../c") == "/a/c"
    assert normalize_dir("/") == "/"
    assert normalize_dir("~/x") == os.path.expanduser("~/x")


def test_slug_validation():
    assert is_valid_slug("billing-api")
    assert is_valid_slug("a.b_c-1")
    assert not is_valid_slug("global")
    assert not is_valid_slug("-a")
    assert not is_valid_slug("A")
    assert not is_valid_slug("a b")
    assert not is_valid_slug("")


# ---------------------------------------------------------------- resolve

def test_explicit_project(reg: ProjectRegistry):
    reg.create("billing", "Billing")
    r = reg.resolve(project="billing")
    assert r["status"] == "matched" and r["project"] == "billing" and r["matched_by"] == "explicit"
    assert reg.resolve(project=GLOBAL)["status"] == "matched"


def test_explicit_unknown(reg: ProjectRegistry):
    reg.create("billing", "Billing")
    r = reg.resolve(project="biling")
    assert r["status"] == "unknown" and r["project"] is None
    assert r["suggested_slug"] == "biling"
    assert [c["slug"] for c in r["candidates"]] == ["billing"]
    assert reg.resolve(project="Bad Slug")["suggested_slug"] is None


def test_git_remote_match(reg: ProjectRegistry):
    reg.create("billing", "Billing", git_remote="https://github.com/acme/billing.git")
    r = reg.resolve(git_remote="git@GitHub.com:acme/Billing.git")
    assert r["status"] == "matched" and r["project"] == "billing" and r["matched_by"] == "git_remote"
    assert r["dir_added"] is None
    assert reg.resolve(git_remote="github.com/acme/other")["status"] == "unknown"


def test_monorepo_subpath_longest(reg: ProjectRegistry):
    reg.create("mono", "Fallback", git_remote="github.com/acme/mono")
    reg.create("web", "Web", git_remote="github.com/acme/mono", subpath="apps/web")
    reg.create("api", "Api", git_remote="github.com/acme/mono", subpath="apps/api")
    rem = "github.com/acme/mono"
    assert reg.resolve(git_remote=rem, subpath="apps/web")["project"] == "web"
    assert reg.resolve(git_remote=rem, subpath="apps/web/src/x")["project"] == "web"
    assert reg.resolve(git_remote=rem, subpath="apps/api/")["project"] == "api"
    assert reg.resolve(git_remote=rem, subpath="apps/webby")["project"] == "mono"
    assert reg.resolve(git_remote=rem)["project"] == "mono"
    assert reg.resolve(git_remote=rem, subpath="libs/x")["project"] == "mono"


def test_dirs_longest_prefix_nested(reg: ProjectRegistry):
    reg.create("outer", "Outer", dir="/home/me/work")
    reg.create("inner", "Inner", dir="/home/me/work/billing")
    assert reg.resolve(dir="/home/me/work/billing/src")["project"] == "inner"
    assert reg.resolve(dir="/home/me/work/billing")["matched_by"] == "dirs"
    assert reg.resolve(dir="/home/me/work/other")["project"] == "outer"
    assert reg.resolve(dir="/home/me/work/billing/")["project"] == "inner"


def test_dirs_partial_component_not_matched(reg: ProjectRegistry):
    reg.create("billing", "Billing", dir="/home/me/work/billing")
    assert reg.resolve(dir="/home/me/work/billing-old")["status"] == "unknown"
    assert reg.resolve(dir="/home/me/work")["status"] == "unknown"


def test_dirs_with_subpath(reg: ProjectRegistry):
    reg.create("a", "A", dir="/w/mono/apps/web")
    assert reg.resolve(dir="/w/mono", subpath="apps/web")["project"] == "a"


def test_remote_beats_dirs(reg: ProjectRegistry):
    reg.create("by-dir", "D", dir="/w/x")
    reg.create("by-remote", "R", git_remote="github.com/a/x")
    r = reg.resolve(git_remote="github.com/a/x", dir="/w/x")
    assert r["project"] == "by-remote"


def test_extra_key_matchers(reg: ProjectRegistry):
    reg.create("p", "P")
    reg.update("p", add_match={"git_remote": "github.com/a/x", "team": "blue"})
    reg.update("p", add_match={"host": "laptop"})
    assert reg.resolve(git_remote="github.com/a/x", extra={"team": "blue"})["project"] == "p"
    assert reg.resolve(git_remote="github.com/a/x", extra={"team": "red"})["status"] == "unknown"
    assert reg.resolve(git_remote="github.com/a/x")["status"] == "unknown"
    r = reg.resolve(extra={"host": "laptop"})
    assert r["project"] == "p" and r["matched_by"] == "extra"
    assert reg.resolve(extra={"host": "other"})["status"] == "unknown"
    assert reg.resolve()["status"] == "unknown"


def test_ambiguity(reg: ProjectRegistry):
    reg.create("a", "A", git_remote="github.com/x/y")
    reg.create("b", "B", git_remote="https://github.com/x/y.git")
    r = reg.resolve(git_remote="github.com/x/y")
    assert r["status"] == "ambiguous" and r["project"] is None
    assert {c["slug"] for c in r["candidates"]} == {"a", "b"}
    assert all(c["reason"] for c in r["candidates"])


def test_same_project_two_matchers_not_ambiguous(reg: ProjectRegistry):
    reg.create("a", "A", git_remote="github.com/x/y", dir="/w/y")
    r = reg.resolve(git_remote="github.com/x/y", dir="/w/y")
    assert r["project"] == "a"


def test_unknown_suggested_slug(reg: ProjectRegistry):
    r = reg.resolve(git_remote="git@github.com:acme/Billing_API.git")
    assert r["status"] == "unknown"
    assert r["suggested_slug"] == "billing_api"
    assert is_valid_slug(r["suggested_slug"])
    assert reg.resolve(dir="/home/me/My Project")["suggested_slug"] == "my-project"
    # remote wins over subpath/dir; subpath is used only without a remote
    assert reg.resolve(git_remote="github.com/a/mono", subpath="apps/web")["suggested_slug"] == "mono"
    assert reg.resolve(subpath="apps/web")["suggested_slug"] == "web"


def test_suggested_slug_collision(reg: ProjectRegistry):
    reg.create("billing", "Other billing", git_remote="github.com/other/billing")
    r = reg.resolve(git_remote="github.com/acme/billing")
    assert r["suggested_slug"] == "acme-billing"
    reg.create("acme-billing", "x")
    assert reg.resolve(git_remote="github.com/acme/billing")["suggested_slug"] == "acme-billing-2"
    # global is never suggested
    assert reg.resolve(dir="/x/global")["suggested_slug"] != GLOBAL


def test_unknown_candidates(reg: ProjectRegistry):
    reg.create("mono-web", "Web", git_remote="github.com/acme/mono", subpath="apps/web")
    reg.create("billing-api", "Payments")
    reg.create("zzz", "unrelated")
    r = reg.resolve(git_remote="github.com/acme/mono", subpath="apps/api")
    assert r["status"] == "unknown"
    assert r["candidates"][0]["slug"] == "mono-web"
    assert "remote" in r["candidates"][0]["reason"]
    r = reg.resolve(dir="/x/billing-apis")
    slugs = [c["slug"] for c in r["candidates"]]
    assert "billing-api" in slugs and "zzz" not in slugs
    for i in range(8):
        reg.create(f"proj-{i}", f"p{i}")
    assert len(reg.resolve(dir="/x/proj-x")["candidates"]) <= 5


def test_dir_added_on_remote_match(reg: ProjectRegistry):
    reg.create("billing", "B", git_remote="github.com/acme/billing")
    r = reg.resolve(git_remote="github.com/acme/billing", dir="/home/me/billing/")
    assert r["dir_added"] == "/home/me/billing"
    again = reg.resolve(git_remote="github.com/acme/billing", dir="/home/me/billing")
    assert again["dir_added"] is None
    assert reg.get("billing")["match"] == [
        {"git_remote": "github.com/acme/billing"},
        {"dirs": ["/home/me/billing"]},
    ]
    # second location merges into the same dirs matcher
    reg.resolve(git_remote="github.com/acme/billing", dir="/other")
    assert reg.get("billing")["match"][1] == {"dirs": ["/home/me/billing", "/other"]}
    # persisted
    on_disk = yaml.safe_load(reg.path.read_text())
    assert on_disk["billing"]["match"][1]["dirs"] == ["/home/me/billing", "/other"]
    assert ProjectRegistry(reg.data_dir).resolve(dir="/other")["project"] == "billing"


def test_dir_added_uses_matcher_subpath(reg: ProjectRegistry):
    reg.create("web", "W", git_remote="github.com/a/mono", subpath="apps/web")
    r = reg.resolve(git_remote="github.com/a/mono", dir="/w/mono", subpath="apps/web/src")
    assert r["dir_added"] == "/w/mono/apps/web"


# ---------------------------------------------------------------- create

def test_create(reg: ProjectRegistry, data_dir: Path):
    p = reg.create("billing", " Payments ", git_remote="git@github.com:acme/billing.git",
                   dir="/w/billing/", meta={"jira": "BILL"})
    assert p == {
        "slug": "billing",
        "description": "Payments",
        "match": [{"git_remote": "github.com/acme/billing"}, {"dirs": ["/w/billing"]}],
        "meta": {"jira": "BILL"},
        "registered": True,
    }
    assert (data_dir / "projects" / "billing").is_dir()
    assert reg.path.exists()


def test_create_subpath(reg: ProjectRegistry):
    p = reg.create("web", "Web", git_remote="github.com/a/m", subpath="/apps/web/")
    assert p["match"] == [{"git_remote": "github.com/a/m", "subpath": "apps/web"}]


@pytest.mark.parametrize("slug", ["global", "Bad", "-x", "a b", ""])
def test_create_invalid_slug(reg: ProjectRegistry, slug):
    with pytest.raises(KBError) as ei:
        reg.create(slug, "d")
    assert ei.value.code == VALIDATION


def test_create_duplicate_and_empty_description(reg: ProjectRegistry):
    reg.create("a", "A")
    with pytest.raises(KBError) as ei:
        reg.create("a", "again")
    assert ei.value.code == VALIDATION and "already exists" in ei.value.message
    with pytest.raises(KBError) as ei:
        reg.create("b", "  ")
    assert ei.value.code == VALIDATION
    with pytest.raises(KBError):
        reg.create("c", "d", subpath="x")


def test_create_registers_implicit(reg: ProjectRegistry, data_dir: Path):
    (data_dir / "projects" / "legacy").mkdir(parents=True)
    assert reg.get("legacy")["registered"] is False
    p = reg.create("legacy", "Legacy stuff", dir="/l")
    assert p["registered"] is True


# ---------------------------------------------------------------- update

def test_update_description_and_meta(reg: ProjectRegistry):
    reg.create("a", "A", meta={"x": 1, "y": 2})
    p = reg.update("a", description="New", meta={"y": None, "z": [1]})
    assert p["description"] == "New"
    assert p["meta"] == {"x": 1, "z": [1]}
    with pytest.raises(KBError) as ei:
        reg.update("a", description="")
    assert ei.value.code == VALIDATION


def test_update_add_match_dir_shorthand_merge(reg: ProjectRegistry):
    reg.create("a", "A", dir="/one")
    reg.update("a", add_match={"dir": "/two/"})
    reg.update("a", add_match={"dirs": ["/one", "/three"]})
    p = reg.update("a", add_match={"git_remote": "https://GitHub.com/x/y.git", "subpath": "s"})
    assert p["match"] == [
        {"dirs": ["/one", "/two", "/three"]},
        {"git_remote": "github.com/x/y", "subpath": "s"},
    ]
    # idempotent
    p = reg.update("a", add_match={"git_remote": "github.com/x/y", "subpath": "s"})
    assert len(p["match"]) == 2


def test_update_add_match_creates_dirs_matcher(reg: ProjectRegistry):
    reg.create("a", "A", git_remote="github.com/x/y")
    p = reg.update("a", add_match={"dir": "/d"})
    assert p["match"][-1] == {"dirs": ["/d"]}


def test_update_remove_match(reg: ProjectRegistry):
    reg.create("a", "A", git_remote="github.com/x/y", dir="/one")
    reg.update("a", add_match={"dirs": ["/two"]})
    p = reg.update("a", remove_match={"dir": "/one"})
    assert p["match"][1] == {"dirs": ["/two"]}
    p = reg.update("a", remove_match={"dirs": ["/two"]})
    assert p["match"] == [{"git_remote": "github.com/x/y"}]
    p = reg.update("a", remove_match={"git_remote": "https://github.com/X/y.git"})
    assert p["match"] == []


def test_update_remove_absent(reg: ProjectRegistry):
    reg.create("a", "A", dir="/one")
    for bad in ({"dir": "/nope"}, {"git_remote": "github.com/n/n"}):
        with pytest.raises(KBError) as ei:
            reg.update("a", remove_match=bad)
        assert ei.value.code == VALIDATION
    with pytest.raises(KBError) as ei:
        reg.update("a", add_match={"dirs": []})
    assert ei.value.code == VALIDATION


def test_update_unknown(reg: ProjectRegistry):
    for slug in ("nope", GLOBAL):
        with pytest.raises(KBError) as ei:
            reg.update(slug, description="x")
        assert ei.value.code == PROJECT_UNKNOWN


def test_update_registers_implicit(reg: ProjectRegistry, data_dir: Path):
    (data_dir / "projects" / "imp").mkdir(parents=True)
    p = reg.update("imp", description="Now registered")
    assert p["registered"] is True and p["description"] == "Now registered"
    assert "imp" in yaml.safe_load(reg.path.read_text())


# ---------------------------------------------------------------- implicit / rename

def test_implicit_projects(reg: ProjectRegistry, data_dir: Path):
    (data_dir / "projects" / "beta").mkdir(parents=True)
    (data_dir / "projects" / "alpha").mkdir()
    reg.create("gamma", "G")
    assert reg.slugs() == ["alpha", "beta", "gamma"]
    assert reg.exists("alpha") and reg.exists(GLOBAL) and not reg.exists("zzz")
    assert reg.get("alpha") == {"slug": "alpha", "description": "", "match": [], "meta": {}, "registered": False}
    assert reg.get("zzz") is None
    assert [p["slug"] for p in reg.all()] == ["alpha", "beta", "gamma"]
    assert reg.resolve(project="beta")["matched_by"] == "explicit"


def test_rename(reg: ProjectRegistry):
    reg.create("a", "A", dir="/x")
    reg.create("b", "B")
    reg.rename("a", "c")
    assert reg.get("c")["match"] == [{"dirs": ["/x"]}]
    assert "a" not in yaml.safe_load(reg.path.read_text())
    assert list(yaml.safe_load(reg.path.read_text())) == ["c", "b"]
    for new in ("b", "global", "Bad!"):
        with pytest.raises(KBError) as ei:
            reg.rename("c", new)
        assert ei.value.code == VALIDATION
    with pytest.raises(KBError) as ei:
        reg.rename("nope", "d")
    assert ei.value.code == PROJECT_UNKNOWN


# ---------------------------------------------------------------- persistence

def test_reload_after_hand_edit(reg: ProjectRegistry):
    reg.create("a", "A")
    assert reg.reload_if_changed() is False
    write_yaml(reg, {"hand": {"description": "By hand", "match": [{"dirs": ["/h"]}]}})
    assert reg.reload_if_changed() is True
    assert reg.reload_if_changed() is False
    assert reg.resolve(dir="/h/sub")["project"] == "hand"
    assert reg.get("a")["registered"] is False  # folder remains, so implicit


def test_hand_edit_same_mtime_different_size(reg: ProjectRegistry):
    reg.create("a", "A")
    st = reg.path.stat()
    reg.path.write_text("a:\n  description: A much longer description now\n")
    os.utime(reg.path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert reg.reload_if_changed() is True
    assert reg.get("a")["description"].startswith("A much")


def test_invalid_yaml_keeps_previous(reg: ProjectRegistry, caplog):
    reg.create("a", "A", dir="/a")
    reg.path.write_text("a: [unclosed\n  : :\n")
    st = reg.path.stat()
    os.utime(reg.path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    with caplog.at_level(logging.WARNING):
        reg.reload_if_changed()
    assert "invalid" in caplog.text
    assert reg.get("a")["description"] == "A"
    assert reg.resolve(dir="/a")["project"] == "a"
    assert reg.reload_if_changed() is False
    # non-mapping top level also ignored
    write_yaml(reg, ["not", "a", "mapping"])
    reg.reload_if_changed()
    assert reg.get("a")["description"] == "A"


def test_invalid_yaml_on_first_load(data_dir: Path):
    (data_dir / "projects.yaml").write_text("{{{ nope")
    assert ProjectRegistry(data_dir).slugs() == []


def test_missing_and_empty_file(data_dir: Path):
    r = ProjectRegistry(data_dir)
    assert r.slugs() == []
    (data_dir / "projects.yaml").write_text("")
    r.load()
    assert r.slugs() == []


def test_save_roundtrip_unknown_keys(reg: ProjectRegistry, data_dir: Path):
    (data_dir / "projects.yaml").write_text(
        "billing:\n"
        "  description: Платежи\n"
        "  owner: alice\n"
        "  match:\n"
        "    - {git_remote: github.com/acme/billing, region: eu}\n"
        "    - dirs: [/w/billing]\n"
        "  meta: {jira: BILL}\n"
    )
    reg.load()
    reg.update("billing", meta={"tags": ["a"]})
    reg.update("billing", add_match={"dir": "/w/other"})
    text = reg.path.read_text()
    assert "Платежи" in text  # allow_unicode
    assert "{" not in text  # block style
    data = yaml.safe_load(text)
    assert data["billing"]["owner"] == "alice"
    assert data["billing"]["match"][0] == {"git_remote": "github.com/acme/billing", "region": "eu"}
    assert data["billing"]["match"][1]["dirs"] == ["/w/billing", "/w/other"]
    assert data["billing"]["meta"] == {"jira": "BILL", "tags": ["a"]}
    fresh = ProjectRegistry(data_dir)
    assert fresh.get("billing") == reg.get("billing")
    # extra key still honoured after the round trip
    assert fresh.resolve(git_remote="github.com/acme/billing", extra={"region": "eu"})["project"] == "billing"
    assert fresh.resolve(git_remote="github.com/acme/billing", extra={"region": "us"})["status"] == "unknown"


def test_get_returns_copies(reg: ProjectRegistry):
    reg.create("a", "A", dir="/x", meta={"k": [1]})
    g = reg.get("a")
    g["match"].clear()
    g["meta"]["k"].append(2)
    assert reg.get("a")["match"] == [{"dirs": ["/x"]}]
    assert reg.get("a")["meta"] == {"k": [1]}
