import frappe
from frappe.model.document import Document
from frappe.utils import add_days, cint


class EquipmentSerialRegistry(Document):
    def validate(self):
        if cint(self.warranty_period) <= 0 and self.item_code:
            item_w = cint(frappe.db.get_value("Item", self.item_code, "warranty_period") or 0)
            self.warranty_period = item_w if item_w > 0 else 365

        if self.dispatch_date and cint(self.warranty_period) > 0:
            self.warranty_expiry_date = add_days(self.dispatch_date, cint(self.warranty_period))
        elif not self.dispatch_date:
            self.warranty_expiry_date = None

    def on_update(self):
        if frappe.flags.get("in_warranty_sync"):
            return
        if self.item_code and cint(self.warranty_period) > 0:
            current_item_w = cint(frappe.db.get_value("Item", self.item_code, "warranty_period") or 0)
            if current_item_w <= 0:
                frappe.flags.in_warranty_sync = True
                try:
                    frappe.db.set_value("Item", self.item_code, "warranty_period", str(cint(self.warranty_period)))
                finally:
                    frappe.flags.in_warranty_sync = False
