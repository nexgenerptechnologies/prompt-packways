import json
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


def _suggest_erpnext_uom(pdf_uom: str) -> str:
    """Find an existing ERPNext UOM matching the PDF UOM or its aliases."""
    uom_clean = (pdf_uom or "").strip()
    if not uom_clean:
        return "Nos" if frappe.db.exists("UOM", "Nos") else (frappe.db.get_value("UOM", {}, "name") or "Nos")

    exact = frappe.db.get_value("UOM", {"name": uom_clean}, "name")
    if exact:
        return exact

    for cand in UOM_ALIASES.get(uom_clean.upper(), [uom_clean]):
        found = frappe.db.get_value("UOM", {"name": cand}, "name")
        if found:
            return found

    return "Nos" if frappe.db.exists("UOM", "Nos") else uom_clean


def _get_default_item_group() -> str:
    default_group = frappe.db.get_single_value("Stock Settings", "item_group")
    if default_group and frappe.db.exists("Item Group", default_group):
        return default_group
    if frappe.db.exists("Item Group", "Raw Material"):
        return "Raw Material"
    return frappe.db.get_value("Item Group", {"is_group": 0}, "name") or "All Item Groups"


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

    if pdf_uom_clean.lower() in allowed_by_lower:
        return allowed_by_lower[pdf_uom_clean.lower()]

    candidates = UOM_ALIASES.get(pdf_uom_clean.upper(), [pdf_uom_clean])
    for cand in candidates:
        if cand.lower() in allowed_by_lower:
            return allowed_by_lower[cand.lower()]

    return None


@frappe.whitelist()
def parse_and_validate_pdf(file_url: str, supplier: str | None = None) -> dict[str, Any]:
    """
    Parse an uploaded Purchase Invoice PDF, match items and UOMs against
    the ERPNext Item Master, and return both matched items and any mismatches
    so matched items can be populated immediately and missing items can be
    created directly from the UI popup.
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
            suggested_code = (row.get("raw_code") or "").strip() or (row.get("description") or "")[:140]
            desc_text = (row.get("description") or "").strip()
            suggested_name = (
                f"{suggested_code} - {desc_text}" if suggested_code and desc_text else (desc_text or suggested_code)
            )[:140]

            mismatches.append(
                {
                    "row_no": row["row_no"],
                    "mismatch_type": "missing_item",
                    "pdf_code": row["raw_code"] or "-",
                    "pdf_desc": row["description"] or row["full_text"],
                    "pdf_uom": row["uom"] or "-",
                    "suggested_item_code": suggested_code,
                    "suggested_item_name": suggested_name,
                    "suggested_uom": _suggest_erpnext_uom(row.get("uom", "")),
                    "hsn_code": row.get("hsn_code", ""),
                    "qty": row.get("qty", 0),
                    "rate": row.get("rate", 0),
                    "reason": _("Not found in Item Master"),
                }
            )
            continue

        resolved_uom = resolve_item_uom(item_doc["item_code"], item_doc["stock_uom"], row["uom"])
        if not resolved_uom:
            mismatches.append(
                {
                    "row_no": row["row_no"],
                    "mismatch_type": "uom_mismatch",
                    "item_code": item_doc["item_code"],
                    "pdf_code": row["raw_code"] or item_doc["item_code"],
                    "pdf_desc": row["description"] or item_doc["item_name"],
                    "pdf_uom": row["uom"] or "-",
                    "suggested_item_code": item_doc["item_code"],
                    "suggested_item_name": item_doc["item_name"],
                    "suggested_uom": item_doc["stock_uom"],
                    "hsn_code": row.get("hsn_code", ""),
                    "qty": row.get("qty", 0),
                    "rate": row.get("rate", 0),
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

    return {
        "supplier": resolved_supplier,
        "supplier_name": parsed.get("supplier_name"),
        "bill_no": parsed.get("bill_no"),
        "bill_date": parsed.get("bill_date"),
        "update_stock": 1,
        "total_extracted": len(parsed["items"]),
        "default_item_group": _get_default_item_group(),
        "items": matched_items,
        "mismatches": mismatches,
    }


@frappe.whitelist()
def create_items_from_pdf(items: str | list[dict[str, Any]], supplier: str | None = None) -> list[dict[str, Any]]:
    """
    Create missing Item Master records from the Purchase Invoice mismatch popup
    and return them in the format ready to append to Purchase Invoice Items.
    """
    if isinstance(items, str):
        items = json.loads(items)

    if not items:
        return []

    default_item_group = _get_default_item_group()
    item_meta = frappe.get_meta("Item")
    has_hsn_field = item_meta.has_field("gst_hsn_code")

    created_rows: list[dict[str, Any]] = []
    for entry in items:
        item_code = (entry.get("item_code") or "").strip()
        item_name = (entry.get("item_name") or item_code).strip()[:140]
        description = (entry.get("description") or item_name).strip()
        item_group = (entry.get("item_group") or default_item_group).strip()
        stock_uom = (entry.get("uom") or "Nos").strip()
        hsn_code = (entry.get("hsn_code") or "").strip()
        supplier_part_no = (entry.get("pdf_code") or item_code).strip()

        if not item_code:
            frappe.throw(_("Item Code is required for all selected rows."))

        if not frappe.db.exists("Item", item_code):
            doc_dict: dict[str, Any] = {
                "doctype": "Item",
                "item_code": item_code,
                "item_name": item_name,
                "description": description,
                "item_group": item_group,
                "stock_uom": stock_uom,
                "is_stock_item": 1,
            }

            if has_hsn_field and hsn_code and frappe.db.exists("GST HSN Code", hsn_code):
                doc_dict["gst_hsn_code"] = hsn_code

            if supplier and supplier_part_no and supplier_part_no != "-":
                doc_dict["supplier_items"] = [
                    {
                        "supplier": supplier,
                        "supplier_part_no": supplier_part_no,
                    }
                ]

            new_item = frappe.get_doc(doc_dict)
            new_item.insert()

        created_rows.append(
            {
                "item_code": item_code,
                "item_name": item_name,
                "uom": stock_uom,
                "qty": float(entry.get("qty") or 0),
                "rate": float(entry.get("rate") or 0),
                "hsn_code": hsn_code,
            }
        )

    return created_rows
