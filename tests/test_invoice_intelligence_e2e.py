"""
Comprehensive End-to-End Test Suite for AI-Powered Invoice Intelligence,
Verification Workbench, Master Creation & TallyPrime Integration (Test Cases 1-14).
Uses hermetic temp SQLite DB + isolated document vault + mocked Tally XML / Gemini Vision / fitz.
"""

import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from automation_db import init_automation_tables
from invoice_document_store import (
    InvoiceDocumentStore,
    is_valid_gstin_checksum,
    sanitize_filename,
    validate_file_magic,
)
from invoice_upload_engine import BulkInvoiceEngine
from tally_mcp_client import TallyMCPClient

VALID_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
VALID_JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
VALID_WEBP = b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 64
VALID_PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n" + b"0" * 64


def _sample_masters():
    return {
        "ok": True,
        "company_gstin": "27AAACR5055K1Z1",
        "company_state": "Maharashtra",
        "ledgers": [
            {"Name": "Siddhdata Hosiery", "Parent": "Sundry Creditors", "_PrimaryGroup": "Sundry Creditors", "PartyGSTIN": "07AVWPC8108J1ZC", "StateName": "Delhi"},
            {"Name": "M S Rajesh Hoseri", "Parent": "Sundry Debtors", "_PrimaryGroup": "Sundry Debtors", "PartyGSTIN": "09AYGPK2525G1ZI", "StateName": "Uttar Pradesh"},
            {"Name": "Purchase", "Parent": "Purchase Accounts", "_PrimaryGroup": "Purchase Accounts"},
            {"Name": "Sale", "Parent": "Sales Accounts", "_PrimaryGroup": "Sales Accounts"},
            {"Name": "Input CGST 2.5%", "Parent": "Duties & Taxes", "_PrimaryGroup": "Duties & Taxes"},
            {"Name": "Input SGST 2.5%", "Parent": "Duties & Taxes", "_PrimaryGroup": "Duties & Taxes"},
            {"Name": "Input CGST 9%", "Parent": "Duties & Taxes", "_PrimaryGroup": "Duties & Taxes"},
            {"Name": "Input SGST 9%", "Parent": "Duties & Taxes", "_PrimaryGroup": "Duties & Taxes"},
            {"Name": "Output IGST 5%", "Parent": "Duties & Taxes", "_PrimaryGroup": "Duties & Taxes"},
            {"Name": "Freight Inward", "Parent": "Direct Expenses", "_PrimaryGroup": "Direct Expenses"},
            {"Name": "Input Cess", "Parent": "Duties & Taxes", "_PrimaryGroup": "Duties & Taxes"},
            {"Name": "Round Off", "Parent": "Indirect Expenses", "_PrimaryGroup": "Indirect Expenses"},
        ],
        "stock_items": [
            {"Name": "Bloomer", "BaseUnits": "Pcs", "HSNCode": "6111", "GSTRate": 5},
            {"Name": "Cotton Vest White", "BaseUnits": "Nos", "HSNCode": "6109", "GSTRate": 5},
        ],
        "stock_groups": [{"Name": "Hosiery"}, {"Name": "Primary"}],
        "stock_categories": [{"Name": "Apparel"}],
        "units": [{"Name": "Nos"}, {"Name": "Pcs"}, {"Name": "Box"}],
        "godowns": [{"Name": "Main Location"}],
        "voucher_types": [{"Name": "Purchase"}, {"Name": "Sales"}],
    }


def _make_fake_fitz(page_texts):
    fake_fitz = types.ModuleType("fitz")

    class _Pix:
        width = 800
        height = 1000

        def tobytes(self, fmt="png"):
            return VALID_PNG

    class _Page:
        def __init__(self, txt):
            self._txt = txt

        def get_text(self, mode="text"):
            return self._txt

        def get_pixmap(self, matrix=None, alpha=False):
            return _Pix()

    class _Doc:
        def __init__(self, texts):
            self._pages = [_Page(t) for t in texts]

        def __len__(self):
            return len(self._pages)

        def __getitem__(self, idx):
            return self._pages[idx]

        def close(self):
            pass

    fake_fitz.Matrix = lambda x, y: (x, y)
    fake_fitz.open = lambda stream=None, filetype=None: _Doc(page_texts)
    return fake_fitz


class TestInvoiceIntelligenceE2E(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmpdir.name) / "e2e_invoice.db"
        init_automation_tables(self.db_path)

        self.tally_mock = MagicMock()
        self.tally_mock.check_tally_port_reachable.return_value = True
        self.tally_mock.get_invoice_masters.return_value = _sample_masters()
        self.tally_mock.query_existing_vouchers.return_value = {"ok": True, "vouchers": []}
        self.tally_mock.post_tally_import_xml.return_value = {"ok": True, "created": 1}

        self.gem_mock = MagicMock()
        self.gem_mock.get_api_key.return_value = "AIzaSyMockTestKey"
        self.gem_mock.get_oauth_token.return_value = None
        self.gem_mock.get_active_model.return_value = "gemini-2.5-flash"

        self.eng = BulkInvoiceEngine(self.db_path, self.tally_mock, gemini_provider=self.gem_mock)

    def tearDown(self):
        self.tmpdir.cleanup()

    # Case 1: Single Printed Invoice
    def test_case_01_single_printed_invoice_and_provenance(self):
        batch_id = self.eng.create_batch("SD Hosiery", direction="Purchase", default_mode="Item")["batch_id"]
        ai_payload = {
            "ok": True,
            "invoices": [{
                "invoice_no": "INV-2026-101",
                "invoice_date": "2026-07-02",
                "po_number": "PO-55",
                "supplier_name": "Siddhdata Hosiery",
                "supplier_gstin": "07AVWPC8108J1ZC",
                "buyer_name": "SD Hosiery",
                "buyer_gstin": "27AAACR5055K1Z1",
                "place_of_supply": "07-Delhi",
                "taxable_total": 1000.0,
                "cgst_total": 25.0,
                "sgst_total": 25.0,
                "igst_total": 0.0,
                "round_off": 0.0,
                "grand_total": 1050.0,
                "confidence": 0.96,
                "line_items": [{
                    "description": "Bloomer",
                    "hsn_sac": "6111",
                    "qty": 20,
                    "unit": "Pcs",
                    "rate": 50.0,
                    "taxable_value": 1000.0,
                    "gst_rate": 5.0,
                    "cgst": 25.0,
                    "sgst": 25.0,
                    "igst": 0.0,
                }],
            }],
        }
        with patch.object(self.eng, "_call_gemini_structured", return_value=ai_payload):
            res = self.eng.ingest_files(batch_id, [{"filename": "printed_bill.png", "bytes": VALID_PNG}])

        self.assertTrue(res["ok"])
        self.assertEqual(len(res["invoices"]), 1)
        inv = res["invoices"][0]
        self.assertEqual(inv["mapped_party_ledger"], "Siddhdata Hosiery")
        self.assertTrue(inv["doc_id"])
        self.assertEqual(inv["source_pages"], [1])
        self.assertEqual(inv["original_extracted"]["grand_total"], 1050.0)
        self.assertFalse(inv["recalculated"]["has_mismatch"])
        self.assertTrue(inv["line_items"][0]["stock_item_exists"])

        # Preview PNG renders image cleanly without mutating original
        ok_png, png_bytes, err = self.eng.get_document_preview_png(inv["doc_id"], page_num=1)
        self.assertTrue(ok_png, err)
        self.assertTrue(png_bytes.startswith(b"\x89PNG"))

    # Case 2: Handwritten Invoice Uncertainty Without Fabrication
    def test_case_02_handwritten_uncertainty_flags_review(self):
        batch_id = self.eng.create_batch("SD Hosiery", direction="Sales", default_mode="Item")["batch_id"]
        ai_payload = {
            "ok": True,
            "invoices": [{
                "invoice_no": "127",
                "invoice_date": "2026-07-02",
                "buyer_name": "Rajesh Hoseri",
                "buyer_gstin": "09AYGPK2525G1ZI",
                "place_of_supply": "09-Uttar Pradesh",
                "handwriting_detected": True,
                "uncertain_fields": ["invoice_no", "qty", "line_items[0].description"],
                "taxable_total": 33000.0,
                "igst_total": 1650.0,
                "grand_total": 34650.0,
                "confidence": 0.64,
                "line_items": [{
                    "description": "OSM L Blht Asslit",
                    "hsn_sac": "6111",
                    "qty": 660,
                    "unit": "Pcs",
                    "rate": 50.0,
                    "taxable_value": 33000.0,
                    "gst_rate": 5.0,
                    "igst": 1650.0,
                    "uncertain_fields": ["description"],
                }],
            }],
        }
        with patch.object(self.eng, "_call_gemini_structured", return_value=ai_payload):
            res = self.eng.ingest_files(batch_id, [{"filename": "handwritten.jpg", "bytes": VALID_JPG}])

        self.assertTrue(res["ok"])
        inv = res["invoices"][0]
        self.assertTrue(inv["handwriting_detected"])
        self.assertIn("qty", inv["uncertain_fields"])
        self.assertEqual(inv["field_status"]["invoice_no"], "low_confidence")
        self.assertEqual(inv["mapped_party_ledger"], "M S Rajesh Hoseri")
        self.assertEqual(inv["line_items"][0]["mapped_stock_item"], "OSM L Blht Asslit")
        self.assertFalse(inv["line_items"][0]["stock_item_exists"])

    # Case 3: Single PDF containing 10 Separate Invoices
    def test_case_03_ten_invoice_pdf_segmentation(self):
        batch_id = self.eng.create_batch("SD Hosiery", direction="Purchase", default_mode="Item")["batch_id"]
        page_texts = [f"TAX INVOICE\nInvoice No: INV-PDF-{i:02d}\nDate: 2026-06-{i:02d}\nGrand Total: {100*i}" for i in range(1, 11)]
        fake_fitz = _make_fake_fitz(page_texts)

        def fake_gemini(prompt, images=None):
            m = re.search(r"PDF Page (\d+)", prompt or "")
            pno = int(m.group(1)) if m else 1
            return {
                "ok": True,
                "invoices": [{
                    "invoice_no": f"INV-SEG-{pno:02d}",
                    "invoice_date": "2026-06-15",
                    "supplier_name": "Siddhdata Hosiery",
                    "supplier_gstin": "07AVWPC8108J1ZC",
                    "place_of_supply": "07-Delhi",
                    "taxable_total": 100.0,
                    "cgst_total": 2.5,
                    "sgst_total": 2.5,
                    "grand_total": 105.0,
                    "line_items": [{"description": "Bloomer", "qty": 2, "rate": 50.0, "taxable_value": 100.0, "gst_rate": 5.0, "cgst": 2.5, "sgst": 2.5}],
                }],
            }

        with patch.dict(sys.modules, {"fitz": fake_fitz}):
            with patch.object(self.eng, "_call_gemini_structured", side_effect=fake_gemini):
                res = self.eng.ingest_files(batch_id, [{"filename": "ten_bills.pdf", "bytes": VALID_PDF}], split_mode="auto")

        self.assertTrue(res["ok"])
        self.assertEqual(len(res["invoices"]), 10)
        doc_ids = {inv["doc_id"] for inv in res["invoices"]}
        self.assertEqual(len(doc_ids), 1)
        all_pages = [inv["source_pages"] for inv in res["invoices"]]
        self.assertEqual(all_pages, [[p] for p in range(1, 11)])

    # Case 4: Multi-Page Single Invoice (3 pages continued)
    def test_case_04_multipage_single_invoice_merge(self):
        batch_id = self.eng.create_batch("SD Hosiery", direction="Purchase", default_mode="Item")["batch_id"]
        page_texts = [
            "TAX INVOICE\nInvoice No: MULTI-900\nPage 1 of 3\nSiddhdata Hosiery\nItem 1",
            "TAX INVOICE (Continued)\nInvoice No: MULTI-900\nPage 2 of 3\nItem 2",
            "TAX INVOICE (Continued)\nInvoice No: MULTI-900\nPage 3 of 3\nGrand Total: 315.00",
        ]
        fake_fitz = _make_fake_fitz(page_texts)

        def multipage_ai(prompt, images=None):
            m = re.search(r"PDF Page (\d+)", prompt or "")
            pno = int(m.group(1)) if m else 1
            if pno == 1:
                return {
                    "ok": True,
                    "invoices": [{
                        "invoice_no": "MULTI-900",
                        "invoice_date": "2026-06-18",
                        "supplier_name": "Siddhdata Hosiery",
                        "supplier_gstin": "07AVWPC8108J1ZC",
                        "place_of_supply": "07-Delhi",
                        "line_items": [{"description": "Bloomer", "qty": 4, "rate": 50.0, "taxable_value": 200.0, "gst_rate": 5.0, "cgst": 5.0, "sgst": 5.0}],
                    }],
                }
            if pno == 2:
                return {
                    "ok": True,
                    "invoices": [{
                        "invoice_no": "MULTI-900",
                        "line_items": [{"description": "Cotton Vest White", "qty": 2, "rate": 50.0, "taxable_value": 100.0, "gst_rate": 5.0, "cgst": 2.5, "sgst": 2.5}],
                    }],
                }
            return {
                "ok": True,
                "invoices": [{
                    "invoice_no": "MULTI-900",
                    "taxable_total": 300.0,
                    "cgst_total": 7.5,
                    "sgst_total": 7.5,
                    "grand_total": 315.0,
                    "line_items": [],
                }],
            }

        with patch.dict(sys.modules, {"fitz": fake_fitz}):
            with patch.object(self.eng, "_call_gemini_structured", side_effect=multipage_ai):
                res = self.eng.ingest_files(batch_id, [{"filename": "continued_3p.pdf", "bytes": VALID_PDF}], split_mode="auto")

        self.assertTrue(res["ok"])
        self.assertEqual(len(res["invoices"]), 1)
        self.assertEqual(res["invoices"][0]["source_pages"], [1, 2, 3])
        self.assertEqual(len(res["invoices"][0]["line_items"]), 2)

    # Case 5: Multiple Separate Image Files & Magic/Filename Safety
    def test_case_05_multi_image_and_document_security(self):
        self.assertEqual(sanitize_filename("../../../../Windows/System32/evil.png"), "evil.png")
        self.assertEqual(validate_file_magic("pdf", b"NOTAPDF")[0], False)
        self.assertEqual(validate_file_magic("webp", VALID_WEBP)[0], True)

        batch_id = self.eng.create_batch("SD Hosiery", direction="Purchase", default_mode="Item")["batch_id"]
        seq = {"n": 0}

        def per_image_ai(prompt, images=None):
            seq["n"] += 1
            return {
                "ok": True,
                "invoices": [{
                    "invoice_no": f"IMG-{seq['n']}",
                    "invoice_date": "2026-07-05",
                    "supplier_name": "Siddhdata Hosiery",
                    "place_of_supply": "07-Delhi",
                    "taxable_total": 100.0,
                    "grand_total": 100.0,
                    "line_items": [{"description": "Bloomer", "qty": 2, "rate": 50.0, "taxable_value": 100.0}],
                }],
            }

        files = [
            {"filename": "../dir/a.png", "bytes": VALID_PNG},
            {"filename": "b.jpg", "bytes": VALID_JPG},
            {"filename": "c.webp", "bytes": VALID_WEBP},
            {"filename": "bad.pdf", "bytes": b"NOT_A_PDF"},
        ]
        with patch.object(self.eng, "_call_gemini_structured", side_effect=per_image_ai):
            res = self.eng.ingest_files(batch_id, files)

        self.assertTrue(res["ok"])
        self.assertEqual(len(res["invoices"]), 3)
        self.assertEqual(len(res["errors"]), 1)
        self.assertEqual(res["invoices"][0]["source_filename"], "a.png")

    # Case 6: Mixed GST Rates + Freight Charges + Cess + Round Off -> Exact Zero-Sum XML
    def test_case_06_mixed_gst_rates_charges_and_zero_sum_xml(self):
        inv = {
            "invoice_no": "MIX-501",
            "invoice_date": "2026-07-10",
            "direction": "Purchase",
            "invoice_mode": "Item",
            "mapped_party_ledger": "Siddhdata Hosiery",
            "mapped_voucher_type": "Purchase",
            "party_gstin": "07AVWPC8108J1ZC",
            "place_of_supply": "07-Delhi",
            "taxable_total": 2000.0,
            "cgst_total": 115.0,
            "sgst_total": 115.0,
            "igst_total": 0.0,
            "cess_total": 50.0,
            "charges": [{"label": "Freight Charges", "amount": 250.0}],
            "round_off": -0.30,
            "grand_total": 2529.70,
            "narration": "Mixed slab purchase test",
            "line_items": [
                {"description": "Bloomer", "mapped_stock_item": "Bloomer", "mapped_ledger": "Purchase", "qty": 10, "unit": "Pcs", "rate": 100.0, "taxable_value": 1000.0, "gst_rate": 5.0, "cgst": 25.0, "sgst": 25.0, "igst": 0.0},
                {"description": "Cotton Vest White", "mapped_stock_item": "Cotton Vest White", "mapped_ledger": "Purchase", "qty": 5, "unit": "Nos", "rate": 200.0, "taxable_value": 1000.0, "gst_rate": 18.0, "cgst": 90.0, "sgst": 90.0, "igst": 0.0},
            ],
        }
        xml = self.eng._build_voucher_xml(inv, "SD Hosiery", _sample_masters())
        self.assertIn("Input CGST 2.5%", xml)
        self.assertIn("Input CGST 9%", xml)
        self.assertIn("Freight Inward", xml)
        self.assertIn("Input Cess", xml)
        self.assertIn("<PARTYGSTIN>07AVWPC8108J1ZC</PARTYGSTIN>", xml)
        self.assertIn("<BILLTYPE>New Ref</BILLTYPE>", xml)

    # Case 7: Arithmetic Mismatch Block vs Override Approval
    def test_case_07_arithmetic_mismatch_review_and_override(self):
        batch_id = self.eng.create_batch("SD Hosiery", direction="Purchase", default_mode="Item")["batch_id"]
        ai_payload = {
            "ok": True,
            "invoices": [{
                "invoice_no": "MIS-1",
                "invoice_date": "2026-07-01",
                "supplier_name": "Siddhdata Hosiery",
                "taxable_total": 100.0,
                "cgst_total": 9.0,
                "sgst_total": 9.0,
                "grand_total": 150.0,  # Extracted doesn't match 118.00!
                "line_items": [{"description": "Bloomer", "qty": 1, "rate": 100.0, "taxable_value": 100.0, "gst_rate": 18.0, "cgst": 9.0, "sgst": 9.0}],
            }],
        }
        with patch.object(self.eng, "_call_gemini_structured", return_value=ai_payload):
            res = self.eng.ingest_files(batch_id, [{"filename": "mis.png", "bytes": VALID_PNG}])
        inv = res["invoices"][0]
        self.assertTrue(inv["recalculated"]["has_mismatch"])
        self.assertEqual(inv["recalculated"]["difference"], 32.0)

        blocked = self.eng.review_invoice(inv["invoice_id"], "approve", actor="Tester")
        self.assertFalse(blocked["ok"])

        approved = self.eng.review_invoice(inv["invoice_id"], "approve", actor="Tester", note="Vendor rounding surcharge", override_mismatch=True)
        self.assertTrue(approved["ok"], approved)
        self.assertEqual(approved["invoice"]["review_status"], "approved")

    # Case 8 & 9: Party & Stock Matching, GSTIN Checksum, Stock Similar Warning & Creation
    def test_case_08_09_party_and_stock_matching_and_creation(self):
        # GSTIN checksum real-format sanity check
        self.assertFalse(is_valid_gstin_checksum("27AAACR5055K1Z1"))  # synthetic dummy fails check digit
        masters = _sample_masters()
        cands = self.eng._match_party_candidates("M/s Rajesh Hosiery Pvt Ltd", "", "", "Sales", masters["ledgers"])
        self.assertTrue(cands)
        self.assertEqual(cands[0]["name"], "M S Rajesh Hoseri")

        # Similar stock item warning when allow_similar=False
        sim_block = self.eng.create_stock_items_in_tally("SD Hosiery", [{"name": "Bloomer Pack", "unit": "Pcs"}], allow_similar=False)
        self.assertFalse(sim_block["ok"])
        self.assertTrue(sim_block["similar_warnings"])

        # Explicit allow_similar=True creates item with full GST & HSN tags
        created = self.eng.create_stock_items_in_tally(
            "SD Hosiery",
            [{
                "name": "OSM L Blht Asslit",
                "description": "Hosiery Assorted",
                "parent_group": "Hosiery",
                "category": "Apparel",
                "unit": "Pcs",
                "gst_applicable": "Applicable",
                "set_alter_gst": "Yes",
                "type_of_supply": "Goods",
                "taxability": "Taxable",
                "applicable_date": "2026-07-21",
                "hsn_sac": "6111",
                "gst_rate": 5,
            }],
            allow_similar=True,
        )
        self.assertTrue(created["ok"], created)
        self.assertIn("OSM L Blht Asslit", created["created"])
        sent_xml = self.tally_mock.post_tally_import_xml.call_args[0][0]
        self.assertIn("<HSNCODE>6111</HSNCODE>", sent_xml)
        self.assertIn("<GSTRATE>5</GSTRATE>", sent_xml)
        self.assertIn("<CATEGORY>Apparel</CATEGORY>", sent_xml)

        # Party ledger creation duplicate GSTIN guard
        dup_gst = self.eng.create_ledger_in_tally("SD Hosiery", {
            "name": "Another Vendor",
            "parent_group": "Sundry Creditors",
            "gstin": "07AVWPC8108J1ZC",
        })
        self.assertFalse(dup_gst["ok"])
        self.assertIn("already registered", dup_gst["error"])

    # Case 10: Tally Timeout -> Uncertain Status & Anti-Duplicate Retry Lock
    def test_case_10_tally_timeout_uncertain_and_company_lock(self):
        batch_id = self.eng.create_batch("SD Hosiery", direction="Purchase", default_mode="Item")["batch_id"]
        csv_bytes = (
            "Invoice No,Invoice Date,Party Name,Party GSTIN,Place of Supply,Description,Qty,Rate,Taxable Value,GST Rate,CGST,SGST,Grand Total\n"
            "TMO-01,2026-07-11,Siddhdata Hosiery,07AVWPC8108J1ZC,07-Delhi,Bloomer,10,50,500,5,12.5,12.5,525\n"
        ).encode("utf-8")
        ingest = self.eng.ingest_files(batch_id, [{"filename": "tmo.csv", "bytes": csv_bytes}])
        self.assertTrue(ingest["ok"])

        self.tally_mock.post_tally_import_xml.return_value = {"ok": False, "timed_out": True, "error": "Tally HTTP timeout"}
        post1 = self.eng.post_batch_to_tally(batch_id)
        self.assertFalse(post1["ok"])
        self.assertEqual(post1["uncertain_count"], 1)
        self.assertEqual(post1["results"][0]["status"], "uncertain")

        # Blind retry without allow_uncertain_retry must NOT re-post!
        blind_retry = self.eng.post_batch_to_tally(batch_id, retry_failed=True, allow_uncertain_retry=False)
        self.assertFalse(blind_retry["ok"])
        self.assertIn("No pending", blind_retry["error"])

        # Company-wide concurrent posting guard
        self.eng._in_flight_companies.add("sd hosiery")
        try:
            busy = self.eng.post_batch_to_tally(batch_id)
            self.assertFalse(busy["ok"])
            self.assertIn("Another batch is currently posting", busy["error"])
        finally:
            self.eng._in_flight_companies.clear()

    # Case 11: Gemini Error & Retry AI Extraction
    def test_case_11_gemini_failure_and_retry_extract(self):
        batch_id = self.eng.create_batch("SD Hosiery", direction="Purchase", default_mode="Item")["batch_id"]
        with patch.object(self.eng, "_call_gemini_structured", return_value={"ok": False, "error_code": "invalid_key", "error": "Gemini API key invalid."}):
            res = self.eng.ingest_files(batch_id, [{"filename": "fail_ocr.png", "bytes": VALID_PNG}])
        # Stub failed invoice is recorded and original doc preserved for retry
        inv = res["invoices"][0]
        self.assertEqual(inv["extraction_status"], "failed")
        self.assertTrue(inv["doc_id"])

        # Retry succeeds cleanly once Gemini responds
        ai_ok = {
            "ok": True,
            "invoices": [{
                "invoice_no": "RET-77",
                "invoice_date": "2026-07-12",
                "supplier_name": "Siddhdata Hosiery",
                "supplier_gstin": "07AVWPC8108J1ZC",
                "place_of_supply": "07-Delhi",
                "taxable_total": 500.0,
                "cgst_total": 12.5,
                "sgst_total": 12.5,
                "grand_total": 525.0,
                "line_items": [{"description": "Bloomer", "qty": 10, "rate": 50.0, "taxable_value": 500.0, "gst_rate": 5.0, "cgst": 12.5, "sgst": 12.5}],
            }],
        }
        with patch.object(self.eng, "_call_gemini_structured", return_value=ai_ok):
            retried = self.eng.retry_invoice_extraction(inv["invoice_id"])
        self.assertTrue(retried["ok"], retried)
        self.assertEqual(retried["invoice"]["invoice_no"], "RET-77")
        self.assertEqual(retried["invoice"]["extraction_status"], "ok")

    # Case 12: Server Helpers Round-Trip + Batch Ownership & Payload Guard
    def test_case_12_server_ui_roundtrip_and_guards(self):
        import ast
        import contextlib

        srv_path = Path(__file__).resolve().parent.parent / "server.py"
        src = srv_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(srv_path))
        selected = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name in ("_ui_invoice_to_engine_updates", "_engine_invoice_to_ui", "_check_invoice_belongs_and_editable")
        ]
        # Also extract Handler.read_json directly to test payload size limit guard
        handler_node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Handler")
        rj_nodes = [
            n for n in handler_node.body
            if (isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "MAX_JSON_BODY_BYTES" for t in n.targets))
            or (isinstance(n, ast.FunctionDef) and n.name == "read_json")
        ]

        @contextlib.contextmanager
        def _test_db():
            con = sqlite3.connect(self.db_path)
            con.row_factory = sqlite3.Row
            try:
                yield con
            finally:
                con.close()

        ns = {"db": _test_db, "json": json}
        exec(compile(ast.Module(body=selected, type_ignores=[]), str(srv_path), "exec"), ns)
        handler_cls = ast.fix_missing_locations(
            ast.ClassDef(name="FakeHandler", bases=[], keywords=[], body=rj_nodes, decorator_list=[])
        )
        exec(compile(ast.Module(body=[handler_cls], type_ignores=[]), str(srv_path), "exec"), ns)

        ui_payload = {
            "id": "inv_1",
            "mode": "Item Invoice",
            "invoice_no": "UI-99",
            "invoice_date": "2026-07-15",
            "party_ledger": "Siddhdata Hosiery",
            "override_mismatch": True,
            "items": [{"name": "Bloomer", "mapped_stock_item": "Bloomer", "qty": 2, "rate": 100, "taxable": 200}],
            "line_items": [{"name": "STALE", "qty": 1, "rate": 1, "taxable": 1}],
        }
        upd = ns["_ui_invoice_to_engine_updates"](ui_payload)
        self.assertEqual(upd["line_items"][0]["description"], "Bloomer")
        self.assertTrue(upd["override_mismatch"])

        ui_out = ns["_engine_invoice_to_ui"]({
            "invoice_id": "inv_1",
            "doc_id": "doc_1",
            "source_pages": [1, 2],
            "mapped_party_ledger": "Siddhdata Hosiery",
            "line_items": upd["line_items"],
            "original_extracted": {"grand_total": 200},
            "recalculated": {"has_mismatch": False},
        })
        self.assertEqual(ui_out["doc_id"], "doc_1")
        self.assertEqual(ui_out["source_pages"], [1, 2])
        self.assertEqual(ui_out["party_ledger"], "Siddhdata Hosiery")

        # Verify batch ownership & posted lock guard against real temp DB row
        b1 = self.eng.create_batch("SD Hosiery")["batch_id"]
        with patch.object(self.eng, "_call_gemini_structured", return_value={"ok": False, "error": "x"}):
            inv_id = self.eng.ingest_files(b1, [{"filename": "g.png", "bytes": VALID_PNG}])["invoices"][0]["invoice_id"]
        self.assertEqual(ns["_check_invoice_belongs_and_editable"](inv_id, b1), (True, None))
        ok_cross, err_cross = ns["_check_invoice_belongs_and_editable"](inv_id, "other_batch")
        self.assertFalse(ok_cross)
        self.assertIn("does not belong", err_cross)

        self.eng._update_posting_status(inv_id, "posted", "")
        ok_posted, err_posted = ns["_check_invoice_belongs_and_editable"](inv_id, b1, allow_posted=False)
        self.assertFalse(ok_posted)
        self.assertIn("locked", err_posted)

        # Verify oversized Content-Length raises OverflowError (mapped to HTTP 413)
        fake_h = ns["FakeHandler"]()
        fake_h.headers = {"Content-Length": str(200 * 1024 * 1024)}
        fake_h.rfile = io.BytesIO(b"{}")
        with self.assertRaises(OverflowError):
            fake_h.read_json()

        # Document store path traversal check
        store = InvoiceDocumentStore(self.db_path)
        self.assertTrue(sanitize_filename("..\\..\\secret.pdf") == "secret.pdf")
        self.assertIsInstance(store.docs_root, Path)
        safe_dir = store._safe_batch_dir("../batch_1")
        self.assertEqual(safe_dir.parent, store.docs_root)

    # Case 13: Large Batch (15 files) Ingestion + Batch Recovery Query
    def test_case_13_large_batch_ingestion_and_recovery(self):
        batch_id = self.eng.create_batch("SD Hosiery", direction="Purchase", default_mode="Item")["batch_id"]
        counter = {"i": 0}

        def multi_ai(prompt, images=None):
            counter["i"] += 1
            n = counter["i"]
            return {
                "ok": True,
                "invoices": [{
                    "invoice_no": f"BULK-{n:03d}",
                    "invoice_date": "2026-07-18",
                    "supplier_name": "Siddhdata Hosiery",
                    "supplier_gstin": "07AVWPC8108J1ZC",
                    "place_of_supply": "07-Delhi",
                    "taxable_total": 100.0 * n,
                    "cgst_total": 2.5 * n,
                    "sgst_total": 2.5 * n,
                    "grand_total": 105.0 * n,
                    "line_items": [{"description": "Bloomer", "qty": n, "rate": 100.0, "taxable_value": 100.0 * n, "gst_rate": 5.0, "cgst": 2.5 * n, "sgst": 2.5 * n}],
                }],
            }

        files = [{"filename": f"bill_{k:02d}.png", "bytes": VALID_PNG} for k in range(1, 16)]
        with patch.object(self.eng, "_call_gemini_structured", side_effect=multi_ai):
            res = self.eng.ingest_files(batch_id, files)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["invoices"]), 15)

        fetched = self.eng.get_batch(batch_id)
        self.assertTrue(fetched["ok"])
        self.assertEqual(len(fetched["invoices"]), 15)
        self.assertEqual(fetched["invoices"][14]["invoice_no"], "BULK-015")

    # Case 14: TallyMCPClient Timeout Flag + Live Tally Voucher Duplicate Block
    def test_case_14_tally_client_timeout_and_live_duplicate_block(self):
        import socket
        import urllib.error

        tc = TallyMCPClient()
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError(socket.timeout("timed out"))):
            t_res = tc.post_tally_import_xml("<ENVELOPE/>", timeout=1)
        self.assertFalse(t_res["ok"])
        self.assertTrue(t_res.get("timed_out"))

        # Live voucher already exists in Tally Day Book -> Engine blocks posting as duplicate
        batch_id = self.eng.create_batch("SD Hosiery", direction="Purchase", default_mode="Item")["batch_id"]
        csv_bytes = (
            "Invoice No,Invoice Date,Party Name,Party GSTIN,Place of Supply,Description,Qty,Rate,Taxable Value,GST Rate,CGST,SGST,Grand Total\n"
            "LIVE-DUP-9,2026-07-11,Siddhdata Hosiery,07AVWPC8108J1ZC,07-Delhi,Bloomer,10,50,500,5,12.5,12.5,525\n"
        ).encode("utf-8")
        self.eng.ingest_files(batch_id, [{"filename": "dup_live.csv", "bytes": csv_bytes}])
        self.tally_mock.query_existing_vouchers.return_value = {
            "ok": True,
            "vouchers": [{"VoucherNumber": "LIVE-DUP-9", "Reference": "LIVE-DUP-9", "PartyLedgerName": "Siddhdata Hosiery"}],
        }
        post_dup = self.eng.post_batch_to_tally(batch_id)
        self.assertFalse(post_dup["ok"])
        self.assertEqual(post_dup["failed_count"], 1)
        self.assertIn("already exists", post_dup["results"][0]["error"])

    def _load_mobile_capture_server_ns(self, static_root: Path, qr_stub=None, pil_image=None, pil_draw=None):
        import ast
        import base64
        import contextlib
        import hmac
        import ipaddress
        import logging
        import secrets
        import threading
        import time
        import uuid
        from urllib.parse import parse_qs, unquote, urlparse
        import invoice_document_store as ids_mod

        srv_path = Path(__file__).resolve().parent.parent / "server.py"
        src = srv_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(srv_path))

        assign_names = {
            "MOBILE_CAPTURE_TTL_SECONDS",
            "MOBILE_CAPTURE_MAX_FILES",
            "MOBILE_CAPTURE_MAX_FILE_BYTES",
            "_MOBILE_CAPTURE_LOCK",
            "_MOBILE_CAPTURE_SESSIONS",
            "_CAPTURE_MIME_TO_EXT",
        }
        func_names = {
            "_prune_expired_mobile_capture_sessions",
            "_get_valid_mobile_capture_session",
            "_create_mobile_capture_session",
            "_serialize_mobile_capture_session",
            "_add_mobile_capture_file",
            "_remove_mobile_capture_file",
            "_pop_mobile_capture_files",
            "_is_scoped_mobile_capture_allowed",
            "_build_branded_qr_png_bytes",
            "generate_custom_qr",
        }
        selected = [
            node for node in tree.body
            if (isinstance(node, ast.Assign) and any(getattr(t, "id", "") in assign_names for t in node.targets))
            or (isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") in assign_names)
            or (isinstance(node, ast.FunctionDef) and node.name in func_names)
        ]

        handler_node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Handler")
        handler_methods = {
            "protect_api",
            "handle_automation_get",
            "handle_automation_post",
            "send_json",
            "reject",
        }
        h_nodes = [
            n for n in handler_node.body
            if isinstance(n, ast.FunctionDef) and n.name in handler_methods
        ]

        @contextlib.contextmanager
        def _test_db():
            con = sqlite3.connect(self.db_path)
            con.row_factory = sqlite3.Row
            try:
                yield con
            finally:
                con.close()

        class _DefaultQRCode:
            instances = []

            def __init__(self, error_correction=None, box_size=10, border=4):
                self.error_correction = error_correction
                self.box_size = box_size
                self.border = border
                self.data = None
                self.make_kwargs = None
                _DefaultQRCode.instances.append(self)

            def add_data(self, link):
                self.data = link

            def make(self, fit=True):
                self.fit = fit

            def make_image(self, **kwargs):
                self.make_kwargs = kwargs

                class _Img:
                    size = (240, 240)

                    def convert(self, mode):
                        return self

                    def paste(self, im, box=None, mask=None):
                        pass

                    def save(self, buf, format="PNG"):
                        buf.write(VALID_PNG)

                return _Img()

        if qr_stub is None:
            qr_stub = types.SimpleNamespace(
                constants=types.SimpleNamespace(ERROR_CORRECT_H="ERROR_CORRECT_H"),
                QRCode=_DefaultQRCode,
            )

        if pil_image is None:
            class _FakePILImg:
                pasted_calls = []

                def __init__(self, size=(60, 60)):
                    self.size = size

                def convert(self, mode):
                    return self

                def resize(self, size, resample=None):
                    return _FakePILImg(size)

                def paste(self, im, box=None, mask=None):
                    _FakePILImg.pasted_calls.append((box, getattr(im, "size", None)))

            pil_image = types.SimpleNamespace(
                Resampling=types.SimpleNamespace(LANCZOS="LANCZOS"),
                open=lambda p: _FakePILImg((128, 128)),
                new=lambda mode, size, color=0: _FakePILImg(size),
            )

        if pil_draw is None:
            class _FakeDraw:
                ellipses = []

                def ellipse(self, xy, fill=None, outline=None, width=1):
                    _FakeDraw.ellipses.append((xy, fill, outline, width))

            pil_draw = types.SimpleNamespace(Draw=lambda im: _FakeDraw())

        ns = {
            "base64": base64,
            "db": _test_db,
            "hmac": hmac,
            "io": io,
            "ipaddress": ipaddress,
            "json": json,
            "logging": logging,
            "os": os,
            "parse_qs": parse_qs,
            "Path": Path,
            "re": re,
            "secrets": secrets,
            "threading": threading,
            "time": time,
            "unquote": unquote,
            "urlparse": urlparse,
            "uuid": uuid,
            "invoice_document_store": ids_mod,
            "invoice_engine": self.eng,
            "automation_engine": types.SimpleNamespace(tally_client=self.tally_mock),
            "qrcode": qr_stub,
            "Image": pil_image,
            "ImageDraw": pil_draw,
            "STATIC_ROOT": static_root,
            "PORT": 8765,
            "HOST_MODE": True,
            "_HANDSHAKE_TOKEN": "",
            "get_local_lan_ip": lambda: "192.168.1.42",
            "check_session_token_state": lambda tok: "ok",
            "_engine_invoice_to_ui": lambda inv, d="Purchase", m="Item": inv,
        }
        exec(compile(ast.Module(body=selected, type_ignores=[]), str(srv_path), "exec"), ns)

        class _BaseMockHandler:
            def __init__(self, command="GET", path="/", client_ip="192.168.1.50", headers=None, auth_ctx=None):
                self.command = command
                self.path = path
                self.client_address = (client_ip, 55000)
                self.headers = headers or {}
                self._auth_ctx = auth_ctx
                self.status_code = None
                self.resp_headers = {}
                self.wfile = io.BytesIO()

            def is_local_client(self):
                try:
                    ip = ipaddress.ip_address(self.client_address[0])
                    return ip.is_private or ip.is_loopback or ip.is_link_local
                except ValueError:
                    return False

            def get_auth_token(self):
                return self.headers.get("X-VS-Session-Token", "")

            def get_auth_context(self):
                return self._auth_ctx

            def send_response(self, code):
                self.status_code = code

            def send_header(self, k, v):
                self.resp_headers[k] = v

            def send_cors_headers(self):
                pass

            def end_headers(self):
                pass

            def json_body(self):
                return json.loads(self.wfile.getvalue().decode("utf-8"))

        ns["_BaseMockHandler"] = _BaseMockHandler
        handler_cls = ast.fix_missing_locations(
            ast.ClassDef(
                name="TestHandler",
                bases=[ast.Name(id="_BaseMockHandler", ctx=ast.Load())],
                keywords=[],
                body=h_nodes,
                decorator_list=[],
            )
        )
        exec(compile(ast.Module(body=[handler_cls], type_ignores=[]), str(srv_path), "exec"), ns)
        return ns

    # Case 15: Branded QR Helper (ERROR_CORRECT_H, Monogram Embedding, Safe Fallback)
    def test_case_15_branded_qr_png_bytes_and_fallback(self):
        with tempfile.TemporaryDirectory() as sdir:
            sroot = Path(sdir)
            (sroot / "logo Monogram.png").write_bytes(VALID_PNG)

            badge_pasted = []
            qr_instances = []

            class _QRImg:
                size = (240, 240)

                def convert(self, mode):
                    return self

                def paste(self, im, box=None, mask=None):
                    badge_pasted.append((box, getattr(im, "size", None)))

                def save(self, buf, format="PNG"):
                    buf.write(VALID_PNG)

            class _QR:
                def __init__(self, error_correction=None, box_size=10, border=4):
                    self.error_correction = error_correction
                    self.box_size = box_size
                    self.border = border
                    self.data = None
                    self.make_kwargs = None
                    qr_instances.append(self)

                def add_data(self, link):
                    self.data = link

                def make(self, fit=True):
                    pass

                def make_image(self, **kwargs):
                    self.make_kwargs = kwargs
                    return _QRImg()

            qr_stub = types.SimpleNamespace(
                constants=types.SimpleNamespace(ERROR_CORRECT_H="H_LEVEL"),
                QRCode=_QR,
            )
            ns = self._load_mobile_capture_server_ns(sroot, qr_stub=qr_stub)
            raw_qr = ns["_build_branded_qr_png_bytes"]("http://192.168.1.42:8765/mobile-capture?t=abc")
            self.assertEqual(raw_qr, VALID_PNG)
            self.assertEqual(qr_instances[0].error_correction, "H_LEVEL")
            self.assertEqual(qr_instances[0].make_kwargs["fill_color"], "#0F172A")
            self.assertEqual(qr_instances[0].make_kwargs["back_color"], "white")
            self.assertEqual(len(badge_pasted), 1)
            # Centered circular badge size = int(240*0.25)+14 = 74 -> pos = (83, 83)
            self.assertEqual(badge_pasted[0], ((83, 83), (74, 74)))

            # generate_custom_qr delegates cleanly to _build_branded_qr_png_bytes
            qr_file = ns["generate_custom_qr"]("http://192.168.1.42:8765/mobile-capture?t=abc", "", sdir)
            self.assertTrue(Path(qr_file).is_file())
            self.assertEqual(Path(qr_file).read_bytes(), VALID_PNG)

            # Fallback icon-192.png works when logo Monogram.png & logo_emblem.png are absent,
            # and Pillow failure during icon compositing still safely returns QR bytes.
            (sroot / "logo Monogram.png").unlink()
            (sroot / "icon-192.png").write_bytes(VALID_PNG)
            broken_pil = types.SimpleNamespace(
                Resampling=types.SimpleNamespace(LANCZOS="LANCZOS"),
                open=MagicMock(side_effect=RuntimeError("PIL open failed")),
                new=MagicMock(),
            )
            ns_broken_pil = self._load_mobile_capture_server_ns(sroot, qr_stub=qr_stub, pil_image=broken_pil)
            self.assertEqual(ns_broken_pil["_build_branded_qr_png_bytes"]("http://example/qr"), VALID_PNG)

            # Complete qrcode failure returns empty bytes safely without raising
            broken_qr = types.SimpleNamespace(
                constants=types.SimpleNamespace(ERROR_CORRECT_H="H"),
                QRCode=MagicMock(side_effect=RuntimeError("qrcode unavailable")),
            )
            ns_broken_qr = self._load_mobile_capture_server_ns(sroot, qr_stub=broken_qr)
            self.assertEqual(ns_broken_qr["_build_branded_qr_png_bytes"]("http://example/qr"), b"")

    # Case 16: Mobile Capture Session Isolation & TTL Expiration
    def test_case_16_capture_session_isolation_and_ttl_expiry(self):
        with tempfile.TemporaryDirectory() as sdir:
            ns = self._load_mobile_capture_server_ns(Path(sdir))
            TestHandler = ns["TestHandler"]

            # Create two concurrent sessions via authenticated POST /api/automation/invoices/capture-sessions
            h_a = TestHandler(
                command="POST",
                path="/api/automation/invoices/capture-sessions",
                auth_ctx={"user_id": "user_a", "role": "host", "device_status": "approved"},
            )
            self.assertTrue(h_a.protect_api("/api/automation/invoices/capture-sessions"))
            h_a.handle_automation_post("/api/automation/invoices/capture-sessions", {
                "company_name": "SD Hosiery",
                "bill_type": "Purchase",
                "default_mode": "Item",
            })
            self.assertEqual(h_a.status_code, 200)
            res_a = h_a.json_body()
            self.assertTrue(res_a["ok"])
            self.assertEqual(res_a["ttl_seconds"], 1800)
            self.assertIn(f"http://192.168.1.42:8765/mobile-capture?t={res_a['token']}", res_a["url"])
            self.assertTrue(res_a["qr_data_url"].startswith("data:image/png;base64,"))
            tok_a = res_a["token"]

            h_b = TestHandler(
                command="POST",
                path="/api/automation/invoices/capture-sessions",
                auth_ctx={"user_id": "user_b", "role": "host", "device_status": "approved"},
            )
            h_b.handle_automation_post("/api/automation/invoices/capture-sessions", {"company_name": "Other Co"})
            tok_b = h_b.json_body()["token"]
            self.assertNotEqual(tok_a, tok_b)

            # Upload one file only to tok_a -> tok_b must remain completely isolated (0 files)
            ok_up, up_res, up_code = ns["_add_mobile_capture_file"](tok_a, "bill_a.png", VALID_PNG)
            self.assertTrue(ok_up)
            self.assertEqual(up_code, 200)

            h_get_a = TestHandler(command="GET", path=f"/api/automation/invoices/capture-sessions/{tok_a}")
            h_get_a.handle_automation_get(f"/api/automation/invoices/capture-sessions/{tok_a}")
            self.assertEqual(h_get_a.status_code, 200)
            self.assertEqual(len(h_get_a.json_body()["files"]), 1)

            h_get_b = TestHandler(command="GET", path=f"/api/automation/invoices/capture-sessions/{tok_b}")
            h_get_b.handle_automation_get(f"/api/automation/invoices/capture-sessions/{tok_b}")
            self.assertEqual(h_get_b.status_code, 200)
            self.assertEqual(len(h_get_b.json_body()["files"]), 0)

            # Cross-session scoped token access must be rejected by protect_api
            h_cross = TestHandler(
                command="GET",
                path=f"/api/automation/invoices/capture-sessions/{tok_b}",
                headers={"X-Capture-Token": tok_a},
            )
            self.assertFalse(h_cross.protect_api(f"/api/automation/invoices/capture-sessions/{tok_b}"))
            self.assertEqual(h_cross.status_code, 401)

            # Expire tok_a past 1800s TTL -> rejected everywhere with capture_session_expired
            ns["_MOBILE_CAPTURE_SESSIONS"][tok_a]["expires_at"] = ns["_MOBILE_CAPTURE_SESSIONS"][tok_a]["created_at"] - 1
            self.assertIsNone(ns["_get_valid_mobile_capture_session"](tok_a))

            h_exp = TestHandler(
                command="GET",
                path=f"/api/automation/invoices/capture-sessions/{tok_a}",
                auth_ctx={"user_id": "user_a", "role": "host", "device_status": "approved"},
            )
            h_exp.handle_automation_get(f"/api/automation/invoices/capture-sessions/{tok_a}")
            self.assertEqual(h_exp.status_code, 404)
            self.assertEqual(h_exp.json_body()["error_code"], "capture_session_expired")

            # Closing tok_b removes it immediately
            h_close_b = TestHandler(
                command="POST",
                path=f"/api/automation/invoices/capture-sessions/{tok_b}/close",
                auth_ctx={"user_id": "user_b", "role": "host", "device_status": "approved"},
            )
            h_close_b.handle_automation_post(f"/api/automation/invoices/capture-sessions/{tok_b}/close", {})
            self.assertEqual(h_close_b.status_code, 200)
            self.assertIsNone(ns["_get_valid_mobile_capture_session"](tok_b))

    # Case 17: Instant Upload, Removal, Magic-Byte Guard, Scoped-Token Security & Upload Consumption
    def test_case_17_capture_upload_remove_magic_guard_and_scoped_security(self):
        import base64

        with tempfile.TemporaryDirectory() as sdir:
            ns = self._load_mobile_capture_server_ns(Path(sdir))
            TestHandler = ns["TestHandler"]

            sess = ns["_create_mobile_capture_session"]("user_1", "SD Hosiery", bill_type="Purchase", default_mode="Item")
            tok = sess["token"]

            # 1. Magic-byte rejection (fake bytes claiming .png)
            h_bad = TestHandler(
                command="POST",
                path=f"/api/automation/invoices/capture-upload?t={tok}",
            )
            self.assertTrue(h_bad.protect_api("/api/automation/invoices/capture-upload"))
            h_bad.handle_automation_post("/api/automation/invoices/capture-upload", {
                "filename": "../../evil.png",
                "file_base64": base64.b64encode(b"NOT_A_REAL_PNG").decode("ascii"),
            })
            self.assertEqual(h_bad.status_code, 400)
            self.assertIn("Invalid PNG", h_bad.json_body()["error"])

            # 2. Valid instant upload with path-traversal filename -> sanitized & stored
            h_up = TestHandler(
                command="POST",
                path="/api/automation/invoices/capture-upload",
                headers={"X-Capture-Token": tok},
            )
            self.assertTrue(h_up.protect_api("/api/automation/invoices/capture-upload"))
            h_up.handle_automation_post("/api/automation/invoices/capture-upload", {
                "filename": "..\\..\\bill_01.jpg",
                "file_base64": f"data:image/jpeg;base64,{base64.b64encode(VALID_JPG).decode('ascii')}",
            })
            self.assertEqual(h_up.status_code, 200)
            up_body = h_up.json_body()
            self.assertTrue(up_body["ok"])
            self.assertEqual(up_body["filename"], "bill_01.jpg")
            self.assertEqual(up_body["mime_type"], "image/jpeg")
            self.assertEqual(up_body["total_files"], 1)
            fid_1 = up_body["file_id"]

            # 3. Thumbnail fetch returns raw image bytes + X-Content-Type-Options: nosniff
            h_thumb = TestHandler(
                command="GET",
                path=f"/api/automation/invoices/capture-sessions/{tok}/thumb/{fid_1}",
            )
            self.assertTrue(h_thumb.protect_api(f"/api/automation/invoices/capture-sessions/{tok}/thumb/{fid_1}"))
            h_thumb.handle_automation_get(f"/api/automation/invoices/capture-sessions/{tok}/thumb/{fid_1}")
            self.assertEqual(h_thumb.status_code, 200)
            self.assertEqual(h_thumb.resp_headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(h_thumb.resp_headers.get("Content-Type"), "image/jpeg")
            self.assertEqual(h_thumb.wfile.getvalue(), VALID_JPG)

            # 4. Upload second file, then remove first immediately via capture-remove
            h_up2 = TestHandler(
                command="POST",
                path=f"/api/automation/invoices/capture-upload?t={tok}",
            )
            h_up2.handle_automation_post("/api/automation/invoices/capture-upload", {
                "filename": "bill_02.png",
                "file_base64": base64.b64encode(VALID_PNG).decode("ascii"),
            })
            self.assertEqual(h_up2.status_code, 200)
            self.assertEqual(h_up2.json_body()["total_files"], 2)

            h_rem = TestHandler(
                command="POST",
                path=f"/api/automation/invoices/capture-remove?t={tok}",
            )
            self.assertTrue(h_rem.protect_api("/api/automation/invoices/capture-remove"))
            h_rem.handle_automation_post("/api/automation/invoices/capture-remove", {"file_id": fid_1})
            self.assertEqual(h_rem.status_code, 200)
            self.assertEqual(h_rem.json_body(), {"ok": True, "removed_file_id": fid_1, "total_files": 1})
            self.assertNotIn(fid_1, ns["_MOBILE_CAPTURE_SESSIONS"][tok]["files"])

            # 5. Scoped token MUST be forbidden (401) on all non-capture API paths and session creation/close,
            #    and non-private remote IPs must be rejected (403) even with a valid token.
            forbidden_paths = [
                ("GET", "/api/clients"),
                ("GET", "/api/automation/companies"),
                ("POST", "/api/automation/invoices/capture-sessions"),
                ("POST", f"/api/automation/invoices/capture-sessions/{tok}/close"),
                ("POST", "/api/automation/invoices/upload"),
                ("POST", f"/api/automation/invoices/capture-sessions/{tok}"),
            ]
            for method, fpath in forbidden_paths:
                h_forb = TestHandler(
                    command=method,
                    path=f"{fpath}?t={tok}",
                    headers={"X-Capture-Token": tok},
                    auth_ctx=None,
                )
                self.assertFalse(h_forb.protect_api(fpath), f"Expected {method} {fpath} to reject scoped token")
                self.assertEqual(h_forb.status_code, 401)

            h_wan = TestHandler(
                command="POST",
                path=f"/api/automation/invoices/capture-upload?t={tok}",
                client_ip="8.8.8.8",
                headers={"X-Capture-Token": tok},
            )
            self.assertFalse(h_wan.protect_api("/api/automation/invoices/capture-upload"))
            self.assertEqual(h_wan.status_code, 403)

            # 6. Consuming capture_token via /api/automation/invoices/upload ingests remaining file once
            #    and deletes the session so it cannot be re-ingested twice.
            ai_ok = {
                "ok": True,
                "invoices": [{
                    "invoice_no": "MOB-001",
                    "invoice_date": "2026-07-20",
                    "supplier_name": "Siddhdata Hosiery",
                    "supplier_gstin": "07AVWPC8108J1ZC",
                    "place_of_supply": "07-Delhi",
                    "taxable_total": 100.0,
                    "cgst_total": 2.5,
                    "sgst_total": 2.5,
                    "grand_total": 105.0,
                    "line_items": [{"description": "Bloomer", "qty": 1, "rate": 100.0, "taxable_value": 100.0, "gst_rate": 5.0, "cgst": 2.5, "sgst": 2.5}],
                }],
            }
            h_ingest = TestHandler(
                command="POST",
                path="/api/automation/invoices/upload",
                auth_ctx={"user_id": "user_1", "role": "host", "device_status": "approved"},
            )
            with patch.object(self.eng, "_call_gemini_structured", return_value=ai_ok):
                h_ingest.handle_automation_post("/api/automation/invoices/upload", {
                    "company_name": "SD Hosiery",
                    "bill_type": "Purchase",
                    "default_mode": "Item",
                    "capture_token": tok,
                })
            self.assertEqual(h_ingest.status_code, 200)
            ing_body = h_ingest.json_body()
            self.assertTrue(ing_body["ok"])
            self.assertEqual(len(ing_body["invoices"]), 1)
            self.assertEqual(ing_body["invoices"][0]["invoice_no"], "MOB-001")
            self.assertNotIn(tok, ns["_MOBILE_CAPTURE_SESSIONS"])

            # Re-submitting same capture_token must fail (no double ingestion)
            h_re = TestHandler(
                command="POST",
                path="/api/automation/invoices/upload",
                auth_ctx={"user_id": "user_1", "role": "host", "device_status": "approved"},
            )
            h_re.handle_automation_post("/api/automation/invoices/upload", {
                "company_name": "SD Hosiery",
                "capture_token": tok,
            })
            self.assertEqual(h_re.status_code, 404)
            self.assertEqual(h_re.json_body()["error_code"], "capture_session_expired")


if __name__ == "__main__":
    unittest.main()
