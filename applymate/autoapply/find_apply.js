// Reads every button and link on the page and tags the one that opens the application for THIS job.
([title, used]) => {
  const T = s => (s || '').replace(/\s+/g, ' ').trim(), W = s => new Set(T(s).toLowerCase().split(/[^\p{L}\p{N}]+/u).filter(x => x.length > 2));
  const want = W(title), found = [];
  document.querySelectorAll('[data-am-go]').forEach(e => e.removeAttribute('data-am-go'));
  for (const e of document.querySelectorAll('a,button,[role=button],[role=menuitem],input[type=button],input[type=submit]')) {
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    if (!r.width || !r.height || s.visibility === 'hidden' || e.disabled) continue;
    const text = T(e.innerText || e.value), aria = T(e.getAttribute('aria-label') || e.title), href = e.getAttribute('href') || '';
    const says = /^(apply|apply (now|here|online|today|manually|on company (web)?site)|apply (for|to) (this |the )?(job|role|position|opportunity)|start( your| my)? application|i.?m interested|postuler( maintenant| en ligne)?)[\s»›>→!.]*$/i;
    let score = says.test(text) ? 10 : says.test(aria) ? 8 : !text && /apply/i.test(aria) ? 5 : 0;
    if (!score) continue;
    if (/linkedin|indeed|facebook|google|seek|filter|whatsapp/i.test(text + ' ' + aria)) continue;
    if (e.closest('footer,[role=contentinfo]')) continue;
    // "Apply Now Wealth Planning Advisor" on a page about another job: never
    const named = [...W(aria.replace(/^(apply|postuler)( now| here| online| maintenant)?( for| to)?/i, ''))].filter(x => !['job', 'position', 'role', 'opens', 'new', 'tab', 'window', 'this', 'the', 'for'].includes(x));
    if (named.length) {
      const hit = named.filter(x => want.has(x)).length;
      if (hit < Math.max(1, Math.ceil(Math.min(named.length, want.size) * 0.8))) continue;
      score += 4;
    }
    if (/apply|postul/i.test(href)) score += 2;
    if (e.getAttribute('role') === 'menuitem') score += 6;              // a menu that "Apply now" just opened
    const key = e.tagName + '|' + (e.id || e.className) + '|' + href.split('?')[0];
    if (!used.includes(key)) found.push({ e, key, score, y: r.y + scrollY, text: text || aria });
  }
  found.sort((a, b) => b.score - a.score || a.y - b.y);
  // several unnamed Apply buttons far apart may be a list of other jobs: the first one belongs to the page itself
  if (!found.length) return null;
  found[0].e.setAttribute('data-am-go', '1');
  return { key: found[0].key, text: found[0].text };
}
