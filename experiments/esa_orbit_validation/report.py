"""Create compact, source-linked reports for an ESA Swarm orbit run."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def write_report(results: Path) -> dict:
    results = results.resolve()
    manifest_path = results / "run_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    limits = json.loads((HERE / "protocol_extended.json").read_text(encoding="utf-8"))
    horizon_limits = limits["screening_targets"]["p95_3d_position_error_m"]
    grouped: dict[tuple[str, str], list[float]] = {}
    dates: dict[tuple[str, str], set[str]] = {}
    metrics = _read_csv(results / "metrics.csv")
    for row in metrics:
        if float(row["step_s"]) != 10.0:
            continue
        key = (row["model"], row["horizon"])
        grouped.setdefault(key, []).append(abs(float(row["position_error_3d_m"])))
        dates.setdefault(key, set()).add(row["gps_epoch"][:10])

    summary_rows = []
    for (model, horizon), values in sorted(grouped.items()):
        limit = horizon_limits.get(horizon)
        p95 = float(np.percentile(values, 95))
        summary_rows.append({
            "model": model, "horizon": horizon, "forecast_count": len(values),
            "date_clusters": len(dates[(model, horizon)]),
            "position_mean_m": float(np.mean(values)),
            "position_median_m": float(np.median(values)),
            "position_rmse_m": float(np.sqrt(np.mean(np.square(values)))),
            "position_p95_m": p95, "position_max_m": float(np.max(values)),
            "preregistered_limit_m": "" if limit is None else limit,
            "passed_limit": "" if limit is None else str(p95 <= limit).lower(),
        })
    table_path = results / "model_horizon_summary.csv"
    with table_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(summary_rows[0]))
        writer.writeheader()
        writer.writerows(summary_rows)
    by_key = {(row["model"], row["horizon"]): row for row in summary_rows}

    models = [
        ("Точечная масса", "point_mass"), ("J2-only", "j2_only"),
        ("GGM05G 10×10", "ggm05g_10"), ("GGM05G 20×20", "ggm05g_20"),
        ("GGM05G 50×50", "ggm05g_50"), ("GGM05G 100×100", "ggm05g_100"),
        ("GGM05G-50 + drag", "ggm05g_50_drag"),
        ("+ Солнце/Луна", "ggm05g_50_drag_3body"),
        ("+ SRP/затмения", "ggm05g_50_drag_3body_srp"),
    ]
    model_table = [
        "| Модель | Виток, м | 6 ч, м | 12 ч, м | 24 ч, м |",
        "|---|---:|---:|---:|---:|",
    ]
    for label, model in models:
        vals = [by_key[(model, h)]["position_p95_m"]
                for h in ("one_orbit", "21600s", "43200s", "86400s")]
        model_table.append(f"| {label} | " + " | ".join(f"{v:,.3f}" for v in vals) + " |")

    performance = _read_csv(results / "performance.csv")
    perf: dict[tuple[str, str], list[dict[str, str]]] = {}
    for row in performance:
        if float(row["forecast_horizon_s"]) == 86_400.0:
            perf.setdefault((row["model"], row["step_s"]), []).append(row)
    perf_lines = [
        "| Модель | Шаг, с | Медиана времени 24 ч, с | Максимум, с | Медианный real-time factor |",
        "|---|---:|---:|---:|---:|",
    ]
    for (model, step), rows in sorted(perf.items()):
        seconds = [float(row["runtime_wall_s"]) for row in rows]
        ratios = [float(row["simulation_to_real_time_ratio"]) for row in rows]
        perf_lines.append(
            f"| {model} | {float(step):g} | {np.median(seconds):.3f} | "
            f"{max(seconds):.3f} | {np.median(ratios):,.0f}× |"
        )

    force_rows = _read_csv(results / "force_diagnostics.csv")
    force_lines = []
    for model, label in (
        ("ggm05g_50_drag", "Drag"),
        ("ggm05g_50_drag_3body", "Drag + third bodies"),
        ("ggm05g_50_drag_3body_srp", "Drag + third bodies + SRP"),
    ):
        rows = [row for row in force_rows if row["model"] == model]
        if not rows:
            continue

        def mean(field: str) -> float | None:
            values = [float(row[field]) for row in rows if row.get(field)]
            return float(np.mean(values)) if values else None

        density, drag_force = mean("neutral_density_mean_kg_m3"), mean("drag_force_body_mean_n")
        srp_force, illumination = mean("srp_force_mean_n"), mean("solar_visible_fraction_mean")
        force_lines.append(
            f"| {label} | {'' if density is None else f'{density:.3e}'} | "
            f"{'' if drag_force is None else f'{drag_force:.3e}'} | "
            f"{'' if srp_force is None else f'{srp_force:.3e}'} | "
            f"{'' if illumination is None else f'{illumination:.3f}'} |"
        )

    windows = _read_csv(results / "access_window_model_summary.csv")
    window_models = {"ggm05g_50", "ggm05g_50_drag", "ggm05g_50_drag_3body",
                     "ggm05g_50_drag_3body_srp"}
    window_rows = [row for row in windows if row["model"] in window_models]
    window_lines = [
        "| Модель / тип / объект | IoU окон | p95 границы, с | Потерянных | Ложных |",
        "|---|---:|---:|---:|---:|",
    ]
    for row in window_rows:
        window_lines.append(
            f"| {row['model']} / {row['site_type']} {row['site_id']} | "
            f"{float(row['weighted_window_iou']):.6f} | {float(row['boundary_p95_s']):.3f} | "
            f"{row['lost_windows']} | {row['false_windows']} |"
        )

    analytical = json.loads((results / "independent_two_body_verification.json").read_text(encoding="utf-8"))
    fine = json.loads((results / "step_refinement_2p5s_vs_1p25s_summary.json").read_text(encoding="utf-8"))
    selected = manifest["selected_intervals"]
    source_counts = {
        "forecasts": len(selected),
        "boundary_pairs": sum(bool(row.get("boundary_sp3_file")) for row in selected),
    }
    spice_sun = max((float(row["sun_spice_position_delta_m"]) for row in force_rows
                     if row.get("sun_spice_position_delta_m")), default=float("nan"))
    spice_moon = max((float(row["moon_spice_position_delta_m"]) for row in force_rows
                      if row.get("moon_spice_position_delta_m")), default=float("nan"))
    memory_mb = None
    memory_path = results / "process_memory_samples.csv"
    if memory_path.is_file():
        samples = _read_csv(memory_path)
        if samples:
            memory_mb = max(int(row["working_set_bytes"]) for row in samples) / 1e6
    memory_text = "не измерен" if memory_mb is None else f"{memory_mb:.1f} МБ"
    clusters = max((row["date_clusters"] for row in summary_rows), default=0)
    best = "ggm05g_50_drag_3body_srp"
    pos12 = by_key[(best, "43200s")]["position_p95_m"]
    pos24 = by_key[(best, "86400s")]["position_p95_m"]

    content = f"""# Расширенный результат ESA Swarm — 29.11.2026

Рассчитаны автономные прогнозы до 24 часов по {source_counts['forecasts']} интервалам
ESA COM/VAL с {source_counts['boundary_pairs']} суточными граничными парами. Выборка
содержит {clusters} близких временных кластеров; A/C коррелированы, независимого
итогового holdout нет. Каждый прогноз стартует один раз, без коррекции по последующим
состояниям ESA. COM — высокоточная оценка орбиты, но не абсолютная истина.

## p95 ошибки положения в конечной точке

Pooled p95 по выбранным прогнозам; траекторные отсчёты и временные эпохи внутри
каждого прогноза коррелированы и не трактуются как независимые реализации.

{chr(10).join(model_table)}

Полная таблица горизонтов, средних, медиан, RMSE и максимумов: `model_horizon_summary.csv`.
Горизонт 3600 с зарегистрирован, но не вошёл в endpoint-выгрузку; он не добавлялся
постфактум.

## Последовательный вклад сил

| Добавление | Средняя плотность, кг/м³ | Средняя сила drag, Н | Средняя сила SRP, Н | Средняя доля освещения |
|---|---:|---:|---:|---:|
{chr(10).join(force_lines)}

Drag использует NRLMSISE-00 с историческими NASA OMNI Ap/F10.7 и прокси Swarm:
масса 468 кг, площадь 0,7 м², Cd=1,0. Ориентационно-зависимая геометрия не задана.
Эти параметры не переносятся в Mission 05. SRP использует площадь 0,7 м², массу
468 кг, Cr=1,3 и дисковую модель умбры/полутени. Сверка Basilisk SpiceInterface
с прямым CSPICE запросом на DE430 дала максимальные позиционные различия
{spice_sun:.3f} м для Солнца и {spice_moon:.3f} м для Луны; это согласование
эфемериды, а не независимая валидация полной орбитальной модели.

## Чувствительность шага и независимая проверка

Сравнение GGM05G-50 при 2,5 и 1,25 с прошло {fine['passed']}/{fine['comparisons']}
проверок; максимум изменения конечной позиции за 24 ч —
{fine['rows_by_horizon']['86400s']['max_position_change_m']:.3f} м. Это отдельная
проверка сходимости, зарегистрированная до её результата. Ранее неуспешные
10→5→2,5 с проверки сохранены.

Независимый универсально-переменный аналитический Kepler solver против Basilisk
point-mass на 9 интервалах: максимум конечной ошибки {analytical['max_position_endpoint_m']:.3f} м
и {analytical['max_velocity_endpoint_m_s']:.6f} м/с. GMAT/Orekit не были доступны.

## Окна наблюдения и связи

Окна сравнивались для одинаковых WGS84 условий с 10-секундными рядами ESA и
линейной интерполяцией границ. Сводка по GGM50 и последовательным добавлениям сил:

{chr(10).join(window_lines)}

Координаты двух целей и станции взяты из синтетических входов Mission 05. Это
проверка чувствительности геометрических окон; она не моделирует камеру,
радиоаппаратуру, погоду, ориентацию, питание, память или гарантированное выполнение.

## Производительность

Медиана/максимум времени и медианный real-time factor рассчитаны по девяти 24-часовым
прогонам каждого варианта; `state_history_bytes` не является памятью всего процесса.
Пиковый RSS по внешней выборке процесса: {memory_text}.

{chr(10).join(perf_lines)}

## Решение для суточного планирования

Ни одна конфигурация не прошла зарегистрированный ориентир 24 ч (p95 ≤ 500 м).
Для полной последовательности GGM05G-50 + drag + Sun/Moon + SRP p95 составляет
{pos12:.3f} м на 12 ч и {pos24:.3f} м на 24 ч. 6- и 12-часовые ориентиры могут
выполняться, но это не подтверждает суточный автономный прогноз. 72 ч не запускались,
поскольку 24-часовой отбор не пройден и суточная контрольная ESA-граница для 72 ч
не выбрана. Баллистическая конфигурация Mission 05 не менялась.

Доступ к ESA DISS не предоставил дополнительные продукты; текущие 9 прогнозов
распределены по трём датам, и A/C коррелированы. Поэтому p95 — диагностическая
оценка на ограниченной выборке, не статистическая гарантия. Манёвры не
реконструировались; границы VAL проверены по заголовкам. Никаких утверждений о
полной валидации спутника нет.

## Артефакты и воспроизводимость

`run_manifest.json` содержит источники и SHA-256 выбранных ESA COM/VAL архивов,
суточных граничных архивов, модели GGM05G, EOP, SPICE и исторических OMNI-файлов.
Полные `trajectory.csv` и `subtrack.csv` хранятся локально; Git содержит компактные
сводки, графики, протоколы и хеши.
"""
    (results / "RESULTS.md").write_text(content, encoding="utf-8")

    status_path = results / "status.json"
    if status_path.is_file():
        status = json.loads(status_path.read_text(encoding="utf-8"))
        status["output_directory"] = str(results)
        status["compact_report"] = "RESULTS.md"
        status_path.write_text(json.dumps(status, indent=2, ensure_ascii=False), encoding="utf-8")

    manifest["outputs"] = sorted(path.name for path in results.iterdir() if path.is_file())
    source_manifest_path = HERE / "data" / "auxiliary_sources.json"
    source_manifest = json.loads(source_manifest_path.read_text(encoding="utf-8"))
    manifest["auxiliary_source_manifest_sha256"] = _sha256(source_manifest_path)
    spice_hashes = {}
    for name, expected_hash in source_manifest["naif_kernels"]["files"].items():
        filename = Path(name).name
        observed_hash = _sha256(HERE / "data" / "spice" / filename)
        if observed_hash != expected_hash:
            raise ValueError(f"NAIF input {filename} does not match the pinned SHA-256")
        spice_hashes[filename] = observed_hash
    manifest["spice_source"] = {
        "source": "NAIF generic kernels, DE430 and supporting text kernels",
        "base_url": source_manifest["naif_kernels"]["base_url"],
        "source_sha256": spice_hashes,
    }
    correction = HERE / "protocol_effectors_correction.json"
    if correction.is_file():
        manifest["protocol_effectors_correction_sha256"] = _sha256(correction)
    manifest["limitations"] = [
        "Partial physical validation only; the full Mission 05 spacecraft is not validated against ESA.",
        "Swarm drag/SRP proxy parameters are not an identified physical configuration of Swarm and are not transferred to Mission 05.",
        "Only three close GPST date clusters are available; A/C are correlated and there is no independent final holdout.",
        "ESA DISS did not provide additional daily products; maneuvers are not reconstructed and boundary VAL was checked by header.",
        "SP3xCOM is an estimated reference orbit with its own uncertainty, not absolute truth.",
        "Window analysis uses synthetic Mission 05 target/station coordinates and linear interpolation of 10-second source data.",
        "The registered 3600-second horizon is absent from the exported endpoint metrics.",
        "72-hour validation was not run because no model met the 24-hour screen and no matching third-day boundary was selected.",
    ]
    manifest["post_run_analyses"] = {
        "window_validation": "Completed for synthetic WGS84 target/station geometry; see access_window_model_summary.csv.",
        "independent_two_body": "Completed with an independent universal-variable Kepler solver; limited to point-mass gravity.",
        "degree_50_1p25s_refinement": "Completed for 9 intervals; see step_refinement_2p5s_vs_1p25s_summary.json.",
        "independent_software": "GMAT/Orekit were unavailable; same-kernel direct CSPICE ephemeris checks and independent analytical two-body verification were completed.",
        "model_horizon_summary_sha256": _sha256(table_path),
        "results_report_sha256": _sha256(results / "RESULTS.md"),
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    analysis_path = results / "analysis_manifest.json"
    if analysis_path.is_file():
        analysis = json.loads(analysis_path.read_text(encoding="utf-8"))
        analysis["model_horizon_summary_sha256"] = _sha256(table_path)
        analysis["results_report_sha256"] = _sha256(results / "RESULTS.md")
        analysis["run_manifest_sha256_after_report"] = _sha256(manifest_path)
        analysis_path.write_text(json.dumps(analysis, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"summary_rows": len(summary_rows), "outputs": len(manifest["outputs"]),
            "model_horizon_summary_sha256": _sha256(table_path)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(write_report(args.results), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
