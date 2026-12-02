"""Staff meal benefits on draft POS checks."""
import frappe
from erpnext.accounts.doctype.pricing_rule.utils import get_applied_pricing_rules
from frappe.utils import cint, flt, today

from ury.brand import coded_message
from ury.ury.doctype.staff_discount_policy import staff_discount_policy as policies
from ury.ury.hooks import ury_pos_invoice as invoices
from ury.ury_pos import discount, override
from ury.ury_pos.outlet_context import assert_outlet_access


def _allowance(policy, doc, employee):
    tracked = policy and policy.period in ("Daily", "Weekly", "Monthly")
    used = max(0, invoices._period_usage(policy, doc, employee, lock=False)) if tracked else 0
    cap = flt(policy.period_cap) if tracked else 0
    return used, max(0, round(cap - used, invoices._precision(doc))) if cap else None


@frappe.whitelist(methods=["GET"])
def search_staff_beneficiaries(pos_profile, query="", limit=20):
    outlet = assert_outlet_access(pos_profile)
    query = str(query or "").strip()
    if len(query) < 2:
        return []
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    employee = frappe.qb.DocType("Employee")
    customer = frappe.qb.DocType("Customer")
    matches = employee.name.like(pattern) | employee.employee_name.like(pattern)
    links = policies.customer_link_fields()
    for index, field in enumerate(links):
        linked_ids = frappe.qb.from_(customer).select(customer[field]).where(customer.name.like(pattern))
        for preferred in links[:index]:
            linked_ids = linked_ids.where(customer[preferred].isnull() | (customer[preferred] == ""))
        matches |= employee.name.isin(linked_ids)

    # HRMS supplies grade and employment_type on sites that install it.
    meta = frappe.get_meta("Employee")
    eligibility_columns = [
        employee[field] for field in ("grade", "employment_type", "date_of_joining", "final_confirmation_date")
        if meta.has_field(field)
    ]
    employees = (
        frappe.qb.from_(employee)
        .select(employee.name, employee.employee_name, employee.department, employee.user_id,
                employee.status, *eligibility_columns)
        .where((employee.company == outlet["company"]) & (employee.status == "Active") & matches)
        .orderby(employee.employee_name, employee.name)
        .limit(max(1, min(cint(limit), 50)))
        .run(as_dict=True)
    )
    if not employees:
        return []

    ids = [emp.name for emp in employees]
    customers = {}
    if links:
        rows = frappe.get_all(
            "Customer", or_filters=[[field, "in", ids] for field in links],
            fields=["name", "customer_group", *links], order_by="name asc",
        )
        # Prefer the same field and first customer as linked_customer().
        for index, field in enumerate(links):
            for row in rows:
                if row[field] in ids and not any(row[preferred] for preferred in links[:index]):
                    customers.setdefault(row[field], row)
    groups = {emp: row.customer_group for emp, row in customers.items()}
    candidates = list(policies.outlet_policies(outlet["branch"]))
    day = outlet.get("open_business_date") or today()
    result = []
    for emp in employees:
        customer = customers.get(emp.name)
        customer_name = customer.name if customer else None
        policy = policies.policy_for_employee(emp, customer_name, None, day, candidates, groups)
        result.append(dict(
            employee=emp.name, employee_name=emp.employee_name, department=emp.department,
            customer=customer_name, has_policy=bool(policy), policy_name=policy.policy_name if policy else None,
            currency=outlet.get("currency"), period=policy.period if policy else None,
            requires_self_pin=bool(emp.user_id and emp.user_id.casefold() == frappe.session.user.casefold()),
        ))
    return result


def reconcile_staff_order_edit(doc, previous_rows, previous_by_key):
    """Carry the approved unit prices across a sync rebuild of the same basket.
    A different basket must be priced from scratch before native validation.
    """
    matches = [
        (row, previous_rows.get(row.name) or previous_by_key.get(row.get("reservation_line_key")))
        for row in doc.items
    ]
    unchanged = (
        doc.get("staff_discount_policy") and flt(doc.get("custom_staff_discount_amount")) > 0
        and len(matches) == len(previous_rows)
        and {old.name for _, old in matches if old} == set(previous_rows)
        and all(row.item_code == old.item_code and flt(row.qty) == flt(old.qty)
                and flt(row.price_list_rate) == flt(old.price_list_rate) for row, old in matches)
    )
    for row, old in matches:
        if (not old or old.item_code != row.item_code or not flt(old.discount_amount)
                or discount._is_auto_pricing_rule_row(old)):
            continue
        if unchanged:
            # sync_order may receive a reservation line key instead of a child name.
            row.name = old.name
            row.uom = old.uom
            row.rate = old.rate
            row.discount_percentage = old.discount_percentage
            row.discount_amount = old.discount_amount
        else:
            row.rate = row.price_list_rate
            row.discount_amount = row.discount_percentage = row.mapped_additional_discount_amount = 0

    if unchanged:
        return False

    doc.custom_staff_beneficiary = doc.staff_discount_policy = None
    doc.custom_staff_discount_amount = 0
    doc.ignore_pricing_rule = 0
    discount._write_discount_audit_fields(doc)
    return True


def _load(invoice, pos_profile=None, write=False):
    doc = frappe.get_doc("POS Invoice", invoice, for_update=write)
    outlet = assert_outlet_access(pos_profile or doc.pos_profile)
    doc.check_permission("write" if write else "read")
    from ury.ury.doctype.ury_order.ury_order import _enforce_order_access
    _enforce_order_access(doc, doc.pos_profile)
    if (outlet["pos_profile"] != doc.pos_profile or outlet["company"] != doc.company
            or (doc.get("branch") and doc.branch != outlet["branch"])):
        frappe.throw(frappe._("Use the check’s own outlet."), frappe.PermissionError)
    if doc.docstatus != 0 or doc.is_return:
        frappe.throw(frappe._("Staff discounts require an open sale."))
    return doc, outlet


def _actors(doc):
    return {user.casefold() for user in (frappe.session.user, doc.get("cashier"), doc.get("waiter"), doc.owner) if user}


def _offers(doc, policy):
    items = doc.get("items") or []
    groups = [frappe.get_cached_value("Item", item.item_code, "item_group") for item in items]
    rates = policies.item_rates(policy, set(groups))
    lines = []
    for item, group in zip(items, groups):
        price = flt(item.price_list_rate or item.rate)
        eligible_qty = 0 if item.get("is_disposable") else max(0, flt(item.qty))
        basis = invoices._tax_basis(doc, item)
        multiplier = eligible_qty * basis.gross / basis.printed
        pct = rates[group] if eligible_qty else None
        if policy.discount_type == "Amount" and pct is not None:
            pct = 100
        unit = price * min(100, max(0, flt(pct))) / 100
        lines.append(dict(row=item.name, item_name=item.item_name or item.item_code, item_group=group, excluded=pct is None, percentage=pct,
                          price=price, unit=unit, multiplier=multiplier, kept_better_offer=False))
    capacity = sum(line["unit"] * line["multiplier"] for line in lines)
    factor = min(1, flt(policy.discount_amount) / capacity) if policy.discount_type == "Amount" and capacity else 1
    for item, line in zip(items, lines):
        precision = item.precision("discount_amount")
        target = line["unit"] * factor
        unit = flt(target, precision)
        # Multiple units can amplify a rounded unit price beyond the row allowance.
        if round(unit * line["multiplier"], invoices._precision(doc)) > round(target * line["multiplier"], invoices._precision(doc)):
            unit = flt(unit - 10 ** -precision, precision)
        auto = discount._is_auto_pricing_rule_row(item)
        if auto:
            auto = not any(frappe.get_cached_value("Pricing Rule", rule, "coupon_code_based")
                           for rule in get_applied_pricing_rules(item.pricing_rules))
        line["automatic"] = auto
        line["kept_better_offer"] = auto and line["price"] - flt(item.rate) >= unit - 1e-9
        line["unit"] = 0 if line["kept_better_offer"] else unit
        line["staff_discount_amount"] = line["unit"] * line["multiplier"]
        if policy.discount_type == "Amount":
            line["percentage"] = round(100 * line["unit"] / line["price"], 2) if line["price"] else 0
    return lines


def _preview(doc, outlet, employee):
    employee = invoices.canonical_staff_beneficiary(employee)
    emp = frappe.get_doc("Employee", employee)
    if emp.status != "Active" or emp.company != outlet["company"]:
        frappe.throw(frappe._("Choose an active employee in this outlet’s company."), frappe.PermissionError)
    customer = doc.customer if policies.customer_employee(doc.customer) == employee else policies.linked_customer(employee)
    policy = policies.resolve_policy(customer, employee, outlet["branch"], None,
                                     doc.get("custom_business_date") or doc.posting_date)
    if doc.get("staff_discount_policy"):
        discount.restore_replaced_staff_offers(doc)
    lines = _offers(doc, policy) if policy else []
    total = round(sum(line["staff_discount_amount"] for line in lines), invoices._precision(doc))
    used, remaining = _allowance(policy, doc, employee)
    cap = flt(policy.per_transaction_cap) if policy else 0
    exceeded = bool(cap and total > cap or remaining is not None and total > remaining)
    refusal = None
    if not policy:
        refusal = frappe._("No approved staff policy applies to this employee on the business date.")
    elif exceeded:
        available = min(v for v in (cap or None, remaining) if v is not None)
        refusal = frappe._("Remaining staff discount allowance is {0} {1}.").format(available, doc.currency)
    elif not total:
        refusal = frappe._("No eligible staff discount on this check.")
    elif discount._received_tender_total(doc):
        refusal = frappe._("This check already has received tenders.")
    return frappe._dict(policy=policy.name if policy else None, policy_name=policy.policy_name if policy else None,
                        beneficiary=employee, currency=doc.currency,
                        lines=lines, used_in_period=used, proposed_discount=total, proposed_discount_total=total,
                        remaining_cap=remaining, remaining_period_cap=remaining, per_transaction_cap=cap,
                        period=policy.period if policy else None, would_exceed_cap=exceeded,
                        requires_self_pin=bool(emp.user_id and emp.user_id.casefold() in _actors(doc)),
                        eligible=not refusal, refusal_message=refusal)


@frappe.whitelist(methods=["GET"])
def preview_staff_discount(invoice, employee, pos_profile=None):
    doc, outlet = _load(invoice, pos_profile)
    return _preview(doc, outlet, employee)


@frappe.whitelist(methods=["POST"])
def apply_staff_discount(invoice, employee, approval_token=None, reason=None):
    doc, outlet = _load(invoice, write=True)
    preview = _preview(doc, outlet, employee)
    if not preview.eligible:
        frappe.throw(preview.refusal_message)
    employee = preview.beneficiary
    user = frappe.db.get_value("Employee", employee, "user_id")
    excluded = {user.casefold()} if user else set()
    actors = _actors(doc)
    self_discount = bool(actors & excluded)
    privilege = "staff_discount_self" if self_discount else "staff_discount"
    amount = preview.proposed_discount
    approval = None
    clean_reason = str(reason or "").strip()
    if approval_token:
        claim = dict(action=privilege, pos_profile=doc.pos_profile, invoice=doc.name, employee=employee,
                     policy=preview.policy, discount_amount=amount)
        if clean_reason or override.requires_reason(doc.pos_profile, privilege):
            claim["reason"] = clean_reason
        approval = override.consume(approval_token, privilege, doc.pos_profile, doc.name, claim,
                                    require_second_person=self_discount,
                                    excluded_approvers=excluded | actors if self_discount else excluded)
    elif self_discount or not override.may_perform(frappe.session.user, doc.pos_profile, privilege,
                                                   amount=discount.company_approval_amount(doc, amount, frappe)):
        frappe.throw(coded_message("POS-AUTH-REQUIRED", frappe._("Manager approval required for this staff discount.")),
                     frappe.PermissionError)
    replaced_offers = {}
    for row, line in zip(doc.get("items"), preview.lines):
        row.mapped_additional_discount_amount = 0
        if line["kept_better_offer"]:
            continue
        if line["automatic"]:
            replaced_offers[row.name] = {field: row.get(field) for field in (
                "item_code", "price_list_rate", "pricing_rules", "rate", "discount_percentage", "discount_amount")}
        row.pricing_rules = ""
        row.discount_percentage = 0
        row.discount_amount = line["unit"]
        row.rate = line["price"] - row.discount_amount
    doc.discount_amount = doc.additional_discount_percentage = 0
    doc.coupon_code = None
    doc.custom_staff_beneficiary = employee
    doc.staff_discount_policy = preview.policy
    doc.custom_staff_discount_amount = amount
    override.mark_verified_approval(doc, privilege, approval)
    discount._write_discount_audit_fields(doc, reason="Staff", note=clean_reason,
                                          approver=approval.approver if approval else None,
                                          replaced_staff_offers=replaced_offers)
    previous_write = frappe.flags.ury_server_discount_write
    frappe.flags.ury_server_discount_write = True
    try:
        doc.save()
    finally:
        frappe.flags.ury_server_discount_write = previous_write
    if doc.custom_staff_discount_amount != amount:
        frappe.throw(frappe._("The staff discount changed during pricing. Preview this check again."))
    return dict(discount._compute_manual_discount_summary(doc, invoices._precision(doc)), coupon_code=None,
                staff_discount_policy=preview.policy, custom_staff_discount_amount=amount, beneficiary=employee,
                additional_discount_percentage=doc.additional_discount_percentage)
