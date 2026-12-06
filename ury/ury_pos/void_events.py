"""Append-only check-line history. Accounting documents remain the source of booked sales."""

import json
import math
from collections import Counter, defaultdict, deque
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import cint, flt, now_datetime

from ury.ury_pos.void_return_reopen import MERGE_DISCARD_PREFIX

AUDIT_ROLES = {"URY Manager", "URY Admin", "Accounts Manager", "Accounts User", "Auditor", "System Manager"}


AUDIT_COPY_ROLES = {"System Manager", "URY Admin", "URY Manager", "Accounts Manager", "Auditor"}


def audit_access():
	return bool(AUDIT_ROLES.intersection(frappe.get_roles()))


def line_snapshot(row, before, after, void_type=None):
	held = cint(row.get("ury_held"))
	kind = void_type or ("Error Correct" if held else "Item Void")
	quantity = before - after
	rate = flt(row.get("rate"))
	denominator = abs(flt(row.get("qty"))) or 1
	gross = abs(flt(row.get("amount"))) / denominator if row.get("amount") is not None else rate
	net = abs(flt(row.get("net_amount"))) / denominator if row.get("net_amount") is not None else gross
	return dict(
		void_type=kind,
		action={
			"Item Void": "Reduce Sent Qty" if after else "Void Sent Item",
			"Error Correct": "Unsent Removal",
			"Cancelled Check": "Cancel Check",
			"Post-Close Reversal": "Return",
		}[kind],
		invoice_item=row.get("name"),
		line_key=row.get("reservation_line_key"),
		parent_line_key=row.get("custom_parent_line_key"),
		item_code=row.get("item_code"),
		item_name=row.get("item_name"),
		item_group=row.get("item_group"),
		uom=row.get("uom"),
		is_modifier=cint(row.get("custom_is_modifier") or bool(row.get("custom_parent_line_key"))),
		qty_before=before,
		qty_after=after,
		qty_voided=quantity,
		unit_rate=rate,
		voided_amount=gross * quantity,
		voided_net_amount=net * quantity,
		tax_amount=(gross - net) * quantity,
		was_sent=int(not held),
		source="Server",
	)


def snapshot_taxes(invoice, rows):
	"""Use ERPNext's item-level base-currency tax amounts before the invoice is rebuilt."""
	details = invoice.get("item_wise_tax_details") or []
	if not details:
		return
	base_tax = defaultdict(float)
	signs = {
		t.get("name"): -1 if t.get("add_deduct_tax") == "Deduct" else 1 for t in invoice.get("taxes") or []
	}
	for detail in details:
		base_tax[detail.get("item_row")] += flt(detail.get("amount")) * signs.get(detail.get("tax_row"), 1)
	quantities = {r.get("name"): abs(flt(r.get("qty"))) for r in invoice.get("items") or []}
	conversion = flt(invoice.get("conversion_rate")) or 1
	for row in rows:
		key = row["invoice_item"]
		if quantities.get(key):
			row["tax_amount"] = abs(base_tax[key]) * row["qty_voided"] / quantities[key] / conversion


def client_corrections(payload):
	if isinstance(payload, str):
		if len(payload) > 65536:
			return []
		try:
			payload = json.loads(payload)
		except ValueError:
			return []
	result = []
	for row in payload[:50] if isinstance(payload, list) else ():
		if not isinstance(row, dict):
			continue
		code = row.get("item_code")
		if not isinstance(code, str) or not code or len(code) > 140:
			continue
		try:
			qty, rate = float(row["qty"]), float(row.get("rate", 0))
		except (ValueError, KeyError, TypeError, OverflowError):
			continue
		if not (0 < qty <= 1e9 and 0 <= rate <= 1e12 and math.isfinite(qty * rate)):
			continue
		master = frappe.db.get_value("Item", code, ["name", "item_name"], as_dict=True)
		if not master:
			continue
		event = line_snapshot(
			dict(item_code=code, item_name=master.get("item_name"), qty=qty, rate=rate, ury_held=1), qty, 0
		)
		result.append(dict(event, source="Client Reported"))
	return result


def _last_consumed_log(reference_name, privilege, approver, approval_token):
	if not privilege or not approver:
		return None
	privileges = [privilege, "void_sent_item"] if privilege == "reduce_sent_qty" else [privilege]
	filters = dict(
		reference_name=reference_name,
		privilege=["in", privileges],
		outcome="Consumed",
		requester=frappe.session.user,
		approver=approver,
	)
	if approval_token:
		from ury.ury_pos import override

		isolated_read = getattr(override, "_with_isolated_db", None)
		if isolated_read:
			# The token service committed this immutable row independently. The
			# invoice transaction still sees its original consistent snapshot.
			digest = override._token_digest(approval_token.strip())
			rows = isolated_read(
				lambda db: db.sql(
					"""
                SELECT name, privilege FROM `tabPOS Authorisation Log`
                WHERE consumed_token_hash=%s AND reference_name=%s AND outcome='Consumed'
                  AND requester=%s AND approver=%s
            """,
					(digest, reference_name, frappe.session.user, approver),
					as_dict=True,
				)
			)
			if not rows:
				frappe.throw("Could not resolve the consumed POS approval.")
			return rows[0]
	logs = frappe.get_all(
		"POS Authorisation Log",
		filters=filters,
		fields=["name", "privilege"],
		order_by="creation desc",
		limit_page_length=1,
	)
	return logs[0] if logs else None


def _ticket_lines(names):
	tickets = defaultdict(list)
	if names:
		rows = frappe.get_all(
			"URY KOT Items",
			filters={"parenttype": "URY KOT", "parent": ["in", names]},
			fields=["parent", "item", "reservation_line_key"],
		)
		for row in rows:
			tickets[row.get("item")].append((row.get("reservation_line_key"), row.get("parent")))
	return tickets


def _ticket_for(event, mapping):
	matches = mapping.get(event["item_code"], [])
	exact = [name for key, name in matches if key and key == event["line_key"]]
	return next(iter(exact), None) or (matches[0][1] if len({n for _, n in matches}) == 1 else None)


def snapshot_disposition(invoice, rows):
	"""Capture served state and taxes while the original invoice and KOTs are intact."""
	snapshot_taxes(invoice, rows)
	served = {}
	if any(row["was_sent"] for row in rows):
		names = frappe.get_all(
			"URY KOT",
			filters={
				"invoice": invoice.get("return_against") or invoice.name,
				"type": ["in", ["New Order", "Order Modified"]],
				"order_status": "Served",
			},
			fields=["name", "order_status", "type"],
		)
		served = _ticket_lines([r.name for r in names if r.get("order_status") == "Served"])
	for row in rows:
		row["after_served"] = int(
			bool(
				row["was_sent"]
				and any(
					not key or not row["line_key"] or key == row["line_key"]
					for key, _ in served.get(row["item_code"], [])
				)
			)
		)


def record_void_events(
	invoice,
	rows,
	*,
	privilege=None,
	reason=None,
	approver=None,
	kots=(),
	waste=None,
	log_reference=None,
	approval_token=None,
	channel="POS",
):
	if not rows:
		return
	from ury.ury_pos.till_controls import _resolve_open_shift

	profile = frappe.get_doc("POS Profile", invoice.get("pos_profile"))
	opening = _resolve_open_shift(profile, required=False)
	actor = frappe.session.user
	reason = reason or {}
	log = (
		_last_consumed_log(log_reference or invoice.name, privilege, approver, approval_token)
		if channel == "POS"
		else None
	)
	cancel_tickets = _ticket_lines(kots or [])
	group, time = str(uuid4()), now_datetime()
	for row in rows:
		correction = row["void_type"] == "Error Correct"
		approved = None if correction else approver
		sent = row["was_sent"]
		is_waste = bool(sent and reason.get("is_waste") and not correction)
		values = {
			k: invoice.get(k)
			for k in (
				"company",
				"branch",
				"pos_profile",
				"restaurant_table",
				"waiter",
				"order_type",
				"currency",
			)
		}
		values.update(
			row,
			invoice=invoice.name,
			channel=channel,
			against_invoice=invoice.get("return_against"),
			conversion_rate=flt(invoice.get("conversion_rate")) or 1,
			event_group=group,
			event_time=time,
			pos_opening_entry=opening.name if opening else None,
			requested_by=actor,
			approved_by=approved,
			business_date=invoice.get("custom_business_date") or invoice.get("posting_date"),
			privilege=(log.get("privilege") if log else privilege) if approved else None,
			approval_mode=("Own Privilege" if approved == actor else "Manager PIN") if approved else "None",
			authorisation_log=log.name if approved and log else None,
			reason_code=None if correction else (reason.get("code") or "")[:140] or None,
			reason_text=None if correction else reason.get("description"),
			reason_note=None if correction else reason.get("note"),
			is_waste=int(is_waste),
			waste_stock_entry=waste if is_waste else None,
			kot=_ticket_for(row, cancel_tickets) if sent else None,
			in_sales_ledger=int(row["void_type"] == "Post-Close Reversal"),
		)
		values["base_voided_amount"] = values["voided_amount"] * values["conversion_rate"]
		doc = frappe.get_doc(dict(doctype="POS Void Event", **values))
		if approved and approval_token and log:
			# Validated on a fresh snapshot above. Validate all other links normally.
			doc.authorisation_log = None
			doc.flags.pos_void_verified_log = log.name
		doc.flags.pos_void_server_insert = True
		doc.insert(ignore_permissions=True)


def record_reversal(
	invoice,
	action,
	reason,
	approver,
	privilege="return",
	log_reference=None,
	remaining=None,
	approval_token=None,
):
	rows = [
		dict(line_snapshot(row, abs(flt(row.get("qty"))), 0, "Post-Close Reversal"), action=action)
		for row in invoice.items
		if flt(row.get("qty"))
	]
	snapshot_disposition(invoice, rows)
	if remaining:
		for event, row in zip(rows, (r for r in invoice.items if flt(r.get("qty"))), strict=True):
			original = row.get("pos_invoice_item")
			if original in remaining:
				event["qty_before"] = remaining[original]
				event["qty_after"] = event["qty_before"] - event["qty_voided"]
	record_void_events(
		invoice,
		rows,
		reason=reason,
		approver=approver,
		privilege=privilege,
		approval_token=approval_token,
		log_reference=log_reference or invoice.get("return_against") or invoice.get("pos_profile"),
	)


def _decoded(value):
	try:
		decoded = json.loads(value) if isinstance(value, str) else value
		return decoded if isinstance(decoded, dict) else {}
	except (ValueError, TypeError):
		return {}


def _legacy_row(doc, row, before, after, when, owner, kind):
	qty = before - after
	rate = row.get("rate")
	return dict(
		invoice=doc.name,
		void_type=kind,
		source="Legacy Reconstructed",
		event_time=when,
		requested_by=owner,
		item_code=row.get("item_code"),
		item_name=row.get("item_name"),
		invoice_item=row.get("name"),
		line_key=row.get("reservation_line_key"),
		parent_line_key=row.get("custom_parent_line_key"),
		qty_before=before,
		qty_after=after,
		qty_voided=qty,
		unit_rate=rate,
		voided_amount=qty * flt(rate) if rate is not None else None,
		currency=doc.get("currency"),
		approved_by=None,
	)


def _entries(values, size):
	if not isinstance(values, (list, tuple)):
		return []
	return [entry for entry in values if isinstance(entry, (list, tuple)) and len(entry) == size]


def _version_items(data, field):
	return [
		row
		for table, row in _entries(data.get(field), 2)
		if table == "items"
		and isinstance(row, dict)
		and all(
			row.get(key) is None or isinstance(row[key], str)
			for key in ("name", "item_code", "reservation_line_key")
		)
	]


def _seconds_between(left, right):
	from frappe.utils import get_datetime, get_system_timezone

	left, right = get_datetime(left), get_datetime(right)
	if left.tzinfo is None and right.tzinfo is None:
		return (left - right).total_seconds()
	if left.tzinfo is None:
		left = left.replace(tzinfo=ZoneInfo(get_system_timezone()))
	if right.tzinfo is None:
		right = right.replace(tzinfo=ZoneInfo(get_system_timezone()))
	return left.timestamp() - right.timestamp()


def _before(value, cutoff):
	return not cutoff or bool(value and _seconds_between(value, cutoff) < 0)


def before_cutover(doc, cutoff):
	return _before(doc.get("creation"), cutoff)


def _match_rank(row, event, cutoff):
	if row["void_type"] != event["void_type"]:
		return 0
	shared = {k for k in ("item_code", "line_key", "parent_line_key", "invoice_item", "kot", "authorisation_log")
			  if row.get(k) and event.get(k)}
	conflicts = {k for k in shared if row[k] != event[k]}
	if "line_key" in shared and "line_key" not in conflicts:
		conflicts.discard("invoice_item")  # sync_order may recreate the child under the same reservation.
	if conflicts or not shared.intersection(("item_code", "line_key", "invoice_item")):
		return 0
	if any(row.get(k) is not None and event.get(k) is not None and flt(row[k]) != flt(event[k])
		   for k in ("qty_before", "qty_after", "qty_voided")):
		return 0
	identity_matches = len(shared.intersection(("invoice_item", "line_key", "parent_line_key")))
	# The same recorded ticket identifies the operation even across cutover.
	if "kot" in shared:
		return (3, identity_matches)
	when, other = row.get("event_time"), event.get("event_time")
	if not when or not other or _before(when, cutoff) != _before(other, cutoff):
		return 0
	if "authorisation_log" in shared:
		return (3, identity_matches)
	seconds = abs(_seconds_between(when, other))
	if seconds <= 5:
		return (2 if seconds == 0 else 1, identity_matches)
	return 0


def _pair_lines(rows, events, cutoff=None):
	"""Match operation references first, then exact times, then unique nearby evidence."""
	ranks = defaultdict(list)
	for i, row in enumerate(rows):
		for j, event in enumerate(events):
			rank = _match_rank(row, event, cutoff)
			if rank:
				ranks[rank].append((i, j))
	paired = {}
	used = set()
	for rank in sorted(ranks, reverse=True):
		candidates = [(i, j) for i, j in ranks[rank] if i not in paired and j not in used]
		left = Counter(i for i, j in candidates)
		right = Counter(j for i, j in candidates)
		for i, j in candidates:
			if left[i] == right[j] == 1:
				paired[i] = j
				used.add(j)
	return paired


def _unkeyed_ticket_overlap(tickets, versions, cutoff):
	"""Count corroborating ticket quantities without attributing them to a particular child."""
	available = set(range(len(versions)))
	overlap = set()
	# Parent-specific tickets get first choice of corroborating Version rows.
	for i in sorted(range(len(tickets)), key=lambda i: (
		not tickets[i].get("parent_line_key"), tickets[i].get("parent_line_key") or "", tickets[i]["kot"]
	)):
		ticket = tickets[i]
		if ticket.get("line_key") or not ticket.get("qty_voided"):
			continue
		candidates = [j for j in available if _match_rank(ticket, versions[j], cutoff)]
		# Multiple identical children from the same change are interchangeable for
		# counting. Separate changes near the ticket do not establish that overlap.
		if len({versions[j]["event_time"] for j in candidates}) == 1:
			version = max(candidates, key=lambda j: (
				_match_rank(ticket, versions[j], cutoff), versions[j].get("invoice_item") or ""
			))
			available.remove(version)
			overlap.add(i)
	return overlap


def _min_cost_max_flow(residual, costs, source, sink):
	"""Augment to maximum coverage along the least-cost residual path each time."""
	while True:
		queue = deque([source])
		queued = {source}
		parent = {}
		distance = {source: (0, 0)}
		# Reverse edges refund the original cost, so a cheaper path may revisit a node.
		while queue:
			node = queue.popleft()
			queued.remove(node)
			for neighbor, capacity in residual[node].items():
				if capacity <= 0 or neighbor == source:
					continue
				identity_cost, quantity_cost = costs[node, neighbor]
				cost = (distance[node][0] + identity_cost, distance[node][1] + quantity_cost)
				if neighbor in distance and distance[neighbor] <= cost:
					continue
				distance[neighbor] = cost
				parent[neighbor] = node
				if neighbor != sink and neighbor not in queued:
					queue.append(neighbor)
					queued.add(neighbor)
		if sink not in parent:
			return
		path = []
		node = sink
		while node != source:
			path.append((parent[node], node))
			node = parent[node]
		amount = min(residual[u][v] for u, v in path)
		for u, v in path:
			residual[u][v] -= amount
			residual[v][u] += amount


def _remaining_ticket_quantities(tickets, operations):
	"""Maximum compatible coverage within one KOT, item code and void type."""
	source, sink = -1, -2
	residual = defaultdict(dict)
	costs = {}

	def connect(u, v, capacity, identity_cost=0, quantity_cost=0):
		residual[u][v] = capacity
		residual[v][u] = 0
		costs[u, v] = (identity_cost, quantity_cost)
		costs[v, u] = (-identity_cost, -quantity_cost)

	def identity(row):
		return tuple(row.get(k) or "" for k in ("line_key", "parent_line_key"))

	operations = sorted(operations, key=lambda row: (identity(row), flt(row["qty_voided"])))
	demand = [Decimal(str(flt(row["qty_voided"]))) for row in tickets]
	supply = [Decimal(str(flt(row["qty_voided"]))) for row in operations]
	# Order equally specific alternatives consistently when only partial coverage exists.
	for i in sorted(range(len(tickets)), key=lambda i: (identity(tickets[i]), demand[i])):
		connect(source, i, demand[i])
	for j, qty in enumerate(supply, start=len(tickets)):
		connect(j, sink, qty)

	quantity_tolerance = Decimal("0.000001")
	for i, ticket in enumerate(tickets):
		for j, event in enumerate(operations):
			keys = list(zip(identity(ticket), identity(event), strict=True))
			if any(a and b and a != b for a, b in keys):
				continue
			# Among maximum flows, minimize missing identity matches first,
			# then the quantity allocated between differently sized rows.
			missing_keys = sum(not (a and a == b) for a, b in keys)
			unequal_qty = abs(demand[i] - supply[j]) > quantity_tolerance
			connect(i, len(tickets) + j, min(demand[i], supply[j]), missing_keys, int(unequal_qty))
	_min_cost_max_flow(residual, costs, source, sink)
	return [residual[source][i] for i in range(len(tickets))]


def _uncovered_ticket_items(tickets, operations):
	by_ticket = defaultdict(list)
	for event in operations:
		if event.get("kot") and event.get("item_code") and flt(event.get("qty_voided")) > 0:
			by_ticket[event["kot"], event["item_code"], event["void_type"]].append(event)
	children = defaultdict(list)
	for ticket in tickets:
		if ticket["void_type"] == "Item Void" and flt(ticket["qty_voided"]) > 0:
			children[ticket["kot"], ticket["item_code"], ticket["void_type"]].append(ticket)
	uncovered = []
	for group, rows in children.items():
		if group not in by_ticket:
			uncovered.extend(rows)
			continue
		remaining = _remaining_ticket_quantities(rows, by_ticket[group])
		uncovered.extend(dict(row, qty_voided=float(qty)) for row, qty in zip(rows, remaining, strict=True) if qty > 0)
	return uncovered


_CLAIM_FIELDS = (
	("pos_invoice_item", "invoice_item"), ("item_row_name", "invoice_item"),
	("line_key", "line_key"), ("reservation_line_key", "line_key"), ("item_code", "item_code"),
)


def _claim_identity(claim):
	return [(field, claim[key]) for key, field in _CLAIM_FIELDS if claim.get(key)]


_CLAIM_QUANTITIES = {
	"qty_before": ("before_qty", "old_qty", "from_qty", "previous_qty", "qty_before"),
	"qty_after": ("after_qty", "new_qty", "to_qty", "qty_after"),
	"qty_voided": ("delta", "qty", "void_qty", "qty_voided"),
}


def _claim_quantities(entry):
	"""Keep each supplied quantity constraint, including the reduction implied by its endpoints."""
	quantities = defaultdict(list)
	for field, aliases in _CLAIM_QUANTITIES.items():
		for alias in aliases:
			if entry.get(alias) in (None, ""):
				continue
			try:
				value = float(entry[alias])
			except (TypeError, ValueError, OverflowError):
				return None
			if not math.isfinite(value):
				return None
			quantities[field].append(abs(value) if alias == "delta" else value)
	# KOT-only evidence may know the reduction but neither endpoint.
	for before in quantities.get("qty_before", ()):
		for after in quantities.get("qty_after", ()):
			quantities["qty_voided"].append(before - after)
	return quantities


def _compatible_quantities(quantities, row):
	return all(math.isclose(value, row[field], rel_tol=0, abs_tol=1e-6)
	           for field, values in quantities.items() if row.get(field) is not None for value in values)


def _infer_approvals(rows, logs, recorded, cutoff):
	claimed = {event.get("authorisation_log") for event in recorded}
	candidates = defaultdict(dict)
	for log in logs:
		if log.name in claimed or not log.event_time:
			continue
		claim = _decoded(log.get("claim_values"))
		# Current sent-item claims prefer reductions, then items. Older clients used lines.
		entries = claim.get("reductions") or claim.get("items") or claim.get("lines")
		header_identity = _claim_identity(claim)
		check_wide = log.privilege == "cancel_check" and not entries and not header_identity
		if not isinstance(entries, list):
			entries = [claim]
		for entry in entries:
			if not isinstance(entry, dict):
				continue
			identity = header_identity if entry is claim else header_identity + _claim_identity(entry)
			quantities = _claim_quantities(entry)
			if quantities is None:
				continue
			matches = []
			for i, row in enumerate(rows):
				when = row.get("event_time")
				if not when or _before(when, cutoff) != _before(log.event_time, cutoff):
					continue
				if abs(_seconds_between(log.event_time, when)) > 5:
					continue
				if (log.privilege == "cancel_check") != (row["void_type"] == "Cancelled Check"):
					continue
				if not _compatible_quantities(quantities, row):
					continue
				if check_wide or (identity and all(row.get(field) == value for field, value in identity)):
					matches.append(i)
			# One line claim cannot establish which of two matching reductions was approved.
			if check_wide or len(matches) == 1:
				for i in matches:
					candidates[i][log.name] = log
	for i, matches in candidates.items():
		if len(matches) == 1:
			log = next(iter(matches.values()))
			rows[i].update(authorisation_log=log.name, requested_by=log.requester, approved_by=log.approver,
			               reason_text=rows[i].get("reason_text") or log.reason)


def cancelled_check(doc, recorded, cutoff=None):
	"""Count every discarded check except an unrecorded merge source, regardless of cutover."""
	if cint(doc.get("docstatus")) != 2:
		return False
	if recorded:
		return True
	return not (doc.get("cancel_reason") or "").startswith(MERGE_DISCARD_PREFIX)


def legacy_lines(doc):
	return reconstructed_lines([doc], {}, cutoff=None, recorded={})


def _group(doctype, parent, names, fields, filters=None, **kwargs):
	rows = frappe.get_all(doctype, filters={**(filters or {}), parent: ["in", names]},
						  fields=fields if fields == ["*"] else [parent, *fields], **kwargs) if names else []
	groups = defaultdict(list)
	for row in rows:
		if row.get(parent) and ("name" not in fields or row.get("name")):
			groups[row[parent]].append(row)
	return groups


def reconstructed_lines(headers, scope, cutoff, recorded=None):
	if not headers:
		return []
	names = [doc.name for doc in headers]
	# Include ledger evidence outside the selected business dates when matching.
	if recorded is None:
		recorded = _group("POS Void Event", "invoice", names,
						  ["event_time", "void_type", "item_code", "invoice_item", "line_key", "parent_line_key", "kot",
						   "authorisation_log", "qty_before", "qty_after", "qty_voided"])
	versions = _group("Version", "docname", names, ["data", "creation", "owner"],
					  {"ref_doctype": "POS Invoice"}, order_by="creation desc")
	logs = _group("POS Authorisation Log", "reference_name", names,
				  ["name", "event_time", "claim_values", "requester", "approver", "privilege", "reason"],
				  {"reference_doctype": "POS Invoice", "outcome": "Consumed",
				   "privilege": ["in", ["cancel_check", "void_sent_item", "reduce_sent_qty"]]})
	kot_scope = {key: value for key, value in scope.items() if key != "company"}
	tickets = _group("URY KOT", "invoice", names,
					 ["name", "creation", "type", "comments", "custom_void_reason_code", "custom_waste_stock_entry"],
					 dict(kot_scope, type=["in", ["Cancelled", "Partially cancelled"]]))
	signalled = [doc for doc in headers if doc.docstatus == 2 or doc.name in versions
				 or doc.name in logs or doc.name in tickets]
	items = _group("POS Invoice Item", "parent", [doc.name for doc in signalled if doc.get("items") is None], ["*"],
				   {"parenttype": "POS Invoice", "parentfield": "items"})
	ticket_items = _group("URY KOT Items", "parent", [k.name for batch in tickets.values() for k in batch],
						  ["*"], {"parenttype": "URY KOT", "parentfield": "kot_items"})
	result = []
	for doc in signalled:
		ledger = recorded.get(doc.name, [])
		replay = replay_legacy_lines(
			doc, versions[doc.name], logs[doc.name], tickets[doc.name], ticket_items,
			recorded=ledger, cutoff=cutoff,
			items=doc.get("items") if doc.get("items") is not None else items[doc.name],
		)
		for row in replay:
			if _before(row.get("event_time"), cutoff):
				result.append(dict(row, restaurant_table=doc.get("restaurant_table")))
	return result


def replay_legacy_lines(doc, versions, logs, tickets, ticket_rows, *, items=None, recorded=(), cutoff=None):
	if items is None:
		items = doc.get("items") or []

	state = {r.get("name"): dict(r.as_dict() if callable(getattr(r, "as_dict", None)) else r) for r in items}
	result = []
	for version in versions:
		data = _decoded(version.get("data"))
		# sync_order may recreate child names even for retained lines. Pair added
		# and removed rows by the persisted reservation identity within this Version.
		additions = _version_items(data, "added")
		retained = defaultdict(float)
		for row in additions:
			retained[row.get("reservation_line_key"), row.get("item_code")] += max(0, flt(row.get("qty")))
		removed = defaultdict(list)
		for row in _version_items(data, "removed"):
			if row.get("name"):
				state[row["name"]] = row
			if flt(row.get("qty")) > 0:
				removed[row.get("reservation_line_key"), row.get("item_code")].append(row)
		for key, rows in removed.items():
			after = retained.get(key, 0) if any(key) else 0
			before = sum(flt(r["qty"]) for r in rows)
			if after >= before:
				continue
			# Without retained units each removed row is known. A partial replacement
			# identifies only the net drop. Preserve only facts shared by its rows.
			if after:
				row = {k: v for k, v in rows[0].items() if all(r.get(k) == v for r in rows)}
				changes = [(row, before, after)]
			else:
				changes = [(row, flt(row["qty"]), 0) for row in rows]
			for row, old_qty, new_qty in changes:
				result.append(
					_legacy_row(
						doc,
						row,
						old_qty,
						new_qty,
						version.creation,
						version.owner,
						"Error Correct" if cint(row.get("ury_held")) else "Item Void",
					)
				)

		for field, _, name, diffs in _entries(data.get("row_changed"), 4):
			diffs = [entry for entry in _entries(diffs, 3) if isinstance(entry[0], str)]
			if field != "items" or not isinstance(name, str):
				continue
			row = state.setdefault(name, {"name": name})
			old = {key: before for key, before, after in diffs}
			row.update(old)
			for key, before, after in diffs:
				if key == "qty" and flt(before) > flt(after):
					result.append(
						_legacy_row(
							doc,
							row,
							flt(before),
							flt(after),
							version.creation,
							version.owner,
							"Error Correct" if cint(row.get("ury_held")) else "Item Void",
						)
					)
		for row in additions:
			state.pop(row.get("name"), None)
	if cancelled_check(doc, False):
		for row in items:
			if flt(row.get("qty")) > 0:
				event = _legacy_row(
					doc, row, flt(row.get("qty")), 0, doc.get("modified"), None, "Cancelled Check"
				)
				result.append(
					dict(
						event,
						reason_text=doc.get("cancel_reason"),
						approved_by=doc.get("custom_return_approver"),
					)
				)
	# Resolve Version-to-ledger links before using ticket proximity. A Version
	# already linked to K-B cannot also supply value or child identity for K-A.
	for version_index, ledger_index in _pair_lines(result, recorded, cutoff).items():
		row = result[version_index]
		event = recorded[ledger_index]
		for field in ("kot", "parent_line_key", "line_key", "invoice_item"):
			if not row.get(field) and event.get(field):
				row[field] = event[field]
	# A ticket item is evidence for one Version line. Older tickets can supply
	# context without a cancelled quantity, but cannot independently prove a loss.
	ticket_lines = []
	for kot in tickets:
		for item in ticket_rows[kot.name]:
			qty = flt(item.get("cancelled_qty"))
			ticket_lines.append(dict(
				invoice=doc.name, void_type="Item Void" if kot.type == "Partially cancelled" else "Cancelled Check",
				source="Legacy Reconstructed", event_time=kot.creation, item_code=item.get("item"),
				item_name=item.get("item_name"), line_key=item.get("reservation_line_key"),
				parent_line_key=item.get("parent_line_key"), qty_before=None, qty_after=None,
				qty_voided=qty or None, unit_rate=None, voided_amount=None, kot=kot.name,
				reason_code=kot.get("custom_void_reason_code"), reason_text=kot.get("comments"),
				waste_stock_entry=kot.get("custom_waste_stock_entry"),
			))
	paired = _pair_lines(ticket_lines, result, cutoff)
	for i, j in paired.items():
		ticket = ticket_lines[i]
		for field in ("parent_line_key", "line_key"):
			if not result[j].get(field) and ticket.get(field):
				result[j][field] = ticket[field]
		result[j].update({k: ticket[k] for k in ("kot", "reason_code", "reason_text", "waste_stock_entry")
		                  if ticket[k]})

	# A Version and its canonical row represent one operation's worth of KOT coverage.
	paired = _pair_lines(result, recorded, cutoff)
	used = set(paired.values())
	unmatched_events = [event for j, event in enumerate(recorded) if j not in used]
	tickets_left = _uncovered_ticket_items(ticket_lines, [*result, *unmatched_events])
	unlinked = [row for row in result if not row.get("kot")]
	overlap = _unkeyed_ticket_overlap(tickets_left, unlinked, cutoff)
	tickets_left = [ticket for i, ticket in enumerate(tickets_left) if i not in overlap]
	# Ledger entries without a ticket reference can still match by line and time.
	paired_tickets = _pair_lines(tickets_left, [event for event in unmatched_events if not event.get("kot")], cutoff)
	_infer_approvals([*result, *tickets_left], logs, recorded, cutoff)
	return ([row for i, row in enumerate(result) if i not in paired]
	        + [row for i, row in enumerate(tickets_left) if i not in paired_tickets])


def check_lines_by_invoice(docs):
	if not docs:
		return {}
	lines = defaultdict(list)
	rows = frappe.get_all(
		"POS Void Event",
		filters={"invoice": ["in", [doc.name for doc in docs]]},
		fields=["*"],
		order_by="event_time, creation, name",
	)
	for row in rows:
		lines[row.get("invoice")].append(row)
	cutoff = frappe.db.get_default("ury_void_events_since")
	historical = [doc for doc in docs if doc.get("creation") and before_cutover(doc, cutoff)]
	for row in reconstructed_lines(historical, {}, cutoff, recorded=lines):
		lines[row["invoice"]].append(row)
	return lines


def check_lines(doc):
	return check_lines_by_invoice([doc])[doc.name]


@frappe.whitelist()
def get_check_void_lines(invoice):
	from ury.ury_pos.api import _closed_branch, _closed_invoice
	from ury.ury.doctype.ury_order.ury_order import _enforce_order_access

	doc = frappe.get_doc("POS Invoice", invoice)
	if doc.docstatus:
		doc = _closed_invoice(invoice, _closed_branch(audit=True), allow_cancelled=True)
	else:
		doc.check_permission("read")
		_enforce_order_access(doc, require_modify=False)
	rows = check_lines(doc)
	return rows if audit_access() else [r for r in rows if r.get("void_type") != "Error Correct"]


def summarize_lines(rows, gross=0):
	"""Item-void percentage of booked gross, plus loss counts and values by actor and reason."""
	counts = Counter()
	checks, approvals = set(), set()
	groups = {key: defaultdict(lambda: {"count": 0, "value": 0}) for key in ("reason_code", "requested_by", "approved_by")}
	total = item_value = 0
	for i, row in enumerate(rows):
		kind = row["void_type"]
		counts[kind] += 1
		if kind == "Cancelled Check":
			checks.add(row["invoice"])
		loss = kind in ("Item Void", "Cancelled Check") and not row.get("in_sales_ledger")
		if not loss:
			continue
		amount = flt(row.get("voided_amount"))
		if kind == "Item Void":
			item_value += amount
		total += amount
		if row.get("approval_mode") == "Manager PIN":
			approvals.add(row.get("authorisation_log") or row.get("event_group") or i)
		for field, breakdown in groups.items():
			bucket = breakdown[row.get(field) or "Unspecified"]
			bucket["count"] += 1
			bucket["value"] += amount
	result = dict(count=counts["Item Void"] + len(checks), total_void_value=total,
				item_void_count=counts["Item Void"], cancelled_check_count=len(checks),
				error_correct_count=counts["Error Correct"], post_close_reversal_count=counts["Post-Close Reversal"],
				manager_pin_count=len(approvals), void_pct_gross=100 * item_value / flt(gross) if gross else 0,
				total_count=sum(counts.values()))
	for key, field in (("by_reason", "reason_code"), ("by_employee", "requested_by"), ("by_approver", "approved_by")):
		result[key] = [dict(name=name, **data) for name, data in
					sorted(groups[field].items(), key=lambda pair: (-pair[1]["value"], pair[0]))]
	return result


def _aggregate(event_filters, headers, audit):
	summary = {
		k: dict(count=0, value=0) for k in ("error_corrects", "item_voids", "cancelled_checks", "returns")
	}
	summary["item_voids"]["manager_pin_count"] = 0
	events = frappe.get_all(
		"POS Void Event",
		filters=dict(event_filters, in_sales_ledger=0),
		fields=[
			"invoice",
			"void_type",
			"voided_amount",
			"reason_code",
			"requested_by",
			"approved_by",
			"approval_mode",
		],
	)
	for event in events:
		key = {"Error Correct": "error_corrects", "Item Void": "item_voids"}.get(event.void_type)
		if key:
			summary[key]["count"] += 1
			summary[key]["value"] += flt(event.voided_amount)
			if key == "item_voids" and event.approval_mode == "Manager PIN":
				summary[key]["manager_pin_count"] += 1
	cancelled = {e.get("invoice") for e in events if e.void_type == "Cancelled Check"}
	gross = 0
	for doc in headers:
		if doc.docstatus == 2:
			if not cancelled_check(doc, doc.name in cancelled):
				continue
			key = "cancelled_checks"
		elif doc.is_return:
			key = "returns"
		else:
			gross += flt(doc.grand_total)
			continue
		summary[key]["count"] += 1
		summary[key]["value"] += abs(flt(doc.grand_total))
	lines = summarize_lines(events, gross)
	summary["top_reasons"] = lines["by_reason"]
	if audit:
		summary["by_employee"] = lines["by_employee"]
		summary["by_approver"] = lines["by_approver"]
	summary["percent_of_gross"] = lines["void_pct_gross"]
	return summary


@frappe.whitelist()
def shift_void_summary(pos_opening_entry=None, pos_profile=None):
	from ury.ury_pos.api import getBranch
	from ury.ury_pos.till_controls import _resolve_open_shift

	if not pos_profile and not pos_opening_entry:
		own_shifts = frappe.get_list(
			"POS Opening Entry",
			filters={"user": frappe.session.user, "status": "Open", "docstatus": 1},
			pluck="name",
			order_by="period_start_date desc",
			limit_page_length=1,
		)
		if not own_shifts:
			frappe.throw("No open shift for this user.", frappe.PermissionError)
		pos_opening_entry = own_shifts[0]
	if not pos_profile and pos_opening_entry:
		pos_profile = frappe.db.get_value("POS Opening Entry", pos_opening_entry, "pos_profile")
	profile = frappe.get_doc("POS Profile", pos_profile)
	audit = audit_access()
	opening = (
		frappe.db.get_value(
			"POS Opening Entry",
			pos_opening_entry,
			[
				"name",
				"pos_profile",
				"company",
				"user",
				"status",
				"period_start_date",
				"period_end_date",
				"docstatus",
			],
			as_dict=True,
		)
		if pos_opening_entry
		else _resolve_open_shift(profile, required=False)
	)
	if (
		not opening
		or opening.pos_profile != profile.name
		or opening.docstatus != 1
		or opening.company != profile.company
		or not frappe.has_permission("POS Profile", "read", doc=profile)
		or profile.get("branch") != getBranch()
		or not audit
		and (
			"URY Cashier" not in frappe.get_roles()
			or opening.user != frappe.session.user
			or opening.status != "Open"
		)
	):
		frappe.throw("Not permitted to read this shift.", frappe.PermissionError)
	# New events pin the exact opening, including on shared tills. Count check
	# headers once even when their audit group contains several lines.
	events = frappe.get_all(
		"POS Void Event",
		filters={
			"pos_opening_entry": opening.name,
			"void_type": ["in", ["Cancelled Check", "Post-Close Reversal"]],
		},
		pluck="invoice",
		order_by="invoice",
		distinct=True,
	)
	header_fields = ["name", "docstatus", "is_return", "grand_total", "creation", "cancel_reason"]
	scope = dict(company=opening.company, pos_profile=profile.name, docstatus=["in", [1, 2]])
	headers = (
		frappe.get_all(
			"POS Invoice", filters=dict(scope, name=["in", events]), fields=header_fields, limit_page_length=0
		)
		if events
		else []
	)
	# Unlinked discards can belong to any operator on the shared till. Exclude
	# headers with an authoritative event on a different opening.
	start, end = opening.period_start_date, opening.get("period_end_date") or now_datetime()
	legacy = frappe.get_all(
		"POS Invoice",
		filters=dict(scope, modified=["between", [start, end]]),
		or_filters={"docstatus": 2, "is_return": 1},
		fields=header_fields,
		limit_page_length=0,
	)
	candidates = [r for r in legacy if r.docstatus == 2 or r.is_return]
	if candidates:
		recorded = set(
			frappe.get_all(
				"POS Void Event",
				filters={
					"invoice": ["in", [r.name for r in candidates]],
					"void_type": ["in", ["Cancelled Check", "Post-Close Reversal"]],
				},
				pluck="invoice",
				order_by="invoice",
				distinct=True,
			)
		)
		headers.extend(r for r in candidates if r.name not in recorded)
	# ERPNext uses posting date/time to attribute sales to the till period. Later
	# edits to a closed invoice must not move its gross into another shift.
	from frappe.utils import get_datetime

	start, end = get_datetime(start), get_datetime(end)
	sales = frappe.get_all(
		"POS Invoice",
		filters=dict(
			scope,
			docstatus=1,
			is_return=0,
			posting_date=["between", [start.date(), end.date()]],
		),
		fields=header_fields + ["posting_date", "posting_time"],
		limit_page_length=0,
	)
	headers.extend(
		sale
		for sale in sales
		if sale.docstatus == 1
		and not sale.is_return
		and start <= get_datetime(f"{sale.posting_date} {sale.posting_time}") <= end
	)
	return _aggregate({"pos_opening_entry": opening.name}, headers, audit)


@frappe.whitelist()
def business_date_void_summary(branch, business_date):
	from ury.ury.report_api.utils import require_manager

	require_manager()
	company = frappe.db.get_value("Branch", branch, "company")
	if not (
		company
		and frappe.has_permission("Branch", "read", doc=branch)
		and frappe.has_permission("Company", "read", doc=company)
	):
		frappe.throw("Not permitted to read this branch.", frappe.PermissionError)
	scope = dict(company=company, branch=branch, docstatus=["in", [1, 2]])
	fields = ["name", "docstatus", "is_return", "grand_total", "creation", "cancel_reason"]
	dates = [{"posting_date": business_date}]
	if frappe.get_meta("POS Invoice").has_field("custom_business_date"):
		dates = [
			{"custom_business_date": business_date},
			{"custom_business_date": ["is", "not set"], "posting_date": business_date},
		]
	headers = [
		row
		for date_filter in dates
		for row in frappe.get_list(
			"POS Invoice", filters={**scope, **date_filter}, fields=fields, limit_page_length=0
		)
	]
	return _aggregate(dict(company=company, branch=branch, business_date=business_date), headers, True)
