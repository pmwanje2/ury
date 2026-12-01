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

