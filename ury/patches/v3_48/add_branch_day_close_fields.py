from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


BRANCH_DAY_CLOSE_FIELDS = {
	"Branch": [
		{
			"fieldname": "custom_current_business_date",
			"label": "Current Business Date",
			"fieldtype": "Date",
			"insert_after": "company",
			"read_only": 1,
			"no_copy": 1,
			"description": "Operational business date for standalone branches. Advanced atomically when a branch day close completes.",
		},
	],
}


def execute():
	create_custom_fields(BRANCH_DAY_CLOSE_FIELDS, update=True)
