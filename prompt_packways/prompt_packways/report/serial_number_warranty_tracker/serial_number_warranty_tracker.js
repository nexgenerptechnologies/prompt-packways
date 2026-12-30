frappe.query_reports["Serial Number Warranty Tracker"] = {
    filters: [
        {
            fieldname: "serial_no",
            label: __("Serial No"),
            fieldtype: "Data",
        },
        {
            fieldname: "item_code",
            label: __("Item"),
            fieldtype: "Link",
            options: "Item",
        },
        {
            fieldname: "customer",
            label: __("Customer"),
            fieldtype: "Link",
            options: "Customer",
        },
        {
            fieldname: "warranty_status",
            label: __("Warranty Status"),
            fieldtype: "Select",
            options: "\nUnder Warranty\nOut of Warranty\nIn Stock (Not Dispatched)",
        },
    ],
};
