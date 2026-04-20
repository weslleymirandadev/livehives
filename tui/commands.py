from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .ui import AppUI


@dataclass
class Command:
    name:        str
    description: str
    usage:       str = ""
    aliases:     List[str] = field(default_factory=list)
    handler:     Optional[Callable[["AppUI", List[str]], None]] = None


COMMANDS: List[Command] = [
    Command("help",    "Show available commands",           usage="help [command]", aliases=["h", "?"]),
    Command("exit",    "Exit the application",                                      aliases=["quit", "q"]),
    Command("version", "Show version information",                                  aliases=["v", "ver"]),
    Command("history", "Browse input history",                                      aliases=["hist"]),
    Command("copy",    "Copy last output to clipboard"),
    Command("export",  "Export session to a file",         usage="export [file]"),
    Command("undo",    "Remove the last entry"),
    Command("files",   "List files in current directory",                           aliases=["ls"]),
    Command("config",  "Show or set configuration",        usage="config [key] [value]", aliases=["cfg"]),
]

_BY_NAME: Dict[str, Command] = {}
for _cmd in COMMANDS:
    _BY_NAME[_cmd.name] = _cmd
    for _alias in _cmd.aliases:
        _BY_NAME[_alias] = _cmd


def lookup(name: str) -> Optional[Command]:
    return _BY_NAME.get(name.lower())


def all_names() -> List[str]:
    return sorted(c.name for c in COMMANDS)
