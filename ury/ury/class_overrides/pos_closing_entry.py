import json
from itertools import groupby

import frappe
from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import POSClosingEntry
from erpnext.accounts.doctype.pos_invoice_merge_log import pos_invoice_merge_log as merge
from frappe.utils import getdate


class CustomPOSClosingEntry(POSClosingEntry):
	def _check_desk_write(self):
		# Frappe excludes flags when constructing a Document from client JSON.
		if not self.flags.get("ury_controlled_close"):
			_refuse_blind_desk_write(self)

	def save(self, *args, **kwargs):
		self._check_desk_write()
		return super().save(*args, **kwargs)

	def insert(self, *args, **kwargs):
		self._check_desk_write()
		return super().insert(*args, **kwargs)

	def before_discard(self):
		self._check_desk_write()

	def before_rename(self, old, new, merge=False):
		self._check_desk_write()

	def on_trash(self):
		self._check_desk_write()

	def load_doc_before_save(self, *, raise_exception=False):
		# Desk's run_doc_method checks the timestamp before calling retry. The
		# parent implementation takes a closing row lock during that check.
		if self.name and not self.is_new():
			opening = frappe.db.get_value("POS Closing Entry", self.name, "pos_opening_entry")
			if opening:
				frappe.db.get_value("POS Opening Entry", opening, "name", for_update=True)
		return super().load_doc_before_save(raise_exception=raise_exception)

	def consolidate(self):
		def posting_date(row):
			return getdate(
				row.posting_date or frappe.db.get_value("POS Invoice", row.pos_invoice, "posting_date")
			)

		# ERPNext's worker iterates customer -> dimension -> rows. Subdivide by day
		# before passing it the complete close, so it commits and closes the till once.
		groups = {}
		for day, rows in groupby(sorted(self.pos_invoices, key=posting_date), key=posting_date):
			for customer, dimensions in merge.get_invoice_customer_map(rows).items():
				buckets = groups.setdefault(customer, {})
				for dimension, invoices in dimensions.items():
					# Closing and merge log use the same child DocType. Give
					# the worker fresh rows so both parents retain their links.
					buckets[f"{day}/{dimension}"] = [
						frappe._dict(
							pos_invoice=row.pos_invoice,
							customer=customer,
							posting_date=day,
							grand_total=row.grand_total,
							is_return=row.is_return,
							return_against=row.return_against,
						)
						for row in invoices
					]

		if len(self.pos_invoices) >= 10:
			self.set_status(update=True, status="Queued")
			merge.enqueue_job(merge.create_merge_logs, invoice_by_customer=groups, closing_entry=self)
		else:
			merge.create_merge_logs(groups, self)

	def on_submit(self):
		self.flags.pos_posting_started = True
		self.consolidate()
		frappe.publish_realtime(
			f"poe_{self.pos_opening_entry}",
			message={"operation": "Closed", "doc": self},
			docname=f"POS Opening Entry/{self.pos_opening_entry}",
		)
		self.update_sales_invoices_closing_entry()

	def unconsolidate(self):
		# Unwind credit notes before the earlier consolidated invoices they reverse.
		logs = frappe.get_all(
			"POS Invoice Merge Log",
			filters={"pos_closing_entry": self.name},
			order_by="creation desc",
			pluck="name",
		)
		if len(self.pos_invoices) >= 10:
			self.ignore_linked_doctypes = ("POS Invoice Merge Log", "Sales Invoice")
			self.set_status(update=True, status="Queued")
			merge.enqueue_job(merge.cancel_merge_logs, merge_logs=logs, closing_entry=self)
		else:
			merge.cancel_merge_logs(logs, self)

	def on_cancel(self):
		self.unconsolidate()
		self.update_sales_invoices_closing_entry(cancel=True)

	# Shadow ERPNext's whitelisted method. Desk must use the status-only RPC,
	# because run_doc_method also serializes the whole document on success.
	def retry(self):
		from ury.ury_pos.till_controls import _retry_existing_closing

		opening = frappe.db.get_value("POS Closing Entry", self.name, "pos_opening_entry")
		return _retry_existing_closing(opening, closing_name=self.name)

	def check_pce_is_cancellable(self):
		if self.docstatus == 2 and self.status == "Failed" and self.pos_opening_entry:
			# Retrying an existing reversal can legitimately find its own till open.
			# Keep ERPNext's conflict check and message for any other open shift.
			other_open = frappe.db.exists("POS Opening Entry", {
				"pos_profile": self.pos_profile, "status": "Open",
				"name": ["!=", self.pos_opening_entry],
			})
			if not other_open:
				return
		return super().check_pce_is_cancellable()

	def _run_consolidation_retry(self):
		if self.docstatus == 2:
			self.unconsolidate()
		else:
			self.consolidate()

# Fields needed by the Desk form for identification, lifecycle and retry. Financial
# child tables, free-text reasons and future custom fields stay off the blind response.
_BLIND_DESK_FIELDS = (
	"doctype", "name", "docstatus", "status", "owner", "creation", "modified", "modified_by",
	"company", "branch", "user", "pos_profile", "pos_opening_entry", "amended_from",
	"posting_date", "posting_time", "period_start_date", "period_end_date",
)


_DESK_ENTRY_TYPES = {dt.casefold(): dt for dt in ("POS Opening Entry", "POS Closing Entry")}


def _profile_masks_closing(profile):
	from ury.ury_pos.till_controls import _is_blind_masked_for_user

	return bool(profile and _is_blind_masked_for_user(frappe.get_cached_doc("POS Profile", profile)))


def _blind_desk_closing(doc):
	if _profile_masks_closing(doc.get("pos_profile")):
		return True
	# A Desk save can change or omit the profile on its incoming document.
	for doctype, field in (("POS Closing Entry", "name"), ("POS Opening Entry", "pos_opening_entry")):
		if doc.get(field) and _profile_masks_closing(frappe.db.get_value(doctype, doc.get(field), "pos_profile")):
			return True
	return False


def _blind_desk_entry(doc):
	doctype = doc.get("doctype")
	if doctype == "POS Closing Entry":
		return _blind_desk_closing(doc)
	if doctype == "POS Opening Entry":
		profile = doc.get("pos_profile") or frappe.db.get_value(doctype, doc.get("name"), "pos_profile")
		return not profile or _profile_masks_closing(profile)
	return False


def _blind_entry_payload(doc):
	from ury.ury_pos.till_controls import _blind_safe_close_error

	masked = frappe._dict({key: doc.get(key) for key in _BLIND_DESK_FIELDS})
	if doc.get("doctype") == "POS Closing Entry":
		masked["error_message"] = _blind_safe_close_error(doc.get("error_message"), blind=True)
		masked["__onload"] = {"ury_blind_close_read_only": True}
	return masked


class BlindEntryReadPermissions:
	"""Project permission-filtered documents at serialization, leaving stored fields intact."""

	def apply_fieldlevel_read_permissions(self):
		super().apply_fieldlevel_read_permissions()
		self.flags.ury_blind_entry_read = _blind_desk_entry(self)

	def as_dict(self, *args, **kwargs):
		data = super().as_dict(*args, **kwargs)
		if not self.flags.get("ury_blind_entry_read"):
			return data
		from frappe.utils.data import sbool

		masked = _blind_entry_payload(data)
		# The v1 link expander iterates every child table in the schema.
		form = getattr(frappe.local, "form_dict", None) or {}
		if sbool(form.get("expand_links")):
			for field in self.meta.get_table_fields():
				masked[field.fieldname] = []
		return masked


def _desk_document_for_reader(doc, *, refuse_opening=True):
	if not _blind_desk_entry(doc):
		return doc
	if refuse_opening and doc.get("doctype") == "POS Opening Entry":
		_throw_desk_read_only()
	return _blind_entry_payload(doc)


def _throw_desk_read_only():
	from ury.brand import coded_message

	frappe.throw(coded_message("CLOSE-DESK-READ-ONLY",
		frappe._("This closing is read-only in Desk. Use Close POS to record the count.")), frappe.PermissionError)


def _refuse_blind_desk_write(doc):
	if _blind_desk_closing(doc):
		_throw_desk_read_only()


def _mask_desk_docinfo(info):
	# Desk expects arrays for timelines and a string for tags. Keep the shape
	# of each section while withholding both current and future sidebar content.
	for key, value in (info or {}).items():
		if key in ("doctype", "name", "permissions"):
			continue
		if isinstance(value, list):
			info[key] = []
		elif isinstance(value, dict):
			info[key] = {}
		elif isinstance(value, str):
			info[key] = ""
		else:
			info[key] = None


@frappe.whitelist()
def get_desk_docinfo(doc=None, doctype: str | None = None, name: str | int | None = None):
	from frappe.desk.form.load import get_docinfo

	if doc:
		ref = frappe.parse_json(doc) if isinstance(doc, str) else doc
		doctype, name = ref.get("doctype"), ref.get("name")
	entry_type = _DESK_ENTRY_TYPES.get((doctype or "").casefold())
	if not entry_type:
		return get_docinfo(doc=doc, doctype=doctype, name=name)

	# Resolve access and masking before collecting any sidebar history.
	stored = frappe.get_lazy_doc(entry_type, name, check_permission=True)
	blind = _blind_desk_entry(stored)
	try:
		return get_docinfo(stored)
	finally:
		if blind:
			_mask_desk_docinfo(frappe.response.get("docinfo"))
			frappe.response.pop("_link_titles", None)


def _mask_desk_entry_response(*, refuse_opening=True):
	response = frappe.response
	# Keep raw financial data off the wire if resolving the mask itself fails.
	docs = response.pop("docs", None)
	info = response.pop("docinfo", None)
	titles = response.pop("_link_titles", None)
	blind = False
	for index, doc in enumerate(docs or []):
		visible = _desk_document_for_reader(doc, refuse_opening=refuse_opening)
		if visible is not doc:
			docs[index] = visible
			blind = True

	# send_updated_docs builds docinfo before appending the document.
	if not blind and info and not any(
		doc.get("doctype") == info.get("doctype") and doc.get("name") == info.get("name")
		for doc in docs or []
	):
		blind = _blind_desk_entry(info)
	if info is not None:
		if blind:
			_mask_desk_docinfo(info)
		response["docinfo"] = info
	if docs is not None:
		response["docs"] = docs
	if not blind and titles is not None:
		response["_link_titles"] = titles


@frappe.whitelist(methods=["GET"])
def is_new_closing_read_only(pos_profile: str | None = None, pos_opening_entry: str | None = None) -> bool:
	draft = frappe.get_doc({"doctype": "POS Closing Entry", "pos_profile": pos_profile})
	draft.check_permission("create")
	if pos_opening_entry:
		opening = frappe.get_doc("POS Opening Entry", pos_opening_entry)
		opening.check_permission("read")
		if not opening.pos_profile or _profile_masks_closing(opening.pos_profile):
			return True
		if not pos_profile or pos_profile == opening.pos_profile:
			return False
	return not pos_profile or _profile_masks_closing(pos_profile)


@frappe.whitelist()
def get_client_document(doctype: str, name: str | int | None = None, filters=None, parent: str | None = None):
	from frappe.client import get

	# frappe.db.get_doc uses this RPC. Preserve native document and field permissions.
	doctype = _DESK_ENTRY_TYPES.get(doctype.casefold(), doctype)
	doc = get(doctype=doctype, name=name, filters=filters, parent=parent)
	return _desk_document_for_reader(doc)


@frappe.whitelist()
def get_desk_closing_invoices(start: str, end: str, pos_profile: str, user: str):
	from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import get_invoices

	frappe.has_permission("POS Profile", doc=pos_profile, throw=True)
	if not pos_profile or _profile_masks_closing(pos_profile):
		_throw_desk_read_only()
	return get_invoices(start, end, pos_profile, user)


@frappe.whitelist()
def get_desk_document(doctype: str, name: str | int):
	from frappe.desk.form.load import getdoc

	entry_type = _DESK_ENTRY_TYPES.get(doctype.casefold())
	if not entry_type:
		return getdoc(doctype, name)
	try:
		return getdoc(entry_type, name)
	finally:
		_mask_desk_entry_response()


@frappe.whitelist(methods=["POST", "PUT"])
def save_desk_document(doc: str, action: str):
	from frappe.desk.form.save import savedocs

	payload = json.loads(doc)
	entry_type = _DESK_ENTRY_TYPES.get(payload.get("doctype", "").casefold())
	if not entry_type:
		return savedocs(doc, action)

	try:
		# Refuse before savedocs can enqueue a submit or reconstruct missing rows.
		if entry_type == "POS Closing Entry":
			_refuse_blind_desk_write(payload)
		return savedocs(doc, action)
	finally:
		_mask_desk_entry_response(refuse_opening=False)
