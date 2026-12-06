"""Package frozen inputs and replay evidence for independent review."""

import argparse
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from experiments.stage02_integration.run import read, sha256
from .run import RECORDS, check_frozen, write


LOCAL_PREFIX = re.compile(rb"[A-Za-z]:[\\/](?:Users[\\/]|home[\\/])[^\r\n\"]+")


def compact_member(archive, path, root):
    name = path.relative_to(root).as_posix()
    original = path.read_bytes()
    data = original
    if path.suffix in (".json", ".log") and LOCAL_PREFIX.search(data):
        data = LOCAL_PREFIX.sub(b"<local path>", data)
    entry = ZipInfo(name, (2026, 12, 6, 0, 0, 0))
    entry.compress_type = ZIP_DEFLATED
    archive.writestr(entry, data)
    return {"source_sha256": sha256(path), "local_paths_redacted": data != original}


def package(root, out, raw=False):
    frozen = check_frozen(root)
    out.mkdir(parents=True, exist_ok=True)
    evidence = {}
    for name in frozen["scenarios"]:
        base = root / name
        compact = set(base.glob("*.json")) | {base / "geometry.csv.gz"}
        ledger = set()
        for status in sorted(base.glob("*/*/plan_status.json")):
            trial = status.parent
            compact.update(trial.glob("*.json"))
            compact.update(trial.glob("physical.log"))
            metrics = trial / "physical_metrics.json"
            if not metrics.is_file():
                continue
            result = read(metrics)
            if result["physical_status"] != "executed":
                continue
            telemetry = root / result["telemetry_path"]
            if not raw:
                # Keep the empirical event log and summary with the compact
                # reviewer package. Raw time series retain separate hashes.
                compact.update(telemetry / file for file in ("mission03_events.json", "mission03_summary.json"))
            else:
                ledger.update(telemetry / file for file in (*RECORDS, "mission03_groundtrack.csv"))
        path = out / f"{name}.zip"
        with ZipFile(path, "w", compression=ZIP_DEFLATED, compresslevel=5) as archive:
            members = {file.relative_to(root).as_posix(): compact_member(archive, file, root)
                       for file in sorted(compact)}
            for file in sorted(ledger):
                archive.write(file, file.relative_to(root).as_posix())
                members[file.relative_to(root).as_posix()] = {
                    "source_sha256": sha256(file), "local_paths_redacted": False}
        evidence[name] = {"archive": path.name, "archive_sha256": sha256(path), "members": members}
    write(out / "control_manifest.json", {"inputs": frozen, "scenarios": evidence})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--raw", action="store_true", help="include complete raw ledgers for private audit")
    args = parser.parse_args()
    package(args.root.resolve(), args.out.resolve(), args.raw)


if __name__ == "__main__":
    main()
