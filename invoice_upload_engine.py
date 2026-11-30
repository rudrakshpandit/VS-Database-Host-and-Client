"""
Bulk Invoice Upload & TallyPrime Posting Engine for VS Database 2.0.

Supports:
- Batch creation and SQLite persistence (`automation_invoice_batches`, `automation_invoices`)
- Multi-format ingestion:
  - Images (PNG/JPG/JPEG/WEBP) via Gemini Vision (`inlineData` base64)
  - PDFs (digital text via PyMuPDF + Gemini `generate_json`, or scanned pages rendered to PNG + Gemini Vision OCR)
  - Excel/CSV (`.xlsx`, `.xls`, `.csv`) grouped by Invoice No.
- Auto-mapping against TallyPrime masters (GSTIN exact match -> fuzzy name match, GST ledgers by rate/direction, Stock Items)
- Indian GST & zero-sum paise validation
- Exact TallyPrime `Item Invoice` and `Accounting Invoice` XML generation and posting
"""

from __future__ import annotations

import base64
import contextlib
import csv
import datetime as dt
import difflib
import hashlib
import html
import io
import json
import logging
import re
import sqlite3
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from automation_db import init_automation_tables
from invoice_document_store import (
    MAX_BATCH_FILES,
    MAX_RENDER_DIM_PX,
    InvoiceDocumentStore,
    is_valid_gstin_checksum,
    normalize_gstin_state_code,
    preprocess_image_for_ocr,
    sanitize_filename,
    validate_file_magic,
)

logger = logging.getLogger("vs_database.invoice_upload")

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")

STATE_CODE_MAP: Dict[str, str] = {
    "01": "jammu and kashmir",
    "02": "himachal pradesh",
    "03": "punjab",
    "04": "chandigarh",
    "05": "uttarakhand",
    "06": "haryana",
    "07": "delhi",
    "08": "rajasthan",
    "09": "uttar pradesh",
    "10": "bihar",
    "11": "sikkim",
    "12": "arunachal pradesh",
    "13": "nagaland",
    "14": "manipur",
    "15": "mizoram",
    "16": "tripura",
    "17": "meghalaya",
    "18": "assam",
    "19": "west bengal",
    "20": "jharkhand",
    "21": "odisha",
    "22": "chhattisgarh",
    "23": "madhya pradesh",
    "24": "gujarat",
    "26": "dadra and nagar haveli and daman and diu",
    "27": "maharashtra",
    "29": "karnataka",
    "30": "goa",
    "31": "lakshadweep",
    "32": "kerala",
    "33": "tamil nadu",
    "34": "puducherry",
    "35": "andaman and nicobar islands",
    "36": "telangana",
    "37": "andhra pradesh",
    "38": "ladakh",
    "96": "foreign country",
    "97": "other territory",
}

EXTRACTION_PROMPT = """You are an expert Indian GST & Accounting invoice OCR engine handling printed, scanned, and HANDWRITTEN invoices.
Analyze the provided document image(s) and/or text carefully and return ONLY valid JSON matching this schema:
{
  "invoices": [
    {
      "invoice_no": "string (do not guess if unreadable)",
      "invoice_date": "YYYY-MM-DD or DD-MM-YYYY",
      "reference_no": "string",
      "po_number": "string",
      "document_type": "tax_invoice | bill_of_supply | retail_invoice | credit_note | debit_note | handwritten_bill",
      "invoice_direction": "Purchase | Sales | unknown",
      "supplier_name": "string",
      "supplier_gstin": "15-char GSTIN or empty string",
      "supplier_pan": "10-char PAN or empty string",
      "supplier_address": "string",
      "supplier_state": "string",
      "buyer_name": "string",
      "buyer_gstin": "15-char GSTIN or empty string",
      "buyer_address": "string",
      "buyer_state": "string",
      "party_name": "string (supplier name for Purchase, buyer name for Sales)",
      "party_gstin": "15-char GSTIN of the counterparty (supplier for Purchase, buyer for Sales)",
      "place_of_supply": "state name or 2-digit code",
      "reverse_charge": false,
      "handwriting_detected": false,
      "uncertain_fields": ["list of field paths or item indices whose handwriting/print was unclear"],
      "line_items": [
        {
          "sr_no": 1,
          "name": "short product/service name",
          "description": "full product/service description preserving original wording",
          "hsn_sac": "string",
          "qty": 1.0,
          "unit": "Nos",
          "rate": 0.0,
          "gross_amount": 0.0,
          "discount_pct": 0.0,
          "discount_amount": 0.0,
          "taxable_value": 0.0,
          "gst_rate": 0.0,
          "cgst_rate": 0.0,
          "cgst": 0.0,
          "sgst_rate": 0.0,
          "sgst": 0.0,
          "igst_rate": 0.0,
          "igst": 0.0,
          "cess_rate": 0.0,
          "cess": 0.0,
          "other_charges": 0.0,
          "line_total": 0.0,
          "confidence": 0.9,
          "uncertain_fields": []
        }
      ],
      "subtotal": 0.0,
      "total_discount": 0.0,
      "freight_charges": 0.0,
      "packing_charges": 0.0,
      "other_charges": 0.0,
      "taxable_total": 0.0,
      "cgst_total": 0.0,
      "sgst_total": 0.0,
      "igst_total": 0.0,
      "cess_total": 0.0,
      "round_off": 0.0,
      "grand_total": 0.0,
      "amount_in_words": "string",
      "paid_amount": 0.0,
      "balance_due": 0.0,
      "confidence": 0.9
    }
  ]
}
CRITICAL RULES:
1. If an image or page contains MULTIPLE distinct invoices/receipts, return an entry for EACH invoice inside "invoices". Otherwise return a 1-element "invoices" list.
2. NEVER fabricate missing GSTINs, PANs, invoice numbers, quantities, rates, or totals. If handwritten text is illegible/uncertain, leave "" or best visible reading and add the field name to "uncertain_fields" with lower confidence.
3. Preserve exact line-item order; NEVER merge distinct rows even if descriptions look similar.
4. Distinguish supplier GSTIN vs buyer GSTIN accurately based on bill header/seller vs "Billed To"/"M/s"/buyer labels.
5. Ensure all numbers are numeric floats/ints without currency symbols."""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    if isinstance(val, (int, float)):
        return float(val)
    s = re.sub(r"[,₹$\s]", "", str(val).strip())
    s = re.sub(r"^I(?=\d)", "", s)   # strip ReportLab 'I' rupee glyph before digit
    if not s:
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _to_paise(val: Any) -> int:
    return int(round(_to_float(val, 0.0) * 100))


def _paise_to_str(paise: int) -> str:
    return f"{paise / 100.0:.2f}"


def _norm_text(s: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def _format_tally_date(date_str: Any) -> str:
    """Converts common date formats into TallyPrime YYYYMMDD format. Raises ValueError if invalid."""
    if isinstance(date_str, dt.datetime):
        return date_str.strftime("%Y%m%d")
    if isinstance(date_str, dt.date):
        return date_str.strftime("%Y%m%d")
    raw = str(date_str or "").strip()
    if not raw:
        raise ValueError("Missing invoice date.")
    if re.fullmatch(r"\d{8}", raw):
        dt.datetime.strptime(raw, "%Y%m%d")
        return raw
    for fmt in (
        "%Y-%m-%d",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%Y/%m/%d",
        "%d-%m-%y",
        "%d/%m/%y",
        "%d-%b-%Y",
        "%d %b %Y",
        "%d-%B-%Y",
        "%d %B %Y",
        "%d-%b-%y",
        "%d %b %y",
        "%d.%m.%Y",
    ):
        try:
            parsed = dt.datetime.strptime(raw, fmt)
            if parsed.year < 100:
                parsed = parsed.replace(year=parsed.year + 2000)
            return parsed.strftime("%Y%m%d")
        except ValueError:
            continue
    raise ValueError(f"Unrecognized invoice date format: '{raw}'")


def _extract_state_code(pos: str) -> Optional[str]:
    return normalize_gstin_state_code(pos, STATE_CODE_MAP)


def _strip_legal_suffixes(name: str) -> str:
    s = _norm_text(name)
    s = re.sub(r"\b(m\s*/?\s*s|ms|pvt\.?|private|ltd\.?|limited|llp|inc\.?|co\.?|company|enterprises|traders|associates|corp\.?|corporation|and)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


class BulkInvoiceEngine:
    """Manages bulk invoice ingestion, AI/tabular extraction, verification provenance, Tally master matching/creation, and safe posting."""

    def __init__(self, db_path: Path | str, tally_client: Any, gemini_provider: Any = None):
        self.db_path = Path(db_path)
        self.tally_client = tally_client
        self.gemini_provider = gemini_provider
        self._batch_lock = threading.Lock()
        self._in_flight_batches: set[str] = set()
        self._in_flight_companies: set[str] = set()
        self.doc_store = InvoiceDocumentStore(self.db_path)
        init_automation_tables(self.db_path)

    @contextlib.contextmanager
    def _connect(self):
        con = sqlite3.connect(self.db_path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout = 30000")
        con.execute("PRAGMA foreign_keys = ON")
        try:
            yield con
        finally:
            con.close()

    # ------------------------------------------------------------------
    # Batch Management
    # ------------------------------------------------------------------
    def create_batch(
        self,
        company_name: str,
        direction: str = "Purchase",
        default_mode: str = "Item",
    ) -> Dict[str, Any]:
        dir_norm = "Sales" if str(direction).strip().lower() == "sales" else "Purchase"
        mode_norm = "Accounting" if str(default_mode).strip().lower() == "accounting" else "Item"
        batch_id = f"invb_{uuid.uuid4().hex[:12]}"
        now = _now_iso()

        with self._connect() as con:
            con.execute(
                """
                INSERT INTO automation_invoice_batches
                (batch_id, company_name, direction, default_mode, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'draft', ?, ?)
                """,
                (batch_id, company_name.strip(), dir_norm, mode_norm, now, now),
            )
            con.commit()

        return {
            "ok": True,
            "batch_id": batch_id,
            "company_name": company_name.strip(),
            "direction": dir_norm,
            "default_mode": mode_norm,
            "status": "draft",
            "created_at": now,
            "updated_at": now,
        }

    def get_batch(self, batch_id: str) -> Dict[str, Any]:
        with self._connect() as con:
            batch_row = con.execute(
                "SELECT * FROM automation_invoice_batches WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
            if not batch_row:
                return {"ok": False, "error": f"Batch not found: {batch_id}"}
            inv_rows = con.execute(
                "SELECT * FROM automation_invoices WHERE batch_id = ? ORDER BY created_at ASC",
                (batch_id,),
            ).fetchall()

        return {
            "ok": True,
            "batch": dict(batch_row),
            "invoices": [self._row_to_invoice_dict(r) for r in inv_rows],
        }

    # ------------------------------------------------------------------
    # File Ingestion
    # ------------------------------------------------------------------
    def ingest_files(
        self,
        batch_id: str,
        files_list: List[Dict[str, Any]],
        split_mode: str = "auto",
    ) -> Dict[str, Any]:
        """Ingests images, PDFs, or Excel/CSV spreadsheets into a batch with original document persistence."""
        if len(files_list or []) > MAX_BATCH_FILES:
            return {"ok": False, "error": f"Too many files in one batch ({len(files_list)} > max {MAX_BATCH_FILES})."}

        with self._connect() as con:
            batch_row = con.execute(
                "SELECT * FROM automation_invoice_batches WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
            if not batch_row:
                return {"ok": False, "error": f"Batch not found: {batch_id}"}
            existing_hashes = {
                r["file_hash"]
                for r in con.execute(
                    """
                    SELECT i.file_hash FROM automation_invoices i
                    JOIN automation_invoice_batches b ON i.batch_id = b.batch_id
                    WHERE b.company_name = ? AND i.file_hash IS NOT NULL
                    """,
                    (batch_row["company_name"],),
                ).fetchall()
            }

        company_name = batch_row["company_name"]
        direction = batch_row["direction"]
        default_mode = batch_row["default_mode"]

        masters = self._safe_get_masters(company_name)
        created_invoices: List[Dict[str, Any]] = []
        created_docs: List[Dict[str, Any]] = []
        errors: List[Dict[str, str]] = []
        seq_counter = 1

        for item in files_list or []:
            raw_fname = str(item.get("filename") or "").strip()
            raw_bytes = item.get("bytes")
            file_path = item.get("file_path")

            if raw_bytes is None and file_path:
                p = Path(file_path)
                if not raw_fname:
                    raw_fname = p.name
                if p.is_file():
                    raw_bytes = p.read_bytes()

            filename = sanitize_filename(raw_fname)
            if not raw_fname or raw_bytes is None:
                errors.append({"filename": filename or "unknown", "error": "Missing filename or file bytes."})
                continue

            if isinstance(raw_bytes, bytearray):
                raw_bytes = bytes(raw_bytes)

            ext = Path(filename).suffix.lower().lstrip(".")
            magic_ok, magic_err = validate_file_magic(ext, raw_bytes)
            if not magic_ok:
                errors.append({"filename": filename, "error": magic_err})
                continue

            file_hash = hashlib.sha256(raw_bytes).hexdigest()
            is_duplicate = file_hash in existing_hashes
            existing_hashes.add(file_hash)

            page_count = 1
            if ext == "pdf":
                try:
                    import fitz
                    tmp_doc = fitz.open(stream=raw_bytes, filetype="pdf")
                    try:
                        if getattr(tmp_doc, "is_encrypted", False) or getattr(tmp_doc, "needs_pass", False):
                            errors.append({"filename": filename, "error": "PDF is password-protected. Please unlock it first."})
                            continue
                        page_count = max(1, len(tmp_doc))
                    finally:
                        tmp_doc.close()
                except ImportError:
                    pass
                except Exception as pdf_err:
                    errors.append({"filename": filename, "error": f"Corrupt or unreadable PDF: {pdf_err}"})
                    continue

            now_doc = _now_iso()
            with self._connect() as con:
                doc_meta = self.doc_store.save_document(
                    con=con,
                    batch_id=batch_id,
                    filename=filename,
                    raw_bytes=raw_bytes,
                    file_format=ext,
                    page_count=page_count,
                    created_at=now_doc,
                )
                con.commit()
            created_docs.append(doc_meta)
            doc_id = doc_meta["doc_id"]

            extracted_list: List[Dict[str, Any]] = []
            try:
                if ext in ("png", "jpg", "jpeg", "webp"):
                    extracted_list = self._extract_from_image_bytes(raw_bytes, ext, direction)
                elif ext == "pdf":
                    extracted_list = self._extract_from_pdf_bytes(raw_bytes, direction, split_mode=split_mode)
                elif ext in ("xlsx", "csv"):
                    extracted_list = self._extract_from_tabular_bytes(raw_bytes, ext)
                else:
                    errors.append({"filename": filename, "error": f"Unsupported file format: .{ext}"})
                    continue
            except Exception as exc:
                logger.exception(f"Failed ingesting {filename}: {exc}")
                extracted_list = [self._offline_fallback_invoice(str(exc), error_code="extraction_exception")]

            for idx, raw_inv in enumerate(extracted_list):
                raw_inv.setdefault("source_pages", [1])
                inv_record = self._build_and_map_invoice(
                    batch_id=batch_id,
                    source_filename=filename,
                    file_format=ext,
                    file_hash=file_hash,
                    direction=direction,
                    invoice_mode=default_mode,
                    raw_inv=raw_inv,
                    masters=masters,
                    is_duplicate=is_duplicate and idx == 0,
                    doc_id=doc_id,
                    invoice_seq=seq_counter,
                )
                self._insert_invoice(inv_record)
                created_invoices.append(inv_record)
                seq_counter += 1

        with self._connect() as con:
            con.execute(
                "UPDATE automation_invoice_batches SET status = 'ingested', updated_at = ? WHERE batch_id = ?",
                (_now_iso(), batch_id),
            )
            con.commit()

        return {
            "ok": True,
            "batch_id": batch_id,
            "ingested_count": len(created_invoices),
            "error_count": len(errors),
            "documents": created_docs,
            "invoices": created_invoices,
            "errors": errors,
        }

    # ------------------------------------------------------------------
    # Extraction Backends
    # ------------------------------------------------------------------
    def _get_gemini_provider(self) -> Any:
        if self.gemini_provider is None:
            try:
                import vs_ai_engine

                self.gemini_provider = vs_ai_engine.get_ai_engine(self.db_path).gemini
            except Exception as exc:
                logger.warning(f"Lazy Gemini provider load failed: {exc}")
                return None
        return self.gemini_provider

    def _get_gemini_auth(self) -> Tuple[Optional[str], Optional[str], str, List[str]]:
        provider = self._get_gemini_provider()
        if not provider:
            return None, None, "gemini-2.5-flash", ["gemini-2.5-flash"]
        api_key = provider.get_api_key() if hasattr(provider, "get_api_key") else None
        oauth = provider.get_oauth_token() if hasattr(provider, "get_oauth_token") else None
        active = (
            provider.get_active_model()
            if hasattr(provider, "get_active_model")
            else "gemini-2.5-flash"
        )
        fallbacks = list(getattr(provider, "FALLBACK_MODELS", ["gemini-2.5-flash"]))
        if active not in fallbacks:
            fallbacks.insert(0, active)
        return api_key, oauth, active, fallbacks

    @staticmethod
    def _unwrap_ai_invoices(parsed: Any) -> List[Dict[str, Any]]:
        """Normalizes AI structured output supporting both {invoices: [...]} and single-invoice dicts."""
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict)]
        if isinstance(parsed, dict):
            if isinstance(parsed.get("invoices"), list):
                rows = [x for x in parsed["invoices"] if isinstance(x, dict)]
                if rows:
                    return rows
            return [parsed]
        return []

    def _call_gemini_structured(
        self,
        prompt_text: str,
        images: Optional[List[Tuple[bytes, str]]] = None,
    ) -> Dict[str, Any]:
        """Calls VSAI GeminiProvider via x-goog-api-key / OAuth headers with classified errors."""
        provider = self._get_gemini_provider()
        if provider and hasattr(provider, "generate_json"):
            try:
                res = provider.generate_json(prompt_text, images=images)
                if isinstance(res, dict) and res.get("ok"):
                    invs = self._unwrap_ai_invoices(res.get("data"))
                    if invs:
                        return {"ok": True, "invoices": invs, "model": res.get("model", "")}
                if isinstance(res, dict) and not res.get("ok"):
                    return {
                        "ok": False,
                        "error_code": res.get("error_code", "ai_error"),
                        "error": res.get("error") or "AI extraction failed.",
                    }
            except TypeError:
                # Fallback if a mock/older provider doesn't accept `images=`
                if not images:
                    res = provider.generate_json(prompt_text)
                    if isinstance(res, dict) and res.get("ok"):
                        invs = self._unwrap_ai_invoices(res.get("data"))
                        if invs:
                            return {"ok": True, "invoices": invs, "model": res.get("model", "")}
                    if isinstance(res, dict):
                        return {"ok": False, "error_code": res.get("error_code", "ai_error"), "error": res.get("error") or "AI extraction failed."}

        api_key, oauth_token, _, candidates = self._get_gemini_auth()
        if not api_key and not oauth_token:
            return {
                "ok": False,
                "error_code": "missing_key",
                "error": "Gemini API key / OAuth not configured; manual entry required.",
            }

        parts: List[Dict[str, Any]] = [{"text": prompt_text}]
        for img_bytes, mime_type in (images or []):
            parts.append(
                {
                    "inlineData": {
                        "mimeType": mime_type or "image/png",
                        "data": base64.b64encode(img_bytes).decode("ascii"),
                    }
                }
            )

        payload = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0.1,
                "response_mime_type": "application/json",
            },
        }
        api_base = getattr(provider, "API_BASE", "https://generativelanguage.googleapis.com/v1beta/models")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["x-goog-api-key"] = api_key
        elif oauth_token:
            headers["Authorization"] = f"Bearer {oauth_token}"

        last_err = ""
        last_code = "api_error"
        for model in candidates:
            url = f"{api_base}/{model}:generateContent"
            try:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=40) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                text = body["candidates"][0]["content"]["parts"][0]["text"]
                invs = self._unwrap_ai_invoices(json.loads(text))
                if invs:
                    return {"ok": True, "invoices": invs, "model": model}
            except urllib.error.HTTPError as h_err:
                try:
                    err_detail = json.loads(h_err.read().decode("utf-8"))
                    msg = err_detail.get("error", {}).get("message", str(h_err))
                except Exception:
                    msg = str(h_err)
                last_err = re.sub(r"AIza[0-9A-Za-z\-_]{16,}", "AIza***REDACTED***", msg)
                if h_err.code in (400, 401, 403) and any(k in msg.lower() for k in ("api_key_invalid", "api key not valid", "expired", "revoked", "permission_denied", "unauthenticated")):
                    return {"ok": False, "error_code": "invalid_key", "error": "Invalid, expired, or revoked Gemini API key."}
                if h_err.code == 429:
                    last_code = "quota_exhausted"
                    continue
                if h_err.code == 404:
                    last_code = "unsupported_model"
                    continue
                return {"ok": False, "error_code": "api_error", "error": last_err}
            except Exception as exc:
                last_err = re.sub(r"AIza[0-9A-Za-z\-_]{16,}", "AIza***REDACTED***", str(exc))
                last_code = "network_error"
                logger.warning(f"Gemini Vision extraction failed on {model}: {last_err}")

        return {"ok": False, "error_code": last_code, "error": f"Vision extraction unavailable ({last_err})."}

    def _call_gemini_vision(self, images: List[Tuple[bytes, str]], direction: str) -> Dict[str, Any]:
        """Backward-compatible single-invoice Vision helper returning first invoice or fallback."""
        res = self._call_gemini_structured(
            f"Expected Default Direction: {direction}.\n{EXTRACTION_PROMPT}",
            images=images,
        )
        if res.get("ok") and res.get("invoices"):
            inv = dict(res["invoices"][0])
            inv["_extraction_source"] = "gemini_vision"
            return inv
        return self._offline_fallback_invoice(
            res.get("error") or "Vision extraction unavailable.",
            error_code=res.get("error_code", "ai_error"),
        )

    def _extract_from_image_bytes(self, raw_bytes: bytes, ext_or_mime: str, direction: str) -> List[Dict[str, Any]]:
        ext = ext_or_mime.split("/")[-1].lower()
        ocr_bytes, norm_mime = preprocess_image_for_ocr(raw_bytes, ext=ext)
        prompt = f"Expected Default Direction: {direction}.\nAnalyze this invoice photo/scan (could be printed or handwritten, or contain multiple receipts).\n{EXTRACTION_PROMPT}"
        res = self._call_gemini_structured(prompt, images=[(ocr_bytes, norm_mime)])
        if res.get("ok") and res.get("invoices"):
            out: List[Dict[str, Any]] = []
            for inv in res["invoices"]:
                row = dict(inv)
                row["source_pages"] = [1]
                row["_extraction_source"] = "gemini_vision"
                out.append(row)
            return out
        return [
            self._offline_fallback_invoice(
                res.get("error") or "Vision extraction unavailable.",
                error_code=res.get("error_code", "ai_error"),
                source_pages=[1],
            )
        ]

    def _extract_from_pdf_bytes(
        self,
        raw_bytes: bytes,
        direction: str,
        split_mode: str = "auto",
    ) -> List[Dict[str, Any]]:
        import fitz  # PyMuPDF

        mode = (split_mode or "auto").strip().lower()
        if mode not in ("auto", "single_invoice", "one_per_page"):
            mode = "auto"

        doc = fitz.open(stream=raw_bytes, filetype="pdf")
        try:
            if len(doc) == 0:
                return [self._offline_fallback_invoice("Empty PDF document.", source_pages=[1])]

            provider = self._get_gemini_provider()
            api_key, oauth_token, _, _ = self._get_gemini_auth()
            has_gemini = bool((api_key or oauth_token) and provider)
            fatal_ai_stop = False
            fatal_ai_err = ""
            fatal_ai_code = ""

            results: List[Dict[str, Any]] = []
            for p_idx, page in enumerate(doc):
                page_no = p_idx + 1
                page_text = page.get_text("text") or ""
                page_tables: List[List[List[str]]] = []
                if hasattr(page, "find_tables"):
                    try:
                        tf = page.find_tables()
                        for tbl in getattr(tf, "tables", []) or []:
                            rows = tbl.extract()
                            if rows:
                                page_tables.append([[str(c or "").strip() for c in r] for r in rows])
                    except Exception as exc:
                        logger.debug(f"find_tables failed on PDF page {page_no}: {exc}")

                def _render_ocr_png() -> bytes:
                    pix = page.get_pixmap(matrix=fitz.Matrix(2.75, 2.75), alpha=False)
                    pw = getattr(pix, "width", 0) or 0
                    ph = getattr(pix, "height", 0) or 0
                    if max(pw, ph) > MAX_RENDER_DIM_PX:
                        scale = MAX_RENDER_DIM_PX / float(max(pw, ph))
                        pix = page.get_pixmap(matrix=fitz.Matrix(2.75 * scale, 2.75 * scale), alpha=False)
                    return pix.tobytes("png")

                # Extract per-page candidates (may contain >1 invoice on a single scanned page)
                page_invoices: List[Dict[str, Any]] = []
                stripped_len = len(page_text.strip())
                det_data = self._parse_gst_invoice_page(page_text, page_tables, direction) if stripped_len >= 40 else None

                # Hybrid heuristic: if printed billhead has text (>=40 chars) but lacks line items or grand_total,
                # treat as printed+handwritten or complex layout and send visual PNG + text to Gemini Vision!
                needs_visual = (stripped_len < 40) or (
                    det_data is not None and (not det_data.get("line_items") or _to_float(det_data.get("grand_total")) == 0.0)
                )

                if has_gemini and not fatal_ai_stop:
                    context_hint = ""
                    if mode == "single_invoice" and results:
                        prev_ctx = results[0]
                        context_hint = (
                            f"\nCONTINUATION CONTEXT FROM PAGE 1: invoice_no='{prev_ctx.get('invoice_no', '')}', "
                            f"party='{prev_ctx.get('party_name', '')}', gstin='{prev_ctx.get('party_gstin', '')}'. "
                            "Include only line items & final totals visible on THIS page.\n"
                        )
                    if needs_visual:
                        png_bytes = _render_ocr_png()
                        prompt = (
                            f"Expected Default Direction: {direction}. PDF Page {page_no} of {len(doc)}.{context_hint}\n"
                            f"{EXTRACTION_PROMPT}\n\n"
                            + (f"EMBEDDED TEXT HINT:\n{page_text[:6000]}" if stripped_len else "")
                        )
                        ai_res = self._call_gemini_structured(prompt, images=[(png_bytes, "image/png")])
                    else:
                        prompt = (
                            f"Expected Default Direction: {direction}. PDF Page {page_no} of {len(doc)}.{context_hint}\n"
                            f"{EXTRACTION_PROMPT}\n\nDOCUMENT TEXT:\n{page_text[:15000]}"
                        )
                        ai_res = self._call_gemini_structured(prompt)

                    if ai_res.get("ok") and ai_res.get("invoices"):
                        for g_inv in ai_res["invoices"]:
                            inv_obj = dict(g_inv)
                            inv_obj["source_pages"] = [page_no]
                            inv_obj["_extraction_source"] = "gemini_vision" if needs_visual else "gemini_hybrid"
                            if det_data and len(ai_res["invoices"]) == 1:
                                for k in ("invoice_no", "invoice_date", "party_name", "party_gstin", "place_of_supply"):
                                    if not str(inv_obj.get(k) or "").strip() and str(det_data.get(k) or "").strip():
                                        inv_obj[k] = det_data[k]
                                if not inv_obj.get("line_items") and det_data.get("line_items"):
                                    inv_obj["line_items"] = det_data["line_items"]
                                if _to_float(inv_obj.get("grand_total")) == 0.0:
                                    for k in ("taxable_total", "cgst_total", "sgst_total", "igst_total", "round_off", "grand_total"):
                                        if _to_float(det_data.get(k)) != 0.0:
                                            inv_obj[k] = det_data[k]
                            page_invoices.append(inv_obj)
                    else:
                        err_code = ai_res.get("error_code", "")
                        if err_code in ("invalid_key", "missing_key", "vsai_oauth_error"):
                            fatal_ai_stop = True
                            fatal_ai_code = err_code
                            fatal_ai_err = ai_res.get("error", "")

                if not page_invoices:
                    if det_data is not None:
                        det_copy = dict(det_data)
                        det_copy["source_pages"] = [page_no]
                        det_copy["_extraction_source"] = "pdf_gst_parser"
                        page_invoices = [det_copy]
                    else:
                        page_invoices = [
                            self._offline_fallback_invoice(
                                fatal_ai_err or "Vision extraction unavailable for scanned/handwritten page.",
                                error_code=fatal_ai_code or "ai_unavailable",
                                source_pages=[page_no],
                            )
                        ]

                # Group / merge extracted invoices across pages according to split_mode
                for inv_data in page_invoices:
                    if mode == "one_per_page":
                        inv_data.setdefault("source_pages", [page_no])
                        results.append(inv_data)
                        continue

                    if mode == "single_invoice":
                        if not results:
                            inv_data.setdefault("source_pages", [page_no])
                            results.append(inv_data)
                        else:
                            self._merge_continuation_invoice(results[0], inv_data, page_no)
                        continue

                    # mode == "auto"
                    if not results:
                        inv_data.setdefault("source_pages", [page_no])
                        results.append(inv_data)
                        continue

                    prev = results[-1]
                    if page_no in (prev.get("source_pages") or []):
                        # Multiple distinct invoices detected on the SAME PDF page -> always keep separate!
                        inv_data.setdefault("source_pages", [page_no])
                        results.append(inv_data)
                        continue

                    if self._is_page_continuation(prev, inv_data, page_text):
                        self._merge_continuation_invoice(prev, inv_data, page_no)
                    else:
                        inv_data.setdefault("source_pages", [page_no])
                        results.append(inv_data)

            return results if results else [self._offline_fallback_invoice("Empty PDF document.", source_pages=[1])]
        finally:
            doc.close()

    @staticmethod
    def _is_page_continuation(prev: Dict[str, Any], inv_data: Dict[str, Any], page_text: str) -> bool:
        page_m = re.search(r"\bPage\s+(\d+)\s+of\s+(\d+)\b", page_text or "", re.I)
        explicit_page_cont = bool(page_m and int(page_m.group(1)) > 1)
        has_continued_marker = bool(explicit_page_cont or re.search(r"\bcontinued\b|\bcontd\.?\b", page_text or "", re.I))

        curr_inv_no = str(inv_data.get("invoice_no") or "").strip()
        prev_inv_no = str(prev.get("invoice_no") or "").strip()
        curr_gstin = str(inv_data.get("party_gstin") or inv_data.get("supplier_gstin") or "").strip().upper()
        prev_gstin = str(prev.get("party_gstin") or prev.get("supplier_gstin") or "").strip().upper()
        curr_party = _norm_text(inv_data.get("party_name") or inv_data.get("supplier_name") or "")
        prev_party = _norm_text(prev.get("party_name") or prev.get("supplier_name") or "")

        prev_has_total = _to_float(prev.get("grand_total")) > 0.0
        gstin_conflict = bool(curr_gstin and prev_gstin and curr_gstin != prev_gstin)
        party_conflict = bool(
            curr_party and prev_party and difflib.SequenceMatcher(None, curr_party, prev_party).ratio() < 0.5
        )
        inv_no_conflict = bool(curr_inv_no and prev_inv_no and curr_inv_no != prev_inv_no)

        if curr_inv_no and prev_inv_no and curr_inv_no == prev_inv_no and not gstin_conflict:
            return True
        if explicit_page_cont and not gstin_conflict and not inv_no_conflict and not (prev_has_total and curr_gstin):
            return True
        if prev_has_total and (gstin_conflict or party_conflict or inv_no_conflict):
            return False
        if inv_no_conflict:
            return False
        if not curr_inv_no:
            return (not prev_has_total or has_continued_marker) and not gstin_conflict and not party_conflict
        if has_continued_marker and not gstin_conflict:
            return True
        return False

    @staticmethod
    def _merge_continuation_invoice(prev: Dict[str, Any], inv_data: Dict[str, Any], page_no: int) -> None:
        pages = list(prev.get("source_pages") or [])
        if page_no not in pages:
            pages.append(page_no)
        prev["source_pages"] = pages

        new_items = [it for it in (inv_data.get("line_items") or []) if not it.get("_synthesized")]
        if new_items:
            prev["line_items"] = [it for it in (prev.get("line_items") or []) if not it.get("_synthesized")] + new_items
        for k in (
            "invoice_no", "invoice_date", "party_name", "party_gstin", "place_of_supply",
            "supplier_name", "supplier_gstin", "supplier_pan", "supplier_address", "supplier_state",
            "buyer_name", "buyer_gstin", "buyer_address", "buyer_state", "po_number", "amount_in_words",
        ):
            if not str(prev.get(k) or "").strip() and str(inv_data.get(k) or "").strip():
                prev[k] = inv_data[k]

        prev_gt = _to_float(prev.get("grand_total"))
        curr_gt = _to_float(inv_data.get("grand_total"))
        if prev_gt == 0.0 and curr_gt == 0.0:
            for k in ("taxable_total", "cgst_total", "sgst_total", "igst_total", "cess_total", "round_off", "freight_charges", "packing_charges", "other_charges", "total_discount"):
                prev[k] = round(_to_float(prev.get(k)) + _to_float(inv_data.get(k)), 2)
        else:
            for k in ("cgst_total", "sgst_total", "igst_total", "cess_total", "round_off", "freight_charges", "packing_charges", "other_charges", "total_discount"):
                if _to_float(prev.get(k)) == 0.0 and _to_float(inv_data.get(k)) != 0.0:
                    prev[k] = inv_data[k]
            if curr_gt > prev_gt:
                prev["grand_total"] = inv_data["grand_total"]
        if prev.get("line_items"):
            prev["taxable_total"] = round(sum(_to_float(i.get("taxable_value")) for i in (prev.get("line_items") or [])), 2)

        prev_unc = list(prev.get("uncertain_fields") or [])
        for uf in (inv_data.get("uncertain_fields") or []):
            if uf not in prev_unc:
                prev_unc.append(uf)
        prev["uncertain_fields"] = prev_unc

    def get_document_preview_png(
        self,
        doc_id: str,
        page_num: int = 1,
        dpi: int = 160,
        rotation: int = 0,
    ) -> Tuple[bool, bytes, str]:
        with self._connect() as con:
            row = con.execute("SELECT * FROM automation_invoice_documents WHERE doc_id = ?", (doc_id,)).fetchone()
            if not row:
                return False, b"", f"Document not found: {doc_id}"
            doc_dict = dict(row)
        return self.doc_store.render_page_png(doc_dict, page_num=page_num, dpi=dpi, rotation=rotation)

    def get_document_file(self, doc_id: str) -> Tuple[bool, Optional[Path], str, str]:
        with self._connect() as con:
            row = con.execute("SELECT * FROM automation_invoice_documents WHERE doc_id = ?", (doc_id,)).fetchone()
            if not row:
                return False, None, "", f"Document not found: {doc_id}"
            d = dict(row)
        try:
            p = self.doc_store.resolve_safe_path(d["storage_relpath"])
        except Exception:
            return False, None, "", "Access denied: invalid document path."
        if not p.is_file():
            return False, None, "", "Document file missing on disk."
        return True, p, d.get("mime_type") or "application/octet-stream", ""

    def retry_invoice_extraction(self, invoice_id: str) -> Dict[str, Any]:
        """Re-runs AI extraction on the persisted source pages for an invoice without re-uploading."""
        with self._connect() as con:
            row = con.execute("SELECT * FROM automation_invoices WHERE invoice_id = ?", (invoice_id,)).fetchone()
            if not row:
                return {"ok": False, "error": f"Invoice not found: {invoice_id}"}
            inv = self._row_to_invoice_dict(row)
            if inv.get("posting_status") == "posted":
                return {"ok": False, "error": "Cannot re-extract an already posted invoice."}
            batch_row = con.execute("SELECT * FROM automation_invoice_batches WHERE batch_id = ?", (inv["batch_id"],)).fetchone()
            doc_id = inv.get("doc_id") or ""
            doc_row = con.execute("SELECT * FROM automation_invoice_documents WHERE doc_id = ?", (doc_id,)).fetchone() if doc_id else None

        if not doc_row:
            return {"ok": False, "error": "Original uploaded file not preserved for this invoice."}

        ok_file, fpath, _, f_err = self.get_document_file(doc_id)
        if not ok_file or not fpath:
            return {"ok": False, "error": f_err or "Source document missing."}

        raw_bytes = fpath.read_bytes()
        ext = str(doc_row["file_format"] or "").lower()
        direction = inv.get("direction") or (batch_row["direction"] if batch_row else "Purchase")
        pages = [int(p) for p in (inv.get("source_pages") or [1]) if int(p) >= 1] or [1]

        re_extracted: Optional[Dict[str, Any]] = None
        if ext in ("png", "jpg", "jpeg", "webp"):
            lst = self._extract_from_image_bytes(raw_bytes, ext, direction)
            re_extracted = lst[0] if lst else None
        elif ext == "pdf":
            import fitz
            pdf_doc = fitz.open(stream=raw_bytes, filetype="pdf")
            try:
                imgs: List[Tuple[bytes, str]] = []
                texts: List[str] = []
                for pno in pages:
                    if 1 <= pno <= len(pdf_doc):
                        pg = pdf_doc[pno - 1]
                        texts.append(pg.get_text("text") or "")
                        pix = pg.get_pixmap(matrix=fitz.Matrix(2.75, 2.75), alpha=False)
                        imgs.append((pix.tobytes("png"), "image/png"))
                prompt = (
                    f"Expected Default Direction: {direction}. Re-extract pages {pages} cleanly.\n"
                    f"{EXTRACTION_PROMPT}\n\n"
                    + (f"TEXT HINT:\n{'\n'.join(texts)[:8000]}" if any(t.strip() for t in texts) else "")
                )
                ai_res = self._call_gemini_structured(prompt, images=imgs)
                if ai_res.get("ok") and ai_res.get("invoices"):
                    re_extracted = dict(ai_res["invoices"][0])
                    re_extracted["source_pages"] = pages
                    re_extracted["_extraction_source"] = "gemini_vision"
                else:
                    return {"ok": False, "error_code": ai_res.get("error_code"), "error": ai_res.get("error") or "Re-extraction failed."}
            finally:
                pdf_doc.close()
        else:
            return {"ok": False, "error": f"Retry extraction is only supported for PDF/image files (got .{ext})."}

        if not re_extracted or re_extracted.get("_extraction_error_code"):
            return {
                "ok": False,
                "error_code": (re_extracted or {}).get("_extraction_error_code"),
                "error": (re_extracted or {}).get("_extraction_warning") or "AI extraction returned no data.",
            }

        company_name = batch_row["company_name"] if batch_row else ""
        masters = self._safe_get_masters(company_name)
        rebuilt = self._build_and_map_invoice(
            batch_id=inv["batch_id"],
            source_filename=inv["source_filename"],
            file_format=inv["file_format"],
            file_hash=inv["file_hash"] or "",
            direction=direction,
            invoice_mode=inv.get("invoice_mode") or "Item",
            raw_inv=re_extracted,
            masters=masters,
            doc_id=doc_id,
            invoice_seq=inv.get("invoice_seq", 1),
        )
        # Preserve original invoice_id & append audit history
        audit_hist = list(inv.get("audit_history") or [])
        audit_hist.append({"ts": _now_iso(), "action": "retry_extract", "source": rebuilt.get("extraction_source")})
        updates = {
            "invoice_no": rebuilt["invoice_no"],
            "invoice_date": rebuilt["invoice_date"],
            "reference_no": rebuilt["reference_no"],
            "po_number": rebuilt["po_number"],
            "party_name": rebuilt["party_name"],
            "party_gstin": rebuilt["party_gstin"],
            "supplier_gstin": rebuilt["supplier_gstin"],
            "buyer_gstin": rebuilt["buyer_gstin"],
            "party_pan": rebuilt["party_pan"],
            "party_address": rebuilt["party_address"],
            "party_state": rebuilt["party_state"],
            "place_of_supply": rebuilt["place_of_supply"],
            "mapped_party_ledger": rebuilt["mapped_party_ledger"],
            "mapped_voucher_type": rebuilt["mapped_voucher_type"],
            "taxable_total": rebuilt["taxable_total"],
            "cgst_total": rebuilt["cgst_total"],
            "sgst_total": rebuilt["sgst_total"],
            "igst_total": rebuilt["igst_total"],
            "cess_total": rebuilt["cess_total"],
            "discount_total": rebuilt["discount_total"],
            "round_off": rebuilt["round_off"],
            "grand_total": rebuilt["grand_total"],
            "line_items": rebuilt["line_items"],
            "ledgers": rebuilt["ledgers"],
            "charges": rebuilt["charges"],
            "confidence": rebuilt["confidence"],
            "field_status": rebuilt["field_status"],
            "original_extracted": rebuilt["original_extracted"],
            "suggested_parties": rebuilt["suggested_parties"],
            "matching_meta": rebuilt["matching_meta"],
            "extraction_source": rebuilt["extraction_source"],
            "extraction_status": "ok",
            "audit_history": audit_hist,
        }
        return self.update_invoice(invoice_id, updates)

    def _extract_from_tabular_bytes(self, raw_bytes: bytes, ext: str) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        if ext == "csv":
            text = raw_bytes.decode("utf-8-sig", errors="replace")
            reader = csv.DictReader(io.StringIO(text))
            rows = [dict(r) for r in reader if any(str(v or "").strip() for v in r.values())]
        elif ext in ("xlsx", "xls"):
            if raw_bytes[:8].startswith(b"\xd0\xcf\x11\xe0"):
                raise ValueError("Legacy binary .xls format is not supported. Please convert to .xlsx or .csv and re-upload.")
            import openpyxl

            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=True)
            try:
                ws = wb.active
                it = ws.iter_rows(values_only=True)
                headers = [str(h or "").strip() for h in next(it, [])]
                for vals in it:
                    if not any(v is not None and str(v).strip() != "" for v in vals):
                        continue
                    row_dict = {
                        headers[i]: (
                            vals[i].strftime("%Y-%m-%d")
                            if isinstance(vals[i], (dt.datetime, dt.date))
                            else vals[i]
                        )
                        for i in range(min(len(headers), len(vals)))
                        if headers[i]
                    }
                    rows.append(row_dict)
            finally:
                wb.close()

        if not rows:
            return [self._offline_fallback_invoice("No data rows found in spreadsheet.")]

        def _pick(row: Dict[str, Any], *aliases: str) -> Any:
            norm_map = {_norm_text(k): v for k, v in row.items()}
            for a in aliases:
                ak = _norm_text(a)
                if ak in norm_map and norm_map[ak] not in (None, ""):
                    return norm_map[ak]
            return ""

        grouped: Dict[str, Dict[str, Any]] = {}
        for idx, r in enumerate(rows):
            inv_no = str(_pick(r, "Invoice No.", "Invoice No", "Inv No", "Bill No", "Voucher No") or f"ROW-{idx+1}").strip()
            inv_date = str(_pick(r, "Invoice Date", "Date", "Bill Date", "Voucher Date") or "").strip()
            ref_no = str(_pick(r, "Reference No", "Ref No", "PO No") or "").strip()
            party_name = str(_pick(r, "Party Name", "Supplier Name", "Vendor Name", "Customer Name", "Buyer Name", "Party") or "").strip()
            party_gstin = str(_pick(r, "Party GSTIN", "GSTIN", "GST No") or "").strip().upper()
            pos = str(_pick(r, "Place of Supply", "POS", "State") or "").strip()

            desc = str(_pick(r, "Description", "Item Name", "Item", "Particulars", "Product") or "Goods / Services").strip()
            hsn = str(_pick(r, "HSN/SAC", "HSN", "SAC", "HSN Code") or "").strip()
            qty = _to_float(_pick(r, "Qty", "Quantity"), 1.0)
            unit = str(_pick(r, "Unit", "UOM", "Units") or "Nos").strip()
            rate = _to_float(_pick(r, "Rate", "Unit Price", "Price"), 0.0)
            taxable = _to_float(_pick(r, "Taxable Value", "Taxable", "Taxable Amount", "Amount"), round(qty * rate, 2))
            gst_rate = _to_float(_pick(r, "GST Rate", "Tax Rate", "GST %"), 0.0)
            cgst = _to_float(_pick(r, "CGST", "CGST Amount"), 0.0)
            sgst = _to_float(_pick(r, "SGST", "SGST Amount"), 0.0)
            igst = _to_float(_pick(r, "IGST", "IGST Amount"), 0.0)
            round_off = _to_float(_pick(r, "Round Off", "Rounding"), 0.0)
            grand_total = _to_float(_pick(r, "Grand Total", "Invoice Total", "Total"), 0.0)

            if inv_no not in grouped:
                grouped[inv_no] = {
                    "invoice_no": inv_no,
                    "invoice_date": inv_date,
                    "reference_no": ref_no,
                    "party_name": party_name,
                    "party_gstin": party_gstin,
                    "place_of_supply": pos,
                    "line_items": [],
                    "round_off": round_off,
                    "grand_total": grand_total,
                    "confidence": 0.98,
                }
            grouped[inv_no]["line_items"].append(
                {
                    "description": desc,
                    "hsn_sac": hsn,
                    "qty": qty,
                    "unit": unit,
                    "rate": rate,
                    "taxable_value": taxable,
                    "gst_rate": gst_rate,
                    "cgst": cgst,
                    "sgst": sgst,
                    "igst": igst,
                }
            )
            if grand_total > 0:
                if _pick(r, "Grand Total", "Invoice Total") != "":
                    grouped[inv_no]["grand_total"] = grand_total
                else:
                    # Per-row Total column: track all row totals so multi-line sheets don't freeze row 1
                    grouped[inv_no].setdefault("_row_totals", []).append(grand_total)
            if round_off != 0 and grouped[inv_no]["round_off"] == 0:
                grouped[inv_no]["round_off"] = round_off

        result = []
        for inv in grouped.values():
            row_totals = inv.pop("_row_totals", [])
            if inv["grand_total"] == 0:
                if row_totals and len(inv["line_items"]) == len(row_totals):
                    line_sum = round(
                        sum(
                            _to_float(i["taxable_value"]) + _to_float(i["cgst"]) + _to_float(i["sgst"]) + _to_float(i["igst"])
                            for i in inv["line_items"]
                        ) + _to_float(inv["round_off"]),
                        2,
                    )
                    if len(row_totals) == 1:
                        inv["grand_total"] = round(row_totals[0], 2)
                    elif len(set(row_totals)) == 1 and abs(line_sum - row_totals[0]) <= 1.0:
                        # Repeated invoice grand total on every row
                        inv["grand_total"] = round(row_totals[0], 2)
                    else:
                        inv["grand_total"] = round(sum(row_totals) + _to_float(inv["round_off"]), 2)
                if inv["grand_total"] == 0:
                    taxable_sum = sum(_to_float(i["taxable_value"]) for i in inv["line_items"])
                    tax_sum = sum(_to_float(i["cgst"]) + _to_float(i["sgst"]) + _to_float(i["igst"]) for i in inv["line_items"])
                    inv["grand_total"] = round(taxable_sum + tax_sum + _to_float(inv["round_off"]), 2)
            result.append(inv)
        return result

    @staticmethod
    def _offline_fallback_invoice(
        warning: str,
        error_code: str = "",
        source_pages: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        return {
            "invoice_no": "",
            "invoice_date": "",
            "reference_no": "",
            "party_name": "",
            "party_gstin": "",
            "place_of_supply": "",
            "line_items": [],
            "round_off": 0.0,
            "grand_total": 0.0,
            "confidence": 0.0,
            "source_pages": list(source_pages or [1]),
            "_extraction_source": "fallback",
            "_extraction_error_code": error_code,
            "_extraction_warning": warning,
        }

    @staticmethod
    def _heuristic_text_fallback(text: str) -> Dict[str, Any]:
        return BulkInvoiceEngine._parse_gst_invoice_page(text, [], "Purchase")

    @staticmethod
    def _parse_tables_line_items(page_tables: List[List[List[str]]]) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        if not page_tables:
            return items

        skip_row_re = re.compile(
            r"^(?:total|sub\s*total|subtotal|grand\s*total|taxable\s*(?:total|value)|"
            r"cgst|sgst|igst|utgst|round\s*off|rounding|net\s*payable|amount\s*in\s*words)\b",
            re.IGNORECASE,
        )

        for table in page_tables:
            if len(table) < 2:
                continue
            header_idx = -1
            col_map: Dict[str, int] = {}
            for r_idx, row in enumerate(table[:4]):
                joined = " ".join(c.lower() for c in row if c)
                if any(k in joined for k in ("description", "particulars", "particular", "item", "commodity", "product", "hsn", "qty", "quantity", "rate", "taxable", "assessable", "basic", "net amt", "net amount", "sub total", "subtotal", "amount")):
                    header_idx = r_idx
                    for c_idx, cell in enumerate(row):
                        cl = _norm_text(cell)
                        if not cl:
                            continue
                        if (
                            "desc" in cl
                            or "particular" in cl
                            or "item" in cl
                            or "item name" in cl
                            or "name of product" in cl
                            or "commodity" in cl
                            or "product" in cl
                            or "service" in cl
                            or "goods" in cl
                        ):
                            col_map.setdefault("desc", c_idx)
                        elif "hsn" in cl or "sac" in cl:
                            col_map.setdefault("hsn", c_idx)
                        elif "qty" in cl or "quantity" in cl:
                            col_map.setdefault("qty", c_idx)
                        elif "unit" in cl or "uom" in cl or cl == "per":
                            col_map.setdefault("unit", c_idx)
                        elif "gst" in cl and ("rate" in cl or "%" in cell or "pct" in cl):
                            col_map.setdefault("gst_rate", c_idx)
                        elif "rate" in cl or "price" in cl:
                            col_map.setdefault("rate", c_idx)
                        elif "taxable" in cl or "assessable" in cl:
                            col_map["taxable"] = c_idx
                        elif "net amt" in cl or "net amount" in cl or "basic" in cl or "sub total" in cl or "subtotal" in cl:
                            col_map.setdefault("taxable", c_idx)
                        elif "cgst" in cl:
                            col_map.setdefault("cgst", c_idx)
                        elif "sgst" in cl or "utgst" in cl:
                            col_map.setdefault("sgst", c_idx)
                        elif "igst" in cl:
                            col_map.setdefault("igst", c_idx)
                        elif "amount" in cl or "total" in cl or "value" in cl:
                            col_map.setdefault("taxable", c_idx)
                    break

            if header_idx < 0 or ("desc" not in col_map and "taxable" not in col_map):
                continue

            for row in table[header_idx + 1 :]:
                if not any(c.strip() for c in row):
                    continue
                first_non_empty = next((c.strip() for c in row if c.strip()), "")
                desc = row[col_map["desc"]].strip() if "desc" in col_map and col_map["desc"] < len(row) else first_non_empty
                desc_clean = re.sub(r"\s+", " ", desc).strip()
                if not desc_clean or skip_row_re.match(desc_clean):
                    continue
                if any(skip_row_re.match(c.strip()) for c in row[:2] if c.strip()):
                    continue

                hsn = row[col_map["hsn"]].strip() if "hsn" in col_map and col_map["hsn"] < len(row) else ""
                hsn_m = re.search(r"\b(\d{4,8})\b", hsn)
                hsn = hsn_m.group(1) if hsn_m else hsn

                qty_raw = row[col_map["qty"]].strip() if "qty" in col_map and col_map["qty"] < len(row) else ""
                unit = row[col_map["unit"]].strip() if "unit" in col_map and col_map["unit"] < len(row) else "Nos"
                if qty_raw and not unit:
                    um = re.search(r"[A-Za-z]+", qty_raw)
                    if um:
                        unit = um.group(0)
                qty = _to_float(re.sub(r"[^0-9.\-]", "", qty_raw), 1.0) if qty_raw else 1.0
                if qty <= 0:
                    qty = 1.0

                rate = _to_float(row[col_map["rate"]], 0.0) if "rate" in col_map and col_map["rate"] < len(row) else 0.0
                taxable = _to_float(row[col_map["taxable"]], 0.0) if "taxable" in col_map and col_map["taxable"] < len(row) else 0.0
                if taxable == 0.0 and rate > 0:
                    taxable = round(qty * rate, 2)
                if rate == 0.0 and taxable > 0 and qty > 0:
                    rate = round(taxable / qty, 2)

                gst_rate = _to_float(re.sub(r"%", "", row[col_map["gst_rate"]]), 0.0) if "gst_rate" in col_map and col_map["gst_rate"] < len(row) else 0.0
                cgst = _to_float(row[col_map["cgst"]], 0.0) if "cgst" in col_map and col_map["cgst"] < len(row) else 0.0
                sgst = _to_float(row[col_map["sgst"]], 0.0) if "sgst" in col_map and col_map["sgst"] < len(row) else 0.0
                igst = _to_float(row[col_map["igst"]], 0.0) if "igst" in col_map and col_map["igst"] < len(row) else 0.0

                if taxable <= 0 and rate <= 0:
                    continue

                items.append(
                    {
                        "description": desc_clean,
                        "hsn_sac": hsn,
                        "qty": qty,
                        "unit": unit or "Nos",
                        "rate": rate,
                        "taxable_value": taxable,
                        "gst_rate": gst_rate,
                        "cgst": cgst,
                        "sgst": sgst,
                        "igst": igst,
                    }
                )
        return items

    @staticmethod
    def _parse_text_line_items(page_text: str) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        skip_line_re = re.compile(
            r"^(?:tax\s*invoice|invoice|bill|gstin|pan|cin|date|dated|place\s*of\s*supply|"
            r"supplier|seller|buyer|billed\s*to|bill\s*to|ship\s*to|from|to\b|"
            r"sr\.?\s*no|sl\.?\s*no|description|particulars|"
            r"sub\s*total|subtotal|grand\s*total|total|cgst|sgst|igst|utgst|round\s*off|net\s*payable|amount\s*in\s*words)",
            re.IGNORECASE,
        )
        # Matches: [sr] <desc> [hsn 4-8 digits] <qty> [unit] <rate> <amount> [gst%]
        row_re = re.compile(
            r"^\s*(?:\d{1,3}[\.\)]?\s+)?"
            r"([A-Za-z][A-Za-z0-9\s\-\(\)/,&\.]{2,65}?)\s+"
            r"(?:(\d{4,8})\s+)?"
            r"(\d+(?:\.\d+)?)\s*"
            r"(?:(Nos|No|Pcs|Kg|Kgs|Gms|Ltr|Ltrs|Box|Boxes|Set|Sets|Mtr|Mtrs|Unit|Units|Bag|Bags|Hrs|Days)\b\s*)?"
            r"([\d,]+\.\d{1,2}|[\d,]+)\s+"
            r"([\d,]+\.\d{1,2}|[\d,]+)"
            r"(?:\s+(\d+(?:\.\d+)?)\s*%?)?\s*$",
            re.IGNORECASE,
        )
        for raw_line in page_text.splitlines():
            line = re.sub(r"\s+", " ", raw_line).strip()
            if len(line) < 8 or skip_line_re.match(line):
                continue
            m = row_re.match(line)
            if not m:
                continue
            desc = m.group(1).strip(" -|:")
            if skip_line_re.match(desc):
                continue
            hsn = m.group(2) or ""
            qty = _to_float(m.group(3), 1.0)
            unit = m.group(4) or "Nos"
            rate = _to_float(m.group(5), 0.0)
            taxable = _to_float(m.group(6), 0.0)
            gst_rate = _to_float(m.group(7), 0.0) if m.group(7) else 0.0
            if taxable <= 0 and rate > 0:
                taxable = round(qty * rate, 2)
            if taxable <= 0:
                continue
            items.append(
                {
                    "description": desc,
                    "hsn_sac": hsn,
                    "qty": qty if qty > 0 else 1.0,
                    "unit": unit,
                    "rate": rate,
                    "taxable_value": taxable,
                    "gst_rate": gst_rate,
                    "cgst": 0.0,
                    "sgst": 0.0,
                    "igst": 0.0,
                }
            )
        return items

    @staticmethod
    def _parse_gst_invoice_page(
        page_text: str,
        page_tables: Optional[List[List[List[str]]]] = None,
        direction: str = "Purchase",
    ) -> Dict[str, Any]:
        text = page_text or ""
        upper_text = text.upper()
        dir_norm = "Sales" if str(direction).strip().lower() == "sales" else "Purchase"

        # 1. Invoice No (use horizontal whitespace only so "INVOICE\nNorthstar" never matches "No" in "Northstar")
        inv_no = ""
        inv_re = re.compile(
            r"\b(?:Tax[ \t]*Invoice[ \t]*No\.?|Invoice[ \t]*No\.?|Inv\.?[ \t]*No\.?|Bill[ \t]*No\.?|Invoice[ \t]*Number|Bill[ \t]*Number)\b"
            r"[ \t]*[:#\-]?[ \t]*([A-Za-z0-9][A-Za-z0-9/_\-]{0,40})",
            re.IGNORECASE,
        )
        for m in inv_re.finditer(text):
            cand = m.group(1).strip()
            if cand.upper() not in ("DATE", "DATED", "NO", "NUMBER", "GSTIN", "NA"):
                inv_no = cand
                break

        # 2. Invoice Date
        date_val_re = r"(\d{4}-\d{2}-\d{2}|\d{1,2}[-/\.](?:\d{1,2}|[A-Za-z]{3,9})[-/\.]\d{2,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{2,4})"
        inv_date = ""
        date_label_m = re.search(
            r"(?:Invoice\s*Date|Bill\s*Date|Inv\.?\s*Date|Dated|Date)[ \t]*[:#\-]?[ \t]*" + date_val_re,
            text,
            re.IGNORECASE,
        )
        if date_label_m:
            inv_date = date_label_m.group(1).strip()
        else:
            date_any_m = re.search(date_val_re, text)
            if date_any_m:
                inv_date = date_any_m.group(1).strip()

        # 3. Party GSTIN (handle 2 GSTINs based on direction)
        gstin_matches = list(re.finditer(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1})\b", upper_text))
        unique_gstins: List[Tuple[str, int]] = []
        seen_g = set()
        for gm in gstin_matches:
            g = gm.group(1)
            if g not in seen_g:
                seen_g.add(g)
                unique_gstins.append((g, gm.start()))

        party_gstin = ""
        if len(unique_gstins) == 1:
            party_gstin = unique_gstins[0][0]
        elif len(unique_gstins) >= 2:
            buyer_kw = ("buyer", "billed to", "bill to", "ship to", "customer", "recipient", "consignee", "sold to")
            supplier_kw = ("supplier", "seller", "from", "billed by", "vendor")
            if dir_norm == "Sales":
                picked = ""
                for g, pos_idx in unique_gstins:
                    ctx = text[max(0, pos_idx - 140) : pos_idx].lower()
                    if any(k in ctx for k in buyer_kw):
                        picked = g
                        break
                party_gstin = picked or unique_gstins[1][0]
            else:
                picked = ""
                for g, pos_idx in unique_gstins:
                    ctx = text[max(0, pos_idx - 140) : pos_idx].lower()
                    if any(k in ctx for k in supplier_kw) and not any(k in ctx for k in buyer_kw):
                        picked = g
                        break
                if not picked:
                    for g, pos_idx in unique_gstins:
                        ctx = text[max(0, pos_idx - 140) : pos_idx].lower()
                        if not any(k in ctx for k in buyer_kw):
                            picked = g
                            break
                party_gstin = picked or unique_gstins[0][0]

        # 4. Party Name
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
        header_skip_re = re.compile(
            r"^(?:tax\s*invoice|invoice|purchase\s*bill|sales\s*bill|bill\s*of\s*supply|debit\s*note|credit\s*note|"
            r"fictional|not\s+valid|not\s+a\s+valid|sample\b|illustrative|declaration|"
            r"original\s*for|duplicate\s*for|triplicate\s*for|gstin|pan|cin|page\s*\d+|"
            r"invoice\s*no|bill\s*no|date|dated|phone|tel|email|mobile|www\.|http|"
            r"cgst|sgst|igst|utgst|grand\s*total|sub\s*total|subtotal|taxable|round\s*off|amount\s*in\s*words|"
            r"--|not\s+valid|do\s+not\s+use|sample\s+invoice|for\s+illustrative|\[)",
            re.IGNORECASE,
        )

        def _extract_labeled_party(label_pattern: str) -> str:
            lbl_re = re.compile(label_pattern, re.IGNORECASE)
            for i, ln in enumerate(lines):
                m = lbl_re.match(ln)
                if not m:
                    continue
                val = (m.group(1) or "").strip(" :-")
                if not val and i + 1 < len(lines):
                    val = lines[i + 1].strip()
                val = re.sub(r"\bGSTIN\b.*$", "", val, flags=re.IGNORECASE).strip(" ,:-")
                if val and not header_skip_re.match(val):
                    return val
            return ""

        party_name = ""
        if dir_norm == "Sales":
            party_name = _extract_labeled_party(
                r"^(?:Buyer(?:\s*\([^)]*\))?|Billed\s*To|Bill\s*To|Customer(?:\s*Name)?|Consignee|Sold\s*To)[ \t]*[:\-]?[ \t]*(.*)$"
            )
        else:
            party_name = _extract_labeled_party(
                r"^(?:Supplier(?:\s*Name)?|Seller(?:\s*Name)?|Billed\s*By|Vendor(?:\s*Name)?|From)[ \t]*[:\-]?[ \t]*(.*)$"
            )

        if not party_name:
            for ln in lines[:12]:
                if ln.upper().startswith("M/S"):
                    party_name = re.sub(r"\bGSTIN\b.*$", "", ln, flags=re.IGNORECASE).strip(" ,:-")
                    break
        if not party_name:
            for ln in lines[:12]:
                if header_skip_re.match(ln):
                    continue
                if re.fullmatch(r"[\d\s\-/.,:]+", ln) or re.match(r"^\d+[\.\)]\s+.*\d+\.\d{2}", ln):
                    continue
                if any(k in ln.lower() for k in ("buyer", "bill to", "billed to", "ship to", "invoice no", "place of supply")):
                    continue
                if "not valid" in ln.lower() or "do not use" in ln.lower():
                    continue
                if "sample" in ln.lower() and len(ln) > 30:
                    continue
                if "—" in ln or "--" in ln:
                    continue
                party_name = re.sub(r"\bGSTIN\b.*$", "", ln, flags=re.IGNORECASE).strip(" ,:-")
                if party_name and len(party_name) <= 60:
                    break
                party_name = ""

        # 5. Place of Supply
        pos = ""
        pos_m = re.search(
            r"(?:Place\s*of\s*Supply|P\.?O\.?S\.?|State\s*Name)[ \t]*[:\-]?[ \t]*([A-Za-z0-9\s,&\-()]{2,50})",
            text,
            re.IGNORECASE,
        )
        if pos_m:
            pos = pos_m.group(1).splitlines()[0].strip(" ,:-")
        elif party_gstin and party_gstin[:2] in STATE_CODE_MAP:
            pos = STATE_CODE_MAP[party_gstin[:2]].title()

        # 6. Line Items
        line_items = BulkInvoiceEngine._parse_tables_line_items(page_tables or [])
        if not line_items:
            line_items = BulkInvoiceEngine._parse_text_line_items(text)

        # 7. Tax & Grand Totals (allow newline between label and value, and ReportLab 'I' rupee glyph)
        def _last_amount(pattern: str) -> float:
            matches = re.findall(pattern, text, re.IGNORECASE)
            if not matches:
                return 0.0
            return _to_float(matches[-1], 0.0)

        curr_prefix = r"(?:Rs\.?\s*|INR\s*|₹\s*|I(?=\d))?"
        cgst_total = _last_amount(rf"(?:CGST|Central\s*GST)(?:\s*@?\s*\d+(?:\.\d+)?%?)?\s*[:\-]?\s*{curr_prefix}([\d,]+\.\d{{1,2}}|[\d,]+)")
        sgst_total = _last_amount(rf"(?:SGST|State\s*GST|UTGST)(?:\s*@?\s*\d+(?:\.\d+)?%?)?\s*[:\-]?\s*{curr_prefix}([\d,]+\.\d{{1,2}}|[\d,]+)")
        igst_total = _last_amount(rf"(?:IGST|Integrated\s*GST)(?:\s*@?\s*\d+(?:\.\d+)?%?)?\s*[:\-]?\s*{curr_prefix}([\d,]+\.\d{{1,2}}|[\d,]+)")
        round_off = _last_amount(rf"(?:Round\s*Off|Rounding)\s*[:\-]?\s*{curr_prefix}([+\-]?[\d,]+\.\d{{1,2}}|[+\-]?[\d,]+)")
        grand_total = _last_amount(
            rf"(?:Grand\s*Total|Invoice\s*Total|Total\s*Invoice\s*Value|Net\s*Payable|Total\s*Amount|Payable\s*Amount)"
            rf"\s*[:\-]?\s*{curr_prefix}([\d,]+\.\d{{1,2}}|[\d,]+)"
        )

        item_cgst = round(sum(_to_float(i.get("cgst")) for i in line_items), 2)
        item_sgst = round(sum(_to_float(i.get("sgst")) for i in line_items), 2)
        item_igst = round(sum(_to_float(i.get("igst")) for i in line_items), 2)
        if item_cgst > 0:
            cgst_total = item_cgst
        if item_sgst > 0:
            sgst_total = item_sgst
        if item_igst > 0:
            igst_total = item_igst

        # Handle combined GST line (e.g. "GST (illustrative 18%)\nI153.90") when CGST/SGST/IGST aren't split
        if cgst_total == 0.0 and sgst_total == 0.0 and igst_total == 0.0:
            combined_gst = _last_amount(
                rf"\bGST\b(?:\s*\([^)]*\))?(?:\s*@?\s*\d+(?:\.\d+)?%?)?\s*[:\-]?\s*{curr_prefix}([\d,]+\.\d{{1,2}}|[\d,]+)"
            )
            if combined_gst > 0:
                is_interstate = False
                if len(unique_gstins) >= 2:
                    is_interstate = unique_gstins[0][0][:2] != unique_gstins[1][0][:2]
                if is_interstate:
                    igst_total = round(combined_gst, 2)
                else:
                    cgst_total = round(combined_gst / 2.0, 2)
                    sgst_total = round(combined_gst - cgst_total, 2)

        taxable_summary = _last_amount(
            rf"(?:Total\s*Taxable\s*(?:Value|Amount)|Taxable\s*(?:Value|Amount|Total)|Assessable\s*Value|Sub\s*Total|Subtotal|Basic\s*(?:Amount|Total))\s*[:\-]?\s*{curr_prefix}([\d,]+\.\d{{1,2}}|[\d,]+)"
        )
        taxable_sum = round(sum(_to_float(i.get("taxable_value")) for i in line_items), 2)
        if not line_items and grand_total > 0:
            calc_from_grand = round(max(0.0, grand_total - cgst_total - sgst_total - igst_total - round_off), 2)
            inferred_taxable = (
                taxable_summary
                if taxable_summary > 0
                and abs((taxable_summary + cgst_total + sgst_total + igst_total + round_off) - grand_total) <= 0.05
                else calc_from_grand
            )
            if inferred_taxable > 0:
                line_items.append(
                    {
                        "description": party_name or "Goods / Services",
                        "hsn_sac": "",
                        "qty": 1.0,
                        "unit": "Nos",
                        "rate": inferred_taxable,
                        "taxable_value": inferred_taxable,
                        "gst_rate": round(((cgst_total + sgst_total + igst_total) / inferred_taxable) * 100.0, 2)
                        if (cgst_total + sgst_total + igst_total) > 0
                        else 0.0,
                        "cgst": cgst_total,
                        "sgst": sgst_total,
                        "igst": igst_total,
                        "_synthesized": True,
                    }
                )
                taxable_sum = inferred_taxable

        if grand_total == 0.0 and taxable_sum > 0:
            grand_total = round(taxable_sum + cgst_total + sgst_total + igst_total + round_off, 2)

        # Distribute header-level GST proportionally to line items if line items had 0 tax
        if line_items and taxable_sum > 0 and item_cgst == 0 and item_sgst == 0 and item_igst == 0:
            if cgst_total > 0 or sgst_total > 0 or igst_total > 0:
                for it in line_items:
                    ratio = _to_float(it.get("taxable_value")) / taxable_sum
                    it["cgst"] = round(cgst_total * ratio, 2)
                    it["sgst"] = round(sgst_total * ratio, 2)
                    it["igst"] = round(igst_total * ratio, 2)
                    if taxable_sum > 0:
                        it["gst_rate"] = round(((cgst_total + sgst_total + igst_total) / taxable_sum) * 100.0, 2)

        conf = 0.78 if (inv_no and line_items and grand_total > 0) else (0.55 if inv_no or line_items else 0.35)
        return {
            "invoice_no": inv_no,
            "invoice_date": inv_date,
            "reference_no": "",
            "party_name": party_name,
            "party_gstin": party_gstin,
            "place_of_supply": pos,
            "line_items": line_items,
            "taxable_total": round(taxable_sum, 2),
            "cgst_total": round(cgst_total, 2),
            "sgst_total": round(sgst_total, 2),
            "igst_total": round(igst_total, 2),
            "round_off": round(round_off, 2),
            "grand_total": round(grand_total, 2),
            "confidence": conf,
            "_extraction_warning": "Extracted via deterministic GST PDF parser (AI structuring unavailable or skipped).",
        }

    # ------------------------------------------------------------------
    # Auto-Mapping against Tally Masters
    # ------------------------------------------------------------------
    def _safe_get_masters(self, company_name: str) -> Dict[str, Any]:
        if not self.tally_client:
            return {"ledgers": [], "stock_items": [], "units": [], "godowns": [], "voucher_types": []}
        try:
            res = self.tally_client.get_invoice_masters(company_name)
            if isinstance(res, dict) and res.get("ok"):
                return res
        except Exception as exc:
            logger.warning(f"Failed fetching invoice masters for {company_name}: {exc}")
        return {"ledgers": [], "stock_items": [], "units": [], "godowns": [], "voucher_types": []}

    def _build_and_map_invoice(
        self,
        batch_id: str,
        source_filename: str,
        file_format: str,
        file_hash: str,
        direction: str,
        invoice_mode: str,
        raw_inv: Dict[str, Any],
        masters: Dict[str, Any],
        is_duplicate: bool = False,
        doc_id: str = "",
        invoice_seq: int = 1,
    ) -> Dict[str, Any]:
        invoice_id = f"inv_{uuid.uuid4().hex[:12]}"
        now = _now_iso()

        # Respect AI detected direction only when explicitly confident; keep batch direction unless blank
        dir_norm = "Sales" if str(direction).strip().lower() == "sales" else "Purchase"
        company_info = masters.get("company_info") or {}
        own_gstin = str(company_info.get("gstin") or "").strip().upper()
        own_state = str(company_info.get("state") or "").strip()

        raw_lines = raw_inv.get("line_items") or []
        line_items: List[Dict[str, Any]] = []
        for idx_l, it in enumerate(raw_lines, start=1):
            desc = str(it.get("description") or it.get("name") or "").strip()
            name_short = str(it.get("name") or desc).strip()
            qty = _to_float(it.get("qty"), 1.0)
            rate = _to_float(it.get("rate"), 0.0)
            gross_amt = round(_to_float(it.get("gross_amount"), qty * rate), 2)
            disc_pct = _to_float(it.get("discount_pct"), 0.0)
            disc_amt = _to_float(it.get("discount_amount"), 0.0)
            if disc_amt == 0.0 and disc_pct > 0 and gross_amt > 0:
                disc_amt = round(gross_amt * disc_pct / 100.0, 2)
            taxable_v = round(_to_float(it.get("taxable_value"), max(0.0, gross_amt - disc_amt)), 2)
            cgst_v = round(_to_float(it.get("cgst"), 0.0), 2)
            sgst_v = round(_to_float(it.get("sgst"), 0.0), 2)
            igst_v = round(_to_float(it.get("igst"), 0.0), 2)
            cess_v = round(_to_float(it.get("cess"), 0.0), 2)
            other_c = round(_to_float(it.get("other_charges"), 0.0), 2)
            gst_r = _to_float(it.get("gst_rate"), 0.0)
            if gst_r == 0.0 and taxable_v > 0 and (cgst_v + sgst_v + igst_v) > 0:
                gst_r = round(((cgst_v + sgst_v + igst_v) / taxable_v) * 100.0, 2)
            line_tot = round(_to_float(it.get("line_total"), taxable_v + cgst_v + sgst_v + igst_v + cess_v + other_c), 2)
            line_items.append({
                "sr_no": it.get("sr_no") or idx_l,
                "name": name_short,
                "description": desc,
                "hsn_sac": str(it.get("hsn_sac") or it.get("hsn") or "").strip(),
                "qty": qty,
                "unit": str(it.get("unit") or "Nos").strip() or "Nos",
                "rate": rate,
                "gross_amount": gross_amt,
                "discount_pct": disc_pct,
                "discount_amount": disc_amt,
                "taxable_value": taxable_v,
                "gst_rate": gst_r,
                "cgst_rate": _to_float(it.get("cgst_rate"), gst_r / 2.0 if cgst_v > 0 else 0.0),
                "cgst": cgst_v,
                "sgst_rate": _to_float(it.get("sgst_rate"), gst_r / 2.0 if sgst_v > 0 else 0.0),
                "sgst": sgst_v,
                "igst_rate": _to_float(it.get("igst_rate"), gst_r if igst_v > 0 else 0.0),
                "igst": igst_v,
                "cess_rate": _to_float(it.get("cess_rate"), 0.0),
                "cess": cess_v,
                "other_charges": other_c,
                "line_total": line_tot,
                "confidence": _to_float(it.get("confidence"), _to_float(raw_inv.get("confidence"), 0.85)),
                "uncertain_fields": list(it.get("uncertain_fields") or []),
                "_synthesized": bool(it.get("_synthesized", False)),
            })

        taxable_total = round(sum(_to_float(i.get("taxable_value")) for i in line_items), 2)
        if taxable_total == 0.0:
            taxable_total = round(_to_float(raw_inv.get("taxable_total"), 0.0), 2)
        cgst_total = round(sum(_to_float(i.get("cgst")) for i in line_items), 2)
        if cgst_total == 0.0:
            cgst_total = round(_to_float(raw_inv.get("cgst_total"), 0.0), 2)
        sgst_total = round(sum(_to_float(i.get("sgst")) for i in line_items), 2)
        if sgst_total == 0.0:
            sgst_total = round(_to_float(raw_inv.get("sgst_total"), 0.0), 2)
        igst_total = round(sum(_to_float(i.get("igst")) for i in line_items), 2)
        if igst_total == 0.0:
            igst_total = round(_to_float(raw_inv.get("igst_total"), 0.0), 2)
        cess_total = round(sum(_to_float(i.get("cess")) for i in line_items), 2)
        if cess_total == 0.0:
            cess_total = round(_to_float(raw_inv.get("cess_total"), 0.0), 2)
        discount_total = round(_to_float(raw_inv.get("total_discount"), sum(_to_float(i.get("discount_amount")) for i in line_items)), 2)

        charges: List[Dict[str, Any]] = []
        for ch_key, ch_label in (("freight_charges", "Freight Charges"), ("packing_charges", "Packing Charges"), ("other_charges", "Other Charges")):
            ch_amt = round(_to_float(raw_inv.get(ch_key), 0.0), 2)
            if ch_amt != 0.0:
                charges.append({"label": ch_label, "ledger_name": "", "amount": ch_amt})

        round_off = round(_to_float(raw_inv.get("round_off"), 0.0), 2)
        charges_sum = round(sum(_to_float(c.get("amount")) for c in charges), 2)
        grand_total = round(_to_float(raw_inv.get("grand_total"), 0.0), 2)
        if grand_total == 0.0 and taxable_total > 0:
            grand_total = round(taxable_total + cgst_total + sgst_total + igst_total + cess_total + charges_sum + round_off, 2)

        if igst_total > 0:
            tax_mode = "IGST"
        elif cgst_total > 0 or sgst_total > 0:
            tax_mode = "CGST_SGST"
        else:
            tax_mode = "NONE"

        supplier_gstin = str(raw_inv.get("supplier_gstin") or "").strip().upper()
        buyer_gstin = str(raw_inv.get("buyer_gstin") or "").strip().upper()
        raw_party_gstin = str(raw_inv.get("party_gstin") or "").strip().upper()

        if dir_norm == "Sales":
            party_name = str(raw_inv.get("buyer_name") or raw_inv.get("party_name") or "").strip()
            party_gstin = buyer_gstin or (raw_party_gstin if raw_party_gstin != own_gstin else "")
            if not supplier_gstin and own_gstin:
                supplier_gstin = own_gstin
            party_pan = str(raw_inv.get("buyer_pan") or raw_inv.get("party_pan") or "").strip().upper()
            party_address = str(raw_inv.get("buyer_address") or "").strip()
            party_state = str(raw_inv.get("buyer_state") or "").strip()
        else:
            party_name = str(raw_inv.get("supplier_name") or raw_inv.get("party_name") or "").strip()
            party_gstin = supplier_gstin or (raw_party_gstin if raw_party_gstin != own_gstin else "")
            if not buyer_gstin and own_gstin:
                buyer_gstin = own_gstin
            party_pan = str(raw_inv.get("supplier_pan") or raw_inv.get("party_pan") or "").strip().upper()
            party_address = str(raw_inv.get("supplier_address") or "").strip()
            party_state = str(raw_inv.get("supplier_state") or "").strip()

        if not party_pan and len(party_gstin) == 15:
            party_pan = party_gstin[2:12]

        ledgers = masters.get("ledgers") or []
        stock_items = masters.get("stock_items") or []
        vch_types = masters.get("voucher_types") or []

        party_candidates = self._match_party_candidates(party_name, party_gstin, party_pan, dir_norm, ledgers)
        top_party = party_candidates[0] if party_candidates else None
        mapped_party = top_party["name"] if top_party and top_party["confidence"] >= 0.65 else ""

        matching_meta: Dict[str, Any] = {
            "party_confidence": top_party["confidence"] if top_party else 0.0,
            "party_reason": top_party["reason"] if top_party else "No matching Tally ledger found",
            "company_gstin": own_gstin,
            "company_state": own_state,
        }
        if not party_gstin and top_party and top_party.get("gstin") and top_party["confidence"] >= 0.85:
            matching_meta["suggested_gstin_from_master"] = top_party["gstin"]

        mapped_vch_type = self._match_voucher_type(dir_norm, vch_types)
        base_ps_ledger = self._match_purchase_sales_ledger(dir_norm, ledgers)

        mapped_items: List[Dict[str, Any]] = []
        for item in line_items:
            desc = str(item.get("description") or item.get("name") or "").strip()
            hsn = str(item.get("hsn_sac") or "").strip()
            unit_raw = str(item.get("unit") or "Nos").strip()
            stock_match = self._match_stock_item_rich(desc, hsn, unit_raw, stock_items)
            mapped_items.append(
                {
                    **item,
                    "mapped_stock_item": stock_match["matched_name"] or desc,
                    "stock_item_exists": stock_match["exists"],
                    "stock_match_confidence": stock_match["confidence"],
                    "stock_match_reason": stock_match["reason"],
                    "stock_candidates": stock_match["candidates"],
                    "mapped_ledger": base_ps_ledger,
                }
            )

        accounting_ledgers: List[Dict[str, Any]] = []
        if taxable_total > 0:
            accounting_ledgers.append(
                {
                    "ledger_name": base_ps_ledger,
                    "amount": taxable_total,
                    "gst_rate": _to_float(line_items[0].get("gst_rate")) if line_items else 0.0,
                }
            )

        warnings: List[str] = []
        if is_duplicate:
            warnings.append("Duplicate file warning: identical SHA-256 hash already exists in this company.")
        if raw_inv.get("_extraction_warning"):
            warnings.append(str(raw_inv["_extraction_warning"]))

        pos_val = str(raw_inv.get("place_of_supply") or "").strip()
        if not pos_val and party_state:
            pos_val = party_state

        record: Dict[str, Any] = {
            "invoice_id": invoice_id,
            "batch_id": batch_id,
            "doc_id": doc_id,
            "source_pages": list(raw_inv.get("source_pages") or [1]),
            "invoice_seq": int(invoice_seq or 1),
            "source_filename": source_filename,
            "file_format": file_format,
            "file_hash": file_hash,
            "direction": dir_norm,
            "invoice_mode": invoice_mode,
            "invoice_no": str(raw_inv.get("invoice_no") or "").strip(),
            "invoice_date": str(raw_inv.get("invoice_date") or "").strip(),
            "reference_no": str(raw_inv.get("reference_no") or "").strip(),
            "po_number": str(raw_inv.get("po_number") or "").strip(),
            "party_name": party_name,
            "party_gstin": party_gstin,
            "supplier_gstin": supplier_gstin,
            "buyer_gstin": buyer_gstin,
            "party_pan": party_pan,
            "party_address": party_address,
            "party_state": party_state,
            "place_of_supply": pos_val,
            "reverse_charge": bool(raw_inv.get("reverse_charge", False)),
            "mapped_party_ledger": mapped_party,
            "mapped_voucher_type": mapped_vch_type,
            "mapped_tax_mode": tax_mode,
            "taxable_total": taxable_total,
            "cgst_total": cgst_total,
            "sgst_total": sgst_total,
            "igst_total": igst_total,
            "cess_total": cess_total,
            "discount_total": discount_total,
            "charges": charges,
            "round_off": round_off,
            "grand_total": grand_total,
            "amount_in_words": str(raw_inv.get("amount_in_words") or "").strip(),
            "paid_amount": round(_to_float(raw_inv.get("paid_amount"), 0.0), 2),
            "balance_due": round(_to_float(raw_inv.get("balance_due"), 0.0), 2),
            "line_items": mapped_items,
            "ledgers": accounting_ledgers,
            "suggested_parties": party_candidates,
            "matching_meta": matching_meta,
            "narration": str(raw_inv.get("narration") or "").strip(),
            "confidence": _to_float(raw_inv.get("confidence"), 0.0),
            "uncertain_fields": list(raw_inv.get("uncertain_fields") or []),
            "handwriting_detected": bool(raw_inv.get("handwriting_detected", False)),
            "extraction_source": str(raw_inv.get("_extraction_source") or "ocr_ai"),
            "extraction_status": "failed" if raw_inv.get("_extraction_error_code") else "ok",
            "review_status": "pending",
            "reviewed_by": "",
            "reviewed_at": "",
            "user_overrides": {},
            "audit_history": [{"ts": now, "action": "ingested", "source": str(raw_inv.get("_extraction_source") or "ocr_ai")}],
            "posting_status": "pending",
            "tally_error": "",
            "created_at": now,
            "updated_at": now,
        }
        record["original_extracted"] = {
            "invoice_no": record["invoice_no"],
            "invoice_date": record["invoice_date"],
            "party_name": record["party_name"],
            "party_gstin": record["party_gstin"],
            "place_of_supply": record["place_of_supply"],
            "taxable_total": record["taxable_total"],
            "cgst_total": record["cgst_total"],
            "sgst_total": record["sgst_total"],
            "igst_total": record["igst_total"],
            "cess_total": record["cess_total"],
            "discount_total": record["discount_total"],
            "round_off": record["round_off"],
            "grand_total": record["grand_total"],
            "line_items": json.loads(json.dumps(mapped_items)),
        }
        recalc = self._compute_recalculated_and_field_status(record)
        record["recalculated"] = recalc["recalculated"]
        record["field_status"] = recalc["field_status"]
        record["validation_errors"] = warnings + recalc["mismatch_messages"]
        return record

    def _match_stock_item_rich(
        self,
        query: str,
        hsn_sac: str,
        unit: str,
        stock_items: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        q = _norm_text(query)
        hsn_clean = re.sub(r"\D", "", str(hsn_sac or ""))
        u_clean = _norm_text(unit)
        if not q or not stock_items:
            return {"matched_name": "", "exists": False, "confidence": 0.0, "reason": "No matching Tally stock item", "candidates": []}

        q_tokens = set(q.split())
        scored: List[Dict[str, Any]] = []
        for s in stock_items:
            c_str = str(s.get("Name") or "").strip() if isinstance(s, dict) else str(s or "").strip()
            if not c_str:
                continue
            cn = _norm_text(c_str)
            if not cn:
                continue
            reasons: List[str] = []
            if cn == q:
                score = 1.0
                reasons.append("Exact name")
            else:
                c_tokens = set(cn.split())
                if c_tokens and c_tokens.issubset(q_tokens):
                    score = 0.88 + 0.05 * (len(c_tokens) / max(len(q_tokens), 1))
                    reasons.append("Token subset")
                elif q in cn or cn in q:
                    score = 0.78
                    reasons.append("Substring match")
                else:
                    score = difflib.SequenceMatcher(None, q, cn).ratio()
                    if score >= 0.62:
                        reasons.append("Similar spelling")

            if isinstance(s, dict):
                s_hsn = re.sub(r"\D", "", str(s.get("HSNCode") or ""))
                if hsn_clean and s_hsn and (s_hsn == hsn_clean or (len(hsn_clean) >= 4 and s_hsn.startswith(hsn_clean[:4]))):
                    score = min(0.99, score + 0.08)
                    reasons.append(f"HSN {s_hsn}")
                s_unit = _norm_text(s.get("BaseUnits") or "")
                if u_clean and s_unit and s_unit == u_clean:
                    score = min(0.99, score + 0.03)
                    reasons.append(f"Unit {s.get('BaseUnits')}")

            if score >= 0.55:
                scored.append({
                    "name": c_str,
                    "confidence": round(min(1.0, score), 2),
                    "reason": " + ".join(reasons) or "Fuzzy similarity",
                    "unit": s.get("BaseUnits", "") if isinstance(s, dict) else "",
                    "hsn_code": s.get("HSNCode", "") if isinstance(s, dict) else "",
                })

        scored.sort(key=lambda x: x["confidence"], reverse=True)
        top = scored[0] if scored else None
        if top and top["confidence"] >= 0.62:
            return {
                "matched_name": top["name"],
                "exists": True,
                "confidence": top["confidence"],
                "reason": top["reason"],
                "candidates": scored[:5],
            }
        return {"matched_name": "", "exists": False, "confidence": 0.0, "reason": "No matching Tally stock item", "candidates": scored[:5]}

    @staticmethod
    def _match_stock_item(query: str, stock_names: List[str]) -> Tuple[str, bool]:
        q = _norm_text(query)
        if not q or not stock_names:
            return ("", False)
        q_tokens = set(q.split())
        best_name = ""
        best_score = 0.0
        for cand in stock_names:
            c_str = str(cand or "").strip()
            if not c_str:
                continue
            cn = _norm_text(c_str)
            if not cn:
                continue
            if cn == q:
                return (c_str, True)
            c_tokens = set(cn.split())
            if c_tokens and c_tokens.issubset(q_tokens):
                score = 0.90 + 0.05 * (len(c_tokens) / max(len(q_tokens), 1))
            elif q in cn or cn in q:
                score = 0.78
            else:
                score = difflib.SequenceMatcher(None, q, cn).ratio()
            if score > best_score:
                best_score = score
                best_name = c_str
        if best_score >= 0.62:
            return (best_name, True)
        return ("", False)

    @staticmethod
    def _fuzzy_match_name(query: str, candidates: List[str], cutoff: float = 0.62) -> str:
        q = _norm_text(query)
        if not q or not candidates:
            return ""
        best_name = ""
        best_score = 0.0
        for cand in candidates:
            c_str = str(cand or "").strip()
            if not c_str:
                continue
            cn = _norm_text(c_str)
            if cn == q:
                return c_str
            score = difflib.SequenceMatcher(None, q, cn).ratio()
            if q in cn or cn in q:
                score = max(score, 0.85)
            if score > best_score:
                best_score = score
                best_name = c_str
        return best_name if best_score >= cutoff else ""

    def _match_party_candidates(
        self,
        party_name: str,
        party_gstin: str,
        party_pan: str,
        direction: str,
        ledgers: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        preferred_group = "sundry creditors" if direction == "Purchase" else "sundry debtors"
        q_norm = _norm_text(party_name)
        q_stripped = _strip_legal_suffixes(party_name)
        gst_clean = (party_gstin or "").strip().upper()
        pan_clean = (party_pan or "").strip().upper() or (gst_clean[2:12] if len(gst_clean) == 15 else "")

        excluded_groups = ("bank accounts", "bank od", "bank occ", "cash-in-hand", "duties & taxes", "sales accounts", "purchase accounts")
        candidates: List[Dict[str, Any]] = []

        for l in ledgers:
            lname = str(l.get("Name") or "").strip()
            if not lname:
                continue
            parent = str(l.get("Parent") or "").lower()
            primary = str(l.get("_PrimaryGroup") or "").lower()
            is_pref = preferred_group in parent or preferred_group in primary
            is_other_party = ("sundry creditors" in parent or "sundry debtors" in parent or "sundry creditors" in primary or "sundry debtors" in primary)
            if not is_pref and any(eg in parent or eg in primary for eg in excluded_groups):
                continue

            l_gst = str(l.get("PartyGSTIN") or l.get("GSTRegGSTIN") or "").strip().upper()
            l_pan = str(l.get("IncomeTaxNumber") or "").strip().upper() or (l_gst[2:12] if len(l_gst) == 15 else "")
            l_state = str(l.get("StateName") or l.get("LedStateName") or "").strip()

            score = 0.0
            reason = ""
            if gst_clean and l_gst and gst_clean == l_gst:
                score = 0.99 if is_pref else 0.94
                reason = "Exact GSTIN match"
            elif pan_clean and l_pan and pan_clean == l_pan:
                score = 0.93 if is_pref else 0.86
                reason = "PAN match"
            elif q_norm:
                ln_norm = _norm_text(lname)
                ln_stripped = _strip_legal_suffixes(lname)
                if ln_norm == q_norm:
                    score = 0.97 if is_pref else 0.88
                    reason = "Exact name match"
                elif q_stripped and ln_stripped and q_stripped == ln_stripped:
                    score = 0.93 if is_pref else 0.84
                    reason = "Normalized name match (Pvt Ltd / Co variant)"
                else:
                    r1 = difflib.SequenceMatcher(None, q_norm, ln_norm).ratio()
                    r2 = difflib.SequenceMatcher(None, q_stripped, ln_stripped).ratio() if (q_stripped and ln_stripped) else 0.0
                    best_r = max(r1, r2)
                    if q_stripped and ln_stripped and (q_stripped in ln_stripped or ln_stripped in q_stripped):
                        best_r = max(best_r, 0.84)
                    if best_r >= 0.62 and (is_pref or is_other_party or best_r >= 0.80):
                        score = best_r if is_pref else round(best_r * 0.90, 2)
                        reason = "Name similarity"

            if score >= 0.62:
                candidates.append({
                    "name": lname,
                    "confidence": round(min(1.0, score), 2),
                    "reason": reason,
                    "gstin": l_gst,
                    "state": l_state,
                    "group": l.get("Parent") or l.get("_PrimaryGroup") or "",
                })

        candidates.sort(key=lambda x: x["confidence"], reverse=True)
        return candidates[:6]

    def _match_party_ledger(
        self,
        party_name: str,
        party_gstin: str,
        direction: str,
        ledgers: List[Dict[str, Any]],
    ) -> str:
        cands = self._match_party_candidates(party_name, party_gstin, "", direction, ledgers)
        if cands and cands[0]["confidence"] >= 0.65:
            return cands[0]["name"]
        return ""

    @staticmethod
    def _match_voucher_type(direction: str, vch_types: List[Dict[str, Any]]) -> str:
        for vt in vch_types:
            name = str(vt.get("Name") or "").strip()
            if name.lower() == direction.lower():
                return name
        return direction

    @staticmethod
    def _match_purchase_sales_ledger(direction: str, ledgers: List[Dict[str, Any]]) -> str:
        target_group = "purchase accounts" if direction == "Purchase" else "sales accounts"
        for l in ledgers:
            parent = str(l.get("Parent") or "").lower()
            primary = str(l.get("_PrimaryGroup") or "").lower()
            if target_group in parent or target_group in primary:
                return str(l.get("Name") or "").strip()
        return "Purchase" if direction == "Purchase" else "Sales"

    @staticmethod
    def _match_gst_ledger(
        tax_type: str,
        direction: str,
        rate: float,
        ledgers: List[Dict[str, Any]],
    ) -> str:
        """Matches CGST/SGST/IGST ledger by tax type, Input/Output direction, and optional rate."""
        dir_kw = "input" if direction == "Purchase" else "output"
        tax_kw = tax_type.lower()
        rate_str = f"{rate:g}" if rate > 0 else ""

        duty_ledgers = [
            str(l.get("Name") or "").strip()
            for l in ledgers
            if "duties" in str(l.get("Parent") or "").lower()
            or "duties" in str(l.get("_PrimaryGroup") or "").lower()
            or tax_kw in str(l.get("Name") or "").lower()
        ]

        best = ""
        best_score = -1
        for name in duty_ledgers:
            nl = name.lower()
            if tax_kw not in nl:
                continue
            score = 1
            if dir_kw in nl:
                score += 3
            if rate_str and re.search(rf"\b{re.escape(rate_str)}\s*%?", nl):
                score += 2
            if score > best_score:
                best_score = score
                best = name

        if best:
            return best
        return f"{'Input' if direction == 'Purchase' else 'Output'} {tax_type.upper()}"

    @staticmethod
    def _match_round_off_ledger(ledgers: List[Dict[str, Any]]) -> str:
        for l in ledgers:
            name = str(l.get("Name") or "").strip()
            if "round" in name.lower() and "off" in name.lower():
                return name
        return "Round Off"

    # ------------------------------------------------------------------
    # Persistence & Updates (with Provenance & Audit Trail)
    # ------------------------------------------------------------------
    def _insert_invoice(self, inv: Dict[str, Any]) -> None:
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO automation_invoices (
                    invoice_id, batch_id, doc_id, source_pages_json, invoice_seq,
                    source_filename, file_format, file_hash,
                    direction, invoice_mode, invoice_no, invoice_date, reference_no, po_number,
                    party_name, party_gstin, supplier_gstin, buyer_gstin, party_pan,
                    party_address, party_state, place_of_supply, reverse_charge,
                    mapped_party_ledger, mapped_voucher_type, mapped_tax_mode,
                    taxable_total, cgst_total, sgst_total, igst_total, cess_total, discount_total,
                    charges_json, round_off, grand_total, amount_in_words, paid_amount, balance_due,
                    line_items_json, ledgers_json, confidence, validation_errors_json,
                    original_extracted_json, recalculated_json, user_overrides_json,
                    field_status_json, audit_history_json, suggested_parties_json, matching_meta_json,
                    narration, review_status, reviewed_by, reviewed_at,
                    extraction_source, extraction_status,
                    posting_status, tally_error, created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    inv["invoice_id"],
                    inv["batch_id"],
                    inv.get("doc_id", ""),
                    json.dumps(inv.get("source_pages") or [1]),
                    int(inv.get("invoice_seq", 1)),
                    inv["source_filename"],
                    inv["file_format"],
                    inv["file_hash"],
                    inv["direction"],
                    inv["invoice_mode"],
                    inv["invoice_no"],
                    inv["invoice_date"],
                    inv["reference_no"],
                    inv.get("po_number", ""),
                    inv["party_name"],
                    inv["party_gstin"],
                    inv.get("supplier_gstin", ""),
                    inv.get("buyer_gstin", ""),
                    inv.get("party_pan", ""),
                    inv.get("party_address", ""),
                    inv.get("party_state", ""),
                    inv["place_of_supply"],
                    1 if inv.get("reverse_charge") else 0,
                    inv["mapped_party_ledger"],
                    inv["mapped_voucher_type"],
                    inv["mapped_tax_mode"],
                    inv["taxable_total"],
                    inv["cgst_total"],
                    inv["sgst_total"],
                    inv["igst_total"],
                    inv.get("cess_total", 0.0),
                    inv.get("discount_total", 0.0),
                    json.dumps(inv.get("charges") or []),
                    inv["round_off"],
                    inv["grand_total"],
                    inv.get("amount_in_words", ""),
                    inv.get("paid_amount", 0.0),
                    inv.get("balance_due", 0.0),
                    json.dumps(inv["line_items"]),
                    json.dumps(inv["ledgers"]),
                    inv["confidence"],
                    json.dumps(inv["validation_errors"]),
                    json.dumps(inv.get("original_extracted") or {}),
                    json.dumps(inv.get("recalculated") or {}),
                    json.dumps(inv.get("user_overrides") or {}),
                    json.dumps(inv.get("field_status") or {}),
                    json.dumps(inv.get("audit_history") or []),
                    json.dumps(inv.get("suggested_parties") or []),
                    json.dumps(inv.get("matching_meta") or {}),
                    inv.get("narration", ""),
                    inv.get("review_status", "pending"),
                    inv.get("reviewed_by", ""),
                    inv.get("reviewed_at", ""),
                    inv.get("extraction_source", "ocr_ai"),
                    inv.get("extraction_status", "ok"),
                    inv["posting_status"],
                    inv["tally_error"],
                    inv["created_at"],
                    inv["updated_at"],
                ),
            )
            con.commit()

    @staticmethod
    def _row_to_invoice_dict(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["line_items"] = json.loads(d.pop("line_items_json", "[]") or "[]")
        d["ledgers"] = json.loads(d.pop("ledgers_json", "[]") or "[]")
        d["validation_errors"] = json.loads(d.pop("validation_errors_json", "[]") or "[]")
        d["source_pages"] = json.loads(d.pop("source_pages_json", "[]") or "[]")
        d["charges"] = json.loads(d.pop("charges_json", "[]") or "[]")
        d["original_extracted"] = json.loads(d.pop("original_extracted_json", "{}") or "{}")
        d["recalculated"] = json.loads(d.pop("recalculated_json", "{}") or "{}")
        d["user_overrides"] = json.loads(d.pop("user_overrides_json", "{}") or "{}")
        d["field_status"] = json.loads(d.pop("field_status_json", "{}") or "{}")
        d["audit_history"] = json.loads(d.pop("audit_history_json", "[]") or "[]")
        d["suggested_parties"] = json.loads(d.pop("suggested_parties_json", "[]") or "[]")
        d["matching_meta"] = json.loads(d.pop("matching_meta_json", "{}") or "{}")
        d["reverse_charge"] = bool(d.get("reverse_charge", 0))
        return d

    def _compute_recalculated_and_field_status(self, inv: Dict[str, Any]) -> Dict[str, Any]:
        """Computes deterministic arithmetic breakdown, mismatch explanations, and field-level statuses."""
        items = inv.get("line_items") or []
        charges = inv.get("charges") or []
        uncertain = set(str(u) for u in (inv.get("uncertain_fields") or []))
        overrides = inv.get("user_overrides") or {}
        field_status: Dict[str, str] = {}
        mismatch_messages: List[str] = []

        exp_taxable = 0.0
        exp_cgst = 0.0
        exp_sgst = 0.0
        exp_igst = 0.0
        exp_cess = 0.0
        line_math_issues: List[str] = []

        for idx, it in enumerate(items, start=1):
            qty = _to_float(it.get("qty"), 0.0)
            rate = _to_float(it.get("rate"), 0.0)
            disc = _to_float(it.get("discount_amount"), 0.0)
            taxable = _to_float(it.get("taxable_value"), 0.0)
            cgst = _to_float(it.get("cgst"), 0.0)
            sgst = _to_float(it.get("sgst"), 0.0)
            igst = _to_float(it.get("igst"), 0.0)
            cess = _to_float(it.get("cess"), 0.0)
            gst_r = _to_float(it.get("gst_rate"), 0.0)

            exp_taxable += taxable
            exp_cgst += cgst
            exp_sgst += sgst
            exp_igst += igst
            exp_cess += cess

            if qty > 0 and rate > 0:
                calc_taxable = round(qty * rate - disc, 2)
                if abs(calc_taxable - taxable) > 1.0:
                    line_math_issues.append(
                        f"Item {idx}: Qty ({qty:g}) x Rate ({rate:.2f}) - Discount ({disc:.2f}) = ₹{calc_taxable:,.2f}, vs extracted taxable ₹{taxable:,.2f}"
                    )
            if gst_r > 0 and taxable > 0 and (cgst + sgst + igst) > 0:
                exp_line_tax = round(taxable * gst_r / 100.0, 2)
                got_line_tax = round(cgst + sgst + igst, 2)
                if abs(exp_line_tax - got_line_tax) > 1.5:
                    line_math_issues.append(
                        f"Item {idx}: {gst_r:g}% GST on ₹{taxable:,.2f} = ₹{exp_line_tax:,.2f}, vs extracted tax ₹{got_line_tax:,.2f}"
                    )

        exp_taxable = round(exp_taxable, 2) if items else round(_to_float(inv.get("taxable_total")), 2)
        exp_cgst = round(exp_cgst, 2) if (items and exp_cgst > 0) else round(_to_float(inv.get("cgst_total")), 2)
        exp_sgst = round(exp_sgst, 2) if (items and exp_sgst > 0) else round(_to_float(inv.get("sgst_total")), 2)
        exp_igst = round(exp_igst, 2) if (items and exp_igst > 0) else round(_to_float(inv.get("igst_total")), 2)
        exp_cess = round(exp_cess, 2) if (items and exp_cess > 0) else round(_to_float(inv.get("cess_total")), 2)
        charges_sum = round(sum(_to_float(c.get("amount")) for c in charges), 2)
        round_off = round(_to_float(inv.get("round_off")), 2)
        doc_grand = round(_to_float(inv.get("grand_total")), 2)
        recalc_grand = round(exp_taxable + exp_cgst + exp_sgst + exp_igst + exp_cess + charges_sum + round_off, 2)
        diff = round(doc_grand - recalc_grand, 2)

        likely_causes: List[str] = list(line_math_issues)
        if abs(diff) > 0.05:
            if abs(diff - charges_sum) > 0.05 and charges_sum == 0 and abs(diff) > 1.0:
                likely_causes.append("Check quantity, rate, missing line item, discount, tax amount, or additional freight/packing charge.")
            mismatch_messages.append(
                f"Financial mismatch: Document total ₹{doc_grand:,.2f} vs recalculated ₹{recalc_grand:,.2f} (diff ₹{diff:,.2f}). " + (" ".join(likely_causes) if likely_causes else "")
            )
        elif line_math_issues:
            mismatch_messages.extend(line_math_issues)

        # Field-level statuses (do not invent coordinates; map deterministically to verification badge states)
        conf = _to_float(inv.get("confidence"), 0.85)
        for fk in ("invoice_no", "invoice_date", "party_name", "party_gstin", "place_of_supply", "grand_total", "mapped_party_ledger"):
            val = str(inv.get(fk) or "").strip()
            if fk in overrides:
                field_status[fk] = "user_corrected"
            elif not val or (fk == "grand_total" and doc_grand <= 0):
                field_status[fk] = "missing"
            elif fk in uncertain or conf < 0.60:
                field_status[fk] = "low_confidence"
            elif fk == "grand_total" and abs(diff) > 0.05:
                field_status[fk] = "mismatch"
            elif fk == "party_gstin" and val and (not GSTIN_REGEX.match(val.upper()) or not is_valid_gstin_checksum(val)):
                field_status[fk] = "needs_review"
            else:
                field_status[fk] = "verified"

        recalculated = {
            "expected_taxable_total": exp_taxable,
            "expected_cgst_total": exp_cgst,
            "expected_sgst_total": exp_sgst,
            "expected_igst_total": exp_igst,
            "expected_cess_total": exp_cess,
            "expected_charges_total": charges_sum,
            "round_off": round_off,
            "document_grand_total": doc_grand,
            "recalculated_grand_total": recalc_grand,
            "difference": diff,
            "has_mismatch": abs(diff) > 0.05 or len(line_math_issues) > 0,
            "likely_causes": likely_causes,
        }
        return {"recalculated": recalculated, "field_status": field_status, "mismatch_messages": mismatch_messages}

    def update_invoice(self, invoice_id: str, updates: Dict[str, Any], actor: str = "") -> Dict[str, Any]:
        with self._connect() as con:
            row = con.execute(
                "SELECT * FROM automation_invoices WHERE invoice_id = ?",
                (invoice_id,),
            ).fetchone()
            if not row:
                return {"ok": False, "error": f"Invoice not found: {invoice_id}"}
            inv = self._row_to_invoice_dict(row)
            if inv.get("posting_status") == "posted":
                return {"ok": False, "error": f"Invoice '{inv.get('invoice_no')}' is already posted to Tally and cannot be modified."}

            overrides = dict(inv.get("user_overrides") or {})
            audit_hist = list(inv.get("audit_history") or [])
            now_t = _now_iso()

            editable_scalars = {
                "invoice_no", "invoice_date", "reference_no", "po_number",
                "party_name", "party_gstin", "supplier_gstin", "buyer_gstin",
                "party_pan", "party_address", "party_state", "place_of_supply",
                "reverse_charge", "mapped_party_ledger", "mapped_voucher_type",
                "mapped_tax_mode", "invoice_mode", "taxable_total", "cgst_total",
                "sgst_total", "igst_total", "cess_total", "discount_total",
                "round_off", "grand_total", "amount_in_words", "narration",
                "review_status", "reviewed_by", "reviewed_at", "extraction_source", "extraction_status",
            }
            changed_fields: List[str] = []
            for k in editable_scalars:
                if k in updates and updates[k] != inv.get(k):
                    overrides[k] = {"previous": inv.get(k), "updated": updates[k], "updated_at": now_t}
                    inv[k] = updates[k]
                    changed_fields.append(k)

            for meta_k in ("original_extracted", "suggested_parties", "matching_meta", "field_status", "audit_history"):
                if meta_k in updates and updates[meta_k] is not None:
                    inv[meta_k] = updates[meta_k]
            if "charges" in updates and isinstance(updates["charges"], list):
                inv["charges"] = updates["charges"]
                changed_fields.append("charges")

            if "line_items" in updates and isinstance(updates["line_items"], list):
                inv["line_items"] = updates["line_items"]
                changed_fields.append("line_items")
                if "taxable_total" not in updates:
                    inv["taxable_total"] = round(sum(_to_float(i.get("taxable_value")) for i in inv["line_items"]), 2)
                if "cgst_total" not in updates:
                    inv["cgst_total"] = round(sum(_to_float(i.get("cgst")) for i in inv["line_items"]), 2)
                if "sgst_total" not in updates:
                    inv["sgst_total"] = round(sum(_to_float(i.get("sgst")) for i in inv["line_items"]), 2)
                if "igst_total" not in updates:
                    inv["igst_total"] = round(sum(_to_float(i.get("igst")) for i in inv["line_items"]), 2)
                if "cess_total" not in updates:
                    inv["cess_total"] = round(sum(_to_float(i.get("cess")) for i in inv["line_items"]), 2)
                if "grand_total" not in updates:
                    ch_sum = sum(_to_float(c.get("amount")) for c in (inv.get("charges") or []))
                    inv["grand_total"] = round(
                        _to_float(inv["taxable_total"])
                        + _to_float(inv["cgst_total"])
                        + _to_float(inv["sgst_total"])
                        + _to_float(inv["igst_total"])
                        + _to_float(inv.get("cess_total"))
                        + ch_sum
                        + _to_float(inv["round_off"]),
                        2,
                    )

            if "ledgers" in updates and isinstance(updates["ledgers"], list):
                inv["ledgers"] = updates["ledgers"]
                changed_fields.append("ledgers")
            elif "line_items" in updates and inv.get("invoice_mode") == "Accounting":
                if len(inv.get("ledgers") or []) == 1:
                    inv["ledgers"][0]["amount"] = _to_float(inv.get("taxable_total"))

            if _to_float(inv.get("igst_total")) > 0:
                inv["mapped_tax_mode"] = "IGST"
            elif _to_float(inv.get("cgst_total")) > 0 or _to_float(inv.get("sgst_total")) > 0:
                inv["mapped_tax_mode"] = "CGST_SGST"
            else:
                inv["mapped_tax_mode"] = "NONE"

            if updates.get("override_mismatch"):
                overrides["_mismatch_override"] = {"note": str(updates.get("review_note") or "Reviewed & accepted by user"), "by": actor or "User", "at": now_t}
            if changed_fields or updates.get("review_note"):
                audit_hist.append({
                    "ts": now_t,
                    "action": str(updates.get("review_action") or "edit"),
                    "by": actor or "User",
                    "fields": changed_fields,
                    "note": str(updates.get("review_note") or ""),
                })

            inv["user_overrides"] = overrides
            inv["audit_history"] = audit_hist[-50:]
            recalc = self._compute_recalculated_and_field_status(inv)
            inv["recalculated"] = recalc["recalculated"]
            inv["field_status"] = recalc["field_status"]

            errs = self._validate_invoice_dict(inv)
            inv["validation_errors"] = errs
            inv["updated_at"] = now_t

            con.execute(
                """
                UPDATE automation_invoices SET
                    invoice_no = ?, invoice_date = ?, reference_no = ?, po_number = ?,
                    party_name = ?, party_gstin = ?, supplier_gstin = ?, buyer_gstin = ?,
                    party_pan = ?, party_address = ?, party_state = ?, place_of_supply = ?,
                    reverse_charge = ?, mapped_party_ledger = ?, mapped_voucher_type = ?, mapped_tax_mode = ?,
                    invoice_mode = ?, taxable_total = ?, cgst_total = ?, sgst_total = ?,
                    igst_total = ?, cess_total = ?, discount_total = ?, charges_json = ?,
                    round_off = ?, grand_total = ?, amount_in_words = ?, narration = ?,
                    line_items_json = ?, ledgers_json = ?, validation_errors_json = ?,
                    original_extracted_json = ?, recalculated_json = ?, user_overrides_json = ?,
                    field_status_json = ?, audit_history_json = ?, suggested_parties_json = ?, matching_meta_json = ?,
                    review_status = ?, reviewed_by = ?, reviewed_at = ?,
                    extraction_source = ?, extraction_status = ?,
                    updated_at = ?
                WHERE invoice_id = ?
                """,
                (
                    inv["invoice_no"], inv["invoice_date"], inv["reference_no"], inv.get("po_number", ""),
                    inv["party_name"], inv["party_gstin"], inv.get("supplier_gstin", ""), inv.get("buyer_gstin", ""),
                    inv.get("party_pan", ""), inv.get("party_address", ""), inv.get("party_state", ""), inv["place_of_supply"],
                    1 if inv.get("reverse_charge") else 0, inv["mapped_party_ledger"], inv["mapped_voucher_type"], inv["mapped_tax_mode"],
                    inv["invoice_mode"], _to_float(inv["taxable_total"]), _to_float(inv["cgst_total"]), _to_float(inv["sgst_total"]),
                    _to_float(inv["igst_total"]), _to_float(inv.get("cess_total")), _to_float(inv.get("discount_total")), json.dumps(inv.get("charges") or []),
                    _to_float(inv["round_off"]), _to_float(inv["grand_total"]), inv.get("amount_in_words", ""), inv.get("narration", ""),
                    json.dumps(inv["line_items"]), json.dumps(inv["ledgers"]), json.dumps(errs),
                    json.dumps(inv.get("original_extracted") or {}), json.dumps(inv.get("recalculated") or {}), json.dumps(inv.get("user_overrides") or {}),
                    json.dumps(inv.get("field_status") or {}), json.dumps(inv.get("audit_history") or []), json.dumps(inv.get("suggested_parties") or []), json.dumps(inv.get("matching_meta") or {}),
                    inv.get("review_status", "pending"), inv.get("reviewed_by", ""), inv.get("reviewed_at", ""),
                    inv.get("extraction_source", "ocr_ai"), inv.get("extraction_status", "ok"),
                    inv["updated_at"], invoice_id,
                ),
            )
            con.commit()

        return {"ok": True, "invoice": inv}

    def review_invoice(
        self,
        invoice_id: str,
        action: str,
        actor: str = "User",
        note: str = "",
        override_mismatch: bool = False,
    ) -> Dict[str, Any]:
        """Transitions invoice review_status ('approve'|'skip'|'needs_review'|'save_draft') with safety checks."""
        act_norm = str(action or "").strip().lower()
        status_map = {"approve": "approved", "approved": "approved", "skip": "skipped", "skipped": "skipped", "needs_review": "needs_review", "save_draft": "pending"}
        if act_norm not in status_map:
            return {"ok": False, "error": f"Unsupported review action: {action}"}

        with self._connect() as con:
            row = con.execute("SELECT * FROM automation_invoices WHERE invoice_id = ?", (invoice_id,)).fetchone()
            if not row:
                return {"ok": False, "error": f"Invoice not found: {invoice_id}"}
            inv = self._row_to_invoice_dict(row)

        if status_map[act_norm] == "approved":
            errs = self._validate_invoice_dict(inv)
            recalc = inv.get("recalculated") or {}
            if recalc.get("has_mismatch") and not (override_mismatch or (inv.get("user_overrides") or {}).get("_mismatch_override")):
                return {
                    "ok": False,
                    "error": f"Financial mismatch detected (diff ₹{recalc.get('difference', 0):,.2f}). Correct values or explicitly confirm mismatch override.",
                }
            blocking = [e for e in errs if not (override_mismatch and ("Total mismatch" in e or "zero-sum" in e))]
            if blocking:
                return {"ok": False, "error": "; ".join(blocking)}

        return self.update_invoice(
            invoice_id,
            {
                "review_status": status_map[act_norm],
                "reviewed_by": actor,
                "reviewed_at": _now_iso(),
                "review_action": act_norm,
                "review_note": note,
                "override_mismatch": override_mismatch,
            },
            actor=actor,
        )

    # ------------------------------------------------------------------
    # Accounting & GST Validation
    # ------------------------------------------------------------------
    def _validate_invoice_dict(self, inv: Dict[str, Any]) -> List[str]:
        errs: List[str] = []
        if not str(inv.get("invoice_no") or "").strip():
            errs.append("Missing Invoice No.")
        raw_date = str(inv.get("invoice_date") or "").strip()
        if not raw_date:
            errs.append("Missing Invoice Date.")
        else:
            try:
                _format_tally_date(raw_date)
            except ValueError as de:
                errs.append(str(de))

        gstin = str(inv.get("party_gstin") or "").strip().upper()
        if gstin and not GSTIN_REGEX.match(gstin):
            errs.append(f"Invalid GSTIN format: {gstin}")

        taxable_p = _to_paise(inv.get("taxable_total"))
        cgst_p = _to_paise(inv.get("cgst_total"))
        sgst_p = _to_paise(inv.get("sgst_total"))
        igst_p = _to_paise(inv.get("igst_total"))
        cess_p = _to_paise(inv.get("cess_total"))
        charges_p = sum(_to_paise(c.get("amount")) for c in (inv.get("charges") or []))
        round_p = _to_paise(inv.get("round_off"))
        grand_p = _to_paise(inv.get("grand_total"))

        if (cgst_p > 0 or sgst_p > 0) and igst_p > 0:
            errs.append("Both CGST/SGST and IGST are non-zero; intra-state and inter-state taxes cannot mix.")
        if abs(cgst_p - sgst_p) > 5:
            errs.append("CGST and SGST totals do not match.")

        # POS vs State check (Purchase uses supplier GSTIN vs buyer/POS state; Sales uses company GSTIN vs buyer/POS state)
        direction = str(inv.get("direction") or "Purchase").strip().lower()
        pos_code = _extract_state_code(str(inv.get("place_of_supply") or ""))
        matching_meta = inv.get("matching_meta") or {}
        own_gst = str(matching_meta.get("company_gstin") or inv.get("supplier_gstin" if direction == "sales" else "buyer_gstin") or "").strip().upper()
        own_code = own_gst[:2] if len(own_gst) >= 2 and own_gst[:2].isdigit() else _extract_state_code(str(matching_meta.get("company_state") or ""))
        if gstin and len(gstin) >= 2 and pos_code:
            gstin_state = gstin[:2]
            if direction == "purchase" and gstin_state == pos_code and igst_p > 0 and cgst_p == 0:
                errs.append("Place of Supply matches Supplier GSTIN state, expected CGST/SGST instead of IGST.")
            elif direction == "purchase" and own_code and gstin_state != own_code and pos_code == own_code and (cgst_p > 0 or sgst_p > 0) and igst_p == 0:
                errs.append("Inter-state supplier GSTIN with local Place of Supply expects IGST rather than CGST/SGST.")
            elif direction == "sales" and own_code:
                if own_code == pos_code and igst_p > 0 and cgst_p == 0:
                    errs.append("Sales Place of Supply matches Seller state, expected CGST/SGST instead of IGST.")
                elif own_code != pos_code and (cgst_p > 0 or sgst_p > 0) and igst_p == 0:
                    errs.append("Inter-state Sales Place of Supply expects IGST rather than CGST/SGST.")

        # Arithmetic check: taxable + taxes + cess + charges + round_off == grand_total
        calc_total_p = taxable_p + cgst_p + sgst_p + igst_p + cess_p + charges_p + round_p
        if abs(calc_total_p - grand_p) > 5:
            errs.append(
                f"Total mismatch: taxable + taxes + charges + round_off ({_paise_to_str(calc_total_p)}) "
                f"!= grand_total ({_paise_to_str(grand_p)})."
            )

        if grand_p <= 0:
            errs.append("Grand total must be greater than zero.")
        else:
            if inv.get("invoice_mode") == "Accounting":
                acct_ledgers = inv.get("ledgers") or []
                ledgers_sum_p = sum(_to_paise(l.get("amount")) for l in acct_ledgers)
                if ledgers_sum_p == 0 and not acct_ledgers:
                    ledgers_sum_p = taxable_p
                voucher_diff = (ledgers_sum_p + cgst_p + sgst_p + igst_p + cess_p + charges_p + round_p) - grand_p
            else:
                items = inv.get("line_items") or []
                items_sum_p = sum(_to_paise(i.get("taxable_value")) for i in items) if items else taxable_p
                voucher_diff = (items_sum_p + cgst_p + sgst_p + igst_p + cess_p + charges_p + round_p) - grand_p
            if abs(voucher_diff) > 5:
                errs.append(f"Voucher is not zero-sum in paise (difference: {voucher_diff} paise).")

        if not str(inv.get("mapped_party_ledger") or "").strip():
            errs.append("Mapped Party Ledger is required (map a valid Tally ledger before posting).")

        if inv.get("invoice_mode") == "Accounting":
            ledgers = inv.get("ledgers") or []
            if not ledgers and taxable_p > 0:
                errs.append("Accounting mode requires at least one mapped Purchase/Sales ledger.")
            elif any(not str(l.get("ledger_name") or "").strip() for l in ledgers):
                errs.append("All Accounting mode ledger rows must have a mapped ledger name.")
        else:
            items = inv.get("line_items") or []
            if not items:
                errs.append("Item Invoice mode requires at least one line item.")
            else:
                for idx, it in enumerate(items, start=1):
                    if not str(it.get("mapped_ledger") or "").strip():
                        errs.append(f"Line item {idx} is missing mapped Purchase/Sales ledger.")

        return errs

    def validate_batch(self, batch_id: str) -> Dict[str, Any]:
        with self._connect() as con:
            batch_row = con.execute(
                "SELECT * FROM automation_invoice_batches WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
            if not batch_row:
                return {"ok": False, "error": f"Batch not found: {batch_id}"}
            rows = con.execute(
                "SELECT * FROM automation_invoices WHERE batch_id = ? ORDER BY created_at ASC",
                (batch_id,),
            ).fetchall()

            valid_count = 0
            invalid_count = 0
            details: List[Dict[str, Any]] = []
            now = _now_iso()

            for r in rows:
                inv = self._row_to_invoice_dict(r)
                errs = self._validate_invoice_dict(inv)
                if errs:
                    invalid_count += 1
                else:
                    valid_count += 1
                con.execute(
                    "UPDATE automation_invoices SET validation_errors_json = ?, updated_at = ? WHERE invoice_id = ?",
                    (json.dumps(errs), now, inv["invoice_id"]),
                )
                details.append(
                    {
                        "invoice_id": inv["invoice_id"],
                        "invoice_no": inv["invoice_no"],
                        "valid": len(errs) == 0,
                        "errors": errs,
                    }
                )

            batch_status = "validated" if invalid_count == 0 else "validation_errors"
            con.execute(
                "UPDATE automation_invoice_batches SET status = ?, updated_at = ? WHERE batch_id = ?",
                (batch_status, now, batch_id),
            )
            con.commit()

        return {
            "ok": True,
            "batch_id": batch_id,
            "valid_count": valid_count,
            "invalid_count": invalid_count,
            "all_valid": invalid_count == 0,
            "details": details,
        }

    @staticmethod
    def _match_charge_ledger(label: str, direction: str, ledgers: List[Dict[str, Any]]) -> str:
        lbl = _norm_text(label)
        kw = "freight" if "freight" in lbl else ("packing" if "packing" in lbl else "round")
        for l in ledgers:
            name = str(l.get("Name") or "").strip()
            nl = name.lower()
            if kw in nl or (lbl and lbl in nl):
                return name
        if "freight" in lbl:
            return "Freight Inward" if direction == "Purchase" else "Freight Outward"
        if "packing" in lbl:
            return "Packing Charges"
        return label.strip() or "Other Charges"

    @staticmethod
    def _match_cess_ledger(direction: str, ledgers: List[Dict[str, Any]]) -> str:
        dir_kw = "input" if direction == "Purchase" else "output"
        for pass_dir in (True, False):
            for l in ledgers:
                name = str(l.get("Name") or "").strip()
                nl = name.lower()
                if "cess" in nl and (not pass_dir or dir_kw in nl):
                    return name
        return f"{'Input' if direction == 'Purchase' else 'Output'} Cess"

    # ------------------------------------------------------------------
    # TallyPrime XML Construction & Posting
    # ------------------------------------------------------------------
    def _build_voucher_xml(
        self,
        inv: Dict[str, Any],
        company_name: str,
        masters: Dict[str, Any],
    ) -> str:
        direction = inv["direction"]  # Purchase | Sales
        is_purchase = direction == "Purchase"
        vch_type = inv.get("mapped_voucher_type") or direction
        mode = inv.get("invoice_mode") or "Item"
        vch_mode_tag = "Item Invoice" if mode == "Item" else "Accounting Invoice"

        tally_date = _format_tally_date(inv.get("invoice_date") or "")
        inv_no = html.escape(str(inv.get("invoice_no") or ""))
        ref_no = html.escape(str(inv.get("reference_no") or inv.get("invoice_no") or ""))
        party_ledger = html.escape(str(inv.get("mapped_party_ledger") or inv.get("party_name") or ""))
        party_gstin = html.escape(str(inv.get("party_gstin") or "").strip().upper())
        pos_clean = re.sub(r"^\d{2}\s*-\s*", "", str(inv.get("place_of_supply") or inv.get("party_state") or "")).strip()
        pos_xml = f"<PLACEOFSUPPLY>{html.escape(pos_clean)}</PLACEOFSUPPLY>" if pos_clean else ""
        party_gst_xml = f"<PARTYGSTIN>{party_gstin}</PARTYGSTIN>" if party_gstin else ""
        narration = str(inv.get("narration") or "").strip()
        if not narration and inv.get("po_number"):
            narration = f"PO Ref: {inv['po_number']}"
        narration_xml = f"<NARRATION>{html.escape(narration)}</NARRATION>" if narration else ""

        ledgers_master = masters.get("ledgers") or []
        godowns = masters.get("godowns") or []
        stock_items_master = {
            str(s.get("Name") or "").strip().lower(): s
            for s in (masters.get("stock_items") or [])
            if str(s.get("Name") or "").strip()
        }
        default_godown = html.escape(str(godowns[0].get("Name") or "Main Location")) if godowns else "Main Location"

        # Sign convention:
        # Debit  => ISDEEMEDPOSITIVE = Yes, AMOUNT = negative (-X.XX)
        # Credit => ISDEEMEDPOSITIVE = No,  AMOUNT = positive (+X.XX)
        # For Purchase: Party is Credit (+), Inventory/Expense/InputGST are Debit (-)
        # For Sales:    Party is Debit (-),  Inventory/Income/OutputGST are Credit (+)
        def _entry_sign(is_debit: bool, paise: int) -> Tuple[str, int]:
            abs_p = abs(paise)
            if is_debit:
                return "Yes", -abs_p
            return "No", abs_p

        grand_p = _to_paise(inv.get("grand_total"))
        cgst_p = _to_paise(inv.get("cgst_total"))
        sgst_p = _to_paise(inv.get("sgst_total"))
        igst_p = _to_paise(inv.get("igst_total"))
        cess_p = _to_paise(inv.get("cess_total"))
        charges = list(inv.get("charges") or [])
        round_p = _to_paise(inv.get("round_off"))

        ledger_entries_xml: List[str] = []
        inventory_entries_xml: List[str] = []
        running_sum_p = 0

        # 1. Party Ledger Entry + Bill Allocation
        party_deemed, party_amt_p = _entry_sign(is_debit=not is_purchase, paise=grand_p)
        running_sum_p += party_amt_p
        bill_name = ref_no or inv_no or "Bill"
        ledger_entries_xml.append(
            f"""          <LEDGERENTRIES.LIST>
            <LEDGERNAME>{party_ledger}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>{party_deemed}</ISDEEMEDPOSITIVE>
            <ISPARTYLEDGER>Yes</ISPARTYLEDGER>
            <AMOUNT>{_paise_to_str(party_amt_p)}</AMOUNT>
            <BILLALLOCATIONS.LIST>
              <NAME>{bill_name}</NAME>
              <BILLTYPE>New Ref</BILLTYPE>
              <AMOUNT>{_paise_to_str(party_amt_p)}</AMOUNT>
            </BILLALLOCATIONS.LIST>
          </LEDGERENTRIES.LIST>"""
        )

        # 2. Item vs Accounting Entries
        if mode == "Item":
            items = inv.get("line_items") or []
            for it in items:
                raw_item_name = str(it.get("mapped_stock_item") or it.get("description") or "Item").strip()
                item_name = html.escape(raw_item_name)
                ps_ledger = html.escape(
                    str(it.get("mapped_ledger") or self._match_purchase_sales_ledger(direction, ledgers_master))
                )
                qty = _to_float(it.get("qty"), 1.0)
                if qty <= 0:
                    qty = 1.0
                master_item = stock_items_master.get(raw_item_name.lower())
                master_unit = str(master_item.get("BaseUnits") or "").strip() if master_item else ""
                unit_raw = master_unit or str(it.get("unit") or "Nos").strip() or "Nos"
                unit = html.escape(unit_raw)
                rate = _to_float(it.get("rate"), 0.0)
                taxable_p = _to_paise(it.get("taxable_value"))

                item_deemed, item_amt_p = _entry_sign(is_debit=is_purchase, paise=taxable_p)
                running_sum_p += item_amt_p
                qty_str = f"{qty:g} {unit}"

                inventory_entries_xml.append(
                    f"""          <ALLINVENTORYENTRIES.LIST>
            <STOCKITEMNAME>{item_name}</STOCKITEMNAME>
            <ISDEEMEDPOSITIVE>{item_deemed}</ISDEEMEDPOSITIVE>
            <RATE>{rate:.2f}/{unit}</RATE>
            <AMOUNT>{_paise_to_str(item_amt_p)}</AMOUNT>
            <ACTUALQTY>{qty_str}</ACTUALQTY>
            <BILLEDQTY>{qty_str}</BILLEDQTY>
            <BATCHALLOCATIONS.LIST>
              <GODOWNNAME>{default_godown}</GODOWNNAME>
              <BATCHNAME>Primary Batch</BATCHNAME>
              <AMOUNT>{_paise_to_str(item_amt_p)}</AMOUNT>
              <ACTUALQTY>{qty_str}</ACTUALQTY>
              <BILLEDQTY>{qty_str}</BILLEDQTY>
            </BATCHALLOCATIONS.LIST>
            <ACCOUNTINGALLOCATIONS.LIST>
              <LEDGERNAME>{ps_ledger}</LEDGERNAME>
              <ISDEEMEDPOSITIVE>{item_deemed}</ISDEEMEDPOSITIVE>
              <AMOUNT>{_paise_to_str(item_amt_p)}</AMOUNT>
            </ACCOUNTINGALLOCATIONS.LIST>
          </ALLINVENTORYENTRIES.LIST>"""
                )
        else:
            acct_rows = inv.get("ledgers") or [
                {
                    "ledger_name": self._match_purchase_sales_ledger(direction, ledgers_master),
                    "amount": _to_float(inv.get("taxable_total")),
                }
            ]
            for ar in acct_rows:
                lname = html.escape(str(ar.get("ledger_name") or ""))
                amt_p = _to_paise(ar.get("amount"))
                deemed, signed_p = _entry_sign(is_debit=is_purchase, paise=amt_p)
                running_sum_p += signed_p
                ledger_entries_xml.append(
                    f"""          <LEDGERENTRIES.LIST>
            <LEDGERNAME>{lname}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>{deemed}</ISDEEMEDPOSITIVE>
            <AMOUNT>{_paise_to_str(signed_p)}</AMOUNT>
          </LEDGERENTRIES.LIST>"""
                )

        # 2b. Additional Charges (Freight / Packing / Other Charges)
        for ch in charges:
            ch_p = _to_paise(ch.get("amount"))
            if ch_p == 0:
                continue
            ch_ledger = html.escape(str(ch.get("ledger_name") or self._match_charge_ledger(ch.get("label") or "", direction, ledgers_master)))
            if ch_p > 0:
                c_deemed, c_signed_p = _entry_sign(is_debit=is_purchase, paise=ch_p)
            else:
                # Negative charge (e.g., cash/trade discount after subtotal) flips debit/credit sign
                c_deemed, c_signed_p = _entry_sign(is_debit=not is_purchase, paise=abs(ch_p))
            running_sum_p += c_signed_p
            ledger_entries_xml.append(
                f"""          <LEDGERENTRIES.LIST>
            <LEDGERNAME>{ch_ledger}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>{c_deemed}</ISDEEMEDPOSITIVE>
            <AMOUNT>{_paise_to_str(c_signed_p)}</AMOUNT>
          </LEDGERENTRIES.LIST>"""
            )

        # 3. Tax Ledgers (CGST, SGST, IGST) — multi-rate slab aware while remaining exact paise sum
        taxable_p = _to_paise(inv.get("taxable_total"))
        slabs = (0.125, 0.25, 1.5, 2.5, 3.0, 5.0, 6.0, 9.0, 12.0, 14.0, 18.0, 28.0)

        def _snap_rate(raw_pct: float) -> float:
            if raw_pct <= 0:
                return 0.0
            nearest = min(slabs, key=lambda s: abs(s - raw_pct))
            return nearest if abs(nearest - raw_pct) <= 0.35 else round(raw_pct, 2)

        line_items_list = inv.get("line_items") or []
        for tax_type, tax_p in (("CGST", cgst_p), ("SGST", sgst_p), ("IGST", igst_p)):
            if tax_p <= 0:
                continue
            field_k = tax_type.lower()
            # Check if line items split cleanly into distinct GST rates matching total
            buckets: Dict[str, int] = {}
            line_tax_sum = sum(_to_paise(it.get(field_k)) for it in line_items_list)
            if line_items_list and line_tax_sum > 0 and abs(line_tax_sum - tax_p) <= 5:
                for it in line_items_list:
                    it_tax_p = _to_paise(it.get(field_k))
                    if it_tax_p <= 0:
                        continue
                    g_rate = _to_float(it.get("gst_rate"), 0.0)
                    eff_rate = (g_rate / 2.0) if (g_rate > 0 and tax_type in ("CGST", "SGST")) else g_rate
                    if eff_rate <= 0 and _to_paise(it.get("taxable_value")) > 0:
                        eff_rate = _snap_rate((it_tax_p * 100.0) / _to_paise(it.get("taxable_value")))
                    t_name = self._match_gst_ledger(tax_type, direction, eff_rate, ledgers_master)
                    buckets[t_name] = buckets.get(t_name, 0) + it_tax_p
                # Absorb tiny line-sum delta into largest bucket so total == tax_p exactly
                delta_b = tax_p - sum(buckets.values())
                if delta_b != 0 and buckets:
                    max_k = max(buckets.keys(), key=lambda k: buckets[k])
                    buckets[max_k] += delta_b
            else:
                item_rates = [_to_float(i.get("gst_rate"), 0.0) for i in line_items_list if _to_float(i.get("gst_rate"), 0.0) > 0]
                if len(set(item_rates)) == 1 and item_rates[0] > 0:
                    eff_rate = item_rates[0] / 2.0 if tax_type in ("CGST", "SGST") else item_rates[0]
                elif taxable_p > 0:
                    eff_rate = _snap_rate((tax_p * 100.0) / taxable_p)
                else:
                    eff_rate = 0.0
                t_name = self._match_gst_ledger(tax_type, direction, eff_rate, ledgers_master)
                buckets[t_name] = tax_p

            for t_name, b_paise in buckets.items():
                if b_paise <= 0:
                    continue
                tax_ledger = html.escape(t_name)
                t_deemed, t_amt_p = _entry_sign(is_debit=is_purchase, paise=b_paise)
                running_sum_p += t_amt_p
                ledger_entries_xml.append(
                    f"""          <LEDGERENTRIES.LIST>
            <LEDGERNAME>{tax_ledger}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>{t_deemed}</ISDEEMEDPOSITIVE>
            <AMOUNT>{_paise_to_str(t_amt_p)}</AMOUNT>
          </LEDGERENTRIES.LIST>"""
                )

        if cess_p > 0:
            cess_ledger = html.escape(self._match_cess_ledger(direction, ledgers_master))
            cs_deemed, cs_amt_p = _entry_sign(is_debit=is_purchase, paise=cess_p)
            running_sum_p += cs_amt_p
            ledger_entries_xml.append(
                f"""          <LEDGERENTRIES.LIST>
            <LEDGERNAME>{cess_ledger}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>{cs_deemed}</ISDEEMEDPOSITIVE>
            <AMOUNT>{_paise_to_str(cs_amt_p)}</AMOUNT>
          </LEDGERENTRIES.LIST>"""
            )

        # 4. Round Off (plus any 1-2 paise zero-sum balancing residual)
        effective_round_p = round_p
        residual_p = running_sum_p + (
            (-effective_round_p if is_purchase else effective_round_p)
        )
        if residual_p != 0 and abs(residual_p) <= 5:
            if is_purchase:
                effective_round_p += residual_p
            else:
                effective_round_p -= residual_p

        if effective_round_p != 0:
            ro_ledger = html.escape(self._match_round_off_ledger(ledgers_master))
            if is_purchase:
                ro_amt_p = -effective_round_p
            else:
                ro_amt_p = effective_round_p
            ro_deemed = "Yes" if ro_amt_p < 0 else "No"
            running_sum_p += ro_amt_p
            ledger_entries_xml.append(
                f"""          <LEDGERENTRIES.LIST>
            <LEDGERNAME>{ro_ledger}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>{ro_deemed}</ISDEEMEDPOSITIVE>
            <AMOUNT>{_paise_to_str(ro_amt_p)}</AMOUNT>
          </LEDGERENTRIES.LIST>"""
            )

        if running_sum_p != 0:
            raise ValueError(f"Voucher {inv.get('invoice_no')} failed zero-sum paise invariant (net={running_sum_p}).")

        comp_xml = f"\n            <SVCURRENTCOMPANY>{html.escape(company_name)}</SVCURRENTCOMPANY>" if company_name else ""
        return f"""<ENVELOPE>
  <HEADER>
    <TALLYREQUEST>Import Data</TALLYREQUEST>
  </HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC>
        <REPORTNAME>Vouchers</REPORTNAME>
        <STATICVARIABLES>{comp_xml}
        </STATICVARIABLES>
      </REQUESTDESC>
      <REQUESTDATA>
        <TALLYMESSAGE xmlns:UDF="TallyUDF">
          <VOUCHER VCHTYPE="{html.escape(vch_type)}" ACTION="Create" OBJVIEW="Invoice Voucher View">
            <DATE>{tally_date}</DATE>
            <EFFECTIVEDATE>{tally_date}</EFFECTIVEDATE>
            <VOUCHERTYPENAME>{html.escape(vch_type)}</VOUCHERTYPENAME>
            <VOUCHERNUMBER>{inv_no}</VOUCHERNUMBER>
            <REFERENCE>{ref_no}</REFERENCE>
            <PARTYLEDGERNAME>{party_ledger}</PARTYLEDGERNAME>
            {party_gst_xml}
            {pos_xml}
            {narration_xml}
            <ISINVOICE>Yes</ISINVOICE>
            <VCHENTRYMODE>{vch_mode_tag}</VCHENTRYMODE>
            <PERSISTEDVIEW>Invoice Voucher View</PERSISTEDVIEW>
{chr(10).join(ledger_entries_xml)}
{chr(10).join(inventory_entries_xml)}
          </VOUCHER>
        </TALLYMESSAGE>
      </REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>"""

    def post_batch_to_tally(
        self,
        batch_id: str,
        retry_failed: bool = False,
        allow_uncertain_retry: bool = False,
        invoice_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        company_key = ""
        with self._connect() as con:
            brow = con.execute("SELECT company_name FROM automation_invoice_batches WHERE batch_id = ?", (batch_id,)).fetchone()
            company_key = str(brow["company_name"] or "").strip().lower() if brow else ""

        with self._batch_lock:
            if batch_id in self._in_flight_batches:
                return {"ok": False, "error": f"Posting is already in progress for batch '{batch_id}'."}
            if company_key and company_key in self._in_flight_companies:
                return {"ok": False, "error": f"Another batch is currently posting to Tally for company '{brow['company_name']}'."}
            self._in_flight_batches.add(batch_id)
            if company_key:
                self._in_flight_companies.add(company_key)

        try:
            return self._execute_post_batch_to_tally(
                batch_id,
                retry_failed=retry_failed,
                allow_uncertain_retry=allow_uncertain_retry,
                invoice_ids=invoice_ids,
            )
        finally:
            with self._batch_lock:
                self._in_flight_batches.discard(batch_id)
                if company_key:
                    self._in_flight_companies.discard(company_key)

    def _execute_post_batch_to_tally(
        self,
        batch_id: str,
        retry_failed: bool = False,
        allow_uncertain_retry: bool = False,
        invoice_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        with self._connect() as con:
            batch_row = con.execute(
                "SELECT * FROM automation_invoice_batches WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
            if not batch_row:
                return {"ok": False, "error": f"Batch not found: {batch_id}"}

            statuses_list = ["pending"]
            if retry_failed:
                statuses_list.append("failed")
            if allow_uncertain_retry:
                statuses_list.append("uncertain")
            placeholders = ",".join("?" for _ in statuses_list)
            rows = con.execute(
                f"SELECT * FROM automation_invoices WHERE batch_id = ? AND posting_status IN ({placeholders}) ORDER BY created_at ASC",
                (batch_id, *statuses_list),
            ).fetchall()

            if invoice_ids:
                allowed = set(invoice_ids)
                rows = [r for r in rows if r["invoice_id"] in allowed]

            rows = [r for r in rows if str(r["review_status"] if "review_status" in r.keys() else "pending").lower() != "skipped"]

            # Check already posted (invoice_no, party_gstin or mapped_party_ledger) in this company to prevent duplicate posting
            company_name = batch_row["company_name"]
            posted_keys = {
                (
                    str(pr["invoice_no"] or "").strip().lower(),
                    str(pr["party_gstin"] or "").strip().upper() or str(pr["mapped_party_ledger"] or pr["party_name"] or "").strip().lower(),
                )
                for pr in con.execute(
                    """
                    SELECT i.invoice_no, i.party_gstin, i.mapped_party_ledger, i.party_name
                    FROM automation_invoices i
                    JOIN automation_invoice_batches b ON i.batch_id = b.batch_id
                    WHERE b.company_name = ? AND i.posting_status IN ('posted', 'uncertain') AND i.invoice_no IS NOT NULL AND i.invoice_no != ''
                    """,
                    (company_name,),
                ).fetchall()
            }

        if not rows:
            return {"ok": False, "error": "No pending or eligible invoices to post in this batch."}

        if self.tally_client and hasattr(self.tally_client, "check_tally_port_reachable"):
            if not self.tally_client.check_tally_port_reachable(timeout=0.6):
                return {"ok": False, "error": "TallyPrime XML server is offline on port 9000. Please start Tally and retry."}

        masters = self._safe_get_masters(company_name)

        # Also check live Tally vouchers to guard against duplicate posting across sessions
        live_voucher_keys: set[Tuple[str, str]] = set()
        if self.tally_client and hasattr(self.tally_client, "query_existing_vouchers"):
            try:
                vq = self.tally_client.query_existing_vouchers(company_name)
                if isinstance(vq, dict) and vq.get("ok"):
                    for lv in vq.get("vouchers") or []:
                        lv_no = str(lv.get("VoucherNumber") or lv.get("Reference") or "").strip().lower()
                        lv_ref = str(lv.get("Reference") or "").strip().lower()
                        lv_party = str(lv.get("PartyLedgerName") or "").strip().lower()
                        if lv_no:
                            live_voucher_keys.add((lv_no, lv_party))
                        if lv_ref:
                            live_voucher_keys.add((lv_ref, lv_party))
            except Exception as exc:
                logger.debug(f"Live duplicate check skipped: {exc}")

        posted_count = 0
        failed_count = 0
        uncertain_count = 0
        results: List[Dict[str, Any]] = []

        for r in rows:
            inv = self._row_to_invoice_dict(r)
            inv_id = inv["invoice_id"]
            party_key = str(inv.get("party_gstin") or "").strip().upper() or str(inv.get("mapped_party_ledger") or inv.get("party_name") or "").strip().lower()
            inv_no_key = str(inv.get("invoice_no") or "").strip().lower()
            dup_key = (inv_no_key, party_key)
            mapped_party_key = str(inv.get("mapped_party_ledger") or inv.get("party_name") or "").strip().lower()
            if inv_no_key and (dup_key in posted_keys or (inv_no_key, mapped_party_key) in live_voucher_keys):
                err_msg = f"Duplicate invoice: '{inv.get('invoice_no')}' for '{dup_key[1] or 'party'}' already exists/was posted in Tally for '{company_name}'."
                self._update_posting_status(inv_id, "failed", err_msg)
                failed_count += 1
                results.append({"invoice_id": inv_id, "invoice_no": inv["invoice_no"], "ok": False, "status": "failed", "error": err_msg})
                continue

            errs = self._validate_invoice_dict(inv)
            recalc = inv.get("recalculated") or {}
            mismatch_overridden = bool((inv.get("user_overrides") or {}).get("_mismatch_override"))
            if mismatch_overridden:
                errs = [e for e in errs if "Total mismatch" not in e and "zero-sum" not in e]
            elif recalc.get("has_mismatch"):
                msg = f"Arithmetic mismatch (diff ₹{recalc.get('difference', 0):,.2f}) — review or override before posting."
                if msg not in errs:
                    errs.append(msg)

            if errs:
                err_msg = "; ".join(errs)
                self._update_posting_status(inv_id, "failed", err_msg)
                failed_count += 1
                results.append({"invoice_id": inv_id, "invoice_no": inv["invoice_no"], "ok": False, "status": "failed", "error": err_msg})
                continue

            try:
                xml_envelope = self._build_voucher_xml(inv, company_name, masters)
                post_res = self.tally_client.post_tally_import_xml(xml_envelope, timeout=30)
                if isinstance(post_res, dict) and post_res.get("ok"):
                    self._update_posting_status(inv_id, "posted", "")
                    if dup_key[0]:
                        posted_keys.add(dup_key)
                    posted_count += 1
                    results.append({"invoice_id": inv_id, "invoice_no": inv["invoice_no"], "ok": True, "status": "posted"})
                elif isinstance(post_res, dict) and post_res.get("timed_out"):
                    err_msg = str(post_res.get("error") or "Timed out waiting for Tally response; status uncertain — verify Day Book before retrying.")
                    self._update_posting_status(inv_id, "uncertain", err_msg)
                    if dup_key[0]:
                        posted_keys.add(dup_key)
                    uncertain_count += 1
                    results.append({"invoice_id": inv_id, "invoice_no": inv["invoice_no"], "ok": False, "status": "uncertain", "error": err_msg})
                else:
                    err_msg = str(post_res.get("error") if isinstance(post_res, dict) else post_res) or "Unknown Tally import error"
                    self._update_posting_status(inv_id, "failed", err_msg)
                    failed_count += 1
                    results.append({"invoice_id": inv_id, "invoice_no": inv["invoice_no"], "ok": False, "status": "failed", "error": err_msg})
            except Exception as exc:
                err_msg = str(exc)
                self._update_posting_status(inv_id, "failed", err_msg)
                failed_count += 1
                results.append({"invoice_id": inv_id, "invoice_no": inv["invoice_no"], "ok": False, "status": "failed", "error": err_msg})

        if failed_count == 0 and uncertain_count == 0 and posted_count > 0:
            batch_status = "posted"
        elif posted_count > 0 or uncertain_count > 0:
            batch_status = "partial_success"
        elif failed_count > 0:
            batch_status = "failed"
        else:
            batch_status = batch_row["status"]

        with self._connect() as con:
            con.execute(
                "UPDATE automation_invoice_batches SET status = ?, updated_at = ? WHERE batch_id = ?",
                (batch_status, _now_iso(), batch_id),
            )
            con.commit()

        return {
            "ok": failed_count == 0 and uncertain_count == 0,
            "batch_id": batch_id,
            "posted_count": posted_count,
            "failed_count": failed_count,
            "uncertain_count": uncertain_count,
            "results": results,
        }

    def create_ledger_in_tally(self, company_name: str, ledger_data: Dict[str, Any]) -> Dict[str, Any]:
        """Creates a Supplier/Customer/Expense/Tax ledger in TallyPrime cleanly and invalidates masters cache."""
        if not self.tally_client:
            return {"ok": False, "error": "Tally is not connected."}
        if hasattr(self.tally_client, "check_tally_port_reachable") and not self.tally_client.check_tally_port_reachable():
            return {"ok": False, "error": "Tally is not reachable on port 9000. Please open TallyPrime first."}

        name = str(ledger_data.get("name") or "").strip()
        if not name:
            return {"ok": False, "error": "Ledger name is required."}

        parent_group = str(ledger_data.get("parent_group") or "Sundry Creditors").strip()
        gstin = str(ledger_data.get("gstin") or "").strip().upper()
        if gstin and not GSTIN_REGEX.match(gstin):
            return {"ok": False, "error": f"Invalid GSTIN format: {gstin}"}

        masters = self._safe_get_masters(company_name)
        existing_ledgers = masters.get("ledgers") or []
        for el in existing_ledgers:
            el_name = str(el.get("Name") or "").strip()
            el_gst = str(el.get("PartyGSTIN") or el.get("GSTRegGSTIN") or "").strip().upper()
            if el_name.lower() == name.lower():
                return {"ok": True, "already_exists": True, "ledger_name": el_name, "message": f"Ledger '{el_name}' already exists in Tally."}
            if gstin and el_gst and gstin == el_gst and not ledger_data.get("allow_duplicate_gstin"):
                return {
                    "ok": False,
                    "duplicate_gstin_ledger": el_name,
                    "error": f"GSTIN '{gstin}' is already registered under Tally ledger '{el_name}'.",
                }

        if hasattr(self.tally_client, "create_or_update_ledger_in_tally"):
            res = self.tally_client.create_or_update_ledger_in_tally(company_name, ledger_data, action="Create")
        else:
            esc_name = html.escape(name)
            esc_parent = html.escape(parent_group)
            comp_xml = f"<SVCURRENTCOMPANY>{html.escape(company_name)}</SVCURRENTCOMPANY>" if company_name else ""
            gst_xml = f"<PARTYGSTIN>{html.escape(gstin)}</PARTYGSTIN>" if gstin else ""
            state_xml = f"<LEDSTATENAME>{html.escape(str(ledger_data.get('state') or ''))}</LEDSTATENAME>" if ledger_data.get("state") else ""
            xml = f"""<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>All Masters</REPORTNAME><STATICVARIABLES>{comp_xml}</STATICVARIABLES></REQUESTDESC><REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF"><LEDGER NAME="{esc_name}" ACTION="Create"><NAME.LIST><NAME>{esc_name}</NAME></NAME.LIST><PARENT>{esc_parent}</PARENT>{state_xml}{gst_xml}</LEDGER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"""
            res = self.tally_client.post_tally_import_xml(xml, timeout=20)

        if isinstance(res, dict) and res.get("ok"):
            if hasattr(self.tally_client, "_masters_cache") and isinstance(self.tally_client._masters_cache, dict):
                self.tally_client._masters_cache.clear()
            if hasattr(self.tally_client, "get_invoice_masters"):
                try:
                    self.tally_client.get_invoice_masters(company_name, force_refresh=True)
                except Exception:
                    pass
            return {"ok": True, "ledger_name": name, "created": True}

        err_msg = str(res.get("error") if isinstance(res, dict) else res) or "Failed to create ledger in Tally."
        return {"ok": False, "error": err_msg}

    def create_stock_items_in_tally(
        self,
        company_name: str,
        items: List[Dict[str, Any]],
        allow_similar: bool = True,
    ) -> Dict[str, Any]:
        """Creates missing Stock Items (and missing Units, Category, HSN & GST details) in TallyPrime."""
        if not self.tally_client:
            return {"ok": False, "error": "Tally is not connected."}
        if hasattr(self.tally_client, "check_tally_port_reachable") and not self.tally_client.check_tally_port_reachable():
            return {
                "ok": False,
                "error": "Tally is not reachable on port 9000. Please open TallyPrime first.",
                "created": [],
                "skipped": [],
                "failed": [],
            }

        masters = self._safe_get_masters(company_name)
        stock_list = masters.get("stock_items") or []
        existing_stocks = {
            str(s.get("Name") or "").strip().lower()
            for s in stock_list
            if str(s.get("Name") or "").strip()
        }
        existing_units = {
            str(u.get("Name") or u.get("Symbol") or "").strip().lower()
            for u in (masters.get("units") or [])
            if str(u.get("Name") or u.get("Symbol") or "").strip()
        }
        existing_groups = {
            str(g.get("Name") or "").strip().lower()
            for g in (masters.get("stock_groups") or [])
            if str(g.get("Name") or "").strip()
        }

        created: List[str] = []
        skipped: List[Dict[str, Any]] = []
        failed: List[Dict[str, str]] = []
        similar_warnings: List[Dict[str, Any]] = []
        comp_xml = f"<SVCURRENTCOMPANY>{html.escape(company_name)}</SVCURRENTCOMPANY>" if company_name else ""

        for item in items or []:
            name = str(item.get("name") or "").strip()
            if not name:
                failed.append({"name": "", "error": "Stock item name is required."})
                continue
            if name.lower() in existing_stocks:
                skipped.append({"name": name, "already_exists": True})
                continue

            # Check near-duplicate existing items in Tally
            hsn = re.sub(r"\s+", "", str(item.get("hsn_sac") or item.get("hsn") or "").strip())
            unit = str(item.get("unit") or "Nos").strip() or "Nos"
            if unit.lower() in ("not applicable", "na", "none"):
                unit = "Nos"

            sim = self._match_stock_item_rich(name, hsn, unit, stock_list)
            if sim.get("candidates"):
                top_c = sim["candidates"][0]
                if top_c["confidence"] >= 0.80:
                    similar_warnings.append({"requested": name, "similar": sim["candidates"][:3]})
                    if not allow_similar:
                        failed.append({
                            "name": name,
                            "error": f"Similar stock item '{top_c['name']}' already exists ({int(top_c['confidence']*100)}%). Confirm to create anyway.",
                        })
                        continue

            desc = str(item.get("description") or "").strip()
            parent_group = str(item.get("parent_group") or item.get("under") or "").strip()
            category = str(item.get("category") or "").strip()
            if category.lower() in ("not applicable", "none"):
                category = ""
            gst_applicable = str(item.get("gst_applicable") or "Applicable").strip() or "Applicable"
            set_alter_gst = str(item.get("set_alter_gst") or "").strip().lower() in ("yes", "true", "1")
            type_of_supply = str(item.get("type_of_supply") or "Goods").strip() or "Goods"
            taxability = str(item.get("taxability") or "Taxable").strip() or "Taxable"
            app_date_raw = str(item.get("applicable_date") or "").strip()
            gst_rate = _to_float(item.get("gst_rate") if item.get("gst_rate") is not None else item.get("value"), 0.0)

            try:
                app_date_tally = _format_tally_date(app_date_raw) if app_date_raw else dt.datetime.now().strftime("%Y%m01")
            except ValueError:
                app_date_tally = dt.datetime.now().strftime("%Y%m01")

            esc_unit = html.escape(unit)
            esc_name = html.escape(name)
            parent_xml = (
                f"<PARENT>{html.escape(parent_group)}</PARENT>"
                if parent_group and parent_group.lower() != "primary"
                else "<PARENT/>"
            )
            group_xml = ""
            if parent_group and parent_group.lower() != "primary" and parent_group.lower() not in existing_groups:
                esc_pg = html.escape(parent_group)
                group_xml = f'<STOCKGROUP NAME="{esc_pg}" ACTION="Create"><NAME>{esc_pg}</NAME><PARENT/></STOCKGROUP>'

            unit_xml = ""
            if unit.lower() not in existing_units:
                unit_xml = (
                    f'<UNIT NAME="{esc_unit}" ACTION="Create">'
                    f"<NAME>{esc_unit}</NAME>"
                    f"<ISSIMPLEUNIT>Yes</ISSIMPLEUNIT>"
                    f"</UNIT>"
                )

            desc_xml = f"<DESCRIPTION>{html.escape(desc)}</DESCRIPTION>" if desc else ""
            cat_xml = f"<CATEGORY>{html.escape(category)}</CATEGORY>" if category else ""
            hsn_xml = ""
            if hsn:
                hsn_xml = (
                    f"<HSNDETAILS.LIST>"
                    f"<APPLICABLEFROM>{app_date_tally}</APPLICABLEFROM>"
                    f"<HSNCODE>{html.escape(hsn)}</HSNCODE>"
                    f"<SRCOFHSNDETAILS>Specify Details Here</SRCOFHSNDETAILS>"
                    f"</HSNDETAILS.LIST>"
                )
            gst_details_xml = ""
            if (set_alter_gst or gst_rate > 0 or taxability.lower() != "unknown") and gst_applicable.lower() == "applicable":
                half_r = round(gst_rate / 2.0, 2)
                gst_details_xml = f"""
            <GSTDETAILS.LIST>
              <APPLICABLEFROM>{app_date_tally}</APPLICABLEFROM>
              <CALCULATIONTYPE>On Value</CALCULATIONTYPE>
              <TAXABILITY>{html.escape(taxability)}</TAXABILITY>
              <STATEWISEDETAILS.LIST>
                <STATENAME>Any</STATENAME>
                <RATEDETAILS.LIST><GSTRATEDUTYHEAD>IGST</GSTRATEDUTYHEAD><GSTRATEVALUATIONTYPE>Based on Value</GSTRATEVALUATIONTYPE><GSTRATE>{gst_rate:g}</GSTRATE></RATEDETAILS.LIST>
                <RATEDETAILS.LIST><GSTRATEDUTYHEAD>CGST</GSTRATEDUTYHEAD><GSTRATEVALUATIONTYPE>Based on Value</GSTRATEVALUATIONTYPE><GSTRATE>{half_r:g}</GSTRATE></RATEDETAILS.LIST>
                <RATEDETAILS.LIST><GSTRATEDUTYHEAD>SGST/UTGST</GSTRATEDUTYHEAD><GSTRATEVALUATIONTYPE>Based on Value</GSTRATEVALUATIONTYPE><GSTRATE>{half_r:g}</GSTRATE></RATEDETAILS.LIST>
              </STATEWISEDETAILS.LIST>
            </GSTDETAILS.LIST>"""

            xml = f"""<ENVELOPE>
  <HEADER>
    <TALLYREQUEST>Import Data</TALLYREQUEST>
  </HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC>
        <REPORTNAME>All Masters</REPORTNAME>
        <STATICVARIABLES>{comp_xml}</STATICVARIABLES>
      </REQUESTDESC>
      <REQUESTDATA>
        <TALLYMESSAGE xmlns:UDF="TallyUDF">
          {unit_xml}
          {group_xml}
          <STOCKITEM NAME="{esc_name}" ACTION="Create">
            <NAME.LIST><NAME>{esc_name}</NAME></NAME.LIST>
            {desc_xml}
            {parent_xml}
            {cat_xml}
            <BASEUNITS>{esc_unit}</BASEUNITS>
            <GSTAPPLICABLE>{html.escape(gst_applicable)}</GSTAPPLICABLE>
            <GSTTYPEOFSUPPLY>{html.escape(type_of_supply)}</GSTTYPEOFSUPPLY>
            {hsn_xml}
            {gst_details_xml}
          </STOCKITEM>
        </TALLYMESSAGE>
      </REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>"""

            try:
                res = self.tally_client.post_tally_import_xml(xml, timeout=20)
                if isinstance(res, dict) and res.get("ok"):
                    created.append(name)
                    existing_stocks.add(name.lower())
                    existing_units.add(unit.lower())
                    if parent_group:
                        existing_groups.add(parent_group.lower())
                else:
                    err_msg = (
                        str(res.get("error") or "Unknown Tally import error")
                        if isinstance(res, dict)
                        else str(res)
                    )
                    failed.append({"name": name, "error": err_msg})
            except Exception as exc:
                failed.append({"name": name, "error": str(exc)})

        if created:
            if hasattr(self.tally_client, "_masters_cache") and isinstance(self.tally_client._masters_cache, dict):
                self.tally_client._masters_cache.clear()
            if hasattr(self.tally_client, "get_invoice_masters"):
                try:
                    self.tally_client.get_invoice_masters(company_name, force_refresh=True)
                except TypeError:
                    pass
                except Exception as exc:
                    logger.debug(f"Masters refresh after stock creation failed: {exc}")

        out: Dict[str, Any] = {
            "ok": len(failed) == 0,
            "created": created,
            "skipped": skipped,
            "failed": failed,
            "similar_warnings": similar_warnings,
        }
        if failed:
            out["error"] = "; ".join(f"{f.get('name', '')}: {f.get('error', 'Failed')}" for f in failed)
        return out

    def _update_posting_status(self, invoice_id: str, status: str, tally_error: str) -> None:
        with self._connect() as con:
            con.execute(
                "UPDATE automation_invoices SET posting_status = ?, tally_error = ?, updated_at = ? WHERE invoice_id = ?",
                (status, tally_error, _now_iso(), invoice_id),
            )
            con.commit()
