'use strict';
/* Simulation panel. A thin client of /api/sim/* (server/app/simctl.py): it moves the simulated clock from deck change
   to deck change, steps back, reinstalls on a day, and shows what the pipeline did. Hidden unless the server answers. */
(() => {
  const $ = s => document.querySelector(s);
  const el = $('#simPanel');
  if (!el) return;
  const pane = $('#simPane'), tabBtns = [...el.querySelectorAll('.sim-tabs button')];
  const ctl = [...el.querySelectorAll('[data-ctl]')], date = $('#simDate'), installBtn = $('#simInstall'), resetBtn = $('#simReset');
  let tab = 'log', st = null, running = false, poll = null, lastDay = null;
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const ct = iso => new Date(iso).toLocaleString('en-US', { timeZone: 'America/Chicago', weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  const ctTime = iso => new Date(iso).toLocaleString('en-US', { timeZone: 'America/Chicago', weekday: 'short', hour: 'numeric', minute: '2-digit' });
  const day = d => new Date(d + 'T12:00:00Z').toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
  const get = p => fetch(p).then(r => r.ok ? r.json() : Promise.reject(r));
  const post = (p, b) => fetch(p, { method: 'POST', headers: { 'content-type': 'application/json' }, body: b ? JSON.stringify(b) : undefined })
    .then(async r => r.ok ? r.json() : Promise.reject(new Error((await r.json().catch(() => ({}))).detail || r.status)));

  function render() {
    if (!st) return;
    const busy = running || !!st.busy;
    ctl.forEach(b => b.disabled = busy || (b.dataset.ctl.startsWith('back') && !st.can_back));
    installBtn.disabled = resetBtn.disabled = date.disabled = busy;
    $('#simModel').textContent = st.model.calls ? `${st.model.name} · ${st.model.calls} calls · $${st.model.cost_usd.toFixed(2)}${st.model.cached ? ` · ${st.model.cached} from cache` : ''}` : st.model.name;
    resetBtn.textContent = `Reset to ${day(st.start_day)}`;
    date.min = st.range[0]; date.max = st.range[1];
    if (st.busy) { $('#simClock').textContent = st.busy[0].toUpperCase() + st.busy.slice(1) + '…'; $('#simSub').textContent = 'Running the pipeline'; return; }
    $('#simClock').textContent = st.now_local + ' CT';
    $('#simSub').textContent = `Day ${st.day_n} of ${st.days_available} in the data · installed ${day(st.installed_day)}${st.paused ? '' : ' · clock running'}`;
    const ah = st.ahead || {};
    const ahead = ah.state === 'running' ? ' · <i>working out the next event…</i>'
      : ah.state === 'ready' && ah.at ? ` · <i>next event ready (${esc(ctTime(ah.at))})</i>` : '';
    $('#simNext').innerHTML = (st.next ? `Next: <b>${esc(ctTime(st.next.at))}</b> · ${esc(st.next.what)}` : 'Nothing left in the data.') + ahead;
    if (lastDay !== st.installed_day) { date.value = st.installed_day; lastDay = st.installed_day; }
    $('#simHint').textContent = `Data runs ${day(st.range[0])} to ${day(st.range[1])}. Installs at 6 PM Central with that day's messages.`;
    paneHTML();
  }

  function paneHTML() {
    tabBtns.forEach(b => b.classList.toggle('on', b.dataset.tab === tab));
    const none = t => `<div class="sim-empty">${t}</div>`;
    if (tab === 'log') {
      pane.innerHTML = [...st.log].reverse().map(d => `<div class="sim-item ${d.kind}"><div class="t">${esc(ct(d.at))}${d.chat ? ' · ' + esc(d.chat) : ''}</div><b>${d.kind === 'add' ? '+' : '−'} ${esc(d.title)}</b><div class="why">${esc(d.reason)}</div></div>`).join('')
        || none('No deck changes yet. Step forward with Event or Day.');
    } else if (tab === 'cards') {
      const c = Object.entries(st.counts).map(([k, v]) => `${v} ${k}`).join(' · ');
      pane.innerHTML = none(esc(c) || 'No cards.') + st.cards.map(x => `<div class="sim-item"><b>${esc(x.title)}</b>
        <div class="why">${esc(x.chat)} · asked ${esc(ct(x.opened))}${x.versions > 1 ? ` · re-framed ${x.versions - 1}×` : ''}</div></div>`).join('');
    } else if (tab === 'outbox') {
      pane.innerHTML = st.outbox.map(o => `<div class="sim-item"><div class="t">${esc(ct(o.done_ts || o.execute_after))} · ${esc(o.kind)} → ${esc(o.target)} · ${esc(o.status)}</div>${esc(o.text).replace(/\n/g, '<br>')}${o.error ? `<div class="why">${esc(o.error)}</div>` : ''}</div>`).join('')
        || none('Nothing sent. Throw a card in the phone, then step forward: the send goes to the stubbed Slack or Gmail, never the real one.');
    } else {
      pane.innerHTML = st.pushes.map(p => `<div class="sim-item"><div class="t">${esc(ct(p.ts))} · ${esc(p.kind)}</div><b>${esc(p.title)}</b><div class="why">${esc(p.body)}</div></div>`).join('') || none('No pushes yet.');
    }
  }

  async function refresh() { try { st = await get('/api/sim/state'); } catch (_) { return; } render(); }
  const say = t => { $('#simSub').textContent = t; };

  async function run(path, body) {
    if (running) return;
    running = true; render();
    clearInterval(poll); poll = setInterval(refresh, 1200);
    let res = null, err = null;
    try { res = await post(path, body); } catch (e) { err = e; }
    clearInterval(poll); running = false;
    await refresh();
    if (typeof showSim === 'function') showSim();
    const reset = /install|reset/.test(path);
    if (typeof refreshDeck === 'function') reset && typeof start === 'function' ? start() : refreshDeck();
    if (err) { say(`Failed: ${err.message}`); return; }
    const d = res.deltas || [], add = d.filter(x => x.kind === 'add').length, rem = d.length - add;
    if (res.done) say(res.action === 'back' ? 'Nothing earlier to go back to.' : 'End of the data.');
    else if (!reset && res.action !== 'back' && !d.length) say('No deck change in the next 7 days.');
    else if (!reset && d.length) say(`${add ? `+${add} card${add > 1 ? 's' : ''}` : ''}${add && rem ? ', ' : ''}${rem ? `−${rem} card${rem > 1 ? 's' : ''}` : ''}`);
  }

  ctl.forEach(b => b.addEventListener('click', () => run('/api/sim/' + b.dataset.ctl)));
  installBtn.addEventListener('click', () => date.value && run('/api/sim/install', { day: date.value }));
  resetBtn.addEventListener('click', () => run('/api/sim/reset'));
  tabBtns.forEach(b => b.addEventListener('click', () => { tab = b.dataset.tab; render(); }));

  get('/api/sim/state').then(s => { st = s; el.hidden = false; render(); setInterval(() => { if (!running) refresh(); }, 4000); }).catch(() => {});
})();
