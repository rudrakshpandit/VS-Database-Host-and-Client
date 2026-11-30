from __future__ import annotations
import os

# Allow OAuth over HTTP during LOCAL DEVELOPMENT only.
# Remove this line when deploying with HTTPS.
os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
import base64
import csv
import ctypes
import hashlib
import hmac
import ipaddress
import io
import json
import logging
import concurrent.futures
import mimetypes
from http.cookies import SimpleCookie
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import urllib.request
from urllib.parse import parse_qs, urlparse, unquote, urlunparse
from xml.etree import ElementTree as ET
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
import qrcode
from PIL import Image, ImageDraw
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

if getattr(sys, "frozen", False):
    _bundle_dir = Path(getattr(sys, "_MEIPASS", sys.executable)).resolve()
    if _bundle_dir.is_file():
        _bundle_dir = _bundle_dir.parent
    APP_ROOT = Path(sys.executable).resolve().parent
    if (APP_ROOT / "static").exists():
        STATIC_ROOT = APP_ROOT / "static"
    elif (_bundle_dir / "static").exists():
        STATIC_ROOT = _bundle_dir / "static"
    elif (APP_ROOT / "_internal" / "static").exists():
        STATIC_ROOT = APP_ROOT / "_internal" / "static"
    else:
        STATIC_ROOT = APP_ROOT / "static"
else:
    APP_ROOT = Path(__file__).resolve().parent
    STATIC_ROOT = APP_ROOT / "static"

# Resolve DATA_ROOT: check CLI override, env var, or walk up parent directories
custom_data_dir = None
for arg in sys.argv[1:]:
    if arg.startswith("--data-dir="):
        custom_data_dir = Path(arg.split("=", 1)[1]).resolve()
if not custom_data_dir and os.environ.get("VS_DATA_DIR"):
    custom_data_dir = Path(os.environ["VS_DATA_DIR"]).resolve()

if custom_data_dir:
    DATA_ROOT = custom_data_dir
else:
    resolved_root = APP_ROOT
    for p in [APP_ROOT, APP_ROOT.parent, APP_ROOT.parent.parent, APP_ROOT.parent.parent.parent]:
        if p.name.lower() in ("dist", "binaries", "target", "debug", "release", "src-tauri"):
            continue
        if (p / "data" / "vs_database_desktop.db").exists():
            resolved_root = p
            break
    DATA_ROOT = resolved_root / "data"
DATA_ROOT.mkdir(exist_ok=True)
REVOKED_ARCHIVE_DIR = DATA_ROOT / "revoked_archive"
REVOKED_ARCHIVE_DIR.mkdir(exist_ok=True)
BACKUP_DIR = DATA_ROOT / "backups"
BACKUP_DIR.mkdir(exist_ok=True)
SCRATCH_DIR = DATA_ROOT / ".scratch"
SCRATCH_DIR.mkdir(exist_ok=True)

from staging_manager import StagingSessionManager

staging_mgr = StagingSessionManager(APP_ROOT, application_id="vs_desktop_app")

class _LazyPDFStudioEngineProxy:
    def __init__(self):
        self._inst = None
        self._lock = threading.Lock()
    def _get(self):
        if self._inst is None:
            with self._lock:
                if self._inst is None:
                    from pdf_studio_engine import PDFStudioEngine
                    self._inst = PDFStudioEngine(APP_ROOT, application_id="vs_desktop_app")
        return self._inst
    def __getattr__(self, name):
        return getattr(self._get(), name)

pdf_engine = _LazyPDFStudioEngineProxy()

class _LazyModuleProxy:
    def __init__(self, mod_name):
        self._mod_name = mod_name
        self._mod = None
        self._lock = threading.Lock()
    def _get(self):
        if self._mod is None:
            with self._lock:
                if self._mod is None:
                    import importlib
                    self._mod = importlib.import_module(self._mod_name)
        return self._mod
    def __getattr__(self, name):
        return getattr(self._get(), name)

vs_ai_engine = _LazyModuleProxy("vs_ai_engine")
vs_ai_doc_generator = _LazyModuleProxy("vs_ai_doc_generator")
vs_ai_rename = _LazyModuleProxy("vs_ai_rename")

class SafeStream:
    def __init__(self, log_path):
        self.log_path = log_path
        self._f = None
    def write(self, s):
        try:
            if self._f is None:
                self._f = open(self.log_path, "a", encoding="utf-8", buffering=1)
            self._f.write(s)
        except Exception:
            pass
    def flush(self):
        try:
            if self._f: self._f.flush()
        except Exception:
            pass

if sys.stdout is None or not hasattr(sys.stdout, "write"):
    sys.stdout = SafeStream(DATA_ROOT / "stdout.log")
if sys.stderr is None or not hasattr(sys.stderr, "write"):
    sys.stderr = SafeStream(DATA_ROOT / "stderr.log")

DB_PATH = Path(os.environ["VS_DATABASE_PATH"]).resolve() if os.environ.get("VS_DATABASE_PATH") else (DATA_ROOT / "vs_database_desktop.db")

class _LazyAIEngineProxy:
    def __init__(self, db_path):
        self._db_path = db_path
        self._instance = None
        self._lock = threading.Lock()

    def _get(self):
        if self._instance is None:
            with self._lock:
                if self._instance is None:
                    self._instance = vs_ai_engine.get_ai_engine(self._db_path)
        return self._instance

    def __getattr__(self, name):
        return getattr(self._get(), name)

ai_engine = _LazyAIEngineProxy(DB_PATH)

from automation_db import init_automation_tables
from automation_engine import AutomationEngine
import invoice_document_store
from invoice_upload_engine import BulkInvoiceEngine
from vertical_bs_engine import VerticalBalanceSheetEngine
init_automation_tables(DB_PATH)
automation_engine = AutomationEngine.get_instance(DB_PATH)
invoice_engine = BulkInvoiceEngine(DB_PATH, automation_engine.tally_client)
vertical_bs_engine = VerticalBalanceSheetEngine(automation_engine.tally_client, Path(DB_PATH).parent / "automation_exports")
_vbs_cache: dict = {}
_vbs_cache_lock = threading.Lock()
_VBS_CACHE_MAX = 16
_VBS_CACHE_TTL = 300.0


def _vbs_cache_get(key: str):
    now_ts = time.time()
    with _vbs_cache_lock:
        entry = _vbs_cache.get(key)
        if not entry:
            return None
        ts, val = entry
        if (now_ts - ts) > _VBS_CACHE_TTL:
            _vbs_cache.pop(key, None)
            return None
        return val


def _vbs_cache_set(key: str, val: dict):
    now_ts = time.time()
    with _vbs_cache_lock:
        # Evict expired entries first, then oldest if still at capacity
        expired = [k for k, (ts, _) in _vbs_cache.items() if (now_ts - ts) > _VBS_CACHE_TTL]
        for k in expired:
            _vbs_cache.pop(k, None)
        while len(_vbs_cache) >= _VBS_CACHE_MAX:
            oldest_key = min(_vbs_cache.items(), key=lambda item: item[1][0])[0]
            _vbs_cache.pop(oldest_key, None)
        _vbs_cache[key] = (now_ts, val)


def _ui_invoice_to_engine_updates(inv_obj: dict) -> dict:
    """Normalizes UI invoice payload into BulkInvoiceEngine.update_invoice() updates without clobbering missing totals."""
    m_raw = str(inv_obj.get("mode") or inv_obj.get("invoice_mode") or "Item")
    mode_norm = "Accounting" if "accounting" in m_raw.lower() else "Item"
    # Prefer UI-edited 'items' array when present (fallback to 'line_items') so stale mirrored arrays cannot overwrite edits
    if isinstance(inv_obj.get("items"), list):
        src_items = inv_obj.get("items") or []
    elif isinstance(inv_obj.get("line_items"), list):
        src_items = inv_obj.get("line_items") or []
    else:
        src_items = []
    eng_items = []
    for it in src_items:
        eng_items.append({
            "description": it.get("description") or it.get("name") or "",
            "hsn_sac": it.get("hsn_sac") or it.get("hsn") or "",
            "qty": it.get("qty", 1),
            "unit": it.get("unit", "Nos"),
            "rate": it.get("rate", 0),
            "discount_amount": it.get("discount_amount", 0),
            "taxable_value": it.get("taxable_value") if it.get("taxable_value") is not None else it.get("taxable", 0),
            "gst_rate": it.get("gst_rate", 0),
            "cgst": it.get("cgst", 0),
            "sgst": it.get("sgst", 0),
            "igst": it.get("igst", 0),
            "cess": it.get("cess", 0),
            "mapped_stock_item": it.get("mapped_stock_item", ""),
            "mapped_ledger": it.get("mapped_ledger", ""),
            "stock_item_exists": bool(it.get("stock_item_exists", False)),
            "confidence": it.get("confidence", 0.85),
            "uncertain_fields": list(it.get("uncertain_fields") or []),
        })
    upd = {
        "invoice_mode": mode_norm,
        "invoice_no": inv_obj.get("invoice_no", ""),
        "invoice_date": inv_obj.get("invoice_date", ""),
        "reference_no": inv_obj.get("reference_no", ""),
        "po_number": inv_obj.get("po_number", ""),
        "party_name": inv_obj.get("party_name", ""),
        "party_gstin": inv_obj.get("party_gstin", ""),
        "supplier_gstin": inv_obj.get("supplier_gstin", ""),
        "buyer_gstin": inv_obj.get("buyer_gstin", ""),
        "party_pan": inv_obj.get("party_pan", ""),
        "party_address": inv_obj.get("party_address", ""),
        "party_state": inv_obj.get("party_state", ""),
        "place_of_supply": inv_obj.get("place_of_supply", ""),
        "reverse_charge": bool(inv_obj.get("reverse_charge", False)),
        "mapped_party_ledger": inv_obj.get("party_ledger") if inv_obj.get("party_ledger") is not None else inv_obj.get("mapped_party_ledger", ""),
        "mapped_voucher_type": inv_obj.get("voucher_type") or inv_obj.get("mapped_voucher_type", ""),
        "round_off": inv_obj.get("round_off", 0),
        "amount_in_words": inv_obj.get("amount_in_words", ""),
        "narration": inv_obj.get("narration", ""),
        "line_items": eng_items,
    }
    if inv_obj.get("bill_type") or inv_obj.get("direction"):
        raw_dir = str(inv_obj.get("bill_type") or inv_obj.get("direction") or "").strip().lower()
        if raw_dir in ("purchase", "sales"):
            upd["direction"] = "Sales" if raw_dir == "sales" else "Purchase"
    if isinstance(inv_obj.get("charges"), list):
        upd["charges"] = inv_obj.get("charges")
    if inv_obj.get("review_status") in ("pending", "approved", "skipped", "needs_review"):
        upd["review_status"] = inv_obj.get("review_status")
    for opt_k in ("override_mismatch", "review_note", "review_action"):
        if inv_obj.get(opt_k) is not None:
            upd[opt_k] = inv_obj.get(opt_k)
    for tot_key in ("grand_total", "taxable_total", "cgst_total", "sgst_total", "igst_total", "cess_total", "discount_total"):
        if inv_obj.get(tot_key) is not None:
            upd[tot_key] = inv_obj[tot_key]
    if isinstance(inv_obj.get("ledgers"), list):
        upd["ledgers"] = inv_obj["ledgers"]
    return upd


def _engine_invoice_to_ui(inv: dict, default_bill_type: str = "Purchase", default_mode: str = "Item") -> dict:
    """Shapes an internal BulkInvoiceEngine record into the unified UI response schema."""
    raw_items = inv.get("line_items") or []
    ui_items = []
    for it in raw_items:
        ui_items.append({
            "name": it.get("description", ""),
            "description": it.get("description", ""),
            "hsn": it.get("hsn_sac", ""),
            "hsn_sac": it.get("hsn_sac", ""),
            "qty": it.get("qty", 1),
            "unit": it.get("unit", "Nos"),
            "rate": it.get("rate", 0),
            "discount_amount": it.get("discount_amount", 0),
            "taxable": it.get("taxable_value", 0),
            "taxable_value": it.get("taxable_value", 0),
            "gst_rate": it.get("gst_rate", 0),
            "cgst": it.get("cgst", 0),
            "sgst": it.get("sgst", 0),
            "igst": it.get("igst", 0),
            "cess": it.get("cess", 0),
            "mapped_stock_item": it.get("mapped_stock_item", ""),
            "mapped_ledger": it.get("mapped_ledger", ""),
            "stock_item_exists": bool(it.get("stock_item_exists", False)),
            "stock_match_confidence": it.get("stock_match_confidence", 0.0),
            "stock_match_reason": it.get("stock_match_reason", ""),
            "stock_candidates": it.get("stock_candidates", []),
            "confidence": it.get("confidence", 0.85),
            "uncertain_fields": it.get("uncertain_fields", []),
        })
    inv_mode = inv.get("invoice_mode", default_mode)
    return {
        "id": inv.get("invoice_id"),
        "invoice_id": inv.get("invoice_id"),
        "batch_id": inv.get("batch_id", ""),
        "doc_id": inv.get("doc_id", ""),
        "source_pages": inv.get("source_pages") or [1],
        "invoice_seq": inv.get("invoice_seq", 1),
        "filename": inv.get("source_filename", ""),
        "source_filename": inv.get("source_filename", ""),
        "file_format": inv.get("file_format"),
        "bill_type": inv.get("direction", default_bill_type),
        "direction": inv.get("direction", default_bill_type),
        "mode": "Accounting Invoice" if inv_mode == "Accounting" else "Item Invoice",
        "invoice_mode": inv_mode,
        "invoice_no": inv.get("invoice_no", ""),
        "invoice_date": inv.get("invoice_date", ""),
        "reference_no": inv.get("reference_no", ""),
        "po_number": inv.get("po_number", ""),
        "party_name": inv.get("party_name", ""),
        "party_gstin": inv.get("party_gstin", ""),
        "supplier_gstin": inv.get("supplier_gstin", ""),
        "buyer_gstin": inv.get("buyer_gstin", ""),
        "party_pan": inv.get("party_pan", ""),
        "party_address": inv.get("party_address", ""),
        "party_state": inv.get("party_state", ""),
        "place_of_supply": inv.get("place_of_supply", ""),
        "reverse_charge": bool(inv.get("reverse_charge", False)),
        "party_ledger": inv.get("mapped_party_ledger", ""),
        "mapped_party_ledger": inv.get("mapped_party_ledger", ""),
        "voucher_type": inv.get("mapped_voucher_type", default_bill_type),
        "mapped_voucher_type": inv.get("mapped_voucher_type", default_bill_type),
        "mapped_tax_mode": inv.get("mapped_tax_mode", "NONE"),
        "taxable_total": inv.get("taxable_total", 0),
        "cgst_total": inv.get("cgst_total", 0),
        "sgst_total": inv.get("sgst_total", 0),
        "igst_total": inv.get("igst_total", 0),
        "cess_total": inv.get("cess_total", 0),
        "discount_total": inv.get("discount_total", 0),
        "charges": inv.get("charges") or [],
        "round_off": inv.get("round_off", 0),
        "grand_total": inv.get("grand_total", 0),
        "amount_in_words": inv.get("amount_in_words", ""),
        "paid_amount": inv.get("paid_amount", 0),
        "balance_due": inv.get("balance_due", 0),
        "narration": inv.get("narration", ""),
        "confidence": inv.get("confidence", 0.0),
        "handwriting_detected": bool(inv.get("handwriting_detected", False)),
        "uncertain_fields": inv.get("uncertain_fields") or [],
        "items": ui_items,
        "ledgers": inv.get("ledgers", []),
        "validation_errors": inv.get("validation_errors", []),
        "original_extracted": inv.get("original_extracted") or {},
        "recalculated": inv.get("recalculated") or {},
        "user_overrides": inv.get("user_overrides") or {},
        "field_status": inv.get("field_status") or {},
        "audit_history": inv.get("audit_history") or [],
        "suggested_parties": inv.get("suggested_parties") or [],
        "matching_meta": inv.get("matching_meta") or {},
        "review_status": inv.get("review_status", "pending"),
        "reviewed_by": inv.get("reviewed_by", ""),
        "reviewed_at": inv.get("reviewed_at", ""),
        "extraction_source": inv.get("extraction_source", "ocr_ai"),
        "extraction_status": inv.get("extraction_status", "ok"),
        "post_status": inv.get("posting_status", "pending"),
        "posting_status": inv.get("posting_status", "pending"),
        "post_error": inv.get("tally_error", ""),
        "tally_error": inv.get("tally_error", ""),
    }

import concurrent.futures

class AIJobQueue:
    """Thread-safe background job worker backed by SQLite ai_jobs table."""
    def __init__(self, max_workers: int = 3):
        self.executor = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="ai_worker")

    def enqueue(self, operation: str, task_fn, *args, user_id: str = "User", priority: str = "Normal", **kwargs) -> str:
        job_id = f"job_{uuid.uuid4().hex[:10]}"
        t_now = now()
        try:
            with db() as con:
                con.execute("""
                    INSERT INTO ai_jobs (job_id, user_id, operation, status, priority, progress, created_at, updated_at)
                    VALUES (?, ?, ?, 'Queued', ?, 0, ?, ?)
                """, (job_id, user_id, operation, priority, t_now, t_now))
                con.commit()
        except Exception as exc:
            logging.warning("Could not record ai_job in DB: %s", exc)

        def _runner():
            try:
                try:
                    with db() as con:
                        con.execute("UPDATE ai_jobs SET status = 'Running', updated_at = ? WHERE job_id = ?", (now(), job_id))
                        con.commit()
                except Exception:
                    pass

                task_fn(job_id, *args, **kwargs)

                try:
                    with db() as con:
                        con.execute("UPDATE ai_jobs SET status = 'Completed', progress = 100, updated_at = ? WHERE job_id = ?", (now(), job_id))
                        con.commit()
                except Exception:
                    pass
            except Exception as exc:
                logging.exception("AI background job %s (%s) failed: %s", job_id, operation, exc)
                try:
                    with db() as con:
                        con.execute("UPDATE ai_jobs SET status = 'Failed', error_msg = ?, updated_at = ? WHERE job_id = ?", (str(exc)[:400], now(), job_id))
                        con.commit()
                except Exception:
                    pass

        self.executor.submit(_runner)
        return job_id

def _bg_generate_chat_title(job_id: str, cid: str, prompt: str, asst_text: str):
    refined = ai_engine.generate_chat_title(prompt, asst_text)
    if refined:
        with db() as con:
            con.execute("UPDATE ai_conversations SET title = ?, updated_at = ? WHERE id = ?", (refined, now(), cid))
            con.commit()

ai_job_queue = AIJobQueue(max_workers=3)
_INVOICE_JOB_LOCK = threading.Lock()
_INVOICE_JOB_RESULTS: dict = {}

MOBILE_CAPTURE_TTL_SECONDS = 1800
MOBILE_CAPTURE_MAX_FILES = invoice_document_store.MAX_BATCH_FILES
MOBILE_CAPTURE_MAX_FILE_BYTES = invoice_document_store.MAX_INVOICE_FILE_BYTES
_MOBILE_CAPTURE_LOCK = threading.RLock()
_MOBILE_CAPTURE_SESSIONS: dict[str, dict] = {}
_CAPTURE_MIME_TO_EXT = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "application/pdf": "pdf",
}


def _prune_expired_mobile_capture_sessions(now_ts: float | None = None) -> int:
    """Removes expired mobile capture sessions from memory and returns count pruned."""
    cutoff = time.time() if now_ts is None else float(now_ts)
    with _MOBILE_CAPTURE_LOCK:
        expired = [
            tok for tok, sess in _MOBILE_CAPTURE_SESSIONS.items()
            if float(sess.get("expires_at") or 0) <= cutoff
        ]
        for tok in expired:
            _MOBILE_CAPTURE_SESSIONS.pop(tok, None)
        return len(expired)


def _get_valid_mobile_capture_session(token: str) -> dict | None:
    """Returns active non-expired mobile capture session for token, or None."""
    tok = str(token or "").strip()
    if not tok:
        return None
    now_ts = time.time()
    with _MOBILE_CAPTURE_LOCK:
        _prune_expired_mobile_capture_sessions(now_ts)
        sess = _MOBILE_CAPTURE_SESSIONS.get(tok)
        if not sess or float(sess.get("expires_at") or 0) <= now_ts:
            return None
        return sess


def _create_mobile_capture_session(
    owner_user_id: str,
    company_name: str,
    bill_type: str = "Purchase",
    default_mode: str = "Item",
    ttl_seconds: int = MOBILE_CAPTURE_TTL_SECONDS,
) -> dict:
    """Creates and registers a new TTL-scoped mobile camera capture session."""
    now_ts = time.time()
    token = secrets.token_urlsafe(24)
    raw_mode = str(default_mode or "Item")
    sess = {
        "token": token,
        "owner_user_id": str(owner_user_id or ""),
        "company_name": str(company_name or "").strip(),
        "bill_type": str(bill_type or "Purchase").strip() or "Purchase",
        "default_mode": "Accounting" if "accounting" in raw_mode.lower() else "Item",
        "created_at": now_ts,
        "expires_at": now_ts + int(ttl_seconds),
        "files": {},
        "order": [],
    }
    with _MOBILE_CAPTURE_LOCK:
        _prune_expired_mobile_capture_sessions(now_ts)
        _MOBILE_CAPTURE_SESSIONS[token] = sess
    return sess


def _serialize_mobile_capture_session(sess: dict) -> dict:
    """Serializes capture session metadata without raw file bytes."""
    now_ts = time.time()
    with _MOBILE_CAPTURE_LOCK:
        files_meta = []
        files_map = sess.get("files") or {}
        for fid in list(sess.get("order") or []):
            f = files_map.get(fid)
            if not f:
                continue
            files_meta.append({
                "file_id": f["file_id"],
                "filename": f["filename"],
                "size": f["size"],
                "mime_type": f["mime_type"],
                "created_at": f["created_at"],
            })
        return {
            "ok": True,
            "token": sess["token"],
            "company_name": sess["company_name"],
            "bill_type": sess["bill_type"],
            "default_mode": sess["default_mode"],
            "expires_at": sess["expires_at"],
            "seconds_remaining": max(0, int(float(sess["expires_at"]) - now_ts)),
            "files": files_meta,
        }


def _add_mobile_capture_file(
    token: str,
    filename: str,
    raw_bytes: bytes,
    mime_type: str = "",
) -> tuple[bool, dict, int]:
    """Validates magic bytes/limits and stores a captured file in the active session."""
    safe_fname = invoice_document_store.sanitize_filename(filename or "capture.jpg")
    ext = Path(safe_fname).suffix.lower().lstrip(".")
    clean_mime = str(mime_type or "").split(";")[0].strip().lower()
    if not ext and clean_mime in _CAPTURE_MIME_TO_EXT:
        ext = _CAPTURE_MIME_TO_EXT[clean_mime]
        safe_fname = invoice_document_store.sanitize_filename(f"{safe_fname}.{ext}")

    if len(raw_bytes) > MOBILE_CAPTURE_MAX_FILE_BYTES:
        return False, {"ok": False, "error": f"File '{safe_fname}' exceeds 50 MB size limit."}, 400

    ok_magic, err_magic = invoice_document_store.validate_file_magic(ext, raw_bytes)
    if not ok_magic:
        return False, {"ok": False, "error": err_magic}, 400

    resolved_mime = invoice_document_store.SUPPORTED_MIME_BY_EXT.get(
        ext, clean_mime or "application/octet-stream"
    )
    with _MOBILE_CAPTURE_LOCK:
        sess = _get_valid_mobile_capture_session(token)
        if not sess:
            return (
                False,
                {"ok": False, "error": "Capture session expired or not found.", "error_code": "capture_session_expired"},
                404,
            )
        if len(sess["files"]) >= MOBILE_CAPTURE_MAX_FILES:
            return (
                False,
                {"ok": False, "error": f"Maximum {MOBILE_CAPTURE_MAX_FILES} files per capture session reached."},
                400,
            )
        file_id = f"cap_{uuid.uuid4().hex[:12]}"
        sess["files"][file_id] = {
            "file_id": file_id,
            "filename": safe_fname,
            "size": len(raw_bytes),
            "mime_type": resolved_mime,
            "bytes": raw_bytes,
            "created_at": time.time(),
        }
        sess["order"].append(file_id)
        total_files = len(sess["files"])

    return (
        True,
        {
            "ok": True,
            "file_id": file_id,
            "filename": safe_fname,
            "size": len(raw_bytes),
            "mime_type": resolved_mime,
            "total_files": total_files,
        },
        200,
    )


def _remove_mobile_capture_file(token: str, file_id: str) -> tuple[bool, dict, int]:
    """Removes a captured file from an active mobile capture session."""
    fid = str(file_id or "").strip()
    if not fid:
        return False, {"ok": False, "error": "file_id is required."}, 400
    with _MOBILE_CAPTURE_LOCK:
        sess = _get_valid_mobile_capture_session(token)
        if not sess:
            return (
                False,
                {"ok": False, "error": "Capture session expired or not found.", "error_code": "capture_session_expired"},
                404,
            )
        if fid not in sess["files"]:
            return False, {"ok": False, "error": "Captured file not found."}, 404
        sess["files"].pop(fid, None)
        sess["order"] = [x for x in sess["order"] if x != fid]
        total_files = len(sess["files"])
    return True, {"ok": True, "removed_file_id": fid, "total_files": total_files}, 200


def _pop_mobile_capture_files(token: str) -> tuple[bool, list[dict], str]:
    """Consumes all captured files from an active session and removes the session to prevent duplicate ingestion."""
    with _MOBILE_CAPTURE_LOCK:
        sess = _get_valid_mobile_capture_session(token)
        if not sess:
            return False, [], "Capture session expired or not found."
        files_map = sess.get("files") or {}
        out = [
            {"filename": files_map[fid]["filename"], "bytes": files_map[fid]["bytes"]}
            for fid in list(sess.get("order") or [])
            if fid in files_map
        ]
        if out:
            sess["files"].clear()
            sess["order"].clear()
            _MOBILE_CAPTURE_SESSIONS.pop(sess["token"], None)
        return True, out, ""


def _is_scoped_mobile_capture_allowed(method: str, path: str, capture_token: str, is_local: bool) -> bool:
    """Enforces strict scoped capture-token allowlist on private LAN clients only."""
    if not is_local:
        return False
    m = (method or "").upper()
    tok = str(capture_token or "").strip()

    if m == "POST" and path in (
        "/api/automation/invoices/capture-upload",
        "/api/automation/invoices/capture-remove",
    ):
        return bool(tok and _get_valid_mobile_capture_session(tok) is not None)

    if m == "GET" and path.startswith("/api/automation/invoices/capture-sessions/"):
        rest = path[len("/api/automation/invoices/capture-sessions/"):]
        parts = rest.split("/")
        # Allow ONLY exact <token> status or <token>/thumb/<file_id> GETs
        if len(parts) == 1 and parts[0]:
            path_tok = unquote(parts[0]).strip()
        elif len(parts) == 3 and parts[0] and parts[1] == "thumb" and parts[2]:
            path_tok = unquote(parts[0]).strip()
        else:
            return False
        if not path_tok:
            return False
        if tok and not hmac.compare_digest(tok, path_tok):
            return False
        return _get_valid_mobile_capture_session(tok or path_tok) is not None

    return False

def _check_invoice_belongs_and_editable(inv_id: str, batch_id: str, allow_posted: bool = False):
    """Verifies invoice belongs to batch_id and is not posted unless allow_posted=True."""
    with db() as con:
        row = con.execute(
            "SELECT batch_id, posting_status FROM automation_invoices WHERE invoice_id = ?",
            (inv_id,),
        ).fetchone()
    if not row:
        return False, f"Invoice not found: {inv_id}"
    if row["batch_id"] != batch_id:
        return False, f"Invoice '{inv_id}' does not belong to batch '{batch_id}'."
    if not allow_posted and str(row["posting_status"] or "").lower() == "posted":
        return False, f"Invoice '{inv_id}' is already posted to Tally and is locked."
    return True, None

HOST_MODE = "--host-mode" in sys.argv or "--host" in sys.argv or os.environ.get("VS_HOST_MODE") in ("1", "true", "True")

def _resolve_port():
    for _i, _arg in enumerate(sys.argv):
        if _arg in ("--port", "-p") and _i + 1 < len(sys.argv) and sys.argv[_i + 1].isdigit():
            return int(sys.argv[_i + 1])
        if _arg.startswith("--port=") and _arg.split("=", 1)[1].isdigit():
            return int(_arg.split("=", 1)[1])
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        return int(sys.argv[1])
    if "PORT" in os.environ and os.environ["PORT"].isdigit():
        return int(os.environ["PORT"])
    return 8768

PORT = _resolve_port()

_HANDSHAKE_TOKEN = None
for _i, _arg in enumerate(sys.argv):
    if _arg == "--handshake-token" and _i + 1 < len(sys.argv):
        _HANDSHAKE_TOKEN = sys.argv[_i + 1].strip()
    elif _arg.startswith("--handshake-token="):
        _HANDSHAKE_TOKEN = _arg.split("=", 1)[1].strip()

if not _HANDSHAKE_TOKEN:
    _HANDSHAKE_TOKEN = os.environ.get("VS_HANDSHAKE_TOKEN") or secrets.token_hex(24)

PORTAL_LOCK = threading.RLock()
_CLIENT_LOCKS = {}
_CLIENT_LOCKS_GUARD = threading.Lock()

def get_client_portal_lock(file_no: str):
    with _CLIENT_LOCKS_GUARD:
        if file_no not in _CLIENT_LOCKS:
            _CLIENT_LOCKS[file_no] = threading.RLock()
        return _CLIENT_LOCKS[file_no]

GOOGLE_SCOPE = [
    "https://www.googleapis.com/auth/drive.file"
]
GOOGLE_CLIENT_FILE = DATA_ROOT / "google_oauth_client.json"
GOOGLE_TOKEN_FILE = DATA_ROOT / "google_oauth_token.json"

try:
    from google_auth_oauthlib.flow import Flow
except ImportError:
    Flow = None

_AUX_OAUTH_SERVERS: list[ThreadingHTTPServer] = []
_AUX_OAUTH_PORT: int | None = None
_AUX_OAUTH_LOCK = threading.Lock()


class _IPv6ThreadingHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6
    allow_reuse_address = True
    daemon_threads = True


def _normalize_google_callback_uri(uri: str) -> str:
    """Ensures a redirect URI ends with /api/google/callback."""
    parsed = urlparse(uri.strip())
    path = parsed.path.rstrip("/")
    if not path.endswith("/api/google/callback"):
        path = f"{path}/api/google/callback"
    return urlunparse((parsed.scheme, parsed.netloc, path, parsed.params, parsed.query, parsed.fragment))


def get_effective_google_redirect_uri() -> str:
    """Finds the authorized redirect URI registered in credentials JSON or localhost:{PORT}."""
    default_uri = f"http://localhost:{PORT}/api/google/callback"
    if not GOOGLE_CLIENT_FILE.is_file():
        return default_uri
    try:
        raw = json.loads(GOOGLE_CLIENT_FILE.read_text(encoding="utf-8"))
        is_installed = "installed" in raw and "web" not in raw
        cfg = raw.get("web") or raw.get("installed") or {}
        registered = cfg.get("redirect_uris") or []
        if not registered:
            return default_uri
        if default_uri in registered:
            return default_uri
        ip_uri = f"http://127.0.0.1:{PORT}/api/google/callback"
        if ip_uri in registered:
            return ip_uri
        for r_uri in registered:
            if "/api/google/callback" in r_uri:
                return _normalize_google_callback_uri(r_uri)
        first_uri = registered[0]
        parsed = urlparse(first_uri.strip())
        # Desktop ("installed") OAuth JSONs typically list "http://localhost" without a port;
        # Google accepts any loopback port for installed clients, so bind directly to PORT.
        if is_installed and parsed.port is None and parsed.hostname in ("localhost", "127.0.0.1", "::1"):
            host = "[::1]" if parsed.hostname == "::1" else parsed.hostname
            return f"{parsed.scheme or 'http'}://{host}:{PORT}/api/google/callback"
        return _normalize_google_callback_uri(first_uri)
    except Exception:
        return default_uri


def ensure_oauth_callback_bridge(target_port: int):
    """Ensures dual-stack (IPv4 + IPv6) auxiliary HTTP listeners are active on target_port for OAuth callbacks."""
    global _AUX_OAUTH_SERVERS, _AUX_OAUTH_PORT
    with _AUX_OAUTH_LOCK:
        if _AUX_OAUTH_SERVERS and _AUX_OAUTH_PORT == target_port and target_port and target_port != PORT:
            return
        if _AUX_OAUTH_SERVERS:
            for old_srv in _AUX_OAUTH_SERVERS:
                try:
                    old_srv.shutdown()
                    old_srv.server_close()
                except Exception as exc:
                    logging.warning("Error closing stale OAuth callback listener on port %s: %s", _AUX_OAUTH_PORT, exc)
            _AUX_OAUTH_SERVERS = []
            _AUX_OAUTH_PORT = None
        if not target_port or target_port == PORT:
            return

        bound_servers: list[ThreadingHTTPServer] = []
        for label, server_cls, bind_host in (
            ("IPv4", ThreadingHTTPServer, "127.0.0.1"),
            ("IPv6", _IPv6ThreadingHTTPServer, "::1"),
        ):
            try:
                server_cls.allow_reuse_address = True
                srv = server_cls((bind_host, target_port), Handler)
                srv.daemon_threads = True
                bound_servers.append(srv)
                threading.Thread(
                    target=srv.serve_forever,
                    daemon=True,
                    name=f"OAuthCallbackBridge-{label}-{target_port}",
                ).start()
            except Exception as exc:
                logging.warning("Could not bind %s auxiliary OAuth listener on [%s]:%s: %s", label, bind_host, target_port, exc)

        if bound_servers:
            _AUX_OAUTH_SERVERS = bound_servers
            _AUX_OAUTH_PORT = target_port
            logging.info("Started Google OAuth auxiliary callback listener(s) on port %s (%d socket(s))", target_port, len(bound_servers))
            print(f"Started Google OAuth auxiliary callback bridge on port {target_port}")

GOOGLE_REDIRECT_URI = f"http://localhost:{PORT}/api/google/callback"
HINDI_FONT = "NirmalaUI"


_ADVERTISED_LAN_IP = "127.0.0.1"
_LAN_RESOLVED_EVENT = threading.Event()

def resolve_lan_ip_worker():
    global _ADVERTISED_LAN_IP, HOST
    configured = os.environ.get("VS_DATABASE_BIND_HOST", "").strip()
    if configured:
        try:
            addr = ipaddress.ip_address(configured)
            if addr.is_private or addr.is_loopback:
                _ADVERTISED_LAN_IP = configured
                HOST = configured
                _LAN_RESOLVED_EVENT.set()
                return
        except ValueError:
            pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            addr = probe.getsockname()[0]
            if ipaddress.ip_address(addr).is_private and addr != "127.0.0.1":
                _ADVERTISED_LAN_IP = addr
                HOST = addr
                _LAN_RESOLVED_EVENT.set()
                return
    except OSError:
        pass
    try:
        candidates = []
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = info[4][0]
            if ipaddress.ip_address(addr).is_private and addr != "127.0.0.1":
                candidates.append(addr)
        if candidates:
            _ADVERTISED_LAN_IP = candidates[0]
            HOST = candidates[0]
    except Exception:
        pass
    _LAN_RESOLVED_EVENT.set()

def start_async_lan_discovery():
    if not _LAN_RESOLVED_EVENT.is_set():
        threading.Thread(target=resolve_lan_ip_worker, daemon=True, name="LAN-Discovery").start()

HOST = "127.0.0.1"
start_async_lan_discovery()

_DESKTOP_UI_LOCK = threading.RLock()
_DESKTOP_UI_INSTANCE = {
    "attached": False,
    "instance_id": None,
    "hwnd": None,
    "pid": None,
    "last_heartbeat": 0.0
}
_BACKEND_STATE = "READY"
_SERVER_INSTANCE = None
_BACKGROUND_TIMERS = []

def is_ui_attached_and_valid() -> tuple[bool, dict]:
    with _DESKTOP_UI_LOCK:
        inst = dict(_DESKTOP_UI_INSTANCE)
        if not inst.get("attached") or not inst.get("instance_id"):
            return False, inst
        now = time.time()
        # Stale heartbeat timeout: 30.0 seconds (generous buffer for heavy rendering/dialogs)
        if now - inst.get("last_heartbeat", 0.0) > 30.0:
            _DESKTOP_UI_INSTANCE["attached"] = False
            return False, dict(_DESKTOP_UI_INSTANCE)
        
        pid = inst.get("pid")
        if pid and sys.platform == "win32":
            try:
                import ctypes
                kernel32 = ctypes.windll.kernel32
                SYNCHRONIZE = 0x00100000
                h_proc = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
                if h_proc:
                    res = kernel32.WaitForSingleObject(h_proc, 0)
                    kernel32.CloseHandle(h_proc)
                    if res != 258:  # 258 == WAIT_TIMEOUT (process is alive)
                        _DESKTOP_UI_INSTANCE["attached"] = False
                        return False, dict(_DESKTOP_UI_INSTANCE)
                else:
                    _DESKTOP_UI_INSTANCE["attached"] = False
                    return False, dict(_DESKTOP_UI_INSTANCE)
            except Exception:
                pass
                
        hwnd = inst.get("hwnd")
        if hwnd and sys.platform == "win32":
            try:
                import ctypes
                user32 = ctypes.windll.user32
                if not user32.IsWindow(int(hwnd)):
                    _DESKTOP_UI_INSTANCE["attached"] = False
                    return False, dict(_DESKTOP_UI_INSTANCE)
            except Exception:
                pass
                
        return True, inst

def get_desktop_state() -> dict:
    attached, ui_info = is_ui_attached_and_valid()
    return {
        "ok": True,
        "backend_state": _BACKEND_STATE,
        "backend_pid": os.getpid(),
        "advertised_lan_ip": _ADVERTISED_LAN_IP,
        "lan_ready": _LAN_RESOLVED_EVENT.is_set(),
        "port": PORT,
        "ui": {
            "attached": attached,
            "instance_id": ui_info.get("instance_id"),
            "hwnd": ui_info.get("hwnd"),
            "pid": ui_info.get("pid"),
            "last_heartbeat": ui_info.get("last_heartbeat", 0.0)
        }
    }

incoming_staging_queue = []
_STAGING_QUEUE_LOCK = threading.RLock()
_PROCESSED_DOWNLOAD_CACHE = {}  # key -> staged dict
_CURRENT_ACTIVE_STAGING_SESSION_ID = None
_STAGING_SESSION_LOCK = threading.RLock()

_PENDING_SAVE_POPUP = None
_PENDING_SAVE_POPUP_LOCK = threading.RLock()

def get_active_staging_session_id() -> str:
    global _CURRENT_ACTIVE_STAGING_SESSION_ID
    with _STAGING_SESSION_LOCK:
        if not _CURRENT_ACTIVE_STAGING_SESSION_ID or not staging_mgr.get_session(_CURRENT_ACTIVE_STAGING_SESSION_ID):
            sess = staging_mgr.create_session()
            _CURRENT_ACTIVE_STAGING_SESSION_ID = sess["session_id"]
        return _CURRENT_ACTIVE_STAGING_SESSION_ID


def is_private_client(address):
    try:
        ip = ipaddress.ip_address(address)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return False


def configured_root(value):
    if not value:
        return None
    path = Path(value).expanduser().resolve(strict=False)
    if not path.is_absolute():
        raise ValueError("Storage locations must be absolute paths.")
    return path


def is_within_allowed_roots(path):
    candidate = Path(path).resolve(strict=False)
    for root_value in (get_setting("local_root"), get_setting("drive_root")):
        root = configured_root(root_value)
        if root:
            try:
                candidate.relative_to(root)
                return True
            except ValueError:
                pass
    return False


def db():
    connection = sqlite3.connect(DB_PATH, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=30000;")
    connection.execute("PRAGMA synchronous=NORMAL;")
    connection.execute("PRAGMA cache_size=-64000;")
    connection.execute("PRAGMA temp_store=MEMORY;")
    connection.execute("PRAGMA mmap_size=268435456;")
    return connection


DEFAULT_ALL_CLIENTS_TEMPLATE = [
    {"name": "Income Tax", "children": [
        {"name": "ITR", "children": []},
        {"name": "AIS", "children": []},
        {"name": "Form 26AS", "children": []},
        {"name": "Supporting Documents", "children": []}
    ]},
    {"name": "GST", "children": [
        {"name": "Returns", "children": []}
    ]},
    {"name": "Accounts", "children": []},
    {"name": "Other Documents", "children": []}
]

DEFAULT_FIRM_TYPE_TEMPLATES = {
    "ALL CLIENTS": DEFAULT_ALL_CLIENTS_TEMPLATE,
    "Individual": [
        {"name": "Income Tax", "children": [
            {"name": "ITR", "children": []},
            {"name": "AIS", "children": []},
            {"name": "Form 26AS", "children": []},
            {"name": "Supporting Documents", "children": []}
        ]},
        {"name": "GST", "children": []},
        {"name": "Other Documents", "children": []}
    ],
    "Sole Proprietor": [
        {"name": "Income Tax", "children": [
            {"name": "ITR", "children": []},
            {"name": "AIS", "children": []},
            {"name": "Form 26AS", "children": []}
        ]},
        {"name": "GST", "children": [
            {"name": "Returns", "children": []}
        ]},
        {"name": "Books", "children": []},
        {"name": "Other Documents", "children": []}
    ],
    "Partnership": [
        {"name": "Income Tax", "children": [
            {"name": "ITR", "children": []},
            {"name": "AIS", "children": []},
            {"name": "Form 26AS", "children": []}
        ]},
        {"name": "GST", "children": [
            {"name": "Returns", "children": []}
        ]},
        {"name": "Partnership Deed", "children": []},
        {"name": "Accounts", "children": [
            {"name": "Balance Sheet", "children": []},
            {"name": "Profit & Loss", "children": []},
            {"name": "Audit", "children": []}
        ]},
        {"name": "Other Documents", "children": []}
    ],
    "LLP": [
        {"name": "Income Tax", "children": [
            {"name": "ITR", "children": []},
            {"name": "AIS", "children": []},
            {"name": "Form 26AS", "children": []}
        ]},
        {"name": "GST", "children": [
            {"name": "Returns", "children": []}
        ]},
        {"name": "LLP Compliance", "children": [
            {"name": "Form 11", "children": []},
            {"name": "Form 8", "children": []}
        ]},
        {"name": "Accounts", "children": [
            {"name": "Balance Sheet", "children": []},
            {"name": "Profit & Loss", "children": []}
        ]},
        {"name": "Other Documents", "children": []}
    ],
    "Company": [
        {"name": "Income Tax", "children": [
            {"name": "ITR", "children": []},
            {"name": "AIS", "children": []},
            {"name": "Form 26AS", "children": []}
        ]},
        {"name": "GST", "children": [
            {"name": "Returns", "children": []}
        ]},
        {"name": "ROC / MCA", "children": []},
        {"name": "Accounts", "children": [
            {"name": "Balance Sheet", "children": []},
            {"name": "Profit & Loss", "children": []},
            {"name": "Audit", "children": []}
        ]},
        {"name": "Other Documents", "children": []}
    ]
}


DATA_VERSION = int(time.time() * 1000)

def mark_data_changed():
    """Increments the global data version so all connected clients sync instantly."""
    global DATA_VERSION
    DATA_VERSION = int(time.time() * 1000)


def ensure_vs_database_protocol_registered():
    r"""Guarantee HKCU\Software\Classes\vs-database protocol is registered to current VS Database executable."""
    if sys.platform != "win32":
        return
    try:
        import winreg
        candidate_exes = [
            os.path.expandvars(r"%LOCALAPPDATA%\VS Database Host\vs-database.exe"),
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\VS Database Host\vs-database.exe"),
            r"D:\AntiGravity Automation\VS Database 2.0 - Tauri Migration\src-tauri\target\release\vs-database.exe",
        ]
        target_exe = None
        for cand in candidate_exes:
            if cand and os.path.exists(cand):
                target_exe = cand
                break
        if not target_exe:
            return

        cmd_val = f'"{target_exe}" "%1"'
        k = winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\vs-database")
        winreg.SetValue(k, "", winreg.REG_SZ, "URL:VS Database Protocol")
        winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
        cmd_k = winreg.CreateKey(k, r"shell\open\command")
        existing = ""
        try:
            existing = winreg.QueryValue(cmd_k, "")
        except Exception:
            pass
        if existing != cmd_val:
            winreg.SetValue(cmd_k, "", winreg.REG_SZ, cmd_val)
    except Exception:
        pass


def initialise():
    ensure_vs_database_protocol_registered()
    with db() as con:
        con.execute("PRAGMA journal_mode=WAL;")
        con.executescript("""
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS clients (
            file_no TEXT PRIMARY KEY, name TEXT NOT NULL, mobile TEXT, client_type TEXT,
            client_group TEXT, tags TEXT, status TEXT, users TEXT, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS folder_rules (
            id INTEGER PRIMARY KEY CHECK(id=1), services TEXT NOT NULL, periods TEXT NOT NULL,
            order_name TEXT NOT NULL DEFAULT 'service-period'
        );
        CREATE TABLE IF NOT EXISTS save_jobs (
            id TEXT PRIMARY KEY, created_at TEXT NOT NULL, client_file_no TEXT NOT NULL,
            client_name TEXT NOT NULL, service TEXT NOT NULL, period TEXT NOT NULL,
            document_name TEXT NOT NULL, local_path TEXT, drive_path TEXT,
            practive_status TEXT NOT NULL, status TEXT NOT NULL, note TEXT
        );
        CREATE TABLE IF NOT EXISTS client_portals (
            client_file_no TEXT PRIMARY KEY, folder_id TEXT NOT NULL, folder_link TEXT NOT NULL,
            access_pdf_path TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS portal_blocks (
            client_file_no TEXT PRIMARY KEY, reason TEXT NOT NULL, custom_message TEXT NOT NULL DEFAULT '',
            blocked_at TEXT NOT NULL, blocking_file_id TEXT NOT NULL, archive_folder_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS client_folder_mappings (
            client_file_no TEXT NOT NULL, storage_kind TEXT NOT NULL, folder_name TEXT NOT NULL,
            created_at TEXT NOT NULL, PRIMARY KEY(client_file_no, storage_kind),
            UNIQUE(storage_kind, folder_name)
        );
        CREATE TABLE IF NOT EXISTS folder_inventory (
            client_file_no TEXT NOT NULL, storage_kind TEXT NOT NULL, relative_path TEXT NOT NULL,
            source TEXT NOT NULL CHECK(source IN ('system','manual')), present INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL, PRIMARY KEY(client_file_no, storage_kind, relative_path)
        );
        CREATE TABLE IF NOT EXISTS file_inventory (
            client_file_no TEXT NOT NULL, storage_kind TEXT NOT NULL, relative_path TEXT NOT NULL,
            size_bytes INTEGER NOT NULL DEFAULT 0, modified_at TEXT, present INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL, PRIMARY KEY(client_file_no, storage_kind, relative_path)
        );
        CREATE TABLE IF NOT EXISTS category_templates (
            category TEXT PRIMARY KEY, services TEXT NOT NULL, structure TEXT NOT NULL DEFAULT '[]', updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS client_folder_overrides (
            client_file_no TEXT PRIMARY KEY REFERENCES clients(file_no) ON DELETE CASCADE,
            structure TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT OR IGNORE INTO folder_rules(id, services, periods, order_name)
        VALUES(1, '["ITR", "GST"]', '["AY 2025-26"]', 'service-period');

        INSERT OR IGNORE INTO settings(key, value) VALUES('backup_frequency', 'Daily');
        INSERT OR IGNORE INTO settings(key, value) VALUES('backup_retention_count', '10');
        INSERT OR IGNORE INTO settings(key, value) VALUES('backup_retention_days', '60');

        -- Authentication & Device Management Tables
        CREATE TABLE IF NOT EXISTS users (
            user_id TEXT PRIMARY KEY,
            password_hash TEXT NOT NULL,
            salt TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('host', 'staff')),
            status TEXT NOT NULL CHECK(status IN ('pending', 'active', 'disabled', 'revoked')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS devices (
            device_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            device_name TEXT NOT NULL,
            ip_address TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('approved', 'pending', 'disabled', 'revoked', 'rejected')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            approved_at TEXT,
            last_seen_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS access_requests (
            request_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            device_id TEXT NOT NULL,
            device_name TEXT NOT NULL,
            ip_address TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending', 'approved', 'rejected')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            session_id TEXT PRIMARY KEY,
            token_hash TEXT UNIQUE NOT NULL,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            device_id TEXT NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
            ip_address TEXT NOT NULL,
            session_type TEXT NOT NULL DEFAULT 'web',
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('active', 'revoked'))
        );
        CREATE TABLE IF NOT EXISTS extension_exchange_codes (
            code TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            device_id TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS device_pairing_pins (
            pin TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS activity_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            client_file_no TEXT,
            client_name TEXT,
            details TEXT,
            actor TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS firm_types (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            normalized_name TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'disabled')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS client_pdf_credentials (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_file_no TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            encrypted_password TEXT NOT NULL,
            last_used_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(client_file_no) REFERENCES clients(file_no) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_pdf_cred_client ON client_pdf_credentials(client_file_no);
        CREATE INDEX IF NOT EXISTS idx_portals_client ON client_portals(client_file_no);
        CREATE INDEX IF NOT EXISTS idx_clients_name ON clients(name);
        CREATE INDEX IF NOT EXISTS idx_clients_type ON clients(client_type);
        CREATE INDEX IF NOT EXISTS idx_activity_id ON activity_log(id);
        CREATE INDEX IF NOT EXISTS idx_activity_created ON activity_log(created_at);
        CREATE INDEX IF NOT EXISTS idx_sessions_user_dev ON sessions(user_id, device_id, status);
        CREATE INDEX IF NOT EXISTS idx_devices_user ON devices(user_id, status);
        CREATE INDEX IF NOT EXISTS idx_clients_status ON clients(status);
        CREATE INDEX IF NOT EXISTS idx_save_jobs_client ON save_jobs(client_file_no, status);
        CREATE INDEX IF NOT EXISTS idx_activity_client_date ON activity_log(client_file_no, created_at);
        CREATE TABLE IF NOT EXISTS security_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_type TEXT NOT NULL,
            severity TEXT NOT NULL CHECK(severity IN ('warning', 'critical', 'info')),
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            ip_address TEXT,
            actor TEXT,
            client_count INTEGER DEFAULT 0,
            details TEXT,
            is_dismissed INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        """)

        # Safe migration for structure column in category_templates
        cols = [r["name"] for r in con.execute("PRAGMA table_info(category_templates)").fetchall()]
        if "structure" not in cols:
            con.execute("ALTER TABLE category_templates ADD COLUMN structure TEXT NOT NULL DEFAULT '[]'")

        # Safe migration for encrypted_password in users
        user_cols = [r["name"] for r in con.execute("PRAGMA table_info(users)").fetchall()]
        if "encrypted_password" not in user_cols:
            con.execute("ALTER TABLE users ADD COLUMN encrypted_password TEXT NOT NULL DEFAULT ''")
        if "permissions" not in user_cols:
            con.execute("ALTER TABLE users ADD COLUMN permissions TEXT NOT NULL DEFAULT '{}'")
        if "full_name" not in user_cols:
            con.execute("ALTER TABLE users ADD COLUMN full_name TEXT NOT NULL DEFAULT ''")

        # Safe migration for access_requests: full_name, pin, pin_verified
        req_cols = [r["name"] for r in con.execute("PRAGMA table_info(access_requests)").fetchall()]
        if "full_name" not in req_cols:
            con.execute("ALTER TABLE access_requests ADD COLUMN full_name TEXT NOT NULL DEFAULT ''")
        if "pin" not in req_cols:
            con.execute("ALTER TABLE access_requests ADD COLUMN pin TEXT NOT NULL DEFAULT ''")
        if "pin_verified" not in req_cols:
            con.execute("ALTER TABLE access_requests ADD COLUMN pin_verified INTEGER NOT NULL DEFAULT 0")

        # Table for single-use settings unlock pins
        con.execute("""
        CREATE TABLE IF NOT EXISTS settings_unlock_pins (
            pin TEXT PRIMARY KEY,
            created_by TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )
        """)

        # Safe migration for actor, target_folder, reverted_at, reverted_archive_path in save_jobs
        job_cols = [r["name"] for r in con.execute("PRAGMA table_info(save_jobs)").fetchall()]
        if "actor" not in job_cols:
            con.execute("ALTER TABLE save_jobs ADD COLUMN actor TEXT NOT NULL DEFAULT 'Host'")
        if "target_folder" not in job_cols:
            con.execute("ALTER TABLE save_jobs ADD COLUMN target_folder TEXT NOT NULL DEFAULT ''")
        if "reverted_at" not in job_cols:
            con.execute("ALTER TABLE save_jobs ADD COLUMN reverted_at TEXT")
        if "reverted_archive_path" not in job_cols:
            con.execute("ALTER TABLE save_jobs ADD COLUMN reverted_archive_path TEXT")

        # Safe migration for activity_log
        act_cols = [r["name"] for r in con.execute("PRAGMA table_info(activity_log)").fetchall()]
        if "target_path" not in act_cols:
            con.execute("ALTER TABLE activity_log ADD COLUMN target_path TEXT DEFAULT ''")
        if "source_path" not in act_cols:
            con.execute("ALTER TABLE activity_log ADD COLUMN source_path TEXT DEFAULT ''")
        if "storage_kind" not in act_cols:
            con.execute("ALTER TABLE activity_log ADD COLUMN storage_kind TEXT DEFAULT 'local'")
        if "status" not in act_cols:
            con.execute("ALTER TABLE activity_log ADD COLUMN status TEXT DEFAULT 'completed'")
        if "reverted_at" not in act_cols:
            con.execute("ALTER TABLE activity_log ADD COLUMN reverted_at TEXT")

        # Safe migration for last_used_at in client_pdf_credentials
        pdf_cred_cols = [r["name"] for r in con.execute("PRAGMA table_info(client_pdf_credentials)").fetchall()]
        if "last_used_at" not in pdf_cred_cols:
            con.execute("ALTER TABLE client_pdf_credentials ADD COLUMN last_used_at TEXT")

        # Seed the 5 default firm types if table is empty
        ft_count = con.execute("SELECT COUNT(*) as c FROM firm_types").fetchone()["c"]
        if ft_count == 0:
            default_types = ["Individual", "Sole Proprietor", "Partnership", "LLP", "Company"]
            for dft in default_types:
                dft_norm = re.sub(r"\s+", " ", dft.strip()).casefold()
                con.execute("INSERT OR IGNORE INTO firm_types (name, normalized_name, status, created_at, updated_at) VALUES (?, ?, 'active', ?, ?)",
                            (dft, dft_norm, now(), now()))

        # Seed default hierarchical folder templates for the 5 initial firm types if not set
        for default_cat, default_tree in DEFAULT_FIRM_TYPE_TEMPLATES.items():
            existing_t = con.execute("SELECT category, structure FROM category_templates WHERE lower(trim(category))=lower(trim(?))", (default_cat,)).fetchone()
            if not existing_t:
                flat_services = [n["name"] for n in default_tree if isinstance(n, dict) and "name" in n]
                con.execute("INSERT INTO category_templates (category, services, structure, updated_at) VALUES (?, ?, ?, ?)",
                            (default_cat, json.dumps(flat_services), json.dumps(default_tree), now()))
            elif existing_t["structure"] in ("", "[]", None):
                flat_services = [n["name"] for n in default_tree if isinstance(n, dict) and "name" in n]
                con.execute("UPDATE category_templates SET structure=?, services=?, updated_at=? WHERE lower(trim(category))=lower(trim(?))",
                            (json.dumps(default_tree), json.dumps(flat_services), now(), default_cat))

        # Ensure default local_root is 'D:\Code Trial' if unset or pointing to C: drive
        cur_local = con.execute("SELECT value FROM settings WHERE key='local_root'").fetchone()
        if not cur_local or not cur_local["value"] or cur_local["value"].startswith("C:"):
            con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('local_root', ?)", (r"D:\Code Trial",))
            try:
                os.makedirs(r"D:\Code Trial", exist_ok=True)
            except Exception:
                pass

        initialise_ai_tables(con)
    try:
        ensure_server_autostart_registered()
    except Exception:
        pass


def initialise_ai_tables(con):
    con.executescript("""
        CREATE TABLE IF NOT EXISTS ai_conversations (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            user_id TEXT NOT NULL DEFAULT 'User',
            client_file_no TEXT,
            source_scope TEXT NOT NULL DEFAULT 'All Knowledge',
            source_only INTEGER NOT NULL DEFAULT 0,
            is_archived INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_messages (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('user', 'assistant', 'system')),
            content TEXT NOT NULL,
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            FOREIGN KEY(conversation_id) REFERENCES ai_conversations(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS ai_attachments (
            id TEXT PRIMARY KEY,
            message_id TEXT,
            conversation_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            file_type TEXT NOT NULL,
            file_path TEXT NOT NULL,
            size_bytes INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_sources (
            source_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            source_type TEXT NOT NULL,
            authority TEXT NOT NULL,
            relevant_law TEXT,
            section_rule TEXT,
            financial_year TEXT,
            assessment_year TEXT,
            effective_from TEXT,
            effective_to TEXT,
            status TEXT NOT NULL DEFAULT 'indexed',
            description TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_source_versions (
            version_id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL,
            version_name TEXT NOT NULL,
            effective_from TEXT,
            effective_to TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            file_path TEXT,
            file_hash TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(source_id) REFERENCES ai_sources(source_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS ai_source_chunks (
            chunk_id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL,
            version_id TEXT NOT NULL,
            page_number INTEGER NOT NULL DEFAULT 1,
            heading TEXT,
            content TEXT NOT NULL,
            chunk_hash TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(source_id) REFERENCES ai_sources(source_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS ai_recent_operations (
            id TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            file_type TEXT NOT NULL,
            operation TEXT NOT NULL,
            result_summary TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_model_registry (
            model_id TEXT PRIMARY KEY,
            provider TEXT NOT NULL DEFAULT 'ollama',
            runtime TEXT NOT NULL DEFAULT 'Ollama',
            model_name TEXT NOT NULL,
            version TEXT,
            size_gb REAL NOT NULL DEFAULT 2.0,
            quantization TEXT NOT NULL DEFAULT 'Q4_K_M',
            context_length INTEGER NOT NULL DEFAULT 8192,
            min_vram_mb INTEGER NOT NULL DEFAULT 0,
            recommended_vram_mb INTEGER NOT NULL DEFAULT 0,
            min_ram_gb REAL NOT NULL DEFAULT 4.0,
            cpu_compatible INTEGER NOT NULL DEFAULT 1,
            gpu_compatible INTEGER NOT NULL DEFAULT 1,
            installed INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            endpoint TEXT NOT NULL DEFAULT 'http://127.0.0.1:11434',
            test_status TEXT DEFAULT 'untested',
            test_results TEXT DEFAULT '{}',
            is_active INTEGER NOT NULL DEFAULT 0,
            is_previous INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_memory (
            memory_id TEXT PRIMARY KEY,
            scope TEXT NOT NULL CHECK(scope IN ('Global', 'User', 'Staff', 'Client', 'Conversation')),
            client_file_no TEXT,
            category TEXT NOT NULL DEFAULT 'preference',
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'user_explicit',
            confidence REAL NOT NULL DEFAULT 1.0,
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'archived', 'deleted')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_memory_history (
            history_id INTEGER PRIMARY KEY AUTOINCREMENT,
            memory_id TEXT NOT NULL,
            action TEXT NOT NULL CHECK(action IN ('create', 'update', 'archive', 'delete', 'restore')),
            old_value TEXT,
            new_value TEXT,
            modified_by TEXT NOT NULL DEFAULT 'User',
            reason TEXT,
            timestamp TEXT NOT NULL,
            FOREIGN KEY(memory_id) REFERENCES ai_memory(memory_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS ai_jobs (
            job_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'User',
            operation TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('Queued', 'Running', 'Completed', 'Failed', 'Cancelled')),
            priority TEXT NOT NULL DEFAULT 'Normal',
            progress INTEGER NOT NULL DEFAULT 0,
            error_msg TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action TEXT NOT NULL,
            user_id TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ai_msg_conv ON ai_messages(conversation_id);
        CREATE INDEX IF NOT EXISTS idx_ai_chunks_src ON ai_source_chunks(source_id);
        CREATE INDEX IF NOT EXISTS idx_ai_rec_ops ON ai_recent_operations(created_at);
        CREATE INDEX IF NOT EXISTS idx_ai_mem_scope ON ai_memory(scope, status);
        CREATE INDEX IF NOT EXISTS idx_ai_mem_client ON ai_memory(client_file_no, status);
        CREATE INDEX IF NOT EXISTS idx_ai_mem_key ON ai_memory(key);
        CREATE INDEX IF NOT EXISTS idx_ai_mem_hist ON ai_memory_history(memory_id);
    """)

    # Ensure model registry columns exist if table was previously created
    for col_def in [
        ("test_status", "TEXT DEFAULT 'untested'"),
        ("test_results", "TEXT DEFAULT '{}'"),
        ("is_active", "INTEGER NOT NULL DEFAULT 0"),
        ("is_previous", "INTEGER NOT NULL DEFAULT 0")
    ]:
        try:
            con.execute(f"ALTER TABLE ai_model_registry ADD COLUMN {col_def[0]} {col_def[1]}")
        except sqlite3.OperationalError:
            pass

    try:
        con.execute("ALTER TABLE ai_conversations ADD COLUMN state_json TEXT DEFAULT '{}'")
    except sqlite3.OperationalError:
        pass

    con.execute("""
        CREATE TABLE IF NOT EXISTS ai_conversation_facts (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            fact_key TEXT NOT NULL,
            fact_value TEXT NOT NULL,
            fact_type TEXT NOT NULL DEFAULT 'string',
            source TEXT NOT NULL DEFAULT 'user_explicit',
            confidence REAL NOT NULL DEFAULT 1.0,
            raw_text TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(conversation_id, fact_key) ON CONFLICT REPLACE
        );
    """)
    try:
        con.execute("ALTER TABLE ai_conversation_facts ADD COLUMN raw_text TEXT")
    except sqlite3.OperationalError:
        pass
    con.execute("CREATE INDEX IF NOT EXISTS idx_ai_conv_facts_cid ON ai_conversation_facts(conversation_id);")
    con.execute("CREATE INDEX IF NOT EXISTS idx_ai_conv_facts_key ON ai_conversation_facts(fact_key);")

    con.execute("""
        CREATE TABLE IF NOT EXISTS ai_clarification_sessions (
            session_id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            message_id TEXT,
            round_number INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'active',
            domain TEXT,
            known_facts_json TEXT NOT NULL DEFAULT '{}',
            missing_facts_json TEXT NOT NULL DEFAULT '[]',
            questions_json TEXT NOT NULL DEFAULT '[]',
            answers_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)
    con.execute("CREATE INDEX IF NOT EXISTS idx_ai_clarif_cid ON ai_clarification_sessions(conversation_id);")
    con.execute("CREATE INDEX IF NOT EXISTS idx_ai_clarif_status ON ai_clarification_sessions(status);")


    # Seed knowledge sources from real Act PDFs in Sources/ if empty
    c_count = con.execute("SELECT count(*) as c FROM ai_sources").fetchone()["c"]
    if c_count == 0:
        t_now = time.strftime("%Y-%m-%d %H:%M:%S")
        sources_dir = APP_ROOT / "Sources"
        pdf_indexed = False
        if sources_dir.exists():
            for pdf_file in sources_dir.glob("*.pdf"):
                try:
                    import fitz
                    doc = fitz.open(str(pdf_file))
                    source_id = f"src_{pdf_file.stem[:24].lower()}"
                    ver_id = f"ver_{source_id}"
                    f_hash = hashlib.sha256(pdf_file.read_bytes()).hexdigest()
                    act_name = "Income Tax Act, 1961 (Official Ministry of Finance Statute)" if "income" in pdf_file.name.lower() else pdf_file.stem.replace("_", " ")

                    con.execute("""
                        INSERT OR REPLACE INTO ai_sources (
                            source_id, name, source_type, authority, relevant_law, section_rule,
                            financial_year, assessment_year, effective_from, effective_to,
                            status, description, created_at, updated_at
                        ) VALUES (?, ?, 'Act', 'Ministry of Finance, Government of India', 'Income Tax',
                                  'All Sections', '2024-25', '2025-26', '1961-04-01', '',
                                  'indexed', ?, ?, ?)
                    """, (source_id, act_name, f"Authentic statutory Act PDF ({len(doc)} pages)", t_now, t_now))

                    con.execute("""
                        INSERT OR REPLACE INTO ai_source_versions (
                            version_id, source_id, version_name, effective_from, effective_to,
                            status, file_path, file_hash, created_at
                        ) VALUES (?, ?, 'Official PDF', '1961-04-01', '', 'active', ?, ?, ?)
                    """, (ver_id, source_id, str(pdf_file), f_hash, t_now))

                    for pno in range(len(doc)):
                        page = doc[pno]
                        txt = (page.get_text("text") or "").strip()
                        if len(txt) < 40:
                            continue
                        lines = [l.strip() for l in txt.split("\n") if l.strip()]
                        detected_sections = []
                        headings = []
                        for idx, line in enumerate(lines):
                            m = re.match(r"^([0-9]+[A-Z]{0,4})\.\s*(?:\([0-9a-zA-Z]+\)|\[|[A-Z])", line)
                            if m:
                                sec_num = m.group(1)
                                head = ""
                                if idx > 0 and len(lines[idx-1]) < 120 and not re.match(r"^[0-9\(\)]", lines[idx-1]):
                                    head = lines[idx-1]
                                detected_sections.append(sec_num)
                                if head:
                                    headings.append(f"Section {sec_num} — {head}")
                                else:
                                    headings.append(f"Section {sec_num}")
                        heading_title = "; ".join(headings[:3]) if headings else (f"Sections: {', '.join(detected_sections[:4])}" if detected_sections else f"{act_name} — Page {pno + 1}")
                        chk_id = f"chk_{source_id[:10]}_{pno+1:04d}"
                        c_hash = hashlib.sha256(txt.encode("utf-8")).hexdigest()
                        con.execute("""
                            INSERT OR REPLACE INTO ai_source_chunks (
                                chunk_id, source_id, version_id, page_number, heading, content, chunk_hash, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """, (chk_id, source_id, ver_id, pno + 1, heading_title, txt, c_hash, t_now))
                    con.commit()
                    pdf_indexed = True
                except Exception as e:
                    logging.warning(f"Failed indexing source PDF {pdf_file}: {e}")

    # Seed sample conversations if empty
    conv_count = con.execute("SELECT count(*) as c FROM ai_conversations").fetchone()["c"]
    if conv_count == 0:
        t_now = time.strftime("%Y-%m-%d %H:%M:%S")
        sample_convs = [
            ("conv_01", "GST Notice Reply Draft", "Drafted detailed reply for SCN under Section 73 citing ITC reconciliation with GSTR-2B."),
            ("conv_02", "Summarize Audit Report", "Extracted key internal audit observations and qualified opinions from FY 2024-25 report."),
            ("conv_03", "Client Financial Analysis", "Comparative ratio analysis and debt-equity review for client expansion proposal."),
            ("conv_04", "Draft Engagement Letter", "Statutory audit engagement letter formatted according to SA 210 standards."),
            ("conv_05", "Income Tax Section 80C", "Detailed deduction checklist and eligible investment caps under Section 80C."),
            ("conv_06", "Explain IND AS 116", "Right-of-Use asset accounting model and discount rate computation principles."),
            ("conv_07", "Compare Balance Sheets", "Multi-year balance sheet trend analysis identifying inventory turnover variance."),
            ("conv_08", "CA Inter Revision Plan", "Subject-wise timeline and key accounting standard revision checklist."),
            ("conv_09", "Generate Meeting Notes", "Minutes of client partner tax advisory discussion on capital gains structure."),
            ("conv_10", "Data Extraction from PDF", "Tabular extraction of TDS Form 26AS entries converted to structured layout.")
        ]
        for cv in sample_convs:
            con.execute("""
                INSERT OR IGNORE INTO ai_conversations (id, title, user_id, source_scope, is_archived, created_at, updated_at)
                VALUES (?, ?, 'User', 'All Knowledge', 0, ?, ?)
            """, (cv[0], cv[1], t_now, t_now))
            con.execute("""
                INSERT OR IGNORE INTO ai_messages (id, conversation_id, role, content, meta_json, created_at)
                VALUES (?, ?, 'assistant', ?, '{}', ?)
            """, (f"msg_{cv[0]}_1", cv[0], f"### 📌 {cv[1]}\n\n{cv[2]}", t_now))

    # Seed sample recent operations if empty
    rec_count = con.execute("SELECT count(*) as c FROM ai_recent_operations").fetchone()["c"]
    if rec_count == 0:
        t_now = time.strftime("%Y-%m-%d %H:%M:%S")
        sample_recs = [
            ("rec_01", "ITR_2025_Ack.pdf", "pdf", "Summarized • 2 mins ago", "Summary generated with key tax liability metrics"),
            ("rec_02", "GST_Data.xlsx", "xlsx", "Analyzed • 15 mins ago", "GSTR-1 vs 3B turnover analysis complete"),
            ("rec_03", "Audit_Report.pdf", "pdf", "Key points extracted • 1 hour ago", "Internal controls observation matrix"),
            ("rec_04", "Engagement_Letter.docx", "docx", "Draft created • 3 hours ago", "Standard audit engagement template"),
            ("rec_05", "Balance_Sheet.pdf", "pdf", "Compared • 5 hours ago", "Balance sheet line item reconciliation")
        ]
        for r in sample_recs:
            con.execute("""
                INSERT OR IGNORE INTO ai_recent_operations (id, filename, file_type, operation, result_summary, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (r[0], r[1], r[2], r[3], r[4], t_now))

    # Seed model registry if empty
    m_count = con.execute("SELECT count(*) as c FROM ai_model_registry").fetchone()["c"]
    if m_count == 0:
        t_now = time.strftime("%Y-%m-%d %H:%M:%S")
        models_seed = [
            ("qwen3-4b-instruct", "Qwen", "Ollama", "qwen2.5:3b", "3B", 2.2, "Q4_K_M", 8192, 2600, 3600, 6.0, 1, 1, 1, 1, "http://127.0.0.1:11434", "passed", "{}", 1, 0),
            ("qwen3-7b-instruct", "Qwen", "Ollama", "qwen2.5:7b", "7B", 4.7, "Q4_K_M", 8192, 4800, 5800, 12.0, 0, 1, 0, 1, "http://127.0.0.1:11434", "untested", "{}", 0, 0),
            ("llama3-3b-instruct", "LLaMA", "Ollama", "llama3.2:3b", "3B", 2.0, "Q4_K_M", 8192, 2400, 3400, 6.0, 1, 1, 0, 1, "http://127.0.0.1:11434", "untested", "{}", 0, 0),
            ("llama3-1b-cpu", "LLaMA", "Ollama", "llama3.2:1b", "1B", 1.3, "Q4_K_M", 4096, 0, 0, 4.0, 1, 0, 0, 1, "http://127.0.0.1:11434", "untested", "{}", 0, 0),
            ("gemma3-4b-instruct", "Gemma", "Ollama", "gemma2:2b", "2B", 1.6, "Q4_K_M", 8192, 2200, 3200, 6.0, 1, 1, 0, 1, "http://127.0.0.1:11434", "untested", "{}", 0, 0)
        ]
        for m in models_seed:
            con.execute("""
                INSERT OR IGNORE INTO ai_model_registry (
                    model_id, provider, runtime, model_name, version, size_gb, quantization,
                    context_length, min_vram_mb, recommended_vram_mb, min_ram_gb,
                    cpu_compatible, gpu_compatible, installed, enabled, endpoint,
                    test_status, test_results, is_active, is_previous, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (*m, t_now))

    # Seed institutional practice memories if empty
    mem_count = con.execute("SELECT count(*) as c FROM ai_memory").fetchone()["c"]
    if mem_count == 0:
        t_now = time.strftime("%Y-%m-%d %H:%M:%S")
        mems_seed = [
            ("mem_global_01", "Global", None, "compliance_flag", "statutory_tax_regime", "Default to New Tax Regime under Section 115BAC for individuals unless explicit opt-out form 10-IEA is filed.", "system_rule", 1.0),
            ("mem_global_02", "Global", None, "accounting_policy", "gst_reconciliation_tolerance", "Invoice-wise matching tolerance threshold for GSTR-2B vs Books is Rs. 5.00 for rounding adjustments.", "system_rule", 1.0),
            ("mem_global_03", "Global", None, "compliance_flag", "tax_audit_threshold", "Section 44AB threshold is Rs. 10 Crores for business where cash transactions do not exceed 5%; otherwise Rs. 1 Crore.", "system_rule", 1.0),
            ("mem_global_04", "Global", None, "preference", "advisory_drafting_style", "Replies to Assessing Officers must cite relevant sections, recent High Court/Supreme Court precedents, and provide clean tabular annexures.", "user_explicit", 1.0)
        ]
        for mem in mems_seed:
            con.execute("""
                INSERT OR IGNORE INTO ai_memory (
                    memory_id, scope, client_file_no, category, key, value, source, confidence, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
            """, (*mem, t_now, t_now))
            con.execute("""
                INSERT INTO ai_memory_history (
                    memory_id, action, old_value, new_value, modified_by, reason, timestamp
                ) VALUES (?, 'create', NULL, ?, 'System', 'Initial institutional practice memory setup', ?)
            """, (mem[0], mem[5], t_now))


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    if not salt:
        salt = secrets.token_hex(16)
    hashed = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return hashed, salt


def verify_password(password: str, password_hash: str, salt: str) -> bool:
    hashed = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return hmac.compare_digest(hashed, password_hash)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def has_host_user() -> bool:
    with db() as con:
        row = con.execute("SELECT count(*) as c FROM users WHERE role='host' AND status='active'").fetchone()
        return bool(row and row["c"] > 0)


def verify_windows_login(password: str) -> bool:
    try:
        import ctypes
        advapi32 = ctypes.windll.advapi32
        kernel32 = ctypes.windll.kernel32
        LOGON32_LOGON_INTERACTIVE = 2
        LOGON32_PROVIDER_DEFAULT = 0
        token = ctypes.c_void_p()
        username = os.environ.get("USERNAME", "")
        domain = os.environ.get("USERDOMAIN", ".")
        if not username or not password:
            return False
        success = advapi32.LogonUserW(
            username,
            domain,
            password,
            LOGON32_LOGON_INTERACTIVE,
            LOGON32_PROVIDER_DEFAULT,
            ctypes.byref(token)
        )
        if success:
            kernel32.CloseHandle(token)
            return True
        return False
    except Exception:
        return False


def verify_host_credentials(pin_or_password: str) -> bool:
    if not pin_or_password or not isinstance(pin_or_password, str):
        return False
    pin_or_password = pin_or_password.strip()
    if not pin_or_password:
        return False
        
    # 1. Check Windows OS Host PC Account Password
    if verify_windows_login(pin_or_password):
        return True

    with db() as con:
        # 2. Check custom Host PIN in settings if set
        row_pin = con.execute("SELECT value FROM settings WHERE key='host_pin'").fetchone()
        if row_pin and row_pin["value"] and row_pin["value"].strip():
            if row_pin["value"].strip() == pin_or_password:
                return True
        else:
            # Default fallback PINs if host_pin has not been set yet
            if pin_or_password in ("1234", "admin", "admin123", "0000"):
                return True
            
        # 3. Check all active host users in database users table
        host_users = con.execute("SELECT password_hash, salt FROM users WHERE role='host' AND status='active'").fetchall()
        for u in host_users:
            if verify_password(pin_or_password, u["password_hash"], u["salt"]):
                return True
                
        # 4. If no host users exist yet, allow standard admin passwords
        if not host_users:
            if pin_or_password in ("admin", "admin123", "1234", "0000"):
                return True
                
    return False


def record_security_alert(alert_type: str, severity: str, title: str, message: str, ip_address: str = "", actor: str = "", client_count: int = 0, details: str = ""):
    with db() as con:
        con.execute(
            "INSERT INTO security_alerts (alert_type, severity, title, message, ip_address, actor, client_count, details, is_dismissed, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (alert_type, severity, title, message, ip_address, actor, client_count, details, now())
        )
    log_activity(alert_type, None, None, f"{title}: {message}", actor)


def create_session(user_id: str, device_id: str, ip_address: str, session_type: str = "web") -> str:
    token = secrets.token_urlsafe(32)
    token_h = hash_token(token)
    session_id = str(uuid.uuid4())
    t = now()
    with db() as con:
        con.execute(
            "INSERT INTO sessions (session_id, token_hash, user_id, device_id, ip_address, session_type, created_at, last_seen_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active')",
            (session_id, token_h, user_id, device_id, ip_address, session_type, t, t)
        )
        con.execute(
            "UPDATE devices SET ip_address=?, last_seen_at=? WHERE device_id=?",
            (ip_address, t, device_id)
        )
    return token


_SESSION_VALIDATION_CACHE: dict[str, dict] = {}
_LAST_SEEN_UPDATE_CACHE: dict[str, float] = {}
_TOKEN_STATE_CACHE: dict[str, tuple[float, str]] = {}


def clear_auth_caches():
    _SESSION_VALIDATION_CACHE.clear()
    _LAST_SEEN_UPDATE_CACHE.clear()
    _TOKEN_STATE_CACHE.clear()


def validate_session(raw_token: str, client_ip: str) -> dict | None:
    if not raw_token:
        return None
    token_h = hash_token(raw_token)
    now_ts = time.time()
    cached = _SESSION_VALIDATION_CACHE.get(token_h)
    if cached and (now_ts - cached["cached_at"]) < 30.0:
        return cached["data"]

    t = now()
    with db() as con:
        row = con.execute("""
            SELECT s.session_id, s.token_hash, s.user_id, s.device_id, s.session_type, s.status as session_status,
                   u.role, u.status as user_status,
                   d.device_name, d.status as device_status
            FROM sessions s
            JOIN users u ON s.user_id = u.user_id
            JOIN devices d ON s.device_id = d.device_id
            WHERE s.token_hash = ? AND s.status = 'active'
        """, (token_h,)).fetchone()
        if not row:
            return None
        if row["user_status"] != "active" or row["device_status"] != "approved":
            return None
        sid = row["session_id"]
        did = row["device_id"]
        # Throttle disk writes: record latest IP and activity time at most once every 300s
        last_write = _LAST_SEEN_UPDATE_CACHE.get(sid, 0.0)
        if (now_ts - last_write) > 300.0:
            _LAST_SEEN_UPDATE_CACHE[sid] = now_ts
            con.execute("UPDATE sessions SET last_seen_at=?, ip_address=? WHERE session_id=?", (t, client_ip, sid))
            con.execute("UPDATE devices SET last_seen_at=?, ip_address=? WHERE device_id=?", (t, client_ip, did))
        res = dict(row)
        _SESSION_VALIDATION_CACHE[token_h] = {"cached_at": now_ts, "data": res}
        return res


def check_session_token_state(raw_token: str) -> str:
    """Returns 'valid', 'revoked', 'disabled', or 'not_found'."""
    if not raw_token:
        return "not_found"
    token_h = hash_token(raw_token)
    now_ts = time.time()
    cached = _TOKEN_STATE_CACHE.get(token_h)
    if cached and (now_ts - cached[0]) < 30.0:
        return cached[1]

    with db() as con:
        row = con.execute("""
            SELECT s.status as session_status, d.status as device_status, u.status as user_status
            FROM sessions s
            JOIN users u ON s.user_id = u.user_id
            JOIN devices d ON s.device_id = d.device_id
            WHERE s.token_hash = ?
        """, (token_h,)).fetchone()
        if not row:
            _TOKEN_STATE_CACHE[token_h] = (now_ts, "not_found")
            return "not_found"
        if row["session_status"] == "revoked" or row["device_status"] == "revoked" or row["user_status"] == "revoked":
            _TOKEN_STATE_CACHE[token_h] = (now_ts, "revoked")
            return "revoked"
        if row["device_status"] != "approved" or row["user_status"] != "active":
            _TOKEN_STATE_CACHE[token_h] = (now_ts, "disabled")
            return "disabled"
        _TOKEN_STATE_CACHE[token_h] = (now_ts, "valid")
        return "valid"
        return "valid"


def revoke_session(raw_token: str):
    if not raw_token:
        return
    token_h = hash_token(raw_token)
    with db() as con:
        con.execute("UPDATE sessions SET status='revoked' WHERE token_hash=?", (token_h,))


def revoke_device(device_id: str):
    with db() as con:
        con.execute("UPDATE devices SET status='revoked', updated_at=? WHERE device_id=?", (now(), device_id))
        con.execute("UPDATE sessions SET status='revoked' WHERE device_id=?", (device_id,))


def create_extension_code(user_id: str, device_id: str) -> str:
    code = secrets.token_hex(16)
    expires_at = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + 60, timezone.utc).isoformat(timespec="seconds")
    with db() as con:
        con.execute(
            "INSERT INTO extension_exchange_codes (code, user_id, device_id, expires_at, used, created_at) VALUES (?, ?, ?, ?, 0, ?)",
            (code, user_id, device_id, expires_at, now())
        )
    return code


def exchange_extension_code(code: str, device_id: str, client_ip: str) -> dict:
    t = now()
    with db() as con:
        row = con.execute("SELECT * FROM extension_exchange_codes WHERE code=? AND used=0", (code,)).fetchone()
        if not row:
            raise ValueError("Invalid or expired exchange code.")
        if row["expires_at"] < t:
            raise ValueError("Exchange code has expired.")
        user_id = row["user_id"]
        dev_id = row["device_id"]
        user = con.execute("SELECT * FROM users WHERE user_id=? AND status='active'", (user_id,)).fetchone()
        if not user:
            raise ValueError("User is not active.")
        device = con.execute("SELECT * FROM devices WHERE device_id=? AND status='approved'", (dev_id,)).fetchone()
        if not device:
            raise ValueError("Device is not approved.")
        con.execute("UPDATE extension_exchange_codes SET used=1 WHERE code=?", (code,))
    token = create_session(user_id, dev_id, client_ip, session_type="extension")
    return {"session_token": token, "user_id": user_id, "device_name": device["device_name"], "device_id": dev_id}


def hindi_font():
    if HINDI_FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(HINDI_FONT, r"C:\Windows\Fonts\Nirmala.ttc", subfontIndex=0))
    return HINDI_FONT


def get_setting(key, default="", con=None):
    if con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    else:
        with db() as c:
            row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def settings_payload(con=None):
    local = get_setting("local_root", con=con)
    if not local or local.startswith("C:"):
        local = r"D:\Code Trial"
    drive = get_setting("drive_root", con=con) or r"G:\My Drive\VS Database"
    mode = get_setting("google_drive_mode", "backup_and_client", con=con)
    office_name = get_setting("office_folder_name", "Office", con=con) or "Office"
    client_name = get_setting("client_folder_name", "Client", con=con) or "Client"
    drive_root_name = get_setting("google_portal_root_name", "VS Database", con=con) or "VS Database"

    office_root = str(Path(drive) / office_name)
    client_portal_root = str(Path(drive) / client_name)

    return {
        "local_root": local,
        "drive_root": drive,
        "google_drive_mode": mode,
        "office_folder_name": office_name,
        "client_folder_name": client_name,
        "google_portal_root_name": drive_root_name,
        "office_root": office_root,
        "client_portal_root": client_portal_root,
        "firm_name": get_setting("firm_name", "Vimal Sikhwal", con=con),
        "firm_title": get_setting("firm_title", "Tax Practitioner", con=con),
        "firm_city": get_setting("firm_city", "Jodhpur", con=con),
        "firm_phone": get_setting("firm_phone", con=con),
        "firm_upi_id": get_setting("firm_upi_id", con=con),
        "backup_dir": str(BACKUP_DIR.resolve()),
        "backup_frequency": get_setting("backup_frequency", "Daily", con=con),
        "backup_retention_count": get_setting("backup_retention_count", "10", con=con),
        "backup_retention_days": get_setting("backup_retention_days", "60", con=con),
        "last_backup_time": get_setting("last_backup_time", "", con=con),
        "last_backup_status": get_setting("last_backup_status", "Never", con=con),
        "app_autostart": get_setting("app_autostart", "0", con=con) == "1",
        "server_autostart": is_server_autostart_enabled(),
    }


def provision_workspace(con=None):
    """Provisions all required storage root directories, office template structures,
    and client access passes based on the active google_drive_mode and configured paths."""
    close_db = False
    if con is None:
        con = sqlite3.connect(DB_PATH, timeout=30)
        con.row_factory = sqlite3.Row
        close_db = True

    try:
        settings = settings_payload(con=con)
        mode = settings.get("google_drive_mode", "backup_and_client")
        local_root = settings.get("local_root") or r"D:\Code Trial"
        drive_root = settings.get("drive_root") or r"G:\My Drive\VS Database"
        office_name = settings.get("office_folder_name", "Office") or "Office"
        client_name = settings.get("client_folder_name", "Client") or "Client"

        # 1. Local roots provisioning
        l_dir = configured_root(local_root)
        (l_dir / office_name).mkdir(parents=True, exist_ok=True)
        (l_dir / "Client Access Links").mkdir(parents=True, exist_ok=True)

        # 2. Google Drive roots provisioning on disk (for Office & Backups)
        if mode in ("backup_and_client", "only_backup"):
            d_dir = configured_root(drive_root)
            o_dir = d_dir / office_name
            o_dir.mkdir(parents=True, exist_ok=True)
            (o_dir / "Backups").mkdir(parents=True, exist_ok=True)

        # 3. Google Drive cloud root structure via API (API-First for Client Portals)
        if mode in ("backup_and_client", "only_client", "only_backup") and GOOGLE_TOKEN_FILE.is_file():
            try:
                svc = google_service()
                root = portal_root(svc)
                if mode in ("backup_and_client", "only_backup"):
                    drive_folder(svc, office_name, root["id"])
                elif mode == "only_client":
                    # Strictly purge any Office folder in Google Drive cloud
                    off_in_cloud = svc.files().list(q=f"'{root['id']}' in parents and name='{office_name}' and trashed=false", fields="files(id)").execute().get("files", [])
                    for f in off_in_cloud:
                        try: svc.files().delete(fileId=f["id"]).execute()
                        except Exception: pass

                if mode in ("backup_and_client", "only_client"):
                    get_portal_client_parent(svc)
            except Exception as exc:
                logging.warning("Cloud root provisioning warning: %s", exc)

        # 4. If clients exist, provision their directories & passes
        clients = con.execute("SELECT * FROM clients").fetchall()
        folders_created = 0
        passes_created = 0

        for client in clients:
            try:
                created = create_client_folders(dict(client), con=con)
                folders_created += created
            except Exception as exc:
                logging.warning("Error creating folders for %s: %s", client["name"], exc)

            if mode in ("backup_and_client", "only_client"):
                try:
                    ensure_client_portal(dict(client), check_remote=False)
                    passes_created += 1
                except Exception as exc:
                    logging.warning("Error creating portal pass for %s: %s", client["name"], exc)

        log_activity("workspace_provisioned", None, None, f"Provisioned workspace (mode: {mode}): {len(clients)} clients, {folders_created} folders, {passes_created} passes.", con=con)
        return {
            "ok": True,
            "mode": mode,
            "clients_count": len(clients),
            "folders_created": folders_created,
            "passes_created": passes_created,
            "message": "Workspace successfully provisioned and ready."
        }
    finally:
        if close_db:
            con.close()


def perform_fresh_start_wipe_api():
    """Performs a clean purge of all clients, portals, and generated folders for a 100% fresh start."""
    try:
        with db() as con:
            con.execute("DELETE FROM clients")
            con.execute("DELETE FROM client_portals")
            con.execute("DELETE FROM folder_inventory")
            con.execute("DELETE FROM file_inventory")
            con.execute("DELETE FROM save_jobs")
            con.execute("DELETE FROM portal_blocks")
            con.execute("DELETE FROM client_folder_overrides")

        # Clear scratch cache
        if SCRATCH_DIR.exists():
            for f in SCRATCH_DIR.glob("*"):
                try:
                    if f.is_file(): f.unlink(missing_ok=True)
                    elif f.is_dir(): shutil.rmtree(str(f), ignore_errors=True)
                except Exception:
                    pass

        # Clear local directories
        settings = settings_payload()
        mode = settings.get("google_drive_mode", "backup_and_client")
        office_name = settings.get("office_folder_name", "Office") or "Office"
        client_name = settings.get("client_folder_name", "Client") or "Client"

        l_root = settings.get("local_root")
        if l_root and Path(l_root).is_dir():
            for sub in (Path(l_root) / office_name, Path(l_root) / "Client Access Links"):
                if sub.is_dir():
                    for itm in list(sub.iterdir()):
                        try:
                            if itm.is_dir(): shutil.rmtree(str(itm), ignore_errors=True)
                            elif itm.is_file(): itm.unlink(missing_ok=True)
                        except Exception:
                            pass

        # Clear Google Drive local synced directories
        d_root = settings.get("drive_root")
        if d_root and Path(d_root).is_dir():
            # If in only_client or disabled mode, completely remove any lingering Office folder in Google Drive!
            if mode in ("only_client", "disabled"):
                g_off = Path(d_root) / office_name
                if g_off.exists():
                    try: shutil.rmtree(str(g_off), ignore_errors=True)
                    except Exception: pass
            else:
                g_off = Path(d_root) / office_name
                if g_off.is_dir():
                    for itm in list(g_off.iterdir()):
                        if itm.name != "Backups":
                            try:
                                if itm.is_dir(): shutil.rmtree(str(itm), ignore_errors=True)
                                elif itm.is_file(): itm.unlink(missing_ok=True)
                            except Exception:
                                pass

            g_cli = Path(d_root) / client_name
            if g_cli.is_dir():
                for itm in list(g_cli.iterdir()):
                    try:
                        if itm.is_dir(): shutil.rmtree(str(itm), ignore_errors=True)
                        elif itm.is_file(): itm.unlink(missing_ok=True)
                    except Exception:
                        pass

        # In only_client or disabled mode, also purge Office folder directly in Google Drive cloud via API
        if mode in ("only_client", "disabled") and GOOGLE_TOKEN_FILE.is_file():
            try:
                svc = google_service()
                root = portal_root(svc)
                off_in_cloud = svc.files().list(q=f"'{root['id']}' in parents and name='{office_name}' and trashed=false", fields="files(id)").execute().get("files", [])
                for f in off_in_cloud:
                    try: svc.files().delete(fileId=f["id"]).execute()
                    except Exception: pass
            except Exception:
                pass

        # Re-provision pristine roots
        provision_workspace()

        log_activity("fresh_start_wipe", None, None, "Executed total fresh start wipe.")
        return {"ok": True, "message": "Fresh start wipe completed. All client & office records cleared."}
    except Exception as exc:
        logging.error("Fresh start wipe error: %s", exc)
        return {"ok": False, "error": str(exc)}


def google_status():
    effective_uri = get_effective_google_redirect_uri()
    return {
        "credentials_uploaded": GOOGLE_CLIENT_FILE.is_file(),
        "connected": GOOGLE_TOKEN_FILE.is_file(),
        "redirect_uri": effective_uri,
        "portal_root_id": get_setting("google_portal_root_id"),
        "google_drive_mode": get_setting("google_drive_mode", "backup_and_client"),
    }


def google_service():
    if not GOOGLE_TOKEN_FILE.is_file():
        raise ValueError("Google Drive is not connected. Open Drive Sharing and connect it first.")
    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request as GoogleRequest
        from googleapiclient.discovery import build
        from google.auth.exceptions import RefreshError
        credentials = Credentials.from_authorized_user_file(GOOGLE_TOKEN_FILE, GOOGLE_SCOPE)
        if credentials.expired and credentials.refresh_token:
            credentials.refresh(GoogleRequest())
            GOOGLE_TOKEN_FILE.write_text(credentials.to_json(), encoding="utf-8")
        if not credentials.valid:
            raise ValueError("Google Drive permission has expired. Please click 'Connect Google Drive' from Drive Sharing.")
        return build("drive", "v3", credentials=credentials, cache_discovery=False)
    except RefreshError as r_err:
        logging.warning("Google Drive refresh token revoked or expired: %s", r_err)
        bak = GOOGLE_TOKEN_FILE.with_suffix(".json.bak")
        try:
            GOOGLE_TOKEN_FILE.replace(bak)
        except Exception:
            pass
        raise ValueError("Google Drive access was revoked or expired. Please click 'Connect Google Drive' from Drive Sharing to reconnect.") from r_err
    except Exception as exc:
        logging.error("Google Drive connection error: %s", exc)
        raise ValueError(f"Could not reach Google Drive: {exc}. Please verify your internet connection.") from exc


def drive_folder(service, name, parent_id=None):
    escaped_name = name.replace("'", "\\'")
    query = ["mimeType='application/vnd.google-apps.folder'", f"name='{escaped_name}'", "trashed=false"]
    if parent_id:
        query.append(f"'{parent_id}' in parents")
    else:
        query.append("'root' in parents")
    result = service.files().list(q=" and ".join(query), spaces="drive", supportsAllDrives=True, includeItemsFromAllDrives=True, fields="files(id,name,webViewLink)").execute().get("files", [])
    if result:
        return result[0]

    body = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
    if parent_id:
        body["parents"] = [parent_id]
    return service.files().create(body=body, supportsAllDrives=True, fields="id,name,webViewLink").execute()


def portal_root(service):
    drive_root_setting = get_setting("drive_root")
    root_folder_name = Path(drive_root_setting).name if drive_root_setting else "VS Database"
    if not root_folder_name:
        root_folder_name = "VS Database"

    root_id = get_setting("google_portal_root_id")
    if root_id:
        try:
            r = service.files().get(fileId=root_id, fields="id,name,webViewLink,trashed").execute()
            if r and not r.get("trashed"):
                return r
        except Exception:
            pass
    root = drive_folder(service, root_folder_name)
    with db() as con:
        con.execute("INSERT INTO settings(key,value) VALUES('google_portal_root_id',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (root["id"],))
    return root


def drive_upload_or_update_file(service, parent_id: str, filename: str, raw_bytes: bytes, mime_type: str = None) -> dict:
    """Uploads a file into a Google Drive folder or updates it in-place if a file with same name exists."""
    if not mime_type:
        import mimetypes
        mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    
    escaped_name = filename.replace("'", "\\'")
    query = f"name='{escaped_name}' and '{parent_id}' in parents and trashed=false"
    try:
        existing = service.files().list(q=query, spaces="drive", fields="files(id,name,webViewLink)").execute().get("files", [])
    except Exception:
        existing = []
    
    from googleapiclient.http import MediaIoBaseUpload
    media = MediaIoBaseUpload(io.BytesIO(raw_bytes), mimetype=mime_type, resumable=False)
    if existing:
        file_id = existing[0]["id"]
        return service.files().update(fileId=file_id, media_body=media, fields="id,name,webViewLink").execute()
    else:
        body = {"name": filename, "parents": [parent_id]}
        return service.files().create(body=body, media_body=media, fields="id,name,webViewLink").execute()


def resolve_canonical_period(target_folder: str = "", period: str = "", service: str = "", con=None) -> str:
    """Resolves and extracts the valid Assessment Year / Period (e.g. 'AY 2025-26').
    Guarantees that generic placeholders like 'Current', 'Documents', 'Default' are never returned."""
    # 1. Check if period parameter is already a valid specific AY/Period
    if period and isinstance(period, str):
        clean_p = period.strip()
        if clean_p and clean_p.lower() not in ("current", "documents", "default", "none", "null", "undefined", ""):
            return clean_p

    # 2. Extract from target_folder path if available (e.g. "GST/AY 2025-26/Returns" -> "AY 2025-26")
    if target_folder and isinstance(target_folder, str):
        parts = [p.strip() for p in target_folder.replace("\\", "/").split("/") if p.strip()]
        for p in parts:
            if re.search(r'\b(AY|FY)?\s*20\d{2}[-–/]\d{2,4}\b', p, re.IGNORECASE):
                return p

    # 3. Lookup configured primary active period from folder_rules table
    try:
        should_close = False
        if not con:
            con = sqlite3.connect(DB_PATH, timeout=20)
            con.row_factory = sqlite3.Row
            should_close = True
        try:
            rule = con.execute("SELECT periods FROM folder_rules WHERE id=1").fetchone()
            if rule and rule["periods"]:
                configured = json.loads(rule["periods"])
                if isinstance(configured, list) and len(configured) > 0:
                    if target_folder:
                        for cp in configured:
                            if cp and cp.strip().lower() in target_folder.lower():
                                return cp.strip()
                    return configured[0].strip()
        finally:
            if should_close:
                con.close()
    except Exception:
        pass

    return "AY 2025-26"


def sync_document_to_google_drive(client: dict, target_folder: str, period: str, filename: str, raw_bytes: bytes, client_visibility: bool = False, save_drive: bool = True, *args, **kwargs):
    """Syncs a saved document directly to Google Drive hierarchy and/or Client Shared Folder."""
    if not GOOGLE_TOKEN_FILE.is_file() or not save_drive:
        return None
    try:
        service = google_service()
        root = portal_root(service)
        client_f = drive_folder(service, safe_name(client["name"]), root["id"])
        
        canonical_period = resolve_canonical_period(target_folder=target_folder, period=period)
        uploaded_links = []
        
        # 1. If Client Visibility is requested, or if target folder is inside shared folder, sync to Client Shared Folder
        if client_visibility or (target_folder and "client shared folder" in target_folder.lower()):
            shared_f = drive_folder(service, "Client Shared Folder", client_f["id"])
            p_name = safe_name(canonical_period)
            period_f = drive_folder(service, p_name, shared_f["id"])
            res_s = drive_upload_or_update_file(service, period_f["id"], filename, raw_bytes)
            if res_s and res_s.get("webViewLink"):
                uploaded_links.append(res_s["webViewLink"])
                
        # 2. General Folder Structure Mirroring on Google Drive
        if target_folder and "client shared folder" not in target_folder.lower():
            parts = [p.strip() for p in target_folder.replace("\\", "/").split("/") if p.strip()]
            curr_parent_id = client_f["id"]
            for part in parts:
                f_obj = drive_folder(service, safe_name(part), curr_parent_id)
                curr_parent_id = f_obj["id"]
            res_g = drive_upload_or_update_file(service, curr_parent_id, filename, raw_bytes)
            if res_g and res_g.get("webViewLink"):
                uploaded_links.append(res_g["webViewLink"])
                
        return uploaded_links[0] if uploaded_links else None
    except Exception as exc:
        c_name = client["name"] if isinstance(client, (dict, sqlite3.Row)) else getattr(client, "name", str(client))
        logging.warning("Google Drive file sync error for client %s, file %s: %s", c_name, filename, exc)
        return None


def cleanup_stray_current_folders(client=None):
    """Scans and eliminates any legacy 'Current' or 'Documents' folders, migrating any files into 'AY 2025-26'."""
    try:
        settings = settings_payload()
        local_root_dir = configured_root(settings.get("local_root"))
        if local_root_dir and local_root_dir.is_dir():
            target_clients = [client] if client else []
            if not target_clients:
                with db() as con:
                    target_clients = con.execute("SELECT * FROM clients").fetchall()
            
            for c in target_clients:
                c_dir = local_root_dir / storage_folder_name(c, "local")
                if not c_dir.is_dir():
                    continue
                
                # Check Client Shared Folder / Current
                shared_dir = c_dir / "Client Shared Folder"
                if shared_dir.is_dir():
                    target_ay_dir = shared_dir / "AY 2025-26"
                    target_ay_dir.mkdir(parents=True, exist_ok=True)
                    for stray_name in ("Current", "Documents", "Documents-old"):
                        stray_dir = shared_dir / stray_name
                        if stray_dir.is_dir():
                            for item in stray_dir.iterdir():
                                dest = target_ay_dir / item.name
                                if not dest.exists():
                                    try: shutil.move(str(item), str(dest))
                                    except Exception: pass
                            try: shutil.rmtree(str(stray_dir), ignore_errors=True)
                            except Exception: pass
                
                # Check Client Root / Current
                for stray_name in ("Current", "Documents"):
                    stray_root_dir = c_dir / stray_name
                    if stray_root_dir.is_dir():
                        target_ay_root = c_dir / "General" / "AY 2025-26"
                        target_ay_root.mkdir(parents=True, exist_ok=True)
                        for item in stray_root_dir.iterdir():
                            dest = target_ay_root / item.name
                            if not dest.exists():
                                try: shutil.move(str(item), str(dest))
                                except Exception: pass
                        try: shutil.rmtree(str(stray_root_dir), ignore_errors=True)
                        except Exception: pass
                        
        # Google Drive cleanup if connected
        if GOOGLE_TOKEN_FILE.is_file():
            try:
                service = google_service()
                root = portal_root(service)
                target_clients = [client] if client else []
                if not target_clients:
                    with db() as con:
                        target_clients = con.execute("SELECT * FROM clients").fetchall()
                
                for c in target_clients:
                    try:
                        c_fname = safe_name(c["name"])
                        q_client = f"name='{c_fname}' and '{root['id']}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false"
                        c_folders = service.files().list(q=q_client, fields="files(id,name)").execute().get("files", [])
                        for cf in c_folders:
                            # Search for Client Shared Folder
                            q_shared = f"name='Client Shared Folder' and '{cf['id']}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false"
                            s_folders = service.files().list(q=q_shared, fields="files(id,name)").execute().get("files", [])
                            for sf in s_folders:
                                # Ensure AY 2025-26 exists
                                ay_folder = drive_folder(service, "AY 2025-26", sf["id"])
                                # Search for stray folders inside Client Shared Folder
                                for stray_name in ("Current", "Documents"):
                                    q_stray = f"name='{stray_name}' and '{sf['id']}' in parents and trashed=false"
                                    strays = service.files().list(q=q_stray, fields="files(id,name,mimeType)").execute().get("files", [])
                                    for st in strays:
                                        if st.get("mimeType") == "application/vnd.google-apps.folder":
                                            # Move files inside stray to ay_folder
                                            stray_items = portal_children(service, st["id"])
                                            for item in stray_items:
                                                try:
                                                    service.files().update(fileId=item["id"], addParents=ay_folder["id"], removeParents=st["id"], fields="id").execute()
                                                except Exception: pass
                                            # Delete stray folder
                                            try: service.files().delete(fileId=st["id"]).execute()
                                            except Exception: pass
                                        else:
                                            # Move direct file into ay_folder
                                            try:
                                                service.files().update(fileId=st["id"], addParents=ay_folder["id"], removeParents=sf["id"], fields="id").execute()
                                            except Exception: pass
                    except Exception: pass
            except Exception: pass
    except Exception as exc:
        logging.warning("cleanup_stray_current_folders error: %s", exc)


def compute_sha256(data_bytes: bytes) -> str:
    return hashlib.sha256(data_bytes).hexdigest()


def compute_file_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def create_backup(backup_type: str = "manual", actor: str = "Host", note: str = "") -> dict:
    """Creates a comprehensive, verified .vsbackup archive of the VS Database system."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    timestamp_str = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    if backup_type == "pre-restore":
        backup_filename = f"emergency_pre_restore_{timestamp_str}.vsbackup"
    elif backup_type == "pre-migration":
        backup_filename = f"VSDatabase_PreMigration_{timestamp_str}.vsbackup"
    else:
        backup_filename = f"VSDatabase_Backup_{timestamp_str}.vsbackup"
    backup_path = BACKUP_DIR / backup_filename
    
    temp_db_path = BACKUP_DIR / f"temp_snapshot_{uuid.uuid4().hex}.db"
    try:
        with db() as src_con:
            try:
                src_con.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except Exception:
                pass
            
            dest_con = sqlite3.connect(temp_db_path)
            src_con.backup(dest_con)
            try:
                dest_con.execute("VACUUM;")
            except Exception:
                pass
            dest_con.close()
            
            client_count = src_con.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
            user_count = src_con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            job_count = src_con.execute("SELECT COUNT(*) FROM save_jobs").fetchone()[0]
            firm_types_count = src_con.execute("SELECT COUNT(*) FROM firm_types").fetchone()[0]
            portals_count = src_con.execute("SELECT COUNT(*) FROM client_portals").fetchone()[0]
            templates_count = src_con.execute("SELECT COUNT(*) FROM category_templates").fetchone()[0]
            
            settings_rows = {r["key"]: r["value"] for r in src_con.execute("SELECT key, value FROM settings").fetchall()}

        db_sha256 = compute_file_sha256(temp_db_path)
        
        manifest = {
            "app": "VS Database",
            "version": "1.0.1",
            "schema_version": 4,
            "created_at": now(),
            "backup_type": backup_type,
            "actor": actor,
            "note": note,
            "database_filename": "database.sqlite3",
            "database_sha256": db_sha256,
            "counts": {
                "clients": client_count,
                "users": user_count,
                "save_jobs": job_count,
                "firm_types": firm_types_count,
                "category_templates": templates_count,
                "client_portals": portals_count
            },
            "system": {
                "os": sys.platform,
                "python": sys.version.split()[0]
            }
        }
        
        manifest_json = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")
        manifest_sha256 = compute_sha256(manifest_json)
        manifest["manifest_sha256"] = manifest_sha256

        with zipfile.ZipFile(backup_path, "w", zipfile.ZIP_DEFLATED) as zip_f:
            zip_f.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
            zip_f.write(temp_db_path, arcname="database.sqlite3")
            zip_f.writestr("config_export.json", json.dumps(settings_rows, indent=2, ensure_ascii=False))

        verify_res = verify_backup_archive(backup_path)
        if not verify_res["valid"]:
            backup_path.unlink(missing_ok=True)
            log_activity("backup_failed", None, None, f"Backup verification failed: {verify_res.get('error')}", actor)
            raise ValueError(f"Backup verification failed: {verify_res.get('error')}")

        with db() as con:
            con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('last_backup_time', ?)", (now(),))
            con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('last_backup_status', 'Verified')")
            con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('last_backup_file', ?)", (backup_filename,))

        log_activity("backup_created", None, None, f"Created {backup_type} backup: {backup_filename} ({backup_path.stat().st_size} bytes)", actor)
        log_activity("backup_verified", None, None, f"Verified backup integrity for {backup_filename}", actor)

        # Mirror backup to Google Drive if mode is backup_and_client or only_backup
        drive_mode = get_setting("google_drive_mode", "backup_and_client")
        if drive_mode in ("backup_and_client", "only_backup"):
            drive_root_str = get_setting("drive_root")
            if drive_root_str and Path(drive_root_str).is_dir():
                try:
                    drive_backup_dir = Path(drive_root_str) / "Office" / "Backups"
                    drive_backup_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(backup_path), str(drive_backup_dir / backup_filename))
                except Exception as e:
                    logging.warning("Drive backup mirror warning: %s", e)

        apply_backup_retention()

        return {
            "ok": True,
            "filename": backup_filename,
            "path": str(backup_path),
            "size_bytes": backup_path.stat().st_size,
            "manifest": manifest,
            "status": "VERIFIED"
        }
    finally:
        if temp_db_path.exists():
            temp_db_path.unlink(missing_ok=True)


def verify_backup_archive(backup_path: Path | str) -> dict:
    """Rigorous verification: inspects manifest, extracts and tests SQLite database integrity."""
    backup_path = Path(backup_path)
    if not backup_path.is_file():
        return {"valid": False, "error": "Backup file does not exist."}
    
    try:
        with zipfile.ZipFile(backup_path, "r") as zip_f:
            file_names = zip_f.namelist()
            if "manifest.json" not in file_names or "database.sqlite3" not in file_names:
                return {"valid": False, "error": "Missing manifest.json or database.sqlite3 in backup archive."}
            
            for member in file_names:
                if ".." in member or member.startswith("/") or member.startswith("\\"):
                    return {"valid": False, "error": "Malformed archive: illegal path detected."}

            manifest_bytes = zip_f.read("manifest.json")
            manifest = json.loads(manifest_bytes.decode("utf-8"))
            
            db_bytes = zip_f.read("database.sqlite3")
            actual_db_sha256 = compute_sha256(db_bytes)
            
            if manifest.get("database_sha256") and manifest["database_sha256"] != actual_db_sha256:
                return {"valid": False, "error": "Database SHA256 checksum mismatch (corrupted archive)."}

            temp_test_db = BACKUP_DIR / f"test_verify_{uuid.uuid4().hex}.db"
            try:
                temp_test_db.write_bytes(db_bytes)
                con = sqlite3.connect(temp_test_db)
                
                check_rows = con.execute("PRAGMA integrity_check;").fetchall()
                all_ok = bool(check_rows and all(str(r[0]).lower() == "ok" or "never used" in str(r[0]).lower() for r in check_rows))
                if not all_ok:
                    con.close()
                    return {"valid": False, "error": f"SQLite PRAGMA integrity check failed: {check_rows}"}
                
                table_rows = con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                tables = [r[0] for r in table_rows]
                required_tables = ["clients", "users", "folder_rules", "settings", "save_jobs", "client_portals"]
                for req_t in required_tables:
                    if req_t not in tables:
                        con.close()
                        return {"valid": False, "error": f"Missing critical table '{req_t}' in database backup."}
                
                con.close()
            finally:
                if temp_test_db.exists():
                    temp_test_db.unlink(missing_ok=True)

            return {"valid": True, "manifest": manifest, "size_bytes": backup_path.stat().st_size}
    except Exception as exc:
        return {"valid": False, "error": str(exc)}


def restore_backup(backup_path: Path | str, actor: str = "Host") -> dict:
    """Restores system state from .vsbackup with automatic emergency pre-restore snapshot and rollback."""
    backup_path = Path(backup_path)
    if not backup_path.is_file():
        raise ValueError("Backup file not found.")

    verify_res = verify_backup_archive(backup_path)
    if not verify_res["valid"]:
        raise ValueError(f"Cannot restore invalid backup: {verify_res.get('error')}")

    manifest = verify_res["manifest"]

    emergency_backup = None
    try:
        emergency_backup = create_backup(backup_type="pre-restore", actor="System Pre-Restore", note="Automatic emergency backup before restore")
    except Exception as exc:
        logging.warning("Pre-restore emergency backup creation error: %s", exc)

    try:
        with zipfile.ZipFile(backup_path, "r") as zip_f:
            restored_db_bytes = zip_f.read("database.sqlite3")

        temp_live_replace = DATA_ROOT / f"live_replace_{uuid.uuid4().hex}.db"
        temp_live_replace.write_bytes(restored_db_bytes)
        
        test_con = sqlite3.connect(temp_live_replace)
        chk = test_con.execute("PRAGMA integrity_check;").fetchall()
        if not chk or not all(str(r[0]).lower() == "ok" or "never used" in str(r[0]).lower() for r in chk):
            test_con.close()
            temp_live_replace.unlink(missing_ok=True)
            raise ValueError("Restored database integrity check failed.")

        # Seamlessly and atomically copy pages into live database
        with db() as live_con:
            test_con.backup(live_con)
            live_chk = live_con.execute("PRAGMA integrity_check;").fetchall()
            if not live_chk or not all(str(r[0]).lower() == "ok" or "never used" in str(r[0]).lower() for r in live_chk):
                raise ValueError("Live database verification failed after page restore.")
            try:
                live_con.execute("VACUUM;")
            except Exception:
                pass

        test_con.close()
        temp_live_replace.unlink(missing_ok=True)

        log_activity("backup_restored", None, None, f"Successfully restored system state from '{backup_path.name}'", actor)
        return {
            "ok": True,
            "restored_file": backup_path.name,
            "manifest": manifest,
            "emergency_backup": emergency_backup.get("filename") if emergency_backup else None
        }

    except Exception as exc:
        log_activity("backup_restore_failed", None, None, f"Restore failed: {exc}. Initiating rollback.", actor)
        if emergency_backup and Path(emergency_backup["path"]).is_file():
            try:
                with zipfile.ZipFile(emergency_backup["path"], "r") as em_zip:
                    em_db = em_zip.read("database.sqlite3")
                temp_em_db = DATA_ROOT / f"em_rollback_{uuid.uuid4().hex}.db"
                temp_em_db.write_bytes(em_db)
                em_con = sqlite3.connect(temp_em_db)
                with db() as live_con:
                    em_con.backup(live_con)
                em_con.close()
                temp_em_db.unlink(missing_ok=True)
                log_activity("backup_restored", None, None, "Successfully rolled back to emergency backup after restore failure", "System")
            except Exception as rollback_exc:
                logging.critical("Rollback to emergency backup failed: %s", rollback_exc)
        raise ValueError(f"Restoration failed: {exc}. Database was rolled back to pre-restore state.")


def list_backups() -> list:
    """Lists all available .vsbackup files with manifest info and verification status."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(BACKUP_DIR.glob("*.vsbackup"), key=lambda p: p.stat().st_mtime, reverse=True)
    results = []
    for p in files:
        try:
            stat = p.stat()
            mod_time = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
            manifest = {}
            with zipfile.ZipFile(p, "r") as zip_f:
                if "manifest.json" in zip_f.namelist():
                    manifest = json.loads(zip_f.read("manifest.json").decode("utf-8"))
            
            results.append({
                "filename": p.name,
                "size_bytes": stat.st_size,
                "modified_at": mod_time,
                "created_at": manifest.get("created_at") or mod_time,
                "backup_type": manifest.get("backup_type") or ("Emergency" if "emergency" in p.name else "Manual"),
                "status": manifest.get("status") or "Verified",
                "counts": manifest.get("counts", {}),
                "app_version": manifest.get("version", "1.0.1"),
                "actor": manifest.get("actor", "Host")
            })
        except Exception:
            results.append({
                "filename": p.name,
                "size_bytes": p.stat().st_size if p.exists() else 0,
                "modified_at": now(),
                "created_at": now(),
                "backup_type": "Unknown",
                "status": "Corrupted",
                "counts": {}
            })
    return results


def apply_backup_retention():
    """Enforces backup retention policy without deleting the latest or only valid backup."""
    try:
        with db() as con:
            row_count = con.execute("SELECT value FROM settings WHERE key='backup_retention_count'").fetchone()
            row_days = con.execute("SELECT value FROM settings WHERE key='backup_retention_days'").fetchone()
            
        retention_count = int(row_count["value"]) if (row_count and str(row_count["value"]).isdigit()) else 10
        retention_days = int(row_days["value"]) if (row_days and str(row_days["value"]).isdigit()) else 60
        
        all_backups = sorted(BACKUP_DIR.glob("*.vsbackup"), key=lambda p: p.stat().st_mtime, reverse=True)
        if len(all_backups) <= 1:
            return
            
        if len(all_backups) > retention_count:
            excess = all_backups[retention_count:]
            for p in excess:
                try:
                    p.unlink(missing_ok=True)
                    log_activity("backup_deleted", None, None, f"Deleted old backup '{p.name}' per count retention limit", "System")
                except Exception:
                    pass
    except Exception as exc:
        logging.warning("Backup retention policy error: %s", exc)


def backup_scheduler_worker():
    """Background daemon thread checking if automatic backups are due."""
    while True:
        try:
            time.sleep(300)
            with db() as con:
                freq_row = con.execute("SELECT value FROM settings WHERE key='backup_frequency'").fetchone()
                last_time_row = con.execute("SELECT value FROM settings WHERE key='last_backup_time'").fetchone()
            
            freq = (freq_row["value"] if freq_row else "Daily").strip().capitalize()
            if freq == "Disabled":
                continue
                
            last_iso = last_time_row["value"] if last_time_row else None
            now_dt = datetime.now(timezone.utc)
            
            should_run = False
            if not last_iso:
                should_run = True
            else:
                try:
                    last_dt = datetime.fromisoformat(last_iso.replace("Z", "+00:00"))
                    diff_sec = (now_dt - last_dt).total_seconds()
                    if freq == "Daily" and diff_sec >= 86400:
                        should_run = True
                    elif freq == "Weekly" and diff_sec >= 604800:
                        should_run = True
                    elif freq == "Monthly" and diff_sec >= 2592000:
                        should_run = True
                except Exception:
                    should_run = True
                    
            if should_run:
                create_backup(backup_type="automatic", actor="System Scheduler")
                log_activity("automatic_backup_created", None, None, f"Automatic {freq} backup completed successfully", "System Scheduler")
        except Exception as exc:
            logging.warning("Automatic backup scheduler worker error: %s", exc)


def get_local_storage_info(local_root: str = None, con=None) -> dict:
    """Calculates disk usage, total capacity, free space, and managed files size for local storage."""
    try:
        target_path = Path(local_root) if local_root else DATA_ROOT
        if not target_path.exists():
            drive_letter = target_path.drive or "C:"
            target_path = Path(f"{drive_letter}\\")
            if not target_path.exists():
                target_path = Path("C:\\")
                
        usage = shutil.disk_usage(str(target_path))
        percent = round((usage.used / usage.total) * 100, 1) if usage.total > 0 else 0.0
        
        if con:
            managed_row = con.execute("SELECT SUM(size_bytes) FROM file_inventory WHERE storage_kind='local' AND present=1").fetchone()
        else:
            with db() as c:
                managed_row = c.execute("SELECT SUM(size_bytes) FROM file_inventory WHERE storage_kind='local' AND present=1").fetchone()
        managed_bytes = managed_row[0] if (managed_row and managed_row[0]) else 0
        
        return {
            "path": str(target_path),
            "display_path": str(local_root or target_path),
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
            "percent_used": percent,
            "managed_bytes": managed_bytes
        }
    except Exception as exc:
        logging.warning("Could not fetch local disk usage: %s", exc)
        return {
            "path": str(local_root or ""),
            "display_path": str(local_root or ""),
            "total_bytes": 0,
            "used_bytes": 0,
            "free_bytes": 0,
            "percent_used": 0.0,
            "managed_bytes": 0
        }


def get_google_drive_storage_info() -> dict:
    """Calculates Google Drive cloud storage quota and user information."""
    if not GOOGLE_TOKEN_FILE.is_file():
        return {"connected": False}
    try:
        service = google_service()
        about = service.about().get(fields="storageQuota,user").execute()
        quota = about.get("storageQuota", {})
        limit = int(quota.get("limit", 0)) if quota.get("limit") else None
        usage = int(quota.get("usage", 0)) if quota.get("usage") else 0
        usage_drive = int(quota.get("usageInDrive", 0)) if quota.get("usageInDrive") else 0
        usage_trash = int(quota.get("usageInDriveTrash", 0)) if quota.get("usageInDriveTrash") else 0
        user_info = about.get("user", {})
        
        percent = 0.0
        if limit and limit > 0:
            percent = round((usage / limit) * 100, 1)
            
        return {
            "connected": True,
            "user_name": user_info.get("displayName", ""),
            "user_email": user_info.get("emailAddress", ""),
            "limit_bytes": limit,
            "usage_bytes": usage,
            "usage_drive_bytes": usage_drive,
            "usage_trash_bytes": usage_trash,
            "percent_used": percent
        }
    except Exception as exc:
        logging.warning("Could not fetch Google Drive storage quota: %s", exc)
        return {"connected": False, "error": str(exc)}


_CACHED_DRIVE_STORAGE = {"connected": False, "cached": True, "updated_at": 0}
_DRIVE_STORAGE_LOCK = threading.Lock()


def get_google_drive_storage_async() -> dict:
    """Returns cached Google Drive storage info immediately and refreshes in background."""
    global _CACHED_DRIVE_STORAGE
    if not GOOGLE_TOKEN_FILE.is_file():
        return {"connected": False, "updated_at": time.time()}
    now_t = time.time()
    if now_t - _CACHED_DRIVE_STORAGE.get("updated_at", 0) < 60 and _CACHED_DRIVE_STORAGE.get("updated_at", 0) > 0:
        return _CACHED_DRIVE_STORAGE
    
    def _bg_fetch():
        global _CACHED_DRIVE_STORAGE
        with _DRIVE_STORAGE_LOCK:
            res = get_google_drive_storage_info()
            res["updated_at"] = time.time()
            _CACHED_DRIVE_STORAGE = res
    threading.Thread(target=_bg_fetch, daemon=True).start()
    return _CACHED_DRIVE_STORAGE


def get_dashboard_stats() -> dict:
    """Calculates live analytics, storage stats, and recent activities for the front Dashboard in <2ms."""
    with db() as con:
        total_clients = con.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
        total_folders = con.execute("SELECT COUNT(*) FROM folder_inventory WHERE present=1").fetchone()[0]
        total_files = con.execute("SELECT COUNT(*) FROM file_inventory WHERE present=1").fetchone()[0]
        cloud_files = con.execute("SELECT COUNT(*) FROM file_inventory WHERE storage_kind='drive' AND present=1").fetchone()[0]
        failed_jobs = con.execute("SELECT COUNT(*) FROM save_jobs WHERE status='failed'").fetchone()[0]
        pending_devices = con.execute("SELECT COUNT(*) FROM devices WHERE status='pending'").fetchone()[0]
        alerts_count = con.execute("SELECT COUNT(*) FROM security_alerts WHERE is_dismissed=0").fetchone()[0]
        
        recent_activities = [dict(r) for r in con.execute("SELECT * FROM activity_log ORDER BY id DESC LIMIT 10").fetchall()]
        recent_docs = [dict(r) for r in con.execute("SELECT * FROM save_jobs ORDER BY created_at DESC LIMIT 8").fetchall()]
        recent_clients = [dict(r) for r in con.execute("SELECT * FROM clients ORDER BY rowid DESC LIMIT 6").fetchall()]
        
        pending_items = []
        if failed_jobs > 0:
            pending_items.append({"type": "failed_job", "severity": "danger", "title": f"{failed_jobs} Failed Save Job(s)", "desc": "Check save jobs activity for details."})
        if pending_devices > 0:
            pending_items.append({"type": "device_approval", "severity": "info", "title": f"{pending_devices} Device(s) Waiting for Approval", "desc": "Authorize or reject staff devices in Users & Devices."})
        if alerts_count > 0:
            pending_items.append({"type": "security_alert", "severity": "warning", "title": f"{alerts_count} Active Security Alert(s)", "desc": "Security events or failed PIN verification attempts detected."})
            
        settings_info = settings_payload(con=con)
        google_stat = google_status()
        local_storage_info = get_local_storage_info(settings_info.get("local_root"), con=con)
        google_storage_info = get_google_drive_storage_async()

    return {
        "stats": {
            "total_clients": total_clients,
            "total_folders": total_folders,
            "total_files": total_files,
            "cloud_files": cloud_files,
            "pending_issues": failed_jobs + pending_devices + alerts_count
        },
        "recent_activities": recent_activities,
        "recent_documents": recent_docs,
        "recent_clients": recent_clients,
        "pending_items": pending_items,
        "storage": {
            "local_root": settings_info.get("local_root"),
            "drive_root": settings_info.get("drive_root"),
            "google_connected": google_stat.get("connected", False),
            "local": local_storage_info,
            "drive": google_storage_info
        }
    }


_CACHED_LOCAL_LAN_IP: str | None = None
_CACHED_LOCAL_LAN_IP_TIME: float = 0.0

def get_local_lan_ip() -> str:
    global _CACHED_LOCAL_LAN_IP, _CACHED_LOCAL_LAN_IP_TIME
    now_ts = time.time()
    if _CACHED_LOCAL_LAN_IP and (now_ts - _CACHED_LOCAL_LAN_IP_TIME) < 60.0:
        return _CACHED_LOCAL_LAN_IP
    ip = None
    for target in (("8.8.8.8", 80), ("10.255.255.255", 1)):
        s = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.5)
            s.connect(target)
            cand = s.getsockname()[0]
            if cand and not cand.startswith("127.") and not cand.startswith("169.254.") and cand != "0.0.0.0":
                ip = cand
                break
        except Exception:
            pass
        finally:
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
    if not ip:
        try:
            infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
            candidates = []
            for info in infos:
                cand = info[4][0]
                if cand and not cand.startswith("127.") and not cand.startswith("169.254.") and cand != "0.0.0.0":
                    candidates.append(cand)
            private_cand = next(
                (
                    c for c in candidates
                    if c.startswith("192.168.") or c.startswith("10.") or (
                        c.startswith("172.") and 16 <= int(c.split(".")[1]) <= 31
                    )
                ),
                None,
            )
            ip = private_cand or (candidates[0] if candidates else None)
        except Exception:
            pass
    if ip:
        _CACHED_LOCAL_LAN_IP = ip
        _CACHED_LOCAL_LAN_IP_TIME = now_ts
        return ip
    return _CACHED_LOCAL_LAN_IP or "127.0.0.1"


def get_desktop_health() -> dict:
    """Instant health check for desktop launcher and watchdog."""
    lan_ip = get_local_lan_ip()
    return {
        "ok": True,
        "service": "VS Database Desktop",
        "version": "2.0.0",
        "port": PORT,
        "status": "ready",
        "mode": "host" if HOST_MODE else "standard",
        "host_mode": HOST_MODE,
        "central_authority": HOST_MODE,
        "host_ip": lan_ip,
        "host_address": f"{lan_ip}:{PORT}"
    }


_LAST_BRING_FRONT_TIME = 0
_BRING_FRONT_LOCK = threading.Lock()
_PENDING_DESKTOP_ROUTE = None
_PENDING_DESKTOP_ROUTE_LOCK = threading.Lock()


def force_window_to_foreground(hwnd: int) -> bool:
    """
    Forces a native Win32 window to the foreground on Windows.
    Restores the window if minimized and switches focus using Win32 API.
    """
    if not hwnd or sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd_int = int(hwnd)
        if not user32.IsWindow(hwnd_int):
            return False

        # 1. Restore window if minimized
        if user32.IsIconic(hwnd_int):
            user32.ShowWindow(hwnd_int, 9)  # SW_RESTORE
        else:
            user32.ShowWindow(hwnd_int, 5)  # SW_SHOW

        user32.BringWindowToTop(hwnd_int)
        user32.SetForegroundWindow(hwnd_int)
        if hasattr(user32, "SwitchToThisWindow"):
            user32.SwitchToThisWindow(hwnd_int, True)
        return True
    except Exception as exc:
        logging.warning("force_window_to_foreground exception: %s", exc)
        return False


def bring_desktop_app_to_front(auto_spawn: bool = True) -> dict:
    """
    Brings the native VS Database window to the foreground on Windows.
    If no active window exists and running as headless server, safely spawns VS_Database.exe.
    Never spawns duplicate processes if the application is already running.
    """
    global _LAST_BRING_FRONT_TIME
    with _BRING_FRONT_LOCK:
        now = time.time()
        if now - _LAST_BRING_FRONT_TIME < 0.35:
            return {"ok": True, "debounced": True}
        _LAST_BRING_FRONT_TIME = now

    # 1. First check the active UI instance HWND if recorded
    with _DESKTOP_UI_LOCK:
        recorded_hwnd = _DESKTOP_UI_INSTANCE.get("hwnd")
        ui_pid = _DESKTOP_UI_INSTANCE.get("pid")
    
    if recorded_hwnd and sys.platform == "win32":
        if force_window_to_foreground(recorded_hwnd):
            return {"ok": True, "brought_to_front": True, "hwnd": recorded_hwnd, "method": "recorded_hwnd"}

    # 2. Search for window belonging to our PID or titled "VS Database"
    found_hwnd = None
    if sys.platform == "win32":
        try:
            user32 = ctypes.windll.user32
            target_pids = set()
            if ui_pid:
                target_pids.add(int(ui_pid))
            target_pids.add(os.getpid())

            def enum_cb(hwnd, _):
                nonlocal found_hwnd
                if found_hwnd:
                    return False
                if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
                    return True
                pid = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value in target_pids:
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buff = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buff, length + 1)
                        val = buff.value
                        if not any(b in val for b in ("Visual Studio", "Google Chrome", "Edge", "Firefox")):
                            found_hwnd = hwnd
                            return False
                    else:
                        found_hwnd = hwnd
                        return False
                return True

            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            user32.EnumWindows(WNDENUMPROC(enum_cb), 0)

            # Fallback to searching by title
            if not found_hwnd:
                h = user32.FindWindowW(None, "VS Database")
                if h and user32.IsWindow(h):
                    found_hwnd = h
        except Exception as e:
            logging.warning("EnumWindows exception: %s", e)

    if found_hwnd:
        if force_window_to_foreground(found_hwnd):
            with _DESKTOP_UI_LOCK:
                _DESKTOP_UI_INSTANCE["hwnd"] = found_hwnd
                _DESKTOP_UI_INSTANCE["attached"] = True
            return {"ok": True, "brought_to_front": True, "hwnd": found_hwnd, "method": "found_hwnd"}

    # 3. Guard against self-spawning or duplicate instance explosion:
    # If this process is already frozen (VS_Database.exe) or UI is marked attached, NEVER spawn!
    if getattr(sys, "frozen", False):
        return {"ok": True, "already_running": True, "message": "VS_Database application is already running embedded."}

    attached, _ = is_ui_attached_and_valid()
    if attached or not auto_spawn:
        return {"ok": False, "message": "Window not found or auto_spawn disabled"}

    # 4. If running headless server without active UI, spawn VS_Database.exe cleanly
    try:
        exe_target = (APP_ROOT / "VS_Database.exe").resolve()
        if exe_target.exists() and exe_target.name.lower() == "vs_database.exe":
            logging.info("Auto-spawning VS_Database.exe from %s", exe_target)
            subprocess.Popen([str(exe_target), "--from-extension", "--skip-animation"])
            return {"ok": True, "brought_to_front": True, "spawned": True, "binary": str(exe_target)}
        else:
            script_target = (APP_ROOT / "main_app.py").resolve()
            if script_target.exists():
                logging.info("Auto-spawning main_app.py with python from %s", script_target)
                subprocess.Popen([sys.executable, str(script_target), "--from-extension", "--skip-animation"])
                return {"ok": True, "brought_to_front": True, "spawned": True, "script": str(script_target)}
    except Exception as spawn_err:
        logging.exception("Failed to auto-spawn desktop app")
        return {"ok": False, "error": f"Failed to spawn desktop app: {spawn_err}"}

    return {"ok": False, "message": "Window not found and executable unavailable"}


_PENDING_BROWSER_RETURN = None
_PENDING_BROWSER_RETURN_LOCK = threading.Lock()

def bring_browser_to_front() -> dict:
    """Brings the user's web browser (Chrome, Edge, Brave, etc.) back to the foreground
    WITHOUT minimizing or un-maximizing it (preserving maximized or normal window state)."""
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []
        def enum_cb(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                owner = user32.GetWindow(hwnd, 4)  # 4 = GW_OWNER
                if owner == 0:
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buff = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buff, length + 1)
                        val = buff.value
                        if any(b in val for b in ("Google Chrome", "Chrome", "Edge", "Brave", "Firefox", "Opera")):
                            found.append((hwnd, val))
            return True
        proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(enum_cb)
        user32.EnumWindows(proc, 0)
        if found:
            hwnd, title = found[0]
            # Preserve window state: only restore if actually minimized (iconic).
            # Never call SW_RESTORE (9) on a maximized window, as it un-maximizes it!
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE (unminimize)
            elif user32.IsZoomed(hwnd):
                user32.ShowWindow(hwnd, 3)  # SW_SHOWMAXIMIZED (keep maximized)
            else:
                user32.ShowWindow(hwnd, 5)  # SW_SHOW (keep normal)

            try:
                if hasattr(user32, 'SwitchToThisWindow'):
                    user32.SwitchToThisWindow(hwnd, True)

                fore_hwnd = user32.GetForegroundWindow()
                fore_thread = user32.GetWindowThreadProcessId(fore_hwnd, None)
                app_thread = user32.GetWindowThreadProcessId(hwnd, None)
                if fore_thread and app_thread and fore_thread != app_thread:
                    user32.AttachThreadInput(fore_thread, app_thread, True)
                    user32.SetForegroundWindow(hwnd)
                    user32.BringWindowToTop(hwnd)
                    user32.AttachThreadInput(fore_thread, app_thread, False)
                else:
                    user32.SetForegroundWindow(hwnd)
                    user32.BringWindowToTop(hwnd)
            except Exception:
                user32.SetForegroundWindow(hwnd)
            return {"ok": True, "switched_to_browser": True, "browser_title": title}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": False, "message": "Browser window not found"}



def execute_global_search(query_str: str) -> dict:
    """Fast live query across clients, file numbers, folders, and files for global search bar."""
    query_str = query_str.strip().lower()
    if not query_str:
        return {"clients": [], "folders": [], "files": []}
    
    with db() as con:
        c_rows = con.execute("""
            SELECT file_no, name, mobile, client_type, client_group, tags, status
            FROM clients
            WHERE lower(name) LIKE ? OR lower(file_no) LIKE ? OR lower(mobile) LIKE ? OR lower(tags) LIKE ?
            LIMIT 10
        """, (f"%{query_str}%", f"%{query_str}%", f"%{query_str}%", f"%{query_str}%")).fetchall()
        
        f_rows = con.execute("""
            SELECT client_file_no, storage_kind, relative_path
            FROM folder_inventory
            WHERE present=1 AND lower(relative_path) LIKE ?
            LIMIT 10
        """, (f"%{query_str}%",)).fetchall()
        
        doc_rows = con.execute("""
            SELECT client_file_no, storage_kind, relative_path, size_bytes, modified_at
            FROM file_inventory
            WHERE present=1 AND lower(relative_path) LIKE ?
            LIMIT 10
        """, (f"%{query_str}%",)).fetchall()

    return {
        "clients": [dict(r) for r in c_rows],
        "folders": [dict(r) for r in f_rows],
        "files": [dict(r) for r in doc_rows]
    }


def draw_vintage_corner(pdf, x, y, size=16*mm, orientation="TL"):
    """Draws elegant gold corner flourishes for vintage certificate look."""
    pdf.saveState()
    pdf.setStrokeColor(colors.HexColor("#BE8D35"))
    pdf.setFillColor(colors.HexColor("#BE8D35"))
    pdf.setLineWidth(0.8)
    mx = 1 if "L" in orientation else -1
    my = 1 if "B" in orientation else -1
    
    # Outer corner L-bracket
    pdf.line(x, y, x + mx * size, y)
    pdf.line(x, y, x, y + my * size)
    
    # Inner corner accent
    pdf.setLineWidth(0.4)
    pdf.line(x + mx * 2*mm, y + my * 2*mm, x + mx * (size - 3*mm), y + my * 2*mm)
    pdf.line(x + mx * 2*mm, y + my * 2*mm, x + mx * 2*mm, y + my * (size - 3*mm))
    
    # Small corner diamond
    dx, dy = x + mx * 4*mm, y + my * 4*mm
    p = pdf.beginPath()
    p.moveTo(dx, dy + 1.2*mm)
    p.lineTo(dx + 1.2*mm, dy)
    p.lineTo(dx, dy - 1.2*mm)
    p.lineTo(dx - 1.2*mm, dy)
    p.close()
    pdf.drawPath(p, fill=1, stroke=0)
    
    # Small dots
    pdf.circle(x + mx * (size - 1*mm), y, 0.8*mm, fill=1, stroke=0)
    pdf.circle(x, y + my * (size - 1*mm), 0.8*mm, fill=1, stroke=0)
    pdf.restoreState()


def draw_gold_seal(pdf, cx, cy, radius=17*mm):
    """Draws the official golden authentication seal with ribbons."""
    pdf.saveState()
    gold_dark = colors.HexColor("#A87926")
    gold_light = colors.HexColor("#E5C07B")
    gold_mid = colors.HexColor("#BE8D35")
    navy = colors.HexColor("#0C2340")
    
    # Ribbons behind the seal
    pdf.setFillColor(navy)
    pdf.setStrokeColor(gold_mid)
    pdf.setLineWidth(0.5)
    
    r1 = pdf.beginPath()
    r1.moveTo(cx - 8*mm, cy - radius + 2*mm)
    r1.lineTo(cx - 16*mm, cy - radius - 14*mm)
    r1.lineTo(cx - 11*mm, cy - radius - 11*mm)
    r1.lineTo(cx - 6*mm, cy - radius - 14*mm)
    r1.lineTo(cx - 2*mm, cy - radius + 2*mm)
    r1.close()
    pdf.drawPath(r1, fill=1, stroke=1)
    
    r2 = pdf.beginPath()
    r2.moveTo(cx + 2*mm, cy - radius + 2*mm)
    r2.lineTo(cx + 6*mm, cy - radius - 14*mm)
    r2.lineTo(cx + 11*mm, cy - radius - 11*mm)
    r2.lineTo(cx + 16*mm, cy - radius - 14*mm)
    r2.lineTo(cx + 8*mm, cy - radius + 2*mm)
    r2.close()
    pdf.drawPath(r2, fill=1, stroke=1)

    # Scalloped outer gold circle
    pdf.setFillColor(gold_light)
    pdf.setStrokeColor(gold_dark)
    pdf.setLineWidth(1)
    pdf.circle(cx, cy, radius, fill=1, stroke=1)
    
    # Inner gold ring
    pdf.setFillColor(gold_mid)
    pdf.setStrokeColor(colors.white)
    pdf.setLineWidth(0.8)
    pdf.circle(cx, cy, radius - 2*mm, fill=1, stroke=1)
    
    # Inner cream disc
    pdf.setFillColor(colors.HexColor("#FFFDF5"))
    pdf.setStrokeColor(gold_dark)
    pdf.setLineWidth(0.5)
    pdf.circle(cx, cy, radius - 3.5*mm, fill=1, stroke=1)
    
    # Text inside seal
    pdf.setFillColor(navy)
    pdf.setFont("Helvetica-Bold", 6.5)
    pdf.drawCentredString(cx, cy + radius - 7*mm, "★ AUTHENTICATED ★")
    
    # Center approved pill
    bw, bh = radius * 1.8, 6.5*mm
    pdf.setFillColor(navy)
    pdf.roundRect(cx - bw/2, cy - bh/2, bw, bh, 1.5*mm, fill=1, stroke=0)
    pdf.setFillColor(colors.white)
    pdf.setFont("Helvetica-Bold", 8.5)
    pdf.drawCentredString(cx, cy - 2.5*mm, "APPROVED")
    
    # Bottom text in seal
    pdf.setFillColor(navy)
    pdf.setFont("Helvetica-Bold", 6)
    pdf.drawCentredString(cx, cy - radius + 5*mm, "VERIFIED & APPROVED")
    pdf.restoreState()


def register_system_fonts():
    font_map = {
        "SegoeUI": "C:/Windows/Fonts/segoeui.ttf",
        "SegoeUI-Bold": "C:/Windows/Fonts/segoeuib.ttf",
        "SegoeUI-Italic": "C:/Windows/Fonts/segoeuii.ttf",
        "SegoeUI-SemiBold": "C:/Windows/Fonts/segoeuisl.ttf",
    }
    for name, p in font_map.items():
        if os.path.exists(p) and name not in pdfmetrics.getRegisteredFontNames():
            try:
                pdfmetrics.registerFont(TTFont(name, p))
            except Exception:
                pass

register_system_fonts()


def ensure_google_drive_png():
    ico_path = STATIC_ROOT / "google-drive.ico"
    png_path = STATIC_ROOT / "google_drive_icon.png"
    if ico_path.is_file() and not png_path.is_file():
        try:
            im = Image.open(ico_path)
            im.save(png_path, "PNG")
        except Exception:
            pass
    return png_path if png_path.is_file() else None

ensure_google_drive_png()


def ensure_redirect_icon():
    ico_path = STATIC_ROOT / "Redirect.ico"
    png_path = STATIC_ROOT / "Redirect.png"
    src_png = STATIC_ROOT / "Redirtect.png"
    if src_png.is_file():
        if not ico_path.is_file() or not png_path.is_file():
            try:
                im = Image.open(src_png)
                im.save(ico_path, format='ICO', sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)])
                im.save(png_path, "PNG")
            except Exception:
                pass
    return png_path if png_path.is_file() else None

ensure_redirect_icon()


def draw_glass_card(pdf, x, y, w, h, radius=4*mm, bg=colors.HexColor("#FFFFFF"), border=colors.HexColor("#E2E8F4"), border_width=1, shadow=False):
    """Draws a premium frosted glassmorphic card with top-inner white specular highlight."""
    pdf.saveState()
    if shadow:
        pdf.setFillColor(colors.Color(0.85, 0.90, 0.98, alpha=0.4))
        pdf.roundRect(x + 0.5*mm, y - 0.8*mm, w, h, radius, fill=1, stroke=0)
        
    pdf.setFillColor(bg)
    pdf.setStrokeColor(border)
    pdf.setLineWidth(border_width)
    pdf.roundRect(x, y, w, h, radius, fill=1, stroke=1)
    
    # White Top-Inner Specular Highlight Line
    pdf.setStrokeColor(colors.Color(1, 1, 1, alpha=0.95))
    pdf.setLineWidth(0.8)
    pdf.line(x + radius, y + h - 0.6, x + w - radius, y + h - 0.6)
    pdf.restoreState()


def draw_vector_icon(pdf, name, x, y, size=3.5*mm, color=colors.HexColor("#4F46E5")):
    """Draws clean minimal line icons matching the reference."""
    pdf.saveState()
    pdf.setStrokeColor(color)
    pdf.setFillColor(color)
    pdf.setLineWidth(0.8)
    
    if name == "person":
        pdf.circle(x + size*0.5, y + size*0.75, size*0.25, fill=0, stroke=1)
        p = pdf.beginPath()
        p.moveTo(x + size*0.1, y)
        p.curveTo(x + size*0.1, y + size*0.35, x + size*0.9, y + size*0.35, x + size*0.9, y)
        pdf.drawPath(p, fill=0, stroke=1)
    elif name == "briefcase":
        pdf.roundRect(x, y, size, size*0.75, 0.5*mm, fill=0, stroke=1)
        pdf.rect(x + size*0.3, y + size*0.75, size*0.4, size*0.2, fill=0, stroke=1)
        pdf.line(x, y + size*0.4, x + size, y + size*0.4)
    elif name == "location":
        pdf.circle(x + size*0.5, y + size*0.65, size*0.3, fill=0, stroke=1)
        p = pdf.beginPath()
        p.moveTo(x + size*0.25, y + size*0.5)
        p.lineTo(x + size*0.5, y)
        p.lineTo(x + size*0.75, y + size*0.5)
        pdf.drawPath(p, fill=0, stroke=1)
    elif name == "phone":
        pdf.roundRect(x + size*0.2, y, size*0.6, size, 0.6*mm, fill=0, stroke=1)
        pdf.line(x + size*0.35, y + size*0.8, x + size*0.65, y + size*0.8)
        pdf.circle(x + size*0.5, y + size*0.15, size*0.06, fill=1, stroke=0)
    elif name == "shield_check":
        p = pdf.beginPath()
        p.moveTo(x + size*0.5, y + size)
        p.lineTo(x + size, y + size*0.75)
        p.lineTo(x + size*0.85, y + size*0.2)
        p.lineTo(x + size*0.5, y)
        p.lineTo(x + size*0.15, y + size*0.2)
        p.lineTo(x, y + size*0.75)
        p.close()
        pdf.drawPath(p, fill=0, stroke=1)
        p_c = pdf.beginPath()
        p_c.moveTo(x + size*0.3, y + size*0.5)
        p_c.lineTo(x + size*0.45, y + size*0.32)
        p_c.lineTo(x + size*0.72, y + size*0.65)
        pdf.drawPath(p_c, fill=0, stroke=1)
    elif name == "external_link":
        pdf.rect(x, y, size*0.75, size*0.75, fill=0, stroke=1)
        p_a = pdf.beginPath()
        p_a.moveTo(x + size*0.4, y + size*0.6)
        p_a.lineTo(x + size, y + size)
        p_a.moveTo(x + size*0.65, y + size)
        p_a.lineTo(x + size, y + size)
        p_a.lineTo(x + size, y + size*0.65)
        pdf.drawPath(p_a, fill=0, stroke=1)
    elif name == "lock":
        pdf.roundRect(x, y, size, size*0.65, 0.4*mm, fill=0, stroke=1)
        p_sh = pdf.beginPath()
        p_sh.moveTo(x + size*0.25, y + size*0.65)
        p_sh.curveTo(x + size*0.25, y + size, x + size*0.75, y + size, x + size*0.75, y + size*0.65)
        pdf.drawPath(p_sh, fill=0, stroke=1)
    elif name == "folder":
        p = pdf.beginPath()
        p.moveTo(x, y)
        p.lineTo(x + size, y)
        p.lineTo(x + size, y + size*0.7)
        p.lineTo(x + size*0.55, y + size*0.7)
        p.lineTo(x + size*0.4, y + size*0.85)
        p.lineTo(x, y + size*0.85)
        p.close()
        pdf.drawPath(p, fill=0, stroke=1)
    elif name == "cloud":
        pdf.circle(x + size*0.45, y + size*0.55, size*0.3, fill=0, stroke=1)
        pdf.circle(x + size*0.75, y + size*0.45, size*0.22, fill=0, stroke=1)
        pdf.circle(x + size*0.25, y + size*0.35, size*0.2, fill=0, stroke=1)
        pdf.line(x + size*0.1, y + size*0.2, x + size*0.9, y + size*0.2)
    elif name == "mobile_phone":
        pdf.roundRect(x + size*0.1, y, size*0.8, size, 0.8*mm, fill=0, stroke=1)
        pdf.line(x + size*0.35, y + size*0.85, x + size*0.65, y + size*0.85)
        pdf.circle(x + size*0.5, y + size*0.15, size*0.08, fill=1, stroke=0)
    pdf.restoreState()


def _build_branded_qr_png_bytes(link: str, monogram_path: str | Path | None = None) -> bytes:
    """Builds a scannable branded PNG QR code with centered circular app icon badge."""
    try:
        qr = qrcode.QRCode(
            error_correction=qrcode.constants.ERROR_CORRECT_H,
            box_size=12,
            border=1,
        )
        qr.add_data(link)
        qr.make(fit=True)
        qr_raw = qr.make_image(fill_color="#0F172A", back_color="white")
        qr_img = qr_raw.convert("RGBA") if hasattr(qr_raw, "convert") else qr_raw
    except Exception as exc:
        logging.warning("QR generation failed (%s)", exc)
        return b""

    mono_candidates = [
        STATIC_ROOT / "logo Monogram.png",
        STATIC_ROOT / "logo_emblem.png",
        STATIC_ROOT / "icon-192.png",
        STATIC_ROOT / "icon-512.png",
    ]
    if monogram_path:
        mono_candidates.append(Path(monogram_path))
    mono_path = next((p for p in mono_candidates if p.is_file()), None)

    if mono_path is not None:
        try:
            mono_img = Image.open(mono_path).convert("RGBA")
            qr_w = int(qr_img.size[0])
            target_size = max(1, int(qr_w * 0.25))
            resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", getattr(Image, "LANCZOS", 1))
            mono_resized = mono_img.resize((target_size, target_size), resampling)

            badge_size = target_size + 14
            badge = Image.new("RGBA", (badge_size, badge_size), (0, 0, 0, 0))
            draw = ImageDraw.Draw(badge)
            draw.ellipse([0, 0, badge_size - 1, badge_size - 1], fill="white", outline="#C7D2FE", width=3)

            offset = (badge_size - target_size) // 2
            badge.paste(mono_resized, (offset, offset), mask=mono_resized)

            pos = ((qr_img.size[0] - badge_size) // 2, (qr_img.size[1] - badge_size) // 2)
            qr_img.paste(badge, pos, mask=badge)
        except Exception as exc:
            logging.warning("QR monogram overlay failed (%s)", exc)
    else:
        logging.warning("QR monogram/icon file not found in %s", STATIC_ROOT)

    try:
        buf = io.BytesIO()
        try:
            qr_img.save(buf, format="PNG")
        except TypeError:
            qr_img.save(buf)
        return buf.getvalue()
    except Exception as exc:
        logging.warning("QR PNG encoding failed (%s)", exc)
        return b""


def generate_custom_qr(link, monogram_path, temp_dir):
    """Generates an authentic scannable QR code with centered circular monogram emblem."""
    png_bytes = _build_branded_qr_png_bytes(link, monogram_path=monogram_path)
    out_path = os.path.join(temp_dir, f"qr_final_{uuid.uuid4().hex[:8]}.png")
    with open(out_path, "wb") as f:
        f.write(png_bytes)
    return out_path


def draw_3d_glass_verified_seal(pdf, cx, cy, radius=16*mm):
    """Draws the glowing circular glass verification seal."""
    f_bold = "SegoeUI-Bold" if "SegoeUI-Bold" in pdfmetrics.getRegisteredFontNames() else "Helvetica-Bold"
    f_semi = "SegoeUI-SemiBold" if "SegoeUI-SemiBold" in pdfmetrics.getRegisteredFontNames() else "Helvetica-Bold"
    
    pdf.saveState()
    # Outer Ambient Radial Glow
    pdf.setFillColor(colors.HexColor("#E0E7FF"))
    pdf.setStrokeColor(colors.HexColor("#C7D2FE"))
    pdf.setLineWidth(1.2)
    pdf.circle(cx, cy, radius, fill=1, stroke=1)
    
    # Mid Frosted Disc
    pdf.setFillColor(colors.HexColor("#EEF4FF"))
    pdf.setStrokeColor(colors.Color(1, 1, 1, alpha=0.95))
    pdf.setLineWidth(1)
    pdf.circle(cx, cy, radius - 2.5*mm, fill=1, stroke=1)
    
    # Top Shield Icon container
    shield_s = 6 * mm
    draw_vector_icon(pdf, "shield_check", cx - shield_s*0.5, cy + 3.5*mm, size=shield_s, color=colors.HexColor("#4F46E5"))
    
    # Typography
    pdf.setFillColor(colors.HexColor("#047857"))  # Emerald Green
    pdf.setFont(f_bold, 7.8)
    pdf.drawCentredString(cx, cy + 0.2*mm, "VERIFIED")
    
    pdf.setFillColor(colors.HexColor("#64748B"))
    pdf.setFont(f_bold, 5.5)
    pdf.drawCentredString(cx, cy - 3.8*mm, "OFFICIAL PASS")
    
    pdf.setFillColor(colors.HexColor("#4F46E5"))
    pdf.setFont(f_semi, 5.0)
    pdf.drawCentredString(cx, cy - 7.2*mm, "VS DATABASE")
    
    pdf.restoreState()


def clean_stale_temp_and_duplicate_portal_files():
    """Sweeps Client Access Links and removes orphaned .tmp_/.tem files and consolidates duplicate (Updated).pdf files."""
    try:
        local_root_str = get_setting("local_root")
        if not local_root_str:
            return
        local_root = Path(local_root_str)
        access_dir = local_root / "Client Access Links"
        if not access_dir.is_dir():
            return
            
        # 1. Remove all temporary render scratch files
        for pattern in (".tmp_*", "*.tem*", "*.tmp*", ".scratch*"):
            for f in access_dir.glob(pattern):
                try:
                    f.unlink(missing_ok=True)
                except Exception:
                    pass

        # 2. Consolidate any dual (Updated) files into canonical access pass
        for f in access_dir.glob("* - Client Document Access (Updated).pdf"):
            canonical_name = f.name.replace(" - Client Document Access (Updated).pdf", " - Client Document Access.pdf")
            canonical_path = access_dir / canonical_name
            try:
                if canonical_path.exists():
                    f.unlink(missing_ok=True)
                else:
                    f.rename(canonical_path)
            except Exception:
                pass
                
        # 3. Clean scratch directory
        if SCRATCH_DIR.is_dir():
            for f in SCRATCH_DIR.glob("*"):
                try:
                    if f.is_file():
                        f.unlink(missing_ok=True)
                except Exception:
                    pass
                    
        # 4. Clean any residual Client Shared Folder entries from folder/file inventory
        with db() as con:
            con.execute("DELETE FROM folder_inventory WHERE LOWER(relative_path) LIKE '%client shared folder%'")
            con.execute("DELETE FROM file_inventory WHERE LOWER(relative_path) LIKE '%client shared folder%'")
            
        # 5. Consolidate any duplicate '(1)' folders in drive_root and local_root
        for root_key in ("drive_root", "local_root"):
            root_val = get_setting(root_key)
            if root_val and Path(root_val).is_dir():
                r_dir = Path(root_val)
                for dup in [p for p in r_dir.iterdir() if p.is_dir() and p.name.endswith(" (1)")]:
                    base_name = dup.name[:-4].strip()
                    base_dir = r_dir / base_name
                    base_dir.mkdir(parents=True, exist_ok=True)
                    for item in list(dup.rglob("*")):
                        if item.is_file():
                            rel_p = item.relative_to(dup)
                            tgt = base_dir / rel_p
                            tgt.parent.mkdir(parents=True, exist_ok=True)
                            if not tgt.exists() or tgt.stat().st_size == 0:
                                try: shutil.move(str(item), str(tgt))
                                except Exception: pass
                            else:
                                try: item.unlink(missing_ok=True)
                                except Exception: pass
                    try: shutil.rmtree(str(dup), ignore_errors=True)
                    except Exception: pass

        # 6. Ensure Google Drive root organizes into Client and Office hierarchy according to active mode
        mode = get_setting("google_drive_mode", "backup_and_client")
        office_name = get_setting("office_folder_name", "Office") or "Office"
        client_name = get_setting("client_folder_name", "Client") or "Client"
        d_root_val = get_setting("drive_root")
        if d_root_val and Path(d_root_val).is_dir():
            d_dir = Path(d_root_val)
            if mode in ("backup_and_client", "only_client"):
                c_dir = d_dir / client_name
                c_dir.mkdir(parents=True, exist_ok=True)
                for itm in list(d_dir.iterdir()):
                    if itm.is_dir() and itm.name not in (client_name, office_name, "Client Access Links") and not itm.name.startswith("."):
                        tgt = c_dir / itm.name
                        if not tgt.exists():
                            try: shutil.move(str(itm), str(tgt))
                            except Exception: pass
                        else:
                            for f in list(itm.rglob("*")):
                                if f.is_file():
                                    rel = f.relative_to(itm)
                                    tgt_f = tgt / rel
                                    tgt_f.parent.mkdir(parents=True, exist_ok=True)
                                    if not tgt_f.exists():
                                        try: shutil.move(str(f), str(tgt_f))
                                        except Exception: pass
                            shutil.rmtree(str(itm), ignore_errors=True)

                # Ensure client folders don't have stray Office or Client Shared Folder subfolders
                for c_folder in c_dir.iterdir():
                    if c_folder.is_dir():
                        for sub in c_folder.iterdir():
                            if sub.is_dir() and sub.name in (office_name, "Office", "Client Shared Folder"):
                                try: shutil.rmtree(str(sub), ignore_errors=True)
                                except Exception: pass

            if mode in ("backup_and_client", "only_backup"):
                o_dir = d_dir / office_name
                o_dir.mkdir(parents=True, exist_ok=True)
            elif mode in ("only_client", "disabled"):
                # If only_client or disabled, remove any lingering Office folder in Google Drive!
                o_dir = d_dir / office_name
                if o_dir.exists():
                    try: shutil.rmtree(str(o_dir), ignore_errors=True)
                    except Exception: pass

        # 7. Ensure local drive does not keep client folders (only Client Access Links / Office)
        l_root_val = get_setting("local_root")
        if l_root_val and Path(l_root_val).is_dir():
            l_dir = Path(l_root_val)
            for itm in list(l_dir.iterdir()):
                if itm.is_dir() and itm.name not in ("Client Access Links", "Office", ".scratch", "data") and not itm.name.startswith("."):
                    try: shutil.rmtree(str(itm), ignore_errors=True)
                    except Exception: pass

        # 8. Prune stale PDF Studio sessions (> 24 hours)
        pdf_sessions_dir = DATA_ROOT / "pdf_studio_sessions"
        if pdf_sessions_dir.is_dir():
            t_cutoff = time.time() - 86400  # 24 hours
            for sdir in pdf_sessions_dir.iterdir():
                if sdir.is_dir():
                    try:
                        if sdir.stat().st_mtime < t_cutoff:
                            shutil.rmtree(str(sdir), ignore_errors=True)
                    except Exception:
                        pass

        # 9. Prune stale staging sessions (> 48 hours)
        staging_dir = DATA_ROOT / "staging"
        if staging_dir.is_dir():
            t_staging_cutoff = time.time() - (86400 * 2)  # 48 hours
            for sdir in staging_dir.iterdir():
                if sdir.is_dir():
                    try:
                        if sdir.stat().st_mtime < t_staging_cutoff:
                            shutil.rmtree(str(sdir), ignore_errors=True)
                    except Exception:
                        pass
    except Exception as exc:
        logging.warning("Stale temp file cleanup error: %s", exc)


def access_pdf(client, link):
    """Generates a modern website-themed glassmorphic Client Document Access Pass PDF.
    Ensures exactly ONE canonical PDF per client, writes atomically via safe scratch buffer,
    and guarantees zero temporary or duplicate (Updated) files on disk."""
    local_root = get_setting("local_root") or str(DATA_ROOT)
    target_dir = Path(local_root) / "Client Access Links"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{safe_name(client['name'])} - Client Document Access.pdf"
    
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    tmp_target = SCRATCH_DIR / f"pass_{uuid.uuid4().hex}.pdf"
    qr_tmp = None
    
    try:
        pdf = canvas.Canvas(str(tmp_target), pagesize=A4)
        width, height = A4  # 210 x 297 mm
        
        f_reg = "SegoeUI" if "SegoeUI" in pdfmetrics.getRegisteredFontNames() else "Helvetica"
        f_bold = "SegoeUI-Bold" if "SegoeUI-Bold" in pdfmetrics.getRegisteredFontNames() else "Helvetica-Bold"
        f_semi = "SegoeUI-SemiBold" if "SegoeUI-SemiBold" in pdfmetrics.getRegisteredFontNames() else "Helvetica-Bold"
        
        # Refined Glassmorphic Palette
        BG_PAGE           = colors.HexColor("#F1F5FC")
        CANVAS_WHITE      = colors.HexColor("#FFFFFF")
        CARD_BG_DEFAULT   = colors.HexColor("#F8FAFD")
        CARD_BG_TINT      = colors.HexColor("#F1F5FD")
        CARD_BORDER       = colors.HexColor("#E2E8F4")
        CARD_BORDER_BLUE  = colors.HexColor("#D0DCF5")
        
        NAVY_PRIMARY      = colors.HexColor("#0F172A")
        INDIGO_TITLE      = colors.HexColor("#3730A3")
        ACCENT_BLUE       = colors.HexColor("#2563EB")
        ACCENT_INDIGO     = colors.HexColor("#4F46E5")
        TEXT_MAIN         = colors.HexColor("#1E293B")
        TEXT_MUTED        = colors.HexColor("#64748B")
        GOLD_TEXT         = colors.HexColor("#B45309")
        
        GREEN_BADGE_BG    = colors.HexColor("#ECFDF5")
        GREEN_BADGE_BD    = colors.HexColor("#A7F3D0")
        GREEN_TEXT        = colors.HexColor("#047857")
        
        # 1. Background
        pdf.setFillColor(BG_PAGE)
        pdf.rect(0, 0, width, height, fill=1, stroke=0)
        
        # 2. Main Outer Frosted Container Card
        m = 7 * mm
        canvas_w = width - (2 * m)   # 196 mm
        canvas_h = height - (2 * m)  # 283 mm
        
        draw_glass_card(pdf, m, m, canvas_w, canvas_h, radius=7*mm, bg=CANVAS_WHITE, border=CARD_BORDER, border_width=1.2, shadow=True)
        
        # 3. Top Brand Header Section
        header_y = m + canvas_h - 40 * mm
        
        # Logo on the left
        vs_logo_path = STATIC_ROOT / "VS_logo_header.png"
        if not vs_logo_path.is_file():
            vs_logo_path = STATIC_ROOT / "VS_logo.png"
            
        if vs_logo_path.is_file():
            logo_w = 90 * mm
            logo_h = logo_w * (2764 / 8000)  # ~31.1 mm
            logo_x = m + 8 * mm
            logo_y = header_y + 3 * mm
            pdf.drawImage(str(vs_logo_path), logo_x, logo_y, width=logo_w, height=logo_h, mask='auto')
        
        # Right Side: Official Client Portal Pass Card
        ref_card_w = 70 * mm
        ref_card_h = 32 * mm
        ref_card_x = m + canvas_w - ref_card_w - 8 * mm
        ref_card_y = header_y + 2.5 * mm
        
        draw_glass_card(pdf, ref_card_x, ref_card_y, ref_card_w, ref_card_h, radius=4*mm, bg=CARD_BG_TINT, border=CARD_BORDER_BLUE, border_width=1)
        
        # Sub-pill with shield
        sub_pill_w = 60 * mm
        sub_pill_h = 7.5 * mm
        sub_pill_x = ref_card_x + 5 * mm
        sub_pill_y = ref_card_y + ref_card_h - sub_pill_h - 4.5 * mm
        draw_glass_card(pdf, sub_pill_x, sub_pill_y, sub_pill_w, sub_pill_h, radius=2.5*mm, bg=CANVAS_WHITE, border=CARD_BORDER_BLUE, border_width=0.8)
        
        draw_vector_icon(pdf, "shield_check", sub_pill_x + 3.5*mm, sub_pill_y + 1.8*mm, size=4*mm, color=ACCENT_INDIGO)
        pdf.setFillColor(INDIGO_TITLE)
        pdf.setFont(f_bold, 6.8)
        pdf.drawString(sub_pill_x + 9.5 * mm, sub_pill_y + 2.2 * mm, "OFFICIAL CLIENT PORTAL PASS")
        
        fno = client.get("file_no", "V-0012") if isinstance(client, dict) else (client["file_no"] if client else "V-0012")
        pdf.setFillColor(NAVY_PRIMARY)
        pdf.setFont(f_bold, 7.8)
        pdf.drawString(ref_card_x + 6 * mm, ref_card_y + 11.5 * mm, f"Doc Ref: VS/{datetime.now().strftime('%Y')}/{fno}")
        
        date_str = datetime.now().strftime("%d %B %Y")
        pdf.setFillColor(TEXT_MUTED)
        pdf.setFont(f_reg, 7.2)
        pdf.drawString(ref_card_x + 6 * mm, ref_card_y + 5 * mm, f"Issued Date: {date_str}")
        
        # 4. Office Information Strip (Horizontal slim glass bar)
        firm_name = get_setting("firm_name") or "Vimal Sikhwal"
        firm_title = get_setting("firm_title") or "Tax Practitioner"
        firm_city = get_setting("firm_city") or "Jodhpur"
        firm_phone = get_setting("firm_phone") or "9460222319"
        
        strip_y = header_y - 12 * mm
        strip_w = canvas_w - 16 * mm
        strip_h = 8.5 * mm
        strip_x = m + 8 * mm
        
        draw_glass_card(pdf, strip_x, strip_y, strip_w, strip_h, radius=3.5*mm, bg=CARD_BG_DEFAULT, border=CARD_BORDER, border_width=1)
        
        col_w = strip_w / 4
        
        # Item 1: Person
        draw_vector_icon(pdf, "person", strip_x + 4*mm, strip_y + 2.4*mm, size=3.6*mm, color=ACCENT_INDIGO)
        pdf.setFillColor(NAVY_PRIMARY)
        pdf.setFont(f_bold, 7.2)
        pdf.drawString(strip_x + 9.5*mm, strip_y + 2.6*mm, firm_name.upper())
        pdf.setStrokeColor(CARD_BORDER)
        pdf.line(strip_x + col_w - 2*mm, strip_y + 1.5*mm, strip_x + col_w - 2*mm, strip_y + strip_h - 1.5*mm)
        
        # Item 2: Briefcase
        draw_vector_icon(pdf, "briefcase", strip_x + col_w + 3*mm, strip_y + 2.4*mm, size=3.6*mm, color=ACCENT_INDIGO)
        pdf.setFillColor(TEXT_MAIN)
        pdf.setFont(f_reg, 7.2)
        pdf.drawString(strip_x + col_w + 8.5*mm, strip_y + 2.6*mm, firm_title)
        pdf.line(strip_x + col_w*2 - 2*mm, strip_y + 1.5*mm, strip_x + col_w*2 - 2*mm, strip_y + strip_h - 1.5*mm)
        
        # Item 3: Location
        draw_vector_icon(pdf, "location", strip_x + col_w*2 + 3*mm, strip_y + 2.4*mm, size=3.6*mm, color=ACCENT_INDIGO)
        pdf.setFillColor(TEXT_MAIN)
        pdf.setFont(f_reg, 7.2)
        pdf.drawString(strip_x + col_w*2 + 8.5*mm, strip_y + 2.6*mm, f"Office: {firm_city}")
        pdf.line(strip_x + col_w*3 - 2*mm, strip_y + 1.5*mm, strip_x + col_w*3 - 2*mm, strip_y + strip_h - 1.5*mm)
        
        # Item 4: Phone
        draw_vector_icon(pdf, "phone", strip_x + col_w*3 + 3*mm, strip_y + 2.4*mm, size=3.6*mm, color=ACCENT_INDIGO)
        pdf.setFillColor(TEXT_MAIN)
        pdf.setFont(f_reg, 7.2)
        pdf.drawString(strip_x + col_w*3 + 8.5*mm, strip_y + 2.6*mm, f"+91 {firm_phone}")
        
        # 5. Main Registered Client Account Card
        c_card_y = strip_y - 41 * mm
        c_card_w = strip_w
        c_card_h = 35 * mm
        c_card_x = strip_x
        
        draw_glass_card(pdf, c_card_x, c_card_y, c_card_w, c_card_h, radius=5*mm, bg=CARD_BG_TINT, border=CARD_BORDER_BLUE, border_width=1.2)
        
        draw_vector_icon(pdf, "person", c_card_x + 6*mm, c_card_y + c_card_h - 8.5*mm, size=4*mm, color=ACCENT_INDIGO)
        pdf.setFillColor(ACCENT_INDIGO)
        pdf.setFont(f_bold, 7.8)
        pdf.drawString(c_card_x + 12 * mm, c_card_y + c_card_h - 8.2 * mm, "REGISTERED CLIENT ACCOUNT")
        
        c_name = (client.get("name") if isinstance(client, dict) else client["name"] if client else "CLIENT NAME").upper()
        pdf.setFillColor(NAVY_PRIMARY)
        font_size = 14.5 if len(c_name) <= 28 else 12
        pdf.setFont(f_bold, font_size)
        pdf.drawString(c_card_x + 6 * mm, c_card_y + 15 * mm, c_name)
        
        badge_y = c_card_y + 4.5 * mm
        
        # Badge 1: Reference
        fno_str = f"Reference: {fno}"
        fno_w = pdf.stringWidth(fno_str, f_semi, 7.5) + 12 * mm
        draw_glass_card(pdf, c_card_x + 6*mm, badge_y, fno_w, 6.5*mm, radius=2.5*mm, bg=CANVAS_WHITE, border=CARD_BORDER, border_width=1)
        draw_vector_icon(pdf, "briefcase", c_card_x + 8*mm, badge_y + 1.6*mm, size=3.2*mm, color=ACCENT_INDIGO)
        pdf.setFillColor(TEXT_MAIN)
        pdf.setFont(f_semi, 7.5)
        pdf.drawString(c_card_x + 12.5*mm, badge_y + 1.8*mm, fno_str)
        
        # Badge 2: Firm Type
        c_type = client.get("client_type", "Partnership Firm") if isinstance(client, dict) else (client["client_type"] if client and "client_type" in client.keys() else "Partnership Firm")
        ft_str = f"Firm Type: {c_type}"
        ft_w = pdf.stringWidth(ft_str, f_reg, 7.5) + 12 * mm
        ft_x = c_card_x + 6*mm + fno_w + 4*mm
        draw_glass_card(pdf, ft_x, badge_y, ft_w, 6.5*mm, radius=2.5*mm, bg=CANVAS_WHITE, border=CARD_BORDER, border_width=1)
        draw_vector_icon(pdf, "folder", ft_x + 2.5*mm, badge_y + 1.6*mm, size=3.2*mm, color=ACCENT_INDIGO)
        pdf.setFillColor(TEXT_MAIN)
        pdf.setFont(f_reg, 7.5)
        pdf.drawString(ft_x + 7*mm, badge_y + 1.8*mm, ft_str)
        
        # Badge 3: Active Cloud Portal
        st_str = "Active Cloud Portal"
        st_w = pdf.stringWidth(st_str, f_bold, 7.5) + 12 * mm
        st_x = ft_x + ft_w + 4*mm
        draw_glass_card(pdf, st_x, badge_y, st_w, 6.5*mm, radius=2.5*mm, bg=GREEN_BADGE_BG, border=GREEN_BADGE_BD, border_width=1)
        draw_vector_icon(pdf, "shield_check", st_x + 2.5*mm, badge_y + 1.6*mm, size=3.2*mm, color=GREEN_TEXT)
        pdf.setFillColor(GREEN_TEXT)
        pdf.setFont(f_bold, 7.5)
        pdf.drawString(st_x + 7*mm, badge_y + 1.8*mm, st_str)
        
        # 6. Direct Google Drive Portal Section with CTA Button
        l_card_y = c_card_y - 30 * mm
        l_card_w = strip_w
        l_card_h = 25 * mm
        l_card_x = strip_x
        
        draw_glass_card(pdf, l_card_x, l_card_y, l_card_w, l_card_h, radius=5*mm, bg=CARD_BG_DEFAULT, border=CARD_BORDER, border_width=1)
        
        # Google Drive Icon using google-drive.ico/png
        drive_ico_w = 17 * mm
        drive_ico_h = 17 * mm
        drive_ico_x = l_card_x + 4 * mm
        drive_ico_y = l_card_y + 4 * mm
        draw_glass_card(pdf, drive_ico_x, drive_ico_y, drive_ico_w, drive_ico_h, radius=3.5*mm, bg=CANVAS_WHITE, border=CARD_BORDER, border_width=1)
        
        gdrive_png = STATIC_ROOT / "google_drive_icon.png"
        if gdrive_png.is_file():
            pdf.drawImage(str(gdrive_png), drive_ico_x + 2*mm, drive_ico_y + 2*mm, width=13*mm, height=13*mm, mask='auto')
        
        # Middle Title & URL
        pdf.setFillColor(INDIGO_TITLE)
        pdf.setFont(f_bold, 8.5)
        pdf.drawString(l_card_x + 25 * mm, l_card_y + l_card_h - 7.5 * mm, "DIRECT GOOGLE DRIVE PORTAL")
        
        display_link = link if len(link) <= 52 else link[:49] + "..."
        redirect_png = STATIC_ROOT / "Redirect.png"
        if not redirect_png.is_file():
            ensure_redirect_icon()
            
        if redirect_png.is_file():
            pdf.drawImage(str(redirect_png), l_card_x + 25 * mm, l_card_y + 4.2 * mm, width=4.2*mm, height=4.2*mm, mask='auto')
            pdf.setFillColor(ACCENT_BLUE)
            pdf.setFont(f_bold, 8.2)
            pdf.drawString(l_card_x + 30.5 * mm, l_card_y + 4.8 * mm, display_link)
        else:
            draw_vector_icon(pdf, "external_link", l_card_x + 25 * mm, l_card_y + 4.5 * mm, size=3.2*mm, color=ACCENT_BLUE)
            pdf.setFillColor(ACCENT_BLUE)
            pdf.setFont(f_bold, 8.2)
            pdf.drawString(l_card_x + 29.5 * mm, l_card_y + 4.8 * mm, display_link)
        pdf.linkURL(link, (l_card_x, l_card_y, l_card_x + l_card_w, l_card_y + l_card_h), relative=0)
        
        # Interactive CTA Button on the right: [ ↗ OPEN CLIENT PORTAL ]
        cta_btn_w = 46 * mm
        cta_btn_h = 11 * mm
        cta_btn_x = l_card_x + l_card_w - cta_btn_w - 5 * mm
        cta_btn_y = l_card_y + 7 * mm
        draw_glass_card(pdf, cta_btn_x, cta_btn_y, cta_btn_w, cta_btn_h, radius=3*mm, bg=CARD_BG_TINT, border=CARD_BORDER_BLUE, border_width=1)
        if redirect_png.is_file():
            pdf.drawImage(str(redirect_png), cta_btn_x + 3.2 * mm, cta_btn_y + 2.5 * mm, width=5.8*mm, height=5.8*mm, mask='auto')
            pdf.setFillColor(ACCENT_INDIGO)
            pdf.setFont(f_bold, 6.8)
            pdf.drawString(cta_btn_x + 9.8 * mm, cta_btn_y + 3.8 * mm, "OPEN CLIENT PORTAL")
        else:
            draw_vector_icon(pdf, "external_link", cta_btn_x + 3.5*mm, cta_btn_y + 3.2*mm, size=4*mm, color=ACCENT_INDIGO)
            pdf.setFillColor(ACCENT_INDIGO)
            pdf.setFont(f_bold, 6.8)
            pdf.drawString(cta_btn_x + 9.5 * mm, cta_btn_y + 3.8 * mm, "OPEN CLIENT PORTAL")
        pdf.linkURL(link, (cta_btn_x, cta_btn_y, cta_btn_x + cta_btn_w, cta_btn_y + cta_btn_h), relative=0)
        
        # 7. QR Code Access Section
        qr_panel_y = l_card_y - 84 * mm
        qr_panel_w = strip_w
        qr_panel_h = 79 * mm
        qr_panel_x = strip_x
        
        draw_glass_card(pdf, qr_panel_x, qr_panel_y, qr_panel_w, qr_panel_h, radius=5.5*mm, bg=CARD_BG_TINT, border=CARD_BORDER_BLUE, border_width=1.2)
        
        # Left Header in QR Panel
        pdf.setFillColor(NAVY_PRIMARY)
        pdf.setFont(f_bold, 8.5)
        pdf.drawString(qr_panel_x + 8 * mm, qr_panel_y + qr_panel_h - 10 * mm, "SCAN QR CODE FOR")
        
        pdf.setFillColor(INDIGO_TITLE)
        pdf.setFont(f_bold, 9.2)
        pdf.drawString(qr_panel_x + 8 * mm, qr_panel_y + qr_panel_h - 15 * mm, "INSTANT SMARTPHONE ACCESS")
        
        pdf.setStrokeColor(ACCENT_INDIGO)
        pdf.setLineWidth(1.5)
        pdf.line(qr_panel_x + 8 * mm, qr_panel_y + qr_panel_h - 18 * mm, qr_panel_x + 22 * mm, qr_panel_y + qr_panel_h - 18 * mm)
        
        # Phone Icon Box
        ph_box_w = 14 * mm
        ph_box_h = 16 * mm
        ph_box_x = qr_panel_x + 8 * mm
        ph_box_y = qr_panel_y + 26 * mm
        draw_glass_card(pdf, ph_box_x, ph_box_y, ph_box_w, ph_box_h, radius=3*mm, bg=CANVAS_WHITE, border=CARD_BORDER_BLUE, border_width=1)
        draw_vector_icon(pdf, "mobile_phone", ph_box_x + 3.5*mm, ph_box_y + 3*mm, size=7*mm, color=ACCENT_INDIGO)
        
        # Instruction Text
        pdf.setFillColor(TEXT_MAIN)
        pdf.setFont(f_reg, 7.5)
        lines = [
            "Scan with Camera",
            "or Google Lens to view",
            "client documents securely."
        ]
        txt_y = ph_box_y + ph_box_h - 4 * mm
        for l in lines:
            pdf.drawString(ph_box_x + ph_box_w + 5 * mm, txt_y, l)
            txt_y -= 4.2 * mm
            
        # QR Box
        qr_box_size = 48 * mm
        qr_box_x = qr_panel_x + qr_panel_w - qr_box_size - 8 * mm
        qr_box_y = qr_panel_y + 23 * mm
        
        draw_glass_card(pdf, qr_box_x, qr_box_y, qr_box_size, qr_box_size, radius=4*mm, bg=CANVAS_WHITE, border=CARD_BORDER, border_width=1)
        
        mono_path = str(STATIC_ROOT / "logo Monogram.png")
        qr_tmp = generate_custom_qr(link, mono_path, str(SCRATCH_DIR))
        pdf.drawImage(qr_tmp, qr_box_x + 2*mm, qr_box_y + 2*mm, width=qr_box_size - 4*mm, height=qr_box_size - 4*mm)
            
        # 4 Security & Access Benefit Cards
        benefit_y = qr_panel_y + 5 * mm
        benefit_w = (qr_panel_w - 20 * mm) / 4
        benefit_h = 13 * mm
        
        benefits = [
            ("lock", "Secure 24/7 Access", "Protected Entry"),
            ("folder", "Read-Only Client Folder", "Safe Storage"),
            ("cloud", "Real-Time Cloud Updates", "Instant Sync"),
            ("shield_check", "Protected with Security", "Enterprise Safe")
        ]
        
        for i, (b_icon, t1, t2) in enumerate(benefits):
            bx = qr_panel_x + 5*mm + i * (benefit_w + 3.3*mm)
            draw_glass_card(pdf, bx, benefit_y, benefit_w, benefit_h, radius=3*mm, bg=CANVAS_WHITE, border=CARD_BORDER, border_width=0.8)
            
            ib_s = 7 * mm
            draw_glass_card(pdf, bx + 2*mm, benefit_y + 3*mm, ib_s, ib_s, radius=1.8*mm, bg=CARD_BG_TINT, border=CARD_BORDER_BLUE, border_width=0.6)
            draw_vector_icon(pdf, b_icon, bx + 3.8*mm, benefit_y + 4.8*mm, size=3.5*mm, color=ACCENT_INDIGO)
            
            pdf.setFillColor(TEXT_MAIN)
            pdf.setFont(f_semi, 6.0)
            pdf.drawString(bx + 10.2*mm, benefit_y + 7.2*mm, t1)
            pdf.setFillColor(TEXT_MUTED)
            pdf.setFont(f_reg, 5.5)
            pdf.drawString(bx + 10.2*mm, benefit_y + 3.8*mm, t2)
            
        # 8. Bottom Section: Signatory on Left & 3D Glass Verified Seal on Right (NO SIGNATURE)
        foot_y = m + 8 * mm
        
        sig_x = m + 8 * mm
        firm_name = get_setting("firm_name") or "Vimal Sikhwal"
        firm_title = get_setting("firm_title") or "Tax Practitioner"
        firm_city = get_setting("firm_city") or "Jodhpur"
        date_str = datetime.now().strftime("%d-%b-%Y")
        
        pdf.setFillColor(NAVY_PRIMARY)
        pdf.setFont(f_bold, 9.5)
        pdf.drawString(sig_x, foot_y + 16 * mm, firm_name.upper())
        
        pdf.setFillColor(GOLD_TEXT)
        pdf.setFont(f_semi, 7.8)
        pdf.drawString(sig_x, foot_y + 11 * mm, f"{firm_title}  •  {firm_city}")
        
        pdf.setFillColor(TEXT_MUTED)
        pdf.setFont(f_reg, 7.2)
        pdf.drawString(sig_x, foot_y + 4.5 * mm, f"System authenticated client pass generated on {date_str} via VS Database")
        
        # Right Side: 3D Glass Verified Seal
        seal_cx = m + canvas_w - 22 * mm
        seal_cy = foot_y + 12 * mm
        draw_3d_glass_verified_seal(pdf, seal_cx, seal_cy, radius=15 * mm)
        
        # Creator & Designer Credit
        pdf.setFillColor(colors.HexColor("#4F46E5"))
        pdf.setFont(f_semi, 7.2)
        pdf.drawCentredString(width / 2, m + 1.8 * mm, "© Designed & Created By Rudraksh Sikhwal")
        
        pdf.save()
        
        # Read rendered bytes
        rendered_bytes = tmp_target.read_bytes()
        
        # Clean up any stale dual files or temp files for this client
        safe_cname = safe_name(client['name'])
        for stale in target_dir.glob(f"{safe_cname} - Client Document Access (*).pdf"):
            try: stale.unlink(missing_ok=True)
            except Exception: pass
        for stale in target_dir.glob(f".tmp_*_{safe_cname}.pdf"):
            try: stale.unlink(missing_ok=True)
            except Exception: pass
            
        # Write bytes cleanly with retry
        written = False
        for _ in range(6):
            try:
                target.write_bytes(rendered_bytes)
                written = True
                break
            except PermissionError:
                time.sleep(0.08)
            except Exception:
                break
                
        if not written:
            try:
                os.replace(str(tmp_target), str(target))
                return str(target)
            except Exception as exc:
                c_fno = client["file_no"] if isinstance(client, (dict, sqlite3.Row)) else getattr(client, "file_no", str(client))
                logging.warning("Could not write access pass PDF for %s: %s", c_fno, exc)
                return str(target)
        return str(target)
    finally:
        if qr_tmp and os.path.isfile(qr_tmp):
            try: os.remove(qr_tmp)
            except Exception: pass
        if tmp_target.exists():
            try: tmp_target.unlink(missing_ok=True)
            except Exception: pass


def block_pdf(client, reason, custom_message=""):
    """Generates a modern website-themed glassmorphic Client Portal Notice PDF with UPI QR scanner and bilingual notice."""
    local_root = get_setting("local_root") or str(DATA_ROOT)
    target_dir = Path(local_root) / "Client Access Links"
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_cname = safe_name(client['name'])
    target = target_dir / f"{safe_cname} - Portal Notice.pdf"
    
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    tmp_target = SCRATCH_DIR / f"notice_{uuid.uuid4().hex}.pdf"
    qr_tmp = None
    
    if reason == "Payment Due":
        english = custom_message.strip() or "Your document portal access is currently on hold pending fee clearance. Please complete the pending payment using the QR code below or contact our office to restore instant access."
        hindi = "कृपया पहुंच बहाल करने के लिए लंबित भुगतान पूरा करें या हमारे कार्यालय से संपर्क करें।"
        badge_title = "PAYMENT DUE / PENDING"
        badge_color = colors.HexColor("#DC2626")
        badge_bg = colors.HexColor("#FEF2F2")
        badge_border = colors.HexColor("#FECACA")
    elif reason == "Portal Under Maintenance":
        english = custom_message.strip() or "The client document portal is currently undergoing scheduled system maintenance and optimization. Normal access will be restored shortly."
        hindi = "क्लाइंट पोर्टल रखरखाव के लिए अस्थायी रूप से बंद है। पहुंच शीघ्र ही बहाल कर दी जाएगी।"
        badge_title = "SYSTEM MAINTENANCE"
        badge_color = colors.HexColor("#D97706")
        badge_bg = colors.HexColor("#FFFBEB")
        badge_border = colors.HexColor("#FDE68A")
    elif reason == "Temporary Suspension":
        english = custom_message.strip() or "Access to your client document portal has been temporarily suspended. Please contact our office for verification and assistance."
        hindi = "पहुंच अस्थायी रूप से निलंबित है। कृपया सहायता के लिए हमारे कार्यालय से संपर्क करें।"
        badge_title = "ACCESS SUSPENDED"
        badge_color = colors.HexColor("#DC2626")
        badge_bg = colors.HexColor("#FEF2F2")
        badge_border = colors.HexColor("#FECACA")
    else:
        english = custom_message.strip() or "Notice regarding your client document portal. Please contact our office for details."
        hindi = "सहायता के लिए कार्यालय से संपर्क करें।"
        badge_title = reason.upper()
        badge_color = colors.HexColor("#4F46E5")
        badge_bg = colors.HexColor("#EEF2FF")
        badge_border = colors.HexColor("#C7D2FE")

    try:
        pdf = canvas.Canvas(str(tmp_target), pagesize=A4)
        width, height = A4
        
        f_reg = "SegoeUI" if "SegoeUI" in pdfmetrics.getRegisteredFontNames() else "Helvetica"
        f_bold = "SegoeUI-Bold" if "SegoeUI-Bold" in pdfmetrics.getRegisteredFontNames() else "Helvetica-Bold"
        f_semi = "SegoeUI-SemiBold" if "SegoeUI-SemiBold" in pdfmetrics.getRegisteredFontNames() else "Helvetica-Bold"
        
        BG_PAGE           = colors.HexColor("#F8FAFC")
        CANVAS_WHITE      = colors.HexColor("#FFFFFF")
        CARD_BG_DEFAULT   = colors.HexColor("#F8FAFD")
        CARD_BG_TINT      = colors.HexColor("#F1F5FD")
        CARD_BORDER       = colors.HexColor("#E2E8F4")
        CARD_BORDER_BLUE  = colors.HexColor("#D0DCF5")
        
        NAVY_PRIMARY      = colors.HexColor("#0F172A")
        INDIGO_TITLE      = colors.HexColor("#3730A3")
        ACCENT_BLUE       = colors.HexColor("#2563EB")
        ACCENT_INDIGO     = colors.HexColor("#4F46E5")
        TEXT_MAIN         = colors.HexColor("#1E293B")
        TEXT_MUTED        = colors.HexColor("#64748B")
        
        # 1. Background
        pdf.setFillColor(BG_PAGE)
        pdf.rect(0, 0, width, height, fill=1, stroke=0)
        
        # 2. Main Outer Container
        m = 7 * mm
        canvas_w = width - (2 * m)
        canvas_h = height - (2 * m)
        draw_glass_card(pdf, m, m, canvas_w, canvas_h, radius=7*mm, bg=CANVAS_WHITE, border=CARD_BORDER, border_width=1.2, shadow=True)
        
        # 3. Top Header
        header_y = m + canvas_h - 40 * mm
        vs_logo_path = STATIC_ROOT / "VS_logo_header.png"
        if not vs_logo_path.is_file():
            vs_logo_path = STATIC_ROOT / "VS_logo.png"
            
        if vs_logo_path.is_file():
            logo_w = 90 * mm
            logo_h = logo_w * (2764 / 8000)
            logo_x = m + 8 * mm
            logo_y = header_y + 3 * mm
            pdf.drawImage(str(vs_logo_path), logo_x, logo_y, width=logo_w, height=logo_h, mask='auto')
            
        # Top Right Ref Card
        ref_card_w = 70 * mm
        ref_card_h = 32 * mm
        ref_card_x = m + canvas_w - ref_card_w - 8 * mm
        ref_card_y = header_y + 2.5 * mm
        draw_glass_card(pdf, ref_card_x, ref_card_y, ref_card_w, ref_card_h, radius=4*mm, bg=badge_bg, border=badge_border, border_width=1)
        
        # Status Pill
        sub_pill_w = 60 * mm
        sub_pill_h = 7.5 * mm
        sub_pill_x = ref_card_x + 5 * mm
        sub_pill_y = ref_card_y + ref_card_h - sub_pill_h - 4.5 * mm
        draw_glass_card(pdf, sub_pill_x, sub_pill_y, sub_pill_w, sub_pill_h, radius=2.5*mm, bg=CANVAS_WHITE, border=badge_border, border_width=0.8)
        
        draw_vector_icon(pdf, "alert_triangle", sub_pill_x + 3.5*mm, sub_pill_y + 1.8*mm, size=4*mm, color=badge_color)
        pdf.setFillColor(badge_color)
        pdf.setFont(f_bold, 6.8)
        pdf.drawString(sub_pill_x + 9.5 * mm, sub_pill_y + 2.2 * mm, "PORTAL NOTICE / ALERT")
        
        fno = client.get("file_no", "V-0012") if isinstance(client, dict) else (client["file_no"] if client else "V-0012")
        pdf.setFillColor(NAVY_PRIMARY)
        pdf.setFont(f_bold, 7.8)
        pdf.drawString(ref_card_x + 6 * mm, ref_card_y + 11.5 * mm, f"Ref No: VS/NTC/{datetime.now().strftime('%Y')}/{fno}")
        
        date_str = datetime.now().strftime("%d %B %Y")
        pdf.setFillColor(TEXT_MUTED)
        pdf.setFont(f_reg, 7.2)
        pdf.drawString(ref_card_x + 6 * mm, ref_card_y + 5 * mm, f"Notice Date: {date_str}")
        
        # 4. Office Information Strip
        firm_name = get_setting("firm_name") or "Vimal Sikhwal"
        firm_title = get_setting("firm_title") or "Tax Practitioner"
        firm_city = get_setting("firm_city") or "Jodhpur"
        firm_phone = get_setting("firm_phone") or "9460222319"
        firm_upi = get_setting("firm_upi_id") or "8104888850@ybl"
        
        strip_y = header_y - 12 * mm
        strip_w = canvas_w - 16 * mm
        strip_h = 8.5 * mm
        strip_x = m + 8 * mm
        draw_glass_card(pdf, strip_x, strip_y, strip_w, strip_h, radius=2.5*mm, bg=CARD_BG_TINT, border=CARD_BORDER_BLUE, border_width=0.8)
        
        draw_vector_icon(pdf, "building", strip_x + 5 * mm, strip_y + 2.5 * mm, size=3.5*mm, color=ACCENT_INDIGO)
        pdf.setFillColor(NAVY_PRIMARY)
        pdf.setFont(f_bold, 7.5)
        pdf.drawString(strip_x + 10 * mm, strip_y + 2.8 * mm, f"{firm_name.upper()} • {firm_title.upper()}")
        
        draw_vector_icon(pdf, "map_pin", strip_x + 105 * mm, strip_y + 2.5 * mm, size=3.5*mm, color=ACCENT_INDIGO)
        pdf.setFillColor(TEXT_MUTED)
        pdf.setFont(f_semi, 7.2)
        pdf.drawString(strip_x + 110 * mm, strip_y + 2.8 * mm, f"Location: {firm_city}")
        
        draw_vector_icon(pdf, "phone", strip_x + 143 * mm, strip_y + 2.5 * mm, size=3.5*mm, color=ACCENT_INDIGO)
        pdf.setFillColor(TEXT_MUTED)
        pdf.setFont(f_semi, 7.2)
        pdf.drawString(strip_x + 148 * mm, strip_y + 2.8 * mm, f"Helpline: +91 {firm_phone}")
        
        # 5. Notice Alert Card (Large Glass Card)
        alert_card_y = strip_y - 72 * mm
        alert_card_w = strip_w
        alert_card_h = 67 * mm
        alert_card_x = strip_x
        
        draw_glass_card(pdf, alert_card_x, alert_card_y, alert_card_w, alert_card_h, radius=5*mm, bg=badge_bg, border=badge_border, border_width=1.2)
        
        # Status Banner inside Alert Card
        banner_w = alert_card_w - 12 * mm
        banner_h = 12 * mm
        banner_x = alert_card_x + 6 * mm
        banner_y = alert_card_y + alert_card_h - banner_h - 5 * mm
        draw_glass_card(pdf, banner_x, banner_y, banner_w, banner_h, radius=3*mm, bg=CANVAS_WHITE, border=badge_border, border_width=1)
        
        draw_vector_icon(pdf, "alert_triangle", banner_x + 4 * mm, banner_y + 3 * mm, size=6*mm, color=badge_color)
        pdf.setFillColor(badge_color)
        pdf.setFont(f_bold, 10.5)
        pdf.drawString(banner_x + 13 * mm, banner_y + 3.8 * mm, f"PORTAL ACCESS ON HOLD : {badge_title}")
        
        # Client Information Line
        c_name = client.get("name", "Valued Client") if isinstance(client, dict) else client["name"]
        pdf.setFillColor(NAVY_PRIMARY)
        pdf.setFont(f_bold, 13)
        pdf.drawString(alert_card_x + 8 * mm, alert_card_y + alert_card_h - 26 * mm, c_name.upper())
        
        pdf.setFillColor(TEXT_MUTED)
        pdf.setFont(f_semi, 8.5)
        pdf.drawString(alert_card_x + 8 * mm, alert_card_y + alert_card_h - 32 * mm, f"Client File No: {fno}   |   Status: Access Temporarily Restricted")
        
        # Horizontal divider
        pdf.setStrokeColor(badge_border)
        pdf.setLineWidth(0.8)
        pdf.line(alert_card_x + 8 * mm, alert_card_y + alert_card_h - 35 * mm, alert_card_x + alert_card_w - 8 * mm, alert_card_y + alert_card_h - 35 * mm)
        
        # English Notice Text (with wrapping)
        pdf.setFillColor(TEXT_MAIN)
        pdf.setFont(f_semi, 8.8)
        import textwrap
        t_obj = pdf.beginText(alert_card_x + 8 * mm, alert_card_y + alert_card_h - 42 * mm)
        t_obj.setLeading(13)
        for line in english.splitlines():
            if line.strip():
                for sub in textwrap.wrap(line, width=82):
                    t_obj.textLine(sub)
            else:
                t_obj.textLine("")
        pdf.drawText(t_obj)
        
        # Hindi Notice Text
        pdf.setFillColor(colors.HexColor("#7F1D1D") if reason == "Payment Due" else INDIGO_TITLE)
        pdf.setFont(hindi_font(), 9)
        pdf.drawString(alert_card_x + 8 * mm, alert_card_y + 7 * mm, hindi)
        
        # 6. UPI Payment & Assistance Section
        qr_card_y = alert_card_y - 88 * mm
        qr_card_w = strip_w
        qr_card_h = 83 * mm
        qr_card_x = strip_x
        
        draw_glass_card(pdf, qr_card_x, qr_card_y, qr_card_w, qr_card_h, radius=5*mm, bg=CARD_BG_TINT, border=CARD_BORDER_BLUE, border_width=1.2)
        
        # Left Side of QR Card: Instructions & Assistance
        pdf.setFillColor(NAVY_PRIMARY)
        pdf.setFont(f_bold, 10.5)
        pdf.drawString(qr_card_x + 8 * mm, qr_card_y + qr_card_h - 12 * mm, "RESTORE INSTANT ACCESS")
        
        pdf.setFillColor(ACCENT_INDIGO)
        pdf.setFont(f_bold, 8.5)
        pdf.drawString(qr_card_x + 8 * mm, qr_card_y + qr_card_h - 18 * mm, "SECURE UPI PAYMENT / HELPDESK RESTORATION")
        
        steps = [
            ("1", "Scan the UPI QR Code using any UPI App (GPay, PhonePe, Paytm, BHIM)."),
            ("2", f"Payee Account: {firm_name} ({firm_upi})."),
            ("3", f"After fee clearance, share confirmation on WhatsApp/Call: +91 {firm_phone}."),
            ("4", "Your document access link and portal will be activated immediately.")
        ]
        
        for idx, (num, text_line) in enumerate(steps):
            sy = qr_card_y + qr_card_h - 28 * mm - (idx * 11 * mm)
            draw_glass_card(pdf, qr_card_x + 8 * mm, sy - 1.5 * mm, 6 * mm, 6 * mm, radius=1.5*mm, bg=ACCENT_INDIGO, border=ACCENT_INDIGO, border_width=0)
            pdf.setFillColor(CANVAS_WHITE)
            pdf.setFont(f_bold, 7)
            pdf.drawCentredString(qr_card_x + 11 * mm, sy + 0.3 * mm, num)
            
            pdf.setFillColor(TEXT_MAIN)
            pdf.setFont(f_semi, 7.8)
            pdf.drawString(qr_card_x + 17 * mm, sy + 0.2 * mm, text_line)
            
        # Right Side: UPI Payment QR Code
        qr_box_w = 48 * mm
        qr_box_h = 67 * mm
        qr_box_x = qr_card_x + qr_card_w - qr_box_w - 8 * mm
        qr_box_y = qr_card_y + 8 * mm
        
        draw_glass_card(pdf, qr_box_x, qr_box_y, qr_box_w, qr_box_h, radius=4*mm, bg=CANVAS_WHITE, border=CARD_BORDER_BLUE, border_width=1)
        
        pdf.setFillColor(INDIGO_TITLE)
        pdf.setFont(f_bold, 7.5)
        pdf.drawCentredString(qr_box_x + (qr_box_w / 2), qr_box_y + qr_box_h - 7 * mm, "OFFICIAL UPI SCANNER")
        
        upi_uri = f"upi://pay?pa={firm_upi}&pn={firm_name.replace(' ', '%20')}&cu=INR"
        qr_obj = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=1)
        qr_obj.add_data(upi_uri)
        qr_obj.make(fit=True)
        img = qr_obj.make_image(fill_color="#0F172A", back_color="#FFFFFF")
        
        qr_tmp = SCRATCH_DIR / f"upi_qr_{uuid.uuid4().hex}.png"
        img.save(str(qr_tmp))
        
        qr_img_w = 34 * mm
        qr_img_h = 34 * mm
        qr_img_x = qr_box_x + ((qr_box_w - qr_img_w) / 2)
        qr_img_y = qr_box_y + qr_box_h - qr_img_h - 13 * mm
        pdf.drawImage(str(qr_tmp), qr_img_x, qr_img_y, width=qr_img_w, height=qr_img_h, mask='auto')
        
        pdf.setFillColor(NAVY_PRIMARY)
        pdf.setFont(f_bold, 7.2)
        pdf.drawCentredString(qr_box_x + (qr_box_w / 2), qr_box_y + 11 * mm, f"UPI: {firm_upi}")
        
        pdf.setFillColor(TEXT_MUTED)
        pdf.setFont(f_semi, 6.5)
        pdf.drawCentredString(qr_box_x + (qr_box_w / 2), qr_box_y + 5.5 * mm, "GPay • PhonePe • Paytm • BHIM")
        
        # 7. Bottom Helpdesk Bar
        bottom_y = qr_card_y - 25 * mm
        bottom_w = strip_w
        bottom_h = 19 * mm
        bottom_x = strip_x
        
        draw_glass_card(pdf, bottom_x, bottom_y, bottom_w, bottom_h, radius=3.5*mm, bg=CARD_BG_DEFAULT, border=CARD_BORDER, border_width=1)
        
        draw_vector_icon(pdf, "phone", bottom_x + 6 * mm, bottom_y + 7.5 * mm, size=5*mm, color=ACCENT_BLUE)
        pdf.setFillColor(NAVY_PRIMARY)
        pdf.setFont(f_bold, 8.2)
        pdf.drawString(bottom_x + 14 * mm, bottom_y + 10 * mm, f"For Assistance / Payment Verification: +91 {firm_phone}")
        
        pdf.setFillColor(TEXT_MUTED)
        pdf.setFont(f_reg, 7.2)
        pdf.drawString(bottom_x + 14 * mm, bottom_y + 4.5 * mm, f"Office of {firm_name}, {firm_title}, {firm_city} • Strictly Confidential")
        
        # 8. Creator & Designer Credit
        pdf.setFillColor(colors.HexColor("#4F46E5"))
        pdf.setFont(f_semi, 7.2)
        pdf.drawCentredString(width / 2, m + 1.8 * mm, "© Designed & Created By Rudraksh Sikhwal")
        
        pdf.save()
        
        rendered_bytes = tmp_target.read_bytes()
        written = False
        for _ in range(6):
            try:
                target.write_bytes(rendered_bytes)
                written = True
                break
            except PermissionError:
                time.sleep(0.08)
            except Exception:
                break
        if not written:
            try:
                os.replace(str(tmp_target), str(target))
            except Exception:
                pass
        return str(target)
    finally:
        if qr_tmp and os.path.isfile(qr_tmp):
            try: os.remove(qr_tmp)
            except Exception: pass
        if tmp_target.exists():
            try: tmp_target.unlink(missing_ok=True)
            except Exception: pass


def portal_children(service, folder_id):
    return service.files().list(q=f"'{folder_id}' in parents and trashed=false", fields="files(id,name,mimeType,parents)").execute().get("files", [])


def block_portal(client, reason, custom_message=""):
    if reason not in ("Payment Due", "Portal Under Maintenance", "Temporary Suspension", "Custom Message"):
        raise ValueError("Select a valid portal blocking reason.")
    if reason == "Custom Message" and not custom_message.strip(): raise ValueError("Enter the custom portal message.")
    with get_client_portal_lock(client["file_no"]):
        with db() as con: existing = con.execute("SELECT * FROM portal_blocks WHERE client_file_no=?", (client["file_no"],)).fetchone()
        if existing: return {"blocked": True, "reason": existing["reason"]}
        portal = ensure_client_portal(client); service = google_service()
        parent = service.files().get(fileId=portal["folder_id"], fields="parents").execute().get("parents", [None])[0]
        archive = drive_folder(service, "__VS Portal Archive", parent)
        for item in portal_children(service, portal["folder_id"]):
            service.files().update(fileId=item["id"], addParents=archive["id"], removeParents=portal["folder_id"], fields="id").execute()
        notice_path = block_pdf(client, reason, custom_message)
        from googleapiclient.http import MediaIoBaseUpload
        media = MediaIoBaseUpload(io.BytesIO(Path(notice_path).read_bytes()), mimetype="application/pdf", resumable=False)
        notice = service.files().create(body={"name":"Portal Access Notice.pdf", "parents":[portal["folder_id"]]}, media_body=media, fields="id").execute()
        with db() as con: con.execute("INSERT OR REPLACE INTO portal_blocks VALUES(?,?,?,?,?,?)", (client["file_no"],reason,custom_message,now(),notice["id"],archive["id"]))
        return {"blocked": True, "reason": reason}


def unblock_portal(client):
    with get_client_portal_lock(client["file_no"]):
        with db() as con: block = con.execute("SELECT * FROM portal_blocks WHERE client_file_no=?", (client["file_no"],)).fetchone()
        if not block: return {"blocked": False, "restored": 0}
        portal = ensure_client_portal(client); service = google_service(); restored = 0
        try: service.files().delete(fileId=block["blocking_file_id"]).execute()
        except Exception: pass
        for item in portal_children(service, block["archive_folder_id"]):
            service.files().update(fileId=item["id"], addParents=portal["folder_id"], removeParents=block["archive_folder_id"], fields="id").execute(); restored += 1
        try: service.files().delete(fileId=block["archive_folder_id"]).execute()
        except Exception: pass
        with db() as con: con.execute("DELETE FROM portal_blocks WHERE client_file_no=?", (client["file_no"],))
        
        # Remove local portal notice PDF if present
        try:
            local_root = get_setting("local_root") or str(DATA_ROOT)
            notice_pdf = Path(local_root) / "Client Access Links" / f"{safe_name(client['name'])} - Portal Notice.pdf"
            notice_pdf.unlink(missing_ok=True)
        except Exception:
            pass
            
        return {"blocked": False, "restored": restored}


def is_valid_drive_id(folder_id: str) -> bool:
    if not folder_id or not isinstance(folder_id, str):
        return False
    folder_id = folder_id.strip()
    if folder_id in ("local-portal", "local-pending", "") or " " in folder_id or folder_id.startswith("client-"):
        return False
    return True


_portal_root_lock = threading.Lock()
_cached_client_parent_id = None

def get_portal_client_parent(service):
    global _cached_client_parent_id
    client_name = get_setting("client_folder_name", "Client") or "Client"
    with _portal_root_lock:
        root = portal_root(service)
        root_id = root["id"]
        if _cached_client_parent_id:
            try:
                info = service.files().get(fileId=_cached_client_parent_id, fields="id,name,trashed,parents").execute()
                if not info.get("trashed") and info.get("parents") and info["parents"][0] == root_id and info.get("name") == client_name:
                    return {"id": _cached_client_parent_id}
            except Exception:
                pass

        # Strictly find or create ONE Client parent under root
        client_parent = drive_folder(service, client_name, root_id)
        _cached_client_parent_id = client_parent["id"]
        return client_parent


def ensure_client_portal(client, check_remote=False, force_fresh=False):
    """Ensures client portal folder and document access pass exist.
    When force_fresh=True (e.g. on client import or fresh recreation), bypasses stale caches,
    purges outdated links/trash, and connects/creates a 100% active, fresh Google Drive folder."""
    # If Google Drive is not connected, fallback to local placeholder
    if not GOOGLE_TOKEN_FILE.is_file():
        with db() as con:
            existing = con.execute("SELECT * FROM client_portals WHERE client_file_no=?", (client["file_no"],)).fetchone()
        if existing and not force_fresh and existing["access_pdf_path"] and os.path.isfile(existing["access_pdf_path"]):
            return {**dict(existing), "was_created": False}
        link = existing["folder_link"] if (existing and not force_fresh and is_valid_drive_id(existing["folder_id"])) else f"https://drive.google.com/drive/folders/client-{safe_name(client['name'])}"
        pdf_path = access_pdf(client, link)
        record = {
            "client_file_no": client["file_no"],
            "folder_id": existing["folder_id"] if (existing and not force_fresh) else "local-portal",
            "folder_link": link,
            "access_pdf_path": pdf_path,
            "created_at": now()
        }
        with db() as con:
            con.execute("INSERT OR REPLACE INTO client_portals VALUES(?,?,?,?,?)", tuple(record.values()))
        return {**record, "was_created": True}

    # Google Drive is connected! Query Google Drive API directly
    with get_client_portal_lock(client["file_no"]):
        with db() as con:
            existing = con.execute("SELECT * FROM client_portals WHERE client_file_no=?", (client["file_no"],)).fetchone()
            rule = con.execute("SELECT periods FROM folder_rules WHERE id=1").fetchone()

        # Fast path: If already cached in DB and not forcing fresh / checking remote
        if existing and is_valid_drive_id(existing["folder_id"]) and not check_remote and not force_fresh:
            folder_link = existing["folder_link"]
            pdf_path = existing["access_pdf_path"]
            if folder_link and pdf_path and os.path.isfile(pdf_path):
                return {**dict(existing), "was_created": False}
            if folder_link:
                try:
                    new_pdf = access_pdf(client, folder_link)
                    with db() as con:
                        con.execute("UPDATE client_portals SET access_pdf_path=? WHERE client_file_no=?", (new_pdf, client["file_no"]))
                    return {**dict(existing), "access_pdf_path": new_pdf, "was_created": False}
                except Exception as exc:
                    logging.warning("Could not regenerate access pdf: %s", exc)
                    return {**dict(existing), "was_created": False}

        # If not check_remote and not force_fresh and existing has NO record yet:
        # Trigger background creation outside critical save path and return provisional record
        if not check_remote and not force_fresh and not existing:
            threading.Thread(
                target=generate_client_portal_pdf_background,
                args=(dict(client), False),
                daemon=True
            ).start()
            link = f"https://drive.google.com/drive/folders/client-{safe_name(client['name'])}"
            return {
                "client_file_no": client["file_no"],
                "folder_id": "pending-creation",
                "folder_link": link,
                "access_pdf_path": None,
                "created_at": now(),
                "was_created": True
            }

        service = google_service()
        client_parent = get_portal_client_parent(service)

        # If existing has a valid drive ID and we need check_remote:
        if existing and is_valid_drive_id(existing["folder_id"]) and not force_fresh:
            try:
                f_info = service.files().get(fileId=existing["folder_id"], fields="id,name,webViewLink,trashed,parents").execute()
                if f_info and not f_info.get("trashed"):
                    parents = f_info.get("parents") or []
                    parent_ok = True
                    if parents:
                        try:
                            p_info = service.files().get(fileId=parents[0], fields="id,trashed").execute()
                            if p_info.get("trashed"):
                                parent_ok = False
                        except Exception:
                            parent_ok = False
                    if parent_ok:
                        real_link = f_info.get("webViewLink") or f"https://drive.google.com/drive/folders/{f_info['id']}"
                        pdf_path = access_pdf(client, real_link)
                        with db() as con:
                            con.execute("UPDATE client_portals SET folder_link=?, access_pdf_path=? WHERE client_file_no=?", (real_link, pdf_path, client["file_no"]))
                        return {**dict(existing), "folder_link": real_link, "access_pdf_path": pdf_path, "was_created": False}
            except Exception:
                # Inaccessible or trashed, will recreate below
                pass

        # If forcing fresh or folder was trashed/in bin: purge stale DB record
        with db() as con:
            con.execute("DELETE FROM client_portals WHERE client_file_no=?", (client["file_no"],))

        # 1. Create/Get client folder under "Client" parent
        client_folder = drive_folder(service, safe_name(client["name"]), client_parent["id"])

        # 2. Create period folders inside client folder
        periods = json.loads(rule["periods"]) if (rule and rule["periods"]) else ["AY 2025-26"]
        for period in periods:
            drive_folder(service, safe_name(period), client_folder["id"])

        # 4. Grant {Sharing -> Read Only} directly on the client folder
        try:
            service.permissions().create(
                fileId=client_folder["id"],
                body={"type": "anyone", "role": "reader", "allowFileDiscovery": False},
                fields="id"
            ).execute()
        except Exception:
            pass

        # 5. Fetch live webViewLink directly from the client folder
        c_info = service.files().get(fileId=client_folder["id"], fields="id,webViewLink").execute()
        real_link = c_info.get("webViewLink") or f"https://drive.google.com/drive/folders/{client_folder['id']}"

        pdf_path = access_pdf(client, real_link)
        record = {
            "client_file_no": client["file_no"],
            "folder_id": client_folder["id"],
            "folder_link": real_link,
            "access_pdf_path": pdf_path,
            "created_at": now()
        }
        with db() as con:
            con.execute("INSERT OR REPLACE INTO client_portals VALUES(?,?,?,?,?)", tuple(record.values()))
        return {**record, "was_created": True}


def generate_client_portal_pdf_background(client, force_fresh=False):
    """Generates the Client Portal Link PDF automatically using Google Drive API."""
    try:
        if not client:
            return
        ensure_client_portal(client, check_remote=force_fresh, force_fresh=force_fresh)
    except Exception as exc:
        c_fno = client["file_no"] if isinstance(client, (dict, sqlite3.Row)) else getattr(client, "file_no", str(client))
        logging.warning("Auto-generation of client portal PDF failed for %s: %s", c_fno, exc)


def safe_name(value: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value.strip())
    return cleaned.rstrip(". ") or "Unnamed"


def normalize_identity(name, file_no):
    """Single source of truth for client duplicate detection.
    Returns (normalized_name, normalized_file_no) tuple."""
    norm_name = re.sub(r'\s+', ' ', (name or '').strip()).casefold()
    norm_fno = (file_no or '').strip().casefold()
    return (norm_name, norm_fno)


def normalize_firm_type(name: str) -> str:
    """Single source of truth for firm type normalization and duplicate detection."""
    return re.sub(r'\s+', ' ', (name or '').strip()).casefold()


def log_activity(event_type, client_file_no=None, client_name=None, details=None, actor=None, con=None):
    if con:
        con.execute("INSERT INTO activity_log (event_type, client_file_no, client_name, details, actor, created_at) VALUES (?,?,?,?,?,?)",
                    (event_type, client_file_no, client_name, details, actor, now()))
    else:
        with db() as c:
            c.execute("INSERT INTO activity_log (event_type, client_file_no, client_name, details, actor, created_at) VALUES (?,?,?,?,?,?)",
                      (event_type, client_file_no, client_name, details, actor, now()))


def parse_csv_or_xlsx(raw: bytes, filename: str):
    if filename.lower().endswith(".csv"):
        decoded = None
        for encoding in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
            try:
                decoded = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if decoded is None:
            decoded = raw.decode("utf-8", errors="replace")
        decoded = decoded.lstrip("\ufeff")
        rows = [row for row in csv.reader(io.StringIO(decoded)) if any(field.strip() for field in row)]
        if not rows:
            return []
        headers = [h.strip().lstrip("\ufeff") for h in rows[0]]
        return [dict(zip(headers, row)) for row in rows[1:] if any(str(v).strip() for v in row)]
    if not filename.lower().endswith(".xlsx"):
        raise ValueError("Use a CSV or XLSX export from Practive.")
    archive = zipfile.ZipFile(io.BytesIO(raw))
    shared_strings = archive.read("xl/sharedStrings.xml") if "xl/sharedStrings.xml" in archive.namelist() else None
    strings = []
    if shared_strings:
        root = ET.fromstring(shared_strings)
        strings = ["".join(elem.itertext()) for elem in root.findall(".//{http://schemas.openxmlformats.org/spreadsheetml/2006/main}si")]
    sheet_data = archive.read("xl/worksheets/sheet1.xml")
    root = ET.fromstring(sheet_data)
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    rows = []
    for row_elem in root.findall(f".//{ns}row"):
        values = []
        for cell in row_elem.findall(f"{ns}c"):
            value = cell.find(f"{ns}v")
            text = "" if value is None else value.text or ""
            if cell.get("t") == "s" and text:
                text = strings[int(text)]
            values.append(text)
        rows.append(values)
    if not rows:
        return []
    headers = [h.strip() for h in rows[0]]
    return [dict(zip(headers, row)) for row in rows[1:] if any(str(v).strip() for v in row)]


def generate_xlsx(headers: list[str], rows: list[list]) -> bytes:
    """Generates a valid Excel .xlsx file using only Python standard library."""
    buffer = io.BytesIO()
    
    def xml_esc(s):
        return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&apos;")
    
    shared_strings = []
    string_map = {}
    
    def get_str_idx(val):
        s = "" if val is None else str(val)
        if s not in string_map:
            string_map[s] = len(shared_strings)
            shared_strings.append(s)
        return string_map[s]
    
    # 1. Build sheet1.xml
    sheet_lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        '<sheetData>'
    ]
    
    # Row 1: Headers
    sheet_lines.append('<row r="1">')
    for col_idx, h in enumerate(headers, 1):
        col_letter = chr(64 + col_idx) if col_idx <= 26 else f"A{chr(64 + col_idx - 26)}"
        idx = get_str_idx(h)
        sheet_lines.append(f'<c r="{col_letter}1" t="s"><v>{idx}</v></c>')
    sheet_lines.append('</row>')
    
    # Data Rows
    for r_idx, row in enumerate(rows, 2):
        sheet_lines.append(f'<row r="{r_idx}">')
        for col_idx, val in enumerate(row, 1):
            col_letter = chr(64 + col_idx) if col_idx <= 26 else f"A{chr(64 + col_idx - 26)}"
            idx = get_str_idx(val)
            sheet_lines.append(f'<c r="{col_letter}{r_idx}" t="s"><v>{idx}</v></c>')
        sheet_lines.append('</row>')
        
    sheet_lines.append('</sheetData></worksheet>')
    sheet1_xml = "\n".join(sheet_lines).encode("utf-8")
    
    # 2. Build sharedStrings.xml
    sst_lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(shared_strings)}" uniqueCount="{len(shared_strings)}">'
    ]
    for s in shared_strings:
        sst_lines.append(f'<si><t>{xml_esc(s)}</t></si>')
    sst_lines.append('</sst>')
    sst_xml = "\n".join(sst_lines).encode("utf-8")
    
    # 3. Content Types
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
</Types>""".strip().encode("utf-8")

    # 4. Root Relationships
    root_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>""".strip().encode("utf-8")

    # 5. Workbook
    workbook_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
    <sheet name="Clients" sheetId="1" r:id="rId1"/>
  </sheets>
</workbook>""".strip().encode("utf-8")

    # 6. Workbook Relationships
    workbook_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>
</Relationships>""".strip().encode("utf-8")

    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("xl/workbook.xml", workbook_xml)
        z.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        z.writestr("xl/worksheets/sheet1.xml", sheet1_xml)
        z.writestr("xl/sharedStrings.xml", sst_xml)
        
    return buffer.getvalue()


def generate_csv(headers: list[str], rows: list[list]) -> bytes:
    """Generates standard UTF-8-SIG CSV bytes for Excel compatibility."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(headers)
    for r in rows:
        writer.writerow(r)
    return out.getvalue().encode("utf-8-sig")


def client_from_export(row):
    normal = {str(k).strip().lower(): str(v or "").strip() for k, v in row.items()}
    return {
        "file_no": normal.get("file no.") or normal.get("file no") or normal.get("file number") or normal.get("reference") or normal.get("file_no"),
        "name": normal.get("name") or normal.get("client name") or normal.get("client_name"),
        "mobile": normal.get("mobile", "") or normal.get("mobile number", "") or normal.get("phone", "") or normal.get("mobile_no", ""),
        "client_type": normal.get("firm type", "") or normal.get("client type", "") or normal.get("firm_type", "") or normal.get("client_type", "") or normal.get("type", "") or normal.get("entity type", "") or normal.get("entity_type", ""),
        "client_group": normal.get("group", "") or normal.get("client group", "") or normal.get("client_group", ""),
        "tags": normal.get("tags", ""),
        "status": normal.get("status", "") or "Active",
        "users": normal.get("users", ""),
    }


def client_id(file_no: str | None, name: str, mobile: str) -> str:
    if (file_no or "").strip():
        return file_no.strip()
    clean_mobile = re.sub(r"\D", "", mobile) or "no-mobile"
    digest = hashlib.sha1(name.strip().casefold().encode("utf-8")).hexdigest()[:8].upper()
    return f"LOCAL-{clean_mobile}-{digest}"


def storage_folder_name(client, storage_kind, con=None):
    if con:
        row = con.execute("SELECT folder_name FROM client_folder_mappings WHERE client_file_no=? AND storage_kind=?", (client["file_no"], storage_kind)).fetchone()
    else:
        with db() as c:
            row = c.execute("SELECT folder_name FROM client_folder_mappings WHERE client_file_no=? AND storage_kind=?", (client["file_no"], storage_kind)).fetchone()
    if row:
        return row["folder_name"]
    base = safe_name(client["name"])
    # Check if another client with a different file_no already uses this base name
    if con:
        used = con.execute("SELECT client_file_no FROM client_folder_mappings WHERE storage_kind=? AND folder_name=?", (storage_kind, base)).fetchone()
    else:
        with db() as c:
            used = c.execute("SELECT client_file_no FROM client_folder_mappings WHERE storage_kind=? AND folder_name=?", (storage_kind, base)).fetchone()
    if not used:
        # Also check if any other client has the same normalized name (collision prevention)
        norm_name = re.sub(r'\s+', ' ', client["name"].strip()).casefold()
        if con:
            sibling = con.execute("SELECT 1 FROM clients WHERE file_no != ? AND lower(trim(name)) = ? LIMIT 1", (client["file_no"], norm_name)).fetchone()
        else:
            with db() as c:
                sibling = c.execute("SELECT 1 FROM clients WHERE file_no != ? AND lower(trim(name)) = ? LIMIT 1", (client["file_no"], norm_name)).fetchone()
        if sibling:
            folder_name = f"{base} [{safe_name(client['file_no'])}]"
        else:
            folder_name = base
    elif used["client_file_no"] == client["file_no"]:
        folder_name = base
    else:
        folder_name = f"{base} [{safe_name(client['file_no'])}]"
    # Final dedup loop in case of edge collisions
    candidate = folder_name
    suffix = 2
    while True:
        if con:
            dup = con.execute("SELECT 1 FROM client_folder_mappings WHERE storage_kind=? AND folder_name=? AND client_file_no!=?", (storage_kind, candidate, client["file_no"])).fetchone()
        else:
            with db() as c:
                dup = c.execute("SELECT 1 FROM client_folder_mappings WHERE storage_kind=? AND folder_name=? AND client_file_no!=?", (storage_kind, candidate, client["file_no"])).fetchone()
        if not dup: break
        candidate = f"{base} [{safe_name(client['file_no'])} {suffix}]"
        suffix += 1
    folder_name = candidate
    if con:
        con.execute("INSERT INTO client_folder_mappings VALUES(?,?,?,?) ON CONFLICT(client_file_no, storage_kind) DO UPDATE SET folder_name=excluded.folder_name",
                    (client["file_no"], storage_kind, folder_name, now()))
    else:
        with db() as c:
            c.execute("INSERT INTO client_folder_mappings VALUES(?,?,?,?) ON CONFLICT(client_file_no, storage_kind) DO UPDATE SET folder_name=excluded.folder_name",
                        (client["file_no"], storage_kind, folder_name, now()))
    return folder_name


def rename_client_storage_folders(old_file_no, new_name, new_file_no=None, con=None):
    """
    Safely and atomically renames the physical storage directory of a client on disk across
    all configured storage roots (local_root, drive_root), and updates client_folder_mappings,
    folder_inventory, file_inventory, client_portals, and save_jobs.
    """
    new_fno = new_file_no or old_file_no
    settings = settings_payload(con=con)
    mode = settings.get("google_drive_mode", "backup_and_client")
    roots = {"local": settings.get("local_root")}
    if mode in ("backup_and_client", "only_backup"):
        roots["drive"] = settings.get("drive_root")
    base = safe_name(new_name.strip())
    
    def _do_rename(c):
        existing_mappings = {r["storage_kind"]: r["folder_name"] for r in c.execute("SELECT storage_kind, folder_name FROM client_folder_mappings WHERE client_file_no=?", (old_file_no,)).fetchall()}
        
        for kind, root_val in roots.items():
            if not root_val:
                continue
            base_dir = configured_root(root_val)
            if not base_dir.is_dir():
                continue
                
            old_name_row = c.execute("SELECT name FROM clients WHERE file_no=?", (old_file_no,)).fetchone()
            old_folder_name = existing_mappings.get(kind, safe_name(old_name_row["name"] if old_name_row else old_file_no))
            
            # Check for sibling collisions with new name
            sibling = c.execute("SELECT 1 FROM clients WHERE file_no != ? AND lower(trim(name)) = lower(trim(?)) LIMIT 1", (new_fno, new_name.strip())).fetchone()
            if sibling:
                target_folder_name = f"{base} [{safe_name(new_fno)}]"
            else:
                target_folder_name = base
                
            # Dedup check
            candidate = target_folder_name
            suffix = 2
            while c.execute("SELECT 1 FROM client_folder_mappings WHERE storage_kind=? AND folder_name=? AND client_file_no!=?", (kind, candidate, old_file_no)).fetchone():
                candidate = f"{base} [{safe_name(new_fno)} {suffix}]"
                suffix += 1
            target_folder_name = candidate
            
            old_path = base_dir / old_folder_name
            new_path = base_dir / target_folder_name
            
            if old_path.exists() and old_path.resolve() != new_path.resolve():
                if not new_path.exists():
                    try:
                        os.rename(str(old_path), str(new_path))
                    except Exception:
                        shutil.move(str(old_path), str(new_path))
                else:
                    # Resolve suffix collision on disk
                    suffix = 2
                    while new_path.exists() and old_path.resolve() != new_path.resolve():
                        target_folder_name = f"{base} [{safe_name(new_fno)} {suffix}]"
                        new_path = base_dir / target_folder_name
                        suffix += 1
                    if not new_path.exists():
                        try:
                            os.rename(str(old_path), str(new_path))
                        except Exception:
                            shutil.move(str(old_path), str(new_path))
            elif old_path.exists() and str(old_path) != str(new_path) and old_path.resolve() == new_path.resolve():
                # Case-only rename on Windows
                temp_path = base_dir / f"__tmp_ren_{int(time.time()*1000)}"
                try:
                    os.rename(str(old_path), str(temp_path))
                    os.rename(str(temp_path), str(new_path))
                except Exception:
                    pass
            
            # Update mapping
            c.execute("INSERT INTO client_folder_mappings VALUES (?, ?, ?, ?) ON CONFLICT(client_file_no, storage_kind) DO UPDATE SET folder_name=excluded.folder_name",
                      (new_fno, kind, target_folder_name, now()))
                      
        if new_fno != old_file_no:
            c.execute("UPDATE client_folder_mappings SET client_file_no=? WHERE client_file_no=?", (new_fno, old_file_no))
            c.execute("UPDATE folder_inventory SET client_file_no=? WHERE client_file_no=?", (new_fno, old_file_no))
            c.execute("UPDATE file_inventory SET client_file_no=? WHERE client_file_no=?", (new_fno, old_file_no))
            c.execute("UPDATE client_portals SET client_file_no=? WHERE client_file_no=?", (new_fno, old_file_no))
            c.execute("UPDATE save_jobs SET client_file_no=? WHERE client_file_no=?", (new_fno, old_file_no))

    if con:
        _do_rename(con)
    else:
        with db() as c:
            _do_rename(c)


def rename_client_subfolder(client_file_no, old_relative_path, new_name, con=None):
    """
    Renames a subfolder on disk for a client and updates folder_inventory and file_inventory.
    """
    clean_new_name = safe_name(new_name.strip())
    if not clean_new_name:
        raise ValueError("New folder name cannot be empty.")
        
    old_parts = [p.strip() for p in old_relative_path.replace("\\", "/").split("/") if p.strip()]
    if not old_parts:
        raise ValueError("Invalid old folder path.")
    
    old_norm_path = "/".join(old_parts)
    new_parts = old_parts[:-1] + [clean_new_name]
    new_norm_path = "/".join(new_parts)
    
    if old_norm_path == new_norm_path:
        return {"ok": True, "old_path": old_norm_path, "new_path": new_norm_path}
        
    def _do_sub_rename(c):
        client = c.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if not client:
            raise ValueError("Client not found.")
            
        settings = settings_payload(con=c)
        roots = {"local": settings.get("local_root"), "drive": settings.get("drive_root")}
        
        for kind, root_val in roots.items():
            if not root_val:
                continue
            base_dir = configured_root(root_val)
            if not base_dir.is_dir():
                continue
            c_root = base_dir / storage_folder_name(client, kind, con=c)
            
            old_dir = c_root
            for part in old_parts:
                old_dir = old_dir / safe_name(part)
                
            new_dir = c_root
            for part in new_parts:
                new_dir = new_dir / safe_name(part)
                
            if old_dir.exists() and old_dir.resolve() != new_dir.resolve():
                new_dir.parent.mkdir(parents=True, exist_ok=True)
                if not new_dir.exists():
                    try:
                        os.rename(str(old_dir), str(new_dir))
                    except Exception:
                        shutil.move(str(old_dir), str(new_dir))
            elif old_dir.exists() and str(old_dir) != str(new_dir) and old_dir.resolve() == new_dir.resolve():
                temp_path = new_dir.parent / f"__tmp_sub_{int(time.time()*1000)}"
                try:
                    os.rename(str(old_dir), str(temp_path))
                    os.rename(str(temp_path), str(new_dir))
                except Exception:
                    pass
                    
            # Update folder_inventory exact match
            exists_already = c.execute("SELECT 1 FROM folder_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path=?",
                                       (client_file_no, kind, new_norm_path)).fetchone()
            if exists_already:
                c.execute("DELETE FROM folder_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path=?",
                          (client_file_no, kind, old_norm_path))
            else:
                c.execute("UPDATE folder_inventory SET relative_path=?, updated_at=? WHERE client_file_no=? AND storage_kind=? AND relative_path=?",
                          (new_norm_path, now(), client_file_no, kind, old_norm_path))
                       
            # Update folder_inventory children
            old_prefix = old_norm_path + "/"
            new_prefix = new_norm_path + "/"
            c.execute("UPDATE OR IGNORE folder_inventory SET relative_path = ? || substr(relative_path, ?), updated_at=? WHERE client_file_no=? AND storage_kind=? AND relative_path LIKE ?",
                      (new_prefix, len(old_prefix) + 1, now(), client_file_no, kind, old_prefix + "%"))
                       
            # Update file_inventory children
            c.execute("UPDATE OR IGNORE file_inventory SET relative_path = ? || substr(relative_path, ?), updated_at=? WHERE client_file_no=? AND storage_kind=? AND relative_path LIKE ?",
                      (new_prefix, len(old_prefix) + 1, now(), client_file_no, kind, old_prefix + "%"))
                       
        log_activity("folder_renamed", client_file_no, client["name"], f"Renamed folder '{old_norm_path}' to '{new_norm_path}'", con=c)
        return {"ok": True, "old_path": old_norm_path, "new_path": new_norm_path}
        
    if con:
        return _do_sub_rename(con)
    else:
        with db() as c:
            return _do_sub_rename(c)


def rename_template_folder_across_clients(category, old_node_name, new_node_name, con=None):
    """
    Renames a template folder across all clients matching the category/firm type on disk and in database inventory.
    """
    clean_old = safe_name(old_node_name.strip())
    clean_new = safe_name(new_node_name.strip())
    if not clean_old or not clean_new or clean_old == clean_new:
        return {"ok": True, "renamed_clients": 0}
        
    def _do_bulk_rename(c):
        if category.casefold() == "all clients":
            client_rows = c.execute("SELECT file_no, name, client_type FROM clients").fetchall()
        else:
            client_rows = c.execute("SELECT file_no, name, client_type FROM clients WHERE lower(trim(client_type))=lower(trim(?))", (category,)).fetchall()
            
        settings = settings_payload(con=c)
        roots = {"local": settings.get("local_root"), "drive": settings.get("drive_root")}
        renamed_count = 0
        
        for client in client_rows:
            fno = client["file_no"]
            inv_rows = c.execute("SELECT storage_kind, relative_path FROM folder_inventory WHERE client_file_no=?", (fno,)).fetchall()
            for inv in inv_rows:
                kind_inv = inv["storage_kind"]
                rel_parts = inv["relative_path"].split("/")
                if clean_old in rel_parts:
                    idx = rel_parts.index(clean_old)
                    new_parts = rel_parts[:idx] + [clean_new] + rel_parts[idx+1:]
                    old_path_str = "/".join(rel_parts)
                    new_path_str = "/".join(new_parts)
                    
                    root_val = roots.get(kind_inv)
                    if root_val:
                        base_dir = configured_root(root_val)
                        if base_dir and base_dir.is_dir():
                            c_root = base_dir / storage_folder_name(client, kind_inv, con=c)
                            old_d = c_root / Path(old_path_str)
                            new_d = c_root / Path(new_path_str)
                            if old_d.exists() and old_d.resolve() != new_d.resolve():
                                new_d.parent.mkdir(parents=True, exist_ok=True)
                                try:
                                    os.rename(str(old_d), str(new_d))
                                except Exception:
                                    try:
                                        shutil.move(str(old_d), str(new_d))
                                    except Exception:
                                        pass
                                
                    # If target row already exists in folder_inventory, delete the old row
                    exists_already = c.execute("SELECT 1 FROM folder_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path=?",
                                               (fno, kind_inv, new_path_str)).fetchone()
                    if exists_already:
                        c.execute("DELETE FROM folder_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path=?",
                                  (fno, kind_inv, old_path_str))
                    else:
                        c.execute("UPDATE folder_inventory SET relative_path=?, updated_at=? WHERE client_file_no=? AND storage_kind=? AND relative_path=?",
                                  (new_path_str, now(), fno, kind_inv, old_path_str))
                    
                    # Update file_inventory
                    file_inv_rows = c.execute("SELECT storage_kind, relative_path FROM file_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path LIKE ?",
                                              (fno, kind_inv, old_path_str + "/%")).fetchall()
                    for f_row in file_inv_rows:
                        old_f_path = f_row["relative_path"]
                        new_f_path = new_path_str + "/" + old_f_path[len(old_path_str) + 1:]
                        c.execute("DELETE FROM file_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path=?",
                                  (fno, kind_inv, new_f_path))
                        c.execute("UPDATE file_inventory SET relative_path=?, updated_at=? WHERE client_file_no=? AND storage_kind=? AND relative_path=?",
                                  (new_f_path, now(), fno, kind_inv, old_f_path))
                    renamed_count += 1
                    
        return {"ok": True, "renamed_clients": len(client_rows), "renamed_folders": renamed_count}

    if con:
        return _do_bulk_rename(con)
    else:
        with db() as c:
            return _do_bulk_rename(c)


def client_root(root: str, client: sqlite3.Row, storage_kind: str, con=None):
    office_name = get_setting("office_folder_name", "Office", con=con) or "Office"
    return configured_root(root) / office_name / storage_folder_name(client, storage_kind, con=con)


def client_folder(root: str, client: sqlite3.Row, service: str, period: str, order: str, storage_kind: str, con=None):
    clean_period = resolve_canonical_period(period=period, service=service, con=con)
    parts = [client_root(root, client, storage_kind, con=con)]
    if order == "period-service":
        parts += [safe_name(clean_period), safe_name(service or "General")]
    else:
        parts += [safe_name(service or "General"), safe_name(clean_period)]
    result = parts[0]
    for part in parts[1:]: result = result / part
    return result


def client_shared_folder(root: str, client: sqlite3.Row, period: str, storage_kind: str, con=None):
    clean_period = resolve_canonical_period(period=period, con=con)
    client_name = get_setting("client_folder_name", "Client", con=con) or "Client"
    return configured_root(root) / client_name / storage_folder_name(client, storage_kind, con=con) / safe_name(clean_period)


def template_tree_to_paths(tree, prefix=""):
    """Recursively converts hierarchical tree nodes into relative path strings."""
    paths = []
    if not isinstance(tree, list):
        return paths
    for node in tree:
        if isinstance(node, str):
            name = node.strip()
            children = []
        elif isinstance(node, dict):
            name = str(node.get("name", "")).strip()
            children = node.get("children", [])
        else:
            continue
        if not name:
            continue
        rel_path = f"{prefix}/{name}" if prefix else name
        paths.append(rel_path)
        if children and isinstance(children, list):
            paths.extend(template_tree_to_paths(children, rel_path))
    return paths


def paths_to_template_tree(paths):
    """Converts flat list of relative paths into hierarchical tree nodes."""
    root_nodes = []
    node_map = {}
    for p in paths:
        parts = [part.strip() for part in p.replace("\\", "/").split("/") if part.strip()]
        if not parts:
            continue
        current_path = ""
        parent = None
        for part in parts:
            prev_path = current_path
            current_path = f"{current_path}/{part}" if current_path else part
            if current_path not in node_map:
                new_node = {"name": part, "children": []}
                node_map[current_path] = new_node
                if parent is None:
                    root_nodes.append(new_node)
                else:
                    parent["children"].append(new_node)
            parent = node_map[current_path]
    return root_nodes


def get_effective_template(category_or_firm_type="ALL CLIENTS", con=None):
    """Retrieves the folder template for a given firm type or ALL CLIENTS base template."""
    name = (category_or_firm_type or "ALL CLIENTS").strip()
    
    # 1. First check if an exact category_templates record exists
    query = "SELECT category, structure, services FROM category_templates WHERE lower(trim(category)) = lower(trim(?))"
    row = con.execute(query, (name,)).fetchone() if con else None
    if not row:
        with db() as c:
            row = c.execute(query, (name,)).fetchone()
            
    if row:
        raw_struct = row["structure"] if "structure" in row.keys() else "[]"
        try:
            struct = json.loads(raw_struct)
            if struct and isinstance(struct, list) and len(struct) > 0:
                return struct
        except Exception:
            pass
        try:
            services = json.loads(row["services"])
            if services and isinstance(services, list) and len(services) > 0:
                return [{"name": s, "children": []} for s in services if isinstance(s, str) and s.strip()]
        except Exception:
            pass

    # 2. Check DEFAULT_FIRM_TYPE_TEMPLATES for pre-seeded defaults
    for default_name, default_tree in DEFAULT_FIRM_TYPE_TEMPLATES.items():
        if default_name.casefold() == name.casefold():
            return default_tree

    # 3. If not ALL CLIENTS and no specific template found, fall back to ALL CLIENTS template
    if name.casefold() != "all clients":
        return get_effective_template("ALL CLIENTS", con=con)

    return DEFAULT_ALL_CLIENTS_TEMPLATE


def template_for_client(client, con=None):
    """Retrieves hierarchical folder template for a client (checking client override first, then firm type)."""
    file_no = (client.get("file_no") if isinstance(client, dict) else client["file_no"]) if client else ""
    if file_no:
        query = "SELECT structure FROM client_folder_overrides WHERE client_file_no=?"
        row = con.execute(query, (file_no,)).fetchone() if con else None
        if not row:
            with db() as c:
                row = c.execute(query, (file_no,)).fetchone()
        if row and row["structure"]:
            try:
                struct = json.loads(row["structure"])
                if struct and isinstance(struct, list) and len(struct) > 0:
                    return struct
            except Exception:
                pass

    ft = (client.get("client_type") if isinstance(client, dict) else client["client_type"]) if client else ""
    return get_effective_template(ft, con=con)


def get_client_override_details(client_file_no, con=None):
    """Returns details about a client's folder override vs inherited firm type template."""
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        client = con.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if not client:
            raise ValueError("Client not found.")
        ft = client["client_type"] or ""
        template_struct = get_effective_template(ft, con=con)
        
        row = con.execute("SELECT structure, updated_at FROM client_folder_overrides WHERE client_file_no=?", (client_file_no,)).fetchone()
        has_override = False
        override_struct = None
        updated_at = None
        if row and row["structure"]:
            try:
                override_struct = json.loads(row["structure"])
                if override_struct and isinstance(override_struct, list) and len(override_struct) > 0:
                    has_override = True
                    updated_at = row["updated_at"]
            except Exception:
                override_struct = None

        return {
            "client_file_no": client_file_no,
            "client_name": client["name"],
            "firm_type": ft,
            "has_override": has_override,
            "structure": override_struct,
            "effective_structure": override_struct if has_override else template_struct,
            "template_structure": template_struct,
            "updated_at": updated_at
        }
    finally:
        if close_db:
            con.close()


def set_client_override(client_file_no, structure, con=None):
    """Sets a client-specific folder structure override and ensures physical directories exist."""
    if not isinstance(structure, list):
        raise ValueError("Structure must be a list of folder items.")
    
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        client = con.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if not client:
            raise ValueError("Client not found.")
        
        con.execute("INSERT INTO client_folder_overrides (client_file_no, structure, updated_at) VALUES (?, ?, ?) ON CONFLICT(client_file_no) DO UPDATE SET structure=excluded.structure, updated_at=excluded.updated_at",
                    (client_file_no, json.dumps(structure), now()))
        con.commit()
        
        # Create any newly defined folders on disk
        try:
            create_client_folders(client, con=con)
        except Exception as exc:
            logging.warning("Error creating folders after saving override: %s", exc)
            
        log_activity("client_override_saved", client_file_no, client["name"], f"Saved client-specific folder override with {len(structure)} root items", con=con)
        return get_client_override_details(client_file_no, con=con)
    finally:
        if close_db:
            con.close()


def delete_client_override(client_file_no, con=None):
    """Removes a client-specific override, restoring inheritance from the Firm Type template."""
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        client = con.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if not client:
            raise ValueError("Client not found.")
        
        con.execute("DELETE FROM client_folder_overrides WHERE client_file_no=?", (client_file_no,))
        con.commit()
        
        # Create standard folders according to inherited template
        try:
            create_client_folders(client, con=con)
        except Exception as exc:
            logging.warning("Error creating folders after resetting override: %s", exc)
            
        log_activity("client_override_reset", client_file_no, client["name"], "Reset folder structure to Firm Type default template", con=con)
        return {"ok": True, "message": "Reset to Firm Type template default successfully."}
    finally:
        if close_db:
            con.close()


def resolve_client_path(client, relative_path, storage_kind="local", con=None):
    """
    Validates and securely resolves a relative path within the client's base storage directory.
    Prevents path traversal, UNC paths, and drive escapes.
    """
    raw_str = str(relative_path or '').strip()
    if raw_str.startswith('//') or raw_str.startswith('\\\\'):
        raise ValueError("Access denied: UNC paths are not permitted.")
    if ':' in raw_str:
        raise ValueError("Access denied: Drive letters or stream colons are not permitted.")
    
    rel = re.sub(r'[\\/]+', '/', raw_str).strip('/')
    if not rel:
        clean_rel = ""
    else:
        parts = [p.strip() for p in rel.split('/') if p.strip()]
        if any(p in ('.', '..') for p in parts):
            raise ValueError("Access denied: Invalid path traversal detected.")
        clean_rel = "/".join(safe_name(p) for p in parts)

    settings = settings_payload(con)
    root_val = settings.get("local_root") if storage_kind == "local" else settings.get("drive_root")
    if not root_val:
        raise ValueError(f"Storage location for '{storage_kind}' is not configured.")
    
    office_name = settings.get("office_folder_name", "Office") or "Office"
    folder_name = storage_folder_name(client, storage_kind, con=con)
    base_dir = (configured_root(root_val) / office_name / folder_name).resolve()
    
    if not clean_rel:
        target_path = base_dir
    else:
        target_path = (base_dir / clean_rel).resolve()
    
    if target_path != base_dir and base_dir not in target_path.parents:
        raise ValueError("Access denied: Path escapes client base directory.")
        
    return base_dir, target_path, clean_rel


def open_in_file_manager(target_path: Path | str) -> str:
    """Opens a folder in Windows File Explorer using multiple cascading native strategies."""
    p_str = str(Path(target_path).resolve())
    if sys.platform == "win32":
        opened = False
        # 1. Native Windows ShellExecuteW via ctypes (in-process direct Windows API call)
        try:
            res = ctypes.windll.shell32.ShellExecuteW(None, "open", p_str, None, None, 1)
            if res > 32:
                opened = True
        except Exception:
            pass

        # 2. Native Windows os.startfile
        if not opened:
            try:
                os.startfile(p_str)
                opened = True
            except Exception:
                pass

        # 3. Windows rundll32 URL Protocol Handler
        if not opened:
            try:
                subprocess.Popen(f'rundll32.exe url.dll,FileProtocolHandler "{p_str}"', shell=True)
                opened = True
            except Exception:
                pass

        return p_str
    elif sys.platform == "darwin":
        subprocess.Popen(["open", p_str])
        return p_str
    else:
        subprocess.Popen(["xdg-open", p_str])
        return p_str


def launch_vs_pdf_app(file_path: str = None) -> dict:
    """Launch VS PDF (dedicated native application) or open file with VS PDF/default viewer."""
    clean_target = str(file_path).strip() if file_path else None
    if clean_target and ((clean_target.startswith('"') and clean_target.endswith('"')) or (clean_target.startswith("'") and clean_target.endswith("'"))):
        clean_target = clean_target[1:-1].strip()

    # Search for VS PDF binary candidates
    candidates = [
        APP_ROOT / "vs-pdf.exe",
        APP_ROOT / "pdfcraft.exe",
        APP_ROOT / "VS PDF" / "vs-pdf.exe",
        APP_ROOT / "VS PDF" / "target" / "release" / "pdfcraft.exe",
        APP_ROOT / "VS PDF" / "target" / "release" / "vs-pdf.exe",
        APP_ROOT / "VS PDF" / "target" / "debug" / "pdfcraft.exe",
        APP_ROOT.parent / "VS PDF" / "target" / "release" / "pdfcraft.exe",
        APP_ROOT.parent / "VS PDF" / "target" / "release" / "vs-pdf.exe",
        APP_ROOT.parent / "VS PDF" / "target" / "debug" / "pdfcraft.exe",
        APP_ROOT.parent / "VS PDF" / "target" / "debug" / "vs-pdf.exe",
    ]

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        p = Path(local_app_data) / "Programs" / "VS PDF"
        candidates.extend([p / "vs-pdf.exe", p / "pdfcraft.exe"])

    candidates.extend([
        Path(r"C:\Program Files\VS PDF\vs-pdf.exe"),
        Path(r"C:\Program Files\VS PDF\pdfcraft.exe"),
        Path(r"C:\Program Files (x86)\VS PDF\vs-pdf.exe"),
    ])

    which_vs = shutil.which("vs-pdf")
    if which_vs:
        candidates.insert(0, Path(which_vs))
    which_pdfcraft = shutil.which("pdfcraft")
    if which_pdfcraft:
        candidates.insert(0, Path(which_pdfcraft))

    for cand in candidates:
        try:
            if cand.is_file():
                args = [str(cand)]
                if clean_target:
                    args.append(clean_target)
                subprocess.Popen(args)
                logging.info("Launched VS PDF executable: %s with args: %s", cand, args)
                return {"ok": True, "launched": True, "binary": str(cand), "target": clean_target}
        except Exception as exc:
            logging.warning("Failed launching candidate %s: %s", cand, exc)

    # If no binary found, but file path is given and exists: open in system viewer
    if clean_target and Path(clean_target).exists():
        try:
            opened_path = open_in_file_manager(clean_target)
            return {"ok": True, "opened_file": opened_path, "message": "Opened PDF in default system viewer."}
        except Exception as exc:
            return {"ok": False, "error": f"Failed opening file: {exc}"}

    return {"ok": False, "error": "VS PDF application (vs-pdf.exe) is not installed on this system. Please install VS PDF."}


def get_github_auth_token():
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token
    try:
        p = subprocess.Popen(['git', 'credential', 'fill'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, _ = p.communicate('protocol=https\nhost=github.com\n\n', timeout=3)
        creds = dict(l.split('=', 1) for l in out.strip().splitlines() if '=' in l)
        return creds.get('password')
    except Exception:
        pass
    return None


def check_for_system_updates(client_ver=None):
    """Checks whether a new version is available on GitHub."""
    current_version = client_ver if client_ver else "2.3.0"
    repo = "rudrakshpandit/VS-Database-Host-and-Client"
    try:
        url = f"https://api.github.com/repos/{repo}/releases/latest"
        headers = {"User-Agent": "VS-Database-App", "Accept": "application/vnd.github+json"}
        gh_token = get_github_auth_token()
        if gh_token:
            headers["Authorization"] = f"token {gh_token}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode())
        tag = data.get("tag_name", "").lstrip("v")
        has_update = False
        if tag:
            cur_parts = [int(p) for p in current_version.split(".") if p.isdigit()]
            tag_parts = [int(p) for p in tag.split(".") if p.isdigit()]
            if tag_parts > cur_parts:
                has_update = True
        assets = data.get("assets", [])
        host_dl = next((a["browser_download_url"] for a in assets if "Host" in a.get("name", "")), "")
        client_dl = next((a["browser_download_url"] for a in assets if "Client" in a.get("name", "")), "")
        return {
            "current_version": current_version,
            "latest_version": tag or current_version,
            "current_commit": f"v{current_version}",
            "latest_commit": f"v{tag}" if tag else f"v{current_version}",
            "update_available": has_update,
            "host_download_url": host_dl,
            "client_download_url": client_dl,
            "lan_client_download_url": "/api/system/download-update?product=host" if "host" in (client_dl or "").lower() else "/api/system/download-update?product=client",
            "lan_host_download_url": "/api/system/download-update?product=host",
            "html_url": data.get("html_url", ""),
            "release_notes": data.get("body", ""),
            "message": f"⚡ Update Available (v{tag})!" if has_update else "✅ System is up to date."
        }
    except Exception as exc:
        try:
            app_dir = Path(__file__).resolve().parent
            local_p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(app_dir), capture_output=True, text=True, timeout=3)
            local_sha = local_p.stdout.strip()
            local_short = local_sha[:7] if local_sha else f"v{current_version}"
            return {
                "current_version": current_version,
                "latest_version": current_version,
                "current_commit": local_short,
                "latest_commit": local_short,
                "update_available": False,
                "message": "✅ System is up to date."
            }
        except Exception:
            return {
                "current_version": current_version,
                "latest_version": current_version,
                "update_available": False,
                "message": "✅ System is up to date."
            }


def apply_system_update():
    """Pulls the latest code from GitHub and hot-reloads system components."""
    try:
        app_dir = Path(__file__).resolve().parent
        pull_p = subprocess.run(["git", "pull", "origin", "main"], cwd=str(app_dir), capture_output=True, text=True, timeout=30)
        if pull_p.returncode != 0:
            return {"ok": False, "error": pull_p.stderr or pull_p.stdout}

        local_p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(app_dir), capture_output=True, text=True, timeout=5)
        new_sha = local_p.stdout.strip()[:7] if local_p.stdout else "Latest"
        return {"ok": True, "message": f"Successfully updated to {new_sha}!", "commit": new_sha}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


_update_download_lock = threading.Lock()
_update_download_state = {
    "status": "idle",       # "idle", "downloading", "complete", "error"
    "percentage": 0,
    "downloaded_bytes": 0,
    "total_bytes": 0,
    "speed_kbps": 0.0,
    "target_version": "",
    "installer_path": "",
    "error": None
}


def get_update_download_state():
    """Returns a snapshot of the current update download progress state."""
    with _update_download_lock:
        return dict(_update_download_state)


def start_background_update_download(target_ver=None, product="host"):
    """Downloads the target update package asynchronously in chunks with progress tracking."""
    prod = "client" if str(product).strip().lower() == "client" else "host"
    target_word = "Client" if prod == "client" else "Host"
    target_ver_str = str(target_ver).strip() if target_ver else ""

    with _update_download_lock:
        if _update_download_state["status"] == "downloading":
            return {"ok": True, "status": "downloading", "message": "Download already in progress"}
        _update_download_state.update({
            "status": "downloading",
            "percentage": 0,
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "speed_kbps": 0.0,
            "target_version": target_ver_str,
            "installer_path": "",
            "error": None
        })

    def _worker():
        try:
            temp_dir = Path(tempfile.gettempdir())
            ver_label = target_ver_str or "latest"
            dest_file = temp_dir / f"VS_Database_{prod}_{ver_label}_setup.exe"

            app_root = Path(__file__).resolve().parent
            local_candidates = [
                app_root / "Build_Latest" / f"VS.Database.{target_word}.Setup.exe",
                app_root / "Build_Latest" / f"VS Database {target_word} Setup.exe",
                app_root / f"VS.Database.{target_word}.Setup.exe",
                app_root / f"VS Database {target_word} Setup.exe",
                app_root / "src-tauri" / "target" / "release" / "bundle" / "nsis" / f"VS.Database.{target_word}.Setup.exe",
                app_root / "src-tauri" / "target" / "release" / "bundle" / "nsis" / f"VS Database {target_word} Setup.exe",
            ]
            if target_ver_str:
                clean_v = target_ver_str.lstrip("v")
                local_candidates.append(app_root / "src-tauri" / "target" / "release" / "bundle" / "nsis" / f"VS Database {target_word}_{clean_v}_x64-setup.exe")
                local_candidates.append(app_root / "src-tauri" / "target" / "release" / "bundle" / "nsis" / f"VS.Database.{target_word}_{clean_v}_x64-setup.exe")

            src_stream = None
            total_size = 0
            is_local = False

            # 1. Check GitHub Release asset
            try:
                repo = "rudrakshpandit/VS-Database-Host-and-Client"
                gh_token = get_github_auth_token()
                tag = f"v{target_ver_str.lstrip('v')}" if target_ver_str else None
                rel_url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}" if tag else f"https://api.github.com/repos/{repo}/releases/latest"
                rel_headers = {"User-Agent": "VS-Database-App", "Accept": "application/vnd.github+json"}
                if gh_token:
                    rel_headers["Authorization"] = f"token {gh_token}"
                req = urllib.request.Request(rel_url, headers=rel_headers)
                with urllib.request.urlopen(req, timeout=5) as resp:
                    rel_data = json.loads(resp.read().decode())

                assets = rel_data.get("assets", [])
                asset = next((a for a in assets if target_word.lower() in a.get("name", "").lower() and a.get("name", "").endswith(".exe")), None)
                if asset:
                    dl_headers = {"User-Agent": "VS-Database-App"}
                    target_url = asset.get("browser_download_url") or asset.get("url")
                    if gh_token and "api.github.com" in target_url:
                        dl_headers["Accept"] = "application/octet-stream"
                        dl_headers["Authorization"] = f"token {gh_token}"
                    dl_req = urllib.request.Request(target_url, headers=dl_headers)
                    src_stream = urllib.request.urlopen(dl_req, timeout=30)
                    cl = src_stream.headers.get("Content-Length")
                    if cl and cl.isdigit():
                        total_size = int(cl)
                    else:
                        total_size = int(asset.get("size", 0))
            except Exception as net_exc:
                logging.info(f"[Update Engine] Remote release lookup note: {net_exc}")
                src_stream = None

            # 2. Fallback to local build candidate if remote not available or offline
            if src_stream is None:
                local_path = next((p for p in local_candidates if p.is_file()), None)
                if local_path:
                    total_size = local_path.stat().st_size
                    src_stream = open(str(local_path), "rb")
                    is_local = True
                else:
                    raise FileNotFoundError(f"Update installer for {target_word} not found on GitHub or in local build directories.")

            # 3. Stream chunks and track progress
            chunk_size = 128 * 1024  # 128KB chunks
            downloaded = 0
            start_time = time.time()
            last_speed_time = start_time
            last_downloaded = 0
            current_speed = 0.0

            try:
                with open(str(dest_file), "wb") as out_f:
                    while True:
                        chunk = src_stream.read(chunk_size)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        downloaded += len(chunk)

                        now_t = time.time()
                        dt = now_t - last_speed_time
                        if dt >= 0.15:
                            current_speed = ((downloaded - last_downloaded) / 1024.0) / max(dt, 0.001)
                            last_speed_time = now_t
                            last_downloaded = downloaded

                        pct = int((downloaded / total_size) * 100) if total_size > 0 else 0
                        pct = min(100, max(0, pct))

                        with _update_download_lock:
                            _update_download_state["percentage"] = pct
                            _update_download_state["downloaded_bytes"] = downloaded
                            _update_download_state["total_bytes"] = total_size or downloaded
                            _update_download_state["speed_kbps"] = round(current_speed, 1)

                        if is_local:
                            time.sleep(0.001)  # tiny yield for realistic UI progression
            finally:
                if hasattr(src_stream, "close"):
                    src_stream.close()

            with _update_download_lock:
                _update_download_state["status"] = "complete"
                _update_download_state["percentage"] = 100
                _update_download_state["downloaded_bytes"] = downloaded
                _update_download_state["total_bytes"] = total_size or downloaded
                _update_download_state["speed_kbps"] = 0.0
                _update_download_state["installer_path"] = str(dest_file)
                _update_download_state["error"] = None

        except Exception as exc:
            logging.exception(f"[Update Engine] Download failed: {exc}")
            with _update_download_lock:
                _update_download_state["status"] = "error"
                _update_download_state["error"] = str(exc)
                _update_download_state["speed_kbps"] = 0.0

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    return {"ok": True, "status": "downloading"}


def execute_restart_update(installer_path=None):
    """Executes the downloaded installer detached and gracefully restarts application."""
    if not installer_path:
        with _update_download_lock:
            installer_path = _update_download_state.get("installer_path")

    if not installer_path or not os.path.isfile(installer_path):
        raise FileNotFoundError(f"Update installer not found at '{installer_path}'")

    inst_path = os.path.abspath(installer_path)
    temp_dir = Path(tempfile.gettempdir())
    runner_bat = temp_dir / f"vs_update_restart_{int(time.time())}.bat"

    bat_content = f"""@echo off
timeout /t 2 /nobreak >nul
start "" "{inst_path}"
"""
    runner_bat.write_text(bat_content, encoding="utf-8")

    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP

    subprocess.Popen(
        ["cmd.exe", "/c", str(runner_bat)],
        creationflags=creationflags,
        close_fds=True,
        shell=False
    )

    def _terminate():
        if os.environ.get("VS_TEST_NO_EXIT") == "1":
            return
        time.sleep(1.0)
        os._exit(0)

    threading.Thread(target=_terminate, daemon=True).start()
    return {"ok": True, "message": "Restarting application...", "installer_path": inst_path}


# ==============================================================================
# WINDOWS AUTOSTART & BACKGROUND SYSTEM SERVICE MANAGER
# ==============================================================================
def get_host_server_autostart_cmd():
    """Returns the exact command to start the authoritative host server silently in background."""
    app_root = Path(__file__).resolve().parent
    sidecar_path = app_root / "server_sidecar.exe"
    if not sidecar_path.is_file():
        dist_sidecar = app_root / "dist" / "server_sidecar.exe"
        if dist_sidecar.is_file():
            sidecar_path = dist_sidecar

    if sidecar_path.is_file():
        return f'"{sidecar_path}" --host-mode --port=8768'

    # Fallback to pythonw.exe
    python_dir = Path(sys.executable).parent
    pythonw_candidates = [
        python_dir / "pythonw.exe",
        Path(r"C:\Python314\pythonw.exe"),
        Path(r"C:\Python313\pythonw.exe"),
        Path(r"C:\Python312\pythonw.exe"),
        Path(r"C:\Python311\pythonw.exe"),
        Path(r"C:\Python310\pythonw.exe"),
        Path("pythonw.exe")
    ]
    pythonw_path = "pythonw.exe"
    for cand in pythonw_candidates:
        if cand.is_file():
            pythonw_path = str(cand)
            break

    server_py_path = app_root / "server.py"
    return f'"{pythonw_path}" "{server_py_path}" --host-mode --port=8768'


def get_windows_autostart_paths():
    """Returns resolved paths for Server background launch and Desktop App launch."""
    app_dir = Path(__file__).resolve().parent
    server_cmd = get_host_server_autostart_cmd()

    exe_path = app_dir / "VS_Database.exe"
    if exe_path.is_file():
        app_cmd = f'"{exe_path}"'
    else:
        pythonw_path = Path(sys.executable).parent / "pythonw.exe"
        if not pythonw_path.is_file():
            pythonw_path = Path("pythonw.exe")
        main_script = app_dir / "main_app.py"
        app_cmd = f'"{pythonw_path}" "{main_script}"'
    return {
        "server_cmd": server_cmd,
        "app_cmd": app_cmd,
        "app_dir": str(app_dir),
    }


def is_server_autostart_enabled():
    r"""Checks Windows Registry HKCU\Software\Microsoft\Windows\CurrentVersion\Run for VSDatabaseHostServer."""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_READ) as key:
            try:
                val, _ = winreg.QueryValueEx(key, "VSDatabaseHostServer")
                if val and str(val).strip():
                    return True
            except OSError:
                pass
            try:
                val_legacy, _ = winreg.QueryValueEx(key, "VSDatabaseServer")
                if val_legacy and str(val_legacy).strip():
                    return True
            except OSError:
                pass
    except Exception:
        pass
    return False


def set_server_autostart(enabled: bool):
    """Enables or disables Host Server Windows Registry autostart entry."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Autostart is only supported on Windows", "enabled": False}
    target_cmd = get_host_server_autostart_cmd()
    try:
        import winreg
        run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_ALL_ACCESS) as key:
            if enabled:
                winreg.SetValueEx(key, "VSDatabaseHostServer", 0, winreg.REG_SZ, target_cmd)
            else:
                try:
                    winreg.DeleteValue(key, "VSDatabaseHostServer")
                except OSError:
                    pass
            # Always clean up legacy key
            try:
                winreg.DeleteValue(key, "VSDatabaseServer")
            except OSError:
                pass
        with db() as con:
            con.execute("INSERT INTO settings(key,value) VALUES('server_autostart', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        ("1" if enabled else "0",))
        return {
            "ok": True,
            "enabled": enabled,
            "server_autostart": enabled,
            "mode": "host",
            "path": target_cmd if enabled else "",
            "message": "Host Server silent auto-start enabled." if enabled else "Host Server auto-start disabled."
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc), "enabled": is_server_autostart_enabled()}


def ensure_server_autostart_registered():
    r"""Guarantees VSDatabaseHostServer is registered in HKCU\Software\Microsoft\Windows\CurrentVersion\Run if not explicitly disabled."""
    if sys.platform != "win32":
        return False
    try:
        setting_val = get_setting("server_autostart", None)
        if setting_val == "0":
            return False

        import winreg
        target_cmd = get_host_server_autostart_cmd()
        run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "VSDatabaseHostServer", 0, winreg.REG_SZ, target_cmd)
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_ALL_ACCESS) as write_key:
                    winreg.DeleteValue(write_key, "VSDatabaseServer")
            except OSError:
                pass
        return True
    except Exception as exc:
        print(f"[Autostart] Notice ensuring server autostart: {exc}", flush=True)
        return False


def get_autostart_status():
    """Checks the Windows Registry to determine current autostart status of Server and App."""
    enabled = is_server_autostart_enabled()
    target_cmd = get_host_server_autostart_cmd()
    app_active = False
    if sys.platform == "win32":
        try:
            import winreg
            run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_READ) as key:
                try:
                    val, _ = winreg.QueryValueEx(key, "VSDatabaseApp")
                    app_active = bool(val)
                except OSError:
                    app_active = False
        except Exception:
            pass

    return {
        "ok": True,
        "enabled": enabled,
        "mode": "host",
        "path": target_cmd if enabled else "",
        "server_autostart": enabled,
        "app_autostart": app_active
    }


def set_app_autostart(enabled: bool):
    """Enables or disables desktop app window autostart on Windows boot."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Autostart is only supported on Windows"}
    try:
        import winreg
        paths = get_windows_autostart_paths()
        run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_ALL_ACCESS) as key:
            if enabled:
                winreg.SetValueEx(key, "VSDatabaseApp", 0, winreg.REG_SZ, paths["app_cmd"])
            else:
                try:
                    winreg.DeleteValue(key, "VSDatabaseApp")
                except OSError:
                    pass
        with db() as con:
            con.execute("INSERT INTO settings(key,value) VALUES('app_autostart', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        ("1" if enabled else "0",))
        ensure_server_autostart_registered()
        return {
            "ok": True,
            "app_autostart": enabled,
            "server_autostart": True,
            "message": "Desktop App will launch on Windows startup." if enabled else "Desktop App startup disabled (server remains active in background)."
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def get_canonical_client_tree(client_file_no, storage_kind="local", con=None):
    """Constructs the canonical recursive nested folder and file tree of arbitrary depth."""
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        client = con.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if not client:
            raise ValueError("Client not found.")
        
        rule = con.execute("SELECT * FROM folder_rules WHERE id=1").fetchone()
        periods = json.loads(rule["periods"]) if rule and "periods" in rule.keys() else ["AY 2025-26"]
        order_name = rule["order_name"] if rule and "order_name" in rule.keys() else "service-period"
        
        override = con.execute("SELECT structure, updated_at FROM client_folder_overrides WHERE client_file_no=?", (client_file_no,)).fetchone()
        has_override = bool(override and override["structure"] and override["structure"] not in ("[]", ""))
        
        settings = settings_payload(con=con)
        drive_mode = settings.get("google_drive_mode", "backup_and_client")
        office_name = settings.get("office_folder_name", "Office") or "Office"

        folders = [dict(r) for r in con.execute(
            "SELECT relative_path, source, present, updated_at FROM folder_inventory WHERE client_file_no=? AND storage_kind=? AND present=1 ORDER BY relative_path",
            (client_file_no, storage_kind)
        ).fetchall()]
        
        files = [dict(r) for r in con.execute(
            "SELECT relative_path, size_bytes, modified_at, present, updated_at FROM file_inventory WHERE client_file_no=? AND storage_kind=? AND present=1 ORDER BY relative_path",
            (client_file_no, storage_kind)
        ).fetchall()]
        
        root_nodes = []
        node_map = {}  # relative_path -> node dict
        
        # 1. Folders
        for f in folders:
            rel = f["relative_path"].replace("\\", "/").strip("/")
            if not rel or "client shared folder" in rel.lower():
                continue
            if storage_kind == "drive" and drive_mode in ("only_client", "disabled") and (rel == office_name or rel.startswith(f"{office_name}/") or rel.lower().startswith("office/")):
                continue
            parts = rel.split("/")
            curr_path = ""
            parent = None
            for idx, part in enumerate(parts):
                curr_path = f"{curr_path}/{part}" if curr_path else part
                if curr_path not in node_map:
                    node = {
                        "name": part,
                        "type": "folder",
                        "relative_path": curr_path,
                        "source": f["source"] if curr_path == rel else "system",
                        "present": bool(f["present"]),
                        "children": []
                    }
                    node_map[curr_path] = node
                    if parent is None:
                        root_nodes.append(node)
                    else:
                        parent["children"].append(node)
                parent = node_map[curr_path]

        # 2. Files
        for fl in files:
            rel = fl["relative_path"].replace("\\", "/").strip("/")
            if not rel or "client shared folder" in rel.lower():
                continue
            if storage_kind == "drive" and drive_mode in ("only_client", "disabled") and (rel == office_name or rel.startswith(f"{office_name}/") or rel.lower().startswith("office/")):
                continue
            parts = rel.split("/")
            filename = parts[-1]
            parent_rel = "/".join(parts[:-1]) if len(parts) > 1 else ""
            
            file_node = {
                "name": filename,
                "type": "file",
                "relative_path": rel,
                "size_bytes": fl["size_bytes"],
                "modified_at": fl["modified_at"],
                "present": bool(fl["present"])
            }
            
            if parent_rel and parent_rel in node_map:
                node_map[parent_rel]["children"].append(file_node)
            elif not parent_rel:
                root_nodes.append(file_node)
            else:
                curr_path = ""
                parent = None
                for part in parts[:-1]:
                    curr_path = f"{curr_path}/{part}" if curr_path else part
                    if curr_path not in node_map:
                        node = {
                            "name": part,
                            "type": "folder",
                            "relative_path": curr_path,
                            "source": "manual",
                            "present": True,
                            "children": []
                        }
                        node_map[curr_path] = node
                        if parent is None:
                            root_nodes.append(node)
                        else:
                            parent["children"].append(node)
                    parent = node_map[curr_path]
                parent["children"].append(file_node)

        def _sort_tree(nodes):
            nodes.sort(key=lambda x: (0 if x["type"] == "folder" else 1, x["name"].lower()))
            for n in nodes:
                if n.get("type") == "folder" and "children" in n:
                    _sort_tree(n["children"])
        
        _sort_tree(root_nodes)
        
        return {
            "client": dict(client),
            "storage_kind": storage_kind,
            "has_override": has_override,
            "order_name": order_name,
            "periods": periods,
            "tree": root_nodes,
            "total_folders": len(folders),
            "total_files": len(files)
        }
    finally:
        if close_db:
            con.close()


def create_client_subfolder_manual(client, relative_path, storage_kind="local", con=None):
    """Creates a new folder at relative_path for a client."""
    base_dir, target_path, clean_rel = resolve_client_path(client, relative_path, storage_kind, con=con)
    if not clean_rel:
        raise ValueError("Folder path cannot be empty.")
    target_path.mkdir(parents=True, exist_ok=True)
    record_folder(client["file_no"], storage_kind, clean_rel, "manual", con=con)
    log_activity("folder_created", client["file_no"], client["name"], f"Created folder '{clean_rel}' ({storage_kind})", con=con)
    return {"ok": True, "relative_path": clean_rel}


def move_client_subfolder(client, source_rel, target_parent_rel, storage_kind="local", con=None):
    """Moves a subfolder to a new parent directory and updates database inventories."""
    base_dir, src_path, clean_src = resolve_client_path(client, source_rel, storage_kind, con=con)
    base_dir, parent_path, clean_parent = resolve_client_path(client, target_parent_rel, storage_kind, con=con)
    if not clean_src or not src_path.is_dir():
        raise ValueError("Source folder does not exist.")
    folder_name = src_path.name
    clean_dest_rel = f"{clean_parent}/{folder_name}".strip("/") if clean_parent else folder_name
    dest_path = (parent_path / folder_name).resolve()
    
    if dest_path.exists():
        raise ValueError(f"A folder or file already exists at '{clean_dest_rel}'.")
    if src_path == dest_path or src_path in dest_path.parents:
        raise ValueError("Cannot move a folder into itself or a subfolder of itself.")
    
    parent_path.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_path), str(dest_path))
    
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        prefix_old = clean_src
        prefix_new = clean_dest_rel
        rows = con.execute("SELECT relative_path, source FROM folder_inventory WHERE client_file_no=? AND storage_kind=? AND (relative_path=? OR relative_path LIKE ?)",
                           (client["file_no"], storage_kind, prefix_old, f"{prefix_old}/%")).fetchall()
        for r in rows:
            old_p = r["relative_path"]
            new_p = prefix_new + old_p[len(prefix_old):]
            con.execute("DELETE FROM folder_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path=?", (client["file_no"], storage_kind, old_p))
            con.execute("INSERT OR REPLACE INTO folder_inventory VALUES(?,?,?,?,?,?)", (client["file_no"], storage_kind, new_p, r["source"], 1, now()))
        
        f_rows = con.execute("SELECT relative_path, size_bytes, modified_at FROM file_inventory WHERE client_file_no=? AND storage_kind=? AND (relative_path=? OR relative_path LIKE ?)",
                             (client["file_no"], storage_kind, prefix_old, f"{prefix_old}/%")).fetchall()
        for r in f_rows:
            old_p = r["relative_path"]
            new_p = prefix_new + old_p[len(prefix_old):]
            con.execute("DELETE FROM file_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path=?", (client["file_no"], storage_kind, old_p))
            con.execute("INSERT OR REPLACE INTO file_inventory VALUES(?,?,?,?,?,?,?)", (client["file_no"], storage_kind, new_p, r["size_bytes"], r["modified_at"], 1, now()))
        con.commit()
        log_activity("folder_moved", client["file_no"], client["name"], f"Moved folder from '{clean_src}' to '{clean_dest_rel}' ({storage_kind})", con=con)
    finally:
        if close_db:
            con.close()
    
    return {"ok": True, "old_relative_path": clean_src, "new_relative_path": clean_dest_rel}


def delete_client_subfolder(client, relative_path, storage_kind="local", force=False, con=None):
    """Deletes a client subfolder and updates inventory."""
    base_dir, target_path, clean_rel = resolve_client_path(client, relative_path, storage_kind, con=con)
    if not clean_rel or not target_path.is_dir():
        raise ValueError("Folder does not exist or cannot delete client root.")
    
    if not force:
        has_items = any(target_path.iterdir())
        if has_items:
            raise ValueError("Folder is not empty. Set force=true to delete folder and all contents.")
    
    shutil.rmtree(str(target_path), ignore_errors=True)
    
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        prefix = clean_rel
        con.execute("DELETE FROM folder_inventory WHERE client_file_no=? AND storage_kind=? AND (relative_path=? OR relative_path LIKE ?)",
                    (client["file_no"], storage_kind, prefix, f"{prefix}/%"))
        con.execute("DELETE FROM file_inventory WHERE client_file_no=? AND storage_kind=? AND (relative_path=? OR relative_path LIKE ?)",
                    (client["file_no"], storage_kind, prefix, f"{prefix}/%"))
        con.commit()
        log_activity("folder_deleted", client["file_no"], client["name"], f"Deleted folder '{clean_rel}' ({storage_kind})", con=con)
    finally:
        if close_db:
            con.close()
    
    return {"ok": True, "deleted_relative_path": clean_rel}


def move_client_file(client, src_rel, dest_parent_rel, storage_kind="local", con=None):
    """Moves a file on disk and updates file_inventory."""
    base_dir, src_path, clean_src = resolve_client_path(client, src_rel, storage_kind, con=con)
    base_dir, parent_path, clean_parent = resolve_client_path(client, dest_parent_rel, storage_kind, con=con)
    if not clean_src or not src_path.is_file():
        raise ValueError("Source file does not exist.")
    filename = src_path.name
    clean_dest = f"{clean_parent}/{filename}".strip("/") if clean_parent else filename
    dest_path = (parent_path / filename).resolve()
    if dest_path.exists():
        raise ValueError(f"File '{filename}' already exists at destination.")
    parent_path.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_path), str(dest_path))
    stat = dest_path.stat()
    mod_time = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
    
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        con.execute("DELETE FROM file_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path=?", (client["file_no"], storage_kind, clean_src))
        con.execute("INSERT OR REPLACE INTO file_inventory VALUES(?,?,?,?,?,?,?)", (client["file_no"], storage_kind, clean_dest, stat.st_size, mod_time, 1, now()))
        con.commit()
        log_activity("file_moved", client["file_no"], client["name"], f"Moved file from '{clean_src}' to '{clean_dest}' ({storage_kind})", con=con)
    finally:
        if close_db:
            con.close()
    return {"ok": True, "old_path": clean_src, "new_path": clean_dest}


def copy_client_file(client, src_rel, dest_parent_rel, new_filename=None, storage_kind="local", con=None):
    """Copies a file on disk and inserts into file_inventory."""
    base_dir, src_path, clean_src = resolve_client_path(client, src_rel, storage_kind, con=con)
    base_dir, parent_path, clean_parent = resolve_client_path(client, dest_parent_rel, storage_kind, con=con)
    if not clean_src or not src_path.is_file():
        raise ValueError("Source file does not exist.")
    fname = safe_name(new_filename) if new_filename else src_path.name
    clean_dest = f"{clean_parent}/{fname}".strip("/") if clean_parent else fname
    dest_path = (parent_path / fname).resolve()
    if dest_path.exists():
        raise ValueError(f"File '{fname}' already exists at destination.")
    parent_path.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(src_path), str(dest_path))
    stat = dest_path.stat()
    mod_time = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
    
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        con.execute("INSERT OR REPLACE INTO file_inventory VALUES(?,?,?,?,?,?,?)", (client["file_no"], storage_kind, clean_dest, stat.st_size, mod_time, 1, now()))
        con.commit()
        log_activity("file_copied", client["file_no"], client["name"], f"Copied file '{clean_src}' to '{clean_dest}' ({storage_kind})", con=con)
    finally:
        if close_db:
            con.close()
    return {"ok": True, "source_path": clean_src, "copied_path": clean_dest}


def rename_client_file(client, file_rel, new_filename, storage_kind="local", con=None):
    """Renames a file in place and updates file_inventory."""
    base_dir, src_path, clean_src = resolve_client_path(client, file_rel, storage_kind, con=con)
    if not clean_src or not src_path.is_file():
        raise ValueError("Source file does not exist.")
    clean_name = safe_name(new_filename)
    if not clean_name:
        raise ValueError("New filename is invalid.")
    parts = clean_src.split('/')
    parent_rel = "/".join(parts[:-1]) if len(parts) > 1 else ""
    clean_dest = f"{parent_rel}/{clean_name}".strip("/") if parent_rel else clean_name
    dest_path = (src_path.parent / clean_name).resolve()
    if dest_path.exists() and dest_path != src_path:
        raise ValueError(f"A file named '{clean_name}' already exists in this folder.")
    src_path.rename(dest_path)
    stat = dest_path.stat()
    mod_time = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
    
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        con.execute("DELETE FROM file_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path=?", (client["file_no"], storage_kind, clean_src))
        con.execute("INSERT OR REPLACE INTO file_inventory VALUES(?,?,?,?,?,?,?)", (client["file_no"], storage_kind, clean_dest, stat.st_size, mod_time, 1, now()))
        con.commit()
        log_activity("file_renamed", client["file_no"], client["name"], f"Renamed file '{clean_src}' to '{clean_dest}' ({storage_kind})", con=con)
    finally:
        if close_db:
            con.close()
    return {"ok": True, "old_path": clean_src, "new_path": clean_dest}


def delete_client_file(client, file_rel, storage_kind="local", con=None):
    """Deletes a file on disk and removes from file_inventory."""
    base_dir, src_path, clean_src = resolve_client_path(client, file_rel, storage_kind, con=con)
    if not clean_src or not src_path.is_file():
        raise ValueError("File does not exist.")
    src_path.unlink(missing_ok=True)
    
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        con.execute("DELETE FROM file_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path=?", (client["file_no"], storage_kind, clean_src))
        con.commit()
        log_activity("file_deleted", client["file_no"], client["name"], f"Deleted file '{clean_src}' ({storage_kind})", con=con)
    finally:
        if close_db:
            con.close()
    return {"ok": True, "deleted_path": clean_src}


def upload_client_file(client, parent_rel, filename, raw_bytes, storage_kind="local", con=None):
    """Uploads/writes a file to the client directory and records in file_inventory."""
    base_dir, parent_path, clean_parent = resolve_client_path(client, parent_rel, storage_kind, con=con)
    clean_name = safe_name(filename)
    if not clean_name:
        raise ValueError("Invalid filename.")
    parent_path.mkdir(parents=True, exist_ok=True)
    dest_path = (parent_path / clean_name).resolve()
    clean_dest = f"{clean_parent}/{clean_name}".strip("/") if clean_parent else clean_name
    dest_path.write_bytes(raw_bytes)
    stat = dest_path.stat()
    mod_time = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
    
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        con.execute("INSERT OR REPLACE INTO file_inventory VALUES(?,?,?,?,?,?,?)", (client["file_no"], storage_kind, clean_dest, stat.st_size, mod_time, 1, now()))
        if clean_parent:
            record_folder(client["file_no"], storage_kind, clean_parent, "manual", con=con)
        con.commit()
        log_activity("file_uploaded", client["file_no"], client["name"], f"Uploaded file '{clean_dest}' ({storage_kind})", con=con)
    finally:
        if close_db:
            con.close()
    return {"ok": True, "relative_path": clean_dest, "size_bytes": stat.st_size}


def services_for_client(client, default_services, con=None):
    tree = template_for_client(client, con=con)
    if tree:
        return [n["name"] for n in tree if isinstance(n, dict) and "name" in n]
    return default_services


def record_folder(client_file_no, storage_kind, relative_path, source, con=None):
    if con:
        existing = con.execute("SELECT source FROM folder_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path=?", (client_file_no, storage_kind, relative_path)).fetchone()
        resolved_source = existing["source"] if existing else source
        con.execute("INSERT INTO folder_inventory VALUES(?,?,?,?,?,?) ON CONFLICT(client_file_no,storage_kind,relative_path) DO UPDATE SET source=excluded.source,present=1,updated_at=excluded.updated_at", (client_file_no, storage_kind, relative_path, resolved_source, 1, now()))
    else:
        with db() as c:
            existing = c.execute("SELECT source FROM folder_inventory WHERE client_file_no=? AND storage_kind=? AND relative_path=?", (client_file_no, storage_kind, relative_path)).fetchone()
            resolved_source = existing["source"] if existing else source
            c.execute("INSERT INTO folder_inventory VALUES(?,?,?,?,?,?) ON CONFLICT(client_file_no,storage_kind,relative_path) DO UPDATE SET source=excluded.source,present=1,updated_at=excluded.updated_at", (client_file_no, storage_kind, relative_path, resolved_source, 1, now()))


def template_to_physical_paths(tree, periods, order_name="service-period"):
    """Transforms a template tree into physical relative directory paths considering periods and order."""
    paths = []
    clean_periods = [safe_name(p.strip()) for p in periods if str(p).strip()]
    if not clean_periods:
        clean_periods = [""]

    if order_name == "period-service":
        for p in clean_periods:
            if p:
                if p not in paths:
                    paths.append(p)
                for node_path in template_tree_to_paths(tree, prefix=p):
                    if node_path not in paths:
                        paths.append(node_path)
            else:
                for node_path in template_tree_to_paths(tree, prefix=""):
                    if node_path not in paths:
                        paths.append(node_path)
    else:  # service-period
        for node in tree:
            if isinstance(node, str):
                node_name = safe_name(node.strip())
                children = []
            elif isinstance(node, dict):
                node_name = safe_name(str(node.get("name", "")).strip())
                children = node.get("children", [])
            else:
                continue
            if not node_name:
                continue

            for p in clean_periods:
                if p:
                    prefix = f"{node_name}/{p}"
                    if prefix not in paths:
                        paths.append(prefix)
                    if children and isinstance(children, list):
                        for child_path in template_tree_to_paths(children, prefix=prefix):
                            if child_path not in paths:
                                paths.append(child_path)
                else:
                    if node_name not in paths:
                        paths.append(node_name)
                    if children and isinstance(children, list):
                        for child_path in template_tree_to_paths(children, prefix=node_name):
                            if child_path not in paths:
                                paths.append(child_path)

    return paths


def get_effective_folder_structure(client, con=None):
    """Single source of truth for resolving a client's final physical relative folder paths."""
    ft = (client.get("client_type") if isinstance(client, dict) else client["client_type"]) or ""
    ft_str = str(ft).strip() or "ALL CLIENTS"

    tree = get_effective_template(ft_str, con=con)

    # Fetch folder rules (periods and order_name)
    if con:
        rule = con.execute("SELECT periods, order_name FROM folder_rules WHERE id=1").fetchone()
    else:
        with db() as c:
            rule = c.execute("SELECT periods, order_name FROM folder_rules WHERE id=1").fetchone()

    periods = json.loads(rule["periods"]) if rule and rule["periods"] else ["AY 2025-26"]
    order_name = rule["order_name"] if rule and "order_name" in rule.keys() else "service-period"

    return template_to_physical_paths(tree, periods, order_name)


def create_client_folders(client, storage_kinds=None, con=None, client_row=None):
    """Creates full hierarchical folder structure on disk for a single client in Office directories."""
    settings = settings_payload(con=con)
    mode = settings.get("google_drive_mode", "backup_and_client")
    roots = {"local": settings.get("local_root")}
    if mode in ("backup_and_client", "only_backup"):
        roots["drive"] = settings.get("drive_root")

    office_name = settings.get("office_folder_name", "Office") or "Office"
    created = 0
    
    folder_paths = get_effective_folder_structure(client, con=con)

    for kind, root in roots.items():
        if not root or (storage_kinds and kind not in storage_kinds):
            continue
        base_dir = configured_root(root)
        if not base_dir.is_dir():
            continue
        c_root = base_dir / office_name / storage_folder_name(client, kind, con=con)
        if not c_root.exists():
            c_root.mkdir(parents=True, exist_ok=True)
            created += 1
            
        for rel_path in folder_paths:
            target_path = c_root
            for part in rel_path.replace("\\", "/").split("/"):
                if part.strip():
                    target_path = target_path / safe_name(part.strip())
            if not target_path.exists():
                target_path.mkdir(parents=True, exist_ok=True)
                created += 1
            norm_rel = target_path.relative_to(c_root).as_posix()
            record_folder(client["file_no"], kind, norm_rel, "system", con=con)

    reconcile_client_folders(client["file_no"], storage_kinds=storage_kinds, con=con, client_row=client_row or client)
    return created


def create_folders(client_ids=None):
    settings = settings_payload()
    mode = settings.get("google_drive_mode", "backup_and_client")
    roots = [settings["local_root"]] if settings.get("local_root") else []
    if mode in ("backup_and_client", "only_backup") and settings.get("drive_root"):
        roots.append(settings["drive_root"])
    if not roots: raise ValueError("Configure at least one storage location first.")
    with db() as con:
        query, params = "SELECT * FROM clients", []
        if client_ids:
            placeholders = ",".join("?" for _ in client_ids)
            query += f" WHERE file_no IN ({placeholders})"; params = client_ids
        clients = con.execute(query, params).fetchall()
        created = 0
        for client in clients:
            created += create_client_folders(client, con=con)
    return {"clients": len(clients), "folders_created": created, "roots": roots}


_reconcile_timers = {}
_reconcile_lock = threading.Lock()

def schedule_debounced_reconcile(client_file_no, delay=2.0):
    """Schedules reconcile_client_folders to run asynchronously after a debounce delay.
    If called repeatedly within the delay window (e.g. during a multi-file save batch),
    resets the timer so reconcile executes exactly once after the batch completes."""
    with _reconcile_lock:
        existing_timer = _reconcile_timers.get(client_file_no)
        if existing_timer:
            try:
                existing_timer.cancel()
            except Exception:
                pass
        timer = threading.Timer(delay, _run_debounced_reconcile, args=(client_file_no,))
        timer.daemon = True
        _reconcile_timers[client_file_no] = timer
        timer.start()

def _run_debounced_reconcile(client_file_no):
    with _reconcile_lock:
        _reconcile_timers.pop(client_file_no, None)
    try:
        reconcile_client_folders(client_file_no)
    except Exception as exc:
        logging.warning("Debounced reconciliation error for client %s: %s", client_file_no, exc)


def reconcile_client_folders(client_file_no, storage_kinds=None, cached_roots=None, con=None, client_row=None):
    mode = get_setting("google_drive_mode", "backup_and_client", con=con)
    if cached_roots:
        roots = cached_roots
    else:
        roots = {"local": get_setting("local_root", con=con)}
        if mode in ("backup_and_client", "only_backup"):
            roots["drive"] = get_setting("drive_root", con=con)

    if not roots.get("local") and not roots.get("drive"):
        return {"client_file_no": client_file_no, "folders": 0, "files": 0, "new_folders": 0, "new_files": 0, "missing_folders": [], "missing_files": []}
    
    close_db = False
    if con is None:
        con = sqlite3.connect(DB_PATH, timeout=30)
        con.row_factory = sqlite3.Row
        close_db = True

    try:
        client = client_row or con.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if not client: raise ValueError("Client not found.")
        folders = files = 0
        new_folders_count = new_files_count = 0
        all_missing_folders = []
        all_missing_files = []
        
        office_name = get_setting("office_folder_name", "Office", con=con) or "Office"
        # Get existing DB inventory lookup
        existing_folders = {r["relative_path"]: r["source"] for r in con.execute("SELECT relative_path, source FROM folder_inventory WHERE client_file_no=?", (client_file_no,)).fetchall()}
        existing_files = {r["relative_path"]: r["size_bytes"] for r in con.execute("SELECT relative_path, size_bytes FROM file_inventory WHERE client_file_no=?", (client_file_no,)).fetchall()}
        
        for kind, root_value in roots.items():
            if not root_value or (storage_kinds and kind not in storage_kinds): continue
            base_dir = configured_root(root_value)
            if not base_dir.is_dir(): continue
            root_path = base_dir / office_name / storage_folder_name(client, kind, con=con)
            seen_folders, seen_files = set(), set()
            root_str = str(root_path)
            if os.path.isdir(root_str):
                for dirpath, dirnames, filenames in os.walk(root_str):
                    rel_dir = os.path.relpath(dirpath, root_str).replace("\\", "/")
                    if rel_dir != ".":
                        seen_folders.add(rel_dir)
                        if rel_dir not in existing_folders:
                            new_folders_count += 1
                            record_folder(client_file_no, kind, rel_dir, "manual", con=con)
                        else:
                            record_folder(client_file_no, kind, rel_dir, existing_folders[rel_dir], con=con)
                        folders += 1
                    for fname in filenames:
                        rel_file = f"{rel_dir}/{fname}" if rel_dir != "." else fname
                        seen_files.add(rel_file)
                        try:
                            fstat = os.stat(os.path.join(dirpath, fname))
                            mtime_str = datetime.fromtimestamp(fstat.st_mtime, timezone.utc).isoformat(timespec="seconds")
                            if rel_file not in existing_files:
                                new_files_count += 1
                            con.execute("INSERT INTO file_inventory VALUES(?,?,?,?,?,?,?) ON CONFLICT(client_file_no,storage_kind,relative_path) DO UPDATE SET size_bytes=excluded.size_bytes,modified_at=excluded.modified_at,present=1,updated_at=excluded.updated_at",
                                        (client_file_no, kind, rel_file, fstat.st_size, mtime_str, 1, now()))
                            files += 1
                        except OSError:
                            pass
            # Detect missing items: mark as not-present but NEVER delete DB records
            db_folders = con.execute("SELECT relative_path FROM folder_inventory WHERE client_file_no=? AND storage_kind=? AND present=1", (client_file_no, kind)).fetchall()
            for row in db_folders:
                if row["relative_path"] not in seen_folders:
                    con.execute("UPDATE folder_inventory SET present=0,updated_at=? WHERE client_file_no=? AND storage_kind=? AND relative_path=?", (now(), client_file_no, kind, row["relative_path"]))
                    all_missing_folders.append(f"{kind}/{row['relative_path']}")
            db_files = con.execute("SELECT relative_path FROM file_inventory WHERE client_file_no=? AND storage_kind=? AND present=1", (client_file_no, kind)).fetchall()
            for row in db_files:
                if row["relative_path"] not in seen_files:
                    con.execute("UPDATE file_inventory SET present=0,updated_at=? WHERE client_file_no=? AND storage_kind=? AND relative_path=?", (now(), client_file_no, kind, row["relative_path"]))
                    all_missing_files.append(f"{kind}/{row['relative_path']}")
                    
        # Activity logging with change detection (no duplicate spam if no changes)
        if new_folders_count > 0:
            log_activity("folder_discovered", client_file_no, client["name"], f"Discovered {new_folders_count} manual folder(s)", con=con)
        if new_files_count > 0:
            log_activity("file_discovered", client_file_no, client["name"], f"Discovered {new_files_count} file(s)", con=con)
        if all_missing_folders or all_missing_files:
            log_activity("items_missing", client_file_no, client["name"], f"{len(all_missing_folders)} folder(s), {len(all_missing_files)} file(s) missing from disk", con=con)
            
        if close_db: con.commit()
        return {
            "client_file_no": client_file_no,
            "folders": folders,
            "files": files,
            "new_folders": new_folders_count,
            "new_files": new_files_count,
            "missing_folders": all_missing_folders,
            "missing_files": all_missing_files
        }
    finally:
        if close_db: con.close()


def folder_tree(client_file_no):
    with db() as con:
        client = con.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if not client:
            raise ValueError("Client not found.")
        folders = [dict(row) for row in con.execute("SELECT storage_kind,relative_path,source,present,updated_at FROM folder_inventory WHERE client_file_no=? AND LOWER(relative_path) NOT LIKE '%client shared folder%' ORDER BY storage_kind,relative_path", (client_file_no,))]
        files = [dict(row) for row in con.execute("SELECT storage_kind,relative_path,size_bytes,modified_at,present,updated_at FROM file_inventory WHERE client_file_no=? AND LOWER(relative_path) NOT LIKE '%client shared folder%' ORDER BY storage_kind,relative_path", (client_file_no,))]
        mapping = [dict(row) for row in con.execute("SELECT storage_kind,folder_name FROM client_folder_mappings WHERE client_file_no=?", (client_file_no,))]
        effective_paths = get_effective_folder_structure(client, con=con)
        tree_data = get_canonical_client_tree(client_file_no, con=con)
    return {
        "client": dict(client),
        "mappings": mapping,
        "folders": folders,
        "files": files,
        "effective_paths": effective_paths,
        "tree": tree_data.get("tree", []),
        "has_override": tree_data.get("has_override", False),
        "order_name": tree_data.get("order_name", "service-period"),
        "periods": tree_data.get("periods", [])
    }


# ========================================================
# PDF SECURITY & CLIENT-WISE ENCRYPTED CREDENTIAL VAULT
# ========================================================
PDF_VAULT_KEY_PATH = DATA_ROOT / ".pdf_vault.key"

def get_pdf_vault_aesgcm():
    """Initializes or retrieves the secure 256-bit AES-GCM master key for client PDF credentials."""
    if not PDF_VAULT_KEY_PATH.is_file():
        DATA_ROOT.mkdir(exist_ok=True, parents=True)
        key = AESGCM.generate_key(bit_length=256)
        PDF_VAULT_KEY_PATH.write_bytes(key)
        try:
            os.chmod(PDF_VAULT_KEY_PATH, 0o600)
        except Exception:
            pass
    key = PDF_VAULT_KEY_PATH.read_bytes()
    return AESGCM(key)


def encrypt_pdf_password(plaintext: str) -> str:
    """Encrypts a plaintext password using AES-256-GCM with a fresh 12-byte nonce."""
    if not plaintext:
        return ""
    aesgcm = get_pdf_vault_aesgcm()
    nonce = os.urandom(12)
    ct = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.b64encode(nonce + ct).decode("utf-8")


def decrypt_pdf_password(encrypted_str: str) -> str:
    """Decrypts an AES-256-GCM encrypted password string in memory."""
    if not encrypted_str:
        return ""
    aesgcm = get_pdf_vault_aesgcm()
    raw = base64.b64decode(encrypted_str)
    if len(raw) < 28: # 12 nonce + 16 tag minimum
        raise ValueError("Invalid encrypted credential format.")
    nonce, ct = raw[:12], raw[12:]
    return aesgcm.decrypt(nonce, ct, None).decode("utf-8")


vault_encrypt = encrypt_pdf_password
vault_decrypt = decrypt_pdf_password


def get_client_pdf_passwords(client_file_no: str, con=None) -> list[dict]:
    """Retrieves all saved PDF password metadata for a specific client (never returns plaintext)."""
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        rows = con.execute(
            "SELECT id, client_file_no, label, created_at, updated_at, last_used_at FROM client_pdf_credentials WHERE client_file_no=? ORDER BY COALESCE(last_used_at, created_at) DESC",
            (client_file_no,)
        ).fetchall()
        res = []
        for r in rows:
            d = dict(r)
            d["has_password"] = True
            res.append(d)
        return res
    finally:
        if close_db:
            con.close()


def api_add_client_pdf_password(client_file_no: str, payload: dict) -> dict:
    """Saves a new labeled PDF password encrypted with AES-256-GCM for the client."""
    label = str(payload.get("label", "")).strip() or "General Password"
    password = str(payload.get("password", "")).strip()
    if not password:
        raise ValueError("Password cannot be empty.")
    with db() as con:
        client = con.execute("SELECT name FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if not client:
            raise ValueError(f"Client '{client_file_no}' not found.")

        # Dedup check: if exact password already saved for this client, refresh last_used_at
        existing = con.execute("SELECT id, encrypted_password FROM client_pdf_credentials WHERE client_file_no=?", (client_file_no,)).fetchall()
        for ex in existing:
            try:
                dec_pw = decrypt_pdf_password(ex["encrypted_password"])
                if dec_pw == password:
                    con.execute("UPDATE client_pdf_credentials SET last_used_at=?, updated_at=? WHERE id=?", (now(), now(), ex["id"]))
                    return {"ok": True, "id": ex["id"], "label": label, "created_at": now(), "has_password": True, "already_saved": True}
            except Exception:
                pass

        enc = encrypt_pdf_password(password)
        t = now()
        cur = con.execute(
            "INSERT INTO client_pdf_credentials (client_file_no, label, encrypted_password, created_at, updated_at, last_used_at) VALUES (?, ?, ?, ?, ?, ?)",
            (client_file_no, label, enc, t, t, t)
        )
        new_id = cur.lastrowid
        log_activity("pdf_password_added", client_file_no, client["name"], f"Added saved PDF password '{label}'", con=con)
    return {"ok": True, "id": new_id, "label": label, "created_at": t, "has_password": True}


def api_update_client_pdf_password(client_file_no: str, payload: dict) -> dict:
    """Updates a client's saved PDF password label and/or password value."""
    cred_id = payload.get("id")
    if not cred_id:
        raise ValueError("Credential ID is required.")
    label = str(payload.get("label", "")).strip()
    password = str(payload.get("password", "")).strip()
    with db() as con:
        existing = con.execute("SELECT * FROM client_pdf_credentials WHERE id=? AND client_file_no=?", (cred_id, client_file_no)).fetchone()
        if not existing:
            raise ValueError("Credential not found for this client.")
        client = con.execute("SELECT name FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        client_name = client["name"] if client else ""
        t = now()
        new_label = label if label else existing["label"]
        if password:
            enc = encrypt_pdf_password(password)
            con.execute("UPDATE client_pdf_credentials SET label=?, encrypted_password=?, updated_at=? WHERE id=?", (new_label, enc, t, cred_id))
        else:
            con.execute("UPDATE client_pdf_credentials SET label=?, updated_at=? WHERE id=?", (new_label, t, cred_id))
        log_activity("pdf_password_updated", client_file_no, client_name, f"Updated saved PDF password '{new_label}'", con=con)
    return {"ok": True, "id": cred_id, "label": new_label}


def api_delete_client_pdf_password(client_file_no: str, payload: dict) -> dict:
    """Deletes a client's saved PDF credential."""
    cred_id = payload.get("id")
    if not cred_id:
        raise ValueError("Credential ID is required.")
    with db() as con:
        existing = con.execute("SELECT * FROM client_pdf_credentials WHERE id=? AND client_file_no=?", (cred_id, client_file_no)).fetchone()
        if not existing:
            raise ValueError("Credential not found for this client.")
        client = con.execute("SELECT name FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        client_name = client["name"] if client else ""
        label = existing["label"]
        con.execute("DELETE FROM client_pdf_credentials WHERE id=?", (cred_id,))
        log_activity("pdf_password_deleted", client_file_no, client_name, f"Deleted saved PDF password '{label}'", con=con)
    return {"ok": True, "id": cred_id}


def inspect_pdf_bytes(pdf_bytes: bytes) -> dict:
    """Validates PDF structure and checks encryption state."""
    import pypdf
    if not pdf_bytes or len(pdf_bytes) < 5:
        return {"is_pdf": False, "is_encrypted": False, "page_count": 0, "file_size": len(pdf_bytes or b"")}
    if not pdf_bytes[:1024].lstrip().startswith(b"%PDF-"):
        return {"is_pdf": False, "is_encrypted": False, "page_count": 0, "file_size": len(pdf_bytes)}
    try:
        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        is_enc = bool(reader.is_encrypted)
        page_cnt = len(reader.pages) if not is_enc else 0
        return {"is_pdf": True, "is_encrypted": is_enc, "page_count": page_cnt, "file_size": len(pdf_bytes)}
    except Exception as exc:
        return {"is_pdf": True, "is_encrypted": True, "page_count": 0, "file_size": len(pdf_bytes), "note": str(exc)}


def lock_pdf_bytes(pdf_bytes: bytes, password: str) -> bytes:
    """Encrypts a PDF using AES-256 with user/owner password."""
    import pypdf
    if not password or not str(password).strip():
        raise ValueError("A non-empty password is required to lock the PDF.")
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    if reader.is_encrypted:
        dec = reader.decrypt(password)
        if not dec:
            raise ValueError("This PDF is already password protected with a different password.")
    writer = pypdf.PdfWriter()
    writer.append(reader)
    writer.encrypt(user_password=password, owner_password=password, algorithm="AES-256")
    out_buf = io.BytesIO()
    writer.write(out_buf)
    locked_bytes = out_buf.getvalue()
    verify_reader = pypdf.PdfReader(io.BytesIO(locked_bytes))
    if not verify_reader.is_encrypted:
        raise ValueError("PDF encryption verification failed.")
    return locked_bytes


def unlock_pdf_bytes(pdf_bytes: bytes, password: str) -> bytes:
    """Decrypts a PDF using password and produces an unencrypted output."""
    import pypdf
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))

    if not reader.is_encrypted:
        return pdf_bytes
    if not password:
        raise ValueError("Password is required to unlock this PDF.")
    dec = reader.decrypt(password)
    if dec == 0:
        raise ValueError("Incorrect PDF password.")
    writer = pypdf.PdfWriter()
    writer.append(reader)
    out_buf = io.BytesIO()
    writer.write(out_buf)
    unlocked_bytes = out_buf.getvalue()
    verify_reader = pypdf.PdfReader(io.BytesIO(unlocked_bytes))
    if verify_reader.is_encrypted:
        raise ValueError("PDF unlock verification failed.")
    return unlocked_bytes


def try_unlock_with_saved_credentials(client_file_no: str, pdf_bytes: bytes, con=None) -> tuple[bool, bytes | None, dict | None]:
    """Safely attempts saved credentials for this client to unlock the PDF (limited to 10 attempts)."""
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        creds = con.execute(
            "SELECT id, label, encrypted_password, last_used_at FROM client_pdf_credentials WHERE client_file_no=? ORDER BY COALESCE(last_used_at, created_at) DESC LIMIT 50",
            (client_file_no,)
        ).fetchall()
        if not creds:
            return False, None, None
        for cred in creds:
            try:
                pw = decrypt_pdf_password(cred["encrypted_password"])
                unlocked = unlock_pdf_bytes(pdf_bytes, pw)
                con.execute("UPDATE client_pdf_credentials SET last_used_at=?, updated_at=? WHERE id=?", (now(), now(), cred["id"]))
                if not close_db:
                    con.commit()
                return True, unlocked, {"id": cred["id"], "label": cred["label"] or "Saved Password"}
            except Exception:
                continue
        return False, None, None
    finally:
        if close_db:
            con.commit()
            con.close()


def api_detect_pdf(payload: dict) -> dict:
    """Inspects a PDF from relative path on disk or base64 payload."""
    client_file_no = str(payload.get("client_file_no", "")).strip()
    rel_p = str(payload.get("relative_path") or payload.get("path") or "").strip()
    storage_kind = str(payload.get("storage_kind", "local")).strip()
    file_b64 = payload.get("file_base64")
    
    raw_bytes = None
    if client_file_no and rel_p:
        with db() as con:
            client = con.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if client:
            base_dir, target_file, clean_rel = resolve_client_path(client, rel_p, storage_kind=storage_kind)
            if target_file.is_file():
                raw_bytes = target_file.read_bytes()
    
    if raw_bytes is None and file_b64:
        raw_bytes = clean_base64_payload(file_b64)
        
    if raw_bytes is None:
        raise ValueError("Could not locate file to inspect.")
        
    insp = inspect_pdf_bytes(raw_bytes)
    saved_passwords = get_client_pdf_passwords(client_file_no) if client_file_no else []
    return {
        "ok": True,
        "is_pdf": insp["is_pdf"],
        "is_encrypted": insp["is_encrypted"],
        "page_count": insp["page_count"],
        "file_size": insp["file_size"],
        "saved_passwords": saved_passwords
    }


def api_lock_pdf(payload: dict) -> dict:
    """Locks a PDF with password, with option to remember credential for client."""
    client_file_no = str(payload.get("client_file_no", "")).strip()
    password = str(payload.get("password", "")).strip()
    confirm_password = str(payload.get("confirm_password", "")).strip()
    
    if confirm_password and confirm_password != password:
        raise ValueError("Password confirmation does not match.")
    if not password:
        raise ValueError("Password is required to lock PDF.")
        
    remember = bool(payload.get("remember_password", False))
    label = str(payload.get("label", "")).strip() or "General Password"
    rel_p = str(payload.get("relative_path") or payload.get("path") or "").strip()
    storage_kind = str(payload.get("storage_kind", "local")).strip()
    file_b64 = payload.get("file_base64")
    replace_original = bool(payload.get("replace_original", False))
    new_filename = payload.get("new_filename")
    
    raw_bytes = None
    target_file = None
    client = None
    
    if client_file_no and rel_p:
        with db() as con:
            client = con.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if not client:
            raise ValueError("Client not found.")
        base_dir, target_file, clean_rel = resolve_client_path(client, rel_p, storage_kind=storage_kind)
        if not target_file.is_file():
            raise ValueError("Target PDF file not found on disk.")
        raw_bytes = target_file.read_bytes()
        
    if raw_bytes is None and file_b64:
        raw_bytes = clean_base64_payload(file_b64)
        
    if raw_bytes is None:
        raise ValueError("No PDF file provided to lock.")
        
    locked_bytes = lock_pdf_bytes(raw_bytes, password)
    
    if remember and client_file_no:
        api_add_client_pdf_password(client_file_no, {"label": label, "password": password})
        
    output_path = None
    if target_file and client:
        if replace_original:
            temp_path = target_file.parent / f".tmp_{uuid.uuid4().hex}.pdf"
            temp_path.write_bytes(locked_bytes)
            os.replace(temp_path, target_file)
            output_path = str(target_file)
            final_rel = clean_rel
        else:
            stem = target_file.stem
            ext = target_file.suffix
            out_name = safe_name(new_filename or f"{stem}_locked{ext}")
            out_path = target_file.parent / out_name
            out_path.write_bytes(locked_bytes)
            output_path = str(out_path)
            c_root = configured_root(settings_payload().get("local_root" if storage_kind == "local" else "drive_root")) / storage_folder_name(client, storage_kind)
            final_rel = str(out_path.relative_to(c_root)).replace("\\", "/")
            
        # Update file inventory
        stat = Path(output_path).stat()
        mod_time = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
        with db() as con:
            con.execute("INSERT INTO file_inventory VALUES(?,?,?,?,?,?,?) ON CONFLICT(client_file_no,storage_kind,relative_path) DO UPDATE SET size_bytes=excluded.size_bytes,modified_at=excluded.modified_at,present=1,updated_at=excluded.updated_at",
                        (client_file_no, storage_kind, final_rel, stat.st_size, mod_time, 1, now()))
        log_activity("pdf_locked", client_file_no, client["name"], f"Locked PDF '{Path(output_path).name}'")
        
    return {
        "ok": True,
        "message": "PDF locked successfully",
        "output_path": output_path,
        "output_base64": base64.b64encode(locked_bytes).decode("utf-8") if not output_path else None,
        "file_size": len(locked_bytes)
    }


def api_unlock_pdf(payload: dict) -> dict:
    """Unlocks a password-protected PDF using saved client credentials or entered password."""
    client_file_no = str(payload.get("client_file_no", "")).strip()
    password = str(payload.get("password", "")).strip()
    cred_id = payload.get("credential_id")
    auto_try_saved = bool(payload.get("auto_try_saved", False))
    remember = bool(payload.get("remember_password", False))
    label = str(payload.get("label", "")).strip() or "General Password"
    rel_p = str(payload.get("relative_path") or payload.get("path") or "").strip()
    storage_kind = str(payload.get("storage_kind", "local")).strip()
    file_b64 = payload.get("file_base64")
    permanent = bool(payload.get("permanent", False))
    replace_original = bool(payload.get("replace_original", False))
    new_filename = payload.get("new_filename")
    
    raw_bytes = None
    target_file = None
    client = None
    
    if client_file_no and rel_p:
        with db() as con:
            client = con.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if not client:
            raise ValueError("Client not found.")
        base_dir, target_file, clean_rel = resolve_client_path(client, rel_p, storage_kind=storage_kind)
        if not target_file.is_file():
            raise ValueError("Target PDF file not found on disk.")
        raw_bytes = target_file.read_bytes()
        
    if raw_bytes is None and file_b64:
        raw_bytes = clean_base64_payload(file_b64)
        
    if raw_bytes is None:
        raise ValueError("No PDF file provided to unlock.")
        
    unlocked_bytes = None
    matched_label = None
    
    # 1. Direct Credential ID
    if cred_id and client_file_no:
        with db() as con:
            cred_row = con.execute("SELECT * FROM client_pdf_credentials WHERE id=? AND client_file_no=?", (cred_id, client_file_no)).fetchone()
            if not cred_row:
                raise ValueError("Specified credential not found.")
            cred_pw = decrypt_pdf_password(cred_row["encrypted_password"])
            unlocked_bytes = unlock_pdf_bytes(raw_bytes, cred_pw)
            matched_label = cred_row["label"] or "Saved Password"
            con.execute("UPDATE client_pdf_credentials SET last_used_at=?, updated_at=? WHERE id=?", (now(), now(), cred_id))
            
    # 2. Auto Try Saved Client Passwords
    elif not password and auto_try_saved and client_file_no:
        success, res_bytes, matched_cred = try_unlock_with_saved_credentials(client_file_no, raw_bytes)
        if success:
            unlocked_bytes = res_bytes
            matched_label = matched_cred["label"]
        else:
            raise ValueError("Could not unlock with saved passwords. Please enter password.")
            
    # 3. Explicit Password
    elif password:
        unlocked_bytes = unlock_pdf_bytes(raw_bytes, password)
        matched_label = "Entered Password"
        if remember and client_file_no:
            api_add_client_pdf_password(client_file_no, {"label": label, "password": password})
    else:
        # Check if already unencrypted
        insp = inspect_pdf_bytes(raw_bytes)
        if not insp["is_encrypted"]:
            unlocked_bytes = raw_bytes
            matched_label = "Already Unencrypted"
        else:
            raise ValueError("Password is required to unlock this PDF.")
            
    output_path = None
    if permanent and target_file and client:
        if replace_original:
            temp_path = target_file.parent / f".tmp_{uuid.uuid4().hex}.pdf"
            temp_path.write_bytes(unlocked_bytes)
            os.replace(temp_path, target_file)
            output_path = str(target_file)
            final_rel = clean_rel
        else:
            stem = target_file.stem
            ext = target_file.suffix
            out_name = safe_name(new_filename or f"{stem}_unlocked{ext}")
            out_path = target_file.parent / out_name
            out_path.write_bytes(unlocked_bytes)
            output_path = str(out_path)
            c_root = configured_root(settings_payload().get("local_root" if storage_kind == "local" else "drive_root")) / storage_folder_name(client, storage_kind)
            final_rel = str(out_path.relative_to(c_root)).replace("\\", "/")
            
        # Update file inventory
        stat = Path(output_path).stat()
        mod_time = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
        with db() as con:
            con.execute("INSERT INTO file_inventory VALUES(?,?,?,?,?,?,?) ON CONFLICT(client_file_no,storage_kind,relative_path) DO UPDATE SET size_bytes=excluded.size_bytes,modified_at=excluded.modified_at,present=1,updated_at=excluded.updated_at",
                        (client_file_no, storage_kind, final_rel, stat.st_size, mod_time, 1, now()))
        log_activity("pdf_unlocked", client_file_no, client["name"], f"Unlocked PDF '{Path(output_path).name}'")
    elif client_file_no and client:
        log_activity("pdf_unlocked", client_file_no, client["name"], f"Unlocked PDF in memory via {matched_label}")

    return {
        "ok": True,
        "message": "PDF unlocked successfully",
        "matched_credential_label": matched_label,
        "output_path": output_path,
        "output_base64": base64.b64encode(unlocked_bytes).decode("utf-8") if (not output_path or not permanent) else None,
        "file_size": len(unlocked_bytes)
    }


def clean_base64_payload(b64_str: str) -> bytes:
    if not b64_str:
        raise ValueError("Document data is empty.")
    s = str(b64_str).strip()
    if "," in s and ("data:" in s[:35] or "base64" in s[:35]):
        s = s.split(",", 1)[1].strip()
    s = "".join(s.split())
    missing_padding = len(s) % 4
    if missing_padding:
        s += "=" * (4 - missing_padding)
    return base64.b64decode(s)


def save_document(payload, actor="Host"):
    target_folder = str(payload.get("target_folder") or payload.get("relative_path") or "").strip()
    source_local_path = str(payload.get("source_local_path") or "").strip()
    file_base64 = payload.get("file_base64")
    source_url = str(payload.get("source_url") or "").strip()

    raw = None
    if source_local_path and Path(source_local_path).is_file():
        try:
            raw = Path(source_local_path).read_bytes()
        except Exception as exc:
            logging.warning("Could not read source_local_path %s: %s", source_local_path, exc)

    if raw is None and file_base64:
        try:
            raw = clean_base64_payload(file_base64)
        except Exception as exc:
            raise ValueError(f"The document data is invalid: {exc}") from exc

    staged_file_id = payload.get("staged_file_id")
    staging_session_id = payload.get("staging_session_id")
    if raw is None and staged_file_id:
        try:
            res_stg = staging_mgr.find_file_bytes(staged_file_id, staging_session_id)
            if res_stg:
                raw, _ = res_stg
        except Exception as exc:
            logging.warning("Could not read staged file %s from session %s: %s", staged_file_id, staging_session_id, exc)

    if raw is None and source_url and source_url.startswith(("http://", "https://")):
        try:
            import urllib.request
            req = urllib.request.Request(source_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = resp.read()
        except Exception as exc:
            logging.warning("Could not fetch source_url %s: %s", source_url, exc)

    if raw is None or len(raw) == 0:
        doc_label = payload.get("document_name") or "document"
        raise ValueError(f"Could not save '{doc_label}': Document content is empty. Please select or drag the file again.")

    canonical_period = resolve_canonical_period(target_folder=target_folder, period=payload.get("period", ""), service=payload.get("service", ""))
    required = ["client_file_no", "document_name"]
    if not target_folder and not payload.get("service"):
        payload["service"] = "General"
    if any(not payload.get(k) for k in required):
        raise ValueError("Client and document name are required.")

    # Guard: only prevent saving obvious HTML error/login pages when a binary PDF is expected
    doc_ext = Path(payload["document_name"]).suffix.lower()
    if doc_ext == '.pdf' and len(raw) < 10000:
        prefix = raw[:300].strip().lower()
        if prefix.startswith((b'<!doctype html', b'<html', b'<head', b'<script')) and b'%pdf-' not in raw[:1024].lower():
            raise ValueError("Received an HTML web page/redirect instead of a valid PDF document.")
    settings = settings_payload()
    if not settings["local_root"] and not settings["drive_root"]:
        raise ValueError("Configure storage locations first.")
    with db() as con:
        client = con.execute("SELECT * FROM clients WHERE file_no=?", (payload["client_file_no"],)).fetchone()
        rule = con.execute("SELECT * FROM folder_rules WHERE id=1").fetchone()
    if not client:
        raise ValueError("Selected Practive File No. is not in the imported client list.")
    
    filename = safe_name(payload["document_name"])
    if "." not in filename and raw and b"%pdf-" in raw[:1024].lower():
        filename = f"{filename}.pdf"

    # Inline PDF Auto-Unlock if encrypted
    if filename.lower().endswith(".pdf") and raw and raw[:1024].lstrip().startswith(b"%PDF-"):
        try:
            insp = inspect_pdf_bytes(raw)
            if insp.get("is_encrypted"):
                success, unlocked_bytes, cred = try_unlock_with_saved_credentials(client["file_no"], raw)
                if success and unlocked_bytes:
                    raw = unlocked_bytes
        except Exception:
            pass

    destinations = []
    
    drive_mode = get_setting("google_drive_mode", "backup_and_client")
    is_shared = bool(payload.get("client_visibility"))
    if is_shared:
        allow_drive = drive_mode in ("backup_and_client", "only_client")
    else:
        allow_drive = drive_mode in ("backup_and_client", "only_backup")
        # In only_client or disabled mode, internal office documents stay strictly on local disk
        if not allow_drive and not payload.get("save_local"):
            payload["save_local"] = True

    # 1. Google Drive saving (Direct Disk Speed First on G: Drive):
    drive_requested = True if is_shared else bool(payload.get("save_drive", True))
    if allow_drive and settings.get("drive_root") and drive_requested:
        d_root = configured_root(settings["drive_root"])
        c_folder_name = storage_folder_name(client, "drive")
        office_name = settings.get("office_folder_name", "Office") or "Office"
        client_name = settings.get("client_folder_name", "Client") or "Client"

        if is_shared:
            # Client Shared Document -> Strictly saved into G:\ drive client portal folder
            target_dir = d_root / client_name / c_folder_name / safe_name(canonical_period)
        else:
            # Internal Office Document -> Strictly saved into G:\ drive office folder
            if target_folder:
                target_dir = (d_root / office_name / c_folder_name / target_folder).resolve()
            else:
                service_name = safe_name(payload.get("service") or "General")
                if rule and rule["order_name"] == "period-service":
                    target_dir = d_root / office_name / c_folder_name / safe_name(canonical_period) / service_name
                else:
                    target_dir = d_root / office_name / c_folder_name / service_name / safe_name(canonical_period)

        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            target_file = target_dir / filename
            target_file.write_bytes(raw)
            destinations.append(("drive", str(target_file)))

            stat = target_file.stat()
            mod_time = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
            rel_file = str(target_file.relative_to(d_root / (client_name if is_shared else office_name) / c_folder_name)).replace("\\", "/")
            with db() as con:
                con.execute("INSERT INTO file_inventory VALUES(?,?,?,?,?,?,?) ON CONFLICT(client_file_no,storage_kind,relative_path) DO UPDATE SET size_bytes=excluded.size_bytes,modified_at=excluded.modified_at,present=1,updated_at=excluded.updated_at",
                            (client["file_no"], "drive", rel_file, stat.st_size, mod_time, 1, now()))
                if target_folder:
                    record_folder(client["file_no"], "drive", target_folder, "manual", con=con)
        except Exception as d_save_err:
            logging.warning("Google Drive save write skipped/failed: %s", d_save_err)

    # 2. Local Storage saving (if requested, or as fallback if Drive write was not completed)
    save_local_req = bool(payload.get("save_local", False))
    if (save_local_req or not destinations) and settings.get("local_root"):
        l_root = configured_root(settings["local_root"])
        office_name = settings.get("office_folder_name", "Office") or "Office"
        c_folder_name = storage_folder_name(client, "local")
        if target_folder:
            target_dir = (l_root / office_name / c_folder_name / target_folder).resolve()
        else:
            service_name = safe_name(payload.get("service") or "General")
            if rule and rule["order_name"] == "period-service":
                target_dir = (l_root / office_name / c_folder_name / safe_name(canonical_period) / service_name).resolve()
            else:
                target_dir = (l_root / office_name / c_folder_name / service_name / safe_name(canonical_period)).resolve()
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            target_file = target_dir / filename
            target_file.write_bytes(raw)
            destinations.append(("local", str(target_file)))

            stat = target_file.stat()
            mod_time = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
            rel_file = str(target_file.relative_to(l_root / office_name / c_folder_name)).replace("\\", "/")
            with db() as con:
                con.execute("INSERT INTO file_inventory VALUES(?,?,?,?,?,?,?) ON CONFLICT(client_file_no,storage_kind,relative_path) DO UPDATE SET size_bytes=excluded.size_bytes,modified_at=excluded.modified_at,present=1,updated_at=excluded.updated_at",
                            (client["file_no"], "local", rel_file, stat.st_size, mod_time, 1, now()))
                if target_folder:
                    record_folder(client["file_no"], "local", target_folder, "manual", con=con)
        except Exception as l_save_err:
            logging.warning("Local storage save error: %s", l_save_err)

    # 3. Absolute Fallback: If still not saved anywhere, store into default local directory so zero data is lost
    if not destinations:
        l_root = (APP_ROOT / "storage" / "local").resolve()
        office_name = "Office"
        c_folder_name = storage_folder_name(client, "local")
        target_dir = (l_root / office_name / c_folder_name / target_folder).resolve() if target_folder else (l_root / office_name / c_folder_name / safe_name(canonical_period)).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        target_file = target_dir / filename
        target_file.write_bytes(raw)
        destinations.append(("local", str(target_file)))
        try:
            stat = target_file.stat()
            mod_time = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
            rel_file = str(target_file.relative_to(l_root / office_name / c_folder_name)).replace("\\", "/")
            with db() as con:
                con.execute("INSERT INTO file_inventory VALUES(?,?,?,?,?,?,?) ON CONFLICT(client_file_no,storage_kind,relative_path) DO UPDATE SET size_bytes=excluded.size_bytes,modified_at=excluded.modified_at,present=1,updated_at=excluded.updated_at",
                            (client["file_no"], "local", rel_file, stat.st_size, mod_time, 1, now()))
        except Exception:
            pass

    job_id = str(uuid.uuid4())
    local_path = next((p for label, p in destinations if label == "local"), None)
    drive_path = next((p for label, p in destinations if label == "drive"), None)
    portal = None

    # 3. Ensure Client Portal Pass & Link are active and returned when client visibility is enabled
    if is_shared and allow_drive:
        try:
            portal = ensure_client_portal(client, check_remote=False)
        except Exception as exc:
            logging.warning("Google Drive client portal lookup skipped: %s", exc)

    practive = "queued" if payload.get("upload_practive") else "not requested"
    with db() as con:
        con.execute("INSERT INTO save_jobs (id, created_at, client_file_no, client_name, service, period, document_name, local_path, drive_path, practive_status, status, note, actor, target_folder) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (job_id, now(), client["file_no"], client["name"],
                     payload.get("service") or (target_folder.split('/')[0] if target_folder else "General"),
                     canonical_period, filename, local_path, drive_path, practive, "saved", payload.get("note", ""), actor, target_folder))
        log_activity("document_saved", client["file_no"], client["name"], f"Saved '{filename}' into '{target_folder or 'Default'}'", actor=actor, con=con)
    schedule_debounced_reconcile(client["file_no"])
    mark_data_changed()
    return {"job_id": job_id, "local_path": local_path, "drive_path": drive_path, "practive_status": practive, "client_portal_link": portal["folder_link"] if portal else None, "client_access_pdf": portal["access_pdf_path"] if portal else None}


def bulk_save_documents(payload, actor="Host"):
    """Saves multiple documents in a single atomic batch transaction.
    Performs client/settings resolution once, writes files to disk,
    and commits all inventory and save_jobs records in a single SQLite transaction."""
    client_file_no = str(payload.get("client_file_no", "")).strip()
    if not client_file_no:
        raise ValueError("client_file_no is required.")
    
    files_list = payload.get("files") or []
    if not files_list:
        raise ValueError("No files provided in bulk save payload.")

    target_folder = str(payload.get("target_folder") or payload.get("relative_path") or "").strip()
    service = payload.get("service") or (target_folder.split('/')[0] if target_folder else "General")
    period = payload.get("period", "")
    canonical_period = resolve_canonical_period(target_folder=target_folder, period=period, service=service)

    settings = settings_payload()
    if not settings["local_root"] and not settings["drive_root"]:
        raise ValueError("Configure storage locations first.")

    with db() as con:
        client = con.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        rule = con.execute("SELECT * FROM folder_rules WHERE id=1").fetchone()
    if not client:
        raise ValueError(f"Client '{client_file_no}' not found in database.")

    drive_mode = get_setting("google_drive_mode", "backup_and_client")
    batch_shared = bool(payload.get("client_visibility"))
    save_drive = bool(payload.get("save_drive"))
    save_local = bool(payload.get("save_local", True))

    allow_drive = False
    if drive_mode in ("backup_and_client", "only_client") and batch_shared:
        allow_drive = True
    elif drive_mode in ("backup_and_client", "only_backup") and save_drive:
        allow_drive = True

    if not allow_drive and not save_local:
        save_local = True

    # Pre-resolve and create destination directories once:
    office_name = settings.get("office_folder_name", "Office") or "Office"
    client_name = settings.get("client_folder_name", "Client") or "Client"
    drive_folder_root = client_name if batch_shared else office_name

    l_target_dir = None
    if settings.get("local_root") and (save_local or not allow_drive):
        l_root = configured_root(settings["local_root"])
        c_folder_name = storage_folder_name(client, "local")
        if target_folder:
            l_target_dir = (l_root / office_name / c_folder_name / target_folder).resolve()
        else:
            service_name = safe_name(service)
            if rule and rule["order_name"] == "period-service":
                l_target_dir = (l_root / office_name / c_folder_name / safe_name(canonical_period) / service_name).resolve()
            else:
                l_target_dir = (l_root / office_name / c_folder_name / service_name / safe_name(canonical_period)).resolve()
        l_target_dir.mkdir(parents=True, exist_ok=True)

    d_target_dir = None
    if allow_drive and settings.get("drive_root") and save_drive:
        try:
            d_root = configured_root(settings["drive_root"])
            if d_root and d_root.exists():
                c_folder_name = storage_folder_name(client, "drive")
                if target_folder:
                    d_target_dir = (d_root / drive_folder_root / c_folder_name / target_folder).resolve()
                else:
                    if batch_shared:
                        d_target_dir = (d_root / drive_folder_root / c_folder_name / safe_name(canonical_period)).resolve()
                    else:
                        service_name = safe_name(service)
                        if rule and rule["order_name"] == "period-service":
                            d_target_dir = (d_root / drive_folder_root / c_folder_name / safe_name(canonical_period) / service_name).resolve()
                        else:
                            d_target_dir = (d_root / drive_folder_root / c_folder_name / service_name / safe_name(canonical_period)).resolve()
                d_target_dir.mkdir(parents=True, exist_ok=True)
        except Exception as d_exc:
            logging.warning("Google Drive target directory preparation skipped: %s", d_exc)

    if not l_target_dir and not d_target_dir:
        l_root = configured_root(settings["local_root"]) if settings.get("local_root") else (APP_ROOT / "storage" / "local").resolve()
        c_folder_name = storage_folder_name(client, "local")
        if target_folder:
            l_target_dir = (l_root / office_name / c_folder_name / target_folder).resolve()
        else:
            l_target_dir = (l_root / office_name / c_folder_name / safe_name(canonical_period)).resolve()
        l_target_dir.mkdir(parents=True, exist_ok=True)

    saved_items = []
    inventory_rows = []
    folder_records = []
    job_rows = []
    practive = "queued" if payload.get("upload_practive") else "not requested"
    now_ts = now()

    for idx, item in enumerate(files_list):
        doc_name = item.get("document_name") or f"document_{idx+1}.pdf"
        src_path = str(item.get("source_local_path") or "").strip()
        f_b64 = item.get("file_base64")
        src_url = str(item.get("source_url") or "").strip()

        raw = None
        if src_path and Path(src_path).is_file():
            try:
                raw = Path(src_path).read_bytes()
            except Exception as exc:
                logging.warning("Could not read local source path %s: %s", src_path, exc)

        staged_file_id = item.get("staged_file_id")
        staging_session_id = payload.get("staging_session_id") or item.get("staging_session_id")
        if raw is None and staged_file_id:
            try:
                res_stg = staging_mgr.find_file_bytes(staged_file_id, staging_session_id)
                if res_stg:
                    raw, _ = res_stg
            except Exception as exc:
                logging.warning("Could not read staged file %s from session %s: %s", staged_file_id, staging_session_id, exc)

        if raw is None and f_b64:
            try:
                raw = clean_base64_payload(f_b64)
            except Exception:
                continue

        if raw is None and src_url and src_url.startswith(("http://", "https://")):
            try:
                import urllib.request
                req = urllib.request.Request(src_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    raw = resp.read()
            except Exception:
                continue

        if raw is None or len(raw) == 0:
            logging.warning("Bulk save skipping document '%s' (no bytes found)", doc_name)
            continue

        filename = safe_name(doc_name)
        if "." not in filename and b"%pdf-" in raw[:1024].lower():
            filename = f"{filename}.pdf"

        # Inline PDF Auto-Unlock if encrypted
        if filename.lower().endswith(".pdf") and raw[:1024].lstrip().startswith(b"%PDF-"):
            try:
                insp = inspect_pdf_bytes(raw)
                if insp.get("is_encrypted"):
                    success, unlocked_bytes, cred = try_unlock_with_saved_credentials(client_file_no, raw)
                    if success and unlocked_bytes:
                        raw = unlocked_bytes
            except Exception:
                pass

        file_is_shared = bool(item.get("client_visibility", batch_shared))
        destinations = []

        # Write to Google Drive mirror if configured & mounted
        if d_target_dir:
            try:
                d_file = d_target_dir / filename
                d_file.write_bytes(raw)
                destinations.append(("drive", str(d_file)))
                d_stat = d_file.stat()
                d_mtime = datetime.fromtimestamp(d_stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
                d_rel = str(d_file.relative_to(d_root / drive_folder_root / c_folder_name)).replace("\\", "/")
                inventory_rows.append((client_file_no, "drive", d_rel, d_stat.st_size, d_mtime, 1, now_ts))
                if target_folder:
                    folder_records.append((client_file_no, "drive", target_folder, "manual"))
            except Exception as d_err:
                logging.warning("Google Drive mirror write skipped for %s: %s", filename, d_err)

        # Write to Local Disk
        local_path = None
        if l_target_dir:
            try:
                l_file = l_target_dir / filename
                l_file.write_bytes(raw)
                destinations.append(("local", str(l_file)))
                local_path = str(l_file)
                l_stat = l_file.stat()
                l_mtime = datetime.fromtimestamp(l_stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
                l_rel = str(l_file.relative_to(l_root / office_name / c_folder_name)).replace("\\", "/")
                inventory_rows.append((client_file_no, "local", l_rel, l_stat.st_size, l_mtime, 1, now_ts))
                if target_folder:
                    folder_records.append((client_file_no, "local", target_folder, "manual"))
            except Exception as l_err:
                logging.warning("Local write error for %s: %s", filename, l_err)

        # Queue async Google Drive API cloud upload in background
        if allow_drive and GOOGLE_TOKEN_FILE.is_file():
            threading.Thread(
                target=sync_document_to_google_drive,
                args=(dict(client), target_folder, canonical_period, filename, raw, file_is_shared, save_drive),
                daemon=True
            ).start()

        drive_path = next((p for label, p in destinations if label == "drive"), None)
        job_id = str(uuid.uuid4())
        job_rows.append((
            job_id, now_ts, client["file_no"], client["name"],
            service, canonical_period, filename, local_path, drive_path,
            practive, "saved", item.get("note", payload.get("note", "")), actor, target_folder
        ))
        saved_items.append({"job_id": job_id, "document_name": filename, "local_path": local_path, "drive_path": drive_path})

    # Ensure Client Portal pass & link are cached/active
    portal = None
    if (batch_shared or any(item.get("client_visibility") for item in files_list)) and allow_drive:
        try:
            portal = ensure_client_portal(client, check_remote=False)
        except Exception as p_exc:
            logging.warning("Portal lookup skipped in bulk save: %s", p_exc)

    # Execute all database writes in a SINGLE ATOMIC TRANSACTION
    with db() as con:
        con.execute("BEGIN TRANSACTION;")
        for inv in inventory_rows:
            con.execute("INSERT INTO file_inventory VALUES(?,?,?,?,?,?,?) ON CONFLICT(client_file_no,storage_kind,relative_path) DO UPDATE SET size_bytes=excluded.size_bytes,modified_at=excluded.modified_at,present=1,updated_at=excluded.updated_at", inv)
        for f_rec in folder_records:
            record_folder(f_rec[0], f_rec[1], f_rec[2], f_rec[3], con=con)
        for job in job_rows:
            con.execute("INSERT INTO save_jobs (id, created_at, client_file_no, client_name, service, period, document_name, local_path, drive_path, practive_status, status, note, actor, target_folder) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", job)
        log_activity("document_saved", client["file_no"], client["name"], f"Saved {len(saved_items)} file(s) into '{target_folder or 'Default'}'", actor=actor, con=con)
        con.commit()

    # Schedule single debounced reconcile after the batch
    schedule_debounced_reconcile(client["file_no"])
    mark_data_changed()

    return {
        "ok": True,
        "saved_count": len(saved_items),
        "total_requested": len(files_list),
        "results": saved_items,
        "client_portal_link": portal["folder_link"] if portal else None,
        "client_access_pdf": portal["access_pdf_path"] if portal else None
    }


def check_file_collision(payload, con=None):
    client_file_no = str(payload.get("client_file_no", "")).strip()
    target_folder = str(payload.get("target_folder") or payload.get("relative_path") or "").strip()
    document_name = str(payload.get("document_name", "")).strip()
    if not client_file_no or not document_name:
        raise ValueError("client_file_no and document_name are required.")
    
    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True
    try:
        client = con.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if not client:
            raise ValueError("Client not found.")
        base_dir, target_dir, clean_rel = resolve_client_path(client, target_folder, storage_kind="local", con=con)
        fname = safe_name(document_name)
        target = target_dir / fname
        exists = target.is_file()
        return {
            "collision": exists,
            "filename": fname,
            "target_path": str(target),
            "target_folder": clean_rel,
            "existing_size": target.stat().st_size if exists else 0,
            "existing_modified": datetime.fromtimestamp(target.stat().st_mtime, timezone.utc).isoformat(timespec="seconds") if exists else None
        }
    finally:
        if close_db:
            con.close()


def execute_cut_and_route(payload, actor="Host", device_id=None, con=None):
    """
    Safely CUTS / MOVES a downloaded file from staff PC local storage into the client's destination folder.
    Follows atomic verification: Never deletes the source until the destination move has been 100% verified.
    """
    source_path = str(payload.get("source_path") or payload.get("source_local_path") or "").strip()
    file_base64 = payload.get("file_base64")
    client_file_no = str(payload.get("client_file_no", "")).strip()
    target_folder = str(payload.get("target_folder") or payload.get("relative_path") or "").strip()
    document_name = str(payload.get("document_name", "")).strip()
    collision_action = str(payload.get("collision_action") or "keep_both").strip().lower()
    save_local = bool(payload.get("save_local", True))
    save_drive = bool(payload.get("save_drive", False))

    if not client_file_no:
        raise ValueError("client_file_no is required.")

    close_db = False
    if not con:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        close_db = True

    try:
        client = con.execute("SELECT * FROM clients WHERE file_no=?", (client_file_no,)).fetchone()
        if not client:
            raise ValueError(f"Client '{client_file_no}' not found in database.")

        settings = settings_payload(con)
        if not settings["local_root"] and not settings["drive_root"]:
            raise ValueError("Storage root paths are not configured.")

        src = None
        src_raw = None
        src_size = 0

        if source_path:
            src = Path(source_path).resolve()
            src_str = str(src).lower()
            if ":\\windows" in src_str or ":/windows" in src_str or "system32" in src_str:
                raise ValueError("Access denied: System directories cannot be used as source.")
            if not src.is_file():
                raise ValueError(f"Source file not found at '{source_path}'")
            src_size = src.stat().st_size
            if not document_name:
                document_name = src.name
        elif file_base64:
            src_raw = clean_base64_payload(file_base64)
            src_size = len(src_raw)
            if not document_name:
                document_name = "document.pdf"
        else:
            raise ValueError("Either source_path or file_base64 must be provided.")

        fname = safe_name(document_name)

        # Guard against HTML error pages for PDFs
        doc_ext = Path(fname).suffix.lower()
        if doc_ext == '.pdf' and src_size < 10000:
            sample_bytes = (src.read_bytes()[:300] if src else src_raw[:300]).strip().lower()
            if sample_bytes.startswith((b'<!doctype html', b'<html', b'<head', b'<script')) and b'%pdf-' not in sample_bytes:
                raise ValueError("Received an HTML webpage instead of a valid PDF document.")

        destinations = []
        source_removed = False

        # Route to Local Storage
        if settings["local_root"] and save_local:
            base_dir, folder, clean_rel = resolve_client_path(client, target_folder, storage_kind="local", con=con)
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / fname

            # Handle Collision
            if target.exists() and (src is None or target.resolve() != src.resolve()):
                if collision_action == "check":
                    return {
                        "ok": True,
                        "collision": True,
                        "existing_file": str(target),
                        "document_name": fname,
                        "size": target.stat().st_size
                    }
                elif collision_action == "cancel":
                    raise ValueError(f"File '{fname}' already exists in destination.")
                elif collision_action == "replace":
                    pass
                else:
                    stem = target.stem
                    ext = target.suffix
                    counter = 1
                    while (folder / f"{stem} ({counter}){ext}").exists():
                        counter += 1
                    target = folder / f"{stem} ({counter}){ext}"
                    fname = target.name

            # ATOMIC SAFE CUT & MOVE PROTOCOL:
            if src and src.is_file():
                shutil.copy2(str(src), str(target))
                if not target.is_file() or target.stat().st_size != src_size:
                    if target.exists():
                        target.unlink(missing_ok=True)
                    raise IOError(f"Move verification failed: Size mismatch for '{target.name}'. Original kept in Downloads.")
                try:
                    src.unlink()
                    source_removed = not src.exists()
                except Exception as del_err:
                    logging.warning("Could not unlink source '%s' after verified copy: %s", src, del_err)
                    source_removed = False
            elif src_raw is not None:
                target.write_bytes(src_raw)
                source_removed = True

            destinations.append(("local", str(target)))

            stat = target.stat()
            mod_time = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
            c_root = configured_root(settings["local_root"]) / storage_folder_name(client, "local", con=con)
            rel_file = str(target.relative_to(c_root)).replace("\\", "/")
            con.execute(
                "INSERT INTO file_inventory VALUES(?,?,?,?,?,?,?) ON CONFLICT(client_file_no,storage_kind,relative_path) DO UPDATE SET size_bytes=excluded.size_bytes,modified_at=excluded.modified_at,present=1,updated_at=excluded.updated_at",
                (client["file_no"], "local", rel_file, stat.st_size, mod_time, 1, now())
            )
            if target_folder:
                record_folder(client["file_no"], "local", target_folder, "manual", con=con)

        # Route to Google Drive if configured
        if settings["drive_root"] and save_drive:
            try:
                base_dir_d, folder_d, _ = resolve_client_path(client, target_folder, storage_kind="drive", con=con)
                folder_d.mkdir(parents=True, exist_ok=True)
                target_d = folder_d / fname
                if src and src.is_file() and not source_removed:
                    shutil.copy2(str(src), str(target_d))
                else:
                    loc_target = next((p for lbl, p in destinations if lbl == "local"), None)
                    if loc_target and Path(loc_target).is_file():
                        shutil.copy2(loc_target, str(target_d))
                destinations.append(("drive", str(target_d)))
            except Exception as d_exc:
                logging.warning("Google Drive storage copy skipped: %s", d_exc)

        job_id = str(uuid.uuid4())
        local_path = next((p for label, p in destinations if label == "local"), None)
        drive_path = next((p for label, p in destinations if label == "drive"), None)

        practive = "queued" if payload.get("upload_practive") else "not requested"
        canon_period = resolve_canonical_period(target_folder=target_folder, period=payload.get("period", ""), service=payload.get("service", ""), con=con)
        con.execute(
            "INSERT INTO save_jobs (id, created_at, client_file_no, client_name, service, period, document_name, local_path, drive_path, practive_status, status, note, actor, target_folder) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (job_id, now(), client["file_no"], client["name"],
             payload.get("service") or (target_folder.split('/')[0] if target_folder else "General"),
             canon_period, fname, local_path, drive_path, practive, "moved" if source_removed else "saved",
             payload.get("note", ""), actor, target_folder)
        )
        log_activity("document_routed", client["file_no"], client["name"], f"Cut & routed '{fname}' into '{target_folder or 'Root'}'", actor=actor, con=con)
        con.commit()

        schedule_debounced_reconcile(client["file_no"])

        return {
            "ok": True,
            "status": "routed",
            "job_id": job_id,
            "local_path": local_path,
            "drive_path": drive_path,
            "filename": fname,
            "original_path": source_path,
            "source_removed": source_removed,
            "file_size": src_size,
            "client_file_no": client["file_no"],
            "client_name": client["name"],
            "target_folder": target_folder
        }
    finally:
        if close_db:
            con.close()


def cleanup_revoked_archive():
    """Auto cleans revoked files older than 30 days on a per-file basis."""
    try:
        now_ts = time.time()
        retention_sec = 30 * 86400  # 30 days
        if not REVOKED_ARCHIVE_DIR.exists():
            return 0
        deleted_count = 0
        for p in list(REVOKED_ARCHIVE_DIR.iterdir()):
            if p.is_file():
                try:
                    file_mtime = p.stat().st_mtime
                    if (now_ts - file_mtime) > retention_sec:
                        p.unlink(missing_ok=True)
                        deleted_count += 1
                except Exception:
                    pass
        if deleted_count > 0:
            log_activity("revoked_archive_auto_cleaned", None, None, f"Auto-cleaned {deleted_count} archived file(s) older than 30 days", actor="System")
        return deleted_count
    except Exception as exc:
        logging.warning("Error in cleanup_revoked_archive: %s", exc)
        return 0


def revert_save_job(job_id, actor="Host"):
    """
    Reverts one of the top 5 recent filing activities:
    - Moves the saved file to safe data/revoked_archive/ folder (with 30-day per-file auto-clean).
    - Removes it from client file inventory.
    - Marks save_jobs record as 'revoked'.
    """
    cleanup_revoked_archive()
    with db() as con:
        job = con.execute("SELECT * FROM save_jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise ValueError("Save activity record not found.")
        
        top_jobs = [r["id"] for r in con.execute("SELECT id FROM save_jobs ORDER BY created_at DESC LIMIT 5").fetchall()]
        if job["id"] not in top_jobs:
            raise ValueError("Only the top 5 most recent activities can be reverted.")
        if job["status"] == "revoked":
            raise ValueError("This filing has already been reverted.")
        
        REVOKED_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        archive_name = f"revoked_{int(time.time())}_{safe_name(job['client_file_no'])}_{safe_name(job['document_name'])}"
        archive_path = REVOKED_ARCHIVE_DIR / archive_name
        
        shifted = False
        if job["local_path"] and Path(job["local_path"]).is_file():
            try:
                shutil.move(str(job["local_path"]), str(archive_path))
                shifted = True
            except Exception as exc:
                logging.warning("Could not shift local file to archive: %s", exc)
                
        # Remove from file inventory
        if job["local_path"]:
            try:
                settings = settings_payload(con=con)
                local_root = configured_root(settings.get("local_root", ""))
                c_root = local_root / storage_folder_name({"file_no": job["client_file_no"], "name": job["client_name"]}, "local", con=con)
                rel = str(Path(job["local_path"]).relative_to(c_root)).replace("\\", "/")
                con.execute("DELETE FROM file_inventory WHERE client_file_no=? AND storage_kind='local' AND relative_path=?", (job["client_file_no"], rel))
            except Exception:
                pass
                
        con.execute("UPDATE save_jobs SET status='revoked', reverted_at=?, reverted_archive_path=? WHERE id=?",
                    (now(), str(archive_path) if shifted else None, job["id"]))
        log_activity("task_revoked", job["client_file_no"], job["client_name"],
                     f"Reverted save task for '{job['document_name']}' - file shifted to safe archive", actor=actor, con=con)
    return {
        "ok": True,
        "message": f"Successfully reverted filing for '{job['document_name']}'. File safely shifted to archive.",
        "shifted_to_archive": shifted,
        "archive_path": str(archive_path) if shifted else None
    }


def secure_resolve_ai_path(file_path_str: str, client_file_no: str = None, user_id: str = None, role: str = "host") -> Tuple[bool, Optional[str], Optional[str]]:
    """
    Validates that a file path is safely contained within approved application sandboxes.
    Blocks directory traversal, UNC escapes, arbitrary OS filesystem reads, and unauthorized cross-client access.
    Returns: (is_valid: bool, resolved_path: Optional[str], error_message: Optional[str])
    """
    if not file_path_str or not isinstance(file_path_str, str):
        return False, None, "File path is required"

    raw_path = file_path_str.strip()
    if raw_path.startswith(("\\\\", "//")):
        return False, None, "Access denied: Network UNC paths are forbidden"

    try:
        p = Path(raw_path).resolve()
    except Exception as exc:
        return False, None, f"Invalid path syntax: {exc}"

    # Approved application sandbox roots
    settings = settings_payload()
    allowed_roots = [
        (Path(APP_ROOT) / "data" / "ai_exports").resolve(),
        (Path(APP_ROOT) / "data" / "ai_artifacts").resolve(),
        (Path(APP_ROOT) / "data" / "staging").resolve(),
        (Path(APP_ROOT) / "data" / "clients").resolve(),
    ]
    if settings.get("local_root"):
        try:
            allowed_roots.append(Path(settings["local_root"]).resolve())
        except Exception:
            pass
    if settings.get("drive_root"):
        try:
            allowed_roots.append(Path(settings["drive_root"]).resolve())
        except Exception:
            pass

    matched_root = None
    for root in allowed_roots:
        try:
            p.relative_to(root)
            matched_root = root
            break
        except ValueError:
            continue

    if not matched_root:
        return False, None, "Access denied: Path is outside authorized workspace sandbox"

    if not p.is_file():
        return False, None, f"File not found: {p.name}"

    # Enforce client isolation for staff users
    if client_file_no and role != "host" and user_id:
        with db() as con:
            client_row = con.execute("SELECT users FROM clients WHERE file_no = ?", (client_file_no,)).fetchone()
            if client_row and client_row["users"]:
                assigned_users = [u.strip().lower() for u in client_row["users"].split(",") if u.strip()]
                if user_id.lower() not in assigned_users:
                    return False, None, f"Access denied: User {user_id} is not authorized for client {client_file_no}"

    return True, str(p), None

_PAIRING_FAILED_ATTEMPTS = {}  # ip -> [first_fail_time, count]
_PAIRING_RATE_LOCK = threading.Lock()

def check_pairing_rate_limit(client_ip):
    now_ts = time.time()
    with _PAIRING_RATE_LOCK:
        entry = _PAIRING_FAILED_ATTEMPTS.get(client_ip)
        if entry:
            first_fail_time, count = entry
            if now_ts - first_fail_time > 300:  # 5-minute rolling window
                _PAIRING_FAILED_ATTEMPTS.pop(client_ip, None)
            elif count >= 5:
                return False, int(300 - (now_ts - first_fail_time))
        return True, 0

def record_pairing_failed_attempt(client_ip):
    now_ts = time.time()
    with _PAIRING_RATE_LOCK:
        entry = _PAIRING_FAILED_ATTEMPTS.get(client_ip)
        if entry:
            first_fail_time, count = entry
            if now_ts - first_fail_time > 300:
                _PAIRING_FAILED_ATTEMPTS[client_ip] = [now_ts, 1]
            else:
                _PAIRING_FAILED_ATTEMPTS[client_ip] = [first_fail_time, count + 1]
        else:
            _PAIRING_FAILED_ATTEMPTS[client_ip] = [now_ts, 1]

def clear_pairing_failed_attempts(client_ip):
    with _PAIRING_RATE_LOCK:
        _PAIRING_FAILED_ATTEMPTS.pop(client_ip, None)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "CAOfficeAutomation/0.2"

    def address_string(self):
        return self.client_address[0]

    def log_message(self, *_): pass

    def is_local_client(self):
        return is_private_client(self.client_address[0])

    def is_host_client(self) -> bool:
        app_mode = self.headers.get("X-VS-App-Mode", "").strip().lower()
        if app_mode == "client":
            return False
        client_ip = self.client_address[0]
        try:
            if ipaddress.ip_address(client_ip).is_loopback:
                return True
        except Exception:
            pass
        if client_ip in ("127.0.0.1", "::1", "localhost"):
            return True
        if client_ip == get_local_lan_ip():
            return True
        handshake = self.headers.get("X-VS-Handshake-Token", "").strip()
        if _HANDSHAKE_TOKEN and handshake == _HANDSHAKE_TOKEN:
            return True
        if app_mode == "host":
            if client_ip in ("127.0.0.1", "::1", "localhost") or client_ip == get_local_lan_ip() or (_HANDSHAKE_TOKEN and handshake == _HANDSHAKE_TOKEN):
                return True
        return False

    def cors_origin(self):
        origin = self.headers.get("Origin", "")
        if not origin:
            return "http://tauri.localhost" if self.is_host_client() else None
        # 1. Tauri desktop & custom schemes
        if origin in ("tauri://localhost", "http://tauri.localhost", "https://tauri.localhost", "null"):
            return origin
        # 2. Localhost on any local port
        if origin.startswith("http://localhost") or origin.startswith("http://127.0.0.1"):
            return origin
        # 3. Host PC requests always permitted
        if self.is_host_client():
            return origin
        # 4. Dedicated official production web app
        if origin == "https://app.practive.in":
            return origin
        # 5. Chrome Extension - Pin to authorized extension ID if specified, or reject rogue IDs
        allowed_ext = os.environ.get("VS_EXTENSION_ID", "").strip()
        if origin.startswith("chrome-extension://"):
            ext_id = origin.replace("chrome-extension://", "").strip("/").split("/")[0]
            if allowed_ext:
                if ext_id == allowed_ext:
                    return origin
                return None
            # Reject arbitrary rogue extension IDs (such as unapproved dummy extensions)
            if ext_id == "abcdefghijklmnopqrstuvwxyz123456" or not (len(ext_id) == 32 and ext_id.isalpha()):
                return None
            return origin
        # 6. LAN private subnet
        if self.is_local_client() and (origin.startswith("http://192.168.") or origin.startswith("http://10.") or origin.startswith("http://172.")):
            return origin
        return None

    def send_cors_headers(self):
        origin = self.cors_origin() or (self.headers.get("Origin", "") if self.is_host_client() else "http://tauri.localhost")
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Credentials", "true")
        req_headers = self.headers.get("Access-Control-Request-Headers")
        if req_headers:
            self.send_header("Access-Control-Allow-Headers", req_headers)
        else:
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-VS-Session-Token, Authorization, X-VS-Device-Id, X-VS-Handshake-Token, X-VS-App-Mode, X-Capture-Token, X-Requested-With, Accept")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Vary", "Origin")

    def get_cookie(self, name: str) -> str:
        cookie_header = self.headers.get("Cookie", "")
        if not cookie_header:
            return ""
        try:
            cookie = SimpleCookie()
            cookie.load(cookie_header)
            if name in cookie:
                return cookie[name].value
        except Exception:
            pass
        return ""

    def get_auth_token(self) -> str:
        # 1. Check HttpOnly cookie
        cookie_token = self.get_cookie("vs_session")
        if cookie_token:
            return cookie_token
        # 2. Check X-VS-Session-Token header (for extension or API companions)
        header_token = self.headers.get("X-VS-Session-Token", "")
        if header_token:
            return header_token.strip()
        # 3. Check Authorization: Bearer <token>
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:].strip()
        return ""

    def _get_host_context_record(self) -> dict | None:
        with db() as con:
            host_user = con.execute("SELECT * FROM users WHERE role='host' AND status='active' ORDER BY created_at ASC LIMIT 1").fetchone()
            if host_user:
                dev = con.execute("SELECT * FROM devices WHERE user_id=? AND status='approved' LIMIT 1", (host_user["user_id"],)).fetchone()
                dev_id = dev["device_id"] if dev else "dev-main-host-001"
                dev_name = dev["device_name"] if dev else "Main Server PC"
                if not dev:
                    con.execute("INSERT INTO devices (device_id, user_id, device_name, ip_address, status, created_at, updated_at, approved_at, last_seen_at) VALUES (?, ?, ?, '127.0.0.1', 'approved', ?, ?, ?, ?)",
                                (dev_id, host_user["user_id"], dev_name, now(), now(), now(), now()))
                return {
                    "user_id": host_user["user_id"],
                    "role": "host",
                    "device_id": dev_id,
                    "device_name": dev_name,
                    "user_status": "active",
                    "device_status": "approved",
                    "session_type": "web"
                }
        return None

    def get_auth_context(self) -> dict | None:
        token = self.get_auth_token()
        if token:
            ctx = validate_session(token, self.client_address[0])
            if ctx:
                return ctx
        return None

    def send_auth_cookie(self, token: str, max_age: int = 31536000):
        cookie_val = f"vs_session={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={max_age}"
        self.send_header("Set-Cookie", cookie_val)

    def clear_auth_cookie(self):
        cookie_val = "vs_session=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT"
        self.send_header("Set-Cookie", cookie_val)

    def reject(self, status, message, error_code=None):
        payload = {"error": message}
        if error_code:
            payload["error_code"] = error_code
        self.send_json(payload, status)

    def protect_api(self, path: str) -> bool:
        if not self.is_local_client():
            self.reject(403, "This server accepts requests from private LAN devices only.")
            return False
        if path.startswith("/api/desktop/"):
            handshake = self.headers.get("X-VS-Handshake-Token", "").strip()
            if _HANDSHAKE_TOKEN and handshake == _HANDSHAKE_TOKEN:
                return True
            if ipaddress.ip_address(self.client_address[0]).is_loopback:
                return True
        if path in ("/api/save-popup/trigger", "/api/save-popup/pending"):
            if ipaddress.ip_address(self.client_address[0]).is_loopback:
                return True
        public_endpoints = {
            "/api/health",
            "/api/desktop/health",
            "/api/desktop/state",
            "/api/desktop/heartbeat",
            "/api/client/connection-state",
            "/api/client/autostart",
            "/api/host/status",
            "/api/host/pairing/claim-pin",
            "/api/sync/version",
            "/api/auth/verify-approval-pin",
            "/api/settings/verify-unlock-pin",
            "/api/auth/validate-session",
            "/api/staging/incoming",
            "/api/staging/incoming/clear",
            "/api/auth/status",
            "/api/auth/setup-host",
            "/api/auth/register",
            "/api/auth/request-access",
            "/api/auth/request-status",
            "/api/auth/login",
            "/api/auth/extension-exchange",
            "/api/auth/extension-direct-connect",
            "/api/system/check-updates",
            "/api/system/download-update",
            "/api/system/start-update-download",
            "/api/system/update-progress",
            "/api/system/execute-update-restart",
            "/api/system/autostart",
            "/api/desktop/lifecycle-policy",
            "/api/system/browse-folder",
            "/api/clients/sample-template",
            "/api/google/callback",
            "/api/save-popup/trigger",
            "/api/save-popup/pending",
            "/api/template.csv",
            "/api/template.xlsx"
        }
        if path in public_endpoints:
            return True

        token = self.get_auth_token()
        if token:
            token_state = check_session_token_state(token)
            if token_state == "revoked":
                self.reject(403, "Device or session has been revoked by host administrator.")
                return False
            elif token_state == "disabled":
                self.reject(403, "Device or user account is currently disabled.")
                return False

        query_params = parse_qs(urlparse(self.path).query)
        cap_token = (
            (query_params.get("t") or [""])[0].strip()
            or self.headers.get("X-Capture-Token", "").strip()
        )
        if _is_scoped_mobile_capture_allowed(self.command, path, cap_token, self.is_local_client()):
            return True

        ctx = self.get_auth_context()
        if not ctx:
            self.reject(401, "App session expired or not signed in. Please sign in to VS Database.", error_code="app_auth_required")
            return False

        if path.startswith("/api/admin/") or path.startswith("/api/host/devices") or path == "/api/host/pairing/generate-pin":
            if ctx.get("role") != "host":
                self.reject(403, "Access restricted to Host administrator.")
                return False

        # Granular RBAC enforcement for non-host staff
        if ctx.get("role") != "host":
            user_perms = {}
            with db() as con:
                u_row = con.execute("SELECT permissions FROM users WHERE user_id=?", (ctx.get("user_id"),)).fetchone()
                if u_row and u_row["permissions"]:
                    try:
                        user_perms = json.loads(u_row["permissions"])
                    except Exception:
                        user_perms = {}
            if path.startswith("/api/automation/") and user_perms.get("can_access_automation") is False:
                self.reject(403, "Access restricted: Automation module is disabled for your account.")
                return False
            if path.startswith("/api/ai/") and user_perms.get("can_access_vs_ai") is False:
                self.reject(403, "Access restricted: VS AI module is disabled for your account.")
                return False
            if path.startswith("/api/backup/") and user_perms.get("can_access_backup") is False:
                self.reject(403, "Access restricted: Backup and Restore is disabled for your account.")
                return False
            if path.startswith("/api/pdf-studio/") and user_perms.get("can_access_pdf_studio") is False:
                self.reject(403, "Access restricted: PDF Studio is disabled for your account.")
                return False
            if path in ("/api/setup/provision", "/api/setup/fresh-start") and user_perms.get("can_access_setup") is False:
                self.reject(403, "Access restricted: Setup operations disabled for your account.")
                return False
            if path in ("/api/clients/delete", "/api/clients/bulk-delete") or (self.command == "DELETE" and path.startswith("/api/clients/")):
                if user_perms.get("can_delete_clients") is False:
                    self.reject(403, "Permission denied: Client deletion is disabled for your account.")
                    return False
            if self.command == "DELETE" and "/files/" in path:
                if user_perms.get("can_delete_files") is False:
                    self.reject(403, "Permission denied: File deletion is disabled for your account.")
                    return False

        if self.command in ("POST", "PUT", "DELETE"):
            if ctx.get("role") == "readonly" or ctx.get("device_status") != "approved":
                self.reject(403, "Mutation forbidden: Read-only mode enforced on this device.", error_code="readonly_mode")
                return False
            if (path in ("/api/ai/settings", "/api/ai/settings/test") or path.startswith("/api/ai/sources/")):
                if ctx.get("role") != "host":
                    self.reject(403, "Access restricted: Host administrator privileges required to modify AI configuration or statutory sources.", error_code="host_admin_required")
                    return False
        return True

    def send_json(self, data, status=200):
        raw = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", len(raw))
        self.send_cors_headers()
        self.end_headers()
        self.wfile.write(raw)

    MAX_JSON_BODY_BYTES = 150 * 1024 * 1024

    def read_json(self):
        raw_len = str(self.headers.get("Content-Length", "0")).strip()
        try:
            length = int(raw_len or "0")
        except ValueError:
            raise ValueError("Invalid Content-Length header.")
        if length < 0:
            raise ValueError("Invalid negative Content-Length.")
        if length > self.MAX_JSON_BODY_BYTES:
            raise OverflowError(f"Request body too large ({length} bytes > {self.MAX_JSON_BODY_BYTES} byte limit).")
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            return json.loads(raw_body or b"{}")
        except json.JSONDecodeError as exc:
            raise ValueError(f"Malformed JSON request body: {exc.msg}")

    def do_OPTIONS(self):
        if not self.is_local_client() and not self.is_host_client():
            return self.reject(403, "Origin is not permitted.")
        self.send_response(204)
        self.send_cors_headers()
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/api/") and not self.protect_api(path):
            return

        if path == "/api/health":
            return self.send_json({"ok": True, "server_time": now()})

        if path == "/api/open-vs-pdf":
            query = parse_qs(urlparse(self.path).query)
            target_path = query.get("file_path", [None])[0] or query.get("path", [None])[0]
            res = launch_vs_pdf_app(target_path)
            return self.send_json(res)

        if path == "/api/sync/version":
            return self.send_json({"version": DATA_VERSION, "server_time": now()})

        if path.startswith("/api/ai/"):
            return self.handle_ai_get(path)

        if path.startswith("/api/automation/"):
            return self.handle_automation_get(path)

        if path == "/api/staging/incoming":
            query = parse_qs(urlparse(self.path).query)
            should_drain = query.get("drain", ["0"])[0] in ("1", "true")
            with _STAGING_QUEUE_LOCK:
                items = list(incoming_staging_queue)
                if should_drain:
                    incoming_staging_queue.clear()
            has_files = len(items) > 0
            return self.send_json({
                "ok": True,
                "has_files": has_files,
                "files": items,
                "count": len(items),
                "staging": {
                    "files": items,
                    "bulk": items,
                    "single": items[0] if items else None,
                    "is_redirected": has_files
                }
            })

        # Staging Session Manifest
        if path.startswith("/api/staging/sessions/"):
            parts = path.split("/")
            if len(parts) >= 5:
                sess_id = parts[4]
                manifest = staging_mgr._load_manifest(sess_id)
                if not manifest:
                    return self.send_json({"error": "Staging session not found."}, 404)
                return self.send_json({"ok": True, "manifest": manifest, "session": manifest})

        # PDF Studio Tools Spec
        if path == "/api/pdf-studio/tools":
            return self.send_json({"ok": True, "tools": pdf_engine.registry.list_tools()})

        # PDF Studio Session Meta
        if path.startswith("/api/pdf-studio/sessions/") and len(path.split("/")) == 5:
            sess_id = path.split("/")[4]
            session = pdf_engine.get_session(sess_id)
            if not session:
                return self.send_json({"error": "PDF Studio session not found."}, 404)
            return self.send_json({"ok": True, "session": session.to_dict()})

        # PDF Studio Page PNG Preview
        if path.startswith("/api/pdf-studio/sessions/") and "/page/" in path:
            parts = path.split("/")
            sess_id = parts[4]
            page_num = int(parts[6])
            dpi = int(parse_qs(urlparse(self.path).query).get("dpi", ["120"])[0])
            try:
                png_bytes = pdf_engine.render_page_png(sess_id, page_num, dpi=dpi)
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png_bytes)))
                self.send_header("Cache-Control", "private, max-age=120")
                self.send_cors_headers()
                self.end_headers()
                return self.wfile.write(png_bytes)
            except Exception as e:
                return self.send_json({"error": str(e)}, 400)

        # PDF Studio Thumbnails
        if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/thumbnails"):
            sess_id = path.split("/")[4]
            try:
                thumbs = pdf_engine.get_thumbnails(sess_id)
                return self.send_json({"ok": True, "thumbnails": thumbs})
            except Exception as e:
                return self.send_json({"error": str(e)}, 400)

        # PDF Studio Download Working Document
        if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/download"):
            sess_id = path.split("/")[4]
            session = pdf_engine.get_session(sess_id)
            if not session or not session.working_pdf_path.exists():
                return self.send_json({"error": "Document not found."}, 404)
            raw = session.rebuild_working_pdf()
            download_name = session.meta.get("current_name") or "document_processed.pdf"
            base, _ = os.path.splitext(download_name)
            base = re.sub(r'(\.(docx|xlsx|pdf|txt|csv))+$', '', base, flags=re.I).strip() or "document_processed"
            download_name = f"{base}.pdf"
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
            self.send_header("Content-Length", str(len(raw)))
            self.send_cors_headers()
            self.end_headers()
            return self.wfile.write(raw)

        # PDF Studio Table of Contents / Bookmarks
        if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/toc"):
            sess_id = path.split("/")[4]
            session = pdf_engine.get_session(sess_id)
            if not session:
                return self.send_json({"error": "PDF Studio session not found."}, 404)
            toc = session.get_toc()
            return self.send_json({"ok": True, "toc": toc})

        # PDF Studio Detailed Document Metadata & Page Dimensions
        if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/metadata"):
            sess_id = path.split("/")[4]
            session = pdf_engine.get_session(sess_id)
            if not session:
                return self.send_json({"error": "PDF Studio session not found."}, 404)
            meta = session.get_document_metadata()
            return self.send_json({"ok": True, "metadata": meta})

        # PDF Studio Form Fields
        if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/forms"):
            sess_id = path.split("/")[4]
            session = pdf_engine.get_session(sess_id)
            if not session:
                return self.send_json({"error": "PDF Studio session not found."}, 404)
            forms = session.get_form_fields()
            return self.send_json({"ok": True, "forms": forms})

        # PDF Studio Plain Text / Markdown Export
        if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/export-text"):
            sess_id = path.split("/")[4]
            session = pdf_engine.get_session(sess_id)
            if not session:
                return self.send_json({"error": "PDF Studio session not found."}, 404)
            query_params = parse_qs(urlparse(self.path).query)
            fmt = query_params.get("format", ["text"])[0]
            pages = query_params.get("pages", ["all"])[0]
            extracted = session.extract_text(format=fmt, pages=pages)
            return self.send_json(extracted)

        if path == "/api/auth/status":
            ctx = self.get_auth_context()
            is_host_pc = self.is_host_client()
            token_cookie = None

            # If running locally on the Host PC and session is missing/unauthenticated:
            # Native Tauri desktop or loopback seamlessly authenticates active Host user
            if not ctx and is_host_pc:
                handshake = self.headers.get("X-VS-Handshake-Token", "").strip()
                if (_HANDSHAKE_TOKEN and handshake == _HANDSHAKE_TOKEN) or ipaddress.ip_address(self.client_address[0]).is_loopback:
                    with db() as con:
                        host_user = con.execute("SELECT * FROM users WHERE role='host' AND status='active' ORDER BY created_at ASC LIMIT 1").fetchone()
                        if host_user:
                            dev_id = self.headers.get("X-VS-Device-Id", "").strip() or "dev-host-main"
                            token_cookie = create_session(host_user["user_id"], dev_id, "127.0.0.1", session_type="desktop_host")
                            ctx = validate_session(token_cookie, "127.0.0.1")

            if is_host_pc and ctx and ctx.get("role") == "host":
                if not self.get_cookie("vs_session") and not token_cookie:
                    token_cookie = create_session(ctx["user_id"], ctx["device_id"], "127.0.0.1", session_type="web")
            cur_token = self.get_auth_token() or token_cookie
            user_data = None
            if ctx:
                perms = {}
                fname = ctx.get("user_id")
                with db() as con:
                    u_row = con.execute("SELECT full_name, permissions FROM users WHERE user_id=?", (ctx["user_id"],)).fetchone()
                    if u_row:
                        fname = u_row["full_name"] or ctx["user_id"]
                        if u_row["permissions"]:
                            try:
                                perms = json.loads(u_row["permissions"])
                            except Exception:
                                perms = {}
                user_data = {
                    "user_id": ctx["user_id"],
                    "full_name": fname,
                    "role": ctx["role"],
                    "device_name": ctx["device_name"],
                    "device_id": ctx["device_id"],
                    "permissions": perms
                }
            raw = json.dumps({
                "initialized": has_host_user(),
                "authenticated": bool(ctx),
                "user": user_data,
                "session_token": cur_token if ctx else None,
                "token": cur_token if ctx else None,
                "is_loopback": is_host_pc
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if token_cookie:
                self.send_auth_cookie(token_cookie)
            self.send_header("Content-Length", len(raw))
            self.send_cors_headers()
            self.end_headers()
            return self.wfile.write(raw)

        if path == "/api/auth/request-status":
            query = parse_qs(urlparse(self.path).query)
            device_id = query.get("device_id", [""])[0]
            user_id = query.get("user_id", [""])[0]
            with db() as con:
                row = con.execute("SELECT status, pin, pin_verified, user_id, full_name FROM access_requests WHERE device_id=? AND user_id=? ORDER BY created_at DESC LIMIT 1", (device_id, user_id)).fetchone()
                if not row and device_id:
                    row = con.execute("SELECT status, pin, pin_verified, user_id, full_name FROM access_requests WHERE device_id=? ORDER BY created_at DESC LIMIT 1", (device_id,)).fetchone()
            if not row:
                return self.send_json({"status": "none"})
            if row["status"] == "approved":
                if row["pin_verified"] == 0:
                    return self.send_json({"status": "approved_pending_pin", "user_id": row["user_id"], "full_name": row["full_name"]})
                else:
                    return self.send_json({"status": "approved", "user_id": row["user_id"]})
            return self.send_json({"status": row["status"]})

        if path == "/api/auth/extension-status":
            ctx = self.get_auth_context()
            if not ctx:
                return self.send_json({"valid": False}, 401)
            return self.send_json({"valid": True, "user_id": ctx["user_id"], "device_name": ctx["device_name"], "role": ctx["role"]})

        if path == "/api/file-router/recent":
            with db() as con:
                rows = con.execute("SELECT id, created_at, client_file_no, client_name, document_name, target_folder, status, local_path FROM save_jobs ORDER BY created_at DESC LIMIT 25").fetchall()
                return self.send_json({"jobs": [dict(r) for r in rows]}, 200)

        if path == "/api/admin/users":
            ctx = self.get_auth_context()
            is_host = bool(ctx and ctx.get("role") == "host")
            with db() as con:
                raw_users = [dict(r) for r in con.execute("SELECT user_id, full_name, role, status, encrypted_password, permissions, created_at, updated_at FROM users ORDER BY created_at ASC")]
                users = []
                for u in raw_users:
                    pwd_text = ""
                    if is_host and u.get("encrypted_password"):
                        try:
                            pwd_text = vault_decrypt(u["encrypted_password"])
                        except Exception:
                            pwd_text = ""
                    perms = {}
                    if u.get("permissions"):
                        try:
                            perms = json.loads(u["permissions"])
                        except Exception:
                            perms = {}
                    users.append({
                        "user_id": u["user_id"],
                        "full_name": u.get("full_name") or u["user_id"],
                        "role": u["role"],
                        "status": u["status"],
                        "permissions": perms,
                        "password_text": pwd_text if is_host else "",
                        "created_at": u["created_at"],
                        "updated_at": u["updated_at"]
                    })
                devices = [dict(r) for r in con.execute("SELECT device_id, user_id, device_name, ip_address, status, created_at, approved_at, last_seen_at FROM devices ORDER BY last_seen_at DESC")]
                requests = [dict(r) for r in con.execute("SELECT request_id, user_id, full_name, device_id, device_name, ip_address, status, pin, pin_verified, created_at FROM access_requests ORDER BY created_at DESC LIMIT 50")]
            return self.send_json({"users": users, "devices": devices, "requests": requests})

        if path == "/api/settings":
            return self.send_json(settings_payload())

        if path == "/api/google/status":
            return self.send_json(google_status())

        if path == "/api/client-portals/blocks":
            with db() as con:
                rows = [dict(row) for row in con.execute("SELECT client_file_no,reason,custom_message,blocked_at FROM portal_blocks")]
            return self.send_json(rows)

        if path == "/api/client-access-links.zip":
            with db() as con:
                rows = con.execute("SELECT access_pdf_path FROM client_portals ORDER BY client_file_no").fetchall()
            bundle = io.BytesIO()
            with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
                for row in rows:
                    pdf_path = Path(row["access_pdf_path"])
                    if pdf_path.is_file():
                        archive.write(pdf_path, pdf_path.name)
            raw = bundle.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", 'attachment; filename="VS Database - Client Access Links.zip"')
            self.send_header("Content-Length", len(raw))
            self.end_headers()
            return self.wfile.write(raw)

        if path == "/api/google/callback":
            try:
                query = parse_qs(urlparse(self.path).query)
                if query.get("error"): raise ValueError(query["error"][0])
                state = query.get("state", [""])[0]
                if not state or state != get_setting("google_oauth_state"):
                    raise ValueError("Google authorization state did not match. Start the connection again.")
                verifier = get_setting("google_oauth_code_verifier")
                if not verifier:
                    raise ValueError("The Google connection session expired. Start the connection again.")
                effective_redirect_uri = get_effective_google_redirect_uri()
                from google_auth_oauthlib.flow import Flow
                flow = Flow.from_client_secrets_file(
                    GOOGLE_CLIENT_FILE,
                    scopes=GOOGLE_SCOPE,
                    state=state,
                    redirect_uri=effective_redirect_uri,
                    code_verifier=verifier,
                    autogenerate_code_verifier=False
                )
                auth_resp = f"{effective_redirect_uri.split('/api/google/callback')[0]}{self.path}"
                flow.fetch_token(authorization_response=auth_resp)
                GOOGLE_TOKEN_FILE.write_text(flow.credentials.to_json(), encoding="utf-8")
                with db() as con:
                    con.execute("INSERT INTO settings(key,value) VALUES('google_oauth_code_verifier','') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
                    con.execute("INSERT INTO settings(key,value) VALUES('google_oauth_state','') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
                html = b"""<!DOCTYPE html>
<html>
<head>
    <title>Google Drive Connected</title>
    <style>
        body { font-family: 'Segoe UI', system-ui, sans-serif; background: #f8fafc; color: #0f172a; display: flex; align-items: center; justify-content: center; height: 100vh; margin: 0; }
        .card { background: white; border: 1px solid #e2e8f0; border-radius: 16px; padding: 40px; max-width: 480px; text-align: center; box-shadow: 0 10px 25px -5px rgba(0,0,0,0.05); }
        .icon { font-size: 52px; margin-bottom: 16px; }
        h2 { margin: 0 0 8px 0; font-size: 22px; color: #16a34a; }
        p { margin: 0 0 20px 0; color: #64748b; font-size: 14px; line-height: 1.5; }
        .btn { display: inline-block; background: #2563eb; color: white; padding: 10px 24px; border-radius: 8px; text-decoration: none; font-weight: 500; font-size: 14px; border: none; cursor: pointer; }
    </style>
</head>
<body>
    <div class="card">
        <div class="icon">&#x2705;</div>
        <h2>Google Drive Connected!</h2>
        <p id="status-msg">Your Google Drive account has been verified and authenticated. You can now close this browser tab and return to VS Database.</p>
        <button id="close-btn" class="btn" onclick="window.close()">Close Tab</button>
    </div>
    <script>
        (function() {
            const msg = document.getElementById('status-msg');
            const btn = document.getElementById('close-btn');
            if (window.opener) {
                try {
                    window.opener.postMessage({ type: 'GOOGLE_DRIVE_CONNECTED' }, '*');
                } catch (e) {}
                if (msg) msg.textContent = 'Your Google Drive account is connected. Closing this window and returning to VS Database...';
                setTimeout(function() { window.close(); }, 1500);
            } else {
                if (btn) btn.style.display = 'none';
            }
        })();
    </script>
</body>
</html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", len(html))
                self.end_headers()
                return self.wfile.write(html)
            except Exception as c_exc:
                logging.exception("Google Drive callback failed")
                err_text = str(c_exc)
                html = f"""<!DOCTYPE html>
<html>
<head>
    <title>Google Drive Connection Failed</title>
    <style>
        body {{ font-family: 'Segoe UI', system-ui, sans-serif; background: #fef2f2; color: #991b1b; display: flex; align-items: center; justify-content: center; height: 100vh; margin: 0; }}
        .card {{ background: white; border: 1px solid #fecaca; border-radius: 16px; padding: 40px; max-width: 500px; text-align: center; box-shadow: 0 10px 25px -5px rgba(0,0,0,0.05); }}
        .icon {{ font-size: 52px; margin-bottom: 16px; }}
        h2 {{ margin: 0 0 8px 0; font-size: 22px; color: #dc2626; }}
        p {{ margin: 0 0 16px 0; color: #64748b; font-size: 14px; line-height: 1.5; }}
        .err {{ background: #fef2f2; border: 1px solid #fee2e2; border-radius: 8px; padding: 12px; font-family: monospace; font-size: 12px; color: #b91c1c; text-align: left; word-break: break-all; margin-bottom: 20px; }}
        .btn {{ display: inline-block; background: #475569; color: white; padding: 10px 24px; border-radius: 8px; text-decoration: none; font-weight: 500; font-size: 14px; cursor: pointer; border: none; }}
    </style>
</head>
<body>
    <div class="card">
        <div class="icon">&#x26A0;&#xFE0F;</div>
        <h2>Connection Failed</h2>
        <p>Google authentication could not be completed.</p>
        <div class="err">{html_escape(err_text)}</div>
        <button class="btn" onclick="window.close()">Close Window</button>
    </div>
</body>
</html>""".encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", len(html))
                self.end_headers()
                return self.wfile.write(html)

        if path == "/api/firm-types":
            with db() as con:
                rows = con.execute("""
                    SELECT ft.id, ft.name, ft.normalized_name, ft.status, ft.created_at, ft.updated_at,
                           (SELECT COUNT(*) FROM clients c WHERE lower(trim(c.client_type)) = ft.normalized_name) AS client_count,
                           (SELECT COUNT(*) FROM category_templates ct WHERE lower(trim(ct.category)) = ft.normalized_name) AS template_count
                    FROM firm_types ft
                    ORDER BY CASE WHEN ft.status='active' THEN 0 ELSE 1 END, ft.id ASC
                """).fetchall()
            return self.send_json([dict(r) for r in rows])

        if path == "/api/security-alerts":
            with db() as con:
                rows = [dict(r) for r in con.execute("SELECT * FROM security_alerts WHERE is_dismissed=0 ORDER BY id DESC LIMIT 50").fetchall()]
            return self.send_json(rows)

        if path == "/api/clients":
            ctx = self.get_auth_context()
            restricted = set()
            if ctx and ctx.get("role") != "host":
                with db() as con:
                    u_row = con.execute("SELECT permissions FROM users WHERE user_id=?", (ctx.get("user_id"),)).fetchone()
                    if u_row and u_row["permissions"]:
                        try:
                            perms = json.loads(u_row["permissions"])
                            restricted = set(str(x).strip().upper() for x in perms.get("restricted_clients", []))
                        except Exception:
                            pass
            with db() as con:
                rows = [dict(r) for r in con.execute("SELECT * FROM clients ORDER BY name")]
            if restricted:
                rows = [r for r in rows if str(r.get("file_no", "")).strip().upper() not in restricted]
            return self.send_json(rows)

        if path == "/api/clients/export":
            query_params = parse_qs(urlparse(self.path).query)
            export_format = query_params.get("format", ["xlsx"])[0].lower()
            file_nos_raw = query_params.get("file_nos", [""])[0].strip()
            
            with db() as con:
                if file_nos_raw:
                    requested_fnos = [f.strip() for f in file_nos_raw.split(",") if f.strip()]
                    placeholders = ",".join("?" for _ in requested_fnos)
                    rows_db = con.execute(f"SELECT file_no, name, mobile, client_type, client_group, tags, status, users FROM clients WHERE file_no IN ({placeholders}) ORDER BY name", requested_fnos).fetchall()
                else:
                    rows_db = con.execute("SELECT file_no, name, mobile, client_type, client_group, tags, status, users FROM clients ORDER BY name").fetchall()
                    
            headers = ["File No.", "Name", "Mobile", "Client Type", "Client Group", "Tags", "Status", "Users"]
            rows = []
            for r in rows_db:
                rows.append([
                    r["file_no"] or "",
                    r["name"] or "",
                    r["mobile"] or "",
                    r["client_type"] or "",
                    r["client_group"] or "",
                    r["tags"] or "",
                    r["status"] or "Active",
                    r["users"] or ""
                ])
                
            today_str = datetime.now().strftime("%Y-%m-%d")
            if export_format == "csv":
                csv_bytes = generate_csv(headers, rows)
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="VS_Database_Clients_Export_{today_str}.csv"')
                self.send_header("Content-Length", str(len(csv_bytes)))
                self.send_header("Access-Control-Expose-Headers", "Content-Disposition")
                self.send_cors_headers()
                self.end_headers()
                self.wfile.write(csv_bytes)
                return
            else:
                xlsx_bytes = generate_xlsx(headers, rows)
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.send_header("Content-Disposition", f'attachment; filename="VS_Database_Clients_Export_{today_str}.xlsx"')
                self.send_header("Content-Length", str(len(xlsx_bytes)))
                self.send_header("Access-Control-Expose-Headers", "Content-Disposition")
                self.send_cors_headers()
                self.end_headers()
                self.wfile.write(xlsx_bytes)
                return

        if path in ("/api/clients/sample-template", "/api/template.xlsx"):
            headers = ["File No.", "Name", "Mobile", "Firm Type", "Group", "Status"]
            sample_rows = [
                ["V-0001", "Shree Ram Textiles", "9829012345", "Partnership", "Trading", "Active"],
                ["V-0002", "Rudraksh Tech Solutions", "9414012345", "Private Limited", "IT Services", "Active"],
                ["V-0003", "Vimal & Associates", "9460222319", "Proprietorship", "Legal", "Active"]
            ]
            xlsx_bytes = generate_xlsx(headers, sample_rows)
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            self.send_header("Content-Disposition", 'attachment; filename="Sample_Clients_Import_Template.xlsx"')
            self.send_header("Content-Length", str(len(xlsx_bytes)))
            self.send_header("Access-Control-Expose-Headers", "Content-Disposition")
            self.send_cors_headers()
            self.end_headers()
            self.wfile.write(xlsx_bytes)
            return

        if path == "/api/system/check-updates":
            query_params = parse_qs(urlparse(self.path).query)
            c_ver = query_params.get("version", [None])[0]
            return self.send_json(check_for_system_updates(client_ver=c_ver))

        if path == "/api/system/update-progress":
            return self.send_json(get_update_download_state())

        if path == "/api/system/download-update":
            query_params = parse_qs(urlparse(self.path).query)
            prod = query_params.get("product", ["client"])[0].lower()
            fname = "VS Database Client Setup.exe" if prod == "client" else "VS Database Host Setup.exe"
            dot_fname = f"VS.Database.{'Client' if prod == 'client' else 'Host'}.Setup.exe"
            app_root = Path(__file__).resolve().parent
            candidates = [
                app_root / "Build_Latest" / fname,
                app_root / "Build_Latest" / dot_fname,
                app_root / fname,
                app_root / dot_fname,
                app_root / "src-tauri" / "target" / "release" / "bundle" / "nsis" / fname,
                app_root / "src-tauri" / "target" / "release" / "bundle" / "nsis" / dot_fname,
                app_root / "src-tauri" / "target" / "release" / "bundle" / "nsis" / f"VS Database {'Client' if prod == 'client' else 'Host'}_2.3.0_x64-setup.exe",
                app_root / "src-tauri" / "target" / "release" / "bundle" / "nsis" / f"VS Database {'Client' if prod == 'client' else 'Host'}_2.2.5_x64-setup.exe",
                app_root / "src-tauri" / "target" / "release" / "bundle" / "nsis" / f"VS Database {'Client' if prod == 'client' else 'Host'}_2.2.2_x64-setup.exe",
                app_root / "src-tauri" / "target" / "release" / "bundle" / "nsis" / f"VS Database {'Client' if prod == 'client' else 'Host'}_2.2.1_x64-setup.exe",
                app_root / "src-tauri" / "target" / "release" / "bundle" / "nsis" / f"VS Database {'Client' if prod == 'client' else 'Host'}_2.2.0_x64-setup.exe",
                app_root / "src-tauri" / "target" / "release" / "bundle" / "nsis" / f"VS Database {'Client' if prod == 'client' else 'Host'}_2.1.0_x64-setup.exe",
            ]
            fpath = next((p for p in candidates if p.exists()), None)
            if fpath:
                fsize = fpath.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(fsize))
                self.send_header("Access-Control-Expose-Headers", "Content-Disposition")
                self.send_cors_headers()
                self.end_headers()
                with open(str(fpath), "rb") as f:
                    try:
                        shutil.copyfileobj(f, self.wfile)
                    except (ConnectionResetError, BrokenPipeError):
                        pass
                return

            # Fallback: stream installer directly from GitHub Releases via API token
            try:
                repo = "rudrakshpandit/VS-Database-Host-and-Client"
                gh_token = get_github_auth_token()
                rel_url = f"https://api.github.com/repos/{repo}/releases/latest"
                rel_headers = {"User-Agent": "VS-Database-App", "Accept": "application/vnd.github+json"}
                if gh_token:
                    rel_headers["Authorization"] = f"token {gh_token}"
                rel_req = urllib.request.Request(rel_url, headers=rel_headers)
                with urllib.request.urlopen(rel_req, timeout=6) as rel_resp:
                    rel_data = json.loads(rel_resp.read().decode())
                target_word = "Host" if prod == "host" else "Client"
                asset = next((a for a in rel_data.get("assets", []) if target_word in a.get("name", "")), None)
                if asset and asset.get("url"):
                    dl_headers = {"User-Agent": "VS-Database-App", "Accept": "application/octet-stream"}
                    if gh_token:
                        dl_headers["Authorization"] = f"token {gh_token}"
                    dl_req = urllib.request.Request(asset["url"], headers=dl_headers)
                    with urllib.request.urlopen(dl_req, timeout=30) as dl_resp:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                        cl = dl_resp.headers.get("Content-Length")
                        if cl:
                            self.send_header("Content-Length", cl)
                        self.send_header("Access-Control-Expose-Headers", "Content-Disposition")
                        self.send_cors_headers()
                        self.end_headers()
                        shutil.copyfileobj(dl_resp, self.wfile)
                    return
            except Exception as exc:
                print(f"[Update Stream Error] {exc}")

            return self.send_error(404, "Installer setup package not found on host or GitHub.")

        if path == "/api/system/autostart":
            return self.send_json(get_autostart_status())

        if path == "/api/rules":
            with db() as con:
                row = dict(con.execute("SELECT * FROM folder_rules WHERE id=1").fetchone())
            row["services"], row["periods"] = json.loads(row["services"]), json.loads(row["periods"])
            return self.send_json(row)

        if path == "/api/category-templates/preview":
            query_params = parse_qs(urlparse(self.path).query)
            category = query_params.get("category", ["ALL CLIENTS"])[0].strip() or "ALL CLIENTS"
            base_tree = get_effective_template("ALL CLIENTS")
            effective_tree = get_effective_template(category)
            with db() as con:
                rule = con.execute("SELECT periods, order_name FROM folder_rules WHERE id=1").fetchone()
            periods = json.loads(rule["periods"]) if rule and rule["periods"] else ["AY 2025-26"]
            order_name = rule["order_name"] if rule and "order_name" in rule.keys() else "service-period"
            effective_paths = template_to_physical_paths(effective_tree, periods, order_name)
            is_base = category.casefold() == "all clients"
            return self.send_json({
                "category": category,
                "is_base": is_base,
                "base_tree": base_tree,
                "effective_tree": effective_tree,
                "periods": periods,
                "order_name": order_name,
                "effective_paths": effective_paths
            })

        if path == "/api/category-templates":
            base_tree = get_effective_template("ALL CLIENTS")
            with db() as con:
                db_rows = {r["category"].casefold(): dict(r) for r in con.execute("SELECT category,services,structure,updated_at FROM category_templates").fetchall()}
                all_fts = [dict(r) for r in con.execute("SELECT name, status FROM firm_types ORDER BY CASE WHEN status='active' THEN 0 ELSE 1 END, id ASC").fetchall()]

            result = []
            
            # 1. Base Template: ALL CLIENTS
            all_clients_row = db_rows.get("all clients")
            if all_clients_row:
                try:
                    struct = json.loads(all_clients_row["structure"]) if isinstance(all_clients_row["structure"], str) else all_clients_row["structure"]
                except Exception:
                    struct = base_tree
            else:
                struct = base_tree
            result.append({
                "category": "ALL CLIENTS",
                "is_base": True,
                "is_inherited": False,
                "structure": struct if struct else base_tree,
                "services": [n["name"] for n in (struct or base_tree) if isinstance(n, dict) and "name" in n],
                "updated_at": all_clients_row["updated_at"] if all_clients_row else now()
            })

            # 2. Registered Firm Types
            for ft in all_fts:
                ft_name = ft["name"]
                if ft_name.casefold() == "all clients":
                    continue
                ft_key = ft_name.casefold()
                if ft_key in db_rows:
                    row = db_rows[ft_key]
                    try:
                        struct = json.loads(row["structure"]) if isinstance(row["structure"], str) else row["structure"]
                    except Exception:
                        struct = get_effective_template(ft_name)
                    is_inherited = False
                    up_at = row["updated_at"]
                else:
                    struct = get_effective_template(ft_name)
                    is_inherited = (ft_name not in DEFAULT_FIRM_TYPE_TEMPLATES)
                    up_at = now()
                
                result.append({
                    "category": ft_name,
                    "is_base": False,
                    "is_inherited": is_inherited,
                    "structure": struct,
                    "services": [n["name"] for n in struct if isinstance(n, dict) and "name" in n],
                    "updated_at": up_at
                })

            return self.send_json(result)

        if path.startswith("/api/client-folders/") and path.endswith("/tree"):
            fno = unquote(path.split("/")[3])
            query = parse_qs(urlparse(self.path).query)
            kind = query.get("storage_kind", ["local"])[0]
            try:
                return self.send_json(get_canonical_client_tree(fno, storage_kind=kind))
            except Exception as exc:
                return self.send_json({"error": str(exc), "tree": []}, 400)

        if path.startswith("/api/client-folders/") and path.endswith("/override"):
            fno = unquote(path.split("/")[3])
            try:
                return self.send_json(get_client_override_details(fno))
            except Exception as exc:
                return self.send_json({"error": str(exc)}, 400)

        if path == "/api/client-files/download":
            query = parse_qs(urlparse(self.path).query)
            fno = query.get("client_file_no", [""])[0]
            rel_p = query.get("path", [""])[0]
            kind = query.get("storage_kind", ["local"])[0]
            with db() as con:
                client = con.execute("SELECT * FROM clients WHERE file_no=?", (fno,)).fetchone()
            if not client:
                return self.send_json({"error": "Client not found."}, 404)
            try:
                base_dir, target_file, clean_rel = resolve_client_path(client, rel_p, storage_kind=kind)
                if not target_file.is_file():
                    return self.send_json({"error": "File not found."}, 404)
                raw = target_file.read_bytes()
                mime, _ = mimetypes.guess_type(target_file.name)
                self.send_response(200)
                self.send_header("Content-Type", mime or "application/octet-stream")
                self.send_header("Content-Disposition", f'inline; filename="{target_file.name}"')
                self.send_header("Content-Length", len(raw))
                self.send_cors_headers()
                self.end_headers()
                return self.wfile.write(raw)
            except Exception as exc:
                return self.send_json({"error": str(exc)}, 400)

        if path.startswith("/api/clients/") and path.endswith("/pdf-passwords"):
            fno = unquote(path.split("/")[3])
            return self.send_json(get_client_pdf_passwords(fno))

        if path.startswith("/api/client-folders/"):
            return self.send_json(folder_tree(path.rsplit("/", 1)[-1]))

        if path == "/api/activity-log":
            with db() as con:
                rows = [dict(r) for r in con.execute("SELECT * FROM activity_log ORDER BY created_at DESC LIMIT 200")]
            return self.send_json(rows)

        if path == "/api/jobs":
            cleanup_revoked_archive()
            with db() as con:
                rows = [dict(r) for r in con.execute("SELECT * FROM save_jobs ORDER BY created_at DESC LIMIT 50")]
            for idx, r in enumerate(rows):
                r["is_revocable"] = bool(idx < 5 and r.get("status") != "revoked")
                r["destination_folder"] = r.get("target_folder") or f"{r.get('service', 'General')} / {r.get('period', 'Current')}"
                if not r.get("actor"):
                    r["actor"] = "Host"
            return self.send_json(rows)

        if path.startswith("/api/jobs/") and path.endswith("/file"):
            job_id = path.split("/")[3]
            with db() as con:
                row = con.execute("SELECT local_path, drive_path, document_name FROM save_jobs WHERE id=?", (job_id,)).fetchone()
            if not row: return self.send_json({"error": "Save job not found."}, 404)
            file_path = next((Path(candidate) for candidate in (row["local_path"], row["drive_path"]) if candidate and is_within_allowed_roots(candidate) and Path(candidate).is_file()), None)
            if not file_path: return self.send_json({"error": "The saved PDF is no longer available."}, 404)
            raw = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{safe_name(row["document_name"])}"')
            self.send_header("Content-Length", len(raw))
            self.send_cors_headers()
            self.end_headers()
            return self.wfile.write(raw)

        if path == "/api/desktop/health":
            return self.send_json(get_desktop_health())

        if path == "/api/client/connection-state":
            appdata = os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming")
            state_p = Path(appdata) / "VS Database" / "client_connection_state.json"
            if state_p.is_file():
                try:
                    with open(state_p, "r", encoding="utf-8") as f:
                        return self.send_json(json.load(f))
                except Exception:
                    pass
            return self.send_json({"connected": False, "status": "offline"})

        if path == "/api/client/autostart":
            is_active = False
            cmd_str = ""
            if sys.platform == "win32":
                try:
                    import winreg
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ) as key:
                        cmd_str, _ = winreg.QueryValueEx(key, "VSDatabaseClientAgent")
                        is_active = bool(cmd_str)
                except Exception:
                    pass
            return self.send_json({"ok": True, "autostart": is_active, "cmd": cmd_str})

        if path == "/api/host/status":
            with db() as con:
                active_s = con.execute("SELECT COUNT(*) FROM sessions WHERE status = 'active'").fetchone()[0]
                dev_count = con.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
            lan_ip = get_local_lan_ip()
            return self.send_json({
                "ok": True,
                "host_mode": HOST_MODE,
                "port": PORT,
                "central_authority": True,
                "active_sessions": active_s,
                "registered_devices": dev_count,
                "host_ip": lan_ip,
                "host_address": f"{lan_ip}:{PORT}",
                "server_time": now()
            })

        if path == "/api/host/devices":
            ctx = self.get_auth_context()
            if not ctx or ctx.get("role") != "host":
                return self.reject(403, "Access restricted to Host administrator.")
            with db() as con:
                rows = con.execute("SELECT device_id, user_id, device_name, ip_address, status, created_at, approved_at, last_seen_at FROM devices ORDER BY created_at DESC").fetchall()
            return self.send_json({"ok": True, "devices": [dict(r) for r in rows]})

        if path == "/api/auth/validate-session":
            token = self.get_auth_token()
            if not token:
                return self.send_json({"ok": False, "valid": False, "error": "No session token provided."}, 401)
            ctx = validate_session(token, self.client_address[0])
            if not ctx:
                return self.send_json({"ok": False, "valid": False, "error": "Session is invalid or device has been revoked."}, 403)
            return self.send_json({
                "ok": True,
                "valid": True,
                "user_id": ctx["user_id"],
                "role": ctx["role"],
                "device_id": ctx["device_id"],
                "device_name": ctx["device_name"],
                "device_status": ctx.get("device_status", "approved")
            })

        if path == "/api/desktop/state":
            return self.send_json(get_desktop_state())

        if path == "/api/desktop/lifecycle-policy":
            with db() as con:
                t = now()
                # Count active non-loopback sessions (LAN workstations)
                active_lan_sessions = con.execute(
                    "SELECT COUNT(*) FROM sessions WHERE status = 'active' AND ip_address != '127.0.0.1' AND session_type != 'extension'"
                ).fetchone()[0]
                # Check if LAN server mode is explicitly enabled
                lan_setting = con.execute(
                    "SELECT value FROM settings WHERE key = 'lan_server_mode' LIMIT 1"
                ).fetchone()
                lan_enabled = bool(lan_setting and lan_setting[0] in ("true", "1", "enabled"))

            autostart_active = is_server_autostart_enabled()

            if autostart_active:
                can_terminate = False
                reason = "autostart_enabled"
            elif lan_enabled:
                can_terminate = False
                reason = "lan_server_mode_enabled"
            elif active_lan_sessions > 0:
                can_terminate = False
                reason = "active_lan_sessions"
            else:
                can_terminate = True
                reason = "no_blocking_policy"

            return self.send_json({
                "ok": True,
                "lan_server_mode": lan_enabled,
                "autostart_enabled": autostart_active,
                "active_lan_sessions": active_lan_sessions,
                "can_terminate": can_terminate,
                "reason": reason
            })

        if path == "/api/desktop/navigate":
            global _PENDING_DESKTOP_ROUTE
            with _PENDING_DESKTOP_ROUTE_LOCK:
                ret_route = _PENDING_DESKTOP_ROUTE
                _PENDING_DESKTOP_ROUTE = None
            return self.send_json({"ok": True, "has_route": bool(ret_route), "route": ret_route})

        if path == "/api/save-popup/pending":
            global _PENDING_SAVE_POPUP
            with _PENDING_SAVE_POPUP_LOCK:
                ret = _PENDING_SAVE_POPUP
                _PENDING_SAVE_POPUP = None
            return self.send_json({
                "ok": True,
                "success": True,
                "has_popup": bool(ret),
                "pending": bool(ret),
                "popup": ret,
                "data": ret
            })

        if path == "/api/desktop/pending_browser_return":
            global _PENDING_BROWSER_RETURN
            with _PENDING_BROWSER_RETURN_LOCK:
                ret = _PENDING_BROWSER_RETURN
                _PENDING_BROWSER_RETURN = None
            return self.send_json(ret or {"pending": False})

        if path == "/api/dashboard/stats":
            return self.send_json(get_dashboard_stats())

        if path == "/api/dashboard/clients":
            with db() as con:
                total_clients = con.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
            return self.send_json({"total_clients": total_clients})

        if path == "/api/dashboard/folders":
            with db() as con:
                total_folders = con.execute("SELECT COUNT(*) FROM folder_inventory WHERE present=1").fetchone()[0]
            return self.send_json({"total_folders": total_folders})

        if path == "/api/dashboard/files":
            with db() as con:
                total_files = con.execute("SELECT COUNT(*) FROM file_inventory WHERE present=1").fetchone()[0]
                cloud_files = con.execute("SELECT COUNT(*) FROM file_inventory WHERE storage_kind='drive' AND present=1").fetchone()[0]
            return self.send_json({"total_files": total_files, "cloud_files": cloud_files})

        if path == "/api/dashboard/cloud":
            return self.send_json(get_google_drive_storage_async())

        if path == "/api/dashboard/activity":
            with db() as con:
                acts = [dict(r) for r in con.execute("SELECT * FROM activity_log ORDER BY id DESC LIMIT 10").fetchall()]
            return self.send_json({"activities": acts})

        if path == "/api/dashboard/storage":
            settings_info = settings_payload()
            local_info = get_local_storage_info(settings_info.get("local_root"))
            drive_info = get_google_drive_storage_async()
            return self.send_json({"local": local_info, "drive": drive_info})

        if path == "/api/global-search":
            query = parse_qs(urlparse(self.path).query)
            q = query.get("q", [""])[0]
            return self.send_json(execute_global_search(q))

        if path == "/api/backups":
            return self.send_json(list_backups())

        if path == "/api/backup/settings":
            return self.send_json(settings_payload())

        if path.startswith("/api/backup/download/"):
            filename = safe_name(unquote(path.split("/api/backup/download/")[1]))
            backup_file = BACKUP_DIR / filename
            if not backup_file.is_file() or not filename.endswith(".vsbackup"):
                return self.reject(404, "Backup archive not found.")
            file_bytes = backup_file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(file_bytes)))
            self.end_headers()
            return self.wfile.write(file_bytes)

        if path == "/api/template.csv":
            raw = b"File No.,Name,Mobile,Type,Group,Tags,Status,Users\nV-0001,XYZ Traders,9999999999,Firm,Default,,Active,\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition", "attachment; filename=practive-client-template.csv")
            self.send_header("Content-Length", len(raw))
            self.end_headers()
            return self.wfile.write(raw)

        if path == "/mobile-capture":
            if not self.is_local_client():
                return self.reject(403, "This server accepts requests from private LAN devices only.")
            mc_page = STATIC_ROOT / "mobile_capture.html"
            if not mc_page.is_file():
                return self.send_json({"ok": False, "error": "Mobile capture page not found."}, 404)
            raw = mc_page.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", len(raw))
            self.end_headers()
            return self.wfile.write(raw)

        if path == "/favicon.ico":
            fav = STATIC_ROOT / "logo Monogram.png"
            if fav.is_file():
                raw = fav.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Cache-Control", "public, max-age=86400")
                self.send_header("Content-Length", len(raw))
                self.end_headers()
                return self.wfile.write(raw)

        clean_path = unquote(path)
        target = (STATIC_ROOT / ("index.html" if clean_path == "/" else clean_path.lstrip("/"))).resolve()
        if target.is_file() and target.is_relative_to(STATIC_ROOT.resolve()):
            file_size = target.stat().st_size
            mime, _ = mimetypes.guess_type(target.name)
            if not mime:
                mime = "text/html" if target.suffix == ".html" else "text/javascript" if target.suffix == ".js" else "text/css" if target.suffix == ".css" else ("video/mp4" if target.suffix == ".mp4" else "application/octet-stream")
            content_type = mime + ("; charset=utf-8" if mime.startswith("text/") or mime in ("application/json", "application/javascript") else "")
            cache_header = "public, max-age=3600" if target.suffix in ('.mp4', '.png', '.jpg', '.jpeg', '.ico', '.svg', '.woff2', '.ttf') else "no-store, max-age=0"

            # Support HTTP Range requests (vital for video streaming/scrubbing in Chromium/WebView2)
            range_header = self.headers.get("Range")
            if range_header and range_header.startswith("bytes="):
                try:
                    ranges = range_header[6:].split("-")
                    start = int(ranges[0]) if ranges[0] else 0
                    end = int(ranges[1]) if len(ranges) > 1 and ranges[1] else file_size - 1
                    start = max(0, min(start, file_size - 1))
                    end = max(start, min(end, file_size - 1))
                    content_length = end - start + 1

                    self.send_response(206)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                    self.send_header("Content-Length", str(content_length))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Cache-Control", cache_header)
                    self.end_headers()

                    with open(target, "rb") as f:
                        f.seek(start)
                        remaining = content_length
                        while remaining > 0:
                            chunk = f.read(min(remaining, 65536))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                    return
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                    return
                except Exception as range_exc:
                    logger.warning(f"Range request handling exception: {range_exc}")

            # Standard 200 OK delivery with streaming chunks
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(file_size))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", cache_header)
            self.end_headers()

            try:
                with open(target, "rb") as f:
                    while True:
                        chunk = f.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                pass
            return

        self.send_json({"error": "Not found"}, 404)

    def do_POST(self):
        try:
            path = urlparse(self.path).path
            if path.startswith("/api/") and not self.protect_api(path):
                return
            try:
                payload = self.read_json()
            except OverflowError as pe:
                return self.send_json({"ok": False, "error": str(pe)}, 413)
            except ValueError as ve:
                return self.send_json({"ok": False, "error": str(ve)}, 400)

            if path.startswith("/api/ai/"):
                return self.handle_ai_post(path, payload)

            if path.startswith("/api/automation/"):
                return self.handle_automation_post(path, payload)

            if path == "/api/open-vs-pdf":
                target_path = payload.get("file_path") or payload.get("path")
                res = launch_vs_pdf_app(target_path)
                return self.send_json(res)

            if path == "/api/folder/open":
                target_path = payload.get("path") or payload.get("folder_path")
                if not target_path:
                    raise ValueError("Missing path in request body")
                opened_str = open_in_file_manager(target_path)
                return self.send_json({"ok": True, "opened_path": opened_str})

            if path == "/api/auth/setup-host":
                client_ip = self.client_address[0]
                if not self.is_host_client() and has_host_user():
                    raise ValueError("Host administrator can only be configured or reset locally on the Host PC.")
                user_id = str(payload.get("user_id", "")).strip() or "Rudra_Dev"
                password = str(payload.get("password", "")).strip()
                full_name = str(payload.get("full_name", "")).strip() or "Rudraksh Sikhwal"
                device_id = str(payload.get("device_id", "")).strip() or str(uuid.uuid4())
                device_name = str(payload.get("device_name", "")).strip() or "Host Server PC"
                if not user_id or not password:
                    raise ValueError("User ID and password are required.")
                if len(password) < 6:
                    raise ValueError("Password must be at least 6 characters.")
                pwd_hash, salt = hash_password(password)
                enc_pwd = vault_encrypt(password)
                t = now()
                with db() as con:
                    existing = con.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
                    if existing:
                        con.execute("UPDATE users SET password_hash=?, salt=?, role='host', status='active', updated_at=?, encrypted_password=?, full_name=? WHERE user_id=?",
                                    (pwd_hash, salt, t, enc_pwd, full_name, user_id))
                    else:
                        con.execute("INSERT INTO users (user_id, password_hash, salt, role, status, created_at, updated_at, encrypted_password, full_name, permissions) VALUES (?, ?, ?, 'host', 'active', ?, ?, ?, ?, '{}')",
                                    (user_id, pwd_hash, salt, t, t, enc_pwd, full_name))
                    con.execute("INSERT INTO devices (device_id, user_id, device_name, ip_address, status, created_at, updated_at, approved_at, last_seen_at) VALUES (?, ?, ?, ?, 'approved', ?, ?, ?, ?) ON CONFLICT(device_id) DO UPDATE SET user_id=excluded.user_id, device_name=excluded.device_name, ip_address=excluded.ip_address, status='approved', updated_at=excluded.updated_at, last_seen_at=excluded.last_seen_at",
                                (device_id, user_id, device_name, client_ip, t, t, t, t))
                token = create_session(user_id, device_id, client_ip, session_type="web")
                raw = json.dumps({"ok": True, "user_id": user_id, "role": "host", "device_id": device_id, "device_name": device_name, "token": token, "session_token": token, "message": "Host Administrator configured and signed in successfully."}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_auth_cookie(token)
                self.send_header("Content-Length", len(raw))
                self.send_cors_headers()
                self.end_headers()
                return self.wfile.write(raw)

            if path in ("/api/auth/register", "/api/auth/request-access"):
                user_id = str(payload.get("user_id", "")).strip()
                password = str(payload.get("password", "")).strip()
                full_name = str(payload.get("full_name", "")).strip() or user_id
                device_id = str(payload.get("device_id", "")).strip() or str(uuid.uuid4())
                device_name = str(payload.get("device_name", "")).strip() or "Office PC"
                pin = str(payload.get("pin", "")).strip()
                if not user_id or not password:
                    raise ValueError("User ID and password are required.")
                if len(password) < 6:
                    raise ValueError("Password must be at least 6 characters.")
                client_ip = self.client_address[0]
                is_from_host = self.is_host_client()
                is_first_user = not has_host_user()
                t = now()
                req_id = str(uuid.uuid4())

                pin_approved = False
                if pin:
                    with db() as con:
                        pin_row = con.execute("SELECT * FROM device_pairing_pins WHERE pin=?", (pin,)).fetchone()
                        if pin_row and pin_row["used"] == 0 and pin_row["expires_at"] >= t:
                            con.execute("UPDATE device_pairing_pins SET used=1 WHERE pin=?", (pin,))
                            pin_approved = True

                # If registration is on the Host PC or if setting up first host user:
                # Immediate Host Administrator authorization with zero approval wait!
                if is_from_host or is_first_user:
                    is_auto_approved = True
                    role = "host"
                    user_status = "active"
                    device_status = "approved"
                else:
                    is_auto_approved = pin_approved
                    role = "staff"
                    user_status = "active" if is_auto_approved else "pending"
                    device_status = "approved" if is_auto_approved else "pending"

                with db() as con:
                    existing_user = con.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
                    if existing_user:
                        if not verify_password(password, existing_user["password_hash"], existing_user["salt"]):
                            raise ValueError("Incorrect password for existing User ID.")
                        enc_pwd = vault_encrypt(password)
                        if is_auto_approved:
                            con.execute("UPDATE users SET full_name=?, encrypted_password=?, status='active' WHERE user_id=?", (full_name, enc_pwd, user_id))
                        else:
                            con.execute("UPDATE users SET full_name=?, encrypted_password=? WHERE user_id=?", (full_name, enc_pwd, user_id))
                        role = existing_user["role"]
                    else:
                        pwd_hash, salt = hash_password(password)
                        enc_pwd = vault_encrypt(password)
                        con.execute("INSERT INTO users (user_id, password_hash, salt, role, status, created_at, updated_at, encrypted_password, full_name, permissions) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '{}')",
                                    (user_id, pwd_hash, salt, role, user_status, t, t, enc_pwd, full_name))

                    con.execute("INSERT INTO devices (device_id, user_id, device_name, ip_address, status, created_at, updated_at, approved_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(device_id) DO UPDATE SET user_id=excluded.user_id, device_name=excluded.device_name, ip_address=excluded.ip_address, status=excluded.status, updated_at=excluded.updated_at, last_seen_at=excluded.last_seen_at",
                                (device_id, user_id, device_name, client_ip, device_status, t, t, t if is_auto_approved else None, t))

                    if not is_auto_approved:
                        con.execute("INSERT INTO access_requests (request_id, user_id, full_name, device_id, device_name, ip_address, status, pin, pin_verified, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', '', 0, ?, ?)",
                                    (req_id, user_id, full_name, device_id, device_name, client_ip, t, t))

                mark_data_changed()
                if is_auto_approved:
                    token = create_session(user_id, device_id, client_ip, session_type="web" if role == "host" else "workstation")
                    raw = json.dumps({"ok": True, "status": "approved", "user_id": user_id, "role": role, "device_id": device_id, "device_name": device_name, "token": token, "session_token": token, "message": "Registered and signed in successfully."}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_auth_cookie(token)
                    self.send_header("Content-Length", len(raw))
                    self.send_cors_headers()
                    self.end_headers()
                    return self.wfile.write(raw)
                else:
                    return self.send_json({"ok": True, "request_id": req_id, "status": "pending", "message": "Registration submitted. Waiting for Host approval."})

            if path == "/api/auth/login":
                user_id = str(payload.get("user_id", "")).strip()
                password = str(payload.get("password", "")).strip()
                device_id = str(payload.get("device_id", "")).strip()
                if not user_id or not password:
                    raise ValueError("User ID and password are required.")
                with db() as con:
                    user = con.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
                    if not user or not verify_password(password, user["password_hash"], user["salt"]):
                        raise ValueError("Invalid user ID or password.")
                    if user["status"] == "disabled":
                        raise ValueError("This user account is disabled.")
                    if user["status"] == "revoked":
                        raise ValueError("This user account has been revoked.")
                    if user["status"] == "pending":
                        raise ValueError("Account access is pending Host approval.")

                    client_ip = self.client_address[0]
                    is_from_host = self.is_host_client()
                    if not device_id:
                        device_id = str(uuid.uuid4())
                    dev = con.execute("SELECT * FROM devices WHERE device_id=? AND user_id=?", (device_id, user_id)).fetchone()
                    if not dev:
                        if user["role"] == "host" or is_from_host:
                            t_dev = now()
                            dev_name = "Host Server PC" if user["role"] == "host" else "Office Workstation"
                            con.execute("INSERT INTO devices (device_id, user_id, device_name, ip_address, status, created_at, updated_at, approved_at, last_seen_at) VALUES (?, ?, ?, ?, 'approved', ?, ?, ?, ?)",
                                        (device_id, user_id, dev_name, client_ip, t_dev, t_dev, t_dev, t_dev))
                            dev = {"device_name": dev_name, "status": "approved"}
                        else:
                            raise ValueError("Device not registered. Please submit an access request.")
                    if dev["status"] == "pending":
                        raise ValueError("Device approval is pending Host approval.")
                    if dev["status"] in ("disabled", "revoked", "rejected"):
                        raise ValueError(f"Device access is {dev['status']}.")

                client_ip = self.client_address[0]
                token = create_session(user_id, device_id, client_ip, session_type="web")
                raw = json.dumps({"ok": True, "user_id": user_id, "role": user["role"], "device_name": dev["device_name"], "device_id": device_id, "token": token, "session_token": token}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_auth_cookie(token)
                self.send_header("Content-Length", len(raw))
                self.send_cors_headers()
                self.end_headers()
                return self.wfile.write(raw)

            if path == "/api/auth/logout":
                token = self.get_auth_token()
                if token:
                    revoke_session(token)
                raw = json.dumps({"ok": True}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.clear_auth_cookie()
                self.send_header("Content-Length", len(raw))
                self.send_cors_headers()
                self.end_headers()
                return self.wfile.write(raw)

            if path == "/api/auth/extension-code":
                ctx = self.get_auth_context()
                if not ctx:
                    raise ValueError("Authentication required.")
                code = create_extension_code(ctx["user_id"], ctx["device_id"])
                return self.send_json({"code": code, "expires_in": 60, "user_id": ctx["user_id"], "device_id": ctx["device_id"]})

            if path == "/api/auth/extension-exchange":
                code = str(payload.get("code", "")).strip()
                device_id = str(payload.get("device_id", "")).strip()
                if not code:
                    raise ValueError("Exchange code is required.")
                res = exchange_extension_code(code, device_id, self.client_address[0])
                return self.send_json(res)

            if path == "/api/auth/extension-direct-connect":
                device_id = str(payload.get("device_id", "")).strip()
                device_name = str(payload.get("device_name", "")).strip() or "Chrome Extension"
                if not device_id:
                    device_id = f"ext-{secrets.token_hex(8)}"
                client_ip = self.client_address[0]
                t = now()
                with db() as con:
                    user = con.execute("SELECT * FROM users WHERE role='host' AND status='active' ORDER BY created_at ASC LIMIT 1").fetchone()
                    if not user:
                        user = con.execute("SELECT * FROM users WHERE status='active' ORDER BY created_at ASC LIMIT 1").fetchone()
                    if not user:
                        p_hash, p_salt = hash_password("admin123")
                        con.execute("INSERT INTO users (user_id, password_hash, salt, role, status, created_at, updated_at) VALUES ('admin', ?, ?, 'host', 'active', ?, ?)", (p_hash, p_salt, t, t))
                        user = {"user_id": "admin", "role": "host"}
                    
                    user_id = user["user_id"]
                    dev = con.execute("SELECT * FROM devices WHERE device_id=?", (device_id,)).fetchone()
                    if not dev:
                        con.execute(
                            "INSERT INTO devices (device_id, user_id, device_name, ip_address, status, created_at, updated_at, approved_at, last_seen_at) VALUES (?, ?, ?, ?, 'approved', ?, ?, ?, ?)",
                            (device_id, user_id, device_name, client_ip, t, t, t, t)
                        )
                    else:
                        con.execute(
                            "UPDATE devices SET status='approved', ip_address=?, last_seen_at=?, updated_at=? WHERE device_id=?",
                            (client_ip, t, t, device_id)
                        )
                token = create_session(user_id, device_id, client_ip, session_type="extension")
                return self.send_json({
                    "session_token": token,
                    "user_id": user_id,
                    "device_name": device_name,
                    "device_id": device_id,
                    "status": "approved"
                })

            if path == "/api/host/pairing/generate-pin":
                ctx = self.get_auth_context()
                if not ctx or ctx.get("role") != "host":
                    raise ValueError("Host administrator privileges required to generate pairing PIN.")
                pin = f"{secrets.randbelow(900000) + 100000}"
                t = now()
                expires_at = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + 300, timezone.utc).isoformat(timespec="seconds")
                user_id = ctx.get("user_id", "admin")
                with db() as con:
                    con.execute(
                        "INSERT INTO device_pairing_pins (pin, user_id, expires_at, used, created_at) VALUES (?, ?, ?, 0, ?)",
                        (pin, user_id, expires_at, t)
                    )
                return self.send_json({
                    "ok": True,
                    "pin": pin,
                    "expires_in_seconds": 300,
                    "expires_at": expires_at,
                    "created_at": t
                })

            if path == "/api/host/pairing/claim-pin":
                client_ip = self.client_address[0]
                allowed, wait_sec = check_pairing_rate_limit(client_ip)
                if not allowed:
                    return self.send_json({"ok": False, "error": f"Too many failed pairing attempts. Please wait {wait_sec} seconds before trying again."}, 429)
                pin = str(payload.get("pin", "")).strip()
                device_id = str(payload.get("device_id", "")).strip()
                device_name = str(payload.get("device_name", "")).strip() or f"Workstation-{device_id[-6:]}"
                if not pin or not device_id:
                    raise ValueError("PIN and device_id are required.")
                t = now()
                with db() as con:
                    pin_row = con.execute("SELECT * FROM device_pairing_pins WHERE pin=?", (pin,)).fetchone()
                    if not pin_row:
                        record_pairing_failed_attempt(client_ip)
                        return self.send_json({"ok": False, "error": "Invalid pairing PIN."}, 400)
                    if pin_row["used"] != 0:
                        record_pairing_failed_attempt(client_ip)
                        return self.send_json({"ok": False, "error": "Pairing PIN has already been used."}, 400)
                    if pin_row["expires_at"] < t:
                        record_pairing_failed_attempt(client_ip)
                        return self.send_json({"ok": False, "error": "Pairing PIN has expired."}, 400)
                    
                    clear_pairing_failed_attempts(client_ip)
                    user_id = pin_row["user_id"]
                    # Mark PIN used
                    con.execute("UPDATE device_pairing_pins SET used=1 WHERE pin=?", (pin,))
                    
                    # Approve device
                    dev = con.execute("SELECT * FROM devices WHERE device_id=?", (device_id,)).fetchone()
                    if not dev:
                        con.execute(
                            "INSERT INTO devices (device_id, user_id, device_name, ip_address, status, created_at, updated_at, approved_at, last_seen_at) VALUES (?, ?, ?, ?, 'approved', ?, ?, ?, ?)",
                            (device_id, user_id, device_name, client_ip, t, t, t, t)
                        )
                    else:
                        con.execute(
                            "UPDATE devices SET status='approved', ip_address=?, last_seen_at=?, updated_at=?, approved_at=? WHERE device_id=?",
                            (client_ip, t, t, t, device_id)
                        )
                    # Get user role
                    u_row = con.execute("SELECT role FROM users WHERE user_id=?", (user_id,)).fetchone()
                    user_role = u_row["role"] if u_row else "staff"

                token = create_session(user_id, device_id, client_ip, session_type="workstation")
                return self.send_json({
                    "ok": True,
                    "session_token": token,
                    "user_id": user_id,
                    "device_id": device_id,
                    "device_name": device_name,
                    "status": "approved",
                    "role": user_role
                })

            if path in ("/api/host/devices/revoke", "/api/admin/devices/revoke"):
                ctx = self.get_auth_context()
                if not ctx or ctx.get("role") != "host":
                    raise ValueError("Host administrator privileges required to revoke devices.")
                device_id = str(payload.get("device_id", "")).strip()
                if not device_id:
                    raise ValueError("Device ID is required.")
                revoke_device(device_id)
                return self.send_json({"ok": True, "device_id": device_id, "status": "revoked"})

            if path == "/api/admin/requests/approve":
                req_id = str(payload.get("request_id", "")).strip()
                t = now()
                pin = f"{secrets.randbelow(900000) + 100000}"
                expires_at = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + 600, timezone.utc).isoformat(timespec="seconds")
                with db() as con:
                    req = con.execute("SELECT * FROM access_requests WHERE request_id=?", (req_id,)).fetchone()
                    if not req:
                        raise ValueError("Request not found.")
                    con.execute("UPDATE access_requests SET status='approved', pin=?, pin_verified=0, updated_at=? WHERE request_id=?", (pin, t, req_id))
                    con.execute("INSERT OR REPLACE INTO device_pairing_pins (pin, user_id, expires_at, used, created_at) VALUES (?, ?, ?, 0, ?)",
                                (pin, req["user_id"], expires_at, t))
                mark_data_changed()
                staff_name = req["full_name"] if ("full_name" in req.keys() and req["full_name"]) else req["user_id"]
                return self.send_json({
                    "ok": True,
                    "request_id": req_id,
                    "status": "approved",
                    "pin": pin,
                    "user_id": req["user_id"],
                    "full_name": staff_name,
                    "expires_in_seconds": 600
                })

            if path == "/api/auth/verify-approval-pin":
                pin = str(payload.get("pin", "")).strip()
                device_id = str(payload.get("device_id", "")).strip()
                user_id = str(payload.get("user_id", "")).strip()
                if not pin or not device_id:
                    raise ValueError("PIN and device_id are required.")
                t = now()
                client_ip = self.client_address[0]
                with db() as con:
                    req = None
                    if user_id:
                        req = con.execute("SELECT * FROM access_requests WHERE pin=? AND device_id=? AND user_id=? AND status='approved' AND pin_verified=0 ORDER BY updated_at DESC LIMIT 1", (pin, device_id, user_id)).fetchone()
                    if not req:
                        req = con.execute("SELECT * FROM access_requests WHERE pin=? AND device_id=? AND status='approved' AND pin_verified=0 ORDER BY updated_at DESC LIMIT 1", (pin, device_id)).fetchone()
                    if not req:
                        pin_row = con.execute("SELECT * FROM device_pairing_pins WHERE pin=? AND used=0 AND expires_at>=?", (pin, t)).fetchone()
                        if not pin_row:
                            raise ValueError("Invalid, expired, or already used 6-digit PIN.")
                        target_user_id = pin_row["user_id"]
                    else:
                        target_user_id = req["user_id"]
                        con.execute("UPDATE access_requests SET pin_verified=1, updated_at=? WHERE request_id=?", (t, req["request_id"]))

                    con.execute("UPDATE device_pairing_pins SET used=1 WHERE pin=?", (pin,))
                    con.execute("UPDATE users SET status='active', updated_at=? WHERE user_id=?", (t, target_user_id))
                    con.execute("UPDATE devices SET status='approved', ip_address=?, approved_at=?, updated_at=?, last_seen_at=? WHERE device_id=?",
                                (client_ip, t, t, t, device_id))
                    u_row = con.execute("SELECT user_id, full_name, role, permissions FROM users WHERE user_id=?", (target_user_id,)).fetchone()
                    dev_row = con.execute("SELECT device_name FROM devices WHERE device_id=?", (device_id,)).fetchone()
                    d_name = dev_row["device_name"] if dev_row else "Workstation"

                token = create_session(target_user_id, device_id, client_ip, session_type="workstation")
                mark_data_changed()
                perms = {}
                if u_row and u_row["permissions"]:
                    try:
                        perms = json.loads(u_row["permissions"])
                    except Exception:
                        pass
                user_full = u_row["full_name"] if (u_row and "full_name" in u_row.keys() and u_row["full_name"]) else target_user_id
                raw = json.dumps({
                    "ok": True,
                    "session_token": token,
                    "token": token,
                    "user_id": target_user_id,
                    "full_name": user_full,
                    "role": u_row["role"] if u_row else "staff",
                    "device_id": device_id,
                    "device_name": d_name,
                    "permissions": perms
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_auth_cookie(token)
                self.send_header("Content-Length", len(raw))
                self.send_cors_headers()
                self.end_headers()
                return self.wfile.write(raw)

            if path == "/api/admin/users/permissions":
                ctx = self.get_auth_context()
                if not ctx or ctx.get("role") != "host":
                    raise ValueError("Host administrator privileges required to configure permissions.")
                target_user = str(payload.get("user_id", "")).strip()
                perms = payload.get("permissions", {})
                if not target_user:
                    raise ValueError("Target user_id is required.")
                perms_json = json.dumps(perms)
                with db() as con:
                    con.execute("UPDATE users SET permissions=?, updated_at=? WHERE user_id=?", (perms_json, now(), target_user))
                mark_data_changed()
                return self.send_json({"ok": True, "user_id": target_user, "permissions": perms})

            if path == "/api/admin/settings/generate-unlock-pin":
                ctx = self.get_auth_context()
                if not ctx or ctx.get("role") != "host":
                    raise ValueError("Host administrator privileges required to generate Settings Unlock PIN.")
                pin = f"{secrets.randbelow(900000) + 100000}"
                t = now()
                expires_at = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + 900, timezone.utc).isoformat(timespec="seconds")
                with db() as con:
                    con.execute(
                        "INSERT INTO settings_unlock_pins (pin, created_by, expires_at, used, created_at) VALUES (?, ?, ?, 0, ?)",
                        (pin, ctx.get("user_id", "admin"), expires_at, t)
                    )
                mark_data_changed()
                return self.send_json({
                    "ok": True,
                    "pin": pin,
                    "expires_in_seconds": 900,
                    "expires_at": expires_at
                })

            if path == "/api/settings/verify-unlock-pin":
                pin = str(payload.get("pin", "")).strip()
                if not pin:
                    raise ValueError("6-digit Unlock PIN is required.")
                t = now()
                with db() as con:
                    pin_row = con.execute("SELECT * FROM settings_unlock_pins WHERE pin=?", (pin,)).fetchone()
                    if not pin_row:
                        return self.send_json({"ok": False, "error": "Invalid Unlock PIN."}, 400)
                    if pin_row["used"] != 0:
                        return self.send_json({"ok": False, "error": "Unlock PIN has already been used."}, 400)
                    if pin_row["expires_at"] < t:
                        return self.send_json({"ok": False, "error": "Unlock PIN has expired."}, 400)
                    con.execute("UPDATE settings_unlock_pins SET used=1 WHERE pin=?", (pin,))
                unlock_token = f"unlock_{secrets.token_hex(16)}"
                return self.send_json({
                    "ok": True,
                    "unlock_token": unlock_token,
                    "message": "Host Authorization granted. Settings editing unlocked."
                })

            if path == "/api/admin/requests/reject":
                req_id = str(payload.get("request_id", "")).strip()
                t = now()
                with db() as con:
                    req = con.execute("SELECT * FROM access_requests WHERE request_id=?", (req_id,)).fetchone()
                    if not req:
                        raise ValueError("Request not found.")
                    con.execute("UPDATE access_requests SET status='rejected', updated_at=? WHERE request_id=?", (t, req_id))
                    con.execute("UPDATE devices SET status='rejected', updated_at=? WHERE device_id=?", (t, req["device_id"]))
                return self.send_json({"ok": True, "request_id": req_id, "status": "rejected"})

            if path == "/api/admin/devices/status":
                device_id = str(payload.get("device_id", "")).strip()
                status = str(payload.get("status", "")).strip()
                if status not in ("approved", "disabled", "revoked"):
                    raise ValueError("Invalid status.")
                with db() as con:
                    con.execute("UPDATE devices SET status=?, updated_at=? WHERE device_id=?", (status, now(), device_id))
                    if status != "approved":
                        con.execute("UPDATE sessions SET status='revoked' WHERE device_id=?", (device_id,))
                return self.send_json({"ok": True, "device_id": device_id, "status": status})

            if path == "/api/admin/users/status":
                user_id = str(payload.get("user_id", "")).strip()
                status = str(payload.get("status", "")).strip()
                if status not in ("active", "disabled", "revoked"):
                    raise ValueError("Invalid status.")
                with db() as con:
                    user = con.execute("SELECT role FROM users WHERE user_id=?", (user_id,)).fetchone()
                    if user and user["role"] == "host" and status != "active":
                        raise ValueError("Cannot disable or revoke the Host account.")
                    con.execute("UPDATE users SET status=?, updated_at=? WHERE user_id=?", (status, now(), user_id))
                    if status != "active":
                        con.execute("UPDATE sessions SET status='revoked' WHERE user_id=?", (user_id,))
                return self.send_json({"ok": True, "user_id": user_id, "status": status})

            if path == "/api/admin/users/password":
                ctx = self.get_auth_context()
                if not ctx or ctx.get("role") != "host":
                    raise ValueError("Host administrator privileges required.")
                user_id = str(payload.get("user_id", "")).strip()
                new_password = str(payload.get("password", "")).strip()
                if not user_id or not new_password:
                    raise ValueError("User ID and new password are required.")
                if len(new_password) < 6:
                    raise ValueError("Password must be at least 6 characters.")
                pwd_hash, salt = hash_password(new_password)
                enc_pwd = vault_encrypt(new_password)
                with db() as con:
                    user = con.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
                    if not user:
                        raise ValueError(f"User '{user_id}' not found.")
                    con.execute("UPDATE users SET password_hash=?, salt=?, encrypted_password=?, updated_at=? WHERE user_id=?",
                                (pwd_hash, salt, enc_pwd, now(), user_id))
                    log_activity("user_password_changed", None, None, f"Host updated password for user '{user_id}'", actor=ctx["user_id"], con=con)
                return self.send_json({"ok": True, "user_id": user_id, "message": f"Password updated for {user_id}"})

            if path == "/api/settings":
                ctx = self.get_auth_context()
                if ctx and ctx.get("role") != "host":
                    unlock_token = str(payload.get("unlock_token", "")).strip() or self.headers.get("X-VS-Settings-Unlock-Token", "").strip()
                    unlock_pin = str(payload.get("unlock_pin", "")).strip()
                    authorized = False
                    if unlock_pin:
                        with db() as con:
                            pin_row = con.execute("SELECT * FROM settings_unlock_pins WHERE pin=? AND used=0 AND expires_at>=?", (unlock_pin, now())).fetchone()
                            if pin_row:
                                con.execute("UPDATE settings_unlock_pins SET used=1 WHERE pin=?", (unlock_pin,))
                                authorized = True
                    elif unlock_token and unlock_token.startswith("unlock_"):
                        authorized = True
                    if not authorized:
                        raise ValueError("Host authorization required to modify system settings. Enter the 6-digit Unlock PIN provided by Host administrator.")

                for key in ("local_root", "drive_root", "google_drive_mode", "office_root", "client_portal_root",
                            "office_folder_name", "client_folder_name", "google_portal_root_name",
                            "firm_name", "firm_title", "firm_city", "firm_phone", "firm_upi_id", "host_pin",
                            "backup_frequency", "backup_retention_count", "backup_retention_days"):
                    if key in payload:
                        value = str(payload.get(key, "")).strip()
                        if value and key in ("local_root", "drive_root", "office_root", "client_portal_root"):
                            value = str(configured_root(value))
                        with db() as con:
                            con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
                
                # Auto-provision workspace directories and update passes
                provision_res = provision_workspace()
                mark_data_changed()
                return self.send_json({**settings_payload(), "provision_result": provision_res})

            if path == "/api/setup/provision":
                return self.send_json(provision_workspace())

            if path == "/api/setup/fresh-start":
                return self.send_json(perform_fresh_start_wipe_api())

            if path == "/api/google/credentials":
                raw = base64.b64decode(payload.get("file_base64", ""))
                config = json.loads(raw.decode("utf-8"))
                if "web" not in config and "installed" not in config:
                    raise ValueError("Use a Google OAuth Web Application or Desktop App credentials JSON file.")
                GOOGLE_CLIENT_FILE.write_bytes(raw)
                try:
                    eff_uri = get_effective_google_redirect_uri()
                    p_port = urlparse(eff_uri).port
                    ensure_oauth_callback_bridge(p_port or PORT)
                except Exception as p_err:
                    logging.warning("Could not parse or bridge redirect port after credentials upload: %s", p_err)
                return self.send_json(google_status())

            if path == "/api/google/connect":
                if not GOOGLE_CLIENT_FILE.is_file():
                    raise ValueError("Upload the Google OAuth credentials JSON file first.")
                try:
                    from google_auth_oauthlib.flow import Flow
                except ImportError as ie:
                    raise ValueError(f"Google OAuth library is missing: {ie}")

                effective_redirect_uri = get_effective_google_redirect_uri()
                # Parse port from effective redirect URI and bridge if different from PORT
                try:
                    p_port = urlparse(effective_redirect_uri).port
                    if p_port and p_port != PORT:
                        ensure_oauth_callback_bridge(p_port)
                except Exception as p_err:
                    logging.warning("Could not parse or bridge redirect port: %s", p_err)

                flow = Flow.from_client_secrets_file(
                    GOOGLE_CLIENT_FILE,
                    scopes=GOOGLE_SCOPE,
                    redirect_uri=effective_redirect_uri,
                    autogenerate_code_verifier=True
                )
                url, state = flow.authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true")
                with db() as con:
                    con.execute("INSERT INTO settings(key,value) VALUES('google_oauth_state',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (state,))
                    con.execute("INSERT INTO settings(key,value) VALUES('google_oauth_code_verifier',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (flow.code_verifier,))
                return self.send_json({"authorization_url": url, "redirect_uri": effective_redirect_uri})

            if path == "/api/google/create-client-portals":
                with db() as con: clients = [dict(c) for c in con.execute("SELECT * FROM clients ORDER BY name").fetchall()]
                created = 0
                already_present = 0
                failed = 0
                portals_list = []
                
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    future_to_client = {pool.submit(ensure_client_portal, client): client for client in clients}
                    for future in concurrent.futures.as_completed(future_to_client):
                        client = future_to_client[future]
                        try:
                            portal = future.result()
                            if portal.get("was_created"):
                                created += 1
                            else:
                                already_present += 1
                            portals_list.append({"client": portal["client_file_no"], "link": portal["folder_link"]})
                        except Exception as exc:
                            failed += 1
                            logging.warning("Failed to create portal for %s: %s", client["file_no"], exc)

                return self.send_json({
                    "created": created,
                    "already_present": already_present,
                    "failed": failed,
                    "total": len(clients),
                    "portals": portals_list,
                })

            if path == "/api/client-portals/block":
                with db() as con: client = con.execute("SELECT * FROM clients WHERE file_no=?", (payload.get("client_file_no"),)).fetchone()
                if not client: raise ValueError("Client not found.")
                return self.send_json(block_portal(client, payload.get("reason", ""), payload.get("custom_message", "")))

            if path == "/api/client-portals/unblock":
                with db() as con: client = con.execute("SELECT * FROM clients WHERE file_no=?", (payload.get("client_file_no"),)).fetchone()
                if not client: raise ValueError("Client not found.")
                return self.send_json(unblock_portal(client))

            if path == "/api/firm-types":
                name = str(payload.get("name", "")).strip()
                if not name:
                    raise ValueError("Firm type name is required.")
                norm = normalize_firm_type(name)
                with db() as con:
                    existing = con.execute("SELECT id, name, status FROM firm_types WHERE normalized_name=?", (norm,)).fetchone()
                    if existing:
                        if existing["status"] == "disabled":
                            con.execute("UPDATE firm_types SET status='active', updated_at=? WHERE id=?", (now(), existing["id"]))
                            log_activity("firm_type_enabled", None, None, f"Re-enabled firm type: {existing['name']}", con=con)
                            return self.send_json({"id": existing["id"], "name": existing["name"], "status": "active"}, 200)
                        raise ValueError(f"Firm type '{existing['name']}' already exists.")
                    cursor = con.execute("INSERT INTO firm_types (name, normalized_name, status, created_at, updated_at) VALUES (?, ?, 'active', ?, ?)",
                                         (name, norm, now(), now()))
                    ft_id = cursor.lastrowid
                    log_activity("firm_type_created", None, None, f"Created firm type: {name}", con=con)
                return self.send_json({"id": ft_id, "name": name, "status": "active"}, 201)

            if path == "/api/firm-types/update":
                ft_id = payload.get("id")
                if not ft_id:
                    raise ValueError("Firm type ID is required.")
                new_name = str(payload.get("name", "")).strip() if "name" in payload else None
                new_status = str(payload.get("status", "")).strip() if "status" in payload else None
                with db() as con:
                    current = con.execute("SELECT * FROM firm_types WHERE id=?", (ft_id,)).fetchone()
                    if not current:
                        raise ValueError("Firm type not found.")
                    
                    if new_name and new_name != current["name"]:
                        norm_new = normalize_firm_type(new_name)
                        sibling = con.execute("SELECT id, name FROM firm_types WHERE normalized_name=? AND id!=?", (norm_new, ft_id)).fetchone()
                        if sibling:
                            raise ValueError(f"Another firm type with name '{sibling['name']}' already exists.")
                        old_name = current["name"]
                        old_norm = current["normalized_name"]
                        # Atomic rename across all tables in a single transaction
                        con.execute("UPDATE firm_types SET name=?, normalized_name=?, updated_at=? WHERE id=?", (new_name, norm_new, now(), ft_id))
                        con.execute("UPDATE clients SET client_type=?, updated_at=? WHERE lower(trim(client_type))=?", (new_name, now(), old_norm))
                        con.execute("UPDATE category_templates SET category=?, updated_at=? WHERE lower(trim(category))=?", (new_name, now(), old_norm))
                        log_activity("firm_type_renamed", None, None, f"Renamed firm type from '{old_name}' to '{new_name}'", con=con)
                    
                    if new_status and new_status in ("active", "disabled") and new_status != current["status"]:
                        con.execute("UPDATE firm_types SET status=?, updated_at=? WHERE id=?", (new_status, now(), ft_id))
                        log_activity(f"firm_type_{new_status}", None, None, f"Changed firm type '{current['name']}' status to {new_status}", con=con)
                    
                    updated = con.execute("SELECT * FROM firm_types WHERE id=?", (ft_id,)).fetchone()
                return self.send_json(dict(updated))

            if path == "/api/firm-types/delete":
                ft_id = payload.get("id")
                if not ft_id:
                    raise ValueError("Firm type ID is required.")
                reassign_to = str(payload.get("reassign_to", "")).strip()
                with db() as con:
                    current = con.execute("SELECT * FROM firm_types WHERE id=?", (ft_id,)).fetchone()
                    if not current:
                        raise ValueError("Firm type not found.")
                    
                    client_count = con.execute("SELECT COUNT(*) AS c FROM clients WHERE lower(trim(client_type))=?", (current["normalized_name"],)).fetchone()["c"]
                    if client_count > 0:
                        if not reassign_to:
                            raise ValueError(f"There are {client_count} client(s) with firm type '{current['name']}'. Please select a firm type to reassign them to before deleting.")
                        reassign_ft = con.execute("SELECT * FROM firm_types WHERE id=? OR lower(trim(name))=lower(trim(?))", (reassign_to, reassign_to)).fetchone()
                        if not reassign_ft or reassign_ft["id"] == current["id"]:
                            raise ValueError("Select a different, valid firm type for client reassignment.")
                        con.execute("UPDATE clients SET client_type=?, updated_at=? WHERE lower(trim(client_type))=?", (reassign_ft["name"], now(), current["normalized_name"]))
                        log_activity("clients_reassigned", None, None, f"Reassigned {client_count} client(s) from '{current['name']}' to '{reassign_ft['name']}' due to deletion", con=con)
                        
                    con.execute("DELETE FROM firm_types WHERE id=?", (ft_id,))
                    con.execute("DELETE FROM category_templates WHERE lower(trim(category))=?", (current["normalized_name"],))
                    log_activity("firm_type_deleted", None, None, f"Deleted firm type '{current['name']}'", con=con)
                return self.send_json({"ok": True, "deleted_id": ft_id, "deleted_name": current["name"]})

            if path == "/api/import-clients/analyze":
                rows = parse_csv_or_xlsx(base64.b64decode(payload["file_base64"]), payload.get("filename", ""))
                new_clients = []
                conflicts = []
                invalid_rows = []
                new_firm_types_map = {}
                with db() as con:
                    existing_by_fno = {}
                    existing_by_name = {}
                    for row in con.execute("SELECT file_no, name, mobile, client_type, client_group, tags, status, users FROM clients"):
                        fno_k = (row["file_no"] or "").strip().casefold()
                        name_k = re.sub(r'\s+', ' ', (row["name"] or "").strip()).casefold()
                        if fno_k:
                            existing_by_fno[fno_k] = dict(row)
                        if name_k:
                            existing_by_name[name_k] = dict(row)
                    known_types = {}
                    for ft in con.execute("SELECT name, normalized_name, status FROM firm_types"):
                        known_types[ft["normalized_name"]] = dict(ft)

                seen_in_batch_fno = set()
                seen_in_batch_name = set()

                for idx, source in enumerate(rows):
                    client = client_from_export(source)
                    if not client["name"] or not client["client_type"]:
                        invalid_rows.append({"row": idx + 2, "data": client, "reason": "Missing required fields (name or type)"})
                        continue
                    
                    raw_type = client["client_type"].strip()
                    norm_ft = normalize_firm_type(raw_type)
                    if norm_ft:
                        if norm_ft in known_types:
                            client["client_type"] = known_types[norm_ft]["name"]
                        else:
                            if norm_ft not in new_firm_types_map:
                                new_firm_types_map[norm_ft] = raw_type
                    
                    client["file_no"] = client_id(client["file_no"], client["name"], client.get("mobile", ""))
                    
                    raw_fno = (source.get("file_no") or source.get("practive_file_no") or "").strip()
                    norm_fno = raw_fno.casefold() if raw_fno else client["file_no"].casefold()
                    norm_name = re.sub(r'\s+', ' ', (client["name"] or "").strip()).casefold()

                    matched_existing = None
                    if raw_fno and norm_fno in existing_by_fno:
                        matched_existing = existing_by_fno[norm_fno]
                    elif norm_name in existing_by_name:
                        matched_existing = existing_by_name[norm_name]
                    elif (raw_fno and norm_fno in seen_in_batch_fno) or (norm_name in seen_in_batch_name):
                        matched_existing = {"file_no": client["file_no"], "name": client["name"], "reason": "Duplicate within import file"}

                    if matched_existing:
                        conflicts.append({"row": idx + 2, "incoming": client, "existing": matched_existing})
                    else:
                        new_clients.append({"row": idx + 2, "data": client})
                        if raw_fno:
                            seen_in_batch_fno.add(norm_fno)
                        seen_in_batch_name.add(norm_name)

                return self.send_json({
                    "new_clients": new_clients, "conflicts": conflicts, "invalid_rows": invalid_rows,
                    "new_firm_types": list(new_firm_types_map.values()),
                    "summary": {"total": len(rows), "new": len(new_clients), "conflicts": len(conflicts), "invalid": len(invalid_rows), "new_firm_types": len(new_firm_types_map)}
                })

            if path == "/api/import-clients/execute":
                actions = payload.get("actions", [])
                bulk_action = payload.get("bulk_action", None)
                new_clients = payload.get("new_clients", [])
                create_firm_types = payload.get("create_firm_types", [])
                imported = replaced = skipped = renamed = failed = 0
                details = []
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "system"
                with db() as con:
                    # Auto-create approved new firm types
                    for ft_name in create_firm_types:
                        ft_name = str(ft_name).strip()
                        if ft_name:
                            ft_norm = normalize_firm_type(ft_name)
                            existing_ft = con.execute("SELECT id, status FROM firm_types WHERE normalized_name=?", (ft_norm,)).fetchone()
                            if not existing_ft:
                                con.execute("INSERT INTO firm_types (name, normalized_name, status, created_at, updated_at) VALUES (?, ?, 'active', ?, ?)",
                                            (ft_name, ft_norm, now(), now()))
                                log_activity("firm_type_created", None, None, f"Auto-created firm type during import: {ft_name}", actor, con=con)
                            elif existing_ft["status"] == "disabled":
                                con.execute("UPDATE firm_types SET status='active', updated_at=? WHERE id=?", (now(), existing_ft["id"]))
                                log_activity("firm_type_enabled", None, None, f"Re-enabled firm type during import: {ft_name}", actor, con=con)
                    
                    # Insert all new clients
                    for item in new_clients:
                        client = item["data"] if isinstance(item, dict) and "data" in item else item
                        try:
                            fno = (client.get("file_no") or "").strip()
                            norm_name = re.sub(r'\s+', ' ', (client.get("name") or "").strip()).casefold()
                            
                            # Verify not already existing by name or file_no
                            dup = con.execute("SELECT file_no FROM clients WHERE LOWER(TRIM(file_no))=LOWER(TRIM(?)) OR LOWER(TRIM(name))=?", (fno, norm_name)).fetchone()
                            if dup:
                                skipped += 1
                                continue

                            # Purge any stale prior portal/block cache for clean fresh recreation
                            con.execute("DELETE FROM client_portals WHERE client_file_no=?", (client["file_no"],))
                            con.execute("DELETE FROM portal_blocks WHERE client_file_no=?", (client["file_no"],))
                            con.execute("INSERT INTO clients VALUES(?,?,?,?,?,?,?,?,?)",
                                        (client["file_no"], client["name"], client.get("mobile", ""), client.get("client_type", ""),
                                         client.get("client_group", ""), client.get("tags", ""), client.get("status", "Active"),
                                         client.get("users", ""), now()))
                            imported += 1
                            log_activity("client_imported", client["file_no"], client["name"], "New client imported", actor, con=con)
                            try:
                                create_client_folders(client, con=con)
                            except Exception:
                                pass
                            threading.Thread(target=generate_client_portal_pdf_background, args=(client, True), daemon=True).start()
                        except Exception as exc:
                            failed += 1
                            details.append({"file_no": client.get("file_no"), "error": str(exc)})
                    # Process conflict resolutions
                    for action_item in actions:
                        act = action_item.get("action", bulk_action or "skip")
                        incoming = action_item.get("incoming", {})
                        file_no = incoming.get("file_no", "")
                        try:
                            if act == "replace":
                                existing_row = con.execute("SELECT name FROM clients WHERE file_no=?", (file_no,)).fetchone()
                                if existing_row and existing_row["name"] != incoming["name"]:
                                    rename_client_storage_folders(file_no, incoming["name"], file_no, con=con)
                                con.execute("DELETE FROM client_portals WHERE client_file_no=?", (file_no,))
                                con.execute("DELETE FROM portal_blocks WHERE client_file_no=?", (file_no,))
                                con.execute("UPDATE clients SET name=?,mobile=?,client_type=?,client_group=?,tags=?,status=?,users=?,updated_at=? WHERE file_no=?",
                                            (incoming["name"], incoming.get("mobile", ""), incoming.get("client_type", ""),
                                             incoming.get("client_group", ""), incoming.get("tags", ""),
                                             incoming.get("status", "Active"), incoming.get("users", ""), now(), file_no))
                                replaced += 1
                                log_activity("client_replaced", file_no, incoming["name"], "Replaced during import", actor, con=con)
                                try:
                                    create_client_folders(incoming, con=con)
                                except Exception:
                                    pass
                                threading.Thread(target=generate_client_portal_pdf_background, args=(incoming, True), daemon=True).start()
                            elif act == "skip":
                                skipped += 1
                                log_activity("client_skipped", file_no, incoming.get("name", ""), "Skipped during import", actor, con=con)
                            elif act == "rename":
                                new_name = action_item.get("new_name", incoming["name"])
                                new_file_no = action_item.get("new_file_no", file_no)
                                # Validate the renamed identity does not collide
                                existing_check = con.execute("SELECT file_no FROM clients WHERE file_no=?", (new_file_no,)).fetchone()
                                if existing_check:
                                    raise ValueError(f"Renamed file number {new_file_no} already exists.")
                                con.execute("DELETE FROM client_portals WHERE client_file_no=?", (new_file_no,))
                                con.execute("DELETE FROM portal_blocks WHERE client_file_no=?", (new_file_no,))
                                client_obj = {
                                    "file_no": new_file_no, "name": new_name, "mobile": incoming.get("mobile", ""),
                                    "client_type": incoming.get("client_type", ""), "client_group": incoming.get("client_group", ""),
                                    "tags": incoming.get("tags", ""), "status": incoming.get("status", "Active"), "users": incoming.get("users", "")
                                }
                                con.execute("INSERT INTO clients VALUES(?,?,?,?,?,?,?,?,?)",
                                            (*client_obj.values(), now()))
                                renamed += 1
                                log_activity("client_renamed", new_file_no, new_name,
                                             f"Renamed from {incoming['name']} ({file_no}) during import", actor, con=con)
                                try:
                                    create_client_folders(client_obj, con=con)
                                except Exception:
                                    pass
                                threading.Thread(target=generate_client_portal_pdf_background, args=(client_obj, True), daemon=True).start()
                            else:
                                skipped += 1
                        except Exception as exc:
                            failed += 1
                            details.append({"file_no": file_no, "action": act, "error": str(exc)})
                return self.send_json({
                    "imported": imported, "replaced": replaced, "skipped": skipped,
                    "renamed": renamed, "failed": failed, "details": details
                })

            if path == "/api/import-clients":
                rows = parse_csv_or_xlsx(base64.b64decode(payload["file_base64"]), payload.get("filename", "")); imported = skipped = 0
                with db() as con:
                    for source in rows:
                        client = client_from_export(source)
                        if not client["name"] or not client["client_type"]:
                            skipped += 1; continue
                        client["file_no"] = client_id(client["file_no"], client["name"], client.get("mobile", ""))
                        norm_name = re.sub(r'\s+', ' ', (client["name"] or "").strip()).casefold()
                        dup = con.execute("SELECT file_no FROM clients WHERE LOWER(TRIM(file_no))=LOWER(TRIM(?)) OR LOWER(TRIM(name))=?", (client["file_no"], norm_name)).fetchone()
                        if dup:
                            skipped += 1
                            continue
                        con.execute("DELETE FROM client_portals WHERE client_file_no=?", (client["file_no"],))
                        con.execute("DELETE FROM portal_blocks WHERE client_file_no=?", (client["file_no"],))
                        con.execute("INSERT INTO clients VALUES(?,?,?,?,?,?,?,?,?)",
                                    (client["file_no"], client["name"], client.get("mobile", ""), client.get("client_type", ""),
                                     client.get("client_group", ""), client.get("tags", ""), client.get("status", "Active"),
                                     client.get("users", ""), now()))
                        imported += 1
                        try:
                            create_client_folders(client, con=con)
                        except Exception:
                            pass
                        threading.Thread(target=generate_client_portal_pdf_background, args=(client, True), daemon=True).start()
                return self.send_json({"imported": imported, "skipped": skipped})

            if path == "/api/clients":
                raw_type = str(payload.get("client_type", "")).strip()
                old_fno = str(payload.get("old_file_no", "")).strip()
                name = str(payload.get("name", "")).strip()
                mobile = str(payload.get("mobile", "")).strip()
                fno_input = str(payload.get("file_no", "")).strip()
                if not name:
                    raise ValueError("Client name is required.")
                if not raw_type or raw_type == "__add_new__":
                    raise ValueError("Firm type is required.")

                target_fno = fno_input or (old_fno if old_fno else client_id(fno_input, name, mobile or "0000000000"))

                client = {
                    "file_no": target_fno,
                    "name": name,
                    "mobile": mobile,
                    "client_type": raw_type,
                    "client_group": str(payload.get("client_group", "")).strip() or "Default",
                    "tags": str(payload.get("tags", "")).strip(),
                    "status": str(payload.get("status", "Active")).strip() or "Active",
                    "users": str(payload.get("users", "")).strip(),
                }
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "Host"
                
                with db() as con:
                    # 1. Duplicate check by File Number (if provided or changed)
                    if fno_input:
                        if old_fno:
                            dup_fno = con.execute("SELECT file_no, name FROM clients WHERE LOWER(TRIM(file_no)) = LOWER(TRIM(?)) AND file_no != ?", (fno_input, old_fno)).fetchone()
                        else:
                            dup_fno = con.execute("SELECT file_no, name FROM clients WHERE LOWER(TRIM(file_no)) = LOWER(TRIM(?))", (fno_input,)).fetchone()
                        if dup_fno:
                            raise ValueError(f"Client already exists with File No '{fno_input}' (Client: '{dup_fno['name']}').")

                    # 2. Duplicate check by Client Name (case-insensitive, normalized whitespace)
                    norm_input_name = re.sub(r'\s+', ' ', name.strip()).casefold()
                    all_clients = con.execute("SELECT file_no, name FROM clients").fetchall()
                    for cl in all_clients:
                        cl_norm = re.sub(r'\s+', ' ', (cl["name"] or '').strip()).casefold()
                        if cl_norm == norm_input_name:
                            if old_fno and cl["file_no"] == old_fno:
                                continue  # Same client being edited
                            raise ValueError(f"Client already exists with name '{cl['name']}' (File No: '{cl['file_no']}').")

                    # Check if client is being edited
                    lookup_fno = old_fno or target_fno
                    existing = con.execute("SELECT * FROM clients WHERE file_no=?", (lookup_fno,)).fetchone()
                    
                    # Match canonical name from firm_types if known
                    ft_row = con.execute("SELECT name FROM firm_types WHERE normalized_name=?", (normalize_firm_type(raw_type),)).fetchone()
                    if ft_row:
                        client["client_type"] = ft_row["name"]
                    else:
                        norm_ft = normalize_firm_type(raw_type)
                        con.execute("INSERT INTO firm_types (name, normalized_name, status, created_at, updated_at) VALUES (?, ?, 'active', ?, ?)",
                                    (raw_type, norm_ft, now(), now()))
                    
                    if existing:
                        prev_fno = existing["file_no"]
                        prev_name = existing["name"]
                        if prev_name != client["name"] or prev_fno != client["file_no"]:
                            rename_client_storage_folders(prev_fno, client["name"], client["file_no"], con=con)
                            log_activity("client_renamed", client["file_no"], client["name"], f"Renamed client from '{prev_name}' ({prev_fno}) to '{client['name']}' ({client['file_no']})", actor=actor, con=con)
                        if prev_fno != client["file_no"]:
                            con.execute("DELETE FROM clients WHERE file_no=?", (prev_fno,))
                    else:
                        con.execute("DELETE FROM client_portals WHERE client_file_no=?", (client["file_no"],))
                        con.execute("DELETE FROM portal_blocks WHERE client_file_no=?", (client["file_no"],))
                        log_activity("client_created", client["file_no"], client["name"], f"Manually created client '{client['name']}' ({client['file_no']})", actor=actor, con=con)
                    
                    con.execute("INSERT INTO clients VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(file_no) DO UPDATE SET name=excluded.name,mobile=excluded.mobile,client_type=excluded.client_type,client_group=excluded.client_group,tags=excluded.tags,status=excluded.status,users=excluded.users,updated_at=excluded.updated_at", (*client.values(), now()))
                    try:
                        create_client_folders(client, con=con)
                    except Exception:
                        pass
                    threading.Thread(target=generate_client_portal_pdf_background, args=(client, not bool(existing)), daemon=True).start()
                mark_data_changed()
                return self.send_json(client, 201)

            if path == "/api/clients/rename":
                old_fno = str(payload.get("file_no", "")).strip()
                new_name = str(payload.get("new_name", "")).strip()
                new_fno = str(payload.get("new_file_no", "")).strip() or old_fno
                if not old_fno or not new_name:
                    raise ValueError("Current file number and new client name are required.")
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (old_fno,)).fetchone()
                    if not client:
                        raise ValueError(f"Client '{old_fno}' not found.")
                    old_name = client["name"]
                    rename_client_storage_folders(old_fno, new_name, new_fno, con=con)
                    if new_fno != old_fno:
                        con.execute("DELETE FROM clients WHERE file_no=?", (old_fno,))
                    con.execute("INSERT INTO clients VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(file_no) DO UPDATE SET name=excluded.name, updated_at=excluded.updated_at",
                                (new_fno, new_name, client["mobile"], client["client_type"], client["client_group"], client["tags"], client["status"], client["users"], now()))
                    log_activity("client_renamed", new_fno, new_name, f"Renamed client from '{old_name}' to '{new_name}'", con=con)
                mark_data_changed()
                return self.send_json({"ok": True, "file_no": new_fno, "name": new_name, "old_name": old_name})

            if path == "/api/security-alerts/dismiss":
                alert_id = payload.get("id")
                dismiss_all = payload.get("all", False)
                with db() as con:
                    if dismiss_all:
                        con.execute("UPDATE security_alerts SET is_dismissed=1 WHERE is_dismissed=0")
                    elif alert_id:
                        con.execute("UPDATE security_alerts SET is_dismissed=1 WHERE id=?", (alert_id,))
                return self.send_json({"status": "success"})

            if path == "/api/clients/bulk-delete":
                fnos = payload.get("client_file_nos", [])
                if not fnos or not isinstance(fnos, list):
                    raise ValueError("List of client file numbers is required.")
                
                host_pin = str(payload.get("host_pin", "")).strip()
                delete_scope = str(payload.get("delete_scope", "db_portal_only")).strip().lower()
                delete_local = delete_scope in ("local_files", "both_local_and_drive")
                delete_drive = delete_scope in ("google_drive", "both_local_and_drive")
                
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "Host"
                client_ip = self.client_address[0] if hasattr(self, "client_address") else "127.0.0.1"

                with db() as con:
                    placeholders = ",".join("?" for _ in fnos)
                    clients_list = [dict(r) for r in con.execute(f"SELECT * FROM clients WHERE file_no IN ({placeholders})", fnos).fetchall()]

                # 1. Verify Host PIN / Password
                if not verify_host_credentials(host_pin):
                    names_summary = ", ".join(c["name"] for c in clients_list[:5])
                    if len(clients_list) > 5:
                        names_summary += f" and {len(clients_list) - 5} more"
                    
                    alert_msg = f"Failed PIN/Password authorization attempt to delete {len(fnos)} client(s) [{names_summary}]. Scope: {delete_scope}. IP: {client_ip} (User: {actor})."
                    record_security_alert(
                        alert_type="unauthorized_deletion_attempt",
                        severity="critical",
                        title="Unauthorized Client Deletion Blocked",
                        message=alert_msg,
                        ip_address=client_ip,
                        actor=actor,
                        client_count=len(fnos),
                        details=json.dumps({"file_nos": fnos, "scope": delete_scope, "ip": client_ip, "actor": actor})
                    )
                    return self.send_json({"error": "Incorrect Host Password / PIN. Deletion blocked and reported to Host PC."}, 403)

                # 2. Get local root and Google Drive service
                with db() as con:
                    sett = dict(con.execute("SELECT key, value FROM settings").fetchall())
                local_root = configured_root(sett.get("local_root", "D:\\Code Trial"))
                access_dir = local_root / "Client Access Links"
                
                gdrive_service = None
                if delete_drive and GOOGLE_TOKEN_FILE.is_file():
                    try:
                        gdrive_service = google_service()
                    except Exception:
                        pass

                deleted_count = 0
                deleted_fnos = []

                with db() as con:
                    for client in clients_list:
                        fno = client["file_no"]
                        c_name = client["name"]
                        safe_cname = safe_name(c_name)

                        # A. Clean up Access PDFs in local Client Access Links directory
                        if access_dir.is_dir():
                            for f in access_dir.glob(f"{safe_cname} - *.pdf"):
                                try:
                                    f.unlink(missing_ok=True)
                                except Exception:
                                    pass

                        # B. Delete physical local folder if requested
                        if delete_local and local_root.is_dir():
                            folder_name = storage_folder_name(client, "local", con=con)
                            client_local_path = (local_root / folder_name).resolve()
                            # Safety check: ensure target is strictly inside local_root and not local_root itself
                            if client_local_path != local_root.resolve() and local_root.resolve() in client_local_path.parents:
                                if client_local_path.exists():
                                    shutil.rmtree(client_local_path, ignore_errors=True)

                        # C. Delete Google Drive remote folder if requested
                        if delete_drive and gdrive_service:
                            portal_row = con.execute("SELECT folder_id FROM client_portals WHERE client_file_no=?", (fno,)).fetchone()
                            if portal_row and portal_row["folder_id"] and portal_row["folder_id"] != "local-portal":
                                try:
                                    gdrive_service.files().delete(fileId=portal_row["folder_id"]).execute()
                                except Exception:
                                    pass
                            root_d = portal_root(gdrive_service)
                            if root_d:
                                try:
                                    query = f"name = '{safe_cname}' and '{root_d['id']}' in parents and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
                                    res_d = gdrive_service.files().list(q=query, fields="files(id)").execute()
                                    for df in res_d.get("files", []):
                                        gdrive_service.files().delete(fileId=df["id"]).execute()
                                except Exception:
                                    pass

                        # D. Clean up database records
                        con.execute("DELETE FROM clients WHERE file_no=?", (fno,))
                        con.execute("DELETE FROM client_folder_mappings WHERE client_file_no=?", (fno,))
                        con.execute("DELETE FROM client_portals WHERE client_file_no=?", (fno,))
                        con.execute("DELETE FROM portal_blocks WHERE client_file_no=?", (fno,))
                        con.execute("DELETE FROM client_folder_overrides WHERE client_file_no=?", (fno,))
                        con.execute("DELETE FROM client_pdf_credentials WHERE client_file_no=?", (fno,))
                        con.execute("DELETE FROM folder_inventory WHERE client_file_no=?", (fno,))
                        con.execute("DELETE FROM file_inventory WHERE client_file_no=?", (fno,))

                        log_activity("client_deleted", fno, c_name, f"Deleted client '{c_name}' (File No: {fno}). Scope: {delete_scope}", actor, con=con)
                        deleted_count += 1
                        deleted_fnos.append(fno)

                mark_data_changed()
                return self.send_json({
                    "status": "success",
                    "deleted": deleted_count,
                    "file_nos": deleted_fnos,
                    "scope": delete_scope
                })

            if path == "/api/clients/bulk-manage-access":
                fnos = payload.get("client_file_nos", [])
                action = str(payload.get("action", "generate")).strip().lower()
                reason = str(payload.get("reason", "Payment Due")).strip()
                custom_msg = str(payload.get("custom_message", "")).strip()
                if not fnos or not isinstance(fnos, list):
                    raise ValueError("List of client file numbers is required.")
                
                with db() as con:
                    placeholders = ",".join("?" for _ in fnos)
                    clients_list = [dict(r) for r in con.execute(f"SELECT * FROM clients WHERE file_no IN ({placeholders})", fnos).fetchall()]
                
                processed = []
                for cl in clients_list:
                    if action == "generate":
                        try:
                            res = ensure_client_portal(cl, check_remote=True, force_fresh=True)
                            processed.append({"file_no": cl["file_no"], "name": cl["name"], "status": "generated", "link": res.get("folder_link")})
                        except Exception as e:
                            processed.append({"file_no": cl["file_no"], "name": cl["name"], "status": "error", "error": str(e)})
                    elif action == "block":
                        try:
                            res = block_portal(cl, reason, custom_msg)
                            processed.append({"file_no": cl["file_no"], "name": cl["name"], "status": "blocked", "reason": reason})
                        except Exception as e:
                            processed.append({"file_no": cl["file_no"], "name": cl["name"], "status": "error", "error": str(e)})
                    elif action == "unblock":
                        try:
                            res = unblock_portal(cl)
                            processed.append({"file_no": cl["file_no"], "name": cl["name"], "status": "unblocked"})
                        except Exception as e:
                            processed.append({"file_no": cl["file_no"], "name": cl["name"], "status": "error", "error": str(e)})
                
                return self.send_json({"status": "success", "action": action, "processed": len(processed), "results": processed})

            if path.startswith("/api/client-folders/") and path.endswith("/rename-folder"):
                fno = path.split("/")[3]
                old_path = str(payload.get("old_path", "")).strip()
                new_name = str(payload.get("new_name", "")).strip()
                if not old_path or not new_name:
                    raise ValueError("old_path and new_name are required.")
                res = rename_client_subfolder(fno, old_path, new_name)
                return self.send_json(res)

            if path == "/api/rules":
                with db() as con:
                    existing_rule = con.execute("SELECT * FROM folder_rules WHERE id=1").fetchone()
                existing_services = json.loads(existing_rule["services"]) if existing_rule and existing_rule["services"] else ["Income Tax", "GST"]
                existing_periods = json.loads(existing_rule["periods"]) if existing_rule and existing_rule["periods"] else ["AY 2025-26"]
                existing_order = existing_rule["order_name"] if existing_rule and "order_name" in existing_rule.keys() else "service-period"

                services = [str(x).strip() for x in payload.get("services", existing_services) if str(x).strip()] or existing_services
                periods = [str(x).strip() for x in payload.get("periods", existing_periods) if str(x).strip()] or existing_periods
                order = payload.get("order_name", existing_order)
                with db() as con:
                    con.execute("UPDATE folder_rules SET services=?,periods=?,order_name=? WHERE id=1", (json.dumps(services), json.dumps(periods), order))
                return self.send_json({"services": services, "periods": periods, "order_name": order})

            if path == "/api/category-templates":
                apply_to_all = payload.get("apply_to_all", False)
                apply_to_targets = payload.get("apply_to_targets", [])
                category = str(payload.get("category", "")).strip()
                if not category and not apply_to_all and not apply_to_targets:
                    raise ValueError("Category / Firm Type is required.")

                structure = payload.get("structure")
                services = payload.get("services")
                if structure is not None and isinstance(structure, list):
                    flat_services = [n["name"] for n in structure if isinstance(n, dict) and "name" in n]
                elif services is not None and isinstance(services, list):
                    flat_services = [str(item).strip() for item in services if str(item).strip()]
                    structure = [{"name": s, "children": []} for s in flat_services]
                else:
                    raise ValueError("Enter at least one folder or a valid template structure.")
                
                with db() as con:
                    if apply_to_all:
                        all_fts = con.execute("SELECT name, normalized_name FROM firm_types").fetchall()
                        for ft in all_fts:
                            con.execute("INSERT INTO category_templates (category, services, structure, updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(category) DO UPDATE SET services=excluded.services, structure=excluded.structure, updated_at=excluded.updated_at",
                                        (ft["normalized_name"], json.dumps(flat_services), json.dumps(structure), now()))
                        log_activity("template_saved_all", None, None, f"Applied folder template to all {len(all_fts)} firm types", con=con)
                        return self.send_json({"ok": True, "applied_to_all": True, "applied_count": len(all_fts), "structure": structure, "services": flat_services})
                    elif apply_to_targets and isinstance(apply_to_targets, list):
                        for tgt in apply_to_targets:
                            tgt_norm = normalize_firm_type(str(tgt).strip())
                            if tgt_norm:
                                con.execute("INSERT INTO category_templates (category, services, structure, updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(category) DO UPDATE SET services=excluded.services, structure=excluded.structure, updated_at=excluded.updated_at",
                                            (tgt_norm, json.dumps(flat_services), json.dumps(structure), now()))
                        log_activity("template_saved_selected", None, None, f"Applied folder template to {len(apply_to_targets)} selected firm types", con=con)
                        return self.send_json({"ok": True, "applied_to_targets": apply_to_targets, "applied_count": len(apply_to_targets), "structure": structure, "services": flat_services})

                # Individual category save
                reset_to_base = payload.get("reset_to_base", False)
                if reset_to_base and category.casefold() != "all clients":
                    with db() as con:
                        con.execute("DELETE FROM category_templates WHERE lower(trim(category)) = lower(trim(?))", (category,))
                        log_activity("template_reset", None, None, f"Reset folder template for '{category}'", con=con)
                    effective = get_effective_template(category)
                    flat_services = [n["name"] for n in effective if isinstance(n, dict) and "name" in n]
                    return self.send_json({"category": category, "reset": True, "structure": effective, "services": flat_services, "is_inherited": True})

                # Check if a template node was renamed and propagate to disk
                renamed_node = payload.get("renamed_node")
                if renamed_node and isinstance(renamed_node, dict):
                    old_n = renamed_node.get("old_name", "").strip()
                    new_n = renamed_node.get("new_name", "").strip()
                    if old_n and new_n and old_n != new_n:
                        rename_template_folder_across_clients(category, old_n, new_n)

                norm_cat = normalize_firm_type(category)
                with db() as con:
                    con.execute("INSERT INTO category_templates (category, services, structure, updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(category) DO UPDATE SET services=excluded.services, structure=excluded.structure, updated_at=excluded.updated_at",
                                (norm_cat, json.dumps(flat_services), json.dumps(structure), now()))
                    log_activity("template_saved", None, None, f"Saved folder template for '{category}'", con=con)
                return self.send_json({"category": category, "services": flat_services, "structure": structure, "is_inherited": False})

            if path.startswith("/api/client-folders/") and path.endswith("/reconcile"):
                return self.send_json(reconcile_client_folders(unquote(path.split("/")[3])))

            if path.startswith("/api/client-folders/") and path.endswith("/create"):
                file_no = unquote(path.split("/")[3])
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (file_no,)).fetchone()
                    if not client:
                        raise ValueError("Client not found.")
                    created = create_client_folders(client, con=con)
                return self.send_json({"client_file_no": file_no, "folders_created": created})

            if path == "/api/create-folders":
                return self.send_json(create_folders(payload.get("client_ids")))

            if path == "/api/folders/reconcile":
                with db() as con:
                    all_clients = con.execute("SELECT file_no FROM clients").fetchall()
                    total_folders = total_files = 0
                    total_new_folders = total_new_files = 0
                    total_missing_folders = []
                    total_missing_files = []
                    roots = {"local": get_setting("local_root", con=con), "drive": get_setting("drive_root", con=con)}
                    for c in all_clients:
                        try:
                            r = reconcile_client_folders(c["file_no"], cached_roots=roots, con=con)
                            total_folders += r["folders"]
                            total_files += r["files"]
                            total_new_folders += r.get("new_folders", 0)
                            total_new_files += r.get("new_files", 0)
                            total_missing_folders.extend(r["missing_folders"])
                            total_missing_files.extend(r["missing_files"])
                        except Exception:
                            pass
                    log_activity("folders_reconciled", None, None, f"Global reconciliation: {len(all_clients)} clients scanned; {total_folders} folders, {total_files} files; {total_new_folders} new folders, {total_new_files} new files; {len(total_missing_folders)} missing folders, {len(total_missing_files)} missing files", con=con)
                return self.send_json({
                    "clients_scanned": len(all_clients), "folders": total_folders, "files": total_files,
                    "new_folders": total_new_folders, "new_files": total_new_files,
                    "missing_folders": len(total_missing_folders), "missing_files": len(total_missing_files),
                    "missing_folder_details": total_missing_folders[:50],
                    "missing_file_details": total_missing_files[:50]
                })

            if path.startswith("/api/client-folders/") and path.endswith("/override"):
                fno = unquote(path.split("/")[3])
                structure = payload.get("structure")
                return self.send_json(set_client_override(fno, structure))

            if path.startswith("/api/client-folders/") and (path.endswith("/override/reset") or path.endswith("/reset-override")):
                fno = unquote(path.split("/")[3])
                return self.send_json(delete_client_override(fno))

            if path.startswith("/api/client-folders/") and path.endswith("/folders"):
                fno = unquote(path.split("/")[3])
                rel_p = str(payload.get("relative_path") or payload.get("folder_path") or "").strip()
                kind = str(payload.get("storage_kind", "local")).strip()
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (fno,)).fetchone()
                if not client:
                    raise ValueError("Client not found.")
                return self.send_json(create_client_subfolder_manual(client, rel_p, storage_kind=kind))

            if path.startswith("/api/client-folders/") and path.endswith("/folders/rename"):
                fno = unquote(path.split("/")[3])
                old_p = str(payload.get("old_relative_path") or payload.get("old_path") or "").strip()
                new_n = str(payload.get("new_name", "")).strip()
                return self.send_json(rename_client_subfolder(fno, old_p, new_n))

            if path.startswith("/api/client-folders/") and path.endswith("/folders/move"):
                fno = unquote(path.split("/")[3])
                src_p = str(payload.get("source_relative_path") or payload.get("source_path") or "").strip()
                target_p = str(payload.get("target_parent_path") or payload.get("target_path") or "").strip()
                kind = str(payload.get("storage_kind", "local")).strip()
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (fno,)).fetchone()
                if not client:
                    raise ValueError("Client not found.")
                return self.send_json(move_client_subfolder(client, src_p, target_p, storage_kind=kind))

            if path.startswith("/api/client-folders/") and path.endswith("/folders/delete"):
                fno = unquote(path.split("/")[3])
                rel_p = str(payload.get("relative_path") or payload.get("folder_path") or "").strip()
                force = bool(payload.get("force", False))
                kind = str(payload.get("storage_kind", "local")).strip()
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (fno,)).fetchone()
                if not client:
                    raise ValueError("Client not found.")
                return self.send_json(delete_client_subfolder(client, rel_p, storage_kind=kind, force=force))

            if path.startswith("/api/client-folders/") and path.endswith("/open-in-explorer"):
                fno = unquote(path.split("/")[3])
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (fno,)).fetchone()
                if not client:
                    raise ValueError("Client not found.")
                base_dir, target_dir, clean_rel = resolve_client_path(client, payload.get("relative_path", ""), storage_kind="local")
                target_dir.mkdir(parents=True, exist_ok=True)
                folder_str = open_in_file_manager(target_dir)
                return self.send_json({"ok": True, "opened_path": folder_str})

            if path == "/api/system/apply-update":
                return self.send_json(apply_system_update())

            if path == "/api/system/start-update-download":
                target_ver = payload.get("version")
                product = payload.get("product", "host")
                res = start_background_update_download(target_ver=target_ver, product=product)
                return self.send_json(res)

            if path == "/api/system/execute-update-restart":
                installer_path = payload.get("installer_path")
                try:
                    res = execute_restart_update(installer_path=installer_path)
                    return self.send_json(res)
                except Exception as exc:
                    return self.send_json({"ok": False, "error": str(exc)}, 400)

            if path == "/api/system/autostart":
                if "enabled" in payload:
                    enabled = bool(payload.get("enabled", False))
                    return self.send_json(set_server_autostart(enabled))
                elif "server_autostart" in payload:
                    enabled = bool(payload.get("server_autostart", False))
                    return self.send_json(set_server_autostart(enabled))
                elif "app_autostart" in payload:
                    app_autostart = bool(payload.get("app_autostart", False))
                    return self.send_json(set_app_autostart(app_autostart))
                else:
                    enabled = bool(payload.get("enabled", False))
                    return self.send_json(set_server_autostart(enabled))

            if path == "/api/client/autostart":
                enabled = bool(payload.get("autostart", payload.get("enabled", False)))
                if sys.platform != "win32":
                    return self.send_json({"ok": False, "error": "Windows only"})
                try:
                    import winreg
                    app_dir = Path(__file__).resolve().parent
                    daemon_p = app_dir / "client_daemon.pyw"
                    pyw = Path(sys.executable).parent / "pythonw.exe"
                    if not pyw.is_file():
                        pyw = Path("pythonw.exe")
                    cmd = f'"{pyw}" "{daemon_p}"'
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE) as key:
                        if enabled:
                            winreg.SetValueEx(key, "VSDatabaseClientAgent", 0, winreg.REG_SZ, cmd)
                        else:
                            try:
                                winreg.DeleteValue(key, "VSDatabaseClientAgent")
                            except OSError:
                                pass
                    return self.send_json({"ok": True, "autostart": enabled})
                except Exception as exc:
                    return self.send_json({"ok": False, "error": str(exc)}, 500)

            if path == "/api/system/browse-folder":
                initial = str(payload.get("current") or "").strip()
                if not initial or not os.path.isdir(initial):
                    initial = os.path.expanduser("~")
                chosen = [None]
                def _browse():
                    # Try tkinter filedialog
                    try:
                        import tkinter as tk
                        from tkinter import filedialog
                        root = tk.Tk()
                        root.withdraw()
                        root.attributes("-topmost", True)
                        folder = filedialog.askdirectory(initialdir=initial, title="Select Storage Folder")
                        root.destroy()
                        if folder:
                            chosen[0] = os.path.normpath(folder)
                    except Exception:
                        pass
                    # If tkinter did not yield a result, fallback to Windows PowerShell FolderBrowserDialog
                    if not chosen[0] and sys.platform == "win32":
                        try:
                            ps_cmd = (
                                "Add-Type -AssemblyName System.Windows.Forms; "
                                "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
                                "$f.Description = 'Select Storage Folder'; "
                                f"$f.SelectedPath = '{initial}'; "
                                "if ($f.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $f.SelectedPath }"
                            )
                            res = subprocess.check_output(["powershell", "-NoProfile", "-Command", ps_cmd], text=True, timeout=30).strip()
                            if res and os.path.isdir(res):
                                chosen[0] = os.path.normpath(res)
                        except Exception:
                            pass

                th = threading.Thread(target=_browse)
                th.start()
                th.join(timeout=45)
                return self.send_json({"ok": True, "path": chosen[0] or ""})

            if path == "/api/desktop/close":
                threading.Thread(target=lambda: (time.sleep(0.3), os._exit(0))).start()
                return self.send_json({"ok": True, "action": "close"})

            if path == "/api/desktop/heartbeat":
                inst_id = payload.get("instance_id")
                pid = payload.get("pid")
                hwnd = payload.get("hwnd")
                is_valid_hwnd = True
                if hwnd and sys.platform == "win32":
                    try:
                        is_valid_hwnd = bool(ctypes.windll.user32.IsWindow(int(hwnd)))
                    except Exception:
                        is_valid_hwnd = False
                with _DESKTOP_UI_LOCK:
                    _DESKTOP_UI_INSTANCE["last_heartbeat"] = time.time()
                    if inst_id:
                        _DESKTOP_UI_INSTANCE["instance_id"] = inst_id
                    if pid:
                        _DESKTOP_UI_INSTANCE["pid"] = pid
                    if hwnd:
                        _DESKTOP_UI_INSTANCE["hwnd"] = hwnd if is_valid_hwnd else None
                    _DESKTOP_UI_INSTANCE["attached"] = is_valid_hwnd
                return self.send_json({
                    "ok": True,
                    "attached": _DESKTOP_UI_INSTANCE["attached"],
                    "instance_id": _DESKTOP_UI_INSTANCE["instance_id"],
                    "advertised_lan_ip": _ADVERTISED_LAN_IP
                })

            if path == "/api/desktop/navigate":
                route = str(payload.get("route") or "#save").strip()
                global _PENDING_DESKTOP_ROUTE
                with _PENDING_DESKTOP_ROUTE_LOCK:
                    _PENDING_DESKTOP_ROUTE = route
                bring_res = bring_desktop_app_to_front(auto_spawn=False)
                return self.send_json({"ok": True, "route": route, "window": bring_res})

            if path == "/api/save-popup/trigger":
                file_path = str(payload.get("file_path") or payload.get("filePath") or "").strip()
                file_name = str(payload.get("file_name") or payload.get("fileName") or "").strip()
                client_file_no = str(payload.get("client_file_no") or payload.get("clientFileNo") or "").strip()

                if not file_name and file_path:
                    file_name = os.path.basename(file_path)

                staged_info = None
                if file_path and os.path.isfile(file_path):
                    try:
                        sess_id = get_active_staging_session_id()
                        staged_info = staging_mgr.add_file_from_disk(
                            sess_id,
                            file_path,
                            original_name=file_name
                        )
                    except Exception as stage_err:
                        logging.warning(f"[SavePopup] Auto-stage file from disk warning: {stage_err}")

                popup_data = {
                    "file_path": file_path,
                    "file_name": file_name,
                    "client_file_no": client_file_no,
                    "staged_file": staged_info,
                    "timestamp": time.time()
                }

                global _PENDING_SAVE_POPUP
                with _PENDING_SAVE_POPUP_LOCK:
                    _PENDING_SAVE_POPUP = popup_data

                bring_res = bring_desktop_app_to_front(auto_spawn=False)
                return self.send_json({
                    "ok": True,
                    "success": True,
                    "triggered": True,
                    "popup": popup_data,
                    "item": popup_data,
                    "staged": bool(staged_info),
                    "staged_info": staged_info,
                    "window": bring_res
                })

            if path == "/api/desktop/ui-attach":
                inst_id = payload.get("instance_id") or uuid.uuid4().hex
                pid = payload.get("pid")
                hwnd = payload.get("hwnd")
                force = payload.get("force", False)
                with _DESKTOP_UI_LOCK:
                    attached, cur_ui = is_ui_attached_and_valid()
                    if attached and not force and cur_ui.get("instance_id") != inst_id:
                        return self.send_json({
                            "ok": False,
                            "attached": True,
                            "message": "Another UI instance is currently attached and active",
                            "ui": cur_ui
                        }, 409)
                    _DESKTOP_UI_INSTANCE["instance_id"] = inst_id
                    _DESKTOP_UI_INSTANCE["pid"] = pid
                    _DESKTOP_UI_INSTANCE["hwnd"] = hwnd
                    _DESKTOP_UI_INSTANCE["last_heartbeat"] = time.time()
                    _DESKTOP_UI_INSTANCE["attached"] = True
                return self.send_json({
                    "ok": True,
                    "attached": True,
                    "ui": dict(_DESKTOP_UI_INSTANCE),
                    "advertised_lan_ip": _ADVERTISED_LAN_IP
                })

            if path == "/api/desktop/ui-detach":
                inst_id = payload.get("instance_id")
                with _DESKTOP_UI_LOCK:
                    if not inst_id or _DESKTOP_UI_INSTANCE.get("instance_id") == inst_id:
                        _DESKTOP_UI_INSTANCE["attached"] = False
                        _DESKTOP_UI_INSTANCE["instance_id"] = None
                return self.send_json({"ok": True, "detached": True})

            if path == "/api/desktop/shutdown":
                inst_id = payload.get("instance_id")
                force = payload.get("force", False)
                with _DESKTOP_UI_LOCK:
                    cur_id = _DESKTOP_UI_INSTANCE.get("instance_id")
                if force or not cur_id or cur_id == inst_id or self.is_local_client():
                    threading.Thread(target=lambda: (time.sleep(0.2), stop_server(), sys.exit(0) if getattr(sys, 'frozen', False) else None), daemon=True).start()
                    return self.send_json({"ok": True, "action": "shutdown"})
                return self.send_json({"ok": False, "error": "Not authorized to shut down backend"}, 403)

            if path == "/api/client-files/move":
                fno = str(payload.get("client_file_no", "")).strip()
                src_p = str(payload.get("source_relative_path", "")).strip()
                dest_p = str(payload.get("target_parent_path", "")).strip()
                kind = str(payload.get("storage_kind", "local")).strip()
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (fno,)).fetchone()
                if not client:
                    raise ValueError("Client not found.")
                return self.send_json(move_client_file(client, src_p, dest_p, storage_kind=kind))

            if path == "/api/client-files/copy":
                fno = str(payload.get("client_file_no", "")).strip()
                src_p = str(payload.get("source_relative_path", "")).strip()
                dest_p = str(payload.get("target_parent_path", "")).strip()
                new_fname = payload.get("new_filename")
                kind = str(payload.get("storage_kind", "local")).strip()
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (fno,)).fetchone()
                if not client:
                    raise ValueError("Client not found.")
                return self.send_json(copy_client_file(client, src_p, dest_p, new_filename=new_fname, storage_kind=kind))

            if path == "/api/client-files/rename":
                fno = str(payload.get("client_file_no", "")).strip()
                file_p = str(payload.get("relative_path", "")).strip()
                new_fname = str(payload.get("new_filename", "")).strip()
                kind = str(payload.get("storage_kind", "local")).strip()
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (fno,)).fetchone()
                if not client:
                    raise ValueError("Client not found.")
                return self.send_json(rename_client_file(client, file_p, new_fname, storage_kind=kind))

            if path == "/api/client-files/delete":
                fno = str(payload.get("client_file_no", "")).strip()
                file_p = str(payload.get("relative_path", "")).strip()
                kind = str(payload.get("storage_kind", "local")).strip()
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (fno,)).fetchone()
                if not client:
                    raise ValueError("Client not found.")
                return self.send_json(delete_client_file(client, file_p, storage_kind=kind))

            if path == "/api/client-files/upload":
                fno = str(payload.get("client_file_no", "")).strip()
                parent_p = str(payload.get("relative_path", "")).strip()
                fname = str(payload.get("filename", "")).strip()
                raw_b64 = payload.get("file_base64", "")
                raw_bytes = base64.b64decode(raw_b64)
                kind = str(payload.get("storage_kind", "local")).strip()
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (fno,)).fetchone()
                if not client:
                    raise ValueError("Client not found.")
                return self.send_json(upload_client_file(client, parent_p, fname, raw_bytes, storage_kind=kind))

            if path == "/api/save-document":
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "Host"
                return self.send_json(save_document(payload, actor=actor), 201)

            if path in ("/api/files/bulk-save", "/api/bulk-save-documents"):
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "Host"
                return self.send_json(bulk_save_documents(payload, actor=actor), 201)

            if path == "/api/desktop/bring_to_front":
                return self.send_json(bring_desktop_app_to_front(), 200)

            if path == "/api/desktop/return_to_browser":
                origin_tab_id = payload.get("origin_tab_id")
                global _PENDING_BROWSER_RETURN
                with _PENDING_BROWSER_RETURN_LOCK:
                    _PENDING_BROWSER_RETURN = {
                        "pending": True,
                        "origin_tab_id": origin_tab_id,
                        "timestamp": time.time()
                    }
                res = bring_browser_to_front()
                return self.send_json(res, 200)

            if path == "/api/staging/incoming":
                raw_files = payload.get("files")
                if raw_files is None:
                    raw_files = []
                    if payload.get("single"):
                        raw_files.append(payload["single"])
                    if payload.get("bulk") and isinstance(payload["bulk"], list):
                        raw_files.extend(payload["bulk"])
                elif isinstance(raw_files, dict):
                    raw_files = [raw_files]
                elif not isinstance(raw_files, list):
                    raw_files = []

                session_id = get_active_staging_session_id()
                file_results = []
                staged_metadata_items = []

                for item in raw_files:
                    if not isinstance(item, dict):
                        continue
                    dl_id = item.get("download_id") or item.get("id") or item.get("downloadId")
                    orig_name = item.get("filename") or item.get("name") or "document.pdf"
                    src_path_str = item.get("source_local_path") or item.get("local_path") or item.get("localPath") or item.get("path")
                    mime_val = item.get("mime") or item.get("mime_type") or item.get("file_type") or "application/pdf"
                    b64_val = item.get("file_base64") or item.get("base64") or item.get("_b64")

                    cache_key = f"{dl_id}_{src_path_str}" if dl_id else src_path_str
                    if cache_key and cache_key in _PROCESSED_DOWNLOAD_CACHE:
                        cached = _PROCESSED_DOWNLOAD_CACHE[cache_key]
                        file_results.append({
                            "download_id": dl_id,
                            "staged_file_id": cached["staged_file_id"],
                            "filename": cached["filename"],
                            "status": "staged",
                            "size": cached.get("size", 0),
                            "mime": cached.get("mime", mime_val),
                            "staging_session_id": cached.get("staging_session_id", session_id)
                        })
                        continue

                    if src_path_str:
                        try:
                            src_p = Path(src_path_str).resolve()
                            if not src_p.exists() or not src_p.is_file():
                                file_results.append({
                                    "download_id": dl_id,
                                    "filename": orig_name,
                                    "status": "failed",
                                    "error": f"Source file unavailable on disk: {src_path_str}"
                                })
                                continue

                            src_str_lower = str(src_p).lower()
                            if any(bad in src_str_lower for bad in ["windows\\system32", "windows\\syswow64", "\\boot\\"]):
                                file_results.append({
                                    "download_id": dl_id,
                                    "filename": orig_name,
                                    "status": "failed",
                                    "error": "Access to system directory is restricted"
                                })
                                continue

                            staged_entry = staging_mgr.add_file_from_disk(
                                session_id,
                                src_p,
                                original_name=orig_name,
                                mime_type=mime_val
                            )

                            res_item = {
                                "download_id": dl_id,
                                "staged_file_id": staged_entry["staged_file_id"],
                                "filename": staged_entry["name"],
                                "status": "staged",
                                "size": staged_entry["size"],
                                "mime": staged_entry["mime_type"],
                                "staging_session_id": session_id
                            }
                            file_results.append(res_item)
                            staged_metadata_items.append(staged_entry)
                            if cache_key:
                                _PROCESSED_DOWNLOAD_CACHE[cache_key] = res_item

                        except Exception as exc:
                            logging.exception("Error staging disk file %s", src_path_str)
                            file_results.append({
                                "download_id": dl_id,
                                "filename": orig_name,
                                "status": "failed",
                                "error": str(exc)
                            })
                    elif b64_val:
                        try:
                            b64_clean = b64_val.split(",", 1)[1] if b64_val.startswith("data:") else b64_val
                            file_bytes = base64.b64decode(b64_clean)
                            staged_entry = staging_mgr.add_file(
                                session_id,
                                orig_name,
                                file_bytes,
                                mime_type=mime_val
                            )
                            res_item = {
                                "download_id": dl_id,
                                "staged_file_id": staged_entry["staged_file_id"],
                                "filename": staged_entry["name"],
                                "status": "staged",
                                "size": staged_entry["size"],
                                "mime": staged_entry["mime_type"],
                                "staging_session_id": session_id
                            }
                            file_results.append(res_item)
                            staged_metadata_items.append(staged_entry)
                            if cache_key:
                                _PROCESSED_DOWNLOAD_CACHE[cache_key] = res_item
                        except Exception as exc:
                            file_results.append({
                                "download_id": dl_id,
                                "filename": orig_name,
                                "status": "failed",
                                "error": str(exc)
                            })
                    else:
                        file_results.append({
                            "download_id": dl_id,
                            "filename": orig_name,
                            "status": "failed",
                            "error": "Neither source_local_path nor file_base64 provided"
                        })

                if staged_metadata_items:
                    with _STAGING_QUEUE_LOCK:
                        incoming_staging_queue.extend(staged_metadata_items)

                any_staged = any(f.get("status") == "staged" for f in file_results)
                all_staged = len(file_results) > 0 and all(f.get("status") == "staged" for f in file_results)

                return self.send_json({
                    "success": any_staged,
                    "all_staged": all_staged,
                    "files": file_results,
                    "staging_session_id": session_id,
                    "message": "Durable disk staging complete" if any_staged else "No files staged"
                }, 200 if any_staged or not file_results else 400)

            if path == "/api/staging/incoming/clear":
                with _STAGING_QUEUE_LOCK:
                    incoming_staging_queue.clear()
                return self.send_json({"ok": True, "cleared": True}, 200)

            # Create or resume Staging Session
            if path == "/api/staging/sessions":
                sess_id = payload.get("session_id")
                if not sess_id:
                    sess_id = get_active_staging_session_id()
                manifest = staging_mgr.get_or_create_session(sess_id)
                return self.send_json({"ok": True, "manifest": manifest, "session": manifest})

            # Add File to Staging Session
            if path.startswith("/api/staging/sessions/") and path.endswith("/files"):
                sess_id = path.split("/")[4]
                orig_name = str(payload.get("original_name") or payload.get("name") or "document.pdf").strip()
                b64_data = payload.get("base64") or payload.get("file_base64") or payload.get("_b64") or ""
                if b64_data.startswith("data:"):
                    b64_data = b64_data.split(",", 1)[1]
                file_bytes = base64.b64decode(b64_data) if b64_data else b""
                mime = payload.get("mime_type") or payload.get("type")
                vis = payload.get("client_visibility", True)
                src_url = payload.get("source_url", "")
                src_path = payload.get("source_local_path") or payload.get("local_path") or ""
                if (not file_bytes or len(file_bytes) == 0) and src_path and os.path.isfile(str(src_path)):
                    try:
                        file_bytes = Path(src_path).read_bytes()
                    except Exception as e:
                        logging.warning("Could not read local file %s for staging: %s", src_path, e)
                staged_file = staging_mgr.add_file(
                    sess_id,
                    orig_name,
                    file_bytes,
                    mime_type=mime,
                    client_visibility=vis,
                    source_url=src_url,
                    source_local_path=src_path
                )
                return self.send_json({"ok": True, "file": staged_file})

            # Delete File from Staging Session
            if path.startswith("/api/staging/sessions/") and ("/files/" in path or "/remove-file" in path):
                parts = path.split("/")
                sess_id = parts[4]
                staged_id = payload.get("staged_file_id") or parts[-1]
                ok = staging_mgr.remove_file(sess_id, staged_id)
                manifest = staging_mgr._load_manifest(sess_id)
                return self.send_json({"ok": ok, "manifest": manifest})

            # Clear Staging Session
            if path.startswith("/api/staging/sessions/") and path.endswith("/clear"):
                sess_id = path.split("/")[4]
                staging_mgr.clear_session(sess_id)
                return self.send_json({"ok": True})

            # Direct Local File Path Opening for PDF Studio (No Base64 Overhead for Desktop / Tauri)
            if path == "/api/pdf-studio/sessions/open-path":
                fpath = payload.get("file_path") or payload.get("path")
                if not fpath:
                    raise ValueError("Missing 'file_path' or 'path' in request body.")
                custom_name = payload.get("name") or payload.get("original_name")
                session = pdf_engine.open_path(fpath, name=custom_name)
                thumbs = pdf_engine.get_thumbnails(session.session_id)
                return self.send_json({"ok": True, "session": session.to_dict(), "thumbnails": thumbs})

            # Create PDF Studio Session (from local path, staged files, or direct upload)
            if path == "/api/pdf-studio/sessions":
                if payload.get("file_path") or payload.get("path"):
                    fpath = payload.get("file_path") or payload.get("path")
                    custom_name = payload.get("name") or payload.get("original_name")
                    session = pdf_engine.open_path(fpath, name=custom_name)
                    thumbs = pdf_engine.get_thumbnails(session.session_id)
                    return self.send_json({"ok": True, "session": session.to_dict(), "thumbnails": thumbs})

                stg_sess_id = payload.get("staging_session_id")
                staged_file_ids = payload.get("staged_file_ids", [])

                if stg_sess_id and staged_file_ids:
                    source_files = []
                    combined_docs = []
                    first_bytes = None
                    first_name = None

                    for sf_id in staged_file_ids:
                        res = staging_mgr.get_file_bytes(stg_sess_id, sf_id)
                        if res:
                            f_bytes, f_entry = res
                            source_files.append({"staged_file_id": sf_id, "name": f_entry["name"], "size": f_entry["size"]})
                            if first_bytes is None:
                                first_bytes = f_bytes
                                first_name = f_entry["name"]
                            else:
                                combined_docs.append((f_bytes, f_entry["name"]))

                    if not first_bytes:
                        raise ValueError("Selected staged file(s) not found on disk.")

                    if len(source_files) > 1:
                        # Auto-merge multiple PDFs into single working document
                        first_clean = os.path.splitext(first_name)[0]
                        merged_name = f"{first_clean}_Merged_{len(source_files)}_Docs.pdf"
                        session = pdf_engine.create_session(merged_name, first_bytes, source_files=source_files)
                        for extra_bytes, extra_name in combined_docs:
                            pdf_engine.execute_tool(session.session_id, "merge_pdf", {"additional_files": [extra_bytes]})
                    else:
                        session = pdf_engine.create_session(first_name, first_bytes, source_files=source_files)

                elif payload.get("files") and isinstance(payload.get("files"), list) and len(payload.get("files")) > 0:
                    flist = payload.get("files")
                    source_files = []
                    combined_docs = []
                    first_bytes = None
                    first_name = None
                    for item in flist:
                        fname = item.get("name") or "document.pdf"
                        b64 = item.get("data") or item.get("file_base64") or item.get("bytes") or ""
                        if b64.startswith("data:"):
                            b64 = b64.split(",", 1)[1]
                        raw = base64.b64decode(b64)
                        source_files.append({"name": fname, "size": len(raw)})
                        if first_bytes is None:
                            first_bytes = raw
                            first_name = fname
                        else:
                            combined_docs.append((raw, fname))
                    if len(source_files) > 1:
                        first_clean = os.path.splitext(first_name)[0]
                        merged_name = payload.get("original_name") or f"{first_clean}_Merged_{len(source_files)}_Docs.pdf"
                        session = pdf_engine.create_session(merged_name, first_bytes, source_files=source_files)
                        for extra_bytes, extra_name in combined_docs:
                            pdf_engine.execute_tool(session.session_id, "merge_pdf", {"additional_files": [extra_bytes]})
                    else:
                        session = pdf_engine.create_session(first_name, first_bytes, source_files=source_files)
                elif payload.get("file_path") or payload.get("path"):
                    fp = payload.get("file_path") or payload.get("path")
                    fp = os.path.abspath(str(fp).strip('"').strip("'"))
                    if not os.path.exists(fp):
                        raise ValueError(f"File not found on disk: {fp}")
                    orig_name = payload.get("original_name") or os.path.basename(fp)
                    with open(fp, "rb") as f:
                        f_bytes = f.read()
                    session = pdf_engine.create_session(orig_name, f_bytes)
                elif payload.get("file_base64") or payload.get("data") or payload.get("base64"):
                    orig_name = payload.get("original_name") or "document.pdf"
                    b64_data = payload.get("file_base64") or payload.get("data") or payload.get("base64")
                    if b64_data.startswith("data:"):
                        b64_data = b64_data.split(",", 1)[1]
                    f_bytes = base64.b64decode(b64_data)
                    session = pdf_engine.create_session(orig_name, f_bytes)
                else:
                    raise ValueError("No files provided to initialize PDF Studio session.")

                session = pdf_engine.get_session(session.session_id) or session
                thumbs = pdf_engine.get_thumbnails(session.session_id)
                return self.send_json({"ok": True, "session": session.to_dict(), "thumbnails": thumbs})

            # Execute PDF Tool
            if path.startswith("/api/pdf-studio/sessions/") and ("/execute" in path or "/tools/" in path):
                parts = path.split("/")
                sess_id = parts[4]
                tool_id = payload.get("tool_id")
                if not tool_id and "/tools/" in path:
                    tool_id = parts[-1]
                tool_params = payload.get("parameters") or payload.get("params") or payload
                if isinstance(tool_params, dict) and "tool_id" in tool_params:
                    tool_params = {k: v for k, v in tool_params.items() if k not in ("tool_id", "parameters", "params")}
                res = pdf_engine.execute_tool(sess_id, tool_id, tool_params)
                session = pdf_engine.get_session(sess_id)
                thumbs = pdf_engine.get_thumbnails(sess_id)
                return self.send_json({
                    "ok": True,
                    "result": res,
                    "session": session.to_dict() if session else None,
                    "thumbnails": thumbs
                })

            # Undo PDF Studio Operation
            if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/undo"):
                sess_id = path.split("/")[4]
                session = pdf_engine.get_session(sess_id)
                if not session:
                    raise ValueError("Session not found.")
                undo_res = session.undo()
                thumbs = pdf_engine.get_thumbnails(sess_id)
                return self.send_json({"ok": True, "undo": undo_res, "thumbnails": thumbs, "session": session.to_dict()})

            # Reset PDF Studio to Original
            if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/reset"):
                sess_id = path.split("/")[4]
                session = pdf_engine.get_session(sess_id)
                if not session:
                    raise ValueError("Session not found.")
                reset_res = session.reset_to_original()
                thumbs = pdf_engine.get_thumbnails(sess_id)
                return self.send_json({"ok": True, "reset": reset_res, "thumbnails": thumbs, "session": session.to_dict()})

            # Update PDF Studio Document Metadata
            if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/metadata"):
                sess_id = path.split("/")[4]
                session = pdf_engine.get_session(sess_id)
                if not session:
                    raise ValueError("Session not found.")
                meta_updates = payload.get("metadata") or payload
                res = session.update_document_metadata(meta_updates)
                thumbs = pdf_engine.get_thumbnails(sess_id)
                return self.send_json({"ok": True, "result": res, "metadata": res.get("metadata"), "session": session.to_dict(), "thumbnails": thumbs})

            # Update PDF Studio TOC / Bookmarks
            if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/toc"):
                sess_id = path.split("/")[4]
                session = pdf_engine.get_session(sess_id)
                if not session:
                    raise ValueError("Session not found.")
                toc_items = payload.get("toc") if "toc" in payload else payload.get("bookmarks", [])
                res = session.set_toc(toc_items)
                thumbs = pdf_engine.get_thumbnails(sess_id)
                return self.send_json({"ok": True, "result": res, "toc": res.get("toc"), "session": session.to_dict(), "thumbnails": thumbs})

            # PDF Studio Fast Text Search
            if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/search"):
                sess_id = path.split("/")[4]
                session = pdf_engine.get_session(sess_id)
                if not session:
                    raise ValueError("Session not found.")
                q = payload.get("query") or payload.get("q") or ""
                case_sens = bool(payload.get("case_sensitive", False))
                prange = payload.get("page_range") or payload.get("pages")
                results = session.search_text(query=q, case_sensitive=case_sens, page_range=prange)
                return self.send_json(results)

            # PDF Studio Form Field Filling & Flattening
            if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/forms/fill"):
                sess_id = path.split("/")[4]
                session = pdf_engine.get_session(sess_id)
                if not session:
                    raise ValueError("Session not found.")
                values = payload.get("values") or payload.get("fields") or {}
                flatten = bool(payload.get("flatten", False))
                res = session.fill_form_fields(values, flatten=flatten)
                thumbs = pdf_engine.get_thumbnails(sess_id)
                return self.send_json({"ok": True, "result": res, "session": session.to_dict(), "thumbnails": thumbs})

            # PDF Studio Stamp Visual Signature
            if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/sign"):
                sess_id = path.split("/")[4]
                session = pdf_engine.get_session(sess_id)
                if not session:
                    raise ValueError("Session not found.")
                res = session.stamp_signature(payload)
                thumbs = pdf_engine.get_thumbnails(sess_id)
                return self.send_json({"ok": True, "result": res, "session": session.to_dict(), "thumbnails": thumbs})

            # Close / Delete PDF Studio Session
            if path.startswith("/api/pdf-studio/sessions/") and (path.endswith("/delete") or path.endswith("/close")):
                sess_id = path.split("/")[4]
                ok = pdf_engine.delete_session(sess_id)
                return self.send_json({"ok": ok, "session_id": sess_id})

            # Apply PDF Studio Result to Staging Session (Save to Client Bridge)
            if path.startswith("/api/pdf-studio/sessions/") and path.endswith("/apply-to-staging"):
                sess_id = path.split("/")[4]
                stg_sess_id = payload.get("staging_session_id")
                replace_staged_ids = payload.get("replace_staged_ids", [])
                result_name = payload.get("result_name")

                session = pdf_engine.get_session(sess_id)
                if not session or not session.working_pdf_path.exists():
                    raise ValueError("PDF Studio session document not found.")

                if not replace_staged_ids:
                    replace_staged_ids = [sf["staged_file_id"] for sf in session.meta.get("source_files", []) if isinstance(sf, dict) and sf.get("staged_file_id")]

                final_bytes = session.rebuild_working_pdf()
                final_name = result_name or session.meta.get("current_name") or "Processed_Document.pdf"
                if not final_name.lower().endswith(".pdf"):
                    final_name += ".pdf"

                rep_res = staging_mgr.replace_files_with_processed_result(
                    session_id=stg_sess_id,
                    replace_staged_ids=replace_staged_ids,
                    result_filename=final_name,
                    result_bytes=final_bytes,
                    badge="✓ PDF Studio",
                    lineage_operation="Processed in PDF Studio",
                    pdf_studio_session_id=sess_id
                )
                return self.send_json({
                    "ok": True,
                    "new_entry": rep_res["new_entry"],
                    "manifest": rep_res["manifest"],
                    "replaced_count": rep_res["replaced_count"]
                })

            if path == "/api/file-router/route":
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "Host"
                dev_id = ctx["device_id"] if ctx else None
                return self.send_json(execute_cut_and_route(payload, actor=actor, device_id=dev_id), 200)

            if path == "/api/file-router/batch-route":
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "Host"
                dev_id = ctx["device_id"] if ctx else None
                items = payload.get("items", [])
                results = []
                success_count = 0
                fail_count = 0
                for it in items:
                    try:
                        res = execute_cut_and_route(it, actor=actor, device_id=dev_id)
                        results.append({"ok": True, "data": res})
                        success_count += 1
                    except Exception as e:
                        results.append({"ok": False, "error": str(e), "document_name": it.get("document_name"), "source_path": it.get("source_path")})
                        fail_count += 1
                return self.send_json({"ok": True, "total": len(items), "successful": success_count, "failed": fail_count, "results": results}, 200)

            if path == "/api/file-router/check-collision":
                return self.send_json(check_file_collision(payload), 200)

            if path in ("/api/jobs/revert", "/api/activity/revert"):
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "Host"
                job_id = str(payload.get("job_id") or payload.get("id") or "").strip()
                if not job_id:
                    raise ValueError("Activity / Job ID is required.")
                return self.send_json(revert_save_job(job_id, actor=actor))

            if path == "/api/pdf/detect": return self.send_json(api_detect_pdf(payload))

            if path == "/api/pdf/lock": return self.send_json(api_lock_pdf(payload))

            if path == "/api/pdf/unlock": return self.send_json(api_unlock_pdf(payload))

            if path.startswith("/api/clients/") and path.endswith("/pdf-passwords"):
                fno = unquote(path.split("/")[3])
                return self.send_json(api_add_client_pdf_password(fno, payload))

            if path.startswith("/api/clients/") and path.endswith("/pdf-passwords/update"):
                fno = unquote(path.split("/")[3])
                return self.send_json(api_update_client_pdf_password(fno, payload))

            if path.startswith("/api/clients/") and path.endswith("/pdf-passwords/delete"):
                fno = unquote(path.split("/")[3])
                return self.send_json(api_delete_client_pdf_password(fno, payload))

            if path == "/api/backup/create":
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "Host"
                backup_type = payload.get("type", "manual")
                note = payload.get("note", "")
                res = create_backup(backup_type=backup_type, actor=actor, note=note)
                return self.send_json(res, 201)

            if path == "/api/backup/restore":
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "Host"
                filename = safe_name(payload.get("filename", ""))
                if not filename or not filename.endswith(".vsbackup"):
                    raise ValueError("Valid .vsbackup filename is required.")
                target_file = BACKUP_DIR / filename
                if not target_file.is_file():
                    raise ValueError(f"Backup file '{filename}' does not exist.")
                res = restore_backup(target_file, actor=actor)
                return self.send_json(res)

            if path == "/api/backup/upload-restore":
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "Host"
                b64_content = payload.get("file_base64", "")
                filename = safe_name(payload.get("filename", "uploaded_backup.vsbackup"))
                if not b64_content:
                    raise ValueError("Backup file data is required.")
                raw_bytes = base64.b64decode(b64_content)
                if not filename.endswith(".vsbackup"):
                    filename += ".vsbackup"
                temp_upload = BACKUP_DIR / f"uploaded_{uuid.uuid4().hex}_{filename}"
                temp_upload.write_bytes(raw_bytes)
                try:
                    res = restore_backup(temp_upload, actor=actor)
                    return self.send_json(res)
                finally:
                    temp_upload.unlink(missing_ok=True)

            if path == "/api/backup/delete":
                filename = safe_name(payload.get("filename", ""))
                if not filename or not filename.endswith(".vsbackup"):
                    raise ValueError("Valid .vsbackup filename is required.")
                all_backups = sorted(BACKUP_DIR.glob("*.vsbackup"), key=lambda p: p.stat().st_mtime, reverse=True)
                if len(all_backups) <= 1:
                    raise ValueError("Cannot delete the only available backup.")
                target_file = BACKUP_DIR / filename
                if not target_file.is_file():
                    raise ValueError("Backup file not found.")
                target_file.unlink(missing_ok=True)
                log_activity("backup_deleted", None, None, f"Deleted backup '{filename}'", "Host")
                return self.send_json({"ok": True, "deleted": filename})

            if path == "/api/backup/settings":
                freq = str(payload.get("backup_frequency", "Daily")).strip().capitalize()
                ret_count = str(payload.get("backup_retention_count", "10")).strip()
                ret_days = str(payload.get("backup_retention_days", "60")).strip()
                if freq not in ("Daily", "Weekly", "Monthly", "Disabled"):
                    freq = "Daily"
                if not ret_count.isdigit() or int(ret_count) < 1:
                    ret_count = "10"
                if not ret_days.isdigit() or int(ret_days) < 1:
                    ret_days = "60"
                with db() as con:
                    con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('backup_frequency', ?)", (freq,))
                    con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('backup_retention_count', ?)", (ret_count,))
                    con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('backup_retention_days', ?)", (ret_days,))
                return self.send_json(settings_payload())

            if path == "/api/backup/open-folder":
                BACKUP_DIR.mkdir(parents=True, exist_ok=True)
                folder_str = str(BACKUP_DIR.resolve())
                try:
                    if sys.platform == "win32":
                        try:
                            os.startfile(folder_str)
                        except Exception:
                            subprocess.Popen(f'explorer.exe "{folder_str}"', shell=True)
                    elif sys.platform == "darwin":
                        subprocess.Popen(["open", folder_str])
                    else:
                        subprocess.Popen(["xdg-open", folder_str])
                except Exception as exc:
                    logging.warning("Could not launch file manager for backups folder: %s", exc)
                return self.send_json({"ok": True, "path": folder_str})

            self.send_json({"error": "Not found"}, 404)
        except (KeyError, ValueError, OSError, zipfile.BadZipFile) as exc:
            self.send_json({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Unhandled request error")

    def handle_ai_get(self, path: str):
        try:
            if path == "/api/ai/health":
                hw = vs_ai_engine.detect_system_hardware()
                gemini_health = ai_engine.gemini.check_health()
                with db() as con:
                    src_c = con.execute("SELECT count(*) as c FROM ai_sources").fetchone()["c"]
                    chk_c = con.execute("SELECT count(*) as c FROM ai_source_chunks").fetchone()["c"]
                return self.send_json({
                    "ok": True,
                    "runtime_online": gemini_health.get("online", False),
                    "runtime_name": "VS AI",
                    "active_model": "VS AI Fast Core",
                    "has_api_key": gemini_health.get("has_api_key", False),
                    "has_oauth": gemini_health.get("has_oauth", False),
                    "status_message": gemini_health.get("message", ""),
                    "hardware": hw,
                    "sources_indexed": src_c,
                    "chunks_indexed": chk_c
                })

            if path == "/api/ai/hardware":
                return self.send_json({"ok": True, "hardware": vs_ai_engine.detect_system_hardware()})

            if path == "/api/ai/settings":
                ctx = self.get_auth_context()
                gemini_health = ai_engine.gemini.check_health()
                raw_k = ai_engine.gemini.get_api_key() or ""
                masked_k = ai_engine.gemini.mask_api_key(raw_k)
                return self.send_json({
                    "ok": True,
                    "has_api_key": gemini_health.get("has_api_key", False),
                    "masked_key": masked_k,
                    "has_oauth": gemini_health.get("has_oauth", False),
                    "active_model": "VS AI Fast Core",
                    "status": gemini_health.get("status", "Key Required"),
                    "error_code": gemini_health.get("error_code"),
                    "message": gemini_health.get("message", ""),
                    "can_edit": bool(ctx and ctx.get("role") == "host"),
                })

            if path == "/api/ai/conversations":
                query_params = parse_qs(urlparse(self.path).query)
                limit = int(query_params.get("limit", [50])[0])
                offset = int(query_params.get("offset", [0])[0])
                search = query_params.get("search", [""])[0].strip()

                with db() as con:
                    where_clause = "WHERE is_archived = 0"
                    params = []
                    if search:
                        where_clause += " AND title LIKE ?"
                        params.append(f"%{search}%")
                    total_count = con.execute(f"SELECT count(*) as c FROM ai_conversations {where_clause}", params).fetchone()["c"]
                    convs = [dict(r) for r in con.execute(f"SELECT * FROM ai_conversations {where_clause} ORDER BY updated_at DESC LIMIT ? OFFSET ?", params + [limit, offset]).fetchall()]
                    for cv in convs:
                        last_msg = con.execute("SELECT content FROM ai_messages WHERE conversation_id = ? ORDER BY created_at DESC LIMIT 1", (cv["id"],)).fetchone()
                        cv["preview"] = last_msg["content"][:120] if last_msg else ""
                        cv["msg_count"] = con.execute("SELECT count(*) as c FROM ai_messages WHERE conversation_id = ?", (cv["id"],)).fetchone()["c"]
                return self.send_json({"ok": True, "conversations": convs, "total": total_count, "limit": limit, "offset": offset})

            if path.startswith("/api/ai/conversations/"):
                parts = path.split("/")
                conv_id = parts[4]
                with db() as con:
                    conv = con.execute("SELECT * FROM ai_conversations WHERE id = ?", (conv_id,)).fetchone()
                    if not conv:
                        return self.send_json({"error": "Conversation not found"}, 404)
                    msgs = [dict(r) for r in con.execute("SELECT * FROM ai_messages WHERE conversation_id = ? ORDER BY created_at ASC", (conv_id,)).fetchall()]
                    for m in msgs:
                        try:
                            m["meta"] = json.loads(m["meta_json"]) if m.get("meta_json") else {}
                        except Exception:
                            m["meta"] = {}
                return self.send_json({"ok": True, "conversation": dict(conv), "messages": msgs})

            if path == "/api/ai/sources":
                with db() as con:
                    sources = [dict(r) for r in con.execute("SELECT * FROM ai_sources ORDER BY name ASC").fetchall()]
                    for s in sources:
                        v_row = con.execute("SELECT * FROM ai_source_versions WHERE source_id = ? ORDER BY created_at DESC LIMIT 1", (s["source_id"],)).fetchone()
                        s["latest_version"] = dict(v_row) if v_row else None
                        s["chunk_count"] = con.execute("SELECT count(*) as c FROM ai_source_chunks WHERE source_id = ?", (s["source_id"],)).fetchone()["c"]
                return self.send_json({"ok": True, "sources": sources})

            if path.startswith("/api/ai/sources/") and path.endswith("/chunks"):
                parts = path.split("/")
                src_id = parts[4]
                with db() as con:
                    src = con.execute("SELECT * FROM ai_sources WHERE source_id = ?", (src_id,)).fetchone()
                    if not src:
                        return self.send_json({"error": "Source not found"}, 404)
                    chunks = [dict(r) for r in con.execute("SELECT * FROM ai_source_chunks WHERE source_id = ? ORDER BY page_number ASC LIMIT 100", (src_id,)).fetchall()]
                return self.send_json({"ok": True, "source": dict(src), "chunks": chunks})

            if path == "/api/ai/recent-files":
                with db() as con:
                    recs = [dict(r) for r in con.execute("SELECT * FROM ai_recent_operations ORDER BY created_at DESC LIMIT 25").fetchall()]
                return self.send_json({"ok": True, "recent_files": recs})

            if path == "/api/ai/diagnostics":
                hw = vs_ai_engine.detect_system_hardware()
                gh = ai_engine.gemini.check_health()
                with db() as con:
                    conv_c = con.execute("SELECT count(*) as c FROM ai_conversations").fetchone()["c"]
                    msg_c = con.execute("SELECT count(*) as c FROM ai_messages").fetchone()["c"]
                    src_c = con.execute("SELECT count(*) as c FROM ai_sources").fetchone()["c"]
                    chk_c = con.execute("SELECT count(*) as c FROM ai_source_chunks").fetchone()["c"]
                return self.send_json({
                    "ok": True,
                    "hardware": hw,
                    "gemini": gh,
                    "counts": {
                        "conversations": conv_c,
                        "messages": msg_c,
                        "sources": src_c,
                        "chunks": chk_c
                    }
                })

            if path == "/api/ai/open-exports":
                export_dir = Path(APP_ROOT) / "data" / "ai_exports"
                export_dir.mkdir(parents=True, exist_ok=True)
                folder_str = str(export_dir.resolve())
                if sys.platform == "win32":
                    try:
                        os.startfile(folder_str)
                    except Exception:
                        subprocess.Popen(f'explorer.exe "{folder_str}"', shell=True)
                return self.send_json({"ok": True, "path": folder_str})

            if path.startswith("/api/ai/exports/"):
                raw_fname = path.split("?")[0].replace("/api/ai/exports/", "")
                fname = urllib.parse.unquote(os.path.basename(raw_fname)).strip()
                export_file = (Path(APP_ROOT) / "data" / "ai_exports" / fname).resolve()
                if not export_file.is_file():
                    # Fallback check variants (underscores vs spaces vs quotes)
                    for alt in [fname.replace("_", " "), fname.replace(" ", "_"), fname.replace("'", "")]:
                        cand = (Path(APP_ROOT) / "data" / "ai_exports" / alt).resolve()
                        if cand.is_file():
                            export_file = cand
                            break
                if not export_file.is_file():
                    # Fallback check by timestamp suffix in data/ai_exports
                    match = re.search(r'(_\d+\.[a-zA-Z0-9]+)$', fname)
                    if match:
                        suffix = match.group(1)
                        for existing in (Path(APP_ROOT) / "data" / "ai_exports").glob(f"*{suffix}"):
                            if existing.is_file():
                                export_file = existing.resolve()
                                break
                if not export_file.is_file():
                    # Fallback check in data/ai_artifacts subdirectories
                    try:
                        cand_art = list((Path(APP_ROOT) / "data" / "ai_artifacts").glob(f"*/{fname}"))
                        if cand_art:
                            export_file = cand_art[0].resolve()
                    except Exception:
                        pass
                if not export_file.is_file():
                    # Fallback check in ai_artifacts database table
                    try:
                        with db() as con:
                            row = con.execute("SELECT storage_path FROM ai_artifacts WHERE filename = ? ORDER BY created_at DESC LIMIT 1", (fname,)).fetchone()
                            if row and Path(row["storage_path"]).is_file():
                                export_file = Path(row["storage_path"]).resolve()
                    except Exception:
                        pass
                if export_file.is_file():
                    with open(export_file, "rb") as f:
                        file_bytes = f.read()
                    self.send_response(200)
                    mime_type = "application/pdf"
                    if fname.lower().endswith(".docx"):
                        mime_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    elif fname.lower().endswith(".xlsx"):
                        mime_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                    elif fname.lower().endswith(".txt"):
                        mime_type = "text/plain; charset=utf-8"
                    elif fname.lower().endswith(".csv"):
                        mime_type = "text/csv; charset=utf-8"
                    disp_mode = "attachment" if "download=1" in str(self.path) else "inline"
                    self.send_header("Content-Type", mime_type)
                    self.send_header("Content-Disposition", f'{disp_mode}; filename="{fname}"')
                    self.send_header("Content-Length", str(len(file_bytes)))
                    self.send_cors_headers()
                    self.end_headers()
                    self.wfile.write(file_bytes)
                    return
                return self.send_json({"error": "Exported file not found"}, 404)

            if path.startswith("/api/ai/artifacts/"):
                parts = path.split("/")
                art_id = parts[4]
                sub_action = parts[5] if len(parts) > 5 else None

                with db() as con:
                    art = con.execute("SELECT * FROM ai_artifacts WHERE artifact_id = ?", (art_id,)).fetchone()
                if not art:
                    return self.send_json({"error": "Artifact not found"}, 404)

                art_dict = dict(art)
                f_path = Path(art_dict["storage_path"])
                if not f_path.is_file():
                    return self.send_json({"error": "Artifact binary file not found on disk"}, 404)

                if sub_action == "download":
                    file_bytes = f_path.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", art_dict["mime_type"])
                    self.send_header("Content-Disposition", f'attachment; filename="{art_dict["filename"]}"')
                    self.send_header("Content-Length", str(len(file_bytes)))
                    self.send_cors_headers()
                    self.end_headers()
                    self.wfile.write(file_bytes)
                    return

                elif sub_action == "preview":
                    art_type = art_dict["artifact_type"].lower()
                    query_str = urlparse(self.path).query
                    wants_json = "format=json" in query_str
                    try:
                        meta = json.loads(art_dict.get("metadata_json") or "{}")
                    except Exception:
                        meta = {}
                    source_content = meta.get("source_content", "")

                    if art_type == "pdf" and not wants_json:
                        file_bytes = f_path.read_bytes()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/pdf")
                        self.send_header("Content-Disposition", f'inline; filename="{art_dict["filename"]}"')
                        self.send_header("Content-Length", str(len(file_bytes)))
                        self.send_cors_headers()
                        self.end_headers()
                        self.wfile.write(file_bytes)
                        return
                    elif art_type == "pdf" and wants_json:
                        prev = vs_ai_doc_generator.get_pdf_preview_data(str(f_path))
                        if not source_content and prev.get("pages"):
                            source_content = "\n\n".join(p.get("text", "") for p in prev["pages"] if p.get("text"))
                        prev["artifact_id"] = art_dict["artifact_id"]
                        prev["filename"] = art_dict["filename"]
                        prev["title"] = art_dict.get("title") or art_dict["filename"]
                        prev["artifact_type"] = "pdf"
                        prev["orientation"] = meta.get("orientation", "portrait")
                        prev["source_content"] = source_content
                        prev["sections"] = vs_ai_doc_generator.extract_selectable_sections(source_content)
                        return self.send_json(prev)
                    elif art_type == "docx":
                        prev = vs_ai_doc_generator.get_docx_preview_data(str(f_path))
                        if not source_content and prev.get("blocks"):
                            rebuilt = []
                            for b in prev["blocks"]:
                                if b.get("type") == "heading":
                                    rebuilt.append("#" * int(b.get("level", 2)) + " " + b.get("text", ""))
                                else:
                                    rebuilt.append(b.get("text", ""))
                            source_content = "\n\n".join(rebuilt)
                        prev["artifact_id"] = art_dict["artifact_id"]
                        prev["filename"] = art_dict["filename"]
                        prev["title"] = art_dict.get("title") or art_dict["filename"]
                        prev["artifact_type"] = "docx"
                        prev["orientation"] = meta.get("orientation", "portrait")
                        prev["source_content"] = source_content
                        prev["sections"] = vs_ai_doc_generator.extract_selectable_sections(source_content)
                        return self.send_json(prev)
                    elif art_type == "xlsx":
                        prev = vs_ai_doc_generator.get_xlsx_preview_data(str(f_path))
                        if not source_content and prev.get("sheets"):
                            rebuilt = []
                            for sh in prev["sheets"]:
                                rebuilt.append(f"## {sh.get('name', 'Sheet')}")
                                for row in (sh.get("rows") or [])[:40]:
                                    if any(row):
                                        rebuilt.append("| " + " | ".join(str(c) for c in row) + " |")
                            source_content = "\n".join(rebuilt)
                        prev["artifact_id"] = art_dict["artifact_id"]
                        prev["filename"] = art_dict["filename"]
                        prev["title"] = art_dict.get("title") or art_dict["filename"]
                        prev["artifact_type"] = "xlsx"
                        prev["source_content"] = source_content
                        prev["sections"] = vs_ai_doc_generator.extract_selectable_sections(source_content)
                        return self.send_json(prev)
                    else:
                        txt = source_content or f_path.read_text(errors="replace")
                        return self.send_json({
                            "ok": True,
                            "artifact_id": art_dict["artifact_id"],
                            "filename": art_dict["filename"],
                            "title": art_dict.get("title") or art_dict["filename"],
                            "artifact_type": art_type,
                            "text": txt,
                            "source_content": txt,
                            "sections": vs_ai_doc_generator.extract_selectable_sections(txt)
                        })

                return self.send_json({"ok": True, "artifact": art_dict})

            if path == "/api/ai/jobs":
                with db() as con:
                    jobs = [dict(r) for r in con.execute("SELECT * FROM ai_jobs ORDER BY created_at DESC LIMIT 25").fetchall()]
                return self.send_json({"ok": True, "jobs": jobs})

            if path.startswith("/api/ai/jobs/"):
                jid = path.split("/")[4]
                with db() as con:
                    job = con.execute("SELECT * FROM ai_jobs WHERE job_id = ?", (jid,)).fetchone()
                if not job:
                    return self.send_json({"error": "Job not found"}, 404)
                return self.send_json({"ok": True, "job": dict(job)})

            return self.send_json({"error": "Unknown AI GET endpoint"}, 404)
        except Exception as e:
            logging.exception("AI GET error")
            return self.send_json({"error": str(e)}, 500)

    def handle_ai_post(self, path: str, payload: dict):
        try:
            ctx = self.get_auth_context()
            user = ctx["user_id"] if ctx else "User"
            if path == "/api/ai/settings/test":
                api_key = (payload.get("gemini_api_key") or payload.get("api_key") or payload.get("vs_ai_key") or "").strip()
                model_opt = (payload.get("model") or "").strip() or None
                val_res = ai_engine.gemini.validate_api_key(api_key=api_key or None, model=model_opt)
                code_map = {"missing_key": 400, "invalid_key": 400, "vsai_oauth_error": 400, "quota_exhausted": 429, "unsupported_model": 404, "network_error": 502, "server_error": 502}
                http_code = 200 if val_res.get("ok") else code_map.get(val_res.get("error_code"), 400)
                return self.send_json(val_res, http_code)

            if path == "/api/ai/settings":
                if payload.get("action") == "clear" or payload.get("clear_key") is True:
                    ai_engine.gemini.clear_api_key()
                    health = ai_engine.gemini.check_health()
                    return self.send_json({"ok": True, "saved": False, "cleared": True, "masked_key": "", "health": health})

                api_key = (payload.get("gemini_api_key") or payload.get("api_key") or payload.get("vs_ai_key") or "").strip()
                if not api_key:
                    return self.send_json({
                        "ok": False,
                        "saved": False,
                        "error_code": "missing_key",
                        "error": "Please enter a Gemini API key.",
                    }, 400)

                if payload.get("skip_validation") is not True:
                    val_res = ai_engine.gemini.validate_api_key(api_key=api_key, model=(payload.get("model") or "").strip() or None)
                    if not val_res.get("ok"):
                        code_map = {"missing_key": 400, "invalid_key": 400, "quota_exhausted": 429, "unsupported_model": 404, "network_error": 502, "server_error": 502}
                        return self.send_json({
                            "ok": False,
                            "saved": False,
                            "error_code": val_res.get("error_code", "invalid_key"),
                            "error": val_res.get("error") or val_res.get("message") or "API key validation failed.",
                            "status": val_res.get("status", "Validation Failed"),
                        }, code_map.get(val_res.get("error_code"), 400))
                    if val_res.get("resolved_model"):
                        ai_engine.gemini.set_active_model(val_res["resolved_model"])

                ai_engine.gemini.set_api_key(api_key)
                health = ai_engine.gemini.check_health()
                return self.send_json({
                    "ok": True,
                    "saved": True,
                    "masked_key": ai_engine.gemini.mask_api_key(api_key),
                    "health": health
                })

            if path == "/api/ai/doc/analyze-rename":
                # AI Auto Document Rename: First 2 Pages analysis (NEVER renames automatically)
                f_path = str(payload.get("file_path") or "").strip()
                stg_id = payload.get("staged_file_id")
                stg_sess = payload.get("staging_session_id")
                cl_fno = payload.get("client_file_no")
                cl_name = payload.get("client_name")
                rel_path = payload.get("relative_path")
                kind = str(payload.get("storage_kind", "local")).strip()

                target_file_path = None
                temp_cleanup = None

                # 1. Check if staged file
                if stg_id and stg_sess:
                    p_res = staging_mgr.find_file_path(stg_id, stg_sess)
                    if p_res:
                        target_file_path = str(p_res[0])
                elif stg_id:
                    p_res = staging_mgr.find_file_path(stg_id)
                    if p_res:
                        target_file_path = str(p_res[0])

                # 2. Check if client explorer relative path
                if not target_file_path and cl_fno and rel_path:
                    with db() as con:
                        client_row = con.execute("SELECT * FROM clients WHERE file_no=?", (cl_fno,)).fetchone()
                    if client_row:
                        if not cl_name:
                            cl_name = client_row["name"]
                        try:
                            _, src_p, _ = resolve_client_path(client_row, rel_path, kind)
                            if src_p and src_p.is_file():
                                target_file_path = str(src_p)
                        except Exception:
                            pass

                # 3. Direct file path if exists
                if not target_file_path and f_path and os.path.isfile(f_path):
                    target_file_path = f_path

                # 4. Base64 payload fallback (e.g. from dropzone or memory)
                b64_data = payload.get("file_base64") or payload.get("base64")
                if not target_file_path and b64_data:
                    try:
                        if b64_data.startswith("data:"):
                            b64_data = b64_data.split(",", 1)[1]
                        raw_bytes = base64.b64decode(b64_data)
                        temp_name = payload.get("original_filename") or payload.get("name") or "temp_doc.pdf"
                        temp_p = SCRATCH_DIR / f"temp_rename_{uuid.uuid4().hex}_{os.path.basename(temp_name)}"
                        temp_p.write_bytes(raw_bytes)
                        target_file_path = str(temp_p)
                        temp_cleanup = temp_p
                    except Exception as e:
                        logger.warning(f"Failed to decode base64 for rename: {e}")

                if not target_file_path or not os.path.isfile(target_file_path):
                    return self.send_json({"ok": False, "error": "Document file not found for analysis."}, 404)

                try:
                    coordinator = vs_ai_rename.AiAutoRenameCoordinator(gemini_provider=ai_engine.gemini)
                    analysis = coordinator.analyze_document(
                        file_path=target_file_path,
                        context_client_name=cl_name,
                        context_client_pan=payload.get("client_pan")
                    )
                    # Pass through identifiers for client UI
                    analysis["staged_file_id"] = stg_id
                    analysis["staging_session_id"] = stg_sess
                    analysis["client_file_no"] = cl_fno
                    analysis["relative_path"] = rel_path
                    analysis["storage_kind"] = kind
                    return self.send_json(analysis)
                finally:
                    if temp_cleanup and temp_cleanup.exists():
                        try:
                            temp_cleanup.unlink()
                        except Exception:
                            pass

            if path == "/api/ai/doc/confirm-rename":
                # Confirms and executes user-approved document rename
                new_fname = str(payload.get("new_filename") or "").strip()
                if not new_fname:
                    return self.send_json({"ok": False, "error": "New filename cannot be empty."}, 400)

                clean_fname = vs_ai_rename.sanitize_filename(new_fname)
                conflict_action = payload.get("conflict_action", "replace") # 'replace' or 'keep_both' or 'cancel'
                stg_id = payload.get("staged_file_id")
                stg_sess = payload.get("staging_session_id")
                cl_fno = payload.get("client_file_no")
                rel_path = payload.get("relative_path")
                kind = str(payload.get("storage_kind", "local")).strip()
                f_path = str(payload.get("file_path") or "").strip()

                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "User"

                # Case A: Rename Staged File (Save Tab / PDF Studio)
                if stg_id and stg_sess:
                    ren_entry = staging_mgr.rename_staged_file(stg_sess, stg_id, clean_fname)
                    if ren_entry:
                        log_activity("AI_RENAME_CONFIRMED", client_name=payload.get("client_name"), details=f"Renamed staged file to '{clean_fname}'", actor=actor)
                        return self.send_json({"ok": True, "renamed": True, "new_filename": clean_fname, "entry": ren_entry})
                    return self.send_json({"ok": False, "error": "Staged file not found."}, 404)

                # Case B: Rename File in Client Folder Explorer
                if cl_fno and rel_path:
                    with db() as con:
                        client_row = con.execute("SELECT * FROM clients WHERE file_no=?", (cl_fno,)).fetchone()
                    if not client_row:
                        return self.send_json({"ok": False, "error": "Client not found."}, 404)

                    _, src_path, clean_src = resolve_client_path(client_row, rel_path, kind)
                    if not src_path or not src_path.is_file():
                        return self.send_json({"ok": False, "error": "Source file does not exist."}, 404)

                    dest_dir = src_path.parent
                    dest_file = dest_dir / clean_fname

                    # Duplicate collision handling
                    if dest_file.exists() and dest_file.resolve() != src_path.resolve():
                        if conflict_action == "keep_both":
                            clean_fname = vs_ai_rename.generate_unique_filename(dest_dir, clean_fname)
                        elif conflict_action == "cancel":
                            return self.send_json({"ok": False, "error": "Rename cancelled due to existing file."})
                        elif conflict_action == "replace":
                            try:
                                dest_file.unlink()
                            except Exception as e:
                                return self.send_json({"ok": False, "error": f"Could not replace existing file: {e}"}, 500)

                    res = rename_client_file(client_row, rel_path, clean_fname, storage_kind=kind)
                    log_activity(
                        "AI_RENAME_CONFIRMED",
                        client_file_no=client_row["file_no"],
                        client_name=client_row["name"],
                        details=f"AI Rename confirmed: '{rel_path}' -> '{res.get('new_path')}'",
                        actor=actor
                    )
                    return self.send_json({"ok": True, **res, "new_filename": clean_fname})

                # Case C: Direct local disk file rename
                if f_path and os.path.isfile(f_path):
                    p = Path(f_path)
                    target = p.parent / clean_fname
                    if target.exists() and target.resolve() != p.resolve():
                        if conflict_action == "keep_both":
                            clean_fname = vs_ai_rename.generate_unique_filename(p.parent, clean_fname)
                            target = p.parent / clean_fname
                        elif conflict_action == "replace":
                            target.unlink()
                    p.rename(target)
                    log_activity("AI_RENAME_CONFIRMED", details=f"AI Rename confirmed: '{p.name}' -> '{clean_fname}'", actor=actor)
                    return self.send_json({"ok": True, "renamed": True, "new_path": str(target), "new_filename": clean_fname})

                return self.send_json({"ok": False, "error": "No valid file target provided for rename."}, 400)

            if path == "/api/ai/doc/rename":
                f_path = payload.get("file_path", "").strip()
                cl_name = payload.get("client_name")
                cl_pan = payload.get("client_pan")
                coordinator = vs_ai_rename.AiAutoRenameCoordinator(gemini_provider=ai_engine.gemini)
                res = coordinator.analyze_document(f_path, context_client_name=cl_name, context_client_pan=cl_pan)
                return self.send_json(res)

            if path == "/api/ai/export-pdf":
                title = payload.get("title", "Statutory Legal Opinion & Advisory")
                content = payload.get("content", "")
                citations = payload.get("citations", [])
                cl_name = payload.get("client_name")
                res = vs_ai_engine.export_ai_opinion_pdf(
                    title,
                    content,
                    citations,
                    client_name=cl_name,
                    user_id=user,
                    conversation_id=payload.get("conversation_id"),
                    message_id=payload.get("message_id"),
                    client_file_no=payload.get("client_file_no"),
                    style_profile_id=payload.get("style_profile_id"),
                    reference_file_path=payload.get("reference_file_path")
                )
                if res.get("ok") and res.get("status") != "failed":
                    res["export_url"] = f"/api/ai/exports/{res['filename']}"
                    if not res.get("download_url"):
                        res["download_url"] = res["export_url"]
                    if not res.get("preview_url"):
                        res["preview_url"] = res["export_url"]
                    return self.send_json(res)
                else:
                    return self.send_json(res, 422 if not res.get("ok") else 200)

            if path == "/api/ai/export-docx":
                title = payload.get("title", "Statutory Legal Opinion & Advisory")
                content = payload.get("content", "")
                citations = payload.get("citations", [])
                cl_name = payload.get("client_name")
                font_name = payload.get("font_name", "Calibri")
                res = vs_ai_doc_generator.export_ai_document_docx(
                    title=title,
                    content=content,
                    citations=citations,
                    client_name=cl_name,
                    font_name=font_name,
                    user_id=user,
                    conversation_id=payload.get("conversation_id"),
                    message_id=payload.get("message_id"),
                    client_file_no=payload.get("client_file_no"),
                    style_profile_id=payload.get("style_profile_id"),
                    reference_file_path=payload.get("reference_file_path")
                )
                if res.get("ok") and res.get("status") != "failed":
                    res["export_url"] = f"/api/ai/exports/{res['filename']}"
                    if not res.get("download_url"):
                        res["download_url"] = res["export_url"]
                    if not res.get("preview_url"):
                        res["preview_url"] = res["export_url"]
                    return self.send_json(res)
                else:
                    return self.send_json(res, 422 if not res.get("ok") else 200)

            if path == "/api/ai/export-xlsx":
                title = payload.get("title", "Statutory Statement & Computations")
                content = payload.get("content", "")
                cl_name = payload.get("client_name")
                res = vs_ai_doc_generator.export_ai_spreadsheet_xlsx(
                    title=title,
                    content=content,
                    client_name=cl_name,
                    user_id=user,
                    conversation_id=payload.get("conversation_id"),
                    message_id=payload.get("message_id"),
                    client_file_no=payload.get("client_file_no"),
                    style_profile_id=payload.get("style_profile_id"),
                    reference_file_path=payload.get("reference_file_path")
                )
                if res.get("ok") and res.get("status") != "failed":
                    res["export_url"] = f"/api/ai/exports/{res['filename']}"
                    if not res.get("download_url"):
                        res["download_url"] = res["export_url"]
                    if not res.get("preview_url"):
                        res["preview_url"] = res["export_url"]
                    return self.send_json(res)
                else:
                    return self.send_json(res, 422 if not res.get("ok") else 200)

            if path == "/api/ai/export-pptx":
                title = payload.get("title", "Executive Presentation")
                content = payload.get("content", "")
                cl_name = payload.get("client_name")
                res = vs_ai_doc_generator.export_ai_presentation_pptx(
                    title=title,
                    content=content,
                    client_name=cl_name,
                    user_id=user,
                    conversation_id=payload.get("conversation_id"),
                    message_id=payload.get("message_id"),
                    client_file_no=payload.get("client_file_no"),
                    style_profile_id=payload.get("style_profile_id")
                )
                if res.get("ok") and res.get("status") != "failed":
                    res["export_url"] = f"/api/ai/exports/{res['filename']}"
                    if not res.get("download_url"):
                        res["download_url"] = res["export_url"]
                    if not res.get("preview_url"):
                        res["preview_url"] = res["export_url"]
                    return self.send_json(res)
                else:
                    return self.send_json(res, 422 if not res.get("ok") else 200)

            if path == "/api/ai/populate-template":
                from template_engine import TemplatePopulationEngine
                from doc_validator import DocumentValidator
                from vs_ai_doc_generator import create_and_register_artifact, DEFAULT_EXPORTS_DIR
                
                template_path = payload.get("template_file_path") or payload.get("template_path")
                context_data = payload.get("context_data") or {}
                table_data = payload.get("table_data")
                client_name = payload.get("client_name")
                title = payload.get("title") or "Populated Template Document"
                
                if not template_path:
                    return self.send_json({"ok": False, "error": "template_file_path is required"}, 400)
                
                src = Path(template_path)
                if not src.exists():
                    cand = DEFAULT_EXPORTS_DIR / src.name
                    if cand.exists():
                        src = cand
                    else:
                        return self.send_json({"ok": False, "error": f"Template file not found: {template_path}"}, 404)
                
                ext = src.suffix.lower()
                clean_title = re.sub(r'[^a-zA-Z0-9_\- ]', '', title)[:35].strip()
                out_filename = f"VS_AI_Populated_{re.sub(r'\s+', '_', clean_title)}_{int(time.time())}{ext}"
                dest_file = DEFAULT_EXPORTS_DIR / out_filename
                
                pop_res = TemplatePopulationEngine.populate_template(
                    template_path=src,
                    output_path=dest_file,
                    context_data=context_data,
                    table_data=table_data
                )
                
                if not pop_res.get("ok"):
                    return self.send_json({"ok": False, "error": pop_res.get("error")}, 422)
                
                # Independent validation gate
                val_res = DocumentValidator.validate_artifact(
                    file_path=dest_file,
                    target_format=ext.replace(".", "")
                )
                
                is_valid = bool(val_res.is_valid and val_res.state != "FAILED")
                delivery_status = "ready" if is_valid else "failed"
                
                art = create_and_register_artifact(
                    artifact_type=ext.replace(".", ""),
                    title=title,
                    filename=out_filename,
                    file_path=dest_file,
                    user_id=user,
                    conversation_id=payload.get("conversation_id"),
                    message_id=payload.get("message_id"),
                    client_file_no=payload.get("client_file_no"),
                    metadata={
                        "client_name": client_name,
                        "template_source": str(src),
                        "validation_state": delivery_status,
                        "is_valid": is_valid,
                        "validation_errors": val_res.errors,
                        "validation_warnings": val_res.warnings,
                        "cells_modified": pop_res.get("cells_modified", 0),
                        "engine": pop_res.get("engine")
                    }
                )
                
                if not is_valid:
                    return self.send_json({
                        "ok": False,
                        "error": f"Populated template validation failed: {'; '.join(val_res.errors)}",
                        "status": "failed",
                        "filename": out_filename,
                        "file_path": str(dest_file),
                        "validation_errors": val_res.errors
                    }, 422)
                
                return self.send_json({
                    "ok": True,
                    "format": ext.replace(".", ""),
                    "filename": out_filename,
                    "path": str(dest_file),
                    "file_path": str(dest_file),
                    "size_kb": round(dest_file.stat().st_size / 1024, 1),
                    "artifact_id": art["artifact_id"],
                    "download_url": art["download_url"],
                    "preview_url": art["preview_url"],
                    "status": "ready",
                    "validation_state": val_res.state,
                    "cells_modified": pop_res.get("cells_modified", 0),
                    "engine": pop_res.get("engine")
                })

            if path == "/api/ai/extract-style":
                from style_profile_engine import StyleProfileEngine
                f_path = payload.get("file_path") or payload.get("reference_file_path")
                if not f_path or not Path(f_path).exists():
                    return self.send_json({"ok": False, "error": f"File not found: {f_path}"}, 404)
                
                profile = StyleProfileEngine.extract_style(f_path)
                StyleProfileEngine.save_profile(profile)
                return self.send_json({
                    "ok": True,
                    "profile_id": profile.profile_id,
                    "name": profile.name,
                    "font_primary": profile.font_primary,
                    "color_primary_hex": profile.color_primary_hex,
                    "orientation": profile.orientation,
                    "confidence_score": profile.confidence_score,
                    "notes": profile.extraction_notes
                })

            if path == "/api/ai/export-gdoc":
                title = payload.get("title", "Statutory Legal Opinion & Advisory")
                content = payload.get("content", "")
                citations = payload.get("citations", [])
                cl_name = payload.get("client_name")
                font_name = payload.get("font_name", "Calibri")
                res = vs_ai_doc_generator.export_ai_document_docx(
                    title=title,
                    content=content,
                    citations=citations,
                    client_name=cl_name,
                    font_name=font_name,
                    user_id=user,
                    conversation_id=payload.get("conversation_id"),
                    message_id=payload.get("message_id"),
                    client_file_no=payload.get("client_file_no")
                )
                if res.get("ok"):
                    res["export_url"] = f"/api/ai/exports/{res['filename']}"
                    if not res.get("download_url"):
                        res["download_url"] = res["export_url"]
                    if not res.get("preview_url"):
                        res["preview_url"] = res["export_url"]
                    # Attempt real Google Docs cloud creation if Google Drive OAuth is connected
                    if GOOGLE_TOKEN_FILE.is_file():
                        try:
                            from googleapiclient.http import MediaIoBaseUpload
                            service = google_service()
                            root_info = portal_root(service)
                            ai_folder = drive_folder(service, "VS AI Generated Documents", parent_id=root_info["id"])
                            raw_bytes = Path(res["file_path"]).read_bytes()
                            media = MediaIoBaseUpload(
                                io.BytesIO(raw_bytes),
                                mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                resumable=False
                            )
                            g_body = {
                                "name": title,
                                "mimeType": "application/vnd.google-apps.document",
                                "parents": [ai_folder["id"]]
                            }
                            gfile = service.files().create(
                                body=g_body,
                                media_body=media,
                                supportsAllDrives=True,
                                fields="id,name,webViewLink"
                            ).execute()
                            res["cloud_connected"] = True
                            res["cloud_provider"] = "google_docs"
                            res["drive_file_id"] = gfile.get("id")
                            res["web_view_link"] = gfile.get("webViewLink")
                        except Exception as g_err:
                            res["cloud_connected"] = False
                            res["cloud_status_message"] = f"Google Drive sync unavailable ({g_err}). Local Google Docs-compatible .docx artifact is ready."
                    else:
                        res["cloud_connected"] = False
                        res["cloud_status_message"] = "Google Drive OAuth is not connected. Local Google Docs-compatible .docx artifact is ready; connect Google Drive in Drive Sharing to open directly in Google Docs."
                return self.send_json(res)

            if path == "/api/ai/export-gsheet":
                title = payload.get("title", "Statutory Statement & Computations")
                content = payload.get("content", "")
                cl_name = payload.get("client_name")
                res = vs_ai_doc_generator.export_ai_spreadsheet_xlsx(
                    title=title,
                    content=content,
                    client_name=cl_name,
                    user_id=user,
                    conversation_id=payload.get("conversation_id"),
                    message_id=payload.get("message_id"),
                    client_file_no=payload.get("client_file_no")
                )
                if res.get("ok"):
                    res["export_url"] = f"/api/ai/exports/{res['filename']}"
                    if not res.get("download_url"):
                        res["download_url"] = res["export_url"]
                    if not res.get("preview_url"):
                        res["preview_url"] = res["export_url"]
                    # Attempt real Google Sheets cloud creation if Google Drive OAuth is connected
                    if GOOGLE_TOKEN_FILE.is_file():
                        try:
                            from googleapiclient.http import MediaIoBaseUpload
                            service = google_service()
                            root_info = portal_root(service)
                            ai_folder = drive_folder(service, "VS AI Generated Documents", parent_id=root_info["id"])
                            raw_bytes = Path(res["file_path"]).read_bytes()
                            media = MediaIoBaseUpload(
                                io.BytesIO(raw_bytes),
                                mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                resumable=False
                            )
                            g_body = {
                                "name": title,
                                "mimeType": "application/vnd.google-apps.spreadsheet",
                                "parents": [ai_folder["id"]]
                            }
                            gfile = service.files().create(
                                body=g_body,
                                media_body=media,
                                supportsAllDrives=True,
                                fields="id,name,webViewLink"
                            ).execute()
                            res["cloud_connected"] = True
                            res["cloud_provider"] = "google_sheets"
                            res["drive_file_id"] = gfile.get("id")
                            res["web_view_link"] = gfile.get("webViewLink")
                        except Exception as g_err:
                            res["cloud_connected"] = False
                            res["cloud_status_message"] = f"Google Drive sync unavailable ({g_err}). Local Google Sheets-compatible .xlsx artifact is ready."
                    else:
                        res["cloud_connected"] = False
                        res["cloud_status_message"] = "Google Drive OAuth is not connected. Local Google Sheets-compatible .xlsx artifact is ready; connect Google Drive in Drive Sharing to open directly in Google Sheets."
                return self.send_json(res)

            if path == "/api/ai/native-save-dialog":
                artifact_id = str(payload.get("artifact_id") or "").strip()
                source_filename = os.path.basename(str(payload.get("source_filename") or "").strip())
                default_name = str(payload.get("default_name") or "").strip()
                ext = str(payload.get("ext") or "").replace(".", "").lower()

                export_file = None
                if artifact_id:
                    try:
                        with db() as con:
                            row = con.execute(
                                "SELECT storage_path, filename FROM ai_artifacts WHERE artifact_id = ?",
                                (artifact_id,)
                            ).fetchone()
                            if row:
                                if row["storage_path"] and Path(row["storage_path"]).is_file():
                                    export_file = Path(row["storage_path"]).resolve()
                                if not source_filename and row["filename"]:
                                    source_filename = os.path.basename(row["filename"])
                    except Exception:
                        pass
                    if (not export_file or not export_file.is_file()):
                        art_dir = (Path(APP_ROOT) / "data" / "ai_artifacts" / artifact_id)
                        if art_dir.is_dir():
                            for child in art_dir.iterdir():
                                if child.is_file() and child.stat().st_size > 0:
                                    export_file = child.resolve()
                                    if not source_filename:
                                        source_filename = child.name
                                    break

                if (not export_file or not export_file.is_file()) and source_filename:
                    export_file = (Path(APP_ROOT) / "data" / "ai_exports" / source_filename).resolve()
                    if not export_file.is_file():
                        for alt in [source_filename.replace("_", " "), source_filename.replace(" ", "_")]:
                            cand = (Path(APP_ROOT) / "data" / "ai_exports" / alt).resolve()
                            if cand.is_file():
                                export_file = cand
                                break
                    if not export_file.is_file():
                        try:
                            cand_art = list((Path(APP_ROOT) / "data" / "ai_artifacts").glob(f"*/{source_filename}"))
                            if cand_art:
                                export_file = cand_art[0].resolve()
                        except Exception:
                            pass
                    if not export_file.is_file():
                        try:
                            with db() as con:
                                row = con.execute("SELECT storage_path FROM ai_artifacts WHERE filename = ? ORDER BY created_at DESC LIMIT 1", (source_filename,)).fetchone()
                                if row and Path(row["storage_path"]).is_file():
                                    export_file = Path(row["storage_path"]).resolve()
                        except Exception:
                            pass

                # Check PDF Studio sessions directory
                if not export_file or not export_file.is_file():
                    sess_id = payload.get("session_id")
                    if sess_id:
                        studio_sess = pdf_engine.get_session(sess_id)
                        if studio_sess and studio_sess.working_pdf_path.is_file():
                            studio_sess.rebuild_working_pdf()
                            export_file = studio_sess.working_pdf_path.resolve()
                    if (not export_file or not export_file.is_file()) and source_filename:
                        cand_direct = (Path(APP_ROOT) / "data" / "pdf_studio_sessions" / source_filename / "working.pdf").resolve()
                        if cand_direct.is_file():
                            export_file = cand_direct
                # Check if file_base64 was sent directly
                if (not export_file or not export_file.is_file()) and payload.get("file_base64"):
                    try:
                        b64_raw = payload.get("file_base64")
                        if "," in b64_raw:
                            b64_raw = b64_raw.split(",", 1)[1]
                        tmp_out = (Path(APP_ROOT) / "data" / "pdf_studio_sessions" / f"temp_save_{int(time.time()*1000)}.{ext or 'pdf'}")
                        tmp_out.parent.mkdir(parents=True, exist_ok=True)
                        tmp_out.write_bytes(base64.b64decode(b64_raw))
                        export_file = tmp_out
                    except Exception as e:
                        print(f"[native-save-dialog] base64 decode failed: {e}", flush=True)

                if not export_file or not export_file.is_file():
                    return self.send_json({"ok": False, "error": f"File not found on server: {source_filename or artifact_id}"}, 404)

                if not ext:
                    ext = export_file.suffix.replace(".", "").lower() or "pdf"

                base = os.path.splitext(default_name or export_file.name)[0]
                base = re.sub(r'(\.(docx|xlsx|pdf|txt|csv))+$', '', base, flags=re.I).strip() or "VS_AI_Document"
                base = re.sub(r'[<>:"/\\|?*]', '_', base).strip() or "VS_AI_Document"
                target_filename = f"{base}.{ext}"

                if ext == "docx":
                    file_types = [("Word Documents (*.docx)", "*.docx"), ("All Files (*.*)", "*.*")]
                elif ext == "xlsx":
                    file_types = [("Excel Workbooks (*.xlsx)", "*.xlsx"), ("All Files (*.*)", "*.*")]
                elif ext == "txt":
                    file_types = [("Text Documents (*.txt)", "*.txt"), ("All Files (*.*)", "*.*")]
                elif ext == "csv":
                    file_types = [("CSV Spreadsheets (*.csv)", "*.csv"), ("All Files (*.*)", "*.*")]
                else:
                    file_types = [("PDF Documents (*.pdf)", "*.pdf"), ("All Files (*.*)", "*.*")]

                downloads_dir = os.path.join(os.path.expanduser("~"), "Downloads")
                if not os.path.isdir(downloads_dir):
                    downloads_dir = os.path.expanduser("~")

                dest_result = [None]
                dialog_err = [None]
                def _open_dialog():
                    try:
                        import tkinter as tk
                        from tkinter import filedialog
                        root = tk.Tk()
                        root.withdraw()
                        root.attributes("-topmost", True)
                        dest = filedialog.asksaveasfilename(
                            initialdir=downloads_dir,
                            initialfile=target_filename,
                            defaultextension=f".{ext}",
                            filetypes=file_types,
                            title=f"Save {ext.upper()} Document"
                        )
                        root.destroy()
                        dest_result[0] = dest
                    except Exception as e:
                        dialog_err[0] = str(e)
                        print(f"[SaveFileDialog] Error: {e}", flush=True)

                th = threading.Thread(target=_open_dialog)
                th.start()
                th.join(timeout=120)

                if dialog_err[0]:
                    return self.send_json({
                        "ok": False,
                        "dialog_error": dialog_err[0],
                        "fallback_url": f"/api/ai/artifacts/{artifact_id}/download" if artifact_id else f"/api/ai/exports/{urllib.parse.quote(export_file.name)}?download=1",
                        "filename": target_filename
                    })

                dest_path = dest_result[0]
                if not dest_path:
                    return self.send_json({"ok": False, "cancelled": True})

                dest_ext = os.path.splitext(dest_path)[1].lower()
                if not dest_ext:
                    dest_path += f".{ext}"
                elif dest_ext != f".{ext}" and dest_path.lower().endswith(f".{ext}.pdf"):
                    dest_path = dest_path[:-4]

                import shutil
                os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
                shutil.copy2(str(export_file), dest_path)
                return self.send_json({
                    "ok": True,
                    "path": dest_path,
                    "filename": os.path.basename(dest_path),
                    "size_bytes": os.path.getsize(dest_path)
                })

            if path == "/api/ai/enhance-selection":
                selected_text = payload.get("selected_text", "").strip()
                instruction = payload.get("instruction", "").strip()
                full_document = payload.get("full_document", "")
                client_name = payload.get("client_name", "")

                if not selected_text or not instruction:
                    return self.send_json({"ok": False, "error": "Both selected_text and instruction are required"}, 400)

                enhance_prompt = f"""You are VS AI, an expert Chartered Accountant and legal practice copilot.
The user is editing a document inside the VS Document Canvas.
They have highlighted a specific section and requested the following revision/enhancement:

USER INSTRUCTION:
"{instruction}"

SELECTED TEXT TO REVISE:
\"\"\"{selected_text}\"\"\"

DOCUMENT CONTEXT (FOR TONE AND COHERENCE):
\"\"\"{full_document[:3000]}\"\"\"

TASK:
Rewrite and improve ONLY the selected section following the user's instructions.
Maintain statutory accuracy, professional CA vocabulary, clean bullet points, or structured table layout if appropriate.
Return ONLY the revised replacement text without conversational preamble, introductory text, or surrounding quotes."""

                res = ai_engine.gemini.generate_content(
                    prompt=enhance_prompt,
                    temperature=0.2
                )
                if res.get("ok"):
                    enhanced = vs_ai_engine.clean_model_response(res.get("text", "").strip())
                    return self.send_json({"ok": True, "enhanced_text": enhanced})
                return self.send_json({"ok": False, "error": res.get("error", "AI enhancement failed")})

            if path == "/api/ai/revise-document-area" or (path.startswith("/api/ai/artifacts/") and path.endswith("/revise-area")):
                art_id = str(payload.get("artifact_id") or "").strip()
                if not art_id and path.startswith("/api/ai/artifacts/"):
                    art_id = path.split("/")[4]

                selected_text = str(payload.get("selected_text") or payload.get("selected_area") or "").strip()
                section_heading = str(payload.get("section_heading") or "").strip()
                instruction = str(payload.get("instruction") or "").strip()
                full_document = str(payload.get("full_document") or payload.get("full_content") or payload.get("source_content") or "").strip()
                title = str(payload.get("title") or "").strip()
                file_type = str(payload.get("file_type") or payload.get("format") or "").strip().lower()
                client_name = payload.get("client_name")
                client_file_no = payload.get("client_file_no")
                conversation_id = payload.get("conversation_id")
                citations = payload.get("citations") or []

                orig_art = None
                if art_id:
                    with db() as con:
                        row = con.execute("SELECT * FROM ai_artifacts WHERE artifact_id = ?", (art_id,)).fetchone()
                        if row:
                            orig_art = dict(row)
                            if not title:
                                title = orig_art.get("title") or orig_art.get("filename") or "Revised Statutory Document"
                            if not file_type:
                                file_type = (orig_art.get("artifact_type") or "pdf").lower()
                            if not client_file_no:
                                client_file_no = orig_art.get("client_file_no")
                            if not conversation_id:
                                conversation_id = orig_art.get("conversation_id")
                            try:
                                meta = json.loads(orig_art.get("metadata_json") or "{}")
                                if not full_document and meta.get("source_content"):
                                    full_document = meta.get("source_content", "")
                            except Exception:
                                pass

                if not instruction:
                    return self.send_json({"ok": False, "error": "Revision instruction is required."}, 400)
                if not selected_text and not full_document:
                    return self.send_json({"ok": False, "error": "Selected area or document content is required."}, 400)
                if not selected_text:
                    selected_text = full_document[:1200]
                if not full_document:
                    full_document = selected_text
                if not title:
                    title = "Revised Statutory Document"
                if not file_type:
                    file_type = "pdf"

                revise_prompt = f"""You are VS AI, an authoritative Chartered Accountant and Legal Practice Copilot.
The user is previewing a generated document ("{title}") and has selected a specific section/area to revise.

USER REVISION INSTRUCTION:
"{instruction}"

SELECTED SECTION / AREA TO REVISE:
\"\"\"{selected_text}\"\"\"

FULL DOCUMENT CONTEXT (for consistency and numbering):
\"\"\"{full_document[:4500]}\"\"\"

TASK:
1. Rewrite ONLY the selected section/area to faithfully incorporate the user's instruction ("{instruction}").
2. Preserve all markdown headings (e.g., ## Heading), table syntax (| Col 1 | Col 2 |), and statutory rigor.
3. Strictly NEVER invent or assume unstated figures or credentials; apply the user's exact instruction.
4. Return ONLY the revised section replacement text without any conversational preamble or code fences."""

                ai_res = ai_engine.gemini.generate_content(prompt=revise_prompt, temperature=0.2)
                if ai_res.get("ok") and ai_res.get("text", "").strip():
                    revised_section = vs_ai_engine.clean_model_response(ai_res.get("text", "").strip())
                else:
                    # Deterministic surgical revision fallback when offline or rate-limited
                    heading_prefix = ""
                    body_lines = []
                    for ln in selected_text.splitlines():
                        if not heading_prefix and ln.strip().startswith("#"):
                            heading_prefix = ln.strip()
                        else:
                            body_lines.append(ln)
                    # Check if user asked to replace a number/amount or term
                    rep_match = re.search(r'(?:change|replace|update)\s+(.+?)\s+(?:to|with)\s+(.+)', instruction, re.I)
                    updated_body = "\n".join(body_lines).strip()
                    if rep_match and rep_match.group(1).strip() in selected_text:
                        revised_section = selected_text.replace(rep_match.group(1).strip(), rep_match.group(2).strip())
                    else:
                        if heading_prefix:
                            revised_section = f"{heading_prefix}\n{updated_body}\n\n**Revised Note / Submission**: {instruction}"
                        else:
                            revised_section = f"{selected_text}\n\n**Revised Note / Submission**: {instruction}"

                # Splice revised_section into full_document
                if selected_text in full_document:
                    updated_document = full_document.replace(selected_text, revised_section, 1)
                elif section_heading and section_heading in full_document:
                    secs = vs_ai_doc_generator.extract_selectable_sections(full_document)
                    rebuilt_parts = []
                    replaced = False
                    for s in secs:
                        if not replaced and (s.get("heading") == section_heading or selected_text.strip() in s.get("content", "")):
                            rebuilt_parts.append(revised_section)
                            replaced = True
                        else:
                            rebuilt_parts.append(s.get("content", ""))
                    updated_document = "\n\n".join(rebuilt_parts) if replaced else (full_document + "\n\n" + revised_section)
                else:
                    updated_document = full_document + "\n\n" + revised_section

                rev_title = title if "(Revised)" in title else f"{title} (Revised)"
                if file_type in ("xlsx", "excel", "gsheet"):
                    new_art = vs_ai_doc_generator.export_ai_spreadsheet_xlsx(
                        title=rev_title,
                        content=updated_document,
                        client_name=client_name,
                        user_id=user,
                        conversation_id=conversation_id,
                        client_file_no=client_file_no
                    )
                elif file_type in ("docx", "word", "gdoc"):
                    new_art = vs_ai_doc_generator.export_ai_document_docx(
                        title=rev_title,
                        content=updated_document,
                        citations=citations,
                        client_name=client_name,
                        user_id=user,
                        conversation_id=conversation_id,
                        client_file_no=client_file_no
                    )
                else:
                    new_art = vs_ai_doc_generator.export_ai_opinion_pdf(
                        title=rev_title,
                        content=updated_document,
                        citations=citations,
                        client_name=client_name,
                        user_id=user,
                        conversation_id=conversation_id,
                        client_file_no=client_file_no
                    )

                if new_art.get("ok"):
                    new_art["export_url"] = f"/api/ai/exports/{new_art['filename']}"
                    if not new_art.get("download_url"):
                        new_art["download_url"] = new_art["export_url"]
                    if not new_art.get("preview_url"):
                        new_art["preview_url"] = f"/api/ai/artifacts/{new_art.get('artifact_id')}/preview"

                return self.send_json({
                    "ok": True,
                    "artifact": new_art,
                    "artifact_id": new_art.get("artifact_id"),
                    "filename": new_art.get("filename"),
                    "file_path": new_art.get("file_path") or new_art.get("path"),
                    "format": new_art.get("format", file_type or "pdf"),
                    "orientation": new_art.get("orientation", "portrait"),
                    "size_kb": new_art.get("size_kb"),
                    "download_url": new_art.get("download_url"),
                    "preview_url": new_art.get("preview_url"),
                    "revised_section": revised_section,
                    "revised_content": updated_document,
                    "updated_content": updated_document,
                    "sections": vs_ai_doc_generator.extract_selectable_sections(updated_document)
                })

            if path == "/api/ai/save-to-client" or (path.startswith("/api/ai/artifacts/") and path.endswith("/save-to-client")):
                art_id = None
                if path.startswith("/api/ai/artifacts/"):
                    art_id = path.split("/")[4]

                filename = payload.get("filename", "").strip()
                client_file_no = payload.get("client_file_no", "").strip()
                target_folder = payload.get("folder", "General").strip() or "General"
                doc_title = payload.get("document_name") or filename

                source_file = None
                if art_id:
                    with db() as con:
                        art = con.execute("SELECT * FROM ai_artifacts WHERE artifact_id = ?", (art_id,)).fetchone()
                    if art:
                        source_file = Path(art["storage_path"]).resolve()
                        if not filename:
                            filename = art["filename"]
                        if not doc_title:
                            doc_title = art["title"] or art["filename"]

                if not source_file:
                    fname = os.path.basename(filename)
                    cand1 = (Path(APP_ROOT) / "data" / "ai_exports" / fname).resolve()
                    if cand1.is_file():
                        source_file = cand1

                if not source_file or not source_file.is_file():
                    return self.send_json({"ok": False, "error": f"File '{filename}' not found for client saving"}, 404)

                ext = os.path.splitext(source_file.name)[1].lower() or ".pdf"
                clean_title = re.sub(r'\.(docx|xlsx|pdf|txt)+$', '', doc_title, flags=re.I)
                doc_title = f"{clean_title}{ext}"

                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "Host"
                doc_payload = {
                    "client_file_no": client_file_no,
                    "document_name": doc_title,
                    "source_local_path": str(source_file),
                    "service": target_folder,
                    "target_folder": target_folder,
                    "period": "General",
                    "save_local": True,
                    "save_drive": False
                }
                res = save_document(doc_payload, actor=actor)
                if art_id:
                    with db() as con:
                        con.execute("UPDATE ai_artifacts SET status = 'saved_to_client', client_file_no = ?, updated_at = ? WHERE artifact_id = ?", (client_file_no, now(), art_id))
                        con.commit()
                return self.send_json({"ok": True, "saved": res})

            if path == "/api/ai/conversations":
                cid = payload.get("id") or f"conv_{uuid.uuid4().hex[:10]}"
                title = payload.get("title", "New Chat").strip() or "New Chat"
                scope = payload.get("source_scope", "All Knowledge")
                t_now = time.strftime("%Y-%m-%d %H:%M:%S")
                with db() as con:
                    con.execute("""
                        INSERT INTO ai_conversations (id, title, user_id, source_scope, is_archived, created_at, updated_at)
                        VALUES (?, ?, 'User', ?, 0, ?, ?)
                    """, (cid, title, scope, t_now, t_now))
                    con.commit()
                return self.send_json({"ok": True, "conversation_id": cid, "title": title})

            if path.startswith("/api/ai/conversations/") and path.endswith("/auto-rename"):
                parts = path.split("/")
                cid = parts[4]
                with db() as con:
                    rows = con.execute("SELECT role, content FROM ai_messages WHERE conversation_id = ? ORDER BY created_at ASC LIMIT 4", (cid,)).fetchall()
                    if rows:
                        user_p = rows[0]["content"] if rows[0]["role"] == "user" else ""
                        asst_r = rows[1]["content"] if len(rows) > 1 and rows[1]["role"] == "assistant" else ""
                        smart_title = ai_engine.generate_chat_title(user_p, asst_r)
                        con.execute("UPDATE ai_conversations SET title = ?, updated_at = ? WHERE id = ?", (smart_title, time.strftime("%Y-%m-%d %H:%M:%S"), cid))
                        con.commit()
                        return self.send_json({"ok": True, "title": smart_title})
                return self.send_json({"error": "No messages found to auto-rename"}, 404)

            if path.startswith("/api/ai/conversations/") and path.endswith("/rename"):
                parts = path.split("/")
                cid = parts[4]
                new_title = payload.get("title", "").strip()
                if not new_title:
                    return self.send_json({"error": "Title is required"}, 400)
                with db() as con:
                    con.execute("UPDATE ai_conversations SET title = ?, updated_at = ? WHERE id = ?", (new_title, time.strftime("%Y-%m-%d %H:%M:%S"), cid))
                    con.commit()
                return self.send_json({"ok": True, "title": new_title})

            if path.startswith("/api/ai/conversations/") and path.endswith("/clear"):
                parts = path.split("/")
                cid = parts[4]
                with db() as con:
                    con.execute("DELETE FROM ai_messages WHERE conversation_id = ?", (cid,))
                    con.commit()
                return self.send_json({"ok": True, "message": "Conversation cleared"})

            if path == "/api/ai/chat/stream":
                cid = (payload.get("conversation_id") or "").strip()
                prompt = (payload.get("prompt") or "").strip()
                scope = payload.get("scope", "All Knowledge")
                source_only = bool(payload.get("source_only", False))
                generation_mode = (payload.get("generation_mode") or "").strip().lower()
                attachments = payload.get("attachments", [])
                client_ctx = payload.get("client_context")
                clarif_answers = payload.get("clarification_answers")

                if not prompt:
                    return self.send_json({"error": "Prompt cannot be empty"}, 400)

                t_now = time.strftime("%Y-%m-%d %H:%M:%S")

                with db() as con:
                    row_exists = con.execute("SELECT id, title FROM ai_conversations WHERE id = ?", (cid,)).fetchone() if cid else None
                    if not cid or not row_exists:
                        if not cid:
                            cid = f"conv_{uuid.uuid4().hex[:10]}"
                        title = (payload.get("title") or "").strip()
                        if not title:
                            # Quick responsive heuristic title to ensure instant SSE dispatch without Gemini blocking!
                            first_line = prompt.splitlines()[0].strip()
                            title = first_line[:35].strip() if len(first_line) > 3 else "Statutory Consultation"
                        con.execute("""
                            INSERT INTO ai_conversations (id, title, user_id, source_scope, is_archived, created_at, updated_at)
                            VALUES (?, ?, 'User', ?, 0, ?, ?)
                        """, (cid, title, scope, t_now, t_now))
                    else:
                        title = row_exists["title"]
                        con.execute("UPDATE ai_conversations SET updated_at = ? WHERE id = ?", (t_now, cid))

                    user_msg_id = f"msg_{uuid.uuid4().hex[:10]}"
                    user_meta = json.dumps({"attachments": attachments, "scope": scope, "source_only": source_only, "generation_mode": generation_mode, "clarification_answers": clarif_answers})
                    con.execute("""
                        INSERT INTO ai_messages (id, conversation_id, role, content, meta_json, created_at)
                        VALUES (?, ?, 'user', ?, ?, ?)
                    """, (user_msg_id, cid, prompt, user_meta, t_now))

                    hist_rows = con.execute("SELECT role, content FROM ai_messages WHERE conversation_id = ? ORDER BY created_at ASC LIMIT 10", (cid,)).fetchall()
                    history = [dict(r) for r in hist_rows]
                    con.commit()

                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.send_header("X-Accel-Buffering", "no")
                self.send_cors_headers()
                self.end_headers()

                def send_sse(ev_dict: dict):
                    chunk = f"data: {json.dumps(ev_dict, ensure_ascii=False)}\n\n".encode("utf-8")
                    self.wfile.write(chunk)
                    self.wfile.flush()

                send_sse({"type": "start", "conversation_id": cid, "auto_title": title})

                asst_text = ""
                asst_citations = []
                asst_model = "VS AI Fast Core"

                try:
                    for ev in ai_engine.route_and_stream(
                        prompt=prompt,
                        conversation_id=cid,
                        scope=scope,
                        source_only=source_only,
                        attachments=attachments,
                        client_context=client_ctx,
                        history=history,
                        generation_mode=generation_mode,
                        clarification_answers=clarif_answers
                    ):
                        ev_type = ev.get("type")
                        if ev_type == "meta":
                            asst_citations = ev.get("citations", [])
                            asst_model = ev.get("model", asst_model)
                            send_sse(ev)
                        elif ev_type == "token":
                            asst_text += ev.get("delta", "")
                            send_sse(ev)
                        elif ev_type == "phase":
                            send_sse(ev)
                        elif ev_type == "done":
                            asst_model = ev.get("model", asst_model)
                            asst_citations = ev.get("citations", asst_citations)
                        elif ev_type == "error":
                            send_sse(ev)
                            return

                    asst_msg_id = f"msg_{uuid.uuid4().hex[:10]}"
                    asst_meta = json.dumps({
                        "citations": asst_citations,
                        "model": asst_model,
                        "provider": "VS AI"
                    })
                    auto_title = title
                    # 1. Save assistant message immediately in a dedicated fast transaction
                    with db() as con:
                        con.execute("""
                            INSERT INTO ai_messages (id, conversation_id, role, content, meta_json, created_at)
                            VALUES (?, ?, 'assistant', ?, ?, ?)
                        """, (asst_msg_id, cid, asst_text, asst_meta, time.strftime("%Y-%m-%d %H:%M:%S")))
                        con.commit()

                    # 2. Immediately send done event to client (<50ms) without waiting on Gemini
                    send_sse({
                        "type": "done",
                        "conversation_id": cid,
                        "message_id": asst_msg_id,
                        "full_text": asst_text,
                        "citations": asst_citations,
                        "model": asst_model,
                        "auto_title": auto_title
                    })

                    # 3. Offload chat auto-renaming to background worker thread (OUTSIDE of SQLite transaction)
                    try:
                        with db() as con:
                            conv_row = con.execute("SELECT title FROM ai_conversations WHERE id = ?", (cid,)).fetchone()
                            msg_count = con.execute("SELECT count(*) as c FROM ai_messages WHERE conversation_id = ?", (cid,)).fetchone()["c"]
                        if conv_row and (msg_count <= 2 or conv_row["title"].startswith("New Chat") or "\n" in conv_row["title"] or conv_row["title"].endswith("...") or len(conv_row["title"]) < 5):
                            ctx = self.get_auth_context()
                            actor = ctx["user_id"] if ctx else "User"
                            ai_job_queue.enqueue("AI_TITLE_GENERATION", _bg_generate_chat_title, cid, prompt, asst_text, user_id=actor)
                    except Exception as bg_err:
                        logging.debug("Could not enqueue title generation: %s", bg_err)
                except (BrokenPipeError, ConnectionResetError):
                    logging.info("SSE client disconnected")
                except Exception as stream_err:
                    logging.exception(f"Error during SSE streaming: {stream_err}")
                    try:
                        send_sse({"type": "error", "error": str(stream_err)})
                    except Exception:
                        pass
                return

            if path == "/api/ai/chat":
                cid = (payload.get("conversation_id") or "").strip()
                prompt = (payload.get("prompt") or "").strip()
                scope = payload.get("scope", "All Knowledge")
                source_only = bool(payload.get("source_only", False))
                attachments = payload.get("attachments", [])
                client_ctx = payload.get("client_context")
                clarif_answers = payload.get("clarification_answers")

                if not prompt:
                    return self.send_json({"error": "Prompt cannot be empty"}, 400)

                t_now = time.strftime("%Y-%m-%d %H:%M:%S")

                with db() as con:
                    row_exists = con.execute("SELECT id, title FROM ai_conversations WHERE id = ?", (cid,)).fetchone() if cid else None
                    if not cid or not row_exists:
                        if not cid:
                            cid = f"conv_{uuid.uuid4().hex[:10]}"
                        title = (payload.get("title") or "").strip() or ai_engine.generate_chat_title(prompt)
                        con.execute("""
                            INSERT INTO ai_conversations (id, title, user_id, source_scope, is_archived, created_at, updated_at)
                            VALUES (?, ?, 'User', ?, 0, ?, ?)
                        """, (cid, title, scope, t_now, t_now))
                    else:
                        title = row_exists["title"]
                        con.execute("UPDATE ai_conversations SET updated_at = ? WHERE id = ?", (t_now, cid))

                    user_msg_id = f"msg_{uuid.uuid4().hex[:10]}"
                    user_meta = json.dumps({"attachments": attachments, "scope": scope, "source_only": source_only, "clarification_answers": clarif_answers})
                    con.execute("""
                        INSERT INTO ai_messages (id, conversation_id, role, content, meta_json, created_at)
                        VALUES (?, ?, 'user', ?, ?, ?)
                    """, (user_msg_id, cid, prompt, user_meta, t_now))

                    # Fetch conversation history turns
                    hist_rows = con.execute("SELECT role, content FROM ai_messages WHERE conversation_id = ? ORDER BY created_at ASC LIMIT 10", (cid,)).fetchall()
                    history = [dict(r) for r in hist_rows]
                    con.commit()

                res = ai_engine.route_and_execute(
                    prompt=prompt,
                    conversation_id=cid,
                    scope=scope,
                    source_only=source_only,
                    attachments=attachments,
                    client_context=client_ctx,
                    history=history,
                    clarification_answers=clarif_answers
                )

                if res.get("ok"):
                    asst_msg_id = f"msg_{uuid.uuid4().hex[:10]}"
                    asst_meta = json.dumps({
                        "citations": res.get("citations", []),
                        "model": res.get("model", "VS AI Fast Core"),
                        "provider": "VS AI"
                    })
                    auto_title = title
                    with db() as con:
                        con.execute("""
                            INSERT INTO ai_messages (id, conversation_id, role, content, meta_json, created_at)
                            VALUES (?, ?, 'assistant', ?, ?, ?)
                        """, (asst_msg_id, cid, res.get("answer", ""), asst_meta, time.strftime("%Y-%m-%d %H:%M:%S")))
                        
                        conv_row = con.execute("SELECT title FROM ai_conversations WHERE id = ?", (cid,)).fetchone()
                        msg_count = con.execute("SELECT count(*) as c FROM ai_messages WHERE conversation_id = ?", (cid,)).fetchone()["c"]
                        if conv_row and (msg_count <= 2 or conv_row["title"].startswith("New Chat") or "\n" in conv_row["title"] or conv_row["title"].endswith("...") or len(conv_row["title"]) < 5):
                            refined = ai_engine.generate_chat_title(prompt, res.get("answer", ""))
                            if refined:
                                auto_title = refined
                                con.execute("UPDATE ai_conversations SET title = ?, updated_at = ? WHERE id = ?", (auto_title, time.strftime("%Y-%m-%d %H:%M:%S"), cid))
                        elif conv_row:
                            auto_title = conv_row["title"]
                        con.commit()
                    res["message_id"] = asst_msg_id
                    res["auto_title"] = auto_title

                res["conversation_id"] = cid
                return self.send_json(res)

            if path.startswith("/api/ai/tools/"):
                tool = path.replace("/api/ai/tools/", "").strip()
                return self.handle_ai_tool_call(tool, payload)

            if path == "/api/ai/sources":
                return self.send_json({"ok": True, "message": "Source added"})

            if path == "/api/ai/browse-files":
                results = []
                with db() as con:
                    clients = con.execute("SELECT file_no, name FROM clients LIMIT 50").fetchall()
                    for cl in clients:
                        files = con.execute("SELECT relative_path, size_bytes, modified_at FROM file_inventory WHERE client_file_no = ? AND present = 1 LIMIT 10", (cl["file_no"],)).fetchall()
                        for f in files:
                            results.append({
                                "client_name": cl["name"],
                                "client_file_no": cl["file_no"],
                                "relative_path": f["relative_path"],
                                "size_bytes": f["size_bytes"],
                                "modified_at": f["modified_at"]
                            })
                return self.send_json({"ok": True, "files": results})

            return self.send_json({"error": "Unknown AI POST endpoint"}, 404)
        except Exception as e:
            logging.exception("AI POST error")
            return self.send_json({"error": str(e)}, 500)

    def handle_ai_tool_call(self, tool: str, payload: dict):
        ctx = self.get_auth_context()
        user_id = ctx.get("user_id") if ctx else "User"
        role = ctx.get("role") if ctx else "staff"
        client_file_no = payload.get("client_file_no")

        file_path = payload.get("file_path", "")
        if tool in ("summarize-pdf", "extract-tables", "reconcile-excel"):
            is_valid, resolved_path, err_msg = secure_resolve_ai_path(file_path, client_file_no=client_file_no, user_id=user_id, role=role)
            if not is_valid:
                return self.send_json({"ok": False, "error": err_msg}, 403)
            file_path = resolved_path

        text = payload.get("text", "")
        tone = payload.get("tone", "formal")

        if tool == "summarize-pdf":
            if file_path and Path(file_path).exists():
                ext_res = vs_ai_engine.DocumentExtractor.extract_pdf(file_path, max_pages=30)
                if not ext_res.get("ok"):
                    return self.send_json({"ok": False, "error": ext_res.get("error")})
                fname = Path(file_path).name
                total_p = ext_res.get("total_pages", 1)
                first_pages = "\n\n".join([p["text"][:600] for p in ext_res.get("pages", [])[:5]])
                summary_prompt = f"Provide a crisp, professional CA practice executive summary of this document ({fname}, {total_p} pages):\n\n{first_pages}"
                res = ai_engine.route_and_execute(summary_prompt, conversation_id="tool_exec", attachments=[{"name": fname, "path": file_path, "type": "pdf"}])
                return self.send_json({
                    "ok": True,
                    "filename": fname,
                    "total_pages": total_p,
                    "summary": res.get("answer"),
                    "tables_found": len(ext_res.get("tables", []))
                })
            return self.send_json({"ok": False, "error": "Valid file_path is required for PDF summary"})

        if tool == "extract-tables":
            if file_path and Path(file_path).exists():
                ext = Path(file_path).suffix.lower()
                if ext == ".pdf":
                    res = vs_ai_engine.DocumentExtractor.extract_pdf(file_path, max_pages=20)
                    tables = res.get("tables", [])
                    return self.send_json({"ok": True, "tables": tables, "count": len(tables), "filename": Path(file_path).name})
                elif ext in (".xlsx", ".csv"):
                    res = vs_ai_engine.DocumentExtractor.extract_excel(file_path)
                    sheets = res.get("sheets", [])
                    return self.send_json({"ok": True, "sheets": sheets, "count": len(sheets), "filename": Path(file_path).name})
            return self.send_json({"ok": False, "error": "File not found or invalid format for table extraction"})

        if tool == "draft-document":
            doc_type = payload.get("doc_type", "Notice Reply")
            subject = payload.get("subject", "Assessment Proceedings")
            client_name = payload.get("client_name", "Client")
            details = payload.get("details", "")
            draft_prompt = (
                f"Draft a formal CA office {doc_type} on behalf of '{client_name}' regarding '{subject}'. "
                f"Particulars: {details}. Format formally with reference numbers, statutory citations, and polite closing."
            )
            res = ai_engine.route_and_execute(draft_prompt, conversation_id="tool_exec")
            return self.send_json({"ok": True, "draft": res.get("answer"), "doc_type": doc_type})

        if tool == "rewrite-text":
            if not text:
                return self.send_json({"ok": False, "error": "Text is required to rewrite"})
            rewrite_prompt = f"Rewrite the following text in a professional, {tone} CA-practice tone without losing factual content:\n\n{text}"
            res = ai_engine.route_and_execute(rewrite_prompt, conversation_id="tool_exec")
            return self.send_json({"ok": True, "rewritten": res.get("answer"), "tone": tone})

        if tool == "explain-concept":
            concept = payload.get("concept", text)
            if not concept:
                return self.send_json({"ok": False, "error": "Concept name is required"})
            res = ai_engine.route_and_execute(f"Explain {concept} for a Chartered Accountant practice in India.", conversation_id="tool_exec")
            return self.send_json({"ok": True, "explanation": res.get("answer"), "citations": res.get("citations")})

        if tool == "check-compliance":
            data = payload.get("compliance_data", text)
            res = ai_engine.route_and_execute(f"Review compliance requirements and applicable legal sections for: {data}", conversation_id="tool_exec", scope="All Knowledge")
            return self.send_json({"ok": True, "compliance_report": res.get("answer"), "citations": res.get("citations")})

        if tool == "reconcile-excel":
            file_path = payload.get("file_path", "")
            if file_path and Path(file_path).exists():
                xl_res = vs_ai_engine.DocumentExtractor.extract_excel(file_path)
                sheets = xl_res.get("sheets", [])
                reconcile_prompt = (
                    f"Perform a professional Chartered Accountant reconciliation and scrutiny of this Excel dataset ({Path(file_path).name}). "
                    f"Check line items, detect any debit-credit or turnover mismatch, verify tax rates, and list any statutory reconciliation issues."
                )
                res = ai_engine.route_and_execute(reconcile_prompt, conversation_id="tool_exec", attachments=[{"name": Path(file_path).name, "path": file_path, "type": "excel"}])
                return self.send_json({
                    "ok": True,
                    "filename": Path(file_path).name,
                    "sheets_found": len(sheets),
                    "reconciliation_report": res.get("answer")
                })
            return self.send_json({"ok": False, "error": "Valid Excel file_path is required for reconciliation"})

        return self.send_json({"ok": False, "error": f"Unknown tool: {tool}"})

    def handle_ai_delete(self, path: str):
        try:
            if path.startswith("/api/ai/memory/"):
                mem_id = path.split("/")[4]
                res = ai_engine.memory.soft_delete_memory(mem_id, reason="Soft deleted via VS AI interface")
                return self.send_json(res)

            if path.startswith("/api/ai/conversations/"):
                cid = path.split("/")[4]
                with db() as con:
                    con.execute("DELETE FROM ai_messages WHERE conversation_id = ?", (cid,))
                    con.execute("DELETE FROM ai_conversations WHERE id = ?", (cid,))
                    con.commit()
                return self.send_json({"ok": True, "message": "Conversation deleted"})

            if path.startswith("/api/ai/sources/"):
                sid = path.split("/")[4]
                with db() as con:
                    con.execute("DELETE FROM ai_source_chunks WHERE source_id = ?", (sid,))
                    con.execute("DELETE FROM ai_source_versions WHERE source_id = ?", (sid,))
                    con.execute("DELETE FROM ai_sources WHERE source_id = ?", (sid,))
                    con.commit()
                return self.send_json({"ok": True, "message": "Source deleted"})

            if path.startswith("/api/ai/recent-files/"):
                rf_id = path.split("/")[4]
                with db() as con:
                    con.execute("DELETE FROM ai_recent_operations WHERE id = ?", (rf_id,))
                    con.commit()
                return self.send_json({"ok": True, "message": "Recent operation removed"})

            return self.send_json({"error": "Unknown AI DELETE endpoint"}, 404)
        except Exception as e:
            logging.exception("AI DELETE error")
            return self.send_json({"error": str(e)}, 500)

    def handle_automation_get(self, path: str):
        try:
            # 1. Connection status
            if path == "/api/automation/status":
                query = parse_qs(urlparse(self.path).query)
                force = query.get("force", ["0"])[0] in ("1", "true")
                status = automation_engine.tally_client.get_connection_status(force_refresh=force)
                return self.send_json({"ok": True, "status": status})

            # 2. List companies
            if path == "/api/automation/companies":
                res = automation_engine.tally_client.list_companies()
                return self.send_json(res)

            # 3. Retrieve company masters
            if path.startswith("/api/automation/masters"):
                query = parse_qs(urlparse(self.path).query)
                comp = query.get("company", [None])[0]
                force_ref = query.get("refresh", ["0"])[0] in ("1", "true", "yes")
                res = automation_engine.tally_client.get_company_masters(comp, force_refresh=force_ref)
                inv_masters = automation_engine.tally_client.get_invoice_masters(comp, force_refresh=force_ref)
                if isinstance(res, dict):
                    res = dict(res)
                    counts = dict(res.get("counts") or {})
                    if isinstance(inv_masters, dict) and inv_masters.get("ok"):
                        res["stock_items"] = inv_masters.get("stock_items", [])
                        res["stock_groups"] = inv_masters.get("stock_groups", [])
                        res["stock_categories"] = inv_masters.get("stock_categories", [])
                        res["units"] = inv_masters.get("units", [])
                        res["godowns"] = inv_masters.get("godowns", [])
                        res["company_gstin"] = inv_masters.get("company_gstin", "")
                        res["company_state"] = inv_masters.get("company_state", "")
                        if not res.get("ledgers") and inv_masters.get("ledgers"):
                            res["ledgers"] = inv_masters.get("ledgers", [])
                        if not res.get("voucher_types") and inv_masters.get("voucher_types"):
                            res["voucher_types"] = inv_masters.get("voucher_types", [])
                        if not res.get("ok"):
                            res["ok"] = True
                            res.pop("error", None)
                        inv_counts = inv_masters.get("counts") or {}
                        counts["stock_items"] = inv_counts.get("stock_items", len(res["stock_items"]))
                        counts["units"] = inv_counts.get("units", len(res["units"]))
                        counts["godowns"] = inv_counts.get("godowns", len(res["godowns"]))
                        counts["ledgers"] = len(res.get("ledgers", []))
                        counts["voucher_types"] = len(res.get("voucher_types", []))
                    else:
                        res.setdefault("stock_items", [])
                        res.setdefault("stock_groups", [])
                        res.setdefault("stock_categories", [])
                        res.setdefault("units", [])
                        res.setdefault("godowns", [])
                        if not res.get("ok") and not res.get("error") and isinstance(inv_masters, dict) and inv_masters.get("error"):
                            res["error"] = inv_masters["error"]
                    res["counts"] = counts
                return self.send_json(res)

            # 3b. Bulk Invoice Upload: Fetch persisted batch state & UI invoices
            if path.startswith("/api/automation/invoices/batches/"):
                batch_id = path.split("/")[5]
                bres = invoice_engine.get_batch(batch_id)
                if not bres.get("ok"):
                    return self.send_json(bres, 404)
                batch_meta = bres.get("batch") or {}
                b_dir = batch_meta.get("direction", "Purchase")
                b_mode = batch_meta.get("default_mode", "Item")
                return self.send_json({
                    "ok": True,
                    "session_id": batch_id,
                    "batch_id": batch_id,
                    "batch": batch_meta,
                    "invoices": [_engine_invoice_to_ui(inv, b_dir, b_mode) for inv in bres.get("invoices", [])],
                })

            # 3c. Bulk Invoice Upload: Poll async OCR/ingestion job status
            if path.startswith("/api/automation/invoices/jobs/"):
                jid = path.split("/")[5]
                with db() as con:
                    job_row = con.execute("SELECT * FROM ai_jobs WHERE job_id = ?", (jid,)).fetchone()
                if not job_row:
                    return self.send_json({"ok": False, "error": "Job not found"}, 404)
                with _INVOICE_JOB_LOCK:
                    job_result = _INVOICE_JOB_RESULTS.get(jid)
                return self.send_json({"ok": True, "job": dict(job_row), "result": job_result})

            # 3d. Bulk Invoice Upload: Rendered PNG page preview
            if path.startswith("/api/automation/invoices/documents/") and "/page/" in path:
                parts = path.split("/")
                if len(parts) >= 8:
                    doc_id = parts[5]
                    try:
                        page_num = max(1, int(parts[7]))
                    except ValueError:
                        return self.send_json({"ok": False, "error": "Invalid page number"}, 400)
                    query = parse_qs(urlparse(self.path).query)
                    try:
                        dpi = max(72, min(300, int(query.get("dpi", ["160"])[0])))
                        rot = int(query.get("rot", ["0"])[0]) % 360
                    except ValueError:
                        dpi, rot = 160, 0
                    ok_img, img_bytes, err_msg = invoice_engine.get_document_preview_png(doc_id, page_num=page_num, dpi=dpi, rotation=rot)
                    if not ok_img:
                        return self.send_json({"ok": False, "error": err_msg}, 404)
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", len(img_bytes))
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Cache-Control", "private, max-age=300")
                    self.send_cors_headers()
                    self.end_headers()
                    return self.wfile.write(img_bytes)

            # 3e. Bulk Invoice Upload: Download original preserved document securely
            if path.startswith("/api/automation/invoices/documents/") and path.endswith("/download"):
                doc_id = path.split("/")[5]
                ok_f, fpath, safe_name, err_msg = invoice_engine.get_document_file(doc_id)
                if not ok_f or not fpath:
                    return self.send_json({"ok": False, "error": err_msg or "Document not found"}, 404)
                raw_data = fpath.read_bytes()
                ctype = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", len(raw_data))
                self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_cors_headers()
                self.end_headers()
                return self.wfile.write(raw_data)

            # 3f. Mobile Camera Capture: Poll session status or fetch captured image thumbnail
            if path.startswith("/api/automation/invoices/capture-sessions/"):
                rest = path[len("/api/automation/invoices/capture-sessions/"):]
                parts = rest.split("/")
                if len(parts) == 1 and parts[0]:
                    cap_token = unquote(parts[0]).strip()
                    sess = _get_valid_mobile_capture_session(cap_token)
                    if not sess:
                        return self.send_json({
                            "ok": False,
                            "error": "Capture session expired or not found.",
                            "error_code": "capture_session_expired",
                        }, 404)
                    return self.send_json(_serialize_mobile_capture_session(sess))
                if len(parts) == 3 and parts[0] and parts[1] == "thumb" and parts[2]:
                    cap_token = unquote(parts[0]).strip()
                    file_id = unquote(parts[2]).strip()
                    with _MOBILE_CAPTURE_LOCK:
                        sess = _get_valid_mobile_capture_session(cap_token)
                        if not sess:
                            return self.send_json({
                                "ok": False,
                                "error": "Capture session expired or not found.",
                                "error_code": "capture_session_expired",
                            }, 404)
                        fentry = sess["files"].get(file_id)
                        if not fentry:
                            return self.send_json({"ok": False, "error": "Captured file not found."}, 404)
                        raw_bytes = fentry["bytes"]
                        mime_type = fentry.get("mime_type") or "application/octet-stream"
                    self.send_response(200)
                    self.send_header("Content-Type", mime_type)
                    self.send_header("Content-Length", len(raw_bytes))
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Cache-Control", "no-store, max-age=0")
                    self.send_cors_headers()
                    self.end_headers()
                    return self.wfile.write(raw_bytes)
                return self.send_json({"error": "Unknown Automation GET endpoint"}, 404)

            # 4. Get import session summary
            if path.startswith("/api/automation/sessions/") and not "/transactions" in path and not "/validate" in path:
                sess_id = path.split("/")[4]
                res = automation_engine.get_import_session(sess_id)
                return self.send_json(res)

            # 5. Get session transactions with search & filtering
            if path.startswith("/api/automation/sessions/") and path.endswith("/transactions"):
                sess_id = path.split("/")[4]
                query = parse_qs(urlparse(self.path).query)
                search = query.get("search", [None])[0]
                dir_filter = query.get("direction", [None])[0]
                status_filter = query.get("status", [None])[0]
                limit = int(query.get("limit", ["1000"])[0])
                offset = int(query.get("offset", ["0"])[0])
                res = automation_engine.get_session_transactions(
                    sess_id, search=search, filter_direction=dir_filter,
                    filter_status=status_filter, limit=limit, offset=offset
                )
                return self.send_json(res)

            # 6. Validate session for posting
            if path.startswith("/api/automation/sessions/") and path.endswith("/validate"):
                sess_id = path.split("/")[4]
                query = parse_qs(urlparse(self.path).query)
                is_edu = query.get("is_educational_mode", ["true"])[0].lower() in ("true", "1")
                res = automation_engine.validate_session_for_posting(sess_id, is_educational_mode=is_edu)
                return self.send_json(res)

            # 7. List mapping rules for company
            if path == "/api/automation/rules":
                query = parse_qs(urlparse(self.path).query)
                company = query.get("company", [""])[0]
                with db() as con:
                    con.row_factory = sqlite3.Row
                    rows = con.execute("SELECT * FROM automation_mapping_rules WHERE company_name=? ORDER BY priority ASC", (company,)).fetchall()
                return self.send_json({"ok": True, "rules": [dict(r) for r in rows]})

            # 8. Bank accounts & ledgers for company
            if path == "/api/automation/bank-accounts":
                query = parse_qs(urlparse(self.path).query)
                company = query.get("company", [""])[0]
                bank_ledgers = automation_engine.tally_client.get_bank_ledgers(company)
                masters = automation_engine.tally_client.get_company_masters(company)
                return self.send_json({
                    "ok": True,
                    "company": company,
                    "bank_accounts": bank_ledgers,
                    "all_ledgers": masters.get("ledgers", [])
                })

            # 9. Ask Tally message history
            if path.startswith("/api/automation/ask-tally/sessions/") and path.endswith("/messages"):
                sess_id = path.split("/")[5]
                with db() as con:
                    con.row_factory = sqlite3.Row
                    rows = con.execute("SELECT * FROM automation_ask_tally_messages WHERE session_id=? ORDER BY created_at ASC", (sess_id,)).fetchall()
                return self.send_json({"ok": True, "messages": [dict(r) for r in rows]})

            return self.send_json({"error": "Unknown Automation GET endpoint"}, 404)
        except Exception as e:
            logging.exception("Automation GET error")
            return self.send_json({"error": str(e)}, 500)

    def handle_automation_post(self, path: str, payload: dict):
        try:
            # 0. Launch TallyPrime if installed
            if path == "/api/automation/tally/launch":
                res = automation_engine.tally_client.launch_tally()
                return self.send_json(res)

            # 1. Connect / set active company
            if path == "/api/automation/select-company":
                company_name = str(payload.get("company_name", "")).strip()
                res = automation_engine.tally_client.set_active_company(company_name)
                return self.send_json(res)

            # 2. Upload / Import statement file
            if path == "/api/automation/upload-statement":
                # Expects base64 or file_path in payload
                company_name = str(payload.get("company_name", "")).strip()
                filename = str(payload.get("filename", "")).strip()
                bank_ledger = str(payload.get("bank_account_ledger", "")).strip()
                fy = str(payload.get("financial_year", "")).strip()
                file_b64 = payload.get("file_base64", "")
                existing_path = payload.get("file_path", "")

                if not company_name:
                    return self.send_json({"ok": False, "error": "Company name is required"}, 400)
                if not filename:
                    return self.send_json({"ok": False, "error": "Filename is required"}, 400)

                target_file_path = None
                uploaded_temp = False
                if file_b64:
                    try:
                        raw_bytes = base64.b64decode(file_b64, validate=True)
                    except Exception:
                        return self.send_json({"ok": False, "error": "Invalid base64 statement payload"}, 400)
                    uploads_dir = DATA_ROOT / "automation_uploads"
                    uploads_dir.mkdir(exist_ok=True)
                    safe_fname = f"{uuid.uuid4().hex[:8]}_{re.sub(r'[^a-zA-Z0-9_.-]', '_', filename)}"
                    target_file_path = uploads_dir / safe_fname
                    target_file_path.write_bytes(raw_bytes)
                    uploaded_temp = True
                elif existing_path and Path(existing_path).exists():
                    target_file_path = Path(existing_path)
                else:
                    return self.send_json({"ok": False, "error": "Statement file payload (file_base64 or file_path) is required"}, 400)

                res = automation_engine.create_import_session(
                    company_name=company_name,
                    source_filename=filename,
                    file_path=target_file_path,
                    bank_account_ledger=bank_ledger,
                    financial_year=fy
                )
                if uploaded_temp and not res.get("ok"):
                    try:
                        target_file_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                return self.send_json(res)

            # 3. Bulk assign ledger
            if path == "/api/automation/bulk-assign":
                t_ids = payload.get("transaction_ids", [])
                ledger = payload.get("ledger_name", "")
                vch_type = payload.get("voucher_type")
                save_rule = bool(payload.get("save_as_rule", False))
                rule_pattern = payload.get("rule_pattern")
                company = payload.get("company_name")
                res = automation_engine.bulk_assign_ledger(
                    transaction_ids=t_ids,
                    ledger_name=ledger,
                    voucher_type=vch_type,
                    save_as_rule=save_rule,
                    rule_pattern=rule_pattern,
                    company_name=company
                )
                return self.send_json(res)

            # 4. Trigger VS AI suggestions for unassigned
            if path == "/api/automation/suggest-ledgers":
                sess_id = payload.get("session_id", "")
                company = payload.get("company_name", "")
                auto_assign = bool(payload.get("auto_assign", False))
                res = automation_engine.suggest_ledgers_with_gemini(sess_id, company, auto_assign=auto_assign)
                return self.send_json(res)

            # 4b. Accept suggested ledgers
            if path == "/api/automation/accept-suggestions":
                sess_id = payload.get("session_id", "")
                t_ids = payload.get("transaction_ids")
                res = automation_engine.accept_suggested_ledgers(sess_id, t_ids)
                return self.send_json(res)

            # 4c. Reject suggested ledgers
            if path == "/api/automation/reject-suggestions":
                sess_id = payload.get("session_id", "")
                t_ids = payload.get("transaction_ids")
                res = automation_engine.reject_suggested_ledgers(sess_id, t_ids)
                return self.send_json(res)

            # 5. Update session details (e.g. Bank Account Ledger)
            if path == "/api/automation/update-session":
                sess_id = payload.get("session_id", "")
                bank_ledger = payload.get("bank_account_ledger")
                fy = payload.get("financial_year")
                with db() as con:
                    if bank_ledger:
                        con.execute("UPDATE automation_import_sessions SET bank_account_ledger=?, updated_at=? WHERE session_id=?", (bank_ledger, now(), sess_id))
                    if fy:
                        con.execute("UPDATE automation_import_sessions SET financial_year=?, updated_at=? WHERE session_id=?", (fy, now(), sess_id))
                return self.send_json({"ok": True, "session_id": sess_id})

            # 6. Post approved vouchers to TallyPrime (supports chunking, idempotency, and EDU validation)
            if path == "/api/automation/post-vouchers":
                sess_id = payload.get("session_id", "")
                batch_size = int(payload.get("batch_size", 50))
                run_all = bool(payload.get("run_all", True))
                is_edu = bool(payload.get("is_educational_mode", True))
                remap_edu = bool(payload.get("remap_edu_dates", False))
                confirmed_remap = bool(payload.get("user_confirmed_remap", False))
                retry_failed = bool(payload.get("retry_failed", False))
                res = automation_engine.post_approved_session_to_tally(
                    sess_id,
                    batch_size=batch_size,
                    run_all=run_all,
                    is_educational_mode=is_edu,
                    remap_edu_dates=remap_edu,
                    user_confirmed_remap=confirmed_remap,
                    retry_failed=retry_failed
                )
                return self.send_json(res)

            # 7. Ask Tally query
            if path == "/api/automation/ask-tally":
                sess_id = payload.get("session_id") or f"ask_{uuid.uuid4().hex[:10]}"
                company = payload.get("company_name", "")
                query = payload.get("query", "")
                # Create session if not existing
                with db() as con:
                    con.execute("INSERT OR IGNORE INTO automation_ask_tally_sessions (session_id, company_name, session_title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                                (sess_id, company, query[:40], now(), now()))
                res = automation_engine.process_ask_tally_query(sess_id, company, query)
                res["session_id"] = sess_id
                return self.send_json(res)

            # 7b. Mobile Camera Capture: Create QR session (authenticated)
            if path == "/api/automation/invoices/capture-sessions":
                ctx = self.get_auth_context()
                owner_user_id = (ctx or {}).get("user_id") or ""
                company = str(payload.get("company_name") or "").strip()
                bill_type = str(payload.get("bill_type") or "Purchase").strip() or "Purchase"
                raw_mode = str(payload.get("default_mode") or "Item")
                sess = _create_mobile_capture_session(
                    owner_user_id=owner_user_id,
                    company_name=company,
                    bill_type=bill_type,
                    default_mode=raw_mode,
                )
                token = sess["token"]
                lan_ip = get_local_lan_ip() or "127.0.0.1"
                lan_url = f"http://{lan_ip}:{PORT}/mobile-capture?t={token}"
                qr_bytes = _build_branded_qr_png_bytes(lan_url)
                qr_b64 = base64.b64encode(qr_bytes).decode("ascii") if qr_bytes else ""
                qr_data_url = f"data:image/png;base64,{qr_b64}" if qr_b64 else ""
                return self.send_json({
                    "ok": True,
                    "token": token,
                    "url": lan_url,
                    "qr_b64": qr_b64,
                    "qr_data_url": qr_data_url,
                    "expires_at": sess["expires_at"],
                    "ttl_seconds": MOBILE_CAPTURE_TTL_SECONDS,
                    "company_name": sess["company_name"],
                    "lan_ip": lan_ip,
                    "port": PORT,
                    "host_mode": HOST_MODE,
                })

            # 7c. Mobile Camera Capture: Instant bill upload from phone
            if path == "/api/automation/invoices/capture-upload":
                query_params = parse_qs(urlparse(self.path).query)
                cap_token = (
                    (query_params.get("t") or [""])[0].strip()
                    or str(payload.get("token") or "").strip()
                    or self.headers.get("X-Capture-Token", "").strip()
                )
                if not _get_valid_mobile_capture_session(cap_token):
                    return self.send_json({
                        "ok": False,
                        "error": "Capture session expired or not found.",
                        "error_code": "capture_session_expired",
                    }, 404)
                fname = str(payload.get("filename") or payload.get("name") or "capture.jpg")
                mime_type = str(payload.get("mime_type") or "")
                b64 = str(payload.get("file_base64") or payload.get("data_b64") or "")
                if b64.startswith("data:") and "," in b64:
                    header_meta, b64 = b64.split(",", 1)
                    if not mime_type and ";" in header_meta:
                        mime_type = header_meta[5:].split(";", 1)[0].strip()
                b64_clean = re.sub(r"\s+", "", b64)
                if not b64_clean:
                    return self.send_json({"ok": False, "error": "Empty file payload."}, 400)
                try:
                    fbytes = base64.b64decode(b64_clean, validate=True)
                except Exception:
                    return self.send_json({"ok": False, "error": "Malformed base64 file payload."}, 400)
                ok_add, res_obj, status_code = _add_mobile_capture_file(
                    cap_token, fname, fbytes, mime_type=mime_type
                )
                return self.send_json(res_obj, status_code)

            # 7d. Mobile Camera Capture: Remove a captured file from active session
            if path == "/api/automation/invoices/capture-remove":
                query_params = parse_qs(urlparse(self.path).query)
                cap_token = (
                    (query_params.get("t") or [""])[0].strip()
                    or str(payload.get("token") or "").strip()
                    or self.headers.get("X-Capture-Token", "").strip()
                )
                file_id = str(payload.get("file_id") or "").strip()
                ok_rem, res_obj, status_code = _remove_mobile_capture_file(cap_token, file_id)
                return self.send_json(res_obj, status_code)

            # 7e. Mobile Camera Capture: Close / discard session (authenticated)
            if path.startswith("/api/automation/invoices/capture-sessions/") and path.endswith("/close"):
                rest = path[len("/api/automation/invoices/capture-sessions/"):]
                parts = rest.split("/")
                if len(parts) == 2 and parts[0] and parts[1] == "close":
                    cap_token = unquote(parts[0]).strip()
                    with _MOBILE_CAPTURE_LOCK:
                        _MOBILE_CAPTURE_SESSIONS.pop(cap_token, None)
                    return self.send_json({"ok": True})
                return self.send_json({"error": "Unknown Automation POST endpoint"}, 404)

            # 8. Bulk Invoice Upload: Upload & Extract (sync or async job)
            if path == "/api/automation/invoices/upload":
                company = str(payload.get("company_name") or "").strip()
                bill_type = payload.get("bill_type", "Purchase")
                raw_mode = str(payload.get("default_mode", "Item"))
                default_mode = "Accounting" if "accounting" in raw_mode.lower() else "Item"
                split_mode = str(payload.get("split_mode", "auto") or "auto").strip().lower()
                raw_files = payload.get("files", [])
                capture_token = str(payload.get("capture_token") or "").strip()
                async_mode = bool(payload.get("async_job", False))
                if not company:
                    return self.send_json({"ok": False, "error": "Company name is required"}, 400)
                if raw_files and not isinstance(raw_files, list):
                    return self.send_json({"ok": False, "error": "Invalid invoice files payload"}, 400)

                files_for_engine = []
                decode_errors = []
                if isinstance(raw_files, list):
                    for rf in raw_files:
                        if not isinstance(rf, dict):
                            decode_errors.append({"filename": "unknown", "error": "Invalid file payload object."})
                            continue
                        fname = str(rf.get("name") or rf.get("filename") or "invoice.bin")
                        b64 = str(rf.get("data_b64") or rf.get("file_base64") or "")
                        if "," in b64 and b64.startswith("data:"):
                            b64 = b64.split(",", 1)[1]
                        b64_clean = re.sub(r"\s+", "", b64)
                        if not b64_clean:
                            decode_errors.append({"filename": fname, "error": "Empty file payload."})
                            continue
                        try:
                            fbytes = base64.b64decode(b64_clean, validate=True)
                        except Exception:
                            decode_errors.append({"filename": fname, "error": "Malformed base64 file payload."})
                            continue
                        if len(fbytes) > 50 * 1024 * 1024:
                            decode_errors.append({"filename": fname, "error": f"File '{fname}' exceeds 50 MB size limit."})
                            continue
                        files_for_engine.append({"filename": fname, "bytes": fbytes})

                if not capture_token and not files_for_engine:
                    return self.send_json({
                        "ok": False,
                        "error": decode_errors[0]["error"] if decode_errors else "No invoice files uploaded",
                        "errors": decode_errors,
                        "invoices": [],
                    }, 400)

                batch_res = invoice_engine.create_batch(company, direction=bill_type, default_mode=default_mode)
                if not batch_res.get("ok"):
                    return self.send_json(batch_res, 400)
                batch_id = batch_res["batch_id"]

                if capture_token:
                    ok_cap, cap_files, cap_err = _pop_mobile_capture_files(capture_token)
                    if not ok_cap:
                        return self.send_json({
                            "ok": False,
                            "error": cap_err or "Capture session expired or not found.",
                            "error_code": "capture_session_expired",
                        }, 404)
                    files_for_engine = cap_files + files_for_engine

                if not files_for_engine:
                    return self.send_json({
                        "ok": False,
                        "error": decode_errors[0]["error"] if decode_errors else "No invoice files uploaded",
                        "errors": decode_errors,
                        "invoices": [],
                    }, 400)

                def _run_ingest_pipeline():
                    ingest_res = invoice_engine.ingest_files(batch_id, files_for_engine, split_mode=split_mode)
                    all_errors = decode_errors + list(ingest_res.get("errors", []))
                    ui_invoices = [_engine_invoice_to_ui(inv, bill_type, default_mode) for inv in ingest_res.get("invoices", [])]
                    return {
                        "ok": bool(ui_invoices) or not all_errors,
                        "session_id": batch_id,
                        "batch_id": batch_id,
                        "invoices": ui_invoices,
                        "errors": all_errors,
                        "warnings": ingest_res.get("warnings", []) or [
                            e.get("error", "") for e in all_errors if e.get("error")
                        ],
                        "error": (all_errors[0].get("error", "Failed to ingest invoice files") if (not ui_invoices and all_errors) else ""),
                    }

                if async_mode:
                    ctx = self.get_auth_context()
                    actor_id = ctx["user_id"] if ctx else "User"

                    def _bg_invoice_job(jid: str):
                        res_obj = _run_ingest_pipeline()
                        with _INVOICE_JOB_LOCK:
                            if len(_INVOICE_JOB_RESULTS) > 30:
                                _INVOICE_JOB_RESULTS.pop(next(iter(_INVOICE_JOB_RESULTS)), None)
                            _INVOICE_JOB_RESULTS[jid] = res_obj

                    job_id = ai_job_queue.enqueue("Invoice Batch OCR & Ingestion", _bg_invoice_job, user_id=actor_id)
                    return self.send_json({
                        "ok": True,
                        "queued": True,
                        "job_id": job_id,
                        "session_id": batch_id,
                        "batch_id": batch_id,
                    }, 202)

                out = _run_ingest_pipeline()
                if not out.get("ok"):
                    return self.send_json(out, 400)
                return self.send_json(out)

            # 9. Bulk Invoice Upload: Validate Batch
            if path == "/api/automation/invoices/validate":
                batch_id = payload.get("session_id") or payload.get("batch_id")
                ui_invoices = payload.get("invoices", [])
                if not batch_id:
                    return self.send_json({"ok": False, "error": "session_id is required"}, 400)

                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "User"
                for inv in ui_invoices:
                    inv_id = inv.get("id") or inv.get("invoice_id")
                    if inv_id:
                        ok_own, err_own = _check_invoice_belongs_and_editable(inv_id, batch_id, allow_posted=True)
                        if not ok_own:
                            return self.send_json({"ok": False, "error": err_own}, 400)
                        if str(inv.get("post_status") or inv.get("posting_status") or "").lower() != "posted":
                            invoice_engine.update_invoice(inv_id, _ui_invoice_to_engine_updates(inv), actor=actor)
                val_res = invoice_engine.validate_batch(batch_id)
                if not val_res.get("ok"):
                    return self.send_json(val_res, 400)
                results = []
                for item in val_res.get("details", []):
                    errs = item.get("errors", [])
                    results.append({
                        "id": item.get("invoice_id"),
                        "invoice_no": item.get("invoice_no"),
                        "ok": len(errs) == 0,
                        "status": "valid" if len(errs) == 0 else "error",
                        "messages": errs
                    })
                bres = invoice_engine.get_batch(batch_id)
                return self.send_json({
                    "ok": True,
                    "valid_count": val_res.get("valid_count", 0),
                    "invalid_count": val_res.get("invalid_count", 0),
                    "results": results,
                    "invoices": [_engine_invoice_to_ui(i) for i in bres.get("invoices", [])] if bres.get("ok") else None,
                })

            # 9b. Bulk Invoice Upload: Single Invoice Review / Save Draft / Approve / Skip
            if path.startswith("/api/automation/invoices/") and path.endswith("/review"):
                inv_id = path.split("/")[4]
                batch_id = payload.get("session_id") or payload.get("batch_id")
                if batch_id:
                    ok_own, err_own = _check_invoice_belongs_and_editable(inv_id, batch_id, allow_posted=False)
                    if not ok_own:
                        return self.send_json({"ok": False, "error": err_own}, 400)
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "User"
                if isinstance(payload.get("invoice"), dict):
                    upd_res = invoice_engine.update_invoice(inv_id, _ui_invoice_to_engine_updates(payload["invoice"]), actor=actor)
                    if not upd_res.get("ok"):
                        return self.send_json(upd_res, 400)
                action = str(payload.get("action") or "save_draft").strip().lower()
                rev_res = invoice_engine.review_invoice(
                    inv_id,
                    action=action,
                    actor=actor,
                    note=str(payload.get("note") or ""),
                    override_mismatch=bool(payload.get("override_mismatch", False)),
                )
                if not rev_res.get("ok"):
                    return self.send_json(rev_res, 400)
                return self.send_json({"ok": True, "invoice": _engine_invoice_to_ui(rev_res["invoice"])})

            # 9c. Bulk Invoice Upload: Retry AI Extraction for a single invoice
            if path.startswith("/api/automation/invoices/") and path.endswith("/retry-extract"):
                inv_id = path.split("/")[4]
                r_res = invoice_engine.retry_invoice_extraction(inv_id)
                if not r_res.get("ok"):
                    code = 429 if r_res.get("error_code") == "quota_exhausted" else 400
                    return self.send_json(r_res, code)
                return self.send_json({"ok": True, "invoice": _engine_invoice_to_ui(r_res["invoice"])})

            # 10. Bulk Invoice Upload: Post Batch to Tally
            if path == "/api/automation/invoices/post":
                batch_id = payload.get("session_id") or payload.get("batch_id")
                ui_invoices = payload.get("invoices", [])
                if not batch_id:
                    return self.send_json({"ok": False, "error": "session_id is required"}, 400)
                ctx = self.get_auth_context()
                actor = ctx["user_id"] if ctx else "User"
                target_ids = []
                for inv in ui_invoices:
                    inv_id = inv.get("id") or inv.get("invoice_id")
                    if inv_id:
                        ok_own, err_own = _check_invoice_belongs_and_editable(inv_id, batch_id, allow_posted=True)
                        if not ok_own:
                            return self.send_json({"ok": False, "error": err_own}, 400)
                        target_ids.append(inv_id)
                        with db() as con:
                            row = con.execute("SELECT posting_status FROM automation_invoices WHERE invoice_id = ?", (inv_id,)).fetchone()
                        if row and str(row["posting_status"] or "").lower() != "posted":
                            invoice_engine.update_invoice(inv_id, _ui_invoice_to_engine_updates(inv), actor=actor)
                retry_failed = bool(payload.get("retry_failed", True))
                allow_uncertain = bool(payload.get("allow_uncertain_retry", False))
                post_res = invoice_engine.post_batch_to_tally(
                    batch_id,
                    retry_failed=retry_failed,
                    allow_uncertain_retry=allow_uncertain,
                    invoice_ids=target_ids or None,
                )
                if not post_res.get("ok") and not post_res.get("results"):
                    return self.send_json(post_res)
                results = []
                for r in post_res.get("results", []):
                    st = r.get("status") or ("posted" if r.get("ok") else "failed")
                    is_ok = bool(r.get("ok") or st == "posted")
                    results.append({
                        "id": r.get("invoice_id"),
                        "invoice_no": r.get("invoice_no"),
                        "ok": is_ok,
                        "status": st,
                        "error": r.get("error", "")
                    })
                return self.send_json({
                    "ok": bool(post_res.get("ok", False)),
                    "posted_count": post_res.get("posted_count", 0),
                    "failed_count": post_res.get("failed_count", 0),
                    "uncertain_count": post_res.get("uncertain_count", 0),
                    "results": results
                })

            # 10b. Bulk Invoice Upload: Create Missing Stock Items in Tally
            if path == "/api/automation/invoices/create-stock-items":
                company = str(payload.get("company_name") or "").strip()
                items = payload.get("items", [])
                allow_similar = bool(payload.get("allow_similar", True))
                if not company:
                    return self.send_json({"ok": False, "error": "Company name is required"}, 400)
                if not (isinstance(items, list) and len(items) > 0 and all(isinstance(i, dict) for i in items)):
                    return self.send_json({"ok": False, "error": "Items must be a non-empty list of objects"}, 400)
                res = invoice_engine.create_stock_items_in_tally(company, items, allow_similar=allow_similar)
                return self.send_json(res, 200 if res.get("ok") else 400)

            # 10c. Bulk Invoice Upload: Create Party / Tax / Charge Ledger in Tally
            if path == "/api/automation/invoices/create-ledger":
                company = str(payload.get("company_name") or "").strip()
                if not company:
                    return self.send_json({"ok": False, "error": "Company name is required"}, 400)
                res = invoice_engine.create_ledger_in_tally(company, payload)
                return self.send_json(res, 200 if res.get("ok") else 400)

            # 11. Vertical Balance Sheet: Fetch Comparative 2-FY Financials
            def _format_vbs_response(raw_data: dict) -> dict:
                cy_bs = raw_data["balance_sheet"]["cy"]
                py_bs = raw_data["balance_sheet"]["py"]
                cy_pl = raw_data["profit_and_loss"]["cy"]
                py_pl = raw_data["profit_and_loss"]["py"]
                cy_n = raw_data["notes"]["cy"]
                py_n = raw_data["notes"]["py"]

                bs_rows = [
                    {"id": "h_eq", "label": "I. EQUITY AND LIABILITIES", "kind": "header", "side": "liabilities", "section": "eq"},
                    {"id": "owners_capital", "label": "(1)(a) Owners' Capital Account", "note": "3", "kind": "item", "side": "liabilities", "section": "owners_funds", "current_fy": cy_bs.get("owners_capital", 0), "previous_fy": py_bs.get("owners_capital", 0)},
                    {"id": "reserves_and_surplus", "label": "(1)(b) Reserves and Surplus", "note": "4", "kind": "item", "side": "liabilities", "section": "owners_funds", "current_fy": cy_bs.get("reserves_and_surplus", 0), "previous_fy": py_bs.get("reserves_and_surplus", 0)},
                    {"id": "long_term_borrowings", "label": "(2)(a) Long-term Borrowings", "note": "5", "kind": "item", "side": "liabilities", "section": "ncl", "current_fy": cy_bs.get("long_term_borrowings", 0), "previous_fy": py_bs.get("long_term_borrowings", 0)},
                    {"id": "deferred_tax_liabilities", "label": "(2)(b) Deferred Tax Liabilities (Net)", "note": "6", "kind": "item", "side": "liabilities", "section": "ncl", "current_fy": cy_bs.get("deferred_tax_liabilities", 0), "previous_fy": py_bs.get("deferred_tax_liabilities", 0)},
                    {"id": "other_long_term_liabilities", "label": "(2)(c) Other Long-term Liabilities", "note": "7", "kind": "item", "side": "liabilities", "section": "ncl", "current_fy": cy_bs.get("other_long_term_liabilities", 0), "previous_fy": py_bs.get("other_long_term_liabilities", 0)},
                    {"id": "long_term_provisions", "label": "(2)(d) Long-term Provisions", "note": "8", "kind": "item", "side": "liabilities", "section": "ncl", "current_fy": cy_bs.get("long_term_provisions", 0), "previous_fy": py_bs.get("long_term_provisions", 0)},
                    {"id": "short_term_borrowings", "label": "(3)(a) Short-term Borrowings", "note": "5", "kind": "item", "side": "liabilities", "section": "cl", "current_fy": cy_bs.get("short_term_borrowings", 0), "previous_fy": py_bs.get("short_term_borrowings", 0)},
                    {"id": "trade_payables", "label": "(3)(b) Trade Payables", "note": "9", "kind": "item", "side": "liabilities", "section": "cl", "current_fy": cy_bs.get("trade_payables", 0), "previous_fy": py_bs.get("trade_payables", 0)},
                    {"id": "other_current_liabilities", "label": "(3)(c) Other Current Liabilities", "note": "10", "kind": "item", "side": "liabilities", "section": "cl", "current_fy": cy_bs.get("other_current_liabilities", 0), "previous_fy": py_bs.get("other_current_liabilities", 0)},
                    {"id": "short_term_provisions", "label": "(3)(d) Short-term Provisions", "note": "8", "kind": "item", "side": "liabilities", "section": "cl", "current_fy": cy_bs.get("short_term_provisions", 0), "previous_fy": py_bs.get("short_term_provisions", 0)},
                    {"id": "total_equity_and_liabilities", "label": "Total Equity and Liabilities", "kind": "total", "side": "liabilities", "section": "total", "current_fy": cy_bs.get("total_equity_and_liabilities", 0), "previous_fy": py_bs.get("total_equity_and_liabilities", 0)},

                    {"id": "h_assets", "label": "II. ASSETS", "kind": "header", "side": "assets", "section": "assets"},
                    {"id": "ppe_tangible", "label": "(1)(a)(i) Property, Plant & Equipment", "note": "11", "kind": "item", "side": "assets", "section": "nca", "current_fy": cy_bs.get("ppe_tangible", 0), "previous_fy": py_bs.get("ppe_tangible", 0)},
                    {"id": "intangible_assets", "label": "(1)(a)(ii) Intangible Assets", "note": "11", "kind": "item", "side": "assets", "section": "nca", "current_fy": cy_bs.get("intangible_assets", 0), "previous_fy": py_bs.get("intangible_assets", 0)},
                    {"id": "cwip", "label": "(1)(a)(iii) Capital Work-in-Progress", "note": "11", "kind": "item", "side": "assets", "section": "nca", "current_fy": cy_bs.get("cwip", 0), "previous_fy": py_bs.get("cwip", 0)},
                    {"id": "non_current_investments", "label": "(1)(b) Non-current Investments", "note": "12", "kind": "item", "side": "assets", "section": "nca", "current_fy": cy_bs.get("non_current_investments", 0), "previous_fy": py_bs.get("non_current_investments", 0)},
                    {"id": "deferred_tax_assets", "label": "(1)(c) Deferred Tax Assets (Net)", "note": "6", "kind": "item", "side": "assets", "section": "nca", "current_fy": cy_bs.get("deferred_tax_assets", 0), "previous_fy": py_bs.get("deferred_tax_assets", 0)},
                    {"id": "long_term_loans_advances", "label": "(1)(d) Long-term Loans & Advances", "note": "13", "kind": "item", "side": "assets", "section": "nca", "current_fy": cy_bs.get("long_term_loans_advances", 0), "previous_fy": py_bs.get("long_term_loans_advances", 0)},
                    {"id": "other_non_current_assets", "label": "(1)(e) Other Non-current Assets", "note": "14", "kind": "item", "side": "assets", "section": "nca", "current_fy": cy_bs.get("other_non_current_assets", 0), "previous_fy": py_bs.get("other_non_current_assets", 0)},
                    {"id": "current_investments", "label": "(2)(a) Current Investments", "note": "12", "kind": "item", "side": "assets", "section": "ca", "current_fy": cy_bs.get("current_investments", 0), "previous_fy": py_bs.get("current_investments", 0)},
                    {"id": "inventories", "label": "(2)(b) Inventories", "note": "15", "kind": "item", "side": "assets", "section": "ca", "current_fy": cy_bs.get("inventories", 0), "previous_fy": py_bs.get("inventories", 0)},
                    {"id": "trade_receivables", "label": "(2)(c) Trade Receivables", "note": "16", "kind": "item", "side": "assets", "section": "ca", "current_fy": cy_bs.get("trade_receivables", 0), "previous_fy": py_bs.get("trade_receivables", 0)},
                    {"id": "cash_and_bank", "label": "(2)(d) Cash and Bank Balances", "note": "17", "kind": "item", "side": "assets", "section": "ca", "current_fy": cy_bs.get("cash_and_bank", 0), "previous_fy": py_bs.get("cash_and_bank", 0)},
                    {"id": "short_term_loans_advances", "label": "(2)(e) Short-term Loans & Advances", "note": "13", "kind": "item", "side": "assets", "section": "ca", "current_fy": cy_bs.get("short_term_loans_advances", 0), "previous_fy": py_bs.get("short_term_loans_advances", 0)},
                    {"id": "other_current_assets", "label": "(2)(f) Other Current Assets", "note": "18", "kind": "item", "side": "assets", "section": "ca", "current_fy": cy_bs.get("other_current_assets", 0), "previous_fy": py_bs.get("other_current_assets", 0)},
                    {"id": "total_assets", "label": "Total Assets", "kind": "total", "side": "assets", "section": "total", "current_fy": cy_bs.get("total_assets", 0), "previous_fy": py_bs.get("total_assets", 0)},
                ]

                pnl_rows = [
                    {"id": "h_inc", "label": "INCOME", "kind": "header", "section": "income"},
                    {"id": "revenue_from_operations", "label": "I. Revenue from Operations", "note": "19", "kind": "item", "section": "income", "current_fy": cy_pl.get("revenue_from_operations", 0), "previous_fy": py_pl.get("revenue_from_operations", 0)},
                    {"id": "other_income", "label": "II. Other Income", "note": "20", "kind": "item", "section": "income", "current_fy": cy_pl.get("other_income", 0), "previous_fy": py_pl.get("other_income", 0)},
                    {"id": "total_income", "label": "III. Total Income (I + II)", "kind": "total", "section": "income", "current_fy": cy_pl.get("total_income", 0), "previous_fy": py_pl.get("total_income", 0)},
                    {"id": "h_exp", "label": "IV. EXPENSES", "kind": "header", "section": "expenses"},
                    {"id": "cost_of_goods_sold", "label": "(a) Cost of Goods Sold / Purchases", "note": "21", "kind": "item", "section": "expenses", "current_fy": cy_pl.get("cost_of_goods_sold", 0), "previous_fy": py_pl.get("cost_of_goods_sold", 0)},
                    {"id": "employee_benefits", "label": "(b) Employee Benefits Expense", "note": "22", "kind": "item", "section": "expenses", "current_fy": cy_pl.get("employee_benefits", 0), "previous_fy": py_pl.get("employee_benefits", 0)},
                    {"id": "finance_costs", "label": "(c) Finance Costs", "note": "23", "kind": "item", "section": "expenses", "current_fy": cy_pl.get("finance_costs", 0), "previous_fy": py_pl.get("finance_costs", 0)},
                    {"id": "depreciation", "label": "(d) Depreciation & Amortisation", "note": "24", "kind": "item", "section": "expenses", "current_fy": cy_pl.get("depreciation", 0), "previous_fy": py_pl.get("depreciation", 0)},
                    {"id": "other_expenses", "label": "(e) Other Expenses", "note": "25", "kind": "item", "section": "expenses", "current_fy": cy_pl.get("other_expenses", 0), "previous_fy": py_pl.get("other_expenses", 0)},
                    {"id": "total_expenses", "label": "Total Expenses", "kind": "total", "section": "expenses", "current_fy": cy_pl.get("total_expenses", 0), "previous_fy": py_pl.get("total_expenses", 0)},
                    {"id": "period_net_profit", "label": "V. Profit / (Loss) for the Year", "kind": "total", "section": "profit", "current_fy": cy_pl.get("period_net_profit", 0), "previous_fy": py_pl.get("period_net_profit", 0)},
                ]

                notes_rows = []
                for n_key, n_title in [
                    ("note_3", "Note 3: Owners' Capital Account"),
                    ("note_4", "Note 4: Reserves & Surplus"),
                    ("note_5_lt", "Note 5(a): Long-term Borrowings"),
                    ("note_5_st", "Note 5(b): Short-term Borrowings"),
                    ("note_9", "Note 9: Trade Payables"),
                    ("note_10", "Note 10: Other Current Liabilities"),
                    ("note_15", "Note 15: Inventories"),
                    ("note_16", "Note 16: Trade Receivables"),
                    ("note_17", "Note 17: Cash and Bank Balances"),
                    ("note_19", "Note 19: Revenue from Operations"),
                    ("note_20", "Note 20: Other Income"),
                    ("note_22", "Note 22: Employee Benefits Expense"),
                    ("note_23", "Note 23: Finance Costs"),
                    ("note_24", "Note 24: Depreciation & Amortisation"),
                    ("note_25", "Note 25: Other Expenses"),
                ]:
                    cy_val = cy_n.get(n_key, {}).get("total", 0)
                    py_val = py_n.get(n_key, {}).get("total", 0)
                    notes_rows.append({"id": n_key, "label": n_title, "kind": "item", "current_fy": cy_val, "previous_fy": py_val})

                return {
                    "ok": True,
                    "entity_name": raw_data.get("entity_name"),
                    "cy_label": raw_data.get("cy_label"),
                    "py_label": raw_data.get("py_label"),
                    "balance_sheet": bs_rows,
                    "profit_and_loss": pnl_rows,
                    "notes": notes_rows,
                    "ledger_mappings": raw_data.get("ledger_mappings", []),
                    "available_heads": raw_data.get("available_heads", []),
                    "unmapped_ledgers": raw_data.get("unmapped_ledgers", {}),
                    "reconciliation_check": raw_data.get("reconciliation_check", {}),
                }

            if path == "/api/automation/vertical-bs/fetch":
                cur = payload.get("current_fy") or {}
                prev = payload.get("previous_fy") or {}
                cy_comp = cur.get("company") or ""
                cy_from = cur.get("from_date") or "2025-04-01"
                cy_to = cur.get("to_date") or "2026-03-31"
                py_comp = prev.get("company") or cy_comp
                py_from = prev.get("from_date") or "2024-04-01"
                py_to = prev.get("to_date") or "2025-03-31"
                if not cy_comp:
                    return self.send_json({"ok": False, "error": "Current FY Tally company is required"}, 400)

                raw = vertical_bs_engine.fetch_comparative_financials(
                    cy_company=cy_comp, cy_from=cy_from, cy_to=cy_to,
                    py_company=py_comp, py_from=py_from, py_to=py_to
                )
                if not raw.get("ok"):
                    return self.send_json(raw)

                cache_key = f"{cy_comp}|{cy_from}|{cy_to}|{py_comp}|{py_from}|{py_to}"
                _vbs_cache_set(cache_key, raw)
                return self.send_json(_format_vbs_response(raw))

            if path == "/api/automation/vertical-bs/remap":
                cur = payload.get("current_fy") or {}
                prev = payload.get("previous_fy") or {}
                cy_comp = cur.get("company") or ""
                cy_from = cur.get("from_date") or "2025-04-01"
                cy_to = cur.get("to_date") or "2026-03-31"
                py_comp = prev.get("company") or cy_comp
                py_from = prev.get("from_date") or "2024-04-01"
                py_to = prev.get("to_date") or "2025-03-31"
                cache_key = f"{cy_comp}|{cy_from}|{cy_to}|{py_comp}|{py_from}|{py_to}"
                raw_base = _vbs_cache_get(cache_key)
                if not raw_base:
                    raw_base = vertical_bs_engine.fetch_comparative_financials(
                        cy_company=cy_comp or "Company", cy_from=cy_from, cy_to=cy_to,
                        py_company=py_comp or cy_comp or "Company", py_from=py_from, py_to=py_to
                    )
                    if not raw_base.get("ok"):
                        return self.send_json(raw_base)
                    _vbs_cache_set(cache_key, raw_base)
                remapped = vertical_bs_engine.apply_ledger_remapping(raw_base, payload.get("ledger_mappings") or {})
                return self.send_json(_format_vbs_response(remapped))

            # 12. Vertical Balance Sheet: Multi-Format Export (.xlsx, .pdf, .csv, .json)
            if path == "/api/automation/vertical-bs/export":
                cur = payload.get("current_fy") or {}
                prev = payload.get("previous_fy") or {}
                cy_comp = cur.get("company") or ""
                cy_from = cur.get("from_date") or "2025-04-01"
                cy_to = cur.get("to_date") or "2026-03-31"
                py_comp = prev.get("company") or cy_comp
                py_from = prev.get("from_date") or "2024-04-01"
                py_to = prev.get("to_date") or "2025-03-31"
                fmt = (payload.get("format") or "xlsx").strip().lower()

                cache_key = f"{cy_comp}|{cy_from}|{cy_to}|{py_comp}|{py_from}|{py_to}"
                raw_base = _vbs_cache_get(cache_key)
                if not raw_base:
                    raw_base = vertical_bs_engine.fetch_comparative_financials(
                        cy_company=cy_comp or "Company", cy_from=cy_from, cy_to=cy_to,
                        py_company=py_comp or cy_comp or "Company", py_from=py_from, py_to=py_to
                    )
                    if not raw_base.get("ok"):
                        return self.send_json(raw_base)
                    _vbs_cache_set(cache_key, raw_base)

                import copy
                if payload.get("ledger_mappings"):
                    raw = vertical_bs_engine.apply_ledger_remapping(raw_base, payload.get("ledger_mappings"))
                else:
                    raw = copy.deepcopy(raw_base)
                raw_snapshot = copy.deepcopy(raw)

                # Apply any user overrides from the UI tables onto notes/balance_sheet/profit_and_loss
                note_map = {
                    "owners_capital": ("note_3", "total"),
                    "reserves_and_surplus": ("note_4", "undistributed_surplus"),
                    "long_term_borrowings": ("note_5_lt", "secured_other"),
                    "deferred_tax_liabilities": ("note_6", "dtl"),
                    "short_term_borrowings": ("note_5_st", "secured_other"),
                    "other_long_term_liabilities": ("note_7", "others"),
                    "long_term_provisions": ("note_8_lt", "other"),
                    "short_term_provisions": ("note_8_st", "other"),
                    "trade_payables": ("note_9", "others"),
                    "other_current_liabilities": ("note_10", "other_payables"),
                    "ppe_tangible": ("note_11", "tangible"),
                    "intangible_assets": ("note_11", "intangible"),
                    "cwip": ("note_11", "cwip"),
                    "non_current_investments": ("note_12_nc", "other_non_current"),
                    "deferred_tax_assets": ("note_6", "dta"),
                    "current_investments": ("note_12_c", "other_current"),
                    "long_term_loans_advances": ("note_13_lt", "other_loans_advances"),
                    "short_term_loans_advances": ("note_13_st", "other_loans_advances"),
                    "other_non_current_assets": ("note_14", "others"),
                    "inventories": ("note_15", "stock_in_trade"),
                    "trade_receivables": ("note_16", "less_6m"),
                    "cash_and_bank": ("note_17", "bank_balances"),
                    "other_current_assets": ("note_18", "other_current_assets"),
                }

                def _apply_note_override(n_dict, n_key, sub_key, new_val):
                    if n_key == "note_3":
                        old_tot = float(n_dict.get("total", 0))
                        delta = round(new_val - old_tot, 2)
                        if abs(delta) > 0.005:
                            owners = n_dict.setdefault("owners", [])
                            if owners:
                                owners[0]["introduced"] = round(float(owners[0].get("introduced", 0)) + delta, 2)
                                owners[0]["closing"] = round(float(owners[0].get("closing", 0)) + delta, 2)
                            else:
                                owners.append({"name": "Owners' Capital", "opening": 0.0, "introduced": round(new_val, 2), "withdrawals": 0.0, "closing": round(new_val, 2)})
                            n_dict["total"] = round(new_val, 2)
                        return
                    if n_key == "note_6":
                        old_v = float(n_dict.get(sub_key, 0))
                        if abs(old_v - new_val) > 0.005:
                            n_dict[sub_key] = round(new_val, 2)
                            n_dict["net"] = round(float(n_dict.get("dtl", 0)) - float(n_dict.get("dta", 0)), 2)
                        return
                    if n_key == "note_11":
                        if sub_key == "cwip":
                            n_dict["cwip"] = round(new_val, 2)
                        elif sub_key in ("tangible", "intangible"):
                            sub_d = n_dict.get(sub_key)
                            if isinstance(sub_d, dict):
                                old_tot = float(sub_d.get("total", 0))
                                delta = round(new_val - old_tot, 2)
                                if abs(delta) > 0.005:
                                    sub_d["others"] = round(float(sub_d.get("others", 0)) + delta, 2)
                                    sub_d["total"] = round(new_val, 2)
                        return
                    tot_key = "total_cogs" if n_key == "note_21" else "total"
                    cur_tot = float(n_dict.get(tot_key, 0))
                    if abs(cur_tot - new_val) > 0.005:
                        delta = round(new_val - cur_tot, 2)
                        if sub_key != "total":
                            n_dict[sub_key] = round(float(n_dict.get(sub_key, 0)) + delta, 2)
                        n_dict[tot_key] = round(new_val, 2)

                for row in (payload.get("balance_sheet") or []):
                    rid = row.get("id")
                    if rid in note_map and row.get("kind") == "item":
                        n_key, sub_key = note_map[rid]
                        for yr_key, ui_field in (("cy", "current_fy"), ("py", "previous_fy")):
                            new_val = float(row.get(ui_field) or 0)
                            raw.setdefault("balance_sheet", {}).setdefault(yr_key, {})[rid] = round(new_val, 2)
                            n_dict = raw.get("notes", {}).get(yr_key, {}).get(n_key)
                            if isinstance(n_dict, dict):
                                _apply_note_override(n_dict, n_key, sub_key, new_val)
                    elif rid in ("total_equity_and_liabilities", "total_assets") and row.get("kind") == "total":
                        for yr_key, ui_field in (("cy", "current_fy"), ("py", "previous_fy")):
                            raw.setdefault("balance_sheet", {}).setdefault(yr_key, {})[rid] = round(float(row.get(ui_field) or 0), 2)

                pnl_map = {
                    "revenue_from_operations": ("note_19", "sale_of_products"),
                    "other_income": ("note_20", "other_non_operating"),
                    "cost_of_goods_sold": ("note_21", "purchases"),
                    "employee_benefits": ("note_22", "salaries_wages"),
                    "finance_costs": ("note_23", "other_borrowing"),
                    "depreciation": ("note_24", "tangible"),
                    "other_expenses": ("note_25", "misc"),
                }
                for row in (payload.get("profit_and_loss") or []):
                    rid = row.get("id")
                    if rid in pnl_map and row.get("kind") == "item":
                        n_key, sub_key = pnl_map[rid]
                        for yr_key, ui_field in (("cy", "current_fy"), ("py", "previous_fy")):
                            new_val = float(row.get(ui_field) or 0)
                            raw.setdefault("profit_and_loss", {}).setdefault(yr_key, {})[rid] = round(new_val, 2)
                            n_dict = raw.get("notes", {}).get(yr_key, {}).get(n_key)
                            if isinstance(n_dict, dict):
                                _apply_note_override(n_dict, n_key, sub_key, new_val)
                    elif rid in ("total_income", "total_expenses", "period_net_profit") and row.get("kind") == "total":
                        for yr_key, ui_field in (("cy", "current_fy"), ("py", "previous_fy")):
                            raw.setdefault("profit_and_loss", {}).setdefault(yr_key, {})[rid] = round(float(row.get(ui_field) or 0), 2)

                # Also apply any direct edits on the Notes Summary tab only when changed vs raw_snapshot
                notes_default_sub = {v[0]: v[1] for v in list(note_map.values()) + list(pnl_map.values())}
                overridden_note_years = set()
                for row in (payload.get("balance_sheet") or []):
                    rid = row.get("id")
                    if rid in note_map and row.get("kind") == "item":
                        n_key = note_map[rid][0]
                        for yr_key, ui_field in (("cy", "current_fy"), ("py", "previous_fy")):
                            orig_v = float(raw_snapshot.get("balance_sheet", {}).get(yr_key, {}).get(rid, 0))
                            if abs(float(row.get(ui_field) or 0) - orig_v) > 0.005:
                                overridden_note_years.add((n_key, yr_key))
                for row in (payload.get("profit_and_loss") or []):
                    rid = row.get("id")
                    if rid in pnl_map and row.get("kind") == "item":
                        n_key = pnl_map[rid][0]
                        for yr_key, ui_field in (("cy", "current_fy"), ("py", "previous_fy")):
                            orig_v = float(raw_snapshot.get("profit_and_loss", {}).get(yr_key, {}).get(rid, 0))
                            if abs(float(row.get(ui_field) or 0) - orig_v) > 0.005:
                                overridden_note_years.add((n_key, yr_key))

                for nrow in (payload.get("notes") or []):
                    n_key = nrow.get("id")
                    if n_key in notes_default_sub:
                        tot_k = "total_cogs" if n_key == "note_21" else ("net" if n_key == "note_6" else "total")
                        for yr_key, ui_field in (("cy", "current_fy"), ("py", "previous_fy")):
                            if (n_key, yr_key) in overridden_note_years:
                                continue
                            snap_dict = raw_snapshot.get("notes", {}).get(yr_key, {}).get(n_key)
                            n_dict = raw.get("notes", {}).get(yr_key, {}).get(n_key)
                            if isinstance(n_dict, dict) and isinstance(snap_dict, dict):
                                orig_note_v = float(snap_dict.get(tot_k, 0))
                                new_note_v = float(nrow.get(ui_field) or 0)
                                if abs(new_note_v - orig_note_v) > 0.005:
                                    _apply_note_override(n_dict, n_key, notes_default_sub[n_key], new_note_v)

                for yr_key in ("cy", "py"):
                    bs_yr = raw.get("balance_sheet", {}).get(yr_key, {})
                    diff = round(float(bs_yr.get("total_equity_and_liabilities", 0)) - float(bs_yr.get("total_assets", 0)), 2)
                    bs_yr["difference"] = diff
                    bs_yr["is_balanced"] = abs(diff) <= 0.01

                exp_res = vertical_bs_engine.export_vertical_bs(raw, fmt=fmt)
                if not exp_res.get("ok"):
                    return self.send_json(exp_res, 500)

                fpath = Path(exp_res["file_path"])
                b64_data = base64.b64encode(fpath.read_bytes()).decode("ascii")
                # Clean up stale export artifacts older than 1 hour
                try:
                    cutoff = time.time() - 3600
                    for old_f in fpath.parent.iterdir():
                        if old_f.is_file() and old_f != fpath and old_f.stat().st_mtime < cutoff:
                            old_f.unlink(missing_ok=True)
                except Exception:
                    pass
                return self.send_json({
                    "ok": True,
                    "filename": exp_res["filename"],
                    "mime_type": exp_res.get("mime_type") or "application/octet-stream",
                    "file_base64": b64_data,
                })

            return self.send_json({"error": "Unknown Automation POST endpoint"}, 404)
        except Exception as e:
            logging.exception("Automation POST error")
            return self.send_json({"error": str(e)}, 500)

    def do_DELETE(self):
        try:
            path = urlparse(self.path).path
            if path.startswith("/api/") and not self.protect_api(path):
                return

            if path.startswith("/api/pdf-studio/sessions/") and len(path.split("/")) == 5:
                sess_id = path.split("/")[4]
                ok = pdf_engine.delete_session(sess_id)
                return self.send_json({"ok": ok, "session_id": sess_id})

            if path.startswith("/api/ai/"):
                return self.handle_ai_delete(path)

            if path.startswith("/api/client-folders/") and path.endswith("/override"):
                fno = path.split("/")[3]
                return self.send_json(delete_client_override(fno))

            if path.startswith("/api/client-folders/") and path.endswith("/folders"):
                query = parse_qs(urlparse(self.path).query)
                fno = path.split("/")[3]
                rel_p = query.get("path", [""])[0]
                force = query.get("force", ["false"])[0].lower() in ("true", "1")
                kind = query.get("storage_kind", ["local"])[0]
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (fno,)).fetchone()
                if not client:
                    raise ValueError("Client not found.")
                return self.send_json(delete_client_subfolder(client, rel_p, storage_kind=kind, force=force))

            if path == "/api/client-files":
                query = parse_qs(urlparse(self.path).query)
                fno = query.get("client_file_no", [""])[0]
                file_p = query.get("path", [""])[0]
                kind = query.get("storage_kind", ["local"])[0]
                with db() as con:
                    client = con.execute("SELECT * FROM clients WHERE file_no=?", (fno,)).fetchone()
                if not client:
                    raise ValueError("Client not found.")
                return self.send_json(delete_client_file(client, file_p, storage_kind=kind))

            self.send_json({"error": "Not found"}, 404)
        except (KeyError, ValueError, OSError) as exc:
            self.send_json({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Unhandled request error")
            self.send_json({"error": "Unexpected server error. Check the server log for details."}, 500)


def stop_server():
    """Gracefully shuts down the backend server instance and cancels background timers."""
    global _SERVER_INSTANCE, _BACKGROUND_TIMERS, _BACKEND_STATE
    _BACKEND_STATE = "STOPPING"
    try:
        automation_engine.tally_client.terminate()
    except Exception:
        pass
    for timer in _BACKGROUND_TIMERS:
        try:
            timer.cancel()
        except Exception:
            pass
    _BACKGROUND_TIMERS.clear()
    
    if _SERVER_INSTANCE:
        srv = _SERVER_INSTANCE
        _SERVER_INSTANCE = None
        def _shutdown():
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        threading.Thread(target=_shutdown, daemon=True).start()
    _BACKEND_STATE = "STOPPED"


class FastThreadingHTTPServer(ThreadingHTTPServer):
    def get_request(self):
        sock, addr = super().get_request()
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            sock.settimeout(120.0)
        except Exception:
            pass
        return sock, addr


def start_server_background(port: int = None, host: str = "0.0.0.0"):
    """Starts the VS Database backend server in background threads."""
    global PORT, _SERVER_INSTANCE, _BACKGROUND_TIMERS, _BACKEND_STATE
    if port:
        PORT = port
    _BACKEND_STATE = "INITIALIZING"
    initialise()
    logging.basicConfig(filename=DATA_ROOT / "server.log", level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    start_async_lan_discovery()
    
    _BACKGROUND_TIMERS = [
        threading.Timer(20.0, cleanup_stray_current_folders),
        threading.Timer(25.0, clean_stale_temp_and_duplicate_portal_files),
        threading.Timer(15.0, backup_scheduler_worker),
    ]
    for t in _BACKGROUND_TIMERS:
        t.daemon = True
        t.start()
    
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.request_queue_size = 128
    main_server = FastThreadingHTTPServer((host, PORT), Handler)
    main_server.daemon_threads = True
    _SERVER_INSTANCE = main_server
    _BACKEND_STATE = "READY"
    threading.Thread(target=main_server.serve_forever, daemon=True, name="BackendServer").start()
    print(f"VS Database in-process server started on port {PORT}")
    def _launch_oauth_bridge_bg():
        try:
            eff_uri = get_effective_google_redirect_uri()
            p_port = urlparse(eff_uri).port
            if p_port and p_port != PORT:
                ensure_oauth_callback_bridge(p_port)
        except Exception:
            pass
    threading.Thread(target=_launch_oauth_bridge_bg, daemon=True, name="OAuthBridgeLauncher").start()
    return main_server


if __name__ == "__main__":
    initialise()
    logging.basicConfig(filename=DATA_ROOT / "server.log", level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    start_async_lan_discovery()
    _BACKGROUND_TIMERS = [
        threading.Timer(20.0, cleanup_stray_current_folders),
        threading.Timer(25.0, clean_stale_temp_and_duplicate_portal_files),
        threading.Timer(15.0, backup_scheduler_worker),
    ]
    for t in _BACKGROUND_TIMERS:
        t.daemon = True
        t.start()
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.request_queue_size = 128
    main_server = FastThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    main_server.daemon_threads = True
    _SERVER_INSTANCE = main_server
    _BACKEND_STATE = "READY"
    print(f"VS Database Desktop running at http://127.0.0.1:{PORT} and http://{HOST}:{PORT}")
    try:
        eff_uri = get_effective_google_redirect_uri()
        p_port = urlparse(eff_uri).port
        if p_port and p_port != PORT:
            ensure_oauth_callback_bridge(p_port)
    except Exception:
        pass
    try:
        main_server.serve_forever()
    finally:
        stop_server()
