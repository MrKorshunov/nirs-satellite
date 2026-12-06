"""Publication-size figures from the frozen Stage 2.1 results and replay records."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Polygon
import numpy as np

from .report import COLORS, LABELS, METHODS

SHORT = ("FIFO", "FIFO*", "Исх. MILP", "Улучш. MILP", "MBH")
PLOT_METHODS = [method for method in METHODS if method != "fifo_star"]
PLOT_LABELS = {**LABELS, "fifo": "FIFO / FIFO*"}
INK = "#263650"
ACCENT = "#357587"


def finish(fig, directory, name):
    fig.savefig(directory / f"{name}.png", dpi=450, facecolor="white", bbox_inches="tight", pad_inches=.08)
    plt.close(fig)


def axis_style(ax):
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", alpha=.2)
    ax.set_axisbelow(True)


def get_rows(rows):
    return {(r["scenario"], r["method"]): r for r in rows if r["budget_s"] == 60}


def nominal_plot(rows, out):
    fig, axes = plt.subplots(3, 1, figsize=(6.3, 6), layout="constrained")
    for ax, key, title, pattern in zip(
            axes, ("actual_value", "independent_plan_score", "decision_s"),
            ("Фактическая ценность, баллы", "Целевая функция плана, усл. ед.", "Время расчёта, с"),
            ("{:.0f}", "{:.0f}", "{:.2f}"), strict=True):
        values = [rows["E01-12", method][key] for method in METHODS]
        bars = ax.bar(SHORT, values, color=[COLORS[method] for method in METHODS], width=.63)
        ax.bar_label(bars, labels=[pattern.format(value).replace(".", ",") for value in values], padding=4)
        ax.set_ylim(0, max(values) * 1.24)
        ax.set_title(title, loc="left")
        axis_style(ax)
    finish(fig, out, "nominal_nir010")


def grouped(rows, out, name, cases, labels, panels):
    fig, axes = plt.subplots(len(panels), 1, figsize=(6.3, 2 * len(panels) + .55), layout="constrained")
    positions = np.arange(len(cases))
    for ax, (key, title) in zip(np.atleast_1d(axes), panels, strict=True):
        for index, method in enumerate(PLOT_METHODS):
            ax.bar(positions + .19 * (index - 1.5), [rows[case, method][key] for case in cases],
                   color=COLORS[method], width=.17, label=PLOT_LABELS[method])
        ax.set(xticks=positions, xticklabels=labels, title=title)
        axis_style(ax)
    np.atleast_1d(axes)[0].legend(ncol=2, loc="lower center", bbox_to_anchor=(.5, 1.20), frameon=False)
    finish(fig, out, name)


def quantity_plot(rows, out):
    fig, ax = plt.subplots(figsize=(6.3, 3.25), layout="constrained")
    y = np.arange(len(PLOT_METHODS))
    for pair, marker, offset in (("A", "o", -.10), ("B", "s", .10)):
        delta = [rows[f"E02-{pair}90", m]["actual_value"] - rows[f"E02-{pair}60", m]["actual_value"]
                 for m in PLOT_METHODS]
        ax.scatter(delta, y + offset, marker=marker, s=47, label=f"Пара {pair}", zorder=3,
                   c=[COLORS[m] for m in PLOT_METHODS])
    ax.axvline(0, color=INK, lw=.9)
    ax.set(yticks=y, yticklabels=[PLOT_LABELS[m] for m in PLOT_METHODS],
           xlabel="Изменение фактической ценности при добавлении 30 заявок, баллы")
    ax.invert_yaxis()
    ax.legend(loc="lower center", bbox_to_anchor=(.5, 1), frameon=False, ncol=2)
    axis_style(ax)
    finish(fig, out, "density_nir010")


def budget_plot(rows, out):
    fig, ax = plt.subplots(figsize=(6.3, 3.6), layout="constrained")
    for method in PLOT_METHODS:
        group = sorted((r for r in rows if r["scenario"] == "E01-12" and r["method"] == method),
                       key=lambda r: r["budget_s"])
        ax.plot([row["budget_s"] for row in group], [row["independent_plan_score"] for row in group],
                marker="o", lw=1.5, color=COLORS[method], label=PLOT_LABELS[method])
    ax.set(xticks=(20, 60, 180), xlabel="Лимит стенового времени, с", ylabel="Целевая функция плана, усл. ед.")
    axis_style(ax)
    ax.legend(loc="lower center", bbox_to_anchor=(.5, 1), frameon=False, ncol=2)
    finish(fig, out, "budget_nir010")


def energy_plot(rows, out):
    fig, axes = plt.subplots(2, 1, figsize=(6.3, 4.7), layout="constrained")
    panels = [
        (("solar_wh", "Генерация", "#457797"), ("load_wh", "Потребление", "#6f5599")),
        (("eps_loss_wh", "Потери цикла", "#277565"), ("spill_wh", "Избыток при полном заряде", "#984964")),
    ]
    for ax, series in zip(axes, panels, strict=True):
        pos = np.arange(len(METHODS))
        for index, (key, name, color) in enumerate(series):
            ax.bar(pos + (index - .5) * .32, [rows["E01-12", m][key] for m in METHODS], width=.30,
                   color=color, label=name)
        ax.set(xticks=pos, xticklabels=SHORT, ylabel="Энергия, Вт·ч")
        axis_style(ax)
        ax.legend(loc="lower center", bbox_to_anchor=(.5, 1), ncol=2, frameon=False)
    finish(fig, out, "energy_nir010")


def time_spans(seconds, state):
    changes = np.diff(np.r_[False, state, False].astype(int))
    starts = np.flatnonzero(changes == 1)
    ends = np.flatnonzero(changes == -1)
    return [(max(0., seconds[a] - 1), seconds[b - 1]) for a, b in zip(starts, ends, strict=True)]


def gantt(archive, out, replay=None):
    prefix = "E01-12/60/mbh_reduced"
    with ZipFile(archive) as source:
        metrics = json.loads(source.read(f"{prefix}/physical_metrics.json"))
        summary = json.loads(source.read(f"{metrics['telemetry_path']}/mission03_summary.json"))
        executor = json.loads(source.read("E01-12/executor_config.json"))
    operations = metrics["operations"]
    actual = [op for op in operations if op["actual_start_s"] is not None]
    prepoint = executor["point_policy"]["prepoint_s"]
    plan_prep = []
    previous_end = 0.
    for row in (op for op in operations if op["kind"] == "observation"):
        planned_start = row["planned_start_s"]
        plan_prep.append((max(previous_end, planned_start - prepoint), planned_start))
        previous_end = row["planned_end_s"]
    if replay:
        power = np.genfromtxt(replay / "power_states.csv", delimiter=",", names=True)
        measured = time_spans(power["time_s"], np.isclose(power["imager_w"], 4.0))
        idle = time_spans(power["time_s"], np.isclose(power["base_w"], 6.863)
                          & np.isclose(power["imager_w"], 0) & np.isclose(power["transmitter_w"], 0))
    else:
        measured = idle = []
    first_shot = next(row["planned_start_s"] for row in operations if row["kind"] == "observation")
    scale = ((0, 12), ((first_shot - 100) / 3600, (first_shot + 175) / 3600))
    fig, axes = plt.subplots(2, 1, figsize=(6.3, 5), layout="constrained")
    for pos, ax in enumerate(axes):
        for level, stage, records, preparation in (
                (1, "planned", operations, plan_prep), (0, "actual", actual, measured)):
            if not replay or stage == "planned":
                mask = np.ones(43200, dtype=bool)
                for start, end in [*preparation, *((op[f"{stage}_start_s"], op[f"{stage}_end_s"]) for op in records)]:
                    mask[max(0, int(np.floor(start))):int(np.ceil(end))] = False
                waiting = time_spans(np.arange(1, len(mask) + 1), mask)
            else:
                waiting = idle
            for spans, color, y, thickness in (
                    (waiting, "#bac3ce", level - .12, .09), (preparation, "#4e76a2", level + .03, .17)):
                ax.broken_barh([(start / 3600, (end - start) / 3600) for start, end in spans],
                               (y, thickness), facecolor=color)
            for row in records:
                start, end = row[f"{stage}_start_s"] / 3600, row[f"{stage}_end_s"] / 3600
                if row["kind"] == "observation":
                    ax.scatter(start, level, marker="D", s=18, color="#77519e", zorder=3)
                else:
                    ax.broken_barh([(start, end - start)], (level - .16, .15), facecolor="#258276")
        ax.set(xlim=scale[pos], ylim=(-.45, 1.45), yticks=(0, 1),
               yticklabels=("Факт", "План"), xlabel="Время от эпохи, ч")
        ax.grid(axis="x", alpha=.25)
    ax = axes[0]
    ax.scatter([], [], marker="D", color="#77519e", label="Экспозиция")
    ax.plot([], [], lw=4, color="#258276", label="Передача")
    ax.plot([], [], lw=4, color="#4e76a2", label="Подготовка")
    ax.plot([], [], lw=4, color="#bac3ce", label="Ожидание")
    ax.legend(loc="lower center", bbox_to_anchor=(.5, 1), ncol=2, frameon=False)
    axes[1].set_title("Увеличение: первые экспозиции", loc="left")
    finish(fig, out, "timeline_nir010")
    if replay:
        trace = np.genfromtxt(replay / "mission03_states.csv", delimiter=",", names=True,
                              usecols=("time_s", "stored_bits", "battery_wh"))
        times = trace["time_s"] / 3600
        memory = trace["stored_bits"] / 8e6
        charge = trace["battery_wh"]
    else:
        times = [0.]
        memory = [summary["data_balance"]["initial_bits"] / 8e6]
        charge = [summary["battery_initial_wh"]]
        for op in actual:
            for edge in ("start", "end"):
                reading = op[f"physical_resources_at_slot_{edge}"]
                times.append(op[f"physical_{edge}_s"] / 3600)
                memory.append(reading["stored_bits"] / 8e6)
                charge.append(reading["battery_wh"])
        times.append(12.)
        memory.append(summary["final_stored_bits"] / 8e6)
        charge.append(summary["battery_final_wh"])
    fig, axes = plt.subplots(2, 1, figsize=(6.3, 4), sharex=True, layout="constrained")
    for ax, values, cap, ylabel, name in (
            (axes[0], memory, summary["memory_capacity_bits"] / 8e6, "Данные, МБ", "Квота памяти"),
            (axes[1], charge, summary["battery_reserve_wh"], "Энергия, Вт·ч", "Резерв батареи")):
        if replay:
            ax.plot(times, values, color=COLORS["mbh_reduced"], lw=1.35, label="Телеметрия MBH")
        else:
            ax.scatter(times, values, color=COLORS["mbh_reduced"], s=10, label="На границах операций")
        ax.axhline(cap, ls="--", color=INK, lw=.85, label=name)
        ax.set(ylabel=ylabel, xlim=(0, 12), ylim=(0, max(max(values), cap) * 1.13))
        ax.legend(loc="lower center", bbox_to_anchor=(.5, 1), ncol=2, frameon=False)
        axis_style(ax)
    axes[1].set(xlabel="Время от эпохи, ч", xticks=range(0, 13, 2))
    finish(fig, out, "time_resources_nir010")


def box(ax, x, y, label, *, shape="process", width=.32):
    height = .105
    if shape == "decision":
        patch = Polygon([(x-width/2, y), (x, y+height*.8), (x+width/2, y), (x, y-height*.8)],
                        facecolor="#e8eef5", edgecolor=INK, linewidth=1)
    else:
        radius = .045 if shape == "terminal" else .013
        patch = FancyBboxPatch((x-width/2, y-height/2), width, height,
                               boxstyle=f"round,pad=0.01,rounding_size={radius}",
                               facecolor="#e8eef5" if shape == "terminal" else "#f5f8fa", edgecolor=INK,
                               linewidth=1)
    ax.add_patch(patch)
    ax.text(x, y, label, ha="center", va="center", fontsize=11, color=INK)


def arrow(ax, a, b):
    ax.annotate("", xy=b, xytext=a, arrowprops={"arrowstyle": "->", "color": ACCENT, "lw": 1.15})


def flow_figures(out):
    def flow(name, nodes, links, notes=()):
        fig, ax = plt.subplots(figsize=(6.3, 4.3))
        ax.set(xlim=(0, 1), ylim=(0, 1), aspect="auto")
        ax.axis("off")
        for a, b in links:
            arrow(ax, a, b)
        for x, y, label, shape, width in nodes:
            box(ax, x, y, label, shape=shape, width=width)
        for x, y, label in notes:
            ax.text(x, y, label, fontsize=9.5, color=INK)
        finish(fig, out, name)

    flow("fifo_nir010", [
        (.45,.90,"Начало", "terminal",.24),
        (.45,.74,"Выбрать контакты и упорядочить окна", "process",.65),
        (.45,.53,"Есть ещё окно?", "decision",.47),
        (.84,.53,"Расписание", "terminal",.25),
        (.45,.32,"Проверить окно и ресурсы\nFIFO* учитывает тангаж", "process",.60),
        (.45,.12,"Добавить допустимую операцию", "process",.58),
    ], [((.45,.84),(.45,.80)),((.45,.68),(.45,.61)),((.45,.45),(.45,.38)),
        ((.45,.26),(.45,.18)),((.16,.12),(.075,.12)),((.075,.12),(.075,.53)),
        ((.075,.53),(.215,.53)),((.685,.53),(.703,.53))],
        [(.47,.415,"да"),(.69,.58,"нет")])
    flow("mbh_nir010", [
        (.50,.89,"Начало", "terminal",.24),
        (.50,.72,"Сократить граф и получить\nдопустимое начальное решение", "process",.61),
        (.50,.53,"Решить подзадачу MILP\nи обновить лучший план", "process",.58),
        (.50,.32,"Есть бюджет и шаги?", "decision",.61),
        (.50,.11,"Лучшее проверенное расписание", "terminal",.60),
    ], [((.5,.84),(.5,.775)),((.50,.66),(.50,.585)),((.50,.475),(.50,.401)),((.50,.24),(.50,.17)),
        ((.8,.32),(.89,.32)),((.89,.32),(.89,.53)),((.89,.53),(.79,.53))],
        [(.90,.415,"да"),(.53,.20,"нет")])
    flow("physical_nir010", [
        (.5,.85,"Орбита, вращение Земли и Солнце", "process",.71),
        (.23,.60,"Динамика ориентации\nи три маховика", "process",.41),
        (.76,.60,"Освещённость и окна\nназемной доступности", "process",.43),
        (.23,.35,"Панели, нагрузки\nи аккумулятор", "process",.41),
        (.76,.35,"Камера, буфер\nи радиоканал", "process",.43),
        (.50,.12,"Журналы состояний и событий", "terminal",.58),
    ], [((.39,.79),(.23,.66)),((.61,.79),(.76,.66)),((.23,.54),(.23,.41)),((.76,.54),(.76,.41)),
        ((.44,.35),(.55,.35)),((.24,.29),(.37,.17)),((.76,.29),(.63,.17))])
    flow("integration_nir010", [
        (.5,.87,"Трасса простоя, каталог и ресурсы", "process",.71),
        (.5,.68,"Общие окна + математический план", "process",.71),
        (.5,.49,"Независимая проверка и сетка 1 с", "process",.71),
        (.5,.30,"Исполнение программы в Basilisk", "process",.71),
        (.5,.11,"Сопоставление плана и факта", "terminal",.64),
    ], [((.5,a),(.5,b)) for a,b in ((.81,.74),(.62,.55),(.43,.36),(.24,.17))])


def spacecraft(out):
    fig, ax = plt.subplots(figsize=(6.3, 3.75), layout="constrained")
    ax.set(xlim=(-2.2, 4.55), ylim=(-2.2, 3.1), aspect="equal")
    ax.axis("off")
    origin = np.array([-.65, -.10])
    ex, ey, ez = np.array([.56,.36]), np.array([0.,-.97]), np.array([.99,.23])
    x, y, z = ex, 2 * ey, 3 * ez
    faces = [
        ([origin, origin + z, origin + z + y, origin + y], "#dbe6ef"),
        ([origin, origin + x, origin + x + z, origin + z], "#edf3f7"),
        ([origin + z, origin + x + z, origin + x + z + y, origin + z + y], "#c3d4e5"),
    ]
    for points, color in faces:
        ax.add_patch(Polygon(points, closed=True, facecolor=color, edgecolor=INK, lw=1.45))
    for i in (1, 2):
        pts = [origin + i * ez, origin + i * ez + y]
        ax.plot(*np.asarray(pts).T, lw=.7, color="#8396ab")
    ax.plot(*np.asarray([origin + ey, origin + ey + z]).T, lw=.7, color="#8396ab")
    ax.text(1.0, .63, "3U · 300 мм", rotation=13, ha="center", fontsize=11)
    ax.text(-1.30, -.92, "2U · 200 мм", rotation=90, ha="center", va="center", fontsize=11)
    ax.text(-.92, .41, "1U · 100 мм", ha="left", fontsize=11)
    base = np.array([.14, 1.38])
    for vec, text, position in ((1.55 * ex, "+Bₓ, по скорости", (.80, 2.34)),
                                (1.1 * ey, "+Bᵧ, надир и визир", (.34, -.07)),
                                (2.27 * ez, "+$B_z$, по r × v", (2.62, 1.95))):
        arrow(ax, base, base+vec)
        ax.text(*position, text, fontsize=11, color=INK)
    finish(fig, out, "cubesat_nir010")


def raw_visuals(raw, out):
    trace = np.genfromtxt(raw / "mission03_groundtrack.csv", delimiter=",", names=True,
                         usecols=("t_s", "lat_deg", "lon_deg"))
    hours = trace["t_s"] / 3600
    if np.min(hours) < 0 or np.max(hours) > 12 + 1e-8:
        raise ValueError("Ground-track time outside the 12-hour physical run")
    if np.max(np.abs(trace["lat_deg"])) > 90 or np.max(np.abs(trace["lon_deg"])) > 180:
        raise ValueError("Ground-track coordinates outside geodetic bounds")
    fig, ax = plt.subplots(figsize=(6.3, 3.4), layout="constrained")
    pts = ax.scatter(trace["lon_deg"][::18], trace["lat_deg"][::18], c=hours[::18],
                     cmap="Blues", vmin=0, vmax=12, s=4)
    ax.scatter([37.46527778], [56.43194444], marker="D", c="#914466", s=31, label="Станция Орево")
    ax.set(xlabel="Долгота, град", ylabel="Широта, град", xlim=(-180,180), ylim=(-90,90))
    ax.set_xticks(range(-180,181,60))
    ax.grid(alpha=.22)
    ax.legend(loc="lower center", bbox_to_anchor=(.5, 1.01), frameon=False)
    fig.colorbar(pts, ax=ax, label="Время от эпохи, ч", ticks=(0,3,6,9,12))
    finish(fig, out, "groundtrack_nir010")
    summary = json.loads((raw / "mission03_summary.json").read_bytes())
    episode = next(task for task in summary["tasks"] if task["capture_times_s"])
    end = episode["capture_times_s"][0]
    state = np.genfromtxt(raw / "adcs_trace.csv", delimiter=",", names=True,
                         usecols=("time_s","sigma_BR_1","sigma_BR_2","sigma_BR_3"))
    t = state["time_s"] - end
    mask = (t >= -63) & (t <= 8)
    angles = np.rad2deg(4 * np.arctan(np.linalg.norm(
        [state[f"sigma_BR_{i}"][mask] for i in (1,2,3)], axis=0)))
    fig, ax = plt.subplots(figsize=(6.3, 3.35), layout="constrained")
    ax.semilogy(t[mask], np.maximum(angles, 1e-6), color="#486c9c", lw=1.55, label="Ошибка ориентации")
    ax.axvspan(-1, 0, color="#b4d7d1", label="Экспозиция")
    ax.axhline(1, color="#994560", ls="--", lw=1, label="Порог 1°")
    ax.set(xlabel="Время относительно окончания экспозиции, с", ylabel="Ошибка, град",
           title=f"E01-12, MBH, {episode['id']}")
    ax.legend(loc="lower center", bbox_to_anchor=(.5, 1.14), ncol=3, frameon=False)
    ax.grid(alpha=.2)
    finish(fig, out, "orientation_nir010")


def generate(report, out, replay=None):
    rows = json.loads((report / "comparison.json").read_bytes())
    indexed = get_rows(rows)
    out.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.family":"DejaVu Sans", "font.size":10.5, "axes.labelcolor":INK,
                         "axes.titlesize":11, "xtick.color":INK, "ytick.color":INK})
    nominal_plot(indexed, out)
    budget_plot(rows, out)
    quantity_plot(indexed, out)
    grouped(indexed, out, "values_nir010", ("E03-U","E03-C"), ("Равная","Концентрация"),
            (("actual_value","Фактическая ценность, баллы"),))
    for name, low, high, labels in (
            ("memory", "E04-64", "E04-128", ("64", "128", "192 МБ")),
            ("radio", "E05-05", "E05-10", ("0,5", "1", "4 Мбит/с")),
            ("energy_limit", "E06-06", "E06-12", ("0,6", "1,2", "50,13 Вт·ч"))):
        grouped(indexed, out, f"{name}_nir010", (low, high, "E01-12"), labels,
                (("actual_value","Фактическая ценность, баллы"), ("delivered_mb","Фактически передано, МБ")))
    energy_plot(indexed, out)
    gantt(report / "evidence/E01-12.zip", out, replay)
    flow_figures(out)
    spacecraft(out)
    if replay:
        raw_visuals(replay, out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--replay", type=Path, help="Identified nominal MBH replay for orbit and ADCS")
    args = parser.parse_args()
    generate(args.report, args.out, args.replay)


if __name__ == "__main__":
    main()
