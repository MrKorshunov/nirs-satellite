"""Engineering inputs, planning, and Basilisk replay for Stage 2.1."""
import argparse
from dataclasses import asdict, replace
import math
from pathlib import Path
from time import perf_counter

import numpy as np

from experiments.cubesat6u.catalog import opportunity_table
from experiments.cubesat6u.catalog_selection import NOMINAL_CATALOG, load_catalog
from experiments.cubesat6u.engineering_control import CANDIDATE, window_summary
from experiments.cubesat6u.profile import ROOT, configurations, read
from experiments.cubesat6u.run import budget, reference
from experiments.rocha_stage01.benchmark import EngineeringSetup
from experiments.rocha_stage01.planner import plan
from experiments.stage02_integration.adapter import check_plan, make_inputs, physical_program
from experiments.stage02_integration.analyze import compare
from experiments.stage02_integration.run import sha256, simulate, source_state
from experiments.stage21.audit_products import partition_delivery
from experiments.stage21.audit_bounds import rate_bound
from experiments.stage21.run import write, wheel_limits
from experiments.rocha_stage01.graph import build_graph, encode_sequence


METHODS = ("fifo", "fifo_star", "original_full", "improved_full", "mbh_reduced",
           "improved_reduced")
ACCESS = ROOT / "docs/research/stage21-physical-baseline-review/access_reference_v1.json"


def prepare(directory, horizon, from_reference=None, *, catalog_file=NOMINAL_CATALOG,
            memory_mb=None, rate_bps=None, quota_wh=None, conservative_energy=False):
    if horizon not in (21600, 43200):
        raise ValueError("The engineering control uses the approved 6/12 hour horizons")
    profile = read(CANDIDATE)
    configs = configurations(profile)
    if from_reference is None:
        reference(directory, horizon, configs)
        geometry = directory / "geometry"
    else:
        geometry = from_reference / "geometry"
        directory.mkdir(parents=True, exist_ok=False)
        for key, config in configs.items():
            if read(from_reference / f"{key}_config.json") != config:
                raise ValueError(f"Reference differs from nominal candidate: {key}")
            write(directory / f"{key}_config.json", config)
    catalog_file = Path(catalog_file)
    catalog = load_catalog(catalog_file, profile)
    camera = configs["camera"]
    if memory_mb is not None:
        camera["storage"]["capacity_bytes"] = memory_mb * 1_000_000
    if rate_bps is not None:
        if rate_bps % 8:
            raise ValueError("A transmitted tick must carry a whole number of bytes")
        camera["downlink"] = {**camera["downlink"], "rate_bits_per_s": rate_bps,
                              "packet_bytes": rate_bps // 8}
    if memory_mb is not None or rate_bps is not None:
        write(directory / "camera_config.json", camera)
    write(directory / "catalog.json", catalog)
    geometry_csv = directory / "geometry.csv"
    with np.load(geometry / "orbit_environment.npz") as environment:
        if int(environment["time_s"][-1]) != horizon:
            raise ValueError("Reference horizon mismatch")
        case = opportunity_table(geometry_csv, environment, geometry / "mission03_states.csv",
                                 catalog["sites"], profile)
    camera, power, executor = (configs[key] for key in ("camera", "power", "executor"))
    inputs = make_inputs(f"stage21_nominal_{horizon}", profile["epoch_utc"], case,
                         catalog["sites"], geometry_csv, camera, power, executor,
                         exclude_contact_observations=False)
    cap = profile["capture"]
    before = cap["radio_separation"]["before_observation_s"]
    after = cap["radio_separation"]["after_observation_s"]
    setup = EngineeringSetup(0., 0., 0., 0., 0., 0., cap["transition_reserve_s"], 0.,
                             before_observation_s=before, after_observation_s=after,
                             initial_pointing_s=cap["prepoint_s"])
    inputs = replace(inputs, setup=setup, transition_policy={
        "profile": "engineering_fixed_integer_v1", "observation_reserve_s": setup.observation_offset,
        "download_to_observation_s": before, "observation_to_download_s": after,
        "pointing_lead_s": setup.initial_pointing_s, "exclude_contact_observations": False})
    access = read(ACCESS)
    nominal_catalog = catalog_file.resolve() == NOMINAL_CATALOG.resolve()
    if (sha256(CANDIDATE) != access["candidate_profile_sha256"]
            or (nominal_catalog and sha256(catalog_file) != access["catalog_sha256"])
            or (nominal_catalog and rate_bps is None
                and window_summary(inputs) != access["horizons"][str(horizon)]["candidate_pure"])):
        raise ValueError("Candidate geometry/catalog differs from the accepted frozen access reference")
    idle = np.genfromtxt(geometry / "power_states.csv", delimiter=",", names=True)
    inputs = budget(inputs, power, idle, accounting="existing" if conservative_energy else "nominal")
    if conservative_energy:
        inputs.power_budget.update(operation_energy_accounting="diagnostic_conservative_fixed",
                                   physical_replay_required=True)
    if quota_wh is not None:
        if quota_wh > inputs.resources.energy_initial:
            raise ValueError("The diagnostic quota must reduce the available nominal quota")
        ledger = dict(inputs.power_budget)
        upper = ledger["all_opportunities_load_upper_bound_wh"]
        ledger.update(nominal_operations_initial_wh=inputs.resources.energy_initial,
                      operations_initial_wh=quota_wh, available_minus_upper_bound_wh=quota_wh-upper,
                      energy_constraint_provably_nonbinding=quota_wh >= upper)
        inputs = replace(inputs, resources=replace(inputs.resources, energy_initial=quota_wh,
                                                   energy_capacity=quota_wh), power_budget=ledger)
    write(directory / "planner_inputs.json", asdict(inputs))
    return inputs, configs


def diagnostic_subset(inputs, count):
    """Select time-spread *existing windows*; keep all contacts and full catalog.
    
    This is a declared technical control, never a new nominal catalog.
    """
    if count < 2:
        raise ValueError("A diagnostic subset needs at least two observations")
    tasks = inputs.scenario.tasks
    observations = sorted((t for t in tasks if t.kind == "observation"),
                          key=lambda t: (t.start, t.end, t.id))
    contacts = [t for t in tasks if t.kind == "download"]
    if count >= len(observations):
        raise ValueError("Control must be smaller than the full optical input")
    selected = {observations[round(i*(len(observations)-1)/(count-1))].id for i in range(count)}
    overlap = [t for t in observations if any(t.start < r.end and r.start < t.end for r in contacts)]
    if overlap and not any(t.id in selected for t in overlap):
        extra = overlap[0]
        closest = min((t for t in observations if t.id in selected), key=lambda t: abs(t.start-extra.start))
        selected.remove(closest.id)
        selected.add(extra.id)
    kept = [t for t in tasks if t.kind == "download" or t.id in selected]
    new_tasks = tuple(replace(t, id=i) for i,t in enumerate(kept, 1))
    bindings = {i: inputs.bindings[t.id] for i,t in enumerate(kept, 1)}
    meta = {"selection": "evenly spaced optical windows plus overlap if present",
            "source_task_ids": [t.id for t in kept],
            "optical_windows": count, "full_optical_windows": len(observations),
            "contact_windows": len(contacts)}
    energy = dict(inputs.power_budget)
    targets = len({t.target for t in kept if t.kind == "observation"})
    upper = targets*inputs.step*inputs.resources.observation_energy + sum(
        t.end-t.start for t in contacts)*inputs.resources.download_energy
    energy.update(eligible_observation_count=targets, all_opportunities_load_upper_bound_wh=upper,
                  available_minus_upper_bound_wh=inputs.resources.energy_initial-upper,
                  energy_constraint_provably_nonbinding=inputs.resources.energy_initial>=upper)
    return replace(inputs, scenario=replace(inputs.scenario, tasks=new_tasks),
                   bindings=bindings, power_budget=energy), meta


def valid(snapshot):
    return snapshot is not None and snapshot.activities is not None and snapshot.validation is not None and not snapshot.validation.violations


def run(directory, horizon, methods, *, protective_seconds=None, replay=False, from_reference=None,
        control_observations=None, replay_methods=None, catalog_file=NOMINAL_CATALOG,
        memory_mb=None, rate_bps=None, quota_wh=None, conservative_energy=False):
    started = perf_counter()
    inputs, configs = prepare(directory, horizon, from_reference, catalog_file=catalog_file,
                              memory_mb=memory_mb, rate_bps=rate_bps, quota_wh=quota_wh,
                              conservative_energy=conservative_energy)
    preparation_s = perf_counter() - started
    control = None
    if control_observations is not None:
        full_input = directory / "planner_inputs_full.json"
        (directory / "planner_inputs.json").replace(full_input)
        inputs, control = diagnostic_subset(inputs, control_observations)
        control["full_input_sha256"] = sha256(full_input)
        write(directory / "planner_inputs.json", asdict(inputs))
    input_hash = sha256(directory / "planner_inputs.json")
    independent = rate_bound(inputs)
    write(directory / "rate_relaxation_bound.json", independent)
    catalog_size = len(read(directory / "catalog.json")["sites"])
    tasks = inputs.scenario.tasks
    rewards = {task.target: task.profit for task in tasks if task.kind == "observation"}
    opt_windows = sum(task.kind == "observation" for task in tasks)
    contact_windows = [(task.start, task.end) for task in tasks if task.kind == "download"]
    results = {}
    for method in methods:
        out = directory / method
        out.mkdir()
        supervised = plan(inputs.scenario, inputs.resources, inputs.setup, method, protective_seconds)
        result, checkpoint = supervised.result, supervised.checkpoint
        write(out / "supervision.json", asdict(supervised))
        milp_method = method in ("original_full", "improved_full", "improved_reduced")
        native_incumbent = supervised.native_incumbent
        candidates = (result, native_incumbent) if milp_method else (result, checkpoint)
        chosen = max((s for s in candidates if valid(s) and s.solver.status != "verified_seed"),
                     key=lambda s: s.validation.objective, default=None)
        row = {"method": method, "shared_inputs_sha256": input_hash,
               "protective_seconds": protective_seconds, "worker_status": supervised.status,
               "worker_reason": supervised.reason, "planning_s": supervised.decision_s,
               "input_preparation_s": preparation_s, "graph_build_s": supervised.phases.get("graph_s"),
               "catalog_size": catalog_size,
               "available_targets": len(rewards), "available_value": sum(rewards.values()),
               "optical_window_count": opt_windows, "contact_windows_s": contact_windows,
               "solver_result_status": result.solver.status if result is not None else None,
               "solver_result_message": result.solver.status_message if result is not None else None,
               "selection": "result" if chosen is result and chosen is not None else
                            "native_incumbent" if chosen is native_incumbent and chosen is not None else
                            "verified_checkpoint" if chosen is not None else "none",
               "verified_seed_objective": supervised.verified_seed.validation.objective
                       if valid(supervised.verified_seed) else None,
               "native_incumbent_objective": native_incumbent.validation.objective if valid(native_incumbent) else None,
               "mathematical_status": "no_schedule", "physical_status": "not_started",
               "independent_upper_bound": independent["objective_upper"],
               "independent_bound_scope": "full_rate_relaxation"}
        if chosen is not None:
            write(out / "schedule.json", asdict(chosen))
            verification, violations = check_plan(inputs, method, chosen)
            write(out / "validation.json", {**asdict(verification), "violations": violations})
            bound = chosen.solver.upper_bound
            if result is not None and result.solver.status in ("optimal", "limit", "heuristic") and result.solver.upper_bound is not None:
                native_bound = result.solver.upper_bound
                if native_bound + 1e-5 >= verification.objective:
                    bound = native_bound
            if bound is not None and bound + 1e-5 < verification.objective:
                bound = None
            analytic_bound = independent["objective_upper"]
            if not violations and verification.objective > analytic_bound + 1e-5:
                raise AssertionError("Verified objective exceeds the independent rate relaxation")
            certified_bound = min(analytic_bound, bound) if bound is not None else analytic_bound
            row.update(mathematical_status="invalid" if violations else "valid",
                       certified_upper_bound=certified_bound,
                       certified_bound_origin="native_model" if bound is not None and bound <= analytic_bound else "independent_rate_relaxation",
                       certified_bound_scope=chosen.graph_mode if bound is not None and bound <= analytic_bound else "full_rate_relaxation",
                       certified_absolute_gap=max(0., certified_bound-verification.objective),
                       certified_relative_gap=(max(0., certified_bound-verification.objective)/abs(verification.objective)
                                               if verification.objective != 0 else None),
                       selected_status=chosen.solver.status, objective=verification.objective,
                       observations=verification.observations, observation_value=verification.reward,
                       transmitted_mbit=verification.downloaded, remaining_mbit=verification.storage_final,
                       operations_energy_remaining_wh=verification.energy_final,
                       upper_bound=bound, solver_relative_gap=result.solver.mip_gap if result is not None else None,
                       selected_relative_gap=(max(0., bound-verification.objective) / abs(verification.objective)
                                              if bound is not None and verification.objective != 0 else None),
                       absolute_gap=max(0., bound-verification.objective) if bound is not None else None,
                       bound_scope=chosen.graph_mode if bound is not None else None,
                       full_problem_proven_optimal=not violations and (
                           abs(analytic_bound - verification.objective) <= 1e-5
                           or (chosen.graph_mode == "full" and bound is not None
                               and abs(bound - verification.objective) <= 1e-5)))
            row.update(graph_nodes=chosen.graph_nodes, graph_arcs=chosen.arcs,
                       graph_mode=chosen.graph_mode)
            if not violations:
                program, mapping = physical_program(inputs, chosen.activities)
                write(out / "program.json", program)
                write(out / "conversion.json", mapping)
                if replay and (replay_methods is None or method in replay_methods):
                    try:
                        elapsed = simulate(directory, f"nominal_{horizon}_{method}", out / "physical", horizon,
                                           program=out / "program.json", cubesat=True, product_fifo=True)
                        camera, power = configs["camera"], configs["power"]
                        actual = compare(out / "physical", mapping, inputs.step,
                                         power["battery_capacity_wh"], camera["capture"], power["cycle_efficiency"])
                        products = partition_delivery(actual["operations"], out / "physical/data_ledger.csv", inputs.step,
                                                      require_fifo=True)
                        info = actual["information"]
                        if (info["initial_bits"] != 0 or abs(info["generated_bits"]-products["generated_bits"]) > 1
                                or abs(info["delivered_bits"]-products["delivered_bits"]) > 1
                                or abs(info["final_bits"]-products["remaining_bits"]) > 1):
                            raise AssertionError("Native partition audit and physical totals disagree")
                        actual["products"] = products
                        actual["wheels"] = wheel_limits(out / "physical", configs["adcs"]["rw"])
                        summary = read(out / "physical/mission03_summary.json")
                        write(out / "physical_metrics.json", actual)
                        row.update(physical_status="executed" if actual["physical_checks_passed"] else "violated",
                                   physical_process_s=elapsed, plan_execution_status=actual["status"],
                                   delivered_products=products["count"], delivered_value=products["value"],
                                   partial_products=products["partial_count"],
                                   undelivered_products=actual["observations_executed"] - products["count"]
                                        - products["partial_count"],
                                   actual_observations=actual["observations_executed"],
                                   actual_observation_value=actual["value_executed"],
                                   actual_objective=actual["value_executed"] + actual["observations_executed"]*inputs.step
                                        - info["final_bits"]/(1e6*inputs.resources.download_rate),
                                   energy_residual_j=actual["energy"]["max_step_residual_j"],
                                   deviation_reasons=[op["reason"] for op in actual["operations"] if op.get("reason")],
                                   generated_bits=info["generated_bits"], delivered_bits=info["delivered_bits"],
                                   remaining_bits=info["final_bits"], minimum_battery_wh=summary["battery_minimum_wh"],
                                   information_residual_bits=info.get("unexplained_bits"),
                                   battery_final_wh=summary["battery_final_wh"], memory_max_bits=actual["memory_max_bits"],
                                   energy_ledger_j={k:actual["energy"][k] for k in ("initial_j","final_j","solar_j",
                                       "bus_j","imager_j","radio_j","consumed_j","battery_conversion_loss_j",
                                       "capacity_spill_j","unmet_net_load_j")},
                                   resource_flags=actual["resources"], wheel_limits=actual["wheels"])
                    except Exception as exc:
                        row.update(physical_status="failed", physical_error=f"{type(exc).__name__}: {exc}")
        write(out / "metrics.json", row)
        results[method] = row
    diagnostic = None
    if all(m in results for m in ("improved_full", "improved_reduced", "mbh_reduced")):
        full = build_graph(inputs.scenario, inputs.resources, inputs.setup, "full")
        reduced = build_graph(inputs.scenario, inputs.resources, inputs.setup, "reduced")
        route_embeds = None
        if (directory / "improved_full/schedule.json").exists():
            route = tuple(a["task"] for a in read(directory / "improved_full/schedule.json")["activities"])
            try:
                encode_sequence(reduced, route)
                route_embeds = True
            except ValueError:
                route_embeds = False
        diagnostic = {"full_nodes":len(full.nodes), "full_arcs":len(full.arcs),
                      "reduced_nodes":len(reduced.nodes), "reduced_arcs":len(reduced.arcs),
                      "arc_reduction_fraction":1-len(reduced.arcs)/len(full.arcs),
                      "full_incumbent_route_embeds_in_reduced":route_embeds,
                      "full_bound":results["improved_full"].get("upper_bound"),
                      "reduced_bound":results["improved_reduced"].get("upper_bound"),
                      "mbh_graph_bound":results["mbh_reduced"].get("upper_bound"),
                      "objectives":{m:results[m].get("objective") for m in ("improved_full","improved_reduced","mbh_reduced")}}
        trace = read(directory / "mbh_reduced/supervision.json")["trace"]
        diagnostic["mbh_trace"] = trace
        diagnostic["mbh_gain_from_seed"] = (results["mbh_reduced"]["objective"]-trace[0]["incumbent_objective"]
            if trace and trace[0].get("operator")=="fifo_seed" and results["mbh_reduced"].get("objective") is not None else None)
        write(directory / "graph_diagnostic.json", diagnostic)
    manifest = {"source": source_state(), "horizon_s": horizon, "profile": CANDIDATE.name,
                "profile_sha256": sha256(CANDIDATE), "catalog_sha256": sha256(Path(catalog_file)),
                "settings": {"memory_mb": memory_mb, "rate_bps": rate_bps, "quota_wh": quota_wh,
                             "conservative_energy": conservative_energy},
                "inputs_sha256": input_hash, "energy": inputs.power_budget,
                "product_discipline": "native_chronological_fifo", "diagnostic_control": control,
                "milp_interface": "SciPy pinned native HiGHS _highspy._core",
                "graph_diagnostic": diagnostic, "rate_relaxation": independent, "methods": results}
    write(directory / "nominal_manifest.json", manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--horizon", type=int, required=True, choices=(21600, 43200))
    parser.add_argument("--methods", nargs="+", required=True, choices=METHODS)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--from-reference", type=Path)
    parser.add_argument("--protective-seconds", type=float)
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--control-observations", type=int)
    parser.add_argument("--replay-methods", nargs="+", choices=METHODS)
    args = parser.parse_args()
    if len(set(args.methods)) != len(args.methods):
        parser.error("Choose distinct methods")
    if args.protective_seconds is not None and (not math.isfinite(args.protective_seconds)
                                               or args.protective_seconds <= 0):
        parser.error("The protective deadline must be positive and finite")
    manifest = run(args.output.resolve(), args.horizon, args.methods, protective_seconds=args.protective_seconds,
                   replay=args.replay, from_reference=args.from_reference.resolve() if args.from_reference else None,
                   control_observations=args.control_observations, replay_methods=args.replay_methods)
    print(manifest["methods"], flush=True)


if __name__ == "__main__":
    main()
