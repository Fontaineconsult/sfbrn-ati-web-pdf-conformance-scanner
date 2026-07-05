from __future__ import annotations

import pytest

from pdfscan.mcp import handlers


@pytest.fixture
def mcp_db(tmp_path, monkeypatch):
    """Point the cached service at a fresh tmp DB (auto-migrated on first call)."""
    monkeypatch.setenv("PDFSCAN_DB_PATH", str(tmp_path / "mcp.db"))
    handlers.reset_state()
    yield tmp_path
    handlers.reset_state()


def test_auto_migrate_brings_db_to_current_schema(mcp_db):
    from pdfscan.db.schema import SCHEMA_VERSION

    st = handlers.db_status()
    assert st["schema_version"] == SCHEMA_VERSION
    assert st["db_path"].endswith("mcp.db")


def test_guard_returns_error_instead_of_raising(mcp_db):
    res = handlers.site_status("does-not-exist")
    assert res["error_type"] == "ScannerError"
    assert "does-not-exist" in res["error"]


def test_session_overview_handler(mcp_db):
    handlers.add_site("hr", ["https://hr.example.edu"])
    handlers.add_site("it", ["https://it.example.edu"])
    res = handlers.session_overview()
    assert res["site_count"] == 2
    assert {s["site"] for s in res["sites"]} == {"hr", "it"}
    assert res["totals"]["discovered"] == 0  # nothing crawled yet


def test_site_failures_handler(mcp_db):
    handlers.add_site("its", ["https://www.sonoma.edu/its/"])
    res = handlers.site_failures("its")
    assert res["total"] == 0 and res["failures"] == []
    # unknown site is guarded, not raised
    err = handlers.site_failures("nope")
    assert err["error_type"] == "ScannerError"


def test_unexpected_errors_are_also_caught(mcp_db, monkeypatch):
    # Force a non-ScannerError inside a handler; guard must still return a dict.
    monkeypatch.setattr(handlers, "_service", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    res = handlers.list_sites()
    assert res["error_type"] == "RuntimeError" and res["error"] == "boom"


def test_owner_person_whois_roundtrip(mcp_db):
    handlers.add_site("hr", ["https://hr.example.edu"])
    handlers.add_owner("grp", "HR group")
    handlers.add_person("e1", "Ann Boss", "ann@x", True)
    handlers.assign_person("e1", "grp")
    handlers.set_site_owner("hr", "grp")

    who = handlers.whois("hr")
    assert who["owner"] == "grp"
    assert who["responsible"][0]["name"] == "Ann Boss"
    assert who["responsible"][0]["is_manager"] is True
    assert any(o["key"] == "grp" for o in handlers.list_owners())


def test_assign_unknown_owner_is_structured_error(mcp_db):
    handlers.add_person("e1", "Ann", "a@x")
    res = handlers.assign_person("e1", "nope")
    assert res["error_type"] == "ScannerError"


def test_export_results_writes_through_handler(mcp_db, tmp_path):
    handlers.add_site("hr", ["https://hr.example.edu"])
    out = tmp_path / "report.html"
    res = handlers.export_results("hr", "html", str(out))
    assert res["rows"] == 0
    assert out.exists()
    assert out.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")


def test_tools_registry_is_complete_and_documented():
    # Every registered tool is callable, uniquely named, and described.
    names = [t.__name__ for t in handlers.TOOLS]
    assert len(names) == len(set(names)), "duplicate tool registered"
    assert {
        "site_status", "whois", "import_people", "pdf_rules", "export_results", "quickstart"
    } <= set(names)
    for tool in handlers.TOOLS:
        assert (tool.__doc__ or "").strip(), f"{tool.__name__} is missing a description"


def test_tool_count_matches_documented_claims():
    """Docs must not hardcode a stale tool count; if a number appears next to
    'tools' in SKILL.md or README it has to equal len(TOOLS)."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for doc in (root / "skill" / "SKILL.md", root / "README.md"):
        for count in re.findall(r"(\d+)\s+tools", doc.read_text(encoding="utf-8")):
            assert int(count) == len(handlers.TOOLS), (
                f"{doc.name} claims {count} tools; TOOLS has {len(handlers.TOOLS)}"
            )


def test_show_owner_not_found_has_standard_error_shape(mcp_db):
    res = handlers.show_owner("nope")
    assert res["error_type"] == "ScannerError"
    assert "nope" in res["error"]


def test_export_results_requires_site_or_all_sites(mcp_db):
    res = handlers.export_results()
    assert res["error_type"] == "ScannerError"


def test_export_results_all_sites(mcp_db, tmp_path):
    handlers.add_site("hr", ["https://hr.example.edu"])
    out = tmp_path / "everything.html"
    res = handlers.export_results(fmt="html", out=str(out), all_sites=True)
    assert res.get("error") is None
    assert out.exists()


def test_add_site_forwards_resolvers_and_robots(mcp_db):
    handlers.add_site("bx", ["https://bx.example.edu"], resolvers=["box"], obey_robots=True)
    from pdfscan.db import session
    from pdfscan.db.repositories import SiteRepository

    svc = handlers._service()
    with session(svc.settings.db_path) as conn:
        cfg = SiteRepository(conn).get_by_name("bx").config
    assert cfg.resolvers == ["box"]
    assert cfg.obey_robots is True
