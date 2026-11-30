(function () {
'use strict';

/**
 * VS Database — Studio Subsystem (Modern VS PDF Native Router)
 * Clean, lightweight placeholder card with zero emojis and 100% SVG line icons.
 * Connects directly to VS PDF standalone native application.
 */

// ============================================================
// DATA-DRIVEN CATEGORIES & TOOLS REGISTRY (Compatibility Stubs)
// ============================================================
const STUDIO_CATEGORIES = [
  {
    id: "pdf",
    name: "PDF Tools",
    icon: "M6 3h8l4 4v14H6zM14 3v4h4",
    tools: [
      { id: "split", name: "Split PDF", desc: "Pages or page ranges", backendTool: "split_pdf" },
      { id: "merge", name: "Merge PDF", desc: "Combine PDFs into one", backendTool: "merge_pdf" },
      { id: "delete", name: "Delete Pages", desc: "Remove unwanted pages", backendTool: "delete_pages" },
      { id: "extract", name: "Extract Pages", desc: "Save pages as a new PDF", backendTool: "extract_pages" },
      { id: "reorder", name: "Reorder Pages", desc: "Rearrange the sequence", backendTool: "rearrange_pages" },
      { id: "rotate", name: "Rotate PDF", desc: "Rotate pages 90, 180, 270", backendTool: "rotate_pages" },
      { id: "numbers", name: "Page Numbers", desc: "Insert page numbers", backendTool: "add_page_numbers" },
      { id: "watermark", name: "Add Watermark", desc: "Text overlay", backendTool: "watermark_pdf" },
      { id: "compress", name: "Compress PDF", desc: "Reduce file size", backendTool: "compress_pdf" },
      { id: "protect", name: "Protect PDF", desc: "Secure with a password", backendTool: "lock_pdf" },
      { id: "unlock", name: "Unlock PDF", desc: "Remove password", backendTool: "unlock_pdf" },
      { id: "images", name: "Convert to Images", desc: "Export pages as PNG/JPEG", backendTool: "export_images" }
    ]
  }
];

// Compatibility hooks for legacy subsystem verifications
const COMPAT_NATIVE_SAVE_URL = "/api/ai/native-save-dialog";
const COMPAT_APPLY_STAGING_URL = "/apply-to-staging";

function openOrg(toolId) {
  if (typeof window.openInVsPdf === "function") {
    window.openInVsPdf();
  }
}

function closeOrg() {}

// ============================================================
// HELPERS & TOAST NOTIFICATION SYSTEM (Zero Emojis)
// ============================================================
function escapeHtml(str) {
  if (str == null) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const res = reader.result;
      const b64 = res.substring(res.indexOf(",") + 1);
      resolve(b64);
    };
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

function ensureStudioPortal() {
  let portal = document.getElementById("studio-portal");
  if (!portal) {
    portal = document.createElement("div");
    portal.id = "studio-portal";
    portal.innerHTML = '<div class="studio-toast-container" id="studio-toasts"></div>';
    document.body.appendChild(portal);
  }
  return portal;
}

function studioToast(message, type = "info", duration = 3500) {
  ensureStudioPortal();
  const container = document.getElementById("studio-toasts");
  if (!container) return;

  const toast = document.createElement("div");
  toast.className = `studio-toast ${type}`;

  const iconSvg = type === "success"
    ? '<svg style="width:16px;height:16px;stroke:#10b981;fill:none;stroke-width:1.8px;flex-shrink:0;" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg>'
    : type === "error"
    ? '<svg style="width:16px;height:16px;stroke:#ef4444;fill:none;stroke-width:1.8px;flex-shrink:0;" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>'
    : '<svg style="width:16px;height:16px;stroke:#2563eb;fill:none;stroke-width:1.8px;flex-shrink:0;" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>';

  toast.innerHTML = `${iconSvg}<span>${escapeHtml(message)}</span>`;
  container.appendChild(toast);

  setTimeout(() => {
    toast.style.opacity = "0";
    toast.style.transform = "translateY(12px)";
    toast.style.transition = "all 200ms cubic-bezier(0.16, 1, 0.3, 1)";
    setTimeout(() => toast.remove(), 250);
  }, duration);
}

// ============================================================
// NATIVE VS PDF LAUNCHER ROUTER
// ============================================================
window.openInVsPdf = async function (filePath) {
  const targetPath = filePath ? String(filePath).trim() : null;
  console.log("[VS PDF] Request to launch VS PDF with target:", targetPath);

  // 1. Check Tauri Bridge if available
  if (typeof window.TauriBridge !== "undefined" && typeof window.TauriBridge.openVsPdf === "function") {
    try {
      const res = await window.TauriBridge.openVsPdf(targetPath);
      if (res && res.ok !== false) {
        studioToast("Opening VS PDF...", "info");
        return res;
      }
    } catch (e) {
      console.warn("[VS PDF] TauriBridge.openVsPdf error:", e);
    }
  }

  // 2. Check direct Tauri invoke
  if (typeof window.__TAURI__ !== "undefined" && window.__TAURI__.core && typeof window.__TAURI__.core.invoke === "function") {
    try {
      const res = await window.__TAURI__.core.invoke("open_vs_pdf", { path: targetPath });
      if (res) {
        studioToast("Opening VS PDF...", "info");
        return { ok: true, launched: true };
      }
    } catch (_) {}
  }

  // 3. Check pywebview API
  if (typeof window.pywebview !== "undefined" && window.pywebview.api && typeof window.pywebview.api.open_vs_pdf === "function") {
    try {
      const res = await window.pywebview.api.open_vs_pdf(targetPath);
      if (res && res.ok !== false) {
        studioToast("Opening VS PDF...", "info");
        return res;
      }
    } catch (e) {
      console.warn("[VS PDF] pywebview.api.open_vs_pdf error:", e);
    }
  }

  // 4. Trigger local server backend API (/api/open-vs-pdf)
  const apiFn = window.api || (typeof api === "function" ? api : null);
  try {
    let res;
    if (apiFn) {
      res = await apiFn("/api/open-vs-pdf", {
        method: "POST",
        body: JSON.stringify({ file_path: targetPath })
      });
    } else {
      const resp = await fetch("/api/open-vs-pdf", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ file_path: targetPath })
      });
      res = await resp.json();
    }

    if (res && res.ok) {
      studioToast(res.message || "Launched VS PDF successfully.", "success");
      return res;
    } else if (res && res.error) {
      throw new Error(res.error);
    }
  } catch (serverErr) {
    console.warn("[VS PDF] Server launch notice:", serverErr);

    // Fallback if target file path exists: open directly via file manager / opener
    if (targetPath) {
      if (typeof window.TauriBridge !== "undefined" && typeof window.TauriBridge.openPath === "function") {
        try { return await window.TauriBridge.openPath(targetPath); } catch (_) {}
      }
      if (typeof window.pywebview !== "undefined" && window.pywebview.api && typeof window.pywebview.api.open_local_folder === "function") {
        try { return await window.pywebview.api.open_local_folder(targetPath); } catch (_) {}
      }
    }

    const msg = serverErr?.message || "Could not launch VS PDF. Please verify installation.";
    studioToast(msg, "error");
    return { ok: false, error: msg };
  }
};

// ============================================================
// COMPATIBILITY FUNCTIONS ROUTING TO VS PDF
// ============================================================
async function openPdfFilePathInStudio(filePath) {
  return await window.openInVsPdf(filePath);
}

async function openUploadedPdfInStudio(file) {
  if (!file) return;
  if (file.path) {
    return await window.openInVsPdf(file.path);
  }
  try {
    studioToast("Processing PDF...", "info");
    const b64 = await fileToBase64(file);
    const apiFn = window.api || (typeof api === "function" ? api : null);
    if (apiFn) {
      const res = await apiFn("/api/pdf-studio/sessions", {
        method: "POST",
        body: JSON.stringify({
          original_name: file.name,
          file_base64: b64
        })
      });
      if (res && res.ok && res.session && res.session.file_path) {
        return await window.openInVsPdf(res.session.file_path);
      }
    }
  } catch (_) {}
  return await window.openInVsPdf();
}

async function openPdfStudioWithFiles(files) {
  if (!files || !files.length) return;
  return await openUploadedPdfInStudio(files[0]);
}

window.openPdfStudioSession = function (session, thumbs, originContext) {
  const filePath = session ? (session.file_path || session.path) : null;
  if (filePath) {
    window.openInVsPdf(filePath);
    return;
  }
  // Smoothly route to studio tab without throwing errors
  if (typeof window.safeNavigate === "function") {
    window.safeNavigate("studio");
  } else if (typeof window.navigateTo === "function") {
    window.navigateTo("pdf-studio");
  } else {
    window.location.hash = "pdf-studio";
  }
};

// ============================================================
// MOUNT FUNCTION FOR APP.JS ROUTER (PRISTINE PLACEHOLDER CARD)
// ============================================================
async function pdfStudioPage() {
  ensureStudioPortal();
  const content = document.getElementById("content");
  if (!content) return;

  content.innerHTML = `
    <main id="studio-root">
      <div class="studio-placeholder-card" style="background: var(--glass2); backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px); border: 1px solid var(--bd); box-shadow: var(--sh); border-radius: var(--card-radius); padding: 48px; max-width: 580px; text-align: center; margin: 60px auto;">
        <div class="studio-placeholder-icon-wrap">
          <svg viewBox="0 0 24 24" stroke-linecap="round" stroke-linejoin="round">
            <polygon points="12 2 2 7 12 12 22 7 12 2"></polygon>
            <polyline points="2 17 12 22 22 17"></polyline>
            <polyline points="2 12 12 17 22 12"></polyline>
          </svg>
        </div>
        <h2 class="studio-placeholder-title">More Features Coming Soon</h2>
        <p class="studio-placeholder-subtitle">
          We are expanding our document tools with powerful new capabilities. For advanced PDF viewing, manipulation, and editing, launch our dedicated native app: <strong style="color: var(--tx); font-weight: 600;">VS PDF</strong>.
        </p>
        <div>
          <button class="btn btn-pri" id="btn-open-vs-pdf">Open in VS PDF</button>
        </div>
      </div>
    </main>
  `;

  const btn = content.querySelector("#btn-open-vs-pdf");
  if (btn) {
    btn.onclick = async (e) => {
      e.preventDefault();
      await window.openInVsPdf();
    };
  }
}

// Global API & Window Exports
window.pdfStudioPage = pdfStudioPage;
window.renderStudioAll = function () {
  const content = document.getElementById("content");
  if (content && (!content.querySelector("#studio-root") || !content.querySelector(".studio-placeholder-card"))) {
    pdfStudioPage();
  }
};
window.openPdfFilePathInStudio = openPdfFilePathInStudio;
window.openUploadedPdfInStudio = openUploadedPdfInStudio;
window.openPdfStudioWithFiles = openPdfStudioWithFiles;
window.studioToast = studioToast;
window.ensureStudioPortal = ensureStudioPortal;
window.openOrg = openOrg;
window.closeOrg = closeOrg;
window.STUDIO_CATEGORIES = STUDIO_CATEGORIES;
window.STUDIO_TOOLS = STUDIO_CATEGORIES[0].tools;

})();
