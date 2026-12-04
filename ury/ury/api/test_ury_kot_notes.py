"""Site-less U1 regressions: real ordering/pricing/KOT code, fake DB and printer."""

import importlib.util
import sys
from datetime import datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch


class Row(SimpleNamespace):
    def get(self, key, default=None):
        return getattr(self, key, default)


class OrderingCases:
    def setUp(self):
        self.framework = MagicMock()
        self.framework._ = lambda text: text
        self.framework.ValidationError = ValueError
        self.framework.PermissionError = PermissionError
        self.framework.whitelist.side_effect = lambda **kwargs: lambda function: function
        self.framework.session = Row(user="Guest", sid="sid-test", data={})
        self.framework.flags = SimpleNamespace()
        self.framework.local = SimpleNamespace(flags=SimpleNamespace())
        self.framework.request = None
        self.framework.set_user.side_effect = lambda user: setattr(self.framework.session, "user", user)
        self.framework.has_permission.return_value = True
        self.framework.get_roles.return_value = ["URY Cashier"]
        self.framework.throw.side_effect = lambda message, exc=ValueError: self.raise_error(message, exc)
        self.privilege_rules = []
        self.framework.db.exists.side_effect = lambda dt, filters=None: (
            bool(self.privilege_rules) if dt == "POS Privilege Rule" else True
        )
        self.framework.db.get_value.side_effect = self.get_value
        self.framework.db.get_list.return_value = [Row(price_list_rate=100)]
        self.framework.db.get_all.return_value = [Row(name="Kitchen")]
        self.opening = Row(
            name="OPEN-POS-A", pos_profile="POS A", user="cashier@example.com", company="Company",
            status="Open", docstatus=1, period_start_date=datetime(2026, 10, 16, 8),
        )
        self.void_events = []
        self.framework.get_all.side_effect = self.get_all
        self.framework.get_precision.return_value = 3
        self.framework.get_doc.side_effect = self.get_doc

        utils = ModuleType("frappe.utils")
        utils.cint = lambda value: int(value or 0)
        utils.getdate = lambda value=None: value
        utils.flt = lambda value, precision=None: round(float(value or 0), precision or 9)
        utils.get_datetime = lambda value: datetime.fromisoformat(str(value))
        utils.now_datetime = lambda: datetime(2026, 10, 16, 12)
        utils.get_system_timezone = lambda: "Africa/Kampala"
        utils.add_to_date = MagicMock()
        document = ModuleType("frappe.model.document")
        document.Document = object
        rate_limiter = ModuleType("frappe.rate_limiter")
        # These cases exercise orders/KOTs, not feedback throttling. Keep the
        # native decorator importable without substituting the feedback suite.
        rate_limiter.rate_limit = lambda **kwargs: lambda function: function
        queries = ModuleType("erpnext.controllers.queries")
        queries.item_query = MagicMock()
        pos_api = ModuleType("ury.ury_pos.api")
        for name in ("getBranch", "getBranchRoom", "getRoom", "posOpening"):
            setattr(pos_api, name, MagicMock(return_value="Branch A"))
        pos_api.resolve_restaurant_menu = MagicMock(return_value={"items": [{"item": "Fish"}, {"item": "Tea"}]})
        printer = ModuleType("ury.ury.api.ury_waiter_print")
        printer.print_combined_waiter_order_slip = MagicMock()
        user_perm = ModuleType("frappe.core.doctype.user_permission.user_permission")
        user_perm.get_user_permissions = lambda user=None: {}
        self.enterContext(patch.dict(sys.modules, {
            "ury.ury.api.ury_mto_work_order_service": MagicMock(),
            "frappe": self.framework, "frappe.utils": utils,
            "frappe.rate_limiter": rate_limiter,
            "frappe.model.document": document, "erpnext.controllers.queries": queries,
            "frappe.core.doctype.user_permission.user_permission": user_perm,
            "ury.ury_pos.api": pos_api, "ury.ury.api.ury_waiter_print": printer,
        }))
        self.kot = self.load_module("ury.ury.api.ury_kot_generate", "ury_kot_generate.py")
        self.order = self.load_module("ury.ury.doctype.ury_order.ury_order", "../doctype/ury_order/ury_order.py")
        self.guest = self.load_module("ury.ury.api.self_ordering", "self_ordering.py")

        self.enterContext(patch.object(self.kot, "resolve_production_units", return_value=["Kitchen"]))
        self.enterContext(patch.object(self.kot, "resolve_production_context", return_value=None))
        self.profile = Row(
            name="Guest Profile", enabled=1, allow_add_to_running_table=1,
            branch="Branch A", pos_profile="POS A", default_customer="Walk-in",
        )
        self.pos_profile = Row(
            name="POS A", company="Company", currency="USD", branch="Branch A", custom_kot_naming_series="KOT-.#####",
            role_allowed_for_billing=[Row(role="URY Cashier")],
            transfer_role_permissions=[], role_restricted_for_table_order=[],
            custom_enable_multiple_cashier=0, applicable_for_users=[], remove_items=1,
        )
        self.session = MagicMock(table=None, invoice="POS-TEST", source="QR Pickup", device=None)
        self.session.name = "SESSION-TEST"
        self.session.ordering_profile = self.profile.name
        self.invoice = MagicMock()
        for name, value in {
            "name": "POS-TEST", "company": "Company", "docstatus": 0, "custom_merged_pos_invoice": None, "customer": "Walk-in", "restaurant_table": None,
            "order_type": "Take Away", "branch": "Branch A", "pos_profile": "POS A",
            "selling_price_list": "Standard Selling", "invoice_created": 1, "invoice_printed": 0,
            "grand_total": 100, "items": [], "custom_merged_tables": "", "waiter": "waiter@example.com",
            "currency": "USD", "conversion_rate": 1,
        }.items():
            setattr(self.invoice, name, value)
        self.invoice.get.side_effect = lambda key, default=None: vars(self.invoice).get(key, default)
        self.invoice.append.side_effect = self.append_invoice
        self.tickets = []
        self.historical_tickets = {}
        self.enterContext(patch.object(self.guest, "_resolve_session", return_value=self.session))
        self.enterContext(patch.object(self.guest, "_resolve_or_create_pos_invoice", return_value=(self.invoice, self.invoice.name)))
        self.enterContext(patch.object(self.order, "get_order_invoice", return_value=self.invoice))

    def load_module(self, name, relative_path):
        path = Path(__file__).parent / relative_path
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        self.enterContext(patch.dict(sys.modules, {name: module}))
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def raise_error(message, exception):
        raise exception(message)

    @staticmethod
    def get_value(doctype, filters, field, *, for_update=False, as_dict=False):
        if doctype == "User":
            if as_dict or isinstance(field, (list, tuple)):
                return {"enabled": 1, "user_type": "System User"}
            return 1 if field == "enabled" else "System User"
        if doctype == "Company" and field == "default_currency":
            return "USD"
        if doctype == "POS Profile" and field in ("company", "branch"):
            return {"company": "Company", "branch": "Branch A"}[field]
        if doctype == "Item" and field == "disabled":
            return 0
        if doctype == "Workflow":
            return None  # the fixture site has no Item Price release workflow
        if isinstance(field, str):
            return {"ury_offline_capture": 1, "item_group": "Food", "course": "Main", "cost_center": "CC", "name": "Menu A",
                    "active_menu": "Menu A"}.get(field)
        return None

    def get_all(self, doctype, **kwargs):
        if doctype == "POS Opening Entry":
            return [self.opening]
        if doctype == "POS Privilege Rule":
            return list(self.privilege_rules)
        if doctype in ("POS Reason", "POS Authorisation Log"):
            return []
        if doctype == "URY Menu Item":
            return [Row(item="Fish"), Row(item="Tea")]
        return [Row(item_group="Food")]

    def get_doc(self, doctype, name=None):
        if isinstance(doctype, dict):
            if doctype["doctype"] == "POS Void Event":
                event = Row(**doctype, flags=Row())
                event.insert = lambda **kwargs: self.void_events.append(event)
                return event
            self.assertEqual(doctype["doctype"], "URY KOT")
            ticket = Row(**doctype, name=f"KOT-{len(self.tickets) + 1}", kot_items=[])
            ticket.append = lambda field, row: ticket.kot_items.append(Row(**row))
            ticket.insert = MagicMock()
            ticket.submit = MagicMock()
            self.tickets.append(ticket)
            return ticket
        if doctype == "URY KOT":
            return self.historical_tickets[name]
        return {
            "URY Self Ordering Profile": self.profile, "POS Profile": self.pos_profile,
            "POS Invoice": self.invoice, "Customer": Row(customer_name="Customer", mobile_number=""),
            "URY Production Unit": Row(item_groups=[Row(item_group="Food")]),
            "Item": Row(item_group="Food"),
        }[doctype]

    def append_invoice(self, field, row):
        self.assertEqual(field, "items")
        self.invoice.items.append(Row(**row, amount=row["qty"] * row["rate"]))

    @staticmethod
    def line(note="", qty=1, code="Fish"):
        return {"item_code": code, "item_name": code, "qty": qty, "comments": note}

    def seed(self, note="", qty=1, code="Fish"):
        self.invoice.items.append(Row(
            item_code=code, item_name=code, qty=qty, comment=note, rate=100, amount=100 * qty,
        ))

    def add(self, note="", qty=1, code="Fish"):
        result = self.guest.add_customer_items("test-session", [{"item": code, "qty": qty, "comment": note}])
        self.framework.log_error.assert_not_called()
        self.assertEqual(self.framework.session.user, "Guest")
        return result

    def ticket_lines(self):
        return [(row.item, row.quantity, row.comments) for ticket in self.tickets for row in ticket.kot_items]


class TestKOTNoteDiff(OrderingCases, TestCase):
    def test_repeat_dish_with_different_note_is_not_dropped(self):
        previous = [self.line("no onions")]
        current = [self.line("no onions"), self.line("extra chilli")]
        self.assertEqual(self.kot.compare_two_array(current, previous), [self.line("extra chilli")])

    def test_quantity_delta_only_subtracts_the_matching_note(self):
        previous = [self.line("no onions", 2), self.line("extra chilli", 1)]
        current = [self.line("no onions", 3), self.line("extra chilli", 2)]
        self.assertEqual(self.kot.compare_two_array(current, previous),
                         [self.line("no onions", 1), self.line("extra chilli", 1)])

    def test_unchanged_noted_lines_do_not_generate_a_ticket(self):
        self.assertEqual(self.kot.compare_two_array([self.line("no onions")], [self.line("no onions")]), [])

    def test_legacy_unnoted_order_still_sends_only_quantity_delta(self):
        previous = [{"item_code": "Fish", "item_name": "Fish", "qty": 2}]
        current = [{"item_code": "Fish", "item_name": "Fish", "qty": 3}]
        self.assertEqual(self.kot.compare_two_array(current, previous),
                         [{"item_code": "Fish", "item_name": "Fish", "qty": 1}])

    def test_missing_null_and_empty_notes_match(self):
        for previous in ({"item_code": "Fish", "qty": 1}, self.line(None), self.line("")):
            with self.subTest(previous=previous):
                self.assertEqual(self.kot.compare_two_array([self.line("")], [previous]), [])
                self.assertEqual(self.kot.get_removed_items([previous], [self.line("")]), [])

    def test_removed_note_variant_is_cancelled_without_removing_the_dish(self):
        previous = [self.line("no onions"), self.line("extra chilli")]
        self.assertEqual(self.kot.get_removed_items(previous, [self.line("no onions")]),
                         [self.line("extra chilli")])

    def test_legacy_removed_dish_is_still_cancelled(self):
        self.assertEqual(self.kot.get_removed_items([self.line()], []), [self.line()])

    def test_cancellation_line_uses_the_quantity_of_its_note_variant(self):
        self.framework.db.get_list.return_value = []
        previous = [self.line("no onions", 2), self.line("extra chilli", 3)]
        self.kot.kot_execute(self.invoice.name, self.invoice.customer, None,
                             [self.line("no onions", 1), self.line("extra chilli", 3)], previous)
        self.assertEqual([(row.quantity, row.cancelled_qty, row.comments)
                          for ticket in self.tickets for row in ticket.kot_items], [(2, 1, "no onions")])

    def test_cancellation_links_the_original_ticket_with_the_matching_note(self):
        self.historical_tickets = {
            "KOT-PLAIN": Row(name="KOT-PLAIN", kot_items=[Row(item="Fish", quantity=2, comments="no onions")]),
            "KOT-HOT": Row(name="KOT-HOT", kot_items=[Row(item="Fish", quantity=1, comments="extra chilli")]),
        }
        self.framework.db.get_list.return_value = [Row(name=name) for name in self.historical_tickets]
        self.kot.create_cancel_kot_doc(
            self.invoice.name, None, [self.line("extra chilli")], "Partially cancelled", "Walk-in",
            None, "POS A", "CNCL-.#####", [self.line("no onions"), self.line("extra chilli")], "Kitchen",
        )
        self.assertEqual(self.tickets[0].original_kot, "KOT-HOT")

    def test_repeat_note_uses_latest_active_release_in_this_station(self):
        # A -> B -> A at two stations. The first A was already cancelled.
        key = 'ref:Fish:seat'
        line = Row(item='Fish', comments='A', reservation_line_key=key, quantity=1)
        history = [('A-old', 'Kitchen', 'New Order', ''), ('A-void', 'Kitchen', 'Partially cancelled', 'A-old'),
                   ('A-current', 'Kitchen', 'Order Modified', ''), ('A-spent', 'Kitchen', 'Order Modified', ''),
                   ('A-spent-void', 'Kitchen', 'Partially cancelled', 'A-spent'),
                   ('A-other', 'Bar', 'Order Modified', '')]
        for name, station, kind, original in history:
            self.historical_tickets[name] = Row(name=name, production=station, type=kind, docstatus=1,
                original_kot=original, kot_items=[line if not original else Row(**vars(line), cancelled_qty=1)])
        def list_tickets(dt, filters, **kwargs):
            kinds = filters['type'][1] if isinstance(filters.get('type'), (list, tuple)) else None
            tickets = [t for t in self.historical_tickets.values() if
                       (not filters.get('production') or filters['production'] == t.production) and
                       (not kinds or t.type in kinds)]
            return list(reversed(tickets)) if 'desc' in kwargs.get('order_by', '') else tickets
        self.framework.db.get_list.side_effect = list_tickets
        self.kot.create_cancel_kot_doc(self.invoice.name, None, [{**self.line('A'), 'reservation_line_key': key}],
            'Partially cancelled', 'Guest', None, 'POS A', 'CNCL-', [self.line('A')], 'Kitchen')
        self.assertEqual(self.tickets[-1].original_kot, 'A-current')

    def test_changing_a_note_cancels_the_old_variant_and_sends_the_new_one(self):
        self.framework.db.get_list.return_value = []
        self.kot.kot_execute(self.invoice.name, "Walk-in", None,
                             [self.line("extra chilli")], [self.line("no onions")])
        self.assertEqual([(ticket.type, row.comments) for ticket in self.tickets for row in ticket.kot_items],
                         [("Order Modified", "extra chilli"), ("Partially cancelled", "no onions")])


class TestGuestKOTNotes(OrderingCases, TestCase):
    def test_guest_dish_has_one_distinct_identity_per_accepted_line(self):
        self.add('warm')
        self.add('warm')
        keys = [r.get('reservation_line_key') for r in self.invoice.items]
        self.assertTrue(all(keys))
        self.assertEqual(len(set(keys)), 2)
        self.assertEqual([t.kot_items[0].reservation_line_key for t in self.tickets],
                         [f'ref:Fish:{k}' for k in keys])

    def test_guest_note_reaches_the_real_kot_line(self):
        self.add("no onions")
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "no onions")])

    def test_second_round_keeps_both_notes_and_sends_only_the_new_dish(self):
        self.seed("no onions")
        result = self.add("extra chilli")
        self.assertEqual([row.comment for row in self.invoice.items], ["no onions", "extra chilli"])
        self.assertEqual([row["comment"] for row in result["items"]], [None, None])
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "extra chilli")])

    def test_repeated_rows_with_the_same_note_produce_only_the_added_quantity(self):
        self.seed("no onions")
        self.seed("no onions")
        self.add("no onions")
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "no onions")])

    def test_old_noted_dish_is_not_resent_or_cancelled_when_another_dish_is_added(self):
        self.seed("no onions")
        self.add(code="Tea")
        self.assertEqual(self.ticket_lines(), [("Tea", 1, "")])

    def test_two_notes_on_one_dish_in_the_same_request_stay_separate(self):
        self.guest.add_customer_items("test-session", [
            {"item": "Fish", "qty": 1, "comment": "no onions"},
            {"item": "Fish", "qty": 1, "comment": "extra chilli"},
        ])
        self.framework.log_error.assert_not_called()
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "no onions"), ("Fish", 1, "extra chilli")])

    def test_legacy_unnoted_repeats_still_send_only_the_added_quantity(self):
        self.seed(None)
        self.seed("")
        self.add()
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "")])

    def test_guest_note_is_capped_to_the_140_character_data_columns_before_pricing(self):
        result = self.add("n" * 141)
        self.assertEqual(self.invoice.items[0].comment, "n" * 140)
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "n" * 140)])
        self.assertIsNone(result["items"][0]["comment"])

    def test_unicode_note_is_capped_in_characters_not_utf8_bytes(self):
        result = self.add("é" * 141)
        self.assertEqual(self.invoice.items[0].comment, "é" * 140)
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "é" * 140)])
        self.assertIsNone(result["items"][0]["comment"])

    def test_note_at_the_column_limit_reaches_the_kitchen_without_truncation(self):
        self.add("n" * 140)
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "n" * 140)])

    def test_short_note_is_not_truncated(self):
        result = self.add("n" * 139)
        self.assertEqual(self.invoice.items[0].comment, "n" * 139)
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "n" * 139)])
        self.assertIsNone(result["items"][0]["comment"])

    def test_null_guest_note_remains_backward_compatible(self):
        self.add(None)
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "")])


class TestStaffKOTNotes(OrderingCases, TestCase):
    def test_whole_order_void_preserves_variant_notes_quantities_and_original_tickets(self):
        self.seed("no onions", 2)
        self.seed("extra chilli")
        for row in self.invoice.items:
            row.get = lambda key, default=None, row=row: getattr(row, key, default)
        self.historical_tickets = {
            "KOT-PLAIN": Row(name="KOT-PLAIN", docstatus=1, kot_items=[Row(item="Fish", quantity=2, comments="no onions")], save=MagicMock()),
            "KOT-HOT": Row(name="KOT-HOT", docstatus=1, kot_items=[Row(item="Fish", quantity=1, comments="extra chilli")], save=MagicMock()),
        }
        self.framework.db.get_list.return_value = [Row(name=name) for name in self.historical_tickets]

        self.order.cancel_kot(self.invoice.name)

        self.assertEqual(len(self.tickets), 1)
        ticket = self.tickets[0]
        self.assertEqual(set(ticket.original_kot.split(",")), {"KOT-PLAIN", "KOT-HOT"})
        self.assertEqual(ticket.type, "Cancelled")
        self.assertEqual([(row.quantity, row.cancelled_qty, row.comments) for row in ticket.kot_items],
                         [(2, 2, "no onions"), (1, 1, "extra chilli")])
        from ury.ury.api.kitchen_ticket_history import is_wholly_cancelled

        self.assertEqual(ticket.naming_series, "CNCL-" + self.pos_profile.custom_kot_naming_series)
        ticket.submit.assert_called_once_with()
        self.framework.db.get_values.return_value = [{"original_kot": ticket.original_kot}]
        for original in self.historical_tickets.values():
            self.assertEqual(original.docstatus, 1)
            original.save.assert_not_called()
            self.assertTrue(is_wholly_cancelled(self.framework, original.name))
        self.assertFalse(is_wholly_cancelled(self.framework, "KOT-OTHER"))

    def test_food_and_drink_rounds_retain_header_and_route_only_new_quantities(self):
        self.kot.resolve_production_units.side_effect = lambda item_code, **kw: ['Bar' if item_code == 'Tea' else 'Kitchen']
        self.invoice.restaurant_table = 'T1'
        self.framework.get_value.return_value = ('Restaurant', 'Branch A', 'Dining')
        self.framework.db.get_value.side_effect = lambda dt, key, field: (
            ('Branch A', 'Dining') if isinstance(field, list) else 'Dining' if field == 'restaurant_room' else self.get_value(dt, key, field))
        self.enterContext(patch.object(self.order, '_merged_partners_for_primary', return_value=[]))
        for qty in (1, 2):
            items = [dict(item=code, item_name=code, qty=qty, comment=note) for code, note in [('Fish','no onions'),('Tea','no sugar')]]
            self.order.sync_order(items=items, cashier=None, owner=None, mode_of_payment='Cash', customer='Walk-in', no_of_pax=2,
                                  last_invoice=None, waiter='waiter@example.com', pos_profile='POS A', order_type='Dine In', table='T1',
                                  guest_label='Party A' if qty == 1 else None, comments='Serve together' if qty == 1 else None)
        self.assertEqual([(t.production, t.comments, t.custom_guest_label, r.quantity, r.comments)
                          for t in self.tickets for r in t.kot_items],
                         [('Kitchen','Serve together','Party A',1,'no onions'), ('Bar','Serve together','Party A',1,'no sugar')] * 2)

    def test_staff_sync_preserves_existing_note_in_the_kot_baseline(self):
        self.seed("no onions")
        with patch.object(self.order, "kot_execute", wraps=self.kot._execute_kot) as execute:
            self.order.sync_order(
                items=[{"item": "Fish", "item_name": "Fish", "qty": 1, "comment": "no onions"}],
                cashier=None, owner=None, mode_of_payment="Cash", customer="Walk-in", no_of_pax=1,
                last_invoice=None, waiter="waiter@example.com", pos_profile="POS A", order_type="Take Away",
            )
        self.assertEqual([(r["item_code"], r["qty"], r["comments"]) for r in execute.call_args.args[4]], [("Fish", 1, "no onions")])
        self.framework.log_error.assert_not_called()
        self.assertEqual(self.tickets, [], "An unchanged noted staff line must not be sent again")


class TestSentNotePermissions(OrderingCases, TestCase):
    def setUp(self):
        super().setUp()
        self.framework.session.user = "waiter@example.com"
        self.framework.get_roles.return_value = ["URY Captain"]
        self.pos_profile.remove_items = 0
        self.invoice.modified = "2026-10-16 12:00:00"
        for name, value in {
            "mobile_number": "old phone", "custom_comments": "old comment", "no_of_pax": 1,
            "cashier": "cashier@example.com", "custom_aggregator_id": None,
            "custom_restaurant_room": None, "payments": [],
        }.items():
            setattr(self.invoice, name, value)
        self.framework.db.get_list.side_effect = lambda doctype, **kwargs: (
            [] if doctype == "URY KOT" else [Row(price_list_rate=100)]
        )

    def append_invoice(self, field, row):
        if field == "payments":
            self.invoice.payments.append(Row(**row))
        else:
            super().append_invoice(field, row)

    @staticmethod
    def requested(note="", qty=1):
        return {"item": "Fish", "item_name": "Fish", "qty": qty, "comment": note, "rate": 0.01}

    def send(self, items, **kwargs):
        return self.order.sync_order(
            items=items, cashier=None, owner=None, mode_of_payment="Cash", customer="Named Customer",
            no_of_pax=5, last_invoice=self.invoice.name, last_modified_time=self.invoice.modified,
            waiter="ignored@example.com", pos_profile="POS A", order_type="Take Away",
            comments="new comment", **kwargs,
        )

    def invoice_state(self):
        fields = (
            "customer", "order_type", "mobile_number", "custom_comments", "no_of_pax", "pos_profile",
            "cashier", "waiter", "custom_aggregator_id", "custom_restaurant_room", "restaurant_table",
            "custom_merged_tables", "invoice_created",
        )
        return {
            **{name: getattr(self.invoice, name) for name in fields},
            "items": [vars(row).copy() for row in self.invoice.items],
            "payments": [vars(row).copy() for row in self.invoice.payments],
        }

    def assert_denied_without_mutation(self, items):
        before = self.invoice_state()
        with patch.object(self.order, "kot_execute", wraps=self.kot._execute_kot) as execute:
            with self.assertRaisesRegex(PermissionError, "not permitted to reduce or remove items"):
                self.send(items)
            execute.assert_not_called()
        self.assertEqual(self.invoice_state(), before)
        self.invoice.append.assert_not_called()
        self.invoice.save.assert_not_called()
        self.assertEqual(self.tickets, [])
        self.framework.db.set_value.assert_not_called()
        self.framework.db.commit.assert_not_called()

    def assert_invalid_line_names_without_mutation(self, items, **kwargs):
        self.pos_profile.ury_enable_hold_fire = 0
        self.invoice.invoice_created = 0
        before = self.invoice_state()
        with patch.object(self.order, "kot_execute", wraps=self.kot._execute_kot) as execute:
            with self.assertRaisesRegex(ValueError, "line"):
                self.send(items, **kwargs)
            execute.assert_not_called()
        self.assertEqual(self.invoice_state(), before)
        self.invoice.append.assert_not_called()
        self.invoice.save.assert_not_called()
        self.assertEqual(self.tickets, [])
        self.framework.db.set_value.assert_not_called()
        self.framework.db.commit.assert_not_called()

    def named_sent_lines(self):
        self.seed("no onions")
        self.invoice.items[-1].name = "line-A"
        self.seed("extra chilli")
        self.invoice.items[-1].name = "line-B"

    def test_duplicate_line_a_cannot_replace_sent_line_b_with_hold_disabled(self):
        self.named_sent_lines()
        self.assert_invalid_line_names_without_mutation([
            {**self.requested("no onions"), "name": "line-A"},
            {**self.requested("extra chilli"), "name": "line-A"},
        ])

    def test_duplicate_line_b_cannot_replace_sent_line_a_with_hold_disabled(self):
        self.named_sent_lines()
        self.assert_invalid_line_names_without_mutation([
            {**self.requested("no onions"), "name": "line-B"},
            {**self.requested("extra chilli"), "name": "line-B"},
        ])

    def test_nonadjacent_duplicate_line_names_are_refused_in_full_replacement(self):
        self.named_sent_lines()
        self.assert_invalid_line_names_without_mutation([
            {**self.requested("no onions", 0.5), "name": "line-A"},
            {**self.requested("extra chilli"), "name": "line-B"},
            {**self.requested("no onions", 0.5), "name": "line-A"},
        ])

    def test_append_refuses_existing_line_name_before_adding_any_round_items(self):
        self.named_sent_lines()
        self.assert_invalid_line_names_without_mutation([
            self.requested("new round"),
            {**self.requested("no onions"), "name": "line-A"},
        ], append=1)

    def test_full_replacement_refuses_unknown_line_name_without_mutation(self):
        self.named_sent_lines()
        self.framework.db.exists.return_value = False
        self.assert_invalid_line_names_without_mutation([
            {**self.requested("no onions"), "name": "line-A"},
            {**self.requested("extra chilli"), "name": "unknown-line"},
        ])

    def test_full_replacement_refuses_foreign_line_name_without_mutation(self):
        self.named_sent_lines()
        self.framework.db.exists.return_value = True
        self.assert_invalid_line_names_without_mutation([
            {**self.requested("no onions"), "name": "line-A"},
            {**self.requested("extra chilli"), "name": "other-invoice-line"},
        ])

    def test_append_refuses_unknown_or_foreign_line_names_without_mutation(self):
        self.named_sent_lines()
        for name, exists in (("unknown-line", False), ("other-invoice-line", True)):
            with self.subTest(name=name):
                self.framework.db.exists.return_value = exists
                self.assert_invalid_line_names_without_mutation([
                    self.requested("new round"),
                    {**self.requested("no onions"), "name": name},
                ], append=1)

    def test_distinct_existing_line_names_remain_valid_with_hold_disabled(self):
        self.pos_profile.ury_enable_hold_fire = 0
        self.named_sent_lines()
        self.send([
            {**self.requested("no onions"), "name": "line-A"},
            {**self.requested("extra chilli"), "name": "line-B"},
        ])
        self.assertEqual([(row.name, row.comment, row.qty) for row in self.invoice.items],
                         [("line-A", "no onions", 1), ("line-B", "extra chilli", 1)])
        self.assertEqual(self.tickets, [])
        self.invoice.save.assert_called_once()

    def test_captain_cannot_replace_a_sent_note_without_removal_permission(self):
        self.seed("no onions")
        self.assert_denied_without_mutation([self.requested("extra chilli")])

    def test_captain_cannot_move_one_sent_noted_portion_to_plain(self):
        self.seed("no onions", 2)
        self.seed("", 1)
        self.assert_denied_without_mutation([self.requested("no onions"), self.requested("", 2)])

    def test_repeated_sent_rows_cannot_hide_a_variant_reduction(self):
        self.seed("no onions")
        self.seed("no onions")
        self.seed("")
        self.assert_denied_without_mutation([self.requested("no onions"), self.requested("", 2)])

    def test_quantity_reduction_is_refused_before_header_or_dummy_payment_mutation(self):
        self.seed("no onions", 2)
        self.invoice.invoice_created = 0
        self.assert_denied_without_mutation([self.requested("no onions")])

    def test_full_line_removal_is_refused_without_mutation(self):
        self.seed("no onions")
        self.assert_denied_without_mutation([])

    def test_manager_with_removal_permission_can_replace_a_sent_note(self):
        self.framework.get_roles.return_value = ["URY Manager"]
        self.pos_profile.remove_items = 1
        self.seed("no onions")
        self.send([self.requested("extra chilli")], void_reason="Guest changed mind")
        self.framework.log_error.assert_not_called()
        self.assertEqual([(ticket.type, row.comments, getattr(row, "cancelled_qty", None))
                          for ticket in self.tickets for row in ticket.kot_items],
                         [("Order Modified", "extra chilli", None), ("Partially cancelled", "no onions", 1)])
        self.assertEqual([(row.comment, row.qty, row.rate) for row in self.invoice.items],
                         [("extra chilli", 1, 100)])
        self.invoice.save.assert_called_once()
        self.assertEqual([(event.void_type, event.pos_opening_entry) for event in self.void_events],
                         [("Item Void", self.opening.name)])

    def test_removal_permission_does_not_require_a_manager_role(self):
        # Under B2a, non-manager roles may perform void_sent_item when granted by POS Privilege Rule.
        self.pos_profile.remove_items = 1
        self.privilege_rules.append(
            Row(
                company="Company",
                pos_profile="",
                privilege="void_sent_item",
                role="URY Captain",
                may_perform=1,
                may_authorise=0,
                max_percent=0,
                max_amount=0,
                requires_reason=0,
                allow_self_approval=0,
                require_clocked_in=0,
                privilege_group=0,
            )
        )
        self.seed("no onions", 2)
        self.seed("")
        self.send([self.requested("no onions"), self.requested("", 2)])
        self.framework.log_error.assert_not_called()
        self.assertEqual([(ticket.type, row.comments, getattr(row, "cancelled_qty", None))
                          for ticket in self.tickets for row in ticket.kot_items],
                         [("Order Modified", "", None), ("Partially cancelled", "no onions", 1)])

    def test_new_note_variant_does_not_require_void_permission_when_sent_note_remains(self):
        self.seed("no onions")
        self.send([self.requested("no onions"), self.requested("extra chilli")])
        self.framework.log_error.assert_not_called()
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "extra chilli")])
        self.assertEqual([ticket.type for ticket in self.tickets], ["Order Modified"])

    def test_new_unsent_order_note_does_not_require_void_permission(self):
        self.invoice.name = None
        self.invoice.waiter = None
        self.send([self.requested("extra chilli")])
        self.framework.log_error.assert_not_called()
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "extra chilli")])
        self.assertEqual(self.invoice.waiter, "waiter@example.com")

    def test_append_round_does_not_treat_omitted_sent_notes_as_removals(self):
        self.seed("no onions")
        self.send([self.requested("extra chilli")], append=1)
        self.framework.log_error.assert_not_called()
        self.assertEqual(self.ticket_lines(), [("Fish", 1, "extra chilli")])
        self.assertEqual([(row.comment, row.qty) for row in self.invoice.items],
                         [("no onions", 1), ("extra chilli", 1)])

    def test_null_missing_and_empty_notes_remain_the_same_sent_identity(self):
        self.seed(None)
        for items in ([self.requested(None)], [self.requested("")],
                      [{"item": "Fish", "item_name": "Fish", "qty": 1}]):
            with self.subTest(items=items):
                self.send(items)
                self.framework.log_error.assert_not_called()
                self.assertEqual(self.tickets, [])

    def test_unchanged_repeated_rows_are_aggregated_for_permission(self):
        self.seed("no onions")
        self.seed("no onions")
        self.send([self.requested("no onions"), self.requested("no onions")])
        self.framework.log_error.assert_not_called()
        self.assertEqual(self.tickets, [])
        self.assertEqual([(row.comment, row.qty) for row in self.invoice.items],
                         [("no onions", 1), ("no onions", 1)])

    def test_removal_permission_does_not_bypass_another_waiters_order_ownership(self):
        self.pos_profile.remove_items = 1
        self.invoice.waiter = "other@example.com"
        self.seed("no onions")
        before = self.invoice_state()
        with self.assertRaisesRegex(PermissionError, "Not permitted to modify this order"):
            self.send([self.requested("extra chilli")])
        self.assertEqual(self.invoice_state(), before)
        self.invoice.save.assert_not_called()
        self.assertEqual(self.tickets, [])


class TestGuestItemName(OrderingCases, TestCase):
    """A guest line carries the Item's name, like a staff line (Simphony: the check line names the menu item)."""

    ITEM_NAMES = {"Fish": "Grilled tilapia", "Tea": "African tea"}

    def get_value(self, doctype, filters, field, *, for_update=False):
        if doctype == "Item" and field == "item_name":
            return self.ITEM_NAMES.get(filters)
        return super().get_value(doctype, filters, field, for_update=for_update)

    def test_guest_line_saves_the_item_name_not_the_code(self):
        self.add(code="Fish")
        self.assertEqual([row.item_name for row in self.invoice.items], ["Grilled tilapia"])

    def test_guest_order_view_shows_the_item_name(self):
        result = self.add(code="Fish")
        self.assertEqual([row["item_name"] for row in result["items"]], ["Grilled tilapia"])

    def test_kitchen_ticket_carries_the_item_name(self):
        self.add(code="Fish")
        self.assertEqual([(row.item, row.item_name) for ticket in self.tickets for row in ticket.kot_items],
                         [("Fish", "Grilled tilapia")])

    def test_guest_dish_added_to_a_staff_order_keeps_both_names(self):
        self.invoice.items.append(Row(
            item_code="Tea", item_name="African tea", qty=1, comment="", rate=100, amount=100,
        ))
        result = self.add(code="Fish")
        self.assertEqual([row["item_name"] for row in result["items"]], ["African tea", "Grilled tilapia"])
        self.assertEqual([(row.item, row.item_name) for ticket in self.tickets for row in ticket.kot_items],
                         [("Fish", "Grilled tilapia")])

    def test_client_supplied_item_name_is_ignored(self):
        self.guest.add_customer_items("test-session", [{"item": "Fish", "item_name": "Free beer", "qty": 1}])
        self.assertEqual([row.item_name for row in self.invoice.items], ["Grilled tilapia"])
