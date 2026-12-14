// Facts about the elements that need fixes. Called with args = { selectors: string[] }.
const parseAlpha = (c) => {
  const m = /rgba?\(([^)]+)\)/.exec(c || '');
  if (!m) return 0;
  const parts = m[1].split(/[\s,/]+/).filter(Boolean);
  return parts.length > 3 ? parseFloat(parts[3]) : 1;
};
const background = (el) => {
  for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
    const s = getComputedStyle(node);
    if (s.backgroundImage && s.backgroundImage !== 'none') return { color: null, image: true };
    if (parseAlpha(s.backgroundColor) > 0) return { color: s.backgroundColor, image: false };
  }
  return { color: 'rgb(255, 255, 255)', image: false };
};
const describe = (selector) => {
  let el = null;
  try { el = selector.includes('>>>') ? null : document.querySelector(selector); } catch (e) { el = null; }
  if (!el) return { selector, found: false };
  const s = getComputedStyle(el);
  const bg = background(el);
  const attrs = {};
  for (const a of el.attributes) {
    if (!a.name.startsWith('data-accessagent')) attrs[a.name] = a.value.slice(0, 300);
  }
  return {
    selector, found: true,
    tag: el.tagName.toLowerCase(),
    attrs,
    text: (el.innerText || el.textContent || '').trim().slice(0, 200),
    has_element_children: el.children.length > 0,
    natively_focusable: el.matches('a[href], button, input, select, textarea, summary, iframe'),
    color: s.color,
    background: bg.color,
    background_image: bg.image,
    font_size: parseFloat(s.fontSize) || 16,
    font_weight: parseInt(s.fontWeight, 10) || 400,
    nearby_text: ((el.closest('p, li, td, label, section, form, div') || el.parentElement || el)
      .innerText || '').trim().slice(0, 200),
  };
};
const h1 = document.querySelector('h1');
return {
  elements: args.selectors.map(describe),
  page: {
    title: document.title || '',
    h1: h1 ? (h1.innerText || '').trim().slice(0, 150) : '',
    lang: document.documentElement.getAttribute('lang') || '',
    text_sample: (document.body ? document.body.innerText : '').slice(0, 600),
    has_title_element: !!document.querySelector('head > title'),
  },
};
