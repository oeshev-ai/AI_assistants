# Память

> Вынесено из README без изменений. Обзор и быстрый старт — в [README](../README.md).

## Память

Долговременные факты о пользователе: короткие предпочтения, роль, проекты, ограничения. Правило «один факт = один атрибут» и разобранные примеры — в [гайде разметки](ATTRIBUTE_RUBRIC.md). Они общие для всех персон этого пользователя (скоуп — Telegram `user_id`) и не пишутся в историю темы. В пассивный блок попадают pin-факты: явные и из диалога. Диалог вне pin в этот блок не попадает; путь к нему — `search_memory`. При сбое базы или эмбеддинга ответ всё равно уходит, просто без блока.

Файлы (PDF с текстовым слоем, DOCX, текст, готовая расшифровка, фото и скан без текстового слоя) попадают в память только по кнопке «Сохранить в память» под ответом бота. Кнопка ставится, пока файл не больше `MEMORY_FILE_MAX_MB` (20 МБ) — потолок Telegram getFile. Значение выше 20 приводится к 20 и пишется в лог; выше кнопки нет. Фото сохраняется как описание, скан — постранично, не больше `MEMORY_VISION_MAX_PAGES`. Поиск по ним — инструмент `search_memory`, который модель вызывает сама; куски файлов в промпт сами не подмешиваются. На карточке готового файла кнопка «Выделить факты» (`MEMORY_FILE_FACTS_ENABLED`) один раз читает содержимое и пишет знания документа, не атрибуты владельца; при ингесте это само не происходит. Пассивный document-блок держит около пяти фактов при бюджете 200 токенов. Полное знание документа — через `search_memory`. Удаление файла снимает его факты. «Забудь всё» удаляет и факты, и файлы, и объекты в бакете. Сбой разбора помечает файл как failed и не останавливает чат. Прерванный разбор (воркер упал или задача зависла дольше `ARQ_JOB_TIMEOUT`) часовой `memory_stale_task` помечает `interrupted` — файл можно прислать повторно. Экран «Память» открывается из хаба настроек, не с нижней клавиатуры («Персоны» / «Темы»), и показывает вкладку «Сводка»: только счётчики, без текстов. В меню команд бота `/memory` и `/remember` нет — доступ через «Память» в `/settings` и кнопку «Запомни». Автоочистка снимает протухшие факты из диалога и из файлов, старые замещённые факты диалога и файлов, failed-файлы и сироты в бакете старше суток. Явные факты, в том числе уже заменённые через «Запомни», и готовые файлы остаются до «Забудь всё». Фраза «Запомни:» в чате пишет явный факт.

Выключить: `MEMORY_ENABLED=0`. Тогда бот не открывает Postgres, кнопки «Память» нет. Профиль `memory` в этом режиме не нужен.

Включить на Compose: в `.env` задать `MEMORY_ENABLED=1` и `POSTGRES_PASSWORD`, затем

```bash
docker compose --profile memory up -d --build
```

`MEMORY_DB_URL` собирает entrypoint из хоста `postgres` и пароля (символы пароля кодируются). Пустой пароль при `ENVIRONMENT=production` и включённой памяти останавливает процесс. Порт Postgres наружу не публикуется. Контейнер свой, не общий с ботом MAX.

Снимок (профиль `backup`, каталог `./backups/postgres`, файлы `memory-*.dump`, 7 дней):

```bash
docker compose --profile memory --profile backup run --rm pg-backup
```

Восстановление в ту же базу `memory` (контейнер postgres должен быть запущен):

```bash
docker compose --profile memory exec -T postgres \
  pg_restore -U postgres -d memory --clean --if-exists \
  < ./backups/postgres/memory-STAMP.dump
```

Без Docker:

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
docker compose up -d redis
python -m app.bot
```

`python bot.py` делает то же самое. Локальный Redis без пароля: `REDIS_URL=redis://127.0.0.1:6379/0`. Пустой `REDIS_URL` вне production оставляет персоны и темы в памяти процесса.

Тесты и статика (так же, как CI на `main`):

```bash
ruff check .
ruff format --check .
mypy app bot.py worker.py --ignore-missing-imports
pytest tests/ -v
```

`mypy` смотрит `app`, `bot.py` и `worker.py` — тот же набор, что в CI. Каталог `tests/` не входит: тестовые двойники не сходятся со стабами redis-py 5.

`requirements.in` и `requirements-prod.in` задают диапазоны. `requirements.txt` и `requirements-prod.txt` — lock pip-compile: у каждого пакета версия `==` и хеши, общие пакеты совпадают. CI и образ ставят lock, не диапазоны. Образ берёт `requirements-prod.txt` (без pytest, ruff и mypy) и ffmpeg, процесс внутри контейнера идёт не от root.

Пересобирайте lock **в Linux** (как CI): на Windows `pip-compile` иначе дописывает `colorama` через pytest и другие `# via`-аннотации, и шаг `diff` в CI падает. В `requirements.in` `colorama` указан явно, чтобы пакет не выпадал из lock на Linux. Команда:

```bash
docker run --rm -v "$PWD:/src" -w /src python:3.11-slim bash -c '
  python -m venv /tmp/lock
  /tmp/lock/bin/pip install -q --upgrade pip
  /tmp/lock/bin/pip install -q pip-tools==7.7.0
  /tmp/lock/bin/pip-compile --quiet --no-strip-extras --generate-hashes --output-file=requirements-prod.txt requirements-prod.in
  /tmp/lock/bin/pip-compile --quiet --constraint=requirements-prod.txt --no-strip-extras --generate-hashes --output-file=requirements.txt requirements.in
'
```

У `pip-tools` 7.7.0 нет флага `--check`: CI ставит ту же версию, гоняет те же две команды и сравнивает **пины и хеши** (строки `# via` отбрасывает — они отличаются на Windows и Linux). Запуск бота в Docker lock не пересобирает: в git должен лежать lock после команды выше.

