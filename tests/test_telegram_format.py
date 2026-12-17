"""Ответы персон: **жирный** Markdown становится выделением Telegram."""

from __future__ import annotations

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage

from app.bot import runtime
from app.bot.telegram_format import format_for_telegram, strip_markup_for_speech
from app.bot.telegram_text import TELEGRAM_TEXT_LIMIT, clip_telegram_text

_SAMPLE = (
    "Сейчас в Стамбуле **ясно, +7 °C**. На выходные прогноз: "
    "днём **+13…+15 °C**, ночью **+2…+12 °C**.\n"
    "За **50 000 ₽** — примерно **30 805 лир** по текущему курсу."
)


def test_persona_bold_becomes_telegram_html() -> None:
    body, mode = format_for_telegram(_SAMPLE)
    assert mode == "HTML"
    assert "**" not in body
    assert "<b>ясно, +7 °C</b>" in body
    assert "<b>+13…+15 °C</b>" in body
    assert "<b>+2…+12 °C</b>" in body
    assert "<b>50 000 ₽</b>" in body
    assert "<b>30 805 лир</b>" in body
    assert body.startswith("Сейчас в Стамбуле <b>ясно, +7 °C</b>.")


def test_plain_text_stays_plain() -> None:
    assert format_for_telegram("привет, a < b") == ("привет, a < b", None)
    assert format_for_telegram("ещё **ясно") == ("ещё **ясно", None)


def test_bold_escapes_html_and_keeps_code_literal() -> None:
    body, mode = format_for_telegram("смотрите **<b>** и `**kwargs`")
    assert mode == "HTML"
    assert body == "смотрите <b>&lt;b&gt;</b> и <code>**kwargs</code>"


def test_link_and_fence() -> None:
    body, mode = format_for_telegram(
        "курс на [ЦБ](https://www.cbr.ru/currency/) и\n```python\n**x**\n```"
    )
    assert mode == "HTML"
    assert '<a href="https://www.cbr.ru/currency/">ЦБ</a>' in body
    assert '<pre><code class="language-python">**x**\n</code></pre>' in body
    assert "<b>" not in body


def test_html_longer_than_api_limit_stays_plain() -> None:
    # ``**а**`` (5) → ``<b>а</b>`` (8). Исходник короче лимита, HTML — уже нет.
    raw = "**а**" * 700
    assert len(raw) < TELEGRAM_TEXT_LIMIT
    body, mode = format_for_telegram(raw)
    assert mode is None
    assert body == raw


def test_speech_drops_bold_markers() -> None:
    assert strip_markup_for_speech(_SAMPLE).startswith("Сейчас в Стамбуле ясно, +7 °C")
    assert "**" not in strip_markup_for_speech(_SAMPLE)


def _parse_error(text: str) -> TelegramBadRequest:
    return TelegramBadRequest(
        method=SendMessage(chat_id=1, text=text),
        message="Bad Request: can't parse entities: Unsupported start tag",
    )


async def test_stream_edit_sends_html_bold() -> None:
    edited: list[tuple[str, str | None]] = []

    class _Status:
        async def edit_text(self, value: str, parse_mode: str | None = None) -> None:
            edited.append((value, parse_mode))

    shown = await runtime._edit_stream(_Status(), _SAMPLE, "")  # type: ignore[arg-type]
    assert shown == _SAMPLE
    assert edited == [(format_for_telegram(_SAMPLE)[0], "HTML")]


async def test_stream_edit_falls_back_to_plain_text() -> None:
    seen: list[str | None] = []

    class _Status:
        async def edit_text(self, value: str, parse_mode: str | None = None) -> None:
            seen.append(parse_mode)
            if parse_mode:
                raise _parse_error(value)

    shown = await runtime._edit_stream(_Status(), "в **Стамбуле**", "")  # type: ignore[arg-type]
    assert shown == "в **Стамбуле**"
    assert seen == ["HTML", None]


async def test_send_text_renders_bold_and_keeps_raw_overflow_cut() -> None:
    text = "**ж**" + ("а" * 5000)
    edited: list[str] = []
    sent: list[str] = []

    class _Status:
        async def edit_text(self, value: str, parse_mode: str | None = None) -> None:
            edited.append(value)

    class _Message:
        async def answer(self, value: str, parse_mode: str | None = None) -> None:
            sent.append(value)

    shown = await runtime._edit_stream(_Status(), text, "")  # type: ignore[arg-type]
    head = clip_telegram_text(text, runtime.TELEGRAM_TEXT_SAFE)
    assert shown == head
    assert edited == [format_for_telegram(head)[0]]
    await runtime._send_overflow(_Message(), text)  # type: ignore[arg-type]
    assert "".join(sent) == text[len(head) :]
