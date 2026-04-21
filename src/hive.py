"""HiveManager — thin wrapper around regipy for forensic registry analysis."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Iterator, List, NamedTuple, Optional, Tuple

from regipy.registry import RegistryHive, NKRecord
from regipy.exceptions import RegistryKeyNotFoundException
from regipy.utils import convert_wintime


class HiveError(Exception):
    pass


class SubkeyInfo(NamedTuple):
    name:          str
    subkey_count:  int
    values_count:  int
    timestamp:     Optional[datetime]

    @property
    def has_children(self) -> bool:
        return self.subkey_count > 0

    @property
    def ts_str(self) -> str:
        return self.timestamp.strftime("%Y-%m-%d %H:%M") if self.timestamp else ""


class ValueInfo(NamedTuple):
    name:       str
    value_type: str
    value:      object


# ── HiveManager ───────────────────────────────────────────────────────────────

class HiveManager:
    """
    Wraps a single regipy RegistryHive.

    Paths use \\ as separator internally; / is accepted as input and
    normalised automatically.  The current position is tracked as a list
    of name components so that we only ever load one level at a time.
    """

    def __init__(self):
        self._hive:    Optional[RegistryHive] = None
        self._hive_path: Optional[Path]       = None
        self._parts:   List[str]              = []   # current path components

    # ── state ─────────────────────────────────────────────────────────────────

    @property
    def loaded(self) -> bool:
        return self._hive is not None

    @property
    def hive_name(self) -> str:
        return self._hive_path.name if self._hive_path else ""

    @property
    def current_path(self) -> str:
        return "\\" + "\\".join(self._parts) if self._parts else "\\"

    # ── load / unload ─────────────────────────────────────────────────────────

    def load(self, path: str) -> None:
        p = Path(path)
        if not p.exists():
            raise HiveError(f"File not found: {path}")
        try:
            self._hive = RegistryHive(str(p))
        except Exception as e:
            raise HiveError(f"Failed to parse hive: {e}") from e
        self._hive_path = p
        self._parts = []

    def unload(self) -> None:
        self._hive = None
        self._hive_path = None
        self._parts = []

    # ── navigation ────────────────────────────────────────────────────────────

    def cd(self, path_str: str) -> None:
        """Change current key. path_str may be relative or absolute."""
        self._require_loaded()
        parts = self._resolve(path_str)
        self._get_key(parts)   # validate before committing
        self._parts = parts

    def cd_up(self) -> None:
        if self._parts:
            self._parts.pop()

    # ── query ─────────────────────────────────────────────────────────────────

    def subkeys_at(self, parts: Optional[List[str]] = None) -> List[SubkeyInfo]:
        """Return subkeys at *parts* (default: current location). Lazy — one level only."""
        self._require_loaded()
        key = self._get_key(parts if parts is not None else self._parts)
        result: List[SubkeyInfo] = []
        if not key.subkey_count:
            return result
        for sk in key.iter_subkeys():
            ts = self._ts(sk)
            result.append(SubkeyInfo(sk.name, sk.subkey_count, sk.values_count, ts))
        return result

    def values_at(self, parts: Optional[List[str]] = None) -> List[ValueInfo]:
        """Return values at *parts* (default: current location)."""
        self._require_loaded()
        key = self._get_key(parts if parts is not None else self._parts)
        result: List[ValueInfo] = []
        for v in key.iter_values():
            result.append(ValueInfo(
                name=v.name or "(Default)",
                value_type=v.value_type,
                value=v.value,
            ))
        return result

    def key_info(self, parts: Optional[List[str]] = None) -> Tuple[int, int, Optional[datetime]]:
        """Return (subkey_count, values_count, timestamp) for a key."""
        key = self._get_key(parts if parts is not None else self._parts)
        return key.subkey_count, key.values_count, self._ts(key)

    def complete(self, partial: str) -> List[SubkeyInfo]:
        """
        Return subkeys matching *partial* for tab completion.

        'partial' may contain separators:  "Soft" → root level
        "Software/" → children of Software, no prefix filter
        "Software/Mi" → children of Software starting with Mi
        """
        self._require_loaded()
        norm = partial.replace("/", "\\")

        if "\\" in norm:
            parent_str, prefix = norm.rsplit("\\", 1)
            try:
                parent_parts = self._resolve(parent_str)
            except HiveError:
                return []
        else:
            parent_parts = list(self._parts)
            prefix = norm

        try:
            subs = self.subkeys_at(parent_parts)
        except HiveError:
            return []

        if not prefix:
            return subs
        return [s for s in subs if s.name.lower().startswith(prefix.lower())]

    # ── internal ──────────────────────────────────────────────────────────────

    def _require_loaded(self):
        if not self._hive:
            raise HiveError("No hive loaded. Use: load <path>")

    def _get_key(self, parts: List[str]) -> NKRecord:
        if not parts:
            return self._hive.root
        path = "\\" + "\\".join(parts)
        try:
            return self._hive.get_key(path)
        except RegistryKeyNotFoundException as e:
            raise HiveError(str(e)) from e
        except Exception as e:
            raise HiveError(f"Error reading key: {e}") from e

    def _resolve(self, path_str: str) -> List[str]:
        """Resolve a user-supplied path to a list of components."""
        norm = path_str.strip().replace("/", "\\").strip("\\")
        if not norm:
            return []

        is_absolute = path_str.lstrip().startswith("\\") or path_str.lstrip().startswith("/")
        base = [] if is_absolute else list(self._parts)

        for part in norm.split("\\"):
            if part == "..":
                if base:
                    base.pop()
            elif part and part != ".":
                base.append(part)
        return base

    @staticmethod
    def _ts(key: NKRecord) -> Optional[datetime]:
        try:
            return convert_wintime(key.header.last_modified)
        except Exception:
            return None
