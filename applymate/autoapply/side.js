// Is this control part of a job alert, newsletter or search box, and not of the application?
e => {
  const RX = /job alerts?|similar jobs|newsletter|subscri|get notified|notify me|stay (connected|informed|in touch)|talent (community|network|pool)|search (for )?(jobs?|by|careers)|alertes? (d.)?emploi/i;
  if (/^(search)$/i.test(e.type) || e.closest('[role=search]')) return true;
  for (let n = e.parentElement, i = 0; n && i < 9 && n.tagName !== 'BODY'; n = n.parentElement, i++) {
    const fields = [...n.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]),select,textarea')];
    if (fields.length > 3 || fields.some(x => x.type === 'file' || x.type === 'password')) return false;
    const t = (n.innerText || '').trim();
    if (t.length > 700) return false;
    if (fields.length && n.querySelector('button,input[type=submit]') && RX.test(t + ' ' + fields.map(x => x.placeholder || '').join(' '))) return true;
  }
  return false;
}
