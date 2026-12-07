import sqlite3
import unittest
from unittest.mock import MagicMock, patch

import frappe
from ury.ury.api import ury_kot_display as display


class ProductionScope(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE tabBranch (name, branch, company);
            CREATE TABLE tabCompany (name, company_name);
            CREATE TABLE `tabURY User` (parent, parenttype, user);
            INSERT INTO tabBranch VALUES ('B1','First','C1'),('B2','Other','C2'),('B3','Third','C1');
            INSERT INTO tabCompany VALUES ('C1','First Co'),('C2','Other Co');
            INSERT INTO `tabURY User` VALUES ('B1','Branch','kitchen'),('B3','Branch','kitchen'),
                ('B2','Branch','other'),('B2','Other','kitchen');
        """)
        def sql(query, values=(), as_dict=False):
            if isinstance(values, str):
                values = (values,)
            return [dict(row) for row in db.execute(query.replace("%s", "?"), values)]
        self.enterContext(patch.object(frappe, "db", MagicMock())).sql.side_effect = sql
        self.session = self.enterContext(patch.object(frappe, "session", MagicMock()))
        self.session.user = "kitchen"
        self.roles = self.enterContext(patch.object(frappe, "get_roles", return_value=["Restaurant Kitchen"]))

    def test_all_own_assignments_and_distinct_companies(self):
        self.assertEqual(display.get_production_scope(), {
            "companies": [{"name": "C1", "company_name": "First Co"}],
            "branches": [{"name": "B1", "branch": "First", "company": "C1"},
                         {"name": "B3", "branch": "Third", "company": "C1"}],
        })

    def test_kitchen_admin(self):
        self.roles.return_value = ["URY Admin"]
        scope = display.get_production_scope()
        self.assertEqual([row["name"] for row in scope["branches"]], ["B1", "B2", "B3"])
        self.assertEqual([row["name"] for row in scope["companies"]], ["C1", "C2"])

    def test_guest(self):
        self.session.user = "Guest"
        with self.assertRaises(frappe.PermissionError):
            display.get_production_scope()
