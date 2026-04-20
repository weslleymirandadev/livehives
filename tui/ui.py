"""
AppUI — full-screen terminal interface.

Layout:
  ┌──────────────────────────────────────────────────┐
  │  ◆ livehives  v1.0.0  [14:32]                   │  header (1 line)
  ├──────────────────────────────────────────────────┤
  │                                                  │
  │  [messages — scrollable, backed by framebuffer]  │
  │                                                  │
  │──────────────────────────────────────────────────│  top border
  │  > _                                             │  input
  │──────────────────────────────────────────────────│  bottom border
  │  shift+↵ newline  ↑ history  @ files  esc clear  │  status bar
  └──────────────────────────────────────────────────┘
"""

from __future__ import annotations

import asyncio
import os
import shutil
from datetime import datetime
from typing import Callable, List, Optional, Tuple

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
    ConditionalContainer, Float, FloatContainer, HSplit, VSplit, Window,
)
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension as D
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.lexers import SimpleLexer

from .commands import COMMANDS, lookup
from .theme import PT_STYLE

VERSION = "1.0.0"


# ── Message model ─────────────────────────────────────────────────────────────

class Role:
    USER   = "user"
    APP    = "app"
    SYSTEM = "system"
    ERROR  = "error"


class Message:
    def __init__(self, role: str, content: str, ts: Optional[datetime] = None):
        self.role    = role
        self.content = content
        self.ts      = ts or datetime.now()


# ── Command completer ─────────────────────────────────────────────────────────

class CommandCompleter(Completer):
    """Tab-completion for command names and aliases (first word only)."""

    def get_completions(self, document: Document, event: CompleteEvent):
        text = document.text_before_cursor
        word = document.get_word_before_cursor(WORD=False)

        if " " not in text.lstrip():
            for cmd in COMMANDS:
                for candidate in [cmd.name] + cmd.aliases:
                    if candidate.startswith(word.lower()):
                        yield Completion(
                            candidate,
                            start_position=-len(word),
                            display=FormattedText([
                                ("class:completion-name", candidate),
                                ("class:completion-sep",  "  "),
                                ("class:completion-desc", cmd.description),
                            ]) if candidate == cmd.name else candidate,
                            display_meta=cmd.description if candidate == cmd.name
                                         else f"alias for '{cmd.name}'",
                        )


# ── Framebuffer-backed messages area ──────────────────────────────────────────

class ConversationFramebuffer:
    """
    Scrollable message history rendered as prompt_toolkit FormattedText.

    All content is broken into lines and stored in self._lines.  render()
    slices the visible window and pads to the full viewport height so
    prompt_toolkit never sees an undersized control.
    """

    def __init__(self):
        self._lines: List[List[Tuple[str, str]]] = []
        self._scroll: int = 0   # lines scrolled up from bottom (0 = live tail)
        self._width:  int = 80
        self._height: int = 20

    def resize(self, width: int, height: int):
        self._width  = width
        self._height = height

    def clear(self):
        self._lines.clear()
        self._scroll = 0

    # ── public write API ──────────────────────────────────────────────────────

    def push_message(self, msg: Message, width: Optional[int] = None):
        w = width or self._width
        self._separator(w)

        if msg.role == Role.USER:
            self._line([
                ("class:msg-user-label", "  you"),
                ("class:msg-sep",        f"  {msg.ts.strftime('%H:%M')}"),
            ])
        elif msg.role == Role.APP:
            self._line([
                ("class:msg-bot-label", "  app"),
                ("class:msg-sep",       f"  {msg.ts.strftime('%H:%M')}"),
            ])
        elif msg.role == Role.SYSTEM:
            self._line([("class:msg-warn",  "  ⚙  system")])
        elif msg.role == Role.ERROR:
            self._line([("class:msg-error", "  ✖  error")])

        self._line([("", "")])
        for para in msg.content.split("\n"):
            self._wrap(para, w, style="class:msg-text", indent=4)
        self._line([("", "")])

    def push_notice(self, text: str, style: str = "class:msg-sep"):
        self._line([(style, f"  {text}")])

    def push_log_entry(
        self,
        cmd_text: str,
        output: "List[List[Tuple[str, str]]]",
        success: bool = True,
    ):
        """
        Append one command + its full output atomically to the log.

        Collects all lines into a local batch first, then extends self._lines
        in one shot — the buffer is always in a consistent state and the
        caller only needs to invalidate the app once.

          cmd_text  the raw command string the user typed
          output    list of lines; each line is a list of (style, text) pairs
          success   controls the trailing ✔ / ✖ icon
        """
        ts    = datetime.now().strftime("%H:%M")
        batch: List[List[Tuple[str, str]]] = []

        batch.append([
            ("class:input-prompt", f"  > {cmd_text}"),
            ("class:msg-sep",      f"  {ts}"),
        ])
        for frags in output:
            batch.append([("", "  ")] + frags)
        batch.append([("class:msg-success" if success else "class:msg-error",
                        "  ✔" if success else "  ✖")])
        batch.append([("", "")])

        self._lines.extend(batch)

    def push_welcome(self, title: str, version: str, width: int):
        self._line([("", "")])
        self._line([
            ("class:header-logo", f"  ◆ {title}"),
            ("class:header-cost", f"  v{version}"),
        ])
        self._line([("", "")])
        self._line([("class:msg-sep", "  Type a message, or a command (try  help).")])
        self._line([("", "")])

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

    # ── render (called every prompt_toolkit repaint) ──────────────────────────

    def render(self) -> FormattedText:
        # sync size on every repaint — handles terminal resize automatically
        w, h_term = shutil.get_terminal_size((80, 24))
        self._width  = w
        self._height = max(1, h_term - 5)  # 5 fixed rows

        total   = len(self._lines)
        h       = self._height
        start   = max(0, total - h - self._scroll)
        visible = self._lines[start : start + h]

        frags: List[Tuple[str, str]] = []
        for i, line in enumerate(visible):
            if i > 0:
                frags.append(("", "\n"))
            frags.extend(line) if line else frags.append(("", " "))

        for _ in range(h - len(visible)):
            frags.append(("", "\n "))

        return FormattedText(frags)

    # ── internal helpers ──────────────────────────────────────────────────────

    def _line(self, frags: List[Tuple[str, str]]):
        self._lines.append(frags)

    def _separator(self, width: int):
        self._line([("class:msg-sep", "  " + "─" * (width - 4))])

    def _wrap(self, text: str, width: int, style: str, indent: int):
        max_w = width - indent - 1
        if max_w < 1:
            max_w = 1
        if not text.strip():
            self._line([("", " " * indent)])
            return
        words = text.split(" ")
        buf: List[str] = []
        buf_len = 0
        for word in words:
            wl  = len(word)
            sep = 1 if buf else 0
            if buf and buf_len + sep + wl > max_w:
                self._line([("", " " * indent), (style, " ".join(buf))])
                buf, buf_len = [word], wl
            else:
                if buf:
                    buf_len += sep
                buf.append(word)
                buf_len += wl
        if buf:
            self._line([("", " " * indent), (style, " ".join(buf))])


# ── Static UI controls ────────────────────────────────────────────────────────

def _border_ctrl() -> FormattedTextControl:
    def _text() -> FormattedText:
        w, _ = shutil.get_terminal_size((80, 24))
        return FormattedText([("class:input-border", "─" * (w - 1))])
    return FormattedTextControl(text=_text, focusable=False)


def _header_ctrl(title: str) -> FormattedTextControl:
    def _text() -> FormattedText:
        ts = datetime.now().strftime("%H:%M")
        return FormattedText([
            ("class:header-logo",  f" ◆ {title}"),
            ("class:msg-sep",      "  ·  "),
            ("class:header-cost",  f"v{VERSION}"),
            ("class:msg-sep",      f"  [{ts}]"),
        ])
    return FormattedTextControl(text=_text, focusable=False)


def _status_ctrl() -> FormattedTextControl:
    shortcuts = [
        ("class:status-key",   "alt+enter"),  ("class:status-label", " command  "),
        ("class:status-key",   "↑↓"),       ("class:status-label", " history  "),
        ("class:status-key",   "pgup/dn"),  ("class:status-label", " scroll  "),
        ("class:status-key",   "ctrl+c"),   ("class:status-label", " exit"),
    ]
    return FormattedTextControl(
        text=lambda: FormattedText([("class:status-label", " ")] + shortcuts),
        focusable=False,
    )


def _prompt_ctrl() -> FormattedTextControl:
    return FormattedTextControl(
        text=FormattedText([("class:input-prompt", " > ")]),
        focusable=False,
    )


# ── Main UI class ─────────────────────────────────────────────────────────────

class AppUI:
    """
    Full-screen terminal UI.

    Quick start:
        ui = AppUI(title="myapp")
        ui.set_on_submit(lambda text: ...)   # called when user hits Enter
        ui.run()

    Push content at any time (even from background threads via app.invalidate):
        ui.push_message(Message(Role.APP, "Hello!"))
        ui.push_notice("done.", style="class:msg-success")
        ui.set_loading(True / False)
    """

    def __init__(self, title: str = "app"):
        self.title      = title
        self._messages: List[Message] = []
        self._loading   = False

        self._on_submit:  Optional[Callable[[str], None]]           = None
        self._on_command: Optional[Callable[[str, List[str]], None]] = None

        self._fb  = ConversationFramebuffer()
        self._app: Optional[Application] = None

        w, h = shutil.get_terminal_size((80, 24))
        self._fb.resize(w, max(1, h - 5))  # 5 fixed rows: header+border×2+input+status
        self._build_app()

    # ── public API ────────────────────────────────────────────────────────────

    def push_message(self, msg: Message):
        self._messages.append(msg)
        w, _ = shutil.get_terminal_size((80, 24))
        self._fb.push_message(msg, width=w)
        if self._app:
            self._app.invalidate()

    def push_notice(self, text: str, style: str = "class:msg-sep"):
        self._fb.push_notice(text, style)
        if self._app:
            self._app.invalidate()

    def set_loading(self, state: bool):
        self._loading = state
        if self._app:
            self._app.invalidate()

    def set_on_submit(self, fn: Callable[[str], None]):
        """Called with the raw input text when the user presses Enter."""
        self._on_submit = fn

    def set_on_command(self, fn: Callable[[str, List[str]], None]):
        """Called for any command not handled internally."""
        self._on_command = fn

    def clear(self):
        self._messages.clear()
        self._fb.clear()
        w, h = shutil.get_terminal_size((80, 24))
        self._fb.push_welcome(self.title, VERSION, w)
        if self._app:
            self._app.invalidate()

    # ── build ─────────────────────────────────────────────────────────────────

    def _build_app(self):
        input_buf = Buffer(
            name="input",
            history=InMemoryHistory(),
            completer=CommandCompleter(),
            complete_while_typing=True,
            multiline=False,
        )

        msg_ctrl = FormattedTextControl(text=self._fb.render, focusable=False)

        loading_ctrl = FormattedTextControl(
            text=lambda: FormattedText([
                ("class:msg-bot-label", "  app"),
                ("class:msg-sep",       "  "),
                ("class:msg-text",      "▋"),
            ]),
            focusable=False,
        )

        layout = Layout(
            FloatContainer(
                content=HSplit([
                    Window(_header_ctrl(self.title), height=1),
                    Window(msg_ctrl, wrap_lines=False, dont_extend_height=False),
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
                            wrap_lines=True,          # visual word wrap
                            dont_extend_height=True,
                        ),
                    ], height=D(min=1, max=8)),
                    Window(_border_ctrl(), height=1),
                    Window(_status_ctrl(), height=1),
                ]),
                floats=[Float(
                    xcursor=True, ycursor=True,
                    content=ConditionalContainer(
                        CompletionsMenu(max_height=10, scroll_offset=1),
                        filter=Condition(lambda: not self._loading),
                    ),
                )],
            ),
            focused_element=input_buf,
        )

        kb = KeyBindings()

        # ── submit message (enter) ─────────────────────────────────────────────
        @kb.add("enter")
        def _send_message(event: KeyPressEvent):
            text = input_buf.text.strip()
            if not text:
                return
            input_buf.append_to_history()
            input_buf.reset()
            self._submit_message(text)

        # ── submit command (shift+enter) ─────────────────────────────────────────
        @kb.add("escape", "enter")   # alt+enter — único jeito portável de "shift+enter"
        @kb.add("c-j")               # ctrl+j — alternativa via teclado
        def _send_command(event: KeyPressEvent):
            text = input_buf.text.strip()
            if not text:
                return
            input_buf.append_to_history()
            input_buf.reset()
            self._submit_command(text, event.app)

        # ── history navigation ─────────────────────────────────────────────────
        @kb.add("up")
        def _hist_prev(event: KeyPressEvent):
            b = event.current_buffer
            if b.complete_state:
                b.complete_previous()
            else:
                b.auto_up(count=1)

        @kb.add("down")
        def _hist_next(event: KeyPressEvent):
            b = event.current_buffer
            if b.complete_state:
                b.complete_next()
            else:
                b.auto_down(count=1)

        # ── line navigation (home/end handle wrapped lines) ────────────────────
        @kb.add("home")
        def _home(event: KeyPressEvent):
            event.current_buffer.cursor_position = 0

        @kb.add("end")
        def _end(event: KeyPressEvent):
            b = event.current_buffer
            b.cursor_position = len(b.text)

        # ── interrupt / exit ───────────────────────────────────────────────────
        @kb.add("c-c")
        def _interrupt(event: KeyPressEvent):
            if self._loading:
                self.set_loading(False)
                self._fb.push_log_entry("^C", [[("class:msg-warn", "interrupted")]], success=False)
                self._app.invalidate()
            else:
                event.app.exit()

        @kb.add("c-d")
        def _eof(event: KeyPressEvent):
            event.app.exit()

        # ── scroll messages ────────────────────────────────────────────────────
        @kb.add("pageup")
        def _scroll_up(event: KeyPressEvent):
            self._fb.scroll_up(10)
            event.app.invalidate()

        @kb.add("pagedown")
        def _scroll_dn(event: KeyPressEvent):
            self._fb.scroll_down(10)
            event.app.invalidate()

        @kb.add("c-home")
        def _scroll_top(event: KeyPressEvent):
            self._fb.scroll_top()
            event.app.invalidate()

        @kb.add("c-end")
        def _scroll_bot(event: KeyPressEvent):
            self._fb.scroll_bottom()
            event.app.invalidate()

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

    # ── submit handlers ───────────────────────────────────────────────────────

    def _submit_message(self, text: str):
        self._submit_command(text, self._app)

    def _submit_command(self, text: str, app: Application):
        parts = text.strip().split(None, 1)
        name  = parts[0].lower()
        args  = parts[1].split() if len(parts) > 1 else []
        cmd   = lookup(name)

        if not cmd:
            self._fb.push_log_entry(
                text,
                [[("class:msg-error", f"Unknown command: '{name}'")]],
                success=False,
            )
            self._app.invalidate()
            return

        if cmd.name == "exit":
            app.exit()
            return

        output, success = self._run_builtin(cmd, args)
        self._fb.push_log_entry(text, output, success=success)
        self._app.invalidate()

    # ── built-in runner — returns (output_lines, success) ────────────────────

    def _run_builtin(
        self, cmd: "Command", args: List[str]
    ) -> "Tuple[List[List[Tuple[str,str]]], bool]":
        """Execute a built-in command and return its output lines + success flag."""

        if cmd.name == "help":
            sep = [("class:msg-sep", "─" * 48)]
            lines: List[List[Tuple[str, str]]] = [sep]
            for c in COMMANDS:
                aliases = f"  [{', '.join(c.aliases)}]" if c.aliases else ""
                lines.append([
                    ("class:status-key", f"{c.name:<12}"),
                    ("class:msg-text",   c.description),
                    ("class:msg-sep",    aliases),
                ])
            lines.append(sep)
            return lines, True

        if cmd.name == "version":
            return [[("class:msg-text", f"{self.title}  v{VERSION}")]], True

        if cmd.name == "copy":
            return self._copy_lines()

        if self._on_command:
            result = self._on_command(cmd.name, args)
            # handler may return List[List[Tuple]] or None
            if isinstance(result, list):
                return result, True
            return [[("class:msg-text", "ok")]], True

        return [[("class:msg-error", f"no handler for '{cmd.name}'")]], False

    def _copy_lines(self) -> "Tuple[List[List[Tuple[str,str]]], bool]":
        for msg in reversed(self._messages):
            if msg.role == Role.APP:
                try:
                    import pyperclip
                    pyperclip.copy(msg.content)
                    return [[("class:msg-text", "copied to clipboard")]], True
                except Exception as e:
                    return [[("class:msg-error", str(e))]], False
        return [[("class:msg-error", "no output to copy")]], False

    # ── run ───────────────────────────────────────────────────────────────────

    async def run_async(self):
        w, h = shutil.get_terminal_size((80, 24))
        self._fb.push_welcome(self.title, VERSION, w)
        await self._app.run_async()

    def run(self):
        asyncio.run(self.run_async())
