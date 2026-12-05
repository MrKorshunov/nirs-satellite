"""Validated conversion of an ICGEM gravity field to Basilisk's local format."""
from __future__ import annotations

import gzip
import hashlib
from pathlib import Path


HERE = Path(__file__).resolve().parent
GGM05G_SOURCE = HERE / "gravity" / "GGM05G.ICGEM.gz"
DERIVED_DIR = HERE / "data" / "raw" / "derived_gravity"
EXPECTED_MU_M3_S2 = 3.986004415e14
EXPECTED_RADIUS_M = 6_378_136.3


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def _number(value: str) -> float:
    return float(value.replace("D", "E").replace("d", "e"))


def build_ggm05g_basilisk_file(max_degree: int) -> tuple[Path, dict[str, object]]:
    """Convert a fully-normalized, zero-tide GGM05G subset for Basilisk.

    Basilisk's local gravity format stores coefficients in CSV-like rows. The
    conversion preserves the source GM, reference radius, C/S values and formal
    coefficient sigmas, and rejects incompatible normalization/tide metadata.
    """
    if max_degree < 2 or max_degree > 100:
        raise ValueError("GGM05G validation degree must be between 2 and 100")
    if not GGM05G_SOURCE.is_file():
        raise FileNotFoundError(
            f"Missing official GGM05G coefficients: {GGM05G_SOURCE}; see gravity/README.md"
        )

    headers: dict[str, str] = {}
    coefficients: list[tuple[int, int, float, float, float, float]] = []
    with gzip.open(GGM05G_SOURCE, "rt", encoding="ascii", errors="strict") as stream:
        for line in stream:
            fields = line.split()
            if not fields:
                continue
            if fields[0] == "end_of_head":
                break
            if len(fields) >= 2 and fields[0] in {
                "earth_gravity_constant", "radius", "max_degree", "norm", "tide_system"
            }:
                headers[fields[0]] = fields[1]
        for line in stream:
            fields = line.split()
            if len(fields) < 7 or fields[0] != "gfc":
                continue
            degree, order = int(fields[1]), int(fields[2])
            if degree > max_degree or order > max_degree:
                continue
            coefficients.append((degree, order, *(_number(x) for x in fields[3:7])))

    if headers.get("norm") != "fully_normalized":
        raise ValueError(f"Expected fully-normalized GGM05G; got {headers.get('norm')!r}")
    if headers.get("tide_system") != "zero_tide":
        raise ValueError(f"Expected zero-tide GGM05G; got {headers.get('tide_system')!r}")
    if int(headers.get("max_degree", "0")) < max_degree:
        raise ValueError("GGM05G source does not contain the requested degree")
    mu = _number(headers["earth_gravity_constant"])
    radius = _number(headers["radius"])
    if abs(mu - EXPECTED_MU_M3_S2) > 1e-3:
        raise ValueError(f"Unexpected GGM05G GM: {mu}")
    if abs(radius - EXPECTED_RADIUS_M) > 1e-6:
        raise ValueError(f"Unexpected GGM05G reference radius: {radius}")
    expected_count = (max_degree + 1) * (max_degree + 2) // 2
    if len(coefficients) != expected_count:
        raise ValueError(
            f"Incomplete degree/order {max_degree} field: {len(coefficients)} of {expected_count} coefficients"
        )

    DERIVED_DIR.mkdir(parents=True, exist_ok=True)
    output = DERIVED_DIR / f"GGM05G-degree-{max_degree:03d}.txt"
    lines = [f"{radius:.10E}, {mu:.10E}, 7.2921150E-5, {max_degree}, {max_degree}, 1, 0.0, 0.0\n"]
    lines.extend(
        f"{degree:5d}, {order:5d}, {c: .12E}, {s: .12E}, {sigma_c: .5E}, {sigma_s: .5E}\n"
        for degree, order, c, s, sigma_c, sigma_s in coefficients
    )
    output.write_text("".join(lines), encoding="ascii", newline="\n")
    metadata: dict[str, object] = {
        "name": "CSR GGM05G",
        "source": "https://download.csr.utexas.edu/pub/grace/GGM05/GGM05G.ICGEM.gz",
        "source_sha256": sha256(GGM05G_SOURCE),
        "converted_sha256": sha256(output),
        "degree": max_degree,
        "order": max_degree,
        "gm_m3_s2": mu,
        "reference_radius_m": radius,
        "normalization": headers["norm"],
        "tide_system": headers["tide_system"],
        "coefficient_count": len(coefficients),
    }
    return output, metadata
