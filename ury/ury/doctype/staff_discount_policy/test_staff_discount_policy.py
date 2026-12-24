"""Exercise the POS enforcement entry point with real Frappe types and isolated storage."""
import json
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import frappe
from frappe import _dict as Row

from ury.ury.doctype.staff_discount_policy import staff_discount_policy as policies
from ury.ury.hooks import ury_pos_invoice as invoices


class Policy(Row):
    def as_dict(self):
        return Row(self)


class StaffBenefits(unittest.TestCase):
    def setUp(self):
        self.api = MagicMock()
        self.api.PermissionError = PermissionError
        self.api.throw.side_effect = lambda msg, exc=ValueError, **kw: self.fail_with(exc, msg)
        self.api.get_meta.return_value.has_field.return_value = True
        self.employee = Row(name="BEN", status="Active", department="Kitchen", grade="Senior",
                            employment_type="Permanent", date_of_joining="2025-01-01")
        self.customer = Row(customer_group="Staff", custom_employee="BEN")
        self.tree = {"Food": (1, 8), "Mains": (2, 5), "Steak": (3, 4), "Alcohol": (9, 12), "Wine": (10, 11)}
        self.policy = Policy(name="Staff", enabled=1, apply_at_pos=1, workflow_state="Approved",
                             applies_to="Department", employee_group="Kitchen", discount_type="Percentage",
                             discount_percentage=50, eligible_item_groups=[], exceptions=[])
        self.records = [self.policy]
        self.api.get_all.side_effect = self.get_all
        self.api.get_doc.side_effect = self.get_doc
        self.api.db.get_value.side_effect = self.get_value
        self.api.get_cached_value.side_effect = self.get_value
        self.api.db.sql.return_value = []
        self.line = Row(item_code="Steak", item_group="Steak", price_list_rate=100, qty=2,
                        rate=96, discount_amount=4, distributed_discount_amount=3)
        self.doc = Row(name="INV", posting_date="2025-02-13", custom_staff_beneficiary="BEN",
                       custom_closing_employee="CASHIER", customer="CUST", branch="Main",
                       discount_amount=3, items=[self.line])
        self.enterContext(patch.object(policies, "today", return_value="2025-02-13"))
        for module in (policies, invoices):
            self.enterContext(patch.object(module, "frappe", self.api))

    @staticmethod
    def fail_with(exc, msg):
        raise exc(msg)

    def get_doc(self, dt, name):
        if dt == "Staff Discount Policy":
            return next(p for p in self.records if p.name == name)
        return {"Employee": self.employee if name == "BEN" else Row(status="Left"),
                "Customer": self.customer}[dt]

    def get_all(self, dt, filters=None, **kw):
        if dt == "Item Group":
            return [Row(name=k, lft=v[0], rgt=v[1]) for k, v in self.tree.items()]
        return [p.name for p in self.records if all(p.get(k) == v for k, v in (filters or {}).items())]

    def get_value(self, dt, name, fields, **kw):
        if dt == "Employee" and isinstance(name, dict) and fields == "name":
            return next((n for n in ("BEN", "ORIGINAL") if n.lower() == name["name"].rstrip().lower()), None)
        if dt == "POS Profile":
            return "Main"
        if dt == "Item":
            return name
        row = self.get_doc(dt, name)
        if isinstance(fields, str):
            return row.get(fields)
        return Row({f: row.get(f) for f in fields}) if kw.get("as_dict") else tuple(row.get(f) for f in fields)

    def resolve(self):
        return policies.get_applicable_policy("CUST", "BEN", "Main", business_date=self.doc.posting_date)

    def apply(self):
        invoices.apply_staff_discount_policy(self.doc)

    def test_invoice_staff_fields_fit_row_size_limit(self):
        fixture = Path(__file__).resolve().parents[3] / "fixtures" / "custom_field.json"
        fields = {f["fieldname"]: f for f in json.loads(fixture.read_text()) if f["dt"] == "POS Invoice"}
        beneficiary = fields["custom_staff_beneficiary"]
        self.assertEqual(beneficiary["fieldtype"], "Small Text")
        self.assertIsNone(beneficiary["options"])
        self.assertEqual(beneficiary["search_index"], 0)
        sizes = {"Small Text": 10, "Currency": 10, "Check": 1, "Link": 562}
        growth = sum(sizes[fields[name]["fieldtype"]] for name in (
            "custom_staff_beneficiary", "custom_staff_discount_amount", "custom_late_after_audit"
        ))
        self.assertLessEqual(growth, 25)
        self.assertLess(59948 + growth, 60000)

    def test_missing_beneficiary_rejected_even_without_discount(self):
        self.api.db.exists.return_value = None
        self.doc.custom_staff_beneficiary = "UNKNOWN"
        self.doc.discount_amount = 0
        self.doc["items"] = []
        with self.assertRaisesRegex(ValueError, "Employee"):
            self.apply()
        self.api.db.get_value.assert_called_with("Employee", {"name": "UNKNOWN"}, "name")

    def test_beneficiary_canonical_even_without_discount(self):
        self.doc.update(custom_staff_beneficiary="ben ", discount_amount=0, items=[])
        self.apply()
        self.assertEqual(self.doc.custom_staff_beneficiary, "BEN")

    def test_doctype_name_is_not_an_employee(self):
        self.doc.update(custom_staff_beneficiary="Employee", discount_amount=0, items=[])
        with self.assertRaisesRegex(ValueError, "existing Employee"):
            self.apply()

    def test_non_string_beneficiary_rejected_before_lookup(self):
        for value in (["like", "%"], {}, 0):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "existing Employee"):
                self.doc.update(custom_staff_beneficiary=value, discount_amount=0, items=[])
                self.apply()
        self.api.db.get_value.assert_not_called()

    def test_employee_events_tolerate_pre_fixture_schema(self):
        from importlib import import_module
        from ury.hooks import doc_events
        self.assertIn("Employee", doc_events)
        for table, column in ((False, False), (True, False)):
            with self.subTest(table=table, column=column):
                self.api.db.table_exists.return_value = table
                self.api.db.has_column.side_effect = None if table else AssertionError("no table")
                self.api.db.has_column.return_value = column
                for event, args in (("after_rename", ("OLD", "NEW", False)), ("on_trash", ())):
                    module, name = doc_events["Employee"][event].rsplit(".", 1)
                    handler = getattr(import_module(module), name)
                    handler(Row(name="NEW"), event, *args)
                self.api.db.set_value.assert_not_called()
                self.api.db.exists.assert_not_called()

    def test_return_refuses_missing_source_employee(self):
        self.doc.update(is_return=1, return_against="SALE", custom_staff_beneficiary=None, items=[])
        self.api.get_doc.side_effect = None
        self.api.get_doc.return_value = Row(docstatus=1, custom_staff_discount_amount=10,
                                            custom_staff_beneficiary="Employee", items=[])
        with self.assertRaisesRegex(ValueError, "original staff check references a missing Employee"):
            self.apply()

    def test_kept_pricing_rule_is_exempt_from_staff_usage(self):
        self.doc.discount_amount = 0
        self.line.distributed_discount_amount = 0
        self.doc["items"].append(Row(item_code="Wine", pricing_rules='["Happy Hour"]', qty=1,
                                     rate=30, discount_amount=70, distributed_discount_amount=0))
        self.apply()
        self.assertEqual(self.doc.custom_staff_discount_amount, 8)

    def test_schema(self):
        folder = Path(__file__).parent
        def fields(path):
            return {f["fieldname"]: f for f in json.loads(path.read_text())["fields"]}
        main = fields(folder / "staff_discount_policy.json")
        self.assertEqual(main["enabled"]["default"], "0")
        for key, default in dict(apply_at_pos="1", apply_on_folio="0", apply_on_rooms="0",
                                 share_cap_with_rooms="0", exclude_probation="0", probation_days="90").items():
            self.assertEqual(main[key]["default"], default)
        self.assertEqual(main["custom_supersedes"]["options"], "Staff Discount Policy")
        self.assertNotIn("Role", main["applies_to"]["options"].splitlines())
        self.assertEqual(main["exceptions"]["options"], "Staff Discount Policy Exception")
        ex = fields(folder.parent / "staff_discount_policy_exception/staff_discount_policy_exception.json")
        self.assertEqual(ex["action"]["options"].splitlines(), ["Exclude", "Override Cap"])
        self.assertTrue({"employee","override_per_transaction_cap","override_period_cap","valid_from","valid_to","reason"} <= ex.keys())

    def test_permission_before_lookup(self):
        self.api.has_permission.return_value = False
        with self.assertRaises(PermissionError):
            policies.get_applicable_policy(customer="CUST")
        self.api.db.get_value.assert_not_called()

    def test_precedence_and_workflow(self):
        for name, branch, start, state in [("A","Main","2025-01-01","Approved"),("Z","Main","2025-01-01","Approved"),
                                           ("Old","Main","2024-01-01","Approved"),("Draft","Main","2025-02-01","Draft")]:
            self.records.append(Policy(self.policy, name=name, branch=branch, valid_from=start, workflow_state=state))
        self.assertEqual(self.resolve().name, "Z")

    def test_targets_active_employee(self):
        for target, key, value in [("Employment Type","employment_type","Permanent"),("Grade","grade","Senior"),
                                   ("Customer Group","customer_group","Staff"),("All Active Employees","role",None),
                                   ("Department","employee_group","Kitchen")]:
            self.policy.applies_to = target
            self.policy[key] = value
            self.assertEqual(self.resolve().name, "Staff")
        self.employee.status = "Left"
        self.assertIsNone(self.resolve())
        self.employee.status = "Active"
        self.policy.applies_to = "Role"
        self.assertIsNone(self.resolve())

    def test_probation(self):
        self.policy.update(exclude_probation=1, probation_days=90)
        for joined, confirmed, eligible in [("2025-02-01",None,False),("2024-11-15",None,True),
                                             ("2024-01-01","2025-02-14",False),("2025-02-01","2025-02-13",True)]:
            self.employee.update(date_of_joining=joined, final_confirmation_date=confirmed)
            self.assertEqual(bool(self.resolve()), eligible)

    def test_exceptions(self):
        override = Row(employee="BEN", action="Override Cap", valid_from=self.doc.posting_date,
                       valid_to=self.doc.posting_date, override_per_transaction_cap=18, override_period_cap=55)
        self.policy.exceptions = [override, Row(employee="BEN", action="Exclude", valid_to="2025-02-12")]
        policy = self.resolve()
        self.assertEqual((policy.per_transaction_cap,policy.period_cap),(18,55))
        self.policy.exceptions.append(Row(employee="BEN",action="Exclude"))
        self.assertIsNone(self.resolve())

    def test_complaint_generic_and_zero(self):
        self.doc.custom_staff_beneficiary = None
        for reason in ("Complaint","Corporate",None):
            self.doc.custom_discount_reason = reason
            self.apply()
            self.assertFalse(self.doc.staff_discount_policy)
        self.api.get_all.assert_not_called()
        self.doc.custom_staff_beneficiary = "BEN"
        self.doc.discount_amount = self.line.discount_amount = 0
        self.apply()
        self.assertFalse(self.doc.staff_discount_policy)

    def test_customer_link_and_per_unit_stamp(self):
        self.doc.custom_staff_beneficiary = None
        self.doc.custom_discount_reason = "Staff"
        self.apply()
        self.assertEqual((self.doc.custom_staff_beneficiary,self.doc.custom_staff_discount_amount),("BEN",11))

    def test_customer_link_writes_canonical_beneficiary(self):
        self.doc.update(custom_staff_beneficiary=None, custom_discount_reason="Staff")
        self.customer.custom_employee = "ben "
        self.apply()
        self.assertEqual(self.doc.custom_staff_beneficiary, "BEN")

    def test_no_cashier_fallback(self):
        self.doc.custom_staff_beneficiary = self.customer.custom_employee = None
        self.doc.custom_discount_reason = "Staff"
        with self.assertRaises(ValueError):
            self.apply()

    def test_transaction_remaining(self):
        self.policy.per_transaction_cap = 10
        with self.assertRaisesRegex(ValueError, "10"):
            self.apply()

    def test_period_lock_and_posting_window(self):
        self.policy.update(period="Daily",period_cap=20)
        def sql(query, values, **kw):
            if "tabEmployee" in query:
                self.assertIn("FOR UPDATE", query.upper())
                self.assertIn("BEN", values)
                self.assertIn(invoices._CURRENT_READ, query)
                return [("BEN",)]
            self.assertEqual(self.api.db.sql.call_count, 2)
            for term in ("custom_staff_beneficiary","docstatus","posting_date","is_return","FOR UPDATE"):
                self.assertIn(term,query)
            self.assertEqual(values["start"], date(2025,2,13))
            self.assertEqual(values["end"], values["start"])
            self.assertEqual(values["employee"], "BEN")
            return [(13,)]
        self.api.db.sql.side_effect = sql
        with self.assertRaisesRegex(ValueError, "7"):
            self.apply()

    def test_return_nets_line_and_header(self):
        # The POS refund builder passes a source row link and the paid rate.
        # It can omit both beneficiary and line discount on the return itself.
        self.doc.update(is_return=1, return_against="SALE", discount_amount=-3, custom_staff_beneficiary=None)
        self.line.update(qty=-2, discount_amount=0, pos_invoice_item="SOLD")
        source = Row(docstatus=1, custom_staff_beneficiary="ORIGINAL", staff_discount_policy="Old",
                     custom_staff_discount_amount=11, items=[Row(name="SOLD", item_code="Steak", qty=2,
                                                                 discount_amount=4, distributed_discount_amount=3)])
        self.api.get_doc.return_value = source
        self.api.get_doc.side_effect = None
        self.apply()
        self.assertEqual(self.doc.custom_staff_discount_amount,-11)
        self.assertEqual(self.doc.custom_staff_beneficiary, "ORIGINAL")
        self.assertEqual(self.doc.staff_discount_policy, "Old")

    def test_staff_refund_requires_attributed_source(self):
        self.doc.is_return = 1
        self.line.qty = -2
        with self.assertRaises(ValueError):
            self.apply()

    def test_removed_staff_header_clears_previous_mapping(self):
        self.doc.discount_amount = 0
        self.doc.staff_discount_policy = "Staff"
        self.line.mapped_additional_discount_amount = 1.5
        invoices.prepare_staff_discount_allocation(self.doc)
        self.assertFalse(self.line.mapped_additional_discount_amount)

    def test_hrms_optional_install(self):
        # URY requires ERPNext alone; these reference masters belong to HRMS.
        path = Path(__file__).with_name("staff_discount_policy.json")
        fields = {f["fieldname"]: f for f in json.loads(path.read_text())["fields"]}
        for key in ("employment_type", "grade"):
            self.assertEqual(fields[key]["fieldtype"], "Data")

    def test_specific_child_rate_and_excluded_header(self):
        self.policy.eligible_item_groups = [Row(item_group="Food",discount_percentage=40),
                                           Row(item_group="Mains",discount_percentage=5),
                                           Row(item_group="Alcohol",excluded=1)]
        with self.assertRaises(ValueError):
            self.apply()  # Steak gets at most 10, including its 3 header share
        self.doc.discount_amount = self.line.distributed_discount_amount = 2
        self.apply()
        wine = Row(self.line,item_code="Wine",item_group="Wine",discount_amount=0,distributed_discount_amount=1)
        self.doc["items"].append(wine)
        with self.assertRaises(ValueError):
            self.apply()

    def test_fixed_amount_only_on_eligible_subtotal(self):
        self.policy.update(discount_type="Amount",discount_amount=300,
                           eligible_item_groups=[Row(item_group="Food"),Row(item_group="Alcohol",excluded=1)])
        self.doc["items"].append(Row(self.line,item_code="Wine",item_group="Wine",discount_amount=0,distributed_discount_amount=0))
        self.doc.discount_amount = self.line.distributed_discount_amount = 195
        with self.assertRaises(ValueError):
            self.apply()


    def test_prepare_mixed_fixed_header_before_totals(self):
        self.policy.update(discount_type="Amount", discount_amount=20,
                           eligible_item_groups=[Row(item_group="Food"), Row(item_group="Alcohol", excluded=1)])
        wine = Row(self.line, item_code="Wine", item_group="Wine", discount_amount=0)
        self.doc["items"].append(wine)
        self.doc.discount_amount = 20
        invoices.prepare_staff_discount_allocation(self.doc)
        self.assertEqual(self.line.mapped_additional_discount_amount, 10)
        self.assertFalse(wine.mapped_additional_discount_amount)

    def test_policy_dates_and_location(self):
        for changes in (dict(enabled=0), dict(apply_at_pos=0), dict(branch="Elsewhere"),
                        dict(valid_to="2025-02-12"), dict(valid_from="2025-02-14")):
            with self.subTest(changes=changes):
                self.records = [Policy(self.policy, **changes)]
                self.assertIsNone(self.resolve())

    def test_usage_cannot_grant_more_than_full_cap(self):
        self.policy.update(period="Monthly", period_cap=10)
        self.api.db.sql.side_effect = [[("BEN",)], [(-100,)]]
        with self.assertRaisesRegex(ValueError, "10"):
            self.apply()

    def test_partial_overrides_preserve_other_cap(self):
        self.policy.update(per_transaction_cap=20, period_cap=100)
        for txn, period, expected in [(None, 70, (20, 70)), (12, 0, (12, 100))]:
            with self.subTest(txn=txn, period=period):
                self.policy.exceptions = [Row(employee="BEN", action="Override Cap",
                                              override_per_transaction_cap=txn, override_period_cap=period)]
                resolved = self.resolve()
                self.assertEqual((resolved.per_transaction_cap, resolved.period_cap), expected)

    def test_manual_staff_reason_before_outlet_rollout(self):
        self.doc.update(custom_staff_beneficiary=None, custom_discount_reason="Staff")
        self.customer.custom_employee = None
        self.records = [Policy(self.policy, name="Draft", workflow_state="Draft"), Policy(self.policy, name="Other", branch="Elsewhere")]
        invoices.prepare_staff_discount_allocation(self.doc)
        self.apply()
        self.assertFalse(self.doc.staff_discount_policy)
        self.doc.custom_staff_beneficiary = "BEN"
        with self.assertRaises(ValueError):
            self.apply()
        self.doc.custom_staff_beneficiary = None
        self.records.append(Policy(self.policy, branch="Main"))
        with self.assertRaises(ValueError):
            invoices.prepare_staff_discount_allocation(self.doc)

    def test_stored_zero_inherits_header_and_excluded_ancestor_blocks_descendants(self):
        self.tree.update(Liquor=(9, 12))
        self.policy.discount_percentage = 20
        self.policy.eligible_item_groups = [
            Row(item_group="Food", discount_percentage=0.0, excluded=0),
            Row(item_group="Liquor", discount_percentage=0.0, excluded=1),
            Row(item_group="Wine", discount_percentage=90, excluded=0),
        ]
        self.assertEqual(policies.item_rates(self.policy, ("Steak", "Liquor", "Wine")),
                         {"Steak": 20, "Liquor": None, "Wine": None})

    def test_item_tax_template_on_allocation_and_cap_validation(self):
        # Use the installed ERPNext tax-map implementation. Isolate only the
        # site data and permission lookup normally provided by the bench.
        import erpnext

        self.doc.update(company="Restaurant", apply_discount_on="Grand Total", discount_amount=11.8,
                        taxes=[Row(charge_type="On Net Total", account_head="VAT", rate=5)])
        self.policy.eligible_item_groups = [Row(item_group="Food", discount_percentage=50)]
        self.line.update(item_tax_template="Food VAT", qty=1, rate=100, discount_amount=0)
        template = Row(taxes=[Row(tax_type="VAT", tax_rate=18)])
        self.enterContext(patch.object(frappe, "get_cached_doc", return_value=template))
        self.enterContext(patch.object(frappe, "get_cached_value", return_value="Restaurant"))
        self.enterContext(patch.object(erpnext, "require_permission", create=True))

        invoices.prepare_staff_discount_allocation(self.doc)
        self.assertAlmostEqual(self.line.mapped_additional_discount_amount, 10)
        self.doc.update(apply_discount_on="Net Total", discount_amount=10)
        self.line.distributed_discount_amount = 10
        self.apply()
        self.assertEqual(self.doc.custom_staff_discount_amount, 11.8)
        self.policy.per_transaction_cap = 11
        with self.assertRaisesRegex(ValueError, "11"):
            self.apply()

    def test_profile_branch_used_for_allocation_and_validation(self):
        self.doc.update(pos_profile="Till", branch=None)
        self.policy.update(branch="Main", eligible_item_groups=[Row(item_group="Food", discount_percentage=50)])
        invoices.prepare_staff_discount_allocation(self.doc)
        self.apply()
        self.assertEqual(self.doc.staff_discount_policy, "Staff")
        self.assertEqual(self.line.mapped_additional_discount_amount, 1.5)

    def test_vat_inclusive_mapped_discount_and_true_cap(self):
        # Exercise the installed ERPNext discount distribution and VAT engine.
        from erpnext.controllers.taxes_and_totals import calculate_taxes_and_totals
        self.enterContext(patch.object(frappe, "get_system_settings", return_value="Banker's Rounding"))
        tax = Row(charge_type="On Net Total", account_head="VAT", rate=18,
                  included_in_print_rate=1, dont_recompute_tax=1)
        self.doc.update(taxes=[tax], apply_discount_on="Grand Total", additional_discount_percentage=10,
                        discount_amount=11.8, conversion_rate=1)
        self.line.update(qty=1, rate=118, amount=118, net_amount=100, discount_amount=0,
                         distributed_discount_amount=0)
        self.policy.eligible_item_groups = [Row(item_group="Food", discount_percentage=50)]
        for row in (self.doc, self.line):
            row.precision = lambda field: 2
            row.set = row.__setitem__
        invoices.prepare_staff_discount_allocation(self.doc)
        calc = object.__new__(calculate_taxes_and_totals)
        calc.doc, calc._items, calc.discount_amount_applied = self.doc, [self.line], False
        calc.apply_mapped_additional_discount()
        _, vat = calc.get_current_tax_and_net_amount(self.line, tax, {})
        self.assertEqual(round(self.line.net_amount + vat, 2), 106.20)
        self.assertEqual(self.doc.discount_amount, 10)
        self.apply()
        self.assertEqual(self.doc.custom_staff_discount_amount, 11.80)
        # Re-saving a mapped check must retain the original guest discount.
        invoices.prepare_staff_discount_allocation(self.doc)
        self.assertEqual(self.line.mapped_additional_discount_amount, 10)
        self.policy.per_transaction_cap = 11
        with self.assertRaisesRegex(ValueError, "11"):
            self.apply()

    def test_flat_grand_total_exclusive_tax_and_item_tax_override(self):
        self.doc.update(apply_discount_on="Grand Total", discount_amount=59,
                        taxes=[Row(charge_type="On Net Total", account_head="VAT", rate=20)])
        self.policy.update(discount_type="Amount", discount_amount=60,
                           eligible_item_groups=[Row(item_group="Food")])
        self.line.update(qty=1, rate=100, discount_amount=0, item_tax_rate='{"VAT":18}')
        invoices.prepare_staff_discount_allocation(self.doc)
        self.assertAlmostEqual(self.line.mapped_additional_discount_amount, 50)
        self.doc.update(apply_discount_on="Net Total", discount_amount=50)
        self.line.distributed_discount_amount = 50
        self.apply()
        self.assertEqual(self.doc.custom_staff_discount_amount, 59)

    def test_native_unmapped_net_header_counts_vat_benefit(self):
        self.doc.update(apply_discount_on="Net Total", discount_amount=10,
                        taxes=[Row(charge_type="On Net Total", rate=18)])
        self.line.update(qty=1, rate=100, discount_amount=0, distributed_discount_amount=10)
        self.apply()
        self.assertEqual(self.doc.custom_staff_discount_amount, 11.80)

    def test_selects_tax_template_before_header_allocation(self):
        self.policy.eligible_item_groups = [Row(item_group="Food", discount_percentage=50)]
        self.doc.update(apply_discount_on="Grand Total", taxes_and_charges="VAT template", discount_amount=11.8)
        self.doc.set_taxes = lambda: self.doc.update(taxes=[Row(charge_type="On Net Total", account_head="VAT",
                                                                 rate=18, included_in_print_rate=1)])
        self.line.update(qty=1, rate=118, discount_amount=0)
        invoices.prepare_staff_discount_allocation(self.doc)
        self.assertAlmostEqual(self.line.mapped_additional_discount_amount, 10)

    def test_next_save_uses_erpnext_rounded_net_total(self):
        # Each line rounds to 0.02 net. The unrounded sum is 0.050847...
        self.policy.eligible_item_groups = [Row(item_group="Food", discount_percentage=50)]
        self.doc.update(apply_discount_on="Net Total", discount_amount=0.06,
                        taxes=[Row(charge_type="On Net Total", account_head="VAT", rate=18, included_in_print_rate=1)])
        self.line.update(qty=1, rate=118, discount_amount=0, distributed_discount_amount=0.02,
                         mapped_additional_discount_amount=0.02 / 1.18)
        self.doc["items"] = [Row(self.line) for _ in range(3)]
        invoices.prepare_staff_discount_allocation(self.doc)
        self.assertEqual([round(i.mapped_additional_discount_amount, 8) for i in self.doc["items"]], [0.02]*3)
