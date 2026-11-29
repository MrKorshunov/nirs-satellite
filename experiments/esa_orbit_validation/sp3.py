"""Small, strict reader for ESA Swarm SP3c position/velocity records."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile
import io


@dataclass(frozen=True)
class SP3State:
    epoch_gps: datetime
    satellite_id: str
    position_m: tuple[float, float, float]
    velocity_m_s: tuple[float, float, float]


@dataclass(frozen=True)
class SP3Product:
    states: tuple[SP3State, ...]
    time_system: str
    product_header: str
    comments: tuple[str, ...]
    member_name: str | None = None

    @property
    def satellite_ids(self) -> tuple[str, ...]:
        return tuple(sorted({state.satellite_id for state in self.states}))


def _epoch_from_line(line: str) -> datetime:
    values = line[1:].split()
    if len(values) < 6:
        raise ValueError(f"Malformed SP3 epoch: {line.rstrip()}")
    year, month, day, hour, minute = map(int, values[:5])
    seconds = float(values[5])
    whole = int(seconds)
    micros = round((seconds - whole) * 1_000_000)
    if micros == 1_000_000:
        whole += 1
        micros = 0
    if whole >= 60:
        raise ValueError("SP3 GPS calendar epoch has an unsupported leap-second label")
    return datetime(year, month, day, hour, minute, whole, micros)


def parse_sp3_text(text: str, *, member_name: str | None = None) -> SP3Product:
    """Read SP3c P/V records. SP3 positions (km) and velocities (dm/s) become SI."""
    header = ""
    time_system = ""
    comments: list[str] = []
    current_epoch: datetime | None = None
    positions: dict[tuple[datetime, str], tuple[float, float, float]] = {}
    velocities: dict[tuple[datetime, str], tuple[float, float, float]] = {}
    saw_end = False

    for line in text.splitlines():
        if line.startswith("#") and not header:
            header = line
        elif line.startswith("%c"):
            tokens = line.split()
            for token in tokens[1:]:
                if token.upper() in {"GPS", "UTC", "TAI", "GAL", "GLO"}:
                    time_system = token.upper()
                    break
        elif line.startswith("/*"):
            comments.append(line[2:].strip())
        elif line.startswith("* "):
            current_epoch = _epoch_from_line(line)
        elif line.startswith("EOF"):
            saw_end = True
            break
        elif line[:1] in {"P", "V"}:
            if current_epoch is None:
                raise ValueError("SP3 position/velocity record appeared before an epoch")
            # SP3 records use fixed 14-character numeric columns. Splitting on
            # whitespace is incorrect when adjacent fields include signs, as in
            # official Swarm V records (e.g. `18454.4335630-10362.1419506`).
            if len(line) < 46:
                raise ValueError(f"Malformed SP3 {line[0]} record: {line.rstrip()}")
            satellite_id = line[1:4].strip().upper()
            if not satellite_id:
                raise ValueError(f"Missing satellite identifier in SP3 {line[0]} record")
            try:
                values = tuple(
                    float(line[start:start + 14].replace("D", "E"))
                    for start in (4, 18, 32)
                )
            except ValueError as exc:
                raise ValueError(f"Non-numeric SP3 {line[0]} record: {line.rstrip()}") from exc
            if not all(value == value and abs(value) != float("inf") for value in values):
                raise ValueError("SP3 record contains a non-finite state component")
            if any(abs(value) >= 999_999.0 for value in values):
                raise ValueError("SP3 record contains the standard unavailable-value sentinel")
            target = positions if line[0] == "P" else velocities
            key = (current_epoch, satellite_id)
            if key in target:
                raise ValueError(f"Duplicate SP3 {line[0]} record for {key}")
            scale = 1000.0 if line[0] == "P" else 0.1
            target[key] = tuple(value * scale for value in values)

    if not header:
        raise ValueError("SP3 product is missing its # header")
    # ESA's catalogue describes SP3c, while the downloaded daily archives
    # carry the valid SP3d `#dV` header. Both versions share these P/V record
    # columns; V in the header declares positions and velocities are present.
    if header[:3] not in {"#cV", "#dV"}:
        raise ValueError(f"Expected SP3c/d position+velocity product header, found {header[:8]!r}")
    if time_system != "GPS":
        raise ValueError(f"Expected GPS time tags in Swarm SP3xCOM, found {time_system}")
    if not positions or not velocities:
        raise ValueError("SP3 product must contain both P position and V velocity records")
    if positions.keys() != velocities.keys():
        missing_v = sorted(positions.keys() - velocities.keys())[:3]
        missing_p = sorted(velocities.keys() - positions.keys())[:3]
        raise ValueError(f"Mismatched SP3 P/V records (missing V={missing_v}, missing P={missing_p})")

    states = tuple(
        SP3State(epoch, sat_id, positions[(epoch, sat_id)], velocities[(epoch, sat_id)])
        for epoch, sat_id in sorted(positions)
    )
    return SP3Product(states, time_system or "GPS (catalogue declaration)", header,
                      tuple(comments), member_name)


def read_sp3(path: Path) -> SP3Product:
    """Read a plain SP3 file or an ESA ZIP holding exactly one SP3 file."""
    path = Path(path)
    if path.suffix.lower() == ".zip":
        with ZipFile(path) as archive:
            members = [name for name in archive.namelist()
                       if not name.endswith("/") and Path(name).suffix.lower() in {".sp3", ".txt"}]
            if len(members) != 1:
                raise ValueError(f"Expected one SP3 file in {path.name}, found {len(members)}")
            with archive.open(members[0]) as stream:
                text = io.TextIOWrapper(stream, encoding="ascii", errors="replace").read()
            return parse_sp3_text(text, member_name=members[0])
    return parse_sp3_text(path.read_text(encoding="ascii", errors="replace"))


def select_satellite(product: SP3Product, spacecraft: str) -> tuple[SP3State, ...]:
    """Require one PRN in a product; caller ties that PRN to ESA's spacecraft label."""
    label = spacecraft.upper()
    if label not in {"A", "B", "C"}:
        raise ValueError("spacecraft must be A, B, or C")
    if len(product.satellite_ids) != 1:
        raise ValueError(f"Expected one Swarm satellite in product, found {product.satellite_ids}")
    states = tuple(state for state in product.states if state.satellite_id == product.satellite_ids[0])
    if len(states) < 2:
        raise ValueError("SP3 product has too few epochs")
    return states


def cadence_gaps(states: tuple[SP3State, ...], expected_s: float = 10.0) -> tuple[tuple[datetime, float], ...]:
    """Return gaps or irregular steps; overlap across separate daily files is not considered."""
    gaps = []
    for first, second in zip(states, states[1:]):
        delta = (second.epoch_gps - first.epoch_gps).total_seconds()
        if abs(delta - expected_s) > 1e-6:
            gaps.append((first.epoch_gps, delta))
    return tuple(gaps)
