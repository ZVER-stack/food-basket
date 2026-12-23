# Food Basket

## Как самостоятельно запустить и использовать FoodAI

Готовый общий бот доступен в Telegram: [@foodai_basket_10zones_231126_bot](https://t.me/foodai_basket_10zones_231126_bot), пока запущен обслуживающий его процесс. В нём четыре агента и каталоги Ozon Fresh, Самоката, ВкусВилла и Яндекс Лавки для десяти зон Москвы.

Чтобы запустить собственный экземпляр на компьютере или сервере, понадобятся Git, Python 3.11 или новее, интернет и несколько гигабайт свободного места для репозитория и каталогов.

### 1. Получите код и установите зависимости

```bash
git clone https://github.com/ZVER-stack/food-basket.git
cd food-basket
python -m venv .venv
```

В Windows PowerShell активируйте окружение командой `.\.venv\Scripts\Activate.ps1`. Если активация недоступна, используйте `.\.venv\Scripts\python.exe` вместо `python` в последующих командах. На macOS и Linux используйте `python3` при создании окружения и `source .venv/bin/activate` для активации.

```bash
python -m pip install -r requirements.txt
```

### 2. Получите каталоги и полигоны десяти зон

Выполните из корня репозитория. Скачиваются опубликованные выгрузки команды с проверкой SHA-256, затем локально собирается общий каталог. Первый запуск занимает время и требует загрузки примерно 217 МБ исходных данных.

```bash
python -m foodai.fetch_team_catalogs
python -m zipfile -e parsers/Samokat10.zip data/source-samokat
python -m zipfile -e data/team_sources/2026-12-02/ten_zones_inputs.zip data/zone-inputs
python -m foodai.import_catalog --format csv --source data/source-samokat/Samokat10/samokat_2026-11-24_arkhipov.csv --output data/samokat_verified.json
python -m foodai.import_team_catalogs --sources data/team_sources/2026-12-02 --samokat data/samokat_verified.json --zones data/team_sources/2026-12-02/zones.csv --output data/team_catalog_ozon_nutrition_verified.json
python -m foodai.enrich_catalog_nutrition --input data/team_catalog_ozon_nutrition_verified.json --evidence fixtures/nutrition_card_evidence.json --output data/team_catalog_with_verified_card_nutrition.json
```

Исходные выгрузки и правила расчёта описаны в [DATA_SOURCES_AGENT4.md](DATA_SOURCES_AGENT4.md). Повторный запуск парсеров магазинов для подготовки каталога не нужен.

### 3. Настройте собственные ключи

1. В Telegram откройте [@BotFather](https://t.me/BotFather), отправьте `/newbot`, выберите имя и уникальный username. Скопируйте выданный токен своего бота.
2. Создайте API-ключ в [консоли Groq](https://console.groq.com/keys).
3. Скопируйте `.env.example` в файл `.env` в корне проекта. Заполните следующие параметры, подставив свои ключи.

```dotenv
BOT_TOKEN=ваш_токен_от_BotFather
GROQ_API_KEY=ваш_ключ_Groq
LLM_MODE=groq
MODEL_NAME=openai/gpt-oss-120b
CATALOG_PATH=data/team_catalog_with_verified_card_nutrition.json
ZONES_PATH=data/team_sources/2026-12-02/zones.csv
GEOJSON_PATH=data/zone-inputs/zones.geojson
DATABASE_PATH=data/users.sqlite
```

Остальные параметры из `.env.example` оставьте по умолчанию. Файл `.env` и `data/` исключены из Git, ключи никому передавать не требуется. У каждого отдельно запущенного Telegram-бота должен быть свой токен, чтобы экземпляры не конкурировали за получение сообщений.

### 4. Запустите общий бот

```bash
python -m foodai.main
```

Оставьте процесс запущенным. Откройте в Telegram бота, которого зарегистрировали у BotFather, и отправьте `/start`. Для постоянной работы запустите ту же команду на сервере. Чтобы установить новые изменения команды, остановите процесс, выполните `git pull`, при необходимости снова установите зависимости и запустите бот. Персональные настройки и сохранённые диалоги лежат в локальной SQLite.

### 5. Как пользоваться ботом

- Укажите адрес в Москве, например «Москворечье 2 к2», или отправьте геопозицию. Бот определит одну из десяти зон.
- **Где купить дешевле?** — «Литр молока, 10 яиц, килограмм гречки». Можно уточнять количество, марку и фасовку.
- **Составить рацион** — «До 1900 ккал, белка не менее 120 г, бюджет 1300 ₽, без рыбы». После расчёта можно открыть рецепты или написать «Убери овсянку».
- **Что приготовить?** — «Дома 200 г риса и 2 яйца. Что приготовить на 2 порции?» Бот предложит рецепт и рассчитает недостающие продукты.
- **Сэкономить на покупках** — выберите магазин, отправьте скриншот корзины с названиями, количествами и ценами, подтвердите распознавание и выберите режим экономии.

Для изменения адреса и переключения между агентами используйте меню. Для проверки логики без Telegram и Groq можно выполнить `python -m pytest -q tests`.

---

[FoodAI — первый агент и Telegram-бот](README_FOODAI.md) — установка, офлайн-демонстрация, интеграция команды и работа с десятью зонами.

[FoodAI — агент экономии и расчёт корзин](README_AGENT4.md) — часть участника №4: замены с проверкой КБЖУ, целые упаковки, ограничения и демонстрация без ключей.

[FoodAI — агент по рецептам и докупке](agents/recipe_bot/README.md) — самостоятельный Telegram-бот для проверки рецептов, запасов и цен в витринах.

Исходники парсеров размещаются отдельно в каталоге `parsers/`.

- [Яндекс Лавка](parsers/yandex_lavka/README.md) — поиск товаров, расчёт корзины, сбор каталогов по складам и экспорт данных.

Для установки и запуска парсера Лавки перейдите в `parsers/yandex_lavka/` и следуйте его README.

- [Ozon Fresh](parsers/ozon_fresh/README.md) — сбор каталога, цены и характеристики. [Актуальная выгрузка10зон от2декабря, SQLite и карты](parsers/ozon_fresh/DATA.md); старые выгрузки удалены.

- [Самокат](parsers/samokat_parser/README.md) — сбор каталога продуктов по 201 H3-зоне, выгрузка цен и характеристик в CSV, возобновление сбора с сохранённой точки.

Для установки и запуска парсера Самоката перейдите в `parsers/samokat_parser/` и следуйте его README.

- [ВкусВилл](parsers/vkusvill/README.md) — асинхронный сбор каталога по H3-зонам: цены, наличие с остатком, описание, состав и КБЖУ; отчёт на КП2 за 10 ноября 2026 года.

Для установки и запуска парсера ВкусВилла перейдите в `parsers/vkusvill/` и следуйте его README.

## Meal Planner Agent

[Документация агента планирования питания](README_MEAL.md)
