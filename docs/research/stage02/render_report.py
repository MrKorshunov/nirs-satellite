"""Render the editable Stage 02 Markdown reports as paginated A4 PDFs."""

from argparse import ArgumentParser
from html import escape
import os
from pathlib import Path
import re

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)


INK = colors.HexColor("#183047")
ACCENT = colors.HexColor("#0f756d")
SLATE = colors.HexColor("#48617a")
PALE = colors.HexColor("#edf3f7")
MARGIN = 45
WIDTH = A4[0] - 2 * MARGIN


def register_fonts():
    candidates = [
        (Path(os.getenv("NIRS_REPORT_FONT_DIR", "/usr/share/fonts/truetype/dejavu")),
         "DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
        (Path(os.getenv("WINDIR", "/usr/share/fonts")) / "Fonts", "arial.ttf", "arialbd.ttf"),
    ]
    for directory, normal, bold in candidates:
        if (directory / normal).is_file() and (directory / bold).is_file():
            pdfmetrics.registerFont(TTFont("Body", directory / normal))
            pdfmetrics.registerFont(TTFont("Strong", directory / bold))
            pdfmetrics.registerFontFamily("Body", normal="Body", bold="Strong",
                                          italic="Body", boldItalic="Strong")
            return
    raise FileNotFoundError("Set NIRS_REPORT_FONT_DIR to a DejaVu Sans font directory")


def style(name, size, leading, *, strong=False, color=INK, before=0, after=0, keep=False):
    return ParagraphStyle(name, fontName="Strong" if strong else "Body", fontSize=size,
                          leading=leading, textColor=color,
                          spaceBefore=before, spaceAfter=after, keepWithNext=keep,
                          splitLongWords=True)


def typography():
    return {
        "title": style("title", 24, 28, strong=True, after=14, keep=True),
        "heading": style("heading", 15, 19, strong=True, color=ACCENT, before=12, after=7, keep=True),
        "small_heading": style("small_heading", 12, 15, strong=True, before=9, after=6, keep=True),
        "body": style("body", 10.1, 14, after=6),
        "code": style("code", 8.2, 12, after=3),
        "table": style("table", 8.5, 11.6),
        "table_heading": style("table_heading", 8.4, 11.6, strong=True, color=colors.white),
        "caption": style("caption", 8.7, 12, color=SLATE, before=5, after=10),
    }


def inline(value):
    clean = escape(value.replace(chr(96), ""))
    clean = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", clean)
    return re.sub(r"\[([^\]]+)\]\(([^\s)]+)\)", r'<a color="#166876" href="\2">\1</a>', clean)


def table(lines, styles):
    cells = [[value.strip() for value in line.strip("|").split("|")] for line in lines]
    cells = [row for row in cells if not all(re.fullmatch(r"[: -]+", x) for x in row)]
    ncol = len(cells[0])
    sizes = {2: (.32, .68), 3: (.24, .26, .50), 4: (.12, .27, .27, .34),
             5: (.13, .22, .22, .21, .22), 6: (.12, .16, .17, .17, .19, .19)}
    widths = [WIDTH * part for part in sizes.get(ncol, [1 / ncol] * ncol)]
    values = [[Paragraph(inline(v), styles["table_heading" if i == 0 else "table"])
               for v in row] for i, row in enumerate(cells)]
    result = Table(values, colWidths=widths, repeatRows=1, hAlign="LEFT")
    result.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), INK),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, PALE]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
    ]))
    return result


def page(canvas, doc):
    w, h = A4
    canvas.setStrokeColor(colors.HexColor("#dce5eb"))
    canvas.setLineWidth(.7)
    canvas.line(MARGIN, h - 38, w - MARGIN, h - 38)
    canvas.line(MARGIN, 37, w - MARGIN, 37)
    canvas.setFont("Strong", 8)
    canvas.setFillColor(ACCENT)
    canvas.drawString(MARGIN, h - 31, "НИРС / ЭТАП 2")
    canvas.setFont("Body", 8)
    canvas.setFillColor(SLATE)
    canvas.drawString(MARGIN, 24, "Интеграция планирования с Basilisk")
    canvas.drawRightString(w - MARGIN, 24, f"{doc.page}")


def render(source, destination):
    styles = typography()
    story = []
    lines = source.read_text(encoding="utf-8-sig").splitlines()
    cursor, in_code = 0, False
    paragraph = []
    def flush():
        if paragraph:
            story.append(Paragraph(inline(" ".join(paragraph)), styles["body"]))
            paragraph.clear()
    while cursor < len(lines):
        line = lines[cursor].strip()
        cursor += 1
        if line.startswith(chr(96) * 3):
            flush()
            in_code = not in_code
        elif in_code:
            story.append(Paragraph(escape(line), styles["code"]))
        elif line.startswith("|"):
            flush()
            block = [line]
            while cursor < len(lines) and lines[cursor].lstrip().startswith("|"):
                block.append(lines[cursor].strip())
                cursor += 1
            story.extend([table(block, styles), Spacer(1, 10)])
        elif line.startswith("#"):
            flush()
            marker, title = line.split(" ", 1)
            key = {"#": "title", "##": "heading"}.get(marker, "small_heading")
            story.append(Paragraph(inline(title), styles[key]))
        elif line == "<!-- page -->":
            flush()
            story.append(PageBreak())
        elif line.startswith("!["):
            flush()
            caption, name = line[2:-1].split("](", 1)
            path = source.parent / name
            width, height = ImageReader(str(path)).getSize()
            ratio = min(.90 * WIDTH / width, 385 / height)
            story.append(Image(str(path), width=width * ratio, height=height * ratio, hAlign="CENTER"))
            story.append(Paragraph(inline(caption), styles["caption"]))
        elif not line:
            flush()
        elif re.match(r"^(\d+\.|-) ", line):
            flush()
            story.append(Paragraph(inline(line), styles["body"]))
        else:
            paragraph.append(line)
    flush()
    doc = SimpleDocTemplate(str(destination), pagesize=A4, topMargin=57, bottomMargin=49,
                            leftMargin=MARGIN, rightMargin=MARGIN, title="НИРС — этап 2",
                            subject="Интеграция планирования с Basilisk")
    doc.build(story, onFirstPage=page, onLaterPages=page)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path, nargs="+")
    args = parser.parse_args()
    register_fonts()
    for path in args.sources:
        render(path, path.with_suffix(".pdf"))


if __name__ == "__main__":
    main()
