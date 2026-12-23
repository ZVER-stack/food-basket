"""Prepare and run an independent FoodAI Telegram bot."""

import argparse
import getpass
import hashlib
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
SOURCES = Path('data/team_sources/2026-12-02')
CATALOG = Path('data/team_catalog_with_verified_card_nutrition.json')
ZONES = SOURCES / 'zones.csv'
GEOJSON = Path('data/zone-inputs/zones.geojson')
DEFAULTS = {
    'LLM_MODE': 'groq',
    'CATALOG_PATH': CATALOG.as_posix(),
    'ZONES_PATH': ZONES.as_posix(),
    'GEOJSON_PATH': GEOJSON.as_posix(),
}


def run(*arguments):
    subprocess.run([sys.executable, *map(str, arguments)], cwd=ROOT, check=True)


def ensure_environment():
    venv = ROOT / '.venv'
    python = venv / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if not python.is_file():
        print('Создаю окружение Python...', flush=True)
        run('-m', 'venv', venv)
    requirements = ROOT / 'requirements.txt'
    fingerprint = hashlib.sha256(requirements.read_bytes()).hexdigest()
    marker = venv / '.foodai_requirements.sha256'
    if not marker.is_file() or marker.read_text(encoding='ascii') != fingerprint:
        print('Устанавливаю зависимости...', flush=True)
        subprocess.run([str(python), '-m', 'pip', 'install', '-r', str(requirements)], cwd=ROOT, check=True)
        marker.write_text(fingerprint, encoding='ascii')
    return python


def configure():
    from dotenv import dotenv_values, set_key

    env_file = ROOT / '.env'
    if not env_file.exists():
        env_file.write_text((ROOT / '.env.example').read_text(encoding='utf-8'), encoding='utf-8')
        for key, value in DEFAULTS.items():
            set_key(str(env_file), key, value, quote_mode='never')
    settings = {**dotenv_values(env_file), **os.environ}
    prompts = {'BOT_TOKEN': 'Токен Telegram-бота (https://t.me/BotFather): '}
    if settings.get('LLM_MODE', 'mock') == 'groq':
        prompts['GROQ_API_KEY'] = 'Ключ Groq (https://console.groq.com/keys): '
    for key, prompt in prompts.items():
        if settings.get(key):
            continue
        if not sys.stdin.isatty():
            raise ValueError(f'Задайте {key} в файле .env и повторите запуск.')
        value = getpass.getpass(prompt).strip()
        if not value or any(char.isspace() for char in value):
            raise ValueError(f'Укажите действительный {key} при следующем запуске.')
        set_key(str(env_file), key, value, quote_mode='always')
        settings[key] = value
        os.environ[key] = value
    return settings


def prepare_catalog(settings):
    requested = {
        'CATALOG_PATH': settings.get('CATALOG_PATH') or 'fixtures/catalog.json',
        'ZONES_PATH': settings.get('ZONES_PATH'),
        'GEOJSON_PATH': settings.get('GEOJSON_PATH'),
    }
    defaults = {'CATALOG_PATH': CATALOG, 'ZONES_PATH': ZONES, 'GEOJSON_PATH': GEOJSON}
    missing = set()
    for name, value in requested.items():
        if not value:
            continue
        path = ROOT / value
        if path.is_file():
            continue
        if path.resolve() != (ROOT / defaults[name]).resolve():
            raise ValueError(f'Файл {name} не найден: {value}. Проверьте путь в .env.')
        missing.add(name)
    if not missing:
        print('Локальные данные уже подготовлены.', flush=True)
        return

    print('Загружаю и проверяю опубликованные каталоги и зоны...', flush=True)
    run('-m', 'foodai.fetch_team_catalogs')
    if 'GEOJSON_PATH' in missing:
        run('-m', 'zipfile', '-e', SOURCES / 'ten_zones_inputs.zip', GEOJSON.parent)
    if 'CATALOG_PATH' in missing:
        print('Собираю общий каталог четырёх магазинов...', flush=True)
        run('-m', 'zipfile', '-e', 'parsers/Samokat10.zip', 'data/source-samokat')
        samokat = 'data/samokat_verified.json'
        combined = 'data/team_catalog_ozon_nutrition_verified.json'
        run('-m', 'foodai.import_catalog', '--format', 'csv', '--source',
            'data/source-samokat/Samokat10/samokat_2026-11-24_arkhipov.csv', '--output', samokat)
        run('-m', 'foodai.import_team_catalogs', '--sources', SOURCES, '--samokat', samokat,
            '--zones', ZONES, '--output', combined)
        temporary = CATALOG.with_suffix('.json.tmp')
        run('-m', 'foodai.enrich_catalog_nutrition', '--input', combined, '--evidence',
            'fixtures/nutrition_card_evidence.json', '--output', temporary)
        (ROOT / temporary).replace(ROOT / CATALOG)
    for name in missing:
        if not (ROOT / defaults[name]).is_file():
            raise ValueError(f'Не удалось подготовить {name}.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--setup-only', action='store_true', help='Подготовить данные без запуска Telegram')
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        parser.error('Для FoodAI нужен Python 3.11 или новее.')
    try:
        python = ensure_environment()
        if Path(sys.prefix).resolve() != (ROOT / '.venv').resolve():
            return subprocess.call([str(python), str(Path(__file__)), *sys.argv[1:]], cwd=ROOT)
        settings = configure()
        prepare_catalog(settings)
        if args.setup_only:
            print('Настройка завершена. Для запуска выполните start_foodai.py.', flush=True)
        else:
            print('FoodAI запускается. Откройте своего бота в Telegram и отправьте /start.', flush=True)
            run('-m', 'foodai.main')
        return 0
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f'Не удалось завершить запуск: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    sys.exit(main())
