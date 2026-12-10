"""Build and freeze a pool of civilian sites from open geographic data."""

import argparse
from collections import Counter, defaultdict
from functools import lru_cache
import gzip
from hashlib import file_digest
from io import BytesIO
import json
from pathlib import Path
import random
import re
from zipfile import ZipFile
import zlib

import numpy as np
from PIL import Image
from pyproj import Geod
from scipy.spatial import cKDTree
import shapefile
from shapely import STRtree, make_valid
from shapely.geometry import Point, shape

from experiments.cubesat6u.geometry import unit
from experiments.cubesat6u.profile import PROFILE, ROOT, read


REGISTER = Path(__file__).with_name('catalog_sources.json')
CATALOGS = ROOT / 'inputs/research/real_target_catalogs'
SIZES = (60, 120, 240)
SEEDS = (20260922, 20260923, 20260924, 20260925, 20260926)
VALUES = (10, 20, 40, 70, 100)
# Requests per 60, in the first half corridor, second half corridor, and background.
QUOTAS = {
    'agriculture': (6, 6, 3), 'forest': (6, 6, 3), 'water': (4, 4, 2),
    'coast': (4, 4, 2), 'environment': (4, 4, 2),
}
PURPOSES = {
    'agriculture': 'Оценка неоднородности состояния посевов на участке пашни',
    'forest': 'Контроль нарушения сплошности древесного покрова и состояния крон',
    'water': 'Выявление пространственных аномалий цвета воды как признака мутности или цветения',
    'coast': 'Регистрация положения границы суша–вода для наблюдения за береговой зоной',
    'environment': 'Картирование открытой воды и растительности охраняемого водно-болотного угодья',
}
STRATA = ('first6_corridor', 'last6_corridor', 'background')
GEOD = Geod(ellps='WGS84')
EARTH_RADIUS_KM = 6371.0088
CORRIDOR_KM = 360
CIVIL_SCOPE_EXCLUSIONS = re.compile(r'\b(military|naval|air ?base|garrison|training area|missile|arsenal)\b', re.I)


def sha256(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == '.gz':
        payload = json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
        path.write_bytes(gzip.compress(payload, mtime=0))
        return
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8', newline='\n')


def read_vector(path, *, encoding='utf-8', excluded_fids=()):
    with ZipFile(path) as archive:
        files = {Path(n).suffix.lower(): n for n in archive.namelist() if not n.endswith('/')}
        buffers = {ext: BytesIO(archive.read(files[f'.{ext}'])) for ext in ('shp', 'shx', 'dbf')}
        reader = shapefile.Reader(**buffers, encoding=encoding)
        for item in reader.iterShapeRecords():
            if item.shape.shapeType and item.record.oid not in excluded_fids:
                yield shape(item.shape.__geo_interface__), item.record.as_dict(), item.record.oid


def checksum_sources(source_dir, register):
    files = [source['file'] for source in register['vectors'].values()]
    files.extend(register['worldcover']['file_pattern'].format(tile=tile) for tile in register['worldcover']['tiles'])
    for filename in files:
        path = source_dir / filename
        if sha256(path) != register['sha256'][filename]:
            raise ValueError(f'Geo data version mismatch: {path}')


def xyz(lat, lon):
    lat, lon = np.radians([lat, lon])
    return np.stack((np.cos(lat)*np.cos(lon), np.cos(lat)*np.sin(lon), np.sin(lat)), axis=-1)


def track_tree(environment):
    subset = slice(None, None, 30)
    position = environment['position_fixed_m'][subset]
    radius = unit(position)
    sun = unit(environment['sun_fixed_m'][subset] - position)
    day = (radius * sun).sum(axis=1) > 0
    return cKDTree(radius[day]), environment['time_s'][subset][day]


def assign_strata(pool, environment):
    tree, seconds = track_tree(environment)
    chord, index = tree.query(xyz([row['lat_deg'] for row in pool], [row['lon_deg'] for row in pool]))
    distance = 2 * EARTH_RADIUS_KM * np.arcsin(np.minimum(1, chord/2))
    for row, km, tick in zip(pool, distance, seconds[index], strict=True):
        stratum = STRATA[int(tick >= 21600)] if km <= CORRIDOR_KM else STRATA[2]
        row.update(stratum=stratum, coarse_corridor_distance_km=round(float(km), 3))


def site(key, name, category, lon, lat, source, feature, proof):
    return {
        'id': key, 'name': name, 'kind': 'point', 'lat_deg': round(lat, 6), 'lon_deg': round(lon, 6),
        'altitude_m': 0, 'minimum_elevation_deg': 10, 'maximum_range_m': -1,
        'category': category, 'purpose_ru': PURPOSES[category], 'source': source,
        'source_feature': feature, 'geographic_check': proof,
    }


def worldcover_sites(path, tile, country_shapes, country_names):
    # Read only requested internal DEFLATE blocks at native resolution. Reuse
    # the GeoTIFF metadata reader while keeping allocations far below a full tile.
    Image.MAX_IMAGE_PIXELS = 36_000 * 36_000
    with Image.open(path) as image, path.open('rb') as stream:
        tags = image.tag_v2
        width, height = image.size
        block_x, block_y = tags[322], tags[323]
        sx, sy, _ = tags[33550]
        x0, y0, _, lon0, lat0, _ = tags[33922]
        if (image.size, image.mode, tags[259], tags.get(317, 1), tags.get(277, 1)) != ((36000, 36000), 'P', 8, 1, 1):
            raise ValueError(f'Unexpected WorldCover TIFF encoding: {path}')
        blocks_per_row = (width + block_x - 1) // block_x

        @lru_cache(maxsize=12)
        def block(index):
            stream.seek(tags[324][index])
            data = zlib.decompress(stream.read(tags[325][index]))
            return np.frombuffer(data, np.uint8).reshape((block_y, block_x))

        def pixel(row, col):
            by, dy = divmod(row, block_y)
            bx, dx = divmod(col, block_x)
            return int(block(by * blocks_per_row + bx)[dy, dx])

        for row in range(900, height, 1800):
            for col in range(900, width, 1800):
                code = pixel(row, col)
                if code not in (10, 40):
                    continue
                same = sum(pixel(row + dy, col + dx) == code for dy in range(-4, 5) for dx in range(-4, 5))
                if same < 73:
                    continue
                lon = lon0 + (col + 0.5 - x0) * sx
                lat = lat0 - (row + 0.5 - y0) * sy
                key = f'WC_{tile}_{row:05}_{col:05}'
                label = 'Участок пашни' if code == 40 else 'Участок древесного покрова'
                jurisdiction = country(country_shapes, country_names, Point(lon, lat))
                yield site(key, f'{label}, {jurisdiction}', 'agriculture' if code == 40 else 'forest',
                           lon, lat, 'worldcover', f'{tile}:row={row},column={col}',
                           f'class={code}; same_class_in_9x9={same}/81; native_pixel_center=true')


def country(tree, names, point):
    indices = tree.query(point, predicate='within')
    index = min(indices) if len(indices) else tree.nearest(point)
    return names[index]


def step_along_line(line, spacing_m):
    coordinates = np.asarray(line.coords)
    if len(coordinates) < 2:
        return
    lon, lat = coordinates.T[:2]
    heading, _, length = GEOD.inv(lon[:-1], lat[:-1], lon[1:], lat[1:])
    chainage = np.r_[0, np.cumsum(length)]
    for number, distance in enumerate(np.arange(spacing_m/2, chainage[-1], spacing_m), 1):
        segment = np.searchsorted(chainage, distance, side='right') - 1
        x, y, _ = GEOD.fwd(lon[segment], lat[segment], heading[segment], distance - chainage[segment])
        yield number, round(x, 6), round(y, 6)


def water_sites(vectors):
    for geometry, attrs, oid in vectors:
        name = attrs.get('name') or attrs.get('name_en')
        if not name or 'Bay' in name:
            continue
        geometry = geometry if geometry.is_valid else make_valid(geometry)
        if geometry.geom_type not in ('Polygon', 'MultiPolygon'):
            continue
        # A small inset prevents rounding or a generalized shore from putting
        # a target on land. The recorded distance is to the generalized shore.
        interior = geometry.buffer(-0.02)
        if interior.is_empty:
            continue
        point = interior.representative_point()
        point = Point(round(point.x, 6), round(point.y, 6))
        if not geometry.contains(point):
            continue
        yield site(f'LAKE_{oid:04}', name, 'water', point.x, point.y, 'lakes', str(oid),
                   f'point_in_named_lake=true; angular_shore_clearance_deg={geometry.boundary.distance(point):.5f}')


def coast_sites(vectors, trees, names):
    for geometry, _, oid in vectors:
        lines = [geometry] if geometry.geom_type == 'LineString' else geometry.geoms
        for part, line in enumerate(lines):
            for number, lon, lat in step_along_line(line, 26000):
                if abs(lat) > 75:
                    continue
                point = Point(lon, lat)
                coast_metric = round(float(line.distance(point)), 6)
                if coast_metric > 0.002:
                    continue
                jurisdiction = country(trees, names, point)
                yield site(f'COAST_{oid:04}_{part}_{number:04}', f'Участок морского берега, {jurisdiction}',
                           'coast', lon, lat, 'coastline', f'{oid}/{part}/{number}',
                           f'coastline_planar_distance_deg={coast_metric:.6f}; spacing_m=26000')


def environment_sites(vectors):
    for geometry, attrs, oid in vectors:
        name = attrs['officialna'].strip()
        if not name:
            continue
        valid = geometry if geometry.is_valid else make_valid(geometry)
        if valid.geom_type not in ('Polygon', 'MultiPolygon'):
            continue
        biggest = max(valid.geoms, key=lambda g: g.area) if valid.geom_type == 'MultiPolygon' else valid
        point = biggest.representative_point()
        point = Point(round(point.x, 6), round(point.y, 6))
        if biggest.contains(point):
            yield site(f'RAMSAR_{oid:04}', name, 'environment', point.x, point.y, 'ramsar',
                       f'fid={oid};v_idris={attrs["v_idris"]}', 'inside_published_site_polygon=true')


def make_pool(source_dir, register, environment):
    def layer(key):
        spec = register['vectors'][key]
        return read_vector(source_dir / spec['file'], encoding=spec.get('dbf_encoding', 'utf-8'),
                           excluded_fids=spec.get('excluded_fids', ()))

    nations = [(geom, attrs.get('NAME_LONG') or attrs['ADMIN']) for geom, attrs, _ in layer('countries')]
    tree, nations = STRtree([geom for geom, _ in nations]), [name for _, name in nations]
    pool = list(water_sites(layer('lakes')))
    pool.extend(coast_sites(layer('coastline'), tree, nations))
    pool.extend(environment_sites(layer('ramsar')))
    for tile in register['worldcover']['tiles']:
        print(f'Read WorldCover {tile}', flush=True)
        pattern = register['worldcover']['file_pattern']
        pool.extend(worldcover_sites(source_dir / pattern.format(tile=tile), tile, tree, nations))
    pool = [row for row in pool if not CIVIL_SCOPE_EXCLUSIONS.search(row['name'])]
    for row in pool:
        key = row['source']
        if key == 'worldcover':
            data = register[key]
            tile = row['source_feature'].split(':')[0]
            coordinate_source = data['url_prefix'] + data['file_pattern'].format(tile=tile)
        else:
            data = register['vectors'][key]
            coordinate_source = data['url']
        row.update(coordinate_source=coordinate_source, category_source=data['metadata'], source_version=data['version'])
    assign_strata(pool, environment)
    pool.sort(key=lambda row: row['id'])
    if len(pool) != len({row['id'] for row in pool}):
        raise ValueError('Duplicate geographic feature identifiers')
    return pool


def create_sequence(pool, seed):
    rng = random.Random(seed)
    pool_by_stratum = defaultdict(list)
    for row in pool:
        pool_by_stratum[row['category'], row['stratum']].append(row)
    for candidates in pool_by_stratum.values():
        rng.shuffle(candidates)
    sequence = []
    for _ in range(max(SIZES) // 60):
        block = []
        for category, quota in QUOTAS.items():
            for stratum, count in zip(STRATA, quota, strict=True):
                candidates = pool_by_stratum[category, stratum]
                if len(candidates) < count:
                    raise ValueError(f'Pool shortfall: {category}/{stratum}: need {count}, got {len(candidates)}')
                block.extend(candidates.pop() for _ in range(count))
        rng.shuffle(block)
        values = list(VALUES) * 12
        rng.shuffle(values)
        sequence.extend({**row, 'value': value} for row, value in zip(block, values, strict=True))
    return sequence


def values_variant(sites, mode, seed):
    if mode == 'standard':
        return sites
    if mode == 'equal':
        return [{**row, 'value': 48} for row in sites]
    rng = random.Random(seed + 100_000)
    output = []
    for first in range(0, len(sites), 60):
        block = sites[first:first+60]
        order = sorted(range(60), key=lambda i: (block[i]['category'] not in ('agriculture', 'forest'), rng.random()))
        values = dict(zip(order, sorted([row['value'] for row in block], reverse=True), strict=True))
        output.extend({**row, 'value': values[i]} for i, row in enumerate(block))
    return output


def write_catalogs(out, pool, epoch):
    for seed in SEEDS:
        sequence = create_sequence(pool, seed)
        for size in SIZES:
            dump(out / f'civil_{seed}_{size}.json', {'seed': seed, 'epoch_utc': epoch, 'sites': sequence[:size]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sources', type=Path, help='Directory with stock source files (rebuild the geographic pool)')
    parser.add_argument('--environment', type=Path, help='Nominal 12 h Basilisk orbit_environment.npz')
    parser.add_argument('--pool', required=True, type=Path)
    parser.add_argument('--out', default=CATALOGS, type=Path)
    parser.add_argument('--value-mode', choices=('standard', 'equal', 'concentrated'), default='standard')
    args = parser.parse_args()
    register = read(REGISTER)
    if args.sources is not None:
        if args.environment is None:
            parser.error('--sources requires --environment')
        checksum_sources(args.sources, register)
        if sha256(args.environment) != register['reference']['orbit_environment.npz']:
            raise ValueError('This pool uses the frozen nominal orbit reference')
        with np.load(args.environment) as environment:
            pool = make_pool(args.sources, register, environment)
        dump(args.pool, pool)
    else:
        pool = json.loads(gzip.decompress(args.pool.read_bytes())) if args.pool.suffix == '.gz' else read(args.pool)
    print(Counter((row['category'], row['stratum']) for row in pool), flush=True)
    profile = read(PROFILE)
    if args.value_mode == 'standard':
        write_catalogs(args.out, pool, profile['epoch_utc'])
    else:
        for seed in SEEDS:
            sequence = values_variant(create_sequence(pool, seed), args.value_mode, seed)
            for size in SIZES:
                dump(args.out / f'civil_{seed}_{size}_{args.value_mode}.json',
                     {'seed': seed, 'epoch_utc': profile['epoch_utc'], 'sites': sequence[:size]})


if __name__ == '__main__':
    main()
