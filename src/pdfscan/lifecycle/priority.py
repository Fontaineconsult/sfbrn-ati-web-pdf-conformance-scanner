"""Read-time priority scoring: impact-weighted, deadline-boosted.

Same philosophy as the remediation classifier: computed when read from weights
in ``config/policy.yaml``, so retuning re-ranks the queue with no re-scan.
``references`` (pages linking the PDF, from the link graph) is the visibility
proxy until real analytics (download counts) are imported.
"""

from __future__ import annotations

from datetime import date

from pdfscan.config.policy import Policy


def priority_score(
    *,
    policy: Policy,
    references: int = 0,
    violations: int | None = None,
    has_form: bool = False,
    image_only: bool = False,
    critical_flag: bool = False,
    downloads: int = 0,
    today: date | None = None,
) -> float:
    w = policy.priority_weights
    score = (
        w.get("reference", 0.0) * references
        + w.get("violation", 0.0) * (violations or 0)
        + w.get("has_form", 0.0) * int(has_form)
        + w.get("image_only", 0.0) * int(image_only)
        + w.get("critical_flag", 0.0) * int(critical_flag)
        + w.get("download", 0.0) * downloads
    )
    today = today or date.today()
    days_left = (policy.compliance_date - today).days
    if 0 <= days_left <= policy.deadline_window_days:
        score *= policy.deadline_boost
    return round(score, 2)
