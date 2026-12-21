from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from recipe_bot.models import PantryItem
from recipe_bot.storage import PantryStorage


class PantryStorageTests(unittest.TestCase):
    def test_users_have_isolated_pantry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "recipe_bot.sqlite3"
            with PantryStorage(path) as storage:
                storage.save_pantry("user-1", [PantryItem("рис", 200, "g")])
                storage.save_pantry("user-2", [PantryItem("яйцо", 3, "pcs")])
                self.assertEqual("рис", storage.load_pantry("user-1")[0].ingredient)
                self.assertEqual("яйцо", storage.load_pantry("user-2")[0].ingredient)

    def test_save_replaces_previous_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "recipe_bot.sqlite3"
            with PantryStorage(path) as storage:
                storage.save_pantry("user", [PantryItem("рис", 200, "g")])
                storage.save_pantry("user", [PantryItem("рис", 450, "g")])
                self.assertEqual(450, storage.load_pantry("user")[0].quantity)


if __name__ == "__main__":
    unittest.main()
