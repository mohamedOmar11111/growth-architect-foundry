"""Slice H council fixes: hook (live manifest command), installer, telegram, web zip."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hooks" / "deny_env.py"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---- hook ------------------------------------------------------------------
def _run_hook(text):
    return subprocess.run([sys.executable, str(HOOK)], input=text, capture_output=True, text=True)


def _hook(value, tool="Read", key="file_path"):
    return _run_hook(json.dumps({"tool_name": tool, "tool_input": {key: value}}))


DENIED = [".ENV", "C:\\x\\.ENV", ".env ", ".env.", ".env::$DATA", "sub/../.env", "secrets.env", "prod.env",
          ".envrc", ".netrc", ".npmrc", "credentials.json", "client_secret_1.json", "token.json",
          "service-account-x.json", "k.pem", "k.key", "/home/u/.claude.json"]


@pytest.mark.parametrize("path", DENIED)
def test_hook_denies_variants(path):
    assert _hook(path).returncode == 2


@pytest.mark.parametrize("path", ["token_usage.json", "keys.md", "/ws/.env.example", "my.env.txt"])
def test_hook_allows_lookalikes(path):
    assert _hook(path).returncode == 0


def test_hook_reads_notebook_path_grep_and_glob():
    assert _hook(".env", "NotebookEdit", "notebook_path").returncode == 2
    assert _hook(".env", "Grep", "path").returncode == 2
    assert _hook("**/.env*", "Glob", "pattern").returncode == 2
    assert _hook("*.pem", "Grep", "glob").returncode == 2
    assert _hook("*.md", "Grep", "glob").returncode == 0
    assert _hook("**/*.py", "Glob", "pattern").returncode == 0
    assert _hook("src", "Grep", "path").returncode == 0  # directory greps allowed (see hooks/README.md)


def test_hook_resolves_symlink_to_env(tmp_path):
    target = tmp_path / ".env"
    target.write_text("X=1", encoding="utf-8")
    link = tmp_path / "innocent.txt"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert _hook(str(link)).returncode == 2


def test_hook_fails_closed_on_unparseable_payload_naming_a_secret():
    result = _run_hook('{"tool_input": {"file_path": ".env"')
    assert result.returncode == 2 and "blocked to be safe" in result.stderr
    assert _run_hook("garbage").returncode == 0 and _run_hook("").returncode == 0


def _manifest():
    entry = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]
    return entry["matcher"], entry["hooks"][0]["command"]


def test_manifest_matcher_and_no_or_chain():
    matcher, command = _manifest()
    assert set(matcher.split("|")) == {"Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "Grep", "Glob"}
    assert "||" not in command  # `a || b` re-runs b with stdin already drained -> fail-open


def _posix_shell():
    found = shutil.which("bash")  # skip the WSL launcher in System32; wants Git Bash / real bash
    return None if not found or "system32" in found.lower() else found


@pytest.mark.skipif(_posix_shell() is None, reason="needs a POSIX shell")
@pytest.mark.parametrize("path,code", [(".env", 2), (".env.local", 2), ("STRATEGY.md", 0)])
def test_exact_manifest_command_blocks_through_a_shell(path, code):
    _, command = _manifest()
    env = {**os.environ, "CLAUDE_PLUGIN_ROOT": ROOT.as_posix()}
    payload = json.dumps({"tool_name": "Read", "tool_input": {"file_path": path}})
    result = subprocess.run([_posix_shell(), "-c", command], input=payload, capture_output=True, text=True, env=env)
    assert result.returncode == code, result.stderr


def test_claude_web_zip_ships_the_hook(tmp_path):
    out = _load("build_claude_web_pack").build(tmp_path / "web")
    names = zipfile.ZipFile(out / "foundry-plugin.zip").namelist()
    assert "hooks/deny_env.py" in names and ".claude-plugin/plugin.json" in names
    assert not any("__pycache__" in n for n in names)


# ---- installer -------------------------------------------------------------
@pytest.fixture
def inst():
    return _load("install_agent")


def test_reversed_markers_refused_and_file_untouched(inst, tmp_path):
    path = tmp_path / "AGENTS.md"
    original = f"intro\n{inst.END}\nquoted\n{inst.BEGIN}\ntail\n"
    path.write_text(original, encoding="utf-8", newline="")
    for _ in range(2):
        with pytest.raises(SystemExit) as exc:
            inst.upsert_agents_md(tmp_path)
        assert exc.value.code == 2
    assert path.read_text(encoding="utf-8") == original


def test_upsert_idempotent_with_one_time_backup(inst, tmp_path):
    path = tmp_path / "AGENTS.md"
    path.write_text("mine\n", encoding="utf-8", newline="")
    inst.upsert_agents_md(tmp_path)
    first = path.read_text(encoding="utf-8")
    inst.upsert_agents_md(tmp_path)
    assert path.read_text(encoding="utf-8") == first and first.count(inst.BEGIN) == 1
    assert (tmp_path / "AGENTS.md.foundry-bak").read_text(encoding="utf-8") == "mine\n"


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows-only")
def test_junction_refused(inst, tmp_path):
    base, elsewhere = tmp_path / "base", tmp_path / "elsewhere"
    base.mkdir()
    elsewhere.mkdir()
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(base / ".agents"), str(elsewhere)],
                          capture_output=True)
    if made.returncode:
        pytest.skip("cannot create junction")
    with pytest.raises(SystemExit) as exc:
        inst.install_skill(base)
    assert exc.value.code == 2 and not any(elsewhere.iterdir())


def test_refusal_leaves_no_partial_install(inst, tmp_path):
    ws, victim = tmp_path / "ws", tmp_path / "victim.md"
    ws.mkdir()
    victim.write_text("precious", encoding="utf-8")
    try:
        (ws / "AGENTS.md").symlink_to(victim)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(SystemExit) as exc:
        inst.main(["--workspace", str(ws)])
    assert exc.value.code == 2 and not (ws / ".agents").exists()


def test_readonly_agents_md_exits_2_and_cleans_tmp(inst, tmp_path, monkeypatch):
    (tmp_path / "AGENTS.md").write_text("mine\n", encoding="utf-8")

    def deny(*_a, **_k):
        raise PermissionError("read-only")
    monkeypatch.setattr(inst.os, "replace", deny)
    with pytest.raises(SystemExit) as exc:
        inst.upsert_agents_md(tmp_path)
    assert exc.value.code == 2 and not (tmp_path / "AGENTS.md.foundry-tmp").exists()


# ---- telegram --------------------------------------------------------------
@pytest.fixture
def tg(tmp_path, monkeypatch):
    import telegram
    (tmp_path / "05_System_Configs").mkdir()
    monkeypatch.setattr(telegram, "HQ_ROOT", tmp_path)
    monkeypatch.setattr(telegram, "NOTIFICATIONS_CONFIG", tmp_path / "05_System_Configs" / "notifications.json")

    def configure(env_file, key="TELEGRAM_BOT_TOKEN"):
        cfg = {"telegram": {"enabled": True, "chat_id": "1", "bot_token_env": key, "env_file": env_file}}
        telegram.NOTIFICATIONS_CONFIG.write_text(json.dumps(cfg), encoding="utf-8")
        return telegram
    return configure


def test_telegram_rejects_any_file_in_tenant_folder(tg, tmp_path):
    (tmp_path / "02_Active_Clients" / "Acme").mkdir(parents=True)
    (tmp_path / "02_Active_Clients" / "Acme" / "prod.env").write_text("TELEGRAM_BOT_TOKEN=t\n", encoding="utf-8")
    module = tg("02_Active_Clients/Acme/prod.env")
    with pytest.raises(module.TelegramConfigError, match="tenant"):
        module.send_message("hi")


@pytest.mark.parametrize("key", ["FACEBOOK_TOKEN", "BOT_TOKEN", "META_X"])
def test_telegram_token_name_must_start_with_telegram(tg, tmp_path, key):
    (tmp_path / "tg.env").write_text(f"{key}=s\n", encoding="utf-8")
    module = tg("tg.env", key)
    with pytest.raises(module.TelegramConfigError, match="TELEGRAM_"):
        module.send_message("hi")
