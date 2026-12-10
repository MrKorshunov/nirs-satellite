"""Draw maps, observation and radio timelines, and orbital distributions."""

import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.lines import Line2D
from matplotlib.ticker import MultipleLocator
import numpy as np
from pyproj import Transformer

from .catalog_access import OUT, load_reference
from .catalog_geo import REGISTER, SEEDS, SIZES, read, read_vector


COLORS = {'agriculture': '#a05f36', 'forest': '#228257', 'water': '#176ab3',
          'coast': '#7538ac', 'environment': '#bd3b69'}
CATEGORIES_RU = {'agriculture': 'Пашня', 'forest': 'Лес', 'water': 'Водоём',
                 'coast': 'Берег', 'environment': 'Угодье'}
AVAILABLE = '#263d4c'
CONTACT = '#db623e'
SAMPLES = ['legacy', *(f'civil_{SEEDS[0]}_{size}' for size in SIZES)]
TITLES = ['Исходный каталог · 60', 'Гражданские заявки · 60',
          'Гражданские заявки · 120', 'Гражданские заявки · 240']


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def figures_path(out, name):
    path = out / 'figures' / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def geometry_parts(layer, scale):
    for geometry, _, _ in read_vector(layer):
        simplified = geometry.simplify(scale, preserve_topology=True)
        if simplified.geom_type.startswith('Multi'):
            yield from simplified.geoms
        else:
            yield simplified


def geographic_maps(out, source, environment, site_rows):
    geo = read(REGISTER)['vectors']
    land = [np.asarray(p.exterior.coords) for p in geometry_parts(source / geo['land']['file'], 0.045)]
    lakes = [np.asarray(p.exterior.coords) for p in geometry_parts(source / geo['lakes']['file'], 0.025)]
    coast = [np.asarray(p.coords) for p in geometry_parts(source / geo['coastline']['file'], 0.045)]
    transformer = Transformer.from_crs(4978, 4979, always_xy=True)
    trajectory = environment['position_fixed_m']
    lon, lat, _ = transformer.transform(*trajectory[::15].T)
    track = np.column_stack((lon, lat))
    jumps = np.abs(np.diff(lon)) < 180
    segments = np.stack((track[:-1], track[1:]), axis=1)
    hours = environment['time_s'][::15][:-1] / 3600
    fig, grid = plt.subplots(2, 2, figsize=(18, 10.1), layout='constrained', sharex=True, sharey=True)
    for axis, catalog, title in zip(grid.flat, SAMPLES, TITLES, strict=True):
        axis.set_facecolor('#e7f2f8')
        axis.add_collection(PolyCollection(land, facecolor='#efeee7', edgecolor='none'))
        axis.add_collection(PolyCollection(lakes, facecolor='#afcddd', edgecolor='none'))
        axis.add_collection(LineCollection(coast, colors='#8a9b9f', linewidths=0.28))
        axis.add_collection(LineCollection(segments[jumps & (hours < 6)], colors='#344650', linewidths=0.55, alpha=.68))
        axis.add_collection(LineCollection(segments[jumps & (hours >= 6)], colors='#647b94', linewidths=0.55,
                                           linestyles='dashed', alpha=.78))
        subset = [r for r in site_rows if r['catalog'] == catalog and r['horizon_h'] == '12']
        for category, color in COLORS.items():
            for yes in (False, True):
                targets = [r for r in subset if r['category'] == category and (r['planner_available'] == 'True') == yes]
                axis.scatter([float(r['lon_deg']) for r in targets], [float(r['lat_deg']) for r in targets],
                             s=24 if catalog.endswith('240') else 32, facecolors=color if yes else 'none',
                             edgecolors=color, linewidths=1.0, alpha=.88, zorder=4)
        axis.scatter(37.46527778, 56.43194444, marker='*', s=95, color=CONTACT,
                     edgecolors='white', linewidths=.6, zorder=5)
        count = sum(r['planner_available'] == 'True' for r in subset)
        axis.set_title(f'{title}  |  доступно за 12 ч: {count}', loc='left', fontweight='bold')
        axis.set(xlim=(-180, 180), ylim=(-85, 85), aspect='equal')
        axis.set_xticks(np.arange(-180, 181, 60))
        axis.set_yticks(np.arange(-60, 61, 30))
        axis.grid(alpha=.22, linestyle=':')
    for axis in grid[-1]:
        axis.set_xlabel('Долгота WGS84, °')
    for axis in grid[:, 0]:
        axis.set_ylabel('Широта WGS84, °')
    handles = [Line2D([], [], marker='o', ls='', color=color, label=CATEGORIES_RU[key]) for key, color in COLORS.items()]
    handles += [Line2D([], [], marker='o', ls='', color=AVAILABLE, label='Есть окно'),
                Line2D([], [], marker='o', ls='', color=AVAILABLE, markerfacecolor='none', label='Нет окна'),
                Line2D([], [], color=AVAILABLE, label='Трасса 0—6 ч'),
                Line2D([], [], color='#647b94', ls='--', label='Трасса 6—12 ч'),
                Line2D([], [], marker='*', ls='', color=CONTACT, label='Станция Орево')]
    fig.legend(handles=handles, loc='outside lower center', ncols=5, frameon=False, title='Подложка Natural Earth, 1:10 млн')
    fig.suptitle('Наземная трасса Basilisk и география заявок', fontsize=19, fontweight='bold')
    fig.savefig(figures_path(out, 'tracks_and_targets.png'), dpi=155)
    plt.close(fig)


def timeline(out, windows, contacts, horizon):
    fig, axes = plt.subplots(4, 1, figsize=(15, 11), layout='constrained', sharex=True)
    for axis, catalog, title in zip(axes, SAMPLES, TITLES, strict=True):
        subset = sorted([row for row in windows if row['catalog'] == catalog and row['horizon_h'] == str(horizon)
                         and row['layer'] == 'planner'], key=lambda row: (int(row['start_s']), row['target_id']))
        order = {key: i for i, key in enumerate(dict.fromkeys(r['target_id'] for r in subset), 1)}
        for row in subset:
            a, b = [int(row[k])/3600 for k in ('start_s', 'end_s')]
            axis.hlines(order[row['target_id']], a, b, color=COLORS[row['category']], linewidth=2.2)
        for row in contacts:
            if row['horizon_h'] == str(horizon) and row['planner_eligible'] == 'True':
                a, b = [int(row[k])/3600 for k in ('start_s', 'end_s')]
                axis.axvspan(a, b, alpha=.13, color=CONTACT)
                axis.hlines(0, a, b, color=CONTACT, linewidth=4)
        if horizon == 12:
            axis.axvline(6, color='#56646d', ls='--', lw=1)
        axis.set_title(f'{title}  |  {len(subset)} окон съёмки, {len(order)} доступных целей', loc='left', fontweight='bold')
        axis.set(xlim=(0, horizon), ylim=(-2, len(order)+2), ylabel='Заявки')
        axis.xaxis.set_major_locator(MultipleLocator(1 if horizon == 12 else .5))
        axis.grid(axis='x', alpha=.25)
    axes[-1].set_xlabel('Часы от 07:45 UTC, 22 сентября 2026 г.')
    handles = [Line2D([], [], color=color, label=CATEGORIES_RU[key]) for key, color in COLORS.items()]
    handles.append(Line2D([], [], color=CONTACT, label='Связь · Орево'))
    fig.legend(handles=handles, loc='outside lower center', ncols=6, frameon=False)
    fig.suptitle(f'Допустимые окна съёмки и связи · {horizon} ч', fontsize=19, fontweight='bold')
    fig.savefig(figures_path(out, f'windows_{horizon}h.png'), dpi=155)
    plt.close(fig)


def distributions(out, summary):
    fig, axes = plt.subplots(2, 2, figsize=(14, 8), layout='constrained', sharex='row')
    colors = ('#414c59', '#9252a1', '#2d8e86', '#2e64a1')
    for column, horizon in enumerate((6, 12)):
        by_orbit, duration = axes[:, column]
        cases = {r['catalog']: r for r in summary if r['horizon_h'] == horizon}
        ids = sorted({int(k) for name in SAMPLES for k in cases[name]['windows_by_orbit']})
        for idx, (name, title, color) in enumerate(zip(SAMPLES, TITLES, colors, strict=True)):
            c = cases[name]
            by_orbit.bar(np.array(ids)+(idx-1.5)*.19, [c['windows_by_orbit'].get(str(j),0) for j in ids],
                         width=.18, color=color, label=title)
            histogram = c['duration_histogram_s']
            values = [int(value) for value, count in histogram.items() for _ in range(count)]
            duration.hist(values, bins=np.arange(0, 161, 10), histtype='step', linewidth=2, color=color, label=title)
        by_orbit.set(title=f'Окна по виткам · {horizon} ч', xlabel='Номер витка', ylabel='Окна, шт.')
        by_orbit.xaxis.set_major_locator(MultipleLocator(1))
        duration.set(title=f'Длительность окон · {horizon} ч', xlabel='Длительность, с', ylabel='Окна, шт.')
        for axis in (by_orbit, duration):
            axis.grid(axis='y', alpha=.22)
    axes[0, 0].legend(frameon=False, fontsize=9)
    fig.savefig(figures_path(out, 'orbit_and_duration.png'), dpi=155)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--sources', type=Path, required=True)
    parser.add_argument('--out', type=Path, default=OUT)
    args = parser.parse_args()
    environment, _ = load_reference(args.reference)
    geographic_maps(args.out, args.sources, environment, rows(args.out / 'target_access.csv'))
    observation = rows(args.out / 'windows.csv')
    contacts = rows(args.out / 'contact_windows.csv')
    for horizon in (6, 12):
        timeline(args.out, observation, contacts, horizon)
    distributions(args.out, read(args.out / 'access_summary.json')['cases'])


if __name__ == '__main__':
    main()
