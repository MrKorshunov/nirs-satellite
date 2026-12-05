"""Run the registered ballistic screening and its offline validation pipeline."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from .frames import load_eop_table, use_eop
from .independent_verification import verify
from .refine import run_refinement
from .refine_fine import run_fine_refinement
from .refine_1p25 import (finalize_reports,
                          run_refinement as run_1p25_refinement)
from .report import write_report
from .run import (DATA, DEFAULT_OUTPUT_BASE, DEFAULT_SELECTION, _read_selection,
                  _run, ensure_eop_file)
from .summarize import summarize
from .window_validation import analyze_windows


def run_full(selection: Path, eop: Path, output: Path | None = None) -> dict:
    selection = selection.resolve()
    if not selection.is_file():
        raise FileNotFoundError(selection)
    _read_selection(selection)
    eop = ensure_eop_file(eop.resolve())
    if output is None:
        output = DEFAULT_OUTPUT_BASE / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = output.resolve()
    print("Stage 1/8: 10 s A–F force-sequence validation", flush=True)
    with use_eop(load_eop_table(eop)):
        base = _run(selection, output, eop, include_extended_forces=True)
    print("Stage 2/8: 5 s refinement for degree 50 and 100", flush=True)
    refine_5 = run_refinement(output, selection, eop)
    print("Stage 3/8: 2.5 s refinement for degree 50 and 100", flush=True)
    refine_2p5 = run_fine_refinement(output, selection, eop)
    print("Stage 4/8: 1.25 s follow-up convergence audit for degree 50", flush=True)
    refine_1p25 = run_1p25_refinement(output, selection, eop)
    print("Stage 5/8: WGS-84 observation and communications windows", flush=True)
    windows = analyze_windows(output)
    print("Stage 6/8: independent two-body analytical verification", flush=True)
    analytical = verify(output, selection, eop)
    print("Stage 7/8: endpoint and full-trajectory summaries", flush=True)
    statistics = summarize(output, selection, eop)
    status_path = output / "status.json"
    status = json.loads(status_path.read_text(encoding="utf-8"))
    status.update({
        "pipeline_status": "completed",
        "refinement_5s": refine_5,
        "refinement_2p5s": refine_2p5,
        "refinement_1p25s": refine_1p25,
        "access_windows": windows,
        "independent_two_body_verification": analytical,
        "statistics": statistics,
    })
    status_path.write_text(json.dumps(status, indent=2, ensure_ascii=False), encoding="utf-8")
    finalize_reports(output)
    print("Stage 8/8: model and run report", flush=True)
    print("Writing compact run report and hashes", flush=True)
    report = write_report(output)
    print(f"Full partial-validation pipeline saved to: {output}", flush=True)
    print(f"Compact report: {report}", flush=True)
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, default=DEFAULT_SELECTION)
    parser.add_argument("--eop", type=Path, default=DATA / "eop" / "finals2000A.all")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        run_full(args.selection, args.eop, args.output)
    except Exception as exc:
        print(f"Full ESA orbit validation stopped: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
