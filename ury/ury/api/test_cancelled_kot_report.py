import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from ury.ury.api.kitchen_ticket_history import pending_cancellation_items
from ury.ury_pos import test_void_sent_and_cancel as fixture

START = "2026-01-03"
END = "2026-01-05"


class TestCancelledKotReport(TestCase):
    def setUp(self):
        import sys

        fixture.TestSentItemVoidAndCancelOrder.setUp(self)
        self.execute = importlib.import_module("ury.ury.report.cancelled_kot's.cancelled_kot's").execute
        path = next(Path(__file__).resolve().parents[1].glob("report/cancelled_kot*/*.json"))
        self.definition = json.loads(path.read_text())
        self.report = Mock(query=self.definition["query"])
        self.report.execute_query_report.side_effect = self.bind_query
        self.enterContext(patch.object(self.h.frappe, "get_doc", return_value=self.report))
        self.ledger = self.enterContext(patch.object(self.h.frappe.db, "sql", return_value=[]))
        self.enterContext(patch.object(self.h.frappe, "get_roles", return_value=["Auditor"]))
        self.permissions = {"Branch": [{"doc": "West"}, {"doc": "East"}], "POS Profile": [{"doc": "Bar"}]}
        self.enterContext(patch.dict(sys.modules, {
            "frappe.permissions": SimpleNamespace(get_user_permissions=lambda user: self.permissions)
        }))
        self.branches = self.enterContext(patch.object(self.h.frappe, "get_all"))

    def bind_query(self, params):
        # Exercise all placeholders in the shipped SQL, as the database driver does.
        self.assertNotIn("%(", self.report.query % params)
        self.assertIn("b.branch IN %(branches)s", self.report.query)
        self.assertIn("b.pos_profile IN %(allowed_profiles)s", self.report.query)
        self.assertEqual(tuple(params["allowed_profiles"]), ("Bar",))
        self.assertEqual((str(params["start_date"]), str(params["end_date"])), (START, END))
        return [["Branch"], [[branch] for branch in params["branches"]]]

    def test_ticket_owner_json_columns_match_kot_and_invoice_collation(self):
        self.branches.return_value = [SimpleNamespace(name="West", company="Co")]
        self.execute({"from_date": START, "to_date": END, "branch": "West"})
        sql = " ".join(self.report.query.split())
        for index, field in enumerate(("ticket", "invoice")):
            with self.subTest(field=field):
                self.assertIn(
                    f"{field} VARCHAR(140) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci PATH '$[{index}]'",
                    sql,
                )

    def test_standard_dates_without_branch(self):
        self.branches.return_value = [SimpleNamespace(name=b, company="Co") for b in ("East", "West")]
        _, rows = self.execute({"from_date": START, "to_date": END, "branches": ["Elsewhere"]})
        self.assertEqual(rows, [["East"], ["West"]])
        self.assertEqual(self.branches.call_args.kwargs["filters"]["name"], ["in", ["East", "West"]])
        branch = next(f for f in self.definition["filters"] if f["fieldname"] == "branch")
        self.assertFalse(branch["mandatory"])

    def test_legacy_dates_and_explicit_branch(self):
        self.branches.return_value = [SimpleNamespace(name="West", company="Co")]
        _, rows = self.execute({"start_date": START, "end_date": END, "branch": "West"})
        self.assertEqual(rows, [["West"]])
        self.assertEqual(self.branches.call_args.kwargs["filters"]["name"], "West")

    def test_standard_dates_with_explicit_branch(self):
        self.branches.return_value = [SimpleNamespace(name="West", company="Co")]
        _, rows = self.execute({"from_date": START, "to_date": END, "branch": "West"})
        self.assertEqual(rows, [["West"]])

    def test_invalid_date_ranges(self):
        self.branches.return_value = [SimpleNamespace(name="West", company="Co")]
        for start, end in [(END, START), ("invalid", END)]:
            with self.subTest(start=start, end=end), self.assertRaises(self.h.frappe.ValidationError):
                self.execute({"from_date": start, "to_date": end, "branch": "West"})

    def test_unpermitted_branch(self):
        with self.assertRaises(self.h.frappe.PermissionError):
            self.execute({"branch": "Elsewhere", "from_date": START, "to_date": END})
        self.ledger.assert_not_called()
        self.report.execute_query_report.assert_not_called()

    def test_empty_branch_scope(self):
        self.branches.return_value = []
        _, rows = self.execute({"branch": " ", "from_date": START, "to_date": END})
        self.assertEqual(rows, [])
        self.ledger.assert_not_called()
        self.report.execute_query_report.assert_not_called()

    def test_disjoint_branch_grants(self):
        self.permissions["Branch"] = [
            {"doc": "West", "applicable_for": "URY KOT"},
            {"doc": "East", "applicable_for": "POS Invoice"},
        ]
        _, rows = self.execute({"branch": " "})
        self.assertEqual(rows, [])
        with self.assertRaises(self.h.frappe.PermissionError):
            self.execute({"branch": "West"})
        self.report.execute_query_report.assert_not_called()
        self.ledger.assert_not_called()

    def test_pending_count_binds_permitted_branches_and_profiles(self):
        self.branches.return_value = [SimpleNamespace(name=b, company="Co") for b in ("East", "West")]
        self.ledger.return_value = [[1]]
        self.assertEqual(pending_cancellation_items(self.h.frappe, "", START), 1)
        query, params = self.ledger.call_args.args
        self.assertIn("b.branch IN %(branches)s", query)
        self.assertEqual(params["branches"], ("East", "West"))
        self.assertIn("b.pos_profile IN %(allowed_profiles)s", query)
        self.assertEqual(params["allowed_profiles"], ("Bar",))

    def test_pending_count_with_empty_scope(self):
        self.branches.return_value = []
        self.assertEqual(pending_cancellation_items(self.h.frappe, None, START), 0)
        self.ledger.assert_not_called()

    def set_disjoint_profile_grants(self):
        self.permissions["POS Profile"] = [
            {"doc": "Bar", "applicable_for": "URY KOT"},
            {"doc": "Cafe", "applicable_for": "POS Invoice"},
        ]

    def test_disjoint_branch_and_profile_grants(self):
        from ury.ury.report_api.void_scope import report_scope

        self.permissions["Branch"] = [
            {"doc": "West", "applicable_for": "URY KOT"},
            {"doc": "East", "applicable_for": "POS Invoice"},
        ]
        self.set_disjoint_profile_grants()
        with self.subTest("report"):
            self.assertEqual(self.execute({"branch": ""})[1], [])
        with self.subTest("pending"):
            self.assertEqual(pending_cancellation_items(self.h.frappe, "", START), 0)
        with self.assertRaises(self.h.frappe.PermissionError):
            self.execute({"branch": "West"})
        with self.assertRaises(self.h.frappe.PermissionError):
            report_scope(profile="Bar")
        self.report.execute_query_report.assert_not_called()
        self.ledger.assert_not_called()

    def test_disjoint_profiles_with_explicit_branch(self):
        self.set_disjoint_profile_grants()
        self.branches.return_value = [SimpleNamespace(name="West", company="Co")]
        self.assertEqual(self.execute({"branch": "West"})[1], [])
        # A branch outside the caller's company scope is still unauthorized.
        self.branches.return_value = []
        with self.assertRaises(self.h.frappe.PermissionError):
            self.execute({"branch": "West"})
        self.report.execute_query_report.assert_not_called()
        self.ledger.assert_not_called()
