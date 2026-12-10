"""Evaluate frozen catalogs on the nominal Basilisk trajectory without planning."""

import argparse
from collections import Counter
import csv
from datetime import datetime, timedelta
import gzip
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from scipy.spatial import cKDTree
from shapely import STRtree
from shapely.geometry import Point

from experiments.cubesat6u.catalog import FOV_MARGIN_DEG, opportunity_table
from experiments.cubesat6u.geometry import ground_point, optical_access, unit
from experiments.cubesat6u.profile import PROFILE, ROOT, configurations, read
from experiments.stage02_integration.adapter import _subtract, make_inputs, windows

from .catalog_geo import CATALOGS, EARTH_RADIUS_KM, REGISTER, SEEDS, SIZES, dump, read_vector, sha256, xyz


OUT = ROOT / 'docs/research/stage21-real-catalog'
HORIZONS = (21600, 43200)
from experiments.cubesat6u.catalog_selection import LEGACY_CATALOG as LEGACY


def load_reference(directory):
    expected = read(REGISTER)['reference']
    for filename, digest in expected.items():
        if sha256(directory / filename) != digest:
            raise ValueError(f'Unexpected nominal Basilisk reference: {filename}')
    with np.load(directory / 'orbit_environment.npz') as data:
        environment = {key: data[key] for key in ('time_s', 'position_fixed_m', 'sun_fixed_m', 'shadow')}
    with (directory / 'mission03_states.csv').open(encoding='utf-8', newline='') as stream:
        station = np.array([int(row['station_access']) for row in csv.DictReader(stream)], dtype=bool)
    clock = environment['time_s']
    if not np.allclose(clock, np.arange(43201), atol=1e-8, rtol=0) or len(station) != len(clock):
        raise ValueError('Expected the nominal one-second cadence')
    return environment, station


def csv_output(path, rows):
    if not rows:
        raise ValueError(f'Empty CSV: {path.name}')
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = list(dict.fromkeys(key for row in rows for key in row))
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=cols)
        writer.writeheader()
        writer.writerows(rows)


def valid_cells(mask, horizon, prepoint=0):
    endpoints = mask[:horizon + 1]
    completion = np.flatnonzero(endpoints[:-1] & endpoints[1:]) + 1
    return windows(completion[completion >= prepoint], 1, horizon)


def angular_range(values, start, end):
    endpoints = values[int(start):int(end) + 1]
    return tuple(round(float(f(endpoints)), 4) for f in (np.min, np.max))


def timestamp(epoch, seconds):
    return (epoch + timedelta(seconds=seconds)).isoformat().replace('+00:00', 'Z')


def inspect_target(target, environment, policy, contacts, epoch, orbit_crossings):
    ground, up = ground_point(target['lat_deg'], target['lon_deg'], target['altitude_m'])
    r, sun = environment['position_fixed_m'], environment['sun_fixed_m']
    ray = unit(ground-r)
    nadir = np.degrees(np.arccos(np.clip(np.sum(unit(-r)*ray, axis=1), -1, 1)))
    sun_elevation = np.degrees(np.arcsin(np.clip(unit(sun-ground) @ up, -1, 1)))
    geometric = (-ray @ up > 0) & (nadir <= policy['max_off_nadir_deg'])
    physical = optical_access(r, sun, ground, up, policy)
    guarded = optical_access(r, sun, ground, up, {
        **policy, 'max_off_nadir_deg': policy['max_off_nadir_deg']-FOV_MARGIN_DEG,
        'min_solar_elevation_deg': policy['min_solar_elevation_deg']+FOV_MARGIN_DEG,
    })
    result = {}
    for horizon in HORIZONS:
        raw = valid_cells(physical, horizon)
        prepared = valid_cells(guarded, horizon, policy['prepoint_s'])
        nominal = _subtract(prepared, contacts[horizon], 1)
        detail = []
        for layer, intervals in (('optical', raw), ('guarded', prepared), ('planner', nominal)):
            for number, (a, b) in enumerate(intervals, 1):
                low_view, high_view = angular_range(nadir, a, b)
                low_sun, high_sun = angular_range(sun_elevation, a, b)
                detail.append({'target_id': target['id'], 'category': target['category'], 'layer': layer,
                               'window': number, 'start_s': int(a), 'end_s': int(b), 'duration_s': int(b-a),
                               'start_utc': timestamp(epoch, a), 'end_utc': timestamp(epoch, b),
                               'view_min_deg': low_view, 'view_max_deg': high_view,
                               'sun_elevation_min_deg': low_sun, 'sun_elevation_max_deg': high_sun,
                               'orbit': int(np.searchsorted(orbit_crossings, (a+b)/2, side='right')+1)})
        if nominal:
            reason = 'available'
        elif prepared:
            reason = 'excluded_by_contact'
        elif raw:
            reason = 'margin_or_prepoint'
        elif valid_cells(geometric, horizon):
            reason = 'solar_elevation_or_no_full_tick'
        else:
            reason = 'no_full_geometric_tick'
        result[horizon] = detail, reason
    return result


def groups(rows, separation):
    ordered = sorted(rows, key=lambda row: (row['start_s'], row['end_s'], row['target_id']))
    overlap_parents = list(range(len(ordered)))
    conflict_parents = list(range(len(ordered)))

    def root(parents, a):
        while parents[a] != a:
            a = parents[a]
        return a

    overlap, conflict = 0, 0
    for (i, a), (j, b) in combinations(enumerate(ordered), 2):
        if a['target_id'] == b['target_id']:
            continue
        if a['end_s'] > b['start_s']:
            overlap += 1
            overlap_parents[root(overlap_parents, j)] = root(overlap_parents, i)
        latest_gap = max(b['end_s'] - 1 - a['start_s'], a['end_s'] - 1 - b['start_s'])
        if latest_gap < separation:
            conflict += 1
            conflict_parents[root(conflict_parents, j)] = root(conflict_parents, i)

    def number_components(parents, key, tag):
        roots = [root(parents, i) for i in range(len(ordered))]
        counts = Counter(roots)
        numbers = {r: i for i, r in enumerate(dict.fromkeys(roots), 1)}
        for row, r in zip(ordered, roots, strict=True):
            row[key] = f'{tag}{numbers[r]:03d}' if counts[r] > 1 else ''
        return len(counts), sum(count > 1 for count in counts.values()), max(counts.values(), default=0)

    components, shared_groups, biggest = number_components(overlap_parents, 'overlap_group', 'G')
    _, hard_groups, biggest_hard = number_components(conflict_parents, 'hard_conflict_group', 'C')
    changes = [(row['start_s'], 1) for row in ordered] + [(row['end_s'], -1) for row in ordered]
    simultaneous, peak = 0, 0
    for _, change in sorted(changes):
        simultaneous += change
        peak = max(peak, simultaneous)
    return {'overlap_pairs': overlap, 'hard_conflict_pairs': conflict, 'components': components,
            'groups_with_overlap': shared_groups, 'largest_overlap_group': biggest,
            'groups_with_hard_conflicts': hard_groups, 'largest_hard_conflict_group': biggest_hard,
            'max_simultaneous_windows': peak}


def legacy_geography(source_dir, sites):
    sources = read(REGISTER)['vectors']
    for key in ('land', 'lakes'):
        filename = sources[key]['file']
        if sha256(source_dir / filename) != read(REGISTER)['sha256'][filename]:
            raise ValueError(f'Geography audit source changed: {filename}')
    land = STRtree([geometry for geometry, _, _ in read_vector(source_dir / sources['land']['file'])])
    lakes = STRtree([geometry for geometry, _, _ in read_vector(source_dir / sources['lakes']['file'])])
    result = []
    for row in sites:
        point = Point(row['lon_deg'], row['lat_deg'])
        on_land = bool(len(land.query(point, predicate='within')))
        in_lake = bool(len(lakes.query(point, predicate='within')))
        result.append({'target_id': row['id'], 'category': row['category'], 'lat_deg': row['lat_deg'],
                       'lon_deg': row['lon_deg'], 'natural_earth_land': on_land, 'natural_earth_inland_water': in_lake,
                       'outside_land_and_lakes': not on_land and not in_lake})
    return result


def check_adapter(reference, environment, catalog, horizon, profile, configs, observation_rows, contacts,
                  legacy_frozen=None):
    name = 'legacy' if catalog['seed'] not in SEEDS else f'civil_{catalog["seed"]}_{len(catalog["sites"])}'
    sites = catalog['sites']
    data = {key: values[:horizon+1] for key, values in environment.items()}
    with TemporaryDirectory() as temp:
        path = Path(temp)
        state = path / 'states.csv'
        with (reference / 'mission03_states.csv').open(encoding='utf-8') as stream:
            state.write_text(''.join(next(stream) for _ in range(horizon+2)), encoding='utf-8')
        table = path / 'geometry.csv'
        case = opportunity_table(table, data, state, sites, profile)
        adapter = make_inputs(name, profile['epoch_utc'], case, sites, table,
                              configs['camera'], configs['power'], configs['executor'])
        if legacy_frozen is not None:
            with gzip.open(legacy_frozen, 'rb') as previous:
                if previous.read() != table.read_bytes():
                    raise ValueError(f'Legacy geometry differs at {horizon}s')
    actual = sorted((adapter.bindings[t.id]['site']['id'], t.start, t.end)
                    for t in adapter.scenario.tasks if t.kind == 'observation')
    expected = sorted((r['target_id'], r['start_s'], r['end_s']) for r in observation_rows)
    if actual != expected:
        raise ValueError(f'{name} {horizon}s: adapter observation mismatch')
    if sorted((t.start, t.end) for t in adapter.scenario.tasks if t.kind == 'download') != sorted(contacts):
        raise ValueError(f'{name} {horizon}s: adapter station mismatch')
    return {'catalog': name, 'horizon_s': horizon, 'adapter_observation_windows': len(actual),
            'adapter_contact_windows': len(contacts), 'legacy_geometry_bytes_match': legacy_frozen is not None}


def spatial_statistics(sites):
    lat = np.array([row['lat_deg'] for row in sites])
    lon = np.array([row['lon_deg'] for row in sites])
    directions = xyz(lat, lon)
    chord = cKDTree(directions).query(directions, k=2)[0][:, 1]
    nearest = 2 * EARTH_RADIUS_KM * np.arcsin(np.minimum(1, chord/2))
    tiles = Counter((int(a//15)*15, int(b//15)*15) for a, b in zip(lat, lon, strict=True))
    return {'nearest_neighbor_min_km': round(float(nearest.min()), 2),
            'nearest_neighbor_median_km': round(float(np.median(nearest)), 2),
            'occupied_15deg_cells': len(tiles), 'max_targets_per_15deg_cell': max(tiles.values()),
            'cells_15deg': {f'{a},{b}': n for (a, b), n in sorted(tiles.items())}}


def assess(args):
    profile = read(PROFILE)
    configs = configurations(profile)
    orbit, capture = configs['orbit'], profile['capture']
    if (profile['epoch_utc'], profile['horizons_s'], orbit['initial_altitude_m'], orbit['eccentricity'],
            round(orbit['inclination_deg'], 6), round(orbit['raan_deg'], 6),
            round(orbit['true_anomaly_deg'], 6), orbit['sso_design']['descending_mean_solar_hour'],
            capture['max_off_nadir_deg'], capture['min_solar_elevation_deg'], capture['exposure_s'],
            capture['product_bytes']) != ('2026-09-22T07:45:00Z', [21600, 43200], 500000, 0,
                                         97.401808, 338.347702, 253.895625, 10.5, 27, 15, 1, 16000000):
        raise ValueError('Different CubeSat profile')
    epoch = datetime.fromisoformat(profile['epoch_utc'])
    environment, station = load_reference(args.reference)
    z = environment['position_fixed_m'][:, 2]
    crossings = np.flatnonzero((z[:-1] < 0) & (z[1:] >= 0)) + 1
    min_contact = 8*capture['product_bytes']/profile['radio']['rate_bits_per_s']
    visible = {h: valid_cells(station, h) for h in HORIZONS}
    contacts = {h: [(a, b) for a, b in visible[h] if b-a >= min_contact] for h in HORIZONS}
    all_catalogs = {'legacy': read(LEGACY)}
    for seed in SEEDS:
        previous = []
        for size in SIZES:
            name = f'civil_{seed}_{size}'
            catalog = read(args.catalogs / f'{name}.json')
            sites = catalog['sites']
            if (catalog['epoch_utc'] != profile['epoch_utc'] or catalog['seed'] != seed or len(sites) != size
                    or sites[:len(previous)] != previous or len({r['id'] for r in sites}) != size):
                raise ValueError(f'Invalid nested catalog {name}')
            previous = sites
            all_catalogs[name] = catalog
    targets = {site['id']: site for catalog in all_catalogs.values() for site in catalog['sites']}
    computed = {key: inspect_target(row, environment, capture, contacts, epoch, crossings)
                for key, row in targets.items()}
    print(f'Evaluated {len(targets)} distinct sites', flush=True)
    summary, output_windows, output_targets, checks = [], [], [], []
    for name, catalog in all_catalogs.items():
        sites = catalog['sites']
        spatial = spatial_statistics(sites)
        for h in HORIZONS:
            details = [{**item} for row in sites for item in computed[row['id']][h][0]]
            layers = {key: [r for r in details if r['layer'] == key] for key in ('optical', 'guarded', 'planner')}
            for layer in ('optical', 'guarded'):
                groups(layers[layer], 1 + capture['transition_reserve_s'])
            planner = layers['planner']
            competition = groups(planner, 1 + capture['transition_reserve_s'])
            primary = catalog['seed'] == SEEDS[0]
            if primary or name == 'legacy':
                path = args.legacy_frozen / f'E01-{h//3600:02d}/geometry.csv.gz' if name == 'legacy' and args.legacy_frozen else None
                checks.append(check_adapter(args.reference, environment, catalog, h, profile, configs,
                                            planner, contacts[h], path))
            durations = [row['duration_s'] for row in planner]
            output_windows.extend({'catalog': name, 'horizon_h': h//3600, **row} for row in details)
            for row in sites:
                site_windows = computed[row['id']][h][0]
                counts = {layer: sum(w['layer'] == layer for w in site_windows) for layer in layers}
                output_targets.append({'catalog': name, 'horizon_h': h//3600, **row,
                                       **{f'{key}_windows': n for key, n in counts.items()},
                                       'planner_available': bool(counts['planner']), 'status': computed[row['id']][h][1]})
            available_ids = {row['target_id'] for row in planner}
            summary.append({'catalog': name, 'horizon_h': h//3600, 'targets': len(sites),
                            'available': len(available_ids), 'unavailable': len(sites)-len(available_ids),
                            'optical_available': len({r['target_id'] for r in layers['optical']}),
                            **{f'{key}_windows': len(rows) for key, rows in layers.items()},
                            'contacts': len(contacts[h]),
                            'duration_s': [round(float(n), 2) for n in np.percentile(durations, [0, 25, 50, 75, 100])] if durations else [],
                            'duration_histogram_s': dict(sorted(Counter(durations).items())),
                            'categories': dict(Counter(row['category'] for row in sites)),
                            'available_categories': dict(Counter(row['category'] for row in sites if row['id'] in available_ids)),
                            'values': dict(sorted(Counter(row['value'] for row in sites).items())),
                            'value_total': sum(row['value'] for row in sites),
                            'windows_by_orbit': dict(sorted(Counter(row['orbit'] for row in planner).items())),
                            'reason_counts': dict(Counter(computed[row['id']][h][1] for row in sites)),
                            **spatial, **competition})
    out = args.out
    dump(out / 'access_summary.json', {'cases': summary, 'adapter_checks': checks,
                                     'ascending_crossings_s': [int(t) for t in crossings]})
    csv_output(out / 'summary.csv', summary)
    csv_output(out / 'windows.csv', output_windows)
    csv_output(out / 'target_access.csv', output_targets)
    csv_output(out / 'contact_windows.csv', [
        {'horizon_h': h//3600, 'start_s': int(a), 'end_s': int(b), 'duration_s': int(b-a),
         'start_utc': timestamp(epoch, a), 'end_utc': timestamp(epoch, b), 'planner_eligible': (a, b) in contacts[h]}
        for h in HORIZONS for a, b in visible[h]])
    if args.sources:
        csv_output(out / 'legacy_geography.csv', legacy_geography(args.sources, all_catalogs['legacy']['sites']))
    print(f'Validated {len(checks)} actual adapter inputs and wrote {len(summary)} cases', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--catalogs', type=Path, default=CATALOGS)
    parser.add_argument('--out', type=Path, default=OUT)
    parser.add_argument('--sources', type=Path)
    parser.add_argument('--legacy-frozen', type=Path)
    assess(parser.parse_args())


if __name__ == '__main__':
    main()
