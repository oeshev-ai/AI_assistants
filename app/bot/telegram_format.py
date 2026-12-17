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


def marked_runs(text: str) -> list[tuple[str, str]] | None:
    """Куски ответа: обычный текст и фрагменты внутри ``**...**``.

    ``None`` — закрытых пар нет, строку нужно отправить как есть.
    Звёздочки внутри ``код`` и ``` блока не считаются выделением.
    """
    runs: list[tuple[str, str]] = []
    changed = False
    i = 0
    plain_start = 0
    n = len(text)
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
            if close != -1 and inner and "\n" not in inner:
                i = close + 1
                continue
        if text.startswith("**", i):
            close = text.find("**", i + 2)
            inner = text[i + 2 : close] if close != -1 else ""
            if (
                close != -1
                and inner.strip()
                and "\n\n" not in inner
                and "`" not in inner
            ):
                if plain_start < i:
                    runs.append(("text", text[plain_start:i]))
                runs.append(("marked", inner))
                changed = True
                i = close + 2
                plain_start = i
                continue
        i += 1
    if not changed:
        return None
    if plain_start < n:
        runs.append(("text", text[plain_start:]))
    return runs


def strip_markup_for_speech(text: str) -> str:
    """Убирает маркеры, которые озвучка прочитала бы вслух."""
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
            if (
                close != -1
                and inner.strip()
                and "\n\n" not in inner
                and "`" not in inner
            ):
                out.append(f"<b>{_with_links(inner)}</b>")
                changed = True
                i = close + 2
                continue
            out.append("**")
            i += 2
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
    for token in ("```", "**", "`", "["):
        found = text.find(token, start)
        if found != -1:
            candidates.append(found)
    return min(candidates)
