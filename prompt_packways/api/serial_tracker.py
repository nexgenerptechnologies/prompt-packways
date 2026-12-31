import re
import frappe
from frappe.utils import add_days, cint


def _split_serials(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [s.strip() for s in re.split(r"[\n,;]+", str(raw)) if s.strip()]


def on_submit_purchase_invoice(doc, method=None):
    if doc.get("is_return"):
        return
    if not frappe.db.exists("DocType", "Equipment Serial Registry"):
        return

    for row in doc.get("items") or []:
        serials = _split_serials(row.get("custom_supplier_serial_no") or row.get("serial_no"))
        if not serials:
            continue

        warranty_days = cint(frappe.db.get_value("Item", row.item_code, "warranty_period") or 0) or 365
        for sn in serials:
            if frappe.db.exists("Equipment Serial Registry", sn):
                reg = frappe.get_doc("Equipment Serial Registry", sn)
            else:
                reg = frappe.new_doc("Equipment Serial Registry")
                reg.serial_no = sn

            reg.item_code = row.item_code
            reg.item_name = row.item_name
            reg.status = "In Stock"
            reg.warehouse = row.get("warehouse")
            reg.supplier = doc.supplier
            reg.purchase_invoice = doc.name
            reg.supplier_invoice_no = doc.bill_no or doc.name
            reg.supplier_invoice_date = doc.bill_date or doc.posting_date
            reg.supplier_so_no = row.get("custom_supplier_so_no") or ""
            reg.warranty_period = warranty_days
            reg.save(ignore_permissions=True)


def on_cancel_purchase_invoice(doc, method=None):
    if not frappe.db.exists("DocType", "Equipment Serial Registry"):
        return
    regs = frappe.get_all(
        "Equipment Serial Registry",
        filters={"purchase_invoice": doc.name, "status": "In Stock"},
        pluck="name",
    )
    for name in regs:
        frappe.db.set_value("Equipment Serial Registry", name, "status", "Cancelled")


def on_submit_dispatch(doc, method=None):
    if doc.get("is_return"):
        return
    if not frappe.db.exists("DocType", "Equipment Serial Registry"):
        return

    for row in doc.get("items") or []:
        serials = _split_serials(row.get("custom_supplier_serial_no") or row.get("serial_no"))
        if not serials:
            continue

        item_warranty = cint(frappe.db.get_value("Item", row.item_code, "warranty_period") or 0)
        for sn in serials:
            if not frappe.db.exists("Equipment Serial Registry", sn):
                continue
            reg = frappe.get_doc("Equipment Serial Registry", sn)
            reg.status = "Dispatched"
            reg.customer = doc.customer
            reg.delivery_doctype = doc.doctype
            reg.delivery_doc = doc.name
            reg.dispatch_date = doc.posting_date
            reg_days = cint(reg.warranty_period or 0)
            if reg_days > 0 and reg_days != 365:
                w_days = reg_days
            else:
                w_days = item_warranty or reg_days or 365
            reg.warranty_period = w_days
            reg.warranty_expiry_date = add_days(doc.posting_date, w_days) if w_days > 0 else None
            reg.save(ignore_permissions=True)


def on_update_item(doc, method=None):
    if frappe.flags.get("in_warranty_sync"):
        return
    if not frappe.db.exists("DocType", "Equipment Serial Registry"):
        return
    w_days = cint(doc.get("warranty_period") or 0)
    if w_days <= 0:
        return

    regs = frappe.get_all(
        "Equipment Serial Registry",
        filters={"item_code": doc.name, "status": ["!=", "Cancelled"]},
        fields=["name", "dispatch_date", "warranty_period"],
    )
    if not regs:
        return

    frappe.flags.in_warranty_sync = True
    try:
        for r in regs:
            updates = {"warranty_period": w_days}
            if r.dispatch_date:
                updates["warranty_expiry_date"] = add_days(r.dispatch_date, w_days)
            frappe.db.set_value("Equipment Serial Registry", r.name, updates)
    finally:
        frappe.flags.in_warranty_sync = False


def on_cancel_dispatch(doc, method=None):
    if not frappe.db.exists("DocType", "Equipment Serial Registry"):
        return
    regs = frappe.get_all(
        "Equipment Serial Registry",
        filters={"delivery_doc": doc.name, "status": "Dispatched"},
        pluck="name",
    )
    for name in regs:
        frappe.db.set_value(
            "Equipment Serial Registry",
            name,
            {
                "status": "In Stock",
                "customer": None,
                "delivery_doctype": None,
                "delivery_doc": None,
                "dispatch_date": None,
                "warranty_expiry_date": None,
            },
        )
