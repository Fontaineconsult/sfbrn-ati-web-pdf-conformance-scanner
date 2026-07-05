"""Lifecycle policy: compliance deadlines, priority weights, auto-triage rules.

Loaded from ``config/policy.yaml`` (tolerant of a missing file, mirroring the
ignore/classification profile loaders). Deadlines are DATA, never constants --
the DOJ ADA Title II dates have already shifted once (2026 -> 2027/2028 by entity
size) and differ across the institutions we researched.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

_DEFAULT_WEIGHTS: dict[str, float] = {
    "reference": 1.0,       # per page linking the PDF (visibility proxy)
    "violation": 0.5,       # per counted veraPDF violation
    "has_form": 20.0,       # forms block tasks -> critical severity tier
    "image_only": 10.0,     # scans block screen readers entirely
    "critical_flag": 50.0,  # architect-marked critical service documents
    "download": 0.0,        # per recorded download, when real analytics arrive
}


@dataclass(frozen=True)
class Policy:
    # ADA Title II WCAG 2.1 AA date for this entity (CSU campuses target 2026-04-24).
    compliance_date: date = date(2026, 4, 24)
    # Content first posted before this date may qualify for the archive exemption.
    archive_cutoff_date: date = date(2026, 4, 24)
    priority_weights: dict[str, float] = field(default_factory=lambda: dict(_DEFAULT_WEIGHTS))
    # Multiplier applied when today is within `deadline_window_days` of compliance_date.
    deadline_window_days: int = 180
    deadline_boost: float = 1.5
    # Auto-triage rule toggles (proposals only; a human confirms the batch).
    auto_dead_url_to_remove: bool = True
    auto_archived_flag_to_archive: bool = True
    # Outreach cadence: how long a recipient gets to respond before the thread
    # shows up in `outreach due` again (CSUF pattern: automated-first, human
    # escalation on silence).
    outreach_follow_up_days: int = 14


def _to_date(value, fallback: date) -> date:
    if value is None:
        return fallback
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def load_policy(path: str | os.PathLike) -> Policy:
    """Load policy.yaml; a missing file yields the defaults."""
    p = Path(path)
    if not p.exists():
        return Policy()
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    pol = data.get("policy") or {}
    prio = data.get("priority") or {}
    auto = data.get("auto_triage") or {}
    outreach = data.get("outreach") or {}
    weights = dict(_DEFAULT_WEIGHTS)
    weights.update({k: float(v) for k, v in (prio.get("weights") or {}).items()})
    defaults = Policy()
    return Policy(
        compliance_date=_to_date(pol.get("compliance_date"), defaults.compliance_date),
        archive_cutoff_date=_to_date(
            pol.get("archive_cutoff_date"), defaults.archive_cutoff_date
        ),
        priority_weights=weights,
        deadline_window_days=int(prio.get("deadline_window_days", defaults.deadline_window_days)),
        deadline_boost=float(prio.get("deadline_boost", defaults.deadline_boost)),
        auto_dead_url_to_remove=bool(
            auto.get("dead_url_to_remove", defaults.auto_dead_url_to_remove)
        ),
        auto_archived_flag_to_archive=bool(
            auto.get("archived_flag_to_archive", defaults.auto_archived_flag_to_archive)
        ),
        outreach_follow_up_days=int(
            outreach.get("follow_up_days", defaults.outreach_follow_up_days)
        ),
    )
