"""Tests for the interactive session shell (`pdfscan _shell`) and its launcher.

The interactive widgets are never exercised for real here -- the form builder's
prompt seams (`_text`/`_path`/`_confirm`/`_ask_select`) and `subprocess.run` are
stubbed, so everything runs headless.
"""

from __future__ import annotations

import sys

from typer.main import get_command
from typer.testing import CliRunner

from pdfscan.cli import shell
from pdfscan.cli.app import app
from pdfscan.config import write_session_launcher
from pdfscan.config.sessions import LAUNCHER_NAME


# --- launcher writer ----------------------------------------------------------
def test_launcher_content_and_idempotency(tmp_path):
    root = tmp_path / "ws"
    p = write_session_launcher(root)
    assert p == root / LAUNCHER_NAME
    text = p.read_text(encoding="utf-8")
    assert 'set "PDFSCAN_SESSION_ROOT=%~dp0"' in text
    assert "-m pdfscan _shell" in text
    assert sys.executable in text  # interpreter baked in
    assert "chcp 65001" in text  # UTF-8 console for the rich/questionary glyphs
    assert "PYTHONUTF8" in text
    assert text.endswith("pause\r\n") or "pause" in text
    # idempotent: re-writing returns the same path and overwrites cleanly
    p2 = write_session_launcher(root)
    assert p2 == p
    assert p.read_text(encoding="utf-8") == text


def test_launcher_creates_missing_root(tmp_path):
    root = tmp_path / "does" / "not" / "exist"
    p = write_session_launcher(root)
    assert p.exists()
    assert root.is_dir()


def test_launcher_bakes_explicit_python(tmp_path):
    p = write_session_launcher(tmp_path / "ws", python=r"C:\custom\python.exe")
    assert r'"C:\custom\python.exe" -m pdfscan _shell' in p.read_text(encoding="utf-8")


# --- launcher creation is wired into session creation -------------------------
def test_session_add_writes_launcher(tmp_path):
    ws = tmp_path / "A"
    result = CliRunner().invoke(app, ["session", "add", "clientA", str(ws), "--use"])
    assert result.exit_code == 0, result.output
    assert (ws / LAUNCHER_NAME).is_file()
    assert "shell launcher" in result.output


def test_shell_init_backfills_existing_session(tmp_path):
    ws = tmp_path / "B"
    runner = CliRunner()
    assert runner.invoke(app, ["session", "add", "b", str(ws), "--use"]).exit_code == 0
    # remove the launcher, then backfill it via shell-init (defaults to active)
    (ws / LAUNCHER_NAME).unlink()
    result = runner.invoke(app, ["session", "shell-init"])
    assert result.exit_code == 0, result.output
    assert (ws / LAUNCHER_NAME).is_file()


def test_shell_init_unknown_session_errors(tmp_path):
    result = CliRunner().invoke(app, ["session", "shell-init", "ghost"])
    assert result.exit_code == 1
    assert "no such session" in result.output.lower()


# --- banner session-name resolution -------------------------------------------
def test_session_label_prefers_explicit_session():
    assert shell._session_label(object(), {"session": "named", "output_root": "/x"}) == "named"


def test_session_label_resolves_name_by_root(tmp_path):
    from pdfscan.config import load_sessions

    ws = tmp_path / "ws"
    reg = load_sessions()
    reg.add("acme", ws)
    reg.save()
    # Launcher scopes by root (session is None) -> name recovered from the registry.
    label = shell._session_label(object(), {"session": None, "output_root": str(ws)})
    assert label == "acme"


def test_session_label_falls_back_when_unregistered(tmp_path):
    paths = {"session": None, "output_root": str(tmp_path / "unknown")}
    assert shell._session_label(object(), paths) == "(ad-hoc workspace)"


# --- tree walker --------------------------------------------------------------
def test_visible_children_excludes_hidden_shell():
    root = get_command(app)
    names = [name for name, _cmd, _is_group in shell._visible_children(root)]
    assert "_shell" not in names
    # a representative sub-app (group) and a representative leaf are present
    assert "session" in names
    assert "crawl" in names
    # groups are flagged
    flags = {name: is_group for name, _cmd, is_group in shell._visible_children(root)}
    assert flags["session"] is True
    assert flags["crawl"] is False


# --- form builder -> argv -----------------------------------------------------
def _leaf(path):
    cmd = get_command(app)
    for part in path:
        cmd = cmd.commands[part]
    return cmd


class _Answers:
    """Scripts the prompt seams: queues of answers keyed by widget kind."""

    def __init__(self, *, text=None, select=None, confirm=None):
        self.text = list(text or [])
        self.select = list(select or [])
        self.confirm = list(confirm or [])

    def install(self, monkeypatch):
        monkeypatch.setattr(shell, "_text", lambda *a, **k: self.text.pop(0))
        monkeypatch.setattr(shell, "_path", lambda *a, **k: self.text.pop(0))
        monkeypatch.setattr(shell, "_confirm", lambda *a, **k: self.confirm.pop(0))
        monkeypatch.setattr(shell, "_ask_select", lambda *a, **k: self.select.pop(0))


def test_form_export_csv(monkeypatch):
    # export csv <site?> --out PATH [--all] [--references/--unique]
    # site="mysite", out="report.csv"; --all and --references both kept at default False
    _Answers(text=["mysite", "report.csv"], confirm=[False, False]).install(monkeypatch)
    argv = shell._build_form(_leaf(["export", "csv"]), ["export", "csv"])
    assert argv == ["export", "csv", "mysite", "--out", "report.csv"]


def test_form_crawl_tristate_flags(monkeypatch):
    # crawl NAME with tri-state --render=yes, others left unset; numeric opts blank
    leaf = _leaf(["crawl"])
    # selects are consumed in param order for the four boolean/choice params:
    #   render -> "yes", obey_robots -> "leave unset", include_offsite_pdfs -> "leave unset"
    # text answers: name, then the numeric options (delay, concurrency, depth, max_pages, timeout) blank
    _Answers(
        text=["docs", "", "", "", "", ""],
        select=["yes", "leave unset", "leave unset"],
    ).install(monkeypatch)
    argv = shell._build_form(leaf, ["crawl"])
    assert argv == ["crawl", "docs", "--render"]


def test_form_site_add_repeatable_seed(monkeypatch):
    # site add NAME --seed (required, repeatable) ; everything else default/blank
    leaf = _leaf(["site", "add"])
    # Build text answers: name, two seeds + blank to end, host blank-to-end,
    # then the remaining text/number options all blank. confirms default off.
    texts = [
        "hr",                 # name (argument)
        "https://a", "https://b", "",   # --seed values then blank
        "",                   # --host: blank to finish
        "",                   # --scope (default 'host' shown; blank keeps default)
        "",                   # --depth
        "",                   # --resolver: blank to finish
        "", "", "", "", "",   # --delay, --concurrency, --path-prefix, --storage-template, --owner, --notes
        "",
    ]
    confirms = [False, False, False]  # --render, --obey-robots, --include-offsite-pdfs
    _Answers(text=texts, confirm=confirms).install(monkeypatch)
    argv = shell._build_form(leaf, ["site", "add"])
    assert argv == ["site", "add", "hr", "--seed", "https://a", "--seed", "https://b"]


def test_form_status_choice(monkeypatch):
    # status NAME --filter <choice> ; pick a non-default filter
    leaf = _leaf(["status"])
    # params: name(arg), table(bool), filter_(choice), sort(choice), limit(int)
    _Answers(
        text=["mysite", "50"],      # name, then limit (default 50 -> kept/omitted)
        select=["issues", "url"],   # filter -> 'issues' (non-default), sort -> 'url' (default)
        confirm=[False],            # --table default off
    ).install(monkeypatch)
    argv = shell._build_form(leaf, ["status"])
    assert argv == ["status", "mysite", "--filter", "issues"]


def test_form_cancel_returns_none(monkeypatch):
    # An argument prompt returning None (Ctrl-C) aborts the whole form.
    _Answers(text=[None]).install(monkeypatch)
    argv = shell._build_form(_leaf(["status"]), ["status"])
    assert argv is None


# --- executor -----------------------------------------------------------------
def test_execute_spawns_module_with_scoped_env(monkeypatch):
    calls = {}

    class _Result:
        returncode = 0

    def fake_run(cmd, env=None):
        calls["cmd"] = cmd
        calls["env"] = env
        return _Result()

    monkeypatch.setenv("PDFSCAN_SESSION_ROOT", r"C:\ws\demo")
    monkeypatch.setattr(shell.subprocess, "run", fake_run)
    shell._execute(["status", "mysite"])
    assert calls["cmd"] == [sys.executable, "-m", "pdfscan", "status", "mysite"]
    assert calls["env"]["PDFSCAN_SESSION_ROOT"] == r"C:\ws\demo"


# --- non-TTY guard ------------------------------------------------------------
def test_shell_requires_tty():
    # CliRunner provides a non-interactive stdin, so the guard should fire.
    result = CliRunner().invoke(app, ["_shell"])
    assert result.exit_code == 1
    assert "interactive terminal" in result.output


# --- main loop ----------------------------------------------------------------
def test_shell_loop_runs_command_then_quits(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from pdfscan.config import load_settings

    ctx = SimpleNamespace(obj=load_settings(config_path=tmp_path / "missing.yaml"))

    class _FakeStdin:
        def isatty(self):
            return True

    monkeypatch.setattr(shell.sys, "stdin", _FakeStdin())  # pass the TTY guard

    # First navigation returns a command action; second quits the loop.
    leaf = _leaf(["version"])
    actions = [("command", (leaf, ["version"])), None]
    monkeypatch.setattr(shell, "_navigate", lambda root: actions.pop(0))
    monkeypatch.setattr(shell, "_build_form", lambda cmd, path: list(path))
    monkeypatch.setattr(shell, "_text", lambda *a, **k: "")  # "Press Enter"
    executed = []
    monkeypatch.setattr(shell, "_execute", executed.append)

    shell.shell_entry(ctx)
    assert executed == [["version"]]
