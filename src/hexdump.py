"""HexDumpState — interactive hex viewer for registry binary values."""

from __future__ import annotations

from typing import List, Optional, Set, Tuple

from .hive import ValueInfo

S_HEADER   = "class:header-logo"
S_SEP      = "class:msg-sep"
S_OFFSET   = "class:status-label"
S_HEX      = "class:msg-text"
S_HEX_HI   = "class:input-prompt"
S_ASCII    = "class:msg-sep"
S_ASCII_HI = "class:status-key"
S_KEY      = "class:status-key"
S_LABEL    = "class:status-label"
S_WARN     = "class:msg-warn"

Frags = List[Tuple[str, str]]
BPR   = 16   # bytes per row


class HexDumpState:
    """
    Interactive hex dump viewer for all REG_BINARY values of a key.

    Navigation: ↑↓ scroll rows, Tab/Shift-Tab switch between binary values.
    Search: live — caller pushes the current query via .set_search().
    Matches are highlighted; n/N (handled by caller) advance _match_idx.
    """

    def __init__(self, values: List[ValueInfo], path: str):
        self._path    = path
        self._all     = values
        # Prefer binary values; fall back to everything
        self._binary  = [v for v in values
                         if isinstance(v.value, (bytes, bytearray))
                         or (isinstance(v.value, str)
                             and v.value_type in ("REG_BINARY", "REG_NONE"))]
        self._pool    = self._binary if self._binary else values
        self._vidx    = 0
        self._offset  = 0          # first visible row index
        self._data: bytes = b""
        self._query: str  = ""
        self._matches: List[int]  = []   # byte offsets of match starts
        self._mlen:   int = 0            # length of each match in bytes
        self._midx:   int = 0            # current match index
        self._load()

    # ── public state ──────────────────────────────────────────────────────────

    @property
    def value_count(self) -> int:
        return len(self._pool)

    @property
    def current_value(self) -> ValueInfo:
        return self._pool[self._vidx]

    @property
    def match_count(self) -> int:
        return len(self._matches)

    # ── navigation ────────────────────────────────────────────────────────────

    def move_up(self):
        if self._offset > 0:
            self._offset -= 1

    def move_down(self):
        total_rows = max(1, (len(self._data) + BPR - 1) // BPR)
        if self._offset < total_rows - 1:
            self._offset += 1

    def next_value(self):
        self._vidx = (self._vidx + 1) % len(self._pool)
        self._load()

    def prev_value(self):
        self._vidx = (self._vidx - 1) % len(self._pool)
        self._load()

    def next_match(self):
        if self._matches:
            self._midx = (self._midx + 1) % len(self._matches)
            self._scroll_to_match()

    def prev_match(self):
        if self._matches:
            self._midx = (self._midx - 1) % len(self._matches)
            self._scroll_to_match()

    # ── search ────────────────────────────────────────────────────────────────

    def set_search(self, query: str):
        if query == self._query:
            return
        self._query = query
        self._matches = []
        self._mlen    = 0
        self._midx    = 0
        if not query:
            return
        needle = self._parse_hex(query)
        if needle is None:
            needle = query.encode("utf-8", errors="ignore")
        if not needle:
            return
        self._mlen = len(needle)
        start = 0
        while True:
            idx = self._data.find(needle, start)
            if idx == -1:
                break
            self._matches.append(idx)
            start = idx + 1
        if self._matches:
            self._scroll_to_match()

    # ── render ────────────────────────────────────────────────────────────────

    def render(self, width: int, height: int) -> List[Frags]:
        lines: List[Frags] = []

        # ── header ────────────────────────────────────────────────────────────
        crumb = self._path
        if len(crumb) > width - 4:
            crumb = "..." + crumb[-(width - 7):]
        lines.append([(S_HEADER, f"  {crumb}")])
        lines.append([(S_SEP, "  " + "─" * (width - 4))])

        # ── value info ────────────────────────────────────────────────────────
        v    = self.current_value
        n    = len(self._data)
        nav  = f"  [{self._vidx + 1}/{len(self._pool)}]" if len(self._pool) > 1 else ""
        mstr = (f"  match {self._midx + 1}/{len(self._matches)}"
                if self._matches else
                f"  sem resultados" if self._query else "")
        info = f"  {v.name}  [{v.value_type}  {n} bytes]{nav}{mstr}"
        lines.append([(S_LABEL, info)])
        lines.append([(S_SEP, "  " + "─" * (width - 4))])

        # ── hex dump body ─────────────────────────────────────────────────────
        list_h  = height - 6  # header(2) + info(1) + sep(1) + fsep(1) + hints(1)
        total_r = max(1, (n + BPR - 1) // BPR)
        # Clamp scroll
        self._offset = max(0, min(self._offset, max(0, total_r - list_h)))

        # Build highlight set for current match
        hi: Set[int] = set()
        if self._matches and self._mlen:
            start = self._matches[self._midx]
            hi    = set(range(start, start + self._mlen))

        for row_i in range(list_h):
            row   = self._offset + row_i
            bstart = row * BPR
            if bstart >= n and n > 0:
                lines.append([("", "")])
                continue
            chunk = self._data[bstart: bstart + BPR]

            frags: Frags = [(S_OFFSET, f"  {bstart:04x}  ")]

            # two groups of 8 hex bytes
            for gi in range(2):
                for bi in range(8):
                    ai = bstart + gi * 8 + bi
                    if ai < n:
                        b  = self._data[ai]
                        st = S_HEX_HI if ai in hi else S_HEX
                        frags.append((st, f"{b:02x} "))
                    else:
                        frags.append((S_SEP, "   "))
                if gi == 0:
                    frags.append((S_SEP, " "))   # gap between groups

            frags.append((S_SEP, " |"))

            # ASCII column
            for bi, b in enumerate(chunk):
                ai = bstart + bi
                ch = chr(b) if 0x20 <= b < 0x7F else "·"
                st = S_ASCII_HI if ai in hi else S_ASCII
                frags.append((st, ch))
            if len(chunk) < BPR:
                frags.append((S_ASCII, " " * (BPR - len(chunk))))
            frags.append((S_SEP, "|"))

            lines.append(frags)

        # Pad to full height
        while len(lines) < 4 + list_h:
            lines.append([("", "")])

        # ── footer ────────────────────────────────────────────────────────────
        lines.append([(S_SEP, "  " + "─" * (width - 4))])
        footer: Frags = [
            (S_KEY,   " ↑↓"),       (S_LABEL, " rolar  "),
            (S_KEY,   "^N/^P"),     (S_LABEL, " match  "),
        ]
        if len(self._pool) > 1:
            footer += [(S_KEY, " tab"), (S_LABEL, " próx. valor  ")]
        footer += [(S_KEY, " esc"), (S_LABEL, " sair  "),
                   (S_LABEL, "  buscar: "), (S_KEY, "digite hex ou ASCII acima")]
        lines.append(footer)
        return lines

    # ── private ───────────────────────────────────────────────────────────────

    def _load(self):
        v = self._pool[self._vidx]
        if isinstance(v.value, (bytes, bytearray)):
            self._data = bytes(v.value)
        elif isinstance(v.value, str):
            # regipy may return REG_BINARY as a hex string
            try:
                self._data = bytes.fromhex(v.value)
            except ValueError:
                self._data = v.value.encode("utf-8", errors="replace")
        else:
            self._data = str(v.value).encode("utf-8", errors="replace")
        self._offset = 0
        # Re-run search with existing query
        q = self._query
        self._query = ""      # force re-run
        self.set_search(q)

    def _scroll_to_match(self):
        self._offset = self._matches[self._midx] // BPR

    @staticmethod
    def _parse_hex(q: str) -> Optional[bytes]:
        clean = q.replace(" ", "").replace(":", "")
        if not clean or len(clean) % 2 != 0:
            return None
        try:
            return bytes.fromhex(clean)
        except ValueError:
            return None
