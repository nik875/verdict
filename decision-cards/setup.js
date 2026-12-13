'use strict';
/* Setup (SETUP-SPEC.md screens 2-4), production only. Runs before the deck is dealt, and resumes where the account left
   off: progress is kept on the server (/api/setup), so Safari and the installed app agree.

     welcome        Your name (required: the cards are for messages to that name, persona.py), Connect Google,
                    Connect Slack (then "Connect another workspace"), Continue
     install        how to Add to Home Screen from Safari, Continue (skipped inside the installed app)
     tutorial       once per account: a sample card that teaches the swipes (app.js runTutorial); nothing is sent.
                    The server is already backfilling what was just connected, so the first real cards are being
                    framed meanwhile
     notifications  last: Allow (the iOS permission prompt) or Not now (only in the installed app: Safari on iOS
                    has no push)

   Afterwards the avatar in the top bar opens the account panel: what's connected (connect or disconnect each), a
   Notifications switch (per account: off, nothing is delivered to any device; on, this device is asked and subscribed),
   Show tutorial, and Sign out.

   In dev mode (<html data-mode="dev">) there is no setup and no account panel: runSetup() returns at once. */
(() => {
  const ICON = {
    google: '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="#4285F4" d="M22.5 12.3c0-.8-.1-1.5-.2-2.2H12v4.2h5.9a5 5 0 0 1-2.2 3.3v2.7h3.5c2.1-1.9 3.3-4.7 3.3-8Z"/><path fill="#34A853" d="M12 23c3 0 5.5-1 7.2-2.7l-3.5-2.7c-1 .7-2.2 1.1-3.7 1.1-2.9 0-5.3-1.9-6.2-4.5H2.2v2.8A11 11 0 0 0 12 23Z"/><path fill="#FBBC05" d="M5.8 14.2a6.6 6.6 0 0 1 0-4.3V7.1H2.2a11 11 0 0 0 0 9.9l3.6-2.8Z"/><path fill="#EA4335" d="M12 5.4c1.6 0 3.1.6 4.2 1.7l3.2-3.2A11 11 0 0 0 2.2 7.1l3.6 2.8C6.7 7.3 9.1 5.4 12 5.4Z"/></svg>',
    slack: '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="#E01E5A" d="M5 15.2a2.1 2.1 0 1 1-2.1-2.1H5v2.1Zm1 0a2.1 2.1 0 0 1 4.2 0v5.2a2.1 2.1 0 1 1-4.2 0v-5.2Z"/><path fill="#36C5F0" d="M8.1 5a2.1 2.1 0 1 1 2.1-2.1V5H8.1Zm0 1a2.1 2.1 0 0 1 0 4.2H2.9a2.1 2.1 0 1 1 0-4.2h5.2Z"/><path fill="#2EB67D" d="M19 8.1a2.1 2.1 0 1 1 2.1 2.1H19V8.1Zm-1 0a2.1 2.1 0 0 1-4.2 0V2.9a2.1 2.1 0 1 1 4.2 0v5.2Z"/><path fill="#ECB22E" d="M15.9 19a2.1 2.1 0 1 1-2.1 2.1V19h2.1Zm0-1a2.1 2.1 0 0 1 0-4.2h5.2a2.1 2.1 0 1 1 0 4.2h-5.2Z"/></svg>',
    check: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    bell: '<svg class="bell" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15L6 16ZM10 20.5a2 2 0 0 0 4 0" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    share: '<svg class="ios-share" viewBox="0 0 24 24" aria-label="Share"><path d="M12 3v12M8 7l4-4 4 4M6 11H5a1 1 0 0 0-1 1v8a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-8a1 1 0 0 0-1-1h-1" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  };
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const standalone = () => matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const pushable = () => 'Notification' in window && 'serviceWorker' in navigator && 'PushManager' in window;

  async function call(path, body) {
    const r = await fetch(path, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (r.status === 401) { location.href = '/login?next=' + encodeURIComponent(location.pathname); throw new Error('Signed out'); }
    if (!r.ok) throw new Error(r.status);
    return r.json();
  }

  function screenFor(st) {
    if (!st.steps.welcome || !st.name) return 'welcome';   // an account from before the name was asked is asked once
    if (!st.steps.install && !standalone()) return 'install';
    if (!st.steps.tutorial && window.runTutorial) return 'tutorial';
    if (!st.steps.notifications && standalone() && pushable() && Notification.permission !== 'denied') return 'notifications';
    return null;
  }

  // Subscribe this device and hand the subscription to the server. One made for an older server key can't receive
  // (and a new subscribe() would throw), so it is replaced. Returns false when the server has no push set up.
  window.pushSubscribe = async function pushSubscribe() {
    const { key } = await call('/api/push/key');
    if (!key) return false;
    const reg = await navigator.serviceWorker.ready;
    const raw = Uint8Array.from(atob((key + '='.repeat((4 - key.length % 4) % 4)).replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
    let sub = await reg.pushManager.getSubscription();
    const had = sub && sub.options.applicationServerKey && new Uint8Array(sub.options.applicationServerKey);
    if (sub && !(had && had.length === raw.length && had.every((v, i) => v === raw[i]))) { await sub.unsubscribe(); sub = null; }
    sub = sub || await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: raw });
    await call('/api/push/subscribe', sub.toJSON());
    return true;
  };
  const subscribe = () => window.pushSubscribe();

  const REOPEN = 'verdict.account';   // set while a Connect from the panel is away at Google or Slack

  function account(st, error) {
    const btn = document.getElementById('avatar');
    if (!btn) return;
    btn.textContent = (st.user || '?').trim().charAt(0).toUpperCase();
    btn.hidden = false;
    let el = null;

    function close() {
      if (!el) return;
      const e = el; el = null;
      e.classList.add('out');
      setTimeout(() => e.remove(), 260);
      btn.focus();
    }

    function notifyNote() {
      if (st.notify === false) return 'Off on every device';
      if (!pushable()) return standalone() ? 'This device can’t show them' : 'Add Verdict to your Home Screen to get them';
      if (Notification.permission === 'denied') return 'Blocked for Verdict in this device’s settings';
      if (Notification.permission !== 'granted') return 'Not allowed on this device yet';
      return 'On';
    }

    function render() {
      const g = st.google, sl = st.slack;
      const sub = s => s ? `<small>${esc(s)}</small>` : '';
      const row = (key, icon, label, small, err) => `<div class="conn ${err ? 'bad' : 'done'}">${icon}<span><b>${esc(label)}</b>${sub(err ? 'Stopped working. Disconnect and connect it again.' : small)}</span><button type="button" class="conn-x" data-key="${esc(key)}">Disconnect</button></div>`;
      const add = (href, icon, label, on) => on
        ? `<a class="conn" href="${href}" data-away>${icon}<span><b>${label}</b></span></a>`
        : `<div class="conn off">${icon}<span><b>${label}</b><small>Not set up on this server yet</small></span></div>`;
      const ws = sl.workspaces;
      el.innerHTML = `
        <div class="setup-body">
          <button class="acct-close" type="button" aria-label="Close"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg></button>
          <div class="acct-who"><span class="avatar big" aria-hidden="true">${esc(btn.textContent)}</span><span><small>Signed in as</small><b>${esc(st.user)}</b></span></div>
          <h2>Connections</h2>
          <div class="conns">
            ${g.email ? row('google', ICON.google, 'Google', g.email, g.error) : g.offered === false ? '' : add('/auth/google/start', ICON.google, 'Connect Google', g.configured)}
            ${ws.map(w => row('slack:' + w.team_id, ICON.slack, w.name, 'Slack', w.error)).join('')}
            ${add(ws.length ? '/auth/slack/start?another=1' : '/auth/slack/start', ICON.slack, ws.length ? 'Connect another workspace' : 'Connect Slack', sl.configured)}
          </div>
          <h2>Notifications</h2>
          <div class="conns">
            <div class="conn ${st.notify !== false ? 'done' : ''}">${ICON.bell}<span><b>New cards</b><small>${esc(notifyNote())}</small></span><button type="button" class="switch" role="switch" aria-label="Notifications" aria-checked="${st.notify !== false}"><i></i></button></div>
          </div>
          <p class="setup-error" role="alert" ${error ? '' : 'hidden'}>${esc(error)}</p>
        </div>
        <div class="acct-foot">
          <button class="setup-primary acct-tut" type="button">Show tutorial</button>
          <form method="post" action="/logout"><button class="setup-primary acct-out" type="submit">Sign out</button></form>
        </div>`;
      el.querySelector('.acct-close').onclick = close;
      el.querySelector('.switch').onclick = async e => {
        const b = e.currentTarget, on = b.getAttribute('aria-checked') !== 'true';
        b.disabled = true; b.setAttribute('aria-checked', String(on));
        try {
          // turning it on is a tap, so this is where iOS lets us ask; a "no" still saves the choice for other devices
          if (on && pushable() && Notification.permission !== 'denied') {
            if (await Notification.requestPermission() === 'granted') await subscribe();
          }
          st.notify = (await call('/api/push/enabled', { on })).on; error = null;
        } catch (_) { error = 'Couldn’t change notifications. Try again.'; }
        render();
      };
      el.querySelector('.acct-tut').onclick = async () => {
        close();
        if (!window.runTutorial) return;
        try { await window.runTutorial(); } catch (_) {}
        window.restartDeck?.();
      };
      el.querySelectorAll('[data-away]').forEach(a => a.onclick = () => sessionStorage.setItem(REOPEN, '1'));
      el.querySelectorAll('.conn-x').forEach(b => b.onclick = async () => {
        if (!b.classList.contains('sure')) {   // the first tap asks, the second disconnects
          b.classList.add('sure'); b.textContent = 'Tap to confirm';
          setTimeout(() => { if (b.isConnected && !b.disabled) { b.classList.remove('sure'); b.textContent = 'Disconnect'; } }, 3000);
          return;
        }
        b.disabled = true; b.textContent = 'Disconnecting…';
        try { st = await call('/api/account/disconnect', { key: b.dataset.key }); error = null; }
        catch (e) { error = 'Couldn’t disconnect. Try again.'; }
        render();
      });
    }

    async function open() {
      if (el) return;
      el = document.createElement('section');
      el.className = 'setup acct in';
      el.setAttribute('role', 'dialog');
      el.setAttribute('aria-label', 'Account');
      document.getElementById('app').appendChild(el);
      render();
      el.querySelector('.acct-close').focus();
      try { st = await call('/api/setup'); if (el) render(); } catch (_) {}
    }

    btn.onclick = open;
    // the deck's keys (arrows, Space, X…) stay with the deck: none reach it while the panel is open
    document.addEventListener('keydown', e => { if (!el) return; e.stopPropagation(); if (e.key === 'Escape') close(); }, true);
    // back from a Connect started in the panel: show the panel again, with how it went
    if (sessionStorage.getItem(REOPEN) && st.steps.welcome) { sessionStorage.removeItem(REOPEN); open(); }
    else error = null;
  }

  window.runSetup = async function runSetup() {
    if (document.documentElement.dataset.mode === 'dev') return;
    document.querySelector('.stage-note')?.remove();
    document.getElementById('simPanel')?.remove();
    let st;
    try { st = await call('/api/setup'); } catch (_) { return; }   // can't reach it: show the deck, which says so
    if (st.mode !== 'live') return;

    const q = new URLSearchParams(location.search);
    let error = q.get('connect_error');
    account(st, error);
    if (q.has('connect_error') || q.has('connected')) history.replaceState(null, '', location.pathname);

    if (!screenFor(st)) {
      // already set up; in the installed app, keep its push subscription current without asking again
      if (standalone() && pushable() && Notification.permission === 'granted') subscribe().catch(() => {});
      return;
    }

    const app = document.getElementById('app');
    const el = document.createElement('section');
    el.className = 'setup';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-label', 'Set up Verdict');
    app.appendChild(el);
    app.classList.add('in-setup');

    return new Promise(resolve => {
      let poll = null, shown = null, name = st.name || '';   // what's typed survives the re-render when a connection lands
      // a step only counts once the server has it: a save lost (say, to a deploy restarting the server) would play the
      // tutorial again on the next load, so it is retried for a while before going on without it
      const done = async step => {
        for (let i = 0; ; i++) {
          try { st = await call('/api/setup', { step }); break; } catch (e) {
            if (e.message === 'Signed out' || i >= 8) { st.steps[step] = true; break; }
            await new Promise(r => setTimeout(r, 750 * (i + 1)));
          }
        }
        show();
      };

      function show() {
        const s = screenFor(st);
        clearInterval(poll); poll = null;
        if (!s) {
          el.classList.add('out');
          app.classList.remove('in-setup');
          setTimeout(() => el.remove(), 260);
          return resolve();
        }
        if (s === 'tutorial') return tutorial();
        el.hidden = false;
        app.classList.add('in-setup');
        if (s !== shown) { el.classList.remove('in'); void el.offsetWidth; el.classList.add('in'); shown = s; }
        ({ welcome, install, notifications })[s]();
      }

      function welcome() {
        const g = st.google, sl = st.slack, ws = sl.workspaces.filter(w => !w.error);
        const row = (icon, label, sub) => `<div class="conn done">${icon}<span><b>${esc(label)}</b>${sub ? `<small>${esc(sub)}</small>` : ''}</span><i class="ok">${ICON.check}Connected</i></div>`;
        const btn = (href, icon, label, on) => on
          ? `<a class="conn" href="${href}">${icon}<span><b>${label}</b></span></a>`
          : `<div class="conn off">${icon}<span><b>${label}</b><small>Not set up on this server yet</small></span></div>`;
        el.innerHTML = `
          <div class="setup-body">
            <h1>Welcome to Verdict</h1>
            <p class="setup-lede">${g.offered === false ? 'Connect your Slack workspaces' : 'Connect your Slack workspaces and Gmail'}</p>
            <label class="setup-name"><span>Your name</span><input type="text" autocomplete="name" autocapitalize="words" placeholder="First and last name" value="${esc(name)}" required></label>
            <div class="conns">
              ${g.connected ? row(ICON.google, 'Google', g.email) : g.offered === false ? '' : btn('/auth/google/start', ICON.google, 'Connect Google', g.configured)}
              ${ws.map(w => row(ICON.slack, w.name, 'Slack')).join('')}
              ${btn(ws.length ? '/auth/slack/start?another=1' : '/auth/slack/start', ICON.slack, ws.length ? 'Connect another workspace' : 'Connect Slack', sl.configured)}
            </div>
            <p class="setup-error" role="alert" ${error ? '' : 'hidden'}>${esc(error)}</p>
          </div>
          <button class="setup-primary" type="button">${standalone() && !st.steps.tutorial && window.runTutorial ? 'Continue to Tutorial' : 'Continue'}</button>`;
        const input = el.querySelector('.setup-name input'), go = el.querySelector('.setup-primary');
        const ready = () => { name = input.value; go.disabled = !name.trim(); };
        input.oninput = ready; ready();
        // a Connect leaves the page for Google or Slack: the name typed so far is saved first, so it's there on return
        el.querySelectorAll('a.conn').forEach(a => a.onclick = async ev => {
          if (!name.trim() || name.trim() === st.name) return;
          ev.preventDefault();
          try { st = await call('/api/setup/name', { name: name.trim() }); } catch (_) {}
          location.href = a.href;
        });
        go.onclick = async () => {
          if (!name.trim()) return input.focus();
          go.disabled = true;
          try { st = await call('/api/setup/name', { name: name.trim() }); name = st.name || name; }
          catch (_) { error = 'Couldn’t save your name. Try again.'; go.disabled = false; return show(); }
          error = null; done('welcome');
        };
        // an approval finished in another browser still shows up here
        poll = setInterval(async () => {
          try {
            const n = await call('/api/setup');
            const sig = x => JSON.stringify([x.google.connected, x.slack.workspaces.map(w => w.team_id)]);
            if (sig(n) !== sig(st)) { st = n; show(); }
          } catch (_) {}
        }, 3000);
      }

      // the sample card, on the deck itself; meanwhile the server is backfilling and framing the first real cards.
      // The setup screen stays hidden (and emptied) until the next one is drawn, so the old one never flashes back.
      async function tutorial() {
        el.hidden = true;
        el.innerHTML = '';
        shown = null;
        app.classList.remove('in-setup');
        try { await window.runTutorial({ setup: true }); } catch (_) {}
        done('tutorial');
      }

      function install() {
        el.innerHTML = `
          <div class="setup-body">
            <h1>Add Verdict to your Home Screen</h1>
            <p class="setup-lede">It opens like an app, and it can tell you when a decision is waiting.</p>
            <ol class="setup-steps">
              <li><span class="n">1</span><span>Tap ${ICON.share} <b>Share</b> in Safari’s toolbar</span></li>
              <li><span class="n">2</span><span>Scroll down and tap <b>Add to Home Screen</b></span></li>
              <li><span class="n">3</span><span>Tap <b>Add</b>, then open Verdict from your Home Screen</span></li>
            </ol>
          </div>
          <button class="setup-primary" type="button">Continue</button>`;
        el.querySelector('.setup-primary').onclick = () => done('install');
      }

      function notifications() {
        el.innerHTML = `
          <div class="setup-body">
            <h1>Turn on notifications</h1>
            <p class="setup-lede">Verdict lets you know when something needs your call.</p>
          </div>
          <div class="setup-actions">
            <button class="setup-primary" type="button">Allow notifications</button>
            <button class="setup-secondary" type="button">Not now</button>
          </div>`;
        const b = el.querySelector('.setup-primary'), later = el.querySelector('.setup-secondary');
        b.onclick = async () => {
          b.disabled = later.disabled = true;
          try { if (await Notification.requestPermission() === 'granted') await subscribe(); } catch (_) {}
          done('notifications');
        };
        later.onclick = () => { b.disabled = later.disabled = true; done('notifications'); };
      }

      show();
    });
  };
})();
