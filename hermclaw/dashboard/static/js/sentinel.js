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
    activeSubPane: 'approvals',
    ws: null,
    wsReconnectDelayMs: 1500,
    activeModalApprovalId: null,
    authModalOpen: false,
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

  function handleSentinelEvent(msg) {
    if (!msg || typeof msg !== 'object') return;
    if (msg.type === 'sentinel_snapshot' && msg.status) {
      renderStatusSummary(msg.status);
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
      toast('SENTINEL Emergency State updated!', 'error');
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

  function renderStatusSummary(data) {
    const emg = data.emergency || {};
    const counts = data.counts || {};
    const mode = String(emg.mode || 'normal').toLowerCase();

    // Topbar pill & nav counter
    const pillText = document.getElementById('topbar-sentinel-text');
    const pillDot = document.getElementById('topbar-sentinel-dot');
    const navBadge = document.getElementById('badge-sentinel-alerts');
    const topKill = document.getElementById('btn-topbar-kill-switch');
    const paneKill = document.getElementById('btn-sentinel-kill-toggle');

    const alertCount = Number(counts.pending_approvals || 0) + Number(counts.open_incidents || 0);
    if (navBadge) navBadge.textContent = String(alertCount);

    const isKill = mode === 'kill_switch';
    const isContain = mode === 'containment';

    if (pillText && pillDot) {
      if (isKill) {
        pillText.textContent = 'SHIELD: KILL SWITCH';
        pillDot.className = 'pulse-indicator offline';
      } else if (isContain) {
        pillText.textContent = 'SHIELD: CONTAINMENT';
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

    if (topKill) {
      topKill.classList.toggle('active', isKill);
      topKill.textContent = isKill ? '🔓 RESUME AGENT' : '⛔ KILL SWITCH';
    }
    if (paneKill) {
      paneKill.classList.toggle('active', isKill);
      paneKill.textContent = isKill ? '🔓 Resume Operations' : '⛔ Activate Kill Switch';
    }

    const bar = document.getElementById('sentinel-emergency-bar');
    const badge = document.getElementById('sentinel-mode-badge');
    const titleEl = document.getElementById('sentinel-emg-title');
    const subEl = document.getElementById('sentinel-emg-subtitle');
    if (bar) {
      bar.classList.remove('mode-normal', 'mode-containment', 'mode-kill_switch');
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
  }

  // ========================================================================
  // Human-in-the-Loop Approval Modal
  // ========================================================================
  function showApprovalModal(ap) {
    if (!ap || !ap.approval_id) return;
    sentinelState.activeModalApprovalId = ap.approval_id;
    const toolEl = document.getElementById('modal-ap-tool');
    const riskEl = document.getElementById('modal-ap-risk');
    const revEl = document.getElementById('modal-ap-rev');
    const reasonEl = document.getElementById('modal-ap-reason');
    const targetEl = document.getElementById('modal-ap-target');
    const diffEl = document.getElementById('modal-ap-diff');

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
    document.getElementById('modal-sentinel-approval')?.classList.remove('hidden');
  }

  async function submitApprovalDecision(approvalId, approved) {
    if (!approvalId) return;
    try {
      const res = await fetch(`/api/sentinel/approvals/${encodeURIComponent(approvalId)}/decide`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ approved, decided_by: 'dashboard-operator' }),
      });
      if (res.ok) {
        toast(approved ? 'Operation authorized once.' : 'Operation denied.', approved ? 'success' : 'error');
        if (sentinelState.activeModalApprovalId === approvalId) {
          document.getElementById('modal-sentinel-approval')?.classList.add('hidden');
          sentinelState.activeModalApprovalId = null;
        }
        await loadApprovalsPane();
        await refreshSentinelStatus();
      }
    } catch (err) {
      toast(`Failed to decide approval: ${err.message}`, 'error');
    }
  }

  // ========================================================================
  // Sub-Pane Loaders (Real Data Only)
  // ========================================================================
  async function loadApprovalsPane() {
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
        const actions = isPending
          ? `<button type="button" class="btn btn-xs btn-primary" data-sec-action="approve" data-id="${esc(r.approval_id)}">✓ Approve</button>
             <button type="button" class="btn btn-xs sentinel-kill-btn" data-sec-action="deny" data-id="${esc(r.approval_id)}">✕ Deny</button>`
          : `<span class="badge">${esc(String(r.status || '').toUpperCase())} (${esc(r.decided_by || 'policy')})</span>`;
        const diffBlock = r.diff_preview
          ? `<pre class="code-shell-pre" style="margin-top:0.45rem;max-height:130px;">${esc(r.diff_preview)}</pre>`
          : '';
        return `
          <div class="workflow-item-card" style="flex-direction:column;align-items:stretch;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:0.75rem;flex-wrap:wrap;">
              <div>
                <strong>${esc(r.tool_name)}</strong>
                <span class="text-dim text-sm">(${esc(r.action)})</span>
                ${riskBadge(r.risk_score, r.risk_score >= 60 ? 'high' : 'suspicious')}
                <span class="text-dim text-sm font-mono">${esc(r.agent_id)} • ${formatTs(r.created_at)}</span>
              </div>
              <div class="workflow-item-actions">${actions}</div>
            </div>
            <div class="text-sm" style="margin-top:0.35rem;">${esc(r.reason)}</div>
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
      if (events.length === 0) {
        tbody.innerHTML = '<tr><td colspan="7" class="text-center text-muted">No matching security audit events found.</td></tr>';
        return;
      }
      tbody.innerHTML = events.map(e => {
        const decClass = e.authorization_result === 'deny' ? 'risk-critical' : (e.authorization_result === 'allow' ? 'risk-normal' : 'risk-suspicious');
        const reasonDetail = e.details?.reason || e.details?.error || e.policy_applied || '—';
        return `
          <tr>
            <td class="font-mono">${formatTs(e.timestamp)}</td>
            <td class="font-mono">${esc(e.agent_id)}<div class="text-dim text-xs">${esc(e.principal_id)}</div></td>
            <td><strong>${esc(e.tool_name)}</strong> <span class="text-dim">(${esc(e.requested_action)})</span><div class="text-dim text-xs font-mono">${esc((e.target_resource || '').slice(0, 48))}</div></td>
            <td><span class="sentinel-risk-pill ${decClass}">${esc(String(e.authorization_result || '').toUpperCase())}</span></td>
            <td>${riskBadge(e.risk_score, e.risk_level)}</td>
            <td>${trustBadge(e.trust_classification)}</td>
            <td><div>${esc(e.policy_applied)}</div><div class="text-dim text-xs">${esc(String(reasonDetail).slice(0, 120))}</div></td>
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
                <button type="button" class="btn btn-xs btn-outline" data-sec-action="rollback-mem" data-rev="${Number(r.revision_id)}">⏪ Rollback</button>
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

  async function loadAgentsAndRecoveryPane() {
    const agentsEl = document.getElementById('sentinel-agents-list');
    const snapsEl = document.getElementById('sentinel-snapshots-list');
    try {
      const [agRes, snRes] = await Promise.all([
        fetch('/api/sentinel/agents'),
        fetch('/api/sentinel/recovery/snapshots?limit=40'),
      ]);
      const agents = await agRes.json();
      const snaps = await snRes.json();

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
                ${s.status !== 'rolled_back' ? `<button type="button" class="btn btn-xs btn-outline" data-sec-action="rollback-snap" data-id="${esc(s.snapshot_id)}">⏪ Restore</button>` : ''}
              </div>
            </div>
          `).join('');
        }
      }
    } catch (_) {}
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
    else if (p === 'incidents') await loadIncidentsPane();
  }

  window.loadSentinelDashboard = async function loadSentinelDashboard() {
    await refreshSentinelStatus();
    await loadActiveSubPane();
  };

  // ========================================================================
  // Action Handlers & Setup
  // ========================================================================
  async function toggleKillSwitch() {
    const isKill = String(sentinelState.status?.emergency?.mode || '').toLowerCase() === 'kill_switch';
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

    document.getElementById('btn-topbar-kill-switch')?.addEventListener('click', toggleKillSwitch);
    document.getElementById('btn-sentinel-kill-toggle')?.addEventListener('click', toggleKillSwitch);
    document.getElementById('btn-sentinel-refresh')?.addEventListener('click', () => window.loadSentinelDashboard());

    document.getElementById('btn-sentinel-contain')?.addEventListener('click', async () => {
      const res = await fetch('/api/sentinel/emergency/contain', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ reason: 'Operator containment via SENTINEL HUD', freeze_memory: true, lock_network: true }),
      });
      if (res.ok) {
        toast('🛡️ Containment mode enabled (tools suspended, memory frozen).', 'error');
        window.loadSentinelDashboard();
      }
    });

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

    document.getElementById('btn-modal-ap-approve')?.addEventListener('click', () => submitApprovalDecision(sentinelState.activeModalApprovalId, true));
    document.getElementById('btn-modal-ap-deny')?.addEventListener('click', () => submitApprovalDecision(sentinelState.activeModalApprovalId, false));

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
      if (act === 'approve') await submitApprovalDecision(id, true);
      else if (act === 'deny') await submitApprovalDecision(id, false);
      else if (act === 'revoke-lock') {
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
