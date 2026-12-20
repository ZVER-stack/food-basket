"""Запуск сценариев агента из терминала."""
import argparse
import asyncio
import json
import os
from pathlib import Path

from .agents.meal_plan import format_recipe, run
from .services.meal_demo_model import DemoModel

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "meal_catalog.json"
FOUR_SERVICES = FIXTURE.with_name("four_services_demo.json")
SCENARIOS = {
    "revision": ["2200 ккал, белка не менее 140 г, до 900 ₽, без рыбы; плита; 1 день",
                 "Убери овсянку"],
    "budget": ["2200 ккал, белка не менее 140 г, до 500 ₽, без рыбы"],
}


def catalog_context(path=None, live=False):
    default = FIXTURE.with_name("retail_msk_center.json") if live else FOUR_SERVICES
    path = Path(path or os.environ.get("MEAL_CATALOG_PATH") or default)
    data = json.loads(path.read_text(encoding="utf-8"))
    context = {
        "demo": data["demo"],
        "products": data["products"],
        "zone_ids": [data["address"]["label"]],
        "storefront_ids": data["address"]["resolved_storefronts"],
    }
    if not live:
        context["model"] = DemoModel(retail=not data["demo"])
    return context


async def _demo(args):
    context = catalog_context(path=args.catalog, live=args.live)
    prompts = args.message or SCENARIOS[args.scenario]
    for prompt in prompts:
        print(f"Вы — {prompt}")
        answer = await run(prompt, context)
        print(f"Агент [{answer['status']}]\n{answer['text']}")
        data = answer["structured"]
        if "recipes" in data:
            context["previous"] = data
            if args.recipes:
                for recipe in data["recipes"]:
                    print(f"\n{format_recipe(recipe)}")
        seen = " → ".join(f"{event['tool']} ({event['status']})" for event in data.get("tool_log", []))
        print(f"\nВызовы инструментов — {seen}\n")
        if answer["status"] == "error":
            return 1
        if not args.message and "recipes" not in data:
            break
    return 0


def main():
    parser = argparse.ArgumentParser(description="Демо FoodAI «Составить рацион»")
    parser.add_argument("--scenario", choices=SCENARIOS, default="revision")
    parser.add_argument("--message", action="append", help="Сообщение; можно передать несколько.")
    parser.add_argument("--recipes", action="store_true")
    parser.add_argument("--live", action="store_true", help="Использовать Groq вместо имитации.")
    parser.add_argument("--catalog", help="Путь к нормализованной выгрузке товаров.")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_demo(args)))


if __name__ == "__main__":
    main()
