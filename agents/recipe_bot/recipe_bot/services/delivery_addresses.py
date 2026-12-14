"""Verified demo delivery addresses and their H3 cells."""

import csv
from dataclasses import dataclass
from pathlib import Path

from h3 import latlng_to_cell

from recipe_bot.normalize import normalize_text

H3_RESOLUTION = 7


@dataclass(frozen=True)
class DeliveryAddress:
    address: str
    zone_id: str
    zone_name: str
    h3_index: str


def load_delivery_addresses(path: Path, available_zones: tuple[str, ...]) -> tuple[DeliveryAddress, ...]:
    if not path.is_file():
        return ()
    addresses = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row.get("zone_id") not in available_zones or row.get("address_in_zone", "").casefold() != "true":
                continue
            address = row["address"].strip()
            latitude, longitude = float(row["address_lat"]), float(row["address_lon"])
            if not address or not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                raise ValueError(f"Invalid delivery point for zone {row['zone_id']}")
            addresses.append(DeliveryAddress(
                address, row["zone_id"], row["zone_name"],
                latlng_to_cell(latitude, longitude, H3_RESOLUTION),
            ))
    return tuple(addresses)


def address_key(address: str) -> str:
    return normalize_text(address).removeprefix("москва ")
