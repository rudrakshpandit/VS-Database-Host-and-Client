"""
Secure Document Persistence, Image Preprocessing & Multi-Page PDF Rendering
for Bulk Invoice Intelligence (VS Database 2.0).
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("vs_database.invoice_docs")

MAX_INVOICE_FILE_BYTES = 50 * 1024 * 1024  # 50 MB per file
MAX_BATCH_FILES = 100
MAX_RENDER_DIM_PX = 2600

SUPPORTED_MIME_BY_EXT: Dict[str, str] = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
}


def sanitize_filename(name: str) -> str:
    """Strips directory components and unsafe characters from an uploaded filename."""
    base = Path(str(name or "invoice.bin").replace("\\", "/")).name
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(". ")
    return clean[:180] or "invoice.bin"


def validate_file_magic(ext: str, raw_bytes: bytes) -> Tuple[bool, str]:
    """Validates uploaded binary headers against the declared extension."""
    if not raw_bytes:
        return False, "Uploaded file is empty (0 bytes)."
    if len(raw_bytes) > MAX_INVOICE_FILE_BYTES:
        return False, f"File exceeds maximum allowed size ({MAX_INVOICE_FILE_BYTES // (1024 * 1024)} MB)."

    e = (ext or "").lower().lstrip(".")
    if e == "xls" or raw_bytes[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return False, "Legacy binary .xls format is not supported. Please save/export as .xlsx or .csv."
    if e == "pdf":
        if b"%PDF-" not in raw_bytes[:1024]:
            return False, "Invalid PDF file signature."
        return True, ""
    if e == "png":
        if raw_bytes[:8] != b"\x89PNG\r\n\x1a\n":
            return False, "Invalid PNG file signature."
        return True, ""
    if e in ("jpg", "jpeg"):
        if raw_bytes[:3] != b"\xff\xd8\xff":
            return False, "Invalid JPEG file signature."
        return True, ""
    if e == "webp":
        if not (raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP"):
            return False, "Invalid WEBP file signature."
        return True, ""
    if e == "xlsx":
        if raw_bytes[:2] != b"PK":
            return False, "Invalid XLSX archive signature."
        return True, ""
    if e == "csv":
        if b"\x00" in raw_bytes[:4096]:
            return False, "CSV file contains invalid binary null bytes."
        return True, ""
    return False, f"Unsupported file format: .{e}"


def preprocess_image_for_ocr(raw_bytes: bytes, ext: str = "png") -> Tuple[bytes, str]:
    """
    Produces an OCR-ready image copy (EXIF orientation fixed, mild contrast/sharpness boost,
    resized to <= MAX_RENDER_DIM_PX). Falls back cleanly to original bytes if Pillow is absent.
    """
    e = (ext or "png").lower().lstrip(".")
    orig_mime = SUPPORTED_MIME_BY_EXT.get(e, "image/png")
    try:
        from PIL import Image, ImageEnhance, ImageOps

        with Image.open(io.BytesIO(raw_bytes)) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            w, h = img.size
            max_side = max(w, h)
            if max_side > MAX_RENDER_DIM_PX:
                scale = MAX_RENDER_DIM_PX / float(max_side)
                img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
            elif max_side < 900:
                # Upscale small camera/bill thumbnails gently for clearer digit reading
                scale = min(2.0, 1200.0 / float(max(max_side, 1)))
                img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)

            if img.mode == "L":
                img = img.convert("RGB")
            img = ImageEnhance.Contrast(img).enhance(1.18)
            img = ImageEnhance.Sharpness(img).enhance(1.2)

            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            return buf.getvalue(), "image/png"
    except Exception as exc:
        logger.debug(f"OCR image preprocessing skipped ({exc}); using raw image bytes.")
        return raw_bytes, orig_mime


def normalize_gstin_state_code(pos: str, state_code_map: Dict[str, str]) -> Optional[str]:
    """Extracts 2-digit GST state code from Place of Supply or state name/aliases."""
    s = (pos or "").strip().lower()
    if not s:
        return None

    m = re.match(r"^(\d{2})\b", s) or re.search(r"(?:code|state)\s*[:\-]?\s*(\d{2})\b", s)
    if m and m.group(1) in state_code_map:
        return m.group(1)

    aliases = {
        "jammu & kashmir": "01",
        "j&k": "01",
        "j & k": "01",
        "orissa": "21",
        "pondicherry": "34",
        "uttaranchal": "05",
        "daman and diu": "26",
        "dadra & nagar haveli": "26",
        "daman & diu": "26",
        "andaman & nicobar": "35",
        "andaman and nicobar": "35",
        "new delhi": "07",
        "delhi ncr": "07",
        "other territory": "97",
        "foreign": "96",
    }
    for alias, code in aliases.items():
        if alias in s:
            return code

    for code, name in state_code_map.items():
        if name in s or s in name:
            return code
    return None


def is_valid_gstin_checksum(gstin: str) -> bool:
    """Validates official Indian GSTIN 15th character check-digit."""
    g = (gstin or "").strip().upper()
    if len(g) != 15:
        return False
    charset = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    total = 0
    factor = 1
    for ch in g[:14]:
        idx = charset.find(ch)
        if idx < 0:
            return False
        product = idx * factor
        factor = 2 if factor == 1 else 1
        quotient, rem = divmod(product, 36)
        total += quotient + rem
    check_val = (36 - (total % 36)) % 36
    return charset[check_val] == g[14]


class InvoiceDocumentStore:
    """Persists original uploaded invoice documents cleanly and renders pages on demand."""

    def __init__(self, db_path: Path, docs_root: Optional[Path] = None):
        self.db_path = Path(db_path)
        self.docs_root = (docs_root or (self.db_path.parent / "automation_invoice_docs")).resolve()
        self.docs_root.mkdir(parents=True, exist_ok=True)

    def _safe_batch_dir(self, batch_id: str) -> Path:
        clean_bid = re.sub(r"[^A-Za-z0-9_\-]", "", str(batch_id or ""))
        if not clean_bid:
            raise ValueError("Invalid batch_id")
        target = (self.docs_root / clean_bid).resolve()
        target.relative_to(self.docs_root)
        target.mkdir(parents=True, exist_ok=True)
        return target

    def resolve_safe_path(self, relpath: str) -> Path:
        candidate = (self.docs_root / relpath).resolve()
        candidate.relative_to(self.docs_root)
        return candidate

    def save_document(
        self,
        con: sqlite3.Connection,
        batch_id: str,
        filename: str,
        raw_bytes: bytes,
        file_format: str,
        page_count: int,
        created_at: str,
    ) -> Dict[str, Any]:
        doc_id = f"idoc_{uuid.uuid4().hex[:12]}"
        safe_name = sanitize_filename(filename)
        ext = (file_format or Path(safe_name).suffix.lstrip(".") or "bin").lower()
        mime = SUPPORTED_MIME_BY_EXT.get(ext, "application/octet-stream")
        batch_dir = self._safe_batch_dir(batch_id)
        disk_path = (batch_dir / f"{doc_id}.{ext}").resolve()
        disk_path.relative_to(self.docs_root)
        disk_path.write_bytes(raw_bytes)
        relpath = str(disk_path.relative_to(self.docs_root)).replace("\\", "/")
        file_hash = hashlib.sha256(raw_bytes).hexdigest()

        con.execute(
            """
            INSERT INTO automation_invoice_documents (
                doc_id, batch_id, filename, file_format, mime_type, file_hash,
                storage_relpath, page_count, size_bytes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (doc_id, batch_id, safe_name, ext, mime, file_hash, relpath, max(1, int(page_count or 1)), len(raw_bytes), created_at),
        )
        return {
            "doc_id": doc_id,
            "filename": safe_name,
            "file_format": ext,
            "mime_type": mime,
            "file_hash": file_hash,
            "storage_relpath": relpath,
            "page_count": max(1, int(page_count or 1)),
            "size_bytes": len(raw_bytes),
        }

    def render_page_png(
        self,
        doc_row: Dict[str, Any],
        page_num: int = 1,
        dpi: int = 160,
        rotation: int = 0,
    ) -> Tuple[bool, bytes, str]:
        """Renders a persisted PDF page or image into safe PNG bytes for UI verification preview."""
        try:
            file_path = self.resolve_safe_path(str(doc_row.get("storage_relpath") or ""))
        except Exception:
            return False, b"", "Access denied: document path outside sandbox."
        if not file_path.is_file():
            return False, b"", "Source document file not found on disk."

        ext = str(doc_row.get("file_format") or "").lower().lstrip(".")
        dpi_clamped = max(72, min(int(dpi or 160), 260))
        rot = int(rotation or 0) % 360

        if ext == "pdf":
            try:
                import fitz
            except ImportError:
                return False, b"", "PyMuPDF (fitz) is required to render PDF pages."
            doc = fitz.open(file_path)
            try:
                total_pages = len(doc)
                if total_pages == 0:
                    return False, b"", "PDF contains 0 pages."
                idx = max(0, min(int(page_num or 1) - 1, total_pages - 1))
                page = doc[idx]
                zoom = dpi_clamped / 72.0
                mat = fitz.Matrix(zoom, zoom)
                if rot:
                    mat = mat.prerotate(rot)
                pix = page.get_pixmap(matrix=mat, alpha=False)
                if max(pix.width, pix.height) > MAX_RENDER_DIM_PX:
                    scale = MAX_RENDER_DIM_PX / float(max(pix.width, pix.height))
                    mat2 = fitz.Matrix(zoom * scale, zoom * scale)
                    if rot:
                        mat2 = mat2.prerotate(rot)
                    pix = page.get_pixmap(matrix=mat2, alpha=False)
                return True, pix.tobytes("png"), ""
            finally:
                doc.close()

        if ext in ("png", "jpg", "jpeg", "webp"):
            raw = file_path.read_bytes()
            try:
                from PIL import Image, ImageOps

                with Image.open(io.BytesIO(raw)) as img:
                    img = ImageOps.exif_transpose(img)
                    if rot:
                        img = img.rotate(-rot, expand=True)
                    if img.mode not in ("RGB", "RGBA"):
                        img = img.convert("RGB")
                    if max(img.size) > MAX_RENDER_DIM_PX:
                        scale = MAX_RENDER_DIM_PX / float(max(img.size))
                        img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.Resampling.LANCZOS)
                    out = io.BytesIO()
                    img.save(out, format="PNG")
                    return True, out.getvalue(), ""
            except ImportError:
                return True, raw, ""
            except Exception as exc:
                return False, b"", f"Failed rendering image preview: {exc}"

        return False, b"", f"Preview not available for .{ext} spreadsheet files."
