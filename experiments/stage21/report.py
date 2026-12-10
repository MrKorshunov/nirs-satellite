"""Rebuild comparative tables, paired analyses and figures from run evidence."""

import argparse
from collections import Counter
import csv
import itertools
from pathlib import Path
import statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from experiments.stage02_integration.run import read, sha256
from .run import DESIGN, check_frozen, write


METHODS = read(DESIGN)["methods"]
LABELS = dict(zip(METHODS, ("FIFO", "FIFO*", "Исх. MILP", "Улучш. MILP", "MBH")))
COLORS = dict(zip(METHODS, ("#35485d", "#547aad", "#9d4869", "#20776b", "#6a51a3")))
BITS_PER_MB = 8_000_000
J_PER_WH = 3600


def existing(path):
    return read(path) if path.is_file() else {}


def ratio(numerator, denominator):
    return numerator / denominator if numerator is not None and denominator else None


def summarize(root, base, spec, seconds, method):
    folder = base / str(seconds) / method
    inputs = read(base / "planner_inputs.json")
    tasks = inputs["scenario"]["tasks"]
    values = {t["target"]: t["profit"] for t in tasks if t["kind"] == "observation"}
    validation = existing(folder / "validation.json")
    solution = existing(folder / "schedule.json")
    native = solution.get("solver", {})
    original = solution.get("original_validation") or {}
    execution = existing(folder / "physical_metrics.json")
    supervision = existing(folder / "supervision.json")
    status = existing(folder / "plan_status.json")
    if "telemetry_path" in execution:
        path = root / execution["telemetry_path"]
    else:
        path = folder / "physical"
    info, energy = execution.get("information", {}), execution.get("energy", {})
    resources, wheels = execution.get("resources", {}), execution.get("wheels", {})
    ops = execution.get("operations", [])
    for key in ("generated_bits", "delivered_bits", "final_bits"):
        if info and key not in info:
            raise ValueError(f"{folder} has an incomplete information ledger")
    valid = status.get("mathematical_status") == "valid"
    observed = execution.get("observations_executed")
    value = execution.get("value_executed")
    radio_rate = inputs["resources"]["download_rate"]
    objective = validation.get("objective") if valid else None
    if objective is not None:
        replay_objective = validation["reward"] + validation["observations"] * inputs["step"] - (
            validation["storage_final"] / radio_rate)
        if abs(objective - replay_objective) > 1e-5:
            raise ValueError(f"Objective mismatch at {folder}")
    physical_score = None if value is None else value + observed * inputs["step"] - (
        info["final_bits"] / 1e6 / radio_rate)
    if info:
        residual = info["initial_bits"] + info["generated_bits"] - info["delivered_bits"] - (
            info["final_bits"] + info["documented_losses_bits"])
        if abs(residual - info["unexplained_bits"]) > 1:
            raise ValueError(f"Data ledger does not close at {folder}")
    plan_energy = inputs["resources"]["energy_initial"] - validation["energy_final"] if valid else None
    return {
        "scenario": spec["id"], "family": spec["id"][:3], "horizon_h": inputs["scenario"]["horizon_seconds"] / 3600,
        "method": method, "budget_s": seconds, "catalog_n": inputs["scenario"]["target_count"],
        "available_n": len(values), "opportunities_n": sum(t["kind"] == "observation" for t in tasks),
        "contacts_n": sum(t["kind"] == "download" for t in tasks),
        "potential_value": sum(values.values()), "mathematical_status": status.get("mathematical_status", "not_run"),
        "physical_status": execution.get("physical_status", status.get("physical_status", "not_started")),
        "failed_physical_attempts": sum(1 for _ in folder.glob("physical_attempt_*.json")),
        "solver_status": ("contact_" if method.startswith("fifo") else "") + native["status"] if native else None,
        "deadline_status": supervision.get("status"), "deadline_reason": supervision.get("reason"),
        "decision_s": supervision.get("decision_s"), "cleanup_s": supervision.get("cleanup_s"),
        "physical_process_s": execution.get("physical_process_s"),
        "native_objective": native.get("objective") if not method.startswith("fifo") else None,
        "independent_plan_score": objective, "independent_actual_score": physical_score,
        "upper_bound": native.get("upper_bound") if not method.startswith("fifo") else None,
        "bound_scope": {"original_full": "original_full_graph", "improved_full": "improved_full_graph",
                        "mbh_reduced": "improved_reduced_graph"}.get(method),
        "mip_gap": native.get("mip_gap") if not method.startswith("fifo") else None,
        "graph_nodes": solution.get("graph_nodes"), "arcs": solution.get("arcs"),
        "original_replay_valid": not bool(original["violations"]) if original else None,
        "planned_n": validation.get("observations") if valid else None,
        "actual_n": observed, "observations_fulfilled_fraction": ratio(observed, validation.get("observations")),
        "planned_value": validation.get("reward") if valid else None, "actual_value": value,
        "potential_value_fraction": ratio(value, sum(values.values())),
        "plan_data_mb": validation["observations"] * inputs["resources"]["observation_rate"]
        * inputs["step"] / 8 if valid else None,
        "plan_down_mb": validation["downloaded"] / 8 if valid else None,
        "plan_final_mb": validation["storage_final"] / 8 if valid else None,
        "generated_mb": info["generated_bits"] / BITS_PER_MB if info else None,
        "delivered_mb": info["delivered_bits"] / BITS_PER_MB if info else None,
        "downlinked_fraction": ratio(info.get("delivered_bits"), info.get("generated_bits")),
        "final_mb": info["final_bits"] / BITS_PER_MB if info else None,
        "max_memory_mb": execution["memory_max_bits"] / BITS_PER_MB if info else None,
        "memory_mb": inputs["resources"]["storage_capacity"] / 8, "radio_mbps": radio_rate,
        "data_error_bits": info.get("unexplained_bits"),
        "math_budget_wh": inputs["resources"]["energy_initial"], "math_spent_wh": plan_energy,
        "battery_initial_config_wh": inputs["power_budget"]["battery_initial_wh"],
        "solar_wh": energy["solar_j"] / J_PER_WH if energy else None,
        "load_wh": energy["consumed_j"] / J_PER_WH if energy else None,
        "eps_loss_wh": energy["battery_conversion_loss_j"] / J_PER_WH if energy else None,
        "spill_wh": energy["capacity_spill_j"] / J_PER_WH if energy else None,
        "unmet_wh": energy["unmet_net_load_j"] / J_PER_WH if energy else None,
        "battery_initial_wh": energy["initial_j"] / J_PER_WH if energy else None,
        "battery_min_wh": energy.get("minimum_wh"),
        "battery_final_wh": energy["final_j"] / J_PER_WH if energy else None,
        "energy_error_j": energy.get("max_step_residual_j"),
        "incomplete_operations": sum(op["status"] != "completed" for op in ops) if execution.get("physical_status") == "executed" else None,
        "deviations": dict(Counter(op["reason"] for op in ops if op["status"] != "completed")),
        "physical_checks_passed": execution.get("physical_checks_passed"),
        "resource_violations": {name: resources[name] for name in
                                ("memory_capacity", "power_capacity", "reserve_threshold") if name in resources},
        "memory_gate_ticks": resources.get("memory_gate_ticks"),
        "reserve_block_control_samples": resources.get("reserve_block_control_samples"),
        "below_reserve_s": execution.get("reserve_audit", {}).get("time_below_reserve_s"),
        **wheels, "independent_run": execution.get("independent_run"),
        "data_path": path.relative_to(root).as_posix() if execution.get("physical_status") == "executed" else None,
    }


def pairs(rows):
    base = {(row["scenario"], row["method"]): row for row in rows if row["budget_s"] == 60}
    for scenario in sorted({key[0] for key in base}):
        for first, second in itertools.combinations(METHODS, 2):
            left, right = base[scenario, first], base[scenario, second]
            row = {"scenario": scenario, "first": first, "second": second}
            for name in ("independent_plan_score", "actual_n", "actual_value", "delivered_mb", "decision_s"):
                old, new = left[name], right[name]
                row[name] = new - old if old is not None and new is not None else None
            yield row


def effects(rows):
    scores = {(r["scenario"], r["method"]): r for r in rows if r["budget_s"] == 60}
    result = []
    for method in METHODS:
        by_seed = {}
        for seed in ("A", "B"):
            control, treated = (scores[f"E02-{seed}{size}", method]["actual_value"] for size in (60, 90))
            by_seed[seed] = treated - control if control is not None and treated is not None else None
        values = [value for value in by_seed.values() if value is not None]
        result.append({"method": method, "paired_count": len(values), "value_deltas": values,
                       "by_seed": by_seed,
                       "median": statistics.median(values) if values else None,
                       "range": [min(values), max(values)] if values else None})
    return result


def csv_output(destination, rows):
    if not rows:
        return
    with destination.open("w", newline="", encoding="utf-8-sig") as stream:
        fields = list(dict.fromkeys(key for row in rows for key in row))
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def save(fig, target):
    fig.savefig(target, dpi=185, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def matrix(rows, out):
    cases = [item["id"] for item in read(DESIGN)["scenarios"]]
    metrics = [("actual_n", "Выполненные наблюдения, ед."), ("actual_value", "Реализованная ценность, баллы"),
               ("independent_plan_score", "Целевая функция плана, усл. ед."),
               ("delivered_mb", "Передано, МБ"), ("decision_s", "Расчёт расписания, с")]
    for name, title in metrics:
        fig, ax = plt.subplots(figsize=(11, 3.65), layout="constrained")
        for i, method in enumerate(METHODS):
            table = {row["scenario"]: row.get(name) for row in rows
                     if row["method"] == method and row["budget_s"] == 60}
            y = [float("nan") if table.get(case) is None else table[case] for case in cases]
            ax.scatter(np.arange(len(cases)) + (i - 2) * 0.125, y, color=COLORS[method], label=LABELS[method],
                       marker=("o", "s", "^", "D", "P")[i], s=25)
        ax.set_xticks(range(len(cases)), cases, rotation=35, ha="right")
        ax.set(xlabel="Сценарий", ylabel=title)
        ax.grid(axis="y", alpha=.28)
        ax.legend(ncols=5, frameon=False, loc="upper center", bbox_to_anchor=(.5, 1.18))
        if name == "decision_s":
            ax.set_yscale("log")
            ax.axhline(60, color="#666666", lw=.85, linestyle="--")
        save(fig, out / f"{name}.png")


def budget_plot(rows, out):
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.5), layout="constrained")
    for method in METHODS:
        sample = sorted((row for row in rows if row["method"] == method and row["scenario"] == "E01-12"),
                        key=lambda row: row["budget_s"])
        for axis, key, title in zip(axes, ("independent_plan_score", "actual_value"),
                                    ("Целевая функция плана, усл. ед.", "Выполненная ценность, баллы"), strict=True):
            axis.plot([row["budget_s"] for row in sample], [row[key] for row in sample],
                      marker="o", color=COLORS[method], label=LABELS[method])
            axis.set(xlabel="Лимит, с", ylabel=title)
            axis.set_xticks([20, 60, 180])
            axis.grid(alpha=.25)
    axes[0].legend(frameon=False, fontsize=8)
    save(fig, out / "compute_budget.png")


def resources_plot(rows, out):
    fig, axes = plt.subplots(1, 3, figsize=(11, 3.85), layout="constrained")
    selections = (
        (("E04-64", "E04-128", "E01-12"), ("64", "128", "192"), "Квота памяти, МБ", "max_memory_mb",
         "Пик заполнения, МБ"),
        (("E05-05", "E05-10", "E01-12"), ("0,5", "1", "4"), "Скорость, Мбит/с", "delivered_mb",
         "Передано, МБ"),
        (("E06-06", "E06-12", "E01-12"), ("0,6", "1,2", "50,13"), "Бюджет операций, Вт·ч", "actual_value",
         "Реализованная ценность, баллы"),
    )
    base = {(row["scenario"], row["method"]): row for row in rows if row["budget_s"] == 60}
    for axis, (cases, levels, xlabel, metric, ylabel) in zip(axes, selections, strict=True):
        for method in METHODS:
            axis.plot(levels, [base[case, method].get(metric) for case in cases],
                      marker="o", color=COLORS[method], label=LABELS[method], alpha=.82)
        axis.set(xlabel=xlabel, ylabel=ylabel)
        axis.grid(alpha=.25)
    axes[0].legend(frameon=False, fontsize=7)
    save(fig, out / "resources.png")


def physical_figures(root, rows, out):
    nominal = [r for r in rows if r["scenario"] == "E01-12" and r["budget_s"] == 60
               and r["physical_status"] == "executed"]
    if not nominal:
        return
    fig, axes = plt.subplots(2, 1, figsize=(10, 6), sharex=True, layout="constrained")
    for row in nominal:
        path = root / row["data_path"]
        telemetry = np.genfromtxt(path / "mission03_states.csv", delimiter=",", names=True,
                                  usecols=("time_s", "stored_bits", "battery_wh"))
        seconds = telemetry["time_s"] / 3600
        method = row["method"]
        axes[0].plot(seconds, telemetry["stored_bits"] / BITS_PER_MB, label=LABELS[method],
                     color=COLORS[method], lw=1.1)
        axes[1].plot(seconds, telemetry["battery_wh"], color=COLORS[method], lw=1.1)
    axes[0].set_ylabel("Данные в памяти, МБ")
    axes[0].axhline(192, linestyle="--", color="#647080", lw=.9)
    axes[0].legend(frameon=False, ncols=5, loc="upper center", bbox_to_anchor=(.5, 1.16))
    axes[1].set(xlabel="Время от эпохи, ч", ylabel="Заряд, Вт·ч")
    for axis in axes:
        axis.grid(alpha=.25)
    save(fig, out / "time_resources.png")

    fig, ax = plt.subplots(figsize=(9, 3.4), layout="constrained")
    terms = [("solar_wh", "Генерация", "#39798b"), ("load_wh", "Нагрузки", "#6e64a1"),
             ("eps_loss_wh", "Потери цикла", "#497767"), ("spill_wh", "Сброс при заряде", "#974a6b")]
    x = np.arange(len(nominal))
    for i, (metric, label, color) in enumerate(terms):
        ax.bar(x + (i - 1.5) * .19, [row[metric] for row in nominal], width=.17, color=color, label=label)
    ax.set_xticks(x, [LABELS[row["method"]] for row in nominal])
    ax.set_ylabel("Энергия, Вт·ч")
    ax.grid(axis="y", alpha=.24)
    ax.legend(ncols=4, frameon=False)
    save(fig, out / "energy.png")

    representative = next((r for r in nominal if r["method"] == "mbh_reduced"), nominal[0])
    operations = read(root / representative["scenario"] / "60" / representative["method"] / "physical_metrics.json")["operations"]
    fig, ax = plt.subplots(figsize=(10.2, 3.2), layout="constrained")
    for operation in operations:
        level = 2 if operation["kind"] == "observation" else 0
        color = "#634e92" if level else "#26766c"
        for index, key in enumerate(("planned", "actual")):
            start, end = operation[f"{key}_start_s"], operation[f"{key}_end_s"]
            if start is None:
                continue
            if level:
                ax.scatter(start / 3600, level + 1-index, color=color, s=12)
            else:
                ax.plot([start / 3600, end / 3600], [1-index] * 2, color=color, lw=4)
    ax.set_yticks(range(4), ["Связь · факт", "Связь · план", "Съёмка · факт", "Съёмка · план"])
    ax.set(xlabel="Время от эпохи, ч", title=f"E01-12 · {LABELS[representative['method']]}", xlim=(0, 12))
    ax.grid(axis="x", alpha=.24)
    save(fig, out / "timeline.png")

    path = root / representative["data_path"]
    ground = np.genfromtxt(path / "mission03_groundtrack.csv", delimiter=",", names=True,
                           usecols=("t_s", "lat_deg", "lon_deg"))
    fig, ax = plt.subplots(figsize=(9, 4), layout="constrained")
    points = ax.scatter(ground["lon_deg"][::20], ground["lat_deg"][::20],
                        c=ground["t_s"][::20] / 3600, s=4, cmap="Blues", vmin=-4, vmax=12)
    ax.plot(37.46527778, 56.43194444, "D", color="#8f4567", markersize=5, label="Модель станции")
    ax.set(xlabel="Долгота, град", ylabel="Широта, град", xlim=(-180, 180), ylim=(-90, 90))
    ax.legend(frameon=False)
    ax.grid(alpha=.2)
    fig.colorbar(points, ax=ax, label="Время от эпохи, ч")
    save(fig, out / "groundtrack.png")

    if operations:
        selected = next((op for op in operations if op["kind"] == "observation" and op["actual_end_s"]), None)
        if selected:
            columns = ("time_s", *(f"sigma_BR_{i}" for i in range(1, 4)))
            trace = np.genfromtxt(path / "adcs_trace.csv", delimiter=",", names=True, usecols=columns)
            capture = selected["actual_end_s"]
            mask = (trace["time_s"] >= capture - 65) & (trace["time_s"] <= capture + 5)
            angles = np.degrees(4 * np.arctan(np.linalg.norm(np.stack([trace[key][mask] for key in columns[1:]]), axis=0)))
            fig, ax = plt.subplots(figsize=(8, 3.2), layout="constrained")
            ax.semilogy(trace["time_s"][mask] - capture, np.maximum(angles, 1e-5), color="#3a6797")
            ax.axhline(1, color="#97516c", linestyle="--", label="Порог наведения, 1°")
            ax.axvline(0, color="#34796b", linestyle=":", label="Окончание экспозиции")
            ax.set(xlabel="Время относительно экспозиции, с", ylabel="Ошибка ориентации, град")
            ax.grid(alpha=.23)
            ax.legend(frameon=False)
            save(fig, out / "orientation.png")


def flow(out, name, size, nodes, links):
    fig, axis = plt.subplots(figsize=size, layout="constrained")
    axis.set(xlim=(0, 1), ylim=(0, 1))
    axis.set_axis_off()
    boxes = {}
    for key, x, y, label in nodes:
        boxes[key] = axis.text(x, y, label, fontsize=11, ha="center", va="center", zorder=3,
                               bbox={"boxstyle": "round,pad=0.55", "facecolor": "#f0f4fa",
                                     "edgecolor": "#526983", "linewidth": 1.15})
    for lhs, rhs, label, curve in links:
        start, stop = boxes[lhs], boxes[rhs]
        axis.annotate("", stop.get_position(), start.get_position(), zorder=2,
                      arrowprops={"arrowstyle": "->", "color": "#265c60", "linewidth": 1.45,
                                  "patchA": start.get_bbox_patch(), "patchB": stop.get_bbox_patch(),
                                  "connectionstyle": f"arc3,rad={curve}"})
        if label:
            x = (start.get_position()[0] + stop.get_position()[0]) / 2
            y = (start.get_position()[1] + stop.get_position()[1]) / 2
            axis.text(x+.014, y, label, color="#35485d", fontsize=9, ha="left", va="center",
                      bbox={"facecolor": "white", "pad": 1, "edgecolor": "none"})
    save(fig, out / name)


def diagrams(out):
    flow(out, "physical_model.png", (9, 3.5), [
        ("orbit", .22, .82, "Орбита F\nположение, скорость, освещение"),
        ("adcs", .74, .82, "Ориентация\nнаведение и 3 маховика"),
        ("imager", .23, .46, "Камера\nточечная экспозиция"),
        ("eps", .75, .46, "Электропитание\nсолнечные панели и батарея"),
        ("memory", .23, .14, "Бортовой буфер"),
        ("radio", .75, .14, "Радиолиния\nвидимость и пакеты"),
    ], [("orbit", "adcs", "", 0), ("orbit", "imager", "", 0), ("adcs", "imager", "", 0),
        ("adcs", "eps", "", 0), ("eps", "imager", "разрешение", 0), ("eps", "radio", "", 0),
        ("imager", "memory", "", 0), ("memory", "radio", "данные", 0)])
    flow(out, "integration.png", (9, 3.55), [
        ("orbit", .2, .82, "Эталон Basilisk"),
        ("windows", .2, .48, "Каталог и окна\nна такте 1 с"),
        ("plan", .50, .48, "Пять планировщиков"),
        ("check", .80, .48, "Независимая\nпроверка"),
        ("program", .80, .14, "Программа\nисполнения"),
        ("bsk", .50, .14, "Basilisk\nисполнение"),
        ("metrics", .20, .14, "План и факт\nбалансы и метрики"),
    ], [("orbit", "windows", "", 0), ("windows", "plan", "", 0), ("plan", "check", "", 0),
        ("check", "program", "", 0), ("program", "bsk", "", 0), ("bsk", "metrics", "", 0)])
    for tag, term in [("fifo", "Переходы по постоянным\nрезервам и крену"),
                      ("fifo_star", "Переходы с учётом\nаффинного тангажа")]:
        flow(out, f"{tag}_flow.png", (8, 3.8), [
            ("link", .25, .82, "Отбор окон связи\nвспомогательной MILP"),
            ("order", .25, .52, "Хронологическая очередь"),
            ("start", .25, .20, term),
            ("check", .70, .20, "Окно, память, энергия\nи единственность заявки"),
            ("add", .70, .52, "Включить допустимую операцию\nили перейти к следующей"),
            ("end", .70, .82, "Проверенное расписание"),
        ], [("link", "order", "", 0), ("order", "start", "", 0), ("start", "check", "", 0),
            ("check", "add", "", 0), ("add", "start", "очередь", -.22), ("add", "end", "конец", 0)])
    flow(out, "mbh_flow.png", (8, 3.8), [
        ("graph", .25, .82, "Временные блоки\nи сокращённый граф"),
        ("init", .25, .52, "Начальная сеть\nи текущий допустимый план"),
        ("neighbors", .25, .20, "Освободить дуги\nвыбранной окрестности"),
        ("solve", .72, .20, "Решить подзадачу\nулучшенной MILP"),
        ("check", .72, .52, "Проверить и сохранить\nстрогое улучшение"),
        ("end", .72, .82, "Возвратить сохранённый план"),
    ], [("graph", "init", "", 0), ("init", "neighbors", "", 0), ("neighbors", "solve", "", 0),
        ("solve", "check", "", 0), ("check", "neighbors", "поиск", -.23), ("check", "end", "лимит", 0)])


def generate(root, out):
    check_frozen(root)
    out.mkdir(parents=True, exist_ok=True)
    figures = out / "figures"
    figures.mkdir(exist_ok=True)
    design = read(DESIGN)
    rows = []
    for spec in design["scenarios"]:
        budgets = [design["main_budget_s"]]
        if spec["id"] == "E01-12":
            budgets.extend(design["budget_probe_s"])
        for seconds, method in itertools.product(budgets, METHODS):
            rows.append(summarize(root, root / spec["id"], spec, seconds, method))
    csv_output(out / "comparison.csv", rows)
    csv_output(out / "paired_comparison.csv", list(pairs(rows)))
    write(out / "comparison.json", rows)
    write(out / "density_effects.json", effects(rows))
    matrix(rows, figures)
    budget_plot(rows, figures)
    resources_plot(rows, figures)
    physical_figures(root, rows, figures)
    diagrams(figures)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    generate(args.root.resolve(), args.out.resolve())


if __name__ == "__main__":
    main()
