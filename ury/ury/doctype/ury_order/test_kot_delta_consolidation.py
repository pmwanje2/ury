# Copyright (c) 2026, Tridz Technologies Pvt. Ltd. and contributors
# See license.txt

"""Round-aware item consolidation keeps the kitchen per-round and per-delta.

The POS now grows a matching sent line in place (same `name` and
`reservation_line_key`) instead of appending a duplicate row. These
site-less contracts pin the server behaviour that makes that safe: a
consolidated line fires only its +delta, a later reduction cancels the
newest round first, and a failover kitchen still receives only the extra
units on a line of its own.
"""

import unittest
from unittest.mock import patch

import frappe

from ury.ury.api import ury_kot_generate as kot
from ury.ury.doctype.ury_order import ury_order as order

KOT = "ury.ury.api.ury_kot_generate"


def line(qty, key="K1", item="WJ", comment=""):
	return {
		"item_code": item,
		"item_name": "Watermelon juice" if item == "WJ" else item,
		"qty": qty,
		"comment": comment,
		"reservation_line_key": key,
	}


def send(current, previous):
	"""Run the sync_order kitchen diff and return (fired, cancelled) rows.

	Site-less: `flt(value, precision)` reads the rounding method from System
	Settings, so pin it to Frappe's documented default instead of a database.
	"""
	with (
		patch.object(kot.frappe, "get_system_settings", return_value=None),
		patch(f"{KOT}.frappe.get_doc") as get_doc,
		patch(f"{KOT}.frappe.has_permission", return_value=True),
		patch(f"{KOT}.frappe.get_precision", return_value=3),
		patch(f"{KOT}.process_items_for_kot", return_value=["KOT-NEW"]) as fire,
		patch(f"{KOT}.process_items_for_cancel_kot", return_value=["KOT-CNCL"]) as cancel,
		patch("ury.ury.api.ury_waiter_print.print_combined_waiter_order_slip"),
	):
		get_doc.return_value.custom_kot_naming_series = "KOT-"
		kot._execute_kot("THI00285", "Walk-in", "Table 4", current, previous, "")
	fired = fire.call_args[0][3] if fire.called else []
	cancelled = cancel.call_args[0][3] if cancel.called else []
	return fired, cancelled


def summary(rows):
	return [(row["item_code"], row["raw_line_key"], row["comments"] or "", row["qty"]) for row in rows]


class TestConsolidatedLineFiresOnlyTheDelta(unittest.TestCase):
	def test_round_one_fires_the_whole_line(self):
		fired, cancelled = send([line(2)], [])
		self.assertEqual(summary(fired), [("WJ", "K1", "", 2)])
		self.assertEqual(cancelled, [])

	def test_round_two_on_the_same_line_fires_only_plus_one(self):
		fired, cancelled = send([line(3)], [line(2)])
		self.assertEqual(summary(fired), [("WJ", "K1", "", 1)])
		self.assertEqual(cancelled, [])

	def test_a_kitchen_note_line_fires_alongside_without_refiring_the_sent_units(self):
		fired, cancelled = send([line(3), line(1, key="K2", comment="No ice")], [line(2)])
		self.assertEqual(summary(fired), [("WJ", "K1", "", 1), ("WJ", "K2", "No ice", 1)])
		self.assertEqual(cancelled, [])

	def test_an_unchanged_consolidated_line_fires_nothing(self):
		self.assertEqual(send([line(3)], [line(3)]), ([], []))

	def test_a_partial_void_after_round_two_cancels_only_one_unit(self):
		fired, cancelled = send([line(2)], [line(3)])
		self.assertEqual(fired, [])
		self.assertEqual(summary(cancelled), [("WJ", "K1", "", -1)])


def ticket(name, send_id, qty):
	return frappe._dict(
		name=name,
		type="Order Modified" if name != "KOT-001" else "New Order",
		production="Bar",
		pos_profile="Tankhill Grill Room POS",
		release_group=send_id,
		kot_items=[
			frappe._dict(
				name=f"{name}-1",
				parent=name,
				item="WJ",
				comments="",
				course=None,
				seat_no=0,
				reservation_line_key="K1",
				parent_line_key=None,
				quantity=qty,
				cancelled_qty=0,
			)
		],
	)


class TestPartialVoidDebitsTheNewestRound(unittest.TestCase):
	def test_minus_one_after_round_two_debits_kot_002_and_leaves_kot_001(self):
		tickets = [ticket("KOT-001", "SEND-1", 2), ticket("KOT-002", "SEND-2", 1)]
		cancel = [
			{
				"item_code": "WJ",
				"reservation_line_key": "K1",
				"comments": "",
				"qty": -1,
				"custom_course": None,
				"custom_seat_no": 0,
			}
		]
		batches = kot._issued_cancel_batches(tickets, cancel, [{"reservation_line_key": "K1", "qty": 3}])
		self.assertEqual(list(batches), [("Bar", "Tankhill Grill Room POS", "KOT-002")])
		[row] = batches[("Bar", "Tankhill Grill Room POS", "KOT-002")]
		self.assertEqual(row["qty"], -1.0)
		self.assertEqual(row["issued_key"], "K1")


class TestFailoverKitchenGetsOnlyTheExtraUnits(unittest.TestCase):
	def allocate(self, receiving_warehouse):
		items = [{"name": "ROW-1", "item": "WJ", "qty": 3, "reservation_line_key": "K1"}]
		priced = [{"item_code": "WJ", "qty": 3, "warehouse": receiving_warehouse, "reservation_line_key": "K1"}]
		saved = [frappe._dict(item_code="WJ", qty=2, warehouse="Main Bar - THI", ury_held=0)]
		with patch.object(order.frappe, "generate_hash", return_value="K1-FAILOVER"):
			order._allocate_issued_quantities(items, priced, saved, "Stores - THI")
		return items, priced

	def test_same_kitchen_keeps_one_consolidated_row(self):
		items, priced = self.allocate("Main Bar - THI")
		self.assertEqual([(row["reservation_line_key"], row["qty"]) for row in items], [("K1", 3)])
		self.assertEqual([(row["warehouse"], row["qty"]) for row in priced], [("Main Bar - THI", 3)])

	def test_failover_kitchen_splits_only_the_plus_one(self):
		items, priced = self.allocate("Failover Bar - THI")
		self.assertEqual(
			[(row.get("name"), row["reservation_line_key"], row["qty"]) for row in items],
			[("ROW-1", "K1", 2), (None, "K1-FAILOVER", 1.0)],
		)
		self.assertEqual(
			[(row["warehouse"], row["reservation_line_key"], row["qty"]) for row in priced],
			[("Main Bar - THI", "K1", 2), ("Failover Bar - THI", "K1-FAILOVER", 1.0)],
		)


if __name__ == "__main__":
	unittest.main()
