"""
BrowseState — interactive keyboard-driven registry tree navigation.

Used when the user types  `cd`  with no arguments.  The messages area is
replaced by a breadcrumb + scrollable list of subkeys; the caller manages
key routing while this state is active.
"""

from __future__ import annotations

from typing import Callable, List, Optional, Tuple

from .hive import HiveManager, HiveError, SubkeyInfo

# Style aliases (prompt_toolkit class names)
S_HEADER  = "class:header-logo"
S_SEP     = "class:msg-sep"
S_CURSOR  = "class:input-prompt"
S_NORMAL  = "class:msg-text"
S_DIM     = "class:msg-sep"
S_KEY     = "class:status-key"
S_LABEL   = "class:status-label"
S_HAS_CH  = "class:header-model"   # blue — key has children
S_LEAF    = "class:msg-sep"        # dim — leaf key

Frags = List[Tuple[str, str]]


class BrowseState:
    """
    Manages one interactive browsing session inside a hive.

    Path stack: each entry is a list of key-name components.  Descending
    pushes a new frame; pressing Escape pops it.
    """

    def __init__(
        self,
        hive: HiveManager,
        filter_fn: Optional[Callable[[List[SubkeyInfo]], List[SubkeyInfo]]] = None,
    ):
        self._hive      = hive
        self._filter_fn = filter_fn
        # Build full stack from root to current position so Backspace can reach root
        parts = list(hive._parts)
        self._stack: List[List[str]] = [parts[:i] for i in range(len(parts) + 1)]
        self._idx    = 0
        self._offset = 0
        self._items: List[SubkeyInfo] = []
        self._error: Optional[str] = None
        self._refresh()

    # ── state ─────────────────────────────────────────────────────────────────

    @property
    def current_parts(self) -> List[str]:
        return self._stack[-1]

    @property
    def current_path_str(self) -> str:
        p = self.current_parts
        return "\\" + "\\".join(p) if p else "\\"

    @property
    def selected(self) -> Optional[SubkeyInfo]:
        return self._items[self._idx] if self._items else None

    # ── actions ───────────────────────────────────────────────────────────────

    def move_up(self):
        if self._idx > 0:
            self._idx -= 1

    def move_down(self):
        if self._idx < len(self._items) - 1:
            self._idx += 1

    def select(self) -> Optional[str]:
        """
        Descend into selected key if it has children, else return the full path.
        Returns the chosen path string when selection is final, None when descending.
        """
        if not self._items:
            return self.current_path_str

        item = self._items[self._idx]
        new_parts = self.current_parts + [item.name]

        if item.has_children:
            self._stack.append(new_parts)
            self._idx = 0
            self._offset = 0
            self._refresh()
            return None
        else:
            # Leaf — return the full path
            return "\\" + "\\".join(new_parts)

    def go_back(self) -> bool:
        """Pop one level.  Returns False when already at root level."""
        if len(self._stack) <= 1:
            return False
        self._stack.pop()
        self._idx = 0
        self._offset = 0
        self._refresh()
        return True

    def confirm(self) -> str:
        """Return the currently highlighted key's full path (even if it has children)."""
        if not self._items:
            return self.current_path_str
        item = self._items[self._idx]
        parts = self.current_parts + [item.name]
        return "\\" + "\\".join(parts)

    # ── rendering ─────────────────────────────────────────────────────────────

    def render(self, width: int, height: int) -> List[Frags]:
        """
        Produce a list of Frags (one per line) that fill *height* rows.
        Called on every prompt_toolkit repaint while browse mode is active.
        """
        lines: List[Frags] = []

        # ── breadcrumb header ─────────────────────────────────────────────────
        crumb = self.current_path_str
        if len(crumb) > width - 4:
            crumb = "..." + crumb[-(width - 7):]
        lines.append([(S_HEADER, f"  {crumb}")])
        lines.append([(S_SEP, "  " + "─" * (width - 4))])

        # ── subkey list ───────────────────────────────────────────────────────
        list_height = height - 5   # header(2) + sep(1) + footer_sep(1) + hint(1)

        if self._error:
            lines.append([(S_LABEL, f"  ✖ {self._error}")])
        elif not self._items:
            lines.append([(S_DIM, "  (no subkeys)")])
        else:
            # Ensure selected item is visible
            if self._idx < self._offset:
                self._offset = self._idx
            elif self._idx >= self._offset + list_height:
                self._offset = self._idx - list_height + 1

            for i, item in enumerate(self._items[self._offset: self._offset + list_height]):
                real_i   = self._offset + i
                selected = real_i == self._idx
                cursor   = ">" if selected else " "
                icon     = "[+]" if item.has_children else "[ ]"
                icon_s   = S_HAS_CH if item.has_children else S_LEAF
                name_s   = S_CURSOR if selected else S_NORMAL

                # Compute available width for the name
                ts   = item.ts_str              # "YYYY-MM-DD HH:MM"
                fixed = 2 + 2 + 4 + 2 + len(ts)   # indent+cursor+icon+gap+ts
                max_name = max(8, width - fixed - 2)

                name = item.name
                if len(name) > max_name:
                    name = "..." + name[-(max_name - 3):]

                lines.append([
                    (S_CURSOR if selected else S_DIM, f"  {cursor} "),
                    (icon_s,  f"{icon} "),
                    (name_s,  f"{name:<{max_name}}"),
                    (S_DIM,   f"  {ts}"),
                ])

        # Pad to list_height
        while len(lines) < 2 + list_height:
            lines.append([("", "")])

        # ── footer ────────────────────────────────────────────────────────────
        lines.append([(S_SEP, "  " + "─" * (width - 4))])
        lines.append([
            (S_KEY,   " ↑↓"),   (S_LABEL, " navegar  "),
            (S_KEY,   "space"), (S_LABEL, " entrar/selecionar  "),
            (S_KEY,   "esc"),   (S_LABEL, " voltar  "),
            (S_KEY,   "enter"), (S_LABEL, " confirmar"),
        ])
        return lines

    # ── private ───────────────────────────────────────────────────────────────

    def _refresh(self):
        self._error = None
        try:
            items = self._hive.subkeys_at(self.current_parts)
            self._items = self._filter_fn(items) if self._filter_fn else items
        except HiveError as e:
            self._error = str(e)
            self._items = []
        # Keep idx in bounds
        if self._items:
            self._idx = max(0, min(self._idx, len(self._items) - 1))
        else:
            self._idx = 0
