// Shared helpers, inlined into the other scripts by accessagent.agents.js_assets.
const cssPath = (el) => {
  const esc = (s) => (window.CSS && CSS.escape ? CSS.escape(s) : s);
  if (el.id && document.querySelectorAll('#' + esc(el.id)).length === 1) return '#' + esc(el.id);
  const parts = [];
  let node = el;
  while (node && node.nodeType === 1 && parts.length < 6) {
    if (node === document.documentElement) { parts.unshift('html'); break; }
    if (node.id && document.querySelectorAll('#' + esc(node.id)).length === 1) {
      parts.unshift('#' + esc(node.id));
      break;
    }
    const tag = node.tagName.toLowerCase();
    const parent = node.parentElement;
    if (!parent) { parts.unshift(tag); break; }
    const same = [...parent.children].filter((c) => c.tagName === node.tagName);
    parts.unshift(same.length > 1 ? `${tag}:nth-of-type(${same.indexOf(node) + 1})` : tag);
    node = parent;
  }
  return parts.join(' > ');
};

const isVisible = (el) => {
  const r = el.getBoundingClientRect();
  if (r.width < 1 || r.height < 1) return false;
  if (el.checkVisibility) {
    return el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
  }
  const s = getComputedStyle(el);
  return s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity) > 0;
};

const docBox = (el) => {
  const r = el.getBoundingClientRect();
  return { x: r.left + scrollX, y: r.top + scrollY, w: r.width, h: r.height };
};

const accessibleName = (el) => {
  const labelledby = el.getAttribute('aria-labelledby');
  if (labelledby) {
    const text = labelledby.split(/\s+/)
      .map((id) => document.getElementById(id)?.innerText || '').join(' ').trim();
    if (text) return text;
  }
  const aria = el.getAttribute('aria-label');
  if (aria && aria.trim()) return aria.trim();
  if (el.labels && el.labels.length) {
    const text = [...el.labels].map((l) => l.innerText).join(' ').trim();
    if (text) return text;
  }
  if (el.tagName === 'IMG' || (el.tagName === 'INPUT' && el.type === 'image')) {
    return el.getAttribute('alt') || '';
  }
  const inner = (el.innerText || '').trim();
  if (inner) return inner;
  const imgAlt = [...el.querySelectorAll('img[alt]')].map((i) => i.alt).join(' ').trim();
  if (imgAlt) return imgAlt;
  return (el.getAttribute('title') || el.value || '').trim();
};

const snippet = (el, max = 300) => (el.outerHTML || '').slice(0, max);
