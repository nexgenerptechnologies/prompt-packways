import re
from typing import Any

import frappe
from frappe import _
from frappe.utils.file_manager import get_file_path

from prompt_packways.api.pdf_parser import PDFParseError, parse_purchase_invoice_pdf

UOM_ALIASES: dict[str, list[str]] = {
    "ECH": ["ECH", "Each", "Nos", "PCS", "Unit"],
    "NUM": ["NUM", "Nos", "Numbers", "Each", "Unit"],
    "PCS": ["PCS", "Nos", "Each", "Unit"],
    "KG": ["KG", "Kg", "Kilogram", "Kgs"],
    "MTR": ["MTR", "Meter", "Metre", "Mtrs", "M"],
    "TON": ["TON", "Tonne", "MT", "Metric Ton"],
}


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip()).lower()


def _find_supplier(gstin: str, supplier_name: str, fallback_supplier: str | None = None) -> str | None:
    """Resolve ERPNext Supplier by GSTIN, tax_id, or supplier_name."""
    if gstin:
        # India Compliance adds `gstin` on Supplier; standard ERPNext has `tax_id`
        meta = frappe.get_meta("Supplier")
        if meta.has_field("gstin"):
            found = frappe.db.get_value("Supplier", {"gstin": gstin, "disabled": 0}, "name")
            if found:
                return found
        found = frappe.db.get_value("Supplier", {"tax_id": gstin, "disabled": 0}, "name")
        if found:
            return found

    if supplier_name:
        found = frappe.db.get_value(
            "Supplier", {"supplier_name": ["like", f"%{supplier_name.split()[0]}%"], "disabled": 0}, "name"
        )
        if found:
            return found

    return fallback_supplier


def match_item_in_master(parsed_item: dict[str, Any], supplier: str | None = None) -> tuple[dict | None, str]:
    """
    Match a parsed PDF item against ERPNext Item Master (`item_code`, `item_name`, `description`,
    and `Item Supplier.supplier_part_no`).
    Returns (item_doc_dict, match_reason) or (None, "").
    """
    raw_code = (parsed_item.get("raw_code") or "").strip()
    alt_codes = [c.strip() for c in (parsed_item.get("alternate_codes") or []) if c.strip()]
    description = (parsed_item.get("description") or "").strip()
    full_text = (parsed_item.get("full_text") or "").strip()

    code_candidates = []
    for c in [raw_code, *alt_codes]:
        if c and c not in code_candidates:
            code_candidates.append(c)

    fields = ["name", "item_code", "item_name", "description", "stock_uom"]

    # 1. Exact item_code match
    for candidate in [*code_candidates, full_text]:
        if not candidate:
            continue
        item = frappe.db.get_value("Item", {"item_code": candidate, "disabled": 0}, fields, as_dict=True)
        if item:
            return item, "item_code"

    # 2. Supplier Part No match in Item Supplier child table
    if supplier and code_candidates:
        for code in code_candidates:
            parent = frappe.db.get_value(
                "Item Supplier",
                {"supplier": supplier, "supplier_part_no": code},
                "parent",
            )
            if parent:
                item = frappe.db.get_value("Item", {"name": parent, "disabled": 0}, fields, as_dict=True)
                if item:
                    return item, "supplier_part_no"

    # 3. Exact item_name match (case-insensitive)
    for candidate in [full_text, description, *code_candidates]:
        if not candidate:
            continue
        item = frappe.db.get_value("Item", {"item_name": candidate, "disabled": 0}, fields, as_dict=True)
        if item:
            return item, "item_name_exact"

    # 4. Substring match in item_name or description containing the supplier item code
    #    Handles ERPNext items where item_name = "<Code> - <Description>" or "<Description>-<Code>"
    for code in code_candidates:
        if len(code) < 4:
            continue
        matches = frappe.get_all(
            "Item",
            filters={"disabled": 0},
            or_filters=[
                ["item_name", "like", f"%{code}%"],
                ["description", "like", f"%{code}%"],
            ],
            fields=fields,
            limit=10,
        )
        if len(matches) == 1:
            return matches[0], "item_name_or_description_code"
        if len(matches) > 1 and description:
            norm_desc = _normalize_text(description)
            for m in matches:
                if norm_desc in _normalize_text(m.item_name) or norm_desc in _normalize_text(m.description):
                    return m, "item_name_or_description_code_and_desc"
            return matches[0], "item_name_or_description_code"

    # 5. Description text match in item_name or description
    if description and len(description) >= 5:
        matches = frappe.get_all(
            "Item",
            filters={"disabled": 0},
            or_filters=[
                ["item_name", "like", f"%{description}%"],
                ["description", "like", f"%{description}%"],
            ],
            fields=fields,
            limit=5,
        )
        if matches:
            return matches[0], "description_text"

    return None, ""


def resolve_item_uom(item_code: str, stock_uom: str, pdf_uom: str) -> str | None:
    """
    Verify that the PDF UOM (or its mapped alias) is configured on the Item
    (`stock_uom` or `UOM Conversion Detail` child table).
    Returns the matching ERPNext UOM name, or None if not matched.
    """
    allowed_uoms = [stock_uom]
    child_uoms = frappe.get_all(
        "UOM Conversion Detail",
        filters={"parent": item_code, "parenttype": "Item"},
        pluck="uom",
    )
    for u in child_uoms:
        if u and u not in allowed_uoms:
            allowed_uoms.append(u)

    allowed_by_lower = {u.lower(): u for u in allowed_uoms if u}

    pdf_uom_clean = (pdf_uom or "").strip()
    if not pdf_uom_clean:
        return stock_uom

    # Direct match on Item's allowed UOMs
    if pdf_uom_clean.lower() in allowed_by_lower:
        return allowed_by_lower[pdf_uom_clean.lower()]

    # Alias match (e.g. ECH -> Nos/Each, NUM -> Nos)
    candidates = UOM_ALIASES.get(pdf_uom_clean.upper(), [pdf_uom_clean])
    for cand in candidates:
        if cand.lower() in allowed_by_lower:
            return allowed_by_lower[cand.lower()]

    return None


@frappe.whitelist()
def parse_and_validate_pdf(file_url: str, supplier: str | None = None) -> dict[str, Any]:
    """
    Parse an uploaded Purchase Invoice PDF, match all items and UOMs against
    the ERPNext Item Master, and return validated Purchase Invoice data.
    Throws a detailed error if any item or UOM does not match.
    """
    if not file_url:
        frappe.throw(_("Please attach a PDF file first."))

    file_path = get_file_path(file_url)
    try:
        parsed = parse_purchase_invoice_pdf(file_path)
    except PDFParseError as exc:
        frappe.throw(_(str(exc)))
    except Exception as exc:
        frappe.log_error(frappe.get_traceback(), "Prompt Packways PDF Parse Error")
        frappe.throw(_("Failed to read PDF: {0}").format(str(exc)))

    resolved_supplier = _find_supplier(
        parsed.get("supplier_gstin", ""),
        parsed.get("supplier_name", ""),
        fallback_supplier=supplier,
    )

    matched_items: list[dict[str, Any]] = []
    mismatches: list[dict[str, Any]] = []

    for row in parsed["items"]:
        item_doc, matched_by = match_item_in_master(row, supplier=resolved_supplier)
        if not item_doc:
            mismatches.append(
                {
                    "row_no": row["row_no"],
                    "pdf_code": row["raw_code"] or "-",
                    "pdf_desc": row["description"] or row["full_text"],
                    "pdf_uom": row["uom"] or "-",
                    "reason": _("Not found in Item Master (checked Item Code, Item Name, Description & Supplier Part No)"),
                }
            )
            continue

        resolved_uom = resolve_item_uom(item_doc["item_code"], item_doc["stock_uom"], row["uom"])
        if not resolved_uom:
            mismatches.append(
                {
                    "row_no": row["row_no"],
                    "pdf_code": row["raw_code"] or item_doc["item_code"],
                    "pdf_desc": row["description"] or item_doc["item_name"],
                    "pdf_uom": row["uom"] or "-",
                    "reason": _("UOM '{0}' is not configured on Item '{1}' (Stock UOM: {2})").format(
                        row["uom"], item_doc["item_code"], item_doc["stock_uom"]
                    ),
                }
            )
            continue

        matched_items.append(
            {
                "row_no": row["row_no"],
                "item_code": item_doc["item_code"],
                "item_name": item_doc["item_name"],
                "uom": resolved_uom,
                "qty": row["qty"],
                "rate": row["rate"],
                "hsn_code": row["hsn_code"],
                "matched_by": matched_by,
            }
        )

    if mismatches:
        rows_html = "".join(
            f"<tr>"
            f"<td>{m['row_no']}</td>"
            f"<td>{frappe.utils.escape_html(str(m['pdf_code']))}</td>"
            f"<td>{frappe.utils.escape_html(str(m['pdf_desc']))}</td>"
            f"<td>{frappe.utils.escape_html(str(m['pdf_uom']))}</td>"
            f"<td>{frappe.utils.escape_html(str(m['reason']))}</td>"
            f"</tr>"
            for m in mismatches
        )
        error_html = _(
            "<p><b>{0} item(s) could not be matched with the Item Master. "
            "Please create or update these items in ERPNext before importing:</b></p>"
            "<table class='table table-bordered table-sm'>"
            "<thead><tr><th>#</th><th>PDF Code</th><th>Description</th><th>UOM</th><th>Mismatch Reason</th></tr></thead>"
            "<tbody>{1}</tbody></table>"
        ).format(len(mismatches), rows_html)
        frappe.throw(error_html, title=_("Item Master Mismatch"))

    return {
        "supplier": resolved_supplier,
        "supplier_name": parsed.get("supplier_name"),
        "bill_no": parsed.get("bill_no"),
        "bill_date": parsed.get("bill_date"),
        "update_stock": 1,
        "items": matched_items,
    }
