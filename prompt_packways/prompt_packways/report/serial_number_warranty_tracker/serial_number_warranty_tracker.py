import frappe
from frappe.utils import date_diff, getdate, nowdate


def execute(filters=None):
    filters = filters or {}
    columns = [
        {"label": "Serial No", "fieldname": "serial_no", "fieldtype": "Link", "options": "Serial No", "width": 165},
        {"label": "Item Code", "fieldname": "item_code", "fieldtype": "Link", "options": "Item", "width": 140},
        {"label": "Item Name", "fieldname": "item_name", "fieldtype": "Data", "width": 180},
        {"label": "Status", "fieldname": "status", "fieldtype": "Data", "width": 95},
        {"label": "Warehouse", "fieldname": "warehouse", "fieldtype": "Link", "options": "Warehouse", "width": 130},
        {"label": "Purchase Invoice Date", "fieldname": "purchase_date", "fieldtype": "Date", "width": 135},
        {"label": "Purchase Invoice", "fieldname": "purchase_doc", "fieldtype": "Data", "width": 155},
        {"label": "Supplier", "fieldname": "supplier", "fieldtype": "Link", "options": "Supplier", "width": 160},
        {"label": "Sales Invoice Date", "fieldname": "delivery_date", "fieldtype": "Date", "width": 130},
        {"label": "Sales Invoice", "fieldname": "delivery_doc", "fieldtype": "Data", "width": 150},
        {"label": "Customer", "fieldname": "customer", "fieldtype": "Link", "options": "Customer", "width": 170},
        {"label": "Warranty (Days)", "fieldname": "warranty_period", "fieldtype": "Int", "width": 110},
        {"label": "Warranty Expiry", "fieldname": "warranty_expiry_date", "fieldtype": "Date", "width": 115},
        {"label": "Days Left", "fieldname": "days_left", "fieldtype": "Int", "width": 90},
        {"label": "Warranty Status", "fieldname": "warranty_status", "fieldtype": "Data", "width": 150},
    ]

    conditions = ["1=1"]
    params = {}
    if filters.get("serial_no"):
        conditions.append("sn.name LIKE %(serial_no)s")
        params["serial_no"] = f"%{filters['serial_no'].strip()}%"
    if filters.get("item_code"):
        conditions.append("sn.item_code = %(item_code)s")
        params["item_code"] = filters["item_code"]
    if filters.get("customer"):
        conditions.append("sn.customer = %(customer)s")
        params["customer"] = filters["customer"]

    serial_rows = frappe.db.sql(
        f"""
        SELECT sn.name AS serial_no, sn.item_code, sn.item_name, sn.status, sn.warehouse,
               sn.customer, sn.warranty_period, sn.warranty_expiry_date, sn.maintenance_status,
               sn.posting_date, sn.reference_doctype, sn.reference_name
        FROM `tabSerial No` sn
        WHERE {' AND '.join(conditions)}
        ORDER BY sn.modified DESC
        LIMIT 500
        """,
        params,
        as_dict=True,
    )

    if not serial_rows:
        return columns, []

    serial_names = [r.serial_no for r in serial_rows]
    inward_map = {}
    outward_map = {}

    if frappe.db.exists("DocType", "Serial and Batch Entry"):
        entries = frappe.db.sql(
            """
            SELECT e.serial_no, b.type_of_transaction, DATE(b.posting_datetime) AS posting_date,
                   b.voucher_type, b.voucher_no
            FROM `tabSerial and Batch Entry` e
            INNER JOIN `tabSerial and Batch Bundle` b ON b.name = e.parent
            WHERE b.docstatus = 1
              AND e.serial_no IN %(serials)s
            ORDER BY b.posting_datetime ASC, b.creation ASC
            """,
            {"serials": serial_names},
            as_dict=True,
        )
        for ent in entries:
            if ent.type_of_transaction == "Inward" and ent.serial_no not in inward_map:
                inward_map[ent.serial_no] = ent
            elif ent.type_of_transaction == "Outward":
                outward_map[ent.serial_no] = ent

    today = getdate(nowdate())
    purchase_cache = {}
    customer_cache = {}
    result = []

    for r in serial_rows:
        inw = inward_map.get(r.serial_no)
        out = outward_map.get(r.serial_no)

        purchase_date = inw.posting_date if inw else r.posting_date
        purchase_doc = inw.voucher_no if inw else (r.reference_name or "")
        supplier = ""
        if inw and inw.voucher_type in ("Purchase Invoice", "Purchase Receipt"):
            key = (inw.voucher_type, inw.voucher_no)
            if key not in purchase_cache:
                if inw.voucher_type == "Purchase Invoice":
                    purchase_cache[key] = frappe.db.get_value(
                        "Purchase Invoice", inw.voucher_no, ["supplier", "bill_no", "bill_date"], as_dict=True
                    ) or {}
                else:
                    purchase_cache[key] = frappe.db.get_value(
                        "Purchase Receipt", inw.voucher_no, ["supplier"], as_dict=True
                    ) or {}
            p_info = purchase_cache[key]
            supplier = p_info.get("supplier") or ""
            if p_info.get("bill_no"):
                purchase_doc = p_info["bill_no"]
            if p_info.get("bill_date"):
                purchase_date = p_info["bill_date"]

        delivery_date = out.posting_date if out else None
        delivery_doc = out.voucher_no if out else ""
        customer = r.customer or ""
        if not customer and out and out.voucher_type in ("Delivery Note", "Sales Invoice"):
            key = (out.voucher_type, out.voucher_no)
            if key not in customer_cache:
                customer_cache[key] = frappe.db.get_value(out.voucher_type, out.voucher_no, "customer") or ""
            customer = customer_cache[key]

        days_left = 0
        if not delivery_date and r.status == "Active":
            w_status = "In Stock (Not Dispatched)"
        elif r.warranty_expiry_date:
            exp = getdate(r.warranty_expiry_date)
            if exp >= today:
                w_status = "Under Warranty"
                days_left = date_diff(exp, today)
            else:
                w_status = "Out of Warranty"
        else:
            w_status = r.maintenance_status or "Not Set"

        if filters.get("warranty_status") and w_status != filters["warranty_status"]:
            continue

        result.append(
            {
                "serial_no": r.serial_no,
                "item_code": r.item_code,
                "item_name": r.item_name,
                "status": r.status,
                "warehouse": r.warehouse,
                "purchase_date": purchase_date,
                "purchase_doc": purchase_doc,
                "supplier": supplier,
                "delivery_date": delivery_date,
                "delivery_doc": delivery_doc,
                "customer": customer,
                "warranty_period": r.warranty_period,
                "warranty_expiry_date": r.warranty_expiry_date,
                "days_left": days_left,
                "warranty_status": w_status,
            }
        )

    return columns, result
