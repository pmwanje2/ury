from datetime import datetime, time, timedelta

import frappe


def property_business_date(pos_profile):
	name = pos_profile
	for doctype, field in (
		("POS Profile", "branch"),
		("Branch", "custom_property"),
		("Property", "business_date"),
	):
		if not name or not frappe.db.exists("DocType", doctype) or not frappe.get_meta(doctype).has_field(field):
			return None
		name = frappe.db.get_value(doctype, name, field)
	return name

def business_day(moment, cutoff):
    return moment.date() - timedelta(days=int(cutoff is not None and moment.time() < cutoff))


def posting_deadline(start, pinned, cutoff, hotel_date):
    """First unpostable instant for a current posting, using the site's wall clock."""
    midnight = datetime.combine(start.date() + timedelta(days=1), time.min)
    cap = start + timedelta(days=1, microseconds=1)
    opening_day = str(pinned or business_day(start, cutoff))
    if hotel_date:
        return cap if str(hotel_date) == opening_day else midnight
    if cutoff is None or str(business_day(midnight, cutoff)) != opening_day:
        return midnight
    return min(datetime.combine(midnight.date(), cutoff), cap)
