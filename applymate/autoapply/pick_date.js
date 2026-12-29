// A calendar that only takes clicks: go to the year and month, then click the day (day 1 when only a month is known).
async (box, [year, month, day]) => {
  const SHORT = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'], wait = ms => new Promise(r => setTimeout(r, ms));
  const T = e => (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const seen = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden'; };
  const mon = t => /^[a-z]{3,9}\.?$/.test(t) ? SHORT.findIndex(m => t.startsWith(m) && t.length <= 10) : -1;
  const YEAR = /(?<!\d)(?:19|20)\d\d(?!\d)/, HEAD = /^[a-z]{3,9}\.?,? (19|20)\d\d$/;
  const leaves = root => [...root.querySelectorAll('*')].filter(e => !e.children.length && seen(e) && !/^(OPTION|SCRIPT|STYLE)$/.test(e.tagName));
  const click = e => { for (const k of ['mousedown', 'mouseup']) e.dispatchEvent(new MouseEvent(k, { bubbles: true })); e.click(); };
  const days = n => leaves(n).filter(e => /^\d{1,2}$/.test(T(e)));
  const up = (e, ok, most) => { for (let n = e?.parentElement, i = 0; n && n !== document.body && i < most; n = n.parentElement, i++) if (ok(n)) return n; return null; };
  const off = e => { const c = e.closest('button,td,[role=gridcell]') || e; return c.disabled || c.getAttribute('aria-disabled') === 'true' || /outside|disabled|other-month/i.test(`${c.className} ${e.className}`); };
  const monthMenu = s => s.options.length >= 12 && s.options.length <= 13 && [...s.options].filter(o => mon(T(o)) >= 0).length === 12;
  const pickIn = (s, i) => { s.selectedIndex = i; s.dispatchEvent(new Event('input', { bubbles: true })); s.dispatchEvent(new Event('change', { bubbles: true })); };
  // the open calendar: 12 months to pick from, or a month (as a heading or as menus) with its days under it
  const find = () => {
    const all = leaves(document.body), months = all.filter(e => mon(T(e)) >= 0);
    for (const m of months) {
      const n = up(m, x => new Set(months.filter(y => x.contains(y)).map(y => mon(T(y)))).size === 12, 7);
      if (n) { let p = n; for (let k = 0; k < 4 && p && !YEAR.test(T(p)); k++) p = p.parentElement; return p && p !== document.body ? { root: p, months: true } : null; }
    }
    for (const s of [...document.querySelectorAll('select')].filter(s => seen(s) && monthMenu(s))) {
      const root = up(s, n => days(n).length > 27, 6);
      if (root) return { root, menu: s, years: [...root.querySelectorAll('select')].find(x => x !== s && [...x.options].some(o => YEAR.test(T(o)))) };
    }
    // the deepest element that reads "May 2027"; some calendars write it in two pieces
    const heads = [...document.querySelectorAll('*')].filter(e => (e.textContent || '').length < 24 && HEAD.test(T(e)) && seen(e) && mon(T(e).split(/[ ,]/)[0]) >= 0);
    for (const head of heads.filter(e => !heads.some(x => x !== e && e.contains(x)))) {
      const root = up(head, n => days(n).length > 27, 6);
      if (root) return { root, head };
    }
    return null;
  };
  for (let i = 0; i < 260; i++) {
    const cal = find();
    if (!cal) return 'no calendar';
    const want = cal.months ? year * 12 : year * 12 + month - 1;
    let at;
    if (cal.menu) {
      const m = [...cal.menu.options].findIndex(o => mon(T(o)) === month - 1), y = cal.years ? [...cal.years.options].findIndex(o => T(o) === String(year)) : -1;
      if (cal.years && y < 0) return 'no year';
      if (y >= 0 && cal.years.selectedIndex !== y) { pickIn(cal.years, y); await wait(120); continue; }
      if (cal.menu.selectedIndex !== m) { pickIn(cal.menu, m); await wait(120); continue; }
      at = cal.years ? want : +(T(cal.root).match(YEAR) || [])[0] * 12 + month - 1;
    } else at = cal.months ? +(T(cal.root).match(YEAR) || [])[0] * 12 : +T(cal.head).match(YEAR)[0] * 12 + mon(T(cal.head).split(/[ ,]/)[0]);
    if (at === want) {
      if (cal.months) {
        const cell = leaves(cal.root).find(e => mon(T(e)) === month - 1);
        if (!cell) return 'no month';
        click(cell); await wait(300);
        const next = find();
        if (next && !next.months) continue;                      // now it shows the days
        return 'ok';
      }
      const d = day || 1, same = days(cal.root).filter(e => +T(e) === d && !off(e));
      const cell = d > 15 ? same[same.length - 1] : same[0];     // the last days of the month before can show first
      if (!cell) return 'no day';
      click(cell); await wait(250);
      const done = cal.root.isConnected && seen(cal.root) && [...(cal.root.parentElement || cal.root).querySelectorAll('button')].find(b => seen(b) && /^(ok|done|set)$/.test(T(b)));
      if (done) { click(done); await wait(200); }
      return 'ok';
    }
    const rx = want < at ? /prev|back|left|earlier/i : /next|forward|right|later/i;
    const navs = [...cal.root.querySelectorAll('button,a,[role=button]')].filter(b => seen(b) && !b.disabled);
    const says = b => `${b.getAttribute('aria-label') || ''} ${b.className} ${b.title} ${T(b)}`;
    const hits = navs.filter(b => rx.test(says(b)));
    const nav = (cal.months ? hits[0] : hits.find(b => !/year/i.test(says(b)))) || navs.find(b => (want < at ? /^[<‹«]$/ : /^[>›»]$/).test(T(b)));
    if (!nav) return 'no arrows';
    click(nav); await wait(60);
  }
  return 'too far';
}
