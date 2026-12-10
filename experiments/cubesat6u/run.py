"""Run CubeSat 6U engineering controls on a shared fixed catalog and F orbit."""

import argparse
from dataclasses import asdict, replace
import json
import math
from pathlib import Path

import numpy as np

from experiments.stage02_integration.adapter import make_inputs
from experiments.stage02_integration.run import (
    METHODS as STAGE02_METHODS, execute_methods, sha256, simulate, source_state, write,
)
from .catalog import make_catalog, opportunity_table
from .catalog_selection import LEGACY_CATALOG, NOMINAL_CATALOG, load_catalog
from .profile import PROFILE, ROOT, configurations, mode_loads, read


CATALOG = NOMINAL_CATALOG
METHODS = (*STAGE02_METHODS, "fifo")
SOLAR_DERATING = 0.75
ORIENTATION_CONTINGENCY_WH = 6.


def budget(inputs, power, idle, *, accounting="existing"):
    """Time-prefix energy quota; explicit nominal policy for the new planner.

    Existing retains the frozen historical and candidate diagnostic calculation.
    Nominal is opt-in until the new planner's transition policy is verified.
    """
    if accounting not in ("existing", "nominal"):
        raise ValueError("Unknown operational energy accounting")
    if accounting == "nominal" and (inputs.step != 1 or power.get("preparation_accounting") is None):
        raise ValueError("Nominal accounting requires the candidate point-exposure profile")
    steps = np.diff(idle["time_s"])
    loads = mode_loads(power)
    eta = math.sqrt(power["cycle_efficiency"])
    solar = SOLAR_DERATING * idle["panel_w"][1:]
    net = solar - loads["standby"]
    balance = power["battery_initial_wh"]
    minimum = balance
    for watts, seconds in zip(net, steps, strict=True):
        balance = min(power["battery_capacity_wh"], balance + float(watts * seconds / 3600)
                      * (eta if watts >= 0 else 1/eta))
        minimum = min(minimum, balance)
    reserve = power["reserve_wh"] + power["reserve_guard_wh"]
    contingency = ORIENTATION_CONTINGENCY_WH
    obs_cost = (loads["orientation"] - loads["standby"] + loads["camera_increment"]) / (3600*eta)
    preparation = power.get("preparation_accounting")
    per_observation_preparation_wh = 0.
    if preparation is not None:
        contingency = 0.
        lead = preparation["prepoint_s"]
        tail = preparation["return_reserve_s"]
        # Bound additional bus load and lost reference generation; validate the
        # assumed time span using the independent physical telemetry.
        solar_loss = (0. if accounting == "nominal" else
                      preparation["solar_loss_bound_w"] * (lead + inputs.step + tail))
        per_observation_preparation_wh = ((loads["orientation"] - loads["standby"]) * lead
                                           + solar_loss) / (3600*eta)
        obs_cost += per_observation_preparation_wh / inputs.step
    available = max(0., minimum - reserve - contingency)
    tx_cost = loads["radio_increment"] / (3600*eta)
    upper = inputs.power_budget["eligible_observation_count"] * inputs.step * obs_cost + (
        inputs.power_budget["total_contact_duration_s"] * tx_cost)
    ledger = {**inputs.power_budget, "operations_initial_wh": available, "operations_budget_before_floor_wh":
              minimum - reserve - contingency,
              "nominal_solar_wh": float(np.dot(idle["panel_w"][1:], steps) / 3600),
              "derated_solar_wh": float(np.dot(solar, steps) / 3600), "solar_derating": SOLAR_DERATING,
              "orientation_contingency_wh": contingency,
              "per_observation_preparation_wh": per_observation_preparation_wh,
              "minimum_predicted_battery_before_operations_wh": minimum,
              "all_opportunities_load_upper_bound_wh": upper,
              "available_minus_upper_bound_wh": available-upper,
              "energy_constraint_provably_nonbinding": available >= upper,
              "solar_credit_w": 0., "solar_accounting": "included once in time-prefix budget"}
    if accounting == "nominal":
        ledger.update({"operation_energy_accounting": "nominal_fixed_mode_increment",
                       "physical_energy_upper_bound_claimed": False,
                       "physical_replay_required": True})
    resources = replace(inputs.resources, energy_capacity=available, energy_initial=available,
                        observation_energy=obs_cost, download_energy=tx_cost)
    return replace(inputs, resources=resources, power_budget=ledger)


def reference(directory, horizon, configs):
    directory.mkdir(parents=True, exist_ok=False)
    for key, config in configs.items():
        write(directory / f"{key}_config.json", config)
    simulate(directory, "c6u_reference", directory / "geometry", horizon,
             cubesat=True, record_environment=True)


def run(directory, horizon, methods, seconds, *, from_reference=None, freeze=None, catalog_file=CATALOG):
    profile = read(PROFILE)
    configs = configurations(profile)
    if from_reference is None:
        reference(directory, horizon, configs)
        geometry = directory / "geometry"
    else:
        geometry = from_reference
        directory.mkdir(parents=True, exist_ok=False)
        for key in configs:
            write(directory / f"{key}_config.json", configs[key])
        for key in configs:
            if read(geometry.parent / f"{key}_config.json") != configs[key]:
                raise ValueError(f"Reference {key} configuration differs from the current profile")
    with np.load(geometry / "orbit_environment.npz") as environment:
        if int(environment["time_s"][-1]) != horizon:
            raise ValueError("Reference duration differs from the requested horizon")
        if freeze is not None:
            write(freeze, make_catalog(environment, profile))
            return {}
        catalog_file = Path(catalog_file)
        catalog = load_catalog(catalog_file, profile, allow_legacy=catalog_file.resolve() == LEGACY_CATALOG.resolve())
        write(directory / "catalog.json", catalog)
        geometry_csv = directory / "geometry.csv"
        case = opportunity_table(geometry_csv, environment, geometry / "mission03_states.csv", catalog["sites"], profile)
    camera, power, executor = (configs[key] for key in ("camera", "power", "executor"))
    inputs = make_inputs(f"c6u_{horizon}", profile["epoch_utc"], case, catalog["sites"], geometry_csv,
                         camera, power, executor)
    reserve = profile["capture"]["transition_reserve_s"]
    inputs = replace(inputs, setup=replace(inputs.setup, observation_offset=reserve),
                     transition_policy={"observation_reserve_s": reserve, "mixed_reserve_s": reserve/2,
                                        "pointing_lead_s": profile["capture"]["prepoint_s"]})
    idle = np.genfromtxt(geometry / "power_states.csv", delimiter=",", names=True)
    inputs = budget(inputs, power, idle)
    write(directory / "planner_inputs.json", asdict(inputs))
    headlines = execute_methods(directory, f"c6u_{horizon}", inputs, camera, power, methods, seconds, cubesat=True)
    source = source_state()
    manifest = {"source": source, "horizon_s": horizon, "shared_inputs_sha256": sha256(directory / "planner_inputs.json"),
                "catalog_sha256": sha256(catalog_file), "profile_sha256": sha256(PROFILE),
                "geometry_sha256": sha256(geometry_csv), "power_budget": inputs.power_budget, "methods": headlines,
                "files_sha256": {file.relative_to(directory).as_posix(): sha256(file)
                                 for file in sorted(directory.rglob("*")) if file.is_file()}}
    write(directory / "run_manifest.json", manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--horizon", type=int, choices=read(PROFILE)["horizons_s"], default=43200)
    parser.add_argument("--methods", nargs="+", choices=METHODS, default=METHODS)
    parser.add_argument("--budget", type=float, default=60)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--from-reference", type=Path)
    parser.add_argument("--freeze-catalog", type=Path, help="Reproduce the historical synthetic catalog only")
    parser.add_argument("--catalog", type=Path, default=CATALOG, help="Frozen catalog; defaults to the 240-site civilian nominal")
    args = parser.parse_args()
    if not math.isfinite(args.budget) or args.budget <= 0 or len(set(args.methods)) != len(args.methods):
        parser.error("The budget must be positive and methods must be distinct")
    manifest = run(args.output.resolve(), args.horizon, args.methods, args.budget,
                   from_reference=args.from_reference.resolve() if args.from_reference else None,
                   freeze=args.freeze_catalog, catalog_file=args.catalog.resolve())
    if manifest:
        print(json.dumps({"power_budget": manifest["power_budget"], "methods": manifest["methods"]}, indent=2))


if __name__ == "__main__":
    main()
