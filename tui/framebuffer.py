from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

# ── ANSI helpers ──────────────────────────────────────────────────────────────

ESC = "\x1b"
CSI = f"{ESC}["


def _cur(row: int, col: int) -> str:
    """1-based cursor move."""
    return f"{CSI}{row};{col}H"


def _sgr(*codes: int) -> str:
    return f"{CSI}{';'.join(str(c) for c in codes)}m"


def _rgb_fg(r: int, g: int, b: int) -> str:
    return f"{CSI}38;2;{r};{g};{b}m"


def _rgb_bg(r: int, g: int, b: int) -> str:
    return f"{CSI}48;2;{r};{g};{b}m"


RESET = _sgr(0)
HIDE_CURSOR = f"{CSI}?25l"
SHOW_CURSOR = f"{CSI}?25h"
ALT_SCREEN_ON  = f"{CSI}?1049h"
ALT_SCREEN_OFF = f"{CSI}?1049l"
CLEAR_SCREEN   = f"{CSI}2J{CSI}H"


# ── Style ─────────────────────────────────────────────────────────────────────

@dataclass(frozen=True, eq=True)
class Style:
    """Immutable cell style."""
    fg: Optional[Tuple[int, int, int]] = None   # RGB foreground
    bg: Optional[Tuple[int, int, int]] = None   # RGB background
    bold:      bool = False
    dim:       bool = False
    italic:    bool = False
    underline: bool = False

    def ansi(self) -> str:
        parts: List[str] = [RESET]
        if self.bold:      parts.append(_sgr(1))
        if self.dim:       parts.append(_sgr(2))
        if self.italic:    parts.append(_sgr(3))
        if self.underline: parts.append(_sgr(4))
        if self.fg:        parts.append(_rgb_fg(*self.fg))
        if self.bg:        parts.append(_rgb_bg(*self.bg))
        return "".join(parts)


PLAIN = Style()


# ── Cell ──────────────────────────────────────────────────────────────────────

@dataclass(eq=True)
class Cell:
    char:  str   = " "
    style: Style = field(default_factory=lambda: PLAIN)


_BLANK = Cell()


# ── Framebuffer ───────────────────────────────────────────────────────────────

class Framebuffer:
    """
    Double-buffered terminal framebuffer.

    Usage:
        fb = Framebuffer(width, height)
        # draw into 'next' frame:
        fb.put(x, y, "A", Style(fg=(255,200,0), bold=True))
        fb.put_str(0, 0, "Hello", Style(fg=(200,200,200)))
        # commit to terminal (writes only changed cells):
        sys.stdout.write(fb.flush())
        sys.stdout.flush()
    """

    def __init__(self, width: int, height: int):
        self.width  = width
        self.height = height
        self._current: List[List[Cell]] = self._blank_frame()
        self._next:    List[List[Cell]] = self._blank_frame()

    # ── lifecycle ─────────────────────────────────────────────────────────────

    def resize(self, width: int, height: int):
        """Call when the terminal is resized.  Forces a full redraw next flush."""
        self.width  = width
        self.height = height
        self._current = self._blank_frame()   # invalidate entire current frame
        self._next    = self._blank_frame()

    def clear_next(self):
        """Erase the *next* frame (start a fresh draw pass)."""
        self._next = self._blank_frame()

    # ── draw API ──────────────────────────────────────────────────────────────

    def put(self, x: int, y: int, char: str, style: Style = PLAIN):
        """Write a single cell into the next frame."""
        if 0 <= y < self.height and 0 <= x < self.width:
            self._next[y][x] = Cell(char, style)

    def put_str(self, x: int, y: int, text: str, style: Style = PLAIN):
        """Write a string of cells into the next frame."""
        for i, ch in enumerate(text):
            self.put(x + i, y, ch, style)

    def fill(self, x: int, y: int, w: int, h: int, char: str = " ", style: Style = PLAIN):
        """Fill a rectangle in the next frame."""
        for row in range(y, y + h):
            for col in range(x, x + w):
                self.put(col, row, char, style)

    def hline(self, x: int, y: int, length: int, char: str = "─", style: Style = PLAIN):
        """Draw a horizontal line."""
        self.put_str(x, y, char * length, style)

    def vline(self, x: int, y: int, length: int, char: str = "│", style: Style = PLAIN):
        """Draw a vertical line."""
        for i in range(length):
            self.put(x, y + i, char, style)

    # ── flush ─────────────────────────────────────────────────────────────────

    def flush(self, force: bool = False) -> str:
        """
        Diff current vs next, return ANSI string with only the changed cells.
        Swaps next→current after diffing.
        """
        out: List[str] = []
        last_style  = PLAIN
        last_row    = -2
        last_col    = -2

        for row in range(self.height):
            for col in range(self.width):
                cell = self._next[row][col]
                if not force and cell == self._current[row][col]:
                    continue

                # cursor positioning — skip if consecutive column
                if row != last_row or col != last_col + 1:
                    out.append(_cur(row + 1, col + 1))

                # style change
                if cell.style != last_style:
                    out.append(cell.style.ansi())
                    last_style = cell.style

                out.append(cell.char)
                last_row = row
                last_col = col

        if out:
            out.append(RESET)

        # swap buffers
        self._current = [row[:] for row in self._next]

        return "".join(out)

    def full_redraw(self) -> str:
        """Force a complete repaint of the next frame."""
        self._current = self._blank_frame()
        return CLEAR_SCREEN + self.flush(force=True)

    # ── helpers ───────────────────────────────────────────────────────────────

    def _blank_frame(self) -> List[List[Cell]]:
        return [[Cell() for _ in range(self.width)] for _ in range(self.height)]
