"""Renders a cover letter as a PDF for forms that only take a file."""

import re
from pathlib import Path

from fpdf import FPDF

FONT = Path("/System/Library/Fonts/Supplemental/Georgia.ttf")


def render(text: str, name: str, contact: str, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    pdf = FPDF(format="Letter")
    pdf.set_margins(25, 25)
    pdf.set_auto_page_break(True, 25)
    pdf.add_page()
    if FONT.exists():
        pdf.add_font("Body", fname=str(FONT))
        face = "Body"
    else:
        face, text = "Times", text.encode("latin-1", "replace").decode("latin-1")
    pdf.set_font(face, size=15)
    pdf.cell(0, 8, name, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(face, size=9.5)
    pdf.cell(0, 6, contact, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(8)
    pdf.set_font(face, size=11)
    for para in re.split(r"\n\s*\n", text.strip()):
        pdf.multi_cell(0, 5.8, para.strip(), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3.5)
    safe = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_") or "Applicant"
    path = folder / f"{safe}_Cover_Letter.pdf"
    pdf.output(str(path))
    path.chmod(0o600)
    return path
