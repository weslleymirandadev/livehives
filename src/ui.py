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

from .commands import COMMANDS, Command, lookup
from .hive     import HiveError, HiveManager, SubkeyInfo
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


# ── ConversationFramebuffer ────────────────────────────────────────────────────

class ConversationFramebuffer:
    """Scrollable log of command invocations and their outputs."""

    def __init__(self):
        self._lines: List[Frags] = []
        self._scroll  = 0
        self._width   = 80
        self._height  = 20

    def resize(self, width: int, height: int):
        self._width  = width
        self._height = height

    def clear(self):
        self._lines.clear()
        self._scroll = 0

    # ── write API ─────────────────────────────────────────────────────────────

    def push_log_entry(self, cmd_text: str, output: List[Frags], success: bool = True):
        ts    = datetime.now().strftime("%H:%M")
        batch: List[Frags] = []
        batch.append([
            ("class:input-prompt", f"  > {cmd_text}"),
            ("class:msg-sep",      f"  {ts}"),
        ])
        for frags in output:
            batch.append([("", "  ")] + frags)
        batch.append([(
            "class:msg-success" if success else "class:msg-error",
            "  ✔" if success else "  ✖",
        )])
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


def _status_ctrl() -> FormattedTextControl:
    pairs = [
        ("class:status-key",   "enter"),     ("class:status-label", " cmd  "),
        ("class:status-key",   "alt+enter"), ("class:status-label", " forçar  "),
        ("class:status-key",   "↑↓"),        ("class:status-label", " hist  "),
        ("class:status-key",   "pgup/dn"),   ("class:status-label", " scroll  "),
        ("class:status-key",   "ctrl+c"),    ("class:status-label", " sair"),
    ]
    return FormattedTextControl(
        text=lambda: FormattedText([("class:status-label", " ")] + pairs),
        focusable=False,
    )


def _prompt_ctrl() -> FormattedTextControl:
    return FormattedTextControl(
        text=lambda: FormattedText([("class:input-prompt", " > ")]),
        focusable=False,
    )


# ── AppUI ──────────────────────────────────────────────────────────────────────

class AppUI:
    def __init__(self, title: str = "livehives"):
        self.title         = title
        self._hive         = HiveManager()
        self._report       = ReportBuffer()
        self._fb           = ConversationFramebuffer()
        self._app:         Optional[Application] = None
        self._editor_mode  = False
        self._editor_status = ""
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

        # ── normal layout ─────────────────────────────────────────────────────
        loading_ctrl = FormattedTextControl(
            text=lambda: FormattedText([("class:msg-bot-label", "  ▋ processando...")]),
            focusable=False,
        )

        normal_root = FloatContainer(
            content=HSplit([
                Window(_header_ctrl(self._hive, self.title), height=1),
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
                    Window(_prompt_ctrl(), width=3, height=1),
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
                Window(_status_ctrl(), height=1),
            ]),
            floats=[Float(
                xcursor=True, ycursor=True,
                content=ConditionalContainer(
                    CompletionsMenu(max_height=12, scroll_offset=1),
                    filter=Condition(lambda: not self._loading),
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
        in_editor = Condition(lambda: self._editor_mode)
        not_ed    = Condition(lambda: not self._editor_mode)

        # Normal mode ─────────────────────────────────────────────────────────

        @kb.add("enter", filter=not_ed)
        def _send(event: KeyPressEvent):
            text = input_buf.text.strip()
            if not text:
                return
            input_buf.append_to_history()
            input_buf.reset()
            self._dispatch(text, event.app)

        @kb.add("escape", "enter", filter=not_ed)
        @kb.add("c-j",             filter=not_ed)
        def _force_cmd(event: KeyPressEvent):
            text = input_buf.text.strip()
            if not text:
                return
            input_buf.append_to_history()
            input_buf.reset()
            self._dispatch(text, event.app, force_command=True)

        @kb.add("up", filter=not_ed)
        def _hist_prev(event: KeyPressEvent):
            b = event.current_buffer
            if b.complete_state:
                b.complete_previous()
            else:
                b.auto_up(count=1)

        @kb.add("down", filter=not_ed)
        def _hist_next(event: KeyPressEvent):
            b = event.current_buffer
            if b.complete_state:
                b.complete_next()
            else:
                b.auto_down(count=1)

        @kb.add("home", filter=not_ed)
        def _home(event: KeyPressEvent):
            event.current_buffer.cursor_position = 0

        @kb.add("end", filter=not_ed)
        def _end(event: KeyPressEvent):
            b = event.current_buffer
            b.cursor_position = len(b.text)

        @kb.add("pageup", filter=not_ed)
        def _scroll_up(event: KeyPressEvent):
            self._fb.scroll_up(10)
            event.app.invalidate()

        @kb.add("pagedown", filter=not_ed)
        def _scroll_dn(event: KeyPressEvent):
            self._fb.scroll_down(10)
            event.app.invalidate()

        @kb.add("c-home", filter=not_ed)
        def _scroll_top(event: KeyPressEvent):
            self._fb.scroll_top()
            event.app.invalidate()

        @kb.add("c-end", filter=not_ed)
        def _scroll_bot(event: KeyPressEvent):
            self._fb.scroll_bottom()
            event.app.invalidate()

        @kb.add("c-c", filter=not_ed)
        def _interrupt(event: KeyPressEvent):
            if self._loading:
                self._loading = False
                self._fb.push_log_entry("^C", [[("class:msg-warn", "interrompido")]], success=False)
                event.app.invalidate()
            else:
                event.app.exit()

        @kb.add("c-d", filter=not_ed)
        def _eof(event: KeyPressEvent):
            event.app.exit()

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

    def _dispatch(self, text: str, app: Application, force_command: bool = False):
        pipe_to_report = False
        cmd_text = text
        if " > report" in text.lower():
            pipe_to_report = True
            cmd_text = text[:text.lower().index(" > report")].strip()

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
        self, cmd: Command, arg: str, pipe_to_report: bool, app: Application
    ) -> Tuple[Optional[List[Frags]], bool]:

        # ── help ──────────────────────────────────────────────────────────────
        if cmd.name == "help":
            sep = [("class:msg-sep", "─" * 56)]
            lines: List[Frags] = [sep]
            for c in COMMANDS:
                aliases = f"  [{', '.join(c.aliases)}]" if c.aliases else ""
                lines.append([
                    ("class:status-key", f"{c.name:<10}"),
                    ("class:msg-text",   c.usage or c.description),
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
                self._hive._parts = []
                return [[("class:msg-text", f"→ {self._hive.current_path}")]], True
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

                lines: List[Frags] = [
                    [("class:header-model", path)],
                    [("class:msg-sep", f"   Last write: {ts_s}   Subkeys: {sc}   Values: {vc}")],
                ]
                if values:
                    w, _ = shutil.get_terminal_size((80, 24))
                    col_n = 24
                    col_t = 14
                    col_v = max(10, w - col_n - col_t - 10)
                    hdr   = f"  {'Nome':<{col_n}} {'Tipo':<{col_t}} Valor"
                    lines.append([("class:msg-sep", hdr)])
                    lines.append([("class:msg-sep", "  " + "─" * (col_n + col_t + col_v + 4))])
                    for v in values:
                        val_s = str(v.value)
                        if len(val_s) > col_v:
                            val_s = val_s[:col_v - 3] + "..."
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

        return [[("class:msg-error", f"Sem handler para '{cmd.name}'")]], False

    # ── run ───────────────────────────────────────────────────────────────────

    async def run_async(self):
        self._fb.push_welcome(self.title, VERSION)
        await self._app.run_async()

    def run(self):
        asyncio.run(self.run_async())
