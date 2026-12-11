"""Repeat the native data audit on the original evidence for variable-rate replays."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import time
from zipfile import ZipFile

from .collect_comparison import artifact_list, read_api, request
from .nominal import audit_replay, read, write
from .run import load_inputs


MAIN = 48659965274
SOURCE = "571f20182dfc436f657c55e273d36d746a1310ae"
API = f"https://api.github.com/repos/MrKorshunov/nirs-satellite/actions/runs/{MAIN}"
METHODS = ("fifo", "fifo_star", "original_full", "improved_full", "mbh_reduced")


def source_artifact(case, token):
    name = f"final-case-{case}"
    for _ in range(60):
        matches = [item for item in artifact_list(API, token) if item["name"] == name and not item["expired"]]
        if matches:
            [item] = matches
            return item
        run = read_api(API, token)
        if run["status"] == "completed":
            raise ValueError(f"{name} is missing from completed run {MAIN}")
        time.sleep(60)
    raise TimeoutError(f"{name} still missing from run {MAIN}")


def download(item, token, folder):
    digest = hashlib.sha256()
    with tempfile.TemporaryFile() as spool:
        with request(item["archive_download_url"], token) as response:
            while block := response.read(1024 * 1024):
                digest.update(block)
                spool.write(block)
        if f"sha256:{digest.hexdigest()}" != item["digest"] or spool.tell() != item["size_in_bytes"]:
            raise ValueError("Original workflow archive digest or size differs")
        with ZipFile(spool) as archive:
            for name in archive.namelist():
                relative = PurePosixPath(name)
                if relative.is_absolute() or ".." in relative.parts:
                    raise ValueError(f"Untrusted archive path {name}")
                if name == "case.json" or re.fullmatch(r"[a-z_]+_complete\.json", name) or re.match(
                        r"[a-z_]+/attempt_[0-9]+/", name) and not name.endswith("/"):
                    archive.extract(name, folder)


def run_audit(root, case, source_item, output):
    contract = read(root / "case.json")
    if contract["case"]["key"] != case or contract["source_commit"] != SOURCE:
        raise ValueError("Source experimental identity differs")
    output.mkdir(parents=True, exist_ok=True)
    records = []
    for method in METHODS:
        marker = read(root / f"{method}_complete.json")
        if not re.fullmatch(r"attempt_[0-9]+", marker["attempt"]):
            raise ValueError(f"{method}: unexpected attempt marker")
        attempt = root / method / marker["attempt"]
        manifest_bytes = (attempt / "nominal_manifest.json").read_bytes()
        manifest = json.loads(manifest_bytes)
        input_path = attempt / "planner_inputs.json"
        verified_input = hashlib.sha256(input_path.read_bytes()).hexdigest()
        if (hashlib.sha256(manifest_bytes).hexdigest() != marker["manifest_sha256"]
                or verified_input != marker["inputs_sha256"] or manifest["inputs_sha256"] != verified_input
                or manifest["source"]["commit"] != SOURCE):
            raise ValueError(f"{method}: archive manifest checksum differs")
        prior = manifest["methods"][method]
        if prior["mathematical_status"] != "valid" or prior["shared_inputs_sha256"] != verified_input:
            raise ValueError(f"{method}: ineligible original schedule")
        if prior["physical_status"] == "failed" and not prior.get("physical_error", "").startswith(
                "ValueError: Invalid packet debit at "):
            raise ValueError(f"{method}: original failure is unrelated to packet size")

        folder = attempt / method
        inputs = load_inputs(input_path)
        configs = {key: read(attempt / f"{key}_config.json") for key in ("camera", "power", "adcs")}
        camera = configs["camera"]
        if camera["downlink"]["rate_bits_per_s"] != contract["case"]["rate_bps"]:
            raise ValueError(f"{method}: unexpected physical transmission rate")
        mapping = read(folder / "conversion.json")
        corrected = audit_replay(folder, mapping, inputs, configs, prior.get("physical_process_s"))
        if corrected["physical_status"] != "executed":
            raise ValueError(f"{method}: corrected audit detected a violation")
        metrics = {k: v for k, v in prior.items() if k != "physical_error"}
        metrics.update(corrected)
        out = output / method
        out.mkdir(exist_ok=True)
        for name in ("physical_metrics.json", "schedule.json", "conversion.json", "validation.json"):
            (out / name).write_bytes((folder / name).read_bytes())
        provenance = {"source_run": MAIN, "source_sha": SOURCE, "source_artifact_id": source_item["id"],
                      "source_artifact_digest": source_item["digest"], "source_input_sha256": verified_input,
                      "prior_physical_status": prior["physical_status"], "prior_physical_error": prior.get("physical_error"),
                      "packet_bits": camera["downlink"]["packet_bytes"] * 8,
                      "product_bits": camera["capture"]["product_bytes"] * 8,
                      "uses_original_telemetry": True}
        record = {"case": case, "method": method, "metrics": metrics, "repair": provenance}
        write(out / "record.json", record)
        print(json.dumps(record, allow_nan=False), flush=True)
        records.append(record)
    write(output / "attempts.json", records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("rate-1000000-43200", "rate-4000000-43200"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    token = os.environ["GH_TOKEN"]
    archive = source_artifact(args.case, token)
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        download(archive, token, root)
        run_audit(root, args.case, archive, args.output)


if __name__ == "__main__":
    main()
