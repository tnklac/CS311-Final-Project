import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from aiosqlite import Connection, connect


NAME = r"[\w][\w' -]*?"
COMMANDS = (
    (
        "place", "address",
        rf"(?:remember that my (?P<name>{NAME}) is at|"
        rf"update my (?P<update>{NAME}) address to) (?P<value>[^\r\n?]+?)",
        rf"forget my (?P<name>{NAME}) address",
    ),
    (
        "device_alias", "device alias",
        rf"(?:remember device alias|update device alias) (?P<name>{NAME}) "
        r"(?:as|to) (?P<value>[a-z0-9_]+\.[a-z0-9_]+)",
        rf"forget device alias (?P<name>{NAME})",
    ),
    (
        "contact", "contact",
        rf"(?:remember contact|update contact) (?P<name>{NAME}) "
        r"(?:as|to) (?P<value>[\w.!#$%&'*+/=?^\x60{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+)",
        rf"forget contact (?P<name>{NAME})",
    ),
)


def normalize_name(name: str) -> str:
    return " ".join(name.casefold().split())


class SemanticMemory:
    def __init__(self, connection: Connection):
        self.connection = connection

    async def apply_command(self, text: str) -> str | None:
        command = text.strip()
        for kind, label, save, forget in COMMANDS:
            if match := re.fullmatch(rf"{save}\.?", command, re.IGNORECASE):
                key = normalize_name(match["name"] or match["update"])
                value = match["value"].strip()
                if not value or value == ".":
                    return "What address would you like to save? Please include it in the command."
                async with self.connection.execute(
                    """INSERT INTO semantic_memories (kind, key, value) VALUES (?, ?, ?)
                       ON CONFLICT (kind, key) DO UPDATE
                       SET value = excluded.value, updated_at = CURRENT_TIMESTAMP""",
                    (kind, key, value),
                ):
                    if kind == "place":
                        return f"Saved {key} at {value}."
                    return f"Saved {label} {key} as {value}."

            if match := re.fullmatch(rf"{forget}\.?", command, re.IGNORECASE):
                key = normalize_name(match["name"])
                async with self.connection.execute(
                    "DELETE FROM semantic_memories WHERE kind = ? AND key = ?", (kind, key)
                ) as cursor:
                    if cursor.rowcount == 0:
                        return f"There is no saved {label} for {key}."
                return f"Removed the saved {label} for {key}."

        return None

    async def find_facts(self, text: str) -> dict[str, dict[str, str]]:
        query = normalize_name(text)
        rows = await self.connection.execute_fetchall(
            "SELECT kind, key, value FROM semantic_memories ORDER BY kind, key"
        )
        facts: dict[str, dict[str, str]] = {}
        for kind, key, value in rows:
            if re.search(rf"(?<!\w){re.escape(key)}(?!\w)", query):
                facts.setdefault(kind, {})[key] = value
        return facts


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
