from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from recipe_bot.agents.cook import run


def main() -> None:
    parser = argparse.ArgumentParser(description="Offline demo for FoodAI agent 3")
    parser.add_argument(
        "text",
        nargs="?",
        default="Дома 3 яйца. На 2 порции, до 20 минут, без духовки.",
    )
    parser.add_argument(
        "--catalog",
        default=str(Path(__file__).resolve().parents[1] / "fixtures" / "test_catalog.json"),
    )
    parser.add_argument("--address", default="TEST_ZONE")
    args = parser.parse_args()
    result = asyncio.run(
        run(
            args.text,
            {"catalog_path": args.catalog, "address": args.address, "user_id": "demo"},
        )
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
