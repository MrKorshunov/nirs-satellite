"""Historical OMNI space-weather input for the Swarm drag experiment."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import hashlib
import json

import numpy as np


NASA_OMNI_URL = "https://cdaweb.gsfc.nasa.gov/pub/data/omni/low_res_omni/extended/"
AP_WORD = 50 - 1
F107_WORD = 51 - 1


@dataclass(frozen=True)
class HourlyRecord:
    epoch_utc: datetime
    ap: float
    f107: float


class OmniHistory:
    """Parse OMNI2 fixed-column records and expose MSIS 23-input vectors."""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.hourly: dict[datetime, HourlyRecord] = {}
        self.daily_flux: dict[date, float] = {}
        self.source_hashes: dict[str, str] = {}
        files = sorted(self.data_dir.glob("omni2_*.dat"))
        if not files:
            raise FileNotFoundError(f"No NASA OMNI2 annual data files in {self.data_dir}")
        for path in files:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.source_hashes[path.name] = digest
            with path.open("r", encoding="ascii") as stream:
                for line_no, line in enumerate(stream, 1):
                    parts = line.split()
                    if len(parts) < 51:
                        raise ValueError(f"Malformed OMNI record {path.name}:{line_no}")
                    try:
                        year, doy, hour = map(int, parts[:3])
                        ap = float(parts[AP_WORD])
                        f107 = float(parts[F107_WORD])
                    except ValueError as exc:
                        raise ValueError(f"Non-numeric OMNI record {path.name}:{line_no}") from exc
                    stamp = datetime(year, 1, 1, tzinfo=timezone.utc) + timedelta(
                        days=doy - 1, hours=hour)
                    if stamp in self.hourly:
                        raise ValueError(f"Duplicate OMNI timestamp {stamp.isoformat()}")
                    self.hourly[stamp] = HourlyRecord(stamp, ap, f107)
                    if hour == 0:
                        self.daily_flux[stamp.date()] = f107
        if not self.hourly:
            raise ValueError("NASA OMNI annual files contained no valid records")

    @staticmethod
    def _valid(value: float, fill: float = 999.0) -> bool:
        return np.isfinite(value) and value < fill

    def _record(self, stamp: datetime) -> HourlyRecord:
        stamp = stamp.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        try:
            return self.hourly[stamp]
        except KeyError as exc:
            raise ValueError(f"NASA OMNI coverage missing at {stamp.isoformat()}") from exc

    def _daily_ap(self, day: date) -> float:
        values = []
        for hour in range(0, 24, 3):
            stamp = datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc)
            value = self._record(stamp).ap
            if not self._valid(value, 9999.0):
                raise ValueError(f"Invalid OMNI ap at {stamp.isoformat()}: {value}")
            values.append(value)
        return float(np.mean(values))

    def _centered_81day_f107(self, day: date) -> float:
        values = []
        for offset in range(-40, 41):
            target = day + timedelta(days=offset)
            value = self.daily_flux.get(target)
            if value is None or not self._valid(value, 999.0):
                raise ValueError(f"Missing OMNI daily F10.7 for 81-day mean at {target.isoformat()}")
            values.append(value)
        return float(np.mean(values))

    def inputs_at(self, epoch_utc: datetime) -> np.ndarray:
        """Return [Ap24, 20 three-hour Ap bins, F10.7 81-day mean, prior-day F10.7]."""
        if epoch_utc.tzinfo is None:
            raise ValueError("epoch_utc must be timezone-aware")
        utc = epoch_utc.astimezone(timezone.utc)
        hour = utc.replace(minute=0, second=0, microsecond=0)
        current_bin = hour.replace(hour=(hour.hour // 3) * 3)
        daily_ap = self._daily_ap(utc.date())
        history = []
        for back in range(20):
            stamp = current_bin - timedelta(hours=3 * back)
            value = self._record(stamp).ap
            if not self._valid(value, 9999.0):
                raise ValueError(f"Invalid OMNI ap at {stamp.isoformat()}: {value}")
            history.append(value)
        try:
            f107_81 = self._centered_81day_f107(utc.date())
            previous_f107 = self.daily_flux[utc.date() - timedelta(days=1)]
            current_f107 = self.daily_flux[utc.date()]
        except KeyError as exc:
            raise ValueError(f"Missing previous-day F10.7 for {utc.date().isoformat()}") from exc
        if not self._valid(previous_f107) or not self._valid(current_f107):
            raise ValueError(f"Invalid OMNI daily F10.7 around {utc.date().isoformat()}")
        # The Basilisk NRLMSISE input order is ap_24_0, ap_3_0 through
        # ap_3_-57, f107_1944_0, f107_24_-24 (23 messages total).
        result = np.asarray([daily_ap, *history, f107_81, previous_f107], dtype=float)
        if result.shape != (23,) or not np.isfinite(result).all():
            raise RuntimeError("Invalid NRLMSISE space-weather vector")
        return result

    def series(self, utc_epochs: list[datetime]) -> np.ndarray:
        if not utc_epochs:
            raise ValueError("No UTC epochs supplied for space-weather series")
        return np.vstack([self.inputs_at(epoch) for epoch in utc_epochs])

    def write_compact_history(self, path: Path, windows: list[tuple[datetime, datetime]]) -> dict:
        """Write unique UTC hourly inputs spanning 60 h of Ap history and each forecast."""
        rows = {}
        for start, stop in windows:
            first = start.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
            first -= timedelta(hours=60)
            last = stop.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
            cursor = first
            while cursor <= last:
                values = self.inputs_at(cursor)
                rows[cursor] = values
                cursor += timedelta(hours=1)
        path.parent.mkdir(parents=True, exist_ok=True)
        columns = ["utc", "ap_24_0"] + [f"ap_3_{-3*i}" for i in range(20)] + [
            "f107_81day_centered", "f107_previous_day"]
        with path.open("w", newline="", encoding="utf-8") as stream:
            import csv
            writer = csv.writer(stream)
            writer.writerow(columns)
            for stamp, values in sorted(rows.items()):
                writer.writerow([stamp.isoformat().replace("+00:00", "Z"), *values.tolist()])
        metadata = {
            "source": "NASA/SPDF OMNI2 hourly ASCII records",
            "source_url": NASA_OMNI_URL,
            "record_words_1_indexed": {"ap_3h": 50, "f107_daily": 51},
            "derived_f107_81day": "Centered arithmetic mean of 81 daily OMNI F10.7 values (day-40 through day+40)",
            "ap_24_0": "Arithmetic mean of the eight three-hour ap values for the UTC day",
            "ap_history": "Current and previous nineteen three-hour ap records",
            "source_sha256": self.source_hashes,
            "rows": len(rows),
        }
        path.with_suffix(".json").write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
        return metadata
