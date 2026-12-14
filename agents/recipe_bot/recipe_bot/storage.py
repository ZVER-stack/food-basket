from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable

from recipe_bot.models import PantryItem
from recipe_bot.normalize import canonical_ingredient, normalize_unit


class PantryStorage:
    """Small SQLite store for home stock, isolated by Telegram user."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._connection = sqlite3.connect(self.path)
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS pantry_items (
                    user_id TEXT NOT NULL,
                    ingredient TEXT NOT NULL,
                    quantity REAL,
                    unit TEXT NOT NULL,
                    quantity_assumed INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, ingredient)
                )
                """
            )
            columns = {row[1] for row in self._connection.execute("PRAGMA table_info(pantry_items)")}
            if "quantity_assumed" not in columns:
                self._connection.execute(
                    "ALTER TABLE pantry_items ADD COLUMN quantity_assumed INTEGER NOT NULL DEFAULT 0"
                )
            version = self._connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                # The earlier rule marked unqualified product names as one kilogram.
                self._connection.execute(
                    "UPDATE pantry_items SET quantity = NULL, quantity_assumed = 0 WHERE quantity_assumed = 1"
                )
                self._connection.execute("PRAGMA user_version = 1")

    def save_pantry(self, user_id: str | int, items: Iterable[PantryItem]) -> None:
        key = str(user_id).strip()
        if not key:
            raise ValueError("user_id must not be empty")
        normalized = [
            PantryItem(
                canonical_ingredient(item.ingredient),
                item.quantity,
                normalize_unit(item.unit, item.ingredient),
                item.quantity_assumed,
            )
            for item in items
        ]
        with self._connection:
            self._connection.execute("DELETE FROM pantry_items WHERE user_id = ?", (key,))
            self._connection.executemany(
                """
                INSERT INTO pantry_items (user_id, ingredient, quantity, unit, quantity_assumed)
                VALUES (?, ?, ?, ?, ?)
                """,
                [(key, item.ingredient, item.quantity, item.unit, item.quantity_assumed)
                 for item in normalized],
            )

    def load_pantry(self, user_id: str | int) -> tuple[PantryItem, ...]:
        rows = self._connection.execute(
            """
            SELECT ingredient, quantity, unit, quantity_assumed
            FROM pantry_items
            WHERE user_id = ?
            ORDER BY ingredient
            """,
            (str(user_id),),
        ).fetchall()
        return tuple(PantryItem(ingredient, quantity, unit, bool(assumed))
                     for ingredient, quantity, unit, assumed in rows)

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> "PantryStorage":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
