from __future__ import annotations

import pytest

from kb_mcp.config import Settings
from kb_mcp.core import KB

PLAN_BODY = "## Goal\ng\n\n## Approach\na\n\n## Phases\np\n\n## Open questions\nq"
DECISION_BODY = None  # filled lazily from the template headings


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path / "data", index_path=tmp_path / "idx" / "index.sqlite")


@pytest.fixture
def kb(settings):
    k = KB(settings)
    k.create_project("demo", "Demo project")
    yield k
    k.close()


def body_for(kb: KB, type_name: str, extra: str = "") -> str:
    """A body satisfying the type's required headings."""
    td = kb.types[type_name]
    parts = [f"## {h}\ntext" for h in td.required_headings]
    return "\n\n".join(parts + ([extra] if extra else [])) or (extra or "text")


def mk(kb: KB, title="Some note", summary=None, type="note", project="demo", body=None, **kw):
    kw.setdefault("confirm_new", True)
    summary = summary or f"Unique summary for {title} xyzzy{abs(hash(title)) % 10000}"
    return kb.create(
        project=project, type=type, title=title, summary=summary,
        body=body if body is not None else body_for(kb, type), **kw,
    )
