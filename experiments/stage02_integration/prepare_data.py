"""Stage just the external inputs required by the Stage 02 F scenario."""

import json
import urllib.request

from experiments.esa_orbit_validation.fetch_auxiliary_data import DATA, SOURCE_MANIFEST, _ensure_group


def main():
    naif = json.loads(SOURCE_MANIFEST.read_text(encoding="utf-8"))["naif_kernels"]
    missing = _ensure_group("NAIF", naif["base_url"], naif["files"], DATA / "spice", False)
    if missing:
        raise SystemExit(f"Missing pinned mission kernels: {missing}")
    path = DATA / "eop" / "finals2000A.all"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen("https://datacenter.iers.org/data/9/finals2000A.all", timeout=60) as response:
            data = response.read()
        temporary = path.with_suffix(".part")
        temporary.write_bytes(data)
        from experiments.esa_orbit_validation.frames import load_eop_table
        load_eop_table(temporary)
        temporary.replace(path)


if __name__ == "__main__":
    main()
