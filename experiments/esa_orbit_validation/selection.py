"""Lightweight selection and ESA input helpers shared by offline analysis."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

import numpy as np

from .geometry import hermite_state


HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
DEFAULT_SELECTION = DATA / "selection.json"
SPACECRAFT = ("A", "B", "C")


def _safe_data_path(raw: str, base: Path) -> Path:
    path = (base / raw).resolve()
    if not path.is_relative_to(DATA.resolve()):
        raise ValueError(f"Data path must stay under {DATA}: {raw}")
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def _read_selection(path: Path) -> tuple[list[dict], dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("status") != "ready":
        raise RuntimeError(
            f"Selection file status is {payload.get('status')!r}; fill data/selection.json "
            "after downloading and screening official ESA SP3xCOM_2_ and SP3xVAL_2_ products."
        )
    entries = [dict(row) for row in payload.get("intervals", [])]
    if not isinstance(entries, list) or not entries:
        raise ValueError("Selection file must contain an intervals array")
    for entry in entries:
        for key in ("spacecraft", "sp3_file", "quality_file", "boundary_sp3_file",
                    "boundary_quality_file", "gps_epoch", "quality_decision", "quality_notes",
                    "boundary_quality_decision", "boundary_quality_notes"):
            if not entry.get(key):
                raise ValueError(f"Each interval must specify {key}")
        if entry["spacecraft"] not in SPACECRAFT:
            raise ValueError(f"Unknown Swarm spacecraft: {entry['spacecraft']}")
        if entry["quality_decision"] != "accepted":
            raise ValueError("Every interval must have an accepted SP3xVAL_2_ quality review")
        if entry["boundary_quality_decision"] != "accepted_header_screen":
            raise ValueError("Every 24 h boundary must have an accepted ESA VAL header screen")
        entry["gps_epoch_dt"] = datetime.fromisoformat(entry["gps_epoch"])
        if entry["gps_epoch_dt"].tzinfo is not None:
            raise ValueError("gps_epoch must be an offset-free GPST calendar label")
    for sc in SPACECRAFT:
        rows = [entry for entry in entries if entry["spacecraft"] == sc]
        unique_days = {entry["gps_epoch_dt"].date() for entry in rows}
        if len(rows) != 3 or len(unique_days) != 3:
            raise ValueError(f"Protocol v1 requires exactly 3 accepted Swarm-{sc} epochs on distinct days")
    if len(entries) != 9:
        raise ValueError("Protocol v1 requires exactly 9 intervals (three per Swarm spacecraft)")
    return entries, payload


def _state_at(times: np.ndarray, positions: np.ndarray, velocities: np.ndarray,
              epoch_s: float) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    if epoch_s < times[0] - 1e-8 or epoch_s > times[-1] + 1e-8:
        raise ValueError(f"Simulation sample does not bracket t={epoch_s:g} s")
    index = int(np.searchsorted(times, epoch_s, side="right") - 1)
    index = max(0, min(index, len(times) - 2))
    t0, t1 = float(times[index]), float(times[index + 1])
    return hermite_state(
        epoch_s, t0, tuple(positions[index]), tuple(velocities[index]),
        t1, tuple(positions[index + 1]), tuple(velocities[index + 1]),
    )
