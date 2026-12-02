"""Run participant 4's full dialogue offline or with the configured Groq key."""
import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from foodai.application import MODES
from foodai.bootstrap import build
from foodai.config import Settings


async def demo(args):
    settings = Settings.load()
    settings.catalog_path, settings.llm_mode = args.catalog, args.llm
    with TemporaryDirectory() as folder:
        settings.database_path = str(Path(folder) / 'users.sqlite')
        application = build(settings)
        await application.handle(1, args.zone)
        await application.handle(1, MODES['savings'])
        records = []
        inputs = [args.query, 'Подтвердить корзину'] + args.followup
        for text in inputs:
            result = await application.handle(1, text)
            print('Пользователь: ' + text + '\n' + result.text + '\n')
            records.append({'user': text, **result.to_dict()})
        if args.trace:
            path = Path(args.trace)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--query', default='Филе курицы Эталон 1 кг, йогурт Эталон 500 г, творог Эталон 5% 400 г; белок нельзя уменьшать')
    parser.add_argument('--followup', action='append', default=[])
    parser.add_argument('--catalog', default='fixtures/savings_catalog.json')
    parser.add_argument('--llm', choices=('mock', 'groq'), default='mock')
    parser.add_argument('--zone', default='msk_center')
    parser.add_argument('--trace', default='data/savings_demo_trace.json')
    asyncio.run(demo(parser.parse_args()))


if __name__ == '__main__':
    main()
