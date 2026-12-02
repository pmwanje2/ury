"""Exercise the pre-model conversion and the post-fixture index independently."""
import unittest
from unittest.mock import patch

from ury.patches.v3_46 import convert_staff_beneficiary as migration


class TestConversion(unittest.TestCase):
    def setUp(self):
        self.api = self.enterContext(patch.object(migration, "frappe"))
        self.db = self.api.db
        self.db.db_type = "mariadb"
        self.db.get_value.return_value = "Link"
        self.db.has_column.return_value = True

    def ddl(self):
        return [" ".join(call.args[0].split()) for call in self.db.sql_ddl.call_args_list]

    def test_legacy_link_then_fixture_index(self):
        migration.execute()
        self.db.set_value.assert_called_once_with(
            "Custom Field", "POS Invoice-custom_staff_beneficiary",
            {"fieldtype": "Small Text", "options": None, "search_index": 0},
        )
        self.api.clear_cache.assert_called_once_with(doctype="POS Invoice")
        self.db.updatedb.assert_called_once_with("POS Invoice")
        self.db.get_value.return_value = "Small Text"
        migration.ensure_index()
        self.assertEqual(self.ddl(), [
            "DROP INDEX IF EXISTS custom_staff_beneficiary_index ON `tabPOS Invoice`",
            "CREATE INDEX IF NOT EXISTS idx_pos_inv_staff_beneficiary "
            "ON `tabPOS Invoice` (custom_staff_beneficiary(140), docstatus)",
        ])

    def test_already_small_text_only_ensures_index(self):
        self.db.get_value.return_value = "Small Text"
        migration.execute()
        migration.ensure_index()
        self.db.set_value.assert_not_called()
        self.db.updatedb.assert_not_called()
        self.assertEqual(len(self.ddl()), 1)
        self.assertIn("CREATE INDEX IF NOT EXISTS", self.ddl()[0])

    def test_missing_field_or_column(self):
        for field, table, column in ((None, True, True), ("Link", True, False), ("Link", False, False)):
            with self.subTest(field=field, table=table, column=column):
                self.db.reset_mock()
                self.db.table_exists.return_value = table
                self.db.has_column.side_effect = None if table else AssertionError("no table")
                self.db.get_value.return_value = field
                self.db.has_column.return_value = column
                migration.execute()
                migration.ensure_index()
                self.db.set_value.assert_not_called()
                self.db.updatedb.assert_not_called()
                self.db.sql_ddl.assert_not_called()

    def test_postgres_uses_no_mariadb_ddl(self):
        self.db.db_type = "postgres"
        migration.execute()
        migration.ensure_index()
        self.db.sql_ddl.assert_not_called()
