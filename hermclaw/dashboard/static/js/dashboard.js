/**
 * HermClaw Web Dashboard — Client Application Logic
 * Implements reactive state, interactive Canvas concept graph,
 * live chat console, memory vault, Kanban board, Clawbert pet, and tools sandbox.
 */

// ==========================================================================
// Application State
// ==========================================================================
const state = {
  currentTab: 'overview',
  activeSessionId: null,
  activeMemTab: 'memory',
  overviewData: null,
  sessions: [],
  skills: [],
  tools: [],
  artifacts: [],
  activeArtifact: null,
  artifactViewport: 'desktop',
  artifactMode: 'preview',
  graphData: { nodes: [], edges: [] },
  selectedNode: null,
  selectedTool: null,
  petData: null,
  isStreamingChat: false,
};

// ==========================================================================
// Initialization & Navigation
// ==========================================================================
document.addEventListener('DOMContentLoaded', () => {
  setupNavigation();
  setupModals();
  setupGlobalActions();
  setupChatHandlers();
  setupArtifactsHandlers();
  setupMemoryHandlers();
  setupKanbanHandlers();
  setupWorkflowsHandlers();
  setupToolsHandlers();
  setupPetHandlers();
  setupDiagnosticsHandlers();
  setupGraphCanvas();
  setupSidebarRailToggle();
  setupCommandPalette();
  setupDelegatedDashboardEvents();

  // Load initial Command Center overview & background scans
  loadOverview();
  loadArtifactsList();

  // Background Telemetry Polling (every 6 seconds)
  pollSystemMetrics();
  setInterval(pollSystemMetrics, 6000);
});

function setupNavigation() {
  const navButtons = document.querySelectorAll('.nav-item');
  const viewTitles = {
    overview: { title: 'Command Center', subtitle: 'Autonomous operations overview & agent health' },
    chat: { title: 'Agent Interactive Console', subtitle: 'Live conversation & transparent tool execution' },
    skills: { title: 'Skills & Reflection', subtitle: 'Hand-authored & self-learning auto-skills registry' },
    graph: { title: 'Concept Learning Graph', subtitle: 'Interactive semantic concept relationships & confidence map' },
    memory: { title: 'Memory & Identity Vault', subtitle: 'Long-term curated memory, user models & personality directives' },
    tasks: { title: 'Tasks & Goals (OKRs)', subtitle: 'Multi-step project boards, quick todos & autonomous milestones' },
    workflows: { title: 'Playbooks, Swarm & Worktrees', subtitle: 'Reusable multi-step pipelines, parallel/debate swarms & git worktree isolation' },
    tools: { title: 'Tools Playground', subtitle: 'Catalog of 40+ agent tools and execution sandbox' },
    artifacts: { title: 'Live Web & Apps Previewer', subtitle: 'Sandboxed browser runtime & interactive code inspector for agent-generated artifacts' },
    pet: { title: 'Clawbert & Awards', subtitle: 'Gamified virtual companion & milestone trophy case' },
    sentinel: { title: 'SENTINEL Security Gateway', subtitle: 'Intent Lock, Trust DNA, behavioral risk & immutable audit' },
    diagnostics: { title: 'Doctor & Settings', subtitle: 'Health checks, telemetry and configuration management' },
  };

  navButtons.forEach(btn => {
    btn.addEventListener('click', () => {
      const targetTab = btn.dataset.tab;
      switchTab(targetTab);
    });
  });

  // Shortcut links from overview
  document.getElementById('btn-jump-chat')?.addEventListener('click', () => switchTab('chat'));
  document.getElementById('btn-jump-graph')?.addEventListener('click', () => switchTab('graph'));
}

function switchTab(tabId) {
  state.currentTab = tabId;

  // Update Nav
  document.querySelectorAll('.nav-item').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === tabId);
  });

  // Update View Header
  const titles = {
    overview: ['Command Center', 'Autonomous operations overview & agent health', 'SEC-01 // CORE'],
    chat: ['Agent Interactive Console', 'Live conversation & transparent tool execution', 'SEC-02 // CONSOLE'],
    skills: ['Skills & Reflection', 'Hand-authored & self-learning auto-skills registry', 'SEC-03 // MATRIX'],
    graph: ['Concept Learning Graph', 'Interactive semantic concept relationships & confidence map', 'SEC-04 // NEURAL'],
    memory: ['Memory & Identity Vault', 'Long-term curated memory, user models & personality directives', 'SEC-05 // VAULT'],
    tasks: ['Tasks & Goals (OKRs)', 'Multi-step project boards, quick todos & autonomous milestones', 'SEC-06 // OPS'],
    workflows: ['Playbooks, Swarm & Worktrees', 'Reusable multi-step pipelines, parallel/debate swarms & git worktree isolation', 'SEC-07 // SWARM'],
    tools: ['Tools Playground', 'Catalog of 40+ agent tools and execution sandbox', 'SEC-08 // ARSENAL'],
    artifacts: ['Live Web & Apps Previewer', 'Sandboxed browser runtime & interactive code inspector for agent-generated artifacts', 'SEC-09 // SANDBOX'],
    pet: ['Clawbert & Awards', 'Gamified virtual companion & milestone trophy case', 'SEC-10 // BIO-LINK'],
    diagnostics: ['Doctor & Settings', 'Health checks, telemetry and configuration management', 'SEC-11 // SYSSEC'],
    sentinel: ['SENTINEL Security Gateway', 'Intent Lock, Trust DNA, behavioral risk & immutable audit', 'SEC-12 // SENTINEL'],
  };

  const [t, sub, secCode] = titles[tabId] || ['Hermclaw Dashboard', '', 'SEC-00 // HUD'];
  document.getElementById('current-view-title').textContent = t;
  document.getElementById('current-view-subtitle').textContent = sub;
  const secEl = document.getElementById('hud-sector-code');
  if (secEl) secEl.textContent = secCode;

  // Update Panes
  document.querySelectorAll('.tab-pane').forEach(p => {
    p.classList.toggle('active', p.id === `pane-${tabId}`);
  });

  // Trigger lazy data loading per tab
  if (tabId === 'overview') loadOverview();
  else if (tabId === 'chat') {
    loadSessionsList();
    fetch('/api/models')
      .then(res => res.json())
      .then(models => populateModelDropdown(models))
      .catch(() => {});
  }
  else if (tabId === 'skills') loadSkills();
  else if (tabId === 'graph') loadLearningGraph();
  else if (tabId === 'memory') {
    if (state.activeMemTab === 'vault') loadVaultDocuments();
    else if (state.activeMemTab !== 'vector') loadMemoryFile(state.activeMemTab);
  }
  else if (tabId === 'tasks') { loadKanban(); loadTodos(); loadGoals(); }
  else if (tabId === 'workflows') { loadWorkflowsAndSwarm(); }
  else if (tabId === 'tools') loadToolsCatalog();
  else if (tabId === 'artifacts') loadArtifactsList();
  else if (tabId === 'pet') { loadPet(); loadAchievements(); }
  else if (tabId === 'sentinel') { if (typeof window.loadSentinelDashboard === 'function') window.loadSentinelDashboard(); }
  else if (tabId === 'diagnostics') { loadDiagnostics(); loadRawConfig(); loadEngineConfig(); loadSavedModels(); loadAutostartSettings(); loadWebsearchSettings(); loadFileAccessSettings(); loadChannelsSettings(); }
}

// Toast Notifications
function showToast(message, type = 'info') {
  const container = document.getElementById('toast-container');
  const toast = document.createElement('div');
  toast.className = `toast ${type}`;
  toast.textContent = message;
  container.appendChild(toast);
  setTimeout(() => {
    toast.style.opacity = '0';
    setTimeout(() => toast.remove(), 300);
  }, 3500);
}

// ==========================================================================
// 1. Overview & Command Center
// ==========================================================================
async function loadOverview() {
  try {
    const res = await fetch('/api/overview');
    const data = await res.json();
    state.overviewData = data;

    // Agent Meta
    document.getElementById('sidebar-agent-profile').textContent = `Profile: ${data.profile}`;
    document.getElementById('sidebar-model-badge').textContent = data.model.name;
    document.getElementById('overview-model-name').textContent = data.model.name;
    document.getElementById('overview-provider-name').textContent = data.model.provider;

    // Ollama Pill
    const pill = document.getElementById('ollama-status-pill');
    const dot = pill.querySelector('.pulse-indicator');
    const pillText = document.getElementById('ollama-status-text');
    if (data.model.ollama_online) {
      dot.className = 'pulse-indicator online';
      const localCount = Array.isArray(data.model.available_models)
        ? data.model.available_models.filter(m => (typeof m === 'object' ? m.type !== 'cloud' : true)).length
        : (data.model.available_models ? data.model.available_models.length : 0);
      pillText.textContent = `Ollama: ${localCount} Models`;
    } else {
      dot.className = 'pulse-indicator offline';
      pillText.textContent = 'Ollama: Offline';
    }

    // Populate model select in chat
    populateModelDropdown(data.model.available_models, data.model.name);
    const sidebarBadge = document.getElementById('sidebar-model-badge');
    if (sidebarBadge && data.model.name) {
      sidebarBadge.textContent = data.model.name;
    }
    const overviewModel = document.getElementById('overview-model-name');
    if (overviewModel && data.model.name) {
      overviewModel.textContent = data.model.name;
    }

    // Stats Grid
    document.getElementById('stat-total-sessions').textContent = data.stats.total_sessions;
    document.getElementById('badge-sessions-count').textContent = data.stats.total_sessions;
    document.getElementById('stat-total-skills').textContent = data.stats.total_skills;
    document.getElementById('badge-skills-count').textContent = data.stats.total_skills;
    document.getElementById('stat-auto-skills-sub').textContent = `${data.stats.auto_skills} auto-generated`;

    document.getElementById('stat-total-concepts').textContent = data.stats.total_concepts;
    document.getElementById('badge-concepts-count').textContent = data.stats.total_concepts;
    document.getElementById('stat-relationships-sub').textContent = `${data.stats.total_relationships} relationships`;

    document.getElementById('stat-active-goals').textContent = data.stats.active_goals;
    document.getElementById('stat-tasks-sub').textContent = `${data.stats.total_tasks} kanban tasks`;

    document.getElementById('overview-pet-summary').textContent = 
      `Clawbert (Level ${data.stats.pet_level}, ${capitalize(data.stats.pet_stage)})`;

    // System Telemetry
    updateTelemetryUI(data.system);

    // Recent Sessions Table
    loadOverviewSessions();

    // Mini Diagnostics
    loadOverviewDiagnostics();
  } catch (err) {
    console.error('Failed to load overview:', err);
  }
}

async function pollSystemMetrics() {
  try {
    const res = await fetch('/api/system');
    const data = await res.json();
    updateTelemetryUI(data);
  } catch (err) {}
}

function updateTelemetryUI(sys) {
  if (!sys) return;
  document.getElementById('quick-cpu-text').textContent = `${sys.cpu_percent}%`;
  document.getElementById('quick-cpu-bar').style.width = `${Math.min(100, sys.cpu_percent)}%`;

  document.getElementById('quick-ram-text').textContent = `${sys.ram_percent}%`;
  document.getElementById('quick-ram-bar').style.width = `${Math.min(100, sys.ram_percent)}%`;

  const gpuTextEl = document.getElementById('quick-gpu-text');
  const gpuBarEl = document.getElementById('quick-gpu-bar');
  const gpuSubEl = document.getElementById('quick-gpu-sub');
  const gpuMeterEl = document.getElementById('quick-gpu-meter');
  const overviewGpuEl = document.getElementById('overview-gpu-summary');

  if (sys.gpu_available && sys.gpu_percent !== null && sys.gpu_percent !== undefined) {
    const pct = Math.min(100, Math.max(0, Number(sys.gpu_percent) || 0));
    const vramStr = (sys.gpu_mem_used_mb !== null && sys.gpu_mem_total_mb)
      ? `${Math.round(sys.gpu_mem_used_mb)}/${Math.round(sys.gpu_mem_total_mb)} MB`
      : '';
    const tempStr = sys.gpu_temp_c !== null && sys.gpu_temp_c !== undefined ? `${Math.round(sys.gpu_temp_c)}°C` : '';
    const detailParts = [vramStr, tempStr].filter(Boolean);

    if (gpuTextEl) gpuTextEl.textContent = `${pct}%`;
    if (gpuBarEl) gpuBarEl.style.width = `${pct}%`;
    if (gpuSubEl) gpuSubEl.textContent = detailParts.join(' • ') || (sys.gpu_name || 'Active');
    if (gpuMeterEl) {
      gpuMeterEl.title = `${sys.gpu_name || 'GPU'}: ${pct}%${detailParts.length ? ' (' + detailParts.join(' • ') + ')' : ''}`;
    }
    if (overviewGpuEl) {
      overviewGpuEl.textContent = `${sys.gpu_name || 'GPU'} • ${pct}%${vramStr ? ` (${vramStr})` : ''}`;
    }
  } else if (sys.gpu_available === undefined) {
    if (gpuTextEl) gpuTextEl.textContent = '--';
    if (gpuBarEl) gpuBarEl.style.width = '0%';
    if (gpuSubEl) gpuSubEl.textContent = 'Restart hermclaw dashboard for GPU';
    if (gpuMeterEl) gpuMeterEl.title = 'Running server process predates GPU telemetry; restart hermclaw dashboard';
    if (overviewGpuEl) overviewGpuEl.textContent = 'Restart dashboard server';
  } else {
    if (gpuTextEl) gpuTextEl.textContent = 'N/A';
    if (gpuBarEl) gpuBarEl.style.width = '0%';
    if (gpuSubEl) gpuSubEl.textContent = 'No NVIDIA GPU detected';
    if (gpuMeterEl) gpuMeterEl.title = 'GPU Telemetry unavailable (nvidia-smi not detected)';
    if (overviewGpuEl) overviewGpuEl.textContent = 'Not detected';
  }
}

async function loadOverviewSessions() {
  try {
    const res = await fetch('/api/sessions?limit=6');
    const sessions = await res.json();
    const tbody = document.getElementById('overview-sessions-tbody');
    if (!sessions || sessions.length === 0) {
      tbody.innerHTML = '<tr><td colspan="6" class="text-center text-muted">No session history yet. Start your first conversation!</td></tr>';
      return;
    }
    tbody.innerHTML = sessions.map(s => `
      <tr>
        <td class="font-mono highlight-cyan">${s.id.slice(0, 8)}</td>
        <td><strong>${escapeHtml(s.title)}</strong></td>
        <td><span class="card-badge">${s.channel}</span></td>
        <td class="text-muted text-sm">${s.started_at || '—'}</td>
        <td class="font-mono">${s.total_tokens || 0}</td>
        <td>
          <button type="button" class="btn btn-xs btn-outline" data-action="open-session" data-session-id="${escapeHtml(s.id)}">Open</button>
        </td>
      </tr>
    `).join('');
  } catch (err) {}
}

async function loadOverviewDiagnostics() {
  try {
    const res = await fetch('/api/doctor');
    const data = await res.json();
    const list = document.getElementById('overview-diagnostics-list');
    list.innerHTML = data.checks.slice(0, 4).map(c => `
      <div class="diag-mini-item">
        <span>${escapeHtml(c.name)}</span>
        <span class="diag-mini-status ${c.passed ? 'pass' : 'fail'}">${c.passed ? 'PASS' : 'FAIL'}</span>
      </div>
    `).join('');
  } catch (err) {}
}

// ==========================================================================
// 2. Interactive Agent Chat
// ==========================================================================
async function loadSessionsList() {
  try {
    const res = await fetch('/api/sessions');
    state.sessions = await res.json();
    renderSessionsSidebar();

    // If no active session, auto-select first or create one
    if (!state.activeSessionId && state.sessions.length > 0) {
      openSession(state.sessions[0].id);
    } else if (state.sessions.length === 0) {
      document.getElementById('active-session-title').textContent = 'New Conversation';
      document.getElementById('active-session-id').textContent = 'No session';
    }
  } catch (err) {
    console.error('Error loading sessions:', err);
  }
}

function renderSessionsSidebar(filter = '') {
  const container = document.getElementById('chat-sessions-list');
  const filtered = filter 
    ? state.sessions.filter(s => s.title.toLowerCase().includes(filter.toLowerCase()) || s.id.includes(filter))
    : state.sessions;

  if (filtered.length === 0) {
    container.innerHTML = '<div class="text-muted text-sm text-center" style="padding: 1rem;">No sessions found</div>';
    return;
  }

  container.innerHTML = filtered.map(s => `
    <div class="session-item ${s.id === state.activeSessionId ? 'active' : ''}" data-action="open-session" data-session-id="${escapeHtml(s.id)}">
      <div class="session-item-title">${escapeHtml(s.title)}</div>
      <div class="session-item-meta">${escapeHtml(s.channel && s.channel !== 'web-dashboard' ? `[${s.channel}] • ` : '')}${escapeHtml(s.id.slice(0, 8))} • ${escapeHtml(s.started_at ? s.started_at.slice(5, 16) : 'recently')}</div>
    </div>
  `).join('');
}

async function openSession(sessionId) {
  state.activeSessionId = sessionId;
  if (state.currentTab !== 'chat') switchTab('chat');

  renderSessionsSidebar();

  const sess = state.sessions.find(s => s.id === sessionId);
  document.getElementById('active-session-title').textContent = sess ? sess.title : `Session ${sessionId.slice(0, 8)}`;
  document.getElementById('active-session-id').textContent = sessionId.slice(0, 8);

  // Fetch messages
  const stream = document.getElementById('chat-messages-stream');
  stream.innerHTML = '<div class="text-center text-muted" style="padding: 2rem;">Loading conversation...</div>';

  try {
    const res = await fetch(`/api/sessions/${sessionId}`);
    const messages = await res.json();
    renderMessages(messages);
  } catch (err) {
    stream.innerHTML = '<div class="text-center text-muted">Failed to load messages.</div>';
  }
}

function renderMessages(messages) {
  const stream = document.getElementById('chat-messages-stream');
  if (!messages || messages.length === 0) {
    stream.innerHTML = `
      <div class="chat-welcome-card">
        <div class="welcome-icon">🦞</div>
        <h3>Session Ready</h3>
        <p>Send a message below to start interacting with Hermclaw.</p>
      </div>
    `;
    return;
  }

  stream.innerHTML = messages.map(m => {
    const isUser = m.role === 'user';
    let toolHtml = '';
    if (m.tool_calls && m.tool_calls.length > 0) {
      toolHtml = m.tool_calls.map(tc => {
        const isHealed = (tc.output && tc.output.includes('[Self-Healed')) || tc.self_healed;
        const isDiagnosed = (tc.output && tc.output.includes('[AUTONOMOUS SELF-HEALING DIAGNOSIS]')) || tc.diagnosed;
        const healBadge = isHealed ? '<span class="tool-heal-badge">✨ Auto-Healed</span>' : (isDiagnosed ? '<span class="tool-diagnosed-badge">🩹 Auto-Diagnosed</span>' : '');
        const cardClass = isHealed ? 'tool-step-card self-healed' : 'tool-step-card';
        return `
          <div class="${cardClass}">
            <div class="tool-step-header" data-action="toggle-tool-output">
              <span>⚙️ Executed tool: <strong>${escapeHtml(tc.name)}</strong>${healBadge}</span>
              <span>▼</span>
            </div>
            <div class="tool-step-output hidden">${escapeHtml(tc.output || JSON.stringify(tc.arguments, null, 2))}</div>
          </div>
        `;
      }).join('');
    }

    const mediaHtml = renderChatMediaHtml(m.media);
    let previewBtnHtml = '';
    const previewPath = extractPreviewablePath(m.content, m.tool_calls);
    if (previewPath) {
      const fileName = previewPath.split(/[/\\]/).pop();
      previewBtnHtml = `
        <div style="margin-top: 0.65rem;">
          <button type="button" class="btn-inline-preview" data-action="preview-artifact" data-preview-path="${escapeHtml(previewPath)}">
            <span>🌐 Live Preview App</span>
            <span style="opacity: 0.75; font-size: 0.75rem; margin-left: 4px;">(${escapeHtml(fileName)})</span>
            <span style="margin-left: 2px;">&rarr;</span>
          </button>
        </div>
      `;
    }

    return `
      <div class="chat-msg-row ${isUser ? 'user' : 'assistant'}">
        <div class="msg-avatar ${isUser ? 'user' : 'assistant'}">${isUser ? '👤' : '🦞'}</div>
        <div class="msg-bubble">
          ${toolHtml}
          <div>${formatMarkdown(m.content)}</div>
          ${mediaHtml}
          ${previewBtnHtml}
        </div>
      </div>
    `;
  }).join('');

  stream.scrollTop = stream.scrollHeight;
}

function setupChatHandlers() {
  // New session button
  document.getElementById('btn-new-session').addEventListener('click', async () => {
    const title = prompt('Session title (optional):', 'New Conversation');
    try {
      const res = await fetch('/api/sessions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: title || 'New Conversation' }),
      });
      const data = await res.json();
      await loadSessionsList();
      openSession(data.session_id);
    } catch (err) {
      showToast('Failed to create session', 'error');
    }
  });

  document.getElementById('btn-quick-new-chat')?.addEventListener('click', () => {
    document.getElementById('btn-new-session').click();
  });

  // Session search
  document.getElementById('session-search-input')?.addEventListener('input', (e) => {
    renderSessionsSidebar(e.target.value);
  });

  // Send message & voice controls
  const input = document.getElementById('chat-input-textarea');
  const btnSend = document.getElementById('btn-send-message');
  const btnMicPtt = document.getElementById('btn-mic-ptt');
  const btnMicLabel = document.getElementById('btn-mic-label');
  const btnAutoSpeak = document.getElementById('btn-voice-autospeak');
  const btnVoiceStop = document.getElementById('btn-voice-stop');

  let voiceAutoSpeak = false;
  let currentVoiceAudio = null;
  let currentVoiceAudioUrl = null;
  let serverVoiceCaps = { has_stt: false, has_tts: false };

  fetch('/api/voice/status')
    .then((r) => (r.ok ? r.json() : null))
    .then((caps) => {
      if (caps) serverVoiceCaps = caps;
    })
    .catch(() => {});

  const stopVoicePlayback = () => {
    if (currentVoiceAudio) {
      try {
        currentVoiceAudio.pause();
        currentVoiceAudio.currentTime = 0;
      } catch (_) {}
      currentVoiceAudio = null;
    }
    if (currentVoiceAudioUrl) {
      URL.revokeObjectURL(currentVoiceAudioUrl);
      currentVoiceAudioUrl = null;
    }
    if (window.speechSynthesis && typeof window.speechSynthesis.cancel === 'function') {
      try {
        window.speechSynthesis.cancel();
      } catch (_) {}
    }
    btnVoiceStop?.classList.add('hidden');
  };

  const speakAssistantText = async (rawText) => {
    const cleanText = String(rawText || '')
      .replace(/```[\s\S]*?```/g, ' code block omitted ')
      .replace(/[#*_`>[\]()]/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
    if (!cleanText) return;

    stopVoicePlayback();
    btnVoiceStop?.classList.remove('hidden');

    if (serverVoiceCaps.has_tts) {
      try {
        const res = await fetch('/api/voice/synthesize', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: cleanText.slice(0, 1500) }),
        });
        if (res.ok) {
          const blob = await res.blob();
          const url = URL.createObjectURL(blob);
          currentVoiceAudioUrl = url;
          const audio = new Audio(url);
          currentVoiceAudio = audio;
          const cleanup = () => {
            if (currentVoiceAudio === audio) {
              stopVoicePlayback();
            }
          };
          audio.addEventListener('ended', cleanup);
          audio.addEventListener('error', cleanup);
          await audio.play();
          return;
        }
      } catch (_) {}
    }

    if ('speechSynthesis' in window) {
      const utter = new SpeechSynthesisUtterance(cleanText.slice(0, 1500));
      utter.onend = () => btnVoiceStop?.classList.add('hidden');
      utter.onerror = () => btnVoiceStop?.classList.add('hidden');
      window.speechSynthesis.speak(utter);
    } else {
      btnVoiceStop?.classList.add('hidden');
    }
  };

  btnAutoSpeak?.addEventListener('click', () => {
    voiceAutoSpeak = !voiceAutoSpeak;
    btnAutoSpeak.textContent = voiceAutoSpeak ? '🔊 Auto-Speak: On' : '🔊 Auto-Speak: Off';
    btnAutoSpeak.classList.toggle('voice-active-badge', voiceAutoSpeak);
    if (!voiceAutoSpeak) stopVoicePlayback();
  });

  btnVoiceStop?.addEventListener('click', stopVoicePlayback);

  const sendMessage = async (overrideText = null, { clearInput = true } = {}) => {
    const text = (overrideText !== null ? String(overrideText) : input.value).trim();
    if (!text) return;

    if (text.toLowerCase().startsWith('/preview ')) {
      if (clearInput) input.value = text.slice(9).trim();
      await runDryRunPreview(text.slice(9).trim());
      return;
    }
    if (text.toLowerCase().startsWith('/council ')) {
      if (clearInput) input.value = text.slice(9).trim();
      await runChatCouncil(text.slice(9).trim());
      return;
    }

    if (!state.activeSessionId) {
      // Auto-create session
      const sRes = await fetch('/api/sessions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: text.slice(0, 30) }),
      });
      const sData = await sRes.json();
      state.activeSessionId = sData.session_id;
      await loadSessionsList();
    }

    // Append user bubble immediately
    const stream = document.getElementById('chat-messages-stream');
    const userRow = document.createElement('div');
    userRow.className = 'chat-msg-row user';
    userRow.innerHTML = `
      <div class="msg-avatar user">👤</div>
      <div class="msg-bubble">${escapeHtml(text)}</div>
    `;
    stream.appendChild(userRow);
    if (clearInput) input.value = '';
    stream.scrollTop = stream.scrollHeight;

    // Show Thinking Pill
    const pill = document.getElementById('agent-thinking-pill');
    pill.classList.remove('hidden');
    state.isStreamingChat = true;

    try {
      const modelSelectEl = document.getElementById('chat-model-select');
      const selectedOpt = modelSelectEl?.selectedOptions ? modelSelectEl.selectedOptions[0] : null;
      const selectedModel = selectedOpt?.value || modelSelectEl?.value;
      const selectedProvider = selectedOpt?.dataset?.provider;
      const res = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: state.activeSessionId,
          message: text,
          model: selectedModel || undefined,
          provider: selectedProvider || undefined,
        }),
      });
      if (!res.ok || !res.body) {
        const errData = await res.json().catch(() => ({}));
        showToast(errData.detail || 'Error from agent', 'error');
        const errRow = document.createElement('div');
        errRow.className = 'chat-msg-row assistant';
        errRow.innerHTML = `
          <div class="msg-avatar assistant">⚠️</div>
          <div class="msg-bubble" style="border-color: rgba(239, 68, 68, 0.4); background: rgba(239, 68, 68, 0.08);">
            <div style="color: #f87171; font-weight: 600; margin-bottom: 0.3rem;">Agent Error</div>
            <div style="color: #fca5a5; font-size: 0.9rem;">${escapeHtml(errData.detail || 'Error from agent')}</div>
          </div>
        `;
        stream.appendChild(errRow);
        stream.scrollTop = stream.scrollHeight;
        return;
      }

      const agentRow = document.createElement('div');
      agentRow.className = 'chat-msg-row assistant';
      const liveBubble = document.createElement('div');
      liveBubble.className = 'msg-bubble';
      liveBubble.innerHTML = `<div class="live-tools-container"></div><div class="live-text-container"></div>`;
      const liveToolsEl = liveBubble.querySelector('.live-tools-container');
      const liveTextEl = liveBubble.querySelector('.live-text-container');
      agentRow.innerHTML = `<div class="msg-avatar assistant">🦞</div>`;
      agentRow.appendChild(liveBubble);
      stream.appendChild(agentRow);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let sseBuffer = '';
      let streamedText = '';
      let data = null;
      const liveToolItems = [];

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        sseBuffer += decoder.decode(value, { stream: true });
        const events = sseBuffer.split('\n\n');
        sseBuffer = events.pop() || '';
        for (const ev of events) {
          for (const line of ev.split('\n')) {
            if (!line.startsWith('data:')) continue;
            const raw = line.slice(5).trim();
            if (!raw) continue;
            try {
              const msg = JSON.parse(raw);
              if (msg.type === 'tool_start' && liveToolsEl) {
                const card = document.createElement('div');
                card.className = 'tool-step-card';
                const modeBadge = msg.mode === 'read_parallel' ? '<span class="tool-parallel-badge">parallel</span>' : '';
                card.innerHTML = `
                  <div class="tool-step-header" data-action="toggle-tool-output">
                    <span>🛠️ <strong>${escapeHtml(msg.tool || 'tool')}</strong> <span class="tool-running-badge">Running...</span>${modeBadge}</span>
                    <span>▼</span>
                  </div>
                  <div class="tool-step-output hidden">${escapeHtml(JSON.stringify(msg.arguments || {}, null, 2))}</div>
                `;
                liveToolsEl.appendChild(card);
                liveToolItems.push({ id: msg.tool_call_id || '', tool: msg.tool || '', card, done: false });
                stream.scrollTop = stream.scrollHeight;
              } else if (msg.type === 'tool_end') {
                const match = liveToolItems.find(
                  (it) => !it.done && ((msg.tool_call_id && it.id === msg.tool_call_id) || it.tool === msg.tool)
                );
                if (match) {
                  match.done = true;
                  const statusText = msg.ok ? 'Done' : 'Error';
                  const cacheBadge = msg.cached ? '<span class="tool-cache-badge">⚡ Cached</span>' : '';
                  const modeBadge = msg.mode === 'read_parallel' ? '<span class="tool-parallel-badge">parallel</span>' : '';
                  const msText = msg.elapsed_ms != null ? ` • ${msg.elapsed_ms}ms` : '';
                  const hdr = match.card.querySelector('.tool-step-header');
                  const out = match.card.querySelector('.tool-step-output');
                  if (hdr) {
                    hdr.innerHTML = `
                      <span>🛠️ <strong>${escapeHtml(msg.tool || 'tool')}</strong> (${statusText}${msText})${cacheBadge}${modeBadge}</span>
                      <span>▼</span>
                    `;
                  }
                  if (out && msg.preview) {
                    out.textContent = msg.preview;
                  }
                }
              } else if (msg.type === 'chunk' && msg.content && liveTextEl) {
                streamedText += msg.content;
                liveTextEl.innerHTML = formatMarkdown(streamedText);
                stream.scrollTop = stream.scrollHeight;
              } else if (msg.type === 'done' && msg.data) {
                data = msg.data;
              }
            } catch (_) {
              // Ignore malformed partial SSE frame
            }
          }
        }
      }

      if (!data) {
        data = { text: streamedText, tools_executed: [], elapsed_seconds: 0, output_tokens: 0 };
      }

      // Render final enriched assistant bubble
      let toolsHtml = '';
      if (data.tools_executed && data.tools_executed.length > 0) {
        toolsHtml = data.tools_executed.map(te => {
          const isHealed = (te.output && te.output.includes('[Self-Healed')) || te.self_healed;
          const isDiagnosed = (te.output && te.output.includes('[AUTONOMOUS SELF-HEALING DIAGNOSIS]')) || te.diagnosed;
          const cacheBadge = te.cached ? '<span class="tool-cache-badge">⚡ Cached</span>' : '';
          const healBadge = isHealed ? '<span class="tool-heal-badge">✨ Auto-Healed</span>' : (isDiagnosed ? '<span class="tool-diagnosed-badge">🩹 Auto-Diagnosed</span>' : '');
          const cardClass = isHealed ? 'tool-step-card self-healed' : 'tool-step-card';
          return `
            <div class="${cardClass}">
              <div class="tool-step-header" data-action="toggle-tool-output">
                <span>🛠️ Tool: <strong>${escapeHtml(te.name)}</strong> (${te.output ? 'Done' : 'Executed'})${cacheBadge}${healBadge}</span>
                <span>▼</span>
              </div>
              <div class="tool-step-output hidden">${escapeHtml(te.output || JSON.stringify(te.arguments, null, 2))}</div>
            </div>
          `;
        }).join('');
      }

      let previewBtnHtml = '';
      const previewPath = extractPreviewablePath(data.text, data.tools_executed);
      if (previewPath) {
        const fileName = previewPath.split(/[/\\]/).pop();
        previewBtnHtml = `
          <div style="margin-top: 0.65rem;">
            <button type="button" class="btn-inline-preview" data-action="preview-artifact" data-preview-path="${escapeHtml(previewPath)}">
              <span>🌐 Live Preview App</span>
              <span style="opacity: 0.75; font-size: 0.75rem; margin-left: 4px;">(${escapeHtml(fileName)})</span>
              <span style="margin-left: 2px;">&rarr;</span>
            </button>
          </div>
        `;
        // Refresh artifacts list so newly created files appear in dropdown
        setTimeout(loadArtifactsList, 500);
      }

      const costPart = data.cost_usd > 0 ? ` • 💵 $${Number(data.cost_usd).toFixed(4)}` : '';
      const tierPart = data.routed_tier ? ` • 🧭 ${escapeHtml(data.routed_tier)}` : '';
      const liveMediaHtml = renderChatMediaHtml(data.media);
      liveBubble.innerHTML = `
        ${toolsHtml}
        <div>${formatMarkdown(data.text || '(empty response)')}</div>
        ${liveMediaHtml}
        ${previewBtnHtml}
        <div class="text-dim text-sm" style="margin-top: 0.4rem; font-family: var(--font-mono);">
          ⏱️ ${data.elapsed_seconds || 0}s • 🔢 ${data.output_tokens || 0} tokens${costPart}${tierPart}
        </div>
      `;
      stream.scrollTop = stream.scrollHeight;
      if (voiceAutoSpeak && data.text) {
        speakAssistantText(data.text);
      }
    } catch (err) {
      showToast('Error communicating with agent', 'error');
    } finally {
      state.isStreamingChat = false;
      pill.classList.add('hidden');
    }
  };

  window._dryRunSendFn = (promptText) => {
    stopVoicePlayback();
    return sendMessage(promptText, { clearInput: false });
  };

  const runDryRunPreview = async (explicitText = null) => {
    const raw = (explicitText !== null ? String(explicitText) : input.value).trim();
    if (!raw) {
      showToast('Type a task first to see a Dry-Run Preview.', 'info');
      return;
    }
    const stream = document.getElementById('chat-messages-stream');
    const pill = document.getElementById('agent-thinking-pill');
    const modelSelectEl = document.getElementById('chat-model-select');
    const selectedOpt = modelSelectEl?.selectedOptions ? modelSelectEl.selectedOptions[0] : null;
    const selectedModel = selectedOpt?.value || modelSelectEl?.value;
    const selectedProvider = selectedOpt?.dataset?.provider;

    pill.classList.remove('hidden');
    try {
      const res = await fetch('/api/chat/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message: raw,
          model: selectedModel || undefined,
          provider: selectedProvider || undefined,
          use_ai: true,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showToast(data.detail || 'Dry-run preview failed', 'error');
        return;
      }

      window._dryRunPrompts = window._dryRunPrompts || [];
      const promptIdx = window._dryRunPrompts.push(raw) - 1;
      const costInfo = data.cost_estimate || {};
      const costTxt = costInfo.is_free
        ? `$0.00 (Free / Local ${escapeHtml(costInfo.model || '')})`
        : `~$${Number(costInfo.min_usd || 0).toFixed(4)} – $${Number(costInfo.max_usd || 0).toFixed(4)} (${escapeHtml(costInfo.model || '')})`;
      const warns = [...(data.blocked_warnings || []), ...(data.approval_reasons || [])];
      const warnHtml = warns.length
        ? `<div style="margin:0.5rem 0; padding:0.5rem 0.65rem; border-radius:6px; background:rgba(245,158,11,0.12); border:1px solid rgba(245,158,11,0.35); font-size:0.82rem;">${warns.map(w => `<div>⚠️ ${escapeHtml(w)}</div>`).join('')}</div>`
        : '<div style="margin:0.4rem 0; font-size:0.82rem; color:#4ade80;">✓ No security blocks expected for this prompt.</div>';
      const stepsHtml = (data.steps || []).map((s, i) => `<div style="margin:0.2rem 0;">${i + 1}. ${escapeHtml(String(s))}</div>`).join('');
      const toolsHtml = (data.expected_tools || []).slice(0, 10).map(t => `<span class="badge">${escapeHtml(t)}</span>`).join(' ');

      const card = document.createElement('div');
      card.className = 'chat-msg-row assistant';
      card.innerHTML = `
        <div class="msg-avatar assistant">🔍</div>
        <div class="msg-bubble" style="border-color: rgba(56,189,248,0.45); background: rgba(15,23,42,0.85);">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.45rem;">
            <strong style="color:#38bdf8;">Dry-Run Task Preview (Zero Actions Executed)</strong>
            <span class="badge">${escapeHtml(String(data.approval_mode || 'smart').toUpperCase())} GATE</span>
          </div>
          <div style="font-size:0.82rem; margin-bottom:0.4rem;"><strong>Estimated Cost:</strong> ${costTxt}</div>
          ${warnHtml}
          <div style="font-size:0.82rem; font-weight:600; margin-top:0.45rem;">Planned Steps:</div>
          <div style="font-size:0.83rem; line-height:1.45; margin-bottom:0.55rem;">${stepsHtml}</div>
          <div style="margin-bottom:0.65rem; display:flex; gap:0.3rem; flex-wrap:wrap;">${toolsHtml}</div>
          <div style="display:flex; gap:0.5rem; flex-wrap:wrap;">
            <button type="button" class="btn btn-sm btn-primary" data-action="dryrun-approve" data-dryrun-idx="${promptIdx}">🚀 Approve &amp; Run Task</button>
            <button type="button" class="btn btn-sm btn-outline" data-action="dryrun-edit" data-dryrun-idx="${promptIdx}">✎ Edit Prompt</button>
          </div>
        </div>
      `;
      stream.appendChild(card);
      stream.scrollTop = stream.scrollHeight;
    } catch (_) {
      showToast('Failed to generate dry-run preview.', 'error');
    } finally {
      pill.classList.add('hidden');
    }
  };

  const runChatCouncil = async (explicitText = null) => {
    const raw = (explicitText !== null ? String(explicitText) : input.value).trim();
    if (!raw) {
      showToast('Type a question first for Multi-AI Council.', 'info');
      return;
    }
    const stream = document.getElementById('chat-messages-stream');
    const userRow = document.createElement('div');
    userRow.className = 'chat-msg-row user';
    userRow.innerHTML = `
      <div class="msg-avatar user">👤</div>
      <div class="msg-bubble"><span class="badge" style="margin-right:0.4rem;">🏛️ COUNCIL</span>${escapeHtml(raw)}</div>
    `;
    stream.appendChild(userRow);
    if (explicitText === null) input.value = '';
    stream.scrollTop = stream.scrollHeight;

    const pill = document.getElementById('agent-thinking-pill');
    pill.classList.remove('hidden');
    try {
      const res = await fetch('/api/chat/council', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message: raw,
          session_id: state.activeSessionId || undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showToast(data.detail || 'Multi-AI Council failed', 'error');
        return;
      }
      const opinions = Array.isArray(data.individual_responses) ? data.individual_responses : [];
      const opinionCards = opinions.map((op) => {
        const statusBadge = op.ok
          ? `<span class="badge ready">${escapeHtml(String(op.time_s || 0))}s ✓</span>`
          : `<span class="badge" style="border-color:#ef4444; color:#f87171;">Error</span>`;
        const bodyTxt = op.ok ? formatMarkdown(op.text || '') : escapeHtml(op.error || 'Failed');
        return `
          <details style="margin-top:0.45rem; padding:0.5rem 0.65rem; border-radius:6px; background:rgba(15,23,42,0.65); border:1px solid rgba(255,255,255,0.08);">
            <summary style="cursor:pointer; font-size:0.82rem; font-weight:600; display:flex; justify-content:space-between; align-items:center;">
              <span>🤖 ${escapeHtml(op.model || 'Model')}</span>
              ${statusBadge}
            </summary>
            <div style="margin-top:0.45rem; font-size:0.84rem; line-height:1.45;">${bodyTxt}</div>
          </details>
        `;
      }).join('');
      const usedBadges = (data.models_used || []).map((m) => `<span class="badge ready">${escapeHtml(m)}</span>`).join(' ');
      const row = document.createElement('div');
      row.className = 'chat-msg-row assistant';
      row.innerHTML = `
        <div class="msg-avatar assistant">🏛️</div>
        <div class="msg-bubble" style="border-color: rgba(168,85,247,0.45); background: rgba(30,27,75,0.42);">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.5rem; flex-wrap:wrap;">
            <strong style="color:#c084fc;">Council Consensus (${escapeHtml(String((data.models_used || []).length))} model(s) • ${escapeHtml(String(data.total_time_s || 0))}s)</strong>
            <div>${usedBadges}</div>
          </div>
          <div>${formatMarkdown(data.merged_response || '(no consensus)')}</div>
          ${opinions.length ? `<div style="margin-top:0.75rem; font-size:0.8rem; color:rgba(255,255,255,0.72); font-weight:600;">Individual Model Opinions (click to inspect disagreements &amp; nuances):</div>${opinionCards}` : ''}
        </div>
      `;
      stream.appendChild(row);
      stream.scrollTop = stream.scrollHeight;
    } catch (_) {
      showToast('Failed to run Multi-AI Council.', 'error');
    } finally {
      pill.classList.add('hidden');
    }
  };

  const encodeWavPcm16FromFloat32 = (chunks, sourceRate, targetRate = 16000) => {
    let totalLen = 0;
    for (const c of chunks) totalLen += c.length;
    const merged = new Float32Array(totalLen);
    let offset = 0;
    for (const c of chunks) {
      merged.set(c, offset);
      offset += c.length;
    }

    let resampled;
    if (sourceRate === targetRate) {
      resampled = merged;
    } else {
      const ratio = sourceRate / targetRate;
      const newLen = Math.max(1, Math.round(merged.length / ratio));
      resampled = new Float32Array(newLen);
      for (let i = 0; i < newLen; i++) {
        const start = Math.floor(i * ratio);
        const end = Math.min(merged.length, Math.floor((i + 1) * ratio));
        let sum = 0;
        let count = 0;
        for (let j = start; j < end; j++) {
          sum += merged[j];
          count += 1;
        }
        resampled[i] = count > 0 ? sum / count : merged[Math.min(start, merged.length - 1)] || 0;
      }
    }

    const pcmBytes = resampled.length * 2;
    const buffer = new ArrayBuffer(44 + pcmBytes);
    const view = new DataView(buffer);
    const writeStr = (pos, str) => {
      for (let i = 0; i < str.length; i++) view.setUint8(pos + i, str.charCodeAt(i));
    };
    writeStr(0, 'RIFF');
    view.setUint32(4, 36 + pcmBytes, true);
    writeStr(8, 'WAVE');
    writeStr(12, 'fmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, targetRate, true);
    view.setUint32(28, targetRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, 'data');
    view.setUint32(40, pcmBytes, true);

    for (let i = 0; i < resampled.length; i++) {
      const s = Math.max(-1, Math.min(1, resampled[i]));
      view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    }
    return new Blob([buffer], { type: 'audio/wav' });
  };

  let recordingState = null;

  const setMicUi = (recording, label = 'Talk') => {
    if (!btnMicPtt) return;
    btnMicPtt.classList.toggle('recording', recording);
    if (btnMicLabel) btnMicLabel.textContent = label;
  };

  const stopPttRecording = async () => {
    const rec = recordingState;
    if (!rec) return;
    recordingState = null;

    if (rec.mode === 'speech') {
      try {
        rec.recognition.stop();
      } catch (_) {}
      setMicUi(false, 'Talk');
      return;
    }

    try {
      rec.processor.disconnect();
      rec.source.disconnect();
      rec.silentGain.disconnect();
      rec.stream.getTracks().forEach((t) => t.stop());
      await rec.audioCtx.close();
    } catch (_) {}

    if (!rec.chunks.length) {
      setMicUi(false, 'Talk');
      return;
    }

    setMicUi(false, 'Working...');
    try {
      const wavBlob = encodeWavPcm16FromFloat32(rec.chunks, rec.sampleRate, 16000);
      const fd = new FormData();
      fd.append('file', wavBlob, 'ptt.wav');
      const res = await fetch('/api/voice/transcribe', { method: 'POST', body: fd });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showToast(data.detail || 'Speech transcription failed', 'error');
        return;
      }
      const text = (data.text || '').trim();
      if (!text) {
        showToast('No speech detected', 'info');
        return;
      }
      input.value = text;
      sendMessage();
    } catch (_) {
      showToast('Failed to transcribe audio', 'error');
    } finally {
      setMicUi(false, 'Talk');
    }
  };

  const startPttRecording = async () => {
    stopVoicePlayback();
    if (!serverVoiceCaps.has_stt) {
      const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (SpeechRec) {
        const recognition = new SpeechRec();
        recognition.lang = 'en-US';
        recognition.interimResults = false;
        recognition.maxAlternatives = 1;
        recognition.onresult = (event) => {
          const transcript = event.results?.[0]?.[0]?.transcript?.trim();
          if (transcript) {
            input.value = transcript;
            sendMessage();
          }
        };
        recognition.onerror = (event) => {
          showToast(`Speech recognition error: ${event.error}`, 'error');
          recordingState = null;
          setMicUi(false, 'Talk');
        };
        recognition.onend = () => {
          if (recordingState?.mode === 'speech') {
            recordingState = null;
            setMicUi(false, 'Talk');
          }
        };
        recordingState = { mode: 'speech', recognition };
        setMicUi(true, 'Listening');
        recognition.start();
        return;
      }
    }

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showToast('Microphone capture unavailable in this browser context', 'error');
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      });
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      const audioCtx = new AudioCtx();
      const source = audioCtx.createMediaStreamSource(stream);
      const processor = audioCtx.createScriptProcessor(4096, 1, 1);
      const silentGain = audioCtx.createGain();
      silentGain.gain.value = 0;

      const chunks = [];
      processor.onaudioprocess = (e) => {
        const ch = e.inputBuffer.getChannelData(0);
        chunks.push(new Float32Array(ch));
      };

      source.connect(processor);
      processor.connect(silentGain);
      silentGain.connect(audioCtx.destination);

      recordingState = {
        mode: 'pcm',
        stream,
        audioCtx,
        source,
        processor,
        silentGain,
        chunks,
        sampleRate: audioCtx.sampleRate || 16000,
      };
      setMicUi(true, 'Stop');
    } catch (err) {
      showToast('Microphone permission denied or unavailable', 'error');
      setMicUi(false, 'Talk');
    }
  };

  btnMicPtt?.addEventListener('click', () => {
    if (recordingState) {
      stopPttRecording();
    } else {
      startPttRecording();
    }
  });

  document.getElementById('btn-dry-run-preview')?.addEventListener('click', () => {
    stopVoicePlayback();
    runDryRunPreview();
  });

  document.getElementById('btn-chat-council')?.addEventListener('click', () => {
    stopVoicePlayback();
    runChatCouncil();
  });

  btnSend.addEventListener('click', () => {
    stopVoicePlayback();
    sendMessage();
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      stopVoicePlayback();
      sendMessage();
    }
  });

  // Slash commands chip clicks
  document.querySelectorAll('.slash-chip').forEach(chip => {
    chip.addEventListener('click', () => {
      input.value = chip.dataset.cmd + ' ';
      input.focus();
    });
  });

  // Welcome prompt chips
  document.querySelectorAll('.chip-shortcuts .chip').forEach(c => {
    c.addEventListener('click', () => {
      input.value = c.dataset.prompt;
      sendMessage();
    });
  });

  // Export session
  document.getElementById('btn-export-session')?.addEventListener('click', async () => {
    if (!state.activeSessionId) return;
    try {
      const res = await fetch(`/api/sessions/${state.activeSessionId}`);
      const msgs = await res.json();
      const blob = new Blob([JSON.stringify(msgs, null, 2)], { type: 'application/json' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `hermclaw_session_${state.activeSessionId.slice(0, 8)}.json`;
      a.click();
      showToast('Session exported to JSON', 'success');
    } catch (err) {
      showToast('Export failed', 'error');
    }
  });

  // Delete session
  document.getElementById('btn-delete-session')?.addEventListener('click', async () => {
    if (!state.activeSessionId) return;
    if (!confirm('Are you sure you want to delete this session?')) return;
    try {
      await fetch(`/api/sessions/${state.activeSessionId}`, { method: 'DELETE' });
      showToast('Session deleted', 'success');
      state.activeSessionId = null;
      await loadSessionsList();
    } catch (err) {
      showToast('Delete failed', 'error');
    }
  });

  // Switch model on dropdown change
  const modelSelect = document.getElementById('chat-model-select');
  modelSelect?.addEventListener('change', async () => {
    const newModel = modelSelect.value;
    if (!newModel) return;
    const selectedOpt = modelSelect.selectedOptions ? modelSelect.selectedOptions[0] : null;
    let provider = selectedOpt?.dataset?.provider;
    if (!provider) {
      const low = newModel.toLowerCase();
      if (low.startsWith('gemini')) provider = 'gemini';
      else if (low.startsWith('claude')) provider = 'anthropic';
      else if (low.startsWith('gpt-') || low.startsWith('o1') || low.startsWith('o3')) provider = 'openai';
      else if (low.startsWith('openrouter/')) provider = 'openrouter';
      else if (low.startsWith('deepseek')) provider = 'deepseek';
      else if (low.startsWith('nvidia/') || low.startsWith('meta/llama-') || low.includes('nemotron')) provider = 'nvidia';
    }

    try {
      const res = await fetch('/api/chat/switch-model', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model: newModel, provider }),
      });
      const data = await res.json();
      if (res.ok) {
        showToast(`Switched active model to ${newModel}`, 'success');
        const badge = document.getElementById('sidebar-model-badge');
        if (badge) badge.textContent = newModel;
        const ov = document.getElementById('overview-model-name');
        if (ov) ov.textContent = newModel;
      } else {
        showToast(`Model switch failed: ${data.detail || 'Error'}`, 'error');
        await loadOverview();
      }
    } catch (err) {
      showToast('Error switching model', 'error');
    }
  });
}


// ==========================================================================
// 3. Skills Registry & Self-Learning Reflection
// ==========================================================================
async function loadSkills() {
  try {
    const res = await fetch('/api/skills');
    state.skills = await res.json();

    const crystCount = state.skills.filter(s => s.crystallized).length;
    const autoCount = state.skills.filter(s => s.auto_generated && !s.crystallized).length;
    const handCount = state.skills.filter(s => !s.auto_generated && !s.crystallized).length;

    document.getElementById('skills-count-all').textContent = state.skills.length;
    const crystEl = document.getElementById('skills-count-cryst');
    if (crystEl) crystEl.textContent = crystCount;
    document.getElementById('skills-count-auto').textContent = autoCount;
    document.getElementById('skills-count-hand').textContent = handCount;

    renderSkillsGrid(state.skills);
  } catch (err) {
    console.error('Failed to load skills:', err);
  }
}

function renderSkillsGrid(skills) {
  const container = document.getElementById('skills-container-grid');
  if (!skills || skills.length === 0) {
    container.innerHTML = `
      <div class="empty-state-card" style="grid-column: 1 / -1; text-align: center; padding: 2rem;">
        <h4>No skills found in profile directory</h4>
        <p class="text-muted text-sm" style="margin-top: 0.5rem;">
          Run reflection to auto-distill skills from recent repetitive tasks, or add SKILL.md folders.
        </p>
      </div>
    `;
    return;
  }

  container.innerHTML = skills.map(s => {
    let badgeClass = 'badge-hand';
    let badgeText = '✍️ Hand-Authored';
    if (s.crystallized) {
      badgeClass = 'badge-cryst';
      badgeText = '🔮 Crystallized';
    } else if (s.auto_generated) {
      badgeClass = 'badge-auto';
      badgeText = '⚡ Auto-Generated';
    }
    return `
      <div class="skill-card ${s.crystallized ? 'skill-card-cryst' : ''}">
        <div class="skill-card-top">
          <span class="skill-name">${escapeHtml(s.name)}</span>
          <span class="${badgeClass}">
            ${badgeText}
          </span>
        </div>
        <p class="skill-desc">${escapeHtml(s.description || 'No description provided.')}</p>
        <div class="skill-actions">
          <button type="button" class="btn btn-xs btn-outline" data-action="show-skill" data-skill-name="${escapeHtml(s.name)}">View SKILL.md</button>
        </div>
      </div>
    `;
  }).join('');
}

// Filter Skills Tabs
document.querySelectorAll('#pane-skills .tab-subnav-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('#pane-skills .tab-subnav-btn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');

    const filter = btn.dataset.filter;
    if (filter === 'crystallized') {
      renderSkillsGrid(state.skills.filter(s => s.crystallized));
    } else if (filter === 'auto') {
      renderSkillsGrid(state.skills.filter(s => s.auto_generated && !s.crystallized));
    } else if (filter === 'hand') {
      renderSkillsGrid(state.skills.filter(s => !s.auto_generated && !s.crystallized));
    } else {
      renderSkillsGrid(state.skills);
    }
  });
});

function showSkillBody(name) {
  const skill = state.skills.find(s => s.name === name);
  if (!skill) return;
  alert(`SKILL.md for [${skill.name}]:\n\n${skill.body || skill.description}`);
}

// Validation & Reflection Trigger
document.getElementById('btn-validate-skills')?.addEventListener('click', async () => {
  try {
    const res = await fetch('/api/skills/validate', { method: 'POST' });
    const checks = await res.json();
    const allPassed = checks.every(c => c.passed);
    if (allPassed) {
      showToast(`All ${checks.length} skills passed schema validation!`, 'success');
    } else {
      const errCount = checks.filter(c => !c.passed).length;
      showToast(`${errCount} skill(s) failed validation!`, 'error');
    }
  } catch (err) {
    showToast('Validation failed', 'error');
  }
});

async function runReflection() {
  showToast('Running self-learning reflection...', 'info');
  const box = document.getElementById('reflection-results-box');
  box.classList.remove('hidden');

  try {
    const res = await fetch('/api/reflect', { method: 'POST' });
    const data = await res.json();

    document.getElementById('ref-sessions-count').textContent = data.sessions_reviewed;
    document.getElementById('ref-facts-count').textContent = data.facts_saved.length;
    document.getElementById('ref-user-facts-count').textContent = data.user_facts_saved.length;
    document.getElementById('ref-skills-count').textContent = data.draft_skills_created.length;

    const logBox = document.getElementById('ref-details-log');
    let logLines = [];
    if (data.facts_saved.length > 0) {
      logLines.push('<b>Learned Facts:</b>');
      data.facts_saved.forEach(f => logLines.push(`• ${escapeHtml(f)}`));
    }
    if (data.draft_skills_created.length > 0) {
      logLines.push('<b>New Auto-Skills Created:</b>');
      data.draft_skills_created.forEach(sk => logLines.push(`• ${escapeHtml(sk)}`));
    }
    logBox.innerHTML = logLines.length > 0 ? logLines.join('<br>') : '<span class="text-muted">No new facts or skills to distill in this turn.</span>';

    showToast('Reflection complete!', 'success');
    loadSkills();
    loadOverview();
  } catch (err) {
    showToast('Reflection failed: ' + err.message, 'error');
  }
}

document.getElementById('btn-trigger-reflect-tab')?.addEventListener('click', runReflection);
document.getElementById('btn-global-reflect')?.addEventListener('click', runReflection);
document.getElementById('btn-close-reflection-results')?.addEventListener('click', () => {
  document.getElementById('reflection-results-box').classList.add('hidden');
});

// ==========================================================================
// 4. Concept Learning Graph (Interactive HTML5 Canvas)
// ==========================================================================
let graphCtx = null;
let graphNodes = [];
let graphEdges = [];
let draggedNode = null;
let transform = { x: 0, y: 0, k: 1 };
let isPanning = false;
let startPan = { x: 0, y: 0 };

function setupGraphCanvas() {
  const canvas = document.getElementById('learning-graph-canvas');
  if (!canvas) return;
  graphCtx = canvas.getContext('2d');

  function resize() {
    canvas.width = canvas.parentElement.clientWidth;
    canvas.height = canvas.parentElement.clientHeight;
  }
  window.addEventListener('resize', resize);
  resize();

  // Mouse interaction for pan & drag
  canvas.addEventListener('mousedown', (e) => {
    const rect = canvas.getBoundingClientRect();
    const mx = (e.clientX - rect.left - transform.x) / transform.k;
    const my = (e.clientY - rect.top - transform.y) / transform.k;

    // Check hit on node
    for (let i = graphNodes.length - 1; i >= 0; i--) {
      const n = graphNodes[i];
      const dx = mx - n.x;
      const dy = my - n.y;
      if (Math.sqrt(dx * dx + dy * dy) <= (n.radius || 20)) {
        draggedNode = n;
        selectGraphNode(n);
        return;
      }
    }

    // Otherwise pan
    isPanning = true;
    startPan = { x: e.clientX - transform.x, y: e.clientY - transform.y };
  });

  window.addEventListener('mousemove', (e) => {
    if (draggedNode) {
      const rect = canvas.getBoundingClientRect();
      draggedNode.x = (e.clientX - rect.left - transform.x) / transform.k;
      draggedNode.y = (e.clientY - rect.top - transform.y) / transform.k;
      draggedNode.vx = 0;
      draggedNode.vy = 0;
    } else if (isPanning) {
      transform.x = e.clientX - startPan.x;
      transform.y = e.clientY - startPan.y;
    }
  });

  window.addEventListener('mouseup', () => {
    draggedNode = null;
    isPanning = false;
  });

  canvas.addEventListener('wheel', (e) => {
    e.preventDefault();
    const zoomFactor = e.deltaY < 0 ? 1.1 : 0.9;
    transform.k = Math.max(0.3, Math.min(3, transform.k * zoomFactor));
  });

  document.getElementById('btn-reset-graph')?.addEventListener('click', () => {
    transform = { x: canvas.width / 2, y: canvas.height / 2, k: 1 };
  });

  // Start physics animation loop
  requestAnimationFrame(graphAnimationLoop);
}

async function loadLearningGraph() {
  try {
    const res = await fetch('/api/learning-graph');
    const data = await res.json();
    state.graphData = data;

    const canvas = document.getElementById('learning-graph-canvas');
    const w = canvas.width || 800;
    const h = canvas.height || 500;

    transform = { x: w / 2, y: h / 2, k: 1 };

    // Initialize node coordinates in a circular spread
    const n = data.nodes.length;
    graphNodes = data.nodes.map((node, i) => {
      const angle = (i / (n || 1)) * 2 * Math.PI;
      const radius = 120 + Math.random() * 80;
      return {
        ...node,
        x: Math.cos(angle) * radius,
        y: Math.sin(angle) * radius,
        vx: 0,
        vy: 0,
        radius: 20 + Math.min(15, (node.usage_count || 1) * 2),
      };
    });

    graphEdges = data.edges;

    if (graphNodes.length > 0) {
      selectGraphNode(graphNodes[0]);
    }
  } catch (err) {
    console.error('Failed to load learning graph:', err);
  }
}

function selectGraphNode(node) {
  state.selectedNode = node;
  document.getElementById('inspector-concept-name').textContent = node.name;
  document.getElementById('inspector-concept-cat').textContent = node.category;
  document.getElementById('inspector-concept-desc').textContent = node.description || 'No description recorded.';
  document.getElementById('inspector-concept-conf').textContent = `${Math.round((node.confidence || 0.5) * 100)}%`;
  document.getElementById('inspector-conf-bar').style.width = `${Math.round((node.confidence || 0.5) * 100)}%`;
  document.getElementById('inspector-concept-usage').textContent = `${node.usage_count || 0} times`;

  // Find relationships
  const rels = graphEdges.filter(e => e.source_name === node.name.toLowerCase() || e.target_name === node.name.toLowerCase());
  const relsBox = document.getElementById('inspector-rels-container');
  if (rels.length === 0) {
    relsBox.innerHTML = '<span class="text-muted text-sm">No connected relationships yet.</span>';
  } else {
    relsBox.innerHTML = rels.map(r => `
      <div class="rel-tag-item">
        <span>${escapeHtml(r.source_name)} ➔ ${escapeHtml(r.target_name)}</span>
        <span class="highlight-cyan">[${r.relation_type}]</span>
      </div>
    `).join('');
  }
}

function graphAnimationLoop() {
  if (state.currentTab === 'graph' && graphCtx) {
    updateGraphPhysics();
    renderGraphCanvas();
  }
  requestAnimationFrame(graphAnimationLoop);
}

function updateGraphPhysics() {
  // Simple force-directed physics
  const repulsion = 800;
  const springLength = 140;
  const springK = 0.04;
  const damping = 0.85;

  // Repulsion between nodes
  for (let i = 0; i < graphNodes.length; i++) {
    for (let j = i + 1; j < graphNodes.length; j++) {
      const n1 = graphNodes[i];
      const n2 = graphNodes[j];
      const dx = n2.x - n1.x;
      const dy = n2.y - n1.y;
      const dist = Math.sqrt(dx * dx + dy * dy) || 1;
      if (dist < 300) {
        const force = repulsion / (dist * dist);
        const fx = (dx / dist) * force;
        const fy = (dy / dist) * force;
        n1.vx -= fx;
        n1.vy -= fy;
        n2.vx += fx;
        n2.vy += fy;
      }
    }
  }

  // Edge spring attraction
  graphEdges.forEach(e => {
    const s = graphNodes.find(n => n.name.toLowerCase() === e.source_name);
    const t = graphNodes.find(n => n.name.toLowerCase() === e.target_name);
    if (s && t) {
      const dx = t.x - s.x;
      const dy = t.y - s.y;
      const dist = Math.sqrt(dx * dx + dy * dy) || 1;
      const force = (dist - springLength) * springK;
      const fx = (dx / dist) * force;
      const fy = (dy / dist) * force;
      s.vx += fx;
      s.vy += fy;
      t.vx -= fx;
      t.vy -= fy;
    }
  });

  // Apply velocities
  graphNodes.forEach(n => {
    if (n !== draggedNode) {
      n.x += n.vx;
      n.y += n.vy;
      n.vx *= damping;
      n.vy *= damping;
    }
  });
}

function renderGraphCanvas() {
  const canvas = graphCtx.canvas;
  graphCtx.clearRect(0, 0, canvas.width, canvas.height);

  graphCtx.save();
  graphCtx.translate(transform.x, transform.y);
  graphCtx.scale(transform.k, transform.k);

  // Draw Edges
  graphEdges.forEach(e => {
    const s = graphNodes.find(n => n.name.toLowerCase() === e.source_name);
    const t = graphNodes.find(n => n.name.toLowerCase() === e.target_name);
    if (s && t) {
      graphCtx.beginPath();
      graphCtx.moveTo(s.x, s.y);
      graphCtx.lineTo(t.x, t.y);
      graphCtx.strokeStyle = 'rgba(255, 255, 255, 0.18)';
      graphCtx.lineWidth = 1.5;
      graphCtx.stroke();

      // Relation label at midpoint
      const mx = (s.x + t.x) / 2;
      const my = (s.y + t.y) / 2;
      graphCtx.fillStyle = '#64748b';
      graphCtx.font = '10px JetBrains Mono';
      graphCtx.textAlign = 'center';
      graphCtx.fillText(e.relation_type, mx, my - 4);
    }
  });

  // Draw Nodes
  const colors = {
    programming: '#00f0ff',
    tools: '#ff2a6d',
    devops: '#05ffa1',
    general: '#fcee0a',
  };

  graphNodes.forEach(n => {
    const col = colors[n.category] || colors.general;
    const isSelected = state.selectedNode && state.selectedNode.name === n.name;

    // Node Halo
    graphCtx.beginPath();
    graphCtx.arc(n.x, n.y, n.radius + (isSelected ? 7 : 3), 0, 2 * Math.PI);
    graphCtx.fillStyle = isSelected ? 'rgba(252, 238, 10, 0.28)' : 'rgba(0, 240, 255, 0.06)';
    graphCtx.fill();

    // Main Node Surface
    graphCtx.beginPath();
    graphCtx.arc(n.x, n.y, n.radius, 0, 2 * Math.PI);
    graphCtx.fillStyle = '#060912';
    graphCtx.fill();
    graphCtx.strokeStyle = isSelected ? '#fcee0a' : col;
    graphCtx.lineWidth = isSelected ? 3 : 2;
    graphCtx.stroke();

    // Node Name
    graphCtx.fillStyle = '#ffffff';
    graphCtx.font = 'bold 11px Rajdhani, Space Grotesk, sans-serif';
    graphCtx.textAlign = 'center';
    graphCtx.textBaseline = 'middle';
    graphCtx.fillText(n.name, n.x, n.y);
  });

  graphCtx.restore();
}

// ==========================================================================
// 5. Memory & Identity Vault
// ==========================================================================
function setupMemoryHandlers() {
  const tabs = document.querySelectorAll('#pane-memory .tab-subnav-btn');
  tabs.forEach(btn => {
    btn.addEventListener('click', () => {
      tabs.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      const memtab = btn.dataset.memtab;
      state.activeMemTab = memtab;

      if (memtab === 'vector') {
        document.getElementById('mem-editor-box').classList.add('hidden');
        document.getElementById('vector-search-box').classList.remove('hidden');
        document.getElementById('vault-files-box')?.classList.add('hidden');
      } else if (memtab === 'vault') {
        document.getElementById('mem-editor-box').classList.add('hidden');
        document.getElementById('vector-search-box').classList.add('hidden');
        document.getElementById('vault-files-box')?.classList.remove('hidden');
        loadVaultDocuments();
      } else {
        document.getElementById('mem-editor-box').classList.remove('hidden');
        document.getElementById('vector-search-box').classList.add('hidden');
        document.getElementById('vault-files-box')?.classList.add('hidden');
        loadMemoryFile(memtab);
      }
    });
  });

  // Save memory file
  document.getElementById('btn-save-memory-file')?.addEventListener('click', async () => {
    if (state.activeMemTab === 'vector' || state.activeMemTab === 'vault') return;
    const content = document.getElementById('memfile-textarea').value;
    try {
      const res = await fetch(`/api/memory/${state.activeMemTab}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content }),
      });
      const data = await res.json();
      if (data.saved) {
        showToast(`${state.activeMemTab.toUpperCase()}.md saved successfully!`, 'success');
      }
    } catch (err) {
      showToast('Failed to save file', 'error');
    }
  });

  // Vector memory search
  document.getElementById('btn-run-vector-search')?.addEventListener('click', async () => {
    const q = document.getElementById('vector-query-input').value.trim();
    if (!q) return;
    const list = document.getElementById('vector-results-list');
    list.innerHTML = '<div class="text-center text-muted">Searching vector memory...</div>';

    try {
      const res = await fetch(`/api/vector-memory/search?q=${encodeURIComponent(q)}`);
      const results = await res.json();
      if (!results || results.length === 0) {
        list.innerHTML = '<div class="empty-state-card text-center text-muted">No semantic matches found.</div>';
        return;
      }
      list.innerHTML = results.map(r => `
        <div class="col-card" style="padding: 0.85rem;">
          <div style="display: flex; justify-content: space-between; margin-bottom: 0.35rem;">
            <span class="highlight-cyan font-mono text-sm">Score: ${r.score.toFixed(3)}</span>
          </div>
          <p style="font-size: 0.85rem; line-height: 1.45;">${escapeHtml(r.content)}</p>
        </div>
      `).join('');
    } catch (err) {
      list.innerHTML = '<div class="empty-state-card text-center text-muted">Vector search error.</div>';
    }
  });

  // Private Knowledge Vault ("Ask My Files")
  document.getElementById('btn-vault-refresh')?.addEventListener('click', () => loadVaultDocuments());

  document.getElementById('btn-vault-upload')?.addEventListener('click', async () => {
    const input = document.getElementById('vault-file-input');
    const files = Array.from(input?.files || []);
    if (!files.length) {
      showToast('Select one or more PDF/text files first.', 'warning');
      return;
    }
    let uploaded = 0;
    for (const file of files) {
      const fd = new FormData();
      fd.append('file', file);
      try {
        const res = await fetch('/api/vault/upload', { method: 'POST', body: fd });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.ok) {
          uploaded += 1;
          const warns = data.document?.injection_warnings || [];
          if (warns.length) {
            showToast(`Indexed ${file.name} (${warns.length} suspicious instruction warning(s) flagged)`, 'warning');
          }
        } else {
          showToast(`Failed to add ${file.name}: ${data.detail || res.status}`, 'error');
        }
      } catch (err) {
        showToast(`Upload error for ${file.name}`, 'error');
      }
    }
    if (input) input.value = '';
    if (uploaded > 0) showToast(`Added ${uploaded} file(s) to Private Knowledge Vault!`, 'success');
    await loadVaultDocuments();
  });

  document.getElementById('btn-vault-import-folder')?.addEventListener('click', async () => {
    const folderInput = document.getElementById('vault-folder-input');
    const folderPath = folderInput?.value?.trim() || '';
    if (!folderPath) {
      showToast('Enter a folder path to scan.', 'warning');
      return;
    }
    try {
      const res = await fetch('/api/vault/import-folder', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ folder_path: folderPath }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.ok) {
        showToast(`Imported ${data.imported_count || 0} file(s) from folder!`, 'success');
        await loadVaultDocuments();
      } else {
        showToast(`Folder scan failed: ${data.detail || res.status}`, 'error');
      }
    } catch (_) {
      showToast('Folder scan request failed.', 'error');
    }
  });

  const runVaultAsk = async () => {
    const q = document.getElementById('vault-ask-input')?.value?.trim() || '';
    if (!q) return;
    const box = document.getElementById('vault-answer-box');
    if (box) {
      box.classList.remove('hidden');
      box.innerHTML = '<div class="text-muted">Searching your private files...</div>';
    }
    try {
      const res = await fetch('/api/vault/ask', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: q, limit: 5, use_ai: true }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (box) box.innerHTML = `<div class="text-muted">${escapeHtml(data.detail || 'Search failed')}</div>`;
        return;
      }
      const cites = Array.isArray(data.citations) ? data.citations : [];
      const citeHtml = cites.map((c, i) => {
        const pg = c.page ? ` • Page ${escapeHtml(String(c.page))}` : '';
        return `
          <div style="margin-top:0.5rem; padding:0.55rem 0.7rem; border-radius:6px; background:rgba(15,23,42,0.55); border:1px solid rgba(255,255,255,0.08);">
            <div style="font-size:0.78rem; color:#38bdf8; font-weight:600; margin-bottom:0.2rem;">
              [${i + 1}] ${escapeHtml(c.filename || 'Document')}${pg} (Match ${(Number(c.score || 0) * 100).toFixed(0)}%)
            </div>
            <div style="font-size:0.82rem; color:rgba(255,255,255,0.82); white-space:pre-wrap;">${escapeHtml(c.snippet || '')}</div>
          </div>
        `;
      }).join('');
      const modeBadge = data.mode === 'ai' ? 'AI Synthesized Answer' : 'Direct File Excerpts';
      if (box) {
        box.innerHTML = `
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:0.45rem;">
            <strong style="color:#e2e8f0;">Answer</strong>
            <span class="badge ready">${escapeHtml(modeBadge)}</span>
          </div>
          <div style="white-space:pre-wrap; line-height:1.5; font-size:0.88rem; margin-bottom:0.7rem;">${escapeHtml(data.answer || '')}</div>
          ${cites.length ? `<div style="font-size:0.8rem; color:rgba(255,255,255,0.7); font-weight:600;">Sources &amp; Citations:</div>${citeHtml}` : ''}
        `;
      }
    } catch (_) {
      if (box) box.innerHTML = '<div class="text-muted">Could not reach Private Knowledge Vault.</div>';
    }
  };

  document.getElementById('btn-vault-ask')?.addEventListener('click', runVaultAsk);
  document.getElementById('vault-ask-input')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      runVaultAsk();
    }
  });
}

async function loadVaultDocuments() {
  const list = document.getElementById('vault-docs-list');
  const countEl = document.getElementById('vault-docs-count');
  if (!list) return;
  try {
    const res = await fetch('/api/vault/documents');
    if (!res.ok) return;
    const data = await res.json();
    const docs = Array.isArray(data.documents) ? data.documents : [];
    if (countEl) countEl.textContent = String(docs.length);
    if (!docs.length) {
      list.innerHTML = '<div class="empty-state-card">No private files indexed yet. Upload a PDF or Markdown file above to start.</div>';
      return;
    }
    list.innerHTML = docs.map(d => {
      const kb = Math.max(1, Math.round((Number(d.size_bytes || 0)) / 1024));
      const pages = Number(d.page_count || 0) > 0 ? `${d.page_count} page(s) • ` : '';
      const warns = Array.isArray(d.injection_warnings) ? d.injection_warnings : [];
      const safetyBadge = warns.length
        ? `<span class="badge" style="border-color:#f59e0b; color:#fbbf24;">⚠️ ${warns.length} Prompt Warning(s)</span>`
        : '<span class="badge ready">Clean ✓</span>';
      return `
        <div class="col-card" style="padding:0.75rem 0.9rem; display:flex; justify-content:space-between; align-items:center; gap:0.75rem; flex-wrap:wrap;">
          <div>
            <div style="font-weight:600; font-size:0.9rem;">📄 ${escapeHtml(d.filename)}</div>
            <div style="font-size:0.78rem; color:rgba(255,255,255,0.68);">
              ${escapeHtml(pages)}${Number(d.chunk_count || 0)} searchable chunks &bull; ${kb} KB
            </div>
          </div>
          <div style="display:flex; align-items:center; gap:0.5rem;">
            ${safetyBadge}
            <button type="button" class="btn btn-sm btn-outline" data-vault-delete="${escapeHtml(d.doc_id)}">🗑 Delete</button>
          </div>
        </div>
      `;
    }).join('');
    list.querySelectorAll('[data-vault-delete]').forEach(btn => {
      btn.addEventListener('click', async () => {
        const docId = btn.dataset.vaultDelete;
        if (!docId) return;
        const delRes = await fetch(`/api/vault/documents/${encodeURIComponent(docId)}`, { method: 'DELETE' });
        if (delRes.ok) {
          showToast('Removed document from Knowledge Vault.', 'success');
          await loadVaultDocuments();
        } else {
          showToast('Failed to remove document.', 'error');
        }
      });
    });
  } catch (_) {}
}

async function loadMemoryFile(type) {
  const textarea = document.getElementById('memfile-textarea');
  const pathBadge = document.getElementById('active-memfile-path');
  pathBadge.textContent = `~/.hermclaw/profiles/default/${type.toUpperCase()}.md`;
  textarea.value = 'Loading file contents...';

  try {
    const res = await fetch(`/api/memory/${type}`);
    const data = await res.json();
    textarea.value = data.content || '';
  } catch (err) {
    textarea.value = 'Failed to load file contents.';
  }
}

// ==========================================================================
// 6. Tasks, Kanban & Autonomous Goals
// ==========================================================================
function setupKanbanHandlers() {
  document.getElementById('btn-modal-add-task')?.addEventListener('click', () => {
    document.getElementById('modal-add-task').classList.remove('hidden');
  });

  document.getElementById('btn-modal-add-goal')?.addEventListener('click', () => {
    document.getElementById('modal-add-goal').classList.remove('hidden');
  });

  // Submit task
  document.getElementById('btn-submit-task')?.addEventListener('click', async () => {
    const title = document.getElementById('task-title-input').value.trim();
    const desc = document.getElementById('task-desc-input').value.trim();
    const col = document.getElementById('task-column-select').value;
    const prio = document.getElementById('task-priority-select').value;
    if (!title) return;

    try {
      const kData = await (await fetch('/api/kanban')).json();
      const boardId = kData.current_board.id || kData.boards[0].id;

      await fetch('/api/kanban/tasks', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ board_id: boardId, column_name: col, title, description: desc, priority: prio }),
      });
      document.getElementById('modal-add-task').classList.add('hidden');
      document.getElementById('task-title-input').value = '';
      document.getElementById('task-desc-input').value = '';
      showToast('Task added!', 'success');
      loadKanban();
    } catch (err) {
      showToast('Error creating task', 'error');
    }
  });

  // Submit Goal
  document.getElementById('btn-submit-goal')?.addEventListener('click', async () => {
    const title = document.getElementById('goal-title-input').value.trim();
    const desc = document.getElementById('goal-desc-input').value.trim();
    const prio = document.getElementById('goal-priority-select').value;
    if (!title) return;

    try {
      await fetch('/api/goals', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title, description: desc, priority: prio }),
      });
      document.getElementById('modal-add-goal').classList.add('hidden');
      document.getElementById('goal-title-input').value = '';
      document.getElementById('goal-desc-input').value = '';
      showToast('Goal created!', 'success');
      loadGoals();
    } catch (err) {
      showToast('Error creating goal', 'error');
    }
  });

  // Quick Todo Add
  document.getElementById('btn-add-todo')?.addEventListener('click', async () => {
    const input = document.getElementById('new-todo-input');
    const text = input.value.trim();
    if (!text) return;
    try {
      await fetch('/api/todos', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text, priority: 'medium' }),
      });
      input.value = '';
      loadTodos();
    } catch (err) {}
  });
}

async function loadKanban() {
  try {
    const res = await fetch('/api/kanban');
    const data = await res.json();
    const board = data.current_board;
    if (!board || !board.columns) return;

    const colMap = {
      'Backlog': document.getElementById('col-list-backlog'),
      'In Progress': document.getElementById('col-list-progress'),
      'Review': document.getElementById('col-list-review'),
      'Done': document.getElementById('col-list-done'),
    };

    const countMap = {
      'Backlog': document.getElementById('count-col-backlog'),
      'In Progress': document.getElementById('count-col-progress'),
      'Review': document.getElementById('count-col-review'),
      'Done': document.getElementById('count-col-done'),
    };

    // Reset columns
    Object.values(colMap).forEach(el => { if (el) el.innerHTML = ''; });

    board.columns.forEach(col => {
      const target = colMap[col.name];
      const countEl = countMap[col.name];
      if (countEl) countEl.textContent = col.tasks.length;
      if (!target) return;

      target.innerHTML = col.tasks.map(t => `
        <div class="kanban-task-card" id="task-${t.id}">
          <div class="task-card-title">${escapeHtml(t.title)}</div>
          ${t.description ? `<div class="task-card-desc">${escapeHtml(t.description)}</div>` : ''}
          <div class="task-card-bottom">
            <span class="priority-pill priority-${t.priority}">${t.priority}</span>
            <select class="task-move-select" onchange="moveTask('${t.id}', this.value)">
              <option value="">Move ➔</option>
              <option value="Backlog">Backlog</option>
              <option value="In Progress">In Progress</option>
              <option value="Review">Review</option>
              <option value="Done">Done</option>
            </select>
          </div>
        </div>
      `).join('');
    });
  } catch (err) {
    console.error('Failed to load kanban:', err);
  }
}

async function moveTask(taskId, colName) {
  if (!colName) return;
  try {
    await fetch('/api/kanban/move', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ task_id: taskId, column_name: colName }),
    });
    loadKanban();
  } catch (err) {}
}

async function loadTodos() {
  try {
    const res = await fetch('/api/todos');
    const todos = await res.json();
    const container = document.getElementById('todos-container-list');
    const pending = todos.filter(t => !t.done).length;
    document.getElementById('todos-badge-count').textContent = `${pending} pending`;

    container.innerHTML = todos.map(t => `
      <div class="todo-item-row ${t.done ? 'done' : ''}">
        <input type="checkbox" ${t.done ? 'checked' : ''} data-action="toggle-todo" data-todo-id="${escapeHtml(t.id)}">
        <span style="flex: 1; font-size: 0.82rem;">${escapeHtml(t.text)}</span>
        <button type="button" class="btn-close-sm" data-action="delete-todo" data-todo-id="${escapeHtml(t.id)}">✕</button>
      </div>
    `).join('');
  } catch (err) {}
}

async function toggleTodo(id, done) {
  await fetch(`/api/todos/${id}/toggle`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ done }),
  });
  loadTodos();
}

async function deleteTodo(id) {
  await fetch(`/api/todos/${id}`, { method: 'DELETE' });
  loadTodos();
}

async function loadGoals() {
  try {
    const res = await fetch('/api/goals');
    const goals = await res.json();
    const container = document.getElementById('goals-container-list');
    if (!goals || goals.length === 0) {
      container.innerHTML = '<div class="text-muted text-sm text-center">No active goals. Add an autonomous OKR above!</div>';
      return;
    }

    container.innerHTML = goals.map(g => `
      <div class="goal-card-item">
        <div class="goal-top-row">
          <span class="goal-title">${escapeHtml(g.title)}</span>
          <span class="priority-pill priority-${g.priority}">${g.status}</span>
        </div>
        ${g.description ? `<p style="font-size: 0.78rem; color: var(--text-muted);">${escapeHtml(g.description)}</p>` : ''}
        <div style="display: flex; justify-content: space-between; font-size: 0.75rem; color: var(--text-muted);">
          <span>Progress:</span>
          <span class="highlight-cyan font-mono">${g.progress}%</span>
        </div>
        <div class="progress-bar-bg"><div class="progress-bar-fill cyan" style="width: ${g.progress}%;"></div></div>
        <div style="display: flex; justify-content: flex-end; gap: 0.5rem; margin-top: 0.35rem;">
          <button type="button" class="btn btn-xs btn-outline" data-action="bump-goal" data-goal-id="${escapeHtml(g.id)}" data-goal-progress="${Number(g.progress) + 25}">+25%</button>
          <button type="button" class="btn btn-xs btn-danger-ghost" data-action="delete-goal" data-goal-id="${escapeHtml(g.id)}">✕</button>
        </div>
      </div>
    `).join('');
  } catch (err) {}
}

async function bumpGoalProgress(goalId, newProg) {
  await fetch(`/api/goals/${goalId}/progress`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ progress: Math.min(100, newProg), log_entry: 'Updated via dashboard' }),
  });
  loadGoals();
}

async function deleteGoal(goalId) {
  await fetch(`/api/goals/${goalId}`, { method: 'DELETE' });
  loadGoals();
}

// ==========================================================================
// 7. Tools Directory & Playground
// ==========================================================================
async function loadToolsCatalog() {
  try {
    const res = await fetch('/api/tools');
    state.tools = await res.json();
    renderToolsGrid(state.tools);
    if (state.tools.length > 0 && !state.selectedTool) {
      selectToolPlayground(state.tools[0]);
    }
  } catch (err) {
    console.error('Failed to load tools:', err);
  }
}

function renderToolsGrid(tools) {
  const container = document.getElementById('tools-catalog-list');
  container.innerHTML = tools.map(t => `
    <div class="tool-info-card" data-action="select-tool" data-tool-name="${escapeHtml(t.name)}">
      <div class="tool-card-name">🛠️ ${escapeHtml(t.name)}</div>
      <p class="tool-card-desc">${escapeHtml(t.description || 'No description.')}</p>
    </div>
  `).join('');
}

function selectToolByName(name) {
  const tool = state.tools.find(t => t.name === name);
  if (tool) selectToolPlayground(tool);
}

function selectToolPlayground(tool) {
  state.selectedTool = tool;
  document.getElementById('play-tool-name').textContent = `🛠️ ${tool.name}`;
  document.getElementById('play-tool-desc').textContent = tool.description;

  // Build sample JSON args based on tool parameters schema
  const sample = {};
  if (tool.parameters && tool.parameters.properties) {
    Object.keys(tool.parameters.properties).forEach(k => {
      const p = tool.parameters.properties[k];
      sample[k] = p.default || (p.type === 'string' ? '' : p.type === 'boolean' ? false : 0);
    });
  }
  document.getElementById('tool-args-textarea').value = JSON.stringify(sample, null, 2);
  document.getElementById('tool-output-box').textContent = 'Awaiting execution...';
}

function setupToolsHandlers() {
  // Search tool
  document.getElementById('tool-search-input')?.addEventListener('input', (e) => {
    const q = e.target.value.toLowerCase();
    const filtered = state.tools.filter(t => t.name.toLowerCase().includes(q) || (t.description || '').toLowerCase().includes(q));
    renderToolsGrid(filtered);
  });

  // Run Tool Playground
  document.getElementById('btn-run-tool-playground')?.addEventListener('click', async () => {
    if (!state.selectedTool) return;
    const outBox = document.getElementById('tool-output-box');
    const elapsedEl = document.getElementById('tool-run-elapsed');
    outBox.textContent = 'Executing tool...';

    let args = {};
    try {
      args = JSON.parse(document.getElementById('tool-args-textarea').value);
    } catch (err) {
      outBox.textContent = 'Error: Invalid JSON arguments!';
      return;
    }

    try {
      const res = await fetch('/api/tools/execute', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ tool_name: state.selectedTool.name, arguments: args }),
      });
      const data = await res.json();
      elapsedEl.textContent = `Elapsed: ${data.elapsed_seconds || 0}s`;
      outBox.textContent = data.ok 
        ? (data.output || '(Execution returned empty success)')
        : `Execution Error: ${data.error}`;
    } catch (err) {
      outBox.textContent = 'Execution failed: ' + err.message;
    }
  });
}

// ==========================================================================
// 8. Virtual Pet (Clawbert) & Achievements
// ==========================================================================
async function loadPet() {
  try {
    const res = await fetch('/api/pet');
    const data = await res.json();
    state.petData = data;

    document.getElementById('pet-name').textContent = data.name || 'Clawbert';
    document.getElementById('pet-stage-badge').textContent = `${capitalize(data.stage || 'egg')} Stage`;
    document.getElementById('pet-mood-tag').textContent = `Mood: ${capitalize(data.mood || 'curious')} ${data.emote || ''}`;
    document.getElementById('pet-ascii-art').textContent = data.art || '';

    // Meters
    document.getElementById('pet-hunger-val').textContent = `${data.hunger || 0}%`;
    document.getElementById('pet-hunger-bar').style.width = `${data.hunger || 0}%`;

    document.getElementById('pet-energy-val').textContent = `${data.energy || 0}%`;
    document.getElementById('pet-energy-bar').style.width = `${data.energy || 0}%`;

    document.getElementById('pet-happy-val').textContent = `${data.happiness || 0}%`;
    document.getElementById('pet-happy-bar').style.width = `${data.happiness || 0}%`;

    document.getElementById('pet-level-val').textContent = `Lv. ${data.level || 1} (${data.experience || 0} XP)`;
    document.getElementById('pet-xp-bar').style.width = `${Math.min(100, (data.experience || 0) % 100)}%`;
  } catch (err) {
    console.error('Failed to load pet:', err);
  }
}

function setupPetHandlers() {
  document.querySelectorAll('.btn-pet-act').forEach(btn => {
    btn.addEventListener('click', async () => {
      const act = btn.dataset.action;
      try {
        const res = await fetch('/api/pet/action', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ action: act }),
        });
        const data = await res.json();
        const toastEl = document.getElementById('pet-action-toast');
        toastEl.textContent = `✨ ${data.name} responded to ${act}!`;
        setTimeout(() => toastEl.textContent = '', 4000);
        loadPet();
      } catch (err) {
        showToast('Pet action failed', 'error');
      }
    });
  });
}

async function loadAchievements() {
  try {
    const res = await fetch('/api/achievements');
    const list = await res.json();
    const container = document.getElementById('achievements-grid');
    const unlockedCount = list.filter(a => a.unlocked).length;
    document.getElementById('achievements-unlocked-badge').textContent = `${unlockedCount} / ${list.length} Unlocked`;

    container.innerHTML = list.map(a => `
      <div class="ach-badge-card ${a.unlocked ? 'unlocked' : ''}">
        <div class="ach-icon">${a.unlocked ? '🏆' : '🔒'}</div>
        <div>
          <div class="ach-name">${escapeHtml(a.name)}</div>
          <div class="ach-desc">${escapeHtml(a.description)}</div>
        </div>
      </div>
    `).join('');
  } catch (err) {}
}

// ==========================================================================
// 9. Doctor & System Settings
// ==========================================================================
async function loadDiagnostics() {
  try {
    const res = await fetch('/api/doctor');
    const data = await res.json();

    const badge = document.getElementById('doctor-overall-badge');
    badge.textContent = data.all_passed ? 'ALL PASSED' : 'ACTION REQUIRED';
    badge.className = `card-badge ${data.all_passed ? 'success' : 'danger'}`;

    const container = document.getElementById('doctor-checks-list');
    container.innerHTML = data.checks.map(c => `
      <div class="doctor-check-row">
        <div>
          <div class="doc-name">${c.name}</div>
          <div class="doc-detail">${escapeHtml(c.detail)}</div>
        </div>
        <span class="diag-mini-status ${c.passed ? 'pass' : 'fail'}">${c.passed ? 'PASS' : 'FAIL'}</span>
      </div>
    `).join('');

    // Fetch and render self-healing stats
    try {
      const shRes = await fetch('/api/self-healing/stats');
      if (shRes.ok) {
        const sh = await shRes.json();
        const healedEl = document.getElementById('sh-auto-healed');
        const diagEl = document.getElementById('sh-diagnoses');
        const rateEl = document.getElementById('sh-recovery-rate');
        if (healedEl) healedEl.textContent = sh.auto_healed ?? 0;
        if (diagEl) diagEl.textContent = sh.diagnoses_injected ?? 0;
        if (rateEl) rateEl.textContent = `${sh.recovery_rate_pct ?? 100}%`;
      }
    } catch (_) {}

    // Fetch and render token/cost/latency analytics
    try {
      const telRes = await fetch('/api/telemetry?days=30');
      if (telRes.ok) {
        const tel = await telRes.json();
        const turnsBadge = document.getElementById('tel-total-turns-badge');
        const costEl = document.getElementById('tel-total-cost');
        const tokEl = document.getElementById('tel-total-tokens');
        const latEl = document.getElementById('tel-avg-latency');
        const hitEl = document.getElementById('tel-cache-hit-rate');
        const modelsEl = document.getElementById('telemetry-models-list');

        if (turnsBadge) turnsBadge.textContent = `${tel.total_turns ?? 0} turns`;
        if (costEl) costEl.textContent = `$${Number(tel.total_cost_usd || 0).toFixed(4)}`;
        if (tokEl) tokEl.textContent = Number(tel.total_tokens || 0).toLocaleString();
        if (latEl) latEl.textContent = `${Math.round(tel.avg_latency_ms || 0)}ms`;
        if (hitEl) hitEl.textContent = `${tel.tool_cache_hit_rate ?? 0}%`;

        if (modelsEl) {
          const byModel = tel.by_model || [];
          if (byModel.length === 0) {
            modelsEl.innerHTML = `<div class="text-dim text-sm">No turn telemetry recorded yet.</div>`;
          } else {
            modelsEl.innerHTML = byModel.map((m) => `
              <div class="workflow-item-card">
                <div>
                  <strong class="font-mono">${escapeHtml(m.model)}</strong>
                  <span class="text-dim text-sm">(${escapeHtml(m.provider)}) • ${m.turns} turns</span>
                </div>
                <div class="text-dim text-sm font-mono">
                  ${Number(m.tokens || 0).toLocaleString()} tok • $${Number(m.cost_usd || 0).toFixed(4)} • ${Math.round(m.avg_latency_ms || 0)}ms
                </div>
              </div>
            `).join('');
          }
        }
      }
      const budRes = await fetch('/api/sentinel/budget');
      if (budRes.ok) {
        const bud = await budRes.json();
        const badgeEl = document.getElementById('tel-budget-badge');
        if (badgeEl) {
          const todaySpent = Number(bud.spend?.today_usd || 0).toFixed(4);
          const dailyCfg = bud.daily || {};
          badgeEl.textContent = dailyCfg.configured
            ? `Today: $${todaySpent} / $${Number(dailyCfg.limit_usd).toFixed(2)}`
            : `Today: $${todaySpent}`;
        }
      }
    } catch (_) {}

    // Fetch and render Semantic Auto-Router status
    try {
      const rtRes = await fetch('/api/routing');
      if (rtRes.ok) {
        const rt = await rtRes.json();
        const sel = document.getElementById('routing-mode-select');
        const sumEl = document.getElementById('routing-stats-summary');
        if (sel && rt.mode) sel.value = rt.mode;
        if (sumEl) {
          const c = rt.route_counts || {};
          sumEl.textContent = `Fast: ${c.fast || 0} • Balanced: ${c.balanced || 0} • Frontier: ${c.frontier || 0} • Escalations: ${rt.escalations || 0}`;
        }
      }
    } catch (_) {}
  } catch (err) {}
}

async function loadRawConfig() {
  try {
    const res = await fetch('/api/config');
    const data = await res.json();
    document.getElementById('config-yaml-textarea').value = data.raw_yaml || '';
  } catch (err) {}
}

// ==========================================================================
// 9. AI Engine Config & Saved Models Management
// ==========================================================================

const ENGINE_PROVIDERS = {
  openai: {
    id: 'openai',
    name: 'OpenAI (Default)',
    defaultModel: 'gpt-4o-mini',
    context: '128k context',
    models: ['gpt-4o-mini', 'gpt-4o', 'o3-mini', 'o1', 'gpt-4-turbo'],
    placeholder: 'sk-proj-...',
    envKey: 'OPENAI_API_KEY',
  },
  anthropic: {
    id: 'anthropic',
    name: 'Anthropic Claude',
    defaultModel: 'claude-3-7-sonnet-latest',
    context: '200k context',
    models: ['claude-3-7-sonnet-latest', 'claude-3-5-sonnet-latest', 'claude-3-5-haiku-latest', 'claude-sonnet-4-20250514'],
    placeholder: 'sk-ant-api03-...',
    envKey: 'ANTHROPIC_API_KEY',
  },
  gemini: {
    id: 'gemini',
    name: 'Google Gemini',
    defaultModel: 'gemini-3.8-flash',
    context: '1M context',
    models: ['gemini-3.8-flash', 'gemini-3.5-flash', 'gemini-3-flash-preview', 'gemini-2.5-pro', 'gemini-flash-latest'],
    placeholder: 'AIzaSy...',
    envKey: 'GEMINI_API_KEY',
  },
  groq: {
    id: 'groq',
    name: 'Groq',
    defaultModel: 'llama-3.3-70b-versatile',
    context: '128k context',
    models: ['llama-3.3-70b-versatile'],
    placeholder: 'gsk_...',
    envKey: 'GROQ_API_KEY',
  },
  deepseek: {
    id: 'deepseek',
    name: 'DeepSeek',
    defaultModel: 'deepseek-chat',
    context: '64k context',
    models: ['deepseek-chat', 'deepseek-reasoner'],
    placeholder: 'sk-...',
    envKey: 'DEEPSEEK_API_KEY',
  },
  openrouter: {
    id: 'openrouter',
    name: 'OpenRouter',
    defaultModel: 'openrouter/auto',
    context: '128k context',
    models: ['openrouter/auto'],
    placeholder: 'sk-or-v1-...',
    envKey: 'OPENROUTER_API_KEY',
  },
  nvidia: {
    id: 'nvidia',
    name: 'NVIDIA NIM',
    defaultModel: 'meta/llama-3.3-70b-instruct',
    context: '128k context',
    models: [
      'meta/llama-3.3-70b-instruct',
      'meta/llama-3.1-405b-instruct',
      'deepseek-ai/deepseek-r1',
      'deepseek-ai/deepseek-v3',
      'nvidia/llama-3.1-nemotron-70b-instruct',
      'mistralai/mistral-large-2-instruct',
      'qwen/qwen2.5-72b-instruct',
    ],
    placeholder: 'nvapi-...',
    envKey: 'NVIDIA_API_KEY',
  },
  ollama: {
    id: 'ollama',
    name: 'Ollama (Local)',
    defaultModel: 'gemma4:12b',
    context: 'Local service',
    models: ['gemma4:12b', 'llama3.1:8b', 'qwen2.5:14b', 'deepseek-r1:14b'],
    placeholder: 'Local service - no API key needed',
    envKey: '',
  },
};

let cachedKeysStatus = [];

async function loadEngineConfig() {
  try {
    const res = await fetch('/api/settings/keys');
    if (!res.ok) return;
    cachedKeysStatus = await res.json();
    updateEngineProviderUI(false);
  } catch (err) {
    console.error('Failed to load engine config:', err);
  }
}

function updateEngineProviderUI(resetModel = true) {
  const providerSelect = document.getElementById('engine-provider-select');
  if (!providerSelect) return;
  const provId = providerSelect.value || 'openai';
  const meta = ENGINE_PROVIDERS[provId] || ENGINE_PROVIDERS.openai;

  // 1. Model input & suggestions
  const modelInput = document.getElementById('engine-model-input');
  if (modelInput && (resetModel || !modelInput.value)) {
    modelInput.value = meta.defaultModel;
  }
  const contextBadge = document.getElementById('engine-model-context-badge');
  if (contextBadge) contextBadge.textContent = meta.context;

  // Datalist suggestions
  const datalist = document.getElementById('engine-model-suggestions');
  if (datalist) {
    datalist.innerHTML = meta.models.map(m => `<option value="${escapeHtml(m)}"></option>`).join('');
  }

  // Quick Chips
  const chipsContainer = document.getElementById('engine-model-chips');
  if (chipsContainer) {
    chipsContainer.innerHTML = meta.models.map(m => `
      <button type="button" class="engine-chip" data-action="select-model-chip" data-model-id="${escapeHtml(m)}">${escapeHtml(m)}</button>
    `).join('');
  }

  // 2. Key status & placeholder
  const keyStatusBadge = document.getElementById('engine-key-status-badge');
  const keyInput = document.getElementById('engine-key-input');
  const clearKeyBtn = document.getElementById('btn-engine-clear-key');

  if (provId === 'ollama') {
    if (keyStatusBadge) {
      keyStatusBadge.className = 'badge badge-ready';
      keyStatusBadge.textContent = 'Local Ollama Service';
    }
    if (keyInput) {
      keyInput.placeholder = 'Local service - no API key needed';
      keyInput.disabled = true;
    }
    if (clearKeyBtn) clearKeyBtn.style.display = 'none';
  } else {
    if (keyInput) keyInput.disabled = false;
    const provStatus = cachedKeysStatus.find(p => p.id === provId);
    if (provStatus && provStatus.configured) {
      if (keyStatusBadge) {
        keyStatusBadge.className = 'badge-configured';
        keyStatusBadge.textContent = `✓ Configured (${provStatus.preview})`;
      }
      if (keyInput) {
        keyInput.placeholder = `Configured (${provStatus.preview}) - enter new key to replace`;
      }
      if (clearKeyBtn) clearKeyBtn.style.display = 'inline-block';
    } else {
      if (keyStatusBadge) {
        keyStatusBadge.className = 'badge-not-set';
        keyStatusBadge.textContent = 'Not Set';
      }
      if (keyInput) {
        keyInput.placeholder = 'Leave empty to use host environment variables';
      }
      if (clearKeyBtn) clearKeyBtn.style.display = 'none';
    }
  }
}

function selectModelChip(modelName) {
  const modelInput = document.getElementById('engine-model-input');
  if (modelInput) {
    modelInput.value = modelName;
    modelInput.focus();
  }
}

async function saveEngineConfig() {
  const btn = document.getElementById('btn-save-engine-config');
  const toast = document.getElementById('engine-toast');
  const originalHtml = btn ? btn.innerHTML : 'Save Engine Config';

  const provider = document.getElementById('engine-provider-select')?.value || 'openai';
  const model_name = document.getElementById('engine-model-input')?.value?.trim() || '';
  const api_key = document.getElementById('engine-key-input')?.value?.trim() || undefined;
  const set_active = document.getElementById('engine-set-active-check')?.checked || false;

  if (!model_name) {
    showToast('Please enter a model name.', 'error');
    return;
  }

  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Saving...';
  }

  try {
    const res = await fetch('/api/engine/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider, model_name, api_key, set_active }),
    });
    const data = await res.json();
    if (res.ok) {
      showToast(`AI Engine configured: ${model_name} ready!`, 'success');
      if (toast) {
        toast.className = 'alert-banner success';
        toast.textContent = `✓ ${data.message || 'Saved successfully!'}`;
        toast.classList.remove('hidden');
        setTimeout(() => toast.classList.add('hidden'), 5000);
      }
      const keyInput = document.getElementById('engine-key-input');
      if (keyInput) keyInput.value = '';

      await loadEngineConfig();
      await loadSavedModels();
      await loadOverview();
      const modelsRes = await fetch('/api/models');
      if (modelsRes.ok) {
        const models = await modelsRes.json();
        populateModelDropdown(models);
      }
    } else {
      showToast(`Error: ${data.detail || 'Could not save engine config'}`, 'error');
      if (toast) {
        toast.className = 'alert-banner error';
        toast.textContent = `Error: ${data.detail || 'Unknown error'}`;
        toast.classList.remove('hidden');
      }
    }
  } catch (err) {
    showToast('Failed to connect to dashboard API', 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = originalHtml;
    }
  }
}

async function loadSavedModels() {
  const tbody = document.getElementById('saved-models-tbody');
  const countBadge = document.getElementById('saved-models-count-badge');
  if (!tbody) return;

  try {
    const res = await fetch('/api/engine/saved-models');
    if (!res.ok) return;
    const models = await res.json();

    if (countBadge) {
      countBadge.textContent = `${models.length} Models Available`;
    }

    if (models.length === 0) {
      tbody.innerHTML = `
        <tr>
          <td colspan="6" class="text-center text-muted" style="padding: 2rem;">
            No saved models found. Configure your first model above!
          </td>
        </tr>
      `;
      return;
    }

    tbody.innerHTML = models.map(m => {
      const activeBadge = m.is_active
        ? '<span class="badge-active-pill"><span class="pulse-indicator online" style="width:7px;height:7px;"></span>Active</span>'
        : '<span class="badge-ready">Ready</span>';

      const typePill = m.type === 'cloud'
        ? '<span class="type-pill cloud">Cloud</span>'
        : '<span class="type-pill local">Local</span>';

      const providerBadge = `<span class="provider-tag ${escapeHtml(m.provider)}">${escapeHtml(m.provider_name)}</span>`;

      const deleteBtn = m.can_delete
        ? `<button type="button" class="btn btn-xs btn-danger-ghost" title="Remove custom model" data-action="delete-saved-model" data-provider="${escapeHtml(m.provider)}" data-model-id="${escapeHtml(m.id)}">✕</button>`
        : '';

      const activateBtn = !m.is_active
        ? `<button type="button" class="btn btn-xs btn-primary" data-action="activate-saved-model" data-model-id="${escapeHtml(m.id)}" data-provider="${escapeHtml(m.provider)}">⚡ Use Now</button>`
        : `<button type="button" class="btn btn-xs btn-ghost" disabled>In Use</button>`;

      return `
        <tr>
          <td>${activeBadge}</td>
          <td>
            <div style="font-weight:600; font-family:'JetBrains Mono', monospace; font-size:0.9rem; color:#fff;">${escapeHtml(m.id)}</div>
            <div class="text-dim text-xs">${escapeHtml(m.name !== m.id ? m.name : m.context || '')}</div>
          </td>
          <td>${providerBadge}</td>
          <td>${typePill}</td>
          <td class="text-dim text-xs font-mono">${escapeHtml(m.key_preview)}</td>
          <td>
            <div class="saved-model-actions">
              <button type="button" class="btn btn-xs btn-outline" data-action="edit-saved-model" data-provider="${escapeHtml(m.provider)}" data-model-id="${escapeHtml(m.id)}">✏️ Edit</button>
              ${activateBtn}
              ${deleteBtn}
            </div>
          </td>
        </tr>
      `;
    }).join('');
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="text-center text-muted">Failed to load saved models.</td></tr>`;
  }
}

function editSavedModel(provider, modelName) {
  const providerSelect = document.getElementById('engine-provider-select');
  const modelInput = document.getElementById('engine-model-input');
  const card = document.getElementById('card-ai-engine-config');

  if (providerSelect) {
    providerSelect.value = provider;
    updateEngineProviderUI(false);
  }
  if (modelInput) {
    modelInput.value = modelName;
  }

  if (card) {
    card.scrollIntoView({ behavior: 'smooth', block: 'center' });
    card.classList.add('engine-edit-pulse');
    setTimeout(() => card.classList.remove('engine-edit-pulse'), 1500);
  }

  const keyInput = document.getElementById('engine-key-input');
  if (keyInput) keyInput.focus();

  showToast(`Loaded ${modelName} into AI Engine Config editor.`, 'info');
}

async function activateSavedModel(modelName, provider) {
  try {
    const res = await fetch('/api/chat/switch-model', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: modelName, provider: provider || undefined }),
    });
    const data = await res.json();
    if (res.ok) {
      showToast(`Switched active model to ${modelName}`, 'success');
      const badge = document.getElementById('sidebar-model-badge');
      if (badge) badge.textContent = modelName;
      const ov = document.getElementById('overview-model-name');
      if (ov) ov.textContent = modelName;
      await loadSavedModels();
    } else {
      showToast(`Failed to switch model: ${data.detail || 'Error'}`, 'error');
    }
  } catch (err) {
    showToast('Error switching model', 'error');
  }
}

async function deleteSavedModel(provider, modelName) {
  if (!confirm(`Remove custom model '${modelName}' from saved list?`)) return;
  try {
    const res = await fetch('/api/engine/delete-model', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider, model_name: modelName }),
    });
    const data = await res.json();
    if (res.ok) {
      showToast(`Removed model ${modelName}`, 'info');
      await loadSavedModels();
      const mRes = await fetch('/api/models');
      if (mRes.ok) populateModelDropdown(await mRes.json());
    } else {
      showToast(data.detail || 'Error removing model', 'error');
    }
  } catch (err) {
    showToast('Failed to remove model', 'error');
  }
}

async function clearStoredKey() {
  const provider = document.getElementById('engine-provider-select')?.value || 'openai';
  if (!confirm(`Clear stored API key for provider '${provider}'?`)) return;
  try {
    const res = await fetch('/api/engine/clear-key', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider }),
    });
    const data = await res.json();
    if (res.ok) {
      showToast(`Cleared API key for ${provider}`, 'success');
      await loadEngineConfig();
      await loadSavedModels();
      const mRes = await fetch('/api/models');
      if (mRes.ok) populateModelDropdown(await mRes.json());
    } else {
      showToast(data.detail || 'Error clearing key', 'error');
    }
  } catch (err) {
    showToast('Failed to clear key', 'error');
  }
}

window.editSavedModel = editSavedModel;
window.activateSavedModel = activateSavedModel;
window.deleteSavedModel = deleteSavedModel;
window.selectModelChip = selectModelChip;

function populateModelDropdown(models, currentModel) {
  const modelSelect = document.getElementById('chat-model-select');
  if (!modelSelect) return;

  if (!models || !Array.isArray(models) || models.length === 0) {
    modelSelect.innerHTML = '<option value="gemma4:12b">gemma4:12b [Local]</option>';
    return;
  }

  const currentVal = currentModel || modelSelect.value;
  const localModels = [];
  const cloudByProvider = {};

  models.forEach(m => {
    let id = '';
    let label = '';
    let isCloud = false;
    let provider = 'other';

    if (typeof m === 'string') {
      id = m;
      label = `${m} [Local]`;
      isCloud = false;
      provider = 'ollama';
    } else if (typeof m === 'object' && m !== null) {
      if (m.available === false || m.configured === false) return;
      id = m.id || m.name || '';
      isCloud = m.type === 'cloud';
      provider = m.provider || (isCloud ? 'other' : 'ollama');
      label = m.display_label || (isCloud ? `${id} [Cloud - ${provider}]` : `${id} [Local]`);
    }

    if (!id || typeof id !== 'string') return;

    // Strict safety check for well-known cloud prefixes
    const idLow = id.toLowerCase();
    if (idLow.startsWith('gemini')) {
      isCloud = true;
      provider = 'gemini';
      label = `${id} [Cloud - Google Gemini]`;
    } else if (idLow.startsWith('claude')) {
      isCloud = true;
      provider = 'anthropic';
      label = `${id} [Cloud - Anthropic Claude]`;
    } else if (idLow.startsWith('gpt-') || idLow.startsWith('o1') || idLow.startsWith('o3')) {
      isCloud = true;
      provider = 'openai';
      label = `${id} [Cloud - OpenAI]`;
    }

    if (!isCloud) {
      localModels.push({ id, label });
    } else {
      if (!cloudByProvider[provider]) cloudByProvider[provider] = [];
      cloudByProvider[provider].push({ id, label });
    }
  });

  let html = '';
  if (localModels.length > 0) {
    html += '<optgroup label="Local Models (Ollama)">';
    localModels.forEach(m => {
      html += `<option value="${escapeHtml(m.id)}" data-provider="ollama" ${m.id === currentVal ? 'selected' : ''}>${escapeHtml(m.label)}</option>`;
    });
    html += '</optgroup>';
  }

  const providerDisplayNames = {
    openai: 'Cloud Models (OpenAI)',
    anthropic: 'Cloud Models (Anthropic Claude)',
    gemini: 'Cloud Models (Google Gemini)',
    groq: 'Cloud Models (Groq)',
    deepseek: 'Cloud Models (DeepSeek)',
    openrouter: 'Cloud Models (OpenRouter)',
    nvidia: 'Cloud Models (NVIDIA NIM)',
  };

  Object.keys(cloudByProvider).forEach(p => {
    const groupLabel = providerDisplayNames[p] || `Cloud Models (${p.toUpperCase()})`;
    html += `<optgroup label="${escapeHtml(groupLabel)}">`;
    cloudByProvider[p].forEach(m => {
      html += `<option value="${escapeHtml(m.id)}" data-provider="${escapeHtml(p)}" ${m.id === currentVal ? 'selected' : ''}>${escapeHtml(m.label)}</option>`;
    });
    html += '</optgroup>';
  });

  if (!html) {
    html = '<option value="gemma4:12b">gemma4:12b [Local]</option>';
  }

  modelSelect.innerHTML = html;
}

function setupDiagnosticsHandlers() {
  document.getElementById('btn-run-doctor-full')?.addEventListener('click', () => {
    showToast('Re-running diagnostics...', 'info');
    loadDiagnostics();
  });

  document.getElementById('routing-mode-select')?.addEventListener('change', async (e) => {
    const mode = e.target.value;
    try {
      const res = await fetch('/api/routing', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode }),
      });
      if (res.ok) {
        showToast(`Auto-Router set to '${mode}'`, 'success');
        loadDiagnostics();
      } else {
        showToast('Failed to update routing mode', 'error');
      }
    } catch (_) {
      showToast('Failed to update routing mode', 'error');
    }
  });

  document.getElementById('btn-save-yaml-config')?.addEventListener('click', async () => {
    const yaml_content = document.getElementById('config-yaml-textarea').value;
    try {
      const res = await fetch('/api/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ yaml_content }),
      });
      const data = await res.json();
      if (data.accepted) {
        showToast('Configuration updated and reloaded!', 'success');
        loadWebsearchSettings();
        loadFileAccessSettings();
        loadChannelsSettings();
        loadDiagnostics();
      } else {
        showToast(`Config error: ${data.errors.join('; ')}`, 'error');
      }
    } catch (err) {
      showToast('Failed to save config', 'error');
    }
  });

  // Provider change listener
  document.getElementById('engine-provider-select')?.addEventListener('change', () => {
    updateEngineProviderUI(true);
  });

  // Save Engine Config button
  document.getElementById('btn-save-engine-config')?.addEventListener('click', saveEngineConfig);

  // Clear Stored Key button
  document.getElementById('btn-engine-clear-key')?.addEventListener('click', clearStoredKey);

  // Refresh saved models list
  document.getElementById('btn-refresh-saved-models')?.addEventListener('click', async () => {
    showToast('Refreshing saved models...', 'info');
    await loadSavedModels();
  });

  // Eye toggles for password visibility
  document.querySelectorAll('.btn-toggle-eye').forEach(btn => {
    btn.addEventListener('click', () => {
      const targetId = btn.dataset.target;
      const input = document.getElementById(targetId);
      if (!input) return;
      if (input.type === 'password') {
        input.type = 'text';
        btn.textContent = '🙈';
      } else {
        input.type = 'password';
        btn.textContent = '👁';
      }
    });
  });

  // Initial load of AI engine config, websearch safety, saved models, and channels
  loadEngineConfig();
  loadSavedModels();
  setupWebsearchHandlers();
  loadWebsearchSettings();
  setupFileAccessHandlers();
  loadFileAccessSettings();
  document.getElementById('autostart-toggle-group')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-autostart-enabled]');
    if (!btn) return;
    const enabled = btn.dataset.autostartEnabled === 'true';
    const mode = document.getElementById('autostart-mode-select')?.value || 'dashboard';
    saveAutostartSettings(enabled, mode);
  });
  document.getElementById('autostart-mode-select')?.addEventListener('change', (e) => {
    const onBtn = document.getElementById('btn-autostart-on');
    if (onBtn && onBtn.classList.contains('active')) {
      saveAutostartSettings(true, e.target.value || 'dashboard');
    }
  });
  loadAutostartSettings();
  document.getElementById('btn-channels-refresh')?.addEventListener('click', loadChannelsSettings);
  loadChannelsSettings();
}

// ==========================================================================
// 9.0 Auto-Start on Boot Settings
// ==========================================================================

function renderAutostartSettingsUI(data) {
  const enabled = Boolean(data?.enabled);
  const mode = data?.mode || 'dashboard';
  const badge = document.getElementById('autostart-status-badge');
  const offBtn = document.getElementById('btn-autostart-off');
  const onBtn = document.getElementById('btn-autostart-on');
  const modeSel = document.getElementById('autostart-mode-select');
  const meta = document.getElementById('autostart-meta-summary');

  if (badge) {
    badge.textContent = enabled ? 'AUTO-START: ON ✓' : 'AUTO-START: OFF';
    badge.classList.toggle('ready', enabled);
  }
  if (offBtn) offBtn.classList.toggle('active', !enabled);
  if (onBtn) onBtn.classList.toggle('active', enabled);
  if (modeSel) modeSel.value = mode;
  if (meta) {
    const mech = data?.mechanism || 'OS Startup';
    if (data?.warning) {
      meta.textContent = `⚠️ ${data.warning}`;
      meta.style.color = '#fbbf24';
    } else {
      meta.style.color = '';
      meta.textContent = enabled
        ? `${mech} • Log: ${data?.log_path || '~/.hermclaw/logs/autostart.log'}`
        : `${mech} • Currently disabled`;
    }
  }
}

async function loadAutostartSettings() {
  try {
    const res = await fetch('/api/settings/autostart');
    if (!res.ok) return;
    const data = await res.json();
    renderAutostartSettingsUI(data);
  } catch (_) {}
}

async function saveAutostartSettings(enabled, mode = 'dashboard') {
  try {
    const res = await fetch('/api/settings/autostart', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: Boolean(enabled), mode }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(data.detail || `Failed to update auto-start (${res.status})`, 'error');
      return;
    }
    renderAutostartSettingsUI(data);
    if (data.warning) {
      showToast(`⚠️ ${data.warning}`, 'warning');
    } else {
      showToast(
        data.enabled
          ? '🚀 Auto-start turned ON — Hermclaw will start when your laptop boots!'
          : 'Auto-start turned OFF.',
        data.enabled ? 'success' : 'info',
      );
    }
  } catch (err) {
    showToast(`Failed to update auto-start: ${err.message}`, 'error');
  }
}

// ==========================================================================
// 9a. Messaging Channels & Connectors Manager
// ==========================================================================

async function loadChannelsSettings() {
  try {
    const res = await fetch('/api/channels');
    if (!res.ok) return;
    const data = await res.json();
    renderChannelsSettings(data.channels || []);
  } catch (_) {}
}

function renderChannelCardHtml(ch) {
  const statusMap = {
    connected: { cls: 'badge ready', label: 'Connected ✓' },
    awaiting_qr: { cls: 'badge', label: 'Scan QR Code 📱', style: 'border-color:#f59e0b; color:#fbbf24;' },
    connecting: { cls: 'badge', label: 'Connecting...' },
    error: { cls: 'badge', label: 'Error ✕', style: 'border-color:#ef4444; color:#f87171;' },
    stopped: { cls: 'badge', label: ch.enabled ? 'Saved (Off)' : 'Off' },
  };
  const st = statusMap[ch.live_status] || statusMap.stopped;
  const botTag = ch.meta?.bot_username ? ` <span class="font-mono text-sm" style="color:#38bdf8;">@${escapeHtml(ch.meta.bot_username)}</span>` : '';
  const depsRow = ch.deps_ok
    ? `<span style="font-size:0.75rem; color:#4ade80;">✓ ${escapeHtml(ch.deps_detail)}</span>`
    : `<div style="font-size:0.76rem; color:#fbbf24; margin-top:0.25rem;">⚠️ ${escapeHtml(ch.deps_detail)}${ch.id === 'whatsapp' ? ` <button type="button" class="btn btn-xs btn-outline" data-action="ch-install-wa" style="margin-left:0.35rem;">📦 Install Sidecar</button>` : ''}</div>`;

  const fieldsHtml = (ch.fields || []).map((f) => {
    const inputType = f.is_secret ? 'password' : 'text';
    const previewNote = f.configured
      ? `<span style="color:#4ade80; font-size:0.73rem;">Saved: <code>${escapeHtml(f.preview)}</code></span>`
      : `<span style="color:rgba(255,255,255,0.5); font-size:0.73rem;">Env: <code>${escapeHtml(f.env_var)}</code></span>`;
    return `
      <div style="margin-top:0.5rem;">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:0.4rem;">
          <label class="input-label" style="margin-bottom:0.15rem; font-size:0.78rem;">${escapeHtml(f.label)}</label>
          ${previewNote}
        </div>
        <input type="${inputType}" class="form-control font-mono" data-ch-secret="${escapeHtml(ch.id)}:${escapeHtml(f.key)}" placeholder="${escapeHtml(f.configured ? 'Leave blank to keep saved' : (f.placeholder || ''))}" autocomplete="off" style="padding:0.35rem 0.55rem; font-size:0.82rem;">
      </div>
    `;
  }).join('');

  const optsHtml = (ch.options || []).map((opt) => {
    const val = (ch.option_values || {})[opt.key];
    if (opt.type === 'select') {
      const opts = (opt.choices || []).map(c => `<option value="${escapeHtml(c)}" ${val === c ? 'selected' : ''}>${escapeHtml(c)}</option>`).join('');
      return `
        <div style="margin-top:0.5rem;">
          <label class="input-label" style="margin-bottom:0.15rem; font-size:0.78rem;">${escapeHtml(opt.label)}</label>
          <select class="form-control" data-ch-option="${escapeHtml(ch.id)}:${escapeHtml(opt.key)}" style="padding:0.3rem 0.5rem; font-size:0.82rem;">${opts}</select>
        </div>
      `;
    }
    if (opt.type === 'bool') {
      return `
        <label style="display:flex; align-items:center; gap:0.4rem; margin-top:0.5rem; font-size:0.8rem; cursor:pointer;">
          <input type="checkbox" data-ch-option-bool="${escapeHtml(ch.id)}:${escapeHtml(opt.key)}" ${val !== false ? 'checked' : ''}>
          <span>${escapeHtml(opt.label)}</span>
        </label>
      `;
    }
    return `
      <div style="margin-top:0.5rem;">
        <label class="input-label" style="margin-bottom:0.15rem; font-size:0.78rem;">${escapeHtml(opt.label)}</label>
        <input type="text" class="form-control font-mono" data-ch-option="${escapeHtml(ch.id)}:${escapeHtml(opt.key)}" value="${escapeHtml(val || '')}" placeholder="${escapeHtml(opt.placeholder || '')}" style="padding:0.35rem 0.55rem; font-size:0.82rem;">
      </div>
    `;
  }).join('');

  const qrBox = ch.qr_data
    ? `<div style="margin-top:0.55rem; padding:0.5rem; border-radius:6px; background:rgba(245,158,11,0.1); border:1px solid rgba(245,158,11,0.35); font-size:0.76rem;">
         <strong>WhatsApp Link Code Ready:</strong> Open WhatsApp → Linked Devices. Sidecar QR payload:<br>
         <code style="word-break:break-all; font-size:0.72rem;">${escapeHtml(ch.qr_data.slice(0, 120))}</code>
       </div>`
    : '';

  const errBox = ch.live_status === 'error'
    ? `<div style="margin-top:0.45rem; padding:0.4rem 0.55rem; border-radius:6px; background:rgba(239,68,68,0.1); border:1px solid rgba(239,68,68,0.32); font-size:0.76rem; color:#fca5a5;">${escapeHtml(ch.live_detail)}</div>`
    : '';

  const steps = Array.isArray(ch.setup_steps) ? ch.setup_steps : [];
  const guideBox = steps.length
    ? `<details style="margin-top:0.55rem; padding:0.45rem 0.6rem; border-radius:6px; background:rgba(15,23,42,0.55); border:1px solid rgba(255,255,255,0.09); font-size:0.78rem;">
         <summary style="cursor:pointer; font-weight:600; color:#7dd3fc;">📖 How to connect ${escapeHtml(ch.name)} (Step-by-Step)</summary>
         <ol style="margin:0.45rem 0 0.2rem 1.15rem; padding:0; line-height:1.45; color:rgba(255,255,255,0.85);">
           ${steps.map(s => `<li style="margin-bottom:0.2rem;">${escapeHtml(s)}</li>`).join('')}
         </ol>
         ${ch.setup_note ? `<div style="margin-top:0.35rem; font-size:0.74rem; color:#fbbf24;">💡 ${escapeHtml(ch.setup_note)}</div>` : ''}
       </details>`
    : '';

  return `
    <div class="col-card" style="padding:0.9rem;" data-channel-card="${escapeHtml(ch.id)}">
      <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:0.5rem;">
        <div>
          <div style="font-weight:700; font-size:0.96rem;">${escapeHtml(ch.icon)} ${escapeHtml(ch.name)}${botTag}</div>
          <div style="font-size:0.77rem; color:rgba(255,255,255,0.68); margin-top:0.1rem;">${escapeHtml(ch.description)}</div>
        </div>
        <span class="${st.cls}" ${st.style ? `style="${st.style}"` : ''}>${escapeHtml(st.label)}</span>
      </div>
      <div style="margin-top:0.35rem;">${depsRow}</div>
      ${guideBox}
      ${fieldsHtml}
      ${optsHtml}
      ${qrBox}
      ${errBox}
      <div style="margin-top:0.75rem; display:flex; gap:0.45rem; flex-wrap:wrap; align-items:center;">
        <button type="button" class="btn btn-xs btn-primary" data-action="ch-save-connect" data-channel-id="${escapeHtml(ch.id)}">🔌 Save &amp; Connect</button>
        ${ch.live_status === 'connected' || ch.live_status === 'awaiting_qr' || ch.enabled
          ? `<button type="button" class="btn btn-xs btn-outline" data-action="ch-disconnect" data-channel-id="${escapeHtml(ch.id)}">⏹ Disconnect</button>`
          : ''}
        ${ch.id === 'telegram'
          ? `<button type="button" class="btn btn-xs btn-outline" data-action="ch-verify" data-channel-id="${escapeHtml(ch.id)}">🧪 Test Bot</button>`
          : ''}
      </div>
    </div>
  `;
}

function renderChannelsSettings(channels) {
  const popEl = document.getElementById('channels-popular-grid');
  const moreEl = document.getElementById('channels-more-grid');
  const badgeEl = document.getElementById('channels-connected-badge');
  if (!popEl) return;

  const connectedCount = channels.filter(c => c.live_status === 'connected').length;
  if (badgeEl) {
    badgeEl.textContent = `${connectedCount} connected`;
    badgeEl.className = connectedCount > 0 ? 'badge ready' : 'badge';
  }
  const popular = channels.filter(c => c.category === 'popular');
  const more = channels.filter(c => c.category !== 'popular');
  popEl.innerHTML = popular.map(renderChannelCardHtml).join('') || '<div class="empty-state-card">No channels found.</div>';
  if (moreEl) {
    moreEl.innerHTML = more.map(renderChannelCardHtml).join('');
  }
}

function collectChannelFormPayload(channelId, { enabled, connect }) {
  const card = document.querySelector(`[data-channel-card="${channelId}"]`);
  const secrets = {};
  const payload = { enabled, connect, secrets };
  if (!card) return payload;
  card.querySelectorAll('[data-ch-secret]').forEach(inp => {
    const [, key] = String(inp.dataset.chSecret || '').split(':');
    const val = inp.value.trim();
    if (key && val) secrets[key] = val;
  });
  card.querySelectorAll('[data-ch-option]').forEach(inp => {
    const [, key] = String(inp.dataset.chOption || '').split(':');
    if (key) payload[key] = inp.value.trim() || null;
  });
  card.querySelectorAll('[data-ch-option-bool]').forEach(inp => {
    const [, key] = String(inp.dataset.chOptionBool || '').split(':');
    if (key) payload[key] = Boolean(inp.checked);
  });
  return payload;
}


// ==========================================================================
// 9b. Websearch Safety & Access Control Settings
// ==========================================================================

const websearchState = {
  mode: 'on',
  allowedDomains: [],
  blockedDomains: [],
  enforceOnFetch: true,
  safeDomains: [],
  safeCategories: {},
  selectedPresets: [],
  stats: { searches_blocked: 0, urls_blocked: 0, results_filtered: 0 },
};

function _normalizeDomainTokenClient(raw) {
  let s = String(raw || '').trim();
  if (!s) return '';
  if (s.includes('://')) {
    try {
      s = new URL(s).hostname || s;
    } catch (_) {
      s = s.replace(/^https?:\/\//i, '');
    }
  }
  s = s.split('/')[0].split('?')[0].split('#')[0].split(':')[0].trim().toLowerCase().replace(/\.+$/, '');
  if (s.startsWith('www.') && s.length > 4) s = s.slice(4);
  return s;
}

function renderWebsearchSettingsUI() {
  const mode = websearchState.mode || 'on';
  const selectEl = document.getElementById('websearch-mode-select');
  if (selectEl) selectEl.value = mode;

  document.querySelectorAll('#websearch-mode-grid .websearch-mode-card').forEach(card => {
    card.classList.toggle('active', card.dataset.mode === mode);
  });

  const badge = document.getElementById('websearch-status-badge');
  if (badge) {
    const labels = {
      off: ['badge-not-set', 'OFF — Search Disabled'],
      on: ['badge-configured', 'ON — All Websites'],
      safe: ['badge-ready', `SAFE — ${websearchState.safeDomains.length} Trusted Sites`],
      selected: ['badge-configured', `SELECTED — ${websearchState.allowedDomains.length} Allowed`],
    };
    const [cls, txt] = labels[mode] || labels.on;
    badge.className = `badge ${cls}`;
    badge.textContent = txt;
  }

  document.getElementById('websearch-safe-panel')?.classList.toggle('hidden', mode !== 'safe');
  document.getElementById('websearch-selected-panel')?.classList.toggle('hidden', mode !== 'selected');

  const safeCountBadge = document.getElementById('websearch-safe-count-badge');
  if (safeCountBadge) safeCountBadge.textContent = `${websearchState.safeDomains.length} sites`;

  const catList = document.getElementById('websearch-safe-categories-list');
  if (catList) {
    const entries = Object.entries(websearchState.safeCategories || {});
    catList.innerHTML = entries.map(([cat, domains]) => `
      <div class="ws-safe-cat-card">
        <div class="ws-safe-cat-title">${escapeHtml(cat)} (${domains.length})</div>
        <div class="ws-safe-cat-domains">${domains.map(d => escapeHtml(d)).join(', ')}</div>
      </div>
    `).join('');
  }

  const emptyWarn = document.getElementById('websearch-selected-empty-warn');
  if (emptyWarn) emptyWarn.classList.toggle('hidden', !(mode === 'selected' && websearchState.allowedDomains.length === 0));

  const allowedWrap = document.getElementById('websearch-allowed-chips');
  if (allowedWrap) {
    if (websearchState.allowedDomains.length === 0) {
      allowedWrap.innerHTML = '<span class="text-dim text-sm">No websites added yet.</span>';
    } else {
      allowedWrap.innerHTML = websearchState.allowedDomains.map((dom, idx) => `
        <span class="websearch-domain-pill">
          <span>${escapeHtml(dom)}</span>
          <button type="button" class="ws-pill-remove" data-ws-remove-allowed="${idx}" title="Remove ${escapeHtml(dom)}">&times;</button>
        </span>
      `).join('');
    }
  }

  const presetWrap = document.getElementById('websearch-preset-chips');
  if (presetWrap) {
    presetWrap.innerHTML = (websearchState.selectedPresets || []).map(p => {
      const active = websearchState.allowedDomains.includes(p.domain);
      return `<button type="button" class="engine-chip" data-ws-preset="${escapeHtml(p.domain)}" ${active ? 'disabled style="opacity:0.45;"' : ''}>+ ${escapeHtml(p.label)} (${escapeHtml(p.domain)})</button>`;
    }).join('');
  }

  const blockedCount = document.getElementById('websearch-blocked-count');
  if (blockedCount) blockedCount.textContent = String(websearchState.blockedDomains.length);

  const blockedWrap = document.getElementById('websearch-blocked-chips');
  if (blockedWrap) {
    if (websearchState.blockedDomains.length === 0) {
      blockedWrap.innerHTML = '<span class="text-dim text-sm">No blocked domains configured.</span>';
    } else {
      blockedWrap.innerHTML = websearchState.blockedDomains.map((dom, idx) => `
        <span class="websearch-domain-pill blocked">
          <span>${escapeHtml(dom)}</span>
          <button type="button" class="ws-pill-remove" data-ws-remove-blocked="${idx}" title="Unblock ${escapeHtml(dom)}">&times;</button>
        </span>
      `).join('');
    }
  }

  const enforceCheck = document.getElementById('websearch-enforce-fetch-check');
  if (enforceCheck) enforceCheck.checked = Boolean(websearchState.enforceOnFetch);

  const statsEl = document.getElementById('websearch-stats-summary');
  if (statsEl) {
    const st = websearchState.stats || {};
    statsEl.textContent = `Blocked searches: ${st.searches_blocked || 0} • Blocked URLs: ${st.urls_blocked || 0} • Filtered results: ${st.results_filtered || 0}`;
  }

  // Sync topbar live Websearch Safety pill
  const topbarText = document.getElementById('topbar-ws-text');
  const topbarDot = document.getElementById('topbar-ws-dot');
  if (topbarText) {
    const pillLabels = {
      off: 'WEB: OFF',
      on: 'WEB: ALL',
      safe: 'WEB: SAFE',
      selected: `WEB: CUSTOM (${websearchState.allowedDomains.length})`,
    };
    topbarText.textContent = pillLabels[mode] || 'WEB: ON';
  }
  if (topbarDot) {
    topbarDot.className = `pulse-indicator ${mode === 'off' ? 'offline' : mode === 'selected' ? 'warn' : 'online'}`;
  }
}

async function loadWebsearchSettings() {
  try {
    const res = await fetch('/api/settings/websearch');
    if (!res.ok) return;
    const data = await res.json();
    websearchState.mode = data.mode || 'on';
    websearchState.allowedDomains = Array.isArray(data.allowed_domains) ? [...data.allowed_domains] : [];
    websearchState.blockedDomains = Array.isArray(data.blocked_domains) ? [...data.blocked_domains] : [];
    websearchState.enforceOnFetch = data.enforce_on_fetch !== false;
    websearchState.safeDomains = Array.isArray(data.safe_domains) ? data.safe_domains : [];
    websearchState.safeCategories = data.safe_categories || {};
    websearchState.selectedPresets = Array.isArray(data.selected_presets) ? data.selected_presets : [];
    websearchState.stats = data.stats || {};
    renderWebsearchSettingsUI();
  } catch (err) {
    console.error('Failed to load websearch settings:', err);
  }
}

function addWebsearchEntries(targetKey, rawText) {
  const parts = String(rawText || '').split(/[\s,;]+/).map(_normalizeDomainTokenClient).filter(Boolean);
  if (parts.length === 0) return;
  const list = websearchState[targetKey];
  parts.forEach(d => {
    if (!list.includes(d)) list.push(d);
  });
  renderWebsearchSettingsUI();
}

async function saveWebsearchSettings() {
  const btn = document.getElementById('btn-save-websearch-config');
  const toast = document.getElementById('websearch-toast');
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Saving...';
  }
  try {
    const res = await fetch('/api/settings/websearch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        mode: websearchState.mode,
        allowed_domains: websearchState.allowedDomains,
        blocked_domains: websearchState.blockedDomains,
        enforce_on_fetch: websearchState.enforceOnFetch,
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      const msg = data.detail || 'Failed to save websearch settings';
      showToast(msg, 'error');
      if (toast) {
        toast.className = 'alert-banner danger';
        toast.textContent = `✕ ${msg}`;
        toast.classList.remove('hidden');
      }
      return;
    }

    websearchState.mode = data.mode;
    websearchState.allowedDomains = data.allowed_domains || [];
    websearchState.blockedDomains = data.blocked_domains || [];
    websearchState.enforceOnFetch = data.enforce_on_fetch !== false;
    websearchState.stats = data.stats || {};
    renderWebsearchSettingsUI();
    showToast(`Websearch Mode set to '${data.mode}' and applied live!`, 'success');
    if (toast) {
      toast.className = 'alert-banner success';
      toast.textContent = `✓ Saved Websearch Mode: ${data.mode}`;
      toast.classList.remove('hidden');
      setTimeout(() => toast.classList.add('hidden'), 4500);
    }
    loadRawConfig();
    loadDiagnostics();
  } catch (err) {
    showToast('Failed to save websearch settings', 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg><span>Save Websearch Settings</span>';
    }
  }
}

async function runWebsearchUrlTest() {
  const input = document.getElementById('websearch-test-url-input');
  const out = document.getElementById('websearch-test-result');
  const url = input?.value?.trim() || '';
  if (!url || !out) return;
  try {
    const res = await fetch('/api/settings/websearch/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        url,
        mode: websearchState.mode,
        allowed_domains: websearchState.allowedDomains,
        blocked_domains: websearchState.blockedDomains,
        enforce_on_fetch: websearchState.enforceOnFetch,
        for_fetch: true,
      }),
    });
    const data = await res.json();
    out.classList.remove('hidden', 'allowed', 'blocked');
    if (!res.ok) {
      out.classList.add('blocked');
      out.textContent = `INVALID: ${data.detail || 'Error testing URL'}`;
      return;
    }
    out.classList.add(data.allowed ? 'allowed' : 'blocked');
    out.textContent = data.allowed
      ? `ALLOWED (${data.host}) • Rule: ${data.matched_rule || data.mode}`
      : `BLOCKED (${data.host || url}) • ${data.reason}`;
  } catch (_) {
    out.classList.remove('hidden', 'allowed');
    out.classList.add('blocked');
    out.textContent = 'Test failed.';
  }
}

function setupWebsearchHandlers() {
  document.getElementById('websearch-mode-select')?.addEventListener('change', (e) => {
    websearchState.mode = e.target.value;
    renderWebsearchSettingsUI();
  });

  document.getElementById('websearch-mode-grid')?.addEventListener('click', (e) => {
    const card = e.target.closest('.websearch-mode-card');
    if (!card) return;
    websearchState.mode = card.dataset.mode;
    renderWebsearchSettingsUI();
  });

  document.getElementById('btn-websearch-add-domain')?.addEventListener('click', () => {
    const input = document.getElementById('websearch-add-domain-input');
    if (!input) return;
    addWebsearchEntries('allowedDomains', input.value);
    input.value = '';
    input.focus();
  });

  document.getElementById('websearch-add-domain-input')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      document.getElementById('btn-websearch-add-domain')?.click();
    }
  });

  document.getElementById('websearch-allowed-chips')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-ws-remove-allowed]');
    if (!btn) return;
    const idx = Number(btn.dataset.wsRemoveAllowed);
    websearchState.allowedDomains.splice(idx, 1);
    renderWebsearchSettingsUI();
  });

  document.getElementById('websearch-preset-chips')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-ws-preset]');
    if (!btn) return;
    addWebsearchEntries('allowedDomains', btn.dataset.wsPreset);
  });

  document.getElementById('btn-websearch-import-safe')?.addEventListener('click', () => {
    ['wikipedia.org', 'docs.python.org', 'developer.mozilla.org', 'github.com', 'stackoverflow.com', 'arxiv.org'].forEach(d => {
      if (!websearchState.allowedDomains.includes(d)) websearchState.allowedDomains.push(d);
    });
    renderWebsearchSettingsUI();
  });

  document.getElementById('btn-websearch-clear-allowed')?.addEventListener('click', () => {
    websearchState.allowedDomains = [];
    renderWebsearchSettingsUI();
  });

  document.getElementById('websearch-enforce-fetch-check')?.addEventListener('change', (e) => {
    websearchState.enforceOnFetch = Boolean(e.target.checked);
  });

  document.getElementById('btn-websearch-add-blocked')?.addEventListener('click', () => {
    const input = document.getElementById('websearch-blocked-input');
    if (!input) return;
    addWebsearchEntries('blockedDomains', input.value);
    input.value = '';
  });

  document.getElementById('websearch-blocked-input')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      document.getElementById('btn-websearch-add-blocked')?.click();
    }
  });

  document.getElementById('websearch-blocked-chips')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-ws-remove-blocked]');
    if (!btn) return;
    const idx = Number(btn.dataset.wsRemoveBlocked);
    websearchState.blockedDomains.splice(idx, 1);
    renderWebsearchSettingsUI();
  });

  document.getElementById('btn-websearch-test-url')?.addEventListener('click', runWebsearchUrlTest);
  document.getElementById('websearch-test-url-input')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      runWebsearchUrlTest();
    }
  });

  document.getElementById('btn-save-websearch-config')?.addEventListener('click', saveWebsearchSettings);
}

// ==========================================================================
// 9c. File Access Control Settings (All / Selected / No Folders)
// ==========================================================================

const fileAccessState = {
  mode: 'all',
  allowedFolders: [],
  presets: [],
  stats: { paths_blocked: 0, paths_allowed: 0 },
};

function _normalizeFolderTokenClient(raw) {
  let s = String(raw || '').trim();
  if ((s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'"))) {
    s = s.slice(1, -1).trim();
  }
  if (!s) return '';
  if (s === '~' || s === '~/') return '~';
  return s;
}

function renderFileAccessSettingsUI() {
  const mode = fileAccessState.mode || 'all';
  const selectEl = document.getElementById('fileaccess-mode-select');
  if (selectEl) selectEl.value = mode;

  document.querySelectorAll('#fileaccess-mode-grid .websearch-mode-card').forEach(card => {
    card.classList.toggle('active', card.dataset.fileMode === mode);
  });

  const badge = document.getElementById('fileaccess-status-badge');
  if (badge) {
    const labels = {
      all: ['badge-configured', 'ALL FOLDERS'],
      selected: ['badge-ready', `SELECTED — ${fileAccessState.allowedFolders.length} Allowed`],
      none: ['badge-not-set', 'NO FOLDERS — Blocked'],
    };
    const [cls, txt] = labels[mode] || labels.all;
    badge.className = `badge ${cls}`;
    badge.textContent = txt;
  }

  document.getElementById('fileaccess-selected-panel')?.classList.toggle('hidden', mode !== 'selected');

  const emptyWarn = document.getElementById('fileaccess-selected-empty-warn');
  if (emptyWarn) {
    emptyWarn.classList.toggle('hidden', !(mode === 'selected' && fileAccessState.allowedFolders.length === 0));
  }

  const allowedWrap = document.getElementById('fileaccess-allowed-chips');
  if (allowedWrap) {
    if (fileAccessState.allowedFolders.length === 0) {
      allowedWrap.innerHTML = '<span class="text-dim text-sm">No folders added yet.</span>';
    } else {
      allowedWrap.innerHTML = fileAccessState.allowedFolders.map((folder, idx) => `
        <span class="websearch-domain-pill">
          <span>${escapeHtml(folder)}</span>
          <button type="button" class="ws-pill-remove" data-fa-remove-allowed="${idx}" title="Remove ${escapeHtml(folder)}">&times;</button>
        </span>
      `).join('');
    }
  }

  const presetWrap = document.getElementById('fileaccess-preset-chips');
  if (presetWrap) {
    const lowerAllowed = fileAccessState.allowedFolders.map(f => f.toLowerCase());
    presetWrap.innerHTML = (fileAccessState.presets || []).map(p => {
      const pPath = String(p.path || '');
      const active = lowerAllowed.includes(pPath.toLowerCase());
      return `<button type="button" class="engine-chip" data-fa-preset="${escapeHtml(pPath)}" ${active ? 'disabled style="opacity:0.45;"' : ''} title="${escapeHtml(pPath)}">+ ${escapeHtml(p.label)}</button>`;
    }).join('');
  }

  const statsEl = document.getElementById('fileaccess-stats-summary');
  if (statsEl) {
    const blocked = Number(fileAccessState.stats?.paths_blocked || 0);
    const allowed = Number(fileAccessState.stats?.paths_allowed || 0);
    statsEl.textContent = `Blocked attempts: ${blocked} · Checked allowed: ${allowed}`;
  }
}

async function loadFileAccessSettings() {
  try {
    const res = await fetch('/api/settings/file-access');
    if (!res.ok) return;
    const data = await res.json();
    fileAccessState.mode = data.mode || 'all';
    fileAccessState.allowedFolders = Array.isArray(data.allowed_folders) ? [...data.allowed_folders] : [];
    fileAccessState.presets = Array.isArray(data.presets) ? data.presets : [];
    fileAccessState.stats = data.stats || { paths_blocked: 0, paths_allowed: 0 };
    renderFileAccessSettingsUI();
  } catch (err) {
    console.warn('Failed to load file access settings:', err);
  }
}

function addFileAccessFolders(rawText) {
  const tokens = String(rawText || '').split(/[\r\n;,]+/).map(_normalizeFolderTokenClient).filter(Boolean);
  if (!tokens.length) return;
  const lowerExisting = new Set(fileAccessState.allowedFolders.map(f => f.toLowerCase()));
  for (const tok of tokens) {
    if (!lowerExisting.has(tok.toLowerCase())) {
      fileAccessState.allowedFolders.push(tok);
      lowerExisting.add(tok.toLowerCase());
    }
  }
  renderFileAccessSettingsUI();
}

async function saveFileAccessSettings() {
  const btn = document.getElementById('btn-save-fileaccess-config');
  const toastEl = document.getElementById('fileaccess-toast');
  if (btn) btn.disabled = true;
  if (toastEl) toastEl.classList.add('hidden');
  try {
    const res = await fetch('/api/settings/file-access', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        mode: fileAccessState.mode,
        allowed_folders: fileAccessState.allowedFolders,
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      showToast(data.detail || 'Failed to save File Access settings', 'error');
      return;
    }
    fileAccessState.mode = data.mode;
    fileAccessState.allowedFolders = data.allowed_folders || [];
    fileAccessState.presets = data.presets || fileAccessState.presets;
    fileAccessState.stats = data.stats || fileAccessState.stats;
    renderFileAccessSettingsUI();
    showToast(`File Access updated: ${data.mode.toUpperCase()}`, 'success');
    if (toastEl) {
      toastEl.textContent = 'Saved & applied live';
      toastEl.classList.remove('hidden');
    }
    loadDiagnostics();
  } catch (err) {
    showToast('Error saving File Access settings', 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function runFileAccessPathTest() {
  const input = document.getElementById('fileaccess-test-path-input');
  const out = document.getElementById('fileaccess-test-result');
  const target = (input?.value || '').trim();
  if (!out) return;
  if (!target) {
    out.className = 'websearch-test-result blocked';
    out.textContent = 'Enter a file or folder path above to test.';
    out.classList.remove('hidden');
    return;
  }
  try {
    const res = await fetch('/api/settings/file-access/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        path: target,
        mode: fileAccessState.mode,
        allowed_folders: fileAccessState.allowedFolders,
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      out.className = 'websearch-test-result blocked';
      out.textContent = data.detail || 'Invalid path test request';
      out.classList.remove('hidden');
      return;
    }
    out.className = `websearch-test-result ${data.allowed ? 'allowed' : 'blocked'}`;
    out.textContent = `${data.allowed ? 'ALLOWED' : 'BLOCKED'} [${data.mode}] — ${data.reason}`;
    out.classList.remove('hidden');
  } catch (err) {
    out.className = 'websearch-test-result blocked';
    out.textContent = 'Path test request failed.';
    out.classList.remove('hidden');
  }
}

function setupFileAccessHandlers() {
  document.getElementById('fileaccess-mode-select')?.addEventListener('change', (e) => {
    fileAccessState.mode = e.target.value;
    renderFileAccessSettingsUI();
  });

  document.getElementById('fileaccess-mode-grid')?.addEventListener('click', (e) => {
    const card = e.target.closest('.websearch-mode-card');
    if (!card || !card.dataset.fileMode) return;
    fileAccessState.mode = card.dataset.fileMode;
    renderFileAccessSettingsUI();
  });

  document.getElementById('btn-fileaccess-add-folder')?.addEventListener('click', () => {
    const input = document.getElementById('fileaccess-add-folder-input');
    if (!input) return;
    addFileAccessFolders(input.value);
    input.value = '';
  });

  document.getElementById('fileaccess-add-folder-input')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      document.getElementById('btn-fileaccess-add-folder')?.click();
    }
  });

  document.getElementById('fileaccess-allowed-chips')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-fa-remove-allowed]');
    if (!btn) return;
    const idx = Number(btn.dataset.faRemoveAllowed);
    fileAccessState.allowedFolders.splice(idx, 1);
    renderFileAccessSettingsUI();
  });

  document.getElementById('fileaccess-preset-chips')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-fa-preset]');
    if (!btn) return;
    addFileAccessFolders(btn.dataset.faPreset);
  });

  document.getElementById('btn-fileaccess-clear-allowed')?.addEventListener('click', () => {
    fileAccessState.allowedFolders = [];
    renderFileAccessSettingsUI();
  });

  document.getElementById('btn-fileaccess-test-path')?.addEventListener('click', runFileAccessPathTest);
  document.getElementById('fileaccess-test-path-input')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      runFileAccessPathTest();
    }
  });

  document.getElementById('btn-save-fileaccess-config')?.addEventListener('click', saveFileAccessSettings);
}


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
