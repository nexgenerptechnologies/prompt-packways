frappe.ui.form.on("Purchase Invoice", {
	refresh(frm) {
		if (frm.doc.docstatus === 0) {
			frm.add_custom_button(__("Upload PDF Invoice"), () => {
				open_pdf_upload_dialog(frm);
			});
		}
	},
});

frappe.ui.form.on("Purchase Receipt", {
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
					company: frm.doc.company || null,
					doctype: frm.doc.doctype,
					docname: frm.doc.name,
				},
				freeze: true,
				freeze_message: __("Parsing PDF and verifying items against Item Master..."),
				callback: async (r) => {
					if (!r.message) return;
					const data = r.message;

					await populate_purchase_invoice_from_pdf(frm, data);

					const matchedCount = (data.items || []).length;
					const mismatches = data.mismatches || [];

					if (mismatches.length === 0) {
						frappe.show_alert({
							message: __("Fetched and verified {0} items from PDF. Update Stock enabled.", [
								matchedCount,
							]),
							indicator: "green",
						});
					} else {
						frappe.show_alert({
							message: __("{0} matched item(s) added. {1} item(s) need Item Master creation/fix.", [
								matchedCount,
								mismatches.length,
							]),
							indicator: "orange",
						});
						open_mismatch_dialog(frm, data);
					}
				},
			});
		},
	});
	dialog.show();
}

function append_items_to_invoice(frm, items) {
	const defaultWarehouse = frm.doc.set_warehouse || null;
	for (const item of items || []) {
		const qty = flt(item.qty);
		const rate = flt(item.rate);
		const rowData = {
			item_code: item.item_code,
			item_name: item.item_name,
			description: item.description || item.item_name,
			uom: item.uom,
			stock_uom: item.stock_uom || item.uom,
			conversion_factor: flt(item.conversion_factor || 1),
			qty: qty,
			rate: rate,
			amount: flt(qty * rate),
		};
		if (defaultWarehouse || item.warehouse) {
			rowData.warehouse = defaultWarehouse || item.warehouse;
		}
		if (item.expense_account && frm.doc.doctype === "Purchase Invoice") {
			rowData.expense_account = item.expense_account;
		}
		if (item.gst_hsn_code) {
			rowData.gst_hsn_code = item.gst_hsn_code;
		}
		if (item.supplier_so_no) {
			rowData.custom_supplier_so_no = item.supplier_so_no;
		}
		if (item.serial_no) {
			rowData.custom_supplier_serial_no = item.serial_no;
			if (item.has_serial_no) {
				rowData.serial_no = item.serial_no;
				rowData.use_serial_batch_fields = 1;
			}
		}
		frm.add_child("items", rowData);
	}
	frm.refresh_field("items");
	if (frm.cscript && frm.cscript.calculate_taxes_and_totals) {
		frm.cscript.calculate_taxes_and_totals();
	}
}

async function populate_purchase_invoice_from_pdf(frm, data) {
	if (data.supplier && !frm.doc.supplier) {
		await frm.set_value("supplier", data.supplier);
	}
	if (frm.doc.doctype === "Purchase Invoice") {
		if (data.bill_no) {
			await frm.set_value("bill_no", data.bill_no);
		}
		if (data.bill_date) {
			await frm.set_value("bill_date", data.bill_date);
		}
		// Automatically tick Update Stock since Purchase Receipt is usually not created
		await frm.set_value("update_stock", 1);
	} else if (frm.doc.doctype === "Purchase Receipt") {
		if (data.bill_no) {
			await frm.set_value("supplier_delivery_note", data.bill_no);
			if (frm.fields_dict.custom_supplier_invoice_no) {
				await frm.set_value("custom_supplier_invoice_no", data.bill_no);
			}
		}
		if (data.bill_date && frm.fields_dict.custom_supplier_invoice_date) {
			await frm.set_value("custom_supplier_invoice_date", data.bill_date);
		}
	}

	frm.clear_table("items");
	append_items_to_invoice(frm, data.items || []);
}

function open_mismatch_dialog(frm, data) {
	const mismatches = data.mismatches || [];
	const defaultGroup = data.default_item_group || "All Item Groups";

	const tableRows = mismatches.map((m) => ({
		__checked: 1,
		row_no: m.row_no,
		item_code: m.suggested_item_code || "",
		item_name: m.suggested_item_name || "",
		description: m.pdf_desc || "",
		item_group: defaultGroup,
		uom: m.suggested_uom || "Nos",
		hsn_code: m.hsn_code || "",
		qty: m.qty || 0,
		rate: m.rate || 0,
		pdf_code: m.pdf_code || "",
		supplier_so_no: m.supplier_so_no || "",
		serial_no: m.serial_no || "",
		reason: m.reason || "",
	}));

	const mismatchDialog = new frappe.ui.Dialog({
		title: __("Missing Items ({0}) — Create in Item Master", [mismatches.length]),
		size: "extra-large",
		fields: [
			{
				fieldtype: "HTML",
				fieldname: "info_banner",
				options: `<div class="alert alert-warning mb-3">
					<b>${__("{0} matched item(s) have already been added to the Purchase Invoice.", [
						(data.items || []).length,
					])}</b><br>
					${__(
						"Select the missing items using the checkboxes on the left, edit Item Code / Name / Group / UOM if needed, and click <b>Create Selected Items & Add to Invoice</b>."
					)}
				</div>`,
			},
			{
				label: __("Default Item Group (for new items)"),
				fieldname: "default_item_group",
				fieldtype: "Link",
				options: "Item Group",
				default: defaultGroup,
				onchange() {
					const val = mismatchDialog.get_value("default_item_group");
					if (!val) return;
					const rows = mismatchDialog.fields_dict.mismatch_items.df.data || [];
					rows.forEach((row) => {
						row.item_group = val;
					});
					mismatchDialog.fields_dict.mismatch_items.grid.refresh();
				},
			},
			{
				label: __("Missing Items"),
				fieldname: "mismatch_items",
				fieldtype: "Table",
				cannot_add_rows: true,
				cannot_delete_rows: true,
				in_place_edit: true,
				data: tableRows,
				fields: [
					{
						label: __("#"),
						fieldname: "row_no",
						fieldtype: "Int",
						read_only: 1,
						in_list_view: 1,
						columns: 1,
					},
					{
						label: __("Item Code"),
						fieldname: "item_code",
						fieldtype: "Data",
						in_list_view: 1,
						columns: 2,
					},
					{
						label: __("Item Name"),
						fieldname: "item_name",
						fieldtype: "Data",
						in_list_view: 1,
						columns: 3,
					},
					{
						label: __("Item Group"),
						fieldname: "item_group",
						fieldtype: "Link",
						options: "Item Group",
						in_list_view: 1,
						columns: 2,
					},
					{
						label: __("UOM"),
						fieldname: "uom",
						fieldtype: "Link",
						options: "UOM",
						in_list_view: 1,
						columns: 1,
					},
					{
						label: __("HSN"),
						fieldname: "hsn_code",
						fieldtype: "Data",
						in_list_view: 1,
						columns: 1,
					},
					{
						fieldname: "description",
						fieldtype: "Small Text",
						hidden: 1,
					},
					{
						fieldname: "qty",
						fieldtype: "Float",
						hidden: 1,
					},
					{
						fieldname: "rate",
						fieldtype: "Currency",
						hidden: 1,
					},
					{
						fieldname: "pdf_code",
						fieldtype: "Data",
						hidden: 1,
					},
					{
						fieldname: "supplier_so_no",
						fieldtype: "Data",
						hidden: 1,
					},
					{
						fieldname: "serial_no",
						fieldtype: "Small Text",
						hidden: 1,
					},
				],
			},
		],
		primary_action_label: __("Create Selected Items & Add to Invoice"),
		primary_action() {
			const selected = mismatchDialog.fields_dict.mismatch_items.grid.get_selected_children() || [];

			if (!selected.length) {
				frappe.msgprint(__("Please select at least one item using the checkboxes on the left, or click 'Keep Matched Items Only'."));
				return;
			}

			frappe.call({
				method: "prompt_packways.api.purchase_invoice.create_items_from_pdf",
				args: {
					items: selected,
					supplier: frm.doc.supplier || data.supplier || null,
					company: frm.doc.company || null,
				},
				freeze: true,
				freeze_message: __("Creating {0} Item(s) in Item Master...", [selected.length]),
				callback: (r) => {
					if (!r.message) return;
					append_items_to_invoice(frm, r.message);
					mismatchDialog.hide();
					frappe.show_alert({
						message: __("Created {0} new Item(s) and added them to Purchase Invoice.", [
							r.message.length,
						]),
						indicator: "green",
					});
				},
			});
		},
		secondary_action_label: __("Keep Matched Items Only"),
		secondary_action() {
			mismatchDialog.hide();
		},
	});

	mismatchDialog.show();
}
