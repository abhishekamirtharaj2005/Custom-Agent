/**
 * SENTINEL Security & Defense Control Plane — Dashboard Controller
 * Manages operator cookie authentication, live WebSocket telemetry (/ws/sentinel),
 * interactive human-in-the-loop approval modals, Intent Locks, Permission Rules,
 * Memory provenance & rollback, Agent isolation, Recovery checkpoints, and Kill Switch.
 */

(() => {
  const sentinelState = {
    authenticated: false,
    status: null,
    approvalMode: 'smart',
    activeSubPane: 'approvals',
    ws: null,
    wsReconnectDelayMs: 1500,
    activeModalApprovalId: null,
    activeModalApproval: null,
    pinConfigured: false,
    requirePinForCritical: true,
    requirePinForOwner: false,
    authModalOpen: false,
    auditEvents: [],
    pendingDiffRestore: null,
  };

  function esc(val) {
    if (typeof window.escapeHtml === 'function') return window.escapeHtml(val);
    return String(val ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }

  function toast(msg, type = 'info') {
    if (typeof window.showToast === 'function') {
      window.showToast(msg, type);
    }
  }

  function formatTs(ts) {
    if (!ts) return '—';
    try {
      const d = new Date(Number(ts) * 1000);
      return d.toLocaleTimeString([], { hour12: false });
    } catch (_) {
      return String(ts);
    }
  }

  function riskBadge(score, level) {
    const lvl = String(level || 'normal').toLowerCase();
    return `<span class="sentinel-risk-pill risk-${esc(lvl)}">${Number(score || 0)} (${esc(lvl.toUpperCase())})</span>`;
  }

  function trustBadge(cls) {
    const val = String(cls || 'UNKNOWN').toUpperCase();
    const untrusted = val.includes('UNTRUSTED') || val.includes('SUSPICIOUS') || val.includes('UNKNOWN');
    return `<span class="sentinel-trust-chip ${untrusted ? 'untrusted' : ''}">${esc(val)}</span>`;
  }

  // ========================================================================
  // Operator Authentication Bootstrap & 401 Interception
  // ========================================================================
  const nativeFetch = window.fetch.bind(window);
  window.fetch = async function sentinelFetchWrapper(input, init) {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    const res = await nativeFetch(input, { credentials: 'same-origin', ...(init || {}) });
    if (res.status === 401 && url.includes('/api/') && !url.includes('/api/auth/')) {
      sentinelState.authenticated = false;
      openAuthModal();
    }
    return res;
  };

  function openAuthModal(errText = '') {
    const overlay = document.getElementById('modal-sentinel-auth');
    const errEl = document.getElementById('sentinel-auth-error');
    if (!overlay) return;
    if (errEl) {
      if (errText) {
        errEl.textContent = errText;
        errEl.classList.remove('hidden');
      } else {
        errEl.classList.add('hidden');
      }
    }
    if (!sentinelState.authModalOpen) {
      sentinelState.authModalOpen = true;
      overlay.classList.remove('hidden');
      setTimeout(() => document.getElementById('sentinel-auth-token-input')?.focus(), 40);
    }
  }

  function closeAuthModal() {
    sentinelState.authModalOpen = false;
    document.getElementById('modal-sentinel-auth')?.classList.add('hidden');
  }

  async function exchangeToken(rawToken) {
    const tok = String(rawToken || '').trim();
    if (!tok) return false;
    try {
      const res = await nativeFetch('/api/auth/session', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: tok }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        openAuthModal(err.detail || 'Authentication rejected.');
        return false;
      }
      sentinelState.authenticated = true;
      closeAuthModal();
      connectSentinelSocket();
      refreshSentinelStatus();
      if (typeof window.loadOverview === 'function') window.loadOverview();
      if (typeof window.loadArtifactsList === 'function') window.loadArtifactsList();
      if (typeof window.loadWebsearchSettings === 'function') window.loadWebsearchSettings();
      if (typeof window.loadFileAccessSettings === 'function') window.loadFileAccessSettings();
      return true;
    } catch (_) {
      return false;
    }
  }

  async function bootstrapAuth() {
    const hash = window.location.hash || '';
    const match = hash.match(/token=([^&]+)/);
    if (match && match[1]) {
      const tokenFromHash = decodeURIComponent(match[1]);
      if (window.history && window.history.replaceState) {
        window.history.replaceState(null, '', window.location.pathname + window.location.search);
      }
      await exchangeToken(tokenFromHash);
      return;
    }

    try {
      const st = await nativeFetch('/api/auth/status', { credentials: 'same-origin' });
      const data = await st.json();
      sentinelState.authenticated = Boolean(data.authenticated);
      if (sentinelState.authenticated) {
        connectSentinelSocket();
        refreshSentinelStatus();
      } else {
        openAuthModal();
      }
    } catch (_) {}
  }

  // ========================================================================
  // Live WebSocket Telemetry Stream
  // ========================================================================
  function connectSentinelSocket() {
    ensureApprovalFallbackPoller();
    if (sentinelState.ws && (sentinelState.ws.readyState === WebSocket.OPEN || sentinelState.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${proto}//${window.location.host}/ws/sentinel`;
    try {
      const ws = new WebSocket(wsUrl);
      sentinelState.ws = ws;

      ws.onopen = () => {
        sentinelState.wsReconnectDelayMs = 1500;
      };

      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          handleSentinelEvent(msg);
        } catch (_) {}
      };

      ws.onclose = (ev) => {
        sentinelState.ws = null;
        if (ev.code === 4401) {
          openAuthModal();
          return;
        }
        if (sentinelState.authenticated) {
          setTimeout(connectSentinelSocket, sentinelState.wsReconnectDelayMs);
          sentinelState.wsReconnectDelayMs = Math.min(15000, sentinelState.wsReconnectDelayMs * 1.5);
        }
      };
    } catch (_) {}
  }

  let approvalFallbackTimer = null;
  function ensureApprovalFallbackPoller() {
    if (approvalFallbackTimer) return;
    approvalFallbackTimer = setInterval(async () => {
      if (!sentinelState.authenticated) return;
      if (sentinelState.ws && sentinelState.ws.readyState === WebSocket.OPEN) return;
      if (sentinelState.activeModalApprovalId) return;
      try {
        const res = await fetch('/api/sentinel/approvals?status=pending&limit=3');
        if (!res.ok) return;
        const rows = await res.json();
        if (Array.isArray(rows) && rows.length > 0 && !sentinelState.activeModalApprovalId) {
          showApprovalModal(rows[0]);
          refreshSentinelStatus();
        }
      } catch (_) {}
    }, 3000);
  }

  function handleSentinelEvent(msg) {
    if (!msg || typeof msg !== 'object') return;
    if (msg.type === 'sentinel_snapshot' && msg.status) {
      renderStatusSummary(msg.status);
      return;
    }
    if (msg.type === 'chat_session_updated' && msg.session_id) {
      if (typeof window.onExternalChatSessionUpdated === 'function') {
        window.onExternalChatSessionUpdated(msg.session_id, msg.channel);
      }
      return;
    }
    if (msg.type === 'approval_required' && msg.approval) {
      showApprovalModal(msg.approval);
      refreshSentinelStatus();
      if (window.state?.currentTab === 'sentinel') loadApprovalsPane();
      return;
    }
    if (msg.type === 'tool_blocked') {
      toast(`SENTINEL blocked ${msg.tool_name || 'tool'}: ${msg.reason || 'Policy violation'}`, 'error');
    } else if (msg.type === 'emergency_state') {
      const m = String(msg.emergency?.mode || msg.mode || '').toLowerCase();
      toast(
        m === 'normal' ? '✓ SENTINEL returned to NORMAL operations.' : 'SENTINEL Emergency State updated!',
        m === 'normal' ? 'success' : 'error',
      );
    } else if (msg.type === 'approval_mode_changed') {
      renderApprovalModeUI(msg.mode);
      toast(`Approval mode set to ${String(msg.mode || '').toUpperCase()}.`, msg.enabled ? 'success' : 'info');
    } else if (msg.type === 'preset_applied' || msg.type === 'protected_paths_updated') {
      if (window.state?.currentTab === 'sentinel') loadApprovalsPane();
    } else if (msg.type === 'security_pin_updated') {
      sentinelState.pinConfigured = Boolean(msg.configured);
      sentinelState.requirePinForCritical = msg.require_pin_for_critical !== false;
      renderSecurityPinState();
      return;
    } else if (msg.type === 'process_stopped' || msg.type === 'sandbox_network_updated') {
      if (window.state?.currentTab === 'sentinel') loadAgentsAndRecoveryPane();
    } else if (msg.type === 'budget_alert') {
      const isCrit = msg.level === 'critical';
      toast(`💰 ${msg.title || 'Spending Alert'}: ${msg.message || ''}`, isCrit ? 'error' : 'info');
      if (window.state?.currentTab === 'sentinel' && sentinelState.activeSubPane === 'budget') loadBudgetPane();
    } else if (msg.type === 'budget_updated') {
      if (window.state?.currentTab === 'sentinel' && sentinelState.activeSubPane === 'budget') loadBudgetPane();
    } else if (msg.type === 'thresholds_updated') {
      if (window.state?.currentTab === 'sentinel' && sentinelState.activeSubPane === 'approvals') loadThresholdsUI();
    } else if (msg.type === 'alerts_updated') {
      if (window.state?.currentTab === 'sentinel' && sentinelState.activeSubPane === 'budget') loadAlertsUI();
    }

    refreshSentinelStatus();
    if (window.state?.currentTab === 'sentinel') {
      loadActiveSubPane();
    }
  }

  // ========================================================================
  // Status & Emergency Controls Rendering
  // ========================================================================
  async function refreshSentinelStatus() {
    try {
      const res = await fetch('/api/sentinel/status');
      if (!res.ok) return;
      const data = await res.json();
      sentinelState.status = data;
      renderStatusSummary(data);
    } catch (_) {}
  }

  function renderApprovalModeUI(rawMode) {
    const mode = String(rawMode || sentinelState.approvalMode || 'smart').toLowerCase();
    sentinelState.approvalMode = mode;
    const isOff = mode === 'off';

    const topText = document.getElementById('topbar-approval-text');
    const topDot = document.getElementById('topbar-approval-dot');
    if (topText && topDot) {
      topText.textContent = `APPROVAL: ${mode.toUpperCase()}`;
      if (isOff) {
        topDot.className = 'pulse-indicator';
        topDot.style.background = '#94a3b8';
      } else if (mode === 'manual') {
        topDot.className = 'pulse-indicator';
        topDot.style.background = '#fcee0a';
      } else {
        topDot.className = 'pulse-indicator online';
        topDot.style.background = '';
      }
    }

    const toggleBtn = document.getElementById('btn-approval-quick-toggle');
    if (toggleBtn) {
      toggleBtn.classList.toggle('mode-off', isOff);
      toggleBtn.textContent = isOff ? '○ Approval: OFF' : `✓ Approval: ON (${mode.toUpperCase()})`;
    }

    document.querySelectorAll('#sentinel-approval-mode-controls .segment-btn').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.approvalMode === mode);
    });
  }

  function renderStatusSummary(data) {
    const emg = data.emergency || {};
    const counts = data.counts || {};
    const mode = String(emg.mode || 'normal').toLowerCase();
    if (data.approval_mode) {
      renderApprovalModeUI(data.approval_mode);
    }

    // Topbar pill & nav counter
    const pillText = document.getElementById('topbar-sentinel-text');
    const pillDot = document.getElementById('topbar-sentinel-dot');
    const navBadge = document.getElementById('badge-sentinel-alerts');
    const topKill = document.getElementById('btn-topbar-kill-switch');
    const topResume = document.getElementById('btn-topbar-resume');
    const paneKill = document.getElementById('btn-sentinel-kill-toggle');
    const paneContain = document.getElementById('btn-sentinel-contain');

    const alertCount = Number(counts.pending_approvals || 0) + Number(counts.open_incidents || 0);
    if (navBadge) navBadge.textContent = String(alertCount);

    const isKill = mode === 'kill_switch';
    const isContain = mode === 'contained' || mode === 'containment';

    if (pillText && pillDot) {
      if (isKill) {
        pillText.textContent = 'SHIELD: KILL SWITCH';
        pillDot.className = 'pulse-indicator offline';
      } else if (isContain) {
        pillText.textContent = 'SHIELD: CONTAINED';
        pillDot.className = 'pulse-indicator';
        pillDot.style.background = '#fcee0a';
      } else if (Number(counts.pending_approvals || 0) > 0) {
        pillText.textContent = `SHIELD: ${counts.pending_approvals} PENDING`;
        pillDot.className = 'pulse-indicator';
        pillDot.style.background = '#fcee0a';
      } else {
        pillText.textContent = 'SHIELD: ACTIVE';
        pillDot.className = 'pulse-indicator online';
        pillDot.style.background = '';
      }
    }

    if (topResume) {
      topResume.classList.toggle('hidden', !isContain);
    }
    if (topKill) {
      topKill.classList.toggle('active', isKill);
      topKill.textContent = isKill ? '🔓 RESUME AGENT' : '⛔ KILL SWITCH';
    }
    if (paneKill) {
      paneKill.classList.toggle('active', isKill);
      paneKill.textContent = isKill ? '🔓 Resume Operations' : '⛔ Activate Kill Switch';
    }
    if (paneContain) {
      paneContain.classList.toggle('hidden', isKill);
      paneContain.classList.toggle('active', isContain);
      paneContain.textContent = isContain ? '🔓 Exit Containment Mode' : '🛡️ Contain';
    }

    const bar = document.getElementById('sentinel-emergency-bar');
    const badge = document.getElementById('sentinel-mode-badge');
    const titleEl = document.getElementById('sentinel-emg-title');
    const subEl = document.getElementById('sentinel-emg-subtitle');
    if (bar) {
      bar.classList.remove('mode-normal', 'mode-contained', 'mode-containment', 'mode-kill_switch');
      bar.classList.add(`mode-${mode}`);
    }
    if (badge) badge.textContent = mode.toUpperCase();
    if (titleEl && subEl) {
      if (isKill) {
        titleEl.textContent = 'EMERGENCY KILL SWITCH ACTIVE — Tools Suspended';
        subEl.textContent = `Reason: ${emg.reason || 'Operator kill switch'} (Triggered by: ${emg.triggered_by || 'operator'})`;
      } else if (isContain) {
        titleEl.textContent = 'CONTAINMENT ACTIVE — High-Risk Execution & Memory Frozen';
        subEl.textContent = `Reason: ${emg.reason || 'Anomaly containment'} • Memory Frozen: ${emg.memory_frozen ? 'YES' : 'NO'}`;
      } else {
        titleEl.textContent = 'SENTINEL Gateway Operational';
        subEl.textContent = `Policy Epoch #${data.policy_epoch || 1} • OPA External Adapter: ${data.opa_enabled ? 'ENABLED' : 'LOCAL RULES'}`;
      }
    }

    const riskEl = document.getElementById('sentinel-stat-risk');
    const apEl = document.getElementById('sentinel-stat-approvals');
    const lockEl = document.getElementById('sentinel-stat-locks');
    const rulesSubEl = document.getElementById('sentinel-stat-rules-sub');
    const chainEl = document.getElementById('sentinel-stat-chain');
    const chainSubEl = document.getElementById('sentinel-stat-chain-sub');
    if (riskEl) riskEl.textContent = String(data.max_recent_risk ?? 0);
    if (apEl) apEl.textContent = String(counts.pending_approvals ?? 0);
    if (lockEl) lockEl.textContent = String(counts.active_locks ?? 0);
    if (rulesSubEl) rulesSubEl.textContent = `${counts.permission_rules ?? 0} ACL rules • ${counts.agents ?? 0} agents`;
    const chainOk = data.audit_chain?.valid !== false;
    if (chainEl) chainEl.textContent = chainOk ? 'VERIFIED' : 'TAMPERED';
    if (chainSubEl) {
      chainSubEl.textContent = chainOk
        ? `${data.audit_chain?.count ?? 0} hash-chained records`
        : `Broken IDs: ${(data.audit_chain?.broken_ids || []).join(', ')}`;
    }
    if (data.security_pin && typeof data.security_pin === 'object') {
      sentinelState.pinConfigured = Boolean(data.security_pin.configured);
      sentinelState.requirePinForCritical = data.security_pin.require_pin_for_critical !== false;
      sentinelState.requirePinForOwner = Boolean(data.security_pin.require_pin_for_owner);
      renderSecurityPinState();
    }
  }

  function renderSecurityPinState() {
    const badge = document.getElementById('sentinel-pin-status-badge');
    const curWrap = document.getElementById('sentinel-pin-current-wrap');
    const clearBtn = document.getElementById('btn-sentinel-pin-clear');
    const critBox = document.getElementById('sentinel-pin-critical-checkbox');
    const ownerBox = document.getElementById('sentinel-pin-owner-checkbox');
    const saveBtn = document.getElementById('btn-sentinel-pin-save');
    if (badge) {
      badge.textContent = sentinelState.pinConfigured ? 'PIN: SET ✓' : 'PIN: NOT SET';
      badge.classList.toggle('ready', sentinelState.pinConfigured);
    }
    if (curWrap) curWrap.classList.toggle('hidden', !sentinelState.pinConfigured);
    if (clearBtn) clearBtn.classList.toggle('hidden', !sentinelState.pinConfigured);
    if (critBox) critBox.checked = sentinelState.requirePinForCritical;
    if (ownerBox) ownerBox.checked = sentinelState.requirePinForOwner;
    if (saveBtn) saveBtn.textContent = sentinelState.pinConfigured ? '🔐 Change PIN' : '🔐 Save Security PIN';
  }

  async function loadSecurityPinUI() {
    try {
      const res = await fetch('/api/sentinel/pin');
      if (!res.ok) return;
      const data = await res.json();
      sentinelState.pinConfigured = Boolean(data.configured);
      sentinelState.requirePinForCritical = data.require_pin_for_critical !== false;
      sentinelState.requirePinForOwner = Boolean(data.require_pin_for_owner);
      renderSecurityPinState();
    } catch (_) {}
  }

  // ========================================================================
  // Human-in-the-Loop Approval Modal
  // ========================================================================
  function showApprovalModal(ap) {
    if (!ap || !ap.approval_id) return;
    sentinelState.activeModalApprovalId = ap.approval_id;
    sentinelState.activeModalApproval = ap;
    const toolEl = document.getElementById('modal-ap-tool');
    const riskEl = document.getElementById('modal-ap-risk');
    const revEl = document.getElementById('modal-ap-rev');
    const reasonEl = document.getElementById('modal-ap-reason');
    const targetEl = document.getElementById('modal-ap-target');
    const diffEl = document.getElementById('modal-ap-diff');
    const pinSec = document.getElementById('modal-ap-pin-section');
    const pinInput = document.getElementById('modal-ap-pin-input');
    const pinHint = document.getElementById('modal-ap-pin-hint');
    const pinErr = document.getElementById('modal-ap-pin-error');
    const savePinBtn = document.getElementById('btn-modal-ap-save-pin');
    const alwaysBtn = document.getElementById('btn-modal-ap-always');

    if (toolEl) toolEl.textContent = `${ap.tool_name} (${ap.action || 'exec'})`;
    if (riskEl) riskEl.textContent = `Risk: ${ap.risk_score ?? 0}`;
    if (revEl) revEl.textContent = `Reversible: ${ap.reversible ? 'YES (Snapshot Ready)' : 'NO'}`;
    if (reasonEl) reasonEl.textContent = ap.reason || 'Explicit human confirmation required.';
    if (targetEl) targetEl.textContent = ap.target_resource ? `Target: ${ap.target_resource}` : '';
    if (diffEl) {
      if (ap.diff_preview) {
        diffEl.textContent = ap.diff_preview;
        diffEl.classList.remove('hidden');
      } else {
        diffEl.classList.add('hidden');
      }
    }
    const needsPin = Boolean(ap.requires_pin);
    if (pinInput) pinInput.value = '';
    if (pinErr) {
      pinErr.textContent = '';
      pinErr.classList.add('hidden');
    }
    if (pinSec) pinSec.classList.toggle('hidden', !needsPin);
    if (alwaysBtn) {
      const hideAlways = needsPin && ['system_power', 'process_kill', 'system_control', 'destructive_action'].includes(String(ap.pin_category || ''));
      alwaysBtn.classList.toggle('hidden', hideAlways);
    }
    if (needsPin && pinHint) {
      if (!sentinelState.pinConfigured && ap.pin_hint) {
        pinHint.innerHTML = `No personal Security PIN set yet. Enter one-time confirmation code <strong class="font-mono">${esc(ap.pin_hint)}</strong>, or enter your own 4–8 digit PIN and click <strong>Save New PIN &amp; Allow</strong>.`;
        pinHint.classList.remove('hidden');
        if (savePinBtn) savePinBtn.classList.remove('hidden');
      } else if (!sentinelState.pinConfigured) {
        pinHint.textContent = 'Set a 4–8 digit Security PIN below and click "Save New PIN & Allow", or configure it in SENTINEL Security PIN Lock.';
        pinHint.classList.remove('hidden');
        if (savePinBtn) savePinBtn.classList.remove('hidden');
      } else {
        pinHint.classList.add('hidden');
        if (savePinBtn) savePinBtn.classList.add('hidden');
      }
    }
    document.getElementById('modal-sentinel-approval')?.classList.remove('hidden');
    if (needsPin && pinInput) setTimeout(() => pinInput.focus(), 40);
  }

  async function submitApprovalDecision(approvalId, approved, scope = 'once', opts = {}) {
    if (!approvalId) return;
    const isModalTarget = sentinelState.activeModalApprovalId === approvalId;
    const modalPin = isModalTarget ? (document.getElementById('modal-ap-pin-input')?.value?.trim() || '') : '';
    const cardPin = document.getElementById(`ap-pin-${approvalId}`)?.value?.trim() || '';
    const suppliedPin = opts.pin !== undefined ? opts.pin : (modalPin || cardPin || undefined);
    const bodyPayload = { approved, scope, decided_by: 'dashboard-operator' };
    if (suppliedPin) bodyPayload.pin = suppliedPin;
    if (opts.newPin) bodyPayload.new_pin = opts.newPin;

    const pinErrEl = isModalTarget ? document.getElementById('modal-ap-pin-error') : null;
    if (pinErrEl) pinErrEl.classList.add('hidden');

    try {
      const res = await fetch(`/api/sentinel/approvals/${encodeURIComponent(approvalId)}/decide`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(bodyPayload),
      });
      if (res.ok) {
        let msgText = 'Operation denied.';
        if (approved) {
          if (opts.newPin) msgText = '🔐 Security PIN saved & operation authorized!';
          else if (scope === 'task') msgText = '✓ Authorized for this entire task.';
          else if (scope === 'always') msgText = '⭐ Rule saved — always allowed for matching target.';
          else msgText = '✓ Operation authorized once.';
        }
        toast(msgText, approved ? 'success' : 'error');
        if (isModalTarget) {
          document.getElementById('modal-sentinel-approval')?.classList.add('hidden');
          sentinelState.activeModalApprovalId = null;
          sentinelState.activeModalApproval = null;
        }
        await loadApprovalsPane();
        await refreshSentinelStatus();
      } else {
        const err = await res.json().catch(() => ({}));
        const errMsg = err.detail || `Failed (${res.status})`;
        if (pinErrEl) {
          pinErrEl.textContent = errMsg;
          pinErrEl.classList.remove('hidden');
        }
        toast(errMsg, 'error');
      }
    } catch (err) {
      toast(`Failed to decide approval: ${err.message}`, 'error');
    }
  }

  async function loadSafetyPresets() {
    const grid = document.getElementById('sentinel-presets-grid');
    const badge = document.getElementById('sentinel-active-preset-badge');
    if (!grid) return;
    try {
      const res = await fetch('/api/sentinel/presets');
      const data = await res.json();
      const activeId = data.active_preset || 'custom';
      if (badge) badge.textContent = String(activeId).toUpperCase();
      grid.innerHTML = (data.presets || []).map(p => `
        <button type="button" class="sentinel-preset-card ${p.id === activeId ? 'active' : ''}" data-preset-id="${esc(p.id)}">
          <div class="sentinel-preset-top">
            <span class="sentinel-preset-title">${esc(p.name)}</span>
            <span class="badge">${esc(p.badge)}</span>
          </div>
          <p class="text-muted text-sm" style="margin:0;">${esc(p.summary)}</p>
        </button>
      `).join('');
    } catch (_) {
      grid.innerHTML = '<div class="text-dim text-sm">Unable to load safety profiles.</div>';
    }
  }

  async function applySafetyPreset(presetId) {
    const res = await fetch(`/api/sentinel/presets/${encodeURIComponent(presetId)}`, { method: 'POST' });
    if (res.ok) {
      const data = await res.json();
      toast(`🛡️ Safety profile applied: ${data.preset?.name || presetId}`, 'success');
      if (typeof window.loadWebsearchSettings === 'function') window.loadWebsearchSettings();
      if (typeof window.loadFileAccessSettings === 'function') window.loadFileAccessSettings();
      await loadApprovalsPane();
      await refreshSentinelStatus();
    } else {
      const err = await res.json().catch(() => ({}));
      toast(`Failed to apply safety profile: ${err.detail || res.status}`, 'error');
    }
  }

  async function loadProtectedPaths() {
    const listEl = document.getElementById('sentinel-protected-paths-list');
    if (!listEl) return;
    try {
      const res = await fetch('/api/sentinel/protected-paths');
      const data = await res.json();
      const paths = data.paths || [];
      if (paths.length === 0) {
        listEl.innerHTML = '<div class="empty-state-card">No personal locked folders added yet.</div>';
        return;
      }
      listEl.innerHTML = paths.map(p => `
        <div class="workflow-item-card">
          <div class="font-mono text-sm">🔐 ${esc(p)}</div>
          <button type="button" class="btn btn-xs btn-danger-ghost" data-sec-action="unlock-folder" data-path="${esc(p)}">Unlock</button>
        </div>
      `).join('');
    } catch (_) {
      listEl.innerHTML = '<div class="empty-state-card">Failed to load locked folders.</div>';
    }
  }

  async function addProtectedPath(folderPath) {
    const clean = String(folderPath || '').trim();
    if (!clean) return;
    const res = await fetch('/api/sentinel/protected-paths', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ add: clean }),
    });
    if (res.ok) {
      toast(`🔐 Folder locked: ${clean}`, 'success');
      const inp = document.getElementById('sentinel-protected-path-input');
      if (inp) inp.value = '';
      await loadProtectedPaths();
      await refreshSentinelStatus();
    }
  }

  async function removeProtectedPath(folderPath) {
    const res = await fetch('/api/sentinel/protected-paths', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ remove: folderPath }),
    });
    if (res.ok) {
      toast(`Removed lock on: ${folderPath}`, 'info');
      await loadProtectedPaths();
      await refreshSentinelStatus();
    }
  }

  // ========================================================================
  // Sub-Pane Loaders (Real Data Only)
  // ========================================================================
  function renderThresholdsSliders(th) {
    if (!th) return;
    const pairs = [
      ['th-slider-low', 'th-val-low', th.low_risk ?? 20],
      ['th-slider-susp', 'th-val-susp', th.suspicious ?? 40],
      ['th-slider-high', 'th-val-high', th.high_risk ?? 60],
      ['th-slider-crit', 'th-val-crit', th.critical ?? 80],
    ];
    pairs.forEach(([sId, vId, num]) => {
      const s = document.getElementById(sId);
      const v = document.getElementById(vId);
      if (s) s.value = String(num);
      if (v) v.textContent = String(num);
    });
  }

  async function loadThresholdsUI() {
    try {
      const res = await fetch('/api/sentinel/thresholds');
      if (!res.ok) return;
      renderThresholdsSliders(await res.json());
    } catch (_) {}
  }

  async function saveThresholdsValues(vals) {
    const res = await fetch('/api/sentinel/thresholds', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(vals),
    });
    if (res.ok) {
      const data = await res.json();
      renderThresholdsSliders(data.thresholds);
      toast('🎚️ Strictness sliders saved!', 'success');
      refreshSentinelStatus();
    } else {
      const err = await res.json().catch(() => ({}));
      toast(`Invalid thresholds: ${err.detail || res.status}`, 'error');
    }
  }

  async function loadApprovalsPane() {
    loadSafetyPresets();
    loadProtectedPaths();
    loadSecurityPinUI();
    loadThresholdsUI();
    const el = document.getElementById('sentinel-approvals-list');
    if (!el) return;
    try {
      const res = await fetch('/api/sentinel/approvals?limit=40');
      const rows = await res.json();
      if (!Array.isArray(rows) || rows.length === 0) {
        el.innerHTML = '<div class="empty-state-card">No approval requests recorded yet.</div>';
        return;
      }
      el.innerHTML = rows.map(r => {
        const isPending = r.status === 'pending';
        const needsPin = Boolean(r.requires_pin);
        const pinInput = (isPending && needsPin)
          ? `<input type="password" id="ap-pin-${esc(r.approval_id)}" class="engine-input font-mono" inputmode="numeric" placeholder="PIN" style="width:110px;padding:0.25rem 0.45rem;font-size:0.8rem;">`
          : '';
        const hintHtml = (isPending && needsPin && r.pin_hint)
          ? `<div class="text-xs" style="color:#fbbf24;margin-top:0.25rem;">🔐 One-time code: <strong class="font-mono">${esc(r.pin_hint)}</strong></div>`
          : '';
        const alwaysBtn = needsPin ? '' : `<button type="button" class="btn btn-xs btn-primary" data-sec-action="approve" data-scope="always" data-id="${esc(r.approval_id)}">⭐ Always</button>`;
        const actions = isPending
          ? `${pinInput}
             <button type="button" class="btn btn-xs btn-outline" data-sec-action="approve" data-scope="once" data-id="${esc(r.approval_id)}">${needsPin ? '🔓 Verify & Allow' : '✓ Once'}</button>
             <button type="button" class="btn btn-xs btn-outline" data-sec-action="approve" data-scope="task" data-id="${esc(r.approval_id)}">🔁 Task</button>
             ${alwaysBtn}
             <button type="button" class="btn btn-xs sentinel-kill-btn" data-sec-action="deny" data-id="${esc(r.approval_id)}">✕ Deny</button>`
          : `<span class="badge">${esc(String(r.status || '').toUpperCase())} (${esc(r.decided_by || 'policy')})</span>`;
        const pinBadge = needsPin ? '<span class="badge" style="border-color:#f59e0b;color:#fbbf24;">🔐 PIN</span>' : '';
        const diffBlock = r.diff_preview
          ? `<pre class="code-shell-pre" style="margin-top:0.45rem;max-height:130px;">${esc(r.diff_preview)}</pre>`
          : '';
        return `
          <div class="workflow-item-card" style="flex-direction:column;align-items:stretch;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:0.75rem;flex-wrap:wrap;">
              <div>
                <strong>${esc(r.tool_name)}</strong>
                <span class="text-dim text-sm">(${esc(r.action)})</span>
                ${pinBadge}
                ${riskBadge(r.risk_score, r.risk_score >= 60 ? 'high' : 'suspicious')}
                <span class="text-dim text-sm font-mono">${esc(r.agent_id)} • ${formatTs(r.created_at)}</span>
              </div>
              <div class="workflow-item-actions">${actions}</div>
            </div>
            <div class="text-sm" style="margin-top:0.35rem;">${esc(r.reason)}</div>
            ${hintHtml}
            ${r.target_resource ? `<div class="text-dim text-sm font-mono">Resource: ${esc(r.target_resource)}</div>` : ''}
            ${diffBlock}
          </div>
        `;
      }).join('');
    } catch (_) {
      el.innerHTML = '<div class="empty-state-card">Unable to load approvals queue.</div>';
    }
  }

  async function loadAuditPane() {
    const tbody = document.getElementById('sentinel-audit-tbody');
    if (!tbody) return;
    const dec = document.getElementById('sentinel-audit-decision-filter')?.value || '';
    const rsk = document.getElementById('sentinel-audit-risk-filter')?.value || '';
    const qs = new URLSearchParams({ limit: '80' });
    if (dec) qs.set('decision', dec);
    if (rsk) qs.set('risk_level', rsk);

    try {
      const res = await fetch(`/api/sentinel/audit?${qs.toString()}`);
      const data = await res.json();
      const events = data.events || [];
      sentinelState.auditEvents = events;
      if (events.length === 0) {
        tbody.innerHTML = '<tr><td colspan="7" class="text-center text-muted">No matching security audit events found.</td></tr>';
        return;
      }
      tbody.innerHTML = events.map((e, idx) => {
        const decClass = e.authorization_result === 'deny' ? 'risk-critical' : (e.authorization_result === 'allow' ? 'risk-normal' : 'risk-suspicious');
        const reasonDetail = e.details?.human_summary || e.details?.reason || e.details?.error || e.policy_applied || '—';
        const hasExcerpts = Array.isArray(e.details?.taint_excerpts) && e.details.taint_excerpts.length > 0;
        const isBlocked = e.authorization_result === 'deny' || e.authorization_result === 'contained' || e.execution_outcome === 'blocked';
        return `
          <tr>
            <td class="font-mono">${formatTs(e.timestamp)}</td>
            <td class="font-mono">${esc(e.agent_id)}<div class="text-dim text-xs">${esc(e.principal_id)}</div></td>
            <td><strong>${esc(e.tool_name)}</strong> <span class="text-dim">(${esc(e.requested_action)})</span><div class="text-dim text-xs font-mono">${esc((e.target_resource || '').slice(0, 48))}</div></td>
            <td><span class="sentinel-risk-pill ${decClass}">${esc(String(e.authorization_result || '').toUpperCase())}</span></td>
            <td>${riskBadge(e.risk_score, e.risk_level)}</td>
            <td>${trustBadge(e.trust_classification)}</td>
            <td>
              <div>${esc(e.policy_applied)}</div>
              <div class="text-dim text-xs">${esc(String(reasonDetail).slice(0, 120))}</div>
              ${(isBlocked || hasExcerpts) ? `<button type="button" class="btn btn-xs btn-outline" style="margin-top:0.25rem;" data-sec-action="inspect-audit" data-idx="${idx}">🔍 Why?</button>` : ''}
            </td>
          </tr>
        `;
      }).join('');
    } catch (_) {
      tbody.innerHTML = '<tr><td colspan="7" class="text-center text-muted">Failed to load audit events.</td></tr>';
    }
  }

  async function loadPoliciesPane() {
    const locksEl = document.getElementById('sentinel-locks-list');
    const rulesEl = document.getElementById('sentinel-rules-list');
    try {
      const [locksRes, rulesRes] = await Promise.all([
        fetch('/api/sentinel/intent-locks?limit=40'),
        fetch('/api/sentinel/permissions/rules'),
      ]);
      const locks = await locksRes.json();
      const rules = await rulesRes.json();

      if (locksEl) {
        if (!Array.isArray(locks) || locks.length === 0) {
          locksEl.innerHTML = '<div class="empty-state-card">No task intent locks issued yet.</div>';
        } else {
          locksEl.innerHTML = locks.map(lk => `
            <div class="workflow-item-card">
              <div>
                <div><strong class="font-mono">${esc(lk.lock_id)}</strong> • <span class="badge">${esc(lk.status)}</span> ${lk.signature_valid ? '<span class="tool-heal-badge">HMAC Valid</span>' : '<span class="risk-critical">Invalid Sig</span>'}</div>
                <div class="text-sm">${esc(lk.objective || '—')}</div>
                <div class="text-dim text-xs font-mono">Tools: ${esc((lk.permitted_tools || []).slice(0, 8).join(', '))}</div>
              </div>
              <div class="workflow-item-actions">
                ${lk.status === 'active' ? `<button type="button" class="btn btn-xs btn-danger-ghost" data-sec-action="revoke-lock" data-id="${esc(lk.lock_id)}">Revoke</button>` : ''}
              </div>
            </div>
          `).join('');
        }
      }

      if (rulesEl) {
        if (!Array.isArray(rules) || rules.length === 0) {
          rulesEl.innerHTML = '<div class="empty-state-card">No custom permission rules added yet (built-in protected paths active).</div>';
        } else {
          rulesEl.innerHTML = rules.map(r => `
            <div class="workflow-item-card">
              <div>
                <div><span class="sentinel-risk-pill ${r.effect === 'deny' ? 'risk-critical' : 'risk-low'}">${esc(r.effect.toUpperCase())}</span> <strong>${esc(r.tool_pattern)}</strong> <span class="font-mono text-dim">${esc(r.resource_pattern)}</span></div>
                <div class="text-dim text-xs font-mono">Priority: ${Number(r.priority)} • Principal: ${esc(r.principal_pattern)} • Action: ${esc(r.action_pattern)}</div>
              </div>
              <div class="workflow-item-actions">
                <button type="button" class="btn btn-xs btn-danger-ghost" data-sec-action="delete-rule" data-id="${esc(r.rule_id)}">Delete</button>
              </div>
            </div>
          `).join('');
        }
      }
    } catch (_) {}
  }

  async function loadMemoryPane() {
    const tbody = document.getElementById('sentinel-memory-tbody');
    if (!tbody) return;
    try {
      const res = await fetch('/api/sentinel/memory/history?limit=60');
      const data = await res.json();
      const revs = data.revisions || [];
      if (revs.length === 0) {
        tbody.innerHTML = '<tr><td colspan="6" class="text-center text-muted">No versioned memory modifications recorded yet.</td></tr>';
        return;
      }
      tbody.innerHTML = revs.map(r => {
        const q = Boolean(r.quarantined);
        return `
          <tr>
            <td class="font-mono">#${Number(r.revision_id)}</td>
            <td><strong>${esc(r.store_name)}</strong><div class="text-dim text-xs font-mono">${esc(r.record_id)}</div></td>
            <td>${trustBadge(r.trust_classification || 'UNKNOWN')}</td>
            <td class="font-mono">${esc(r.changed_by)}</td>
            <td>${q ? '<span class="sentinel-risk-pill risk-critical">QUARANTINED</span>' : '<span class="sentinel-risk-pill risk-normal">TRUSTED</span>'}</td>
            <td>
              <div class="saved-model-actions">
                <button type="button" class="btn btn-xs btn-outline" data-sec-action="preview-mem-diff" data-rev="${Number(r.revision_id)}">🔍 See Change</button>
                <button type="button" class="btn btn-xs btn-outline" data-sec-action="rollback-mem" data-rev="${Number(r.revision_id)}">⏪ Undo</button>
                <button type="button" class="btn btn-xs btn-danger-ghost" data-sec-action="quarantine-mem" data-id="${esc(r.record_id)}" data-q="${q ? 'false' : 'true'}">${q ? 'Release' : 'Quarantine'}</button>
              </div>
            </td>
          </tr>
        `;
      }).join('');
    } catch (_) {
      tbody.innerHTML = '<tr><td colspan="6" class="text-center text-muted">Failed to load memory history.</td></tr>';
    }
  }

  function renderSandboxNetworkUI(netInfo) {
    const badge = document.getElementById('sentinel-sandbox-net-badge');
    const note = document.getElementById('sentinel-sandbox-net-note');
    const offBtn = document.getElementById('btn-sandbox-net-off');
    const onBtn = document.getElementById('btn-sandbox-net-on');
    const isolated = netInfo?.isolated !== false;
    const dockerActive = Boolean(netInfo?.docker_active);
    const netName = String(netInfo?.network || (isolated ? 'none' : 'bridge')).toUpperCase();

    if (badge) badge.textContent = isolated ? `OFF (${netName})` : `ON (${netName})`;
    if (offBtn) offBtn.classList.toggle('active', isolated);
    if (onBtn) onBtn.classList.toggle('active', !isolated);
    if (note) {
      const envNote = dockerActive
        ? 'Docker sandbox is currently active.'
        : `Currently using "${netInfo?.backend || 'local'}" shell backend (this setting saves for Docker mode).`;
      note.textContent = isolated
        ? `Commands inside the Docker box cannot connect to the internet. ${envNote}`
        : `Commands inside the Docker box CAN connect to the internet via bridge networking. ${envNote}`;
    }
  }

  async function loadAgentsAndRecoveryPane() {
    const agentsEl = document.getElementById('sentinel-agents-list');
    const snapsEl = document.getElementById('sentinel-snapshots-list');
    const procsEl = document.getElementById('sentinel-processes-list');
    try {
      const [agRes, snRes, prRes, netRes] = await Promise.all([
        fetch('/api/sentinel/agents'),
        fetch('/api/sentinel/recovery/snapshots?limit=40'),
        fetch('/api/sentinel/processes'),
        fetch('/api/sentinel/sandbox-network'),
      ]);
      const agents = await agRes.json();
      const snaps = await snRes.json();
      const procData = await prRes.json().catch(() => ({ processes: [], active_tasks: [] }));
      const netInfo = await netRes.json().catch(() => ({}));
      renderSandboxNetworkUI(netInfo);

      if (procsEl) {
        const procs = procData.processes || [];
        const tasks = procData.active_tasks || [];
        if (procs.length === 0 && tasks.length === 0) {
          procsEl.innerHTML = '<div class="empty-state-card">No agent programs currently running.</div>';
        } else {
          const procCards = procs.map(p => `
            <div class="workflow-item-card">
              <div>
                <div><strong class="font-mono">PID ${Number(p.pid)}</strong> • <span class="badge">${esc(p.source || 'tool')}</span> <span class="badge">${esc(p.status || 'running')}</span>${p.memory_mb != null ? ` <span class="text-dim text-xs">${p.memory_mb} MB</span>` : ''}</div>
                <div class="text-sm font-mono">${esc(p.label || p.name || 'subprocess')}</div>
              </div>
              <div class="workflow-item-actions">
                <button type="button" class="btn btn-xs sentinel-kill-btn" data-sec-action="stop-process" data-pid="${Number(p.pid)}">⏹ Stop</button>
              </div>
            </div>
          `).join('');
          const taskCards = tasks.map(t => `
            <div class="workflow-item-card">
              <div>
                <div><strong>Active Task</strong> • <span class="badge">${t.cancelling ? 'stopping' : 'running'}</span></div>
                <div class="text-dim text-xs font-mono">${esc(t.name || 'background_task')}</div>
              </div>
            </div>
          `).join('');
          procsEl.innerHTML = procCards + taskCards;
        }
      }

      if (agentsEl) {
        if (!Array.isArray(agents) || agents.length === 0) {
          agentsEl.innerHTML = '<div class="empty-state-card">No subagent identities isolated yet.</div>';
        } else {
          agentsEl.innerHTML = agents.map(a => `
            <div class="workflow-item-card">
              <div>
                <div><strong class="font-mono">${esc(a.agent_id)}</strong> • <span class="badge">${esc(a.role)}</span> <span class="badge">${esc(a.status)}</span></div>
                <div class="text-dim text-xs font-mono">Parent: ${esc(a.parent_agent_id)} • Sandbox: ${esc(a.sandbox_root || 'workspace')}</div>
                <div class="text-dim text-xs font-mono">Tools: ${esc((a.allowed_tools || []).join(', '))}</div>
              </div>
              <div class="workflow-item-actions">
                ${a.status === 'active' ? `<button type="button" class="btn btn-xs sentinel-kill-btn" data-sec-action="terminate-agent" data-id="${esc(a.agent_id)}">Terminate</button>` : ''}
              </div>
            </div>
          `).join('');
        }
      }

      if (snapsEl) {
        if (!Array.isArray(snaps) || snaps.length === 0) {
          snapsEl.innerHTML = '<div class="empty-state-card">No pre-modification checkpoints created yet.</div>';
        } else {
          snapsEl.innerHTML = snaps.map(s => `
            <div class="workflow-item-card">
              <div>
                <div><strong class="font-mono">${esc(s.snapshot_id)}</strong> • <span class="badge">${esc(s.tool_name)}</span> (${esc(s.status)})</div>
                <div class="text-dim text-xs font-mono">${esc(s.target_path || 'N/A')}</div>
              </div>
              <div class="workflow-item-actions">
                <button type="button" class="btn btn-xs btn-outline" data-sec-action="preview-snap-diff" data-id="${esc(s.snapshot_id)}">🔍 See Change</button>
                ${s.status !== 'rolled_back' ? `<button type="button" class="btn btn-xs btn-outline" data-sec-action="rollback-snap" data-id="${esc(s.snapshot_id)}">⏪ Undo</button>` : ''}
              </div>
            </div>
          `).join('');
        }
      }
    } catch (_) {}
  }

  async function loadBudgetPane() {
    try {
      const res = await fetch('/api/sentinel/budget');
      if (!res.ok) return;
      const b = await res.json();
      const bannerEl = document.getElementById('sentinel-budget-banner');
      const bannerTxt = document.getElementById('sentinel-budget-banner-text');
      if (bannerEl) {
        bannerEl.classList.remove('ok', 'warning', 'limit_reached', 'paused');
        bannerEl.classList.add(String(b.state || 'ok'));
      }
      if (bannerTxt) bannerTxt.textContent = b.banner_message || 'Tracking AI spending automatically.';

      const sp = b.spend || {};
      const daily = b.daily || {};
      const monthly = b.monthly || {};

      const dAmt = document.getElementById('budget-daily-amount');
      const dMeta = document.getElementById('budget-daily-meta');
      const dBar = document.getElementById('budget-daily-bar');
      const dLbl = document.getElementById('budget-daily-limit-label');
      if (dAmt) dAmt.textContent = `$${Number(sp.today_usd || 0).toFixed(4)}`;
      if (dMeta) dMeta.textContent = `${Number(sp.today_turns || 0)} turns • ${Number(sp.today_tokens || 0).toLocaleString()} tokens today`;
      if (dBar) {
        const pct = daily.configured ? Math.min(100, Number(daily.percent || 0)) : 0;
        dBar.style.width = `${pct}%`;
        dBar.className = `budget-meter-fill ${daily.exceeded ? 'exceeded' : (daily.warning ? 'warning' : 'ok')}`;
      }
      if (dLbl) {
        dLbl.textContent = daily.configured
          ? `Limit: $${Number(daily.limit_usd).toFixed(2)} (${Number(daily.percent || 0).toFixed(1)}% used • $${Number(daily.remaining_usd || 0).toFixed(4)} left)`
          : 'No daily limit set';
      }

      const mAmt = document.getElementById('budget-monthly-amount');
      const mMeta = document.getElementById('budget-monthly-meta');
      const mBar = document.getElementById('budget-monthly-bar');
      const mLbl = document.getElementById('budget-monthly-limit-label');
      if (mAmt) mAmt.textContent = `$${Number(sp.month_usd || 0).toFixed(4)}`;
      if (mMeta) mMeta.textContent = `${Number(sp.month_turns || 0)} turns • ${Number(sp.month_tokens || 0).toLocaleString()} tokens this month`;
      if (mBar) {
        const pct = monthly.configured ? Math.min(100, Number(monthly.percent || 0)) : 0;
        mBar.style.width = `${pct}%`;
        mBar.className = `budget-meter-fill ${monthly.exceeded ? 'exceeded' : (monthly.warning ? 'warning' : 'ok')}`;
      }
      if (mLbl) {
        mLbl.textContent = monthly.configured
          ? `Limit: $${Number(monthly.limit_usd).toFixed(2)} (${Number(monthly.percent || 0).toFixed(1)}% used • $${Number(monthly.remaining_usd || 0).toFixed(4)} left)`
          : 'No monthly limit set';
      }

      const cfg = b.config || {};
      const setVal = (id, v) => {
        const el = document.getElementById(id);
        if (el) el.value = v == null ? '' : String(v);
      };
      setVal('budget-daily-input', cfg.daily_limit_usd);
      setVal('budget-monthly-input', cfg.monthly_limit_usd);
      setVal('budget-per-turn-input', cfg.per_turn_warn_usd);
      setVal('budget-warn-pct-input', cfg.warn_at_percent ?? 80);
      setVal('budget-spike-input', cfg.spike_multiplier ?? 3.0);
      const pauseBox = document.getElementById('budget-pause-checkbox');
      if (pauseBox) pauseBox.checked = cfg.pause_on_limit !== false;

      const alertsEl = document.getElementById('sentinel-budget-alerts-list');
      if (alertsEl) {
        const alerts = b.recent_alerts || [];
        if (alerts.length === 0) {
          alertsEl.innerHTML = '<div class="empty-state-card">No spending alerts triggered yet.</div>';
        } else {
          alertsEl.innerHTML = alerts.map(a => `
            <div class="workflow-item-card">
              <div>
                <div>
                  <span class="sentinel-risk-pill ${a.level === 'critical' ? 'risk-critical' : 'risk-suspicious'}">${esc(String(a.level || 'warn').toUpperCase())}</span>
                  <strong style="margin-left:0.35rem;">${esc(a.title || 'Spending Alert')}</strong>
                </div>
                <div class="text-sm" style="margin-top:0.2rem;">${esc(a.message || '')}</div>
                <div class="text-dim text-xs font-mono">${formatTs(a.ts)}${a.model ? ` • ${esc(a.model)}` : ''}</div>
              </div>
            </div>
          `).join('');
        }
      }
    } catch (_) {}
    loadAlertsUI();
  }

  async function loadAlertsUI() {
    try {
      const res = await fetch('/api/sentinel/alerts');
      if (!res.ok) return;
      const a = await res.json();
      const setChecked = (id, val) => {
        const el = document.getElementById(id);
        if (el) el.checked = Boolean(val);
      };
      setChecked('alerts-enabled-checkbox', a.enabled);
      setChecked('alerts-on-block-checkbox', a.notify_on_block !== false);
      setChecked('alerts-on-emergency-checkbox', a.notify_on_emergency !== false);
      setChecked('alerts-on-budget-checkbox', a.notify_on_budget !== false);
      setChecked('alerts-on-approval-checkbox', a.notify_on_approval);
      setChecked('alerts-remote-control-checkbox', a.remote_control_enabled);

      const chatEl = document.getElementById('alerts-tg-chat-input');
      if (chatEl) chatEl.value = a.telegram_chat_id || '';
      const minEl = document.getElementById('alerts-min-risk-input');
      if (minEl) minEl.value = String(a.min_risk_score ?? 60);

      const ch = a.channels || {};
      const tgEl = document.getElementById('alerts-badge-telegram');
      if (tgEl) {
        if (ch.telegram) {
          tgEl.textContent = 'Telegram: Ready ✓';
          tgEl.classList.add('ready');
        } else if (a.telegram_token_set) {
          tgEl.textContent = 'Telegram: Need Chat ID';
          tgEl.classList.remove('ready');
        } else {
          tgEl.textContent = 'Telegram: Off';
          tgEl.classList.remove('ready');
        }
      }
      const badgeMap = [
        ['alerts-badge-discord', 'Discord', ch.discord],
        ['alerts-badge-slack', 'Slack', ch.slack],
        ['alerts-badge-custom', 'Custom', ch.custom],
      ];
      badgeMap.forEach(([id, label, ready]) => {
        const el = document.getElementById(id);
        if (el) {
          el.textContent = `${label}: ${ready ? 'Ready ✓' : 'Off'}`;
          el.classList.toggle('ready', Boolean(ready));
        }
      });
      const remoteBadge = document.getElementById('alerts-badge-remote');
      if (remoteBadge) {
        const remoteReady = Boolean(a.remote_control_ready);
        const pollNote = a.last_poll_error
          ? 'Poll Error'
          : (a.polling_active ? 'Listening' : (remoteReady ? 'Ready' : 'Off'));
        remoteBadge.textContent = `2-Way Control: ${pollNote}`;
        remoteBadge.title = a.last_poll_error || '';
        remoteBadge.classList.toggle('ready', remoteReady && !a.last_poll_error);
      }
      const statusBox = document.getElementById('alerts-tg-verify-status');
      if (statusBox && a.last_poll_error) {
        statusBox.classList.remove('hidden');
        statusBox.textContent = `⚠️ Last Telegram poll issue: ${a.last_poll_error}`;
      }
    } catch (_) {}
  }

  async function downloadSecurityReport(fmt) {
    try {
      const res = await fetch(`/api/sentinel/report?format=${encodeURIComponent(fmt)}&limit=500`);
      if (!res.ok) {
        toast(`Failed to generate report (${res.status})`, 'error');
        return;
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = fmt === 'csv' ? 'hermclaw-security-report.csv' : 'hermclaw-security-report.json';
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast(`📥 Downloaded ${fmt.toUpperCase()} security report!`, 'success');
    } catch (_) {
      toast('Failed to download security report.', 'error');
    }
  }

  async function saveBudgetSettingsPayload(payload) {
    const res = await fetch('/api/sentinel/budget', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      toast('💰 Spending limits & alerts updated!', 'success');
      await loadBudgetPane();
    } else {
      const err = await res.json().catch(() => ({}));
      toast(`Failed to save budget: ${err.detail || res.status}`, 'error');
    }
  }

  async function loadIncidentsPane() {
    const el = document.getElementById('sentinel-incidents-list');
    if (!el) return;
    try {
      const res = await fetch('/api/sentinel/incidents?limit=60');
      const items = await res.json();
      if (!Array.isArray(items) || items.length === 0) {
        el.innerHTML = '<div class="empty-state-card">No security incidents recorded.</div>';
        return;
      }
      el.innerHTML = items.map(inc => `
        <div class="workflow-item-card">
          <div>
            <div>${riskBadge(inc.risk_score, inc.severity)} <strong>${esc(inc.category)}</strong> • <span class="font-mono text-dim">${esc(inc.agent_id)}</span> ${inc.resolved ? '<span class="tool-heal-badge">RESOLVED</span>' : ''}</div>
            <div class="text-sm">${esc(inc.description)}</div>
            <div class="text-dim text-xs font-mono">${formatTs(inc.timestamp)} • Tool: ${esc(inc.tool_name || 'N/A')} • Action: ${esc(inc.containment_action || 'logged')}</div>
          </div>
          <div class="workflow-item-actions">
            ${!inc.resolved ? `<button type="button" class="btn btn-xs btn-primary" data-sec-action="resolve-incident" data-id="${esc(inc.incident_id)}">Resolve</button>` : ''}
          </div>
        </div>
      `).join('');
    } catch (_) {
      el.innerHTML = '<div class="empty-state-card">Unable to load security incidents.</div>';
    }
  }

  async function loadActiveSubPane() {
    const p = sentinelState.activeSubPane;
    if (p === 'approvals') await loadApprovalsPane();
    else if (p === 'audit') await loadAuditPane();
    else if (p === 'policies') await loadPoliciesPane();
    else if (p === 'memory') await loadMemoryPane();
    else if (p === 'agents') await loadAgentsAndRecoveryPane();
    else if (p === 'budget') await loadBudgetPane();
    else if (p === 'incidents') await loadIncidentsPane();
  }

  window.loadSentinelDashboard = async function loadSentinelDashboard() {
    await refreshSentinelStatus();
    await loadActiveSubPane();
  };

  // ========================================================================
  // Action Handlers & Setup
  // ========================================================================
  async function resumeNormalOperations(reason = 'Resumed explicitly by authorized operator') {
    const res = await fetch('/api/sentinel/emergency/resume', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason }),
    });
    if (res.ok) {
      toast('✓ Containment / Emergency mode turned OFF — normal operations resumed.', 'success');
      await window.loadSentinelDashboard();
    } else {
      const err = await res.json().catch(() => ({}));
      toast(`Failed to resume: ${err.detail || res.status}`, 'error');
    }
  }

  async function toggleContainment() {
    const mode = String(sentinelState.status?.emergency?.mode || '').toLowerCase();
    if (mode === 'contained' || mode === 'containment') {
      await resumeNormalOperations('Turned off contained mode via SENTINEL HUD');
      return;
    }
    const res = await fetch('/api/sentinel/emergency/contain', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason: 'Operator containment via SENTINEL HUD', freeze_memory: true, lock_network: true }),
    });
    if (res.ok) {
      toast('🛡️ Containment mode enabled (tools suspended, memory frozen).', 'error');
      await window.loadSentinelDashboard();
    } else {
      const err = await res.json().catch(() => ({}));
      toast(`Failed to contain: ${err.detail || res.status}`, 'error');
    }
  }

  async function setApprovalMode(targetMode) {
    const clean = String(targetMode || '').trim().toLowerCase();
    if (!['off', 'smart', 'manual'].includes(clean)) return;
    const res = await fetch('/api/sentinel/approval-mode', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: clean }),
    });
    if (res.ok) {
      const data = await res.json();
      renderApprovalModeUI(data.mode);
      toast(
        data.enabled
          ? `✓ Approval Mode turned ON (${String(data.mode).toUpperCase()}).`
          : '○ Approval Mode turned OFF (hardline & security boundaries stay active).',
        data.enabled ? 'success' : 'info',
      );
      await refreshSentinelStatus();
    } else {
      const err = await res.json().catch(() => ({}));
      toast(`Failed to update approval mode: ${err.detail || res.status}`, 'error');
    }
  }

  async function toggleApprovalOnOff() {
    const nextMode = sentinelState.approvalMode === 'off' ? 'smart' : 'off';
    await setApprovalMode(nextMode);
  }

  function highlightExcerptHtml(excerpt, matchText) {
    const rawEx = String(excerpt || '');
    const rawMatch = String(matchText || '');
    if (!rawMatch) return esc(rawEx);
    const idx = rawEx.toLowerCase().indexOf(rawMatch.toLowerCase());
    if (idx === -1) return esc(rawEx);
    return `${esc(rawEx.slice(0, idx))}<mark class="sentinel-highlight-mark">${esc(rawEx.slice(idx, idx + rawMatch.length))}</mark>${esc(rawEx.slice(idx + rawMatch.length))}`;
  }

  function renderUnifiedDiffHtml(diffText) {
    if (!diffText) return '<div class="empty-state-card">No line-by-line diff changes available.</div>';
    const lines = String(diffText).split('\n').map(line => {
      if (line.startsWith('+') && !line.startsWith('+++')) return `<span class="diff-add">${esc(line)}</span>`;
      if (line.startsWith('-') && !line.startsWith('---')) return `<span class="diff-del">${esc(line)}</span>`;
      if (line.startsWith('@@') || line.startsWith('---') || line.startsWith('+++')) return `<span class="diff-hunk">${esc(line)}</span>`;
      return `<span class="diff-ctx">${esc(line)}</span>`;
    });
    return `<pre class="sentinel-diff-pre sentinel-unified-diff">${lines.join('')}</pre>`;
  }

  function openAuditInspectorModal(ev) {
    const modal = document.getElementById('modal-sentinel-diff');
    const titleEl = document.getElementById('modal-diff-title');
    const subEl = document.getElementById('modal-diff-subtitle');
    const bodyEl = document.getElementById('modal-diff-body');
    const restoreBtn = document.getElementById('btn-modal-diff-restore');
    if (!modal || !titleEl || !subEl || !bodyEl || !ev) return;

    sentinelState.pendingDiffRestore = null;
    if (restoreBtn) restoreBtn.classList.add('hidden');
    titleEl.textContent = '🔍 Why Was This Flagged or Blocked?';
    subEl.textContent = `Tool: ${ev.tool_name || 'system'} (${ev.requested_action || 'exec'}) • Target: ${ev.target_resource || 'N/A'} • Decision: ${String(ev.authorization_result || '').toUpperCase()}`;

    const det = ev.details || {};
    const summary = det.human_summary || det.reason || ev.policy_applied || 'Blocked by SENTINEL safety policy.';
    const excerpts = Array.isArray(det.taint_excerpts) ? det.taint_excerpts : [];

    let html = `
      <div class="sentinel-why-card">
        <div class="sentinel-why-summary"><strong>Plain-English Reason:</strong> ${esc(summary)}</div>
        <div class="text-xs text-dim font-mono">Policy rule: ${esc(ev.policy_applied || '—')} • Trust level: ${esc(ev.trust_classification || 'UNKNOWN')} • Risk score: ${Number(ev.risk_score || 0)}</div>
        ${det.reason && det.human_summary && det.reason !== det.human_summary ? `<div class="text-xs text-muted" style="margin-top:0.35rem;">Technical note: ${esc(det.reason)}</div>` : ''}
      </div>
    `;
    if (excerpts.length > 0) {
      html += '<div class="text-sm" style="margin:0.5rem 0 0.4rem; font-weight:600;">Flagged Hidden Instructions Found in Content:</div>';
      html += excerpts.map(ex => `
        <div class="sentinel-why-card">
          <div><span class="sentinel-risk-pill risk-high">${esc(ex.flag)}</span> <strong style="margin-left:0.35rem;">${esc(ex.summary || '')}</strong></div>
          <div class="sentinel-why-excerpt">${highlightExcerptHtml(ex.excerpt || ex.match || '', ex.match || '')}</div>
        </div>
      `).join('');
    }
    bodyEl.innerHTML = html;
    modal.classList.remove('hidden');
  }

  async function openDiffModal(kind, idOrRev) {
    const modal = document.getElementById('modal-sentinel-diff');
    const titleEl = document.getElementById('modal-diff-title');
    const subEl = document.getElementById('modal-diff-subtitle');
    const bodyEl = document.getElementById('modal-diff-body');
    const restoreBtn = document.getElementById('btn-modal-diff-restore');
    if (!modal || !titleEl || !subEl || !bodyEl) return;

    const url = kind === 'snapshot'
      ? `/api/sentinel/recovery/snapshots/${encodeURIComponent(idOrRev)}/diff`
      : `/api/sentinel/memory/revisions/${encodeURIComponent(idOrRev)}/diff`;
    const res = await fetch(url);
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      toast(`Could not load diff: ${err.detail || res.status}`, 'error');
      return;
    }
    const d = await res.json();
    titleEl.textContent = kind === 'snapshot' ? '🔍 File Change Preview' : '🔍 Memory Change Preview';
    subEl.textContent = kind === 'snapshot'
      ? `Target file: ${d.target_path || 'N/A'} (${d.status || 'unknown'})`
      : `Memory store: ${d.store_name || 'N/A'} • Record: ${d.record_id || 'N/A'} • Changed by: ${d.changed_by || 'unknown'}`;

    bodyEl.innerHTML = `
      <div class="sentinel-diff-box" style="margin-bottom:0.65rem;">
        <div class="sentinel-diff-box-title">Line-by-Line Changes${d.truncated ? ' (Truncated Preview)' : ''}</div>
        ${renderUnifiedDiffHtml(d.unified_diff || '')}
      </div>
      <div class="sentinel-diff-grid">
        <div class="sentinel-diff-box">
          <div class="sentinel-diff-box-title">${esc(d.before_label || 'Before')}</div>
          <pre class="sentinel-diff-pre">${esc(d.before || '(empty)')}</pre>
        </div>
        <div class="sentinel-diff-box">
          <div class="sentinel-diff-box-title">${esc(d.after_label || 'After')}</div>
          <pre class="sentinel-diff-pre">${esc(d.after || '(empty)')}</pre>
        </div>
      </div>
    `;

    sentinelState.pendingDiffRestore = (kind === 'snapshot' && d.status !== 'rolled_back')
      ? { kind: 'snapshot', id: String(idOrRev) }
      : (kind === 'memory' ? { kind: 'memory', rev: Number(idOrRev) } : null);
    if (restoreBtn) {
      restoreBtn.classList.toggle('hidden', !sentinelState.pendingDiffRestore);
      restoreBtn.textContent = kind === 'snapshot' ? '⏪ Undo Change (Restore Backup)' : '⏪ Restore Previous Memory';
    }
    modal.classList.remove('hidden');
  }

  async function stopTrackedProcess(pid) {
    const res = await fetch(`/api/sentinel/processes/${encodeURIComponent(pid)}/stop`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason: 'Stopped via Cyberdeck Running Programs list' }),
    });
    if (res.ok) {
      toast(`⏹ Stopped program PID ${pid}.`, 'success');
      await loadAgentsAndRecoveryPane();
      refreshSentinelStatus();
    } else {
      const err = await res.json().catch(() => ({}));
      toast(`Failed to stop PID ${pid}: ${err.detail || res.status}`, 'error');
    }
  }

  async function setSandboxNetwork(isolated) {
    const res = await fetch('/api/sentinel/sandbox-network', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ isolated: Boolean(isolated) }),
    });
    if (res.ok) {
      const data = await res.json();
      renderSandboxNetworkUI(data);
      toast(
        data.isolated
          ? '🔒 Docker sandbox internet turned OFF (safer default).'
          : '🌐 Docker sandbox internet turned ON (bridge mode).',
        data.isolated ? 'success' : 'info',
      );
    } else {
      const err = await res.json().catch(() => ({}));
      toast(`Failed to update Docker internet: ${err.detail || res.status}`, 'error');
    }
  }

  async function toggleKillSwitch() {
    const mode = String(sentinelState.status?.emergency?.mode || '').toLowerCase();
    const isKill = mode === 'kill_switch';
    const nextActive = !isKill;
    const reason = nextActive
      ? 'Manual Emergency Kill Switch activated from Cyberdeck HUD'
      : 'Resumed explicitly by authorized operator';
    const res = await fetch('/api/sentinel/emergency/kill-switch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ active: nextActive, reason }),
    });
    if (res.ok) {
      toast(nextActive ? '⛔ EMERGENCY KILL SWITCH ACTIVATED' : '✓ Agent operations resumed.', nextActive ? 'error' : 'success');
      await window.loadSentinelDashboard();
    } else {
      const err = await res.json().catch(() => ({}));
      toast(`Failed to toggle kill switch: ${err.detail || res.status}`, 'error');
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    bootstrapAuth();

    document.getElementById('btn-sentinel-auth-submit')?.addEventListener('click', () => {
      const val = document.getElementById('sentinel-auth-token-input')?.value || '';
      exchangeToken(val);
    });
    document.getElementById('sentinel-auth-token-input')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        exchangeToken(e.target.value);
      }
    });

    document.getElementById('btn-topbar-resume')?.addEventListener('click', () => resumeNormalOperations('Turned off contained mode from topbar'));
    document.getElementById('topbar-approval-pill')?.addEventListener('click', toggleApprovalOnOff);
    document.getElementById('btn-approval-quick-toggle')?.addEventListener('click', toggleApprovalOnOff);
    document.getElementById('sentinel-approval-mode-controls')?.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-approval-mode]');
      if (btn) setApprovalMode(btn.dataset.approvalMode);
    });
    document.getElementById('btn-topbar-kill-switch')?.addEventListener('click', toggleKillSwitch);
    document.getElementById('btn-sentinel-kill-toggle')?.addEventListener('click', toggleKillSwitch);
    document.getElementById('btn-sentinel-refresh')?.addEventListener('click', () => window.loadSentinelDashboard());

    document.getElementById('btn-sentinel-contain')?.addEventListener('click', toggleContainment);

    document.getElementById('btn-sentinel-verify-chain')?.addEventListener('click', async () => {
      const res = await fetch('/api/sentinel/audit/verify');
      const data = await res.json();
      if (data.valid) {
        toast(`✓ Audit hash chain VERIFIED (${data.count} immutable entries).`, 'success');
      } else {
        toast(`⚠️ AUDIT CHAIN TAMPERING DETECTED: ${(data.broken_ids || []).join(', ')}`, 'error');
      }
      refreshSentinelStatus();
    });

    document.getElementById('btn-modal-ap-approve')?.addEventListener('click', () => submitApprovalDecision(sentinelState.activeModalApprovalId, true, 'once'));
    document.getElementById('btn-modal-ap-task')?.addEventListener('click', () => submitApprovalDecision(sentinelState.activeModalApprovalId, true, 'task'));
    document.getElementById('btn-modal-ap-always')?.addEventListener('click', () => submitApprovalDecision(sentinelState.activeModalApprovalId, true, 'always'));
    document.getElementById('btn-modal-ap-deny')?.addEventListener('click', () => submitApprovalDecision(sentinelState.activeModalApprovalId, false, 'once'));
    document.getElementById('btn-modal-ap-save-pin')?.addEventListener('click', () => {
      const entered = document.getElementById('modal-ap-pin-input')?.value?.trim() || '';
      submitApprovalDecision(sentinelState.activeModalApprovalId, true, 'once', { newPin: entered });
    });

    document.getElementById('form-sentinel-pin')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const cur = document.getElementById('sentinel-pin-current-input')?.value?.trim() || '';
      const nxt = document.getElementById('sentinel-pin-new-input')?.value?.trim() || '';
      const crit = Boolean(document.getElementById('sentinel-pin-critical-checkbox')?.checked);
      const ownerPin = Boolean(document.getElementById('sentinel-pin-owner-checkbox')?.checked);
      const res = await fetch('/api/sentinel/pin', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          pin: nxt || undefined,
          current_pin: cur || undefined,
          require_pin_for_critical: crit,
          require_pin_for_owner: ownerPin,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.ok) {
        toast('🔐 Security PIN settings saved!', 'success');
        const cEl = document.getElementById('sentinel-pin-current-input');
        const nEl = document.getElementById('sentinel-pin-new-input');
        if (cEl) cEl.value = '';
        if (nEl) nEl.value = '';
        sentinelState.pinConfigured = Boolean(data.configured);
        sentinelState.requirePinForCritical = data.require_pin_for_critical !== false;
        sentinelState.requirePinForOwner = Boolean(data.require_pin_for_owner);
        renderSecurityPinState();
      } else {
        toast(data.detail || `Failed (${res.status})`, 'error');
      }
    });

    document.getElementById('btn-sentinel-pin-clear')?.addEventListener('click', async () => {
      const cur = document.getElementById('sentinel-pin-current-input')?.value?.trim() || '';
      const res = await fetch('/api/sentinel/pin', {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_pin: cur || undefined }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.ok) {
        toast('Security PIN removed.', 'info');
        const cEl = document.getElementById('sentinel-pin-current-input');
        if (cEl) cEl.value = '';
        sentinelState.pinConfigured = false;
        renderSecurityPinState();
      } else {
        toast(data.detail || `Failed (${res.status})`, 'error');
      }
    });

    document.getElementById('btn-sentinel-refresh-procs')?.addEventListener('click', () => loadAgentsAndRecoveryPane());
    document.getElementById('sentinel-sandbox-net-controls')?.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-sandbox-isolated]');
      if (btn) setSandboxNetwork(btn.dataset.sandboxIsolated === 'true');
    });
    document.getElementById('btn-modal-diff-restore')?.addEventListener('click', async () => {
      const target = sentinelState.pendingDiffRestore;
      if (!target) return;
      if (target.kind === 'snapshot') {
        const res = await fetch(`/api/sentinel/recovery/snapshots/${encodeURIComponent(target.id)}/rollback`, { method: 'POST' });
        if (res.ok) {
          toast(`Snapshot ${target.id} restored!`, 'success');
          document.getElementById('modal-sentinel-diff')?.classList.add('hidden');
          loadAgentsAndRecoveryPane();
        }
      } else if (target.kind === 'memory') {
        const res = await fetch('/api/sentinel/memory/rollback', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ revision_id: target.rev }),
        });
        if (res.ok) {
          toast(`Rolled back memory revision #${target.rev}.`, 'success');
          document.getElementById('modal-sentinel-diff')?.classList.add('hidden');
          loadMemoryPane();
        }
      }
    });

    document.getElementById('sentinel-presets-grid')?.addEventListener('click', (e) => {
      const card = e.target.closest('[data-preset-id]');
      if (card) applySafetyPreset(card.dataset.presetId);
    });

    document.getElementById('form-sentinel-protected-path')?.addEventListener('submit', (e) => {
      e.preventDefault();
      const val = document.getElementById('sentinel-protected-path-input')?.value || '';
      addProtectedPath(val);
    });

    document.getElementById('sentinel-subnav')?.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-sec-pane]');
      if (!btn) return;
      sentinelState.activeSubPane = btn.dataset.secPane;
      document.querySelectorAll('#sentinel-subnav .tab-subnav-btn').forEach(b => b.classList.toggle('active', b === btn));
      document.querySelectorAll('.sentinel-subpane').forEach(p => {
        const match = p.id === `sec-pane-${sentinelState.activeSubPane}`;
        p.classList.toggle('active', match);
        p.classList.toggle('hidden', !match);
      });
      loadActiveSubPane();
    });

    document.getElementById('sentinel-audit-decision-filter')?.addEventListener('change', loadAuditPane);
    document.getElementById('sentinel-audit-risk-filter')?.addEventListener('change', loadAuditPane);
    document.getElementById('btn-sentinel-download-json')?.addEventListener('click', () => downloadSecurityReport('json'));
    document.getElementById('btn-sentinel-download-csv')?.addEventListener('click', () => downloadSecurityReport('csv'));

    ['th-slider-low', 'th-slider-susp', 'th-slider-high', 'th-slider-crit'].forEach((sId) => {
      document.getElementById(sId)?.addEventListener('input', () => {
        const lEl = document.getElementById('th-slider-low');
        const sEl = document.getElementById('th-slider-susp');
        const hEl = document.getElementById('th-slider-high');
        const cEl = document.getElementById('th-slider-crit');
        if (!lEl || !sEl || !hEl || !cEl) return;
        let low = Number(lEl.value);
        let susp = Math.max(low + 1, Number(sEl.value));
        let high = Math.max(susp + 1, Number(hEl.value));
        let crit = Math.max(high + 1, Number(cEl.value));
        if (crit > 100) {
          crit = 100;
          high = Math.min(high, 99);
          susp = Math.min(susp, high - 1);
          low = Math.min(low, susp - 1);
        }
        renderThresholdsSliders({ low_risk: low, suspicious: susp, high_risk: high, critical: crit });
      });
    });

    document.getElementById('sentinel-threshold-quick')?.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-th-preset]');
      if (!btn) return;
      const p = btn.dataset.thPreset;
      if (p === 'strict') saveThresholdsValues({ low_risk: 15, suspicious: 30, high_risk: 50, critical: 70 });
      else if (p === 'balanced') saveThresholdsValues({ low_risk: 20, suspicious: 40, high_risk: 60, critical: 80 });
      else if (p === 'relaxed') saveThresholdsValues({ low_risk: 30, suspicious: 55, high_risk: 75, critical: 90 });
    });

    document.getElementById('form-sentinel-thresholds')?.addEventListener('submit', (e) => {
      e.preventDefault();
      saveThresholdsValues({
        low_risk: Number(document.getElementById('th-slider-low')?.value || 20),
        suspicious: Number(document.getElementById('th-slider-susp')?.value || 40),
        high_risk: Number(document.getElementById('th-slider-high')?.value || 60),
        critical: Number(document.getElementById('th-slider-crit')?.value || 80),
      });
    });

    document.getElementById('form-sentinel-alerts')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const payload = {
        enabled: Boolean(document.getElementById('alerts-enabled-checkbox')?.checked),
        notify_on_block: Boolean(document.getElementById('alerts-on-block-checkbox')?.checked),
        notify_on_emergency: Boolean(document.getElementById('alerts-on-emergency-checkbox')?.checked),
        notify_on_budget: Boolean(document.getElementById('alerts-on-budget-checkbox')?.checked),
        notify_on_approval: Boolean(document.getElementById('alerts-on-approval-checkbox')?.checked),
        remote_control_enabled: Boolean(document.getElementById('alerts-remote-control-checkbox')?.checked),
        telegram_chat_id: document.getElementById('alerts-tg-chat-input')?.value?.trim() || null,
        min_risk_score: Number(document.getElementById('alerts-min-risk-input')?.value || 60),
      };
      const tgTok = document.getElementById('alerts-tg-token-input')?.value?.trim();
      const dUrl = document.getElementById('alerts-discord-input')?.value?.trim();
      const sUrl = document.getElementById('alerts-slack-input')?.value?.trim();
      const cUrl = document.getElementById('alerts-custom-input')?.value?.trim();
      if (tgTok) payload.telegram_bot_token = tgTok;
      if (dUrl) payload.discord_webhook_url = dUrl;
      if (sUrl) payload.slack_webhook_url = sUrl;
      if (cUrl) payload.custom_webhook_url = cUrl;

      const res = await fetch('/api/sentinel/alerts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (res.ok) {
        toast('📱 Phone & chat alert settings saved!', 'success');
        ['alerts-tg-token-input', 'alerts-discord-input', 'alerts-slack-input', 'alerts-custom-input'].forEach((id) => {
          const el = document.getElementById(id);
          if (el) el.value = '';
        });
        await loadAlertsUI();
      } else {
        const err = await res.json().catch(() => ({}));
        toast(`Failed to save phone alerts: ${err.detail || res.status}`, 'error');
      }
    });

    document.getElementById('btn-alerts-tg-verify')?.addEventListener('click', async () => {
      const tok = document.getElementById('alerts-tg-token-input')?.value?.trim() || undefined;
      const box = document.getElementById('alerts-tg-verify-status');
      if (box) {
        box.classList.remove('hidden');
        box.textContent = '🔎 Contacting Telegram Bot API...';
      }
      const res = await fetch('/api/sentinel/alerts/telegram/verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(tok ? { telegram_bot_token: tok } : {}),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.ok) {
        const chatInput = document.getElementById('alerts-tg-chat-input');
        if (chatInput && !chatInput.value.trim() && data.detected_chat_id) {
          chatInput.value = String(data.detected_chat_id);
        }
        if (box) box.textContent = data.message || `Connected to @${data.bot_username || 'bot'}`;
        toast(data.detected_chat_id ? `✅ Bot verified & Chat ID filled (${data.detected_chat_id}) — click Save!` : (data.message || 'Bot verified!'), 'success');
      } else {
        const errMsg = data.error || data.detail || 'Could not verify Telegram bot token.';
        if (box) box.textContent = `❌ ${errMsg}`;
        toast(errMsg, 'error');
      }
    });

    document.getElementById('btn-alerts-send-test')?.addEventListener('click', async () => {
      const res = await fetch('/api/sentinel/alerts/test', { method: 'POST' });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.ok) {
        toast(`🔔 Test alert delivered to: ${(data.delivered_to || []).join(', ')}`, 'success');
      } else {
        const errTxt = Object.values(data.errors || {}).join('; ') || 'No alert channels configured yet.';
        toast(`Could not send test alert: ${errTxt}`, 'error');
      }
      await loadAlertsUI();
    });

    document.getElementById('btn-alerts-poll-once')?.addEventListener('click', async () => {
      const res = await fetch('/api/sentinel/alerts/poll-once', { method: 'POST' });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.ok) {
        const cnt = Number(data.processed || 0);
        toast(cnt > 0 ? `📱 Processed ${cnt} phone command(s)/tap(s)!` : '📱 Phone link checked — no new Telegram commands.', 'success');
      } else {
        toast(`Phone sync: ${data.error || data.reason || res.status}`, 'warning');
      }
      await loadAlertsUI();
      refreshSentinelStatus();
    });

    document.getElementById('budget-quick-presets')?.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-budget-preset]');
      if (!btn) return;
      const p = btn.dataset.budgetPreset;
      if (p === '1d') saveBudgetSettingsPayload({ daily_limit_usd: 1.0, pause_on_limit: true });
      else if (p === '5d') saveBudgetSettingsPayload({ daily_limit_usd: 5.0, pause_on_limit: true });
      else if (p === '20m') saveBudgetSettingsPayload({ monthly_limit_usd: 20.0, pause_on_limit: true });
      else if (p === 'none') saveBudgetSettingsPayload({ daily_limit_usd: null, monthly_limit_usd: null, per_turn_warn_usd: null });
    });

    document.getElementById('form-sentinel-budget')?.addEventListener('submit', (e) => {
      e.preventDefault();
      const numOrNull = (id) => {
        const raw = document.getElementById(id)?.value?.trim() || '';
        if (!raw) return null;
        const n = Number(raw);
        return Number.isFinite(n) && n >= 0 ? n : null;
      };
      const warnPct = Number(document.getElementById('budget-warn-pct-input')?.value || 80);
      const spikeMult = Number(document.getElementById('budget-spike-input')?.value || 3.0);
      const pause = Boolean(document.getElementById('budget-pause-checkbox')?.checked);
      saveBudgetSettingsPayload({
        daily_limit_usd: numOrNull('budget-daily-input'),
        monthly_limit_usd: numOrNull('budget-monthly-input'),
        per_turn_warn_usd: numOrNull('budget-per-turn-input'),
        warn_at_percent: warnPct,
        pause_on_limit: pause,
        spike_multiplier: spikeMult,
      });
    });

    document.getElementById('form-sentinel-add-rule')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const effect = document.getElementById('rule-effect')?.value || 'deny';
      const tool_pattern = document.getElementById('rule-tool')?.value.trim() || '*';
      const resource_pattern = document.getElementById('rule-resource')?.value.trim() || '*';
      const priority = Number(document.getElementById('rule-priority')?.value || 50);
      const res = await fetch('/api/sentinel/permissions/rules', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ effect, tool_pattern, resource_pattern, priority }),
      });
      if (res.ok) {
        toast('Permission rule saved & policy epoch incremented.', 'success');
        loadPoliciesPane();
        refreshSentinelStatus();
      }
    });

    document.getElementById('pane-sentinel')?.addEventListener('click', async (e) => {
      const el = e.target.closest('[data-sec-action]');
      if (!el) return;
      const act = el.dataset.secAction;
      const id = el.dataset.id || '';
      if (act === 'approve') await submitApprovalDecision(id, true, el.dataset.scope || 'once');
      else if (act === 'deny') await submitApprovalDecision(id, false, 'once');
      else if (act === 'unlock-folder') await removeProtectedPath(el.dataset.path || '');
      else if (act === 'inspect-audit') {
        const idx = Number(el.dataset.idx);
        const ev = sentinelState.auditEvents[idx];
        if (ev) openAuditInspectorModal(ev);
      } else if (act === 'preview-mem-diff') {
        await openDiffModal('memory', Number(el.dataset.rev));
      } else if (act === 'preview-snap-diff') {
        await openDiffModal('snapshot', id);
      } else if (act === 'stop-process') {
        await stopTrackedProcess(Number(el.dataset.pid));
      } else if (act === 'revoke-lock') {
        const res = await fetch(`/api/sentinel/intent-locks/${encodeURIComponent(id)}/revoke`, { method: 'POST' });
        if (res.ok) { toast('Intent lock revoked.', 'success'); loadPoliciesPane(); refreshSentinelStatus(); }
      } else if (act === 'delete-rule') {
        const res = await fetch(`/api/sentinel/permissions/rules/${encodeURIComponent(id)}`, { method: 'DELETE' });
        if (res.ok) { toast('Permission rule deleted.', 'success'); loadPoliciesPane(); refreshSentinelStatus(); }
      } else if (act === 'rollback-mem') {
        const rev = Number(el.dataset.rev);
        const res = await fetch('/api/sentinel/memory/rollback', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ revision_id: rev }),
        });
        if (res.ok) { toast(`Rolled back memory revision #${rev}.`, 'success'); loadMemoryPane(); }
      } else if (act === 'quarantine-mem') {
        const q = el.dataset.q === 'true';
        const res = await fetch(`/api/sentinel/memory/${encodeURIComponent(id)}/quarantine`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ quarantined: q }),
        });
        if (res.ok) { toast(q ? 'Memory record quarantined.' : 'Memory record released.', 'success'); loadMemoryPane(); }
      } else if (act === 'terminate-agent') {
        const res = await fetch(`/api/sentinel/agents/${encodeURIComponent(id)}/terminate`, { method: 'POST' });
        if (res.ok) { toast(`Agent ${id} terminated.`, 'error'); loadAgentsAndRecoveryPane(); }
      } else if (act === 'rollback-snap') {
        const res = await fetch(`/api/sentinel/recovery/snapshots/${encodeURIComponent(id)}/rollback`, { method: 'POST' });
        if (res.ok) { toast(`Snapshot ${id} restored!`, 'success'); loadAgentsAndRecoveryPane(); }
      } else if (act === 'resolve-incident') {
        const res = await fetch(`/api/sentinel/incidents/${encodeURIComponent(id)}/resolve`, { method: 'POST' });
        if (res.ok) { toast('Security incident resolved.', 'success'); loadIncidentsPane(); refreshSentinelStatus(); }
      }
    });
  });
})();
