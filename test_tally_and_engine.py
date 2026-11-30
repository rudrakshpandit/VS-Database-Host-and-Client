import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import automation_db
from automation_engine import AutomationEngine, get_indian_fy_start
from tally_mcp_client import TallyMCPClient


class TestTallyMCPClient(unittest.TestCase):
    def test_env_host_port_configuration(self):
        with patch.dict(os.environ, {"TALLY_HOST": "192.168.1.50", "TALLY_PORT": "9005"}):
            client = TallyMCPClient()
            self.assertEqual(client.tally_host, "192.168.1.50")
            self.assertEqual(client.tally_port, 9005)

    def test_decode_tally_bytes_utf8_and_utf16le(self):
        text = "<ENVELOPE><NAME>A &amp; B Enterprises</NAME></ENVELOPE>"
        self.assertEqual(TallyMCPClient._decode_tally_bytes(text.encode("utf-8")), text)
        self.assertEqual(TallyMCPClient._decode_tally_bytes(b"\xff\xfe" + text.encode("utf-16-le")), text)
        self.assertEqual(TallyMCPClient._decode_tally_bytes(text.encode("utf-16-le")), text)

    def test_query_tally_companies_direct_unescape_and_company_attr(self):
        client = TallyMCPClient()
        xml_attr_resp = (
            "<ENVELOPE><BODY><DATA><COLLECTION>"
            '<COMPANY NAME="Apex &amp; Co. Pvt Ltd"></COMPANY>'
            '<COMPANY NAME="Zenith &apos;Holdings&apos;"></COMPANY>'
            "</COLLECTION></DATA></BODY></ENVELOPE>"
        )
        # First call (TDL) returns empty, second call (Collection) returns COMPANY NAME="..."
        with patch.object(client, "_query_tally_direct", side_effect=["", xml_attr_resp]):
            companies = client.query_tally_companies_direct()
        self.assertEqual(companies, ["Apex & Co. Pvt Ltd", "Zenith 'Holdings'"])

    def test_set_active_company_uses_companyName_and_does_not_swallow_errors(self):
        client = TallyMCPClient()
        with patch.object(client, "list_companies", return_value={"ok": True, "companies": ["ABC Ltd"]}):
            with patch.object(client, "call_tool", return_value={"ok": False, "error": "Company not loaded"}) as mock_call:
                res = client.set_active_company("ABC Ltd")
                mock_call.assert_called_once_with("set-company", {"companyName": "ABC Ltd"})
                self.assertFalse(res["ok"])
                self.assertIn("Company not loaded", res["error"])

            with patch.object(client, "call_tool", return_value={"ok": True, "data": {}}) as mock_call:
                res_ok = client.set_active_company("ABC Ltd")
                mock_call.assert_called_once_with("set-company", {"companyName": "ABC Ltd"})
                self.assertTrue(res_ok["ok"])
                self.assertEqual(res_ok["active_company"], "ABC Ltd")

    def test_get_bank_ledgers_detects_by_group_not_just_substring(self):
        client = TallyMCPClient()
        rows = [
            {"Name": "Treasury Current Account &amp; Co", "Parent": "Bank Accounts", "_PrimaryGroup": "Bank Accounts"},
            {"Name": "CC Facility 1234", "Parent": "Bank OCC A/c", "_PrimaryGroup": "Bank OD A/c"},
        ]
        with patch.object(client, "check_tally_port_reachable", return_value=True):
            with patch.object(client, "_query_collection_direct", side_effect=[rows, [], []]):
                banks = client.get_bank_ledgers("ABC Ltd")
        self.assertEqual(banks, ["Treasury Current Account & Co", "CC Facility 1234"])

    def test_send_raw_ignores_mismatched_id_and_terminates_on_timeout(self):
        client = TallyMCPClient()
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        mock_proc.stdin = MagicMock()
        mock_proc.stdout = MagicMock()
        mock_proc.stdout.readline.side_effect = [
            json.dumps({"jsonrpc": "2.0", "id": 99, "result": {"stale": True}}) + "\n",
            json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": []}}) + "\n",
        ]
        client.proc = mock_proc
        resp = client._send_raw({"jsonrpc": "2.0", "id": 1, "method": "tools/call"}, timeout=2.0)
        self.assertEqual(resp["id"], 1)
        self.assertIn("result", resp)

        mock_proc2 = MagicMock()
        mock_proc2.poll.return_value = None
        mock_proc2.stdin = MagicMock()
        mock_proc2.stdout = MagicMock()
        mock_proc2.stdout.readline.return_value = ""
        client.proc = mock_proc2
        client.is_initialized = True
        with patch.object(client, "terminate", wraps=client.terminate) as mock_term:
            timeout_resp = client._send_raw({"jsonrpc": "2.0", "id": 2, "method": "tools/call"}, timeout=0.2)
        self.assertIn("error", timeout_resp)
        mock_term.assert_called_once()

    def test_get_invoice_masters_does_not_cache_empty_on_failure(self):
        client = TallyMCPClient()
        with patch.object(client, "check_tally_port_reachable", return_value=True):
            with patch.object(client, "_query_collection_direct", return_value=None):
                res = client.get_invoice_masters("FailCo")
        self.assertFalse(res["ok"])
        self.assertNotIn("inv:failco", client._masters_cache)

    def test_set_active_company_invalidates_status_cache(self):
        client = TallyMCPClient()
        client._status_cache = {"active_company": "Old Co"}
        client._status_cache_time = 9999999999.0
        with patch.object(client, "list_companies", return_value={"ok": True, "companies": ["New Co"]}):
            with patch.object(client, "call_tool", return_value={"ok": True, "data": {}}):
                res = client.set_active_company("New Co")
        self.assertTrue(res["ok"])
        self.assertIsNone(client._status_cache)


class TestAutomationEngine(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmpdir.name) / "test_automation.db"
        con = sqlite3.connect(self.db_path)
        try:
            con.executescript(automation_db.SCHEMA_SQL)
            con.commit()
        finally:
            con.close()
        self.engine = AutomationEngine(self.db_path)
        self.engine.tally_client = MagicMock()
        self.engine.tally_client.get_connection_status.return_value = {"tally_port_open": True}
        self.engine.tally_client.get_company_masters.return_value = {
            "ok": True,
            "ledgers": [
                {"Name": "HDFC Bank", "Parent": "Bank Accounts", "_PrimaryGroup": "Bank Accounts"},
                {"Name": "Office Rent", "Parent": "Indirect Expenses", "_PrimaryGroup": "Indirect Expenses"},
                {"Name": "Sales Account", "Parent": "Sales Accounts", "_PrimaryGroup": "Sales Accounts"},
            ],
        }

    def tearDown(self):
        self.tmpdir.cleanup()

    def _create_session_and_txns(self, rows, bank_ledger="HDFC Bank", opening=100000.0, closing=90000.0):
        sess_id = "sess_test_1"
        now = "2026-04-01T00:00:00Z"
        con = sqlite3.connect(self.db_path)
        try:
            con.execute("""
                INSERT INTO automation_import_sessions (
                    session_id, company_name, bank_account_ledger, source_filename, file_format,
                    statement_from_date, statement_to_date, opening_balance, closing_balance,
                    total_debits, total_credits, created_at, updated_at
                ) VALUES (?, 'Test Co', ?, 'stmt.csv', 'csv', '2026-04-01', '2026-04-30', ?, ?, 0, 0, ?, ?)
            """, (sess_id, bank_ledger, opening, closing, now, now))
            for idx, r in enumerate(rows, start=1):
                con.execute("""
                    INSERT INTO automation_transactions (
                        transaction_id, session_id, row_index, txn_date, original_narration,
                        normalized_narration, ref_number, debit_amount, credit_amount, net_amount, assigned_ledger,
                        assigned_voucher_type, posting_status, is_excluded, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """, (
                    f"txn_{idx}", sess_id, idx,
                    r.get("date", "2026-04-01"),
                    r.get("narration", "Test narration"),
                    r.get("narration", "test narration").lower(),
                    r.get("ref", ""),
                    r.get("dr", 0.0),
                    r.get("cr", 0.0),
                    r.get("cr", 0.0) - r.get("dr", 0.0),
                    r.get("ledger", "Office Rent"),
                    r.get("vtype", None),
                    r.get("status", "pending"),
                    now, now
                ))
            con.commit()
        finally:
            con.close()
        return sess_id

    def test_reject_dual_sided_zero_amount_self_posting_and_missing_ledger(self):
        sess_id = self._create_session_and_txns([
            {"dr": 500.0, "cr": 200.0, "ledger": "Office Rent"},       # dual-sided
            {"dr": 0.0, "cr": 0.0, "ledger": "Office Rent"},           # zero-amount
            {"dr": 100.0, "cr": 0.0, "ledger": "hdfc bank"},           # self-posting
            {"dr": 300.0, "cr": 0.0, "ledger": "NonExistent Ledger"},  # missing in Tally
        ])
        res = self.engine.validate_session_for_posting(sess_id, is_educational_mode=False)
        self.assertTrue(res["ok"])
        self.assertFalse(res["is_ready_for_posting"])
        errs = " | ".join(res["validation_errors"])
        self.assertIn("both Debit and Credit amounts > 0", errs)
        self.assertIn("zero amount", errs)
        self.assertIn("self-post", errs)
        self.assertIn("NonExistent Ledger", errs)

    def test_custom_voucher_type_preserved_and_lineerror_recorded(self):
        sess_id = self._create_session_and_txns([
            {"dr": 1000.0, "cr": 0.0, "ledger": "Office Rent", "vtype": "Bank Payment", "ref": "CHQ001"}
        ])

        captured_payloads = []

        def fake_call_tool(name, args=None, timeout=30.0):
            if name == "voucher-journal":
                captured_payloads.append(args)
                return {
                    "ok": True,
                    "data": {"CREATED": 0, "ERRORS": 0, "EXCEPTIONS": 0, "LINEERROR": "Voucher Type 'Bank Payment' does not exist"}
                }
            if name == "ledger-balance":
                return {"ok": True, "amount": -100000.0}
            return {"ok": True, "data": {}}

        self.engine.tally_client.call_tool.side_effect = fake_call_tool
        self.engine.tally_client.get_ledger_balance.return_value = {"ok": True, "amount": -100000.0}

        post_res = self.engine.post_approved_session_to_tally(sess_id, is_educational_mode=False)
        self.assertTrue(post_res["ok"])
        self.assertEqual(post_res["failed_total"], 1)
        # Custom voucherType must be preserved (not coerced to Journal)
        self.assertEqual(captured_payloads[0]["vouchers"][0]["voucherType"], "Bank Payment")
        self.assertEqual(captured_payloads[0]["vouchers"][0]["partyLedger"], "Office Rent")
        # Actual LINEERROR surfaced, never "Tally reported 0 error(s)"
        self.assertIn("does not exist", post_res["failed_transactions"][0]["error"])
        self.assertNotIn("0 error(s)", post_res["failed_transactions"][0]["error"])

        # Verify failed row recorded in automation_posting_records with status='failed'
        with sqlite3.connect(self.db_path) as con:
            rec = con.execute("SELECT status, error_details FROM automation_posting_records WHERE session_id=?", (sess_id,)).fetchone()
            self.assertIsNotNone(rec)
            self.assertEqual(rec[0], "failed")
            self.assertIn("does not exist", rec[1])

        # Re-running without resetting posting_status='pending' must NOT re-select failed rows
        captured_payloads.clear()
        post_res2 = self.engine.post_approved_session_to_tally(sess_id, is_educational_mode=False)
        self.assertFalse(post_res2["ok"])
        self.assertIn("No pending approved transactions", post_res2["error"])
        self.assertEqual(len(captured_payloads), 0)

    def test_sign_aware_reconciliation_catches_dr_cr_mismatch_and_edu_date(self):
        sess_id = self._create_session_and_txns([
            {"date": "2026-04-30", "dr": 10000.0, "cr": 0.0, "ledger": "Office Rent", "status": "posted"}
        ], opening=100000.0, closing=90000.0)
        with sqlite3.connect(self.db_path) as con:
            con.execute("""
                INSERT INTO automation_posting_records (
                    record_id, session_id, transaction_id, company_name,
                    voucher_type, voucher_date, voucher_payload, status, posted_at
                ) VALUES ('rec1', ?, 'txn_1', 'Test Co', 'Payment', '2026-05-01', '[]', 'success', '2026-04-01T00:00:00Z')
            """, (sess_id,))
            con.commit()

        # Case 1: Tally has +90000 (Credit/Overdraft) while expected is +90000 (Debit/Asset)
        # Signed Tally balance = -90000 -> diff must be 180000, NOT 0!
        self.engine.tally_client.get_ledger_balance.side_effect = [
            {"ok": True, "amount": -100000.0},  # opening check on 2026-03-31
            {"ok": True, "amount": 90000.0},    # closing check on 2026-05-01 (Credit!)
        ]
        rec_mismatch = self.engine.calculate_reconciliation_report(sess_id, "Test Co", "HDFC Bank")
        self.assertEqual(rec_mismatch["effective_to_date"], "2026-05-01")
        self.assertEqual(rec_mismatch["expected_closing_balance"], 90000.0)
        self.assertEqual(rec_mismatch["actual_tally_balance"], -90000.0)
        self.assertEqual(rec_mismatch["difference"], 180000.0)
        self.assertFalse(rec_mismatch["is_reconciled"])

        # Case 2: Tally has -90000 (Debit/Asset) -> signed = +90000 -> diff = 0.0, reconciled = True
        self.engine.tally_client.get_ledger_balance.side_effect = [
            {"ok": True, "amount": -100000.0},
            {"ok": True, "amount": -90000.0},
        ]
        rec_match = self.engine.calculate_reconciliation_report(sess_id, "Test Co", "HDFC Bank")
        self.assertEqual(rec_match["difference"], 0.0)
        self.assertTrue(rec_match["is_reconciled"])

    def test_dynamic_fy_start_and_ask_tally_closing_balance(self):
        self.assertEqual(get_indian_fy_start(datetime(2027, 2, 15)), "2026-04-01")
        self.assertEqual(get_indian_fy_start(datetime(2026, 5, 1)), "2026-04-01")

        sess_id = self._create_session_and_txns([])
        calls = []

        def fake_call_tool(name, args=None, timeout=30.0):
            calls.append((name, args))
            if name == "query-collection":
                return {"ok": True, "data": {"tableID": "tbl_ledgers"}}
            if name == "query-database":
                return {"ok": True, "data": [{"Name": "HDFC Bank", "ClosingBalance": -90000.0}]}
            return {"ok": True, "data": {}}

        self.engine.tally_client.call_tool.side_effect = fake_call_tool
        with patch("vs_ai_engine.get_ai_engine") as mock_ai:
            mock_ai.return_value.gemini.get_api_key.return_value = None
            res = self.engine.process_ask_tally_query(sess_id, "Test Co", "What is the ledger balance of HDFC Bank?")

        self.assertTrue(res["ok"])
        self.assertEqual(calls[0][0], "query-collection")
        self.assertIn("ClosingBalance", calls[0][1]["fields"])
        self.assertEqual(calls[1][0], "query-database")


if __name__ == "__main__":
    unittest.main()
