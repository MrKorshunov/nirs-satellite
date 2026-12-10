"""Freeze a chosen CSV geometry and Stage 2.1 planner inputs, without planning."""

import argparse
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from experiments.cubesat6u.catalog import opportunity_table
from experiments.cubesat6u.profile import PROFILE, configurations, read
from experiments.cubesat6u.run import budget
from experiments.stage02_integration.adapter import make_inputs

from .catalog_access import HORIZONS, load_reference
from .catalog_geo import SEEDS, SIZES, dump, sha256, values_variant


def freeze(catalog_file, reference, output, horizon, value_mode, exclude_contact_observations):
    catalog, profile = read(catalog_file), read(PROFILE)
    if catalog['epoch_utc'] != profile['epoch_utc'] or catalog['seed'] not in SEEDS:
        raise ValueError('The selected catalog must use a supported sequence for the nominal epoch')
    sites = catalog['sites']
    if len(sites) not in SIZES or len({site['id'] for site in sites}) != len(sites):
        raise ValueError('Expected a unique catalog of 60, 120 or 240 points')
    if value_mode != 'standard' and sum(row['value'] for row in sites) != 48*len(sites):
        raise ValueError('Start from a catalog with the nominal total value')
    sites = values_variant(sites, value_mode, catalog['seed'])
    environment, _ = load_reference(reference)
    environment = {key: values[:horizon+1] for key, values in environment.items()}
    configs = configurations(profile)
    idle = np.genfromtxt(reference / 'power_states.csv', delimiter=',', names=True)[:horizon+1]
    output.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory() as temp:
        state = Path(temp) / 'states.csv'
        with (reference / 'mission03_states.csv').open(encoding='utf-8') as stream:
            state.write_text(''.join(next(stream) for _ in range(horizon+2)), encoding='utf-8')
        geometry = output / 'geometry.csv'
        envelopes = opportunity_table(geometry, environment, state, sites, profile)
        inputs = make_inputs(catalog_file.stem, profile['epoch_utc'], envelopes, sites, geometry,
                             configs['camera'], configs['power'], configs['executor'],
                             exclude_contact_observations=exclude_contact_observations)
    capture = profile['capture']
    reserve = capture['transition_reserve_s']
    inputs = replace(inputs, setup=replace(inputs.setup, observation_offset=reserve),
                     transition_policy={'observation_reserve_s': reserve, 'mixed_reserve_s': reserve/2,
                                        'pointing_lead_s': capture['prepoint_s']})
    inputs = budget(inputs, configs['power'], idle)
    for key, config in configs.items():
        dump(output / f'{key}_config.json', config)
    dump(output / 'catalog.json', {**catalog, 'sites': sites})
    dump(output / 'planner_inputs.json', asdict(inputs))
    dump(output / 'input_manifest.json', {
        'catalog_source_sha256': sha256(catalog_file), 'horizon_s': horizon, 'value_mode': value_mode,
        'exclude_contact_observations': exclude_contact_observations,
        'files_sha256': {path.name: sha256(path) for path in sorted(output.iterdir())},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, required=True)
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--horizon', type=int, choices=HORIZONS, default=43200)
    parser.add_argument('--value-mode', choices=('standard', 'equal', 'concentrated'), default='standard')
    parser.add_argument('--allow-contact-overlap', action='store_true')
    args = parser.parse_args()
    freeze(args.catalog, args.reference, args.output, args.horizon, args.value_mode, not args.allow_contact_overlap)


if __name__ == '__main__':
    main()
