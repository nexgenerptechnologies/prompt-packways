frappe.ui.form.on("Purchase Invoice", {
	refresh(frm) {
		if (frm.doc.docstatus === 0) {
			frm.add_custom_button(__("Upload PDF Invoice"), () => {
				open_pdf_upload_dialog(frm);
			});
		}
	},
});

function open_pdf_upload_dialog(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Upload Supplier Purchase Invoice (PDF)"),
		fields: [
			{
				label: __("Purchase Invoice PDF"),
				fieldname: "pdf_file",
				fieldtype: "Attach",
				reqd: 1,
				description: __("Supported layouts: Signode India Limited, Godrej & Boyce Mfg Co. Ltd."),
			},
		],
		primary_action_label: __("Verify & Fetch Items"),
		primary_action(values) {
			if (!values.pdf_file) {
				frappe.msgprint(__("Please attach a PDF file."));
				return;
			}
			if (!values.pdf_file.toLowerCase().endsWith(".pdf")) {
				frappe.msgprint(__("Please upload a valid .pdf file."));
				return;
			}

			dialog.hide();
			frappe.call({
				method: "prompt_packways.api.purchase_invoice.parse_and_validate_pdf",
				args: {
					file_url: values.pdf_file,
					supplier: frm.doc.supplier || null,
				},
				freeze: true,
				freeze_message: __("Parsing PDF and verifying items against Item Master..."),
				callback: async (r) => {
					if (!r.message) return;
					await populate_purchase_invoice_from_pdf(frm, r.message);
				},
			});
		},
	});
	dialog.show();
}

async function populate_purchase_invoice_from_pdf(frm, data) {
	if (data.supplier && !frm.doc.supplier) {
		await frm.set_value("supplier", data.supplier);
	}
	if (data.bill_no) {
		await frm.set_value("bill_no", data.bill_no);
	}
	if (data.bill_date) {
		await frm.set_value("bill_date", data.bill_date);
	}

	// Automatically tick Update Stock since Purchase Receipt is usually not created
	await frm.set_value("update_stock", 1);

	frm.clear_table("items");

	for (const item of data.items || []) {
		const row = frm.add_child("items");
		await frappe.model.set_value(row.doctype, row.name, "item_code", item.item_code);
		await frappe.model.set_value(row.doctype, row.name, "uom", item.uom);
		await frappe.model.set_value(row.doctype, row.name, "qty", item.qty);
		await frappe.model.set_value(row.doctype, row.name, "rate", item.rate);
	}

	frm.refresh_field("items");

	frappe.show_alert({
		message: __("Fetched and verified {0} items from PDF. Update Stock enabled.", [
			(data.items || []).length,
		]),
		indicator: "green",
	});
}
