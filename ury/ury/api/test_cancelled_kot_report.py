import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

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
        permissions = {"Branch": [{"doc": "West"}, {"doc": "East"}], "POS Profile": [{"doc": "Bar"}]}
        self.enterContext(patch.dict(sys.modules, {
            "frappe.permissions": SimpleNamespace(get_user_permissions=lambda user: permissions)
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
