"""Transaction and permission contracts on the disposable Frappe site."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from types import SimpleNamespace
from pathlib import Path

from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe

from ury.ury.api import ury_print as receipts
from ury.ury.api.ury_kot_display import get_production_units


def row(doctype, **fields):
    doc = frappe.get_doc(dict(doctype=doctype, **fields))
    doc.db_insert()
    return doc


@contextmanager
def occupied_table_with_two_checks(table):
    from ury.ury.doctype.ury_order import ury_order as order

    printed, unprinted = table + "-1", table + "-2"
    row("URY Table", name=table, occupied=1, seating_checks=frappe.as_json([printed, unprinted]))
    for name, printed_flag, waiter in ((printed, 1, "other-waiter"), (unprinted, 0, "waiter-001")):
        row("POS Invoice", name=name, restaurant_table=table, invoice_printed=printed_flag,
            waiter=waiter, docstatus=0, customer="Guest A", custom_tax_exempt=1,
            custom_serving_period="Dinner", selling_price_list="Standard Selling")
    with patch.object(order, "getBranch", return_value=None), patch.object(
        order, "get_restaurant_and_menu_name", return_value=(None, None, None)
    ), patch.object(order, "_active_captain_profile", return_value=None):
        yield order


class SiteContracts(TestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.set_user, "Administrator")
        self.prefix = "R2-" + uuid4().hex[:10]

    def prepare(self, docstatus=1):
        self.table = row("URY Table", name=self.prefix, occupied=1)
        self.invoice = row("POS Invoice", name=self.prefix, restaurant_table=self.table.name,
                           invoice_printed=0, docstatus=docstatus, grand_total=100)
        self.enterContext(patch("frappe.www.printview.get_html_and_style",
                                return_value={"html": "<p>Guest check</p>", "style": ""}))
        return receipts.prepare_receipt_delivery(self.invoice.name, str(uuid4()))

    def test_profileless_receipt_requires_reason_at_zero_free_print_till(self):
        from ury.ury_pos.floor_actions import bill_print_state

        invoice = row("POS Invoice", name=self.prefix, branch="Main")
        till = row("POS Profile", name=self.prefix, branch="Main", custom_max_free_bill_prints=0)
        self.enterContext(patch("ury.ury_pos.api.getBranch", return_value="Main"))
        self.enterContext(patch("ury.ury_pos.outlet_context.assert_outlet_access"))
        self.enterContext(patch("ury.ury_pos.tax_determination.validate_efris_readiness"))
        self.enterContext(patch("frappe.get_roles", return_value=["URY Cashier"]))
        state = bill_print_state(invoice.name, pos_profile=till.name)
        self.assertTrue(state["requires_reason"])
        self.assertEqual(state["approval"], "manager")
        with self.assertRaisesRegex(frappe.ValidationError, "POS-REASON-REQUIRED"):
            receipts.prepare_receipt_delivery(invoice.name, str(uuid4()), pos_profile=till.name)
        self.assertFalse(frappe.db.exists("URY Receipt Delivery", {"invoice": invoice.name}))

    def test_profileless_print_rejects_unauthorized_and_cross_branch_tills(self):
        invoice = row("POS Invoice", name=self.prefix, branch="Main")
        till = row("POS Profile", name=self.prefix, branch="Other")
        self.enterContext(patch("ury.ury_pos.api.getBranch", return_value="Main"))
        self.enterContext(patch("ury.ury_pos.tax_determination.validate_efris_readiness"))
        access = self.enterContext(patch("ury.ury_pos.outlet_context.assert_outlet_access"))
        for print_check in (
            lambda: receipts.prepare_receipt_delivery(invoice.name, str(uuid4()), pos_profile=till.name),
            lambda: receipts.select_network_printer(till.name, invoice.name),
            lambda: receipts.network_printing("POS Invoice", invoice.name, "Printer", pos_profile=till.name),
        ):
            for authorized in (False, True):
                with self.subTest(print_check=print_check, authorized=authorized):
                    access.side_effect = None if authorized else frappe.PermissionError("Outlet denied")
                    with self.assertRaises(frappe.PermissionError):
                        print_check()
        self.assertFalse(frappe.db.exists("URY Receipt Delivery", {"invoice": invoice.name}))

    def test_policy_self_print_with_required_reason_and_note(self):
        from ury.ury_pos import floor_actions

        company = row("Company", name=self.prefix, company_name=self.prefix)
        cashier = row("User", name=self.prefix + "@example.com", enabled=1)
        profile = row("POS Profile", name=self.prefix, company=company.name, custom_max_free_bill_prints=0)
        doc = row("POS Invoice", name=self.prefix, company=company.name, pos_profile=profile.name)
        row("POS Privilege Rule", name=self.prefix, company=company.name, pos_profile=profile.name,
            role="URY Cashier", privilege="reprint_bill", may_perform=1, requires_reason=1)
        row("POS Reason", name=self.prefix, code=self.prefix, description="Duplicate requested",
            applies_to="reprint_bill", requires_note=1, disabled=0)

        self.enterContext(patch.dict(frappe.session, user=cashier.name))
        self.enterContext(patch("frappe.get_roles", return_value=["URY Cashier"]))
        self.enterContext(patch("ury.ury_pos.override._is_outlet_member", return_value=True))
        self.enterContext(patch("ury.ury_pos.api.getBranch", return_value="Main"))
        self.enterContext(patch.object(type(doc), "check_permission"))
        self.assertEqual(floor_actions.bill_print_state(doc.name)["approval"], "self")
        with self.assertRaisesRegex(frappe.ValidationError, r"\[POS-REASON-NOTE-REQUIRED\].*at least 4 characters"):
            floor_actions.authorize_and_count_bill_print(doc.name, reason=self.prefix, reason_note="Jam")
        result = floor_actions.authorize_and_count_bill_print(doc.name, reason=self.prefix, reason_note="Jams")
        self.assertEqual(result["approver"], cashier.name)
        self.assertEqual(result["reason"], self.prefix)

    def test_print_required_error_carries_code(self):
        from ury.ury.hooks.ury_pos_invoice import validate_invoice_print

        doc = row("POS Invoice", name=self.prefix, restaurant_table="T1", invoice_printed=0)
        with self.assertRaises(frappe.ValidationError) as raised:
            validate_invoice_print(doc, None)
        self.assertEqual(str(raised.exception), "[URY-PRINT-REQUIRED] Printing the invoice is mandatory "
                         "before submitting. Please print the invoice.")

    def test_settle_requires_print_matches_validate_invoice_print(self):
        from ury.ury.hooks.ury_pos_invoice import validate_invoice_print
        from ury.ury_pos.floor_actions import bill_print_state

        self.enterContext(patch("ury.ury_pos.api.getBranch", return_value="Main"))
        profile = row("POS Profile", name=self.prefix, custom_enable_payment_without_printing=1)
        for i, (table, printed, optional) in enumerate((
            ("T1", 0, False), ("", 0, False), ("T1", 1, False), ("T1", 0, True),
        )):
            with self.subTest(table=table, printed=printed, optional=optional):
                doc = row("POS Invoice", name=f"{self.prefix}-{i}", restaurant_table=table,
                          invoice_printed=printed, pos_profile=profile.name if optional else None)
                try:
                    validate_invoice_print(doc, None)
                except frappe.ValidationError:
                    required = True
                else:
                    required = False
                self.assertEqual(bill_print_state(doc.name)["settle_requires_print"], required)

    def test_open_bill_retry_and_duplicate_authorization(self):
        self.enterContext(patch("ury.ury_pos.tax_determination.validate_efris_readiness"))
        first = self.prepare(docstatus=0)
        self.assertFalse(self.invoice.reload().invoice_printed)
        self.assertFalse(self.invoice.custom_bill_print_count)
        # Rows left by the old prepare-before-confirm implementation.
        frappe.db.set_value("POS Invoice", self.invoice.name, "custom_bill_print_count", 1, update_modified=False)
        from ury.patches.v3_46 import recover_unconfirmed_guest_checks
        recover_unconfirmed_guest_checks.execute()
        retry = receipts.prepare_receipt_delivery(self.invoice.name, str(uuid4()))
        self.assertEqual(retry["print_number"], 1)
        self.assertFalse(retry["copy_label"])
        receipts.complete_receipt_delivery(self.invoice.name, retry["delivery_id"])
        self.assertEqual(self.invoice.reload().custom_bill_print_count, 1)
        self.assertTrue(self.invoice.invoice_printed)
        with patch("ury.ury_pos.floor_actions.authorize_or_perform",
                   side_effect=frappe.PermissionError("manager required")) as authorize:
            with self.assertRaisesRegex(frappe.PermissionError, "manager required"):
                receipts.prepare_receipt_delivery(self.invoice.name, str(uuid4()))
            self.assertTrue(authorize.call_args.kwargs["require_reason"])
        self.assertFalse(frappe.db.get_value("URY Receipt Delivery", first["delivery_id"], "delivered"))

    def test_added_line_reopens_delivered_check(self):
        from ury.ury.hooks.ury_pos_invoice import validate_invoice_print

        self.enterContext(patch("ury.ury_pos.tax_determination.validate_efris_readiness"))
        first = self.prepare(docstatus=0)
        receipts.complete_receipt_delivery(self.invoice.name, first["delivery_id"])
        doc = self.invoice.reload()
        doc.load_doc_before_save()
        doc.append("items", {"item_code": "Soup", "qty": 1, "rate": 50})
        doc.run_method("before_save")
        self.assertFalse(doc.invoice_printed)
        self.assertEqual(doc.custom_bill_print_count, 1)
        doc.db_update()
        doc.update_children()
        with self.assertRaisesRegex(frappe.ValidationError, "mandatory"):
            validate_invoice_print(doc, None)
        doc.pos_profile = "Optional print"
        with patch.object(frappe.db, "get_value", return_value=1) as policy:
            validate_invoice_print(doc, None)
            policy.assert_called_once_with("POS Profile", doc.pos_profile, "custom_enable_payment_without_printing")
        updated = receipts.prepare_receipt_delivery(doc.name, str(uuid4()))
        self.assertEqual(updated["print_number"], 2)
        self.assertFalse(updated["copy_label"])

    def delivered_draft(self):
        self.enterContext(patch("ury.ury_pos.tax_determination.validate_efris_readiness"))
        receipt = self.prepare(docstatus=0)
        receipts.complete_receipt_delivery(self.prefix, receipt["delivery_id"])
        return self.invoice.reload()

    def edit(self, field, value):
        doc = self.invoice.reload()
        doc.load_doc_before_save()
        doc.set(field, value)
        doc.run_method("before_save")
        doc.db_update()
        doc.update_children()
        return doc

    def assert_manager_required(self):
        with patch("ury.ury_pos.floor_actions.authorize_or_perform",
                   side_effect=frappe.PermissionError("manager required")) as authorize:
            with self.assertRaisesRegex(frappe.PermissionError, "manager required"):
                receipts.prepare_receipt_delivery(self.prefix, str(uuid4()))
            self.assertTrue(authorize.call_args.kwargs["require_reason"])

    def test_label_edits_preserve_delivery_and_reprint_gate(self):
        doc = self.delivered_draft()
        initial = doc.custom_guest_label
        for label in ("Temporary guest", initial):
            self.edit("custom_guest_label", label)
            self.assertTrue(self.invoice.invoice_printed)
            self.assert_manager_required()

    def test_reverting_lines_to_delivered_content_requires_approval(self):
        self.delivered_draft()
        self.edit("items", [{"item_code": "Soup", "qty": 1, "rate": 50}])
        updated = receipts.prepare_receipt_delivery(self.prefix, str(uuid4()))
        receipts.complete_receipt_delivery(self.prefix, updated["delivery_id"])
        self.edit("items", [])
        self.assert_manager_required()
        self.assertEqual(self.invoice.custom_bill_print_count, 2)

    def test_return_to_legacy_delivered_contents_still_requires_manager(self):
        self.enterContext(patch("ury.ury_pos.tax_determination.validate_efris_readiness"))
        first = self.prepare(docstatus=0)
        receipts.complete_receipt_delivery(self.prefix, first["delivery_id"])
        # A check printed before financial digests were recorded.
        frappe.db.delete("URY Receipt Delivery", {"invoice": self.prefix})
        self.edit("items", [{"item_code": "Soup", "qty": 1, "rate": 50}])
        self.edit("items", [])
        self.assert_manager_required()

    def test_unconfirmed_originals_have_a_bounded_retry(self):
        self.enterContext(patch("ury.ury_pos.tax_determination.validate_efris_readiness"))
        first = self.prepare(docstatus=0)
        retry = receipts.prepare_receipt_delivery(self.prefix, str(uuid4()))
        self.assertFalse(retry["copy_label"])
        with self.assertRaises(frappe.ValidationError):
            receipts.receipt_delivery_view(first["delivery_id"])
        with self.assertRaises(frappe.ValidationError):
            receipts.complete_receipt_delivery(self.prefix, first["delivery_id"])
        self.assert_manager_required()
        receipts.complete_receipt_delivery(self.prefix, retry["delivery_id"])
        self.assertEqual(self.invoice.reload().custom_bill_print_count, 1)

    def test_merged_partner_receives_print_mirror_and_can_settle(self):
        from ury.ury.hooks.ury_pos_invoice import sync_merged_invoice, validate_invoice_print

        primary = self.delivered_draft()
        partner = row("POS Invoice", name=self.prefix + "-B", restaurant_table=self.prefix,
                      invoice_printed=0, docstatus=0)
        primary.custom_merged_pos_invoice = partner.name
        def save(doc, **kw):
            doc.load_doc_before_save()
            doc.run_method("before_save")
            doc.db_update()
        with patch.object(type(partner), "save", save):
            sync_merged_invoice(primary)
        self.assertTrue(partner.reload().invoice_printed)
        validate_invoice_print(partner, None)

    def network_job(self):
        from unittest.mock import Mock
        doc = row("POS Invoice", name=self.prefix, docstatus=0, grand_total=100)
        printer = Mock()
        printer.print_doc.return_value = {"status": "Success", "cups_job_id": 1}
        get_doc = frappe.get_doc
        def lookup(doctype, *args, **kwargs):
            if doctype == "Network Printer Settings":
                return printer
            return get_doc(doctype, *args, **kwargs)
        with patch.object(frappe, "get_doc", side_effect=lookup), patch.object(
            receipts, "validate_print_permission"
        ), patch("ury.ury_pos.tax_determination.validate_efris_readiness"):
            receipts.network_printing("POS Invoice", doc.name, "Printer")
        return doc, printer.print_doc.call_args.kwargs["extra_metadata"]

    def test_network_acknowledgment_advances_both_fields_once(self):
        from ury.ury.printing.finalizer import COMPLETED, _finalize_bill
        doc, meta = self.network_job()
        self.assertEqual(doc.reload().custom_bill_print_count, 0)
        self.assertFalse(doc.invoice_printed)
        _finalize_bill("job", COMPLETED, meta, "")
        _finalize_bill("job", COMPLETED, meta, "")
        self.assertEqual(doc.reload().custom_bill_print_count, 1)
        self.assertTrue(doc.invoice_printed)

    def test_stale_network_job_notifies_operator(self):
        from ury.ury.printing.finalizer import COMPLETED, _finalize_bill
        doc, meta = self.network_job()
        frappe.db.set_value("POS Invoice", doc.name, "grand_total", 110)
        with patch.object(frappe, "publish_realtime") as publish:
            _finalize_bill("job", COMPLETED, meta, "")
        self.assertIn("invoice_print_failed", [call.args[0] for call in publish.call_args_list])
        self.assertFalse(doc.reload().invoice_printed)
        self.assertFalse(doc.custom_bill_print_count)

    def test_table_routing_prefers_unprinted_seated_check_and_reopens_printed_draft(self):
        printed, unprinted = self.prefix + "-1", self.prefix + "-2"
        with occupied_table_with_two_checks(self.prefix) as order:
            self.assertEqual(order.get_order_invoice(self.prefix, invoiceNo=printed).name, printed)
            for entry in ("register", "floor"):
                with self.subTest(entry=entry, seating="mixed"):
                    selected = (order.get_order_invoice(self.prefix).name if entry == "register"
                                else order.get_table_order_context(self.prefix)["order"]["name"])
                    self.assertEqual(selected, unprinted)

            # The unprinted draft still exists on this table but has left the current seating.
            frappe.db.set_value("URY Table", self.prefix, "seating_checks", frappe.as_json([printed]))
            self.assertEqual(order.get_order_invoice(self.prefix).name, printed)
            self.assertEqual(order.get_table_order_context(self.prefix)["order"]["name"], printed)

    def test_floor_pay_excludes_previous_partys_printed_draft(self):
        older, current = self.prefix + "-1", self.prefix + "-2"
        with occupied_table_with_two_checks(self.prefix) as order:
            frappe.db.set_value("URY Table", self.prefix, {
                "custom_table_state": "Seated", "seating_checks": frappe.as_json([current]),
            })
            self.assertEqual(order.get_order_invoice(self.prefix, is_payment="Payments").name, older)
            self.assertEqual(order.get_order_invoice(self.prefix, is_payment="Floor Pay").name, current)

    def test_floor_pay_with_empty_roster_does_not_reopen_a_departed_check(self):
        with occupied_table_with_two_checks(self.prefix) as order:
            frappe.db.set_value("URY Table", self.prefix, "seating_checks", "[]")
            with self.assertRaisesRegex(frappe.ValidationError, "No active order for this table"):
                order.get_order_invoice(self.prefix, is_payment="Floor Pay")

    def test_floor_pay_prefers_printed_sibling_of_current_seating(self):
        older, printed = self.prefix + "-1", self.prefix + "-2"
        with occupied_table_with_two_checks(self.prefix) as order:
            frappe.db.set_value("POS Invoice", older, {"invoice_printed": 0, "custom_split_group": self.prefix})
            frappe.db.set_value("POS Invoice", printed, {"invoice_printed": 1, "custom_split_group": self.prefix})
            frappe.db.set_value("URY Table", self.prefix, "custom_table_state", "Check Printed")
            self.assertEqual(order.get_order_invoice(self.prefix).name, older)
            self.assertEqual(order.get_order_invoice(self.prefix, is_payment="Floor Pay").name, printed)

    def test_ungrouped_check_reports_current_print_state(self):
        from ury.ury_pos import api
        doc = self.delivered_draft()
        with patch.object(api, "getBranch", return_value=None):
            state = api.get_split_group(doc.name)["print_state"]
        self.assertEqual(state["invoice_printed"], 1)
        self.assertEqual(state["custom_printing_time"], doc.custom_printing_time)

    def test_confirmation_keeps_release_and_manufacture_in_request_transaction(self):
        prepared = self.prepare()
        frappe.db.savepoint("before_delivery")
        with patch.object(frappe.db, "commit") as inner_commit, patch(
            "ury.ury.api.ury_fulfilment_posting_service.trigger_manufacture_on_bill_print",
            side_effect=frappe.ValidationError("manufacture interrupted"),
        ):
            with self.assertRaisesRegex(frappe.ValidationError, "manufacture interrupted"):
                receipts.complete_receipt_delivery(self.invoice.name, prepared["delivery_id"])
            inner_commit.assert_not_called()
        frappe.db.rollback(save_point="before_delivery")
        self.assertEqual(self.table.reload().occupied, 1)
        self.assertEqual(self.invoice.reload().invoice_printed, 0)
        self.assertEqual(frappe.db.get_value("URY Receipt Delivery", prepared["delivery_id"], "delivered"), 0)

    def test_changed_check_cannot_confirm_even_when_modified_timestamp_is_preserved(self):
        prepared = self.prepare()
        frappe.db.set_value("POS Invoice", self.invoice.name, "grand_total", 125, update_modified=False)
        with self.assertRaisesRegex(frappe.ValidationError, "(?i)changed|stale"):
            receipts.complete_receipt_delivery(self.invoice.name, prepared["delivery_id"])
        self.assertEqual(self.table.reload().occupied, 1)
        self.assertEqual(self.invoice.reload().invoice_printed, 0)

    def test_authorized_copy_number_revision_and_label_belong_to_rendered_snapshot(self):
        with patch("ury.ury_pos.floor_actions.authorize_and_count_bill_print",
                   return_value={"print_number": 2, "is_reprint": True, "reprint_label": "COPY #2 / REPRINT"}):
            result = self.prepare()
        self.assertEqual(result.get("print_number"), 2)
        self.assertEqual(result["copy_label"], "COPY #2 / REPRINT")
        self.assertTrue(result["invoice_revision"])
        self.assertIn(result["copy_label"], result["html"])
        self.assertIn("Guest check", result["html"])
        response = receipts.receipt_delivery_view(result["delivery_id"])
        self.assertIn(result["html"], response.get_data(as_text=True))

    def test_guest_reprint_delivered_by_qz_cannot_open_browser_view(self):
        with patch("ury.ury_pos.floor_actions.authorize_and_count_bill_print",
                   return_value={"print_number": 2, "reprint_label": "COPY #2 / REPRINT"}):
            delivery = self.prepare()
        frappe.db.set_value("URY Receipt Delivery", delivery["delivery_id"], "delivered", 1)
        with self.assertRaises(frappe.PermissionError):
            receipts.receipt_delivery_view(delivery["delivery_id"])

    def station_fixture(self):
        self.company = row("Company", name=self.prefix, abbr=self.prefix[-5:]).name
        self.branch = row("Branch", name=self.prefix, company=self.company).name
        self.station = row("URY Production Unit", name=self.prefix, production=self.prefix, branch=self.branch)
        self.user = self.prefix.lower() + "@example.test"
        row("User", name=self.user, email=self.user, enabled=1, user_type="System User")
        row("Has Role", name=uuid4().hex, parenttype="User", parentfield="roles", parent=self.user, role="System Manager")
        row("Has Role", name=uuid4().hex, parenttype="User", parentfield="roles", parent=self.user, role="URY Admin")
        row("User Permission", name=uuid4().hex, user=self.user, allow="Company", for_value=self.company,
            apply_to_all_doctypes=1)
        frappe.clear_cache(user=self.user)

    def test_strict_listing_resolves_company_from_branch_and_preserves_role_permissions(self):
        self.station_fixture()
        other = row("Branch", name=self.prefix + "-B", company=self.company + "-B")
        row("URY Production Unit", name=other.name, branch=other.name)
        frappe.db.set_single_value("System Settings", "apply_strict_user_permissions", 1)
        from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache
        clear_system_settings_cache()
        frappe.local.system_settings = None
        self.addCleanup(clear_system_settings_cache)
        frappe.set_user(self.user)
        self.assertTrue(frappe.get_system_settings("apply_strict_user_permissions"))
        rows = get_production_units(company=self.company)
        self.assertIn(self.station.name, [r["name"] for r in rows])
        self.assertNotIn(other.name, [r["name"] for r in get_production_units()])

    def test_ownership_change_reconciles_existing_document_share(self):
        self.station_fixture()
        share = row("DocShare", name=uuid4().hex, share_doctype=self.station.doctype, share_name=self.station.name,
                    user=self.user, read=1, write=1)
        other = row("Branch", name=self.prefix + "-B", company=self.company + "-B")
        self.station.branch = other.name
        self.station.save_device_settings()
        self.assertFalse(frappe.db.exists("DocShare", share.name))
        frappe.set_user(self.user)
        for right in ("read", "write"):
            with self.subTest(right=right), self.assertRaises(frappe.PermissionError):
                self.station.check_permission(right)
        self.assertNotIn(self.station.name, frappe.get_list(self.station.doctype, pluck="name"))

    def test_new_station_requires_owned_branch(self):
        doc = frappe.get_doc({"doctype": "URY Production Unit", "production": self.prefix})
        with self.assertRaisesRegex(frappe.ValidationError, "(?i)branch"):
            doc.validate()

    def test_failed_manufacture_intent_rolls_back_delivery(self):
        prepared = self.prepare()
        branch = row("Branch", name=self.prefix, company=self.prefix)
        kot = row("URY KOT", name=self.prefix, branch=branch.name, invoice=self.invoice.name)
        row("URY KOT Item Execution", name=self.prefix, kot=kot.name, kot_item=self.prefix, state="READY")
        frappe.db.savepoint("before_intent")
        with patch("ury.ury.api.ury_production_settings.get_manufacture_trigger_time", return_value="On Bill Print"), patch(
            "ury.ury.api.ury_stock_policy.get_branch_stock_policy",
            return_value=frappe._dict(realtime_production_posting_enabled=True),
        ), patch("ury.ury.api.ury_fulfilment_posting_service.create_or_get_posting_intent_for_ready",
                 side_effect=frappe.ValidationError("intent persistence failed")) as create:
            with self.assertRaisesRegex(frappe.ValidationError, "intent persistence failed"):
                receipts.complete_receipt_delivery(self.invoice.name, prepared["delivery_id"])
            create.assert_called_once()
        frappe.db.rollback(save_point="before_intent")
        self.assertEqual(self.table.reload().occupied, 1)
        self.assertEqual(self.invoice.reload().invoice_printed, 0)
        self.assertEqual(frappe.db.get_value("URY Receipt Delivery", prepared["delivery_id"], "delivered"), 0)

    def test_scope_reconciliation_never_publishes_tentative_permissions(self):
        from redis import Redis
        from ury.ury.doctype.ury_production_unit.station_scope import user_scope_updated

        self.station_fixture()
        rule = row("User Permission", name=uuid4().hex, user=self.user, allow="Company",
                   for_value=self.company + "-B", apply_to_all_doctypes=1)
        row("DocShare", name=uuid4().hex, share_doctype=self.station.doctype, share_name=self.station.name,
            user=self.user, read=1)
        cache_key = frappe.cache.make_key("user_permissions")
        self.addCleanup(frappe.cache.hdel, "user_permissions", self.user)
        user_scope_updated(rule)
        before = Redis.hget(frappe.cache, cache_key, self.user)
        frappe.db.rollback()
        self.assertIsNone(before, "reconciliation published an uncommitted scope to shared Redis")
        self.assertIsNone(Redis.hget(frappe.cache, cache_key, self.user))

    def test_public_network_print_only_accepts_client_print_options(self):
        from inspect import signature

        self.assertEqual(set(signature(receipts.network_printing).parameters),
                         {"doctype", "name", "printer_setting", "print_format", "doc", "no_letterhead",
                          "approval_token", "reason", "reason_note", "pos_profile"})

    def test_fiscal_client_copy_is_reserved_until_idempotent_confirmation(self):
        from ury.ury_pos import api

        invoice = row("POS Invoice", name=self.prefix, status="Paid", docstatus=1)
        key = f"efris-auto-{invoice.name}"
        queue = row(api._COPY_LOG, name=f"PENDING-EFRIS-{invoice.name}", invoice=invoice.name,
                    status="AWAITING_FDN", job_owner="Administrator", print_job_id=f"PENDING-EFRIS-{invoice.name}")
        fiscal = SimpleNamespace(get_efris_status=lambda *args: {"fdn": "FDN-1", "efris_status": "Submitted"})
        with patch.object(api, "_site_efris_status_reader", side_effect=lambda: fiscal.get_efris_status), patch.object(
            api, "_closed_branch", return_value="Main"
        ), patch.object(
            api, "_closed_invoice", return_value=invoice
        ), patch.object(api, "_open_isolated_copy_db", return_value=None), patch(
            "ury.ury.api.ury_print._bill_printers", return_value=[]
        ), patch("frappe.get_print", return_value="COPY #1"):
            reserved = api.print_bill_copy(invoice.name, key, delivery="browser")
            self.assertEqual(reserved["status"], "RESERVED")
            self.assertEqual(frappe.db.get_value(api._COPY_LOG, reserved["print_job_id"], "status"), "RESERVED")
            self.assertEqual(queue.reload().status, "AWAITING_FDN")
            lease = {k: reserved[k] for k in ("dispatch_token",) if k in reserved}
            api.begin_bill_copy_dispatch(invoice.name, key, **lease, transport="qz")
            fiscal.get_efris_status = lambda *args: {}
            with self.assertRaises(frappe.PermissionError):
                api.confirm_bill_copy(invoice.name, key, **lease)
            fiscal.get_efris_status = lambda *args: {"fdn": "FDN-1", "efris_status": "Submitted"}
            frappe.set_user("another@example.test")
            try:
                with self.assertRaises(frappe.PermissionError):
                    api.confirm_bill_copy(invoice.name, key, **lease)
            finally:
                frappe.set_user("Administrator")
            self.assertEqual(queue.reload().status, "AWAITING_FDN")
            for _ in range(2):
                self.assertEqual(api.confirm_bill_copy(invoice.name, key, **lease)["status"], "COMPLETED")
            self.assertEqual(queue.reload().status, "DISPATCHED")
            replay = api.print_bill_copy(invoice.name, key, delivery="browser")
            self.assertNotIn("html", replay)
            self.assertEqual(replay["copy_number"], reserved["copy_number"])

    def test_validating_station_share_does_not_publish_provisional_user_permissions(self):
        from redis import Redis

        self.station_fixture()
        self.addCleanup(frappe.cache.hdel, "user_permissions", self.user)
        share = frappe.get_doc(dict(doctype="DocShare", share_doctype=self.station.doctype,
                                    share_name=self.station.name, user=self.user, read=1))
        share.validate()
        cache_key = frappe.cache.make_key("user_permissions")
        cached = Redis.hget(frappe.cache, cache_key, self.user)
        frappe.db.rollback()
        self.assertIsNone(cached, "DocShare.validate published uncommitted permission rows")
        self.assertIsNone(Redis.hget(frappe.cache, cache_key, self.user))

    def test_selected_network_uses_saved_invoice_profile_limit(self):
        invoice = row("POS Invoice", name=self.prefix, pos_profile="Saved till", invoice_printed=1, docstatus=1)
        original_get_value = frappe.db.get_value
        def profile_value(*args, **kwargs):
            if len(args) >= 3 and args[0] == "POS Profile" and args[2] == "custom_max_free_bill_prints":
                return {"Saved till": 1, "Previous till": 3}[args[1]]
            return original_get_value(*args, **kwargs)

        with patch.object(frappe.db, "get_value", side_effect=profile_value), patch(
            "ury.ury_pos.floor_actions.authorize_or_perform", side_effect=frappe.PermissionError("approval required")
        ) as authorize, patch.object(receipts, "_bill_printers", return_value=[]):
            with self.assertRaisesRegex(frappe.PermissionError, "approval required"):
                receipts.select_network_printer("Previous till", invoice.name)
            self.assertEqual(authorize.call_args.kwargs["pos_profile"], "Saved till")

    def test_automatic_copy_requires_verified_event_and_pending_job(self):
        from ury.ury_pos import api

        invoice = row("POS Invoice", name=self.prefix, docstatus=1, status="Paid")
        queue_name = "PENDING-EFRIS-" + invoice.name
        fiscal = SimpleNamespace(get_efris_status=lambda *args: {"fdn": "F-1", "efris_status": "Submitted"})
        with patch.object(api, "_site_efris_status_reader", side_effect=lambda: fiscal.get_efris_status), patch.object(
            api, "_closed_branch", return_value="Main"
        ), patch.object(api, "_closed_invoice", return_value=invoice), patch.object(
            api, "_open_isolated_copy_db", return_value=None
        ), patch.object(receipts, "_bill_printers", return_value=[]), patch("frappe.get_print", return_value="COPY"):
            def assert_ineligible():
                with self.assertRaises(frappe.PermissionError):
                    api.print_bill_copy(invoice.name, "efris-auto-" + invoice.name, delivery="browser")
                self.assertFalse(frappe.db.exists(api._COPY_LOG, {"invoice": invoice.name, "attempt": 1}))

            assert_ineligible()
            row(api._COPY_LOG, name=queue_name, print_job_id=queue_name, invoice=invoice.name, status="DISPATCHED", job_owner="Administrator")
            assert_ineligible()
            frappe.db.set_value(api._COPY_LOG, queue_name, "status", "AWAITING_FDN")
            fiscal.get_efris_status = lambda *args: {"efris_status": "Pending"}
            assert_ineligible()

    def test_online_cashier_cannot_create_a_late_automatic_fiscal_job(self):
        from ury.ury_pos import api

        doc = row("POS Invoice", name=self.prefix, docstatus=1, status="Paid")
        fiscal = SimpleNamespace(get_efris_status=lambda *args: {"fdn": "F-1", "efris_status": "Submitted"})
        with patch.object(api, "_site_efris_status_reader", side_effect=lambda: fiscal.get_efris_status), patch.object(
            api, "_closed_branch", return_value="Main"
        ), patch.object(api, "_closed_invoice", return_value=doc):
            with self.assertRaises(frappe.PermissionError):
                api.queue_fiscal_reprint(doc.name)
            self.assertFalse(frappe.db.exists(api._COPY_LOG, "PENDING-EFRIS-" + doc.name))

    def test_old_offline_capture_is_not_a_settlement_intent(self):
        from ury.ury_pos import api

        doc = row("POS Invoice", name=self.prefix, branch="Main", docstatus=1, status="Paid",
                  ury_offline_captured_at="2020-01-01 00:00:00")
        with patch.object(api, "_closed_branch", return_value="Main"), patch.object(
            api, "_fiscal_statuses", return_value=[{"fdn": "F-1", "efris_status": "Submitted"}]
        ):
            with self.assertRaises(frappe.PermissionError):
                api.queue_fiscal_reprint(doc.name)
            self.assertFalse(frappe.db.exists(api._COPY_LOG, "PENDING-EFRIS-" + doc.name))

    def test_fdn_issued_between_settlement_and_queue_registration(self):
        from ury.ury_pos import api
        from ury.ury.doctype.ury_order import ury_order

        doc = row("POS Invoice", name=self.prefix, branch="Main", docstatus=1, status="Paid")
        with patch.object(type(doc), "submit"), patch.object(ury_order, "_enforce_on_account", return_value=False), patch.object(
            api, "_closed_branch", return_value="Main"
        ), patch.object(api, "_fiscal_statuses", return_value=[{"efris_status": "Pending"}]) as provider:
            ury_order._submit_and_release_tables(doc, None, False)
            provider.return_value = [{"fdn": "F-1", "efris_status": "Submitted"}]
            for _ in range(2):
                self.assertEqual(api.queue_fiscal_reprint(doc.name)["status"], "AWAITING_FDN")
            self.assertTrue(api._require_fiscal_event(doc))

    def test_spooling_copy_cannot_be_reclaimed_after_five_minutes(self):
        from datetime import timedelta
        from frappe.utils import now_datetime
        from ury.ury_pos import api

        invoice = self.committed_copy()
        reserve = lambda: api.print_bill_copy(invoice, "copy", delivery="browser")
        first = reserve()
        with patch("frappe.utils.now_datetime", return_value=now_datetime() + timedelta(seconds=301)):
            replacement = reserve()
            self.assertNotEqual(first["dispatch_token"], replacement["dispatch_token"])
            with self.assertRaises(frappe.PermissionError):
                api.begin_bill_copy_dispatch(invoice, "copy", first["dispatch_token"])
            api.begin_bill_copy_dispatch(invoice, "copy", replacement["dispatch_token"], "qz")
        with patch("frappe.utils.now_datetime", return_value=now_datetime() + timedelta(hours=1)):
            replay = reserve()
            self.assertNotIn("print_url", replay)
            self.assertNotIn("dispatch_token", replay)
            self.assertEqual(api.confirm_bill_copy(invoice, "copy", replacement["dispatch_token"])["status"], "COMPLETED")

    def render_copy(self, invoice, number, grant=None):
        from frappe.www.printview import get_html_and_style

        params = frappe._dict(doctype="POS Invoice", name=invoice, format="URY Bill Copy", copy_number=number)
        if grant:
            params.render_grant = grant
        with patch.object(frappe.local, "form_dict", params):
            return get_html_and_style("POS Invoice", invoice, print_format="URY Bill Copy", no_letterhead=True)["html"]

    def test_browser_render_grant_is_required_and_consumed_once(self):
        from ury.ury_pos import api

        invoice = self.committed_copy()
        copy = api.print_bill_copy(invoice, "browser", delivery="browser")
        with self.assertRaises(frappe.PermissionError):
            self.render_copy(invoice, copy["copy_number"])
        claim = api.begin_bill_copy_dispatch(invoice, "browser", copy["dispatch_token"], "browser")
        grant = claim["render_grant"]
        self.assertNotEqual(grant, copy["dispatch_token"])
        self.assertIn("COPY #1", self.render_copy(invoice, 1, grant))
        with self.assertRaises(frappe.PermissionError):
            self.render_copy(invoice, 1, grant)
        api.confirm_bill_copy(invoice, "browser", copy["dispatch_token"])
        with self.assertRaises(frappe.PermissionError):
            self.render_copy(invoice, 1, grant)

    def test_reassigned_and_completed_reservations_cannot_reopen_the_original_url(self):
        from ury.ury_pos import api

        invoice = self.committed_copy()
        reserve = lambda: api.print_bill_copy(invoice, "copy", delivery="browser")
        original = reserve()
        api.release_bill_copy(invoice, "copy", original["dispatch_token"])
        replacement = reserve()
        self.assertNotEqual(original["dispatch_token"], replacement["dispatch_token"])
        for stage in ("reassigned", "completed"):
            with self.subTest(stage=stage):
                if stage == "completed":
                    api.begin_bill_copy_dispatch(invoice, "copy", replacement["dispatch_token"], "qz")
                    api.confirm_bill_copy(invoice, "copy", replacement["dispatch_token"])
                with self.assertRaises(frappe.PermissionError):
                    self.render_copy(invoice, original["copy_number"])

    def test_expired_browser_grant_cannot_render_or_move_to_another_copy(self):
        from datetime import timedelta
        from frappe.utils import now_datetime
        from ury.ury_pos import api

        invoice = self.committed_copy()
        copy = api.print_bill_copy(invoice, "browser", delivery="browser")
        grant = api.begin_bill_copy_dispatch(invoice, "browser", copy["dispatch_token"]).get("render_grant")
        with self.assertRaises(frappe.PermissionError):
            self.render_copy(invoice, 2, grant)
        with patch("frappe.utils.now_datetime", return_value=now_datetime() + timedelta(seconds=301)):
            with self.assertRaises(frappe.PermissionError):
                self.render_copy(invoice, 1, grant)

    def test_qz_dispatch_cannot_be_released_even_by_its_owner(self):
        from ury.ury_pos import api

        invoice = self.committed_copy()
        copy = api.print_bill_copy(invoice, "qz", delivery="qz")
        token = copy["dispatch_token"]
        api.begin_bill_copy_dispatch(invoice, "qz", token, "qz")
        with self.assertRaises(frappe.PermissionError):
            api.release_bill_copy(invoice, "qz", token)
        self.assertNotIn("dispatch_token", api.print_bill_copy(invoice, "qz", delivery="qz"))
        claim = api.begin_bill_copy_dispatch(invoice, "qz", token, "browser")
        self.render_copy(invoice, copy["copy_number"], claim["render_grant"])
        self.assertEqual(api.confirm_bill_copy(invoice, "qz", token)["status"], "COMPLETED")

    def fiscal_reservation(self, transport):
        from ury.ury_pos import api

        invoice = self.committed_copy()
        pending = f"PENDING-EFRIS-{invoice}"
        row(api._COPY_LOG, name=pending, print_job_id=pending, invoice=invoice,
            job_owner="Administrator", status="AWAITING_FDN")
        frappe.db.commit()
        self.enterContext(patch.object(api, "_fiscal_statuses", return_value=[{"fdn": "FDN-1"}]))
        key = f"efris-auto-{invoice}"
        return invoice, key, api.print_bill_copy(invoice, key, delivery=transport)

    def test_reserved_fiscal_copy_cannot_be_confirmed(self):
        from ury.ury_pos import api

        invoice, key, copy = self.fiscal_reservation("browser")
        with self.assertRaises(frappe.PermissionError):
            api.confirm_bill_copy(invoice, key, copy["dispatch_token"])
        self.assertEqual(frappe.db.get_value(api._COPY_LOG, f"PENDING-EFRIS-{invoice}", "status"), "AWAITING_FDN")

    def test_fiscal_confirmation_requires_consumed_browser_grant(self):
        from ury.ury_pos import api

        invoice, key, copy = self.fiscal_reservation("browser")
        token = copy["dispatch_token"]
        claim = api.begin_bill_copy_dispatch(invoice, key, token, "browser")
        with self.assertRaises(frappe.PermissionError):
            api.confirm_bill_copy(invoice, key, token)
        self.assertEqual(frappe.db.get_value(api._COPY_LOG, f"PENDING-EFRIS-{invoice}", "status"), "AWAITING_FDN")
        self.render_copy(invoice, copy["copy_number"], claim["render_grant"])
        for _ in range(2):
            self.assertEqual(api.confirm_bill_copy(invoice, key, token)["status"], "COMPLETED")

    def test_qz_fiscal_recovery_is_session_bound_and_cannot_repeat_qz(self):
        from ury.ury_pos import api

        invoice, key, copy = self.fiscal_reservation("qz")
        api.begin_bill_copy_dispatch(invoice, key, copy["dispatch_token"], "qz")
        replay = lambda: api.print_bill_copy(invoice, key, delivery="qz")
        with patch.dict(frappe.session, sid="another-login"):
            self.assertNotIn("recovery_token", replay())
        recovered = replay()
        self.assertNotIn("html", recovered)
        self.assertNotIn("dispatch_token", recovered)
        proof = recovered["recovery_token"]
        with patch.dict(frappe.session, sid="another-login"), self.assertRaises(frappe.PermissionError):
            api.begin_bill_copy_dispatch(invoice, key, proof, "browser")
        with self.assertRaises(frappe.PermissionError):
            api.begin_bill_copy_dispatch(invoice, key, proof, "qz")
        claim = api.begin_bill_copy_dispatch(invoice, key, proof, "browser")
        self.render_copy(invoice, copy["copy_number"], claim["render_grant"])
        for _ in range(2):
            self.assertEqual(api.confirm_bill_copy(invoice, key, proof)["status"], "COMPLETED")

    def test_consumed_browser_copy_recovers_confirmation_only_on_original_till(self):
        from ury.ury_pos import api

        invoice, key, copy = self.fiscal_reservation("qz")
        replay = lambda: api.print_bill_copy(invoice, key, delivery="qz")
        api.begin_bill_copy_dispatch(invoice, key, copy["dispatch_token"], "qz")
        claim = api.begin_bill_copy_dispatch(invoice, key, replay()["recovery_token"], "browser")
        self.assertNotIn("recovery_token", replay())
        self.render_copy(invoice, copy["copy_number"], claim["render_grant"])
        with patch.dict(frappe.session, sid="different-till"):
            self.assertNotIn("recovery_token", replay())

        recovered = replay()
        self.assertEqual(recovered["status"], "BROWSER_DISPATCHING")
        self.assertNotIn("html", recovered)
        self.assertNotIn("render_grant", recovered)
        self.assertIn("recovery_token", recovered)
        proof = recovered["recovery_token"]
        for transport in ("qz", "browser"):
            with self.subTest(transport=transport), self.assertRaises(frappe.PermissionError):
                api.begin_bill_copy_dispatch(invoice, key, proof, transport)
        with patch.dict(frappe.session, sid="different-till"), self.assertRaises(frappe.PermissionError):
            api.confirm_bill_copy(invoice, key, proof)
        for _ in range(2):
            self.assertEqual(api.confirm_bill_copy(invoice, key, proof)["status"], "COMPLETED")

    def test_only_original_session_renews_expired_unconsumed_fiscal_grant(self):
        from datetime import timedelta
        from frappe.utils import now_datetime
        from ury.ury_pos import api

        invoice, key, copy = self.fiscal_reservation("browser")
        lease = copy["dispatch_token"]
        first = api.begin_bill_copy_dispatch(invoice, key, lease, "browser")["render_grant"]
        replay = lambda: api.print_bill_copy(invoice, key, delivery="browser")
        self.assertNotIn("recovery_token", replay())
        future = now_datetime() + timedelta(minutes=6)
        with patch("frappe.utils.now_datetime", return_value=future):
            with patch.dict(frappe.session, sid="another-till"):
                self.assertNotIn("recovery_token", replay())
                with self.assertRaises(frappe.PermissionError):
                    api.begin_bill_copy_dispatch(invoice, key, lease, "browser")
            with patch.dict(frappe.session, user="another-cashier"):
                with patch.object(api, "_closed_invoice", return_value=frappe._dict(name=invoice)):
                    self.assertNotIn("recovery_token", replay())
            pending = replay()
            self.assertEqual(pending["copy_number"], 1)
            self.assertEqual(pending.get("recovery_action"), "renew_browser")
            proof = pending["recovery_token"]
            with self.assertRaises(frappe.PermissionError):
                api.begin_bill_copy_dispatch(invoice, key, proof, "qz")
            def renew():
                try:
                    return api.begin_bill_copy_dispatch(invoice, key, proof, "browser")["render_grant"]
                except frappe.PermissionError:
                    return None
            grants = [grant for grant in self.overlap(renew) if grant]
            self.assertEqual(len(grants), 1)
            self.assertNotEqual(first, grants[0])
            with self.assertRaises(frappe.PermissionError):
                self.render_copy(invoice, 1, first)
            self.assertIn("COPY #1", self.render_copy(invoice, 1, grants[0]))
        with patch("frappe.utils.now_datetime", return_value=future + timedelta(minutes=6)):
            rendered = replay()
            self.assertNotEqual(rendered.get("recovery_action"), "renew_browser")
            with self.assertRaises(frappe.PermissionError):
                api.begin_bill_copy_dispatch(invoice, key, rendered["recovery_token"], "browser")
            self.assertEqual(api.confirm_bill_copy(invoice, key, rendered["recovery_token"])["status"], "COMPLETED")
        frappe.db.rollback()  # Read the committed attempt count from a fresh snapshot.
        self.assertEqual(frappe.db.count(api._COPY_LOG, {"invoice": invoice, "attempt": [">", 0]}), 1)

    def check_render_login(self, *, renew):
        from ury.ury_pos import api

        invoice, key, copy = self.fiscal_reservation("browser")
        token = copy["dispatch_token"]
        grant = api.begin_bill_copy_dispatch(invoice, key, token, "browser")["render_grant"]
        if renew:
            frappe.db.rollback()  # Start a fresh request after the isolated dispatch committed.
            frappe.db.set_value(api._COPY_LOG, copy["print_job_id"], "dispatch_until", "2000-01-01")
            frappe.db.commit()
            recovery = api.print_bill_copy(invoice, key, delivery="browser")["recovery_token"]
            grant = api.begin_bill_copy_dispatch(invoice, key, recovery, "browser")["render_grant"]

        with patch.dict(frappe.session, sid="second-login-for-the-same-cashier"):
            with self.assertRaises(frappe.PermissionError):
                self.render_copy(invoice, 1, grant)
        self.assertIn("COPY #1", self.render_copy(invoice, 1, grant))
        self.assertEqual(api.confirm_bill_copy(invoice, key, token)["status"], "COMPLETED")

    def test_initial_render_grant_belongs_to_original_login(self):
        self.check_render_login(renew=False)

    def test_renewed_render_grant_belongs_to_original_login(self):
        self.check_render_login(renew=True)

    def test_registration_distinguishes_missing_intent_from_another_cashiers_job(self):
        from ury.ury_pos import api

        invoice = self.committed_copy()
        with self.assertRaises(frappe.PermissionError) as absent:
            api.queue_fiscal_reprint(invoice)
        self.assertEqual(absent.exception.http_status_code, 410)
        job = "PENDING-EFRIS-" + invoice
        row(api._COPY_LOG, name=job, print_job_id=job, invoice=invoice,
            job_owner="another-cashier", status="PENDING_RECEIPT")
        with self.assertRaises(frappe.PermissionError) as forbidden:
            api.queue_fiscal_reprint(invoice)
        self.assertEqual(forbidden.exception.http_status_code, 403)
        self.assertEqual(frappe.db.get_value(api._COPY_LOG, job, "status"), "PENDING_RECEIPT")

    def test_concurrent_guest_reprint_views_allow_one_render(self):
        from frappe.app import sync_database

        invoice = self.committed_copy()
        delivery = row("URY Receipt Delivery", name=self.prefix, invoice=invoice, print_number=2,
                       invoice_revision=receipts._invoice_revision(frappe.get_doc("POS Invoice", invoice)),
                       reprint_label="COPY #2 / REPRINT", receipt_html="<p>COPY #2 / REPRINT</p>")
        frappe.db.commit()
        def cleanup():
            frappe.db.rollback()
            frappe.db.delete("URY Receipt Delivery", {"name": delivery.name})
            frappe.db.commit()
        self.addCleanup(cleanup)

        def view():
            try:
                response = receipts.receipt_delivery_view(delivery.name)
            except frappe.PermissionError:
                return "refused"
            self.assertIn("COPY #2 / REPRINT", response.get_data(as_text=True))
            with patch.object(frappe.local, "request", SimpleNamespace(method="GET"), create=True):
                sync_database()
            return "rendered"

        self.assertCountEqual(self.overlap(view), ["rendered", "refused"])
        with self.assertRaises(frappe.PermissionError):
            receipts.receipt_delivery_view(delivery.name)

    def committed_copy(self):
        from ury.ury_pos import api

        name = self.prefix
        row("POS Invoice", name=name, branch="Main", docstatus=1, status="Paid")
        frappe.db.commit()
        def cleanup():
            frappe.db.rollback()
            frappe.db.delete(api._COPY_LOG, {"invoice": name})
            frappe.db.delete("POS Invoice", {"name": name})
            frappe.db.commit()
        self.addCleanup(cleanup)
        self.enterContext(patch.object(api, "_closed_branch", return_value="Main"))
        self.enterContext(patch.object(receipts, "_bill_printers", return_value=[]))
        self.enterContext(patch("frappe.get_print", return_value="COPY"))
        return name

    def overlap(self, operation):
        site, sites = frappe.local.site, str(Path(frappe.local.sites_path).resolve())
        ready = Barrier(2, timeout=10)
        def request():
            frappe.init(site=site, sites_path=sites)
            try:
                frappe.connect()
                frappe.set_user("Administrator")
                # Pin independent MariaDB snapshots as real requests do before calling an RPC.
                frappe.db.get_value("POS Invoice", self.prefix, "status")
                ready.wait()
                result = operation()
                frappe.db.commit()
                return result
            finally:
                frappe.destroy()
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(request) for _ in range(2)]
            return [future.result(timeout=20) for future in calls]

    def test_overlapping_preparations_grant_only_one_dispatch_lease(self):
        from ury.ury_pos import api

        name = self.committed_copy()
        prepare = lambda: api.print_bill_copy(name, "one", delivery="qz")
        responses = self.overlap(prepare)
        owners = [res for res in responses if res.get("html")]
        self.assertEqual(len(owners), 1)
        self.assertEqual(sorted(res["status"] for res in responses), ["IN_FLIGHT", "RESERVED"])
        token = owners[0]["dispatch_token"]
        api.release_bill_copy(name, "one", token)
        retry = prepare()
        self.assertEqual(retry["copy_number"], owners[0]["copy_number"])
        self.assertNotEqual(retry["dispatch_token"], token)
        with self.assertRaises(frappe.PermissionError):
            api.confirm_bill_copy(name, "one", dispatch_token=token)
        frappe.db.rollback()  # Age the lease from a new request snapshot.
        frappe.db.set_value(api._COPY_LOG, retry["print_job_id"], "dispatch_until", "2000-01-01 00:00:00")
        frappe.db.commit()
        renewed = prepare()
        self.assertEqual(renewed["copy_number"], retry["copy_number"])
        self.assertNotEqual(renewed["dispatch_token"], retry["dispatch_token"])

    def test_concurrent_confirmations_both_return_completed(self):
        from ury.ury_pos import api

        name = self.committed_copy()
        reservation = api.print_bill_copy(name, "one", delivery="browser")
        args = {k: reservation[k] for k in ("dispatch_token",) if k in reservation}
        api.begin_bill_copy_dispatch(name, "one", **args, transport="qz")
        responses = self.overlap(lambda: api.confirm_bill_copy(name, "one", **args))
        self.assertEqual([r["status"] for r in responses], ["COMPLETED", "COMPLETED"])
        self.assertEqual({r["print_job_id"] for r in responses}, {reservation["print_job_id"]})
