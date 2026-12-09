// Blog Agent UI: vanilla JS, no build step. Talks to the same REST API that
// automations use (see README), streaming chat over Server-Sent Events.
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const state = { info: null, sessions: [], session: null, draftId: null, draftTab: 'preview', busy: false, voices: [], writers: [] };

// ── API ─────────────────────────────────────────────────────────────
function headers(extra = {}) {
  const key = localStorage.getItem('blogAgentKey');
  return { 'Content-Type': 'application/json', ...(key ? { Authorization: `Bearer ${key}` } : {}), ...extra };
}
async function api(path, opts = {}) {
  const res = await fetch(path, { ...opts, headers: headers(opts.headers), body: opts.body && typeof opts.body !== 'string' ? JSON.stringify(opts.body) : opts.body });
  if (res.status === 401) { askKey(); throw new Error('API key required'); }
  const data = res.headers.get('content-type')?.includes('json') ? await res.json() : await res.text();
  if (!res.ok) throw new Error(data?.detail ? (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)) : `HTTP ${res.status}`);
  return data;
}
function askKey() {
  const k = prompt('This Blog Agent is protected. Enter its API key (AGENT_API_KEY):');
  if (k) { localStorage.setItem('blogAgentKey', k.trim()); location.reload(); }
}
function toast(msg, err = false) {
  const t = $('#toast'); t.textContent = msg; t.className = `toast show${err ? ' err' : ''}`;
  clearTimeout(toast.t); toast.t = setTimeout(() => (t.className = 'toast'), 3200);
}
const fail = (e) => toast(e.message || String(e), true);

// Tiny Markdown for chat messages (drafts are rendered server-side).
function md(text) {
  const inline = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  return text.trim().split(/\n{2,}/).map((block) => {
    const lines = block.split('\n');
    if (lines.every((l) => /^\s*[-*] /.test(l))) return `<ul>${lines.map((l) => `<li>${inline(l.replace(/^\s*[-*] /, ''))}</li>`).join('')}</ul>`;
    if (lines.every((l) => /^\s*\d+\. /.test(l))) return `<ol>${lines.map((l) => `<li>${inline(l.replace(/^\s*\d+\. /, ''))}</li>`).join('')}</ol>`;
    return `<p>${lines.map(inline).join('<br>')}</p>`;
  }).join('');
}

// ── Navigation ──────────────────────────────────────────────────────
function show(view) {
  document.querySelectorAll('.nav-item').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
  document.querySelectorAll('.view').forEach((v) => v.classList.toggle('hidden', v.id !== `view-${view}`));
  ({ voices: renderVoices, writers: renderWriters, kb: renderKb, drafts: renderDrafts }[view] || (() => {}))();
}
document.querySelectorAll('.nav-item').forEach((b) => b.addEventListener('click', () => show(b.dataset.view)));

// ── Sessions ────────────────────────────────────────────────────────
async function loadSessions() {
  state.sessions = await api('/api/sessions');
  $('#sessions').innerHTML = state.sessions.length
    ? state.sessions.map((s) => `<button class="session ${state.session?.id === s.id ? 'active' : ''}" data-id="${s.id}" title="${esc(s.title)}">${esc(s.title)}</button>`).join('')
    : '<div class="muted" style="padding:6px 10px;font-size:12.5px">No sessions yet</div>';
  document.querySelectorAll('.session').forEach((b) => b.addEventListener('click', () => openSession(b.dataset.id)));
}

async function openSession(id) {
  show('chat');
  const s = await api(`/api/sessions/${id}`);
  state.session = s;
  history.replaceState(null, '', `#${id}`);
  $('#session-title').textContent = s.title;
  const voice = state.voices.find((v) => v.id === s.brand_voice_id);
  const writer = state.writers.find((w) => w.id === s.writer_id);
  $('#session-meta').innerHTML = [
    voice && `<span class="badge badge-gold">Voice · ${esc(voice.name)}</span>`,
    writer && `<span class="badge">Writer · ${esc(writer.name)}</span>`,
    s.options.web_research && '<span class="badge">Web research</span>',
    s.options.auto_publish && '<span class="badge badge-warn">Agent can publish</span>',
  ].filter(Boolean).join('');
  const box = $('#messages'); box.innerHTML = '';
  for (const m of s.transcript) box.append(m.role === 'user' ? userMsg(m.text) : agentMsg(m));
  if (!s.transcript.length) box.append(hint(s));
  setComposer(true);
  box.scrollTop = box.scrollHeight;
  await loadSessions();
  const last = s.drafts?.[0];
  if (last) openDraft(last.id); else $('#draft-pane').innerHTML = '<div class="draft-empty">Drafts appear here as the agent saves them.</div>';
}

function hint(s) {
  const el = document.createElement('div'); el.className = 'empty';
  el.innerHTML = `<div class="empty-star">✦</div><h2>Ready when you are</h2><p>The brief is loaded. Say “Write it”, or give extra direction first.</p>
    <button class="btn btn-primary">Write the first draft</button>`;
  el.querySelector('button').onclick = () => send(s.brief?.topic ? 'Research and write the first draft from the brief.' : 'Write the first draft.');
  return el;
}

function userMsg(text) {
  const el = document.createElement('div'); el.className = 'msg msg-user'; el.textContent = text; return el;
}
const ICON = { kb_search: '⌕', kb_read: '▤', web_search: '◎', draft: '✎', published: '✓', notice: 'i', error: '!' };
const LABEL = { kb_search: 'Searched knowledge base', kb_read: 'Read', web_search: 'Searched the web', draft: 'Saved draft', published: 'Published', notice: '', error: '' };
function activityRow(a) {
  const cls = { kb_search: 'kb', kb_read: 'kb', draft: 'draft', published: 'published', error: 'error' }[a.kind] || '';
  const text = a.kind === 'published' && /^(https?:|\/)/.test(a.text) ? `<a href="${esc(a.text)}" target="_blank">${esc(a.text)}</a>` : esc(a.text);
  return `<div class="act ${cls}"><span class="dot">${ICON[a.kind] || '•'}</span><span>${LABEL[a.kind] ? `${LABEL[a.kind]}: ` : ''}${text}</span></div>`;
}
function agentMsg(m = { text: '', activity: [], drafts: [] }, live = false) {
  const el = document.createElement('div'); el.className = 'msg msg-agent';
  el.innerHTML = `<div class="who">✦ Writer</div><div class="activity"></div><div class="body"></div><div class="cards"></div>`;
  el.querySelector('.activity').innerHTML = (m.activity || []).map(activityRow).join('');
  el.querySelector('.body').innerHTML = m.text ? md(m.text) : (live ? '<span class="typing"><i></i><i></i><i></i></span>' : '');
  for (const id of m.drafts || []) addDraftCard(el, id);
  return el;
}
function addDraftCard(el, id, title) {
  const box = el.querySelector('.cards');
  if (box.querySelector(`[data-id="${id}"]`)) return;
  const c = document.createElement('div'); c.className = 'draft-card'; c.dataset.id = id;
  c.innerHTML = `✎ <span>${esc(title || 'Open draft')}</span>`; c.onclick = () => openDraft(id);
  box.append(c);
}

// ── Sending (SSE over fetch) ────────────────────────────────────────
function setComposer(on) { $('#input').disabled = !on || state.busy; $('#send').disabled = !on || state.busy; }
async function send(text) {
  if (!state.session || state.busy || !text.trim()) return;
  state.busy = true; setComposer(true);
  const box = $('#messages'); box.querySelector('.empty')?.remove();
  box.append(userMsg(text));
  const el = agentMsg({ text: '', activity: [], drafts: [] }, true); box.append(el);
  box.scrollTop = box.scrollHeight;
  let txt = '';
  const act = (a) => { el.querySelector('.activity').insertAdjacentHTML('beforeend', activityRow(a)); };
  try {
    const res = await fetch(`/api/sessions/${state.session.id}/messages`, { method: 'POST', headers: headers(), body: JSON.stringify({ text }) });
    if (!res.ok) { const d = await res.json().catch(() => ({})); throw new Error(d.detail || `HTTP ${res.status}`); }
    const reader = res.body.getReader(); const dec = new TextDecoder(); let buf = '';
    for (;;) {
      const { value, done } = await reader.read(); if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf('\n\n')) >= 0) {
        const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
        const line = chunk.split('\n').find((l) => l.startsWith('data: '));
        if (!line) continue;
        const ev = JSON.parse(line.slice(6));
        if (ev.type === 'text') { txt += ev.text; el.querySelector('.body').innerHTML = md(txt) + '<span class="typing"><i></i><i></i><i></i></span>'; }
        else if (ev.type === 'tool' && ev.name === 'search_knowledge_base') act({ kind: 'kb_search', text: ev.input.query });
        else if (ev.type === 'tool' && ev.name === 'read_knowledge_document') act({ kind: 'kb_read', text: ev.input.id });
        else if (ev.type === 'research') act({ kind: 'web_search', text: ev.query });
        else if (ev.type === 'draft') { act({ kind: 'draft', text: `${ev.draft.title} (rev ${ev.draft.revision})` }); addDraftCard(el, ev.draft.id, ev.draft.title); openDraft(ev.draft.id); }
        else if (ev.type === 'published') { act({ kind: 'published', text: ev.draft.published_url || ev.draft.title }); openDraft(ev.draft.id); }
        else if (ev.type === 'notice' || ev.type === 'error') act({ kind: ev.type, text: ev.text });
        box.scrollTop = box.scrollHeight;
      }
    }
  } catch (e) { act({ kind: 'error', text: e.message }); }
  el.querySelector('.body').innerHTML = md(txt);
  state.busy = false; setComposer(true); $('#input').focus(); loadSessions();
}
$('#composer').addEventListener('submit', (e) => { e.preventDefault(); const t = $('#input').value; $('#input').value = ''; autosize(); send(t); });
$('#input').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); $('#composer').requestSubmit(); } });
const autosize = () => { const t = $('#input'); t.style.height = 'auto'; t.style.height = `${Math.min(t.scrollHeight, 200)}px`; };
$('#input').addEventListener('input', autosize);

// ── Draft pane ──────────────────────────────────────────────────────
async function openDraft(id) {
  state.draftId = id;
  const d = await api(`/api/drafts/${id}?html=true`);
  const status = d.status === 'published' ? '<span class="badge badge-ok">Published</span>'
    : d.status === 'changed' ? '<span class="badge badge-warn">Changed since publish</span>' : '<span class="badge">Draft</span>';
  const words = (d.body_markdown || '').split(/\s+/).filter(Boolean).length;
  const tab = state.draftTab;
  $('#draft-pane').innerHTML = `
    <div class="draft-bar">
      <div class="draft-tabs">${['preview', 'markdown', 'edit'].map((t) => `<button data-tab="${t}" class="${t === tab ? 'active' : ''}">${t[0].toUpperCase() + t.slice(1)}</button>`).join('')}</div>
      <span class="spacer"></span>${status}<span class="badge">rev ${d.revision}</span>
      <button class="btn btn-ghost btn-sm" id="copy-md">Copy</button>
      <button class="btn btn-primary btn-sm" id="publish">${d.status === 'published' ? 'Republish' : 'Publish'}</button>
    </div>
    <div class="draft-doc">
      <h1>${esc(d.title)}</h1>
      <div class="meta">
        ${d.author ? `<div><b>By</b>${esc(d.author)}</div>` : ''}
        <div><b>Slug</b><code>${esc(d.slug)}</code> · ${words.toLocaleString()} words</div>
        ${d.excerpt ? `<div><b>Excerpt</b>${esc(d.excerpt)}</div>` : ''}
        ${d.meta_description ? `<div><b>Meta</b>${esc(d.meta_description)}</div>` : ''}
        ${d.tags?.length ? `<div><b>Tags</b>${d.tags.map((t) => `<span class="badge">${esc(t)}</span>`).join(' ')}</div>` : ''}
        ${d.sources?.length ? `<div><b>Sources</b>${d.sources.map((s) => /^https?:/.test(s) ? `<a href="${esc(s)}" target="_blank" rel="noopener">${esc(s)}</a>` : esc(s)).join(' · ')}</div>` : ''}
        ${d.published_url ? `<div><b>Live</b><a href="${esc(d.published_url)}" target="_blank">${esc(d.published_url)}</a></div>` : ''}
      </div>
      ${tab === 'preview' ? `<div class="prose">${d.body_html}</div>` : ''}
      ${tab === 'markdown' ? `<pre class="prose" style="white-space:pre-wrap;font:13px/1.6 var(--font-mono)">${esc(d.body_markdown)}</pre>` : ''}
      ${tab === 'edit' ? `<div class="editor"><label class="field"><span>Title</span><input id="ed-title" value="${esc(d.title)}"></label>
        <label class="field"><span>Body (Markdown)</span><textarea id="ed-body">${esc(d.body_markdown)}</textarea></label>
        <button class="btn btn-primary" id="ed-save">Save edits</button></div>` : ''}
    </div>`;
  document.querySelectorAll('.draft-tabs button').forEach((b) => b.onclick = () => { state.draftTab = b.dataset.tab; openDraft(id); });
  $('#copy-md').onclick = () => navigator.clipboard.writeText(`# ${d.title}\n\n${d.body_markdown}`).then(() => toast('Copied Markdown'));
  $('#publish').onclick = async () => {
    if (!confirm(`Publish “${d.title}” to ${state.info?.publishing?.publisher || 'the configured destination'}?`)) return;
    try { const r = await api(`/api/drafts/${id}/publish`, { method: 'POST' }); toast(`Published${r.published_url ? `: ${r.published_url}` : ''}`); openDraft(id); } catch (e) { fail(e); }
  };
  if (tab === 'edit') $('#ed-save').onclick = async () => {
    try { await api(`/api/drafts/${id}`, { method: 'PATCH', body: { title: $('#ed-title').value, body_markdown: $('#ed-body').value } }); state.draftTab = 'preview'; toast('Saved'); openDraft(id); } catch (e) { fail(e); }
  };
}

// ── New post ────────────────────────────────────────────────────────
async function openNewPost() {
  await loadProfiles();
  const opt = (list, none) => `<option value="">${none}</option>` + list.map((x) => `<option value="${x.id}">${esc(x.name)}</option>`).join('');
  $('#sel-voice').innerHTML = opt(state.voices, '— none —');
  $('#sel-writer').innerHTML = opt(state.writers, '— none —');
  if (state.voices.length === 1) $('#sel-voice').value = state.voices[0].id;
  if (state.writers.length === 1) $('#sel-writer').value = state.writers[0].id;
  const f = $('#new-form');
  f.web_research.checked = !!state.info?.web_research; f.web_research.disabled = !state.info?.web_research;
  f.auto_publish.checked = !!state.info?.auto_publish_default;
  $('#new-dialog').showModal();
}
window.openNewPost = openNewPost;
$('#new-post').onclick = openNewPost;
$('#new-dialog').addEventListener('close', async () => {
  if ($('#new-dialog').returnValue !== 'ok') return;
  const f = new FormData($('#new-form'));
  const brief = Object.fromEntries(['topic', 'angle', 'audience', 'length', 'keywords', 'cta', 'notes'].map((k) => [k, f.get(k) || '']));
  try {
    const s = await api('/api/sessions', { method: 'POST', body: {
      brand_voice: f.get('brand_voice') || null, writer: f.get('writer') || null, brief,
      web_research: f.get('web_research') === 'on', auto_publish: f.get('auto_publish') === 'on' } });
    $('#new-form').reset();
    await openSession(s.id);
    send('Research and write the first draft from the brief.');
  } catch (e) { fail(e); }
});

// ── Library: brand voices and writers ──────────────────────────────
async function loadProfiles() {
  [state.voices, state.writers] = await Promise.all([api('/api/brand-voices'), api('/api/writers')]);
}
const VOICE_FIELDS = [['name', 'Name', 'input'], ['summary', 'Who the brand is', 'textarea'], ['audience', 'Audience', 'input'],
  ['tone', 'Tone', 'input'], ['do', 'Do (one per line)', 'list'], ['dont', "Don't (one per line)", 'list'],
  ['vocabulary', 'Preferred vocabulary (one per line)', 'list'], ['avoid_words', 'Words to avoid (one per line)', 'list'],
  ['formatting', 'Formatting conventions', 'input'], ['cta', 'Default call to action', 'input'], ['examples', 'Example passages in this voice', 'textarea']];
const WRITER_FIELDS = [['name', 'Name', 'input'], ['title', 'Role / title', 'input'], ['byline', 'Byline', 'input'],
  ['bio', 'Bio', 'textarea'], ['expertise', 'Expertise', 'input'], ['style', 'Personal style', 'textarea']];

function profilePage(kind, title, sub, list, fields) {
  const view = $(`#view-${kind}`); view.className = 'view page';
  view.innerHTML = `<div class="page-head"><div><h1>${title}</h1><p>${sub}</p></div><button class="btn btn-primary" id="${kind}-add">+ Add</button></div>
    <div id="${kind}-form"></div>
    <div class="cards">${list.map((x) => `<div class="card"><h3>${esc(x.name)}</h3>
      <div class="small">${esc(x.summary || x.title || x.tone || x.bio || '').slice(0, 180)}</div>
      <div class="actions"><button class="btn btn-secondary btn-sm" data-edit="${x.id}">Edit</button><button class="btn btn-danger btn-sm" data-del="${x.id}">Delete</button></div></div>`).join('')
      || `<div class="card"><h3>Nothing here yet</h3><div class="small">Add one so the writer knows how to sound.</div></div>`}</div>`;
  const path = kind === 'voices' ? 'brand-voices' : 'writers';
  const form = (item = {}) => {
    $(`#${kind}-form`).innerHTML = `<form class="panel">${fields.map(([k, label, type]) => {
      const v = Array.isArray(item[k]) ? item[k].join('\n') : (item[k] || '');
      return `<label class="field"><span>${label}</span>${type === 'input' ? `<input name="${k}" value="${esc(v)}" ${k === 'name' ? 'required' : ''}>` : `<textarea name="${k}" rows="${type === 'list' ? 3 : 4}">${esc(v)}</textarea>`}</label>`;
    }).join('')}<div class="dialog-actions"><button type="button" class="btn btn-ghost" id="pf-cancel">Cancel</button><button class="btn btn-primary">Save</button></div></form>`;
    const f = $(`#${kind}-form form`);
    $('#pf-cancel').onclick = () => ($(`#${kind}-form`).innerHTML = '');
    f.onsubmit = async (e) => {
      e.preventDefault();
      const data = {};
      for (const [k, , type] of fields) { const v = f.elements[k].value.trim(); data[k] = type === 'list' ? v.split('\n').map((x) => x.trim()).filter(Boolean) : v; }
      try { await api(item.id ? `/api/${path}/${item.id}` : `/api/${path}`, { method: item.id ? 'PUT' : 'POST', body: data }); toast('Saved'); await loadProfiles(); show(kind); } catch (err) { fail(err); }
    };
    f.elements.name.focus();
  };
  $(`#${kind}-add`).onclick = () => form();
  view.querySelectorAll('[data-edit]').forEach((b) => b.onclick = () => form(list.find((x) => x.id === b.dataset.edit)));
  view.querySelectorAll('[data-del]').forEach((b) => b.onclick = async () => {
    if (!confirm('Delete this?')) return; await api(`/api/${path}/${b.dataset.del}`, { method: 'DELETE' }); await loadProfiles(); show(kind);
  });
}
async function renderVoices() { await loadProfiles(); profilePage('voices', 'Brand voices', 'How the brand sounds: tone, audience, do and don’t, vocabulary.', state.voices, VOICE_FIELDS); }
async function renderWriters() { await loadProfiles(); profilePage('writers', 'Writers', 'The people posts are written as: bylines, bios and personal style.', state.writers, WRITER_FIELDS); }

// ── Library: knowledge base ────────────────────────────────────────
async function renderKb() {
  const docs = await api('/api/kb/documents');
  const view = $('#view-kb'); view.className = 'view page';
  const ext = state.info?.knowledge_base?.external;
  view.innerHTML = `<div class="page-head"><div><h1>Knowledge base</h1><p>Facts the writer may use: product docs, positioning, past posts, notes.${ext ? ' An external knowledge base is connected too.' : ''}</p></div></div>
    <form class="panel" id="kb-form"><div class="grid2"><label class="field"><span>Title</span><input name="title" required></label>
      <label class="field"><span>Source (URL or note)</span><input name="source"></label></div>
      <label class="field"><span>Text</span><textarea name="text" rows="6" required placeholder="Paste text, or load .md / .txt files below"></textarea></label>
      <div style="display:flex;gap:10px;align-items:center"><button class="btn btn-primary">Add document</button>
      <label class="btn btn-secondary">Upload files<input type="file" id="kb-files" multiple accept=".md,.markdown,.txt,.html,.csv,.json" hidden></label>
      <span class="spacer" style="flex:1"></span><input id="kb-q" placeholder="Test a search…" style="max-width:260px"></div>
      <div id="kb-results"></div></form>
    <table class="table"><thead><tr><th>Title</th><th>Source</th><th>Size</th><th></th></tr></thead><tbody>
    ${docs.map((d) => `<tr><td class="title">${esc(d.title)}</td><td class="muted">${esc(d.source || '')}</td><td class="muted">${(d.chars / 1000).toFixed(1)}k chars</td>
      <td style="text-align:right"><button class="btn btn-danger btn-sm" data-del="${d.id}">Delete</button></td></tr>`).join('')
      || '<tr><td colspan="4" class="muted">No documents yet.</td></tr>'}</tbody></table>`;
  const f = $('#kb-form');
  f.onsubmit = async (e) => { e.preventDefault(); try { await api('/api/kb/documents', { method: 'POST', body: { title: f.title.value, text: f.text.value, source: f.source.value || null } }); toast('Added'); renderKb(); } catch (err) { fail(err); } };
  $('#kb-files').onchange = async (e) => {
    for (const file of e.target.files) await api('/api/kb/documents', { method: 'POST', body: { title: file.name.replace(/\.[^.]+$/, ''), text: await file.text(), source: file.name } }).catch(fail);
    toast(`Added ${e.target.files.length} file(s)`); renderKb();
  };
  let t; $('#kb-q').oninput = (e) => { clearTimeout(t); t = setTimeout(async () => {
    const q = e.target.value.trim(); if (!q) { $('#kb-results').innerHTML = ''; return; }
    const hits = await api(`/api/kb/search?q=${encodeURIComponent(q)}`);
    $('#kb-results').innerHTML = `<div class="activity" style="margin-top:14px">${hits.map((h) => h.error ? `<div class="act error">${esc(h.error)}</div>` : `<div class="act kb"><span class="dot">⌕</span><span><b style="color:var(--ink)">${esc(h.title)}</b> · ${esc(h.snippet.slice(0, 140))}…</span></div>`).join('') || '<div class="muted">No matches.</div>'}</div>`;
  }, 250); };
  view.querySelectorAll('[data-del]').forEach((b) => b.onclick = async () => { if (confirm('Delete this document?')) { await api(`/api/kb/documents/${b.dataset.del}`, { method: 'DELETE' }); renderKb(); } });
}

// ── All drafts ─────────────────────────────────────────────────────
async function renderDrafts() {
  const drafts = await api('/api/drafts');
  const view = $('#view-drafts'); view.className = 'view page';
  view.innerHTML = `<div class="page-head"><div><h1>All drafts</h1><p>Everything the writer has saved, newest first.</p></div></div>
    <table class="table"><thead><tr><th>Title</th><th>Author</th><th>Status</th><th>Updated</th></tr></thead><tbody>
    ${drafts.map((d) => `<tr data-s="${d.session_id || ''}" data-id="${d.id}" style="cursor:pointer"><td class="title">${esc(d.title)}</td><td class="muted">${esc(d.author || '')}</td>
      <td>${d.status === 'published' ? '<span class="badge badge-ok">Published</span>' : d.status === 'changed' ? '<span class="badge badge-warn">Changed</span>' : '<span class="badge">Draft</span>'}</td>
      <td class="muted">${new Date(d.updated_at * 1000).toLocaleString()}</td></tr>`).join('') || '<tr><td colspan="4" class="muted">No drafts yet.</td></tr>'}</tbody></table>`;
  view.querySelectorAll('tr[data-id]').forEach((r) => r.onclick = async () => { if (r.dataset.s) { await openSession(r.dataset.s); } openDraft(r.dataset.id); });
}

// ── Boot ───────────────────────────────────────────────────────────
(async function boot() {
  try {
    state.info = await api('/api/info');
    const i = state.info;
    $('#mode').innerHTML = `<div>${i.demo_mode ? '<span class="badge badge-warn">Demo mode</span>' : `<span class="badge badge-gold">${esc(i.model)}</span>`}</div>
      <div>Publishes to <b style="color:var(--ink-2)">${esc(i.publishing.publisher)}</b>${i.publishing.error ? ' <span style="color:var(--danger)">(not configured)</span>' : ''}</div>
      <div><a href="/docs" target="_blank">API docs</a> · <span title="MCP endpoint">MCP: /mcp</span></div>`;
    await Promise.all([loadProfiles(), loadSessions()]);
    const id = location.hash.slice(1);
    if (id && state.sessions.some((s) => s.id === id)) openSession(id);
  } catch (e) { fail(e); }
})();
