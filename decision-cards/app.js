'use strict';

/* =========================================================
   Data: the open cards, from the server (/api/deck)
   ========================================================= */
const CH = {
  slack:    { app: 'slack://open', label: 'Slack',    color: '#611f69', icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M9 4 7 20M17 4l-2 16M4 9h16M3.5 15h16"/></svg>' },
  linkedin: { app: 'linkedin://messaging', label: 'LinkedIn', color: '#0a66c2', icon: '<span class="in">in</span>' },
  discord:  { app: 'discord://-/channels/@me', label: 'Discord',  color: '#5865f2', icon: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M5 5h14a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-7l-4 3.5V17H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Z"/><circle cx="9" cy="11" r="1.4" fill="#5865f2"/><circle cx="15" cy="11" r="1.4" fill="#5865f2"/></svg>' },
  calendar: { label: 'Calendar', color: '#1e8e3e', icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><rect x="4" y="5.5" width="16" height="14.5" rx="2.5"/><path d="M4 10h16M8.5 3.5v4M15.5 3.5v4"/></svg>' },
  email:    { label: 'Email',    color: '#b5482f', icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linejoin="round"><rect x="3.5" y="5.5" width="17" height="13" rx="2"/><path d="m4 7 8 6 8-6"/></svg>' },
};
const KBD_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9.5 4.5 12 2l2.5 2.5"/><rect x="3" y="8" width="18" height="12" rx="2.5"/><path d="M7 12h.01M10.3 12h.01M13.7 12h.01M17 12h.01M8 16h8"/></svg>';
const CAL_PICK_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="5" width="17" height="15" rx="2.5"/><path d="M3.5 10h17M8 3v4M16 3v4"/></svg>';
const ASK_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M9.6 9.3a2.5 2.5 0 0 1 4.9.7c0 1.7-2.5 2.2-2.5 3.6M12 17h.01"/></svg>';
const ASK_BTN = `<button class="ask" type="button" aria-label="Ask a question about this">${ASK_SVG}</button>`;
const MIC_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>';

let DECISIONS = [];   // open cards, in the shape the deck draws (server/app/ui.py)
const DRAFTS = {};    // demo-only lookup of full drafts; from the server, an action's `what` is already the full text
let CALENDAR = {};    // busy blocks per local day: { 'YYYY-MM-DD': [{ s, e, t }] }, minutes from midnight Central
let SCHEDULING = true;   // false: no calendar connected (no Google), so there is no Remind me at all
let WORKING = false;   // live: the server is still reading messages or framing cards, so an empty deck isn't final yet
let NOW = { day: '', m: 0 };
let PROCESSED = null; // messages the app has read since install, for the end screen   // the server's clock (simulated in the demo), Central

async function api(path, body) {
  const r = await fetch(path, body === undefined ? { redirect: 'manual' } : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), redirect: 'manual',
  });
  // the API never redirects; a redirect is a gate in front of the server (Cloudflare Access on a self-hosted Mac)
  // whose session ran out: reload, so the page goes through its sign-in
  if (r.type === 'opaqueredirect') { location.reload(); throw new Error('Signed out'); }
  if (r.status === 401) {   // signed out (or the account was removed): back to the sign-in page
    location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search);
    throw new Error('Signed out');
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { const e = new Error(errText(data.detail)); e.status = r.status; e.detail = data.detail; throw e; }
  return data;
}
function errText(d) {
  if (!d) return 'Something went wrong. Try again.';
  if (typeof d === 'string') return d.charAt(0).toUpperCase() + d.slice(1);
  if (d.blocked) return d.blocked.join(' · ');
  if (d.unfilled) return 'Fill in ' + d.unfilled.join(', ');
  if (d.closed) return 'Already handled';
  return 'Something went wrong. Try again.';
}
async function loadDeck(fresh = false) {
  const r = await api(fresh ? '/api/deck?fresh=1' : '/api/deck');
  WORKING = !!r.working;
  SCHEDULING = r.scheduling !== false;
  document.querySelectorAll('.key-remind').forEach(e => { e.hidden = !SCHEDULING; });
  showProblems(r.problems || []);
  const [day, t] = r.now_local.split('T');
  NOW = { day, m: +t.slice(0, 2) * 60 + +t.slice(3, 5) };
  if (r.processed != null) PROCESSED = r.processed;
  return r.cards;
}
// a connection that needs fixing (a Slack grant that can't send, a revoked token): shown above the deck until it is
// fixed, and tapping it opens the account panel, where Reconnect is
function showProblems(ps) {
  const b = $('#fixBanner');
  b.hidden = !ps.length;
  if (ps.length) b.textContent = `${ps[0].label || 'An account'}: ${ps[0].error}`;
}
document.getElementById('fixBanner').addEventListener('click', () => document.getElementById('avatar').click());
async function loadCalendar() {
  CALENDAR = await api(`/api/calendar?start=${NOW.day}&days=7`);
}

/* =========================================================
   Helpers
   ========================================================= */
const $ = (s, r = document) => r.querySelector(s);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const wait = ms => new Promise(r => setTimeout(r, ms));
const nextFrame = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
const REDUCED = matchMedia('(prefers-reduced-motion: reduce)').matches;
const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const buzz = p => { try { const ua = navigator.userActivation; if (ua && !ua.hasBeenActive) return; navigator.vibrate && navigator.vibrate(p); } catch (_) {} };

function hue(name) { let h = 0; for (const c of name) h = (h * 31 + c.charCodeAt(0)) % 360; return h; }
function initials(name) { return name === 'You' ? 'You' : name.split(/\s+/).map(p => p[0]).slice(0, 2).join('').toUpperCase(); }
function badge(ch) { const c = CH[ch]; return `<span class="badge" style="background:${c.color}">${c.icon}</span>`; }
function corners() { return ''; }
const draftOf = a => a.msg ?? DRAFTS[a.what] ?? a.what;
function actionRow(a, i) {
  const isYou = a.who === 'You';
  const bg = isYou ? '#8a7d63' : `hsl(${hue(a.who)} 34% 40%)`;
  const line = a.msg != null ? a.msg.replace(/\s+/g, ' ') : a.what;
  return `<li class="act${a.msg != null ? ' edited' : ''}" data-act="${i}" role="button" tabindex="0" aria-label="See or edit what ${esc(isYou ? 'goes on your calendar' : a.who + ' receives')}">
      <span class="avatar${isYou ? ' you' : ''}" style="background:${bg}">${initials(a.who)}</span>
      <div class="act-main">
        <div class="act-who"><span class="act-name">${esc(isYou ? 'Your calendar' : a.who)}</span><span class="act-via">${badge(a.ch)}${CH[a.ch].label}${a.count ? ` · ${a.count} messages` : ''}${a.msg != null ? ' · <b class="act-edited">edited</b>' : ''}</span></div>
        <div class="act-what">${esc(line)}</div>${a.blocked ? `<div class="act-blocked">${esc(a.blocked)}</div>` : ''}
      </div>
      <span class="act-open" aria-hidden="true">›</span>
    </li>`;
}
function patternHTML() { return ''; }
const X_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg>';
const OUT_SVG = '<svg class="out" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 5h5v5M19 5l-8 8M17 14v4a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V8a1 1 0 0 1 1-1h4"/></svg>';
const BELL_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 20.5a2 2 0 0 0 4 0"/></svg>';
// Open thread: the "From X via Slack" line opens the source message in its own app when it's installed, otherwise
// on the web. It's greyed out on a card with no link (the sample card, or a Slack workspace since disconnected).
function frontHTML(d) {
  return `${corners(d)}
    <div class="body">
      <div class="top-actions">
        <button class="ta ta-dismiss" type="button" aria-label="Dismiss: handle it yourself, messages stay unread">Dismiss</button>
        ${SCHEDULING ? `<button class="ta ta-remind" type="button" aria-label="Remind me later with a calendar block">${BELL_SVG}Remind me</button>` : ''}
      </div>
      <button class="source open-thread" type="button"${d.source.open_url ? '' : ' disabled'} aria-label="${d.source.open_url ? 'Open the thread: ' : 'Open thread, not available: '}from ${esc(d.source.from)} via ${CH[d.source.ch].label}">${badge(d.source.ch)}<span>From <b>${esc(d.source.from)}</b> via ${CH[d.source.ch].label}${d.source.time ? ` · ${esc(d.source.time)}` : ''}</span>${OUT_SVG}</button>
      ${d.resolution ? `<div class="resolved"><div class="tag">No longer needs you</div><p>${esc(d.resolution)}</p></div>` : ''}
      <p class="summary lead">${esc(d.summary)}</p>
      ${d.error ? `<p class="card-error">${esc(d.error)}. Swipe to try again.</p>` : ''}
      <div class="mic-zone">
        <div class="aux">${ASK_BTN}<button class="kbd" type="button" aria-label="Type what you want">${KBD_SVG}</button></div>
        <button class="mic" type="button" aria-label="Hold to say what you want">${MIC_SVG}</button>
      </div>
    </div>`;
}
function optionHTML(d, side) {
  const o = d.options[side];
  return `${corners(d)}
    <div class="body">
      <div class="tag">${esc(o.short)}</div>
      <h2 class="title">${esc(o.title)}</h2>
      <p class="summary">${esc(o.summary)}</p>
      <div class="label">Proposed Sends</div>
      <ul class="actions">${o.actions.map((a, i) => actionRow(a, i)).join('')}</ul>
      <div class="mic-zone">
        <div class="aux">${ASK_BTN}<button class="kbd" type="button" aria-label="Type what you want">${KBD_SVG}</button></div>
        <button class="mic" type="button" aria-label="Hold to change this option">${MIC_SVG}</button>
      </div>
    </div>`;
}
// a card with no suggested options turns to this face: say or type what you want
function openHTML(d) {
  return `${corners(d)}
    <div class="body">
      <div class="tag">Your call</div>
      <h2 class="title">No suggested reply.</h2>
      <p class="summary">Hold the mic and say what you want to happen, or tap the keyboard to type it. Tap ? to ask about it first.</p>
      <div class="mic-zone">
        <div class="aux">${ASK_BTN}<button class="kbd" type="button" aria-label="Type what you want">${KBD_SVG}</button></div>
        <button class="mic" type="button" aria-label="Hold to say what you want">${MIC_SVG}</button>
      </div>
    </div>`;
}
function wildHTML(d, v, label, chain) {
  const quotes = (chain && chain.length ? chain : [v.transcript]).map(q => `<p>“${esc(q)}”</p>`).join('');
  return `${corners(d)}
    <button class="dismiss" type="button" aria-label="Close and go back">${X_SVG}</button>
    <div class="body">
      <div class="tag">${MIC_SVG} ${esc(label)}</div>
      <blockquote class="quote">${quotes}</blockquote>
      <h2 class="title">${esc(v.title)}</h2>
      <p class="summary">${esc(v.summary)}</p>
      <div class="label">Proposed Sends</div>
      <ul class="actions">${v.actions.map((a, i) => actionRow(a, i)).join('')}</ul>
      <div class="mic-zone">
        <div class="aux">${ASK_BTN}<button class="kbd" type="button" aria-label="Type a change">${KBD_SVG}</button></div>
        <button class="mic" type="button" aria-label="Hold to change this">${MIC_SVG}</button>
      </div>
    </div>`;
}

/* =========================================================
   Elements & state
   ========================================================= */
const app = $('#app'), table = $('#table'), deckSlot = $('#deck');
const listenEl = $('#listen'), listenText = $('#listenText'), listenLabel = $('#listenLabel'), listenMic = $('#listenMic'), wave = $('#wave');
const countEl = $('#count'), countNum = $('#countNum'), liveEl = $('#live');
let S = null;

/* ---------- Loader: the V draws in a spinning ring, then bursts open (styles.css .loader) ---------- */
const loader = $('#loader'), loaderText = $('#loaderText');
let loaderShownAt = performance.now(), loaderEnd = 0;
const loaderUp = () => !loader.hidden && !loader.classList.contains('out');
function showLoader(text, replay = false) {
  clearTimeout(loaderEnd);
  loaderText.textContent = text;
  if (loaderUp() && !replay) return;
  loader.hidden = true; void loader.offsetWidth;   // restarts the draw-in
  loader.classList.remove('out');
  loader.hidden = false;
  loaderShownAt = performance.now();
}
// The V gets to finish drawing first. Resolves halfway through the burst, so the first card deals in over its tail.
function hideLoader() {
  if (!loaderUp()) return Promise.resolve();
  const wait = Math.max(0, 620 - (performance.now() - loaderShownAt));
  return new Promise(res => {
    setTimeout(() => {
      loader.classList.add('out');
      app.classList.add('landing');
      loaderEnd = setTimeout(() => { loader.hidden = true; loader.classList.remove('out'); }, 1150);
      setTimeout(res, matchMedia('(prefers-reduced-motion: reduce)').matches ? 150 : 480);
    }, wait);
  });
}

function makeCard(kind, d, src) {
  const slot = document.createElement('div');
  slot.className = 'slot';
  slot.innerHTML = `<div class="card-wrap"><div class="lift"><div class="card">
      <section class="face front ${kind === 'wild' ? 'wild-face' : ''}"></section>
      <section class="face back pattern ${kind === 'wild' ? 'wild' : ''}"></section>
    </div></div></div>`;
  const c = {
    kind, d, slot, src,
    wrap: $('.card-wrap', slot), lift: $('.lift', slot), card: $('.card', slot),
    front: $('.front', slot), back: $('.back', slot),
    side: 'front', backSide: null, ry: 180, w: [0, 0, 0, 1], busy: true, anim: null,
  };
  c.front.innerHTML = kind === 'wild' ? wildHTML(d, src.v, src.label, src.chain) : frontHTML(d);
  c.back.innerHTML = patternHTML(kind === 'wild');
  table.appendChild(slot);
  if (kind !== 'wild') fitFace(c.front, 1);
  setCard(c, 180);
  attachDrag(c);
  return c;
}

/* =========================================================
   Motion. Everything is driven from JS so the face that is
   turned away is hidden at exactly 90° in every browser
   (no reliance on backface-visibility alone).
   ========================================================= */
function bezier(x1, y1, x2, y2) {
  const ax = 3 * x1 - 3 * x2 + 1, bx = 3 * x2 - 6 * x1, cx = 3 * x1;
  const ay = 3 * y1 - 3 * y2 + 1, by = 3 * y2 - 6 * y1, cy = 3 * y1;
  const X = s => ((ax * s + bx) * s + cx) * s, Y = s => ((ay * s + by) * s + cy) * s, dX = s => (3 * ax * s + 2 * bx) * s + cx;
  return t => {
    if (t <= 0) return 0; if (t >= 1) return 1;
    let lo = 0, hi = 1, s = t;
    for (let i = 0; i < 8; i++) { const e = X(s) - t; const d = dX(s); if (Math.abs(e) < 1e-6 || Math.abs(d) < 1e-6) break; s -= e / d; }
    if (!(s >= 0 && s <= 1) || Math.abs(X(s) - t) > 1e-4) { s = t; for (let i = 0; i < 24; i++) { if (X(s) < t) lo = s; else hi = s; s = (lo + hi) / 2; } }
    return Y(s);
  };
}
const EASE = {
  out: bezier(.2, .8, .2, 1), spring: bezier(.34, 1.45, .5, 1), deal: bezier(.2, .9, .25, 1.04),
  throw: bezier(.3, .55, .6, 1), inOut: bezier(.45, 0, .55, 1), settle: bezier(.22, 1.1, .36, 1), drop: bezier(.5, 0, .75, 0),
  pop: bezier(.22, 1.12, .36, 1), wind: bezier(.3, .7, .4, 1),
};

function setWrap(c, x = 0, y = 0, r = 0, s = 1) {
  c.w = [x, y, r, s];
  c.wrap.style.transform = `translate3d(${x}px, ${y}px, 0) rotate(${r}deg) scale(${s})`;
}
function setCard(c, ry) {
  c.ry = ry;
  c.card.style.transform = `rotateY(${ry}deg)`;
  const frontUp = Math.cos((ry * Math.PI) / 180) >= 0;
  if (c.frontUp !== frontUp) {
    c.frontUp = frontUp;
    c.front.style.visibility = frontUp ? '' : 'hidden';
    c.back.style.visibility = frontUp ? 'hidden' : '';
    c.front.setAttribute('aria-hidden', !frontUp); c.back.setAttribute('aria-hidden', frontUp);
  }
  const t = Math.abs(Math.sin((ry * Math.PI) / 180));
  (frontUp ? c.front : c.back).querySelector('.sheen')?.style.setProperty('opacity', (t * 0.85).toFixed(3));
}
// wrapEase: the card's travel may ease differently from its turn; bump: a detour added on top of that travel, rising
// and falling away smoothly (zero at both ends), so a turn can swing out and come back in one motion
function animate(c, { ry, wrap = [0, 0, 0, 1], ms = 560, ease = 'out', lift = false, wrapEase, bump }) {
  if (c.anim) c.anim.stop();
  const fn = EASE[ease] || EASE.out, wfn = EASE[wrapEase] || fn;
  const r0 = c.ry, r1 = ry === undefined ? c.ry : ry, w0 = c.w.slice(), w1 = wrap;
  if (lift && !REDUCED) { c.lift.classList.remove('lifting'); void c.lift.offsetWidth; c.lift.classList.add('lifting'); }
  return new Promise(res => {
    const t0 = performance.now();
    let raf = 0, done = false;
    const stop = () => { if (done) return; done = true; cancelAnimationFrame(raf); if (c.anim === handle) c.anim = null; res(); };
    const handle = { stop };
    c.anim = handle;
    const step = now => {
      if (done) return;
      const k = REDUCED ? 1 : clamp((now - t0) / ms, 0, 1), e = fn(k);
      setCard(c, r0 + (r1 - r0) * e);
      const we = wfn(k), b = bump && k < 1 ? Math.sin(Math.PI * k) : 0;
      setWrap(c, ...w0.map((v, i) => v + (w1[i] - v) * we + (bump ? bump[i] * b : 0)));
      if (k < 1) raf = requestAnimationFrame(step); else stop();
    };
    raf = requestAnimationFrame(step);
  });
}
// A spring, for motions that must end softly: the card turns to `ry` and its travel returns to 0, each pulled by a
// spring from where it is now at the speed it already has (deg/s, px/s), so a release carries straight on from the
// finger and nothing stops dead. Light damping on the turn lets it pass a few degrees and settle back.
const TURN_SPRING = { k: 140, d: 18 }, TRAVEL_SPRING = { k: 120, d: 19 };
function spring(c, { ry, vr = 0, vx = 0 }) {
  if (c.anim) c.anim.stop();
  let r = c.ry, x = c.w[0];
  return new Promise(res => {
    let raf = 0, done = false, t = performance.now();
    const stop = () => { if (done) return; done = true; cancelAnimationFrame(raf); if (c.anim === handle) c.anim = null; res(); };
    const handle = { stop };
    c.anim = handle;
    const step = now => {
      if (done) return;
      let dt = Math.min((now - t) / 1000, 1 / 20); t = now;
      for (; dt > 0; dt -= 1 / 240) {
        const h = Math.min(dt, 1 / 240);
        vr += (TURN_SPRING.k * (ry - r) - TURN_SPRING.d * vr) * h; r += vr * h;
        vx += (-TRAVEL_SPRING.k * x - TRAVEL_SPRING.d * vx) * h; x += vx * h;
      }
      const rest = Math.abs(ry - r) < .05 && Math.abs(vr) < .5 && Math.abs(x) < .05 && Math.abs(vx) < .5;
      setCard(c, rest ? ry : r);
      setWrap(c, rest ? 0 : x, 0, 0, 1);
      if (rest) stop(); else raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
  });
}
// soft limits: the card follows the finger less and less, never hitting a wall
const soft = (v, max) => max * Math.tanh(v / max);

function setBack(c, side) {
  if ((side === 'left' || side === 'right') && !c.d.options) side = 'open';   // nothing suggested: the open face
  if (c.backSide === side) return;
  c.backSide = side;
  c.back.classList.remove('pattern', 'wild');
  c.back.classList.toggle('remind-face', side === 'remind');
  c.back.classList.toggle('opt-left', side === 'left');
  c.back.classList.toggle('opt-right', side === 'right');
  c.back.classList.toggle('open-face', side === 'open');
  c.back.innerHTML = side === 'remind' ? remindHTML(c) : side === 'open' ? openHTML(c.d) : optionHTML(c.d, side);
  fitFace(c.back);
  c.frontUp = undefined; setCard(c, c.ry);
}

/* =========================================================
   Drag / swipe (pointer events: touch, pen and mouse)
   ========================================================= */
const FLIP_DRIFT = 60; // px a turning card travels toward the swipe, about at most
const FLIP_FOLLOW = .4; // and how far it follows the finger meanwhile, as a share of the drag
const FLIP_KICK = 1400; // px/s a turn starts out with toward the swipe, if it wasn't already moving
const PUSH_PX = 36;     // how far a card that can't go that way gives under the finger, about at most
const FLIP_PX = 80;    // past ~90° of turn commits a flip
const TURN_PX = 160;   // drag distance for a full 180° turn
const THROW_PX = 95;   // commit distance for a throw
const VEL = 0.5;       // px/ms flick velocity that also commits
const HOLD_MS = 180;   // mic must be held this long (and still) before listening

function attachDrag(c) {
  let id = null, x0 = 0, y0 = 0, dx = 0, dy = 0, samples = [], captured = false, holdT = null, onMic = false, axis = null;

  c.wrap.addEventListener('pointerdown', e => {
    let target = e.target;
    if (c.teaching) {                        // a touch always wins over the hint wiggle
      stopTeach(c);
      target = document.elementFromPoint(e.clientX, e.clientY) || target;  // card is now flat again
    }
    if (c.busy || S.locked || id !== null || L) return;
    if (S.wild && c !== S.wild) return;
    const btn = target.closest('button');
    if (btn && !btn.matches('.mic')) return;
    if (target.closest('input, select, textarea, label')) return;   // a field takes the touch, not the card
    id = e.pointerId; x0 = e.clientX; y0 = e.clientY; dx = dy = 0; captured = false; axis = null;
    c.dragged = false; c.dragging = true;
    samples = [{ t: e.timeStamp, x: e.clientX }];
    c.grabY = (e.clientY - c.wrap.getBoundingClientRect().top) / c.wrap.offsetHeight; // 0..1 for torque
    onMic = !!(btn && btn.matches('.mic')) && (!S.wild || c === S.wild);
    if (onMic) {
      e.preventDefault();
      btn.classList.add('holding');
      holdT = setTimeout(() => {
        holdT = null;
        if (id !== e.pointerId || Math.hypot(dx, dy) > 8 || c.busy || S.locked) return;
        id = null; c.dragging = false;     // the press becomes a voice hold
        micPointer = e.pointerId;
        startListen(c);
      }, HOLD_MS);
    }
  });

  c.wrap.addEventListener('pointermove', e => {
    if (e.pointerId !== id) return;
    dx = e.clientX - x0; dy = e.clientY - y0;
    if (!captured && Math.hypot(dx, dy) > 6) {
      captured = true; c.dragged = true;
      axis = Math.abs(dx) >= Math.abs(dy) * 0.7 ? 'x' : 'y';  // a scroll-like drag never flips
      clearTimeout(holdT); holdT = null;
      document.querySelectorAll('.mic.holding').forEach(m => m.classList.remove('holding'));
      try { c.wrap.setPointerCapture(id); } catch (_) {}
    }
    samples.push({ t: e.timeStamp, x: e.clientX });
    if (samples.length > 12) samples.shift();
    if (captured && axis === 'x') track(c, dx, dy);
  });

  const end = e => {
    if (e.pointerId !== id) return;
    id = null; c.dragging = false;
    const wasMic = onMic && holdT !== null;
    clearTimeout(holdT); holdT = null; onMic = false;
    if (micPointer === null) document.querySelectorAll('.mic.holding').forEach(m => m.classList.remove('holding'));
    try { c.wrap.releasePointerCapture(e.pointerId); } catch (_) {}
    if (!captured) { if (wasMic && e.type === 'pointerup') nudgeMic(c); return; }
    const last = samples[samples.length - 1];
    const first = samples.filter(s => last && last.t - s.t <= 120)[0];
    const vx = last && first && last.t > first.t ? (last.x - first.x) / (last.t - first.t) : 0;
    release(c, dx, dy, vx, e.type === 'pointercancel' || axis !== 'x');
    dx = dy = 0;
  };
  c.wrap.addEventListener('pointerup', end);
  c.wrap.addEventListener('pointercancel', end);
}

const sideRy = (side, c) => side === 'open' ? (c && c.openRy) || 180 : (side === 'left' || (side === 'remind' && c && isSched(c) && c.later.forSide === 'left') ? -180
  : side === 'front' ? 0 : 180);
const isSched = c => !!(c.later && c.later.mode === 'schedule');
const backTo = c => (c.side === 'remind' && isSched(c) ? c.later.forSide : 'front');
function intent(c, dir) {
  // the tutorial's sample card goes one way: right (accept), back, left (decline), then send the decline
  if (c.tut && ((c.side === 'front' && dir === 'left' && !c.tut.seenRight) || (c.side === 'right' && dir === 'right'))) return 'push';
  // nothing to send from the open face: the way it was turned it only gives a little; the other way turns it back
  if (c.side === 'open') return Math.sign(c.openRy) === (dir === 'right' ? 1 : -1) ? 'push' : 'back';
  if (c.side === 'remind') return 'back';
  // an edited option keeps that option's direction: same way sends, the other way goes back
  if (c.kind === 'wild') return !c.src.dir || c.src.dir === dir ? 'throw' : 'back';
  if (c.side === 'front') return 'flip';
  return c.side === dir ? 'throw' : 'back';
}

function track(c, dx, dy) {
  const dir = dx < 0 ? 'left' : 'right';
  const what = intent(c, dir);
  if (what === 'push') {
    setWrap(c, soft(dx * .5, PUSH_PX), 0, 0, 1);
    setCard(c, sideRy(c.side, c));
  } else if (what === 'back' && c.kind === 'wild') {
    const torque = (c.grabY ?? 0.5) < 0.5 ? 1 : -1;
    setWrap(c, dx, dy * 0.9, dx * 0.05 * torque);
    stamp(c, 0);
  } else if (what === 'throw') {
    // held to the finger: follows x and y, with torque from where it was grabbed
    const torque = (c.grabY ?? 0.5) < 0.5 ? 1 : -1;
    setWrap(c, dx, dy * 0.9, dx * 0.06 * torque);
    if (c.kind !== 'wild') setCard(c, c.side === 'left' ? -180 : 180);
    stamp(c, clamp(Math.abs(dx) / THROW_PX, 0, 1), dir);
  } else {
    if (what === 'flip' && dx !== 0) setBack(c, dir);
    const base = sideRy(c.side, c);
    // a flip turns the card and drifts it a little the way it's swiped, so the direction reads
    const k = Math.tanh(Math.abs(dx) / TURN_PX * 1.4) / Math.tanh(1.4);   // eases into the full turn
    setWrap(c, soft(dx * FLIP_FOLLOW, FLIP_DRIFT), 0, 0, 1);
    setCard(c, base + Math.sign(dx) * Math.min(k, 1) * 180);
    stamp(c, 0);
  }
}

function stamp(c, p, dir) {
  const st = (c.kind === 'wild' ? c.front : c.back).querySelector('.stamp');
  if (!st) return;
  st.style.opacity = (p * p).toFixed(3);
  st.style.transform = `translate(-50%, -50%) rotate(${dir === 'left' ? 8 : -8}deg) scale(${1.15 - p * 0.15})`;
}

async function release(c, dx, dy, vx, cancelled) {
  if (c.busy) return;
  const dir = dx < 0 ? 'left' : 'right';
  const what = intent(c, dir);
  const need = what === 'throw' ? THROW_PX : FLIP_PX;
  const flick = Math.abs(vx) > VEL && Math.sign(vx) === Math.sign(dx) && Math.abs(dx) > 24;
  if (what === 'push') {   // gives under the finger, then springs home: this face only sends what Chris says
    c.busy = true;
    await spring(c, { ry: sideRy(c.side, c), vx: vx * 1000 });
    c.busy = false;
    return c.tut ? tutNudge() : nudgeMic(c);
  }
  if (!cancelled && (Math.abs(dx) > need || flick)) {
    if (what === 'flip') return flip(c, dir, vx);
    if (what === 'back') return c.kind === 'wild' ? dismissWild(dir, dy) : flip(c, backTo(c), vx);
    return play(c, dir, dx, dy, vx);
  }
  c.busy = true;  // spring back
  stamp(c, 0);
  const base = sideRy(c.side, c);
  if (c.kind === 'wild' || REDUCED) await animate(c, { ry: c.kind === 'wild' ? 0 : base, ms: 420, ease: 'spring' });
  else await spring(c, { ry: base, vx: vx * 1000 * FLIP_FOLLOW });
  c.busy = false;
}

async function flip(c, to, vx = 0) {
  if (c.side === 'remind' && isSched(c) && to === c.later.forSide) return turnInPlace(c, to);
  if ((to === 'left' || to === 'right') && !c.d.options) { c.openRy = to === 'left' ? -180 : 180; to = 'open'; }
  c.busy = true;
  if (to !== 'front') setBack(c, to);
  const ry = sideRy(to, c);
  buzz(8);
  // a turn travels the way it was swiped (dragged, it carries on from where the finger left it), then settles
  const from = sideRy(c.side, c), dir = to === 'remind' || c.side === 'remind' ? 0 : Math.sign(ry - from);
  if (dir && !REDUCED) {
    // one motion, straight sideways: the card carries on the way it was swiped at the finger's speed (or a kick,
    // for a key or tap), swings out and drifts home, while the turn springs into place a few degrees past and back
    const swiped = Math.sign(vx) === dir ? Math.abs(vx) * 1000 * FLIP_FOLLOW : 0;
    const v = dir * Math.max(swiped, FLIP_KICK * Math.max(0, 1 - Math.abs(c.w[0]) / FLIP_DRIFT));
    const vr = dir * Math.min(Math.abs(vx) * 1000 * 180 / TURN_PX, 900);
    if (c.lift && !REDUCED) { c.lift.classList.remove('lifting'); void c.lift.offsetWidth; c.lift.classList.add('lifting'); }
    await spring(c, { ry, vr, vx: v });
  } else {
    await animate(c, { ry, ms: 600, lift: true });
  }
  c.side = to;
  c.busy = false;
  if (c.tut) return tutStep(c);
  announce(to === 'front' ? c.d.title : to === 'remind' ? 'Remind me: ' + remindWhen(c.later)
    : to === 'open' ? 'No suggested reply. Hold the mic or type what you want.' : `Option: ${c.d.options[to].title}. Swipe ${to} again to send.`);
}

const BLANK = /\[[^\[\]\n]{1,60}\]/g;   // same rule as the server's PLACEHOLDER
async function springBack(c) {
  stamp(c, 0);
  await animate(c, { ry: c.kind === 'wild' ? 0 : sideRy(c.side, c), wrap: [0, 0, 0, 1], ms: 420, ease: 'spring' });
  c.busy = false; S.locked = false;
}
// The card changed on the server (new messages re-drafted it) since it was dealt: nothing was sent.
// Show the new version from the front, so he chooses from what will actually go out.
// the card changed under Chris (new messages, or withdrawn): nothing was sent; show it as it is now. A withdrawn card
// says what resolved it and keeps the mic and keyboard, in case he still wants something done.
async function restale(c, d) {
  if (!d) try { d = await api(`/api/cards/${c.d.id}`); } catch (e) { toast(e.message); return springBack(c); }
  stamp(c, 0);
  if (d.state !== 'open' && d.state !== 'withdrawn') return retire(c);
  c.d = d; c.fills = null; c.later = null; c.pick = null;
  if (DECISIONS[S.i] && DECISIONS[S.i].id === d.id) DECISIONS[S.i] = d;
  c.front.innerHTML = frontHTML(d); fitFace(c.front, 1);
  c.backSide = null; setBack(c, 'right');
  c.side = 'front';
  await animate(c, { ry: 0, wrap: [0, 0, 0, 1], ms: 520, ease: 'spring' });
  c.busy = false; S.locked = false;
  toast(d.resolution ? 'Nothing was sent: this was resolved while you looked.' : 'New messages came in. Take another look.');
  announce(d.resolution ? `No longer needs you: ${d.resolution}` : `Updated: ${d.title}`);
}
// handled already, elsewhere or earlier (decided, dismissed, put off, expired): it leaves the deck and the next comes up,
// rather than sitting there refusing every swipe
async function retire(c) {
  c.busy = true; S.locked = true;
  stamp(c, 0);
  toast('Already handled. Moving on.');
  await animate(c, { wrap: [0, -app.clientHeight * 0.9, 0, 0.9], ms: 380, ease: 'throw' });
  c.slot.remove();
  if (c.kind === 'wild' && S.active) { const under = S.active.slot; under.classList.add('gone'); setTimeout(() => under.remove(), 450); }
  S.locked = false;
  advance();
}
const closed = e => e.status === 409 && e.detail && e.detail.closed;
async function play(c, dir, dx = 0, dy = 0, vx = 0) {
  c.busy = true; S.locked = true;
  let chosen = c.kind === 'wild' ? { ...c.src.v, viaVoice: true } : c.d.options[c.side];
  if (c.kind !== 'wild' && !c.pick && chosen.actions.some(a => a.ch === 'calendar')) {
    await springBack(c); return openSchedule(c, c.side);
  }
  // blanks left in the text he'll send, after any edits in the message editor
  const need = [...new Set(chosen.actions.flatMap(a => (a.msg ?? a.what).match(BLANK) || []))].filter(p => !(c.fills && c.fills[p]));
  const edits = Object.fromEntries(chosen.actions.map((a, i) => [i, a.msg]).filter(([, m]) => m != null));
  if (need.length) { await springBack(c); return openFill(c, need, dir); }
  let res;
  if (c.tut) res = { actions: chosen.actions };   // the tutorial's card: nothing goes to the server
  else try {
    res = await api(`/api/cards/${c.d.id}/decide`, c.kind === 'wild'
      ? { choice: 'proposal', proposal_id: c.src.v.id, fills: c.fills || null, edits }
      : { choice: c.side, fills: c.fills || null, edits, version: c.d.version, slot: c.pick || null });
  } catch (e) {
    if (c.pick) { c.pick = null; c.fills = null; }   // pick the time again next swipe
    if (e.status === 409 && e.detail && e.detail.stale != null) return restale(c);
    if (e.status === 409 && e.detail && e.detail.withdrawn) return restale(c, e.detail.withdrawn);
    if (closed(e)) return retire(c);
    toast(e.message); await springBack(c); return;
  }
  if (c.pick) res.actions = res.actions.map(a => a.ch === 'calendar' ? { ...a, what: `${pickWhen(c.pick)} · ${a.what}` } : a);
  chosen = { ...chosen, actions: res.actions.length ? res.actions : [{ ch: 'calendar', who: 'You', what: 'Nothing sent. You’ll handle it.' }] };
  const sgn = dir === 'left' ? -1 : 1;
  const w = app.clientWidth;
  const speed = Math.max(Math.abs(vx), 1.1);   // keep the throw's momentum
  const ms = clamp(Math.round((w * 1.1) / speed), 260, 420);
  stamp(c, 1, dir);
  buzz([10, 40, 16]);
  await animate(c, {
    ry: c.kind === 'wild' ? 0 : (c.side === 'left' ? -180 : 180),
    wrap: [sgn * w * 1.3, dy * 1.6 - 30, sgn * 28 * ((c.grabY ?? .5) < .5 ? 1 : -1), 1],
    ms, ease: 'throw',
  });
  c.slot.remove();
  if (c.tut) { tutHint(null); await recap(chosen, 'Sample card: nothing was sent.'); return c.tut.done(); }
  if (c.kind === 'wild' && S.active) { const under = S.active.slot; under.classList.add('gone'); setTimeout(() => under.remove(), 450); }
  record('played', chosen);
  showUndo(res.decision_id, S.i);
  await recap(chosen);
  const mine = res.actions.filter(a => a.handoff);
  if (mine.length) await handoff(mine);
  advance();
}

/* =========================================================
   Keyboard (desktop demo) + screen-reader announcements
   ========================================================= */
function announce(msg) { liveEl.textContent = msg; }
function current() { return S && (S.wild || S.active); }
async function press(dir) {
  const c = current();
  if (c && c.teaching) stopTeach(c);
  if (!c || c.busy || c.dragging || S.locked || (S.active && S.active.dragging)) return;
  const what = intent(c, dir);
  if (what === 'flip') flip(c, dir);
  else if (what === 'push') {   // a little give, then home: the same as a swipe that way
    c.busy = true;
    await spring(c, { ry: sideRy(c.side, c), vx: (dir === 'left' ? -1 : 1) * 700 });
    c.busy = false;
    c.tut ? tutNudge() : nudgeMic(c);
  }
  else if (what === 'back') c.kind === 'wild' ? dismissWild(dir) : flip(c, backTo(c));
  else {
    c.busy = true;
    const sgn = dir === 'left' ? -1 : 1;
    stamp(c, .6, dir);
    await animate(c, { wrap: [sgn * 40, -6, sgn * 4, 1], ms: 160, ease: 'wind' });
    play(c, dir, sgn * 40, -6, sgn * 1.6);
  }
}

let spaceDown = false;
addEventListener('keydown', e => {
  if (C || M || e.target.closest?.('textarea, input, .act')) return;
  if (S && S.tutorial && e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;   // the tutorial only swipes
  if (e.key === 'ArrowLeft') { e.preventDefault(); if (!e.repeat) press('left'); }
  else if (e.key === 'ArrowRight') { e.preventDefault(); if (!e.repeat) press('right'); }
  else if ((e.key === 'x' || e.key === 'X') && !S.wild) { skipCard(S.active); }
  else if ((e.key === 'o' || e.key === 'O') && !S.wild) { openThread(S.active); }
  else if ((e.key === 'r' || e.key === 'R') && !S.wild && S.active) { S.active.side === 'remind' ? confirmRemind(S.active) : openRemind(S.active); }
  else if (e.key === 'Escape') { if (S.wild && !S.wild.busy && !S.locked) dismissWild(); }
  else if (e.code === 'Space' && !e.repeat && !spaceDown) {
    const c = S.wild || S.active;
    if (c && c.teaching) stopTeach(c);
    if (c && !c.busy && !c.dragging && !S.locked) { e.preventDefault(); spaceDown = true; startListen(c); }
  }
});
addEventListener('keyup', e => { if (e.code === 'Space' && spaceDown) { spaceDown = false; stopListen(); } });
const releaseAll = () => {
  if (spaceDown) { spaceDown = false; stopListen(); }
  if (micPointer !== null) { micPointer = null; document.querySelectorAll('.mic.holding').forEach(m => m.classList.remove('holding')); stopListen(); }
};
addEventListener('blur', releaseAll);
document.addEventListener('visibilitychange', () => { if (document.hidden) releaseAll(); });

/* =========================================================
   Voice: hold-to-talk (recorded on the phone, transcribed on the server)
   ========================================================= */
let L = null;
let micPointer = null;
function bindMic() {}
addEventListener('contextmenu', e => { if (e.target.closest('.mic')) e.preventDefault(); });
const upFace = c => (c.side === 'front' ? c.front : c.back);
// what the voice note changes: the decision itself, the option on screen, or the proposal (by id)
function voiceSource(c) {
  if (c.kind === 'wild') return { ...c.src, base: c.src.v.id, revise: true };
  if (c.side === 'front' || c.side === 'open') return { label: 'Your version', base: null, v: { transcript: '' } };
  const o = c.d.options[c.side];
  return { label: `Edited · ${o.short}`, dir: c.side, base: c.side, v: { transcript: '' } };
}
const micUp = e => { if (e.pointerId === micPointer) { micPointer = null; document.querySelectorAll('.mic.holding').forEach(m => m.classList.remove('holding')); stopListen(); } };
addEventListener('pointerup', micUp, true);
addEventListener('pointercancel', micUp, true);
function nudgeMic(c) {
  const m = $('.mic', upFace(c));
  m.classList.remove('nudge'); void m.offsetWidth; m.classList.add('nudge');
  toast('Press and hold the mic while you talk');
}

// The mic records while held; the clip is transcribed on the server (OpenAI) and the text drafted like a typed note.
const REC_TYPES = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'];
const CAN_REC = !!(navigator.mediaDevices?.getUserMedia && window.MediaRecorder);
function startListen(c) {
  if (L) return;
  if (!CAN_REC) { toast('Voice isn’t available here. Type instead.'); micPointer = null; return openCompose(c); }
  S.locked = true;
  L = { c, src: voiceSource(c), text: '', t0: performance.now(), holding: true, timer: null, raf: null, level: 0 };
  recordClip(L);
  const r = $('.mic', upFace(c)).getBoundingClientRect(), a = app.getBoundingClientRect();
  listenMic.style.left = (r.left + r.width / 2 - a.left) + 'px';
  listenMic.style.top = (r.top + r.height / 2 - a.top) + 'px';
  listenEl.classList.remove('drafting');
  listenLabel.textContent = 'Listening';
  renderWords();
  listenEl.classList.add('on');
  buzz(12);
  if (!wave.children.length) for (let i = 0; i < 22; i++) wave.appendChild(document.createElement('i'));
  const bars = [...wave.children];
  const tick = t => {
    if (!L) return;
    if (L.an) {    // bars follow the mic's loudness
      L.an.getByteTimeDomainData(L.buf);
      let sum = 0; for (const v of L.buf) sum += (v - 128) ** 2;
      L.level = L.level * 0.6 + Math.min(1, Math.sqrt(sum / L.buf.length) / 40) * 0.4;
    }
    const live = L.holding ? 0.1 + 0.9 * L.level : 0.15;
    bars.forEach((b, i) => {
      const env = Math.sin((i / (bars.length - 1)) * Math.PI);
      b.style.height = (5 + live * env * (12 + 24 * Math.abs(Math.sin(t / 140 + i * 1.7) * Math.sin(t / 333 + i)))).toFixed(1) + 'px';
    });
    L.raf = requestAnimationFrame(tick);
  };
  L.raf = requestAnimationFrame(tick);
}
async function recordClip(l) {
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }); }
  catch (e) {
    if (L === l) { endListen(); S.locked = false; }
    toast(e.name === 'NotAllowedError' ? 'Allow the microphone to talk to the deck' : `Mic unavailable: ${e.message}`);
    return;
  }
  if (L !== l || !l.holding) { stream.getTracks().forEach(t => t.stop()); return; }   // let go while the browser asked
  l.stream = stream;
  try {
    l.ctx = new AudioContext();
    l.an = l.ctx.createAnalyser(); l.an.fftSize = 512; l.buf = new Uint8Array(l.an.fftSize);
    l.ctx.createMediaStreamSource(stream).connect(l.an);
  } catch (_) { l.an = null; }
  const type = REC_TYPES.find(t => MediaRecorder.isTypeSupported(t));
  const chunks = [];
  l.rec = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
  l.rec.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
  l.rec.onstop = () => { l.blob = new Blob(chunks, { type: l.rec.mimeType || type || 'audio/webm' }); draft(); };
  l.rec.start();
}
function closeMic(l) {
  if (l.rec && l.rec.state !== 'inactive') { l.rec.onstop = null; try { l.rec.stop(); } catch (_) {} }
  if (l.stream) l.stream.getTracks().forEach(t => t.stop());
  if (l.ctx) l.ctx.close().catch(() => {});
  l.stream = l.ctx = l.an = null;
}
function renderWords() {
  const ws = L.text.trim().split(/\s+/).filter(Boolean);
  if (!ws.length) { listenText.innerHTML = `<span class="placeholder">${L.holding ? 'Say what you want to happen…' : '…'}</span>`; return; }
  listenText.innerHTML = ws.map(w => `<span class="w">${esc(w)}</span>`).join(' ') + '<span class="caret"></span>';
}
function stopListen() {
  if (!L || !L.holding) return;
  L.holding = false;
  if (performance.now() - L.t0 < 450 || !L.rec) {   // a tap, not a hold (or the mic never opened)
    const c = L.c; endListen();
    S.locked = false;
    nudgeMic(c);
    return;
  }
  listenEl.classList.add('drafting');
  listenLabel.textContent = 'Transcribing';
  renderWords();
  L.rec.stop();    // its onstop hands the clip to draft()
}
function endListen() {
  if (!L) return;
  clearTimeout(L.timer); cancelAnimationFrame(L.raf);
  closeMic(L);
  L = null;
  listenEl.classList.remove('on', 'drafting');
}
async function draft() {
  if (!L || L.drafting) return;
  const l = L;
  l.drafting = true;
  closeMic(l);
  const fail = msg => { if (L === l) { endListen(); S.locked = false; } toast(msg); };
  let text;
  try {
    const r = await fetch(`/api/cards/${l.c.d.id}/transcribe`, { method: 'POST', headers: { 'content-type': l.blob.type }, body: l.blob });
    if (r.status === 401) { location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search); return; }
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
    text = ((await r.json()).text || '').trim();
  } catch (e) { return fail(`Couldn’t transcribe that: ${e.message}`); }
  if (L !== l) return;
  if (!text) return fail('Didn’t catch that. Hold the mic while you talk.');
  l.text = text; renderWords();
  listenLabel.textContent = 'Drafting';
  await sendNote(l.c, l.src, text, endListen);
}
// a voice note or typed instruction becomes a proposal card, drafted on the server
async function sendNote(c, src, text, done) {
  try {
    const p = await api(`/api/cards/${c.d.id}/revise`, { transcript: text, base: src.base });
    done();
    propose(c, { ...src, v: { ...p, transcript: text } });
  } catch (e) { done(); S.locked = false; if (closed(e)) return retire(c); toast(e.message); }
}

/* ---------- Message editor: see and edit exactly what one person receives ---------- */
const msgEl = $('#msgedit'), msgInput = $('#msgInput'), msgTo = $('#msgTo');
let M = null;
function actionsOn(c) {                 // the action list on the face that's showing
  if (c.kind === 'wild') return c.src.v.actions;
  if (c.side === 'left' || c.side === 'right') return c.d.options[c.side].actions;
  return null;
}
function openMsg(c, i) {
  const list = actionsOn(c);
  if (M || C || !list || !list[i] || c.busy || S.locked) return;
  const a = list[i];
  S.locked = true;
  M = { c, list, i };
  const isYou = a.who === 'You';
  msgTo.innerHTML = `<span class="avatar${isYou ? ' you' : ''}" style="background:${isYou ? '#8a7d63' : `hsl(${hue(a.who)} 34% 40%)`}">${initials(a.who)}</span>
    <span><b>${esc(isYou ? 'Your calendar' : a.who)}</b><span class="act-via">${badge(a.ch)}${isYou ? 'Calendar block' : CH[a.ch].label}${a.count ? ` · ${a.count} messages` : ''}</span></span>`;
  msgInput.value = draftOf(a);
  const r = c.slot.getBoundingClientRect(), ar = app.getBoundingClientRect();
  Object.assign(msgEl.style, { left: `${r.left - ar.left}px`, top: `${r.top - ar.top}px`, width: `${r.width}px`, height: `${r.height}px` });
  composeEl.style.setProperty('--cw', `${r.width}px`);
  msgEl.classList.add('on');
  app.classList.add('composing');
  c.slot.classList.add('composing');
}
function closeMsg(save) {
  if (!M) return;
  const { c, list, i } = M;
  if (save) {
    const a = list[i], text = msgInput.value.trim();
    if (text && text !== draftOf(a)) {
      // one post that tags several people (e.g. the intro) is edited once, for everyone on it
      const shared = DRAFTS[a.what] != null ? list.filter(x => DRAFTS[x.what] === DRAFTS[a.what] && x.ch === a.ch) : [a];
      shared.forEach(x => { x.msg = text; });
    }
  }
  c.slot.classList.remove('composing');
  app.classList.remove('composing');
  msgEl.classList.remove('on');
  msgInput.blur();
  M = null; S.locked = false;
  if (save) {
    if (c.kind === 'wild') { c.front.innerHTML = wildHTML(c.d, c.src.v, c.src.label, c.src.chain); fitFace(c.front); }
    else { const side = c.side; c.backSide = null; setBack(c, side); }
  }
}
$('#msgDone').addEventListener('click', () => closeMsg(true));
$('#msgClose').addEventListener('click', () => closeMsg(false));
msgInput.addEventListener('keydown', e => { if (e.key === 'Escape') { e.preventDefault(); closeMsg(false); } });
table.addEventListener('click', e => {
  const row = e.target.closest('.act[data-act]');
  if (!row) return;
  const owner = [S.wild, S.active].find(x => x && x.slot.contains(row));
  if (owner && !owner.dragged) openMsg(owner, +row.dataset.act);
});
table.addEventListener('keydown', e => {
  const row = e.target.closest?.('.act[data-act]');
  if (row && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); row.click(); }
});

/* ---------- Typing: same result as the mic, entered with the keyboard ---------- */
const composeEl = $('#compose'), composeCtx = $('#composeCtx'), composeInput = $('#composeInput');
let C = null;
function openCompose(c) {
  if (C || !c || c.busy || S.locked || (S.wild && c !== S.wild)) return;
  if (c.teaching) stopTeach(c);
  S.locked = true;
  const src = voiceSource(c);
  C = { c, src };
  const what = c.kind === 'wild'
    ? { tag: `Editing · ${c.src.label.replace(/^Edited · /, '')}`, title: c.src.v.title, sub: c.src.v.summary }
    : c.side === 'front' || c.side === 'open'
    ? { tag: `${c.d.source.label} · ${c.d.source.from}`, title: c.d.title, sub: c.d.summary }
    : { tag: `Editing · ${c.d.options[c.side].short}`, title: c.d.options[c.side].title, sub: c.d.options[c.side].summary };
  composeCtx.innerHTML = `<div class="tag">${esc(what.tag)}</div><h2 class="title">${esc(what.title)}</h2><p class="summary">${esc(what.sub)}</p>`;
  composeInput.value = '';
  composeInput.placeholder = (c.side === 'front' || c.side === 'open') && c.kind !== 'wild' ? 'What do you want to happen?' : 'What should change?';
  placeCompose(c);
}
// the draft has a blank only Chris can fill ("[your time]"): ask for it, then send
function openFill(c, need, dir) {
  S.locked = true;
  C = { c, fill: need[0], dir };
  const label = need[0].slice(1, -1);
  composeCtx.innerHTML = `<div class="tag">Before it sends</div><h2 class="title">${esc(label.charAt(0).toUpperCase() + label.slice(1))}?</h2><p class="summary">Goes into the message in place of ${esc(need[0])}.</p>`;
  composeInput.value = '';
  composeInput.placeholder = label;
  placeCompose(c);
}
function placeCompose(c) {
  // sit exactly over the card
  const r = c.slot.getBoundingClientRect(), a = app.getBoundingClientRect();
  Object.assign(composeEl.style, { left: `${r.left - a.left}px`, top: `${r.top - a.top}px`, width: `${r.width}px`, height: `${r.height}px` });
  composeEl.style.setProperty('--cw', `${r.width}px`);
  composeEl.classList.add('on');
  app.classList.add('composing');
  c.slot.classList.add('composing');
  composeInput.focus({ preventScroll: true });   // inside the tap, so the phone keyboard comes up
  syncSend();
}
function closeCompose() {
  if (!C) return;
  C.c.slot.classList.remove('composing');
  app.classList.remove('composing');
  composeEl.classList.remove('on');
  composeInput.blur();
  C = null; S.locked = false;
}
function syncSend() { $('#composeSend').disabled = !composeInput.value.trim(); }
async function submitCompose() {
  const text = composeInput.value.trim();
  if (!C || !text) return;
  if (C.fill) {
    const { c, fill, dir } = C;
    c.fills = { ...(c.fills || {}), [fill]: text };
    closeCompose();
    return play(c, dir);
  }
  const { c, src } = C;
  closeCompose();
  instruct(c, src, text);
}
// a typed instruction (keyboard or the ? chat): identical to a voice note from here, drafting, then the proposal card
async function instruct(c, src, text) {
  S.locked = true;
  listenText.innerHTML = text.split(/\s+/).map(w => `<span class="w">${esc(w)}</span>`).join(' ');
  listenLabel.textContent = 'Drafting';
  listenEl.classList.add('on', 'drafting');
  await sendNote(c, src, text, () => listenEl.classList.remove('on', 'drafting'));
}
composeInput.addEventListener('input', syncSend);
composeInput.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submitCompose(); }
  else if (e.key === 'Escape') { e.preventDefault(); closeCompose(); }
});
$('#composeSend').addEventListener('click', submitCompose);
$('#composeClose').addEventListener('click', closeCompose);
table.addEventListener('click', e => {
  const k = e.target.closest('.kbd');
  const owner = [S.wild, S.active].find(x => x && x.slot.contains(k));
  if (k && owner) openCompose(owner);
});
/* ---------- Ask: the card's chat. A question is answered from its messages; an instruction is drafted exactly as from
   the card's mic. Typed, or held mic. The chat is kept on the server, per card, and the mic and keyboard see it too. ---------- */
const CHATS = {};   // card id -> turns [{kind: 'ask'|'do', q, a, err?}], as last loaded
const askEl = $('#askchat'), askLog = $('#askLog'), askInput = $('#askInput'), askMicBtn = $('#askMic');
let Q = null;   // { c, busy, rec }
function openAsk(c) {
  if (Q || C || M || !c || c.busy || S.locked || (S.wild && c !== S.wild)) return;
  if (c.teaching) stopTeach(c);
  S.locked = true;
  Q = { c };
  CHATS[c.d.id] = CHATS[c.d.id] || [];
  loadChat(c);
  $('#askCtx').innerHTML = `<div class="tag">Ask about this</div><h2 class="title">${esc(c.d.title)}</h2>`;
  renderAsk();
  askInput.value = '';
  fitAsk();
  askEl.classList.add('on');
  app.classList.add('composing');
  c.slot.classList.add('composing');
  // on a phone the keyboard waits for a tap on the box, so the chat is seen first; a desktop can type straight away
  if (!TOUCH) askInput.focus({ preventScroll: true });
  syncAsk();
}
const TOUCH = matchMedia('(pointer: coarse)').matches;
// over the card, but never under the phone keyboard: with the keyboard up the chat shrinks to what's still visible
function fitAsk() {
  if (!Q) return;
  const r = Q.c.slot.getBoundingClientRect(), a = app.getBoundingClientRect(), vv = window.visualViewport;
  const vTop = vv ? vv.offsetTop : 0, vBottom = vv ? vv.offsetTop + vv.height : innerHeight;
  const top = Math.max(r.top, vTop + 8), bottom = Math.min(r.bottom, vBottom - 8);
  Object.assign(askEl.style, { left: `${r.left - a.left}px`, top: `${top - a.top}px`, width: `${r.width}px`,
                               height: `${Math.max(160, bottom - top)}px` });
  askEl.style.setProperty('--cw', `${r.width}px`);
  askLog.scrollTop = askLog.scrollHeight;
}
window.visualViewport?.addEventListener('resize', fitAsk);
window.visualViewport?.addEventListener('scroll', fitAsk);
askInput.addEventListener('focus', () => setTimeout(fitAsk, 50));
async function loadChat(c) {
  const id = c.d.id;
  try {
    const turns = (await api(`/api/cards/${id}/chat`)).turns || [];
    const local = CHATS[id] || [];
    // keep a question still waiting (or one that failed) after what the server has
    CHATS[id] = [...turns, ...local.filter(t => t.a == null || t.err)];
  } catch (_) { return; }
  if (Q && Q.c.d.id === id) renderAsk();
}
function renderAsk() {
  const log = CHATS[Q.c.d.id] || [];
  askLog.innerHTML = (log.length ? '' : `<p class="ask-hint">Ask who someone is, what was said before, what an option would send. Or say what to do, as you would on the mic.</p>`)
    + log.map(t => `<div class="q">${esc(t.q)}</div>${t.a == null ? '<div class="a pending"><i></i><i></i><i></i></div>'
      : t.kind === 'do' ? `<div class="a did">Drafted: ${esc(t.a || 'nothing to send')}</div>`
      : `<div class="a${t.err ? ' err' : ''}">${esc(t.a)}</div>`}`).join('');
  askLog.scrollTop = askLog.scrollHeight;
}
function closeAsk() {
  if (!Q) return;
  stopAskRec(true);
  Q.c.slot.classList.remove('composing');
  app.classList.remove('composing');
  askEl.classList.remove('on');
  askInput.blur();
  Q = null; S.locked = false;
}
function syncAsk() {
  $('#askSend').disabled = !askInput.value.trim() || !!Q?.busy;
  askEl.classList.toggle('typing', !!askInput.value.trim());
}
async function sendAsk(text) {
  text = (text ?? askInput.value).trim();
  if (!Q || Q.busy || !text) return;
  const q = Q, c = q.c, turn = { kind: 'ask', q: text, a: null };
  CHATS[c.d.id].push(turn);
  askInput.value = '';
  q.busy = true; syncAsk(); renderAsk();
  let r;
  try { r = await api(`/api/cards/${c.d.id}/ask`, { question: text }); }
  catch (e) { r = { answer: `Couldn’t answer: ${e.message}` }; turn.err = true; }
  q.busy = false;
  const here = () => Q && Q.c.d.id === c.d.id;   // this card's chat is (still, or again) open
  if (r.act) {
    // an instruction: the same as saying it on the card's mic. The draft (and this turn) come back with the chat next time.
    const log = CHATS[c.d.id], i = log.indexOf(turn);
    if (i >= 0) log.splice(i, 1);
    if (here()) closeAsk();
    if (!S.locked && (S.wild || S.active) === c) instruct(c, voiceSource(c), text);
    else toast('The chat closed before that was drafted. Say it again.');
    return;
  }
  turn.a = r.answer;
  if (here()) { syncAsk(); renderAsk(); }
}
// the chat's mic: hold to ask out loud; the clip is transcribed like the card's mic, then asked
async function startAskRec() {
  if (!Q || Q.busy || Q.rec) return;
  if (!CAN_REC) return toast('Voice isn’t available here. Type instead.');
  const rec = Q.rec = { t0: performance.now(), holding: true };
  askMicBtn.classList.add('holding');
  askInput.placeholder = 'Listening…';
  try { rec.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }); }
  catch (e) { stopAskRec(true); return toast(e.name === 'NotAllowedError' ? 'Allow the microphone to ask out loud' : `Mic unavailable: ${e.message}`); }
  if (!Q || Q.rec !== rec || !rec.holding) { rec.stream.getTracks().forEach(t => t.stop()); return; }
  const type = REC_TYPES.find(t => MediaRecorder.isTypeSupported(t)), chunks = [];
  rec.mr = new MediaRecorder(rec.stream, type ? { mimeType: type } : undefined);
  rec.mr.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
  rec.mr.onstop = () => askTranscribe(rec, new Blob(chunks, { type: rec.mr.mimeType || type || 'audio/webm' }));
  rec.mr.start();
}
function stopAskRec(cancel) {
  const rec = Q?.rec;
  if (!rec) return;
  rec.holding = false;
  askMicBtn.classList.remove('holding');
  askInput.placeholder = 'Ask, or say what to do';
  if (cancel || !rec.mr || performance.now() - rec.t0 < 450) {
    if (rec.mr && rec.mr.state !== 'inactive') { rec.mr.onstop = null; rec.mr.stop(); }
    rec.stream?.getTracks().forEach(t => t.stop());
    Q.rec = null;
    if (!cancel) toast('Hold the mic while you ask');
    return;
  }
  askInput.placeholder = 'Transcribing…';
  rec.mr.stop();
  rec.stream.getTracks().forEach(t => t.stop());
}
async function askTranscribe(rec, blob) {
  const q = Q;
  if (!q || q.rec !== rec) return;
  let text = '';
  try {
    const r = await fetch(`/api/cards/${q.c.d.id}/transcribe`, { method: 'POST', headers: { 'content-type': blob.type }, body: blob });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
    text = ((await r.json()).text || '').trim();
  } catch (e) { toast(`Couldn’t transcribe that: ${e.message}`); }
  if (Q !== q) return;
  q.rec = null;
  askInput.placeholder = 'Ask, or say what to do';
  if (text) sendAsk(text); else if (!askInput.value) toast('Didn’t catch that. Hold the mic while you ask.');
}
askInput.addEventListener('input', syncAsk);
askInput.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendAsk(); }
  else if (e.key === 'Escape') { e.preventDefault(); closeAsk(); }
});
$('#askSend').addEventListener('click', () => sendAsk());
$('#askClose').addEventListener('click', closeAsk);
askMicBtn.addEventListener('pointerdown', e => { e.preventDefault(); askMicBtn.setPointerCapture?.(e.pointerId); startAskRec(); });
askMicBtn.addEventListener('pointerup', () => stopAskRec(false));
askMicBtn.addEventListener('pointercancel', () => stopAskRec(true));
askMicBtn.addEventListener('contextmenu', e => e.preventDefault());
table.addEventListener('click', e => {
  const k = e.target.closest('.ask');
  const owner = [S.wild, S.active].find(x => x && x.slot.contains(k));
  if (k && owner) openAsk(owner);
});
// a new proposal goes on top; an edit of a proposal turns that same card over with the revision
function propose(c, src) {
  if (c.kind === 'wild') return reviseWild(c, src);
  return dealWild(c, { ...src, chain: [src.v.transcript] });
}
// Tighten a face that doesn't fit. The decision face stops at 'dense': its summary is never clamped.
function fitFace(face, max = 2) {
  const body = face.querySelector('.body');
  if (!body) return;
  face.classList.remove('dense', 'denser');
  if (body.scrollHeight > body.clientHeight + 1) face.classList.add('dense');
  if (max > 1 && body.scrollHeight > body.clientHeight + 1) face.classList.add('denser');
}
async function reviseWild(w, src) {
  const chain = [...(w.src.chain || [w.src.v.transcript]), src.v.transcript];
  w.src = { ...w.src, v: { ...src.v, transcript: chain.join(' ') }, chain };
  w.busy = true;
  buzz(8);
  await animate(w, { ry: 90, ms: 230, ease: 'inOut' });
  w.front.innerHTML = wildHTML(w.d, w.src.v, w.src.label, chain);
  fitFace(w.front);
  setCard(w, -90);
  await animate(w, { ry: 0, ms: 300, ease: 'out' });
  w.busy = false; S.locked = false;
  announce(`Revised: ${w.src.v.title}. Swipe to send, or back to discard.`);
}
async function dealWild(c, src) {
  c.slot.classList.add('under');
  const w = makeCard('wild', c.d, src);
  fitFace(w.front);
  S.wild = w;
  w.slot.style.zIndex = 5;
  $('.dismiss', w.front).addEventListener('click', () => { if (!w.busy && !S.locked) dismissWild(); });
  setWrap(w, 0, app.clientHeight * 0.5, -4, 0.94);
  await nextFrame();
  buzz(10);
  await animate(w, { ry: 0, wrap: [0, 0, 0, 1], ms: 720, ease: 'pop' });
  w.side = 'front'; w.busy = false; S.locked = false;
  announce(`${src.label}: ${src.v.title}. Swipe either way to send, or close to go back.`);
}
// ✕: throw the proposal away and return to the card underneath, exactly as it was
// ✕ drops it; a "back" swipe slides it off that side. Either way, the card underneath is as it was.
async function dismissWild(dir, dy = 0) {
  const w = S.wild, c = S.active;
  w.busy = true; S.locked = true;
  c.slot.classList.remove('under');
  if (dir) {
    const sgn = dir === 'left' ? -1 : 1;
    await animate(w, { wrap: [sgn * app.clientWidth * 1.3, dy * 1.4, sgn * 18, .96], ms: 340, ease: 'throw' });
  } else {
    await animate(w, { wrap: [0, app.clientHeight * 0.75, 4, .94], ms: 380, ease: 'drop' });
  }
  w.slot.remove();
  S.wild = null; S.locked = false;
  announce(c.side === 'front' ? c.d.title : c.side === 'open' ? 'No suggested reply.' : `Option: ${c.d.options[c.side].title}`);
}
// card ✕: he'll handle it himself. Nothing is sent and the messages stay unread.
// Open thread: hand off to the platform's own app. Read-only: nothing is marked read and the card stays put.
// Slack: the message permalink. Slack opens it in its app when installed (universal link on a phone, the "Open in
// Slack" hand-off on desktop) and in the browser otherwise. Email: Gmail on the web; on iPhone the Gmail app first
// (app_url), falling back to the web if the app didn't take over within a moment (it isn't installed).
const IOS = /iPhone|iPad|iPod/i.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
function openThread(c) {
  if (!c || c.busy || c.dragging || c.side !== 'front') return;
  const { open_url: url, app_url: app } = c.d.source;
  if (!url) return;
  toast(`Opening ${CH[c.d.source.ch].label}…`);
  if (app && IOS) return tryApp(app, url);
  window.open(url, '_blank', 'noopener');
}
function tryApp(app, web) {
  let left = false;
  const gone = () => { left = true; };
  addEventListener('pagehide', gone, { once: true });
  addEventListener('blur', gone, { once: true });
  document.addEventListener('visibilitychange', () => { if (document.hidden) gone(); }, { once: true });
  location.href = app;
  setTimeout(() => {
    removeEventListener('pagehide', gone); removeEventListener('blur', gone);
    if (!left && !document.hidden) location.href = web;   // not a popup: one opened from a timer is blocked
  }, 1500);
}
async function skipCard(c) {
  if (c && c.teaching) stopTeach(c);
  if (!c || c.busy || c.dragging || S.locked || S.wild || c.side !== 'front') return;
  c.busy = true; S.locked = true;
  try { await api(`/api/cards/${c.d.id}/dismiss`, {}); }
  catch (e) { if (closed(e)) return retire(c); toast(e.message); c.busy = false; S.locked = false; return; }
  await animate(c, { wrap: [0, app.clientHeight * 0.75, 3, .94], ms: 420, ease: 'drop' });
  c.slot.remove();
  toast('Left unread · you’ll handle it');
  record('self', null);
  await wait(250);
  advance();
}
table.addEventListener('change', e => {   // the exact date, time and length fields
  const c = S.active, f = e.target.closest && e.target.closest('[data-rm-x]');
  if (!c || !f || !c.later || !c.slot.contains(f)) return;
  const v = f.value, k = f.dataset.rmX;
  if (!v) return;
  const x = k === 'day' ? { day: v } : k === 'at' ? { s: v.split(':').map(Number).reduce((h, m) => h * 60 + m) }
    : { dur: Math.round(+v) };
  setTimeout(() => remindSet(c, { exact: x }));   // redraw after this event: replacing a focused field mid-event breaks
});
table.addEventListener('click', e => {
  const c = S.active;
  if (!c || !c.slot.contains(e.target)) return;
  if (e.target.closest('.open-thread')) openThread(c);
  else if (e.target.closest('.ta-dismiss')) skipCard(c);
  else if (e.target.closest('.ta-remind')) openRemind(c);
  else if (e.target.closest('.rm-back')) { if (!c.busy && !S.locked) flip(c, backTo(c)); }
  else if (e.target.closest('[data-rm-day]')) remindSet(c, { day: e.target.closest('[data-rm-day]').dataset.rmDay });
  else if (e.target.closest('[data-rm-dur]')) remindSet(c, { dur: +e.target.closest('[data-rm-dur]').dataset.rmDur });
  else if (e.target.closest('.rm-ack')) remindSet(c, { ack: !c.later.ack });
  else if (e.target.closest('.rm-exact-btn')) { c.later.exact = !e.target.closest('.rm-exact-off'); rerenderRemind(c); }
  else if (e.target.closest('.rm-go')) confirmRemind(c);
  else if (e.target.closest('.rm-day')) {
    const g = e.target.closest('.rm-day').getBoundingClientRect();
    const [lo, hi] = c.later.view || [DAY_START, DAY_END];
    const m = lo + ((e.clientY - g.top) / g.height) * (hi - lo);
    remindSet(c, { at: Math.round(m / 5) * 5 });
  }
});

/* =========================================================
   Flow: deal, record, advance, finish
   ========================================================= */
function renderCount() {
  const total = DECISIONS.length, done = S.results.filter(r => r && r.kind !== 'undone').length;
  const at = Math.min(done + 1, total);
  countNum.textContent = `${at}/${total}`;
  countEl.classList.toggle('done', done === total);
  countEl.setAttribute('aria-label', done === total ? 'All decisions done' : `Card ${at} of ${total}`);
}
function renderDeck() {
  const n = DECISIONS.length - S.i - 1; // face-down cards under the active one
  for (let k = deckSlot.children.length; k < n; k++) {
    const el = document.createElement('div');
    el.className = 'deck-card face pattern';
    el.innerHTML = patternHTML(false);
    deckSlot.appendChild(el);
  }
  [...deckSlot.children].forEach((el, k) => {
    if (k >= n) { el.style.opacity = '0'; setTimeout(() => el.remove(), 400); return; }
    const depth = n - k;
    el.style.transform = `translateY(${depth * 4}px) scale(${1 - depth * 0.014})`;
  });
}
function record(kind, chosen) {
  S.results[S.i] = { kind, chosen, d: DECISIONS[S.i] };
  if (kind !== 'later') S.seen.add(DECISIONS[S.i].id);   // a Later card comes back when its block starts
  // the count advances once the "Sent" note has faded, so the two never fight for the spot
  setTimeout(() => { renderCount(); countEl.classList.remove('tick'); void countEl.offsetWidth; countEl.classList.add('tick'); }, kind === 'played' ? BURST_MS : 0);
}
async function dealNext(first) {
  const d = DECISIONS[S.i];
  renderDeck();
  const c = makeCard('decision', d);
  S.active = c;
  bindMic(c);
  setWrap(c, 0, 6, 0, 0.985);
  await nextFrame();
  buzz(6);
  const s = S;
  await animate(c, { ry: 0, wrap: [0, 0, 0, 1], ms: 680, ease: 'deal', lift: true });
  if (S !== s) { c.slot.remove(); return; }   // the table was cleared meanwhile (the tutorial)
  c.side = 'front';
  setBack(c, 'right');
  c.busy = false; S.locked = false;
  announce(d.options ? `${d.title}. Swipe left for ${d.options.left.short}, right for ${d.options.right.short}.`
    : `${d.title}. No suggested reply: hold the mic or type what you want.`);
  if (first && !REDUCED) teach(c);
}
async function teach(c) {
  // one gentle "this card turns" nudge on the very first card; any input cancels it
  await wait(600);
  if (c.busy || c.dragging || S.locked || c.side !== 'front' || !c.slot.isConnected) return;
  c.busy = true; c.teaching = true;
  const steps = [{ ry: 14, ms: 340, ease: 'inOut' }, { ry: -14, ms: 420, ease: 'inOut' }, { ry: 0, wrap: [0, 0, 0, 1], ms: 380, ease: 'spring' }];
  for (const st of steps) { if (!c.teaching) return; await animate(c, st); }
  if (c.teaching) { c.teaching = false; c.busy = false; }
}
function stopTeach(c) {
  c.teaching = false;
  c.anim?.stop();
  setCard(c, 0); setWrap(c, 0, 0, 0, 1);
  c.busy = false;
}
function advance() {
  if (S.tutorial) return;   // a send that was mid-flight when the tutorial began
  S.active = null; S.wild = null;
  S.i++;
  if (S.i >= DECISIONS.length) return finish();
  dealNext(false);
}

function finish() {
  app.classList.add('finished');
  renderDeck();
  const rs = S.results.filter(Boolean);
  const decided = rs.filter(r => r.kind === 'played');
  const msgs = rs.filter(r => r.chosen && r.kind !== 'undone').reduce((n, r) => n + r.chosen.actions.filter(a => a.ch !== 'calendar').length, 0);
  const canPush = 'Notification' in window && 'serviceWorker' in navigator && 'PushManager' in window && Notification.permission !== 'granted';
  const outcome = r => r.kind === 'self' ? 'Dismissed · left unread for you' : r.kind === 'undone' ? 'Undone · back in your deck' : r.chosen.title;
  const end = document.createElement('section');
  end.className = rs.length ? 'end' : 'end empty';
  end.innerHTML = `
    <div class="done-mark">
      <svg viewBox="0 0 120 120" aria-hidden="true">
        <circle class="dm-ring" cx="60" cy="60" r="52"/>
        <path class="dm-check" d="M40 61.5 54 75 81 46"/>
      </svg>
    </div>
    <h2 class="end-title">${rs.length ? 'You’re done for now' : 'Looks like you’re <span class="nowrap">caught up!</span>'}</h2>
    ${rs.length ? `<div class="end-stats">
      <div class="stat"><b>${decided.length}</b><span>decided</span></div>
      <div class="stat"><b>${msgs}</b><span>messages sent</span></div>
      ${PROCESSED != null ? `<div class="stat"><b>${PROCESSED.toLocaleString('en-US')}</b><span>messages processed</span></div>` : ''}
    </div>
    <div class="end-list">
      ${rs.map((r, i) => `<div class="end-row" style="animation-delay:${1.2 + i * 0.1}s">
          <div><h4>${esc(r.d.title)}</h4><p>${esc(outcome(r))}</p></div>
        </div>`).join('')}
    </div>` : ''}
    ${canPush ? '<button class="again notify" type="button">Turn on notifications</button>' : ''}`;
  table.appendChild(end);
  $('.notify', end)?.addEventListener('click', e => enablePush(e.currentTarget));
  requestAnimationFrame(() => end.classList.add('on'));
  announce(rs.length ? 'You’re done for now.' : 'Nothing waiting on you.');
  if (rs.length) setTimeout(() => {
    const r = $('.done-mark', end).getBoundingClientRect(), a = app.getBoundingClientRect();
    burst(r.left - a.left + r.width / 2, r.top - a.top + r.height / 2, 54, 1.6);
    buzz([12, 60, 24]);
  }, 1000);
}

/* ---------- Live deck: new cards join the end; cards handled elsewhere leave ---------- */
async function refreshDeck() {
  if (!S || S.tutorial || S.locked && !app.classList.contains('finished')) return;
  let cards;
  try { cards = await loadDeck(); } catch (_) { return; }
  const open = new Map(cards.map(d => [d.id, d]));
  if (app.classList.contains('finished')) {
    if (cards.some(d => !S.seen.has(d.id) || d.error) || (loaderUp() && !WORKING)) start();
    return;
  }
  // not yet dealt: drop what's no longer open, refresh what changed
  for (let k = DECISIONS.length - 1; k > S.i; k--) {
    const d = open.get(DECISIONS[k].id);
    if (!d) DECISIONS.splice(k, 1); else DECISIONS[k] = d;
  }
  const have = new Set(DECISIONS.slice(S.i).map(d => d.id));
  cards.filter(d => !have.has(d.id) && (!S.seen.has(d.id) || d.error)).forEach(d => { S.seen.delete(d.id); DECISIONS.push(d); });
  renderCount(); renderDeck();
}

/* ---------- Undo: the sends wait out a short window on the server ---------- */
const undoEl = $('#undo');
let undoT = null;
function showUndo(decisionId, idx) {
  clearTimeout(undoT);
  undoEl.dataset.id = decisionId; undoEl.dataset.idx = idx;
  undoEl.classList.add('on');
  undoT = setTimeout(() => undoEl.classList.remove('on'), 4600);
}
$('#undoBtn').addEventListener('click', async () => {
  const id = undoEl.dataset.id, idx = +undoEl.dataset.idx;
  clearTimeout(undoT); undoEl.classList.remove('on');
  try { await api(`/api/decisions/${id}/undo`, {}); } catch (e) { return toast(e.status === 409 ? 'Already sent' : e.message); }
  const r = S.results[idx];
  if (r) { r.kind = 'undone'; DECISIONS.push(r.d); S.seen.delete(r.d.id); }
  toast('Undone · back in your deck');
  if (app.classList.contains('finished')) start(); else { renderCount(); renderDeck(); }
});

/* ---------- Notifications (Web Push); asked for from a tap, as iOS requires ---------- */
async function enablePush(btn) {
  try {
    if (await Notification.requestPermission() !== 'granted') return toast('Notifications are off');
    if (!await window.pushSubscribe()) return toast('Notifications aren’t set up yet');
    await api('/api/push/enabled', { on: true });   // in case they were switched off in the account panel
    btn?.remove();
    toast('Notifications on');
  } catch (_) { toast('Couldn’t turn on notifications'); }
}

/* ---------- Burst: gold stars + glints, ~0.5s, plays on the empty table ---------- */
const BURST_MS = 1260;  // the burst + checklist animation
const RECAP_HOLD = 700; // a beat to take in the list before the next card
const fx = $('#fx'), ctx = fx.getContext('2d');
let parts = [], rings = [], flashes = [], fxRaf = null, lastT = 0;
function sizeFx() {
  const dpr = Math.min(devicePixelRatio || 1, 2);
  fx.width = app.clientWidth * dpr; fx.height = app.clientHeight * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}
addEventListener('resize', sizeFx);
const GOLDS = ['#f6dc8e', '#f1cf74', '#e6bd5a', '#d9ab45', '#fff1c7'];
function burst(x, y, n = 46, power = 1.45) {
  if (REDUCED) return;
  for (let i = 0; i < n; i++) {
    const a = Math.random() * Math.PI * 2;
    const sp = power * 0.6 * (0.35 + Math.random() * 0.75);          // px/ms
    const star = Math.random() < 0.7;
    parts.push({
      x, y, vx: Math.cos(a) * sp, vy: Math.sin(a) * sp - 0.08 * power,
      r: star ? 5 + Math.random() * 6 : 3.5 + Math.random() * 3.5,
      rot: Math.random() * Math.PI, vr: (Math.random() - 0.5) * 0.02,
      life: 0, max: BURST_MS * (0.75 + Math.random() * 0.25),
      star, color: GOLDS[(Math.random() * GOLDS.length) | 0],
    });
  }
  rings.push({ x, y, max: 115 * power, t: 0, ms: BURST_MS * 0.85 });
  flashes.push({ x, y, r: 70 * power, t: 0, ms: 220 });
  if (!fxRaf) { lastT = performance.now(); fxRaf = requestAnimationFrame(drawFx); }
}
function starPath(r) {
  ctx.beginPath();
  for (let i = 0; i < 10; i++) { const rr = i % 2 ? r * 0.45 : r, a = (i * Math.PI) / 5 - Math.PI / 2; ctx.lineTo(Math.cos(a) * rr, Math.sin(a) * rr); }
  ctx.closePath();
}
function drawFx(t) {
  const dt = Math.min(34, t - lastT); lastT = t;
  ctx.clearRect(0, 0, fx.width, fx.height);
  flashes = flashes.filter(f => {   // a quick bright bloom at the moment of the send
    f.t += dt; const p = f.t / f.ms; if (p >= 1) return false;
    const g = ctx.createRadialGradient(f.x, f.y, 0, f.x, f.y, f.r * (0.6 + 0.6 * p));
    g.addColorStop(0, `rgba(255,244,214,${(0.75 * (1 - p)).toFixed(3)})`); g.addColorStop(1, 'rgba(255,244,214,0)');
    ctx.globalAlpha = 1; ctx.fillStyle = g; ctx.beginPath(); ctx.arc(f.x, f.y, f.r * 1.2, 0, Math.PI * 2); ctx.fill();
    return true;
  });
  rings = rings.filter(g => {
    g.t += dt; const p = g.t / g.ms; if (p >= 1) return false;
    ctx.globalAlpha = (1 - p) * 0.7; ctx.strokeStyle = '#f1cf74'; ctx.lineWidth = 2.5 * (1 - p) + 0.5;
    ctx.beginPath(); ctx.arc(g.x, g.y, g.max * (1 - Math.pow(1 - p, 3)), 0, Math.PI * 2); ctx.stroke();
    return true;
  });
  parts = parts.filter(p => {
    p.life += dt; if (p.life >= p.max) return false;
    const drag = Math.pow(0.996, dt);                          // fast out, settles quickly
    p.vx *= drag; p.vy = p.vy * drag + 0.0004 * dt;
    p.x += p.vx * dt; p.y += p.vy * dt; p.rot += p.vr * dt;
    const k = p.life / p.max;
    ctx.save(); ctx.translate(p.x, p.y); ctx.rotate(p.rot);
    ctx.globalAlpha = k < 0.12 ? k / 0.12 : 1 - Math.pow((k - 0.12) / 0.88, 2);
    ctx.shadowBlur = 10;
    if (p.star) {
      ctx.fillStyle = p.color; ctx.shadowColor = 'rgba(241,207,116,.8)';
      starPath(p.r * (1 - 0.3 * k)); ctx.fill();
    } else {
      const s = p.r * (0.7 + 0.5 * Math.sin(k * Math.PI));
      ctx.fillStyle = '#fffaf0'; ctx.shadowColor = '#fff';
      ctx.beginPath();
      ctx.moveTo(0, -s * 2); ctx.quadraticCurveTo(0, 0, s * 2, 0); ctx.quadraticCurveTo(0, 0, 0, s * 2);
      ctx.quadraticCurveTo(0, 0, -s * 2, 0); ctx.quadraticCurveTo(0, 0, 0, -s * 2); ctx.fill();
    }
    ctx.restore();
    return true;
  });
  ctx.globalAlpha = 1;
  if (parts.length || rings.length || flashes.length) fxRaf = requestAnimationFrame(drawFx);
  else { fxRaf = null; ctx.clearRect(0, 0, fx.width, fx.height); }
}

/* ---------- Remind me: a ◆ block on his calendar, defaults from APP-SPEC "Later" ---------- */
const WORK = [9 * 60, 18 * 60];           // working hours, Central
const DAY_START = 8 * 60, DAY_END = 18 * 60; // what the day view shows
const LATER_MIN = { call: 20, decision: 5, other: 10 };
const DURS = [5, 10, 15, 30, 60];
const durLabel = n => (n < 60 ? `${n} min` : n % 60 ? `${Math.floor(n / 60)} h ${n % 60}` : `${n / 60} hr`);
const partOfDay = m => (m <= 12 * 60 ? 'morning' : m <= 17 * 60 ? 'afternoon' : 'evening');
const ackText = L => `Saw this. I’ll get back to you by ${dayName(L.day)} ${partOfDay(L.e)}.`;
function addDays(day, n) { const d = new Date(day + 'T12:00:00Z'); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); }
function dayName(day, style = 'short') {
  const d = new Date(day + 'T12:00:00Z');
  return style === 'long' ? d.toLocaleDateString('en-US', { weekday: 'long', month: 'short', day: 'numeric', timeZone: 'UTC' })
                          : d.toLocaleDateString('en-US', { weekday: 'short', timeZone: 'UTC' });
}
const hm = m => { const h = Math.floor(m / 60) % 24; return `${h % 12 || 12}:${String(m % 60).padStart(2, '0')}`; };
const ap = m => (Math.floor(m / 60) % 24 >= 12 ? 'PM' : 'AM');
const range = (s, e) => `${hm(s)}${ap(s) === ap(e) ? '' : ' ' + ap(s)}–${hm(e)} ${ap(e)}`;
const remindWhen = L => `${dayName(L.day)} ${range(L.s, L.e)} CT`;
const busyOn = day => CALENDAR[day] || [];
const isFree = (day, s, e) => busyOn(day).every(b => e <= b.s || s >= b.e);
const isPast = (day, m) => day < NOW.day || (day === NOW.day && m < NOW.m + 15);
function bestSlot(day, target, dur, deadline) {
  let best = null;
  for (let st = WORK[0]; st + dur <= WORK[1]; st += 5) {
    const en = st + dur;
    if (!isFree(day, st, en) || isPast(day, st)) continue;
    if (deadline && (day > deadline.day || (day === deadline.day && en > deadline.m))) continue;
    const edge = busyOn(day).find(b => b.e === st || b.s === en);
    const score = Math.abs(st - target) - (edge ? 60 : 0);   // close to the target, prefer the edges of meetings
    if (!best || score < best.score) best = { s: st, e: en, score, edge };
  }
  return best;
}
function placeLater(L) {
  // that day, else the next free working day; a deadline already past (or too close to fit) no longer limits it
  for (const deadline of [L.deadline, null]) {
    for (let k = 0; k < 4; k++) {
      const day = addDays(L.day, k);
      const slot = bestSlot(day, k ? WORK[0] : L.target, L.dur, deadline);
      if (slot) return Object.assign(L, { day, s: slot.s, e: slot.e, edge: slot.edge });
    }
    if (!L.deadline) break;
  }
  if (!(L.s >= 0)) { const s = clamp(L.target ?? WORK[0], 0, 24 * 60 - L.dur); Object.assign(L, { s, e: s + L.dur, edge: null }); }
  return L;
}
function defaultLater(d) {
  const spec = d.later, dur = LATER_MIN[spec.kind] ?? 10;
  let day = addDays(spec.arrived.day, 1), target = spec.arrived.m;          // default: 1 day later
  if (spec.deadline && spec.deadline.day < day) { day = spec.deadline.day; target = spec.deadline.m - dur; } // a sooner deadline wins
  if (day < NOW.day || (day === NOW.day && target < NOW.m + 15)) { day = NOW.day; target = NOW.m + 30; }   // already past
  return placeLater({ day, target: clamp(target, WORK[0], WORK[1] - dur), dur, deadline: spec.deadline, ack: false, why: '1 day later' });
}
function remindHTML(c) {
  const d = c.d, L = c.later, ack = d.later.ack, sched = L.mode === 'schedule';
  const first = sched ? NOW.day : addDays(d.later.arrived.day, 1) < NOW.day ? NOW.day : addDays(d.later.arrived.day, 1);
  const days = [0, 1, 2, 3].map(k => addDays(first, k));
  if (!days.includes(L.day)) days.push(L.day);   // a date picked exactly gets its own chip
  const durs = DURS.includes(L.dur) ? DURS : [...DURS, L.dur].sort((a, b) => a - b);
  // the day view widens to take in a time picked outside working hours
  const lo = Math.min(DAY_START, Math.floor(L.s / 60) * 60), hi = Math.max(DAY_END, Math.ceil(L.e / 60) * 60);
  L.view = [lo, hi];
  const hours = []; for (let h = lo; h <= hi; h += 60) hours.push(h);
  const pct = m => ((m - lo) / (hi - lo)) * 100;
  const blocks = busyOn(L.day).filter(b => b.e > lo && b.s < hi).map(b => {
    const st = Math.max(b.s, lo), en = Math.min(b.e, hi);
    return `<div class="rm-busy" style="top:${pct(st)}%;height:${pct(en) - pct(st)}%"><span>${esc(b.t)}</span></div>`;
  }).join('');
  const clash = busyOn(L.day).find(b => L.s < b.e && L.e > b.s);
  const why = clash ? `${L.why} · overlaps ${esc(clash.t)}` : L.edge ? `${L.why} · ${L.edge.e === L.s ? 'right after' : 'right before'} ${esc(L.edge.t)}` : `${L.why} · open time`;
  const firstName = ack.who.split(' ')[0];
  const o = sched && d.options[L.forSide];
  const event = sched && (o.actions.find(a => a.ch === 'calendar') || {}).what;
  const reply = sched && o.actions.find(a => a.ch !== 'calendar');
  return `<div class="body">
      <div class="rm-head"><button class="rm-back" type="button" aria-label="${sched ? 'Back to the option' : 'Back to the decision'}">‹ Back</button><span class="tag">${sched ? CH.calendar.icon.replace('<svg', '<svg class="tag-ic"') + 'Schedule' : BELL_SVG + 'Remind me'}</span></div>
      <h2 class="title rm-title">${sched ? esc(event || 'Call') : '◆ Decide: ' + esc(d.title)}</h2>
      <div class="rm-when">${dayName(L.day, 'long')} · ${range(L.s, L.e)} <small>CT</small></div>
      <div class="rm-why">${why}</div>
      ${L.exact ? `<div class="rm-exact" role="group" aria-label="Date, start time and length">
        <label><span>Date</span><input type="date" data-rm-x="day" value="${L.day}" min="${NOW.day}"></label>
        <label><span>Start</span><input type="time" step="300" data-rm-x="at" value="${String(Math.floor(L.s / 60)).padStart(2, '0')}:${String(L.s % 60).padStart(2, '0')}"></label>
        <label><span>Minutes</span><input type="number" inputmode="numeric" min="5" max="240" step="5" data-rm-x="dur" value="${L.dur}"></label>
      </div>
      <button type="button" class="rm-exact-btn rm-exact-off">‹ Suggested days and lengths</button>`
      : `<div class="rm-chips" role="group" aria-label="Day">${days.map(x => `<button type="button" class="chip-btn ${x === L.day ? 'on' : ''}" data-rm-day="${x}">${dayName(x)} ${+x.slice(8)}</button>`).join('')}</div>
      <div class="rm-chips" role="group" aria-label="Length">${durs.map(n => `<button type="button" class="chip-btn ${n === L.dur ? 'on' : ''}" data-rm-dur="${n}">${durLabel(n)}</button>`).join('')}</div>
      <button type="button" class="rm-exact-btn">${CAL_PICK_SVG}<span>Another date, time or length</span><b aria-hidden="true">›</b></button>`}
      <div class="rm-day" aria-label="${dayName(L.day, 'long')}: tap to move the block">
        ${hours.map(h => `<div class="rm-hour" style="top:${pct(h)}%"><span>${(h / 60) % 12 || 12}${h === DAY_START ? ' AM' : h === 12 * 60 ? ' PM' : ''}</span></div>`).join('')}
        ${blocks}
        <div class="rm-block" style="top:${pct(L.s)}%;height:${Math.max(pct(L.e) - pct(L.s), 2.4)}%"><span>◆ ${range(L.s, L.e)}</span></div>
      </div>
      ${sched ? (reply ? `<div class="rm-reply"><span>${esc(reply.who)} gets:</span> <em>“${esc(fillTime(reply.msg ?? reply.what, L))}”</em></div>` : '')
      : `<button type="button" class="rm-ack ${L.ack ? 'on' : ''}" aria-pressed="${L.ack}">
        <span class="rm-box"></span><span>Let ${esc(firstName)} know: <em>“${esc(ackText(L))}”</em></span>
      </button>`}
      <button type="button" class="rm-go">${sched ? 'Schedule' : 'Remind me'} ${dayName(L.day)} ${hm(L.s)} ${ap(L.s)}</button>
    </div>`;
}
function rerenderRemind(c) {
  c.back.innerHTML = remindHTML(c);
  fitFace(c.back);
}
function openRemind(c) {
  if (c && c.teaching) stopTeach(c);
  if (!SCHEDULING || !c || c.busy || c.dragging || S.locked || S.wild || c.side !== 'front') return;
  c.later = c.later && !isSched(c) ? c.later : defaultLater(c.d);
  c.backSide = null;
  setBack(c, 'remind');
  flip(c, 'remind');
}
function remindSet(c, ch) {
  if (c.side !== 'remind' || c.busy) return;
  const L = c.later;
  if (ch.ack !== undefined) L.ack = ch.ack;
  if (ch.exact) {   // exactly what he typed, even outside working hours or over a meeting (the screen says so)
    const x = { day: L.day, s: L.s, dur: L.dur, ...ch.exact };
    if (!/^\d{4}-\d{2}-\d{2}$/.test(x.day) || !(x.dur >= 5 && x.dur <= 240) || !(x.s >= 0) || x.s + x.dur > 24 * 60) {
      toast('Pick a date, a start time and 5 to 240 minutes'); return rerenderRemind(c);
    }
    if (x.day < NOW.day || (x.day === NOW.day && x.s < NOW.m)) { toast('That time has passed'); return rerenderRemind(c); }
    Object.assign(L, { day: x.day, s: x.s, e: x.s + x.dur, dur: x.dur, target: x.s, edge: null, why: 'your pick' });
    if (!(x.day in CALENDAR))   // past the week loaded at start: fetch that day's meetings, then redraw
      api(`/api/calendar?start=${x.day}&days=1`).then(d => { Object.assign(CALENDAR, d); if (c.side === 'remind') rerenderRemind(c); }, () => {});
    return rerenderRemind(c);
  }
  if (ch.dur) { L.dur = ch.dur; L.target = L.s; placeLater(L); }
  if (ch.day) { L.day = ch.day; L.why = 'your pick'; placeLater(L); }
  if (ch.at !== undefined) {
    L.why = 'your pick';
    if (isFree(L.day, ch.at, ch.at + L.dur) && !isPast(L.day, ch.at) && ch.at >= DAY_START && ch.at + L.dur <= DAY_END) Object.assign(L, { s: ch.at, e: ch.at + L.dur, edge: null, target: ch.at });
    else { L.target = ch.at; placeLater(L); }
  }
  rerenderRemind(c);
}
/* ---------- Schedule: an option that books time (a call) picks the slot on the same screen as Remind me ---------- */
const TIME_BLANK = /time|when|date|day|slot/i;
const pickWhen = p => `${dayName(p.day, 'long')}, ${range(p.m, p.m + p.minutes)}`;
const timePhrase = L => `${dayName(L.day, 'long')} at ${hm(L.s)} ${ap(L.s)} CT`;
const fillTime = (text, L) => text.replace(BLANK, b => (TIME_BLANK.test(b) ? timePhrase(L) : b));
function defaultSchedule(side, d) {
  // the time the model chose from the request and its urgency (the sender's own time, or today if it's urgent);
  // taken as it is, even over a meeting, which the screen then points out
  const p = d && d.slot;
  if (p && (p.day > NOW.day || (p.day === NOW.day && p.m >= NOW.m)))   // noon, asked at 11:49, still stands
    return { day: p.day, s: p.m, e: p.m + p.minutes, dur: p.minutes, target: p.m, deadline: null, ack: false, edge: null,
             why: 'suggested for this request', mode: 'schedule', forSide: side };
  let day = addDays(NOW.day, 1);
  while ([0, 6].includes(new Date(day + 'T12:00:00Z').getUTCDay())) day = addDays(day, 1);   // a working day
  return placeLater({ day, target: 11 * 60, dur: 30, deadline: null, ack: false, why: 'next working day',
                      mode: 'schedule', forSide: side });
}
// swap the back face at the card's edge, so the option and its schedule screen trade places without a full flip
async function turnInPlace(c, to) {
  c.busy = true; S.locked = true;
  const sgn = sideRy(c.side, c) < 0 ? -1 : 1;
  buzz(8);
  await animate(c, { ry: sgn * 90, ms: 200, ease: 'inOut' });
  c.backSide = null; setBack(c, to);
  c.side = to;
  await animate(c, { ry: sgn * 180, ms: 300, ease: 'out' });
  c.busy = false; S.locked = false;
}
async function openSchedule(c, side) {
  c.later = defaultSchedule(side, c.d);
  await turnInPlace(c, 'remind');
  announce(`Pick a time. Suggested: ${remindWhen(c.later)}. Tap Schedule to send.`);
}
async function confirmSchedule(c) {
  const L = c.later, side = L.forSide;
  const fills = { ...(c.fills || {}) };
  for (const a of c.d.options[side].actions)
    for (const b of (a.msg ?? a.what).match(BLANK) || []) if (TIME_BLANK.test(b) && !fills[b]) fills[b] = timePhrase(L);
  c.fills = fills;
  c.pick = { day: L.day, m: L.s, minutes: L.dur };
  c.backSide = null; setBack(c, side);
  c.side = side;
  return play(c, side);
}
async function confirmRemind(c) {
  if (!c || c.side !== 'remind' || c.busy || S.locked) return;
  if (isSched(c)) return confirmSchedule(c);
  const d = c.d, L = c.later, ack = d.later.ack;
  c.busy = true; S.locked = true;
  try {
    await api(`/api/cards/${d.id}/later`, { day: L.day, m: L.s, minutes: L.dur, ack: L.ack, ack_text: L.ack ? ackText(L) : null });
  } catch (e) {
    if (e.status === 409 && e.detail && e.detail.withdrawn) return restale(c, e.detail.withdrawn);
    if (closed(e)) return retire(c);
    toast(e.message); c.busy = false; S.locked = false; return;
  }
  const actions = [{ ch: 'calendar', who: 'You', what: `${dayName(L.day, 'long')}, ${range(L.s, L.e)} · ◆ Decide: ${d.title}` }];
  if (L.ack) actions.push({ ch: ack.ch, who: ack.who, what: ackText(L) });
  buzz([10, 40, 16]);
  // the card lifts off the table toward the top, as if filed away
  await animate(c, { wrap: [0, -app.clientHeight * 0.9, 0, 0.9], ms: 380, ease: 'throw' });
  c.slot.remove();
  const chosen = { title: `Reminder: ${dayName(L.day)} ${hm(L.s)} ${ap(L.s)}`, actions, later: true };
  record('later', chosen);
  await recap(chosen);
  advance();
}

/* ---------- Recap: what just happened, each action checked off over the burst ---------- */
const recapEl = $('#recap');
const CHECK_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="10.5"/><path d="M7.2 12.4l3.2 3.2 6.4-6.8"/></svg>';
function recapRow(a, i) {
  const isYou = a.who === 'You';
  const who = isYou ? 'Your calendar' : a.who;
  const via = a.ch === 'calendar' ? 'updated' : `${CH[a.ch].label}${a.count ? ` · ${a.count} messages` : ''}${a.handoff ? ' · you send it' : ''}`;
  return `<li style="--i:${i}">
      <span class="rc-check">${CHECK_SVG}</span>
      <span class="rc-text"><b>${esc(who)}</b> <span class="rc-via">${badge(a.ch)}${via}</span><span class="rc-what">${esc(a.msg != null ? a.msg.replace(/\s+/g, ' ') : a.what)}</span></span>
    </li>`;
}
async function recap(chosen, note = '') {
  const acts = chosen.actions;
  recapEl.innerHTML = `<div><ul>${acts.map(recapRow).join('')}</ul>${note ? `<p class="recap-note" style="--i:${acts.length}">${note}</p>` : ''}</div>`;
  const r = deckSlot.getBoundingClientRect(), a = app.getBoundingClientRect();
  recapEl.classList.remove('out'); void recapEl.offsetWidth; recapEl.classList.add('on');
  announce('Done: ' + acts.map(x => `${x.who === 'You' ? 'your calendar' : x.who}, ${x.what}`).join('; ') + (note ? '. ' + note : ''));
  burst(r.left - a.left + r.width / 2, r.top - a.top + r.height * 0.45);
  // a light haptic tick as each check lands
  const ticks = []; acts.forEach((_, i) => { ticks.push(8); if (i < acts.length - 1) ticks.push(200); });
  setTimeout(() => buzz(ticks), 470);
  if (REDUCED) { await wait(900); recapEl.classList.remove('on'); return; }
  await wait(BURST_MS + RECAP_HOLD);
  recapEl.classList.add('out');
  await wait(180);
  recapEl.classList.remove('on', 'out');
}

/* ---------- Hand-off (SLACK_SEND=bot): a reply the Verdict bot can't post (a DM, a private channel). Chris copies it
   and opens the conversation in Slack from one tap; the copy has to happen in that tap, as iOS requires. ---------- */
function handoff(acts) {
  return new Promise(done => {
    const el = document.createElement('div');
    el.className = 'handoff'; el.setAttribute('role', 'dialog'); el.setAttribute('aria-label', 'Send it in Slack');
    el.innerHTML = `<div class="handoff-card"><h2>Send ${acts.length > 1 ? 'these' : 'this'} in Slack</h2>
      <p>Verdict can’t post here for you. Copy it, then paste it in Slack.</p>
      ${acts.map((a, i) => `<div class="handoff-row"><b>${esc(a.who)}</b><q>${esc(a.what)}</q>
        <button type="button" class="handoff-go" data-i="${i}">Copy and open Slack</button></div>`).join('')}
      <button type="button" class="handoff-done">Done</button></div>`;
    app.appendChild(el);
    requestAnimationFrame(() => el.classList.add('on'));
    el.addEventListener('click', async e => {
      const go = e.target.closest('.handoff-go');
      if (go) {
        const a = acts[+go.dataset.i];
        try { await navigator.clipboard.writeText(a.what); toast('Copied'); } catch (_) { toast('Couldn’t copy: select the text instead'); }
        go.textContent = 'Opened in Slack'; go.classList.add('done');
        window.open(a.handoff, '_blank');
        return;
      }
      if (e.target.closest('.handoff-done')) { el.classList.remove('on'); setTimeout(() => el.remove(), 250); done(); }
    });
  });
}

let toastT = null;
function toast(msg) {
  const el = $('#toast');
  el.textContent = msg; el.classList.add('on');
  clearTimeout(toastT); toastT = setTimeout(() => el.classList.remove('on'), 1900);
}

/* =========================================================
   Tutorial: one sample card, the real gestures, nothing sent.
   Runs during setup (right after connecting, while the server
   backfills and frames the first cards), from the account
   panel's "Show tutorial", and in dev with ?tutorial.
   ========================================================= */
const TUT_CARD = {
  id: 'tutorial', title: 'Move the vendor demo?', version: 0,
  source: { ch: 'slack', from: 'Sam (sample)', time: '9:41 AM' },
  summary: 'Sam asks if Thursday’s vendor demo can move to Friday morning. You’re free Friday at 10.',
  options: {
    left: { short: 'Decline', title: 'Keep it on Thursday', summary: '',
      actions: [{ ch: 'slack', who: 'Sam (sample)', what: 'Let’s keep Thursday. That slot still works best for me.' }] },
    right: { short: 'Accept', title: 'Move it to Friday at 10', summary: '',
      actions: [{ ch: 'slack', who: 'Sam (sample)', what: 'Friday at 10 works. Go ahead and move it.' }] },
  },
};
const ARROW = d => `<svg class="coach-arrow ${d}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d === 'left' ? 'M19 12H5M11 6l-6 6 6 6' : 'M5 12h14M13 6l6 6-6 6'}"/></svg>`;
const TUT_STEPS = 4;   // accept, back, decline, send
let coachEl = null;
// The coach floats over the card: a glass pill (progress dots, the instruction, an arrow) and a blue touch point
// that acts the swipe out twice per step. Both hide while a finger is on the card.
function tutHint(text, dir, n = 0) {
  if (!coachEl) return;
  if (!text) { coachEl.classList.remove('on'); return; }
  const dots = Array.from({ length: TUT_STEPS }, (_, k) => `<i class="${k < n ? 'done' : k === n ? 'now' : ''}"></i>`).join('');
  coachEl.className = `coach on go-${dir}`;
  coachEl.innerHTML = `
    <div class="ghost"><span class="ghost-trail"></span><span class="ghost-dot"></span></div>
    <div class="coach-pill"><div class="coach-dots">${dots}</div>
      <div class="coach-line">${dir === 'left' ? ARROW('left') : ''}<span>${text}</span>${dir === 'right' ? ARROW('right') : ''}</div></div>`;
  announce(text);
}
// what to do next, from the face that's up
function tutStep(c) {
  const first = c.tut.n == null;
  if (c.side === 'right') c.tut.seenRight = true;
  // swiping only turns the card to an option to review; sending is the second swipe the same way
  const [n, text, dir] = c.side === 'right' ? [1, 'The <b>accept</b> reply, ready to send. Swipe left to go back.', 'left']
    : c.side === 'left' ? [3, 'The <b>decline</b> reply. Swipe left again to send it.', 'left']
    : c.tut.seenRight ? [2, 'Swipe <b>left</b> for the decline option.', 'left']
    : [0, 'Swipe <b>right</b> for the accept option.', 'right'];
  c.tut.n = n; c.tut.dir = dir;
  if (!first) buzz(10);
  tutHint(text, dir, n);
}
function tutNudge() {
  const pill = coachEl?.querySelector('.coach-pill');
  pill?.classList.remove('nudge'); void pill?.offsetWidth; pill?.classList.add('nudge');
  buzz(8);
}
// a full screen whose items fade in one at a time, then its button. A tap shows the rest at once.
function tutFade(items, button, label, cls = '') {
  const el = document.createElement('section');
  el.className = `tut-intro ${cls}`;
  el.setAttribute('role', 'dialog');
  el.setAttribute('aria-label', label);
  el.innerHTML = `<div class="ti-lines">${items.map((t, i) => t.replace('%d', `style="--d:${i ? 0.5 + i * 1.5 : 0.3}s"`)).join('')}</div>
    <button class="setup-primary ti-go" type="button" style="--d:${0.5 + items.length * 1.5}s">${button}</button>`;
  app.appendChild(el);
  el.addEventListener('pointerdown', e => { if (!e.target.closest('button')) el.classList.add('all'); });
  const b = $('.ti-go', el);
  let ready = REDUCED;   // the button works once it has faded in; a tap before that just shows everything
  b.addEventListener('animationend', () => { ready = true; b.focus(); }, { once: true });
  return new Promise(resolve => b.addEventListener('click', function go() {
    if (!ready) { el.classList.add('all'); return; }
    b.removeEventListener('click', go);
    el.classList.add('out'); setTimeout(() => el.remove(), 500); resolve();
  }));
}
// the opening: big centered lines, then Start
const tutIntro = () => tutFade(['<h1 class="ti-line" %d>Welcome to Verdict!</h1>',
  '<p class="ti-line" %d>Each card is a decision waiting on you.</p>',
  '<p class="ti-line" %d>Your <em>verdict</em> is sent instantly to the right people.</p>'], 'Start Tutorial', 'Welcome to Verdict');
// the close: the three buttons under every card, one at a time, then Continue
const tutOutro = () => tutFade([[MIC_SVG, 'Hold the <b>mic</b> to say what you want instead.'],
  [KBD_SVG, 'Tap the <b>keyboard</b> to type it instead.'],
  [ASK_SVG, 'Tap the <b>?</b> to ask about a card before you decide.']]
  .map(([svg, t]) => `<div class="ti-line ti-icon" %d><span>${svg}</span><p>${t}</p></div>`), 'Continue', 'More ways to answer', 'tut-outro');
let tutoring = false;
window.runTutorial = async function runTutorial() {
  if (tutoring) return;
  tutoring = true;
  // whatever the open card had up (the chat, a draft, the mic) closes, and its card stops moving
  closeAsk(); closeCompose(); closeMsg(false); endListen();
  app.classList.remove('composing', 'landing');
  undoEl.classList.remove('on');
  if (S?.active) { S.active.teaching = false; S.active.anim?.stop(); }
  const seen = S ? S.seen : new Set();
  table.querySelectorAll('.slot:not(.deck-slot), .end').forEach(el => el.remove());
  deckSlot.innerHTML = '';
  app.classList.remove('finished');
  app.classList.add('in-tutorial');
  S = { i: 0, results: [], active: null, wild: null, locked: true, seen, tutorial: true };
  const bar = document.createElement('div');
  bar.className = 'tut-bar';
  bar.innerHTML = '<button type="button" class="tut-skip">Skip</button>';
  $('.topbar').appendChild(bar);
  coachEl = document.createElement('div');
  coachEl.className = 'coach';
  coachEl.setAttribute('aria-hidden', 'true');
  app.appendChild(coachEl);
  let skip;
  const skipped = new Promise(r => { skip = r; });
  $('.tut-skip', bar).onclick = () => skip('skip');
  const touch = on => coachEl?.classList.toggle('touching', on);
  const down = () => touch(true), up = () => touch(false);
  app.addEventListener('pointerdown', down); addEventListener('pointerup', up); addEventListener('pointercancel', up);
  try {
    const go = await Promise.race([skipped, tutIntro()]);
    if (go === 'skip') return;
    const c = makeCard('decision', TUT_CARD);
    c.slot.classList.add('tut');
    S.active = c;
    let done;
    c.tut = { seenRight: false, done: () => done('done') };
    const finished = new Promise(r => { done = r; });
    setWrap(c, 0, 6, 0, 0.985);
    await nextFrame();
    await animate(c, { ry: 0, wrap: [0, 0, 0, 1], ms: 680, ease: 'deal', lift: true });
    c.side = 'front'; setBack(c, 'left');
    c.busy = false; S.locked = false;
    tutStep(c);
    if (await Promise.race([skipped, finished]) === 'skip') return;
    bar.remove();
    await Promise.race([skipped, tutOutro()]);
  } finally {
    app.removeEventListener('pointerdown', down); removeEventListener('pointerup', up); removeEventListener('pointercancel', up);
    bar.remove(); coachEl.remove(); coachEl = null;
    table.querySelectorAll('.slot:not(.deck-slot)').forEach(el => el.remove());
    app.querySelectorAll('.tut-intro').forEach(el => el.remove());
    app.classList.remove('in-tutorial');
    S = { ...S, tutorial: false, active: null, locked: true };
    tutoring = false;
  }
};

/* =========================================================
   Boot
   ========================================================= */
let starting = false;
async function start({ fresh = false } = {}) {
  if (starting) return;
  starting = true;
  try {
    let cards;
    try { cards = await loadDeck(fresh); await loadCalendar(); } catch (_) { cards = []; toast('Can’t reach the server'); }
    const want = new URLSearchParams(location.search).get('card');   // opened from a notification
    if (want) cards.sort((a, b) => (b.id === want) - (a.id === want));
    DECISIONS = cards;
    table.querySelectorAll('.slot:not(.deck-slot), .end').forEach(el => el.remove());
    app.classList.remove('finished');
    deckSlot.innerHTML = '';
    const seen = S ? S.seen : new Set();
    S = { i: 0, results: [], active: null, wild: null, locked: true, seen };
    renderCount();
    sizeFx();
    if (!DECISIONS.length && WORKING) {
      // nothing yet, but it's still reading: keep the spinner; refreshDeck deals the first card or the end screen
      showLoader('Reading your messages…');
      countEl.classList.remove('done'); countNum.textContent = '';   // no "all done" check while it's still reading
      app.classList.add('finished');
      return;
    }
    await hideLoader();
    if (!DECISIONS.length) return finish();
    dealNext(!localStorage.getItem('taught'));
    localStorage.setItem('taught', '1');
  } finally { starting = false; }
}
document.addEventListener('gesturestart', e => e.preventDefault());
window.restartDeck = start;   // after the tutorial from the account panel
// The logo: clear the table, replay the intro, and deal a freshly read deck (the server also checks mail right away)
$('#brand').addEventListener('click', () => {
  if (starting || tutoring || !S || S.tutorial || app.classList.contains('composing') || listenEl.classList.contains('on')) return;
  if (S.locked && !app.classList.contains('finished') || S.active?.dragging) return;   // mid-swipe or mid-send
  table.querySelectorAll('.slot:not(.deck-slot), .end').forEach(el => el.remove());
  deckSlot.innerHTML = '';
  app.classList.remove('finished', 'landing');
  countEl.classList.remove('done'); countNum.textContent = '';
  S.locked = true;
  showLoader('Loading', true);
  buzz(8);
  start({ fresh: true });
});
/* ---------- Simulation clock (dev mode's desktop stage note only) ---------- */
const DEV = document.documentElement.dataset.mode === 'dev';
async function showSim() {
  try { const r = await api('/api/sim'); $('#simNow').textContent = r.sim ? new Date(r.now).toLocaleString('en-US', { timeZone: 'America/Chicago', weekday: 'short', hour: 'numeric', minute: '2-digit' }) + (r.paused ? ' · paused' : '') : 'live'; if (!r.sim) $('#sim').remove(); } catch (_) {}
}
$('#sim')?.addEventListener('click', async e => {
  const b = e.target.closest('button[data-adv]'); if (!b) return;
  const bs = $('#sim').querySelectorAll('button'); bs.forEach(x => x.disabled = true);
  try { await api('/api/sim', { advance: +b.dataset.adv }); } catch (err) { toast(err.message); }
  bs.forEach(x => x.disabled = false);
  showSim(); refreshDeck();
});
if (DEV) { showSim(); setInterval(showSim, 15000); }
navigator.serviceWorker?.addEventListener('message', e => { if (e.data?.type === 'open-card') refreshDeck(); });
setInterval(refreshDeck, 10000);
// a newer build on the server: reload between cards, so an open tab never runs old code against new cards. The end
// screen and "Reading your messages…" leave the deck locked but are idle, so they reload too. A phone app that was in
// the background checks as soon as it's back, since its timers didn't run while it was away.
async function checkBuild() {
  if (!S || S.locked && !app.classList.contains('finished') || S.tutorial) return;   // !S: setup is still up
  try {
    const r = await fetch('/api/build', { cache: 'no-store' });
    const { build } = await r.json();
    if (build && document.documentElement.dataset.build && build !== document.documentElement.dataset.build) location.reload();
  } catch (_) {}
}
setInterval(checkBuild, 15000);
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') checkBuild(); });
// production: setup first (it includes the tutorial). Dev, or anyone: ?tutorial shows it before the deck.
const wantTutorial = new URLSearchParams(location.search).has('tutorial');
if (wantTutorial) { const q = new URLSearchParams(location.search); q.delete('tutorial'); history.replaceState(null, '', location.pathname + (q.size ? '?' + q : '')); }
(window.runSetup ? window.runSetup() : Promise.resolve()).catch(() => {})
  .then(() => wantTutorial && window.runTutorial()).catch(() => {}).then(start);
