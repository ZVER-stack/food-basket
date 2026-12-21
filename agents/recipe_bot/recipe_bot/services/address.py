from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from recipe_bot.services.catalog import Catalog


@dataclass(frozen=True)
class AddressResolution:
    status: str
    label: str | None
    zone_ids: tuple[str, ...]
    storefront_ids: tuple[str, ...]
    source: str
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "label": self.label,
            "zone_ids": list(self.zone_ids),
            "storefront_ids": list(self.storefront_ids),
            "source": self.source,
            "reason": self.reason,
        }


def resolve_address(
    catalog: Catalog,
    *,
    address: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    resolved_storefronts: Iterable[str] | None = None,
    zone_ids: Iterable[str] | None = None,
) -> AddressResolution:
    """Resolve only verifiable mappings supplied by an adapter or fixture.

    This function deliberately does not map an arbitrary address to the nearest
    storefront. Production geocoders/parsers can pass their verified
    ``resolved_storefronts`` and ``zone_ids`` into the same contract.
    """

    if resolved_storefronts is not None:
        requested = tuple(dict.fromkeys(str(value) for value in resolved_storefronts))
        valid = tuple(value for value in requested if value in catalog.storefront_ids)
        if not valid:
            return AddressResolution(
                "no_data",
                None,
                (),
                (),
                "verified_context",
                "Для адреса не подтверждена ни одна витрина из загруженного каталога.",
            )
        selected_zones = tuple(dict.fromkeys(str(value) for value in (zone_ids or catalog.zone_ids)))
        return AddressResolution(
            "ok", None, selected_zones, valid, "verified_context"
        )

    fixture_label = str(catalog.address.get("label") or "").strip()
    fixture_storefronts = tuple(
        str(value) for value in catalog.address.get("resolved_storefronts", [])
    )
    if fixture_label and address and address.strip().casefold() == fixture_label.casefold():
        valid = tuple(
            value for value in fixture_storefronts if value in catalog.storefront_ids
        )
        return AddressResolution(
            "ok",
            fixture_label,
            tuple(catalog.zone_ids or (fixture_label,)),
            valid,
            "fixture",
        )

    if latitude is not None or longitude is not None:
        reason = (
            "Координаты получены, но в текущем каталоге нет проверяемой таблицы "
            "соответствия координат зонам. Передайте результат адресного адаптера."
        )
    elif not address:
        reason = "Сначала укажите адрес или доступную тестовую зону."
    else:
        reason = (
            "Адрес не сопоставлен с зонами загруженного каталога. "
            "Выберите подтвержденную тестовую зону или передайте результат геокодера."
        )
    return AddressResolution("need_clarification", None, (), (), "unresolved", reason)
