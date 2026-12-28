// Lists every question on the page and tags its controls with data-am so they can be filled in later.
() => {
  const T = s => (s || '').replace(/\s+/g, ' ').trim();
  const seen = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const byId = ids => T((ids || '').split(' ').map(i => document.getElementById(i)?.innerText || '').join(' '));
  const own = e => T(e.labels && e.labels[0] ? e.labels[0].innerText : '') || byId(e.getAttribute('aria-labelledby')) || T(e.getAttribute('aria-label'));
  const STAR = /[*✱]/;
  // the text around a control: climb until there is some text that isn't one of its options
  const around = (els, options) => {
    let n = els[0];
    while (n && !els.every(e => n.contains(e))) n = n.parentElement;
    for (let up = 0; n && up < 7; up++, n = n.parentElement) {
      if (n.tagName === 'FORM' || n.tagName === 'BODY') break;
      const lg = n.tagName === 'FIELDSET' && n.querySelector('legend');
      let t = T(lg ? lg.innerText : n.innerText);
      for (const o of [...options].sort((a, b) => b.length - a.length)) if (o) t = t.replace(o, ' ');
      t = T(t.replace(/Select\.\.\.|Start typing\.\.\./g, ' '));
      if (t.replace(/[^\p{L}]/gu, '').length > 2) return [t.slice(0, 700), n];
    }
    return ['', els[0].parentElement];
  };
  const must = (els, label, box) => els.some(e => e.required || e.getAttribute('aria-required') === 'true') || STAR.test(label) ||
    !!(box && box.querySelector && [...box.querySelectorAll('label,legend')].some(l => /(^|[_\s-])required/i.test(l.className) || STAR.test(l.innerText || '')));
  document.querySelectorAll('[data-am]').forEach(e => e.removeAttribute('data-am'));
  const out = [], used = new Set();
  const heads = [...document.querySelectorAll('h1,h2,h3,h4,h5,legend')].filter(h => seen(h) && T(h.innerText).length < 90);
  let n = 0;
  const add = (kind, els, label, box, options) => {
    const id = 'q' + n++;
    els.forEach((e, i) => { used.add(e); e.setAttribute('data-am', kind === 'radio' || kind === 'checks' || kind === 'buttons' ? id + '-' + i : id); });
    const e = els[0];
    let section = '';                                  // the heading this question sits under
    for (const h of heads) { if (h.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING) section = T(h.innerText); else break; }
    out.push({ id, kind, section: section.slice(0, 80), hint: T(e.placeholder).slice(0, 40), label: T(label), options: options || [], required: must(els, label, box),
      name: e.name || e.id || '', max: e.maxLength > 0 ? e.maxLength : 0, text: e.tagName === 'SELECT' && e.value ? T(e.selectedOptions[0]?.text) : '', value: kind === 'file' ? String(e.files?.length || '') : kind === 'radio' || kind === 'checks' ? (els.findIndex(x => x.checked || x.getAttribute('aria-checked') === 'true') >= 0 ? 'set' : '')
        : kind === 'buttons' ? (els.some(x => x.getAttribute('aria-pressed') === 'true' || /active|selected/i.test(x.className)) ? 'set' : '')
        : kind === 'check' ? (e.checked ? 'set' : '') : kind === 'combo' ? T(e.value) || T(e.closest('[class*=control]')?.querySelector('[class*=single-value],[class*=multi-value]')?.innerText) : T(e.value) });
  };
  const optText = e => own(e) || T(e.closest('label')?.innerText) || T(e.parentElement?.innerText) || e.value;
  // Yes / No written as two buttons
  document.querySelectorAll('button').forEach(b => {
    if (used.has(b) || !seen(b) || T(b.innerText) !== 'Yes') return;
    const no = [...b.parentElement.querySelectorAll('button')].find(x => T(x.innerText) === 'No');
    if (!no) return;
    b.parentElement.querySelectorAll('input').forEach(x => used.add(x));
    const [t, box] = around([b, no], ['Yes', 'No']);
    add('buttons', [b, no], t, box, ['Yes', 'No']);
  });
  // menus made from a button (Workday and others)
  document.querySelectorAll('button[aria-haspopup=listbox],[role=combobox]:not(input):not(select)').forEach(b => {
    if (used.has(b) || !seen(b) || b.closest('header,nav,footer') || SIDE(b)) return;
    const now = T(b.innerText), empty = !now || /^(select|choose|please select|--)/i.test(now);
    let t = T(b.labels && b.labels[0] ? b.labels[0].innerText : '') || byId((b.getAttribute('aria-labelledby') || '').split(' ').filter(i => i !== b.id).join(' ')), box = b.parentElement;
    if (!t) [t, box] = around([b], [now]);
    add('menu', [b], t, box);
    out[out.length - 1].value = empty ? '' : now;
    if (/required/i.test(b.getAttribute('aria-label') || '')) out[out.length - 1].required = true;
  });
  const all = [...document.querySelectorAll('input,select,textarea')].filter(e => !used.has(e) && e.type !== 'hidden' && !e.disabled
    && !/^(submit|button|reset|image|range|search|password)$/.test(e.type) && !/captcha/i.test(e.name + e.id) && !SIDE(e) && (e.getAttribute('aria-hidden') !== 'true' || e.type === 'radio' || e.type === 'checkbox'));
  for (const e of all) {
    if (used.has(e)) continue;
    if (e.type === 'file') {
      const [t] = around([e], []); add('file', [e], own(e).replace(/^(attach|choose file|upload).*$/i, '') || t || e.name || e.id, e.parentElement); continue;
    }
    if (e.type === 'radio' || e.type === 'checkbox') {
      let g = e.name ? all.filter(x => x.type === e.type && x.name === e.name) : [e];
      const fs = e.closest('fieldset');
      if (e.type === 'checkbox' && g.length === 1 && fs) {
        const f = [...fs.querySelectorAll('input[type=checkbox]')].filter(x => all.includes(x)); if (f.length > 1) g = f;
      }
      if (e.type === 'checkbox' && g.length === 1) {            // a list of short choices, each with its own name
        for (let i = 0, up = e.parentElement; i < 6 && up; i++, up = up.parentElement) {
          const inside = [...up.querySelectorAll('input:not([type=hidden]),select,textarea')];
          if (inside.some(x => x.type !== 'checkbox')) break;
          if (inside.length > 1) { if (inside.every(x => !used.has(x) && all.includes(x) && optText(x).length <= 60)) g = inside; break; }
        }
      }
      if (!g.some(x => seen(x) || seen(x.parentElement) || (x.labels && x.labels[0] && seen(x.labels[0])))) continue;
      const opts = g.map(optText);
      if (e.type === 'checkbox' && g.length === 1) {
        const [t, box] = around([e], [opts[0]]);
        add('check', [e], opts[0].length > 14 ? opts[0] : T(t + ' ' + opts[0]), e.closest('label') || box);
      } else { const [t, box] = around(g, opts); add(e.type === 'radio' ? 'radio' : 'checks', g, t, box, opts); }
      continue;
    }
    if (!seen(e) || (e.tabIndex < 0 && !own(e))) continue;
    const [t, box] = own(e) ? [own(e), e.closest('[class*=field],fieldset') || e.parentElement] : around([e], e.tagName === 'SELECT' ? [T(e.innerText), ...[...e.options].map(o => T(o.text))] : []);
    if (e.getAttribute('role') === 'spinbutton') { const [w] = around([e], [own(e)]); add('text', [e], T(w + ' ' + own(e)), box); continue; }
    if (e.tagName === 'SELECT') add('select', [e], t, box, [...e.options].filter(o => o.value && !/^(select|choose|--)/i.test(T(o.text))).map(o => T(o.text)));
    else if (e.getAttribute('role') === 'combobox' || e.getAttribute('aria-autocomplete') === 'list') {
      add('combo', [e], t, box);
      let up = e; for (let i = 0; i < 4 && up; i++) up = up.parentElement;      // the required mark can sit on a hidden twin
      if (up && up.querySelectorAll('input:not([type=hidden])').length <= 2 && up.querySelector('input[required]')) out[out.length - 1].required = true;
    }
    else add(e.tagName === 'TEXTAREA' ? 'long' : e.type === 'number' ? 'number' : e.type === 'date' || /pick date|yyyy/i.test(e.placeholder) ? 'date' : 'text', [e], t, box);
  }
  // text editors that aren't a real text box
  document.querySelectorAll('[contenteditable=true],[role=textbox]:not(input):not(textarea)').forEach(e => {
    if (used.has(e) || !seen(e) || SIDE(e) || e.parentElement.closest('[contenteditable=true]')) return;
    const [t, box] = own(e) ? [own(e), e.parentElement] : around([e], [T(e.innerText)]);
    add('long', [e], t, box); out[out.length - 1].value = T(e.innerText);
  });
  // which past job or school a question belongs to, so "Location" of an old job isn't answered with the home city
  const HIST = /\b(company|employer|job title|position title|school|university|college|degree)\b/i, ME = /first name|last name|full name|e-?mail/i;
  const at = q => document.querySelector(`[data-am="${q.id}"],[data-am="${q.id}-0"]`), els = out.map(at), count = {}, blocks = [];
  const names = xs => xs.map(x => x.label).filter(l => HIST.test(l) && l.length < 60);
  out.forEach((q, i) => {
    let block = null; q.history = false; q.context = '';
    for (let n = els[i]?.parentElement, up = 0; n && up < 9 && !/^(FORM|BODY|MAIN)$/.test(n.tagName); n = n.parentElement, up++) {
      const inside = out.filter((x, k2) => els[k2] && n.contains(els[k2]));
      if (inside.length > 14 || inside.some(x => ME.test(x.label)) || inside.some(x => x !== q && x.label === q.label && HIST.test(q.label))) break;
      const nm = names(inside); if (new Set(nm).size < nm.length) break;          // two jobs: too far out
      if (!inside.some(x => HIST.test(x.label) && x.label.length < 60)) continue;
      q.history = true; block = n;
      q.context = inside.filter(x => x !== q && x.value && x.value !== 'set' && /company|employer|title|school|university|degree|from|to\b|start|end|date/i.test(x.label))
        .map(x => { const e = at(x); return x.label.replace(/[*✱]/g, '') + ': ' + (e.tagName === 'SELECT' ? T(e.selectedOptions[0]?.text) : x.value); }).join('; ').slice(0, 300);
    }
    if (block && !blocks.includes(block)) blocks.push(block);
    q.block = blocks.indexOf(block);                       // which job or school, counted down the page
    const k = q.block + '|' + q.section + '|' + q.label; q.nth = count[k] = (count[k] || 0) + 1;
  });
  return out;
}
