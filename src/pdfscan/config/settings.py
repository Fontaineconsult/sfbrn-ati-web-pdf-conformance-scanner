"""Global settings: layered YAML + env + built-in defaults with dot-notation access.

Precedence (highest first): explicit overrides (CLI) > env (PDFSCAN_*) > settings.yaml
> built-in DEFAULTS. Relative *input* paths resolve against the project root (the
parent of the directory containing settings.yaml), so the tool works from any CWD.

Output locations (database, saved PDF copies, exports/reports, scratch) are
relocatable. Set ``paths.output_root`` (or ``PDFSCAN_OUTPUT_ROOT`` / ``--output-root``)
to move *all* of them outside the project at once -- relative output paths then
resolve under that root instead of the project. Each output can still be pointed
somewhere else individually via its own setting/env/flag, and absolute paths are
always honored as-is.
"""

from __future__ import annotations

import os
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from pdfscan.config.sessions import resolve_session_root

DEFAULTS: dict[str, Any] = {
    "database": {"path": "./data/pdfscan.db", "wal": True, "busy_timeout_ms": 30000},
    "paths": {
        # output_root: when set, relative output paths (db, exports, remediation,
        # scratch) resolve under here instead of the project root. None -> project.
        "output_root": None,
        "temp_dir": "./.scratch",
        "export_dir": "./exports",
        "verapdf_dir": "./vendor/verapdf",
    },
    "crawl": {
        "default_scope": "host",
        "include_external_pdfs": False,
        "max_depth": 0,
        # Safety caps (None = uncapped); also settable per run via --max-pages/--timeout.
        "max_pages": None,
        "timeout_s": None,
    },
    "scrapy": {
        # Keep in sync with config/settings.yaml (which documents the rationale).
        "user_agent": (
            "pdfscan-bot/0.1 (+https://github.com/Fontaineconsult/sfbrn-ati-web-pdf-conformance-scanner; "
            "SFBRN Accessible Technology Initiative PDF accessibility scanner; contact: fontaine@sfsu.edu)"
        ),
        "obey_robots": False,
        "download_delay": 0.5,
        "concurrent_requests": 16,
        "concurrent_requests_per_domain": 4,
        "autothrottle": {
            "enabled": True,
            "start_delay": 5,
            "max_delay": 60,
            "target_concurrency": 1.0,
        },
        "playwright": {
            "enabled_default": False,
            "browser": "chromium",
            "headless": True,
            "wait_until": "networkidle",
            "timeout_ms": 30000,
        },
    },
    "verapdf": {
        "version": "1.30.2",
        "installer_url": "https://software.verapdf.org/releases/verapdf-installer.zip",
        "flavour": "ua1",
        "timeout": 300,
        "ignore_profiles": "./config/ignore_profiles.yaml",
    },
    "download": {"timeout": 30, "ssl_insecure_retry": True, "max_bytes": 524288000},
    "verify": {"download_workers": 8, "batch_size": 50, "batch_timeout": 1800},
    "classification": {"profile": "./config/classification.yaml"},
    "storage": {"root": "./remediation", "template": "{root}/{site}/{hash}.pdf"},
    "resolvers": {"enabled": ["box"]},
    "archive": {
        "keywords": [
            "archive",
            "archived",
            "legacy",
            "deprecated",
            "obsolete",
            "historical",
            "outdated",
            "past-events",
        ],
        "path_segments": ["/old/", "/archive/", "/archived/", "/legacy/", "/backup/", "/previous/"],
        "filename_prefixes": ["archived_", "old_", "legacy_", "deprecated_"],
        "filename_suffixes": ["_archived", "_old", "_legacy", "_deprecated"],
    },
    "logging": {"level": "INFO"},
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = deepcopy(base)
    for key, val in (override or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = deepcopy(val)
    return out


def resolve_config_path(explicit: str | os.PathLike | None = None) -> Path | None:
    """Find settings.yaml: explicit arg > PDFSCAN_CONFIG > walk up CWD for config/settings.yaml."""
    if explicit:
        return Path(explicit)
    env = os.environ.get("PDFSCAN_CONFIG")
    if env:
        return Path(env)
    here = Path.cwd()
    for folder in [here, *here.parents]:
        candidate = folder / "config" / "settings.yaml"
        if candidate.exists():
            return candidate
    return None


def _base_dir_for(config_path: Path | None) -> Path:
    if config_path is None:
        return Path.cwd()
    parent = config_path.resolve().parent
    # config/settings.yaml -> project root is the parent of config/
    return parent.parent if parent.name == "config" else parent


@dataclass(frozen=True)
class Settings:
    raw: dict[str, Any]
    base_dir: Path = field(default_factory=Path.cwd)
    config_path: Path | None = None
    session_name: str | None = None  # selected scan session (display only)

    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.raw
        for part in dotted.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return default
        return cur

    def resolve_path(self, value: str | os.PathLike) -> Path:
        """Resolve an *input* path: absolute as-is, else under the project root."""
        p = Path(value)
        return p if p.is_absolute() else (self.base_dir / p)

    def resolve_output(self, value: str | os.PathLike) -> Path:
        """Resolve an *output* path: absolute as-is, else under :attr:`output_base`."""
        p = Path(value)
        return p if p.is_absolute() else (self.output_base / p)

    # --- output relocation -----------------------------------------------------
    @property
    def output_root(self) -> Path | None:
        """Optional base dir for all outputs (env/flag/yaml); ``None`` -> project."""
        value = os.environ.get("PDFSCAN_OUTPUT_ROOT") or self.get("paths.output_root")
        return self.resolve_path(value) if value else None

    @property
    def output_base(self) -> Path:
        """Where relative output paths anchor: ``output_root`` if set, else project."""
        return self.output_root or self.base_dir

    # --- convenience accessors -------------------------------------------------
    @property
    def db_path(self) -> Path:
        env = os.environ.get("PDFSCAN_DB_PATH")
        return self.resolve_output(env or self.get("database.path", "./data/pdfscan.db"))

    @property
    def temp_dir(self) -> Path:
        env = os.environ.get("PDFSCAN_TEMP_DIR")
        return self.resolve_output(env or self.get("paths.temp_dir", "./.scratch"))

    @property
    def export_dir(self) -> Path:
        env = os.environ.get("PDFSCAN_EXPORT_DIR")
        return self.resolve_output(env or self.get("paths.export_dir", "./exports"))

    @property
    def verapdf_dir(self) -> Path:
        # Vendored tooling (an input), so it stays anchored to the project root.
        return self.resolve_path(self.get("paths.verapdf_dir", "./vendor/verapdf"))

    @property
    def storage_root(self) -> Path:
        env = os.environ.get("PDFSCAN_STORAGE_ROOT")
        return self.resolve_output(env or self.get("storage.root", "./remediation"))

    def output_paths(self) -> dict[str, str | None]:
        """Resolved output locations (for display / ``pdfscan paths``)."""
        root = self.output_root
        return {
            "session": self.session_name,
            "output_root": str(root) if root else None,
            "database": str(self.db_path),
            "exports": str(self.export_dir),
            "remediation": str(self.storage_root),
            "scratch": str(self.temp_dir),
            "verapdf": str(self.verapdf_dir),
        }

    @property
    def verapdf_command(self) -> str | None:
        """Explicit veraPDF executable path, if configured via env/yaml (else None -> autodetect)."""
        env = os.environ.get("PDFSCAN_VERAPDF")
        return env or self.get("verapdf.command")


def load_settings(
    config_path: str | os.PathLike | None = None,
    overrides: dict[str, Any] | None = None,
    *,
    session: str | None = None,
    session_root: str | os.PathLike | None = None,
) -> Settings:
    """Load layered settings. ``overrides`` (e.g. from CLI flags) win over everything.

    A *scan session* may supply ``paths.output_root`` (relocating all outputs under
    a named workspace). It is applied only when no explicit ``output_root`` is given
    via yaml / ``--output-root`` / ``PDFSCAN_OUTPUT_ROOT``, so those always win.
    Selection precedence: ``session``/``session_root`` args > ``PDFSCAN_SESSION``/
    ``PDFSCAN_SESSION_ROOT`` env > the registry's active session > none.
    """
    load_dotenv()
    path = resolve_config_path(config_path)
    raw = deepcopy(DEFAULTS)
    if path and path.exists():
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        raw = _deep_merge(raw, loaded)
    if overrides:
        raw = _deep_merge(raw, overrides)

    session_name: str | None = None
    explicit_root = os.environ.get("PDFSCAN_OUTPUT_ROOT") or raw.get("paths", {}).get("output_root")
    if not explicit_root:
        resolved_name, resolved_root = resolve_session_root(name=session, root=session_root)
        if resolved_root is not None:
            raw.setdefault("paths", {})["output_root"] = str(resolved_root)
            session_name = resolved_name

    return Settings(
        raw=raw, base_dir=_base_dir_for(path), config_path=path, session_name=session_name
    )
