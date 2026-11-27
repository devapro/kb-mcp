"""scripts/selftest.py passes against an in-process server and cleans up after itself."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from tests.test_server import TOKEN, make_settings, serve

_SPEC = importlib.util.spec_from_file_location("kb_selftest", Path(__file__).parent.parent / "scripts" / "selftest.py")
selftest = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(selftest)


async def test_selftest_passes_and_cleans_up(tmp_path):
    lines: list[str] = []
    with serve(make_settings(tmp_path)) as s:
        results = await selftest.run(s.url, TOKEN, "selftest-box", out=lines.append)
        data_dir = Path(s.settings.data_dir)
    failed = [what for ok, what in results if not ok]
    assert not failed, "\n".join(lines)
    assert len(results) == 17
    assert list((data_dir / "global").rglob("*.md")) == []  # nothing left live
    assert len(list((data_dir / ".trash").rglob("*.md"))) == 5  # all created docs are in the trash


def test_normalize_url():
    assert selftest.normalize_url("http://h:8765") == "http://h:8765/mcp"
    assert selftest.normalize_url("http://h:8765/mcp/") == "http://h:8765/mcp"


def test_unreachable_server_exit_code(capsys):
    assert selftest.main(["http://127.0.0.1:9"]) == 2
    assert "cannot talk to" in capsys.readouterr().err
