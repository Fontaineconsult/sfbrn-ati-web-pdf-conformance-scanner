"""`pdfscan _shell` -- the interactive, session-scoped menu shell.

This is the hidden entry the per-session launcher (``pdfscan-shell.cmd``, written
into each workspace by :func:`pdfscan.config.write_session_launcher`) invokes. The
launcher sets ``PDFSCAN_SESSION_ROOT`` to its own folder, so by the time the root
callback has run, ``ctx.obj`` is already a :class:`~pdfscan.config.Settings`
scoped to *this* session -- every command run from the menu, and every subprocess
it spawns, targets that session's database and folders.

Navigation is built by introspecting the live Typer/Click command tree
(``typer.main.get_command``), so it stays in sync automatically as commands are
added. The user arrows through the command tree, drilling into sub-apps; choosing
a command opens an auto-generated form (one prompt per option/argument); the
assembled command is then executed in a **subprocess** (``python -m pdfscan ...``).
Subprocess execution is deliberate: it isolates per-command global state and side-
steps Scrapy's non-restartable Twisted reactor, so e.g. ``crawl`` can be run more
than once in a single shell session.
"""

from __future__ import annotations

import os
import subprocess
import sys

import questionary
import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from typer.main import get_command

# One rich Console drives all the shell's chrome -- the same library the rest of
# the CLI (cli.status / cli.evaluate) uses, so the look matches. The interactive
# menus are drawn by questionary/prompt_toolkit (rich has no arrow-key selector),
# so they are colour-matched to the same palette via _QSTYLE below.
console = Console()

# questionary theme tuned to the CLI's palette: cyan accents (pointer/highlight),
# green for confirmed answers, dim grey for hints. Uses ANSI colour names so it
# follows the terminal's own theme, exactly like rich's [cyan]/[green]/[dim].
_QSTYLE = questionary.Style(
    [
        ("qmark", "fg:ansicyan bold"),
        ("question", "bold"),
        ("answer", "fg:ansigreen bold"),
        ("pointer", "fg:ansicyan bold"),
        ("highlighted", "fg:ansicyan bold"),
        ("selected", "fg:ansigreen"),
        ("instruction", "fg:ansibrightblack"),
        ("disabled", "fg:ansibrightblack italic"),
    ]
)
_POINTER = "❯"  # heavy right-pointing angle (questionary pointer)

# BOM + zero-width marks Windows stdin/clipboard can inject; mirrors cli.init.
_INVISIBLE = {c: None for c in (0xFEFF, 0x200B, 0x200C, 0x200D, 0x2060)}


def _clean(text: str) -> str:
    """Strip surrounding whitespace and any BOM/zero-width marks."""
    return text.translate(_INVISIBLE).strip()


def _help1(command) -> str:
    """First line of a command's help, if any."""
    return (command.help or "").strip().splitlines()[0] if command.help else ""


def _is_group(command) -> bool:
    return hasattr(command, "commands")


def _visible_children(group) -> list[tuple[str, object, bool]]:
    """Sorted ``(name, command, is_group)`` for a group, skipping hidden / ``_shell``."""
    out: list[tuple[str, object, bool]] = []
    for name in sorted(group.commands):
        cmd = group.commands[name]
        if name == "_shell" or getattr(cmd, "hidden", False):
            continue
        out.append((name, cmd, _is_group(cmd)))
    return out


def _ask_select(message: str, choices: list, default=None):
    """`questionary.select`, themed, with type-to-filter where supported."""
    common = dict(choices=choices, default=default, qmark="", pointer=_POINTER, style=_QSTYLE)
    try:
        return questionary.select(message, use_search_filter=True, use_jk_keys=False, **common).ask()
    except TypeError:  # older questionary without search-filter kwargs
        return questionary.select(message, **common).ask()


# Thin wrappers around questionary's free-text widgets -- single seams the tests
# stub out, and the only place the theme is applied. Each returns the raw answer
# (``str`` / ``bool``) or ``None`` when the user aborts (Ctrl-C / Esc).
def _text(message: str, default: str = "") -> str | None:
    return questionary.text(message, default=default, qmark="", style=_QSTYLE).ask()


def _path(message: str, default: str = "") -> str | None:
    return questionary.path(message, default=default, qmark="", style=_QSTYLE).ask()


def _confirm(message: str, default: bool) -> bool | None:
    return questionary.confirm(message, default=default, qmark="", style=_QSTYLE).ask()


# -- banner -------------------------------------------------------------------
def _session_label(settings, paths) -> str:
    """Friendly session name. Falls back to matching the scoped root against the
    registry, so a launcher that scopes by ``PDFSCAN_SESSION_ROOT`` (no name) still
    shows e.g. ``sfstate`` rather than ``(ad-hoc workspace)``."""
    if paths.get("session"):
        return paths["session"]
    root = paths.get("output_root")
    if root:
        try:
            from pathlib import Path

            from pdfscan.config import load_sessions

            rp = Path(root).resolve()
            for rec in load_sessions().list():
                if rec.root.resolve() == rp:
                    return rec.name
        except Exception:  # registry unreadable -> just fall through
            pass
    return "(ad-hoc workspace)"


def _print_banner(settings) -> None:
    paths = settings.output_paths()
    name = _session_label(settings, paths)
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="cyan", justify="right")
    grid.add_column(overflow="fold")
    grid.add_row("session", f"[bold green]{name}[/]")
    grid.add_row("workspace", str(paths.get("output_root") or settings.base_dir))
    grid.add_row("database", str(paths["database"]))
    grid.add_row("exports", str(paths["exports"]))
    grid.add_row("remediation", str(paths["remediation"]))
    try:
        from pdfscan.service import ScannerService

        n_sites = len(ScannerService(settings).list_sites())
        grid.add_row("sites", f"{n_sites} configured")
    except Exception:  # cosmetic only -- a fresh/un-migrated DB must not break the banner
        pass
    console.print()
    console.print(
        Panel(grid, title="[bold]pdfscan interactive shell[/]", border_style="cyan", expand=False)
    )
    console.print(
        "  [dim]Arrow keys move · Enter selects · type to filter · Ctrl-C goes back/quits.[/]\n"
    )


def _print_paths(settings) -> None:
    paths = settings.output_paths()
    table = Table(title="Output paths", header_style="bold", expand=False)
    table.add_column("output", style="cyan")
    table.add_column("location", overflow="fold")
    if paths.get("session"):
        table.add_row("session", f"[green]{paths['session']}[/]")
    table.add_row("output_root", str(paths["output_root"] or f"(project root: {settings.base_dir})"))
    for key in ("database", "exports", "remediation", "scratch", "verapdf"):
        table.add_row(key, str(paths[key]))
    console.print()
    console.print(table)
    console.print()


# -- navigation ---------------------------------------------------------------
def _navigate(root_group):
    """Drive the menu tree. Returns ('command', (cmd, path)), ('paths', None), or None (quit)."""
    stack: list[tuple[str, object]] = [("", root_group)]
    while True:
        crumb = " / ".join(p for p, _ in stack if p) or "(root)"
        _, group = stack[-1]

        choices: list = []
        for name, cmd, is_group in _visible_children(group):
            label = f"{name + ' >':<16}" if is_group else f"{name:<16}"
            choices.append(questionary.Choice(title=f"{label}{_help1(cmd)}", value=("cmd", name, cmd, is_group)))
        if len(stack) > 1:
            choices.append(questionary.Choice(title="(back)", value=("back",)))
        else:
            choices.append(questionary.Choice(title="(show paths)", value=("paths",)))
            choices.append(questionary.Choice(title="(quit)", value=("quit",)))

        sel = _ask_select(f"pdfscan : {crumb}", choices)
        if sel is None:  # Ctrl-C / Esc
            if len(stack) > 1:
                stack.pop()
                continue
            return None
        kind = sel[0]
        if kind == "back":
            stack.pop()
            continue
        if kind == "paths":
            return ("paths", None)
        if kind == "quit":
            return None
        # kind == "cmd"
        _, name, cmd, is_group = sel
        if is_group:
            stack.append((name, cmd))
            continue
        path = [p for p, _ in stack if p] + [name]
        return ("command", (cmd, path))


# -- form building ------------------------------------------------------------
def _default_str(default) -> str:
    """Render a param default for display (enum -> its value)."""
    if default is None:
        return ""
    return str(getattr(default, "value", default))


def _prompt_argument(param) -> str | None:
    """Prompt for a positional argument. Returns the value, "" to omit, or None (cancel)."""
    suffix = "(required)" if param.required else "(optional - blank to skip)"
    is_path = getattr(param.type, "name", None) == "path"
    ask = _path if is_path else _text
    while True:
        ans = ask(f"{param.name}  {suffix}")
        if ans is None:
            return None
        ans = _clean(ans)
        if ans == "" and param.required:
            console.print("  [yellow](this argument is required)[/]")
            continue
        return ans


def _prompt_option(param) -> list[str] | None:
    """Prompt for a single option. Returns argv tokens (possibly empty), or None (cancel)."""
    flag = param.opts[0]
    neg = param.secondary_opts[0] if param.secondary_opts else None
    label = f"{flag}  {_help1_param(param)}".rstrip()
    default = param.default

    # Choice / enum -> select
    choices = list(getattr(param.type, "choices", []) or [])
    if choices:
        dstr = _default_str(default)
        ans = _ask_select(label, choices, default=dstr if dstr in choices else None)
        if ans is None:
            return None
        return [] if ans == dstr else [flag, ans]

    # Boolean flag
    if getattr(param, "is_flag", False):
        if neg and default is None:  # tri-state --x/--no-x with no default
            ans = _ask_select(label, ["leave unset", "yes", "no"], default="leave unset")
            if ans is None:
                return None
            if ans == "yes":
                return [flag]
            if ans == "no":
                return [neg]
            return []
        ans = _confirm(label, default=bool(default))
        if ans is None:
            return None
        if ans == bool(default):
            return []  # unchanged from default
        if ans:
            return [flag]
        return [neg] if neg else []

    # Repeatable option (multiple=True)
    if param.multiple:
        hint = _help1_param(param)
        console.print(f"  [cyan]{flag}[/]{('  [dim]' + hint + '[/]') if hint else ''}")
        req = "[at least one required]" if param.required else "(blank to finish)"
        console.print(f"    [dim]enter values one per line {req}[/]")
        values: list[str] = []
        while True:
            v = _text(f"  {flag} value")
            if v is None:
                return None
            v = _clean(v)
            if v == "":
                if not values and param.required:
                    console.print("    [yellow](at least one value is required)[/]")
                    continue
                break
            values.append(v)
        tokens: list[str] = []
        for v in values:
            tokens += [flag, v]
        return tokens

    # Plain value option (text / int / float / path)
    is_path = getattr(param.type, "name", None) == "path"
    ask = _path if is_path else _text
    dstr = _default_str(default)
    while True:
        ans = ask(label, default=dstr)
        if ans is None:
            return None
        ans = _clean(ans)
        if ans == "":
            if param.required:
                console.print("  [yellow](this option is required)[/]")
                continue
            return []
        if ans == dstr and not param.required:
            return []  # unchanged from default -> omit
        return [flag, ans]


def _help1_param(param) -> str:
    return (param.help or "").strip().splitlines()[0] if getattr(param, "help", None) else ""


def _build_form(command, path: list[str]) -> list[str] | None:
    """Prompt for every param of ``command``; return full argv or None if cancelled."""
    console.print(f"\n[bold cyan]{_POINTER}[/] [bold]{' '.join(path)}[/]  [dim]{_help1(command)}[/]")
    console.print("  [dim](Ctrl-C cancels and returns to the menu)[/]")
    positional: list[str] = []
    options: list[str] = []
    for param in command.params:
        if param.name == "help" or getattr(param, "hidden", False):
            continue
        if param.param_type_name == "argument":
            val = _prompt_argument(param)
            if val is None:
                return None
            if val != "":
                positional.append(val)
        else:
            tokens = _prompt_option(param)
            if tokens is None:
                return None
            options.extend(tokens)
    return [*path, *positional, *options]


# -- execution ----------------------------------------------------------------
def _execute(argv: list[str]) -> None:
    """Run ``python -m pdfscan <argv>`` in a subprocess, inheriting the scoped env/stdio."""
    console.print(f"\n[bold]$ pdfscan[/] [cyan]{' '.join(argv)}[/]")
    console.rule(style="cyan")
    try:
        result = subprocess.run([sys.executable, "-m", "pdfscan", *argv], env=os.environ.copy())
        code = result.returncode
    except KeyboardInterrupt:
        console.print("\n[yellow](interrupted)[/]")
        return
    if code == 0:
        console.rule("[green]done[/]", style="green")
    else:
        console.rule(f"[red]exited with code {code}[/]", style="red")


# -- entry --------------------------------------------------------------------
def shell_entry(ctx: typer.Context) -> None:
    """Open the interactive, session-scoped menu shell (hidden command ``_shell``)."""
    settings = ctx.obj  # already session-scoped by the root callback
    if not sys.stdin.isatty():
        typer.echo(
            "pdfscan shell needs an interactive terminal. "
            "Launch it from a console (e.g. double-click pdfscan-shell.cmd in the "
            "session folder) rather than from a pipe or non-interactive run."
        )
        raise typer.Exit(code=1)

    # Belt-and-suspenders for legacy consoles: make stdout UTF-8 so the rich
    # glyphs never raise/garble even if the launcher's chcp was bypassed.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

    # Lazy import avoids the cli.app <-> cli.shell circular import at module load.
    from pdfscan.cli.app import app

    root_group = get_command(app)
    _print_banner(settings)

    while True:
        try:
            action = _navigate(root_group)
        except KeyboardInterrupt:
            action = None
        if action is None:
            console.print("[dim]Goodbye.[/]")
            return
        kind, payload = action
        if kind == "paths":
            _print_paths(settings)
            continue
        command, path = payload
        argv = _build_form(command, path)
        if argv is None:
            console.print("  [dim](cancelled)[/]")
            continue
        _execute(argv)
        _text("Press Enter to return to the menu")
