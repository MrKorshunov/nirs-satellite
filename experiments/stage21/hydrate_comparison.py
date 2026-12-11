"""Assemble the Stage 2.1 publication from verified artifacts in the two experiment runs."""
import csv
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from zipfile import ZipFile

from .collect_comparison import artifact_list, collect, read_api, request
from .comparison import study_cases
from .export_comparison import LABELS, SOURCE


REPO = "MrKorshunov/nirs-satellite"
API = f"https://api.github.com/repos/{REPO}/actions/runs"
PUBLIC = f"https://github.com/{REPO}/actions/runs"
MAIN = 48659965274
COLLECTOR = 48663744637
QUOTA = 48669822828
MAIN_SHA = "571f20182dfc436f657c55e273d36d746a1310ae"
QUOTA_SHA = "3f63206dc3c0e7b669e9713024a28c1b04bf912a"
NOMINAL_CERTIFICATE = SOURCE.parent / "nominal_objective_certificate.json"


def wait_until_success(run_ids, token, minutes=147):
    deadline = time.monotonic() + 60 * minutes
    pending = set(run_ids)
    while pending:
        for run in sorted(pending):
            state = read_api(f"{API}/{run}", token)
            if state["status"] == "completed":
                if state["conclusion"] != "success":
                    raise RuntimeError(f"Required run {run} concluded {state['conclusion']}")
                pending.remove(run)
                print(f"Verified the status of run {run}", flush=True)
        if not pending:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Required runs still executing: {sorted(pending)}")
        time.sleep(60)


def artifact(run, name, token):
    [item] = [r for r in artifact_list(f"{API}/{run}", token) if r["name"] == name and not r["expired"]]
    return item


def index_item(run, item):
    return {**{field: item[field] for field in ("name", "id", "digest", "size_in_bytes", "expires_at")},
            "run": run, "url": f"{PUBLIC}/{run}/artifacts/{item['id']}"}


def primary_results(item, token):
    with tempfile.TemporaryFile() as spool:
        digest = hashlib.sha256()
        with request(item["archive_download_url"], token) as response:
            while block := response.read(1024 * 1024):
                digest.update(block)
                spool.write(block)
        if f"sha256:{digest.hexdigest()}" != item["digest"] or spool.tell() != item["size_in_bytes"]:
            raise ValueError("Compact evidence ZIP checksum or size differs")
        with ZipFile(spool) as archive:
            status = json.loads(archive.read("status.json"))
            rows = json.loads(archive.read("attempts.json"))
    if (status["source_run"], status["source_sha"], status["source_conclusion"]) != (MAIN, MAIN_SHA, "success"):
        raise ValueError("Primary run identity differs")
    if len(rows) != 211 or status["attempts_observed"] != 211 or any(
            status[k] for k in ("missing", "unexpected", "divergent_cases", "duplicates", "errors")):
        raise ValueError(f"Incomplete primary evidence for run {MAIN}")
    return rows, status


def scale(value, factor):
    return value / factor if value is not None else None


def flatten(record, case, matched, run):
    m = record["metrics"]
    led = m.get("energy_ledger_j", {})
    wheel = m.get("wheel_limits", {})
    full_proof = m["full_problem_proven_optimal"] or (
        m["mathematical_status"] == "valid" and m["objective"] is not None
        and matched is not None and abs(m["objective"] - matched) <= 1e-5)
    results = {
        "scenario": case.key, "method": record["method"], "catalog_seed": case.seed,
        "catalog_size": case.size, "horizon_h": case.horizon // 3600,
        "memory_limit_mb": case.memory_mb or 4096, "rate_mbit_s": (case.rate_bps or 16_000_000)/1e6,
        "quota_wh": case.quota_wh, "available_targets": m.get("available_targets"),
        "available_value": m.get("available_value"), "optical_windows": m.get("optical_window_count"),
        "contact_windows": len(m["contact_windows_s"]) if "contact_windows_s" in m else None,
        "mathematical_status": m["mathematical_status"], "physical_status": m["physical_status"],
        "execution_status": m.get("plan_execution_status"), "plan_observations": m.get("observations"),
        "actual_observations": m.get("actual_observations"), "plan_value": m.get("observation_value"),
        "actual_value": m.get("actual_observation_value"), "plan_z": m.get("objective"), "actual_z": m.get("actual_objective"),
        "generated_mb": scale(m.get("generated_bits"), 8e6), "delivered_mb": scale(m.get("delivered_bits"), 8e6),
        "remaining_mb": scale(m.get("remaining_bits"), 8e6), "peak_memory_mb": scale(m.get("memory_max_bits"), 8e6),
        "delivered_products": m.get("delivered_products"), "partial_products": m.get("partial_products"),
        "undelivered_products": m.get("undelivered_products"), "delivered_value": m.get("delivered_value"),
        "native_solver_status": m["solver_result_status"], "worker_status": m["worker_status"],
        "worker_reason": m.get("worker_reason"), "native_full_optimum": m["full_problem_proven_optimal"],
        "full_optimum": full_proof, "shared_full_upper": matched, "certified_upper": m.get("certified_upper_bound"),
        "certified_bound_scope": m.get("certified_bound_scope"), "certified_absolute_gap": m.get("certified_absolute_gap"),
        "certified_relative_gap": m.get("certified_relative_gap"), "planning_s": m.get("planning_s"),
        "graph_build_s": m.get("graph_build_s"), "graph_nodes": m.get("graph_nodes"),
        "graph_arcs": m.get("graph_arcs"), "physical_process_s": m.get("physical_process_s"),
        "battery_initial_wh": scale(led.get("initial_j"), 3600), "battery_min_wh": m.get("minimum_battery_wh"),
        "battery_final_wh": m.get("battery_final_wh"), "solar_wh": scale(led.get("solar_j"), 3600),
        "bus_wh": scale(led.get("bus_j"), 3600), "imager_wh": scale(led.get("imager_j"), 3600),
        "radio_wh": scale(led.get("radio_j"), 3600), "losses_wh": scale(led.get("battery_conversion_loss_j"), 3600),
        "capacity_spill_wh": scale(led.get("capacity_spill_j"), 3600),
        "math_energy_remaining_wh": m.get("operations_energy_remaining_wh"),
        "information_residual_bits": m.get("information_residual_bits"), "energy_residual_j": m.get("energy_residual_j"),
        "wheel_speed_rpm": wheel.get("max_wheel_speed_rpm"), "wheel_torque_nm": wheel.get("max_wheel_torque_nm"),
        "deviation_reasons": ", ".join(m.get("deviation_reasons", [])),
        "resource_flags": json.dumps(m.get("resource_flags", {}), separators=(",", ":"), allow_nan=False),
        "input_sha256": m["shared_inputs_sha256"], "url": f"{PUBLIC}/{run}/artifacts/{record['artifact_id']}"
    }
    return results


def write_json(name, data):
    (SOURCE/name).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")


def main():
    token = os.environ["GH_TOKEN"]
    wait_until_success((COLLECTOR, QUOTA), token)
    compact = artifact(COLLECTOR, "stage21-compact-evidence", token)
    supplemental = artifact(QUOTA, "supplementary-case-quota-5-43200", token)
    baseline, primary_status = primary_results(compact, token)
    with tempfile.TemporaryDirectory() as work:
        extra = collect(supplemental, token, QUOTA_SHA, Path(work))
    if len(extra) != 5 or any(abs(x["energy_budget"]["operations_initial_wh"] - 5) >= 1e-10 for x in extra):
        raise ValueError("Expected five methods on the fixed 5 Wh scenario")

    cases = study_cases()
    expected = {(c.key, name) for c in cases.values() for name in c.methods}
    combined = {(r["case"], r["method"]): (r, run) for rows, run in ((baseline, MAIN), (extra, QUOTA)) for r in rows}
    if set(combined) != expected or len(combined) != len(baseline) + len(extra):
        raise ValueError("Missing or repeated scenario/method records")
    if len({r["mathematical_input_sha256"] for r in extra}) != 1:
        raise ValueError("Supplemental methods received differing inputs")
    certificates = json.loads(NOMINAL_CERTIFICATE.read_text(encoding="utf-8"))
    by_h = {c["horizon_s"]: c["upper_z"] for c in certificates if c["status"] == 0}
    bounds = {}
    for (case, _), (r, _) in combined.items():
        m = r["metrics"]
        bound = m.get("certified_upper_bound")
        k = case, r["mathematical_input_sha256"]
        if m["certified_bound_scope"] == "full" and bound is not None:
            bounds[k] = min(bounds.get(k, float("inf")), bound)

    audit = []
    flat = []
    for (key, name), (r, run) in combined.items():
        case = cases[key]
        bound = by_h[case.horizon] if case.family == "nominal" else bounds.get((key, r["mathematical_input_sha256"]))
        row = flatten(r, case, bound, run)
        if name != r["metrics"]["method"]:
            audit.append(f"Method differs in {key}/{name}")
        if bound is not None and row["plan_z"] is not None and row["plan_z"] > bound + 1e-5:
            audit.append(f"Objective above certified bound in {key}/{name}")
        if row["execution_status"] in ("complete", "deviations"):
            balance = r["metrics"]["generated_bits"] - r["metrics"]["delivered_bits"] - r["metrics"]["remaining_bits"]
            if balance != row["information_residual_bits"]:
                audit.append(f"Information balance differs in {key}/{name}")
        flat.append(row)
    flat.sort(key=lambda r: (r["horizon_h"], r["scenario"], cases[r["scenario"]].methods.index(r["method"])))
    SOURCE.mkdir(parents=True, exist_ok=True)
    with (SOURCE/"attempts.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=LABELS)
        writer.writeheader()
        writer.writerows({k: str(v).lower() if isinstance(v, bool) else v for k,v in row.items()} for row in flat)
    files = [index_item(MAIN, row) for row in primary_status["archives"]]
    files.extend([index_item(COLLECTOR, compact), index_item(QUOTA, supplemental)])
    write_json("archive-index.json", {"archives": files})
    counts = {"observations": sum(r["scenario"].startswith("civil-") for r in flat),
              "energy": sum(r["scenario"].startswith(("quota-", "energy-")) for r in flat),
              "physical": sum(r["execution_status"] in ("complete","deviations") for r in flat),
              "complete": sum(r["execution_status"] == "complete" for r in flat),
              "mathematical": sum(r["mathematical_status"] == "valid" for r in flat),
              "native_full_optimum": sum(r["native_full_optimum"] for r in flat),
              "full_optimum": sum(r["full_optimum"] for r in flat)}
    write_json("verification.json", {"attempts": len(flat), "runs": [MAIN,COLLECTOR,QUOTA],
                                     "verification_errors": audit, "counts": counts})
    (SOURCE/"RESULTS_RU.md").write_text(
        "# Итоговая экспериментальная ведомость НИРС 2.1\n\n"
        f"Верифицировано {len(flat)} записей. Допустимых математических решений {counts['mathematical']}. "
        f"Физических исполнений {counts['physical']}. Полных сертификатов Z {counts['full_optimum']}.\n\n"
        "[Номинальные сертификаты](https://github.com/MrKorshunov/nirs-satellite/blob/"
        "research/stage21-final-comparison/docs/research/stage21-final-comparison/NOMINAL_OPTIMUM_RU.md)\n",
        encoding="utf-8")


if __name__ == "__main__":
    main()
