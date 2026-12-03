"""Site-less regressions for waiter split authorization and POS table release."""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, mock_open, patch


class Row(SimpleNamespace):
    def get(self, key, default=None):
        return getattr(self, key, default)


class Doc:
    def __init__(self, **fields):
        for key, value in fields.items():
            setattr(self, key, value)

    def get(self, key, default=None):
        return getattr(self, key, default)

    def set(self, key, value):
        setattr(self, key, value)

    def append(self, field, value):
        row = Row(**value)
        row.name = f"{field}-{len(getattr(self, field)) + 1}"
        getattr(self, field).append(row)
        return row

    def remove(self, row):
        self.items.remove(row)

    def set_missing_values(self):
        return None

    def run_method(self, method):
        return None

    def calculate_taxes_and_totals(self):
        return None

    def insert(self):
        self.name = getattr(self, "name", None) or "POS-INV-SPLIT"

    def reload(self):
        return self

    def save(self):
        return None

    def as_dict(self):
        return {
            key: value
            for key, value in vars(self).items()
            if not key.startswith("_")
        }


class FakePdfWriter:
    def write(self, stream):
        stream.write(b"pdf")


class TestSplitBillAndPrintRelease(unittest.TestCase):
    load_print_api = True

    def setUp(self):
        self.framework = MagicMock()
        self.framework.PermissionError = PermissionError
        self.framework.ValidationError = ValueError
        self.framework._ = lambda *messages: messages[0]
        self.framework.whitelist = lambda *args, **kwargs: lambda function: function
        self.framework.session = SimpleNamespace(user="captain_a@example.com")
        self.framework.flags = SimpleNamespace(ury_bill_split=False)
        self.framework.db = MagicMock()
        self.framework.cache = MagicMock()
        self.framework.STANDARD_USERS = {"Administrator", "Guest"}
        self.framework.has_permission = MagicMock(return_value=True)
        self.framework.get_roles = MagicMock(return_value=["URY Captain"])
        self.framework.get_doc = MagicMock()
        self.framework.get_all = MagicMock()
        self.framework.get_value = MagicMock()
        self.framework.new_doc = MagicMock()
        self.framework.generate_hash = MagicMock(return_value="split-hash")
        self.framework.get_print = MagicMock()
        self.framework.publish_realtime = MagicMock()
        self.framework.log_error = MagicMock()

        def throw(message, exception=ValueError):
            raise exception(message)

        self.framework.throw = throw

        utils = ModuleType("frappe.utils")
        utils.add_to_date = MagicMock()
        utils.cint = lambda value: int(value or 0)
        utils.getdate = lambda value=None: value
        utils.flt = lambda value: float(value or 0)
        utils.get_datetime = lambda value: value
        utils.get_system_timezone = lambda: "Africa/Kampala"
        utils.now_datetime = lambda: None
        document = ModuleType("frappe.model.document")
        document.Document = object
        queries = ModuleType("erpnext.controllers.queries")
        queries.item_query = MagicMock()
        pos_api = ModuleType("ury.ury_pos.api")
        pos_api.getBranch = MagicMock(return_value="Branch A")
        pos_api.getBranchRoom = MagicMock(return_value="Main Hall")
        pos_api.getRoom = MagicMock(return_value=[{"name": "Main Hall"}])
        pos_api.posOpening = MagicMock(return_value=0)
        kot = ModuleType("ury.ury.api.ury_kot_generate")
        kot._execute_kot = MagicMock()
        kot.process_items_for_cancel_kot = MagicMock()
        printview = ModuleType("frappe.www.printview")
        printview.validate_print_permission = MagicMock()
        pypdf = ModuleType("pypdf")
        pypdf.PdfWriter = FakePdfWriter
        cryptography = ModuleType("cryptography")
        cryptography.x509 = MagicMock()
        cryptography_hazmat = ModuleType("cryptography.hazmat")
        cryptography_primitives = ModuleType("cryptography.hazmat.primitives")
        cryptography_primitives.hashes = MagicMock()
        cryptography_primitives.serialization = MagicMock()
        cryptography_asymmetric = ModuleType("cryptography.hazmat.primitives.asymmetric")
        cryptography_asymmetric.padding = MagicMock()
        modules = {
            "frappe": self.framework,
            "frappe.utils": utils,
            "frappe.model.document": document,
            "erpnext.controllers.queries": queries,
            "ury.ury_pos.api": pos_api,
            "ury.ury.api.ury_kot_generate": kot,
            "frappe.www.printview": printview,
            "pypdf": pypdf,
            "cryptography": cryptography,
            "cryptography.hazmat": cryptography_hazmat,
            "cryptography.hazmat.primitives": cryptography_primitives,
            "cryptography.hazmat.primitives.asymmetric": cryptography_asymmetric,
        }
        self.enterContext(patch.dict(sys.modules, modules))

        root = Path(__file__).resolve().parents[2]
        self.order = self._load(
            "ury.ury.doctype.ury_order.ury_order",
            root / "doctype/ury_order/ury_order.py",
        )
        if self.load_print_api:
            self.print_api = self._load(
                "ury.ury.api.ury_print",
                root / "api/ury_print.py",
            )

    def enterContext(self, context):
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    @staticmethod
    def _load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _profile():
        return SimpleNamespace(
            name="POS Profile",
            transfer_role_permissions=[],
            role_allowed_for_billing=[],
            remove_items=1,
            custom_enable_kot_reprint=0,
        )

    @staticmethod
    def _invoice(waiter="captain_a@example.com", items=None):
        rows = items or [Row(name="line-1", item_code="FOOD", item_name="Food", qty=2)]
        for row in rows:
            for field, value in {
                "rate": 100,
                "price_list_rate": 100,
                "base_price_list_rate": 100,
                "comment": None,
                "custom_course": None,
                "ury_held": 0,
                "cost_center": None,
                "uom": None,
                "conversion_factor": 1,
                "warehouse": None,
            }.items():
                if not hasattr(row, field):
                    setattr(row, field, value)
        return Doc(
            name="POS-INV-1",
            waiter=waiter,
            branch="Branch A",
            restaurant_table="T1",
            company="Company A", customer="Walk In",
            pos_profile="POS Profile",
            docstatus=0,
            invoice_printed=0,
            custom_merged_tables=None,
            custom_split_group=None,
            items=rows,
            payments=[],
        )

    def _wire_invoice(self, invoice, room="Main Hall"):
        profile = self._profile()
        self.enterContext(patch(
            "ury.ury_pos.outlet_context.get_authorized_outlets",
            return_value=[{"pos_profile": profile.name, "branch": invoice.branch}],
        ))
        self.framework.get_doc.side_effect = lambda doctype, name=None: (
            invoice if doctype == "POS Invoice" else profile
        )
        self.framework.db.get_value.side_effect = (
            lambda doctype, name, field: room
            if doctype == "URY Table" and field == "restaurant_room"
            else None
        )
        self.order.getBranch.return_value = "Branch A"
        self.order.getRoom.return_value = [{"name": "Main Hall"}]
        new_invoice = self._invoice(waiter=invoice.waiter, items=[])
        new_invoice.name = None
        self.framework.new_doc.return_value = new_invoice

    def test_reassigned_split_target_cannot_print_or_mark_printed(self):
        target = self._invoice(waiter='other@example.com')
        target.custom_split_group = 'group'
        self._wire_print(sibling_open=True)
        settings = SimpleNamespace(print_doc=MagicMock(return_value={'status': 'Success'}))
        docs = {'Network Printer Settings': settings, 'POS Invoice': target, 'POS Profile': self._profile()}
        self.framework.get_doc.side_effect = lambda dt, name, *, for_update=False: docs[dt]
        for endpoint in ('qz', 'network', 'socket'):
            with self.subTest(endpoint=endpoint), self.assertRaises(PermissionError):
                self._print_one(endpoint)
        self.framework.db.set_value.assert_not_called()
        self.framework.publish_realtime.assert_not_called()

    def test_split_bill_refuses_other_waiters_order(self):
        invoice = self._invoice(waiter="captain_b@example.com")
        self._wire_invoice(invoice)

        with self.assertRaisesRegex(PermissionError, r"\[POS-SPLIT-NOT-PERMITTED\]"):
            self.order.split_bill(invoice.name, [{"name": "line-1", "qty": 1}])

    def test_without_reservation_control_whole_ticket_moves_and_mixed_ticket_stays(self):
        from ury.ury.api.kitchen_ticket_history import ticket_ownership

        invoice = self._invoice(items=[Row(name='row1',item_code='Tea',item_name='Tea',qty=1,reservation_line_key='seat'),
                                       Row(name='row2',item_code='Tea',item_name='Tea',qty=1,reservation_line_key='other')])
        self._wire_invoice(invoice)
        self.enterContext(patch.object(self.order, 'get_branch_stock_policy', return_value=Row(reservation_control_enabled=False)))
        def rows(dt, **kw):
            if dt == 'URY KOT': return ['whole', 'mixed']
            if dt != 'URY KOT Items': return []
            return [Row(reservation_line_key='ref:Tea:seat')] + ([Row(reservation_line_key=None)]
                if kw['filters']['parent'] == 'mixed' else [])
        self.framework.get_all.side_effect = rows
        self.order.split_bill(invoice.name, [{'name':'row1', 'qty':1}])
        child = self.framework.new_doc.return_value
        self.assertFalse(any(write.args[0] == "URY KOT" for write in self.framework.db.set_value.call_args_list))
        # Only the whole ticket transfers. The mixed ticket remains with its issuer by default.
        self.assertEqual(ticket_ownership(invoice), {"whole": child.name})
        self.assertEqual(ticket_ownership(child), {"whole": True})

    def test_unidentified_released_dish_cannot_be_detached_from_reservation(self):
        invoice = self._invoice()
        self._wire_invoice(invoice)
        self.enterContext(patch.object(self.order, 'get_branch_stock_policy', return_value=Row(reservation_control_enabled=True)))
        self.framework.get_all.side_effect = lambda dt, **kw: (
            ['ticket'] if dt == 'URY KOT' else [Row(item='FOOD', reservation_line_key=None)]
        )
        with self.assertRaisesRegex(ValueError, r"\[POS-SPLIT-RESERVED-KOT\]"):
            self.order.split_bill(invoice.name, [{'name': 'line-1', 'qty': 1}])
        self.framework.new_doc.assert_not_called()

    def test_split_bill_refuses_room_outside_assignment(self):
        invoice = self._invoice(waiter="captain_a@example.com")
        self._wire_invoice(invoice, room="Back Room")

        with self.assertRaisesRegex(PermissionError, "outside your assigned room"):
            self.order.split_bill(invoice.name, [{"name": "line-1", "qty": 1}])

    def test_split_bill_allows_owning_captain(self):
        invoice = self._invoice(waiter="captain_a@example.com")
        self._wire_invoice(invoice)

        result = self.order.split_bill(invoice.name, [{"name": "line-1", "qty": 1}])

        self.assertEqual(result, {"source_invoice": "POS-INV-1", "new_invoice": "POS-INV-SPLIT",
                                  "covers": {"source": 0, "new": [0]}})

    def _wire_context(self, invoice, user="captain_a@example.com"):
        table = Doc(
            name="T1",
            branch="Branch A",
            restaurant_room="Main Hall",
            as_dict=lambda: {"name": "T1", "branch": "Branch A"},
        )
        profile = self._profile()
        self.framework.session.user = user
        self.framework.get_doc.side_effect = lambda doctype, name=None: (
            table if doctype == "URY Table" else invoice if doctype == "POS Invoice" else profile
        )
        self.framework.get_all.side_effect = (
            lambda doctype, **kwargs: [Row(name=invoice.name, restaurant_table=invoice.restaurant_table)] if doctype == "POS Invoice" and invoice else []
        )
        self.framework.db.exists.return_value = "POS Profile"
        self.order.getBranch.return_value = "Branch A"
        self.order.getRoom.return_value = [{"name": "Main Hall"}]
        self.framework.get_roles.return_value = ["URY Captain"]

    def _wire_enabled_profiles(self, profiles):
        from ury.ury_pos import outlet_context

        def get_all(doctype, **kwargs):
            if doctype == "POS Profile":
                return [dict(row, branch="Branch A") for row in profiles
                        if row["disabled"] == kwargs["filters"].get("disabled")]
            return []

        self.enterContext(patch.object(outlet_context, "frappe", self.framework))
        self.enterContext(patch.object(outlet_context, "_header_pos_profile", return_value=None))
        self.enterContext(patch.object(outlet_context, "_user_branch_memberships", return_value={"Branch A"}))
        self.framework.get_all.side_effect = get_all
        self.framework.db.get_value.return_value = 1

    def test_free_table_uses_enabled_profile(self):
        self._wire_context(None)
        self._wire_enabled_profiles([{"name": "Disabled", "disabled": 1}, {"name": "Active", "disabled": 0}])
        result = self.order.get_table_order_context("T1")
        self.framework.get_doc.assert_any_call("POS Profile", "Active")
        self.assertTrue(result["permissions"]["view"])

    def test_free_table_with_only_disabled_profile_denies_view(self):
        self._wire_context(None)
        self._wire_enabled_profiles([{"name": "Disabled", "disabled": 1}])
        self.assertFalse(self.order.get_table_order_context("T1")["permissions"]["view"])

    def test_context_split_bill_flag(self):
        cases = (
            ("owner with two lines", self._invoice(items=[Row(name="a", qty=1), Row(name="b", qty=1)]), "captain_a@example.com", True),
            ("owner with quantity two", self._invoice(items=[Row(name="a", qty=2)]), "captain_a@example.com", True),
            ("other waiter", self._invoice(waiter="captain_b@example.com"), "captain_a@example.com", False),
            ("owner with one unit line", self._invoice(items=[Row(name="a", qty=1)]), "captain_a@example.com", False),
            ("no order", None, "captain_a@example.com", False),
        )
        for label, invoice, user, expected in cases:
            with self.subTest(label=label):
                self._wire_context(invoice, user)
                result = self.order.get_table_order_context("T1")
                self.assertEqual(result["permissions"]["split_bill"], expected)

    def test_table_order_lookups_select_the_oldest_open_invoice_after_split(self):
        original = self._invoice(items=[Row(name="original-line", qty=1)])
        original.name = "POS-INV-1"
        sibling = self._invoice(items=[Row(name="sibling-line", qty=1)])
        sibling.name = "POS-INV-2"
        table = Doc(
            name="T1",
            branch="Branch A",
            restaurant_room="Main Hall",
            as_dict=lambda: {"name": "T1", "branch": "Branch A"},
        )
        profile = self._profile()
        invoices = {original.name: original, sibling.name: sibling}
        self.framework.get_doc.side_effect = lambda doctype, name=None: (
            table if doctype == "URY Table" else profile if doctype == "POS Profile" else invoices[name]
        )
        self.framework.get_all.side_effect = lambda doctype, **kwargs: (
            [Row(name="POS-INV-1", restaurant_table="T1"), Row(name="POS-INV-2", restaurant_table="T1")]
            if doctype == "POS Invoice" and kwargs.get("order_by") == "creation asc"
            else [Row(name="POS-INV-2", restaurant_table="T1"), Row(name="POS-INV-1", restaurant_table="T1")]
            if doctype == "POS Invoice"
            else []
        )
        self.framework.get_value.side_effect = lambda doctype, name, fields: (
            ("Restaurant A", "Branch A", "Main Hall")
            if doctype == "URY Table" and isinstance(fields, list)
            else None
        )
        self.framework.db.get_value.side_effect = lambda *args, **kwargs: (
            "Menu A" if len(args) >= 3 and args[0] == "URY Restaurant" and args[2] == "active_menu" else None
        )
        self.framework.db.exists.return_value = "POS Profile"
        self.order.getBranch.return_value = "Branch A"
        self.order.getRoom.return_value = [{"name": "Main Hall"}]
        self.framework.get_roles.return_value = ["URY Captain"]
        self.enterContext(patch.object(self.order, "_reconcile_invoice_merged_tables", return_value=None))

        self.assertEqual(self.order.get_order_invoice(table="T1").name, "POS-INV-1")
        self.assertEqual(self.order.get_table_order_context("T1")["order"]["name"], "POS-INV-1")

    def test_guest_first_qr_order_after_split_lands_on_the_original_bill(self):
        """Guest QR add_customer_items shares this lookup (session.invoice is None
        until the first round). After a waiter split, the guest's first round must
        land on the original (oldest) open bill, the same one the waiter reloads and
        URY's merge treats as primary; a guest already bound to a bill keeps it."""
        original = self._invoice(items=[Row(name="original-line", qty=1)])
        original.name = "POS-INV-1"
        sibling = self._invoice(items=[Row(name="sibling-line", qty=1)])
        sibling.name = "POS-INV-2"
        invoices = {original.name: original, sibling.name: sibling}
        seen = []

        def get_all(doctype, **kwargs):
            if doctype != "POS Invoice":
                return []
            seen.append(kwargs)
            # Frappe's POS Invoice default sort is creation DESC (newest first).
            newest_first = [Row(name="POS-INV-2", restaurant_table="T1"), Row(name="POS-INV-1", restaurant_table="T1")]
            bound = (kwargs.get("filters") or {}).get("name")
            if bound:
                newest_first = [row for row in newest_first if row.name == bound]
            return list(reversed(newest_first)) if kwargs.get("order_by") == "creation asc" else newest_first

        self.framework.get_all.side_effect = get_all
        self.framework.get_doc.side_effect = lambda doctype, name=None: invoices.get(name, MagicMock())
        self.framework.get_value.side_effect = lambda doctype, name, fields=None: (
            ("Restaurant A", "Branch A", "Main Hall") if isinstance(fields, list) else None
        )
        self.framework.db.get_value.side_effect = lambda *args, **kwargs: (
            "Menu A" if len(args) >= 3 and args[2] == "active_menu" else None
        )
        self.enterContext(patch.object(self.order, "_reconcile_invoice_merged_tables", return_value=None))

        _invoice, first_round = self.order._resolve_or_create_pos_invoice(
            table="T1", invoiceNo=None, order_type="Dine In", is_payment=None,
            check_permission=False, override_branch="Branch A",
        )
        self.assertEqual(first_round, "POS-INV-1")

        _invoice, bound = self.order._resolve_or_create_pos_invoice(
            table="T1", invoiceNo="POS-INV-2", order_type="Dine In", is_payment=None,
            check_permission=False, override_branch="Branch A",
        )
        self.assertEqual(bound, "POS-INV-2")

    def _wire_print(self, sibling_open):
        self.invoice_printed = 0
        self.table_occupied = 1
        self.table_releases = []
        invoice = self._invoice()
        settings = SimpleNamespace(server_ip="127.0.0.1", port=631, printer_name="receipt")
        self.framework.get_doc.side_effect = lambda doctype, name=None, *, for_update=False: (
            settings if doctype == "Network Printer Settings" else invoice
        )
        self.framework.get_print.return_value = FakePdfWriter()
        self.framework.db.get_value.side_effect = self._print_get_value
        self.framework.db.set_value.side_effect = self._print_set_value
        self.framework.get_all.side_effect = lambda doctype, **kwargs: self._print_get_all(
            doctype, kwargs, sibling_open
        )

        cups = ModuleType("cups")
        cups.setServer = MagicMock()
        cups.setPort = MagicMock()
        cups.Connection = MagicMock(return_value=SimpleNamespace(printFile=MagicMock()))
        self.enterContext(patch.dict(sys.modules, {"cups": cups}))
        fulfilment = ModuleType("ury.ury.api.ury_fulfilment_posting_service")
        fulfilment.trigger_manufacture_on_bill_print = MagicMock()
        self.enterContext(patch.dict(sys.modules, {fulfilment.__name__: fulfilment}))

    def _print_get_value(self, doctype, name, field):
        if doctype == "POS Invoice" and isinstance(field, list):
            return ("T1", self.invoice_printed, "POS-INV-1")
        if doctype == "POS Invoice" and field == "restaurant_table":
            return "T1"
        if doctype == "POS Invoice" and field == "invoice_printed":
            return self.invoice_printed
        if doctype == "URY Table" and field == "restaurant_room":
            return "Main Hall"
        if doctype == "URY Table" and field == "occupied":
            return self.table_occupied
        if doctype == "POS Profile" and field == "print_format":
            return "Receipt"
        return None

    def _print_set_value(self, doctype, name, field, value=None, **kwargs):
        if doctype == "POS Invoice" and isinstance(field, dict):
            self.invoice_printed = field["invoice_printed"]
        if doctype == "URY Table" and isinstance(field, dict) and field.get("occupied") == 0:
            self.table_occupied = 0
            self.table_releases.append(name)

    @staticmethod
    def _print_get_all(doctype, kwargs, sibling_open):
        if doctype == "URY Table":
            return [Row(name="T1", merged_with=None, occupied=1)]
        if doctype != "POS Invoice":
            return []
        filters = kwargs.get("filters", {})
        if "restaurant_table" in filters:
            rows = [Row(name="POS-INV-1", invoice_printed=1)]
            if sibling_open:
                rows.append(Row(name="POS-INV-2", invoice_printed=0))
            return rows
        return []

    def _print_one(self, endpoint):
        if endpoint == "network":
            with patch("builtins.open", mock_open()):
                return self.print_api.network_printing(
                    "POS Invoice", "POS-INV-1", "Printer", "Receipt"
                )
        if endpoint == "qz":
            return self.print_api.qz_print_update("POS-INV-1")
        return self.print_api.print_pos_page("POS Invoice", "POS-INV-1", "Receipt")

    def test_print_keeps_table_occupied_while_sibling_open(self):
        for endpoint in ("qz", "browser"):
            with self.subTest(endpoint=endpoint):
                self._wire_print(sibling_open=True)
                result = self._print_one(endpoint)
                self.assertEqual(result, "Success" if endpoint == "network" else ({"status": "Success"} if endpoint == "qz" else None))
                self.assertEqual(self.table_releases, [])
                self.assertEqual(self.table_occupied, 1)

    def test_print_releases_table_when_last_sibling_printed(self):
        for endpoint in ("qz", "browser"):
            with self.subTest(endpoint=endpoint):
                self._wire_print(sibling_open=False)
                self._print_one(endpoint)
                self.assertEqual(self.table_releases, ["T1"])
                self.assertEqual(self.table_occupied, 0)

    def test_desk_print_keeps_table_occupied_while_sibling_open(self):
        self._wire_print(sibling_open=True)
        self.assertTrue(self.order.release_tables_after_print("POS-INV-1"))
        self.assertEqual(self.table_releases, [])
        self.assertEqual(self.table_occupied, 1)

    def test_desk_print_releases_table_when_last_sibling_printed(self):
        self._wire_print(sibling_open=False)
        self.assertTrue(self.order.release_tables_after_print("POS-INV-1"))
        self.assertEqual(self.table_releases, ["T1"])
        self.assertEqual(self.table_occupied, 0)


if __name__ == "__main__":
    unittest.main()
