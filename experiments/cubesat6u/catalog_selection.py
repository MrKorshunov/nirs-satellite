"""Select the frozen civil nominal independently of the physical profile RNG."""
from collections import Counter
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CATALOGS = ROOT / "inputs/research/real_target_catalogs"
NOMINAL_CATALOG = CATALOGS / "civil_20260922_240.json"
LEGACY_CATALOG = ROOT / "inputs/research/archive/cubesat6u_catalog.json"
SEEDS = (20260922, 20260923, 20260924, 20260925, 20260926)
SIZES = (60, 120, 240)
CATEGORY_QUOTAS = {"agriculture": 15, "forest": 15, "water": 10, "coast": 10, "environment": 10}
VALUES = (10, 20, 40, 70, 100)


def load_catalog(path, profile, *, allow_legacy=False):
    """Validate a frozen standard catalog before generating opportunities."""
    path = Path(path)
    catalog = json.loads(path.read_text(encoding="utf-8"))
    sites = catalog["sites"]
    size = len(sites)
    if catalog["epoch_utc"] != profile["epoch_utc"]:
        raise ValueError("Catalog epoch differs from the physical profile")
    if allow_legacy:
        if path.resolve() != LEGACY_CATALOG.resolve() or catalog["seed"] != profile["seed"] or size != 60:
            raise ValueError("Expected the archived historical catalog")
    elif catalog["seed"] not in SEEDS or size not in SIZES:
        raise ValueError("Expected a supported civilian sequence of 60, 120 or 240 sites")
    if len({s["id"] for s in sites}) != size or len({(s["lat_deg"], s["lon_deg"]) for s in sites}) != size:
        raise ValueError("Duplicate target identifier or coordinate")
    if any(s["kind"] != "point" or not math.isfinite(s["lat_deg"]) or not math.isfinite(s["lon_deg"])
           or not -90 <= s["lat_deg"] <= 90 or not -180 <= s["lon_deg"] <= 180 for s in sites):
        raise ValueError("Invalid point coordinates or target kind")
    if Counter(s["category"] for s in sites) != {k: v*(size//60) for k, v in CATEGORY_QUOTAS.items()}:
        raise ValueError("Unexpected category distribution")
    if Counter(s["value"] for s in sites) != {v: size//5 for v in VALUES}:
        raise ValueError("Unexpected nominal priority distribution")
    if not allow_legacy and any(not s.get(k) for s in sites for k in (
            "source", "source_feature", "coordinate_source", "category_source", "source_version", "geographic_check")):
        raise ValueError("Missing geographic provenance")
    return catalog
