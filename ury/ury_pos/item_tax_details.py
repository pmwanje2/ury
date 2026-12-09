def prepare_item_tax_details(invoice):
	"""Expose ERPNext v16's pending tax breakdown to Before Validate hooks."""
	staged = invoice.get("_item_wise_tax_details")
	if not invoice.get("update_item_wise_tax_details") or not staged:
		return

	# Tax/template changes can introduce unnamed children. Use the same naming
	# step as Document.save so the allocation points to the eventual DB rows.
	if any(not row.item.name or not row.tax.name for row in staged):
		invoice.set_name_in_children()
	invoice.set("item_wise_tax_details", [])
	for row in staged:
		invoice.append(
			"item_wise_tax_details",
			{
				"item_row": row.item.name,
				"tax_row": row.tax.name,
				"rate": row.rate,
				"amount": row.amount,
				"taxable_amount": row.taxable_amount,
			},
		)

	# Normal child persistence now owns these rows. A later ERPNext recalculation
	# clears the child table and re-enables its own on_update bulk insert.
	invoice.update_item_wise_tax_details = False
