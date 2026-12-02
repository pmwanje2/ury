import importlib
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


PATCH = "ury.patches.v2_0.add_pos_invoice_discount_meta"


class TestDiscountMetaPatch(unittest.TestCase):
    def test_registered_once_after_model_sync(self):
        manifest = (Path(__file__).resolve().parents[2] / "patches.txt").read_text().splitlines()
        self.assertEqual(manifest.count(PATCH), 1)
        self.assertGreater(manifest.index(PATCH), manifest.index("[post_model_sync]"))

    def test_upgrade_installs_only_canonical_field_once(self):
        migration = importlib.import_module(PATCH)
        from ury.setup_customizations import get_custom_fields

        field = next(f for f in get_custom_fields()["POS Invoice"] if f["fieldname"] == "ury_discount_meta")
        installed = {}
        def create(fields):
            self.assertEqual(fields, {"POS Invoice": [field]})
            installed["POS Invoice-ury_discount_meta"] = field

        with (patch.object(migration.frappe, "db", new=Mock()) as db,
              patch.object(migration, "create_custom_fields", side_effect=create) as upsert):
            db.exists.side_effect = lambda dt, name: dt == "Custom Field" and name in installed
            migration.execute()
            migration.execute()
            upsert.assert_called_once()
