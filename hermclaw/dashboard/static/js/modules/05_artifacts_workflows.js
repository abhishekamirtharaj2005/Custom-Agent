// ==========================================================================
// Modals & Global Helpers
// ==========================================================================
function setupModals() {
  document.querySelectorAll('[data-close]').forEach(btn => {
    btn.addEventListener('click', () => {
      document.getElementById(btn.dataset.close).classList.add('hidden');
    });
  });

  // Concept modal triggers
  document.getElementById('btn-modal-add-concept')?.addEventListener('click', () => {
    document.getElementById('modal-add-concept').classList.remove('hidden');
  });

  document.getElementById('btn-modal-add-rel')?.addEventListener('click', () => {
    document.getElementById('modal-add-rel').classList.remove('hidden');
  });

  // Submit Concept
  document.getElementById('btn-submit-concept')?.addEventListener('click', async () => {
    const name = document.getElementById('concept-name-input').value.trim();
    const category = document.getElementById('concept-cat-select').value;
    const desc = document.getElementById('concept-desc-input').value.trim();
    const conf = parseFloat(document.getElementById('concept-conf-input').value) || 0.8;
    if (!name) return;

    try {
      await fetch('/api/learning-graph/concept', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, category, description: desc, confidence: conf }),
      });
      document.getElementById('modal-add-concept').classList.add('hidden');
      document.getElementById('concept-name-input').value = '';
      showToast('Concept added to graph!', 'success');
      loadLearningGraph();
    } catch (err) {}
  });

  // Submit Relationship
  document.getElementById('btn-submit-rel')?.addEventListener('click', async () => {
    const sName = document.getElementById('rel-source-input').value.trim();
    const tName = document.getElementById('rel-target-input').value.trim();
    const relType = document.getElementById('rel-type-select').value;
    if (!sName || !tName) return;

    try {
      await fetch('/api/learning-graph/relationship', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source_name: sName, target_name: tName, relation_type: relType, strength: 0.8 }),
      });
      document.getElementById('modal-add-rel').classList.add('hidden');
      document.getElementById('rel-source-input').value = '';
      document.getElementById('rel-target-input').value = '';
      showToast('Nodes connected in graph!', 'success');
      loadLearningGraph();
    } catch (err) {}
  });
}

function setupGlobalActions() {
  document.getElementById('btn-refresh-overview')?.addEventListener('click', () => {
    showToast('Refreshing overview...', 'info');
    loadOverview();
  });
}

function escapeHtml(str) {
  if (!str) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#039;');
}

function capitalize(s) {
  if (!s) return '';
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function renderChatMediaHtml(mediaItems) {
  if (!Array.isArray(mediaItems) || mediaItems.length === 0) return '';
  const cards = mediaItems
    .filter(item => item && typeof item.preview_url === 'string' && item.preview_url.startsWith('/api/preview/'))
    .map(item => {
      const url = escapeHtml(item.preview_url);
      const name = escapeHtml(item.filename || item.name || 'screenshot.png');
      return `
        <a class="chat-media-card" href="${url}" target="_blank" rel="noopener" title="Open ${name} in new tab">
          <img class="chat-media-img" src="${url}" alt="${name}" loading="lazy" />
          <div class="chat-media-caption">📸 ${name}</div>
        </a>
      `;
    });
  return cards.length ? `<div class="chat-media-gallery">${cards.join('')}</div>` : '';
}

window.onExternalChatSessionUpdated = async (sessionId, _channel) => {
  if (state.isStreamingChat) return;
  try {
    const sRes = await fetch('/api/sessions');
    if (sRes.ok) {
      state.sessions = await sRes.json();
      if (state.currentTab === 'chat') {
        renderSessionsSidebar(document.getElementById('session-search-input')?.value || '');
      }
    }
    if (state.currentTab === 'chat' && state.activeSessionId && sessionId === state.activeSessionId) {
      const mRes = await fetch(`/api/sessions/${sessionId}`);
      if (mRes.ok) {
        const messages = await mRes.json();
        renderMessages(messages);
      }
    }
  } catch (_) {}
};

function formatMarkdown(text) {
  if (!text) return '';
  let out = escapeHtml(text);
  // Bold
  out = out.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');
  // Inline code
  out = out.replace(/`([^`]+)`/g, '<code class="font-mono">$1</code>');
  // Newlines to br
  out = out.replace(/\n/g, '<br>');
  return out;
}

function extractPreviewablePath(text, toolCalls) {
  if (toolCalls && toolCalls.length > 0) {
    for (const tc of toolCalls) {
      if (tc.name === 'file_write' || tc.name === 'file_read') {
        const p = tc.arguments?.path || tc.arguments?.target_file || tc.arguments?.file_path;
        if (p && (p.endsWith('.html') || p.endsWith('.htm') || p.endsWith('.svg') || p.endsWith('.md'))) {
          return p;
        }
      }
    }
  }
  if (!text) return null;
  const winMatch = text.match(/([a-zA-Z]:\\[^`\r\n\s"'<>]+?\.(?:html|htm|svg|md))/i) || 
                   text.match(/([a-zA-Z]:\/[^`\r\n\s"'<>]+?\.(?:html|htm|svg|md))/i);
  if (winMatch) return winMatch[1];
  const unixMatch = text.match(/(\/[^`\r\n\s"'<>]+?\.(?:html|htm|svg|md))/i);
  if (unixMatch) return unixMatch[1];
  return null;
}

// ==========================================================================
// 10. Live Web Apps & Artifacts Previewer
// ==========================================================================
function setupArtifactsHandlers() {
  const selectEl = document.getElementById('artifact-select');
  const btnRefresh = document.getElementById('btn-refresh-artifacts');
  const btnLoadManual = document.getElementById('btn-load-manual-path');
  const manualInput = document.getElementById('artifact-manual-path');
  const btnReload = document.getElementById('btn-reload-iframe');
  const btnPopout = document.getElementById('btn-open-new-tab');
  const btnCopyPath = document.getElementById('btn-copy-artifact-path');
  const btnCopyCode = document.getElementById('btn-copy-source-code');

  selectEl?.addEventListener('change', (e) => {
    const val = e.target.value;
    if (val) selectArtifactByPath(val);
  });

  btnRefresh?.addEventListener('click', async () => {
    showToast('Rescanning artifacts...', 'info');
    await loadArtifactsList();
  });

  btnLoadManual?.addEventListener('click', async () => {
    const path = manualInput?.value?.trim();
    if (!path) return;
    await resolveAndLoadArtifact(path);
  });

  manualInput?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      btnLoadManual?.click();
    }
  });

  // Viewport switchers
  document.querySelectorAll('#viewport-segmented-control .segment-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#viewport-segmented-control .segment-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      setArtifactViewport(btn.dataset.viewport);
    });
  });

  // Mode switcher (preview vs code)
  document.querySelectorAll('#mode-segmented-control .segment-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#mode-segmented-control .segment-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      setArtifactMode(btn.dataset.mode);
    });
  });

  btnReload?.addEventListener('click', () => {
    const iframe = document.getElementById('artifact-iframe');
    if (iframe && iframe.src) {
      iframe.src = iframe.src;
      showToast('Iframe reloaded', 'info');
    }
  });

  btnPopout?.addEventListener('click', () => {
    if (state.activeArtifact && state.activeArtifact.preview_url) {
      window.open(state.activeArtifact.preview_url, '_blank');
    } else {
      showToast('No active artifact selected', 'error');
    }
  });

  btnCopyPath?.addEventListener('click', () => {
    if (state.activeArtifact && state.activeArtifact.path) {
      navigator.clipboard.writeText(state.activeArtifact.path);
      showToast('Artifact path copied to clipboard!', 'success');
    }
  });

  btnCopyCode?.addEventListener('click', () => {
    const codeEl = document.getElementById('code-shell-content');
    if (codeEl && codeEl.textContent) {
      navigator.clipboard.writeText(codeEl.textContent);
      showToast('Source code copied to clipboard!', 'success');
    }
  });
}

async function loadArtifactsList() {
  try {
    const res = await fetch('/api/artifacts');
    if (!res.ok) return;
    state.artifacts = await res.json();

    const countBadge = document.getElementById('badge-artifacts-count');
    if (countBadge) countBadge.textContent = state.artifacts.length;

    renderArtifactsDropdown();

    if (!state.activeArtifact && state.artifacts.length > 0) {
      const firstHtml = state.artifacts.find(a => a.type === 'html') || state.artifacts[0];
      selectArtifact(firstHtml);
    } else if (state.activeArtifact) {
      const found = state.artifacts.find(a => a.path === state.activeArtifact.path);
      if (found) selectArtifact(found);
    } else {
      updateArtifactEmptyState(true);
    }
  } catch (err) {
    console.error('Failed to load artifacts:', err);
  }
}

function renderArtifactsDropdown() {
  const select = document.getElementById('artifact-select');
  if (!select) return;

  if (!state.artifacts || state.artifacts.length === 0) {
    select.innerHTML = '<option value="">No artifacts found</option>';
    return;
  }

  select.innerHTML = state.artifacts.map(a => `
    <option value="${escapeHtml(a.path)}" ${state.activeArtifact && state.activeArtifact.path === a.path ? 'selected' : ''}>
      ${a.is_web_app ? '🌐 ' : '📄 '}${escapeHtml(a.title || a.name)} (${escapeHtml(a.source || '')})
    </option>
  `).join('');
}

function selectArtifactByPath(path) {
  const art = state.artifacts.find(a => a.path === path);
  if (art) {
    selectArtifact(art);
  } else {
    resolveAndLoadArtifact(path);
  }
}

async function resolveAndLoadArtifact(path) {
  try {
    const res = await fetch('/api/artifacts/resolve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path }),
    });
    if (!res.ok) {
      const err = await res.json();
      showToast(`Cannot load artifact: ${err.detail || 'File not found'}`, 'error');
      return;
    }
    const art = await res.json();
    if (!state.artifacts.some(a => a.path === art.path)) {
      state.artifacts.unshift(art);
      renderArtifactsDropdown();
    }
    selectArtifact(art);
    showToast(`Loaded ${art.name}`, 'success');
  } catch (err) {
    showToast('Failed to resolve artifact path', 'error');
  }
}

function selectArtifact(art) {
  state.activeArtifact = art;
  updateArtifactEmptyState(false);

  const select = document.getElementById('artifact-select');
  if (select) select.value = art.path;

  const urlPill = document.getElementById('frame-url-display');
  if (urlPill) urlPill.textContent = art.path;

  const iframe = document.getElementById('artifact-iframe');
  if (iframe) {
    iframe.src = art.preview_url;
  }

  loadArtifactSourceCode(art.path, art.filename);
}

async function loadArtifactSourceCode(path, filename) {
  const nameEl = document.getElementById('code-shell-filename');
  const codeEl = document.getElementById('code-shell-content');
  if (nameEl) nameEl.textContent = filename || path;
  if (codeEl) codeEl.textContent = 'Loading source code...';

  try {
    const res = await fetch(`/api/artifacts/content?path=${encodeURIComponent(path)}`);
    if (res.ok) {
      const data = await res.json();
      if (codeEl) codeEl.textContent = data.content;
    } else {
      if (codeEl) codeEl.textContent = '(Failed to read source code)';
    }
  } catch (err) {
    if (codeEl) codeEl.textContent = '(Error loading content)';
  }
}

function setArtifactViewport(vp) {
  state.artifactViewport = vp;
  const shell = document.getElementById('artifact-frame-shell');
  const badge = document.getElementById('frame-device-badge');
  if (!shell) return;

  shell.classList.remove('viewport-desktop', 'viewport-tablet', 'viewport-mobile');
  shell.classList.add(`viewport-${vp}`);

  const labels = {
    desktop: 'Desktop (100%)',
    tablet: 'Tablet (768px)',
    mobile: 'Mobile (375px)',
  };
  if (badge) badge.textContent = labels[vp] || vp;
}

function setArtifactMode(mode) {
  state.artifactMode = mode;
  const frameShell = document.getElementById('artifact-frame-shell');
  const codeShell = document.getElementById('artifact-code-shell');

  if (mode === 'preview') {
    frameShell?.classList.remove('hidden');
    codeShell?.classList.add('hidden');
  } else {
    frameShell?.classList.add('hidden');
    codeShell?.classList.remove('hidden');
    if (state.activeArtifact) {
      loadArtifactSourceCode(state.activeArtifact.path, state.activeArtifact.filename);
    }
  }
}

function updateArtifactEmptyState(empty) {
  const emptyHero = document.getElementById('artifact-empty-hero');
  const frameShell = document.getElementById('artifact-frame-shell');
  const codeShell = document.getElementById('artifact-code-shell');

  if (empty) {
    emptyHero?.classList.remove('hidden');
    frameShell?.classList.add('hidden');
    codeShell?.classList.add('hidden');
  } else {
    emptyHero?.classList.add('hidden');
    if (state.artifactMode === 'preview') {
      frameShell?.classList.remove('hidden');
    } else {
      codeShell?.classList.remove('hidden');
    }
  }
}

// Global helper to switch to live preview from chat
window.openArtifactPreview = function(filePath) {
  switchTab('artifacts');
  resolveAndLoadArtifact(filePath);
};

// ==========================================================================
// 11. Playbooks, Multi-Agent Swarm & Isolated Worktrees
// ==========================================================================

async function loadWorkflowsAndSwarm() {
  await Promise.all([loadPlaybooksData(), loadWorktreesData(), loadSchedulesStudio()]);
}

async function loadPlaybooksData() {
  const listEl = document.getElementById('playbooks-list-container');
  const runsEl = document.getElementById('playbook-runs-container');
  const tplSel = document.getElementById('playbook-template-select');
  const badgeEl = document.getElementById('badge-playbooks-count');
  if (!listEl) return;

  try {
    const res = await fetch('/api/playbooks');
    const data = await res.json();
    const playbooks = data.playbooks || [];
    const templates = data.templates || [];
    const runs = data.recent_runs || [];

    if (badgeEl) badgeEl.textContent = String(playbooks.length);

    if (tplSel && templates.length > 0) {
      const currentVal = tplSel.value;
      tplSel.innerHTML = `<option value="">Select starter template...</option>` + templates.map(
        (t) => `<option value="${escapeHtml(t.name)}">${escapeHtml(t.name)} — ${escapeHtml((t.description || '').slice(0, 50))}</option>`
      ).join('');
      if (currentVal) tplSel.value = currentVal;
    }

    if (playbooks.length === 0) {
      listEl.innerHTML = `<div class="empty-state-card">No saved playbooks yet. Instantiate a starter template above!</div>`;
    } else {
      listEl.innerHTML = playbooks.map((pb) => `
        <div class="workflow-item-card">
          <div>
            <div><strong>${escapeHtml(pb.name)}</strong> <span class="text-dim text-sm">(${(pb.steps || []).length} steps)</span></div>
            <div class="text-dim text-sm">${escapeHtml(pb.description || '(no description)')}</div>
          </div>
          <div class="workflow-item-actions">
            <button type="button" class="btn btn-xs btn-outline" data-action="run-playbook" data-playbook="${escapeHtml(pb.name)}" data-dry="true">Dry-Run</button>
            <button type="button" class="btn btn-xs btn-primary" data-action="run-playbook" data-playbook="${escapeHtml(pb.name)}" data-dry="false">Run</button>
            <button type="button" class="btn btn-xs btn-danger-ghost" data-action="delete-playbook" data-playbook="${escapeHtml(pb.name)}">Delete</button>
          </div>
        </div>
      `).join('');
    }

    if (runsEl) {
      if (runs.length === 0) {
        runsEl.innerHTML = `<div class="text-dim text-sm">No playbook runs recorded yet.</div>`;
      } else {
        runsEl.innerHTML = runs.slice(0, 8).map((r) => {
          const isOk = r.status === 'completed';
          const resumeBtn = !isOk
            ? `<button type="button" class="btn btn-xs btn-outline" data-action="run-playbook" data-playbook="${escapeHtml(r.playbook)}" data-dry="false" data-resume-id="${escapeHtml(r.run_id)}">Resume</button>`
            : '';
          return `
            <div class="workflow-item-card">
              <div>
                <span class="font-mono">${escapeHtml(r.run_id)}</span> • <strong>${escapeHtml(r.playbook)}</strong>
                <span class="${isOk ? 'tool-heal-badge' : 'tool-diagnosed-badge'}">${escapeHtml(r.status)}</span>
                <span class="text-dim text-sm">(${r.elapsed_s || 0}s)</span>
              </div>
              <div class="workflow-item-actions">${resumeBtn}</div>
            </div>
          `;
        }).join('');
      }
    }
  } catch (err) {
    listEl.innerHTML = `<div class="text-dim text-sm">Failed to load playbooks.</div>`;
  }
}

async function loadWorktreesData() {
  const container = document.getElementById('worktrees-list-container');
  if (!container) return;

  try {
    const res = await fetch('/api/worktrees');
    const data = await res.json();
    const worktrees = data.worktrees || [];
    const tasks = data.tasks || [];

    if (worktrees.length === 0 && tasks.length === 0) {
      container.innerHTML = `<div class="text-dim text-sm">No active isolated worktrees or delegated tasks yet.</div>`;
      return;
    }

    const wtHtml = worktrees.map((w) => `
      <div class="workflow-item-card">
        <div>
          <div>🌿 <strong class="font-mono">${escapeHtml(w.task_id)}</strong> • <code>${escapeHtml(w.branch_name)}</code></div>
          <div class="text-dim text-sm">Changed (${(w.changed_files || []).length}): ${escapeHtml((w.changed_files || []).join(', ') || 'clean')}</div>
        </div>
        <div class="workflow-item-actions">
          <button type="button" class="btn btn-xs btn-outline" data-action="wt-diff" data-task-id="${escapeHtml(w.task_id)}">Diff</button>
          <button type="button" class="btn btn-xs btn-primary" data-action="wt-merge" data-task-id="${escapeHtml(w.task_id)}">Merge</button>
          <button type="button" class="btn btn-xs btn-danger-ghost" data-action="wt-discard" data-task-id="${escapeHtml(w.task_id)}">Discard</button>
        </div>
      </div>
    `).join('');

    const wtIds = new Set(worktrees.map((w) => w.task_id));
    const extraTasksHtml = tasks.filter((t) => !wtIds.has(t.id)).slice(0, 6).map((t) => `
      <div class="workflow-item-card">
        <div>
          <div>🤖 <strong class="font-mono">${escapeHtml(t.id)}</strong> • <span class="text-sm">${escapeHtml(t.status)}</span></div>
          <div class="text-dim text-sm">${escapeHtml((t.prompt || '').slice(0, 90))}</div>
        </div>
      </div>
    `).join('');

    container.innerHTML = wtHtml + extraTasksHtml;
  } catch (_) {
    container.innerHTML = `<div class="text-dim text-sm">Unable to load worktree status.</div>`;
  }
}

function setupWorkflowsHandlers() {
  document.getElementById('btn-workflows-refresh')?.addEventListener('click', loadWorkflowsAndSwarm);

  document.getElementById('btn-playbook-add-template')?.addEventListener('click', async () => {
    const tplSel = document.getElementById('playbook-template-select');
    const tpl = tplSel?.value;
    if (!tpl) {
      showToast('Select a starter template first', 'info');
      return;
    }
    try {
      const res = await fetch('/api/playbooks', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ template: tpl }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || 'Failed to instantiate template', 'error');
        return;
      }
      showToast(`Created playbook '${tpl}'`, 'success');
      await loadPlaybooksData();
    } catch (_) {
      showToast('Failed to instantiate template', 'error');
    }
  });

  document.getElementById('btn-swarm-run')?.addEventListener('click', async () => {
    const btn = document.getElementById('btn-swarm-run');
    const outPanel = document.getElementById('swarm-output-panel');
    const mode = document.getElementById('swarm-mode-select')?.value || 'pipeline';
    const roles = document.getElementById('swarm-roles-input')?.value || '';
    const prompt = document.getElementById('swarm-prompt-input')?.value.trim() || '';
    const subtasksRaw = document.getElementById('swarm-subtasks-input')?.value || '';
    const subtasks = subtasksRaw.split('\n').map((s) => s.trim()).filter(Boolean);
    const isolate = Boolean(document.getElementById('swarm-isolate-worktree')?.checked);

    if (!prompt && subtasks.length === 0) {
      showToast('Enter an objective or subtasks to run Swarm', 'info');
      return;
    }

    if (btn) btn.disabled = true;
    if (outPanel) {
      outPanel.classList.remove('hidden');
      outPanel.textContent = 'Running multi-agent swarm...';
    }
    try {
      const res = await fetch('/api/swarm/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          mode,
          roles,
          prompt,
          subtasks: subtasks.length > 0 ? subtasks : undefined,
          isolate_worktree: isolate,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const msg = data.detail || 'Swarm execution failed';
        if (outPanel) outPanel.textContent = `Error: ${msg}`;
        showToast(msg, 'error');
        return;
      }
      if (outPanel) outPanel.textContent = data.output || JSON.stringify(data.metadata, null, 2);
      showToast('Swarm execution finished', 'success');
      await loadWorktreesData();
    } catch (_) {
      if (outPanel) outPanel.textContent = 'Network error running swarm.';
      showToast('Network error running swarm', 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  // Automations & Schedule Studio Handlers
  document.getElementById('btn-schedules-refresh')?.addEventListener('click', loadSchedulesStudio);

  document.getElementById('btn-hb-save')?.addEventListener('click', async () => {
    const payload = {
      enabled: Boolean(document.getElementById('hb-enabled-checkbox')?.checked),
      every: document.getElementById('hb-every-input')?.value?.trim() || '30m',
      show_alerts: Boolean(document.getElementById('hb-show-alerts-checkbox')?.checked),
      show_ok: Boolean(document.getElementById('hb-show-ok-checkbox')?.checked),
    };
    try {
      const res = await fetch('/api/schedules/heartbeat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.ok) {
        showToast('Automatic Check-In schedule updated!', 'success');
        renderSchedulesOverview(data);
      } else {
        showToast(data.detail || 'Invalid check-in interval', 'error');
      }
    } catch (_) {
      showToast('Failed to save heartbeat settings', 'error');
    }
  });

  document.getElementById('sched-template-select')?.addEventListener('change', (e) => {
    const val = e.target.value;
    const tpl = (window._schedTemplates || []).find(t => t.id === val);
    if (!tpl) return;
    const idEl = document.getElementById('sched-job-id-input');
    const cronEl = document.getElementById('sched-cron-expr-input');
    const promptEl = document.getElementById('sched-job-prompt-input');
    if (idEl) idEl.value = tpl.id;
    if (cronEl) cronEl.value = tpl.cron;
    if (promptEl) promptEl.value = tpl.prompt;
    previewCronExpression();
  });

  document.getElementById('sched-cron-preset-select')?.addEventListener('change', (e) => {
    if (!e.target.value) return;
    const cronEl = document.getElementById('sched-cron-expr-input');
    if (cronEl) {
      cronEl.value = e.target.value;
      previewCronExpression();
    }
  });

  document.getElementById('sched-cron-expr-input')?.addEventListener('input', previewCronExpression);

  document.getElementById('form-schedule-job')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const id = document.getElementById('sched-job-id-input')?.value?.trim() || '';
    const cron = document.getElementById('sched-cron-expr-input')?.value?.trim() || '';
    const promptText = document.getElementById('sched-job-prompt-input')?.value?.trim() || '';
    const pinWrap = document.getElementById('sched-pin-wrap');
    const pinInput = document.getElementById('sched-pin-input');
    const pin = pinInput?.value?.trim() || '';
    if (!cron || !promptText) {
      showToast('Please provide both a schedule expression and an instruction.', 'warning');
      return;
    }
    try {
      const res = await fetch('/api/schedules/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: id || undefined, cron, prompt: promptText, pin: pin || undefined }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.ok) {
        showToast('Scheduled automation saved! Authorized for unattended execution.', 'success');
        if (pinInput) pinInput.value = '';
        if (pinWrap) pinWrap.classList.add('hidden');
        renderSchedulesOverview(data);
      } else if (res.status === 403 && data.requires_pin) {
        if (pinWrap) pinWrap.classList.remove('hidden');
        if (pinInput) pinInput.focus();
        showToast(data.detail || 'Enter your Security PIN to authorize setup.', 'warning');
      } else {
        showToast(data.detail || 'Could not save automation', 'error');
      }
    } catch (_) {
      showToast('Network error saving schedule', 'error');
    }
  });
}

async function previewCronExpression() {
  const cronEl = document.getElementById('sched-cron-expr-input');
  const prevEl = document.getElementById('sched-cron-preview');
  if (!cronEl || !prevEl) return;
  const expr = cronEl.value.trim();
  if (!expr) {
    prevEl.textContent = 'Enter a 5-field cron schedule (minute hour day month weekday).';
    return;
  }
  try {
    const res = await fetch('/api/schedules/validate-cron', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cron: expr }),
    });
    const data = await res.json().catch(() => ({}));
    if (res.ok && data.valid) {
      const nextStr = (data.next_runs && data.next_runs[0]) ? ` • Next: ${data.next_runs[0]}` : '';
      prevEl.style.color = '#38bdf8';
      prevEl.textContent = `✓ ${data.description}${nextStr}`;
    } else {
      prevEl.style.color = '#f87171';
      prevEl.textContent = `✕ ${data.detail || 'Invalid cron expression'}`;
    }
  } catch (_) {}
}

async function loadSchedulesStudio() {
  try {
    const res = await fetch('/api/schedules');
    if (!res.ok) return;
    const data = await res.json();
    renderSchedulesOverview(data);
    previewCronExpression();
  } catch (_) {}
}

function renderSchedulesOverview(data) {
  const hb = data.heartbeat || {};
  const hbEn = document.getElementById('hb-enabled-checkbox');
  const hbEvery = document.getElementById('hb-every-input');
  const hbAl = document.getElementById('hb-show-alerts-checkbox');
  const hbOk = document.getElementById('hb-show-ok-checkbox');
  if (hbEn) hbEn.checked = hb.enabled !== false;
  if (hbEvery && hb.every) hbEvery.value = hb.every;
  if (hbAl) hbAl.checked = hb.show_alerts !== false;
  if (hbOk) hbOk.checked = Boolean(hb.show_ok);

  const templates = Array.isArray(data.templates) ? data.templates : [];
  window._schedTemplates = templates;
  const tplSel = document.getElementById('sched-template-select');
  if (tplSel && templates.length) {
    const cur = tplSel.value;
    tplSel.innerHTML = '<option value="">Load starter automation...</option>' + templates.map(
      t => `<option value="${escapeHtml(t.id)}">${escapeHtml(t.label)} (${escapeHtml(t.cron)})</option>`
    ).join('');
    if (cur) tplSel.value = cur;
  }

  const jobs = Array.isArray(data.jobs) ? data.jobs : [];
  window._schedJobs = jobs;
  const jobsEl = document.getElementById('sched-jobs-list');
  if (jobsEl) {
    if (!jobs.length) {
      jobsEl.innerHTML = '<div class="empty-state-card">No scheduled cron automations configured yet.</div>';
    } else {
      jobsEl.innerHTML = jobs.map(j => {
        const nextTxt = (j.next_runs && j.next_runs[0]) ? `Next: ${j.next_runs[0]}` : 'Paused / Invalid';
        return `
          <div class="workflow-item-card">
            <div>
              <div><strong>${escapeHtml(j.id)}</strong> <code class="text-sm">${escapeHtml(j.cron)}</code></div>
              <div class="text-dim text-sm">${escapeHtml(j.description || '')} &bull; ${escapeHtml(nextTxt)}</div>
              <div style="font-size:0.8rem; margin-top:0.25rem; color:rgba(255,255,255,0.8);">${escapeHtml((j.prompt || '').slice(0, 140))}</div>
            </div>
            <div class="workflow-item-actions">
              <button type="button" class="btn btn-xs btn-primary" data-action="run-cron-job" data-job-id="${escapeHtml(j.id)}">▶ Run Now</button>
              <button type="button" class="btn btn-xs btn-outline" data-action="edit-cron-job" data-job-id="${escapeHtml(j.id)}">Edit</button>
              <button type="button" class="btn btn-xs btn-danger-ghost" data-action="delete-cron-job" data-job-id="${escapeHtml(j.id)}">Delete</button>
            </div>
          </div>
        `;
      }).join('');
    }
  }

  const timers = Array.isArray(data.quick_timers) ? data.quick_timers : [];
  const timersEl = document.getElementById('sched-timers-list');
  if (timersEl) {
    const activeTimers = timers.filter(t => t.status === 'active' || t.status === 'paused');
    if (!activeTimers.length) {
      timersEl.innerHTML = '<div class="text-dim text-sm">No quick agent timers active.</div>';
    } else {
      timersEl.innerHTML = activeTimers.map(t => `
        <div class="workflow-item-card">
          <div>
            <div><strong>${escapeHtml(t.name || t.id)}</strong> <span class="badge">${escapeHtml(t.status)}</span></div>
            <div class="text-dim text-sm">${escapeHtml(t.schedule)} (${escapeHtml(t.task_type)}) &mdash; ${escapeHtml((t.prompt || '').slice(0, 90))}</div>
          </div>
          <div class="workflow-item-actions">
            ${t.status === 'active'
              ? `<button type="button" class="btn btn-xs btn-outline" data-action="timer-pause" data-task-id="${escapeHtml(t.id)}">Pause</button>`
              : `<button type="button" class="btn btn-xs btn-outline" data-action="timer-resume" data-task-id="${escapeHtml(t.id)}">Resume</button>`}
            <button type="button" class="btn btn-xs btn-danger-ghost" data-action="timer-cancel" data-task-id="${escapeHtml(t.id)}">Cancel</button>
          </div>
        </div>
      `).join('');
    }
  }

  const hist = Array.isArray(data.history) ? data.history : [];
  const histEl = document.getElementById('sched-history-list');
  if (histEl) {
    if (!hist.length) {
      histEl.innerHTML = '<div class="text-dim text-sm">No manual or scheduled runs recorded yet.</div>';
    } else {
      histEl.innerHTML = hist.slice(0, 5).map(h => `
        <div class="col-card" style="padding:0.6rem 0.75rem;">
          <div style="display:flex; justify-content:space-between; font-size:0.8rem;">
            <strong>${escapeHtml(h.job_id || 'job')}</strong>
            <span class="text-dim">${escapeHtml(String(h.elapsed_s ?? 0))}s</span>
          </div>
          <div style="font-size:0.8rem; color:rgba(255,255,255,0.78); margin-top:0.2rem;">${escapeHtml(h.preview || '')}</div>
        </div>
      `).join('');
    }
  }
}

window.runDashboardPlaybook = async function(name, dryRun, resumeRunId = null) {
  const outPanel = document.getElementById('swarm-output-panel');
  if (outPanel) {
    outPanel.classList.remove('hidden');
    outPanel.textContent = dryRun ? `Validating '${name}'...` : `Running playbook '${name}'...`;
  }
  try {
    const res = await fetch(`/api/playbooks/${encodeURIComponent(name)}/run`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dry_run: dryRun, resume_run_id: resumeRunId }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(data.detail || 'Playbook run failed', 'error');
      if (outPanel) outPanel.textContent = `Error: ${data.detail || 'Playbook run failed'}`;
      return;
    }
    if (outPanel) outPanel.textContent = JSON.stringify(data, null, 2);
    showToast(dryRun ? `Validated '${name}'` : `Playbook '${name}' ${data.status}`, data.status === 'failed' ? 'error' : 'success');
    await loadPlaybooksData();
  } catch (_) {
    showToast('Playbook request error', 'error');
  }
};

window.deleteDashboardPlaybook = async function(name) {
  try {
    const res = await fetch(`/api/playbooks/${encodeURIComponent(name)}`, { method: 'DELETE' });
    if (res.ok) {
      showToast(`Deleted '${name}'`, 'info');
      await loadPlaybooksData();
    }
  } catch (_) {}
};

window.inspectWorktreeDiff = async function(taskId) {
  const panel = document.getElementById('worktree-diff-panel');
  try {
    const res = await fetch(`/api/worktrees/${encodeURIComponent(taskId)}/diff`);
    const data = await res.json().catch(() => ({}));
    if (panel) {
      panel.classList.remove('hidden');
      panel.textContent = data.output || data.detail || '(no diff)';
    }
  } catch (_) {}
};

window.mergeDashboardWorktree = async function(taskId) {
  try {
    const res = await fetch(`/api/worktrees/${encodeURIComponent(taskId)}/merge`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(data.detail || 'Merge failed', 'error');
      return;
    }
    showToast(`Merged worktree ${taskId}`, 'success');
    await loadWorktreesData();
  } catch (_) {
    showToast('Worktree merge error', 'error');
  }
};

window.discardDashboardWorktree = async function(taskId) {
  try {
    const res = await fetch(`/api/worktrees/${encodeURIComponent(taskId)}`, { method: 'DELETE' });
    if (res.ok) {
      showToast(`Discarded worktree ${taskId}`, 'info');
      await loadWorktreesData();
    }
  } catch (_) {}
};

