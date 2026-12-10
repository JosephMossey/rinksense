/* RINKSENSE shared history pieces (NBA days, NFL weeks): the scroller, finished-game cards
   (real box score, our pregame projection, and the two compared) and the lock tracker. */
window.RSHist = (() => {
  'use strict';
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const norm = (s) => String(s || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[^a-z ]/g, '')
    .replace(/\b(jr|sr|ii|iii|iv|v)\b/g, '').replace(/\s+/g, ' ').trim();
  const CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
  const CROSS = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg>';
  const mark = (r) => (r == null ? '' : `<span class="hic ${r ? 'y' : 'x'}" title="${r ? 'Pregame pick was right' : 'Pregame pick was wrong'}" role="img" aria-label="${r ? 'Right' : 'Wrong'}">${r ? CHECK : CROSS}</span>`);
  const sg = (v) => (v > 0 ? `+${v}` : v < 0 ? `−${Math.abs(v)}` : '0');

  // ---------- the week/day scroller ----------
  function strip(el, { index, current, currentLabel, onPick }) {
    const keys = Object.values(index || {}).filter((x) => x.key !== current).sort((a, b) => a.first.localeCompare(b.first));
    const rec = (x) => (x && x.right + x.wrong ? ` · ${x.right}-${x.wrong}` : '');
    const pill = (k, label, on) => `<button class="hpill${on ? ' on' : ''}" data-k="${esc(k)}">${esc(label)}</button>`;
    el.innerHTML = `<button class="harr" data-d="-1" aria-label="Earlier">‹</button><div class="hpills">${keys.map((x) => pill(x.key, x.label + rec(x), false)).join('')}${pill(current, currentLabel + rec((index || {})[current]), true)}</div><button class="harr" data-d="1" aria-label="Later">›</button>`;
    const row = el.querySelector('.hpills');
    row.scrollLeft = row.scrollWidth;
    el.addEventListener('click', (e) => {
      const a = e.target.closest('.harr');
      if (a) { row.scrollBy({ left: a.dataset.d * 220, behavior: 'smooth' }); return; }
      const p = e.target.closest('.hpill'); if (!p) return;
      el.querySelectorAll('.hpill').forEach((x) => x.classList.toggle('on', x === p));
      onPick(p.dataset.k, p.dataset.k === current);
    });
  }
  function load(key, cb) {
    if (window.RS_HIST && window.RS_HIST[key]) { cb(window.RS_HIST[key]); return; }
    const s = document.createElement('script');
    s.src = `data/history/${encodeURIComponent(key)}.js`;
    s.onload = () => cb((window.RS_HIST || {})[key] || null);
    s.onerror = () => cb(null);
    document.head.appendChild(s);
  }

  // ---------- a finished game ----------
  // cfg: when(iso), proj(g) -> [away, home] projected points, projTable(g, team), finalTable(rows), compare(projRows, finalRows) -> [[label, proj, real]]
  function card(g, cfg) {
    const a = g.away, h = g.home, F = g.fin, [sa, sh] = F.score;
    const row = (t, s, win) => `<div class="hteam${win ? ' w' : ''}"><span>${esc(g.names[t])}</span><b>${s}</b></div>`;
    let pre = '<div class="hpre">No pregame prediction was saved for this game.</div>';
    if (g.p != null) {
      const fav = g.p >= 0.5 ? h : a, pp = cfg.proj(g);
      const proj = pp ? ` · proj. ${esc(pp[1] >= pp[0] ? h : a)} ${Math.round(Math.max(...pp))}-${Math.round(Math.min(...pp))}` : '';
      pre = `<div class="hpre">Pregame: ${esc(fav)} ${Math.round(Math.max(g.p, 1 - g.p) * 100)}%${proj}${g.rebuilt ? '<small>The pick was saved before kickoff. The projection was rebuilt after kickoff from pregame data only.</small>' : ''}</div>`;
    }
    const views = [['final', 'Final'], ...(g.box ? [['proj', 'Projection'], ['cmp', 'Compare']] : [])];
    const tables = [];
    for (const t of [h, a]) {
      tables.push(`<div class="hv" data-v="final" data-t="${esc(t)}"${t === h ? '' : ' hidden'}>${cfg.finalTable(F.box[t] || [])}</div>`);
      if (g.box) {
        tables.push(`<div class="hv" data-v="proj" data-t="${esc(t)}" hidden>${cfg.projTable(g, t)}</div>`);
        // one box score, every cell "actual / projected"
        const pp = cfg.proj(g), real = t === h ? sh : sa;
        const projRows = (g.box[t] || []).filter((r) => r.plays), finRows = F.box[t] || [];
        const pm = match(projRows), seen = new Set();
        const rows = finRows.map((f) => { const p = pm(f.name); if (p) seen.add(p); return [f.name, f, p]; })
          .concat(projRows.filter((p) => !seen.has(p)).map((p) => [p.name, null, p]));
        const cell = (a, p) => (a == null && p == null ? '–' : `<b>${a ?? '–'}</b><span class="hm"> / ${p ?? '–'}</span>`);
        const tr = rows.map(([nm, f, p]) => `<tr><td>${esc(nm.replace(/^(\S)\S*\s+/, '$1. '))}</td>${cfg.cols.map((c) => `<td>${f && f.dnp ? (c === cfg.cols[0] ? '<span class="hm">DNP</span>' : '') : cell(f ? c.a(f) : null, p ? c.p(p) : null)}</td>`).join('')}</tr>`).join('');
        tables.push(`<div class="hv" data-v="cmp" data-t="${esc(t)}" hidden><div class="hpts">${esc(t)} points <b>${real}</b><span class="hm"> / ${pp ? Math.round(t === h ? pp[1] : pp[0]) : '–'}</span><small>Actual / projected</small></div>
          <div class="tablebox nfbx"><table class="bxt hcmp"><thead><tr><th>Player</th>${cfg.cols.map((c) => `<th>${c.h}</th>`).join('')}</tr></thead><tbody>${tr}</tbody></table></div></div>`);
      }
    }
    return `<article class="card nbcard hcard"><div class="nbtop"><span class="gl">${cfg.when(g.time)}</span><span class="tag">${esc(F.status || 'Final')}</span></div>
      <div class="hhead"><div class="hrows">${row(a, sa, sa > sh)}${row(h, sh, sh > sa)}</div>${mark(g.right)}</div>${pre}
      <button class="whybtn hbtn" aria-expanded="false">Box score</button>
      <div class="hbox" hidden><div class="hctl"><div class="hseg">${views.map(([v, l], i) => `<button class="hsv${i ? '' : ' on'}" data-v="${v}">${l}</button>`).join('')}</div>
      <div class="bxtabs">${[h, a].map((t, i) => `<button class="bxtab htm${i ? '' : ' on'}" data-t="${esc(t)}">${esc(g.names[t])}</button>`).join('')}</div></div>
      ${tables.join('')}<p class="foot nbfoot">${!g.box ? '' : g.rebuilt ? 'Projection is the middle result of 10,000 simulations, rebuilt after kickoff from data that ended before this game (earlier games, injury report, same random seed). ' : 'Projection is the middle result of our 10,000 pregame simulations, saved before the game started and never changed. '}${cfg.source || 'Final box score from ESPN.'}</p></div></article>`;
  }
  function bind(root) {
    root.addEventListener('click', (e) => {
      const b = e.target.closest('.hbtn');
      if (b) { const w = b.nextElementSibling, open = w.hidden; w.hidden = !open; b.setAttribute('aria-expanded', String(open)); b.textContent = open ? 'Hide box score' : 'Box score'; return; }
      const c = e.target.closest('.hsv, .htm'); if (!c) return;
      const box = c.closest('.hbox');
      const grp = c.classList.contains('hsv') ? '.hsv' : '.htm';
      box.querySelectorAll(grp).forEach((x) => x.classList.toggle('on', x === c));
      const v = box.querySelector('.hsv.on').dataset.v, t = box.querySelector('.htm.on').dataset.t;
      box.querySelectorAll('.hv').forEach((x) => { x.hidden = x.dataset.v !== v || x.dataset.t !== t; });
    });
  }
  const match = (rows) => { const m = new Map(); rows.forEach((r) => m.set(norm(r.name), r)); return (n) => m.get(norm(n)); };

  // ---------- lock tracker (Track record) ----------
  function locks(el, rec, hist, label) {
    const tile = (l, v, s, cls = '') => `<div class="mstat"><div class="gl">${l}</div><div class="kv ${cls}">${v}</div><small>${s}</small></div>`;
    const wl = (R) => `${R.w}-${R.l}${R.p ? `-${R.p}` : ''}`;
    const KINDS = [['game', 'Game'], ['player', rec.player_sun ? 'Thu/Mon player' : 'Player'], ['player_sun', 'Sunday player']].filter(([k]) => rec[k]);
    const u = KINDS.reduce((s_, [k]) => s_ + (rec[k].units || 0), 0);
    const odds = (p) => (p > 0 ? `+${p}` : `${p}`);
    const res = (lk) => {
      if (lk.result === 'win') return mark(1);
      if (lk.result === 'loss') return mark(0);
      return `<span class="hpend">${lk.result ? esc(lk.result[0].toUpperCase() + lk.result.slice(1)) : 'Pending'}</span>`;
    };
    const rows = [];
    (hist || []).forEach((d) => KINDS.map(([k_]) => k_).forEach((k) => {
      const lk = d[k]; if (!lk) return;
      const un = lk.units != null && lk.result ? `${lk.units >= 0 ? '+' : '−'}${Math.abs(lk.units).toFixed(2)}u` : '';
      rows.push(`<div class="lrow"><span class="lwhen">${esc(label(d))}<small>${KINDS.find(([k_]) => k_ === k)[1]}</small></span><span class="lpick">${esc(lk.pick)}<small>${esc(lk.away)} @ ${esc(lk.home)}${lk.actual != null ? ` · finished with ${lk.actual}` : ''}</small></span><span class="lpr">${odds(lk.price)}</span><span class="lun">${un}</span>${res(lk)}</div>`);
    }));
    el.innerHTML = `<div class="gl lhd">Locks</div><div class="mstats prstats">${KINDS.map(([k, l]) => tile(`${l} locks`, wl(rec[k]), 'won-lost')).join('')}${tile('Units', `${u >= 0 ? '+' : '−'}${Math.abs(u).toFixed(2)}`, '1 unit per lock at the listed price', u > 0 ? 'up' : u < 0 ? 'dn' : '')}</div>
      <div class="llist">${rows.join('') || '<p class="pnote" style="padding:0 0 10px">No graded locks yet. Every lock is saved before its game and graded after it, misses included.</p>'}</div>`;
  }
  return { strip, load, card, bind, locks, match, norm, esc };
})();
