"""Fetch pinned NASA OMNI2 and NAIF kernel inputs for the Swarm experiment."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen


HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
SOURCE_MANIFEST = DATA / "auxiliary_sources.json"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _ensure_group(name: str, base_url: str, files: dict[str, str], destination: Path,
                  check_only: bool) -> list[str]:
    missing_or_invalid = []
    destination.mkdir(parents=True, exist_ok=True)
    for remote_path, expected_hash in files.items():
        target = destination / Path(remote_path).name
        if target.is_file():
            actual_hash = _sha256(target)
            if actual_hash == expected_hash:
                print(f"OK {target.name} {actual_hash}")
                continue
            raise ValueError(
                f"Refusing to overwrite {target}: SHA-256 {actual_hash} does not match "
                f"the pinned value {expected_hash}. Move the file aside and retry."
            )
        if check_only:
            print(f"MISSING {target}")
            missing_or_invalid.append(str(target))
            continue
        url = base_url.rstrip("/") + "/" + remote_path.lstrip("/")
        request = Request(url, headers={"User-Agent": "nirs-satellite-esa-orbit-validation/1.0"})
        partial = target.with_name(target.name + ".part")
        print(f"Downloading {name}: {url}", flush=True)
        digest = hashlib.sha256()
        try:
            with urlopen(request, timeout=120) as response, partial.open("wb") as out:
                while block := response.read(1024 * 1024):
                    out.write(block)
                    digest.update(block)
            actual_hash = digest.hexdigest()
            if actual_hash != expected_hash:
                partial.unlink(missing_ok=True)
                raise ValueError(
                    f"SHA-256 mismatch for {target.name}: got {actual_hash}, "
                    f"expected {expected_hash}"
                )
            os.replace(partial, target)
            print(f"Verified {target.name} {actual_hash}")
        except Exception:
            partial.unlink(missing_ok=True)
            raise
    return missing_or_invalid


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="Only verify the locally staged files; do not access the network")
    args = parser.parse_args(argv)
    manifest = json.loads(SOURCE_MANIFEST.read_text(encoding="utf-8"))
    missing = []
    omni = manifest["nasa_omni"]
    missing.extend(_ensure_group("NASA OMNI2", omni["base_url"], omni["files"],
                                 DATA / "omni", args.check))
    naif = manifest["naif_kernels"]
    missing.extend(_ensure_group("NAIF", naif["base_url"], naif["files"],
                                 DATA / "spice", args.check))
    if missing:
        print(f"{len(missing)} auxiliary files are missing.")
        return 1
    print("All pinned NASA OMNI2 and NAIF inputs are ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
