app_name = "prompt_packways"
app_title = "Prompt Packways"
app_publisher = "Nexgen ERP Technologies"
app_description = "Purchase Invoice PDF import and Item Master verification for Prompt Packways"
app_email = "nexgenerptechnologies@gmail.com"
app_license = "mit"

required_apps = ["erpnext"]

doctype_js = {
    "Purchase Invoice": "public/js/purchase_invoice.js",
    "Purchase Receipt": "public/js/purchase_invoice.js",
    "Delivery Note": "public/js/serial_selector.js",
    "Sales Invoice": "public/js/serial_selector.js",
}

doc_events = {
    "Item": {
        "on_update": "prompt_packways.api.serial_tracker.on_update_item",
    },
    "Purchase Receipt": {
        "on_submit": "prompt_packways.api.serial_tracker.on_submit_purchase_receipt",
        "on_cancel": "prompt_packways.api.serial_tracker.on_cancel_purchase_receipt",
    },
    "Purchase Invoice": {
        "on_submit": "prompt_packways.api.serial_tracker.on_submit_purchase_invoice",
        "on_cancel": "prompt_packways.api.serial_tracker.on_cancel_purchase_invoice",
    },
    "Delivery Note": {
        "on_submit": "prompt_packways.api.serial_tracker.on_submit_dispatch",
        "on_cancel": "prompt_packways.api.serial_tracker.on_cancel_dispatch",
    },
    "Sales Invoice": {
        "on_submit": "prompt_packways.api.serial_tracker.on_submit_dispatch",
        "on_cancel": "prompt_packways.api.serial_tracker.on_cancel_dispatch",
    },
}

fixtures = [
    {
        "dt": "Custom Field",
        "filters": [
            [
                "name",
                "in",
                [
                    "Purchase Invoice Item-custom_supplier_so_no",
                    "Purchase Invoice Item-custom_supplier_serial_no",
                    "Purchase Receipt-custom_supplier_invoice_no",
                    "Purchase Receipt-custom_supplier_invoice_date",
                    "Purchase Receipt Item-custom_supplier_so_no",
                    "Purchase Receipt Item-custom_supplier_serial_no",
                    "Delivery Note Item-custom_supplier_serial_no",
                    "Sales Invoice Item-custom_supplier_serial_no",
                ],
            ]
        ],
    }
]
