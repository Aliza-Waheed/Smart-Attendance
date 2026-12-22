"""
Downloadable Excel (.xlsx) and PDF (.pdf) attendance report generator.
Uses pure-Python `openpyxl` and `fpdf2` (compatible with Windows and Vercel Linux).
"""

from collections.abc import Sequence
from io import BytesIO

from fpdf import FPDF
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.time_utils import format_pkt, utc_now


def build_excel_bytes(
    title: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[object]],
) -> bytes:
    """Generate a formatted .xlsx workbook in memory."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = title[:31] or "Report"

    # Title banner
    ws.append([title])
    ws.append([f"Generated: {format_pkt(utc_now(), '%Y-%m-%d %H:%M:%S PKT')}"])
    ws.append([])

    title_cell = ws["A1"]
    title_cell.font = Font(size=14, bold=True, color="0F172A")
    ws["A2"].font = Font(size=10, italic=True, color="475569")

    # Header row
    ws.append(list(headers))
    header_row_idx = 4
    header_fill = PatternFill(start_color="4F46E5", end_color="4F46E5", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF")
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=header_row_idx, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="left", vertical="center")

    # Data rows
    for row in rows:
        ws.append(["" if v is None else v for v in row])

    # Auto-fit column widths
    for col_idx, header in enumerate(headers, start=1):
        max_len = len(str(header))
        for row in rows:
            if col_idx - 1 < len(row) and row[col_idx - 1] is not None:
                max_len = max(max_len, len(str(row[col_idx - 1])))
        col_letter = get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = min(42, max(12, max_len + 3))

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _ascii_safe(text: object) -> str:
    """Sanitize strings for built-in Helvetica core PDF font without Unicode crashes."""
    raw = "" if text is None else str(text)
    cleaned = raw.replace("—", "-").replace("–", "-").replace("·", "|").replace("•", "*")
    return cleaned.encode("latin-1", "replace").decode("latin-1")


def build_pdf_bytes(
    title: str,
    subtitle: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[object]],
) -> bytes:
    """Generate a clean landscape A4 PDF attendance report in memory."""
    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=12)
    pdf.add_page()

    # Header
    pdf.set_font("Helvetica", "B", 15)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 8, _ascii_safe(title), new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(100, 116, 139)
    generated = format_pkt(utc_now(), "%Y-%m-%d %H:%M:%S PKT")
    pdf.cell(
        0,
        5,
        _ascii_safe(f"{subtitle} | Generated: {generated}"),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.ln(3)

    usable_width = pdf.w - pdf.l_margin - pdf.r_margin
    col_count = max(1, len(headers))
    col_w = usable_width / col_count

    # Table Header
    pdf.set_fill_color(79, 70, 229)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 8)
    for h in headers:
        pdf.cell(col_w, 7, _ascii_safe(h)[:28], border=1, fill=True)
    pdf.ln()

    # Table Rows
    pdf.set_font("Helvetica", "", 8)
    pdf.set_text_color(15, 23, 42)
    if not rows:
        pdf.cell(usable_width, 8, "No matching attendance records found.", border=1, align="C")
        pdf.ln()
    else:
        for idx, row in enumerate(rows):
            fill = idx % 2 == 1
            if fill:
                pdf.set_fill_color(248, 250, 252)
            for col_i in range(col_count):
                val = row[col_i] if col_i < len(row) else ""
                pdf.cell(col_w, 6.5, _ascii_safe(val)[:32], border=1, fill=fill)
            pdf.ln()

    raw_out = pdf.output()
    return bytes(raw_out)
