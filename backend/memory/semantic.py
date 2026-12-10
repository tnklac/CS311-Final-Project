import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from aiosqlite import Connection, connect


PLACE_NAME = r"[\w][\w' -]*?"
SAVE_PLACE = re.compile(
    rf"(?:remember that my (?P<save>{PLACE_NAME}) is at|"
    rf"update my (?P<update>{PLACE_NAME}) address to) (?P<address>[^\r\n?]+?)\.?",
    re.IGNORECASE,
)
FORGET_PLACE = re.compile(rf"forget my (?P<name>{PLACE_NAME}) address\.?", re.IGNORECASE)


def normalize_name(name: str) -> str:
    return " ".join(name.casefold().split())


class SemanticMemory:
    def __init__(self, connection: Connection):
        self.connection = connection

    async def apply_place_command(self, text: str) -> str | None:
        command = text.strip()
        if match := SAVE_PLACE.fullmatch(command):
            key = normalize_name(match["save"] or match["update"])
            value = match["address"].strip()
            if not value or value == ".":
                return "What address would you like to save? Please include it in the command."
            async with self.connection.execute(
                """INSERT INTO semantic_memories (kind, key, value)
                   VALUES ('place', ?, ?)
                   ON CONFLICT (kind, key) DO UPDATE
                   SET value = excluded.value, updated_at = CURRENT_TIMESTAMP""",
                (key, value),
            ):
                return f"Saved {key} at {value}."

        if match := FORGET_PLACE.fullmatch(command):
            key = normalize_name(match["name"])
            async with self.connection.execute(
                "DELETE FROM semantic_memories WHERE kind = 'place' AND key = ?", (key,)
            ) as cursor:
                if cursor.rowcount == 0:
                    return f"There is no saved address for {key}."
            return f"Removed the saved address for {key}."

        return None

    async def find_places(self, text: str) -> dict[str, str]:
        query = normalize_name(text)
        rows = await self.connection.execute_fetchall(
            "SELECT key, value FROM semantic_memories WHERE kind = 'place' ORDER BY key"
        )
        return {
            key: value for key, value in rows
            if re.search(rf"(?<!\w){re.escape(key)}(?!\w)", query)
        }


@asynccontextmanager
async def open_semantic_memory(path: str | Path) -> AsyncIterator[SemanticMemory]:
    # Each memory mutation is a single, automatically committed statement.
    async with connect(path, isolation_level=None) as connection:
        async with connection.execute(
            """CREATE TABLE IF NOT EXISTS semantic_memories (
                   kind TEXT NOT NULL,
                   key TEXT NOT NULL,
                   value TEXT NOT NULL,
                   updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                   PRIMARY KEY (kind, key)
               )"""
        ):
            pass
        yield SemanticMemory(connection)
