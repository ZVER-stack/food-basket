"""Shared, deterministic FoodAI services used by all agents."""

from .address import AddressResolution, resolve_address
from .catalog import Catalog
from .nutrition import calculate_nutrition
from .pricing import calculate_baskets, calculate_deficits, compare_stores

__all__ = [
    "AddressResolution",
    "Catalog",
    "calculate_baskets",
    "calculate_deficits",
    "calculate_nutrition",
    "compare_stores",
    "resolve_address",
]
