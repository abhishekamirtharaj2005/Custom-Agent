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

