from __future__ import annotations

import asyncio
import logging
import re
from io import BytesIO

from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.client.default import DefaultBotProperties

from telegram_gifts_bot.ai_writer import GeminiWriter
from telegram_gifts_bot.config import Settings
from telegram_gifts_bot.formatter import (
    MAX_SOURCE_CHARS,
    PostContent,
    parse_manual_post,
    post_fits_caption,
    render_post,
    render_post_fallback,
    render_post_for_telethon,
)
from telegram_gifts_bot.storage import Draft, DraftStore
from telegram_gifts_bot.source_monitor import SourceMonitor
from telegram_gifts_bot.userbot import (
    TelegramUserbot,
    UserbotChannelResolutionError,
)

logger = logging.getLogger("telegram_gifts_bot")
router = Router()


class EditDraft(StatesGroup):
    waiting_for_revision = State()
    waiting_for_photo = State()


def _keyboard(
    draft_id: int,
    *,
    has_photo: bool = False,
    source_link: str | None = None,
    publication_started: bool = False,
) -> InlineKeyboardMarkup:
    photo_buttons = (
        [
            InlineKeyboardButton(
                text="🔁 Заменить фото", callback_data=f"photo:{draft_id}"
            ),
            InlineKeyboardButton(
                text="🗑 Удалить фото", callback_data=f"remove_photo:{draft_id}"
            ),
        ]
        if has_photo
        else [
            InlineKeyboardButton(
                text="📷 Прикрепить фото", callback_data=f"photo:{draft_id}"
            )
        ]
    )
    rows = (
        [
            [
                InlineKeyboardButton(
                    text="↩️ Завершить публикацию",
                    callback_data=f"accept:{draft_id}",
                )
            ]
        ]
        if publication_started
        else [
            [
                InlineKeyboardButton(
                    text="✅ Принять и опубликовать",
                    callback_data=f"accept:{draft_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="✏️ Внести правки", callback_data=f"edit:{draft_id}"
                ),
                InlineKeyboardButton(
                    text="🔄 Перегенерировать", callback_data=f"regen:{draft_id}"
                ),
            ],
            photo_buttons,
            [
                InlineKeyboardButton(
                    text="❌ Отклонить", callback_data=f"reject:{draft_id}"
                )
            ],
        ]
    )
    if source_link:
        rows.insert(
            0,
            [InlineKeyboardButton(text="🔎 Источник новости", url=source_link)],
        )
    return InlineKeyboardMarkup(
        inline_keyboard=rows
    )


def _is_admin(event: Message | CallbackQuery, settings: Settings) -> bool:
    user = event.from_user
    if user is None or user.id != settings.admin_id:
        return False
    if isinstance(event, Message):
        return event.chat.type == "private"
    return event.message is not None and event.message.chat.type == "private"


async def _require_admin(
    event: Message | CallbackQuery, settings: Settings
) -> bool:
    if _is_admin(event, settings):
        return True
    if isinstance(event, Message):
        await event.answer("Этот бот доступен только владельцу.")
    else:
        await event.answer("Нет доступа.", show_alert=True)
    return False


async def _send_or_replace_preview(
    bot: Bot,
    store: DraftStore,
    draft: Draft,
    content: PostContent,
    chat_id: int,
) -> None:
    keyboard = _keyboard(
        draft.id,
        has_photo=bool(draft.photo_file_id),
        source_link=draft.source_link,
        publication_started=bool(
            draft.publication_photo_message_id or draft.publication_text_message_id
        ),
    )
    photo_preview_message_id: int | None = None
    if not draft.photo_file_id:
        sent = await _send_message_with_emoji_fallback(
            bot,
            content,
            chat_id=chat_id,
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )
        preview_message_id = sent.message_id
    elif post_fits_caption(content):
        sent = await _send_photo_with_emoji_fallback(
            bot,
            content,
            photo=draft.photo_file_id,
            chat_id=chat_id,
            reply_markup=keyboard,
        )
        preview_message_id = sent.message_id
    else:
        image = await bot.send_photo(chat_id=chat_id, photo=draft.photo_file_id)
        try:
            text = await _send_message_with_emoji_fallback(
                bot,
                content,
                chat_id=chat_id,
                reply_markup=keyboard,
                disable_web_page_preview=True,
            )
        except Exception:
            try:
                await bot.delete_message(chat_id=chat_id, message_id=image.message_id)
            except TelegramAPIError:
                logger.warning("Could not remove incomplete photo preview")
            raise
        preview_message_id = text.message_id
        photo_preview_message_id = image.message_id

    await store.set_preview(
        draft.id,
        chat_id,
        preview_message_id,
        photo_message_id=photo_preview_message_id,
    )
    old_chat_id = draft.preview_chat_id or chat_id
    old_message_ids = {
        value
        for value in (draft.preview_message_id, draft.preview_photo_message_id)
        if value and value not in {preview_message_id, photo_preview_message_id}
    }
    for old_message_id in old_message_ids:
        try:
            await bot.delete_message(chat_id=old_chat_id, message_id=old_message_id)
        except TelegramAPIError:
            logger.info("Previous draft preview could not be removed")


def _is_custom_emoji_error(error: TelegramBadRequest) -> bool:
    message = str(error).lower()
    return any(
        hint in message
        for hint in ("custom emoji", "emoji_id", "emoji id", "can't parse entities")
    )


async def _send_message_with_emoji_fallback(
    bot: Bot, content: PostContent, **kwargs
) -> Message:
    try:
        return await bot.send_message(text=render_post(content), **kwargs)
    except TelegramBadRequest as exc:
        if not _is_custom_emoji_error(exc):
            raise
        logger.warning("Telegram rejected custom emoji; using Unicode fallbacks")
        return await bot.send_message(text=render_post_fallback(content), **kwargs)


async def _send_photo_with_emoji_fallback(
    bot: Bot, content: PostContent, **kwargs
) -> Message:
    try:
        return await bot.send_photo(caption=render_post(content), **kwargs)
    except TelegramBadRequest as exc:
        if not _is_custom_emoji_error(exc):
            raise
        logger.warning("Telegram rejected custom emoji; using Unicode fallbacks")
        return await bot.send_photo(caption=render_post_fallback(content), **kwargs)


async def _publish_draft(
    bot: Bot,
    userbot: TelegramUserbot,
    store: DraftStore,
    settings: Settings,
    draft: Draft,
) -> int:
    post_text, entities = render_post_for_telethon(draft.content)

    if not draft.photo_file_id:
        message_id = draft.publication_text_message_id
        if message_id is None:
            sent = await userbot.send_message(
                settings.channel_id,
                post_text,
                entities,
            )
            message_id = sent.id
            await store.record_publication_message(
                draft.id, kind="text", message_id=message_id
            )
        return message_id

    if post_fits_caption(draft.content):
        message_id = draft.publication_photo_message_id
        if message_id is None:
            file = await bot.get_file(draft.photo_file_id)
            image = BytesIO()
            image.name = "telegram-gifts-photo.jpg"
            await bot.download_file(file.file_path, destination=image)
            image.seek(0)
            sent = await userbot.send_photo(
                settings.channel_id,
                image,
                caption=post_text,
                entities=entities,
            )
            message_id = sent.id
            await store.record_publication_message(
                draft.id, kind="photo", message_id=message_id
            )
        return message_id

    photo_message_id = draft.publication_photo_message_id
    if photo_message_id is None:
        file = await bot.get_file(draft.photo_file_id)
        image = BytesIO()
        image.name = "telegram-gifts-photo.jpg"
        await bot.download_file(file.file_path, destination=image)
        image.seek(0)
        sent_photo = await userbot.send_photo(settings.channel_id, image)
        photo_message_id = sent_photo.id
        await store.record_publication_message(
            draft.id, kind="photo", message_id=photo_message_id
        )

    if draft.publication_text_message_id is None:
        sent_text = await userbot.send_message(
            settings.channel_id,
            post_text,
            entities,
        )
        await store.record_publication_message(
            draft.id, kind="text", message_id=sent_text.id
        )
    return photo_message_id


def _draft_id(callback: CallbackQuery) -> tuple[str, int] | None:
    if not callback.data:
        return None
    match = re.fullmatch(
        r"(accept|edit|regen|reject|photo|remove_photo):(\d+)", callback.data
    )
    if not match:
        return None
    return match.group(1), int(match.group(2))


@router.message(CommandStart())
async def start(message: Message, settings: Settings) -> None:
    if not await _require_admin(message, settings):
        return
    await message.answer(
        "<b>Telegram Gifts — редактор черновиков</b>\n\n"
        "Пришли текст новости. Я подготовлю черновик, который можно "
        "отредактировать, перегенерировать или отклонить. Публикация произойдёт "
        "только после твоего подтверждения.\n\n"
        "Gemini разделит новость на две короткие смысловые части. "
        "Если подходят по смыслу, добавит заданные custom emoji. "
        "К черновику можно прикрепить фото. Опубликованные тобой посты станут примерами стиля.\n\n"
        "Команды: /help — инструкция, /cancel — отменить правки."
    )


@router.message(Command("help"))
async def help_command(message: Message, settings: Settings) -> None:
    if not await _require_admin(message, settings):
        return
    await message.answer(
        "<b>Как пользоваться</b>\n\n"
        "1. Отправь текст новости отдельным сообщением.\n"
        "2. Проверь заголовок и две части новости в черновике.\n"
        "3. Используй кнопки под черновиком. Публикация выполняется только после "
        "кнопки подтверждения.\n\n"
        "Каждая часть новости — не длиннее 20 слов.\n"
        "Кнопка «Прикрепить фото» не меняет текст. Источники мониторинга "
        "сохраняются как отдельные черновики с кнопкой на исходную публикацию.\n"
        "Для правки напиши одну инструкцию в одном абзаце. Чтобы заменить пост "
        "целиком, отправь готовый текст ровно в трёх абзацах. /cancel отменяет правку."
    )


@router.message(Command("cancel"))
async def cancel_command(message: Message, state: FSMContext, settings: Settings) -> None:
    if not await _require_admin(message, settings):
        return
    if await state.get_state() is None:
        await message.answer("Сейчас нечего отменять.")
        return
    await state.clear()
    await message.answer("Правка отменена.")


@router.message(StateFilter(EditDraft.waiting_for_revision), F.text)
async def receive_revision(
    message: Message,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    store: DraftStore,
    writer: GeminiWriter,
) -> None:
    if not await _require_admin(message, settings):
        return
    text = (message.text or "").strip()
    if not text:
        await message.answer("Сообщение пустое. Напиши пожелания к черновику.")
        return
    if len(text) > MAX_SOURCE_CHARS:
        await message.answer("Текст слишком длинный. Сократи его и отправь снова.")
        return

    state_data = await state.get_data()
    draft_id = state_data.get("draft_id")
    draft = await store.get(draft_id) if isinstance(draft_id, int) else None
    if draft is None or draft.status != "pending":
        await state.clear()
        await message.answer("Этот черновик больше нельзя изменить.")
        return

    try:
        content = parse_manual_post(text)
        if content is not None:
            change_note = "Полная замена поста вручную"
        else:
            content = await writer.create_post(
                source=draft.source_text,
                current=draft.content,
                revision_request=text,
                examples=await store.get_recent_examples(),
            )
            change_note = f"Правка через Gemini: {text}"
    except ValueError as exc:
        await message.answer(str(exc))
        return
    except Exception:
        logger.exception("Draft revision failed")
        await message.answer(
            "Gemini не смог обработать правку. Проверь доступность ключа и попробуй ещё раз."
        )
        return

    updated = await store.update_content(draft.id, content, change_note)
    if updated is None:
        await state.clear()
        await message.answer("Черновик уже изменён или закрыт.")
        return
    await state.clear()
    try:
        await _send_or_replace_preview(bot, store, updated, content, message.chat.id)
        await message.answer("Черновик обновлён.")
    except TelegramAPIError:
        logger.exception("Updated draft preview could not be sent")
        await message.answer("Версия сохранена, но Telegram не смог обновить предпросмотр.")


@router.message(StateFilter(EditDraft.waiting_for_photo), F.photo)
async def receive_photo(
    message: Message,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    store: DraftStore,
) -> None:
    if not await _require_admin(message, settings):
        return
    state_data = await state.get_data()
    draft_id = state_data.get("draft_id")
    draft = await store.get(draft_id) if isinstance(draft_id, int) else None
    if draft is None or draft.status != "pending":
        await state.clear()
        await message.answer("Этот черновик больше нельзя изменить.")
        return
    if not message.photo:
        await message.answer("Не удалось получить фотографию. Попробуй отправить её ещё раз.")
        return

    updated = await store.set_photo(draft.id, message.photo[-1].file_id)
    if updated is None:
        await state.clear()
        await message.answer("Черновик уже изменён или закрыт.")
        return
    await state.clear()
    try:
        await _send_or_replace_preview(
            bot, store, updated, updated.content, message.chat.id
        )
        await message.answer("Фото прикреплено. Текст черновика не менялся.")
    except TelegramAPIError:
        logger.exception("Photo saved but preview could not be updated")
        await message.answer(
            "Фото сохранено, но Telegram не смог обновить предпросмотр."
        )


@router.message(StateFilter(EditDraft.waiting_for_photo))
async def receive_non_photo_during_photo_upload(
    message: Message, settings: Settings
) -> None:
    if not await _require_admin(message, settings):
        return
    await message.answer("Пришли фотографию или отправь /cancel.")


@router.message(StateFilter(None), F.text)
async def receive_source(
    message: Message,
    settings: Settings,
    store: DraftStore,
    writer: GeminiWriter,
) -> None:
    if not await _require_admin(message, settings):
        return
    source = (message.text or "").strip()
    if not source:
        await message.answer("Сообщение пустое. Пришли текст новости.")
        return
    if len(source) > MAX_SOURCE_CHARS:
        await message.answer(
            f"Текст слишком длинный ({MAX_SOURCE_CHARS} символов максимум). "
            "Раздели новость на части и отправь нужную часть."
        )
        return

    try:
        content = await writer.create_post(
            source, examples=await store.get_recent_examples()
        )
        draft = await store.create(source, content)
        await _send_or_replace_preview(
            message.bot, store, draft, content, message.chat.id
        )
    except ValueError as exc:
        await message.answer(str(exc))
    except TelegramAPIError:
        logger.exception("Draft was saved but its preview could not be sent")
        await message.answer(
            "Черновик сохранён, но Telegram не смог показать предпросмотр. "
            "Попробуй перегенерировать его."
        )
    except Exception:
        logger.exception("Draft creation failed")
        await message.answer(
            "Gemini не смог подготовить черновик. Проверь подключение и попробуй ещё раз."
        )


@router.message()
async def receive_non_text(message: Message, settings: Settings) -> None:
    if not await _require_admin(message, settings):
        return
    await message.answer("Пока я принимаю только текстовые новости.")


@router.callback_query()
async def handle_callback(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    store: DraftStore,
    writer: GeminiWriter,
    userbot: TelegramUserbot | None,
) -> None:
    if not await _require_admin(callback, settings):
        return
    parsed = _draft_id(callback)
    if not parsed:
        await callback.answer("Неизвестное действие.", show_alert=True)
        return
    action, draft_id = parsed
    draft = await store.get(draft_id)
    if draft is None:
        await callback.answer("Черновик не найден.", show_alert=True)
        return
    if draft.status != "pending":
        await callback.answer("Этот черновик уже обработан.", show_alert=True)
        return
    if (
        draft.publication_photo_message_id or draft.publication_text_message_id
    ) and action != "accept":
        await callback.answer(
            "Публикация уже началась. Заверши её кнопкой подтверждения.",
            show_alert=True,
        )
        return

    if action == "edit":
        await state.update_data(draft_id=draft_id)
        await state.set_state(EditDraft.waiting_for_revision)
        await callback.answer()
        await callback.message.answer(
            "Напиши одну короткую инструкцию: я внесу только эту правку и сохраню "
            "остальные факты. Если хочешь заменить пост целиком, отправь готовый "
            "текст ровно в трёх абзацах. /cancel отменяет операцию."
        )
        return

    if action == "photo":
        await state.update_data(draft_id=draft_id)
        await state.set_state(EditDraft.waiting_for_photo)
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                "Пришли фотографию для этого черновика. Текст не будет перегенерирован. "
                "/cancel отменяет прикрепление."
            )
        return

    if action == "remove_photo":
        updated = await store.set_photo(draft.id, None)
        if updated is None:
            await callback.answer("Черновик уже закрыт.", show_alert=True)
            return
        try:
            chat_id = (
                callback.message.chat.id if callback.message else settings.admin_id
            )
            await _send_or_replace_preview(
                bot, store, updated, updated.content, chat_id
            )
            await callback.answer("Фото удалено.")
            if callback.message:
                await callback.message.answer(
                    "Фото удалено. Текст черновика не менялся."
                )
        except TelegramAPIError:
            logger.exception("Photo removed but preview could not be updated")
            await callback.answer("Фото удалено, но предпросмотр не обновился.", show_alert=True)
        return

    if action == "regen":
        await callback.answer("Готовлю новую версию…")
        try:
            content = await writer.create_post(
                draft.source_text, examples=await store.get_recent_examples()
            )
            updated = await store.update_content(
                draft.id, content, "Повторная генерация через Gemini"
            )
            if updated is None:
                await callback.message.answer("Черновик уже закрыт.")
                return
            await _send_or_replace_preview(
                bot, store, updated, content, callback.message.chat.id
            )
        except Exception:
            logger.exception("Draft regeneration failed")
            await callback.message.answer(
                "Не удалось перегенерировать черновик. Проверь Gemini и попробуй ещё раз."
            )
        return

    if action == "reject":
        if not await store.reject(draft_id):
            await callback.answer("Черновик уже обработан.", show_alert=True)
            return
        await callback.answer("Черновик отклонён.")
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
            await callback.message.answer("Черновик отклонён и больше не будет опубликован.")
        return

    if not settings.userbot_publishing_enabled or userbot is None:
        await callback.answer(
            "Публикация через юзербота не настроена.", show_alert=True
        )
        return

    claimed = await store.claim_for_publication(draft_id)
    if claimed is None:
        await callback.answer(
            "Черновик уже публикуется или был обработан.", show_alert=True
        )
        return
    try:
        published_message_id = await _publish_draft(
            bot, userbot, store, settings, claimed
        )
        await store.mark_published(draft_id, published_message_id)
    except Exception as exc:
        await store.return_to_pending(draft_id)
        partial = await store.get(draft_id)
        logger.exception("Telegram channel publication failed")
        if isinstance(exc, UserbotChannelResolutionError):
            failure_message = (
                "Юзербот не нашёл целевой канал по ID. Открой канал в Telegram "
                "под аккаунтом юзербота или укажи его @username."
            )
        else:
            failure_message = (
                "Не удалось отправить пост. Причина записана в журнал ошибки."
            )
        has_partial_photo = bool(
            partial and partial.publication_photo_message_id
            and not partial.publication_text_message_id
            and not post_fits_caption(partial.content)
        )
        await callback.answer(
            "Фото отправлено, текст не отправлен." if has_partial_photo
            else failure_message,
            show_alert=True,
        )
        if callback.message:
            if has_partial_photo and partial is not None:
                try:
                    await _send_or_replace_preview(
                        bot,
                        store,
                        partial,
                        partial.content,
                        callback.message.chat.id,
                    )
                except TelegramAPIError:
                    logger.exception("Partial-publication preview could not be refreshed")
            await callback.message.answer(
                "Фото уже опубликовано. Нажми кнопку публикации ещё раз: "
                "бот отправит только недостающий текст."
                if has_partial_photo
                else failure_message
            )
        return

    await callback.answer("Опубликовано.")
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(
            "Пост опубликован. Учту его стиль в следующих черновиках."
        )


async def main() -> None:
    settings = Settings.from_environment()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    store = DraftStore(settings.database_path)
    await store.initialize()
    writer = GeminiWriter(settings.gemini_api_key, settings.gemini_model)
    logger.info("Gemini writer configured with model %s", settings.gemini_model)

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(router)
    dispatcher["settings"] = settings
    dispatcher["store"] = store
    dispatcher["writer"] = writer

    source_monitor: SourceMonitor | None = None
    userbot: TelegramUserbot | None = None
    try:
        bot_identity = await bot.get_me()
        logger.info("Bot connected as @%s", bot_identity.username or bot_identity.id)
        if settings.userbot_enabled:
            userbot = TelegramUserbot(settings)
            await userbot.start()
        if not settings.userbot_publishing_enabled:
            logger.warning(
                "Userbot publishing is disabled; set USERBOT_PUBLISHING_ENABLED=true "
                "after configuring the Telegram user session"
            )
        if settings.source_monitor_enabled:
            async def deliver_source_draft(draft: Draft) -> None:
                await _send_or_replace_preview(
                    bot, store, draft, draft.content, settings.admin_id
                )

            if userbot is None:
                raise RuntimeError("Для мониторинга источников нужен запущенный юзербот.")
            source_monitor = SourceMonitor(
                settings,
                bot,
                store,
                writer,
                deliver_source_draft,
                userbot.client,
            )
            await source_monitor.start()
        else:
            logger.warning(
                "Source monitor is disabled; configure its Replit Secrets and "
                "set SOURCE_MONITOR_ENABLED=true to enable it"
            )
        await dispatcher.start_polling(
            bot,
            settings=settings,
            store=store,
            writer=writer,
            userbot=userbot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        if source_monitor is not None:
            await source_monitor.stop()
        if userbot is not None:
            await userbot.stop()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
