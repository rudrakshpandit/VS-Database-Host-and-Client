"""
Regression tests for Automation Module audit fixes:
- Statement parser (Excel timestamps, reverse-chronological reconciliation, Dr balances, Dr/Cr column, CAMT.053)
- AutomationEngine (multi-chunk failure preservation, timeout 'uncertain' audit, direction validation, Ask Tally)
- BulkInvoiceEngine (date validation, Sales POS check, rate-specific GST ledger lookup, duplicate & concurrency guards)
"""

import json
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from automation_db import db_conn, init_automation_tables
from automation_engine import AutomationEngine, normalize_pattern
from invoice_upload_engine import BulkInvoiceEngine, _format_tally_date
from statement_parser import BankStatementParser, normalize_date_string, parse_decimal_safe, parse_running_balance_safe

APP_ROOT = Path(__file__).resolve().parent.parent


class TestAuditFixes(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmpdir.name) / "test_audit.db"
        init_automation_tables(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_statement_parser_excel_datetime_and_reverse_chrono_and_dr_balance(self):
        # 1. Excel stringified datetime must not corrupt to 2001-04-25
        self.assertEqual(normalize_date_string("2025-04-01 00:00:00"), "2025-04-01")
        self.assertEqual(normalize_date_string("2026-03-31T14:20:00"), "2026-03-31")
        self.assertEqual(parse_decimal_safe("₹ -500.00"), Decimal("-500.00"))
        self.assertEqual(parse_running_balance_safe("15,432.10 Dr"), Decimal("-15432.10"))

        # 2. Reverse-chronological CSV + Dr/Cr column + Address column
        csv_content = """Txn Date,Narration,Address,Amount,Dr/Cr,Balance
03/04/2026,INTEREST RECEIVED,Mumbai,200.00,Cr,7650.00
02/04/2026,BANK CHARGES,Mumbai,50.00,Dr,7450.00
01/04/2026,UPI PAYMENT,Mumbai,2500.00,Dr,7500.00
"""
        csv_file = Path(self.tmpdir.name) / "rev.csv"
        csv_file.write_text(csv_content, encoding="utf-8")
        res = BankStatementParser.parse_file(csv_file, "rev.csv")
        self.assertTrue(res["ok"])
        self.assertEqual(res["total_debits"], 2550.0)
        self.assertEqual(res["total_credits"], 200.0)
        self.assertEqual(res["opening_balance"], 10000.0)
        self.assertEqual(res["closing_balance"], 7650.0)
        self.assertEqual(res["reconciliation_status"], "verified")

    def test_camt053_xml_sibling_cdtdvtind(self):
        xml_content = """<Document><BkToCstmrStmt><Stmt>
        <Ntry><Amt Ccy="INR">1200.00</Amt><CdtDbtInd>DBIT</CdtDbtInd><BookgDt><Dt>2026-04-05</Dt></BookgDt><NtryDtls><TxDtls><RmtInf><Ustrd>Vendor Payout</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry>
        </Stmt></BkToCstmrStmt></Document>"""
        xml_file = Path(self.tmpdir.name) / "camt.xml"
        xml_file.write_text(xml_content, encoding="utf-8")
        res = BankStatementParser.parse_file(xml_file, "camt.xml")
        self.assertTrue(res["ok"])
        self.assertEqual(res["total_debits"], 1200.0)
        self.assertEqual(res["total_credits"], 0.0)

    def test_normalize_pattern_handles_underscore_tokens(self):
        self.assertEqual(normalize_pattern("UPI_12345_SWIGGY"), "swiggy")

    def test_multichunk_posting_preserves_prior_failures_and_timeout_uncertain(self):
        eng = AutomationEngine(self.db_path)
        eng.tally_client = MagicMock()
        eng.tally_client.get_connection_status.return_value = {"tally_port_open": True}
        eng.tally_client.get_company_masters.return_value = {
            "ok": True,
            "ledgers": [{"Name": "Bank A/c"}, {"Name": "Expense A/c"}],
        }
        eng.tally_client.get_ledger_balance.return_value = {"ok": False, "error": "Timeout"}

        csv_rows = ["Date,Narration,Ref No,Debit,Credit,Balance"]
        for i in range(1, 5):
            csv_rows.append(f"01/04/2026,TXN {i},R{i},100.00,,{1000 - i*100:.2f}")
        csv_file = Path(self.tmpdir.name) / "four.csv"
        csv_file.write_text("\n".join(csv_rows), encoding="utf-8")

        sess_id = eng.create_import_session("Acme", "four.csv", csv_file, "Bank A/c")["session_id"]
        txns = eng.get_session_transactions(sess_id)["transactions"]
        eng.bulk_assign_ledger([t["transaction_id"] for t in txns], "Expense A/c", "Payment")

        # Chunk 1 (2 rows): 1 created, 1 error -> fallback posts row 1, fails row 2
        # Chunk 2 (2 rows): all 2 created
        # Chunk 3 (0 pending): must STILL report failed_total=1 and has_failures=True!
        def fake_call(tool, args=None, timeout=30.0):
            if tool == "voucher-journal":
                vchs = args["vouchers"]
                if len(vchs) == 2 and vchs[0]["voucherNumber"] == "R1":
                    return {"ok": True, "data": {"CREATED": 1, "ERRORS": 1}}
                if len(vchs) == 1 and vchs[0]["voucherNumber"] == "R1":
                    return {"ok": True, "data": {"CREATED": 1, "ERRORS": 0}}
                if len(vchs) == 1 and vchs[0]["voucherNumber"] == "R2":
                    return {"ok": True, "data": {"CREATED": 0, "ERRORS": 1, "LINEERROR": "Bad ledger"}}
                return {"ok": True, "data": {"CREATED": len(vchs), "ERRORS": 0}}
            return {"ok": True, "data": {}}

        eng.tally_client.call_tool.side_effect = fake_call

        r1 = eng.post_approved_session_to_tally(sess_id, batch_size=2, run_all=False, is_educational_mode=False)
        self.assertEqual(r1["verified_total"], 1)
        self.assertEqual(r1["failed_total"], 1)

        r2 = eng.post_approved_session_to_tally(sess_id, batch_size=2, run_all=False, is_educational_mode=False)
        self.assertEqual(r2["verified_total"], 3)
        self.assertEqual(r2["failed_total"], 1)

        # Final completion check when 0 pending remain must NOT drop the failed row!
        r3 = eng.post_approved_session_to_tally(sess_id, batch_size=2, run_all=False, is_educational_mode=False)
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["failed_total"], 1)
        self.assertTrue(r3["has_failures"])
        self.assertFalse(r3["is_complete"])
        self.assertEqual(len(r3["failed_transactions"]), 1)
        self.assertIsNone(r3["reconciliation"]["difference"])

        # Retry failed row with timeout -> recorded as 'uncertain'
        eng.tally_client.call_tool.side_effect = lambda *a, **kw: {"ok": False, "error": "Operation timed out after 90s"}
        r_timeout = eng.post_approved_session_to_tally(sess_id, batch_size=2, run_all=False, is_educational_mode=False, retry_failed=True)
        self.assertEqual(r_timeout["failed_total"], 1)
        with sqlite3.connect(self.db_path) as con:
            statuses = [row[0] for row in con.execute("SELECT status FROM automation_posting_records WHERE session_id=?", (sess_id,)).fetchall()]
        self.assertIn("uncertain", statuses)

    def test_invoice_engine_fixes(self):
        # 1. Excel timestamp date & invalid date rejection
        self.assertEqual(_format_tally_date("2025-04-01 00:00:00"), "20250401")
        with self.assertRaises(ValueError):
            _format_tally_date("not-a-date")

        tally_mock = MagicMock()
        tally_mock.check_tally_port_reachable.return_value = True
        tally_mock.get_invoice_masters.return_value = {
            "ok": True,
            "ledgers": [
                {"Name": "Buyer Co", "Parent": "Sundry Debtors", "_PrimaryGroup": "Sundry Debtors", "PartyGSTIN": "07ABCDE1234F1Z5"},
                {"Name": "Sales Account", "Parent": "Sales Accounts", "_PrimaryGroup": "Sales Accounts"},
                {"Name": "Output IGST @ 18%", "Parent": "Duties & Taxes", "_PrimaryGroup": "Duties & Taxes"},
                {"Name": "Output IGST @ 5%", "Parent": "Duties & Taxes", "_PrimaryGroup": "Duties & Taxes"},
            ],
            "stock_items": [{"Name": "Widget A", "BaseUnits": "Nos"}],
            "units": [{"Name": "Nos"}],
            "godowns": [],
            "voucher_types": [{"Name": "Sales"}],
        }
        tally_mock.post_tally_import_xml.return_value = {"ok": True, "created": 1, "altered": 0, "errors": 0, "exceptions": 0, "line_errors": []}

        inv_eng = BulkInvoiceEngine(self.db_path, tally_mock)
        batch_id = inv_eng.create_batch("Seller MH", direction="Sales", default_mode="Item")["batch_id"]
        csv_bytes = (
            "Invoice No,Invoice Date,Party Name,Party GSTIN,Place of Supply,Description,Qty,Rate,Taxable Value,GST Rate,IGST,Grand Total\n"
            "SAL-001,2026-04-01,Buyer Co,07ABCDE1234F1Z5,07-Delhi,Widget A,2,500,1000,18,180,1180\n"
        ).encode("utf-8")
        ingest = inv_eng.ingest_files(batch_id, [{"filename": "sales.csv", "bytes": csv_bytes}])
        self.assertTrue(ingest["ok"])
        inv = ingest["invoices"][0]

        # Sales inter-state POS matching buyer GSTIN must pass validation!
        val_res = inv_eng.validate_batch(batch_id)
        self.assertTrue(val_res["all_valid"], val_res)

        # Updating without passing totals must preserve/recompute totals (never wipe to 0)
        inv_eng.update_invoice(inv["invoice_id"], {"invoice_no": "SAL-001", "line_items": inv["line_items"]})
        val_res2 = inv_eng.validate_batch(batch_id)
        self.assertTrue(val_res2["all_valid"], val_res2)

        # Rate-specific GST ledger @ 18% must be matched in XML
        xml = inv_eng._build_voucher_xml(inv, "Seller MH", tally_mock.get_invoice_masters.return_value)
        self.assertIn("Output IGST @ 18%", xml)

        # Post succeeds once, and duplicate invoice in second batch is blocked
        post_res = inv_eng.post_batch_to_tally(batch_id)
        self.assertTrue(post_res["ok"])
        self.assertEqual(post_res["posted_count"], 1)

        batch2 = inv_eng.create_batch("Seller MH", direction="Sales", default_mode="Item")["batch_id"]
        inv_eng.ingest_files(batch2, [{"filename": "sales_copy.csv", "bytes": csv_bytes}])
        dup_post = inv_eng.post_batch_to_tally(batch2)
        self.assertFalse(dup_post["ok"])
        self.assertEqual(dup_post["failed_count"], 1)
        self.assertIn("Duplicate invoice", dup_post["results"][0]["error"])

    def test_vertical_bs_classification_word_boundaries_and_remap_reset(self):
        import sys
        import types
        if "openpyxl" not in sys.modules:
            sys.modules["openpyxl"] = types.ModuleType("openpyxl")
        from vertical_bs_engine import VerticalBalanceSheetEngine, _has_any

        self.assertFalse(_has_any("Maharashtra Power Bill", ("hra",)))
        self.assertFalse(_has_any("Steam Boiler Maintenance", ("tea",)))
        self.assertFalse(_has_any("Current Account Charges", ("rent",)))
        self.assertTrue(_has_any("Office Rent Paid", ("rent",)))

        eng = VerticalBalanceSheetEngine(MagicMock(), self.tmpdir.name)
        self.assertEqual(eng._classify_expense_note("Maharashtra Office Tea", "Indirect Expenses", "Indirect Expenses"), ("note_22", "staff_welfare"))
        self.assertEqual(eng._classify_expense_note("Maharashtra Power", "Indirect Expenses", "Indirect Expenses"), ("note_25", "power_fuel"))
        self.assertEqual(eng._classify_expense_note("Interest on Income Tax", "Indirect Expenses", "Indirect Expenses"), ("note_25", "misc"))

        ledgers = [
            {"name": "Partner Capital", "parent": "Capital Account", "primary_group": "Capital Account", "is_revenue": False, "opening": 100000.0, "debit_totals": 0.0, "credit_totals": 0.0, "closing": 100000.0},
            {"name": "Input CGST", "parent": "Duties & Taxes", "primary_group": "Duties & Taxes", "is_revenue": False, "opening": 0.0, "debit_totals": 5000.0, "credit_totals": 0.0, "closing": -5000.0},
            {"name": "Consultancy Income", "parent": "Sales Accounts", "primary_group": "Sales Accounts", "is_revenue": True, "opening": 0.0, "debit_totals": 0.0, "credit_totals": 50000.0, "closing": 50000.0},
            {"name": "HDFC Bank", "parent": "Bank Accounts", "primary_group": "Bank Accounts", "is_revenue": False, "opening": 100000.0, "debit_totals": 45000.0, "credit_totals": 0.0, "closing": -145000.0},
        ]
        mapped = eng._map_single_period(ledgers, [])
        self.assertEqual(mapped["notes"]["note_13_st"]["gst_input"], 5000.0)
        self.assertEqual(mapped["notes"]["note_19"]["sale_of_services"], 50000.0)
        self.assertTrue(mapped["balance_sheet"]["is_balanced"])

        raw_payload = {
            "balance_sheet": {"cy": mapped["balance_sheet"], "py": mapped["balance_sheet"]},
            "profit_and_loss": {"cy": mapped["profit_and_loss"], "py": mapped["profit_and_loss"]},
            "notes": {"cy": mapped["notes"], "py": mapped["notes"]},
            "_raw_periods": {"cy_ledgers": ledgers, "cy_groups": [], "py_ledgers": ledgers, "py_groups": []},
        }
        remapped = eng.apply_ledger_remapping(raw_payload, {"Input CGST": "note_18"})
        self.assertEqual(remapped["notes"]["cy"]["note_18"]["other_current_assets"], 5000.0)
        reset = eng.apply_ledger_remapping(remapped, {})
        self.assertEqual(reset["notes"]["cy"]["note_13_st"]["gst_input"], 5000.0)
        self.assertEqual(reset["notes"]["cy"]["note_18"]["other_current_assets"], 0.0)

    def test_bulk_assign_ledger_resets_failed_to_pending_and_compacts_dicts(self):
        from automation_engine import AutomationEngine
        from statement_parser import BankStatementParser, parse_running_balance_safe, normalize_date_string

        eng = AutomationEngine(self.db_path)
        eng.tally_client = MagicMock()
        csv_file = Path(self.tmpdir.name) / "single.csv"
        csv_file.write_text("Date,Narration,Ref No,Debit,Credit,Balance\n01/04/2025,FAILED ROW TEST,R1,250.00,,750.00\n", encoding="utf-8")
        res = eng.create_import_session("Demo Co", "single.csv", csv_file, "HDFC Bank")
        sid = res["session_id"]
        with db_conn(self.db_path) as con:
            row = con.execute("SELECT transaction_id FROM automation_transactions WHERE session_id=?", (sid,)).fetchone()
            tid = row[0]
            con.execute("UPDATE automation_transactions SET posting_status='failed', validation_errors='[\"bad ledger\"]' WHERE transaction_id=?", (tid,))
            con.commit()

        eng.bulk_assign_ledger([tid], "Office Expenses", voucher_type="Payment")
        with db_conn(self.db_path) as con:
            row = con.execute("SELECT posting_status, validation_errors FROM automation_transactions WHERE transaction_id=?", (tid,)).fetchone()
        self.assertEqual(row[0], "pending")
        self.assertIsNone(row[1])

        # Statement parser edge cases
        self.assertEqual(parse_running_balance_safe("15,000.00Dr"), Decimal("-15000.00"))
        self.assertEqual(normalize_date_string("2025-04-01T10:30:00Z"), "2025-04-01")
        cmap = BankStatementParser._detect_column_map(["date", "particulars", "debit/credit", "balance (dr/cr)"])
        self.assertEqual(cmap.get("balance"), 3)
        self.assertEqual(cmap.get("dr_cr_ind"), 2)

        # Compact payload on nested dict + boolean exclusion
        huge = {
            "ledgers": [
                {"name": "Zero Ledger", "closing": "0.00", "active": True},
                *({"name": f"Zero {i}", "closing": 0.0, "active": True} for i in range(600)),
                {"name": "Real Ledger", "closing": "1,250.00", "active": True},
            ]
        }
        compacted = eng._compact_ask_tally_payload(huge, max_chars=2500)
        self.assertIn("Real Ledger", compacted)
        self.assertNotIn("Zero 0", compacted)

    def test_server_ui_invoice_helper_and_vbs_cache_bounds(self):
        import ast
        import time
        import threading

        srv_path = APP_ROOT / "server.py"
        src = srv_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(srv_path))
        selected = [
            node for node in tree.body
            if (isinstance(node, ast.FunctionDef) and node.name in ("_vbs_cache_get", "_vbs_cache_set", "_ui_invoice_to_engine_updates"))
        ]
        ns = {
            "time": time,
            "threading": threading,
            "_vbs_cache": {},
            "_vbs_cache_lock": threading.Lock(),
            "_VBS_CACHE_MAX": 16,
            "_VBS_CACHE_TTL": 300.0,
        }
        mod = ast.Module(body=selected, type_ignores=[])
        exec(compile(mod, str(srv_path), "exec"), ns)

        upd = ns["_ui_invoice_to_engine_updates"]({
            "invoice_no": "INV-9",
            "mode": "Accounting Invoice",
            "items": [],
        })
        self.assertNotIn("grand_total", upd)
        self.assertNotIn("taxable_total", upd)

        for i in range(20):
            ns["_vbs_cache_set"](f"k{i}", {"i": i})
        self.assertEqual(len(ns["_vbs_cache"]), 16)
        self.assertIsNotNone(ns["_vbs_cache_get"]("k19"))


if __name__ == "__main__":
    unittest.main()
