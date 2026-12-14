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
  setupExecutionBackendHandlers();
  loadExecutionBackendSettings();
}

function renderExecutionBackendUI(data) {
  const backend = String(data?.backend || 'local');
  const badge = document.getElementById('exec-backend-badge');
  const sel = document.getElementById('exec-backend-select');
  const img = document.getElementById('exec-docker-image');
  const net = document.getElementById('exec-docker-network');
  const meta = document.getElementById('exec-backend-meta');
  if (sel) sel.value = backend;
  if (img && data?.docker_image) img.value = data.docker_image;
  if (net && data?.docker_network) net.value = data.docker_network;
  if (badge) {
    badge.textContent = `${backend.toUpperCase()} SANDBOX`;
    badge.classList.toggle('ready', backend === 'docker' ? Boolean(data?.docker_running) : true);
  }
  if (meta) {
    const dockerStatus = data?.docker_running ? 'Docker ready ✓' : (data?.docker_installed ? 'Docker daemon stopped' : 'Docker not installed');
    meta.textContent = `Local guard: ${data?.local_sandbox || 'active'} • ${dockerStatus} • Modal: ${data?.modal_ready ? 'configured' : 'unset'} • Daytona: ${data?.daytona_ready ? 'configured' : 'unset'}`;
  }
}

async function loadExecutionBackendSettings() {
  try {
    const res = await fetch('/api/settings/execution-backend');
    if (!res.ok) return;
    renderExecutionBackendUI(await res.json());
  } catch (_) {}
}

async function saveExecutionBackendSettings() {
  const backend = document.getElementById('exec-backend-select')?.value || 'local';
  const docker_image = document.getElementById('exec-docker-image')?.value?.trim() || 'python:3.11-slim';
  const docker_network = document.getElementById('exec-docker-network')?.value || 'none';
  try {
    const res = await fetch('/api/settings/execution-backend', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ backend, docker_image, docker_network }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(data.detail || `Failed to save execution backend (${res.status})`, 'error');
      return;
    }
    renderExecutionBackendUI(data);
    loadRawConfig();
    showToast(`📦 Execution backend set to '${data.backend}'`, 'success');
  } catch (err) {
    showToast(`Failed to update execution backend: ${err.message}`, 'error');
  }
}

function setupExecutionBackendHandlers() {
  document.getElementById('btn-save-exec-backend')?.addEventListener('click', saveExecutionBackendSettings);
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


