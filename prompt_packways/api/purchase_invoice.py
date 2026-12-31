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

    fields = ["name", "item_code", "item_name", "description", "stock_uom", "has_serial_no"]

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


def _get_item_invoice_defaults(item_code: str, company: str | None = None) -> dict[str, Any]:
    """Fetch default warehouse, expense_account, and gst_hsn_code for fast client population."""
    defaults: dict[str, Any] = {}
    item_meta = frappe.get_meta("Item")
    fields = ["description", "stock_uom"]
    if item_meta.has_field("gst_hsn_code"):
        fields.append("gst_hsn_code")

    item_info = frappe.db.get_value("Item", item_code, fields, as_dict=True) or {}
    defaults["description"] = item_info.get("description") or ""
    defaults["stock_uom"] = item_info.get("stock_uom") or "Nos"
    if item_info.get("gst_hsn_code"):
        defaults["gst_hsn_code"] = item_info["gst_hsn_code"]

    if company:
        item_def = frappe.db.get_value(
            "Item Default",
            {"parent": item_code, "parenttype": "Item", "company": company},
            ["default_warehouse", "expense_account"],
            as_dict=True,
        )
        if item_def:
            if item_def.get("default_warehouse"):
                defaults["warehouse"] = item_def["default_warehouse"]
            if item_def.get("expense_account"):
                defaults["expense_account"] = item_def["expense_account"]

        if not defaults.get("expense_account"):
            defaults["expense_account"] = frappe.db.get_value(
                "Company", company, "default_expense_account"
            )

    if not defaults.get("warehouse") and company:
        defaults["warehouse"] = frappe.db.get_value(
            "Warehouse",
            {"company": company, "is_group": 0, "disabled": 0, "warehouse_name": ["like", "%Stores%"]},
            "name",
        ) or frappe.db.get_value(
            "Warehouse",
            {"company": company, "is_group": 0, "disabled": 0},
            "name",
        )

    return defaults


def _get_conversion_factor(item_code: str, uom: str, stock_uom: str) -> float:
    if not uom or uom == stock_uom:
        return 1.0
    cf = frappe.db.get_value(
        "UOM Conversion Detail",
        {"parent": item_code, "parenttype": "Item", "uom": uom},
        "conversion_factor",
    )
    return float(cf or 1.0)


def _check_duplicate_supplier_invoice(
    bill_no: str | None,
    supplier: str | None,
    current_doctype: str | None = None,
    current_name: str | None = None,
) -> None:
    """Prevent uploading the same Supplier Invoice No in both Purchase Invoice and Purchase Receipt."""
    if not bill_no:
        return

    pi_filters: dict[str, Any] = {"bill_no": bill_no, "docstatus": ["!=", 2]}
    if supplier:
        pi_filters["supplier"] = supplier
    if current_doctype == "Purchase Invoice" and current_name:
        pi_filters["name"] = ["!=", current_name]
    existing_pi = frappe.db.get_value("Purchase Invoice", pi_filters, "name")
    if existing_pi:
        frappe.throw(
            _("Supplier Invoice <b>{0}</b> is already uploaded in Purchase Invoice <b>{1}</b>.").format(
                bill_no, existing_pi
            ),
            title=_("Duplicate Supplier Invoice"),
        )

    pr_or_filters: list[list[Any]] = [["supplier_delivery_note", "=", bill_no]]
    if frappe.get_meta("Purchase Receipt").has_field("custom_supplier_invoice_no"):
        pr_or_filters.append(["custom_supplier_invoice_no", "=", bill_no])
    pr_filters: dict[str, Any] = {"docstatus": ["!=", 2]}
    if supplier:
        pr_filters["supplier"] = supplier
    if current_doctype == "Purchase Receipt" and current_name:
        pr_filters["name"] = ["!=", current_name]
    existing_prs = frappe.get_all("Purchase Receipt", filters=pr_filters, or_filters=pr_or_filters, pluck="name", limit=1)
    if existing_prs:
        frappe.throw(
            _("Supplier Invoice <b>{0}</b> is already uploaded in Purchase Receipt <b>{1}</b>.").format(
                bill_no, existing_prs[0]
            ),
            title=_("Duplicate Supplier Invoice"),
        )


@frappe.whitelist()
def parse_and_validate_pdf(
    file_url: str,
    supplier: str | None = None,
    company: str | None = None,
    doctype: str | None = None,
    docname: str | None = None,
) -> dict[str, Any]:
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

    _check_duplicate_supplier_invoice(
        parsed.get("bill_no"),
        resolved_supplier,
        current_doctype=doctype,
        current_name=docname,
    )

    matched_items: list[dict[str, Any]] = []
    mismatches: list[dict[str, Any]] = []

    for row in parsed["items"]:
        item_doc, matched_by = match_item_in_master(row, supplier=resolved_supplier)
        if not item_doc:
            suggested_code = (row.get("raw_code") or "").strip() or (row.get("description") or "")[:140]
            all_codes = " ".join(c.strip() for c in (row.get("alternate_codes") or []) if c.strip()) or suggested_code
            desc_text = (row.get("description") or "").strip()
            suggested_name = (
                f"{all_codes} {desc_text}" if all_codes and desc_text else (desc_text or all_codes)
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
                    "supplier_so_no": row.get("supplier_so_no", ""),
                    "serial_no": row.get("serial_no", ""),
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

        item_defaults = _get_item_invoice_defaults(item_doc["item_code"], company=company)
        stock_uom = item_defaults.get("stock_uom") or item_doc["stock_uom"]
        conversion_factor = _get_conversion_factor(item_doc["item_code"], resolved_uom, stock_uom)

        matched_items.append(
            {
                "row_no": row["row_no"],
                "item_code": item_doc["item_code"],
                "item_name": item_doc["item_name"],
                "description": item_defaults.get("description") or item_doc["item_name"],
                "uom": resolved_uom,
                "stock_uom": stock_uom,
                "conversion_factor": conversion_factor,
                "qty": row["qty"],
                "rate": row["rate"],
                "hsn_code": row["hsn_code"],
                "gst_hsn_code": item_defaults.get("gst_hsn_code") or row["hsn_code"],
                "warehouse": item_defaults.get("warehouse"),
                "expense_account": item_defaults.get("expense_account"),
                "supplier_so_no": row.get("supplier_so_no", ""),
                "serial_no": row.get("serial_no", ""),
                "has_serial_no": int(item_doc.get("has_serial_no") or 0),
                "matched_by": matched_by,
            }
        )

    uom_mismatches = [m for m in mismatches if m["mismatch_type"] == "uom_mismatch"]
    if uom_mismatches:
        rows_html = "".join(
            f"<tr>"
            f"<td>{m['row_no']}</td>"
            f"<td>{frappe.utils.escape_html(str(m.get('item_code') or m['pdf_code']))}</td>"
            f"<td>{frappe.utils.escape_html(str(m['pdf_desc']))}</td>"
            f"<td><b>{frappe.utils.escape_html(str(m['pdf_uom']))}</b></td>"
            f"<td>{frappe.utils.escape_html(str(m['suggested_uom']))}</td>"
            f"</tr>"
            for m in uom_mismatches
        )
        error_html = _(
            "<p><b>UOM Mismatch detected for {0} existing Item(s).</b> "
            "Please correct or add the PDF UOM in the Item Master and re-upload the PDF:</p>"
            "<table class='table table-bordered table-sm'>"
            "<thead><tr><th>#</th><th>Item Code</th><th>Item Name</th><th>PDF UOM</th><th>Item Stock UOM</th></tr></thead>"
            "<tbody>{1}</tbody></table>"
        ).format(len(uom_mismatches), rows_html)
        frappe.throw(error_html, title=_("UOM Mismatch in Item Master"))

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
def create_items_from_pdf(
    items: str | list[dict[str, Any]], supplier: str | None = None, company: str | None = None
) -> list[dict[str, Any]]:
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

        if frappe.db.exists("Item", item_code):
            resolved_item_code = item_code
            resolved_item_name = frappe.db.get_value("Item", item_code, "item_name") or item_name
        else:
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
            # When Stock Settings -> Item Naming By is "Naming Series",
            # ERPNext assigns the generated series (e.g. 11015693) to new_item.item_code / name.
            resolved_item_code = new_item.item_code or new_item.name
            resolved_item_name = new_item.item_name or item_name

        item_defaults = _get_item_invoice_defaults(resolved_item_code, company=company)
        created_rows.append(
            {
                "item_code": resolved_item_code,
                "item_name": resolved_item_name,
                "description": description,
                "uom": stock_uom,
                "stock_uom": stock_uom,
                "conversion_factor": 1.0,
                "qty": float(entry.get("qty") or 0),
                "rate": float(entry.get("rate") or 0),
                "hsn_code": hsn_code,
                "gst_hsn_code": item_defaults.get("gst_hsn_code") or hsn_code,
                "warehouse": item_defaults.get("warehouse"),
                "expense_account": item_defaults.get("expense_account"),
                "supplier_so_no": (entry.get("supplier_so_no") or "").strip(),
                "serial_no": (entry.get("serial_no") or "").strip(),
                "has_serial_no": int(frappe.db.get_value("Item", resolved_item_code, "has_serial_no") or 0),
            }
        )

    return created_rows
