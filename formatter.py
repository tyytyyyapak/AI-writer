from __future__ import annotations

import html
import re
from dataclasses import dataclass

from telethon.tl.types import MessageEntityBold, MessageEntityCustomEmoji

from telegram_gifts_bot.emoji_catalog import (
    ANY_EMOJI_TOKEN_PATTERN,
    EMOJI_TOKEN_PATTERN,
    EMOJI_CATALOG,
    emoji_keys,
    plain_fragment,
    render_fragment,
    strip_emoji_tokens,
)

TELEGRAM_MESSAGE_LIMIT = 4096
TELEGRAM_CAPTION_LIMIT = 1024
MAX_SOURCE_CHARS = 12_000
MAX_PARAGRAPH_WORDS = 20
MAX_POST_EMOJI = 4


@dataclass(frozen=True, slots=True)
class PostContent:
    title: str
    news: str
    continuation: str


def _word_count(text: str) -> int:
    return len(
        re.findall(
            r"[\w]+(?:[-'][\w]+)*",
            strip_emoji_tokens(text),
            flags=re.UNICODE,
        )
    )


def _clean_text(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n").strip()


def validate_content(content: PostContent) -> PostContent:
    title = _clean_text(content.title).strip("*_ ")
    title = re.sub(r"\s+", " ", title).upper()
    news = _clean_text(content.news)
    continuation = _clean_text(content.continuation)
    all_text = "\n".join((title, news, continuation))

    if not title or not news or not continuation:
        raise ValueError(
            "Заголовок и обе части новости должны быть заполнены."
        )
    if "<tg-emoji" in all_text.lower() or "emoji-id=" in all_text.lower():
        raise ValueError("Gemini должен использовать только разрешённые emoji-маркеры.")
    if any(spec.emoji_id in all_text for spec in EMOJI_CATALOG.values()):
        raise ValueError("Числовые ID custom emoji нельзя выводить в тексте.")
    keys = emoji_keys(f"{title}\n{news}\n{continuation}")
    unknown_keys = [key for key in keys if key not in EMOJI_CATALOG]
    if unknown_keys:
        raise ValueError(
            "Gemini вернул неизвестный emoji. Используй только выданные ключи."
        )
    if len(keys) > MAX_POST_EMOJI:
        raise ValueError("В посте должно быть не больше четырёх emoji.")
    if keys and not ANY_EMOJI_TOKEN_PATTERN.match(title):
        raise ValueError("Если в посте есть emoji, первый должен стоять в начале.")
    for paragraph in (title, news, continuation):
        for match in ANY_EMOJI_TOKEN_PATTERN.finditer(paragraph):
            spec = EMOJI_CATALOG.get(match.group(1))
            if spec is None:
                continue
            if spec.placement == "start" and match.start() != 0:
                raise ValueError(
                    f"Emoji {match.group(1)} можно ставить только в начале абзаца."
                )
            if (
                spec.placement == "start"
                and match.end() < len(paragraph)
                and not paragraph[match.end()].isspace()
            ):
                raise ValueError(
                    f"После emoji {match.group(1)} нужен пробел."
                )
            if spec.placement == "end" and match.end() != len(paragraph.rstrip()):
                raise ValueError(
                    f"Emoji {match.group(1)} можно ставить только в конце абзаца."
                )
            if (
                spec.placement == "end"
                and match.start() > 0
                and not paragraph[match.start() - 1].isspace()
            ):
                raise ValueError(
                    f"Перед emoji {match.group(1)} нужен пробел."
                )
    if not 3 <= _word_count(strip_emoji_tokens(title)) <= 4:
        raise ValueError("Заголовок должен состоять из 3–4 слов.")
    if _word_count(news) > MAX_PARAGRAPH_WORDS:
        raise ValueError("Вторая часть новости должна быть не длиннее 20 слов.")
    if _word_count(continuation) > MAX_PARAGRAPH_WORDS:
        raise ValueError("Третья часть новости должна быть не длиннее 20 слов.")
    if _word_count(news) == 0 or _word_count(continuation) == 0:
        raise ValueError("Обе части новости должны содержать фактический текст.")

    normalized = PostContent(title=title, news=news, continuation=continuation)
    if len(render_post(normalized)) > TELEGRAM_MESSAGE_LIMIT:
        raise ValueError(
            "Пост слишком длинный для Telegram. Сократи текст и отправь его ещё раз."
        )
    return normalized


def render_post(content: PostContent) -> str:
    return (
        f"<b>{render_fragment(content.title, custom_emoji=True)}</b>\n\n"
        f"{render_fragment(content.news, custom_emoji=True)}\n\n"
        f"{render_fragment(content.continuation, custom_emoji=True)}"
    )


def render_post_fallback(content: PostContent) -> str:
    return (
        f"<b>{render_fragment(content.title, custom_emoji=False)}</b>\n\n"
        f"{render_fragment(content.news, custom_emoji=False)}\n\n"
        f"{render_fragment(content.continuation, custom_emoji=False)}"
    )


def plain_post_text(content: PostContent) -> str:
    return (
        f"{plain_fragment(content.title)}\n\n"
        f"{plain_fragment(content.news)}\n\n"
        f"{plain_fragment(content.continuation)}"
    )


def _utf16_length(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def render_post_for_telethon(content: PostContent) -> tuple[str, list]:
    """Render plain text and Telegram entities with UTF-16 offsets."""
    paragraphs = (content.title, content.news, content.continuation)
    text_parts: list[str] = []
    entities: list[MessageEntityBold | MessageEntityCustomEmoji] = []
    offset = 0

    for paragraph_index, paragraph in enumerate(paragraphs):
        if paragraph_index:
            text_parts.append("\n\n")
            offset += 2

        paragraph_start = offset
        cursor = 0
        for match in EMOJI_TOKEN_PATTERN.finditer(paragraph):
            prefix = paragraph[cursor : match.start()]
            text_parts.append(prefix)
            offset += _utf16_length(prefix)

            key = match.group(1)
            spec = EMOJI_CATALOG.get(key)
            if spec is None:
                raise ValueError(f"Неизвестный ключ emoji: {key}.")
            text_parts.append(spec.fallback)
            emoji_length = _utf16_length(spec.fallback)
            entities.append(
                MessageEntityCustomEmoji(
                    offset=offset,
                    length=emoji_length,
                    document_id=int(spec.emoji_id),
                )
            )
            offset += emoji_length
            cursor = match.end()

        remainder = paragraph[cursor:]
        text_parts.append(remainder)
        offset += _utf16_length(remainder)

        if paragraph_index == 0 and offset > paragraph_start:
            entities.append(
                MessageEntityBold(
                    offset=paragraph_start,
                    length=offset - paragraph_start,
                )
            )

    entities.sort(key=lambda entity: (entity.offset, -entity.length))
    return "".join(text_parts), entities


def post_fits_caption(content: PostContent) -> bool:
    return (
        len(plain_post_text(content).encode("utf-16-le")) // 2
        <= TELEGRAM_CAPTION_LIMIT
    )


def _split_post_paragraphs(text: str) -> list[str]:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:text|markdown)?\s*|\s*```$", "", cleaned, flags=re.I)
    return [
        paragraph.strip()
        for paragraph in re.split(r"\n\s*\n", cleaned)
        if paragraph.strip()
    ]


def parse_manual_post(text: str) -> PostContent | None:
    """Parse an explicitly supplied full post; return None for an edit instruction."""
    paragraphs = _split_post_paragraphs(text)
    if len(paragraphs) != 3:
        return None
    return parse_generated_post(text)


def parse_generated_post(text: str) -> PostContent:
    paragraphs = _split_post_paragraphs(text)
    if len(paragraphs) != 3:
        raise ValueError(
            "Модель вернула не три абзаца. Попробуй перегенерировать черновик."
        )

    title = re.sub(r"^\*\*(.*?)\*\*$", r"\1", paragraphs[0].strip())
    title = re.sub(r"^<b>(.*?)</b>$", r"\1", title, flags=re.I)
    return validate_content(
        PostContent(title=title, news=paragraphs[1], continuation=paragraphs[2])
    )
