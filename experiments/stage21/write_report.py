"""Build the editable academic report from verified Stage 2.1 metrics."""

import argparse
from collections import Counter
import json
import re
from pathlib import Path
import statistics

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from docx.shared import Cm, Pt, RGBColor


TITLE = ("Сравнительный анализ алгоритмов комплексного планирования работы манёвренного "
         "космического аппарата дистанционного зондирования Земли на основе физического моделирования")
NAME = "НИРС_Коршунов_МД_СМ2-91"
METHODS = {"fifo": "FIFO", "fifo_star": "FIFO*", "original_full": "Исходная MILP",
           "improved_full": "Улучшенная MILP", "mbh_reduced": "MBH"}
SOURCES = (
    "Rocha Y., Chagas G. O., Coelho L. C., Subramanian A. The integrated agile Earth observation "
    "satellite scheduling problem // Computers & Operations Research. 2025. Vol. 184. Art. 107212. "
    "DOI 10.1016/j.cor.2025.107212.",
    "Wang X., Wu G., Xing L., Pedrycz W. Agile Earth Observation Satellite Scheduling Over 20 Years: "
    "Formulations, Methods, and Future Directions // IEEE Systems Journal. 2021. Vol. 15, No. 3. "
    "P. 3881–3892. DOI 10.1109/JSYST.2020.2997050.",
    "Kenneally P. W., Piggott S., Schaub H. Basilisk: A Flexible, Scalable and Modular Astrodynamics "
    "Simulation Framework // Journal of Aerospace Information Systems. 2020. Vol. 17, No. 9. "
    "P. 496–507. DOI 10.2514/1.I010762.",
    "Autonomous Vehicle Systems Laboratory. Basilisk 2.12.2 Documentation. Spacecraft dynamics. "
    "URL: https://avslab.github.io/basilisk/Documentation/simulation/dynamics/spacecraft/spacecraft.html "
    "(дата обращения: 06.12.2026).",
    "Simera Sense. HyperScape100. Технические характеристики. "
    "URL: https://simera-sense.com/products/hyperscape100/ (дата обращения: 06.12.2026).",
    "AAC Clyde Space. iADCS400. Technical data sheet. "
    "URL: https://www.aac-clyde.space/wp-content/uploads/2021/11/iADCS400-1.pdf "
    "(дата обращения: 06.12.2026).",
    "Huangfu Q., Hall J. A. J. Parallelizing the dual revised simplex method // Mathematical "
    "Programming Computation. 2018. Vol. 10. P. 119–142. DOI 10.1007/s12532-017-0130-5.",
    "Rocha Y. et al. IAEOSSP. 36 тестовых экземпляров и параметры вычислительной серии. "
    "URL: https://github.com/yurerocha/IAEOSSP (дата обращения: 06.12.2026).",
    "Коршунов М. Д. nirs-satellite. Расчётный профиль CubeSat 6U и контрольные проверки. "
    "Версия nirs-cubesat6u-baseline-v1. "
    "URL: https://github.com/MrKorshunov/nirs-satellite (дата обращения: 06.12.2026).",
    "Cho D.-H., Kim J.-H., Choi H.-L., Ahn J. Optimization-Based Scheduling Method for Agile "
    "Earth-Observing Satellite Constellation // Journal of Aerospace Information Systems. "
    "2018. Vol. 15, No. 11. P. 611–626. DOI 10.2514/1.I010620.",
)


def element(tag, **attributes):
    node = OxmlElement(tag)
    for key, value in attributes.items():
        node.set(qn(key.replace("_", ":", 1)), str(value))
    return node


def field(paragraph, code, cached=""):
    first = paragraph.add_run()
    first._r.append(element("w:fldChar", w_fldCharType="begin"))
    instruction = element("w:instrText")
    instruction.set(qn("xml:space"), "preserve")
    instruction.text = f" {code} "
    paragraph.add_run()._r.append(instruction)
    paragraph.add_run()._r.append(element("w:fldChar", w_fldCharType="separate"))
    paragraph.add_run(cached)
    paragraph.add_run()._r.append(element("w:fldChar", w_fldCharType="end"))


def math_run(value):
    run = element("m:r")
    text = element("m:t")
    text.set(qn("xml:space"), "preserve")
    text.text = value
    run.append(text)
    return run


def math_parts(parts):
    return [math_run(part) if isinstance(part, str) else part for part in parts]


def fraction(num, den):
    node = element("m:f")
    for label, content in (("m:num", num), ("m:den", den)):
        child = element(label)
        child.extend(math_parts(content))
        node.append(child)
    return node


def sub(base, index):
    node = element("m:sSub")
    for label, text in (("m:e", base), ("m:sub", index)):
        child = element(label)
        child.append(math_run(text))
        node.append(child)
    return node


def fmt(value, places=0):
    if value is None:
        return "—"
    if isinstance(value, str):
        return value
    return f"{value:.{places}f}".replace(".", ",").replace("-", "−")


def scientific(number):
    if not number:
        return "0"
    mantissa, power = f"{number:.2e}".split("e")
    exponent = str(int(power)).translate(str.maketrans("-0123456789", "⁻⁰¹²³⁴⁵⁶⁷⁸⁹"))
    return f"{mantissa.replace('.', ',')} × 10{exponent}"


def timing_section(report, records, initial_nominal):
    completed = sum(row["runs"] for row in records)
    report.p(f"В E01-12, E02-B90 и E05-05 при лимите 60 с выполнено {completed} из 45 "
             "последовательных математических запусков. Методы получали побайтово одинаковые "
             "входы внутри сценария. Один поток решателя работал на закреплённом логическом "
             "процессоре. Операционная система и вычислительный узел отличались от основной серии. "
             "Различия характеризуют повторяемость и чувствительность поиска. "
             "Изолировать влияние только параллельной нагрузки по этим сравнениям невозможно.")
    if not completed:
        return
    for case in ("E01-12", "E02-B90", "E05-05"):
        report.table(f"Последовательные запуски {case}. Медиана [минимум…максимум]",
                     ("Метод", "Пуски", "Время, с", "Оценка Z", "Ценность плана, баллы"), [
            (METHODS[row["method"]], row["runs"], *(interval(row[key], digits)
             for key, digits in (("decision_s", 2), ("score", 1), ("reward", 0))))
            for row in records if row["scenario"] == case
        ], [3.2, 1.35, 3.8, 3.8, 4.25], keep_rows=True)
    report.p("Минимум и максимум отражают разброс трёх измерений. Размах и выборочное "
             "стандартное отклонение доступны в электронной ведомости. Последовательные планы "
             "проверены математически. Физические оценки относятся к исходной серии.")
    index = {(entry["scenario"], entry["method"]): entry for entry in records}
    examples = (index.get(("E01-12", "fifo")), index.get(("E01-12", "mbh_reduced")),
                index.get(("E05-05", "improved_full")))
    if all(entry and entry["score"] for entry in examples):
        fifo, mbh, milp = examples
        first_mbh = next(row["independent_plan_score"] for row in initial_nominal
                         if row["method"] == "mbh_reduced")
        second_mbh = mbh["score"]
        report.p(f"В номинале медианное время FIFO составило {fmt(fifo['decision_s']['median'], 2)} с, "
                 f"MBH — {fmt(mbh['decision_s']['median'], 2)} с. Медиана Z для MBH равна "
                 f"{fmt(second_mbh['median'], 1)} против {fmt(first_mbh, 1)} в исходном запуске. "
                 "Одинаковый лимит не гарантирует выбор того же плана. В E05-05 "
                 "интервал оценок улучшенной MILP составил "
                 f"{fmt(milp['score']['min'], 1)}…{fmt(milp['score']['max'], 1)}. "
                 "Малое число повторов ограничивает выводы описательным сравнением.")


def interval(stats, digits):
    if not stats:
        return "—"
    return f"{fmt(stats['median'], digits)} [{fmt(stats['min'], digits)}…{fmt(stats['max'], digits)}]"


class Report:
    def __init__(self, figures):
        self.doc = Document()
        self.figures = figures
        self.numbers = Counter()
        self.bookmarks = 0
        self.heading_entries = []
        self.doc.core_properties.title = TITLE
        self.doc.core_properties.author = "Коршунов М. Д."
        self.doc.core_properties.subject = "Научно-исследовательская работа студента СМ2-91"
        section = self.doc.sections[0]
        section.page_width = Cm(21)
        section.page_height = Cm(29.7)
        section.top_margin = section.bottom_margin = Cm(2)
        section.left_margin, section.right_margin = Cm(3), Cm(1.5)
        section.footer_distance = Cm(1.1)
        section.different_first_page_header_footer = True
        footer = section.footer.paragraphs[0]
        footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
        footer.paragraph_format.first_line_indent = Cm(0)
        field(footer, "PAGE", "2")
        for style in self.doc.styles:
            if style.type == WD_STYLE_TYPE.PARAGRAPH:
                style.font.name = "Times New Roman"
                style.font.size = Pt(14)
                style.font.color.rgb = RGBColor(0, 0, 0)
        for name in ("Normal", "Caption", "Heading 1", "Heading 2", "Heading 3"):
            style = self.doc.styles[name]
            fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
            for key in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "csTheme", "cstheme"):
                fonts.attrib.pop(qn(f"w:{key}"), None)
            fonts.set(qn("w:eastAsia"), "Times New Roman")
            fonts.set(qn("w:cs"), "Times New Roman")
        normal = self.doc.styles["Normal"]
        normal.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        normal.paragraph_format.first_line_indent = Cm(1.25)
        normal.paragraph_format.line_spacing = 1.5
        normal.paragraph_format.space_after = Pt(0)
        for name in ("Heading 1", "Heading 2", "Heading 3", "Caption"):
            style = self.doc.styles[name]
            style.paragraph_format.first_line_indent = Cm(0)
            style.paragraph_format.space_before = Pt(11)
            style.paragraph_format.space_after = Pt(5)
            style.paragraph_format.line_spacing = 1.15
            style.paragraph_format.keep_with_next = True
            style.font.bold = name != "Caption"
            style.font.italic = False
        self.doc.styles["Caption"].font.size = Pt(12)
        for name in ("Table Text", "Equation"):
            style = self.doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
            style.font.name = "Times New Roman"
            style.font.size = Pt(11 if name == "Table Text" else 14)
        for level in (1, 2):
            style = self.doc.styles.add_style(f"toc {level}", WD_STYLE_TYPE.PARAGRAPH, builtin=True)
            style.font.name = "Times New Roman"
            style.font.size = Pt(11.5)
            style.paragraph_format.first_line_indent = Cm(0)
            style.paragraph_format.left_indent = Cm(0 if level == 1 else .6)
            style.paragraph_format.line_spacing = 1.0
            style.paragraph_format.space_before = Pt(0)
            style.paragraph_format.space_after = Pt(2)
        language = element("w:lang", w_val="ru-RU")
        normal.element.get_or_add_rPr().append(language)

    def p(self, text):
        paragraph = self.doc.add_paragraph()
        text = re.sub(r"\(([1-9])\)", lambda match: "({Equation:" + match[1] + "})", text)
        for part in re.split(r"({(?:Table|Figure|Equation):[0-9]+})", text.strip()):
            if part.startswith("{") and part.endswith("}"):
                category, number = part[1:-1].split(":")
                field(paragraph, f"REF {category}_{number} \\h", number)
            else:
                paragraph.add_run(part)
        return paragraph

    def h(self, title, level=1):
        paragraph = self.doc.add_heading(title, level)
        self.bookmarks += 1
        anchor = f"Heading_{len(self.heading_entries) + 1}"
        paragraph._p.insert(1, element("w:bookmarkStart", w_id=self.bookmarks, w_name=anchor))
        paragraph._p.append(element("w:bookmarkEnd", w_id=self.bookmarks))
        self.heading_entries.append((title, level, anchor))
        if title in {"Введение", "Заключение", "Список использованных источников"} or title.startswith("Приложение "):
            paragraph.paragraph_format.page_break_before = True
        return paragraph

    def cover(self):
        content = [
            ("Министерство науки и высшего образования Российской Федерации\n"
             "Федеральное государственное автономное образовательное учреждение высшего образования\n"
             "«Московский государственный технический университет имени Н. Э. Баумана "
             "(национальный исследовательский университет)»", WD_ALIGN_PARAGRAPH.CENTER, 84, 13, True),
            ("НАУЧНО-ИССЛЕДОВАТЕЛЬСКАЯ РАБОТА СТУДЕНТА", WD_ALIGN_PARAGRAPH.CENTER, 22, 14, True),
            (f"«{TITLE}»", WD_ALIGN_PARAGRAPH.CENTER, 74, 16, True),
            ("Студент Коршунов М. Д.\nГруппа СМ2-91\nНаучный руководитель ____________________",
             WD_ALIGN_PARAGRAPH.RIGHT, 138, 14, False),
            ("Москва, 2026", WD_ALIGN_PARAGRAPH.CENTER, 0, 14, False),
        ]
        for text, align, after, size, bold in content:
            paragraph = self.p(text)
            paragraph.alignment = align
            paragraph.paragraph_format.first_line_indent = Cm(0)
            paragraph.paragraph_format.space_after = Pt(after)
            paragraph.paragraph_format.keep_together = True
            paragraph.runs[0].font.size = Pt(size)
            paragraph.runs[0].bold = bold
        self.doc.add_page_break()
        paragraph = self.p("Содержание")
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.paragraph_format.first_line_indent = Cm(0)
        paragraph.runs[0].bold = True
        self.toc = self.p("")
        self.toc.paragraph_format.first_line_indent = Cm(0)
        settings = self.doc.settings.element
        settings.append(element("w:updateFields", w_val="true"))

    def finalize_toc(self, page_numbers):
        entries = [(name, level, anchor) for name, level, anchor in self.heading_entries if level <= 2]
        if not page_numbers:
            field(self.toc, 'TOC \\o "1-2" \\h \\z \\u')
            return
        if set(page_numbers) != {name for name, _, _ in entries}:
            raise ValueError("The PDF page map does not match the document headings.")
        paragraph = self.toc
        field(paragraph, 'TOC \\o "1-2" \\h \\z \\u')
        separate_end = paragraph.runs[-1]._r
        paragraph._p.remove(separate_end)
        for index, (name, level, anchor) in enumerate(entries):
            if index:
                node = element("w:p")
                paragraph._p.addnext(node)
                paragraph = Paragraph(node, self.toc._parent)
            paragraph.style = f"toc {level}"
            paragraph.paragraph_format.tab_stops.add_tab_stop(Cm(16.35), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
            paragraph.add_run(name)
            paragraph.add_run("\t")
            field(paragraph, f"PAGEREF {anchor} \\h", str(page_numbers[name]))
        paragraph._p.append(separate_end)

    def reference_field(self, paragraph, kind):
        self.bookmarks += 1
        number = self.numbers[kind]
        paragraph._p.append(element("w:bookmarkStart", w_id=self.bookmarks, w_name=f"{kind}_{number}"))
        field(paragraph, f"SEQ {kind} \\* ARABIC", str(number))
        paragraph._p.append(element("w:bookmarkEnd", w_id=self.bookmarks))

    def eq(self, *parts):
        self.numbers["Equation"] += 1
        paragraph = self.doc.add_paragraph(style="Equation")
        paragraph.paragraph_format.first_line_indent = Cm(0)
        paragraph.paragraph_format.tab_stops.add_tab_stop(Cm(8.25), WD_TAB_ALIGNMENT.CENTER)
        paragraph.paragraph_format.tab_stops.add_tab_stop(Cm(16.45), WD_TAB_ALIGNMENT.RIGHT)
        paragraph.add_run("\t")
        paragraph.paragraph_format.space_before = Pt(4)
        paragraph.paragraph_format.space_after = Pt(5)
        model = element("m:oMath")
        model.extend(math_parts(parts))
        paragraph._p.append(model)
        paragraph.add_run("\t(")
        self.reference_field(paragraph, "Equation")
        paragraph.add_run(")")

    def caption(self, kind, text):
        label = "Таблица" if kind == "Table" else "Рисунок"
        self.numbers[kind] += 1
        paragraph = self.doc.add_paragraph(style="Caption")
        paragraph.add_run(label + " ")
        self.reference_field(paragraph, kind)
        paragraph.add_run(" — " + text)
        if kind == "Figure":
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            paragraph.paragraph_format.keep_with_next = False

    def table(self, title, headings, rows, widths=None, *, keep_rows=False):
        self.caption("Table", title)
        table = self.doc.add_table(rows=1, cols=len(headings))
        table.style = "Table Grid"
        table.autofit = False
        widths = widths or [16.4 / len(headings)] * len(headings)
        for column, width in zip(table.columns, widths, strict=True):
            column.width = Cm(width)
        for index, row in enumerate([headings, *rows]):
            current = table.rows[0] if index == 0 else table.add_row()
            trpr = current._tr.get_or_add_trPr()
            trpr.append(element("w:cantSplit"))
            if index == 0:
                trpr.append(element("w:tblHeader"))
            for value, cell, width in zip(row, current.cells, widths, strict=True):
                cell.width = Cm(width)
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                p = cell.paragraphs[0]
                p.style = "Table Text"
                p.paragraph_format.line_spacing = 1.10
                p.paragraph_format.space_before = Pt(3)
                p.paragraph_format.space_after = Pt(3)
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                if index and re.fullmatch(r"[−0-9, .…/±]+", str(value)):
                    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                p.add_run(str(value)).bold = index == 0
                if keep_rows and index < len(rows):
                    p.paragraph_format.keep_with_next = True
                if index == 0:
                    p.paragraph_format.keep_with_next = True
                    cell._tc.get_or_add_tcPr().append(element("w:shd", w_fill="E9EEF4"))
        return self.numbers["Table"]

    def image(self, filename, title, w=15.8):
        path = self.figures / filename
        if not path.is_file():
            return None
        p = self.p("")
        p.paragraph_format.first_line_indent = Cm(0)
        p.paragraph_format.space_before = Pt(5)
        p.paragraph_format.keep_with_next = True
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(str(path), width=Cm(w))
        self.caption("Figure", title)
        return self.numbers["Figure"]


def theory(r):
    r.h("Введение")
    r.p("При планировании работы манёвренного аппарата дистанционного зондирования Земли "
        "возможность наблюдения определяется взаимным положением аппарата, наземной цели и Солнца. "
        "Во время пролёта аппарат может наблюдать несколько целей, однако время на наведение и "
        "вместимость памяти ограничивают выбор. Снятые данные занимают буфер до сеанса связи. Поэтому "
        "выбор наблюдений зависит от того, когда и в каком объёме данные можно передать на Землю.")
    r.p("Манёвренный аппарат меняет направление визирования в пределах одного пролёта. "
        "Соседние во времени заявки могут требовать несовместимых поворотов, а выбор траектории "
        "наблюдений отражается на заполнении памяти, контактах с наземной станцией и запасе энергии. "
        "Математический план задаёт моменты команд. Физическая модель проверяет, достигла ли "
        "система ориентации требуемой точности, успел ли передатчик выгрузить данные и сохранялся "
        "ли необходимый запас заряда. Сопоставление этих уровней позволяет объяснить расхождения.")
    r.p("Систематизация методов планирования наблюдений приведена в обзоре [2]. В работе Rocha "
        "и соавторов [1] съёмка и передача образуют единую задачу с временными окнами, ресурсами и "
        "ограничениями переориентации. Авторы исследуют смешанное целочисленное программирование и "
        "эвристику на его основе. В настоящей работе предметом сравнения служат самостоятельные "
        "реализации этих подходов [9] на единой модели одиночного аппарата CubeSat 6U.")
    r.p("Цель работы — количественно сопоставить алгоритмы по ценности выполненных наблюдений, "
        "объёму переданных данных, выполнимости расписаний и времени расчёта. Объект исследования — "
        "планирование точечной съёмки и связи одиночного манёвренного КА ДЗЗ. Предмет исследования — "
        "различия расписаний и их физического исполнения при изменении входных заявок, ресурсов, "
        "горизонта и времени, предоставленного планировщику.")
    r.p("Для достижения цели сформированы воспроизводимые сценарии, рассчитаны и независимо "
        "проверены расписания, выполнены имитационные прогоны, сопоставлены плановые операции с "
        "фактическими и проверены балансы энергии и данных. Критерии оцениваются по каждой "
        "конфигурации отдельно, поскольку результат зависит от геометрии и режима работы аппарата.")

    r.h("1 Постановка задачи комплексного планирования")
    r.p("Каталог состоит из точечных гражданских заявок с условной ценностью. Для каждой заявки "
        "доступно одно или несколько временных окон. Наблюдение занимает одну секунду и "
        "создаёт один продукт. При повторном пролёте над той же точкой разрешается использовать "
        "другое окно, но заявка учитывается в расписании один раз. Сеанс связи имеет переменную "
        "продолжительность и отбирает данные из общего буфера с заданной скоростью.")
    r.p("В исходных условиях буфер пуст. Изображения могут оставаться в памяти при завершении "
        "горизонта и уменьшают значение целевой функции плана. В момент выполнения операции "
        "требуется выполнение ограничений окна, ресурса памяти, энергии и времени перехода. "
        "Физический исполнитель дополнительно проверяет доступность на реальной траектории "
        "симуляции, точность наведения, освещённость цели, связь и состояние защиты электропитания.")
    r.p("Высокая ценность наблюдений и очистка буфера способны конкурировать. Например, раннее "
        "наблюдение с малой ценностью может занять последнюю свободную ячейку памяти до сеанса "
        "связи. По этой причине сопоставляются число и ценность наблюдений, количество переданных "
        "данных и суммарный балл по принятой формуле.")

    r.h("2 Исходные данные космического аппарата")
    r.p("Расчётный профиль 6U сформирован на основе проектных данных и открытой документации. "
        "В таблице 1 буквой П обозначены предоставленные проектные данные, Т — документированные "
        "характеристики оборудования, Р — рассчитанные величины, Д — допущения исследования. "
        "При комбинации Т и Д паспортный параметр использован с модельным соглашением.")
    columns = ("Характеристика", "Значение", "Статус")
    widths = [4.1, 10.1, 2.2]
    r.table("Корпус и инерция", columns, [
        ("Масса в сборе", "8,69 кг", "П"),
        ("Диагональ тензора", "0,10535 / 0,06777 / 0,14634 кг·м² вдоль Bₓ, Bᵧ, Bz", "П, Д"),
        ("Габарит модели", "100 × 200 × 300 мм вдоль Bₓ, Bᵧ, Bz", "П, Д"),
        ("Данные чертежа", "Внешняя проекция 242,9 × 355,78 мм. Третий размер не установлен", "П"),
    ], widths, keep_rows=True)
    number = r.image("cubesat_nir010.png", "Номинальная геометрия CubeSat 6U и штатный репер")
    r.p(f"На рисунке {{Figure:{number}}} задана номинальная геометрия. В ожидании +Bₓ направлена по "
        "тангенциальной скорости, +Bᵧ — к надиру, +Bz совпадает с направлением орбитального момента. "
        "В режиме съёмки оптическая ось +Bᵧ совмещается с линией визирования.")
    r.table("Орбита и расчётный интервал", columns, [
        ("Начальные элементы", "Высота 500 км, e = 0, i = 97,401808°, Ω = 338,347702° в J2000", "П, Р"),
        ("Эпоха", "22.09.2026, 07:45 UTC. Аргумент широты 253,895625°", "Д"),
        ("Нисходящий узел", "Среднее местное солнечное время 10:30", "П, Р"),
        ("Горизонт и шаг", "12 ч в основной постановке, 6 ч в контрольной, шаг имитации 1 с", "П, Д"),
    ], widths, keep_rows=True)
    r.table("Система ориентации", columns, [
        ("Исполнительные органы", "Три осевых маховика iADCS400 [6]", "Т"),
        ("Ограничения оси", "2,5 мН·м, 30 мН·м·с, 5000 об/мин", "Т, Д"),
        ("Наведение", "До 1° и 0,007 рад/с. Заблаговременная команда 60 с", "Д"),
        ("Резерв перехода", "66 с между наблюдениями, 33 с на смешанной дуге улучшенной модели", "Р, Д"),
    ], widths, keep_rows=True)
    r.table("Электропитание", columns, [
        ("Аккумулятор", "100 Вт·ч, номинальный старт 80 Вт·ч, резерв 20 Вт·ч", "П, Д"),
        ("Преобразование", "КПД цикла 95 %, преобразователь панелей 85 %", "П, Д"),
        ("Панели", "Три панели по 0,06 м², нормали +Bₓ, −Bₓ, −Bᵧ. Заполнение 90 %, КПД ячеек 22,4 %", "П, Д"),
        ("Защита", "Запрет ниже 20,25 Вт·ч, восстановление от 23 Вт·ч, период 5 с", "Д"),
    ], widths, keep_rows=True)
    r.table("Съёмка, хранение и связь", columns, [
        ("Камера", "HyperScape100. 4,75 м и 19,4 км в надире при 500 км [5]", "Т"),
        ("Точечный продукт", "16 МБ за 1 с. Отклонение от надира до 27°, Солнце не ниже 15°", "Д"),
        ("Буфер", "Номинально 192 МБ, начальное заполнение 0 МБ", "Д"),
        ("Связь", "4 Мбит/с, пакет 500 кБ. Орево, 56,43194° с. ш., 37,46528° в. д., маска 10°", "Д"),
    ], widths, keep_rows=True)
    r.p("Инициализация солнечно-синхронной орбиты основана на связи средней прецессии "
        "восходящего узла с J₂. Начальная долгота узла вычислена по заданному среднему местному "
        "времени нисходящего узла. В имитации учитывается истинное положение Солнца. Различие "
        "между средним и истинным солнечным временем сохраняется в геометрических расчётах.")
    r.p("HyperScape100 является гиперспектральным сканером. В эксперименте одна секунда работы "
        "сведена к точечной заявке и условному продукту, размер которого получен округлением "
        "объёма выборки из 1300 строк, 1024 отсчётов, 8 каналов и 12 бит на отсчёт. Квота 192 МБ "
        "определяет доступный буфер планировщика. Паспортная память камеры 128 ГБ относится "
        "к самому изделию [5]. Расчётная радиолиния проверяет доступ и пропускную способность.")

    r.p("Номинальный каталог включает 60 условных гражданских заявок с циклически заданными "
        "категориями, в том числе побережье, лес, сельское хозяйство, вода и охрана окружающей среды. "
        "Точки смещены от освещённых участков заданной трассы и сгруппированы по пролётам. "
        "Условная ценность принимает значения 10, 20, 40, 70 и 100 баллов. Доступность проверяют "
        "по горизонту, углу визирования, высоте Солнца и наличию целого такта съёмки. "
        "Категории задают структуру испытательного каталога.")
    r.h("3 Математические модели и алгоритмы планирования")
    r.h("3.1 Переменные, ограничения и критерий", 2)
    r.p("Следуя [1], имитация планирования использует ориентированный граф временных окон. "
        "Его действительные вершины соответствуют одному доступному окну съёмки или связи. "
        "Фиктивные начало и конец задают границы горизонта. Переменная xₚᵩ равна единице, "
        "если маршрут проходит по дуге p → q. Момент начала tₚ измеряется от эпохи в секундах. "
        "В коде он представлен как смещение от начала окна. Продолжительность dₚ, состояние "
        "памяти Mₚ и остаток плановой энергии Eₚ — непрерывные переменные.")
    number = r.table("Обозначения математической модели", ("Обозначение", "Смысл", "Единица"), [
        ("V, A", "Вершины и допустимые направленные дуги", "—"),
        ("s, f, Vᵢ", "Начало и конец маршрута, окна заявки i", "—"),
        ("p, q, i", "Индексы окон и заявки", "—"),
        ("xₚᵩ, yₚ", "Выбор дуги и включение окна", "0 или 1"),
        ("aₚ, bₚ, tₚ, dₚ, Sₚᵩ", "Границы окна, начало, длительность и время перехода", "с"),
        ("vₚ, Z", "Ценность заявки и комплексная оценка", "баллы / усл. ед."),
        ("Mₚ, Rₜₓ, rₚ", "Заполнение буфера и скорости передачи/изменения запаса", "Мбит / Мбит/с"),
        ("Eₚ, Gₚᵩ, cₚ", "Плановый остаток, добавка и удельный расход", "Вт·ч / Вт·ч/с"),
    ], [4.0, 9.0, 3.4], keep_rows=True)
    r.p(f"Обозначения приведены в таблице {{Table:{number}}}. Поскольку аппарат один, в модели один "
        "поток из источника в сток. Общие для созвездия ограничения назначения связи между "
        "несколькими аппаратами при такой специализации отсутствуют.")
    r.eq(sub("a", "p"), " ≤ ", sub("t", "p"), ",   ", sub("t", "p"), " + ", sub("d", "p"),
         " ≤ ", sub("b", "p"), ",   ", sub("d", "p"), " ≥ 0")
    r.p("Границы [aₚ, bₚ] в (1) относятся к конкретному окну. Для съёмки dₚ фиксировано, "
        "для связи нижняя граница равна длительности передачи одного продукта. Верхний предел "
        "ограничен длиной окна и объёмом буфера. Баланс входящих и исходящих дуг у выбранных вершин "
        "задаёт маршрут от начала до конца. Суммарный исходящий поток по окнам одной заявки "
        "не превышает единицы. Временные условия исключают наложение последовательных операций.")
    r.p("Для каждой промежуточной вершины сумма входящих и исходящих двоичных переменных "
        "равна признаку включения окна. Из начальной вершины выходит одна дуга, в конечную "
        "входит одна. Сумма признаков включения по множеству окон одной заявки не превышает "
        "единицы. Если дуга выбрана, баланс ресурсов рассчитывается между её концами. "
        "Выходной остаток памяти может быть положительным, что учитывается в критерии.")
    r.eq(sub("M", "q"), " = ", sub("M", "p"), " + ", sub("r", "q"), sub("d", "q"),
         ",   0 ≤ ", sub("M", "q"), " ≤ ", sub("M", "max"))
    r.eq(sub("E", "q"), " ≤ ", sub("E", "p"), " + ", sub("G", "pq"), " − ",
         sub("c", "q"), sub("d", "q"), ",   0 ≤ ", sub("E", "q"), " ≤ ", sub("E", "max"))
    r.p("При xₚᵩ = 1 баланс (2) добавляет либо вычитает данные. Скорость rᵩ положительна для "
        "съёмки, отрицательна для связи и равна нулю для вспомогательных вершин. В (3) cᵩ "
        "выражает расход операции в Вт·ч/с, Gₚᵩ — допустимую добавку энергии между операциями. "
        "В используемой адаптации Gₚᵩ = 0, поскольку генерация уже включена в оценку начального "
        "бюджета. Верхняя граница Eₘₐₓ вместе с неравенством (3) описывает допустимые запасы. "
        "При независимой проверке рассчитывается максимальный достижимый остаток.")
    r.eq("Z = ∑(vₚ + dₚ)yₚ − ", fraction([sub("M", "end")], [sub("R", "tx")]))
    r.p("Сумма в (4) ведётся по окнам съёмки. Величина yₚ равна суммарному исходящему потоку "
        "вершины, vₚ задаёт ценность заявки, Mₑₙ𝒹 — остаток в Мбит, Rₜₓ — скорость связи "
        "в Мбит/с. Прибавление dₚ и вычитание времени передачи остатка отражают исходную "
        "численную шкалу критерия. Результат выражен в условных единицах. При нулевом начальном "
        "буфере и постоянных скоростях штраф уменьшается при увеличении переданного объёма "
        "для того же набора наблюдений. Формула пересчитывается одинаково для всех пяти методов "
        "внутри сценария. Изменение скорости связи меняет масштаб штрафа.")

    r.h("3.2 Исходная и улучшенная MILP", 2)
    r.p("MILP (mixed-integer linear programming) — смешанное целочисленное линейное "
        "программирование. Непрерывные переменные задают время и ресурсы, целочисленные "
        "переменные — выбранные дуги и порядок там, где он нужен для ограничения.")
    r.eq(sub("t", "q"), " ≥ ", sub("t", "p"), " + ", sub("d", "p"), " + ", sub("S", "pq"))
    r.p("В исходной постановке маршрут задаёт порядок следования операций, а условие (5) "
        "для однотипных операций контролируется по всем выбранным парам по направлению их "
        "временного порядка. Реализация вводит бинарные переменные порядка только для пар, "
        "где оценка разрыва между окнами ещё допускает активное ограничение. Для смешанных "
        "пар исходная постановка оставляет требование неналожения. В улучшенной постановке "
        "условие перехода применяется к соседним вершинам маршрута, в том числе к смешанным "
        "парам. Это меняет допустимое множество. В конфигурации CubeSat 6U резерв составляет "
        "66 с между наблюдениями, 33 с на смешанной дуге и 0 с между сеансами связи.")
    r.p("В общем виде Sₚᵩ содержит постоянный член и слагаемые с абсолютными разностями "
        "кренов и тангажей, причём в реализованной угловой аппроксимации тангаж аффинно "
        "зависит от времени начала. Абсолютное значение реализовано парой линейных неравенств. "
        "Условные ограничения выбираются бинарной переменной с вычисляемой из границ "
        "переменных константой Big-M. В используемом режиме все угловые коэффициенты и "
        "амплитуды равны нулю, поэтому переход определяется фиксированным резервом.")
    r.p("MILP решается средствами SciPy и HiGHS [7]. В рамках каждой постановки решатель "
        "может подтвердить оптимальность, дать допустимый план с верхней границей или "
        "закончить по лимиту. Статус и разрыв трактуются относительно конкретной модели и графа.")

    r.h("3.3 FIFO и FIFO*", 2)
    r.p("FIFO (first in, first out) обозначает обработку в порядке поступления в очередь. "
        "Звёздочка обозначает модификацию расчёта переходов.")
    r.p("Работа Cho и соавторов [10] использует отбор интервалов связи в двухэтапном "
        "планировании и сравнивает его с FIFO. В применённой здесь реализации сначала "
        "вспомогательная MILP выбирает кандидатов связи, максимизируя их суммарную "
        "длительность без ведения бортового буфера и энергетического состояния. Это служебная "
        "целевая функция первого блока. Затем окна съёмки и полученные сеансы связи объединяются "
        "в хронологическую очередь. Для каждой новой операции определяются наиболее раннее "
        "допустимое начало, память, запас энергии и условия предыдущих переходов. Для передачи "
        "длительность ограничивают остаток окна, уже записанные данные и энергия.")
    r.p("Первая допустимая операция добавляется без пересмотра уже выбранного префикса. "
        "Ценность заявки напрямую не участвует в сортировке очереди, вследствие чего ранняя "
        "низкоценная операция может исключить позднюю высокоценную. FIFO* вычисляет тангаж "
        "в аффинной модели перехода. "
        "Нулевые угловые коэффициенты дают один и тот же расчёт перехода для двух методов, "
        "а фиксированные резервы, правило очереди и модель кандидатов связи совпадают.")
    r.image("fifo_nir010.png", "Формирование FIFO и FIFO*. Отличие состоит в расчёте перехода")

    r.h("3.4 Сокращение графа и MBH", 2)
    r.p("Полный граф содержит потенциальные дуги между совместимыми окнами. В сокращённом "
        "графе окна разбиваются на последовательные блоки. Близкие и пересекающиеся окна "
        "сохраняются в одном блоке, если между ними может действовать ограничение перехода. "
        "Дуги проходят внутри блока и между соседними блоками. Внутренний блок можно "
        "пропустить через фиктивную вершину с нулевой длительностью. В примере статьи [1] "
        "для непересекающихся окон число дуг уменьшается с квадратичного до линейного. "
        "При плотных окнах величина сокращения зависит от размера фактически полученных блоков.")
    r.p("MBH (MIP-based heuristic), эвристика на основе целочисленного программирования, строит "
        "сокращённый граф. В начале хранится допустимый пустой план. Первая подзадача MILP "
        "освобождает все дуги. Далее решение уточняется в последовательности окрестностей. При изменении "
        "окрестности часть дуг фиксируется по текущему маршруту, остальные освобождаются. "
        "В N1 можно включать долю ещё не выбранных заявок с малым числом возможностей. "
        "N5 допускает перестройку связных операций передачи. N2 освобождает весь граф, "
        "а N3 и N6 перераспределяют дуги в выбранном временном интервале. Односпутниковая "
        "реализация хранит лучшее проверенное решение и делит остаток времени между вызовами "
        "решателя. Окрестности статьи, требующие нескольких КА, здесь отсутствуют. На схеме "
        "показан цикл поиска. Применённая реализация воспроизводит алгоритмические принципы [1], "
        "а публичный репозиторий авторов [8] содержит тестовые экземпляры и параметры. Численные результаты авторов приведены в статье [1].")
    r.image("mbh_nir010.png", "Схема поиска MBH в сокращённом графе")

    r.h("4 Физическое моделирование")
    r.p("Basilisk [3, 4] связывает модули динамики, среды, управления и телеметрии через "
        "сообщения. Контрольная модель [9] численно интегрирует поступательное и вращательное "
        "движение корпуса. Профиль F включает поле Земли GGM05G 50 × 50, вращение Земли "
        "с параметрами IERS, сопротивление атмосферы NRLMSISE-00, эфемериды DE430, "
        "давление солнечного излучения и затенение. Земные цели заданы в системе WGS84. "
        "Положение станции и направление оптической оси пересчитываются на каждом такте.")
    r.p("В режиме ожидания аппарат ориентируется в орбитальном репере. Перед экспозицией "
        "ось +Bᵧ наводится по линии визирования. Команда выдаётся за 60 с до окна "
        "запланированной съёмки. PD-регулятор в модифицированных параметрах Родрига "
        "управляет тремя взаимно перпендикулярными сбалансированными маховиками. "
        "Экспозиция допускается при ошибке ориентации до 1° и ошибке угловой скорости "
        "до 0,007 рад/с. Камера добавляет пакет данных в буфер, передатчик удаляет его "
        "частями при разрешении связи. Связи подсистем показаны на схеме.")
    r.image("physical_nir010.png", "Схема подсистем физической модели")
    r.eq(sub("P", "gen"), " = Φ A f η ", sub("η", "dc"), " χ ∑ max(0, ", sub("n", "j"), "·ŝ)")
    r.p("Солнечная мощность на шине по (6) определяется потоком Φ с поправкой на расстояние "
        "до Солнца, площадью A одной панели, коэффициентом заполнения f, КПД ячеек η, КПД "
        "преобразователя ηdc и множителем затенения χ. Скалярное произведение нормали j-й "
        "панели и единичного направления на Солнце учитывает проекцию на луч. Из генерации "
        "вычитаются нагрузки шины, камеры и радиопередатчика. Для зарядки остаток умножается "
        "на √0,95, для разрядки делится на √0,95. Аккумулятор ограничен диапазоном 0–100 Вт·ч.")
    r.p("В ожидании расчётная нагрузка составляет 6,863 Вт, при подготовке 14,863 Вт, "
        "в такте экспозиции 18,613 Вт. Передача добавляет 17,412 Вт. В безопасном режиме "
        "поддерживается дежурная нагрузка 6,623 Вт. Контроллер с периодом 5 с отключает "
        "целевые операции ниже 20,25 Вт·ч и повторно допускает их от 23 Вт·ч. "
        "Расчётные нагрузки содержат режимное потребление комплекса ориентации. "
        "Электрическая энергия вращения отдельных маховиков не выделяется.")
    profile = json.loads((Path(__file__).resolve().parents[2] / "inputs/physical/cubesat6u.json").read_bytes())
    component_notes = [
        "Дежурная нагрузка 2 Вт", "3 Вт в ожидании, 7 Вт при наведении", "17,412 Вт при передаче",
        "0,235 Вт в штатной шине", "0,24 Вт, отключение в защите", "1,176 Вт в штатной шине",
        "Двигательная установка отключена", "Дежурная нагрузка 0,212 Вт", "В расчётных опытах выключен",
        "4 Вт подготовка, 7,75 Вт экспозиция [5]",
    ]
    r.table("Исходные мощности компонентов и принятый режим моделирования",
            ("Компонент", "Работа / холостой режим, Вт", "Исследовательская модель"), [
        (name, f"{fmt(values[0], 3)} / {fmt(values[1], 3)}", note)
        for (name, values), note in zip(profile["power"]["loads_active_idle_w"].items(), component_notes, strict=True)
    ], [5.0, 4.4, 7.0])
    r.table("Суммарные нагрузки расчётной шины", ("Режим", "Нагрузка, Вт"), [
        ("Ожидание", "6,863"), ("Подготовка", "14,863"), ("Экспозиция", "18,613"),
        ("Передача на фоне ожидания", "24,275"), ("Защита", "6,623"),
    ], [10.5, 5.9], keep_rows=True)
    r.p("Данные камеры относятся к входу изделия. Для баланса они используются как узловая нагрузка "
        "без отдельной поправки преобразования. КПД DC/DC применяется к солнечной генерации, "
        "КПД аккумулятора — к результирующей мощности на шине.")
    r.p("Сначала имитация простоя даёт траекторию и затенение. Из траектории и геометрии "
        "формируются общие окна, отбираются полностью доступные секундные интервалы. Кандидат на съёмку "
        "проверяется на двух соседних отметках. При извлечении окон применяются защитные "
        "отступы 0,1° по углу и освещённости. Окна связи требуют видимости станции на обеих "
        "отметках такта. В математическом входе съёмка из окон связи исключается, что задаёт "
        "приоритетную геометрическую разбивку. Перед физическим исполнением проверяются "
        "порядок, длительности, окна, маршрут и ресурсы.")
    r.p("В программу Basilisk попадают секундные такты, полностью лежащие внутри отрезка плана. "
        "Если план включает односекундную экспозицию "
        "с дробным началом, внутри назначенного отрезка может не оказаться ни одной "
        "целого такта. Аналогичный переход для передачи может укоротить контакт. "
        "Такие потери регистрируются в метриках.")
    r.image("integration_nir010.png", "Формирование и исполнение общего экспериментального входа")


def methodology(r, rows, witness):
    r.h("5 Методика сравнительного исследования")
    r.p("Протокол и содержимое каталогов зафиксированы до формирования сопоставимых планов. "
        "В базовых условиях рассматривается 12 ч от одной эпохи. Контроль 6 ч использует "
        "начальную половину того же интервала, те же заявки и начальные состояния. "
        "В каждом сценарии пять методов получают идентичные окна и конфигурацию. "
        "Для семейства E02 сравниваются две вложенные пары каталогов, сформированные с "
        "начальными состояниями генератора 600913 и 600914. Дополнительные заявки взяты "
        "из последовательностей с начальным состоянием, увеличенным на 1000. "
        "Генерация ограничена освещёнными участками трассы. Близость части окон создаёт "
        "конкуренцию за время наведения. Экспериментальные уровни приведены в матрице.")
    value_profiles = {"E03-U": "48 для всех", "E03-C": "12 × 160 / 48 × 20"}
    cases = {row["scenario"]: row for row in rows if row["budget_s"] == 60}
    scale = r.table("Матрица основной серии. Лимит расчёта 60 с для всех строк",
                    ("Сценарий", "Часы", "Каталог / доступны", "Ценность", "Буфер, МБ",
                     "Связь, Мбит/с", "Старт, Вт·ч", "Лимит, Вт·ч"), [
        (case, fmt(row["horizon_h"]), f"{row['catalog_n']} / {row['available_n']}",
         value_profiles.get(case, "Штатная"), fmt(row["memory_mb"]), fmt(row["radio_mbps"], 1),
         fmt(row["battery_initial_config_wh"], 2), fmt(row["math_budget_wh"], 2))
        for case, row in cases.items()
    ], [2.05, 1.15, 2.2, 2.75, 1.8, 2.2, 2.1, 2.15])
    r.p(f"В таблице {{Table:{scale}}} число доступных заявок считает уникальные цели с хотя бы "
        "одним допустимым окном. В E02-A и E02-B дополнительные точки сформированы независимо "
        "внутри каждой вложенной пары. При изменении памяти и связи орбита и каталог сохраняются. "
        "В E06 при той же ёмкости и настройках защиты меняется начальный заряд для задания "
        "планового бюджета. В E03 сумма ценностей всего каталога остаётся 2880 баллов.")
    r.h("5.1 Плановый энергетический бюджет", 2)
    r.eq(sub("E", "ops"), " = max(0, ", sub("E", "idle,min"), " − ",
         sub("E", "guard"), " − ", sub("E", "cont"), ")")
    r.p("В (7) E_idle,min — минимум расчётной кривой заряда при нагрузке ожидания и 75 % "
        "генерации номинальной трассы простоя, E_guard = 20,25 Вт·ч, E_cont = 6 Вт·ч — "
        "инженерный отступ на условия ориентации. В номинальном случае бюджет равен "
        "50,13 Вт·ч при верхней оценке расходов 7,80 Вт·ч. Оценка суммирует одну съёмку "
        "на доступную заявку и полную длительность всех контактов, игнорируя ограничения "
        "маршрута. Поэтому номинальное ограничение энергии не может исключить допустимый "
        "по другим условиям план.")
    a = next(row for row in rows if row["scenario"] == "E06-06")
    b = next(row for row in rows if row["scenario"] == "E06-12")
    proof = witness["checks"]["improved"]["unconstrained"]
    needed = 100 - proof["energy_final"]
    r.p(f"Для E06 подбор начального заряда по (7) даёт {fmt(a['battery_initial_config_wh'], 2)} и "
        f"{fmt(b['battery_initial_config_wh'], 2)} Вт·ч. Оба значения выше порога повторного "
        f"включения. Независимый контроль построил маршрут из {proof['observations']} наблюдений "
        f"с общим расходом операций {fmt(needed, 3)} Вт·ч. Маршрут допустим в обеих постановках "
        "при свободном энергетическом бюджете. В обоих вариантах E06 он отклоняется "
        "только по энергии, что подтверждает действие ограничения на допустимое множество. "
        "Фактический заряд определяется по телеметрии и включает изменение освещения и нагрузки "
        "при выполнении программы.")
    r.h("5.2 Вычислительные условия и метрики", 2)
    r.p("Основной лимит составляет 60 с. Для E01-12 дополнительно исследованы лимиты 20 и "
        "180 с. Внешний таймер охватывает запуск процесса, построение графа и модели, "
        "поиск и внутреннюю проверку. При достижении лимита применим только сохранённый "
        "валидный план. Фактическое время решения отделено от времени завершения процесса "
        "и имитации. HiGHS использует один поток и фиксированное состояние генератора. "
        "Внутри сценария планировщики запускаются последовательно. Чувствительность к "
        "ресурсам изучается при совместном исполнении независимых групп, поэтому нагрузка "
        "среды влияет на сравнение стенового времени. Зависимость от лимита на E01-12 "
        "изучается в отдельной очереди.")
    r.p("В таблице метрик Z обозначает общий пересчёт формулы (4). Для физического результата "
        "в ту же формулу подставлены фактическая ценность, число экспозиций и остаток "
        "данных. Поскольку шкала штрафа зависит от скорости, между конфигурациями "
        "радиолинии рассматриваются также физические величины. Пропущенный результат "
        "обозначается прочерком, а реальное исполнение пустого плана даёт нулевое значение. "
        "Доли с нулевым знаменателем оставляются неопределёнными.")
    r.table("Определения метрик и первичные данные", ("Метрика", "Расчёт и единица", "Источник"), [
        ("Доступные заявки", "Число различных идентификаторов с ненулевым окном, ед.", "Вход планировщика"),
        ("План и факт", "Число запланированных и исполненных экспозиций, ед. Доля = факт / план", "Независимая проверка и журнал экспозиций"),
        ("Ценность", "Сумма баллов выбранных или снятых заявок. Доля = фактическая сумма / сумма по доступным заявкам", "Каталог и журнал экспозиций"),
        ("Оценка плана", "Z по (4), усл. ед. Для MILP также значение решателя", "Модель и независимый пересчёт"),
        ("Данные", "Суммарная генерация и передача, остаток, максимум буфера, МБ. Доля = передано / создано", "Журнал данных и состояния буфера"),
        ("Энергия", "Сумма Pₖ Δt / 3600, Вт·ч. Минимальный и конечный заряд, Вт·ч", "Записи мощности и батареи"),
        ("Пропуски и нарушения", "Число пропущенных и неполных операций. Время ниже порога, с. Счётчики ограничений, такты", "Сопоставление плана с фактами и проверки Mission 05"),
        ("Маховики", "Максимумы |ω| и |τ|, об/мин и Н·м. Число тактов, где хотя бы один привод достиг предела", "Журнал управления и динамики"),
        ("Время и статус", "Решение внешнего наблюдателя, с. Лимит, статус и разрыв, доля", "Записи внешнего контроля и HiGHS"),
    ], [3.1, 8.3, 5])
    r.eq(sub("B", "0"), " + ", sub("B", "gen"), " = ", sub("B", "tx"), " + ",
         sub("B", "end"), " + ", sub("B", "loss"), " + ", sub("ε", "B"))
    r.eq(sub("E", "end"), " − ", sub("E", "0"), " = ", sub("E", "solar"), " − ",
         sub("E", "loads"), " − ", sub("E", "loss"), " − ", sub("E", "spill"), " + ", sub("E", "unmet"))
    r.p("Из условия (8) вычисляется необъяснённый информационный остаток εB. Данные могут "
        "иметь документированные потери B_loss, которые отражаются отдельно. Энергетическое "
        "тождество (9) включает потери преобразования на стороне аккумулятора, сброс "
        "при заряде и недопоставленную мощность при пустой батарее. Проверка выполняется "
        "на каждом такте, поскольку равенство сумм за горизонт само по себе допускает "
        "компенсацию ошибок двух тактов.")


def metric_pair(row, planned, actual, places=0):
    return f"{fmt(row[planned], places)} / {fmt(row[actual], places)}"


def short_scores(samples, name="actual_value"):
    return ", ".join(fmt(row[name]) for row in samples)


def results(r, data, density, serial, replay):
    primary = [row for row in data if row["budget_s"] == 60]
    grouped = {scenario: [row for row in primary if row["scenario"] == scenario]
               for scenario in dict.fromkeys(row["scenario"] for row in primary)}
    nominal, short = grouped["E01-12"], grouped["E01-06"]
    valid = [row for row in primary if row["mathematical_status"] == "valid"]
    executed = [row for row in primary if row["physical_status"] == "executed"]
    distinct = sum(bool(row["independent_run"]) for row in data)
    no_result = [row for row in primary if row["mathematical_status"] != "valid"]
    deviations = Counter()
    for row in executed:
        deviations.update(row["deviations"])
    r.h("6 Результаты вычислительных экспериментов")
    r.p(f"В основной серии рассмотрено {len(grouped)} сценариев и {len(primary)} пар "
        f"«сценарий — алгоритм». Независимую математическую проверку прошли {len(valid)} расписаний, "
        f"результаты физического исполнения получены для {len(executed)}. С учётом бюджетных "
        f"контролей проведены {distinct} физических прогона. При точном совпадении файла программы, "
        "комплекта физической конфигурации и горизонта допускается общий прогон Basilisk. "
        "Сопоставление плана с фактом для таких случаев проведено по собственному расписанию "
        "каждого метода.")
    recovered = sum(row["failed_physical_attempts"] for row in data)
    if recovered:
        r.p("Один номинальный физический запуск повторён с прежней программой и конфигурацией. "
            "Численные показатели относятся к завершённому исполнению.")
    if no_result:
        failed_labels = ", ".join(f"{row['scenario']} ({METHODS[row['method']]})" for row in no_result)
        r.p(f"Расписания вне подтверждённого допустимого множества или без результата "
            f"сохранены в ведомости. В основной серии это {failed_labels}.")
    r.h("6.1 Номинальный сценарий и горизонт", 2)
    r.p(f"На 12 ч доступно {nominal[0]['available_n']} заявок, на 6 ч — {short[0]['available_n']}. "
        f"Число контактов в двух горизонтах равно {nominal[0]['contacts_n']} и {short[0]['contacts_n']}. "
        "Окна связи на 12 ч открываются примерно через 0,94, 2,53, 10,18 и 11,72 ч. "
        "Между вторым и третьим контактами накопленные данные занимают буфер на протяжении "
        "нескольких витков. В конце 6-часового сценария передача после второго контакта уже "
        "недоступна. Сопоставление плана и факта приведено для обоих горизонтов.")
    for title, sample in (("Номинальный сценарий на 12 ч", nominal), ("Сценарий на 6 ч", short)):
        r.table(title, ("Метод", "Съёмки, ед.\nплан / факт", "Ценность, баллы\nплан / факт",
                        "Передано, МБ\nплан / факт", "Z плана", "Время, с"), [
            (METHODS[row["method"]], metric_pair(row, "planned_n", "actual_n"),
             metric_pair(row, "planned_value", "actual_value"), metric_pair(row, "plan_down_mb", "delivered_mb", 1),
             fmt(row["independent_plan_score"], 1), fmt(row["decision_s"], 2)) for row in sample
        ], [3.0, 2.5, 3.0, 3.2, 2.4, 2.3])
    nominal_fig = r.image("nominal_nir010.png", "Ценность, плановая оценка и время расчёта в E01-12")
    r.p(f"На рисунке {{Figure:{nominal_fig}}} MBH превосходит FIFO по реализованной ценности на 80 %. "
        "Все пять реализаций выполнили 20 наблюдений и передали 320 МБ. Поэтому прибавка вызвана "
        "выбором более ценных заявок. Цена этого выбора в исходном номинальном прогоне — 59,84 с "
        "на расчёт против 4,20 с у FIFO. На горизонте 6 ч три оптимизационных метода "
        "получили по 1040 баллов при 640 у FIFO. После второго контакта передача обрывается "
        "границей горизонта, и все методы успевают передать только по 64 МБ.")
    r.h("6.2 Количество заявок и распределение ценности", 2)
    r.p("Для E02 эффект увеличения каталога вычислялся как разность фактических баллов "
        "90 и 60 заявок внутри одной последовательности генерации. Парные изменения приведены ниже. Разброс отражает зависимость "
        "от расположения добавленных окон и приоритетов. Две пары дают описательную "
        "оценку устойчивости и не используются для проверки статистической значимости.")
    r.table("Парные изменения фактической ценности при увеличении каталога", ("Метод", "Пара A, баллы",
            "Пара B, баллы", "Медиана, баллы", "Размах значений"), [
        (METHODS[row["method"]], fmt(row["by_seed"]["A"]), fmt(row["by_seed"]["B"]),
         fmt(row["median"], 1), f"{fmt(row['range'][0])}…{fmt(row['range'][1])}" if row["range"] else "—")
        for row in density
    ], [3.7, 3.1, 3.1, 3.2, 3.3], keep_rows=True)
    r.image("density_nir010.png", "Парные эффекты добавления 30 заявок в E02")
    before = grouped["E02-B60"][3]
    after = grouped["E02-B90"][3]
    if before["planned_n"] and after["planned_n"] and after["planned_n"] < before["planned_n"]:
        r.p(f"Для улучшенной MILP в паре B число съёмок в математическом плане изменилось "
            f"с {before['planned_n']} до {after['planned_n']}. Вход из 90 заявок сохраняет "
            "все 60 исходных возможностей, поэтому его полный граф допускает прежние маршруты. "
            "Здесь уменьшилось число операций в решении, найденном за то же ограниченное время. "
            "Такое снижение нельзя трактовать как уменьшение математического оптимума.")
    r.image("values_nir010.png", "Влияние распределения ценности при фиксированных окнах")
    r.p("При равных приоритетах вклад наблюдений определяется количеством экспозиций. "
        "При концентрированной ценности существенен состав набора. FIFO сохраняет исходный "
        "порядок при изменении баллов, пока окна и ресурсы совпадают.")
    uniform, concentrated = grouped["E03-U"], grouped["E03-C"]
    if len({row["planned_n"] for row in uniform + concentrated}) == 1:
        r.p(f"В обеих конфигурациях ценности каждый метод запланировал {fmt(uniform[0]['planned_n'])} съёмок. "
            f"В E03-U для сравнения важен остаток передаваемых данных. В E03-C "
            f"FIFO запланировал {fmt(concentrated[0]['planned_value'])} баллов, MBH — "
            f"{fmt(concentrated[-1]['planned_value'])}. При сохранении числа экспозиций "
            "разница обусловлена заменой заявок с меньшей ценностью в пределах тех же окон.")
        if all(concentrated[index]["planned_value"] is not None for index in (0, -1)):
            high_fifo, high_mbh = ((row["planned_value"] - 20 * row["planned_n"]) / 140
                                   for row in (concentrated[0], concentrated[-1]))
            r.p(f"По составу математического плана это {fmt(high_fifo)} и {fmt(high_mbh)} "
                "целевых заявок по 160 баллов. Остальные наблюдения в этих планах имеют "
                "ценность 20 баллов. Суммарная потенциальная ценность каталога оставалась 2880 баллов.")
    r.h("6.3 Память, радиолиния и энергия", 2)
    r.p("В сводке приведены число наблюдений и переданный объём. Уменьшение памяти "
        "сокращает запас продуктов, которые можно накопить между контактами. Ограничение "
        "скорости определяет доступный объём по каждому контакту и повышает штраф за "
        "непереданный остаток. В E06 общий лимит расхода меняет выбор между получением "
        "продукта и передачей. При интерпретации учитываются и положение окон, и время "
        "на поиск. Поэтому последовательность значений для конечных вычислительных лимитов "
        "может отличаться от монотонности оптимальных значений.")
    r.table("Физические результаты при изменении ресурсов", ("Сценарий", *tuple(METHODS.values())), [
        (scenario, *(f"{fmt(row['actual_n'])} / {fmt(row['delivered_mb'], 1)}" for row in grouped[scenario]))
        for scenario in ("E04-64", "E04-128", "E05-05", "E05-10", "E06-06", "E06-12")
    ], [2.4, 2.6, 2.6, 2.8, 3.1, 2.9])
    r.p("Ячейка сводки показывает число экспозиций и объём передачи в МБ. При квоте 64 МБ "
        "между контактами можно удерживать четыре продукта вместо двенадцати. Отсекание менее "
        "ценных съёмок становится существенным там, где следующий контакт ещё недоступен.")
    r.p("На скорости 0,5 Мбит/с передача одного продукта длится 256 с, на 1 Мбит/с — "
        "128 с, в номинале — 32 с. При 0,5 Мбит/с один полностью оставшийся продукт "
        "создаёт штраф 256 в формуле (4), превышающий ценность любой заявки номинального "
        "каталога. FIFO допускает накопление такого остатка, поскольку принимает операции "
        "по доступности в текущий момент. Модели MILP и MBH могут отказаться от съёмки "
        "ради сохранения балла даже при технической возможности экспозиции.")
    slowed = grouped["E05-05"]
    if slowed[3]["planned_n"] == 0:
        r.p(f"В E05-05 улучшенная MILP вернула пустой допустимый план с Z = 0. "
            f"MBH при том же лимите получил Z = {fmt(slowed[-1]['independent_plan_score'])}. "
            "Таким образом, нулевая съёмка в этом запуске обусловлена полученным решением "
            "при конечном времени поиска. Она не доказывает невозможности съёмки.")
    if slowed[0]["physical_status"] == slowed[-1]["physical_status"] == "executed":
        fifo, mbh = slowed[0], slowed[-1]
        r.table("Съёмка и передача при радиолинии 0,5 Мбит/с", ("Показатель", "FIFO", "MBH"), [
            (title, fmt(fifo[key]), fmt(mbh[key]))
            for key, title in (("actual_n", "Наблюдения, ед."), ("actual_value", "Ценность, баллы"),
                               ("generated_mb", "Сформировано, МБ"), ("delivered_mb", "Передано, МБ"),
                               ("final_mb", "Остаток, МБ"), ("independent_plan_score", "Плановая оценка Z"))
        ], [8.4, 4, 4], keep_rows=True)
        r.p("FIFO получил 590 баллов против 400 у MBH. За остаток 157 МБ при скорости "
            "0,5 Мбит/с из оценки FIFO вычитается 2512 условных единиц. Вместе с 14 секундами "
            "съёмки это даёт Z = −1908. MBH передал все 64 МБ и получил Z = 404. "
            "Штраф выражает время потенциальной передачи остатка в шкале критерия. "
            "Физический расход энергии вычисляется отдельно.")
        improved = slowed[3]
        r.p(f"Для пустого решения улучшенной MILP верхняя граница составила {fmt(improved['upper_bound'], 1)}. "
            "При нулевой оценке разрыв выражается в абсолютных единицах. Граница показывает "
            "незавершённость поиска в принятой области допустимости.")
    mins = [min(row["battery_min_wh"] for row in grouped[key]) for key in ("E06-06", "E06-12")]
    r.p(f"Минимумы физического заряда составили {fmt(mins[0], 2)} и {fmt(mins[1], 2)} Вт·ч "
        "соответственно. Оба выше резерва 20 Вт·ч. Варианты E06 проверяют активность "
        "плановой квоты операций. Энергетическое состояние аккумулятора зависит от "
        "затенения, режима нагрузки и работы контроллера.")
    strict = grouped["E06-06"]
    r.p(f"При лимите 0,6 Вт·ч число наблюдений FIFO равно {fmt(strict[0]['planned_n'])}, а план передачи составляет "
        f"передачу {fmt(strict[0]['plan_down_mb'], 2)} МБ. Для MBH соответствующие значения "
        f"составляют {fmt(strict[-1]['planned_n'])} и {fmt(strict[-1]['plan_down_mb'], 2)} МБ. "
        "В начале жадный метод тратит ресурс на доступную передачу, сокращая возможность "
        "последующих наблюдений. Интегрированная модель балансирует ценность съёмки и штраф "
        "за остающийся объём. Сравнение этого сценария только по доле переданных данных "
        "скрывает различие в ценности и числе полученных продуктов.")
    for name, title in (("memory", "Влияние квоты памяти"), ("radio", "Влияние скорости радиолинии"),
                        ("energy_limit", "Влияние планового бюджета операций")):
        r.image(f"{name}_nir010.png", title)
    r.p("На графиках уровни расположены категориально. Равный шаг по оси не обозначает "
        "равное изменение физического параметра. Варианты сравниваются с номиналом E01-12.")
    r.h("6.4 Вычислительные бюджеты и расхождения", 2)
    probes = [row for row in data if row["scenario"] == "E01-12"]
    r.table("Плановые баллы и время расчёта на трёх лимитах", ("Метод", "20 с\nZ / время",
            "60 с\nZ / время", "180 с\nZ / время"), [
        (METHODS[method], *(f"{fmt(row['independent_plan_score'], 1)} / {fmt(row['decision_s'], 2)}"
                           for row in sorted(probes, key=lambda x: x["budget_s"]) if row["method"] == method))
        for method in METHODS
    ], [4.1, 4.1, 4.1, 4.1])
    f = r.image("budget_nir010.png", "Плановая оценка при изменении лимита исходной серии")
    r.p(f"Точки на рисунке {{Figure:{f}}} соответствуют отдельным прогонам. Увеличение бюджета даёт "
        "дополнительное время поиска и не обеспечивает монотонного результата для эвристики "
        "с перераспределением времени подзадач. У MILP статус по времени допускает сохранение "
        "решения с ненулевым разрывом. Прочерк в ведомости бюджетов означает отсутствие пригодного "
        "расписания в отведённом интервале.")
    if executed:
        data_residual = max(abs(row["data_error_bits"]) for row in executed)
        energy_residual = max(abs(row["energy_error_j"]) for row in executed)
        resource_breach = sum(any(row["resource_violations"].values()) for row in executed)
        torque_limit = sum(bool(row.get("torque_limit_samples")) for row in executed)
        speed_limit = sum(bool(row.get("speed_limit_samples")) for row in executed)
        speed_text = (f"Предел скорости достигнут в {speed_limit} расписаниях." if speed_limit
                      else "Скорость маховиков оставалась ниже установленного предела.")
        r.p(f"Среди {len(executed)} исполненных расписаний основной серии зарегистрировано "
            f"{sum(deviations.values())} неполных или пропущенных операций. "
            f"Число исполнений с выходом за пределы памяти, ёмкости батареи или резерва — "
            f"{resource_breach}. Максимальный модуль информационной невязки равен "
            f"{fmt(data_residual, 3)} бит. Максимальная пошаговая энергетическая невязка "
            f"равна {scientific(energy_residual)} Дж. Предел момента отмечен в {torque_limit} расписаниях. "
            f"{speed_text} Срабатывание ограничителя момента "
            "учитывалось отдельно от нарушения условий съёмки.")
        if deviations:
            reasons = {"no_complete_grid_cell": "отсутствие целого такта",
                       "time_grid_reduction": "сокращение сеанса при дискретизации",
                       "physical_memory_depleted": "исчерпание буфера",
                       "physical_energy_gate": "энергетическая блокировка",
                       "station_not_visible": "отсутствие связи",
                       "no_deliverable_data_or_power_gate": "отсутствие данных или запрет передачи",
                       "contact_or_transmitter_gating": "ограничение связи или передатчика"}
            details = ", ".join(f"{reasons.get(key, key)} ({count})" for key, count in deviations.most_common())
            r.p(f"Причины неполного исполнения по журналам: {details}. Плановые баллы "
                "из таблиц рассчитаны до перехода на дискретную сетку, фактические — после исполнения.")
    if executed and all(row["planned_n"] == row["actual_n"] for row in executed):
        samples = [row for row in executed if row["deviations"].get("time_grid_reduction")]
        loss = max((row["plan_down_mb"] - row["delivered_mb"] for row in samples), default=0.)
        r.p("Во всех исполненных расписаниях основной серии выполнено запланированное число "
            f"съёмок. Наибольшее уменьшение объёма передачи при переходе к целым тактам "
            f"составило {fmt(loss, 3)} МБ за расписание. Такие расхождения наблюдались "
            "в энергетических вариантах, где модель разрешала непрерывную длительность "
            "заключительного сеанса. Расчёт допустимости и проверка фактической "
            "передачи разделены, поэтому эффект отражён в отчёте отдельно.")
    f = r.image("timeline_nir010.png", "План и факт в E01-12 для MBH по архивным операциям")
    if f:
        r.p(f"На рисунке {{Figure:{f}}} ромбы обозначают односекундные экспозиции. "
            "Плановая подготовка показана по уставке 60 с с учётом предыдущей экспозиции. "
            + ("Фактические интервалы подготовки восстановлены по мощности камеры 4 Вт "
               "в контрольном воспроизведении исходной программы. Ожидание определено по штатной "
               "мощности шины и выключенным приборам. Съёмка и связь сверены по исходным журналам."
               if replay else "Фактические границы подготовки отсутствуют в компактном "
               "журнале. В строке факта показаны зарегистрированные съёмки и передача, "
               "а между ними — интервалы без этих двух операций."))

    r.h("6.5 Последовательная контрольная серия", 2)
    timing_section(r, serial, nominal)


def analysis(r, data, replay):
    primary = [row for row in data if row["budget_s"] == 60]
    nominal = [row for row in primary if row["scenario"] == "E01-12"]
    universe = {row["scenario"]: {} for row in primary}
    for row in primary:
        universe[row["scenario"]][row["method"]] = row
    r.h("7 Сравнительный анализ алгоритмов")
    r.h("7.1 Выбор целей и разрыв между планом и фактом", 2)
    test_metrics = ("planned_n", "planned_value", "plan_down_mb", "independent_plan_score")
    matched = sum(all(group["fifo"][key] == group["fifo_star"][key] for key in test_metrics)
                  and group["fifo"]["independent_plan_score"] is not None for group in universe.values())
    r.p(f"FIFO и FIFO* дали одинаковые значения четырёх плановых показателей в {matched} из "
        f"{len(universe)} сценариев. Сравнивались число и ценность съёмок, передача и Z. "
        "Этот результат следует из совпадения расчёта переходов при нейтральных углах. "
        "Физический поворот при этом остаётся частью исполнения. Изученная конфигурация "
        "позволяет оценить жадный порядок включения, а отдельный эффект аффинного тангажа "
        "при ненулевых коэффициентах требует других исходных данных.")
    table_rows = []
    for method, name in METHODS.items():
        executed = [row for row in primary if row["method"] == method and row["actual_value"] is not None]
        times = [row["decision_s"] for row in primary if row["method"] == method and row["decision_s"] is not None]
        delta = [row["actual_value"] - universe[row["scenario"]]["fifo"]["actual_value"]
                 for row in executed if universe[row["scenario"]]["fifo"]["actual_value"] is not None]
        high, same, low = (sum(test(value) for value in delta)
                           for test in (lambda x: x > 0, lambda x: x == 0, lambda x: x < 0))
        table_rows.append((name, len(executed), f"{high} / {same} / {low}",
                           fmt(statistics.median(delta), 1) if delta else "—",
                           f"{fmt(min(delta))}…{fmt(max(delta))}" if delta else "—",
                           fmt(statistics.median(times), 2) if times else "—"))
        if method == "mbh_reduced":
            mbh_comparison = (len(delta), high, same, low)
    t = r.table("Сравнение фактической ценности с FIFO при лимите 60 с", ("Метод", "Физ. планы",
                "Выше / равно / ниже", "Медиана Δ, баллы", "Диапазон Δ, баллы", "Медиана, с"),
                table_rows, [3, 2, 3.1, 2.8, 2.9, 2.6], keep_rows=True)
    r.p(f"Показатели таблицы {{Table:{t}}} рассчитаны на общих исполненных сценариях. При отсутствии "
        "решения отдельного метода пара сохраняется в исходной ведомости с явным статусом "
        "и исключается только из вычисления числовой разности. Медиана обобщает набор "
        "проверенных вариантов нагрузки, а наличие разных семейств ограничивает "
        "интерпретацию этой величины как характеристики случайной совокупности.")
    r.p("Принципиальное преимущество оптимизационных методов состоит в возможности "
        "перестроить порядок, чтобы сохранить буфер для более ценных заявок или освободить "
        "его перед следующим участком съёмки. В условиях равной ценности прибавка обеспечивается "
        "преимущественно количеством наблюдений и передачей. В условиях концентрированной "
        "ценности отдельная приоритетная точка может компенсировать уменьшение общего числа "
        "наблюдений. FIFO сохраняет малое время решения и пригоден при допустимом компромиссе "
        "по выполненной ценности. Конкретный компромисс определяется числами таблицы.")
    improved = next(row for row in nominal if row["method"] == "improved_full")
    original = next(row for row in nominal if row["method"] == "original_full")
    mbh = next(row for row in nominal if row["method"] == "mbh_reduced")
    r.h("7.2 Вычислительные затраты и применимость MBH", 2)
    r.p(f"В номинальном случае число дуг полного графа улучшенной модели равно "
        f"{fmt(improved['arcs'])}, графа MBH — {fmt(mbh['arcs'])}. "
        f"Полученные Z исходной и улучшенной MILP равны {fmt(original['independent_plan_score'], 1)} и "
        f"{fmt(improved['independent_plan_score'], 1)}. У MBH значение равно "
        f"{fmt(mbh['independent_plan_score'], 1)}. Различия определяются областью "
        "допустимости и ходом поиска. По одному значению целевой функции невозможно "
        "приписать всю разницу только улучшению математической модели или только "
        "уменьшению числа дуг.")
    if improved["arcs"] and mbh["arcs"]:
        reduction = 100 * (1 - mbh["arcs"] / improved["arcs"])
        original_limits = sum(row["method"] == "original_full" and row["solver_status"] == "limit"
                              for row in primary)
        improved_limits = sum(row["method"] == "improved_full" and row["solver_status"] == "limit"
                              for row in primary)
        r.p(f"В этом входе сокращение числа дуг составляет {fmt(reduction, 1)} %. "
            f"По лимиту завершились {original_limits} решений исходной постановки и "
            f"{improved_limits} решений улучшенной постановки в основных сценариях. "
            "Лимит ограничивает доказательство оптимальности. Допустимые планы, полученные "
            "к этому моменту, сохраняют научную ценность как результат фиксированного бюджета.")
    t = r.table("Границы и статусы оптимизационных методов, номинал 60 с",
                ("Метод", "Статус решателя", "Плановая оценка", "Верхняя граница", "Разрыв, %"), [
        (METHODS[row["method"]], fmt(row["solver_status"]), fmt(row["independent_plan_score"], 1),
         fmt(row["upper_bound"], 1), fmt(None if row["mip_gap"] is None else 100 * row["mip_gap"], 2))
        for row in (original, improved, mbh)
    ], [3.8, 3.4, 3.2, 3.2, 2.8])
    r.p(f"Верхняя граница MBH в таблице {{Table:{t}}} относится к улучшенной модели на сокращённом "
        "графе и учитывается только для подзадач без фиксации дуг. Она не доказывает "
        "оптимальность в исходной постановке. Положительный разрыв означает, что оценка "
        "границы оставляет возможность улучшения. Наличие лучшего решения при этом не установлено.")
    n, high, same, low = mbh_comparison
    if n:
        r.p(f"По выполненной ценности MBH выше FIFO в {high} из {n} сопоставимых сценариев, "
            f"равен в {same} и ниже в {low}. Для будущего исследования MBH даёт "
            "практический способ поддерживать допустимый план и исследовать альтернативные "
            "маршруты с использованием улучшенной MILP. При изменении переходных затрат "
            "потребуется перепроверить допустимость сокращения графа и выигрыши поиска. "
            "Сопоставление с FIFO и обеими MILP необходимо сохранить, чтобы отделять эффект "
            "расширенной модели от эффекта алгоритма.")
    detail = "секундная телеметрия контрольного воспроизведения" if replay else "значения на границах операций"
    f = r.image("time_resources_nir010.png", "Буфер и заряд E01-12, MBH, " + detail)
    if f:
        r.p(f"На рисунке {{Figure:{f}}} показаны заполнение буфера и запас аккумулятора. "
            "Горизонтальные линии обозначают квоту 192 МБ и резерв 20 Вт·ч. "
            + ("Кривая заряда отражает чередование освещения и тени, а скачки заполнения "
               "соответствуют съёмкам и передаче." if replay else
               "Измерения на границах операций не описывают экстремумы между ними."))
    f = r.image("energy_nir010.png", "Энергетический баланс номинального сценария. Раздельные шкалы составляющих")
    if f:
        r.p(f"Рисунок {{Figure:{f}}} показывает генерацию на шине и нагрузку, а также потери цикла и "
            "сброс при полном заряде. Разность генерации и нагрузки превышает прирост "
            "заряда на сумму потерь и сброса с учётом формулы (9).")

    r.table("Применимость методов по результатам экспериментов",
            ("Метод", "Достоинства", "Ограничения", "Затраты в E01-12, с", "Применимость"), [
        ("FIFO", "Быстрый допустимый план", "Приоритет ранних окон и невысокая ценность части целей", "4,20",
         "Сжатое время принятия решения"),
        ("FIFO*", "Расчёт переходов с угловой поправкой", "В опытах результат FIFO совпадает", "4,03",
         "Контроль жадного выбора и анализ переменного перехода"),
        ("Исходная MILP", "Полный граф и оценки границы", "Поиск часто завершался по лимиту", "59,88",
         "Проверка решений исходной постановки"),
        ("Улучшенная MILP", "Более компактная схема переходов", "Иное допустимое множество, возможен слабый план по лимиту", "59,90",
         "Исследование смежных переходов на полном графе"),
        ("MBH", "Высокая ценность большинства полученных планов", "Зависимость от лимита и окрестностей", "59,84",
         "Поиск при достаточном времени и контроле допустимости"),
    ], [2.4, 3.8, 4.0, 2.2, 4.0], keep_rows=True)


def endmatter(r, rows, status):
    primary = [row for row in rows if row["budget_s"] == 60]
    r.h("8 Ограничения исследования и дальнейшее развитие")
    r.p("Результаты относятся к одной орбитальной эпохе, одной станции и заданным "
        "гражданским каталогам. Радиоканал сведён к видимости, постоянной скорости и "
        "пакетному обмену. Память представлена общей квотой, гиперспектральная съёмка — "
        "условным продуктом и секундной экспозицией. Новая орбита проверена геометрически "
        "и численно. Сравнение с ESA Swarm относилось к другим траекториям [9].")
    r.p("Орбитальные силы приложены в центре масс. Накопление момента моделируется без "
        "разгрузки маховиков. Управление предполагает идеализированную навигацию. Математические "
        "переходы используют фиксированный резерв. Переменное время и электрическая энергия "
        "переориентации требуют отдельной постановки и проверки на нескольких эпохах.")

    r.h("Заключение")
    r.p("Четыре подхода в пяти реализациях сопоставлены на единой модели CubeSat 6U. "
        "Для 14 сценариев выполнены 70 основных и 10 дополнительных расчётов. Для "
        "80 проверенных расписаний использованы 62 физических прогона. Все экспозиции "
        "выполнены, десять сеансов связи укорочены секундной сеткой. Информационная "
        "невязка — 0 бит, максимальная пошаговая энергетическая — 2,91 × 10⁻¹¹ Дж.")
    r.p("В E01-12 каждый метод выполнил 20 наблюдений и передал 320 МБ. MBH реализовал "
        "1620 баллов против 900 у FIFO, на 80 % больше по ценности. MBH превосходит "
        "FIFO в 12 из 14 основных сценариев, совпадает в одном и уступает в одном. "
        "FIFO и FIFO* совпали во всех 14 сценариях при нейтральных углах и фиксированных резервах.")
    r.p("Добавление 30 заявок меняло конкуренцию окон. Эффект зависел от каталога и "
        "доступного времени поиска. Концентрация ценности позволяла набирать больше "
        "баллов за то же число наблюдений. Малый буфер ограничивал накопление продуктов. "
        "При 0,5 Мбит/с FIFO получал более ценные данные, а MBH полностью передавал "
        "собранные продукты и набрал Z = 404 против −1908 у FIFO.")
    r.p("Номинальная квота плановых операций 50,13 Вт·ч превышала верхнюю оценку "
        "7,80 Вт·ч. В E06 действие ограничителя доказано контрольным маршрутом. "
        "Минимумы физического заряда 27,37 и 27,97 Вт·ч оставались выше резерва.")
    r.p("В номинале исходное время FIFO и MBH составило 4,20 и 59,84 с. "
        "В 45 последовательных расчётах подтверждён разброс решений при фиксированном "
        "лимите. Результаты относятся к выбранным каталогам, одной эпохе и постоянным "
        "резервам перехода. MBH подходит для дальнейшего исследования с повторной "
        "проверкой сокращения графа. FIFO и обе MILP служат контрольными методами "
        "при последующем учёте электрического расхода переориентации.")
    r.h("Список использованных источников")
    for i, source in enumerate(SOURCES, 1):
        paragraph = r.p(f"{i}. {source}")
        paragraph.paragraph_format.left_indent = Cm(.65)
        paragraph.paragraph_format.first_line_indent = Cm(-.65)
        paragraph.paragraph_format.space_after = Pt(5)
        paragraph.paragraph_format.line_spacing = 1.15
        paragraph.paragraph_format.keep_together = True
        paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
    r.h("Приложение А. Сводные экспериментальные данные")
    r.p("Все методы сгруппированы внутри сценария. Ценность и объём передачи приведены "
        "по физическому исполнению, оценка Z — по плану. Полная ведомость приведена в [9].")
    for case in dict.fromkeys(row["scenario"] for row in primary):
        r.table(f"Основная серия. Сценарий {case}", ("Метод", "Z плана", "Набл.", "Ценность, баллы",
                                                   "Передано, МБ", "Время, с"), [
            (METHODS[row["method"]], fmt(row["independent_plan_score"], 1), fmt(row["actual_n"]),
             fmt(row["actual_value"]), fmt(row["delivered_mb"], 1), fmt(row["decision_s"], 2))
            for row in primary if row["scenario"] == case
        ], [4.1, 2.35, 1.65, 3.05, 2.7, 2.55], keep_rows=True)
    r.h("Приложение Б. Орбита и наведение")
    orbit = r.image("groundtrack_nir010.png", "Трасса за 12 ч. Контрольное воспроизведение E01-12", w=15.0)
    angle = r.image("orientation_nir010.png", "Наведение перед экспозицией. Контрольное воспроизведение MBH", w=15.0)
    if orbit and angle:
        r.p(f"На рисунке {{Figure:{orbit}}} показана трасса, на рисунке {{Figure:{angle}}} — "
            "одна экспозиция. Отсчёт ведётся от её окончания. После съёмки изменяется "
            "команда ориентации. Графики получены при контрольном воспроизведении.")
    else:
        r.p("Номинальная модель использует солнечно-синхронную орбиту высотой 500 км. "
            "Границы съёмки в геометрии доступны в компактных архивах. Полная временная "
            "запись ориентации требуется для графика отдельной экспозиции.")
    r.h("Приложение В. Воспроизведение экспериментов")
    r.p("В репозитории [9] доступны зафиксированный протокол, каталоги и расчётные входы, "
        "математические планы, программы физического исполнения, журналы событий, "
        "сравнительная ведомость и последовательная контрольная серия. "
        "Компактная проверка сопоставляет планы с журналами, а полный режим предназначен "
        "для повторного расчёта балансов по секундным данным. Состав и контрольные суммы "
        "материалов приведены в техническом манифесте.")
    if status:
        r.p(status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True, help="directory created by report.py")
    parser.add_argument("--run-root", type=Path)
    parser.add_argument("--serial", type=Path, help="Summary of serial control repetitions")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--toc-pages", type=Path, help="Cached headings and page numbers from the matching render")
    parser.add_argument("--draft", action="store_true", help="permit an internal layout preview")
    args = parser.parse_args()
    rows = json.loads((args.results / "comparison.json").read_text(encoding="utf-8"))
    density = json.loads((args.results / "density_effects.json").read_text(encoding="utf-8"))
    if args.run_root:
        witness = json.loads((args.run_root / "E06-12/energy_witness.json").read_bytes())
    else:
        from zipfile import ZipFile
        with ZipFile(args.results / "evidence/E06-12.zip") as evidence:
            witness = json.loads(evidence.read("E06-12/energy_witness.json"))
    serial_path = args.serial or args.results / "timing_control/control_summary.json"
    serial = json.loads(serial_path.read_bytes()) if serial_path.is_file() else []
    if not args.draft and any(row["mathematical_status"] == "not_run" or row["physical_status"] == "pending" for row in rows):
        raise ValueError("The experiment matrix has pending runs")
    r = Report(args.results / "figures")
    r.cover()
    theory(r)
    methodology(r, rows, witness)
    replay = (args.results / "figures/groundtrack_nir010.png").is_file()
    results(r, rows, density, serial, replay)
    analysis(r, rows, replay)
    endmatter(r, rows, None)
    r.finalize_toc(json.loads(args.toc_pages.read_bytes()) if args.toc_pages else {})
    args.out.mkdir(parents=True, exist_ok=True)
    r.doc.save(args.out / f"{NAME}.docx")


if __name__ == "__main__":
    main()
