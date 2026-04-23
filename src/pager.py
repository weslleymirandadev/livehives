from __future__ import annotations

from typing import List, Optional, Tuple

Frags   = List[Tuple[str, str]]
_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

_S_HEADER = "class:header-logo"
_S_SEP    = "class:msg-sep"
_S_KEY    = "class:status-key"
_S_LABEL  = "class:status-label"


class ResultPagerState:
    """Streaming-capable fullscreen pager. Worker thread calls append()/set_title(); main thread calls render()."""

    def __init__(self, title: str, initial_lines: Optional[List[Frags]] = None):
        self._title  = title
        self._lines: List[Frags] = list(initial_lines) if initial_lines else []
        self._done   = initial_lines is not None
        self._offset = 0
        self._spin_i = 0

    def append(self, line: Frags) -> None:
        self._lines.append(line)

    def set_title(self, title: str) -> None:
        self._title = title

    def set_done(self) -> None:
        self._done = True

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

    def render(self, width: int, height: int) -> List[Frags]:
        lines: List[Frags] = []
        total  = len(self._lines)
        list_h = height - 4

        if not self._done:
            self._spin_i = (self._spin_i + 1) % len(_SPINNER)
            spin = _SPINNER[self._spin_i]
        else:
            spin = "✓"

        title = f"{spin} {self._title}"
        if len(title) > width - 4:
            title = "..." + title[-(width - 7):]
        lines.append([(_S_HEADER, f"  {title}")])
        lines.append([(_S_SEP, "  " + "─" * (width - 4))])

        self._offset = max(0, min(self._offset, max(0, total - list_h)))
        for row in self._lines[self._offset: self._offset + list_h]:
            lines.append(row)

        while len(lines) < 2 + list_h:
            lines.append([("", "")])

        shown_end = min(self._offset + list_h, total)
        pct = min(int(100 * shown_end / total) if total else 100, 100)
        lines.append([(_S_SEP, "  " + "─" * (width - 4))])
        lines.append([
            (_S_KEY,   " ↑↓"),       (_S_LABEL, " rolar  "),
            (_S_KEY,   "PgUp/Dn"),   (_S_LABEL, " página  "),
            (_S_KEY,   "backspace"),  (_S_LABEL, " sair  "),
            (_S_LABEL, f"  {self._offset + 1 if total else 0}–{shown_end}/{total}  {pct}%"),
        ])
        return lines
