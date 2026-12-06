"""Lineage contracts exercised through the production POS mutation entry points."""
import json
import unittest
from unittest.mock import patch

from ury.ury_pos import test_void_sent_and_cancel as fixture


class QueryRow(dict):
    # Frappe get_all rows return None for missing attributes, including as_dict.
    __getattr__ = dict.get


class TestVoidEvents(unittest.TestCase):
    setUp = fixture.TestSentItemVoidAndCancelOrder.setUp

    def reduce(self, qty, **kwargs):
        self.h.frappe.session.user = "manager@example.test"
        return self.qty_mod.reduce_order_item_qty(self.invoice.name, "ROW-1", qty, **kwargs)

    def sync(self, invoice, rows, **kwargs):
        return self.order_mod.sync_order(
            items=rows, cashier="cashier@example.test", owner="waiter1@example.test",
            mode_of_payment="Cash", customer="Walk-in", no_of_pax=2, last_invoice=invoice.name,
            waiter="waiter1@example.test", pos_profile="Till A", last_modified_time=invoice.modified,
            table="T1", invoice=invoice.name, order_type="Dine In", room="Main Hall", **kwargs,
        )

    def test_immutable(self):
        from ury.ury.doctype.pos_void_event.pos_void_event import POSVoidEvent
        from unittest.mock import MagicMock
        doc = MagicMock()
        for fresh, flagged, method in [(True, False, "validate"), (False, True, "validate"), (False, True, "on_trash")]:
            doc.is_new.return_value = fresh
            doc.flags.pos_void_server_insert = flagged
            with self.assertRaisesRegex(Exception, "VOID-IMMUTABLE"):
                getattr(POSVoidEvent, method)(doc)

    def test_full_void(self):
        add_invoice = self.h.add_invoice
        def served(*args, **kwargs):
            inv = add_invoice(*args, **kwargs)
            self.h.kots[-1].order_status = "Served"
            return inv
        with patch.object(self.h,"add_invoice",side_effect=served):
            fixture.TestSentItemVoidAndCancelOrder.test_reduce_sent_item_to_zero_uses_void_sent_item_privilege(self)
        row, = self.h.void_events
        self.assertEqual((row.unit_rate, row.voided_amount, row.approval_mode, row.approved_by),
                         (35000, 70000, "Manager PIN", "manager@example.test"))
        self.assertEqual(row.kot, self.h.kots[-1].name)
        self.assertEqual(row.item_name,"Steak")
        self.assertEqual(row.after_served,1)

    def test_partial(self):
        self.invoice = self.h.add_invoice()
        self.reduce(1, reason="VOID-GUEST")
        row, = self.h.void_events
        self.assertEqual((row.qty_before, row.qty_after, row.qty_voided), (2, 1, 1))

    def test_held(self):
        fixture.TestSentItemVoidAndCancelOrder.test_unsent_held_item_reduction_in_reduce_order_item_qty_stays_free(self)
        row, = self.h.void_events
        self.assertEqual((row.void_type, row.approval_mode, row.source), ("Error Correct", "None", "Server"))

    def test_sync(self):
        fixture.TestSentItemVoidAndCancelOrder.test_sync_order_sent_reduction_requires_reason_and_pin_even_with_remove_items_on(self)
        row, = self.h.void_events
        self.assertTrue(row.event_group)
        self.assertEqual(row.action, "Reduce Sent Qty")

    def test_client_removal_cap(self):
        inv = self.h.add_invoice(invoice_printed=0)
        rows = [dict(r.as_dict(), item=r.item_code) for r in inv.items]
        self.sync(inv, rows, error_corrects=json.dumps([dict(item_code="SOUP", qty=1, rate=15000)] * 51))
        self.assertEqual(len(self.h.void_events), 50)
        self.assertTrue(all(r.source == "Client Reported" for r in self.h.void_events))
        self.assertEqual([r.qty for r in inv.items], [2, 1])

    def test_cancel_survivors(self):
        self.invoice = self.h.add_invoice()
        self.reduce(1, reason="VOID-GUEST")
        self.order_mod.cancel_order(self.invoice.name, "VOID-GUEST")
        self.assertEqual(sum(r.qty_voided for r in self.h.void_events if r.item_code == "STEAK"), 2)
        cancelled = [r for r in self.h.void_events if r.void_type == "Cancelled Check"]
        self.assertEqual(len(cancelled), 2)
        self.assertEqual(len({r.event_group for r in cancelled}), 1)

    def test_unsent_cancel(self):
        fixture.TestSentItemVoidAndCancelOrder.test_cancel_unsent_all_held_open_check_stays_free_for_check_owner(self)
        row, = self.h.void_events
        self.assertEqual(row.approval_mode, "None")

    def test_claim_keys(self):
        cases = [
            ("test_reduce_sent_item_to_zero_uses_void_sent_item_privilege",
             "invoice item_row_name item_code previous_qty new_qty delta reason note is_waste"),
            ("test_sync_order_sent_reduction_requires_reason_and_pin_even_with_remove_items_on",
             "invoice reductions reason note is_waste"),
            ("test_cancel_sent_open_check_with_manager_pin_keeps_cashier_session_and_links_kot_and_waste",
             "invoice reason note is_waste"),
        ]
        for method, keys in cases:
            with self.subTest(method=method):
                self.setUp()
                getattr(fixture.TestSentItemVoidAndCancelOrder, method)(self)
                self.assertEqual(set(json.loads(self.h.auth_logs[-1].claim_values)), set(keys.split()))

    def test_two_waste_entries(self):
        self.invoice = self.h.add_invoice()
        first = self.reduce(1, reason="WASTE-SPOILED")
        second = self.reduce(0, reason="WASTE-SPOILED")
        for kot in [*first["cancel_kot_names"], *second["cancel_kot_names"]]:
            self.h.frappe.db.set_value.assert_any_call("URY KOT Items", {"parent":kot,"cancelled_qty":[">",0]},
                                                       "disposition","Wasted",update_modified=False)
        self.assertNotEqual(first["waste_stock_entry"], second["waste_stock_entry"])
        self.assertEqual([r.waste_stock_entry for r in self.h.void_events],
                         [first["waste_stock_entry"], second["waste_stock_entry"]])

    def test_recorder_failure_propagates(self):
        self.invoice = self.h.add_invoice()
        with patch("ury.ury_pos.void_events.record_void_events", side_effect=RuntimeError("recorder unavailable")):
            with self.assertRaisesRegex(RuntimeError, "recorder unavailable"):
                self.reduce(1, reason="VOID-GUEST")
        self.h.frappe.db.commit.assert_not_called()

    def test_return_line_in_sales_ledger(self):
        from ury.ury_pos.void_events import record_reversal
        ret = self.h.add_invoice(docstatus=1)
        ret.return_against = "SALE-1"
        ret.items[0].qty = -1
        ret.items = ret.items[:1]
        record_reversal(ret, "Return", {}, "manager@example.test")
        event, = self.h.void_events
        self.assertEqual((event.void_type, event.in_sales_ledger, event.invoice, event.against_invoice),
                         ("Post-Close Reversal", 1, ret.name, "SALE-1"))

    def test_accounting_neutral_doctype(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "ury/doctype/pos_void_event/pos_void_event.json").read_text())
        self.assertFalse(schema.get("is_submittable"))
        self.assertNotIn('"POS Void Event":', (root / "hooks.py").read_text())
        self.assertFalse(any(p.get("write") or p.get("create") or p.get("delete") for p in schema["permissions"]))

    def test_row_size_budget(self):
        from ury.ury_pos.test_pos_invoice_row_size_budget import TestPosInvoiceRowSizeBudget
        TestPosInvoiceRowSizeBudget("test_pos_invoice_custom_fields_fit_mariadb_row_size_budget").debug()

    def test_legacy_reconstruction(self):
        from ury.ury_pos.void_events import legacy_lines
        inv = self.h.add_invoice()
        version = fixture.Doc(docname=inv.name, creation=inv.creation, owner="waiter1@example.test", data=json.dumps({
            "removed":[["items", {"name":"OLD","item_code":"SOUP","item_name":"Soup","rate":10,"qty":2}]],
            "row_changed":[]}))
        with patch.object(self.h.frappe, "get_all", side_effect=lambda dt, **kw: [version] if dt == "Version" else []):
            line, = legacy_lines(inv)
        self.assertEqual((line["source"], line["item_name"], line["voided_amount"]),
                         ("Legacy Reconstructed", "Soup", 20))
        self.assertIsNone(line.get("approved_by"))
        log = fixture.Doc(reference_name=inv.name, name="LOG-7",event_time=inv.creation,claim_values='{"item_code":"SOUP"}',
            privilege="void_sent_item",requester="waiter1@example.test",approver="manager",reason="Spill")
        ticket = fixture.Doc(invoice=inv.name, name="C-KOT",creation=inv.creation,type="Partially cancelled",
            comments="Spill",custom_void_reason_code="WASTE",custom_waste_stock_entry="MAT-7",
            kot_items=[fixture.Doc(parent="C-KOT", item="SOUP")])
        sources = {"Version":[version],"POS Authorisation Log":[log],"URY KOT":[ticket],
                   "URY KOT Items":ticket.kot_items}
        with patch.object(self.h.frappe,"get_all",side_effect=lambda dt,**kw:sources.get(dt,[])), patch.object(
            self.h.frappe,"get_doc",return_value=ticket):
            line, = legacy_lines(inv)
        self.assertEqual((line["kot"],line["waste_stock_entry"],line["authorisation_log"],line["approved_by"]),
                         ("C-KOT","MAT-7","LOG-7","manager"))
        self.h.frappe.db.set_value.assert_not_called()

    def test_cutover_patch_idempotent(self):
        from ury.patches.v3_48 import set_void_event_cutover
        self.h.frappe.db.get_default.side_effect = [None, "2026-01-02T03:04:05"]
        set_void_event_cutover.execute()
        set_void_event_cutover.execute()
        self.h.frappe.db.set_default.assert_called_once()

    def test_cashier_cannot_read_other_shift(self):
        from ury.ury_pos.void_events import shift_void_summary
        inv = self.h.add_invoice()
        self.h.frappe.session.user = "cashier@example.test"
        with self.assertRaises(self.h.frappe.PermissionError):
            shift_void_summary(pos_opening_entry="OTHER", pos_profile=inv.pos_profile)

        shift = fixture.Doc(name="SHIFT",pos_profile=inv.pos_profile,company=inv.company,
                            user=self.h.frappe.session.user,status="Open",docstatus=1,
                            period_start_date=inv.creation)
        event = fixture.Doc(void_type="Item Void",voided_amount=10,reason_code="SPILL",
                            requested_by=shift.user,approved_by="manager",approval_mode="Manager PIN")
        def read_events(dt, **kw):
            return [] if kw.get("pluck") or dt != "POS Void Event" else [event]
        with patch.object(self.h.frappe.db,"get_value",return_value=shift), patch.object(
            self.h.frappe,"get_all",side_effect=read_events), patch.object(
            self.h.frappe,"get_list",create=True,return_value=[]), patch(
            "ury.ury_pos.api.getBranch",return_value=inv.branch):
            own = shift_void_summary("SHIFT",inv.pos_profile)
            self.assertFalse(own.get("by_employee"))
            self.assertFalse(own.get("by_approver"))
            self.h.frappe.session.user = "manager@example.test"
            manager = shift_void_summary("SHIFT",inv.pos_profile)
            self.assertEqual(manager["item_voids"],dict(count=1,value=10,manager_pin_count=1))
            self.assertEqual(manager["by_approver"],[dict(name="manager",count=1,value=10)])
            with patch("ury.ury_pos.api.getBranch",return_value="Other"):
                with self.assertRaises(self.h.frappe.PermissionError):
                    shift_void_summary("SHIFT",inv.pos_profile)

    def test_invalid_client_quantities(self):
        from ury.ury_pos.void_events import client_corrections
        for qty in [0, -1, "Infinity", "NaN", [], None]:
            with self.subTest(qty=qty):
                self.assertEqual(client_corrections([{"item_code":"SOUP","qty":qty}]), [])

    def test_held_sync(self):
        fixture.TestSentItemVoidAndCancelOrder.test_unsent_held_item_removal_in_sync_order_stays_free_for_waiter(self)
        row, = self.h.void_events
        self.assertEqual((row.void_type,row.source,row.qty_voided), ("Error Correct","Server",2))

    def test_bad_version_structures_do_not_break_check_detail(self):
        from ury.ury_pos.void_events import legacy_lines
        invoice = self.h.add_invoice()
        for data in [None, [], 42, {"removed": [["items"], ["items", None]]}]:
            version = fixture.Doc(docname=invoice.name, creation=invoice.creation, owner="user", data=json.dumps(data))
            with self.subTest(data=data), patch.object(self.h.frappe, "get_all",
                    side_effect=lambda dt, **kw: [version] if dt == "Version" else []):
                self.assertEqual(legacy_lines(invoice), [])

    def test_unkeyed_version_replacement_counts_only_the_net_drop(self):
        from ury.ury_pos.void_events import legacy_lines
        invoice = self.h.add_invoice()
        def row(name, qty):
            return ["items", dict(name=name, item_code="SOUP", qty=qty, rate=5)]
        for added, expected in [(2, 0), (1, 1)]:
            data = {"removed": [row("A", 1), row("B", 1)], "added": [row("C", added)]}
            version = fixture.Doc(docname=invoice.name, creation=invoice.creation, owner="user", data=json.dumps(data))
            with self.subTest(added=added), patch.object(self.h.frappe, "get_all",
                    side_effect=lambda dt, **kw: [version] if dt == "Version" else []):
                self.assertEqual(sum(r["qty_voided"] for r in legacy_lines(invoice)), expected)

    def test_legacy_merge_survivors_are_not_cancellations(self):
        from ury.ury_pos.void_events import legacy_lines
        invoice = self.h.add_invoice()
        invoice.update(docstatus=2, cancel_reason="Added to check INV-1")
        with patch.object(self.h.frappe, "get_all", return_value=[]):
            self.assertEqual(legacy_lines(invoice), [])

    def test_long_free_text_void_fits_persisted_field_types(self):
        from pathlib import Path
        from ury.ury_pos import void_return_reopen
        reason = "a" * 220
        self.invoice = self.h.add_invoice()
        with patch.object(void_return_reopen, "_active_pos_reasons", return_value=[]):
            self.reduce(1, reason=reason, note="Guest note")
        event, = self.h.void_events
        self.assertIn(reason, event.reason_text)
        self.assertEqual(event.reason_note, "Guest note")
        self.assertEqual(event.reason_code, reason[:140])
        schema = Path(__file__).parents[1] / "ury/doctype/pos_void_event/pos_void_event.json"
        fields = {f["fieldname"]: f for f in json.loads(schema.read_text())["fields"]}
        self.assertEqual(fields["reason_text"]["fieldtype"], "Small Text")

    def test_direct_save_records_one_privileged_reduction_after_update(self):
        self.h.frappe.session.user = "manager@example.test"
        original = self.h.add_invoice(invoice_printed=0)
        edited = fixture.Doc(original)
        edited["items"] = [fixture.Doc(original.items[0], qty=1), fixture.Doc(original.items[1])]
        self.inv_hook.validate_invoice(edited, "validate")
        self.assertEqual(self.h.void_events, [])
        with patch.object(self.inv_hook, "sync_merged_invoice"):
            self.inv_hook.on_update(edited, "on_update")
            self.inv_hook.on_update(edited, "on_update")
        event, = self.h.void_events
        self.assertEqual((event.invoice, event.qty_before, event.qty_after, event.action),
                         (original.name, 2, 1, "Reduce Sent Qty"))
        self.assertEqual((event.approval_mode, event.approved_by, event.channel),
                         ("Own Privilege", self.h.frappe.session.user, "Desk / REST"))

    def discard_hook(self):
        from importlib import import_module
        from ury.hooks import doc_events
        path = doc_events["POS Invoice"]["before_discard"]
        module, name = path.rsplit(".", 1)
        return getattr(import_module(module), name)

    def test_native_discard_requires_the_server_cancellation_path(self):
        invoice = self.h.add_invoice(invoice_printed=1)
        guard = self.discard_hook()
        for user in ["cashier@example.test", "waiter1@example.test", "Administrator"]:
            self.h.frappe.session.user = user
            with self.subTest(user=user), self.assertRaises(self.h.frappe.PermissionError):
                guard(invoice, "before_discard")

    def test_cancel_and_merge_authorize_only_their_own_discard(self):
        self.h.frappe.session.user = "manager@example.test"
        guard = self.discard_hook()
        for action in ["cancel", "merge"]:
            invoice = self.h.add_invoice("SRC-" + action)
            discard = invoice.discard.side_effect

            def checked_discard():
                guard(invoice, "before_discard")
                discard()

            invoice.discard.side_effect = checked_discard
            if action == "cancel":
                self.order_mod.cancel_order(invoice.name, "VOID-GUEST")
            else:
                self.order_mod._discard_added_check(invoice, fixture.Doc(name="DEST"), invoice.company, False, False)
            invoice.discard.assert_called_once()
            with self.subTest(action=action), self.assertRaises(self.h.frappe.PermissionError):
                guard(invoice, "before_discard")

    def test_free_text_void_reason_reserves_the_merge_marker(self):
        from ury.ury_pos import void_return_reopen as ops
        invoice = self.h.add_invoice()
        reason = "  aDdEd To ChEcK T5  "
        with patch.object(ops, "_active_pos_reasons", return_value=[]), patch.object(
            self.order_mod, "_configured_void_reasons", return_value=[]
        ):
            with self.subTest(path="cancel"), self.assertRaises(self.h.frappe.ValidationError):
                self.order_mod._validated_void_reason(invoice, reason)
            for privilege in ["cancel_check", "void_sent_item", "reduce_sent_qty"]:
                with self.subTest(privilege=privilege), self.assertRaises(self.h.frappe.ValidationError):
                    ops.resolve_pos_reason(privilege, invoice.pos_profile, reason)

    def replay_query_rows(self, docstatus=0, versions=(), tickets=(), ticket_rows=None):
        from ury.ury_pos.void_events import replay_legacy_lines

        item = QueryRow(name="ROW", item_code="Soup", qty=2, rate=5)
        self.assertTrue(hasattr(item, "as_dict"))
        self.assertIsNone(item.as_dict)
        invoice = QueryRow(name="CHECK", docstatus=docstatus, items=[item])
        return replay_legacy_lines(invoice, versions, [], tickets, ticket_rows or {})

    def test_replay_cancelled_check_with_query_rows(self):
        line, = self.replay_query_rows(docstatus=2)
        self.assertEqual((line["void_type"], line["item_code"], line["voided_amount"]),
                         ("Cancelled Check", "Soup", 10))

    def test_replay_version_removal_with_query_rows(self):
        removed = {"name": "OLD", "item_code": "Tea", "qty": 1, "rate": 3}
        version = QueryRow(data={"removed": [["items", removed]]}, owner="cashier")
        line, = self.replay_query_rows(versions=[version])
        self.assertEqual((line["void_type"], line["item_code"], line["voided_amount"]),
                         ("Item Void", "Tea", 3))

    def test_replay_partial_kot_with_query_rows(self):
        kot = QueryRow(name="KOT-1", type="Partially cancelled", creation="2025-01-01 09:00:00")
        items = [QueryRow(item="Soup", cancelled_qty=1)]
        line, = self.replay_query_rows(tickets=[kot], ticket_rows={kot.name: items})
        self.assertEqual((line["void_type"], line["kot"], line["qty_voided"]),
                         ("Item Void", kot.name, 1))
