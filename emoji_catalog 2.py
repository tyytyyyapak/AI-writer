from __future__ import annotations

import html
import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CustomEmoji:
    emoji_id: str
    fallback: str
    placement: str
    meaning: str


EMOJI_CATALOG: dict[str, CustomEmoji] = {
    "MARKET_UP": CustomEmoji("5449683594425410231", "⬆️", "start", "позитивная для рынка новость"),
    "MARKET_DOWN": CustomEmoji("5447183459602669338", "⬇️", "start", "красная стрелка вниз; только при соответствии новости"),
    "CAUTION": CustomEmoji("5447644880824181073", "⚠️", "start", "осторожность"),
    "SOON": CustomEmoji("5440621591387980068", "⏳", "start", "скоро, если подходит по смыслу"),
    "WATCH": CustomEmoji("5210956306952758910", "👀", "start", "наблюдение"),
    "RED_LIGHTNING": CustomEmoji("5224607267797606837", "⚡", "start", "универсальная красная молния"),
    "CHECK": CustomEmoji("5206607081334906820", "✅", "end", "зелёная галочка; выбирай по смыслу новости"),
    "CROSS": CustomEmoji("5210952531676504517", "❌", "end", "красный крестик; выбирай по смыслу новости"),
    "BELL": CustomEmoji("5458603043203327669", "🔔", "end", "колокольчик; выбирай по смыслу новости"),
    "CHART_DOWN": CustomEmoji("5429518319243775957", "📉", "end", "снижение"),
    "CHART_UP": CustomEmoji("5429651785352501917", "📈", "end", "рост"),
    "SUNGLASSES": CustomEmoji("5373141891321699086", "😎", "end", "смайлик в очках; выбирай по смыслу новости"),
    "THINKING": CustomEmoji("5373153968769735192", "🤔", "end", "задумчивый смайлик; выбирай по смыслу новости"),
    "LIGHTNING_FALLBACK": CustomEmoji("5992366958681527437", "⚡", "start_or_end", "обычная молния, если нет подходящего premium emoji"),
    "FIRE_FALLBACK": CustomEmoji("5834775782433492415", "🔥", "start_or_end", "огонёк, если нет подходящего premium emoji"),
}

EMOJI_TOKEN_PATTERN = re.compile(r"\[\[E:([A-Z0-9_]+)\]\]")
ANY_EMOJI_TOKEN_PATTERN = re.compile(r"\[\[E:([^\]]+)\]\]")


def prompt_emoji_guide() -> str:
    lines = []
    for key, spec in EMOJI_CATALOG.items():
        placement = {
            "start": "в начале абзаца",
            "end": "в конце абзаца",
            "start_or_end": "в начале или конце абзаца",
        }[spec.placement]
        lines.append(f"- {key}: {spec.meaning}; {placement}.")
    return "\n".join(lines)


def strip_emoji_tokens(text: str) -> str:
    return ANY_EMOJI_TOKEN_PATTERN.sub("", text)


def emoji_keys(text: str) -> list[str]:
    return [match.group(1) for match in ANY_EMOJI_TOKEN_PATTERN.finditer(text)]


def has_emoji_tokens(text: str) -> bool:
    return ANY_EMOJI_TOKEN_PATTERN.search(text) is not None


def render_fragment(text: str, *, custom_emoji: bool = True) -> str:
    result: list[str] = []
    previous_end = 0
    for match in EMOJI_TOKEN_PATTERN.finditer(text):
        key = match.group(1)
        spec = EMOJI_CATALOG.get(key)
        if spec is None:
            raise ValueError(f"Неизвестный ключ emoji: {key}.")
        result.append(html.escape(text[previous_end : match.start()]))
        if custom_emoji:
            result.append(
                f'<tg-emoji emoji-id="{spec.emoji_id}">'
                f"{html.escape(spec.fallback)}</tg-emoji>"
            )
        else:
            result.append(html.escape(spec.fallback))
        previous_end = match.end()
    result.append(html.escape(text[previous_end:]))
    rendered = "".join(result)
    if ANY_EMOJI_TOKEN_PATTERN.search(rendered):
        raise ValueError("Пост содержит некорректный маркер emoji.")
    return rendered


def plain_fragment(text: str) -> str:
    result: list[str] = []
    previous_end = 0
    for match in EMOJI_TOKEN_PATTERN.finditer(text):
        spec = EMOJI_CATALOG.get(match.group(1))
        if spec is None:
            raise ValueError(f"Неизвестный ключ emoji: {match.group(1)}.")
        result.append(text[previous_end : match.start()])
        result.append(spec.fallback)
        previous_end = match.end()
    result.append(text[previous_end:])
    rendered = "".join(result)
    if ANY_EMOJI_TOKEN_PATTERN.search(rendered):
        raise ValueError("Пост содержит некорректный маркер emoji.")
    return rendered
