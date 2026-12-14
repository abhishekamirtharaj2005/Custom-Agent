// ==========================================================================
// 11. Precision Rail Toggle & Global Ctrl+K Command Palette
// ==========================================================================

function setupSidebarRailToggle() {
  try {
    if (localStorage.getItem('hermclaw.sidebar.collapsed') === '1') {
      document.body.classList.add('sidebar-collapsed');
    }
  } catch (_) {}

  document.getElementById('btn-toggle-sidebar')?.addEventListener('click', () => {
    const collapsed = document.body.classList.toggle('sidebar-collapsed');
    try {
      localStorage.setItem('hermclaw.sidebar.collapsed', collapsed ? '1' : '0');
    } catch (_) {}
  });

  document.getElementById('topbar-websearch-pill')?.addEventListener('click', () => {
    switchTab('diagnostics');
    setTimeout(() => {
      document.getElementById('card-websearch-settings')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 80);
  });
}

function setupCommandPalette() {
  const overlay = document.getElementById('cmd-palette-overlay');
  const input = document.getElementById('cmd-palette-input');
  const listEl = document.getElementById('cmd-palette-list');
  if (!overlay || !input || !listEl) return;

  let activeIdx = 0;
  let currentItems = [];

  function buildItems(query) {
    const q = String(query || '').trim().toLowerCase();
    const entries = [
      { cat: 'TAB', title: 'Command Center', sub: 'Overview metrics & session history', run: () => switchTab('overview') },
      { cat: 'TAB', title: 'Agent Chat', sub: 'Interactive console & streaming tool calls', run: () => switchTab('chat') },
      { cat: 'TAB', title: 'Skills & Reflection', sub: 'Skills catalog & self-distillation', run: () => switchTab('skills') },
      { cat: 'TAB', title: 'Learning Graph', sub: 'Semantic concept graph canvas', run: () => switchTab('graph') },
      { cat: 'TAB', title: 'Memory & Identity', sub: 'MEMORY.md, USER.md, SOUL.md & vector search', run: () => switchTab('memory') },
      { cat: 'TAB', title: 'Tasks & Goals', sub: 'Kanban board, checklist & OKRs', run: () => switchTab('tasks') },
      { cat: 'TAB', title: 'Playbooks & Swarm', sub: 'Workflows, multi-agent swarm & worktrees', run: () => switchTab('workflows') },
      { cat: 'TAB', title: 'Tools Playground', sub: 'Inspect & execute 40+ tools', run: () => switchTab('tools') },
      { cat: 'TAB', title: 'Live Web & Apps', sub: 'HTML/JS/CSS sandbox previewer', run: () => switchTab('artifacts') },
      { cat: 'TAB', title: 'Clawbert & Awards', sub: 'Companion CRT & achievements', run: () => switchTab('pet') },
      { cat: 'TAB', title: 'SENTINEL Defense Gateway', sub: 'Security status, approvals, audit chain & emergency kill switch', run: () => switchTab('sentinel') },
      { cat: 'TAB', title: 'Doctor & Settings', sub: 'Diagnostics, AI engine & YAML config', run: () => switchTab('diagnostics') },
      {
        cat: 'SECURITY',
        title: 'SENTINEL: Verify Audit Hash Chain',
        sub: 'Run cryptographic tamper-evidence audit verification',
        run: () => { switchTab('sentinel'); document.getElementById('btn-sentinel-verify-chain')?.click(); },
      },
      {
        cat: 'SECURITY',
        title: 'SENTINEL: Toggle Approval Mode (ON / OFF)',
        sub: 'Switch interactive tool approvals between SMART (ON) and OFF',
        run: () => document.getElementById('topbar-approval-pill')?.click(),
      },
      {
        cat: 'SECURITY',
        title: 'SENTINEL: Toggle Emergency Kill Switch',
        sub: 'Suspend agent tool execution & isolate active processes',
        run: () => document.getElementById('btn-topbar-kill-switch')?.click(),
      },
      {
        cat: 'ACTION',
        title: 'Websearch Safety & Access Control',
        sub: `Current mode: ${websearchState.mode || 'on'}`,
        run: () => {
          switchTab('diagnostics');
          setTimeout(() => document.getElementById('card-websearch-settings')?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 80);
        },
      },
      {
        cat: 'ACTION',
        title: 'File Access Control (All / Selected / No Folders)',
        sub: `Current mode: ${fileAccessState.mode || 'all'}`,
        run: () => {
          switchTab('diagnostics');
          setTimeout(() => document.getElementById('card-fileaccess-settings')?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 80);
        },
      },
      { cat: 'ACTION', title: 'New Chat Session', sub: 'Start fresh conversation', run: () => document.getElementById('btn-quick-new-chat')?.click() },
      { cat: 'ACTION', title: 'Toggle Navigation Rail', sub: 'Collapse or expand studio sidebar', run: () => document.getElementById('btn-toggle-sidebar')?.click() },
      { cat: 'ACTION', title: 'Run Agent Reflection', sub: 'Distill durable facts & draft skills', run: () => document.getElementById('btn-global-reflect')?.click() },
      { cat: 'ACTION', title: 'Re-run Doctor Health Checks', sub: 'Run full subsystem diagnostics', run: () => { switchTab('diagnostics'); loadDiagnostics(); } },
    ];

    (state.tools || []).forEach(t => {
      entries.push({
        cat: 'TOOL',
        title: t.name,
        sub: (t.description || '').slice(0, 72),
        run: async () => {
          state.selectedTool = t;
          switchTab('tools');
          selectToolByName(t.name);
        },
      });
    });

    (state.sessions || []).slice(0, 12).forEach(s => {
      entries.push({
        cat: 'SESSION',
        title: s.title || s.id.slice(0, 8),
        sub: `Session ${s.id.slice(0, 8)} • ${s.channel || 'web'}`,
        run: async () => {
          switchTab('chat');
          await openSession(s.id);
        },
      });
    });

    if (!q) return entries.slice(0, 14);
    return entries.filter(item =>
      item.title.toLowerCase().includes(q) ||
      item.sub.toLowerCase().includes(q) ||
      item.cat.toLowerCase().includes(q)
    ).slice(0, 16);
  }

  function renderPalette() {
    currentItems = buildItems(input.value);
    if (activeIdx >= currentItems.length) activeIdx = 0;
    if (currentItems.length === 0) {
      listEl.innerHTML = '<div class="empty-state-card">No matching commands, tabs, sessions, or tools.</div>';
      return;
    }
    listEl.innerHTML = currentItems.map((item, idx) => `
      <button type="button" class="cmd-item-row ${idx === activeIdx ? 'active' : ''}" data-cmd-idx="${idx}">
        <div class="cmd-item-main">
          <span class="cmd-item-cat">${escapeHtml(item.cat)}</span>
          <span class="cmd-item-title">${escapeHtml(item.title)}</span>
        </div>
        <span class="cmd-item-sub">${escapeHtml(item.sub)}</span>
      </button>
    `).join('');
  }

  function openPalette() {
    overlay.classList.remove('hidden');
    input.value = '';
    activeIdx = 0;
    renderPalette();
    setTimeout(() => input.focus(), 20);
    if (!state.tools || state.tools.length === 0) {
      fetch('/api/tools')
        .then(r => r.ok ? r.json() : [])
        .then(tools => {
          if (Array.isArray(tools) && tools.length > 0) {
            state.tools = tools;
            if (!overlay.classList.contains('hidden')) renderPalette();
          }
        })
        .catch(() => {});
    }
  }

  function closePalette() {
    overlay.classList.add('hidden');
  }

  function executeItem(idx) {
    const item = currentItems[idx];
    if (!item) return;
    closePalette();
    Promise.resolve(item.run()).catch(() => {});
  }

  document.getElementById('btn-open-cmd-palette')?.addEventListener('click', openPalette);

  overlay.addEventListener('click', (e) => {
    if (e.target === overlay) closePalette();
  });

  listEl.addEventListener('click', (e) => {
    const row = e.target.closest('.cmd-item-row');
    if (!row) return;
    executeItem(Number(row.dataset.cmdIdx));
  });

  input.addEventListener('input', () => {
    activeIdx = 0;
    renderPalette();
  });

  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      closePalette();
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (currentItems.length > 0) {
        activeIdx = (activeIdx + 1) % currentItems.length;
        renderPalette();
      }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (currentItems.length > 0) {
        activeIdx = (activeIdx - 1 + currentItems.length) % currentItems.length;
        renderPalette();
      }
    } else if (e.key === 'Enter') {
      e.preventDefault();
      executeItem(activeIdx);
    }
  });

  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      if (overlay.classList.contains('hidden')) openPalette();
      else closePalette();
    }
  });
}

function setupDelegatedDashboardEvents() {
  document.addEventListener('click', (e) => {
    const el = e.target.closest('[data-action]');
    if (!el) return;
    const action = el.dataset.action;
    if (action === 'open-session') {
      openSession(el.dataset.sessionId);
    } else if (action === 'toggle-tool-output') {
      el.nextElementSibling?.classList.toggle('hidden');
    } else if (action === 'preview-artifact') {
      openArtifactPreview(el.dataset.previewPath);
    } else if (action === 'show-skill') {
      showSkillBody(el.dataset.skillName);
    } else if (action === 'delete-todo') {
      deleteTodo(el.dataset.todoId);
    } else if (action === 'bump-goal') {
      bumpGoalProgress(el.dataset.goalId, Number(el.dataset.goalProgress));
    } else if (action === 'delete-goal') {
      deleteGoal(el.dataset.goalId);
    } else if (action === 'select-tool') {
      selectToolByName(el.dataset.toolName);
    } else if (action === 'select-model-chip') {
      selectModelChip(el.dataset.modelId);
    } else if (action === 'delete-saved-model') {
      deleteSavedModel(el.dataset.provider, el.dataset.modelId);
    } else if (action === 'activate-saved-model') {
      activateSavedModel(el.dataset.modelId, el.dataset.provider);
    } else if (action === 'edit-saved-model') {
      editSavedModel(el.dataset.provider, el.dataset.modelId);
    } else if (action === 'run-playbook') {
      runDashboardPlaybook(el.dataset.playbook, el.dataset.dry === 'true', el.dataset.resumeId || '');
    } else if (action === 'delete-playbook') {
      deleteDashboardPlaybook(el.dataset.playbook);
    } else if (action === 'wt-diff') {
      inspectWorktreeDiff(el.dataset.taskId);
    } else if (action === 'wt-merge') {
      mergeDashboardWorktree(el.dataset.taskId);
    } else if (action === 'wt-discard') {
      discardDashboardWorktree(el.dataset.taskId);
    } else if (action === 'run-cron-job') {
      (async () => {
        const jid = el.dataset.jobId;
        if (!jid) return;
        showToast(`Running '${jid}' now...`, 'info');
        try {
          const res = await fetch(`/api/schedules/jobs/${encodeURIComponent(jid)}/run`, { method: 'POST' });
          const data = await res.json().catch(() => ({}));
          if (res.ok && data.ok) {
            showToast(`Automation '${jid}' completed in ${data.elapsed_s}s!`, 'success');
            await loadSchedulesStudio();
          } else {
            showToast(data.detail || 'Could not run automation', 'error');
          }
        } catch (_) {
          showToast('Network error running automation', 'error');
        }
      })();
    } else if (action === 'edit-cron-job') {
      const j = (window._schedJobs || []).find(x => x.id === el.dataset.jobId);
      if (j) {
        const idEl = document.getElementById('sched-job-id-input');
        const cronEl = document.getElementById('sched-cron-expr-input');
        const promptEl = document.getElementById('sched-job-prompt-input');
        if (idEl) idEl.value = j.id;
        if (cronEl) cronEl.value = j.cron;
        if (promptEl) promptEl.value = j.prompt;
        previewCronExpression();
      }
    } else if (action === 'delete-cron-job') {
      (async () => {
        const jid = el.dataset.jobId;
        if (!jid) return;
        const res = await fetch(`/api/schedules/jobs/${encodeURIComponent(jid)}`, { method: 'DELETE' });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.ok) {
          showToast(`Deleted scheduled automation '${jid}'`, 'success');
          renderSchedulesOverview(data);
        }
      })();
    } else if (action === 'timer-pause' || action === 'timer-resume' || action === 'timer-cancel') {
      (async () => {
        const tid = el.dataset.taskId;
        const op = action.replace('timer-', '');
        if (!tid) return;
        const res = await fetch(`/api/schedules/timers/${encodeURIComponent(tid)}/${op}`, { method: 'POST' });
        if (res.ok) {
          showToast(`Timer ${op}d.`, 'success');
          await loadSchedulesStudio();
        }
      })();
    } else if (action === 'dryrun-approve') {
      const idx = Number(el.dataset.dryrunIdx);
      const pTxt = (window._dryRunPrompts || [])[idx];
      if (pTxt && typeof window._dryRunSendFn === 'function') {
        el.disabled = true;
        window._dryRunSendFn(pTxt);
      }
    } else if (action === 'dryrun-edit') {
      const idx = Number(el.dataset.dryrunIdx);
      const pTxt = (window._dryRunPrompts || [])[idx];
      const box = document.getElementById('chat-input-textarea');
      if (box) {
        if (pTxt) box.value = pTxt;
        box.focus();
      }
    } else if (action === 'ch-save-connect') {
      (async () => {
        const cid = el.dataset.channelId;
        if (!cid) return;
        el.disabled = true;
        showToast(`Saving and connecting ${cid}...`, 'info');
        try {
          const payload = collectChannelFormPayload(cid, { enabled: true, connect: true });
          const res = await fetch(`/api/channels/${encodeURIComponent(cid)}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          const data = await res.json().catch(() => ({}));
          if (res.ok && data.ok) {
            const botName = data.channel?.meta?.bot_username ? ` (@${data.channel.meta.bot_username})` : '';
            showToast(`✅ ${data.channel?.name || cid}${botName} connected!`, 'success');
          } else {
            showToast(data.error || data.detail || `Could not connect ${cid}`, 'error');
          }
          if (Array.isArray(data.channels)) renderChannelsSettings(data.channels);
          else await loadChannelsSettings();
          loadRawConfig();
        } catch (_) {
          showToast(`Failed to connect ${cid}`, 'error');
        } finally {
          el.disabled = false;
        }
      })();
    } else if (action === 'ch-disconnect') {
      (async () => {
        const cid = el.dataset.channelId;
        if (!cid) return;
        const payload = collectChannelFormPayload(cid, { enabled: false, connect: false });
        const res = await fetch(`/api/channels/${encodeURIComponent(cid)}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        const data = await res.json().catch(() => ({}));
        showToast(`Disconnected ${cid}.`, 'info');
        if (Array.isArray(data.channels)) renderChannelsSettings(data.channels);
        else await loadChannelsSettings();
        loadRawConfig();
      })();
    } else if (action === 'ch-verify') {
      (async () => {
        const cid = el.dataset.channelId;
        if (!cid) return;
        const payload = collectChannelFormPayload(cid, { enabled: true, connect: false });
        const res = await fetch(`/api/channels/${encodeURIComponent(cid)}/verify`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload.secrets || {}),
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.ok) {
          showToast(data.bot_username ? `✅ Verified Telegram bot @${data.bot_username}!` : (data.message || 'Verified ✓'), 'success');
        } else {
          showToast(data.error || data.detail || 'Verification failed', 'error');
        }
      })();
    } else if (action === 'ch-install-wa') {
      (async () => {
        el.disabled = true;
        showToast('Installing WhatsApp sidecar dependencies (`npm install`)...', 'info');
        try {
          const res = await fetch('/api/channels/whatsapp/install-sidecar', { method: 'POST' });
          const data = await res.json().catch(() => ({}));
          if (res.ok && data.ok) {
            showToast('✅ WhatsApp sidecar installed! Click Save & Connect to get QR.', 'success');
            if (Array.isArray(data.channels)) renderChannelsSettings(data.channels);
          } else {
            showToast(data.detail || 'WhatsApp sidecar install failed', 'error');
          }
        } finally {
          el.disabled = false;
        }
      })();
    }
  });

  document.addEventListener('change', (e) => {
    const el = e.target.closest('[data-action="toggle-todo"]');
    if (el) {
      toggleTodo(el.dataset.todoId, Boolean(el.checked));
    }
  });

  document.getElementById('topbar-sentinel-pill')?.addEventListener('click', () => switchTab('sentinel'));
}
