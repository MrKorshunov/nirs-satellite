"""Draw research figures from reconciled schedules and original telemetry."""

import argparse
from collections import defaultdict
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from experiments.stage21.run import read


LABELS = {"fifo": "FIFO", "fifo_star": "FIFO*", "original_full": "Исх. MILP",
          "improved_full": "Улучш. MILP", "improved_reduced": "MILP, сокр. граф", "mbh_reduced": "MBH"}
COLORS = {"fifo": "#355d85", "fifo_star": "#6687a9", "original_full": "#6e5293",
          "improved_full": "#92546c", "improved_reduced": "#536a72", "mbh_reduced": "#176f65"}
METHODS = ("fifo", "fifo_star", "original_full", "improved_full", "mbh_reduced")


def save(fig, target, name):
    for axis in fig.axes:
        axis.spines[["right", "top"]].set_visible(False)
    fig.savefig(target / f"{name}.png", dpi=250, facecolor="white")
    fig.savefig(target / f"{name}.svg", facecolor="white")
    plt.close(fig)


def timeline(geo, catalog, inputs, data, metrics, out):
    ground = np.genfromtxt(geo, delimiter=",", names=True, usecols=("t_s", "lat_deg", "lon_deg"))
    fig, axis = plt.subplots(figsize=(10.5, 4.65), layout="constrained")
    track = axis.scatter(ground["lon_deg"][::15], ground["lat_deg"][::15], c=ground["t_s"][::15] / 3600,
                         s=3, cmap="Blues", vmin=-3, vmax=12)
    colors = dict(zip(("agriculture", "forest", "water", "coast", "environment"),
                      ("#284e72", "#23715c", "#635095", "#ab597b", "#59687b"), strict=True))
    labels = dict(zip(colors, ("Агро", "Лес", "Водоёмы", "Побережье", "Экология"), strict=True))
    for name in colors:
        sites = [site for site in catalog["sites"] if site["category"] == name]
        axis.scatter([s["lon_deg"] for s in sites], [s["lat_deg"] for s in sites], s=20,
                     color=colors[name], label=labels[name], edgecolors="white", linewidths=.4)
    axis.scatter(37.46527778, 56.43194444, marker="D", s=43, color="#b64d65", label="Станция")
    axis.set(xlabel="Долгота, °", ylabel="Широта, °", xlim=(-180, 180), ylim=(-90, 90))
    axis.grid(alpha=.22)
    axis.legend(loc="lower center", bbox_to_anchor=(.5, -0.31), ncols=6, frameon=False)
    fig.colorbar(track, ax=axis, label="Время от эпохи, ч")
    save(fig, out, "ground_catalog")

    fig, axes = plt.subplots(3, 1, figsize=(10.5, 7.5), sharex=True, layout="constrained",
                             gridspec_kw={"height_ratios": [2.4, 1, 1]})
    first = axes[0]
    for task in inputs["scenario"]["tasks"]:
        obs = task["kind"] == "observation"
        first.hlines(6 if obs else 5, float(task["start"]) / 3600, float(task["end"]) / 3600,
                     color="#7b6e97" if obs else "#48796e", linewidth=3)
    operations = metrics["operations"]
    for op in operations:
        obs = op["kind"] == "observation"
        for key, level in (("planned", 4 if obs else 2), ("actual", 3 if obs else 1)):
            start, end = op[f"{key}_start_s"], op[f"{key}_end_s"]
            if start is not None:
                if obs:
                    first.scatter(start / 3600, level, color="#624983", s=12)
                else:
                    first.hlines(level, start/3600, end/3600, color="#176f65", linewidth=3)
    power = np.genfromtxt(data / "power_states.csv", delimiter=",", names=True)
    state = np.genfromtxt(data / "mission03_states.csv", delimiter=",", names=True, usecols=("time_s", "stored_bits"))
    first.set_yticks(range(7), ["Подг. факт", "Связь факт", "Связь план", "Съёмка факт", "Съёмка план",
                              "Окна связи", "Окна съёмки"])
    first.fill_between(power["time_s"]/3600, -.2, .2, where=(power["base_w"] < -10), color="#955d6e")
    first.set_ylim(-.45, 6.5)
    axes[1].plot(state["time_s"]/3600, state["stored_bits"]/8e6, color="#176f65", lw=1.1)
    axes[1].axhline(192, linestyle="--", color="#7a8497", lw=.9)
    axes[1].set_ylabel("Память, МБ")
    axes[2].plot(power["time_s"]/3600, power["battery_wh"], color="#355d85", lw=1.1)
    axes[2].set(xlabel="Время от эпохи, ч", ylabel="Заряд, Вт·ч", xlim=(0, 12))
    for axis in axes:
        axis.grid(axis="x", alpha=.22)
    save(fig, out, "plan_actual")

    captures = [op for op in operations if op["kind"] == "observation" and op["actual_end_s"]]
    at = captures[1]["actual_end_s"]
    window = (power["time_s"] >= at - 66) & (power["time_s"] <= at + 20)
    trace = np.genfromtxt(data / "adcs_trace.csv", delimiter=",", names=True)
    get = lambda key: np.column_stack([trace[f"{key}_{i}"][window] for i in (1, 2, 3)])
    t = power["time_s"][window] - at
    fig, axes = plt.subplots(3, 2, figsize=(10.5, 8), sharex=True, layout="constrained")
    angles = np.maximum(1e-5, np.degrees(4*np.arctan(np.linalg.norm(get("sigma_BR"), axis=1))))
    rates = np.maximum(1e-6, np.linalg.norm(get("omega_BR_B_rad_s"), axis=1))
    axes[0, 0].semilogy(t, angles, color="#355d85")
    axes[0, 0].axhline(1, color="#92546c", linestyle="--")
    axes[0, 0].set_ylabel("Ошибка, °")
    axes[0, 1].semilogy(t, rates, color="#355d85")
    axes[0, 1].axhline(.007, color="#92546c", linestyle="--")
    axes[0, 1].set_ylabel("Ошибка скорости, рад/с")
    rpm = get("wheel_speed_rad_s") * 60 / (2 * np.pi)
    names = ("X", "Y", "Z")
    for i, color in enumerate(("#355d85", "#92546c", "#176f65")):
        axes[1, 0].plot(t, rpm[:, i], color=color, label=names[i])
        axes[1, 1].plot(t, get("wheel_torque_applied_Nm")[:, i] * 1000, color=color)
        margin = .03 - np.abs(get("wheel_speed_rad_s")[:, i]) * .03 / (5000 * 2*np.pi/60)
        axes[2, 0].plot(t, margin * 1000, color=color)
    axes[1, 0].legend(frameon=False, loc="upper right")
    axes[1, 0].set_ylabel("Скорость, об/мин")
    axes[1, 1].set_ylabel("Момент, мН·м")
    axes[2, 0].set_ylabel("Запас, мН·м·с")
    axes[2, 1].plot(t, power["panel_w"][window], label="Генерация", color="#176f65")
    axes[2, 1].plot(t, -sum(power[key][window] for key in ("base_w", "imager_w", "transmitter_w")),
                    label="Потребление", color="#92546c")
    axes[2, 1].set_ylabel("Мощность, Вт")
    axes[2, 1].legend(frameon=False, fontsize=8)
    for axis in axes.ravel():
        axis.axvline(0, color="#687485", ls=":", lw=.85)
        axis.grid(alpha=.17)
    axes[2, 0].set_xlabel("До окончания экспозиции, с")
    axes[2, 1].set_xlabel("До окончания экспозиции, с")
    save(fig, out, "attitude_power")


def comparison(old, new, bounds, out):
    base = {(row["scenario"], row["method"]): row for row in old if row["budget_s"] == 60}
    methods = METHODS
    fig, axes = plt.subplots(2, 2, figsize=(10.5, 6.7), layout="constrained")
    metrics = (("actual_n", "Выполнено, шт."), ("actual_value", "Реализованная ценность, баллы"),
               ("average_value", "Средняя ценность, баллы"), ("delivered_value", "Доставленная ценность, баллы"))
    for axis, (key, label) in zip(axes.ravel(), metrics, strict=True):
        values = [base["E01-12", name][key] for name in methods]
        bars = axis.bar([LABELS[name] for name in methods], values, color=[COLORS[name] for name in methods])
        axis.bar_label(bars, fmt="%.1f" if key == "average_value" else "%.0f", fontsize=9, padding=3)
        axis.set_ylim(0, max(values) * 1.17)
        axis.set_ylabel(label)
        axis.grid(axis="y", alpha=.18)
    save(fig, out, "nominal_comparison")

    fig, axes = plt.subplots(2, 2, figsize=(10.5, 7), layout="constrained")
    treatments = (("E04-64", "E04-128", "E01-12"), ("E05-05", "E05-10", "E01-12"),
                  ("E06-06", "E06-12", "E01-12"), ("E03-U", "E01-12", "E03-C"))
    labels = (([64, 128, 192], "Память, МБ", "actual_n", "Съёмки, шт."),
              ([.5, 1, 4], "Скорость, Мбит/с", "delivered_mb", "Передано, МБ"),
              ([.6, 1.2, 50.13], "Энергоквота, Вт·ч", "actual_value", "Реализовано, баллы"),
              (["Равная", "Штатная", "Концентр."], "Распределение ценности", "actual_value", "Реализовано, баллы"))
    for axis, cases, (levels, caption, key, ylabel) in zip(axes.ravel(), treatments, labels, strict=True):
        for method in methods:
            axis.plot(list(map(str, levels)), [base[case, method][key] for case in cases], marker="o",
                      ms=4, color=COLORS[method], label=LABELS[method])
        axis.set(xlabel=caption, ylabel=ylabel)
        axis.grid(alpha=.2)
    axes[0, 0].legend(frameon=False, fontsize=7, ncols=2)
    save(fig, out, "sensitivity")

    fig, axes = plt.subplots(1, 2, figsize=(10.5, 4.2), layout="constrained")
    for method in methods:
        r = [base["E05-05", method], base["E05-10", method], base["E01-12", method]]
        axes[0].plot([.5, 1, 4], [x["generated_mb"] for x in r], color=COLORS[method], marker="o",
                     label=LABELS[method], alpha=.8)
        axes[0].plot([.5, 1, 4], [x["delivered_mb"] for x in r], color=COLORS[method], ls="--", marker=".")
        axes[1].plot([.5, 1, 4], [x["final_mb"] for x in r], color=COLORS[method], marker="o")
    axes[0].set(ylabel="Сформировано / передано, МБ", xlabel="Скорость, Мбит/с")
    axes[1].set(ylabel="Осталось, МБ", xlabel="Скорость, Мбит/с")
    axes[0].legend(frameon=False, fontsize=7, ncols=2)
    for axis in axes:
        axis.grid(alpha=.2)
    save(fig, out, "data_flow")

    fig, axes = plt.subplots(1, 2, figsize=(10.5, 4), layout="constrained")
    for method in methods:
        selected = sorted((r for r in old if r["scenario"] == "E01-12" and r["method"] == method),
                          key=lambda r: r["budget_s"])
        axes[0].plot([x["budget_s"] for x in selected], [x["independent_plan_score"] for x in selected],
                     marker="o", color=COLORS[method], label=LABELS[method])
    axes[0].axhline(1670, color="#687485", ls=":", label="Доказанный максимум")
    axes[0].set(xlabel="Лимит, с", ylabel="Целевая функция плана Z")
    capacities = bounds["capacities"]
    axes[1].plot([str(x["memory_mb"]) for x in capacities], [x["observations_upper"] for x in capacities],
                 marker="o", color="#176f65")
    axes[1].set(xlabel="Квота памяти, МБ", ylabel="Точный максимум съёмок")
    for axis in axes:
        axis.grid(alpha=.22)
    axes[0].legend(frameon=False, fontsize=6.6, ncols=2)
    save(fig, out, "budget_bounds")

    density = defaultdict(list)
    for row in new:
        if (row["scenario"].startswith("D-CAT-22-clustered") and row["limit_s"] == 8
                and row["planned_n"] is not None):
            density[row["method"], row["catalog_n"]].append(row)
    if density:
        fig, axes = plt.subplots(1, 2, figsize=(10.5, 4), layout="constrained")
        for method in ("fifo", "mbh_reduced"):
            counts = sorted(n for m, n in density if m == method)
            for axis, metric, ylabel in zip(axes, ("planned_n", "planned_value"),
                                            ("Запланировано, шт.", "Ценность плана, баллы"), strict=True):
                series = [[r[metric] for r in density[method, n]] for n in counts]
                axis.fill_between(counts, [min(v) for v in series], [max(v) for v in series],
                                  color=COLORS[method], alpha=.13)
                axis.plot(counts, [median(v) for v in series], marker="o", color=COLORS[method], label=LABELS[method])
                axis.set(xlabel="Число заявок", ylabel=ylabel, xticks=counts)
                axis.grid(alpha=.2)
        axes[0].legend(frameon=False)
        save(fig, out, "density")

    fig, axis = plt.subplots(figsize=(10.5, 4.2), layout="constrained")
    energy = (("solar_wh", "Генерация", "#176f65"), ("load_wh", "Нагрузка", "#355d85"),
              ("eps_loss_wh", "Потери цикла", "#6e5293"), ("spill_wh", "Сброс", "#92546c"))
    for i, (metric, label, color) in enumerate(energy):
        axis.bar(np.arange(5) + .18*(i-1.5), [base["E01-12", m][metric] for m in methods],
                 width=.16, label=label, color=color)
    axis.set(xticks=np.arange(5), xticklabels=[LABELS[name] for name in methods], ylabel="Энергия, Вт·ч")
    axis.grid(axis="y", alpha=.2)
    axis.legend(frameon=False, ncols=4)
    save(fig, out, "energy_balance")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old", type=Path, required=True)
    parser.add_argument("--new", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    old, new = (read(args.summary / name) for name in ("baseline.json", "diagnostics.json"))
    comparison(old, new, read(args.new / "nominal_bounds.json"), args.out)
    base = args.old / "E01-12"
    trial = base / "60" / "mbh_reduced"
    metrics = read(trial / "physical_metrics.json")
    data = args.old / metrics["telemetry_path"]
    timeline(data / "mission03_groundtrack.csv", read(base / "catalog.json"),
             read(base / "planner_inputs.json"), data, metrics, args.out)


if __name__ == "__main__":
    main()
