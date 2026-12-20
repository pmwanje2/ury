import json
import sys
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch


class TestLast10PosInvoices(TestCase):
    def test_report_and_branch_filters(self):
        definition = json.loads(Path(__file__).with_name("last_10_pos_invoices.json").read_text())
        self.assertEqual(definition["report_type"], "Script Report")

        frappe = Mock()
        self.enterContext(patch.dict(sys.modules, {"frappe": frappe}))
        from ury.ury.report.last_10_pos_invoices.last_10_pos_invoices import execute

        columns = [
            "Invoice:Link/POS Invoice:160",
            "Date:Date:100",
            "Time:Time:100",
            "Customer:Link/Customer:160",
            "Order Type:Data:110",
            "Table:Data:100",
            "Grand Total:Currency:120",
            "Status:Data:110",
        ]
        for filters in (None, {}, {"branch": ""}, {"branch": "  "}, {"branch": None}):
            with self.subTest(filters=filters):
                self.assertEqual(execute(filters), (columns, []))
        frappe.db.sql.assert_not_called()

        row = ("INV-1", "2026-01-03", "12:00", "Customer", "", "", 10, "Paid")
        frappe.db.sql.return_value = [row]
        self.assertEqual(execute({"branch": "Test Branch"}), (columns, [list(row)]))
        frappe.db.sql.assert_called_once()
        query, params = frappe.db.sql.call_args.args
        self.assertEqual(params, {"branch": "Test Branch"})
        self.assertNotIn("Test Branch", query)
        self.assertIn(
            "WHERE a.docstatus = 1 AND a.branch = %(branch)s ORDER BY a.creation DESC LIMIT 10",
            " ".join(query.split()),
        )
