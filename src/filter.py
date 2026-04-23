from __future__ import annotations

import re as _re
from datetime import datetime, timezone as _tz
from typing import List, Optional, Tuple

from .hive import SubkeyInfo


class FilterState:
    def __init__(
        self,
        kind:    str,
        pattern: Optional[str]      = None,
        start:   Optional[datetime] = None,
        end:     Optional[datetime] = None,
    ):
        self.kind    = kind
        self.pattern = pattern
        self.start   = start
        self.end     = end
        self._rx = _re.compile(pattern, _re.IGNORECASE) if pattern else None

    def label(self) -> str:
        if self.kind in ("grep", "search"):
            return f"{self.kind}:{self.pattern}"
        parts = []
        if self.start:
            parts.append(self.start.strftime("%d/%m/%Y %H:%M"))
        if self.end:
            parts.append(self.end.strftime("%d/%m/%Y %H:%M"))
        return "timeline:" + "→".join(parts)

    def value_matches(self, name: str, value_str: str) -> bool:
        if self._rx is None:
            return True
        return bool(self._rx.search(name) or self._rx.search(value_str))

    def subkey_filter(self, items: List[SubkeyInfo]) -> List[SubkeyInfo]:
        if self.kind == "timeline":
            return [sk for sk in items if self._ts_ok(sk.timestamp)]
        if self.kind == "search" and self._rx:
            return [sk for sk in items if self._rx.search(sk.name)]
        return items

    def key_ts_matches(self, ts: Optional[datetime]) -> bool:
        if self.kind != "timeline":
            return True
        return self._ts_ok(ts)

    def _ts_ok(self, ts: Optional[datetime]) -> bool:
        if ts is None:
            return False
        if self.start and ts < self.start:
            return False
        if self.end and ts > self.end:
            return False
        return True


def parse_timeline_arg(arg: str) -> Tuple[Optional[datetime], Optional[datetime], int]:
    import re as _re2

    arg = arg.strip()
    if not arg:
        return None, None, 20
    if arg.isdigit():
        return None, None, int(arg)

    D = r'\d{2}/\d{2}/\d{4}'
    T = r'\d{2}:\d{2}'

    def pd(s: str) -> datetime:
        return datetime.strptime(s, "%d/%m/%Y").replace(tzinfo=_tz.utc)

    def pt(s: str) -> Tuple[int, int]:
        t = datetime.strptime(s, "%H:%M")
        return t.hour, t.minute

    def combine(base: datetime, hm: Tuple[int, int]) -> datetime:
        return base.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0, tzinfo=_tz.utc)

    def end_of_day(base: datetime) -> datetime:
        return base.replace(hour=23, minute=59, second=59, microsecond=999999, tzinfo=_tz.utc)

    m = _re2.fullmatch(rf'({D})-({D})\s+({T})-({T})', arg)
    if m:
        return (combine(pd(m.group(1)), pt(m.group(3))),
                combine(pd(m.group(2)), pt(m.group(4))), 0)

    m = _re2.fullmatch(rf'({D})-({D})', arg)
    if m:
        return pd(m.group(1)), end_of_day(pd(m.group(2))), 0

    m = _re2.fullmatch(rf'({D})\s+({T})-({T})', arg)
    if m:
        base = pd(m.group(1))
        return combine(base, pt(m.group(2))), combine(base, pt(m.group(3))), 0

    m = _re2.fullmatch(rf'({D})', arg)
    if m:
        base = pd(m.group(1))
        return base, end_of_day(base), 0

    raise ValueError(
        f"Formato inválido: '{arg}'\n"
        "  Aceito: DD/MM/YYYY  |  DD/MM/YYYY HH:MM-HH:MM  |  "
        "DD/MM/YYYY-DD/MM/YYYY  |  DD/MM/YYYY-DD/MM/YYYY HH:MM-HH:MM"
    )
