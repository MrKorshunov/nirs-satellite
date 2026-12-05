"""Replay archived schedules and build the Stage 01 comparison and report."""

import argparse
import csv
import json
from math import isclose, isfinite, nan
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages

from .benchmark import DATA, load_profile, load_resources, load_scenario
from .graph import build_graph, encode_sequence
from .report import Report, _plain
from .run import _read_references, _write_json, verify_inputs
from .validate import EPS, Activity, validate, validate_path


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def replay(series, setup_file, output):
    source = verify_inputs(DATA.parent)
    profile = load_profile(setup_file)
    resources = load_resources()
    published = {"fifo": _read_references("table3_journal.csv"),
                 "agile": _read_references("table4_journal.csv")}
    cases = {path.stem: load_scenario(path, resources) for path in DATA.glob("*.inst")}
    rows = []
    seen = set()
    graphs = {}

    def graph_for(scenario, mode, agile):
        key = scenario.name, mode, agile
        if key not in graphs:
            graphs[key] = build_graph(scenario, resources, profile.setup, mode, agile)
        return graphs[key]

    output.mkdir(parents=True, exist_ok=True)
    with ZipFile(output / "schedules.zip", "w", compression=ZIP_DEFLATED) as archive:
        for label, root in series:
            summary_file = root / "summary.csv"
            summaries = [summary_file] if summary_file.is_file() else sorted(root.rglob("summary.csv"))
            if not summaries:
                raise ValueError(f"{label}: no completed summaries in {root}")
            for summary in summaries:
                manifest = _read_json(summary.with_name("run_manifest.json"))
                if manifest["benchmark_commit"] != source["commit"] or manifest["setup_profile"] != {
                    "name": profile.name, "provenance": profile.provenance, "setup": vars(profile.setup),
                }:
                    raise ValueError(f"{label}: different inputs or profile")
                prefix = Path(label) / summary.parent.relative_to(root)
                for path in summary.parent.iterdir():
                    if path.is_file() and path.suffix in {".csv", ".json", ".jsonl"}:
                        archive.write(path, (prefix / path.name).as_posix())
                with summary.open(encoding="utf-8-sig", newline="") as stream:
                    for row in csv.DictReader(stream):
                        name, method = row["instance"], row["method"]
                        key = label, name, method
                        if key in seen:
                            raise ValueError(f"duplicate result {key}")
                        seen.add(key)
                        filename = f"{name}__{method}.json"
                        path = summary.with_name(filename)
                        if not path.exists():
                            path = summary.parent / "schedules" / filename
                            archive.write(path, (prefix / "schedules" / filename).as_posix())
                        document = _read_json(path)
                        if any(row[k] != ("" if v is None else str(v))
                               for k, v in document["summary"].items() if k in row):
                            raise ValueError(f"CSV and schedule disagree: {key}")
                        activities = document["schedule"]
                        agile = row["agile"] == "True"
                        scenario = cases[name]
                        issues, original = (), ()
                        full_route = grouped_route = None
                        if activities is not None:
                            plan = tuple(Activity(**item) for item in activities)
                            check = validate(scenario, resources, profile.setup, plan,
                                             formulation=row["formulation"], agile=agile,
                                             claimed_objective=document["summary"]["candidate_objective"])
                            issues = check.violations
                            original = validate(scenario, resources, profile.setup, plan,
                                                formulation="original", agile=agile).violations
                            if row["graph"]:
                                graph = graph_for(scenario, row["graph"], agile)
                                issues += validate_path(tuple(document["graph_path"]), plan, sink=graph.sink,
                                                        arcs=graph.arcs,
                                                        real_tasks={task.id for task in scenario.tasks})
                            if len(issues) != int(row["violations"]) or len(original) != int(
                                row["original_formulation_violations"],
                            ):
                                raise ValueError(f"replay disagrees with exported violations: {key}")
                            if not issues and not isclose(float(row["objective"]), check.objective,
                                                          rel_tol=0, abs_tol=EPS):
                                raise ValueError(f"replay disagrees with exported objective: {key}")
                            if not issues:
                                route = tuple(operation.task for operation in plan)
                                real_tasks = {task.id for task in scenario.tasks}
                                routes = []
                                for mode in ("full", "reduced"):
                                    graph = graph_for(scenario, mode, agile)
                                    try:
                                        encoded = encode_sequence(graph, route)
                                    except ValueError:
                                        routes.append(False)
                                    else:
                                        routes.append(not validate_path(encoded, plan, sink=graph.sink,
                                                                        arcs=graph.arcs, real_tasks=real_tasks))
                                full_route, grouped_route = routes
                        if (activities is None or issues) and row["objective"]:
                            raise ValueError(f"unverified schedule included as an objective: {key}")
                        reference = published["agile" if agile else "fifo"][name]
                        series_budget = (
                            manifest["mbh_seconds"] if method.startswith("mbh_") else
                            manifest["fifo_candidate_seconds"] if method.startswith("fifo") else
                            manifest["milp_seconds"]
                        )
                        if policy := manifest.get("timing_policy"):
                            accepted = float(row["accepted_s"]) if row["accepted_s"] else None
                            if row["objective"] and (accepted is None or not 0 <= accepted < series_budget):
                                raise ValueError(f"guarded result has no timely validation: {key}")
                            if any(call["finished_s"] is not None
                                   and not call["start_s"] <= call["finished_s"] < call["deadline_s"]
                                   for call in document["native_calls"]):
                                raise ValueError(f"guarded result includes late solver output: {key}")
                            overrun = float(row["seconds"]) > series_budget + policy["technical_tolerance_s"]
                            if overrun != (row["budget_overrun"] == "True"):
                                raise ValueError(f"guarded timing classification differs: {key}")
                        else:
                            overrun = float(row["solver_seconds"]) > series_budget + max(2, .02 * series_budget)
                            overrun |= any(
                                step["solve_s"] > step["budget_s"] + max(2, .02 * step["budget_s"])
                                for step in document["mbh"]
                            )
                        trace = document["mbh"]
                        cpu_seconds = sum(step["process_cpu_s"] for step in trace) if trace and all(
                            "process_cpu_s" in step for step in trace
                        ) else None
                        rows.append({
                            "series": label, **row, "budget_s": series_budget, "budget_overrun": overrun,
                            "lower_bound": row["objective"], "replayed": activities is not None,
                            "validation": "missing" if activities is None else "rejected" if issues else "accepted",
                            "violation_details": " | ".join(issues),
                            "mbh_steps": len(trace), "mbh_cpu_seconds": cpu_seconds,
                            "full_route_replay": full_route, "grouped_route_replay": grouped_route,
                            "article_mip_gap_percent": reference.get("iaeo_mip_gap_percent", ""),
                        })
    columns = list(dict.fromkeys(key for row in rows for key in row))
    with (output / "comparison.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    _write_json(output / "verification.json", {
        "benchmark_commit": source["commit"],
        "records": len(rows),
        "series": {label: {
            "records": sum(row["series"] == label for row in rows),
            **{status: sum(row["series"] == label and row["validation"] == status for row in rows)
               for status in ("accepted", "rejected", "missing")},
            "budget_overruns": sum(row["series"] == label and row["budget_overrun"] for row in rows),
            "accepted_full_route": sum(row["series"] == label and row["full_route_replay"] is True
                                       for row in rows),
            "accepted_grouped_route": sum(row["series"] == label and row["grouped_route_replay"] is True
                                          for row in rows),
        } for label, _ in series},
    })
    return rows


def publish_tables(rows, output):
    instances = sorted({row["instance"] for row in rows})
    indexed = {(row["series"], row["instance"], row["method"]): row for row in rows}
    journal = _read_references("table4_journal.csv")
    methods = ["fifo", "fifo_star", "original_full", "improved_full", "improved_reduced"]
    mbh_keys = [("base18", "18 с"), ("mbh60", "60 с"), ("mbh120", "120 с"), ("mbh600", "600 с"),
                ("mbh3600_interrupted", "3600 с¹"), ("mbh3600_repeat", "3600 с")]

    def value(series, name, method):
        row = indexed.get((series, name, method))
        return "—" if row is None or not row["objective"] else f'{float(row["objective"]):.1f}'.removesuffix(".0")

    tables = [
        (["Экземпляр", "FIFO", "FIFO*", "Исх. полный", "Улучш. полный", "Улучш. сокр.", "Статья MILP"],
         [[name, *(value("milp120", name, method) for method in methods), journal[name]["iaeo_mip"]]
          for name in instances]),
        (["Экземпляр", "Статья MBH", *(label for _, label in mbh_keys)],
         [[name, journal[name]["mbh"], *(value(series, name, "mbh_reduced") for series, _ in mbh_keys)]
          for name in instances]),
    ]
    hour = all(("mbh3600_repeat", name, "mbh_reduced") in indexed for name in instances)
    bound_series, bound_budget = ("mbh3600_repeat", 3600) if hour else ("mbh600", 600)
    for metric, file, title in (
        ("delta_percent", "mbh-deviation.png", "Отклонение MBH от оценки статьи, %"),
        ("upper_bound", "mbh-bounds.png", f"Границы MBH при бюджете {bound_budget} с"),
    ):
        figure, axis = plt.subplots(figsize=(10, 4))
        if metric == "delta_percent":
            for series, label in mbh_keys:
                if series in {"mbh120", "mbh3600_interrupted"}:
                    continue
                values = [
                    float(row[metric]) if (row := indexed.get((series, name, "mbh_reduced")))
                    and row[metric] and not row["budget_overrun"] else nan for name in instances
                ]
                if any(isfinite(value) for value in values):
                    axis.plot(instances, values, "o-", label=label)
            axis.axhline(0, color="#565e68", linestyle="--", linewidth=1)
        else:
            for field, label, style in (
                ("lower_bound", "Нижняя: допустимый план", "o"), ("upper_bound", "Верхняя: HiGHS", "s"),
            ):
                axis.plot(instances, [float(indexed[bound_series, name, "mbh_reduced"][field])
                                      for name in instances], style, label=label)
        axis.set_title(title, loc="left")
        axis.tick_params(axis="x", labelrotation=25)
        axis.grid(axis="y", alpha=.2)
        axis.legend(frameon=False)
        figure.tight_layout()
        figure.savefig(output / file, dpi=185)
        plt.close(figure)
    return tables


def report(output, notes, tables, timing_figure=None):
    with PdfPages(output / "rocha-stage01-audit.pdf", metadata={"Title": "НИРС. Проверка этапа 01"}) as pdf:
        doc = Report(pdf, "Научно-технический отчёт")
        for block in notes.read_text(encoding="utf-8").strip().split("\n\n"):
            if block.startswith("#"):
                doc.heading(_plain(block.lstrip("# ")), title=doc.page is not None and doc.y == .913)
            elif block.startswith("|"):
                cells = [list(map(lambda v: _plain(v.strip()), line.strip("|").split("|")))
                         for line in block.splitlines()]
                count = len(cells[0])
                widths = {2: [.19, .64], 3: [.15, .16, .52],
                          7: [.20, .17, .075, .095, .09, .07, .13]}.get(count, [.83 / count] * count)
                doc.table(cells[0], cells[2:], widths)
            else:
                doc.prose(_plain(block))
        doc.heading("Сводка расчётов на восьми исходных экземплярах")
        for headers, cells in tables:
            doc.table(headers, cells, [.19, *([.64 / (len(headers) - 1)] * (len(headers) - 1))])
        doc.ensure(.06)
        doc.prose("¹ Первая часовая серия с превышением лимита. Подробные результаты приведены в comparison.csv.",
                  small=True)
        doc.figure(output / "mbh-deviation.png", "Отклонение считается от опубликованного MBH для того же экземпляра.")
        doc.figure(output / "mbh-bounds.png", "Границы относятся к нашей улучшенной модели со сгруппированным графом.")
        if timing_figure is not None:
            doc.figure(timing_figure, "Время решения супервизора и бюджет контрольных попыток, без времени освобождения и экспорта.")
        doc.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--notes", required=True, type=Path)
    parser.add_argument("--series", required=True, nargs="+", metavar="NAME=PATH")
    args = parser.parse_args()
    series = [(name, Path(path)) for name, path in (item.split("=", 1) for item in args.series)]
    rows = replay(series, args.setup, args.output)
    report(args.output, args.notes, publish_tables(rows, args.output))


if __name__ == "__main__":
    main()
