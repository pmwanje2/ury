import json
from typing import NamedTuple

import frappe
from datetime import datetime
from frappe.utils import now_datetime, get_time, now, flt, getdate, get_first_day, get_last_day, get_datetime
from ury.brand import coded_message
from ury.ury.doctype.ury_order.ury_order import release_merge_cluster_tables

try:
    from ury.ury_pos.discount import prorate_return_discount, validate_pos_discount
except ImportError:  # pragma: no cover - partial frappe.utils stubs in unrelated unit tests
    def prorate_return_discount(doc, method=None):
        from ury.ury_pos.discount import prorate_return_discount as _prorate_return_discount

        return _prorate_return_discount(doc, method)

    def validate_pos_discount(doc, method=None):
        from ury.ury_pos.discount import validate_pos_discount as _validate_pos_discount

        return _validate_pos_discount(doc, method)

try:
    from ury.ury_pos.pricing_actions import (
        prorate_return_service_charge,
        sync_service_charge_on_before_validate,
    )
except ImportError:  # pragma: no cover - partial frappe stubs in unrelated unit tests
    def prorate_return_service_charge(doc, *, recalc=True):
        return None

    def sync_service_charge_on_before_validate(doc):
        return None


def before_insert(doc, method):
    order_type_update(doc, method)
    pos_invoice_naming(doc, method)
    restrict_existing_order(doc, method)


def before_validate(doc, method=None):
    validate_configured_covers(doc)
    prorate_return_discount(doc, method)
    enforce_authoritative_outlet_time(doc, method)
    if getattr(doc, "is_return", 0) or (callable(getattr(doc, "get", None)) and doc.get("is_return")):
        prorate_return_service_charge(doc)
    else:
        sync_service_charge_on_before_validate(doc)
    prepare_staff_discount_allocation(doc)


def validate_configured_covers(doc):
    # Preview documents and non-restaurant invoices need no extra cover policy.
    if not hasattr(doc, "get_doc_before_save") or not doc.get("order_type") or doc.get("is_return"):
        return

    from ury.ury_pos.covers import normalize_covers, parse_covers

    value = doc.get("no_of_pax")
    if getattr(getattr(doc, "flags", None), "ury_covers_conserved", False) is True:
        pax = parse_covers(value)
        if pax is None or pax < 0:
            frappe.throw(frappe._("Number of guests must be a non-negative whole number."))
        doc.no_of_pax = pax
        return
    before = doc.get_doc_before_save()
    if before and all(doc.get(key) == before.get(key) for key in ("order_type", "pos_profile")):
        if parse_covers(value) == parse_covers(before.get("no_of_pax")):
            return
    profile = frappe.get_cached_doc("POS Profile", doc.pos_profile) if doc.get("pos_profile") else None
    # Standard invoice creation and legacy clients can omit covers.
    if value in (None, "") or (doc.order_type != "Dine In" and value in (0, "0")):
        value = 1
    doc.no_of_pax = normalize_covers(value, doc.order_type, profile)

def validate(doc, method):
    from ury.ury_pos import package_allowance

    package_allowance.validate(doc)
    validate_invoice(doc, method)
    validate_customer(doc, method)
    validate_price_list(doc, method)
    validate_server_only_tender_received(doc, method)
    validate_payment_references_and_fx(doc, method, require_mandatory=False)
    validate_server_only_override_fields(doc, method)
    validate_pos_discount(doc, method)
    set_commission_attribution(doc, method)
    apply_staff_discount_policy(doc, method)
    validate_table_reservation_lock(doc, method)
    from ury.ury_pos.pricing_actions import validate_privileged_pricing_mutations
    validate_privileged_pricing_mutations(doc, method)
    from ury.ury.api.ury_modifiers import validate_pos_invoice_modifiers

    validate_pos_invoice_modifiers(doc, method)
    from ury.ury.api.ury_bundle_resolver import apply_bundle_overrides_to_packed_items

    apply_bundle_overrides_to_packed_items(doc)


def before_submit(doc, method):
    from ury.ury.api.ury_modifiers import validate_invoice_modifiers_before_submit

    validate_invoice_modifiers_before_submit(doc, method)
    if int(doc.get("is_return") or 0) == 1:
        from ury.ury_pos.void_return_reopen import validate_pos_return_doc

        validate_pos_return_doc(doc, on_submit_check=True)
    calculate_and_set_times(doc, method)
    validate_invoice_print(doc, method)
    validate_confirmed_phone_payments(doc, method)
    validate_payment_references_and_fx(doc, method, require_mandatory=True)
    validate_offline_tenders_before_submit(doc, method)
    validate_credit_and_room_charge_before_submit(doc, method)
    ro_reload_submit(doc, method)
    set_commission_attribution(doc, method)
    apply_disposable_items(doc, method)


def validate_payment_references_and_fx(doc, method=None, require_mandatory=False):
    """Enforce config-driven G25 payment reference rules, G22 FX rate & #147 override
    integrity, and guarantee a 0-amount local Cash change row when foreign currency
    tender creates local change.
    """
    from ury.ury_pos.fx import (
        ensure_local_change_payment_row,
        validate_invoice_fx_payments,
        validate_payment_reference,
    )

    for row in doc.get("payments") or []:
        mode = row.get("mode_of_payment")
        if not mode:
            continue
        amt = flt(row.get("amount"))
        fx_amt = flt(row.get("custom_tender_amount"))
        ref_no = (row.get("reference_no") or "").strip()
        if abs(amt) <= 0 and abs(fx_amt) <= 0:
            continue
        if require_mandatory or ref_no:
            normalized = validate_payment_reference(
                mode,
                reference_no=row.get("reference_no"),
                reference_date=row.get("reference_date"),
            )
            if normalized["reference_no"]:
                row.reference_no = normalized["reference_no"]
            if normalized["reference_date"]:
                row.reference_date = normalized["reference_date"]

    validate_invoice_fx_payments(doc)

    if require_mandatory and flt(doc.get("change_amount")) > 0 and not doc.get("is_return"):
        ensure_local_change_payment_row(doc)


def on_trash(doc, method):
    from ury.ury.doctype.ury_order.ury_order import assert_no_shared_kitchen_void

    if method == "on_trash":
        assert_no_shared_kitchen_void(doc)
    table_status_delete(doc, method)


def _employee_for_user(user):
    if not user:
        return None
    # Prefer active employees, then oldest joiners, for deterministic selection.
    rows = frappe.db.sql(
        """
        SELECT name, status
        FROM `tabEmployee`
        WHERE user_id = %s
        ORDER BY CASE WHEN status = 'Active' THEN 0 ELSE 1 END,
                 date_of_joining ASC,
                 name ASC
        LIMIT 1
        """,
        (user,),
        as_dict=True,
    )
    return rows[0]["name"] if rows else None


def set_commission_attribution(doc, method=None):
    # Opener is sticky: never overwrite once set, so captain_transfer()
    # reassigning `waiter` does not move historical credit.
    if not doc.get("custom_waiter_employee"):
        doc.custom_waiter_employee = _employee_for_user(doc.waiter)
    doc.custom_closing_employee = _employee_for_user(doc.cashier) or doc.get("custom_closing_employee")
    for item in doc.get("items") or []:
        if not item.get("custom_entered_by_employee"):
            item.custom_entered_by_employee = _employee_for_user(item.owner or frappe.session.user)


def apply_disposable_items(doc, method=None):
    """Auto-append disposable/packaging items as zero-rated POS Invoice Item rows.

    Mirrors the original grillax `pos_disposables` before_submit hook, adapted to
    ury's field names and doctypes:
      - Item.disposable_items (Disposable Items, per source item, split by dine_in)
      - POS Profile.table_disposables / .parcel_disposables (base disposables)
      - POS Invoice Item.disposable_items (POS Disposable Item, per-line record)
      - POS Invoice Item.is_disposable (marks the generated zero-rate line)

    Runs once per submit; skips re-adding if disposable lines already exist
    (e.g. on a resubmit of a doc that already went through this).
    """
    if not doc.get("items") or int(doc.get("is_return") or 0) == 1:
        return

    if any(item.get("is_disposable") for item in doc.items):
        return

    pos_profile = frappe.get_cached_doc("POS Profile", doc.pos_profile)
    is_dine_in = doc.get("order_type") == "Dine In"

    disposables_dict = {}

    for item in doc.items:
        if item.get("is_disposable"):
            continue

        item_disposables = frappe.get_all(
            "Disposable Items",
            filters={"parent": item.item_code, "dine_in": 1 if is_dine_in else 0},
            fields=["item", "item_name", "qty"],
        )

        for disposable in item_disposables:
            qty = flt(disposable.qty) * flt(item.qty)
            key = disposable.item
            if key in disposables_dict:
                disposables_dict[key]["qty"] += qty
            else:
                disposables_dict[key] = {
                    "item": disposable.item,
                    "item_name": disposable.item_name,
                    "qty": qty,
                }

            # Record on the source cart item's own disposable_items child table.
            item.append(
                "disposable_items",
                {
                    "item": disposable.item,
                    "item_name": disposable.item_name,
                    "qty": qty,
                },
            )

    if is_dine_in:
        n_pax = flt(doc.get("no_of_pax")) if doc.get("custom_split_group") else flt(doc.get("no_of_pax")) or 1
        table_items = pos_profile.get("table_disposables") if n_pax > 0 else ()
        for table_disposable in table_items or ():
            key = table_disposable.item
            qty = flt(table_disposable.qty) * n_pax
            if key in disposables_dict:
                disposables_dict[key]["qty"] += qty
            else:
                disposables_dict[key] = {
                    "item": table_disposable.item,
                    "item_name": table_disposable.item_name,
                    "qty": qty,
                }
    else:
        for parcel_disposable in pos_profile.get("parcel_disposables") or []:
            key = parcel_disposable.item
            qty = flt(parcel_disposable.qty)
            if key in disposables_dict:
                disposables_dict[key]["qty"] += qty
            else:
                disposables_dict[key] = {
                    "item": parcel_disposable.item,
                    "item_name": parcel_disposable.item_name,
                    "qty": qty,
                }

    for disposable_item in disposables_dict.values():
        item_doc = frappe.get_cached_doc("Item", disposable_item["item"])
        doc.append(
            "items",
            {
                "item_code": item_doc.item_code,
                "item_name": item_doc.item_name,
                "description": item_doc.description,
                "is_disposable": 1,
                "qty": disposable_item["qty"],
                "rate": 0,
                "base_rate": 0,
                "amount": 0,
                "base_amount": 0,
                "conversion_factor": 1.0,
                "uom": item_doc.stock_uom,
                "income_account": pos_profile.get("income_account"),
                "expense_account": pos_profile.get("expense_account"),
                "cost_center": pos_profile.get("cost_center"),
                "warehouse": pos_profile.get("warehouse"),
            },
        )


def _period_window(period, posting_date):
    from datetime import timedelta

    day = getdate(posting_date)
    if period == "Daily":
        return day, day
    if period == "Weekly":
        start = day - timedelta(days=day.weekday())
        return start, start + timedelta(days=6)
    return get_first_day(day), get_last_day(day)


# MariaDB 11.6+ enables snapshot isolation by default. A waiting checkout
# needs the latest committed version for these locking reads (error 1020
# otherwise). Scope the setting to one statement, leaving the session intact.
_CURRENT_READ = "/*M!110600 SET STATEMENT innodb_snapshot_isolation=OFF FOR */ "


def _period_usage(policy, doc, employee, *, lock=True):
    start, end = _period_window(policy.period, doc.posting_date)
    # Locking reads see a waiting submitter's committed spend even under
    # InnoDB REPEATABLE READ. The employee lock also covers an empty period.
    query = """
        SELECT COALESCE(SUM(CASE WHEN pi.is_return = 1 THEN -ABS(pi.custom_staff_discount_amount)
                                 ELSE pi.custom_staff_discount_amount END), 0)
          FROM `tabPOS Invoice` pi
          LEFT JOIN `tabPOS Invoice` sale ON pi.is_return = 1 AND sale.name = pi.return_against
         WHERE pi.docstatus = 1 AND pi.custom_staff_beneficiary = %(employee)s
           AND COALESCE(sale.posting_date, pi.posting_date) BETWEEN %(start)s AND %(end)s
           AND pi.name != %(invoice)s
    """
    if lock:
        query = _CURRENT_READ + query + " FOR UPDATE"
    result = frappe.db.sql(query, dict(employee=employee, start=start, end=end, invoice=doc.name or ""))
    return flt(result[0][0]) if result else 0


def _staff_requested(doc):
    if doc.get("custom_staff_beneficiary"):
        return True
    reason = doc.get("custom_discount_reason")
    if not reason and doc.get("ury_discount_meta"):
        from ury.ury_pos.discount import _read_meta
        reason = _read_meta(doc).get("reason")
    return reason == "Staff"


def _staff_branch(doc):
    if doc.get("pos_profile"):
        branch = frappe.get_cached_value("POS Profile", doc.pos_profile, "branch")
        if branch:
            return branch
    return doc.get("branch")


def _staff_context(doc):
    from ury.ury.doctype.staff_discount_policy.staff_discount_policy import customer_employee, outlet_policies, resolve_policy

    branch = _staff_branch(doc)
    candidates = list(outlet_policies(branch))
    if not candidates and not doc.get("custom_staff_beneficiary"):
        return None, None
    employee = doc.get("custom_staff_beneficiary")
    customer = doc.get("customer")
    linked_employee = customer_employee(customer)
    if not employee and linked_employee:
        employee = canonical_staff_beneficiary(linked_employee)
    elif employee and linked_employee != employee:
        from ury.ury.doctype.staff_discount_policy.staff_discount_policy import linked_customer
        customer = linked_customer(employee)
    policy = resolve_policy(customer, employee, branch, None, doc.get("custom_business_date") or doc.posting_date, candidates)
    if not policy:
        frappe.throw("No active staff discount policy applies to this beneficiary on the posting date.")
    return employee, policy


class _TaxBasis(NamedTuple):
    # Change in printed price / customer total for a unit change in net price.
    printed: float
    gross: float


def _tax_basis(doc, item):
    if item.get("item_tax_template"):
        from erpnext.stock.get_item_details import get_item_tax_map

        overrides = get_item_tax_map(doc=doc, tax_template=item.item_tax_template, as_json=False)
    else:
        overrides = item.get("item_tax_rate") or {}
    if isinstance(overrides, str):
        overrides = json.loads(overrides)
    slopes = []
    printed = gross = 1.0
    for tax in doc.get("taxes") or []:
        rate = flt(overrides.get(tax.account_head, tax.rate)) / 100
        slope = 0.0  # Actual, quantity and fixed-base charges do not fall with net price.
        if tax.charge_type == "On Net Total":
            slope = rate
        elif tax.charge_type in ("On Previous Row Amount", "On Previous Row Total"):
            index = int(tax.row_id) - 1
            base = slopes[index] if tax.charge_type == "On Previous Row Amount" else 1 + sum(slopes[:index+1])
            slope = rate * base
        slopes.append(slope)
        if tax.included_in_print_rate:
            printed += slope
        gross += slope
    if min(printed, gross) <= 0:
        frappe.throw("The staff discount cannot be allocated with a non-positive tax basis.")
    return _TaxBasis(printed, gross)


def _staff_lines(doc, policy):
    from ury.ury.doctype.staff_discount_policy.staff_discount_policy import item_rates

    from ury.ury_pos.discount import _is_auto_pricing_rule_row

    items = doc.get("items") or []
    groups = [frappe.get_cached_value("Item", item.item_code, "item_group") if item.item_code else None
              for item in items]
    rates = item_rates(policy, set(groups))
    for item, group in zip(items, groups):
        if _is_auto_pricing_rule_row(item):
            yield item, 0, 0, _tax_basis(doc, item)
            continue
        rate = rates[group]
        quantity = abs(flt(item.qty))
        unit_discount = abs(flt(item.discount_amount))
        basis = _tax_basis(doc, item)
        multiplier = basis.gross / basis.printed
        gross = quantity * (abs(flt(item.rate)) + unit_discount) * multiplier
        limit = gross if policy.discount_type == "Amount" else gross * flt(rate) / 100
        yield item, quantity * unit_discount * multiplier, limit if rate is not None else 0, basis


def _precision(doc):
    return doc.precision("discount_amount") if callable(getattr(doc, "precision", None)) else 2


def prepare_staff_discount_allocation(doc):
    """Supply ERPNext's per-stock-unit mapped header amounts before tax calculation."""
    if doc.get("is_return"):
        if doc.get("return_against"):
            source = frappe.get_doc("POS Invoice", doc.return_against)
            if source.get("custom_staff_discount_amount"):
                sold = {row.name: row for row in source.get("items")}
                for item in doc.get("items"):
                    original = sold.get(item.get("pos_invoice_item"))
                    if original:
                        item.mapped_additional_discount_amount = original.get("mapped_additional_discount_amount") or 0
        return
    header = abs(flt(doc.get("discount_amount")))
    percentage = flt(doc.get("additional_discount_percentage"))
    if not _staff_requested(doc) or not (header or percentage):
        if doc.get("staff_discount_policy"):
            for item in doc.get("items") or []:
                item.mapped_additional_discount_amount = 0
        return
    _, policy = _staff_context(doc)
    if not policy or not policy.eligible_item_groups:
        return
    if doc.get("taxes_and_charges") and not doc.get("taxes"):
        # POSInvoice.set_pos_fields normally expands this template later in validate.
        doc.set_taxes()
    rows = list(_staff_lines(doc, policy))
    precision = _precision(doc)
    # ERPNext persists a mapped header as Net Total. Its next save starts
    # from that net amount, even when the item prices include VAT.
    mapped_header = 0.0
    for item, *_ in rows:
        stock_qty = abs(flt(item.qty)) * (flt(item.get("conversion_factor")) or 1)
        mapped = abs(flt(item.get("mapped_additional_discount_amount"))) * stock_qty
        if callable(getattr(item, "precision", None)):
            mapped_header += flt(mapped, item.precision("distributed_discount_amount"))
        else:
            mapped_header += round(mapped, precision)
    saved_net = (doc.get("apply_discount_on") == "Net Total" and not percentage
                 and mapped_header > 0 and round(mapped_header, precision) == round(header, precision))
    grand = doc.get("apply_discount_on") == "Grand Total"
    factors = [1 if saved_net else (basis.gross if grand else basis.printed) for *_, basis in rows]
    capacities = [max(0, limit - line) * factor / basis.gross
                  for (_, line, limit, basis), factor in zip(rows, factors)]
    capacity = sum(capacities)
    if percentage:
        subtotal = sum(abs(flt(item.qty) * flt(item.rate)) * factor / basis.printed
                       for (item, _, limit, basis), factor in zip(rows, factors) if limit)
        header = round(subtotal * percentage / 100, precision)
    if header > round(capacity, precision):
        frappe.throw(f"Remaining eligible item allowance is {round(capacity, precision)}.")
    if not capacity:
        return
    # Round cumulative shares so their differences add back to the full header.
    cumulative = previous = 0
    for (item, _, _, _), available, factor in zip(rows, capacities, factors):
        cumulative += available
        allocated = round(header * cumulative / capacity, precision)
        stock_qty = abs(flt(item.qty)) * (flt(item.get("conversion_factor")) or 1)
        item.mapped_additional_discount_amount = (allocated - previous) / (stock_qty * factor) if stock_qty else 0
        previous = allocated


def _header_benefit(doc):
    header = abs(flt(doc.get("discount_amount")))
    if doc.get("apply_discount_on") == "Grand Total":
        return header
    # Net Total headers are posted before tax. Count the VAT removed from
    # the customer total, using each line's actual ERPNext distribution.
    return header + sum(abs(flt(i.distributed_discount_amount)) * (_tax_basis(doc, i).gross - 1)
                        for i in doc.get("items") or [])


def _has_staff_beneficiary_column():
    return frappe.db.table_exists("POS Invoice") and frappe.db.has_column("POS Invoice", "custom_staff_beneficiary")


def rename_staff_beneficiary(doc, method, old_name, new_name, merge=False):
    if _has_staff_beneficiary_column():
        frappe.db.set_value(
            "POS Invoice", {"custom_staff_beneficiary": old_name}, "custom_staff_beneficiary", new_name,
            update_modified=False,
        )


def check_staff_beneficiary_links(doc, method=None):
    if _has_staff_beneficiary_column() and frappe.db.exists(
        "POS Invoice", {"custom_staff_beneficiary": doc.name, "docstatus": ["!=", 2]}
    ):
        frappe.throw("Cannot delete an Employee referenced as Staff Beneficiary on a POS Invoice.", frappe.LinkExistsError)


def canonical_staff_beneficiary(beneficiary, error="Staff Beneficiary must be an existing Employee."):
    if isinstance(beneficiary, str):
        canonical = frappe.db.get_value("Employee", {"name": beneficiary}, "name")
        if canonical:
            return canonical
    frappe.throw(error)


def _lock_beneficiary(employee):
    frappe.db.sql(_CURRENT_READ + "SELECT name FROM `tabEmployee` WHERE name = %s FOR UPDATE", (employee,))


def _attribute_staff_return(doc):
    """Debit the original beneficiary/policy, including line discounts embedded in the refund rate."""
    source = frappe.get_doc("POS Invoice", doc.return_against) if doc.get("return_against") else None
    if not (source and source.get("custom_staff_discount_amount") and source.get("custom_staff_beneficiary")):
        if _staff_requested(doc) and _staff_context(doc)[1]:
            frappe.throw("A staff refund requires the original submitted staff check.")
        doc.staff_discount_policy = None
        doc.custom_staff_discount_amount = 0
        return
    if source.docstatus != 1:
        frappe.throw("The original staff check must be submitted.")
    sold = {row.name: row for row in source.get("items")}
    credit = _header_benefit(doc)
    for item in doc.get("items"):
        original = sold.get(item.get("pos_invoice_item"))
        if not original or original.item_code != item.item_code or flt(item.qty) >= 0:
            frappe.throw("Each staff refund line must reference its original sale line.")
        from ury.ury_pos.discount import _is_auto_pricing_rule_row
        if _is_auto_pricing_rule_row(original):
            continue
        basis = _tax_basis(source, original)
        credit += abs(flt(item.qty) * flt(original.discount_amount)) * basis.gross / basis.printed
    credit = round(credit, _precision(doc))
    employee = canonical_staff_beneficiary(
        source.custom_staff_beneficiary, "The original staff check references a missing Employee."
    )
    _lock_beneficiary(employee)
    prior = frappe.db.sql(_CURRENT_READ + """
        SELECT COALESCE(SUM(ABS(custom_staff_discount_amount)), 0) FROM `tabPOS Invoice`
         WHERE return_against = %s AND docstatus = 1 AND is_return = 1 AND name != %s FOR UPDATE
    """, (doc.return_against, doc.name or ""))
    remaining = round(flt(source.custom_staff_discount_amount) - (flt(prior[0][0]) if prior else 0), _precision(doc))
    if credit > remaining:
        frappe.throw(f"Remaining refundable staff discount is {remaining}.")
    doc.staff_discount_policy = source.staff_discount_policy if credit else None
    doc.custom_staff_beneficiary = employee
    doc.custom_staff_discount_amount = -credit


def apply_staff_discount_policy(doc, method=None):
    beneficiary = doc.get("custom_staff_beneficiary")
    if beneficiary not in (None, ""):
        doc.custom_staff_beneficiary = canonical_staff_beneficiary(beneficiary)
    if doc.get("is_return"):
        _attribute_staff_return(doc)
        return
    if not _staff_requested(doc):
        if doc.get("staff_discount_policy") or doc.get("custom_staff_discount_amount"):
            doc.staff_discount_policy = None
            doc.custom_staff_discount_amount = 0
        return
    items = doc.get("items") or []
    if not doc.get("discount_amount") and not any(flt(i.discount_amount) * flt(i.qty) for i in items):
        doc.staff_discount_policy = None
        doc.custom_staff_discount_amount = 0
        return
    employee, policy = _staff_context(doc)
    if not policy:
        doc.staff_discount_policy = None
        doc.custom_staff_discount_amount = 0
        return
    total = _header_benefit(doc)
    remaining_for_items = 0
    precision = _precision(doc)
    for item, line, limit, basis in _staff_lines(doc, policy):
        total += line
        if round(line + abs(flt(item.distributed_discount_amount)) * basis.gross, precision) > round(limit, precision):
            frappe.throw(f"Staff discount exceeds the allowance for item {item.item_code}: {round(limit, precision)}.")
        remaining_for_items += limit
    if policy.discount_type == "Amount":
        remaining_for_items = min(remaining_for_items, flt(policy.discount_amount))
    total = round(total, precision)
    if total > round(remaining_for_items, precision):
        frappe.throw(f"Eligible check allowance is {round(remaining_for_items, precision)}.")

    transaction_cap = flt(policy.per_transaction_cap)
    if transaction_cap and total > transaction_cap:
        frappe.throw(f"Remaining per-transaction allowance is {transaction_cap}.")
    if policy.period in ("Daily", "Weekly", "Monthly") and policy.period_cap:
        _lock_beneficiary(employee)
        usage = max(0, _period_usage(policy, doc, employee))
        remaining = max(0, round(flt(policy.period_cap) - usage, precision))
        if total > remaining:
            frappe.throw(f"Remaining {policy.period.lower()} allowance is {remaining}.")

    doc.staff_discount_policy = policy.name
    doc.custom_staff_beneficiary = employee
    doc.custom_staff_discount_amount = total


def _line_identity(item):
    # The stable line key sync_order carries across saves, else the row itself; never the
    # item code, since two lines of one item are two lines.
    return item.get("reservation_line_key") or item.name


_DIRECT_VOID = object()


def _prepare_direct_void(doc, before, privilege, approver):
    from collections import defaultdict
    from frappe.utils import cint
    from ury.ury_pos.void_events import line_snapshot, snapshot_disposition

    remaining = defaultdict(float)
    for row in doc.get("items") or []:
        if not cint(row.get("ury_held")) and not cint(row.get("is_disposable")):
            remaining[_line_identity(row), row.item_code] += max(0, flt(row.qty))
    changes = []
    for row in before.get("items") or []:
        if cint(row.get("ury_held")) or cint(row.get("is_disposable")) or flt(row.qty) <= 0:
            continue
        key = (_line_identity(row), row.item_code)
        after = min(remaining[key], flt(row.qty))
        remaining[key] -= after
        if flt(row.qty) - after > 1e-9:
            changes.append(line_snapshot(row, flt(row.qty), after))
    if changes:
        snapshot_disposition(before, changes)
        doc._ury_direct_void = (_DIRECT_VOID, before, changes, privilege, approver)


def validate_invoice(doc, method):
    from ury.ury_pos.transfer_context import is_outlet_transfer
    doc._ury_direct_void = None
    if doc.waiter == None or doc.waiter == "":
        doc.waiter = doc.modified_by
    if getattr(frappe.flags, "ury_bill_split", False):
        return
    if doc.is_new():
        # Genuine brand-new return checks still run the dedicated return mutation guard
        # (over-return, consolidation, unreferenced-return privilege, table/printed cleanup).
        if int(doc.get("is_return") or 0) == 1:
            from ury.ury_pos.void_return_reopen import validate_pos_return_doc

            validate_pos_return_doc(doc)
        return

    # Mutation-level `void_sent_item` / `reduce_sent_qty` gate (Amendment 1 #7 + R2 P0 #4 / P1 #5):
    # Always compare whole-document against the committed DB record so direct REST PUT,
    # Desk, or ORM saves cannot bypass by flipping `is_return`, changing `company`/
    # `pos_profile`/`branch`, flipping `ury_held` 0->1, or swapping `item_code` on a
    # matched row key. Fails closed even when a company has zero rules configured.
    before_doc = None
    if frappe.db.exists("POS Invoice", doc.name):
        before_doc = frappe.get_doc("POS Invoice", doc.name)
    else:
        get_before = getattr(doc, "get_doc_before_save", None)
        before_doc = get_before() if callable(get_before) else None

    # Only route genuine return invoices that were ALREADY returns in DB (or have no prior
    # non-return DB row) through the return mutation guard; flipping `is_return` from 0 -> 1
    # on a live sent check is header tampering and is NOT exempt!
    if before_doc is not None and int(before_doc.get("is_return") or 0) == 1:
        from ury.ury_pos.void_return_reopen import validate_pos_return_doc

        validate_pos_return_doc(doc)
        return
    if before_doc is None and int(doc.get("is_return") or 0) == 1:
        from ury.ury_pos.void_return_reopen import validate_pos_return_doc

        validate_pos_return_doc(doc)
        return

    if (
        before_doc is not None
        and not getattr(frappe.flags, "in_patch", False)
        and not getattr(frappe.flags, "in_migrate", False)
    ):
        sent_rows = {
            _line_identity(item): item for item in (before_doc.get("items") or [])
            if not int(item.get("ury_held") or 0) and not int(item.get("is_disposable") or 0) and flt(item.get("qty")) > 0
        }
        for item in doc.get("items") or []:
            old = sent_rows.get(_line_identity(item))
            if old and (
                int(old.get("custom_seat_no") or 0) != int(item.get("custom_seat_no") or 0)
                or (old.get("custom_course") and old.get("custom_course") != item.get("custom_course"))
            ):
                frappe.throw(coded_message(
                    "KOT-PLACEMENT-LOCKED",
                    frappe._("Seat and course cannot be changed after an item has been sent to the kitchen."),
                ))
        orig_company = before_doc.get("company")
        orig_pos_profile = before_doc.get("pos_profile")
        orig_branch = before_doc.get("branch")
        if orig_company and orig_pos_profile:
            from ury.ury_pos import override
            from ury.ury_pos.approval_currency import company_approval_amount

            orig_sent = {}
            orig_by_code = {}
            orig_max_rate_by_code = {}
            total_orig_sent_amount = 0.0
            for item in before_doc.get("items") or []:
                if int(item.get("ury_held") or 0) == 1 or int(item.get("is_disposable") or 0) == 1:
                    continue
                qty_val = flt(item.qty)
                if qty_val <= 0:
                    continue
                rate_val = flt(item.get("rate") or 0)
                key = (_line_identity(item), item.item_code)
                if key in orig_sent:
                    orig_sent[key]["qty"] += qty_val
                    orig_sent[key]["rate"] = max(orig_sent[key]["rate"], rate_val)
                else:
                    orig_sent[key] = {"qty": qty_val, "rate": rate_val, "item_code": item.item_code}
                orig_by_code[item.item_code] = orig_by_code.get(item.item_code, 0.0) + qty_val
                orig_max_rate_by_code[item.item_code] = max(orig_max_rate_by_code.get(item.item_code, 0.0), rate_val)
                total_orig_sent_amount += rate_val * qty_val

            if orig_sent:
                # Flipping is_return 0->1 or moving the check to another company/profile/branch
                # counts as removing every sent item from the original check/outlet.
                header_tampered = (
                    int(doc.get("is_return") or 0) == 1
                    or (doc.get("company") or "") != orig_company
                    or (not is_outlet_transfer(doc) and (
                        (doc.get("pos_profile") or "") != orig_pos_profile
                        or (orig_branch and (doc.get("branch") or "") != orig_branch)
                    ))
                )

                has_full_void = False
                if header_tampered:
                    sent_reduced = True
                    has_full_void = True
                    voided_amount = total_orig_sent_amount
                else:
                    curr_sent = {}
                    curr_by_code = {}
                    for item in doc.get("items") or []:
                        if int(item.get("ury_held") or 0) == 1 or int(item.get("is_disposable") or 0) == 1:
                            continue
                        qty_val = max(0.0, flt(item.qty))
                        key = (_line_identity(item), item.item_code)
                        curr_sent[key] = curr_sent.get(key, 0.0) + qty_val
                        curr_by_code[item.item_code] = curr_by_code.get(item.item_code, 0.0) + qty_val

                    voided_amount = 0.0
                    sent_reduced = False
                    for key, info in orig_sent.items():
                        new_qty = curr_sent.get(key, 0.0)
                        if new_qty < info["qty"] - 1e-9:
                            sent_reduced = True
                            voided_amount += info["rate"] * (info["qty"] - new_qty)
                            if new_qty <= 0:
                                has_full_void = True

                    code_voided_amount = 0.0
                    for code, old_total in orig_by_code.items():
                        curr_total = curr_by_code.get(code, 0.0)
                        if curr_total < old_total - 1e-9:
                            sent_reduced = True
                            code_voided_amount += orig_max_rate_by_code.get(code, 0.0) * (old_total - curr_total)
                            if curr_total <= 0:
                                has_full_void = True
                    voided_amount = max(voided_amount, code_voided_amount)

                if sent_reduced:
                    approval_amount = company_approval_amount(before_doc, voided_amount, frappe)
                    has_verified_fn = getattr(override, "has_verified_approval", None)
                    privileges = ("void_sent_item",) if has_full_void else ("void_sent_item", "reduce_sent_qty")
                    verified = next((p for p in privileges if callable(has_verified_fn) and has_verified_fn(doc, p)), None)
                    own = next((p for p in privileges if override.may_perform(
                        frappe.session.user, orig_pos_profile, p, amount=approval_amount
                    )), None)
                    if not verified and not own:
                        frappe.throw(
                            frappe._("Removing or reducing a sent item requires manager approval.")
                            + " [POS-AUTH-REQUIRED]",
                            frappe.PermissionError,
                        )

                    if not (getattr(frappe.flags, "ury_qty_reduction", False)
                            or getattr(frappe.flags, "ury_authorized_void", False)
                            or getattr(frappe.flags, "in_bill_merge_sync", False)):
                        proof = doc.flags.get(f"pos_override_verified_{verified}") if verified else None
                        approver = getattr(proof, "approver", None) or frappe.session.user
                        _prepare_direct_void(doc, before_doc, verified or own, approver)

    if getattr(frappe.flags, "ury_qty_reduction", False) or getattr(frappe.flags, "ury_authorized_void", False):
        return
    # A new document has no printed copy to compare against, and a return refunds a paid
    # check; neither is an edit of a printed bill.
    if doc.is_new() or doc.get("is_return"):
        return
    remove_items = frappe.db.get_value("POS Profile", doc.pos_profile, "remove_items")

    if doc.invoice_printed == 1 and remove_items == 0:
        # Get the original items from db
        original_doc = frappe.get_doc("POS Invoice", doc.name)

        # Create dictionaries to store both quantities and names, one entry per line
        original_items = {
            _line_identity(item): {"qty": item.qty, "name": item.item_name}
            for item in original_doc.items
        }
        current_items = {
            _line_identity(item): {"qty": item.qty, "name": item.item_name}
            for item in doc.items
        }

        # Check for removed items
        removed_items = set(original_items.keys()) - set(current_items.keys())

        # Check for quantity reductions
        reduced_qty_items = []
        for line, item_data in original_items.items():
            if (line in current_items and
                current_items[line]["qty"] < item_data["qty"]):
                reduced_qty_items.append(
                    f"{item_data['name']} (qty reduced from {item_data['qty']} "
                    f"to {current_items[line]['qty']})"
                )

        if removed_items or reduced_qty_items:
            error_msg = []
            if removed_items:
                removed_item_names = [
                    original_items[line]["name"]
                    for line in removed_items
                ]
                error_msg.append(f"Removed items: {', '.join(removed_item_names)}")
            if reduced_qty_items:
                error_msg.append(f"Modified quantities: {', '.join(reduced_qty_items)}")
                
            frappe.throw(
                ("Cannot modify items after invoice is printed.\n{0}")
                .format("\n".join(error_msg))
            )


def before_cancel(doc, method=None):
    """Refuse direct cancellation of closed / fiscalised POS checks (use Return instead)."""
    from ury.ury_pos.void_return_reopen import (
        CODE_VOID_CLOSED_USE_RETURN,
        CODE_VOID_FISCALISED_USE_RETURN,
        is_fiscalised_invoice,
    )

    from ury.ury.doctype.ury_order.ury_order import assert_no_shared_kitchen_void

    assert_no_shared_kitchen_void(doc)
    if is_fiscalised_invoice(doc):
        frappe.throw(
            frappe._(
                "This check was fiscalised and cannot be cancelled directly. Process a return / credit note instead."
            )
            + f" [{CODE_VOID_FISCALISED_USE_RETURN}]",
            frappe.ValidationError,
        )

    if int(doc.get("docstatus") or 0) == 1 and not getattr(frappe.flags, "ury_allow_pos_cancel", False):
        if getattr(getattr(frappe, "session", None), "user", None) != "Administrator":
            frappe.throw(
                frappe._(
                    "Closed checks cannot be cancelled directly. Process a return instead."
                )
                + f" [{CODE_VOID_CLOSED_USE_RETURN}]",
                frappe.ValidationError,
            )


def validate_customer(doc, method):
    if not doc.customer and not doc.customer_name:
        frappe.throw(_("Customer is required."))


LIVE_PHONE_PAID_STATUSES = ["Paid", "Partially Paid", "Partially Refunded"]


def _is_phone_payment_row(row):
    if row.get("type") == "Phone":
        return True
    mode = row.get("mode_of_payment")
    if not mode:
        return False
    return frappe.db.get_value("Mode of Payment", mode, "type") == "Phone"


def _active_received_db_rows(doc, existing_rows):
    """Filter DB custom_tender_received=1 rows to those that are still genuinely received.
    Phone rows whose Payment Request is no longer live Paid/Partially Paid/Partially Refunded
    with positive paid amount are excluded so cancelled/failed/expired/refunded Phone requests
    can be cleared or settled with Cash."""
    if not existing_rows:
        return []

    has_phone = any(_is_phone_payment_row(r) for r in existing_rows)
    live_pr_names = set()
    live_paid_by_mode = {}
    if has_phone:
        paid_requests = frappe.get_all(
            "Payment Request",
            filters={
                "reference_doctype": "POS Invoice",
                "reference_name": doc.name,
                "docstatus": 1,
                "status": ["in", LIVE_PHONE_PAID_STATUSES],
            },
            fields=["name", "mode_of_payment", "grand_total", "outstanding_amount"],
        )
        if not isinstance(paid_requests, (list, tuple)):
            paid_requests = []
        for pr in paid_requests:
            paid_amt = flt(pr.get("grand_total")) - flt(pr.get("outstanding_amount"))
            if paid_amt <= 0:
                continue
            if pr.get("name"):
                live_pr_names.add(pr.get("name"))
            pr_mode = pr.get("mode_of_payment")
            if pr_mode:
                live_paid_by_mode[pr_mode] = live_paid_by_mode.get(pr_mode, 0.0) + paid_amt

    active = []
    for stored in existing_rows:
        if _is_phone_payment_row(stored):
            ref = (stored.get("reference_no") or "").strip()
            mode = stored.get("mode_of_payment")
            if ref:
                if ref not in live_pr_names:
                    continue
            else:
                if not mode or live_paid_by_mode.get(mode, 0.0) <= 0:
                    continue
                live_paid_by_mode[mode] = max(0.0, live_paid_by_mode[mode] - flt(stored.get("amount")))
        active.append(stored)
    return active


def validate_server_only_tender_received(doc, method=None):
    """custom_tender_received on payment rows may only be set, modified, or cleared by
    confirmed server flows. Always compares against DB rows so a raw REST PUT, client
    save, or background Data Import (even as Administrator) cannot drop, unflag, reduce,
    re-mode, or replace an already-received tender."""
    if getattr(frappe.flags, "in_patch", False) or getattr(frappe.flags, "in_migrate", False):
        return
    if doc.get("is_return") or int(doc.get("docstatus") or 0) == 2:
        return
    if (
        getattr(frappe.flags, "ury_server_tender_received", False)
        and not getattr(frappe.flags, "in_import", False)
    ):
        return

    payments = doc.get("payments") or []
    flagged = [row for row in payments if int(row.get("custom_tender_received") or 0) == 1]

    if doc.is_new():
        if flagged:
            frappe.throw(
                frappe._("Only confirmed server payment flows can mark a tender as received."),
                frappe.ValidationError,
            )
        return

    existing_rows = frappe.get_all(
        "Sales Invoice Payment",
        filters={
            "parent": doc.name,
            "parenttype": "POS Invoice",
            "custom_tender_received": 1,
        },
        fields=["name", "mode_of_payment", "amount", "reference_no", "type"],
    )
    if not isinstance(existing_rows, (list, tuple)):
        existing_rows = []

    if not flagged and not existing_rows:
        return

    all_by_name = {r.get("name"): r for r in existing_rows if r.get("name")}
    active_existing = _active_received_db_rows(doc, existing_rows)
    active_by_name = {r.get("name"): r for r in active_existing if r.get("name")}

    precision = doc.precision("paid_amount") if callable(getattr(doc, "precision", None)) else 2
    if not isinstance(precision, int) or isinstance(precision, bool):
        precision = 2

    # 1. No client may forge or tamper with custom_tender_received=1 on any row.
    for row in flagged:
        stored = all_by_name.get(row.get("name"))
        if not stored:
            frappe.throw(
                frappe._("Only confirmed server payment flows can mark a tender as received."),
                frappe.ValidationError,
            )
        if (
            stored.get("mode_of_payment") != row.get("mode_of_payment")
            or round(flt(stored.get("amount")), precision) != round(flt(row.get("amount")), precision)
            or (stored.get("reference_no") or "").strip() != (row.get("reference_no") or "").strip()
        ):
            frappe.throw(
                frappe._("Only confirmed server payment flows can mark a tender as received."),
                frappe.ValidationError,
            )

    # 2. No client may drop, unflag, reduce, re-mode, or replace any active received row.
    current_by_name = {row.get("name"): row for row in payments if row.get("name")}
    for row_name, stored in active_by_name.items():
        current = current_by_name.get(row_name)
        if (
            not current
            or int(current.get("custom_tender_received") or 0) != 1
            or current.get("mode_of_payment") != stored.get("mode_of_payment")
            or round(flt(current.get("amount")), precision) != round(flt(stored.get("amount")), precision)
            or (current.get("reference_no") or "").strip() != (stored.get("reference_no") or "").strip()
        ):
            frappe.throw(
                frappe._("Cannot drop, reduce, or alter a tender already received on this check."),
                frappe.ValidationError,
            )


def validate_server_only_override_fields(doc, method=None):
    """Override attribution fields on POS Invoice may only be written by verified server flows."""
    if getattr(frappe.flags, "pos_server_override_fields", False):
        return
    if getattr(frappe.flags, "in_patch", False) or getattr(frappe.flags, "in_migrate", False):
        return
    if getattr(getattr(frappe, "session", None), "user", None) == "Administrator":
        return

    fields = ("custom_room_charge_stay", "custom_override_approver", "custom_override_reason")
    if doc.is_new():
        if any(doc.get(f) for f in fields):
            frappe.throw(
                frappe._("Override approval details can only be recorded by verified manager approval."),
                frappe.PermissionError,
            )
        return

    before = doc.get_doc_before_save()
    if before is None:
        return
    for f in fields:
        if (doc.get(f) or "") != (before.get(f) or ""):
            frappe.throw(
                frappe._("Override approval details can only be recorded by verified manager approval."),
                frappe.PermissionError,
            )


def validate_offline_tenders_before_submit(doc, method=None):
    """Enforce live Mode of Payment offline flags and per-till offline limit on submit."""
    if getattr(frappe.flags, "in_patch", False) or getattr(frappe.flags, "in_migrate", False):
        return
    if not doc.get("ury_offline_captured_at") or doc.get("is_return"):
        return
    pos_profile = doc.get("pos_profile")
    if not pos_profile:
        return
    from ury.ury_pos import offline_tenders

    profile = offline_tenders.frappe.get_cached_doc("POS Profile", pos_profile)
    offline_tenders.enforce_offline_tender_replay(
        doc,
        profile,
        doc.get("payments") or [],
        offline_replay=1,
    )


def validate_credit_and_room_charge_before_submit(doc, method=None):
    """Mutation-level before_submit guard for Desk / REST submits of room charges and on-account checks."""
    if getattr(frappe.flags, "in_patch", False) or getattr(frappe.flags, "in_migrate", False):
        return
    if doc.get("is_return") or not doc.get("pos_profile"):
        return

    profile = frappe.get_cached_doc("POS Profile", doc.pos_profile)
    flags = getattr(doc, "flags", None)

    if not getattr(flags, "pos_verified_room_charge", False):
        from ury.ury_pos import room_charge

        room_charge.enforce_room_charge_settlement(
            doc,
            profile,
            doc.get("payments") or [],
        )

    if profile.get("allow_partial_payment"):
        precision = doc.precision("outstanding_amount") if callable(getattr(doc, "precision", None)) else 2
        if not isinstance(precision, int) or isinstance(precision, bool):
            precision = 2
        remaining = flt(doc.get("rounded_total") or doc.get("grand_total")) - sum(
            flt(r.get("amount")) for r in (doc.get("payments") or [])
        )
        if flt(remaining, precision) > 0:
            from ury.ury_pos import credit

            customer = doc.get("customer")
            if not customer or not profile.get("customer") or customer in credit.default_accounts(profile):
                frappe.throw(
                    "[POS-CREDIT-001] " + frappe._("Select a named customer account."),
                    frappe.ValidationError,
                )
            credit.enforce_credit_status(customer, doc.company, frappe.db.get_value("Customer", customer, "disabled"))
            if getattr(flags, "pos_verified_on_account_checked", False):
                return
            limit = credit.credit_limit(customer, doc.company)
            if limit <= 0:
                frappe.throw(
                    "[POS-CREDIT-003] " + frappe._("This customer has no positive credit limit for the company."),
                    frappe.ValidationError,
                )
            rate = flt(doc.get("conversion_rate") or 1)
            proposed = remaining * rate
            projected = credit.balance(customer, doc.company, doc.name, current=True) + proposed
            from ury.ury_pos.offline_tenders import currency_precision

            raw_company_currency = frappe.get_cached_value("Company", doc.company, "default_currency")
            acct_currency = (
                raw_company_currency.strip()
                if isinstance(raw_company_currency, str) and raw_company_currency.strip()
                else (doc.get("currency") or profile.get("currency") or "")
            )
            claim_prec = currency_precision(acct_currency)
            base_precision = doc.precision("base_grand_total") if callable(getattr(doc, "precision", None)) else 2
            if not isinstance(base_precision, int) or isinstance(base_precision, bool):
                base_precision = 2
            eff_precision = max(base_precision, claim_prec)
            if flt(projected, eff_precision) > flt(limit, eff_precision):
                approval_key = credit.credit_approval_key(customer, proposed, limit, projected, claim_prec)
                if getattr(flags, "pos_verified_on_account_override", None) != approval_key:
                    frappe.throw(
                        coded_message("CREDIT-004", frappe._("The charge exceeds the available credit."))
                        + " [POS-AUTH-REQUIRED]",
                        frappe.ValidationError,
                    )


def validate_confirmed_phone_payments(doc, method=None):
    """Refuse submitting any Phone payment row without a confirmed Paid Payment Request.

    ERPNext POSInvoice.check_phone_payments() skips validation when no Paid Payment Request
    exists (paid_amt is None), which lets an unconfirmed mobile-money check close as paid.
    """
    if doc.get("is_return"):
        return

    phone_totals = {}
    for row in doc.get("payments") or []:
        amt = flt(row.get("amount"))
        if amt <= 0:
            continue
        if not _is_phone_payment_row(row):
            continue
        mode = row.get("mode_of_payment")
        phone_totals[mode] = phone_totals.get(mode, 0.0) + amt

    if not phone_totals:
        return

    precision = doc.precision("paid_amount") if callable(getattr(doc, "precision", None)) else 2
    if not isinstance(precision, int) or isinstance(precision, bool):
        precision = 2

    for mode, requested_total in phone_totals.items():
        paid_requests = frappe.get_all(
            "Payment Request",
            filters={
                "reference_doctype": "POS Invoice",
                "reference_name": doc.name,
                "mode_of_payment": mode,
                "docstatus": 1,
                "status": ["in", LIVE_PHONE_PAID_STATUSES],
            },
            fields=["name", "grand_total", "outstanding_amount"],
        )
        if not isinstance(paid_requests, (list, tuple)):
            paid_requests = []
        paid_total = sum(
            max(0.0, flt(pr.get("grand_total")) - flt(pr.get("outstanding_amount")))
            for pr in paid_requests
        )
        if round(flt(paid_total), precision) <= 0:
            frappe.throw(
                frappe._(
                    "Payment for {0} has not been confirmed yet. Confirm the payment or choose another payment method."
                ).format(mode),
                frappe.ValidationError,
            )
        if round(flt(requested_total), precision) != round(flt(paid_total), precision):
            frappe.throw(
                frappe._("Confirmed payment for {0} is {1}, not {2}.").format(
                    mode, round(flt(paid_total), precision), round(flt(requested_total), precision)
                ),
                frappe.ValidationError,
            )


def calculate_and_set_times(doc, method=None):
    if not getattr(doc, "creation", None):
        doc.creation = now_datetime()

    doc.arrived_time = doc.creation

    current_time = get_datetime(now()) or now_datetime()
    if not isinstance(current_time, datetime):
        current_time = now_datetime()
    creation_time = get_datetime(doc.creation) or current_time
    if not isinstance(creation_time, datetime):
        creation_time = current_time

    time_difference = current_time - creation_time

    total_seconds = max(0, int(time_difference.total_seconds()))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)

    formatted_spend_time = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    doc.total_spend_time = formatted_spend_time


def validate_invoice_print(doc, method):
    if not doc.restaurant_table:
        return

    pos_profile = getattr(doc, "pos_profile", None)
    if pos_profile:
        enable_pwp = frappe.db.get_value(
            "POS Profile", pos_profile, "custom_enable_payment_without_printing"
        )
        if enable_pwp:
            return

    # Check if the invoice has been printed
    invoice_printed = frappe.db.get_value("POS Invoice", doc.name, "invoice_printed") or 0

    from ury.ury_pos.guest_check import bill_contents, is_settling

    before = doc.get_doc_before_save()
    if not invoice_printed or (before and not is_settling(doc) and bill_contents(before) != bill_contents(doc)):
        frappe.throw(
            "Printing the invoice is mandatory before submitting. Please print the invoice."
        )


def table_status_delete(doc, method):
    if doc.restaurant_table:
        from ury.ury.api.table_lifecycle import on_check_closed

        if not on_check_closed(doc):
            release_merge_cluster_tables(doc.restaurant_table, commit=False)


def pos_invoice_naming(doc, method):
    if not getattr(doc, "pos_profile", None):
        return
    if not frappe.db.exists("POS Profile", doc.pos_profile):
        return

    pos_profile = frappe.db.get_value("POS Profile", doc.pos_profile, ["restaurant"], as_dict=True)
    if not pos_profile or not pos_profile.get("restaurant"):
        return

    restaurant = pos_profile.get("restaurant")

    if doc.order_type == "Dine In" and not doc.get("is_return"):
        dine_in_series = frappe.db.get_value("URY Restaurant", restaurant, "dine_in_invoice_series")
        if dine_in_series and dine_in_series.strip():
            doc.naming_series = dine_in_series.strip()
            return

    if not doc.restaurant_table:
        prefix = frappe.db.get_value(
            "URY Restaurant", restaurant, "invoice_series_prefix"
        )
        if prefix:
            doc.naming_series = prefix

        if doc.order_type == "Aggregators":
            agg_prefix = frappe.db.get_value(
                "URY Restaurant", restaurant, "aggregator_series_prefix"
            )
            if agg_prefix:
                doc.naming_series = agg_prefix
    


def order_type_update(doc, method):
    if doc.restaurant_table:
        if not doc.order_type:
            is_take_away = frappe.db.get_value(
                "URY Table", doc.restaurant_table, "is_take_away"
            )
            if is_take_away == 1:
                doc.order_type = "Take Away"
            else:
                doc.order_type = "Dine In"
    


# reload restaurant order page if submitted invoice is open there
def ro_reload_submit(doc, method):
    frappe.publish_realtime("reload_ro", {"name": doc.name})


def _doc_get(obj, field, default=None):
    if obj is None:
        return default
    if hasattr(obj, "get"):
        return obj.get(field, default)
    return getattr(obj, field, default)


def _persisted_invoice_state(doc):
    """Return the persisted DB snapshot for an existing POS Invoice, or None for a new doc."""
    is_new_fn = getattr(doc, "is_new", None)
    if callable(is_new_fn):
        try:
            if is_new_fn():
                return None
        except Exception:
            pass
    doc_name = _doc_get(doc, "name")
    if not doc_name:
        return None
    get_before = getattr(doc, "get_doc_before_save", None)
    if callable(get_before):
        try:
            prev = get_before()
            if prev is not None:
                return prev
        except Exception:
            pass
    try:
        row = frappe.db.get_value(
            "POS Invoice",
            doc_name,
            [
                "custom_serving_period",
                "custom_transaction_local_time",
                "custom_transaction_weekday",
                "selling_price_list",
                "ury_offline_captured_at",
                "order_type",
                "customer",
                "tax_category",
                "taxes_and_charges",
                "custom_tax_exempt",
                "restaurant_table",
                "posting_date",
                "posting_time",
            ],
            as_dict=True,
        )
        if isinstance(row, dict):
            return row
    except Exception:
        return None
    return None


def _persisted_item_tax_state(prev):
    """Return persisted item tax metadata keyed by child row name for direct-REST PUT checks."""
    if prev is None:
        return {}
    rows = _doc_get(prev, "items")
    if rows is None and _doc_get(prev, "name"):
        try:
            rows = frappe.get_all(
                "POS Invoice Item",
                filters={"parent": _doc_get(prev, "name")},
                fields=["name", "item_code", "item_tax_template", "item_tax_rate", "custom_tax_exempt"],
            )
        except Exception:
            rows = None
    state = {}
    for row in rows or []:
        row_name = _doc_get(row, "name")
        if not row_name:
            continue
        state[row_name] = {
            "item_code": (_doc_get(row, "item_code") or "").strip(),
            "item_tax_template": (_doc_get(row, "item_tax_template") or "").strip(),
            "item_tax_rate": (_doc_get(row, "item_tax_rate") or "").strip(),
            "custom_tax_exempt": int(float(_doc_get(row, "custom_tax_exempt") or 0)),
        }
    return state


def _is_privileged_clock_user():
    session = getattr(frappe, "session", None)
    user = getattr(session, "user", None)
    if user == "Administrator":
        return True
    get_roles = getattr(frappe, "get_roles", None)
    if callable(get_roles):
        try:
            roles = set(get_roles() or [])
            return "System Manager" in roles
        except Exception:
            return False
    return False


def _set_item_fields(item, values):
    set_fn = getattr(item, "set", None)
    if callable(set_fn):
        for k, v in values.items():
            set_fn(k, v)
    elif isinstance(item, dict):
        for k, v in values.items():
            item[k] = v
    else:
        for k, v in values.items():
            setattr(item, k, v)


def _lookup_authoritative_item_price(item_code, price_list, uom=None):
    if not item_code or not price_list:
        return None
    try:
        if uom:
            val = frappe.db.get_value(
                "Item Price",
                {"item_code": item_code, "price_list": price_list, "selling": 1, "uom": uom},
                "price_list_rate",
            )
            if val is not None:
                return flt(val)
        val = frappe.db.get_value(
            "Item Price",
            {"item_code": item_code, "price_list": price_list, "selling": 1},
            "price_list_rate",
        )
        if val is not None:
            return flt(val)
    except Exception:
        return None
    return None


def _persisted_authorized_price_rows(prev):
    """Return persisted child row names that already hold a server-verified #152 override/open/comp."""
    if prev is None:
        return set()
    rows = _doc_get(prev, "items")
    if rows is None and _doc_get(prev, "name"):
        try:
            rows = frappe.get_all(
                "POS Invoice Item",
                filters={"parent": _doc_get(prev, "name")},
                fields=[
                    "name",
                    "custom_price_overridden",
                    "custom_is_open_item",
                    "custom_is_complimentary",
                    "custom_price_override_approver",
                ],
            )
        except Exception:
            rows = None
    authorized = set()
    for row in rows or []:
        row_name = _doc_get(row, "name")
        if not row_name:
            continue
        if (
            int(float(_doc_get(row, "custom_price_overridden") or 0)) == 1
            or int(float(_doc_get(row, "custom_is_open_item") or 0)) == 1
            or int(float(_doc_get(row, "custom_is_complimentary") or 0)) == 1
            or bool((_doc_get(row, "custom_price_override_approver") or "").strip())
        ):
            authorized.add(row_name)
    return authorized


def _reprice_items_from_authoritative_price_list(
    doc, price_list, force_all=False, authorized_row_names=None, use_checkout_pricing=False
):
    """Resolve authoritative selling Item Price rates before tender hooks run.

    ``ury_pos_tender.before_validate`` calls ``calculate_taxes_and_totals()`` before
    ERPNext's ``set_missing_item_details(for_validate=True)`` runs, which coerces
    ``None`` rates to ``0.0`` and prevents ERPNext from backfilling ``Item Price``.
    Resolving directly from the authoritative ``selling_price_list`` ensures spoofed
    price-list overrides, forged rates on direct REST creates, and rate-omitted direct
    REST writes always bill the real selling price list rate (with active Pricing Rules
    evaluated by ERPNext next).
    """
    if use_checkout_pricing:
        from ury.ury.api.item_price import item_price_release_states, price_valid_on
        from ury.ury.doctype.ury_order.ury_order import invoice_pricing_date
        from ury.ury_pos.checkout_pricing import missing_item_price_rate

        posting_date = invoice_pricing_date(doc)
        release_states = None
    authorized = authorized_row_names or set()
    for item in _doc_get(doc, "items") or []:
        if int(float(_doc_get(item, "is_disposable") or 0)) == 1:
            continue
        if (
            _doc_get(item, "custom_line_role") == "Combo Upcharge"
            and (_doc_get(item, "custom_parent_line_key") or "").strip()
        ):
            # Combo Upcharge lines are authoritatively priced by validate_pos_invoice_modifiers
            # from URY Modifier Option (not standalone Item Price).
            continue
        row_name = _doc_get(item, "name")
        if row_name and row_name in authorized:
            continue
        needs_fill = force_all or (
            _doc_get(item, "price_list_rate") is None and _doc_get(item, "rate") is None
        )
        if not needs_fill:
            continue
        item_code = _doc_get(item, "item_code")
        if use_checkout_pricing:
            if release_states is None:
                release_states = item_price_release_states()
            price = price_valid_on(
                item_code, price_list, posting_date, *release_states, customer=_doc_get(doc, "customer")
            )
            auth_rate = (
                price.price_list_rate if price and price.price_list_rate is not None
                else missing_item_price_rate(item_code, price_list, posting_date)
            )
        else:
            auth_rate = _lookup_authoritative_item_price(item_code, price_list, uom=_doc_get(item, "uom"))
        if auth_rate is not None:
            updates = {"price_list_rate": auth_rate, "rate": auth_rate}
            if force_all:
                updates.update({
                    "pricing_rules": None,
                    "discount_percentage": 0,
                    "discount_amount": 0,
                    "ignore_pricing_rule": 0,
                })
            _set_item_fields(item, updates)
        elif force_all:
            _set_item_fields(item, {
                "price_list_rate": None,
                "rate": None,
                "pricing_rules": None,
                "discount_percentage": 0,
                "discount_amount": 0,
                "ignore_pricing_rule": 0,
            })


def enforce_authoritative_outlet_time(doc, method=None):
    """Server-authoritative outlet clock, serving period, price list, and order-type tax enforcement (G40/G41/G42).

    Runs in ``before_validate`` BEFORE ERPNext's ``set_pos_fields()`` and ``apply_pricing_rule()``
    so direct REST ``POST``/``PUT`` payloads can never spoof ``custom_transaction_local_time``,
    ``custom_transaction_weekday``, ``custom_serving_period``, ``ury_offline_captured_at``,
    ``set_posting_time``, ``selling_price_list``, item rates, or order-type taxes.
    """
    if int(float(_doc_get(doc, "is_return") or 0)) == 1:
        return
    if int(float(_doc_get(doc, "docstatus") or 0)) != 0:
        return

    pos_profile = (_doc_get(doc, "pos_profile") or "").strip() if isinstance(_doc_get(doc, "pos_profile"), str) else _doc_get(doc, "pos_profile")
    if pos_profile and (not _doc_get(doc, "branch") or not _doc_get(doc, "restaurant")):
        try:
            pp_vals = frappe.db.get_value("POS Profile", pos_profile, ["branch", "restaurant"], as_dict=True)
            if isinstance(pp_vals, dict):
                if not _doc_get(doc, "branch") and pp_vals.get("branch"):
                    doc.branch = pp_vals.get("branch")
                if not _doc_get(doc, "restaurant") and pp_vals.get("restaurant"):
                    doc.restaurant = pp_vals.get("restaurant")
        except Exception:
            pass

    if _doc_get(doc, "branch") and not _doc_get(doc, "restaurant"):
        try:
            rest = frappe.db.get_value("URY Restaurant", {"branch": _doc_get(doc, "branch")}, "name")
            if isinstance(rest, str) and rest:
                doc.restaurant = rest
        except Exception:
            pass

    if not _doc_get(doc, "restaurant") and not _doc_get(doc, "branch"):
        return

    flags = getattr(doc, "flags", None)
    trusted_offline = bool(getattr(flags, "ury_trusted_offline_capture", False))
    from ury.ury_pos.transfer_context import is_outlet_transfer

    server_ot_change = bool(getattr(flags, "ury_server_order_type_change", False))
    trusted_pricing = bool(getattr(flags, "ury_trusted_server_pricing", False))
    privileged_verified = bool(getattr(flags, "ury_privileged_action_verified", False))
    bill_split_or_merge = bool(
        getattr(frappe.flags, "ury_bill_split", False)
        or getattr(frappe.flags, "in_bill_merge_sync", False)
        or getattr(frappe.flags, "ury_qty_reduction", False)
        or getattr(frappe.flags, "ury_reopen_adjust_copy", False)
    )
    server_disc_write = bool(getattr(frappe.flags, "ury_server_discount_write", False))
    has_disc_approval = bool(
        getattr(flags, "discount_approval", None)
        or getattr(flags, "discount_removal", None)
    )
    is_super = _is_privileged_clock_user()

    prev = _persisted_invoice_state(doc)
    incoming_cap = _doc_get(doc, "ury_offline_captured_at")
    prev_cap = _doc_get(prev, "ury_offline_captured_at") if prev is not None else None
    incoming_pl = (_doc_get(doc, "selling_price_list") or "").strip()

    # Refuse forged #152 privileged item pricing or tax-exempt flags on untrusted REST writes.
    prev_item_tax = _persisted_item_tax_state(prev) if prev is not None else {}
    if (
        not (privileged_verified or trusted_pricing or bill_split_or_merge)
        and not is_super
        and not (getattr(frappe.flags, "in_patch", False) or getattr(frappe.flags, "in_migrate", False))
    ):
        if prev is None:
            for item in _doc_get(doc, "items") or []:
                if int(float(_doc_get(item, "is_disposable") or 0)) == 1:
                    continue
                if (
                    int(float(_doc_get(item, "custom_price_overridden") or 0)) == 1
                    or int(float(_doc_get(item, "custom_is_open_item") or 0)) == 1
                    or int(float(_doc_get(item, "custom_is_complimentary") or 0)) == 1
                    or bool((_doc_get(item, "custom_price_override_approver") or "").strip())
                ):
                    from ury.brand import coded_message

                    frappe.throw(
                        coded_message(
                            "POS-AUTH-REQUIRED",
                            frappe._("Privileged item pricing flags must go through the POS authorisation flow."),
                        ),
                        frappe.PermissionError,
                    )
                if int(float(_doc_get(item, "custom_tax_exempt") or 0)) == 1:
                    from ury.brand import coded_message

                    frappe.throw(
                        coded_message(
                            "POS-AUTH-REQUIRED",
                            frappe._("Item tax exemption must go through the POS authorisation flow."),
                        ),
                        frappe.PermissionError,
                    )
            if int(float(_doc_get(doc, "custom_tax_exempt") or 0)) == 1:
                from ury.brand import coded_message

                frappe.throw(
                    coded_message(
                        "POS-AUTH-REQUIRED",
                        frappe._("Tax exemption must go through the POS authorisation flow."),
                    ),
                    frappe.PermissionError,
                )
        else:
            for item in _doc_get(doc, "items") or []:
                if int(float(_doc_get(item, "is_disposable") or 0)) == 1:
                    continue
                row_name = _doc_get(item, "name")
                curr_item_exempt = int(float(_doc_get(item, "custom_tax_exempt") or 0))
                if row_name and row_name in prev_item_tax:
                    if curr_item_exempt != prev_item_tax[row_name]["custom_tax_exempt"]:
                        from ury.brand import coded_message

                        frappe.throw(
                            coded_message(
                                "POS-AUTH-REQUIRED",
                                frappe._("Item tax exemption must go through the POS authorisation flow."),
                            ),
                            frappe.PermissionError,
                        )
                elif curr_item_exempt == 1:
                    from ury.brand import coded_message

                    frappe.throw(
                        coded_message(
                            "POS-AUTH-REQUIRED",
                            frappe._("Item tax exemption must go through the POS authorisation flow."),
                        ),
                        frappe.PermissionError,
                    )

    # Validate ury_offline_captured_at: never honor client-supplied offline timestamps unless
    # POS Profile.ury_offline_capture == 1 and the timestamp is inside the user's open shift.
    if prev is not None:
        if not trusted_offline:
            if incoming_cap and str(incoming_cap) != str(prev_cap or ""):
                offline_enabled = bool(
                    pos_profile
                    and int(float(frappe.db.get_value("POS Profile", pos_profile, "ury_offline_capture") or 0)) == 1
                )
                if not offline_enabled:
                    from ury.brand import coded_message

                    frappe.throw(
                        coded_message(
                            "OFFLINE-CAPTURE-DISABLED",
                            frappe._("Offline capture is not enabled for this POS Profile."),
                        ),
                        frappe.ValidationError,
                    )
            doc.ury_offline_captured_at = prev_cap
    elif incoming_cap and not trusted_offline:
        offline_enabled = bool(
            pos_profile
            and int(float(frappe.db.get_value("POS Profile", pos_profile, "ury_offline_capture") or 0)) == 1
        )
        if not offline_enabled:
            from ury.brand import coded_message

            frappe.throw(
                coded_message(
                    "OFFLINE-CAPTURE-DISABLED",
                    frappe._("Offline capture is not enabled for this POS Profile."),
                ),
                frappe.ValidationError,
            )
        from ury.ury.doctype.ury_order.ury_order import _offline_capture_time

        doc.ury_offline_captured_at = _offline_capture_time(incoming_cap, pos_profile)

    from ury.ury_pos.dayparts import stamp_invoice_outlet_time

    validated_at = _doc_get(doc, "ury_offline_captured_at") if (
        trusted_offline or (prev is not None and prev_cap) or (prev is None and incoming_cap)
    ) else None

    if prev is not None:
        prev_time = (_doc_get(prev, "custom_transaction_local_time") or "").strip()
        prev_wd = (_doc_get(prev, "custom_transaction_weekday") or "").strip()
        prev_period = (_doc_get(prev, "custom_serving_period") or "").strip()
        prev_pl = (_doc_get(prev, "selling_price_list") or "").strip()

        if prev_time and prev_wd:
            doc.custom_transaction_local_time = prev_time
            doc.custom_transaction_weekday = prev_wd
            if not server_ot_change and not is_outlet_transfer(doc):
                doc.custom_serving_period = prev_period or None
        else:
            destination_period = doc.get("custom_serving_period")
            stamp_invoice_outlet_time(doc, at=validated_at, overwrite=True)
            if is_outlet_transfer(doc):
                doc.custom_serving_period = destination_period
            elif prev_period and not server_ot_change:
                doc.custom_serving_period = prev_period

        if not is_super and int(float(_doc_get(doc, "set_posting_time") or 0)) == 1:
            doc.set_posting_time = 0
            if not trusted_offline:
                if _doc_get(prev, "posting_date"):
                    doc.posting_date = _doc_get(prev, "posting_date")
                if _doc_get(prev, "posting_time"):
                    doc.posting_time = _doc_get(prev, "posting_time")

        if flags is not None:
            flags._ury_persisted_serving_period = prev_period
            flags._ury_persisted_price_list = prev_pl
            flags._ury_validated_at = validated_at
            flags._ury_auth_local_time = _doc_get(doc, "custom_transaction_local_time")
            flags._ury_auth_weekday = _doc_get(doc, "custom_transaction_weekday")
            flags._ury_auth_serving_period = _doc_get(doc, "custom_serving_period")
            if (trusted_offline or prev_cap) and validated_at is not None and getattr(flags, "_ury_offline_posting_dt", None) is None:
                flags._ury_offline_posting_dt = validated_at
                flags.ury_trusted_offline_capture = True
    else:
        stamp_meta = stamp_invoice_outlet_time(doc, at=validated_at, overwrite=True)
        if not is_super and int(float(_doc_get(doc, "set_posting_time") or 0)) == 1:
            doc.set_posting_time = 0
            if not trusted_offline and stamp_meta.get("local_dt"):
                doc.posting_date = stamp_meta["local_dt"].date()
                doc.posting_time = stamp_meta["local_time"]
        if flags is not None:
            flags._ury_persisted_serving_period = ""
            flags._ury_persisted_price_list = ""
            flags._ury_validated_at = validated_at
            flags._ury_auth_local_time = _doc_get(doc, "custom_transaction_local_time")
            flags._ury_auth_weekday = _doc_get(doc, "custom_transaction_weekday")
            flags._ury_auth_serving_period = _doc_get(doc, "custom_serving_period")
            if trusted_offline and validated_at is not None and getattr(flags, "_ury_offline_posting_dt", None) is None:
                flags._ury_offline_posting_dt = validated_at

    mapped_price_list = None
    if _doc_get(doc, "restaurant"):
        mapped_price_list = validate_price_list(doc, method)
    resolved_pl = (_doc_get(doc, "selling_price_list") or "").strip()
    if not resolved_pl and pos_profile:
        try:
            pp_pl = frappe.db.get_value("POS Profile", pos_profile, "selling_price_list")
            if isinstance(pp_pl, str) and pp_pl.strip():
                resolved_pl = pp_pl.strip()
        except Exception:
            pass
    order_type_changed = (
        prev is not None
        and ((_doc_get(doc, "order_type") or "").strip() != (_doc_get(prev, "order_type") or "").strip())
    )
    if resolved_pl and not (
        is_super
        or trusted_pricing
        or privileged_verified
        or server_ot_change
        or bill_split_or_merge
        or server_disc_write
        or has_disc_approval
    ):
        pl_corrected = resolved_pl != incoming_pl and bool(incoming_pl or mapped_price_list)
        channel_changed = bool(order_type_changed and mapped_price_list)
        if order_type_changed and not mapped_price_list and pos_profile:
            from ury.ury_pos.channel_pricing import channel_price_list_name

            profile = frappe.get_cached_doc("POS Profile", pos_profile)
            channel_changed = bool(channel_price_list_name(profile, _doc_get(prev, "order_type")))
        authorized_rows = _persisted_authorized_price_rows(prev)
        _reprice_items_from_authoritative_price_list(
            doc,
            resolved_pl,
            force_all=(prev is None or pl_corrected or channel_changed),
            authorized_row_names=authorized_rows,
            use_checkout_pricing=bool(mapped_price_list or channel_changed),
        )

    # G42 direct-REST hardening: ensure direct POST /api/resource/POS Invoice (or PUT tampering
    # with order_type, customer, header taxes, or item_tax_template/item_tax_rate) resolves
    # authoritative taxes server-side and overwrites tampered item tax templates fail-closed.
    if pos_profile and not (
        trusted_pricing
        or privileged_verified
        or server_ot_change
        or bill_split_or_merge
        or (is_super and prev is None and bool(_doc_get(doc, "taxes")))
    ):
        prev_is_exempt = prev is not None and int(float(_doc_get(prev, "custom_tax_exempt") or 0)) == 1
        customer_changed = (
            prev is not None
            and bool((_doc_get(prev, "customer") or "").strip())
            and ((_doc_get(doc, "customer") or "").strip() != (_doc_get(prev, "customer") or "").strip())
        )
        tax_tampered = False
        if prev is not None and not prev_is_exempt:
            prev_tc = (_doc_get(prev, "tax_category") or "").strip()
            prev_tpl = (_doc_get(prev, "taxes_and_charges") or "").strip()
            curr_tc = (_doc_get(doc, "tax_category") or "").strip()
            curr_tpl = (_doc_get(doc, "taxes_and_charges") or "").strip()
            if (prev_tc and curr_tc != prev_tc) or (prev_tpl and curr_tpl != prev_tpl):
                tax_tampered = True
            elif prev_tpl and not (_doc_get(doc, "taxes") or []):
                tax_tampered = True
            else:
                for item in _doc_get(doc, "items") or []:
                    if int(float(_doc_get(item, "is_disposable") or 0)) == 1:
                        continue
                    if int(float(_doc_get(item, "custom_tax_exempt") or 0)) == 1:
                        continue
                    row_name = _doc_get(item, "name")
                    curr_itpl = (_doc_get(item, "item_tax_template") or "").strip()
                    curr_irate = (_doc_get(item, "item_tax_rate") or "").strip()
                    if not row_name or row_name not in prev_item_tax:
                        if curr_itpl or (curr_irate and curr_irate != "{}"):
                            tax_tampered = True
                            break
                    else:
                        prev_row_tax = prev_item_tax[row_name]
                        if (
                            curr_itpl != prev_row_tax["item_tax_template"]
                            or (curr_irate != prev_row_tax["item_tax_rate"] and curr_irate not in ("", "{}"))
                        ):
                            tax_tampered = True
                            break

        if prev is None or order_type_changed or customer_changed or tax_tampered:
            profile_doc = None
            try:
                profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)
            except Exception:
                try:
                    profile_doc = frappe.get_doc("POS Profile", pos_profile)
                except Exception:
                    profile_doc = None
            if (
                profile_doc is not None
                and hasattr(profile_doc, "get")
                and isinstance(profile_doc.get("name"), str)
            ):
                if (
                    not _doc_get(doc, "company")
                    and isinstance(profile_doc.get("company"), str)
                    and profile_doc.get("company")
                ):
                    doc.company = profile_doc.get("company")
                # Never trust client-supplied tax_category / taxes_and_charges on untrusted new
                # REST POSTs or tampered non-exempt PUTs (prevents source=="default" bypass).
                if (prev is None or tax_tampered) and not prev_is_exempt and int(float(_doc_get(doc, "custom_tax_exempt") or 0)) != 1:
                    doc.tax_category = ""
                    doc.taxes_and_charges = ""
                from ury.ury_pos.tax_determination import apply_order_type_tax

                apply_order_type_tax(
                    doc,
                    profile_doc,
                    reset_non_exempt_item_taxes=True,
                )


def validate_price_list(doc, method):
    """Set the authoritative list and return its name when a channel mapping supplied it.

    Resolution mirrors how sync_order prices a line, so validate never re-prices a check from
    another menu: an aggregator check uses its Aggregator Settings price list; a table check
    uses its room's menu when the restaurant prices by room; a counter check uses its order
    type's menu when the restaurant prices by order type; otherwise the active menu. The
    menu's enabled Price List is the check's price list.

    Open-check Serving Period rate stability (G40) ONLY honors persisted DB state (never
    client-submitted ``custom_serving_period`` or ``selling_price_list`` on REST POST/PUT).
    """
    from ury.ury_pos.transfer_context import is_outlet_transfer

    # rebind_outlet already resolved the destination menu and repriced the lines.
    if is_outlet_transfer(doc) or not doc.restaurant:
        return

    flags = getattr(doc, "flags", None)
    server_ot_change = bool(getattr(flags, "ury_server_order_type_change", False))

    def _finish(pl):
        doc.selling_price_list = pl
        if flags is not None:
            flags.ury_authoritative_price_list = pl

    profile_name = _doc_get(doc, "pos_profile")
    if profile_name:
        from ury.ury_pos.channel_pricing import resolve_channel_price_list

        channel_price_list = resolve_channel_price_list(
            frappe.get_cached_doc("POS Profile", profile_name), doc.order_type, invoice_currency=_doc_get(doc, "currency")
        )
        if channel_price_list:
            _finish(channel_price_list)
            return channel_price_list

    if doc.order_type == "Aggregators":
        price_list = frappe.db.get_value(
            "Aggregator Settings",
            {"customer": doc.customer, "parent": doc.branch, "parenttype": "Branch"},
            "price_list",
        )

        if not price_list:
            frappe.throw(
                f"Price list for customer {doc.customer} in branch {doc.branch} not found in Aggregator Settings."
            )

        _finish(price_list)
        return

    from ury.ury_pos.dayparts import (
        allowed_price_lists_for_period,
        get_serving_periods,
        resolve_active_serving_period,
    )

    serving_periods = get_serving_periods(doc.restaurant)
    persisted_period = ""
    persisted_pl = ""
    validated_at = getattr(flags, "_ury_validated_at", None) if flags is not None else None

    if serving_periods and not server_ot_change:
        if flags is not None and hasattr(flags, "_ury_persisted_serving_period"):
            persisted_period = (getattr(flags, "_ury_persisted_serving_period", "") or "").strip()
            persisted_pl = (getattr(flags, "_ury_persisted_price_list", "") or "").strip()
        else:
            prev = _persisted_invoice_state(doc)
            if prev is not None:
                persisted_period = (_doc_get(prev, "custom_serving_period") or "").strip()
                persisted_pl = (_doc_get(prev, "selling_price_list") or "").strip()

    stamped_allowed_pls = (
        allowed_price_lists_for_period(doc.restaurant, persisted_period) if persisted_period else set()
    )
    if stamped_allowed_pls and persisted_pl:
        # Open-check rate stability (G40): ONLY a persisted open check's stamped Serving Period
        # and persisted enabled Price List are preserved across period boundaries.
        if persisted_pl in stamped_allowed_pls and frappe.db.get_value("Price List", persisted_pl, "enabled"):
            _finish(persisted_pl)
            return

    menu_name = None
    if doc.restaurant_table:
        if frappe.db.get_value("URY Restaurant", doc.restaurant, "room_wise_menu"):
            room = frappe.db.get_value("URY Table", doc.restaurant_table, "restaurant_room")
            menu_name = frappe.db.get_value(
                "Menu for Room", {"parent": doc.restaurant, "room": room}, "menu"
            )
            if menu_name:
                _finish(frappe.db.get_value("Price List", dict(restaurant_menu=menu_name, enabled=1)))
                return

    if serving_periods:
        active_period = resolve_active_serving_period(
            doc.restaurant,
            order_type=_doc_get(doc, "order_type"),
            branch=_doc_get(doc, "branch"),
            at=validated_at,
        )
        if active_period and (active_period.get("price_list_override") or active_period.get("menu")):
            if active_period.get("price_list_override"):
                _finish(active_period["price_list_override"])
                return
            sp_pl = frappe.db.get_value(
                "Price List", dict(restaurant_menu=active_period["menu"], enabled=1)
            )
            if sp_pl:
                _finish(sp_pl)
                return

    if not doc.restaurant_table and frappe.db.get_value("URY Restaurant", doc.restaurant, "order_type_wise_menu"):
        menu_name = frappe.db.get_value(
            "Order Type Menu", {"parent": doc.restaurant, "order_type": doc.order_type}, "menu"
        )

    menu_name = menu_name or frappe.db.get_value("URY Restaurant", doc.restaurant, "active_menu")

    _finish(frappe.db.get_value("Price List", dict(restaurant_menu=menu_name, enabled=1)))


def restrict_existing_order(doc, event):
    if not doc.restaurant_table:
        return

    if getattr(frappe.flags, "ury_bill_split", False):
        return

    if doc.get("custom_split_from"):
        source = frappe.db.get_value(
            "POS Invoice",
            doc.custom_split_from,
            ["docstatus", "restaurant_table"],
            as_dict=True,
        )
        if (
            source
            and source.docstatus == 0
            and (source.restaurant_table or "") == (doc.restaurant_table or "")
        ):
            return

    # Enforce table reservation buffer lock check for Dine In orders
    if (doc.order_type or "Dine In") == "Dine In" and doc.restaurant_table:
        from ury.ury.api.table_lifecycle import assert_table_seatable
        from ury.ury.api.table_reservation import check_table_reservation, parse_to_datetime

        assert_table_seatable(doc.restaurant_table, doc.get("branch"))
        active_res = check_table_reservation(doc.restaurant_table)
        if active_res and active_res.get("is_lock_window_active") and active_res.get("status") == "Confirmed":
            res_time_raw = active_res.get("reserved_at")
            formatted_res_time = ""
            if res_time_raw:
                try:
                    res_dt = parse_to_datetime(res_time_raw)
                    formatted_res_time = res_dt.strftime("%I:%M %p").lstrip("0")
                except Exception:
                    formatted_res_time = str(res_time_raw)
            frappe.throw(
                frappe._("Table {0} is reserved for {1}. Please choose another table.").format(
                    doc.restaurant_table, formatted_res_time
                )
            )

    invoice_exist = frappe.db.exists(
        "POS Invoice",
        {
            "restaurant_table": doc.restaurant_table,
            "docstatus": 0,
            "invoice_printed": 0,
        },
    )
    if invoice_exist:
        frappe.throw(
            ("Table {0} has an existing invoice").format(doc.restaurant_table)
        )

def validate_table_reservation_lock(doc, method):
    if not doc.restaurant_table or (doc.order_type or "Dine In") != "Dine In":
        return

    # Check on new document or if table was changed
    if doc.is_new() or doc.has_value_changed("restaurant_table"):
        from ury.ury.api.table_reservation import check_table_reservation, parse_to_datetime
        active_res = check_table_reservation(doc.restaurant_table)
        if active_res and active_res.get("is_lock_window_active") and active_res.get("status") == "Confirmed":
            res_time_raw = active_res.get("reserved_at")
            formatted_res_time = ""
            if res_time_raw:
                try:
                    res_dt = parse_to_datetime(res_time_raw)
                    formatted_res_time = res_dt.strftime("%I:%M %p").lstrip("0")
                except Exception:
                    formatted_res_time = str(res_time_raw)
            frappe.throw(
                frappe._("Table {0} is reserved for {1}. Please choose another table.").format(
                    doc.restaurant_table, formatted_res_time
                )
            )

def sync_merged_invoice(doc):
    if getattr(frappe.flags, "in_bill_merge_sync", False):
        return

    linked_invoice = doc.custom_merged_pos_invoice
    if not linked_invoice:
        return

    frappe.flags.in_bill_merge_sync = True

    try:
        if not frappe.db.exists("POS Invoice", linked_invoice):
            return

        target = frappe.get_doc("POS Invoice", linked_invoice)

        # A partner that already posted has nothing left to mirror.
        if target.docstatus != 0:
            return

        # sync invoice printed
        target.invoice_printed = doc.invoice_printed

        # The partner keeps the tenders make_invoice allocated and saved on it; the
        # primary's tender rows are the primary's, never copied onto the partner.

        # The linked document is a separate instance with its own precision cache.
        from ury.ury_pos.discount import with_currency_precision

        from ury.ury_pos.guest_check import mirroring_print_state, settling_check

        target.custom_printing_time = getattr(doc, "custom_printing_time", None) if doc.invoice_printed else None
        with with_currency_precision(target), mirroring_print_state(target):
            if doc.docstatus == 1:
                target.flags.ignore_validate_update_after_submit = True
            target.save(ignore_permissions=True)
            if doc.docstatus == 1:
                with settling_check(target):
                    target.submit()

        frappe.publish_realtime(
            "pos_invoice_updated",
            {
                "name": target.name,
                "docstatus": target.docstatus,
                "paid_amount": target.paid_amount,
                "invoice_printed": target.invoice_printed
            }
        )

    except Exception:
        # One guest bill posts both halves or neither: a partner that cannot post stops
        # the primary posting.
        if doc.docstatus == 1:
            raise
        frappe.log_error(
            frappe.get_traceback(),
            "Merged Invoice Sync Failed"
        )
        # Don't re-raise a draft save: this is an on_update hook, and other
        # linked-record sync hooks in this module (e.g.
        # release_merged_tables) deliberately swallow failures so a
        # secondary sync problem can't block the primary POS Invoice's own
        # draft save. Still make sure operators are notified, since the
        # success publish_realtime above never fires on this path.
        #
        # linked_invoice is assigned before this try block starts, so it is
        # always bound here. The publish_realtime call is still wrapped in
        # its own try/except so a failure in this visibility notification
        # itself (e.g. the realtime transport being unavailable) can never
        # raise out of this except handler and mask the original error.
        try:
            frappe.publish_realtime(
                "pos_invoice_sync_failed",
                {
                    "name": doc.name,
                    "linked_invoice": linked_invoice,
                }
            )
        except Exception:
            frappe.log_error(
                frappe.get_traceback(),
                "Merged Invoice Sync Failure Notification Failed"
            )

    finally:
        frappe.flags.in_bill_merge_sync = False


def on_update(doc, method):
    pending = getattr(doc, "_ury_direct_void", None)
    if isinstance(pending, tuple) and pending[0] is _DIRECT_VOID:
        from ury.ury_pos.void_events import record_void_events

        _, before, changes, privilege, approver = pending
        record_void_events(before, changes, privilege=privilege, approver=approver, channel="Desk / REST")
        doc._ury_direct_void = None
    sync_merged_invoice(doc)


def on_submit(doc, method):
    sync_merged_invoice(doc)
    release_merged_tables(doc)

def release_merged_tables(doc):

    invoices = [doc]

    if doc.custom_merged_pos_invoice:
        try:
            invoices.append(
                frappe.get_doc(
                    "POS Invoice",
                    doc.custom_merged_pos_invoice
                )
            )
        except Exception:
            pass

    for invoice in invoices:

        # only release dine in tables
        if invoice.order_type != "Dine In":
            continue

        if not invoice.restaurant_table:
            continue

        from ury.ury.api.table_lifecycle import open_checks_on
        if any(check.name != invoice.name for check in open_checks_on([invoice.restaurant_table])):
            continue

        frappe.db.set_value(
            "URY Table",
            invoice.restaurant_table,
            {
                "occupied": 0,
                "seating_checks": "[]",
                "latest_invoice_time": None,
            },
            update_modified=False,
        )