"""Verify the documented control protocol against new full physical evidence."""

import argparse
from pathlib import Path

from .run import METHODS, PROFILE, read, sha256


def verify_case(root, case):
    directory = root / case
    manifest = read(directory / "run_manifest.json")
    inputs = read(directory / "planner_inputs.json")
    methods = METHODS if case == "S01" else METHODS[:2]
    assert set(manifest["methods"]) == set(methods), case
    assert inputs["setup"]["observation_offset"] == inputs["transition_policy"]["observation_reserve_s"] > 0
    assert inputs["power_budget"]["energy_constraint_provably_nonbinding"] == (case != "S04")
    for path, digest in manifest["files_sha256"].items():
        assert sha256(directory / path) == digest, (case, path)
    for method in methods:
        job = directory / method
        data = read(job / "metrics.json")
        proof = read(job / "validation.json")
        assert not proof["violations"], (case, method, proof)
        assert data["force_model"] == PROFILE, (case, method)
        assert data["duration_s"] == (21600 if case == "S07" else 720), (case, method)
        assert data["information"]["unexplained_bits"] == 0, (case, method)
        assert data["information"]["max_partition_error_bits"] <= 1, (case, method)
        assert data["energy"]["balance_ok"], (case, method)
        assert data["energy"]["wheel_electrical_energy_j"] is None, (case, method)
        assert (job / "physical" / "adcs_trace.csv").is_file(), (case, method)
        assert read(job / "supervision.json")["shared_inputs_sha256"] == manifest["planner_inputs_sha256"], method
        checks = read(job / "physical" / "mission03_summary.json")["checks"]
        allowed_failures = {"battery_reserve_not_violated"} if case == "S04" else set()
        assert {k for k, passed in checks.items() if not passed} <= allowed_failures, (case, method, checks)
        count, delivered = data["observations_executed"], data["information"]["delivered_bits"]
        if case in {"S01", "S02", "S03"}:
            expected = 2 if case == "S02" else 1
            assert (proof["observations"], count, delivered) == (expected, expected, 8_000_000 * expected), (
                case, method, proof["observations"], count, delivered)
        if case in {"S04", "S05"}:
            assert (proof["observations"], count, delivered) == (0, 0, 0), (case, method, data)
            assert not data["operations"], (case, method)
        if case == "S04":
            audit = data["reserve_audit"]
            assert data["mathematical_status"] == "valid" and data["status"] == "complete", (case, method)
            assert not checks["battery_reserve_not_violated"] and not data["physical_checks_passed"], data
            assert data["physical_constraint_status"] == "violated" and audit["deficit_wh"] > 0, audit
            assert audit["mode_transitions"][0]["mode"] == "power_safe_mode", audit
            assert audit["mode_transitions"][0]["time_s"] < audit["first_sample_below_reserve_s"], audit
        if case == "S06":
            assert (proof["observations"], count, delivered) == (1, 0, 0), (case, method, data)
            assert any(op["reason"] == "physical_attitude_or_rate_gate" for op in data["operations"])
        if case == "S07":
            useful = [op for op in data["operations"] if op["actual_bits"] > 0]
            assert count >= 6 and sum(op["kind"] == "download" for op in useful) >= 2, (case, method, data)
            assert min(op["actual_start_s"] for op in useful) < 3600, (case, method)
            assert max(op["actual_end_s"] for op in useful) >= 18000, (case, method)
            assert data["memory_max_bits"] > 0 and data["energy"]["initial_j"] != data["energy"]["final_j"]
            assert all(op["status"] == "completed" or
                       op["reason"] not in (None, "capture_not_explained_by_recorded_gates")
                       for op in data["operations"])
        print(f"PASS {case} {method}: observations={count}, delivered_bits={delivered:.0f}")
    if case == "S04":
        probe = read(directory / "reserve_probe/diagnostic.json")
        assert probe["geometric_access_ticks"] > 0 and probe["energy_inhibit_ticks"] > 0, probe
        assert probe["capture_count"] == 0 and probe["power"]["imager_j"] == probe["power"]["radio_j"] == 0, probe
        assert probe["power"]["bus_j"] == 2880 and probe["power"]["solar_j"] == 0, probe
        assert not probe["reserve"]["reserve_check_passed"], probe


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--cases", nargs="+", default=[f"S{i:02}" for i in range(1, 8)])
    args = parser.parse_args()
    for case in args.cases:
        verify_case(args.root, case)


if __name__ == "__main__":
    main()
