"""Forensics commands — no "/" prefix."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class Command:
    name:        str
    description: str
    usage:       str = ""
    aliases:     List[str] = field(default_factory=list)


COMMANDS: List[Command] = [
    Command("help",   "Show available commands",
            usage="help"),
    Command("exit",   "Exit livehives",
            usage="exit",                    aliases=["quit", "q"]),
    Command("load",   "Load a registry hive file",
            usage="load <path>"),
    Command("unload", "Unload the current hive",
            usage="unload"),
    Command("cd",     "Navigate the registry tree  (cd alone = root)",
            usage="cd [path]"),
    Command("show",    "Show values of the current key",
            usage="show [> report]"),
    Command("hexdump", "Open interactive hex viewer for a value",
            usage="hexdump <value_name>"),
    Command("report",       "Open markdown editor / generate PDF",
            usage="report [generate <file.pdf>]"),
    Command("set-filter",   "Set a persistent filter  (search | timeline)",
            usage="set-filter search <pattern>  |  timeline <range>",
            aliases=["sf"]),
    Command("unset-filter", "Remove the active filter",
            usage="unset-filter",
            aliases=["uf"]),
]

_BY_NAME: Dict[str, Command] = {}
for _cmd in COMMANDS:
    _BY_NAME[_cmd.name] = _cmd
    for _alias in _cmd.aliases:
        _BY_NAME[_alias] = _cmd


def lookup(name: str) -> Optional[Command]:
    return _BY_NAME.get(name.lower())
