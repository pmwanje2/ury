"""Run on a disposable installed ERPNext v16 + HRMS + URY site."""
import json
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import today, getdate

from ury.ury_pos import test_override_integration as auth_fixtures
from ury.ury.doctype.ury_order.ury_order import remove_check_discount


def record(doctype, **fields):
    return frappe.get_doc(dict(doctype=doctype, **fields)).insert()


class StaffCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        auth = auth_fixtures.TestOverrideIntegration
        auth.setUpClass()
        cls.addClassCleanup(auth.tearDownClass)
        cls.cashier, cls.manager, cls.supervisor = auth.cashier, auth.manager_a, auth.manager_b
        cls.company, cls.branch, cls.other_company = auth.company_a, auth.branch_a, auth.company_b
        cls.profile, cls.foreign = auth.profile_a, auth.profile_b
        cls.prefix = "Meal-" + auth.suffix
        # The cashiers ring and submit sales, and can remove a benefit at this test outlet.
        frappe.get_doc("User", cls.cashier).add_roles("Sales User", "Accounts User")
        profile = frappe.get_doc("POS Profile", cls.profile)
        price_list = record("Price List", price_list_name=cls.prefix, currency=profile.currency, selling=1, enabled=1)
        auth.created.append(("Price List", price_list.name))
        profile.selling_price_list = price_list.name
        for role in ("URY Cashier", "URY Manager"):
            profile.append("role_allowed_for_billing", dict(role=role))
        for manager in (cls.manager, cls.supervisor):
            profile.append("applicable_for_users", dict(user=manager))
        profile.save()
        record("POS Privilege Rule", company=cls.company, pos_profile=cls.profile, privilege="discount_remove",
               role="URY Cashier", may_perform=1)
        from ury.ury_pos import override
        for manager in (cls.manager, cls.supervisor):
            frappe.set_user(manager)
            override.set_my_pin(f"Pass-{auth.suffix}!", "2580")
        frappe.set_user("Administrator")
        frappe.db.commit()

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(self.reset_site)
        self.till = frappe.get_doc("POS Profile", self.profile)
        self.mop = self.till.payments[0].mode_of_payment
        year = getdate().year
        if not frappe.db.exists("Fiscal Year", {"year_start_date": ["<=", today()], "year_end_date": [">=", today()]}):
            record("Fiscal Year", year=str(year), year_start_date=f"{year}-01-01", year_end_date=f"{year}-12-31")
        if not frappe.db.exists("Gender", "Other"):
            record("Gender", gender="Other")
        # Only the sale is under test. Seed an already-open till for today's posting date.
        shift = frappe.get_doc(dict(doctype="POS Opening Entry", name=self.prefix, company=self.company,
                                    pos_profile=self.profile, branch=self.branch, user=self.cashier,
                                    docstatus=1, status="Open", period_start_date=today(), posting_date=today()))
        shift.db_insert()
        self.guest = record("Customer", customer_name=self.prefix, customer_group="Individual",
                            territory="All Territories", customer_type="Individual").name
        self.colleague = self.employee("Colleague")
        self.items = []
        for label, group, price in (("Special", "Services", 220), ("Meal", "Services", 300), ("Wine", "Products", 60)):
            code = self.prefix + label
            record("Item", item_code=code, item_name=code, item_group=group, is_stock_item=0, stock_uom="Nos")
            record("Item Price", item_code=code, price_list=self.till.selling_price_list, price_list_rate=price)
            self.items.append(code)
        self.rule = self.pricing_rule(self.items[0], 60)
        self.policy = record("Staff Discount Policy", policy_name=self.prefix, enabled=1, apply_at_pos=1,
                             applies_to="All Active Employees", branch=self.branch, discount_percentage=30,
                             eligible_item_groups=[dict(item_group="Products", excluded=1)])
        if self.policy.meta.has_field("workflow_state"):
            self.policy.db_set("workflow_state", "Approved")
        frappe.set_user(self.cashier)

    def reset_site(self):
        frappe.set_user("Administrator")
        frappe.db.rollback()
        frappe.clear_cache(user=self.cashier)

    def employee(self, label, user=None, company=None):
        return record("Employee", first_name=self.prefix + label, gender="Other", date_of_birth="1990-01-01",
                      date_of_joining="2020-01-01", company=company or self.company, user_id=user,
                      create_user_permission=int(bool(user))).name

    def restrict_cashier(self):
        frappe.set_user("Administrator")
        employee = self.employee("Cashier", self.cashier)
        self.assertTrue(frappe.db.exists("User Permission", dict(user=self.cashier, allow="Employee", for_value=employee)))
        frappe.set_user(self.cashier)
        return employee

    def pricing_rule(self, code, pct):
        return record("Pricing Rule", title=code, apply_on="Item Code", items=[dict(item_code=code)],
                      selling=1, company=self.company, currency=self.till.currency, for_price_list=self.till.selling_price_list,
                      price_or_product_discount="Price", rate_or_discount="Discount Percentage", discount_percentage=pct).name

    def sale(self):
        doc = frappe.new_doc("POS Invoice")
        doc.update(dict(pos_profile=self.profile, company=self.company, branch=self.branch,
                        customer=self.guest, is_pos=1, update_stock=0, waiter=self.cashier,
                        selling_price_list=self.till.selling_price_list, currency=self.till.currency))
        for code, price in zip(self.items, (220, 300, 60)):
            doc.append("items", dict(item_code=code, qty=1, rate=price, price_list_rate=price, warehouse=self.till.warehouse))
        doc.append("payments", dict(mode_of_payment=self.mop, amount=0))
        doc.insert()
        return doc

    def test_new_sale_with_employee_user_permission(self):
        self.restrict_cashier()
        self.assertFalse(frappe.new_doc("POS Invoice").custom_staff_beneficiary)
        self.assertFalse(self.sale().reload().custom_staff_beneficiary)

    def test_colleague_check_permissions_and_remove(self):
        from ury.ury_pos import staff_discount as staff
        doc = self.sale()
        self.restrict_cashier()
        staff.apply_staff_discount(doc.name, self.colleague)
        doc.reload()
        doc.check_permission("read")
        doc.save()
        self.assertEqual(doc.custom_staff_beneficiary, self.colleague)
        remove_check_discount(doc.name, self.profile)
        doc.reload()
        self.assertFalse(doc.custom_staff_beneficiary)
        self.assertFalse(doc.staff_discount_policy)
        self.assertEqual(doc.custom_staff_discount_amount, 0)
        self.assertEqual(doc.items[1].rate, 300)
        staff.apply_staff_discount(doc.name, self.colleague)
        doc.reload()
        doc.payments[0].amount = doc.grand_total
        doc.save()
        doc.submit()
        self.assertEqual(doc.reload().docstatus, 1)

    def test_best_offer_through_submit(self):
        from ury.ury_pos import staff_discount as staff
        doc = self.sale()
        self.assertEqual(doc.items[0].rate, 88)
        preview = staff.preview_staff_discount(doc.name, self.colleague)
        self.assertEqual(preview.policy, self.policy.name)
        self.assertEqual([r["staff_discount_amount"] for r in preview.lines], [0, 90, 0])
        self.assertTrue(preview.lines[0]["kept_better_offer"])
        self.assertTrue(preview.lines[2]["excluded"])
        expected = doc.grand_total - preview.proposed_discount
        staff.apply_staff_discount(doc.name, self.colleague)
        for submit in (False, True):
            doc.reload()
            if submit:
                doc.payments[0].amount = expected
                doc.submit()
                doc.reload()
            self.assertEqual(doc.items[0].rate, 88)
            self.assertIn(self.rule, json.loads(doc.items[0].pricing_rules))
            self.assertEqual(doc.items[0].discount_percentage, 60)
            self.assertEqual(doc.items[0].discount_amount, 132)
            self.assertEqual([r.rate for r in doc.items], [88, 210, 60])
            self.assertEqual(doc.custom_staff_discount_amount, 90)
            self.assertEqual(doc.grand_total, expected)
        self.policy.db_set("period_cap", 120)
        following = self.sale()
        next_preview = staff.preview_staff_discount(following.name, self.colleague)
        self.assertEqual((next_preview.used_in_period, next_preview.remaining_cap), (90, 30))
        self.assertTrue(next_preview.would_exceed_cap)
        with self.assertRaisesRegex(frappe.ValidationError, "30"):
            staff.apply_staff_discount(following.name, self.colleague)

    def test_short_search(self):
        from ury.ury_pos import staff_discount as staff
        for short in ("", " ", "a"):
            with self.subTest(query=short):
                self.assertEqual(staff.search_staff_beneficiaries(self.profile, short), [])

    def test_search_literal_matches(self):
        from ury.ury_pos import staff_discount as staff
        frappe.set_user("Administrator")
        literal = self.employee("_50%")
        self.employee("A50%")
        self.employee("_50X")
        inactive = self.employee("_50%Inactive")
        frappe.db.set_value("Employee", inactive, "status", "Inactive")
        self.employee("_50%Foreign", company=self.other_company)
        frappe.set_user(self.cashier)
        found = staff.search_staff_beneficiaries(self.profile, "_50%")
        self.assertEqual([row["employee"] for row in found], [literal])
        self.assertTrue({"employee", "employee_name"} <= found[0].keys())

        self.assertEqual(staff.search_staff_beneficiaries(self.profile, literal)[0]["employee"], literal)

    def test_search_minimal_fields_and_constant_query_count(self):
        from ury.ury_pos import staff_discount as staff
        frappe.set_user("Administrator")
        for i in range(4):
            self.employee("Query" + str(i))
        frappe.set_user(self.cashier)
        def search(query):
            staff.search_staff_beneficiaries(self.profile, query)  # warm outlet metadata
            with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
                rows = staff.search_staff_beneficiaries(self.profile, query)
            return rows, sql.call_count
        one, single_cost = search(self.prefix + "Query0")
        many, batch_cost = search(self.prefix + "Query")
        self.assertEqual((len(one), len(many)), (1, 4))
        with self.subTest("no per-employee queries"):
            self.assertLessEqual(batch_cost, single_cost + 1)
        with self.subTest("no cap disclosure"):
            self.assertFalse(set(many[0]) & {"remaining_period_cap", "per_transaction_cap", "period_cap", "user_id"})

    def test_outlet_employee_and_check_scope(self):
        from ury.ury_pos import staff_discount as staff
        doc = self.sale()
        frappe.set_user("Administrator")
        foreign_emp = self.employee("Foreign", company=self.other_company)
        inactive_emp = self.employee("Inactive")
        frappe.db.set_value("Employee", inactive_emp, "status", "Inactive")
        frappe.set_user(self.cashier)
        for employee in (foreign_emp, inactive_emp):
            for operation in (staff.preview_staff_discount, staff.apply_staff_discount):
                with self.subTest(employee=employee, api=operation.__name__):
                    with self.assertRaises(frappe.PermissionError):
                        operation(doc.name, employee)
        frappe.db.set_value("POS Invoice", doc.name, "branch", "Different branch")
        with self.assertRaisesRegex(frappe.PermissionError, "own outlet"):
            staff.apply_staff_discount(doc.name, self.colleague)
        frappe.db.set_value("POS Invoice", doc.name, "branch", self.branch)
        frappe.db.set_value("POS Invoice", doc.name, "pos_profile", self.foreign)
        with self.assertRaisesRegex(frappe.PermissionError, "OUTLET-FORBIDDEN"):
            staff.apply_staff_discount(doc.name, self.colleague)

    def test_access_draft_and_tender(self):
        from ury.ury_pos import staff_discount as staff
        doc = self.sale()
        with self.assertRaises(frappe.PermissionError):
            staff.search_staff_beneficiaries(self.foreign, "xx")
        with self.assertRaises(frappe.PermissionError):
            staff.preview_staff_discount(doc.name, self.colleague, self.foreign)
        frappe.db.set_value("Sales Invoice Payment", doc.payments[0].name, dict(amount=10, custom_tender_received=1))
        with self.assertRaisesRegex(frappe.ValidationError, "received tenders"):
            staff.apply_staff_discount(doc.name, self.colleague)
        frappe.db.set_value("POS Invoice", doc.name, "docstatus", 1)
        for operation in (staff.preview_staff_discount, staff.apply_staff_discount):
            with self.assertRaisesRegex(frappe.ValidationError, "open sale"):
                operation(doc.name, self.colleague)

    def test_translated_refusals(self):
        from ury.ury_pos import staff_discount as staff
        doc = self.sale()
        self.policy.db_set("per_transaction_cap", 20)
        with patch.object(frappe, "_", wraps=frappe._) as translate:
            preview = staff.preview_staff_discount(doc.name, self.colleague)
        self.assertTrue(any("allowance" in str(call.args[0]) for call in translate.call_args_list))
        self.assertIn("20", preview.refusal_message)

    def test_caps(self):
        from ury.ury_pos import staff_discount as staff
        doc = self.sale()
        for field in ("per_transaction_cap", "period_cap"):
            self.policy.db_set(field, 75)
            preview = staff.preview_staff_discount(doc.name, self.colleague)
            self.assertEqual(preview.proposed_discount, 90)
            self.assertTrue(preview.would_exceed_cap)
            self.assertEqual(preview[field if field == "per_transaction_cap" else "remaining_cap"], 75)
            with self.assertRaisesRegex(frappe.ValidationError, "75"):
                staff.apply_staff_discount(doc.name, self.colleague)
            self.assertFalse(doc.reload().custom_staff_beneficiary)
            self.policy.db_set(field, 0)

    def test_independent_manager_pin(self):
        from ury.ury_pos import override, staff_discount as staff
        frappe.set_user("Administrator")
        beneficiary = self.employee("Manager", self.manager)
        for actor in ("cashier", "waiter", "owner", "session"):
            with self.subTest(actor=actor):
                frappe.set_user(self.cashier)
                doc = self.sale()
                if actor == "session":
                    frappe.set_user(self.manager)
                else:
                    frappe.db.set_value("POS Invoice", doc.name, actor, self.manager)
                preview = staff.preview_staff_discount(doc.name, beneficiary)
                self.assertTrue(preview.requires_self_pin)
                with self.assertRaisesRegex(frappe.PermissionError, "POS-AUTH-REQUIRED"):
                    staff.apply_staff_discount(doc.name, beneficiary)
                claim = dict(action="staff_discount_self", invoice=doc.name, pos_profile=self.profile,
                             policy=preview.policy, employee=beneficiary, discount_amount=90, reason="Other: Staff meal")
                args = (self.profile, claim["action"])
                with self.assertRaisesRegex(frappe.PermissionError, "POS-AUTH-SELF"):
                    token = override.authorise(*args, self.manager, "2580", "POS Invoice", doc.name, claim)["token"]
                    staff.apply_staff_discount(doc.name, beneficiary, token, claim["reason"])
                token = override.authorise(*args, self.supervisor, "2580", "POS Invoice", doc.name, claim)["token"]
                staff.apply_staff_discount(doc.name, beneficiary, token, claim["reason"])
                self.assertEqual(doc.reload().custom_staff_discount_amount, 90)
                frappe.set_user(self.cashier)
                if actor != "session":
                    frappe.db.set_value("POS Invoice", doc.name, actor, self.cashier)

    def test_nonself_beneficiary_cannot_approve(self):
        from ury.ury_pos import override, staff_discount as staff
        doc = self.sale()
        frappe.set_user("Administrator")
        beneficiary = self.employee("Manager", self.manager)
        record("POS Privilege Rule", company=self.company, pos_profile=self.profile, privilege="staff_discount",
               role="URY Cashier", may_perform=0)
        frappe.set_user(self.cashier)
        preview = staff.preview_staff_discount(doc.name, beneficiary)
        self.assertFalse(preview.requires_self_pin)
        with self.assertRaisesRegex(frappe.PermissionError, "POS-AUTH-REQUIRED"):
            staff.apply_staff_discount(doc.name, beneficiary)
        claim = dict(action="staff_discount", pos_profile=self.profile, invoice=doc.name,
                     employee=beneficiary, policy=self.policy.name, discount_amount=90)
        token = override.authorise(self.profile, "staff_discount", self.manager, "2580", "POS Invoice", doc.name, claim)
        with self.assertRaisesRegex(frappe.PermissionError, "POS-AUTH-SELF"):
            staff.apply_staff_discount(doc.name, beneficiary, token["token"])

    def test_restoring_weaker_offer_and_stripping_manual_discounts(self):
        from ury.ury_pos import staff_discount as staff
        frappe.set_user("Administrator")
        weaker = self.pricing_rule(self.items[1], 10)
        frappe.set_user(self.cashier)
        doc = self.sale()
        self.assertEqual(doc.items[1].rate, 270)
        # Existing draft carries a manual/header adjustment and a coupon from a prior promotion.
        frappe.db.set_value("POS Invoice", doc.name, dict(additional_discount_percentage=5, discount_amount=10, coupon_code="OLD"))
        frappe.db.set_value("POS Invoice Item", doc.items[2].name, dict(rate=50, discount_amount=10))
        staff.apply_staff_discount(doc.name, self.colleague)
        doc.reload()
        self.assertFalse(doc.coupon_code)
        self.assertEqual((doc.additional_discount_percentage, doc.discount_amount), (0, 0))
        self.assertEqual([r.rate for r in doc.items], [88, 210, 60])
        remove_check_discount(doc.name, self.profile)
        doc.reload()
        self.assertEqual(doc.items[1].rate, 270)
        self.assertIn(weaker, json.loads(doc.items[1].pricing_rules))

    def test_direct_staff_mutations_require_authorization(self):
        from ury.ury_pos.discount import validate_pos_discount
        doc = self.sale()
        def validate(before):
            with patch.object(doc, "get_doc_before_save", return_value=before):
                validate_pos_discount(doc)

        before = frappe.get_doc("POS Invoice", doc.name)
        doc.custom_staff_beneficiary = self.colleague
        with self.subTest(guard="Apply the benefit"), self.assertRaisesRegex(frappe.PermissionError, "Apply the benefit"):
            validate(before)
        before.custom_staff_beneficiary = self.colleague
        before.staff_discount_policy = doc.staff_discount_policy = self.policy.name
        doc.custom_staff_beneficiary = None
        with self.subTest(guard="Use Remove discount"), self.assertRaisesRegex(frappe.PermissionError, "Use Remove discount"):
            validate(before)
        doc.custom_staff_beneficiary = self.colleague
        doc.discount_amount = 10
        with self.subTest(guard="Reapply the benefit"), self.assertRaisesRegex(frappe.PermissionError, "Reapply the benefit"):
            validate(before)
        doc.custom_staff_beneficiary = before.custom_staff_beneficiary = None
        doc.custom_discount_reason = "Staff"
        with patch("ury.ury.doctype.staff_discount_policy.staff_discount_policy.customer_employee", return_value=self.colleague):
            with self.subTest(guard="Choose the beneficiary"), self.assertRaisesRegex(frappe.PermissionError, "Choose the beneficiary"):
                validate(before)

    def test_excluded_group_offer_is_restored_only_on_remove(self):
        from ury.ury_pos import staff_discount as staff
        frappe.set_user("Administrator")
        wine_offer = self.pricing_rule(self.items[2], 15)
        frappe.set_user(self.cashier)
        doc = self.sale()
        self.assertEqual(doc.items[2].rate, 51)
        line = staff.preview_staff_discount(doc.name, self.colleague).lines[2]
        self.assertTrue(line["excluded"])
        self.assertFalse(line["kept_better_offer"])
        staff.apply_staff_discount(doc.name, self.colleague)
        wine = doc.reload().items[2]
        self.assertEqual((wine.rate, wine.discount_percentage, wine.discount_amount), (60, 0, 0))
        remove_check_discount(doc.name, self.profile)
        wine = doc.reload().items[2]
        self.assertEqual(wine.rate, 51)
        self.assertIn(wine_offer, json.loads(wine.pricing_rules))

    def test_check_actor_distinct_from_beneficiary_cannot_approve(self):
        from ury.ury_pos import override, staff_discount as staff
        frappe.set_user("Administrator")
        employee = self.employee("Manager", self.manager)
        frappe.set_user(self.cashier)
        doc = self.sale()
        frappe.db.set_value("POS Invoice", doc.name, {"waiter": self.manager, "cashier": self.supervisor})
        claim = dict(action="staff_discount_self", invoice=doc.name, pos_profile=self.profile,
                     policy=self.policy.name, employee=employee, discount_amount=90, reason="Other: Meal")
        token = override.authorise(self.profile, claim["action"], self.supervisor, "2580",
                                   "POS Invoice", doc.name, claim)["token"]
        with self.assertRaisesRegex(frappe.PermissionError, "POS-AUTH-SELF"):
            staff.apply_staff_discount(doc.name, employee, token, claim["reason"])
        self.assertFalse(doc.reload().custom_staff_beneficiary)

    def test_free_text_self_approval_on_site_without_pos_reasons(self):
        from ury.ury_pos import override, staff_discount as staff
        frappe.set_user("Administrator")
        employee = self.employee("Manager", self.manager)
        frappe.db.set_value("POS Reason", {"disabled": 0}, "disabled", 1)
        frappe.set_user(self.cashier)
        doc = self.sale()
        frappe.db.set_value("POS Invoice", doc.name, "waiter", self.manager)
        self.assertEqual(override.list_reasons("staff_discount_self"), [])
        reason = "Evening shift meal"
        claim = dict(action="staff_discount_self", invoice=doc.name, pos_profile=self.profile,
                     policy=self.policy.name, employee=employee, discount_amount=90, reason=reason)
        token = override.authorise(self.profile, claim["action"], self.supervisor, "2580",
                                   "POS Invoice", doc.name, claim)["token"]
        staff.apply_staff_discount(doc.name, employee, token, reason)
        self.assertEqual(doc.reload().custom_staff_discount_amount, 90)

    def test_manager_employee_permission_does_not_select_policy_exception(self):
        frappe.set_user("Administrator")
        manager_emp = self.employee("Manager", self.manager)
        self.assertTrue(frappe.db.exists("User Permission", dict(user=self.manager, allow="Employee", for_value=manager_emp)))
        frappe.set_user(self.manager)
        exception = frappe.new_doc("Staff Discount Policy Exception", parent_doc=self.policy, parentfield="exceptions")
        self.assertFalse(exception.employee)
