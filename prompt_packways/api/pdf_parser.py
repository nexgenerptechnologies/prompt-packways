import re
from datetime import datetime
from typing import Any

import pdfplumber

SIGNODE_GSTIN = "06AAHCS8120M1Z3"
GODREJ_GSTIN = "27AAACG1395D1ZU"


class PDFParseError(Exception):
    """Raised when a supplier PDF cannot be identified or parsed."""


def _clean_cell(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _parse_float(value: str) -> float:
    cleaned = re.sub(r"[^\d.\-]", "", (value or "").strip())
    if not cleaned:
        return 0.0
    return float(cleaned)


def _parse_date(date_str: str) -> str | None:
    """Parse common Indian invoice date formats into YYYY-MM-DD."""
    if not date_str:
        return None
    text = re.sub(r"\s+", " ", date_str.strip())
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%d %b %Y", "%d %B %Y", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def detect_supplier(full_text: str) -> str:
    """Identify which supported supplier issued the PDF."""
    upper = full_text.upper()
    if SIGNODE_GSTIN in upper or "SIGNODE INDIA LIMITED" in upper:
        return "signode"
    if GODREJ_GSTIN in upper or "GODREJ & BOYCE MFG" in upper:
        return "godrej"
    raise PDFParseError(
        "Unsupported supplier PDF. Currently only Signode India Limited and Godrej & Boyce Mfg Co. Ltd. layouts are supported."
    )


def _split_signode_description(raw_desc: str) -> tuple[str, str, str]:
    """
    Signode descriptions look like:
      'STRETCH FILM 20 INCH W 29 MICRON IMP (EX-\\nKG)-BTC0000302\\n0'
    Returns (item_code, description, full_text).
    """
    lines = [line.strip() for line in raw_desc.splitlines() if line.strip()]
    # Drop stray trailing '0' line seen on some Signode rows
    if len(lines) > 1 and lines[-1] == "0":
        lines.pop()

    # Join wrapped lines: if previous line ended with '-', join without space; else join with space
    joined = ""
    for line in lines:
        if not joined:
            joined = line
        elif joined.endswith("-"):
            joined += line
        else:
            joined += " " + line

    joined = re.sub(r"\s+", " ", joined).strip()

    # Extract trailing '-CODE' when CODE is alphanumeric >= 5 chars
    match = re.match(r"^(.*?)-([A-Z0-9]{5,})$", joined)
    if match:
        desc_part = match.group(1).strip()
        code_part = match.group(2).strip()
        return code_part, desc_part, joined

    return "", joined, joined


def _split_signode_multiline_descriptions(raw_desc: str, expected_count: int) -> list[tuple[str, str, str]]:
    """
    Split a multi-item Signode description cell (where multiple items and wrapped
    lines are separated by newlines) into a list of (item_code, description, full_text).
    """
    lines = [line.strip() for line in raw_desc.splitlines() if line.strip() and line.strip() != "0"]
    grouped: list[str] = []
    current = ""

    for line in lines:
        if not current:
            current = line
        elif current.endswith("-"):
            current += line
        else:
            current += " " + line

        if re.search(r"-[A-Z0-9]{5,}$", current):
            grouped.append(re.sub(r"\s+", " ", current).strip())
            current = ""

    if current:
        grouped.append(re.sub(r"\s+", " ", current).strip())

    # Fallback if grouping didn't match expected_count
    if len(grouped) != expected_count and len(lines) == expected_count:
        grouped = [re.sub(r"\s+", " ", ln).strip() for ln in lines]

    results: list[tuple[str, str, str]] = []
    for entry in grouped:
        match = re.match(r"^(.*?)-([A-Z0-9]{5,})$", entry)
        if match:
            results.append((match.group(2).strip(), match.group(1).strip(), entry))
        else:
            results.append(("", entry, entry))
    return results


def parse_signode_pdf(pdf: pdfplumber.PDF) -> dict[str, Any]:
    """Parse Signode India Limited Tax Invoice PDF."""
    first_page_text = pdf.pages[0].extract_text() or ""

    inv_no_match = re.search(r"Invoice\s*No\.?\s*[:\-]?\s*([A-Z0-9/\-]+)", first_page_text, re.IGNORECASE)
    inv_date_match = re.search(
        r"Invoice\s*Date\s*[:\-]?\s*(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{2}[-/]\d{2}[-/]\d{4})",
        first_page_text,
        re.IGNORECASE,
    )

    bill_no = inv_no_match.group(1).strip() if inv_no_match else ""
    bill_date = _parse_date(inv_date_match.group(1)) if inv_date_match else None

    items: list[dict[str, Any]] = []
    for page in pdf.pages:
        page_text_upper = (page.extract_text() or "").upper()
        # Signode PDFs often bundle Original, Duplicate, Triplicate, and Extra Copy in one file.
        # Stop once we reach a repeat copy after already extracting the Original items.
        if items and any(
            marker in page_text_upper
            for marker in ("DUPLICATE FOR TRANSPORTER", "TRIPLICATE FOR SUPPLIER", "EXTRA COPY")
        ):
            break

        tables = page.extract_tables() or []
        for table in tables:
            header_idx = None
            col_map: dict[str, int] = {}
            for idx, row in enumerate(table):
                cells = [_clean_cell(c).lower().replace("\n", " ") for c in row]
                if any("description" in c for c in cells) and any("hsn" in c for c in cells):
                    header_idx = idx
                    for col_i, c in enumerate(cells):
                        if ("sl" in c or "si" in c) and "no" in c:
                            col_map["sl_no"] = col_i
                        elif "description" in c:
                            col_map["description"] = col_i
                        elif "hsn" in c:
                            col_map["hsn"] = col_i
                        elif c == "uom" or "uom" in c:
                            col_map["uom"] = col_i
                        elif "quantity" in c or c == "qty":
                            col_map["qty"] = col_i
                        elif "rate" in c and "igst" not in c and "cgst" not in c and "sgst" not in c:
                            col_map["rate"] = col_i
                        elif "taxable" in c:
                            col_map["taxable"] = col_i
                        elif "total amount" in c:
                            col_map["total"] = col_i
                    break

            if header_idx is None:
                continue

            for row in table[header_idx + 1 :]:
                if not row or len(row) <= col_map.get("description", 1):
                    continue
                sl_raw = _clean_cell(row[col_map.get("sl_no", 0)])
                sl_lines = [s.strip() for s in sl_raw.splitlines() if s.strip().isdigit()]
                if not sl_lines:
                    continue

                raw_desc = _clean_cell(row[col_map["description"]])
                if not raw_desc:
                    continue

                if len(sl_lines) == 1:
                    item_code, desc_part, full_desc = _split_signode_description(raw_desc)
                    hsn = _clean_cell(row[col_map["hsn"]]) if "hsn" in col_map else ""
                    uom = _clean_cell(row[col_map["uom"]]).upper() if "uom" in col_map else ""
                    qty = _parse_float(_clean_cell(row[col_map["qty"]])) if "qty" in col_map else 0.0
                    basic_rate = _parse_float(_clean_cell(row[col_map["rate"]])) if "rate" in col_map else 0.0
                    taxable_value = (
                        _parse_float(_clean_cell(row[col_map["taxable"]]))
                        if "taxable" in col_map
                        else qty * basic_rate
                    )
                    effective_rate = round(taxable_value / qty, 4) if qty else basic_rate

                    items.append(
                        {
                            "row_no": int(sl_lines[0]),
                            "raw_code": item_code,
                            "alternate_codes": [item_code] if item_code else [],
                            "description": desc_part,
                            "full_text": full_desc,
                            "hsn_code": hsn,
                            "uom": uom,
                            "qty": qty,
                            "basic_rate": basic_rate,
                            "rate": effective_rate,
                            "taxable_value": taxable_value,
                        }
                    )
                else:
                    # Signode often packs all line items into a single bordered table row
                    # with newline-separated values per column.
                    desc_entries = _split_signode_multiline_descriptions(raw_desc, len(sl_lines))
                    hsn_lines = [x.strip() for x in _clean_cell(row[col_map.get("hsn", -1)]).splitlines() if x.strip()] if "hsn" in col_map else []
                    uom_lines = [x.strip().upper() for x in _clean_cell(row[col_map.get("uom", -1)]).splitlines() if x.strip()] if "uom" in col_map else []
                    qty_lines = [x.strip() for x in _clean_cell(row[col_map.get("qty", -1)]).splitlines() if x.strip()] if "qty" in col_map else []
                    rate_lines = [x.strip() for x in _clean_cell(row[col_map.get("rate", -1)]).splitlines() if x.strip()] if "rate" in col_map else []
                    taxable_lines = [x.strip() for x in _clean_cell(row[col_map.get("taxable", -1)]).splitlines() if x.strip()] if "taxable" in col_map else []

                    for idx, sl_no in enumerate(sl_lines):
                        item_code, desc_part, full_desc = (
                            desc_entries[idx] if idx < len(desc_entries) else ("", "", "")
                        )
                        hsn = hsn_lines[idx] if idx < len(hsn_lines) else ""
                        uom = uom_lines[idx] if idx < len(uom_lines) else ""
                        qty = _parse_float(qty_lines[idx]) if idx < len(qty_lines) else 0.0
                        basic_rate = _parse_float(rate_lines[idx]) if idx < len(rate_lines) else 0.0
                        taxable_value = (
                            _parse_float(taxable_lines[idx])
                            if idx < len(taxable_lines)
                            else qty * basic_rate
                        )
                        effective_rate = round(taxable_value / qty, 4) if qty else basic_rate

                        items.append(
                            {
                                "row_no": int(sl_no),
                                "raw_code": item_code,
                                "alternate_codes": [item_code] if item_code else [],
                                "description": desc_part,
                                "full_text": full_desc,
                                "hsn_code": hsn,
                                "uom": uom,
                                "qty": qty,
                                "basic_rate": basic_rate,
                                "rate": effective_rate,
                                "taxable_value": taxable_value,
                            }
                        )

    if not items:
        raise PDFParseError("No line items could be extracted from the Signode invoice PDF.")

    return {
        "supplier_key": "signode",
        "supplier_name": "Signode India Limited",
        "supplier_gstin": SIGNODE_GSTIN,
        "bill_no": bill_no,
        "bill_date": bill_date,
        "items": items,
    }


def parse_godrej_pdf(pdf: pdfplumber.PDF) -> dict[str, Any]:
    """Parse Godrej & Boyce Mfg Co. Ltd. Tax Invoice PDF (single or multi-page)."""
    full_text = "\n".join(page.extract_text() or "" for page in pdf.pages)

    inv_no_match = re.search(r"Sales\s*Invoice\s*No\s*[:\-]?\s*([A-Z0-9/\-]+)", full_text, re.IGNORECASE)
    inv_date_match = re.search(r"Date\s*[:\-]?\s*(\d{2}[-/]\d{2}[-/]\d{4})", full_text, re.IGNORECASE)

    bill_no = inv_no_match.group(1).strip() if inv_no_match else ""
    bill_date = _parse_date(inv_date_match.group(1)) if inv_date_match else None

    items: list[dict[str, Any]] = []
    for page in pdf.pages:
        tables = page.extract_tables() or []
        for table in tables:
            header_idx = None
            col_map: dict[str, int] = {}
            for idx, row in enumerate(table):
                cells = [_clean_cell(c).lower().replace("\n", " ") for c in row]
                if any("sr" in c and "no" in c for c in cells) and any("item code" in c for c in cells):
                    header_idx = idx
                    for col_i, c in enumerate(cells):
                        if "sr" in c and "no" in c:
                            col_map["sr_no"] = col_i
                        elif "item code" in c or "item description" in c:
                            col_map["item"] = col_i
                        elif "hsn" in c:
                            col_map["hsn"] = col_i
                        elif "quantity" in c:
                            col_map["qty_uom"] = col_i
                        elif "basic per" in c:
                            col_map["basic_rate"] = col_i
                        elif "taxable" in c:
                            col_map["taxable"] = col_i
                        elif "total amt" in c:
                            col_map["total"] = col_i
                    break

            if header_idx is None:
                continue

            for row in table[header_idx + 1 :]:
                if not row:
                    continue
                sr_raw = _clean_cell(row[col_map.get("sr_no", 0)])

                if sr_raw.isdigit():
                    item_cell = _clean_cell(row[col_map["item"]])
                    item_lines = [line.strip() for line in item_cell.splitlines() if line.strip()]
                    if not item_lines:
                        continue

                    code_line = item_lines[0]
                    desc_line = " ".join(item_lines[1:]).strip() if len(item_lines) > 1 else ""
                    alternate_codes = [c.strip() for c in code_line.split("/") if c.strip()]
                    primary_code = alternate_codes[0] if alternate_codes else code_line
                    full_item_text = f"{code_line} {desc_line}".strip()

                    hsn = _clean_cell(row[col_map["hsn"]]) if "hsn" in col_map else ""

                    qty_uom_cell = _clean_cell(row[col_map["qty_uom"]]) if "qty_uom" in col_map else ""
                    qty_lines = [line.strip() for line in qty_uom_cell.splitlines() if line.strip()]
                    qty = _parse_float(qty_lines[0]) if qty_lines else 0.0
                    uom = qty_lines[1].upper() if len(qty_lines) > 1 else ""

                    basic_rate = (
                        _parse_float(_clean_cell(row[col_map["basic_rate"]])) if "basic_rate" in col_map else 0.0
                    )
                    taxable_value = (
                        _parse_float(_clean_cell(row[col_map["taxable"]]))
                        if "taxable" in col_map
                        else qty * basic_rate
                    )
                    effective_rate = round(taxable_value / qty, 4) if qty else basic_rate

                    items.append(
                        {
                            "row_no": int(sr_raw),
                            "raw_code": primary_code,
                            "alternate_codes": alternate_codes,
                            "description": desc_line,
                            "full_text": full_item_text,
                            "hsn_code": hsn,
                            "uom": uom,
                            "qty": qty,
                            "basic_rate": basic_rate,
                            "rate": effective_rate,
                            "taxable_value": taxable_value,
                        }
                    )
                elif not sr_raw and items:
                    # Godrej PDFs often have a horizontal divider inside each line item,
                    # causing pdfplumber to emit a continuation row (empty Sr No) with
                    # Item Description in the Item column and UOM in the Quantity/UOM column.
                    last_item = items[-1]
                    cont_item_cell = _clean_cell(row[col_map["item"]]) if "item" in col_map else ""
                    if cont_item_cell and not cont_item_cell.lower().startswith("total"):
                        cont_desc = " ".join(line.strip() for line in cont_item_cell.splitlines() if line.strip())
                        if cont_desc:
                            if last_item["description"]:
                                last_item["description"] = f"{last_item['description']} {cont_desc}".strip()
                            else:
                                last_item["description"] = cont_desc
                            last_item["full_text"] = f"{last_item['full_text']} {cont_desc}".strip()

                    cont_qty_uom = _clean_cell(row[col_map["qty_uom"]]) if "qty_uom" in col_map else ""
                    if cont_qty_uom and not last_item["uom"]:
                        uom_candidate = cont_qty_uom.splitlines()[0].strip().upper()
                        if uom_candidate and not re.match(r"^[\d.,]+$", uom_candidate):
                            last_item["uom"] = uom_candidate

    if not items:
        raise PDFParseError("No line items could be extracted from the Godrej invoice PDF.")

    return {
        "supplier_key": "godrej",
        "supplier_name": "Godrej & Boyce Mfg Co. Ltd.",
        "supplier_gstin": GODREJ_GSTIN,
        "bill_no": bill_no,
        "bill_date": bill_date,
        "items": items,
    }


def parse_purchase_invoice_pdf(file_path: str) -> dict[str, Any]:
    """Open a PDF file, detect the supplier layout, and return structured invoice data."""
    with pdfplumber.open(file_path) as pdf:
        if not pdf.pages:
            raise PDFParseError("The uploaded PDF has no pages.")
        first_page_text = pdf.pages[0].extract_text() or ""
        supplier_key = detect_supplier(first_page_text)
        if supplier_key == "signode":
            return parse_signode_pdf(pdf)
        return parse_godrej_pdf(pdf)
