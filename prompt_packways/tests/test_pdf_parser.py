import unittest
from unittest.mock import MagicMock

from prompt_packways.api.pdf_parser import (
    PDFParseError,
    _parse_date,
    _split_signode_description,
    detect_supplier,
    parse_godrej_pdf,
    parse_signode_pdf,
)


class TestPDFParser(unittest.TestCase):
    def test_detect_supplier(self):
        self.assertEqual(detect_supplier("TAX INVOICE\n06AAHCS8120M1Z3\nSignode India Limited"), "signode")
        self.assertEqual(detect_supplier("Godrej & Boyce Mfg Co. Ltd.\n27AAACG1395D1ZU"), "godrej")
        with self.assertRaises(PDFParseError):
            detect_supplier("Random Unknown Supplier Pvt Ltd")

    def test_parse_date(self):
        self.assertEqual(_parse_date("31 OCT 2026"), "2026-10-31")
        self.assertEqual(_parse_date("09-10-2026"), "2026-10-09")
        self.assertIsNone(_parse_date("invalid"))

    def test_split_signode_description(self):
        raw = "STRETCH FILM 20 INCH W 29 MICRON IMP (EX-\nKG)-BTC0000302\n0"
        code, desc, full = _split_signode_description(raw)
        self.assertEqual(code, "BTC0000302")
        self.assertEqual(desc, "STRETCH FILM 20 INCH W 29 MICRON IMP (EX-KG)")
        self.assertEqual(full, "STRETCH FILM 20 INCH W 29 MICRON IMP (EX-KG)-BTC0000302")

        code2, desc2, _ = _split_signode_description("Contrax 5572-FNSSIL0352")
        self.assertEqual(code2, "FNSSIL0352")
        self.assertEqual(desc2, "Contrax 5572")

    def test_parse_signode_pdf(self):
        page = MagicMock()
        page.extract_text.return_value = (
            "TAX INVOICE\nSignode India Limited\nInvoice No.\nFAR26100931\nInvoice Date\n31 OCT 2026\n06AAHCS8120M1Z3"
        )
        page.extract_tables.return_value = [
            [
                [
                    "Sl.\nNo.",
                    "Description",
                    "ID Marks &\nNo. of Packages",
                    "HSN\nClassification",
                    "UOM",
                    "Quantity",
                    "Rate",
                    "Total",
                    "Discount",
                    "Taxable\nValue (INR)",
                    "Total Amount (INR)",
                ],
                [
                    "1",
                    "STRETCH FILM 20 INCH W 29 MICRON IMP (EX-\nKG)-BTC0000302\n0",
                    "19 Boxs",
                    "39201012",
                    "KG",
                    "262.200",
                    "190.0000",
                    "49818.00",
                    "",
                    "49818.00",
                    "58785.20",
                ],
                [
                    "3",
                    "34 HOC RED-FSTDJ00060",
                    "25000 Pieces",
                    "83099090",
                    "NUM",
                    "25000.000",
                    "2.4000",
                    "60000.00",
                    "",
                    "60000.00",
                    "70800.00",
                ],
            ]
        ]

        pdf = MagicMock()
        pdf.pages = [page]

        result = parse_signode_pdf(pdf)
        self.assertEqual(result["bill_no"], "FAR26100931")
        self.assertEqual(result["bill_date"], "2026-10-31")
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["items"][0]["raw_code"], "BTC0000302")
        self.assertEqual(result["items"][0]["uom"], "KG")
        self.assertAlmostEqual(result["items"][0]["qty"], 262.2)
        self.assertAlmostEqual(result["items"][0]["rate"], 190.0)
        self.assertEqual(result["items"][1]["raw_code"], "FSTDJ00060")
        self.assertEqual(result["items"][1]["uom"], "NUM")

    def test_parse_godrej_pdf_multipage_and_discount(self):
        page1 = MagicMock()
        page1.extract_text.return_value = (
            "TAX INVOICE\nGodrej & Boyce Mfg Co. Ltd.\nSales Invoice No : 10003JP11245691\nDate : 09-10-2026"
        )
        page1.extract_tables.return_value = [
            [
                [
                    "Sr No.",
                    "Item Code / Alternate Code\nItem Description",
                    "Sales Order\nNo / Pos / Seq",
                    "HSN Code",
                    "Quantity\nUOM",
                    "No of Pkg",
                    "Total Weight\nUOM",
                    "Basic per\nItem (₹)",
                    "Discount Rate\nAmt (₹)",
                    "Taxable Value (₹)",
                    "IGST Rate\nAmt (₹)",
                    "Total Amt (₹)",
                ],
                [
                    "2",
                    "24101600PA17688\nTrdPA NL EmergencyStopS/W",
                    "KOA018277/10/0",
                    "85365090",
                    "2.0000\nECH",
                    "2",
                    "0.10\nKG",
                    "1812.0000",
                    "5.00%\n181.2000",
                    "3442.8000",
                    "18.00%\n619.70",
                    "4062.5000",
                ],
                [
                    "6",
                    "26101504PA01761/MH36313293\nEngPA 497TC 252720147004 WATER",
                    "KOA018328/40/0",
                    "87089900",
                    "1.0000\nECH",
                    "1",
                    "1.50\nKG",
                    "992.0000",
                    "0.00%\n0.0000",
                    "992.0000",
                    "18.00%\n178.56",
                    "1170.5600",
                ],
            ]
        ]

        page2 = MagicMock()
        page2.extract_text.return_value = "TAX INVOICE\nGodrej & Boyce Mfg Co. Ltd."
        page2.extract_tables.return_value = []  # e.g. signature page

        pdf = MagicMock()
        pdf.pages = [page1, page2]

        result = parse_godrej_pdf(pdf)
        self.assertEqual(result["bill_no"], "10003JP11245691")
        self.assertEqual(result["bill_date"], "2026-10-09")
        self.assertEqual(len(result["items"]), 2)

        item2 = result["items"][0]
        self.assertEqual(item2["raw_code"], "24101600PA17688")
        self.assertEqual(item2["description"], "TrdPA NL EmergencyStopS/W")
        self.assertEqual(item2["uom"], "ECH")
        self.assertAlmostEqual(item2["qty"], 2.0)
        self.assertAlmostEqual(item2["rate"], 1721.4)  # 3442.80 / 2

        item6 = result["items"][1]
        self.assertEqual(item6["alternate_codes"], ["26101504PA01761", "MH36313293"])

    def test_parse_godrej_split_rows(self):
        """Ensure continuation rows (empty Sr No) merge description and UOM into the item."""
        page = MagicMock()
        page.extract_text.return_value = (
            "TAX INVOICE\nGodrej & Boyce Mfg Co. Ltd.\nSales Invoice No : 10003JP11245691\nDate : 09-10-2026"
        )
        page.extract_tables.return_value = [
            [
                [
                    "Sr No.",
                    "Item Code / Alternate Code\nItem Description",
                    "HSN Code",
                    "Quantity\nUOM",
                    "Basic per\nItem (₹)",
                    "Taxable Value (₹)",
                ],
                [
                    "2",
                    "24101600PA17688",
                    "85365090",
                    "2.0000",
                    "1812.0000",
                    "3442.8000",
                ],
                [
                    "",
                    "TrdPA NL EmergencyStopS/W",
                    "",
                    "ECH",
                    "",
                    "",
                ],
            ]
        ]

        pdf = MagicMock()
        pdf.pages = [page]

        result = parse_godrej_pdf(pdf)
        self.assertEqual(len(result["items"]), 1)
        item = result["items"][0]
        self.assertEqual(item["raw_code"], "24101600PA17688")
        self.assertEqual(item["description"], "TrdPA NL EmergencyStopS/W")
        self.assertEqual(item["uom"], "ECH")
        self.assertAlmostEqual(item["qty"], 2.0)
        self.assertAlmostEqual(item["rate"], 1721.4)


if __name__ == "__main__":
    unittest.main()
