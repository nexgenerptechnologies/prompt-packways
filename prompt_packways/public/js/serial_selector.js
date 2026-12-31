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

function autofill_single_serial(frm, cdt, cdn) {
	const row = locals[cdt][cdn];
	if (!row || !row.item_code || row.custom_supplier_serial_no) {
		return;
	}
	frappe.db
		.get_list("Equipment Serial Registry", {
			filters: { item_code: row.item_code, status: "In Stock" },
			fields: ["name"],
			limit: 2,
		})
		.then((res) => {
			if (res && res.length === 1) {
				frappe.model.set_value(cdt, cdn, "custom_supplier_serial_no", res[0].name);
			}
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

frappe.ui.form.on("Delivery Note Item", {
	item_code(frm, cdt, cdn) {
		autofill_single_serial(frm, cdt, cdn);
	},
});

frappe.ui.form.on("Sales Invoice Item", {
	item_code(frm, cdt, cdn) {
		autofill_single_serial(frm, cdt, cdn);
	},
});
