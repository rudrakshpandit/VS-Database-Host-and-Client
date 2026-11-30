/**
 * VS DATABASE — AUTOMATION EXTRAS (Frontend Controllers)
 * 1. Bulk Invoice Upload (window.VSBulkInvoice)
 *    4-step wizard: Type & Upload -> OCR & Itemize -> Map & Validate -> Post to Tally
 * 2. Vertical Balance Sheet & P&L Generator (window.VSVerticalBS)
 *    Dual-FY Tally fetch, editable Schedule III BS / P&L / Notes, Balance Check, NCE Excel export
 */

(function () {
  'use strict';

  // =========================================================================
  // SHARED HELPERS & MONOLINE 1.6px SVG ICONS
  // =========================================================================
  const ICONS = {
    upload: '<svg class="i" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>',
    file: '<svg class="i" viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>',
    purchase: '<svg class="i" viewBox="0 0 24 24"><path d="M6 2L3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4z"/><line x1="3" y1="6" x2="21" y2="6"/><path d="M16 10a4 4 0 0 1-8 0"/></svg>',
    sales: '<svg class="i" viewBox="0 0 24 24"><polyline points="23 6 13.5 15.5 8.5 10.5 1 18"/><polyline points="17 6 23 6 23 12"/></svg>',
    refresh: '<svg class="i" viewBox="0 0 24 24"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>',
    check: '<svg class="i" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg>',
    alert: '<svg class="i" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>',
    chevronDown: '<svg class="i" viewBox="0 0 24 24"><polyline points="6 9 12 15 18 9"/></svg>',
    chevronRight: '<svg class="i" viewBox="0 0 24 24"><polyline points="9 18 15 12 9 6"/></svg>',
    edit: '<svg class="i" viewBox="0 0 24 24"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>',
    trash: '<svg class="i" viewBox="0 0 24 24"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>',
    plus: '<svg class="i" viewBox="0 0 24 24"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>',
    download: '<svg class="i" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
    send: '<svg class="i" viewBox="0 0 24 24"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>',
    layers: '<svg class="i" viewBox="0 0 24 24"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/></svg>',
    reset: '<svg class="i" viewBox="0 0 24 24"><path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/></svg>',
    qr: '<svg class="i" viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><line x1="6.5" y1="6.5" x2="6.51" y2="6.5"/><line x1="17.5" y1="6.5" x2="17.51" y2="6.5"/><line x1="6.5" y1="17.5" x2="6.51" y2="17.5"/><polyline points="14 17 14 14 17 14"/><polyline points="21 14 21 17 17 17"/><polyline points="14 21 17 21 17 20"/><polyline points="21 20 21 21 20 21"/></svg>',
    copy: '<svg class="i" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>'
  };

  const INDIAN_STATES = [
    '01-Jammu & Kashmir', '02-Himachal Pradesh', '03-Punjab', '04-Chandigarh',
    '05-Uttarakhand', '06-Haryana', '07-Delhi', '08-Rajasthan', '09-Uttar Pradesh',
    '10-Bihar', '11-Sikkim', '12-Arunachal Pradesh', '13-Nagaland', '14-Manipur',
    '15-Mizoram', '16-Tripura', '17-Meghalaya', '18-Assam', '19-West Bengal',
    '20-Jharkhand', '21-Odisha', '22-Chhattisgarh', '23-Madhya Pradesh', '24-Gujarat',
    '26-Dadra & Nagar Haveli and Daman & Diu', '27-Maharashtra', '29-Karnataka',
    '30-Goa', '31-Lakshadweep', '32-Kerala', '33-Tamil Nadu', '34-Puducherry',
    '35-Andaman & Nicobar Islands', '36-Telangana', '37-Andhra Pradesh', '38-Ladakh'
  ];

  function defaultEscapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function defaultFormatCurrency(val) {
    const num = Number(val) || 0;
    return num.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function normalizeCtx(ctx) {
    const c = ctx || {};
    return {
      activeCompany: c.activeCompany || '',
      availableCompanies: Array.isArray(c.availableCompanies) ? c.availableCompanies : [],
      loadCompaniesList: typeof c.loadCompaniesList === 'function' ? c.loadCompaniesList : async () => [],
      tallyLogo: typeof c.tallyLogo === 'function' ? c.tallyLogo : () => '<img src="tally_logo.png" alt="Tally" class="tally-inline-logo" />',
      escapeHtml: typeof c.escapeHtml === 'function' ? c.escapeHtml : defaultEscapeHtml,
      formatCurrency: typeof c.formatCurrency === 'function' ? c.formatCurrency : defaultFormatCurrency
    };
  }

  function companyNameOf(item) {
    if (!item) return '';
    return typeof item === 'string' ? item : (item.name || item.Name || '');
  }

  function resolveApiUrl(path) {
    return (window.TauriBridge && typeof window.TauriBridge.resolveApiUrl === 'function')
      ? window.TauriBridge.resolveApiUrl(path)
      : path;
  }

  async function apiCall(path, options = {}) {
    if (typeof window.api === 'function') {
      return window.api(path, options);
    }
    const url = resolveApiUrl(path);
    const controller = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    const timeoutMs = options.timeout || 120000;
    const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
    try {
      const headers = Object.assign({ 'Content-Type': 'application/json' }, options.headers || {});
      const res = await fetch(url, Object.assign({ credentials: 'include', signal: options.signal || (controller ? controller.signal : undefined) }, options, { headers }));
      const data = await res.json().catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
      if (!res.ok && data.ok === undefined) {
        data.ok = false;
        data.error = data.error || `Request failed (${res.status})`;
      }
      return data;
    } catch (err) {
      if (err && err.name === 'AbortError') {
        throw new Error('Request timed out. Server is taking too long to respond.');
      }
      throw err;
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  function notify(msg, type = 'info') {
    if (typeof window.showNativeAlert === 'function') {
      window.showNativeAlert(msg, { type });
    } else {
      console[type === 'error' ? 'error' : 'log'](`[VS Automation] ${msg}`);
    }
  }

  function readFileBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const res = String(reader.result || '');
        const idx = res.indexOf(',');
        resolve(idx >= 0 ? res.slice(idx + 1) : res);
      };
      reader.onerror = () => reject(reader.error || new Error(`Failed to read ${file.name}`));
      reader.readAsDataURL(file);
    });
  }

  function extractTallyError(rawErr) {
    if (!rawErr) return 'Tally rejected voucher';
    const text = typeof rawErr === 'string' ? rawErr : (rawErr.LINEERROR || rawErr.error || JSON.stringify(rawErr));
    const m = text.match(/<LINEERROR[^>]*>([\s\S]*?)<\/LINEERROR>/i);
    if (m && m[1]) return m[1].trim();
    return text.trim();
  }

  function toNum(v) {
    const n = parseFloat(v);
    return Number.isFinite(n) ? n : 0;
  }

  function round2(v) {
    return Math.round((toNum(v) + Number.EPSILON) * 100) / 100;
  }

  // =========================================================================
  // 1. BULK INVOICE UPLOAD CONTROLLER (window.VSBulkInvoice)
  // =========================================================================
  const SESSION_STORAGE_KEY = 'vs_bulk_invoice_session_v1';

  const invoiceState = {
    step: 1,
    company: '',
    companyGstin: '',
    companyState: '',
    billType: 'Purchase', // 'Purchase' | 'Sales'
    defaultMode: 'Item Invoice', // 'Item Invoice' | 'Accounting Invoice'
    splitMode: 'auto', // 'auto' | 'one_per_page' | 'single_invoice'
    files: [],
    sessionId: null,
    invoices: [],
    activeInvoiceId: null,
    step2View: 'workbench', // 'workbench' | 'cards'
    statusFilter: 'all', // 'all' | 'ready' | 'needs_review' | 'mismatch' | 'missing_masters' | 'approved' | 'skipped' | 'posted'
    expandedIds: new Set(),
    editingIds: new Set(),
    showDetailsIds: new Set(),
    viewerState: {
      pageIdx: 0,
      zoom: 1,
      fitWidth: true,
      rotation: 0
    },
    previewUrlCache: new Map(),
    ledgers: [],
    voucherTypes: [],
    stockItems: [],
    stockGroups: [],
    stockCategories: [],
    units: [],
    mastersLoaded: false,
    validationSummary: null,
    postingResults: null,
    isPosting: false,
    allowUncertainRetry: false,
    resumeChecked: false
  };

  function saveSessionMeta() {
    try {
      if (!invoiceState.sessionId) return;
      sessionStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify({
        sessionId: invoiceState.sessionId,
        company: invoiceState.company,
        step: invoiceState.step,
        activeInvoiceId: invoiceState.activeInvoiceId
      }));
    } catch (_) {}
  }

  function loadSessionMeta() {
    try {
      const raw = sessionStorage.getItem(SESSION_STORAGE_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (_) {
      return null;
    }
  }

  function clearSessionMeta() {
    try {
      sessionStorage.removeItem(SESSION_STORAGE_KEY);
    } catch (_) {}
    revokeAllPreviewUrls();
  }

  function revokeAllPreviewUrls() {
    try {
      invoiceState.previewUrlCache.forEach((url) => {
        if (typeof url === 'string' && url.startsWith('blob:')) URL.revokeObjectURL(url);
      });
      invoiceState.previewUrlCache.clear();
    } catch (_) {}
  }

  function getAuthHeadersForBlob() {
    const h = {};
    try {
      const tok = (typeof window.getSessionToken === 'function' ? window.getSessionToken() : '')
        || localStorage.getItem('vs_session_token')
        || '';
      if (tok) {
        h['X-VS-Session-Token'] = tok;
        h['Authorization'] = `Bearer ${tok}`;
      }
      if (window.TauriBridge && typeof window.TauriBridge.getHandshakeToken === 'function') {
        const hs = window.TauriBridge.getHandshakeToken();
        if (hs) h['X-VS-Handshake-Token'] = hs;
      }
    } catch (_) {}
    return h;
  }

  async function fetchPreviewBlobUrl(docId, pageNum, dpi, rotation) {
    if (!docId) return '';
    const key = `${docId}:${pageNum}:${dpi}:${rotation}`;
    if (invoiceState.previewUrlCache.has(key)) {
      return invoiceState.previewUrlCache.get(key);
    }
    const rawPath = `/api/automation/invoices/documents/${encodeURIComponent(docId)}/page/${pageNum}?dpi=${dpi}&rot=${rotation}`;
    const url = (window.TauriBridge && typeof window.TauriBridge.resolveApiUrl === 'function')
      ? window.TauriBridge.resolveApiUrl(rawPath)
      : rawPath;
    const res = await fetch(url, { credentials: 'include', headers: getAuthHeadersForBlob() });
    if (!res.ok) throw new Error(`Preview HTTP ${res.status}`);
    const blob = await res.blob();
    const objUrl = URL.createObjectURL(blob);
    invoiceState.previewUrlCache.set(key, objUrl);
    return objUrl;
  }

  async function downloadOriginalDocument(docId, fallbackName) {
    if (!docId) return;
    try {
      const rawPath = `/api/automation/invoices/documents/${encodeURIComponent(docId)}/download`;
      const url = (window.TauriBridge && typeof window.TauriBridge.resolveApiUrl === 'function')
        ? window.TauriBridge.resolveApiUrl(rawPath)
        : rawPath;
      const res = await fetch(url, { credentials: 'include', headers: getAuthHeadersForBlob() });
      if (!res.ok) throw new Error(`Download failed (${res.status})`);
      const blob = await res.blob();
      triggerBlobDownload(blob, fallbackName || 'invoice_document');
    } catch (err) {
      notify(err.message || 'Could not download original document', 'error');
    }
  }

  function stockItemNameOf(s) {
    if (!s) return '';
    return typeof s === 'string' ? s : (s.name || s.Name || '');
  }

  function ledgerNameOf(l) {
    if (!l) return '';
    return typeof l === 'string' ? l : (l.name || l.Name || '');
  }

  function hasTallyStockItem(name) {
    const target = String(name || '').trim().toLowerCase();
    if (!target) return false;
    return invoiceState.stockItems.some((s) => stockItemNameOf(s).trim().toLowerCase() === target);
  }

  function hasTallyLedger(name) {
    const target = String(name || '').trim().toLowerCase();
    if (!target) return false;
    return invoiceState.ledgers.some((l) => ledgerNameOf(l).trim().toLowerCase() === target);
  }

  function getMissingStockItems(targetInvoices) {
    const seen = new Set();
    const missing = [];
    (targetInvoices || []).forEach((inv) => {
      if (inv.review_status === 'skipped' || inv.mode !== 'Item Invoice') return;
      (inv.items || []).forEach((it) => {
        const name = String(it.mapped_stock_item || it.name || '').trim();
        if (!name || hasTallyStockItem(name)) return;
        const key = name.toLowerCase();
        if (seen.has(key)) return;
        seen.add(key);
        missing.push({
          name,
          unit: it.unit || 'Nos',
          hsn_sac: it.hsn || '',
          gst_rate: toNum(it.gst_rate || 0)
        });
      });
    });
    return missing;
  }

  function getMissingParties(targetInvoices) {
    const seen = new Set();
    const missing = [];
    (targetInvoices || []).forEach((inv) => {
      if (inv.review_status === 'skipped') return;
      const party = String(inv.party_ledger || inv.party_name || '').trim();
      if (!party || hasTallyLedger(party)) return;
      const key = party.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      missing.push({
        name: party,
        parent_group: inv.bill_type === 'Sales' ? 'Sundry Debtors' : 'Sundry Creditors',
        gstin: inv.party_gstin || '',
        state: inv.party_state || inv.place_of_supply || '',
        pan: inv.party_pan || '',
        address: inv.party_address || ''
      });
    });
    return missing;
  }

  async function confirmDialog(message, title = 'Confirm') {
    if (typeof window.showNativeConfirm === 'function') {
      return Boolean(await window.showNativeConfirm(message, { title }));
    }
    if (typeof window.showGlassConfirm === 'function') {
      return Boolean(await window.showGlassConfirm(message, title));
    }
    return window.confirm(message);
  }

  async function createStockItemsInTally(items, opts = {}) {
    if (!invoiceState.company) {
      notify('Please select a Tally Company first.', 'warning');
      return { ok: false };
    }
    if (!Array.isArray(items) || !items.length) return { ok: true };
    try {
      const res = await apiCall('/api/automation/invoices/create-stock-items', {
        method: 'POST',
        body: JSON.stringify({
          company_name: invoiceState.company,
          items,
          allow_similar: opts.allow_similar !== undefined ? opts.allow_similar : true
        })
      });
      if (!res || !res.ok) {
        return { ok: false, error: (res && res.error) || 'Failed to create stock items in Tally', similar_warnings: (res && res.similar_warnings) || [] };
      }
      await loadInvoiceMasters(invoiceState.company);
      invoiceState.invoices.forEach((inv) => {
        (inv.items || []).forEach((it) => {
          const targetName = String(it.mapped_stock_item || it.name || '').trim();
          it.stock_item_exists = targetName ? hasTallyStockItem(targetName) : false;
        });
      });
      if ((res.created || []).length) {
        notify(`Created ${res.created.length} stock item(s) in Tally.`, 'success');
      } else if ((res.skipped || []).length) {
        notify(`Stock item(s) already exist in Tally.`, 'info');
      }
      return res;
    } catch (err) {
      return { ok: false, error: err.message || 'Failed to create stock items in Tally' };
    }
  }

  async function createLedgerInTally(ledgerData) {
    if (!invoiceState.company) {
      notify('Please select a Tally Company first.', 'warning');
      return { ok: false, error: 'Company required' };
    }
    try {
      const res = await apiCall('/api/automation/invoices/create-ledger', {
        method: 'POST',
        body: JSON.stringify(Object.assign({ company_name: invoiceState.company }, ledgerData))
      });
      if (res && res.ok) {
        await loadInvoiceMasters(invoiceState.company);
        const createdName = res.ledger_name || ledgerData.name;
        invoiceState.invoices.forEach((inv) => {
          if (!inv.party_ledger && inv.party_name && inv.party_name.trim().toLowerCase() === createdName.trim().toLowerCase()) {
            inv.party_ledger = createdName;
          }
        });
        notify(`Ledger "${createdName}" ready in Tally.`, 'success');
      }
      return res || { ok: false, error: 'Failed to create ledger' };
    } catch (err) {
      return { ok: false, error: err.message || 'Failed to create ledger' };
    }
  }

  function normalizeInvoice(inv, idx, defaultMode, billType) {
    const id = inv.id || inv.invoice_id || `inv_${idx + 1}`;
    const rawItems = Array.isArray(inv.items) ? inv.items : (Array.isArray(inv.line_items) ? inv.line_items : []);
    const items = rawItems.map((it, j) => ({
      id: it.id || `${id}_item_${j + 1}`,
      name: it.name || it.description || it.particulars || '',
      hsn: it.hsn || it.hsn_sac || '',
      qty: toNum(it.qty ?? it.quantity ?? 1),
      unit: it.unit || it.uom || 'Nos',
      rate: toNum(it.rate ?? it.unit_price ?? 0),
      discount_amount: toNum(it.discount_amount ?? 0),
      taxable: toNum(it.taxable ?? it.taxable_value ?? (toNum(it.qty || 1) * toNum(it.rate || 0))),
      gst_rate: toNum(it.gst_rate ?? 0),
      cgst: toNum(it.cgst ?? 0),
      sgst: toNum(it.sgst ?? 0),
      igst: toNum(it.igst ?? 0),
      cess: toNum(it.cess ?? 0),
      total: toNum(it.total ?? 0),
      mapped_stock_item: it.mapped_stock_item || '',
      mapped_ledger: it.mapped_ledger || '',
      stock_item_exists: Boolean(it.stock_item_exists),
      stock_match_confidence: toNum(it.stock_match_confidence ?? 0),
      stock_match_reason: it.stock_match_reason || '',
      stock_candidates: Array.isArray(it.stock_candidates) ? it.stock_candidates : [],
      confidence: toNum(it.confidence ?? 0.85),
      uncertain_fields: Array.isArray(it.uncertain_fields) ? it.uncertain_fields : []
    }));

    const itemsTaxable = round2(items.reduce((acc, it) => acc + toNum(it.taxable), 0));
    const itemsCgst = round2(items.reduce((acc, it) => acc + toNum(it.cgst), 0));
    const itemsSgst = round2(items.reduce((acc, it) => acc + toNum(it.sgst), 0));
    const itemsIgst = round2(items.reduce((acc, it) => acc + toNum(it.igst), 0));

    return {
      id,
      doc_id: inv.doc_id || '',
      source_pages: Array.isArray(inv.source_pages) && inv.source_pages.length ? inv.source_pages : [1],
      invoice_seq: inv.invoice_seq || (idx + 1),
      filename: inv.filename || inv.source_filename || inv.source_file || '',
      file_format: inv.file_format || '',
      invoice_no: inv.invoice_no || inv.invoice_number || `INV-${idx + 1}`,
      invoice_date: inv.invoice_date || inv.date || '',
      reference_no: inv.reference_no || '',
      po_number: inv.po_number || '',
      party_name: inv.party_name || inv.vendor_name || inv.buyer_name || '',
      party_gstin: inv.party_gstin || inv.gstin || '',
      supplier_gstin: inv.supplier_gstin || '',
      buyer_gstin: inv.buyer_gstin || '',
      party_pan: inv.party_pan || '',
      party_address: inv.party_address || '',
      party_state: inv.party_state || '',
      place_of_supply: inv.place_of_supply || inv.pos || '',
      reverse_charge: Boolean(inv.reverse_charge),
      mode: inv.mode || defaultMode || 'Item Invoice',
      bill_type: inv.bill_type || billType || 'Purchase',
      party_ledger: inv.party_ledger || inv.mapped_party_ledger || '',
      ledgers: Array.isArray(inv.ledgers) ? inv.ledgers : [],
      charges: Array.isArray(inv.charges) ? inv.charges : [],
      confidence: toNum(inv.confidence ?? inv.confidence_score ?? 0.85),
      handwriting_detected: Boolean(inv.handwriting_detected),
      uncertain_fields: Array.isArray(inv.uncertain_fields) ? inv.uncertain_fields : [],
      extraction_source: inv.extraction_source || 'ocr_ai',
      extraction_status: inv.extraction_status || 'ok',
      taxable_total: inv.taxable_total !== undefined && inv.taxable_total !== null ? toNum(inv.taxable_total) : itemsTaxable,
      cgst_total: inv.cgst_total !== undefined && inv.cgst_total !== null ? toNum(inv.cgst_total) : itemsCgst,
      sgst_total: inv.sgst_total !== undefined && inv.sgst_total !== null ? toNum(inv.sgst_total) : itemsSgst,
      igst_total: inv.igst_total !== undefined && inv.igst_total !== null ? toNum(inv.igst_total) : itemsIgst,
      cess_total: toNum(inv.cess_total ?? 0),
      discount_total: toNum(inv.discount_total ?? 0),
      round_off: toNum(inv.round_off ?? 0),
      grand_total: toNum(inv.grand_total ?? inv.total_amount ?? 0),
      amount_in_words: inv.amount_in_words || '',
      narration: inv.narration || '',
      voucher_type: inv.voucher_type || billType || 'Purchase',
      items,
      original_extracted: inv.original_extracted || {},
      recalculated: inv.recalculated || {},
      user_overrides: inv.user_overrides || {},
      field_status: inv.field_status || {},
      audit_history: Array.isArray(inv.audit_history) ? inv.audit_history : [],
      suggested_parties: Array.isArray(inv.suggested_parties) ? inv.suggested_parties : [],
      matching_meta: inv.matching_meta || {},
      review_status: inv.review_status || 'pending',
      reviewed_by: inv.reviewed_by || '',
      reviewed_at: inv.reviewed_at || '',
      override_mismatch: Boolean(inv.user_overrides && inv.user_overrides._mismatch_override),
      review_note: (inv.user_overrides && inv.user_overrides._mismatch_override && inv.user_overrides._mismatch_override.note) || '',
      validation_errors: Array.isArray(inv.validation_errors) ? inv.validation_errors : [],
      validation: inv.validation || null,
      post_status: inv.post_status || inv.posting_status || 'pending',
      post_error: inv.post_error || inv.tally_error || ''
    };
  }

  function recalcInvoiceTotals(inv) {
    let taxableSum = 0;
    let cgstSum = 0;
    let sgstSum = 0;
    let igstSum = 0;
    let cessSum = 0;
    if (inv.mode === 'Accounting Invoice') {
      const ledgerSum = round2((inv.ledgers || []).reduce((acc, l) => acc + toNum(l.amount), 0));
      taxableSum = ledgerSum > 0 ? ledgerSum : toNum(inv.taxable_total);
      cgstSum = toNum(inv.cgst_total);
      sgstSum = toNum(inv.sgst_total);
      igstSum = toNum(inv.igst_total);
      cessSum = toNum(inv.cess_total);
    } else {
      inv.items.forEach((it) => {
        it.total = round2(toNum(it.taxable) + toNum(it.cgst) + toNum(it.sgst) + toNum(it.igst) + toNum(it.cess));
        taxableSum += toNum(it.taxable);
        cgstSum += toNum(it.cgst);
        sgstSum += toNum(it.sgst);
        igstSum += toNum(it.igst);
        cessSum += toNum(it.cess);
      });
    }
    const chargesSum = round2((inv.charges || []).reduce((acc, c) => acc + toNum(c.amount), 0));
    const rTax = round2(taxableSum);
    const rCgst = round2(cgstSum);
    const rSgst = round2(sgstSum);
    const rIgst = round2(igstSum);
    const rCess = round2(cessSum);
    const computed = round2(rTax + rCgst + rSgst + rIgst + rCess + chargesSum + toNum(inv.round_off));

    if (inv.mode !== 'Accounting Invoice' && inv.items.length > 0) {
      inv.taxable_total = rTax;
      inv.cgst_total = rCgst;
      inv.sgst_total = rSgst;
      inv.igst_total = rIgst;
      if (rCess > 0) inv.cess_total = rCess;
      inv.grand_total = computed;
    } else if (inv.mode === 'Accounting Invoice') {
      inv.taxable_total = rTax;
      inv.grand_total = computed;
    }

    const origGrand = toNum((inv.original_extracted && inv.original_extracted.grand_total) ?? inv.grand_total);
    inv.recalculated = Object.assign({}, inv.recalculated || {}, {
      taxable_total: rTax,
      cgst_total: rCgst,
      sgst_total: rSgst,
      igst_total: rIgst,
      cess_total: rCess,
      charges_total: chargesSum,
      grand_total: computed,
      difference: round2(origGrand - computed),
      has_mismatch: origGrand > 0 && Math.abs(origGrand - computed) > 0.05 && !inv.override_mismatch
    });
    return { taxableSum: rTax, cgstSum: rCgst, sgstSum: rSgst, igstSum: rIgst, cessSum: rCess, chargesSum, computed };
  }

  function computeDisplayTotals(inv) {
    const items = Array.isArray(inv.items) ? inv.items : [];
    const chargesSum = round2((inv.charges || []).reduce((acc, c) => acc + toNum(c.amount), 0));
    if (inv.mode === 'Accounting Invoice') {
      const tax = toNum(inv.taxable_total);
      const cg = toNum(inv.cgst_total);
      const sg = toNum(inv.sgst_total);
      const ig = toNum(inv.igst_total);
      const cs = toNum(inv.cess_total);
      return {
        taxableSum: tax,
        cgstSum: cg,
        sgstSum: sg,
        igstSum: ig,
        cessSum: cs,
        chargesSum,
        taxSum: round2(cg + sg + ig + cs)
      };
    }
    let taxableSum = 0;
    let cgstSum = 0;
    let sgstSum = 0;
    let igstSum = 0;
    let cessSum = 0;
    items.forEach((it) => {
      taxableSum += toNum(it.taxable);
      cgstSum += toNum(it.cgst);
      sgstSum += toNum(it.sgst);
      igstSum += toNum(it.igst);
      cessSum += toNum(it.cess);
    });
    const rTax = items.length > 0 ? round2(taxableSum) : toNum(inv.taxable_total);
    const rCgst = items.length > 0 ? round2(cgstSum) : toNum(inv.cgst_total);
    const rSgst = items.length > 0 ? round2(sgstSum) : toNum(inv.sgst_total);
    const rIgst = items.length > 0 ? round2(igstSum) : toNum(inv.igst_total);
    const rCess = items.length > 0 ? round2(cessSum) : toNum(inv.cess_total);
    return {
      taxableSum: rTax,
      cgstSum: rCgst,
      sgstSum: rSgst,
      igstSum: rIgst,
      cessSum: rCess,
      chargesSum,
      taxSum: round2(rCgst + rSgst + rIgst + rCess)
    };
  }

  function invoiceCategoryFlags(inv) {
    const hasMissingMaster = !inv.party_ledger || (inv.mode === 'Item Invoice' && (inv.items || []).some((it) => !hasTallyStockItem(it.mapped_stock_item || it.name)));
    const hasMismatch = Boolean((inv.recalculated && inv.recalculated.has_mismatch) && !inv.override_mismatch);
    const hasErrors = Boolean((inv.validation_errors && inv.validation_errors.length) || (inv.validation && !inv.validation.ok));
    const hasUncertain = Boolean(inv.extraction_status === 'failed' || (inv.uncertain_fields && inv.uncertain_fields.length) || inv.handwriting_detected || inv.confidence < 0.72);
    return {
      isPosted: inv.post_status === 'posted',
      isUncertainOrFailed: inv.post_status === 'failed' || inv.post_status === 'uncertain' || inv.extraction_status === 'failed',
      isSkipped: inv.review_status === 'skipped',
      isApproved: inv.review_status === 'approved',
      hasMismatch,
      hasMissingMaster,
      needsReview: hasErrors || hasUncertain || hasMismatch || hasMissingMaster || inv.review_status === 'needs_review',
      isReady: inv.post_status === 'pending' && !hasErrors && !hasMismatch && !hasMissingMaster && inv.review_status !== 'skipped'
    };
  }

  function filterInvoicesByStatus(invoices, filterKey) {
    if (!filterKey || filterKey === 'all') return invoices;
    return invoices.filter((inv) => {
      const f = invoiceCategoryFlags(inv);
      if (filterKey === 'ready') return f.isReady || f.isApproved;
      if (filterKey === 'needs_review') return f.needsReview;
      if (filterKey === 'mismatch') return f.hasMismatch;
      if (filterKey === 'missing_masters') return f.hasMissingMaster;
      if (filterKey === 'approved') return f.isApproved;
      if (filterKey === 'skipped') return f.isSkipped;
      if (filterKey === 'posted') return f.isPosted;
      if (filterKey === 'failed') return f.isUncertainOrFailed;
      return true;
    });
  }

  async function restoreSavedBatchIfNeeded(container, ctx) {
    if (invoiceState.resumeChecked || invoiceState.invoices.length > 0) return false;
    invoiceState.resumeChecked = true;
    const saved = loadSessionMeta();
    if (!saved || !saved.sessionId) return false;
    try {
      const res = await apiCall(`/api/automation/invoices/batches/${encodeURIComponent(saved.sessionId)}`);
      if (!res || !res.ok || !Array.isArray(res.invoices) || res.invoices.length === 0) {
        clearSessionMeta();
        return false;
      }
      invoiceState.sessionId = res.session_id || saved.sessionId;
      if (res.batch && res.batch.company_name) invoiceState.company = res.batch.company_name;
      if (res.batch && res.batch.direction) invoiceState.billType = res.batch.direction;
      if (res.batch && res.batch.default_mode) invoiceState.defaultMode = res.batch.default_mode === 'Accounting' ? 'Accounting Invoice' : 'Item Invoice';
      invoiceState.invoices = res.invoices.map((inv, idx) => normalizeInvoice(inv, idx, invoiceState.defaultMode, invoiceState.billType));
      invoiceState.activeInvoiceId = (saved.activeInvoiceId && invoiceState.invoices.some((x) => x.id === saved.activeInvoiceId))
        ? saved.activeInvoiceId
        : (invoiceState.invoices[0] ? invoiceState.invoices[0].id : null);
      invoiceState.step = saved.step >= 2 && saved.step <= 4 ? saved.step : 2;
      await loadInvoiceMasters(invoiceState.company);
      renderBulkInvoiceWizard(container, ctx);
      return true;
    } catch (_) {
      return false;
    }
  }

  function renderBulkInvoiceWizard(container, rawCtx) {
    const ctx = normalizeCtx(rawCtx);
    const esc = ctx.escapeHtml;

    if (!invoiceState.company) {
      invoiceState.company = ctx.activeCompany || companyNameOf(ctx.availableCompanies[0]) || '';
    }

    if (!invoiceState.resumeChecked && invoiceState.invoices.length === 0) {
      restoreSavedBatchIfNeeded(container, ctx);
    }

    saveSessionMeta();

    const steps = [
      { num: 1, label: '1. Upload Invoices' },
      { num: 2, label: '2. AI Verification Workbench' },
      { num: 3, label: '3. Masters & Validate' },
      { num: 4, label: '4. Sync to Tally' }
    ];

    container.innerHTML = `
      <div class="auto-invoice-wrap">
        <div class="auto-stepper" role="navigation" aria-label="Bulk Invoice Steps">
          ${steps.map((s, idx) => `
            <div class="auto-step-item ${invoiceState.step === s.num ? 'active' : (invoiceState.step > s.num ? 'completed' : '')}" data-step-jump="${s.num}" style="${invoiceState.invoices.length ? 'cursor:pointer;' : ''}">
              <span class="auto-step-bubble">${invoiceState.step > s.num ? ICONS.check : s.num}</span>
              <span>${esc(s.label)}</span>
            </div>
            ${idx < steps.length - 1 ? '<span class="auto-invoice-step-sep"></span>' : ''}
          `).join('')}
        </div>
        <div id="auto-invoice-step-body"></div>
      </div>
    `;

    container.querySelectorAll('[data-step-jump]').forEach((el) => {
      el.addEventListener('click', () => {
        const targetStep = Number(el.getAttribute('data-step-jump'));
        if (targetStep === 1 || invoiceState.invoices.length > 0) {
          invoiceState.step = targetStep;
          renderBulkInvoiceWizard(container, ctx);
        }
      });
    });

    const body = container.querySelector('#auto-invoice-step-body');
    if (invoiceState.step === 1) renderInvoiceStep1(body, container, ctx);
    else if (invoiceState.step === 2) renderInvoiceStep2(body, container, ctx);
    else if (invoiceState.step === 3) renderInvoiceStep3(body, container, ctx);
    else renderInvoiceStep4(body, container, ctx);
  }

  function renderInvoiceStep1(body, rootContainer, ctx) {
    const esc = ctx.escapeHtml;
    const companies = ctx.availableCompanies || [];

    body.innerHTML = `
      <div class="auto-invoice-card">
        <div class="auto-invoice-card-head">
          <div>
            <h3>AI Invoice Intelligence &amp; Upload to ${ctx.tallyLogo()}</h3>
            <p class="auto-invoice-muted">Upload handwritten bills, printed invoices, multi-invoice PDFs, images, or spreadsheets. AI extracts, checks math/GST, matches Tally masters, and prepares side-by-side verification.</p>
          </div>
          ${invoiceState.invoices.length > 0 ? `
            <button type="button" class="btn btn-primary auto-invoice-sm-btn" id="auto-inv-resume-current">
              <span>Resume Current Batch (${invoiceState.invoices.length})</span>
              ${ICONS.chevronRight}
            </button>
          ` : ''}
        </div>

        <div class="auto-invoice-config-grid">
          <div class="auto-invoice-field">
            <label for="auto-inv-company">Tally Company</label>
            <div class="auto-invoice-inline">
              <select id="auto-inv-company" class="auto-invoice-select">
                ${companies.length === 0
                  ? '<option value="">No companies loaded</option>'
                  : companies.map((c) => {
                      const name = companyNameOf(c);
                      return `<option value="${esc(name)}" ${name === invoiceState.company ? 'selected' : ''}>${esc(name)}</option>`;
                    }).join('')}
              </select>
              <button type="button" class="btn auto-invoice-icon-btn" id="auto-inv-refresh-companies" title="Refresh Companies">
                ${ICONS.refresh}
              </button>
            </div>
          </div>

          <div class="auto-invoice-field">
            <label>Default Invoice Mode</label>
            <div class="auto-invoice-seg" role="group" aria-label="Default Invoice Mode">
              <button type="button" class="auto-invoice-seg-btn ${invoiceState.defaultMode === 'Item Invoice' ? 'active' : ''}" data-mode="Item Invoice">Item Invoice</button>
              <button type="button" class="auto-invoice-seg-btn ${invoiceState.defaultMode === 'Accounting Invoice' ? 'active' : ''}" data-mode="Accounting Invoice">Accounting Invoice</button>
            </div>
          </div>
        </div>

        <div class="auto-invoice-field">
          <label>Bill Type</label>
          <div class="auto-invoice-type-grid">
            <button type="button" class="auto-invoice-type-card ${invoiceState.billType === 'Purchase' ? 'active' : ''}" data-bill-type="Purchase">
              <span class="auto-invoice-type-icon">${ICONS.purchase}</span>
              <span class="auto-invoice-type-meta">
                <strong>Purchase Bills</strong>
                <span>Vendor invoices, inward supplies &amp; input GST credit</span>
              </span>
            </button>
            <button type="button" class="auto-invoice-type-card ${invoiceState.billType === 'Sales' ? 'active' : ''}" data-bill-type="Sales">
              <span class="auto-invoice-type-icon">${ICONS.sales}</span>
              <span class="auto-invoice-type-meta">
                <strong>Sales Bills</strong>
                <span>Customer tax invoices, outward supplies &amp; output GST</span>
              </span>
            </button>
          </div>
        </div>

        <div class="auto-invoice-field">
          <label>PDF &amp; Batch Splitting</label>
          <div class="auto-invoice-seg" role="group" aria-label="PDF Splitting Mode">
            <button type="button" class="auto-invoice-seg-btn ${invoiceState.splitMode === 'auto' ? 'active' : ''}" data-split-mode="auto" title="Smartly separates multi-invoice PDFs &amp; groups multi-page bills">Auto-Detect</button>
            <button type="button" class="auto-invoice-seg-btn ${invoiceState.splitMode === 'one_per_page' ? 'active' : ''}" data-split-mode="one_per_page">1 Bill / Page</button>
            <button type="button" class="auto-invoice-seg-btn ${invoiceState.splitMode === 'single_invoice' ? 'active' : ''}" data-split-mode="single_invoice">1 Multi-Page Bill</button>
          </div>
          <div class="auto-invoice-muted" style="font-size: 12px; margin-top: 4px;">
            ${invoiceState.splitMode === 'auto'
              ? 'Smartly detects multiple invoices inside one PDF, groups multi-page bills ("Page 1 of 2 / Continued"), and handles handwritten bills'
              : (invoiceState.splitMode === 'one_per_page'
                ? 'Treats each PDF page as a separate invoice'
                : 'Combines all pages of each PDF into a single multi-page bill')}
          </div>
        </div>

        <div class="auto-dropzone auto-invoice-dropzone" id="auto-inv-dropzone">
          <div class="auto-invoice-drop-icon">${ICONS.upload}</div>
          <div class="auto-invoice-drop-title">Drag &amp; drop mixed invoice files here, or click to browse</div>
          <div class="auto-invoice-drop-sub">Supports Handwritten/Printed Images (PNG, JPG, JPEG, WEBP), Multi-Page PDFs, and Excel/CSV</div>
          <input type="file" id="auto-inv-file-input" multiple accept=".pdf,.png,.jpg,.jpeg,.webp,.xlsx,.xls,.csv" hidden />
        </div>

        <div class="auto-inv-qr-launch">
          <div class="auto-inv-qr-launch-info">
            <span class="auto-inv-qr-launch-icon">${ICONS.qr}</span>
            <span class="auto-invoice-muted">Snap handwritten bills directly from your phone camera &mdash; no WhatsApp needed</span>
          </div>
          <button type="button" class="btn auto-invoice-sm-btn" id="auto-inv-qr-capture-btn">
            ${ICONS.qr}
            <span>Capture from Phone (QR)</span>
          </button>
        </div>

        <div id="auto-inv-file-list" class="auto-invoice-file-list">
          ${renderFileQueueHtml(esc)}
        </div>

        <div class="auto-invoice-actions">
          <span class="auto-invoice-muted">${invoiceState.files.length} file(s) queued</span>
          <button type="button" class="btn btn-primary" id="auto-inv-upload-btn" ${invoiceState.files.length === 0 ? 'disabled' : ''}>
            ${ICONS.upload}
            <span>Extract &amp; Open Workbench</span>
          </button>
        </div>
      </div>
    `;

    body.querySelector('#auto-inv-resume-current')?.addEventListener('click', () => {
      invoiceState.step = 2;
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelector('#auto-inv-company')?.addEventListener('change', (e) => {
      invoiceState.company = e.target.value;
      invoiceState.mastersLoaded = false;
      invoiceState.ledgers = [];
      invoiceState.voucherTypes = [];
      invoiceState.stockItems = [];
      invoiceState.units = [];
    });

    body.querySelector('#auto-inv-refresh-companies')?.addEventListener('click', async () => {
      await ctx.loadCompaniesList(true);
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelectorAll('[data-bill-type]').forEach((btn) => {
      btn.addEventListener('click', () => {
        invoiceState.billType = btn.getAttribute('data-bill-type');
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelectorAll('[data-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        invoiceState.defaultMode = btn.getAttribute('data-mode');
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelectorAll('[data-split-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        invoiceState.splitMode = btn.getAttribute('data-split-mode');
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    const dz = body.querySelector('#auto-inv-dropzone');
    const fileInput = body.querySelector('#auto-inv-file-input');
    dz?.addEventListener('click', () => fileInput?.click());
    dz?.addEventListener('dragover', (e) => {
      e.preventDefault();
      dz.classList.add('dragover');
    });
    dz?.addEventListener('dragleave', () => dz.classList.remove('dragover'));
    dz?.addEventListener('drop', (e) => {
      e.preventDefault();
      dz.classList.remove('dragover');
      if (e.dataTransfer?.files?.length) {
        addInvoiceFiles(e.dataTransfer.files);
        renderBulkInvoiceWizard(rootContainer, ctx);
      }
    });
    fileInput?.addEventListener('change', (e) => {
      if (e.target.files?.length) {
        addInvoiceFiles(e.target.files);
        renderBulkInvoiceWizard(rootContainer, ctx);
      }
    });

    body.querySelectorAll('[data-remove-file]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const idx = Number(btn.getAttribute('data-remove-file'));
        invoiceState.files.splice(idx, 1);
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelector('#auto-inv-upload-btn')?.addEventListener('click', () => {
      handleInvoiceUpload(rootContainer, ctx);
    });

    const qrBtn = body.querySelector('#auto-inv-qr-capture-btn');
    qrBtn?.addEventListener('click', async () => {
      if (qrBtn.disabled) return;
      qrBtn.disabled = true;
      try {
        await openQrCaptureModal(rootContainer, ctx);
      } finally {
        if (document.body.contains(qrBtn)) qrBtn.disabled = false;
      }
    });
  }

  function addInvoiceFiles(fileList) {
    const existingKeys = new Set(invoiceState.files.map((f) => `${f.name}:${f.size}`));
    Array.from(fileList).forEach((file) => {
      const key = `${file.name}:${file.size}`;
      if (!existingKeys.has(key)) {
        invoiceState.files.push(file);
        existingKeys.add(key);
      }
    });
  }

  function renderFileQueueHtml(esc) {
    if (!invoiceState.files.length) return '';
    return invoiceState.files.map((f, i) => `
      <div class="auto-invoice-file-chip">
        ${ICONS.file}
        <span class="auto-invoice-file-name">${esc(f.name)}</span>
        <span class="auto-invoice-file-size">${(f.size / 1024).toFixed(1)} KB</span>
        <button type="button" class="auto-invoice-chip-remove" data-remove-file="${i}" title="Remove file" aria-label="Remove ${esc(f.name)}">&times;</button>
      </div>
    `).join('');
  }

  async function pollInvoiceJob(jobId, pb) {
    const start = Date.now();
    while (Date.now() - start < 600000) {
      await new Promise((r) => setTimeout(r, 1100));
      const jRes = await apiCall(`/api/automation/invoices/jobs/${encodeURIComponent(jobId)}`);
      if (!jRes || !jRes.ok || !jRes.job) continue;
      const st = String(jRes.job.status || '');
      if (pb && jRes.job.progress) {
        pb.update(Math.max(45, Math.min(94, Number(jRes.job.progress))), `Background OCR job ${st}...`);
      }
      if (st === 'Completed' && jRes.result) {
        return jRes.result;
      }
      if (st === 'Failed' || st === 'Cancelled') {
        return { ok: false, error: jRes.job.error_msg || 'Background extraction job failed.' };
      }
    }
    return { ok: false, error: 'Background invoice extraction timed out after 10 minutes.' };
  }

  /**
   * Shared post-extraction state hydration for both local uploads and QR phone captures.
   */
  async function finalizeInvoiceExtraction(res, pb, rootContainer, ctx) {
    revokeAllPreviewUrls();
    const rawList = res.invoices || (res.data && res.data.invoices) || [];
    invoiceState.sessionId = res.session_id || (res.data && res.data.session_id) || null;
    invoiceState.invoices = rawList.map((inv, idx) => normalizeInvoice(inv, idx, invoiceState.defaultMode, invoiceState.billType));
    invoiceState.activeInvoiceId = invoiceState.invoices[0] ? invoiceState.invoices[0].id : null;
    invoiceState.expandedIds = new Set(invoiceState.invoices.slice(0, 1).map((x) => x.id));
    invoiceState.editingIds = new Set();
    invoiceState.statusFilter = 'all';
    invoiceState.viewerState = { pageIdx: 0, zoom: 1, fitWidth: true, rotation: 0 };
    invoiceState.validationSummary = null;
    invoiceState.postingResults = null;
    await loadInvoiceMasters(invoiceState.company);
    invoiceState.step = 2;

    if (res.warnings && res.warnings.length) {
      notify(`${res.warnings.length} warning(s) during extraction — review highlighted bills.`, 'warning');
    }
    if (pb) await pb.finish(`${invoiceState.invoices.length} invoice(s) extracted`, 'Invoice OCR Complete');
    renderBulkInvoiceWizard(rootContainer, ctx);
  }

  async function handleInvoiceUpload(rootContainer, ctx) {
    if (!invoiceState.company) {
      notify('Please select a Tally Company first.', 'warning');
      return;
    }
    if (!invoiceState.files.length) {
      notify('Please add at least one invoice file.', 'warning');
      return;
    }

    const pb = (typeof window.showGlassProgressBar === 'function')
      ? window.showGlassProgressBar({
          title: 'AI Invoice Extraction Pipeline',
          subtitle: `Reading ${invoiceState.files.length} file(s)...`,
          initialPercent: 8
        })
      : null;

    let stopSim = null;
    try {
      let totalBytes = 0;
      const encodedFiles = [];
      for (let i = 0; i < invoiceState.files.length; i++) {
        const f = invoiceState.files[i];
        totalBytes += f.size || 0;
        const b64 = await readFileBase64(f);
        encodedFiles.push({
          filename: f.name,
          mime_type: f.type || 'application/octet-stream',
          file_base64: b64
        });
        const pct = 10 + Math.round(((i + 1) / invoiceState.files.length) * 30);
        if (pb) pb.update(pct, `Prepared ${i + 1} of ${invoiceState.files.length} files...`);
      }

      const useAsync = encodedFiles.length > 2 || totalBytes > 3 * 1024 * 1024;
      if (pb) {
        pb.update(45, useAsync ? 'Queued background OCR & multi-invoice segmentation...' : 'Running AI OCR & line-item extraction...');
        stopSim = pb.simulate(2500, 45, 90);
      }

      let res = await apiCall('/api/automation/invoices/upload', {
        method: 'POST',
        body: JSON.stringify({
          company_name: invoiceState.company,
          bill_type: invoiceState.billType,
          default_mode: invoiceState.defaultMode,
          split_mode: invoiceState.splitMode,
          async_job: useAsync,
          files: encodedFiles
        })
      });

      if (res && res.queued && res.job_id) {
        res = await pollInvoiceJob(res.job_id, pb);
      }

      if (stopSim) stopSim();

      if (!res || !res.ok) {
        if (pb) pb.close();
        notify((res && res.error) || 'Failed to extract invoices.', 'error');
        return;
      }

      await finalizeInvoiceExtraction(res, pb, rootContainer, ctx);
    } catch (err) {
      if (stopSim) stopSim();
      if (pb) pb.close();
      notify(err.message || 'Upload failed', 'error');
    }
  }

  /**
   * Triggers AI OCR extraction on files captured via a QR phone session and enters Step 2 Workbench.
   */
  async function handleQrCaptureExtract(token, fileCount, rootContainer, ctx) {
    const count = Math.max(0, Number(fileCount) || 0);
    if (!invoiceState.company) {
      notify('Please select a Tally Company first.', 'warning');
      return;
    }
    if (!token || count === 0) {
      notify('No captured bills to extract.', 'warning');
      return;
    }

    const useAsync = count > 2;
    const pb = (typeof window.showGlassProgressBar === 'function')
      ? window.showGlassProgressBar({
          title: 'AI Invoice Extraction Pipeline',
          subtitle: `Processing ${count} phone-captured bill(s)...`,
          initialPercent: 18
        })
      : null;

    let stopSim = null;
    try {
      if (pb) {
        pb.update(40, useAsync ? 'Queued background OCR & multi-invoice segmentation...' : 'Running AI OCR & line-item extraction...');
        stopSim = pb.simulate(2500, 40, 90);
      }

      let res = await apiCall('/api/automation/invoices/upload', {
        method: 'POST',
        body: JSON.stringify({
          company_name: invoiceState.company,
          bill_type: invoiceState.billType,
          default_mode: invoiceState.defaultMode,
          split_mode: invoiceState.splitMode,
          capture_token: token,
          async_job: useAsync
        })
      });

      if (res && res.queued && res.job_id) {
        res = await pollInvoiceJob(res.job_id, pb);
      }

      if (stopSim) stopSim();

      if (!res || !res.ok) {
        if (pb) pb.close();
        notify((res && res.error) || 'Failed to extract phone-captured bills.', 'error');
        return;
      }

      await finalizeInvoiceExtraction(res, pb, rootContainer, ctx);
    } catch (err) {
      if (stopSim) stopSim();
      if (pb) pb.close();
      notify(err.message || 'Phone capture extraction failed', 'error');
    }
  }

  function formatQrCountdown(totalSeconds) {
    const s = Math.max(0, Math.floor(Number(totalSeconds) || 0));
    const mins = Math.floor(s / 60);
    const secs = s % 60;
    return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
  }

  async function copyTextToClipboard(text) {
    if (!text) return false;
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_) {}
    }
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      return Boolean(ok);
    } catch (_) {
      return false;
    }
  }

  /**
   * Opens the Capture from Phone (QR) Glass modal with live 2s polling, per-file removal, and extraction handoff.
   */
  async function openQrCaptureModal(rootContainer, ctx) {
    if (!invoiceState.company) {
      notify('Please select a Tally Company first.', 'warning');
      return;
    }

    const esc = (ctx && typeof ctx.escapeHtml === 'function') ? ctx.escapeHtml : defaultEscapeHtml;
    let sessionRes;
    try {
      sessionRes = await apiCall('/api/automation/invoices/capture-sessions', {
        method: 'POST',
        body: JSON.stringify({
          company_name: invoiceState.company,
          bill_type: invoiceState.billType,
          default_mode: invoiceState.defaultMode
        })
      });
    } catch (err) {
      notify(err.message || 'Could not start phone capture session.', 'error');
      return;
    }

    if (!sessionRes || !sessionRes.ok) {
      notify((sessionRes && sessionRes.error) || 'Could not start phone capture session.', 'error');
      return;
    }

    const payload = sessionRes.session || sessionRes.data || sessionRes;
    const token = payload.token || sessionRes.token || '';
    if (!token) {
      notify('Capture session did not return a valid session token.', 'error');
      return;
    }

    const qrDataUrl = payload.qr_data_url || sessionRes.qr_data_url || '';
    const lanUrl = payload.lan_url || payload.capture_url || payload.url || sessionRes.lan_url || '';
    const hostMode = payload.host_mode !== undefined ? payload.host_mode : sessionRes.host_mode;
    const isLoopback = !lanUrl || /127\.0\.0\.1|localhost/i.test(lanUrl);
    const showHostWarn = hostMode === false || isLoopback;

    let remainingSec = Number(payload.seconds_remaining ?? payload.ttl_seconds ?? payload.expires_in ?? sessionRes.seconds_remaining ?? sessionRes.ttl_seconds ?? sessionRes.expires_in ?? 1800);
    if (!Number.isFinite(remainingSec) || remainingSec <= 0) remainingSec = 1800;

    let files = Array.isArray(payload.files) ? payload.files : (Array.isArray(sessionRes.files) ? sessionRes.files : []);
    let lastRenderedKey = null;
    let pollTimer = null;
    let countdownTimer = null;
    let inFlightPoll = false;
    let isClosed = false;
    let isExpired = false;

    const backdrop = document.createElement('div');
    backdrop.className = 'auto-inv-modal-backdrop';
    backdrop.innerHTML = `
      <div class="auto-inv-modal auto-inv-qr-modal" role="dialog" aria-modal="true" aria-label="Capture from Phone (QR)">
        <div class="auto-inv-modal-head">
          <div class="auto-inv-qr-head-title">
            <span class="auto-inv-qr-head-icon">${ICONS.qr}</span>
            <h3>Capture from Phone (QR)</h3>
          </div>
          <div class="auto-inv-qr-head-meta">
            <span class="auto-inv-orig-chip">${esc(invoiceState.company)}</span>
            <span class="auto-badge medium auto-inv-qr-countdown" id="qr-cap-countdown" title="Session expires in">${formatQrCountdown(remainingSec)}</span>
            <button type="button" class="auto-invoice-chip-remove" id="qr-cap-x" title="Close" aria-label="Close modal">&times;</button>
          </div>
        </div>

        <div class="auto-inv-qr-grid">
          <div class="auto-inv-qr-left">
            <div class="auto-inv-qr-frame">
              ${qrDataUrl
                ? `<img src="${esc(qrDataUrl)}" alt="Scan QR Code with phone camera" />`
                : '<div class="auto-invoice-muted">QR preview unavailable — use URL below</div>'}
            </div>

            <div class="auto-inv-qr-wifi-note">
              Connect your phone to the same office Wi-Fi and scan with any camera app
            </div>

            ${showHostWarn ? `
              <div class="auto-inv-alert-box warn">
                <strong>LAN Access Notice:</strong> ${hostMode === false ? 'Host mode is currently off.' : 'Loopback address detected.'} Connect your phone to the same office Wi-Fi and enable Host/LAN mode so your phone can reach this desktop.
              </div>
            ` : ''}

            <div class="auto-inv-qr-url-row">
              <span class="auto-inv-qr-url-pill auto-invoice-mono" id="qr-cap-url-text" title="${esc(lanUrl)}">${esc(lanUrl || 'LAN URL unavailable')}</span>
              <button type="button" class="btn auto-invoice-sm-btn" id="qr-cap-copy-btn" ${lanUrl ? '' : 'disabled'}>
                ${ICONS.copy}
                <span>Copy URL</span>
              </button>
            </div>
          </div>

          <div class="auto-inv-qr-right">
            <div class="auto-inv-qr-queue-head">
              <div class="auto-inv-qr-queue-title">
                <span class="auto-inv-qr-live-dot" id="qr-cap-live-dot"></span>
                <span>Live Capture Queue</span>
              </div>
              <span class="auto-badge high" id="qr-cap-count">0 captured</span>
            </div>
            <div id="qr-cap-expired-banner" class="auto-inv-alert-box err" style="display:none;">
              Capture session expired. Close and open a new QR code to continue capturing.
            </div>
            <div class="auto-inv-qr-thumb-list" id="qr-cap-list"></div>
          </div>
        </div>

        <div class="auto-inv-qr-footer">
          <button type="button" class="btn" id="qr-cap-close-btn">Close</button>
          <button type="button" class="btn btn-primary" id="qr-cap-extract-btn" disabled>
            ${ICONS.upload}
            <span id="qr-cap-extract-label">Extract 0 Captured Bills</span>
          </button>
        </div>
      </div>
    `;

    document.body.appendChild(backdrop);

    const listEl = backdrop.querySelector('#qr-cap-list');
    const countEl = backdrop.querySelector('#qr-cap-count');
    const countdownEl = backdrop.querySelector('#qr-cap-countdown');
    const extractBtn = backdrop.querySelector('#qr-cap-extract-btn');
    const extractLabelEl = backdrop.querySelector('#qr-cap-extract-label');
    const expiredBanner = backdrop.querySelector('#qr-cap-expired-banner');
    const liveDot = backdrop.querySelector('#qr-cap-live-dot');

    function updateSummaryControls() {
      const n = files.length;
      if (countEl) countEl.textContent = `${n} captured`;
      if (extractLabelEl) extractLabelEl.textContent = `Extract ${n} Captured Bill${n === 1 ? '' : 's'}`;
      if (extractBtn) extractBtn.disabled = n === 0;
    }

    function renderThumbList(force) {
      if (!listEl) return;
      const nextKey = files.map((f) => `${f.file_id || f.id || ''}:${f.filename || f.name || ''}:${f.size_bytes ?? f.size ?? 0}`).join('|');
      if (!force && nextKey === lastRenderedKey) return;
      lastRenderedKey = nextKey;

      updateSummaryControls();

      if (!files.length) {
        listEl.innerHTML = `
          <div class="auto-inv-qr-empty">
            <div>Waiting for photos from your phone&hellip;</div>
            <div class="auto-invoice-muted">Scan the QR code and snap bills; thumbnails appear here every 2 seconds.</div>
          </div>
        `;
        return;
      }

      listEl.innerHTML = files.map((f) => {
        const fileId = String(f.file_id || f.id || '');
        const fileName = String(f.filename || f.name || 'Captured Bill');
        const sizeBytes = Number(f.size_bytes ?? f.size ?? 0);
        const kbLabel = sizeBytes > 0 ? `${(sizeBytes / 1024).toFixed(1)} KB` : 'Captured';
        const isPdf = String(f.mime_type || '').toLowerCase() === 'application/pdf' || /\.pdf$/i.test(fileName);
        const thumbPath = `/api/automation/invoices/capture-sessions/${encodeURIComponent(token)}/thumb/${encodeURIComponent(fileId)}?t=${encodeURIComponent(token)}`;
        const thumbUrl = resolveApiUrl(thumbPath);
        const thumbHtml = isPdf
          ? `<div class="auto-inv-qr-thumb-img" style="display:flex;align-items:center;justify-content:center;">${ICONS.file}</div>`
          : `<img class="auto-inv-qr-thumb-img" src="${esc(thumbUrl)}" alt="${esc(fileName)}" loading="lazy" />`;
        return `
          <div class="auto-inv-qr-thumb-item" data-qr-item="${esc(fileId)}">
            ${thumbHtml}
            <div class="auto-inv-qr-thumb-meta">
              <span class="auto-inv-qr-thumb-name" title="${esc(fileName)}">${esc(fileName)}</span>
              <span class="auto-inv-qr-thumb-size">${esc(kbLabel)}</span>
            </div>
            <button type="button" class="auto-invoice-chip-remove auto-inv-qr-thumb-rm" data-qr-remove="${esc(fileId)}" title="Remove captured bill" aria-label="Remove ${esc(fileName)}">&times;</button>
          </div>
        `;
      }).join('');
    }

    function stopTimers() {
      if (pollTimer) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
      if (countdownTimer) {
        clearInterval(countdownTimer);
        countdownTimer = null;
      }
    }

    function markExpired() {
      if (isExpired) return;
      isExpired = true;
      remainingSec = 0;
      stopTimers();
      if (countdownEl) {
        countdownEl.textContent = '00:00';
        countdownEl.classList.remove('medium');
        countdownEl.classList.add('low');
      }
      if (expiredBanner) expiredBanner.style.display = 'flex';
      if (liveDot) liveDot.classList.add('paused');
      if (extractBtn) extractBtn.disabled = true;
    }

    function closeModal(discardSession) {
      if (isClosed) return;
      isClosed = true;
      stopTimers();
      document.removeEventListener('keydown', onEsc);
      backdrop.remove();
      if (discardSession) {
        apiCall(`/api/automation/invoices/capture-sessions/${encodeURIComponent(token)}/close`, {
          method: 'POST',
          body: JSON.stringify({ token })
        }).catch(() => {});
      }
    }

    function onEsc(e) {
      if (e.key === 'Escape') closeModal(true);
    }

    async function pollCaptureSession() {
      if (isClosed || isExpired || inFlightPoll) return;
      if (!document.body.contains(backdrop)) {
        closeModal(false);
        return;
      }
      inFlightPoll = true;
      try {
        const res = await apiCall(`/api/automation/invoices/capture-sessions/${encodeURIComponent(token)}`);
        if (isClosed) return;
        if (!res || !res.ok) {
          if (res && (res.expired || /expired|not found|closed/i.test(String(res.error || '')))) {
            markExpired();
          }
          return;
        }
        const sess = res.session || res.data || res;
        if (sess.expired || sess.status === 'expired') {
          markExpired();
          return;
        }
        const serverRemaining = sess.seconds_remaining ?? sess.expires_in;
        if (serverRemaining != null && Number.isFinite(Number(serverRemaining))) {
          remainingSec = Math.max(0, Math.floor(Number(serverRemaining)));
        }
        files = Array.isArray(sess.files) ? sess.files : (Array.isArray(res.files) ? res.files : []);
        renderThumbList(false);
      } catch (err) {
        if (err && /expired|not found|closed/i.test(String(err.message || ''))) {
          markExpired();
        }
        // Keep polling softly on transient LAN hiccups
      } finally {
        inFlightPoll = false;
      }
    }

    listEl?.addEventListener('click', async (e) => {
      const rmBtn = e.target.closest('[data-qr-remove]');
      if (!rmBtn || rmBtn.disabled) return;
      const fileId = rmBtn.getAttribute('data-qr-remove');
      if (!fileId) return;
      rmBtn.disabled = true;
      try {
        const rmRes = await apiCall('/api/automation/invoices/capture-remove', {
          method: 'POST',
          body: JSON.stringify({ token, file_id: fileId })
        });
        if (!rmRes || !rmRes.ok) {
          notify((rmRes && rmRes.error) || 'Failed to remove captured bill.', 'error');
          rmBtn.disabled = false;
          return;
        }
        files = files.filter((f) => String(f.file_id || f.id || '') !== fileId);
        renderThumbList(true);
      } catch (err) {
        notify(err.message || 'Failed to remove captured bill.', 'error');
        rmBtn.disabled = false;
      }
    });

    const copyBtn = backdrop.querySelector('#qr-cap-copy-btn');
    copyBtn?.addEventListener('click', async () => {
      if (!lanUrl) return;
      const ok = await copyTextToClipboard(lanUrl);
      if (ok) {
        const label = copyBtn.querySelector('span');
        if (label) label.textContent = 'Copied!';
        notify('Capture URL copied to clipboard.', 'success');
        setTimeout(() => {
          if (label && document.body.contains(label)) label.textContent = 'Copy URL';
        }, 1800);
      } else {
        notify('Unable to copy automatically — please copy the URL manually.', 'warning');
      }
    });

    backdrop.querySelector('#qr-cap-x')?.addEventListener('click', () => closeModal(true));
    backdrop.querySelector('#qr-cap-close-btn')?.addEventListener('click', () => closeModal(true));
    backdrop.addEventListener('click', (e) => {
      if (e.target === backdrop) closeModal(true);
    });
    document.addEventListener('keydown', onEsc);

    extractBtn?.addEventListener('click', () => {
      if (!files.length) return;
      const captureCount = files.length;
      closeModal(false);
      handleQrCaptureExtract(token, captureCount, rootContainer, ctx);
    });

    renderThumbList(true);

    countdownTimer = setInterval(() => {
      if (isClosed || !document.body.contains(backdrop)) {
        closeModal(false);
        return;
      }
      remainingSec = Math.max(0, remainingSec - 1);
      if (countdownEl) {
        countdownEl.textContent = formatQrCountdown(remainingSec);
        if (remainingSec <= 120) {
          countdownEl.classList.remove('medium');
          countdownEl.classList.add('low');
        }
      }
      if (remainingSec <= 0) {
        markExpired();
      }
    }, 1000);

    pollTimer = setInterval(pollCaptureSession, 2000);
    pollCaptureSession();
  }

  function confidenceBadge(score) {
    if (score >= 0.85) return { cls: 'high', label: `${Math.round(score * 100)}% High` };
    if (score >= 0.6) return { cls: 'medium', label: `${Math.round(score * 100)}% Med` };
    return { cls: 'low', label: `${Math.round(score * 100)}% Low` };
  }

  function reviewStatusBadge(status, postStatus) {
    if (postStatus === 'posted') return { cls: 'high', label: 'Posted' };
    if (postStatus === 'uncertain') return { cls: 'uncertain', label: 'Uncertain' };
    if (postStatus === 'failed') return { cls: 'low', label: 'Post Failed' };
    if (status === 'approved') return { cls: 'high', label: 'Approved' };
    if (status === 'skipped') return { cls: 'unassigned', label: 'Skipped' };
    if (status === 'needs_review') return { cls: 'medium', label: 'Needs Review' };
    return { cls: 'unassigned', label: 'Pending' };
  }

  // =========================================================================
  // MODALS: STOCK CREATION (4-Col Match) & PARTY LEDGER CREATION
  // =========================================================================
  function showStockCreationModal(prefill, onSuccess) {
    const esc = defaultEscapeHtml;
    const stockItemNames = invoiceState.stockItems.map(stockItemNameOf).filter(Boolean);
    const groupNames = Array.from(new Set(['Primary', ...invoiceState.stockGroups.map((g) => g.Name || g).filter(Boolean)]));
    const categoryNames = Array.from(new Set(['Not Applicable', ...invoiceState.stockCategories.map((c) => c.Name || c).filter(Boolean)]));
    const unitNames = Array.from(new Set([...invoiceState.units.map((u) => u.Name || u.Symbol || u).filter(Boolean), 'Nos', 'Pcs', 'Kg', 'Box', 'Set', 'Mtr', 'Ltr']));

    const backdrop = document.createElement('div');
    backdrop.className = 'auto-inv-modal-backdrop';
    const defDate = (prefill.applicable_date || '').match(/^\d{4}-\d{2}-\d{2}$/) ? prefill.applicable_date : new Date().toISOString().slice(0, 10);

    backdrop.innerHTML = `
      <div class="auto-inv-modal" role="dialog" aria-modal="true" aria-label="Stock creation">
        <div class="auto-inv-modal-head">
          <h3>Stock creation for ${esc(invoiceState.company || 'Tally Company')}</h3>
          <div style="display:flex;align-items:center;gap:10px;">
            <button type="button" class="btn auto-invoice-sm-btn" id="stk-toggle-existing">View Items (${stockItemNames.length})</button>
            <button type="button" class="auto-invoice-chip-remove" id="stk-modal-close" style="font-size:20px;">&times;</button>
          </div>
        </div>

        <div id="stk-existing-drawer" style="display:none;max-height:140px;overflow:auto;padding:10px;border:1px solid var(--line);border-radius:10px;background:rgba(15,23,42,0.03);font-size:12px;">
          <input type="text" id="stk-existing-filter" class="auto-invoice-input" placeholder="Search existing Tally stock items..." style="margin-bottom:8px;padding:6px 9px;" />
          <div id="stk-existing-list" style="display:flex;flex-wrap:wrap;gap:6px;">
            ${stockItemNames.slice(0, 60).map((n) => `<span class="auto-inv-orig-chip">${esc(n)}</span>`).join('') || '<span class="auto-invoice-muted">No stock items loaded from Tally.</span>'}
          </div>
        </div>

        <div class="auto-inv-form-grid-4">
          <div class="auto-inv-field">
            <label><span><span class="auto-inv-req">*</span>Name</span></label>
            <input type="text" id="stk-name" class="auto-invoice-input" value="${esc(prefill.name || '')}" />
          </div>
          <div class="auto-inv-field">
            <label>Description</label>
            <input type="text" id="stk-desc" class="auto-invoice-input" placeholder="Enter description" value="${esc(prefill.description || prefill.name || '')}" />
          </div>
          <div class="auto-inv-field">
            <label>Under</label>
            <input type="text" id="stk-under" class="auto-invoice-input" list="stk-group-list" value="${esc(prefill.parent_group || 'Primary')}" />
            <datalist id="stk-group-list">${groupNames.map((g) => `<option value="${esc(g)}"></option>`).join('')}</datalist>
          </div>
          <div class="auto-inv-field">
            <label>Category</label>
            <input type="text" id="stk-category" class="auto-invoice-input" list="stk-cat-list" value="${esc(prefill.category || 'Not Applicable')}" />
            <datalist id="stk-cat-list">${categoryNames.map((c) => `<option value="${esc(c)}"></option>`).join('')}</datalist>
          </div>

          <div class="auto-inv-field">
            <label>Select unit</label>
            <input type="text" id="stk-unit" class="auto-invoice-input" list="stk-unit-list" value="${esc(prefill.unit || 'Nos')}" />
            <datalist id="stk-unit-list">${unitNames.map((u) => `<option value="${esc(u)}"></option>`).join('')}</datalist>
          </div>
          <div class="auto-inv-field">
            <label>GST Applicable</label>
            <select id="stk-gst-app" class="auto-invoice-select">
              <option value="Applicable" selected>Applicable</option>
              <option value="Not Applicable">Not Applicable</option>
            </select>
          </div>
          <div class="auto-inv-field">
            <label>Set/Alter GST</label>
            <select id="stk-set-gst" class="auto-invoice-select">
              <option value="Yes" selected>Yes</option>
              <option value="No">No</option>
            </select>
          </div>
          <div class="auto-inv-field">
            <label>Type of supply</label>
            <select id="stk-supply" class="auto-invoice-select">
              <option value="Goods" selected>Goods</option>
              <option value="Services">Services</option>
            </select>
          </div>

          <div class="auto-inv-field">
            <label>Taxability</label>
            <select id="stk-taxability" class="auto-invoice-select">
              <option value="Taxable" ${toNum(prefill.gst_rate) > 0 ? 'selected' : ''}>Taxable</option>
              <option value="Exempt">Exempt</option>
              <option value="Nil Rated">Nil Rated</option>
              <option value="Unknown" ${!toNum(prefill.gst_rate) ? 'selected' : ''}>Unknown</option>
            </select>
          </div>
          <div class="auto-inv-field">
            <label><span><span class="auto-inv-req">*</span>Applicable date</span></label>
            <input type="date" id="stk-app-date" class="auto-invoice-input" value="${esc(defDate)}" />
          </div>
          <div class="auto-inv-field">
            <label>HSN / SAC</label>
            <input type="text" id="stk-hsn" class="auto-invoice-input auto-invoice-mono" placeholder="Enter HSN / SAC" value="${esc(prefill.hsn_sac || '')}" />
          </div>
          <div class="auto-inv-field">
            <label>Value (GST Rate %)</label>
            <input type="number" step="0.01" id="stk-rate" class="auto-invoice-input" placeholder="e.g. 5 or 18" value="${esc(prefill.gst_rate || '')}" />
          </div>
        </div>

        <div id="stk-modal-err" class="auto-inv-alert-box err" style="display:none;"></div>

        <div style="display:flex;align-items:center;justify-content:flex-end;gap:10px;border-top:1px solid var(--line);padding-top:12px;">
          <button type="button" class="btn" id="stk-cancel">Cancel</button>
          <button type="button" class="btn btn-primary" id="stk-submit">${ICONS.plus}<span>Create Stock Item in Tally</span></button>
        </div>
      </div>
    `;
    document.body.appendChild(backdrop);

    const closeModal = () => {
      document.removeEventListener('keydown', onEsc);
      backdrop.remove();
    };
    const onEsc = (e) => { if (e.key === 'Escape') closeModal(); };
    document.addEventListener('keydown', onEsc);

    backdrop.querySelector('#stk-modal-close')?.addEventListener('click', closeModal);
    backdrop.querySelector('#stk-cancel')?.addEventListener('click', closeModal);
    backdrop.addEventListener('click', (e) => { if (e.target === backdrop) closeModal(); });

    const drawer = backdrop.querySelector('#stk-existing-drawer');
    backdrop.querySelector('#stk-toggle-existing')?.addEventListener('click', () => {
      drawer.style.display = drawer.style.display === 'none' ? 'block' : 'none';
    });
    backdrop.querySelector('#stk-existing-filter')?.addEventListener('input', (e) => {
      const q = e.target.value.trim().toLowerCase();
      const filtered = stockItemNames.filter((n) => !q || n.toLowerCase().includes(q)).slice(0, 80);
      backdrop.querySelector('#stk-existing-list').innerHTML = filtered.map((n) => `<span class="auto-inv-orig-chip">${esc(n)}</span>`).join('') || '<span class="auto-invoice-muted">No matches</span>';
    });

    const submitBtn = backdrop.querySelector('#stk-submit');
    const errBox = backdrop.querySelector('#stk-modal-err');
    submitBtn?.addEventListener('click', async () => {
      const itemPayload = {
        name: backdrop.querySelector('#stk-name').value.trim(),
        description: backdrop.querySelector('#stk-desc').value.trim(),
        parent_group: backdrop.querySelector('#stk-under').value.trim() || 'Primary',
        category: backdrop.querySelector('#stk-category').value.trim() || 'Not Applicable',
        unit: backdrop.querySelector('#stk-unit').value.trim() || 'Nos',
        gst_applicable: backdrop.querySelector('#stk-gst-app').value,
        set_alter_gst: backdrop.querySelector('#stk-set-gst').value,
        type_of_supply: backdrop.querySelector('#stk-supply').value,
        taxability: backdrop.querySelector('#stk-taxability').value,
        applicable_date: backdrop.querySelector('#stk-app-date').value,
        hsn_sac: backdrop.querySelector('#stk-hsn').value.trim(),
        gst_rate: toNum(backdrop.querySelector('#stk-rate').value)
      };
      if (!itemPayload.name) {
        errBox.style.display = 'flex';
        errBox.textContent = 'Stock Item Name is required.';
        return;
      }
      submitBtn.disabled = true;
      errBox.style.display = 'none';

      let res = await createStockItemsInTally([itemPayload], { allow_similar: false });
      if (!res.ok && res.error && res.error.includes('Similar stock item')) {
        const proceed = await confirmDialog(`${res.error}\n\nCreate "${itemPayload.name}" anyway?`, 'Similar Stock Item Found');
        if (proceed) {
          res = await createStockItemsInTally([itemPayload], { allow_similar: true });
        }
      }
      if (res.ok) {
        closeModal();
        if (typeof onSuccess === 'function') onSuccess(itemPayload.name, itemPayload);
      } else {
        submitBtn.disabled = false;
        errBox.style.display = 'flex';
        errBox.textContent = res.error || 'Could not create stock item.';
      }
    });
  }

  function showPartyLedgerModal(prefill, onSuccess) {
    const esc = defaultEscapeHtml;
    const backdrop = document.createElement('div');
    backdrop.className = 'auto-inv-modal-backdrop';
    const defGroup = prefill.parent_group || (prefill.bill_type === 'Sales' ? 'Sundry Debtors' : 'Sundry Creditors');

    backdrop.innerHTML = `
      <div class="auto-inv-modal" style="max-width:680px;" role="dialog" aria-modal="true" aria-label="Create Party Ledger">
        <div class="auto-inv-modal-head">
          <h3>Create Tally Party Ledger &mdash; ${esc(invoiceState.company || '')}</h3>
          <button type="button" class="auto-invoice-file-rm" id="pty-modal-close" style="font-size:20px;">&times;</button>
        </div>
        <div class="auto-inv-form-grid-3" style="grid-template-columns:1fr 1fr;">
          <div class="auto-inv-field">
            <label><span><span class="auto-inv-req">*</span>Ledger Name</span></label>
            <input type="text" id="pty-name" class="auto-invoice-input" value="${esc(prefill.name || '')}" />
          </div>
          <div class="auto-inv-field">
            <label>Under Group</label>
            <select id="pty-group" class="auto-invoice-select">
              <option value="Sundry Creditors" ${defGroup === 'Sundry Creditors' ? 'selected' : ''}>Sundry Creditors (Suppliers)</option>
              <option value="Sundry Debtors" ${defGroup === 'Sundry Debtors' ? 'selected' : ''}>Sundry Debtors (Customers)</option>
              <option value="Purchase Accounts">Purchase Accounts</option>
              <option value="Sales Accounts">Sales Accounts</option>
              <option value="Indirect Expenses">Indirect Expenses</option>
            </select>
          </div>
          <div class="auto-inv-field">
            <label>GSTIN</label>
            <input type="text" id="pty-gstin" class="auto-invoice-input auto-invoice-mono" value="${esc(prefill.gstin || '')}" placeholder="e.g. 27ABCDE1234F1Z5" />
          </div>
          <div class="auto-inv-field">
            <label>State / Place of Supply</label>
            <input type="text" id="pty-state" class="auto-invoice-input" list="pty-state-list" value="${esc(prefill.state || '')}" />
            <datalist id="pty-state-list">${INDIAN_STATES.map((s) => `<option value="${esc(s.replace(/^\d{2}-/, ''))}"></option>`).join('')}</datalist>
          </div>
          <div class="auto-inv-field">
            <label>Registration Type</label>
            <select id="pty-regtype" class="auto-invoice-select">
              <option value="Regular" ${prefill.gstin ? 'selected' : ''}>Regular</option>
              <option value="Unregistered" ${!prefill.gstin ? 'selected' : ''}>Unregistered</option>
              <option value="Composition">Composition</option>
            </select>
          </div>
          <div class="auto-inv-field">
            <label>PAN Number</label>
            <input type="text" id="pty-pan" class="auto-invoice-input auto-invoice-mono" value="${esc(prefill.pan || '')}" />
          </div>
        </div>
        <div class="auto-inv-field">
          <label>Address</label>
          <input type="text" id="pty-address" class="auto-invoice-input" value="${esc(prefill.address || '')}" />
        </div>
        <div id="pty-modal-err" class="auto-inv-alert-box err" style="display:none;"></div>
        <div style="display:flex;align-items:center;justify-content:flex-end;gap:10px;border-top:1px solid var(--line);padding-top:12px;">
          <button type="button" class="btn" id="pty-cancel">Cancel</button>
          <button type="button" class="btn btn-primary" id="pty-submit">${ICONS.plus}<span>Create Party in Tally</span></button>
        </div>
      </div>
    `;
    document.body.appendChild(backdrop);

    const closeModal = () => { document.removeEventListener('keydown', onEsc); backdrop.remove(); };
    const onEsc = (e) => { if (e.key === 'Escape') closeModal(); };
    document.addEventListener('keydown', onEsc);
    backdrop.querySelector('#pty-modal-close')?.addEventListener('click', closeModal);
    backdrop.querySelector('#pty-cancel')?.addEventListener('click', closeModal);
    backdrop.addEventListener('click', (e) => { if (e.target === backdrop) closeModal(); });

    const submitBtn = backdrop.querySelector('#pty-submit');
    const errBox = backdrop.querySelector('#pty-modal-err');
    submitBtn?.addEventListener('click', async () => {
      const payload = {
        name: backdrop.querySelector('#pty-name').value.trim(),
        parent_group: backdrop.querySelector('#pty-group').value,
        gstin: backdrop.querySelector('#pty-gstin').value.trim().toUpperCase(),
        state: backdrop.querySelector('#pty-state').value.trim().replace(/^\d{2}-/, ''),
        registration_type: backdrop.querySelector('#pty-regtype').value,
        pan: backdrop.querySelector('#pty-pan').value.trim().toUpperCase(),
        address: backdrop.querySelector('#pty-address').value.trim()
      };
      if (!payload.name) {
        errBox.style.display = 'flex';
        errBox.textContent = 'Ledger Name is required.';
        return;
      }
      submitBtn.disabled = true;
      errBox.style.display = 'none';
      const res = await createLedgerInTally(payload);
      if (res.ok) {
        closeModal();
        if (typeof onSuccess === 'function') onSuccess(res.ledger_name || payload.name, payload);
      } else {
        submitBtn.disabled = false;
        errBox.style.display = 'flex';
        errBox.textContent = res.error || 'Could not create ledger.';
      }
    });
  }

  // =========================================================================
  // STEP 2: AI VERIFICATION WORKBENCH (SPLIT PANE + BATCH OVERVIEW)
  // =========================================================================
  function renderInvoiceStep2(body, rootContainer, ctx) {
    const esc = ctx.escapeHtml;
    const fmt = ctx.formatCurrency;

    const totalGrand = invoiceState.invoices.reduce((acc, inv) => acc + toNum(inv.grand_total), 0);
    const ledgerNames = invoiceState.ledgers.map(ledgerNameOf).filter(Boolean);
    const stockItemNames = invoiceState.stockItems.map(stockItemNameOf).filter(Boolean);
    const missingStock = invoiceState.mastersLoaded ? getMissingStockItems(invoiceState.invoices) : [];

    // Status counts for filter bar
    const counts = { all: invoiceState.invoices.length, ready: 0, needs_review: 0, mismatch: 0, missing_masters: 0, approved: 0, skipped: 0, posted: 0, failed: 0 };
    invoiceState.invoices.forEach((inv) => {
      const f = invoiceCategoryFlags(inv);
      if (f.isReady || f.isApproved) counts.ready++;
      if (f.needsReview) counts.needs_review++;
      if (f.hasMismatch) counts.mismatch++;
      if (f.hasMissingMaster) counts.missing_masters++;
      if (f.isApproved) counts.approved++;
      if (f.isSkipped) counts.skipped++;
      if (f.isPosted) counts.posted++;
      if (f.isUncertainOrFailed) counts.failed++;
    });

    const filteredInvoices = filterInvoicesByStatus(invoiceState.invoices, invoiceState.statusFilter);
    let activeInv = filteredInvoices.find((x) => x.id === invoiceState.activeInvoiceId) || filteredInvoices[0] || invoiceState.invoices[0] || null;
    if (activeInv) invoiceState.activeInvoiceId = activeInv.id;

    const filterChips = [
      { k: 'all', label: `All (${counts.all})` },
      { k: 'needs_review', label: `Needs Review (${counts.needs_review})` },
      { k: 'mismatch', label: `Mismatch (${counts.mismatch})` },
      { k: 'missing_masters', label: `Missing Masters (${counts.missing_masters})` },
      { k: 'approved', label: `Approved (${counts.approved})` },
      { k: 'skipped', label: `Skipped (${counts.skipped})` },
      { k: 'posted', label: `Posted (${counts.posted})` }
    ];

    body.innerHTML = `
      <div class="auto-invoice-card">
        <div class="auto-invoice-card-head">
          <div>
            <h3>AI Verification Workbench (${invoiceState.invoices.length} Bills)</h3>
            <p class="auto-invoice-muted">${esc(invoiceState.company)} &middot; ${esc(invoiceState.billType)} Bills &middot; Batch Total: ₹${fmt(totalGrand)}</p>
          </div>
          <div class="auto-invoice-head-btns">
            <div class="auto-invoice-seg small">
              <button type="button" class="auto-invoice-seg-btn ${invoiceState.step2View === 'workbench' ? 'active' : ''}" data-step2-view="workbench">Split Workbench</button>
              <button type="button" class="auto-invoice-seg-btn ${invoiceState.step2View === 'cards' ? 'active' : ''}" data-step2-view="cards">All Bills (${invoiceState.invoices.length})</button>
            </div>
            <button type="button" class="btn auto-invoice-sm-btn" id="auto-inv-wb-refresh-masters">${ICONS.refresh}<span>Masters (${ledgerNames.length})</span></button>
            ${missingStock.length > 0 ? `<button type="button" class="btn auto-invoice-sm-btn" id="auto-inv-wb-create-all-stock">${ICONS.plus}<span>Create Missing Stock (${missingStock.length})</span></button>` : ''}
          </div>
        </div>

        <datalist id="auto-inv-stock-datalist">${stockItemNames.map((n) => `<option value="${esc(n)}"></option>`).join('')}</datalist>
        <datalist id="auto-inv-ledger-datalist">${ledgerNames.map((n) => `<option value="${esc(n)}"></option>`).join('')}</datalist>
        <datalist id="auto-inv-pos-datalist">${INDIAN_STATES.map((s) => `<option value="${esc(s)}"></option>`).join('')}</datalist>

        <div class="auto-inv-filter-bar">
          <div class="auto-inv-filter-chips">
            ${filterChips.map((c) => `
              <button type="button" class="auto-inv-chip ${invoiceState.statusFilter === c.k ? 'active' : ''}" data-inv-filter="${c.k}">${esc(c.label)}</button>
            `).join('')}
          </div>
          <div style="display:flex;gap:8px;align-items:center;">
            <button type="button" class="btn auto-invoice-sm-btn" id="auto-inv-step2-back">Upload More</button>
            <button type="button" class="btn btn-primary auto-invoice-sm-btn" id="auto-inv-step2-next" ${invoiceState.invoices.length === 0 ? 'disabled' : ''}>
              <span>Masters &amp; Validate</span>
              ${ICONS.chevronRight}
            </button>
          </div>
        </div>

        ${invoiceState.invoices.length === 0
          ? '<div class="auto-invoice-empty">No invoices extracted. Go back to upload another file.</div>'
          : (invoiceState.step2View === 'cards'
              ? `<div class="auto-invoice-list">${filteredInvoices.map((inv) => renderInvoiceReviewCard(inv, esc, fmt)).join('') || '<div class="auto-invoice-empty">No bills match this filter.</div>'}</div>`
              : renderSplitWorkbenchHtml(activeInv, filteredInvoices, esc, fmt))}
      </div>
    `;

    // Global filter & view switches
    body.querySelectorAll('[data-step2-view]').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (activeInv && invoiceState.step2View === 'workbench') saveWorkbenchFormIntoState(body, activeInv);
        invoiceState.step2View = btn.getAttribute('data-step2-view');
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelectorAll('[data-inv-filter]').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (activeInv && invoiceState.step2View === 'workbench') saveWorkbenchFormIntoState(body, activeInv);
        invoiceState.statusFilter = btn.getAttribute('data-inv-filter');
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelector('#auto-inv-wb-refresh-masters')?.addEventListener('click', async () => {
      await loadInvoiceMasters(invoiceState.company);
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelector('#auto-inv-wb-create-all-stock')?.addEventListener('click', async () => {
      const ok = await confirmDialog(`Create ${missingStock.length} missing Stock Item(s) in Tally now?`, 'Create Missing Stock Items');
      if (!ok) return;
      const res = await createStockItemsInTally(missingStock, { allow_similar: true });
      if (res && res.ok) renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelector('#auto-inv-step2-back')?.addEventListener('click', () => {
      invoiceState.step = 1;
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelector('#auto-inv-step2-next')?.addEventListener('click', async () => {
      if (activeInv && invoiceState.step2View === 'workbench') {
        saveWorkbenchFormIntoState(body, activeInv);
        await persistInvoiceReview(activeInv, 'save_draft', rootContainer, ctx, true);
      }
      Array.from(invoiceState.editingIds).forEach((id) => saveInlineInvoiceEdits(body, id));
      invoiceState.editingIds.clear();
      invoiceState.step = 3;
      await loadInvoiceMasters(invoiceState.company);
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    if (invoiceState.step2View === 'workbench' && activeInv) {
      bindSplitWorkbenchEvents(body, rootContainer, ctx, activeInv, filteredInvoices);
    } else {
      bindCardOverviewEvents(body, rootContainer, ctx);
    }
  }

  function renderSplitWorkbenchHtml(inv, list, esc, fmt) {
    if (!inv) return '<div class="auto-invoice-empty">No invoices match the selected filter.</div>';
    const curIdx = list.findIndex((x) => x.id === inv.id);
    const pages = inv.source_pages && inv.source_pages.length ? inv.source_pages : [1];
    const safePageIdx = Math.min(Math.max(0, invoiceState.viewerState.pageIdx), pages.length - 1);
    invoiceState.viewerState.pageIdx = safePageIdx;
    const curPageNum = pages[safePageIdx];
    const isLocked = inv.post_status === 'posted';
    const conf = confidenceBadge(inv.confidence);
    const rBadge = reviewStatusBadge(inv.review_status, inv.post_status);
    const totals = computeDisplayTotals(inv);
    const orig = inv.original_extracted || {};
    const recalc = inv.recalculated || {};
    const showProv = invoiceState.showDetailsIds.has(inv.id);
    const vTypes = invoiceState.voucherTypes.length
      ? invoiceState.voucherTypes.map((v) => (typeof v === 'string' ? v : (v.name || v.Name || ''))).filter(Boolean)
      : ['Purchase', 'Sales', 'Journal', 'Debit Note', 'Credit Note'];
    const purchaseSalesLedgers = invoiceState.ledgers
      .filter((l) => /purchase|sales|expense|income/i.test(String(l.Parent || l._PrimaryGroup || l.Name || '')))
      .map(ledgerNameOf).filter(Boolean);
    const defaultPsLedger = (inv.items[0] && inv.items[0].mapped_ledger) || (inv.ledgers[0] && inv.ledgers[0].ledger_name) || purchaseSalesLedgers[0] || inv.bill_type;

    const dotCls = (fName) => {
      const st = (inv.field_status && inv.field_status[fName]) || 'ok';
      return `auto-inv-status-dot ${st}`;
    };

    const mismatchBanner = (recalc.has_mismatch || (inv.validation_errors && inv.validation_errors.length) || (inv.uncertain_fields && inv.uncertain_fields.length)) ? `
      <div class="auto-inv-alert-box warn">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <strong>${ICONS.alert} Verification Notice</strong>
          ${recalc.has_mismatch ? `<span>Extracted Grand: ₹${fmt(orig.grand_total)} vs Recalculated: ₹${fmt(recalc.grand_total)} (Diff ₹${fmt(recalc.difference)})</span>` : ''}
        </div>
        ${inv.handwriting_detected ? `<div>Handwritten invoice detected &mdash; uncertain fields: ${esc((inv.uncertain_fields || []).join(', ') || 'check quantities & totals carefully')}</div>` : ''}
        ${inv.validation_errors && inv.validation_errors.length ? `<div>${esc(inv.validation_errors.join(' · '))}</div>` : ''}
        ${recalc.has_mismatch ? `
          <label style="display:flex;align-items:center;gap:6px;font-weight:600;margin-top:2px;cursor:pointer;">
            <input type="checkbox" id="wb-override-mismatch" ${inv.override_mismatch ? 'checked' : ''} ${isLocked ? 'disabled' : ''} />
            <span>Override arithmetic mismatch and accept values as entered</span>
          </label>
        ` : ''}
      </div>
    ` : '';

    return `
      <div class="auto-inv-bill-strip">
        ${list.map((b, idx) => {
          const fl = invoiceCategoryFlags(b);
          const dot = fl.isPosted ? 'ok' : (fl.needsReview ? 'uncertain' : (fl.isApproved ? 'ok' : 'edited'));
          return `
            <button type="button" class="auto-inv-bill-pill ${b.id === inv.id ? 'active' : ''}" data-wb-select-inv="${esc(b.id)}">
              <span class="auto-inv-status-dot ${dot}"></span>
              <span>#${idx + 1} ${esc(b.invoice_no)}</span>
              <span class="auto-invoice-muted">₹${fmt(b.grand_total)}</span>
            </button>
          `;
        }).join('')}
      </div>

      <div class="auto-inv-workbench" data-wb-invoice="${esc(inv.id)}">
        <!-- LEFT PANE: ORIGINAL DOCUMENT VIEWER -->
        <div class="auto-inv-viewer">
          <div class="auto-inv-viewer-toolbar">
            <div class="auto-inv-viewer-group">
              <button type="button" class="btn auto-invoice-sm-btn" id="wb-page-prev" ${safePageIdx <= 0 ? 'disabled' : ''}>&lt;</button>
              <span>Page ${safePageIdx + 1} of ${pages.length}</span>
              <button type="button" class="btn auto-invoice-sm-btn" id="wb-page-next" ${safePageIdx >= pages.length - 1 ? 'disabled' : ''}>&gt;</button>
            </div>
            <div class="auto-inv-viewer-group">
              <button type="button" class="btn auto-invoice-sm-btn" id="wb-zoom-out" title="Zoom out">-</button>
              <span>${invoiceState.viewerState.fitWidth ? 'Fit' : `${Math.round(invoiceState.viewerState.zoom * 100)}%`}</span>
              <button type="button" class="btn auto-invoice-sm-btn" id="wb-zoom-in" title="Zoom in">+</button>
              <button type="button" class="btn auto-invoice-sm-btn" id="wb-rotate" title="Rotate 90°">↻</button>
              <button type="button" class="btn auto-invoice-sm-btn" id="wb-fullscreen" title="Fullscreen preview">⤢</button>
            </div>
          </div>
          <div class="auto-inv-viewer-toolbar" style="background:transparent;">
            <span class="auto-invoice-muted" style="max-width:58%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(inv.filename)}">
              ${esc(inv.filename || 'Uploaded Document')} (Pg ${pages.join(',')})
            </span>
            <div class="auto-inv-viewer-group">
              ${inv.doc_id ? `<button type="button" class="btn auto-invoice-sm-btn" id="wb-download-orig">${ICONS.download}<span>Orig</span></button>` : ''}
              <button type="button" class="btn auto-invoice-sm-btn" id="wb-retry-ai" ${isLocked || !inv.doc_id ? 'disabled' : ''}>${ICONS.refresh}<span>Retry AI</span></button>
            </div>
          </div>
          <div class="auto-inv-viewer-canvas" id="wb-viewer-canvas">
            ${inv.doc_id && ['pdf', 'png', 'jpg', 'jpeg', 'webp'].includes(String(inv.file_format || '').toLowerCase())
              ? `<div id="wb-img-holder" style="text-align:center;width:100%;"><span class="auto-invoice-muted">Rendering page ${curPageNum}...</span></div>`
              : `<div style="padding:32px;text-align:center;color:var(--tx2);"><strong>${esc(String(inv.file_format || 'TABLE').toUpperCase())} Import</strong><br/>Tabular source row from ${esc(inv.filename)}</div>`}
          </div>
        </div>

        <!-- RIGHT PANE: STRUCTURED ACCOUNTING ENTRY FORM (SCREENSHOT 2 WORKFLOW) -->
        <div class="auto-inv-form-pane">
          <div class="auto-inv-form-topbar">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <span class="auto-badge ${rBadge.cls}">${esc(rBadge.label)}</span>
              <span class="auto-badge ${conf.cls}">${esc(conf.label)}</span>
              ${inv.handwriting_detected ? '<span class="auto-badge uncertain">Handwritten</span>' : ''}
              ${isLocked ? '<span class="auto-badge high">Locked (Posted)</span>' : ''}
            </div>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <div class="auto-invoice-seg small">
                <button type="button" class="auto-invoice-seg-btn ${inv.mode === 'Accounting Invoice' ? 'active' : ''}" data-wb-mode="Accounting Invoice" ${isLocked ? 'disabled' : ''}>Accounting Invoice</button>
                <button type="button" class="auto-invoice-seg-btn ${inv.mode === 'Item Invoice' ? 'active' : ''}" data-wb-mode="Item Invoice" ${isLocked ? 'disabled' : ''}>Item Invoice</button>
              </div>
              <button type="button" class="btn auto-invoice-sm-btn" id="wb-prev-inv" ${curIdx <= 0 ? 'disabled' : ''}>&lt; Prev</button>
              <button type="button" class="btn auto-invoice-sm-btn" id="wb-next-inv" ${curIdx >= list.length - 1 ? 'disabled' : ''}>Next &gt;</button>
            </div>
          </div>

          ${mismatchBanner}

          <!-- Row 1: Voucher Type / Voucher No / Voucher Date -->
          <div class="auto-inv-form-grid-3">
            <div class="auto-inv-field">
              <label><span><span class="auto-inv-req">*</span>Voucher Type</span><span class="auto-inv-status-dot ok"></span></label>
              <select id="wb-voucher-type" class="auto-invoice-select" ${isLocked ? 'disabled' : ''}>
                ${Array.from(new Set([inv.voucher_type, ...vTypes])).filter(Boolean).map((vt) => `<option value="${esc(vt)}" ${vt === inv.voucher_type ? 'selected' : ''}>${esc(vt)}</option>`).join('')}
              </select>
            </div>
            <div class="auto-inv-field">
              <label>
                <span><span class="auto-inv-req">*</span>Voucher No.</span>
                <span style="display:inline-flex;align-items:center;gap:4px;">
                  ${orig.invoice_no && orig.invoice_no !== inv.invoice_no ? `<button type="button" class="auto-inv-orig-chip" data-reset-orig="invoice_no" title="Reset to extracted '${esc(orig.invoice_no)}'">↺</button>` : ''}
                  <span class="${dotCls('invoice_no')}"></span>
                </span>
              </label>
              <input type="text" id="wb-invoice-no" class="auto-invoice-input" value="${esc(inv.invoice_no)}" ${isLocked ? 'disabled' : ''} />
            </div>
            <div class="auto-inv-field">
              <label><span><span class="auto-inv-req">*</span>Voucher Date</span><span class="${dotCls('invoice_date')}"></span></label>
              <input type="text" id="wb-invoice-date" class="auto-invoice-input" placeholder="YYYY-MM-DD" value="${esc(inv.invoice_date)}" ${isLocked ? 'disabled' : ''} />
            </div>
          </div>

          <!-- Row 2: Party Name (with View Details + Create Party), GSTIN, Purchase/Sales Ledger, POS -->
          <div class="auto-inv-form-grid-3" style="grid-template-columns:1.35fr 1fr 1fr;">
            <div class="auto-inv-field">
              <label>
                <span><span class="auto-inv-req">*</span>Party Name</span>
                <button type="button" style="background:none;border:none;color:var(--pc,#4338ca);font-size:11px;font-weight:600;cursor:pointer;padding:0;" id="wb-toggle-details">
                  ${showProv ? 'Hide Details' : 'View Party Details &amp; Audit'}
                </button>
              </label>
              <div class="auto-inv-item-map-row">
                <input type="text" id="wb-party-ledger" class="auto-invoice-input" list="auto-inv-ledger-datalist" value="${esc(inv.party_ledger || inv.party_name)}" placeholder="Map Tally party ledger..." ${isLocked ? 'disabled' : ''} />
                <button type="button" class="auto-inv-plus-inline" id="wb-create-party-btn" title="Create Party Ledger in Tally" ${isLocked ? 'disabled' : ''}>${ICONS.plus}</button>
              </div>
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:2px;">
                ${inv.party_name ? `<span class="auto-inv-orig-chip" title="Extracted party name">Extracted: ${esc(inv.party_name)}</span>` : ''}
                ${hasTallyLedger(inv.party_ledger)
                  ? `<span class="auto-badge high" style="padding:1px 6px;font-size:10.5px;">In Tally</span>`
                  : `<span class="auto-badge medium" style="padding:1px 6px;font-size:10.5px;">Not in Tally</span>`}
              </div>
            </div>
            <div class="auto-inv-field">
              <label><span>GST Number</span><span class="${dotCls('party_gstin')}"></span></label>
              <input type="text" id="wb-party-gstin" class="auto-invoice-input auto-invoice-mono" value="${esc(inv.party_gstin)}" placeholder="15-digit GSTIN" ${isLocked ? 'disabled' : ''} />
            </div>
            <div class="auto-inv-field">
              <label><span>Place of Supply</span><span class="${dotCls('place_of_supply')}"></span></label>
              <input type="text" id="wb-pos" class="auto-invoice-input" list="auto-inv-pos-datalist" value="${esc(inv.place_of_supply)}" placeholder="e.g. 09-Uttar Pradesh" ${isLocked ? 'disabled' : ''} />
            </div>
          </div>

          <div class="auto-inv-form-grid-3" style="grid-template-columns:1fr 1fr 1fr;">
            <div class="auto-inv-field">
              <label><span><span class="auto-inv-req">*</span>${esc(inv.bill_type === 'Sales' ? 'Sales Ledger' : 'Purchase Ledger')}</span></label>
              <input type="text" id="wb-ps-ledger" class="auto-invoice-input" list="auto-inv-ledger-datalist" value="${esc(defaultPsLedger)}" ${isLocked ? 'disabled' : ''} />
            </div>
            <div class="auto-inv-field">
              <label><span>Reference / PO No.</span></label>
              <input type="text" id="wb-po-number" class="auto-invoice-input" value="${esc(inv.po_number || inv.reference_no)}" ${isLocked ? 'disabled' : ''} />
            </div>
            <div class="auto-inv-field">
              <label><span>Extracted Party (Editable)</span></label>
              <input type="text" id="wb-party-name" class="auto-invoice-input" value="${esc(inv.party_name)}" ${isLocked ? 'disabled' : ''} />
            </div>
          </div>

          ${showProv ? `
            <div class="auto-inv-alert-box" style="background:rgba(15,23,42,0.03);border:1px solid var(--line);color:var(--tx);">
              <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;">
                <strong>Provenance &amp; Master Suggestions</strong>
                <span class="auto-invoice-muted">Source: ${esc(inv.extraction_source)} &middot; PAN: ${esc(inv.party_pan || 'N/A')}</span>
              </div>
              <div class="auto-invoice-muted">Address: ${esc(inv.party_address || 'Not captured')} | Match: ${esc((inv.matching_meta && inv.matching_meta.party_reason) || 'N/A')}</div>
              ${inv.suggested_parties && inv.suggested_parties.length ? `
                <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
                  <span style="font-size:11px;font-weight:600;">Suggested Tally Ledgers:</span>
                  ${inv.suggested_parties.slice(0, 4).map((sp) => `
                    <button type="button" class="auto-inv-chip" data-pick-party="${esc(sp.name)}">${esc(sp.name)} (${Math.round(sp.confidence * 100)}%)</button>
                  `).join('')}
                </div>
              ` : ''}
            </div>
          ` : ''}

          <!-- ITEM DETAILS TABLE -->
          ${inv.mode === 'Item Invoice' ? `
            <div>
              <div class="auto-inv-section-title">
                <span>Item Details</span>
                ${!isLocked ? `<button type="button" class="btn auto-invoice-sm-btn" id="wb-add-item">${ICONS.plus}<span>Add Item</span></button>` : ''}
              </div>
              <div class="auto-table-wrap">
                <table class="auto-table auto-invoice-item-table">
                  <thead>
                    <tr>
                      <th style="width:36px;">Sr</th>
                      <th>*Item Name / Tally Stock Mapping</th>
                      <th style="width:82px;">HSN</th>
                      <th class="num" style="width:76px;">Qty</th>
                      <th class="num" style="width:86px;">Rate</th>
                      <th class="num" style="width:98px;">Amount</th>
                      <th class="num" style="width:66px;">GST%</th>
                      <th style="width:34px;"></th>
                    </tr>
                  </thead>
                  <tbody>
                    ${inv.items.map((it, idx) => {
                      const mappedName = it.mapped_stock_item || it.name || '';
                      const inTally = hasTallyStockItem(mappedName);
                      const origIt = (orig.line_items && orig.line_items[idx]) || {};
                      return `
                        <tr data-wb-item-idx="${idx}">
                          <td>${idx + 1}</td>
                          <td>
                            <div class="auto-inv-item-cell-stack">
                              ${it.name ? `<span class="auto-inv-orig-chip" title="${esc(origIt.description || it.name)}">${esc(it.name)}</span>` : ''}
                              <div class="auto-inv-item-map-row">
                                <input type="text" class="auto-invoice-cell-input" list="auto-inv-stock-datalist" data-wb-col="mapped_stock_item" value="${esc(mappedName)}" placeholder="Map Tally stock item..." ${isLocked ? 'disabled' : ''} />
                                <button type="button" class="auto-inv-plus-inline" data-wb-create-stock="${idx}" title="Create Stock Item in Tally" ${isLocked ? 'disabled' : ''}>${ICONS.plus}</button>
                              </div>
                              <div style="font-size:10.5px;">
                                ${inTally
                                  ? '<span style="color:var(--ok,#15803d);font-weight:600;">Matched in Tally</span>'
                                  : '<span style="color:var(--wn,#b45309);font-weight:600;">Not in Tally (click +)</span>'}
                              </div>
                            </div>
                          </td>
                          <td><input type="text" class="auto-invoice-cell-input w-sm auto-invoice-mono" data-wb-col="hsn" value="${esc(it.hsn)}" ${isLocked ? 'disabled' : ''} /></td>
                          <td class="num"><input type="number" step="any" class="auto-invoice-cell-input w-xs num" data-wb-col="qty" value="${it.qty}" ${isLocked ? 'disabled' : ''} /></td>
                          <td class="num"><input type="number" step="any" class="auto-invoice-cell-input w-sm num" data-wb-col="rate" value="${it.rate}" ${isLocked ? 'disabled' : ''} /></td>
                          <td class="num"><input type="number" step="any" class="auto-invoice-cell-input w-sm num" data-wb-col="taxable" value="${it.taxable}" ${isLocked ? 'disabled' : ''} /></td>
                          <td class="num"><input type="number" step="any" class="auto-invoice-cell-input w-xs num" data-wb-col="gst_rate" value="${it.gst_rate}" ${isLocked ? 'disabled' : ''} /></td>
                          <td>${!isLocked ? `<button type="button" class="auto-invoice-icon-danger" data-wb-del-item="${idx}" title="Delete item">${ICONS.trash}</button>` : ''}</td>
                        </tr>
                      `;
                    }).join('')}
                  </tbody>
                </table>
              </div>
            </div>
          ` : `
            <div>
              <div class="auto-inv-section-title">
                <span>Accounting Ledger Entries</span>
                ${!isLocked ? `<button type="button" class="btn auto-invoice-sm-btn" id="wb-add-acct-ledger">${ICONS.plus}<span>Add Ledger</span></button>` : ''}
              </div>
              <div class="auto-table-wrap">
                <table class="auto-table">
                  <thead><tr><th>Sr</th><th>Ledger Name</th><th class="num">Amount</th><th style="width:36px;"></th></tr></thead>
                  <tbody>
                    ${(inv.ledgers && inv.ledgers.length ? inv.ledgers : [{ ledger_name: defaultPsLedger, amount: inv.taxable_total }]).map((lr, lIdx) => `
                      <tr data-wb-acct-idx="${lIdx}">
                        <td>${lIdx + 1}</td>
                        <td><input type="text" class="auto-invoice-cell-input" list="auto-inv-ledger-datalist" data-wb-acct-col="ledger_name" value="${esc(lr.ledger_name || '')}" ${isLocked ? 'disabled' : ''} /></td>
                        <td class="num"><input type="number" step="0.01" class="auto-invoice-cell-input w-sm num" data-wb-acct-col="amount" value="${toNum(lr.amount)}" ${isLocked ? 'disabled' : ''} /></td>
                        <td>${!isLocked ? `<button type="button" class="auto-invoice-icon-danger" data-wb-del-acct="${lIdx}">${ICONS.trash}</button>` : ''}</td>
                      </tr>
                    `).join('')}
                  </tbody>
                </table>
              </div>
            </div>
          `}

          <!-- LEDGER DETAILS (FREIGHT / PACKING / DISCOUNT) -->
          <div>
            <div class="auto-inv-section-title">
              <span>Ledger Details (Freight / Packing / Discount)</span>
              ${!isLocked ? `<button type="button" class="btn auto-invoice-sm-btn" id="wb-add-charge">${ICONS.plus}<span>Add Charge</span></button>` : ''}
            </div>
            ${inv.charges && inv.charges.length ? `
              <div class="auto-table-wrap">
                <table class="auto-table">
                  <thead><tr><th>Sr</th><th>Charge / Ledger Name</th><th class="num">Amount</th><th style="width:36px;"></th></tr></thead>
                  <tbody>
                    ${inv.charges.map((ch, cIdx) => `
                      <tr data-wb-charge-idx="${cIdx}">
                        <td>${cIdx + 1}</td>
                        <td><input type="text" class="auto-invoice-cell-input" list="auto-inv-ledger-datalist" data-wb-charge-col="label" value="${esc(ch.ledger_name || ch.label || '')}" ${isLocked ? 'disabled' : ''} /></td>
                        <td class="num"><input type="number" step="0.01" class="auto-invoice-cell-input w-sm num" data-wb-charge-col="amount" value="${toNum(ch.amount)}" ${isLocked ? 'disabled' : ''} /></td>
                        <td>${!isLocked ? `<button type="button" class="auto-invoice-icon-danger" data-wb-del-charge="${cIdx}">${ICONS.trash}</button>` : ''}</td>
                      </tr>
                    `).join('')}
                  </tbody>
                </table>
              </div>
            ` : `<div class="auto-invoice-muted" style="font-size:12px;">No extra freight, packing, or round charges on this invoice.</div>`}
          </div>

          <!-- TAX LEDGER DETAILS -->
          <div>
            <div class="auto-inv-section-title"><span>Tax Ledger Details</span></div>
            <div class="auto-inv-form-grid-4">
              <div class="auto-inv-field"><label>CGST</label><input type="number" step="0.01" id="wb-cgst-total" class="auto-invoice-input num" value="${totals.cgstSum}" ${isLocked ? 'disabled' : ''} /></div>
              <div class="auto-inv-field"><label>SGST</label><input type="number" step="0.01" id="wb-sgst-total" class="auto-invoice-input num" value="${totals.sgstSum}" ${isLocked ? 'disabled' : ''} /></div>
              <div class="auto-inv-field"><label>IGST</label><input type="number" step="0.01" id="wb-igst-total" class="auto-invoice-input num" value="${totals.igstSum}" ${isLocked ? 'disabled' : ''} /></div>
              <div class="auto-inv-field"><label>Round Off</label><input type="number" step="0.01" id="wb-round-off" class="auto-invoice-input num" value="${toNum(inv.round_off)}" ${isLocked ? 'disabled' : ''} /></div>
            </div>
          </div>

          <!-- NARRATION & TOTALS SUMMARY SPLIT -->
          <div class="auto-inv-totals-split">
            <div class="auto-inv-field">
              <label>Narration / Verification Note</label>
              <textarea id="wb-narration" rows="3" class="auto-invoice-input" placeholder="Add Narration or verification remarks..." ${isLocked ? 'disabled' : ''}>${esc(inv.narration || '')}</textarea>
            </div>
            <div class="auto-inv-totals-box">
              <div class="auto-inv-totals-row"><span>Sub Total</span><strong>₹${fmt(totals.taxableSum)}</strong></div>
              ${totals.chargesSum ? `<div class="auto-inv-totals-row"><span>Charges</span><strong>₹${fmt(totals.chargesSum)}</strong></div>` : ''}
              <div class="auto-inv-totals-row"><span>Tax Amount</span><strong>₹${fmt(totals.taxSum)}</strong></div>
              <div class="auto-inv-totals-row"><span>Round Off</span><strong>₹${fmt(inv.round_off)}</strong></div>
              <div class="auto-inv-totals-row grand"><span>Total</span><span>₹${fmt(inv.grand_total)}</span></div>
            </div>
          </div>

          <!-- WORKBENCH ACTIONS -->
          <div class="auto-invoice-actions" style="border-top:1px solid var(--line);padding-top:12px;">
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <button type="button" class="btn auto-invoice-sm-btn" id="wb-skip-btn" ${isLocked ? 'disabled' : ''}>Skip Bill</button>
              <button type="button" class="btn auto-invoice-sm-btn" id="wb-save-draft-btn" ${isLocked ? 'disabled' : ''}>Save Draft</button>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <button type="button" class="btn btn-primary auto-invoice-sm-btn" id="wb-approve-next-btn" ${isLocked ? 'disabled' : ''}>
                ${ICONS.check}<span>Save &amp; Approve</span>
              </button>
              <button type="button" class="btn btn-primary auto-invoice-sm-btn" id="wb-save-sync-btn" ${isLocked || invoiceState.isPosting ? 'disabled' : ''}>
                ${ICONS.send}<span>Save &amp; Sync</span>
              </button>
            </div>
          </div>
        </div>
      </div>
    `;
  }

  function saveWorkbenchFormIntoState(body, inv) {
    const wb = body.querySelector('.auto-inv-workbench');
    if (!wb || !inv || inv.post_status === 'posted') return;
    const val = (sel) => wb.querySelector(sel)?.value ?? null;

    const vtype = val('#wb-voucher-type'); if (vtype !== null) inv.voucher_type = vtype.trim();
    const ino = val('#wb-invoice-no'); if (ino !== null) inv.invoice_no = ino.trim();
    const idate = val('#wb-invoice-date'); if (idate !== null) inv.invoice_date = idate.trim();
    const pledger = val('#wb-party-ledger'); if (pledger !== null) inv.party_ledger = pledger.trim();
    const pgst = val('#wb-party-gstin'); if (pgst !== null) inv.party_gstin = pgst.trim().toUpperCase();
    const pos = val('#wb-pos'); if (pos !== null) inv.place_of_supply = pos.trim();
    const poNo = val('#wb-po-number'); if (poNo !== null) { inv.po_number = poNo.trim(); inv.reference_no = poNo.trim(); }
    const pName = val('#wb-party-name'); if (pName !== null) inv.party_name = pName.trim();
    const psLedger = val('#wb-ps-ledger')?.trim();
    const narr = val('#wb-narration'); if (narr !== null) inv.narration = narr.trim();

    const roEl = wb.querySelector('#wb-round-off');
    if (roEl) inv.round_off = toNum(roEl.value);
    const ovrEl = wb.querySelector('#wb-override-mismatch');
    if (ovrEl) inv.override_mismatch = Boolean(ovrEl.checked);

    const cgstEl = wb.querySelector('#wb-cgst-total');
    const sgstEl = wb.querySelector('#wb-sgst-total');
    const igstEl = wb.querySelector('#wb-igst-total');
    const headerCg = cgstEl ? toNum(cgstEl.value) : toNum(inv.cgst_total);
    const headerSg = sgstEl ? toNum(sgstEl.value) : toNum(inv.sgst_total);
    const headerIg = igstEl ? toNum(igstEl.value) : toNum(inv.igst_total);

    if (inv.mode === 'Item Invoice') {
      wb.querySelectorAll('tr[data-wb-item-idx]').forEach((tr) => {
        const idx = Number(tr.getAttribute('data-wb-item-idx'));
        const it = inv.items[idx];
        if (!it) return;
        const mStock = tr.querySelector('[data-wb-col="mapped_stock_item"]')?.value.trim() ?? it.mapped_stock_item;
        it.mapped_stock_item = mStock;
        it.stock_item_exists = hasTallyStockItem(mStock);
        it.hsn = tr.querySelector('[data-wb-col="hsn"]')?.value.trim() ?? it.hsn;
        it.qty = toNum(tr.querySelector('[data-wb-col="qty"]')?.value ?? it.qty);
        it.rate = toNum(tr.querySelector('[data-wb-col="rate"]')?.value ?? it.rate);
        it.taxable = toNum(tr.querySelector('[data-wb-col="taxable"]')?.value ?? it.taxable);
        it.gst_rate = toNum(tr.querySelector('[data-wb-col="gst_rate"]')?.value ?? it.gst_rate);
        if (psLedger) it.mapped_ledger = psLedger;
      });
      const curItemCg = round2(inv.items.reduce((a, b) => a + toNum(b.cgst), 0));
      const curItemSg = round2(inv.items.reduce((a, b) => a + toNum(b.sgst), 0));
      const curItemIg = round2(inv.items.reduce((a, b) => a + toNum(b.igst), 0));
      if (Math.abs(headerCg - curItemCg) > 0.01 && inv.items.length) {
        inv.items[0].cgst = round2(toNum(inv.items[0].cgst) + (headerCg - curItemCg));
      }
      if (Math.abs(headerSg - curItemSg) > 0.01 && inv.items.length) {
        inv.items[0].sgst = round2(toNum(inv.items[0].sgst) + (headerSg - curItemSg));
      }
      if (Math.abs(headerIg - curItemIg) > 0.01 && inv.items.length) {
        inv.items[0].igst = round2(toNum(inv.items[0].igst) + (headerIg - curItemIg));
      }
    } else {
      const nextLedgers = [];
      wb.querySelectorAll('tr[data-wb-acct-idx]').forEach((tr) => {
        const lname = tr.querySelector('[data-wb-acct-col="ledger_name"]')?.value.trim() || '';
        const amt = toNum(tr.querySelector('[data-wb-acct-col="amount"]')?.value || 0);
        if (lname || amt) nextLedgers.push({ ledger_name: lname, amount: amt });
      });
      inv.ledgers = nextLedgers;
      inv.cgst_total = headerCg;
      inv.sgst_total = headerSg;
      inv.igst_total = headerIg;
    }

    const nextCharges = [];
    wb.querySelectorAll('tr[data-wb-charge-idx]').forEach((tr) => {
      const lbl = tr.querySelector('[data-wb-charge-col="label"]')?.value.trim() || '';
      const amt = toNum(tr.querySelector('[data-wb-charge-col="amount"]')?.value || 0);
      if (lbl || amt !== 0) nextCharges.push({ label: lbl, ledger_name: lbl, amount: amt });
    });
    if (wb.querySelector('tr[data-wb-charge-idx]') || (inv.charges && inv.charges.length === 0)) {
      inv.charges = nextCharges;
    }

    recalcInvoiceTotals(inv);
  }

  async function persistInvoiceReview(inv, action, rootContainer, ctx, silent = false) {
    try {
      const res = await apiCall(`/api/automation/invoices/${encodeURIComponent(inv.id)}/review`, {
        method: 'POST',
        body: JSON.stringify({
          session_id: invoiceState.sessionId,
          action,
          override_mismatch: Boolean(inv.override_mismatch),
          note: inv.review_note || '',
          invoice: inv
        })
      });
      if (!res || !res.ok) {
        if (!silent) notify((res && res.error) || 'Could not update invoice review status', 'error');
        return false;
      }
      if (res.invoice) {
        const idx = invoiceState.invoices.findIndex((x) => x.id === inv.id);
        if (idx >= 0) {
          invoiceState.invoices[idx] = normalizeInvoice(res.invoice, idx, invoiceState.defaultMode, invoiceState.billType);
        }
      }
      if (!silent) {
        const msgMap = { approve: 'Invoice approved.', skip: 'Invoice marked as skipped.', save_draft: 'Draft saved.' };
        notify(msgMap[action] || 'Saved.', 'success');
      }
      return true;
    } catch (err) {
      if (!silent) notify(err.message || 'Save failed', 'error');
      return false;
    }
  }

  function bindSplitWorkbenchEvents(body, rootContainer, ctx, inv, list) {
    const pages = inv.source_pages && inv.source_pages.length ? inv.source_pages : [1];
    const imgHolder = body.querySelector('#wb-img-holder');
    const curPageNum = pages[invoiceState.viewerState.pageIdx] || 1;
    if (imgHolder && inv.doc_id) {
      const dpi = invoiceState.viewerState.zoom >= 1.5 ? 200 : 160;
      fetchPreviewBlobUrl(inv.doc_id, curPageNum, dpi, invoiceState.viewerState.rotation)
        .then((objUrl) => {
          if (!imgHolder.isConnected) return;
          const widthStyle = invoiceState.viewerState.fitWidth
            ? 'width:100%;height:auto;'
            : `width:${Math.round(invoiceState.viewerState.zoom * 100)}%;max-width:none;height:auto;`;
          imgHolder.innerHTML = `<img src="${objUrl}" alt="Invoice Page ${curPageNum}" class="auto-inv-viewer-img" style="${widthStyle}" />`;
        })
        .catch((err) => {
          if (imgHolder.isConnected) {
            imgHolder.innerHTML = `<div style="padding:24px;color:var(--er,#b91c1c);font-size:12px;">Preview unavailable: ${defaultEscapeHtml(err.message || '')}</div>`;
          }
        });
    }

    body.querySelectorAll('[data-wb-select-inv]').forEach((btn) => {
      btn.addEventListener('click', () => {
        saveWorkbenchFormIntoState(body, inv);
        invoiceState.activeInvoiceId = btn.getAttribute('data-wb-select-inv');
        invoiceState.viewerState.pageIdx = 0;
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    const curIdx = list.findIndex((x) => x.id === inv.id);
    body.querySelector('#wb-prev-inv')?.addEventListener('click', () => {
      if (curIdx > 0) {
        saveWorkbenchFormIntoState(body, inv);
        invoiceState.activeInvoiceId = list[curIdx - 1].id;
        invoiceState.viewerState.pageIdx = 0;
        renderBulkInvoiceWizard(rootContainer, ctx);
      }
    });
    body.querySelector('#wb-next-inv')?.addEventListener('click', () => {
      if (curIdx < list.length - 1) {
        saveWorkbenchFormIntoState(body, inv);
        invoiceState.activeInvoiceId = list[curIdx + 1].id;
        invoiceState.viewerState.pageIdx = 0;
        renderBulkInvoiceWizard(rootContainer, ctx);
      }
    });

    body.querySelector('#wb-page-prev')?.addEventListener('click', () => {
      if (invoiceState.viewerState.pageIdx > 0) {
        saveWorkbenchFormIntoState(body, inv);
        invoiceState.viewerState.pageIdx--;
        renderBulkInvoiceWizard(rootContainer, ctx);
      }
    });
    body.querySelector('#wb-page-next')?.addEventListener('click', () => {
      if (invoiceState.viewerState.pageIdx < pages.length - 1) {
        saveWorkbenchFormIntoState(body, inv);
        invoiceState.viewerState.pageIdx++;
        renderBulkInvoiceWizard(rootContainer, ctx);
      }
    });
    body.querySelector('#wb-zoom-in')?.addEventListener('click', () => {
      saveWorkbenchFormIntoState(body, inv);
      invoiceState.viewerState.fitWidth = false;
      invoiceState.viewerState.zoom = Math.min(2.4, round2(invoiceState.viewerState.zoom + 0.25));
      renderBulkInvoiceWizard(rootContainer, ctx);
    });
    body.querySelector('#wb-zoom-out')?.addEventListener('click', () => {
      saveWorkbenchFormIntoState(body, inv);
      invoiceState.viewerState.fitWidth = false;
      invoiceState.viewerState.zoom = Math.max(0.6, round2(invoiceState.viewerState.zoom - 0.25));
      if (invoiceState.viewerState.zoom <= 1) invoiceState.viewerState.fitWidth = true;
      renderBulkInvoiceWizard(rootContainer, ctx);
    });
    body.querySelector('#wb-rotate')?.addEventListener('click', () => {
      saveWorkbenchFormIntoState(body, inv);
      invoiceState.viewerState.rotation = (invoiceState.viewerState.rotation + 90) % 360;
      renderBulkInvoiceWizard(rootContainer, ctx);
    });
    body.querySelector('#wb-fullscreen')?.addEventListener('click', async () => {
      if (!inv.doc_id) return;
      try {
        const objUrl = await fetchPreviewBlobUrl(inv.doc_id, curPageNum, 220, invoiceState.viewerState.rotation);
        const lb = document.createElement('div');
        lb.className = 'auto-inv-modal-backdrop';
        lb.innerHTML = `<div class="auto-inv-modal" style="max-width:96vw;width:auto;padding:12px;"><div class="auto-inv-modal-head"><h3>${defaultEscapeHtml(inv.filename)} &mdash; Page ${curPageNum}</h3><button type="button" class="auto-invoice-file-rm" style="font-size:22px;">&times;</button></div><img src="${objUrl}" style="max-height:82vh;max-width:92vw;border-radius:6px;" /></div>`;
        lb.addEventListener('click', (e) => { if (e.target === lb || e.target.classList.contains('auto-invoice-file-rm')) lb.remove(); });
        document.body.appendChild(lb);
      } catch (err) {
        notify(err.message || 'Could not load high-res preview', 'error');
      }
    });
    body.querySelector('#wb-download-orig')?.addEventListener('click', () => downloadOriginalDocument(inv.doc_id, inv.filename));

    body.querySelector('#wb-retry-ai')?.addEventListener('click', async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const res = await apiCall(`/api/automation/invoices/${encodeURIComponent(inv.id)}/retry-extract`, { method: 'POST', body: '{}' });
        if (!res || !res.ok) {
          notify((res && res.error) || 'AI retry extraction failed', 'error');
          btn.disabled = false;
          return;
        }
        const idx = invoiceState.invoices.findIndex((x) => x.id === inv.id);
        if (idx >= 0 && res.invoice) {
          invoiceState.invoices[idx] = normalizeInvoice(res.invoice, idx, invoiceState.defaultMode, invoiceState.billType);
        }
        notify('Invoice re-extracted with AI.', 'success');
        renderBulkInvoiceWizard(rootContainer, ctx);
      } catch (err) {
        btn.disabled = false;
        notify(err.message || 'Retry failed', 'error');
      }
    });

    body.querySelectorAll('[data-wb-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        saveWorkbenchFormIntoState(body, inv);
        inv.mode = btn.getAttribute('data-wb-mode');
        if (inv.mode === 'Accounting Invoice' && (!inv.ledgers || !inv.ledgers.length)) {
          inv.ledgers = [{ ledger_name: body.querySelector('#wb-ps-ledger')?.value.trim() || inv.bill_type, amount: inv.taxable_total }];
        }
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelector('#wb-toggle-details')?.addEventListener('click', () => {
      saveWorkbenchFormIntoState(body, inv);
      if (invoiceState.showDetailsIds.has(inv.id)) invoiceState.showDetailsIds.delete(inv.id);
      else invoiceState.showDetailsIds.add(inv.id);
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelectorAll('[data-pick-party]').forEach((btn) => {
      btn.addEventListener('click', () => {
        saveWorkbenchFormIntoState(body, inv);
        inv.party_ledger = btn.getAttribute('data-pick-party');
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelectorAll('[data-reset-orig]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const fld = btn.getAttribute('data-reset-orig');
        if (inv.original_extracted && inv.original_extracted[fld] !== undefined) {
          saveWorkbenchFormIntoState(body, inv);
          inv[fld] = inv.original_extracted[fld];
          renderBulkInvoiceWizard(rootContainer, ctx);
        }
      });
    });

    body.querySelector('#wb-create-party-btn')?.addEventListener('click', () => {
      saveWorkbenchFormIntoState(body, inv);
      showPartyLedgerModal({
        name: inv.party_ledger || inv.party_name,
        bill_type: inv.bill_type,
        gstin: inv.party_gstin,
        state: inv.party_state || inv.place_of_supply,
        pan: inv.party_pan,
        address: inv.party_address
      }, (createdName, details) => {
        inv.party_ledger = createdName;
        if (details && details.gstin && !inv.party_gstin) inv.party_gstin = details.gstin;
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelectorAll('[data-wb-create-stock]').forEach((btn) => {
      btn.addEventListener('click', () => {
        saveWorkbenchFormIntoState(body, inv);
        const idx = Number(btn.getAttribute('data-wb-create-stock'));
        const it = inv.items[idx] || {};
        showStockCreationModal({
          name: it.mapped_stock_item || it.name || '',
          description: it.name || '',
          unit: it.unit || 'Nos',
          hsn_sac: it.hsn || '',
          gst_rate: it.gst_rate || 0,
          applicable_date: inv.invoice_date || ''
        }, (createdName) => {
          it.mapped_stock_item = createdName;
          it.stock_item_exists = true;
          renderBulkInvoiceWizard(rootContainer, ctx);
        });
      });
    });

    body.querySelector('#wb-add-item')?.addEventListener('click', () => {
      saveWorkbenchFormIntoState(body, inv);
      inv.items.push({
        id: `${inv.id}_item_${Date.now()}`,
        name: '', hsn: '', qty: 1, unit: 'Nos', rate: 0, taxable: 0, gst_rate: 0,
        cgst: 0, sgst: 0, igst: 0, cess: 0, total: 0,
        mapped_ledger: (inv.items[0] && inv.items[0].mapped_ledger) || inv.bill_type,
        mapped_stock_item: '', stock_item_exists: false
      });
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelectorAll('[data-wb-del-item]').forEach((btn) => {
      btn.addEventListener('click', () => {
        saveWorkbenchFormIntoState(body, inv);
        inv.items.splice(Number(btn.getAttribute('data-wb-del-item')), 1);
        recalcInvoiceTotals(inv);
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelector('#wb-add-acct-ledger')?.addEventListener('click', () => {
      saveWorkbenchFormIntoState(body, inv);
      inv.ledgers.push({ ledger_name: inv.bill_type, amount: 0 });
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelectorAll('[data-wb-del-acct]').forEach((btn) => {
      btn.addEventListener('click', () => {
        saveWorkbenchFormIntoState(body, inv);
        inv.ledgers.splice(Number(btn.getAttribute('data-wb-del-acct')), 1);
        recalcInvoiceTotals(inv);
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelector('#wb-add-charge')?.addEventListener('click', () => {
      saveWorkbenchFormIntoState(body, inv);
      inv.charges.push({ label: 'Freight Charges', ledger_name: 'Freight Charges', amount: 0 });
      recalcInvoiceTotals(inv);
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelectorAll('[data-wb-del-charge]').forEach((btn) => {
      btn.addEventListener('click', () => {
        saveWorkbenchFormIntoState(body, inv);
        inv.charges.splice(Number(btn.getAttribute('data-wb-del-charge')), 1);
        recalcInvoiceTotals(inv);
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelectorAll('tr[data-wb-item-idx]').forEach((tr) => {
      const idx = Number(tr.getAttribute('data-wb-item-idx'));
      const qtyEl = tr.querySelector('[data-wb-col="qty"]');
      const rateEl = tr.querySelector('[data-wb-col="rate"]');
      const taxEl = tr.querySelector('[data-wb-col="taxable"]');
      const gstEl = tr.querySelector('[data-wb-col="gst_rate"]');
      const syncQtyRate = () => {
        const it = inv.items[idx];
        if (!it || !qtyEl || !rateEl || !taxEl) return;
        const q = toNum(qtyEl.value);
        const r = toNum(rateEl.value);
        const amt = round2(q * r);
        taxEl.value = amt;
        const pct = toNum(gstEl ? gstEl.value : it.gst_rate);
        if (pct > 0) {
          const taxAmt = round2(amt * pct / 100);
          if (toNum(inv.igst_total) > 0) {
            it.igst = taxAmt; it.cgst = 0; it.sgst = 0;
          } else {
            it.cgst = round2(taxAmt / 2); it.sgst = round2(taxAmt - it.cgst); it.igst = 0;
          }
        }
        saveWorkbenchFormIntoState(body, inv);
      };
      qtyEl?.addEventListener('input', syncQtyRate);
      rateEl?.addEventListener('input', syncQtyRate);
      gstEl?.addEventListener('change', () => { syncQtyRate(); renderBulkInvoiceWizard(rootContainer, ctx); });
      taxEl?.addEventListener('change', () => { saveWorkbenchFormIntoState(body, inv); renderBulkInvoiceWizard(rootContainer, ctx); });
      tr.querySelector('[data-wb-col="mapped_stock_item"]')?.addEventListener('change', () => {
        saveWorkbenchFormIntoState(body, inv);
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelector('#wb-override-mismatch')?.addEventListener('change', () => {
      saveWorkbenchFormIntoState(body, inv);
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelector('#wb-save-draft-btn')?.addEventListener('click', async () => {
      saveWorkbenchFormIntoState(body, inv);
      const ok = await persistInvoiceReview(inv, 'save_draft', rootContainer, ctx, false);
      if (ok) renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelector('#wb-skip-btn')?.addEventListener('click', async () => {
      saveWorkbenchFormIntoState(body, inv);
      const ok = await persistInvoiceReview(inv, 'skip', rootContainer, ctx, false);
      if (ok) {
        if (curIdx < list.length - 1) invoiceState.activeInvoiceId = list[curIdx + 1].id;
        renderBulkInvoiceWizard(rootContainer, ctx);
      }
    });

    body.querySelector('#wb-approve-next-btn')?.addEventListener('click', async () => {
      saveWorkbenchFormIntoState(body, inv);
      const ok = await persistInvoiceReview(inv, 'approve', rootContainer, ctx, false);
      if (ok) {
        if (curIdx < list.length - 1) invoiceState.activeInvoiceId = list[curIdx + 1].id;
        renderBulkInvoiceWizard(rootContainer, ctx);
      }
    });

    body.querySelector('#wb-save-sync-btn')?.addEventListener('click', async () => {
      saveWorkbenchFormIntoState(body, inv);
      const savedOk = await persistInvoiceReview(inv, 'approve', rootContainer, ctx, false);
      if (!savedOk) return;
      const confirmed = await confirmDialog(`Post invoice "${inv.invoice_no}" (₹${defaultFormatCurrency(inv.grand_total)}) to Tally company "${invoiceState.company}"?`, 'Sync Single Invoice');
      if (!confirmed) return;
      await handlePostInvoices(rootContainer, ctx, false, [inv]);
    });
  }

  function bindCardOverviewEvents(body, rootContainer, ctx) {
    body.querySelectorAll('[data-toggle-expand]').forEach((el) => {
      el.addEventListener('click', (e) => {
        if (e.target.closest('button, select, input')) return;
        const id = el.getAttribute('data-toggle-expand');
        if (invoiceState.expandedIds.has(id)) invoiceState.expandedIds.delete(id);
        else invoiceState.expandedIds.add(id);
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelectorAll('[data-open-in-workbench]').forEach((btn) => {
      btn.addEventListener('click', () => {
        invoiceState.activeInvoiceId = btn.getAttribute('data-open-in-workbench');
        invoiceState.step2View = 'workbench';
        invoiceState.viewerState.pageIdx = 0;
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelectorAll('[data-inv-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-inv-id');
        const inv = invoiceState.invoices.find((x) => x.id === id);
        if (inv) {
          inv.mode = btn.getAttribute('data-inv-mode');
          renderBulkInvoiceWizard(rootContainer, ctx);
        }
      });
    });

    body.querySelectorAll('[data-edit-inv]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-edit-inv');
        if (invoiceState.editingIds.has(id)) invoiceState.editingIds.delete(id);
        else { invoiceState.editingIds.add(id); invoiceState.expandedIds.add(id); }
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelectorAll('[data-save-inv]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-save-inv');
        saveInlineInvoiceEdits(body, id);
        invoiceState.editingIds.delete(id);
        renderBulkInvoiceWizard(rootContainer, ctx);
      });
    });

    body.querySelectorAll('[data-add-item]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-add-item');
        saveInlineInvoiceEdits(body, id);
        const inv = invoiceState.invoices.find((x) => x.id === id);
        if (inv) {
          inv.items.push({
            id: `${inv.id}_item_${Date.now()}`, name: '', hsn: '', qty: 1, unit: 'Nos', rate: 0, taxable: 0,
            cgst: 0, sgst: 0, igst: 0, total: 0,
            mapped_ledger: (inv.items[0] && inv.items[0].mapped_ledger) || (invoiceState.billType === 'Sales' ? 'Sales' : 'Purchase'),
            mapped_stock_item: '', stock_item_exists: false
          });
          renderBulkInvoiceWizard(rootContainer, ctx);
        }
      });
    });

    body.querySelectorAll('[data-del-item]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-inv-id');
        saveInlineInvoiceEdits(body, id);
        const inv = invoiceState.invoices.find((x) => x.id === id);
        if (inv) {
          inv.items.splice(Number(btn.getAttribute('data-del-item')), 1);
          recalcInvoiceTotals(inv);
          renderBulkInvoiceWizard(rootContainer, ctx);
        }
      });
    });

    body.querySelectorAll('input[data-col="mapped_stock_item"]').forEach((input) => {
      input.addEventListener('change', () => {
        const invId = input.getAttribute('data-inv-id');
        const idx = Number(input.getAttribute('data-item-idx'));
        if (invoiceState.editingIds.has(invId)) saveInlineInvoiceEdits(body, invId);
        const inv = invoiceState.invoices.find((x) => x.id === invId);
        if (inv && inv.items[idx]) {
          inv.items[idx].mapped_stock_item = input.value.trim();
          inv.items[idx].stock_item_exists = hasTallyStockItem(inv.items[idx].mapped_stock_item);
          renderBulkInvoiceWizard(rootContainer, ctx);
        }
      });
    });

    body.querySelectorAll('[data-create-stock-item]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const name = (btn.getAttribute('data-create-stock-item') || '').trim();
        const invId = btn.getAttribute('data-inv-id');
        const idx = Number(btn.getAttribute('data-item-idx'));
        const inv = invoiceState.invoices.find((x) => x.id === invId);
        const it = (inv && inv.items[idx]) || {};
        if (!name) return;
        showStockCreationModal({
          name, unit: it.unit || 'Nos', hsn_sac: it.hsn || '', gst_rate: toNum(it.gst_rate || 0), applicable_date: (inv && inv.invoice_date) || ''
        }, (createdName) => {
          it.mapped_stock_item = createdName;
          it.stock_item_exists = true;
          renderBulkInvoiceWizard(rootContainer, ctx);
        });
      });
    });
  }

  function saveInlineInvoiceEdits(body, invId) {
    const inv = invoiceState.invoices.find((x) => x.id === invId);
    const card = body.querySelector(`[data-invoice-card="${CSS.escape(invId)}"]`);
    if (!inv || !card) return;

    const invNo = card.querySelector('[data-field="invoice_no"]');
    if (invNo) inv.invoice_no = invNo.value.trim();
    const invDate = card.querySelector('[data-field="invoice_date"]');
    if (invDate) inv.invoice_date = invDate.value.trim();
    const party = card.querySelector('[data-field="party_name"]');
    if (party) inv.party_name = party.value.trim();
    const gstin = card.querySelector('[data-field="party_gstin"]');
    if (gstin) inv.party_gstin = gstin.value.trim().toUpperCase();
    const ro = card.querySelector('[data-field="round_off"]');
    if (ro) inv.round_off = toNum(ro.value);

    const rows = card.querySelectorAll('tr[data-item-idx]');
    rows.forEach((tr) => {
      const idx = Number(tr.getAttribute('data-item-idx'));
      const item = inv.items[idx];
      if (!item) return;
      item.name = tr.querySelector('[data-col="name"]')?.value.trim() ?? item.name;
      item.hsn = tr.querySelector('[data-col="hsn"]')?.value.trim() ?? item.hsn;
      const mappedStockEl = tr.querySelector('[data-col="mapped_stock_item"]');
      if (mappedStockEl) {
        item.mapped_stock_item = mappedStockEl.value.trim();
        item.stock_item_exists = hasTallyStockItem(item.mapped_stock_item);
      }
      item.qty = toNum(tr.querySelector('[data-col="qty"]')?.value ?? item.qty);
      item.rate = toNum(tr.querySelector('[data-col="rate"]')?.value ?? item.rate);
      item.taxable = toNum(tr.querySelector('[data-col="taxable"]')?.value ?? item.taxable);
      item.cgst = toNum(tr.querySelector('[data-col="cgst"]')?.value ?? item.cgst);
      item.sgst = toNum(tr.querySelector('[data-col="sgst"]')?.value ?? item.sgst);
      item.igst = toNum(tr.querySelector('[data-col="igst"]')?.value ?? item.igst);
    });

    recalcInvoiceTotals(inv);
    if (inv.mode === 'Accounting Invoice' && Array.isArray(inv.ledgers) && inv.ledgers.length === 1) {
      inv.ledgers[0].amount = toNum(inv.taxable_total);
    }
  }

  function renderInvoiceReviewCard(inv, esc, fmt) {
    const expanded = invoiceState.expandedIds.has(inv.id);
    const editing = invoiceState.editingIds.has(inv.id);
    const conf = confidenceBadge(inv.confidence);
    const rBadge = reviewStatusBadge(inv.review_status, inv.post_status);
    const totals = computeDisplayTotals(inv);

    return `
      <div class="auto-invoice-row-card" data-invoice-card="${esc(inv.id)}">
        <div class="auto-invoice-row-head" data-toggle-expand="${esc(inv.id)}">
          <div class="auto-invoice-row-left">
            <span class="auto-invoice-chevron">${expanded ? ICONS.chevronDown : ICONS.chevronRight}</span>
            <div>
              <div class="auto-invoice-row-title">
                <strong>${esc(inv.invoice_no)}</strong>
                <span class="auto-invoice-muted">${esc(inv.invoice_date || 'No date')}</span>
                <span class="auto-badge ${rBadge.cls}">${esc(rBadge.label)}</span>
                <span class="auto-badge ${conf.cls}">${esc(conf.label)}</span>
              </div>
              <div class="auto-invoice-row-sub">
                <span>${esc(inv.party_name || 'Unknown Party')}</span>
                ${inv.party_gstin ? `<span class="auto-invoice-mono">${esc(inv.party_gstin)}</span>` : ''}
                ${inv.filename ? `<span class="auto-invoice-muted">${esc(inv.filename)}</span>` : ''}
              </div>
            </div>
          </div>

          <div class="auto-invoice-row-right">
            <button type="button" class="btn btn-primary auto-invoice-sm-btn" data-open-in-workbench="${esc(inv.id)}">Inspect Split View</button>
            <div class="auto-invoice-seg small">
              <button type="button" class="auto-invoice-seg-btn ${inv.mode === 'Item Invoice' ? 'active' : ''}" data-inv-id="${esc(inv.id)}" data-inv-mode="Item Invoice">Item</button>
              <button type="button" class="auto-invoice-seg-btn ${inv.mode === 'Accounting Invoice' ? 'active' : ''}" data-inv-id="${esc(inv.id)}" data-inv-mode="Accounting Invoice">Accounting</button>
            </div>
            <div class="auto-invoice-total-pill">₹${fmt(inv.grand_total)}</div>
            ${editing
              ? `<button type="button" class="btn btn-primary auto-invoice-sm-btn" data-save-inv="${esc(inv.id)}">${ICONS.check}<span>Save</span></button>`
              : `<button type="button" class="btn auto-invoice-sm-btn" data-edit-inv="${esc(inv.id)}">${ICONS.edit}<span>Edit</span></button>`}
          </div>
        </div>

        ${expanded ? `
          <div class="auto-invoice-row-body">
            ${editing ? `
              <div class="auto-invoice-edit-meta">
                <label>Invoice No <input type="text" class="auto-invoice-input" data-field="invoice_no" value="${esc(inv.invoice_no)}" /></label>
                <label>Date <input type="text" class="auto-invoice-input" data-field="invoice_date" value="${esc(inv.invoice_date)}" placeholder="YYYY-MM-DD" /></label>
                <label>Party Name <input type="text" class="auto-invoice-input" data-field="party_name" value="${esc(inv.party_name)}" /></label>
                <label>Party GSTIN <input type="text" class="auto-invoice-input auto-invoice-mono" data-field="party_gstin" value="${esc(inv.party_gstin)}" /></label>
              </div>
            ` : ''}

            <div class="auto-table-wrap">
              <table class="auto-table auto-invoice-item-table">
                <thead>
                  <tr>
                    <th>${inv.mode === 'Accounting Invoice' ? 'Ledger / Particulars' : 'Item Description'}</th>
                    <th>HSN/SAC</th>
                    ${inv.mode === 'Item Invoice' ? '<th>Tally Stock Item</th>' : ''}
                    <th class="num">Qty</th>
                    <th class="num">Rate</th>
                    <th class="num">Taxable</th>
                    <th class="num">CGST</th>
                    <th class="num">SGST</th>
                    <th class="num">IGST</th>
                    <th class="num">Line Total</th>
                    ${editing ? '<th></th>' : ''}
                  </tr>
                </thead>
                <tbody>
                  ${inv.items.map((it, idx) => {
                    const mappedStockVal = it.mapped_stock_item || it.name || '';
                    const inTally = hasTallyStockItem(mappedStockVal);
                    return `
                    <tr data-item-idx="${idx}">
                      <td>${editing ? `<input type="text" class="auto-invoice-cell-input" data-col="name" value="${esc(it.name)}" />` : esc(it.name)}</td>
                      <td class="auto-invoice-mono">${editing ? `<input type="text" class="auto-invoice-cell-input w-sm" data-col="hsn" value="${esc(it.hsn)}" />` : esc(it.hsn)}</td>
                      ${inv.mode === 'Item Invoice' ? `
                        <td>
                          <input type="text"
                            class="auto-invoice-cell-input"
                            list="auto-inv-stock-datalist"
                            data-col="mapped_stock_item"
                            data-inv-id="${esc(inv.id)}"
                            data-item-idx="${idx}"
                            value="${esc(mappedStockVal)}"
                            placeholder="Map Tally item..." />
                          <div style="display:flex;align-items:center;gap:6px;margin-top:4px;flex-wrap:wrap;">
                            ${inTally
                              ? '<span class="auto-badge high">In Tally</span>'
                              : (!mappedStockVal.trim()
                                ? '<span class="auto-badge unassigned">Unmapped</span>'
                                : (invoiceState.mastersLoaded
                                  ? `<span class="auto-badge medium">Not in Tally</span><button type="button" class="btn auto-invoice-sm-btn" data-create-stock-item="${esc(mappedStockVal)}" data-inv-id="${esc(inv.id)}" data-item-idx="${idx}" style="padding:2px 6px;font-size:11px;">+ Create in Tally</button>`
                                  : '<span class="auto-badge unassigned">Not checked</span>'))}
                          </div>
                        </td>
                      ` : ''}
                      <td class="num">${editing ? `<input type="number" step="any" class="auto-invoice-cell-input w-xs num" data-col="qty" value="${it.qty}" />` : it.qty}</td>
                      <td class="num">${editing ? `<input type="number" step="any" class="auto-invoice-cell-input w-sm num" data-col="rate" value="${it.rate}" />` : fmt(it.rate)}</td>
                      <td class="num">${editing ? `<input type="number" step="any" class="auto-invoice-cell-input w-sm num" data-col="taxable" value="${it.taxable}" />` : fmt(it.taxable)}</td>
                      <td class="num">${editing ? `<input type="number" step="any" class="auto-invoice-cell-input w-xs num" data-col="cgst" value="${it.cgst}" />` : fmt(it.cgst)}</td>
                      <td class="num">${editing ? `<input type="number" step="any" class="auto-invoice-cell-input w-xs num" data-col="sgst" value="${it.sgst}" />` : fmt(it.sgst)}</td>
                      <td class="num">${editing ? `<input type="number" step="any" class="auto-invoice-cell-input w-xs num" data-col="igst" value="${it.igst}" />` : fmt(it.igst)}</td>
                      <td class="num"><strong>${fmt(it.total)}</strong></td>
                      ${editing ? `<td><button type="button" class="auto-invoice-icon-danger" data-inv-id="${esc(inv.id)}" data-del-item="${idx}" title="Remove line">${ICONS.trash}</button></td>` : ''}
                    </tr>
                  `;
                  }).join('')}
                </tbody>
              </table>
            </div>

            <div class="auto-invoice-summary-bar">
              <div>
                ${editing ? `<button type="button" class="btn auto-invoice-sm-btn" data-add-item="${esc(inv.id)}">${ICONS.plus}<span>Add Line</span></button>` : ''}
              </div>
              <div class="auto-invoice-summary-nums">
                <span>Taxable: <strong>₹${fmt(totals.taxableSum)}</strong></span>
                <span>CGST: <strong>₹${fmt(totals.cgstSum)}</strong></span>
                <span>SGST: <strong>₹${fmt(totals.sgstSum)}</strong></span>
                <span>IGST: <strong>₹${fmt(totals.igstSum)}</strong></span>
                <span>Round Off: ${editing
                  ? `<input type="number" step="0.01" class="auto-invoice-cell-input w-xs num" data-field="round_off" value="${inv.round_off}" />`
                  : `<strong>₹${fmt(inv.round_off)}</strong>`}</span>
                <span class="auto-invoice-grand">Grand Total: <strong>₹${fmt(inv.grand_total)}</strong></span>
              </div>
            </div>
          </div>
        ` : ''}
      </div>
    `;
  }

  async function loadInvoiceMasters(company) {
    if (!company) {
      invoiceState.mastersLoaded = false;
      return;
    }
    try {
      const res = await apiCall(`/api/automation/masters?company=${encodeURIComponent(company)}`);
      if (res && res.ok) {
        invoiceState.ledgers = Array.isArray(res.ledgers) ? res.ledgers : [];
        invoiceState.voucherTypes = Array.isArray(res.voucher_types) ? res.voucher_types : [];
        invoiceState.stockItems = Array.isArray(res.stock_items) ? res.stock_items : [];
        invoiceState.stockGroups = Array.isArray(res.stock_groups) ? res.stock_groups : [];
        invoiceState.stockCategories = Array.isArray(res.stock_categories) ? res.stock_categories : [];
        invoiceState.units = Array.isArray(res.units) ? res.units : [];
        invoiceState.companyGstin = res.company_gstin || '';
        invoiceState.companyState = res.company_state || '';
        invoiceState.mastersLoaded = true;
      } else {
        invoiceState.mastersLoaded = false;
      }
    } catch (_) {
      invoiceState.ledgers = [];
      invoiceState.voucherTypes = [];
      invoiceState.stockItems = [];
      invoiceState.stockGroups = [];
      invoiceState.stockCategories = [];
      invoiceState.units = [];
      invoiceState.mastersLoaded = false;
    }
  }

  function renderInvoiceStep3(body, rootContainer, ctx) {
    const esc = ctx.escapeHtml;
    const fmt = ctx.formatCurrency;
    const ledgerNames = invoiceState.ledgers.map(ledgerNameOf).filter(Boolean);
    const vTypes = invoiceState.voucherTypes.length
      ? invoiceState.voucherTypes.map((v) => (typeof v === 'string' ? v : (v.name || v.Name || ''))).filter(Boolean)
      : [invoiceState.billType, 'Purchase', 'Sales', 'Journal'];
    const activeBills = invoiceState.invoices.filter((x) => x.review_status !== 'skipped');
    const missingStock = invoiceState.mastersLoaded ? getMissingStockItems(activeBills) : [];
    const missingParties = invoiceState.mastersLoaded ? getMissingParties(activeBills) : [];
    const missingPreview = missingStock.slice(0, 3).map((m) => m.name).join(', ') + (missingStock.length > 3 ? ` +${missingStock.length - 3} more` : '');

    body.innerHTML = `
      <div class="auto-invoice-card">
        ${missingParties.length > 0 ? `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 14px;margin-bottom:8px;border-radius:8px;background:rgba(67,56,202,0.08);border:1px solid rgba(67,56,202,0.22);color:var(--tx);">
            <div style="display:flex;align-items:center;gap:8px;font-size:13px;">
              ${ICONS.alert}
              <span><strong>${missingParties.length} Party Ledger(s) do not exist in Tally</strong> (${esc(missingParties.slice(0, 2).map((p) => p.name).join(', '))}).</span>
            </div>
            <button type="button" class="btn auto-invoice-sm-btn" id="auto-inv-create-first-party">${ICONS.plus}<span>Create Party in Tally</span></button>
          </div>
        ` : ''}
        ${missingStock.length > 0 ? `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 14px;margin-bottom:14px;border-radius:8px;background:rgba(180,83,9,0.08);border:1px solid rgba(180,83,9,0.22);color:#92400e;">
            <div style="display:flex;align-items:center;gap:8px;font-size:13px;">
              ${ICONS.alert}
              <span><strong>${missingStock.length} product(s) do not exist in Tally</strong> (${esc(missingPreview)}).</span>
            </div>
            <button type="button" class="btn auto-invoice-sm-btn" id="auto-inv-create-missing-stock" style="white-space:nowrap;">
              ${ICONS.plus}
              <span>Create ${missingStock.length} Item(s) in Tally</span>
            </button>
          </div>
        ` : ''}
        <div class="auto-invoice-card-head">
          <div>
            <h3>Map Tally Ledgers &amp; Validate</h3>
            <p class="auto-invoice-muted">Map each invoice to a Tally Party Ledger, Voucher Type, and Place of Supply, then run GSTIN &amp; math validation.</p>
          </div>
          <div class="auto-invoice-head-btns">
            <button type="button" class="btn" id="auto-inv-refresh-masters">
              ${ICONS.refresh}
              <span>Refresh Tally Ledgers (${ledgerNames.length})</span>
            </button>
            <button type="button" class="btn btn-primary" id="auto-inv-run-validate">
              ${ICONS.check}
              <span>Validate All</span>
            </button>
          </div>
        </div>

        <datalist id="auto-inv-ledger-datalist">
          ${ledgerNames.map((name) => `<option value="${esc(name)}"></option>`).join('')}
        </datalist>

        <div class="auto-table-wrap">
          <table class="auto-table">
            <thead>
              <tr>
                <th>Invoice</th>
                <th>Extracted Party / GSTIN</th>
                <th>Tally Party Ledger (Searchable)</th>
                <th>Voucher Type</th>
                <th>Place of Supply</th>
                <th class="num">Grand Total</th>
                <th>Validation</th>
              </tr>
            </thead>
            <tbody>
              ${invoiceState.invoices.map((inv) => {
                const v = inv.validation;
                let vBadge = '<span class="auto-badge unassigned">Not Checked</span>';
                if (inv.review_status === 'skipped') {
                  vBadge = '<span class="auto-badge unassigned">Skipped</span>';
                } else if (v) {
                  if (v.status === 'valid' || v.ok) {
                    vBadge = '<span class="auto-badge high">Valid</span>';
                  } else if (v.status === 'warning') {
                    vBadge = `<span class="auto-badge medium" title="${esc((v.messages || []).join('; '))}">Warning</span>`;
                  } else {
                    vBadge = `<span class="auto-badge low" title="${esc((v.messages || [v.error]).join('; '))}">Error</span>`;
                  }
                }
                const vDetail = v && Array.isArray(v.messages) && v.messages.length
                  ? `<div class="auto-invoice-val-msg">${esc(v.messages.join(' · '))}</div>`
                  : '';

                return `
                  <tr data-map-inv="${esc(inv.id)}">
                    <td>
                      <strong>${esc(inv.invoice_no)}</strong>
                      <div class="auto-invoice-muted">${esc(inv.invoice_date)}</div>
                    </td>
                    <td>
                      <div>${esc(inv.party_name || '—')}</div>
                      <div class="auto-invoice-mono auto-invoice-muted">${esc(inv.party_gstin || 'No GSTIN')}</div>
                    </td>
                    <td>
                      <div class="auto-inv-item-map-row">
                        <input type="text"
                          class="auto-invoice-input auto-invoice-ledger-search"
                          list="auto-inv-ledger-datalist"
                          data-map-field="party_ledger"
                          data-inv-id="${esc(inv.id)}"
                          value="${esc(inv.party_ledger || inv.party_name)}"
                          placeholder="Type to search Tally ledger..."
                          ${inv.post_status === 'posted' ? 'disabled' : ''} />
                        ${!hasTallyLedger(inv.party_ledger || inv.party_name) && inv.post_status !== 'posted'
                          ? `<button type="button" class="auto-inv-plus-inline" data-map-create-party="${esc(inv.id)}" title="Create Party Ledger">${ICONS.plus}</button>` : ''}
                      </div>
                    </td>
                    <td>
                      <select class="auto-row-voucher-select" data-map-field="voucher_type" data-inv-id="${esc(inv.id)}" ${inv.post_status === 'posted' ? 'disabled' : ''}>
                        ${Array.from(new Set([inv.voucher_type, ...vTypes])).filter(Boolean).map((vt) =>
                          `<option value="${esc(vt)}" ${vt === inv.voucher_type ? 'selected' : ''}>${esc(vt)}</option>`
                        ).join('')}
                      </select>
                    </td>
                    <td>
                      <select class="auto-row-voucher-select" data-map-field="place_of_supply" data-inv-id="${esc(inv.id)}" ${inv.post_status === 'posted' ? 'disabled' : ''}>
                        <option value="">Select State</option>
                        ${(() => {
                          const posNorm = (inv.place_of_supply || '').trim().toLowerCase();
                          return INDIAN_STATES.map((st) => {
                            const stLow = st.toLowerCase();
                            const isSel = posNorm && (stLow === posNorm || stLow.endsWith('-' + posNorm));
                            return `<option value="${esc(st)}" ${isSel ? 'selected' : ''}>${esc(st)}</option>`;
                          }).join('');
                        })()}
                      </select>
                    </td>
                    <td class="num"><strong>₹${fmt(inv.grand_total)}</strong></td>
                    <td>${vBadge}${vDetail}</td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        </div>

        <div class="auto-invoice-actions">
          <button type="button" class="btn" id="auto-inv-step3-back">Back to Workbench</button>
          <button type="button" class="btn btn-primary" id="auto-inv-step3-next">
            <span>Proceed to Post</span>
            ${ICONS.chevronRight}
          </button>
        </div>
      </div>
    `;

    body.querySelectorAll('[data-map-field]').forEach((el) => {
      el.addEventListener('change', () => {
        const id = el.getAttribute('data-inv-id');
        const field = el.getAttribute('data-map-field');
        const inv = invoiceState.invoices.find((x) => x.id === id);
        if (inv) inv[field] = el.value;
      });
    });

    body.querySelectorAll('[data-map-create-party]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const inv = invoiceState.invoices.find((x) => x.id === btn.getAttribute('data-map-create-party'));
        if (!inv) return;
        showPartyLedgerModal({
          name: inv.party_ledger || inv.party_name,
          bill_type: inv.bill_type,
          gstin: inv.party_gstin,
          state: inv.party_state || inv.place_of_supply,
          pan: inv.party_pan,
          address: inv.party_address
        }, (createdName) => {
          inv.party_ledger = createdName;
          renderBulkInvoiceWizard(rootContainer, ctx);
        });
      });
    });

    body.querySelector('#auto-inv-create-first-party')?.addEventListener('click', () => {
      const p = missingParties[0];
      if (!p) return;
      showPartyLedgerModal(p, () => renderBulkInvoiceWizard(rootContainer, ctx));
    });

    body.querySelector('#auto-inv-refresh-masters')?.addEventListener('click', async () => {
      await loadInvoiceMasters(invoiceState.company);
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelector('#auto-inv-create-missing-stock')?.addEventListener('click', async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      const res = await createStockItemsInTally(missingStock, { allow_similar: true });
      if (res && res.ok) {
        renderBulkInvoiceWizard(rootContainer, ctx);
      } else {
        notify((res && res.error) || 'Failed to create stock items', 'error');
        btn.disabled = false;
      }
    });

    body.querySelector('#auto-inv-run-validate')?.addEventListener('click', () => {
      handleValidateInvoices(rootContainer, ctx);
    });

    body.querySelector('#auto-inv-step3-back')?.addEventListener('click', () => {
      invoiceState.step = 2;
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelector('#auto-inv-step3-next')?.addEventListener('click', () => {
      invoiceState.step = 4;
      renderBulkInvoiceWizard(rootContainer, ctx);
    });
  }

  async function handleValidateInvoices(rootContainer, ctx) {
    const pb = (typeof window.showGlassProgressBar === 'function')
      ? window.showGlassProgressBar({
          title: 'Validating Invoices',
          subtitle: 'Checking GSTIN format, Place of Supply & tax math...',
          initialPercent: 25
        })
      : null;

    try {
      const res = await apiCall('/api/automation/invoices/validate', {
        method: 'POST',
        body: JSON.stringify({
          session_id: invoiceState.sessionId,
          company_name: invoiceState.company,
          bill_type: invoiceState.billType,
          invoices: invoiceState.invoices
        })
      });

      if (!res || !res.ok) {
        if (pb) pb.close();
        notify((res && res.error) || 'Validation request failed', 'error');
        return;
      }

      const results = res.results || (res.data && res.data.results) || [];
      results.forEach((r, idx) => {
        const inv = invoiceState.invoices.find((x) => x.id === r.id || x.invoice_no === r.invoice_no) || invoiceState.invoices[idx];
        if (inv) {
          inv.validation = {
            ok: Boolean(r.ok ?? r.valid),
            status: r.status || (r.ok || r.valid ? 'valid' : 'error'),
            messages: Array.isArray(r.messages) ? r.messages : (r.error ? [r.error] : [])
          };
          inv.validation_errors = inv.validation.messages;
        }
      });

      if (pb) await pb.finish('Validation complete', 'Invoice Validation');
      renderBulkInvoiceWizard(rootContainer, ctx);
    } catch (err) {
      if (pb) pb.close();
      notify(err.message || 'Validation failed', 'error');
    }
  }

  function renderInvoiceStep4(body, rootContainer, ctx) {
    const esc = ctx.escapeHtml;
    const fmt = ctx.formatCurrency;

    const postedCount = invoiceState.invoices.filter((x) => x.post_status === 'posted').length;
    const uncertainCount = invoiceState.invoices.filter((x) => x.post_status === 'uncertain').length;
    const failedCount = invoiceState.invoices.filter((x) => x.post_status === 'failed').length;
    const skippedCount = invoiceState.invoices.filter((x) => x.review_status === 'skipped').length;
    const pendingCount = invoiceState.invoices.filter((x) => x.post_status === 'pending' && x.review_status !== 'skipped').length;

    body.innerHTML = `
      <div class="auto-invoice-card">
        <div class="auto-invoice-card-head">
          <div>
            <h3>Post Vouchers to ${ctx.tallyLogo()}</h3>
            <p class="auto-invoice-muted">${esc(invoiceState.company)} &middot; ${postedCount} Posted &middot; ${failedCount} Failed &middot; ${uncertainCount} Uncertain &middot; ${skippedCount} Skipped &middot; ${pendingCount} Ready</p>
          </div>
          <div class="auto-invoice-head-btns">
            ${uncertainCount > 0 ? `
              <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;">
                <input type="checkbox" id="auto-inv-allow-uncertain" ${invoiceState.allowUncertainRetry ? 'checked' : ''} />
                <span>Verified in Day Book (allow retry of Uncertain)</span>
              </label>
            ` : ''}
            ${failedCount > 0 || (uncertainCount > 0 && invoiceState.allowUncertainRetry) ? `
              <button type="button" class="btn" id="auto-inv-retry-failed" ${invoiceState.isPosting ? 'disabled' : ''}>
                ${ICONS.refresh}
                <span>Retry Failed (${failedCount + (invoiceState.allowUncertainRetry ? uncertainCount : 0)})</span>
              </button>
            ` : ''}
            <button type="button" class="btn btn-primary" id="auto-inv-post-all" ${pendingCount === 0 || invoiceState.isPosting ? 'disabled' : ''}>
              ${ICONS.send}
              <span>${invoiceState.isPosting ? 'Posting...' : `Post ${pendingCount} Bill(s) to Tally`}</span>
            </button>
          </div>
        </div>

        <div class="auto-table-wrap">
          <table class="auto-table">
            <thead>
              <tr>
                <th>Invoice No</th>
                <th>Date</th>
                <th>Party Ledger</th>
                <th>Mode / Type</th>
                <th class="num">Grand Total</th>
                <th>Tally Status</th>
              </tr>
            </thead>
            <tbody>
              ${invoiceState.invoices.map((inv) => {
                let statusHtml = '<span class="auto-badge unassigned">Ready</span>';
                if (inv.review_status === 'skipped') {
                  statusHtml = '<span class="auto-badge unassigned">Skipped</span>';
                } else if (inv.post_status === 'posted') {
                  statusHtml = '<span class="auto-badge high">Posted</span>';
                } else if (inv.post_status === 'uncertain') {
                  statusHtml = `
                    <span class="auto-badge uncertain">Uncertain (Timed Out)</span>
                    <div class="auto-row-error">${esc(extractTallyError(inv.post_error))}</div>
                  `;
                } else if (inv.post_status === 'failed') {
                  statusHtml = `
                    <span class="auto-badge low">Failed</span>
                    <div class="auto-row-error">${esc(extractTallyError(inv.post_error))}</div>
                  `;
                }
                return `
                  <tr>
                    <td><strong>${esc(inv.invoice_no)}</strong></td>
                    <td>${esc(inv.invoice_date)}</td>
                    <td>${esc(inv.party_ledger || inv.party_name)}</td>
                    <td>${esc(inv.mode)} &middot; ${esc(inv.voucher_type)}</td>
                    <td class="num"><strong>₹${fmt(inv.grand_total)}</strong></td>
                    <td>${statusHtml}</td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        </div>

        <div class="auto-invoice-actions">
          <button type="button" class="btn" id="auto-inv-step4-back">Back to Mapping</button>
          <button type="button" class="btn" id="auto-inv-new-batch">${ICONS.plus}<span>New Batch</span></button>
        </div>
      </div>
    `;

    body.querySelector('#auto-inv-allow-uncertain')?.addEventListener('change', (e) => {
      invoiceState.allowUncertainRetry = Boolean(e.target.checked);
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelector('#auto-inv-post-all')?.addEventListener('click', () => {
      handlePostInvoices(rootContainer, ctx, false);
    });

    body.querySelector('#auto-inv-retry-failed')?.addEventListener('click', () => {
      handlePostInvoices(rootContainer, ctx, true);
    });

    body.querySelector('#auto-inv-step4-back')?.addEventListener('click', () => {
      invoiceState.step = 3;
      renderBulkInvoiceWizard(rootContainer, ctx);
    });

    body.querySelector('#auto-inv-new-batch')?.addEventListener('click', () => {
      invoiceState.step = 1;
      invoiceState.files = [];
      invoiceState.invoices = [];
      invoiceState.sessionId = null;
      invoiceState.activeInvoiceId = null;
      invoiceState.expandedIds = new Set();
      invoiceState.editingIds = new Set();
      invoiceState.validationSummary = null;
      invoiceState.postingResults = null;
      clearSessionMeta();
      renderBulkInvoiceWizard(rootContainer, ctx);
    });
  }

  async function handlePostInvoices(rootContainer, ctx, retryOnlyFailed, explicitTargets = null) {
    if (invoiceState.isPosting) return;
    const targets = explicitTargets || invoiceState.invoices.filter((inv) => {
      if (inv.review_status === 'skipped') return false;
      if (retryOnlyFailed) {
        return inv.post_status === 'failed' || (invoiceState.allowUncertainRetry && inv.post_status === 'uncertain');
      }
      return inv.post_status === 'pending';
    });
    if (!targets.length) return;

    if (!explicitTargets) {
      const okPost = await confirmDialog(`Post ${targets.length} invoice voucher(s) to Tally company "${invoiceState.company}"?`, 'Confirm Tally Sync');
      if (!okPost) return;
    }

    const missing = invoiceState.mastersLoaded ? getMissingStockItems(targets) : [];
    if (missing.length > 0) {
      const preview = missing.map((m) => m.name).slice(0, 5).join(', ') + (missing.length > 5 ? ` +${missing.length - 5} more` : '');
      const confirmed = await confirmDialog(
        `${missing.length} product(s) (${preview}) do not exist in Tally. Do you want to create these Stock Items in Tally and auto-upload the invoices?`,
        'Create Missing Stock Items'
      );
      if (!confirmed) return;
      const createdRes = await createStockItemsInTally(missing, { allow_similar: true });
      if (!createdRes || !createdRes.ok) {
        notify((createdRes && createdRes.error) || 'Failed creating stock items.', 'error');
        return;
      }
    }

    invoiceState.isPosting = true;
    const pb = (typeof window.showGlassProgressBar === 'function')
      ? window.showGlassProgressBar({
          title: 'Posting Invoices to Tally',
          subtitle: `Sending ${targets.length} voucher(s)...`,
          initialPercent: 10
        })
      : null;

    const stopSim = pb ? pb.simulate(2200, 15, 92) : null;

    try {
      const res = await apiCall('/api/automation/invoices/post', {
        method: 'POST',
        body: JSON.stringify({
          session_id: invoiceState.sessionId,
          company_name: invoiceState.company,
          bill_type: invoiceState.billType,
          retry_failed: Boolean(retryOnlyFailed),
          allow_uncertain_retry: Boolean(invoiceState.allowUncertainRetry),
          invoices: targets
        })
      });

      if (stopSim) stopSim();

      const results = res.results || (res.data && res.data.results) || [];
      if (!res || (!res.ok && !results.length)) {
        if (pb) pb.close();
        notify((res && res.error) || 'Failed to post invoices to Tally', 'error');
        return;
      }

      results.forEach((r, idx) => {
        const inv = targets.find((x) => x.id === r.id || x.invoice_no === r.invoice_no) || targets[idx];
        if (!inv) return;
        const st = r.status || ((r.ok || r.status === 'posted') ? 'posted' : 'failed');
        inv.post_status = st;
        inv.post_error = st === 'posted' ? '' : (r.lineerror || r.error || r.message || 'Tally rejected voucher');
      });

      const okCount = targets.filter((x) => x.post_status === 'posted').length;
      if (pb) {
        await pb.finish(
          `Posted ${okCount} of ${targets.length} invoice(s)`,
          okCount < targets.length ? 'Tally Posting Completed with Issues' : 'Tally Posting Complete'
        );
      }
      renderBulkInvoiceWizard(rootContainer, ctx);
    } catch (err) {
      if (stopSim) stopSim();
      if (pb) pb.close();
      if (invoiceState.sessionId) {
        try {
          const bres = await apiCall(`/api/automation/invoices/batches/${encodeURIComponent(invoiceState.sessionId)}`);
          if (bres && bres.ok && Array.isArray(bres.invoices)) {
            invoiceState.invoices = bres.invoices.map((inv, idx) => normalizeInvoice(inv, idx, invoiceState.defaultMode, invoiceState.billType));
          }
        } catch (_) {}
      }
      notify(err.message || 'Posting failed — batch state refreshed from database.', 'error');
      renderBulkInvoiceWizard(rootContainer, ctx);
    } finally {
      invoiceState.isPosting = false;
    }
  }

  // =========================================================================
  // 2. VERTICAL BALANCE SHEET & P&L GENERATOR (window.VSVerticalBS)
  // =========================================================================
  const vbsState = {
    step: 1, // 1: Period & Companies, 2: Ledger Mapping, 3: Review & Adjust, 4: Multi-Format Export
    curCompany: '',
    curFrom: '2025-04-01',
    curTo: '2026-03-31',
    prevCompany: '',
    prevFrom: '2024-04-01',
    prevTo: '2025-03-31',
    activeTab: 'bs', // 'bs' | 'pnl' | 'notes'
    data: null, // { entity_name, cy_label, py_label, balance_sheet, profit_and_loss, notes, ledger_mappings, available_heads, reconciliation_check }
    ledgerOverrides: {}, // { [ledgerName]: mapped_note }
    mapSearch: '',
    mapFilter: 'all', // 'all' | 'unmapped'
    remappingBusy: false,
    remapSeq: 0,
    overrides: {} // key: `${tab}:${rowId}:${col}` -> number
  };

  function renderVerticalBS(container, rawCtx) {
    const ctx = normalizeCtx(rawCtx);
    const esc = ctx.escapeHtml;
    const companies = ctx.availableCompanies || [];

    if (!vbsState.curCompany) {
      vbsState.curCompany = ctx.activeCompany || companyNameOf(companies[0]) || '';
    }
    if (!vbsState.prevCompany) {
      vbsState.prevCompany = vbsState.curCompany;
    }

    const steps = [
      { num: 1, label: '1. Period & Companies' },
      { num: 2, label: '2. Ledger Mapping' },
      { num: 3, label: '3. Review & Adjust' },
      { num: 4, label: '4. Multi-Format Export' }
    ];

    container.innerHTML = `
      <div class="auto-vbs-wrap">
        <div class="auto-stepper" role="navigation" aria-label="Vertical Balance Sheet Steps">
          ${steps.map((s, idx) => {
            const clickable = s.num === 1 || !!vbsState.data;
            return `
              <div class="auto-step-item ${vbsState.step === s.num ? 'active' : (vbsState.step > s.num ? 'completed' : '')}" data-vbs-step="${s.num}" style="${clickable ? 'cursor:pointer;' : 'opacity:0.55;cursor:not-allowed;'}">
                <span class="auto-step-bubble">${vbsState.step > s.num ? ICONS.check : s.num}</span>
                <span>${esc(s.label)}</span>
              </div>
              ${idx < steps.length - 1 ? '<span class="auto-invoice-step-sep"></span>' : ''}
            `;
          }).join('')}
        </div>
        <div id="auto-vbs-step-body"></div>
      </div>
    `;

    container.querySelectorAll('[data-vbs-step]').forEach((el) => {
      el.addEventListener('click', () => {
        const target = parseInt(el.getAttribute('data-vbs-step'), 10);
        if (target > 1 && !vbsState.data) {
          notify('Fetch financials from Tally in Step 1 first.', 'warning');
          return;
        }
        vbsState.step = target;
        renderVerticalBS(container, ctx);
      });
    });

    const body = container.querySelector('#auto-vbs-step-body');
    if (vbsState.step === 1) renderVbsStep1(body, container, ctx);
    else if (vbsState.step === 2) renderVbsStep2(body, container, ctx);
    else if (vbsState.step === 3) renderVbsStep3(body, container, ctx);
    else renderVbsStep4(body, container, ctx);
  }

  function renderVbsStep1(body, rootContainer, ctx) {
    const esc = ctx.escapeHtml;
    const companies = ctx.availableCompanies || [];
    const companyOptions = (selected) => companies.length
      ? companies.map((c) => {
          const name = companyNameOf(c);
          return `<option value="${esc(name)}" ${name === selected ? 'selected' : ''}>${esc(name)}</option>`;
        }).join('')
      : `<option value="${esc(selected)}">${esc(selected || 'No companies loaded')}</option>`;

    body.innerHTML = `
      <div class="auto-vbs-config-card">
        <div class="auto-vbs-config-head">
          <div>
            <h3>Vertical Balance Sheet &amp; P&amp;L Generator ${ctx.tallyLogo()}</h3>
            <p class="auto-invoice-muted">Step 1: Select Current &amp; Previous Financial Year companies and date ranges, then fetch comparative ledgers from Tally.</p>
          </div>
          <div class="auto-vbs-head-actions">
            <button type="button" class="btn" id="auto-vbs-refresh-companies" title="Refresh Companies">${ICONS.refresh}</button>
            <button type="button" class="btn btn-primary" id="auto-vbs-fetch-btn">
              ${ICONS.layers}
              <span>Fetch from Tally &amp; Continue</span>
            </button>
          </div>
        </div>

        <div class="auto-vbs-fy-grid">
          <div class="auto-vbs-fy-box">
            <div class="auto-vbs-fy-title">Current Financial Year</div>
            <div class="auto-vbs-fy-fields">
              <label>Company
                <select id="auto-vbs-cur-company" class="auto-invoice-select">${companyOptions(vbsState.curCompany)}</select>
              </label>
              <label>From
                <input type="date" id="auto-vbs-cur-from" class="auto-invoice-input" value="${esc(vbsState.curFrom)}" />
              </label>
              <label>To
                <input type="date" id="auto-vbs-cur-to" class="auto-invoice-input" value="${esc(vbsState.curTo)}" />
              </label>
            </div>
          </div>

          <div class="auto-vbs-fy-box">
            <div class="auto-vbs-fy-title">Previous Financial Year</div>
            <div class="auto-vbs-fy-fields">
              <label>Company
                <select id="auto-vbs-prev-company" class="auto-invoice-select">${companyOptions(vbsState.prevCompany)}</select>
              </label>
              <label>From
                <input type="date" id="auto-vbs-prev-from" class="auto-invoice-input" value="${esc(vbsState.prevFrom)}" />
              </label>
              <label>To
                <input type="date" id="auto-vbs-prev-to" class="auto-invoice-input" value="${esc(vbsState.prevTo)}" />
              </label>
            </div>
          </div>
        </div>

        ${vbsState.data ? `
          <div class="auto-invoice-actions" style="margin-top:12px;">
            <span class="auto-invoice-muted">Loaded: <strong>${esc(vbsState.data.entity_name || vbsState.curCompany)}</strong> (${(vbsState.data.ledger_mappings || []).length} ledgers)</span>
            <button type="button" class="btn" id="auto-vbs-goto-step2">
              <span>Continue to Ledger Mapping</span>
              ${ICONS.chevronRight}
            </button>
          </div>
        ` : ''}
      </div>
    `;

    body.querySelector('#auto-vbs-cur-company')?.addEventListener('change', (e) => { vbsState.curCompany = e.target.value; });
    body.querySelector('#auto-vbs-cur-from')?.addEventListener('change', (e) => { vbsState.curFrom = e.target.value; });
    body.querySelector('#auto-vbs-cur-to')?.addEventListener('change', (e) => { vbsState.curTo = e.target.value; });
    body.querySelector('#auto-vbs-prev-company')?.addEventListener('change', (e) => { vbsState.prevCompany = e.target.value; });
    body.querySelector('#auto-vbs-prev-from')?.addEventListener('change', (e) => { vbsState.prevFrom = e.target.value; });
    body.querySelector('#auto-vbs-prev-to')?.addEventListener('change', (e) => { vbsState.prevTo = e.target.value; });

    body.querySelector('#auto-vbs-refresh-companies')?.addEventListener('click', async () => {
      await ctx.loadCompaniesList(true);
      renderVerticalBS(rootContainer, ctx);
    });
    body.querySelector('#auto-vbs-fetch-btn')?.addEventListener('click', () => {
      handleFetchVerticalBS(rootContainer, ctx);
    });
    body.querySelector('#auto-vbs-goto-step2')?.addEventListener('click', () => {
      vbsState.step = 2;
      renderVerticalBS(rootContainer, ctx);
    });
  }

  function renderVbsStep2(body, rootContainer, ctx) {
    const esc = ctx.escapeHtml;
    const fmt = ctx.formatCurrency;
    const allLedgers = vbsState.data?.ledger_mappings || [];
    const heads = vbsState.data?.available_heads || [];
    const unmappedCount = allLedgers.filter((l) => (vbsState.ledgerOverrides[l.ledger_name] || l.mapped_note) === 'unmapped').length;
    const balanceCheck = computeBalanceCheck(vbsState.data);
    const searchQ = (vbsState.mapSearch || '').trim().toLowerCase();

    const filtered = allLedgers.filter((l) => {
      const effectiveNote = vbsState.ledgerOverrides[l.ledger_name] || l.mapped_note;
      if (vbsState.mapFilter === 'unmapped' && effectiveNote !== 'unmapped') return false;
      if (searchQ) {
        const hay = `${l.ledger_name} ${l.parent} ${l.primary_group} ${l.mapped_label}`.toLowerCase();
        if (!hay.includes(searchQ)) return false;
      }
      return true;
    });

    const headOptionsHtml = (selectedNote) => {
      const unmappedOpt = `<option value="unmapped" ${selectedNote === 'unmapped' ? 'selected' : ''}>-- Unmapped --</option>`;
      return unmappedOpt + heads.map((h) => (
        `<option value="${esc(h.id)}" ${selectedNote === h.id ? 'selected' : ''}>${esc(h.label)}</option>`
      )).join('');
    };

    body.innerHTML = `
      <div class="auto-vbs-sheet-card">
        <div class="auto-vbs-config-head">
          <div>
            <h3>Step 2: Ledger-to-NCE Head Mapping</h3>
            <p class="auto-invoice-muted">Verify or reassign any Tally ledger to its ICAI NCE Note head (Notes 3–25) or exclude it.</p>
          </div>
          <div class="auto-vbs-status-bar">
            ${balanceCheck.balanced
              ? `<span class="auto-badge high">${ICONS.check}<span>Balanced</span></span>`
              : `<span class="auto-badge low">${ICONS.alert}<span>Diff: ₹${fmt(balanceCheck.diff)}</span></span>`}
            ${unmappedCount > 0
              ? `<span class="auto-badge medium">${unmappedCount} Unmapped</span>`
              : `<span class="auto-badge high">${ICONS.check}<span>All Mapped</span></span>`}
          </div>
        </div>

        <div class="auto-vbs-map-toolbar">
          <div class="auto-vbs-map-filters">
            <input type="search" id="auto-vbs-map-search" class="auto-invoice-input" placeholder="Search ledger, parent or group..." value="${esc(vbsState.mapSearch)}" />
            <div class="auto-vbs-tabs" role="group" aria-label="Ledger Filter">
              <button type="button" class="auto-vbs-tab ${vbsState.mapFilter === 'all' ? 'active' : ''}" data-vbs-map-filter="all">All (${allLedgers.length})</button>
              <button type="button" class="auto-vbs-tab ${vbsState.mapFilter === 'unmapped' ? 'active' : ''}" data-vbs-map-filter="unmapped">Unmapped (${unmappedCount})</button>
            </div>
          </div>
          ${Object.keys(vbsState.ledgerOverrides).length > 0
            ? `<button type="button" class="btn auto-invoice-sm-btn" id="auto-vbs-reset-mappings">${ICONS.reset}<span>Reset Mappings (${Object.keys(vbsState.ledgerOverrides).length})</span></button>`
            : ''}
        </div>

        <div class="auto-table-wrap" style="max-height:460px;overflow:auto;">
          <table class="auto-table auto-vbs-table">
            <thead>
              <tr>
                <th>Ledger Name</th>
                <th>Tally Group</th>
                <th class="num">CY Closing</th>
                <th class="num">PY Closing</th>
                <th>ICAI NCE Head</th>
              </tr>
            </thead>
            <tbody>
              ${filtered.length === 0
                ? `<tr><td colspan="5" class="auto-invoice-empty">No ledgers match the current filter.</td></tr>`
                : filtered.map((l) => {
                    const effective = vbsState.ledgerOverrides[l.ledger_name] || l.mapped_note;
                    const isOverridden = Object.prototype.hasOwnProperty.call(vbsState.ledgerOverrides, l.ledger_name);
                    return `
                      <tr class="${isOverridden ? 'auto-vbs-row-edited' : ''}">
                        <td><strong>${esc(l.ledger_name)}</strong></td>
                        <td class="auto-invoice-muted">${esc(l.parent || l.primary_group || '-')}</td>
                        <td class="num">₹${fmt(l.cy_closing)}</td>
                        <td class="num">₹${fmt(l.py_closing)}</td>
                        <td>
                          <select class="auto-invoice-select auto-vbs-map-select" data-ledger-name="${esc(l.ledger_name)}">
                            ${headOptionsHtml(effective)}
                          </select>
                        </td>
                      </tr>
                    `;
                  }).join('')}
            </tbody>
          </table>
        </div>

        <div class="auto-invoice-actions" style="margin-top:12px;">
          <button type="button" class="btn" id="auto-vbs-step2-back">Back to Period</button>
          <button type="button" class="btn btn-primary" id="auto-vbs-step2-next" ${vbsState.remappingBusy ? 'disabled' : ''}>
            <span>${vbsState.remappingBusy ? 'Recalculating...' : 'Apply Mapping & Continue'}</span>
            ${ICONS.chevronRight}
          </button>
        </div>
      </div>
    `;

    body.querySelector('#auto-vbs-map-search')?.addEventListener('input', (e) => {
      vbsState.mapSearch = e.target.value;
      renderVbsStep2(body, rootContainer, ctx);
      const inp = body.querySelector('#auto-vbs-map-search');
      if (inp) {
        inp.focus();
        inp.setSelectionRange(inp.value.length, inp.value.length);
      }
    });

    body.querySelectorAll('[data-vbs-map-filter]').forEach((btn) => {
      btn.addEventListener('click', () => {
        vbsState.mapFilter = btn.getAttribute('data-vbs-map-filter');
        renderVbsStep2(body, rootContainer, ctx);
      });
    });

    body.querySelector('#auto-vbs-reset-mappings')?.addEventListener('click', async () => {
      vbsState.ledgerOverrides = {};
      await applyLedgerRemappingOnServer(rootContainer, ctx, false);
    });

    body.querySelectorAll('.auto-vbs-map-select').forEach((sel) => {
      sel.addEventListener('change', async () => {
        const lName = sel.getAttribute('data-ledger-name');
        vbsState.ledgerOverrides[lName] = sel.value;
        await applyLedgerRemappingOnServer(rootContainer, ctx, false);
      });
    });

    body.querySelector('#auto-vbs-step2-back')?.addEventListener('click', () => {
      vbsState.step = 1;
      renderVerticalBS(rootContainer, ctx);
    });

    body.querySelector('#auto-vbs-step2-next')?.addEventListener('click', async () => {
      if (Object.keys(vbsState.ledgerOverrides).length > 0) {
        await applyLedgerRemappingOnServer(rootContainer, ctx, true);
      } else {
        vbsState.step = 3;
        renderVerticalBS(rootContainer, ctx);
      }
    });
  }

  function renderVbsStep3(body, rootContainer, ctx) {
    const fmt = ctx.formatCurrency;
    const balanceCheck = computeBalanceCheck(vbsState.data);

    body.innerHTML = `
      <div class="auto-vbs-sheet-card">
        <div class="auto-vbs-config-head">
          <div>
            <h3>Step 3: Review &amp; Inline Adjust</h3>
            <p class="auto-invoice-muted">Inspect Balance Sheet, Statement of P&amp;L, and Notes Summary. Edit any figure inline before exporting.</p>
          </div>
          <div class="auto-vbs-status-bar">
            ${balanceCheck.balanced
              ? `<span class="auto-badge high">${ICONS.check}<span>Balanced</span></span>`
              : `<span class="auto-badge low">${ICONS.alert}<span>Difference: ₹${fmt(balanceCheck.diff)}</span></span>`}
            ${Object.keys(vbsState.overrides).length > 0
              ? `<button type="button" class="btn auto-invoice-sm-btn" id="auto-vbs-reset-all">${ICONS.reset}<span>Reset Overrides (${Object.keys(vbsState.overrides).length})</span></button>`
              : ''}
          </div>
        </div>

        <div class="auto-vbs-toolbar">
          <div class="auto-vbs-tabs" role="tablist">
            <button type="button" class="auto-vbs-tab ${vbsState.activeTab === 'bs' ? 'active' : ''}" data-vbs-tab="bs">Balance Sheet</button>
            <button type="button" class="auto-vbs-tab ${vbsState.activeTab === 'pnl' ? 'active' : ''}" data-vbs-tab="pnl">Statement of Profit &amp; Loss</button>
            <button type="button" class="auto-vbs-tab ${vbsState.activeTab === 'notes' ? 'active' : ''}" data-vbs-tab="notes">Notes Summary</button>
          </div>
        </div>

        <div class="auto-table-wrap" id="auto-vbs-table-container">
          ${renderVbsTabTable(ctx)}
        </div>

        <div class="auto-invoice-actions" style="margin-top:12px;">
          <button type="button" class="btn" id="auto-vbs-step3-back">Back to Ledger Mapping</button>
          <button type="button" class="btn btn-primary" id="auto-vbs-step3-next">
            <span>Next: Multi-Format Export</span>
            ${ICONS.chevronRight}
          </button>
        </div>
      </div>
    `;

    body.querySelectorAll('[data-vbs-tab]').forEach((btn) => {
      btn.addEventListener('click', () => {
        vbsState.activeTab = btn.getAttribute('data-vbs-tab');
        renderVbsStep3(body, rootContainer, ctx);
      });
    });

    body.querySelector('#auto-vbs-reset-all')?.addEventListener('click', () => {
      vbsState.overrides = {};
      renderVbsStep3(body, rootContainer, ctx);
    });

    body.querySelectorAll('.auto-vbs-override-input').forEach((inp) => {
      inp.addEventListener('change', () => {
        const key = inp.getAttribute('data-override-key');
        const val = inp.value.trim();
        if (val === '') {
          delete vbsState.overrides[key];
        } else {
          vbsState.overrides[key] = toNum(val);
        }
        renderVbsStep3(body, rootContainer, ctx);
      });
    });

    body.querySelectorAll('[data-clear-override]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const rowKey = btn.getAttribute('data-clear-override');
        delete vbsState.overrides[`${rowKey}:cur`];
        delete vbsState.overrides[`${rowKey}:prev`];
        renderVbsStep3(body, rootContainer, ctx);
      });
    });

    body.querySelector('#auto-vbs-step3-back')?.addEventListener('click', () => {
      vbsState.step = 2;
      renderVerticalBS(rootContainer, ctx);
    });

    body.querySelector('#auto-vbs-step3-next')?.addEventListener('click', () => {
      vbsState.step = 4;
      renderVerticalBS(rootContainer, ctx);
    });
  }

  function renderVbsStep4(body, rootContainer, ctx) {
    const esc = ctx.escapeHtml;
    const fmt = ctx.formatCurrency;
    const balanceCheck = computeBalanceCheck(vbsState.data);
    const remapCount = Object.keys(vbsState.ledgerOverrides).length;
    const editCount = Object.keys(vbsState.overrides).length;

    const formats = [
      {
        fmt: 'xlsx',
        title: 'Official NCE Excel (.xlsx)',
        desc: 'Formula-safe ICAI Non-Corporate Entity workbook (Balance Sheet, P&L, and Notes 1–25).',
        icon: ICONS.layers,
        primary: true
      },
      {
        fmt: 'pdf',
        title: 'Audit PDF Report (.pdf)',
        desc: 'Clean, print-ready comparative Vertical Balance Sheet, P&L, Notes & Balance Check.',
        icon: ICONS.file,
        primary: false
      },
      {
        fmt: 'csv',
        title: 'Comparative CSV (.csv)',
        desc: 'Structured tabular export (Section, Note, Particulars, Current FY, Previous FY).',
        icon: ICONS.download,
        primary: false
      },
      {
        fmt: 'json',
        title: 'Structured JSON (.json)',
        desc: 'Full machine-readable comparative financial statements and Notes 3–25 payload.',
        icon: ICONS.send,
        primary: false
      }
    ];

    body.innerHTML = `
      <div class="auto-vbs-sheet-card">
        <div class="auto-vbs-config-head">
          <div>
            <h3>Step 4: Multi-Format Export</h3>
            <p class="auto-invoice-muted">
              <strong>${esc(vbsState.data?.entity_name || vbsState.curCompany)}</strong> &bull;
              ${esc(vbsState.data?.cy_label || vbsState.curTo)} vs ${esc(vbsState.data?.py_label || vbsState.prevTo)}
              ${remapCount ? ` &bull; ${remapCount} ledger(s) remapped` : ''}
              ${editCount ? ` &bull; ${editCount} inline adjustment(s)` : ''}
            </p>
          </div>
          <div class="auto-vbs-status-bar">
            ${balanceCheck.balanced
              ? `<span class="auto-badge high">${ICONS.check}<span>Balanced</span></span>`
              : `<span class="auto-badge low">${ICONS.alert}<span>Difference: ₹${fmt(balanceCheck.diff)}</span></span>`}
          </div>
        </div>

        <div class="auto-vbs-export-grid">
          ${formats.map((f) => `
            <div class="auto-vbs-export-card">
              <div class="auto-vbs-export-icon">${f.icon}</div>
              <div class="auto-vbs-export-meta">
                <strong>${esc(f.title)}</strong>
                <span>${esc(f.desc)}</span>
              </div>
              <button type="button" class="btn ${f.primary ? 'btn-primary' : ''}" data-vbs-export-fmt="${f.fmt}">
                ${ICONS.download}
                <span>Download .${f.fmt.toUpperCase()}</span>
              </button>
            </div>
          `).join('')}
        </div>

        <div class="auto-invoice-actions" style="margin-top:14px;">
          <button type="button" class="btn" id="auto-vbs-step4-back">Back to Review &amp; Adjust</button>
          <button type="button" class="btn" id="auto-vbs-step4-restart">${ICONS.reset}<span>Start New</span></button>
        </div>
      </div>
    `;

    body.querySelectorAll('[data-vbs-export-fmt]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const format = btn.getAttribute('data-vbs-export-fmt');
        handleExportVerticalBS(ctx, format);
      });
    });

    body.querySelector('#auto-vbs-step4-back')?.addEventListener('click', () => {
      vbsState.step = 3;
      renderVerticalBS(rootContainer, ctx);
    });

    body.querySelector('#auto-vbs-step4-restart')?.addEventListener('click', () => {
      vbsState.step = 1;
      vbsState.data = null;
      vbsState.ledgerOverrides = {};
      vbsState.overrides = {};
      renderVerticalBS(rootContainer, ctx);
    });
  }

  function getRowValue(tab, row, col) {
    const key = `${tab}:${row.id}:${col}`;
    if (Object.prototype.hasOwnProperty.call(vbsState.overrides, key)) {
      return toNum(vbsState.overrides[key]);
    }
    return toNum(col === 'cur' ? row.current_fy : row.previous_fy);
  }

  function computeEffectiveRows(tab, rows) {
    const list = Array.isArray(rows) ? rows : [];
    const computed = list.map((r, idx) => ({
      id: r.id || `${tab}_${idx}`,
      label: r.label || r.particulars || r.name || '',
      note: r.note || r.note_no || '',
      kind: r.kind || (r.is_header ? 'header' : (r.is_total ? 'total' : 'item')),
      side: r.side || '', // 'liabilities' | 'assets'
      section: r.section || '',
      current_fy: toNum(r.current_fy ?? r.cur ?? 0),
      previous_fy: toNum(r.previous_fy ?? r.prev ?? 0)
    }));

    // Recompute section totals if leaf items are edited
    const sectionTotals = {};
    computed.forEach((r) => {
      if (r.kind === 'item') {
        const cur = getRowValue(tab, r, 'cur');
        const prev = getRowValue(tab, r, 'prev');
        r._cur = cur;
        r._prev = prev;
        if (r.section) {
          if (!sectionTotals[r.section]) sectionTotals[r.section] = { cur: 0, prev: 0 };
          sectionTotals[r.section].cur += cur;
          sectionTotals[r.section].prev += prev;
        }
      }
    });

    computed.forEach((r) => {
      if (r.kind === 'total') {
        if (r.id === 'total_equity_and_liabilities') {
          const curSum = (sectionTotals.owners_funds?.cur || 0) + (sectionTotals.ncl?.cur || 0) + (sectionTotals.cl?.cur || 0);
          const prevSum = (sectionTotals.owners_funds?.prev || 0) + (sectionTotals.ncl?.prev || 0) + (sectionTotals.cl?.prev || 0);
          r._cur = round2(curSum);
          r._prev = round2(prevSum);
        } else if (r.id === 'total_assets') {
          const curSum = (sectionTotals.nca?.cur || 0) + (sectionTotals.ca?.cur || 0);
          const prevSum = (sectionTotals.nca?.prev || 0) + (sectionTotals.ca?.prev || 0);
          r._cur = round2(curSum);
          r._prev = round2(prevSum);
        } else if (r.id === 'period_net_profit') {
          r._cur = round2((sectionTotals.income?.cur || 0) - (sectionTotals.expenses?.cur || 0));
          r._prev = round2((sectionTotals.income?.prev || 0) - (sectionTotals.expenses?.prev || 0));
        } else if (r.section && sectionTotals[r.section]) {
          r._cur = round2(sectionTotals[r.section].cur);
          r._prev = round2(sectionTotals[r.section].prev);
        } else {
          r._cur = getRowValue(tab, r, 'cur');
          r._prev = getRowValue(tab, r, 'prev');
        }
      } else if (r.kind === 'header') {
        r._cur = null;
        r._prev = null;
      }
    });

    return computed;
  }

  function computeBalanceCheck(data) {
    if (!data || !Array.isArray(data.balance_sheet)) {
      return { balanced: true, diff: 0 };
    }
    const rows = computeEffectiveRows('bs', data.balance_sheet);
    let liab = 0;
    let assets = 0;
    const hasSide = rows.some((r) => r.kind === 'item' && (r.side === 'liabilities' || r.side === 'assets'));
    if (hasSide) {
      rows.forEach((r) => {
        if (r.kind === 'item') {
          if (r.side === 'liabilities') liab += toNum(r._cur);
          else if (r.side === 'assets') assets += toNum(r._cur);
        }
      });
    } else {
      const totals = rows.filter((r) => r.kind === 'total');
      if (totals.length >= 2) {
        liab = toNum(totals[0]._cur);
        assets = toNum(totals[totals.length - 1]._cur);
      }
    }
    const diff = round2(Math.abs(liab - assets));
    return { balanced: diff < 0.01, diff };
  }

  function renderVbsTabTable(ctx) {
    const esc = ctx.escapeHtml;
    const fmt = ctx.formatCurrency;
    const tab = vbsState.activeTab;
    const rawRows = tab === 'bs'
      ? vbsState.data.balance_sheet
      : (tab === 'pnl' ? vbsState.data.profit_and_loss : vbsState.data.notes);

    const rows = computeEffectiveRows(tab, rawRows);
    if (!rows.length) {
      return '<div class="auto-invoice-empty">No rows returned for this statement.</div>';
    }

    return `
      <table class="auto-table auto-vbs-table">
        <thead>
          <tr>
            <th>Particulars</th>
            <th class="num">Note No.</th>
            <th class="num">Current FY (${esc(vbsState.curTo.slice(0, 4))})</th>
            <th class="num">Previous FY (${esc(vbsState.prevTo.slice(0, 4))})</th>
            <th class="num">Variance</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          ${rows.map((r) => {
            if (r.kind === 'header') {
              return `<tr class="auto-vbs-row-header"><td colspan="6">${esc(r.label)}</td></tr>`;
            }
            if (r.kind === 'total') {
              const diff = round2(toNum(r._cur) - toNum(r._prev));
              return `
                <tr class="auto-vbs-row-total">
                  <td><strong>${esc(r.label)}</strong></td>
                  <td class="num">${esc(r.note)}</td>
                  <td class="num"><strong>₹${fmt(r._cur)}</strong></td>
                  <td class="num"><strong>₹${fmt(r._prev)}</strong></td>
                  <td class="num">${diff >= 0 ? '+' : ''}₹${fmt(diff)}</td>
                  <td></td>
                </tr>
              `;
            }

            const curKey = `${tab}:${r.id}:cur`;
            const prevKey = `${tab}:${r.id}:prev`;
            const isEdited = Object.prototype.hasOwnProperty.call(vbsState.overrides, curKey) ||
              Object.prototype.hasOwnProperty.call(vbsState.overrides, prevKey);
            const diff = round2(toNum(r._cur) - toNum(r._prev));

            return `
              <tr class="${isEdited ? 'auto-vbs-row-edited' : ''}">
                <td>${esc(r.label)}</td>
                <td class="num auto-invoice-muted">${esc(r.note)}</td>
                <td class="num">
                  <input type="number" step="0.01" class="auto-vbs-override-input" data-override-key="${esc(curKey)}" value="${toNum(r._cur).toFixed(2)}" />
                </td>
                <td class="num">
                  <input type="number" step="0.01" class="auto-vbs-override-input" data-override-key="${esc(prevKey)}" value="${toNum(r._prev).toFixed(2)}" />
                </td>
                <td class="num ${diff < 0 ? 'auto-vbs-neg' : ''}">${diff >= 0 ? '+' : ''}₹${fmt(diff)}</td>
                <td class="num">
                  ${isEdited ? `<button type="button" class="auto-invoice-icon-btn" data-clear-override="${esc(tab + ':' + r.id)}" title="Reset override">${ICONS.reset}</button>` : ''}
                </td>
              </tr>
            `;
          }).join('')}
        </tbody>
      </table>
    `;
  }

  async function handleFetchVerticalBS(container, ctx) {
    if (!vbsState.curCompany || !vbsState.prevCompany) {
      notify('Please select both Current FY and Previous FY companies.', 'warning');
      return;
    }

    const pb = (typeof window.showGlassProgressBar === 'function')
      ? window.showGlassProgressBar({
          title: 'Fetching Dual-FY Financials',
          subtitle: `Querying ${vbsState.curCompany} & ${vbsState.prevCompany} from Tally...`,
          initialPercent: 15
        })
      : null;

    const stopSim = pb ? pb.simulate(2400, 15, 90) : null;

    try {
      const res = await apiCall('/api/automation/vertical-bs/fetch', {
        method: 'POST',
        body: JSON.stringify({
          current_fy: {
            company: vbsState.curCompany,
            from_date: vbsState.curFrom,
            to_date: vbsState.curTo
          },
          previous_fy: {
            company: vbsState.prevCompany,
            from_date: vbsState.prevFrom,
            to_date: vbsState.prevTo
          }
        })
      });

      if (stopSim) stopSim();

      if (!res || !res.ok) {
        if (pb) pb.close();
        notify((res && res.error) || 'Failed to fetch financials from Tally', 'error');
        return;
      }

      const payload = res.data || res;
      vbsState.data = {
        entity_name: payload.entity_name || vbsState.curCompany,
        cy_label: payload.cy_label || vbsState.curTo,
        py_label: payload.py_label || vbsState.prevTo,
        balance_sheet: payload.balance_sheet || [],
        profit_and_loss: payload.profit_and_loss || [],
        notes: payload.notes || [],
        ledger_mappings: payload.ledger_mappings || [],
        available_heads: payload.available_heads || [],
        reconciliation_check: payload.reconciliation_check || {}
      };
      vbsState.ledgerOverrides = {};
      vbsState.overrides = {};
      vbsState.step = 2;

      if (pb) await pb.finish('Financials loaded for both FYs', 'Ready for Ledger Mapping');
      renderVerticalBS(container, ctx);
    } catch (err) {
      if (stopSim) stopSim();
      if (pb) pb.close();
      notify(err.message || 'Fetch failed', 'error');
    }
  }

  async function applyLedgerRemappingOnServer(container, ctx, advanceToStep3) {
    if (!vbsState.data) return;
    const mySeq = ++vbsState.remapSeq;
    vbsState.remappingBusy = true;
    try {
      const res = await apiCall('/api/automation/vertical-bs/remap', {
        method: 'POST',
        body: JSON.stringify({
          current_fy: { company: vbsState.curCompany, from_date: vbsState.curFrom, to_date: vbsState.curTo },
          previous_fy: { company: vbsState.prevCompany, from_date: vbsState.prevFrom, to_date: vbsState.prevTo },
          ledger_mappings: vbsState.ledgerOverrides
        })
      });
      if (mySeq !== vbsState.remapSeq) return;
      if (!res || !res.ok) {
        notify((res && res.error) || 'Failed to apply ledger mapping', 'error');
      } else {
        const payload = res.data || res;
        vbsState.data.balance_sheet = payload.balance_sheet || vbsState.data.balance_sheet;
        vbsState.data.profit_and_loss = payload.profit_and_loss || vbsState.data.profit_and_loss;
        vbsState.data.notes = payload.notes || vbsState.data.notes;
        vbsState.data.ledger_mappings = payload.ledger_mappings || vbsState.data.ledger_mappings;
        vbsState.data.reconciliation_check = payload.reconciliation_check || vbsState.data.reconciliation_check;
        if (advanceToStep3) {
          vbsState.step = 3;
        }
      }
    } catch (err) {
      if (mySeq !== vbsState.remapSeq) return;
      notify(err.message || 'Remapping failed', 'error');
    } finally {
      if (mySeq === vbsState.remapSeq) {
        vbsState.remappingBusy = false;
        renderVerticalBS(container, ctx);
      }
    }
  }

  async function handleExportVerticalBS(ctx, fmt = 'xlsx') {
    if (!vbsState.data) return;

    const format = String(fmt || 'xlsx').toLowerCase();
    const fmtMeta = {
      xlsx: { title: 'Generating Official NCE Excel', subtitle: 'Building Schedule III workbook (.xlsx)...', mime: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', label: 'Excel Workbook' },
      pdf: { title: 'Generating Audit PDF Report', subtitle: 'Rendering Vertical BS, P&L & Notes (.pdf)...', mime: 'application/pdf', label: 'PDF Document' },
      csv: { title: 'Generating Comparative CSV', subtitle: 'Building tabular CSV export (.csv)...', mime: 'text/csv', label: 'CSV File' },
      json: { title: 'Generating Structured JSON', subtitle: 'Formatting comparative statements (.json)...', mime: 'application/json', label: 'JSON File' }
    }[format] || { title: 'Exporting Statements', subtitle: `Building .${format}...`, mime: 'application/octet-stream', label: 'Export File' };

    const fallbackName = `Vertical_BS_${(vbsState.curCompany || 'Company').replace(/[^a-z0-9_-]/gi, '_')}.${format}`;
    let saveHandle = null;
    if (typeof window.showSaveFilePicker === 'function') {
      try {
        saveHandle = await window.showSaveFilePicker({
          suggestedName: fallbackName,
          types: [{
            description: fmtMeta.label,
            accept: { [fmtMeta.mime]: [`.${format}`] }
          }]
        });
      } catch (pickErr) {
        if (pickErr && pickErr.name === 'AbortError') {
          return; // User cancelled Save As dialog
        }
        saveHandle = null;
      }
    }

    const pb = (typeof window.showGlassProgressBar === 'function')
      ? window.showGlassProgressBar({
          title: fmtMeta.title,
          subtitle: fmtMeta.subtitle,
          initialPercent: 25
        })
      : null;

    const payload = {
      format,
      current_fy: { company: vbsState.curCompany, from_date: vbsState.curFrom, to_date: vbsState.curTo },
      previous_fy: { company: vbsState.prevCompany, from_date: vbsState.prevFrom, to_date: vbsState.prevTo },
      ledger_mappings: vbsState.ledgerOverrides,
      balance_sheet: computeEffectiveRows('bs', vbsState.data.balance_sheet).map((r) => ({
        ...r, current_fy: r._cur, previous_fy: r._prev
      })),
      profit_and_loss: computeEffectiveRows('pnl', vbsState.data.profit_and_loss).map((r) => ({
        ...r, current_fy: r._cur, previous_fy: r._prev
      })),
      notes: computeEffectiveRows('notes', vbsState.data.notes).map((r) => ({
        ...r, current_fy: r._cur, previous_fy: r._prev
      }))
    };

    try {
      const json = await apiCall('/api/automation/vertical-bs/export', {
        method: 'POST',
        body: JSON.stringify(payload)
      });

      if (!json || !json.ok) {
        if (pb) pb.close();
        notify((json && json.error) || 'Export failed', 'error');
        return;
      }

      const mimeType = json.mime_type || fmtMeta.mime;

      if (json.file_base64) {
        const bin = atob(json.file_base64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        const blob = new Blob([bytes], { type: mimeType });
        if (saveHandle) {
          const writable = await saveHandle.createWritable();
          await writable.write(blob);
          await writable.close();
        } else {
          triggerBlobDownload(blob, json.filename || fallbackName);
        }
      } else if (json.download_url) {
        const a = document.createElement('a');
        a.href = json.download_url;
        a.download = json.filename || fallbackName;
        document.body.appendChild(a);
        a.click();
        a.remove();
      }

      if (pb) await pb.finish(saveHandle ? `${format.toUpperCase()} saved to chosen location` : `${format.toUpperCase()} downloaded`, 'Export Complete');
    } catch (err) {
      if (pb) pb.close();
      notify(err.message || 'Export failed', 'error');
    }
  }

  function triggerBlobDownload(blob, filename) {
    const blobUrl = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = blobUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(blobUrl), 5000);
  }

  // =========================================================================
  // GLOBAL EXPORTS
  // =========================================================================
  window.VSBulkInvoice = {
    render: renderBulkInvoiceWizard
  };

  window.VSVerticalBS = {
    render: renderVerticalBS
  };
})();
