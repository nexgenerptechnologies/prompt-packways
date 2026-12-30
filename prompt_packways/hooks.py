app_name = "prompt_packways"
app_title = "Prompt Packways"
app_publisher = "Nexgen ERP Technologies"
app_description = "Purchase Invoice PDF import and Item Master verification for Prompt Packways"
app_email = "nexgenerptechnologies@gmail.com"
app_license = "mit"

required_apps = ["erpnext"]

doctype_js = {
    "Purchase Invoice": "public/js/purchase_invoice.js",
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
                ],
            ]
        ],
    }
]
