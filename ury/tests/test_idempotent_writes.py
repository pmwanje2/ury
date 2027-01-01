"""Retries must exercise the real URY/ERPNext write paths and database."""

from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from ury.tests.offline_pos_utils import make_offline_pos, send_order, settle_order


class TestIdempotentWrites(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        self.pos = make_offline_pos()
        self.client_order_id = str(uuid4())

    def tearDown(self):
        frappe.set_user("Administrator")
        super().tearDown()

    def send(self, **kwargs):
        return send_order(self.pos, client_order_id=self.client_order_id, round_id="1", **kwargs)

    def test_double_send_saves_one_invoice_and_one_kot(self):
        first = self.send()
        second = self.send()
        invoices = frappe.get_all("POS Invoice", filters={"pos_profile": self.pos.profile.name}, pluck="name")
        kot_count = frappe.db.count("URY KOT", {"pos_profile": self.pos.profile.name, "docstatus": 1})
        self.assertEqual((len(invoices), kot_count), (1, 1), "A retried round must save one invoice and one KOT")
        self.assertEqual(second["name"], first["name"])
        self.assertEqual(frappe.db.count("URY KOT", {"invoice": first["name"], "docstatus": 1}), 1)
        self.assertEqual(frappe.db.get_value("POS Invoice", first["name"], "ury_last_round_id"), "1")

    def test_double_settle_submits_once_and_returns_saved_invoice(self):
        order = self.send()
        from erpnext.accounts.doctype.pos_invoice.pos_invoice import POSInvoice

        original = POSInvoice.on_submit
        submissions = []

        def record_submit(doc):
            original(doc)
            submissions.append(doc.name)

        with patch.object(POSInvoice, "on_submit", record_submit):
            first = settle_order(self.pos, order.name, client_order_id=self.client_order_id, round_id="2")
            try:
                second = settle_order(self.pos, order.name, client_order_id=self.client_order_id, round_id="2")
            except Exception as error:
                self.fail(f"A settled retry must return the saved invoice, not attempt a new settlement: {error}")
        self.assertEqual(submissions, [order.name])
        self.assertIsNotNone(first, "Settlement must return the persisted invoice")
        self.assertEqual(first["name"], second["name"])
        # v16 make_invoice answers {"name", "status"}; the retry gives the same answer.
        self.assertEqual(second, {"name": order.name, "status": "Submitted"})
        self.assertEqual(frappe.db.get_value("POS Invoice", order.name, "docstatus"), 1)
        self.assertEqual(frappe.db.count("POS Invoice", {"pos_profile": self.pos.profile.name}), 1)

    def test_database_unique_index_rejects_another_new_order_with_same_id(self):
        order = self.send()
        field = frappe.get_meta("POS Invoice").get_field("ury_client_order_id")
        self.assertIsNotNone(field, "URY must install the unique native client-order field")
        self.assertTrue(field.unique)
        self.assertTrue(field.no_copy)
        self.assertTrue(field.read_only)
        self.assertTrue(field.hidden)
        duplicate = frappe.copy_doc(frappe.get_doc("POS Invoice", order.name))
        duplicate.ury_client_order_id = self.client_order_id
        with self.assertRaises(frappe.UniqueValidationError):
            duplicate.insert()

    def test_invalid_client_order_uuid_is_refused_before_creating_any_invoice(self):
        with self.assertRaisesRegex(frappe.ValidationError, "URY_CLIENT_ORDER_ID_INVALID"):
            send_order(self.pos, client_order_id="not-a-uuid", round_id="1")
        self.assertEqual(frappe.db.count("POS Invoice", {"pos_profile": self.pos.profile.name}), 0)

    def test_empty_round_is_refused_instead_of_silently_dropping_later_rounds(self):
        with self.assertRaisesRegex(frappe.ValidationError, "URY_ROUND_ID_EMPTY"):
            send_order(self.pos, client_order_id=self.client_order_id, round_id="")
        self.assertEqual(frappe.db.count("POS Invoice", {"pos_profile": self.pos.profile.name}), 0)

    def test_sync_cannot_rebind_an_existing_client_order_id(self):
        order = self.send()
        with self.assertRaisesRegex(frappe.ValidationError, "URY_CLIENT_ORDER_ID_REBIND"):
            send_order(
                self.pos, client_order_id=str(uuid4()), round_id="2", invoice=order.name,
                last_invoice=order.name, last_modified_time=str(order.modified),
            )
        self.assertEqual(frappe.db.get_value("POS Invoice", order.name, "ury_client_order_id"), self.client_order_id)

    def test_settle_cannot_rebind_an_existing_client_order_id(self):
        order = self.send()
        with self.assertRaisesRegex(frappe.ValidationError, "URY_CLIENT_ORDER_ID_REBIND"):
            settle_order(self.pos, order.name, client_order_id=str(uuid4()), round_id="2")
        saved = frappe.get_doc("POS Invoice", order.name)
        self.assertEqual(saved.ury_client_order_id, self.client_order_id)
        self.assertEqual(saved.docstatus, 0)

    def test_client_id_cannot_target_a_different_explicit_invoice(self):
        first = self.send()
        second = send_order(self.pos, client_order_id=str(uuid4()), round_id="1")
        with self.assertRaisesRegex(frappe.ValidationError, "URY_CLIENT_ORDER_ID_MISMATCH"):
            send_order(self.pos, client_order_id=self.client_order_id, invoice=second.name,
                       last_invoice=second.name, last_modified_time=str(second.modified), round_id="2")
        self.assertEqual(frappe.db.get_value("POS Invoice", first.name, "ury_last_round_id"), "1")

    def test_settle_client_id_cannot_target_a_different_explicit_invoice(self):
        first = self.send()
        second = send_order(self.pos, client_order_id=str(uuid4()), round_id="1")
        with self.assertRaisesRegex(frappe.ValidationError, "URY_CLIENT_ORDER_ID_MISMATCH"):
            settle_order(self.pos, second.name, client_order_id=self.client_order_id, round_id="2")
        self.assertEqual(frappe.db.get_value("POS Invoice", first.name, "docstatus"), 0)
        self.assertEqual(frappe.db.get_value("POS Invoice", second.name, "docstatus"), 0)

    def test_client_id_cannot_target_a_different_table(self):
        frappe.set_user("Administrator")
        first_table = frappe.get_doc({
            "doctype": "URY Table", "restaurant": self.pos.restaurant.name,
            "restaurant_room": self.pos.room.name, "branch": self.pos.branch.name,
        }).insert()
        second_table = frappe.get_doc({
            "doctype": "URY Table", "restaurant": self.pos.restaurant.name,
            "restaurant_room": self.pos.room.name, "branch": self.pos.branch.name,
        }).insert()
        frappe.set_user(self.pos.user.name)
        self.send(table=first_table.name, order_type="Dine In")
        with self.assertRaisesRegex(frappe.ValidationError, "URY_CLIENT_ORDER_ID_MISMATCH"):
            send_order(self.pos, client_order_id=self.client_order_id, table=second_table.name,
                       order_type="Dine In", round_id="2")

    def test_retry_keeps_existing_active_branch_permission_check(self):
        order = self.send()
        make_offline_pos()  # Another real cashier, assigned to another branch.
        with self.assertRaises(frappe.PermissionError):
            self.send(invoice=order.name, last_invoice=order.name,
                      last_modified_time=str(order.modified))

    def test_next_round_updates_existing_order_not_a_new_invoice(self):
        order = self.send()
        updated = send_order(
            self.pos, client_order_id=self.client_order_id, round_id="2",
            invoice=order.name, last_invoice=order.name, last_modified_time=str(order.modified),
            items=[{"item": self.pos.item.name, "item_name": self.pos.item.item_name, "qty": 2}],
        )
        retry = send_order(
            self.pos, client_order_id=self.client_order_id, round_id="2",
            invoice=order.name, last_invoice=order.name, last_modified_time=str(order.modified),
            items=[{"item": self.pos.item.name, "item_name": self.pos.item.item_name, "qty": 2}],
        )
        self.assertEqual(updated["name"], order["name"])
        self.assertEqual(retry.get("name"), order["name"], "A retry must return the saved round despite its stale timestamp")
        self.assertEqual(frappe.db.get_value("POS Invoice", order["name"], "ury_last_round_id"), "2")
        self.assertEqual(frappe.db.count("URY KOT", {"invoice": order["name"]}), 2)

    def test_retry_of_an_earlier_append_round_returns_saved_order_without_reapplying(self):
        order = self.send()
        for round_id in ("2", "3"):
            send_order(self.pos, client_order_id=self.client_order_id, round_id=round_id, append=1,
                       invoice=order.name, last_invoice=order.name, last_modified_time=str(order.modified))
        late = send_order(self.pos, client_order_id=self.client_order_id, round_id="2", append=1,
                          invoice=order.name, last_invoice=order.name, last_modified_time=str(order.modified))
        self.assertEqual(late.get("name"), order.name)
        self.assertEqual([row.qty for row in frappe.get_doc("POS Invoice", order.name).items], [1, 1, 1])
        self.assertEqual(frappe.db.count("URY KOT", {"invoice": order.name}), 3)
        self.assertEqual(frappe.db.get_value("POS Invoice", order.name, "ury_last_round_id"), "3")

    def test_retry_of_the_first_round_after_later_rounds_returns_saved_order(self):
        order = self.send()
        send_order(self.pos, client_order_id=self.client_order_id, round_id="2", append=1,
                   invoice=order.name, last_invoice=order.name, last_modified_time=str(order.modified))
        late = self.send()
        self.assertEqual(late.get("name"), order.name)
        self.assertEqual([row.qty for row in frappe.get_doc("POS Invoice", order.name).items], [1, 1])
        self.assertEqual(frappe.db.count("URY KOT", {"invoice": order.name}), 2)

    def test_late_retry_of_an_order_round_after_settlement_returns_saved_order(self):
        order = self.send()
        settle_order(self.pos, order.name, client_order_id=self.client_order_id, round_id="2")
        late = self.send()
        self.assertEqual(late.get("name"), order.name)
        self.assertEqual(frappe.db.get_value("POS Invoice", order.name, "docstatus"), 1)
        self.assertEqual(frappe.db.count("URY KOT", {"invoice": order.name}), 1)

    def test_settle_retry_with_client_order_id_alone_returns_submitted_invoice(self):
        order = self.send()
        settle_order(self.pos, order.name, client_order_id=self.client_order_id, round_id="2")
        retry = settle_order(self.pos, order.name, client_order_id=self.client_order_id)
        self.assertEqual(retry, {"name": order.name, "status": "Submitted"})
        self.assertEqual(frappe.db.count("POS Invoice", {"pos_profile": self.pos.profile.name}), 1)

    def test_same_round_with_different_items_is_refused_with_stable_id(self):
        order = self.send()
        with self.assertRaisesRegex(frappe.ValidationError, "URY_ROUND_PAYLOAD_MISMATCH"):
            self.send(items=[{"item": self.pos.item.name, "item_name": self.pos.item.item_name, "qty": 5}])
        self.assertEqual([row.qty for row in frappe.get_doc("POS Invoice", order.name).items], [1])
        self.assertEqual(frappe.db.count("URY KOT", {"invoice": order.name}), 1)

    def test_same_round_retry_ignores_client_rate_and_line_order_noise(self):
        order = self.send()
        retry = self.send(items=[{"item": self.pos.item.name, "item_name": "renamed", "qty": "1", "rate": 999}])
        self.assertEqual(retry.get("name"), order.name)

    def test_concurrent_first_send_collision_is_refused_with_stable_id(self):
        from ury.ury.doctype.ury_order import ury_order

        real = ury_order._client_order_invoice
        calls = []

        def miss_once(*args, **kwargs):
            # The racing worker's lookup ran before the winner committed.
            calls.append(1)
            return None if len(calls) == 1 else real(*args, **kwargs)

        self.send()
        with patch.object(ury_order, "_client_order_invoice", miss_once), self.assertRaisesRegex(
            frappe.ValidationError, "URY_CLIENT_ORDER_ID_IN_USE"
        ):
            self.send()
        self.assertEqual(frappe.db.count("POS Invoice", {"pos_profile": self.pos.profile.name}), 1)

    def test_settled_client_order_cannot_take_a_new_round(self):
        order = self.send()
        settle_order(self.pos, order.name, client_order_id=self.client_order_id, round_id="2")
        with self.assertRaisesRegex(frappe.ValidationError, "URY_ORDER_NOT_OPEN"):
            send_order(self.pos, client_order_id=self.client_order_id, round_id="3")
        self.assertEqual(frappe.db.count("URY KOT", {"invoice": order.name}), 1)

    def test_refusals_are_validation_errors_not_authorization_denials(self):
        for kwargs in ({"client_order_id": "not-a-uuid", "round_id": "1"},
                       {"client_order_id": self.client_order_id, "round_id": " "}):
            with self.subTest(kwargs=kwargs):
                try:
                    send_order(self.pos, **kwargs)
                except frappe.PermissionError:
                    self.fail("A malformed id is a validation error, not an authorization denial")
                except frappe.ValidationError:
                    pass
                else:
                    self.fail("A malformed id must be refused")

    def test_split_group_cashier_settles_the_original_with_its_own_client_id(self):
        from ury.ury.doctype.ury_order.ury_order import split_bill
        from ury.ury_pos.api import get_split_group

        dish = {"item": self.pos.item.name, "item_name": self.pos.item.item_name, "qty": 2}
        original = self.send(items=[dish])
        child = split_bill(original.name, [{"name": original["items"][0].name, "qty": 1}])["new_invoice"]
        checks = {row.name: row for row in get_split_group(child)["invoices"]}
        with self.assertRaisesRegex(frappe.ValidationError, "URY_CLIENT_ORDER_ID_REBIND"):
            settle_order(self.pos, original.name, client_order_id=str(uuid4()))
        self.assertEqual(checks[original.name].get("ury_client_order_id"), self.client_order_id)
        self.assertFalse(checks[child].get("ury_client_order_id"))
        result = settle_order(self.pos, original.name, client_order_id=checks[original.name].ury_client_order_id)
        self.assertEqual(result, {"name": original.name, "status": "Submitted"})
        paid = frappe.get_doc("POS Invoice", original.name)
        self.assertEqual((paid.docstatus, paid.grand_total, paid.outstanding_amount), (1, 100, 0))
        self.assertEqual(frappe.db.get_value("POS Invoice", child, "docstatus"), 0)


class TestResentTakeAway(IntegrationTestCase):
    """The till repeats an unanswered Take Away under its order key, also without offline capture."""

    def setUp(self):
        super().setUp()
        self.pos = make_offline_pos()
        frappe.db.set_value("POS Profile", self.pos.profile.name, "ury_offline_capture", 0)
        self.key = str(uuid4())

    def tearDown(self):
        frappe.set_user("Administrator")
        super().tearDown()

    def line(self, key, qty=1):
        return {"item": self.pos.item.name, "item_name": self.pos.item.item_name, "qty": qty, "reservation_line_key": key}

    def send(self, *lines, key=None, round_id="round-1", **kwargs):
        return send_order(self.pos, items=list(lines) or [self.line("tea")], order_type="Take Away",
                          client_order_id=key or self.key, round_id=round_id, **kwargs)

    def bills(self):
        return frappe.get_all("POS Invoice", filters={"pos_profile": self.pos.profile.name},
                              fields=["name", "docstatus", "grand_total"], order_by="creation")

    def tickets(self):
        names = frappe.get_all("URY KOT", filters={"pos_profile": self.pos.profile.name, "docstatus": 1},
                               order_by="creation", pluck="name")
        return [[flt(row.quantity) for row in frappe.get_doc("URY KOT", name).kot_items] for name in names]

    def assert_unchanged(self, order, docstatus):
        self.assertEqual([(row.name, row.docstatus, row.grand_total) for row in self.bills()], [(order.name, docstatus, 100)])
        self.assertEqual([row.qty for row in frappe.get_doc("POS Invoice", order.name).items], [1])

    def test_the_same_order_sent_twice_returns_the_first_bill(self):
        first, second = self.send(), self.send()
        self.assertEqual(second.name, first.name)
        self.assertEqual((len(self.bills()), self.tickets()), (1, [[1]]))

    def test_an_item_added_after_a_lost_answer_goes_on_the_same_bill(self):
        first = self.send()
        second = self.send(self.line("tea"), self.line("more-tea", 2), round_id="round-2")
        self.assertEqual(second.name, first.name)
        self.assertEqual([(row.name, row.grand_total) for row in self.bills()], [(first.name, 300)])
        self.assertEqual(self.tickets(), [[1], [2]], "the kitchen gets only the added items")

    def test_a_waiter_without_billing_rights_can_add_an_item_after_a_lost_answer(self):
        frappe.db.set_value("Role Permitted", {"parent": self.pos.profile.name}, "role", "System Manager")
        first = self.send()
        second = self.send(self.line("tea"), self.line("more-tea", 2), round_id="round-2")
        self.assertEqual(second.get("name"), first.name, second)
        self.assertEqual([(row.name, row.grand_total) for row in self.bills()], [(first.name, 300)])

    def manager(self, change, action="void_sent_item"):
        """The same check, changed by a manager from Orders while the cashier still has the unanswered cart."""
        frappe.set_user("Administrator")
        self.pos.user.add_roles("URY Manager")
        reason = frappe.get_doc({"doctype": "POS Reason", "code": f"SPILT-{frappe.generate_hash(length=6)}",
                                 "description": "Spilt", "applies_to": action}).insert()
        frappe.set_user(self.pos.user.name)
        change(reason.name)
        frappe.set_user("Administrator")
        self.pos.user.remove_roles("URY Manager")
        frappe.set_user(self.pos.user.name)

    def refusal(self, *lines, **kwargs):
        try:
            self.send(*lines, **kwargs)
        except (frappe.ValidationError, frappe.PermissionError) as error:
            return str(error)
        return ""

    def saved_lines(self, order):
        return [(row.reservation_line_key, row.qty, row.rate) for row in frappe.get_doc("POS Invoice", order.name).items]

    def test_an_item_a_manager_voided_does_not_come_back_with_a_changed_order(self):
        first = self.send(self.line("tea"), self.line("cake"))
        self.manager(lambda reason: send_order(
            self.pos, items=[self.line("tea")], order_type="Take Away", invoice=first.name, last_invoice=first.name,
            last_modified_time=str(first.modified), void_reason=reason))
        self.assertEqual(self.saved_lines(first), [("tea", 1, 100)])
        refusal = self.refusal(self.line("tea"), self.line("cake"), self.line("more-tea"), round_id="round-2")
        self.assertEqual(self.saved_lines(first), [("tea", 1, 100)], "the voided item came back without approval")
        self.assertIn("URY_ORDER_CHANGED", refusal)
        # The same order again changes nothing, so it still just gets the bill as it is now.
        self.assertEqual(self.send(self.line("tea"), self.line("cake")).name, first.name)
        self.assertEqual(self.saved_lines(first), [("tea", 1, 100)])

    def test_a_price_a_manager_set_is_not_undone_by_a_changed_order(self):
        from ury.ury_pos.pricing_actions import override_line_price

        first = self.send()
        row = first["items"][0].name
        frappe.db.set_value("POS Profile", self.pos.profile.name, "allow_rate_change", 1)
        self.manager(lambda reason: override_line_price(first.name, self.pos.profile.name, row, 60, reason), "price_override")
        refusal = self.refusal(self.line("tea"), self.line("more-tea"), round_id="round-2")
        self.assertEqual(self.saved_lines(first), [("tea", 1, 60)], "the manager's price was undone")
        self.assertIn("URY_ORDER_CHANGED", refusal)

    def discount(self, order, **kwargs):
        """The same check gets a discount. The company lets its staff give up to 20% without a manager."""
        from ury.ury.doctype.ury_order.ury_order import apply_check_discount
        from ury.ury_pos import discount

        frappe.db.set_value("POS Profile", self.pos.profile.name, "allow_discount_change", 1)
        limit = {"base_limit": 20.0, "role_limits": {}, "approver_role": None, "has_approval_limit": True}
        self.enterContext(patch.object(discount, "company_discount_policy", return_value=limit))
        apply_check_discount(order.name, self.pos.profile.name, discount_reason="Complaint", **kwargs)

    def assert_change_is_kept(self, order, *fields):
        """A changed cart that does not know about the change is refused, and the bill stays as it is."""
        def read():
            bill = frappe.db.get_value("POS Invoice", order.name, ["grand_total", *fields])
            lines = frappe.get_all("POS Invoice Item", {"parent": order.name}, ["discount_percentage", "comment"], order_by="idx")
            return self.saved_lines(order), bill, lines

        before = read()
        refusal = self.refusal(self.line("tea"), self.line("more-tea"), round_id="round-2")
        self.assertEqual(read(), before, "the changed order undid what somebody else did on the bill")
        self.assertIn("URY_ORDER_CHANGED", refusal)

    def test_a_line_discount_is_not_undone_by_a_changed_order(self):
        first = self.send()
        self.discount(first, line_discounts=[{"row": first["items"][0].name, "percent": 10}])
        self.assertEqual(self.saved_lines(first), [("tea", 1, 90)])
        # Sent by somebody who may take a discount away.
        self.manager(lambda _reason: self.assert_change_is_kept(first))

    def test_a_discount_on_the_whole_bill_is_not_spread_over_added_items(self):
        first = self.send()
        self.discount(first, discount_percent=10)
        self.assertEqual(frappe.db.get_value("POS Invoice", first.name, "grand_total"), 90)
        self.assert_change_is_kept(first, "additional_discount_percentage", "discount_amount")

    def test_a_note_somebody_wrote_on_a_line_is_not_lost_with_a_changed_order(self):
        first = self.send()
        noted = {**self.line("tea"), "name": first["items"][0].name, "comment": "no nuts"}
        self.manager(lambda reason: send_order(
            self.pos, items=[noted], order_type="Take Away", invoice=first.name, last_invoice=first.name,
            last_modified_time=str(first.modified), void_reason=reason))
        self.assertEqual(frappe.db.get_value("POS Invoice Item", {"parent": first.name}, "comment"), "no nuts")
        self.assert_change_is_kept(first)

    def test_an_order_may_change_more_than_once_before_an_answer_arrives(self):
        first = self.send()
        self.send(self.line("tea"), self.line("cake"), round_id="round-2")
        self.send(self.line("tea"), self.line("cake"), self.line("more-tea", 2), round_id="round-3")
        self.assertEqual(self.saved_lines(first), [("tea", 1, 100), ("cake", 1, 100), ("more-tea", 2, 100)])
        self.assertEqual((len(self.bills()), self.tickets()), (1, [[1], [1], [2]]))

    def test_a_new_order_key_does_not_hold_up_another_till(self):
        """A locking read of a missing key would also lock the place where the next till's key goes."""
        from ury.ury.doctype.ury_order.ury_order import _client_order_invoice

        near = str(uuid4())[:-1]
        with self.primary_connection():
            self.assertIsNone(_client_order_invoice(near + "0"))
        with self.secondary_connection():
            frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 1")
            try:
                frappe.db.sql("INSERT INTO `tabPOS Invoice` (name, ury_client_order_id) VALUES (%s, %s)", (near, near + "1"))
            except frappe.QueryTimeoutError:
                self.fail("the next till has to wait for a key that does not exist")
            finally:
                frappe.db.rollback()

    def test_two_guests_with_the_same_order_get_two_bills(self):
        first, second = self.send(), self.send(key=str(uuid4()), round_id="round-9")
        self.assertNotEqual(second.name, first.name)
        self.assertEqual((len(self.bills()), self.tickets()), (2, [[1], [1]]))

    def test_a_paid_bill_is_neither_repeated_nor_changed(self):
        order = self.send()
        settle_order(self.pos, order.name)
        again = self.send()
        self.assertEqual((again.name, again.docstatus), (order.name, 1))
        with self.assertRaisesRegex(frappe.ValidationError, "URY_ORDER_NOT_OPEN"):
            self.send(self.line("tea"), self.line("more-tea"), round_id="round-2")
        self.assert_unchanged(order, 1)

    def test_a_cancelled_bill_is_neither_repeated_nor_changed(self):
        from ury.ury.doctype.ury_order.ury_order import cancel_order

        order = self.send()
        frappe.set_user("Administrator")
        reason = frappe.get_doc({"doctype": "POS Reason", "code": f"LEFT-{frappe.generate_hash(length=6)}",
                                 "description": "Guest left", "applies_to": "cancel_check"}).insert()
        self.pos.user.add_roles("URY Manager")
        frappe.set_user(self.pos.user.name)
        cancel_order(order.name, reason.name)
        again = self.send()
        self.assertEqual((again.name, again.docstatus), (order.name, 2))
        with self.assertRaisesRegex(frappe.ValidationError, "URY_ORDER_NOT_OPEN"):
            self.send(self.line("tea"), self.line("more-tea"), round_id="round-2")
        self.assert_unchanged(order, 2)


class TestOfflineRefusalVocabulary(IntegrationTestCase):
    def test_offline_refusal_ids_are_a_closed_append_only_set(self):
        from ury.ury.doctype.ury_order import ury_order

        self.assertEqual(
            tuple(getattr(ury_order, "OFFLINE_REFUSAL_IDS", ())),
            (
                "URY_CLIENT_ORDER_ID_INVALID",
                "URY_ROUND_ID_EMPTY",
                "URY_CLIENT_ORDER_ID_REBIND",
                "URY_CLIENT_ORDER_ID_MISMATCH",
                "URY_ORDER_NOT_OPEN",
                "URY_OFFLINE_OUTSIDE_SHIFT",
                "URY_OFFLINE_TOTAL_MISMATCH",
                "URY_OFFLINE_APPEND_QTY",
                "URY_OFFLINE_CAPTURE_DISABLED",
                "URY_ROUND_PAYLOAD_MISMATCH",
                "URY_CLIENT_ORDER_ID_IN_USE",
                "URY_ORDER_CHANGED",
            ),
        )
