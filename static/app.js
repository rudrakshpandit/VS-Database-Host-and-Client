
window.APP_VERSION = '2.3.0';

// ==============================================================================
// PHASE 16: REAL-TIME SYNC, RBAC, GLASS OTP & SETTINGS LOCK HELPERS
// ==============================================================================
let currentDataVersion = 0;
let syncPollerActive = false;

function startRealtimeSync() {
  if (syncPollerActive) return;
  syncPollerActive = true;
  setInterval(async () => {
    if (window.__isSavingDocument || (typeof VSOfflineManager !== 'undefined' && VSOfflineManager.isOffline())) return;
    try {
      const res = await api('/api/sync/version', { timeout: 2000 });
      if (res && res.version) {
        if (currentDataVersion === 0) {
          currentDataVersion = res.version;
          return;
        }
        if (res.version > currentDataVersion) {
          currentDataVersion = res.version;
          console.log('[RealtimeSync] Remote data version updated:', res.version, 'refreshing active views...');

          // Keep global clients cache fresh across all tabs and views
          try {
            const cl = await api('/api/clients');
            if (Array.isArray(cl)) {
              clients = cl;
              if (current === 'clients' && typeof renderClients === 'function') {
                renderClients();
              }
            }
          } catch (_) {}

          if (current === 'dashboard' && typeof dashboardPage === 'function') {
            if (typeof loadStats === 'function') loadStats().catch(() => {});
            if (typeof loadActivity === 'function') loadActivity().catch(() => {});
          } else if (current === 'users' && typeof usersPage === 'function') {
            usersPage().catch(() => {});
          }
          // Only re-sync permissions if needed
          if (current === 'setup' || current === 'settings' || current === 'users') {
            api('/api/auth/status').then(st => {
              if (st && st.user) {
                currentUser = st.user;
                localStorage.setItem('vs-user-cache', JSON.stringify(currentUser));
                applyUserPermissions();
              }
            }).catch(() => {});
          }
        }
      }
    } catch (_) {}
  }, 1500);
}

function applyUserPermissions() {
  if (!currentUser) return;
  const perms = currentUser.permissions || {};
  const isHost = currentUser.role === 'host';

  const toggleNav = (page, allowed) => {
    const btn = document.querySelector(`nav button[data-page="${page}"]`);
    if (btn) btn.style.display = allowed ? 'flex' : 'none';
  };

  const canDrive = isHost || perms.can_access_drive !== false;
  const canBackup = isHost || perms.can_access_backup !== false;
  const canSetup = isHost || perms.can_access_setup !== false;
  const canSettings = canDrive || canBackup || canSetup;

  toggleNav('clients', isHost || perms.can_access_clients !== false);
  toggleNav('automation', isHost || perms.can_access_automation !== false);
  toggleNav('vs-ai', isHost || perms.can_access_vs_ai !== false);
  toggleNav('settings', canSettings);
  toggleNav('pdf-studio', isHost || perms.can_access_pdf_studio !== false);
  toggleNav('users', isHost);

  // If currently active page is now forbidden, safely redirect to dashboard
  if (!isHost) {
    if (current === 'automation' && perms.can_access_automation === false) { current = 'dashboard'; render(); }
    if (current === 'vs-ai' && perms.can_access_vs_ai === false) { current = 'dashboard'; render(); }
    if (current === 'settings') {
      if (!canSettings) {
        current = 'dashboard';
        render();
      } else if (
        (settingsSubTab === 'drive' && !canDrive) ||
        (settingsSubTab === 'backup' && !canBackup) ||
        (settingsSubTab === 'setup' && !canSetup)
      ) {
        settingsSubTab = canDrive ? 'drive' : (canBackup ? 'backup' : 'setup');
        render();
      }
    }
    if (current === 'backup' && !canBackup) { current = 'dashboard'; render(); }
    if (current === 'setup' && !canSetup) { current = 'dashboard'; render(); }
    if (current === 'users') { current = 'dashboard'; render(); }
  }
}

function showHostApprovalPinModal(pin, userName, seconds = 600) {
  const modal = document.createElement('div');
  modal.className = 'modal-backdrop';
  modal.style.cssText = 'position:fixed;inset:0;background:rgba(15,23,42,0.65);backdrop-filter:blur(8px);display:flex;align-items:center;justify-content:center;z-index:999999;';
  modal.innerHTML = `
    <div class="glass card" style="max-width:440px;width:92%;padding:28px 24px;text-align:center;box-shadow:0 25px 50px -12px rgba(0,0,0,0.35);">
      <div style="display:flex;justify-content:center;margin-bottom:12px;"><svg class="i" style="width:36px;height:36px;stroke:#2563eb;" aria-hidden="true"><use href="#zap"/></svg></div>
      <h2 style="font-size:20px;margin:0 0 6px;">Workstation Access Approved!</h2>
      <p class="muted" style="font-size:13px;line-height:1.4;margin:0 0 16px;">
        Workstation approved for <b>${escapeHtml(userName)}</b>.<br>
        Staff member must enter this 6-digit PIN on their PC:
      </p>
      <div style="display:flex;justify-content:center;gap:8px;margin:18px 0;">
        ${pin.split('').map(d => `<span style="display:inline-flex;width:44px;height:56px;align-items:center;justify-content:center;background:#fff;border:2.5px solid #2563eb;border-radius:12px;font-size:28px;font-weight:800;color:#1e40af;box-shadow:0 4px 12px rgba(37,99,235,0.2);">${d}</span>`).join('')}
      </div>
      <div style="font-size:12.5px;color:var(--muted);margin-bottom:20px;">
        PIN expires in: <b id="host-approve-timer">10:00</b>
      </div>
      <div style="display:flex;gap:10px;justify-content:center;">
        <button class="btn secondary" id="btn-copy-approve-pin"><svg class="i" style="width:14px;height:14px;margin-right:4px;" aria-hidden="true"><use href="#copy"/></svg>Copy PIN</button>
        <button class="btn p" id="btn-close-approve-modal">Done</button>
      </div>
    </div>
  `;
  document.body.appendChild(modal);

  let rem = seconds;
  const tId = setInterval(() => {
    rem--;
    const el = modal.querySelector('#host-approve-timer');
    if (!el || rem <= 0) {
      clearInterval(tId);
      if (el) el.textContent = 'Expired';
    } else {
      const m = Math.floor(rem / 60);
      const s = rem % 60;
      el.textContent = `${m}:${s < 10 ? '0' : ''}${s}`;
    }
  }, 1000);

  modal.querySelector('#btn-copy-approve-pin').onclick = () => {
    navigator.clipboard.writeText(pin);
    alert(`PIN ${pin} copied to clipboard!`);
  };
  modal.querySelector('#btn-close-approve-modal').onclick = () => {
    clearInterval(tId);
    modal.remove();
  };
}

function openUserPermissionsModal(userId, fullName, currentPerms = {}) {
  const modal = document.createElement('div');
  modal.className = 'modal-backdrop';
  modal.style.cssText = 'position:fixed;inset:0;background:rgba(15,23,42,0.65);backdrop-filter:blur(8px);display:flex;align-items:center;justify-content:center;z-index:999999;';
  
  const p = currentPerms || {};
  const isChecked = (key, def = true) => (p[key] !== undefined ? p[key] : def) ? 'checked' : '';
  const restrictedList = (p.restricted_clients || []).join(', ');

  modal.innerHTML = `
    <div class="glass card" style="max-width:560px;width:94%;padding:26px 24px;text-align:left;box-shadow:0 25px 50px -12px rgba(0,0,0,0.35);max-height:90vh;overflow-y:auto;">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;">
        <h2 style="font-size:18px;margin:0;display:flex;align-items:center;gap:8px;"><svg class="i" style="width:18px;height:18px;stroke:var(--pri);" aria-hidden="true"><use href="#key"/></svg>User Permissions & Access Control</h2>
        <button class="btn ib tip" id="btn-close-perms-x" data-t="Close" aria-label="Close dialog" style="font-size:16px;"><svg class="i" style="width:14px;height:14px;"><use href="#close"/></svg></button>
      </div>
      <p class="muted" style="font-size:13px;margin:0 0 16px;">
        Configure granular powers and access restrictions for <b>${escapeHtml(fullName || userId)}</b> (<code>${escapeHtml(userId)}</code>):
      </p>

      <div class="vs-perm-grid">
        <div class="vs-perm-item">
          <label for="p-clients">Access Clients (View & Search)</label>
          <input type="checkbox" id="p-clients" ${isChecked('can_access_clients', true)}>
        </div>
        <div class="vs-perm-item">
          <label for="p-del-clients">Allow Deleting Clients</label>
          <input type="checkbox" id="p-del-clients" ${isChecked('can_delete_clients', false)}>
        </div>
        <div class="vs-perm-item">
          <label for="p-del-files">Allow Deleting Files</label>
          <input type="checkbox" id="p-del-files" ${isChecked('can_delete_files', false)}>
        </div>
        <div class="vs-perm-item">
          <label for="p-automation">Access Automation Tab</label>
          <input type="checkbox" id="p-automation" ${isChecked('can_access_automation', true)}>
        </div>
        <div class="vs-perm-item">
          <label for="p-vs-ai">Access VS AI Assistant Tab</label>
          <input type="checkbox" id="p-vs-ai" ${isChecked('can_access_vs_ai', true)}>
        </div>
        <div class="vs-perm-item">
          <label for="p-drive">Access Google Drive Tab</label>
          <input type="checkbox" id="p-drive" ${isChecked('can_access_drive', true)}>
        </div>
        <div class="vs-perm-item">
          <label for="p-backup">Access Backup & Restore Tab</label>
          <input type="checkbox" id="p-backup" ${isChecked('can_access_backup', false)}>
        </div>
        <div class="vs-perm-item">
          <label for="p-pdf">Access PDF Studio Tab</label>
          <input type="checkbox" id="p-pdf" ${isChecked('can_access_pdf_studio', true)}>
        </div>
        <div class="vs-perm-item">
          <label for="p-setup">Access Setup Tab</label>
          <input type="checkbox" id="p-setup" ${isChecked('can_access_setup', false)}>
        </div>
        <div class="vs-perm-item">
          <label for="p-settings">Direct Settings Modification</label>
          <input type="checkbox" id="p-settings" ${isChecked('can_edit_settings', false)}>
        </div>
      </div>

      <div style="margin-top:16px;">
        <label style="font-size:12.5px;font-weight:700;display:block;margin-bottom:4px;color:#334155;">
          Restricted Client File Numbers (Comma-separated)
        </label>
        <p class="muted" style="font-size:11.5px;margin:0 0 6px;">
          These specific clients will be completely hidden from this staff member.
        </p>
        <input id="p-restricted-clients" value="${escapeHtml(restrictedList)}" placeholder="e.g. VS001, VS008, VS015" style="width:100%;font-size:13px;padding:8px 12px;border:1px solid #cbd5e1;border-radius:8px;">
      </div>

      <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:22px;">
        <button class="btn secondary" id="btn-cancel-perms">Cancel</button>
        <button class="btn p" id="btn-save-perms">Save Permissions</button>
      </div>
    </div>
  `;
  document.body.appendChild(modal);

  modal.querySelector('#btn-close-perms-x').onclick = () => modal.remove();
  modal.querySelector('#btn-cancel-perms').onclick = () => modal.remove();

  modal.querySelector('#btn-save-perms').onclick = async () => {
    const rawRestricted = modal.querySelector('#p-restricted-clients').value.trim();
    const restricted_clients = rawRestricted ? rawRestricted.split(',').map(s => s.trim().toUpperCase()).filter(Boolean) : [];

    const newPerms = {
      can_access_clients: modal.querySelector('#p-clients').checked,
      can_delete_clients: modal.querySelector('#p-del-clients').checked,
      can_delete_files: modal.querySelector('#p-del-files').checked,
      can_access_automation: modal.querySelector('#p-automation').checked,
      can_access_vs_ai: modal.querySelector('#p-vs-ai').checked,
      can_access_drive: modal.querySelector('#p-drive').checked,
      can_access_backup: modal.querySelector('#p-backup').checked,
      can_access_pdf_studio: modal.querySelector('#p-pdf').checked,
      can_access_setup: modal.querySelector('#p-setup').checked,
      can_edit_settings: modal.querySelector('#p-settings').checked,
      restricted_clients
    };

    try {
      await api('/api/admin/users/permissions', {
        method: 'POST',
        body: JSON.stringify({ user_id: userId, permissions: newPerms })
      });
      alert(`Permissions updated successfully for ${fullName || userId}!`);
      modal.remove();
      if (typeof usersPage === 'function') await usersPage();
    } catch (e) {
      alert(`Failed to save permissions: ${e.message}`);
    }
  };
}


// =========================================================================
// NATIVE WINDOWS DESKTOP SHELL HARDENING
// =========================================================================
(function initNativeDesktopShell() {
  // 1. Disable browser context menu except on editable text inputs
  document.addEventListener('contextmenu', (e) => {
    if (e.target && (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || e.target.isContentEditable)) {
      return;
    }
    e.preventDefault();
  }, false);

  // 2. Suppress browser shortcuts (F5, Ctrl+R reload, Ctrl+U view source, F12 inspect)
  document.addEventListener('keydown', (e) => {
    if (e.key === 'F5' || ((e.ctrlKey || e.metaKey) && (e.key === 'r' || e.key === 'R'))) {
      e.preventDefault();
    }
    if ((e.ctrlKey || e.metaKey) && (e.key === 'u' || e.key === 'U')) {
      e.preventDefault();
    }
    if (e.key === 'F12' || ((e.ctrlKey || e.metaKey) && e.shiftKey && (e.key === 'I' || e.key === 'i'))) {
      e.preventDefault();
    }
  }, false);

  // 3. Universal Native Drag & Drop Handler for Desktop App
  let windowDragCounter = 0;

  function hasExternalFiles(e) {
    if (!e || !e.dataTransfer) return false;
    if (e.dataTransfer.types) {
      const types = Array.from(e.dataTransfer.types);
      return types.includes('Files') || types.includes('application/x-moz-file');
    }
    return false;
  }

  window.addEventListener('dragenter', (e) => {
    if (hasExternalFiles(e)) {
      windowDragCounter++;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
      const overlay = document.getElementById('vs-global-drop-overlay');
      if (overlay) overlay.classList.add('active');
    }
  }, false);

  window.addEventListener('dragover', (e) => {
    if (hasExternalFiles(e)) {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
    } else {
      e.preventDefault();
    }
  }, false);

  window.addEventListener('dragleave', (e) => {
    if (hasExternalFiles(e)) {
      windowDragCounter = Math.max(0, windowDragCounter - 1);
      if (windowDragCounter === 0) {
        const overlay = document.getElementById('vs-global-drop-overlay');
        if (overlay) overlay.classList.remove('active');
      }
    }
  }, false);

  window.addEventListener('drop', async (e) => {
    const overlay = document.getElementById('vs-global-drop-overlay');
    if (overlay) overlay.classList.remove('active');
    windowDragCounter = 0;

    // If dropped directly into a specialized modal/element with its own ondrop handler, let it handle
    if (e.target && (e.target.closest('#merge-dropzone') || e.target.closest('#insert-dropzone') || e.target.closest('#save-dropzone') || e.target.closest('#pdf-studio-open-dropzone') || e.target.closest('#auto-statement-dropzone') || e.target.closest('#auto-inv-dropzone'))) {
      return;
    }

    if (!hasExternalFiles(e) && (!e.dataTransfer || !e.dataTransfer.files || !e.dataTransfer.files.length)) {
      e.preventDefault();
      return;
    }

    e.preventDefault();
    const rawFiles = Array.from(e.dataTransfer.files || []);
    if (!rawFiles.length) return;

    // If currently in PDF Studio and a single PDF was dropped anywhere on the window
    if (typeof current !== 'undefined' && current === 'pdf-studio' && rawFiles.length === 1 && rawFiles[0].name.toLowerCase().endsWith('.pdf')) {
      if (typeof window.openUploadedPdfInStudio === 'function') {
        await window.openUploadedPdfInStudio(rawFiles[0]);
        return;
      }
    }

    // Route dropped files directly into the Save Files workspace
    if (typeof current !== 'undefined' && current !== 'save') {
      if (typeof navigateTo === 'function') {
        navigateTo('save');
      } else {
        current = 'save';
        window.location.hash = 'save';
        if (typeof nav === 'function') nav();
      }
    }

    if (typeof window.saveAddIncomingFiles === 'function') {
      await window.saveAddIncomingFiles(rawFiles);
      showNativeToast(`Added ${rawFiles.length} file(s) to Save workspace`, 'success');
    } else {
      window._pendingDroppedFiles = (window._pendingDroppedFiles || []).concat(rawFiles);
      showNativeToast(`Imported ${rawFiles.length} file(s) into Save workspace`, 'success');
    }
  }, false);
})();

// Universal HTML Escaper (avoids lexical redeclaration collisions across script tags)
if (typeof window.escapeHtml !== 'function') {
  window.escapeHtml = function(value) {
    return String(value || '').replace(/[&<>'"]/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[char]));
  };
}
var escapeHtml = window.escapeHtml;

// Native Toast Notifications
function showNativeToast(message, type = 'info', duration = 4000) {
  let container = document.getElementById('vs-native-toast-container');
  if (!container) {
    container = document.createElement('div');
    container.id = 'vs-native-toast-container';
    document.body.appendChild(container);
  }

  const icons = {
    success: '<svg class="i" style="width:16px;height:16px;stroke:var(--ok);"><use href="#check"/></svg>',
    error: '<svg class="i" style="width:16px;height:16px;stroke:var(--er);"><use href="#alert"/></svg>',
    warning: '<svg class="i" style="width:16px;height:16px;stroke:var(--wn);"><use href="#alert"/></svg>',
    info: '<svg class="i" style="width:16px;height:16px;stroke:var(--pri);"><use href="#info"/></svg>'
  };

  const toast = document.createElement('div');
  toast.className = `vs-native-toast toast-${type}`;
  toast.innerHTML = `
    <span class="vs-native-toast-icon">${icons[type] || icons.info}</span>
    <div class="vs-native-toast-body">${message}</div>
    <button type="button" class="vs-native-toast-close" title="Dismiss"><svg class="i" style="width:12px;height:12px;"><use href="#close"/></svg></button>
  `;

  toast.querySelector('.vs-native-toast-close').onclick = () => {
    toast.style.opacity = '0';
    toast.style.transform = 'translateY(10px) scale(0.95)';
    setTimeout(() => toast.remove(), 250);
  };

  container.appendChild(toast);

  if (duration > 0) {
    setTimeout(() => {
      if (toast.isConnected) {
        toast.style.opacity = '0';
        toast.style.transform = 'translateY(10px) scale(0.95)';
        setTimeout(() => toast.remove(), 250);
      }
    }, duration);
  }
}
window.showNativeToast = showNativeToast;

// Native Modal Alert (Replacing browser alert())
function showNativeAlert(message, { title = 'VS Database', type = 'info' } = {}) {
  const existing = document.getElementById('vs-native-alert-modal');
  if (existing) existing.remove();

  const icons = {
    success: '<svg class="i" style="width:22px;height:22px;stroke:var(--ok);"><use href="#check"/></svg>',
    error: '<svg class="i" style="width:22px;height:22px;stroke:var(--er);"><use href="#alert"/></svg>',
    warning: '<svg class="i" style="width:22px;height:22px;stroke:var(--wn);"><use href="#alert"/></svg>',
    info: '<svg class="i" style="width:22px;height:22px;stroke:var(--pri);"><use href="#info"/></svg>'
  };

  const overlay = document.createElement('div');
  overlay.className = 'vs-native-alert-overlay';
  overlay.id = 'vs-native-alert-modal';

  overlay.innerHTML = `
    <div class="vs-native-alert-card">
      <div class="vs-native-alert-header">
        <span style="font-size:22px;display:flex;align-items:center;">${icons[type] || icons.info}</span>
        <h3>${title}</h3>
      </div>
      <div class="vs-native-alert-msg">${typeof message === 'string' ? message.replace(/\n/g, '<br>') : String(message)}</div>
      <div class="vs-native-alert-actions">
        <button type="button" class="btn primary" id="vs-native-alert-ok-btn" style="min-width:90px;padding:8px 20px;font-size:13px;">OK</button>
      </div>
    </div>
  `;

  document.body.appendChild(overlay);

  const okBtn = overlay.querySelector('#vs-native-alert-ok-btn');
  const closeAlert = () => {
    overlay.remove();
    if (window.VSKeyboard && window.VSKeyboard.releaseFocus) {
      window.VSKeyboard.releaseFocus(overlay);
    }
  };
  okBtn.onclick = closeAlert;
  overlay.onclick = (e) => { if (e.target === overlay) closeAlert(); };
  if (window.VSKeyboard && window.VSKeyboard.trapFocus) {
    window.VSKeyboard.trapFocus(overlay, okBtn);
  } else {
    okBtn.focus();
  }
}
window.showNativeAlert = showNativeAlert;

// Native Confirmation Modal
function showNativeConfirm(message, { title = 'VS Database', confirmText = 'Confirm', cancelText = 'Cancel' } = {}) {
  return new Promise((resolve) => {
    const existing = document.getElementById('vs-native-confirm-modal');
    if (existing) existing.remove();

    const overlay = document.createElement('div');
    overlay.className = 'vs-native-alert-overlay';
    overlay.id = 'vs-native-confirm-modal';

    overlay.innerHTML = `
      <div class="vs-native-alert-card">
        <div class="vs-native-alert-header">
          <span style="font-size:22px;display:flex;align-items:center;"><svg class="i" style="width:22px;height:22px;stroke:var(--pri);"><use href="#info"/></svg></span>
          <h3>${title}</h3>
        </div>
        <div class="vs-native-alert-msg">${typeof message === 'string' ? message.replace(/\n/g, '<br>') : String(message)}</div>
        <div class="vs-native-alert-actions">
          <button type="button" class="btn secondary" id="vs-confirm-cancel-btn" style="padding:8px 18px;font-size:13px;">${cancelText}</button>
          <button type="button" class="btn primary" id="vs-confirm-ok-btn" style="padding:8px 18px;font-size:13px;">${confirmText}</button>
        </div>
      </div>
    `;

    document.body.appendChild(overlay);

    const onFinish = (res) => {
      overlay.remove();
      if (window.VSKeyboard && window.VSKeyboard.releaseFocus) {
        window.VSKeyboard.releaseFocus(overlay);
      }
      resolve(res);
    };

    const cancelBtn = overlay.querySelector('#vs-confirm-cancel-btn');
    const okBtn = overlay.querySelector('#vs-confirm-ok-btn');
    cancelBtn.onclick = () => onFinish(false);
    okBtn.onclick = () => onFinish(true);
    overlay.onclick = (e) => { if (e.target === overlay) onFinish(false); };

    if (window.VSKeyboard && window.VSKeyboard.trapFocus) {
      window.VSKeyboard.trapFocus(overlay, cancelBtn);
    } else if (cancelBtn) {
      cancelBtn.focus();
    }
  });
}
window.showNativeConfirm = showNativeConfirm;

// Monkey-patch window.alert to render our native dialog automatically
window.alert = function(msg) {
  showNativeAlert(msg, { title: 'VS Database', type: String(msg).toLowerCase().includes('failed') || String(msg).toLowerCase().includes('error') ? 'error' : 'info' });
};

const getDeviceId = () => {
  let id = localStorage.getItem('vs-device-id');
  if (!id) {
    id = 'dev-' + ((typeof crypto !== 'undefined' && crypto.randomUUID) ? crypto.randomUUID() : (Math.random().toString(36).substring(2, 15) + Math.random().toString(36).substring(2, 15)));
    localStorage.setItem('vs-device-id', id);
  }
  return id;
};
const getDeviceName = () => localStorage.getItem('vs-device-name') || '';
const setDeviceName = (name) => localStorage.setItem('vs-device-name', name);
const getSessionToken = () => localStorage.getItem('vs-session-token') || sessionStorage.getItem('vs-session-token') || '';
const setSessionToken = (token) => {
  if (token) {
    localStorage.setItem('vs-session-token', token);
    sessionStorage.setItem('vs-session-token', token);
  }
};
const clearSessionToken = () => {
  localStorage.removeItem('vs-session-token');
  sessionStorage.removeItem('vs-session-token');
};

// ADR-015: Centralized Host-Client Architecture with Offline Read-Only Mode
const VSOfflineManager = {
  STATE_CHECKING: 'CHECKING',
  STATE_ONLINE: 'ONLINE',
  STATE_OFFLINE: 'OFFLINE',
  STATE_RECONNECTING: 'RECONNECTING',
  STATE_REVOKED: 'REVOKED',

  currentState: 'ONLINE',
  consecutiveFailures: 0,
  heartbeatInterval: null,
  heartbeatInFlight: false,
  cachedClientsKey: 'vs_cached_clients_ro',
  lastOnlineTimestamp: Date.now(),
  initialized: false,

  async init() {
    if (this.initialized) return;
    this.initialized = true;
    this.injectStyles();

    let isClient = false;
    try {
      if (window.TauriBridge && typeof window.TauriBridge.isClientMode === 'function') {
        isClient = await window.TauriBridge.isClientMode();
      }
    } catch (_) {}

    if (isClient) {
      this.currentState = this.STATE_CHECKING;
      this.lockdownMutations();
      this.showCheckingBanner();
      const contentEl = document.querySelector('#content');
      if (contentEl && (!contentEl.firstElementChild || contentEl.innerHTML.trim() === '' || !window.__vsDashboardRendered)) {
        renderSkeletonLoader(true);
      }

      // Hot Cached Connection State Check
      let isHotOnline = false;
      let hotState = null;
      try {
        if (window.TauriBridge && typeof window.TauriBridge.getClientConnectionState === 'function') {
          hotState = await window.TauriBridge.getClientConnectionState();
        } else if (window.pywebview?.api?.get_client_connection_state) {
          hotState = await window.pywebview.api.get_client_connection_state();
        }
      } catch (_) {}

      if (!hotState) {
        try {
          const raw = localStorage.getItem('vs_client_connection_state') || localStorage.getItem('vs-client-connection-state');
          if (raw) hotState = JSON.parse(raw);
        } catch (_) {}
      }
      if (typeof hotState === 'string') {
        try { hotState = JSON.parse(hotState); } catch (_) {}
      }

      const nowSec = Date.now() / 1000;
      if (hotState && (hotState.connected === true || hotState.status === 'online') && (!hotState.last_ping || (nowSec - hotState.last_ping) < 60)) {
        isHotOnline = true;
        if (hotState.host_url && window.TauriBridge && typeof window.TauriBridge.setHostUrl === 'function') {
          window.TauriBridge.setHostUrl(hotState.host_url);
        }
        try {
          localStorage.setItem('vs_client_connection_state', JSON.stringify(hotState));
        } catch (_) {}
      }

      if (isHotOnline) {
        this.currentState = this.STATE_ONLINE;
        this.consecutiveFailures = 0;
        this.hideBanners();
        this.unlockMutations();
        console.log('[OfflineManager] Hot connection state verified! Instant ONLINE connect in <100ms.');
        window.dispatchEvent(new CustomEvent('vsofflinechanged', { detail: { state: this.STATE_ONLINE, hot: true } }));
        this.startHeartbeat(false);
      } else {
        this.startHeartbeat(true);
      }
    } else {
      this.startHeartbeat(false);
    }
    console.log('[OfflineManager] Initialized. Monitoring Host reachability...');
  },

  getState() {
    return this.currentState;
  },

  isOffline() {
    return this.currentState === this.STATE_OFFLINE;
  },

  isRevoked() {
    return this.currentState === this.STATE_REVOKED;
  },

  startHeartbeat(checkImmediately = false) {
    if (this.heartbeatInterval) clearInterval(this.heartbeatInterval);
    if (checkImmediately) this.checkHeartbeat();
    this.heartbeatInterval = setInterval(() => this.checkHeartbeat(), 8000);
  },

  async checkHeartbeat() {
    if (this.currentState === this.STATE_REVOKED || this.heartbeatInFlight) return;
    this.heartbeatInFlight = true;

    if (this.currentState === this.STATE_CHECKING) {
      const contentEl = document.querySelector('#content');
      if (contentEl && (!contentEl.firstElementChild || contentEl.innerHTML.trim() === '' || !window.__vsDashboardRendered)) {
        renderSkeletonLoader(true);
      }
    }

    const healthUrl = (window.TauriBridge && typeof window.TauriBridge.resolveApiUrl === 'function')
      ? window.TauriBridge.resolveApiUrl('/api/health')
      : '/api/health';

    const controller = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    let timeoutId = null;
    if (controller) {
      timeoutId = setTimeout(() => controller.abort(), 4500);
    }

    try {
      const resp = await fetch(healthUrl, {
        method: 'GET',
        signal: controller ? controller.signal : undefined,
        headers: { 'X-VS-Device-Id': getDeviceId() }
      });

      if (resp.ok) {
        if (this.consecutiveFailures > 0 || this.currentState === this.STATE_OFFLINE) {
          console.log('[OfflineManager] Host response detected! Initiating session revalidation...');
          await this.handleReconnection();
        } else {
          const wasChecking = this.currentState === this.STATE_CHECKING;
          this.consecutiveFailures = 0;
          this.currentState = this.STATE_ONLINE;
          this.lastOnlineTimestamp = Date.now();
          if (wasChecking) {
            this.hideBanners();
            this.unlockMutations();
            window.dispatchEvent(new CustomEvent('vsofflinechanged', { detail: { state: this.STATE_ONLINE } }));
          }
        }
      } else {
        this.handleFailure();
      }
    } catch (e) {
      this.handleFailure();
    } finally {
      if (timeoutId) clearTimeout(timeoutId);
      this.heartbeatInFlight = false;
    }
  },

  handleFailure() {
    this.consecutiveFailures++;
    if (this.consecutiveFailures >= 3 && this.currentState !== this.STATE_OFFLINE) {
      this.transitionToOffline();
    }
  },

  transitionToOffline() {
    this.currentState = this.STATE_OFFLINE;
    console.warn('[OfflineManager] Host server disconnected! Transitioned to OFFLINE READ-ONLY MODE.');
    this.showOfflineBanner();
    this.lockdownMutations();
    window.dispatchEvent(new CustomEvent('vsofflinechanged', { detail: { state: this.STATE_OFFLINE } }));
  },

  async handleReconnection() {
    this.currentState = this.STATE_RECONNECTING;
    this.showReconnectingBanner();

    try {
      const validateUrl = (window.TauriBridge && typeof window.TauriBridge.resolveApiUrl === 'function')
        ? window.TauriBridge.resolveApiUrl('/api/auth/validate-session')
        : '/api/auth/validate-session';

      const resp = await fetch(validateUrl, {
        method: 'GET',
        headers: {
          'X-VS-Device-Id': getDeviceId(),
          ...(getSessionToken() ? { 'X-VS-Session-Token': getSessionToken(), 'Authorization': `Bearer ${getSessionToken()}` } : {})
        },
        credentials: 'include'
      });

      if (resp.status === 403) {
        const body = await resp.json().catch(() => ({}));
        if (body.error && body.error.toLowerCase().includes('revoked')) {
          this.transitionToRevoked();
          return;
        }
      }

      this.consecutiveFailures = 0;
      this.currentState = this.STATE_ONLINE;
      this.lastOnlineTimestamp = Date.now();
      console.log('[OfflineManager] Reconnected to Host! Restored ONLINE mode.');
      this.hideBanners();
      this.unlockMutations();
      window.dispatchEvent(new CustomEvent('vsofflinechanged', { detail: { state: this.STATE_ONLINE } }));

      // Refresh records from authoritative host
      if (typeof clientsPage === 'function' && current === 'clients') {
        api('/api/clients').then(cl => {
          if (Array.isArray(cl)) {
            clients = cl;
            if (typeof renderClients === 'function') renderClients();
          }
        }).catch(() => {});
      }
    } catch (e) {
      console.warn('[OfflineManager] Reconnection validation failed, remaining offline:', e);
      this.transitionToOffline();
    }
  },

  transitionToRevoked() {
    this.currentState = this.STATE_REVOKED;
    if (this.heartbeatInterval) clearInterval(this.heartbeatInterval);
    this.clearCache();
    console.error('[OfflineManager] DEVICE REVOKED by host administrator.');
    this.showRevokedOverlay();
    window.dispatchEvent(new CustomEvent('vsofflinechanged', { detail: { state: this.STATE_REVOKED } }));
  },

  clearCache() {
    this._memoryCache = null;
    try {
      sessionStorage.removeItem(this.cachedClientsKey);
      localStorage.removeItem(this.cachedClientsKey);
    } catch (e) {}
  },

  _bufferToBase64(buffer) {
    let binary = '';
    const bytes = new Uint8Array(buffer);
    for (let i = 0; i < bytes.byteLength; i++) {
      binary += String.fromCharCode(bytes[i]);
    }
    return (typeof btoa === 'function') ? btoa(binary) : Buffer.from(binary, 'binary').toString('base64');
  },

  _base64ToBuffer(base64) {
    const binary = (typeof atob === 'function') ? atob(base64) : Buffer.from(base64, 'base64').toString('binary');
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
      bytes[i] = binary.charCodeAt(i);
    }
    return bytes.buffer;
  },

  async _deriveEncryptionKey(saltBytes) {
    const cryptoObj = (typeof window !== 'undefined' && window.crypto) ? window.crypto : globalThis.crypto;
    if (!cryptoObj || !cryptoObj.subtle) return null;
    const deviceId = getDeviceId() || 'dev-default-unbound';
    const sessionToken = (typeof getSessionToken === 'function' ? getSessionToken() : '') || 'vs-ro-token-salt';
    const secret = `${deviceId}:${sessionToken}`;
    const enc = new TextEncoder();
    const keyMaterial = await cryptoObj.subtle.importKey(
      'raw',
      enc.encode(secret),
      { name: 'PBKDF2' },
      false,
      ['deriveKey']
    );
    return await cryptoObj.subtle.deriveKey(
      {
        name: 'PBKDF2',
        salt: saltBytes,
        iterations: 10000,
        hash: 'SHA-256'
      },
      keyMaterial,
      { name: 'AES-GCM', length: 256 },
      false,
      ['encrypt', 'decrypt']
    );
  },

  async encryptPayload(plaintextObj) {
    const cryptoObj = (typeof window !== 'undefined' && window.crypto) ? window.crypto : globalThis.crypto;
    if (!cryptoObj || !cryptoObj.subtle) {
      return { v: 0, raw: plaintextObj };
    }
    const salt = cryptoObj.getRandomValues(new Uint8Array(16));
    const iv = cryptoObj.getRandomValues(new Uint8Array(12));
    const key = await this._deriveEncryptionKey(salt);
    const enc = new TextEncoder();
    const encodedData = enc.encode(JSON.stringify(plaintextObj));
    const ciphertextBuffer = await cryptoObj.subtle.encrypt(
      { name: 'AES-GCM', iv },
      key,
      encodedData
    );
    return {
      v: 1,
      algo: 'AES-GCM-256',
      kdf: 'PBKDF2-SHA256-100K',
      salt: this._bufferToBase64(salt),
      iv: this._bufferToBase64(iv),
      ciphertext: this._bufferToBase64(ciphertextBuffer),
      deviceId: getDeviceId(),
      cachedAt: plaintextObj.timestamp,
      expiresAt: plaintextObj.expiresAt
    };
  },

  async decryptRecord(record) {
    if (!record) return null;
    if (record.v === 0 && record.raw) return record.raw;
    const cryptoObj = (typeof window !== 'undefined' && window.crypto) ? window.crypto : globalThis.crypto;
    if (!cryptoObj || !cryptoObj.subtle) return null;

    // Device binding check
    if (record.deviceId && record.deviceId !== getDeviceId()) {
      console.warn('[OfflineManager] Cache device binding mismatch. Refusing decryption.');
      return null;
    }

    // Expiry check (12-hour TTL)
    if (record.expiresAt && Date.now() > new Date(record.expiresAt).getTime()) {
      console.warn('[OfflineManager] Cache expired. Purging.');
      this.clearCache();
      return null;
    }

    try {
      const salt = new Uint8Array(this._base64ToBuffer(record.salt));
      const iv = new Uint8Array(this._base64ToBuffer(record.iv));
      const ciphertext = this._base64ToBuffer(record.ciphertext);
      const key = await this._deriveEncryptionKey(salt);
      const decryptedBuffer = await cryptoObj.subtle.decrypt(
        { name: 'AES-GCM', iv },
        key,
        ciphertext
      );
      const dec = new TextDecoder();
      return JSON.parse(dec.decode(decryptedBuffer));
    } catch (e) {
      console.warn('[OfflineManager] Decryption failed or tampered cache:', e);
      return null;
    }
  },

  cacheClients(clientList) {
    if (!Array.isArray(clientList)) return;
    const now = new Date();
    const expires = new Date(now.getTime() + 12 * 60 * 60 * 1000); // 12-hour TTL
    const payload = {
      timestamp: now.toISOString(),
      expiresAt: expires.toISOString(),
      deviceId: getDeviceId(),
      clients: clientList
    };
    this._memoryCache = payload;
    this.encryptPayload(payload).then(encryptedRecord => {
      try {
        sessionStorage.setItem(this.cachedClientsKey, JSON.stringify(encryptedRecord));
      } catch (e) {
        console.warn('[OfflineManager] Failed to persist encrypted cache:', e);
      }
    }).catch(err => {
      console.warn('[OfflineManager] Encryption error:', err);
    });
  },

  getCachedClients() {
    if (this._memoryCache && (!this._memoryCache.expiresAt || Date.now() <= new Date(this._memoryCache.expiresAt).getTime())) {
      return this._memoryCache;
    }
    try {
      const raw = sessionStorage.getItem(this.cachedClientsKey);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (parsed.clients && parsed.timestamp) return parsed;
      return null;
    } catch (e) {
      return null;
    }
  },

  async getCachedClientsAsync() {
    if (this._memoryCache && (!this._memoryCache.expiresAt || Date.now() <= new Date(this._memoryCache.expiresAt).getTime())) {
      return this._memoryCache;
    }
    try {
      const raw = sessionStorage.getItem(this.cachedClientsKey);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (parsed.v === 1 && parsed.ciphertext) {
        const decrypted = await this.decryptRecord(parsed);
        if (decrypted) {
          this._memoryCache = decrypted;
          return decrypted;
        }
      } else if (parsed.clients && parsed.timestamp) {
        this._memoryCache = parsed;
        return parsed;
      }
      return null;
    } catch (e) {
      return null;
    }
  },

  lockdownMutations() {
    document.body.classList.add('vs-offline-mode');
    const mutationSelectors = [
      '#btn-new-client',
      '#btn-toggle-add-client',
      '.btn-add-client',
      '.btn-save',
      '#btn-trigger-import',
      '.btn-danger',
      'button[type="submit"]',
      '#btn-upload-doc',
      '.btn-delete',
      '#btn-edit-client',
      '.btn-mutate'
    ];
    mutationSelectors.forEach(sel => {
      document.querySelectorAll(sel).forEach(el => {
        el.setAttribute('data-offline-disabled', 'true');
        el.disabled = true;
        el.style.opacity = '0.4';
        el.style.cursor = 'not-allowed';
      });
    });
  },

  unlockMutations() {
    document.body.classList.remove('vs-offline-mode');
    document.querySelectorAll('[data-offline-disabled="true"]').forEach(el => {
      el.removeAttribute('data-offline-disabled');
      el.disabled = false;
      el.style.opacity = '';
      el.style.cursor = '';
    });
  },

  setHostChecking(isChecking) {
    if (isChecking) {
      this.currentState = this.STATE_CHECKING;
      this.lockdownMutations();
      this.showCheckingBanner();
      const contentEl = document.querySelector('#content');
      if (contentEl && (!contentEl.firstElementChild || contentEl.innerHTML.trim() === '' || !window.__vsDashboardRendered)) {
        renderSkeletonLoader(true);
      }
    } else {
      this.hideBanners();
      this.unlockMutations();
    }
  },

  showCheckingBanner() {
    let banner = document.getElementById('vs-offline-banner');
    if (!banner) {
      banner = document.createElement('div');
      banner.id = 'vs-offline-banner';
      document.body.prepend(banner);
    }
    banner.className = 'vs-network-banner vs-banner-checking connection-banner';
    banner.innerHTML = `
      <div class="vs-banner-content">
        <span class="vs-banner-icon"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 11a8 8 0 10-2.3 5.7M20 4v7h-7"/></svg></span>
        <span class="vs-banner-title">Connecting to Central Host...</span>
        <span class="vs-banner-desc">Edits are paused until Host availability is confirmed.</span>
      </div>
    `;
    banner.style.top = '38px';
    banner.style.zIndex = '99990';
    banner.style.display = 'block';

    const contentEl = document.querySelector('#content');
    if (contentEl && (!contentEl.firstElementChild || contentEl.innerHTML.trim() === '' || !window.__vsDashboardRendered)) {
      renderSkeletonLoader(true);
    }
  },

  showOfflineBanner() {
    let banner = document.getElementById('vs-offline-banner');
    if (!banner) {
      banner = document.createElement('div');
      banner.id = 'vs-offline-banner';
      banner.className = 'vs-network-banner vs-banner-offline connection-banner';
      document.body.prepend(banner);
    }
    banner.className = 'vs-network-banner vs-banner-offline connection-banner';
    banner.style.top = '38px';
    banner.style.zIndex = '99990';
    const cachedData = this.getCachedClients();
    const cachedTime = cachedData ? new Date(cachedData.timestamp).toLocaleTimeString() : 'N/A';
    banner.innerHTML = `
      <div class="vs-banner-content">
        <span class="vs-banner-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg></span>
        <span class="vs-banner-title">Central Server Disconnected — Offline Read-Only Mode</span>
        <span class="vs-banner-desc">Record modifications and uploads are disabled. Displaying cached records (${cachedTime}).</span>
        <span class="vs-banner-stale-tag">Cached Data</span>
      </div>
    `;
    banner.style.display = 'block';
  },

  showReconnectingBanner() {
    let banner = document.getElementById('vs-offline-banner');
    if (banner) {
      banner.className = 'vs-network-banner vs-banner-reconnecting connection-banner';
      banner.style.top = '38px';
      banner.style.zIndex = '99990';
      banner.innerHTML = `
        <div class="vs-banner-content">
          <span class="vs-banner-icon"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 11a8 8 0 10-2.3 5.7M20 4v7h-7"/></svg></span>
          <span class="vs-banner-title">Reconnecting to Central Host...</span>
          <span class="vs-banner-desc">Validating workstation authorization and fetching fresh records.</span>
        </div>
      `;
    }
  },

  hideBanners() {
    const banner = document.getElementById('vs-offline-banner');
    if (banner) banner.style.display = 'none';
  },

  showRevokedOverlay() {
    this.hideBanners();
    let overlay = document.getElementById('vs-revoked-overlay');
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.id = 'vs-revoked-overlay';
      overlay.className = 'vs-modal-backdrop vs-revoked-backdrop';
      document.body.appendChild(overlay);
    }
    overlay.innerHTML = `
      <div class="vs-revoked-card">
        <div class="vs-revoked-icon"><svg width="36" height="36" viewBox="0 0 24 24" fill="none" stroke="#ef4444" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0110 0v4"/></svg></div>
        <h2>Workstation Access Revoked</h2>
        <p>This client device has been revoked by the Host Administrator (ADR-015 Central Authority).</p>
        <p class="vs-revoked-sub">Local cached data has been purged for security. Please request a new pairing PIN from the administrator to re-pair this workstation.</p>
        <div class="vs-revoked-actions">
          <button class="btn btn-primary" onclick="location.reload()">Retry Connection</button>
        </div>
      </div>
    `;
    overlay.style.display = 'flex';
  },

  injectStyles() {
    if (document.getElementById('vs-offline-styles')) return;
    const style = document.createElement('style');
    style.id = 'vs-offline-styles';
    style.textContent = `
      .vs-network-banner {
        position: fixed;
        top: 38px; /* Positioned right below the 38px frameless titlebar so close/min/max buttons are never hidden */
        left: 0;
        right: 0;
        z-index: 99990;
        padding: 8px 16px;
        font-family: inherit;
        font-size: 13px;
        font-weight: 500;
        text-align: center;
        box-shadow: var(--shadow-sm);
        backdrop-filter: blur(8px);
        -webkit-backdrop-filter: blur(8px);
        transition: all 0.25s ease;
      }
      .vs-banner-offline {
        background: #0f172a;
        color: #f8fafc;
        border-bottom: 1px solid #334155;
      }
      .vs-banner-offline .vs-banner-title {
        color: #f87171;
      }
      .vs-banner-reconnecting {
        background: #1e293b;
        color: #f8fafc;
        border-bottom: 1px solid #334155;
      }
      .vs-banner-reconnecting .vs-banner-title {
        color: #fbbf24;
      }
      .vs-banner-checking {
        background: #0f172a;
        color: #f8fafc;
        border-bottom: 1px solid #334155;
      }
      .vs-banner-checking .vs-banner-title {
        color: #60a5fa;
      }
      .vs-banner-content {
        display: flex;
        align-items: center;
        justify-content: center;
        gap: 12px;
        flex-wrap: wrap;
      }
      .vs-banner-title {
        font-weight: 600;
        letter-spacing: -0.01em;
      }
      .vs-banner-desc {
        color: #94a3b8;
        font-size: 12px;
      }
      .vs-banner-stale-tag {
        background: rgba(255, 255, 255, 0.08);
        color: #fbbf24;
        padding: 2px 8px;
        border-radius: 6px;
        font-size: 11px;
        font-weight: 600;
        letter-spacing: 0.02em;
        border: 1px solid rgba(251, 191, 36, 0.3);
      }
      .vs-offline-badge {
        display: inline-block;
        background: #fef2f2;
        color: #b91c1c;
        border: 1px solid #fecaca;
        padding: 2px 8px;
        border-radius: 6px;
        font-size: 11px;
        font-weight: 600;
        margin-left: 8px;
      }
      .vs-revoked-backdrop {
        position: fixed;
        inset: 0;
        background: rgba(15, 23, 42, 0.7);
        z-index: 100000;
        display: flex;
        align-items: center;
        justify-content: center;
        backdrop-filter: blur(12px);
      }
      .vs-revoked-card {
        background: var(--card-bg, #ffffff);
        border: 1px solid var(--card-border, #e5e7eb);
        border-radius: var(--card-radius, 14px);
        padding: 32px;
        max-width: 460px;
        text-align: center;
        color: var(--tx, #0f172a);
        box-shadow: var(--shadow-md);
      }
      .vs-revoked-icon {
        display: flex;
        justify-content: center;
        margin-bottom: 16px;
      }
      .vs-revoked-card h2 {
        color: #b91c1c;
        margin-bottom: 10px;
        font-size: 18px;
        font-weight: 700;
      }
      .vs-revoked-sub {
        font-size: 13px;
        color: var(--tx2, #475569);
        margin-top: 8px;
        margin-bottom: 24px;
        line-height: 1.5;
      }
    `;
    document.head.appendChild(style);
  }
};

window.VSOfflineManager = VSOfflineManager;

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => VSOfflineManager.init());
  } else {
    VSOfflineManager.init();
  }
}

const api = async (path, options = {}) => {
  const method = (options.method || 'GET').toUpperCase();

  // Keep mutations disabled until the Host health check confirms availability.
  const isReadOnlyMethod = ['GET', 'HEAD', 'OPTIONS'].includes(method);
  if (VSOfflineManager.currentState === VSOfflineManager.STATE_CHECKING && !isReadOnlyMethod) {
    return Promise.reject(new Error('Host connection is still being checked. Please retry when the connection status is confirmed.'));
  }

  // ADR-015: Offline Read-Only Mode enforcement
  if (VSOfflineManager.isOffline()) {
    if (method === 'POST' || method === 'PUT' || method === 'DELETE') {
      return Promise.reject(new Error('Offline Read-Only Mode: Central server is unreachable. Record modifications, deletions, and uploads are prohibited.'));
    }
    // For GET /api/clients when offline, serve from cache
    if (path === '/api/clients' || path.startsWith('/api/clients?')) {
      const cached = await VSOfflineManager.getCachedClientsAsync();
      if (cached && cached.clients) {
        console.log('[API Cache] Serving clients list from offline encrypted read-only cache');
        const enriched = cached.clients.map(c => Object.assign({}, c, { _is_cached: true, _cached_at: cached.timestamp }));
        return Promise.resolve(enriched);
      }
    }
  }

  const resolvedUrl = (window.TauriBridge && typeof window.TauriBridge.resolveApiUrl === 'function')
    ? window.TauriBridge.resolveApiUrl(path)
    : path;
  const t0 = (typeof performance !== 'undefined') ? performance.now() : Date.now();
  const controller = (typeof AbortController !== 'undefined') ? new AbortController() : null;
  const timeoutMs = options.timeout || ((path.startsWith('/api/ai') || path.startsWith('/api/automation/')) ? 120000 : (path.startsWith('/api/pdf-studio') ? 60000 : 30000));
  let timeoutId = null;
  if (controller) {
    timeoutId = setTimeout(() => {
      controller.abort();
      console.warn(`[API] TIMEOUT: ${path} exceeded ${timeoutMs}ms`);
    }, timeoutMs);
  }

  return fetch(resolvedUrl, {
    credentials: 'include',
    signal: options.signal || (controller ? controller.signal : undefined),
    ...options,
    headers: {
      'Content-Type': 'application/json',
      'X-VS-Device-Id': getDeviceId(),
      'X-VS-App-Mode': (window.__vsIsClientMode === true) ? 'client' : 'host',
      ...(getSessionToken() ? { 'X-VS-Session-Token': getSessionToken(), 'Authorization': `Bearer ${getSessionToken()}` } : {}),
      ...(options.headers || {})
    }
  }).then(async r => {
    if (timeoutId) clearTimeout(timeoutId);
    const elapsed = ((typeof performance !== 'undefined' ? performance.now() : Date.now()) - t0).toFixed(1);
    if (elapsed > 1000) console.warn(`[API] SLOW RESPONSE: ${path} took ${elapsed}ms`);
    const x = await r.json();
    if (!r.ok) throw Error(x.error || 'Request failed');

    // Auto-cache clients on successful fetch
    if (path === '/api/clients' && Array.isArray(x)) {
      VSOfflineManager.cacheClients(x);
    }

    return x;
  }).catch(err => {
    if (timeoutId) clearTimeout(timeoutId);
    if (err.name === 'AbortError') {
      console.error(`[API] ABORTED: ${path}`);
      throw Error('Request timed out. Server is taking too long to respond.');
    }
    throw err;
  });
};
window.api = api;

async function fileToBase64(file) {
  if (!file) return '';
  if (file._b64) return file._b64;
  if (file.base64) return file.base64;
  if (file.file_base64) return file.file_base64;
  if (typeof FileReader !== 'undefined' && file instanceof Blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const res = reader.result;
        if (typeof res === 'string') {
          const comma = res.indexOf(',');
          resolve(comma !== -1 ? res.slice(comma + 1) : res);
        } else {
          resolve('');
        }
      };
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(file);
    });
  }
  if (typeof file.arrayBuffer === 'function') {
    const bytes = new Uint8Array(await file.arrayBuffer());
    let binary = '';
    for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    return btoa(binary);
  }
  return file.base64 || file._b64 || '';
}

function formatBytes(bytes, decimals = 1) {
  if (!bytes || isNaN(bytes) || bytes <= 0) return '0 B';
  const k = 1024;
  const dm = decimals < 0 ? 0 : decimals;
  const sizes = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  const idx = Math.min(i, sizes.length - 1);
  return parseFloat((bytes / Math.pow(k, idx)).toFixed(dm)) + ' ' + sizes[idx];
}

let current = 'dashboard', settingsSubTab = 'drive', settings = {}, clients = [], rules = { services: [], periods: [] }, currentUser = null, firmTypes = [];
const content = document.querySelector('#content');
const authRoot = document.querySelector('#auth-modal-root');
const message = (text, error = false) => `<div class="notice ${error ? 'error' : ''}">${text}</div>`;

const PAGE_META = {
  dashboard: ["Dashboard", "Overview of your practice"],
  clients: ["Clients", "Manage clients and import from Practive"],
  folders: ["Folder Structure", "Templates that build client folders"],
  save: ["Save Files", "Upload documents to client folders"],
  'pdf-studio': ["Studio", "Merge, split, protect and edit PDFs"],
  studio: ["Studio", "Merge, split, protect and edit PDFs"],
  'vs-ai': ["VS AI", "Statutory legal and tax copilot for Chartered Accountants"],
  ai: ["VS AI", "Statutory legal and tax copilot for Chartered Accountants"],
  settings: ["Settings", "Drive sharing, backup & restore, and system setup"],
  drive: ["Drive Sharing", "Client portals on Google Drive"],
  backup: ["Backup & Restore", "Protect your database, clients and settings"],
  automation: ["Automation", "Bank statement to Tally import & accounting copilot"],
  activity: ["Activity", "Recent filings you can revert"],
  setup: ["Setup", "Storage and integration"],
  users: ["Users & Devices", "Staff accounts and approved PCs"]
};

function updateHeaderMeta(page) {
  const p = PAGE_META[page] || PAGE_META['dashboard'];
  const titleEl = document.getElementById('page-title');
  const subEl = document.getElementById('page-sub');
  if (titleEl) titleEl.textContent = p[0];
  if (subEl) subEl.textContent = p[1];
}

function updateUnifiedStatus(serverOk, driveOk, serverMsg, driveMsg) {
  const pill = document.getElementById('unified-status-pill');
  const dot = document.getElementById('unified-status-dot');
  const txt = document.getElementById('unified-status-text');
  const srvEl = document.getElementById('health');
  const drvEl = document.getElementById('drive-status');

  const sText = serverMsg || (serverOk ? 'Server online' : 'Server offline');
  const dText = driveMsg || (driveOk ? 'Drive connected' : 'Drive offline');

  if (srvEl) srvEl.textContent = sText;
  if (drvEl) drvEl.textContent = dText;

  if (pill) {
    pill.setAttribute('data-t', `${sText} · ${dText}`);
  }
  if (dot) {
    dot.className = 'dot' + (serverOk && driveOk ? '' : ' w');
  }
  if (txt) {
    if (!serverOk) txt.textContent = 'Server offline';
    else if (!driveOk) txt.textContent = 'Drive offline';
    else txt.textContent = 'All systems normal';
  }
}
window.updateUnifiedStatus = updateUnifiedStatus;

function nav() {
  if (current === 'vs-ai' || current === 'ai') {
    document.body.classList.add('page-vs-ai-active');
  } else {
    document.body.classList.remove('page-vs-ai-active');
  }
  document.querySelectorAll('nav button').forEach(b => {
    const isCur = b.dataset.page === current;
    b.classList.toggle('active', isCur);
    if (isCur) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  });
  updateHeaderMeta(current);
  if (content) {
    content.classList.remove('tab-enter');
    void content.offsetWidth;
    content.classList.add('tab-enter');
  }
  render();
}


function navigateTo(page) {
  if (!page) return;
  if (page === 'drive' || page === 'backup' || page === 'setup') {
    settingsSubTab = page;
    current = 'settings';
    window.location.hash = 'settings';
    nav();
    return;
  }
  current = page;
  window.location.hash = page;
  nav();
}
window.navigateTo = navigateTo;

function dismissSplash() {
  const splash = document.getElementById('app-startup-splash');
  if (splash) {
    splash.style.opacity = '0';
    splash.style.pointerEvents = 'none';
    setTimeout(() => { splash.style.display = 'none'; }, 250);
  }
  const overlay = document.getElementById('vs-daily-startup-splash');
  if (overlay) {
    overlay.style.display = 'none';
    overlay.style.opacity = '0';
    overlay.style.visibility = 'hidden';
    overlay.classList.remove('fade-out');
  }
  document.documentElement.classList.remove('vs-booting', 'vs-boot-skip');
  if (typeof dismissStartupAnimationImmediately === 'function') {
    dismissStartupAnimationImmediately();
  }
}

function setupOtpBoxes(containerSelector, onComplete) {
  const container = document.querySelector(containerSelector);
  const hiddenInput = document.getElementById('otp-hidden-field');
  const stage = document.getElementById('otp-flip-stage');
  if (!container || !hiddenInput) return { getValue: () => '', clear: () => {}, setError: () => {}, triggerFlip: () => {} };

  const slabs = Array.from(container.querySelectorAll('.vs-otp-box-3d'));

  const updateDisplay = () => {
    const raw = hiddenInput.value.replace(/[^0-9]/g, '').slice(0, 6);
    hiddenInput.value = raw;
    slabs.forEach((slab, idx) => {
      const valEl = slab.querySelector('.otp-val');
      const caret = slab.querySelector('.vs-otp-caret');
      const digit = raw[idx] || '';
      if (valEl) valEl.textContent = digit;
      slab.classList.toggle('filled', !!digit);
      slab.classList.toggle('active', idx === raw.length);
      if (caret) caret.style.display = (idx === raw.length) ? 'inline-block' : 'none';
    });

    if (raw.length === 6 && typeof onComplete === 'function') {
      onComplete(raw);
    }
  };

  hiddenInput.addEventListener('input', updateDisplay);
  hiddenInput.addEventListener('focus', () => {
    const len = hiddenInput.value.length;
    slabs.forEach((slab, idx) => slab.classList.toggle('active', idx === Math.min(len, 5)));
  });
  hiddenInput.addEventListener('blur', () => {
    slabs.forEach(slab => slab.classList.remove('active'));
  });

  container.addEventListener('click', () => hiddenInput.focus());

  return {
    getValue: () => hiddenInput.value.trim(),
    clear: () => {
      hiddenInput.value = '';
      slabs.forEach(s => {
        s.style.setProperty('--ry', '0deg');
        s.classList.remove('filled', 'active', 'good');
        const v = s.querySelector('.otp-val');
        if (v) v.textContent = '';
      });
      updateDisplay();
    },
    setError: (err) => {
      if (stage) stage.classList.toggle('error', !!err);
      if (err) setTimeout(() => stage && stage.classList.remove('error'), 500);
    },
    triggerFlip: () => {
      slabs.forEach((b, i) => {
        setTimeout(() => {
          b.style.setProperty('--ry', '360deg');
        }, 80 + i * 100);
      });
      setTimeout(() => {
        slabs.forEach((b, i) => {
          setTimeout(() => b.classList.add('good'), i * 50);
        });
      }, 1000);
    },
    focusFirst: () => hiddenInput.focus()
  };
}

async function showAuthModal(type = 'otp') {
  dismissSplash();
  document.documentElement.classList.remove('vs-booting', 'vs-boot-skip');

  let isClient = false;
  try {
    if (window.TauriBridge && typeof window.TauriBridge.isClientMode === 'function') {
      isClient = await window.TauriBridge.isClientMode();
    }
  } catch (_) {}

  if (!isClient) {
    if (type !== 'host-login' && type !== 'host-setup') {
      type = 'host-login';
    }
  } else {
    if (type === 'host-login' || type === 'host-setup') {
      type = 'otp';
    }
  }

  const currentHost = (window.TauriBridge && typeof window.TauriBridge.getHostUrl === 'function')
    ? window.TauriBridge.getHostUrl() || 'http://127.0.0.1:8768'
    : 'http://127.0.0.1:8768';

  let title = 'Verify Workstation PIN';
  let desc = 'Enter the 6-digit PIN generated by the Host PC to pair this workstation.';
  let tabsHtml = '';

  if (!isClient) {
    title = type === 'host-setup' ? 'Master Administrator Setup' : 'Host Administrator Sign In';
    desc = 'Authoritative Central Server & Master Database Vault';
    tabsHtml = `
      <button id="tab-host-login" class="${type === 'host-login' ? 'active' : ''}">Host Sign In</button>
      <button id="tab-host-setup" class="${type === 'host-setup' ? 'active' : ''}">Master Setup / Reset</button>
    `;
  } else {
    if (type === 'register') {
      title = 'Request Workstation Access';
      desc = 'Submit an access request to the Host PC to obtain your 6-digit pairing PIN.';
    } else if (type === 'login') {
      title = 'Sign In to VS Database';
      desc = 'Enter your approved staff credentials to access VS Database.';
    }
    tabsHtml = `
      <button id="tab-otp" class="${type === 'otp' ? 'active' : ''}">Pair (PIN)</button>
      <button id="tab-register" class="${type === 'register' ? 'active' : ''}">Request Access</button>
      <button id="tab-login" class="${type === 'login' ? 'active' : ''}">Sign In</button>
    `;
  }

  authRoot.innerHTML = `
    <div class="auth-overlay">
      <div class="auth-box">
        <div style="text-align:center;margin-bottom:18px;">
          <img src="logo.png" alt="VS Database" style="height:48px;object-fit:contain;">
          <h2 style="margin:10px 0 4px;font-size:20px;">${title}</h2>
          <p class="muted" style="font-size:12px;margin:0;">${desc}</p>
        </div>
        <div class="auth-tabs">
          ${tabsHtml}
        </div>
        <div id="auth-form-body"></div>
      </div>
    </div>
  `;

  if (!isClient) {
    document.querySelector('#tab-host-login')?.addEventListener('click', () => showAuthModal('host-login'));
    document.querySelector('#tab-host-setup')?.addEventListener('click', () => showAuthModal('host-setup'));
    if (type === 'host-setup') {
      renderHostSetupForm();
    } else {
      renderHostLoginForm();
    }
  } else {
    document.querySelector('#tab-otp')?.addEventListener('click', () => showAuthModal('otp'));
    document.querySelector('#tab-register')?.addEventListener('click', () => showAuthModal('register'));
    document.querySelector('#tab-login')?.addEventListener('click', () => showAuthModal('login'));
    if (type === 'otp') {
      renderOtpPairingForm();
    } else if (type === 'register') {
      renderRegisterForm();
    } else {
      renderLoginForm();
    }
  }
}

function renderHostLoginForm() {
  const form = document.querySelector('#auth-form-body');
  if (!form) return;
  form.innerHTML = `
    <div style="background:rgba(238,242,255,0.7);border:1px solid #c7d2fe;border-radius:10px;padding:12px;margin-bottom:14px;font-size:12.5px;color:#3730a3;">
      <svg class="i" style="width:15px;height:15px;display:inline-block;vertical-align:middle;margin-right:4px;stroke:#2563eb;" aria-hidden="true"><use href="#shield"/></svg><strong>Host Server Console:</strong> Sign in with Master Administrator credentials to manage clients, folders, staff workstations, and database backups.
    </div>
    <div>
      <label>Host Admin User ID</label>
      <input id="host-login-user" value="Rudra_Dev" placeholder="e.g. Rudra_Dev" autofocus>
    </div>
    <div style="margin-top:12px;">
      <label>Master Password</label>
      <input id="host-login-pass" type="password" placeholder="••••••••">
    </div>
    <div class="actions" style="margin-top:20px;">
      <button class="primary" id="btn-do-host-login" style="width:100%;font-weight:700;">Sign In as Host Administrator</button>
    </div>
    <div style="text-align:center;margin-top:14px;font-size:12px;color:var(--text-muted);">
      First time or forgot password? <a href="#" id="link-to-host-setup" style="color:var(--blue);font-weight:700;text-decoration:none;">Set / Reset Master Admin &rarr;</a>
    </div>
    <div id="auth-result"></div>
  `;

  document.querySelector('#link-to-host-setup')?.addEventListener('click', (e) => {
    e.preventDefault();
    showAuthModal('host-setup');
  });

  const doHostLogin = async () => {
    const user_id = document.querySelector('#host-login-user')?.value.trim();
    const password = document.querySelector('#host-login-pass')?.value;
    const result = document.querySelector('#auth-result');
    if (!user_id || !password) {
      if (result) result.innerHTML = message('Please enter Master User ID and Password.', true);
      return;
    }
    try {
      if (result) result.innerHTML = message('Authenticating Host Administrator...');
      const res = await api('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ user_id, password, device_id: getDeviceId() })
      });
      if (res && (res.session_token || res.token)) {
        setSessionToken(res.session_token || res.token);
      }
      authRoot.innerHTML = '';
      await load();
    } catch (e) {
      if (result) result.innerHTML = message(e.message, true);
    }
  };

  document.querySelector('#btn-do-host-login')?.addEventListener('click', doHostLogin);
  document.querySelector('#host-login-pass')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') doHostLogin();
  });
  document.querySelector('#host-login-user')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') document.querySelector('#host-login-pass')?.focus();
  });
}

function renderHostSetupForm() {
  const form = document.querySelector('#auth-form-body');
  if (!form) return;
  form.innerHTML = `
    <div style="background:rgba(238,242,255,0.7);border:1px solid #c7d2fe;border-radius:10px;padding:12px;margin-bottom:14px;font-size:12.5px;color:#3730a3;">
      <svg class="i" style="width:15px;height:15px;display:inline-block;vertical-align:middle;margin-right:4px;stroke:#2563eb;" aria-hidden="true"><use href="#setup"/></svg><strong>Master Administrator Setup:</strong> Configure or reset the primary master credentials for this Host server.
    </div>
    <div>
      <label>Host Administrator Name</label>
      <input id="host-setup-fullname" value="Rudraksh Sikhwal" placeholder="e.g. Rudraksh Sikhwal">
    </div>
    <div style="margin-top:10px;">
      <label>Host Admin User ID</label>
      <input id="host-setup-user" value="Rudra_Dev" placeholder="e.g. Rudra_Dev">
    </div>
    <div style="margin-top:10px;">
      <label>New Master Password (min 6 characters)</label>
      <input id="host-setup-pass" type="password" placeholder="••••••••">
    </div>
    <div style="margin-top:10px;">
      <label>Confirm Master Password</label>
      <input id="host-setup-pass-confirm" type="password" placeholder="••••••••">
    </div>
    <div class="actions" style="margin-top:18px;">
      <button class="primary" id="btn-submit-host-setup" style="width:100%;font-weight:700;">Save & Activate Host Administrator</button>
    </div>
    <div style="text-align:center;margin-top:14px;font-size:12px;color:var(--text-muted);">
      Already configured? <a href="#" id="link-to-host-login" style="color:var(--blue);font-weight:700;text-decoration:none;">Sign In here &rarr;</a>
    </div>
    <div id="auth-result"></div>
  `;

  document.querySelector('#link-to-host-login')?.addEventListener('click', (e) => {
    e.preventDefault();
    showAuthModal('host-login');
  });

  document.querySelector('#btn-submit-host-setup')?.addEventListener('click', async () => {
    const full_name = document.querySelector('#host-setup-fullname')?.value.trim() || 'Rudraksh Sikhwal';
    const user_id = document.querySelector('#host-setup-user')?.value.trim() || 'Rudra_Dev';
    const password = document.querySelector('#host-setup-pass')?.value;
    const confirm = document.querySelector('#host-setup-pass-confirm')?.value;
    const result = document.querySelector('#auth-result');

    if (!user_id || !password) {
      if (result) result.innerHTML = message('Please enter User ID and Password.', true);
      return;
    }
    if (password.length < 6) {
      if (result) result.innerHTML = message('Password must be at least 6 characters.', true);
      return;
    }
    if (confirm && password !== confirm) {
      if (result) result.innerHTML = message('Passwords do not match.', true);
      return;
    }

    try {
      if (result) result.innerHTML = message('Saving Host Master Administrator credentials...');
      const res = await api('/api/auth/setup-host', {
        method: 'POST',
        body: JSON.stringify({ user_id, password, full_name, device_id: getDeviceId(), device_name: 'Host PC' })
      });
      if (res && (res.session_token || res.token)) {
        setSessionToken(res.session_token || res.token);
      }
      if (result) result.innerHTML = message('Host Administrator activated successfully! Loading dashboard...', false);
      setTimeout(async () => {
        authRoot.innerHTML = '';
        await load();
      }, 500);
    } catch (e) {
      const errMsg = e.message || '';
      if (errMsg.toLowerCase().includes('failed to fetch') || errMsg.toLowerCase().includes('network') || errMsg.toLowerCase().includes('abort')) {
        if (result) result.innerHTML = message('Connecting to Central Server (port 8768)... Server is initializing, please wait 3 seconds and retry.', true);
        if (typeof waitForBackend === 'function') {
          await waitForBackend(6000, 400);
        }
      } else {
        if (result) result.innerHTML = message(errMsg, true);
      }
    }
  });
}

function wireHostConnectivityChecker(inputId, statusId, testBtnId) {
  const checkStatus = async () => {
    const hostStatusEl = document.querySelector(statusId);
    const hostInput = document.querySelector(inputId);
    if (!hostStatusEl || !hostInput) return;
    let url = hostInput.value.trim();
    if (!url) {
      hostStatusEl.innerHTML = '<span style="color:var(--er);">Host IP required</span>';
      return;
    }
    if (!url.startsWith('http://') && !url.startsWith('https://')) url = 'http://' + url;
    while (url.endsWith('/')) url = url.slice(0, -1);
    hostStatusEl.innerHTML = '<span style="color:var(--muted);font-size:11px;">Connecting...</span>';
    try {
      const controller = (typeof AbortController !== 'undefined') ? new AbortController() : null;
      const tid = controller ? setTimeout(() => controller.abort(), 2500) : null;
      const r = await fetch(`${url}/api/health`, { method: 'GET', signal: controller?.signal });
      if (tid) clearTimeout(tid);
      if (r.ok) {
        hostStatusEl.innerHTML = '<span style="color:#10b981;font-weight:600;font-size:11px;display:inline-flex;align-items:center;gap:5px;"><span style="width:6px;height:6px;border-radius:50%;background:#10b981;display:inline-block;"></span>Host Online</span>';
        if (window.TauriBridge && typeof window.TauriBridge.setHostUrl === 'function') {
          window.TauriBridge.setHostUrl(url);
        }
      } else {
        hostStatusEl.innerHTML = `<span style="color:var(--wn);font-weight:600;font-size:11px;display:inline-flex;align-items:center;gap:5px;"><span style="width:6px;height:6px;border-radius:50%;background:#f59e0b;display:inline-block;"></span>HTTP ${r.status}</span>`;
      }
    } catch (_) {
      hostStatusEl.innerHTML = '<span style="color:var(--er);font-weight:600;font-size:11px;display:inline-flex;align-items:center;gap:5px;"><span style="width:6px;height:6px;border-radius:50%;background:#ef4444;display:inline-block;"></span>Host Unreachable (Port 8768)</span>';
    }
  };

  document.querySelector(testBtnId)?.addEventListener('click', (e) => {
    e.preventDefault();
    checkStatus();
  });
  document.querySelector(inputId)?.addEventListener('blur', checkStatus);
  setTimeout(checkStatus, 150);
}

function renderOtpPairingForm() {
  const form = document.querySelector('#auth-form-body');
  if (!form) return;
  const currentHost = (window.TauriBridge && typeof window.TauriBridge.getHostUrl === 'function')
    ? window.TauriBridge.getHostUrl() || 'http://127.0.0.1:8768'
    : 'http://127.0.0.1:8768';

  form.innerHTML = `
    <div class="vs-host-cfg-box">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
        <label style="margin:0;"><span>Host Server Address</span> <span class="muted" style="font-weight:normal;">Port 8768</span></label>
        <span id="otp-host-live-status" style="font-size:11px;font-weight:600;color:var(--muted);">Checking status...</span>
      </div>
      <div style="display:flex;gap:8px;">
        <input id="otp-host-url" value="${escapeHtml(currentHost)}" placeholder="e.g. 192.168.1.50:8768" style="flex:1;">
        <button type="button" class="btn secondary btn-sm" id="btn-test-otp-host" style="padding:0 12px;font-size:12px;white-space:nowrap;">Test</button>
      </div>
    </div>
    <div>
      <label>Workstation Name</label>
      <input id="otp-device-name" value="${escapeHtml(getDeviceName() || 'Office Workstation')}">
    </div>
    <div class="vs-otp-wrap">
      <div class="vs-otp-header">
        <div class="vs-otp-title">Let's verify your pairing PIN</div>
        <p class="vs-otp-subtitle">Enter the 6-digit PIN approved by the Host PC.<br>It'll auto-verify with 3D glass flip once entered.</p>
      </div>
      <div class="vs-otp-flip-stage" id="otp-flip-stage">
        <div class="vs-otp-flip-ring" id="otp-box-row">
          <div class="vs-otp-box-3d" data-index="0" style="--x: -130px; --y: 0px; --ry: 0deg;"><div class="otp-in"><span class="otp-val"></span><i class="vs-otp-caret"></i></div></div>
          <div class="vs-otp-box-3d" data-index="1" style="--x: -78px; --y: 0px; --ry: 0deg;"><div class="otp-in"><span class="otp-val"></span><i class="vs-otp-caret" style="display:none;"></i></div></div>
          <div class="vs-otp-box-3d" data-index="2" style="--x: -26px; --y: 0px; --ry: 0deg;"><div class="otp-in"><span class="otp-val"></span><i class="vs-otp-caret" style="display:none;"></i></div></div>
          <div class="vs-otp-box-3d" data-index="3" style="--x: 26px; --y: 0px; --ry: 0deg;"><div class="otp-in"><span class="otp-val"></span><i class="vs-otp-caret" style="display:none;"></i></div></div>
          <div class="vs-otp-box-3d" data-index="4" style="--x: 78px; --y: 0px; --ry: 0deg;"><div class="otp-in"><span class="otp-val"></span><i class="vs-otp-caret" style="display:none;"></i></div></div>
          <div class="vs-otp-box-3d" data-index="5" style="--x: 130px; --y: 0px; --ry: 0deg;"><div class="otp-in"><span class="otp-val"></span><i class="vs-otp-caret" style="display:none;"></i></div></div>
        </div>
        <input id="otp-hidden-field" inputmode="numeric" autocomplete="one-time-code" maxlength="6" autofocus style="position:absolute;inset:0;opacity:0;cursor:pointer;width:100%;height:100%;z-index:5;">
      </div>
      <div class="vs-otp-footer">
        Need PIN? Ask Host Admin in <b>Users & Devices</b> to approve request.
      </div>
    </div>
    <div class="actions" style="margin-top:16px;">
      <button class="primary" id="btn-submit-otp" style="width:100%;">Verify & Pair Workstation</button>
    </div>
    <div id="auth-result" style="margin-top:14px;"></div>
  `;

  wireHostConnectivityChecker('#otp-host-url', '#otp-host-live-status', '#btn-test-otp-host');

  const doVerify = async (pin) => {
    const result = document.querySelector('#auth-result');
    const hostInput = document.querySelector('#otp-host-url');
    const deviceNameInput = document.querySelector('#otp-device-name');
    if (hostInput && hostInput.value.trim() && window.TauriBridge && typeof window.TauriBridge.setHostUrl === 'function') {
      window.TauriBridge.setHostUrl(hostInput.value.trim());
    }
    const device_name = (deviceNameInput?.value.trim()) || 'Office Workstation';
    setDeviceName(device_name);

    if (!pin || pin.length < 6) {
      if (result) result.innerHTML = message('Please enter all 6 digits of the pairing PIN.', true);
      otpHandler.setError(true);
      return;
    }

    if (result) result.innerHTML = message('Verifying PIN with Host...');
    try {
      const res = await api('/api/host/pairing/claim-pin', {
        method: 'POST',
        body: JSON.stringify({ pin, device_id: getDeviceId(), device_name })
      });

      if (res && (res.ok || res.token)) {
        otpHandler.triggerFlip();
        if (result) result.innerHTML = message('✓ 6-Digit PIN Verified! Slabs Flipped & Paired Successfully!');
        const token = res.session_token || res.token;
        if (token) setSessionToken(token);
        localStorage.setItem('vs-client-registered', 'true');
        setTimeout(async () => {
          authRoot.innerHTML = '';
          await load();
        }, 1600);
      } else {
        throw new Error(res.error || 'Pairing failed. Please verify PIN.');
      }
    } catch (err) {
      otpHandler.setError(true);
      if (result) result.innerHTML = message(err.message || 'Invalid or expired pairing PIN.', true);
      setTimeout(() => {
        otpHandler.clear();
        otpHandler.focusFirst();
      }, 900);
    }
  };

  const otpHandler = setupOtpBoxes('#otp-box-row', (fullPin) => {
    doVerify(fullPin);
  });

  document.querySelector('#btn-submit-otp').onclick = () => {
    doVerify(otpHandler.getValue());
  };
}

function renderLoginForm() {
  const form = document.querySelector('#auth-form-body');
  if (!form) return;
  const currentHost = (window.TauriBridge && typeof window.TauriBridge.getHostUrl === 'function')
    ? window.TauriBridge.getHostUrl() || 'http://127.0.0.1:8768'
    : 'http://127.0.0.1:8768';

  form.innerHTML = `
    <div class="vs-host-cfg-box">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
        <label style="margin:0;"><span>Host Server Address</span> <span class="muted" style="font-weight:normal;">Port 8768</span></label>
        <span id="login-host-live-status" style="font-size:11px;font-weight:600;color:var(--muted);">Checking status...</span>
      </div>
      <div style="display:flex;gap:8px;">
        <input id="login-host-url" value="${escapeHtml(currentHost)}" placeholder="e.g. 192.168.1.50:8768" style="flex:1;">
        <button type="button" class="btn secondary btn-sm" id="btn-test-login-host" style="padding:0 12px;font-size:12px;white-space:nowrap;">Test</button>
      </div>
    </div>
    <div style="margin-top:12px;"><label>User ID</label><input id="login-user" placeholder="Enter your User ID" autofocus></div>
    <div style="margin-top:12px;"><label>Password</label><input id="login-pass" type="password" placeholder="••••••••"></div>
    <div class="actions" style="margin-top:20px;"><button class="primary" id="btn-do-login" style="width:100%;">Sign In</button></div>
    <div style="text-align:center;margin-top:16px;font-size:12px;color:var(--text-muted);display:flex;justify-content:center;gap:14px;">
      <a href="#" id="link-to-pair" style="color:var(--blue);font-weight:700;text-decoration:none;">Pair with PIN &rarr;</a>
      <span style="color:var(--line);">|</span>
      <a href="#" id="link-to-register" style="color:var(--blue);font-weight:700;text-decoration:none;">Sign Up / Request &rarr;</a>
    </div>
    <div id="auth-result"></div>
  `;

  wireHostConnectivityChecker('#login-host-url', '#login-host-live-status', '#btn-test-login-host');

  document.querySelector('#link-to-pair')?.addEventListener('click', (e) => {
    e.preventDefault();
    showAuthModal('otp');
  });

  document.querySelector('#link-to-register')?.addEventListener('click', (e) => {
    e.preventDefault();
    showAuthModal('register');
  });

  const doLogin = async () => {
    const hostInput = document.querySelector('#login-host-url');
    if (hostInput && hostInput.value.trim() && window.TauriBridge && typeof window.TauriBridge.setHostUrl === 'function') {
      window.TauriBridge.setHostUrl(hostInput.value.trim());
    }
    const user_id = document.querySelector('#login-user')?.value.trim();
    const password = document.querySelector('#login-pass')?.value;
    const result = document.querySelector('#auth-result');
    if (!user_id || !password) {
      if (result) result.innerHTML = message('Please enter User ID and Password.', true);
      return;
    }
    try {
      if (result) result.innerHTML = message('Signing in...');
      const res = await api('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ user_id, password, device_id: getDeviceId() })
      });
      if (res && (res.session_token || res.token)) {
        setSessionToken(res.session_token || res.token);
      }
      authRoot.innerHTML = '';
      await load();
    } catch (e) {
      if (result) result.innerHTML = message(e.message, true);
    }
  };

  document.querySelector('#btn-do-login')?.addEventListener('click', doLogin);
  document.querySelector('#login-pass')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') doLogin();
  });
  document.querySelector('#login-user')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') document.querySelector('#login-pass')?.focus();
  });
}

function renderRegisterForm() {
  const form = document.querySelector('#auth-form-body');
  if (!form) return;
  const currentHost = (window.TauriBridge && typeof window.TauriBridge.getHostUrl === 'function')
    ? window.TauriBridge.getHostUrl() || 'http://127.0.0.1:8768'
    : 'http://127.0.0.1:8768';

  form.innerHTML = `
    <div class="vs-host-cfg-box">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
        <label style="margin:0;"><span>Host Server Address</span> <span class="muted" style="font-weight:normal;">Port 8768</span></label>
        <span id="reg-host-live-status" style="font-size:11px;font-weight:600;color:var(--muted);">Checking status...</span>
      </div>
      <div style="display:flex;gap:8px;">
        <input id="reg-host-url" value="${escapeHtml(currentHost)}" placeholder="e.g. 192.168.1.50:8768" style="flex:1;">
        <button type="button" class="btn secondary btn-sm" id="btn-test-reg-host" style="padding:0 12px;font-size:12px;white-space:nowrap;">Test</button>
      </div>
    </div>
    <div><label>Staff Full Name *</label><input id="reg-fullname" placeholder="e.g. Rahul Sharma" autofocus></div>
    <div style="margin-top:10px;"><label>User ID / Username *</label><input id="reg-user" placeholder="e.g. rahul_office"></div>
    <div style="margin-top:10px;"><label>Password * (min 6 characters)</label><input id="reg-pass" type="password" placeholder="••••••••"></div>
    <div style="margin-top:10px;"><label>Confirm Password *</label><input id="reg-pass-confirm" type="password" placeholder="••••••••"></div>
    <div style="margin-top:10px;"><label>Device / Workstation Name</label><input id="reg-device" value="${escapeHtml(getDeviceName() || 'Office Workstation')}"></div>
    <div class="actions" style="margin-top:18px;"><button class="primary" id="btn-submit-reg" style="width:100%;">Submit Workstation Access Request</button></div>
    <div style="text-align:center;margin-top:14px;font-size:12px;color:var(--text-muted);">
      Already paired? <a href="#" id="link-to-login" style="color:var(--blue);font-weight:700;text-decoration:none;">Sign In here &rarr;</a>
    </div>
    <div id="auth-result"></div>
  `;

  wireHostConnectivityChecker('#reg-host-url', '#reg-host-live-status', '#btn-test-reg-host');

  document.querySelector('#link-to-login')?.addEventListener('click', (e) => {
    e.preventDefault();
    showAuthModal('login');
  });

  document.querySelector('#btn-submit-reg').onclick = async () => {
    const hostInput = document.querySelector('#reg-host-url');
    if (hostInput && hostInput.value.trim() && window.TauriBridge && typeof window.TauriBridge.setHostUrl === 'function') {
      window.TauriBridge.setHostUrl(hostInput.value.trim());
    }
    const full_name = document.querySelector('#reg-fullname').value.trim();
    const user_id = document.querySelector('#reg-user').value.trim();
    const password = document.querySelector('#reg-pass').value;
    const confirm = document.querySelector('#reg-pass-confirm').value;
    const device_name = document.querySelector('#reg-device').value.trim() || 'Office Workstation';
    const result = document.querySelector('#auth-result');

    if (!user_id || !password) {
      result.innerHTML = message('Please enter User ID and Password.', true);
      return;
    }
    if (password.length < 6) {
      result.innerHTML = message('Password must be at least 6 characters.', true);
      return;
    }
    if (confirm && password !== confirm) {
      result.innerHTML = message('Passwords do not match.', true);
      return;
    }

    try {
      setDeviceName(device_name);
      result.innerHTML = message('Submitting access request to Host...');
      const res = await api('/api/auth/register', {
        method: 'POST',
        body: JSON.stringify({ user_id, password, full_name, device_name, device_id: getDeviceId() })
      });

      if (res.status === 'approved' || ((res.session_token || res.token) && res.ok)) {
        result.innerHTML = message('Registration successful! Signing in...');
        setSessionToken(res.session_token || res.token);
        localStorage.setItem('vs-client-registered', 'true');
        authRoot.innerHTML = '';
        await load();
      } else {
        renderWaitingApproval(user_id, password, full_name);
      }
    } catch (e) {
      result.innerHTML = message(e.message, true);
    }
  };
}

function renderWaitingApproval(user_id, password, full_name = '') {
  const form = document.querySelector('#auth-form-body');
  if (!form) return;
  form.innerHTML = `
    <div style="text-align:center;padding:16px 8px;">
      <div style="font-size:42px;margin-bottom:12px;animation:glassBlink 2s ease-in-out infinite;">⏳</div>
      <h3 style="margin:0 0 8px;font-size:18px;">Workstation Request Sent</h3>
      <p class="muted" style="font-size:13px;line-height:1.5;">
        User: <b>${escapeHtml(full_name || user_id)}</b> (<code>${escapeHtml(user_id)}</code>)<br>
        Device: <b>${escapeHtml(getDeviceName())}</b> (<code>${escapeHtml(getDeviceId().substring(0, 12))}...</code>)<br><br>
        Waiting for Host Administrator to approve this request on the Host PC...
      </p>
      <div style="background:rgba(241,245,249,0.8);border-radius:10px;padding:12px;margin:16px 0;font-size:12px;color:#475569;">
        Once approved by Host, this screen will automatically prompt for the 6-digit Activation PIN.
      </div>
      <div class="actions" style="justify-content:center;margin-top:16px;">
        <button class="btn secondary" id="btn-check-req">Check Status Now</button>
        <button class="btn" id="btn-cancel-req">Back to Sign In</button>
      </div>
      <div id="auth-result" style="margin-top:14px;"></div>
    </div>
  `;
  document.querySelector('#btn-cancel-req').onclick = () => showAuthModal('login');

  let pollActive = true;
  const checkStatus = async () => {
    if (!pollActive) return;
    try {
      const res = await api(`/api/auth/request-status?device_id=${encodeURIComponent(getDeviceId())}&user_id=${encodeURIComponent(user_id)}`);
      const resEl = document.querySelector('#auth-result');
      if (res.status === 'approved_pending_pin') {
        pollActive = false;
        renderGlassFlipOtp(user_id, res.full_name || full_name);
      } else if (res.status === 'approved') {
        pollActive = false;
        if (resEl) resEl.innerHTML = message('Device approved! Signing in...');
        try {
          const loginRes = await api('/api/auth/login', {
            method: 'POST',
            body: JSON.stringify({ user_id, password, device_id: getDeviceId() })
          });
          if (loginRes && (loginRes.session_token || loginRes.token)) {
            setSessionToken(loginRes.session_token || loginRes.token);
          }
          authRoot.innerHTML = '';
          await load();
        } catch (_) {
          renderGlassFlipOtp(user_id, res.full_name || full_name);
        }
      } else if (res.status === 'rejected') {
        pollActive = false;
        if (resEl) resEl.innerHTML = message('Access request was rejected by Host administrator.', true);
      }
    } catch (_) {}
  };

  document.querySelector('#btn-check-req').onclick = checkStatus;
  const timer = setInterval(() => {
    if (!document.querySelector('#btn-check-req') || !pollActive) {
      clearInterval(timer);
      return;
    }
    checkStatus().catch(() => {});
  }, 1500);
}

function renderGlassFlipOtp(user_id, fullName = '') {
  const form = document.querySelector('#auth-form-body');
  if (!form) return;
  const LENGTH = 6;
  const GAP = 54;

  form.innerHTML = `
    <div class="vs-glass-otp-card">
      <div class="blobs"><i></i><i></i><i></i></div>
      <div style="display:flex;justify-content:center;margin-bottom:10px;"><svg class="i" style="width:36px;height:36px;stroke:var(--pri);"><use href="#lock"/></svg></div>
      <h1 style="font-size:20px;font-weight:700;margin:0 0 4px;color:#0f172a;">Enter 6-Digit Activation PIN</h1>
      <p style="margin:0 0 14px;font-size:12.5px;color:#64748b;line-height:1.4;">
        Host Administrator approved workstation access for <b>${escapeHtml(fullName || user_id)}</b>.<br>
        Enter the 6-digit PIN displayed on the Host PC:
      </p>

      <div class="vs-glass-stage" id="otp-glass-stage">
        <svg class="vs-glass-links" viewBox="-180 -90 360 180">
          <path id="otp-l1" class="glow" d=""></path>
          <path id="otp-l2" class="core" d=""></path>
        </svg>
        <div class="vs-glass-ring" id="otp-glass-ring"></div>
      </div>

      <input type="text" id="otp-glass-hidden-input" maxlength="6" inputmode="numeric" autocomplete="one-time-code" style="position:absolute;opacity:0;pointer-events:none;width:1px;height:1px;">

      <div class="vs-glass-ok" id="otp-glass-ok">
        <div class="tick"><svg viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg></div>
        <h2 style="margin:16px 0 4px;font-size:18px;color:#0f172a;">Workstation Activated!</h2>
        <p style="font-size:12px;color:#64748b;margin:0;">Launching VS Database workspace...</p>
      </div>

      <div id="otp-glass-status" style="margin-top:10px;font-size:12px;min-height:20px;font-weight:600;"></div>
    </div>
  `;

  const stage = document.querySelector('#otp-glass-stage');
  const ringEl = document.querySelector('#otp-glass-ring');
  const okEl = document.querySelector('#otp-glass-ok');
  const field = document.querySelector('#otp-glass-hidden-input');
  const statusEl = document.querySelector('#otp-glass-status');

  const boxes = [];
  for (let i = 0; i < LENGTH; i++) {
    const b = document.createElement('div');
    b.className = 'vs-glass-box';
    b.innerHTML = '<div class="in"><span></span><i class="vs-glass-caret"></i></div>';
    b.onclick = () => { field.focus(); };
    ringEl.appendChild(b);
    boxes.push(b);
  }

  const place = (i, x, y, extra = {}) => {
    const s = boxes[i].style;
    s.setProperty('--x', x + 'px');
    s.setProperty('--y', y + 'px');
    s.setProperty('--ry', extra.ry || '0deg');
    s.setProperty('--rot', extra.rot || '0deg');
    s.setProperty('--s', extra.s !== undefined ? extra.s : 1);
  };

  const row = () => boxes.forEach((_, i) => place(i, (i - (LENGTH - 1) / 2) * GAP, 0, { ry: '0deg', rot: '0deg', s: 1 }));
  const all = fn => boxes.forEach(fn);

  row();

  const renderBoxes = () => {
    const v = field.value;
    boxes.forEach((b, i) => {
      b.querySelector('span').textContent = v[i] || '';
      const active = i === Math.min(v.length, LENGTH - 1) && document.activeElement === field && !field.disabled && !v[i];
      b.classList.toggle('active', active);
      b.querySelector('.vs-glass-caret').style.display = active ? 'block' : 'none';
    });
  };

  field.oninput = async () => {
    field.value = field.value.replace(/\D/g, '').slice(0, LENGTH);
    renderBoxes();
    if (field.value.length === LENGTH) {
      field.disabled = true;
      if (statusEl) statusEl.innerHTML = '<span style="color:var(--pc);">Verifying PIN with Host...</span>';
      try {
        const res = await api('/api/auth/verify-approval-pin', {
          method: 'POST',
          body: JSON.stringify({ pin: field.value, device_id: getDeviceId(), user_id })
        });
        if (res && res.ok) {
          if (statusEl) statusEl.innerHTML = '<span style="color:#10b981;">✓ PIN Verified! Activating...</span>';
          // 4th Glass Flip animation: sequential 360 flip, green tint, collapse, checkmark
          all(b => b.classList.add('flip'));
          boxes.forEach((_, i) => setTimeout(() => place(i, (i - (LENGTH - 1) / 2) * GAP, 0, { ry: '360deg' }), 100 + i * 110));
          setTimeout(() => all((b, i) => setTimeout(() => b.classList.add('good'), i * 60)), 1200);
          setTimeout(() => stage.classList.add('collapse'), 1900);
          setTimeout(() => {
            okEl.querySelectorAll('.dot').forEach(d => d.remove());
            for (let i = 0; i < 26; i++) {
              const d = document.createElement('i'), a = Math.random() * 6.283, r = 80 + Math.random() * 120, s = 5 + Math.random() * 8;
              d.className = 'dot';
              d.style.cssText = `width:${s}px;height:${s}px;border-radius:${s * .3}px;--x:${Math.cos(a) * r}px;--y:${Math.sin(a) * r}px;--r:${Math.random() * 360}deg`;
              okEl.appendChild(d);
            }
            okEl.classList.add('show');
          }, 2400);

          setTimeout(async () => {
            const token = res.session_token || res.token;
            if (token) setSessionToken(token);
            localStorage.setItem('vs-client-registered', 'true');
            if (res.user_id) {
              currentUser = {
                user_id: res.user_id,
                role: res.role || 'staff',
                full_name: res.full_name || res.user_id,
                device_name: res.device_name || getDeviceName(),
                device_id: getDeviceId(),
                permissions: res.permissions || {}
              };
              localStorage.setItem('vs-user-cache', JSON.stringify(currentUser));
            }
            authRoot.innerHTML = '';
            await load();
          }, 3600);
        } else {
          throw new Error(res.error || 'Invalid PIN');
        }
      } catch (err) {
        if (statusEl) statusEl.innerHTML = `<span style="color:var(--er);">${escapeHtml(err.message || 'Invalid or expired PIN')}</span>`;
        stage.classList.add('error');
        setTimeout(() => {
          stage.classList.remove('error');
          field.disabled = false;
          field.value = '';
          field.focus();
          renderBoxes();
        }, 700);
      }
    }
  };

  field.onfocus = renderBoxes;
  field.onblur = renderBoxes;
  field.focus();
  renderBoxes();
}


function dismissStartupAnimationImmediately() {
  window.__vsSplashDismissed = true;
  document.documentElement.classList.remove('vs-booting', 'vs-boot-skip');
  const overlay = document.getElementById('vs-daily-startup-splash');
  const video = document.getElementById('vs-startup-video');
  if (overlay) {
    overlay.style.display = 'none';
    overlay.style.opacity = '0';
    overlay.style.visibility = 'hidden';
    overlay.classList.remove('fade-out');
  }
  if (video) {
    try {
      video.pause();
      video.removeAttribute('src');
      video.load();
    } catch (_) {}
    video.currentTime = 0;
  }
  const splash = document.getElementById('app-startup-splash');
  if (splash) {
    splash.style.display = 'none';
    splash.style.opacity = '0';
    splash.style.pointerEvents = 'none';
  }
  if (startupVideoDismissTimeout) {
    clearTimeout(startupVideoDismissTimeout);
    startupVideoDismissTimeout = null;
  }
}
window.dismissStartupAnimationImmediately = dismissStartupAnimationImmediately;

function getTodayDateKey() {
  const now = new Date();
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

let startupVideoHasRun = false;
let startupVideoDismissTimeout = null;
window.__vsDashboardRendered = false;

function initDailyStartupVideo(force = false) {
  dismissStartupAnimationImmediately();
  return;
  if (startupVideoHasRun && !force) {
    dismissStartupAnimationImmediately();
    return;
  }
  startupVideoHasRun = true;

  const overlay = document.getElementById('vs-daily-startup-splash');
  const video = document.getElementById('vs-startup-video');
  if (!overlay || !video) {
    document.documentElement.classList.remove('vs-booting', 'vs-boot-skip');
    return;
  }

  // Check if opened via Companion Extension or direct document save intent
  const urlParams = new URLSearchParams(window.location.search);
  const isFromExtension = urlParams.get('from_extension') === '1' ||
                          urlParams.get('skip_animation') === '1' ||
                          window.location.hash === '#save' ||
                          window.location.hash === '#save-files';

  if (isFromExtension) {
    dismissStartupAnimationImmediately();
    return;
  }

  if (startupVideoDismissTimeout) {
    clearTimeout(startupVideoDismissTimeout);
    startupVideoDismissTimeout = null;
  }

  overlay.classList.remove('fade-out');
  overlay.style.display = 'flex';
  overlay.style.opacity = '1';
  overlay.style.visibility = 'visible';
  overlay.style.transform = 'none';
  overlay.style.cursor = 'pointer';

  // Ensure normal startup video is loaded without flushing active playback buffer
  if (!video.src || !video.src.includes('Startup.mp4')) {
    video.src = 'Startup.mp4?v=20260924_orig';
    video.currentTime = 0;
  } else if (force || video.ended) {
    video.currentTime = 0;
  }
  video.playbackRate = 1.0;
  video.muted = true; // Video only, no audio

  let dismissed = false;
  const dismissVideo = () => {
    if (dismissed) return;
    dismissed = true;
    window.__vsSplashDismissed = true;
    window.removeEventListener('keydown', onKeyDismiss);
    overlay.removeEventListener('click', dismissVideo);
    if (startupVideoDismissTimeout) {
      clearTimeout(startupVideoDismissTimeout);
      startupVideoDismissTimeout = null;
    }
    // Make sure .app is 100% opaque underneath the splash before fading out the splash
    document.documentElement.classList.remove('vs-booting', 'vs-boot-skip');
    requestAnimationFrame(() => {
      overlay.classList.add('fade-out');
      setTimeout(() => {
        overlay.style.display = 'none';
        try {
          video.pause();
          video.removeAttribute('src');
          video.load();
        } catch (_) {}
      }, 350);
    });
  };

  overlay.addEventListener('click', dismissVideo, { once: true });

  const onKeyDismiss = (e) => {
    if (['Escape', ' ', 'Enter'].includes(e.key)) {
      dismissVideo();
    }
  };
  window.addEventListener('keydown', onKeyDismiss, { passive: true });

  // Crossfade gently when reaching resting state (0.75s before video end)
  video.ontimeupdate = () => {
    if (video.duration && !isNaN(video.duration) && video.duration > 2 && video.currentTime >= Math.max(1, video.duration - 0.75)) {
      dismissVideo();
    }
  };

  video.onended = dismissVideo;
  video.onerror = () => {
    console.warn('[StartupVideo] Video playback encountered error, transitioning to app.');
    dismissVideo();
  };

  // Fallback safety timeout (reduced from 12s to 3.5s to prevent any stall)
  startupVideoDismissTimeout = setTimeout(() => {
    if (!dismissed) dismissVideo();
  }, 3500);

  const attemptPlay = () => {
    if (!video.paused || dismissed) return;
    try {
      video.muted = true;
      video.defaultMuted = true;
      const playPromise = video.play();
      if (playPromise !== undefined) {
        playPromise.catch(err => {
          console.warn('[StartupVideo] Autoplay notice:', err);
        });
      }
    } catch (e) {
      console.warn('[StartupVideo] Play error:', e);
    }
  };

  video.addEventListener('canplay', attemptPlay, { once: true });
  video.addEventListener('loadeddata', attemptPlay, { once: true });
  attemptPlay();
}

window.initDailyStartupVideo = initDailyStartupVideo;

function updateMaximizeIcon(isMaximized) {
  const iconMax = document.getElementById('titlebar-icon-max');
  const iconRestore = document.getElementById('titlebar-icon-restore');
  const maxBtn = document.getElementById('titlebar-max');
  document.body.classList.toggle('window-maximized', !!isMaximized);
  const resizeGrips = document.getElementById('vs-window-resize-grips');
  if (resizeGrips) {
    resizeGrips.style.display = isMaximized ? 'none' : 'block';
  }
  if (iconMax && iconRestore) {
    if (isMaximized) {
      iconMax.style.display = 'none';
      iconRestore.style.display = 'inline-block';
      if (maxBtn) maxBtn.title = 'Restore';
    } else {
      iconMax.style.display = 'inline-block';
      iconRestore.style.display = 'none';
      if (maxBtn) maxBtn.title = 'Maximize';
    }
  }
}

window.onWindowMaximizedState = function(isMaximized) {
  updateMaximizeIcon(isMaximized);
};

function showExitConfirmModal() {
  const modal = document.getElementById('vs-exit-modal');
  if (modal) {
    modal.style.display = 'flex';
    modal.setAttribute('aria-hidden', 'false');
    const cancelBtn = document.getElementById('vs-exit-btn-cancel');
    if (window.VSKeyboard && window.VSKeyboard.trapFocus) {
      window.VSKeyboard.trapFocus(modal, cancelBtn);
    } else if (cancelBtn) {
      cancelBtn.focus();
    }
  }
}
window.showExitConfirmModal = showExitConfirmModal;

function hideExitConfirmModal() {
  const modal = document.getElementById('vs-exit-modal');
  if (modal) {
    modal.style.display = 'none';
    modal.setAttribute('aria-hidden', 'true');
    if (window.VSKeyboard && window.VSKeyboard.releaseFocus) {
      window.VSKeyboard.releaseFocus(modal);
    }
  }
}
window.hideExitConfirmModal = hideExitConfirmModal;

function playExitReverseAnimationAndClose() {
  const modal = document.getElementById('vs-exit-modal');
  if (modal) {
    modal.style.display = 'none';
    modal.setAttribute('aria-hidden', 'true');
  }

  const overlay = document.getElementById('vs-daily-startup-splash');
  const video = document.getElementById('vs-startup-video');

  const doClose = async () => {
    try {
      if (window.TauriBridge && typeof window.TauriBridge.confirmClose === 'function') {
        await window.TauriBridge.confirmClose();
        return;
      }
      if (window.pywebview && window.pywebview.api && window.pywebview.api.confirm_close) {
        await window.pywebview.api.confirm_close();
        return;
      }
    } catch (err) {
      console.warn('Native desktop close error:', err);
    }
    try {
      await fetch('/api/desktop/close', { method: 'POST' });
    } catch (_) {}
    try { window.close(); } catch (_) {}
  };

  doClose();
  return;

  if (startupVideoDismissTimeout) {
    clearTimeout(startupVideoDismissTimeout);
    startupVideoDismissTimeout = null;
  }

  overlay.classList.remove('fade-out');
  overlay.style.display = 'flex';
  overlay.style.opacity = '1';
  overlay.style.visibility = 'visible';
  overlay.style.transform = 'none';

  let closeExecuted = false;
  const triggerCloseOnce = () => {
    if (closeExecuted) return;
    closeExecuted = true;
    doClose();
  };

  video.ontimeupdate = null;
  video.onended = triggerCloseOnce;
  video.onerror = triggerCloseOnce;

  // Exit_Reverse.mp4 is pre-rendered in reverse at 1.75X speed (3.88s duration)
  video.src = 'Exit_Reverse.mp4?v=20260924_rev_175';
  video.playbackRate = 1.0;
  video.currentTime = 0;
  video.muted = true;
  video.load();

  // Safety fallback timeout in case video stalls
  setTimeout(() => {
    triggerCloseOnce();
  }, 4500);

  const playPromise = video.play();
  if (playPromise !== undefined) {
    playPromise.catch((err) => {
      console.warn('[ExitVideo] Playback failed, closing immediately:', err);
      triggerCloseOnce();
    });
  }
}
window.playExitReverseAnimationAndClose = playExitReverseAnimationAndClose;

function initExitModal() {
  const modal = document.getElementById('vs-exit-modal');
  const confirmBtn = document.getElementById('vs-exit-btn-confirm');
  const cancelBtn = document.getElementById('vs-exit-btn-cancel');

  if (!modal || !modal.dataset || modal.dataset.exitBound === '1') return;
  modal.dataset.exitBound = '1';

  if (cancelBtn) {
    cancelBtn.onclick = (e) => {
      e.preventDefault();
      hideExitConfirmModal();
    };
  }

  if (confirmBtn) {
    confirmBtn.onclick = (e) => {
      e.preventDefault();
      confirmBtn.disabled = true;
      confirmBtn.textContent = 'Closing...';
      playExitReverseAnimationAndClose();
    };
  }

  modal.onclick = (e) => {
    if (e.target === modal) {
      hideExitConfirmModal();
    }
  };
}

function initFramelessResizeGrips() {
  if (document.getElementById('vs-window-resize-grips')) return;
  const container = document.createElement('div');
  container.id = 'vs-window-resize-grips';
  container.setAttribute('aria-hidden', 'true');
  const edges = [
    { dir: 'n',  css: 'position:fixed;top:0;left:8px;right:8px;height:5px;cursor:ns-resize;z-index:99990;' },
    { dir: 's',  css: 'position:fixed;bottom:0;left:8px;right:8px;height:5px;cursor:ns-resize;z-index:99990;' },
    { dir: 'w',  css: 'position:fixed;left:0;top:8px;bottom:8px;width:5px;cursor:ew-resize;z-index:99990;' },
    { dir: 'e',  css: 'position:fixed;right:0;top:8px;bottom:8px;width:5px;cursor:ew-resize;z-index:99990;' },
    { dir: 'nw', css: 'position:fixed;top:0;left:0;width:10px;height:10px;cursor:nwse-resize;z-index:99991;' },
    { dir: 'ne', css: 'position:fixed;top:0;right:0;width:10px;height:10px;cursor:nesw-resize;z-index:99991;' },
    { dir: 'sw', css: 'position:fixed;bottom:0;left:0;width:10px;height:10px;cursor:nesw-resize;z-index:99991;' },
    { dir: 'se', css: 'position:fixed;bottom:0;right:0;width:10px;height:10px;cursor:nwse-resize;z-index:99991;' },
  ];
  edges.forEach(({ dir, css }) => {
    const grip = document.createElement('div');
    grip.dataset.resizeDir = dir;
    grip.style.cssText = css;
    grip.addEventListener('mousedown', (e) => {
      if (e.button !== 0 || document.body.classList.contains('window-maximized')) return;
      e.preventDefault();
      e.stopPropagation();
      if (window.pywebview && window.pywebview.api && window.pywebview.api.start_resize) {
        window.pywebview.api.start_resize(dir);
      }
    });
    container.appendChild(grip);
  });
  document.body.appendChild(container);
}

function initDesktopWindowControls() {
  const minBtn = document.getElementById('titlebar-min');
  const maxBtn = document.getElementById('titlebar-max');
  const closeBtn = document.getElementById('titlebar-close');
  const dragArea = document.querySelector('.titlebar-drag-area');

  initFramelessResizeGrips();

  if (minBtn) {
    minBtn.onclick = (e) => {
      e.stopPropagation();
      if (window.TauriBridge && typeof window.TauriBridge.minimizeWindow === 'function') {
        window.TauriBridge.minimizeWindow();
      } else if (window.pywebview && window.pywebview.api && window.pywebview.api.minimize_window) {
        window.pywebview.api.minimize_window();
      }
    };
  }

  if (maxBtn) {
    maxBtn.onclick = (e) => {
      e.stopPropagation();
      if (window.TauriBridge && typeof window.TauriBridge.toggleMaximize === 'function') {
        window.TauriBridge.toggleMaximize().then(res => {
          if (res && typeof res.maximized === 'boolean') {
            updateMaximizeIcon(res.maximized);
          }
        }).catch(() => {});
      } else if (window.pywebview && window.pywebview.api && window.pywebview.api.maximize_window) {
        window.pywebview.api.maximize_window().then(res => {
          if (res && typeof res.maximized === 'boolean') {
            updateMaximizeIcon(res.maximized);
          }
        }).catch(() => {});
      }
    };
  }

  if (closeBtn) {
    closeBtn.onclick = (e) => {
      e.stopPropagation();
      showExitConfirmModal();
    };
  }

  if (dragArea) {
    dragArea.ondblclick = (e) => {
      if (e.target.closest('.no-drag') || e.target.closest('.titlebar-btn')) return;
      if (window.TauriBridge && typeof window.TauriBridge.toggleMaximize === 'function') {
        window.TauriBridge.toggleMaximize().then(res => {
          if (res && typeof res.maximized === 'boolean') {
            updateMaximizeIcon(res.maximized);
          }
        }).catch(() => {});
      } else if (window.pywebview && window.pywebview.api && window.pywebview.api.maximize_window) {
        window.pywebview.api.maximize_window().then(res => {
          if (res && typeof res.maximized === 'boolean') {
            updateMaximizeIcon(res.maximized);
          }
        }).catch(() => {});
      }
    };

    dragArea.onmousedown = (e) => {
      if (e.button !== 0) return;
      if (e.target.closest('.no-drag') || e.target.closest('.titlebar-btn')) return;
      const startX = e.clientX;
      const startY = e.clientY;
      let dragStarted = false;
      const onMove = (ev) => {
        if (dragStarted) return;
        if (Math.hypot(ev.clientX - startX, ev.clientY - startY) > 4) {
          dragStarted = true;
          cleanupDragWatch();
          if (window.TauriBridge && typeof window.TauriBridge.startDrag === 'function') {
            window.TauriBridge.startDrag();
          } else if (window.pywebview && window.pywebview.api && window.pywebview.api.start_drag) {
            window.pywebview.api.start_drag();
          }
        }
      };
      const cleanupDragWatch = () => {
        window.removeEventListener('mousemove', onMove, true);
        window.removeEventListener('mouseup', cleanupDragWatch, true);
      };
      window.addEventListener('mousemove', onMove, true);
      window.addEventListener('mouseup', cleanupDragWatch, true);
    };
  }

  if (window.TauriBridge && typeof window.TauriBridge.isMaximized === 'function') {
    window.TauriBridge.isMaximized().then(res => {
      if (res && typeof res.maximized === 'boolean') {
        updateMaximizeIcon(res.maximized);
      }
    }).catch(() => {});
  } else if (window.pywebview && window.pywebview.api && window.pywebview.api.is_maximized) {
    window.pywebview.api.is_maximized().then(res => {
      if (res && typeof res.maximized === 'boolean') {
        updateMaximizeIcon(res.maximized);
      }
    }).catch(() => {});
  }

  initExitModal();
}

function initSidebarCollapse() {
  const toggleBtn = document.getElementById('sidebar-toggle-btn');
  const monogram = document.querySelector('.vs-logo-monogram');

  function applyState(collapsed, save = true) {
    const targetApp = document.querySelector('.app');
    if (targetApp) {
      targetApp.classList.toggle('sidebar-collapsed', collapsed);
    }
    document.documentElement.classList.toggle('vs-sidebar-collapsed', collapsed);
    document.body.classList.toggle('sidebar-collapsed', collapsed);

    if (toggleBtn) {
      toggleBtn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
      toggleBtn.title = collapsed ? 'Expand sidebar (Ctrl+B)' : 'Collapse sidebar (Ctrl+B)';
      toggleBtn.setAttribute('aria-label', collapsed ? 'Expand sidebar' : 'Collapse sidebar');
    }

    if (save) {
      try {
        localStorage.setItem('vs_sidebar_collapsed', collapsed ? 'true' : 'false');
      } catch (err) {}
    }

    // Trigger window resize event so responsive cards and sub-engines fluidly adapt
    const sideEl = document.querySelector('.side');
    let resizeTimer = null;
    const fireResize = () => {
      if (resizeTimer) {
        clearTimeout(resizeTimer);
        resizeTimer = null;
      }
      window.dispatchEvent(new Event('resize'));
    };
    if (sideEl) {
      const onTransitionEnd = (ev) => {
        if (ev.target === sideEl && ev.propertyName === 'width') {
          sideEl.removeEventListener('transitionend', onTransitionEnd);
          fireResize();
        }
      };
      sideEl.addEventListener('transitionend', onTransitionEnd);
      resizeTimer = setTimeout(() => {
        sideEl.removeEventListener('transitionend', onTransitionEnd);
        fireResize();
      }, 310);
    } else {
      resizeTimer = setTimeout(fireResize, 310);
    }
  }

  // Restore state from localStorage ('vs_sidebar_collapsed')
  let isCollapsed = false;
  try {
    isCollapsed = localStorage.getItem('vs_sidebar_collapsed') === 'true';
  } catch (err) {}

  if (isCollapsed) {
    applyState(true, false);
  }

  if (toggleBtn) {
    toggleBtn.onclick = (e) => {
      e.stopPropagation();
      const current = document.querySelector('.app')?.classList.contains('sidebar-collapsed') || false;
      applyState(!current, true);
    };
  }

  if (monogram) {
    monogram.style.cursor = 'pointer';
    monogram.setAttribute('title', 'Expand sidebar');
    monogram.onclick = (e) => {
      e.stopPropagation();
      const current = document.querySelector('.app')?.classList.contains('sidebar-collapsed') || false;
      if (current) {
        applyState(false, true);
      }
    };
  }

  window.toggleSidebar = (force) => {
    const current = document.querySelector('.app')?.classList.contains('sidebar-collapsed') || false;
    const next = typeof force === 'boolean' ? force : !current;
    applyState(next, true);
  };

  // Keyboard shortcut Ctrl+B / Cmd+B
  if (!window.__vsSidebarKeyBound) {
    window.__vsSidebarKeyBound = true;
    window.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && (e.key === 'b' || e.key === 'B')) {
        const active = document.activeElement;
        const isInput = active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.isContentEditable);
        if (!isInput || active.readOnly) {
          e.preventDefault();
          window.toggleSidebar();
        }
      }
    });
  }
}

if (document.readyState !== 'loading') {
  initSidebarCollapse();
} else {
  document.addEventListener('DOMContentLoaded', initSidebarCollapse);
}

window.addEventListener('pywebviewready', () => {
  if (window.pywebview && window.pywebview.api && window.pywebview.api.is_maximized) {
    window.pywebview.api.is_maximized().then(res => {
      if (res && typeof res.maximized === 'boolean') {
        updateMaximizeIcon(res.maximized);
      }
    }).catch(() => {});
  }
});

async function waitForBackend(maxWaitMs = 15000, intervalMs = 350) {
  const start = Date.now();
  while (Date.now() - start < maxWaitMs) {
    try {
      if (window.TauriBridge && typeof window.TauriBridge.getInvoke === 'function') {
        const inv = window.TauriBridge.getInvoke();
        if (inv) {
          const healthy = await inv('get_python_health').catch(() => false);
          if (healthy) return true;
        }
      }
      const resolved = (window.TauriBridge && typeof window.TauriBridge.resolveApiUrl === 'function')
        ? window.TauriBridge.resolveApiUrl('/api/health')
        : '/api/health';
      const r = await fetch(resolved, { method: 'GET' });
      if (r.ok) return true;
    } catch (_) {}
    await new Promise(res => setTimeout(res, intervalMs));
  }
  return false;
}

function getSkeletonHtml(isClientMode) {
  let isClient = false;
  if (typeof isClientMode === 'boolean') {
    isClient = isClientMode;
  } else if (typeof window !== 'undefined' && window.__vsIsClientMode === true) {
    isClient = true;
  }

  return `
    <div class="vs-dashboard-skeleton" style="display:flex;flex-direction:column;gap:16px;animation:fadeIn 0.25s ease;">
      <!-- Skeleton Search Bar -->
      <div class="vs-skeleton" style="width:100%;height:46px;border-radius:14px;"></div>

      <!-- Skeleton 5 Stats Grid -->
      <div class="grid5">
        <div class="glass stat vs-skeleton-stat" style="height:82px;border-radius:16px;padding:16px;display:flex;flex-direction:column;justify-content:center;gap:10px;box-sizing:border-box;">
          <div class="vs-skeleton" style="width:50%;height:12px;border-radius:6px;"></div>
          <div class="vs-skeleton" style="width:40%;height:26px;border-radius:8px;"></div>
        </div>
        <div class="glass stat vs-skeleton-stat" style="height:82px;border-radius:16px;padding:16px;display:flex;flex-direction:column;justify-content:center;gap:10px;box-sizing:border-box;">
          <div class="vs-skeleton" style="width:52%;height:12px;border-radius:6px;"></div>
          <div class="vs-skeleton" style="width:38%;height:26px;border-radius:8px;"></div>
        </div>
        <div class="glass stat vs-skeleton-stat" style="height:82px;border-radius:16px;padding:16px;display:flex;flex-direction:column;justify-content:center;gap:10px;box-sizing:border-box;">
          <div class="vs-skeleton" style="width:45%;height:12px;border-radius:6px;"></div>
          <div class="vs-skeleton" style="width:42%;height:26px;border-radius:8px;"></div>
        </div>
        <div class="glass stat vs-skeleton-stat" style="height:82px;border-radius:16px;padding:16px;display:flex;flex-direction:column;justify-content:center;gap:10px;box-sizing:border-box;">
          <div class="vs-skeleton" style="width:60%;height:12px;border-radius:6px;"></div>
          <div class="vs-skeleton" style="width:36%;height:26px;border-radius:8px;"></div>
        </div>
        <div class="glass stat vs-skeleton-stat" style="height:82px;border-radius:16px;padding:16px;display:flex;flex-direction:column;justify-content:center;gap:10px;box-sizing:border-box;">
          <div class="vs-skeleton" style="width:55%;height:12px;border-radius:6px;"></div>
          <div class="vs-skeleton" style="width:32%;height:26px;border-radius:8px;"></div>
        </div>
      </div>

      <!-- Skeleton Quick Actions Row -->
      <div class="row vs-skeleton-actions" style="flex-wrap:wrap;gap:8px;">
        <div class="vs-skeleton" style="width:115px;height:38px;border-radius:10px;"></div>
        <div class="vs-skeleton" style="width:105px;height:38px;border-radius:10px;"></div>
        ${!isClient ? '<div class="vs-skeleton vs-skeleton-btn-primary" style="width:170px;height:38px;border-radius:10px;border:1.5px solid var(--pc, #4f46e5);box-sizing:border-box;"></div>' : ''}
        <div class="vs-skeleton" style="width:130px;height:38px;border-radius:10px;"></div>
        <div class="vs-skeleton" style="width:145px;height:38px;border-radius:10px;"></div>
        <div class="vs-skeleton" style="width:95px;height:38px;border-radius:10px;"></div>
      </div>

      <!-- Skeleton 2-Column: Activity & Storage -->
      <div class="two">
        <!-- Column 1: Recent Activity Card -->
        <section class="glass card vs-skeleton-card" style="display:flex;flex-direction:column;margin-bottom:0;">
          <div class="row" style="margin-bottom:14px;display:flex;justify-content:space-between;align-items:center;">
            <div style="display:flex;align-items:center;gap:10px;">
              <div class="vs-skeleton vs-skeleton-circle" style="width:20px;height:20px;border-radius:50%;"></div>
              <div class="vs-skeleton" style="width:130px;height:18px;border-radius:6px;"></div>
            </div>
            <div class="vs-skeleton" style="width:75px;height:28px;border-radius:8px;"></div>
          </div>
          <div style="display:flex;flex-direction:column;gap:10px;flex:1;">
            <div style="display:flex;align-items:center;gap:12px;padding:8px 0;border-bottom:1px solid rgba(226,232,240,0.4);">
              <div class="vs-skeleton vs-skeleton-circle" style="width:36px;height:36px;border-radius:50%;flex-shrink:0;"></div>
              <div style="flex:1;display:flex;flex-direction:column;gap:6px;">
                <div class="vs-skeleton" style="width:65%;height:13px;border-radius:6px;"></div>
                <div class="vs-skeleton" style="width:38%;height:10px;border-radius:5px;"></div>
              </div>
              <div class="vs-skeleton vs-skeleton-pill" style="width:60px;height:20px;border-radius:999px;flex-shrink:0;"></div>
            </div>
            <div style="display:flex;align-items:center;gap:12px;padding:8px 0;border-bottom:1px solid rgba(226,232,240,0.4);">
              <div class="vs-skeleton vs-skeleton-circle" style="width:36px;height:36px;border-radius:50%;flex-shrink:0;"></div>
              <div style="flex:1;display:flex;flex-direction:column;gap:6px;">
                <div class="vs-skeleton" style="width:70%;height:13px;border-radius:6px;"></div>
                <div class="vs-skeleton" style="width:45%;height:10px;border-radius:5px;"></div>
              </div>
              <div class="vs-skeleton vs-skeleton-pill" style="width:60px;height:20px;border-radius:999px;flex-shrink:0;"></div>
            </div>
            <div style="display:flex;align-items:center;gap:12px;padding:8px 0;border-bottom:1px solid rgba(226,232,240,0.4);">
              <div class="vs-skeleton vs-skeleton-circle" style="width:36px;height:36px;border-radius:50%;flex-shrink:0;"></div>
              <div style="flex:1;display:flex;flex-direction:column;gap:6px;">
                <div class="vs-skeleton" style="width:58%;height:13px;border-radius:6px;"></div>
                <div class="vs-skeleton" style="width:32%;height:10px;border-radius:5px;"></div>
              </div>
              <div class="vs-skeleton vs-skeleton-pill" style="width:60px;height:20px;border-radius:999px;flex-shrink:0;"></div>
            </div>
            <div style="display:flex;align-items:center;gap:12px;padding:8px 0;">
              <div class="vs-skeleton vs-skeleton-circle" style="width:36px;height:36px;border-radius:50%;flex-shrink:0;"></div>
              <div style="flex:1;display:flex;flex-direction:column;gap:6px;">
                <div class="vs-skeleton" style="width:62%;height:13px;border-radius:6px;"></div>
                <div class="vs-skeleton" style="width:40%;height:10px;border-radius:5px;"></div>
              </div>
              <div class="vs-skeleton vs-skeleton-pill" style="width:60px;height:20px;border-radius:999px;flex-shrink:0;"></div>
            </div>
          </div>
        </section>

        <!-- Column 2: Storage Card -->
        <section class="glass card vs-skeleton-card" style="display:flex;flex-direction:column;margin-bottom:0;">
          <div class="row" style="margin-bottom:16px;display:flex;justify-content:space-between;align-items:center;">
            <div style="display:flex;align-items:center;gap:10px;">
              <div class="vs-skeleton vs-skeleton-circle" style="width:20px;height:20px;border-radius:50%;"></div>
              <div class="vs-skeleton" style="width:80px;height:18px;border-radius:6px;"></div>
            </div>
            <div class="vs-skeleton vs-skeleton-pill" style="width:110px;height:22px;border-radius:999px;"></div>
          </div>

          <!-- Local disk section -->
          <div style="margin-bottom:14px;">
            <div class="row" style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
              <div class="vs-skeleton" style="width:75px;height:14px;border-radius:6px;"></div>
              <div class="vs-skeleton vs-skeleton-pill" style="width:58px;height:20px;border-radius:999px;"></div>
            </div>
            <div class="vs-skeleton vs-skeleton-pill" style="width:100%;height:10px;border-radius:999px;margin-bottom:10px;"></div>
            <div class="vs-skeleton" style="width:85%;height:11px;border-radius:5px;margin-bottom:4px;"></div>
            <div class="vs-skeleton" style="width:65%;height:11px;border-radius:5px;"></div>
          </div>

          <!-- Google Drive section -->
          <div style="border-top:1px solid rgba(226,232,240,0.5);padding-top:14px;">
            <div class="row" style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
              <div class="vs-skeleton" style="width:90px;height:14px;border-radius:6px;"></div>
              <div class="vs-skeleton vs-skeleton-pill" style="width:70px;height:20px;border-radius:999px;"></div>
            </div>
            <div class="vs-skeleton vs-skeleton-pill" style="width:100%;height:10px;border-radius:999px;margin-bottom:10px;"></div>
            <div class="vs-skeleton" style="width:75%;height:11px;border-radius:5px;margin-bottom:4px;"></div>
            <div class="vs-skeleton" style="width:55%;height:11px;border-radius:5px;"></div>
          </div>
        </section>
      </div>
    </div>
  `;
}

function renderSkeletonLoader(isClientMode) {
  const contentEl = document.querySelector('#content');
  if (!contentEl) return;
  let isClient = false;
  if (typeof isClientMode === 'boolean') {
    isClient = isClientMode;
  } else if (typeof window !== 'undefined' && window.__vsIsClientMode === true) {
    isClient = true;
  }
  contentEl.innerHTML = getSkeletonHtml(isClient);
}

function setHostChecking(isChecking) {
  window.__vsHostChecking = !!isChecking;
  if (isChecking) {
    if (typeof VSOfflineManager !== 'undefined' && typeof VSOfflineManager.showCheckingBanner === 'function') {
      VSOfflineManager.showCheckingBanner();
    }
    const contentEl = document.querySelector('#content');
    if (contentEl && (!contentEl.firstElementChild || contentEl.innerHTML.trim() === '' || !window.__vsDashboardRendered)) {
      renderSkeletonLoader(true);
    }
  } else {
    if (typeof VSOfflineManager !== 'undefined' && typeof VSOfflineManager.hideBanners === 'function') {
      VSOfflineManager.hideBanners();
    }
  }
}

if (typeof window !== 'undefined') {
  window.renderSkeletonLoader = renderSkeletonLoader;
  window.getSkeletonHtml = getSkeletonHtml;
  window.setHostChecking = setHostChecking;
}

// ==============================================================================
// SOFTWARE UPDATE NOTIFICATION & MODAL ENGINE
// ==============================================================================

/**
 * Resolves relative or absolute download URLs.
 */
function resolveDownloadUrl(rawDl) {
  if (!rawDl) return '';
  if (rawDl.startsWith('http://') || rawDl.startsWith('https://')) return rawDl;
  const base = (window.TauriBridge && typeof window.TauriBridge.getBaseUrl === 'function')
    ? window.TauriBridge.getBaseUrl()
    : ((typeof getHostServerUrl === 'function' ? getHostServerUrl() : '') || window.location.origin || 'http://127.0.0.1:8768');
  return `${base.replace(/\/$/, '')}${rawDl.startsWith('/') ? '' : '/'}${rawDl}`;
}

/**
 * Dismisses an active update modal smoothly.
 */
function dismissUpdateModal() {
  const overlay = document.getElementById('vs-update-modal-overlay');
  if (!overlay) return;
  overlay.classList.add('vs-modal-closing');
  setTimeout(() => {
    try { overlay.remove(); } catch (_) {}
  }, 200);
}

/**
 * Renders and displays the glassmorphic "Update Available" modal.
 * @param {Object} res - Response from /api/system/check-updates
 */
function showUpdateAvailableModal(res) {
  if (!res || !res.update_available) return;

  const existing = document.getElementById('vs-update-modal-overlay');
  if (existing) existing.remove();

  const curVer = res.current_version || window.APP_VERSION || '2.3.0';
  const latestVer = res.latest_version || '2.3.0';

  let notesHtml = '';
  if (res.release_notes && typeof res.release_notes === 'string' && res.release_notes.trim()) {
    const cleanNotes = escapeHtml(res.release_notes.trim());
    notesHtml = `
      <div class="vs-update-notes-box">
        <div class="vs-update-notes-title">
          <svg viewBox="0 0 24 24" width="13" height="13" stroke="currentColor" stroke-width="2.2" fill="none"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line><polyline points="10 9 9 9 8 9"></polyline></svg>
          <span>What's New in v${escapeHtml(latestVer)}</span>
        </div>
        <div class="vs-update-notes-content">${cleanNotes}</div>
      </div>
    `;
  }

  const modalHtml = `
    <div id="vs-update-modal-overlay" class="vs-update-overlay" role="dialog" aria-modal="true" aria-labelledby="vs-update-modal-title">
      <div class="vs-update-card glass">
        <button type="button" class="vs-update-close" id="vs-update-btn-close" aria-label="Close update notification" title="Later">
          <svg viewBox="0 0 24 24" width="16" height="16" stroke="currentColor" stroke-width="2" fill="none"><path d="M18 6L6 18M6 6l12 12"/></svg>
        </button>

        <div class="vs-update-header" id="vs-update-modal-header">
          <div class="vs-update-icon-glow" id="vs-update-icon-container">
            <svg viewBox="0 0 24 24" width="28" height="28" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" fill="none">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
              <polyline points="7 10 12 15 17 10"></polyline>
              <line x1="12" y1="15" x2="12" y2="3"></line>
            </svg>
          </div>
          <div>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
              <h3 id="vs-update-modal-title" class="vs-update-title">Update Available</h3>
              <span class="vs-update-badge-pill" id="vs-update-badge-pill">v${escapeHtml(latestVer)}</span>
            </div>
            <p class="vs-update-subtitle" id="vs-update-modal-subtitle">A newer version of VS Database is ready to install</p>
          </div>
        </div>

        <div class="vs-update-body" id="vs-update-modal-body">
          <div class="vs-update-diff-bar">
            <div class="vs-update-diff-item">
              <span class="diff-lbl">Installed:</span>
              <span class="diff-val">v${escapeHtml(curVer)}</span>
            </div>
            <svg viewBox="0 0 24 24" width="16" height="16" stroke="currentColor" stroke-width="2.5" fill="none" style="color:#6366f1;flex-shrink:0;"><path d="M5 12h14M12 5l7 7-7 7"/></svg>
            <div class="vs-update-diff-item">
              <span class="diff-lbl">Latest:</span>
              <span class="diff-val highlight">v${escapeHtml(latestVer)}</span>
            </div>
          </div>

          <p class="vs-update-desc">
            A new production update is available on GitHub featuring performance enhancements, stability improvements, and enhanced database features.
          </p>

          ${notesHtml}

          <div id="vs-update-progress-area" style="display:none;"></div>
        </div>

        <div class="vs-update-footer" id="vs-update-modal-footer">
          <button type="button" id="btn-modal-update-later" class="btn vs-update-btn-secondary vs-update-btn-later">
            <span>Later</span>
          </button>
          <button type="button" id="btn-modal-update-now" class="btn p vs-update-btn-primary vs-update-btn-now">
            <svg viewBox="0 0 24 24" width="16" height="16" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" fill="none"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg>
            <span>Update Now</span>
          </button>
        </div>
      </div>
    </div>
  `;

  document.body.insertAdjacentHTML('beforeend', modalHtml);
  const overlay = document.getElementById('vs-update-modal-overlay');
  const btnClose = document.getElementById('vs-update-btn-close');
  const btnLater = document.getElementById('btn-modal-update-later');
  const btnNow = document.getElementById('btn-modal-update-now');
  const modalHeader = document.getElementById('vs-update-modal-header');
  const modalTitle = document.getElementById('vs-update-modal-title');
  const modalSubtitle = document.getElementById('vs-update-modal-subtitle');
  const modalBody = document.getElementById('vs-update-modal-body');
  const modalFooter = document.getElementById('vs-update-modal-footer');
  const iconContainer = document.getElementById('vs-update-icon-container');

  let downloadStarted = false;
  let pollInterval = null;

  const cleanupPoll = () => {
    if (pollInterval) {
      clearInterval(pollInterval);
      pollInterval = null;
    }
  };

  let keyHandler = null;
  const handleLater = () => {
    if (downloadStarted) return;
    cleanupPoll();
    try {
      sessionStorage.setItem('vs_update_snooze_' + latestVer, 'true');
    } catch (_) {}
    if (keyHandler) document.removeEventListener('keydown', keyHandler);
    dismissUpdateModal();
  };

  keyHandler = (e) => {
    if (e.key === 'Escape') {
      handleLater();
    }
  };
  document.addEventListener('keydown', keyHandler);

  if (btnClose) btnClose.onclick = handleLater;
  if (btnLater) btnLater.onclick = handleLater;

  const renderDownloadError = (errText) => {
    cleanupPoll();
    downloadStarted = false;
    if (modalTitle) modalTitle.textContent = 'Update Download Interrupted';
    if (modalSubtitle) modalSubtitle.textContent = 'An error occurred while downloading the update package.';
    if (modalBody) {
      modalBody.innerHTML = `
        <div class="vs-update-error-card">
          <strong>Download Interrupted</strong>
          <p>${escapeHtml(errText || 'Failed to download update package from server.')}</p>
        </div>
      `;
    }
    if (modalFooter) {
      modalFooter.style.display = 'flex';
      modalFooter.innerHTML = `
        <button type="button" id="btn-modal-update-retry" class="btn p vs-update-btn-primary">
          <span>Retry Download</span>
        </button>
        <button type="button" id="btn-modal-update-close-err" class="btn vs-update-btn-secondary">
          <span>Close</span>
        </button>
      `;
      const retryBtn = document.getElementById('btn-modal-update-retry');
      const closeErrBtn = document.getElementById('btn-modal-update-close-err');
      if (retryBtn) retryBtn.onclick = () => startDownloadFlow();
      if (closeErrBtn) closeErrBtn.onclick = () => {
        dismissUpdateModal();
      };
    }
    if (btnClose) btnClose.style.display = 'flex';
  };

  const renderRestartView = (prog) => {
    cleanupPoll();
    downloadStarted = false;

    // Header transformation with green success accent
    if (iconContainer) {
      iconContainer.className = 'vs-update-icon-glow vs-glow-success';
      iconContainer.innerHTML = `
        <svg viewBox="0 0 24 24" width="28" height="28" stroke="#10b981" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" fill="none">
          <path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"></path>
          <polyline points="22 4 12 14.01 9 11.01"></polyline>
        </svg>
      `;
    }
    if (modalTitle) modalTitle.textContent = 'Update Download Complete';
    if (modalSubtitle) modalSubtitle.textContent = `VS Database v${escapeHtml(latestVer)} has finished downloading. A restart is required.`;

    // Modal Body transformation
    if (modalBody) {
      modalBody.innerHTML = `
        <div class="vs-update-complete-card">
          <div class="vs-update-complete-msg">
            <strong>Update Ready to Install</strong>
            <p>VS Database has finished downloading the update. A quick restart is required to install and apply the new version.</p>
          </div>
          <div class="vs-update-progress-bar-wrap">
            <div class="vs-update-progress-track">
              <div class="vs-update-progress-fill vs-fill-complete" style="width: 100%;"></div>
            </div>
          </div>
          <div class="vs-update-complete-badge-row">
            <span class="vs-update-ready-pill"><svg class="i" style="width:13px;height:13px;margin-right:4px;vertical-align:middle;" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>Package Ready</span>
            <span class="vs-update-version-target">Target: v${escapeHtml(latestVer)}</span>
          </div>
        </div>
      `;
    }

    // Modal Footer transformation - ONLY ONE BUTTON with "Yes" option
    if (modalFooter) {
      modalFooter.style.display = 'flex';
      modalFooter.innerHTML = `
        <button type="button" id="btn-modal-restart-now" class="btn p vs-update-btn-primary" style="width:100%;font-size:15px;padding:12px 24px;">
          <span><svg class="i" style="width:15px;height:15px;margin-right:6px;vertical-align:middle;" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 11a8 8 0 10-2.3 5.7M20 4v7h-7"/></svg>Restart & Apply Update</span>
        </button>
      `;

      const btnRestart = document.getElementById('btn-modal-restart-now');
      if (btnRestart) {
        btnRestart.onclick = async () => {
          btnRestart.disabled = true;
          btnRestart.innerHTML = `
            <span class="vs-spinner" style="width:16px;height:16px;display:inline-block;border:2px solid #fff;border-top-color:transparent;border-radius:50%;animation:vsSpin 0.8s linear infinite;margin-right:8px;vertical-align:middle;"></span>
            <span>Restarting Application...</span>
          `;

          const installerPath = (prog && prog.installer_path) || res.installer_path || '';
          try {
            await api('/api/system/execute-update-restart', {
              method: 'POST',
              body: JSON.stringify({ installer_path: installerPath })
            });
          } catch (e) {
            console.warn('[Execute Update Restart Error]:', e);
          }

          if (window.TauriBridge && typeof window.TauriBridge.closeApp === 'function') {
            await window.TauriBridge.closeApp();
          } else {
            try { window.close(); } catch (_) {}
          }
        };
      }
    }

    // Ensure close button (X) is hidden in completed state
    if (btnClose) btnClose.style.display = 'none';
  };

  const startDownloadFlow = async () => {
    downloadStarted = true;
    if (btnClose) btnClose.style.display = 'none';

    // Hide footer buttons during download
    if (modalFooter) modalFooter.style.display = 'none';

    // Update Header
    if (modalTitle) modalTitle.textContent = 'Downloading Update...';
    if (modalSubtitle) modalSubtitle.textContent = 'Please keep VS Database open while the update package is retrieved.';

    // Switch to Real-Time Progress View
    if (modalBody) {
      modalBody.innerHTML = `
        <div class="vs-update-progress-view">
          <div class="vs-update-progress-status-badge">
            <span class="vs-update-pulse-ring"></span>
            <span id="vs-update-status-indicator">Downloading VS Database v${escapeHtml(latestVer)} package...</span>
          </div>
          <div class="vs-update-progress-bar-wrap">
            <div class="vs-update-progress-track">
              <div class="vs-update-progress-fill" id="vs-update-progress-fill" style="width: 0%;"></div>
            </div>
          </div>
          <div class="vs-update-progress-info-row">
            <div class="vs-update-percentage" id="vs-update-percentage-text">0%</div>
            <div class="vs-update-stats-label" id="vs-update-stats-text">Downloaded: 0 MB / -- MB (0 KB/s)</div>
          </div>
          <p class="vs-update-progress-hint">Downloading package directly to cache. Once downloaded, you will be prompted to restart.</p>
          <div id="vs-update-progress-area" style="display:none;"></div>
        </div>
      `;
    }

    let isClient = false;
    try {
      if (window.TauriBridge && typeof window.TauriBridge.isClientMode === 'function') {
        isClient = await window.TauriBridge.isClientMode();
      } else if (window.__vsIsClientMode !== undefined) {
        isClient = !!window.__vsIsClientMode;
      }
    } catch (_) {}

    try {
      await api('/api/system/start-update-download', {
        method: 'POST',
        body: JSON.stringify({
          version: latestVer,
          product: isClient ? 'client' : 'host'
        })
      });
    } catch (startErr) {
      console.error('[Start Update Download Error]:', startErr);
      renderDownloadError(startErr.message || 'Could not initiate download from server.');
      return;
    }

    // Start polling every 300ms
    cleanupPoll();
    pollInterval = setInterval(async () => {
      try {
        const prog = await api('/api/system/update-progress');
        if (!prog) return;

        if (prog.status === 'error') {
          renderDownloadError(prog.error || 'Server reported download failure.');
          return;
        }

        const pct = Math.min(100, Math.max(0, typeof prog.percentage === 'number' ? prog.percentage : parseFloat(prog.percentage) || 0));
        const fillEl = document.getElementById('vs-update-progress-fill');
        const pctEl = document.getElementById('vs-update-percentage-text');
        const statsEl = document.getElementById('vs-update-stats-text');

        if (fillEl) fillEl.style.width = pct + '%';
        if (pctEl) pctEl.textContent = Math.round(pct) + '%';
        if (statsEl) {
          let dlStr = '0 MB';
          let totStr = '-- MB';
          if (prog.downloaded_mb !== undefined && prog.total_mb !== undefined) {
            dlStr = `${prog.downloaded_mb} MB`;
            totStr = `${prog.total_mb} MB`;
          } else if (prog.downloaded_bytes !== undefined && prog.total_bytes !== undefined) {
            dlStr = `${(prog.downloaded_bytes / (1024 * 1024)).toFixed(1)} MB`;
            totStr = `${(prog.total_bytes / (1024 * 1024)).toFixed(1)} MB`;
          }
          let speed = prog.speed_str;
          if (!speed && prog.speed_kbps !== undefined) {
            speed = prog.speed_kbps > 1024
              ? `${(prog.speed_kbps / 1024).toFixed(1)} MB/s`
              : `${Math.round(prog.speed_kbps)} KB/s`;
          }
          if (!speed) speed = '0 KB/s';
          statsEl.textContent = `Downloaded: ${dlStr} / ${totStr} (${speed})`;
        }

        if (prog.status === 'complete' || pct >= 100) {
          if (fillEl) {
            fillEl.style.width = '100%';
            fillEl.classList.add('vs-fill-complete');
          }
          if (pctEl) pctEl.textContent = '100%';
          renderRestartView(prog);
        }
      } catch (pollErr) {
        console.warn('[Update Progress Poll Warning]:', pollErr);
      }
    }, 300);
  };

  if (btnNow) {
    btnNow.onclick = () => startDownloadFlow();
  }
}

/**
 * Checks for software updates against GitHub releases.
 * @param {boolean} isManual - true if initiated by the user in Settings
 */
async function checkForAppUpdates(isManual = false) {
  const curVer = window.APP_VERSION || '2.3.0';
  try {
    const res = await api(`/api/system/check-updates?version=${encodeURIComponent(curVer)}`);
    window.__vsUpdateData = res;

    if (res && res.update_available) {
      const isSnoozed = sessionStorage.getItem('vs_update_snooze_' + res.latest_version) === 'true';
      if (isManual || !isSnoozed) {
        showUpdateAvailableModal(res);
      }
    }
    return res;
  } catch (err) {
    if (isManual) throw err;
    console.warn('[Update Check] Background check failed or network unavailable:', err);
    return null;
  }
}

window.showUpdateAvailableModal = showUpdateAvailableModal;
window.dismissUpdateModal = dismissUpdateModal;
window.checkForAppUpdates = checkForAppUpdates;

async function load() {
  initDesktopWindowControls();
  initSidebarCollapse();
  initDailyStartupVideo();

  // Detect whether running in Client Mode (ADR-015 pure client)
  let isClient = false;
  try {
    if (window.TauriBridge && typeof window.TauriBridge.isClientMode === 'function') {
      isClient = await window.TauriBridge.isClientMode();
    }
  } catch (_) {}
  window.__vsIsClientMode = isClient;

  // Immediately render pixel-perfect skeleton screen matching detected mode (Host vs Client)
  renderSkeletonLoader(isClient);

  // If in Host mode, wait for backend to be ready (prevents startup race condition)
  if (!isClient) {
    await waitForBackend(15000, 350);
  }

  try {
    const authStatus = await api('/api/auth/status');
    if (!authStatus.authenticated) {
      clearSessionToken();
      if (isClient) {
        // If workstation previously registered, show login; else show register/access request
        const hasRegistered = !!localStorage.getItem('vs-client-registered');
        showAuthModal(hasRegistered ? 'login' : 'register');
      } else {
        showAuthModal(authStatus.initialized ? 'host-login' : 'host-setup');
      }
      setTimeout(() => {
        checkForAppUpdates(false);
      }, 1500);
      return;
    }
    if (authStatus.session_token || authStatus.token) {
      setSessionToken(authStatus.session_token || authStatus.token);
    }

    currentUser = authStatus.user;
    if (currentUser) {
      localStorage.setItem('vs-user-cache', JSON.stringify(currentUser));
    }
    applyUserPermissions();
    startRealtimeSync();

    const userBadge = document.querySelector('#user-status');
    if (userBadge) {
      userBadge.style.display = 'flex';
      const dispName = currentUser.full_name ? `${currentUser.full_name} (${currentUser.user_id})` : currentUser.user_id;
      document.querySelector('#current-user-badge').textContent = `${dispName} (${currentUser.role === 'host' ? 'Host' : 'Staff'})`;
      document.querySelector('#logout-btn').onclick = async () => {
        try {
          await api('/api/auth/logout', { method: 'POST', body: '{}' });
        } catch (_) {}
        clearSessionToken();
        localStorage.removeItem('vs-user-cache');
        location.reload();
      };
    }

    const navUsersBtn = document.querySelector('#nav-users');
    if (navUsersBtn) {
      navUsersBtn.style.display = (!isClient && currentUser?.role === 'host') ? 'flex' : 'none';
    }

    renderSkeletonLoader(isClient);

    try { settings = await api('/api/settings'); } catch (_) { settings = {}; }
    try { clients = await api('/api/clients'); } catch (_) { clients = []; }
    try { rules = await api('/api/rules'); } catch (_) { rules = { services: [], periods: [] }; }
    try { firmTypes = await api('/api/firm-types'); } catch (_) { firmTypes = []; }

    updateUnifiedStatus(true, false, 'Server online', 'Drive checking...');

    current = 'dashboard';
    await render();
    document.querySelectorAll('nav button').forEach(b => {
      const isCur = b.dataset.page === current;
      b.classList.toggle('active', isCur);
      if (isCur) b.setAttribute('aria-current', 'page');
      else b.removeAttribute('aria-current');
    });
    window.__vsDashboardRendered = true;
    // Reveal .app at opacity:1 safely behind the 100% opaque #vs-daily-startup-splash so fade-out has zero washout
    document.documentElement.classList.remove('vs-booting', 'vs-boot-skip');
    dismissSplash();

    // Check Google Drive status asynchronously without blocking initial dashboard render
    api('/api/google/status').then(gStat => {
      const isDriveConnected = !!(gStat && gStat.connected);
      const ds = document.querySelector('#drive-status');
      if (ds) {
        ds.textContent = isDriveConnected ? 'Drive: Connected' : 'Drive: Not Connected';
      }
      updateUnifiedStatus(true, isDriveConnected, 'Server online', isDriveConnected ? 'Drive connected' : 'Drive offline');
    }).catch(() => {
      updateUnifiedStatus(true, false, 'Server online', 'Drive offline');
    });

    // Check for updates automatically when app initializes / loads dashboard (non-blocking)
    setTimeout(() => {
      checkForAppUpdates(false);
    }, 1500);
  } catch (e) {
    console.error('[Load Error]:', e);
    window.__vsDashboardRendered = false;
    document.documentElement.classList.remove('vs-booting', 'vs-boot-skip');
    dismissSplash();
    updateUnifiedStatus(false, false, 'Server offline', 'Drive offline');

    const cachedToken = getSessionToken();
    const cachedUser = localStorage.getItem('vs-user-cache');
    if (cachedToken && cachedUser) {
      try {
        currentUser = JSON.parse(cachedUser);
        console.warn('[Offline Mode] Booting into Offline Read-Only mode with cached credentials.');
        VSOfflineManager.transitionToOffline();
        clients = (await VSOfflineManager.getCachedClientsAsync())?.clients || [];
        settings = { firm_name: 'VS Database (Offline)' };
        rules = [];
        firmTypes = [];
        current = 'dashboard';
        await render();
        applyUserPermissions();
        window.__vsDashboardRendered = true;
        return;
      } catch (err) {
        console.error('Failed to boot offline cached user:', err);
      }
    }

    // If offline cached user boot failed, proceed to connection error UI
    console.warn('[Load] Central server unreachable and no active offline session.');
    const configuredHost = (window.TauriBridge && typeof window.TauriBridge.getHostUrl === 'function')
      ? window.TauriBridge.getHostUrl() || 'http://127.0.0.1:8768'
      : 'http://127.0.0.1:8768';

    content.innerHTML = `
      <div class="glass card" style="max-width:580px;margin:40px auto;padding:32px;text-align:center;">
        <div style="display:flex;justify-content:center;margin-bottom:14px;"><svg class="i" style="width:42px;height:42px;stroke:var(--er);"><use href="#alert"/></svg></div>
        <h2 style="margin:0 0 8px;font-size:20px;">Unable to Connect to Database Server</h2>
        <p class="muted" style="margin:0 0 20px;font-size:13px;line-height:1.5;">
          ${escapeHtml(e.message || 'Server connection failed.')}<br>
          Ensure the Host PC is running and accessible on port 8768.
        </p>
        <div class="vs-host-cfg-box" style="text-align:left;margin-bottom:20px;">
          <label><span>Host Server Address</span> <span class="muted" style="font-weight:normal;">Port 8768</span></label>
          <input id="conn-err-host-url" value="${escapeHtml(configuredHost)}" placeholder="e.g. 192.168.1.50:8768">
        </div>
        <div style="display:flex;gap:12px;justify-content:center;flex-wrap:wrap;">
          <button class="btn p" id="btn-conn-err-retry">Retry Connection</button>
          <button class="btn" id="btn-conn-err-pair">Pair Workstation (PIN)</button>
        </div>
      </div>
    `;

    document.querySelector('#btn-conn-err-retry')?.addEventListener('click', async () => {
      const h = document.querySelector('#conn-err-host-url')?.value.trim();
      if (h && window.TauriBridge && typeof window.TauriBridge.setHostUrl === 'function') {
        window.TauriBridge.setHostUrl(h);
      }
      await load();
    });

    document.querySelector('#btn-conn-err-pair')?.addEventListener('click', () => {
      const h = document.querySelector('#conn-err-host-url')?.value.trim();
      if (h && window.TauriBridge && typeof window.TauriBridge.setHostUrl === 'function') {
        window.TauriBridge.setHostUrl(h);
      }
      showAuthModal('otp');
    });

    if (!window.__vsAutoRetryTimer) {
      window.__vsAutoRetryTimer = setInterval(async () => {
        try {
          const resolved = (window.TauriBridge && typeof window.TauriBridge.resolveApiUrl === 'function')
            ? window.TauriBridge.resolveApiUrl('/api/health')
            : '/api/health';
          const r = await fetch(resolved, { method: 'GET' });
          if (r.ok) {
            clearInterval(window.__vsAutoRetryTimer);
            window.__vsAutoRetryTimer = null;
            await load();
          }
        } catch (_) {}
      }, 3000);
    }
  }
}

function setup(targetEl = content) {
  const isClient = (window.__vsIsClientMode === true || currentUser?.role !== 'host');
  const curMode = settings.google_drive_mode || 'backup_and_client';
  const localVal = settings.local_root || 'D:\\Code Trial';
  const driveVal = settings.drive_root || 'G:\\My Drive\\VS Database';
  const officeName = settings.office_folder_name || 'Office';
  const clientName = settings.client_folder_name || 'Client';
  const driveRootName = settings.google_portal_root_name || 'VS Database';

  const isSettingsUnlocked = sessionStorage.getItem('vs-settings-unlock-token');
  const isLockedStaff = (currentUser?.role !== 'host' && currentUser?.permissions?.can_edit_settings !== true && !isSettingsUnlocked);

  targetEl.innerHTML = `
    ${isLockedStaff ? `
    <div class="glass card" style="background:rgba(254,243,199,0.92);border:1.5px solid rgba(245,158,11,0.7);margin-bottom:18px;padding:16px 20px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
      <div>
        <b style="color:#92400e;font-size:14px;display:flex;align-items:center;gap:6px;"><svg class="i" style="width:15px;height:15px;stroke:#92400e;" aria-hidden="true"><use href="#lock"/></svg> System Configuration Locked</b>
        <p style="margin:4px 0 0;font-size:12.5px;color:#78350f;">Staff cannot modify storage paths, Google Drive sync, or firm parameters without Host Authorization.</p>
      </div>
      <button type="button" class="btn p btn-sm" id="btn-request-settings-unlock" style="font-weight:700;">
        <svg class="i" style="width:14px;height:14px;stroke:currentColor;margin-right:4px;" aria-hidden="true"><use href="#key"/></svg>Unlock with Host PIN
      </button>
    </div>
    ` : (sessionStorage.getItem('vs-settings-unlock-token') ? `
    <div class="glass card" style="background:rgba(236,253,245,0.92);border:1.5px solid rgba(16,185,129,0.7);margin-bottom:18px;padding:12px 18px;display:flex;justify-content:space-between;align-items:center;">
      <b style="color:#065f46;font-size:13px;display:flex;align-items:center;gap:6px;"><svg class="i" style="width:15px;height:15px;stroke:#065f46;" aria-hidden="true"><use href="#unlock"/></svg> Settings Unlocked via Host Authorization PIN (Session Active)</b>
      <span class="chip" style="background:#10b981;color:#fff;">Authorized</span>
    </div>
    ` : '')}
    <div class="glass card setup-wizard-card">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:18px;flex-wrap:wrap;gap:14px;">
        <div>
          <h1 style="margin:0 0 6px 0;font-size:24px;">System & Storage Setup</h1>
          <p class="muted" style="margin:0;font-size:13px;">Configure your storage engine, Google Drive integration modes, dedicated folder names, and firm branding.</p>
        </div>
        <button type="button" id="btn-fresh-start" class="btn d" style="font-size:12px;">
          <svg class="i" aria-hidden="true"><use href="#trash"/></svg>
          <span>Clean Fresh Start</span>
        </button>
      </div>

      <!-- 1. Mode Chooser Cards -->
      <div style="margin-top:14px;margin-bottom:22px;">
        <label style="font-size:12px;font-weight:800;text-transform:uppercase;letter-spacing:0.6px;color:var(--tx);margin-bottom:10px;display:block;">
          1. Select Storage & Google Drive Integration Mode
        </label>
        <div class="drive-mode-cards-grid" style="display:grid;grid-template-columns:repeat(auto-fit, minmax(220px, 1fr));gap:12px;">
          
          <div class="drive-mode-card ${curMode === 'backup_and_client' ? 'active-mode' : ''}" data-mode="backup_and_client" style="border:2px solid ${curMode === 'backup_and_client' ? '#4f46e5' : 'var(--line)'};background:${curMode === 'backup_and_client' ? 'rgba(238,242,255,0.7)' : 'var(--glass2)'};border-radius:16px;padding:16px;cursor:pointer;transition:all .2s ease;">
            <div style="margin-bottom:6px;"><svg class="i" style="width:26px;height:26px;color:#2563eb;" aria-hidden="true"><use href="#drive"/></svg></div>
            <div style="font-weight:800;font-size:14px;color:var(--tx);">Backup And Client</div>
            <div style="font-size:11.5px;color:var(--tx2);margin-top:4px;line-height:1.4;">Full Cloud Integration: Google Drive handles both Office Backups & Read-Only Client Portals.</div>
          </div>

          <div class="drive-mode-card ${curMode === 'only_client' ? 'active-mode' : ''}" data-mode="only_client" style="border:2px solid ${curMode === 'only_client' ? '#4f46e5' : 'var(--line)'};background:${curMode === 'only_client' ? 'rgba(238,242,255,0.7)' : 'var(--glass2)'};border-radius:16px;padding:16px;cursor:pointer;transition:all .2s ease;">
            <div style="margin-bottom:6px;"><svg class="i" style="width:26px;height:26px;color:#2563eb;" aria-hidden="true"><use href="#folder"/></svg></div>
            <div style="font-weight:800;font-size:14px;color:var(--tx);">Only Client</div>
            <div style="font-size:11.5px;color:var(--tx2);margin-top:4px;line-height:1.4;">Google Drive used exclusively for Client Portals; internal Office files stored on Local disk.</div>
          </div>

          <div class="drive-mode-card ${curMode === 'only_backup' ? 'active-mode' : ''}" data-mode="only_backup" style="border:2px solid ${curMode === 'only_backup' ? '#4f46e5' : 'var(--line)'};background:${curMode === 'only_backup' ? 'rgba(238,242,255,0.7)' : 'var(--glass2)'};border-radius:16px;padding:16px;cursor:pointer;transition:all .2s ease;">
            <div style="margin-bottom:6px;"><svg class="i" style="width:26px;height:26px;color:#2563eb;" aria-hidden="true"><use href="#backup"/></svg></div>
            <div style="font-weight:800;font-size:14px;color:var(--tx);">Only Backup</div>
            <div style="font-size:11.5px;color:var(--tx2);margin-top:4px;line-height:1.4;">Google Drive used for Office Cloud Backups only; No Client Document Portals.</div>
          </div>

          <div class="drive-mode-card ${curMode === 'disabled' ? 'active-mode' : ''}" data-mode="disabled" style="border:2px solid ${curMode === 'disabled' ? '#4f46e5' : 'var(--line)'};background:${curMode === 'disabled' ? 'rgba(238,242,255,0.7)' : 'var(--glass2)'};border-radius:16px;padding:16px;cursor:pointer;transition:all .2s ease;">
            <div style="margin-bottom:6px;"><svg class="i" style="width:26px;height:26px;color:#64748b;" aria-hidden="true"><use href="#setup"/></svg></div>
            <div style="font-weight:800;font-size:14px;color:var(--tx);">Disable Google Drive</div>
            <div style="font-size:11.5px;color:var(--tx2);margin-top:4px;line-height:1.4;">100% Offline / Local Storage only. All office files and PDF passes stored locally.</div>
          </div>

        </div>
        <input type="hidden" id="google-drive-mode" value="${escapeHtml(curMode)}">
      </div>

      <!-- 2. Folder Names & Storage Locations -->
      <div style="background:rgba(248,250,252,0.8);border:1px solid rgba(226,232,240,0.9);border-radius:16px;padding:18px;margin-bottom:20px;">
        <label style="font-size:12px;font-weight:800;text-transform:uppercase;letter-spacing:0.6px;color:#1e293b;margin-bottom:12px;display:block;">
          2. Folder Names & Storage Locations
        </label>
        
        <div class="grid3" style="gap:14px;margin-bottom:16px;">
          <div id="drive-root-name-wrapper">
            <label style="font-weight:700;font-size:12.5px;">Google Drive Root Folder Name</label>
            <input id="drive-root-name" class="input" value="${escapeHtml(driveRootName)}" placeholder="VS Database">
            <p class="muted" style="margin-top:4px;font-size:11px;">Top-level parent directory in Google Drive cloud.</p>
          </div>
          
          <div id="office-folder-name-wrapper">
            <label style="font-weight:700;font-size:12.5px;">Office Folder Name</label>
            <input id="office-folder-name" class="input" value="${escapeHtml(officeName)}" placeholder="Office">
            <p class="muted" style="margin-top:4px;font-size:11px;">Folder name for internal office files & backups.</p>
          </div>

          <div id="client-folder-name-wrapper">
            <label style="font-weight:700;font-size:12.5px;">Client Portal Folder Name</label>
            <input id="client-folder-name" class="input" value="${escapeHtml(clientName)}" placeholder="Client">
            <p class="muted" style="margin-top:4px;font-size:11px;">Folder name managed via Google Drive API for client portals.</p>
          </div>
        </div>

        <div class="grid2" id="path-fields-grid" style="gap:16px;">
          <div id="local-root-wrapper">
            <label style="font-weight:700;font-size:13px;">Local Storage Root Folder</label>
            <div style="display:flex;gap:8px;align-items:center;">
              <input id="local" class="input" style="flex:1;" placeholder="D:\\Code Trial" value="${escapeHtml(localVal)}">
              <button type="button" class="btn secondary" id="btn-browse-local" style="white-space:nowrap;padding:7px 13px;font-size:12px;display:inline-flex;align-items:center;gap:6px;" title="Browse local storage folder">
                <svg class="i" style="width:14px;height:14px;" aria-hidden="true"><use href="#folder"/></svg> Browse...
              </button>
            </div>
            <p class="muted" style="margin-top:4px;font-size:11px;">Primary local disk location for office files and Client Access Link PDFs.</p>
          </div>

          <div id="drive-base-wrapper">
            <label style="font-weight:700;font-size:13px;">Google Drive Synced Root Path (G: Drive)</label>
            <div style="display:flex;gap:8px;align-items:center;">
              <input id="drive-path" class="input" style="flex:1;" placeholder="G:\\My Drive\\VS Database" value="${escapeHtml(driveVal)}">
              <button type="button" class="btn secondary" id="btn-browse-drive" style="white-space:nowrap;padding:7px 13px;font-size:12px;display:inline-flex;align-items:center;gap:6px;" title="Browse Google Drive mirror folder">
                <svg class="i" style="width:14px;height:14px;" aria-hidden="true"><use href="#folder"/></svg> Browse...
              </button>
            </div>
            <p class="muted" style="margin-top:4px;font-size:11px;">Local mirror path for instant G: drive disk speed saving.</p>
          </div>
        </div>
      </div>

      <!-- Live Hierarchy Preview -->
      <div id="setup-hierarchy-preview" style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:14px;padding:14px 18px;margin-bottom:22px;font-family:Consolas, monospace;font-size:12px;color:#334155;line-height:1.5;">
        <!-- Injected via JS -->
      </div>

      <!-- 3. Firm Details & Branding -->
      <div style="background:rgba(248,250,252,0.8);border:1px solid rgba(226,232,240,0.9);border-radius:16px;padding:18px;margin-bottom:22px;">
        <label style="font-size:12px;font-weight:800;text-transform:uppercase;letter-spacing:0.6px;color:#1e293b;margin-bottom:12px;display:block;">
          3. Firm Information & Pass Branding
        </label>
        <div class="grid3" style="gap:14px;">
          <div><label style="font-weight:700;font-size:12.5px;">Firm Name</label><input id="firm-name" class="input" value="${escapeHtml(settings.firm_name || 'Vimal Sikhwal')}"></div>
          <div><label style="font-weight:700;font-size:12.5px;">Professional Title</label><input id="firm-title" class="input" value="${escapeHtml(settings.firm_title || 'Tax Practitioner')}"></div>
          <div><label style="font-weight:700;font-size:12.5px;">City</label><input id="firm-city" class="input" value="${escapeHtml(settings.firm_city || 'Jodhpur')}"></div>
          <div><label style="font-weight:700;font-size:12.5px;">Office Phone / Helpline</label><input id="firm-phone" class="input" value="${escapeHtml(settings.firm_phone || '+91 9460222319')}"></div>
          <div><label style="font-weight:700;font-size:12.5px;">UPI ID (Payment Notice Scanner)</label><input id="firm-upi" class="input" value="${escapeHtml(settings.firm_upi_id || '8104888850@ybl')}"></div>
        </div>
      </div>

      <!-- 4. In-House Software Version & GitHub Updates -->
      <div style="background:rgba(248,250,252,0.8);border:1px solid rgba(226,232,240,0.9);border-radius:16px;padding:18px;margin-bottom:22px;">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
          <div>
            <label style="font-size:12px;font-weight:800;text-transform:uppercase;letter-spacing:0.6px;color:#1e293b;margin-bottom:4px;display:block;">
              4. In-House Software & GitHub Updates
            </label>
            <div style="display:flex;align-items:center;gap:8px;margin-top:4px;">
              <span style="font-size:13px;color:#475569;">Release Channel:</span>
              <span id="system-version-pill" class="badge active" style="font-size:11px;padding:3px 10px;border-radius:8px;">v2.3.0 (Production)</span>
              <span id="system-commit-badge" style="font-size:11.5px;color:#64748b;font-family:monospace;font-weight:600;">[v2.3.0]</span>
            </div>
          </div>
          <div style="display:flex;gap:8px;align-items:center;">
            <button type="button" id="btn-check-updates" class="btn">
              <svg class="i" aria-hidden="true"><use href="#search"/></svg>
              <span>Check for Updates</span>
            </button>
            <button type="button" id="btn-apply-update" class="btn p" style="display:none;">
              <svg class="i" aria-hidden="true"><use href="#refresh"/></svg>
              <span>Update Now</span>
            </button>
            <button type="button" id="btn-snooze-update" class="btn" style="display:none;">
              <span>Later</span>
            </button>
          </div>
        </div>
        <div id="update-status-msg" style="margin-top:12px;font-size:12.5px;display:none;"></div>
      </div>

      <!-- 5. Windows Startup & Background System Services -->
      <div style="background:rgba(248,250,252,0.8);border:1px solid rgba(226,232,240,0.9);border-radius:16px;padding:20px;margin-bottom:22px;">
        <label style="font-size:12px;font-weight:800;text-transform:uppercase;letter-spacing:0.6px;color:#1e293b;margin-bottom:14px;display:block;">
          5. Windows Startup & Background Services
        </label>
        
        <div style="display:grid;grid-template-columns:repeat(auto-fit, minmax(300px, 1fr));gap:16px;">
          <!-- Card A: Desktop App Autostart Toggle -->
          <div style="background:#fff;border:1px solid rgba(226,232,240,0.9);border-radius:14px;padding:16px 18px;display:flex;align-items:center;justify-content:space-between;gap:16px;box-shadow:0 2px 8px rgba(0,0,0,0.03);">
            <div>
              <div style="font-size:14px;font-weight:700;color:#0f172a;display:flex;align-items:center;gap:8px;">
                <svg class="i" style="width:18px;height:18px;color:#4f46e5;" aria-hidden="true"><use href="#dashboard"/></svg>
                <span>Autostart App at Startup</span>
              </div>
              <p class="muted" style="margin:4px 0 0 0;font-size:12px;line-height:1.4;">
                Automatically open the VS Database desktop window when you log into Windows.
              </p>
            </div>
            <div style="flex-shrink:0;">
              <label class="vs-glass-switch" id="sw-app-autostart-label" title="Toggle Desktop App autostart" style="display:inline-flex;align-items:center;cursor:pointer;position:relative;">
                <input type="checkbox" id="toggle-app-autostart" role="switch" aria-label="Autostart App at startup" style="position:absolute;opacity:0;pointer-events:none;" ${settings.app_autostart ? 'checked' : ''}>
                <div class="sw-track" style="width:52px;height:28px;background:${settings.app_autostart ? '#10b981' : '#cbd5e1'};border-radius:14px;position:relative;transition:background 0.25s cubic-bezier(0.4,0,0.2,1);box-shadow:inset 0 2px 4px rgba(0,0,0,0.1);">
                  <div class="sw-knob" style="width:22px;height:22px;background:#ffffff;border-radius:50%;position:absolute;top:3px;left:${settings.app_autostart ? '27px' : '3px'};transition:all 0.25s cubic-bezier(0.4,0,0.2,1);box-shadow:0 2px 6px rgba(0,0,0,0.2);display:flex;align-items:center;justify-content:center;">
                    <span class="sw-icon" style="display:flex;align-items:center;justify-content:center;">${settings.app_autostart ? '<svg viewBox="0 0 24 24" style="width:12px;height:12px;stroke:#10b981;fill:none;stroke-width:2.5;"><path d="M5 13l4 4L19 7"/></svg>' : ''}</span>
                  </div>
                </div>
                <span class="sw-text" style="margin-left:12px;font-size:13px;font-weight:700;color:${settings.app_autostart ? '#059669' : '#64748b'};min-width:40px;">${settings.app_autostart ? 'Yes' : 'No'}</span>
              </label>
            </div>
          </div>

          ${isClient ? `
          <!-- Card B (Client Mode): Auto-Connect on Windows Boot (Silent Background Agent) -->
          <div style="background:#fff;border:1px solid rgba(226,232,240,0.9);border-radius:14px;padding:16px 18px;display:flex;align-items:center;justify-content:space-between;gap:16px;box-shadow:0 2px 8px rgba(0,0,0,0.03);">
            <div>
              <div style="font-size:14px;font-weight:700;color:#0f172a;display:flex;align-items:center;gap:8px;">
                <svg class="i" style="width:18px;height:18px;color:#0ea5e9;" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.55a11 11 0 0 1 14.08 0"/><path d="M1.42 9a16 16 0 0 1 21.16 0"/><path d="M8.53 16.11a6 6 0 0 1 6.95 0"/><line x1="12" y1="20" x2="12.01" y2="20"/></svg>
                <span>Auto-Connect on Windows Boot (Silent Background Agent)</span>
              </div>
              <p class="muted" style="margin:4px 0 0 0;font-size:12px;line-height:1.4;">
                Ultra-low-RAM background daemon (~15-25 MB RAM) keeps this Client linked to Host for instant zero-delay connection.
              </p>
            </div>
            <div style="flex-shrink:0;">
              <label class="vs-glass-switch" id="sw-client-agent-autostart-label" title="Toggle Silent Background Agent autostart" style="display:inline-flex;align-items:center;cursor:pointer;position:relative;">
                <input type="checkbox" id="toggle-client-agent-autostart" role="switch" aria-label="Auto-Connect on Windows Boot (Silent Background Agent)" style="position:absolute;opacity:0;pointer-events:none;">
                <div class="sw-track" style="width:52px;height:28px;background:#cbd5e1;border-radius:14px;position:relative;transition:background 0.25s cubic-bezier(0.4,0,0.2,1);box-shadow:inset 0 2px 4px rgba(0,0,0,0.1);">
                  <div class="sw-knob" style="width:22px;height:22px;background:#ffffff;border-radius:50%;position:absolute;top:3px;left:3px;transition:all 0.25s cubic-bezier(0.4,0,0.2,1);box-shadow:0 2px 6px rgba(0,0,0,0.2);display:flex;align-items:center;justify-content:center;">
                    <span class="sw-icon" style="display:flex;align-items:center;justify-content:center;"></span>
                  </div>
                </div>
                <span class="sw-text" style="margin-left:12px;font-size:13px;font-weight:700;color:#64748b;min-width:40px;">No</span>
              </label>
            </div>
          </div>
          ` : `
          <!-- Card B (Host Mode): Windows Auto-Start & Background Server -->
          <div style="background:#fff;border:1px solid rgba(226,232,240,0.9);border-radius:14px;padding:16px 18px;display:flex;align-items:center;justify-content:space-between;gap:16px;box-shadow:0 2px 8px rgba(0,0,0,0.03);">
            <div>
              <div style="font-size:14px;font-weight:700;color:#0f172a;display:flex;align-items:center;gap:8px;">
                <svg class="i" style="width:18px;height:18px;color:#10b981;" aria-hidden="true"><use href="#check"/></svg>
                <span>Auto-Start Server on Windows Boot (Silent Background Service)</span>
                <span id="pill-server-autostart-status" class="badge active" style="font-size:11px;padding:3px 9px;border-radius:99px;font-weight:700;background:${settings.server_autostart ? 'rgba(31,207,147,0.15)' : 'rgba(100,116,139,0.15)'};color:${settings.server_autostart ? '#059669' : '#64748b'};border:1px solid ${settings.server_autostart ? 'rgba(31,207,147,0.4)' : 'rgba(100,116,139,0.3)'};">
                  ${settings.server_autostart ? 'Active at Windows Logon' : 'Disabled'}
                </span>
              </div>
              <p class="muted" style="margin:4px 0 0 0;font-size:12px;line-height:1.4;">
                Starts the authoritative server silently when Windows starts. When you launch VS Database, it connects instantly in &lt;1ms without starting a new server process.
              </p>
            </div>
            <div style="flex-shrink:0;">
              <label class="vs-glass-switch" id="sw-server-autostart-label" title="Toggle Windows Server Auto-Start" style="display:inline-flex;align-items:center;cursor:pointer;position:relative;">
                <input type="checkbox" id="toggle-server-autostart" role="switch" aria-label="Auto-Start Server on Windows Boot" style="position:absolute;opacity:0;pointer-events:none;" ${settings.server_autostart ? 'checked' : ''}>
                <div class="sw-track" style="width:52px;height:28px;background:${settings.server_autostart ? '#10b981' : '#cbd5e1'};border-radius:14px;position:relative;transition:background 0.25s cubic-bezier(0.4,0,0.2,1);box-shadow:inset 0 2px 4px rgba(0,0,0,0.1);">
                  <div class="sw-knob" style="width:22px;height:22px;background:#ffffff;border-radius:50%;position:absolute;top:3px;left:${settings.server_autostart ? '27px' : '3px'};transition:all 0.25s cubic-bezier(0.4,0,0.2,1);box-shadow:0 2px 6px rgba(0,0,0,0.2);display:flex;align-items:center;justify-content:center;">
                    <span class="sw-icon" style="font-size:11px;line-height:1;color:${settings.server_autostart ? '#10b981' : '#94a3b8'};font-weight:900;">${settings.server_autostart ? '✓' : ''}</span>
                  </div>
                </div>
                <span class="sw-text" style="margin-left:12px;font-size:13px;font-weight:700;color:${settings.server_autostart ? '#059669' : '#64748b'};min-width:40px;">${settings.server_autostart ? 'Yes' : 'No'}</span>
              </label>
            </div>
          </div>
          `}
        </div>
      </div>

      <div class="row" style="margin-top:16px;">
        <button class="btn p" id="save-settings" style="min-height:46px;font-size:14px;padding:0 26px;">
          <svg class="i" aria-hidden="true"><use href="#check"/></svg>
          <span>Save & Provision Workspace</span>
        </button>
      </div>
      <div id="result" style="margin-top:14px;"></div>
    </div>
  `;

  // UI Interactive Handlers
  const modeInput = document.getElementById('google-drive-mode');
  const driveBaseWrap = document.getElementById('drive-base-wrapper');
  const driveRootNameWrap = document.getElementById('drive-root-name-wrapper');
  const officeNameWrap = document.getElementById('office-folder-name-wrapper');
  const clientNameWrap = document.getElementById('client-folder-name-wrapper');
  const previewBox = document.getElementById('setup-hierarchy-preview');

  function updateModeUI(mode) {
    modeInput.value = mode;
    document.querySelectorAll('.drive-mode-card').forEach(card => {
      const isSel = card.getAttribute('data-mode') === mode;
      card.style.borderColor = isSel ? '#4f46e5' : 'rgba(226,232,240,0.8)';
      card.style.background = isSel ? 'rgba(238,242,255,0.7)' : '#fff';
    });

    const val = (id) => {
      const el = document.getElementById(id);
      return (el && typeof el.value === 'string') ? el.value.trim() : '';
    };

    const oName = val('office-folder-name') || 'Office';
    const cName = val('client-folder-name') || 'Client';
    const dName = val('drive-root-name') || 'VS Database';
    const locPath = val('local') || 'D:\\Code Trial';
    const drvPath = val('drive-path') || val('drive') || 'G:\\My Drive\\VS Database';

    if (mode === 'backup_and_client') {
      driveBaseWrap.style.display = 'block';
      driveRootNameWrap.style.display = 'block';
      officeNameWrap.style.display = 'block';
      clientNameWrap.style.display = 'block';
      previewBox.innerHTML = `<strong>Active Structure Preview (Backup And Client):</strong><br>
├── Local Storage [<code>${escapeHtml(locPath)}</code>]<br>
│   ├── ${escapeHtml(oName)}/ (Internal Office Files)<br>
│   └── Client Access Links/ (Document Access Passes)<br>
└── Google Drive [<code>${escapeHtml(drvPath)}</code>]<br>
    ├── ${escapeHtml(oName)}/ (Synced Office Files & Backups)<br>
    └── ${escapeHtml(cName)}/ (Read-Only Shared Client Portals [Google Drive API])`;
    } else if (mode === 'only_client') {
      driveBaseWrap.style.display = 'block';
      driveRootNameWrap.style.display = 'block';
      officeNameWrap.style.display = 'none';
      clientNameWrap.style.display = 'block';
      previewBox.innerHTML = `<strong>Active Structure Preview (Only Client):</strong><br>
├── Local Storage [<code>${escapeHtml(locPath)}</code>]<br>
│   ├── ${escapeHtml(oName)}/ (Internal Office Files & Backups)<br>
│   └── Client Access Links/<br>
└── Google Drive [<code>${escapeHtml(drvPath)}</code>]<br>
    └── ${escapeHtml(cName)}/ (Read-Only Shared Client Portals [Google Drive API])`;
    } else if (mode === 'only_backup') {
      driveBaseWrap.style.display = 'block';
      driveRootNameWrap.style.display = 'block';
      officeNameWrap.style.display = 'block';
      clientNameWrap.style.display = 'none';
      previewBox.innerHTML = `<strong>Active Structure Preview (Only Backup):</strong><br>
├── Local Storage [<code>${escapeHtml(locPath)}</code>]<br>
│   └── ${escapeHtml(oName)}/ (Internal Office Files)<br>
└── Google Drive [<code>${escapeHtml(drvPath)}</code>]<br>
    └── ${escapeHtml(oName)}/Backups/ (Encrypted Cloud Backups)`;
    } else {
      driveBaseWrap.style.display = 'none';
      driveRootNameWrap.style.display = 'none';
      officeNameWrap.style.display = 'block';
      clientNameWrap.style.display = 'none';
      previewBox.innerHTML = `<strong>Active Structure Preview (Disable Google Drive):</strong><br>
└── Local Storage Only [<code>${escapeHtml(locPath)}</code>]<br>
    ├── ${escapeHtml(oName)}/ (All internal office files)<br>
    ├── Backups/<br>
    └── Client Access Links/`;
    }
  }

  document.querySelectorAll('.drive-mode-card').forEach(card => {
    card.onclick = () => updateModeUI(card.getAttribute('data-mode'));
  });

  ['local', 'drive-path', 'drive', 'office-folder-name', 'client-folder-name', 'drive-root-name'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.oninput = () => updateModeUI(modeInput.value);
  });

  updateModeUI(curMode);

  // Save Settings & Provision Handler
  document.getElementById('save-settings').onclick = async () => {
    const resEl = document.getElementById('result');
    const getVal = (id) => {
      const el = document.getElementById(id);
      return (el && typeof el.value === 'string') ? el.value.trim() : '';
    };

    try {
      const payload = {
        local_root: getVal('local') || 'D:\\Code Trial',
        drive_root: getVal('drive-path') || getVal('drive') || 'G:\\My Drive\\VS Database',
        office_folder_name: getVal('office-folder-name') || 'Office',
        client_folder_name: getVal('client-folder-name') || 'Client',
        google_portal_root_name: getVal('drive-root-name') || 'VS Database',
        google_drive_mode: modeInput.value,
        firm_name: getVal('firm-name') || 'Vimal Sikhwal',
        firm_title: getVal('firm-title') || 'Tax Practitioner',
        firm_city: getVal('firm-city') || 'Jodhpur',
        firm_phone: getVal('firm-phone') || '+91 9460222319',
        firm_upi_id: getVal('firm-upi') || '8104888850@ybl',
      };

      const pb = (typeof showGlassProgressBar === 'function')
        ? showGlassProgressBar({ title: 'Configuring Storage & Provisioning', subtitle: 'Setting up directories and passes...' })
        : null;
      if (pb) pb.simulate(1000);

      if (sessionStorage.getItem('vs-settings-unlock-token')) {
        payload.unlock_token = sessionStorage.getItem('vs-settings-unlock-token');
      }
      settings = await api('/api/settings', {
        method: 'POST',
        body: JSON.stringify(payload)
      });

      if (pb) await pb.finish('Storage Provisioned Successfully');
      if (typeof playCompletionChime === 'function') playCompletionChime();

      resEl.innerHTML = message(`Settings saved & workspace successfully provisioned under mode '${payload.google_drive_mode}'.`);
    } catch (e) {
      resEl.innerHTML = message(e.message, true);
    }
  };

  // Software Update Event Handlers
  const btnCheckUpdates = document.getElementById('btn-check-updates');
  const btnApplyUpdate = document.getElementById('btn-apply-update');
  const btnSnoozeUpdate = document.getElementById('btn-snooze-update');
  const updateMsg = document.getElementById('update-status-msg');
  const commitBadge = document.getElementById('system-commit-badge');

  if (btnCheckUpdates) {
    btnCheckUpdates.onclick = async () => {
      btnCheckUpdates.disabled = true;
      btnCheckUpdates.textContent = 'Checking GitHub...';
      updateMsg.style.display = 'block';
      updateMsg.innerHTML = '<span style="color:#64748b;">Connecting to GitHub repository and checking latest release...</span>';
      try {
        const curVer = window.APP_VERSION || '2.3.0';
        const res = await api(`/api/system/check-updates?version=${encodeURIComponent(curVer)}`);
        window.__vsUpdateData = res;
        if (res.current_version) commitBadge.textContent = `[v${res.current_version}]`;
        if (res.update_available) {
          updateMsg.innerHTML = `<span style="color:#16a34a;font-weight:700;display:inline-flex;align-items:center;gap:6px;"><svg class="i" style="width:14px;height:14px;stroke:#16a34a;"><use href="#check"/></svg>New version available (v${res.latest_version})! Click "Update Now" to install or "Later" to postpone.</span>`;
          btnApplyUpdate.style.display = 'inline-flex';
          if (btnSnoozeUpdate) btnSnoozeUpdate.style.display = 'inline-flex';
          showUpdateAvailableModal(res);
        } else {
          updateMsg.innerHTML = `<span style="color:#2563eb;font-weight:600;display:inline-flex;align-items:center;gap:6px;"><svg class="i" style="width:14px;height:14px;stroke:#2563eb;"><use href="#check"/></svg>Your VS Database software is completely up-to-date (v${res.current_version || curVer}).</span>`;
          btnApplyUpdate.style.display = 'none';
          if (btnSnoozeUpdate) btnSnoozeUpdate.style.display = 'none';
        }
      } catch (err) {
        updateMsg.innerHTML = `<span style="color:#dc2626;">Error checking updates: ${escapeHtml(err.message)}</span>`;
      } finally {
        btnCheckUpdates.disabled = false;
        btnCheckUpdates.innerHTML = '<svg class="i" style="width:14px;height:14px;margin-right:6px;"><use href="#search"/></svg>Check for Updates';
      }
    };
  }

  if (btnSnoozeUpdate) {
    btnSnoozeUpdate.onclick = () => {
      const uData = window.__vsUpdateData || {};
      if (uData.latest_version) {
        try {
          sessionStorage.setItem('vs_update_snooze_' + uData.latest_version, 'true');
        } catch (_) {}
      }
      btnApplyUpdate.style.display = 'none';
      btnSnoozeUpdate.style.display = 'none';
      updateMsg.innerHTML = '<span style="color:#64748b;font-size:12px;">Update postponed for this session. You can check again or update anytime.</span>';
    };
  }

  if (btnApplyUpdate) {
    btnApplyUpdate.onclick = () => {
      const uData = window.__vsUpdateData || { update_available: true };
      showUpdateAvailableModal(uData);
    };
  }

  // Windows Desktop App Autostart Toggle Handler
  const appAutostartToggle = document.getElementById('toggle-app-autostart');
  const appAutostartLabel = document.getElementById('sw-app-autostart-label');
  if (appAutostartToggle) {
    const updateSwitchUI = (checked) => {
      appAutostartToggle.checked = checked;
      const track = appAutostartLabel?.querySelector('.sw-track');
      const knob = appAutostartLabel?.querySelector('.sw-knob');
      const icon = appAutostartLabel?.querySelector('.sw-icon');
      const text = appAutostartLabel?.querySelector('.sw-text');
      if (track) track.style.background = checked ? '#10b981' : '#cbd5e1';
      if (knob) knob.style.left = checked ? '27px' : '3px';
      if (icon) {
        icon.innerHTML = checked ? '<svg viewBox="0 0 24 24" style="width:12px;height:12px;stroke:#10b981;fill:none;stroke-width:2.5;"><path d="M5 13l4 4L19 7"/></svg>' : '';
      }
      if (text) {
        text.textContent = checked ? 'Yes' : 'No';
        text.style.color = checked ? '#059669' : '#64748b';
      }
    };

    api('/api/system/autostart').then(res => {
      if (res && typeof res.app_autostart === 'boolean') {
        updateSwitchUI(res.app_autostart);
      }
    }).catch(() => {});

    if (appAutostartLabel) {
      appAutostartLabel.onclick = async (e) => {
        e.preventDefault();
        let isClient = false;
        try {
          if (window.TauriBridge && typeof window.TauriBridge.isClientMode === 'function') {
            isClient = await window.TauriBridge.isClientMode();
          }
        } catch (_) {}
        if (isClient || (currentUser && currentUser.role !== 'host')) {
          if (typeof showGlassToast === 'function') {
            showGlassToast('Host manages central server autostart. Use Client Agent toggle below.', 'info');
          } else if (typeof toast === 'function') {
            toast('Host manages central server autostart. Use Client Agent toggle below.');
          }
          return;
        }

        const newChecked = !appAutostartToggle.checked;
        updateSwitchUI(newChecked);

        try {
          const resp = await api('/api/system/autostart', {
            method: 'POST',
            body: JSON.stringify({ app_autostart: newChecked })
          });
          if (resp && resp.ok) {
            updateSwitchUI(!!resp.app_autostart);
            const msg = resp.message || (newChecked ? 'Desktop App autostart enabled' : 'Desktop App autostart disabled');
            if (typeof showGlassToast === 'function') {
              showGlassToast(msg, 'success');
            } else if (typeof toast === 'function') {
              toast(msg);
            }
          } else {
            throw new Error((resp && resp.error) || 'Failed to update autostart setting');
          }
        } catch (err) {
          updateSwitchUI(!newChecked);
          const errMsg = err.message || 'Error updating autostart';
          if (typeof showGlassToast === 'function') {
            showGlassToast(errMsg, 'error');
          } else if (typeof toast === 'function') {
            toast(errMsg, true);
          }
        }
      };
    }
  }

  // Windows Host Server Silent Autostart Toggle Handler
  const serverAutostartToggle = document.getElementById('toggle-server-autostart');
  const serverAutostartLabel = document.getElementById('sw-server-autostart-label');
  const serverAutostartPill = document.getElementById('pill-server-autostart-status');

  if (serverAutostartToggle) {
    const updateServerSwitchUI = (checked) => {
      serverAutostartToggle.checked = checked;
      const track = serverAutostartLabel?.querySelector('.sw-track');
      const knob = serverAutostartLabel?.querySelector('.sw-knob');
      const icon = serverAutostartLabel?.querySelector('.sw-icon');
      const text = serverAutostartLabel?.querySelector('.sw-text');
      if (track) track.style.background = checked ? '#10b981' : '#cbd5e1';
      if (knob) knob.style.left = checked ? '27px' : '3px';
      if (icon) {
        icon.textContent = checked ? '✓' : '';
        icon.style.color = checked ? '#10b981' : '#94a3b8';
      }
      if (text) {
        text.textContent = checked ? 'Yes' : 'No';
        text.style.color = checked ? '#059669' : '#64748b';
      }
      if (serverAutostartPill) {
        serverAutostartPill.textContent = checked ? 'Active at Windows Logon' : 'Disabled';
        serverAutostartPill.style.background = checked ? 'rgba(31,207,147,0.15)' : 'rgba(100,116,139,0.15)';
        serverAutostartPill.style.color = checked ? '#059669' : '#64748b';
        serverAutostartPill.style.borderColor = checked ? 'rgba(31,207,147,0.4)' : 'rgba(100,116,139,0.3)';
      }
    };

    const queryHostAutostart = async () => {
      try {
        if (window.TauriBridge && typeof window.TauriBridge.isAutostartEnabled === 'function') {
          const enabled = await window.TauriBridge.isAutostartEnabled();
          updateServerSwitchUI(!!enabled);
          return;
        }
      } catch (_) {}
      api('/api/system/autostart').then(res => {
        if (res && typeof res.enabled === 'boolean') {
          updateServerSwitchUI(res.enabled);
        } else if (res && typeof res.server_autostart === 'boolean') {
          updateServerSwitchUI(res.server_autostart);
        }
      }).catch(() => {});
    };
    queryHostAutostart();

    if (serverAutostartLabel) {
      serverAutostartLabel.onclick = async (e) => {
        e.preventDefault();
        let isClient = false;
        try {
          if (window.TauriBridge && typeof window.TauriBridge.isClientMode === 'function') {
            isClient = await window.TauriBridge.isClientMode();
          }
        } catch (_) {}
        if (isClient || (currentUser && currentUser.role !== 'host')) {
          alert('This option is available only on the Host machine.');
          return;
        }

        const newChecked = !serverAutostartToggle.checked;
        updateServerSwitchUI(newChecked);

        try {
          let success = false;
          let msg = '';
          if (window.TauriBridge && (newChecked ? typeof window.TauriBridge.enableAutostartServer === 'function' : typeof window.TauriBridge.disableAutostartServer === 'function')) {
            try {
              if (newChecked) {
                await window.TauriBridge.enableAutostartServer();
              } else {
                await window.TauriBridge.disableAutostartServer();
              }
              success = true;
            } catch (bridgeErr) {
              console.warn('[Autostart] TauriBridge fallback to API:', bridgeErr);
            }
          }

          const resp = await api('/api/system/autostart', {
            method: 'POST',
            body: JSON.stringify({ enabled: newChecked })
          });

          if (resp && resp.ok) {
            success = true;
            msg = resp.message || (newChecked ? 'Host Server silent auto-start enabled' : 'Host Server auto-start disabled');
          } else if (!success) {
            throw new Error((resp && resp.error) || 'Failed to update server autostart setting');
          }

          if (typeof showGlassToast === 'function') {
            showGlassToast(msg || (newChecked ? 'Host Server auto-start enabled' : 'Host Server auto-start disabled'), 'success');
          } else if (typeof toast === 'function') {
            toast(msg || (newChecked ? 'Host Server auto-start enabled' : 'Host Server auto-start disabled'));
          }
        } catch (err) {
          updateServerSwitchUI(!newChecked);
          const errMsg = err.message || 'Error updating autostart';
          if (typeof showGlassToast === 'function') {
            showGlassToast(errMsg, 'error');
          } else if (typeof toast === 'function') {
            toast(errMsg, true);
          }
        }
      };
    }
  }

  // Client Background Agent Autostart Toggle Handler
  const clientAgentToggle = document.getElementById('toggle-client-agent-autostart');
  const clientAgentLabel = document.getElementById('sw-client-agent-autostart-label');
  if (clientAgentToggle && clientAgentLabel) {
    const checkSvg = '<svg viewBox="0 0 24 24" style="width:12px;height:12px;stroke:#10b981;fill:none;stroke-width:2.5;"><path d="M5 13l4 4L19 7"/></svg>';
    const updateClientSwitchUI = (checked) => {
      clientAgentToggle.checked = checked;
      const track = clientAgentLabel.querySelector('.sw-track');
      const knob = clientAgentLabel.querySelector('.sw-knob');
      const icon = clientAgentLabel.querySelector('.sw-icon');
      const text = clientAgentLabel.querySelector('.sw-text');
      if (track) track.style.background = checked ? '#10b981' : '#cbd5e1';
      if (knob) knob.style.left = checked ? '27px' : '3px';
      if (icon) icon.innerHTML = checked ? checkSvg : '';
      if (text) {
        text.textContent = checked ? 'Yes' : 'No';
        text.style.color = checked ? '#059669' : '#64748b';
      }
    };

    if (window.TauriBridge && typeof window.TauriBridge.getClientAutostartStatus === 'function') {
      window.TauriBridge.getClientAutostartStatus().then(active => {
        updateClientSwitchUI(!!active);
      }).catch(() => {});
    }

    clientAgentLabel.onclick = async (e) => {
      e.preventDefault();
      const newChecked = !clientAgentToggle.checked;
      updateClientSwitchUI(newChecked);

      try {
        let ok = false;
        if (window.TauriBridge && typeof window.TauriBridge.setClientAutostart === 'function') {
          const res = await window.TauriBridge.setClientAutostart(newChecked);
          ok = !!(res && (res.ok || res.autostart !== undefined));
        } else {
          const resp = await api('/api/client/autostart', {
            method: 'POST',
            body: JSON.stringify({ autostart: newChecked })
          });
          ok = !!(resp && resp.ok);
        }

        const msg = newChecked
          ? 'Silent background agent enabled for automatic Windows startup'
          : 'Silent background agent autostart disabled';

        if (typeof showGlassToast === 'function') {
          showGlassToast(msg, 'success');
        } else if (typeof toast === 'function') {
          toast(msg);
        }
      } catch (err) {
        updateClientSwitchUI(!newChecked);
        const errMsg = err.message || 'Error updating client agent autostart';
        if (typeof showGlassToast === 'function') {
          showGlassToast(errMsg, 'error');
        } else if (typeof toast === 'function') {
          toast(errMsg, true);
        }
      }
    };
  }

  // Clean Fresh Start Handler
  const handleBrowseFolder = async (targetInputId) => {
    try {
      if (window.TauriBridge && typeof window.TauriBridge.openFileDialog === 'function') {
        const selected = await window.TauriBridge.openFileDialog({ directory: true });
        if (selected) {
          const inputEl = document.querySelector('#' + targetInputId);
          if (inputEl) {
            inputEl.value = Array.isArray(selected) ? selected[0] : selected;
            inputEl.dispatchEvent(new Event('input', { bubbles: true }));
          }
          return;
        }
      }
      const res = await api('/api/system/browse-folder', { method: 'POST', body: JSON.stringify({ title: 'Select Storage Folder' }) });
      if (res && res.path) {
        const inputEl = document.querySelector('#' + targetInputId);
        if (inputEl) {
          inputEl.value = res.path;
          inputEl.dispatchEvent(new Event('input', { bubbles: true }));
        }
      }
    } catch (err) {
      console.warn('Browse folder failed:', err);
      showNativeToast('Could not open folder picker: ' + (err.message || 'Cancelled'), 'error');
    }
  };

  document.querySelector('#btn-browse-local')?.addEventListener('click', () => handleBrowseFolder('local'));
  document.querySelector('#btn-browse-drive')?.addEventListener('click', () => handleBrowseFolder('drive-path'));

  document.getElementById('btn-fresh-start').onclick = () => {
    if (typeof showFreshStartModal === 'function') {
      showFreshStartModal();
    } else {
      if (confirm('Are you sure you want to perform a Fresh Start Wipe? This will clear all client records, passes, and temporary cache.')) {
        api('/api/setup/fresh-start', { method: 'POST', body: '{}' })
          .then(r => {
            alert(r.message || 'Fresh start completed.');
            setup(targetEl);
          })
          .catch(e => alert(e.message));
      }
    }
  };

  // Handle staff settings lockdown
  if (isLockedStaff) {
    targetEl.querySelectorAll('input:not(#btn-request-settings-unlock), select, textarea, button.primary, #btn-fresh-start').forEach(el => {
      if (el.id !== 'btn-request-settings-unlock') {
        el.disabled = true;
        el.style.opacity = '0.65';
        el.style.cursor = 'not-allowed';
      }
    });
  }

  document.querySelector('#btn-request-settings-unlock')?.addEventListener('click', async () => {
    const enteredPin = prompt('Enter the 6-digit Settings Unlock PIN generated by Host PC:');
    if (!enteredPin || enteredPin.trim().length < 6) return;
    try {
      const res = await api('/api/settings/verify-unlock-pin', {
        method: 'POST',
        body: JSON.stringify({ pin: enteredPin.trim() })
      });
      if (res && res.ok && res.unlock_token) {
        sessionStorage.setItem('vs-settings-unlock-token', res.unlock_token);
        alert('✓ Host Authorization Verified! Settings modification unlocked for this session.');
        setup(targetEl);
      } else {
        alert(res.error || 'Invalid or expired Unlock PIN.');
      }
    } catch (err) {
      alert(`Authorization failed: ${err.message}`);
    }
  });
}

async function loadFirmTypes() {
  try {
    firmTypes = await api('/api/firm-types');
  } catch (_) {}
}

function showAddFirmTypeModal(onSuccess) {
  const overlay = document.createElement('div');
  overlay.className = 'ft-modal-overlay';
  overlay.innerHTML = `
    <div class="ft-modal-dialog" style="width:min(440px,94vw);">
      <button class="modal-close" aria-label="Close">×</button>
      <p class="eyebrow">FIRM TYPE SETUP</p>
      <h2>Add New Firm Type</h2>
      <p class="muted">Create a new firm or entity type. It will immediately be available in client dropdowns and folder templates.</p>
      <div style="margin:16px 0;">
        <label for="new-ft-input">Firm Type Name *</label>
        <input id="new-ft-input" placeholder="e.g. Trust, Society" autofocus style="margin-top:6px;width:100%;">
      </div>
      <div id="new-ft-error"></div>
      <div class="actions" style="margin-top:20px;justify-content:flex-end;gap:8px;">
        <button class="secondary" id="cancel-add-ft">Cancel</button>
        <button class="primary" id="confirm-add-ft">Add Firm Type</button>
      </div>
    </div>
  `;
  document.body.appendChild(overlay);
  const close = () => overlay.remove();
  overlay.querySelector('.modal-close').onclick = close;
  overlay.onclick = e => { if (e.target === overlay) close(); };
  overlay.querySelector('#cancel-add-ft').onclick = close;

  const input = overlay.querySelector('#new-ft-input');
  const errDiv = overlay.querySelector('#new-ft-error');
  const submitBtn = overlay.querySelector('#confirm-add-ft');

  const doAdd = async () => {
    const name = input.value.trim();
    if (!name) { errDiv.innerHTML = message('Enter a firm type name.', true); return; }
    try {
      submitBtn.disabled = true;
      submitBtn.textContent = 'Adding…';
      const created = await api('/api/firm-types', { method: 'POST', body: JSON.stringify({ name }) });
      await loadFirmTypes();
      close();
      if (onSuccess) onSuccess(created);
    } catch (e) {
      errDiv.innerHTML = message(e.message, true);
      submitBtn.disabled = false;
      submitBtn.textContent = 'Add Firm Type';
    }
  };

  submitBtn.onclick = doAdd;
  input.onkeydown = e => { if (e.key === 'Enter') doAdd(); };
}

async function showFirmTypeManagementModal() {
  await loadFirmTypes();
  const esc = escapeHtml;
  const overlay = document.createElement('div');
  overlay.className = 'ft-modal-overlay';

  const renderDialog = () => {
    overlay.innerHTML = `
      <div class="ft-modal-dialog">
        <button class="modal-close" aria-label="Close">×</button>
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
          <div>
            <p class="eyebrow">CONFIGURATION</p>
            <h2>Firm Type Management</h2>
          </div>
          <button class="primary btn-sm" id="btn-add-ft-from-mgmt" style="font-size:12px;padding:6px 12px;">+ Add Firm Type</button>
        </div>
        <p class="muted">Manage firm types. Disabling a type hides it from new clients while keeping existing client records and folder templates safe.</p>
        <div style="max-height:55vh;overflow-y:auto;margin-top:14px;">
          <table class="ft-table">
            <thead>
              <tr>
                <th>Firm Type</th>
                <th>Status</th>
                <th>Clients</th>
                <th>Templates</th>
                <th style="text-align:right;">Actions</th>
              </tr>
            </thead>
            <tbody>
              ${firmTypes.map(ft => `
                <tr id="ft-row-${ft.id}">
                  <td>
                    <strong class="ft-name-text">${esc(ft.name)}</strong>
                    <div class="ft-rename-box" style="display:none;align-items:center;gap:6px;margin-top:4px;">
                      <input class="ft-rename-input" value="${esc(ft.name)}" style="padding:4px 8px;font-size:12px;width:150px;">
                      <button class="primary btn-sm ft-rename-save" data-id="${ft.id}">Save</button>
                      <button class="secondary btn-sm ft-rename-cancel" data-id="${ft.id}">Cancel</button>
                    </div>
                  </td>
                  <td>
                    <span class="ft-status-badge ${ft.status}">${ft.status}</span>
                  </td>
                  <td>${ft.client_count || 0}</td>
                  <td>${ft.template_count ? `<span style="color:#19a77b;font-weight:700;">Configured</span>` : `<span class="muted">Default</span>`}</td>
                  <td style="text-align:right;">
                    <div style="display:inline-flex;gap:6px;">
                      <button class="secondary btn-sm ft-action-rename" data-id="${ft.id}">Rename</button>
                      ${ft.status === 'active' 
                        ? `<button class="secondary btn-sm ft-action-toggle" data-id="${ft.id}" data-status="disabled" style="color:#e65100;">Disable</button>` 
                        : `<button class="primary btn-sm ft-action-toggle" data-id="${ft.id}" data-status="active">Enable</button>`}
                      <button class="secondary btn-sm ft-action-delete" data-id="${ft.id}" data-name="${esc(ft.name)}" data-clients="${ft.client_count || 0}" style="color:#b91c1c;">Delete</button>
                    </div>
                  </td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
        <div id="ft-mgmt-msg" style="margin-top:12px;"></div>
        <div class="actions" style="margin-top:18px;justify-content:flex-end;">
          <button class="secondary" id="close-ft-mgmt">Done</button>
        </div>
      </div>
    `;

    overlay.querySelector('.modal-close').onclick = () => overlay.remove();
    overlay.querySelector('#close-ft-mgmt').onclick = () => overlay.remove();
    overlay.querySelector('#btn-add-ft-from-mgmt').onclick = () => {
      showAddFirmTypeModal(async () => {
        await loadFirmTypes();
        renderDialog();
        if (current === 'clients') clientsPage();
      });
    };

    overlay.querySelectorAll('.ft-action-rename').forEach(btn => {
      btn.onclick = () => {
        const id = btn.dataset.id;
        const row = overlay.querySelector(`#ft-row-${id}`);
        row.querySelector('.ft-name-text').style.display = 'none';
        row.querySelector('.ft-rename-box').style.display = 'flex';
      };
    });

    overlay.querySelectorAll('.ft-rename-cancel').forEach(btn => {
      btn.onclick = () => {
        const id = btn.dataset.id;
        const row = overlay.querySelector(`#ft-row-${id}`);
        row.querySelector('.ft-name-text').style.display = 'inline';
        row.querySelector('.ft-rename-box').style.display = 'none';
      };
    });

    overlay.querySelectorAll('.ft-rename-save').forEach(btn => {
      btn.onclick = async () => {
        const id = btn.dataset.id;
        const row = overlay.querySelector(`#ft-row-${id}`);
        const newName = row.querySelector('.ft-rename-input').value.trim();
        const msgDiv = overlay.querySelector('#ft-mgmt-msg');
        if (!newName) { msgDiv.innerHTML = message('Firm type name cannot be empty.', true); return; }
        try {
          btn.disabled = true;
          await api('/api/firm-types/update', { method: 'POST', body: JSON.stringify({ id: parseInt(id), name: newName }) });
          await loadFirmTypes();
          clients = await api('/api/clients');
          renderDialog();
          if (current === 'clients') clientsPage();
        } catch (e) {
          msgDiv.innerHTML = message(e.message, true);
          btn.disabled = false;
        }
      };
    });

    overlay.querySelectorAll('.ft-action-toggle').forEach(btn => {
      btn.onclick = async () => {
        const id = btn.dataset.id;
        const newStatus = btn.dataset.status;
        const msgDiv = overlay.querySelector('#ft-mgmt-msg');
        try {
          btn.disabled = true;
          await api('/api/firm-types/update', { method: 'POST', body: JSON.stringify({ id: parseInt(id), status: newStatus }) });
          await loadFirmTypes();
          renderDialog();
          if (current === 'clients') clientsPage();
        } catch (e) {
          msgDiv.innerHTML = message(e.message, true);
          btn.disabled = false;
        }
      };
    });

    overlay.querySelectorAll('.ft-action-delete').forEach(btn => {
      btn.onclick = async () => {
        const id = parseInt(btn.dataset.id);
        const ftName = btn.dataset.name;
        const clientCount = parseInt(btn.dataset.clients || '0');
        const msgDiv = overlay.querySelector('#ft-mgmt-msg');

        if (firmTypes.length <= 1) {
          msgDiv.innerHTML = message('Cannot delete the only available firm type.', true);
          return;
        }

        let reassignTo = '';
        if (clientCount > 0) {
          const otherTypes = firmTypes.filter(f => f.id !== id);
          const optionsText = otherTypes.map((f, i) => `${i + 1}. ${f.name}`).join('\n');
          const promptMsg = `There are ${clientCount} client(s) currently assigned to '${ftName}'.\n\nTo delete this firm type, please choose which firm type to reassign them to:\n\n${optionsText}\n\nEnter the number or name of the new firm type:`;
          const inputChoice = window.prompt(promptMsg);
          if (!inputChoice || !inputChoice.trim()) return;
          const trimmed = inputChoice.trim();
          const numIdx = parseInt(trimmed);
          if (!isNaN(numIdx) && numIdx >= 1 && numIdx <= otherTypes.length) {
            reassignTo = otherTypes[numIdx - 1].name;
          } else {
            const match = otherTypes.find(f => f.name.toLowerCase() === trimmed.toLowerCase());
            if (match) {
              reassignTo = match.name;
            } else {
              msgDiv.innerHTML = message(`Invalid selection '${trimmed}'. Please select a valid firm type.`, true);
              return;
            }
          }
        } else {
          if (!window.confirm(`Are you sure you want to delete firm type '${ftName}'?`)) return;
        }

        try {
          btn.disabled = true;
          await api('/api/firm-types/delete', {
            method: 'POST',
            body: JSON.stringify({ id, reassign_to: reassignTo })
          });
          await loadFirmTypes();
          clients = await api('/api/clients');
          renderDialog();
          if (current === 'clients') clientsPage();
          if (current === 'folders' && typeof folders === 'function') folders();
          if (current === 'dashboard' && typeof dashboard === 'function') dashboard();
        } catch (err) {
          msgDiv.innerHTML = message(err.message, true);
          btn.disabled = false;
        }
      };
    });
  };

  renderDialog();
  overlay.onclick = e => { if (e.target === overlay) overlay.remove(); };
  document.body.appendChild(overlay);
}

function promptNewFirmTypesImport(newFirmTypes, onConfirm, onCancel) {
  const esc = escapeHtml;
  const overlay = document.createElement('div');
  overlay.className = 'ft-modal-overlay';
  overlay.innerHTML = `
    <div class="ft-modal-dialog" style="width:min(480px,94vw);">
      <button class="modal-close" aria-label="Close">×</button>
      <p class="eyebrow">IMPORT VERIFICATION</p>
      <h2>New Firm Type${newFirmTypes.length > 1 ? 's' : ''} Detected</h2>
      <p class="muted">The import file contains ${newFirmTypes.length} firm type(s) not currently registered in the database:</p>
      <div style="margin:14px 0;padding:12px;background:#fef9c3;border:1px solid #fde047;border-radius:10px;">
        <p style="margin:0;font-size:13px;font-weight:700;color:#854d0e;">
          ${newFirmTypes.map(esc).join(', ')}
        </p>
      </div>
      <p style="font-size:13px;color:var(--text);">
        Would you like to automatically create and register ${newFirmTypes.length > 1 ? 'these firm types' : 'this firm type'} and continue the import?
      </p>
      <div class="actions" style="margin-top:20px;justify-content:flex-end;gap:8px;">
        <button class="secondary" id="cancel-ft-import">Cancel Import</button>
        <button class="primary" id="confirm-ft-import">${newFirmTypes.length > 1 ? 'Create All & Continue' : 'Create & Continue'}</button>
      </div>
    </div>
  `;
  document.body.appendChild(overlay);
  const close = () => { overlay.remove(); if (onCancel) onCancel(); };
  overlay.querySelector('.modal-close').onclick = close;
  overlay.onclick = e => { if (e.target === overlay) close(); };
  overlay.querySelector('#cancel-ft-import').onclick = close;
  overlay.querySelector('#confirm-ft-import').onclick = () => {
    overlay.remove();
    if (onConfirm) onConfirm();
  };
}

function clientsPage() {
  const activeFirmTypes = firmTypes.filter(ft => ft.status === 'active');
  content.innerHTML = `
    <!-- Top Actions Toolbar -->
    <div class="row" style="margin-bottom:16px;">
      <label class="field" style="flex:1;min-width:240px;">
        <svg class="i" aria-hidden="true"><use href="#search"/></svg>
        <input type="text" id="clients-table-filter" placeholder="Search by name, file no., mobile, firm type or group" aria-label="Search clients">
      </label>
      <input id="client-file" type="file" accept=".csv,.xlsx" multiple style="display:none;">
      <button class="btn" id="btn-export-excel" title="Export all client records to Excel spreadsheet (.xlsx)"><svg class="i" aria-hidden="true"><use href="#dl"/></svg>Export</button>
      <button class="btn" id="btn-trigger-import" title="Import clients from CSV or Excel"><svg class="i" aria-hidden="true"><use href="#upload"/></svg>Import</button>
      <button class="btn" id="btn-download-sample-excel" title="Download formatted Sample Clients Import template spreadsheet (.xlsx)"><svg class="i" aria-hidden="true"><use href="#dl"/></svg>Sample Excel</button>
      <button class="primary" id="import" style="display:none;">Import</button>
      <button class="btn p" id="btn-toggle-add-client"><svg class="i" aria-hidden="true"><use href="#plus"/></svg>Add client</button>
      <button class="btn" id="btn-open-ft-mgmt"><svg class="i" aria-hidden="true"><use href="#setup"/></svg>Firm types</button>
      <a class="secondary" href="/api/template.csv" style="display:none;" id="btn-download-template">Download CSV template</a>
      <a class="secondary" href="/api/clients/export?format=csv" download="VS_Database_Clients.csv" id="btn-export-csv" style="display:none;">Export CSV</a>
    </div>
    <div id="import-result"></div>

    <!-- Collapsible Add Client Card -->
    <section class="glass card" id="add-client-panel" style="display:none;margin-bottom:16px;">
      <div class="row" style="margin-bottom:14px;">
        <h2 style="margin:0;"><svg class="i" aria-hidden="true"><use href="#plus"/></svg>Add client manually</h2>
        <span class="sp"></span>
        <button class="btn ib" id="btn-close-add-client" title="Close" aria-label="Close add client"><svg class="i"><use href="#close"/></svg></button>
      </div>
      <div style="display:grid;grid-template-columns:repeat(auto-fit, minmax(200px, 1fr));gap:14px;">
        <div><label>Practive File No. (optional)</label><input id="manual-file-no" placeholder="V-0001"></div>
        <div><label>Client name *</label><input id="manual-name" placeholder="XYZ Traders" required></div>
        <div>
          <label>Mobile *</label>
          <div class="vs-phone-group">
            <div class="vs-phone-prefix">
              <select id="manual-mobile-cc" class="vs-phone-select" aria-label="Country Code">
                <option value="+91" selected>+91</option>
                <option value="+1">+1</option>
                <option value="+44">+44</option>
                <option value="+971">+971</option>
                <option value="+61">+61</option>
                <option value="+65">+65</option>
              </select>
              <svg class="vs-phone-chevron" viewBox="0 0 24 24"><path d="M6 9l6 6 6-6"/></svg>
            </div>
            <input id="manual-mobile" class="vs-phone-input" type="tel" maxlength="10" placeholder="10-digit number" required>
          </div>
        </div>
        <div>
          <label>Firm Type *</label>
          <select id="manual-type" required>
            <option value="">Select Firm Type...</option>
            ${activeFirmTypes.map(ft => `<option value="${escapeHtml(ft.name)}">${escapeHtml(ft.name)}</option>`).join('')}
            <option value="__add_new__">+ Add New Firm Type</option>
          </select>
        </div>
        <div><label>Group</label><input id="manual-group" placeholder="Default"></div>
        <div><label>Status</label><select id="manual-status"><option>Active</option><option>Inactive</option></select></div>
      </div>
      <div class="row" style="margin-top:16px;justify-content:flex-end;">
        <button class="btn p" id="add-client"><svg class="i" aria-hidden="true"><use href="#plus"/></svg>Save client</button>
      </div>
      <div id="manual-result" style="margin-top:10px;"></div>
    </section>

    <!-- Registered Clients Glass Card -->
    <section class="glass card">
      <div class="row" style="margin-bottom:14px;align-items:center;">
        <h2 id="clients-count-label" style="margin:0;">${clients.length} registered clients</h2>
        ${(window.VSOfflineManager && (window.VSOfflineManager.isOffline() || clients.some(c => c._is_cached))) ? `<span class="vs-banner-stale-tag" style="margin-left:12px;">POTENTIALLY STALE (OFFLINE CACHE)</span>` : ''}
        <span class="sp"></span>
        <div id="clients-bulk-bar-container"></div>
      </div>
      <div class="tw">
        <table id="registered-clients-table">
          <thead>
            <tr>
              <th style="width:42px;text-align:center;">
                <label class="g-cb" style="margin:0;padding:0;display:inline-flex;" title="Select All">
                  <input type="checkbox" id="client-select-all">
                  <span class="g-box"><svg viewBox="0 0 24 24"><path pathLength="1" d="M5 12.5l4.5 4.5L19 7.5"/></svg></span>
                </label>
              </th>
              <th>Reference</th>
              <th>Name</th>
              <th>Mobile</th>
              <th>Firm type</th>
              <th>Group</th>
              <th>Status</th>
              <th style="text-align:right" class="th-actions">Actions</th>
            </tr>
          </thead>
          <tbody id="registered-clients-tbody">
            ${clients.map(c => `
              <tr data-fno="${escapeHtml(c.file_no)}" tabindex="0" aria-label="Client ${escapeHtml(c.name)}, Reference ${escapeHtml(c.file_no)}">
                <td style="width:42px;text-align:center;">
                  <label class="g-cb" style="margin:0;padding:0;display:inline-flex;">
                    <input type="checkbox" class="client-row-checkbox" data-fno="${escapeHtml(c.file_no)}">
                    <span class="g-box"><svg viewBox="0 0 24 24"><path pathLength="1" d="M5 12.5l4.5 4.5L19 7.5"/></svg></span>
                  </label>
                </td>
                <td>${escapeHtml(c.file_no)}</td>
                <td><b>${escapeHtml(c.name)}</b></td>
                <td>${escapeHtml(c.mobile || '')}</td>
                <td>${escapeHtml(c.client_type || 'Unassigned')}</td>
                <td>${escapeHtml(c.client_group || '')}</td>
                <td><span class="chip ${c.status === 'Inactive' ? 'w' : ''}">${escapeHtml(c.status || 'Active')}</span></td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
      <div class="clients-pagination-bar" id="clients-pagination">
        <span id="clients-pagination-info">Showing ${clients.length} registered clients</span>
      </div>
    </section>
  `;


  const field = id => document.getElementById(id), importResult = field('import-result'), manualResult = field('manual-result');

  const filterInput = field('clients-table-filter');
  const tbodyEl = field('registered-clients-tbody');
  const countLabel = field('clients-count-label');

  function filterClientTable(query = '') {
    const q = query.trim().toLowerCase();
    const filtered = clients.filter(c => 
      !q ||
      (c.file_no || '').toLowerCase().includes(q) ||
      (c.name || '').toLowerCase().includes(q) ||
      (c.mobile || '').toLowerCase().includes(q) ||
      (c.client_type || '').toLowerCase().includes(q) ||
      (c.client_group || '').toLowerCase().includes(q) ||
      (c.status || '').toLowerCase().includes(q)
    );

    if (countLabel) {
      countLabel.textContent = q ? `Showing ${filtered.length} of ${clients.length} clients` : `${clients.length} registered clients`;
    }
    const pageInfo = document.getElementById('clients-pagination-info');
    if (pageInfo) {
      pageInfo.textContent = q ? `Showing ${filtered.length} of ${clients.length} clients` : `Showing ${clients.length} registered clients`;
    }

    if (!tbodyEl) return;
    if (!filtered.length) {
      tbodyEl.innerHTML = `<tr><td colspan="8" style="text-align:center;padding:24px;color:var(--muted);">No clients matching "${escapeHtml(query)}"</td></tr>`;
      return;
    }

    tbodyEl.innerHTML = filtered.map(c => `
      <tr data-fno="${escapeHtml(c.file_no)}">
        <td style="width:42px;text-align:center;">
          <label class="g-cb" style="margin:0;padding:0;display:inline-flex;">
            <input type="checkbox" class="client-row-checkbox" data-fno="${escapeHtml(c.file_no)}" />
            <span class="g-box"><svg viewBox="0 0 24 24"><path pathLength="1" d="M5 12.5l4.5 4.5L19 7.5"/></svg></span>
          </label>
        </td>
        <td>${escapeHtml(c.file_no)}</td>
        <td><strong>${escapeHtml(c.name)}</strong></td>
        <td>${escapeHtml(c.mobile || '')}</td>
        <td>${escapeHtml(c.client_type || 'Unassigned')}</td>
        <td>${escapeHtml(c.client_group || '')}</td>
        <td><span class="chip ${c.status === 'Inactive' ? 'w' : ''}">${escapeHtml(c.status || 'Active')}</span></td>
      </tr>
    `).join('');

    if (window.bindClientTableActions) {
      window.bindClientTableActions();
    }
  }

  if (filterInput) {
    let clientFilterDebounceTimer = null;
    filterInput.oninput = (e) => {
      const val = e.target.value;
      clearTimeout(clientFilterDebounceTimer);
      clientFilterDebounceTimer = setTimeout(() => filterClientTable(val), 150);
    };
  }

  const addPanel = field('add-client-panel');
  const btnToggleAdd = field('btn-toggle-add-client');
  const btnCloseAdd = field('btn-close-add-client');
  if (btnToggleAdd && addPanel) {
    btnToggleAdd.onclick = () => {
      const isHidden = addPanel.style.display === 'none';
      addPanel.style.display = isHidden ? 'block' : 'none';
      if (isHidden) field('manual-name')?.focus();
    };
  }
  if (btnCloseAdd && addPanel) {
    btnCloseAdd.onclick = () => { addPanel.style.display = 'none'; };
  }

  const btnTrigImp = field('btn-trigger-import');
  const clientFileInput = field('client-file');
  if (btnTrigImp && clientFileInput) {
    btnTrigImp.onclick = () => clientFileInput.click();
    clientFileInput.onchange = () => {
      if (clientFileInput.files && clientFileInput.files.length) {
        field('import').click();
      }
    };
  }

  field('btn-open-ft-mgmt').onclick = () => showFirmTypeManagementModal();


  field('manual-type').onchange = e => {
    if (e.target.value === '__add_new__') {
      showAddFirmTypeModal(newType => {
        const select = field('manual-type');
        const active = firmTypes.filter(ft => ft.status === 'active');
        select.innerHTML = `<option value="">Select Firm Type...</option>` +
          active.map(ft => `<option value="${escapeHtml(ft.name)}" ${ft.name === newType.name ? 'selected' : ''}>${escapeHtml(ft.name)}</option>`).join('') +
          `<option value="__add_new__">+ Add New Firm Type</option>`;
        select.value = newType.name;
      });
    }
  };

  field('import').onclick = async () => {
    try {
      const files = [...field('client-file').files];
      if (!files.length) throw Error('Choose one or more Practive CSV or XLSX exports first.');
      const pb = showGlassProgressBar({ title: 'Analyzing Clients', subtitle: 'Reading export files...' });
      pb.simulate(1000);
      let allNew = [], allConflicts = [], allInvalid = [], allNewFirmTypes = [];
      for (const file of files) {
        const r = await api('/api/import-clients/analyze', { method: 'POST', body: JSON.stringify({ filename: file.name, file_base64: await fileToBase64(file) }) });
        allNew = allNew.concat(r.new_clients || []);
        allConflicts = allConflicts.concat(r.conflicts || []);
        allInvalid = allInvalid.concat(r.invalid_rows || []);
        if (r.new_firm_types) {
          for (const nft of r.new_firm_types) {
            if (!allNewFirmTypes.includes(nft)) allNewFirmTypes.push(nft);
          }
        }
      }
      pb.close();

      if (allNew.length === 0) {
        importResult.innerHTML = `<div class="notice" style="background:#f1f5f9;color:#334155;border:1px solid #cbd5e1;padding:12px 16px;border-radius:8px;"><svg class="i" style="width:14px;height:14px;stroke:#334155;fill:none;vertical-align:middle;margin-right:6px;"><use href="#info"/></svg>All ${allConflicts.length} client(s) in the imported file(s) already exist in the database. No new clients were added.</div>`;
        return;
      }

      const executeImport = async (firmTypesToCreate = []) => {
        const execPb = showGlassProgressBar({ title: 'Importing Clients', subtitle: `Adding ${allNew.length} new client(s)...` });
        execPb.simulate(800);
        const r = await api('/api/import-clients/execute', {
          method: 'POST',
          body: JSON.stringify({ new_clients: allNew, actions: [], bulk_action: 'skip', create_firm_types: firmTypesToCreate })
        });
        await loadFirmTypes();
        clients = await api('/api/clients');
        const skippedTotal = allConflicts.length + (r.skipped || 0);
        await execPb.finish(r.imported === 1 ? '1 New Client Imported Successfully' : `Imported ${r.imported} New Clients Successfully`);
        importResult.innerHTML = `<div class="import-summary">
          <span class="stat imported"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#check"/></svg>Imported: ${r.imported} new</span>
          ${skippedTotal > 0 ? `<span class="stat skipped" style="background:#f1f5f9;color:#475569;border:1px solid #cbd5e1;"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#info"/></svg>Skipped: ${skippedTotal} existing</span>` : ''}
          ${allInvalid.length ? `<span class="stat skipped">— Invalid rows: ${allInvalid.length}</span>` : ''}
          ${r.failed ? `<span class="stat failed"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#alert"/></svg>Failed: ${r.failed}</span>` : ''}
        </div>`;
        render();
      };

      if (allNewFirmTypes.length > 0) {
        promptNewFirmTypesImport(allNewFirmTypes, () => executeImport(allNewFirmTypes));
      } else {
        await executeImport([]);
      }
    } catch (e) {
      const existingPb = document.querySelector('.vs-progress-backdrop');
      if (existingPb) existingPb.remove();
      importResult.innerHTML = message(e.message, true);
    }
  };

  const handleClientFileDownload = async (url, fallbackName) => {
    try {
      showNativeToast('Generating download...', 'info', 2000);
      const resolved = (window.TauriBridge && typeof window.TauriBridge.resolveApiUrl === 'function')
        ? window.TauriBridge.resolveApiUrl(url)
        : url;
      const resp = await fetch(resolved, {
        headers: {
          'X-VS-Device-Id': getDeviceId(),
          'X-VS-App-Mode': (window.__vsIsClientMode === true) ? 'client' : 'host',
          ...(getSessionToken() ? { 'X-VS-Session-Token': getSessionToken(), 'Authorization': `Bearer ${getSessionToken()}` } : {})
        }
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${resp.statusText}`);
      const blob = await resp.blob();
      const objUrl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = objUrl;
      a.download = fallbackName;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(objUrl), 30000);
      showNativeToast(`Downloaded ${fallbackName} successfully!`, 'success');
    } catch (err) {
      console.error('Download failed:', err);
      showNativeToast(`Download failed: ${err.message}`, 'error');
    }
  };

  document.querySelector('#btn-export-excel')?.addEventListener('click', (e) => {
    e.preventDefault();
    handleClientFileDownload('/api/clients/export?format=xlsx', 'VS_Database_Clients.xlsx');
  });

  document.querySelector('#btn-download-sample-excel')?.addEventListener('click', (e) => {
    e.preventDefault();
    handleClientFileDownload('/api/clients/sample-template', 'Sample_Clients_Import_Template.xlsx');
  });

  // Mobile number 10-digit enforcement & +91 paste normalization
  const mobileInputEl = field('manual-mobile');
  if (mobileInputEl) {
    const sanitizePhoneDigits = (raw) => {
      let digits = String(raw || '').replace(/\D/g, '');
      if (digits.length > 10 && digits.startsWith('91')) {
        digits = digits.slice(2);
      } else if (digits.length > 10 && digits.startsWith('0')) {
        digits = digits.slice(1);
      }
      return digits.slice(0, 10);
    };

    mobileInputEl.addEventListener('paste', (e) => {
      e.preventDefault();
      const text = (e.clipboardData || window.clipboardData)?.getData('text') || '';
      mobileInputEl.value = sanitizePhoneDigits(text);
    });

    mobileInputEl.addEventListener('input', () => {
      mobileInputEl.value = sanitizePhoneDigits(mobileInputEl.value);
    });

    mobileInputEl.addEventListener('keypress', (e) => {
      if (!/\d/.test(e.key) || mobileInputEl.value.length >= 10) {
        e.preventDefault();
      }
    });
  }

  field('add-client').onclick = async () => {
    try {
      const typeVal = field('manual-type').value;
      if (!typeVal || typeVal === '__add_new__') throw Error('Select a valid Firm Type.');
      const nameVal = field('manual-name').value.trim();
      if (!nameVal) throw Error('Client name is required.');
      const mobileVal = field('manual-mobile').value.trim();
      if (!mobileVal || mobileVal.length !== 10) {
        throw Error('Mobile number must be exactly 10 digits (excluding country code).');
      }

      const pb = showGlassProgressBar({ title: 'Adding Client', subtitle: `Registering "${nameVal}"...` });
      pb.simulate(700);

      const res = await api('/api/clients', {
        method: 'POST',
        body: JSON.stringify({
          file_no: field('manual-file-no').value.trim(),
          name: nameVal,
          mobile: field('manual-mobile').value.trim(),
          client_type: typeVal,
          client_group: field('manual-group').value.trim(),
          status: field('manual-status').value
        })
      });
      clients = await api('/api/clients');
      await loadFirmTypes();
      await pb.finish('Client Created Successfully');

      clientsPage();
      const newManualResult = document.getElementById('manual-result');
      if (newManualResult) {
        newManualResult.innerHTML = message(`<svg class="i" style="width:14px;height:14px;vertical-align:middle;margin-right:6px;stroke:#16a34a;fill:none;"><use href="#check"/></svg>Client "${escapeHtml(res.name)}" (${escapeHtml(res.file_no)}) registered successfully.`);
      }
    } catch (e) {
      const existingPb = document.querySelector('.vs-progress-backdrop');
      if (existingPb) existingPb.remove();
      manualResult.innerHTML = message(e.message, true);
    }
  };

  if (window.GlassUI && window.GlassUI.enhanceAllSelects) {
    window.GlassUI.enhanceAllSelects(content);
  }
}

function showImportConflictModal(newClients, conflicts, invalidRows, newFirmTypes = []) {
  const esc = escapeHtml;
  const resolutions = conflicts.map(() => ({ action: null }));
  const overlay = document.createElement('div');
  overlay.className = 'import-overlay';
  overlay.innerHTML = `
    <div class="import-modal" style="position:relative;">
      <button class="modal-close" aria-label="Close">×</button>
      <div class="import-modal-header">
        <h2>Import Conflict Resolution</h2>
        <p class="muted">The following clients already exist in the database with the same Name + File Number.</p>
        <div class="summary-badges">
          <span class="summary-badge new"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#check"/></svg>New: ${newClients.length}</span>
          <span class="summary-badge conflict"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#alert"/></svg>Duplicates: ${conflicts.length}</span>
          ${invalidRows.length ? `<span class="summary-badge invalid"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#close"/></svg>Invalid: ${invalidRows.length}</span>` : ''}
        </div>
      </div>
      ${newFirmTypes.length ? `
        <div style="margin:0 24px 12px;padding:10px 14px;background:#fef9c3;border:1px solid #fde047;border-radius:8px;">
          <h4 style="margin:0 0 4px;color:#854d0e;font-size:12px;"><svg class="i" style="width:13px;height:13px;stroke:#ca8a04;fill:none;vertical-align:middle;margin-right:4px;"><use href="#alert"/></svg>New Firm Type(s) Detected</h4>
          <p style="margin:0 0 6px;font-size:12px;color:#713f12;">The import contains unregistered firm type(s): <strong>${newFirmTypes.map(esc).join(', ')}</strong>.</p>
          <label style="display:flex;align-items:center;gap:6px;font-size:12px;font-weight:600;color:#713f12;cursor:pointer;">
            <input type="checkbox" id="approve-all-firm-types-cb" checked> Automatically create and register these firm types
          </label>
        </div>
      ` : ''}
      <div class="import-modal-bulk">
        <p class="muted" style="margin-right:auto;">Resolve all ${conflicts.length} duplicate(s):</p>
        <button class="primary btn-sm" id="bulk-replace-all">Replace All</button>
        <button class="secondary btn-sm" id="bulk-skip-all">Skip All</button>
      </div>
      <div class="import-modal-body" id="conflict-list">
        ${conflicts.map((c, i) => `
          <div class="conflict-card" id="conflict-${i}" data-index="${i}">
            <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:4px;">
              <strong>${esc(c.incoming.name)} (${esc(c.incoming.file_no)})</strong>
              <small class="muted">Row ${c.row}</small>
            </div>
            <div class="conflict-compare">
              <div class="conflict-side existing">
                <h4>Current Record</h4>
                <p><strong>Name:</strong> ${esc(c.existing.name)}</p>
                <p><strong>File No:</strong> ${esc(c.existing.file_no)}</p>
                <p><strong>Mobile:</strong> ${esc(c.existing.mobile || '—')}</p>
                <p><strong>Firm Type:</strong> ${esc(c.existing.client_type || '—')}</p>
                <p><strong>Status:</strong> ${esc(c.existing.status || '—')}</p>
              </div>
              <div class="conflict-side incoming">
                <h4>Incoming Data</h4>
                <p><strong>Name:</strong> ${esc(c.incoming.name)}</p>
                <p><strong>File No:</strong> ${esc(c.incoming.file_no)}</p>
                <p><strong>Mobile:</strong> ${esc(c.incoming.mobile || '—')}</p>
                <p><strong>Firm Type:</strong> ${esc(c.incoming.client_type || '—')}</p>
                <p><strong>Status:</strong> ${esc(c.incoming.status || '—')}</p>
              </div>
            </div>
            <div class="conflict-actions">
              <button class="primary btn-sm btn-resolve" data-index="${i}" data-action="replace">Replace</button>
              <button class="secondary btn-sm btn-resolve" data-index="${i}" data-action="skip">Skip</button>
              <button class="secondary btn-sm btn-rename-toggle" data-index="${i}">Rename</button>
              <div class="rename-inputs" id="rename-inputs-${i}" style="display:none;">
                <input id="rename-name-${i}" placeholder="New name" value="${esc(c.incoming.name)}">
                <input id="rename-fno-${i}" placeholder="New File No" value="">
                <button class="primary btn-sm btn-resolve" data-index="${i}" data-action="rename">Confirm</button>
              </div>
              <label class="apply-all-check">
                <input type="checkbox" class="apply-all-cb" data-index="${i}"> Apply to all matching
              </label>
            </div>
          </div>
        `).join('')}
      </div>
      <div class="import-modal-footer">
        <button class="secondary" id="cancel-import">Cancel</button>
        <button class="primary" id="execute-import">Import ${newClients.length} new + apply resolutions</button>
      </div>
    </div>`;
  document.body.appendChild(overlay);

  const close = () => overlay.remove();
  overlay.querySelector('.modal-close').onclick = close;
  overlay.onclick = e => { if (e.target === overlay) close(); };
  overlay.querySelector('#cancel-import').onclick = close;

  overlay.querySelector('#bulk-replace-all').onclick = () => {
    resolutions.forEach((r, i) => { r.action = 'replace'; markResolved(i, 'replace'); });
  };
  overlay.querySelector('#bulk-skip-all').onclick = () => {
    resolutions.forEach((r, i) => { r.action = 'skip'; markResolved(i, 'skip'); });
  };

  function markResolved(i, action) {
    const card = overlay.querySelector(`#conflict-${i}`);
    if (card) {
      card.classList.add('resolved');
      card.insertAdjacentHTML('afterbegin', `<div class="notice" style="margin-bottom:8px;padding:8px 10px;font-size:11px;">Decision: <strong>${action.toUpperCase()}</strong></div>`);
    }
  }

  overlay.querySelectorAll('.btn-rename-toggle').forEach(btn => {
    btn.onclick = () => {
      const idx = btn.dataset.index;
      const inputs = overlay.querySelector(`#rename-inputs-${idx}`);
      inputs.style.display = inputs.style.display === 'none' ? 'flex' : 'none';
    };
  });

  overlay.querySelectorAll('.btn-resolve').forEach(btn => {
    btn.onclick = () => {
      const idx = parseInt(btn.dataset.index);
      const action = btn.dataset.action;
      const applyAll = overlay.querySelector(`.apply-all-cb[data-index="${idx}"]`)?.checked;

      if (action === 'rename') {
        resolutions[idx].action = 'rename';
        resolutions[idx].new_name = overlay.querySelector(`#rename-name-${idx}`).value.trim() || conflicts[idx].incoming.name;
        resolutions[idx].new_file_no = overlay.querySelector(`#rename-fno-${idx}`).value.trim();
        if (!resolutions[idx].new_file_no) { alert('Enter a new File Number for the renamed client.'); return; }
      } else {
        resolutions[idx].action = action;
      }
      markResolved(idx, action);

      if (applyAll && action !== 'rename') {
        resolutions.forEach((r, i) => {
          if (i !== idx && !r.action) {
            r.action = action;
            markResolved(i, action);
          }
        });
      }
    };
  });

  overlay.querySelector('#execute-import').onclick = async () => {
    resolutions.forEach(r => { if (!r.action) r.action = 'skip'; });

    const actions = conflicts.map((c, i) => ({
      action: resolutions[i].action,
      incoming: c.incoming,
      new_name: resolutions[i].new_name,
      new_file_no: resolutions[i].new_file_no
    }));

    const createApproved = overlay.querySelector('#approve-all-firm-types-cb')?.checked ? newFirmTypes : [];

    let execPb = null;
    try {
      const btn = overlay.querySelector('#execute-import');
      btn.disabled = true;
      btn.textContent = 'Importing…';
      execPb = showGlassProgressBar({ title: 'Importing Clients', subtitle: `Processing ${newClients.length + actions.length} client(s)...` });
      const stopSim = execPb.simulate(1500, 10, 90);
      const r = await api('/api/import-clients/execute', {
        method: 'POST',
        body: JSON.stringify({ new_clients: newClients, actions, create_firm_types: createApproved })
      });
      stopSim();
      close();
      await loadFirmTypes();
      clients = await api('/api/clients');
      const importResult = document.getElementById('import-result');
      if (importResult) {
        importResult.innerHTML = `<div class="import-summary">
          <span class="stat imported"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#check"/></svg>Imported: ${r.imported}</span>
          <span class="stat replaced"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#refresh"/></svg>Replaced: ${r.replaced}</span>
          <span class="stat skipped"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#info"/></svg>Skipped: ${r.skipped}</span>
          <span class="stat renamed"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#edit"/></svg>Renamed: ${r.renamed}</span>
          ${r.failed ? `<span class="stat failed"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#alert"/></svg>Failed: ${r.failed}</span>` : ''}
        </div>`;
      }
      render();
      await execPb.finish(`Imported ${r.imported} Client(s) Successfully`, 'Client Import Completed');
    } catch (e) {
      if (execPb) execPb.close();
      alert('Import failed: ' + e.message);
      overlay.querySelector('#execute-import').disabled = false;
      overlay.querySelector('#execute-import').textContent = 'Retry import';
    }
  };
}

function folders() {
  content.innerHTML = `
    <div class="glass card">
      <h1>Folder structure</h1>
      <p class="muted">Each active client receives Client → Service → Period folders in both configured roots. Separate services/periods with commas.</p>
      <div class="grid3">
        <div><label>Services</label><textarea id="services">${rules.services.join(', ')}</textarea></div>
        <div><label>Periods</label><textarea id="periods">${rules.periods.join(', ')}</textarea></div>
        <div>
          <label>Folder order</label>
          <select id="order">
            <option value="service-period" ${rules.order_name === 'service-period' ? 'selected' : ''}>Client / Service / Period</option>
            <option value="period-service" ${rules.order_name === 'period-service' ? 'selected' : ''}>Client / Period / Service</option>
          </select>
        </div>
      </div>
      <div class="row" style="margin-top:16px;">
        <button class="btn secondary" id="save-rules"><svg class="i" aria-hidden="true"><use href="#check"/></svg>Save rules</button>
        <button class="btn p" id="create"><svg class="i" aria-hidden="true"><use href="#plus"/></svg>Create missing folders</button>
        <button class="btn secondary" id="reconcile-all"><svg class="i" aria-hidden="true"><use href="#refresh"/></svg>Scan & Reconcile</button>
      </div>
      <div id="result" style="margin-top:12px;"></div>
      <div id="reconcile-result" style="margin-top:12px;"></div>
    </div>
    <div class="glass card">
      <h2><svg class="i" aria-hidden="true"><use href="#folder"/></svg>Configured destinations</h2>
      <p class="path" style="display:flex;align-items:center;gap:8px;margin-bottom:8px;"><svg class="i" aria-hidden="true"><use href="#folder"/></svg><span>Local Storage:</span> <code>${escapeHtml(settings.local_root ? (settings.local_root + '\\' + (settings.office_folder_name || 'Office')) : 'No local storage selected')}</code></p>
      ${(settings.google_drive_mode === 'backup_and_client' || settings.google_drive_mode === 'only_backup') ? `<p class="path" style="display:flex;align-items:center;gap:8px;margin-bottom:8px;"><svg class="i" aria-hidden="true"><use href="#drive"/></svg><span>Google Drive (Office & Backups):</span> <code>${escapeHtml(settings.drive_root ? (settings.drive_root + '\\' + (settings.office_folder_name || 'Office')) : 'Not configured')}</code></p>` : ''}
      ${(settings.google_drive_mode === 'backup_and_client' || settings.google_drive_mode === 'only_client') ? `<p class="path" style="display:flex;align-items:center;gap:8px;margin-bottom:8px;"><svg class="i" aria-hidden="true"><use href="#drive"/></svg><span>Google Drive (Client Document Portals):</span> <code>${escapeHtml(settings.drive_root ? (settings.drive_root + '\\' + (settings.client_folder_name || 'Client')) : 'Not configured')}</code></p>` : ''}
      ${settings.google_drive_mode === 'disabled' ? `<p class="path muted" style="display:flex;align-items:center;gap:8px;"><svg class="i" aria-hidden="true"><use href="#drive"/></svg><span>Google Drive: Disabled</span></p>` : ''}
    </div>
  `;
  const field = id => document.getElementById(id), readRules = () => ({ services: field('services').value.split(',').map(x => x.trim()).filter(Boolean), periods: field('periods').value.split(',').map(x => x.trim()).filter(Boolean), order_name: field('order').value }), result = field('result');
  field('save-rules').onclick = async () => {
    try {
      rules = await api('/api/rules', { method: 'POST', body: JSON.stringify(readRules()) });
      result.innerHTML = message('Folder rules saved.');
    } catch (e) { result.innerHTML = message(e.message, true); }
  };
  field('create').onclick = async () => {
    try {
      rules = await api('/api/rules', { method: 'POST', body: JSON.stringify(readRules()) });
      let r = await api('/api/create-folders', { method: 'POST', body: '{}' });
      result.innerHTML = message(`${r.folders_created} missing folder(s) created for ${r.clients} client(s).`);
    } catch (e) { result.innerHTML = message(e.message, true); }
  };
  field('reconcile-all').onclick = async () => {
    const reconcileResult = field('reconcile-result');
    const btn = field('reconcile-all');
    try {
      btn.disabled = true; btn.innerHTML = '<svg class="i" aria-hidden="true"><use href="#refresh"/></svg>Scanning…';
      reconcileResult.innerHTML = message('Scanning all client directories for folders and files…');
      const r = await api('/api/folders/reconcile', { method: 'POST', body: '{}' });
      let html = `<div class="notice">${r.clients_scanned} client(s) scanned. ${r.folders} folder(s) and ${r.files} file(s) discovered.</div>`;
      if (r.missing_folders > 0 || r.missing_files > 0) {
        html += `<div class="missing-notice"><strong><svg class="i" style="width:14px;height:14px;stroke:#dc2626;fill:none;vertical-align:middle;margin-right:4px;"><use href="#alert"/></svg>Missing items detected (not deleted — retained in database):</strong>`;
        if (r.missing_folders > 0) html += `${r.missing_folders} folder(s) no longer on disk. `;
        if (r.missing_files > 0) html += `${r.missing_files} file(s) no longer on disk.`;
        if (r.missing_folder_details && r.missing_folder_details.length > 0) {
          html += `<br><small>${r.missing_folder_details.slice(0, 10).join(', ')}${r.missing_folder_details.length > 10 ? '…' : ''}</small>`;
        }
        html += `</div>`;
      }
      reconcileResult.innerHTML = html;
    } catch (e) { reconcileResult.innerHTML = message(e.message, true); }
    finally { btn.disabled = false; btn.innerHTML = '<svg class="i" aria-hidden="true"><use href="#refresh"/></svg>Scan & Reconcile'; }
  };
  if (window.GlassUI && window.GlassUI.enhanceAllSelects) {
    window.GlassUI.enhanceAllSelects(content);
  }
}

// --- Audio Chime & Browser Notification System ---
function playCompletionChime() {
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    
    // 3-tone pleasant glass chime (E5 -> B5 -> E6)
    const tones = [
      { freq: 659.25, time: 0, dur: 0.35, gain: 0.18 },
      { freq: 987.77, time: 0.11, dur: 0.45, gain: 0.24 },
      { freq: 1318.51, time: 0.22, dur: 0.75, gain: 0.28 }
    ];
    
    tones.forEach(t => {
      const osc = ctx.createOscillator();
      const g = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(t.freq, now + t.time);
      g.gain.setValueAtTime(t.gain, now + t.time);
      g.gain.exponentialRampToValueAtTime(0.0001, now + t.time + t.dur);
      osc.connect(g);
      g.connect(ctx.destination);
      osc.start(now + t.time);
      osc.stop(now + t.time + t.dur);
    });
  } catch (e) {}
}

function requestNotificationPermission() {
  if ((window.TauriBridge && window.TauriBridge.isTauri) || typeof window.pywebview !== 'undefined' || window.location.search.includes('desktop_app=1') || window.location.port === '8767') {
    return;
  }
  if ('Notification' in window && Notification.permission === 'default') {
    try {
      Notification.requestPermission().catch(() => {});
    } catch (_) {}
  }
}
if (!(window.TauriBridge && window.TauriBridge.isTauri) && typeof window.pywebview === 'undefined' && !window.location.search.includes('desktop_app=1')) {
  document.addEventListener('click', requestNotificationPermission, { once: true });
}

let titleFlashTimer = null;
const originalDocTitle = document.title || 'VS Database';

function flashTabTitle(text = 'Task Complete!') {
  if (titleFlashTimer) clearInterval(titleFlashTimer);
  let isOriginal = false;
  titleFlashTimer = setInterval(() => {
    document.title = isOriginal ? originalDocTitle : text;
    isOriginal = !isOriginal;
  }, 1000);
}

function stopTitleFlash() {
  if (titleFlashTimer) {
    clearInterval(titleFlashTimer);
    titleFlashTimer = null;
  }
  document.title = originalDocTitle;
}

window.addEventListener('focus', stopTitleFlash);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) stopTitleFlash();
});

function notifyTaskComplete({ title = 'Task Completed', message = 'Operation completed successfully in VS Database.' } = {}) {
  playCompletionChime();
  
  if (document.hidden) {
    flashTabTitle(`(1) ${title}`);
    
    if ('Notification' in window) {
      if (Notification.permission === 'granted') {
        try {
          const notif = new Notification(`${title}`, {
            body: message,
            icon: 'logo Monogram.png',
            badge: 'logo Monogram.png',
            tag: 'vs-task-complete',
            renotify: true
          });
          notif.onclick = () => {
            window.focus();
            notif.close();
          };
        } catch (e) {}
      } else if (Notification.permission === 'default') {
        Notification.requestPermission().then(perm => {
          if (perm === 'granted') {
            try {
              const notif = new Notification(`${title}`, { body: message, icon: 'logo Monogram.png' });
              notif.onclick = () => { window.focus(); notif.close(); };
            } catch (e) {}
          }
        });
      }
    }
  }
}
window.notifyTaskComplete = notifyTaskComplete;

// --- Deferred Success Tick Animation Queue ---
let pendingSuccessAnimation = null;

function executeSuccessAnimation(msg = '', durationMs = 1800) {
  return new Promise((resolve) => {
    const existing = document.querySelector('.vs-success-backdrop');
    if (existing) existing.remove();

    const backdrop = document.createElement('div');
    backdrop.className = 'vs-success-backdrop';
    backdrop.innerHTML = `
      <div class="vs-success-card">
        <div class="vs-success-icon-wrap">
          <div class="vs-success-glow"></div>
          <svg class="vs-success-svg" viewBox="0 0 80 80">
            <circle class="vs-circle-bg" cx="40" cy="40" r="36" />
            <circle class="vs-circle-fill" cx="40" cy="40" r="36" />
            <path class="vs-tick-path" d="M25 41 L35 51 L56 30" />
          </svg>
        </div>
        ${msg ? `<div class="vs-success-msg">${escapeHtml(msg)}</div>` : ''}
      </div>
    `;

    document.body.appendChild(backdrop);

    setTimeout(() => {
      const card = backdrop.querySelector('.vs-success-card');
      if (card) card.classList.add('closing');
      setTimeout(() => {
        backdrop.remove();
        resolve();
      }, 300);
    }, durationMs);
  });
}

function showGlassmorphicSuccessAnimation(msg = '', durationMs = 1800) {
  // If the document is currently hidden in background, queue the animation until user returns!
  if (document.hidden) {
    return new Promise((resolve) => {
      pendingSuccessAnimation = { msg, durationMs, resolve };
    });
  }
  return executeSuccessAnimation(msg, durationMs);
}
window.showGlassmorphicSuccessAnimation = showGlassmorphicSuccessAnimation;

function showSuccessTickCard({ title = 'Success', message = '' } = {}) {
  const fullMsg = message ? (title ? `${title}: ${message}` : message) : title;
  return showGlassmorphicSuccessAnimation(fullMsg, 2000);
}
window.showSuccessTickCard = showSuccessTickCard;

function checkAndRunPendingSuccessAnimation() {
  if (pendingSuccessAnimation && !document.hidden) {
    const { msg, durationMs, resolve } = pendingSuccessAnimation;
    pendingSuccessAnimation = null;
    executeSuccessAnimation(msg, durationMs).then(resolve);
  }
}

document.addEventListener('visibilitychange', () => {
  if (!document.hidden) checkAndRunPendingSuccessAnimation();
});
window.addEventListener('focus', () => {
  if (!document.hidden) checkAndRunPendingSuccessAnimation();
});

function showGlassProgressBar({ title = 'Processing...', subtitle = 'Please wait...', initialPercent = 0 } = {}) {
  const existing = document.querySelector('.vs-progress-backdrop');
  if (existing) existing.remove();

  const backdrop = document.createElement('div');
  backdrop.className = 'vs-progress-backdrop';
  backdrop.innerHTML = `
    <div class="vs-progress-card">
      <div class="vs-progress-header">
        <div class="vs-progress-spinner"></div>
        <div>
          <h3 class="vs-progress-title">${escapeHtml(title)}</h3>
          <p class="vs-progress-sub">${escapeHtml(subtitle)}</p>
        </div>
      </div>
      <div class="vs-progress-track">
        <div class="vs-progress-fill" style="width: ${Math.max(0, Math.min(100, initialPercent))}%;"></div>
      </div>
      <div class="vs-progress-footer">
        <span class="vs-progress-status-text">${escapeHtml(subtitle)}</span>
        <span class="vs-progress-percent">${Math.round(initialPercent)}%</span>
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);

  return {
    update(percent, text = '') {
      const p = Math.max(0, Math.min(100, percent));
      const fill = backdrop.querySelector('.vs-progress-fill');
      const pctEl = backdrop.querySelector('.vs-progress-percent');
      const subEl = backdrop.querySelector('.vs-progress-sub');
      const statEl = backdrop.querySelector('.vs-progress-status-text');
      if (fill) fill.style.width = `${p}%`;
      if (pctEl) pctEl.textContent = `${Math.round(p)}%`;
      if (text) {
        if (subEl) subEl.textContent = text;
        if (statEl) statEl.textContent = text;
      }
    },
    setPercent(percent, text = '') {
      this.update(percent, text);
    },
    simulate(durationMs = 1500, from = 0, to = 92) {
      let start = performance.now();
      let interval = setInterval(() => {
        let elapsed = performance.now() - start;
        let progress = Math.min(1, elapsed / durationMs);
        let cur = from + (to - from) * (1 - Math.pow(1 - progress, 2));
        this.update(cur);
        if (progress >= 1) clearInterval(interval);
      }, 40);
      return () => clearInterval(interval);
    },
    finish(successMessage = '', taskTitle = '') {
      return new Promise((resolve) => {
        this.update(100, 'Complete');
        
        notifyTaskComplete({
          title: taskTitle || title || 'Task Complete',
          message: successMessage || `${title} completed successfully.`
        });

        setTimeout(() => {
          backdrop.classList.add('closing');
          setTimeout(async () => {
            backdrop.remove();
            if (successMessage) {
              await showGlassmorphicSuccessAnimation(successMessage, 1800);
            }
            resolve();
          }, 250);
        }, 200);
      });
    },
    close() {
      backdrop.remove();
    }
  };
}
window.showGlassProgressBar = showGlassProgressBar;

function showLockedPdfPromptModal(lockedFiles) {
  return new Promise((resolve) => {
    const existing = document.getElementById('vs-locked-pdf-modal');
    if (existing) existing.remove();

    const fileListHtml = lockedFiles.map(f => `
      <div style="padding: 7px 12px; background: rgba(254, 242, 242, 0.7); border: 1px solid rgba(254, 202, 202, 0.8); border-radius: 8px; font-size: 11.5px; color: #991b1b; display: flex; align-items: center; justify-content: space-between; gap: 8px;">
        <span style="font-weight: 700; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; display: flex; align-items: center; gap: 6px;">
          <svg class="i" style="width:14px;height:14px;stroke:#dc2626;"><use href="#clip"/></svg>
          ${escapeHtml(f.name)}
        </span>
        <span style="font-size: 10.5px; font-weight: 800; background: #fee2e2; color: #b91c1c; padding: 2px 7px; border-radius: 6px; text-transform: uppercase;">Locked</span>
      </div>
    `).join('');

    const modal = document.createElement('div');
    modal.id = 'vs-locked-pdf-modal';
    modal.className = 'vs-modal-backdrop';
    modal.style.cssText = `
      position: fixed;
      inset: 0;
      background: rgba(15, 23, 42, 0.65);
      backdrop-filter: blur(8px);
      -webkit-backdrop-filter: blur(8px);
      display: flex;
      align-items: center;
      justify-content: center;
      z-index: 99999;
      padding: 16px;
      animation: fadeIn 0.2s ease-out;
    `;

    modal.innerHTML = `
      <div style="background: rgba(255, 255, 255, 0.96); backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px); border: 1px solid rgba(254, 202, 202, 0.8); border-radius: 20px; max-width: 470px; width: 100%; padding: 24px; box-shadow: 0 24px 48px -12px rgba(0, 0, 0, 0.3), 0 0 0 1px rgba(255, 255, 255, 0.9); animation: scaleIn 0.2s cubic-bezier(0.16, 1, 0.3, 1);">
        <div style="display: flex; align-items: center; gap: 14px; margin-bottom: 12px;">
          <div style="width: 44px; height: 44px; border-radius: 14px; background: linear-gradient(135deg, #fef2f2, #fee2e2); border: 1px solid #fecaca; display: flex; align-items: center; justify-content: center; box-shadow: 0 4px 10px rgba(239, 68, 68, 0.15);">
            <svg class="i" style="width:22px;height:22px;stroke:#dc2626;"><use href="#setup"/></svg>
          </div>
          <div>
            <h3 style="margin: 0; font-size: 16px; font-weight: 800; color: #1e293b;">Password-Protected PDF Detected</h3>
            <p style="margin: 2px 0 0; font-size: 12px; color: #64748b;">${lockedFiles.length} file(s) are encrypted with a password</p>
          </div>
        </div>

        <div style="display: flex; flex-direction: column; gap: 6px; max-height: 140px; overflow-y: auto; margin: 12px 0; padding-right: 4px;">
          ${fileListHtml}
        </div>

        <p style="font-size: 12px; color: #475569; margin: 12px 0 20px; line-height: 1.5;">
          You can <strong>enter the password & unlock</strong> them to enable future auto-unlocking, or <strong>continue</strong> to save them directly in their current locked state.
        </p>

        <div style="display: flex; gap: 10px; justify-content: flex-end; flex-wrap: wrap;">
          <button type="button" id="btn-modal-unlock-pdf" class="btn-sm" style="padding: 9px 16px; font-size: 12px; font-weight: 700; background: #fff; border: 1px solid #cbd5e1; color: #1e293b; border-radius: 10px; cursor: pointer; display: inline-flex; align-items: center; gap: 6px; box-shadow: 0 2px 4px rgba(0,0,0,0.04);">
            <svg class="i" style="width:13px;height:13px;stroke:currentColor;"><use href="#setup"/></svg> Unlock PDF(s)
          </button>
          <button type="button" id="btn-modal-continue-save" class="btn-sm primary" style="padding: 9px 20px; font-size: 12px; font-weight: 700; background: linear-gradient(135deg, #2563eb, #1d4ed8); color: #fff; border: 0; border-radius: 10px; cursor: pointer; display: inline-flex; align-items: center; gap: 6px; box-shadow: 0 4px 12px rgba(37, 99, 235, 0.25);">
            <svg class="i" style="width:13px;height:13px;stroke:#fff;"><use href="#check"/></svg> Continue & Save
          </button>
        </div>
      </div>
    `;

    document.body.appendChild(modal);

    const unlockBtn = modal.querySelector('#btn-modal-unlock-pdf');
    const continueBtn = modal.querySelector('#btn-modal-continue-save');

    unlockBtn.onclick = () => {
      modal.remove();
      resolve('unlock');
    };

    continueBtn.onclick = () => {
      modal.remove();
      resolve('continue');
    };
  });
}
window.showLockedPdfPromptModal = showLockedPdfPromptModal;

// ========================================================
// BACKGROUND FILE SAVE QUEUE ENGINE
// ========================================================

class BackgroundFileSaveQueue {
  constructor() {
    this.jobs = [];
    this.isWorking = false;
    this.drawerOpen = false;
    this.listeners = new Set();
    this.domMounted = false;
    if (typeof document !== 'undefined') {
      if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => this.initDOM());
      } else {
        this.initDOM();
      }
    }
  }

  initDOM() {
    if (this.domMounted || typeof document === 'undefined') return;
    
    // 1. Floating Badge Button
    let btn = document.getElementById('vs-queue-floating-btn');
    if (!btn) {
      btn = document.createElement('div');
      btn.id = 'vs-queue-floating-btn';
      btn.className = 'vs-queue-floating-btn';
      btn.style.display = 'none';
      btn.onclick = () => this.toggleDrawer();
      document.body.appendChild(btn);
    }

    // 2. Queue Drawer
    let drawer = document.getElementById('vs-queue-drawer');
    if (!drawer) {
      drawer = document.createElement('div');
      drawer.id = 'vs-queue-drawer';
      drawer.className = 'vs-queue-drawer';
      drawer.style.display = 'none';
      drawer.innerHTML = `
        <div class="vs-queue-drawer-header">
          <div class="vs-queue-drawer-title">
            <svg class="i" style="width:16px;height:16px;stroke:var(--pri);"><use href="#folder"/></svg>
            <span>Save Queue</span>
            <span id="vs-queue-header-count" class="badge active" style="font-size:11px;padding:2px 8px;">0 active</span>
          </div>
          <div class="vs-queue-drawer-actions">
            <button type="button" class="vs-queue-clear-btn" id="vs-queue-clear-btn" title="Clear completed tasks">Clear Finished</button>
            <button type="button" class="vs-queue-close-btn" id="vs-queue-close-btn" title="Minimize"><svg class="i" style="width:12px;height:12px;"><use href="#close"/></svg></button>
          </div>
        </div>
        <div class="vs-queue-drawer-body" id="vs-queue-drawer-body">
          <div class="vs-queue-empty-state">No background save tasks in queue.</div>
        </div>
      `;
      document.body.appendChild(drawer);

      const closeBtn = drawer.querySelector('#vs-queue-close-btn');
      if (closeBtn) closeBtn.onclick = () => this.closeDrawer();
      const clearBtn = drawer.querySelector('#vs-queue-clear-btn');
      if (clearBtn) clearBtn.onclick = () => this.clearCompleted();
    }

    this.domMounted = true;
  }

  subscribe(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  notify() {
    this.listeners.forEach(fn => {
      try { fn(this.jobs); } catch (_) {}
    });
    this.renderUI();
  }

  enqueue(jobData) {
    this.initDOM();
    const job = {
      id: 'job_' + Date.now() + '_' + Math.random().toString(36).substr(2, 5),
      client_file_no: jobData.client_file_no,
      client_name: jobData.client_name,
      target_folder: jobData.target_folder || '',
      period: jobData.period || 'AY 2025-26',
      save_local: jobData.save_local !== false,
      save_drive: jobData.save_drive !== false,
      client_visibility: !!jobData.client_visibility,
      upload_practive: !!jobData.upload_practive,
      files: jobData.files || [],
      total_files: (jobData.files || []).length,
      completed_files: 0,
      current_file_name: '',
      progress_percent: 0,
      status: 'queued',
      error: null,
      created_at: new Date(),
      cancelled: false
    };

    this.jobs.push(job);
    this.notify();
    this.showDrawer();
    this.processNext();
    return job;
  }

  cancelJob(jobId) {
    const job = this.jobs.find(j => j.id === jobId);
    if (!job) return;
    job.cancelled = true;
    if (job.status === 'queued') {
      job.status = 'cancelled';
      this.notify();
    } else if (job.status === 'processing') {
      job.status = 'cancelled';
      this.notify();
    }
  }

  removeJob(jobId) {
    this.jobs = this.jobs.filter(j => j.id !== jobId);
    this.notify();
  }

  clearCompleted() {
    this.jobs = this.jobs.filter(j => j.status === 'processing' || j.status === 'queued');
    this.notify();
  }

  toggleDrawer() {
    if (this.drawerOpen) {
      this.closeDrawer();
    } else {
      this.showDrawer();
    }
  }

  showDrawer() {
    this.initDOM();
    this.drawerOpen = true;
    const drawer = document.getElementById('vs-queue-drawer');
    if (drawer) drawer.style.display = 'flex';
    this.renderUI();
  }

  closeDrawer() {
    this.drawerOpen = false;
    const drawer = document.getElementById('vs-queue-drawer');
    if (drawer) drawer.style.display = 'none';
  }

  isProcessing() {
    return this.jobs.some(j => j.status === 'processing');
  }

  getPendingCount() {
    return this.jobs.filter(j => j.status === 'queued' || j.status === 'processing').length;
  }

  renderUI() {
    this.initDOM();
    const btn = document.getElementById('vs-queue-floating-btn');
    const drawer = document.getElementById('vs-queue-drawer');
    const countBadge = document.getElementById('vs-queue-header-count');
    const bodyEl = document.getElementById('vs-queue-drawer-body');

    if (!btn || !drawer) return;

    const activeJobs = this.jobs.filter(j => j.status === 'queued' || j.status === 'processing');
    const hasJobs = this.jobs.length > 0;

    // Floating Button Update
    if (hasJobs) {
      btn.style.display = 'flex';
      const isProc = this.isProcessing();
      const currentJob = this.jobs.find(j => j.status === 'processing');
      btn.className = `vs-queue-floating-btn ${isProc ? 'processing' : ''}`;
      if (isProc && currentJob) {
        btn.innerHTML = `
          <div class="vs-queue-badge-spinner"></div>
          <span>Saving (${currentJob.completed_files + 1}/${currentJob.total_files}) ${currentJob.progress_percent}%</span>
          <span style="background:#f1f5f9;color:#334155;border:1px solid var(--line);padding:2px 7px;border-radius:6px;font-size:11px;">${activeJobs.length} active</span>
        `;
      } else if (activeJobs.length > 0) {
        btn.innerHTML = `
          <svg class="i" style="width:13px;height:13px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
          <span>${activeJobs.length} Job(s) in Queue</span>
        `;
      } else {
        btn.innerHTML = `
          <svg class="i" style="width:14px;height:14px;stroke:#16a34a;fill:none;vertical-align:middle;margin-right:4px;" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg>
          <span>Queue Finished (${this.jobs.length})</span>
        `;
      }
    } else {
      btn.style.display = 'none';
      if (!this.drawerOpen) drawer.style.display = 'none';
    }

    if (countBadge) {
      countBadge.textContent = `${activeJobs.length} active`;
      countBadge.className = activeJobs.length > 0 ? 'badge active' : 'badge disabled';
    }

    // Drawer Body Update
    if (bodyEl) {
      if (this.jobs.length === 0) {
        bodyEl.innerHTML = '<div class="vs-queue-empty-state">No background save tasks in queue.</div>';
        return;
      }

      bodyEl.innerHTML = this.jobs.slice().reverse().map(job => {
        const isProc = job.status === 'processing';
        const isComp = job.status === 'completed';
        const isCanc = job.status === 'cancelled';
        const isFail = job.status === 'failed';
        const isQueued = job.status === 'queued';

        let statusText = '';
        let badgeClass = 'badge pending';
        if (isProc) {
          badgeClass = 'badge active';
          statusText = `Saving (${job.completed_files + 1}/${job.total_files}): "${escapeHtml(job.current_file_name || '...')}"`;
        } else if (isQueued) {
          badgeClass = 'badge pending';
          statusText = `Waiting in queue (${job.total_files} files)...`;
        } else if (isComp) {
          badgeClass = 'badge active';
          statusText = `Saved ${job.total_files} file(s) successfully.`;
        } else if (isCanc) {
          badgeClass = 'badge disabled';
          statusText = `Cancelled by user (${job.completed_files}/${job.total_files} saved).`;
        } else if (isFail) {
          badgeClass = 'badge revoked';
          statusText = `Error: ${escapeHtml(job.error || 'Failed to save')}`;
        }

        const pct = Math.max(0, Math.min(100, job.progress_percent));

        return `
          <div class="vs-queue-item-card ${job.status}" id="queue-card-${job.id}">
            <div class="vs-queue-item-header">
              <div class="vs-queue-client-info" title="${escapeHtml(job.client_name)} (${escapeHtml(job.client_file_no)})">
                <svg class="i" style="width:14px;height:14px;stroke:var(--tx2);fill:none;vertical-align:middle;margin-right:4px;"><use href="#clients"/></svg>
                <strong style="color:#0f172a;">${escapeHtml(job.client_name)}</strong>
                <span class="muted" style="font-size:11px;font-weight:600;">(${escapeHtml(job.client_file_no)})</span>
              </div>
              <div style="display:flex;align-items:center;gap:6px;">
                <span class="${badgeClass}" style="font-size:10.5px;padding:2px 7px;">${job.status.toUpperCase()}</span>
                ${(isQueued || isProc) ? `
                  <button type="button" class="vs-queue-cancel-btn" onclick="window.fileSaveQueue.cancelJob('${job.id}')" title="Cancel this save job">
                    <svg class="i" style="width:11px;height:11px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:3px;"><use href="#close"/></svg>Cancel
                  </button>
                ` : `
                  <button type="button" class="vs-queue-remove-btn" onclick="window.fileSaveQueue.removeJob('${job.id}')" title="Dismiss">
                    <svg class="i" style="width:11px;height:11px;stroke:currentColor;fill:none;vertical-align:middle;"><use href="#close"/></svg>
                  </button>
                `}
              </div>
            </div>

            <div class="vs-queue-target-path">
              <svg class="i" style="width:14px;height:14px;color:#2563eb;" aria-hidden="true"><use href="#folder"/></svg>
              <span>Folder: <code>/${escapeHtml(job.target_folder || 'Client Root')}</code></span>
              <span class="muted">• ${job.period}</span>
            </div>

            <div class="vs-queue-status-line">
              <span class="muted" style="font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:280px;" title="${escapeHtml(statusText)}">
                ${isProc ? '<svg class="i" style="width:11px;height:11px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:2px;" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>' : (isComp ? '<svg class="i" style="width:11px;height:11px;stroke:#10b981;fill:none;vertical-align:middle;margin-right:2px;" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg>' : (isCanc ? '<svg class="i" style="width:11px;height:11px;stroke:#ef4444;fill:none;vertical-align:middle;margin-right:2px;" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="4.93" y1="4.93" x2="19.07" y2="19.07"/></svg>' : '<svg class="i" style="width:11px;height:11px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:2px;" viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>'))} ${statusText}
              </span>
              <strong style="font-size:11.5px;color:#1e1b4b;">${pct}%</strong>
            </div>

            <div class="vs-queue-progress-track">
              <div class="vs-queue-progress-fill ${isComp ? 'completed' : (isFail ? 'failed' : '')}" style="width: ${pct}%;"></div>
            </div>
          </div>
        `;
      }).join('');
    }
  }

  async processNext() {
    if (this.isWorking) return;
    const nextJob = this.jobs.find(j => j.status === 'queued' && !j.cancelled);
    if (!nextJob) {
      this.isWorking = false;
      this.notify();
      return;
    }

    this.isWorking = true;
    nextJob.status = 'processing';
    this.notify();

    try {
      const total = nextJob.files.length;
      if (total > 1) {
        nextJob.current_file_name = `Preparing ${total} files...`;
        this.notify();

        const preparedFiles = await Promise.all(nextJob.files.map(async (fileItem, idx) => {
          let b64 = fileItem.base64 || fileItem.file_base64;
          if (!b64 && !fileItem.staged_file_id && !fileItem.source_local_path && fileItem.fileObj) {
            b64 = await fileToBase64(fileItem.fileObj);
          }
          const fName = fileItem.name || (fileItem.fileObj && fileItem.fileObj.name) || `file_${idx+1}`;
          const fVis = (fileItem.client_visibility !== undefined) ? Boolean(fileItem.client_visibility) : Boolean(nextJob.client_visibility);
          return {
            document_name: fName,
            file_base64: b64,
            staged_file_id: fileItem.staged_file_id || undefined,
            staging_session_id: fileItem.staging_session_id || (window.saveStaging ? window.saveStaging.sessionId : undefined),
            source_local_path: fileItem.source_local_path || fileItem.localPath || '',
            source_url: fileItem.source_url || fileItem.url || '',
            downloadId: fileItem.downloadId,
            client_visibility: fVis
          };
        }));

        if (nextJob.cancelled) {
          nextJob.status = 'cancelled';
          nextJob.notify();
          return;
        }

        nextJob.current_file_name = `Saving ${total} files in fast batch...`;
        nextJob.progress_percent = 50;
        this.notify();

        const bulkPayload = {
          client_file_no: nextJob.client_file_no,
          service: 'General',
          period: nextJob.period,
          target_folder: nextJob.target_folder || '',
          relative_path: nextJob.target_folder || '',
          save_local: nextJob.save_local,
          save_drive: nextJob.save_drive,
          client_visibility: Boolean(nextJob.client_visibility),
          upload_practive: nextJob.upload_practive,
          files: preparedFiles
        };

        await api('/api/files/bulk-save', { method: 'POST', body: JSON.stringify(bulkPayload) });

        nextJob.completed_files = total;
        nextJob.progress_percent = 100;
        this.notify();
      } else if (total === 1) {
        // Single file fast path with inline server-side auto-unlock
        const fileItem = nextJob.files[0];
        const fileName = fileItem.name || (fileItem.fileObj && fileItem.fileObj.name) || 'file_1';
        nextJob.current_file_name = fileName;
        nextJob.progress_percent = 50;
        this.notify();

        let b64 = fileItem.base64 || fileItem.file_base64;
        if (!b64 && !fileItem.staged_file_id && !fileItem.source_local_path && fileItem.fileObj) {
          b64 = await fileToBase64(fileItem.fileObj);
        }

        if (nextJob.cancelled) {
          nextJob.status = 'cancelled';
          this.notify();
          return;
        }

        const fileVisibility = (fileItem.client_visibility !== undefined) ? Boolean(fileItem.client_visibility) : Boolean(nextJob.client_visibility);
        const payload = {
          client_file_no: nextJob.client_file_no,
          service: 'General',
          period: nextJob.period,
          document_name: fileName,
          file_base64: b64,
          staged_file_id: fileItem.staged_file_id || undefined,
          staging_session_id: fileItem.staging_session_id || (window.saveStaging ? window.saveStaging.sessionId : undefined),
          source_local_path: fileItem.source_local_path || fileItem.localPath || '',
          source_url: fileItem.source_url || fileItem.url || '',
          downloadId: fileItem.downloadId,
          save_local: nextJob.save_local,
          save_drive: nextJob.save_drive,
          client_visibility: fileVisibility,
          upload_practive: nextJob.upload_practive
        };

        if (nextJob.target_folder) {
          payload.target_folder = nextJob.target_folder;
          payload.relative_path = nextJob.target_folder;
        }

        await api('/api/save-document', { method: 'POST', body: JSON.stringify(payload) });

        nextJob.completed_files = 1;
        nextJob.progress_percent = 100;
        this.notify();
      }

      if (!nextJob.cancelled) {
        nextJob.status = 'completed';
        nextJob.progress_percent = 100;
        this.notify();
        if (window.saveStaging) {
          window.saveStaging.clearSession().catch(() => {});
        }
        try {
          notifyTaskComplete(`${nextJob.total_files} file(s) saved for ${nextJob.client_name}`);
        } catch (_) {}

        if (window._isRedirectedFromExt || window._originTabId) {
          const targetTabId = window._originTabId;
          try {
            api('/api/desktop/return_to_browser', {
              method: 'POST',
              body: JSON.stringify({ origin_tab_id: targetTabId })
            }).catch(() => {});
          } catch (_) {}
          window.postMessage({
            type: 'VS_SAVED_CLOSE_AND_RETURN',
            origin_tab_id: targetTabId
          }, '*');
          window._isRedirectedFromExt = false;
          window._originTabId = null;
        }
      }
    } catch (err) {
      nextJob.status = 'failed';
      nextJob.error = err.message || String(err);
      this.notify();
    } finally {
      this.isWorking = false;
      this.notify();
      // Continue next job in queue
      this.processNext();
    }
  }
}

// Global Singleton Instance
window.fileSaveQueue = new BackgroundFileSaveQueue();

// Global processor for incoming staging files from Companion Extension or External Drops
let incomingDrainInProgress = false;
async function processIncomingStaging(staging) {
  if (!staging || incomingDrainInProgress) return false;
  incomingDrainInProgress = true;
  try {
    const rawItems = (staging.files && Array.isArray(staging.files) && staging.files.length > 0)
      ? staging.files
      : (staging.bulk && Array.isArray(staging.bulk) && staging.bulk.length > 0)
        ? staging.bulk
        : (staging.single && (staging.single.filename || staging.single.name))
          ? [staging.single]
          : [];

    const hasFiles = rawItems.length > 0;
    if (!hasFiles && !staging.is_redirected) return false;

    if (staging.is_redirected || staging.origin_tab_id) {
      window._isRedirectedFromExt = true;
      if (staging.origin_tab_id) window._originTabId = staging.origin_tab_id;
    }

    // 1. Immediately dismiss startup intro animation if active
    if (typeof dismissStartupAnimationImmediately === 'function') {
      dismissStartupAnimationImmediately();
    }

    // 2. Extract files
    const newFiles = [];
    rawItems.forEach(item => {
      if (item && (item.filename || item.name)) {
        const fname = item.filename || item.name;
        const isPdf = Boolean(item.is_pdf || fname.toLowerCase().endsWith('.pdf'));
        newFiles.push({
          name: fname,
          filename: fname,
          size: item.size || item.fileSize || 0,
          type: item.mime || item.type || (isPdf ? 'application/pdf' : 'application/octet-stream'),
          _b64: item.file_base64 || item.base64 || item._b64 || '',
          base64: item.file_base64 || item.base64 || item._b64 || '',
          file_base64: item.file_base64 || item.base64 || item._b64 || '',
          staged_file_id: item.staged_file_id || null,
          staging_session_id: item.staging_session_id || null,
          badge: item.badge || 'Chrome Download',
          is_pdf: isPdf,
          source_local_path: item.source_local_path || item.localPath || item.local_path || '',
          source_url: item.source_url || item.url || item.sourceData?.url || '',
          downloadId: item.downloadId || item.download_id
        });
      }
    });

    // 3. Clear the server buffer immediately to avoid re-triggering
    try {
      await api('/api/staging/incoming/clear', { method: 'POST', body: '{}' });
    } catch (_) {}

    // 4. Ensure app is on the Save workspace
    if (typeof current !== 'undefined' && current !== 'save') {
      current = 'save';
      document.querySelectorAll('nav button').forEach(b => b.classList.toggle('active', b.dataset.page === 'save'));
      if (typeof save === 'function') save();
      window.location.hash = 'save';
    }

    // 5. Ingest into Save Files list
    if (newFiles.length > 0) {
      if (typeof window.saveAddIncomingFiles === 'function') {
        await window.saveAddIncomingFiles(newFiles);
      } else {
        window._pendingDroppedFiles = (window._pendingDroppedFiles || []).concat(newFiles);
      }
      const noticeEl = document.getElementById('result');
      if (noticeEl) {
        noticeEl.innerHTML = `<div class="notice" style="background:#f8fafc;border-color:#e2e8f0;color:#0f172a;font-weight:600;"><svg class="i" style="width:14px;height:14px;vertical-align:middle;margin-right:6px;"><use href="#dl"/></svg>${newFiles.length} file(s) received from Chrome Extension. Select a Client & Destination Folder to save.</div>`;
      }
      if (typeof showNativeToast === 'function') {
        showNativeToast(`Received ${newFiles.length} file(s) from Chrome Extension`, 'success');
      }
      return true;
    }
    return false;
  } finally {
    incomingDrainInProgress = false;
  }
}
window.processIncomingStaging = processIncomingStaging;

function save() {
  let selectedFiles = [];
  let canonicalTree = [];
  let navPath = '';
  let selectedTargetFolder = '';
  let isRedirectedFromExt = false;
  let originTabId = null;

  // Returning banner from PDF Studio
  let returnedBannerHtml = '';
  if (window.lastAppliedStagingResult) {
    const resFile = window.lastAppliedStagingResult;
    returnedBannerHtml = `
      <div class="stg-banner-returned" id="stg-banner-returned">
        <div style="display:flex;align-items:center;gap:10px;">
          <span style="display:flex;align-items:center;justify-content:center;width:24px;height:24px;border-radius:50%;background:#d1fae5;color:#059669;">
            <svg style="width:14px;height:14px;stroke:currentColor;fill:none;" viewBox="0 0 24 24"><polyline stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" points="20 6 9 17 4 12"/></svg>
          </span>
          <div>
            <div style="font-weight:700;color:#065f46;">Processed PDF returned to staging: <u>${escapeHtml(resFile.filename || 'document.pdf')}</u></div>
            <div style="font-size:11px;color:#047857;margin-top:2px;">Original selected PDF(s) replaced. All other staged files preserved. Ready to save to client.</div>
          </div>
        </div>
        <button type="button" class="btn-tiny" onclick="document.getElementById('stg-banner-returned')?.remove()" aria-label="Dismiss banner" style="display:inline-flex;align-items:center;justify-content:center;padding:4px 6px;"><svg class="i" style="width:12px;height:12px;"><use href="#close"/></svg></button>
      </div>
    `;
    window.lastAppliedStagingResult = null;
  }

  content.innerHTML = `
    <div class="glass card">
      ${returnedBannerHtml}
      <h1>Save Files</h1>
      <p class="muted">Upload and organize client documents: PDF, Excel, Word, CSV, ZIP, JSON, images, and other office files.</p>
      
      <!-- DRAG AND DROP ZONE -->
      <div id="save-dropzone" class="dropzone" style="border: 1px dashed var(--line); border-radius: 8px; padding: 28px 20px; text-align: center; background: #ffffff; cursor: pointer; transition: all 0.15s ease; margin-bottom: 16px;">
        <div style="margin-bottom: 8px;"><svg class="i" style="width:32px;height:32px;color:var(--tx);" aria-hidden="true"><use href="#upload"/></svg></div>
        <h3 style="margin: 0 0 6px 0; font-size: 15px; font-weight: 700; color: var(--tx);">Drag & Drop Documents Here</h3>
        <p style="margin: 0 0 12px 0; font-size: 12px; color: var(--muted);">PDF, Excel, Word, CSV, ZIP, JSON, Images</p>
        <span id="save-file-label" class="btn p" style="min-height:36px;font-size:12px;padding:0 16px;border-radius:8px;">Choose Files from Computer</span>
        <input type="file" id="pdf" multiple style="display:none;">
      </div>

      <!-- SELECTED FILES LIST -->
      <div id="selected-files-container" style="display:none;margin-bottom:18px;">
        <div style="font-size:12px;font-weight:700;color:var(--tx2);margin-bottom:8px;">Selected Documents:</div>
        <div id="selected-files-list" style="display:flex;flex-direction:column;gap:6px;"></div>
      </div>

      <!-- CLIENT & STORAGE -->
      <div class="grid" style="margin-top:0;">
        <div>
          <label>Select Client *</label>
          <input type="text" id="client-search-filter" placeholder="Search client by name or file no..." style="margin-bottom:6px;width:100%;padding:8px 12px;border-radius:8px;border:1px solid var(--line);background:#ffffff;font-size:12px;" />
          <select id="client">
            <option value="">Select client…</option>
            ${clients.map(c => `<option value="${escapeHtml(c.file_no)}">${escapeHtml(c.name)} (${escapeHtml(c.file_no)})</option>`).join('')}
          </select>
        </div>
        <div>
          <label>Storage Location</label>
          <select id="save-storage-kind">
            <option value="local">Local Storage</option>
            <option value="drive">Google Drive</option>
          </select>
        </div>
      </div>

      <!-- DIRECT FOLDER DESTINATION NAVIGATOR -->
      <div style="margin-top: 16px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
          <label style="margin:0;">Destination Folder *</label>
          <span id="web-folder-status-tag" style="font-size:11px;color:#2563eb;font-weight:700;">Client Folders</span>
        </div>
        
        <div id="web-selected-folder-box" style="background:var(--glass2);border:1px solid var(--line);border-radius:14px;padding:10px 16px;display:flex;align-items:center;justify-content:space-between;font-size:12px;margin-bottom:10px;">
          <div style="display:flex;align-items:center;gap:8px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
            <svg class="i" style="width:16px;height:16px;color:#2563eb;" aria-hidden="true"><use href="#folder"/></svg>
            <strong id="web-selected-folder-label" style="color:#2563eb;">/ (Client Root)</strong>
          </div>
          <button id="web-btn-reset-folder" type="button" class="btn" style="min-height:28px;padding:0 10px;font-size:11px;">Root</button>
        </div>

        <div id="web-folder-navigator" style="border:1px solid var(--line);border-radius:16px;background:var(--glass2);padding:12px;">
          <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;padding-bottom:8px;border-bottom:1px solid var(--line);gap:8px;flex-wrap:wrap;">
            <button id="web-folder-nav-up" type="button" class="btn" style="min-height:30px;font-size:11px;padding:2px 10px;">&larr; Up</button>
            <span id="web-folder-nav-crumb" style="font-size:12px;font-weight:600;color:var(--tx);flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">/ (Client Root)</span>
            <button id="web-folder-nav-add-folder" type="button" class="btn secondary" style="min-height:30px;font-size:11px;padding:2px 10px;display:inline-flex;align-items:center;gap:4px;" title="Create new subfolder in current directory">
              <svg class="i" style="width:13px;height:13px;" aria-hidden="true"><use href="#plus"/></svg>+ Add Folder
            </button>
            <button id="web-folder-nav-select-this" type="button" class="btn p" style="min-height:30px;font-size:11px;padding:2px 12px;"><svg class="i" aria-hidden="true"><use href="#check"/></svg>Select This Folder</button>
          </div>
          <div id="web-folder-nav-list" style="max-height:200px;overflow-y:auto;">
            <div style="padding:16px;font-size:12px;color:var(--muted);text-align:center;">Select a client above to view and pick folders</div>
          </div>
        </div>
      </div>

      <!-- STORAGE & PORTAL OPTIONS -->
      <div class="actions storage-options-row" style="margin-top:16px;display:flex;flex-wrap:wrap;gap:14px;align-items:center;">
        <label class="check"><input type="checkbox" id="save-local" checked> Save to local storage</label>
        
        <span id="save-drive-container" style="position:relative;display:inline-flex;align-items:center;">
          <label class="check" id="save-drive-label"><input type="checkbox" id="save-drive" checked> Copy to Google Drive (Office Storage)</label>
          <div id="save-drive-lock" class="glass-drive-lock-badge" style="display:none;" tabindex="0" role="button" aria-label="Google Drive Office storage is locked in Only Client mode">
            <span class="lock-icon"><svg class="i" style="width:13px;height:13px;stroke:currentColor;fill:none;vertical-align:middle;" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg></span>
            <span class="lock-text">Copy to Google Drive</span>
            <span class="lock-pill">Only Client</span>
            <div class="glass-drive-lock-tooltip">
              <div style="font-weight:800;color:#93c5fd;margin-bottom:4px;display:flex;align-items:center;gap:6px;">
                <svg class="i" style="width:13px;height:13px;stroke:currentColor;fill:none;vertical-align:middle;" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg> Google Drive Office Storage Locked
              </div>
              <div style="margin-bottom:6px;color:#e2e8f0;">
                <strong>Reason:</strong> Google Drive is currently configured in <strong>'Only Client'</strong> mode. Internal office files stay strictly on Local Storage.
              </div>
              <div style="border-top:1px solid rgba(255,255,255,0.15);padding-top:6px;font-size:11px;color:#94a3b8;">
                <strong><svg class="i" style="width:12px;height:12px;stroke:#fbbf24;fill:none;vertical-align:middle;margin-right:3px;" viewBox="0 0 24 24"><path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-7 7c0 2.5 1.5 4.5 3 6h8c1.5-1.5 3-3.5 3-6a7 7 0 0 0-7-7z"/></svg>How to Unlock:</strong><br>
                Go to the <strong>Setup</strong> tab and switch Google Drive mode to <em>'Use Google Drive for backup And Client'</em> or <em>'Only Backup'</em>.<br>
                <em>(Shared files can still be saved directly to the Client Portal using the per-file checkbox in the list above.)</em>
              </div>
            </div>
          </div>
        </span>

        <label class="check"><input type="checkbox" id="practive"> Queue visible Practive upload</label>
      </div>

      <div class="actions" style="margin-top:16px;">
        <button class="primary" id="save-document" style="padding:10px 24px;font-size:13px;">Save Documents</button>
      </div>

      <div id="result"></div>
    </div>
  `;

  const field = id => document.getElementById(id);
  const dropzone = field('save-dropzone');
  const fileInput = field('pdf');
  const filesContainer = field('selected-files-container');
  const filesList = field('selected-files-list');
  const fileLabel = field('save-file-label');
  const clientSearchFilter = field('client-search-filter');
  const clientSelect = field('client');
  const storageSelect = field('save-storage-kind');
  const folderCrumb = field('web-folder-nav-crumb');
  const folderListEl = field('web-folder-nav-list');
  const selectedFolderLabel = field('web-selected-folder-label');
  const resetFolderBtn = field('web-btn-reset-folder');
  const navUpBtn = field('web-folder-nav-up');
  const selectThisBtn = field('web-folder-nav-select-this');
  const result = field('result');

  const syncDriveModeOption = () => {
    const isOnlyClient = settings.google_drive_mode === 'only_client';
    const isDisabled = settings.google_drive_mode === 'disabled';
    const driveLabel = field('save-drive-label');
    const driveLock = field('save-drive-lock');
    const driveInput = field('save-drive');

    if (!driveLabel || !driveLock || !driveInput) return;

    if (isOnlyClient || isDisabled) {
      driveLabel.style.display = 'none';
      driveLock.style.display = 'inline-flex';
      driveInput.disabled = true;
      driveInput.checked = false;
    } else {
      driveLabel.style.display = 'inline-flex';
      driveLock.style.display = 'none';
      driveInput.disabled = false;
    }
  };
  syncDriveModeOption();

  function renderClientOptions(query = '') {
    const q = query.trim().toLowerCase();
    const filtered = clients.filter(c => !q || (c.name || '').toLowerCase().includes(q) || (c.file_no || '').toLowerCase().includes(q));
    clientSelect.innerHTML = '<option value="">Select client…</option>' +
      filtered.map(c => `<option value="${escapeHtml(c.file_no)}">${escapeHtml(c.name)} (${escapeHtml(c.file_no)})</option>`).join('');
    if (clientSelect._glassDropdown) {
      clientSelect._glassDropdown.rebuild();
    }
  }

  if (clientSearchFilter) {
    let clientSearchDebounce = null;
    clientSearchFilter.oninput = (e) => {
      const val = e.target.value;
      clearTimeout(clientSearchDebounce);
      clientSearchDebounce = setTimeout(() => renderClientOptions(val), 150);
    };
  }

  async function inspectAndAutoUnlockFile(file, clientFileNo) {
    if (!file.name.toLowerCase().endsWith('.pdf')) {
      file.is_pdf = false;
      file.is_encrypted = false;
      file.is_unlocked = true;
      return;
    }
    file.is_pdf = true;
    if (!file.base64 && file.fileObj) {
      try {
        file.base64 = await fileToBase64(file.fileObj);
      } catch (_) {}
    }
    if (!file.base64) return;

    try {
      const detect = await api('/api/pdf/detect', {
        method: 'POST',
        body: JSON.stringify({ client_file_no: clientFileNo || '', file_base64: file.base64 })
      });
      file.is_encrypted = Boolean(detect && detect.is_encrypted);
      if (!file.is_encrypted) {
        file.is_unlocked = true;
        file.show_unlock_panel = false;
        file.unlock_error = null;
      } else {
        // Locked PDF -> try all saved client passwords
        if (clientFileNo) {
          try {
            const unlockRes = await api('/api/pdf/unlock', {
              method: 'POST',
              body: JSON.stringify({ client_file_no: clientFileNo, file_base64: file.base64, auto_try_saved: true })
            });
            if (unlockRes && unlockRes.ok && unlockRes.output_base64) {
              file.is_unlocked = true;
              file.base64 = unlockRes.output_base64;
              file.matched_label = unlockRes.matched_credential_label || 'Saved Password';
              file.show_unlock_panel = false;
              file.unlock_error = null;
            } else {
              file.is_unlocked = false;
              file.show_unlock_panel = true;
            }
          } catch (e) {
            file.is_unlocked = false;
            file.show_unlock_panel = true;
          }
        } else {
          file.is_unlocked = false;
          file.show_unlock_panel = true;
        }
      }
    } catch (e) {
      console.warn('PDF inspection error:', e);
    }
  }

  async function addIncomingFiles(newFilesList) {
    if (!newFilesList || !newFilesList.length) return;
    const startIndex = selectedFiles.length;
    for (const f of newFilesList) {
      const isPdf = Boolean(f.is_pdf || (f.name || f.filename || '').toLowerCase().endsWith('.pdf'));
      let stagedFileId = f.staged_file_id || null;
      let badge = f.badge || (f.source_local_path ? 'Chrome Download' : null);

      // Check if file is already in selectedFiles by staged_file_id or source_local_path
      const isDuplicate = selectedFiles.some(sf => 
        (stagedFileId && sf.staged_file_id === stagedFileId) ||
        (f.source_local_path && sf.source_local_path === f.source_local_path)
      );
      if (isDuplicate) continue;

      // Staging to disk for persistent session (only if not already staged)
      if (!stagedFileId && window.saveStaging) {
        try {
          if (!window.saveStaging.isInitialized || !window.saveStaging.sessionId) {
            await window.saveStaging.init();
          }
          const fileObj = f.fileObj || (f instanceof File ? f : null);
          if (fileObj) {
            const staged = await window.saveStaging.addFileDirect(fileObj, f.name || fileObj.name);
            if (staged) {
              stagedFileId = staged.staged_file_id;
              badge = staged.badge || null;
            }
          } else if (f.base64 || f.file_base64 || f._b64 || f.source_local_path) {
            const b64 = f.base64 || f.file_base64 || f._b64 || '';
            const res = await api(`/api/staging/sessions/${encodeURIComponent(window.saveStaging.sessionId)}/files`, {
              method: 'POST',
              body: JSON.stringify({
                original_name: f.name || f.filename || 'document.pdf',
                base64: b64,
                source_local_path: f.source_local_path || f.localPath || '',
                type: f.type || (isPdf ? 'application/pdf' : 'application/octet-stream'),
                size: f.size || 0
              })
            });
            if (res && res.file) {
              stagedFileId = res.file.staged_file_id;
              badge = res.file.badge || null;
              window.saveStaging.manifest.files.push(res.file);
            }
          }
        } catch (e) {
          console.warn('[Staging] Disk staging warning:', e);
        }
      }

      // Ensure window.saveStaging manifest knows about this file if staged
      if (window.saveStaging && stagedFileId) {
        if (!window.saveStaging.manifest.files) window.saveStaging.manifest.files = [];
        const inManifest = window.saveStaging.manifest.files.some(mf => mf.staged_file_id === stagedFileId);
        if (!inManifest) {
          window.saveStaging.manifest.files.push({
            staged_file_id: stagedFileId,
            filename: f.name || f.filename || 'document.pdf',
            name: f.name || f.filename || 'document.pdf',
            size: f.size || 0,
            is_pdf: isPdf,
            pdf_selected: false,
            badge: badge || 'Chrome Download'
          });
        }
      }

      const item = {
        staged_file_id: stagedFileId,
        staging_session_id: f.staging_session_id || (window.saveStaging ? window.saveStaging.sessionId : null),
        name: f.name || f.filename || 'document.pdf',
        size: f.size || (f.fileObj ? f.fileObj.size : 0),
        fileObj: f.fileObj || (f instanceof File ? f : null),
        base64: f.base64 || f.file_base64 || f._b64 || '',
        client_visibility: f.client_visibility !== undefined ? Boolean(f.client_visibility) : false,
        is_pdf: isPdf,
        pdf_selected: false,
        badge: badge,
        is_encrypted: isPdf ? null : false,
        is_unlocked: !isPdf,
        matched_label: null,
        show_unlock_panel: false,
        unlock_error: null,
        entered_password: '',
        source_local_path: f.source_local_path || f.localPath || '',
        source_url: f.source_url || f.url || '',
        downloadId: f.downloadId
      };
      selectedFiles.push(item);
    }
    renderSelectedFiles();

    // Inspect newly added files in background
    for (let i = startIndex; i < selectedFiles.length; i++) {
      const item = selectedFiles[i];
      if (item && item.is_pdf && item.is_encrypted === null) {
        await inspectAndAutoUnlockFile(item, clientSelect.value);
        renderSelectedFiles();
      }
    }
  }

  // Expose global handler and drain any files dropped onto the window before Save tab opened
  window.saveAddIncomingFiles = addIncomingFiles;
  if (window._pendingDroppedFiles && window._pendingDroppedFiles.length > 0) {
    const pendingFiles = window._pendingDroppedFiles;
    window._pendingDroppedFiles = null;
    setTimeout(() => {
      addIncomingFiles(pendingFiles);
    }, 80);
  }

  // Initialize staging session and rehydrate if files already exist
  if (window.saveStaging) {
    window.saveStaging.init().then(() => {
      const staged = window.saveStaging.getFiles();
      if (staged && staged.length > 0 && selectedFiles.length === 0) {
        staged.forEach(f => {
          selectedFiles.push({
            staged_file_id: f.staged_file_id,
            staging_session_id: window.saveStaging.sessionId,
            name: f.filename,
            size: f.size,
            is_pdf: Boolean(f.is_pdf),
            pdf_selected: Boolean(f.pdf_selected),
            badge: f.badge || null,
            client_visibility: f.client_visibility !== undefined ? Boolean(f.client_visibility) : false,
            is_encrypted: f.is_pdf ? null : false,
            is_unlocked: !f.is_pdf,
            matched_label: null,
            show_unlock_panel: false,
            unlock_error: null,
            entered_password: '',
            source_local_path: '',
            source_url: '',
            downloadId: null
          });
        });
        renderSelectedFiles();
      }
    }).catch(e => console.warn('[Staging] Init error:', e));
  }

  // Check incoming staging buffer from Chrome Extension
  if (typeof window.processIncomingStaging === 'function' && !incomingDrainInProgress) {
    api('/api/staging/incoming?drain=1').then(stageRes => {
      const hasFiles = stageRes && stageRes.ok && (
        (stageRes.count && stageRes.count > 0) ||
        (stageRes.staging && (
          (stageRes.staging.files && stageRes.staging.files.length > 0) ||
          (stageRes.staging.bulk && stageRes.staging.bulk.length > 0) ||
          (stageRes.staging.single && (stageRes.staging.single.filename || stageRes.staging.single.name)) ||
          stageRes.staging.is_redirected
        ))
      );
      if (hasFiles) {
        window.processIncomingStaging(stageRes.staging || stageRes);
      }
    }).catch(() => {});
  }

  function updateFolderDisplay() {
    if (selectedTargetFolder) {
      selectedFolderLabel.textContent = '/' + selectedTargetFolder;
      selectedFolderLabel.style.color = '#2563eb';
      resetFolderBtn.style.display = 'inline-block';
    } else {
      selectedFolderLabel.textContent = '/ (Client Root)';
      selectedFolderLabel.style.color = '#1e40af';
      resetFolderBtn.style.display = 'none';
    }
  }

  function renderSelectedFiles() {
    if (!selectedFiles.length) {
      filesContainer.style.display = 'none';
      fileLabel.textContent = 'Choose Files from Computer';
      return;
    }
    filesContainer.style.display = 'block';
    fileLabel.textContent = `${selectedFiles.length} file(s) selected`;

    const allPortalChecked = selectedFiles.length > 0 && selectedFiles.every(f => f.client_visibility === true);
    const pdfFiles = selectedFiles.filter(f => f.is_pdf);
    const selectedPdfs = selectedFiles.filter(f => f.is_pdf && f.pdf_selected);
    const allPdfsSelected = pdfFiles.length > 0 && selectedPdfs.length === pdfFiles.length;

    filesList.innerHTML = `
      <!-- PDF Studio Master Staging Bar -->
      <div class="save-staging-toolbar">
        <div style="display:flex;align-items:center;gap:12px;">
          <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;font-weight:700;color:#1e40af;cursor:${pdfFiles.length > 0 ? 'pointer' : 'not-allowed'};margin:0;">
            <input type="checkbox" id="master-pdf-select-check" ${allPdfsSelected ? 'checked' : ''} ${pdfFiles.length === 0 ? 'disabled' : ''} style="accent-color:#2563eb;cursor:${pdfFiles.length > 0 ? 'pointer' : 'not-allowed'};">
            <span>Select PDFs (${selectedPdfs.length}/${pdfFiles.length})</span>
          </label>
          <span style="font-size:11.5px;color:var(--muted);">Select PDF(s) to edit in PDF Studio</span>
        </div>
        <div>
          ${selectedPdfs.length > 0 ? `
            <button type="button" class="btn-open-pdf-studio" id="btn-open-pdf-studio" title="Send selected PDF(s) into PDF Studio">
              <span><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#file"/></svg>Open in PDF Studio</span>
              <span style="background:rgba(255,255,255,0.3);padding:1px 7px;border-radius:10px;font-size:11px;font-weight:800;">${selectedPdfs.length}</span>
            </button>
          ` : ''}
        </div>
      </div>

      <div class="vs-files-table-header">
        <div style="width:36px;text-align:center;">Edit</div>
        <div style="flex:1;">Files (${selectedFiles.length})</div>
        <div style="display:flex;align-items:center;gap:18px;">
          <div style="display:inline-flex;align-items:center;gap:8px;" title="Toggle Client Portal access for all files">
            <span style="font-size:11.5px;font-weight:700;color:var(--tx);"><svg class="i" style="width:13px;height:13px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#drive"/></svg>Client Portal (All):</span>
            ${window.GlassUI && window.GlassUI.renderPillSwitch ? window.GlassUI.renderPillSwitch({
              id: 'master-portal-pill',
              className: 'master-portal-pill-input',
              checked: allPortalChecked,
              title: 'Toggle Client Portal access for all files'
            }) : `
              <label class="g-pill-sw" title="Toggle Client Portal access for all files">
                <input type="checkbox" id="master-portal-pill" class="g-pill-input master-portal-pill-input" ${allPortalChecked ? 'checked' : ''} />
                <span class="g-pill-track">
                  <span class="g-pill-lbl y">YES</span>
                  <span class="g-pill-lbl n">NO</span>
                  <span class="g-pill-thumb">
                    <svg class="tk" viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>
                    <svg class="cr" viewBox="0 0 24 24"><path d="M6 6l12 12M6 18L18 6"/></svg>
                  </span>
                </span>
              </label>
            `}
          </div>
          <span style="font-size:11px;color:var(--muted);width:95px;text-align:center;">Security</span>
          <span style="width:24px;"></span>
        </div>
      </div>

      <div class="vs-files-scroll-container">
        ${selectedFiles.map((file, idx) => {
          const isPdf = file.is_pdf || file.name.toLowerCase().endsWith('.pdf');
          const sizeStr = file.size ? `${(file.size / 1024).toFixed(1)} KB` : '';
          const isPortal = file.client_visibility === true;

          let lockBadgeHtml = '';
          if (!isPdf) {
            lockBadgeHtml = `<span class="vs-pdf-status-glass-badge unlocked" title="Non-PDF file"><svg class="i" style="width:11px;height:11px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:2px;" viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>Ready</span>`;
          } else if (file.is_encrypted === null) {
            lockBadgeHtml = `<span class="vs-pdf-status-glass-badge checking"><svg class="i" style="width:11px;height:11px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:2px;" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>Checking...</span>`;
          } else if (!file.is_encrypted || file.is_unlocked) {
            const badgeTitle = file.matched_label ? `Auto-unlocked with: ${file.matched_label}` : 'File is unlocked and ready to save';
            lockBadgeHtml = `<span class="vs-pdf-status-glass-badge unlocked" title="${escapeHtml(badgeTitle)}"><svg class="i" style="width:11px;height:11px;stroke:#10b981;fill:none;vertical-align:middle;margin-right:2px;" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 9.9-1"/></svg>${file.matched_label ? 'Auto-Unlocked' : 'Unlocked'}</span>`;
          } else {
            lockBadgeHtml = `
              <span class="vs-pdf-status-glass-badge locked btn-toggle-unlock-drawer" data-idx="${idx}" title="PDF is locked. Click to enter password">
                <svg class="i" style="width:11px;height:11px;stroke:#ef4444;fill:none;vertical-align:middle;margin-right:2px;" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>Locked
              </span>
            `;
          }

          const fileIconSvg = (window.GlassUI && window.GlassUI.renderFileIcon)
            ? window.GlassUI.renderFileIcon(file.name, 36)
            : `<svg class="i" style="width:24px;height:24px;stroke:var(--tx2);fill:none;"><use href="#file"/></svg>`;

          const pillToggleHtml = (window.GlassUI && window.GlassUI.renderPillSwitch)
            ? window.GlassUI.renderPillSwitch({
                className: 'file-portal-pill-input',
                dataAttrs: `data-idx="${idx}"`,
                checked: isPortal,
                title: 'Toggle Client Portal access for this file'
              })
            : `
              <label class="g-pill-sw" title="Toggle Client Portal access for this file">
                <input type="checkbox" class="g-pill-input file-portal-pill-input" data-idx="${idx}" ${isPortal ? 'checked' : ''} />
                <span class="g-pill-track">
                  <span class="g-pill-lbl y">YES</span>
                  <span class="g-pill-lbl n">NO</span>
                  <span class="g-pill-thumb">
                    <svg class="tk" viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>
                    <svg class="cr" viewBox="0 0 24 24"><path d="M6 6l12 12M6 18L18 6"/></svg>
                  </span>
                </span>
              </label>
            `;

          return `
            <div class="vs-file-item-card">
              <div class="vs-file-row">
                <div style="width:36px;display:flex;align-items:center;justify-content:center;">
                  ${isPdf ? `
                    <input type="checkbox" class="file-pdf-select-check" data-idx="${idx}" ${file.pdf_selected ? 'checked' : ''} style="cursor:pointer;accent-color:#2563eb;width:16px;height:16px;" title="Select this PDF for PDF Studio">
                  ` : `
                    <span class="stg-badge non-pdf" title="Non-PDF files cannot be opened in PDF Studio">N/A</span>
                  `}
                </div>

                <div class="vs-file-meta">
                  <div class="glass-file-icon-wrap" style="width:36px;height:36px;display:flex;align-items:center;justify-content:center;">
                    ${fileIconSvg}
                  </div>
                  <div class="vs-file-name-block">
                    <div style="display:flex;align-items:center;gap:6px;">
                      <strong style="color:var(--ink);font-size:12.5px;">${escapeHtml(file.name)}</strong>
                      ${file.badge ? `<span class="stg-badge processed" title="Processed in PDF Studio">${escapeHtml(file.badge)}</span>` : ''}
                    </div>
                    <span style="color:var(--muted);font-size:11px;">${sizeStr}</span>
                  </div>
                </div>

                <div class="vs-file-actions-group">
                  <button type="button" class="btn-ai-rename-chip btn-ai-rename-staged" data-idx="${idx}" title="Analyze document contents and propose standardized name"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#ai"/></svg>AI Rename</button>

                  <div style="display:inline-flex;align-items:center;gap:6px;" title="Save this file into the Client's Google Drive Portal">
                    <span style="font-size:11px;font-weight:700;color:var(--muted);">Portal:</span>
                    ${pillToggleHtml}
                  </div>

                  <div style="width:95px;display:flex;justify-content:center;">
                    ${lockBadgeHtml}
                  </div>

                  <button type="button" class="btn-remove-file" data-idx="${idx}" title="Remove file" style="background:transparent;border:0;color:#ef4444;cursor:pointer;font-weight:700;font-size:16px;line-height:1;padding:4px 6px;border-radius:6px;">×</button>
                </div>
              </div>

              ${(file.show_unlock_panel && isPdf && !file.is_unlocked) ? `
                <div class="vs-inline-unlock-drawer">
                  <span style="font-size:11.5px;font-weight:700;color:#92400e;display:flex;align-items:center;gap:4px;">
                    <svg class="i" style="width:13px;height:13px;stroke:#d97706;fill:none;vertical-align:middle;" viewBox="0 0 24 24"><path d="M21 2l-2 2m-1.5 1.5L16 7l-4 4-2-2-4 4 2 2-2 2-2-2-2 2 3 3 6-6 4-4 1.5-1.5z"/><circle cx="7.5" cy="16.5" r="1.5"/></svg> Enter PDF Password:
                  </span>
                  <input type="password" class="inline-pdf-pw-input" data-idx="${idx}" placeholder="Password for this PDF..." value="${escapeHtml(file.entered_password || '')}" style="flex:1;min-width:140px;padding:4px 8px;font-size:12px;border:1px solid #d97706;border-radius:6px;background:#fff;">
                  <button type="button" class="btn-inline-unlock primary btn-sm" data-idx="${idx}" style="font-size:11px;font-weight:700;padding:4px 12px;background:#d97706;border-color:#b45309;color:#fff;">Unlock & Remember</button>
                  ${file.unlock_error ? `<div style="width:100%;color:#dc2626;font-size:11px;font-weight:700;margin-top:2px;"><svg class="i" style="width:12px;height:12px;stroke:#dc2626;fill:none;vertical-align:middle;margin-right:3px;"><use href="#alert"/></svg>${escapeHtml(file.unlock_error)}</div>` : ''}
                </div>
              ` : ''}
            </div>
          `;
        }).join('')}
      </div>
    `;

    // Master PDF select check
    const masterPdfCheck = filesList.querySelector('#master-pdf-select-check');
    if (masterPdfCheck && !masterPdfCheck.disabled) {
      masterPdfCheck.onchange = () => {
        const val = masterPdfCheck.checked;
        selectedFiles.forEach(f => {
          if (f.is_pdf) {
            f.pdf_selected = val;
            if (window.saveStaging && f.staged_file_id) {
              window.saveStaging.toggleFilePdfSelection(f.staged_file_id, val);
            }
          }
        });
        renderSelectedFiles();
      };
    }

    // Individual PDF select check
    filesList.querySelectorAll('.file-pdf-select-check').forEach(chk => {
      chk.onchange = () => {
        const idx = Number(chk.dataset.idx);
        if (selectedFiles[idx]) {
          selectedFiles[idx].pdf_selected = chk.checked;
          if (window.saveStaging && selectedFiles[idx].staged_file_id) {
            window.saveStaging.toggleFilePdfSelection(selectedFiles[idx].staged_file_id, chk.checked);
          }
          renderSelectedFiles();
        }
      };
    });

    // Open in PDF Studio button
    const openPdfStudioBtn = filesList.querySelector('#btn-open-pdf-studio');
    if (openPdfStudioBtn) {
      openPdfStudioBtn.onclick = async () => {
        const origHtml = openPdfStudioBtn.innerHTML;
        try {
          if (window.saveStaging) {
            openPdfStudioBtn.disabled = true;
            openPdfStudioBtn.style.opacity = '0.7';
            openPdfStudioBtn.innerHTML = '<span>⏳ Opening in PDF Studio...</span>';
            await window.saveStaging.openPdfStudioWithSelected();
          }
        } catch (err) {
          alert('Could not open PDF Studio: ' + err.message);
        } finally {
          if (openPdfStudioBtn) {
            openPdfStudioBtn.disabled = false;
            openPdfStudioBtn.style.opacity = '1';
            openPdfStudioBtn.innerHTML = origHtml;
          }
        }
      };
    }

    // Master portal sliding pill switch handler
    const masterPill = filesList.querySelector('#master-portal-pill');
    if (masterPill) {
      masterPill.onchange = () => {
        const val = masterPill.checked;
        selectedFiles.forEach(f => { f.client_visibility = val; });
        renderSelectedFiles();
      };
    }

    // Individual portal sliding pill switch handler
    filesList.querySelectorAll('.file-portal-pill-input').forEach(chk => {
      chk.onchange = () => {
        const idx = Number(chk.dataset.idx);
        if (selectedFiles[idx]) {
          selectedFiles[idx].client_visibility = chk.checked;
          const allChecked = selectedFiles.length > 0 && selectedFiles.every(f => f.client_visibility === true);
          const masterEl = filesList.querySelector('#master-portal-pill');
          if (masterEl) masterEl.checked = allChecked;
        }
      };
    });

    // Toggle unlock drawer on badge click
    filesList.querySelectorAll('.btn-toggle-unlock-drawer').forEach(badge => {
      badge.onclick = () => {
        const idx = Number(badge.dataset.idx);
        if (selectedFiles[idx]) {
          selectedFiles[idx].show_unlock_panel = !selectedFiles[idx].show_unlock_panel;
          renderSelectedFiles();
        }
      };
    });

    // Inline unlock handler
    filesList.querySelectorAll('.btn-inline-unlock').forEach(btn => {
      btn.onclick = async () => {
        const idx = Number(btn.dataset.idx);
        const item = selectedFiles[idx];
        if (!item) return;
        const pwInput = filesList.querySelector(`.inline-pdf-pw-input[data-idx="${idx}"]`);
        const enteredPw = (pwInput ? pwInput.value : '').trim();
        if (!enteredPw) {
          item.unlock_error = 'Please enter password.';
          renderSelectedFiles();
          return;
        }
        item.entered_password = enteredPw;
        btn.disabled = true;
        btn.textContent = 'Unlocking...';

        try {
          if (!item.base64 && item.fileObj) {
            item.base64 = await fileToBase64(item.fileObj);
          }
          const unlockRes = await api('/api/pdf/unlock', {
            method: 'POST',
            body: JSON.stringify({
              client_file_no: clientSelect.value || '',
              file_base64: item.base64,
              password: enteredPw,
              remember_password: true,
              label: `${item.name.replace(/\.pdf$/i, '')} Password`
            })
          });

          if (unlockRes && unlockRes.ok && unlockRes.output_base64) {
            item.is_unlocked = true;
            item.is_encrypted = false;
            item.base64 = unlockRes.output_base64;
            item.matched_label = 'Entered Password (Saved)';
            item.show_unlock_panel = false;
            item.unlock_error = null;
            renderSelectedFiles();
          } else {
            item.unlock_error = 'Could not unlock PDF. Please verify password.';
            renderSelectedFiles();
          }
        } catch (err) {
          item.unlock_error = err.message || 'Incorrect password.';
          renderSelectedFiles();
        }
      };
    });

    // Enter key in password input
    filesList.querySelectorAll('.inline-pdf-pw-input').forEach(inp => {
      inp.onkeydown = (e) => {
        if (e.key === 'Enter') {
          const idx = inp.dataset.idx;
          const unlockBtn = filesList.querySelector(`.btn-inline-unlock[data-idx="${idx}"]`);
          if (unlockBtn) unlockBtn.click();
        }
      };
    });

    // AI Rename Staged File handler
    filesList.querySelectorAll('.btn-ai-rename-staged').forEach(btn => {
      btn.onclick = async () => {
        const idx = Number(btn.dataset.idx);
        const item = selectedFiles[idx];
        if (!item) return;

        // Active client context from dropdown
        const selectedClientOption = clientSelect && clientSelect.selectedOptions ? clientSelect.selectedOptions[0] : null;
        const currentClientName = selectedClientOption ? (selectedClientOption.text.split('—')[0] || selectedClientOption.text).trim() : null;

        if (window.aiAutoRenamer) {
          await window.aiAutoRenamer.triggerRename({
            staged_file_id: item.staged_file_id,
            staging_session_id: item.staging_session_id || (window.saveStaging ? window.saveStaging.sessionId : null),
            original_name: item.name,
            client_name: currentClientName,
            client_file_no: clientSelect ? clientSelect.value : null,
            onRenamed: (newName) => {
              item.name = newName;
              if (item.fileObj) {
                try { Object.defineProperty(item.fileObj, 'name', { value: newName, configurable: true }); } catch(_) {}
              }
              renderSelectedFiles();
            }
          });
        }
      };
    });

    // Remove file handler
    filesList.querySelectorAll('.btn-remove-file').forEach(btn => {
      btn.onclick = async () => {
        const idx = Number(btn.dataset.idx);
        const item = selectedFiles[idx];
        if (item && item.staged_file_id && window.saveStaging) {
          await window.saveStaging.removeFile(item.staged_file_id);
        }
        selectedFiles.splice(idx, 1);
        renderSelectedFiles();
      };
    });
  }

  dropzone.onclick = () => fileInput.click();
  dropzone.ondragover = e => {
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
    dropzone.style.background = 'rgba(238, 242, 255, 0.9)';
    dropzone.style.borderColor = '#4968ed';
  };
  dropzone.ondragleave = () => {
    dropzone.style.background = 'rgba(255, 255, 255, 0.55)';
    dropzone.style.borderColor = 'rgba(112, 126, 187, 0.4)';
  };
  dropzone.ondrop = e => {
    e.preventDefault();
    e.stopPropagation();
    dropzone.style.background = 'rgba(255, 255, 255, 0.55)';
    dropzone.style.borderColor = 'rgba(112, 126, 187, 0.4)';
    const overlay = document.getElementById('vs-global-drop-overlay');
    if (overlay) overlay.classList.remove('active');
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      addIncomingFiles(Array.from(e.dataTransfer.files));
      showNativeToast(`Added ${e.dataTransfer.files.length} document(s) to Save workspace`, 'success');
    }
  };
  fileInput.onchange = () => {
    if (fileInput.files && fileInput.files.length > 0) {
      addIncomingFiles(Array.from(fileInput.files));
    }
  };

  async function loadTree(fno) {
    if (!fno) {
      canonicalTree = [];
      navPath = '';
      renderNav();
      return;
    }
    folderListEl.innerHTML = '<div style="padding:14px;font-size:12px;color:var(--muted);text-align:center;">Loading folder structure...</div>';
    try {
      const storageKind = storageSelect.value;
      const res = await api(`/api/client-folders/${encodeURIComponent(fno)}/tree?storage_kind=${storageKind}`);
      canonicalTree = res?.tree || [];
      navPath = '';
      renderNav();
    } catch (err) {
      canonicalTree = [];
      folderListEl.innerHTML = `<div style="padding:14px;font-size:12px;color:#dc2626;text-align:center;">Cannot load folders: ${escapeHtml(err.message)}</div>`;
    }
  }

  function findSubNode(nodes, p) {
    if (!p) return { children: nodes };
    const parts = p.split('/');
    let curr = nodes;
    let target = null;
    for (const part of parts) {
      if (!curr) return null;
      target = curr.find(n => n.name === part && n.type === 'folder');
      if (!target) return null;
      curr = target.children;
    }
    return target;
  }

  function renderNav() {
    folderCrumb.textContent = navPath ? `/${navPath}` : '/ (Client Root)';
    navUpBtn.disabled = !navPath;

    if (!clientSelect.value) {
      folderListEl.innerHTML = '<div style="padding:16px;font-size:12px;color:var(--muted);text-align:center;">Please select a client above to view folders.</div>';
      return;
    }

    const node = findSubNode(canonicalTree, navPath);
    const folders = (node && node.children) ? node.children.filter(n => n.type === 'folder' && !(n.name || '').toLowerCase().includes('client shared folder') && !(n.relative_path || '').toLowerCase().includes('client shared folder')) : [];

    if (folders.length === 0) {
      folderListEl.innerHTML = `
        <div style="padding:14px;font-size:12px;color:var(--muted);text-align:center;">
          No subfolders here.<br>
          <button type="button" id="web-empty-select-btn" class="primary btn-sm" style="margin-top:8px;font-size:11px;font-weight:700;">
            <svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;"><use href="#check"/></svg>Use ${escapeHtml(navPath ? '/' + navPath : 'Client Root')}
          </button>
        </div>
      `;
      const emptyBtn = folderListEl.querySelector('#web-empty-select-btn');
      if (emptyBtn) {
        emptyBtn.onclick = () => {
          selectedTargetFolder = navPath;
          updateFolderDisplay();
        };
      }
      return;
    }

    folderListEl.innerHTML = folders.map(f => {
      const subCount = (f.children && Array.isArray(f.children)) ? f.children.filter(n => n.type === 'folder').length : 0;
      const itemPath = navPath ? `${navPath}/${f.name}` : f.name;
      return `
        <div style="display:flex;align-items:center;justify-content:space-between;padding:8px 12px;margin:3px 0;border-radius:10px;background:rgba(255,255,255,0.7);border:1px solid var(--line);font-size:12px;">
          <div class="web-folder-name-btn" data-path="${escapeHtml(itemPath)}" style="cursor:pointer;flex:1;display:flex;align-items:center;gap:6px;">
            <svg class="i" style="width:14px;height:14px;color:#2563eb;" aria-hidden="true"><use href="#folder"/></svg>
            <strong>${escapeHtml(f.name)}</strong>
            ${subCount > 0 ? `<small style="color:var(--muted);">(${subCount})</small>` : ''}
          </div>
          <div style="display:flex;gap:6px;">
            <button type="button" class="web-folder-select-btn" data-path="${escapeHtml(itemPath)}" style="font-size:11px;padding:3px 10px;background:#4968ed;color:#fff;border:0;border-radius:8px;cursor:pointer;font-weight:700;">Select</button>
            ${subCount > 0 ? `<button type="button" class="web-folder-open-btn" data-path="${escapeHtml(itemPath)}" style="font-size:11px;padding:3px 10px;background:#eef2ff;color:#334155;border:1px solid var(--line);border-radius:8px;cursor:pointer;font-weight:700;">Open ›</button>` : ''}
          </div>
        </div>
      `;
    }).join('');

    folderListEl.querySelectorAll('.web-folder-select-btn').forEach(btn => {
      btn.onclick = (e) => {
        e.stopPropagation();
        selectedTargetFolder = btn.getAttribute('data-path') || '';
        updateFolderDisplay();
      };
    });

    folderListEl.querySelectorAll('.web-folder-open-btn, .web-folder-name-btn').forEach(el => {
      el.onclick = () => {
        navPath = el.getAttribute('data-path') || '';
        selectedTargetFolder = navPath;
        updateFolderDisplay();
        renderNav();
      };
    });
  }

  clientSelect.onchange = async () => {
    selectedTargetFolder = '';
    navPath = '';
    updateFolderDisplay();
    const fno = clientSelect.value;
    if (fno) {
      loadTree(fno);
      // Auto-try all currently locked PDFs with the newly selected client's saved passwords!
      let changed = false;
      for (const item of selectedFiles) {
        if (item.is_pdf && !item.is_unlocked) {
          await inspectAndAutoUnlockFile(item, fno);
          changed = true;
        }
      }
      if (changed) {
        renderSelectedFiles();
      }
    } else {
      canonicalTree = [];
      renderNav();
    }
  };

  storageSelect.onchange = () => {
    if (clientSelect.value) loadTree(clientSelect.value);
  };

  navUpBtn.onclick = () => {
    if (!navPath) return;
    const parts = navPath.split('/');
    parts.pop();
    navPath = parts.join('/');
    selectedTargetFolder = navPath;
    updateFolderDisplay();
    renderNav();
  };

  function showCreateFolderModal(options = '') {
    return new Promise((resolve) => {
      let overlay = document.getElementById('vs-create-folder-modal');
      if (overlay) overlay.remove();

      let modalTitle = 'Create New Folder';
      let modalSubtitle = '';
      let placeholderText = 'e.g. Invoices, GST 2026, Statements';
      let initialVal = '';
      let btnLabel = 'Create Folder';

      if (typeof options === 'string') {
        const parentNavPath = options;
        const displayParent = parentNavPath ? `/${parentNavPath}` : '/ (Client Root)';
        modalSubtitle = `Adding inside: <code style="font-weight:600;color:#0f172a;background:#f1f5f9;padding:2px 6px;border-radius:4px;">${escapeHtml(displayParent)}</code>`;
      } else if (typeof options === 'object' && options !== null) {
        if (options.title) modalTitle = options.title;
        if (options.subtitle) modalSubtitle = options.subtitle;
        if (options.placeholder) placeholderText = options.placeholder;
        if (options.initialValue) initialVal = options.initialValue;
        if (options.buttonText) btnLabel = options.buttonText;
      }

      overlay = document.createElement('div');
      overlay.id = 'vs-create-folder-modal';
      overlay.style.cssText = 'position:fixed;inset:0;background:rgba(15,23,42,0.45);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);z-index:999999;display:flex;align-items:center;justify-content:center;animation:fadeIn 0.15s ease;';

      overlay.innerHTML = `
        <div class="glass card" style="width:100%;max-width:420px;padding:22px 24px;border-radius:12px;background:#ffffff;border:1px solid var(--line);box-shadow:0 16px 36px rgba(15,23,42,0.14);">
          <div style="display:flex;align-items:center;gap:12px;margin-bottom:14px;">
            <div style="width:36px;height:36px;border-radius:8px;background:#f8fafc;display:flex;align-items:center;justify-content:center;border:1px solid var(--line);flex-shrink:0;">
              <svg class="i" style="width:18px;height:18px;stroke:#0f172a;fill:none;" viewBox="0 0 24 24"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/><line x1="12" y1="11" x2="12" y2="17"/><line x1="9" y1="14" x2="15" y2="14"/></svg>
            </div>
            <div>
              <h3 style="margin:0;font-size:15px;font-weight:700;color:#0f172a;">${escapeHtml(modalTitle)}</h3>
              ${modalSubtitle ? `<p class="muted" style="margin:3px 0 0;font-size:12px;">${modalSubtitle}</p>` : ''}
            </div>
          </div>
          <div style="margin:14px 0 18px;">
            <label style="display:block;font-size:12px;font-weight:600;color:#0f172a;margin-bottom:6px;">Folder Name *</label>
            <input id="vs-new-folder-input" type="text" placeholder="${escapeHtml(placeholderText)}" value="${escapeHtml(initialVal)}" style="width:100%;height:38px;padding:0 12px;border-radius:8px;border:1px solid var(--line);background:#ffffff;font-size:13px;font-weight:500;color:#0f172a;outline:none;transition:border-color 0.15s ease;">
            <div id="vs-new-folder-err" style="display:none;color:#dc2626;font-size:11.5px;font-weight:600;margin-top:6px;"></div>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:8px;">
            <button type="button" class="btn secondary" id="vs-btn-folder-cancel" style="padding:8px 16px;border-radius:8px;font-size:13px;">Cancel</button>
            <button type="button" class="btn p" id="vs-btn-folder-create" style="padding:8px 18px;border-radius:8px;font-size:13px;background:#0f172a;color:#ffffff;">${escapeHtml(btnLabel)}</button>
          </div>
        </div>
      `;

      document.body.appendChild(overlay);

      const input = overlay.querySelector('#vs-new-folder-input');
      const errEl = overlay.querySelector('#vs-new-folder-err');
      const btnCancel = overlay.querySelector('#vs-btn-folder-cancel');
      const btnCreate = overlay.querySelector('#vs-btn-folder-create');

      const close = (val) => {
        overlay.style.opacity = '0';
        overlay.style.transition = 'opacity 0.15s ease';
        setTimeout(() => {
          overlay.remove();
          resolve(val);
        }, 150);
      };

      const submit = () => {
        const val = input.value.trim();
        if (!val) {
          errEl.textContent = 'Please enter a valid folder name.';
          errEl.style.display = 'block';
          input.focus();
          return;
        }
        if (/[\\/:*?"<>|]/.test(val)) {
          errEl.textContent = 'Folder name cannot contain characters: \\ / : * ? " < > |';
          errEl.style.display = 'block';
          input.focus();
          return;
        }
        close(val);
      };

      btnCancel.onclick = () => close(null);
      btnCreate.onclick = submit;
      input.onkeydown = (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          submit();
        } else if (e.key === 'Escape') {
          e.preventDefault();
          close(null);
        }
      };
      overlay.onclick = (e) => {
        if (e.target === overlay) close(null);
      };

      setTimeout(() => {
        input.focus();
        input.select();
      }, 50);
    });
  }
  window.showCreateFolderModal = showCreateFolderModal;

  const addFolderBtn = field('web-folder-nav-add-folder');
  if (addFolderBtn) {
    addFolderBtn.onclick = async () => {
      if (!clientSelect.value) {
        showNativeAlert('Please select a client before adding a folder.', { title: 'No Client Selected', type: 'warning' });
        return;
      }
      const folderName = await showCreateFolderModal(navPath);
      if (!folderName || !folderName.trim()) return;
      const cleanName = folderName.trim().replace(/[\\/:*?"<>|]/g, '_');
      const targetSubPath = navPath ? `${navPath}/${cleanName}` : cleanName;
      try {
        const payload = {
          relative_path: targetSubPath,
          storage_kind: storageSelect ? storageSelect.value : 'office'
        };
        const res = await api(`/api/client-folders/${encodeURIComponent(clientSelect.value)}/folders`, {
          method: 'POST',
          body: JSON.stringify(payload)
        });
        showNativeToast(`Folder "${cleanName}" created successfully!`, 'success');
        await loadTree(clientSelect.value);
        selectedTargetFolder = targetSubPath;
        navPath = targetSubPath;
        updateFolderDisplay();
        renderNav();
      } catch (err) {
        showNativeToast('Failed to create folder: ' + err.message, 'error');
      }
    };
  }

  selectThisBtn.onclick = () => {
    selectedTargetFolder = navPath;
    updateFolderDisplay();
  };

  resetFolderBtn.onclick = () => {
    selectedTargetFolder = '';
    navPath = '';
    updateFolderDisplay();
    renderNav();
  };

  field('save-document').onclick = async () => {
    try {
      if (!selectedFiles.length) throw Error('Choose or drop at least one file.');
      if (!clientSelect.value) throw Error('Select a client.');

      // Check if any PDF is still locked
      const lockedFiles = selectedFiles.filter(f => f.is_pdf && !f.is_unlocked && f.is_encrypted);
      if (lockedFiles.length > 0) {
        const choice = await showLockedPdfPromptModal(lockedFiles);
        if (choice === 'unlock') {
          lockedFiles.forEach(f => { f.show_unlock_panel = true; });
          renderSelectedFiles();
          const firstInp = filesList.querySelector('.inline-pdf-pw-input');
          if (firstInp) firstInp.focus();
          return;
        }
        // If choice === 'continue', proceed with saving as normal!
      }

      const clientName = clientSelect.options[clientSelect.selectedIndex] ? clientSelect.options[clientSelect.selectedIndex].textContent.replace(/\(.*?\)/g, '').trim() : clientSelect.value;
      const totalFiles = selectedFiles.length;

      const activePeriod = (rules && rules.periods && rules.periods.length > 0) ? rules.periods[0] : 'AY 2025-26';
      let docPeriod = activePeriod;
      if (selectedTargetFolder) {
        const match = selectedTargetFolder.match(/\b(AY|FY)?\s*20\d{2}[-–/]\d{2,4}\b/i);
        if (match) docPeriod = match[0];
      }

      const isQueuedMode = (totalFiles > 5) || (window.fileSaveQueue && (window.fileSaveQueue.isProcessing() || window.fileSaveQueue.getPendingCount() > 0));

      if (isQueuedMode) {
        // Enqueue for background saving
        const filesToQueue = selectedFiles.map(f => ({
          name: f.name,
          staged_file_id: f.staged_file_id || undefined,
          staging_session_id: f.staging_session_id || (window.saveStaging ? window.saveStaging.sessionId : undefined),
          fileObj: f.fileObj || f,
          file_base64: f.base64 || '',
          client_visibility: Boolean(f.client_visibility),
          source_local_path: f.source_local_path || f.localPath || '',
          source_url: f.source_url || f.url || '',
          downloadId: f.downloadId
        }));

        window.fileSaveQueue.enqueue({
          client_file_no: clientSelect.value,
          client_name: clientName,
          target_folder: selectedTargetFolder,
          period: docPeriod,
          save_local: field('save-local').checked,
          save_drive: (settings.google_drive_mode !== 'only_client' && settings.google_drive_mode !== 'disabled') ? field('save-drive').checked : false,
          client_visibility: filesToQueue.some(f => f.client_visibility),
          upload_practive: field('practive').checked,
          files: filesToQueue
        });

        // Automatically show tick animation with text "Files will be saved shortly"
        showGlassmorphicSuccessAnimation("Files will be saved shortly");

        result.innerHTML = message(`<svg class="i" style="width:14px;height:14px;stroke:var(--tx);fill:none;vertical-align:middle;margin-right:6px;"><use href="#check"/></svg><strong>${totalFiles} file(s) added to background queue</strong> for <strong>${escapeHtml(clientName)}</strong>. Files will be saved in the background. You can now select another client and continue saving.`);

        // Clear files and reset form immediately so user can save for other clients
        selectedFiles = [];
        if (window.saveStaging) {
          window.saveStaging.manifest.files = [];
        }
        renderSelectedFiles();
        const saveBtn = field('save-document');
        if (saveBtn) {
          saveBtn.disabled = false;
          saveBtn.textContent = 'Save Documents';
        }
        return;
      }

      // If <= 5 files and no queue active: interactive saving
      window.__isSavingDocument = true;
      const saveBtn = field('save-document');
      saveBtn.disabled = true;
      saveBtn.textContent = 'Saving Documents...';

      const pb = showGlassProgressBar({
        title: 'Saving Documents',
        subtitle: `Preparing ${totalFiles} file(s)...`,
        initialPercent: 5
      });

      let portal = '';
      if (totalFiles > 1) {
        pb.update(25, `Preparing ${totalFiles} files in parallel...`);
        const preparedFiles = await Promise.all(selectedFiles.map(async (file, idx) => {
          let b64 = file.base64;
          if (!b64 && !file.staged_file_id && !file.source_local_path && file.fileObj) {
            b64 = await fileToBase64(file.fileObj);
          }
          return {
            document_name: file.name,
            file_base64: b64,
            staged_file_id: file.staged_file_id || undefined,
            staging_session_id: file.staging_session_id || (window.saveStaging ? window.saveStaging.sessionId : undefined),
            source_local_path: file.source_local_path || file.localPath || '',
            source_url: file.source_url || file.url || '',
            downloadId: file.downloadId,
            client_visibility: Boolean(file.client_visibility)
          };
        }));

        pb.update(60, `Saving ${totalFiles} files in fast batch...`);
        const allowDriveOffice = (settings.google_drive_mode !== 'only_client' && settings.google_drive_mode !== 'disabled') && field('save-drive').checked;
        const bulkPayload = {
          client_file_no: clientSelect.value,
          service: 'General',
          period: docPeriod,
          target_folder: selectedTargetFolder || '',
          relative_path: selectedTargetFolder || '',
          save_local: field('save-local').checked,
          save_drive: allowDriveOffice,
          client_visibility: preparedFiles.some(f => f.client_visibility),
          upload_practive: field('practive').checked,
          files: preparedFiles
        };

        const res = await api('/api/files/bulk-save', { method: 'POST', body: JSON.stringify(bulkPayload) });
        if (res.client_portal_link) portal = res.client_portal_link;
        pb.update(100, `Saved ${totalFiles} file(s) successfully!`);
      } else if (totalFiles === 1) {
        const file = selectedFiles[0];
        pb.update(40, `Saving "${file.name}"...`);
        let b64 = file.base64;
        if (!b64 && !file.staged_file_id && !file.source_local_path && file.fileObj) {
          b64 = await fileToBase64(file.fileObj);
        }
        const allowDriveOffice = (settings.google_drive_mode !== 'only_client' && settings.google_drive_mode !== 'disabled') && field('save-drive').checked;
        const payload = {
          client_file_no: clientSelect.value,
          service: 'General',
          period: docPeriod,
          document_name: file.name,
          file_base64: b64,
          staged_file_id: file.staged_file_id || undefined,
          staging_session_id: file.staging_session_id || (window.saveStaging ? window.saveStaging.sessionId : undefined),
          source_local_path: file.source_local_path || file.localPath || '',
          source_url: file.source_url || file.url || '',
          downloadId: file.downloadId,
          save_local: field('save-local').checked,
          save_drive: allowDriveOffice,
          client_visibility: Boolean(file.client_visibility),
          upload_practive: field('practive').checked
        };
        if (selectedTargetFolder) {
          payload.target_folder = selectedTargetFolder;
          payload.relative_path = selectedTargetFolder;
        }
        const r = await api('/api/save-document', { method: 'POST', body: JSON.stringify(payload) });
        if (r.client_portal_link) portal = r.client_portal_link;
        pb.update(100, 'Saved 1 file successfully!');
      }

      // Finish progress bar and play checkmark animation with custom message
      await pb.finish(totalFiles === 1 ? 'File Saved Successfully' : `${totalFiles} Files Saved Successfully`);

      result.innerHTML = message(`${selectedFiles.length} file(s) saved successfully into ${selectedTargetFolder ? '/' + escapeHtml(selectedTargetFolder) : 'Client Root'}.${portal ? '<br>Client portal: <a target="_blank" href="' + portal + '">Open Google Drive Client Portal</a>' : ''}`);
      selectedFiles = [];
      if (window.saveStaging) {
        window.saveStaging.clearSession().catch(() => {});
      }
      renderSelectedFiles();
      saveBtn.disabled = false;
      saveBtn.textContent = 'Save Documents';
      if (clientSelect.value) await loadTree(clientSelect.value);

      // 2. If redirected from Chrome Extension, automatically return to original portal tab
      if (isRedirectedFromExt || window._isRedirectedFromExt || originTabId || window._originTabId) {
        const targetTabId = originTabId || window._originTabId;
        try {
          await api('/api/desktop/return_to_browser', {
            method: 'POST',
            body: JSON.stringify({ origin_tab_id: targetTabId })
          });
        } catch (_) {}
        window.postMessage({
          type: 'VS_SAVED_CLOSE_AND_RETURN',
          origin_tab_id: targetTabId
        }, '*');
        window._isRedirectedFromExt = false;
        window._originTabId = null;
      }
    } catch (e) {
      const existingPb = document.querySelector('.vs-progress-backdrop');
      if (existingPb) existingPb.remove();
      result.innerHTML = message(e.message, true);
      const saveBtn = field('save-document');
      if (saveBtn) {
        saveBtn.disabled = false;
        saveBtn.textContent = 'Save Documents';
      }
    } finally {
      window.__isSavingDocument = false;
    }
  };

  if (window.GlassUI && window.GlassUI.enhanceAllSelects) {
    window.GlassUI.enhanceAllSelects(content);
  }
}

// ==========================================================================
// Save-to-Client 75% Dedicated Modal & Success Animation System
// ==========================================================================
async function openSavePopup({ filePath = '', fileName = '', clientFileNo = '', stagedFile = null } = {}) {
  const existing = document.getElementById('vs-save-modal-overlay');
  if (existing) {
    existing.classList.remove('closing');
    existing.classList.add('active');
    if (window._modalSaveAddIncomingFiles && (filePath || fileName || stagedFile)) {
      await window._modalSaveAddIncomingFiles([{
        name: fileName || (filePath ? filePath.split(/[\\/]/).pop() : 'document.pdf'),
        source_local_path: filePath || '',
        staged_file_id: stagedFile?.staged_file_id,
        is_pdf: (fileName || filePath || '').toLowerCase().endsWith('.pdf')
      }]);
    }
    return existing;
  }

  const initialBadge = fileName || (filePath ? filePath.split(/[\\/]/).pop() : 'Save Staging');

  const overlay = document.createElement('div');
  overlay.id = 'vs-save-modal-overlay';
  overlay.className = 'vs-save-modal-overlay';
  overlay.innerHTML = `
    <div class="vs-save-modal-card" role="dialog" aria-modal="true" aria-labelledby="vs-save-modal-title">
      <header class="vs-save-modal-header">
        <div class="vs-save-modal-title-group">
          <h2 class="vs-save-modal-title" id="vs-save-modal-title">
            <svg class="i" style="width:20px;height:20px;stroke:#4f46e5;fill:none;" viewBox="0 0 24 24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"></path>
              <polyline points="17 21 17 13 7 13 7 21"></polyline>
              <polyline points="7 3 7 8 15 8"></polyline>
            </svg>
            Save to Client
          </h2>
          <span class="vs-save-modal-badge" id="modal-save-file-badge">
            <svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;" viewBox="0 0 24 24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
              <polyline points="14 2 14 8 20 8"></polyline>
            </svg>
            <span id="modal-save-badge-label">${escapeHtml(initialBadge)}</span>
          </span>
        </div>
        <button type="button" class="vs-save-modal-close-btn" id="vs-save-modal-close-btn" aria-label="Close Save Modal" title="Close">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <line x1="18" y1="6" x2="6" y2="18"></line>
            <line x1="6" y1="6" x2="18" y2="18"></line>
          </svg>
        </button>
      </header>
      <div class="vs-save-modal-body" id="vs-save-modal-content"></div>
    </div>
  `;

  document.body.appendChild(overlay);
  requestAnimationFrame(() => overlay.classList.add('active'));

  const closeModal = () => {
    overlay.classList.remove('active');
    overlay.classList.add('closing');
    setTimeout(() => {
      overlay.remove();
      window._modalSaveAddIncomingFiles = null;
    }, 280);
  };

  overlay.querySelector('#vs-save-modal-close-btn').onclick = closeModal;
  overlay.addEventListener('click', (e) => {
    if (e.target === overlay) closeModal();
  });

  const onKeyEscape = (e) => {
    if (e.key === 'Escape') {
      closeModal();
      window.removeEventListener('keydown', onKeyEscape);
    }
  };
  window.addEventListener('keydown', onKeyEscape);

  await mountSaveModalUI(overlay.querySelector('#vs-save-modal-content'), {
    filePath,
    fileName,
    clientFileNo,
    stagedFile,
    updateBadge: (txt) => {
      const lbl = overlay.querySelector('#modal-save-badge-label');
      if (lbl) lbl.textContent = txt;
    },
    onSaved: async (saveCount) => {
      if (typeof showGlassmorphicSuccessAnimation === 'function') {
        await showGlassmorphicSuccessAnimation(
          saveCount === 1 ? 'File Saved Successfully' : `${saveCount} Files Saved Successfully`,
          1800
        );
      }
      closeModal();
    }
  });

  return overlay;
}
window.openSavePopup = openSavePopup;
window.__internalOpenSavePopup = openSavePopup;

async function mountSaveModalUI(container, options = {}) {
  let selectedFiles = [];
  let canonicalTree = [];
  let navPath = '';
  let selectedTargetFolder = '';

  container.innerHTML = `
    <!-- DRAG AND DROP ZONE -->
    <div id="modal-save-dropzone" class="dropzone" style="border: 1px dashed var(--line); border-radius: 12px; padding: 22px 16px; text-align: center; background: rgba(255, 255, 255, 0.7); cursor: pointer; transition: all 0.15s ease;">
      <div style="margin-bottom: 6px;">
        <svg class="i" style="width:28px;height:28px;stroke:var(--pc, #4f46e5);fill:none;" viewBox="0 0 24 24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
          <polyline points="17 8 12 3 7 8"></polyline>
          <line x1="12" y1="3" x2="12" y2="15"></line>
        </svg>
      </div>
      <h3 style="margin: 0 0 4px 0; font-size: 14px; font-weight: 700; color: var(--tx);">Drag & Drop Documents Here</h3>
      <p style="margin: 0 0 10px 0; font-size: 11.5px; color: var(--muted);">PDF, Excel, Word, CSV, ZIP, JSON, Images</p>
      <span id="modal-save-file-label" class="btn p" style="min-height:32px;font-size:11.5px;padding:0 14px;border-radius:8px;">Choose Files from Computer</span>
      <input type="file" id="modal-file-input" multiple style="display:none;">
    </div>

    <!-- SELECTED FILES LIST -->
    <div id="modal-selected-files-container" style="display:none;">
      <div style="font-size:12px;font-weight:700;color:var(--tx2);margin-bottom:6px;">Selected Documents:</div>
      <div id="modal-selected-files-list" style="display:flex;flex-direction:column;gap:6px;"></div>
    </div>

    <!-- CLIENT & STORAGE -->
    <div class="grid" style="margin-top:0;display:grid;grid-template-columns:2fr 1fr;gap:12px;">
      <div>
        <label style="font-size:12px;font-weight:700;margin-bottom:4px;display:block;">Select Client *</label>
        <input type="text" id="modal-client-search-filter" placeholder="Search client by name or file no..." style="margin-bottom:6px;width:100%;padding:8px 12px;border-radius:8px;border:1px solid var(--line);background:#ffffff;font-size:12px;" />
        <select id="modal-client" style="width:100%;padding:8px 12px;border-radius:8px;border:1px solid var(--line);font-size:12px;background:#ffffff;">
          <option value="">Select client…</option>
          ${clients.map(c => `<option value="${escapeHtml(c.file_no)}">${escapeHtml(c.name)} (${escapeHtml(c.file_no)})</option>`).join('')}
        </select>
      </div>
      <div>
        <label style="font-size:12px;font-weight:700;margin-bottom:4px;display:block;">Storage Location</label>
        <select id="modal-storage-kind" style="width:100%;padding:8px 12px;border-radius:8px;border:1px solid var(--line);font-size:12px;background:#ffffff;">
          <option value="local">Local Storage</option>
          <option value="drive">Google Drive</option>
        </select>
      </div>
    </div>

    <!-- DIRECT FOLDER DESTINATION NAVIGATOR -->
    <div>
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
        <label style="margin:0;font-size:12px;font-weight:700;">Destination Folder *</label>
        <span id="modal-folder-status-tag" style="font-size:11px;color:#2563eb;font-weight:700;">Client Folders</span>
      </div>
      
      <div id="modal-selected-folder-box" style="background:var(--glass2);border:1px solid var(--line);border-radius:12px;padding:8px 14px;display:flex;align-items:center;justify-content:space-between;font-size:12px;margin-bottom:8px;">
        <div style="display:flex;align-items:center;gap:8px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
          <svg class="i" style="width:16px;height:16px;stroke:#2563eb;fill:none;" viewBox="0 0 24 24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path>
          </svg>
          <strong id="modal-selected-folder-label" style="color:#2563eb;">/ (Client Root)</strong>
        </div>
        <button id="modal-btn-reset-folder" type="button" class="btn" style="min-height:26px;padding:0 10px;font-size:11px;display:none;">Root</button>
      </div>

      <div id="modal-folder-navigator" style="border:1px solid var(--line);border-radius:14px;background:var(--glass2);padding:10px;">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;padding-bottom:8px;border-bottom:1px solid var(--line);gap:8px;flex-wrap:wrap;">
          <button id="modal-folder-nav-up" type="button" class="btn" style="min-height:28px;font-size:11px;padding:2px 10px;" disabled>&larr; Up</button>
          <span id="modal-folder-nav-crumb" style="font-size:12px;font-weight:600;color:var(--tx);flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">/ (Client Root)</span>
          <button id="modal-folder-nav-add-folder" type="button" class="btn secondary" style="min-height:28px;font-size:11px;padding:2px 10px;display:inline-flex;align-items:center;gap:4px;" title="Create new subfolder in current directory">
            <svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;" viewBox="0 0 24 24" stroke-width="2"><line x1="12" y1="5" x2="12" y2="19"></line><line x1="5" y1="12" x2="19" y2="12"></line></svg>+ Add Folder
          </button>
          <button id="modal-folder-nav-select-this" type="button" class="btn p" style="min-height:28px;font-size:11px;padding:2px 12px;">
            <svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;" viewBox="0 0 24 24" stroke-width="2"><polyline points="20 6 9 17 4 12"></polyline></svg>Select This Folder
          </button>
        </div>
        <div id="modal-folder-nav-list" style="max-height:160px;overflow-y:auto;">
          <div style="padding:14px;font-size:12px;color:var(--muted);text-align:center;">Select a client above to view and pick folders</div>
        </div>
      </div>
    </div>

    <!-- DOCUMENT METADATA: Category, Period & Tags -->
    <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:12px;">
      <div>
        <label style="font-size:12px;font-weight:700;margin-bottom:4px;display:block;">Category / Document Type</label>
        <select id="modal-doc-category" style="width:100%;padding:8px 12px;border-radius:8px;border:1px solid var(--line);font-size:12px;background:#ffffff;">
          <option value="General" selected>General</option>
          <option value="Accounts">Accounts & Financial Statements</option>
          <option value="Income Tax">Income Tax</option>
          <option value="GST">Goods & Services Tax (GST)</option>
          <option value="Audit">Audit & Assurance</option>
          <option value="ROC / MCA">ROC / MCA Filings</option>
          <option value="Legal & Deeds">Legal & Deeds</option>
          <option value="Banking">Banking & Loans</option>
          <option value="Payroll">Payroll & HR</option>
          <option value="Compliance">Statutory Compliance</option>
          <option value="Miscellaneous">Miscellaneous</option>
        </select>
      </div>
      <div>
        <label style="font-size:12px;font-weight:700;margin-bottom:4px;display:block;">Document Period (FY)</label>
        <input type="text" id="modal-doc-period" placeholder="e.g. FY 2024-25" style="width:100%;padding:8px 12px;border-radius:8px;border:1px solid var(--line);font-size:12px;background:#ffffff;" />
      </div>
      <div>
        <label style="font-size:12px;font-weight:700;margin-bottom:4px;display:block;">Tags / Labels</label>
        <input type="text" id="modal-doc-tags" placeholder="e.g. Return, Notice, Signed" style="width:100%;padding:8px 12px;border-radius:8px;border:1px solid var(--line);font-size:12px;background:#ffffff;" />
      </div>
    </div>

    <!-- STORAGE & PORTAL OPTIONS -->
    <div class="actions storage-options-row" style="margin-top:4px;display:flex;flex-wrap:wrap;gap:14px;align-items:center;">
      <label class="check" style="font-size:12px;display:inline-flex;align-items:center;gap:6px;cursor:pointer;"><input type="checkbox" id="modal-save-local" checked> Save to local storage</label>
      <label class="check" id="modal-save-drive-label" style="font-size:12px;display:inline-flex;align-items:center;gap:6px;cursor:pointer;"><input type="checkbox" id="modal-save-drive" checked> Copy to Google Drive (Office Storage)</label>
      <label class="check" style="font-size:12px;display:inline-flex;align-items:center;gap:6px;cursor:pointer;"><input type="checkbox" id="modal-practive"> Queue visible Practive upload</label>
    </div>

    <!-- ACTION BUTTON & RESULT -->
    <div style="margin-top:4px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
      <button type="button" class="btn p vs-save-modal-submit-btn" id="modal-btn-save-doc" style="min-height:42px;padding:10px 28px;font-size:13.5px;font-weight:700;display:inline-flex;align-items:center;gap:8px;">
        <svg class="i" style="width:16px;height:16px;stroke:currentColor;fill:none;" viewBox="0 0 24 24" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
          <path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"></path>
          <polyline points="17 21 17 13 7 13 7 21"></polyline>
          <polyline points="7 3 7 8 15 8"></polyline>
        </svg>
        Save to Client Folder
      </button>
      <div id="modal-save-result" style="flex:1;"></div>
    </div>
  `;

  const mfield = id => container.querySelector('#' + id);
  const dropzone = mfield('modal-save-dropzone');
  const fileInput = mfield('modal-file-input');
  const filesContainer = mfield('modal-selected-files-container');
  const filesList = mfield('modal-selected-files-list');
  const fileLabel = mfield('modal-save-file-label');
  const clientSearchFilter = mfield('modal-client-search-filter');
  const clientSelect = mfield('modal-client');
  const storageSelect = mfield('modal-storage-kind');
  const folderCrumb = mfield('modal-folder-nav-crumb');
  const folderListEl = mfield('modal-folder-nav-list');
  const selectedFolderLabel = mfield('modal-selected-folder-label');
  const resetFolderBtn = mfield('modal-btn-reset-folder');
  const navUpBtn = mfield('modal-folder-nav-up');
  const selectThisBtn = mfield('modal-folder-nav-select-this');
  const addFolderBtn = mfield('modal-folder-nav-add-folder');
  const saveBtn = mfield('modal-btn-save-doc');
  const result = mfield('modal-save-result');

  // Load clients if not yet cached
  if (!clients || clients.length === 0) {
    try {
      const cl = await api('/api/clients');
      if (Array.isArray(cl)) clients = cl;
    } catch (_) {}
  }
  renderClientOptions();

  function renderClientOptions(query = '') {
    const q = query.trim().toLowerCase();
    const filtered = clients.filter(c => !q || (c.name || '').toLowerCase().includes(q) || (c.file_no || '').toLowerCase().includes(q));
    clientSelect.innerHTML = '<option value="">Select client…</option>' +
      filtered.map(c => `<option value="${escapeHtml(c.file_no)}">${escapeHtml(c.name)} (${escapeHtml(c.file_no)})</option>`).join('');
  }

  if (clientSearchFilter) {
    let debounce = null;
    clientSearchFilter.oninput = (e) => {
      clearTimeout(debounce);
      debounce = setTimeout(() => renderClientOptions(e.target.value), 120);
    };
  }

  clientSelect.onchange = async () => {
    if (clientSelect.value) {
      await loadTree(clientSelect.value);
    } else {
      canonicalTree = [];
      navPath = '';
      renderNav();
    }
  };

  async function loadTree(fno) {
    if (!fno) {
      canonicalTree = [];
      navPath = '';
      renderNav();
      return;
    }
    folderListEl.innerHTML = '<div style="padding:14px;font-size:12px;color:var(--muted);text-align:center;">Loading folder structure...</div>';
    try {
      const storageKind = storageSelect ? storageSelect.value : 'local';
      const res = await api(`/api/client-folders/${encodeURIComponent(fno)}/tree?storage_kind=${storageKind}`);
      canonicalTree = res?.tree || [];
      navPath = '';
      renderNav();
    } catch (err) {
      canonicalTree = [];
      folderListEl.innerHTML = `<div style="padding:14px;font-size:12px;color:#dc2626;text-align:center;">Cannot load folders: ${escapeHtml(err.message)}</div>`;
    }
  }

  function findSubNode(nodes, p) {
    if (!p) return { children: nodes };
    const parts = p.split('/');
    let curr = nodes;
    let target = null;
    for (const part of parts) {
      if (!curr) return null;
      target = curr.find(n => n.name === part && n.type === 'folder');
      if (!target) return null;
      curr = target.children;
    }
    return target;
  }

  function renderNav() {
    folderCrumb.textContent = navPath ? `/${navPath}` : '/ (Client Root)';
    navUpBtn.disabled = !navPath;

    if (!clientSelect.value) {
      folderListEl.innerHTML = '<div style="padding:16px;font-size:12px;color:var(--muted);text-align:center;">Please select a client above to view folders.</div>';
      return;
    }

    const node = findSubNode(canonicalTree, navPath);
    const folders = (node && node.children) ? node.children.filter(n => n.type === 'folder' && !(n.name || '').toLowerCase().includes('client shared folder') && !(n.relative_path || '').toLowerCase().includes('client shared folder')) : [];

    if (folders.length === 0) {
      folderListEl.innerHTML = '<div style="padding:14px;font-size:12px;color:var(--muted);text-align:center;">No subfolders here. Click "+ Add Folder" or save into this folder.</div>';
      return;
    }

    folderListEl.innerHTML = `
      <div style="display:flex;flex-direction:column;gap:4px;">
        ${folders.map(f => `
          <div class="modal-folder-item" data-folder="${escapeHtml(f.name)}" style="display:flex;align-items:center;justify-content:space-between;padding:8px 12px;background:rgba(255,255,255,0.7);border:1px solid var(--line);border-radius:8px;cursor:pointer;font-size:12px;transition:all 0.15s ease;">
            <div style="display:flex;align-items:center;gap:8px;">
              <svg class="i" style="width:16px;height:16px;stroke:#2563eb;fill:none;" viewBox="0 0 24 24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path>
              </svg>
              <strong style="color:var(--tx);">${escapeHtml(f.name)}</strong>
            </div>
            <span style="font-size:11px;color:var(--muted);">${f.children ? f.children.length : 0} item(s)</span>
          </div>
        `).join('')}
      </div>
    `;

    folderListEl.querySelectorAll('.modal-folder-item').forEach(el => {
      el.onclick = () => {
        const folderName = el.dataset.folder;
        navPath = navPath ? `${navPath}/${folderName}` : folderName;
        renderNav();
      };
    });
  }

  navUpBtn.onclick = () => {
    if (!navPath) return;
    const parts = navPath.split('/');
    parts.pop();
    navPath = parts.join('/');
    renderNav();
  };

  selectThisBtn.onclick = () => {
    selectedTargetFolder = navPath;
    updateFolderDisplay();
  };

  resetFolderBtn.onclick = () => {
    selectedTargetFolder = '';
    updateFolderDisplay();
  };

  if (addFolderBtn) {
    addFolderBtn.onclick = async () => {
      const fno = clientSelect.value;
      if (!fno) {
        alert('Please select a client first before creating folders.');
        return;
      }
      const newName = prompt('Enter new subfolder name:');
      if (!newName || !newName.trim()) return;
      try {
        const parentPath = navPath || '';
        await api(`/api/client-folders/${encodeURIComponent(fno)}/create-subfolder`, {
          method: 'POST',
          body: JSON.stringify({ parent_path: parentPath, subfolder_name: newName.trim(), storage_kind: storageSelect.value })
        });
        await loadTree(fno);
      } catch (err) {
        alert('Could not create folder: ' + err.message);
      }
    };
  }

  function updateFolderDisplay() {
    if (selectedTargetFolder) {
      selectedFolderLabel.textContent = '/' + selectedTargetFolder;
      selectedFolderLabel.style.color = '#2563eb';
      resetFolderBtn.style.display = 'inline-block';
    } else {
      selectedFolderLabel.textContent = '/ (Client Root)';
      selectedFolderLabel.style.color = '#1e40af';
      resetFolderBtn.style.display = 'none';
    }
  }

  function renderSelectedFiles() {
    if (!selectedFiles.length) {
      filesContainer.style.display = 'none';
      fileLabel.textContent = 'Choose Files from Computer';
      if (options.updateBadge) options.updateBadge('Ready');
      return;
    }
    filesContainer.style.display = 'block';
    fileLabel.textContent = `${selectedFiles.length} file(s) selected`;
    if (options.updateBadge) {
      options.updateBadge(selectedFiles.length === 1 ? selectedFiles[0].name : `${selectedFiles.length} files`);
    }

    const allPortalChecked = selectedFiles.every(f => f.client_visibility === true);
    const pdfFiles = selectedFiles.filter(f => f.is_pdf);
    const selectedPdfs = selectedFiles.filter(f => f.is_pdf && f.pdf_selected);
    const allPdfsSelected = pdfFiles.length > 0 && selectedPdfs.length === pdfFiles.length;

    filesList.innerHTML = `
      <!-- Toolbar -->
      <div style="display:flex;align-items:center;justify-content:space-between;padding:6px 12px;background:rgba(238,242,255,0.8);border:1px solid rgba(199,210,254,0.6);border-radius:8px;font-size:12px;">
        <label style="display:inline-flex;align-items:center;gap:6px;font-weight:700;color:#1e40af;cursor:${pdfFiles.length > 0 ? 'pointer' : 'not-allowed'};margin:0;">
          <input type="checkbox" id="modal-master-pdf-check" ${allPdfsSelected ? 'checked' : ''} ${pdfFiles.length === 0 ? 'disabled' : ''} style="accent-color:#2563eb;">
          <span>Select PDFs (${selectedPdfs.length}/${pdfFiles.length})</span>
        </label>
        <span style="font-size:11px;color:var(--muted);">${selectedFiles.length} document(s) staged</span>
      </div>

      <div style="display:flex;flex-direction:column;gap:6px;max-height:220px;overflow-y:auto;padding-right:2px;">
        ${selectedFiles.map((file, idx) => {
          const isPdf = file.is_pdf || file.name.toLowerCase().endsWith('.pdf');
          const sizeStr = file.size ? `${(file.size / 1024).toFixed(1)} KB` : '';
          const isPortal = file.client_visibility === true;

          return `
            <div style="display:flex;align-items:center;justify-content:space-between;padding:8px 12px;background:rgba(255,255,255,0.85);border:1px solid var(--line);border-radius:8px;gap:10px;">
              <div style="display:flex;align-items:center;gap:8px;overflow:hidden;flex:1;">
                <input type="checkbox" class="modal-file-pdf-chk" data-idx="${idx}" ${file.pdf_selected ? 'checked' : ''} style="${isPdf ? 'cursor:pointer;accent-color:#2563eb;' : 'display:none;'}">
                <svg class="i" style="width:20px;height:20px;stroke:#4f46e5;fill:none;flex-shrink:0;" viewBox="0 0 24 24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
                  <polyline points="14 2 14 8 20 8"></polyline>
                </svg>
                <div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
                  <strong style="font-size:12px;color:var(--tx);display:block;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(file.name)}</strong>
                  <span style="font-size:10.5px;color:var(--muted);">${sizeStr || (file.source_local_path ? 'Local file' : 'Ready')}</span>
                </div>
              </div>

              <div style="display:flex;align-items:center;gap:8px;flex-shrink:0;">
                <label style="display:inline-flex;align-items:center;gap:4px;font-size:11px;font-weight:600;color:var(--muted);cursor:pointer;" title="Share into Client Portal">
                  <input type="checkbox" class="modal-portal-chk" data-idx="${idx}" ${isPortal ? 'checked' : ''} style="accent-color:#2563eb;">
                  <span>Portal</span>
                </label>
                <button type="button" class="modal-remove-file-btn" data-idx="${idx}" title="Remove file" style="background:transparent;border:0;color:#ef4444;cursor:pointer;padding:2px 6px;border-radius:4px;display:inline-flex;align-items:center;justify-content:center;">
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                    <line x1="18" y1="6" x2="6" y2="18"></line>
                    <line x1="6" y1="6" x2="18" y2="18"></line>
                  </svg>
                </button>
              </div>
            </div>
          `;
        }).join('')}
      </div>
    `;

    const masterChk = filesList.querySelector('#modal-master-pdf-check');
    if (masterChk) {
      masterChk.onchange = () => {
        const val = masterChk.checked;
        selectedFiles.forEach(f => { if (f.is_pdf) f.pdf_selected = val; });
        renderSelectedFiles();
      };
    }

    filesList.querySelectorAll('.modal-file-pdf-chk').forEach(chk => {
      chk.onchange = () => {
        const idx = Number(chk.dataset.idx);
        if (selectedFiles[idx]) {
          selectedFiles[idx].pdf_selected = chk.checked;
          renderSelectedFiles();
        }
      };
    });

    filesList.querySelectorAll('.modal-portal-chk').forEach(chk => {
      chk.onchange = () => {
        const idx = Number(chk.dataset.idx);
        if (selectedFiles[idx]) {
          selectedFiles[idx].client_visibility = chk.checked;
        }
      };
    });

    filesList.querySelectorAll('.modal-remove-file-btn').forEach(btn => {
      btn.onclick = () => {
        const idx = Number(btn.dataset.idx);
        selectedFiles.splice(idx, 1);
        renderSelectedFiles();
      };
    });
  }

  async function addIncomingFiles(newFiles) {
    if (!newFiles || !newFiles.length) return;
    for (const f of newFiles) {
      const isPdf = Boolean(f.is_pdf || (f.name || f.filename || '').toLowerCase().endsWith('.pdf'));
      selectedFiles.push({
        staged_file_id: f.staged_file_id || null,
        name: f.name || f.filename || 'document.pdf',
        size: f.size || (f.fileObj ? f.fileObj.size : 0),
        fileObj: f.fileObj || (f instanceof File ? f : null),
        base64: f.base64 || f.file_base64 || '',
        client_visibility: Boolean(f.client_visibility),
        is_pdf: isPdf,
        pdf_selected: false,
        source_local_path: f.source_local_path || f.localPath || '',
        source_url: f.source_url || f.url || ''
      });
    }
    renderSelectedFiles();
  }
  window._modalSaveAddIncomingFiles = addIncomingFiles;

  // Handle incoming options
  if (options.stagedFile) {
    addIncomingFiles([options.stagedFile]);
  } else if (options.filePath || options.fileName) {
    addIncomingFiles([{
      name: options.fileName || (options.filePath ? options.filePath.split(/[\\/]/).pop() : 'document.pdf'),
      source_local_path: options.filePath || '',
      is_pdf: (options.fileName || options.filePath || '').toLowerCase().endsWith('.pdf')
    }]);
  } else if (window.saveStaging && window.saveStaging.getFiles().length > 0) {
    addIncomingFiles(window.saveStaging.getFiles());
  }

  if (options.clientFileNo) {
    clientSelect.value = options.clientFileNo;
    await loadTree(options.clientFileNo);
  }

  dropzone.onclick = () => fileInput.click();
  dropzone.ondragover = e => {
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
    dropzone.style.background = 'rgba(238, 242, 255, 0.9)';
    dropzone.style.borderColor = '#4f46e5';
  };
  dropzone.ondragleave = () => {
    dropzone.style.background = 'rgba(255, 255, 255, 0.7)';
    dropzone.style.borderColor = 'var(--line)';
  };
  dropzone.ondrop = e => {
    e.preventDefault();
    dropzone.style.background = 'rgba(255, 255, 255, 0.7)';
    dropzone.style.borderColor = 'var(--line)';
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      addIncomingFiles(Array.from(e.dataTransfer.files));
    }
  };
  fileInput.onchange = () => {
    if (fileInput.files && fileInput.files.length > 0) {
      addIncomingFiles(Array.from(fileInput.files));
    }
  };

  // Save execution
  saveBtn.onclick = async () => {
    if (!clientSelect.value) {
      result.innerHTML = `<div class="notice" style="background:#fef2f2;border-color:#fecaca;color:#991b1b;padding:8px 12px;border-radius:8px;font-size:12px;margin-top:6px;">Please select a client from the dropdown first.</div>`;
      clientSelect.focus();
      return;
    }
    if (!selectedFiles.length) {
      result.innerHTML = `<div class="notice" style="background:#fef2f2;border-color:#fecaca;color:#991b1b;padding:8px 12px;border-radius:8px;font-size:12px;margin-top:6px;">Please select or drop at least one document to save.</div>`;
      return;
    }

    const totalFiles = selectedFiles.length;
    saveBtn.disabled = true;
    saveBtn.innerHTML = `
      <span class="vs-spinner" style="width:14px;height:14px;display:inline-block;border:2px solid #fff;border-top-color:transparent;border-radius:50%;animation:vsSpin 0.8s linear infinite;margin-right:6px;vertical-align:middle;"></span>
      Saving to Client Folder...
    `;

    try {
      const docCategory = mfield('modal-doc-category') ? mfield('modal-doc-category').value : 'General';
      const docPeriod = mfield('modal-doc-period') ? mfield('modal-doc-period').value.trim() : '';
      const docTags = mfield('modal-doc-tags') ? mfield('modal-doc-tags').value.trim() : '';
      const saveLocal = mfield('modal-save-local') ? mfield('modal-save-local').checked : true;
      const saveDrive = mfield('modal-save-drive') ? mfield('modal-save-drive').checked : true;
      const practive = mfield('modal-practive') ? mfield('modal-practive').checked : false;

      const preparedFiles = await Promise.all(selectedFiles.map(async (file) => {
        let b64 = file.base64;
        if (!b64 && !file.staged_file_id && !file.source_local_path && file.fileObj) {
          b64 = await fileToBase64(file.fileObj);
        }
        return {
          document_name: file.name,
          file_base64: b64,
          staged_file_id: file.staged_file_id || undefined,
          source_local_path: file.source_local_path || file.localPath || '',
          source_url: file.source_url || file.url || '',
          client_visibility: Boolean(file.client_visibility),
          category: docCategory,
          tags: docTags
        };
      }));

      const payload = {
        client_file_no: clientSelect.value,
        service: docCategory,
        period: docPeriod,
        target_folder: selectedTargetFolder || '',
        relative_path: selectedTargetFolder || '',
        save_local: saveLocal,
        save_drive: saveDrive,
        client_visibility: preparedFiles.some(f => f.client_visibility),
        upload_practive: practive,
        files: preparedFiles
      };

      if (totalFiles > 1) {
        await api('/api/files/bulk-save', { method: 'POST', body: JSON.stringify(payload) });
      } else {
        const singleFile = preparedFiles[0];
        const singlePayload = {
          client_file_no: clientSelect.value,
          service: docCategory,
          period: docPeriod,
          document_name: singleFile.document_name,
          file_base64: singleFile.file_base64,
          staged_file_id: singleFile.staged_file_id,
          source_local_path: singleFile.source_local_path,
          source_url: singleFile.source_url,
          save_local: saveLocal,
          save_drive: saveDrive,
          client_visibility: singleFile.client_visibility,
          upload_practive: practive,
          target_folder: selectedTargetFolder || '',
          relative_path: selectedTargetFolder || '',
          tags: docTags
        };
        await api('/api/save-document', { method: 'POST', body: JSON.stringify(singlePayload) });
      }

      if (window.saveStaging) {
        window.saveStaging.clearSession().catch(() => {});
      }

      if (typeof options.onSaved === 'function') {
        await options.onSaved(totalFiles);
      }
    } catch (err) {
      saveBtn.disabled = false;
      saveBtn.innerHTML = `
        <svg class="i" style="width:16px;height:16px;stroke:currentColor;fill:none;" viewBox="0 0 24 24" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
          <path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"></path>
          <polyline points="17 21 17 13 7 13 7 21"></polyline>
          <polyline points="7 3 7 8 15 8"></polyline>
        </svg>
        Save to Client Folder
      `;
      result.innerHTML = `<div class="notice" style="background:#fef2f2;border-color:#fecaca;color:#991b1b;padding:8px 12px;border-radius:8px;font-size:12px;margin-top:6px;">Save failed: ${escapeHtml(err.message)}</div>`;
    }
  };
}

async function drive(targetEl = content) {
  const status = await api('/api/google/status');
  targetEl.innerHTML = `
    <div class="glass card">
      <div style="display:flex;align-items:center;gap:14px;margin-bottom:8px;">
        <svg class="i" style="width:32px;height:32px;color:var(--tx);" aria-hidden="true"><use href="#drive"/></svg>
        <div>
          <h1 style="margin:0;font-size:20px;font-weight:600;">Google Drive Client Sharing</h1>
          <p class="muted" style="margin:2px 0 0;font-size:13px;">Connect your firm Google Drive once. The system automatically maintains separated, secure Client Document Access portals for each client.</p>
        </div>
      </div>
      <div class="grid" style="margin-top:20px;">
        <div>
          <label>Google OAuth credentials JSON</label>
          <input id="google-credentials" type="file" accept="application/json,.json">
          <div class="muted" style="margin-top:6px;">
            <span>Redirect URI:</span>
            <div class="vs-copy-row">
              <code id="google-redirect-uri">${escapeHtml(status.redirect_uri || '')}</code>
              <button type="button" class="vs-copy-btn" id="copy-redirect-uri" title="Copy Redirect URI" aria-label="Copy Redirect URI">
                <svg class="i" aria-hidden="true"><use href="#copy"/></svg>
                <span class="vs-copy-label">Copy</span>
              </button>
            </div>
          </div>
        </div>
        <div>
          <label>Connection status</label>
          <div style="margin-top:6px;display:flex;align-items:center;gap:8px;">
            <span class="chip ${status.connected ? '' : 'w'}" style="font-size:12px;padding:4px 10px;">
              <svg class="i" style="width:14px;height:14px;" aria-hidden="true"><use href="#drive"/></svg>
              ${status.connected ? 'Connected to Google Drive' : 'Not connected'}
            </span>
          </div>
          <p class="muted" style="margin-top:6px;font-size:12px;">Credentials: ${status.credentials_uploaded ? 'uploaded' : 'not uploaded'}</p>
        </div>
      </div>
      <div style="margin-top:16px;background:var(--glass2);border:1px solid var(--line);border-radius:10px;padding:16px;">
        <label style="font-weight:600;margin-bottom:6px;display:block;color:var(--tx);">Google Drive Usage Mode</label>
        <div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap;">
          <select id="drive-usage-mode" class="input" style="flex:1;min-width:280px;padding:8px 12px;border:1px solid var(--line);border-radius:8px;font-size:13px;background:var(--glass2);">
            <option value="backup_and_client" ${status.google_drive_mode === 'backup_and_client' || !status.google_drive_mode ? 'selected' : ''}>Use Google Drive for backup And Client</option>
            <option value="only_client" ${status.google_drive_mode === 'only_client' ? 'selected' : ''}>Only Client</option>
            <option value="only_backup" ${status.google_drive_mode === 'only_backup' ? 'selected' : ''}>Only Backup</option>
            <option value="disabled" ${status.google_drive_mode === 'disabled' ? 'selected' : ''}>Disable</option>
          </select>
          <button class="btn p" id="save-drive-mode" style="padding:8px 16px;font-size:13px;">Save Drive Mode</button>
        </div>
        <p class="muted" style="margin:6px 0 0;font-size:12px;">Controls whether Google Drive handles both Client Document Portals and System Backups, is dedicated solely to Client Portals or Backups, or is disabled.</p>
      </div>
      <div class="row" style="margin-top:20px;">
        <button class="btn secondary" id="upload-google"><svg class="i" aria-hidden="true"><use href="#upload"/></svg>Upload credentials</button>
        <button class="btn p" id="connect-google"><svg class="i" aria-hidden="true"><use href="#drive"/></svg>Connect Google Drive</button>
        <button class="btn secondary" id="create-portals"><svg class="i" aria-hidden="true"><use href="#folder"/></svg>Create client folder links</button>
      </div>
      <div id="result" style="margin-top:12px;"></div>
    </div>
  `;
  const field = id => document.getElementById(id), result = field('result');
  const copyBtn = field('copy-redirect-uri');
  if (copyBtn) {
    copyBtn.onclick = async () => {
      const uri = status.redirect_uri || '';
      if (!uri) return;
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(uri);
        } else {
          throw new Error('Clipboard API unavailable');
        }
      } catch (_) {
        try {
          const ta = document.createElement('textarea');
          ta.value = uri;
          ta.setAttribute('readonly', '');
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          const ok = document.execCommand('copy');
          document.body.removeChild(ta);
          if (!ok) throw new Error('execCommand copy failed');
        } catch (err) {
          if (typeof showNativeToast === 'function') {
            showNativeToast('Could not copy Redirect URI', 'error');
          }
          return;
        }
      }
      const label = copyBtn.querySelector('.vs-copy-label');
      copyBtn.classList.add('copied');
      if (label) label.textContent = 'Copied!';
      if (typeof showNativeToast === 'function') {
        showNativeToast('Redirect URI copied!', 'success');
      }
      setTimeout(() => {
        copyBtn.classList.remove('copied');
        if (label) label.textContent = 'Copy';
      }, 1800);
    };
  }
  field('save-drive-mode').onclick = async () => {
    try {
      const mode = field('drive-usage-mode').value;
      await api('/api/settings', {
        method: 'POST',
        body: JSON.stringify({ google_drive_mode: mode })
      });
      result.innerHTML = message(`Google Drive mode updated to: <strong>${field('drive-usage-mode').selectedOptions[0].text}</strong>`);
    } catch (e) {
      result.innerHTML = message(e.message, true);
    }
  };
  field('upload-google').onclick = async () => {
    try {
      const file = field('google-credentials').files[0];
      if (!file) throw Error('Choose the OAuth credentials JSON file.');
      const pb = showGlassProgressBar({ title: 'Uploading Credentials', subtitle: 'Processing OAuth JSON...' });
      pb.simulate(600);
      await api('/api/google/credentials', { method: 'POST', body: JSON.stringify({ file_base64: await fileToBase64(file) }) });
      await pb.finish('Google Credentials Uploaded Successfully');
      result.innerHTML = message('Credentials uploaded. Click Connect Google Drive.');
    } catch (e) {
      const existingPb = document.querySelector('.vs-progress-backdrop');
      if (existingPb) existingPb.remove();
      result.innerHTML = message(e.message, true);
    }
  };
  field('connect-google').onclick = async () => {
    try {
      const r = await api('/api/google/connect', { method: 'POST', body: '{}' });
      if (window.TauriBridge && typeof window.TauriBridge.openPath === 'function') {
        try {
          await window.TauriBridge.openPath(r.authorization_url);
        } catch (_) {
          window.open(r.authorization_url, '_blank');
        }
      } else {
        window.open(r.authorization_url, '_blank');
      }
      result.innerHTML = message('Google authorization opened in your browser. Complete sign-in, and this page will update automatically.');

      let pollTimer = null;
      let attempts = 0;
      const maxAttempts = 80; // 120s at 1.5s interval

      const cleanup = () => {
        window.removeEventListener('message', onMsg);
        if (pollTimer) {
          clearInterval(pollTimer);
          pollTimer = null;
        }
      };

      const onMsg = async (ev) => {
        if (ev.data && ev.data.type === 'GOOGLE_DRIVE_CONNECTED') {
          cleanup();
          await drive(targetEl);
        }
      };
      window.addEventListener('message', onMsg);

      pollTimer = setInterval(async () => {
        attempts++;
        if (!document.body.contains(targetEl) || !field('connect-google') || attempts > maxAttempts) {
          cleanup();
          return;
        }
        try {
          const st = await api('/api/google/status');
          if (st && st.connected) {
            cleanup();
            await drive(targetEl);
          }
        } catch (_) {}
      }, 1500);
    } catch (e) { result.innerHTML = message(e.message, true); }
  };
  field('create-portals').onclick = async () => {
    const btn = field('create-portals');
    try {
      btn.disabled = true;
      btn.textContent = 'Generating PDFs…';
      const pb = showGlassProgressBar({ title: 'Generating Portal Access PDFs', subtitle: 'Creating access PDFs with QR codes...' });
      pb.simulate(1400);
      const r = await api('/api/google/create-client-portals', { method: 'POST', body: '{}' });
      await pb.finish(`Generated ${r.created + r.already_present} Client Portal PDFs`);
      const msg = `Successfully generated/updated ${r.created + r.already_present} Client Document Access PDFs in "${settings.local_root || 'D:\\Code Trial'}\\Client Access Links".`;
      result.innerHTML = message(msg);
    } catch (e) {
      const existingPb = document.querySelector('.vs-progress-backdrop');
      if (existingPb) existingPb.remove();
      result.innerHTML = message(e.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = 'Create client folder links';
    }
  };

  if (window.GlassUI && window.GlassUI.enhanceAllSelects) {
    window.GlassUI.enhanceAllSelects(targetEl);
  }
}

async function activity() {
  let jobs = [], activityLog = [];
  try {
    const res = await api('/api/jobs');
    jobs = Array.isArray(res) ? res : (res && Array.isArray(res.jobs) ? res.jobs : []);
  } catch (_) {}
  try {
    const res = await api('/api/activity-log');
    activityLog = Array.isArray(res) ? res : (res && Array.isArray(res.events) ? res.events : (res && Array.isArray(res.logs) ? res.logs : []));
  } catch (_) {}

  // Fetch Studio Recent Operations from localStorage
  let studioOps = [];
  try {
    const rawOps = localStorage.getItem('vs_studio_recent_ops');
    if (rawOps) studioOps = JSON.parse(rawOps);
  } catch (_) {}
  if (!Array.isArray(studioOps)) studioOps = [];

  const eventIcon = (type) => {
    if (type.includes('import')) return '<div class="event-icon import"><svg class="i" style="width:14px;height:14px;" aria-hidden="true"><use href="#upload"/></svg></div>';
    if (type.includes('replace')) return '<div class="event-icon replace"><svg class="i" style="width:14px;height:14px;" aria-hidden="true"><use href="#refresh"/></svg></div>';
    if (type.includes('skip')) return '<div class="event-icon skip">&rarr;</div>';
    if (type.includes('rename')) return '<div class="event-icon rename"><svg class="i" style="width:14px;height:14px;" aria-hidden="true"><use href="#edit"/></svg></div>';
    if (type.includes('folder') || type.includes('reconcil')) return '<div class="event-icon folder"><svg class="i" style="width:14px;height:14px;" aria-hidden="true"><use href="#folder"/></svg></div>';
    if (type.includes('revok') || type.includes('revert')) return '<div class="event-icon skip" style="background:#fee2e2;color:#991b1b;"><svg class="i" style="width:14px;height:14px;" aria-hidden="true"><use href="#refresh"/></svg></div>';
    return '<div class="event-icon import"><svg class="i" style="width:14px;height:14px;" aria-hidden="true"><use href="#activity"/></svg></div>';
  };

  // State for filing activity filters
  let filterDate = '';
  let filterUser = '';
  let filterClient = '';
  let filterDoc = '';

  const renderFilingTableRows = (filteredJobs) => {
    if (filteredJobs.length === 0) {
      return '<tr><td colspan="7" class="muted" style="text-align:center;padding:18px;">No matching filing activity found.</td></tr>';
    }
    return filteredJobs.map((j) => `
      <tr style="${j.status === 'revoked' ? 'opacity:0.65;background:#f8fafc;' : ''}">
        <td>${new Date(j.created_at).toLocaleString()}</td>
        <td><b>${escapeHtml(j.actor || 'Host')}</b></td>
        <td><b>${escapeHtml(j.client_name)}</b><br><small class="muted">${escapeHtml(j.client_file_no)}</small></td>
        <td><code>${escapeHtml(j.destination_folder || j.target_folder || (j.service + ' / ' + j.period))}</code></td>
        <td><b>${escapeHtml(j.document_name)}</b></td>
        <td>
          <span class="chip ${j.status === 'revoked' ? 'w' : (j.status === 'saved' ? '' : 'w')}">${escapeHtml(j.status)}</span>
          ${j.reverted_at ? `<br><small class="muted">Reverted ${new Date(j.reverted_at).toLocaleTimeString()}</small>` : ''}
        </td>
        <td style="text-align:right;">
          ${j.is_revocable && j.status !== 'revoked' ? `
            <button class="btn ib d tip btn-revert-job" data-t="Revert" data-id="${escapeHtml(j.id)}" data-doc="${escapeHtml(j.document_name)}" aria-label="Revert"><svg class="i" aria-hidden="true"><use href="#refresh"/></svg></button>
          ` : (j.status === 'revoked' ? `
            <span style="color:#64748b;font-size:11px;font-style:italic;">Safe Archived</span>
          ` : `
            <span class="muted" style="font-size:11px;">Completed</span>
          `)}
        </td>
      </tr>
    `).join('');
  };

  content.innerHTML = `
    <!-- 1. RECENT FILING ACTIVITY WITH FILTERS -->
    <div class="glass card">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
        <div>
          <h1>Recent filing activity</h1>
          <p class="muted">Live log of saved filings. Filter by date, user, client, or document. Revert top 5 tasks with 30-day auto-cleanup.</p>
        </div>
      </div>

      <!-- FILTER CONTROLS BAR -->
      <div class="activity-filter-bar">
        <input type="date" class="activity-filter-input" id="act-filter-date" title="Filter by date">
        <input type="text" class="activity-filter-input" id="act-filter-user" placeholder="Filter User..." title="Filter by user">
        <input type="text" class="activity-filter-input" id="act-filter-client" placeholder="Filter Client..." title="Filter by client">
        <input type="text" class="activity-filter-input" id="act-filter-doc" placeholder="Filter Document..." title="Filter by document name">
        <button type="button" class="activity-clear-btn" id="act-filter-clear">Clear Filters</button>
      </div>

      <div id="activity-alert"></div>
      <div class="tw">
        <table>
          <thead>
            <tr>
              <th>Time</th>
              <th>User</th>
              <th>Client</th>
              <th>Destination Directory</th>
              <th>Document</th>
              <th>Status</th>
              <th style="text-align:right;">Action</th>
            </tr>
          </thead>
          <tbody id="activity-jobs-tbody">
            ${renderFilingTableRows(jobs)}
          </tbody>
        </table>
      </div>
    </div>

    <!-- 2. PDF STUDIO OPERATIONS LOG -->
    <div class="glass card" style="margin-top: 20px;">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
        <div>
          <h2 style="display:flex;align-items:center;gap:8px;">
            <svg class="i" style="width:20px;height:20px;stroke:#2563eb;"><use href="#file"/></svg>
            PDF Studio Operations
          </h2>
          <p class="muted">Historical audit trail of all merges, splits, watermarks, compressions, and page extractions.</p>
        </div>
        ${studioOps.length > 0 ? `
          <button type="button" class="btn btn-sm secondary" id="btn-clear-studio-ops" style="font-size:11.5px;padding:4px 10px;">
            Clear History
          </button>
        ` : ''}
      </div>
      <div class="tw">
        <table>
          <thead>
            <tr>
              <th>File</th>
              <th>Operation</th>
              <th>Timestamp</th>
              <th>Status</th>
              <th style="text-align:right;">Action</th>
            </tr>
          </thead>
          <tbody id="activity-studio-tbody">
            ${studioOps.length === 0 ? '<tr><td colspan="5" class="muted" style="text-align:center;padding:18px;">No PDF Studio operations recorded yet.</td></tr>' : studioOps.map(op => `
              <tr>
                <td><b>${escapeHtml(op.file)}</b></td>
                <td><span class="chip" style="font-weight:600;color:#2563eb;background:#eff6ff;">${escapeHtml(op.operation)}</span></td>
                <td><small class="muted">${escapeHtml(op.date)}</small></td>
                <td><span class="chip" style="color:#16a34a;background:#f0fdf4;">${escapeHtml(op.status || 'Completed')}</span></td>
                <td style="text-align:right;">
                  <button type="button" class="btn btn-sm" onclick="safeNavigate('studio')" style="font-size:11px;padding:3px 8px;">Open Studio</button>
                </td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
    </div>

    <!-- 3. SYSTEM ACTIVITY LOG -->
    <div class="glass card" style="margin-top: 20px;">
      <h2>System Activity Log</h2>
      <p class="muted">Import, replace, rename, reconciliation, folder, and security events.</p>
      ${activityLog.length === 0 ? '<p class="muted">No activity events recorded yet.</p>' :
        activityLog.slice(0, 100).map(e => `
          <div class="activity-event">
            ${eventIcon(e.event_type)}
            <div class="event-body">
              <strong>${escapeHtml(e.event_type)}</strong>
              ${e.client_name ? ` — ${escapeHtml(e.client_name)}` : ''}
              ${e.client_file_no ? ` <small>(${escapeHtml(e.client_file_no)})</small>` : ''}
              ${e.details ? `<br><small>${escapeHtml(e.details)}</small>` : ''}
              ${e.actor ? `<br><small class="muted">by ${escapeHtml(e.actor)}</small>` : ''}
            </div>
            <span class="event-time">${new Date(e.created_at).toLocaleString()}</span>
          </div>
        `).join('')}
    </div>
  `;

  // Bind Filtering Logic
  const dateInput = document.getElementById('act-filter-date');
  const userInput = document.getElementById('act-filter-user');
  const clientInput = document.getElementById('act-filter-client');
  const docInput = document.getElementById('act-filter-doc');
  const clearBtn = document.getElementById('act-filter-clear');
  const tbody = document.getElementById('activity-jobs-tbody');

  const applyFilters = () => {
    const fDate = dateInput.value.trim();
    const fUser = userInput.value.trim().toLowerCase();
    const fClient = clientInput.value.trim().toLowerCase();
    const fDoc = docInput.value.trim().toLowerCase();

    const filtered = jobs.filter(j => {
      if (fDate) {
        const jDate = new Date(j.created_at).toISOString().split('T')[0];
        if (jDate !== fDate) return false;
      }
      if (fUser) {
        const u = (j.actor || 'Host').toLowerCase();
        if (!u.includes(fUser)) return false;
      }
      if (fClient) {
        const cName = (j.client_name || '').toLowerCase();
        const cNo = (j.client_file_no || '').toLowerCase();
        if (!cName.includes(fClient) && !cNo.includes(fClient)) return false;
      }
      if (fDoc) {
        const d = (j.document_name || '').toLowerCase();
        if (!d.includes(fDoc)) return false;
      }
      return true;
    });

    if (tbody) tbody.innerHTML = renderFilingTableRows(filtered);
    bindRevertButtons();
  };

  if (dateInput) dateInput.oninput = applyFilters;
  if (userInput) userInput.oninput = applyFilters;
  if (clientInput) clientInput.oninput = applyFilters;
  if (docInput) docInput.oninput = applyFilters;
  if (clearBtn) {
    clearBtn.onclick = () => {
      dateInput.value = '';
      userInput.value = '';
      clientInput.value = '';
      docInput.value = '';
      applyFilters();
    };
  }

  // Clear Studio History button
  const clearStudioBtn = document.getElementById('btn-clear-studio-ops');
  if (clearStudioBtn) {
    clearStudioBtn.onclick = () => {
      localStorage.removeItem('vs_studio_recent_ops');
      const studioTbody = document.getElementById('activity-studio-tbody');
      if (studioTbody) {
        studioTbody.innerHTML = '<tr><td colspan="5" class="muted" style="text-align:center;padding:18px;">No PDF Studio operations recorded yet.</td></tr>';
      }
      clearStudioBtn.remove();
    };
  }

  function bindRevertButtons() {
    content.querySelectorAll('.btn-revert-job').forEach(btn => {
      btn.onclick = async () => {
        const docName = btn.dataset.doc;
        if (!confirm(`Are you sure you want to revert "${docName}"?\n\nThe saved file will be safely shifted to the Revoked Archive folder (auto-cleaned per 30-day retention).`)) return;
        try {
          btn.disabled = true;
          btn.textContent = 'Reverting...';
          const res = await api('/api/jobs/revert', { method: 'POST', body: JSON.stringify({ job_id: btn.dataset.id }) });
          await activity();
          const alertBox = document.getElementById('activity-alert');
          if (alertBox) {
            alertBox.innerHTML = message(`✓ ${res.message || 'Task reverted successfully.'}`);
          }
        } catch (e) {
          alert(e.message);
          btn.disabled = false;
          btn.textContent = '↩ Revert';
        }
      };
    });
  }
  bindRevertButtons();
}

async function usersPage() {
  let isClient = false;
  try {
    if (window.TauriBridge && typeof window.TauriBridge.isClientMode === 'function') {
      isClient = await window.TauriBridge.isClientMode();
    }
  } catch (_) {}

  if (!currentUser) {
    try {
      const st = await api('/api/auth/status');
      if (st && st.user) currentUser = st.user;
    } catch (_) {}
  }
  if (currentUser?.role !== 'host') {
    if (!isClient) {
      content.innerHTML = `
        <div class="card" style="max-width:540px;margin:40px auto;text-align:center;padding:28px;">
          <h2 style="margin-top:0;">Host Administrator Authentication Required</h2>
          <p class="muted" style="margin-bottom:20px;font-size:13px;">
            You are currently accessing from the Host PC console, but your active session (${escapeHtml(currentUser?.user_id || 'Staff')}) does not have Host Administrator authority.
          </p>
          <button class="primary" id="btn-switch-to-host-login" style="padding:10px 24px;font-weight:700;">Sign In as Host Administrator</button>
        </div>
      `;
      document.querySelector('#btn-switch-to-host-login')?.addEventListener('click', () => {
        showAuthModal('host-login');
      });
      return;
    }
    content.innerHTML = message('Access restricted to Host administrator.', true);
    return;
  }
  const data = await api('/api/admin/users');
  const pendingRequests = data.requests.filter(r => r.status === 'pending');

  let hostLanAddr = '192.168.1.50:8768';
  try {
    const hStat = await api('/api/desktop/health');
    if (hStat && hStat.host_address) hostLanAddr = hStat.host_address;
  } catch (_) {}

  content.innerHTML = `
    <!-- 1. Workstation Pairing (PIN Generation) Card -->
    <section class="glass card" style="border-left:4px solid var(--pc);margin-bottom:18px;">
      <div class="row" style="align-items:flex-start;justify-content:space-between;flex-wrap:wrap;gap:12px;">
        <div>
          <h2 style="margin:0 0 4px;"><svg class="i" style="color:var(--pc);"><use href="#check"/></svg>Pair Workstation (6-Digit PIN)</h2>
          <p class="muted" style="margin:0;font-size:13px;">Generate a single-use 6-digit PIN to connect staff client PCs to this Host PC.</p>
          <div style="margin-top:8px;font-size:12.5px;color:var(--ink);">
            Host Server Address for Client PCs: <code style="background:rgba(0,0,0,0.06);padding:3px 8px;border-radius:6px;font-weight:700;color:var(--pc);" id="host-lan-address-text">${escapeHtml(hostLanAddr)}</code>
          </div>
        </div>
        <div style="display:flex;gap:8px;">
          <button class="btn p" id="btn-generate-pairing-pin" style="padding:10px 18px;font-weight:700;">
            <svg class="i" aria-hidden="true"><use href="#plus"/></svg> Generate Pairing PIN
          </button>
        </div>
        <div style="display:flex;gap:8px;">
          <button class="btn secondary btn-sm" id="btn-generate-settings-pin" style="font-weight:700;">
            <svg class="i" style="width:13px;height:13px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:4px;" viewBox="0 0 24 24"><path d="M21 2l-2 2m-1.5 1.5L16 7l-4 4-2-2-4 4 2 2-2 2-2-2-2 2 3 3 6-6 4-4 1.5-1.5z"/><circle cx="7.5" cy="16.5" r="1.5"/></svg>Generate Settings Unlock PIN
          </button>
        </div>
      </div>
      <div id="pairing-pin-display-container" style="display:none;margin-top:16px;"></div>
      <div id="settings-pin-display-container" style="display:none;margin-top:16px;"></div>
    </section>

    ${pendingRequests.length > 0 ? `
    <section class="glass card" style="border-color:rgba(245,158,11,0.4);margin-bottom:16px;">
      <h2 style="color:var(--wn);"><svg class="i"><use href="#alert"/></svg>Pending workstation access requests (${pendingRequests.length})</h2>
      <div id="pending-requests-container">
        ${pendingRequests.map(r => `
          <div class="req-item" id="req-${r.request_id}" style="display:flex;justify-content:space-between;align-items:center;padding:12px 14px;border-bottom:1px solid var(--line);flex-wrap:wrap;gap:8px;">
            <div class="req-meta">
              <b>${escapeHtml(r.full_name || r.user_id)}</b> (<code>${escapeHtml(r.user_id)}</code>) &middot; Device: <strong>${escapeHtml(r.device_name)}</strong> (<code>${escapeHtml(r.ip_address)}</code>)<br>
              <small class="muted">Requested: ${new Date(r.created_at).toLocaleString()}</small>
            </div>
            <div class="acts">
              <button class="btn p btn-sm btn-approve" data-id="${r.request_id}" style="font-weight:600;">Approve & Generate 6-Digit PIN</button>
              <button class="btn d btn-sm btn-reject" data-id="${r.request_id}">Reject</button>
            </div>
          </div>
        `).join('')}
      </div>
      <div id="req-result" style="margin-top:10px;"></div>
    </section>
    ` : ''}

    <section class="glass card" style="margin-bottom:16px;">
      <h2><svg class="i"><use href="#users"/></svg>Approved devices</h2>
      <div class="tw">
        <table>
          <thead>
            <tr>
              <th>Device</th>
              <th>User</th>
              <th>IP Address</th>
              <th>Last active</th>
              <th>Status</th>
              <th style="text-align:right;">Actions</th>
            </tr>
          </thead>
          <tbody>
            ${data.devices.map(d => `
              <tr>
                <td><b>${escapeHtml(d.device_name)}</b><br><small class="muted" style="font-family:monospace;">${escapeHtml((d.device_id || '').substring(0, 16))}...</small></td>
                <td>${escapeHtml(d.user_id)}</td>
                <td><code>${escapeHtml(d.ip_address)}</code></td>
                <td>${d.last_seen_at ? new Date(d.last_seen_at).toLocaleString() : 'Never'}</td>
                <td><span class="chip ${d.status === 'approved' ? '' : 'w'}">${escapeHtml(d.status)}</span></td>
                <td>
                  <div class="acts">
                    ${d.status === 'approved' ? `
                      <button class="btn btn-sm btn-toggle-dev" data-id="${d.device_id}" data-status="disabled">Disable</button>
                      <button class="btn ib d tip btn-revoke-dev" data-t="Revoke" aria-label="Revoke device" data-id="${d.device_id}"><svg class="i"><use href="#trash"/></svg></button>
                    ` : d.status === 'disabled' ? `
                      <button class="btn p btn-sm btn-toggle-dev" data-id="${d.device_id}" data-status="approved">Enable</button>
                      <button class="btn ib d tip btn-revoke-dev" data-t="Revoke" aria-label="Revoke device" data-id="${d.device_id}"><svg class="i"><use href="#trash"/></svg></button>
                    ` : `<span class="muted">Revoked</span>`}
                  </div>
                </td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
    </section>

    <section class="glass card">
      <div class="row" style="margin-bottom:12px;">
        <h2><svg class="i"><use href="#users"/></svg>User accounts</h2>
        <span class="sp"></span>
        <div id="users-alert"></div>
      </div>
      <div class="tw">
        <table>
          <thead>
            <tr>
              <th>User</th>
              <th>Role</th>
              <th>Status</th>
              <th>Password (Host view)</th>
              <th>Created</th>
              <th style="text-align:right;">Actions</th>
            </tr>
          </thead>
          <tbody>
            ${data.users.map(u => `
              <tr>
                <td><b>${escapeHtml(u.user_id)}</b></td>
                <td>${u.role === 'host' ? '<b>Host Admin</b>' : 'Staff'}</td>
                <td><span class="chip ${u.status === 'active' ? '' : 'w'}">${escapeHtml(u.status)}</span></td>
                <td>
                  <div style="display:flex;align-items:center;gap:6px;">
                    <span class="pwd-display" data-uid="${escapeHtml(u.user_id)}" style="font-family:monospace;font-size:13px;letter-spacing:1px;">••••••••</span>
                    <button class="btn ib tip btn-toggle-pwd" data-uid="${escapeHtml(u.user_id)}" data-pwd="${escapeHtml(u.password_text || '')}" data-t="Show/Hide" aria-label="View Password"><svg class="i"><use href="#search"/></svg></button>
                  </div>
                </td>
                <td>${u.created_at ? new Date(u.created_at).toLocaleDateString() : 'N/A'}</td>
                <td>
                  <div class="acts">
                    ${u.role !== 'host' ? `
                      <button class="btn btn-sm btn-manage-perms" data-uid="${escapeHtml(u.user_id)}" data-name="${escapeHtml(u.full_name || u.user_id)}" data-perms='${escapeHtml(JSON.stringify(u.permissions || {}))}' style="font-weight:600;"><svg class="i" style="width:13px;height:13px;margin-right:4px;vertical-align:middle;" aria-hidden="true"><use href="#key"/></svg>Permissions</button>
                      ${u.status === 'active' ? `
                        <button class="btn btn-sm btn-toggle-user" data-user="${u.user_id}" data-status="disabled">Disable</button>
                      ` : `
                        <button class="btn p btn-sm btn-toggle-user" data-user="${u.user_id}" data-status="active">Enable</button>
                      `}
                    ` : `<span class="chip">Owner</span>`}
                    <button class="btn btn-sm btn-change-pwd" data-uid="${escapeHtml(u.user_id)}">Reset password</button>
                  </div>
                </td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
      <p class="muted" style="margin-top:12px;font-size:12.5px;">Passwords are secured in SQLite vault. Reset allows configuring a new password directly.</p>
    </section>
  `;

  // Attach handlers

  const genBtn = content.querySelector('#btn-generate-pairing-pin');
  const pinContainer = content.querySelector('#pairing-pin-display-container');
  if (genBtn && pinContainer) {
    genBtn.onclick = async () => {
      try {
        genBtn.disabled = true;
        genBtn.innerHTML = '<span class="muted">Generating...</span>';
        const res = await api('/api/host/pairing/generate-pin', { method: 'POST', body: '{}' });
        if (res && res.ok && res.pin) {
          const pin = res.pin;
          let remaining = res.expires_in_seconds || 300;
          pinContainer.style.display = 'block';
          pinContainer.innerHTML = `
            <div style="background:linear-gradient(135deg, rgba(72,105,232,0.08), rgba(99,102,241,0.12));border:1.5px dashed rgba(72,105,232,0.4);border-radius:14px;padding:20px;text-align:center;">
              <span class="muted" style="font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:0.5px;">Active Workstation Pairing PIN</span>
              <div style="display:flex;justify-content:center;gap:10px;margin:14px 0;">
                ${pin.split('').map(d => `<span style="display:inline-flex;width:44px;height:54px;align-items:center;justify-content:center;background:#fff;border:2px solid var(--pc);border-radius:10px;font-size:26px;font-weight:800;color:var(--pc);box-shadow:0 4px 12px rgba(72,105,232,0.15);">${d}</span>`).join('')}
              </div>
              <p style="margin:0 0 10px;font-size:13px;color:var(--ink);">
                Enter these 6 digits on the <strong>Client Workstation</strong> to pair instantly.<br>
                <span id="pin-countdown-text" style="color:var(--muted);font-size:12px;">PIN expires in: <b>5:00</b></span>
              </p>
              <button class="btn secondary btn-sm" id="btn-copy-pin"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:3px;" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>Copy PIN</button>
            </div>
          `;

          if (window.__vsPinTimer) clearInterval(window.__vsPinTimer);
          window.__vsPinTimer = setInterval(() => {
            remaining--;
            const countEl = document.querySelector('#pin-countdown-text');
            if (countEl) {
              if (remaining <= 0) {
                clearInterval(window.__vsPinTimer);
                countEl.innerHTML = '<span style="color:var(--er);font-weight:700;">PIN expired. Please generate a new PIN.</span>';
              } else {
                const m = Math.floor(remaining / 60);
                const s = remaining % 60;
                countEl.innerHTML = `PIN expires in: <b>${m}:${s < 10 ? '0' : ''}${s}</b>`;
              }
            }
          }, 1000);

          document.querySelector('#btn-copy-pin')?.addEventListener('click', () => {
            navigator.clipboard.writeText(pin);
            alert(`PIN ${pin} copied to clipboard!`);
          });
        }
      } catch (err) {
        alert(`Failed to generate PIN: ${err.message}`);
      } finally {
        genBtn.disabled = false;
        genBtn.innerHTML = '<svg class="i" aria-hidden="true"><use href="#plus"/></svg> Generate Pairing PIN';
      }
    };
  }

  content.querySelectorAll('.btn-approve').forEach(btn => {
    btn.onclick = async () => {
      try {
        btn.disabled = true;
        btn.textContent = 'Approving & Generating PIN...';
        const res = await api('/api/admin/requests/approve', { method: 'POST', body: JSON.stringify({ request_id: btn.dataset.id }) });
        if (res && res.pin) {
          showHostApprovalPinModal(res.pin, res.full_name || res.user_id, res.expires_in_seconds || 600);
        }
        await usersPage();
      } catch (e) { alert(e.message); btn.disabled = false; btn.textContent = 'Approve & Generate 6-Digit PIN'; }
    };
  });

  content.querySelectorAll('.btn-manage-perms').forEach(btn => {
    btn.onclick = () => {
      let pObj = {};
      try { pObj = JSON.parse(btn.dataset.perms || '{}'); } catch (_) {}
      openUserPermissionsModal(btn.dataset.uid, btn.dataset.name, pObj);
    };
  });

  const btnGenSettingsPin = content.querySelector('#btn-generate-settings-pin');
  const settingsPinContainer = content.querySelector('#settings-pin-display-container');
  if (btnGenSettingsPin && settingsPinContainer) {
    btnGenSettingsPin.onclick = async () => {
      try {
        btnGenSettingsPin.disabled = true;
        const res = await api('/api/admin/settings/generate-unlock-pin', { method: 'POST', body: '{}' });
        if (res && res.pin) {
          settingsPinContainer.style.display = 'block';
          settingsPinContainer.innerHTML = `
            <div style="background:rgba(254,243,199,0.7);border:1.5px dashed rgba(245,158,11,0.6);border-radius:14px;padding:16px 20px;text-align:center;">
              <span style="font-size:12px;font-weight:700;color:#92400e;text-transform:uppercase;">Host Authorization Unlock PIN (Settings)</span>
              <div style="display:flex;justify-content:center;gap:8px;margin:12px 0;">
                ${res.pin.split('').map(d => `<span style="display:inline-flex;width:40px;height:50px;align-items:center;justify-content:center;background:#fff;border:2px solid #f59e0b;border-radius:10px;font-size:24px;font-weight:800;color:#b45309;box-shadow:0 3px 10px rgba(245,158,11,0.2);">${d}</span>`).join('')}
              </div>
              <p style="margin:0 0 8px;font-size:12.5px;color:#78350f;">
                Give this 6-digit Unlock PIN to staff to authorize settings modification on their PC.<br>
                Valid for 15 minutes (single-use).
              </p>
              <button class="btn secondary btn-sm" id="btn-copy-settings-unlock-pin"><svg class="i" style="width:12px;height:12px;stroke:currentColor;fill:none;vertical-align:middle;margin-right:3px;" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>Copy PIN</button>
            </div>
          `;
          document.querySelector('#btn-copy-settings-unlock-pin')?.addEventListener('click', () => {
            navigator.clipboard.writeText(res.pin);
            alert(`Unlock PIN ${res.pin} copied!`);
          });
        }
      } catch (err) {
        alert(`Failed to generate Settings PIN: ${err.message}`);
      } finally {
        btnGenSettingsPin.disabled = false;
      }
    };
  }

  content.querySelectorAll('.btn-reject').forEach(btn => {
    btn.onclick = async () => {
      try {
        btn.disabled = true;
        await api('/api/admin/requests/reject', { method: 'POST', body: JSON.stringify({ request_id: btn.dataset.id }) });
        await usersPage();
      } catch (e) { alert(e.message); }
    };
  });

  content.querySelectorAll('.btn-revoke-dev').forEach(btn => {
    btn.onclick = async () => {
      if (!confirm('Are you sure you want to revoke access for this device? Only this specific device will be blocked.')) return;
      try {
        await api('/api/admin/devices/revoke', { method: 'POST', body: JSON.stringify({ device_id: btn.dataset.id }) });
        await usersPage();
      } catch (e) { alert(e.message); }
    };
  });

  content.querySelectorAll('.btn-toggle-dev').forEach(btn => {
    btn.onclick = async () => {
      try {
        await api('/api/admin/devices/status', { method: 'POST', body: JSON.stringify({ device_id: btn.dataset.id, status: btn.dataset.status }) });
        await usersPage();
      } catch (e) { alert(e.message); }
    };
  });

  content.querySelectorAll('.btn-toggle-user').forEach(btn => {
    btn.onclick = async () => {
      try {
        await api('/api/admin/users/status', { method: 'POST', body: JSON.stringify({ user_id: btn.dataset.user, status: btn.dataset.status }) });
        await usersPage();
      } catch (e) { alert(e.message); }
    };
  });

  content.querySelectorAll('.btn-toggle-pwd').forEach(btn => {
    btn.onclick = () => {
      const uid = btn.dataset.uid;
      const span = content.querySelector(`.pwd-display[data-uid="${uid}"]`);
      if (!span) return;
      if (span.textContent === '••••••••') {
        span.textContent = btn.dataset.pwd || '(Not saved)';
        span.style.color = '#0A1F44';
        span.style.fontWeight = '700';
        btn.textContent = 'Hide';
      } else {
        span.textContent = '••••••••';
        span.style.color = '';
        span.style.fontWeight = '';
        btn.textContent = 'View';
      }
    };
  });

  content.querySelectorAll('.btn-change-pwd').forEach(btn => {
    btn.onclick = () => {
      const uid = btn.dataset.uid;
      showChangePasswordModal(uid, async (newPwd) => {
        try {
          const res = await api('/api/admin/users/password', {
            method: 'POST',
            body: JSON.stringify({ user_id: uid, password: newPwd })
          });
          await usersPage();
          const alertBox = document.getElementById('users-alert');
          if (alertBox) {
            alertBox.innerHTML = message(`✓ ${res.message || 'Password updated successfully.'}`);
          }
        } catch (err) {
          alert(err.message);
        }
      });
    };
  });
}

function showChangePasswordModal(userId, onSave) {
  const overlay = document.createElement('div');
  overlay.className = 'custom-modal-overlay';
  overlay.innerHTML = `
    <div class="custom-modal-card" style="max-width:440px;">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:16px;">
        <h3 style="margin:0;font-size:17px;font-weight:700;color:#0A1F44;">Change Password</h3>
        <button class="modal-close" style="background:none;border:none;font-size:22px;color:#64748b;cursor:pointer;">×</button>
      </div>
      <p class="muted" style="margin-bottom:16px;font-size:13px;">Set a new password for account <b>${escapeHtml(userId)}</b>. As Host, you can view and update this credentials anytime.</p>
      
      <div style="margin-bottom:14px;">
        <label style="display:block;font-size:12px;font-weight:600;margin-bottom:6px;color:#334155;">New Password (min. 6 chars) *</label>
        <div style="display:flex;gap:6px;">
          <input id="modal-new-pwd" type="password" placeholder="Enter new password" style="flex:1;padding:8px 12px;border:1px solid #cbd5e1;border-radius:8px;font-size:13px;">
          <button type="button" id="toggle-new-pwd" class="secondary" style="padding:0 12px;font-size:12px;">View</button>
        </div>
      </div>
      
      <div style="margin-bottom:18px;">
        <label style="display:block;font-size:12px;font-weight:600;margin-bottom:6px;color:#334155;">Confirm New Password *</label>
        <input id="modal-confirm-pwd" type="password" placeholder="Repeat new password" style="width:100%;box-sizing:border-box;padding:8px 12px;border:1px solid #cbd5e1;border-radius:8px;font-size:13px;">
      </div>
      
      <div id="modal-pwd-err" style="color:#ef4444;font-size:12px;margin-bottom:12px;"></div>
      
      <div style="display:flex;justify-content:flex-end;gap:8px;">
        <button type="button" class="secondary" id="modal-pwd-cancel" style="padding:7px 16px;">Cancel</button>
        <button type="button" class="primary" id="modal-pwd-save" style="padding:7px 18px;">Update Password</button>
      </div>
    </div>
  `;
  document.body.appendChild(overlay);
  const close = () => overlay.remove();
  overlay.querySelector('.modal-close').onclick = close;
  overlay.querySelector('#modal-pwd-cancel').onclick = close;
  overlay.onclick = e => { if (e.target === overlay) close(); };

  const toggleBtn = overlay.querySelector('#toggle-new-pwd');
  const pwdInput = overlay.querySelector('#modal-new-pwd');
  toggleBtn.onclick = () => {
    if (pwdInput.type === 'password') {
      pwdInput.type = 'text';
      toggleBtn.textContent = 'Hide';
    } else {
      pwdInput.type = 'password';
      toggleBtn.textContent = 'View';
    }
  };

  overlay.querySelector('#modal-pwd-save').onclick = async () => {
    const errBox = overlay.querySelector('#modal-pwd-err');
    errBox.textContent = '';
    const newPwd = pwdInput.value.trim();
    const confPwd = overlay.querySelector('#modal-confirm-pwd').value.trim();
    if (!newPwd) {
      errBox.textContent = 'Please enter a new password.';
      return;
    }
    if (newPwd.length < 6) {
      errBox.textContent = 'Password must be at least 6 characters.';
      return;
    }
    if (newPwd !== confPwd) {
      errBox.textContent = 'Passwords do not match.';
      return;
    }
    close();
    if (onSave) onSave(newPwd);
  };
}

var escapeHtml = window.escapeHtml || (value => String(value || '').replace(/[&<>'"]/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[char])));

/* ==========================================================================
   Dashboard Implementation
   ========================================================================== */

async function dashboard() {
  const hadSkeleton = !!document.querySelector('.vs-dashboard-skeleton');
  content.innerHTML = `
    <!-- Prominent Global Search Bar -->
    <label class="field" style="margin-bottom:16px;">
      <svg class="i" aria-hidden="true"><use href="#search"/></svg>
      <input type="text" id="dash-global-search" class="dash-search-input" placeholder="Search clients, files, or folders..." autocomplete="off" aria-label="Search clients, files, or folders">
    </label>
    <div id="dash-search-results" class="dash-search-results" style="display:none;"></div>

    <!-- Quick Stats Grid -->
    <div class="grid5" id="dash-stats-grid">
      <div class="glass stat" id="card-stat-clients" tabindex="0" role="button" style="cursor:pointer;" title="Click to view Clients">
        <span>Clients</span>
        <b id="stat-total-clients">${(clients && clients.length) || '0'}</b>
      </div>
      <div class="glass stat" id="card-stat-folders" tabindex="0" role="button" style="cursor:pointer;" title="Click to view Folders">
        <span>Folders</span>
        <b id="stat-total-folders">...</b>
      </div>
      <div class="glass stat" id="card-stat-files" tabindex="0" role="button" style="cursor:pointer;" title="Click to view Saved Files">
        <span>Files</span>
        <b id="stat-total-files">...</b>
      </div>
      <div class="glass stat" id="card-stat-cloud" tabindex="0" role="button" style="cursor:pointer;" title="Click to view Drive Sharing">
        <span>Cloud files</span>
        <b id="stat-cloud-files">...</b>
      </div>
      <div class="glass stat" id="card-stat-issues" tabindex="0" role="button" style="cursor:pointer;" title="Click to review Attention Items">
        <span>Needs attention</span>
        <b id="stat-pending-issues">0</b>
      </div>
    </div>

    <!-- Quick Actions Row -->
    <div class="row" style="margin-top:16px;flex-wrap:wrap;gap:8px;">
      <button class="btn p" id="dash-quick-add-client"><svg class="i" aria-hidden="true"><use href="#plus"/></svg>Add client</button>
      <button class="btn" id="dash-quick-save-file"><svg class="i" aria-hidden="true"><use href="#upload"/></svg>Save file</button>
      ${(currentUser?.role === 'host' && window.__vsIsClientMode !== true) ? `
      <button class="btn" id="dash-quick-pair-pin" style="font-weight:600;"><svg class="i" aria-hidden="true"><use href="#users"/></svg>Pair Workstation (PIN)</button>
      ` : ''}
      <button class="btn" id="qa-open-explorer"><svg class="i" aria-hidden="true"><use href="#folder"/></svg>Open explorer</button>
      <button class="btn" id="qa-reconcile"><svg class="i" aria-hidden="true"><use href="#refresh"/></svg>Reconcile folders</button>
      <button class="btn" id="qa-backup"><svg class="i" aria-hidden="true"><use href="#backup"/></svg>Backup</button>
      <button class="btn" id="qa-import-clients" style="display:none;"></button>
      <button class="btn" id="qa-pdf-security" style="display:none;"></button>
      <button class="btn" id="qa-add-client" style="display:none;"></button>
      <button class="btn" id="qa-save-file" style="display:none;"></button>
    </div>

    <!-- Attention Container -->
    <div id="dash-attention-container" style="display:none;margin-top:16px;"></div>

    <!-- Two-Column Layout: Recent Activity & Storage Overview -->
    <div class="two" style="margin-top:16px;">
      <!-- Column 1: Recent Activity -->
      <section class="glass card" style="display:flex;flex-direction:column;">
        <div class="row" style="margin-bottom:12px;">
          <h2 style="margin:0;"><svg class="i" aria-hidden="true"><use href="#activity"/></svg>Recent activity</h2>
          <span class="sp"></span>
          <button class="btn" id="dash-view-all-activity" style="min-height:32px;padding:0 12px;font-size:12px;">View all <svg class="i" style="width:14px;height:14px;"><use href="#send"/></svg></button>
        </div>
        <ul class="list" id="dash-recent-activity-list" style="flex:1;">
          <li><span class="muted">Loading recent activities...</span></li>
        </ul>
      </section>

      <!-- Column 2: Storage -->
      <section class="glass card">
        <div class="row" style="margin-bottom:14px;">
          <h2 style="margin:0;"><svg class="i" aria-hidden="true"><use href="#folder"/></svg>Storage</h2>
          <span class="sp"></span>
          <span id="dash-drive-badge" class="chip" style="font-size:11px;">Checking Drive...</span>
        </div>

        <!-- Local Disk -->
        <div class="row">
          <b>Local disk</b>
          <span class="sp"></span>
          <span id="dash-local-percent-badge" class="chip w">0% used</span>
        </div>
        <div class="bar" role="progressbar" aria-valuenow="0" aria-valuemin="0" aria-valuemax="100">
          <i id="dash-local-progress-bar" style="width: 0%;"></i>
        </div>
        <p class="muted" style="font-size:12.5px;margin-bottom:16px;line-height:1.5;">
          <span id="dash-local-free-text">...</span> free of <span id="dash-local-usage-text">Calculating...</span>. Backups share this disk. <a href="#backup" id="dash-open-backup-tab" style="color:var(--pc);font-weight:600;text-decoration:none;">Move backups to Drive</a>
          <span style="display:block;margin-top:4px;font-size:11.5px;">Path: <code id="dash-local-path-text">${escapeHtml((settings && settings.local_root) || 'D:\\Code Trial')}</code> &middot; Managed: <strong id="dash-local-managed-text" style="color:var(--pc);">0 B</strong></span>
        </p>

        <!-- Google Drive Cloud Storage -->
        <div class="row" style="margin-top:16px;">
          <b>Google Drive</b>
          <span class="sp"></span>
          <span id="dash-drive-cloud-status" class="chip">Connected</span>
        </div>
        <div class="bar" role="progressbar">
          <i id="dash-drive-progress-bar" style="width: 0%; background: #10b981;"></i>
        </div>
        <div id="dash-drive-storage-body">
          <p class="muted" style="font-size:12.5px;line-height:1.5;">
            <span id="dash-drive-free-text">...</span> free of <span id="dash-drive-usage-text">Connecting...</span> quota.
            <span style="display:block;margin-top:4px;font-size:11.5px;">Account: <strong id="dash-drive-account-text">...</strong> &middot; Status: <span id="dash-drive-folder-text">Synced</span> &middot; <a href="#drive" id="dash-open-drive-tab" style="color:var(--pc);font-weight:600;text-decoration:none;">Manage Drive</a></span>
          </p>
        </div>
      </section>
    </div>
  `;

  if (hadSkeleton && content) {
    content.classList.remove('tab-enter');
    void content.offsetWidth;
    content.classList.add('tab-enter');
  }

  attachDashboardEvents();
  loadDashboardData();
}


function attachDashboardEvents() {
  const navigateTo = (page) => {
    current = page;
    window.location.hash = page;
    nav();
  };

  document.querySelector('#dash-quick-add-client')?.addEventListener('click', () => {
    if (typeof showAddClientModal === 'function') showAddClientModal();
    else navigateTo('clients');
  });

  document.querySelector('#dash-quick-save-file')?.addEventListener('click', () => {
    if (typeof window.openSavePopup === 'function') {
      window.openSavePopup();
    } else {
      navigateTo('save');
    }
  });
  document.querySelector('#dash-quick-pair-pin')?.addEventListener('click', () => navigateTo('users'));
  document.querySelector('#card-stat-clients')?.addEventListener('click', () => navigateTo('clients'));
  document.querySelector('#card-stat-folders')?.addEventListener('click', () => navigateTo('folders'));
  document.querySelector('#card-stat-files')?.addEventListener('click', () => navigateTo('save'));
  document.querySelector('#card-stat-cloud')?.addEventListener('click', () => navigateTo('drive'));
  document.querySelector('#card-stat-issues')?.addEventListener('click', () => navigateTo('activity'));

  ['#card-stat-clients', '#card-stat-folders', '#card-stat-files', '#card-stat-cloud', '#card-stat-issues'].forEach(sel => {
    const el = document.querySelector(sel);
    if (el) {
      el.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          el.click();
        }
      });
    }
  });

  document.querySelector('#qa-add-client')?.addEventListener('click', () => {
    if (typeof showAddClientModal === 'function') showAddClientModal();
    else navigateTo('clients');
  });
  document.querySelector('#qa-import-clients')?.addEventListener('click', () => {
    if (typeof showImportModal === 'function') showImportModal();
    else navigateTo('clients');
  });
  document.querySelector('#qa-open-explorer')?.addEventListener('click', () => navigateTo('folders'));
  document.querySelector('#qa-save-file')?.addEventListener('click', () => navigateTo('save'));
  document.querySelector('#qa-pdf-security')?.addEventListener('click', () => {
    if (typeof showPdfSecurityModal === 'function') showPdfSecurityModal();
    else navigateTo('folders');
  });
  document.querySelector('#qa-reconcile')?.addEventListener('click', async () => {
    try {
      const pb = showGlassProgressBar({ title: 'Reconciling Filesystem', subtitle: 'Scanning local and cloud files for all clients...' });
      pb.simulate(1200);
      const res = await api('/api/folders/reconcile', { method: 'POST', body: '{}' });
      await pb.finish('Filesystem Reconciled');
      alert(`Scanned all clients: Found ${res.total_folders || 0} folders and ${res.total_files || 0} files.`);
      loadDashboardData();
    } catch (err) {
      alert(`Reconciliation error: ${err.message}`);
    }
  });
  document.querySelector('#qa-backup')?.addEventListener('click', () => navigateTo('backup'));
  document.querySelector('#dash-view-all-activity')?.addEventListener('click', () => navigateTo('activity'));
  document.querySelector('#dash-open-drive-tab')?.addEventListener('click', () => navigateTo('drive'));
  document.querySelector('#dash-open-backup-tab')?.addEventListener('click', () => navigateTo('backup'));

  // Prominent Global Live Search
  const searchInput = document.querySelector('#dash-global-search');
  const searchResults = document.querySelector('#dash-search-results');
  let searchTimer = null;

  if (searchInput && searchResults) {
    searchInput.oninput = () => {
      clearTimeout(searchTimer);
      const q = searchInput.value.trim();
      if (!q) {
        searchResults.style.display = 'none';
        searchResults.innerHTML = '';
        return;
      }
      searchTimer = setTimeout(async () => {
        try {
          const res = await api(`/api/global-search?q=${encodeURIComponent(q)}`);
          renderGlobalSearchResults(res, q, searchResults);
        } catch (err) {
          searchResults.innerHTML = `<div style="padding:10px;color:red;font-size:12px;">Search failed: ${escapeHtml(err.message)}</div>`;
          searchResults.style.display = 'block';
        }
      }, 200);
    };

    document.addEventListener('click', (e) => {
      if (!searchInput.contains(e.target) && !searchResults.contains(e.target)) {
        searchResults.style.display = 'none';
      }
    });
  }
}

function renderGlobalSearchResults(res, query, container) {
  const esc = escapeHtml;
  let html = '';
  const clientsList = res.clients || [];
  const foldersList = res.folders || [];
  const filesList = res.files || [];

  if (!clientsList.length && !foldersList.length && !filesList.length) {
    container.innerHTML = `<div style="padding:14px;text-align:center;color:var(--muted);font-size:13px;">No matching clients, folders, or files found for "${esc(query)}".</div>`;
    container.style.display = 'block';
    return;
  }

  if (clientsList.length) {
    html += `<div style="font-size:11px;font-weight:700;color:var(--muted);padding:6px 10px;text-transform:uppercase;display:flex;align-items:center;gap:6px;"><svg class="i" style="width:13px;height:13px;vertical-align:middle;" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 21v-2a4 4 0 00-4-4H5a4 4 0 00-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 00-3-3.87"/><path d="M16 3.13a4 4 0 010 7.75"/></svg><span>Clients (${clientsList.length})</span></div>`;
    html += clientsList.map(c => `
      <div class="dash-search-item" data-type="client" data-fno="${esc(c.file_no)}">
        <div>
          <strong>${esc(c.name)}</strong>
          <span class="file-meta-badge" style="margin-left:6px;font-size:10px;">${esc(c.file_no)}</span>
          ${c.client_type ? `<span class="summary-badge" style="margin-left:4px;font-size:10px;">${esc(c.client_type)}</span>` : ''}
        </div>
        <button class="primary btn-sm" style="font-size:11px;padding:3px 8px;">View Client</button>
      </div>
    `).join('');
  }

  if (foldersList.length) {
    html += `<div style="font-size:11px;font-weight:700;color:var(--muted);padding:6px 10px;text-transform:uppercase;margin-top:6px;">Folders (${foldersList.length})</div>`;
    html += foldersList.map(f => `
      <div class="dash-search-item" data-type="folder" data-fno="${esc(f.client_file_no)}" data-path="${esc(f.relative_path)}">
        <div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:80%;">
          <span>${esc(f.relative_path)}</span>
          <span class="muted" style="font-size:10px;margin-left:6px;">Client: ${esc(f.client_file_no)}</span>
        </div>
        <span class="file-meta-badge" style="font-size:10px;">${esc(f.storage_kind)}</span>
      </div>
    `).join('');
  }

  if (filesList.length) {
    html += `<div style="font-size:11px;font-weight:700;color:var(--muted);padding:6px 10px;text-transform:uppercase;margin-top:6px;">Files (${filesList.length})</div>`;
    html += filesList.map(doc => `
      <div class="dash-search-item" data-type="file" data-fno="${esc(doc.client_file_no)}" data-path="${esc(doc.relative_path)}">
        <div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:80%;">
          <span>${esc(doc.relative_path)}</span>
          <span class="muted" style="font-size:10px;margin-left:6px;">${doc.size_bytes ? formatBytes(doc.size_bytes) : ''}</span>
        </div>
        <span class="file-meta-badge" style="font-size:10px;">${esc(doc.storage_kind)}</span>
      </div>
    `).join('');
  }

  container.innerHTML = html;
  container.style.display = 'block';

  container.querySelectorAll('.dash-search-item').forEach(el => {
    el.onclick = () => {
      const type = el.dataset.type;
      const fno = el.dataset.fno;
      if (type === 'client') {
        current = 'clients';
        window.location.hash = 'clients';
        nav();
      } else if (type === 'folder' || type === 'file') {
        current = 'folders';
        window.location.hash = 'folders';
        nav();
      }
    };
  });
}

async function loadDashboardData() {
  // 1. Instant Parallel Fetch: Stats, Activity, Storage
  loadDashboardStats().catch(() => {});
  loadDashboardActivity().catch(() => {});
  loadDashboardLocalStorage().catch(() => {});
  loadDashboardCloudStorage().catch(() => {});
}

async function loadDashboardStats() {
  try {
    const data = await api('/api/dashboard/stats');
    const stats = data.stats || {};
    
    const cEl = document.querySelector('#stat-total-clients');
    const fEl = document.querySelector('#stat-total-folders');
    const docEl = document.querySelector('#stat-total-files');
    const cldEl = document.querySelector('#stat-cloud-files');
    const issEl = document.querySelector('#stat-pending-issues');

    if (cEl) cEl.textContent = stats.total_clients || '0';
    if (fEl) fEl.textContent = stats.total_folders || '0';
    if (docEl) docEl.textContent = stats.total_files || '0';
    if (cldEl) cldEl.textContent = stats.cloud_files || '0';
    if (issEl) {
      const pendingCount = Number(stats.pending_issues || 0);
      issEl.textContent = pendingCount;
      const issuesCard = document.querySelector('#card-stat-issues');
      if (issuesCard) {
        if (pendingCount > 0) issuesCard.classList.add('attention');
        else issuesCard.classList.remove('attention');
      }
    }

    const attentionContainer = document.querySelector('#dash-attention-container');
    if (attentionContainer) {
      const items = data.pending_items || [];
      if (items.length) {
        attentionContainer.innerHTML = `
          <h3 style="font-size:13px;font-weight:700;margin:0 0 8px;text-transform:uppercase;letter-spacing:0.5px;color:#b91c1c;">Attention Required</h3>
          ${items.map(item => `
            <div class="dash-attention-card ${item.severity || 'warning'}">
              <div>
                <strong>${escapeHtml(item.title)}</strong> — <span style="font-weight:normal;">${escapeHtml(item.desc)}</span>
              </div>
            </div>
          `).join('')}
        `;
      } else {
        attentionContainer.innerHTML = '';
      }
    }
  } catch (err) {
    console.warn('Dashboard stats load error:', err);
  }
}

async function loadDashboardLocalStorage() {
  try {
    const data = await api('/api/dashboard/storage');
    const localInfo = data.local;
    if (!localInfo) return;

    const pUsed = Number(localInfo.percent_used || 0);
    const barEl = document.querySelector('#dash-local-progress-bar');
    const pBadge = document.querySelector('#dash-local-percent-badge');
    const uText = document.querySelector('#dash-local-usage-text');
    const fText = document.querySelector('#dash-local-free-text');
    const mText = document.querySelector('#dash-local-managed-text');
    const pathText = document.querySelector('#dash-local-path-text');

    if (barEl) {
      barEl.style.width = `${Math.min(pUsed, 100)}%`;
      barEl.className = 'storage-progress-bar ' + (pUsed > 90 ? 'danger' : pUsed > 75 ? 'warning' : 'local');
    }
    if (pBadge) {
      pBadge.textContent = `${pUsed}% Used`;
      pBadge.className = 'summary-badge ' + (pUsed > 90 ? 'conflict' : pUsed > 75 ? 'conflict' : 'ok');
    }
    if (uText) uText.textContent = `${formatBytes(localInfo.used_bytes)} / ${formatBytes(localInfo.total_bytes)} (${pUsed}%)`;
    if (fText) fText.textContent = `${formatBytes(localInfo.free_bytes)} Free`;
    if (mText) mText.textContent = formatBytes(localInfo.managed_bytes || 0);
    if (pathText) pathText.textContent = localInfo.display_path || settings.local_root || 'D:\\Code Trial';
  } catch (err) {
    console.warn('Local storage stats load error:', err);
  }
}

async function loadDashboardCloudStorage() {
  const driveBadge = document.querySelector('#dash-drive-badge');
  const driveBody = document.querySelector('#dash-drive-storage-body');
  const driveStatusBadge = document.querySelector('#dash-drive-cloud-status');

  try {
    const driveInfo = await api('/api/dashboard/cloud');
    
    if (driveInfo && driveInfo.connected) {
      if (driveBadge) {
        driveBadge.className = 'summary-badge ok';
        driveBadge.textContent = 'Connected';
      }
      if (driveStatusBadge) {
        driveStatusBadge.className = 'summary-badge ok';
        driveStatusBadge.textContent = 'Connected';
      }
      if (driveBody) {
        const dPercent = Number(driveInfo.percent_used || 0);
        const dBar = document.querySelector('#dash-drive-progress-bar');
        const dUsageText = document.querySelector('#dash-drive-usage-text');
        const dFreeText = document.querySelector('#dash-drive-free-text');
        const dAccText = document.querySelector('#dash-drive-account-text');
        
        if (dBar) {
          dBar.style.width = `${Math.min(dPercent, 100)}%`;
          dBar.className = 'storage-progress-bar ' + (dPercent > 90 ? 'danger' : dPercent > 75 ? 'warning' : 'drive');
        }
        if (dUsageText) {
          if (driveInfo.limit_bytes) {
            dUsageText.textContent = `${formatBytes(driveInfo.usage_bytes)} / ${formatBytes(driveInfo.limit_bytes)} (${dPercent}%)`;
          } else {
            dUsageText.textContent = `${formatBytes(driveInfo.usage_bytes)} Used (Unlimited)`;
          }
        }
        if (dFreeText) {
          if (driveInfo.limit_bytes) {
            const freeBytes = Math.max(0, driveInfo.limit_bytes - driveInfo.usage_bytes);
            dFreeText.textContent = `${formatBytes(freeBytes)} Free`;
          } else {
            dFreeText.textContent = `Unlimited`;
          }
        }
        if (dAccText) {
          dAccText.textContent = driveInfo.user_email || driveInfo.user_name || 'Active Firm Account';
        }
      }
    } else {
      if (driveBadge) {
        driveBadge.className = 'summary-badge conflict';
        driveBadge.textContent = 'Not Connected';
      }
      if (driveStatusBadge) {
        driveStatusBadge.className = 'summary-badge conflict';
        driveStatusBadge.textContent = 'Not Connected';
      }
      if (driveBody) {
        driveBody.innerHTML = `
          <div style="padding:8px 0;text-align:center;">
            <p class="muted" style="margin:0 0 10px;font-size:12px;">Google Drive is not linked yet. Connect to track cloud quota & client portals.</p>
            <button class="secondary btn-sm" id="dash-connect-drive-quick" style="display:inline-flex;align-items:center;gap:6px;font-size:11.5px;padding:6px 14px;cursor:pointer;">
              <img src="google-drive.ico" style="width:14px;height:14px;object-fit:contain;">
              <span>Connect Google Drive</span>
            </button>
          </div>
        `;
        document.querySelector('#dash-connect-drive-quick')?.addEventListener('click', () => {
          current = 'drive';
          window.location.hash = 'drive';
          nav();
        });
      }
    }
  } catch (err) {
    if (driveBadge) {
      driveBadge.className = 'summary-badge conflict';
      driveBadge.textContent = 'Cloud Offline';
    }
    if (driveStatusBadge) {
      driveStatusBadge.className = 'summary-badge conflict';
      driveStatusBadge.textContent = 'Offline';
    }
  }
}

async function loadDashboardActivity() {
  try {
    const data = await api('/api/dashboard/activity');
    const activityListEl = document.querySelector('#dash-recent-activity-list');
    if (!activityListEl) return;

    const formatActionName = (action) => {
      const map = {
        'client_created': 'Client Added',
        'client_updated': 'Client Updated',
        'client_deleted': 'Client Deleted',
        'file_saved': 'File Saved',
        'backup_created': 'Manual Backup',
        'automatic_backup_created': 'Automatic Backup',
        'backup_restored': 'System Restored',
        'backup_deleted': 'Backup Deleted',
        'portal_blocked': 'Portal Blocked',
        'portal_unblocked': 'Portal Restored',
        'login': 'User Sign In',
        'logout': 'User Sign Out',
        'password_changed': 'Password Changed',
        'device_approved': 'Device Authorized'
      };
      if (map[action]) return map[action];
      return (action || 'Activity').replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase());
    };

    const acts = data.activities || [];
    if (!acts.length) {
      activityListEl.innerHTML = `<li><span class="muted" style="font-size:12px;">No activity recorded yet.</span></li>`;
    } else {
      activityListEl.innerHTML = acts.map(a => `
        <li>
          <span>
            <strong>${escapeHtml(formatActionName(a.action || a.event_type))}</strong>${a.details || a.detail ? `: ${escapeHtml(a.details || a.detail)}` : ''}
            ${a.client_file_no ? `<br><small class="muted">Client ${escapeHtml(a.client_file_no)}</small>` : ''}
          </span>
          <small class="muted">${a.created_at ? new Date(a.created_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : ''}</small>
        </li>
      `).join('');
    }

  } catch (err) {
    console.warn('Recent activity load error:', err);
  }
}


/* ==========================================================================
   Backup & Restore Page UI
   ========================================================================== */

async function backupPage(targetEl = content) {
  try {
    settings = await api('/api/settings');
  } catch (_) {}

  const backupDir = settings.backup_dir || 'D:\\AntiGravity Automation\\VS Desktop App\\data\\backups';

  targetEl.innerHTML = `
    <!-- Top Banner -->
    <div class="banner">
      <svg class="i"><use href="#backup"/></svg>
      <span>Last backup <span id="last-backup-display">${escapeHtml(settings.last_backup_time ? new Date(settings.last_backup_time).toLocaleString() : 'None Recorded')}</span> &middot; verified (SHA-256)</span>
      <span style="flex:1"></span>
      <button class="btn p" id="btn-create-backup"><svg class="i"><use href="#plus"/></svg>Create backup</button>
      <button class="btn" id="btn-restore-file"><svg class="i"><use href="#refresh"/></svg>Restore from file</button>
      <input type="file" id="backup-file-input" accept=".vsbackup" style="display:none;">
    </div>

    <!-- Schedule & Retention Glass Card -->
    <section class="glass card">
      <h2><svg class="i"><use href="#setup"/></svg>Schedule and retention</h2>
      <div class="row">
        <select class="btn" id="backup-freq-select" aria-label="Schedule">
          <option value="Daily" ${settings.backup_frequency === 'Daily' ? 'selected' : ''}>Daily (recommended)</option>
          <option value="Weekly" ${settings.backup_frequency === 'Weekly' ? 'selected' : ''}>Weekly</option>
          <option value="Monthly" ${settings.backup_frequency === 'Monthly' ? 'selected' : ''}>Monthly</option>
          <option value="Disabled" ${settings.backup_frequency === 'Disabled' ? 'selected' : ''}>Disabled</option>
        </select>
        <label class="muted" style="display:flex;align-items:center;gap:6px;">Keep last <input class="field" id="backup-retention-count" style="width:70px;min-height:38px;padding:0 8px;text-align:center;" value="${escapeHtml(settings.backup_retention_count || '10')}"> backups</label>
        <label class="muted" style="display:flex;align-items:center;gap:6px;">for <input class="field" id="backup-retention-days" style="width:70px;min-height:38px;padding:0 8px;text-align:center;" value="${escapeHtml(settings.backup_retention_days || '60')}"> days</label>
        <span class="sp"></span>
        <button class="btn" id="btn-save-backup-settings">Save schedule</button>
        <button class="btn secondary" id="btn-open-backup-dir"><svg class="i"><use href="#folder"/></svg>Open folder</button>
      </div>
      <div id="backup-settings-result" style="margin-top:10px;"></div>
      <p class="chip w" style="margin-top:14px;"><svg class="i"><use href="#alert"/></svg>Backups are stored on the same disk as your data. Add a Drive copy.</p>
    </section>

    <!-- Backup History Glass Card -->
    <section class="glass card">
      <div class="row" style="margin-bottom:14px;">
        <h2><svg class="i"><use href="#backup"/></svg>Backup history <span class="muted" id="backup-count-badge" style="font-size:12.5px;font-weight:normal;margin-left:8px;">...</span></h2>
        <span class="sp"></span>
        <button class="btn ib tip" id="btn-refresh-backups" data-t="Refresh" aria-label="Refresh backups"><svg class="i"><use href="#refresh"/></svg></button>
      </div>
      <div class="tw">
        <table>
          <thead>
            <tr>
              <th>Date</th>
              <th>Type</th>
              <th>File</th>
              <th>Size</th>
              <th>Status</th>
              <th style="text-align:right;">Actions</th>
            </tr>
          </thead>
          <tbody id="backup-history-tbody">
            <tr><td colspan="6" style="padding:20px;text-align:center;" class="muted">Loading backup history...</td></tr>
          </tbody>
        </table>
      </div>
    </section>
  `;

  attachBackupEvents();
  loadBackupHistory();
}

function attachBackupEvents() {
  document.querySelector('#btn-open-backup-dir')?.addEventListener('click', async () => {
    try {
      await api('/api/backup/open-folder', { method: 'POST', body: '{}' });
    } catch (err) {
      alert(`Could not open backups folder: ${err.message}`);
    }
  });

  document.querySelector('#btn-create-backup')?.addEventListener('click', async () => {
    const btn = document.querySelector('#btn-create-backup');
    try {
      btn.disabled = true;
      btn.textContent = 'Backing up...';
      const pb = showGlassProgressBar({ title: 'Creating System Backup', subtitle: 'Snapshotting SQLite database, clients, and configuration...' });
      pb.simulate(1000);
      const res = await api('/api/backup/create', { method: 'POST', body: JSON.stringify({ type: 'manual' }) });
      await pb.finish('Backup Verified & Saved');
      settings.last_backup_time = res.manifest?.created_at || new Date().toISOString();
      settings.last_backup_status = 'Verified';
      const lastBkpDisp = document.querySelector('#last-backup-display');
      if (lastBkpDisp) lastBkpDisp.textContent = new Date(settings.last_backup_time).toLocaleString();
      await loadBackupHistory();
    } catch (err) {
      alert(`Backup failed: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.innerHTML = `<svg class="i"><use href="#plus"/></svg>Create backup`;
    }
  });

  const fileInput = document.querySelector('#backup-file-input');
  document.querySelector('#btn-restore-file')?.addEventListener('click', () => {
    fileInput?.click();
  });

  fileInput?.addEventListener('change', async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (!window.confirm(`WARNING: Restoring will replace the current live database and application state with the contents of "${file.name}".\n\nAn automatic emergency backup will be taken before restoring.\n\nDo you want to proceed?`)) {
      fileInput.value = '';
      return;
    }

    try {
      const pb = showGlassProgressBar({ title: 'Restoring System State', subtitle: `Reading "${file.name}" and preparing atomic rollback snapshot...` });
      pb.simulate(1500);
      const b64 = await fileToBase64(file);
      await api('/api/backup/upload-restore', {
        method: 'POST',
        body: JSON.stringify({ filename: file.name, file_base64: b64 })
      });
      await pb.finish('Restore Completed Successfully');
      alert('System state restored successfully! The page will now reload.');
      window.location.reload();
    } catch (err) {
      alert(`Restoration failed: ${err.message}`);
    } finally {
      fileInput.value = '';
    }
  });

  document.querySelector('#btn-save-backup-settings')?.addEventListener('click', async () => {
    const freq = document.querySelector('#backup-freq-select').value;
    const retCount = document.querySelector('#backup-retention-count').value;
    const retDays = document.querySelector('#backup-retention-days').value;
    const resDiv = document.querySelector('#backup-settings-result');
    try {
      const updated = await api('/api/backup/settings', {
        method: 'POST',
        body: JSON.stringify({
          backup_frequency: freq,
          backup_retention_count: retCount,
          backup_retention_days: retDays
        })
      });
      settings = updated;
      resDiv.innerHTML = message('Backup schedule and retention settings saved successfully!');
    } catch (err) {
      resDiv.innerHTML = message(err.message, true);
    }
  });

  document.querySelector('#btn-refresh-backups')?.addEventListener('click', loadBackupHistory);

  if (window.GlassUI && window.GlassUI.enhanceAllSelects) {
    window.GlassUI.enhanceAllSelects(targetEl);
  }
}

async function loadBackupHistory() {
  const tbody = document.querySelector('#backup-history-tbody');
  const countBadge = document.querySelector('#backup-count-badge');
  if (!tbody) return;
  try {
    const list = await api('/api/backups');
    if (countBadge) {
      const totalBytes = (list || []).reduce((acc, b) => acc + (b.size_bytes || 0), 0);
      countBadge.textContent = `${list.length} archive(s) · ${formatBytes(totalBytes)}`;
    }
    if (!list.length) {
      tbody.innerHTML = `<tr><td colspan="6" style="padding:24px;text-align:center;" class="muted">No backups found. Click <strong>"Create backup"</strong> to generate your first verified system snapshot.</td></tr>`;
      return;
    }
    const esc = escapeHtml;
    tbody.innerHTML = list.map(b => {
      const dateStr = b.created_at || b.modified_at;
      let displayDate = esc(dateStr);
      try {
        if (dateStr) {
          const d = new Date(dateStr);
          if (!isNaN(d.getTime())) {
            displayDate = d.toLocaleString();
          }
        }
      } catch (_) {}

      const isEmergency = (b.backup_type || '').toLowerCase().includes('pre-restore') || (b.filename || '').includes('emergency');
      const typeLabel = isEmergency ? 'Emergency' : (b.backup_type ? (b.backup_type.charAt(0).toUpperCase() + b.backup_type.slice(1)) : 'Manual');
      const isUnusuallySmall = (b.size_bytes || 0) < 50000;

      return `
        <tr>
          <td style="font-weight:600;">${displayDate}</td>
          <td><span class="chip ${isEmergency ? 'w' : ''}">${esc(typeLabel)}</span></td>
          <td><code>${esc(b.filename)}</code></td>
          <td>${formatBytes(b.size_bytes || 0)}${isUnusuallySmall ? ' <span class="chip w">Unusually small</span>' : ''}</td>
          <td>
            ${b.status === 'Verified' 
              ? `<span class="chip">Verified</span>` 
              : `<span class="chip w">${esc(b.status)}</span>`}
          </td>
          <td>
            <div class="acts">
              <button class="btn btn-sm btn-restore-item" data-file="${esc(b.filename)}">Restore</button>
              <a href="/api/backup/download/${encodeURIComponent(b.filename)}" download class="btn ib tip" data-t="Download" aria-label="Download backup"><svg class="i"><use href="#dl"/></svg></a>
              <button class="btn ib d tip btn-delete-item" data-file="${esc(b.filename)}" data-t="Delete" aria-label="Delete backup"><svg class="i"><use href="#trash"/></svg></button>
            </div>
          </td>
        </tr>
      `;
    }).join('');

    tbody.querySelectorAll('.btn-restore-item').forEach(btn => {
      btn.onclick = async () => {
        const fn = btn.dataset.file;
        if (!window.confirm(`WARNING: Restoring will replace the live database with backup "${fn}".\n\nAn automatic emergency backup will be taken before restoring.\n\nDo you want to proceed?`)) return;
        try {
          const pb = showGlassProgressBar({ title: 'Restoring System State', subtitle: `Restoring from "${fn}"...` });
          pb.simulate(1500);
          await api('/api/backup/restore', { method: 'POST', body: JSON.stringify({ filename: fn }) });
          await pb.finish('Restored Successfully');
          alert('System state restored successfully! The page will now reload.');
          window.location.reload();
        } catch (err) {
          alert(`Restore failed: ${err.message}`);
        }
      };
    });

    tbody.querySelectorAll('.btn-delete-item').forEach(btn => {
      btn.onclick = async () => {
        const fn = btn.dataset.file;
        if (!window.confirm(`Are you sure you want to delete backup file "${fn}"?`)) return;
        try {
          await api('/api/backup/delete', { method: 'POST', body: JSON.stringify({ filename: fn }) });
          await loadBackupHistory();
        } catch (err) {
          alert(`Delete failed: ${err.message}`);
        }
      };
    });
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" style="padding:20px;text-align:center;color:red;">Failed to load backups: ${escapeHtml(err.message)}</td></tr>`;
  }
}

async function settingsPage(activeSubTab = settingsSubTab) {
  const perms = currentUser?.permissions || {};
  const isHost = !currentUser || currentUser.role === 'host';
  const subTabs = [
    { id: 'drive', label: 'Drive Sharing', icon: 'drive', allowed: isHost || perms.can_access_drive !== false },
    { id: 'backup', label: 'Backup & Restore', icon: 'backup', allowed: isHost || perms.can_access_backup !== false },
    { id: 'setup', label: 'Setup', icon: 'setup', allowed: isHost || perms.can_access_setup !== false }
  ].filter(t => t.allowed);

  if (!subTabs.length) {
    content.innerHTML = message('You do not have permission to access Settings.', true);
    return;
  }

  if (!subTabs.some(t => t.id === activeSubTab)) {
    activeSubTab = subTabs[0].id;
  }
  settingsSubTab = activeSubTab;

  content.innerHTML = `
    <div class="vs-settings-tabs" role="tablist" aria-label="Settings sections">
      ${subTabs.map(t => `
        <button type="button" role="tab" class="vs-settings-tab${t.id === activeSubTab ? ' active' : ''}" data-subtab="${t.id}" aria-selected="${t.id === activeSubTab ? 'true' : 'false'}">
          <svg class="i" aria-hidden="true"><use href="#${t.icon}"/></svg>
          <span>${t.label}</span>
        </button>
      `).join('')}
    </div>
    <div id="settings-tab-body"></div>
  `;

  const bodyEl = document.getElementById('settings-tab-body');
  const renderSubTab = async (tabId) => {
    if (!bodyEl) return;
    settingsSubTab = tabId;
    content.querySelectorAll('.vs-settings-tab').forEach(btn => {
      const isAct = btn.dataset.subtab === tabId;
      btn.classList.toggle('active', isAct);
      btn.setAttribute('aria-selected', isAct ? 'true' : 'false');
    });
    if (tabId === 'drive') await drive(bodyEl);
    else if (tabId === 'backup') await backupPage(bodyEl);
    else setup(bodyEl);
  };

  content.querySelectorAll('.vs-settings-tab').forEach(btn => {
    btn.onclick = () => renderSubTab(btn.dataset.subtab);
  });

  await renderSubTab(activeSubTab);
}

async function render() {
  if (current === 'vs-ai' || current === 'ai') {
    document.body.classList.add('page-vs-ai-active');
  } else {
    document.body.classList.remove('page-vs-ai-active');
  }
  if (current === 'dashboard') await dashboard();
  else if (current === 'settings') await settingsPage(settingsSubTab);
  else if (current === 'setup') await settingsPage('setup');
  else if (current === 'clients') clientsPage();
  else if (current === 'folders') folders();
  else if (current === 'drive') await settingsPage('drive');
  else if (current === 'save') save();
  else if (current === 'backup') await settingsPage('backup');
  else if (current === 'users') await usersPage();
  else if (current === 'pdf-studio' || current === 'studio') {
    const fn = window.pdfStudioPage || (typeof pdfStudioPage === 'function' ? pdfStudioPage : null);
    if (fn) await fn();
  }
  else if (current === 'vs-ai' || current === 'ai') {
    if (typeof renderVsAi === 'function') await renderVsAi();
    else if (typeof render_page_vs_ai === 'function') await render_page_vs_ai();
  }
  else if (current === 'automation') {
    if (typeof automationPage === 'function') await automationPage();
  }
  else await activity();
}

document.querySelectorAll('nav button').forEach(b => b.onclick = () => {
  current = b.dataset.page;
  window.location.hash = current;
  nav();
});

function applyHashRoute() {
  const rawHash = (window.location.hash || '').replace('#', '').trim();
  const hash = rawHash.split('?')[0];
  if (!hash || hash === current) return;
  if (hash === 'dashboard') {
    current = 'dashboard';
    nav();
  } else if (hash === 'save' || hash === 'save-files') {
    current = 'save';
    nav();
  } else if (hash === 'pdf-studio' || hash === 'studio') {
    current = 'pdf-studio';
    nav();
  } else if (hash === 'vs-ai' || hash === 'ai') {
    current = 'vs-ai';
    nav();
  } else if (hash === 'clients') {
    current = 'clients';
    nav();
  } else if (hash === 'folders') {
    current = 'folders';
    nav();
  } else if (hash === 'settings') {
    current = 'settings';
    nav();
  } else if (hash === 'drive' || hash === 'backup' || hash === 'setup') {
    settingsSubTab = hash;
    current = 'settings';
    nav();
  } else if (hash === 'activity') {
    current = 'activity';
    nav();
  }
}

window.addEventListener('hashchange', applyHashRoute);

// Extension communication handoff bridge
window.addEventListener('message', async (event) => {
  if (event.data && event.data.type === 'VS_GET_EXTENSION_PAIRING_CODE') {
    try {
      const res = await api('/api/auth/extension-code', { method: 'POST', body: '{}' });
      window.postMessage({ type: 'VS_EXTENSION_PAIRING_CODE_RESPONSE', ok: true, code: res.code, user_id: res.user_id, device_id: res.device_id }, '*');
    } catch (err) {
      window.postMessage({ type: 'VS_EXTENSION_PAIRING_CODE_RESPONSE', ok: false, error: err.message }, '*');
    }
  }
});

// Pre-route check: if launched via extension or directly targeting Save
(function preRouteCheck() {
  const urlParams = new URLSearchParams(window.location.search);
  if (urlParams.get('from_extension') === '1' || urlParams.get('skip_animation') === '1' || window.location.hash === '#save' || window.location.hash === '#save-files') {
    current = 'save';
    if (typeof dismissStartupAnimationImmediately === 'function') {
      dismissStartupAnimationImmediately();
    }
  } else if (urlParams.get('launch_pdf') === '1' || window.location.hash === '#pdf-studio' || window.location.hash === '#studio') {
    current = 'pdf-studio';
    if (typeof dismissStartupAnimationImmediately === 'function') {
      dismissStartupAnimationImmediately();
    }
  }
})();

load().then(async () => {
  if (window.location.hash) {
    applyHashRoute();
  }

  // Windows Default PDF Viewer Startup Check
  try {
    let launchPdf = null;
    if (window.TauriBridge && typeof window.TauriBridge.getLaunchPdfPath === 'function') {
      launchPdf = await window.TauriBridge.getLaunchPdfPath();
    } else if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.get_launch_pdf_path === 'function') {
      launchPdf = await window.pywebview.api.get_launch_pdf_path();
    } else if (typeof window !== 'undefined' && window.__VS_LAUNCH_PDF__) {
      launchPdf = window.__VS_LAUNCH_PDF__;
    }

    if (launchPdf) {
      console.log('[Startup] Native PDF association launched with file:', launchPdf);
      current = 'pdf-studio';
      window.location.hash = 'pdf-studio';
      if (typeof safeNavigate === 'function') {
        safeNavigate('pdf-studio');
      } else if (typeof nav === 'function') {
        nav();
      }
      if (typeof window.openInVsPdf === 'function') {
        await window.openInVsPdf(launchPdf);
      } else if (typeof window.openPdfFilePathInStudio === 'function') {
        await window.openPdfFilePathInStudio(launchPdf);
      }
    }
  } catch (err) {
    console.warn('[Startup] Launch PDF check notice:', err);
  }
});

// Listener for pywebviewready event in legacy desktop container
window.addEventListener('pywebviewready', async () => {
  try {
    if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.get_launch_pdf_path === 'function') {
      const launchPdf = await window.pywebview.api.get_launch_pdf_path();
      if (launchPdf) {
        console.log('[pywebviewready] Launch PDF found:', launchPdf);
        current = 'pdf-studio';
        window.location.hash = 'pdf-studio';
        if (typeof safeNavigate === 'function') {
          safeNavigate('pdf-studio');
        } else if (typeof nav === 'function') {
          nav();
        }
        if (typeof window.openInVsPdf === 'function') {
          await window.openInVsPdf(launchPdf);
        } else if (typeof window.openPdfFilePathInStudio === 'function') {
          await window.openPdfFilePathInStudio(launchPdf);
        }
      }
    }
  } catch (_) {}
});

// Periodic staging poller: detects incoming files from Chrome Extension on Host PC
let isPollingStaging = false;
async function pollIncomingStaging() {
  if (window.__isSavingDocument || isPollingStaging || incomingDrainInProgress) return;
  let isClient = false;
  try {
    if (window.TauriBridge && typeof window.TauriBridge.isClientMode === 'function') {
      isClient = await window.TauriBridge.isClientMode();
    }
  } catch (_) {}
  if (isClient) return; // Client workstations do not drain host extension staging
  try {
    isPollingStaging = true;
    // 1. Check for remote navigation requests (e.g. from extension or secondary launcher)
    try {
      const navRes = await api('/api/desktop/navigate', { timeout: 1000 });
      if (navRes && navRes.ok && navRes.has_route && navRes.route) {
        const targetRoute = navRes.route.replace(/^#/, '').trim();
        if (targetRoute && targetRoute !== current) {
          window.location.hash = targetRoute;
          current = targetRoute;
          if (typeof nav === 'function') nav();
        }
      }
    } catch (_) {}

    // 1b. Check for save popup trigger requests (external app or API trigger)
    try {
      const popupRes = await api('/api/save-popup/pending', { timeout: 1000 });
      if (popupRes && popupRes.ok && popupRes.has_popup && popupRes.popup) {
        const p = popupRes.popup;
        if (typeof window.openSavePopup === 'function') {
          window.openSavePopup({
            filePath: p.file_path,
            fileName: p.file_name,
            clientFileNo: p.client_file_no,
            stagedFile: p.staged_file
          });
        }
      }
    } catch (_) {}

    // 2. Poll incoming staging files
    const stageRes = await api('/api/staging/incoming?drain=1', { timeout: 1500 });
    const hasFiles = stageRes && stageRes.ok && (
      (stageRes.count && stageRes.count > 0) ||
      (stageRes.staging && (
        (stageRes.staging.files && stageRes.staging.files.length > 0) ||
        (stageRes.staging.bulk && stageRes.staging.bulk.length > 0) ||
        (stageRes.staging.single && (stageRes.staging.single.filename || stageRes.staging.single.name)) ||
        stageRes.staging.is_redirected
      ))
    );
    if (hasFiles) {
      if (typeof window.processIncomingStaging === 'function') {
        await window.processIncomingStaging(stageRes.staging || stageRes);
      }
    }
  } catch (_) {
  } finally {
    isPollingStaging = false;
  }
}
setInterval(pollIncomingStaging, 5000);
window.addEventListener('focus', pollIncomingStaging);

// Dedicated fast poller for save-popup triggers from external processes
setInterval(async () => {
  if (document.getElementById('vs-save-modal-overlay')) return;
  try {
    const res = await api('/api/save-popup/pending', { timeout: 800 });
    if (res && res.ok && res.has_popup && res.popup) {
      if (typeof window.openSavePopup === 'function') {
        window.openSavePopup({
          filePath: res.popup.file_path,
          fileName: res.popup.file_name,
          clientFileNo: res.popup.client_file_no,
          stagedFile: res.popup.staged_file
        });
      }
    }
  } catch (_) {}
}, 1200);

// Drain any queued save popup requests from tauri-bridge
if (window._pendingSavePopupRequest) {
  const req = window._pendingSavePopupRequest;
  window._pendingSavePopupRequest = null;
  setTimeout(() => {
    if (typeof window.openSavePopup === 'function') {
      window.openSavePopup(req);
    }
  }, 150);
}


