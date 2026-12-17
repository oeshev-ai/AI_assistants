# Инструменты

> Вынесено из README без изменений. Обзор и быстрый старт — в [README](../README.md).

## Инструменты

Модель вызывает их сама. Общие правила дописываются к промпту каждой персоны.

Погода (нужен `OPENWEATHER_API_KEY`): `get_weather_by_city`, `get_weather_by_coords`, `get_forecast_by_city`, `get_forecast_by_coords`, `get_air_pollution`, `compare_cities`, `format_notification`.

Валюты (нужен `EXCHANGERATE_API_KEY`): `convert_currency`.

Веб-поиск (нужен `TAVILY_API_KEY`): `web_search`. Модель вызывает его сама, когда нужны свежие данные или источник. Без ключа инструмента нет. Если `api.tavily.com` отвечает HTML 403, бот говорит, что поиск временно недоступен.

Медиа: `generate_image`, `edit_image`, `generate_video`, `transcribe_media`, `synthesize_speech`, `request_large_media_upload`.

Без ключа погоды, валют или веб-поиска соответствующий инструмент не регистрируется. Без `YC_*` и `UPLOAD_PUBLIC_BASE_URL` ссылка на большую загрузку не выдаётся, остальной бот работает.

Загрузка больших файлов: одноразовая страница на health-порту, токен в HttpOnly-cookie. Браузер сначала кладёт файл сразу в Yandex Object Storage по подписанной ссылке (при старте бот добавляет CORS бакета для адреса `UPLOAD_PUBLIC_BASE_URL`). Если браузер не пускает такой запрос, тот же файл идёт через сервер бота, и уже он пишет объект в бакет. MIME проверяется и по расширению, и по сигнатуре на запасном пути. Объект лежит в `YC_BUCKET_NAME`. После загрузки бот стримит объект на диск и делает STT, не держа файл вторым экземпляром в памяти. Параллельно не больше `UPLOAD_MAX_CONCURRENT` (2) таких задач. Лимит тела — `UPLOAD_MAX_MB` (512). За nginx с TLS нужен `TRUST_PROXY=1` (в Compose уже стоит).

