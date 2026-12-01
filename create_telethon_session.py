from __future__ import annotations

import asyncio
import getpass
import os
from pathlib import Path

from telethon import TelegramClient

from telegram_gifts_bot.config import PROJECT_ROOT, resolve_telethon_session_file
from dotenv import load_dotenv

load_dotenv(PROJECT_ROOT / ".env")


async def main() -> None:
    api_id_text = os.getenv("TELEGRAM_API_ID", "").strip()
    api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
    if not api_id_text or not api_hash:
        raise RuntimeError(
            "Перед запуском задай TELEGRAM_API_ID и TELEGRAM_API_HASH "
            "в локальном окружении."
        )
    try:
        api_id = int(api_id_text)
    except ValueError as exc:
        raise RuntimeError("TELEGRAM_API_ID должен быть числом.") from exc

    phone = input("Номер телефона Telegram (вводится только локально): ").strip()
    if not phone:
        raise RuntimeError("Номер телефона не задан.")
    session_path = resolve_telethon_session_file(
        os.getenv("TELETHON_SESSION_FILE", "")
    )
    session_path.parent.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(str(session_path), api_id, api_hash)
    try:
        await client.start(
            phone=phone,
            code_callback=lambda: getpass.getpass(
                "Код из Telegram (ввод скрыт, символы не отображаются): "
            ).strip(),
            password=lambda: getpass.getpass(
                "Пароль двухэтапной проверки (вводится только локально): "
            ),
        )
    finally:
        await client.disconnect()
    saved_path = (
        session_path
        if session_path.suffix == ".session"
        else Path(f"{session_path}.session")
    )
    if not saved_path.is_file():
        raise RuntimeError("Telethon не создал файл сессии.")
    try:
        relative_path = saved_path.relative_to(PROJECT_ROOT)
    except ValueError:
        relative_path = saved_path
    print(f"\nГотово. Сессия сохранена: {relative_path}")
    print("Копировать длинную строку не нужно. Не делись этим файлом.")


if __name__ == "__main__":
    asyncio.run(main())
