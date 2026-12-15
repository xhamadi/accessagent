// AccessAgent web UI. No framework, no build step.
// All text from scans is inserted with textContent / attributes, never as HTML.
'use strict';

const STAGES = {
  crawl_audit: [1, 'Crawling and auditing pages'],
  merge: [2, 'Merging duplicate findings'],
  fix: [3, 'Writing fixes'],
  verify: [4, 'Verifying fixes in the browser'],
  report: [5, 'Building the report'],
};
const SEVERITIES = ['critical', 'serious', 'moderate', 'minor'];
const SOURCES = { axe: 'axe-core rules', vision: 'Vision AI', keyboard: 'Keyboard test' };

let currentStream = null;

// --- small DOM helpers ---------------------------------------------------------------------

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'className') node.className = value;
    else if (key === 'text') node.textContent = value;
    else node.setAttribute(key, value === true ? '' : String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function formatDate(iso) {
  if (!iso) return '';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString();
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    ...options,
  });
  let data = null;
  try { data = await response.json(); } catch (e) { data = null; }
  if (!response.ok) {
    const message = (data && typeof data.detail === 'string') ? data.detail : `Request failed (${response.status})`;
    throw new Error(message);
  }
  return data;
}

// --- views ---------------------------------------------------------------------------------

function show(viewId, focusId) {
  for (const id of ['view-new', 'view-scan', 'view-history']) {
    document.getElementById(id).hidden = id !== viewId;
  }
  if (currentStream && viewId !== 'view-scan') { currentStream.close(); currentStream = null; }
  const focusTarget = focusId && document.getElementById(focusId);
  if (focusTarget) focusTarget.focus();
}

function route() {
  const hash = location.hash || '#/';
  const scanMatch = /^#\/scans\/([0-9a-f-]{22})$/.exec(hash);
  if (scanMatch) {
    document.title = 'Scan - AccessAgent';
    show('view-scan', 'scan-title');
    openScan(scanMatch[1]);
  } else if (hash === '#/history') {
    document.title = 'Scan history - AccessAgent';
    show('view-history', 'history-title');
    renderHistory(document.getElementById('history-list'), 50);
  } else {
    document.title = 'AccessAgent - WCAG 2.2 AA accessibility audit';
    show('view-new', hash === '#/' && document.activeElement !== document.body ? 'main' : null);
    renderHistory(document.getElementById('recent-list'), 5);
  }
}

// --- new scan form -------------------------------------------------------------------------

async function loadConfig() {
  try {
    const config = await api('/api/config');
    document.getElementById('pages-limit').textContent = config.max_pages;
    const pages = document.getElementById('max-pages');
    pages.max = config.max_pages;
    if (Number(pages.value) > config.max_pages) pages.value = config.max_pages;
    if (!config.llm_available) {
      const llm = document.getElementById('use-llm');
      llm.checked = false;
      llm.disabled = true;
      document.getElementById('llm-hint').textContent = 'The vision AI is not available on this server.';
    }
  } catch (e) { /* defaults stay */ }
}

function setFieldError(input, errorNode, message) {
  errorNode.textContent = message || '';
  if (message) input.setAttribute('aria-invalid', 'true');
  else input.removeAttribute('aria-invalid');
}

async function submitScan(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const urlInput = form.elements.url;
  const errorNode = document.getElementById('url-error');
  let url = urlInput.value.trim();
  if (url && !/^https?:\/\//i.test(url)) url = `https://${url}`;
  if (!url) {
    setFieldError(urlInput, errorNode, 'Enter the address of the website to check.');
    urlInput.focus();
    return;
  }
  setFieldError(urlInput, errorNode, '');
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  button.textContent = 'Starting...';
  try {
    const scan = await api('/api/scans', {
      method: 'POST',
      body: JSON.stringify({
        url,
        max_pages: Number(form.elements.max_pages.value) || null,
        fix: form.elements.fix.checked,
        use_llm: form.elements.use_llm.checked,
      }),
    });
    location.hash = `#/scans/${scan.id}`;
  } catch (error) {
    setFieldError(urlInput, errorNode, error.message);
    urlInput.focus();
  } finally {
    button.disabled = false;
    button.textContent = 'Start scan';
  }
}

// --- scan view -----------------------------------------------------------------------------

function setStatus(text, stage) {
  document.getElementById('scan-status').textContent = text;
  if (stage !== undefined) document.getElementById('scan-progress').value = stage;
}

function logLine(text) {
  const log = document.getElementById('scan-log');
  log.append(el('li', { text }));
  if (log.children.length > 400) log.firstElementChild.remove();
}

function describeEvent(event) {
  switch (event.type) {
    case 'status': return event.status === 'running' ? 'Scan started.' : null;
    case 'page_done': return `Page ${event.index}: ${event.url} (${event.issues} issues)`;
    case 'agent_done': return `${SOURCES[event.agent] || event.agent} on ${event.url}: ${event.issues} issues`;
    case 'fix_page': return `Writing fixes for ${event.url} (${event.index} of ${event.total})`;
    case 'verify_page': return `Verifying fixes on ${event.url} (${event.index} of ${event.total})`;
    case 'fixes_proposed': return `${event.count} fixes written.`;
    default: return null;
  }
}

async function openScan(scanId) {
  const result = document.getElementById('scan-result');
  result.replaceChildren();
  document.getElementById('scan-log').replaceChildren();
  setStatus('Loading...', 0);
  let view;
  try {
    view = await api(`/api/scans/${scanId}`);
  } catch (error) {
    setStatus(error.message, 0);
    return;
  }
  document.getElementById('scan-title').textContent = 'Scan';
  document.getElementById('scan-target').textContent = view.scan.url;
  document.getElementById('scan-note').textContent = view.scan.options.llm_note || '';
  if (view.scan.status === 'done') { finishScan(scanId, view); return; }
  if (view.scan.status === 'failed') { setStatus(`The scan failed: ${view.scan.error || 'unknown error'}`); return; }
  followScan(scanId);
}

function followScan(scanId) {
  if (currentStream) currentStream.close();
  setStatus('Waiting for a free scanner...', 0);
  const stream = new EventSource(`/api/scans/${scanId}/events`);
  currentStream = stream;
  let pages = 0;
  stream.onmessage = async (message) => {
    let event;
    try { event = JSON.parse(message.data); } catch (e) { return; }
    const line = describeEvent(event);
    if (line) logLine(line);
    if (event.type === 'stage' && STAGES[event.stage]) {
      const [step, label] = STAGES[event.stage];
      setStatus(`${label}...`, step - 0.5);
    } else if (event.type === 'page_done') {
      pages += 1;
      setStatus(`Crawling and auditing pages: ${pages} done...`);
    } else if (event.type === 'done') {
      stream.close();
      currentStream = null;
      finishScan(scanId, await api(`/api/scans/${scanId}`));
    } else if (event.type === 'failed') {
      stream.close();
      currentStream = null;
      setStatus(`The scan failed: ${event.error || 'unknown error'}`, 0);
    }
  };
  stream.onerror = () => {
    if (stream.readyState === EventSource.CLOSED) setStatus('Lost the connection. Reload the page to continue.');
  };
}

function finishScan(scanId, view) {
  const r = view.result;
  setStatus(r ? `Scan finished: ${r.issues.length} issues found.` : 'Scan finished.', 5);
  const container = document.getElementById('scan-result');
  container.replaceChildren();
  if (!r) return;

  const counts = Object.fromEntries(SEVERITIES.map((s) => [s, 0]));
  for (const issue of r.issues) counts[issue.severity] += 1;
  const fixes = { verified: 0, failed: 0, unverifiable: 0 };
  for (const fix of r.fixes) fixes[fix.status] = (fixes[fix.status] || 0) + 1;
  const pagesOk = r.pages.filter((p) => !p.error).length;

  const cards = el('ul', { className: 'cards' },
    el('li', { className: 'card' }, el('span', { className: 'value', text: r.score === null ? 'n/a' : Math.round(r.score) }), el('span', { className: 'label', text: 'Score out of 100' })),
    r.score_after_fixes !== null && r.score_after_fixes !== undefined
      ? el('li', { className: 'card' }, el('span', { className: 'value', text: Math.round(r.score_after_fixes) }), el('span', { className: 'label', text: 'Score with verified fixes' }))
      : null,
    el('li', { className: 'card' }, el('span', { className: 'value', text: r.issues.length }), el('span', { className: 'label', text: 'Issues' })),
    ...SEVERITIES.map((s) => el('li', { className: 'card' }, el('span', { className: `value sev-${s}`, text: counts[s] }), el('span', { className: 'label', text: s[0].toUpperCase() + s.slice(1) }))),
    r.fixes.length ? el('li', { className: 'card' }, el('span', { className: 'value st-verified', text: fixes.verified }), el('span', { className: 'label', text: `Fixes verified of ${r.fixes.length}` })) : null,
  );

  const summary = el('section', { className: 'panel', 'aria-labelledby': 'summary-title' },
    el('h2', { id: 'summary-title', text: 'Results' }),
    el('p', { className: 'muted', text: `${pagesOk} pages scanned in ${Math.round(r.duration_seconds)} seconds. Found by: ${r.agents.filter((a) => a !== 'fix').map((a) => SOURCES[a] || a).join(', ')}.` }),
    cards,
    el('div', { className: 'actions' },
      el('a', { className: 'button', href: `/api/scans/${scanId}/report.html`, text: 'Open the full report' }),
      el('a', { className: 'button secondary', href: `/api/scans/${scanId}/report.html?download=true`, text: 'Download HTML report' }),
      el('a', { className: 'button secondary', href: `/api/scans/${scanId}/report.json`, text: 'Download JSON' }),
    ),
  );

  const fixByIssue = Object.fromEntries(r.fixes.map((f) => [f.issue_id, f]));
  const order = (i) => SEVERITIES.indexOf(i.severity);
  const top = [...r.issues].sort((a, b) => order(a) - order(b)).slice(0, 15);
  const list = el('ul', { className: 'issue-list' }, top.map((issue) => {
    const fix = fixByIssue[issue.id];
    return el('li', {},
      el('h3', { text: issue.title }),
      el('p', {},
        el('span', { className: `sev sev-${issue.severity}`, text: issue.severity }),
        ` - WCAG ${issue.wcag_criteria.join(', ') || 'n/a'} - ${SOURCES[issue.source] || issue.source}`),
      el('p', { className: 'url muted', text: issue.page_url }),
      el('p', { text: issue.description }),
      fix ? el('p', {}, 'Fix: ', el('span', { className: `st-${fix.status}`, text: fix.status }), ` - ${fix.explanation}`) : null,
    );
  }));
  const issues = el('section', { className: 'panel', 'aria-labelledby': 'top-title' },
    el('h2', { id: 'top-title', text: r.issues.length > top.length ? `Most severe issues (${top.length} of ${r.issues.length})` : 'Issues' }),
    r.issues.length ? list : el('p', { text: 'No issues found on the scanned pages. Automated tests cannot find everything; manual testing is still recommended.' }),
    r.issues.length > top.length ? el('p', {}, 'All issues, with screenshots and fixes, are in the ', el('a', { href: `/api/scans/${scanId}/report.html`, text: 'full report' }), '.') : null,
  );
  container.append(summary, issues);
}

// --- history -------------------------------------------------------------------------------

async function renderHistory(container, limit) {
  let scans;
  try {
    scans = await api(`/api/scans?limit=${limit}`);
  } catch (error) {
    container.replaceChildren(el('p', { text: `Could not load the history: ${error.message}` }));
    return;
  }
  if (!scans.length) {
    container.replaceChildren(el('p', { className: 'muted', text: 'No scans yet.' }));
    return;
  }
  const rows = scans.map((s) => el('tr', {},
    el('td', { className: 'url' }, el('a', { href: `#/scans/${s.id}`, 'aria-label': `Open the results for ${s.url}`, text: s.url })),
    el('td', { className: `st-${s.status}`, text: s.status }),
    el('td', { className: 'num', text: s.score === null ? '-' : Math.round(s.score) }),
    el('td', { className: 'num', text: s.issue_count === null ? '-' : s.issue_count }),
    el('td', { text: formatDate(s.created_at) }),
  ));
  container.replaceChildren(el('table', {},
    el('caption', { text: limit > 5 ? 'All recent scans' : 'Your latest scans' }),
    el('thead', {}, el('tr', {},
      el('th', { scope: 'col', text: 'Website (open results)' }),
      el('th', { scope: 'col', text: 'Status' }),
      el('th', { scope: 'col', className: 'num', text: 'Score' }),
      el('th', { scope: 'col', className: 'num', text: 'Issues' }),
      el('th', { scope: 'col', text: 'Started' }))),
    el('tbody', {}, rows)));
}

// --- start ---------------------------------------------------------------------------------

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('scan-form').addEventListener('submit', submitScan);
  window.addEventListener('hashchange', route);
  loadConfig();
  route();
});
