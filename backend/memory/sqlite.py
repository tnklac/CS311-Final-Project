from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver


class PlaceMemory:
    def __init__(self, connection: aiosqlite.Connection) -> None:
        self.connection = connection

    async def initialize(self) -> None:
        async with self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS saved_places (
                name       TEXT PRIMARY KEY NOT NULL CHECK (length(trim(name)) > 0),
                address    TEXT NOT NULL CHECK (length(trim(address)) > 0),
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        ):
            pass

    async def save(self, name: str, address: str) -> None:
        async with self.connection.execute(
            """
            INSERT INTO saved_places (name, address) VALUES (?, ?)
            ON CONFLICT(name) DO UPDATE SET
                address = excluded.address,
                updated_at = CURRENT_TIMESTAMP
            """,
            (" ".join(name.split()).casefold(), address.strip()),
        ):
            pass

    async def get(self, name: str) -> str | None:
        async with self.connection.execute(
            "SELECT address FROM saved_places WHERE name = ?",
            (" ".join(name.split()).casefold(),),
        ) as cursor:
            row = await cursor.fetchone()
        return row[0] if row is not None else None


@asynccontextmanager
async def open_memory(path: str | Path) -> AsyncIterator[tuple[AsyncSqliteSaver, PlaceMemory]]:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    async with (
        AsyncSqliteSaver.from_conn_string(str(path)) as checkpointer,
        aiosqlite.connect(path, isolation_level=None) as connection,
    ):
        places = PlaceMemory(connection)
        await places.initialize()
        yield checkpointer, places
