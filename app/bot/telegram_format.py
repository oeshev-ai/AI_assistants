"""Markdown ответа модели → HTML, который понимает Telegram.

Модели выделяют текст как ``**жирный**`` и ``код``. Bot API это не рисует:
у него свой HTML, не CommonMark. Без parse_mode звёздочки уходят в чат как есть.
"""

from __future__ import annotations

import html
import re

from app.bot.telegram_text import TELEGRAM_TEXT_LIMIT, telegram_text_units

_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")
_LANG = re.compile(r"[A-Za-z0-9_+#.-]{1,32}")
_BOLD_PAIR = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)


def format_for_telegram(text: str) -> tuple[str, str | None]:
    """Текст и parse_mode для send/edit.

    ``None`` — отправлять исходную строку без parse_mode: разметки нет,
    либо HTML после неё длиннее лимита Bot API.
    """
    rendered, changed = _render(text)
    if not changed:
        return text, None
    if telegram_text_units(rendered) > TELEGRAM_TEXT_LIMIT:
        return text, None
    return rendered, "HTML"


_HTML_TAG_NAME = {
    "bold": "b",
    "italic": "i",
    "underline": "u",
    "strike": "s",
    "code": "code",
}
_HTML_KIND = {
    "b": "bold",
    "strong": "bold",
    "i": "italic",
    "em": "italic",
    "u": "underline",
    "ins": "underline",
    "s": "strike",
    "strike": "strike",
    "del": "strike",
    "code": "code",
}
_HTML_TAG = re.compile(
    r"<(b|strong|i|em|u|ins|s|strike|del|code)>(.+?)</\1>",
    re.IGNORECASE | re.DOTALL,
)


def style_runs(text: str) -> list[tuple[str, str]] | None:
    """Куски ответа: обычный текст и закрытая разметка.

    ``**жирный**``, ``*курсив*``, ``<u>подчёркнутый</u>``, ``~~зачёркнутый~~``
    и ``моноширинный``. ``None`` — ни одного закрытого фрагмента.
    Внутри ``код`` и ``` блока маркеры не разбираются.
    """
    runs: list[tuple[str, str]] = []
    changed = False
    i = 0
    plain_start = 0
    n = len(text)

    def emit(kind: str, start: int, end: int, inner: str) -> None:
        nonlocal changed, i, plain_start
        if plain_start < start:
            runs.append(("text", text[plain_start:start]))
        runs.append((kind, inner))
        changed = True
        i = end
        plain_start = end

    while i < n:
        if text.startswith("```", i):
            close = text.find("```", i + 3)
            if close == -1:
                break
            i = close + 3
            continue
        if text[i] == "`":
            close = text.find("`", i + 1)
            inner = text[i + 1 : close] if close != -1 else ""
            if close != -1 and inner and "\n" not in inner and "`" not in inner:
                emit("code", i, close + 1, inner)
                continue
        if text.startswith("**", i):
            close = text.find("**", i + 2)
            inner = text[i + 2 : close] if close != -1 else ""
            if _closed_span(inner, close):
                emit("bold", i, close + 2, inner)
                continue
        if text.startswith("~~", i):
            close = text.find("~~", i + 2)
            inner = text[i + 2 : close] if close != -1 else ""
            if _closed_span(inner, close) and "~" not in inner:
                emit("strike", i, close + 2, inner)
                continue
        tag = _HTML_TAG.match(text, i)
        if tag and tag.start() == i:
            inner = tag.group(2)
            if inner.strip() and "\n\n" not in inner and "<" not in inner:
                emit(_HTML_KIND[tag.group(1).lower()], i, tag.end(), inner)
                continue
        if text[i] == "*" and not text.startswith("**", i):
            close = text.find("*", i + 1)
            inner = text[i + 1 : close] if close != -1 else ""
            if (
                close != -1
                and not text.startswith("**", close)
                and _closed_span(inner, close)
                and inner == inner.strip()
                and "*" not in inner
                and any(char.isalpha() for char in inner)
            ):
                emit("italic", i, close + 1, inner)
                continue
        i += 1
    if not changed:
        return None
    if plain_start < n:
        runs.append(("text", text[plain_start:]))
    return runs


def rich_html(text: str) -> str | None:
    """Rich HTML для Telegram. ``**жирный**`` становится ``<b>``, не ``<mark>``.

    ``<mark>`` рисует обычный текст на выделенном фоне. Жирное начертание — ``<b>``.
    """
    runs = style_runs(text)
    if not runs:
        return None
    parts: list[str] = []
    for kind, chunk in runs:
        escaped = html.escape(chunk).replace("\n", "<br>")
        tag = _HTML_TAG_NAME.get(kind)
        if tag is None:
            parts.append(escaped)
        else:
            parts.append(f"<{tag}>{escaped}</{tag}>")
    return "".join(parts)


def _closed_span(inner: str, close: int) -> bool:
    return (
        close != -1 and bool(inner.strip()) and "\n\n" not in inner and "`" not in inner
    )


def strip_markup_for_speech(text: str) -> str:
    """Убирает маркеры, которые озвучка прочитала бы вслух."""
    runs = style_runs(text)
    if runs:
        return "".join(chunk for _, chunk in runs)
    cleaned = _LINK.sub(r"\1", text)
    cleaned = _BOLD_PAIR.sub(r"\1", cleaned)
    return cleaned.replace("**", "").replace("```", "").replace("`", "")


def _render(text: str) -> tuple[str, bool]:
    out: list[str] = []
    changed = False
    i = 0
    n = len(text)
    while i < n:
        if text.startswith("```", i):
            close = text.find("```", i + 3)
            if close == -1:
                out.append(html.escape(text[i:]))
                break
            if _append_fence(out, text[i + 3 : close]):
                changed = True
            i = close + 3
            continue
        if text.startswith("**", i):
            close = text.find("**", i + 2)
            inner = text[i + 2 : close] if close != -1 else ""
            if _closed_span(inner, close):
                out.append(f"<b>{_with_links(inner)}</b>")
                changed = True
                i = close + 2
                continue
            out.append("**")
            i += 2
            continue
        if text.startswith("~~", i):
            close = text.find("~~", i + 2)
            inner = text[i + 2 : close] if close != -1 else ""
            if _closed_span(inner, close) and "~" not in inner:
                out.append(f"<s>{html.escape(inner)}</s>")
                changed = True
                i = close + 2
                continue
        tag = _HTML_TAG.match(text, i)
        if tag and tag.start() == i:
            inner = tag.group(2)
            kind = _HTML_KIND[tag.group(1).lower()]
            if inner.strip() and "\n\n" not in inner and "<" not in inner:
                tag_name = _HTML_TAG_NAME[kind]
                out.append(f"<{tag_name}>{html.escape(inner)}</{tag_name}>")
                changed = True
                i = tag.end()
                continue
        if text[i] == "*" and not text.startswith("**", i):
            close = text.find("*", i + 1)
            inner = text[i + 1 : close] if close != -1 else ""
            if (
                close != -1
                and not text.startswith("**", close)
                and _closed_span(inner, close)
                and inner == inner.strip()
                and "*" not in inner
                and any(char.isalpha() for char in inner)
            ):
                out.append(f"<i>{html.escape(inner)}</i>")
                changed = True
                i = close + 1
                continue
        if text[i] == "`":
            close = text.find("`", i + 1)
            inner = text[i + 1 : close] if close != -1 else ""
            if close != -1 and inner and "\n" not in inner:
                out.append(f"<code>{html.escape(inner)}</code>")
                changed = True
                i = close + 1
                continue
            out.append("`")
            i += 1
            continue
        link = _LINK.match(text, i)
        if link:
            label = html.escape(link.group(1))
            href = html.escape(link.group(2), quote=True)
            out.append(f'<a href="{href}">{label}</a>')
            changed = True
            i = link.end()
            continue
        end = _next_special(text, i + 1)
        out.append(html.escape(text[i:end]))
        i = end
    return "".join(out), changed


def _append_fence(out: list[str], block: str) -> bool:
    if "\n" in block:
        lang, _, body = block.partition("\n")
        lang = lang.strip()
    else:
        lang, body = "", block
    if not body.strip() and not lang:
        out.append(f"```{html.escape(block)}```")
        return False
    escaped = html.escape(body if not lang or _LANG.fullmatch(lang) else block)
    if _LANG.fullmatch(lang):
        out.append(
            f'<pre><code class="language-{lang}">{html.escape(body)}</code></pre>'
        )
    else:
        out.append(f"<pre>{escaped}</pre>")
    return True


def _with_links(segment: str) -> str:
    parts: list[str] = []
    pos = 0
    for match in _LINK.finditer(segment):
        parts.append(html.escape(segment[pos : match.start()]))
        label = html.escape(match.group(1))
        href = html.escape(match.group(2), quote=True)
        parts.append(f'<a href="{href}">{label}</a>')
        pos = match.end()
    parts.append(html.escape(segment[pos:]))
    return "".join(parts)


def _next_special(text: str, start: int) -> int:
    candidates = [len(text)]
    for token in ("```", "**", "~~", "`", "[", "*", "~", "<"):
        found = text.find(token, start)
        if found != -1:
            candidates.append(found)
    return min(candidates)
