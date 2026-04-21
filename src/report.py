"""ReportBuffer — accumulates show-captures, editable markdown, PDF export."""

from __future__ import annotations

import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .hive import ValueInfo


def _coerce_bytes(vtype: str, value: object):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if vtype in ("REG_BINARY", "REG_NONE") and isinstance(value, str):
        try:
            return bytes.fromhex(value)
        except ValueError:
            return value.encode("utf-8", errors="replace")
    return None


def _fmt_value_md(vtype: str, value: object) -> str:
    """Format a registry value for markdown (table cell). Max ~120 chars."""
    raw = _coerce_bytes(vtype, value)
    if raw is not None:
        n = len(raw)
        hex_part = " ".join(f"{b:02x}" for b in raw[:32])
        return hex_part + (f"  …+{n - 32}B" if n > 32 else f"  ({n}B)")
    if vtype in ("REG_DWORD", "REG_DWORD_BIG_ENDIAN") and isinstance(value, int):
        return f"0x{value:08X} ({value})"
    if vtype == "REG_QWORD" and isinstance(value, int):
        return f"0x{value:016X} ({value})"
    if vtype == "REG_MULTI_SZ" and isinstance(value, list):
        joined = " | ".join(str(s) for s in value)
        return joined[:120] + ("..." if len(joined) > 120 else "")
    s = str(value)
    return s[:120] + ("..." if len(s) > 120 else "")


class ReportBuffer:
    """
    Holds the full markdown content of the in-progress report.

    Content grows via append_section() (triggered by  show > report).
    The in-app editor reads/writes get_content()/set_content().
    Ctrl-S in the editor calls save_to_tmp() which persists to a single
    temp file (reused across saves).
    """

    def __init__(self):
        self._content: str = ""
        self._section_count: int = 0
        self._tmp_path: Optional[Path] = None

    # ── public API ─────────────────────────────────────────────────────────────

    @property
    def section_count(self) -> int:
        return self._section_count

    @property
    def tmp_path(self) -> Optional[Path]:
        return self._tmp_path

    def get_content(self) -> str:
        return self._content

    def set_content(self, content: str) -> None:
        self._content = content

    def append_section(
        self,
        hive_name: str,
        reg_path: str,
        timestamp: Optional[datetime],
        values: "List[ValueInfo]",
    ) -> None:
        ts_s = timestamp.strftime("%Y-%m-%d %H:%M UTC") if timestamp else "—"
        lines = [
            f"## {hive_name}:{reg_path} - {ts_s}",
            "",
            "| Nome | Tipo | Valor |",
            "|------|------|-------|",
        ]
        for v in values:
            val_str = _fmt_value_md(v.value_type, v.value)
            lines.append(f"| `{v.name}` | {v.value_type} | `{val_str}` |")
        lines.append("")
        self._content += "\n" + "\n".join(lines) + "\n\n"
        self._section_count += 1

    def save_to_tmp(self) -> Path:
        """Write current content to a persistent temp file; return its path."""
        if self._tmp_path is None:
            fd, path = tempfile.mkstemp(suffix=".md", prefix="livehives_report_")
            os.close(fd)
            self._tmp_path = Path(path)
        self._tmp_path.write_text(self._content, encoding="utf-8")
        return self._tmp_path

    def generate_pdf(self, output_path: str) -> None:
        from fpdf import FPDF

        pdf = FPDF()
        pdf.set_auto_page_break(auto=True, margin=15)
        pdf.add_page()
        pdf.set_font("Helvetica", size=10)

        for line in self._content.splitlines():
            if line.startswith("## "):
                pdf.set_font("Helvetica", style="B", size=13)
                pdf.ln(3)
                pdf.cell(0, 8, line[3:], new_x="LMARGIN", new_y="NEXT")
                pdf.set_font("Helvetica", size=10)
            elif line.startswith("---"):
                pdf.ln(2)
                pdf.line(pdf.get_x(), pdf.get_y(), pdf.get_x() + 180, pdf.get_y())
                pdf.ln(2)
            elif line.startswith("|"):
                # skip markdown separator rows (|---|---|)
                if all(c in "-|: " for c in line):
                    continue
                cells = [c.strip() for c in line.strip("|").split("|")]
                if not cells:
                    continue
                col_w = pdf.epw / len(cells)
                for cell in cells:
                    clean = cell.strip("`*_")
                    if len(clean) > 30:
                        clean = clean[:27] + "..."
                    pdf.cell(col_w, 6, clean, border=1)
                pdf.ln()
            else:
                safe = line.encode("latin-1", errors="replace").decode("latin-1")
                pdf.multi_cell(0, 5, safe)

        pdf.output(output_path)
