"""Remediation lifecycle: state machine, triage rules, and priority scoring."""

from pdfscan.lifecycle.machine import (
    SCANNER_ONLY,
    TRANSITIONS,
    TransitionError,
    advance,
    record_triage,
)
from pdfscan.lifecycle.priority import priority_score
from pdfscan.lifecycle.sync import sync_site_documents
from pdfscan.lifecycle.triage import TriageProposal, auto_proposals, pick_playbook

__all__ = [
    "TRANSITIONS",
    "SCANNER_ONLY",
    "TransitionError",
    "advance",
    "record_triage",
    "priority_score",
    "auto_proposals",
    "pick_playbook",
    "TriageProposal",
    "sync_site_documents",
]
