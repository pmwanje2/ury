from datetime import date, timedelta

import frappe
from frappe.model.document import Document
from frappe.utils import flt, getdate, today


class StaffDiscountPolicy(Document):
    def validate(self):
        if self.applies_to == "Role":
            frappe.throw("Choose an employee eligibility target for this policy.")
        for row in self.exceptions:
            if row.valid_from and row.valid_to and getdate(row.valid_to) < getdate(row.valid_from):
                frappe.throw("Exception end date must be on or after its start date.")


def _valid(row, day):
    return ((not row.valid_from or getdate(row.valid_from) <= day)
            and (not row.valid_to or getdate(row.valid_to) >= day))


def customer_employee(customer):
    if customer:
        meta = frappe.get_meta("Customer")
        for field in ("custom_retail_employee", "custom_employee"):
            if meta.has_field(field):
                employee = frappe.db.get_value("Customer", customer, field)
                if employee:
                    return employee


def customer_link_fields():
    meta = frappe.get_meta("Customer")
    return [field for field in ("custom_retail_employee", "custom_employee") if meta.has_field(field)]


def linked_customer(employee):
    for field in customer_link_fields():
        for name in frappe.get_all("Customer", filters={field: employee}, pluck="name", order_by="name asc"):
            if customer_employee(name) == employee:
                return name


def _eligible(policy, employee, customer, day, customer_groups=None):
    if policy.exclude_probation:
        confirmation = employee.get("final_confirmation_date")
        joined = employee.get("date_of_joining")
        if confirmation:
            if getdate(confirmation) > day:
                return False
        elif not joined or getdate(joined) + timedelta(days=int(policy.probation_days or 0)) > day:
            return False

    if policy.applies_to == "Customer Group":
        if customer_groups is not None:
            return bool(policy.customer_group) and customer_groups.get(employee.name) == policy.customer_group
        return (bool(policy.customer_group) and customer_employee(customer) == employee.name
                and frappe.db.get_value("Customer", customer, "customer_group") == policy.customer_group)
    targets = {"Department": ("department", "employee_group"), "Employee Group": ("department", "employee_group"),
               "Employment Type": ("employment_type", "employment_type"), "Grade": ("grade", "grade")}
    if policy.applies_to in targets:
        field, target = targets[policy.applies_to]
        return bool(policy.get(target)) and employee.get(field) == policy.get(target)
    return policy.applies_to == "All Active Employees"


def item_rates(policy, groups):
    """An excluded ancestor blocks its entire subtree. A zero rate on the nearest rule inherits the policy rate."""
    rules = policy.get("eligible_item_groups") or []
    default = flt(policy.get("discount_percentage"))
    if not rules:
        return {group: default for group in groups}
    names = {r.item_group for r in rules} | {g for g in groups if g}
    bounds = {r.name: r for r in frappe.get_all("Item Group", filters={"name": ["in", list(names)]},
                                                fields=["name", "lft", "rgt"])}
    result = {}
    for group in groups:
        node = bounds.get(group)
        matches = [r for r in rules if node and r.item_group in bounds
                   and bounds[r.item_group].lft <= node.lft and node.rgt <= bounds[r.item_group].rgt]
        if any(r.excluded for r in matches):
            result[group] = None
        elif matches:
            rule = max(matches, key=lambda r: bounds[r.item_group].lft)
            result[group] = flt(rule.discount_percentage) or default
        else:
            result[group] = None if any(not r.excluded for r in rules) else default
    return result


def outlet_policies(branch):
    filters = {"enabled": 1, "apply_at_pos": 1}
    if frappe.get_meta("Staff Discount Policy").has_field("workflow_state"):
        filters["workflow_state"] = "Approved"
    for name in frappe.get_all("Staff Discount Policy", filters=filters, pluck="name"):
        policy = frappe.get_doc("Staff Discount Policy", name)
        if not policy.branch or policy.branch == branch:
            yield policy


def resolve_policy(customer, employee, branch, item_group, business_date, candidates=None):
    employee = employee or customer_employee(customer)
    if not employee:
        return
    beneficiary = frappe.get_doc("Employee", employee)
    candidates = outlet_policies(branch) if candidates is None else candidates
    return policy_for_employee(beneficiary, customer, item_group, business_date, candidates)


def policy_for_employee(beneficiary, customer, item_group, business_date, candidates, customer_groups=None):
    """Select from outlet policies using an already-loaded employee and optional batched customer groups."""
    if beneficiary.status != "Active":
        return
    day = getdate(business_date or today())
    matches = []
    for policy in candidates:
        if not _valid(policy, day):
            continue
        if _eligible(policy, beneficiary, customer, day, customer_groups):
            matches.append(policy)
    if not matches:
        return
    policy = max(matches, key=lambda p: (bool(p.branch), getdate(p.valid_from) if p.valid_from else date.min, p.name))
    if item_group and item_rates(policy, [item_group])[item_group] is None:
        return
    result = policy.as_dict()
    for row in policy.exceptions or []:
        if row.employee != beneficiary.name or not _valid(row, day):
            continue
        if row.action == "Exclude":
            return
        if row.action == "Override Cap":
            for field in ("per_transaction_cap", "period_cap"):
                override = flt(row.get("override_" + field))
                if override > 0:
                    result[field] = override
    return result


@frappe.whitelist()
def get_applicable_policy(customer=None, employee=None, branch=None, item_group=None, business_date=None):
    if not frappe.has_permission("Staff Discount Policy", "read"):
        frappe.throw("Staff Discount Policy read permission required.", frappe.PermissionError)
    return resolve_policy(customer, employee, branch, item_group, business_date)
