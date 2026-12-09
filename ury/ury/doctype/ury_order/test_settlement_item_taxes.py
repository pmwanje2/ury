"""Settlement must expose v16's staged allocations to Before Validate hooks."""

import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

import frappe
from erpnext.controllers import taxes_and_totals

from ury.ury_pos.item_tax_details import prepare_item_tax_details


class Invoice(frappe._dict):
	def append(self, field, values):
		row = frappe._dict(values)
		row.set_new_name = Mock()
		self[field].append(row)
		return row

	def set(self, field, value):
		self[field] = value

	def set_name_in_children(self):
		for row in self.taxes:
			if not row.name:
				row.name = f"{self.name}-vat"

	def calculate_taxes_and_totals(self):
		self.item_wise_tax_details = []
		self.update_item_wise_tax_details = True
		self._item_wise_tax_details = [
			frappe._dict(item=item, tax=self.taxes[0], amount=amount, rate=18, taxable_amount=net)
			for item, amount, net in zip(self["items"], (5400, 1800), (30000, 10000), strict=True)
		]


class TestSettlementItemTaxes(unittest.TestCase):
	def bill(self, name, new_tax=False, recalculate=False):
		items = [
			frappe._dict(name=f"{name}-{code}", item_code=code, item_tax_rate='{"VAT - THI": 18}')
			for code in ("English Breakfast", "Americano")
		]
		tax = frappe._dict(
			name=None if new_tax else f"{name}-vat", base_tax_amount_after_discount_amount=7200
		)
		doc = Invoice(
			name=name,
			pos_profile="Till",
			company="Hotel",
			docstatus=0,
			items=items,
			taxes=[tax],
			rounded_total=47200,
			grand_total=47200,
			paid_amount=47200,
			payments=[],
			flags=frappe._dict(),
			meta=Mock(),
			set_paid_amount=Mock(),
			set_outstanding_amount=Mock(),
		)

		def save(**kwargs):
			def check_details():
				rows = doc.item_wise_tax_details
				self.assertEqual(
					[(r.tax_row, r.item_row, r.amount) for r in rows],
					[(f"{name}-vat", items[0].name, 5400), (f"{name}-vat", items[1].name, 1800)],
				)
				self.assertEqual(tax.name, rows[0].tax_row)
				self.assertEqual(sum(r.amount for r in rows), tax.base_tax_amount_after_discount_amount)

			check_details()  # SiteOps Before Validate consumes the public child table here.
			if recalculate:
				doc.calculate_taxes_and_totals()
			with patch.object(taxes_and_totals, "bulk_insert") as insert:
				taxes_and_totals.process_item_wise_tax_details(doc)
				self.assertEqual(insert.call_count, int(recalculate))
			check_details()
			self.assertFalse(doc.update_item_wise_tax_details)

		doc.save = Mock(side_effect=save)
		return doc

	def settle(self, doc, target=None):
		from ury.ury.doctype.ury_order import ury_order as order

		framework = self.enterContext(patch.object(order, "frappe"))
		framework._dict = frappe._dict
		framework.ValidationError = ValueError
		framework.utils.cint.side_effect = int
		framework.db.get_value.return_value = 0
		framework.get_cached_doc.return_value = frappe._dict(company="Hotel", currency="UGX")
		framework.get_doc.return_value = target
		if target:
			doc.custom_merged_pos_invoice = target.name
		for method in (
			"_lock_settlement_customer",
			"_set_settlement_customer",
			"_check_held_before_settlement",
			"_sync_service_charge",
			"sync_charged_tip",
			"_validate_confirmed_phone_payments",
			"_enforce_on_account",
		):
			self.enterContext(patch.object(order, method, return_value=None))
		self.enterContext(patch.object(order, "get_order_invoice", return_value=doc))
		self.enterContext(patch.object(order, "_tax_mod"))
		self.enterContext(patch.object(order, "with_currency_precision", side_effect=lambda d: nullcontext()))
		self.enterContext(
			patch("ury.ury_pos.guest_check.settling_check", side_effect=lambda d: nullcontext())
		)
		self.enterContext(patch("ury.ury_pos.room_charge.enforce_room_charge_settlement"))
		self.enterContext(
			patch.object(order, "prepare_settlement_payments", side_effect=lambda **kw: kw["payments"])
		)
		self.enterContext(patch.object(order, "_reconcile_settlement_payments", side_effect=lambda d, p: p))
		payments = [{"mode_of_payment": "Cash", "amount": 47200 * (2 if target else 1)}]
		order.make_invoice(
			"Guest", payments, "cashier", "Till", "cashier", invoice=doc.name, submit_invoice=0
		)
		doc.save.assert_called_once()
		if target:
			target.save.assert_called_once()

	def test_single_invoice_before_validate_and_on_update(self):
		self.settle(self.bill("Breakfast"))

	def test_split_target_new_tax_and_recalculation(self):
		self.settle(self.bill("Breakfast"), self.bill("Coffee", new_tax=True, recalculate=True))

	def check_hook_dispatch(self, sign, over=0):
		from types import SimpleNamespace

		from ury.ury.hooks import ury_pos_tender as tender

		doc = self.bill("Breakfast")
		doc.is_return = sign < 0
		doc.taxes = [
			frappe._dict(
				name=name,
				base_tax_amount_after_discount_amount=sign * amount,
				dont_recompute_tax=name == "Levy",
			)
			for name, amount in (("VAT", 72), ("Levy", 8), ("Tip", 4))
		]

		def details(tax):
			return [
				frappe._dict(
					item=item,
					tax=tax,
					amount=tax.base_tax_amount_after_discount_amount * share,
					rate=18,
					taxable_amount=100 * share * sign,
				)
				for item, share in zip(doc["items"], (0.25, 0.75), strict=True)
			]

		doc._item_wise_tax_details = details(doc.taxes[1])

		def calculate():
			taxes_and_totals.calculate_taxes_and_totals.reset_item_wise_tax_details(SimpleNamespace(doc=doc))
			for tax in doc.taxes:
				if not tax.dont_recompute_tax:
					doc._item_wise_tax_details.extend(details(tax))

		self.enterContext(patch.object(Invoice, "calculate_taxes_and_totals", side_effect=calculate))
		calculate()
		prepare_item_tax_details(doc)
		for method in ("_sync_return_tip", "sync_charged_tip", "_enforce_tender_sanity_and_halo"):
			self.enterContext(patch.object(tender, method))
		self.enterContext(patch.object(tender, "_non_cash_overtender", return_value=(over, ["Card"])))
		self.enterContext(patch.object(tender, "_overtender_rule", return_value=tender.OVERTENDER_TO_TIP))

		def assert_allocations():
			for tax in doc.taxes:
				rows = [r for r in doc.item_wise_tax_details if r.tax_row == tax.name]
				self.assertCountEqual([r.item_row for r in rows], [i.name for i in doc["items"]])
				self.assertEqual(sum(r.amount for r in rows), tax.base_tax_amount_after_discount_amount)

		self.dispatch_before_validate(
			doc, assert_allocations, SimpleNamespace(_disable_transaction_control=0)
		)
		calculate()
		with patch.object(taxes_and_totals, "bulk_insert") as insert:
			taxes_and_totals.process_item_wise_tax_details(doc)
			insert.assert_called_once()
		assert_allocations()

	def dispatch_before_validate(self, doc, observe, db):
		from frappe.model import document

		from ury import hooks
		from ury.ury.hooks import ury_pos_tender as tender

		doc.doctype = "POS Invoice"
		doc.run_notifications = Mock()
		last_hook = hooks.doc_events[doc.doctype]["before_validate"][-1]
		self.assertEqual(last_hook, tender.before_validate.__module__ + ".before_validate")
		self.enterContext(
			patch.object(
				frappe, "get_doc_hooks", return_value={doc.doctype: {"before_validate": [last_hook]}}
			)
		)
		self.enterContext(patch.object(frappe, "get_attr", return_value=tender.before_validate))
		self.enterContext(patch.object(frappe, "db", db))
		self.enterContext(patch.object(document, "run_webhooks"))
		self.enterContext(patch.object(document, "run_automations"))
		with patch.object(
			document, "run_server_script_for_doc_event", side_effect=lambda *_: observe()
		) as dispatch:
			document.Document.run_method(doc, "before_validate")
			dispatch.assert_called_once_with(doc, "before_validate")

	def test_server_script_dispatch_on_sale(self):
		self.check_hook_dispatch(1)

	def test_server_script_dispatch_after_overtender_becomes_tip(self):
		self.check_hook_dispatch(1, over=4)

	def test_server_script_dispatch_on_return(self):
		self.check_hook_dispatch(-1)

	def test_collection_leaves_order_framework_binding_to_test_fixtures(self):
		import subprocess
		import sys

		subprocess.run(
			[
				sys.executable,
				"-c",
				f"import {__name__}; import sys; assert 'ury.ury.doctype.ury_order.ury_order' not in sys.modules",
			],
			check=True,
		)

	def check_saved_split_tip(self, sign, *, legacy_tip=False):
		import sqlite3
		import sys

		from ury.ury.hooks import ury_pos_tender as tender

		# The site-less split suite imports this module under its own Frappe fixture.
		self.enterContext(patch.dict(sys.modules))
		from ury.ury_pos.split_balances import restore_split_balance

		doc = self.bill("Breakfast")
		doc.is_new = lambda: False
		doc.is_return = sign < 0
		doc.waiter = "Server"
		doc.custom_charged_tip = 4 * sign
		account = "Tips Payable"
		doc.taxes[0].account_head = "VAT"
		doc.taxes[0].name = "saved-vat"
		prior_tip = doc.append("taxes", {"account_head": account, "name": "old-tip"})
		items = doc["items"]
		for row in items:
			row.qty = sign
			row.conversion_factor = 1
		snapshot = {
			"header": {"grand_total": 118 * sign},
			"items": {i.name: dict(item_code=i.item_code, qty=sign, conversion_factor=1) for i in items},
			"taxes": [dict(account_head="VAT", charge_type="On Net Total", rate=18)],
			"details": [
				dict(item=i.name, tax=0, rate=18, base_amount=v * sign)
				for i, v in zip(items, (5, 13), strict=True)
			],
		}

		snapshot["header"]["base_grand_total"] = 118 * sign
		if legacy_tip:
			snapshot["header"] = dict(grand_total=122 * sign, base_grand_total=122 * sign)
			snapshot["taxes"].append(
				dict(
					account_head=account,
					charge_type="Actual",
					tax_amount=4 * sign,
					tax_amount_after_discount_amount=4 * sign,
					base_tax_amount_after_discount_amount=4 * sign,
				)
			)
			# The saved distribution differs from the live 1/3 allocation.
			snapshot["details"].extend(dict(item=i.name, tax=1, rate=0, base_amount=2 * sign) for i in items)

		def calculate():
			# Native calculation stages allocations against the newly constructed tax object.
			(tip,) = [tax for tax in doc.taxes if tax.account_head == account]
			self.assertIsNot(tip, prior_tip)
			tip.tax_amount_after_discount_amount = tip.base_tax_amount_after_discount_amount = tip.tax_amount
			doc._item_wise_tax_details = [
				frappe._dict(item=i, tax=tip, amount=tip.tax_amount * share, rate=0, taxable_amount=0)
				for i, share in zip(items, (0.25, 0.75), strict=True)
			]
			restore_split_balance(doc, snapshot)

		self.enterContext(patch.object(Invoice, "calculate_taxes_and_totals", side_effect=calculate))
		self.enterContext(patch.object(tender, "_enforce_tender_sanity_and_halo"))
		self.enterContext(patch.object(tender, "_", side_effect=str))
		db = Mock(_disable_transaction_control=0)
		db.get_value.side_effect = lambda dt, name, field, **kw: (
			frappe._dict(company=doc.company, root_type="Liability")
			if dt == "Account"
			else account
			if field == "custom_tips_payable_account"
			else "Hotel"
		)
		expected = [(items[0].name, sign), (items[1].name, 3 * sign)]

		def observe():
			tips = [tax for tax in doc.taxes if tax.account_head == account]
			self.assertEqual((len(tips), doc.grand_total, doc.base_grand_total), (1, 122 * sign, 122 * sign))
			self.assertEqual(tips[0].custom_pos_charge_kind, "Charged Tip")
			self.assertEqual(tips[0].tax_amount, 4 * sign)
			self.assertCountEqual(
				[(r.item_row, r.amount) for r in doc.item_wise_tax_details if r.tax_row == tips[0].name],
				expected,
			)

		self.dispatch_before_validate(doc, observe, db)
		calculate()
		connection = sqlite3.connect(":memory:")
		self.addCleanup(connection.close)
		connection.execute("CREATE TABLE detail (tax TEXT, item TEXT, amount REAL, PRIMARY KEY (tax, item))")

		def insert(doctype, rows):
			self.assertEqual(doctype, "Item Wise Tax Detail")
			with connection:
				connection.executemany(
					"INSERT INTO detail VALUES (?, ?, ?)", [(r.tax_row, r.item_row, r.amount) for r in rows]
				)

		with patch.object(taxes_and_totals, "bulk_insert", side_effect=insert):
			taxes_and_totals.process_item_wise_tax_details(doc)
		observe()
		(tip,) = [tax for tax in doc.taxes if tax.account_head == account]
		self.assertCountEqual(
			connection.execute("SELECT item, amount FROM detail WHERE tax = ?", (tip.name,)), expected
		)

	def test_saved_split_sale_tip_survives_dispatch_and_persistence(self):
		self.check_saved_split_tip(1)

	def test_saved_split_return_tip_survives_dispatch_and_persistence(self):
		self.check_saved_split_tip(-1)

	def test_legacy_split_sale_counts_tip_once(self):
		self.check_saved_split_tip(1, legacy_tip=True)

	def test_legacy_split_return_counts_tip_once(self):
		self.check_saved_split_tip(-1, legacy_tip=True)

	def check_cleared_legacy_tip(self, sign):
		import sys

		from ury.ury.hooks import ury_pos_tender as tender

		self.enterContext(patch.dict(sys.modules))
		from ury.ury_pos.split_balances import restore_split_balance

		doc = self.bill("Breakfast")
		doc.is_new = lambda: False
		doc.is_return = sign < 0
		doc.custom_charged_tip = 0

		def actual(account, amount):
			return dict(
				account_head=account,
				charge_type="Actual",
				tax_amount=amount * sign,
				tax_amount_after_discount_amount=amount * sign,
				base_tax_amount_after_discount_amount=amount * sign,
			)

		service = actual("Service Charge", 8)
		tip = actual("Tips Payable", 4)
		doc.taxes = [frappe._dict(service, name="service"), frappe._dict(tip, name="old-tip")]
		items = doc["items"]
		for row in items:
			row.qty = sign
			row.conversion_factor = 1
		snapshot = {
			"header": dict(
				net_total=110 * sign,
				base_net_total=110 * sign,
				grand_total=122 * sign,
				base_grand_total=122 * sign,
			),
			"items": {i.name: dict(item_code=i.item_code, qty=sign, conversion_factor=1) for i in items},
			"taxes": [service, tip],
			"details": [
				dict(item=i.name, tax=index, rate=0, base_amount=amount * sign)
				for index, amount in enumerate((4, 2))
				for i in items
			],
		}

		def calculate():
			self.assertEqual([r.account_head for r in doc.taxes], ["Service Charge"])
			restore_split_balance(doc, snapshot)

		self.enterContext(patch.object(Invoice, "calculate_taxes_and_totals", side_effect=calculate))
		self.enterContext(patch.object(tender, "_enforce_tender_sanity_and_halo"))
		db = Mock(_disable_transaction_control=0)
		db.get_value.return_value = "Tips Payable"

		def observe():
			self.assertEqual(
				([r.account_head for r in doc.taxes], doc.grand_total, doc.base_grand_total),
				(["Service Charge"], 118 * sign, 118 * sign),
			)
			self.assertEqual(doc.taxes[0].tax_amount, 8 * sign)
			self.assertCountEqual(
				[(r.tax_row, r.item_row, r.amount) for r in doc.item_wise_tax_details],
				[("service", i.name, 4 * sign) for i in items],
			)

		self.dispatch_before_validate(doc, observe, db)

	def test_cleared_legacy_tip_sale_preserves_service_charge(self):
		self.check_cleared_legacy_tip(1)

	def test_cleared_legacy_tip_return_preserves_service_charge(self):
		self.check_cleared_legacy_tip(-1)
