# AI Assistants — ассистент для Telegram

> Бот, который отвечает вместо менеджера: понимает живой текст, помнит клиента, работает с документами, фото и голосом. Не конструктор — код на вашем сервере.

![CI](https://github.com/oeshev-ai/AI_assistants/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.11-blue)
![aiogram](https://img.shields.io/badge/aiogram-3.x-blue)
![License](https://img.shields.io/badge/license-MIT-green)

**Демо:** [@assistenti_ai_bot](https://t.me/assistenti_ai_bot) · **Скриншоты:** [docs/screenshots](docs/screenshots) · **Версии для других площадок:** [MAX](https://github.com/oeshev-ai/AI_assistants_MAX) · [VK](https://github.com/oeshev-ai/AI_assistants_VK)

![демо](docs/screenshots/demo.gif)    ![память](docs/screenshots/memory.gif)

## Задача

Менеджеры отвечают на одни и те же вопросы, ночью и в выходные заявки ждут до утра. Кнопочный бот «нажмите 1» не понимает свободный вопрос, не помнит клиента со вчерашнего дня и не работает с документами.

## Решение

- **Диалог со стримингом и function calling.** Модель сама решает, когда позвать инструмент: погода, курсы валют, веб-поиск (Tavily), генерация и правка картинок, короткое видео, расшифровка и озвучка.
- **Персоны и темы.** 10 готовых ролей (помощник, разработчик, копирайтер, аналитик документов…), у каждой свой промпт, модели и голос. Внутри персоны — темы со своей историей.
- **Долговременная память.** Факты о пользователе и разобранные файлы (PDF, DOCX, текст, сканы) в Postgres + pgvector. Поиск по смыслу инструментом `search_memory`, а не подмешиванием всего в промпт.
- **Голос и медиа.** Входящее голосовое до 10 минут распознаётся, ответ озвучивается по режиму персоны. Фото и PDF разбирает vision, альбом сначала оценивает дешёвый роутер.
- **Большие файлы.** Всё, что не проходит лимит Telegram, загружается по одноразовой HTTPS-ссылке прямо в Object Storage, дальше бот сам делает STT.
- **Демо-доступ.** Посторонний может запросить короткий pass: TTL, лимит сообщений, без медиа и памяти. Allowlist в production остаётся обязательным. Подробности — [docs/DEMO.md](docs/DEMO.md).

## Результат

- Ответ клиенту за 5 секунд, круглосуточно, без участия оператора.
- Стоимость каждого диалога видна в метриках: расход по типам вызовов, провайдерам и моделям.
- Тяжёлые задачи (картинки, TTS, STT, ингест файлов) считает воркер — чат не блокируется.
- Прод-контур: CI, образ по SHA, деплой по SSH, health/ready, бэкапы Redis и Postgres.

## Чем отличается инженерно

- **Деньги под контролем.** Сумма резервируется в Redis до платного вызова и закрывается фактической ценой после. Дневные потолки, скользящие окна для текста и медиа, два отдельных token bucket для генерации и правки картинок.
- **Отказоустойчивость.** Circuit breaker и ровно один fallback на запасного провайдера; ошибки 4xx не ретраятся и не жгут бюджет.
- **Два Redis с разными политиками.** Состояние — `volatile-ttl`, очередь — `noeviction`: волна медиа не выселяет лимиты, бюджеты и FSM.
- **Fail-fast в production.** Пустой allowlist, нулевые бюджеты, недоступный Redis или Postgres — процесс не стартует, а не работает «на памяти процесса».
- **Наблюдаемость.** Prometheus-метрики, JSON-логи structlog, Sentry без id пользователя и чата, пароли вырезаются из логов.

## Быстрый старт

```bash
cp .env.example .env      # TELEGRAM_BOT_TOKEN, POLZA_API_KEY, PROXYAPI_API_KEY
docker compose up -d --build
```

Для Compose дополнительно: `TELEGRAM_ALLOWED_USER_IDS` и `LLM_USER_DAILY_BUDGET_USD`.
Очередь — `docker compose --profile arq up -d --build`, память — `--profile memory` (нужен `POSTGRES_PASSWORD`).

Проверка: `GET /live`, `GET /ready`, метрики на `/metrics`. Подробности — [docs/DEPLOY.md](docs/DEPLOY.md).

## Как устроен

```
app/bot/      handlers по доменам, screens — клавиатуры и тексты
app/llm/      клиенты провайдеров, модели, медиа, tools
app/media/    большие загрузки, ffmpeg, проверка сигнатур
app/storage/  персоны, темы, история, сессии upload, S3
app/infra/    бюджет, лимиты, breaker, метрики, health, очередь
bot.py        точка входа бота        worker.py  точка входа arq
```

Хендлер → активная персона и тема → LLM-клиент → провайдер. Чат живёт в процессе бота, медиа — в воркере.

## Документация

| Файл | Содержание |
| --- | --- |
| [docs/PROVIDERS.md](docs/PROVIDERS.md) | Провайдеры, fallback, каталог моделей, нюансы картинок/аудио/видео |
| [docs/LIMITS.md](docs/LIMITS.md) | Учёт стоимости, бюджеты, лимиты, power users |
| [docs/MEMORY.md](docs/MEMORY.md) | Факты и файлы, ингест, cron очистки, «Забудь всё» |
| [docs/DEMO.md](docs/DEMO.md) | Демо-доступ по кнопке: TTL, лимиты, бюджет, отказ |
| [docs/DEPLOY.md](docs/DEPLOY.md) | CI, публикация образа, деплой по SSH, откат, требования к хосту |
| [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md) | Метрики, алерты, разбор инцидентов |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | Бэкапы и восстановление Redis/Postgres |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Осознанный scope: граф памяти, источники названий, масштабирование, порт тура |

## Тесты и CI

```bash
ruff check . && ruff format --check .
mypy app bot.py worker.py --ignore-missing-imports
pytest tests/ -v
```

CI на push и PR в `main`: сверка lock-файлов с `.in`, линтеры, типы, тесты, сборка образа. После зелёного CI — публикация в ghcr и деплой проверенного SHA.

## Ограничения

- Один процесс бота; горизонтальное масштабирование требует выноса альбомного debounce и FSM.
- Фильтр инъекций в промпт — эвристика, а не граница доступа; граница — allowlist.
- Память — плоский набор фактов и фрагментов файлов с поиском по смыслу; явных связей между сущностями нет. Вопросы-объединения модель собирает из найденного сама. Граф связей — [roadmap](docs/ROADMAP.md#граф-памяти-entities--edges), не дефект.

## Roadmap

Что осознанно не делаем сейчас и при каком триггере начнём — [docs/ROADMAP.md](docs/ROADMAP.md).

## Контакт

Telegram: [@OEShevchenko](https://t.me/OEShevchenko) · Email: oeshevip@yandex.ru