# Демо-доступ

> Самообслуживаемый ограниченный доступ для постороннего аккаунта. Allowlist в production остаётся обязательным: pass — дополнительный путь, не замена.

## Как это работает

1. Посторонний пишет боту и получает отказ с кнопкой «Демо-доступ».
2. Кнопка выдаёт временный pass: TTL и счётчик сообщений в Redis состояния.
3. Тур — витрина: экраны открываются, мутации останавливаются до хендлера.
4. Чат при нулевой квоте отдаёт готовый пример тем же стримом правок, без вызова модели.
5. Pass истекает по TTL ключа. Повторная выдача тому же id — после cooldown.

Лид (id, username, площадка, время) уходит в `DEMO_LEAD_NOTIFY_CHAT_ID`. Пустое значение — только лог и метрика.

## Переменные

| Переменная | По умолчанию | Смысл |
| --- | --- | --- |
| `DEMO_PASS_ENABLED` | `0` | мастер-флаг |
| `DEMO_PASS_TTL_SECONDS` | `1800` | жизнь pass |
| `DEMO_PASS_MESSAGES` | `0` | запасной источник квоты, если не задан `DEMO_TOUR_LLM_MESSAGES`; итог всё равно `min(3, value)` |
| `DEMO_TOUR_LLM_MESSAGES` | `0` | платные ходы тура, `0`…`3`. `0` — бесплатный fixture-чат. Пустой env без обеих переменных даёт квоту `0` |
| `DEMO_TOUR_FIXTURES` | `1` | витринные примеры и стрим fixture-ответа |
| `DEMO_PASS_COOLDOWN_SECONDS` | `86400` | пауза между выдачами одному id |
| `DEMO_PASS_MAX_ISSUES_PER_HOUR` | `50` | потолок выдач в час |
| `DEMO_USER_DAILY_BUDGET_USD` | `0.20` | дневной потолок демо-пользователя |
| `DEMO_GLOBAL_DAILY_BUDGET_USD` | `2.0` | суммарный дневной потолок всех демо |
| `DEMO_TEXT_RATE_LIMIT` / `DEMO_TEXT_RATE_WINDOW_SEC` | `5` / `60` | текстовый лимит демо |
| `DEMO_LEAD_NOTIFY_CHAT_ID` | пусто | чат для лида |
| `DEMO_PERSONA_ID` | `helper` | пресет «Помощник» |

При `DEMO_PASS_ENABLED=1` процесс не стартует, если персональный демо-бюджет, глобальный демо-бюджет или часовой потолок выдач равны нулю, либо `DEMO_PERSONA_ID` нет в каталоге. Redis недоступен — тот же fail-fast, что у остальных ключей состояния: pass в память процесса не пишется.

В production флаг включают только после смоука посторонним аккаунтом. `DEMO_GLOBAL_DAILY_BUDGET_USD` задают явно, даже если оставляют значение по умолчанию `2.0`.

## Redis

| Ключ | TTL | Содержимое |
| --- | --- | --- |
| `demo:pass:{user_id}` | `DEMO_PASS_TTL_SECONDS` | hash: `messages_left`, `issued_at` |
| `demo:cooldown:{user_id}` | `DEMO_PASS_COOLDOWN_SECONDS` | `1` |
| `demo:issues:{YYYYMMDDHH}` | 3600 | выдачи за час |
| `demo:budget:{user_id}:{YYYYMMDD}` | до конца суток UTC | расход демо |
| `demo:global:{YYYYMMDD}` | до конца суток UTC | суммарный расход всех демо за сутки |
| `demo:sandbox:{user_id}:*` | остаток TTL pass | темы и fixture-история тура; ключ — user_id, не chat_id |

Истечение смотрит только на TTL ключа pass. Выдача и списание сообщений — Lua, один round-trip. Часовой ключ выдач создаётся через `SET … EX NX` до `INCR`, поэтому TTL есть даже если процесс оборвётся сразу после создания ключа.

## Бюджет

Демо-ход резервирует `demo:budget:{user_id}:{день}` с потолком `DEMO_USER_DAILY_BUDGET_USD` и `demo:global:{день}` с потолком `DEMO_GLOBAL_DAILY_BUDGET_USD`. Клиентские ключи `cost:user:…` и `cost:day:…` / `LLM_DAILY_BUDGET_USD` демо не трогает.

Списание сообщения идёт до резерва бюджета: исчерпанный pass не создаёт hold в Redis. Если бюджет отказал после списания, квота возвращается: хода не было.

## Что закрыто на сервере

- Медиа-инструменты и `search_memory` демо-ходу не отдаются и не исполняются.
- Входящие фото, голос и видео получают витрину с кадром JPEG `docs/screenshots/sample_artist.jpg` ≤200 КБ. Документ получает готовый пример разбора «Аналитика документов». STT, vision и ингест не вызываются.
- Запись фактов и файлов выключена. Чтение чужой памяти не открывается: блок фактов в промпт демо не кладётся.
- Классификация callback и reply-кнопок — только `app/bot/demo_policy.py`. Неизвестное действие блокируется.
- Настройки открываются для просмотра; применить модель, выбрать персону, создать тему — alert, storage не пишется.
- Платный ход (квота > 0) резервирует и `demo:budget:…`, и `demo:global:…`.
- Бюджет резервируется в `demo:budget:…`, не в `cost:user:…` и не в `cost:day:…`.
- `POWER_USER_IDS` на демо не действует.
- История: `min(MAX_HISTORY_LENGTH, 10)`.

Callback запроса — `demo_pass:request`. Id пользователя берётся из события, не из payload.

Квота списывается один раз на LLM-ход в `_process_user_message`. Повторный вход в тот же pipeline — отдельный ход и ещё одно списание. Callback меню и отказ по медиа квоту не трогают. Голос в демо отсекается до STT, поэтому показ распознанного текста отдельным списанием не становится.

Время «до HH:MM» в текстах выдачи — UTC.

## Метрики

- `demo_pass_issued_total`
- `demo_pass_denied_total{reason}`
- `demo_turns_total`
- `demo_spend_usd_total`
- `demo_global_budget_remaining_usd`
- `demo_tour_navigation_total`
- `demo_tour_blocked_total{action}`
- `demo_tour_fixture_shown_total{screen}`

Логи: `demo_pass_issued`, `demo_pass_denied`, `demo_lead_notify_failed`.

## MAX и VK

Ядро (`app/infra/demo_pass.py`, гейты, бюджет) общее. Отличается только кнопка: в MAX — payload строкой, в VK — JSON `{"cmd":"demo_pass_request"}` с лимитом 255 символов. Порт — отдельными PR после зелёных тестов Telegram.
