// Auto apply: the employer's page (live pictures; clicks and typing are passed on) and the chat, in one screen.
(() => {
  const $ = id => document.getElementById(id), root = $('ap'), shot = $('shot'), page = $('page'), menu = $('menu');
  const NAMES = { queued: 'Waiting to start', building: 'Building your resume', login: 'Sign in needed', filling: 'Filling in', asking: 'Needs your answer', help: 'Needs your help',
    paused: 'Paused', review: 'Your check', submitting: 'Sending', captcha: 'Solve the check', submitted: 'Application sent', unconfirmed: 'Check your email', cancelled: 'Stopped, not sent' };
  const STEP = { queued: 0, building: 0, login: 1, filling: 1, asking: 1, help: 1, paused: 1, review: 2, submitting: 3, captcha: 3, unconfirmed: 3, submitted: 4 };
  const YOURS = ['login', 'asking', 'help', 'review', 'captcha'];
  let token = root.dataset.token, info = {}, step = 0, shown = 0, partsKey = '', nowKey = '', closed = false, live = null, mouse = false;
  const el = (tag, text, cls) => { const e = document.createElement(tag); if (text) e.textContent = text; if (cls) e.className = cls; return e; };
  const down = () => { $('talk').scrollTop = $('talk').scrollHeight; };

  // ------------------------------------------------------------ the chat
  async function say(text) {
    if (!text.trim() || !token) return;
    await fetch(`/auto/${token}/say`, { method: 'POST', body: new URLSearchParams({ text }) }).catch(() => null);
    tick();
  }
  function parts(list) {
    const key = JSON.stringify(list);
    if (key === partsKey) return;
    partsKey = key; $('done').hidden = !list.length;
    const open = new Set([...$('parts').querySelectorAll('details[open]')].map(d => d.dataset.t));
    $('parts').textContent = '';
    list.forEach(p => {
      const d = el('details'), s = el('summary'), dl = el('dl');
      d.dataset.t = p.t; d.open = open.has(p.t);
      s.append(el('span', p.t), el('small', p.t === 'Documents' ? `${p.items.length} attached` : `${p.items.length} answer${p.items.length > 1 ? 's' : ''}`));
      p.items.forEach(x => dl.append(el('dt', x.q), el('dd', x.a)));
      d.append(s, dl); $('parts').append(d);
    });
  }
  function draw(s) {
    closed = !!s.closed && !['building', 'login', 'filling', 'asking', 'help', 'paused', 'review', 'submitting', 'captcha'].includes(s.state);   // the result comes last
    const ended = closed && !['submitted', 'unconfirmed', 'cancelled'].includes(s.state);
    $('state').textContent = ended ? 'Not sent' : NAMES[s.state] || 'Working';
    $('state').className = 'pill ' + (s.state === 'submitted' ? 'seen' : ended || YOURS.includes(s.state) || s.state === 'unconfirmed' ? 'dead' : ['paused', 'cancelled'].includes(s.state) ? '' : 'time');
    if (s.state in STEP) step = STEP[s.state];
    [...$('steps').children].forEach((li, i) => { li.className = 'pill ' + (i < step ? 'seen' : i === step ? 'time' : ''); if (i === step) li.setAttribute('aria-current', 'step'); else li.removeAttribute('aria-current'); });
    if (s.lines.length < shown) { $('log').textContent = ''; shown = 0; }
    s.lines.slice(shown).forEach(l => $('log').append(el('p', l.text, l.who)));
    if (s.lines.length !== shown) { shown = s.lines.length; down(); }
    parts(s.parts || []);
    $('pause').hidden = closed || ['paused', 'submitting', 'captcha'].includes(s.state);
    $('go').hidden = closed || !['paused', 'help'].includes(s.state);
    $('end').hidden = closed || ['submitting', 'captcha'].includes(s.state);
    $('back').hidden = !closed;
    $('waiting').textContent = closed ? s.note : NAMES[s.state] || 'Working';
    $('wait').classList.toggle('over', closed);
    who();
    const key = JSON.stringify([s.state, s.question, closed]);
    if (key === nowKey) return;
    nowKey = key; const box = $('now'); box.textContent = '';
    if (closed) return down();
    if (s.question) {
      const card = el('div', '', 'ap-card'), row = el('div', '', 'live-opts');
      card.append(el('h3', s.question.q));
      s.question.options.forEach(o => { const b = el('button', o, 'btn'); b.addEventListener('click', () => say(o)); row.append(b); });
      if (!s.question.options.length) card.append(el('p', 'Type your answer below.'));
      card.append(row); box.append(card);
    }
    if (s.state === 'review') {
      const card = el('div', '', 'ap-card'), yes = el('button', 'Submit application', 'btn primary');
      yes.addEventListener('click', () => { yes.disabled = true; say('Submit'); });
      card.append(el('h3', 'Ready for your check'), el('p', 'Look over the form on the left. Nothing is sent until you submit.'), yes); box.append(card);
    }
    down();
  }
  async function tick() {
    if (!token) {
      const s = await fetch(root.dataset.poll).then(r => r.json()).catch(() => null);
      if (!s) return;
      token = s.token || '';
      if (token) start(); else if (!s.busy) location.href = root.dataset.poll.replace(/\/auto$/, '');
      else { $('state').textContent = $('waiting').textContent = 'Waiting to start'; }
      return;
    }
    const s = await fetch(`/auto/${token}/state`).then(r => r.ok ? r.json() : null).catch(() => null);
    if (s) draw(s);
  }
  document.querySelectorAll('[data-say]').forEach(b => b.addEventListener('click', () => say(b.dataset.say)));
  $('chat').addEventListener('submit', e => { e.preventDefault(); const t = $('text').value; $('text').value = ''; say(t); });

  // ------------------------------------------------------------ the page
  let todo = [], sending = false;
  async function flush() {                       // one request at a time, so nothing arrives out of order
    if (sending) return;
    sending = true;
    while (todo.length) {
      const now = todo.splice(0, 100);
      await fetch(`/auto/${token}/do`, { method: 'POST', body: JSON.stringify(now) }).catch(() => null);
    }
    sending = false;
  }
  const send = o => { if (token && !closed) { todo.push(o); flush(); } };
  const mine = () => info.can && !info.shown && !closed;
  const at = e => { const r = shot.getBoundingClientRect(); return { x: (e.clientX - r.left) / r.width, y: (e.clientY - r.top) / r.height }; };
  function who() {
    const w = $('whose');
    w.textContent = closed ? '' : info.shown ? 'Open in Chrome' : info.can ? 'You can use this page' : info.url ? 'ApplyMate is working here' : '';
    w.hidden = !w.textContent; w.className = 'pill ' + (info.shown || info.can ? 'dead' : 'time');
    page.classList.toggle('mine', !!mine());
    $('chrome').hidden = closed || !info.url;
    $('chrome').textContent = info.shown ? 'Bring it back here' : 'Open in Chrome';
    $('hint').textContent = info.hint || ''; $('hint').hidden = !info.hint;
  }
  function choices(m) {
    menu.hidden = !m; menu.textContent = '';
    if (!m) return;
    const r = shot.getBoundingClientRect(), p = page.getBoundingClientRect(), top = r.top - p.top + (m.y + m.h) * r.height;
    menu.style.left = `${Math.max(0, r.left - p.left + m.x * r.width)}px`; menu.style.minWidth = `${m.w * r.width}px`;
    const room = p.height - top;
    menu.style.maxHeight = `${Math.max(140, Math.min(320, room - 8))}px`;
    menu.style.top = `${room < 150 ? Math.max(0, p.height - 160) : top}px`;
    m.options.forEach((o, i) => {
      const b = el('button', o.t || '(empty)'); b.type = 'button'; b.setAttribute('role', 'option'); b.setAttribute('aria-selected', o.on); b.disabled = o.off;
      b.addEventListener('click', () => { send({ k: 'pick', i }); choices(null); shot.focus(); }); menu.append(b);
    });
    (menu.querySelector('[aria-selected=true]:not(:disabled)') || menu.querySelector('button:not(:disabled)'))?.focus();
  }
  menu.addEventListener('keydown', e => {
    const all = [...menu.querySelectorAll('button:not(:disabled)')], i = all.indexOf(document.activeElement);
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); all[Math.max(0, Math.min(all.length - 1, i + (e.key === 'ArrowDown' ? 1 : -1)))]?.focus(); }
    else if (e.key === 'Escape') { send({ k: 'pick' }); choices(null); shot.focus(); }
    else if (e.key.length === 1 && e.key !== ' ') all.find((b, n) => n > i && b.textContent.toLowerCase().startsWith(e.key.toLowerCase()))?.focus();
  });
  shot.addEventListener('pointerdown', e => { e.preventDefault(); shot.focus(); if (!mine() || e.button) return; mouse = true; shot.setPointerCapture(e.pointerId); send({ k: 'down', ...at(e), c: e.detail || 1 }); });
  shot.addEventListener('pointerup', e => { if (!mouse) return; mouse = false; send({ k: 'up', ...at(e), c: e.detail || 1 }); });
  let moved = 0;
  shot.addEventListener('pointermove', e => { if (!mine() || Date.now() - moved < (mouse ? 25 : 90)) return; moved = Date.now(); send({ k: 'move', ...at(e) }); });
  let wheel = null;
  shot.addEventListener('wheel', e => {
    if (!mine()) return;
    e.preventDefault();
    if (wheel) { wheel.dx += e.deltaX; wheel.dy += e.deltaY; return; }
    wheel = { k: 'wheel', ...at(e), dx: e.deltaX, dy: e.deltaY };
    setTimeout(() => { send(wheel); wheel = null; }, 30);
  }, { passive: false });
  shot.addEventListener('keydown', e => {
    if (!mine() || e.isComposing) return;
    if (e.key === 'Escape' && e.shiftKey) { e.preventDefault(); $('text').focus(); return; }
    const cmd = e.metaKey || e.ctrlKey;
    if (cmd && !/^[azAZ]$|^(Arrow|Backspace|Delete)/.test(e.key)) return;       // paste has its own event; the rest is the browser's
    if (!cmd && e.key.length === 1) { e.preventDefault(); send({ k: 'text', t: e.key }); return; }
    if (!/^(Enter|Tab|Backspace|Delete|Escape|Home|End|PageUp|PageDown|Arrow(Up|Down|Left|Right)|[azAZ])$/.test(e.key)) return;
    e.preventDefault();
    send({ k: 'key', t: [e.shiftKey && 'Shift', e.altKey && 'Alt', e.ctrlKey && 'Control', e.metaKey && 'Meta', e.key.length === 1 ? e.key.toLowerCase() : e.key].filter(Boolean).join('+') });
  });
  document.addEventListener('paste', e => { if (document.activeElement !== shot || !mine()) return; e.preventDefault(); const t = e.clipboardData.getData('text'); if (t) send({ k: 'paste', t }); });
  $('chrome').addEventListener('click', () => send({ k: info.shown ? 'back' : 'chrome' }));
  const fit = () => { const w = page.clientWidth, h = page.clientHeight; if (w && h) { const f = Math.max(1, 820 / w); send({ k: 'size', w: w * f, h: h * f }); } };
  let fitting;
  new ResizeObserver(() => { clearTimeout(fitting); fitting = setTimeout(fit, 200); }).observe(page);

  function start() {
    fit();
    live = new EventSource(`/auto/${token}/live`);
    live.onmessage = e => { shot.src = 'data:image/jpeg;base64,' + e.data; shot.hidden = false; $('wait').hidden = true; };
    live.addEventListener('info', e => { const was = JSON.stringify(info.menu); info = JSON.parse(e.data);
      if (info.url) try { $('url').textContent = new URL(info.url).host + new URL(info.url).pathname.replace(/\/$/, ''); } catch { /* about:blank */ }
      if (JSON.stringify(info.menu) !== was) choices(info.menu); who(); });
    live.addEventListener('end', () => { live.close(); info = { url: info.url }; choices(null); tick(); });
  }
  if (token) start();
  tick(); setInterval(() => { if (!closed) tick(); }, 1000);
})();
