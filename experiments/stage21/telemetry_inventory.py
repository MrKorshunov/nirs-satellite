"""Inventory original second-by-second files without substituting replays."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from experiments.stage02_integration.run import read, sha256
from .run import RECORDS, write
from .verify import safe_member, unpack_evidence


def inventory(evidence, report, raw=None):
    rows = read(report / "comparison.json")
    published = read(evidence / "control_manifest.json")
    mapping = {}
    with TemporaryDirectory() as work:
        root = Path(work)
        unpack_evidence(evidence, root)
        for row in rows:
            case, method, seconds = row["scenario"], row["method"], row["budget_s"]
            folder = root / case / str(seconds) / method
            record = read(folder / "physical_metrics.json")
            run = mapping.setdefault(
                row["data_path"], {"scenario": case, "source_directory": f"results/stage21/{row['data_path']}",
                                   "primary": None, "plans": [], "files": {}})
            plan = {"method": method, "budget_s": seconds}
            run["plans"].append(plan)
            if record["independent_run"]:
                run["primary"] = plan
            for name in RECORDS:
                digest = record["raw_sha256"][name]
                compact = published["scenarios"][case]["members"].get(f"{row['data_path']}/{name}")
                file = safe_member(raw, f"{row['data_path']}/{name}") if raw else None
                present = file is not None and file.is_file()
                available = present and sha256(file) == digest
                run["files"][name] = {
                    "source_sha256": digest, "verified_original_available": bool(available),
                    "original_size_bytes": file.stat().st_size if available else None,
                    "hash_mismatch": bool(present and not available),
                    "compact_archive_member": compact is not None,
                    "compact_local_paths_redacted": compact["local_paths_redacted"] if compact else None,
                }
    archives = {}
    for case, record in published["scenarios"].items():
        file = evidence / record["archive"]
        archives[case] = {"filename": file.name, "size_bytes": file.stat().st_size,
                          "sha256": sha256(file), "members": len(record["members"])}
    return {"compact_archives": archives, "replays": mapping, "replays_total": len(mapping),
            "complete_original_replays_verified": sum(
                all(item["verified_original_available"] for item in run["files"].values())
                for run in mapping.values()),
            "recovery": "Use the original results/stage21 directory from the host of the original series. "
                        "Verify SHA-256 before packaging. A new reconstruction must keep separate provenance."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--raw", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    write(args.out, inventory(args.evidence, args.report, args.raw))


if __name__ == "__main__":
    main()
