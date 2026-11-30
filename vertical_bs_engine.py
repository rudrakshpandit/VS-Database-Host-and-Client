"""
Vertical Balance Sheet & Statement of Profit & Loss Generator Engine (ICAI NCE Format).
Queries TallyPrime directly via TallyMCPClient._query_tally_direct using TDL reports
with $$IsDebit sign normalization, maps ledgers & Stock-in-Hand into ICAI Non-Corporate
Entity (NCE) Notes 3-25, verifies Balance Sheet reconciliation, and populates
templates/NCE formats.xlsx without overwriting any Excel formulas.
"""

from __future__ import annotations

import copy
import csv
import datetime
import html
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl

logger = logging.getLogger("vs_database.vertical_bs")


def _resource_path(relative_path: str) -> Path:
    """Resolves a resource path in both dev and PyInstaller frozen environments."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        candidate = Path(base) / relative_path
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent / relative_path


def _normalize_date_to_tally(date_str: str) -> str:
    """Converts YYYY-MM-DD or YYYYMMDD to Tally YYYYMMDD format."""
    clean = (date_str or "").strip()
    if re.fullmatch(r"\d{8}", clean):
        return clean
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", clean):
        return clean.replace("-", "")
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.datetime.strptime(clean, fmt).strftime("%Y%m%d")
        except ValueError:
            continue
    raise ValueError(f"Unsupported date format '{date_str}'. Expected YYYY-MM-DD or YYYYMMDD.")


def _shift_year(yyyymmdd: str, years: int) -> str:
    """Shifts a YYYYMMDD date by `years`, handling Feb 29 -> Feb 28 safely."""
    dt = datetime.datetime.strptime(yyyymmdd, "%Y%m%d").date()
    try:
        shifted = dt.replace(year=dt.year + years)
    except ValueError:
        # Feb 29 on a leap year shifted to non-leap year
        shifted = dt.replace(year=dt.year + years, day=28)
    return shifted.strftime("%Y%m%d")


def _format_display_date(yyyymmdd: str) -> str:
    """Formats YYYYMMDD as '31 March 2025'."""
    dt = datetime.datetime.strptime(yyyymmdd, "%Y%m%d").date()
    return dt.strftime("%d %B %Y").lstrip("0")


def _parse_tally_amount(raw_val: Any) -> float:
    """Parses Tally numeric/amount strings safely into float."""
    if raw_val is None:
        return 0.0
    if isinstance(raw_val, (int, float)):
        return float(raw_val)
    s = str(raw_val).strip()
    if not s:
        return 0.0
    s = s.replace(",", "").replace("₹", "").strip()
    is_dr = False
    is_cr = False
    if s.lower().endswith("dr"):
        is_dr = True
        s = s[:-2].strip()
    elif s.lower().endswith("cr"):
        is_cr = True
        s = s[:-2].strip()
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1].strip()
    try:
        val = float(s)
    except ValueError:
        return 0.0
    if is_dr:
        return -abs(val)
    if is_cr:
        return abs(val)
    return val


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _has_any(text: str, keywords: Tuple[str, ...]) -> bool:
    t = _norm(text)
    for kw in keywords:
        clean_kw = kw.strip().lower()
        if not clean_kw:
            continue
        if re.search(rf"(?<!\w){re.escape(clean_kw)}(?!\w)", t):
            return True
    return False


AVAILABLE_NCE_HEADS: List[Dict[str, str]] = [
    {"id": "note_3", "label": "Note 3: Owners' Capital Account", "section": "Equity & Liabilities"},
    {"id": "note_4", "label": "Note 4: Reserves & Surplus", "section": "Equity & Liabilities"},
    {"id": "note_5_lt", "label": "Note 5(a): Long-term Borrowings", "section": "Equity & Liabilities"},
    {"id": "note_5_st", "label": "Note 5(b): Short-term Borrowings", "section": "Equity & Liabilities"},
    {"id": "note_6_dtl", "label": "Note 6(a): Deferred Tax Liabilities", "section": "Equity & Liabilities"},
    {"id": "note_7", "label": "Note 7: Other Long-term Liabilities", "section": "Equity & Liabilities"},
    {"id": "note_8_lt", "label": "Note 8(a): Long-term Provisions", "section": "Equity & Liabilities"},
    {"id": "note_8_st", "label": "Note 8(b): Short-term Provisions", "section": "Equity & Liabilities"},
    {"id": "note_9", "label": "Note 9: Trade Payables", "section": "Equity & Liabilities"},
    {"id": "note_10", "label": "Note 10: Other Current Liabilities", "section": "Equity & Liabilities"},
    {"id": "note_11_tangible", "label": "Note 11(a): Property, Plant & Equipment", "section": "Assets"},
    {"id": "note_11_intangible", "label": "Note 11(b): Intangible Assets", "section": "Assets"},
    {"id": "note_11_cwip", "label": "Note 11(c): Capital Work-in-Progress", "section": "Assets"},
    {"id": "note_12_nc", "label": "Note 12(a): Non-current Investments", "section": "Assets"},
    {"id": "note_12_c", "label": "Note 12(b): Current Investments", "section": "Assets"},
    {"id": "note_6_dta", "label": "Note 6(b): Deferred Tax Assets", "section": "Assets"},
    {"id": "note_13_lt", "label": "Note 13(a): Long-term Loans & Advances", "section": "Assets"},
    {"id": "note_13_st", "label": "Note 13(b): Short-term Loans & Advances", "section": "Assets"},
    {"id": "note_14", "label": "Note 14: Other Non-current Assets", "section": "Assets"},
    {"id": "note_15", "label": "Note 15: Inventories", "section": "Assets"},
    {"id": "note_16", "label": "Note 16: Trade Receivables", "section": "Assets"},
    {"id": "note_17", "label": "Note 17: Cash and Bank Balances", "section": "Assets"},
    {"id": "note_18", "label": "Note 18: Other Current Assets", "section": "Assets"},
    {"id": "note_19", "label": "Note 19: Revenue from Operations", "section": "Profit & Loss"},
    {"id": "note_20", "label": "Note 20: Other Income", "section": "Profit & Loss"},
    {"id": "note_21", "label": "Note 21: Cost of Goods Sold / Purchases", "section": "Profit & Loss"},
    {"id": "note_22", "label": "Note 22: Employee Benefits Expense", "section": "Profit & Loss"},
    {"id": "note_23", "label": "Note 23: Finance Costs", "section": "Profit & Loss"},
    {"id": "note_24", "label": "Note 24: Depreciation & Amortisation", "section": "Profit & Loss"},
    {"id": "note_25", "label": "Note 25: Other Expenses", "section": "Profit & Loss"},
    {"id": "exclude", "label": "Exclude from Statements", "section": "Other"},
]

NCE_HEAD_LABELS: Dict[str, str] = {h["id"]: h["label"] for h in AVAILABLE_NCE_HEADS}
NCE_HEAD_LABELS["unmapped"] = "Unmapped"


class VerticalBalanceSheetEngine:
    """
    Fetches comparative financial statements from TallyPrime and generates
    ICAI NCE Vertical Balance Sheet & Statement of P&L Excel workbooks.
    """

    def __init__(self, tally_client: Any, exports_dir: Any):
        self.tally_client = tally_client
        self.exports_dir = Path(exports_dir)
        self.template_path = _resource_path(os.path.join("templates", "NCE formats.xlsx"))

    # ------------------------------------------------------------------
    # Direct Tally TDL XML Queries
    # ------------------------------------------------------------------
    def _build_tdl_envelope(
        self,
        collection: str,
        fields: List[Tuple[str, str]],
        company: Optional[str],
        from_date: str,
        to_date: str,
    ) -> str:
        """Builds a TDL Export Data XML envelope with SVFROMDATE, SVTODATE, SVCURRENTCOMPANY."""
        report_name = f"VSNCE_{collection}_Rpt"
        form_name = f"VSNCE_{collection}_Frm"
        part_name = f"VSNCE_{collection}_Prt"
        line_name = f"VSNCE_{collection}_Ln"
        coll_name = f"VSNCE_{collection}_Col"

        field_names: List[str] = []
        field_defs: List[str] = []
        for idx, (tag, expr) in enumerate(fields):
            fname = f"vs_f_{idx}"
            field_names.append(fname)
            field_defs.append(
                f'          <FIELD NAME="{fname}">\n'
                f"            <SET>{expr}</SET>\n"
                f"            <XMLTAG>{html.escape(tag)}</XMLTAG>\n"
                f"          </FIELD>"
            )

        comp_xml = (
            f"\n        <SVCURRENTCOMPANY>{html.escape(company)}</SVCURRENTCOMPANY>"
            if company
            else ""
        )

        return f"""<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Data</TYPE>
    <ID>{report_name}</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
        <SVFROMDATE>{from_date}</SVFROMDATE>
        <SVTODATE>{to_date}</SVTODATE>{comp_xml}
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <REPORT NAME="{report_name}">
            <FORMS>{form_name}</FORMS>
          </REPORT>
          <FORM NAME="{form_name}">
            <PARTS>{part_name}</PARTS>
            <XMLTAG>DATA</XMLTAG>
          </FORM>
          <PART NAME="{part_name}">
            <LINES>{line_name}</LINES>
            <REPEAT>{line_name} : {coll_name}</REPEAT>
            <SCROLLED>Vertical</SCROLLED>
          </PART>
          <LINE NAME="{line_name}">
            <FIELDS>{",".join(field_names)}</FIELDS>
            <XMLTAG>ROW</XMLTAG>
          </LINE>
{chr(10).join(field_defs)}
          <COLLECTION NAME="{coll_name}">
            <TYPE>{html.escape(collection)}</TYPE>
          </COLLECTION>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>"""

    def _query_tdl_rows(
        self,
        collection: str,
        fields: List[Tuple[str, str]],
        company: Optional[str],
        from_date: str,
        to_date: str,
        timeout: float = 12.0,
    ) -> List[Dict[str, str]]:
        """Executes a TDL query via tally_client._query_tally_direct and parses <ROW> blocks."""
        xml = self._build_tdl_envelope(collection, fields, company, from_date, to_date)
        resp = self.tally_client._query_tally_direct(xml, timeout=timeout)
        if not resp:
            raise RuntimeError(
                f"No response from TallyPrime while querying {collection} "
                f"for '{company or 'active company'}' ({from_date}..{to_date})."
            )
        if "<LINEERROR" in resp.upper():
            err_m = re.search(r"<LINEERROR[^>]*>(.*?)</LINEERROR>", resp, re.DOTALL | re.IGNORECASE)
            err_msg = html.unescape(re.sub(r"<[^>]+>", "", err_m.group(1))).strip() if err_m else "Tally LINEERROR"
            raise RuntimeError(f"Tally error querying {collection}: {err_msg}")

        row_blocks = re.findall(r"<ROW\b[^>]*>(.*?)</ROW>", resp, re.DOTALL | re.IGNORECASE)
        rows: List[Dict[str, str]] = []
        tags = [tag for tag, _ in fields]
        for blk in row_blocks:
            obj: Dict[str, str] = {}
            for tag in tags:
                m = re.search(rf"<{re.escape(tag)}\b[^>]*>(.*?)</{re.escape(tag)}>", blk, re.DOTALL | re.IGNORECASE)
                obj[tag] = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""
            if any(obj.values()):
                rows.append(obj)
        return rows

    def _fetch_period_raw(
        self,
        company: Optional[str],
        from_date: str,
        to_date: str,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Fetches normalized Ledger and Group rows for a single FY period."""
        # $$IsDebit sign normalization: Negative = Dr, Positive = Cr
        bal_expr = (
            lambda fld: f"If $$IsEmpty:${fld} Then 0 Else If $$IsDebit:${fld} Then -$$Abs:${fld} Else $$Abs:${fld}"
        )
        abs_expr = lambda fld: f"If $$IsEmpty:${fld} Then 0 Else $$Abs:${fld}"

        ledger_fields = [
            ("Name", "$Name"),
            ("Parent", "$Parent"),
            ("_PrimaryGroup", "$_PrimaryGroup"),
            ("IsRevenue", "$IsRevenue"),
            ("OpeningBalance", bal_expr("OpeningBalance")),
            ("DebitTotals", abs_expr("DebitTotals")),
            ("CreditTotals", abs_expr("CreditTotals")),
            ("ClosingBalance", bal_expr("ClosingBalance")),
        ]
        group_fields = [
            ("Name", "$Name"),
            ("Parent", "$Parent"),
            ("IsRevenue", "$IsRevenue"),
            ("OpeningBalance", bal_expr("OpeningBalance")),
            ("ClosingBalance", bal_expr("ClosingBalance")),
        ]

        raw_ledgers = self._query_tdl_rows("Ledger", ledger_fields, company, from_date, to_date)
        raw_groups = self._query_tdl_rows("Group", group_fields, company, from_date, to_date)

        ledgers: List[Dict[str, Any]] = []
        for r in raw_ledgers:
            ledgers.append({
                "name": r.get("Name", ""),
                "parent": r.get("Parent", ""),
                "primary_group": r.get("_PrimaryGroup", ""),
                "is_revenue": _norm(r.get("IsRevenue", "")) in ("yes", "true", "1"),
                "opening": _parse_tally_amount(r.get("OpeningBalance")),
                "debit_totals": _parse_tally_amount(r.get("DebitTotals")),
                "credit_totals": _parse_tally_amount(r.get("CreditTotals")),
                "closing": _parse_tally_amount(r.get("ClosingBalance")),
            })

        groups: List[Dict[str, Any]] = []
        for r in raw_groups:
            groups.append({
                "name": r.get("Name", ""),
                "parent": r.get("Parent", ""),
                "is_revenue": _norm(r.get("IsRevenue", "")) in ("yes", "true", "1"),
                "opening": _parse_tally_amount(r.get("OpeningBalance")),
                "closing": _parse_tally_amount(r.get("ClosingBalance")),
            })

        return ledgers, groups

    # ------------------------------------------------------------------
    # ICAI NCE Accounting Mapping & Classification
    # ------------------------------------------------------------------
    @staticmethod
    def _classify_ppe_tangible(name: str) -> str:
        if _has_any(name, ("land", "freehold", "leasehold")):
            return "freehold_land"
        if _has_any(name, ("building", "shed", "premises", "flat", "office space")):
            return "buildings"
        if _has_any(name, ("plant", "machinery", "machine", "equipment", "generator", "ups")):
            if _has_any(name, ("office", "computer", "laptop", "printer", "scanner", "ac ", "air conditioner", "camera", "cctv")):
                return "office_equipment"
            return "plant_equipment"
        if _has_any(name, ("furniture", "fixture", "interior", "almirah", "table", "chair")):
            return "furniture_fixtures"
        if _has_any(name, ("computer", "laptop", "printer", "office", "air conditioner", "ac ", "mobile", "phone")):
            return "office_equipment"
        if _has_any(name, ("vehicle", "car", "bike", "scooter", "truck", "motor")):
            return "vehicles"
        return "others"

    @staticmethod
    def _classify_intangible(name: str) -> Optional[str]:
        if _has_any(name, ("goodwill",)):
            return "goodwill"
        if _has_any(name, ("brand", "trademark")):
            return "brands_trademarks"
        if _has_any(name, ("software", "tally", "erp", "saas")):
            return "computer_software"
        if _has_any(name, ("patent", "copyright")):
            return "copyrights_patents"
        if _has_any(name, ("license", "licence", "franchise")):
            return "license_franchise"
        if _has_any(name, ("intangible",)):
            return "others"
        return None

    @staticmethod
    def _classify_expense_note(name: str, parent: str, primary: str) -> Tuple[str, str]:
        """Classifies Direct/Indirect Expense ledgers into Notes 22, 23, 24, or 25 sub-keys."""
        combined = f"{name} {parent}"

        # Note 24: Depreciation & Amortization
        if _has_any(combined, ("depreciation", "amortization", "amortisation")):
            if _has_any(combined, ("intangible", "software", "goodwill", "patent", "trademark")):
                return ("note_24", "intangible")
            return ("note_24", "tangible")

        # Note 22: Employee Benefits
        if _has_any(combined, (
            "salary", "salaries", "wages", "bonus", "staff welfare", "employee",
            "provident fund", "epf", "pf ", "esic", "esi ", "gratuity",
            "leave encashment", "stipend", "conveyance allowance", "hra",
            "canteen", "refreshment", "tea",
        )):
            if _has_any(combined, ("provident", "epf", "pf ", "esic", "esi ")):
                return ("note_22", "pf_and_funds")
            if _has_any(combined, ("gratuity",)):
                return ("note_22", "gratuity")
            if _has_any(combined, ("welfare", "medical", "canteen", "tea", "refreshment")):
                return ("note_22", "staff_welfare")
            return ("note_22", "salaries_wages")

        # Note 23: Finance Costs
        if _has_any(combined, (
            "interest on loan", "interest on od", "interest on cc", "bank interest",
            "loan interest", "finance cost", "finance charge", "borrowing cost",
            "processing fee", "bank charges", "bank charge", "lc charges", "bg charges",
        )) or (_has_any(name, ("interest",)) and not _has_any(name, ("late fee", "gst", "tds", "income tax", "pf", "provident fund", "esic", "esi"))):
            if _has_any(combined, ("partner", "proprietor", "capital")):
                return ("note_23", "interest_partners")
            if _has_any(combined, ("lease",)):
                return ("note_23", "interest_lease")
            if _has_any(combined, ("bank charge", "processing", "borrowing", "lc ", "bg ")):
                return ("note_23", "other_borrowing")
            return ("note_23", "interest_bank")

        # Note 25: Other Expenses
        if _has_any(combined, ("stores", "spare", "consumable")):
            return ("note_25", "stores_spares")
        if _has_any(combined, ("power", "fuel", "electricity", "diesel", "petrol", "generator")):
            return ("note_25", "power_fuel")
        if _has_any(combined, ("rates and taxes", "rates & taxes", "municipal", "property tax", "professional tax", "stamp duty", "roc ")):
            return ("note_25", "rates_taxes")
        if _has_any(combined, ("rent", "lease rent")):
            return ("note_25", "rent")
        if _has_any(combined, ("repair", "maintenance", "amc")):
            if _has_any(combined, ("building", "premises", "office")):
                return ("note_25", "repairs_building")
            return ("note_25", "repairs_machinery")
        if _has_any(combined, ("insurance",)):
            return ("note_25", "insurance")
        if _has_any(combined, ("labour", "labor", "job work", "jobwork", "contract")):
            return ("note_25", "labour_charges")
        if _has_any(combined, ("travel", "conveyance", "lodging", "boarding", "hotel", "flight", "train")):
            return ("note_25", "travelling")
        if _has_any(combined, ("audit", "auditor")):
            return ("note_25", "auditor_remuneration")
        if _has_any(combined, ("printing", "stationery", "stationary")):
            return ("note_25", "printing_stationery")
        if _has_any(combined, ("communication", "telephone", "mobile", "internet", "broadband", "postage", "courier")):
            return ("note_25", "communication")
        if _has_any(combined, ("legal", "professional", "consultancy", "consultant", "advocate", "retainer")):
            return ("note_25", "legal_professional")
        if _has_any(combined, ("advertisement", "advertising", "publicity", "marketing")):
            return ("note_25", "advertisement")
        if _has_any(combined, ("business promotion", "sales promotion", "entertainment", "gift")):
            return ("note_25", "business_promotion")
        if _has_any(combined, ("commission", "brokerage")):
            return ("note_25", "commission")
        if _has_any(combined, ("clearing", "forwarding", "freight", "transport", "cartage", "loading", "unloading", "octroi")):
            return ("note_25", "clearing_forwarding")
        if _has_any(combined, ("bad debt", "doubtful")):
            return ("note_25", "doubtful_debts")
        return ("note_25", "misc")

    @staticmethod
    def _apply_custom_head(notes: Dict[str, Any], head_id: str, ldg: Dict[str, Any]) -> str:
        """Routes a single ledger into a user-selected ICAI NCE head."""
        name = ldg["name"]
        opening = ldg["opening"]
        closing = ldg["closing"]
        period_net = closing - opening  # Cr positive, Dr negative

        if head_id == "exclude":
            return "exclude"
        if head_id == "note_3":
            notes["note_3"]["owners"].append({
                "name": name,
                "opening": round(opening, 2),
                "introduced": round(ldg["credit_totals"], 2),
                "withdrawals": round(ldg["debit_totals"], 2),
                "closing": round(closing, 2),
            })
            notes["note_3"]["total"] += closing
            return "note_3"
        if head_id == "note_4":
            notes["note_4"]["other_reserve"] += closing
            return "note_4"
        if head_id == "note_5_lt":
            notes["note_5_lt"]["secured_other"] += closing
            return "note_5_lt"
        if head_id == "note_5_st":
            notes["note_5_st"]["secured_other"] += closing
            return "note_5_st"
        if head_id == "note_6_dtl":
            notes["note_6"]["dtl"] += closing
            return "note_6_dtl"
        if head_id == "note_6_dta":
            notes["note_6"]["dta"] += -closing
            return "note_6_dta"
        if head_id == "note_7":
            notes["note_7"]["others"] += closing
            return "note_7"
        if head_id == "note_8_lt":
            notes["note_8_lt"]["other"] += closing
            return "note_8_lt"
        if head_id == "note_8_st":
            notes["note_8_st"]["other"] += closing
            return "note_8_st"
        if head_id == "note_9":
            notes["note_9"]["others"] += closing
            return "note_9"
        if head_id == "note_10":
            notes["note_10"]["other_payables"] += closing
            return "note_10"
        if head_id == "note_11_tangible":
            notes["note_11"]["tangible"]["others"] += -closing
            return "note_11_tangible"
        if head_id == "note_11_intangible":
            notes["note_11"]["intangible"]["others"] += -closing
            return "note_11_intangible"
        if head_id == "note_11_cwip":
            notes["note_11"]["cwip"] += -closing
            return "note_11_cwip"
        if head_id == "note_12_nc":
            notes["note_12_nc"]["other_non_current"] += -closing
            return "note_12_nc"
        if head_id == "note_12_c":
            notes["note_12_c"]["other_current"] += -closing
            return "note_12_c"
        if head_id == "note_13_lt":
            notes["note_13_lt"]["other_loans_advances"] += -closing
            return "note_13_lt"
        if head_id == "note_13_st":
            notes["note_13_st"]["other_loans_advances"] += -closing
            return "note_13_st"
        if head_id == "note_14":
            notes["note_14"]["others"] += -closing
            return "note_14"
        if head_id == "note_15":
            notes["note_15"]["stock_in_trade"] += -closing
            return "note_15"
        if head_id == "note_16":
            notes["note_16"]["less_6m"] += -closing
            return "note_16"
        if head_id == "note_17":
            notes["note_17"]["bank_balances"] += -closing
            return "note_17"
        if head_id == "note_18":
            notes["note_18"]["other_current_assets"] += -closing
            return "note_18"
        if head_id == "note_19":
            notes["note_19"]["other_operating"] += period_net
            return "note_19"
        if head_id == "note_20":
            notes["note_20"]["other_non_operating"] += period_net
            return "note_20"
        if head_id == "note_21":
            notes["note_21"]["purchases"] += -period_net
            return "note_21"
        if head_id == "note_22":
            notes["note_22"]["salaries_wages"] += -period_net
            return "note_22"
        if head_id == "note_23":
            notes["note_23"]["other_borrowing"] += -period_net
            return "note_23"
        if head_id == "note_24":
            notes["note_24"]["tangible"] += -period_net
            return "note_24"
        if head_id == "note_25":
            notes["note_25"]["misc"] += -period_net
            return "note_25"
        return "unmapped"

    def _classify_and_apply_ledger(self, notes: Dict[str, Any], ldg: Dict[str, Any]) -> str:
        """Classifies a single ledger into ICAI NCE Notes 3-25 and returns its note key."""
        name = ldg["name"]
        parent = ldg["parent"]
        primary = ldg["primary_group"]
        n_low = _norm(name)
        p_low = _norm(parent)
        pg_low = _norm(primary)
        opening = ldg["opening"]
        closing = ldg["closing"]
        period_net = closing - opening  # Cr positive, Dr negative

        # --- Capital Account -> Note 3 ---
        if pg_low == "capital account" or p_low == "capital account":
            notes["note_3"]["owners"].append({
                "name": name,
                "opening": round(opening, 2),
                "introduced": round(ldg["credit_totals"], 2),
                "withdrawals": round(ldg["debit_totals"], 2),
                "closing": round(closing, 2),
            })
            notes["note_3"]["total"] += closing
            return "note_3"

        # --- Reserves & Surplus -> Note 4 ---
        if pg_low in ("reserves & surplus", "retained earnings") or p_low in ("reserves & surplus", "retained earnings"):
            if "capital reserve" in n_low:
                notes["note_4"]["capital_reserve"] += closing
            elif "revaluation" in n_low:
                notes["note_4"]["revaluation_reserve"] += closing
            else:
                notes["note_4"]["other_reserve"] += closing
            return "note_4"

        # --- Bank OD / Bank OCC -> Note 5 ST (Cr > 0) or Note 17 (Dr < 0) ---
        if pg_low in ("bank od a/c", "bank occ a/c") or p_low in ("bank od a/c", "bank occ a/c"):
            if closing >= 0:
                notes["note_5_st"]["secured_bank_od"] += closing
                return "note_5_st"
            notes["note_17"]["cc_debit"] += abs(closing)
            return "note_17"

        # --- Secured / Unsecured / Loans (Liability) -> Note 5 LT (or Note 13 ST if Debit) ---
        if pg_low in ("secured loans", "unsecured loans", "loans (liability)") or p_low in ("secured loans", "unsecured loans", "loans (liability)"):
            if closing < 0:
                notes["note_13_st"]["other_loans_advances"] += abs(closing)
                return "note_13_st"
            if "unsecured" in pg_low or "unsecured" in p_low or "unsecured" in n_low:
                if _has_any(n_low, ("bank",)):
                    notes["note_5_lt"]["unsecured_bank"] += closing
                else:
                    notes["note_5_lt"]["unsecured_other"] += closing
            else:
                if _has_any(n_low, ("bank", "hdfc", "sbi", "icici", "axis", "kotak", "pnb", "bob", "canara")):
                    notes["note_5_lt"]["secured_bank"] += closing
                else:
                    notes["note_5_lt"]["secured_other"] += closing
            return "note_5_lt"

        # --- Sundry Creditors -> Note 9 (Cr > 0) or Note 13 ST (Dr < 0) ---
        if pg_low == "sundry creditors" or p_low == "sundry creditors":
            if closing >= 0:
                if _has_any(n_low, ("msme", "micro", "small")):
                    notes["note_9"]["msme"] += closing
                else:
                    notes["note_9"]["others"] += closing
                return "note_9"
            notes["note_13_st"]["supplier_advances"] += abs(closing)
            return "note_13_st"

        # --- Duties & Taxes -> Note 10 (Cr > 0) or Note 13 ST / Note 18 (Dr < 0) ---
        if pg_low == "duties & taxes" or p_low == "duties & taxes":
            if closing >= 0:
                if _has_any(n_low, ("gst", "cgst", "sgst", "igst", "cess")):
                    notes["note_10"]["gst_payable"] += closing
                elif _has_any(n_low, ("tds", "tcs")):
                    notes["note_10"]["tds_payable"] += closing
                else:
                    notes["note_10"]["other_payables"] += closing
                return "note_10"
            if _has_any(n_low, ("gst", "cgst", "sgst", "igst", "cess", "input credit", "itc")):
                notes["note_13_st"]["gst_input"] += abs(closing)
                return "note_13_st"
            if _has_any(n_low, ("tds", "tcs", "advance tax", "income tax")):
                notes["note_13_st"]["advance_tax_tds"] += abs(closing)
                return "note_13_st"
            notes["note_18"]["other_current_assets"] += abs(closing)
            return "note_18"

        # --- Provisions -> Note 8 ST ---
        if pg_low == "provisions" or p_low == "provisions":
            if _has_any(n_low, ("gratuity",)):
                notes["note_8_st"]["gratuity"] += closing
            elif _has_any(n_low, ("leave",)):
                notes["note_8_st"]["leave_encashment"] += closing
            elif _has_any(n_low, ("income tax", "tax provision")):
                notes["note_8_st"]["income_tax"] += closing
            else:
                notes["note_8_st"]["other"] += closing
            return "note_8_st"

        # --- Fixed Assets -> Note 11 ---
        if pg_low == "fixed assets" or p_low == "fixed assets":
            asset_val = -closing  # Dr is positive asset
            if _has_any(n_low, ("cwip", "capital work in progress", "work in progress")):
                notes["note_11"]["cwip"] += asset_val
                return "note_11_cwip"
            intang_key = self._classify_intangible(n_low)
            if intang_key:
                notes["note_11"]["intangible"][intang_key] += asset_val
                return "note_11_intangible"
            tang_key = self._classify_ppe_tangible(n_low)
            notes["note_11"]["tangible"][tang_key] += asset_val
            return "note_11_tangible"

        # --- Investments -> Note 12 NC ---
        if pg_low == "investments" or p_low == "investments":
            notes["note_12_nc"]["other_non_current"] += -closing
            return "note_12_nc"

        # --- Sundry Debtors -> Note 16 (Dr < 0) or Note 10 Customer Advances (Cr > 0) ---
        if pg_low == "sundry debtors" or p_low == "sundry debtors":
            if closing <= 0:
                notes["note_16"]["less_6m"] += abs(closing)
                return "note_16"
            notes["note_10"]["customer_advances"] += closing
            return "note_10"

        # --- Cash-in-Hand / Bank Accounts -> Note 17 (Dr < 0) or Note 5 ST (Cr > 0) ---
        if pg_low in ("cash-in-hand", "bank accounts") or p_low in ("cash-in-hand", "bank accounts"):
            if closing <= 0:
                if pg_low == "cash-in-hand" or p_low == "cash-in-hand":
                    notes["note_17"]["cash_on_hand"] += abs(closing)
                elif _has_any(n_low, ("fd", "fixed deposit", "term deposit")):
                    notes["note_17"]["fd_short"] += abs(closing)
                else:
                    notes["note_17"]["bank_balances"] += abs(closing)
                return "note_17"
            notes["note_5_st"]["secured_bank_od"] += closing
            return "note_5_st"

        # --- Deposits (Asset) / Loans & Advances (Asset) -> Note 13 ---
        if pg_low in ("deposits (asset)", "loans & advances (asset)") or p_low in ("deposits (asset)", "loans & advances (asset)"):
            asset_val = -closing
            if _has_any(n_low, ("prepaid",)):
                notes["note_13_st"]["prepaid_expenses"] += asset_val
            elif _has_any(n_low, ("advance tax", "tds", "tcs", "income tax")):
                notes["note_13_st"]["advance_tax_tds"] += asset_val
            elif _has_any(n_low, ("gst", "cgst", "sgst", "igst", "input credit")):
                notes["note_13_st"]["gst_input"] += asset_val
            elif pg_low == "deposits (asset)" or p_low == "deposits (asset)" or _has_any(n_low, ("deposit",)):
                notes["note_13_st"]["security_deposits"] += asset_val
            else:
                notes["note_13_st"]["other_loans_advances"] += asset_val
            return "note_13_st"

        # --- Other Current Liabilities -> Note 10 / Note 18 ---
        if pg_low == "current liabilities" or p_low == "current liabilities":
            if closing >= 0:
                notes["note_10"]["other_payables"] += closing
                return "note_10"
            notes["note_18"]["other_current_assets"] += abs(closing)
            return "note_18"

        # --- Other Current Assets / Misc. Expenses (ASSET) -> Note 18 ---
        if pg_low in ("current assets", "misc. expenses (asset)") or p_low in ("current assets", "misc. expenses (asset)"):
            notes["note_18"]["other_current_assets"] += -closing
            return "note_18"

        # --- Branch / Divisions & Suspense A/c -> Note 10 (Cr >= 0) / Note 18 (Dr < 0) ---
        if pg_low in ("branch / divisions", "suspense a/c") or p_low in ("branch / divisions", "suspense a/c"):
            if closing >= 0:
                notes["note_10"]["other_payables"] += closing
                return "note_10"
            notes["note_18"]["other_current_assets"] += abs(closing)
            return "note_18"

        # --- Sales Accounts / Direct Incomes -> Note 19 ---
        if pg_low in ("sales accounts", "direct incomes") or p_low in ("sales accounts", "direct incomes"):
            inc_val = period_net  # Cr positive
            if _has_any(n_low, ("service", "services", "consultancy", "commission", "job work", "labour", "professional", "fee", "fees")) or pg_low == "direct incomes":
                if _has_any(n_low, ("service", "services", "consultancy", "job work", "professional", "fee", "fees")):
                    notes["note_19"]["sale_of_services"] += inc_val
                elif pg_low == "sales accounts":
                    notes["note_19"]["sale_of_products"] += inc_val
                else:
                    notes["note_19"]["other_operating"] += inc_val
            else:
                notes["note_19"]["sale_of_products"] += inc_val
            return "note_19"

        # --- Indirect Incomes -> Note 20 ---
        if pg_low == "indirect incomes" or p_low == "indirect incomes":
            inc_val = period_net
            if _has_any(n_low, ("interest",)):
                notes["note_20"]["interest_income"] += inc_val
            elif _has_any(n_low, ("dividend",)):
                notes["note_20"]["dividend_income"] += inc_val
            elif _has_any(n_low, ("gain on sale", "profit on sale")) and _has_any(n_low, ("investment", "shares", "mutual fund")):
                notes["note_20"]["gain_on_investments"] += inc_val
            else:
                notes["note_20"]["other_non_operating"] += inc_val
            return "note_20"

        # --- Purchase Accounts -> Note 21 ---
        if pg_low == "purchase accounts" or p_low == "purchase accounts":
            notes["note_21"]["purchases"] += -period_net  # Dr positive
            return "note_21"

        # --- Direct Expenses / Indirect Expenses -> Notes 22-25 ---
        if pg_low in ("direct expenses", "indirect expenses") or p_low in ("direct expenses", "indirect expenses"):
            exp_val = -period_net  # Dr positive
            note_key, sub_key = self._classify_expense_note(name, parent, primary)
            notes[note_key][sub_key] += exp_val
            return note_key

        return "unmapped"

    def _map_single_period(
        self,
        ledgers: List[Dict[str, Any]],
        groups: List[Dict[str, Any]],
        custom_ledger_map: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Maps a single FY's ledgers and groups into ICAI NCE Notes 3-25 + BS + P&L."""
        notes: Dict[str, Any] = {
            "note_3": {"owners": [], "total": 0.0},
            "note_4": {"capital_reserve": 0.0, "revaluation_reserve": 0.0, "other_reserve": 0.0, "opening_pnl": 0.0, "period_net_profit": 0.0, "undistributed_surplus": 0.0, "total": 0.0},
            "note_5_lt": {"secured_bank": 0.0, "secured_other": 0.0, "unsecured_bank": 0.0, "unsecured_other": 0.0, "total": 0.0},
            "note_5_st": {"secured_bank_od": 0.0, "secured_other": 0.0, "unsecured_bank": 0.0, "unsecured_other": 0.0, "total": 0.0},
            "note_6": {"dtl": 0.0, "dta": 0.0, "net": 0.0},
            "note_7": {"advance_from_customers": 0.0, "others": 0.0, "total": 0.0},
            "note_8_lt": {"gratuity": 0.0, "leave_encashment": 0.0, "other": 0.0, "total": 0.0},
            "note_8_st": {"gratuity": 0.0, "leave_encashment": 0.0, "income_tax": 0.0, "other": 0.0, "total": 0.0},
            "note_9": {"msme": 0.0, "others": 0.0, "total": 0.0},
            "note_10": {"gst_payable": 0.0, "tds_payable": 0.0, "customer_advances": 0.0, "other_payables": 0.0, "total": 0.0},
            "note_11": {
                "tangible": {"freehold_land": 0.0, "buildings": 0.0, "plant_equipment": 0.0, "office_equipment": 0.0, "furniture_fixtures": 0.0, "vehicles": 0.0, "others": 0.0, "total": 0.0},
                "intangible": {"goodwill": 0.0, "brands_trademarks": 0.0, "computer_software": 0.0, "copyrights_patents": 0.0, "license_franchise": 0.0, "others": 0.0, "total": 0.0},
                "cwip": 0.0,
                "intangible_under_dev": 0.0,
            },
            "note_12_nc": {"other_non_current": 0.0, "total": 0.0},
            "note_12_c": {"other_current": 0.0, "total": 0.0},
            "note_13_lt": {"security_deposits": 0.0, "other_loans_advances": 0.0, "total": 0.0},
            "note_13_st": {"supplier_advances": 0.0, "prepaid_expenses": 0.0, "advance_tax_tds": 0.0, "gst_input": 0.0, "security_deposits": 0.0, "other_loans_advances": 0.0, "total": 0.0},
            "note_14": {"security_deposits": 0.0, "prepaid_expenses": 0.0, "others": 0.0, "total": 0.0},
            "note_15": {"stock_in_trade": 0.0, "opening_stock": 0.0, "closing_stock": 0.0, "total": 0.0},
            "note_16": {"less_6m": 0.0, "more_6m": 0.0, "total": 0.0},
            "note_17": {"bank_balances": 0.0, "cc_debit": 0.0, "cash_on_hand": 0.0, "fd_short": 0.0, "total": 0.0},
            "note_18": {"other_current_assets": 0.0, "total": 0.0},
            "note_19": {"sale_of_products": 0.0, "sale_of_services": 0.0, "other_operating": 0.0, "total": 0.0},
            "note_20": {"interest_income": 0.0, "dividend_income": 0.0, "gain_on_investments": 0.0, "other_non_operating": 0.0, "total": 0.0},
            "note_21": {"purchases": 0.0, "opening_stock": 0.0, "closing_stock": 0.0, "changes_in_inventories": 0.0, "total_cogs": 0.0},
            "note_22": {"salaries_wages": 0.0, "pf_and_funds": 0.0, "gratuity": 0.0, "staff_welfare": 0.0, "total": 0.0},
            "note_23": {"interest_bank": 0.0, "interest_lease": 0.0, "interest_partners": 0.0, "other_borrowing": 0.0, "total": 0.0},
            "note_24": {"tangible": 0.0, "intangible": 0.0, "total": 0.0},
            "note_25": {
                "stores_spares": 0.0, "power_fuel": 0.0, "rent": 0.0, "repairs_building": 0.0,
                "repairs_machinery": 0.0, "insurance": 0.0, "rates_taxes": 0.0, "labour_charges": 0.0,
                "travelling": 0.0, "auditor_remuneration": 0.0, "printing_stationery": 0.0, "communication": 0.0,
                "legal_professional": 0.0, "advertisement": 0.0, "business_promotion": 0.0, "commission": 0.0,
                "clearing_forwarding": 0.0, "doubtful_debts": 0.0, "misc": 0.0, "total": 0.0,
            },
        }

        unmapped: List[Dict[str, Any]] = []
        mapped_ledgers: List[Dict[str, Any]] = []
        custom_norm: Dict[str, str] = {}
        if custom_ledger_map:
            for k, v in custom_ledger_map.items():
                if k and v:
                    custom_norm[_norm(str(k))] = str(v).strip()

        # 1. Extract Stock-in-Hand from Group collection (Opening & Closing Stock)
        for g in groups:
            g_name = _norm(g["name"])
            if g_name == "stock-in-hand":
                # Debit = negative in Tally sign convention, so asset = -val
                op_stock = round(-g["opening"], 2)
                cl_stock = round(-g["closing"], 2)
                notes["note_15"]["opening_stock"] += op_stock
                notes["note_15"]["closing_stock"] += cl_stock
                notes["note_15"]["stock_in_trade"] += cl_stock
                notes["note_21"]["opening_stock"] += op_stock
                notes["note_21"]["closing_stock"] += cl_stock

        # 2. Map every non-zero Ledger
        for ldg in ledgers:
            name = ldg["name"]
            parent = ldg["parent"]
            primary = ldg["primary_group"]
            n_low = _norm(name)
            p_low = _norm(parent)
            pg_low = _norm(primary)
            opening = ldg["opening"]
            closing = ldg["closing"]

            # Skip zero-balance ledgers with no movement
            if abs(closing) < 1e-6 and abs(opening) < 1e-6 and abs(ldg["debit_totals"]) < 1e-6 and abs(ldg["credit_totals"]) < 1e-6:
                continue

            # Exclude Stock-in-Hand ledgers to avoid double-counting Group Stock-in-Hand
            if pg_low == "stock-in-hand" or p_low == "stock-in-hand":
                continue

            # Profit & Loss A/c ledger: only take OpeningBalance into Note 4 (avoid double-counting current period)
            if n_low in ("profit & loss a/c", "profit and loss a/c", "profit & loss"):
                notes["note_4"]["opening_pnl"] += opening
                mapped_ledgers.append({
                    "ledger_name": name,
                    "parent": parent,
                    "primary_group": primary,
                    "is_revenue": ldg["is_revenue"],
                    "opening": round(opening, 2),
                    "closing": round(closing, 2),
                    "mapped_note": "note_4",
                    "mapped_label": NCE_HEAD_LABELS["note_4"],
                })
                continue

            override_head = custom_norm.get(n_low)
            if override_head and override_head != "auto":
                mapped_note = self._apply_custom_head(notes, override_head, ldg)
            else:
                mapped_note = self._classify_and_apply_ledger(notes, ldg)

            if mapped_note == "unmapped":
                unmapped.append({
                    "name": name,
                    "parent": parent,
                    "primary_group": primary,
                    "opening": round(opening, 2),
                    "closing": round(closing, 2),
                })

            mapped_ledgers.append({
                "ledger_name": name,
                "parent": parent,
                "primary_group": primary,
                "is_revenue": ldg["is_revenue"],
                "opening": round(opening, 2),
                "closing": round(closing, 2),
                "mapped_note": mapped_note,
                "mapped_label": NCE_HEAD_LABELS.get(mapped_note, "Unmapped"),
            })

        # 3. Compute Totals & Statement of P&L
        notes["note_3"]["total"] = round(sum(o["closing"] for o in notes["note_3"]["owners"]), 2)
        if not notes["note_3"]["owners"]:
            notes["note_3"]["total"] = round(notes["note_3"]["total"], 2)

        notes["note_19"]["total"] = round(
            notes["note_19"]["sale_of_products"] + notes["note_19"]["sale_of_services"] + notes["note_19"]["other_operating"], 2
        )
        notes["note_20"]["total"] = round(
            notes["note_20"]["interest_income"] + notes["note_20"]["dividend_income"]
            + notes["note_20"]["gain_on_investments"] + notes["note_20"]["other_non_operating"], 2
        )
        notes["note_21"]["changes_in_inventories"] = round(
            notes["note_21"]["opening_stock"] - notes["note_21"]["closing_stock"], 2
        )
        notes["note_21"]["total_cogs"] = round(
            notes["note_21"]["purchases"] + notes["note_21"]["changes_in_inventories"], 2
        )
        notes["note_22"]["total"] = round(
            notes["note_22"]["salaries_wages"] + notes["note_22"]["pf_and_funds"]
            + notes["note_22"]["gratuity"] + notes["note_22"]["staff_welfare"], 2
        )
        notes["note_23"]["total"] = round(
            notes["note_23"]["interest_bank"] + notes["note_23"]["interest_lease"]
            + notes["note_23"]["interest_partners"] + notes["note_23"]["other_borrowing"], 2
        )
        notes["note_24"]["total"] = round(
            notes["note_24"]["tangible"] + notes["note_24"]["intangible"], 2
        )
        notes["note_25"]["total"] = round(
            sum(v for k, v in notes["note_25"].items() if k != "total"), 2
        )

        total_income = round(notes["note_19"]["total"] + notes["note_20"]["total"], 2)
        total_expenses = round(
            notes["note_21"]["total_cogs"]
            + notes["note_22"]["total"]
            + notes["note_23"]["total"]
            + notes["note_24"]["total"]
            + notes["note_25"]["total"],
            2,
        )
        period_net_profit = round(total_income - total_expenses, 2)

        # Note 4 Reserves & Surplus (Opening P&L + Period Net Profit)
        notes["note_4"]["period_net_profit"] = period_net_profit
        notes["note_4"]["undistributed_surplus"] = round(notes["note_4"]["opening_pnl"] + period_net_profit, 2)
        notes["note_4"]["total"] = round(
            notes["note_4"]["capital_reserve"]
            + notes["note_4"]["revaluation_reserve"]
            + notes["note_4"]["other_reserve"]
            + notes["note_4"]["undistributed_surplus"],
            2,
        )

        notes["note_5_lt"]["total"] = round(
            notes["note_5_lt"]["secured_bank"] + notes["note_5_lt"]["secured_other"]
            + notes["note_5_lt"]["unsecured_bank"] + notes["note_5_lt"]["unsecured_other"], 2
        )
        notes["note_5_st"]["total"] = round(
            notes["note_5_st"]["secured_bank_od"] + notes["note_5_st"]["secured_other"]
            + notes["note_5_st"]["unsecured_bank"] + notes["note_5_st"]["unsecured_other"], 2
        )
        notes["note_6"]["net"] = round(notes["note_6"]["dtl"] - notes["note_6"]["dta"], 2)
        notes["note_7"]["total"] = round(notes["note_7"]["advance_from_customers"] + notes["note_7"]["others"], 2)
        notes["note_8_lt"]["total"] = round(
            notes["note_8_lt"]["gratuity"] + notes["note_8_lt"]["leave_encashment"] + notes["note_8_lt"]["other"], 2
        )
        notes["note_8_st"]["total"] = round(
            notes["note_8_st"]["gratuity"] + notes["note_8_st"]["leave_encashment"]
            + notes["note_8_st"]["income_tax"] + notes["note_8_st"]["other"], 2
        )
        notes["note_9"]["total"] = round(notes["note_9"]["msme"] + notes["note_9"]["others"], 2)
        notes["note_10"]["total"] = round(
            notes["note_10"]["gst_payable"] + notes["note_10"]["tds_payable"]
            + notes["note_10"]["customer_advances"] + notes["note_10"]["other_payables"], 2
        )

        notes["note_11"]["tangible"]["total"] = round(
            sum(v for k, v in notes["note_11"]["tangible"].items() if k != "total"), 2
        )
        notes["note_11"]["intangible"]["total"] = round(
            sum(v for k, v in notes["note_11"]["intangible"].items() if k != "total"), 2
        )
        notes["note_12_nc"]["total"] = round(notes["note_12_nc"]["other_non_current"], 2)
        notes["note_12_c"]["total"] = round(notes["note_12_c"]["other_current"], 2)
        notes["note_13_lt"]["total"] = round(
            notes["note_13_lt"]["security_deposits"] + notes["note_13_lt"]["other_loans_advances"], 2
        )
        notes["note_13_st"]["total"] = round(
            notes["note_13_st"]["supplier_advances"] + notes["note_13_st"]["prepaid_expenses"]
            + notes["note_13_st"]["advance_tax_tds"] + notes["note_13_st"]["gst_input"]
            + notes["note_13_st"]["security_deposits"] + notes["note_13_st"]["other_loans_advances"], 2
        )
        notes["note_14"]["total"] = round(
            notes["note_14"]["security_deposits"] + notes["note_14"]["prepaid_expenses"] + notes["note_14"]["others"], 2
        )
        notes["note_15"]["total"] = round(notes["note_15"]["stock_in_trade"], 2)
        notes["note_16"]["total"] = round(notes["note_16"]["less_6m"] + notes["note_16"]["more_6m"], 2)
        notes["note_17"]["total"] = round(
            notes["note_17"]["bank_balances"] + notes["note_17"]["cc_debit"]
            + notes["note_17"]["cash_on_hand"] + notes["note_17"]["fd_short"], 2
        )
        notes["note_18"]["total"] = round(notes["note_18"]["other_current_assets"], 2)

        # Balance Sheet Totals
        owners_funds = round(notes["note_3"]["total"] + notes["note_4"]["total"], 2)
        non_current_liab = round(
            notes["note_5_lt"]["total"] + notes["note_6"]["dtl"] + notes["note_7"]["total"] + notes["note_8_lt"]["total"], 2
        )
        current_liab = round(
            notes["note_5_st"]["total"] + notes["note_9"]["total"] + notes["note_10"]["total"] + notes["note_8_st"]["total"], 2
        )
        total_equity_liab = round(owners_funds + non_current_liab + current_liab, 2)

        non_current_assets = round(
            notes["note_11"]["tangible"]["total"]
            + notes["note_11"]["intangible"]["total"]
            + notes["note_11"]["cwip"]
            + notes["note_11"]["intangible_under_dev"]
            + notes["note_12_nc"]["total"]
            + notes["note_6"]["dta"]
            + notes["note_13_lt"]["total"]
            + notes["note_14"]["total"],
            2,
        )
        current_assets = round(
            notes["note_12_c"]["total"]
            + notes["note_15"]["total"]
            + notes["note_16"]["total"]
            + notes["note_17"]["total"]
            + notes["note_13_st"]["total"]
            + notes["note_18"]["total"],
            2,
        )
        total_assets = round(non_current_assets + current_assets, 2)
        bs_diff = round(total_equity_liab - total_assets, 2)

        return {
            "notes": notes,
            "balance_sheet": {
                "owners_capital": notes["note_3"]["total"],
                "reserves_and_surplus": notes["note_4"]["total"],
                "owners_funds_total": owners_funds,
                "long_term_borrowings": notes["note_5_lt"]["total"],
                "deferred_tax_liabilities": notes["note_6"]["dtl"],
                "other_long_term_liabilities": notes["note_7"]["total"],
                "long_term_provisions": notes["note_8_lt"]["total"],
                "non_current_liabilities_total": non_current_liab,
                "short_term_borrowings": notes["note_5_st"]["total"],
                "trade_payables": notes["note_9"]["total"],
                "other_current_liabilities": notes["note_10"]["total"],
                "short_term_provisions": notes["note_8_st"]["total"],
                "current_liabilities_total": current_liab,
                "total_equity_and_liabilities": total_equity_liab,
                "ppe_tangible": notes["note_11"]["tangible"]["total"],
                "intangible_assets": notes["note_11"]["intangible"]["total"],
                "cwip": notes["note_11"]["cwip"],
                "intangible_under_dev": notes["note_11"]["intangible_under_dev"],
                "non_current_investments": notes["note_12_nc"]["total"],
                "deferred_tax_assets": notes["note_6"]["dta"],
                "long_term_loans_advances": notes["note_13_lt"]["total"],
                "other_non_current_assets": notes["note_14"]["total"],
                "non_current_assets_total": non_current_assets,
                "current_investments": notes["note_12_c"]["total"],
                "inventories": notes["note_15"]["total"],
                "trade_receivables": notes["note_16"]["total"],
                "cash_and_bank": notes["note_17"]["total"],
                "short_term_loans_advances": notes["note_13_st"]["total"],
                "other_current_assets": notes["note_18"]["total"],
                "current_assets_total": current_assets,
                "total_assets": total_assets,
                "difference": bs_diff,
                "is_balanced": abs(bs_diff) <= 0.01,
            },
            "profit_and_loss": {
                "revenue_from_operations": notes["note_19"]["total"],
                "other_income": notes["note_20"]["total"],
                "total_income": total_income,
                "cost_of_goods_sold": notes["note_21"]["total_cogs"],
                "employee_benefits": notes["note_22"]["total"],
                "finance_costs": notes["note_23"]["total"],
                "depreciation": notes["note_24"]["total"],
                "other_expenses": notes["note_25"]["total"],
                "total_expenses": total_expenses,
                "period_net_profit": period_net_profit,
            },
            "unmapped_ledgers": unmapped,
            "mapped_ledgers": mapped_ledgers,
        }

    @staticmethod
    def _merge_ledger_mappings(
        cy_list: List[Dict[str, Any]],
        py_list: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Merges CY and PY mapped ledger lists into a comparative list for Step 2 UI."""
        merged: Dict[str, Dict[str, Any]] = {}
        for item in cy_list:
            key = _norm(item["ledger_name"])
            merged[key] = {
                "ledger_name": item["ledger_name"],
                "parent": item["parent"],
                "primary_group": item["primary_group"],
                "is_revenue": bool(item.get("is_revenue")),
                "cy_closing": round(float(item.get("closing", 0.0)), 2),
                "py_closing": 0.0,
                "mapped_note": item["mapped_note"],
                "mapped_label": item["mapped_label"],
            }
        for item in py_list:
            key = _norm(item["ledger_name"])
            if key in merged:
                merged[key]["py_closing"] = round(float(item.get("closing", 0.0)), 2)
            else:
                merged[key] = {
                    "ledger_name": item["ledger_name"],
                    "parent": item["parent"],
                    "primary_group": item["primary_group"],
                    "is_revenue": bool(item.get("is_revenue")),
                    "cy_closing": 0.0,
                    "py_closing": round(float(item.get("closing", 0.0)), 2),
                    "mapped_note": item["mapped_note"],
                    "mapped_label": item["mapped_label"],
                }
        rows = list(merged.values())
        rows.sort(key=lambda r: (0 if r["mapped_note"] == "unmapped" else 1, r["ledger_name"].lower()))
        return rows

    @staticmethod
    def _build_reconciliation_check(
        cy_bs: Dict[str, Any],
        py_bs: Dict[str, Any],
        cy_unmapped_count: int = 0,
        py_unmapped_count: int = 0,
    ) -> Dict[str, Any]:
        return {
            "cy_balanced": cy_bs["is_balanced"],
            "cy_difference": cy_bs["difference"],
            "cy_total_equity_liabilities": cy_bs["total_equity_and_liabilities"],
            "cy_total_assets": cy_bs["total_assets"],
            "cy_unmapped_count": cy_unmapped_count,
            "py_balanced": py_bs["is_balanced"],
            "py_difference": py_bs["difference"],
            "py_total_equity_liabilities": py_bs["total_equity_and_liabilities"],
            "py_total_assets": py_bs["total_assets"],
            "py_unmapped_count": py_unmapped_count,
        }

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def fetch_comparative_financials(
        self,
        cy_company: str,
        cy_from: str,
        cy_to: str,
        py_company: Optional[str] = None,
        py_from: Optional[str] = None,
        py_to: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Fetches CY and PY ledgers & groups from Tally, maps them into ICAI NCE format,
        checks Balance Sheet reconciliation, and returns structured comparative JSON.
        """
        cy_from_tally = _normalize_date_to_tally(cy_from)
        cy_to_tally = _normalize_date_to_tally(cy_to)
        py_comp = py_company or cy_company
        py_from_tally = _normalize_date_to_tally(py_from) if py_from else _shift_year(cy_from_tally, -1)
        py_to_tally = _normalize_date_to_tally(py_to) if py_to else _shift_year(cy_to_tally, -1)

        cy_ledgers, cy_groups = self._fetch_period_raw(cy_company, cy_from_tally, cy_to_tally)
        cy_mapped = self._map_single_period(cy_ledgers, cy_groups)

        py_ledgers, py_groups = self._fetch_period_raw(py_comp, py_from_tally, py_to_tally)
        py_mapped = self._map_single_period(py_ledgers, py_groups)

        cy_bs = cy_mapped["balance_sheet"]
        py_bs = py_mapped["balance_sheet"]
        ledger_mappings = self._merge_ledger_mappings(cy_mapped["mapped_ledgers"], py_mapped["mapped_ledgers"])

        return {
            "ok": True,
            "entity_name": cy_company,
            "cy_label": _format_display_date(cy_to_tally),
            "py_label": _format_display_date(py_to_tally),
            "cy_period": {"company": cy_company, "from": cy_from_tally, "to": cy_to_tally},
            "py_period": {"company": py_comp, "from": py_from_tally, "to": py_to_tally},
            "balance_sheet": {"cy": cy_bs, "py": py_bs},
            "profit_and_loss": {"cy": cy_mapped["profit_and_loss"], "py": py_mapped["profit_and_loss"]},
            "notes": {"cy": cy_mapped["notes"], "py": py_mapped["notes"]},
            "unmapped_ledgers": {
                "cy": cy_mapped["unmapped_ledgers"],
                "py": cy_mapped["unmapped_ledgers"],
            },
            "ledger_mappings": ledger_mappings,
            "available_heads": AVAILABLE_NCE_HEADS,
            "reconciliation_check": self._build_reconciliation_check(
                cy_bs, py_bs, len(cy_mapped["unmapped_ledgers"]), len(py_mapped["unmapped_ledgers"])
            ),
            "_raw_periods": {
                "cy_ledgers": cy_ledgers,
                "cy_groups": cy_groups,
                "py_ledgers": py_ledgers,
                "py_groups": py_groups,
            },
        }

    def apply_ledger_remapping(
        self,
        raw_payload: Dict[str, Any],
        custom_ledger_map: Any,
    ) -> Dict[str, Any]:
        """
        Applies user ledger-to-NCE head overrides onto `raw_payload` and recomputes
        Notes 3-25, Statement of P&L, Balance Sheet, and Reconciliation Check.
        `custom_ledger_map` may be a dict {ledger_name: note_id} or a list of
        {ledger_name, mapped_note} dicts.
        """
        out = copy.deepcopy(raw_payload)
        map_dict: Dict[str, str] = {}
        if isinstance(custom_ledger_map, dict):
            for k, v in custom_ledger_map.items():
                if k and v:
                    map_dict[str(k)] = str(v)
        elif isinstance(custom_ledger_map, list):
            for item in custom_ledger_map:
                if isinstance(item, dict) and item.get("ledger_name") and item.get("mapped_note"):
                    map_dict[str(item["ledger_name"])] = str(item["mapped_note"])

        raw_periods = out.get("_raw_periods")
        if not raw_periods:
            return out

        cy_mapped = self._map_single_period(
            raw_periods.get("cy_ledgers", []),
            raw_periods.get("cy_groups", []),
            custom_ledger_map=map_dict,
        )
        py_mapped = self._map_single_period(
            raw_periods.get("py_ledgers", []),
            raw_periods.get("py_groups", []),
            custom_ledger_map=map_dict,
        )
        cy_bs = cy_mapped["balance_sheet"]
        py_bs = py_mapped["balance_sheet"]

        out["balance_sheet"] = {"cy": cy_bs, "py": py_bs}
        out["profit_and_loss"] = {"cy": cy_mapped["profit_and_loss"], "py": py_mapped["profit_and_loss"]}
        out["notes"] = {"cy": cy_mapped["notes"], "py": py_mapped["notes"]}
        out["unmapped_ledgers"] = {
            "cy": cy_mapped["unmapped_ledgers"],
            "py": cy_mapped["unmapped_ledgers"],
        }
        out["ledger_mappings"] = self._merge_ledger_mappings(cy_mapped["mapped_ledgers"], py_mapped["mapped_ledgers"])
        out["reconciliation_check"] = self._build_reconciliation_check(
            cy_bs, py_bs, len(cy_mapped["unmapped_ledgers"]), len(py_mapped["unmapped_ledgers"])
        )
        return out

    # ------------------------------------------------------------------
    # Excel Generation (Formula-Safe)
    # ------------------------------------------------------------------
    @staticmethod
    def _set_cell_safe(ws: Any, coord: str, value: Any) -> None:
        """Writes `value` to `coord` ONLY if the existing cell is not a formula."""
        cell = ws[coord]
        if isinstance(cell.value, str) and cell.value.startswith("="):
            return
        cell.value = value

    def generate_nce_workbook(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        Loads templates/NCE formats.xlsx, populates entity metadata and all CY/PY
        leaf input cells across Balance Sheet, Statement of P&L, and Notes 1-25
        without overwriting any Excel formulas, and saves to exports_dir.
        """
        if not self.template_path.exists():
            raise FileNotFoundError(f"NCE template not found at {self.template_path}")

        wb = openpyxl.load_workbook(self.template_path, data_only=False)

        entity_name = payload.get("entity_name") or "Non-Corporate Entity"
        cy_label = payload.get("cy_label") or "31 March 20XX"
        py_label = payload.get("py_label") or "31 March 20XX"
        notes_cy = payload.get("notes", {}).get("cy", {})
        notes_py = payload.get("notes", {}).get("py", {})

        # 1. Balance Sheet headers & missing Trade Payables link
        ws_bs = wb["Balance Sheet"]
        self._set_cell_safe(ws_bs, "A1", entity_name)
        self._set_cell_safe(ws_bs, "A2", f"Balance Sheet as at {cy_label}")
        self._set_cell_safe(ws_bs, "D4", cy_label)
        self._set_cell_safe(ws_bs, "F4", py_label)
        # Template row 18 (Trade payables) has blank C18/D18/F18; link to Note 9 so D21=SUM(D17:D20) includes it
        if ws_bs["C18"].value is None:
            ws_bs["C18"].value = 9
        if ws_bs["D18"].value is None:
            ws_bs["D18"].value = "='Notes to BS 7 to 10'!F26"
        if ws_bs["F18"].value is None:
            ws_bs["F18"].value = "='Notes to BS 7 to 10'!H26"

        # 2. Statement of P&L header
        ws_pl = wb["Statement of P&L"]
        self._set_cell_safe(ws_pl, "A2", f"Statement of Profit and Loss for the year ended {cy_label}")

        # 3. Note 1 to 3 (Owners' Capital Account)
        ws_1_3 = wb["Note 1 to 3"]
        self._set_cell_safe(ws_1_3, "A2", entity_name)
        self._set_cell_safe(ws_1_3, "A3", f"Notes forming part of the Financial Statements for the year ended {cy_label}")
        n3_cy = notes_cy.get("note_3", {})
        n3_py = notes_py.get("note_3", {})
        owners_cy = n3_cy.get("owners", [])
        if owners_cy:
            # Template has 4 owner rows (13..16); put first 3 individually, aggregate remainder into row 16
            for idx in range(min(4, len(owners_cy))):
                r = 13 + idx
                if idx == 3 and len(owners_cy) > 4:
                    rem = owners_cy[3:]
                    self._set_cell_safe(ws_1_3, f"B{r}", "Other Partners / Owners")
                    self._set_cell_safe(ws_1_3, f"D{r}", round(sum(o.get("opening", 0.0) for o in rem), 2))
                    self._set_cell_safe(ws_1_3, f"E{r}", round(sum(o.get("introduced", 0.0) for o in rem), 2))
                    self._set_cell_safe(ws_1_3, f"H{r}", round(sum(o.get("withdrawals", 0.0) for o in rem), 2))
                else:
                    o = owners_cy[idx]
                    self._set_cell_safe(ws_1_3, f"B{r}", o.get("name", f"Owner {idx+1}"))
                    self._set_cell_safe(ws_1_3, f"D{r}", round(o.get("opening", 0.0), 2))
                    self._set_cell_safe(ws_1_3, f"E{r}", round(o.get("introduced", 0.0), 2))
                    self._set_cell_safe(ws_1_3, f"H{r}", round(o.get("withdrawals", 0.0), 2))
        self._set_cell_safe(ws_1_3, "D18", round(n3_py.get("total", 0.0), 2))

        # 4. Notes to BS 4 to 6
        ws_4_6 = wb["Notes to BS 4 to 6"]
        self._set_cell_safe(ws_4_6, "A2", entity_name)
        self._set_cell_safe(ws_4_6, "A3", f"Notes forming part of the Financial Statements for the year ended {cy_label}")
        n4_cy, n4_py = notes_cy.get("note_4", {}), notes_py.get("note_4", {})
        self._set_cell_safe(ws_4_6, "G8", round(n4_cy.get("capital_reserve", 0.0), 2))
        self._set_cell_safe(ws_4_6, "G9", round(n4_cy.get("revaluation_reserve", 0.0), 2))
        self._set_cell_safe(ws_4_6, "G10", round(n4_cy.get("other_reserve", 0.0), 2))
        self._set_cell_safe(ws_4_6, "G11", round(n4_cy.get("undistributed_surplus", 0.0), 2))
        self._set_cell_safe(ws_4_6, "I8", round(n4_py.get("capital_reserve", 0.0), 2))
        self._set_cell_safe(ws_4_6, "I9", round(n4_py.get("revaluation_reserve", 0.0), 2))
        self._set_cell_safe(ws_4_6, "I10", round(n4_py.get("other_reserve", 0.0), 2))
        self._set_cell_safe(ws_4_6, "I11", round(n4_py.get("undistributed_surplus", 0.0), 2))

        # Note 5 Borrowings (LT: G/I, ST: J/K)
        n5lt_cy, n5lt_py = notes_cy.get("note_5_lt", {}), notes_py.get("note_5_lt", {})
        n5st_cy, n5st_py = notes_cy.get("note_5_st", {}), notes_py.get("note_5_st", {})
        self._set_cell_safe(ws_4_6, "G19", round(n5lt_cy.get("secured_bank", 0.0), 2))
        self._set_cell_safe(ws_4_6, "G29", round(n5lt_cy.get("secured_other", 0.0), 2))
        self._set_cell_safe(ws_4_6, "G34", round(n5lt_cy.get("unsecured_bank", 0.0), 2))
        self._set_cell_safe(ws_4_6, "G44", round(n5lt_cy.get("unsecured_other", 0.0), 2))
        self._set_cell_safe(ws_4_6, "I19", round(n5lt_py.get("secured_bank", 0.0), 2))
        self._set_cell_safe(ws_4_6, "I29", round(n5lt_py.get("secured_other", 0.0), 2))
        self._set_cell_safe(ws_4_6, "I34", round(n5lt_py.get("unsecured_bank", 0.0), 2))
        self._set_cell_safe(ws_4_6, "I44", round(n5lt_py.get("unsecured_other", 0.0), 2))

        self._set_cell_safe(ws_4_6, "J23", round(n5st_cy.get("secured_bank_od", 0.0), 2))
        self._set_cell_safe(ws_4_6, "J29", round(n5st_cy.get("secured_other", 0.0), 2))
        self._set_cell_safe(ws_4_6, "J38", round(n5st_cy.get("unsecured_bank", 0.0), 2))
        self._set_cell_safe(ws_4_6, "J44", round(n5st_cy.get("unsecured_other", 0.0), 2))
        self._set_cell_safe(ws_4_6, "K23", round(n5st_py.get("secured_bank_od", 0.0), 2))
        self._set_cell_safe(ws_4_6, "K29", round(n5st_py.get("secured_other", 0.0), 2))
        self._set_cell_safe(ws_4_6, "K38", round(n5st_py.get("unsecured_bank", 0.0), 2))
        self._set_cell_safe(ws_4_6, "K44", round(n5st_py.get("unsecured_other", 0.0), 2))

        # 5. Notes to BS 7 to 10
        ws_7_10 = wb["Notes to BS 7 to 10"]
        self._set_cell_safe(ws_7_10, "A3", f"Notes forming part of the Financial Statements for the year ended {cy_label}")
        n7_cy, n7_py = notes_cy.get("note_7", {}), notes_py.get("note_7", {})
        self._set_cell_safe(ws_7_10, "F7", round(n7_cy.get("advance_from_customers", 0.0), 2))
        self._set_cell_safe(ws_7_10, "F8", round(n7_cy.get("others", 0.0), 2))
        self._set_cell_safe(ws_7_10, "H7", round(n7_py.get("advance_from_customers", 0.0), 2))
        self._set_cell_safe(ws_7_10, "H8", round(n7_py.get("others", 0.0), 2))

        n8lt_cy, n8lt_py = notes_cy.get("note_8_lt", {}), notes_py.get("note_8_lt", {})
        n8st_cy, n8st_py = notes_cy.get("note_8_st", {}), notes_py.get("note_8_st", {})
        self._set_cell_safe(ws_7_10, "C14", round(n8lt_cy.get("gratuity", 0.0), 2))
        self._set_cell_safe(ws_7_10, "C15", round(n8lt_cy.get("leave_encashment", 0.0), 2))
        self._set_cell_safe(ws_7_10, "C20", round(n8lt_cy.get("other", 0.0), 2))
        self._set_cell_safe(ws_7_10, "E14", round(n8lt_py.get("gratuity", 0.0), 2))
        self._set_cell_safe(ws_7_10, "E15", round(n8lt_py.get("leave_encashment", 0.0), 2))
        self._set_cell_safe(ws_7_10, "E20", round(n8lt_py.get("other", 0.0), 2))

        self._set_cell_safe(ws_7_10, "F14", round(n8st_cy.get("gratuity", 0.0), 2))
        self._set_cell_safe(ws_7_10, "F15", round(n8st_cy.get("leave_encashment", 0.0), 2))
        self._set_cell_safe(ws_7_10, "F19", round(n8st_cy.get("income_tax", 0.0), 2))
        self._set_cell_safe(ws_7_10, "F20", round(n8st_cy.get("other", 0.0), 2))
        self._set_cell_safe(ws_7_10, "H14", round(n8st_py.get("gratuity", 0.0), 2))
        self._set_cell_safe(ws_7_10, "H15", round(n8st_py.get("leave_encashment", 0.0), 2))
        self._set_cell_safe(ws_7_10, "H19", round(n8st_py.get("income_tax", 0.0), 2))
        self._set_cell_safe(ws_7_10, "H20", round(n8st_py.get("other", 0.0), 2))

        n9_cy, n9_py = notes_cy.get("note_9", {}), notes_py.get("note_9", {})
        self._set_cell_safe(ws_7_10, "F24", round(n9_cy.get("msme", 0.0), 2))
        self._set_cell_safe(ws_7_10, "F25", round(n9_cy.get("others", 0.0), 2))
        self._set_cell_safe(ws_7_10, "H24", round(n9_py.get("msme", 0.0), 2))
        self._set_cell_safe(ws_7_10, "H25", round(n9_py.get("others", 0.0), 2))

        n10_cy, n10_py = notes_cy.get("note_10", {}), notes_py.get("note_10", {})
        self._set_cell_safe(ws_7_10, "F43", round(n10_cy.get("customer_advances", 0.0), 2))
        self._set_cell_safe(ws_7_10, "F45", round(n10_cy.get("gst_payable", 0.0), 2))
        self._set_cell_safe(ws_7_10, "F46", round(n10_cy.get("tds_payable", 0.0), 2))
        self._set_cell_safe(ws_7_10, "F47", round(n10_cy.get("other_payables", 0.0), 2))
        self._set_cell_safe(ws_7_10, "H43", round(n10_py.get("customer_advances", 0.0), 2))
        self._set_cell_safe(ws_7_10, "H45", round(n10_py.get("gst_payable", 0.0), 2))
        self._set_cell_safe(ws_7_10, "H46", round(n10_py.get("tds_payable", 0.0), 2))
        self._set_cell_safe(ws_7_10, "H47", round(n10_py.get("other_payables", 0.0), 2))

        # 6. Notes to BS 11 (PPE & Intangible Assets)
        ws_11 = wb["Notes to BS 11"]
        self._set_cell_safe(ws_11, "A2", entity_name)
        self._set_cell_safe(ws_11, "A3", f"Notes forming part of the Financial Statements for the year ended {cy_label}")
        n11_cy, n11_py = notes_cy.get("note_11", {}), notes_py.get("note_11", {})
        t_cy, t_py = n11_cy.get("tangible", {}), n11_py.get("tangible", {})
        t_cols = [
            ("C", "freehold_land"),
            ("D", "buildings"),
            ("E", "plant_equipment"),
            ("F", "office_equipment"),
            ("G", "furniture_fixtures"),
            ("H", "vehicles"),
            ("I", "others"),
            ("J", "total"),
        ]
        for col, key in t_cols:
            self._set_cell_safe(ws_11, f"{col}28", round(t_cy.get(key, 0.0), 2))
            self._set_cell_safe(ws_11, f"{col}27", round(t_py.get(key, 0.0), 2))

        i_cy, i_py = n11_cy.get("intangible", {}), n11_py.get("intangible", {})
        i_cols = [
            ("C", "goodwill"),
            ("D", "brands_trademarks"),
            ("E", "computer_software"),
            ("H", "copyrights_patents"),
            ("J", "license_franchise"),
            ("K", "others"),
            ("L", "total"),
        ]
        for col, key in i_cols:
            self._set_cell_safe(ws_11, f"{col}54", round(i_cy.get(key, 0.0), 2))
            self._set_cell_safe(ws_11, f"{col}53", round(i_py.get(key, 0.0), 2))

        self._set_cell_safe(ws_11, "D59", round(n11_cy.get("cwip", 0.0), 2))
        self._set_cell_safe(ws_11, "E59", round(n11_py.get("cwip", 0.0), 2))
        self._set_cell_safe(ws_11, "K59", round(n11_cy.get("intangible_under_dev", 0.0), 2))
        self._set_cell_safe(ws_11, "L59", round(n11_py.get("intangible_under_dev", 0.0), 2))

        # 7. Notes to BS 12 to 18
        ws_12_18 = wb["Notes to BS 12 to 18"]
        self._set_cell_safe(ws_12_18, "A2", entity_name)
        self._set_cell_safe(ws_12_18, "A3", f"Notes forming part of the Financial Statements for the year ended {cy_label}")
        self._set_cell_safe(ws_12_18, "I131", cy_label)
        self._set_cell_safe(ws_12_18, "J131", py_label)
        self._set_cell_safe(ws_12_18, "I158", cy_label)
        self._set_cell_safe(ws_12_18, "J158", py_label)
        self._set_cell_safe(ws_12_18, "I177", cy_label)
        self._set_cell_safe(ws_12_18, "J177", py_label)

        # Note 12 Investments
        n12nc_cy, n12nc_py = notes_cy.get("note_12_nc", {}), notes_py.get("note_12_nc", {})
        n12c_cy, n12c_py = notes_cy.get("note_12_c", {}), notes_py.get("note_12_c", {})
        self._set_cell_safe(ws_12_18, "G34", round(n12nc_cy.get("other_non_current", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J34", round(n12nc_py.get("other_non_current", 0.0), 2))
        self._set_cell_safe(ws_12_18, "G60", round(n12c_cy.get("other_current", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J60", round(n12c_py.get("other_current", 0.0), 2))

        # Note 13 Loans & Advances (LT: F/G, ST: I/J)
        n13lt_cy, n13lt_py = notes_cy.get("note_13_lt", {}), notes_py.get("note_13_lt", {})
        n13st_cy, n13st_py = notes_cy.get("note_13_st", {}), notes_py.get("note_13_st", {})
        self._set_cell_safe(ws_12_18, "F118", round(n13lt_cy.get("security_deposits", 0.0), 2))
        self._set_cell_safe(ws_12_18, "F111", round(n13lt_cy.get("other_loans_advances", 0.0), 2))
        self._set_cell_safe(ws_12_18, "G118", round(n13lt_py.get("security_deposits", 0.0), 2))
        self._set_cell_safe(ws_12_18, "G111", round(n13lt_py.get("other_loans_advances", 0.0), 2))

        self._set_cell_safe(
            ws_12_18,
            "I111",
            round(n13st_cy.get("supplier_advances", 0.0) + n13st_cy.get("other_loans_advances", 0.0), 2),
        )
        self._set_cell_safe(ws_12_18, "I112", round(n13st_cy.get("prepaid_expenses", 0.0), 2))
        self._set_cell_safe(ws_12_18, "I113", round(n13st_cy.get("advance_tax_tds", 0.0), 2))
        self._set_cell_safe(ws_12_18, "I117", round(n13st_cy.get("gst_input", 0.0), 2))
        self._set_cell_safe(ws_12_18, "I118", round(n13st_cy.get("security_deposits", 0.0), 2))

        self._set_cell_safe(
            ws_12_18,
            "J111",
            round(n13st_py.get("supplier_advances", 0.0) + n13st_py.get("other_loans_advances", 0.0), 2),
        )
        self._set_cell_safe(ws_12_18, "J112", round(n13st_py.get("prepaid_expenses", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J113", round(n13st_py.get("advance_tax_tds", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J117", round(n13st_py.get("gst_input", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J118", round(n13st_py.get("security_deposits", 0.0), 2))

        # Note 14 Other Non-Current Assets
        n14_cy, n14_py = notes_cy.get("note_14", {}), notes_py.get("note_14", {})
        self._set_cell_safe(ws_12_18, "I126", round(n14_cy.get("security_deposits", 0.0), 2))
        self._set_cell_safe(ws_12_18, "I127", round(n14_cy.get("prepaid_expenses", 0.0), 2))
        self._set_cell_safe(ws_12_18, "I128", round(n14_cy.get("others", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J126", round(n14_py.get("security_deposits", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J127", round(n14_py.get("prepaid_expenses", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J128", round(n14_py.get("others", 0.0), 2))

        # Note 15 Inventories
        n15_cy, n15_py = notes_cy.get("note_15", {}), notes_py.get("note_15", {})
        self._set_cell_safe(ws_12_18, "I135", round(n15_cy.get("stock_in_trade", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J135", round(n15_py.get("stock_in_trade", 0.0), 2))

        # Note 16 Trade Receivables
        n16_cy, n16_py = notes_cy.get("note_16", {}), notes_py.get("note_16", {})
        self._set_cell_safe(ws_12_18, "I145", round(n16_cy.get("less_6m", 0.0), 2))
        self._set_cell_safe(ws_12_18, "I151", round(n16_cy.get("more_6m", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J145", round(n16_py.get("less_6m", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J151", round(n16_py.get("more_6m", 0.0), 2))

        # Note 17 Cash & Bank Balances
        n17_cy, n17_py = notes_cy.get("note_17", {}), notes_py.get("note_17", {})
        self._set_cell_safe(ws_12_18, "I160", round(n17_cy.get("bank_balances", 0.0), 2))
        self._set_cell_safe(ws_12_18, "I161", round(n17_cy.get("cc_debit", 0.0), 2))
        self._set_cell_safe(ws_12_18, "I163", round(n17_cy.get("fd_short", 0.0), 2))
        self._set_cell_safe(ws_12_18, "I165", round(n17_cy.get("cash_on_hand", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J160", round(n17_py.get("bank_balances", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J161", round(n17_py.get("cc_debit", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J163", round(n17_py.get("fd_short", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J165", round(n17_py.get("cash_on_hand", 0.0), 2))

        # Note 18 Other Current Assets
        n18_cy, n18_py = notes_cy.get("note_18", {}), notes_py.get("note_18", {})
        self._set_cell_safe(ws_12_18, "I181", round(n18_cy.get("other_current_assets", 0.0), 2))
        self._set_cell_safe(ws_12_18, "J181", round(n18_py.get("other_current_assets", 0.0), 2))

        # 8. Notes to P & L 19 to 25
        ws_pl_notes = wb["Notes to P & L 19 to 25"]
        n19_cy, n19_py = notes_cy.get("note_19", {}), notes_py.get("note_19", {})
        self._set_cell_safe(ws_pl_notes, "E6", round(n19_cy.get("sale_of_products", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E7", round(n19_cy.get("sale_of_services", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E9", round(n19_cy.get("other_operating", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G6", round(n19_py.get("sale_of_products", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G7", round(n19_py.get("sale_of_services", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G9", round(n19_py.get("other_operating", 0.0), 2))

        n20_cy, n20_py = notes_cy.get("note_20", {}), notes_py.get("note_20", {})
        self._set_cell_safe(ws_pl_notes, "E15", round(n20_cy.get("interest_income", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E16", round(n20_cy.get("dividend_income", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E17", round(n20_cy.get("gain_on_investments", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E18", round(n20_cy.get("other_non_operating", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G15", round(n20_py.get("interest_income", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G16", round(n20_py.get("dividend_income", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G17", round(n20_py.get("gain_on_investments", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G18", round(n20_py.get("other_non_operating", 0.0), 2))

        n21_cy, n21_py = notes_cy.get("note_21", {}), notes_py.get("note_21", {})
        self._set_cell_safe(ws_pl_notes, "E45", round(n21_cy.get("purchases", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E53", round(n21_cy.get("opening_stock", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E58", round(n21_cy.get("closing_stock", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G45", round(n21_py.get("purchases", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G53", round(n21_py.get("opening_stock", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G58", round(n21_py.get("closing_stock", 0.0), 2))

        n22_cy, n22_py = notes_cy.get("note_22", {}), notes_py.get("note_22", {})
        self._set_cell_safe(ws_pl_notes, "E69", round(n22_cy.get("salaries_wages", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E70", round(n22_cy.get("pf_and_funds", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E71", round(n22_cy.get("gratuity", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E72", round(n22_cy.get("staff_welfare", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G69", round(n22_py.get("salaries_wages", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G70", round(n22_py.get("pf_and_funds", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G71", round(n22_py.get("gratuity", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G72", round(n22_py.get("staff_welfare", 0.0), 2))

        n23_cy, n23_py = notes_cy.get("note_23", {}), notes_py.get("note_23", {})
        self._set_cell_safe(ws_pl_notes, "E77", round(n23_cy.get("interest_bank", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E78", round(n23_cy.get("interest_lease", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E79", round(n23_cy.get("interest_partners", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E80", round(n23_cy.get("other_borrowing", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G77", round(n23_py.get("interest_bank", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G78", round(n23_py.get("interest_lease", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G79", round(n23_py.get("interest_partners", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G80", round(n23_py.get("other_borrowing", 0.0), 2))

        n24_cy, n24_py = notes_cy.get("note_24", {}), notes_py.get("note_24", {})
        self._set_cell_safe(ws_pl_notes, "E85", round(n24_cy.get("tangible", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "E86", round(n24_cy.get("intangible", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G85", round(n24_py.get("tangible", 0.0), 2))
        self._set_cell_safe(ws_pl_notes, "G86", round(n24_py.get("intangible", 0.0), 2))

        n25_cy, n25_py = notes_cy.get("note_25", {}), notes_py.get("note_25", {})
        n25_rows = [
            (91, "stores_spares"),
            (92, "power_fuel"),
            (93, "rent"),
            (94, "repairs_building"),
            (95, "repairs_machinery"),
            (96, "insurance"),
            (97, "rates_taxes"),
            (98, "labour_charges"),
            (99, "travelling"),
            (100, "auditor_remuneration"),
            (101, "printing_stationery"),
            (102, "communication"),
            (103, "legal_professional"),
            (104, "advertisement"),
            (105, "business_promotion"),
            (106, "commission"),
            (107, "clearing_forwarding"),
            (113, "doubtful_debts"),
            (114, "misc"),
        ]
        for r, key in n25_rows:
            self._set_cell_safe(ws_pl_notes, f"E{r}", round(n25_cy.get(key, 0.0), 2))
            self._set_cell_safe(ws_pl_notes, f"G{r}", round(n25_py.get(key, 0.0), 2))

        # Save to exports_dir
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        safe_entity = re.sub(r"[^A-Za-z0-9_-]+", "_", entity_name).strip("_") or "NCE"
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"NCE_Vertical_FS_{safe_entity}_{stamp}.xlsx"
        out_path = self.exports_dir / filename
        wb.save(out_path)

        return {
            "ok": True,
            "file_path": str(out_path),
            "filename": filename,
            "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        }

    # ------------------------------------------------------------------
    # Multi-Format Export (xlsx, pdf, csv, json)
    # ------------------------------------------------------------------
    @staticmethod
    def _fmt_inr(val: Any) -> str:
        """Formats a number with Indian comma grouping (e.g., 12,34,567.89)."""
        num = float(val or 0.0)
        neg = num < 0
        num = abs(num)
        whole, dec = f"{num:.2f}".split(".")
        if len(whole) > 3:
            last3 = whole[-3:]
            rest = whole[:-3]
            parts = []
            while len(rest) > 2:
                parts.append(rest[-2:])
                rest = rest[:-2]
            if rest:
                parts.append(rest)
            whole = ",".join(reversed(parts)) + "," + last3
        return f"{'-' if neg else ''}{whole}.{dec}"

    @staticmethod
    def _build_statement_rows(raw_payload: Dict[str, Any]) -> Dict[str, List[Tuple[str, str, str, Any, Any]]]:
        """Builds uniform (kind, note, label, cy_val, py_val) tuples for PDF & CSV exports."""
        cy_bs = raw_payload.get("balance_sheet", {}).get("cy", {})
        py_bs = raw_payload.get("balance_sheet", {}).get("py", {})
        cy_pl = raw_payload.get("profit_and_loss", {}).get("cy", {})
        py_pl = raw_payload.get("profit_and_loss", {}).get("py", {})
        cy_n = raw_payload.get("notes", {}).get("cy", {})
        py_n = raw_payload.get("notes", {}).get("py", {})

        bs_rows = [
            ("header", "", "I. EQUITY AND LIABILITIES", None, None),
            ("item", "3", "(1)(a) Owners' Capital Account", cy_bs.get("owners_capital", 0.0), py_bs.get("owners_capital", 0.0)),
            ("item", "4", "(1)(b) Reserves and Surplus", cy_bs.get("reserves_and_surplus", 0.0), py_bs.get("reserves_and_surplus", 0.0)),
            ("item", "5", "(2)(a) Long-term Borrowings", cy_bs.get("long_term_borrowings", 0.0), py_bs.get("long_term_borrowings", 0.0)),
            ("item", "6", "(2)(b) Deferred Tax Liabilities (Net)", cy_bs.get("deferred_tax_liabilities", 0.0), py_bs.get("deferred_tax_liabilities", 0.0)),
            ("item", "7", "(2)(c) Other Long-term Liabilities", cy_bs.get("other_long_term_liabilities", 0.0), py_bs.get("other_long_term_liabilities", 0.0)),
            ("item", "8", "(2)(d) Long-term Provisions", cy_bs.get("long_term_provisions", 0.0), py_bs.get("long_term_provisions", 0.0)),
            ("item", "5", "(3)(a) Short-term Borrowings", cy_bs.get("short_term_borrowings", 0.0), py_bs.get("short_term_borrowings", 0.0)),
            ("item", "9", "(3)(b) Trade Payables", cy_bs.get("trade_payables", 0.0), py_bs.get("trade_payables", 0.0)),
            ("item", "10", "(3)(c) Other Current Liabilities", cy_bs.get("other_current_liabilities", 0.0), py_bs.get("other_current_liabilities", 0.0)),
            ("item", "8", "(3)(d) Short-term Provisions", cy_bs.get("short_term_provisions", 0.0), py_bs.get("short_term_provisions", 0.0)),
            ("total", "", "Total Equity and Liabilities", cy_bs.get("total_equity_and_liabilities", 0.0), py_bs.get("total_equity_and_liabilities", 0.0)),
            ("header", "", "II. ASSETS", None, None),
            ("item", "11", "(1)(a)(i) Property, Plant & Equipment", cy_bs.get("ppe_tangible", 0.0), py_bs.get("ppe_tangible", 0.0)),
            ("item", "11", "(1)(a)(ii) Intangible Assets", cy_bs.get("intangible_assets", 0.0), py_bs.get("intangible_assets", 0.0)),
            ("item", "11", "(1)(a)(iii) Capital Work-in-Progress", cy_bs.get("cwip", 0.0), py_bs.get("cwip", 0.0)),
            ("item", "12", "(1)(b) Non-current Investments", cy_bs.get("non_current_investments", 0.0), py_bs.get("non_current_investments", 0.0)),
            ("item", "6", "(1)(c) Deferred Tax Assets (Net)", cy_bs.get("deferred_tax_assets", 0.0), py_bs.get("deferred_tax_assets", 0.0)),
            ("item", "13", "(1)(d) Long-term Loans & Advances", cy_bs.get("long_term_loans_advances", 0.0), py_bs.get("long_term_loans_advances", 0.0)),
            ("item", "14", "(1)(e) Other Non-current Assets", cy_bs.get("other_non_current_assets", 0.0), py_bs.get("other_non_current_assets", 0.0)),
            ("item", "12", "(2)(a) Current Investments", cy_bs.get("current_investments", 0.0), py_bs.get("current_investments", 0.0)),
            ("item", "15", "(2)(b) Inventories", cy_bs.get("inventories", 0.0), py_bs.get("inventories", 0.0)),
            ("item", "16", "(2)(c) Trade Receivables", cy_bs.get("trade_receivables", 0.0), py_bs.get("trade_receivables", 0.0)),
            ("item", "17", "(2)(d) Cash and Bank Balances", cy_bs.get("cash_and_bank", 0.0), py_bs.get("cash_and_bank", 0.0)),
            ("item", "13", "(2)(e) Short-term Loans & Advances", cy_bs.get("short_term_loans_advances", 0.0), py_bs.get("short_term_loans_advances", 0.0)),
            ("item", "18", "(2)(f) Other Current Assets", cy_bs.get("other_current_assets", 0.0), py_bs.get("other_current_assets", 0.0)),
            ("total", "", "Total Assets", cy_bs.get("total_assets", 0.0), py_bs.get("total_assets", 0.0)),
        ]

        pnl_rows = [
            ("header", "", "INCOME", None, None),
            ("item", "19", "I. Revenue from Operations", cy_pl.get("revenue_from_operations", 0.0), py_pl.get("revenue_from_operations", 0.0)),
            ("item", "20", "II. Other Income", cy_pl.get("other_income", 0.0), py_pl.get("other_income", 0.0)),
            ("total", "", "III. Total Income (I + II)", cy_pl.get("total_income", 0.0), py_pl.get("total_income", 0.0)),
            ("header", "", "IV. EXPENSES", None, None),
            ("item", "21", "(a) Cost of Goods Sold / Purchases", cy_pl.get("cost_of_goods_sold", 0.0), py_pl.get("cost_of_goods_sold", 0.0)),
            ("item", "22", "(b) Employee Benefits Expense", cy_pl.get("employee_benefits", 0.0), py_pl.get("employee_benefits", 0.0)),
            ("item", "23", "(c) Finance Costs", cy_pl.get("finance_costs", 0.0), py_pl.get("finance_costs", 0.0)),
            ("item", "24", "(d) Depreciation & Amortisation", cy_pl.get("depreciation", 0.0), py_pl.get("depreciation", 0.0)),
            ("item", "25", "(e) Other Expenses", cy_pl.get("other_expenses", 0.0), py_pl.get("other_expenses", 0.0)),
            ("total", "", "Total Expenses", cy_pl.get("total_expenses", 0.0), py_pl.get("total_expenses", 0.0)),
            ("total", "", "V. Profit / (Loss) for the Year", cy_pl.get("period_net_profit", 0.0), py_pl.get("period_net_profit", 0.0)),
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
            notes_rows.append((
                "item",
                n_key.replace("note_", "").upper(),
                n_title,
                cy_n.get(n_key, {}).get("total", 0.0),
                py_n.get(n_key, {}).get("total", 0.0),
            ))

        return {"balance_sheet": bs_rows, "profit_and_loss": pnl_rows, "notes": notes_rows}

    def _export_pdf(self, raw_payload: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
        """Generates an audit-ready Vertical Balance Sheet, P&L & Notes Summary PDF."""
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

        entity_name = raw_payload.get("entity_name") or "Non-Corporate Entity"
        cy_label = raw_payload.get("cy_label") or "Current FY"
        py_label = raw_payload.get("py_label") or "Previous FY"

        doc = SimpleDocTemplate(
            str(out_path),
            pagesize=A4,
            leftMargin=16 * mm,
            rightMargin=16 * mm,
            topMargin=16 * mm,
            bottomMargin=16 * mm,
            title=f"{entity_name} - ICAI NCE Financial Statements",
        )
        styles = getSampleStyleSheet()
        title_style = ParagraphStyle("VbsTitle", parent=styles["Heading1"], fontSize=14, spaceAfter=2, textColor=colors.HexColor("#1e293b"))
        sub_style = ParagraphStyle("VbsSub", parent=styles["Normal"], fontSize=9.5, spaceAfter=10, textColor=colors.HexColor("#475569"))
        sec_style = ParagraphStyle("VbsSec", parent=styles["Heading2"], fontSize=11, spaceBefore=8, spaceAfter=4, textColor=colors.HexColor("#312e81"))
        foot_style = ParagraphStyle("VbsFoot", parent=styles["Normal"], fontSize=8.5, spaceBefore=8, textColor=colors.HexColor("#334155"))

        story: List[Any] = [
            Paragraph(html.escape(entity_name), title_style),
            Paragraph(
                f"ICAI NCE Vertical Financial Statements &bull; As at {html.escape(cy_label)} (Comparative: {html.escape(py_label)}) &bull; Amounts in INR (Rs.)",
                sub_style,
            ),
        ]

        stmts = self._build_statement_rows(raw_payload)
        col_widths = [92 * mm, 16 * mm, 35 * mm, 35 * mm]

        def make_table(section_title: str, rows: List[Tuple[str, str, str, Any, Any]]) -> None:
            story.append(Paragraph(section_title, sec_style))
            data = [["Particulars", "Note", f"CY ({cy_label})", f"PY ({py_label})"]]
            style_cmds = [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("ALIGN", (1, 0), (1, -1), "CENTER"),
                ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
            for r_idx, (kind, note, label, cy_v, py_v) in enumerate(rows, start=1):
                if kind == "header":
                    data.append([label, "", "", ""])
                    style_cmds.append(("SPAN", (0, r_idx), (-1, r_idx)))
                    style_cmds.append(("BACKGROUND", (0, r_idx), (-1, r_idx), colors.HexColor("#f1f5f9")))
                    style_cmds.append(("FONTNAME", (0, r_idx), (-1, r_idx), "Helvetica-Bold"))
                elif kind == "total":
                    data.append([label, note, self._fmt_inr(cy_v), self._fmt_inr(py_v)])
                    style_cmds.append(("BACKGROUND", (0, r_idx), (-1, r_idx), colors.HexColor("#eef2ff")))
                    style_cmds.append(("FONTNAME", (0, r_idx), (-1, r_idx), "Helvetica-Bold"))
                else:
                    data.append([label, note, self._fmt_inr(cy_v), self._fmt_inr(py_v)])

            tbl = Table(data, colWidths=col_widths, repeatRows=1)
            tbl.setStyle(TableStyle(style_cmds))
            story.append(tbl)
            story.append(Spacer(1, 6 * mm))

        make_table("1. Vertical Balance Sheet", stmts["balance_sheet"])
        make_table("2. Statement of Profit & Loss", stmts["profit_and_loss"])
        make_table("3. Notes to Accounts Summary", stmts["notes"])

        cy_bs = raw_payload.get("balance_sheet", {}).get("cy", {})
        py_bs = raw_payload.get("balance_sheet", {}).get("py", {})
        cy_diff = float(cy_bs.get("difference", 0.0) or 0.0)
        py_diff = float(py_bs.get("difference", 0.0) or 0.0)
        cy_status = "BALANCED" if abs(cy_diff) <= 0.01 else f"DIFFERENCE Rs. {self._fmt_inr(cy_diff)}"
        py_status = "BALANCED" if abs(py_diff) <= 0.01 else f"DIFFERENCE Rs. {self._fmt_inr(py_diff)}"
        story.append(Paragraph(
            f"<b>Balance Check:</b> Current FY: {cy_status} &nbsp;|&nbsp; Previous FY: {py_status}",
            foot_style,
        ))

        doc.build(story)
        return {
            "ok": True,
            "file_path": str(out_path),
            "filename": out_path.name,
            "mime_type": "application/pdf",
        }

    def _export_csv(self, raw_payload: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
        """Generates a structured comparative CSV (Section,Note,Particulars,Current FY,Previous FY)."""
        stmts = self._build_statement_rows(raw_payload)
        with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["Section", "Note", "Particulars", "Current FY", "Previous FY"])
            for sec_name, key in (
                ("Balance Sheet", "balance_sheet"),
                ("Statement of P&L", "profit_and_loss"),
                ("Notes Summary", "notes"),
            ):
                for kind, note, label, cy_v, py_v in stmts[key]:
                    if kind == "header":
                        writer.writerow([sec_name, "", label, "", ""])
                    else:
                        writer.writerow([sec_name, note, label, f"{float(cy_v or 0.0):.2f}", f"{float(py_v or 0.0):.2f}"])
        return {
            "ok": True,
            "file_path": str(out_path),
            "filename": out_path.name,
            "mime_type": "text/csv",
        }

    def _export_json(self, raw_payload: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
        """Generates formatted JSON output excluding internal _raw_periods."""
        clean_payload = {k: v for k, v in raw_payload.items() if k != "_raw_periods"}
        out_path.write_text(json.dumps(clean_payload, indent=2, default=str), encoding="utf-8")
        return {
            "ok": True,
            "file_path": str(out_path),
            "filename": out_path.name,
            "mime_type": "application/json",
        }

    def export_vertical_bs(self, raw_payload: Dict[str, Any], fmt: str = "xlsx") -> Dict[str, Any]:
        """Exports comparative Vertical BS & P&L in xlsx, pdf, csv, or json format."""
        fmt_clean = (fmt or "xlsx").strip().lower().lstrip(".")
        if fmt_clean == "xlsx":
            return self.generate_nce_workbook(raw_payload)

        self.exports_dir.mkdir(parents=True, exist_ok=True)
        entity_name = raw_payload.get("entity_name") or "Non-Corporate Entity"
        safe_entity = re.sub(r"[^A-Za-z0-9_-]+", "_", entity_name).strip("_") or "NCE"
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

        if fmt_clean == "pdf":
            return self._export_pdf(raw_payload, self.exports_dir / f"NCE_Vertical_FS_{safe_entity}_{stamp}.pdf")
        if fmt_clean == "csv":
            return self._export_csv(raw_payload, self.exports_dir / f"NCE_Vertical_FS_{safe_entity}_{stamp}.csv")
        if fmt_clean == "json":
            return self._export_json(raw_payload, self.exports_dir / f"NCE_Vertical_FS_{safe_entity}_{stamp}.json")
        raise ValueError(f"Unsupported export format '{fmt}'. Expected xlsx, pdf, csv, or json.")
