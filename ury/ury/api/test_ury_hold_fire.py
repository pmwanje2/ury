"""U3 behavior regressions using real staff pricing/KOT/ownership code, no site."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from ury.ury.api.test_ury_kot_notes import OrderingCases


class Row(SimpleNamespace):
    def get(self, key, default=None):
        return getattr(self, key, default)


class HoldFireTests(OrderingCases, TestCase):
    def setUp(self):
        super().setUp()
        self.framework.session.user = "waiter@example.com"
        self.pos_profile.get = lambda key, default=None: getattr(self.pos_profile, key, default)
        self.pos_profile.ury_enable_hold_fire = 1
        self.invoice.docstatus = 0
        self.invoice.custom_merged_pos_invoice = None
        self.invoice.modified = "2026-10-16 12:00:00"
        self.invoice.get.side_effect = lambda key, default=None: getattr(self.invoice, key, default)
        self.invoice.as_dict.side_effect = lambda: {"name": self.invoice.name, "items": [vars(row).copy() for row in self.invoice.items]}
        self.invoice.reload.return_value = self.invoice
        self.invoice.append.side_effect = self.append_row
        self.framework.db.get_list.side_effect = lambda dt, **kw: ([Row(price_list_rate=100)] if dt == "Item Price" else [])
        self.framework.get_value.side_effect = self.get_value
        self.order.getBranch.return_value = "Branch A"
        self.order.getRoom.return_value = [{"name": "Dining"}]
        self.framework.db.sql.return_value = []

    def append_row(self, field, data):
        self.assertEqual(field, "items")
        row = Row(**data)
        row.name = data.get("name") or f"row-{len(self.invoice.items) + 1}"
        row.amount = row.qty * row.rate
        self.invoice.items.append(row)
        return row

    def row(self, name="held-1", held=1, qty=1, note="no onions", code="Fish", course="Main"):
        row = Row(name=name, item_code=code, item_name=code, qty=qty, comment=note,
                  ury_held=held, custom_course=course, rate=100, amount=qty * 100)
        self.invoice.items.append(row)
        return row

    def sync(self, items, **kwargs):
        return self.order.sync_order(items, "untrusted", "untrusted", "Cash", "Walk-in", 2,
                                    self.invoice.name, "untrusted", self.pos_profile.name,
                                    last_modified_time=self.invoice.modified, **kwargs)

    @staticmethod
    def request(name=None, held=1, qty=1, note="no onions", code="Fish"):
        return dict(name=name, item=code, item_name=code, qty=qty, comment=note, ury_held=held, rate=1)

    def fire(self, **kwargs):
        method = getattr(self.order, "fire_items", None)
        self.assertTrue(callable(method), "Staff fire_items action is missing")
        return method(self.invoice.name, **kwargs)

    def test_hold_is_persisted_but_not_sent_and_price_remains_server_authoritative(self):
        self.sync([self.request()])
        self.assertEqual(self.invoice.items[0].get("ury_held"), 1)
        self.assertEqual(self.invoice.items[0].rate, 100)
        self.assertEqual(self.invoice.waiter, "waiter@example.com")
        self.assertEqual(self.ticket_lines(), [])

    def reload_stored_pricing(self):
        self.invoice.selling_price_list = "Stored Price List"
        self.invoice.taxes_and_charges = "Stored Tax"
        return self.invoice

    def test_lock_reload_preserves_native_resolved_menu_price_and_tax_on_sync(self):
        # get_order_invoice resolves current menu price/tax in memory before
        # returning; the stored invoice can still carry the previous menu.
        self.invoice.selling_price_list = "Resolved Menu Price List"
        self.invoice.taxes_and_charges = "Resolved Menu Tax"
        self.invoice.reload.side_effect = self.reload_stored_pricing
        self.sync([self.request()])
        price_queries = [call.kwargs["filters"]["price_list"] for call in self.framework.db.get_list.call_args_list
                         if call.args[0] == "Item Price"]
        self.assertEqual(price_queries, ["Resolved Menu Price List"])
        self.assertEqual(self.invoice.taxes_and_charges, "Resolved Menu Tax")

    def test_lock_reload_preserves_native_resolved_tax_for_normal_settlement(self):
        self.row("sent", held=0)
        self.invoice.selling_price_list = "Resolved Menu Price List"
        self.invoice.taxes_and_charges = "Resolved Menu Tax"
        self.invoice.reload.side_effect = self.reload_stored_pricing
        self.invoice.rounded_total = self.invoice.grand_total
        self.invoice.precision.return_value = 2
        self.invoice.payments = []
        self.invoice.append.side_effect = lambda field, data: getattr(self.invoice, field).append(Row(**data))
        tender = [{"mode_of_payment": "Cash", "amount": self.invoice.grand_total}]
        self.order.make_invoice("Walk-in", tender, "untrusted", "POS A", "untrusted", invoice=self.invoice.name)
        self.assertEqual(self.invoice.taxes_and_charges, "Resolved Menu Tax")

    def test_hold_and_fire_default_off_refuses_hold(self):
        self.pos_profile.ury_enable_hold_fire = 0
        with self.assertRaisesRegex(ValueError, "HOLD-DISABLED"):
            self.sync([self.request()])
        self.invoice.save.assert_not_called()

    def test_offline_replay_refuses_held_lines(self):
        with self.assertRaisesRegex(ValueError, "HOLD-OFFLINE"):
            self.sync([self.request()], offline_printed=1)

    def test_desk_callback_uses_saved_release_state_keys_and_notes(self):
        held = self.row('h', held=1, note='later')
        sent = self.row('s', held=0, note='now')
        held.reservation_line_key, sent.reservation_line_key = 'cart-h', 'cart-s'
        self.kot.kot_execute(self.invoice.name, self.invoice.customer, None,
                             [dict(name=r.name, item_code=r.item_code, item_name=r.item_name, qty=r.qty)
                              for r in self.invoice.items])
        self.assertEqual(self.ticket_lines(), [('Fish', 1, 'now')])
        self.assertEqual(self.tickets[0].kot_items[0].reservation_line_key, 'ref:Fish:cart-s')

    def test_desk_removing_last_held_row_keeps_unkeyed_sent_dish_unchanged(self):
        sent = self.row('sent', held=0)
        before = [vars(sent).copy(), dict(name='removed', item_code='Tea', item_name='Tea',
                                          qty=1, ury_held=1, comment='later')]
        self.kot.kot_execute(self.invoice.name, self.invoice.customer, None, [vars(sent)], before)
        self.assertEqual(self.tickets, [])

    def test_fire_line_is_idempotent_preserves_price_notes_and_sends_only_that_line(self):
        self.row()
        self.row("held-2", note="chilli", qty=2)
        self.fire(line="held-1")
        self.fire(line="held-1")
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "no onions")])
        self.assertEqual([row.ury_held for row in self.invoice.items], [0, 1])
        self.assertEqual([row.rate for row in self.invoice.items], [100, 100])

    def test_fire_course_reuses_native_course_and_does_not_fire_other_courses(self):
        self.row()
        self.row("held-2", note="chilli", qty=2)
        self.row("dessert", code="Tea", course="Dessert")
        self.fire(course="Main")
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "no onions"), ("Fish", 2, "chilli")])
        self.assertEqual(self.invoice.items[-1].ury_held, 1)

    def test_fire_preserves_fractional_quantities_and_ignores_equivalent_float_baseline(self):
        self.row("sent", held=0, qty=2.0)
        self.row("held", qty=0.25)
        self.fire(line="held")
        self.assertEqual(self.ticket_lines(), [("Fish", 0.25, "no onions")])
        self.tickets.clear()
        self.kot.kot_execute(self.invoice.name, self.invoice.customer, None,
                             [self.line("plain", "2")], [self.line("plain", 2.0)])
        self.assertEqual(self.tickets, [])

    def test_fire_same_dish_note_as_sent_line_sends_only_held_quantity(self):
        self.row("sent", held=0, qty=2)
        self.row(qty=3)
        self.fire(line="held-1")
        self.assertEqual(self.ticket_lines(), [("Fish", 3, "no onions")])

    def test_other_waiter_cannot_fire(self):
        self.row()
        self.framework.get_roles.return_value = ["URY Captain"]
        self.framework.session.user = "other@example.com"
        with self.assertRaises(PermissionError):
            self.fire(line="held-1")
        self.assertEqual(self.invoice.items[0].ury_held, 1)
        self.invoice.save.assert_not_called()

    def test_fire_requires_document_write_and_branch_and_room_access(self):
        self.row()
        self.framework.has_permission.return_value = False
        with self.assertRaises(PermissionError):
            self.fire(line="held-1")
        self.framework.has_permission.return_value = True
        self.order.getBranch.return_value = "Other branch"
        with self.assertRaises(PermissionError):
            self.fire(line="held-1")
        self.order.getBranch.return_value = "Branch A"
        self.invoice.restaurant_table = "T-1"
        self.framework.get_roles.return_value = ["URY Captain"]
        original = self.framework.db.get_value.side_effect
        self.framework.db.get_value.side_effect = lambda dt, key, field: "Other room" if field == "restaurant_room" else original(dt, key, field)
        with self.assertRaises(PermissionError):
            self.fire(line="held-1")

    def test_fire_refuses_closed_disabled_and_invalid_selection(self):
        self.row()
        for kwargs in ({}, {"line": "missing"}, {"line": "held-1", "course": "Main"}, {"course": "missing"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.fire(**kwargs)
        self.pos_profile.ury_enable_hold_fire = 0
        with self.assertRaisesRegex(ValueError, "HOLD-DISABLED"):
            self.fire(line="held-1")
        self.pos_profile.ury_enable_hold_fire = 1
        self.invoice.docstatus = 1
        with self.assertRaises(ValueError):
            self.fire(line="held-1")

    def test_sync_cannot_silently_fire_or_rehold_sent_line(self):
        self.row()
        with self.assertRaisesRegex(ValueError, "URY_HOLD_REQUIRES_FIRE"):
            self.sync([self.request("held-1", held=0)])
        self.invoice.items = []
        self.row("sent", held=0)
        with self.assertRaisesRegex(ValueError, "URY_ALREADY_SENT"):
            self.sync([self.request("sent")])

    def test_unsent_note_edit_does_not_need_kitchen_removal_permission(self):
        self.pos_profile.remove_items = 0
        self.row()
        self.sync([self.request("held-1", note="extra chilli")])
        self.assertEqual([(row.comment, row.ury_held) for row in self.invoice.items],
                         [("extra chilli", 1)])
        self.assertEqual(self.tickets, [])

    def test_held_note_cannot_offset_a_sent_note_reduction(self):
        self.pos_profile.remove_items = 0
        self.row("sent", held=0, note="no onions")
        self.row("held", note="extra chilli")
        before = [(vars(row).copy()) for row in self.invoice.items]
        with self.assertRaises(PermissionError):
            self.sync([self.request("sent", held=0, note="extra chilli"),
                       self.request("held", note="no onions")])
        self.assertEqual([vars(row).copy() for row in self.invoice.items], before)
        self.invoice.save.assert_not_called()
        self.assertEqual(self.tickets, [])

    def test_comments_alias_cannot_bypass_sent_note_removal_permission(self):
        self.pos_profile.remove_items = 0
        self.row("sent", held=0, note="")
        before = [vars(row).copy() for row in self.invoice.items]
        request = self.request("sent", held=0, note="")
        del request["comment"]
        request["comments"] = "extra chilli"
        with self.assertRaises(PermissionError):
            self.sync([request])
        self.assertEqual([vars(row).copy() for row in self.invoice.items], before)
        self.invoice.save.assert_not_called()
        self.assertEqual(self.tickets, [])

    def test_held_quantity_reduction_allowed_without_sent_void_permission(self):
        # Under B2a Amendment 1, unsent held (ury_held=1) lines are freely editable/removable even when remove_items=0.
        self.pos_profile.remove_items = 0
        self.row(qty=2)
        self.sync([self.request("held-1", qty=1)])
        self.assertEqual([(row.name, row.qty, row.ury_held) for row in self.invoice.items], [("held-1", 1, 1)])
        self.assertEqual(self.tickets, [])
        self.assertEqual([(event.void_type, event.pos_opening_entry) for event in self.void_events],
                         [("Error Correct", self.opening.name)])

    def test_repartitioning_same_sent_note_does_not_emit_a_kitchen_cancellation(self):
        self.pos_profile.remove_items = 0
        self.row("sent", held=0, qty=2)
        self.sync([self.request("sent", held=0), self.request(held=0)])
        self.assertEqual(self.tickets, [])

    def test_held_identity_survives_sync_and_unsent_removal_does_not_cancel_kitchen(self):
        self.framework.get_roles.return_value = ["URY Manager"]
        self.row()
        self.row("sent", held=0, note="chilli", qty=2)
        self.sync(
            [self.request("held-1", qty=3), self.request("sent", held=0, note="chilli", qty=1)],
            void_reason="Guest changed mind",
        )
        self.assertEqual(self.invoice.items[0].name, "held-1")
        self.assertEqual([(r.comments, r.cancelled_qty) for t in self.tickets for r in t.kot_items], [("chilli", 1)])
        self.tickets.clear()
        self.sync([self.request("sent", held=0, note="chilli", qty=1)])
        self.assertEqual(self.tickets, [])

    def test_sync_does_not_swallow_kitchen_failure_when_feature_enabled(self):
        with patch.object(self.order, "kot_execute", side_effect=RuntimeError("printer failed")):
            with self.assertRaisesRegex(ValueError, "printer failed"):
                self.sync([self.request(held=0)])

    def test_whole_order_cancel_excludes_held_lines(self):
        self.row()
        self.row("sent", held=0, note="chilli", qty=2)
        with patch.object(self.order, "process_items_for_cancel_kot") as cancel:
            self.order.cancel_kot(self.invoice.name)
        self.assertEqual([(r["comments"], r["qty"]) for r in cancel.call_args.args[3]], [("chilli", 2)])

    def test_whole_order_cancel_aggregates_duplicate_sent_note_identity(self):
        self.row("sent-1", held=0, qty=2)
        self.row("sent-2", held=0, qty=3)
        self.row("held", qty=4)
        self.order.cancel_kot(self.invoice.name)
        self.assertEqual([(row.cancelled_qty, row.comments) for ticket in self.tickets for row in ticket.kot_items],
                         [(5, "no onions")])

    def test_direct_submit_refuses_held_rows(self):
        self.row()
        with self.assertRaisesRegex(ValueError, "URY_HELD_NOT_FIRED"):
            self.order.submit_order_invoice(self.invoice.name)
        self.invoice.submit.assert_not_called()

    def test_new_round_cannot_reuse_a_saved_reservation_key(self):
        self.row("sent", held=0).reservation_line_key = "cart-key"
        with self.assertRaisesRegex(ValueError, "URY_LINE_KEY_REUSED"):
            self.sync([{**self.request(held=0), "reservation_line_key": "cart-key"}], append=1)
        self.invoice.save.assert_not_called()
        self.assertEqual(self.tickets, [])

    def test_authorized_keyed_note_change_cancels_original_and_sends_replacement(self):
        self.framework.get_roles.return_value = ["URY Manager"]
        old = self.row("sent", held=0, note="plain")
        old.reservation_line_key = "cart-line"
        self.historical_tickets = {"KOT-OLD": Row(kot_items=[Row(item="Fish", quantity=1, comments="plain", reservation_line_key="ref:Fish:cart-line")], name="KOT-OLD")}
        original = self.framework.db.get_list.side_effect
        self.framework.db.get_list.side_effect = lambda dt, **kw: [Row(name="KOT-OLD")] if dt == "URY KOT" else original(dt, **kw)
        self.sync(
            [{**self.request("sent", held=0, note="chilli"), "uniqueId": "cart-line"}],
            void_reason="Guest changed mind",
        )
        self.assertEqual([(t.type, t.kot_items[0].comments) for t in self.tickets],
                         [("Order Modified", "chilli"), ("Partially cancelled", "plain")])
        self.assertEqual(self.tickets[-1].original_kot, "KOT-OLD")

    def test_settlement_refuses_held_lines_even_if_switch_was_turned_off(self):
        self.row()
        self.pos_profile.ury_enable_hold_fire = 0
        with self.assertRaisesRegex(ValueError, "URY_HELD_NOT_FIRED"):
            self.order.make_invoice("Walk-in", [], "untrusted", "POS A", "untrusted", invoice=self.invoice.name)
        self.invoice.save.assert_not_called()
        self.invoice.submit.assert_not_called()

    def test_settlement_refuses_held_lines_on_the_native_linked_bill(self):
        self.row("sent", held=0)
        self.invoice.custom_merged_pos_invoice = "LINKED"
        linked = MagicMock()
        linked.name = "LINKED"
        linked.restaurant_table = None
        linked.items = [Row(ury_held=1)]
        original = self.framework.get_doc.side_effect
        self.framework.get_doc.side_effect = lambda dt, name=None: linked if dt == "POS Invoice" and name == "LINKED" else original(dt, name)
        with self.assertRaisesRegex(ValueError, "URY_HELD_NOT_FIRED"):
            self.order.make_invoice("Walk-in", [], "untrusted", "POS A", "untrusted", invoice=self.invoice.name)
        self.invoice.save.assert_not_called()
        linked.save.assert_not_called()
        linked.submit.assert_not_called()

    def test_split_copy_preserves_hold_flag(self):
        row = self.row()
        for key in ("price_list_rate", "base_price_list_rate", "cost_center", "uom", "conversion_factor", "warehouse"):
            setattr(row, key, 1)
        self.assertEqual(self.order._copy_invoice_item_fields(row, 1).get("ury_held"), 1)

    def test_fire_locks_and_reloads_invoice_before_reading_held_state(self):
        self.row()
        self.fire(line="held-1")
        self.assertTrue(any("for update" in call.args[0].lower() for call in self.framework.db.sql.call_args_list))
        self.invoice.reload.assert_called()

    def test_adding_a_new_dish_preserves_an_existing_held_row(self):
        self.row()
        self.sync([self.request("held-1"), self.request(held=0, code="Tea")])
        self.assertEqual(self.ticket_lines(), [("Tea", 1, "no onions")])
        self.assertEqual(self.invoice.items[0].ury_held, 1)

    def test_append_round_with_existing_held_line_sends_only_the_new_round(self):
        self.row()
        self.sync([self.request(held=0, code="Tea")], append=1)
        self.assertEqual(self.ticket_lines(), [("Tea", 1, "no onions")])
        self.assertEqual(self.invoice.items[0].ury_held, 1)

    def test_table_order_restricted_role_cannot_fire_even_with_billing_access(self):
        self.row()
        self.invoice.order_type = "Dine In"
        self.pos_profile.role_restricted_for_table_order = [Row(role="URY Cashier")]
        with self.assertRaises(PermissionError):
            self.fire(line="held-1")

    def test_guest_followup_keeps_reservation_for_saved_held_dish(self):
        self.row().reservation_line_key = "held-cart-line"
        self.framework.session.user = "Guest"
        with patch.object(self.guest, "get_branch_stock_policy", return_value=Row(reservation_control_enabled=True)), \
             patch.object(self.guest, "reconcile_order_reservations") as reconcile:
            self.add(code="Tea")
        args = reconcile.call_args.kwargs
        self.assertEqual(args["previous_items"][0]["reservation_line_key"], "held-cart-line")
        self.assertIn(args["previous_items"][0], args["accepted_items"])
        self.assertEqual(args["accepted_items"][-1]["item"], "Tea")

    def test_fire_checks_branch_on_locked_invoice(self):
        self.row()
        self.invoice.reload.side_effect = lambda: setattr(self.invoice, "branch", "Branch B")
        with self.assertRaises(PermissionError):
            self.fire(line="held-1")
        self.invoice.save.assert_not_called()
        self.assertFalse(self.tickets)

    def test_guest_addition_does_not_release_existing_held_items(self):
        self.row()
        self.framework.session.user = "Guest"
        self.add(code="Tea")
        self.assertEqual(self.ticket_lines(), [("Tea", 1, "")])
        self.assertEqual(self.invoice.items[0].ury_held, 1)

    def test_after_fire_next_sync_and_cancel_keep_the_native_diffs(self):
        self.framework.get_roles.return_value = ["URY Manager"]
        self.row(qty=2)
        self.row("held-2", qty=4, note="chilli")
        self.fire(line="held-1")
        self.tickets.clear()
        self.sync(
            [self.request("held-1", held=0, qty=1), self.request("held-2", qty=4, note="chilli")],
            void_reason="Guest changed mind",
        )
        self.assertEqual([(r.comments, r.cancelled_qty) for t in self.tickets for r in t.kot_items], [("no onions", 1)])

    def test_stale_fire_and_kot_failure_are_not_acknowledged_as_success(self):
        self.row()
        with self.assertRaisesRegex(ValueError, "modified"):
            self.fire(line="held-1", last_modified_time="old version")
        with patch.object(self.order, "kot_execute", side_effect=RuntimeError("KOT failed")):
            with self.assertRaisesRegex(RuntimeError, "KOT failed"):
                self.fire(line="held-1")

    def test_native_custom_fields_default_off_and_hold_survives_upgrade(self):
        native = ModuleType("frappe.custom.doctype.custom_field.custom_field")
        native.create_custom_fields = MagicMock()
        roles = ModuleType("ury.role_permissions")
        roles.setup_role_permissions = MagicMock()
        # Field metadata does not call click; CI deliberately has stdlib only.
        click = ModuleType("click")
        with patch.dict(sys.modules, {native.__name__: native, roles.__name__: roles, "click": click}):
            path = Path(__file__).resolve().parents[2] / "setup_customizations.py"
            spec = importlib.util.spec_from_file_location("hold_fields_test", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            fields = module.get_custom_fields()
        profile = next((f for f in fields["POS Profile"] if f["fieldname"] == "ury_enable_hold_fire"), None)
        self.assertIsNotNone(profile, "Default-off POS Profile hold/fire flag not installed")
        self.assertLess([f["fieldname"] for f in fields["POS Profile"]].index("restaurant_info"), fields["POS Profile"].index(profile))
        self.assertEqual((profile["fieldtype"], profile["default"]), ("Check", "0"))
        held = next((f for f in fields["POS Invoice Item"] if f["fieldname"] == "ury_held"), None)
        self.assertIsNotNone(held, "Native invoice hold field not installed")
        self.assertEqual((held["fieldtype"], held["default"]), ("Check", "0"))
        patches = (Path(__file__).resolve().parents[2] / "patches.txt").read_text()
        self.assertIn("ury.patches.v2_0.hold_fire_fields", patches)
