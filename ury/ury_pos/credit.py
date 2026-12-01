"""Trade receivables for POS settlement, in the company's currency."""

import frappe
from frappe.utils import cint, flt, getdate, today


CUSTOMER_CREDIT_LIMIT_ORDER = "idx asc, name asc"
CASHIER_ROLES = {"URY Cashier", "URY Manager"}


def default_accounts(profile):
    return {
        profile.get("customer"),
        *(row.customer for row in profile.get("custom_order_type_customers") or []),
    }


def require_credit_access(profile):
    from ury.ury_pos.api import getBranch

    roles = set(frappe.get_roles())
    assigned = {row.user for row in profile.get("applicable_for_users") or []}
    billing_roles = {row.role for row in profile.get("role_allowed_for_billing") or []}
    if (
        not CASHIER_ROLES.intersection(roles)
        or not profile.allow_partial_payment
        or profile.disabled
        or not profile.branch
        or profile.branch != getBranch()
        or (assigned and frappe.session.user not in assigned)
        or (billing_roles and not billing_roles.intersection(roles))
    ):
        frappe.throw(
            "Not permitted to charge accounts on this till.", frappe.PermissionError
        )


def is_credit_held(customer):
    status = frappe.db.get_value(
        "Customer", customer, ["is_frozen", "on_hold", "release_date"], as_dict=True
    )
    return bool(status and (
        cint(status.is_frozen) == 1 or (
            cint(status.on_hold) == 1
            and (not status.release_date or getdate(today()) < getdate(status.release_date))
        )
    ))


def overdue_limit_exceeded(customer, company):
    if cint(frappe.db.get_single_value("Accounts Settings", "enable_overdue_billing_threshold")) != 1:
        return False, 0.0, 0.0

    def threshold_for(parenttype, parent):
        return flt(frappe.db.get_value(
            "Customer Credit Limit", {"parenttype": parenttype, "parent": parent, "company": company},
            "overdue_billing_threshold",
        ))

    threshold = threshold_for("Customer", customer)
    if not threshold:
        group = frappe.get_cached_value("Customer", customer, "customer_group")
        if group:
            threshold = threshold_for("Customer Group", group)
    if threshold <= 0:
        return False, 0.0, threshold
    try:
        from erpnext.selling.doctype.customer.customer import get_customer_overdue_amount
    except ImportError:
        # Keep payment allocations in the net even when they have no due date.
        rows = frappe.db.sql(
            """SELECT SUM(net) FROM (
                SELECT SUM(amount) AS net FROM `tabPayment Ledger Entry`
                WHERE company=%s AND party_type='Customer' AND party=%s
                  AND delinked=0 AND account_type='Receivable'
                GROUP BY against_voucher_type, against_voucher_no
                HAVING SUM(amount)>0 AND MAX(CASE WHEN voucher_type=against_voucher_type
                    AND voucher_no=against_voucher_no THEN due_date END)<%s
            ) overdue""", (company, customer, today()),
        )
        amount = flt(rows[0][0])
    else:
        amount = flt(get_customer_overdue_amount(customer, company))
    return amount > threshold, amount, threshold


def enforce_credit_status(customer, company, disabled):
    if cint(disabled):
        frappe.throw("[POS-CREDIT-002] " + frappe._("This customer is inactive."), frappe.ValidationError)
    if is_credit_held(customer):
        frappe.throw("[POS-CREDIT-005] " + frappe._("This customer account is on credit hold."), frappe.ValidationError)
    if overdue_limit_exceeded(customer, company)[0]:
        frappe.throw(
            "[POS-CREDIT-006] " + frappe._("This customer account has overdue invoices exceeding the allowed overdue limit."),
            frappe.ValidationError,
        )


def credit_limit(customer, company):
    limit = flt(
        frappe.db.get_value(
            "Customer Credit Limit",
            {
                "parenttype": "Customer",
                "parentfield": "credit_limits",
                "parent": customer,
                "company": company,
                "credit_limit": [">", 0],
            },
            "credit_limit",
            order_by=CUSTOMER_CREDIT_LIMIT_ORDER,
            for_update=True,
        )
    )
    if limit > 0:
        return limit
    group = frappe.db.get_value("Customer", customer, "customer_group")
    if isinstance(group, str) and group:
        return flt(
            frappe.db.get_value(
                "Customer Credit Limit",
                {
                    "parenttype": "Customer Group",
                    "parentfield": "credit_limits",
                    "parent": group,
                    "company": company,
                },
                "credit_limit",
            )
        )
    return limit


def _is_checkread_error(exc: Exception) -> bool:
    args = getattr(exc, "args", ())
    if args and args[0] == 1020:
        return True
    return "1020" in str(exc) and "changed since last read" in str(exc).lower()


def _committed_exposure(customer, company, exclude=""):
    """Read current committed exposure (GL Receivable + unconsolidated POS Invoices)
    on a fresh short-lived MariaDB connection so concurrent REPEATABLE READ
    transactions holding the Customer row lock see freshly committed invoices
    without hitting MariaDB 11.8 errno 1020 (ER_CHECKREAD)."""
    from frappe.database.database import Database

    if not isinstance(frappe.db, Database):
        return None
    create_conn = getattr(frappe.db, "create_connection", None)
    if not callable(create_conn):
        return None
    conn = None
    try:
        conn = create_conn()
        with conn.cursor() as cur:
            cur.execute(
                """SELECT SUM((CASE WHEN is_return = 1 THEN
                     LEAST(0, COALESCE(NULLIF(rounded_total, 0), grand_total) - paid_amount)
                   ELSE outstanding_amount END) * conversion_rate)
                 FROM `tabPOS Invoice`
                 WHERE customer=%s AND company=%s AND docstatus=1
                   AND IFNULL(consolidated_invoice, '')='' AND status!='Consolidated' AND name!=%s""",
                (customer, company, exclude),
            )
            pending_row = cur.fetchone()
            pending_val = flt(pending_row[0]) if pending_row else 0.0

            cur.execute(
                """SELECT SUM(gle.debit - gle.credit)
                 FROM `tabGL Entry` gle
                 INNER JOIN `tabAccount` acc ON acc.name = gle.account
                 WHERE gle.party_type='Customer' AND gle.party=%s AND gle.company=%s
                   AND IFNULL(gle.is_cancelled, 0)=0 AND acc.account_type='Receivable'""",
                (customer, company),
            )
            gl_row = cur.fetchone()
            gl_val = flt(gl_row[0]) if gl_row else 0.0
            return gl_val + pending_val
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def balance(customer, company, exclude="", *, current=False):
    from erpnext.selling.doctype.customer.customer import get_customer_outstanding

    try:
        from kamra.credit import customer_in_house_exposure
    except ImportError:
        customer_in_house_exposure = None
    in_house = flt(customer_in_house_exposure(customer, company)) if callable(customer_in_house_exposure) else 0.0

    # Native POS clamps a return's outstanding to zero. Only its unrefunded
    # portion offsets AR; a cash-refunded return has no receivable effect.
    sql = """SELECT SUM((CASE WHEN is_return = 1 THEN
                 LEAST(0, COALESCE(NULLIF(rounded_total, 0), grand_total) - paid_amount)
               ELSE outstanding_amount END) * conversion_rate)
             FROM `tabPOS Invoice` WHERE customer=%s AND company=%s AND docstatus=1
               AND IFNULL(consolidated_invoice, '')='' AND status!='Consolidated' AND name!=%s"""
    try:
        pending = frappe.db.sql(
            sql + (" FOR UPDATE" if current else ""), (customer, company, exclude)
        )
        in_txn_total = get_customer_outstanding(
            customer, company, ignore_outstanding_sales_order=True
        ) + flt(pending[0][0])
    except Exception as exc:
        if not (current and _is_checkread_error(exc)):
            raise
        committed = _committed_exposure(customer, company, exclude)
        if committed is not None:
            return committed + in_house
        raise

    if current:
        committed = _committed_exposure(customer, company, exclude)
        if committed is not None:
            return max(in_txn_total, committed) + in_house
    return in_txn_total + in_house
