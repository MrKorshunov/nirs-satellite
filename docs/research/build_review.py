"""Build the stage-IV research PDF, data tables, and editable vector/raster figures.

This utility generates documentation only. It does not implement a scheduler.
Run with the Codex primary Python runtime from the repository root.
"""

from __future__ import annotations

import csv
import html
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate, Frame, Image as PdfImage, KeepTogether, PageTemplate,
    Paragraph, Spacer, Table, TableStyle,
)

ROOT = Path(__file__).resolve().parent
FIG = ROOT / "figures"
FIG.mkdir(exist_ok=True)
NAVY = "#19324C"
TEAL = "#167C86"
PURPLE = "#61578A"
PALE = "#EAF1F5"
INK = "#1F2933"

SCENARIOS = {
    "initial": [25, 20, 20, 15, 10, 10],
    "dynamic": [40, 10, 15, 15, 10, 10],
    "resources": [15, 35, 15, 15, 10, 10],
    "compute": [15, 15, 15, 35, 10, 10],
}
SCORES = [
    ("Rocha MBH", [3, 5, 5, 2, 4, 4], "P02"),
    ("Stephenson MILP-S", [5, 2, 4, 3, 3, 4], "P04"),
    ("Barrault CP+repair+LNS", [5, 2, 4, 3, 4, 3], "P03"),
    ("Yu RLNS", [2, 5, 4, 3, 4, 4], "P16"),
    ("Antuori LS+Tempo", [2, 3, 4, 4, 4, 4], "P01"),
    ("Peng ADP-DSSR", [5, 2, 3, 2, 4, 3], "P05"),
]


def score(ratings, weights):
    return sum(a * b for a, b in zip(ratings, weights)) / 100


with (ROOT / "algorithm_selection.csv").open("w", encoding="utf-8-sig", newline="") as f:
    writer = csv.writer(f, lineterminator="\n")
    writer.writerow(["approach", "source_id", "dynamic_slew", "physical_resources", "research_extension", "compute_score", "reproducibility", "mission05_fit", *SCENARIOS])
    for name, ratings, source in SCORES:
        writer.writerow([name, source, *ratings, *(f"{score(ratings, weights):.2f}" for weights in SCENARIOS.values())])

CLASSES = [
    ("Greedy", "P01;P12", "profit / duration", "O(A^2) in P01", "yes", "pair", "conditional", "conditional", "easy", "strong", "local", "A baseline"),
    ("MILP/MIP", "P02;P04;P16", "weighted profit", "combinatorial solve", "yes", "if modeled", "yes", "yes", "costly", "model-specific", "time limit", "B/C"),
    ("CP/CP-SAT", "P01;P03", "feasibility / reward", "subproblems scale better", "yes", "needs time model", "can add", "can add", "feasible", "solver-dependent", "approximation", "alternative"),
    ("Dynamic programming", "P05", "time-dependent profit", "state explosion", "yes", "yes", "expensive", "expensive", "limited", "exact small", "multi-resource", "small oracle"),
    ("Local search", "P01;P15", "incremental reward", "bounded search", "yes", "via estimator", "via repair", "via repair", "easy", "medium", "local optimum", "alternative"),
    ("Genetic", "P16;P18", "weighted task value", "many evaluations", "yes", "yes", "yes", "yes", "easy", "seeded", "stochastic", "secondary"),
    ("ALNS/LNS", "P03;P06;P14;P16", "weighted reward", "bounded search", "yes", "yes", "by model", "by model", "strong", "varies", "operator tuning", "competitor"),
    ("Rolling horizon", "P01;P10;P12", "repeated objective", "solver cost repeated", "yes", "yes", "yes", "yes", "native", "varies", "not a solver", "future mode"),
    ("Machine learning", "P04;P08;P09;P11;P17", "reward / slew estimate", "training + inference", "yes", "yes", "by model", "by model", "fast after training", "dataset-dependent", "transfer", "estimator"),
]
with (ROOT / "algorithm_comparison.csv").open("w", encoding="utf-8-sig", newline="") as f:
    writer = csv.writer(f)
    writer.writerow(["class", "sources", "objective", "complexity_scalability", "time_windows", "dynamic_slew", "energy", "memory_and_downlink", "replanning", "reproducibility", "limitation", "mission05"])
    writer.writerows(CLASSES)


class Canvas:
    def __init__(self, stem, height=800):
        self.width, self.height = 1800, height
        self.image = Image.new("RGB", (self.width, height), "white")
        self.draw = ImageDraw.Draw(self.image)
        self.svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" height="{height}" viewBox="0 0 {self.width} {height}">', '<rect width="100%" height="100%" fill="white"/>']
        self.stem = stem
        self.font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 32)
        self.bold = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 39)

    def box(self, xy, fill=PALE, outline=NAVY, radius=18):
        self.draw.rounded_rectangle(xy, radius=radius, fill=fill, outline=outline, width=3)
        x1, y1, x2, y2 = xy
        self.svg.append(f'<rect x="{x1}" y="{y1}" width="{x2-x1}" height="{y2-y1}" rx="{radius}" fill="{fill}" stroke="{outline}" stroke-width="3"/>')

    def line(self, xy, color=TEAL, width=5):
        self.draw.line(xy, fill=color, width=width)
        self.svg.append(f'<polyline points="{','.join(f'{x},{y}' for x,y in xy)}" fill="none" stroke="{color}" stroke-width="{width}"/>')

    def txt(self, pos, value, size=32, color=INK, bold=False):
        font = self.bold if bold and size == 39 else ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf", size)
        self.draw.text(pos, value, fill=color, font=font)
        self.svg.append(f'<text x="{pos[0]}" y="{pos[1]+size}" font-family="Arial,sans-serif" font-size="{size}" font-weight="{'bold' if bold else 'normal'}" fill="{color}">{html.escape(value)}</text>')

    def save(self):
        self.image.save(FIG / f"{self.stem}.png", dpi=(240, 240))
        (FIG / f"{self.stem}.svg").write_text("\n".join(self.svg + ["</svg>"]), encoding="utf-8")


c = Canvas("method_classes", 820)
c.txt((70, 38), "Классы планирования и физическая проверка", 44, NAVY, True)
left = ["Жадный поиск", "MILP и MIP", "CP и CP-SAT", "Динамическое программирование"]
right = ["Локальный поиск", "Генетические и ALNS", "Скользящий горизонт", "Обучаемые модели"]
for i, label in enumerate(left):
    c.box((70, 125+i*120, 830, 215+i*120)); c.txt((95, 145+i*120), label, 33)
for i, label in enumerate(right):
    c.box((970, 125+i*120, 1730, 215+i*120)); c.txt((995, 145+i*120), label, 33)
c.line([(900, 600), (900, 668)], PURPLE); c.box((370, 675, 1430, 780), "#E4F3F0", TEAL)
c.txt((420, 699), "Единый физический исполнитель Mission 05", 39, NAVY, True); c.save()

c = Canvas("slew_models", 720)
c.txt((70, 36), "Время перенаведения: допущение и проверка", 44, NAVY, True)
c.box((75, 145, 845, 555)); c.txt((110, 178), "Исходный парный переход", 37, NAVY, True)
c.txt((115, 270), "i → j     τ(i,j) = const", 38); c.txt((115, 350), "Геометрия возможностей", 31)
c.txt((115, 405), "Момент и состояние не входят", 31)
c.box((955, 145, 1725, 555), "#E4F3F0", TEAL); c.txt((990, 178), "Предлагаемая оценка", 37, NAVY, True)
c.txt((995, 270), "i → j     τ̂(i,j,t,z) + запас", 36); c.txt((995, 350), "Калибровка по Mission 05", 31)
c.txt((995, 405), "Физическая проверка плана", 31)
c.line([(845, 340), (955, 340)]); c.txt((700, 610), "Эффект ещё не измерен", 34, PURPLE, True); c.save()

c = Canvas("selection_scores", 845)
c.txt((70, 34), "Инженерный рейтинг, исходные веса", 44, NAVY, True)
for i, (name, ratings, _) in enumerate(SCORES):
    y = 130+i*110
    val = score(ratings, SCENARIOS["initial"])
    c.txt((70, y), name, 29)
    c.box((780, y+8, 780+int(val*190), y+57), TEAL if i == 0 else "#8DA9BC", TEAL if i == 0 else NAVY, 8)
    c.txt((1600, y), f"{val:.2f} / 5", 30, NAVY, i == 0)
c.save()

c = Canvas("experiment_flow", 830)
c.txt((65, 30), "Парный эксперимент на одинаковых входах", 43, NAVY, True)
c.box((560, 110, 1240, 220)); c.txt((610, 139), "Задачи, окна, состояние, seed", 33)
names = ["A: жадный контроль", "B: MBH Rocha", "C: MBH + τ̂(t,z)"]
for i, name in enumerate(names):
    x = 70+i*595
    c.box((x, 330, x+540, 450), "#EAF1F5", NAVY); c.txt((x+25, 365), name, 31)
    c.line([(900, 220), (900, 275), (x+270, 275), (x+270, 330)])
    c.line([(x+270, 450), (x+270, 520), (900, 520), (900, 565)])
c.box((515, 565, 1285, 675), "#E4F3F0", TEAL); c.txt((545, 596), "Один исполнитель Mission 05", 37, NAVY, True)
c.txt((380, 745), "Факт съёмки · факт доставки · ресурсы · время", 31); c.save()


FONT_DIR = Path("C:/Windows/Fonts")
pdfmetrics.registerFont(TTFont("TimesNIRS", str(FONT_DIR / "times.ttf")))
pdfmetrics.registerFont(TTFont("TimesNIRS-Bold", str(FONT_DIR / "timesbd.ttf")))
pdfmetrics.registerFontFamily("TimesNIRS", normal="TimesNIRS", bold="TimesNIRS-Bold")
styles = getSampleStyleSheet()
style_body = ParagraphStyle("NIRSBody", fontName="TimesNIRS", fontSize=10.4, leading=14.2, textColor=colors.HexColor(INK), spaceAfter=7)
style_h1 = ParagraphStyle("NIRSH1", parent=style_body, fontName="TimesNIRS-Bold", fontSize=15, leading=19, spaceBefore=17, spaceAfter=9, keepWithNext=True, textColor=colors.HexColor(NAVY))
style_h2 = ParagraphStyle("NIRSH2", parent=style_h1, fontSize=12, leading=15, spaceBefore=11, spaceAfter=6)
style_caption = ParagraphStyle("NIRSCaption", parent=style_body, fontSize=9, leading=12, alignment=TA_CENTER, spaceBefore=3, spaceAfter=10)
style_table = ParagraphStyle("NIRSTable", parent=style_body, fontSize=7.6, leading=9.6, spaceAfter=0)
style_small = ParagraphStyle("NIRSSmall", parent=style_body, fontSize=8.7, leading=11.2, spaceAfter=4)


def inline(raw):
    raw = html.escape(raw)
    raw = re.sub(r"\[([^]]+)\]\((https?://[^)]+)\)", lambda m: f'<link href="{m.group(2)}" color="#167C86">{m.group(1)}</link>', raw)
    raw = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", raw)
    raw = re.sub(r"`([^`]+)`", r'<font color="#61578A">\1</font>', raw)
    return raw


def pdf_story(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    content = []
    paragraph = []

    def flush():
        if paragraph:
            content.append(Paragraph(inline(" ".join(paragraph)), style_body))
            paragraph.clear()

    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line:
            flush(); index += 1; continue
        if line.startswith("!["):
            flush()
            match = re.match(r"!\[(.+)\]\((.+)\)", line)
            if match:
                imgpath = ROOT / match.group(2)
                with Image.open(imgpath) as img:
                    scale = min(495/img.width, 220/img.height)
                    content.append(PdfImage(str(imgpath), width=img.width*scale, height=img.height*scale))
                content.append(Paragraph(inline(match.group(1)), style_caption))
            index += 1; continue
        if line.startswith("#"):
            flush()
            depth = len(line) - len(line.lstrip("#"))
            content.append(Paragraph(inline(line[depth:].strip()), style_h1 if depth <= 2 else style_h2))
            index += 1; continue
        if line.startswith("|") and index+1 < len(lines) and re.match(r"\|[\-:| ]+\|", lines[index+1].strip()):
            flush()
            rows = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                cells = [x.strip() for x in lines[index].strip().strip("|").split("|")]
                if not all(re.fullmatch(r"[-: ]+", x) for x in cells):
                    rows.append(cells)
                index += 1
            width = A4[0]-88
            maxes = [max(len(re.sub(r"\W", "", row[j])) for row in rows) for j in range(len(rows[0]))]
            weights = [max(5, min(30, x**0.58)) for x in maxes]
            total = sum(weights)
            colwidth = [width*w/total for w in weights]
            data = [[Paragraph(inline(cell), style_table) for cell in row] for row in rows]
            t = Table(data, colWidths=colwidth, repeatRows=1, hAlign="LEFT")
            t.setStyle(TableStyle([
                ("BACKGROUND", (0,0), (-1,0), colors.HexColor(NAVY)),
                ("TEXTCOLOR", (0,0), (-1,0), colors.white),
                ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#F3F7FA")]),
                ("GRID", (0,0), (-1,-1), 0.3, colors.HexColor("#CAD4DE")),
                ("LEFTPADDING", (0,0), (-1,-1), 5), ("RIGHTPADDING", (0,0), (-1,-1), 5),
                ("TOPPADDING", (0,0), (-1,-1), 5), ("BOTTOMPADDING", (0,0), (-1,-1), 5),
                ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
            ]))
            # ReportLab table headers are text paragraphs, so turn their foreground white explicitly.
            for p in data[0]:
                p.style = ParagraphStyle("Header", parent=style_table, textColor=colors.white, fontName="TimesNIRS-Bold")
            content.extend([Spacer(1, 4), t, Spacer(1, 12)])
            continue
        if line.startswith("- ") or re.match(r"\d+\. ", line):
            flush()
            content.append(Paragraph("• " + inline(re.sub(r"^(?:- |\d+\. )", "", line)), style_body))
            index += 1; continue
        paragraph.append(line)
        index += 1
    flush()
    return content


class Report(BaseDocTemplate):
    def __init__(self, filename):
        super().__init__(str(filename), pagesize=A4, leftMargin=44, rightMargin=44, topMargin=55, bottomMargin=48, title="НИРС. Обзор планирования работы КА ДЗЗ. Этап IV", author="НИРС")
        frame = Frame(44, 48, A4[0]-88, A4[1]-103, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        self.addPageTemplates(PageTemplate(id="main", frames=[frame], onPage=self.decorate))

    @staticmethod
    def decorate(canvas, doc):
        canvas.setStrokeColor(colors.HexColor("#B3C9D0"))
        canvas.line(44, A4[1]-40, A4[0]-44, A4[1]-40)
        canvas.setFont("TimesNIRS", 8.5)
        canvas.setFillColor(colors.HexColor(NAVY))
        canvas.drawString(44, A4[1]-33, "НИРС · Методы планирования КА ДЗЗ")
        canvas.drawRightString(A4[0]-44, 28, f"{doc.page}")


story = []
for filename in ["SCHEDULING_LITERATURE_REVIEW.md", "ALGORITHM_SELECTION.md", "RESEARCH_HYPOTHESIS.md", "EXPERIMENT_DESIGN.md"]:
    story.extend(pdf_story(ROOT / filename))
Report(ROOT / "Mission05_StageIV_Literature_Review.pdf").build(story)
print("Generated 4 figures (PNG+SVG), 2 CSV files, and PDF")
