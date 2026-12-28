// A calendar that only takes clicks: move to the year, then click the month (and day 1 when it shows days).
async (box, [year, month]) => {
  const SHORT = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'], wait = ms => new Promise(r => setTimeout(r, ms));
  const T = e => (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const seen = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden'; };
  const mon = t => /^[a-z]{3,9}\.?$/.test(t) ? SHORT.findIndex(m => t.startsWith(m) && t.length <= 10) : -1;
  const leaves = root => [...root.querySelectorAll('*')].filter(e => !e.children.length && seen(e) && !/^(OPTION|SCRIPT|STYLE)$/.test(e.tagName));
  const click = e => { for (const k of ['mousedown', 'mouseup']) e.dispatchEvent(new MouseEvent(k, { bubbles: true })); e.click(); };
  // the open calendar: the smallest box holding 12 months, or a "September 2024" heading with days under it
  const find = () => {
    const all = leaves(document.body), months = all.filter(e => mon(T(e)) >= 0);
    for (const m of months) for (let n = m.parentElement, i = 0; n && i < 7; n = n.parentElement, i++) {
      const got = new Set(months.filter(x => n.contains(x)).map(x => mon(T(x))));
      if (got.size === 12) { let p = n; for (let k = 0; k < 4 && p && !/(?<!\d)(19|20)\d\d(?!\d)/.test(T(p)); k++) p = p.parentElement; return p && p !== document.body ? { root: p, months: true } : null; }
    }
    const head = all.find(e => /^[a-z]{3,9}\.?,? (19|20)\d\d$/.test(T(e)) && mon(T(e).split(/[ ,]/)[0]) >= 0);
    for (let n = head?.parentElement, i = 0; n && i < 6; n = n.parentElement, i++)
      if (leaves(n).filter(e => /^\d{1,2}$/.test(T(e))).length > 27) return { root: n, months: false, head };
    return null;
  };
  for (let i = 0; i < 260; i++) {
    const cal = find();
    if (!cal) return 'no calendar';
    const all = leaves(cal.root), y = +(T(cal.months ? cal.root : cal.head).match(/(?<!\d)(?:19|20)\d\d(?!\d)/) || [])[0];
    const at = cal.months ? y * 12 : y * 12 + mon(T(cal.head).split(/[ ,]/)[0]), want = cal.months ? year * 12 : year * 12 + month - 1;
    if (at === want) {
      const cell = cal.months ? all.find(e => mon(T(e)) === month - 1) : all.find(e => T(e) === '1');
      if (!cell) return 'no month';
      click(cell); await wait(250); return 'ok';
    }
    const rx = want < at ? /prev|back|left|earlier/i : /next|forward|right|later/i;
    const nav = [...cal.root.querySelectorAll('button,a,[role=button]')].find(b => seen(b) && !b.disabled && rx.test(`${b.getAttribute('aria-label') || ''} ${b.className} ${b.title} ${T(b)}`))
      || [...cal.root.querySelectorAll('button,a,[role=button]')].find(b => seen(b) && (want < at ? /^[<‹«]$/ : /^[>›»]$/).test(T(b)));
    if (!nav) return 'no arrows';
    click(nav); await wait(60);
  }
  return 'too far';
}
