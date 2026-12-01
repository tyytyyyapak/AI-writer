from __future__ import annotations

import logging
from io import BytesIO
from typing import BinaryIO, Sequence

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import TypeMessageEntity
from telethon.utils import get_peer_id

from telegram_gifts_bot.config import Settings

logger = logging.getLogger("telegram_gifts_bot.userbot")


class UserbotChannelResolutionError(ValueError):
    pass


class TelegramUserbot:
    def __init__(self, settings: Settings) -> None:
        if not (
            settings.telegram_api_id
            and settings.telegram_api_hash
            and (
                settings.telethon_session_file
                or settings.telethon_session
            )
        ):
            raise RuntimeError(
                "Для юзербота нужны TELEGRAM_API_ID, TELEGRAM_API_HASH "
                "и авторизованная сессия."
            )
        session = (
            str(settings.telethon_session_file)
            if settings.telethon_session_file
            else StringSession(settings.telethon_session)
        )
        self._client = TelegramClient(
            session,
            settings.telegram_api_id,
            settings.telegram_api_hash,
            auto_reconnect=True,
        )

    @property
    def client(self) -> TelegramClient:
        return self._client

    async def start(self) -> None:
        await self._client.connect()
        if not await self._client.is_user_authorized():
            await self._client.disconnect()
            raise RuntimeError(
                "Сессия юзербота не авторизована. Создай новую локально."
            )
        identity = await self._client.get_me()
        logger.info(
            "Userbot connected as @%s",
            getattr(identity, "username", None) or identity.id,
        )

    async def stop(self) -> None:
        if self._client.is_connected():
            await self._client.disconnect()

    async def _resolve_channel(self, channel_id: str):
        try:
            return await self._client.get_input_entity(channel_id)
        except ValueError as lookup_error:
            try:
                numeric_channel_id = int(channel_id)
            except ValueError as exc:
                raise UserbotChannelResolutionError(
                    "Юзербот не может разрешить этот канал по username."
                ) from exc

            async for dialog in self._client.iter_dialogs(limit=None):
                try:
                    dialog_id = get_peer_id(dialog.entity)
                except (TypeError, ValueError):
                    continue
                if dialog_id == numeric_channel_id:
                    logger.info(
                        "Resolved destination channel %s from userbot dialogs",
                        channel_id,
                    )
                    return dialog.entity

            raise UserbotChannelResolutionError(
                "Целевой канал не найден в диалогах юзербота. Открой канал "
                "в Telegram под аккаунтом юзербота или укажи его @username."
            ) from lookup_error

    async def send_message(
        self,
        channel_id: str,
        text: str,
        entities: Sequence[TypeMessageEntity],
    ):
        entity = await self._resolve_channel(channel_id)
        return await self._client.send_message(
            entity,
            text,
            parse_mode=None,
            formatting_entities=list(entities),
            link_preview=False,
        )

    async def send_photo(
        self,
        channel_id: str,
        photo: BinaryIO | BytesIO,
        *,
        caption: str | None = None,
        entities: Sequence[TypeMessageEntity] = (),
    ):
        entity = await self._resolve_channel(channel_id)
        return await self._client.send_file(
            entity,
            photo,
            caption=caption,
            parse_mode=None,
            formatting_entities=list(entities),
            force_document=False,
            allow_cache=False,
        )
