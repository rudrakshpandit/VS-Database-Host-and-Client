"""
Automation Database Migrations & Models for VS Database
Creates persistent tables for:
1. automation_import_sessions (Bank statement import sessions)
2. automation_transactions (Extracted & normalized bank transactions)
3. automation_mapping_rules (Reusable company-specific mapping rules)
4. automation_posting_records (Audit trail of vouchers posted to Tally)
5. automation_ask_tally_sessions (Ask Tally chat sessions & grounded queries)
"""

from __future__ import annotations
import contextlib
import sqlite3
import logging
from pathlib import Path
from typing import Iterator

logger = logging.getLogger("vs_database.automation_db")

SCHEMA_SQL = """
-- 1. Bank Statement Import Sessions
CREATE TABLE IF NOT EXISTS automation_import_sessions (
    session_id TEXT PRIMARY KEY,
    company_name TEXT NOT NULL,
    financial_year TEXT,
    bank_account_ledger TEXT,
    source_filename TEXT NOT NULL,
    file_format TEXT NOT NULL,
    file_size_bytes INTEGER DEFAULT 0,
    file_path TEXT,
    statement_from_date TEXT,
    statement_to_date TEXT,
    opening_balance DECIMAL(15, 2),
    closing_balance DECIMAL(15, 2),
    total_debits DECIMAL(15, 2) DEFAULT 0,
    total_credits DECIMAL(15, 2) DEFAULT 0,
    calculated_difference DECIMAL(15, 2) DEFAULT 0,
    extraction_status TEXT DEFAULT 'pending', -- pending, extracted, error
    reconciliation_status TEXT DEFAULT 'unverified', -- verified, difference_detected, unverified
    review_status TEXT DEFAULT 'in_review', -- in_review, reviewed, approved
    posting_status TEXT DEFAULT 'unposted', -- unposted, posting, posted, partial_success, failed
    transaction_count INTEGER DEFAULT 0,
    posted_count INTEGER DEFAULT 0,
    failed_count INTEGER DEFAULT 0,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 2. Extracted & Normalized Transactions
CREATE TABLE IF NOT EXISTS automation_transactions (
    transaction_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    row_index INTEGER NOT NULL,
    txn_date TEXT NOT NULL,
    value_date TEXT,
    original_narration TEXT NOT NULL,
    normalized_narration TEXT NOT NULL,
    ref_number TEXT,
    cheque_number TEXT,
    debit_amount DECIMAL(15, 2) DEFAULT 0,
    credit_amount DECIMAL(15, 2) DEFAULT 0,
    net_amount DECIMAL(15, 2) NOT NULL, -- negative for debit, positive for credit
    running_balance DECIMAL(15, 2),
    suggested_ledger TEXT,
    assigned_ledger TEXT,
    suggested_voucher_type TEXT DEFAULT 'Payment', -- Payment, Receipt, Contra, Journal
    assigned_voucher_type TEXT DEFAULT 'Payment',
    confidence_category TEXT DEFAULT 'Unassigned', -- High, Medium, Low, Unassigned
    suggestion_reason TEXT,
    matched_rule_id TEXT,
    validation_status TEXT DEFAULT 'pending', -- valid, warning, error, pending
    validation_errors TEXT, -- JSON array of warnings/errors
    duplicate_status TEXT DEFAULT 'clean', -- clean, possible_duplicate, confirmed_duplicate
    duplicate_details TEXT,
    is_excluded INTEGER DEFAULT 0,
    exclusion_reason TEXT,
    is_ai_assigned INTEGER DEFAULT 0,
    suggestion_status TEXT DEFAULT 'none',
    suggestion_source TEXT DEFAULT 'none',
    posting_status TEXT DEFAULT 'pending', -- pending, posted, failed, skipped
    tally_voucher_number TEXT,
    tally_guid TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES automation_import_sessions(session_id) ON DELETE CASCADE
);

-- 3. Reusable Company-Specific Mapping Rules
CREATE TABLE IF NOT EXISTS automation_mapping_rules (
    rule_id TEXT PRIMARY KEY,
    company_name TEXT NOT NULL,
    rule_name TEXT,
    match_type TEXT NOT NULL, -- exact_narration, contains_narration, starts_with, ref_pattern, regex
    match_pattern TEXT NOT NULL,
    assigned_ledger TEXT NOT NULL,
    voucher_type TEXT, -- Payment, Receipt, Contra, Journal
    direction_condition TEXT DEFAULT 'ALL', -- ALL, DEBIT, CREDIT
    priority INTEGER DEFAULT 100,
    is_active INTEGER DEFAULT 1,
    match_count INTEGER DEFAULT 0,
    last_matched_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 4. Posting Audit Records (Historical posting attempts and outcomes)
CREATE TABLE IF NOT EXISTS automation_posting_records (
    record_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    transaction_id TEXT NOT NULL,
    company_name TEXT NOT NULL,
    voucher_type TEXT NOT NULL,
    voucher_date TEXT NOT NULL,
    voucher_payload TEXT NOT NULL, -- JSON
    attempt_number INTEGER DEFAULT 1,
    status TEXT NOT NULL, -- success, failure, uncertain
    tally_response TEXT,
    tally_voucher_id TEXT,
    error_details TEXT,
    posted_at TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES automation_import_sessions(session_id)
);

-- 5. Ask Tally Chat Sessions
CREATE TABLE IF NOT EXISTS automation_ask_tally_sessions (
    session_id TEXT PRIMARY KEY,
    company_name TEXT NOT NULL,
    session_title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS automation_ask_tally_messages (
    message_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    sender TEXT NOT NULL, -- user, assistant, system, tool
    content TEXT NOT NULL,
    tool_calls_json TEXT,
    tool_results_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES automation_ask_tally_sessions(session_id) ON DELETE CASCADE
);

-- 6. Company-Specific Adaptive Learning
CREATE TABLE IF NOT EXISTS automation_company_learning (
    learning_id TEXT PRIMARY KEY,
    company_name TEXT NOT NULL,
    normalized_pattern TEXT NOT NULL,
    direction_condition TEXT DEFAULT 'ALL', -- ALL, DEBIT, CREDIT
    assigned_ledger TEXT NOT NULL,
    assigned_voucher_type TEXT DEFAULT 'Payment',
    source TEXT DEFAULT 'user_confirmed', -- user_confirmed, user_corrected
    usage_count INTEGER DEFAULT 1,
    last_used_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 7. Bulk Invoice Upload Batches
CREATE TABLE IF NOT EXISTS automation_invoice_batches (
    batch_id TEXT PRIMARY KEY,
    company_name TEXT NOT NULL,
    direction TEXT NOT NULL DEFAULT 'Purchase', -- Purchase | Sales
    default_mode TEXT NOT NULL DEFAULT 'Item', -- Item | Accounting
    status TEXT NOT NULL DEFAULT 'draft',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 8. Bulk Uploaded Invoices
CREATE TABLE IF NOT EXISTS automation_invoices (
    invoice_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    source_filename TEXT NOT NULL,
    file_format TEXT NOT NULL,
    file_hash TEXT,
    direction TEXT NOT NULL DEFAULT 'Purchase', -- Purchase | Sales
    invoice_mode TEXT NOT NULL DEFAULT 'Item', -- Item | Accounting
    invoice_no TEXT,
    invoice_date TEXT,
    reference_no TEXT,
    party_name TEXT,
    party_gstin TEXT,
    place_of_supply TEXT,
    mapped_party_ledger TEXT,
    mapped_voucher_type TEXT,
    mapped_tax_mode TEXT DEFAULT 'NONE', -- CGST_SGST | IGST | NONE
    taxable_total DECIMAL(15, 2) DEFAULT 0,
    cgst_total DECIMAL(15, 2) DEFAULT 0,
    sgst_total DECIMAL(15, 2) DEFAULT 0,
    igst_total DECIMAL(15, 2) DEFAULT 0,
    round_off DECIMAL(15, 2) DEFAULT 0,
    grand_total DECIMAL(15, 2) DEFAULT 0,
    line_items_json TEXT DEFAULT '[]',
    ledgers_json TEXT DEFAULT '[]',
    confidence REAL DEFAULT 0.0,
    validation_errors_json TEXT DEFAULT '[]',
    posting_status TEXT DEFAULT 'pending', -- pending | posted | failed
    tally_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(batch_id) REFERENCES automation_invoice_batches(batch_id) ON DELETE CASCADE
);

-- 9. Uploaded Original Invoice Documents (preserved for side-by-side preview & retry)
CREATE TABLE IF NOT EXISTS automation_invoice_documents (
    doc_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    file_format TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    file_hash TEXT,
    storage_relpath TEXT NOT NULL,
    page_count INTEGER DEFAULT 1,
    size_bytes INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(batch_id) REFERENCES automation_invoice_batches(batch_id) ON DELETE CASCADE
);

-- Indices for rapid indexing & filtering
CREATE INDEX IF NOT EXISTS idx_auto_txns_sess ON automation_transactions(session_id);
CREATE INDEX IF NOT EXISTS idx_auto_txns_narr ON automation_transactions(normalized_narration);
CREATE INDEX IF NOT EXISTS idx_auto_txns_date ON automation_transactions(txn_date);
CREATE INDEX IF NOT EXISTS idx_auto_rules_comp ON automation_mapping_rules(company_name, is_active);
CREATE INDEX IF NOT EXISTS idx_auto_post_sess ON automation_posting_records(session_id);
CREATE INDEX IF NOT EXISTS idx_auto_ask_sess ON automation_ask_tally_messages(session_id);
CREATE INDEX IF NOT EXISTS idx_auto_learn_comp ON automation_company_learning(company_name, normalized_pattern, direction_condition);
CREATE INDEX IF NOT EXISTS idx_auto_inv_batch ON automation_invoices(batch_id);
CREATE INDEX IF NOT EXISTS idx_auto_inv_hash ON automation_invoices(batch_id, file_hash);
CREATE INDEX IF NOT EXISTS idx_auto_inv_doc ON automation_invoice_documents(batch_id);
"""

@contextlib.contextmanager
def db_conn(
    db_path: Path | str,
    timeout: float = 30.0,
    row_factory: bool = False,
) -> Iterator[sqlite3.Connection]:
    """Opens a SQLite connection with busy_timeout and foreign_keys enabled, always closing on exit."""
    con = sqlite3.connect(db_path, timeout=timeout)
    try:
        if row_factory:
            con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout = 30000")
        con.execute("PRAGMA foreign_keys = ON")
        yield con
    finally:
        con.close()


def init_automation_tables(db_path: Path):
    """Executes schema creation safely in the SQLite database without resetting existing data."""
    try:
        with db_conn(db_path, timeout=30.0) as con:
            con.execute("PRAGMA journal_mode = WAL")
            con.executescript(SCHEMA_SQL)

            # Safe column migrations for automation_transactions
            cursor = con.cursor()
            cursor.execute("PRAGMA table_info(automation_transactions)")
            existing_cols = {row[1] for row in cursor.fetchall()}

            if "is_ai_assigned" not in existing_cols:
                con.execute("ALTER TABLE automation_transactions ADD COLUMN is_ai_assigned INTEGER DEFAULT 0")
            if "suggestion_status" not in existing_cols:
                con.execute("ALTER TABLE automation_transactions ADD COLUMN suggestion_status TEXT DEFAULT 'none'")
            if "suggestion_source" not in existing_cols:
                con.execute("ALTER TABLE automation_transactions ADD COLUMN suggestion_source TEXT DEFAULT 'none'")

            # Safe column migrations for automation_invoices (AI Invoice Intelligence & Verification)
            inv_cols = {row[1] for row in con.execute("PRAGMA table_info(automation_invoices)").fetchall()}
            inv_migrations = [
                ("doc_id", "TEXT DEFAULT ''"),
                ("source_pages_json", "TEXT DEFAULT '[]'"),
                ("invoice_seq", "INTEGER DEFAULT 1"),
                ("supplier_gstin", "TEXT DEFAULT ''"),
                ("buyer_gstin", "TEXT DEFAULT ''"),
                ("party_pan", "TEXT DEFAULT ''"),
                ("party_address", "TEXT DEFAULT ''"),
                ("party_state", "TEXT DEFAULT ''"),
                ("po_number", "TEXT DEFAULT ''"),
                ("reverse_charge", "INTEGER DEFAULT 0"),
                ("cess_total", "DECIMAL(15, 2) DEFAULT 0"),
                ("discount_total", "DECIMAL(15, 2) DEFAULT 0"),
                ("charges_json", "TEXT DEFAULT '[]'"),
                ("amount_in_words", "TEXT DEFAULT ''"),
                ("paid_amount", "DECIMAL(15, 2) DEFAULT 0"),
                ("balance_due", "DECIMAL(15, 2) DEFAULT 0"),
                ("original_extracted_json", "TEXT DEFAULT '{}'"),
                ("recalculated_json", "TEXT DEFAULT '{}'"),
                ("user_overrides_json", "TEXT DEFAULT '{}'"),
                ("field_status_json", "TEXT DEFAULT '{}'"),
                ("audit_history_json", "TEXT DEFAULT '[]'"),
                ("suggested_parties_json", "TEXT DEFAULT '[]'"),
                ("matching_meta_json", "TEXT DEFAULT '{}'"),
                ("narration", "TEXT DEFAULT ''"),
                ("review_status", "TEXT DEFAULT 'pending'"),
                ("reviewed_by", "TEXT DEFAULT ''"),
                ("reviewed_at", "TEXT DEFAULT ''"),
                ("extraction_source", "TEXT DEFAULT 'ocr_ai'"),
                ("extraction_status", "TEXT DEFAULT 'ok'"),
            ]
            for col_name, col_def in inv_migrations:
                if col_name not in inv_cols:
                    con.execute(f"ALTER TABLE automation_invoices ADD COLUMN {col_name} {col_def}")

            con.commit()
            logger.info("Automation tables and migrations initialized successfully.")
    except Exception as e:
        logger.error(f"Error initializing automation tables: {e}")
        raise


init_automation_db = init_automation_tables
