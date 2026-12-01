from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

DEFAULT_SOURCE_CHANNELS = (
    "@PodarokDurova",
    "@nft_gifts_and_stickers",
    "@phoenix_nft",
    "@TrustStarsNews",
    "@NFT_GUF",
    "@dkkdkdkdjfjfj",
)
DEFAULT_TELETHON_SESSION_FILE = PROJECT_ROOT / ".state" / "telegram_userbot"


def resolve_telethon_session_file(value: str | None = None) -> Path:
    configured = (value or "").strip()
    path = Path(configured) if configured else DEFAULT_TELETHON_SESSION_FILE
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


def _sqlite_session_exists(path: Path) -> bool:
    session_path = path if path.suffix == ".session" else Path(f"{path}.session")
    return session_path.is_file()


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    admin_id: int
    channel_id: str
    database_path: Path
    gemini_api_key: str
    gemini_model: str
    log_level: str
    userbot_publishing_enabled: bool
    source_monitor_enabled: bool
    source_channels: tuple[str, ...]
    telegram_api_id: int | None
    telegram_api_hash: str
    telethon_session: str
    telethon_session_file: Path | None

    @property
    def userbot_enabled(self) -> bool:
        return self.userbot_publishing_enabled or self.source_monitor_enabled

    @classmethod
    def from_environment(cls) -> Settings:
        required = ("BOT_TOKEN", "ADMIN_ID", "CHANNEL_ID", "GEMINI_API_KEY")
        missing = [name for name in required if not os.getenv(name, "").strip()]
        if missing:
            raise RuntimeError(
                "Не заданы обязательные параметры: "
                + ", ".join(missing)
                + ". Укажи их в секретах проекта или в локальном .env."
            )

        try:
            admin_id = int(os.environ["ADMIN_ID"].strip())
        except ValueError as exc:
            raise RuntimeError("ADMIN_ID должен быть числовым Telegram ID.") from exc
        api_id_text = os.getenv("TELEGRAM_API_ID", "").strip()
        try:
            telegram_api_id = int(api_id_text) if api_id_text else None
        except ValueError as exc:
            raise RuntimeError("TELEGRAM_API_ID должен быть числом.") from exc

        telegram_api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
        telethon_session = os.getenv("TELETHON_SESSION", "").strip()
        session_file_text = os.getenv("TELETHON_SESSION_FILE", "").strip()
        telethon_session_file = (
            resolve_telethon_session_file(session_file_text)
            if session_file_text
            else None
        )

        source_channels = tuple(
            channel.strip()
            for channel in os.getenv(
                "SOURCE_CHANNELS", ",".join(DEFAULT_SOURCE_CHANNELS)
            ).split(",")
            if channel.strip()
        )
        source_monitor_enabled = (
            os.getenv("SOURCE_MONITOR_ENABLED", "false").strip().lower()
            in {"1", "true", "yes", "on"}
        )
        userbot_publishing_enabled = (
            os.getenv("USERBOT_PUBLISHING_ENABLED", "false").strip().lower()
            in {"1", "true", "yes", "on"}
        )
        if source_monitor_enabled and not source_channels:
            raise RuntimeError(
                "SOURCE_MONITOR_ENABLED=true, но список SOURCE_CHANNELS пуст."
            )
        if source_monitor_enabled or userbot_publishing_enabled:
            missing = []
            if not telegram_api_id:
                missing.append("TELEGRAM_API_ID")
            if not telegram_api_hash:
                missing.append("TELEGRAM_API_HASH")
            if telethon_session_file is not None:
                if not _sqlite_session_exists(telethon_session_file):
                    raise RuntimeError(
                        "Файл сессии юзербота не найден. Запусти "
                        "python -m telegram_gifts_bot.create_telethon_session "
                        "в Shell."
                    )
            elif not telethon_session:
                missing.append("TELETHON_SESSION")
            if missing:
                raise RuntimeError(
                    "Юзербот включён, но не настроены "
                    + ", ".join(missing)
                    + "."
                )

        database_path = Path(os.getenv("DATABASE_PATH", "data/drafts.sqlite3"))
        if not database_path.is_absolute():
            database_path = PROJECT_ROOT / database_path

        return cls(
            bot_token=os.environ["BOT_TOKEN"].strip(),
            admin_id=admin_id,
            channel_id=os.environ["CHANNEL_ID"].strip(),
            database_path=database_path,
            gemini_api_key=os.environ["GEMINI_API_KEY"].strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-3-flash-preview").strip(),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            userbot_publishing_enabled=userbot_publishing_enabled,
            source_monitor_enabled=source_monitor_enabled,
            source_channels=source_channels,
            telegram_api_id=telegram_api_id,
            telegram_api_hash=telegram_api_hash,
            telethon_session=telethon_session,
            telethon_session_file=telethon_session_file,
        )
