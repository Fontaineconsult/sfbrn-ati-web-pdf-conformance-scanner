"""Configuration loading: global settings, veraPDF ignore + classification profiles."""

from pdfscan.config.ignore_profiles import IgnoreProfiles, load_ignore_profiles
from pdfscan.config.outreach import (
    DEFAULT_TEMPLATES,
    load_outreach_templates,
    render_template,
)
from pdfscan.config.playbooks import DEFAULT_PLAYBOOKS, load_playbooks
from pdfscan.config.policy import Policy, load_policy
from pdfscan.config.sessions import (
    SessionError,
    SessionRecord,
    SessionRegistry,
    load_sessions,
    write_session_launcher,
)
from pdfscan.config.settings import Settings, load_settings

__all__ = [
    "Settings",
    "load_settings",
    "IgnoreProfiles",
    "load_ignore_profiles",
    "Policy",
    "load_policy",
    "DEFAULT_PLAYBOOKS",
    "load_playbooks",
    "DEFAULT_TEMPLATES",
    "load_outreach_templates",
    "render_template",
    "SessionRegistry",
    "SessionRecord",
    "SessionError",
    "load_sessions",
    "write_session_launcher",
    "ClassificationProfile",
    "load_classification_profile",
]


def __getattr__(name: str):
    # Lazy re-export to keep the classification profile reachable from
    # ``pdfscan.config`` (symmetry with ``load_ignore_profiles``) without a
    # module-load import edge config -> classify.
    if name in {"ClassificationProfile", "load_classification_profile"}:
        from pdfscan.classify import profile as _profile

        return getattr(_profile, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
