"""Convert the ten address zones to the collector's delivery-point format."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path


FIELDS = (
    "h3_index", "address", "address_lat", "address_lon",
    "address_in_zone", "okrug", "district",
)


def prepare(source: Path, destination: Path) -> int:
    with source.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"zone_id", *FIELDS[1:]}
        missing = required - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"Missing zone columns: {', '.join(sorted(missing))}")
        zones = list(reader)
    if len(zones) != 10 or len({row["zone_id"] for row in zones}) != 10:
        raise ValueError("Expected exactly ten zones with distinct zone_id values")
    if any(row["address_in_zone"].casefold() != "true" for row in zones):
        raise ValueError("Every delivery address must be inside its zone")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        for zone in zones:
            writer.writerow({
                "h3_index": zone["zone_id"],
                **{field: zone[field] for field in FIELDS[1:]},
            })
    return len(zones)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    print(prepare(args.source, args.destination))


if __name__ == "__main__":
    main()
