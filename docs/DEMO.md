# Демо-доступ

> Самообслуживаемый ограниченный доступ для постороннего аккаунта. Allowlist в production остаётся обязательным: pass — дополнительный путь, не замена.

## Как это работает

1. Посторонний пишет боту и получает отказ с кнопкой «Демо-доступ».
2. Кнопка выдаёт временный pass: TTL и счётчик сообщений в Redis состояния.
3. Демо-ход — только текст, фиксированная персона, без медиа и без записи в память.
4. Pass истекает по TTL ключа или когда сообщения кончились.
5. Повторная выдача тому же id — после cooldown.

Лид (id, username, площадка, время) уходит в `DEMO_LEAD_NOTIFY_CHAT_ID`. Пустое значение — только лог и метрика.

## Переменные

| Переменная | По умолчанию | Смысл |
| --- | --- | --- |
| `DEMO_PASS_ENABLED` | `0` | мастер-флаг |
| `DEMO_PASS_TTL_SECONDS` | `1800` | жизнь pass |
| `DEMO_PASS_MESSAGES` | `20` | LLM-ходов на pass |
| `DEMO_PASS_COOLDOWN_SECONDS` | `86400` | пауза между выдачами одному id |
| `DEMO_PASS_MAX_ISSUES_PER_HOUR` | `50` | потолок выдач в час |
| `DEMO_USER_DAILY_BUDGET_USD` | `0.20` | дневной потолок демо-пользователя |
| `DEMO_TEXT_RATE_LIMIT` / `DEMO_TEXT_RATE_WINDOW_SEC` | `5` / `60` | текстовый лимит демо |
| `DEMO_LEAD_NOTIFY_CHAT_ID` | пусто | чат для лида |
| `DEMO_PERSONA_ID` | `helper` | пресет «Помощник» |

При `DEMO_PASS_ENABLED=1` процесс не стартует, если демо-бюджет или часовой потолок выдач равны нулю, либо `DEMO_PERSONA_ID` нет в каталоге. Redis недоступен — тот же fail-fast, что у остальных ключей состояния: pass в память процесса не пишется.

## Redis

| Ключ | TTL | Содержимое |
| --- | --- | --- |
| `demo:pass:{user_id}` | `DEMO_PASS_TTL_SECONDS` | hash: `messages_left`, `issued_at` |
| `demo:cooldown:{user_id}` | `DEMO_PASS_COOLDOWN_SECONDS` | `1` |
| `demo:issues:{YYYYMMDDHH}` | 3600 | выдачи за час |
| `demo:budget:{user_id}:{YYYYMMDD}` | до конца суток UTC | расход демо |
| `demo:global:{YYYYMMDD}` | до конца суток UTC | суммарный расход всех демо за сутки |

Истечение смотрит только на TTL ключа pass. Выдача и списание сообщений — Lua, один round-trip. Часовой ключ выдач создаётся через `SET … EX NX` до `INCR`, поэтому TTL есть даже если процесс оборвётся сразу после создания ключа.

## Бюджет

Демо-ход резервирует `demo:budget:{user_id}:{день}` с потолком `DEMO_USER_DAILY_BUDGET_USD`. Клиентские ключи `cost:user:…` и глобальный `cost:day:…` / `LLM_DAILY_BUDGET_USD` демо не трогает: расход пишется в `demo:global:{день}` без отдельного потолка. Потолок демо-трафика — персональный бюджет × число живых pass, плюс `DEMO_PASS_MAX_ISSUES_PER_HOUR`.

Списание сообщения идёт до резерва бюджета: исчерпанный pass не создаёт hold в Redis.

## Что закрыто на сервере

- Медиа-инструменты и `search_memory` демо-ходу не отдаются и не исполняются.
- Входящие фото, голос, видео и документы получают отказ без STT, vision и ингеста.
- Запись фактов и файлов выключена. Чтение чужой памяти не открывается: блок фактов в промпт демо не кладётся.
- Персона фиксирована, настройки — текст без кнопок смены модели.
- Бюджет резервируется в `demo:budget:…`, не в `cost:user:…` и не в `cost:day:…`.
- `POWER_USER_IDS` на демо не действует.
- История: `min(MAX_HISTORY_LENGTH, 10)`.

Callback запроса — `demo_pass:request`. Id пользователя берётся из события, не из payload.

## Метрики

- `demo_pass_issued_total`
- `demo_pass_denied_total{reason}`
- `demo_turns_total`
- `demo_spend_usd_total`

Логи: `demo_pass_issued`, `demo_pass_denied`, `demo_lead_notify_failed`.

## MAX и VK

Ядро (`app/infra/demo_pass.py`, гейты, бюджет) общее. Отличается только кнопка: в MAX — payload строкой, в VK — JSON `{"cmd":"demo_pass_request"}` с лимитом 255 символов. Порт — отдельными PR после зелёных тестов Telegram.
