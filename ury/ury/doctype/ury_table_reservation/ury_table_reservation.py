# Copyright (c) 2026, Tridz Technologies Pvt. Ltd and contributors
# For license information, please see license.txt

from ury.ury.api.seating_membership import set_table_seating
import json

import frappe
from frappe.model.document import Document
from frappe import _
from frappe.utils import now_datetime, get_datetime

# The moves the system makes by its own rule, never by a user's choice: the
# site clock's No Show after the grace period (process_reservation_no_shows)
# and the closed check's Seated -> Completed (complete_seated_reservation_on_submit).
SYSTEM_TRANSITIONS = frozenset({("Confirmed", "No Show"), ("Seated", "Completed")})


class URYTableReservation(Document):
    def before_insert(self):
        from ury.ury.api.table_reservation import lock_reservation_tables

        lock_reservation_tables([self.reserved_table])

    def _save(self, *args, **kwargs):
        if not self.is_new():
            from ury.ury.api.table_reservation import lock_reservation_tables

            previous_table = frappe.db.get_value(self.doctype, self.name, "reserved_table")
            lock_reservation_tables([previous_table, self.reserved_table])
        return super()._save(*args, **kwargs)

    def validate(self):
        from ury.ury.api.table_reservation import ensure_reservations_enabled

        self.set_defaults()
        ensure_reservations_enabled(self.branch)
        before = self.get_doc_before_save()
        if before and before.branch != self.branch:
            ensure_reservations_enabled(before.branch)
        if before and bool(before.get("is_waitlist")) != bool(self.get("is_waitlist")):
            frappe.throw(_("The reservation type cannot be changed."))
        if self.get("is_waitlist"):
            from ury.ury.api.table_reservation import validate_waitlist_phone

            self.customer_phone = validate_waitlist_phone(self.customer_phone)
            if self.requested_room and frappe.db.get_value("URY Room", self.requested_room, "branch") != self.branch:
                frappe.throw(_("The requested room does not belong to this outlet."))
            if not self.flags.get("ury_waitlist_action") and (
                not before or (self.status != before.status and self.status in ("Waiting", "Waitlist Notified", "Seated"))
            ):
                frappe.throw(_("Use the wait list to manage this party."))
        self.validate_mandatory_fields()
        self.validate_status_transitions()
        self.validate_table_branch()
        self.validate_conflicts()

    def set_defaults(self):
        if not self.reserved_at:
            self.reserved_at = now_datetime()
        if not self.reserved_by:
            self.reserved_by = frappe.session.user
        if not self.no_of_pax or self.no_of_pax < 1:
            self.no_of_pax = 1
        if not self.status:
            self.status = "Confirmed"

        # If branch not set, try to infer from table or room
        if not self.branch and self.reserved_table:
            t_branch = frappe.db.get_value("URY Table", self.reserved_table, "branch")
            if not t_branch:
                t_room = frappe.db.get_value("URY Table", self.reserved_table, "restaurant_room")
                if t_room:
                    t_branch = frappe.db.get_value("URY Room", t_room, "branch")
            self.branch = t_branch

        # If customer_name not set, try to fetch from customer
        if not self.customer_name and self.customer:
            self.customer_name = frappe.db.get_value("Customer", self.customer, "customer_name") or self.customer

        # If customer_phone not set, try to fetch mobile from Customer
        if not self.customer_phone and self.customer:
            self.customer_phone = frappe.db.get_value("Customer", self.customer, "mobile_number") or ""

    def validate_mandatory_fields(self):
        if not self.customer and not self.is_waitlist:
            frappe.throw(_("Please select a customer."))
        if not self.customer_phone:
            frappe.throw(_("Please enter the customer's phone number."))
        if not self.no_of_pax or int(self.no_of_pax) < 1:
            frappe.throw(_("Please enter a valid number of persons."))
        if not self.reserved_table and (not self.is_waitlist or self.status == "Seated"):
            frappe.throw(_("Please select a table."))
        if self.is_waitlist and (self.quoted_wait_minutes or 0) < 0:
            frappe.throw(_("Quoted wait must be non-negative."))
        if not self.reserved_at:
            frappe.throw(_("Please select a reservation time."))
        if self.status == "Cancelled" and not (self.cancel_reason or "").strip():
            frappe.throw(_("Please enter a cancellation reason."))

    def validate_table_branch(self):
        if self.reserved_table:
            table_branch = frappe.db.get_value("URY Table", self.reserved_table, "branch")
            if not table_branch:
                table_room = frappe.db.get_value("URY Table", self.reserved_table, "restaurant_room")
                if table_room:
                    table_branch = frappe.db.get_value("URY Room", table_room, "branch")

            if table_branch and self.branch and table_branch != self.branch:
                frappe.throw(_("Table {0} does not belong to branch {1}.").format(self.reserved_table, self.branch))
            if not self.branch:
                self.branch = table_branch

    def validate_status_transitions(self):
        if self.is_new():
            if self.get("is_waitlist"):
                self.status = "Waiting"
                return
            if self.status not in ("Requested", "Confirmed", "Active"):
                self.status = "Confirmed"
            return

        old_doc = self.get_doc_before_save()
        if not old_doc:
            return

        old_status = old_doc.status
        new_status = self.status

        if old_status == new_status:
            return

        if not self.get("is_waitlist") and new_status in ("Waiting", "Waitlist Notified"):
            frappe.throw(_("Only walk-in parties can join the wait list."))

        allowed_transitions = {
            "Waiting": ["Waitlist Notified", "Seated", "Cancelled"],
            "Waitlist Notified": ["Seated", "Cancelled"],
            "Requested": ["Confirmed", "Cancelled"],
            "Active": ["Completed", "Cancelled", "No Show"],
            "Confirmed": ["Seated", "Cancelled", "No Show"],
            # Unseat (back to Confirmed) returns a party seated by mistake.
            "Seated": ["Completed", "Confirmed"],
            "Completed": [],
            "Cancelled": [],
            "No Show": [],
        }

        # Completing, cancelling or marking No Show by hand needs the user's own
        # privilege (or a verified in-process Manager PIN approval), whatever
        # the save path; only a system transition does not.
        transition = (old_status, new_status)
        if not (transition in SYSTEM_TRANSITIONS and getattr(self.flags, "system_transition", None) == transition):
            from ury.ury.api.table_reservation import is_user_authorized_to_set_status
            from ury.ury_pos.privileged_auth import has_verified_approval

            pin_approved = new_status in ("Cancelled", "No Show") and has_verified_approval(
                self, "reservation_cancel"
            )
            if not pin_approved and not is_user_authorized_to_set_status(self, new_status):
                frappe.throw(
                    _("Not permitted to change reservation status to {0}.").format(new_status),
                    frappe.PermissionError,
                )

        if new_status not in allowed_transitions.get(old_status, []):
            frappe.throw(
                _("Invalid status transition from {0} to {1}.").format(old_status, new_status)
            )

        if new_status == "Seated":
            from ury.ury.api.table_lifecycle import assert_table_seatable

            assert_table_seatable(self.reserved_table, self.branch)
            self.validate_table_is_free_to_seat()
        if old_status == "Seated" and new_status == "Confirmed":
            self.validate_unseat()

    def validate_table_is_free_to_seat(self):
        from ury.ury.api.table_reservation import lock_reservation_tables, open_checks_on

        lock_reservation_tables([self.reserved_table])
        if open_checks_on([self.reserved_table], for_update=True):
            frappe.throw(_("Table {0} has an open check. Seat the party at a free table.").format(self.reserved_table))
        seated = frappe.db.get_value("URY Table Reservation", {
            "reserved_table": self.reserved_table, "status": "Seated", "name": ["!=", self.name],
        }, "name", for_update=True)
        if isinstance(seated, str) and seated:
            frappe.throw(_("Another party is already seated at table {0}.").format(self.reserved_table))

    def validate_unseat(self):
        from ury.ury.api.table_reservation import _bound_check_or_split_is_open, open_checks_on

        if open_checks_on([self.reserved_table]) or _bound_check_or_split_is_open(self.pos_invoice):
            frappe.throw(
                _("Table {0} has an open check: a party can be unseated only before it orders.").format(
                    self.reserved_table
                )
            )

    def on_update(self):
        old_doc = self.get_doc_before_save()
        old_status = old_doc.status if old_doc else None
        if self.status == "Seated" and old_status != "Seated" and self.reserved_table:
            set_table_seating(
                frappe, self.reserved_table,
                {
                    "occupied": 1,
                    "seating_checks": json.dumps([self.get("pos_invoice")] if self.get("pos_invoice") else []),
                    "custom_table_state": "Seated",
                    "custom_dirty_since": None,
                    "latest_invoice_time": now_datetime(),
                },
            )
        if self.status == "Confirmed" and old_status == "Seated" and self.reserved_table:
            # Unseated before ordering: the table is free again.
            set_table_seating(frappe, self.reserved_table, {"occupied": 0, "seating_checks": "[]", "latest_invoice_time": None, "custom_table_state": "Available"})

    def validate_conflicts(self):
        # Only Confirmed / Active / Requested reservations require validation rules
        if self.get("is_waitlist") or self.status not in ("Confirmed", "Active", "Requested"):
            return
        before = self.get_doc_before_save()
        if before and before.status == "Seated":
            return  # unseating: its slot stayed held while the party sat

        # The Minimum Reservation Notice applies to the booking time, as in
        # Simphony: when the booking is made or its time moves, not when staff
        # edit its notes, covers, phone or table. The occupied-table buffer
        # check applies only when the booking's time or table is set or moved.
        time_moved = not before or get_datetime(before.reserved_at) != get_datetime(self.reserved_at)
        table_moved = not before or before.reserved_table != self.reserved_table

        from ury.ury.api.table_reservation import validate_reservation_rules
        validate_reservation_rules(
            table=self.reserved_table,
            branch=self.branch,
            reserved_at=self.reserved_at,
            no_of_pax=self.no_of_pax,
            exclude_name=self.name,
            check_notice=time_moved,
            check_occupancy=time_moved or table_moved,
        )