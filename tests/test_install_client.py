"""Tests for scripts/install-client.sh.

Every run uses a fresh temp HOME and PATH=<stub-bin>:/usr/bin:/bin with a
from-scratch environment, so no real agent config or CLI is ever touched.
"""

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "install-client.sh"
URL = "http://host.example:8765"
MCP = URL + "/mcp"
STUB = '#!/bin/bash\n{ printf "%s" "$(basename "$0")"; printf "\\t%s" "$@"; printf "\\n"; } >> "$HOME/stub.log"\nexit 0\n'


class Env:
    def __init__(self, tmp_path):
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.bin = tmp_path / "stubbin"
        self.bin.mkdir()
        self.skill = tmp_path / "skillsrc"
        (self.skill / "references").mkdir(parents=True)
        (self.skill / "SKILL.md").write_text("# fake skill\n")
        (self.skill / "references" / "r.md").write_text("ref\n")
        self.path = f"{self.bin}:/usr/bin:/bin"

    def stub(self, *names):
        for n in names:
            p = self.bin / n
            p.write_text(STUB)
            p.chmod(0o755)

    def run(self, *args, path=None, shell="bash", skill=True):
        env = {"HOME": str(self.home), "PATH": path or self.path, "LANG": "C.UTF-8"}
        args = list(args)
        if skill and "--skill-dir" not in args:
            args += ["--skill-dir", str(self.skill)]
        return subprocess.run(
            [shell, str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60
        )

    def log(self):
        f = self.home / "stub.log"
        if not f.exists():
            return []
        return [line.split("\t") for line in f.read_text().splitlines()]

    def calls(self, name):
        return [c for c in self.log() if c[0] == name]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def mode(p):
    return stat.S_IMODE(p.stat().st_mode)


def table_count(text):
    return text.count("[mcp_servers.kb]")


# ------------------------------------------------------------------ basics
def test_syntax_bash_n():
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
def test_shellcheck():
    assert subprocess.run(["shellcheck", str(SCRIPT)]).returncode == 0


def test_usage_error_no_args(env):
    r = env.run()
    assert r.returncode == 2
    assert "server-url" in r.stderr


def test_usage_error_bad_option_and_url(env):
    assert env.run("--bogus").returncode == 2
    assert env.run("ftp://x").returncode == 2
    assert env.run(URL, "--token-env", "bad-name").returncode == 2


def test_help(env):
    r = env.run("--help")
    assert r.returncode == 0 and "--token-env" in r.stdout


def test_no_agents_detected(env):
    r = env.run(URL, "tok")
    assert r.returncode == 0
    assert "No supported agent detected" in r.stdout
    assert not (env.home / ".claude").exists()
    assert not (env.home / ".agents").exists()


@pytest.mark.parametrize(
    "given",
    [URL, URL + "/", URL + "/mcp", URL + "/mcp/", URL + "//"],
)
def test_url_normalization(env, given):
    env.stub("claude")
    assert env.run(given, "tok").returncode == 0
    add = [c for c in env.calls("claude") if c[1] == "mcp" and c[2] == "add"][0]
    assert MCP in add and not any(a.endswith("//mcp") for a in add)


# ------------------------------------------------------------------ claude
def test_claude_remove_then_add(env):
    env.stub("claude")
    r = env.run(URL, "tok", "--machine", "mbox")
    assert r.returncode == 0, r.stdout + r.stderr
    calls = env.calls("claude")
    assert calls[0][1:] == ["mcp", "remove", "kb", "--scope", "user"]
    add = calls[1]
    assert add[1:9] == ["mcp", "add", "--transport", "http", "--scope", "user", "kb", MCP]
    assert add[9:] == [
        "--header", "Authorization: Bearer tok", "--header", "X-KB-Machine: mbox"
    ]


def test_claude_token_env(env):
    env.stub("claude")
    env.run(URL, "ignored", "--token-env", "KB_MCP_TOKEN", "--machine", "m")
    add = env.calls("claude")[1]
    assert "Authorization: Bearer ${KB_MCP_TOKEN}" in add
    assert "ignored" not in " ".join(add)


def test_no_token_mode(env):
    env.stub("claude", "gemini", "codex", "cursor-agent")
    r = env.run(URL, "--machine", "m")
    assert r.returncode == 0
    assert "Authorization" not in " ".join(" ".join(c) for c in env.log())
    assert "Authorization" not in (env.home / ".codex" / "config.toml").read_text()
    assert "Authorization" not in (env.home / ".cursor" / "mcp.json").read_text()


def test_machine_default_from_hostname(env):
    env.stub("claude")
    (env.bin / "hostname").write_text('#!/bin/bash\necho testhost\n')
    (env.bin / "hostname").chmod(0o755)
    env.run(URL, "tok")
    assert "X-KB-Machine: testhost" in env.calls("claude")[1]


# ------------------------------------------------------------------- codex
CODEX_ORIG = 'model = "gpt-x"\n\n[mcp_servers.other]\nurl = "http://o/mcp"\n'


def test_codex_append_keeps_other_content(env):
    env.stub("codex")
    cfg = env.home / ".codex" / "config.toml"
    cfg.parent.mkdir()
    cfg.write_text(CODEX_ORIG)
    r = env.run(URL, "tok", "--machine", "mbox")
    assert r.returncode == 0, r.stdout
    text = cfg.read_text()
    assert text.startswith(CODEX_ORIG)
    assert table_count(text) == 1
    assert f'url = "{MCP}"' in text
    assert (
        'http_headers = { "Authorization" = "Bearer tok", "X-KB-Machine" = "mbox" }' in text
    )
    assert mode(cfg) == 0o600
    assert (cfg.parent / "config.toml.kb-mcp.bak").read_text() == CODEX_ORIG
    assert env.calls("codex") == []  # never uses `codex mcp add`


def test_codex_rerun_idempotent(env):
    env.stub("codex")
    cfg = env.home / ".codex" / "config.toml"
    cfg.parent.mkdir()
    cfg.write_text(CODEX_ORIG)
    env.run(URL, "tok", "--machine", "m")
    first = cfg.read_text()
    env.run(URL, "tok", "--machine", "m")
    env.run(URL, "tok", "--machine", "m")
    assert cfg.read_text() == first
    assert table_count(first) == 1


def test_codex_replaces_old_table_and_subtables(env):
    cfg = env.home / ".codex" / "config.toml"
    cfg.parent.mkdir()
    cfg.write_text(
        'top = 1\n\n[mcp_servers.kb]\nurl = "http://old/mcp"\n\n'
        '[mcp_servers.kb.env]\nFOO = "bar"\n\n'
        '[mcp_servers.other]\nurl = "http://o/mcp"\n\n[mcp_servers.kbx]\nurl = "keep"\n'
    )
    assert env.run(URL, "tok", "--machine", "m").returncode == 0
    text = cfg.read_text()
    assert table_count(text) == 1
    assert "mcp_servers.kb.env" not in text and "FOO" not in text and "old" not in text
    assert 'top = 1' in text
    assert '[mcp_servers.other]\nurl = "http://o/mcp"\n' in text
    assert '[mcp_servers.kbx]\nurl = "keep"' in text


def test_codex_detected_by_dir_alone(env):
    (env.home / ".codex").mkdir()
    r = env.run(URL, "tok", "--machine", "m")
    assert r.returncode == 0
    assert "[mcp_servers.kb]" in (env.home / ".codex" / "config.toml").read_text()
    assert (env.home / ".agents" / "skills" / "kb" / "SKILL.md").exists()


def test_codex_created_when_missing_with_mode_600(env):
    env.stub("codex")
    assert env.run(URL, "tok", "--machine", "m").returncode == 0
    cfg = env.home / ".codex" / "config.toml"
    assert mode(cfg) == 0o600 and cfg.read_text().startswith("[mcp_servers.kb]")


def test_codex_token_env(env):
    env.stub("codex")
    env.run(URL, "--token-env", "MY_TOK", "--machine", "m")
    text = (env.home / ".codex" / "config.toml").read_text()
    assert 'bearer_token_env_var = "MY_TOK"' in text
    assert "Authorization" not in text and "Bearer" not in text
    assert '"X-KB-Machine" = "m"' in text


def test_codex_toml_escaping(env):
    env.stub("codex")
    env.run(URL, 'a"b\\c', "--machine", "m")
    text = (env.home / ".codex" / "config.toml").read_text()
    assert r'"Bearer a\"b\\c"' in text


# ------------------------------------------------------------------ cursor
def test_cursor_merge_preserves_other_servers(env):
    cfg = env.home / ".cursor" / "mcp.json"
    cfg.parent.mkdir()
    cfg.write_text(json.dumps({"mcpServers": {"other": {"url": "http://o"}}, "x": 1}))
    r = env.run(URL, "tok", "--machine", "mbox")
    assert r.returncode == 0, r.stdout
    data = json.loads(cfg.read_text())
    assert data["x"] == 1 and data["mcpServers"]["other"] == {"url": "http://o"}
    assert data["mcpServers"]["kb"] == {
        "url": MCP,
        "headers": {"Authorization": "Bearer tok", "X-KB-Machine": "mbox"},
    }
    assert mode(cfg) == 0o600
    assert (cfg.parent / "mcp.json.kb-mcp.bak").exists()
    env.run(URL, "tok", "--machine", "mbox")
    assert json.loads(cfg.read_text()) == data


def test_cursor_created_when_missing_via_cli_stub(env):
    env.stub("cursor-agent")
    assert env.run(URL, "tok", "--machine", "m").returncode == 0
    data = json.loads((env.home / ".cursor" / "mcp.json").read_text())
    assert list(data["mcpServers"]) == ["kb"]


def test_cursor_token_env(env):
    (env.home / ".cursor").mkdir()
    env.run(URL, "--token-env", "KB_MCP_TOKEN", "--machine", "m")
    data = json.loads((env.home / ".cursor" / "mcp.json").read_text())
    assert data["mcpServers"]["kb"]["headers"]["Authorization"] == "Bearer ${env:KB_MCP_TOKEN}"


def test_cursor_invalid_json_fails_and_is_untouched(env):
    cfg = env.home / ".cursor" / "mcp.json"
    cfg.parent.mkdir()
    cfg.write_text("{ not json")
    r = env.run(URL, "tok")
    assert r.returncode == 1  # the only detected client failed
    assert cfg.read_text() == "{ not json"


# ------------------------------------------------------------------ gemini
def test_gemini_cli_argv(env):
    env.stub("gemini")
    r = env.run(URL, "tok", "--machine", "mbox")
    assert r.returncode == 0
    calls = env.calls("gemini")
    assert calls[0][1:] == ["mcp", "remove", "--scope", "user", "kb"]
    assert calls[1][1:] == [
        "mcp", "add", "--scope", "user", "--transport", "http", "kb", MCP,
        "-H", "Authorization: Bearer tok", "-H", "X-KB-Machine: mbox",
    ]


def test_gemini_token_env_edits_json(env):
    env.stub("gemini")
    cfg = env.home / ".gemini" / "settings.json"
    cfg.parent.mkdir()
    cfg.write_text(json.dumps({"theme": "x", "mcpServers": {"o": {"httpUrl": "h"}}}))
    r = env.run(URL, "--token-env", "KB_MCP_TOKEN", "--machine", "m")
    assert r.returncode == 0
    assert env.calls("gemini") == []
    data = json.loads(cfg.read_text())
    assert data["theme"] == "x" and "o" in data["mcpServers"]
    assert data["mcpServers"]["kb"] == {
        "httpUrl": MCP,
        "headers": {"Authorization": "Bearer ${KB_MCP_TOKEN}", "X-KB-Machine": "m"},
    }
    assert mode(cfg) == 0o600


def test_gemini_token_env_jsonc_prints_manual(env):
    cfg = env.home / ".gemini" / "settings.json"
    cfg.parent.mkdir()
    cfg.write_text('{\n // comment\n "theme": "x"\n}\n')
    r = env.run(URL, "--token-env", "KB_MCP_TOKEN", "--machine", "m")
    assert r.returncode == 0
    assert "by hand" in r.stdout and "${KB_MCP_TOKEN}" in r.stdout
    assert cfg.read_text() == '{\n // comment\n "theme": "x"\n}\n'


# ------------------------------------------------------------------ skills
def test_skill_copied_to_both_locations_and_replaced(env):
    env.stub("claude", "codex")
    stale = env.home / ".claude" / "skills" / "kb" / "stale.md"
    stale.parent.mkdir(parents=True)
    stale.write_text("old")
    (stale.parent / ".kb-mcp-installed").write_text("")
    other = env.home / ".claude" / "skills" / "other" / "keep"
    other.parent.mkdir()
    other.write_text("x")
    assert env.run(URL, "tok").returncode == 0
    for base in (".claude", ".agents"):
        d = env.home / base / "skills" / "kb"
        assert (d / "SKILL.md").read_text() == "# fake skill\n"
        assert (d / "references" / "r.md").exists()
        assert (d / ".kb-mcp-installed").is_file()
    assert not stale.exists()
    assert other.exists()


def _foreign_skill(env):
    d = env.home / ".claude" / "skills" / "kb"
    d.mkdir(parents=True)
    (d / "mine.md").write_text("precious")
    return d


def test_foreign_skill_dir_preserved_without_force(env):
    env.stub("claude")
    d = _foreign_skill(env)
    r = env.run(URL, "tok")
    assert r.returncode == 0 and "WARNING" in r.stdout and "--force" in r.stdout
    assert (d / "mine.md").read_text() == "precious" and not (d / "SKILL.md").exists()
    r = env.run("--uninstall")
    assert r.returncode == 0 and "WARNING" in r.stdout
    assert (d / "mine.md").read_text() == "precious"


def test_foreign_skill_dir_replaced_and_removed_with_force(env):
    env.stub("claude")
    d = _foreign_skill(env)
    assert env.run(URL, "tok", "--force").returncode == 0
    assert not (d / "mine.md").exists() and (d / "SKILL.md").exists() and (d / ".kb-mcp-installed").exists()
    assert env.run("--uninstall").returncode == 0 and not d.exists()
    d = _foreign_skill(env)
    assert env.run("--uninstall", "--force").returncode == 0 and not d.exists()


def test_help_mentions_force(env):
    assert "--force" in env.run("--help").stdout


def test_skill_only_claude_when_only_claude(env):
    env.stub("claude")
    env.run(URL, "tok")
    assert (env.home / ".claude" / "skills" / "kb").is_dir()
    assert not (env.home / ".agents").exists()


def test_missing_skill_dir_is_not_fatal(env):
    env.stub("claude")
    r = env.run(URL, "tok", "--skill-dir", str(env.home / "nope"), skill=False)
    assert r.returncode == 0 and "skill source not found" in r.stdout


# --------------------------------------------------------------- uninstall
def test_uninstall_reverts_everything(env):
    env.stub("claude", "codex", "gemini")
    codex = env.home / ".codex" / "config.toml"
    codex.parent.mkdir()
    codex.write_text(CODEX_ORIG)
    cursor = env.home / ".cursor" / "mcp.json"
    cursor.parent.mkdir()
    cursor.write_text(json.dumps({"mcpServers": {"other": {"url": "u"}}}))
    assert env.run(URL, "tok", "--machine", "m").returncode == 0
    (env.home / "stub.log").unlink()

    r = env.run("--uninstall")
    assert r.returncode == 0, r.stdout
    assert env.calls("claude")[0][1:] == ["mcp", "remove", "kb", "--scope", "user"]
    assert env.calls("gemini")[0][1:] == ["mcp", "remove", "--scope", "user", "kb"]
    assert "mcp_servers.kb" not in codex.read_text()
    assert codex.read_text().startswith(CODEX_ORIG.rstrip("\n"))
    assert json.loads(cursor.read_text()) == {"mcpServers": {"other": {"url": "u"}}}
    assert not (env.home / ".claude" / "skills" / "kb").exists()
    assert not (env.home / ".agents" / "skills" / "kb").exists()


def test_uninstall_with_nothing_installed(env):
    env.stub("claude", "codex")
    r = env.run("--uninstall")
    assert r.returncode == 0
    assert not (env.home / ".codex" / "config.toml").exists()


# ---------------------------------------------------------------- failures
def test_all_detected_failed_exits_nonzero(env):
    p = env.bin / "claude"
    p.write_text("#!/bin/bash\nexit 1\n")
    p.chmod(0o755)
    r = env.run(URL, "tok")
    assert r.returncode == 1 and "FAILED" in r.stdout


def test_one_failure_does_not_stop_others(env):
    p = env.bin / "claude"
    p.write_text("#!/bin/bash\nexit 1\n")
    p.chmod(0o755)
    env.stub("codex")
    r = env.run(URL, "tok", "--machine", "m")
    assert r.returncode == 0
    assert "[mcp_servers.kb]" in (env.home / ".codex" / "config.toml").read_text()


def test_jq_missing_fails_cursor_only(env, tmp_path):
    mini = tmp_path / "minibin"
    mini.mkdir()
    for tool in ("awk", "cat", "chmod", "cp", "dirname", "hostname", "mkdir", "mktemp",
                 "mv", "rm", "sed", "basename", "bash", "env"):
        src = shutil.which(tool, path="/usr/bin:/bin")
        if src:
            (mini / tool).symlink_to(src)
    assert not (mini / "jq").exists()
    env.stub("codex")
    (env.home / ".cursor").mkdir()
    path = f"{env.bin}:{mini}"
    r = env.run(URL, "tok", "--machine", "m", path=path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "cursor: FAILED - jq is required" in r.stdout
    assert "[mcp_servers.kb]" in (env.home / ".codex" / "config.toml").read_text()


# ---------------------------------------------------------------- misc
def test_security_reminder(env):
    env.stub("claude")
    assert "SECURITY" in env.run("http://10.0.0.5:8765", "tok").stdout
    assert "SECURITY" not in env.run("http://127.0.0.1:8765", "tok").stdout
    assert "SECURITY" not in env.run("http://localhost:8765", "tok").stdout
    assert "SECURITY" not in env.run("https://kb.example.ts.net", "tok").stdout


def test_runs_under_bin_bash(env):
    if not os.path.exists("/bin/bash"):
        pytest.skip("no /bin/bash")
    env.stub("claude", "codex")
    r = env.run(URL, "tok", "--machine", "m", shell="/bin/bash")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (env.home / ".codex" / "config.toml").exists()
