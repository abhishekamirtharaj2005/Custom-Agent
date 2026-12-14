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

