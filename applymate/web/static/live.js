// The chat beside the application window.
(() => {
  const $ = id => document.getElementById(id), base = '/auto/' + document.body.dataset.token;
  const NAMES = { building: 'Getting ready', login: 'Waiting for you to sign in', filling: 'Filling in', asking: 'Needs an answer', help: 'Needs your help',
    paused: 'Paused', review: 'Check and submit', submitting: 'Sending', captcha: 'Solve the check in Chrome' };
  let shown = 0, nowKey = '';
  const el = (tag, text, cls) => { const e = document.createElement(tag); if (text) e.textContent = text; if (cls) e.className = cls; return e; };
  async function say(text) {
    if (!text.trim()) return;
    await fetch(base + '/say', { method: 'POST', body: new URLSearchParams({ text }) }).catch(() => null);
    tick();
  }
  function draw(s) {
    $('state').textContent = s.closed ? 'Finished' : NAMES[s.state] || 'Working';
    if (s.lines.length < shown) { $('log').textContent = ''; shown = 0; }
    s.lines.slice(shown).forEach(l => $('log').append(el('p', l.text, l.who)));
    if (s.lines.length !== shown) { shown = s.lines.length; $('log').scrollTop = $('log').scrollHeight; }
    $('pause').hidden = s.closed || ['paused', 'submitting', 'captcha'].includes(s.state);
    $('go').hidden = s.closed || !['paused', 'help'].includes(s.state);
    $('end').hidden = s.closed || ['submitting', 'captcha'].includes(s.state);
    const key = JSON.stringify([s.state, s.question, s.answers.length, s.closed]);
    if (key === nowKey) return;
    nowKey = key; const box = $('now'); box.textContent = '';
    setTimeout(() => { $('log').scrollTop = $('log').scrollHeight; }, 0);
    if (s.closed) return;
    if (s.question) {
      box.append(el('b', s.question.q));
      const row = el('div', '', 'live-opts');
      s.question.options.forEach(o => { const b = el('button', o, 'btn'); b.addEventListener('click', () => say(o)); row.append(b); });
      box.append(row);
    }
    if (s.state === 'review') {
      const list = el('dl');
      s.answers.forEach(x => list.append(el('dt', x.q), el('dd', x.a)));
      const yes = el('button', '✓ Submit', 'btn primary'); yes.addEventListener('click', () => { yes.disabled = true; say('Submit'); });
      box.append(yes, list);
    }
  }
  async function tick() { const s = await fetch(base + '/state').then(r => r.ok ? r.json() : null).catch(() => null); if (s) draw(s); }
  document.querySelectorAll('[data-say]').forEach(b => b.addEventListener('click', () => say(b.dataset.say)));
  $('chat').addEventListener('submit', e => { e.preventDefault(); const t = $('text').value; $('text').value = ''; say(t); });
  tick(); setInterval(tick, 1000);
})();
