// Apply one fix to the live DOM of our own browser session.
// Called with args = { fixId, target: selector of the issue element, ops: PatchOp[] }.
// Only a fixed set of operations exists; nothing from the page or the model is evaluated as code.
const find = (selector) => {
  if (!selector || selector.includes('>>>')) return null;
  try { return document.querySelector(selector); } catch (e) { return null; }
};
const target = find(args.target);
// Each fix gets its own marker, so several fixes on one element can be re-tested separately.
if (target) target.setAttribute(`data-accessagent-fix-${args.fixId}`, '');
for (const op of args.ops) {
  if (op.op === 'add_css') {
    const style = document.createElement('style');
    style.setAttribute('data-accessagent-fix', args.fixId);
    style.textContent = op.css || '';
    (document.head || document.documentElement).appendChild(style);
    continue;
  }
  const el = find(op.selector);
  if (!el) return { ok: false, error: `element not found: ${op.selector}` };
  if (op.op === 'set_attributes') {
    for (const [name, value] of Object.entries(op.attributes || {})) {
      if (value === null) el.removeAttribute(name); else el.setAttribute(name, value);
    }
  } else if (op.op === 'set_text') {
    el.textContent = op.text || '';
  } else if (op.op === 'insert_html') {
    el.insertAdjacentHTML(op.position || 'beforebegin', op.html || '');
  } else {
    return { ok: false, error: `unknown operation ${op.op}` };
  }
}
return { ok: true, target_found: !!target };
