"""Measure a fixed transition allowance on manual, solver-independent plans."""

import argparse
import csv
import hashlib
import math
from pathlib import Path

from .adapter import TRANSITION_POLICY
from .run import CATALOG, PHYSICAL, make_case, read, sha256, simulate, write


FIXTURE = Path(__file__).with_name("slew_control.json")


def point(name, coordinates, start, end):
    return {
        "id": name, "kind": "point", "lat_deg": coordinates[0], "lon_deg": coordinates[1],
        "altitude_m": 0, "minimum_elevation_deg": 10, "maximum_range_m": -1,
        "release_s": start, "deadline_s": end, "planned_start_s": start, "planned_end_s": end,
    }


def capture_errors(row):
    return tuple(math.hypot(*(float(row[f"{field}_{j}"]) for j in (1, 2, 3)))
                 for field in ("sigma_BR", "omega_BR_B_rad_s"))


def settle(rows, assigned, stop, mrp_limit, rate_limit, consecutive):
    """Return the end of the first qualifying sample sequence after target assignment."""
    streak = 0
    initial_error = None
    for row in rows:
        time = float(row["time_s"])
        if not assigned < time <= stop + 1e-8:
            continue
        attitude, rate = capture_errors(row)
        if initial_error is None:
            initial_error = math.degrees(4 * math.atan(attitude))
        streak = streak + 1 if attitude < mrp_limit and rate < rate_limit else 0
        if streak == consecutive:
            return {"settling_s": time - assigned, "initial_guidance_error_deg": initial_error,
                    "confirmation_time_s": time}
    raise AssertionError(f"Guidance did not settle on [{assigned}, {stop}]")


def run(output):
    fixture = read(FIXTURE)
    _, default_camera, config, _ = make_case(read(CATALOG), "S01")
    wheels = read(PHYSICAL["wheels"])
    output.mkdir(parents=True, exist_ok=False)
    controls = []
    for control in fixture["controls"]:
        name, coordinates, step = control["name"], control["second_target_lat_lon"], control["step_s"]
        case = output / name
        case.mkdir()
        camera = {**default_camera, "capture": {
            **default_camera["capture"], "assumed_exposure_duration_s": step,
        }}
        write(case / "camera_config.json", camera)
        write(case / "executor_config.json", config)
        write(case / "adcs_config.json", wheels)
        program = {
            "schema_version": 1, "epoch_utc": config["epoch_utc"], "interval_contract": "right_edge",
            "provenance": "SYNTHETIC manual Stage 02 attitude control", "execution_policy": "provided_order_only",
            "tasks": [point("CAL_FIRST", fixture["first_target_lat_lon"], *fixture["first_window_s"]),
                      point("CAL_SECOND", coordinates, *fixture["second_window_s"])],
            "downlink_windows": [],
        }
        write(case / "program.json", program)
        physical = case / "physical"
        simulate(case, f"stage02_slew_{name}", physical, fixture["horizon_s"], program=case / "program.json")
        trace = physical / "adcs_trace.csv"
        with trace.open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        events = read(physical / "mission03_events.json")
        report = read(physical / "mission03_summary.json")
        if not report["checks_passed"] or report["completed_tasks"] != 2:
            raise AssertionError(f"Invalid physical attitude calibration: {name}")
        assigned = next(e["t_s"] for e in events if e["event"] == "task_assigned" and e["task"] == "CAL_SECOND")
        first = settle(rows, 0., assigned, camera["capture"]["maximum_attitude_mrp_error"],
                       camera["capture"]["maximum_rate_error_rad_s"], fixture["consecutive_samples"])
        second = settle(rows, assigned, fixture["second_window_s"][0],
                        camera["capture"]["maximum_attitude_mrp_error"],
                        camera["capture"]["maximum_rate_error_rad_s"], fixture["consecutive_samples"])
        controls.append({
            **control, "first": first, "transition": second, "assigned_second_s": assigned,
            "physical_capture_times_s": [t["capture_times_s"] for t in report["tasks"]],
            "trace_sha256": sha256(trace), "program_sha256": sha256(case / "program.json"),
        })
    measured = max(max(row[k]["settling_s"] for k in ("first", "transition")) for row in controls)
    # Keep one full power/mission control period beyond the worst observed settling.
    # A two-tick grid makes the half reserve used on mixed arcs representable.
    grid = 2 * default_camera["capture"]["assumed_exposure_duration_s"]
    reserve = math.ceil((measured + config["control_step_s"] - 1e-8) / grid) * grid
    report = {
        "fixture_sha256": hashlib.sha256(FIXTURE.read_text(encoding="utf-8").encode("utf-8")).hexdigest(),
        "adcs_config_sha256": sha256(PHYSICAL["wheels"]),
        "camera_config_sha256": sha256(PHYSICAL["camera"]),
        "worst_settling_s": measured, "extra_control_period_s": config["control_step_s"],
        "rounding_grid_s": grid, "fixed_observation_reserve_s": reserve, "controls": controls,
    }
    write(output / "slew_control_result.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verify-policy", action="store_true")
    args = parser.parse_args()
    result = run(args.output.resolve())
    print(f"Maximum measured: {result['worst_settling_s']:.3f} s, "
          f"fixed reserve: {result['fixed_observation_reserve_s']:.0f} s")
    if args.verify_policy:
        policy = read(TRANSITION_POLICY)
        if (result["fixture_sha256"] != policy["control_fixture_sha256"]
                or result["fixed_observation_reserve_s"] > policy["observation_reserve_s"]):
            raise SystemExit("Synthetic attitude controls no longer substantiate the frozen reserve")


if __name__ == "__main__":
    main()
