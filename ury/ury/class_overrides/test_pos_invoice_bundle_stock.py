"""POS stock promises: bundles reserve their ingredients, shortages show when the order is
taken, and a guest who has been served can always pay.

Site-less: the till below keeps bins, bundles and checks in memory and answers with the same
stock helpers ERPNext v16 uses, in both shapes v16 has shipped (batched, and one item at a time).
"""

import ast
import copy
import importlib
import json
import re
import sys
import unittest
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

POS_INVOICE = "erpnext.accounts.doctype.pos_invoice.pos_invoice"
BRANCH = "Test Branch"
KITCHEN, BAR = "Kitchen - T", "Bar - T"


class Row(dict):
	__getattr__ = dict.get

	def __setattr__(self, key, value):
		self[key] = value


class DocStatus(int):
	def is_draft(self):
		return self == 0


class StockRefused(Exception):
	pass


def flt(value, precision=None):
	number = float(value or 0)
	return round(number, precision) if precision is not None else number


def cint(value):
	return int(float(value or 0))


def module(name, **attrs):
	result = ModuleType(name)
	result.__dict__.update(attrs)
	return result


class Till:
	"""One outlet: its bins, recipes, item setup, and the checks opened on it."""

	def __init__(self, batched):
		self.batched = batched
		self.profile = Row(name="Till", branch=BRANCH, update_stock=1, validate_stock_on_save=1)
		self.items = {}
		self.bins = {}
		self.bundles = {}
		self.configurations = {}
		self.departments = {}
		self.tickets = set()
		self.submitted = []
		self.picked = []
		self.flags = SimpleNamespace()

	def item(self, code, allow_negative_stock=0, department=None, **configuration):
		self.items[code] = Row(name=code, item_name=code, stock_uom="Nos", is_stock_item=1,
			allow_negative_stock=allow_negative_stock)
		if configuration:
			self.configurations[code] = Row(
				{"availability_mode": "Plan Available", "production_policy": "Pre-Produced", **configuration},
				item=code, branch=BRANCH, active=1)
		if department:
			self.departments[code] = department

	def bundle(self, code, *components):
		self.items[code] = Row(name=code, item_name=code, stock_uom="Nos", is_stock_item=0, allow_negative_stock=0)
		self.bundles[code] = [Row(item_code=item, qty=qty, uom="Nos", parent=code) for item, qty in components]

	# -- the ERPNext v16 stock helpers -----------------------------------------

	def reserved(self, item_code, warehouse):
		"""get_pos_reserved_qty: sold on submitted checks that no closing has consolidated yet."""
		return sum(
			sum(flt(d.stock_qty) for d in check["items"] if (d.item_code, d.warehouse) == (item_code, warehouse))
			+ sum(flt(d.qty) for d in check["packed_items"] if (d.item_code, d.warehouse) == (item_code, warehouse))
			for check in self.submitted
		)

	def available(self, key):
		return flt(self.bins.get(key)) - self.reserved(*key)

	def close(self):
		"""ERPNext copies the sold lines onto a Sales Invoice, and its Packed Items issue the stock."""
		copied = {field["fieldname"] for field in self.line_fields["POS Invoice Item"]} & {
			field["fieldname"] for field in self.line_fields["Sales Invoice Item"] if not field.get("no_copy")}
		for check in self.submitted:
			sale = self.native_class("SALE-1", is_pos=1, update_stock=1, items=[
				Row({key: value for key, value in d.items() if key in copied or not key.startswith("custom_")})
				for d in check["items"]])
			sale.update_packing_list()
			self.sales_invoice_hooks.validate(sale, "validate")
			for d in sale.packed_items:
				self.bins[d.item_code, d.warehouse] = flt(self.bins.get((d.item_code, d.warehouse))) - d.qty
		self.submitted.clear()

	def get_active_bundle_items(self, item_codes):
		rows = defaultdict(list)
		rows.update({code: self.bundles[code] for code in item_codes if code in self.bundles})
		return rows

	def get_required_stock_qty(self, rows, bundle_items):
		required = defaultdict(float)
		for row in rows:
			for component in bundle_items.get(row.item_code) or [Row(item_code=row.item_code, qty=1)]:
				required[(component.item_code, row.warehouse)] += flt(component.qty) * flt(row.stock_qty)
		return required

	def get_product_bundle_stock_availability(self, item_code, warehouse, item_qty):
		return [
			{"item_code": d.item_code, "required": d.qty * item_qty, "available": self.available((d.item_code, warehouse))}
			for d in self.bundles[item_code] if self.items[d.item_code].is_stock_item
		], True, bool(self.items[item_code].allow_negative_stock)

	def get_stock_availability(self, item_code, warehouse):
		item = self.items[item_code]
		return self.available((item_code, warehouse)), bool(item.is_stock_item), bool(item.allow_negative_stock)

	# -- the frappe calls the override makes -----------------------------------

	def get_value(self, doctype, filters, fieldname="name", as_dict=False, **kwargs):
		if doctype == "POS Profile":
			return self.profile.get(fieldname)
		if doctype == "Product Bundle":
			code = filters.get("new_item_code") if isinstance(filters, dict) else filters
			return code if code in self.bundles else None
		if doctype == "Item":
			item = self.items.get(filters)
			return item if as_dict else item and item.get(fieldname)
		return None

	def exists(self, doctype, filters=None):
		if doctype == "Product Bundle":
			return self.get_value(doctype, filters)
		if doctype == "URY KOT":
			return "KOT-1" if filters.get("invoice") in self.tickets else None
		if doctype == "URY Item Production Configuration":
			found = self.configurations.get(filters["item"]) or {}
			return "CONFIG-1" if found and all(found.get(k) == v for k, v in filters.items()) else None
		return None

	def get_all(self, doctype, filters=None, fields=None, **kwargs):
		def matches(row):
			return all(
				row.get(field) in wanted[1] if isinstance(wanted, (list, tuple)) else row.get(field) == wanted
				for field, wanted in filters.items() if field != "parenttype"
			)

		rows = {
			"Item": list(self.items.values()),
			"Product Bundle Item": [d for rows in self.bundles.values() for d in rows],
			"URY Item Production Configuration": list(self.configurations.values()),
		}[doctype]
		return [Row(row) for row in rows if matches(row)]

	@contextmanager
	def open(self):
		"""Load the real override against this till."""
		framework = MagicMock()
		framework._ = lambda text, *args: text
		framework._dict = Row
		framework.bold = lambda value: f"<strong>{value}</strong>"
		framework.flags = self.flags
		framework.ValidationError = StockRefused
		framework.get_cached_doc.return_value = Row(allow_negative_stock=0)
		framework.get_doc.side_effect = lambda doctype, name: Row(name=name, items=self.bundles.get(name))
		framework.get_all.side_effect = self.get_all
		framework.get_value = framework.db.get_value = self.get_value
		framework.db.exists = self.exists

		def throw(message, exc=None, **kwargs):
			raise StockRefused(message)

		framework.throw = throw
		framework.utils = module("frappe.utils", cint=cint, flt=flt)
		helpers = {
			"get_stock_availability": self.get_stock_availability,
			"get_product_bundle_stock_availability": self.get_product_bundle_stock_availability,
			"get_bin_qty": lambda item, warehouse: self.bins.get((item, warehouse), 0),
			"get_pos_reserved_qty": self.reserved,
		}
		if self.batched:
			helpers.update(
				get_active_bundle_items=self.get_active_bundle_items,
				get_required_stock_qty=self.get_required_stock_qty,
				get_available_stock_qty=lambda required: ({key: self.available(key) for key in required}, set()),
				get_stock_item_details=lambda codes: {code: self.items[code] for code in codes},
				is_stock_check_needed=lambda item, held: bool(
					item and item.is_stock_item and (held or not item.allow_negative_stock)),
			)
		self.native_class = native_pos_invoice(self)
		parents = [POS_INVOICE.rsplit(".", n)[0] for n in range(1, POS_INVOICE.count(".") + 1)]
		modules = {
			"frappe": framework,
			"frappe.utils": framework.utils,
			**{name: module(name) for name in parents},
			POS_INVOICE: module(POS_INVOICE, POSInvoice=self.native_class, **helpers),
			"frappe.custom.doctype.custom_field.custom_field": module("custom_field", create_custom_fields=None),
			"ury.ury.api.ury_order_reservation_service": module(
				"ury.ury.api.ury_order_reservation_service",
				resolve_production_context=lambda item, branch, company: self.departments.get(item),
				_warehouse_for_context=lambda context: context,
			),
		}
		mine = ("ury.ury.class_overrides.pos_invoice", "ury.ury.api.ury_bundle_resolver",
			"ury.ury.api.ury_production_validation", "ury.ury_pos.void_return_reopen", "ury.ury_pos.business_date",
			"ury.ury.hooks.ury_sales_invoice", "ury.ury_pos.modifier_combo_fields")
		with patch.dict(sys.modules, modules):
			for name in mine:
				sys.modules.pop(name, None)
			self.check_class = importlib.import_module(mine[0]).CustomPOSInvoice
			self.apply_choices = importlib.import_module(mine[1]).apply_bundle_overrides_to_packed_items
			self.sales_invoice_hooks = importlib.import_module(mine[5])
			self.line_fields = importlib.import_module(mine[6]).get_modifier_combo_custom_fields()
			yield self


def native_pos_invoice(till):
	class POSInvoice:
		"""The parts of the native document this change relies on, in the order it runs them."""

		def __init__(self, name="CHECK-1", **values):
			self.__dict__.update(
				name=name, pos_profile="Till", branch=BRANCH, company="Test Company", is_return=0,
				update_stock=0, docstatus=DocStatus(0), items=[], packed_items=[], flags=SimpleNamespace())
			self.__dict__.update(values)
			self._saved = None

		def get(self, key, default=None):
			return self.__dict__.get(key, default)

		def is_new(self):
			return self._saved is None

		def get_doc_before_save(self):
			return self._before

		def set_pos_fields(self, for_validate=False):
			if not for_validate:
				self.update_stock = till.profile.update_stock
			return till.profile

		def update_packing_list(self):
			self.packed_items = [
				Row(parent_item=d.item_code, parent_detail_docname=d.name, item_code=c.item_code,
					qty=c.qty * d.stock_qty, warehouse=d.warehouse)
				for d in self.items for c in till.bundles.get(d.item_code, ())
			] if cint(self.update_stock) else []

		def save(self):
			self._before = self._saved
			self.set_pos_fields(for_validate=True)
			self.validate_stock_availablility()
			self.update_packing_list()
			till.apply_choices(self)
			self._saved = Row(name=self.name, items=copy.deepcopy(self.items), branch=self.branch)

		def submit(self):
			self.docstatus = DocStatus(1)
			self.save()
			for table_name in ("items", "packed_items"):
				self.make_bundle_using_old_serial_batch_fields(table_name)
			self.make_packed_item_bundles()
			till.submitted.append({"items": self.items, "packed_items": self.packed_items})

		def make_bundle_using_old_serial_batch_fields(self, table_name=None, via_landed_cost_voucher=False):
			till.picked.append(table_name)
			self._pick_batches(self.get(table_name))

		def make_packed_item_bundles(self):
			self._pick_batches(self.packed_items)

		def _pick_batches(self, rows):
			"""16.60 picks batches in both places, and refuses an item that is only partly in stock."""
			for d in rows:
				on_hand = flt(till.bins.get((d.item_code, d.warehouse)))
				if till.items[d.item_code].has_batch_no and 0 < on_hand < d.qty:
					raise StockRefused(f"For the item {d.item_code}, the Available qty {on_hand} is less than "
						f"the Required Qty {d.qty} in the warehouse {d.warehouse}.")

		def add(self, item_code, qty=1, warehouse=BAR, choices=None):
			self.items.append(Row(
				name=f"ROW-{len(self.items) + 1}", idx=len(self.items) + 1, item_code=item_code, qty=qty,
				stock_qty=qty, warehouse=warehouse,
				custom_bundle_overrides_json=json.dumps(choices) if choices else None))
			return self

	if till.batched:
		POSInvoice.validate_item_stock = native_item_message
		POSInvoice.validate_bundle_stock = native_bundle_message
	return POSInvoice


def native_item_message(self, row, required_qty, available_qty):
	key = (row.item_code, row.warehouse)
	if available_qty[key] <= 0:
		raise StockRefused(f"Row #{row.idx}: Item {row.item_code} has no stock in warehouse {row.warehouse}.")
	if available_qty[key] < required_qty[key]:
		raise StockRefused(f"Row #{row.idx}: Item {row.item_code} in warehouse {row.warehouse}: "
			f"Available {available_qty[key]}, Needed {required_qty[key]}.")


def native_bundle_message(self, row, components, required_qty, available_qty, keys_to_check):
	short = [
		f"Packed Item {d.item_code}: Required {required_qty[d.item_code, row.warehouse]}, "
		f"Available {available_qty[d.item_code, row.warehouse]}"
		for d in components
		if (d.item_code, row.warehouse) in keys_to_check
		and available_qty[d.item_code, row.warehouse] < required_qty[d.item_code, row.warehouse]
	]
	if short:
		raise StockRefused(f"Row #{row.idx}: Bundle {row.item_code} in warehouse {row.warehouse} "
			f"has insufficient packed items: {' '.join(short)}")


def order_entry_function(name):
	"""One function of the order module, which needs a whole bench to import."""
	from ury.ury.api import ury_order_reservation_service as reservations

	source = (Path(__file__).parents[1] / "doctype/ury_order/ury_order.py").read_text()
	wanted = [node for node in ast.parse(source).body if getattr(node, "name", None) == name]
	scope = dict(vars(reservations))
	exec(compile(ast.Module(wanted, type_ignores=[]), "ury_order.py", "exec"), scope)
	return scope[name]


def plain(message):
	return re.sub(r"<[^>]+>", " ", str(message))


class BundleStockPromises:
	batched = True

	def setUp(self):
		till = Till(self.batched).open()
		self.till = till.__enter__()
		self.addCleanup(till.__exit__, None, None, None)
		self.till.item("Soda")
		self.till.item("Burger")
		self.till.bundle("Combo", ("Burger", 1), ("Soda", 2))
		self.till.bins = {("Soda", BAR): 4, ("Burger", BAR): 4}

	def check(self, name="CHECK-1", **values):
		return self.till.check_class(name, **values)

	def settle(self, check):
		from ury.ury_pos.guest_check import settling_check

		with settling_check(check):
			check.submit()

	def assertShort(self, save, *details):
		with self.assertRaises(StockRefused) as refused:
			save()
		message = plain(refused.exception)
		for detail in details:
			self.assertRegex(message, detail)
		return message

	# -- 1. bundles reserve their ingredients during the shift ------------------

	def test_every_saved_check_follows_the_profile_stock_setting(self):
		check = self.check().add("Combo")
		check.save()
		self.assertEqual(check.update_stock, 1)
		self.assertEqual({(d.item_code, d.qty, d.warehouse) for d in check.packed_items},
			{("Burger", 1, BAR), ("Soda", 2, BAR)})
		self.till.profile.update_stock = 0
		check.save()
		self.assertEqual((check.update_stock, check.packed_items), (0, []))

	def test_a_return_keeps_the_setting_of_the_original_sale(self):
		self.till.profile.update_stock = 0
		refund = self.check(is_return=1, update_stock=1)
		refund.save()
		self.assertEqual(refund.update_stock, 1)

	def test_sold_bundles_use_up_ingredients_before_the_shift_closes(self):
		first = self.check("CHECK-1").add("Combo", 2)
		first.save()
		self.settle(first)
		self.assertEqual(self.till.reserved("Soda", BAR), 4)
		self.assertShort(self.check("CHECK-2").add("Soda").save, "Soda", BAR, r"Available\s+0", r"Needed\s+1")
		self.assertShort(self.check("CHECK-3").add("Combo").save, "Soda", BAR, r"Required\s+2", r"Available\s+0")

	# -- 2. a shortage shows when the order is taken ----------------------------

	def test_direct_shortage_names_item_store_and_quantity(self):
		self.assertShort(self.check().add("Soda", 5).save, "Soda", BAR, r"Available\s+4", r"Needed\s+5")
		self.till.bins.clear()
		self.assertShort(self.check().add("Soda", 5).save,
			"Soda", r"has no stock in warehouse\s+" + BAR, r"Available\s+0", r"Needed\s+5")

	def test_bundle_shortage_names_ingredient_store_and_quantity(self):
		self.assertShort(self.check().add("Combo", 3).save,
			"Combo", "Soda", BAR, r"Required\s+6", r"Available\s+4")

	def test_direct_and_bundle_lines_share_one_stock(self):
		self.assertShort(self.check().add("Combo", 2).add("Soda").save, "Soda", BAR, r"5", r"Available\s+4")

	def test_stock_in_another_store_does_not_cover_the_bundle(self):
		self.till.departments["Combo"] = BAR
		self.till.bins = {("Soda", KITCHEN): 50, ("Burger", BAR): 4}
		store = order_entry_function("_department_warehouse_for_item")("Combo", BRANCH, "Test Company")
		message = self.assertShort(self.check().add("Combo", warehouse=store).save,
			"Soda", BAR, r"Required\s+2", r"Available\s+0")
		self.assertNotIn(KITCHEN, message)

	def test_a_chosen_ingredient_is_checked_in_the_store_it_is_issued_from(self):
		self.till.item("Juice", department=KITCHEN)
		self.till.bins[("Juice", BAR)] = 50
		choice = [{"slot_item": "Soda", "chosen_item": "Juice", "qty": 2}]
		message = self.assertShort(self.check().add("Combo", choices=choice).save,
			rf"Juice\s+in warehouse\s+{KITCHEN}", r"Required\s+2", r"Available\s+0")
		self.assertNotIn("Soda", message)
		self.till.bins[("Juice", KITCHEN)] = 2
		check = self.check().add("Combo", choices=choice)
		check.save()
		self.assertIn(("Juice", 2, KITCHEN), {(d.item_code, d.qty, d.warehouse) for d in check.packed_items})

	def test_a_swapped_ingredient_is_sold_reserved_and_issued_instead_of_the_default(self):
		self.till.item("Juice", department=KITCHEN)
		self.till.bins = {("Burger", BAR): 4, ("Soda", BAR): 0, ("Juice", KITCHEN): 3}
		choice = [{"slot_item": "Soda", "chosen_item": "Juice", "qty": 2}]
		self.assertShort(self.check("CHECK-DEFAULT").add("Combo").save, "Soda", BAR, r"Required\s+2")
		check = self.check("CHECK-SWAP").add("Combo", choices=choice)
		check.save()
		check.save()
		self.settle(check)
		self.assertEqual(sorted((d.item_code, d.qty, d.warehouse) for d in check.packed_items),
			[("Burger", 1, BAR), ("Juice", 2, KITCHEN)])
		self.assertEqual((self.till.reserved("Juice", KITCHEN), self.till.reserved("Soda", BAR)), (2, 0))
		self.assertShort(self.check("CHECK-NEXT").add("Combo", choices=choice).save,
			rf"Juice\s+in warehouse\s+{KITCHEN}", r"Available\s+1")
		self.till.close()
		self.assertEqual(self.till.bins, {("Burger", BAR): 3, ("Soda", BAR): 0, ("Juice", KITCHEN): 1})

	def test_order_entry_stays_open_when_the_control_is_off(self):
		self.till.profile.validate_stock_on_save = 0
		self.check().add("Soda", 50).save()
		self.till.profile.validate_stock_on_save = 1
		self.till.item("Soda", allow_negative_stock=1)
		self.check().add("Soda", 50).save()
		self.assertEqual(self.till.items["Soda"].allow_negative_stock, 1)

	def test_made_to_order_and_always_available_items_need_no_stock_to_be_ordered(self):
		self.till.bins = {}
		for setup in (
			{"production_policy": "Made-to-Order"},
			{"production_policy": "MAKE_TO_ORDER", "availability_mode": "Stock Available"},
			{"availability_mode": "Always Available"},
		):
			with self.subTest(setup=setup):
				self.till.item("Grill", **setup)
				self.till.bundle("Grill Meal", ("Grill", 1))
				self.check().add("Grill", 3).save()
				self.check().add("Grill Meal", 3).save()

	def test_pre_produced_items_still_need_finished_stock(self):
		self.till.item("Pie", production_policy="Pre-Produced", availability_mode="Plan Available")
		self.assertShort(self.check().add("Pie").save, "Pie", BAR, r"Needed\s+1")

	def test_an_inactive_setup_does_not_lift_the_control(self):
		self.till.item("Grill", production_policy="Made-to-Order")
		self.till.configurations["Grill"].active = 0
		self.assertShort(self.check().add("Grill").save, "Grill", BAR)

	# -- 3. a guest who has been served can always pay --------------------------

	def served(self, *lines):
		check = self.check()
		for line in lines or (("Combo", 2),):
			check.add(*line)
		check.save()
		self.till.tickets.add(check.name)
		self.till.bins = {}
		return check

	def test_served_guest_pays_after_the_stock_ran_out(self):
		for lines in ((("Combo", 2),), (("Soda", 4),), (("Combo", 1), ("Soda", 2))):
			with self.subTest(lines=lines):
				self.till.bins = {("Soda", BAR): 4, ("Burger", BAR): 4}
				self.till.submitted.clear()
				check = self.served(*lines)
				check.save()  # bill print, discount and payment saves
				self.settle(check)
				self.assertEqual(check.docstatus, 1)
				self.assertEqual(self.till.items["Soda"].allow_negative_stock, 0)

	def test_day_one_with_the_control_off_no_sale_or_payment_is_stopped(self):
		self.till.profile.validate_stock_on_save = 0
		for sent in (True, False):
			with self.subTest(sent=sent):
				self.till.bins = {("Soda", BAR): 1, ("Burger", BAR): 1}
				check = self.check(f"CHECK-DAY-ONE-{sent}").add("Combo", 3)
				check.save()
				if sent:
					self.till.tickets.add(check.name)
				check.add("Soda", 5).save()
				self.settle(check.add("Burger", 2))  # the last line arrives with the payment
				self.assertEqual(check.docstatus, 1)
				self.assertEqual({d.item_code: d.qty for d in check.packed_items}, {"Burger": 3, "Soda": 6})
		self.assertEqual({item.allow_negative_stock for item in self.till.items.values()}, {0})

		# The same shortage once the outlet turns the control on.
		before = self.check("CHECK-BEFORE").add("Combo")
		before.save()
		self.till.profile.validate_stock_on_save = 1
		self.assertShort(self.check("CHECK-AFTER").add("Combo").save, "Soda", BAR, r"Required\s+2")
		self.settle(before)
		self.assertEqual(before.docstatus, 1)

	def test_a_short_batch_tracked_ingredient_is_reserved_and_the_guest_still_pays(self):
		self.till.items["Soda"].has_batch_no = 1
		check = self.check().add("Combo", 2)
		check.save()
		self.till.bins[("Soda", BAR)] = 1
		self.settle(check)
		self.assertEqual(self.till.reserved("Soda", BAR), 4)
		# Batches of items sold on their own are still picked by ERPNext.
		self.assertEqual(self.till.picked, ["items"])

	def test_a_refund_leaves_the_batch_of_a_bundle_ingredient_to_the_closing(self):
		self.till.items["Soda"].has_batch_no = 1
		sale = self.check("CHECK-SALE").add("Combo", 2)
		sale.save()
		self.settle(sale)
		refund = self.check("CHECK-REFUND", is_return=1, update_stock=sale.update_stock).add("Combo", -1)
		refund.submit()
		self.assertEqual(self.till.reserved("Soda", BAR), 2)
		self.assertEqual(self.till.picked, ["items", "items"])

	def test_only_the_pos_check_leaves_out_batches_of_bundle_ingredients(self):
		"""Only POS Invoice leaves them out. The Sales Invoice that issues the stock must not."""
		source = (Path(__file__).parents[2] / "ury_pos/split_balances.py").read_text()
		extension = next(node for node in ast.parse(source).body if getattr(node, "name", None) == "ConsolidatedSplitStock")
		overridden = {node.name for node in extension.body if isinstance(node, ast.FunctionDef)}
		picks = {"make_bundle_using_old_serial_batch_fields", "make_packed_item_bundles"}
		self.assertTrue(picks <= set(vars(self.till.check_class)))
		self.assertFalse(picks & overridden)

	def test_served_guest_pays_when_order_time_checks_are_off(self):
		self.till.profile.validate_stock_on_save = 0
		check = self.served(("Combo", 9))
		self.settle(check)
		self.assertEqual(check.docstatus, 1)

	def test_a_sent_check_can_be_submitted_outside_the_till_screen(self):
		check = self.served()
		check.submit()
		self.assertEqual(check.docstatus, 1)

	def test_a_bottle_handed_over_without_a_kitchen_ticket_can_be_paid(self):
		check = self.served(("Soda", 2))
		self.till.tickets.clear()
		self.settle(check)
		self.assertEqual(check.docstatus, 1)

	def test_made_to_order_dish_is_paid_before_and_after_the_kitchen_receives_it(self):
		self.till.item("Grill", production_policy="Made-to-Order")
		for received in (0, 1):
			with self.subTest(received=received):
				self.till.submitted.clear()
				self.till.bins = {("Grill", BAR): received}
				check = self.check(f"CHECK-MTO-{received}").add("Grill")
				check.save()
				self.till.tickets.add(check.name)
				self.settle(check)
				self.assertEqual(check.docstatus, 1)

	def test_adding_a_short_item_to_a_served_check_is_still_refused(self):
		check = self.served(("Soda", 2))
		check.add("Burger")
		message = self.assertShort(check.save, "Burger", BAR, r"Needed\s+1")
		self.assertNotIn("Soda", message)
		check.items.pop()
		check.items[0].update(qty=3, stock_qty=3)
		self.assertShort(check.save, "Soda", BAR, r"Needed\s+3")
		check.items[0].update(qty=1, stock_qty=1)
		check.save()

	def test_the_refusal_points_at_the_new_line_not_at_the_served_one(self):
		check = self.served(("Combo", 1))
		message = self.assertShort(check.add("Soda").save, "Row #2: Item", "Soda", r"Needed\s+3")
		self.assertNotIn("Combo", message)

	def test_a_short_item_added_while_paying_is_refused(self):
		check = self.served(("Soda", 2)).add("Burger")
		self.assertShort(lambda: self.settle(check), "Burger", BAR, r"Needed\s+1")

	def test_an_unsent_check_submitted_directly_keeps_the_stock_control(self):
		check = self.check().add("Soda")
		check.save()
		self.till.bins = {}
		self.assertShort(check.submit, "Row #1: Item", "Soda", "has no stock in warehouse")

	def test_moving_ordered_lines_between_checks_is_not_a_new_order(self):
		self.till.bins = {}
		for flag in ("ury_bill_split", "in_bill_merge_sync", "ury_reopen_adjust_copy"):
			with self.subTest(flag=flag):
				setattr(self.till.flags, flag, True)
				self.check("CHECK-MOVED").add("Combo").save()
				setattr(self.till.flags, flag, False)
				self.assertShort(self.check("CHECK-NEW").add("Combo").save, "Soda")

	def test_an_order_taken_offline_is_recorded_but_later_additions_are_checked(self):
		from ury.ury_pos.business_date import mark_verified_replay

		self.till.bins = {}
		replay = self.check("CHECK-OFFLINE").add("Combo")
		mark_verified_replay(replay, "2026-12-01 20:00:00")
		replay.save()
		# Every later save of such a check still carries the capture flags, without the replay proof.
		del replay._ury_replay_proof
		replay.save()
		self.assertShort(replay.add("Soda").save, "Soda", BAR)


class TestBatchedStockCheck(BundleStockPromises, unittest.TestCase):
	pass


class TestItemByItemStockCheck(BundleStockPromises, unittest.TestCase):
	batched = False


if __name__ == "__main__":
	unittest.main()
