from __future__ import annotations

import os
from pathlib import Path

from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText

from .commands import COMMANDS
from .hive import HiveError, HiveManager


class CommandCompleter(Completer):
    def __init__(self, hive: HiveManager):
        self._hive = hive

    def get_completions(self, document: Document, event: CompleteEvent):
        text   = document.text_before_cursor.lstrip()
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
        if partial_path:
            p = Path(partial_path)
            if partial_path.endswith(("/", os.sep)):
                parent, prefix = p, ""
            else:
                parent, prefix = p.parent, p.name
        else:
            parent, prefix = Path("."), ""

        try:
            entries = sorted(parent.iterdir(), key=lambda e: (e.is_file(), e.name.lower()))
        except (PermissionError, FileNotFoundError, OSError):
            return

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
