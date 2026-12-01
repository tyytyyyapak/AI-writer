from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Awaitable, Callable

from aiogram import Bot
from telethon import TelegramClient, events

from telegram_gifts_bot.ai_writer import GeminiWriter
from telegram_gifts_bot.config import Settings
from telegram_gifts_bot.storage import Draft, DraftStore

logger = logging.getLogger("telegram_gifts_bot.source_monitor")
DraftDelivery = Callable[[Draft], Awaitable[None]]
URL_PATTERN = re.compile(r"https?://\S+", flags=re.IGNORECASE)
WORD_PATTERN = re.compile(r"[0-9a-zа-яё]+", flags=re.IGNORECASE)


class SourceMonitor:
    def __init__(
        self,
        settings: Settings,
        bot: Bot,
        store: DraftStore,
        writer: GeminiWriter,
        deliver_draft: DraftDelivery,
        client: TelegramClient,
    ) -> None:
        self._settings = settings
        self._bot = bot
        self._store = store
        self._writer = writer
        self._deliver_draft = deliver_draft
        self._client = client
        self._handler_registered = False

    async def start(self) -> None:
        entities = []
        unavailable = []
        for source in self._settings.source_channels:
            try:
                entity = await self._client.get_entity(source)
            except Exception:
                logger.exception("Не удалось открыть источник %s", source)
                unavailable.append(source)
                continue
            if entity not in entities:
                entities.append(entity)

        if not entities:
            await client.disconnect()
            raise RuntimeError("Не удалось подключиться ни к одному каналу-источнику.")

        self._client.add_event_handler(
            self._handle_message,
            events.NewMessage(chats=entities),
        )
        self._handler_registered = True
        if unavailable:
            await self._bot.send_message(
                self._settings.admin_id,
                "Мониторинг включён не для всех источников. Проверь: "
                + ", ".join(unavailable),
            )
        logger.info(
            "Source monitor connected to %s of %s configured channels",
            len(entities),
            len(self._settings.source_channels),
        )

    async def stop(self) -> None:
        if self._handler_registered:
            self._client.remove_event_handler(self._handle_message)
            self._handler_registered = False

    async def _handle_message(self, event: events.NewMessage.Event) -> None:
        message = event.message
        source_text = (message.raw_text or "").strip()
        if message.out or not source_text:
            return

        channel_key = str(event.chat_id)
        message_id = int(message.id)
        fingerprint = self._fingerprint(source_text)
        if not await self._store.claim_source_message(
            channel_key, message_id, fingerprint
        ):
            logger.info("Duplicate source message skipped: %s/%s", channel_key, message_id)
            return

        completed = False
        try:
            chat = await event.get_chat()
            username = getattr(chat, "username", None)
            source_channel = f"@{username}" if username else channel_key
            source_link = self._message_link(channel_key, username, message_id)
            content = await self._writer.create_post(
                source_text,
                examples=await self._store.get_recent_examples(),
            )
            draft = await self._store.create(
                source_text,
                content,
                source_channel=source_channel,
                source_channel_id=channel_key,
                source_message_id=message_id,
                source_link=source_link,
            )
            completed = True
            await self._deliver_draft(draft)
            logger.info("Draft %s created from %s/%s", draft.id, source_channel, message_id)
        except Exception:
            if not completed:
                await self._store.fail_source_message(channel_key, message_id)
            logger.exception("Failed to process source message %s/%s", channel_key, message_id)
            try:
                await self._bot.send_message(
                    self._settings.admin_id,
                    (
                        "Черновик из подключённого источника сохранён, но предпросмотр "
                        "не удалось показать. Проверь работу бота."
                        if completed
                        else "Не удалось подготовить черновик из подключённого источника. "
                        "Если новость придёт повторно, обработка будет запущена ещё раз."
                    ),
                )
            except Exception:
                logger.exception("Could not notify the owner about a source failure")

    @staticmethod
    def _message_link(
        channel_key: str, username: str | None, message_id: int
    ) -> str | None:
        if username:
            return f"https://t.me/{username}/{message_id}"
        channel_id = channel_key
        if channel_id.startswith("-100"):
            return f"https://t.me/c/{channel_id[4:]}/{message_id}"
        return None

    @staticmethod
    def _fingerprint(source_text: str) -> str | None:
        without_links = URL_PATTERN.sub(" ", source_text.lower())
        normalized = " ".join(WORD_PATTERN.findall(without_links))
        if len(normalized) < 40:
            return None
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
