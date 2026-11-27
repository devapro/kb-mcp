"""CLI tests (subprocess, so the real ~/.config/kb-mcp/.env is never read)."""

from __future__ import annotations

import filecmp
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kb_mcp import __version__
from kb_mcp.cli import main

ROOT = Path(__file__).resolve().parent.parent


def run(args, tmp_path, **env):
    full = {k: v for k, v in os.environ.items() if not k.startswith("KB_")}
    full.update(KB_ENV_FILE=str(tmp_path / "no-such.env"), **env)
    return subprocess.run(
        [sys.executable, "-m", "kb_mcp.cli", *args], capture_output=True, text=True, env=full, timeout=60
    )


def test_version(tmp_path):
    r = run(["--version"], tmp_path)
    assert r.returncode == 0 and __version__ in r.stdout


def test_build_skill_matches_checked_in(tmp_path):
    out = tmp_path / "skill"
    assert main(["build-skill", "--out", str(out)]) == 0
    ref = ROOT / "skill" / "kb"
    built = sorted(p.relative_to(out) for p in out.rglob("*") if p.is_file())
    expected = sorted(p.relative_to(ref) for p in ref.rglob("*") if p.is_file())
    assert built == expected and built
    for rel in built:
        assert filecmp.cmp(out / rel, ref / rel, shallow=False), rel


def test_reindex(tmp_path):
    data = tmp_path / "data"
    (data / "projects" / "demo" / "notes").mkdir(parents=True)
    (data / "projects" / "demo" / "notes" / "a.md").write_text("# A\n\nhello\n", encoding="utf-8")
    r = run(["reindex"], tmp_path, KB_DATA_DIR=str(data), KB_INDEX_PATH=str(tmp_path / "idx" / "i.sqlite"))
    assert r.returncode == 0, r.stderr
    stats = json.loads(r.stdout)
    assert stats["indexed"] == 1
    assert "rebuilds the index" in r.stderr
    assert (tmp_path / "idx" / "i.sqlite").exists()


def test_serve_config_error(tmp_path):
    r = run(
        ["serve"], tmp_path, KB_DATA_DIR=str(tmp_path / "data"), KB_HOST="0.0.0.0",
        KB_INDEX_PATH=str(tmp_path / "i.sqlite"),
    )
    assert r.returncode == 2
    assert r.stderr.startswith("kb-mcp: config error:") and "KB_TOKEN" in r.stderr


def test_serve_flag_overrides_env_before_validation(tmp_path):
    r = run(
        ["serve", "--host", "0.0.0.0"], tmp_path, KB_DATA_DIR=str(tmp_path / "data"),
        KB_INDEX_PATH=str(tmp_path / "i.sqlite"),
    )
    assert r.returncode == 2 and "KB_TOKEN" in r.stderr


def test_missing_data_dir(tmp_path):
    r = run(["serve"], tmp_path)
    assert r.returncode == 2 and "KB_DATA_DIR" in r.stderr


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs non-root POSIX permissions")
def test_serve_unwritable_data_dir(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    data.chmod(0o555)
    try:
        r = run(["serve"], tmp_path, KB_DATA_DIR=str(data), KB_INDEX_PATH=str(tmp_path / "idx" / "i.sqlite"))
    finally:
        data.chmod(0o755)
    assert r.returncode == 2
    assert "data dir not writable" in r.stderr and str(data) in r.stderr
    assert f"{os.getuid()}:{os.getgid()}" in r.stderr and "chown" in r.stderr and "PUID" in r.stderr
