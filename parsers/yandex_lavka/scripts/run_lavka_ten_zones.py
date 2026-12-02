"""Collect catalog prices for the ten supplied zones and export a compact CSV."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.collect_yandex_lavka_city import build_parser, run_collection
from scripts.export_yandex_lavka_city_csv import export


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mapping", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--request-interval", type=float, default=3.0)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.request_interval < 1:
        parser.error("request interval must be at least one second")

    collector_args = build_parser().parse_args([
        "--mapping", str(args.mapping.resolve()),
        "--output-dir", str(args.output_dir.resolve()),
        "--stage", "catalog",
        "--workers", str(max(1, min(args.workers, 8))),
        "--request-interval", str(args.request_interval),
        *(["--resume"] if args.resume else []),
    ])
    database = args.output_dir.resolve() / "city_catalog.sqlite3"
    try:
        summary = run_collection(collector_args)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    finally:
        if database.exists():
            result = export(database, args.csv.resolve(), catalog_only=True)
            print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
