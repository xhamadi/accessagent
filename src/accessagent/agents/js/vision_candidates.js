// Collect candidate elements for the vision auditor.
// Called with opts = { axeSelectors: string[], minImagePx: number }.
const axeFlagged = new Set();
for (const sel of opts.axeSelectors || []) {
  try {
    const el = document.querySelector(sel);
    if (el) axeFlagged.add(el);
  } catch (e) { /* selectors for iframes / shadow DOM are not valid here */ }
}

const out = [];
const seen = new Set();
let counter = 0;

const add = (el, kind, data) => {
  if (seen.has(el) || axeFlagged.has(el) || !isVisible(el)) return;
  seen.add(el);
  const id = 'e' + (++counter);
  el.setAttribute('data-accessagent-vision', id);
  out.push({ id, kind, selector: cssPath(el), html: snippet(el), box: docBox(el), ...data });
};

const fileName = (src) => {
  try { return new URL(src, location.href).pathname.split('/').pop().slice(0, 80); }
  catch (e) { return ''; }
};

for (const el of document.querySelectorAll('img, input[type=image], [role=img]')) {
  const r = el.getBoundingClientRect();
  if (r.width < opts.minImagePx || r.height < opts.minImagePx) continue;
  add(el, 'image', {
    alt: el.hasAttribute('alt') ? el.getAttribute('alt') : null,
    name: accessibleName(el).slice(0, 200),
    src: fileName(el.currentSrc || el.src || ''),
    in_link: !!el.closest('a[href]'),
  });
}

// Text drawn over a CSS background image or over an <img>/<video>/<canvas>.
const hasBgImage = (node) => {
  for (let i = 0; node && node !== document.body && i < 4; i++, node = node.parentElement) {
    if ((getComputedStyle(node).backgroundImage || '').includes('url(')) return true;
  }
  return false;
};
const MEDIA = new Set(['IMG', 'VIDEO', 'CANVAS', 'PICTURE', 'svg']);
for (const el of document.querySelectorAll('body *')) {
  if (out.length > 400) break;
  const ownText = [...el.childNodes]
    .filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ').trim();
  if (ownText.length < 2 || ownText.length > 300) continue;
  let overImage = hasBgImage(el);
  if (!overImage) {
    const r = el.getBoundingClientRect();
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    if (cx > 0 && cy > 0 && cx < innerWidth && cy < innerHeight) {
      overImage = document.elementsFromPoint(cx, cy)
        .some((n) => MEDIA.has(n.tagName) && !el.contains(n) && !n.contains(el));
    }
  }
  if (overImage) {
    const s = getComputedStyle(el);
    add(el, 'text_over_image', { name: ownText.slice(0, 200), color: s.color, font_size: s.fontSize });
  }
}

for (const el of document.querySelectorAll('a[href]')) {
  add(el, 'link', { name: accessibleName(el).slice(0, 200), href: el.getAttribute('href').slice(0, 200) });
}

for (const el of document.querySelectorAll(
  'button, [role=button], input[type=submit], input[type=button], input[type=reset]')) {
  add(el, 'button', {
    name: accessibleName(el).slice(0, 200),
    visible_text: (el.innerText || el.value || '').trim().slice(0, 200),
  });
}

for (const el of document.querySelectorAll(
  'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]), select, textarea')) {
  let label = '';
  if (el.labels && el.labels.length) label = [...el.labels].map((l) => l.innerText).join(' ').trim();
  add(el, 'form_field', {
    name: accessibleName(el).slice(0, 200),
    label: label.slice(0, 200),
    placeholder: (el.getAttribute('placeholder') || '').slice(0, 200),
    type: el.type || el.tagName.toLowerCase(),
  });
}

const outline = [];
for (const el of document.querySelectorAll('h1, h2, h3, h4, h5, h6, [role=heading]')) {
  const level = el.getAttribute('aria-level') || el.tagName.replace(/\D/g, '') || '2';
  const text = (el.innerText || '').trim().slice(0, 150);
  if (isVisible(el)) outline.push({ level: Number(level), text });
  add(el, 'heading', { name: text, level: Number(level) });
}

return { candidates: out, outline: outline.slice(0, 40), title: document.title, lang: document.documentElement.lang || '' };
