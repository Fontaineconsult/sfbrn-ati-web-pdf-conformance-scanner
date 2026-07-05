"""CLI-level tests for `pdfscan verify` — a thin adapter over ScannerService.verify."""

from __future__ import annotations

from typer.testing import CliRunner

from pdfscan.cli import verify as verify_cli
from pdfscan.cli.app import app
from pdfscan.service import ScannerError


class _StubService:
    calls: list[dict] = []
    error: ScannerError | None = None

    def __init__(self, settings):
        self.settings = settings

    def verify(self, name, *, limit=None, save=True, refresh=False, progress=None):
        if _StubService.error is not None:
            raise _StubService.error
        _StubService.calls.append({"name": name, "limit": limit, "save": save, "refresh": refresh})
        if progress is not None:
            progress(2, 2, {"verified": 1, "reused": 1, "failed": 0})
        return {"verified": 1, "reused": 1, "failed": 0}


def _run(monkeypatch, args):
    monkeypatch.setattr(verify_cli, "ScannerService", _StubService)
    return CliRunner().invoke(app, args)


def test_cli_verify_passes_flags_to_facade(monkeypatch):
    _StubService.calls = []
    _StubService.error = None
    result = _run(monkeypatch, ["verify", "hr", "--refresh", "--limit", "5", "--no-save"])
    assert result.exit_code == 0
    assert _StubService.calls == [{"name": "hr", "limit": 5, "save": False, "refresh": True}]
    assert "2/2" in result.output  # per-chunk progress line
    assert "Done: verified=1 reused=1 failed=0" in result.output


def test_cli_verify_defaults(monkeypatch):
    _StubService.calls = []
    _StubService.error = None
    result = _run(monkeypatch, ["verify", "hr"])
    assert result.exit_code == 0
    assert _StubService.calls == [{"name": "hr", "limit": None, "save": True, "refresh": False}]


def test_cli_verify_scanner_error_exits_1(monkeypatch):
    _StubService.calls = []
    _StubService.error = ScannerError("No such site 'hr'")
    result = _run(monkeypatch, ["verify", "hr"])
    assert result.exit_code == 1
    assert "No such site 'hr'" in result.output
