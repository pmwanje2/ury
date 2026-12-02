import frappe


def execute():
    # Earlier clients charged each prepared snapshot. Recover only counters
    # explained entirely by unconfirmed receipts, preserving network reservations.
    frappe.db.sql("""
        UPDATE `tabPOS Invoice` i
        JOIN (
            SELECT invoice, COUNT(DISTINCT print_number) AS attempts,
                   MAX(print_number) AS last_number, MAX(delivered) AS delivered
            FROM `tabURY Receipt Delivery` GROUP BY invoice
        ) r ON r.invoice = i.name
        SET i.custom_bill_print_count = 0
        WHERE i.docstatus = 0 AND i.invoice_printed = 0 AND i.custom_printing_time IS NULL
          AND r.delivered = 0 AND i.custom_bill_print_count = r.attempts
          AND r.last_number = r.attempts
    """)
