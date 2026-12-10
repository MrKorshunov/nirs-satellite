"""Independent cardinality and delivery bounds for disjoint fixed-reserve windows."""

import argparse
from dataclasses import asdict, replace
from pathlib import Path

from experiments.rocha_stage01.validate import Activity, validate
from experiments.rocha_stage01.benchmark import EngineeringSetup
from experiments.stage21.run import load_inputs, write


def components(tasks, gap):
    groups = []
    end = float("-inf")
    for task in sorted(tasks, key=lambda item: (item.start, item.end, item.id)):
        if task.start >= end + gap:
            groups.append([])
        groups[-1].append(task)
        end = max(end, task.end)
    return groups


def best_by_count(tasks, duration, gap):
    """Keep the earliest completion for each subset, then the best reward per count."""
    if len(tasks) > 18:
        raise ValueError("The connected group exceeds the explicit enumeration limit")

    subsets = {0: (0., ())}
    for selected in range(1 << len(tasks)):
        if selected not in subsets:
            continue
        available, prefix = subsets[selected]
        for i, task in enumerate(tasks):
            if selected & (1 << i):
                continue
            start = max(task.start, available)
            ready = start + duration + gap
            key = selected | (1 << i)
            if start + duration <= task.end and ready < subsets.get(key, (float("inf"), ()))[0]:
                subsets[key] = (ready, (*prefix, Activity(task.id, start, duration)))
    reward = {task.id: task.profit + duration for task in tasks}
    best = {0: (0., ())}
    for _, route in subsets.values():
        value = sum(reward[op.task] for op in route)
        count = len(route)
        if count not in best or value > best[count][0]:
            best[count] = (value, route)
    return best


def combine(groups, limit):
    best = {0: (0., ())}
    for group in groups:
        merged = {}
        for count, (value, path) in best.items():
            for added, (gain, suffix) in group.items():
                total = count + added
                if total <= limit and (total not in merged or value + gain > merged[total][0]):
                    merged[total] = (value + gain, (*path, *suffix))
        best = merged
    return best


def certify(inputs, capacities):
    scenario, setup, resources = inputs.scenario, inputs.setup, inputs.resources
    if resources.storage_initial != 0:
        raise ValueError("The historical segment certificate requires empty initial storage")
    if isinstance(setup, EngineeringSetup):
        raise ValueError("The historical segment witness does not implement the directional engineering reserves")
    observations = [task for task in scenario.tasks if task.kind == "observation"]
    contacts = sorted((task for task in scenario.tasks if task.kind == "download"), key=lambda t: t.start)
    if (len(observations) != len({task.target for task in observations})
            or any(a.end > b.start for a, b in zip(contacts, contacts[1:]))
            or any(obs.start < tx.end and tx.start < obs.end for obs in observations for tx in contacts)
            or any((setup.observation_roll_seconds_per_degree, setup.observation_pitch_seconds_per_degree,
                    setup.download_roll_seconds_per_degree, setup.download_pitch_seconds_per_degree,
                    setup.download_offset))):
        raise ValueError("Expected unique nonoverlapping targets/contacts and fixed observation reserve")

    step = scenario.observation_duration
    gap = setup.observation_offset
    product = resources.observation_rate * step
    segments = []
    available = 0.
    for following in (*contacts, None):
        stop = following.start if following else scenario.horizon
        subset = [task for task in observations if available <= task.start and task.end <= stop]
        blocks = components(subset, gap)
        sequences = [best_by_count(block, step, gap) for block in blocks]
        segments.append((available, stop, following, blocks, sequences))
        if following:
            available = following.end
    if sum(len(group) for _, _, _, blocks, _ in segments for group in blocks) != len(observations):
        raise ValueError("An observation was not attributed to an inter-contact segment")

    rows = []
    for capacity_mb in capacities:
        capacity = capacity_mb * 8
        limit = int(capacity // product)
        # Relax all mixed-transition and energy restrictions. Empty buffer at
        # the start of each segment gives a safe cardinality upper bound.
        upper_count = sum(min(limit, sum(map(max, seq))) for _, _, _, _, seq in segments)
        upper_objective = sum(max(value for value, _ in combine(seq, limit).values())
                              for _, _, _, _, seq in segments)
        upper_buffer = upper_delivered = 0.
        for _, _, contact, _, seq in segments:
            upper_buffer = min(capacity, upper_buffer + min(limit, sum(map(max, seq))) * product)
            if contact:
                volume = min(upper_buffer, (contact.end - contact.start) * resources.download_rate)
                upper_buffer -= volume
                upper_delivered += volume

        # Construct a single witness. Contact execution uses whole seconds and
        # respects both mixed transitions, when these are present.
        route = []
        stored = 0.
        for index, (_, _, contact, _, seq) in enumerate(segments):
            room = int((capacity - stored) // product)
            combined = combine(seq, room)
            _, picked = max(combined.values(), key=lambda record: (len(record[1]), record[0]))
            route.extend(picked)
            stored += len(picked) * product
            if contact is None or stored < product:
                continue
            earliest = max(contact.start, route[-1].start + route[-1].duration + gap / 2)
            next_seq = segments[index + 1][4]
            next_start = min((route[0].start for block in next_seq for _, route in block.values() if route),
                             default=scenario.horizon)
            latest = min(contact.end, next_start - gap / 2)
            duration = int(min(latest - earliest, stored / resources.download_rate))
            if duration * resources.download_rate >= product:
                route.append(Activity(contact.id, earliest, duration))
                stored -= duration * resources.download_rate

        checks = {name: validate(scenario, replace(resources, storage_capacity=capacity), setup,
                                 tuple(route), formulation=name) for name in ("original", "improved")}
        valid = all(not check.violations for check in checks.values())
        actual = checks["improved"]
        rows.append({"memory_mb": capacity_mb, "observations_upper": upper_count,
                     "delivered_upper_mb": upper_delivered / 8, "witness_valid": valid,
                     "observations_witness": actual.observations if valid else None,
                     "delivered_witness_mb": actual.downloaded / 8 if valid else None,
                     "objective_upper": upper_objective,
                     "objective_witness": actual.objective if valid else None,
                     "witness": [asdict(op) for op in route],
                     "validations": {name: asdict(value) for name, value in checks.items()}})
    return {"observation_windows": len(observations), "transition_s": gap, "segments": [
        {"interval_s": [start, end], "opportunities": sum(map(len, blocks)),
         "group_sizes": list(map(len, blocks)), "unconstrained_max": sum(map(max, seq)),
         "next_contact_s": [contact.start, contact.end] if contact else None}
        for start, end, contact, blocks, seq in segments], "capacities": rows}


def rate_bound(inputs):
    """Safe objective upper bound with empty initial buffer and one fixed product per target.

    Ignore all route, memory, energy and setup constraints. Sum even overlapping
    contact durations (overestimation), after the earliest POSSIBLE observation
    completion, and maximize over all cardinalities using the best target
    rewards. This applies to engineering and legacy inputs; it is not the
    disjoint-segment certificate. The resulting bound is independent of HiGHS.
    """
    scenario, resources = inputs.scenario, inputs.resources
    if resources.storage_initial != 0:
        raise ValueError("The post-first-exposure contact bound requires an empty initial buffer")
    tasks = [task for task in scenario.tasks if task.kind == "observation"]
    if not tasks:
        return {"earliest_observation_end_s": None, "delivered_upper_mb": 0.,
                "objective_upper": 0., "maximum_count_in_relaxation": 0,
                "objective_upper_by_count": [0.]}
    first_end = min(task.start for task in tasks) + scenario.observation_duration
    product = resources.observation_rate * scenario.observation_duration
    capacity = resources.download_rate * sum(max(0., task.end - max(task.start, first_end))
                                            for task in scenario.tasks if task.kind == "download")
    rewards = {}
    for task in tasks:
        rewards[task.target] = max(rewards.get(task.target, 0), task.profit)
    values = [0., *sorted(rewards.values(), reverse=True)]
    reward_sum = 0.
    upper = []
    for n, value in enumerate(values):
        reward_sum += value
        remaining = max(0., resources.storage_initial + n * product - capacity)
        upper.append(reward_sum + n * scenario.observation_duration - remaining / resources.download_rate)
    return {"earliest_observation_end_s": first_end, "delivered_upper_mb": capacity / 8,
            "objective_upper": max(upper), "maximum_count_in_relaxation": upper.index(max(upper)),
            "objective_upper_by_count": upper}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rate-only", action="store_true")
    args = parser.parse_args()
    inputs = load_inputs(args.input)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.rate_only:
        result = rate_bound(inputs)
        write(args.out, result)
        print({key: value for key, value in result.items() if key != "objective_upper_by_count"})
        return
    result = certify(inputs, [64, 128, 192, 512, 1024, 4096])
    write(args.out, result)
    print(result["segments"])
    for row in result["capacities"]:
        print({key: value for key, value in row.items() if key not in ("witness", "validations")})


if __name__ == "__main__":
    main()
