"""Self-contained, accessible HTML accessibility report, grouped + colour-coded by status.

Renders the same joined rows the other exporters consume (so it carries the
read-time ``classification`` / ``classification_reason`` and owner/responsible
info) into a single standalone ``.html`` file -- no external CSS/JS, safe to
email or open offline. PDFs are grouped into colour-demarcated sections by
remediation status (needs-manual / auto-taggable / good-to-go / pending), with
summary tiles up top.

Each table column holds a single kind of information: the PDF URL, the parent
page it was *found on*, a *notes* column merging the crawl/verify flags with the
triage reason, and the per-rule signals. Inlined vanilla JS adds live search,
status filter chips, and click-to-sort -- with no dependencies, so the file
stays standalone.

Because this is an accessibility tool, the report itself aims to be accessible:
real ``<th scope>`` headers, a per-table ``<caption>``, ``aria-sort`` on the
keyboard-operable sortable columns, ``aria-pressed`` filter buttons, an
``aria-live`` result count, AA-contrast text, and visible focus styles. With JS
disabled the controls hide and the full report still renders.
"""

from __future__ import annotations

import html
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from pdfscan.exporters.bundle import build_remediation_bundle

# (classification value, heading, css-key, one-line blurb)
_STATUS_META = [
    (
        "needs_manual_remediation",
        "Needs manual remediation",
        "manual",
        "A human must remediate these (scanned/image-only, forms, complex tables/graphics, or many violations).",
    ),
    (
        "fit_for_automated_tagging",
        "Fit for automated tagging",
        "auto",
        "An auto-tagger (Adobe Autotag / PDFix) can likely fix these with light review.",
    ),
    (
        "good_to_go",
        "Good to go",
        "go",
        "Tagged with no counted violations -- no action needed.",
    ),
    (
        "pending",
        "Pending verification",
        "pending",
        "Discovered but not yet verified with veraPDF.",
    ),
]

_CSS = """
:root{
  --ink:#333; --muted:#5f6670; --line:#dddddd;
  --head:#003262; --accent:#c4820e;
  --go:#2e7d32; --auto:#a05a00; --manual:#c62828; --pending:#5f6670;
  --go-bg:#f2f8f3; --auto-bg:#fbf6ea; --manual-bg:#fdf2f1; --pending-bg:#f5f6f7;
}
*{box-sizing:border-box}
body{font-family:system-ui,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;line-height:1.55;
  color:var(--ink);background:#fff;margin:0;font-weight:500}
.wrap{max-width:none;margin:0;padding:24px 16px}
h1{color:var(--head);font-size:22px;margin:0;border-bottom:3px solid var(--accent);
  padding-bottom:10px}
.meta{color:var(--muted);font-size:13px;margin:10px 0 0}
.meta b{color:var(--ink)}
.tiles{display:flex;gap:10px;flex-wrap:wrap;margin:22px 0}
.tile{flex:1 1 130px;border:1px solid var(--line);border-radius:6px;padding:12px 14px}
.tile .n{font-size:22px;font-weight:700;line-height:1}
.tile .l{font-size:12px;color:var(--muted);margin-top:5px}
.tile.go .n{color:var(--go)} .tile.auto .n{color:var(--auto)} .tile.manual .n{color:var(--manual)}
section.status{margin:24px 0}
.status-head{display:flex;align-items:baseline;gap:10px;padding:8px 12px;
  border-left:4px solid var(--line);background:#fafafa}
.status-head h2{margin:0;font-size:15px;font-weight:700}
.status-head .count{color:var(--muted);font-weight:400}
.status-head .blurb{font-size:12px;color:var(--muted);margin-left:auto;font-weight:400}
.status.go .status-head{border-left-color:var(--go);background:var(--go-bg)}
.status.auto .status-head{border-left-color:var(--auto);background:var(--auto-bg)}
.status.manual .status-head{border-left-color:var(--manual);background:var(--manual-bg)}
.status.pending .status-head{border-left-color:var(--pending);background:var(--pending-bg)}
table{width:100%;border-collapse:collapse;font-size:13px;margin-top:6px}
th,td{padding:8px 10px;border:1px solid var(--line);text-align:left;vertical-align:top}
th{background:var(--head);color:#fff;font-weight:600}
tr:nth-child(even) td{background:#f7f8fa}
.url{word-break:break-all}
.url a{color:var(--head);text-decoration:none}
.url a:hover{text-decoration:underline}
.localcopy{font-size:12px;margin-top:4px}
.localcopy a{color:var(--head);text-decoration:none}
.localcopy a:hover{text-decoration:underline}
.filesbar{margin:14px 0 0;font-size:13px}
.filesbar a{color:var(--head);font-weight:600}
td.notes{max-width:360px}
.badges{font-size:12px}
.reason{color:var(--muted);font-size:12px;margin-top:3px}
.num{text-align:right}
.num.bad{color:var(--manual);font-weight:700}
.yn-y{color:var(--go)} .yn-n{color:var(--manual)}
.has{color:var(--head);font-weight:700} .hasno{color:#9aa0a6}
.flag{font-size:12px;white-space:nowrap}
.flag.img{color:var(--manual)} .flag.form{color:var(--auto)} .flag.cg{color:#6a4fb3}
.flag.src{color:var(--muted)} .flag.bad404{color:var(--manual);font-weight:600}
.dim{color:#5f6670}
footer{margin-top:26px;padding-top:14px;border-top:1px solid var(--line);
  color:var(--muted);font-size:12px}
.controls{display:none;gap:10px;align-items:center;flex-wrap:wrap;margin:18px 0 2px}
html.js .controls{display:flex}
.search{flex:1 1 280px;min-width:200px;padding:8px 10px;border:1px solid var(--line);
  border-radius:6px;font-size:13px;color:var(--ink)}
.chips{display:flex;gap:6px;flex-wrap:wrap}
.chip{border:1px solid var(--line);background:#fff;color:var(--ink);border-radius:999px;
  padding:5px 12px;font-size:12px;cursor:pointer}
.chip:hover{background:#f2f4f7}
.chip.active{background:var(--head);color:#fff;border-color:var(--head)}
.count-vis{color:var(--muted);font-size:12px;margin-left:auto;white-space:nowrap}
th.sortable{cursor:pointer;user-select:none;white-space:nowrap}
th.sortable::after{content:" \\2195";opacity:.55}
th.sortable[aria-sort="ascending"]::after{content:" \\25B2";opacity:1}
th.sortable[aria-sort="descending"]::after{content:" \\25BC";opacity:1}
.chip:focus-visible,.search:focus-visible,th.sortable:focus-visible,.url a:focus-visible,
.localcopy a:focus-visible,.filesbar a:focus-visible{
  outline:2px solid var(--accent);outline-offset:2px}
.vh{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;
  clip:rect(0,0,0,0);white-space:nowrap;border:0}
@media print{.status-head .blurb{display:none}.controls{display:none!important}}
"""

# Short labels for the status filter chips, keyed by the css-key in _STATUS_META.
_CHIP_LABEL = {
    "manual": "Needs manual",
    "auto": "Auto-taggable",
    "go": "Good to go",
    "pending": "Pending",
}

# Inlined vanilla navigation: live search, status filter chips, click/keyboard
# sort. No dependencies; the report stays a single standalone file and works
# offline. Sort headers are keyboard-operable and expose aria-sort; filter chips
# expose aria-pressed; the result count is an aria-live region.
_SCRIPT = """
(function(){
  var q=document.getElementById('q'),
      chips=document.querySelectorAll('.chip'),
      sections=document.querySelectorAll('section.status'),
      countEl=document.getElementById('count'),
      active='all';
  function apply(){
    var term=(q?q.value:'').trim().toLowerCase(), visible=0;
    sections.forEach(function(sec){
      var on=(active==='all'||sec.getAttribute('data-status')===active), n=0;
      if(on){
        sec.querySelectorAll('tbody tr').forEach(function(tr){
          var hit=!term||(tr.getAttribute('data-search')||'').indexOf(term)>-1;
          tr.style.display=hit?'':'none';
          if(hit){n++;visible++;if(tr.cells[0])tr.cells[0].textContent=n;}
        });
      }
      sec.style.display=(on&&n>0)?'':'none';
    });
    if(countEl)countEl.textContent=visible+' shown';
  }
  if(q)q.addEventListener('input',apply);
  chips.forEach(function(c){
    c.addEventListener('click',function(){
      chips.forEach(function(x){x.classList.remove('active');x.setAttribute('aria-pressed','false');});
      c.classList.add('active');c.setAttribute('aria-pressed','true');
      active=c.getAttribute('data-filter');apply();
    });
  });
  function sortBy(th){
    var tbl=th.closest('table'), tb=tbl?tbl.tBodies[0]:null;
    if(!tb)return;
    var idx=Array.prototype.indexOf.call(th.parentNode.children,th),
        asc=th.getAttribute('aria-sort')!=='ascending',
        rows=Array.prototype.slice.call(tb.rows);
    rows.sort(function(a,b){
      var x=parseFloat((a.cells[idx]||{}).textContent)||0,
          y=parseFloat((b.cells[idx]||{}).textContent)||0;
      return asc?x-y:y-x;
    });
    rows.forEach(function(r){tb.appendChild(r);});
    tbl.querySelectorAll('th.sortable').forEach(function(o){o.setAttribute('aria-sort','none');});
    th.setAttribute('aria-sort',asc?'ascending':'descending');
    apply();
  }
  document.querySelectorAll('th.sortable').forEach(function(th){
    th.addEventListener('click',function(){sortBy(th);});
    th.addEventListener('keydown',function(e){
      if(e.key==='Enter'||e.key===' '){e.preventDefault();sortBy(th);}
    });
  });
  apply();
})();
"""


def _esc(value: object) -> str:
    return html.escape("" if value is None else str(value))


def _deschemed(url: str) -> str:
    for prefix in ("https://", "http://"):
        if url.startswith(prefix):
            return url[len(prefix) :]
    return url


def _file_href(name: str, folder: str) -> str:
    """URL-encoded relative href to a bundled file under ``folder`` (a subfolder
    of the report). Relative so it survives moving/zipping the report folder and
    never embeds an absolute local path."""
    return quote(f"{folder}/{name}", safe="/")


def _yn(value: object, *, good_is_true: bool = True) -> str:
    truthy = bool(value)
    good = truthy if good_is_true else not truthy
    cls = "yn-y" if good else "yn-n"
    return f'<span class="{cls}">{"Y" if truthy else "N"}</span>'


def _is_verified(row: dict) -> bool:
    return row.get("violations") is not None


def _source_badges(row: dict) -> list[str]:
    """Crawl-provenance flags (known even before verification)."""
    out: list[str] = []
    if row.get("offsite"):
        via = row.get("via_resolver")
        label = f"offsite:{_esc(via)}" if via else "offsite"
        out.append(f'<span class="flag src">{label}</span>')
    if row.get("archived"):
        out.append('<span class="flag src">archived</span>')
    if row.get("pdf_404"):
        out.append('<span class="flag bad404">404</span>')
    return out


def _verify_badges(row: dict) -> list[str]:
    """Verification-side content flags. Forms and tables have their own explicit
    columns, so they are not repeated here -- only image-only and complex-graphic
    (which have no dedicated column) render as badges."""
    out: list[str] = []
    if row.get("image_only"):
        out.append('<span class="flag img">image-only</span>')
    if row.get("complex_graphic"):
        out.append('<span class="flag cg">complex graphic</span>')
    return out


def _present_cell(value: object) -> str:
    """Explicit Yes/- cell for a structural feature (forms, tables). Neutral
    styling: presence is information, not inherently good or bad."""
    return '<span class="has">Yes</span>' if value else '<span class="hasno">-</span>'


def _notes_cell(row: dict, *, verify: bool) -> str:
    """Merged flags + triage reason for one PDF. Crawl flags show always; verify
    flags and the classification reason appear once the PDF has been verified."""
    badges = _source_badges(row) + (_verify_badges(row) if verify else [])
    reason = row.get("classification_reason") if verify else None
    parts: list[str] = []
    if badges:
        parts.append(f'<div class="badges">{", ".join(badges)}</div>')
    if reason:
        parts.append(f'<div class="reason">{_esc(reason)}</div>')
    return "".join(parts) or '<span class="dim">-</span>'


def _parent_cell(row: dict) -> str:
    """The page(s) the PDF was found on. With collapsed rows a PDF may be linked
    from many pages; show a representative one and note the rest (full list in the
    tooltip) so the link-graph multiplicity is visible without inflating the row."""
    parent = row.get("parent_url")
    if not parent:
        return '<span class="dim">-</span>'
    disp = _deschemed(str(parent))
    flag = ' <span class="flag bad404">404</span>' if row.get("parent_404") else ""
    refs = row.get("references") or 1
    more = ""
    if refs > 1:
        others = refs - 1
        all_pages = _esc(row.get("parent_urls") or parent)
        more = (
            f' <span class="dim" title="{all_pages}">(+{others} more '
            f'page{"s" if others != 1 else ""})</span>'
        )
    return f'<a href="{_esc(parent)}" title="{_esc(parent)}">{_esc(disp)}</a>{flag}{more}'


def _search_attr(row: dict, url: str) -> str:
    """Lowercased text (PDF URL + parent page + reason) backing the live filter."""
    parts = [
        _deschemed(url),
        _deschemed(str(row.get("parent_url"))) if row.get("parent_url") else "",
        str(row.get("classification_reason") or ""),
    ]
    return html.escape(" ".join(p for p in parts if p).lower(), quote=True)


def _row_html(row: dict, idx: int, file_links: dict[str, str] | None = None) -> str:
    url = row.get("pdf_url", "")
    disp = _deschemed(url)
    search = _search_attr(row, url)
    href = (file_links or {}).get(url)
    # Per-PDF aria-label so each otherwise-identical "Open saved copy" link has a
    # distinct accessible name.
    local = (
        f"<div class='localcopy'><a href='{_esc(href)}' "
        f"aria-label='Open saved local copy of {_esc(disp)}'>Open saved copy</a></div>"
        if href
        else ""
    )
    pdf = (
        f"<td class='url'><a href='{_esc(url)}' title='{_esc(url)}'>{_esc(disp)}</a>"
        f"{local}</td>"
    )
    found = f"<td class='url'>{_parent_cell(row)}</td>"
    if not _is_verified(row):
        # Pending: only the crawl-side facts (PDF, parent, source flags) are known.
        return (
            f"<tr data-search='{search}'>"
            f"<td class='num dim'>{idx}</td>{pdf}{found}"
            f"<td class='notes'>{_notes_cell(row, verify=False)}</td>"
            f"<td colspan='9' class='dim'>not yet verified</td></tr>"
        )

    viol = row.get("violations") or 0
    viol_cls = "num bad" if viol else "num"
    pages = row.get("page_count")
    return (
        f"<tr data-search='{search}'>"
        f"<td class='num dim'>{idx}</td>{pdf}{found}"
        f"<td class='notes'>{_notes_cell(row, verify=True)}</td>"
        f"<td>{_yn(row.get('tagged'))}</td>"
        f"<td>{_present_cell(row.get('has_form'))}</td>"
        f"<td>{_present_cell(row.get('has_table'))}</td>"
        f"<td class='{viol_cls}'>{viol}</td>"
        f"<td class='num'>{_esc(row.get('failed_checks') or 0)}</td>"
        f"<td class='num'>{_esc(pages) if pages is not None else '-'}</td>"
        f"<td>{_yn(row.get('title_set'))}</td>"
        f"<td>{_yn(row.get('language_set'))}</td>"
        f"<td>{_esc(row.get('text_type') or '-')}</td></tr>"
    )


def _section_html(
    meta: tuple[str, str, str, str], rows: list[dict], file_links: dict[str, str] | None = None
) -> str:
    _value, heading, css, blurb = meta
    if not rows:
        return ""
    ordered = sorted(rows, key=lambda r: (-(r.get("violations") or 0), r.get("pdf_url", "")))
    body = "".join(_row_html(r, i, file_links) for i, r in enumerate(ordered, 1))
    head = (
        "<thead><tr>"
        '<th class="num" scope="col">#</th>'
        '<th scope="col">PDF</th>'
        '<th scope="col">Found on</th>'
        '<th scope="col">Notes</th>'
        '<th scope="col">Tag</th>'
        '<th scope="col">Forms</th>'
        '<th scope="col">Tables</th>'
        '<th class="sortable" scope="col" tabindex="0" aria-sort="none">Viol</th>'
        '<th class="sortable" scope="col" tabindex="0" aria-sort="none">Failed</th>'
        '<th class="sortable" scope="col" tabindex="0" aria-sort="none">Pages</th>'
        '<th scope="col">Title</th>'
        '<th scope="col">Lang</th>'
        '<th scope="col">Text</th>'
        "</tr></thead>"
    )
    caption = f'<caption class="vh">{_esc(heading)}: {len(rows)} PDFs</caption>'
    return (
        f'<section class="status {css}" data-status="{css}">'
        f'<div class="status-head"><h2>{_esc(heading)}</h2>'
        f'<span class="count">{len(rows)}</span>'
        f'<span class="blurb">{_esc(blurb)}</span></div>'
        f"<table>{caption}{head}<tbody>{body}</tbody></table></section>"
    )


def _tiles_html(rows: list[dict], by_status: dict[str, list[dict]]) -> str:
    verified = sum(1 for r in rows if _is_verified(r))
    tiles = [
        ("", "Discovered", len(rows)),
        ("", "Verified", verified),
        ("go", "Good to go", len(by_status["good_to_go"])),
        ("auto", "Auto-taggable", len(by_status["fit_for_automated_tagging"])),
        ("manual", "Needs manual", len(by_status["needs_manual_remediation"])),
    ]
    return '<section class="tiles" aria-label="Summary">' + "".join(
        f'<div class="tile {cls}"><div class="n">{n}</div><div class="l">{_esc(label)}</div></div>'
        for cls, label, n in tiles
    ) + "</section>"


def _files_bar_html(files_dir: str, count: int) -> str:
    """Always-visible link to the curated remediation-files folder (rendered only
    when files were bundled). Outside ``.controls`` so it shows without JS."""
    return (
        '<p class="filesbar">&#128193; '
        f'<a href="{_esc(files_dir)}">Open remediation files folder</a> '
        f'<span class="dim">({count} file{"s" if count != 1 else ""}; '
        "local links open when this report is opened from disk)</span></p>"
    )


def _header_html(rows: list[dict]) -> str:
    sites = sorted({r.get("site") for r in rows if r.get("site")})
    site_label = sites[0] if len(sites) == 1 else f"{len(sites)} sites"
    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    owner = rows[0].get("owner") if rows else None
    responsible = rows[0].get("responsible") if rows else None
    meta = [f"Site <b>{_esc(site_label)}</b>", f"{len(rows)} PDFs", f"generated {generated}"]
    if owner:
        meta.append(f"owner <b>{_esc(owner)}</b>")
    if responsible:
        meta.append(f"responsible: {_esc(responsible)}")
    return (
        "<h1>PDF Accessibility Report</h1>"
        f'<div class="meta">{" &middot; ".join(meta)}</div>'
    )


def _controls_html() -> str:
    """Search box + status filter chips (driven by the inlined _SCRIPT)."""
    chips = (
        '<button type="button" class="chip active" data-filter="all" '
        'aria-pressed="true">All</button>'
    ) + "".join(
        f'<button type="button" class="chip" data-filter="{css}" aria-pressed="false">'
        f"{_esc(_CHIP_LABEL.get(css, css))}</button>"
        for _value, _heading, css, _blurb in _STATUS_META
    )
    return (
        '<div class="controls">'
        '<input id="q" class="search" type="search" '
        'placeholder="Filter by URL, parent page, or reason..." aria-label="Filter PDFs">'
        f'<div class="chips" role="group" aria-label="Filter by status">{chips}</div>'
        '<span id="count" class="count-vis" role="status" aria-live="polite"></span>'
        "</div>"
    )


def render_html(
    rows: list[dict],
    *,
    files_dir: str | None = None,
    file_links: dict[str, str] | None = None,
) -> str:
    """Render the joined rows into a complete standalone HTML document.

    ``file_links`` ({pdf_url: relative href}) and ``files_dir`` (relative href to
    the curated remediation folder) are populated by ``export_html`` when called
    with ``with_files=True``; both default to "no links" so existing callers are
    unaffected.
    """
    by_status: dict[str, list[dict]] = {value: [] for value, *_ in _STATUS_META}
    for row in rows:
        status = (row.get("classification") if _is_verified(row) else "pending") or "pending"
        by_status.setdefault(status, []).append(row)

    sections = "".join(
        _section_html(meta, by_status.get(meta[0], []), file_links) for meta in _STATUS_META
    )
    files_bar = _files_bar_html(files_dir, len(file_links or {})) if files_dir else ""
    site_title = ""
    sites = sorted({r.get("site") for r in rows if r.get("site")})
    if len(sites) == 1:
        site_title = f" - {_esc(sites[0])}"
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>PDF Accessibility Report{site_title}</title>"
        f"<style>{_CSS}</style>"
        "<script>document.documentElement.classList.add('js')</script>"
        "</head><body><div class='wrap'>"
        f"{_header_html(rows)}"
        f"{_tiles_html(rows, by_status)}"
        f"{files_bar}"
        f"{_controls_html()}"
        f"{sections}"
        "<footer>Generated by pdfscan. Status is a read-time heuristic "
        "(good_to_go / fit_for_automated_tagging / needs_manual_remediation) and is "
        "tunable via config/classification.yaml.</footer>"
        "</div>"
        f"<script>{_SCRIPT}</script>"
        "</body></html>"
    )


def export_html(
    rows: list[dict], out_path: str | os.PathLike, *, with_files: bool = False
) -> Path:
    """Write the standalone HTML report.

    With ``with_files=True``, the needs-remediation PDFs are copied into a
    human-named ``<site>_files/`` folder beside the report and linked per-row
    (plus a single "open folder" link). Default off so a plain export never
    duplicates the downloaded PDFs.
    """
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    files_dir: str | None = None
    file_links: dict[str, str] | None = None
    if with_files:
        sites = sorted({r.get("site") for r in rows if r.get("site")})
        folder = f"{sites[0]}_files" if len(sites) == 1 else "remediation_files"
        mapping = build_remediation_bundle(rows, out.parent / folder)
        if mapping:
            file_links = {url: _file_href(name, folder) for url, name in mapping.items()}
            files_dir = quote(f"{folder}/", safe="/")
    out.write_text(
        render_html(rows, files_dir=files_dir, file_links=file_links), encoding="utf-8"
    )
    return out
