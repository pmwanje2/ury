"""Site-less contract for the venue item-consolidation setting (PR-URY-MERGE-1a).

The setting lives on URY Restaurant so neither `tabPOS Profile` nor
`tabPOS Invoice` gains a column (ADR-0056 row budget), and the POS reads it
through getPosProfileFull with a safe default.
"""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import frappe

from ury.ury_pos import api

ROOT = Path(__file__).resolve().parents[1]
RESTAURANT = ROOT / "ury/doctype/ury_restaurant/ury_restaurant.json"
FIXTURES = ROOT / "fixtures/custom_field.json"
MODES = ("Consolidate Matching Lines", "Unfired Only", "Separate Per Round")


class TestRestaurantDeclaresTheSetting(unittest.TestCase):
	def setUp(self):
		self.doctype = json.loads(RESTAURANT.read_text())
		self.fields = {field["fieldname"]: field for field in self.doctype["fields"]}

	def test_select_field_with_three_modes_and_consolidating_default(self):
		field = self.fields.get("item_consolidation_mode")
		self.assertIsNotNone(field)
		self.assertEqual(field["fieldtype"], "Select")
		self.assertEqual(field["options"], "\n".join(MODES))
		self.assertEqual(field["default"], "Consolidate Matching Lines")
		self.assertIn("item_consolidation_mode", self.doctype["field_order"])
		self.assertEqual(set(self.doctype["field_order"]), set(self.fields))

	def test_doctype_is_marked_modified_so_migrate_syncs_it(self):
		self.assertGreater(self.doctype["modified"], "2025-03-06 10:39:17.307700")

	def test_no_pos_profile_or_pos_invoice_column(self):
		names = {row["name"] for row in json.loads(FIXTURES.read_text())}
		for doctype in ("POS Profile", "POS Invoice", "POS Invoice Item"):
			for fieldname in ("item_consolidation_mode", "custom_item_consolidation_mode"):
				self.assertNotIn(f"{doctype}-{fieldname}", names)


class TestFullProfileExposesTheMode(unittest.TestCase):
	def setUp(self):
		self.framework = self.enterContext(patch.object(api, "frappe"))
		self.enterContext(patch.object(api, "getBranch", return_value="Branch A"))
		self.framework.session.user = "waiter@example.com"
		self.framework.has_permission.return_value = False
		self.profile = frappe._dict(
			name="Floor POS",
			branch="Branch A",
			restaurant="Tankhill Grill Room",
			company="Company A",
			applicable_for_users=[],
			role_allowed_for_billing=[],
			role_restricted_for_table_order=[],
			transfer_role_permissions=[],
			printer_settings=[],
		)
		self.framework.get_doc.return_value = self.profile
		self.stored = {}
		self.framework.db.get_value.side_effect = self.get_value

	def get_value(self, doctype, name, field=None, *args, **kwargs):
		if doctype == "URY Restaurant" and field == "item_consolidation_mode":
			return self.stored.get(name)
		return None

	def test_returns_the_restaurant_mode(self):
		for mode in MODES:
			with self.subTest(mode=mode):
				self.stored["Tankhill Grill Room"] = mode
				self.assertEqual(api.getPosProfileFull("Floor POS").get("item_consolidation_mode"), mode)

	def test_defaults_to_consolidating_matching_lines(self):
		for stored in (None, "", "Bogus"):
			with self.subTest(stored=stored):
				self.stored["Tankhill Grill Room"] = stored
				result = api.getPosProfileFull("Floor POS")
				self.assertEqual(result.get("item_consolidation_mode"), "Consolidate Matching Lines")

	def test_defaults_without_a_restaurant(self):
		self.profile.restaurant = None
		self.assertEqual(
			api.getPosProfileFull("Floor POS").get("item_consolidation_mode"), "Consolidate Matching Lines"
		)

	def test_defaults_before_migrate_adds_the_column(self):
		self.framework.get_meta.return_value.has_field.return_value = False
		self.stored["Tankhill Grill Room"] = "Separate Per Round"
		result = api.getPosProfileFull("Floor POS")
		self.assertEqual(result.get("item_consolidation_mode"), "Consolidate Matching Lines")
		self.assertNotIn(
			("URY Restaurant", "Tankhill Grill Room", "item_consolidation_mode"),
			[call.args[:3] for call in self.framework.db.get_value.call_args_list],
		)


if __name__ == "__main__":
	unittest.main()
