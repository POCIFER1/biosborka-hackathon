"""Run explicitly against a locally rendered synthetic workload PDF."""
import argparse
import json
import re
from pathlib import Path
from time import perf_counter

from pypdf import PdfReader


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--blocks", type=int, default=200)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    start = perf_counter()
    reader = PdfReader(args.pdf)
    beginnings, endings = [], []
    for page in reader.pages:
        text = page.extract_text()
        beginnings.extend(map(int, re.findall(r"StartBlock(\d+)", text)))
        endings.extend(map(int, re.findall(r"EndBlock(\d+)", text)))
    expected = list(range(args.blocks))
    passed = len(reader.pages) >= 185 and beginnings == expected and endings == expected
    report = {"status": "PASS" if passed else "FAIL", "rendered_pages": len(reader.pages),
              "expected_blocks": args.blocks, "start_markers": beginnings, "end_markers": endings,
              "audit_seconds": perf_counter() - start,
              "visual_layout_review": "NOT_RUN: marker verification is not a visual review"}
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items()
                      if key not in {"start_markers", "end_markers"}}))
    if not passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
