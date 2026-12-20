# Метрики и наблюдаемость

> Вынесено из README без изменений. Обзор и быстрый старт — в [README](../README.md).

## Метрики

Счётчики, которые имеет смысл смотреть:

- `llm_spend_usd_total{kind}` — расход по виду вызова (chat, image, stt, tts, video).
- `llm_cost_usd_total{kind,provider,model,source}` — тот же расход с разрезом. `source`: `cost_rub`, `usage`, `table`, `flat`.
- `llm_daily_budget_remaining_usd` — остаток глобального дневного потолка, если он задан.
- `provider_fallback_total{from,to,reason}` — уход на запасной провайдер.
- `api_calls_total`, `api_latency_seconds`, `errors_total` — внешние вызовы, метка `service` равна id провайдера (`polza` или `proxyapi`).
- `message_processing_seconds`, `active_users`.
- `demo_pass_issued_total`, `demo_pass_denied_total{reason}`, `demo_turns_total`, `demo_spend_usd_total` — выдача демо, отказы, ходы и расход. Демо-расход не уменьшает `llm_daily_budget_remaining_usd`: он учитывается отдельно в `demo:global:{день}`.
- `demo_global_budget_remaining_usd` — остаток суммарного дневного потолка демо (`DEMO_GLOBAL_DAILY_BUDGET_USD` минус `demo:global:{день}`). Алерт: `demo_global_budget_remaining_usd / DEMO_GLOBAL_DAILY_BUDGET_USD < 0.2` при заданном потолке; исчерпание — `demo_global_budget_remaining_usd == 0`.
- `demo_tour_navigation_total`, `demo_tour_blocked_total{action}`, `demo_tour_fixture_shown_total{screen}` — навигация тура, блокировки write и показы fixture.
- `redis_memory_bytes{role}` — `used_memory`. `state` — чаты и лимиты, `queue` — медиа очереди.
- `redis_maxmemory_bytes{role}` — потолок из `INFO memory`. Алерт заполнения: `redis_memory_bytes / redis_maxmemory_bytes > 0.8` при `redis_maxmemory_bytes > 0`.
- `arq_enqueue_failed_total{task}` — очередь не приняла задачу до платного вызова. `increase(...[5m]) > 0`.
- `redis_evicted_keys{role="state"}` — сколько ключей выселил инстанс состояния. `delta(...[5m]) > 0` значит потолок режет чаты и лимиты. На очереди с `noeviction` этот счётчик стоит на нуле.

Логи — JSON structlog. Секреты и пароль в Redis URL в них не пишутся.

