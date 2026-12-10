"""Download the accepted CI archives and verify their exact ZIP digests."""
import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import time
from urllib.request import Request, urlopen
from zipfile import ZipFile


def preserve(manifest, destination, token):
    destination.mkdir(parents=True, exist_ok=True)
    records = []
    for item in manifest["artifacts"]:
        target = destination / (item["name"] + ".zip")
        temporary = target.with_suffix(".download")
        expected = item["digest"].removeprefix("sha256:")
        if not target.exists():
            request = Request(item["archive_download_url"])
            # Authentication belongs only to api.github.com, never its redirect.
            request.add_unredirected_header("Authorization", f"Bearer {token}")
            for retry in range(3):
                try:
                    with urlopen(request, timeout=60) as response, temporary.open("wb") as stream:
                        shutil.copyfileobj(response, stream)
                    break
                except OSError:
                    if retry == 2:
                        raise
                    time.sleep(2 ** retry)
            with temporary.open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
            if digest != expected or temporary.stat().st_size != item["size_in_bytes"]:
                raise ValueError(f"{item['name']}: ZIP size or SHA-256 differs")
            temporary.replace(target)
        with target.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        if digest != expected or target.stat().st_size != item["size_in_bytes"]:
            raise ValueError(f"{item['name']}: existing ZIP size or SHA-256 differs")
        with ZipFile(target) as archive:
            invalid = archive.testzip()
            if invalid is not None:
                raise ValueError(f"{item['name']}: archive member fails integrity check")
        records.append({"id": item["id"], "name": target.name, "sha256": digest,
                        "bytes": target.stat().st_size})
        print(f"Verified {target.name}: {digest}", flush=True)
    (destination / "checksums.json").write_text(
        json.dumps({"tested_sha": manifest["tested_sha"], "workflow_run": manifest["workflow_run"],
                    "artifacts": records}, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    preserve(manifest, args.output, os.environ["GH_TOKEN"])


if __name__ == "__main__":
    main()
