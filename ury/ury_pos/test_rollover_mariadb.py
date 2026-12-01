"""Run against a disposable migrated v16 site with business-date fields installed.

Set URY_ROLL_TEST_SITE and run from the bench sites directory. Two independent
connections hold outlet A's locks through the entire outlet C posting.
"""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4
from unittest.mock import patch

import frappe
from ury.ury.class_overrides.pos_invoice import CustomPOSInvoice
from ury.ury_pos import business_date as dates


@unittest.skipUnless(os.environ.get("URY_ROLL_TEST_SITE"), "requires disposable MariaDB test site")
class TestIndependentOutletPayment(unittest.TestCase):
    def connect(self):
        frappe.init(site=os.environ["URY_ROLL_TEST_SITE"])
        frappe.connect()
        frappe.db.sql("SET SESSION innodb_snapshot_isolation=ON")
        frappe.db.sql("SET SESSION innodb_lock_wait_timeout=2")

    def setUp(self):
        self.connect()
        self.addCleanup(frappe.destroy)
        self.prefix = "U1-" + uuid4().hex
        self.addCleanup(self.cleanup_rows)
        now = frappe.utils.now_datetime()
        self.day = now.date()
        self.start = now - timedelta(minutes=5)
        for outlet in ("A", "C"):
            key = self.prefix + outlet
            day = self.day - timedelta(days=1) if outlet == "A" else self.day
            frappe.db.sql("""INSERT INTO `tabPOS Opening Entry`
                (name,docstatus,status,pos_profile,period_start_date,custom_business_date)
                VALUES (%s,1,'Open',%s,%s,%s)""", (key,key,self.start,day))
            frappe.db.sql("""INSERT INTO `tabPOS Invoice` (name,docstatus,pos_profile,
                custom_business_date,posting_date,posting_time) VALUES (%s,0,%s,%s,%s,%s)""",
                (key,key,day,self.day,now.time()))
        frappe.db.commit()

    def cleanup_rows(self):
        frappe.db.rollback()
        for key in (self.prefix+"A", self.prefix+"C"):
            frappe.db.delete("Comment", {"reference_doctype":"POS Opening Entry","reference_name": key})
            frappe.db.delete("Sales Invoice Payment", {"parent":key, "parenttype":"POS Invoice"})
            frappe.db.delete("POS Invoice", key)
            frappe.db.delete("POS Opening Entry", key)
        frappe.db.commit()

    def post_other_payment(self):
        self.connect()
        try:
            key = self.prefix+"C"
            invoice = frappe.get_doc("POS Invoice", key)
            invoice.docstatus = 1
            with patch("ury.ury.class_overrides.pos_invoice.hotel_business_date", return_value=self.day):
                CustomPOSInvoice.validate_pos_opening_entry(invoice)
            invoice.append("payments", {"mode_of_payment":"Cash","amount":7}).db_insert()
            invoice.db_update()
            frappe.db.commit()
            return frappe.db.get_value("POS Invoice", key, "docstatus")
        finally:
            frappe.destroy()

    def check_concurrent_payment(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertEqual(pool.submit(self.post_other_payment).result(timeout=15), 1)

    def test_roll_at_a_does_not_block_payment_at_c(self):
        opening = dates._locked_opening(self.prefix+"A")
        self.assertTrue(dates._roll(opening, self.day-timedelta(days=1), self.day))
        self.check_concurrent_payment()

    def test_close_at_a_does_not_block_payment_at_c(self):
        from ury.ury_pos.till_controls import _lock_opening_entry_for_close

        opening = _lock_opening_entry_for_close(self.prefix+"A", ["name","status"])
        frappe.db.set_value("POS Opening Entry", opening.name, "status", "Closed")
        self.check_concurrent_payment()
