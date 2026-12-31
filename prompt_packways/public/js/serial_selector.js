function setup_serial_filter(frm) {
	frm.set_query("custom_supplier_serial_no", "items", (doc, cdt, cdn) => {
		const row = locals[cdt][cdn];
		const filters = { status: "In Stock" };
		if (row && row.item_code) {
			filters.item_code = row.item_code;
		}
		return { filters };
	});
}

frappe.ui.form.on("Delivery Note", {
	setup(frm) {
		setup_serial_filter(frm);
	},
	refresh(frm) {
		setup_serial_filter(frm);
	},
});

frappe.ui.form.on("Sales Invoice", {
	setup(frm) {
		setup_serial_filter(frm);
	},
	refresh(frm) {
		setup_serial_filter(frm);
	},
});
