import frappe


def execute(filters=None):
    columns = [
        "Invoice:Link/POS Invoice:160",
        "Date:Date:100",
        "Time:Time:100",
        "Customer:Link/Customer:160",
        "Order Type:Data:110",
        "Table:Data:100",
        "Grand Total:Currency:120",
        "Status:Data:110",
    ]
    branch = (filters or {}).get("branch")
    if not isinstance(branch, str) or not branch.strip():
        return columns, []

    rows = frappe.db.sql(
        """
        SELECT
            a.name, a.posting_date, a.posting_time, a.customer,
            IFNULL(a.order_type, ''), IFNULL(a.restaurant_table, ''),
            a.grand_total, a.status
        FROM `tabPOS Invoice` a
        WHERE a.docstatus = 1 AND a.branch = %(branch)s
        ORDER BY a.creation DESC
        LIMIT 10
        """,
        {"branch": branch.strip()},
    )
    return columns, [list(row) for row in rows]
