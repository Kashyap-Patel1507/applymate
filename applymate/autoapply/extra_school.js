// The form repeats its education block. Tags the Remove button of one block that isn't the wanted school.
([ids, want, unwanted]) => {
  const T = s => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  document.querySelectorAll('[data-am-drop]').forEach(e => e.removeAttribute('data-am-drop'));
  const els = ids.map(i => document.querySelector(`[data-am="${i}"]`)).filter(Boolean);
  if (els.length < 2) return 'done';
  const JOB = /company|employer|job title|position title/i, rows = [];
  for (const e of els) {
    let block = e.parentElement;
    for (let n = block; n && n.tagName !== 'BODY'; n = n.parentElement) {
      if (els.some(x => x !== e && n.contains(x)) || [...n.querySelectorAll('label')].some(l => JOB.test(l.innerText))) break;
      block = n;
    }
    const says = T(block.innerText.slice(0, 0) + [...block.querySelectorAll('input,textarea,select')].map(x => x.tagName === 'SELECT' ? (x.value ? x.selectedOptions[0]?.text : '') : x.value).join(' | '));
    const score = want.filter(w => says.includes(w.toLowerCase())).length * 5 - unwanted.filter(w => says.includes(w.toLowerCase())).length * 3;
    const drop = [...block.querySelectorAll('button,a,[role=button]')].find(b => {
      const t = T(b.innerText), all = T([t, b.getAttribute('aria-label'), b.title, b.className, b.id, b.innerHTML.slice(0, 400)].join(' '));
      return (/^[x×✕]$/.test(t) || /remove|delete|trash|supprimer/.test(all)) && !/resume|file|experience|employment/.test(T(t + ' ' + b.getAttribute('aria-label')));
    });
    rows.push({ score, drop });
  }
  const keep = rows.reduce((a, b) => b.score > a.score ? b : a);
  const go = rows.filter(r => r !== keep && r.drop).pop();
  if (!go) return 'stuck';
  go.drop.setAttribute('data-am-drop', '1');
  return 'found';
}
