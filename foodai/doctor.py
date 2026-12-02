"""Read-only configuration/Telegram diagnostics; never display API credentials."""
import argparse
import asyncio
import json
from pathlib import Path

import httpx
from foodai.config import Settings


async def inspect(network=False):
    settings=Settings.load()
    catalog=Path(settings.catalog_path)
    report={'bot_token_configured': bool(settings.bot_token),
        'groq_key_configured': bool(settings.groq_api_key), 'llm_mode':settings.llm_mode,
        'model':settings.model_name, 'catalog_exists':catalog.is_file(), 'problems':[]}
    if not settings.bot_token:
        report['problems'].append('В локальном .env не задан BOT_TOKEN от владельца бота. Без него Telegram не запускается.')
    if settings.llm_mode=='groq' and not settings.groq_api_key:
        report['problems'].append('Для LLM_MODE=groq нужен GROQ_API_KEY. Офлайн-режим: LLM_MODE=mock.')
    if not catalog.is_file():
        report['problems'].append('Файл CATALOG_PATH не найден. Запускайте из корня проекта и проверьте путь.')
    else:
        try:
            data=json.loads(catalog.read_text(encoding='utf-8-sig'))
            report['demo_catalog']=data.get('demo') is True
            report['catalog_rows']=len(data.get('products',[]))
        except (OSError,ValueError,TypeError,AttributeError):
            report['problems'].append('Не удалось прочитать JSON-каталог.')
    if network and settings.bot_token:
        async with httpx.AsyncClient(timeout=15) as client:
            for method in ('getMe','getWebhookInfo'):
                try:
                    response=await client.get(f'https://api.telegram.org/bot{settings.bot_token}/{method}')
                    data=response.json()
                    if response.status_code!=200 or data.get('ok') is not True:
                        report['problems'].append(f'Telegram {method}: HTTP {response.status_code}; проверьте токен и сеть.')
                        continue
                    if method=='getMe':
                        report['telegram_username']=data['result'].get('username')
                    else:
                        report['webhook_configured']=bool(data['result'].get('url'))
                        report['pending_updates']=data['result'].get('pending_update_count',0)
                        if report['webhook_configured']:
                            report['problems'].append('У бота настроен webhook. Согласуйте с владельцем переход на polling; диагностика его не удаляла.')
                except (httpx.HTTPError,ValueError,KeyError):
                    report['problems'].append('Telegram недоступен или вернул некорректный ответ; проверьте подключение.')
    report['ready']=not report['problems']
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--network',action='store_true',help='Read getMe/getWebhookInfo only; do not consume messages or change webhook')
    args=parser.parse_args()
    print(json.dumps(asyncio.run(inspect(args.network)),ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
