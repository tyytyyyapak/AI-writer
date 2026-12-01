from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite

from telegram_gifts_bot.formatter import PostContent

NEWS_SPLIT_FORMAT = "news_split_v1"


@dataclass(frozen=True, slots=True)
class Draft:
    id: int
    source_text: str
    content: PostContent
    status: str
    version: int
    preview_chat_id: int | None
    preview_message_id: int | None
    source_channel: str | None = None
    source_channel_id: str | None = None
    source_message_id: int | None = None
    source_link: str | None = None
    photo_file_id: str | None = None
    preview_photo_message_id: int | None = None
    publication_photo_message_id: int | None = None
    publication_text_message_id: int | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class DraftStore:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path

    async def initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.database_path) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA foreign_keys=ON")
            await db.executescript(
                """
                CREATE TABLE IF NOT EXISTS drafts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_text TEXT NOT NULL,
                    title TEXT NOT NULL,
                    news TEXT NOT NULL,
                    opinion TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    version INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    preview_chat_id INTEGER,
                    preview_message_id INTEGER,
                    preview_photo_message_id INTEGER,
                    source_channel TEXT,
                    source_channel_id TEXT,
                    source_message_id INTEGER,
                    source_link TEXT,
                    photo_file_id TEXT,
                    publication_photo_message_id INTEGER,
                    publication_text_message_id INTEGER,
                    published_message_id INTEGER,
                    published_at TEXT
                );

                CREATE TABLE IF NOT EXISTS draft_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    draft_id INTEGER NOT NULL REFERENCES drafts(id),
                    version INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    news TEXT NOT NULL,
                    opinion TEXT NOT NULL,
                    change_note TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(draft_id, version)
                );

                CREATE TABLE IF NOT EXISTS accepted_examples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    draft_id INTEGER NOT NULL UNIQUE REFERENCES drafts(id),
                    title TEXT NOT NULL,
                    news TEXT NOT NULL,
                    opinion TEXT NOT NULL,
                    accepted_at TEXT NOT NULL,
                    format_version TEXT NOT NULL DEFAULT 'legacy_opinion'
                );

                CREATE TABLE IF NOT EXISTS source_messages (
                    channel_id TEXT NOT NULL,
                    message_id INTEGER NOT NULL,
                    fingerprint TEXT,
                    status TEXT NOT NULL,
                    draft_id INTEGER REFERENCES drafts(id),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (channel_id, message_id)
                );
                """
            )
            cursor = await db.execute("PRAGMA table_info(source_messages)")
            source_columns = {row[1] for row in await cursor.fetchall()}
            if "fingerprint" not in source_columns:
                await db.execute("ALTER TABLE source_messages ADD COLUMN fingerprint TEXT")
            await db.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS source_messages_fingerprint_uq
                ON source_messages(fingerprint)
                WHERE fingerprint IS NOT NULL
                """
            )
            cursor = await db.execute("PRAGMA table_info(drafts)")
            draft_columns = {row[1] for row in await cursor.fetchall()}
            draft_migrations = {
                "preview_photo_message_id": "INTEGER",
                "source_channel": "TEXT",
                "source_channel_id": "TEXT",
                "source_message_id": "INTEGER",
                "source_link": "TEXT",
                "photo_file_id": "TEXT",
                "publication_photo_message_id": "INTEGER",
                "publication_text_message_id": "INTEGER",
            }
            for name, column_type in draft_migrations.items():
                if name not in draft_columns:
                    await db.execute(
                        f"ALTER TABLE drafts ADD COLUMN {name} {column_type}"
                    )
            await db.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS drafts_source_message_uq
                ON drafts(source_channel_id, source_message_id)
                WHERE source_channel_id IS NOT NULL AND source_message_id IS NOT NULL
                """
            )
            cursor = await db.execute("PRAGMA table_info(accepted_examples)")
            columns = {row[1] for row in await cursor.fetchall()}
            if "format_version" not in columns:
                await db.execute(
                    """
                    ALTER TABLE accepted_examples
                    ADD COLUMN format_version TEXT NOT NULL DEFAULT 'legacy_opinion'
                    """
                )
            await db.execute(
                """
                UPDATE source_messages
                SET status = 'failed', updated_at = ?
                WHERE status = 'processing'
                """,
                (_now(),),
            )
            await db.commit()

    @staticmethod
    def _draft_from_row(row: aiosqlite.Row) -> Draft:
        return Draft(
            id=row["id"],
            source_text=row["source_text"],
            content=PostContent(
                title=row["title"],
                news=row["news"],
                continuation=row["opinion"],
            ),
            status=row["status"],
            version=row["version"],
            preview_chat_id=row["preview_chat_id"],
            preview_message_id=row["preview_message_id"],
            source_channel=row["source_channel"],
            source_channel_id=row["source_channel_id"],
            source_message_id=row["source_message_id"],
            source_link=row["source_link"],
            photo_file_id=row["photo_file_id"],
            preview_photo_message_id=row["preview_photo_message_id"],
            publication_photo_message_id=row["publication_photo_message_id"],
            publication_text_message_id=row["publication_text_message_id"],
        )

    async def create(
        self,
        source_text: str,
        content: PostContent,
        *,
        source_channel: str | None = None,
        source_channel_id: str | None = None,
        source_message_id: int | None = None,
        source_link: str | None = None,
    ) -> Draft:
        now = _now()
        async with aiosqlite.connect(self.database_path) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                """
                INSERT INTO drafts
                    (source_text, title, news, opinion, source_channel,
                     source_channel_id, source_message_id, source_link,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_text,
                    content.title,
                    content.news,
                    content.continuation,
                    source_channel,
                    source_channel_id,
                    source_message_id,
                    source_link,
                    now,
                    now,
                ),
            )
            draft_id = cursor.lastrowid
            await db.execute(
                """
                INSERT INTO draft_history
                    (draft_id, version, title, news, opinion, change_note, created_at)
                VALUES (?, 1, ?, ?, ?, 'Исходный черновик', ?)
                """,
                (draft_id, content.title, content.news, content.continuation, now),
            )
            if source_channel_id is not None and source_message_id is not None:
                cursor = await db.execute(
                    """
                    UPDATE source_messages
                    SET status = 'drafted', draft_id = ?, updated_at = ?
                    WHERE channel_id = ? AND message_id = ? AND status = 'processing'
                    """,
                    (draft_id, now, source_channel_id, source_message_id),
                )
                if cursor.rowcount != 1:
                    await db.rollback()
                    raise RuntimeError("Источник не был захвачен для обработки.")
            await db.commit()
            cursor = await db.execute(
                "SELECT * FROM drafts WHERE id = ?", (draft_id,)
            )
            row = await cursor.fetchone()
            return self._draft_from_row(row)

    async def get(self, draft_id: int) -> Draft | None:
        async with aiosqlite.connect(self.database_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,))
            row = await cursor.fetchone()
            return self._draft_from_row(row) if row else None

    async def set_preview(
        self,
        draft_id: int,
        chat_id: int,
        message_id: int,
        photo_message_id: int | None = None,
    ) -> None:
        async with aiosqlite.connect(self.database_path) as db:
            await db.execute(
                """
                UPDATE drafts
                SET preview_chat_id = ?, preview_message_id = ?,
                    preview_photo_message_id = ?
                WHERE id = ?
                """,
                (chat_id, message_id, photo_message_id, draft_id),
            )
            await db.commit()

    async def set_photo(self, draft_id: int, file_id: str | None) -> Draft | None:
        async with aiosqlite.connect(self.database_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                UPDATE drafts SET photo_file_id = ?, updated_at = ?
                WHERE id = ? AND status = 'pending'
                    AND publication_photo_message_id IS NULL
                    AND publication_text_message_id IS NULL
                """,
                (file_id, _now(), draft_id),
            )
            if cursor.rowcount != 1:
                await db.commit()
                return None
            await db.commit()
            cursor = await db.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,))
            row = await cursor.fetchone()
            return self._draft_from_row(row)

    async def claim_source_message(
        self, channel_id: str, message_id: int, fingerprint: str | None = None
    ) -> bool:
        now = _now()
        async with aiosqlite.connect(self.database_path) as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                """
                INSERT OR IGNORE INTO source_messages
                    (channel_id, message_id, fingerprint, status, created_at, updated_at)
                VALUES (?, ?, ?, 'processing', ?, ?)
                """,
                (channel_id, message_id, fingerprint, now, now),
            )
            if cursor.rowcount == 1:
                await db.commit()
                return True
            cursor = await db.execute(
                """
                UPDATE source_messages
                SET status = 'processing', updated_at = ?
                WHERE channel_id = ? AND message_id = ? AND status = 'failed'
                """,
                (now, channel_id, message_id),
            )
            if cursor.rowcount == 1:
                await db.commit()
                return True
            if fingerprint:
                cursor = await db.execute(
                    """
                    UPDATE source_messages
                    SET channel_id = ?, message_id = ?, status = 'processing',
                        draft_id = NULL, created_at = ?, updated_at = ?
                    WHERE fingerprint = ? AND status = 'failed'
                    """,
                    (channel_id, message_id, now, now, fingerprint),
                )
                if cursor.rowcount == 1:
                    await db.commit()
                    return True
            await db.commit()
            return False

    async def complete_source_message(
        self, channel_id: str, message_id: int, draft_id: int
    ) -> None:
        async with aiosqlite.connect(self.database_path) as db:
            await db.execute(
                """
                UPDATE source_messages
                SET status = 'drafted', draft_id = ?, updated_at = ?
                WHERE channel_id = ? AND message_id = ? AND status = 'processing'
                """,
                (draft_id, _now(), channel_id, message_id),
            )
            await db.commit()

    async def fail_source_message(self, channel_id: str, message_id: int) -> None:
        async with aiosqlite.connect(self.database_path) as db:
            await db.execute(
                """
                UPDATE source_messages SET status = 'failed', updated_at = ?
                WHERE channel_id = ? AND message_id = ? AND status = 'processing'
                """,
                (_now(), channel_id, message_id),
            )
            await db.commit()

    async def record_publication_message(
        self, draft_id: int, *, kind: str, message_id: int
    ) -> None:
        column = {
            "photo": "publication_photo_message_id",
            "text": "publication_text_message_id",
        }.get(kind)
        if column is None:
            raise ValueError("Неизвестный тип сообщения публикации.")
        async with aiosqlite.connect(self.database_path) as db:
            await db.execute(
                f"""
                UPDATE drafts SET {column} = ?, updated_at = ?
                WHERE id = ? AND status = 'publishing'
                """,
                (message_id, _now(), draft_id),
            )
            await db.commit()

    async def update_content(
        self, draft_id: int, content: PostContent, change_note: str
    ) -> Draft | None:
        now = _now()
        async with aiosqlite.connect(self.database_path) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                """
                SELECT version FROM drafts
                WHERE id = ? AND status = 'pending'
                    AND publication_photo_message_id IS NULL
                    AND publication_text_message_id IS NULL
                """,
                (draft_id,),
            )
            row = await cursor.fetchone()
            if row is None:
                await db.rollback()
                return None

            version = row["version"] + 1
            await db.execute(
                """
                UPDATE drafts
                SET title = ?, news = ?, opinion = ?, version = ?, updated_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (
                    content.title,
                    content.news,
                    content.continuation,
                    version,
                    now,
                    draft_id,
                ),
            )
            await db.execute(
                """
                INSERT INTO draft_history
                    (draft_id, version, title, news, opinion, change_note, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    draft_id,
                    version,
                    content.title,
                    content.news,
                    content.continuation,
                    change_note[:500],
                    now,
                ),
            )
            await db.commit()
            cursor = await db.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,))
            updated_row = await cursor.fetchone()
            return self._draft_from_row(updated_row)

    async def claim_for_publication(self, draft_id: int) -> Draft | None:
        async with aiosqlite.connect(self.database_path) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                """
                UPDATE drafts SET status = 'publishing', updated_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (_now(), draft_id),
            )
            if cursor.rowcount != 1:
                await db.rollback()
                return None
            cursor = await db.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,))
            row = await cursor.fetchone()
            await db.commit()
            return self._draft_from_row(row)

    async def mark_published(self, draft_id: int, message_id: int) -> None:
        async with aiosqlite.connect(self.database_path) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                """
                SELECT title, news, opinion FROM drafts
                WHERE id = ? AND status = 'publishing'
                """,
                (draft_id,),
            )
            row = await cursor.fetchone()
            if row is None:
                await db.rollback()
                return
            published_at = _now()
            await db.execute(
                """
                UPDATE drafts
                SET status = 'published', published_message_id = ?,
                    published_at = ?, updated_at = ?
                WHERE id = ? AND status = 'publishing'
                """,
                (message_id, published_at, published_at, draft_id),
            )
            await db.execute(
                """
                INSERT OR IGNORE INTO accepted_examples
                    (draft_id, title, news, opinion, accepted_at, format_version)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    draft_id,
                    row["title"],
                    row["news"],
                    row["opinion"],
                    published_at,
                    NEWS_SPLIT_FORMAT,
                ),
            )
            await db.commit()

    async def get_recent_examples(self, limit: int = 3) -> list[PostContent]:
        safe_limit = max(1, min(limit, 3))
        async with aiosqlite.connect(self.database_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                SELECT title, news, opinion FROM accepted_examples
                WHERE format_version = ?
                ORDER BY accepted_at DESC, id DESC
                LIMIT ?
                """,
                (NEWS_SPLIT_FORMAT, safe_limit),
            )
            rows = await cursor.fetchall()
            return [
                PostContent(
                    title=row["title"],
                    news=row["news"],
                    continuation=row["opinion"],
                )
                for row in rows
            ]

    async def return_to_pending(self, draft_id: int) -> None:
        async with aiosqlite.connect(self.database_path) as db:
            await db.execute(
                """
                UPDATE drafts SET status = 'pending', updated_at = ?
                WHERE id = ? AND status = 'publishing'
                """,
                (_now(), draft_id),
            )
            await db.commit()

    async def reject(self, draft_id: int) -> bool:
        async with aiosqlite.connect(self.database_path) as db:
            cursor = await db.execute(
                """
                UPDATE drafts SET status = 'rejected', updated_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (_now(), draft_id),
            )
            await db.commit()
            return cursor.rowcount == 1
