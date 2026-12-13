"""Local review tool for the single human reviewer.

  python3 eval/review.py --run v0          # then open http://127.0.0.1:8790

Tabs:
  Events: check the pre-filled answer-key events per day (keep or drop, fix the decision, add missed ones). Saves to
          gold/events.jsonl and gold/mustcatch.jsonl.
  Judge:  agree or disagree with the judge on a run's cards. Saves to gold/judge_labels.jsonl, which calibrate.py
          compares against the judge.
Only listens on 127.0.0.1.
"""
import argparse, json, os, sys, http.server, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import corpus as K, gold, judge

G = os.path.join(HERE, 'gold')


def _load(n): return gold.load(n)
def _save(n, rows):
    tmp = os.path.join(G, n + '.tmp')
    with open(tmp, 'w') as f:
        for r in rows: f.write(json.dumps(r) + '\n')
    os.replace(tmp, os.path.join(G, n))


def msg(i, lim=600):
    m = K.BY_ID.get(i)
    return None if not m else {'id': i, 't': m['ts_local'][5:16].replace('T', ' '), 'who': 'CHRIS' if m['direction'] == 'out' else m['sender'],
                               'thread': m['thread_title'], 'body': ' '.join(m['body'].split())[:lim]}


def day_payload(day):
    ev = [e for e in _load('events.jsonl') if e['date'] == day]
    for e in ev:
        ids = (e.get('trigger_ids') or [])[:5]
        e['_trig'] = [msg(i) for i in ids if msg(i)]
        tid = K.BY_ID[ids[0]]['thread_id'] if ids and ids[0] in K.BY_ID else None
        e['_after'] = [msg(m['id'], 300) for m in K.after_messages(tid, K.BY_ID[ids[0]]['ts'])][:6] if tid else []
    mc = [x for x in _load('mustcatch.jsonl') if x['day'] == day]
    segs = K.segments_for_day(day)
    for x in mc:
        vis, after = segs.get(x['burst_key'], ([], []))
        x['_msgs'] = [msg(m['id'], 300) for m in vis][-8:] + [msg(m['id'], 300) for m in after[:2]]
    return {'events': ev, 'mustcatch': mc}


def judge_payload(run):
    rd = os.path.join(HERE, 'runs', run)
    recs = [json.loads(l) for l in open(os.path.join(rd, 'records.jsonl'))]
    J = json.load(open(os.path.join(rd, 'judgments.json')))
    labels = {(l['run'], l['card_id']): l for l in _load('judge_labels.jsonl')}
    out = []
    for r in recs:
        c = r.get('card')
        if not c or c['card_id'] not in J or 'error' in J[c['card_id']]: continue
        later, _ = judge.answer_key(r, [])
        out.append({'card': c, 'thread': r['thread_title'], 'day': r['day'], 'judge': J[c['card_id']],
                    'msgs': [msg(i, 500) for i in r['message_ids']][-8:], 'later': later[:5],
                    'label': labels.get((run, c['card_id']))})
    return out


class H(http.server.BaseHTTPRequestHandler):
    def _send(self, code, body, ctype='application/json'):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code); self.send_header('Content-Type', ctype); self.send_header('Content-Length', len(b))
        self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = dict(urllib.parse.parse_qsl(u.query))
        if u.path == '/': return self._send(200, PAGE.replace('__RUN__', RUN), 'text/html; charset=utf-8')
        if u.path == '/api/days': return self._send(200, json.dumps(json.load(open(os.path.join(G, 'splits.json')))))
        if u.path == '/api/day': return self._send(200, json.dumps(day_payload(q['day'])))
        if u.path == '/api/judge': return self._send(200, json.dumps(judge_payload(q.get('run', RUN))))
        self._send(404, '{}')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])) or b'{}')
        p = urllib.parse.urlparse(self.path).path
        if p == '/api/event':
            rows = _load('events.jsonl'); clean = {k: v for k, v in body.items() if not k.startswith('_')}
            idx = {r['event_id']: i for i, r in enumerate(rows)}
            if clean['event_id'] in idx: rows[idx[clean['event_id']]] = clean
            else: rows.append(clean)
            _save('events.jsonl', rows); return self._send(200, '{"ok":true}')
        if p == '/api/mustcatch':
            rows = _load('mustcatch.jsonl')
            for r in rows:
                if r['burst_key'] == body['burst_key']: r['is_decision'] = body['is_decision']; r['reviewed'] = True
            _save('mustcatch.jsonl', rows); return self._send(200, '{"ok":true}')
        if p == '/api/judge_label':
            rows = [r for r in _load('judge_labels.jsonl') if (r['run'], r['card_id']) != (body['run'], body['card_id'])]
            rows.append(body); _save('judge_labels.jsonl', rows); return self._send(200, '{"ok":true}')
        self._send(404, '{}')

    def log_message(self, *a): pass


PAGE = r"""<!doctype html><meta charset=utf-8><title>Eval review</title>
<style>body{font:14px/1.45 system-ui,sans-serif;margin:0;background:#f6f5f1;color:#222}header{position:sticky;top:0;background:#222;color:#fff;padding:8px 14px;display:flex;gap:10px;align-items:center;z-index:2}
header button,header select{font:inherit}main{max-width:1100px;margin:0 auto;padding:14px}.e{background:#fff;border:1px solid #ddd;border-radius:8px;padding:10px 12px;margin:10px 0}
.e.ok{border-left:5px solid #2a7}.e.drop{opacity:.5}.m{font:12.5px/1.35 ui-monospace,monospace;background:#f2f2f2;padding:3px 6px;margin:2px 0;border-radius:4px;white-space:pre-wrap}.m.c{background:#e6f0ff}
label{display:block;margin:4px 0}input[type=text],textarea{width:100%;box-sizing:border-box;font:inherit}textarea{height:40px}.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.k{color:#777;font-size:12px}.bad{color:#b33}.good{color:#2a7}button{cursor:pointer}.pill{display:inline-block;padding:1px 6px;border-radius:9px;background:#eee;margin-right:4px;font-size:12px}
.opt{border:1px solid #eee;border-radius:6px;padding:6px;margin:4px 0}</style>
<header><b>Eval review</b><button onclick="tab='events';render()">Events</button><button onclick="tab='judge';render()">Judge (run __RUN__)</button><select id=day onchange="render()"></select><span id=prog class=k></span></header><main id=main></main>
<script>
let tab='events', D={}, RUN='__RUN__';
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const M=m=>`<div class="m ${m.who=='CHRIS'?'c':''}">[${esc(m.t)}] ${esc(m.thread)} · <b>${esc(m.who)}</b>: ${esc(m.body)}</div>`;
async function post(u,b){await fetch(u,{method:'POST',body:JSON.stringify(b)})}
async function init(){const s=await (await fetch('/api/days')).json();day.innerHTML=[...s.dev.map(d=>`<option>${d}</option>`),...s.test.map(d=>`<option value=${d}>${d} (held-out)</option>`)].join('');render()}
async function render(){ if(tab=='events') return renderEvents(); return renderJudge() }
async function renderEvents(){ const d=day.value; D=await (await fetch('/api/day?day='+d)).json();
 const ev=D.events, n=ev.filter(e=>e.reviewed).length; prog.textContent=`${n}/${ev.length} events reviewed`;
 let h=`<p class=k>Check each event. <b>Keep</b> if it's a real decision ask for Chris, fix the decision if wrong, then press <b>✓ Reviewed</b>. Held-out days: review the events but never look at model output for them.</p>`;
 h+=ev.map((e,i)=>`<div class="e ${e.reviewed?'ok':''} ${e.keep===false?'drop':''}"><div class=row><b>${esc(e.event_id)}</b><span class=pill>${esc(e.category)}</span><span class=k>${esc(e.coder)}${e.demo_pick?' · demo '+e.demo_pick:''}</span></div>
 <label>Title <input type=text data-i=${i} data-f=title value="${esc(e.title)}"></label>
 <label>Question (what Chris must decide) <input type=text data-i=${i} data-f=question value="${esc(e.question)}"></label>
 ${e._trig.map(M).join('')}<div class=k>Chris afterwards in this thread:</div>${(e._after.length?e._after.map(M).join(''):'<div class=k>(nothing)</div>')}
 <label>Decision Chris made <textarea data-i=${i} data-f=decision>${esc(e.decision)}</textarea></label>
 <div class=row><label>source <select data-i=${i} data-f=decision_source>${['message','inferred','call_or_meeting','none'].map(o=>`<option ${o==e.decision_source?'selected':''}>${o}</option>`).join('')}</select></label>
 <label>card type <select data-i=${i} data-f=card_type>${['','reroute','schedule','press','access','money','outreach','intro','general'].map(o=>`<option ${o==(e.card_type||'')?'selected':''}>${o}</option>`).join('')}</select></label>
 <label>deadline <input type=text style="width:160px" data-i=${i} data-f=deadline value="${esc(e.deadline||'')}"></label>
 <label><input type=checkbox data-i=${i} data-f=keep ${e.keep!==false?'checked':''}> keep</label>
 <button onclick="saveEv(${i},true)">✓ Reviewed</button></div></div>`).join('');
 const miss=D.mustcatch.filter(x=>!x.is_decision);
 h+=`<h3>Chris replied here, but no event recorded (${miss.length})</h3><p class=k>If one of these is a real decision, mark it: it becomes an event stub you can fill in above.</p>`;
 h+=miss.map(x=>`<div class="e ${x.reviewed?'ok':''}"><b>${esc(x.thread_title)}</b> <span class=k>${esc(x.source)}</span>${x._msgs.map(M).join('')}
 <div class=row><button onclick='mc(${JSON.stringify(x.burst_key)},true)'>Is a decision</button><button onclick='mc(${JSON.stringify(x.burst_key)},false)'>Not a decision</button></div></div>`).join('');
 main.innerHTML=h;
 main.querySelectorAll('[data-f]').forEach(el=>el.onchange=()=>{const e=D.events[el.dataset.i];e[el.dataset.f]=el.type=='checkbox'?el.checked:el.value;saveEv(+el.dataset.i,false)}) }
async function saveEv(i,rev){const e=D.events[i]; if(rev)e.reviewed=true; await post('/api/event',e); if(rev)renderEvents()}
async function mc(k,v){await post('/api/mustcatch',{burst_key:k,is_decision:v});
 if(v){const x=D.mustcatch.find(x=>x.burst_key==k);const id='h-'+Math.random().toString(36).slice(2,7);
  await post('/api/event',{event_id:id,date:day.value,title:x.thread_title,category:'other',question:'',decision:'',decision_source:'message',trigger_ids:x._msgs.filter(m=>m.who!='CHRIS').slice(0,3).map(m=>m.id),all_evidence_ids:x._msgs.map(m=>m.id),coder:'human',reviewed:false,keep:true,deadline:null,card_type:null})}
 renderEvents()}
async function renderJudge(){ const J=await (await fetch('/api/judge?run='+RUN)).json(); const n=J.filter(x=>x.label).length; prog.textContent=`${n}/${J.length} cards labelled (aim for ~40)`;
 main.innerHTML=`<p class=k>For each card, say whether YOU agree with each judge verdict. Only the dev days' cards are here. Unsure → skip.</p>`+J.map((x,i)=>{const j=x.judge,c=x.card,L=x.label||{};
 const yn=(f,txt)=>`<span class=row>${txt} <button onclick="lab(${i},'${f}',true)" style="${L[f]===true?'background:#bfe':''}">agree</button><button onclick="lab(${i},'${f}',false)" style="${L[f]===false?'background:#fbb':''}">disagree</button></span>`;
 return `<div class="e ${x.label?'ok':''}"><b>${esc(x.day)} · ${esc(x.thread)}</b> <span class=pill>${esc(c.type)}</span> ${esc(c.title)}
 ${x.msgs.map(M).join('')}<p><b>Summary:</b> ${esc(c.summary)}</p>
 <div class=k>Judge claims: ${j.claims.map(k=>`<span class="${k.verdict=='supported'?'good':'bad'}">[${k.verdict}] ${esc(k.claim)}</span>`).join(' · ')}</div>
 ${yn('summary_ok','Judge says summary is '+(j.claims.every(k=>k.verdict=='supported')?'<b class=good>fully supported</b>':'<b class=bad>NOT fully supported</b>'))}
 ${yn('real_ask','Judge says real ask: <b>'+j.real_ask+'</b>')} ${yn('distinct','Judge says options distinct: <b>'+j.distinct+'</b>')}
 ${c.options.map((o,k)=>`<div class=opt><b>Option ${k+1}</b>: ${esc(o.label)} <span class=k>[judge: hit=${j.options[k].hit}, plausible=${j.options[k].plausible}, draft=${j.options[k].draft_match}] ${esc(j.options[k].note)}</span>
  ${o.actions.map(a=>`<div class=m>${esc(a.verb)} → ${esc(a.to)}: "${esc(a.text)}"</div>`).join('')}${yn('hit'+(k+1),'hit verdict')} ${yn('plausible'+(k+1),'plausible verdict')}</div>`).join('')}
 <div class=k>What Chris actually sent next:</div>${x.later.length?x.later.map(s=>`<div class="m c">${esc(s)}</div>`).join(''):'<div class=k>(nothing)</div>'}</div>`}).join('');
 window._J=J}
async function lab(i,f,v){const x=_J[i];x.label=Object.assign(x.label||{run:RUN,card_id:x.card.card_id},{[f]:v});await post('/api/judge_label',x.label);renderJudge()}
init();
</script>"""

if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('--run', default='v0'); ap.add_argument('--port', type=int, default=8790)
    a = ap.parse_args(); RUN = a.run
    print(f'review: http://127.0.0.1:{a.port}  (run {RUN})')
    http.server.ThreadingHTTPServer(('127.0.0.1', a.port), H).serve_forever()
