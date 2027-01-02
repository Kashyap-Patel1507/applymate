// ApplyMate: job feed + detail drawer, likes/hides, "did you apply?" prompt, copilot chat,
// document generation and status changes. Everything is delegated so it keeps working after the
// drawer content is swapped in without a page load.
(function () {
  const csrf = document.querySelector('meta[name="csrf"]').content;
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => [...(root || document).querySelectorAll(sel)];

  async function post(url, data) {
    const body = new URLSearchParams({ csrf, ...data });
    const r = await fetch(url, { method: 'POST', body, headers: { 'X-Requested-With': 'fetch' }, credentials: 'same-origin' });
    let j = {};
    try { j = await r.json(); } catch (e) { j = { ok: false, error: 'HTTP ' + r.status }; }
    if (!r.ok && j.ok !== false) j = { ok: false, error: j.error || ('HTTP ' + r.status) };
    return j;
  }
  // the card or drawer pane that an element belongs to (carries data-job / data-profile)
  const ctxOf = (el) => el.closest('[data-jobctx]');
  const jobUrl = (ctx, tail) => `/p/${ctx.dataset.profile}/job/${ctx.dataset.job}/${tail}`;
  const ctxsFor = (jobId) => $$(`[data-jobctx][data-job="${jobId}"]`);

  // ------------------------------------------------------------ "new jobs" bar
  const bar = $('[data-fresh]');
  if (bar) setInterval(async () => {
    if (document.hidden) return;
    try {
      const n = (await (await fetch('/fresh?after=' + bar.dataset.fresh)).json()).new;
      if (n) { bar.textContent = `${n} new job${n === 1 ? '' : 's'} found. Click to refresh`; bar.hidden = false; }
    } catch (e) { /* server restarting: try again next time */ }
  }, 30000);

  // ------------------------------------------------------------ other titles for the same work are being looked up
  const alike = $('[data-similar]');
  if (alike) {
    let tries = 0;
    const t = setInterval(async () => {
      let ready = false;
      try { ready = (await (await fetch(alike.dataset.similar)).json()).ready; } catch { /* try again */ }
      if (ready || ++tries > 20) {
        clearInterval(t);
        alike.hidden = true;
        if (ready && $('#drawer')?.hidden !== false) location.reload();      // not while a job is open
      }
    }, 2000);
  }

  // ------------------------------------------------------------ where the person is, by the computer's time zone
  try {
    const tz = 'tz=' + encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone || '');
    const has = () => document.cookie.split('; ').includes(tz);
    if (tz !== 'tz=' && !has()) {
      document.cookie = `${tz}; path=/; max-age=31536000; samesite=lax`;
      if (has() && $('[data-locate]')) location.reload();       // once: the list can start with their country now
    }
  } catch { /* no time zone: every country is shown */ }

  // ------------------------------------------------------------ detail drawer
  const drawer = $('#drawer'), paneBox = $('#pane');
  let current = null;   // the card whose details are open

  function setSel(id) {
    const u = new URL(location.href);
    if (id) u.searchParams.set('sel', id); else u.searchParams.delete('sel');
    history.replaceState(null, '', u);
  }
  function showDrawer() {
    drawer.hidden = false;
    document.body.classList.add('noscroll');
    requestAnimationFrame(() => drawer.classList.add('open'));
  }
  function closeDrawer() {
    drawer.classList.remove('open');
    document.body.classList.remove('noscroll');
    setTimeout(() => { drawer.hidden = true; }, 180);
    $$('.jcard.sel').forEach(c => c.classList.remove('sel'));
    current = null;
    setSel(null);
  }
  async function openCard(card, focus) {
    if (!drawer || !paneBox) { location.href = $('[data-open-link]', card).href; return; }
    $$('.jcard.sel').forEach(c => c.classList.remove('sel'));
    card.classList.add('sel');
    current = card;
    showDrawer();
    paneBox.classList.add('loading');
    try {
      const r = await fetch(card.dataset.open, { credentials: 'same-origin' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      paneBox.innerHTML = await r.text();
      paneBox.scrollTop = 0;
      initPane(paneBox);
      setSel(card.dataset.row);
      if (focus === 'copilot') {
        const cp = $('[data-copilot]', paneBox);
        if (cp) { cp.scrollIntoView({ block: 'start' }); $('textarea', cp).focus(); }
      } else if (focus === 'apply') {
        showChooser(paneBox);
      }
    } catch (e) {
      location.href = $('[data-open-link]', card).href;    // fall back to the full page
    } finally {
      paneBox.classList.remove('loading');
    }
  }
  document.addEventListener('click', (e) => {
    if (e.target.closest('[data-close]')) { e.preventDefault(); closeDrawer(); return; }
    const card = e.target.closest('.jcard[data-open]');
    if (!card) return;
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    const cp = e.target.closest('[data-open-copilot]');
    if (cp) { e.preventDefault(); openCard(card, 'copilot'); return; }
    const ap = e.target.closest('[data-open-apply]');
    if (ap) { e.preventDefault(); openCard(card, 'apply'); return; }
    const link = e.target.closest('[data-open-link]');
    if (link) { e.preventDefault(); openCard(card); return; }
    if (e.target.closest('a, button, select, input, textarea, label, .applyask')) return;
    openCard(card);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && drawer && !drawer.hidden) { closeDrawer(); return; }
    if (e.target.closest('input, textarea, select') || e.metaKey || e.ctrlKey) return;
    if (e.key !== 'j' && e.key !== 'k') return;
    const cards = $$('.jcard[data-open]');
    if (!cards.length) return;
    const i = current ? cards.indexOf(current) : -1;
    const next = cards[e.key === 'j' ? Math.min(cards.length - 1, i + 1) : Math.max(0, i - 1)];
    if (next && next !== current) { next.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); openCard(next); }
  });
  if (drawer && !drawer.hidden) {     // opened server-side via ?sel=
    document.body.classList.add('noscroll');
    drawer.classList.add('open');
    const sel = new URL(location.href).searchParams.get('sel');
    current = sel ? $(`.jcard[data-row="${sel}"]`) : null;
    if (current) current.classList.add('sel');
  }

  // ------------------------------------------------------------ like / hide (synced card <-> drawer)
  document.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-mark]');
    if (!b) return;
    e.preventDefault();
    const ctx = ctxOf(b), kind = b.dataset.mark, want = b.dataset.on === '1' ? '0' : '1';
    b.disabled = true;
    const res = await post(jobUrl(ctx, 'mark'), { [kind]: want });
    b.disabled = false;
    if (!res.ok) { b.title = 'Not saved: ' + res.error; return; }
    const on = !!res[kind];
    ctxsFor(ctx.dataset.job).forEach(c => $$(`[data-mark="${kind}"]`, c).forEach(x => {
      x.dataset.on = on ? '1' : '0';
      x.classList.toggle('on', on);
      x.setAttribute('aria-pressed', on ? 'true' : 'false');
      const l = $('.lbl', x);
      if (l) l.textContent = kind === 'liked' ? (on ? 'Liked' : 'Like') : (on ? 'Hidden' : 'Hide');
    }));
    if (kind === 'hidden') $$(`.jcard[data-row="${ctx.dataset.job}"]`).forEach(c => c.classList.toggle('gone', on));
  });

  // ------------------------------------------------------------ apply: choose your resume or one built for the job
  function showChooser(root) {
    const ch = $('[data-applychoose]', root);
    if (!ch) return;
    ch.hidden = false;
    const btn = $('[data-apply-open]', root);
    if (btn) btn.setAttribute('aria-expanded', 'true');
    ch.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }
  document.addEventListener('click', (e) => {
    const b = e.target.closest('[data-apply-open]');
    if (!b) return;
    const ch = $('[data-applychoose]', ctxOf(b));
    if (ch && !ch.hidden) { ch.hidden = true; b.setAttribute('aria-expanded', 'false'); } else showChooser(ctxOf(b));
  });
  document.addEventListener('click', async (e) => {
    const opt = e.target.closest('[data-apply-mode]');
    if (!opt) return;
    const ctx = ctxOf(opt), ch = opt.closest('[data-applychoose]');
    const status = $('.ac-status', ch), files = $('.ac-files', ch), mode = opt.dataset.applyMode;
    // open the tab now (inside the click) so pop-up blockers allow it; point it at the employer once ready
    const win = window.open('about:blank', '_blank');
    $$('[data-apply-mode]', ch).forEach(x => { x.disabled = true; x.classList.toggle('on', x === opt); });
    status.className = 'ac-status sm working';
    status.textContent = mode === 'tailored' ? 'Building your resume & cover letter for this job… (up to 5 minutes; keep this page open)' : 'Opening the application page…';
    const res = await post(jobUrl(ctx, 'apply'), { mode });
    $$('[data-apply-mode]', ch).forEach(x => { x.disabled = false; });
    if (!res.ok) {
      if (win) win.close();
      status.className = 'ac-status sm err';
      status.textContent = res.error || 'Something went wrong.';
      if (res.need_resume) {
        const a = document.createElement('a');
        a.href = `/p/${ctx.dataset.profile}/profile#resume`; a.textContent = ' Upload it now →';
        status.append(a);
      }
      return;
    }
    if (win) { win.opener = null; win.location.href = res.apply_url; } else window.open(res.apply_url, '_blank', 'noopener');
    status.className = 'ac-status sm ok';
    status.textContent = mode === 'tailored'
      ? 'Ready. The employer\'s page is open in a new tab. Attach these files. They are saved under Profile → Applications by company.'
      : 'The employer\'s page is open in a new tab. Attach your resume:';
    files.innerHTML = '';
    [['Resume PDF', res.resume_url], ['Cover letter PDF', res.cover_url]].forEach(([label, url]) => {
      if (!url) return;
      const a = document.createElement('a');
      a.className = 'btn sm'; a.href = url; a.textContent = '⬇ ' + label;
      files.append(a);
    });
    files.hidden = false;
    const ask = $('.applyask', ctx), sel = $('select[data-status]', ctx);
    if (ask && (!sel || ['new', 'saved'].includes(sel.value))) setTimeout(() => { ask.hidden = false; }, 1500);
  });
  // ------------------------------------------------------------ auto apply
  function showAuto(box, s) {
    if (s.state === 'review' && box.dataset.autoState === 'review' && $('.ac-review', box)) return;   // keep it steady while they read
    box.dataset.autoState = s.state || ''; box.dataset.busy = s.busy ? 1 : 0;
    box.className = 'ac-auto sm ' + (s.busy ? 'working' : s.state === 'submitted' ? 'ok' : 'err');
    box.textContent = (s.state === 'submitted' ? 'Applied. ' : '') + (s.note || '');
    const ctx = ctxOf(box), b = $('[data-auto]', ctx), link = (t, h) => { const a = document.createElement('a'); a.href = h; a.textContent = ' ' + t; box.append(a); };
    if (b) b.disabled = !!s.busy || s.state === 'submitted';
    if (s.open) link('Open auto apply →', s.open);
    if (s.state === 'needs_answers' || s.state === 'asking' || s.setup) link('Answer now →', `/p/${ctx.dataset.profile}/answers#new`);
    if (s.state === 'review') {
      box.className = 'ac-auto sm';
      const d = document.createElement('div'); d.className = 'ac-review';
      const list = document.createElement('dl');
      (s.answers || []).forEach(x => { const t = document.createElement('dt'), v = document.createElement('dd'); t.textContent = x.q; v.textContent = x.a; list.append(t, v); });
      const yes = document.createElement('button'), no = document.createElement('button');
      yes.className = 'btn primary'; yes.textContent = '✓ Submit'; no.className = 'btn ghost'; no.textContent = '✕ Cancel';
      [[yes, '1'], [no, '0']].forEach(([el, send]) => el.addEventListener('click', async () => {
        yes.disabled = no.disabled = true;
        const res = await post(jobUrl(ctx, 'auto/decide'), { send });
        d.remove(); box.dataset.autoState = 'sent';
        box.textContent = res.ok ? (send === '1' ? 'Sending…' : 'Cancelling…') : res.error;
      }));
      d.append(list, yes, ' ', no); box.append(d);
    }
    if (s.state === 'submitted') { const sel = $('select[data-status]', ctx); if (sel) sel.value = 'applied'; }
  }
  const watching = new WeakSet();
  async function watchAuto(box) {
    if (watching.has(box)) return;
    watching.add(box);
    const ctx = ctxOf(box);
    while (box.isConnected) {
      const s = await fetch(jobUrl(ctx, 'auto')).then(r => r.json()).catch(() => null);
      if (s) { showAuto(box, s); if (!s.busy) break; }
      await new Promise(r => setTimeout(r, 2000));
    }
    watching.delete(box);
  }
  document.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-auto]');
    if (!b) return;
    const ctx = ctxOf(b), box = $('[data-auto-state]', ctx), again = box.dataset.autoState === 'unconfirmed';
    if (again && !window.confirm('This may already have been sent. Did you check your email, and do you want to apply again?')) return;
    b.disabled = true;
    const res = await post(jobUrl(ctx, 'auto'), again ? { checked: '1' } : {});
    if (res.ok && res.open) location.href = res.open;
    else if (res.ok) watchAuto(box); else { showAuto(box, { state: 'refused', note: res.error, setup: res.setup }); }
  });
  const findBusy = () => $$('[data-auto-state][data-busy="1"]').forEach(watchAuto);
  findBusy();
  new MutationObserver(findBusy).observe(document.body, { childList: true, subtree: true });

  if (location.hash === '#apply') showChooser(document);

  // ------------------------------------------------------------ "did you apply?" after Apply
  document.addEventListener('click', (e) => {
    const a = e.target.closest('a[data-apply]');
    if (!a) return;
    const ctx = ctxOf(a);
    if (!ctx) return;                    // public board: no tracker
    const ask = $('.applyask', ctx);
    const sel = $('select[data-status]', ctx);
    const status = sel ? sel.value : 'new';
    if (ask && ['new', 'saved'].includes(status)) setTimeout(() => { ask.hidden = false; }, 1200);
  });
  document.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-applied]');
    if (!b) return;
    const ctx = ctxOf(b), ask = b.closest('.applyask');
    if (b.dataset.applied === 'no') { ask.hidden = true; return; }
    b.disabled = true;
    const res = await post(jobUrl(ctx, 'status'), { status: 'applied', note: 'marked from the Apply prompt' });
    if (res.ok) {
      ask.innerHTML = '<span class="ok">Saved as applied. Good luck! It\'s in your Applied list and tracker.</span>';
      ctxsFor(ctx.dataset.job).forEach(c => { const s = $('select[data-status]', c); if (s) s.value = 'applied'; });
      setTimeout(() => { ask.hidden = true; }, 3500);
    } else { b.disabled = false; ask.append(' ' + res.error); }
  });

  // ------------------------------------------------------------ status dropdown, sort select
  document.addEventListener('change', async (e) => {
    const sel = e.target.closest('select[data-status]');
    if (sel) {
      sel.disabled = true;
      const res = await post(`/p/${sel.dataset.profile}/job/${sel.dataset.job}/status`, { status: sel.value });
      sel.disabled = false;
      sel.title = res.ok ? 'Saved' : ('Not saved: ' + res.error);
      sel.classList.toggle('err', !res.ok);
      return;
    }
    const nav = e.target.closest('select[data-nav]');
    if (nav) { location.href = nav.value; return; }
    // filters apply as soon as they are changed
    const chip = e.target.closest('.fb-row > select, .fb-tick input');
    if (chip && chip.form) chip.form.submit();
  });

  // ------------------------------------------------------------ copilot
  const histKey = (ctx) => `cp:${ctx.dataset.profile}:${ctx.dataset.job}`;
  const loadHist = (ctx) => { try { return JSON.parse(sessionStorage.getItem(histKey(ctx)) || '[]'); } catch (e) { return []; } };
  function bubble(log, role, text, cls) {
    const d = document.createElement('div');
    d.className = `msg ${role} ${cls || ''}`;
    d.textContent = text;
    log.append(d); log.scrollTop = log.scrollHeight;
    return d;
  }
  function initPane(root) {
    const ctx = $('[data-jobctx]', root);
    const cp = ctx && $('[data-copilot]', ctx);
    if (!cp) return;
    const log = $('.cp-log', cp);
    log.innerHTML = '';
    loadHist(ctx).forEach(t => bubble(log, t.role, t.content));
  }
  async function ask(form, question) {
    const ctx = ctxOf(form), log = $('.cp-log', form.parentElement), btn = $('button', form), ta = $('textarea', form);
    question = (question || ta.value).trim();
    if (!question) return;
    const hist = loadHist(ctx);
    bubble(log, 'user', question);
    ta.value = '';
    const wait = bubble(log, 'assistant', 'Thinking…', 'pending');
    btn.disabled = true;
    const res = await post(jobUrl(ctx, 'ask'), { question, history: JSON.stringify(hist) });
    btn.disabled = false;
    wait.remove();
    if (!res.ok) { bubble(log, 'assistant', res.error || 'Something went wrong.', 'error'); return; }
    bubble(log, 'assistant', res.answer);
    hist.push({ role: 'user', content: question }, { role: 'assistant', content: res.answer });
    sessionStorage.setItem(histKey(ctx), JSON.stringify(hist.slice(-24)));
  }
  document.addEventListener('submit', (e) => {
    const f = e.target.closest('form[data-ask]');
    if (f) { e.preventDefault(); ask(f); }
  });
  document.addEventListener('keydown', (e) => {
    const ta = e.target.closest('form[data-ask] textarea');
    if (ta && e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); ask(ta.form); }
  });
  document.addEventListener('click', (e) => {
    const c = e.target.closest('[data-q]');
    if (c) ask($('form[data-ask]', c.closest('[data-copilot]')), c.dataset.q);
  });

  // ------------------------------------------------------------ resume & cover letter generation
  async function generate(box, instructions) {
    const status = $('.genstatus', box);
    const buttons = $$('[data-generate], [data-regen] button');
    const btn = $('[data-generate]', box);
    const hadDocs = btn && btn.textContent.trim() === 'Regenerate';
    buttons.forEach(b => { b.disabled = true; });
    btn && btn.classList.add('busy');
    status.className = 'genstatus working';
    status.textContent = 'Writing your resume & cover letter… (up to 5 minutes; keep this page open)';
    const res = await post(`/p/${box.dataset.profile}/job/${box.dataset.job}/generate`,
      { force: (hadDocs || instructions) ? '1' : '', instructions: instructions || '' });
    if (res.ok) {
      status.className = 'genstatus ok';
      status.textContent = `${res.reused ? 'Already generated' : 'Done'}: ATS coverage ${Math.round(res.coverage)}% ` +
        `(master ${Math.round(res.before)}%), parse ${res.parse_ok ? 'OK' : 'FAILED'}. Reloading…`;
      setTimeout(() => location.reload(), 700);
    } else {
      status.className = 'genstatus err';
      status.textContent = 'Could not generate: ' + (res.error || 'unknown error');
      buttons.forEach(b => { b.disabled = false; });
      btn && btn.classList.remove('busy');
    }
  }
  document.addEventListener('click', (e) => {
    const g = e.target.closest('[data-generate]');
    if (g) { e.preventDefault(); generate(g.closest('.docbtns')); }
  });
  document.addEventListener('submit', (e) => {
    const f = e.target.closest('form[data-regen]');
    if (!f) return;
    e.preventDefault();
    generate($(`.docbtns[data-job="${f.dataset.job}"]`), $('textarea', f).value);
  });

  document.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-copy]');
    if (!b) return;
    const pre = $('pre', b.closest('.cp'));
    try { await navigator.clipboard.writeText(pre.textContent); b.textContent = 'Copied'; }
    catch { getSelection().selectAllChildren(pre); b.textContent = 'Selected: press Cmd/Ctrl+C'; }
    setTimeout(() => { b.textContent = 'Copy'; }, 2000);
  });

  // ------------------------------------------------------------ questions that depend on another answer
  $$('form[data-adapt]').forEach(f => {
    const show = () => $$('[data-when]', f).forEach(l => {
      const on = f.elements[l.dataset.when];
      l.hidden = !!on && !JSON.parse(l.dataset.is).includes(on.value);
    });
    f.addEventListener('change', show); show();
  });

  // ------------------------------------------------------------ misc
  const sw = $('[data-switch-profile]');
  if (sw) sw.addEventListener('change', () => {
    const rest = location.pathname.match(/^\/p\/[^/]+\/(jobs|search|tracker|profile)/);
    location.href = `/p/${sw.value}/${rest ? rest[1] : 'jobs'}`;
  });
  $$('form:not([data-ask]) button[data-loading]').forEach(b => b.form && b.form.addEventListener('submit', () => {
    b.classList.add('busy'); b.textContent = b.dataset.loading;
  }));
  $$('.pane').forEach(initPane);
})();
