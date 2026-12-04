"""Render the novice walkthrough with independently checked experiment evidence."""

import argparse
import csv
import json
from pathlib import Path

from .benchmark import DATA, load_resources, load_scenario
from .report import BACKGROUND, BLUE, MUTED, NAVY, TEAL, TEXT, Report, _plain, plt
from matplotlib.backends.backend_pdf import PdfPages


ROOT = Path(__file__).resolve().parents[2]
WALKTHROUGH = ROOT / "docs" / "research" / "ROCHA_STAGE01_WALKTHROUGH.md"
EXAMPLE = "T400_S1_G1_H2"


def _read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    expected = {path.stem for path in DATA.glob("*.inst")}
    if len(rows) != len(expected) or {row["instance"] for row in rows} != expected:
        raise ValueError("Expected complete, independently checked MBH comparison")
    if {(float(row["short_budget_seconds"]), float(row["long_budget_seconds"])) for row in rows} != {(18, 60)}:
        raise ValueError("This walkthrough refers specifically to the 18 s and 60 s runs")
    return rows


def _number(value: str | float) -> str:
    return f"{float(value):.2f}".rstrip("0").rstrip(".").replace(".", ",")


def _axes_style(ax):
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color("#9eb2c2")
    ax.tick_params(labelcolor=TEXT, labelsize=9, length=3)
    ax.set_axisbelow(True)


def _budget_plot(rows, output):
    figure, ax = plt.subplots(figsize=(8, 3.65))
    _axes_style(ax)
    ax.spines["left"].set_visible(False)
    for i, row in enumerate(rows):
        early = float(row["difference_short_percent"])
        late = float(row["difference_long_percent"])
        ax.plot([early, late], [i, i], color="#a6b6c4", linewidth=1.2, zorder=1)
        ax.scatter(early, i, facecolors="white", edgecolors=BLUE, s=34, linewidths=1.4,
                   zorder=2, label="18 с" if i == 0 else None)
        ax.scatter(late, i, color=TEAL, s=34, marker="D", zorder=3,
                   label="60 с" if i == 0 else None)
    ax.axvline(0, color=NAVY, linestyle="--", linewidth=1, label="Таблица 4")
    ax.set_yticks(range(len(rows)), [row["instance"] for row in rows])
    ax.set_ylim(len(rows) - .45, -.55)
    ax.grid(axis="x", alpha=.2)
    ax.set_xlabel("Отклонение от опубликованного балла MBH, %", color=TEXT)
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.03), ncol=3, frameon=False, fontsize=9)
    figure.tight_layout()
    figure.savefig(output, dpi=210, facecolor="white", bbox_inches="tight")
    plt.close(figure)


def _graph_plot(output):
    figure, ax = plt.subplots(figsize=(7.6, 2.35))
    ax.set(xlim=(0, 1), ylim=(0, 1))
    ax.axis("off")
    nodes = {
        "Предыдущая\nоперация": (.16, .50),
        "Выполнить операцию": (.50, .79),
        "Пропустить окно": (.50, .21),
        "Следующая\nоперация": (.84, .50),
    }
    boxes = []
    for label, (x, y) in nodes.items():
        boxes.append(ax.text(x, y, label, ha="center", va="center", fontsize=11, color=NAVY,
                             bbox={"boxstyle": "round,pad=.5", "fc": BACKGROUND, "ec": "#a7bfd2"}))
    figure.canvas.draw()
    for start, end in ((0, 1), (0, 2), (1, 3), (2, 3)):
        ax.annotate("", xy=boxes[end].get_position(), xytext=boxes[start].get_position(),
                    arrowprops={"arrowstyle": "->", "lw": 1.5, "color": TEAL,
                                "patchA": boxes[start].get_bbox_patch(),
                                "patchB": boxes[end].get_bbox_patch()})
    figure.savefig(output, dpi=210, facecolor="white", bbox_inches="tight")
    plt.close(figure)


def _clock(seconds: float) -> str:
    hours, leftover = divmod(round(seconds), 3600)
    minutes, seconds = divmod(leftover, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def _schedule_example(run_dir: Path, output: Path):
    record = json.loads((run_dir / f"{EXAMPLE}__mbh_reduced.json").read_text(encoding="utf-8"))
    resources = load_resources()
    scenario = load_scenario(DATA / f"{EXAMPLE}.inst", resources)
    look_up = {task.id: task for task in scenario.tasks}
    activities = [(look_up[item["task"]], item["start"], item["duration"]) for item in record["schedule"]]
    first_link = next(i for i, (task, _, _) in enumerate(activities) if task.kind == "download")
    example = activities[max(0, first_link - 2):first_link + 2]
    table = []
    for task, start, duration in example:
        kind = f"Цель {task.target}" if task.kind == "observation" else f"Станция {task.target}"
        table.append([kind, _clock(task.start), _clock(start), _number(duration), _clock(task.end)])

    figure, (slots, memory) = plt.subplots(2, 1, figsize=(7.6, 3.8), sharex=True,
                                         gridspec_kw={"height_ratios": [1, 2]})
    for ax in (slots, memory):
        _axes_style(ax)
        ax.grid(axis="x", alpha=.21)
        ax.set_xlim(0, scenario.horizon / 3600)
    times, levels = [0.0], [resources.storage_initial]
    for task, start, duration in activities:
        photo = task.kind == "observation"
        slots.vlines(start / 3600, float(photo) - .24, float(photo) + .24,
                     color=BLUE if photo else TEAL, linewidth=.85 if photo else 1.35)
        times.append((start + duration) / 3600)
        levels.append(levels[-1] + duration * (resources.observation_rate if photo else -resources.download_rate))
    slots.set_yticks([0, 1], ["Связь", "Съёмка"])
    slots.set_ylim(-.48, 1.48)
    times.append(scenario.horizon / 3600)
    levels.append(levels[-1])
    memory.step(times, levels, where="post", color=BLUE, linewidth=1.3, label="Данные на борту")
    memory.axhline(resources.storage_capacity, color=MUTED, linestyle="--", linewidth=.9,
                   label="Ёмкость памяти")
    memory.set_xticks(range(0, int(scenario.horizon / 3600) + 1, 6))
    memory.set_ylabel("Единицы данных", color=TEXT)
    memory.set_xlabel("Часы от начала сценария", color=TEXT)
    memory.legend(loc="lower center", fontsize=8, ncol=2, frameon=False)
    figure.tight_layout()
    figure.savefig(output, dpi=210, facecolor="white", bbox_inches="tight")
    plt.close(figure)
    return record["validation"], table


def _table_columns(line):
    return [_plain(item.strip()) for item in line.strip("|").split("|")]


def render(comparison: Path, run_dir: Path, output: Path) -> None:
    rows = _read_rows(comparison)
    same = sum(abs(float(row["objective_long"]) - float(row["objective_short"])) <= 1e-5 for row in rows)
    increase = sum(float(row["objective_long"]) > float(row["objective_short"]) + 1e-5 for row in rows)
    decrease = len(rows) - same - increase
    valid_both = sum(int(row["original_formulation_violations_long"]) == 0 for row in rows)
    deviations = [float(row["difference_long_percent"]) for row in rows]
    minimum = f"{min(deviations):+.1f}".replace(".", ",")
    maximum = f"{max(deviations):+.1f}".replace(".", ",")
    output.mkdir(parents=True, exist_ok=True)
    comparison_figure = output / "budget-comparison.png"
    graph_figure = output / "graph-example.png"
    schedule_figure = output / "schedule-example.png"
    _budget_plot(rows, comparison_figure)
    _graph_plot(graph_figure)
    sample, timeline_table = _schedule_example(run_dir, schedule_figure)

    with PdfPages(
        output / "rocha-stage01-walkthrough.pdf",
        metadata={"Title": "НИРС. Как я воспроизводил планирование работы спутника"},
    ) as pdf:
        report = Report(pdf, "Подробный разбор")
        lines = iter(WALKTHROUGH.read_text(encoding="utf-8").splitlines())
        line = next(lines, None)
        while line is not None:
            if line.startswith("# "):
                report.heading(line[2:], title=True)
            elif line.startswith("## "):
                if line.startswith("## 6."):
                    report.new_page()
                report.heading(line[3:])
            elif line.startswith("### "):
                if line == "### Источники и материалы проекта":
                    report.ensure(.27)
                report.heading(line[4:])
            elif line == "<!-- summary -->":
                report.prose(f"В новой серии проверены {len(rows)} расписаний, из них {valid_both} допустимы "
                             "также по исходной постановке. Итог этапа — проверенная реализация и "
                             "экспериментальная оценка влияния бюджета поиска. Точное совпадение с "
                             "методикой авторского запуска пока не установлено.")
            elif line == "<!-- instances -->":
                report.table(["Сценарий", "Часы", "Окна съёмки", "Окна связи"],
                             [[row["instance"], _number(row["horizon_hours"]), row["observation_windows"],
                               row["download_windows"]] for row in rows], [.34, .12, .185, .185])
            elif line == "<!-- graph -->":
                report.figure(graph_figure, "Упрощённая схема выбора операции и пропуска окна.", height=.195)
            elif line == "<!-- example -->":
                report.ensure(.58)
                report.heading("Как выглядит реальное расписание")
                report.prose(f"Фрагмент {EXAMPLE}, MBH, бюджет 60 с. Времена в примере округлены до секунды "
                             "и отсчитываются от начала сценария. В JSON значения сохранены с исходной точностью.")
                report.table(["Операция", "Открытие", "Старт", "Работа, с", "Закрытие"], timeline_table,
                             [.235, .15, .15, .145, .15])
                report.figure(schedule_figure, "Съёмка пополняет память, связь её освобождает. "
                              "На верхней полосе отмечено время начала операций.")
                report.prose(f"За весь горизонт {sample['observations']} съёмок дали "
                             f"{_number(sample['reward'])} баллов. Передано {_number(sample['downloaded'])} "
                             f"единиц данных, ещё {_number(sample['storage_final'])} осталось в памяти. "
                             f"Итоговая оценка {_number(sample['objective'])}.")
            elif line == "<!-- comparison -->":
                report.table(
                    ["Сценарий", "18 с", "60 с", "Статья", "Отличие при 60 с"],
                    [[row["instance"], _number(row["objective_short"]), _number(row["objective_long"]),
                      _number(row["published_mbh"]), f"{float(row['difference_long_percent']):+.1f}%".replace(".", ",")]
                     for row in rows], [.275, .11, .11, .12, .215],
                )
                report.figure(comparison_figure, "Пунктир — значение из статьи. Отрезок связывает два "
                              "бюджета одного сценария.", height=.245)
                comparison_text = f"Баллы выросли в {increase} прогонах и совпали в {same}."
                if decrease:
                    comparison_text += f" В {decrease} прогонах оценка снизилась."
                report.prose(f"{comparison_text} "
                             f"Отклонение 60-секундного прогона от журнальных значений составляет "
                             f"от {minimum}% до {maximum}%.")
            elif line.startswith("```"):
                for code in lines:
                    if code == "```":
                        break
                    report.prose(code, small=True, inset=2)
            elif line.startswith("|"):
                table = []
                while line is not None and line.startswith("|"):
                    table.append(_table_columns(line))
                    line = next(lines, None)
                report.table(table[0], table[2:], [.25, .58] if len(table[0]) == 2 else [.41, .21, .21])
                continue
            elif line:
                report.prose("• " + _plain(line[2:]) if line.startswith("- ") else _plain(line),
                             small=line.startswith("- "), inset=2 if line.startswith("- ") else 0)
            line = next(lines, None)
        report.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comparison", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    render(args.comparison, args.run, args.output)


if __name__ == "__main__":
    main()
