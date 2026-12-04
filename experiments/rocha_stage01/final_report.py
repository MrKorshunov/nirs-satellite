"""Rebuild the Stage 01 reports from validated historical and watchdog records."""

import argparse
import csv
import json
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from .audit_results import publish_tables, replay, report
from .report import PdfPages, Report, _plain, plt


ROOT = Path(__file__).parent
RESULTS = ROOT / "results"
AUDIT = RESULTS / "audit"
CONTROLS = RESULTS / "deadline_controls"
NOTES = ROOT.parents[1] / "docs" / "research" / "ROCHA_STAGE01_AUDIT.md"
CONTROL_BUDGETS = ("budget10", "budget60", "budget120")


def _read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _number(value, digits=2):
    return f"{float(value):.{digits}f}".replace(".", ",") if value not in ("", None) else "−"


def _table(headers, rows):
    return "\n".join("| " + " | ".join(row) + " |" for row in (headers, ["---"] * len(headers), *rows))


def _control_rows(rows):
    return [[r["instance"], r["method"], _number(r["budget_s"], 0),
             _number(r["seconds"], 3), _number(r["cleanup_s"], 3),
             _number(r["objective"], 0), r["termination"]] for r in rows]


def _control_figure(output, rows):
    labels = [r["method"] + " · " + str(int(float(r["budget_s"]))) + " с" for r in rows]
    fig, axis = plt.subplots(figsize=(8, 3.2))
    idx = list(range(len(rows)))
    axis.barh(idx, [float(r["budget_s"]) for r in rows], height=.64, color="#e1eaf2", label="Бюджет")
    axis.barh(idx, [float(r["seconds"]) for r in rows], height=.32, color="#216b87", label="До решения супервизора")
    axis.set_yticks(idx, labels)
    axis.invert_yaxis()
    axis.set_xlabel("Секунды по монотонным часам")
    axis.spines[["top", "right"]].set_visible(False)
    axis.legend(frameon=False, loc="lower center", bbox_to_anchor=(0.5, 1.01), ncol=2)
    fig.tight_layout()
    fig.savefig(output, dpi=185, facecolor="white")
    plt.close(fig)


def _teacher(output, hour, controls, control_headers, test_count):
    average = mean(abs(float(row["delta_percent"])) for row in hour)
    teacher_table = _table(["Экземпляр", "Таблица 4", "MBH, 3600 с", "Откл., %"], [
        [r["instance"], _number(r["published_objective"], 0), _number(r["objective"], 0),
         _number(r["delta_percent"])] for r in hour
    ])
    blocks = [
        "# Самостоятельное воспроизведение подхода Rocha et al.",
        "Тема НИР — совершенствование алгоритма комплексного планирования работы манёвренного космического аппарата дистанционного зондирования Земли с учётом энергопотребления при переориентации.",
        "На этапе 1 проверено, как совместно планировать съёмку и передачу данных для одного гражданского аппарата. Научная основа — Rocha et al., The integrated agile Earth observation satellite scheduling problem, Computers & Operations Research, 2025, DOI 10.1016/j.cor.2025.107212.",
        "Реализованы FIFO и FIFO*, две постановки смешанного целочисленного программирования (MILP), консервативное сокращение графа и MBH. Независимый валидатор проверяет окна, перестройку, память, запас энергии и целевое значение. На одном малом экземпляре доказаны два разных оптимума: 75 для исходной MILP и 45 для улучшенной. Разница возникает из-за дополнительного условия перехода между съёмкой и связью. Грубое сокращение в другом экземпляре исключило план с оценкой 60 и уменьшило максимум до 48.",
        "Восемь файлов авторского набора соответствуют одному спутнику, 200 или 400 целям, одной или двум наземным станциям и горизонту 24 или 48 часов. Ни наблюдения, ни связь не пересчитывались по новой орбите.",
        "## Сравнение с опубликованными значениями",
        teacher_table,
        f"Восемь расписаний часовой серии независимо проверены. Среднее абсолютное относительное отклонение — {_number(average)}%. Две оценки совпали с таблицей, две выше, четыре ниже. Для крупных экземпляров доказательства глобального оптимума нет.",
        "<!-- page -->",
        "## Финальная проверка контроля времени",
        "Первый часовой прогон дал выброс около 6030 с. Старый внутренний лимит HiGHS мог быть превышен. Добавлен внешний срок по монотонным часам. При прекращении нативного вызова родитель сохраняет последний проверенный план, если он получен вовремя. Случай без плана отмечается отдельно.",
        _table(control_headers, _control_rows(controls)),
        f"Пройдено {test_count} локальных тестов, включая реальные MILP, искусственные зависания, отказ от запоздавших решений и проверку освобождения процесса. Среди 159 исторических записей 145 допустимых, 6 отвергнутых и 8 без плана. 10 записей превышали прежний бюджет. Из допустимых 135 не превышали его, а в часовое сравнение вошли 8 своевременных попыток одной серии.",
        "Точные численные параметры поворота авторов и их программная реализация MBH недоступны. У нас применены явно описанные диагностические допущения и HiGHS вместо Gurobi. Проценты отражают различие целевых оценок с таблицей статьи. Границы оптимума оцениваются отдельно.",
        "Для последующей интеграции выбран MBH на консервативно сокращённом графе. FIFO* сохраняется как дополнительный ориентир, MILP — как способ математического контроля. Подготовлены контрольная версия и документ для сопряжения с Basilisk. Приёмку принимает куратор.",
    ]
    source = "\n\n".join(blocks) + "\n"
    (output / "rocha-stage01-instructor-summary.md").write_text(source, encoding="utf-8")
    with PdfPages(output / "rocha-stage01-instructor-summary.pdf", metadata={"Title": "НИРС. Краткий отчёт этапа 01"}) as pdf:
        doc = Report(pdf, "Краткий отчёт для преподавателя")
        for block in blocks:
            if block == "<!-- page -->":
                doc.new_page()
            elif block.startswith("#"):
                doc.heading(block.lstrip("# "), title=block.startswith("# "))
            elif block.startswith("|"):
                cells = [[_plain(cell.strip()) for cell in line.strip("|").split("|")] for line in block.splitlines()]
                widths = [.29, .16, .19, .19] if len(cells[0]) == 4 else [.20, .17, .075, .095, .09, .07, .13]
                doc.table(cells[0], cells[2:], widths)
            else:
                doc.prose(block)
        doc.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    history = _read_csv(AUDIT / "comparison.csv")
    for row in history:
        row["budget_overrun"] = row["budget_overrun"] == "True"
    hour = sorted((r for r in history if r["series"] == "mbh3600_repeat"), key=lambda r: r["instance"])
    if len(hour) != 8 or any(r["validation"] != "accepted" or r["budget_overrun"] for r in hour):
        raise ValueError("the historical one-hour series must contain eight admissible, in-budget records")
    with TemporaryDirectory() as temporary:
        temp = Path(temporary)
        controls = replay([(name, CONTROLS / name) for name in CONTROL_BUDGETS],
                          ROOT / "data" / "diagnostic_setup.json", temp)
        (output / "deadline-controls.csv").write_bytes((temp / "comparison.csv").read_bytes())
        (output / "deadline-verification.json").write_bytes((temp / "verification.json").read_bytes())
    counts = json.loads((CONTROLS / "local-tests.json").read_text(encoding="utf-8"))
    headers = ["Экземпляр", "Метод", "Лимит, с", "Решение, с", "Очистка, с", "Баллы", "Статус"]
    _teacher(output, hour, controls, headers, counts["full"]["passed"])
    _control_figure(output / "deadline-controls.png", controls)
    notes = output / "full-report-source.md"
    notes.write_text(NOTES.read_text(encoding="utf-8").rstrip() + "\n\n"
                     + "# Контрольные расчёты с внешним лимитом\n\n"
                     + _table(headers, _control_rows(controls)) + "\n", encoding="utf-8")
    report(output, notes, publish_tables(history, output), output / "deadline-controls.png")


if __name__ == "__main__":
    main()
