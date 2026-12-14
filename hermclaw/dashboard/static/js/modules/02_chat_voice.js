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
  const btnVoiceJarvis = document.getElementById('btn-voice-jarvis');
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

  const syncJarvisBtn = (running) => {
    if (!btnVoiceJarvis) return;
    btnVoiceJarvis.textContent = running ? '🎙️ Jarvis: On' : '🎙️ Jarvis: Off';
    btnVoiceJarvis.classList.toggle('voice-active-badge', !!running);
  };

  fetch('/api/voice/assistant/status')
    .then((r) => (r.ok ? r.json() : null))
    .then((st) => {
      if (st) syncJarvisBtn(!!st.running);
    })
    .catch(() => {});

  btnVoiceJarvis?.addEventListener('click', async () => {
    try {
      const curRes = await fetch('/api/voice/assistant/status');
      const cur = curRes.ok ? await curRes.json() : { running: false };
      const endpoint = cur.running ? '/api/voice/assistant/stop' : '/api/voice/assistant/start';
      const res = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      const data = await res.json();
      syncJarvisBtn(!!data.running);
      if (!data.ok && data.error) {
        alert(data.error);
      }
    } catch (err) {
      alert('Failed to toggle Jarvis mode: ' + err);
    }
  });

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


