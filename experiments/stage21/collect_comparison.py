"""Verify and collect comparison results without rerunning the experiments."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.request import Request, urlopen
from zipfile import ZipFile

from .comparison import study_cases


SOLAR_SUMMARIES = {"nominal_solar_wh", "derated_solar_wh"}


def request(url, token):
    req = Request(url)
    req.add_unredirected_header("Authorization", f"Bearer {token}")
    req.add_unredirected_header("Accept", "application/vnd.github+json")
    return urlopen(req, timeout=90)


def read_api(url, token):
    for retry in range(3):
        try:
            with request(url, token) as stream:
                return json.load(stream)
        except OSError:
            if retry == 2:
                raise
            time.sleep(2**retry)


def artifact_list(base, token):
    found = {}
    for page in range(1, 21):
        data = read_api(f"{base}/artifacts?per_page=100&page={page}", token)
        items = data["artifacts"]
        found.update((str(r["id"]), r) for r in items)
        if len(items) < 100:
            return list(found.values())
    raise RuntimeError("Too many artifacts for the documented comparison")


def governing_input(raw):
    """Keep inputs and budgets exact except diagnostic sums unused by the planner."""
    data = json.loads(raw)
    for key in SOLAR_SUMMARIES:
        data["power_budget"].pop(key, None)
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
                          .encode()).hexdigest()


def json_member(archive, path):
    return json.loads(archive.read(path))


def collect(item, token, source_sha, folder):
    with tempfile.TemporaryFile() as spool:
        h = hashlib.sha256()
        for retry in range(3):
            try:
                spool.seek(0)
                spool.truncate()
                h = hashlib.sha256()
                with request(item["archive_download_url"], token) as stream:
                    while block := stream.read(1024 * 1024):
                        spool.write(block)
                        h.update(block)
                break
            except OSError:
                if retry == 2:
                    raise
                time.sleep(2**retry)
        if (spool.tell() != item["size_in_bytes"] or
                f"sha256:{h.hexdigest()}" != item["digest"]):
            raise ValueError(f"{item['name']}: unexpected outer ZIP digest")
        with ZipFile(spool) as z:
            files = set(z.namelist())
            config = json_member(z, "case.json")
            case = config["case"]["key"]
            if config["source_commit"] != source_sha:
                raise ValueError(f"{case}: unexpected commit in experimental contract")
            gathered = []
            for name in sorted(files):
                if not re.fullmatch(r"[a-z_]+/attempt_\d+/nominal_manifest\.json", name):
                    continue
                prefix = name.removesuffix("/nominal_manifest.json")
                group = prefix.split("/", 1)[0]
                completed = group + "_complete.json"
                if completed not in files:
                    continue
                marker = json_member(z, completed)
                if marker["attempt"] != prefix.rsplit("/", 1)[1]:
                    continue
                manifest_bytes = z.read(name)
                raw_input = z.read(prefix + "/planner_inputs.json")
                manifest = json.loads(manifest_bytes)
                raw_sha = hashlib.sha256(raw_input).hexdigest()
                if (manifest["source"]["commit"] != source_sha or manifest["inputs_sha256"] != raw_sha
                        or marker["manifest_sha256"] != hashlib.sha256(manifest_bytes).hexdigest()
                        or marker["inputs_sha256"] != raw_sha):
                    raise ValueError(f"{case}/{group}: inconsistent manifest or input")
                math_sha = governing_input(raw_input)
                target = folder / item["name"] / prefix
                target.mkdir(parents=True, exist_ok=True)
                for member in files:
                    if not member.startswith(prefix + "/"):
                        continue
                    relative = Path(member.removeprefix(prefix + "/"))
                    if (relative.suffix != ".json" or "physical" in relative.parts
                            or relative.is_absolute() or ".." in relative.parts):
                        continue
                    output = target / relative
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_bytes(z.read(member))
                for method, row in manifest["methods"].items():
                    if row["shared_inputs_sha256"] != raw_sha:
                        raise ValueError(f"{case}/{method}: method input differs from manifest")
                    gathered.append({"case": case, "method": method, "metrics": row,
                                     "mathematical_input_sha256": math_sha, "artifact": item["name"],
                                     "artifact_id": item["id"], "source": manifest["source"],
                                     "energy_budget": manifest["energy"]})
            return gathered


def gather(base, state, token, source_sha, destination):
    artifacts = [a for a in artifact_list(base, token)
                 if a["name"].startswith(("final-nominal-", "final-case-")) and not a["expired"]]
    archive_index = [{k: a[k] for k in ("id", "name", "digest", "size_in_bytes", "expires_at")}
                     for a in artifacts]
    records = []
    failures = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = [pool.submit(collect, a, token, source_sha, destination / "compact") for a in artifacts]
        for future, item in zip(tasks, artifacts, strict=True):
            try:
                records.extend(future.result())
            except (OSError, KeyError, ValueError) as error:
                failures.append({"artifact": item["name"], "error": str(error)})
    evidence = {}
    raw_hashes = {}
    duplicates = []
    cases = study_cases()
    expected = {(c.key, m) for c in cases.values() for m in c.methods}
    for record in records:
        key = (record["case"], record["method"])
        if key in evidence:
            duplicates.append(key)
        evidence[key] = record
        raw_hashes.setdefault(record["case"], set()).add(record["mathematical_input_sha256"])
    divergent = sorted(case for case, hashes in raw_hashes.items() if len(hashes) != 1)
    missing = sorted(expected - evidence.keys())
    unexpected = sorted(evidence.keys() - expected)
    status = {"source_run": state["id"], "source_sha": source_sha, "source_status": state["status"],
              "source_conclusion": state["conclusion"], "attempts_expected": len(expected),
              "attempts_observed": len(evidence), "missing": missing, "unexpected": unexpected,
              "divergent_cases": divergent, "duplicates": duplicates, "errors": failures,
              "archives": archive_index}
    for filename, values in (("attempts.json", list(evidence.values())), ("status.json", status)):
        (destination / filename).write_text(json.dumps(values, indent=2, allow_nan=False) + "\n",
                                           encoding="utf-8")
    with (destination / "attempts.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["case", "method", "status", "Z", "physical_status", "input_sha256", "artifact"])
        for (case, method), row in sorted(evidence.items()):
            m = row["metrics"]
            writer.writerow([case, method, m["mathematical_status"], m.get("objective"), m["physical_status"],
                             row["mathematical_input_sha256"], row["artifact"]])
    print(json.dumps({k: v for k, v in status.items() if k != "archives"}), flush=True)
    if any((missing, unexpected, divergent, duplicates, failures)):
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--run", type=int, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--wait-minutes", type=int, default=285)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    token = os.environ["GH_TOKEN"]
    base = f"https://api.github.com/repos/{args.repository}/actions/runs/{args.run}"
    deadline = time.monotonic() + 60 * args.wait_minutes
    while True:
        state = read_api(base, token)
        if state["head_sha"] != args.sha:
            raise ValueError("Comparison run SHA differs from the declared one")
        if state["status"] == "completed" or time.monotonic() >= deadline:
            break
        time.sleep(60)
    args.output.mkdir(parents=True, exist_ok=True)
    gather(base, state, token, args.sha, args.output)


if __name__ == "__main__":
    main()
