# Copyright (c) 2026, Tridz Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import os
import frappe
from frappe import _
from ury.ury_pos.outlet_context import assert_outlet_access
from ury.ury.print_format.thermal_layout import (
    UNSET, OFFSET_LIMIT, PAPER_WIDTHS, build_alignment_test_slip_html, profile_fields,
    resolve_thermal_print_config, validate_calibration,
)
from ury.brand import coded_message
from ury.ury.printing.file_store import get_job, save_job


@frappe.whitelist()
def retry_print_job(print_job_id: str, target_printer: str = None) -> dict:
    """Whitelisted API to retry a failed URY print job directly from the UI.

    Guest bills use a fresh authorization on the current invoice. Other jobs reuse
    the saved PDF when available.
    """
    job = get_job(print_job_id)
    if not job:
        frappe.throw(_("Print Job '{0}' not found.").format(print_job_id), frappe.DoesNotExistError)

    if job.get("job_type") == "BILL_COPY":
        frappe.throw(coded_message("COPY-001", "Retry from the closed check."), frappe.PermissionError)

    result = _dispatch_retry(job, print_job_id, target_printer)
    if result.get("status") == "Success":
        job["retry_count"] = int(job.get("retry_count") or 0) + 1
        job["last_retry_job_id"] = result.get("print_job_id")
        save_job(print_job_id, job)

    return result


def _dispatch_retry(job, print_job_id, target_printer):
    file_path = job.get("file_path")
    invoice = job.get("invoice") or job.get("reference_name")

    if job.get("job_type", "BILL") == "BILL" and invoice and job.get("reference_doctype", "POS Invoice") == "POS Invoice":
        from ury.ury.api.ury_print import network_printing

        return network_printing("POS Invoice", invoice, target_printer or job.get("printer"),
                                print_format=job.get("print_format"), pos_profile=job.get("pos_profile"))

    # If file is missing on disk, regenerate PDF fresh
    if not file_path or not os.path.exists(file_path):
        doctype = job.get("reference_doctype") or ("POS Invoice" if invoice else "URY KOT")
        docname = job.get("reference_name") or invoice
        if doctype and docname and frappe.db.exists(doctype, docname):
            pdf_content = frappe.get_print(doctype, docname, print_format=job.get("print_format"), as_pdf=True)
            file_path = os.path.join("/", "tmp", f"frappe-pdf-{frappe.generate_hash()}.pdf")
            with open(file_path, "wb") as f:
                f.write(pdf_content)
            job["file_path"] = file_path
            save_job(print_job_id, job)

    if not file_path or not os.path.exists(file_path):
        frappe.throw(_("Unable to resolve printable file for Print Job '{0}'.").format(print_job_id))

    printer_name = target_printer or job.get("printer")
    if not printer_name or not frappe.db.exists("Network Printer Settings", printer_name):
        frappe.throw(_("Network Printer Settings '{0}' not found.").format(printer_name))

    printer_doc = frappe.get_doc("Network Printer Settings", printer_name)
    extra_meta = {
        "retry_of": print_job_id,
        "invoice": invoice,
        "job_type": job.get("job_type", "BILL"),
    }

    return printer_doc.print_file(
        file_path=file_path,
        job_name=job.get("reference_name") or invoice,
        job_type=job.get("job_type", "BILL"),
        extra_metadata=extra_meta,
    )


def _can_calibrate():
    return bool({"URY Manager", "System Manager"}.intersection(frappe.get_roles()))


def _require_calibration_manager():
    if not _can_calibrate():
        raise frappe.PermissionError(_("Only managers may change receipt calibration."))


def _calibration_response(profile):
    return {
        **resolve_thermal_print_config(pos_profile=profile),
        "bounds": {
            paper: {"default": default, "min": low, "max": high}
            for paper, (default, low, high) in PAPER_WIDTHS.items()
        },
        "offset_limit": OFFSET_LIMIT,
        "can_edit": _can_calibrate() and frappe.has_permission("POS Profile", ptype="write", doc=profile),
    }


@frappe.whitelist()
def get_receipt_calibration(pos_profile: str):
    assert_outlet_access(pos_profile)
    return _calibration_response(frappe.get_doc("POS Profile", pos_profile))


@frappe.whitelist(methods=["POST"])
def save_receipt_calibration(pos_profile: str, paper_width: str, printable_width_mm=UNSET,
                             horizontal_offset_mm=0.0, density=UNSET, show_logo=UNSET, receipt_header=UNSET,
                             receipt_footer_note=UNSET, receipt_amounts=UNSET):
    assert_outlet_access(pos_profile)
    _require_calibration_manager()
    if printable_width_mm is None or horizontal_offset_mm is None:
        raise frappe.ValidationError(_("Printable width and horizontal offset must be numbers."))
    config = validate_calibration(
        paper_width, None if printable_width_mm is UNSET else printable_width_mm, horizontal_offset_mm,
        density=density, show_logo=show_logo, receipt_header=receipt_header,
        receipt_footer_note=receipt_footer_note, receipt_amounts=receipt_amounts
    )
    profile = frappe.get_doc("POS Profile", pos_profile)
    if not frappe.has_permission("POS Profile", ptype="write", doc=profile):
        raise frappe.PermissionError(_("Write permission on this POS Profile is required."))
    fields = profile_fields(config)
    if not all(profile.meta.has_field(field) for field in fields):
        raise frappe.ValidationError(_("Migrate the site before saving receipt calibration."))
    profile.update(fields)
    profile.save()
    return _calibration_response(profile)


@frappe.whitelist()
def get_alignment_test_slip_html(pos_profile: str, paper_width: str | None = None,
                                 printable_width_mm=None, horizontal_offset_mm=None, density=UNSET,
                                 show_logo=UNSET, receipt_header=UNSET, receipt_footer_note=UNSET,
                                 receipt_amounts=UNSET):
    assert_outlet_access(pos_profile)
    profile = frappe.get_doc("POS Profile", pos_profile)
    config = resolve_thermal_print_config(pos_profile=profile)
    controls = dict(
        density=density, show_logo=show_logo, receipt_header=receipt_header,
        receipt_footer_note=receipt_footer_note, receipt_amounts=receipt_amounts,
    )
    geometry = (paper_width, printable_width_mm, horizontal_offset_mm)
    if any(v is not UNSET for v in controls.values()) or any(v is not None for v in geometry):
        _require_calibration_manager()
        if printable_width_mm is None and (paper_width is None or paper_width == config["paper_width"]):
            printable_width_mm = config["printable_width_mm"]
        config.update(validate_calibration(
            config["paper_width"] if paper_width is None else paper_width, printable_width_mm,
            config["horizontal_offset_mm"] if horizontal_offset_mm is None else horizontal_offset_mm, **controls,
        ))
    return build_alignment_test_slip_html(config, pos_profile, profile.company)
