"""
AppUI — full-screen terminal interface for livehives.

Normal mode:
  ┌──────────────────────────────────────────────────┐
  │  ◆ livehives  [hive]  \\path  [HH:MM]            │
  ├──────────────────────────────────────────────────┤
  │  [scrollable command log]                        │
  │──────────────────────────────────────────────────│
  │  > _                                             │
  │──────────────────────────────────────────────────│
  │  enter cmd  alt+enter force  ↑↓ hist  pgup/dn    │
  └──────────────────────────────────────────────────┘

Editor mode (report):
  ┌──────────────────────────────────────────────────┐
  │  ◆ livehives — editor  /tmp/livehives_report_…   │
  │──────────────────────────────────────────────────│
  │  [multiline markdown editor]                     │
  │──────────────────────────────────────────────────│
  │  ^S salvar  ^C copiar  ^V colar  shift+del linha  ^X sair │
  └──────────────────────────────────────────────────┘
"""

from __future__ import annotations

import asyncio
import shutil
import threading as _threading
import time as _time
from datetime import datetime
from typing import List, Optional, Tuple

from prompt_toolkit import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import (
    ConditionalContainer, DynamicContainer, Float, FloatContainer,
    HSplit, VSplit, Window,
)
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension as D
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.lexers import SimpleLexer

from .browser  import BrowseState
from .hexdump  import HexDumpState
from .commands import COMMANDS, Command, lookup
import re as _fre
from .hive     import HiveError, HiveManager, SearchHit, SubkeyInfo
from .report   import ReportBuffer
from .theme    import PT_STYLE

try:
    import pyperclip as _pyperclip
    _CLIPBOARD = True
except ImportError:
    _CLIPBOARD = False

VERSION = "1.0.0"

Frags     = List[Tuple[str, str]]
FragsLine = List[Frags]


# ── Command completer ──────────────────────────────────────────────────────────

class CommandCompleter(Completer):
    """
    • First word          → command names / aliases
    • cd / show <partial> → hierarchical registry path completion
    """

    def __init__(self, hive: HiveManager):
        self._hive = hive

    def get_completions(self, document: Document, event: CompleteEvent):
        text = document.text_before_cursor.lstrip()
        tokens = text.split()

        if len(tokens) == 0 or (len(tokens) == 1 and not text.endswith(" ")):
            partial = tokens[0] if tokens else ""
            for cmd in COMMANDS:
                for candidate in [cmd.name] + cmd.aliases:
                    if candidate.startswith(partial.lower()):
                        yield Completion(
                            candidate,
                            start_position=-len(partial),
                            display=FormattedText([
                                ("class:completion-name", candidate),
                                ("class:completion-sep",  "  "),
                                ("class:completion-desc", cmd.description),
                            ]) if candidate == cmd.name else candidate,
                            display_meta=cmd.description if candidate == cmd.name
                                         else f"alias for '{cmd.name}'",
                        )
            return

        cmd0 = tokens[0].lower()

        if cmd0 == "load":
            if len(tokens) > 1:
                partial_path = tokens[1]
            elif text.endswith(" "):
                partial_path = ""
            else:
                return
            yield from self._fs_completions(partial_path)
            return

        if cmd0 not in ("cd", "show") or not self._hive.loaded:
            return

        if len(tokens) > 1:
            partial_path = tokens[1]
        elif text.endswith(" "):
            partial_path = ""
        else:
            return

        yield from self._path_completions(partial_path)

    def _path_completions(self, partial_path: str):
        if "/" in partial_path:
            last_slash = partial_path.rfind("/")
            parent_str = partial_path[:last_slash]
            prefix     = partial_path[last_slash + 1:]
        else:
            parent_str = ""
            prefix     = partial_path

        try:
            parent_parts = (
                self._hive._resolve(parent_str) if parent_str
                else list(self._hive._parts)
            )
            subkeys = self._hive.subkeys_at(parent_parts)
        except HiveError:
            return

        prefix_lower = prefix.lower()
        for sk in subkeys:
            if not sk.name.lower().startswith(prefix_lower):
                continue
            full = (parent_str + "/" + sk.name) if parent_str else sk.name
            if sk.has_children:
                full += "/"
            yield Completion(
                full,
                start_position=-len(partial_path),
                display=FormattedText([
                    ("class:completion-name", sk.name + ("/" if sk.has_children else "")),
                    ("class:completion-sep",  "  "),
                    ("class:completion-desc", sk.ts_str),
                ]),
            )

    def _fs_completions(self, partial_path: str):
        import os
        from pathlib import Path

        # Split into directory part and name prefix
        if partial_path:
            p = Path(partial_path)
            # If partial_path ends with a separator, list that directory
            if partial_path.endswith(("/", os.sep)):
                parent = p
                prefix = ""
            else:
                parent = p.parent
                prefix = p.name
        else:
            parent = Path(".")
            prefix = ""

        try:
            entries = sorted(parent.iterdir(), key=lambda e: (e.is_file(), e.name.lower()))
        except (PermissionError, FileNotFoundError, OSError):
            return

        # Directory prefix to preserve (everything up to and including the last /)
        sep_idx    = max(partial_path.rfind("/"), partial_path.rfind(os.sep))
        dir_prefix = partial_path[:sep_idx + 1] if sep_idx >= 0 else ""

        prefix_lower = prefix.lower()
        for entry in entries:
            if not entry.name.lower().startswith(prefix_lower):
                continue
            is_dir = entry.is_dir()
            full   = dir_prefix + entry.name + ("/" if is_dir else "")

            yield Completion(
                full,
                start_position=-len(partial_path),
                display=FormattedText([
                    ("class:completion-name", entry.name + ("/" if is_dir else "")),
                ]),
                display_meta="dir" if is_dir else entry.suffix or "file",
            )


# ── ResultPagerState ──────────────────────────────────────────────────────────

class ResultPagerState:
    """
    Fullscreen scrollable pager for search results.

    Supports streaming: a background thread may call append() and set_title()
    while render() is called from the main thread.  Python's GIL makes list
    appends safe without an explicit lock for this read/append pattern.
    """

    _S_HEADER = "class:header-logo"
    _S_SEP    = "class:msg-sep"
    _S_KEY    = "class:status-key"
    _S_LABEL  = "class:status-label"
    _S_SPIN   = "class:msg-warn"

    _SPINNER  = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, title: str, initial_lines: Optional[List[Frags]] = None):
        self._title   = title
        self._lines:  List[Frags] = list(initial_lines) if initial_lines else []
        self._done    = initial_lines is not None   # batch callers pass initial_lines
        self._offset  = 0
        self._spin_i  = 0

    # ── called from worker thread ─────────────────────────────────────────────

    def append(self, line: Frags) -> None:
        self._lines.append(line)

    def set_title(self, title: str) -> None:
        self._title = title

    def set_done(self) -> None:
        self._done = True

    # ── navigation (main thread) ──────────────────────────────────────────────

    def scroll_up(self):
        if self._offset > 0:
            self._offset -= 1

    def scroll_down(self):
        if self._offset < max(0, len(self._lines) - 1):
            self._offset += 1

    def page_up(self, n: int = 10):
        self._offset = max(0, self._offset - n)

    def page_down(self, n: int = 10):
        self._offset = min(max(0, len(self._lines) - 1), self._offset + n)

    # ── render (main thread) ──────────────────────────────────────────────────

    def render(self, width: int, height: int) -> List[Frags]:
        lines: List[Frags] = []
        total  = len(self._lines)   # snapshot; worker may append after this
        list_h = height - 4         # header(2) + footer_sep(1) + footer(1)

        # spinner / done indicator
        if not self._done:
            self._spin_i = (self._spin_i + 1) % len(self._SPINNER)
            spin = self._SPINNER[self._spin_i]
        else:
            spin = "✓"

        title = f"{spin} {self._title}"
        if len(title) > width - 4:
            title = "..." + title[-(width - 7):]
        lines.append([(self._S_HEADER, f"  {title}")])
        lines.append([(self._S_SEP, "  " + "─" * (width - 4))])

        # body — read a snapshot slice (safe with GIL)
        self._offset = max(0, min(self._offset, max(0, total - list_h)))
        for row in self._lines[self._offset: self._offset + list_h]:
            lines.append(row)

        while len(lines) < 2 + list_h:
            lines.append([("", "")])

        # footer
        shown_end = min(self._offset + list_h, total)
        pct = int(100 * shown_end / total) if total else 100
        pct = min(pct, 100)
        lines.append([(self._S_SEP, "  " + "─" * (width - 4))])
        lines.append([
            (self._S_KEY,   " ↑↓"),      (self._S_LABEL, " rolar  "),
            (self._S_KEY,   "PgUp/Dn"),  (self._S_LABEL, " página  "),
            (self._S_KEY,   "backspace"), (self._S_LABEL, " sair  "),
            (self._S_LABEL, f"  {self._offset + 1 if total else 0}–{shown_end}/{total}  {pct}%"),
        ])
        return lines


# ── ConversationFramebuffer ────────────────────────────────────────────────────

class ConversationFramebuffer:
    """Scrollable log of command invocations and their outputs."""

    def __init__(self):
        self._lines: List[Frags] = []
        self._scroll  = 0
        self._width   = 80
        self._height  = 20
        self._browser:  Optional[BrowseState]      = None
        self._hexdump:  Optional[HexDumpState]     = None
        self._pager:    Optional[ResultPagerState]  = None

    def resize(self, width: int, height: int):
        self._width  = width
        self._height = height

    def clear(self):
        self._lines.clear()
        self._scroll   = 0
        self._browser  = None
        self._hexdump  = None
        self._pager    = None

    # ── browse mode ───────────────────────────────────────────────────────────

    def enter_browse(self, state: BrowseState):
        self._browser = state

    def exit_browse(self):
        self._browser = None

    @property
    def browsing(self) -> bool:
        return self._browser is not None

    # ── hexdump mode ──────────────────────────────────────────────────────────

    def enter_hexdump(self, state: HexDumpState):
        self._hexdump = state

    def exit_hexdump(self):
        self._hexdump = None

    @property
    def hexdumping(self) -> bool:
        return self._hexdump is not None

    # ── pager mode ────────────────────────────────────────────────────────────

    def enter_pager(self, state: ResultPagerState):
        self._pager = state

    def exit_pager(self):
        self._pager = None

    @property
    def paging(self) -> bool:
        return self._pager is not None

    # ── write API ─────────────────────────────────────────────────────────────

    def push_log_entry(self, cmd_text: str, output: List[Frags], success: bool = True):
        ts      = datetime.now().strftime("%H:%M")
        dot_cls = "class:msg-success" if success else "class:msg-error"
        batch: List[Frags] = []
        batch.append([
            (dot_cls,         "  ●"),
            ("class:msg-text", f"  {cmd_text}"),
            ("class:msg-sep",  f"  {ts}"),
        ])
        for frags in output:
            batch.append([("", "  ")] + frags)
        batch.append([("", "")])
        self._lines.extend(batch)

    def push_notice(self, text: str, style: str = "class:msg-sep"):
        self._lines.append([(style, f"  {text}")])

    def push_welcome(self, title: str, version: str):
        self._lines.append([("", "")])
        self._lines.append([
            ("class:header-logo", f"  ◆ {title}"),
            ("class:header-cost", f"  v{version}"),
        ])
        self._lines.append([("", "")])
        self._lines.append([("class:msg-sep",
            "  Comandos: load  cd  show  report  help  exit")])
        self._lines.append([("", "")])

    # ── scroll ────────────────────────────────────────────────────────────────

    def scroll_up(self, n: int = 3):
        max_off = max(0, len(self._lines) - self._height)
        self._scroll = min(self._scroll + n, max_off)

    def scroll_down(self, n: int = 3):
        self._scroll = max(0, self._scroll - n)

    def scroll_top(self):
        self._scroll = max(0, len(self._lines) - self._height)

    def scroll_bottom(self):
        self._scroll = 0

    # ── render ────────────────────────────────────────────────────────────────

    def render(self) -> FormattedText:
        w, h_term = shutil.get_terminal_size((80, 24))
        self._width  = w
        self._height = max(1, h_term - 5)
        h = self._height

        if self._browser:
            lines = self._browser.render(self._width, h)
        elif self._hexdump:
            lines = self._hexdump.render(self._width, h)
        elif self._pager:
            lines = self._pager.render(self._width, h)
        else:
            total = len(self._lines)
            start = max(0, total - h - self._scroll)
            lines = self._lines[start: start + h]

        frags: List[Tuple[str, str]] = []
        for i, line in enumerate(lines):
            if i > 0:
                frags.append(("", "\n"))
            frags.extend(line) if line else frags.append(("", " "))

        for _ in range(h - len(lines)):
            frags.append(("", "\n "))

        return FormattedText(frags)


# ── Static UI controls ─────────────────────────────────────────────────────────

def _border_ctrl() -> FormattedTextControl:
    def _t() -> FormattedText:
        w, _ = shutil.get_terminal_size((80, 24))
        return FormattedText([("class:input-border", "─" * (w - 1))])
    return FormattedTextControl(text=_t, focusable=False)


def _header_ctrl(hive: HiveManager, title: str) -> FormattedTextControl:
    def _t() -> FormattedText:
        ts = datetime.now().strftime("%H:%M")
        frags: List[Tuple[str, str]] = [("class:header-logo", f" ◆ {title}")]
        if hive.loaded:
            frags += [
                ("class:msg-sep",      "  ·  "),
                ("class:header-model", hive.hive_name),
                ("class:msg-sep",      "  "),
                ("class:header-cost",  hive.current_path),
            ]
        frags += [("class:msg-sep", f"  [{ts}]")]
        return FormattedText(frags)
    return FormattedTextControl(text=_t, focusable=False)


def _status_ctrl(browse_flag: dict) -> FormattedTextControl:
    normal = [
        ("class:status-key",   "enter"),     ("class:status-label", " cmd  "),
        ("class:status-key",   "alt+enter"), ("class:status-label", " forçar  "),
        ("class:status-key",   "↑↓"),        ("class:status-label", " hist  "),
        ("class:status-key",   "pgup/dn"),   ("class:status-label", " scroll  "),
        ("class:status-key",   "ctrl+c"),    ("class:status-label", " sair"),
    ]
    browse = [
        ("class:status-key",   "↑↓"),        ("class:status-label", " navegar  "),
        ("class:status-key",   "espaço"),    ("class:status-label", " entrar  "),
        ("class:status-key",   "enter"),     ("class:status-label", " confirmar  "),
        ("class:status-key",   "backspace"), ("class:status-label", " voltar"),
    ]
    def _t() -> FormattedText:
        pairs = browse if browse_flag["on"] else normal
        return FormattedText([("class:status-label", " ")] + pairs)
    return FormattedTextControl(text=_t, focusable=False)


def _prompt_ctrl(browse_flag: dict, hexdump_flag: dict) -> FormattedTextControl:
    def _t() -> FormattedText:
        if browse_flag["on"]:
            label = " B "
        elif hexdump_flag["on"]:
            label = " / "
        else:
            label = " > "
        return FormattedText([("class:input-prompt", label)])
    return FormattedTextControl(text=_t, focusable=False)


# ── Filter state ──────────────────────────────────────────────────────────────

class FilterState:
    """Persistent filter applied to show output and the cd browser."""

    def __init__(
        self,
        kind:    str,
        pattern: Optional[str]   = None,
        start:   Optional[datetime] = None,
        end:     Optional[datetime] = None,
    ):
        self.kind    = kind     # "grep" | "search" | "timeline"
        self.pattern = pattern
        self.start   = start
        self.end     = end
        self._rx = _fre.compile(pattern, _fre.IGNORECASE) if pattern else None

    # ── label shown in header ─────────────────────────────────────────────────

    def label(self) -> str:
        if self.kind in ("grep", "search"):
            return f"{self.kind}:{self.pattern}"
        parts = []
        if self.start:
            parts.append(self.start.strftime("%d/%m/%Y %H:%M"))
        if self.end:
            parts.append(self.end.strftime("%d/%m/%Y %H:%M"))
        return "timeline:" + "→".join(parts)

    # ── value-level matching ──────────────────────────────────────────────────

    def value_matches(self, name: str, value_str: str) -> bool:
        if self._rx is None:
            return True
        # both grep and search match on value name or data
        return bool(self._rx.search(name) or self._rx.search(value_str))

    # ── subkey-level matching (for browser filter_fn) ─────────────────────────

    def subkey_filter(self, items: "List[SubkeyInfo]") -> "List[SubkeyInfo]":
        if self.kind == "timeline":
            return [sk for sk in items if self._ts_ok(sk.timestamp)]
        if self.kind == "search" and self._rx:
            return [sk for sk in items if self._rx.search(sk.name)]
        return items  # grep: can't pre-filter without loading values

    def _ts_ok(self, ts: Optional[datetime]) -> bool:
        if ts is None:
            return False
        if self.start and ts < self.start:
            return False
        if self.end and ts > self.end:
            return False
        return True

    def key_ts_matches(self, ts: Optional[datetime]) -> bool:
        if self.kind != "timeline":
            return True
        return self._ts_ok(ts)


# ── Timeline argument parser ───────────────────────────────────────────────────

def _parse_timeline_arg(arg: str) -> Tuple[Optional[datetime], Optional[datetime], int]:
    """
    Parse timeline argument. Returns (start, end, limit).
    Accepted forms:
      <empty>                              → last 20 keys
      <n>                                 → last n keys
      DD/MM/YYYY                          → whole day
      DD/MM/YYYY HH:MM-HH:MM             → single day, time window
      DD/MM/YYYY-DD/MM/YYYY              → date range, full days
      DD/MM/YYYY-DD/MM/YYYY HH:MM-HH:MM  → date range + time window
    """
    import re as _re2

    arg = arg.strip()
    if not arg:
        return None, None, 20
    if arg.isdigit():
        return None, None, int(arg)

    D = r'\d{2}/\d{2}/\d{4}'
    T = r'\d{2}:\d{2}'

    from datetime import timezone as _tz

    def pd(s: str) -> datetime:
        return datetime.strptime(s, "%d/%m/%Y").replace(tzinfo=_tz.utc)

    def pt(s: str) -> Tuple[int, int]:
        t = datetime.strptime(s, "%H:%M")
        return t.hour, t.minute

    def combine(base: datetime, hm: Tuple[int, int]) -> datetime:
        return base.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0, tzinfo=_tz.utc)

    def end_of_day(base: datetime) -> datetime:
        return base.replace(hour=23, minute=59, second=59, microsecond=999999, tzinfo=_tz.utc)

    # DD/MM/YYYY-DD/MM/YYYY HH:MM-HH:MM
    m = _re2.fullmatch(rf'({D})-({D})\s+({T})-({T})', arg)
    if m:
        return (combine(pd(m.group(1)), pt(m.group(3))),
                combine(pd(m.group(2)), pt(m.group(4))), 0)

    # DD/MM/YYYY-DD/MM/YYYY
    m = _re2.fullmatch(rf'({D})-({D})', arg)
    if m:
        return pd(m.group(1)), end_of_day(pd(m.group(2))), 0

    # DD/MM/YYYY HH:MM-HH:MM
    m = _re2.fullmatch(rf'({D})\s+({T})-({T})', arg)
    if m:
        base = pd(m.group(1))
        return combine(base, pt(m.group(2))), combine(base, pt(m.group(3))), 0

    # DD/MM/YYYY
    m = _re2.fullmatch(rf'({D})', arg)
    if m:
        base = pd(m.group(1))
        return base, end_of_day(base), 0

    raise ValueError(
        f"Formato inválido: '{arg}'\n"
        "  Aceito: DD/MM/YYYY  |  DD/MM/YYYY HH:MM-HH:MM  |  "
        "DD/MM/YYYY-DD/MM/YYYY  |  DD/MM/YYYY-DD/MM/YYYY HH:MM-HH:MM"
    )


# ── AppUI ──────────────────────────────────────────────────────────────────────

class AppUI:
    def __init__(self, title: str = "livehives"):
        self.title         = title
        self._hive         = HiveManager()
        self._report       = ReportBuffer()
        self._fb           = ConversationFramebuffer()
        self._app:          Optional[Application] = None
        self._editor_mode   = False
        self._editor_status = ""
        self._browse_flag   = {"on": False}
        self._hexdump_flag  = {"on": False}
        self._filter:       Optional[FilterState] = None
        self._build_app()

    # ── public API ─────────────────────────────────────────────────────────────

    def push_notice(self, text: str, style: str = "class:msg-sep"):
        self._fb.push_notice(text, style)
        if self._app:
            self._app.invalidate()

    def set_loading(self, state: bool):
        self._loading = state
        if self._app:
            self._app.invalidate()

    # ── app builder ────────────────────────────────────────────────────────────

    def _build_app(self):
        self._loading = False

        # ── buffers ───────────────────────────────────────────────────────────
        input_buf = Buffer(
            name="input",
            history=InMemoryHistory(),
            completer=CommandCompleter(self._hive),
            complete_while_typing=True,
            multiline=False,
        )
        editor_buf = Buffer(name="editor", multiline=True)
        self._input_buf  = input_buf
        self._editor_buf = editor_buf

        def _on_input_changed(_buf: Buffer):
            if self._fb.hexdumping:
                self._fb._hexdump.set_search(_buf.text)

        input_buf.on_text_changed += _on_input_changed

        # ── normal layout ─────────────────────────────────────────────────────
        loading_ctrl = FormattedTextControl(
            text=lambda: FormattedText([("class:msg-bot-label", "  ▋ processando...")]),
            focusable=False,
        )

        def _header_text() -> FormattedText:
            ts = datetime.now().strftime("%H:%M")
            frags: List[Tuple[str, str]] = [("class:header-logo", f" ◆ {self.title}")]
            if self._hive.loaded:
                frags += [
                    ("class:msg-sep",      "  ·  "),
                    ("class:header-model", self._hive.hive_name),
                    ("class:msg-sep",      "  "),
                    ("class:header-cost",  self._hive.current_path),
                ]
            if self._filter:
                frags += [("class:msg-warn", f"  [filter: {self._filter.label()}]")]
            frags += [("class:msg-sep", f"  [{ts}]")]
            return FormattedText(frags)

        normal_root = FloatContainer(
            content=HSplit([
                Window(FormattedTextControl(text=_header_text, focusable=False), height=1),
                Window(
                    FormattedTextControl(text=self._fb.render, focusable=False),
                    wrap_lines=False,
                    dont_extend_height=False,
                ),
                ConditionalContainer(
                    Window(loading_ctrl, height=1),
                    filter=Condition(lambda: self._loading),
                ),
                Window(_border_ctrl(), height=1),
                VSplit([
                    Window(_prompt_ctrl(self._browse_flag, self._hexdump_flag), width=3, height=1),
                    Window(
                        BufferControl(
                            buffer=input_buf,
                            lexer=SimpleLexer(style="class:input-text"),
                            include_default_input_processors=True,
                            preview_search=False,
                        ),
                        wrap_lines=True,
                        dont_extend_height=True,
                    ),
                ], height=D(min=1, max=8)),
                Window(_border_ctrl(), height=1),
                Window(_status_ctrl(self._browse_flag), height=1),
            ]),
            floats=[Float(
                xcursor=True, ycursor=True,
                content=ConditionalContainer(
                    CompletionsMenu(max_height=12, scroll_offset=1),
                    filter=Condition(lambda: not self._loading and not self._fb.browsing
                                             and not self._fb.hexdumping
                                             and not self._fb.paging),
                ),
            )],
        )

        # ── editor layout ─────────────────────────────────────────────────────
        def _ed_header() -> FormattedText:
            tmp = str(self._report.tmp_path) if self._report.tmp_path else "(não salvo)"
            status = f"  {self._editor_status}" if self._editor_status else f"  {tmp}"
            return FormattedText([
                ("class:header-logo", f" ◆ {self.title} — editor de report"),
                ("class:msg-sep",     status),
            ])

        def _ed_status() -> FormattedText:
            return FormattedText([
                ("class:status-key",   "^S"),         ("class:status-label", " salvar  "),
                ("class:status-key",   "^C"),         ("class:status-label", " copiar  "),
                ("class:status-key",   "^V"),         ("class:status-label", " colar  "),
                ("class:status-key",   "^K"),          ("class:status-label", " del linha  "),
                ("class:status-key",   "^X"),         ("class:status-label", " sair"),
            ])

        editor_root = HSplit([
            Window(FormattedTextControl(_ed_header, focusable=False), height=1),
            Window(_border_ctrl(), height=1),
            Window(
                BufferControl(
                    buffer=editor_buf,
                    lexer=SimpleLexer(style="class:input-text"),
                    include_default_input_processors=True,
                    preview_search=False,
                    focus_on_click=True,
                ),
                wrap_lines=True,
            ),
            Window(_border_ctrl(), height=1),
            Window(FormattedTextControl(_ed_status, focusable=False), height=1),
        ])

        # ── dynamic root ──────────────────────────────────────────────────────
        def _root():
            return editor_root if self._editor_mode else normal_root

        layout = Layout(DynamicContainer(_root), focused_element=input_buf)
        self._layout = layout

        # ── key bindings ──────────────────────────────────────────────────────
        kb        = KeyBindings()
        in_editor  = Condition(lambda: self._editor_mode)
        browsing   = Condition(lambda: self._fb.browsing   and not self._editor_mode)
        in_hexdump = Condition(lambda: self._fb.hexdumping and not self._editor_mode)
        in_pager   = Condition(lambda: self._fb.paging     and not self._editor_mode)
        normal     = Condition(lambda: not self._fb.browsing  and not self._editor_mode
                                       and not self._fb.hexdumping and not self._fb.paging)

        # Normal mode ─────────────────────────────────────────────────────────

        @kb.add("enter", filter=normal)
        def _send(event: KeyPressEvent):
            b = event.current_buffer
            if b.complete_state:
                comp = b.complete_state.current_completion
                if comp is None:
                    # Nothing selected → fall through to send the command
                    b.complete_state = None
                else:
                    # apply_completion is smart: if already previewed, just closes menu
                    b.apply_completion(comp)
                    b.start_completion(select_first=False)
                    return
            # Race-condition fallback for filesystem paths only (load):
            # async completion may not have fired yet after Tab
            raw    = b.text.lstrip()
            tokens = raw.split(None, 1)
            if (len(tokens) == 2
                    and tokens[0].lower() == "load"
                    and tokens[1].endswith(("/", "\\"))):
                b.start_completion(select_first=False)
                return
            text = b.text.strip()
            if not text:
                return
            b.append_to_history()
            b.reset()
            self._dispatch(text, event.app)

        @kb.add("escape", "enter", filter=normal)
        @kb.add("c-j",             filter=normal)
        def _force_cmd(event: KeyPressEvent):
            text = input_buf.text.strip()
            if not text:
                return
            input_buf.append_to_history()
            input_buf.reset()
            self._dispatch(text, event.app, force_command=True)

        @kb.add("up", filter=normal)
        def _hist_prev(event: KeyPressEvent):
            b = event.current_buffer
            if b.complete_state:
                b.complete_previous()
            else:
                b.auto_up(count=1)

        @kb.add("down", filter=normal)
        def _hist_next(event: KeyPressEvent):
            b = event.current_buffer
            if b.complete_state:
                b.complete_next()
            else:
                b.auto_down(count=1)

        @kb.add("home", filter=normal)
        def _home(event: KeyPressEvent):
            event.current_buffer.cursor_position = 0

        @kb.add("end", filter=normal)
        def _end(event: KeyPressEvent):
            b = event.current_buffer
            b.cursor_position = len(b.text)

        @kb.add("pageup", filter=normal)
        def _scroll_up(event: KeyPressEvent):
            self._fb.scroll_up(10)
            event.app.invalidate()

        @kb.add("pagedown", filter=normal)
        def _scroll_dn(event: KeyPressEvent):
            self._fb.scroll_down(10)
            event.app.invalidate()

        @kb.add("c-home", filter=normal)
        def _scroll_top(event: KeyPressEvent):
            self._fb.scroll_top()
            event.app.invalidate()

        @kb.add("c-end", filter=normal)
        def _scroll_bot(event: KeyPressEvent):
            self._fb.scroll_bottom()
            event.app.invalidate()

        @kb.add("c-c", filter=normal)
        def _interrupt(event: KeyPressEvent):
            if self._loading:
                self._loading = False
                self._fb.push_log_entry("^C", [[("class:msg-warn", "interrompido")]], success=False)
                event.app.invalidate()
            else:
                event.app.exit()

        @kb.add("c-d", filter=normal)
        def _eof(event: KeyPressEvent):
            event.app.exit()

        # Browse mode ─────────────────────────────────────────────────────────

        @kb.add("up", filter=browsing)
        def _br_up(event: KeyPressEvent):
            self._fb._browser.move_up()
            event.app.invalidate()

        @kb.add("down", filter=browsing)
        def _br_down(event: KeyPressEvent):
            self._fb._browser.move_down()
            event.app.invalidate()

        @kb.add(" ", filter=browsing)
        def _br_enter(event: KeyPressEvent):
            result = self._fb._browser.select()
            if result is not None:
                self._exit_browse(result, event.app)
            else:
                event.app.invalidate()

        @kb.add("enter", filter=browsing)
        def _br_confirm(event: KeyPressEvent):
            path = self._fb._browser.confirm()
            self._exit_browse(path, event.app)

        @kb.add("backspace", filter=browsing)
        def _br_back(event: KeyPressEvent):
            if not self._fb._browser.go_back():
                self._exit_browse(None, event.app)
            else:
                event.app.invalidate()

        @kb.add("c-c", filter=browsing)
        def _br_quit(event: KeyPressEvent):
            self._exit_browse(None, event.app)

        # Pager mode ──────────────────────────────────────────────────────────

        @kb.add("up",        filter=in_pager)
        def _pg_up(event: KeyPressEvent):
            self._fb._pager.scroll_up()
            event.app.invalidate()

        @kb.add("down",      filter=in_pager)
        def _pg_down(event: KeyPressEvent):
            self._fb._pager.scroll_down()
            event.app.invalidate()

        @kb.add("pageup",    filter=in_pager)
        def _pg_pgup(event: KeyPressEvent):
            self._fb._pager.page_up()
            event.app.invalidate()

        @kb.add("pagedown",  filter=in_pager)
        def _pg_pgdn(event: KeyPressEvent):
            self._fb._pager.page_down()
            event.app.invalidate()

        @kb.add("backspace", filter=in_pager)
        @kb.add("escape",    filter=in_pager)
        @kb.add("c-c",       filter=in_pager)
        def _pg_exit(event: KeyPressEvent):
            self._fb.exit_pager()
            event.app.invalidate()

        # Hexdump mode ────────────────────────────────────────────────────────

        @kb.add("up", filter=in_hexdump)
        def _hx_up(event: KeyPressEvent):
            self._fb._hexdump.move_up()
            event.app.invalidate()

        @kb.add("down", filter=in_hexdump)
        def _hx_down(event: KeyPressEvent):
            self._fb._hexdump.move_down()
            event.app.invalidate()

        @kb.add("tab", filter=in_hexdump)
        def _hx_next_val(event: KeyPressEvent):
            self._fb._hexdump.next_value()
            event.app.invalidate()

        @kb.add("s-tab", filter=in_hexdump)
        def _hx_prev_val(event: KeyPressEvent):
            self._fb._hexdump.prev_value()
            event.app.invalidate()

        @kb.add("c-n", filter=in_hexdump)
        def _hx_next_match(event: KeyPressEvent):
            self._fb._hexdump.next_match()
            event.app.invalidate()

        @kb.add("c-p", filter=in_hexdump)
        def _hx_prev_match(event: KeyPressEvent):
            self._fb._hexdump.prev_match()
            event.app.invalidate()

        @kb.add("escape", filter=in_hexdump)
        @kb.add("c-c",    filter=in_hexdump)
        def _hx_exit(event: KeyPressEvent):
            self._exit_hexdump(event.app)

        # Editor mode ─────────────────────────────────────────────────────────

        @kb.add("c-s", filter=in_editor)
        def _ed_save(event: KeyPressEvent):
            self._report.set_content(editor_buf.text)
            path = self._report.save_to_tmp()
            self._editor_status = f"salvo: {path}"
            event.app.invalidate()

        @kb.add("c-c", filter=in_editor)
        def _ed_copy(event: KeyPressEvent):
            if not _CLIPBOARD:
                self._editor_status = "pyperclip indisponível"
                event.app.invalidate()
                return
            buf = event.current_buffer
            doc = buf.document
            if buf.selection_state:
                a = min(buf.cursor_position, buf.selection_state.original_cursor_position)
                b = max(buf.cursor_position, buf.selection_state.original_cursor_position)
                text = buf.text[a:b]
            else:
                text = doc.current_line
            _pyperclip.copy(text)
            self._editor_status = f"copiado ({len(text)} chars)"
            event.app.invalidate()

        @kb.add("c-v", filter=in_editor)
        def _ed_paste(event: KeyPressEvent):
            if not _CLIPBOARD:
                self._editor_status = "pyperclip indisponível"
                event.app.invalidate()
                return
            try:
                text = _pyperclip.paste()
                if text:
                    event.current_buffer.insert_text(text)
                    self._editor_status = f"colado ({len(text)} chars)"
            except Exception as exc:
                self._editor_status = f"erro ao colar: {exc}"
            event.app.invalidate()

        @kb.add("c-k", filter=in_editor)
        def _ed_del_line(event: KeyPressEvent):
            buf = event.current_buffer
            doc = buf.document
            row   = doc.cursor_position_row
            lines = buf.text.split("\n")
            start = sum(len(lines[i]) + 1 for i in range(row))
            end   = start + len(lines[row])
            if row < len(lines) - 1:
                end += 1  # include trailing newline
            buf.text = buf.text[:start] + buf.text[end:]
            buf.cursor_position = min(start, len(buf.text))
            self._editor_status = "linha removida"
            event.app.invalidate()

        @kb.add("c-x", filter=in_editor)
        def _ed_exit(event: KeyPressEvent):
            self._close_editor(event.app)

        # Global ──────────────────────────────────────────────────────────────

        @kb.add("c-l")
        def _redraw(event: KeyPressEvent):
            event.app.invalidate()

        self._app = Application(
            layout=layout,
            style=PT_STYLE,
            key_bindings=kb,
            full_screen=True,
            mouse_support=False,
            refresh_interval=0.5,
        )

    # ── browse helpers ─────────────────────────────────────────────────────────

    def _enter_browse(self, app: Application):
        fn = self._filter.subkey_filter if self._filter else None
        self._fb.enter_browse(BrowseState(self._hive, filter_fn=fn))
        self._browse_flag["on"] = True
        app.invalidate()

    def _exit_browse(self, chosen_path: Optional[str], app: Application):
        self._fb.exit_browse()
        self._browse_flag["on"] = False
        if chosen_path:
            try:
                self._hive.cd(chosen_path)
                sc, vc, ts = self._hive.key_info()
                ts_s = ts.strftime("%Y-%m-%d %H:%M UTC") if ts else "—"
                self._fb.push_log_entry(
                    f"cd {chosen_path}",
                    [
                        [("class:msg-text", f"→ {self._hive.current_path}")],
                        [("class:msg-sep",  f"   Subkeys: {sc}   Values: {vc}   Last write: {ts_s}")],
                    ],
                    success=True,
                )
            except HiveError as e:
                self._fb.push_log_entry(
                    f"cd {chosen_path}",
                    [[("class:msg-error", str(e))]],
                    success=False,
                )
        app.invalidate()

    # ── streaming search ──────────────────────────────────────────────────────

    def _start_search_stream(self, pattern: str, app: Application) -> None:
        """Open pager immediately and fill it from a background thread."""
        pager = ResultPagerState(f"search: {pattern!r}  —  buscando…")
        pager.append([("class:msg-sep", f"  filtro ativo: search {pattern!r}")])
        self._fb.enter_pager(pager)
        app.invalidate()

        w, _ = shutil.get_terminal_size((80, 24))
        col_v = max(10, w - 60)

        def _worker():
            count    = 0
            last_inv = _time.monotonic()
            last_path: Optional[str] = None

            try:
                for hit in self._hive.search_iter(pattern):
                    # path header when key changes
                    path = hit.path_str
                    if path != last_path:
                        pager.append([("class:header-model", f"  {path}")])
                        last_path = path

                    if hit.match_on == "key":
                        pager.append([("class:msg-sep", "    [chave]")])
                    else:
                        tag = {
                            "value_name": ("class:status-key", "[nome] "),
                            "value_data": ("class:msg-text",   "[dado] "),
                        }
                        tag_style, tag_label = tag.get(hit.match_on, ("class:msg-sep", "[?]    "))
                        val_s = self._fmt_value(hit.value_type or "", hit.value, col_v)
                        pager.append([
                            ("", "    "),
                            (tag_style,          tag_label),
                            ("class:status-key", f"{(hit.value_name or ''):<24}"),
                            ("class:msg-sep",    f"  {(hit.value_type or ''):<14}  "),
                            ("class:msg-text",   val_s),
                        ])

                    count += 1
                    now = _time.monotonic()
                    if now - last_inv >= 0.12:   # ~8 fps
                        pager.set_title(f"search: {pattern!r}  —  {count} resultado(s)…")
                        app.invalidate()
                        last_inv = now

            except Exception as exc:
                pager.append([("class:msg-error", f"  ✖ {exc}")])
            finally:
                pager.set_title(f"search: {pattern!r}  —  {count} resultado(s)")
                pager.set_done()
                app.invalidate()

        _threading.Thread(target=_worker, daemon=True).start()

    # ── hexdump helpers ────────────────────────────────────────────────────────

    def _enter_hexdump(self, values, path: str, app: Application):
        self._fb.enter_hexdump(HexDumpState(values, path))
        self._hexdump_flag["on"] = True
        self._input_buf.text = ""
        self._input_buf.completer = None   # disable completion while in hexdump
        app.invalidate()

    def _exit_hexdump(self, app: Application):
        self._fb.exit_hexdump()
        self._hexdump_flag["on"] = False
        self._input_buf.text      = ""
        self._input_buf.completer = CommandCompleter(self._hive)
        app.invalidate()

    # ── editor helpers ─────────────────────────────────────────────────────────

    def _open_editor(self, app: Application):
        content = self._report.get_content()
        self._editor_buf.set_document(
            Document(content, cursor_position=len(content)),
            bypass_readonly=True,
        )
        self._editor_status = ""
        self._editor_mode   = True
        self._layout.focus(self._editor_buf)
        app.invalidate()

    def _close_editor(self, app: Application):
        self._report.set_content(self._editor_buf.text)
        self._editor_mode = False
        self._layout.focus(self._input_buf)
        app.invalidate()

    # ── command dispatch ───────────────────────────────────────────────────────

    @staticmethod
    def _coerce_bytes(vtype: str, value: object) -> Optional[bytes]:
        """Normalise a registry value to bytes (regipy may return a hex string)."""
        if isinstance(value, (bytes, bytearray)):
            return bytes(value)
        if vtype in ("REG_BINARY", "REG_NONE") and isinstance(value, str):
            try:
                return bytes.fromhex(value)
            except ValueError:
                return value.encode("utf-8", errors="replace")
        return None

    @staticmethod
    def _fmt_value(vtype: str, value: object, max_width: int = 80) -> str:
        """Return a human-readable string for a registry value."""
        raw = AppUI._coerce_bytes(vtype, value)
        if raw is not None:
            n        = len(raw)
            hex_part = " ".join(f"{b:02x}" for b in raw[:24])
            suffix   = f"  …+{n - 24}B" if n > 24 else f"  ({n}B)"
            return hex_part + suffix
        if vtype in ("REG_DWORD", "REG_DWORD_BIG_ENDIAN") and isinstance(value, int):
            return f"0x{value:08X}  ({value})"
        if vtype == "REG_QWORD" and isinstance(value, int):
            return f"0x{value:016X}  ({value})"
        if vtype == "REG_MULTI_SZ" and isinstance(value, list):
            joined = "  |  ".join(str(s) for s in value)
            if len(joined) > max_width:
                joined = joined[:max_width - 3] + "..."
            return joined
        s = str(value)
        if len(s) > max_width:
            s = s[:max_width - 3] + "..."
        return s

    def _fmt_search_hits(
        self,
        hits: "List[SearchHit]",
        truncated: bool,
        pattern: str,
        only_data: bool,
    ) -> "List[Frags]":
        if not hits:
            return [[("class:msg-sep", f"  Nenhum resultado para  '{pattern}'")]]

        w, _ = shutil.get_terminal_size((80, 24))
        col_v = max(10, w - 60)
        lines: List[Frags] = []
        last_path: Optional[str] = None

        for h in hits:
            path = h.path_str
            if path != last_path:
                lines.append([("class:header-model", f"  {path}")])
                last_path = path

            if h.match_on == "key":
                lines.append([("class:msg-sep", "    [chave]")])
            else:
                tag = {
                    "value_name": ("class:status-key",   "[nome] "),
                    "value_data": ("class:msg-text",     "[dado] "),
                }
                tag_style, tag_label = tag.get(h.match_on, ("class:msg-sep", "[?]    "))
                val_s = str(h.value)
                if len(val_s) > col_v:
                    val_s = val_s[:col_v - 3] + "..."
                lines.append([
                    ("", "    "),
                    (tag_style,           tag_label),
                    ("class:status-key",  f"{(h.value_name or ''):<24}"),
                    ("class:msg-sep",     f"  {(h.value_type or ''):<14}  "),
                    ("class:msg-text",    val_s),
                ])

        summary_style = "class:msg-warn" if truncated else "class:msg-sep"
        suffix = f"  (limite 200 atingido)" if truncated else ""
        lines.append([
            (summary_style, f"  {len(hits)} resultado(s){suffix}")
        ])
        return lines

    def _dispatch(self, text: str, app: Application, force_command: bool = False):
        pipe_to_report = False
        cmd_text = text
        tl = text.lower()
        if " > report" in tl:
            pipe_to_report = True
            cmd_text = text[:tl.index(" > report")].strip()

        parts = cmd_text.strip().split(None, 1)
        name  = parts[0].lower()
        arg   = parts[1].strip() if len(parts) > 1 else ""
        cmd   = lookup(name)

        if not cmd:
            self._fb.push_log_entry(
                text,
                [[("class:msg-error", f"Comando desconhecido: '{name}'. Digite  help  para ver os comandos.")]],
                success=False,
            )
            app.invalidate()
            return

        if cmd.name == "exit":
            app.exit()
            return

        output, success = self._run(cmd, arg, pipe_to_report, app)
        if output is not None:
            self._fb.push_log_entry(cmd_text, output, success=success)
        app.invalidate()

    def _run(
        self, cmd: Command, arg: str, pipe_to_report: bool, app: Application,
    ) -> Tuple[Optional[List[Frags]], bool]:

        # ── help ──────────────────────────────────────────────────────────────
        if cmd.name == "help":
            W   = 60
            sep = [("class:msg-sep", "  " + "─" * W)]
            lines: List[Frags] = [sep]
            for c in COMMANDS:
                aliases = f"  [{', '.join(c.aliases)}]" if c.aliases else ""
                if c.name == "set-filter":
                    lines.append([
                        ("class:status-key", f"  {'set-filter':<14}"),
                        ("class:msg-text",   "Set a persistent filter"),
                        ("class:msg-sep",    "  [sf]"),
                    ])
                    for sub, hint in (
                        ("search",   "sf search <pattern>"),
                        ("timeline", "sf timeline <range>"),
                    ):
                        lines.append([
                            ("class:msg-sep",   f"    {'':14}"),
                            ("class:msg-sep",   f"{'·'} "),
                            ("class:status-key", f"{sub:<10}"),
                            ("class:msg-sep",   hint),
                        ])
                else:
                    lines.append([
                        ("class:status-key", f"  {c.name:<14}"),
                        ("class:msg-text",   c.description),
                        ("class:msg-sep",    aliases),
                    ])
            lines.append(sep)
            return lines, True

        # ── load ──────────────────────────────────────────────────────────────
        if cmd.name == "load":
            if not arg:
                return [[("class:msg-error", "Uso: load <caminho-do-arquivo>")]], False
            try:
                self._hive.load(arg)
                sc, vc, ts = self._hive.key_info()
                ts_s = ts.strftime("%Y-%m-%d %H:%M UTC") if ts else "—"
                return [
                    [("class:msg-text", f"Hive: {self._hive.hive_name}")],
                    [("class:msg-sep",  f"Raiz: {self._hive.current_path}")],
                    [("class:msg-sep",  f"Subkeys: {sc}   Values: {vc}   Last write: {ts_s}")],
                ], True
            except HiveError as e:
                return [[("class:msg-error", str(e))]], False

        # ── unload ────────────────────────────────────────────────────────────
        if cmd.name == "unload":
            if not self._hive.loaded:
                return [[("class:msg-error", "Nenhuma hive carregada.")]], False
            name = self._hive.hive_name
            self._hive.unload()
            return [[("class:msg-text", f"Hive '{name}' descarregada.")]], True

        # ── cd ────────────────────────────────────────────────────────────────
        if cmd.name == "cd":
            if not self._hive.loaded:
                return [[("class:msg-error", "Nenhuma hive carregada. Use: load <path>")]], False
            if not arg:
                self._enter_browse(app)
                return None, True
            try:
                self._hive.cd(arg)
                sc, vc, ts = self._hive.key_info()
                ts_s = ts.strftime("%Y-%m-%d %H:%M UTC") if ts else "—"
                return [
                    [("class:msg-text", f"→ {self._hive.current_path}")],
                    [("class:msg-sep",  f"   Subkeys: {sc}   Values: {vc}   Last write: {ts_s}")],
                ], True
            except HiveError as e:
                return [[("class:msg-error", str(e))]], False

        # ── show ──────────────────────────────────────────────────────────────
        if cmd.name == "show":
            if not self._hive.loaded:
                return [[("class:msg-error", "Nenhuma hive carregada. Use: load <path>")]], False
            try:
                sc, vc, ts = self._hive.key_info()
                ts_s = ts.strftime("%Y-%m-%d %H:%M UTC") if ts else "—"
                values = self._hive.values_at()
                path   = self._hive.current_path

                # Apply active filter to values
                if self._filter and self._filter.kind in ("grep", "search"):
                    filtered_values = [
                        v for v in values
                        if self._filter.value_matches(v.name or "", str(v.value))
                    ]
                    filter_note = (
                        None if len(filtered_values) == len(values)
                        else f"  [filter: {len(filtered_values)}/{len(values)} valores]"
                    )
                else:
                    filtered_values = values
                    filter_note = None

                lines: List[Frags] = [
                    [("class:header-model", path)],
                    [("class:msg-sep", f"   Last write: {ts_s}   Subkeys: {sc}   Values: {vc}")],
                ]

                # Timeline filter: warn if key is outside the range
                if self._filter and self._filter.kind == "timeline":
                    if not self._filter.key_ts_matches(ts):
                        lines.append([("class:msg-warn",
                            "  ⚠ chave fora do intervalo do filtro timeline")])

                if filter_note:
                    lines.append([("class:msg-warn", filter_note)])

                if filtered_values:
                    w, _ = shutil.get_terminal_size((80, 24))
                    col_n = 24
                    col_t = 14
                    col_v = max(10, w - col_n - col_t - 10)
                    hdr   = f"  {'Nome':<{col_n}} {'Tipo':<{col_t}} Valor"
                    lines.append([("class:msg-sep", hdr)])
                    lines.append([("class:msg-sep", "  " + "─" * (col_n + col_t + col_v + 4))])
                    for v in filtered_values:
                        val_s = self._fmt_value(v.value_type, v.value, col_v)
                        lines.append([
                            ("class:msg-sep",    "  "),
                            ("class:status-key", f"{v.name:<{col_n}}"),
                            ("class:msg-sep",    f" {v.value_type:<{col_t}} "),
                            ("class:msg-text",   val_s),
                        ])
                else:
                    lines.append([("class:msg-sep", "  (sem valores)")])

                if pipe_to_report:
                    self._report.append_section(
                        hive_name=self._hive.hive_name,
                        reg_path=path,
                        timestamp=ts,
                        values=values,
                    )
                    lines.append([("class:msg-success",
                        f"  → report: {self._report.section_count} seção/ões capturada/s")])

                return lines, True
            except HiveError as e:
                return [[("class:msg-error", str(e))]], False

        # ── report ────────────────────────────────────────────────────────────
        if cmd.name == "report":
            sub  = arg.split(None, 1)
            sub0 = sub[0].lower() if sub else ""
            sub1 = sub[1] if len(sub) > 1 else ""

            if sub0 == "generate":
                if not sub1:
                    return [[("class:msg-error", "Uso: report generate <arquivo.pdf>")]], False
                try:
                    self._report.generate_pdf(sub1)
                    return [[("class:msg-text", f"PDF gerado: {sub1}")]], True
                except Exception as e:
                    return [[("class:msg-error", str(e))]], False

            # No subcommand (or unrecognised): open in-app editor
            self._open_editor(app)
            return None, True

        # ── hexdump ───────────────────────────────────────────────────────────
        if cmd.name == "hexdump":
            if not self._hive.loaded:
                return [[("class:msg-error", "Nenhuma hive carregada.")]], False
            if not arg:
                return [[("class:msg-error", "Uso: hexdump <nome_do_valor>")]], False
            try:
                values = self._hive.values_at()
            except HiveError as e:
                return [[("class:msg-error", str(e))]], False
            match = next((v for v in values if v.name.lower() == arg.lower()), None)
            if match is None:
                names = ", ".join(v.name for v in values) or "(sem valores)"
                return [[("class:msg-error",
                    f"Valor '{arg}' não encontrado. Disponíveis: {names}")]], False
            raw = self._coerce_bytes(match.value_type, match.value)
            if raw is None:
                return [[("class:msg-warn",
                    f"  '{match.name}' é {match.value_type} — não binário. "
                    f"Use show para ver o valor.")]], False
            from .hive import ValueInfo as _VI
            coerced = _VI(name=match.name, value_type=match.value_type, value=raw)
            self._enter_hexdump([coerced], self._hive.current_path, app)
            return None, True

        # ── set-filter ────────────────────────────────────────────────────────
        if cmd.name == "set-filter":
            if not self._hive.loaded:
                return [[("class:msg-error", "Nenhuma hive carregada.")]], False
            parts_sf = arg.split(None, 1)
            if not parts_sf:
                return [[("class:msg-error", "Uso: set-filter search <pattern> | timeline <range>")]], False
            sub, sub_arg = parts_sf[0].lower(), (parts_sf[1] if len(parts_sf) > 1 else "")

            if sub == "search":
                if not sub_arg:
                    return [[("class:msg-error", "Uso: set-filter search <pattern>")]], False
                try:
                    self._hive._compile(sub_arg)   # validate regex early
                except HiveError as e:
                    return [[("class:msg-error", str(e))]], False
                self._filter = FilterState("search", pattern=sub_arg)
                self._start_search_stream(sub_arg, app)
                return None, True   # pager takes the screen

            elif sub == "timeline":
                try:
                    start, end, limit = _parse_timeline_arg(sub_arg)
                except ValueError as e:
                    return [[("class:msg-error", str(e))]], False
                try:
                    entries = self._hive.timeline(start=start, end=end, limit=limit or 20)
                except HiveError as e:
                    return [[("class:msg-error", str(e))]], False
                self._filter = FilterState("timeline", start=start, end=end)
                lines: List[Frags] = []
                lines.append([("class:msg-sep", f"  filtro ativo: timeline {sub_arg or '(recentes)'}")])
                if not entries:
                    label = (f"Nenhuma chave no intervalo  {sub_arg}" if (start or end)
                             else "Nenhum timestamp encontrado.")
                    lines.append([("class:msg-sep", f"  {label}")])
                    return lines, True
                if start or end:
                    s_str = start.strftime("%d/%m/%Y %H:%M") if start else "—"
                    e_str = end.strftime("%d/%m/%Y %H:%M")   if end   else "—"
                    lines.append([("class:msg-sep", f"  intervalo: {s_str}  →  {e_str}")])
                for ts, parts in entries:
                    ts_s = ts.strftime("%Y-%m-%d %H:%M:%S")
                    path = "\\" + "\\".join(parts) if parts else "\\"
                    lines.append([
                        ("class:header-cost", f"  {ts_s}  "),
                        ("class:msg-text",     path),
                    ])
                if len(entries) == 500:
                    lines.append([("class:msg-warn", "  (limite de 500 resultados atingido)")])
                return lines, True

            else:
                return [[("class:msg-error", f"Subcomando desconhecido: '{sub}'. Use search ou timeline.")]], False

        # ── unset-filter ──────────────────────────────────────────────────────
        if cmd.name == "unset-filter":
            if self._filter is None:
                return [[("class:msg-sep", "  Nenhum filtro ativo.")]], True
            self._filter = None
            return [[("class:msg-text", "  Filtro removido.")]], True

        return [[("class:msg-error", f"Sem handler para '{cmd.name}'")]], False

    # ── run ───────────────────────────────────────────────────────────────────

    async def run_async(self):
        self._fb.push_welcome(self.title, VERSION)
        await self._app.run_async()

    def run(self):
        asyncio.run(self.run_async())
