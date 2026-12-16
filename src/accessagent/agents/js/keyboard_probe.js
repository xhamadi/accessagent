// Installs window.__accessagentKb, used by the keyboard agent between key presses.
if (window.__accessagentKb) return true;  // isolated world: only we can set it

const FOCUSABLE = 'a[href], area[href], button, input:not([type=hidden]), select, textarea, summary, '
  + 'iframe, [contenteditable=""], [contenteditable=true], [tabindex]';
// Elements a keyboard user must be able to reach (composite-widget children use roving focus).
const MUST_REACH = 'a[href], button, input:not([type=hidden]), select, textarea, summary, '
  + '[role=button], [role=link], [role=checkbox], [role=switch], [role=combobox], [role=slider], '
  + '[role=textbox], [role=spinbutton]';

let counter = 0;
const idOf = (el) => {
  let id = el.getAttribute('data-accessagent-kb');
  if (!id) { id = 'k' + (++counter); el.setAttribute('data-accessagent-kb', id); }
  return id;
};
const byId = (id) => document.querySelector(`[data-accessagent-kb="${id}"]`);

const outlineOf = (s) => (s.outlineStyle === 'none' || parseFloat(s.outlineWidth) === 0
  ? 'none' : [s.outlineStyle, s.outlineWidth, s.outlineColor, s.outlineOffset].join(' '));

// Everything that commonly changes to show focus, plus geometry (skip links move on screen).
const signature = (el) => {
  const s = getComputedStyle(el);
  const r = el.getBoundingClientRect();
  return [outlineOf(s), s.boxShadow, s.borderTopStyle, s.borderTopWidth, s.borderTopColor,
    s.borderBottomStyle, s.borderBottomWidth, s.borderBottomColor, s.backgroundColor, s.color,
    s.textDecorationLine, s.opacity, s.transform, s.filter, s.clip, s.clipPath,
    Math.round(r.left + scrollX), Math.round(r.top + scrollY), Math.round(r.width),
    Math.round(r.height)].join('|');
};
const parentSignature = (el) => {
  const p = el.parentElement;
  if (!p) return '';
  const s = getComputedStyle(p);
  return [outlineOf(s), s.boxShadow, s.borderTopColor, s.backgroundColor].join('|');
};

const isDisabled = (el) => el.matches(':disabled') || el.getAttribute('aria-disabled') === 'true'
  || !!el.closest('[inert], [aria-hidden=true]');

const deepActive = () => {
  let a = document.activeElement;
  while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;
  return a;
};

const baseline = new Map();

window.__accessagentKb = {
  setup() {
    // Start Tab from the top of the page. Blurring is not enough: browsers continue Tab from
    // where focus was (pages often focus a heading on load). A focused, non-tabbable sentinel
    // as the first element of <body> moves the starting point to the top.
    const sentinel = document.createElement('span');
    sentinel.tabIndex = -1;
    sentinel.setAttribute('data-accessagent-kb-start', '');
    sentinel.style.cssText = 'position:absolute;left:0;top:0;width:1px;height:1px;overflow:hidden';
    (document.body || document.documentElement).prepend(sentinel);
    sentinel.focus({ preventScroll: true });
    const els = [...document.querySelectorAll(FOCUSABLE)];
    for (const el of els) baseline.set(idOf(el), [signature(el), parentSignature(el)]);
    return els.length;
  },

  active() {
    const el = deepActive();
    const href = location.href;
    if (!el || el === document.body || el === document.documentElement
        || el.hasAttribute('data-accessagent-kb-start')) {
      return { is_body: true, href };
    }
    const id = idOf(el);
    const r = el.getBoundingClientRect();
    const inViewport = r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0
      && r.top < innerHeight && r.left < innerWidth;
    const base = baseline.get(id);
    const indicator = base
      ? base[0] !== signature(el) || base[1] !== parentSignature(el)
      : null;
    return {
      is_body: false, href, id,
      tag: el.tagName.toLowerCase(),
      is_iframe: el.tagName === 'IFRAME',
      selector: cssPath(el),
      html: snippet(el),
      name: accessibleName(el).slice(0, 100),
      in_viewport: inViewport,
      indicator,
    };
  },

  unreached(visitedIds, cutoffId) {
    const visited = new Set(visitedIds);
    const cutoff = cutoffId ? byId(cutoffId) : null;
    const radioGroups = new Set();
    for (const id of visitedIds) {
      const el = byId(id);
      if (el && el.type === 'radio' && el.name) radioGroups.add(el.name);
    }
    const out = [];
    for (const el of document.querySelectorAll(MUST_REACH)) {
      const id = idOf(el);
      if (visited.has(id) || !isVisible(el) || isDisabled(el)) continue;
      if (el.type === 'radio' && radioGroups.has(el.name)) continue;
      if (el.closest('iframe')) continue;
      // With an incomplete traversal (keyboard trap), only judge elements before the trap.
      if (cutoff && !(el.compareDocumentPosition(cutoff) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
      out.push({ id, selector: cssPath(el), html: snippet(el), name: accessibleName(el).slice(0, 100),
        tabindex: el.getAttribute('tabindex') });
    }
    return out;
  },

  positiveTabindex() {
    return [...document.querySelectorAll('[tabindex]')]
      .filter((el) => parseInt(el.getAttribute('tabindex'), 10) > 0 && isVisible(el))
      .map((el) => ({ selector: cssPath(el), html: snippet(el), tabindex: el.getAttribute('tabindex') }));
  },

  skipLinkInfo(sequence) {
    const main = document.querySelector('main, [role=main]') || document.querySelector('h1');
    const els = sequence.map(byId).filter(Boolean);
    let before = 0;
    if (main) {
      for (const el of els) {
        if (main.contains(el) || (main.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) break;
        before++;
      }
    }
    const hasSkip = els.slice(0, 3).some((el) => {
      const h = el.getAttribute('href') || '';
      if (!h.startsWith('#') || h.length < 2) return false;
      const target = h.slice(1);
      return !!(document.getElementById(decodeURIComponent(target)) || document.getElementsByName(target)[0]);
    });
    return { has_main: !!main, stops_before_main: before, has_skip_link: hasSkip,
      main_selector: main ? cssPath(main) : null, main_html: main ? snippet(main, 120) : null };
  },
};
return true;
