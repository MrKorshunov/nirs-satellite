"""Build the Stage 02 plots and self-contained compact records from saved run evidence."""

from argparse import ArgumentParser
import csv
from hashlib import file_digest
import json
from pathlib import Path
import re

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
import numpy as np


METHODS = {"fifo_star": "FIFO*", "mbh_reduced": "MBH",
           "original_full": "Исходная MILP", "improved_full": "Улучшенная MILP"}
COLORS = ("#245890", "#9d3a75")
TEAL = "#16796d"
INK = "#263b52"
plt.rcParams.update({"font.family": "DejaVu Sans", "axes.spines.top": False,
                     "axes.spines.right": False, "axes.labelcolor": INK,
                     "text.color": INK, "axes.titleweight": "bold"})


def json_read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def json_write(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8", newline="\n")


def sha(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def series(path):
    return np.genfromtxt(path, delimiter=",", names=True)


def save(fig, path):
    fig.savefig(path, dpi=145, facecolor="white", bbox_inches="tight", pad_inches=.18)
    plt.close(fig)


def timeline(root, out):
    fig, axes = plt.subplots(2, 1, figsize=(10.5, 4), sharex=True, layout="constrained")
    fig.suptitle("Запланированные и физически выполненные операции", x=.02, ha="left", fontsize=15, weight="bold")
    for axis, method in zip(axes, tuple(METHODS)[:2]):
        metrics = json_read(root / method / "metrics.json")
        for op in metrics["operations"]:
            obs = op["kind"] == "observation"
            for row, start, end in [(1, op["planned_start_s"], op["planned_end_s"]),
                                    (0, op["actual_start_s"], op["actual_end_s"])]:
                if start is None:
                    continue
                if obs:
                    axis.scatter(end / 3600, row, marker="D", s=32, color=COLORS[0], zorder=3)
                else:
                    axis.plot([start / 3600, end / 3600], [row, row], color=TEAL,
                              lw=5, solid_capstyle="butt")
            if op["status"] == "missed":
                axis.scatter(op["planned_end_s"] / 3600, 0, marker="x", s=43, color="#a13b52", zorder=3)
        axis.set(xlim=(0, 6), ylim=(-.42, 1.4), yticks=[0, 1],
                 yticklabels=["Факт", "План"], title=METHODS[method])
        axis.grid(axis="x", alpha=.22)
    axes[-1].set_xlabel("Время от начала моделирования, ч")
    axes[-1].legend(handles=[
        Line2D([], [], marker="D", ls="", color=COLORS[0], label="Съёмка"),
        Line2D([], [], lw=4, color=TEAL, label="Связь"),
        Line2D([], [], marker="x", ls="", color="#a13b52", label="Пропуск")],
        loc="upper center", bbox_to_anchor=(.50, -.45), ncols=3, frameon=False)
    save(fig, out / "timeline.png")


def resources(root, out):
    fig, axes = plt.subplots(3, 1, figsize=(10.5, 7), sharex=True, layout="constrained")
    fig.suptitle("Память, заряд и объём данных", x=.02, ha="left", fontsize=15, weight="bold")
    for method, color in zip(tuple(METHODS)[:2], COLORS):
        data = root / method / "physical"
        power = series(data / "power_states.csv")
        with (data / "data_ledger.csv").open(newline="", encoding="utf-8") as src:
            rows = list(csv.DictReader(src))
        time = np.array([0.] + [float(row["time_s"]) for row in rows]) / 3600
        axes[0].step(time, np.array([0.] + [float(row["stored_bits"]) for row in rows]) / 1e6,
                     color=color, label=METHODS[method], where="post")
        axes[1].plot(power["time_s"] / 3600, power["battery_wh"], color=color, label=METHODS[method])
        for key, style, text in [("generated_bits", "-", "съёмка"), ("delivered_bits", "--", "связь")]:
            cumulative = np.cumsum([0.] + [float(row[key]) for row in rows]) / 1e6
            axes[2].step(time, cumulative, style, color=color, label=f"{METHODS[method]} · {text}", where="post")
    for axis, label in zip(axes, ["Память, Мбит", "Энергия, Вт·ч", "Накоплено, Мбит"]):
        axis.set(xlim=(0, 6), ylabel=label)
        axis.grid(alpha=.22)
        axis.legend(frameon=False, loc="upper left", ncols=2)
    axes[-1].set_xlabel("Время от начала моделирования, ч")
    save(fig, out / "resources.png")


def power_curves(root, out):
    fig, axes = plt.subplots(2, 1, figsize=(10.5, 5), sharex=True, layout="constrained")
    fig.suptitle("Генерация и нагрузка по сообщениям Basilisk", x=.02, ha="left", fontsize=15, weight="bold")
    signals = [("panel_w", "+", TEAL, "Панель"), ("base_w", "-", "#646d78", "Бортовой фон"),
               ("imager_w", "-", COLORS[0], "Камера"), ("transmitter_w", "-", COLORS[1], "Радио")]
    for axis, method in zip(axes, tuple(METHODS)[:2]):
        p = series(root / method / "physical" / "power_states.csv")
        for key, sign, color, label in signals:
            axis.plot(p["time_s"] / 3600, p[key] if sign == "+" else -p[key], color=color, label=label, lw=1.1)
        axis.set(xlim=(0, 6), ylabel="Мощность, Вт", title=METHODS[method])
        axis.grid(alpha=.22)
    axes[0].legend(ncols=4, loc="upper right", frameon=False)
    axes[-1].set_xlabel("Время от начала моделирования, ч")
    save(fig, out / "power.png")


def redact_log(path):
    clean = []
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = re.sub(r"\x1b\[[0-9;]*m", "", line)
        prefix = "MISSION03 PHYSICAL: "
        if line.startswith(prefix):
            status = json.loads(line[len(prefix):])
            if status["vizard"]:
                status["vizard"] = Path(status["vizard"].replace(chr(92), "/")).name
            line = prefix + json.dumps(status, ensure_ascii=False)
        elif "VizInterface: Writing data to " in line:
            label, _, filename = line.partition("Writing data to ")
            line = label + "Writing data to " + Path(filename.replace(chr(92), "/")).name
        clean.append(line)
    return "\n".join(clean) + "\n"


def compact(root, out):
    rows = []
    output = out / "evidence"
    output.mkdir(exist_ok=True)
    for name in (f"S{i:02}" for i in range(1, 8)):
        case = root / name
        manifest = json_read(case / "run_manifest.json")
        methods = {}
        for method in manifest["methods"]:
            job = case / method
            data = {field: json_read(job / (field + ".json"))
                    for field in ("schedule", "validation", "program", "conversion", "supervision", "metrics")}
            summary = json_read(job / "physical" / "mission03_summary.json")
            summary["vizard_file"] = Path(summary["vizard_file"].replace(chr(92), "/")).name if summary["vizard_file"] else None
            summary.pop("sources_sha256", None)
            data["physical_summary"] = summary
            model = json_read(job / "physical" / "ballistics_summary.json")
            model["eop"].pop("path", None)
            data["ballistics"] = model
            data["execution_log"] = redact_log(job / "physical.log")
            data["events"] = json_read(job / "physical" / "mission03_events.json")
            methods[method] = data
            metrics = data["metrics"]
            info, energy = metrics["information"], metrics["energy"]
            rows.append(dict(
                case=name, method=method, planned=metrics["mathematical_observations"],
                actual=metrics["observations_executed"], value=metrics["value_executed"],
                planned_download_mbit=metrics["mathematical_delivered_mbit"],
                delivered_bits=info["delivered_bits"], generated_bits=info["generated_bits"],
                stored_final_bits=info["final_bits"], battery_minimum_wh=energy["minimum_wh"],
                energy_consumed_j=energy["consumed_j"], energy_residual_j=energy["max_step_residual_j"],
                budget_s=data["supervision"]["budget_s"], planning_s=metrics["planning_s"],
                physics_s=metrics["physical_process_s"], execution=metrics["status"],
                checked=metrics["physical_checks_passed"], source_tree=manifest["source"]["tree"],
            ))
        inputs = {field: json_read(case / (field + ".json"))
                  for field in ("case", "camera_config", "executor_config", "adcs_config", "sites", "planner_inputs")}
        json_write(output / f"{name}.json", {"manifest": manifest, "inputs": inputs, "results": methods})
    with (out / "run_table.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("controls", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    compact(args.controls, args.output)
    timeline(args.controls / "S07", args.output)
    resources(args.controls / "S07", args.output)
    power_curves(args.controls / "S07", args.output)


if __name__ == "__main__":
    main()
