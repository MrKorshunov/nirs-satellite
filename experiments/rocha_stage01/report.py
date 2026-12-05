"""Generate result figures and a paginated technical report from a completed run."""

import argparse
import csv
import json
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
matplotlib.rcParams["pdf.fonttype"] = 42

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.font_manager import FontProperties


ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "docs" / "research" / "ROCHA_STAGE01.md"
NAVY = "#132b41"
TEXT = "#243746"
MUTED = "#546779"
BLUE = "#2879ae"
TEAL = "#167c82"
VIOLET = "#795a9e"
BACKGROUND = "#edf3f7"


def _read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def _instances(rows: list[dict]) -> list[str]:
    return list(dict.fromkeys(row["instance"] for row in rows))


def _short(name: str) -> str:
    return name.replace("_S1_", " / ").replace("_H", " / ").replace("G", "НС ")


def _numbers(rows: list[dict], method: str, column: str, names: list[str]) -> list[float]:
    values = {row["instance"]: row[column] for row in rows if row["method"] == method}
    return [float(values[name]) if values.get(name) else np.nan for name in names]


def _style(ax, names) -> None:
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color("#9eb2c2")
    ax.grid(axis="y", alpha=.28)
    ax.set_axisbelow(True)
    ax.set_xticks(range(len(names)), [_short(name) for name in names], rotation=30, ha="right")
    ax.tick_params(labelcolor=TEXT, labelsize=8, length=3)


def make_figures(rows: list[dict], output: Path):
    names = _instances(rows)
    index = np.arange(len(names))
    comparison, ax = plt.subplots(figsize=(8, 4))
    _style(ax, names)
    for offset, method, label, colour, marker in (
        (-.22, "fifo_star", "FIFO*", BLUE, "o"),
        (-.07, "improved_singleton", "MILP, одиночные фиктивные вершины", VIOLET, "^"),
        (.07, "mbh_singleton", "MBH, одиночные фиктивные вершины", "#86455c", "D"),
        (.22, "mbh_reduced", "MBH, объединённые окна", TEAL, "s"),
    ):
        ax.scatter(index + offset, _numbers(rows, method, "delta_percent", names),
                   label=label, color=colour, marker=marker, s=22, zorder=3)
    ax.axhline(0, color=NAVY, linewidth=.9)
    ax.set_title("Отклонение от значений журнальной таблицы 4", loc="left", color=NAVY, weight="bold")
    ax.set_ylabel("Изменение целевой функции, %", color=TEXT)
    ax.legend(loc="best", frameon=False, fontsize=8)
    comparison.tight_layout()
    comparison.savefig(output / "comparison.png", dpi=180, facecolor="white")

    graph, ax = plt.subplots(figsize=(8, 4))
    _style(ax, names)
    for offset, method, label, colour in (
        (-.24, "improved_full", "Полный", NAVY),
        (0, "improved_reduced", "Объединённые окна", TEAL),
        (.24, "improved_singleton", "Одиночные фиктивные вершины", VIOLET),
    ):
        ax.bar(index + offset, _numbers(rows, method, "arcs", names), width=.22, label=label, color=colour)
    ax.set_yscale("log")
    ax.set_title("Размер графа по сценариям", loc="left", color=NAVY, weight="bold")
    ax.set_ylabel("Количество дуг, логарифмическая шкала", color=TEXT)
    ax.legend(loc="upper left", frameon=False, fontsize=8)
    graph.tight_layout()
    graph.savefig(output / "graph_size.png", dpi=180, facecolor="white")
    return comparison, graph


class Report:
    def __init__(self, pdf: PdfPages, label: str):
        self.pdf, self.label = pdf, label
        self.page = None
        self.number = 0
        self.y = 0.0
        self.new_page()

    def new_page(self):
        if self.page is not None:
            self.pdf.savefig(self.page)
            plt.close(self.page)
        self.page = plt.figure(figsize=(8.27, 11.69), facecolor="white")
        self.number += 1
        self.y = .913
        fig = self.page
        fig.text(.085, .95, "НИРС / ЭТАП 01", fontsize=9, weight="bold", color=TEAL)
        fig.text(.915, .95, self.label, ha="right", fontsize=8.5, color=MUTED)
        fig.add_artist(plt.Line2D([.085, .915], [.934, .934], color="#bbcbd8", lw=.65))
        fig.add_artist(plt.Line2D([.085, .915], [.067, .067], color="#bbcbd8", lw=.65))
        fig.text(.085, .046, "Совместное планирование наблюдений и передачи данных", fontsize=8, color=MUTED)
        fig.text(.915, .046, str(self.number), ha="right", fontsize=8, color=MUTED)

    def close(self):
        if self.page is not None:
            self.pdf.savefig(self.page)
            plt.close(self.page)
            self.page = None

    def ensure(self, margin: float):
        if self.y - margin < .083:
            self.new_page()

    def wrap(self, text: str, width: float, size: float, *, weight="normal") -> list[str]:
        renderer = self.page.canvas.get_renderer()
        font = FontProperties(size=size, weight=weight)
        limit = self.page.bbox.width * width

        def length(value: str) -> float:
            return renderer.get_text_width_height_descent(value, font, ismath=False)[0]

        lines, current = [], ""
        for word in text.split():
            trial = f"{current} {word}" if current else word
            if length(trial) <= limit:
                current = trial
                continue
            if current:
                lines.append(current)
                current = ""
            for character in word:
                if current and length(current + character) > limit:
                    lines.append(current)
                    current = ""
                current += character
        if current:
            lines.append(current)
        return lines or [""]

    def heading(self, text: str, *, title=False):
        size = 21 if title else 13
        lines = self.wrap(text, .83, size, weight="bold")
        space = .035 if title else .026
        self.ensure(space * len(lines) + .042)
        for line in lines:
            self.page.text(.085, self.y, line, va="top", fontsize=size, weight="bold", color=NAVY)
            self.y -= space
        self.y -= .012

    def prose(self, text: str, *, small=False, inset=0):
        step = .0157 if small else .017
        size = 8.55 if small else 9.5
        lines = self.wrap(text, .83 - inset * .0035, size)
        for line in lines:
            self.ensure(step)
            self.page.text(.085 + inset * .0035, self.y, line, va="top",
                           fontsize=size, color=TEXT)
            self.y -= step
        self.y -= .009

    def table(self, headers: list[str], rows: list[list[str]], widths: list[float]):
        positions = [.085, *(.085 + np.cumsum(widths[:-1]))]
        header_lines = [self.wrap(text, width - .012, 8, weight="bold")
                        for text, width in zip(headers, widths, strict=True)]
        header_height = .016 * max(map(len, header_lines)) + .014
        for row in [headers, *rows]:
            wrapped = [
                self.wrap(value, width - .012, 8, weight="bold" if row is headers else "normal")
                for value, width in zip(row, widths, strict=True)
            ]
            height = .016 * max(map(len, wrapped)) + .014
            if self.y - height < .083:
                self.new_page()
                if row is not headers:
                    self._table_row(positions, header_lines, header_height, True)
            self._table_row(positions, wrapped, height, row is headers)
        self.y -= .018

    def _table_row(self, positions, wrapped, height, header):
        self.page.add_artist(plt.Rectangle(
            (.085, self.y - height), .83, height, fc=BACKGROUND if header else "white",
            ec="#dce6ee", lw=.5, transform=self.page.transFigure,
        ))
        for x, lines in zip(positions, wrapped, strict=True):
            for i, line in enumerate(lines):
                self.page.text(x + .006, self.y - .007 - i * .016, line, va="top",
                               color=NAVY if header else TEXT, fontsize=8,
                               weight="bold" if header else "normal")
        self.y -= height

    def figure(self, image: Path, label: str, *, height=.29):
        self.ensure(height + .06)
        ax = self.page.add_axes([.085, self.y - height, .83, height])
        ax.imshow(plt.imread(image))
        ax.axis("off")
        self.y -= height + .007
        self.prose(label, small=True)


def _plain(text: str) -> str:
    text = re.sub(
        r"\[([^\]]+)\]\(([^)]+)\)",
        lambda match: f"{match[1]} ({match[2]})" if match[2].startswith("https://") else match[1],
        text,
    )
    text = re.sub(r"`([^\x60]+)`", r"\1", text)
    for source, destination in (
        ("\\epsilon", "ε"), ("\\Delta", "Δ"), ("\\leq", "≤"), ("\\ge", "≥"),
        ("\\alpha", "α"), ("\\kappa", "κ"), ("\\%", "%"), ("10^{-5}", "10⁻⁵"),
    ):
        text = text.replace(source, destination)
    return text.replace("$", "").replace("**", "")


def render_method(report: Report) -> None:
    lines = REFERENCE.read_text(encoding="utf-8").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("## "):
            if line == "## Источники" and report.y < .60:
                report.new_page()
            report.heading(_plain(line[3:]))
        elif line.startswith("|"):
            table = []
            while i < len(lines) and lines[i].startswith("|"):
                table.append([_plain(cell.strip()) for cell in lines[i].strip("|").split("|")])
                i += 1
            i -= 1
            report.table(table[0], table[2:], [.23, .6])
        elif line.startswith(("- ", "1. ", "2. ", "3. ", "4. ")):
            report.prose("• " + _plain(line[2:].lstrip(" ")), small=True, inset=2)
        elif line and not line.startswith("#"):
            report.prose(_plain(line))
        i += 1


def _cell(value: dict | None) -> str:
    if not value:
        return "—"
    if value["objective"]:
        number = float(value["objective"])
        return f"{number:.2f}".rstrip("0").rstrip(".")
    if int(value["violations"] or 0):
        return "нар."
    return "—"


def generate(run: Path, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    rows = _read_csv(run / "summary.csv")
    manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
    names = _instances(rows)
    values = {(row["instance"], row["method"]): row for row in rows}
    expected = {(name, method) for name in manifest["instances"] for method in manifest["methods"]}
    if set(values) != expected or len(rows) != len(expected):
        raise ValueError("the run does not contain exactly one result per method and instance")
    figures = make_figures(rows, output)
    for figure in figures:
        plt.close(figure)
    valid = sum(bool(row["objective"]) for row in rows)
    rejected = sum(int(row["violations"] or 0) > 0 for row in rows)
    unavailable = len(rows) - valid - rejected
    empty = sum(row["observations"] == "0" and float(row["objective"]) == 0
                for row in rows if row["objective"])
    time_limits = sum(row["status"] == "limit" for row in rows)
    matched = sum(row["published_precision_match"] == "True" for row in rows)
    fifo_rows = [float(row["delta_percent"]) for row in rows
                 if row["method"] == "fifo_star" and row["delta_percent"]]
    best_reduced = [float(row["delta_percent"]) for row in rows
                    if row["method"] == "mbh_reduced" and row["delta_percent"]]
    with PdfPages(
        output / "rocha-stage01-technical-report.pdf",
        metadata={"Title": "НИРС. Этап 01. Воспроизведение IAEOSSP", "Author": "НИРС"},
    ) as pdf:
        report = Report(pdf, "Технический отчёт")
        report.heading("Воспроизведение IAEOSSP для одного космического аппарата", title=True)
        report.prose("Независимая реализация модели Rocha et al. (2025) и диагностика по опубликованным сценариям.")
        report.table(
            ["Показатель", "Результат"],
            [["Сценарии", f"{len(names)}. Исходные горизонты 24 и 48 ч"],
             ["Проверка расписаний", f"{valid} допустимых, из них {empty} пустых. Отклонено {rejected}, без расписания {unavailable}"],
             ["Сопоставление", f"{matched} совпадений оценок в пределах точности таблицы"],
             ["Решатель", f"HiGHS {manifest['highs']} через SciPy {manifest['scipy']}"],
             ["Бюджет", f"MILP {manifest['milp_seconds']:g} с, MBH {manifest['mbh_seconds']:g} с на сценарий"]],
            [.29, .54],
        )
        report.heading("Вывод по воспроизводимости")
        report.prose(
            "Этап не готов к приёмке как полное воспроизведение. Численные коэффициенты переориентации "
            "и пределы тангажа из исходного запуска не подтверждены. Табличные отклонения отражают "
            "одновременно влияние явных допущений, различия алгоритмов и вычислительный бюджет."
        )
        report.prose(
            f"В {time_limits} запусках MILP сработал вычислительный лимит. Принимаемые расписания "
            "проверены по временным окнам, порядку, переориентации, запасу данных, энергии и цели."
        )
        report.prose("Источник журнальных результатов — DOI 10.1016/j.cor.2025.107212, таблицы 3 и 4.")
        report.new_page()
        report.heading("Результаты вычислительных экспериментов", title=True)
        report.table(
            ["Сценарий", "FIFO*", "MILP полн.", "MILP сокр.", "MILP один.", "MBH сокр.", "MBH один."],
            [[_short(name), *(_cell(values.get((name, method))) for method in (
                "fifo_star", "original_full", "improved_reduced", "improved_singleton",
                "mbh_reduced", "mbh_singleton",
            ))] for name in names], [.19, .085, .11, .11, .11, .11, .115],
        )
        report.prose(
            "Целевые функции выражены в единицах статьи. Обозначение «нар.» соответствует отклонению "
            "независимой проверкой, прочерк — отсутствию кандидата. Все методы, исходные значения "
            "таблиц, в том числе CMSP, и параметры каждого прогона приведены в summary.csv и JSON.", small=True,
        )
        report.figure(output / "comparison.png",
                      "Разность в процентах считается по соответствующей колонке таблицы 4. Показаны допустимые расписания.")
        report.new_page()
        report.heading("Размер графов и сопоставимость", title=True)
        report.figure(output / "graph_size.png",
                      "Сгруппированный граф защищает переходы в пределах максимального времени переориентации.")
        if fifo_rows and best_reduced:
            report.prose(
                f"Отклонение FIFO* от журнала составляет от {min(fifo_rows):+.1f}% до {max(fifo_rows):+.1f}%. "
                f"Для MBH со сгруппированными окнами диапазон от {min(best_reduced):+.1f}% до "
                f"{max(best_reduced):+.1f}%. Короткое время решения и отличия входной конфигурации "
                "пока не позволяют количественно разделить причины расхождения."
            )
        report.heading("Воспроизведение расчётов")
        report.prose(
            "Запуск из корня проекта через python -m experiments.rocha_stage01.run. Команды установки, "
            "полного расчёта и построения отчёта приведены в experiments/rocha_stage01/README.md."
        )
        report.prose("Версия данных авторов " + manifest["benchmark_commit"] + ". Параметры профиля и лимиты записаны в run_manifest.json.")
        report.new_page()
        report.heading("Модель, алгоритмы и ограничения", title=True)
        render_method(report)
        report.heading("Параметры диагностического прогона")
        setup = manifest["setup_profile"]["setup"]
        report.table(
            ["Параметр", "Наблюдение", "Передача"],
            [["Предельный тангаж, градусы", f"{setup['observation_pitch']:g}", f"{setup['download_pitch']:g}"],
             ["Коэффициент крена, с/градус", f"{setup['observation_roll_seconds_per_degree']:g}",
              f"{setup['download_roll_seconds_per_degree']:g}"],
             ["Коэффициент тангажа, с/градус", f"{setup['observation_pitch_seconds_per_degree']:g}",
              f"{setup['download_pitch_seconds_per_degree']:g}"],
             ["Фиксированное слагаемое, с", f"{setup['observation_offset']:g}", f"{setup['download_offset']:g}"]],
            [.47, .18, .18],
        )
        report.prose(
            "Эти восемь чисел заданы явно для диагностики и не подтверждены как настройки авторов. "
            "Ресурсные параметры загружаются из оригинального parameters.txt, а горизонты, окна и "
            "ценности из файлов .inst. Набор и контрольные суммы записаны в data/source.json."
        )
        report.close()

    fifo_description = ""
    if fifo_rows:
        fifo_description = f" Для FIFO* отклонение от опубликованных значений составило от {min(fifo_rows):+.1f}% до {max(fifo_rows):+.1f}%."
    (output / "rocha-stage01-instructor-summary.md").write_text(
        "# Краткий отчёт по этапу 01\n\n"
        "Исследована постановка Rocha et al. для совместного планирования съёмки и передачи "
        "данных одним манёвренным КА. Реализованы FIFO/FIFO*, обе постановки MILP, сокращение "
        "графа, применимые окрестности MBH и независимая проверка расписаний.\n\n"
        f"Проведено {len(rows)} запусков на {len(names)} сценариях авторов с горизонтами 24 и 48 ч. "
        f"Проверку прошли {valid} расписаний, среди них {empty} пустых. Отклонено {rejected} кандидатов, в {unavailable} "
        f"запусках решатель не выдал расписание.{fifo_description}\n\n"
        "Полное воспроизведение пока не подтверждено. В открытом наборе не определены численные "
        "значения угловых параметров, необходимых для повторения авторского расчёта. В выполненных "
        "прогонах эти допущения указаны отдельно. Лимиты решения короче опубликованных.\n\n"
        "Существующая физическая модель прошла регрессионные прогоны Mission 02 и Mission 03. "
        "К внедрению энергопотребления переориентации на этом этапе не переходили.\n\n"
        "[Статья Rocha et al., 2025](https://doi.org/10.1016/j.cor.2025.107212)\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    generate(args.run, args.output)


if __name__ == "__main__":
    main()
