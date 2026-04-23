from __future__ import annotations
from dataclasses import dataclass
from typing import Tuple

from prompt_toolkit.styles import Style as PTStyle

RGB = Tuple[int, int, int]


@dataclass(frozen=True)
class Palette:
    bg:        RGB = (26,  26,  26)
    bg_popup:  RGB = (30,  30,  30)
    bg_code:   RGB = (38,  38,  38)
    text:      RGB = (204, 204, 204)
    text_dim:  RGB = (96,  96,  96)
    text_hi:   RGB = (255, 255, 255)
    orange:    RGB = (207, 106,  76)
    blue:      RGB = (107, 159, 212)
    green:     RGB = (143, 191, 138)
    red:       RGB = (215,  95,  95)
    yellow:    RGB = (215, 175,  95)
    purple:    RGB = (175, 135, 215)
    cyan:      RGB = ( 95, 215, 215)
    border:    RGB = ( 58,  58,  58)
    border_hi: RGB = ( 80,  80,  80)
    header_bg: RGB = ( 20,  20,  20)


PALETTE = Palette()


def _hex(rgb: RGB) -> str:
    r, g, b = rgb
    return f"#{r:02x}{g:02x}{b:02x}"


PT_STYLE = PTStyle.from_dict({
    "completion-menu":                         f"bg:{_hex(PALETTE.bg_popup)} {_hex(PALETTE.text)}",
    "completion-menu.completion":              f"bg:{_hex(PALETTE.bg_popup)} {_hex(PALETTE.text)}",
    "completion-menu.completion.current":      f"bg:{_hex(PALETTE.border_hi)} {_hex(PALETTE.orange)} bold",
    "completion-menu.meta.completion":         f"bg:{_hex(PALETTE.bg_popup)} {_hex(PALETTE.text_dim)}",
    "completion-menu.meta.completion.current": f"bg:{_hex(PALETTE.border_hi)} {_hex(PALETTE.text_dim)}",
    "scrollbar.background": f"bg:{_hex(PALETTE.bg_popup)}",
    "scrollbar.button":     f"bg:{_hex(PALETTE.border)}",
    "input-border":   _hex(PALETTE.border),
    "input-prompt":   f"{_hex(PALETTE.orange)} bold",
    "input-text":     _hex(PALETTE.text_hi),
    "input-hint":     f"{_hex(PALETTE.text_dim)} italic",
    "msg-user-label": f"{_hex(PALETTE.purple)} bold",
    "msg-bot-label":  f"{_hex(PALETTE.blue)} bold",
    "msg-text":       _hex(PALETTE.text),
    "msg-code":       _hex(PALETTE.cyan),
    "msg-sep":        _hex(PALETTE.border),
    "msg-error":      f"{_hex(PALETTE.red)} bold",
    "msg-warn":       _hex(PALETTE.yellow),
    "msg-success":    _hex(PALETTE.green),
    "header-logo":    f"{_hex(PALETTE.orange)} bold",
    "header-model":   _hex(PALETTE.blue),
    "header-cost":    _hex(PALETTE.text_dim),
    "header-sep":     _hex(PALETTE.border),
    "status-key":     _hex(PALETTE.blue),
    "status-label":   _hex(PALETTE.text_dim),
    "status-sep":     _hex(PALETTE.border),
    "cursor-column":  f"bg:{_hex(PALETTE.border)}",
    "cursor-line":    f"bg:{_hex(PALETTE.border)}",
    "search":         f"bg:{_hex(PALETTE.yellow)} {_hex(PALETTE.bg)} bold",
    "search.current": f"bg:{_hex(PALETTE.orange)} {_hex(PALETTE.text_hi)} bold",
})
