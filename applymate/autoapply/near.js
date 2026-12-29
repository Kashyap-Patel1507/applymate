// What can be clicked in the menu or calendar that belongs to one box. Buttons that move or send the form are never listed.
(box) => {
  const T = s => (s || '').replace(/\s+/g, ' ').trim();
  const seen = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden'; };
  const NEVER = /submit|apply|send|next step|save|continue|delete|remove|withdraw|finish|complete|postuler|soumettre|envoyer|suivant|sign|log ?in|log ?out|accept|agree|upload/i;
  document.querySelectorAll('[data-am-near]').forEach(e => e.removeAttribute('data-am-near'));
  const pops = [...document.querySelectorAll('[role=dialog],[role=listbox],[role=grid],[class*=calendar i],[class*=picker i],[class*=popper i],[class*=popover i],[class*=dropdown i]')].filter(seen);
  let own = box; for (let i = 0; i < 2 && own.parentElement && !/^(FORM|BODY)$/.test(own.parentElement.tagName); i++) own = own.parentElement;
  const at = box.getBoundingClientRect(), near = p => { const r = p.getBoundingClientRect(); return p.contains(box) || Math.abs(r.top - at.bottom) < 420 || Math.abs(r.bottom - at.top) < 420; };
  const out = [];
  for (const root of [own, ...pops.filter(near)])
    for (const e of root.querySelectorAll('button,a,td,li,option,[role=button],[role=option],[role=gridcell],[tabindex]')) {
      const says = T(`${e.getAttribute('aria-label') || ''} ${e.innerText || ''}`).slice(0, 60) || T(e.title || String(e.className)).slice(0, 40);
      if (e === box || !seen(e) || e.disabled || e.dataset.amNear || e.querySelector('button,[role=option],[role=gridcell]') || out.length >= 120) continue;
      if (e.type === 'submit' && e.form && (root === own || e.getAttribute('type')) || e.tagName === 'A' && /^(https?:|\/)/.test(e.getAttribute('href') || '') || NEVER.test(says)) continue;
      e.dataset.amNear = out.length;
      out.push({ n: out.length, says, kind: e.getAttribute('role') || e.tagName.toLowerCase() });
    }
  return out;
}
