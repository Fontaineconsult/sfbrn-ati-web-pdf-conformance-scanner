"""Pure URL helpers (no network access)."""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

import tldextract

from pdfscan.models import SiteConfig

# tldextract instance that does not hit the network for the public-suffix list;
# the bundled snapshot is sufficient for scope decisions.
_EXTRACT = tldextract.TLDExtract(suffix_list_urls=())

# Matches an explicit "<scheme>://" prefix (http, https, ftp, ...).
_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


def ensure_scheme(url: str, default_scheme: str = "https") -> str:
    """Return ``url`` with a scheme, prepending ``default_scheme`` when none is present.

    Seeds are commonly entered bare (``dprc.sfsu.edu``); Scrapy rejects URLs
    without a scheme, and :func:`host_of` cannot parse the host out of one. This
    canonicalizes such inputs to ``https://dprc.sfsu.edu``. A scheme-relative
    ``//host`` keeps its implied form, and an already-qualified URL is returned
    unchanged. Empty/whitespace input is returned as-is for the caller to skip.
    """
    value = (url or "").strip()
    if not value or _SCHEME_RE.match(value):
        return value
    if value.startswith("//"):
        return f"{default_scheme}:{value}"
    return f"{default_scheme}://{value}"


def normalize_url(url: str) -> str:
    """Strip the fragment, keep the query; lowercase scheme + host, leave path case intact."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    # netloc may include userinfo/port; lowercasing the host portion is enough for
    # our purposes and keeps any (rare) credentials intact case-wise where possible.
    netloc = parts.netloc.lower()
    return urlunsplit((scheme, netloc, parts.path, parts.query, ""))


def host_of(url: str) -> str:
    """Return the lowercased hostname (no port); "" if there is none."""
    return (urlsplit(url).hostname or "").lower()


def registrable_domain(url_or_host: str) -> str:
    """Return the registrable ``domain.suffix`` (e.g. ``sfsu.edu``) for a URL or bare host."""
    value = url_or_host
    # Accept either a full URL or a bare host.
    if "://" in value:
        value = host_of(value)
    ext = _EXTRACT(value)
    if ext.domain and ext.suffix:
        return f"{ext.domain}.{ext.suffix}".lower()
    # Fall back to whatever registered_domain produces (may be "").
    return (ext.registered_domain or "").lower()


def is_pdf_url(url: str) -> bool:
    """True if the URL path (ignoring query/fragment) ends with ``.pdf`` (case-insensitive)."""
    path = urlsplit(url).path
    return path.lower().endswith(".pdf")


def normalize_path_prefix(prefix: str | None) -> str | None:
    """Canonicalize a path-scope prefix to a leading-slash, no-trailing-slash base.

    ``"/hr/"`` -> ``"/hr"``, ``"hr"`` -> ``"/hr"``, ``"/hr/benefits/"`` ->
    ``"/hr/benefits"``. ``""``/``"/"``/``None`` -> ``None`` (no path constraint).
    """
    if not prefix:
        return None
    base = "/" + prefix.strip().strip("/")
    return base if base != "/" else None


def derive_path_prefix(seed: str) -> str | None:
    """Infer a path-scope prefix from a seed URL's own path.

    ``https://h/hr/`` and ``https://h/hr`` both yield ``"/hr"``; a file-looking
    final segment uses its directory (``/hr/index.html`` -> ``"/hr"``); a bare
    host or root seed yields ``None`` (no constraint). Lets ``--scope path`` mean
    "anything under the seed's folder" without a separate ``--path-prefix``.
    """
    path = urlsplit(ensure_scheme(seed)).path
    if not path or path == "/":
        return None
    last = path.rsplit("/", 1)[-1]
    if "." in last:  # a file (e.g. index.html) -> scope to its directory
        path = path[: len(path) - len(last)]
    return normalize_path_prefix(path)


def _path_in_prefix(path: str, prefix: str) -> bool:
    """Segment-boundary-aware prefix match.

    ``/hr`` matches the section landing page (``/hr``), its slash form (``/hr/``),
    and anything beneath (``/hr/benefits``) -- but not a sibling that merely shares
    a string prefix (``/hrtest``). Accepts the prefix in any slash form.
    """
    base = normalize_path_prefix(prefix)
    if base is None:  # no real constraint
        return True
    return path == base or path.startswith(base + "/")


def in_scope(
    url: str,
    *,
    scope: str,
    seed_hosts: list[str],
    path_prefix: str | None = None,
) -> bool:
    """Decide whether ``url`` is in crawl scope relative to ``seed_hosts``.

    Scopes:
      - ``host``:      host equals one of the seed hosts exactly.
      - ``subdomain``: host equals a seed host or ends with ``"." + seed_host``.
      - ``domain``:    registrable domain equals that of some seed host.
      - ``path``:      same host as a seed AND the path is within ``path_prefix``
                       (segment-aware; a missing prefix means no path constraint).
    Unknown scopes are treated as ``host``.
    """
    host = host_of(url)
    hosts = [h.lower() for h in seed_hosts]

    if scope == "subdomain":
        return any(host == seed or host.endswith("." + seed) for seed in hosts)

    if scope == "domain":
        target = registrable_domain(url)
        return bool(target) and any(target == registrable_domain(seed) for seed in hosts)

    if scope == "path":
        if host not in hosts:
            return False
        if not path_prefix:
            return True
        return _path_in_prefix(urlsplit(url).path, path_prefix)

    # "host" and any unknown scope.
    return host in hosts


def seed_hosts_from(config: SiteConfig) -> list[str]:
    """Hosts from ``config.allowed_hosts`` if set, else parsed from ``config.seeds``.

    Returns lowercased, de-duplicated host names (insertion order preserved).
    """
    raw = config.allowed_hosts if config.allowed_hosts else config.seeds
    hosts: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        host = host_of(entry) if "://" in entry else entry.lower()
        if host and host not in seen:
            seen.add(host)
            hosts.append(host)
    return hosts
