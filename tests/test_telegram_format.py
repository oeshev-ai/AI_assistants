"""Ответы персон: **жирный** Markdown становится выделением Telegram."""

from __future__ import annotations

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage

from app.bot import runtime
from app.bot.telegram_format import (
    format_for_telegram,
    rich_html,
    strip_markup_for_speech,
    style_runs,
)
from app.bot.telegram_text import TELEGRAM_TEXT_LIMIT, clip_telegram_text

_SAMPLE = (
    "Сейчас в Стамбуле **ясно, +7 °C**. На выходные прогноз: "
    "днём **+13…+15 °C**, ночью **+2…+12 °C**.\n"
    "За **50 000 ₽** — примерно **30 805 лир** по текущему курсу."
)


_FORMATS = (
    "**Жирный текст**\n*Курсив*\n<u>Подчёркнутый</u>\n~~Зачёркнутый~~\n`Моноширинный`"
)


def test_style_runs_keep_plain_words_around_bold() -> None:
    runs = style_runs(_SAMPLE)
    assert runs is not None
    bold = [chunk for kind, chunk in runs if kind == "bold"]
    assert bold == [
        "ясно, +7 °C",
        "+13…+15 °C",
        "+2…+12 °C",
        "50 000 ₽",
        "30 805 лир",
    ]
    assert runs[0] == ("text", "Сейчас в Стамбуле ")
    assert style_runs("ещё **ясно") is None
    assert style_runs("вызови `**kwargs`") == [
        ("text", "вызови "),
        ("code", "**kwargs"),
    ]


def test_style_runs_cover_the_five_formats() -> None:
    assert style_runs(_FORMATS) == [
        ("bold", "Жирный текст"),
        ("text", "\n"),
        ("italic", "Курсив"),
        ("text", "\n"),
        ("underline", "Подчёркнутый"),
        ("text", "\n"),
        ("strike", "Зачёркнутый"),
        ("text", "\n"),
        ("code", "Моноширинный"),
    ]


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


def test_rich_html_uses_bold_tag_not_mark() -> None:
    body = rich_html(_FORMATS)
    assert body == (
        "<b>Жирный текст</b><br>"
        "<i>Курсив</i><br>"
        "<u>Подчёркнутый</u><br>"
        "<s>Зачёркнутый</s><br>"
        "<code>Моноширинный</code>"
    )
    assert body is not None
    assert "<mark>" not in body


async def test_stream_edit_sends_marked_rich_message() -> None:
    edited: list[object] = []

    class _Status:
        async def edit_text(
            self,
            value: str | None = None,
            parse_mode: str | None = None,
            rich_message: object | None = None,
        ) -> None:
            del value, parse_mode
            edited.append(rich_message)

    shown = await runtime._edit_stream(_Status(), _SAMPLE, "")  # type: ignore[arg-type]
    assert shown == _SAMPLE
    assert len(edited) == 1
    html_body = getattr(edited[0], "html", "")
    assert "<b>ясно, +7 °C</b>" in html_body
    assert "<b>+13…+15 °C</b>" in html_body
    assert "<b>50 000 ₽</b>" in html_body
    assert "<mark>" not in html_body


async def test_stream_edit_falls_back_to_plain_text() -> None:
    seen: list[str | None] = []

    class _Status:
        async def edit_text(
            self,
            value: str | None = None,
            parse_mode: str | None = None,
            rich_message: object | None = None,
        ) -> None:
            if rich_message is not None:
                seen.append("rich")
                raise _parse_error("rich")
            seen.append(parse_mode)
            if parse_mode:
                raise _parse_error(value or "")

    shown = await runtime._edit_stream(_Status(), "в **Стамбуле**", "")  # type: ignore[arg-type]
    assert shown == "в **Стамбуле**"
    assert seen == ["rich", "HTML", None]


async def test_send_text_renders_bold_and_keeps_raw_overflow_cut() -> None:
    text = "**ж**" + ("а" * 5000)
    edited: list[object] = []
    sent: list[str] = []

    class _Status:
        async def edit_text(
            self,
            value: str | None = None,
            parse_mode: str | None = None,
            rich_message: object | None = None,
        ) -> None:
            del value, parse_mode
            edited.append(rich_message)

    class _Message:
        async def answer(self, value: str, parse_mode: str | None = None) -> None:
            del parse_mode
            sent.append(value)

    shown = await runtime._edit_stream(_Status(), text, "")  # type: ignore[arg-type]
    head = clip_telegram_text(text, runtime.TELEGRAM_TEXT_SAFE)
    assert shown == head
    assert "<b>ж</b>" in getattr(edited[0], "html", "")
    await runtime._send_overflow(_Message(), text)  # type: ignore[arg-type]
    assert "".join(sent) == text[len(head) :]
