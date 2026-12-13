# Prompt Packways

Custom ERPNext v16 app for **Prompt Packways** to upload supplier Purchase Invoice PDFs, verify all items and UOMs against the ERPNext Item Master, populate the Purchase Invoice Items table, and automatically enable **Update Stock**.

## Supported Supplier Invoice Layouts
- **Signode India Limited** (`GSTIN: 06AAHCS8120M1Z3`)
- **Godrej & Boyce Mfg Co. Ltd.** (`GSTIN: 27AAACG1395D1ZU`)

## Features
- **Upload PDF Invoice** button directly on the Purchase Invoice form.
- Automatic supplier detection (via GSTIN / Supplier Name) and invoice header extraction (`bill_no`, `bill_date`).
- Strict **Item Master** matching against `item_code`, `item_name`, `description`, and `Item Supplier` (`supplier_part_no`).
- **UOM validation** against the Item Master (with automatic alias mapping such as `ECH` → `Nos`/`Each`, `NUM` → `Nos`).
- Clear error reporting if any item or UOM does not match the Item Master.
- Automatically ticks **Update Stock** (`update_stock = 1`).
