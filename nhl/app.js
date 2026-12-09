/* RINKSENSE NHL predictor page: tonight's games, goalies, what moves each game, skater projections, locks, track record, backtest. */
(() => {
  'use strict';
  const D = window.RS_NHL_TODAY, P = window.RS_NHL_PICKS || {}, V = window.RS_NHL_MODEL, H = window.RSHist;
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const pct = (p) => `${Math.round(p * 100)}%`;
  const tm = (iso) => new Date(iso).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' }) + ' ET';
  const dd = (iso) => new Date(iso + 'T12:00:00').toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric' });
  const odds = (p) => (p > 0 ? `+${p}` : `${p}`);
  const POS = { C: 'C', L: 'LW', R: 'RW', D: 'D' };
  if (!D) { $('nhGames').innerHTML = '<p class="empty">No games yet. Run scripts/nhl_daily.py.</p>'; return; }

  const made = new Date(D.made.replace(/Z$/, ':00Z'));
  $('nhTitle').textContent = D.games.length ? `${dd(D.date)}: ${D.games.length} game${D.games.length === 1 ? '' : 's'}` : `${dd(D.date)}: no games`;
  $('nhLede').textContent = `Each game's chances come from expected goals at 5-on-5 and on the power play, tonight's goalies, finishing, home ice, back-to-backs, rest and travel, with every final score worked out (overtime and shootouts included). Updated ${made.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' })} ET from ${D.season_games} games this season. Picks lock at puck drop and never change.`;

  // ---------- one game ----------
  const rec = (r) => `${r[0]}-${r[1]}-${r[2]}`;
  function goalies(g) {
    const one = (t) => {
      const x = g.goalies[t];
      if (!x || !x.pid) return `<div class="nhgk"><b>Unknown</b><small>no goalie found</small></div>`;
      const gs = x.gsax == null ? '' : `${x.gsax >= 0 ? '+' : '−'}${Math.abs(x.gsax).toFixed(1)} goals saved above expected`;
      return `<div class="nhgk"><span class="gl">${esc(t)}</span><b>${esc(x.name)} <em class="${x.src === 'probable' ? 'ok' : 'gs'}">${x.src === 'probable' ? 'ESPN probable' : 'our guess'}</em></b><small>${gs}${gs ? ' · recent, weighted' : ''}</small></div>`;
    };
    return `<div class="gl nhh">Goalies</div><div class="nhgks">${one(g.away)}${one(g.home)}</div>`;
  }
  function chips(g) {
    const items = g.why.filter((w) => Math.abs(w.v) >= 0.005).sort((x, y) => Math.abs(y.v) - Math.abs(x.v));
    if (!items.length) return '';
    const S = g.sched || {};
    const note = (w) => {
      if (w.k === 'rest') {
        const tired = [g.away, g.home].filter((t) => S[t] && S[t].b2b);
        return tired.length ? `${tired.join(' and ')} on a back-to-back` : 'Rest and travel';
      }
      return w.label;
    };
    return `<div class="gl nhh">What moves it <small>win chance for each side, switching one piece to league average</small></div><div class="nhchips">${items.map((w) => `<span class="nhchip ${w.v > 0 ? 'hm' : 'aw'}">${esc(note(w))} <b>${esc(w.v > 0 ? g.home : g.away)} +${(Math.abs(w.v) * 100).toFixed(1)}%</b></span>`).join('')}</div>`;
  }
  function teamTable(g) {
    const T = g.teams, L = g.lg, a = g.away, h = g.home;
    const r = (lab, k, fmt, good) => `<tr><td>${lab}</td><td>${fmt(T[a][k])}</td><td>${fmt(T[h][k])}</td><td class="hm">${fmt(L[good] ?? 0)}</td></tr>`;
    const f2 = (v) => v.toFixed(2), f1 = (v) => v.toFixed(1), fp = (v) => `${v >= 1 ? '+' : '−'}${Math.abs((v - 1) * 100).toFixed(0)}%`;
    return `<details class="smp"><summary>Team numbers behind it</summary><div class="tablebox"><table class="bxt nhtt"><thead><tr><th></th><th>${esc(a)}</th><th>${esc(h)}</th><th>League</th></tr></thead><tbody>
      ${r('5v5 xG for / 60', 'ev_o', f2, 'ev')}${r('5v5 xG against / 60', 'ev_d', f2, 'ev')}${r('Power play xG / 60', 'pp_o', f2, 'pp')}${r('Penalty kill xG against / 60', 'pk_d', f2, 'pp')}
      ${r('Power-play minutes drawn', 'draw', f1, 'pp_min')}${r('Short-handed minutes', 'take', f1, 'pp_min')}
      <tr><td>Finishing (goals vs xG)</td><td>${fp(T[a].fin)}</td><td>${fp(T[h].fin)}</td><td class="hm">0%</td></tr></tbody></table></div>
      <p class="foot nbfoot">Per game, weighted toward recent games and padded toward league average while samples are small. Last season carries over at reduced weight.</p></details>`;
  }
  function skaters(g) {
    if (!g.players) return '';
    const tab = (t, on) => `<button class="bxtab${on ? ' on' : ''}" data-t="${esc(t)}">${esc(g.names[t])}</button>`;
    const tbl = (t) => `<table class="bxt" data-t="${esc(t)}"${t === g.home ? '' : ' hidden'}><thead><tr><th>Player</th><th>TOI</th><th>Shots</th><th>Goal</th><th>Point</th><th>vs pos.</th></tr></thead><tbody>${g.players[t].map((r) => `<tr><td>${esc(r.name)} <span class="pos">${POS[r.pos] || r.pos}</span></td><td>${r.toi.toFixed(0)}</td><td>${r.sog.toFixed(1)}</td><td>${pct(r.p_g)}</td><td>${pct(r.p_pt)}</td><td class="${r.vs_pos >= 1.03 ? 'up' : r.vs_pos <= 0.97 ? 'dn' : ''}">${r.vs_pos >= 1 ? '+' : '−'}${Math.abs((r.vs_pos - 1) * 100).toFixed(0)}%</td></tr>`).join('')}</tbody></table>`;
    return `<div class="bx"><div class="gl bxh">Top shooters tonight</div><div class="bxtabs">${tab(g.home, true)}${tab(g.away, false)}</div>${tbl(g.home)}${tbl(g.away)}
      <p class="foot nbfoot">Shots: expected shots on goal. Goal / Point: chance of 1+ goal / 1+ point. vs pos.: how many shots tonight's opponent allows to his position (C, LW, RW or D) compared with an average team. Lineups are each team's last game; ice time is his last 10 games.</p></div>`;
  }
  function card(g) {
    if (g.fin) return H.card(g, HCFG);
    const a = g.away, h = g.home;
    const head = `<div class="nbtop"><span class="gl">${tm(g.time)}</span><span class="tag ${g.state === 'pre' ? '' : 'lock'}">${g.state === 'pre' ? 'Open until puck drop' : g.nopick ? 'No pick: started before the run' : `Locked · ${esc(g.status)}`}</span></div>`;
    if (g.nopick || g.p == null) return `<article class="card nbcard">${head}<div class="nbteam"><span>${esc(g.names[a])}</span></div><div class="nbteam"><span>${esc(g.names[h])}</span></div></article>`;
    const ph = Math.round(g.p * 100);
    const S = g.sched || {};
    const row = (t, v, cls, side) => `<div class="nbteam"><span><i class="tdot ${cls}"></i>${esc(g.names[t])} <small>${rec(g.rec[t])} · ${side}${S[t] && S[t].b2b ? ' · 2nd night of back-to-back' : ''}</small></span><b>${v}%</b></div>`;
    if (!g.exp) return `<article class="card nbcard">${head}${row(a, 100 - ph, 'a', 'away')}${row(h, ph, 'd', 'home')}<p class="foot nbfoot">Locked earlier at ${esc(h)} ${pct(g.p)}.</p></article>`;
    const fav = g.exp[1] >= g.exp[0] ? h : a;
    const pl = fav === h ? g.pl.home_m15 : 1 - g.pl.away_p15;
    const tile = (l, v, s) => `<div><span class="gl">${l}</span><b>${v}</b><small>${s}</small></div>`;
    return `<article class="card nbcard">${head}${row(a, 100 - ph, 'a', 'away')}${row(h, ph, 'd', 'home')}
      <div class="prbar nbbar"><i style="width:${100 - ph}%"></i><i style="width:${ph}%"></i></div>
      <div class="mstat6 nhst">${tile('Expected goals', `${esc(a)} ${g.exp[0].toFixed(1)} – ${g.exp[1].toFixed(1)} ${esc(h)}`, 'average final score')}
        ${tile('Puck line', `${esc(fav)} −1.5 · ${pct(pl)}`, 'wins by 2 or more')}
        ${tile('Overtime', pct(g.ot), 'tied after 60 minutes')}
        ${tile('Total goals', `${g.total_q[1]}`, `8 in 10 games: ${g.total_q[0]} to ${g.total_q[2]}`)}</div>
      ${goalies(g)}${chips(g)}${skaters(g)}${teamTable(g)}</article>`;
  }
  const HCFG = {
    source: 'Final box score from the NHL game feed.',
    when: (iso) => `${new Date(iso).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'America/New_York' })} · ${tm(iso)}`,
    proj: (g) => g.exp || null,
    projTable: (g, t) => `<div class="tablebox nfbx"><table class="bxt"><thead><tr><th>Player</th><th>TOI</th><th>Shots</th><th>Goal</th><th>Point</th></tr></thead><tbody>${(g.box[t] || []).map((r) => `<tr><td>${esc(r.full || r.name)} <span class="pos">${POS[r.pos] || r.pos}</span></td><td>${r.toi.toFixed(0)}</td><td>${r.sog.toFixed(1)}</td><td>${pct(r.p_g)}</td><td>${pct(r.p_pt)}</td></tr>`).join('')}</tbody></table></div>`,
    finalTable: (rows) => `<div class="tablebox nfbx"><table class="bxt"><thead><tr><th>Player</th><th>TOI</th><th>Shots</th><th>G</th><th>A</th><th>Pts</th></tr></thead><tbody>${rows.map((r) => `<tr><td>${esc(r.name)} <span class="pos">${POS[r.pos] || r.pos}</span></td><td>${Math.round(r.toi)}</td><td>${r.sog}</td><td>${r.g}</td><td>${r.a}</td><td>${r.pts}</td></tr>`).join('')}</tbody></table></div>`,
    cols: [{ h: 'TOI', a: (f) => Math.round(f.toi), p: (r) => Math.round(r.toi) }, { h: 'Shots', a: (f) => f.sog, p: (r) => r.sog.toFixed(1) },
      { h: 'G', a: (f) => f.g, p: (r) => r.g.toFixed(1) }, { h: 'Pts', a: (f) => f.pts, p: (r) => r.pts.toFixed(1) }],
  };
  const render = (games, empty) => { $('nhGames').innerHTML = games.map(card).join('') || `<p class="empty">${empty}</p>`; };
  const head0 = [$('nhTitle').textContent, $('nhLede').textContent];
  render(D.games, 'No NHL games today.');
  H.bind($('nhGames'));
  H.strip($('nhStrip'), {
    index: window.RS_HIST_INDEX, current: D.date, currentLabel: 'Today',
    onPick: (key, isNow) => {
      if (isNow) { [$('nhTitle').textContent, $('nhLede').textContent] = head0; render(D.games, 'No NHL games today.'); return; }
      $('nhGames').innerHTML = '<p class="empty">Loading…</p>';
      H.load(key, (W) => {
        const gs = W ? Object.values(W.games).sort((x, y) => x.time.localeCompare(y.time)).map((g) => (g.fin || g.state !== 'pre' ? g : { ...g, state: 'post', status: 'result after the next update' })) : [];
        const meta = (window.RS_HIST_INDEX || {})[key] || {};
        $('nhTitle').textContent = `${dd(key)}: results`;
        $('nhLede').textContent = `Final scores and box scores next to the predictions we saved before each puck drop. Picks right: ${meta.right || 0} of ${(meta.right || 0) + (meta.wrong || 0)}${meta.pending ? `, ${meta.pending} still to be graded` : ''}.`;
        render(gs, 'No games saved for this day.');
      });
    },
  });
  $('nhGames').addEventListener('click', (e) => {
    const b = e.target.closest('.bx .bxtab');
    if (!b) return;
    const box = b.closest('.bx');
    box.querySelectorAll('.bxtab').forEach((x) => x.classList.toggle('on', x === b));
    box.querySelectorAll('.bxt').forEach((x) => { x.hidden = x.dataset.t !== b.dataset.t; });
  });

  // ---------- lock of the day ----------
  function lockBox() {
    const LK = D.locks;
    if (!LK) return '';
    const why = (c, kind) => {
      const g = D.games.find((x) => x.id === String(c.gid));
      if (kind === 'player') {
        const r = g && g.box ? (g.box[c.team] || []).find((x) => x.pid === c.pid) : null;
        const L = [`We project ${c.proj} ${esc(c.stat)}; he goes ${c.side} ${c.line} in ${Math.round(c.raw * 100)}% of our model's outcomes, pulled halfway to the book's ${Math.round(c.book * 100)}% (${Math.round(c.ours * 100)}%).`];
        if (r) L.push(`About ${r.toi.toFixed(0)} minutes of ice time; tonight's opponent allows ${r.vs_pos >= 1 ? 'more' : 'fewer'} shots to his position than average (${r.vs_pos >= 1 ? '+' : '−'}${Math.abs((r.vs_pos - 1) * 100).toFixed(0)}%).`);
        return L;
      }
      if (!g) return [];
      const L = [];
      if (c.type === 'total') L.push(`We expect ${(g.exp[0] + g.exp[1]).toFixed(1)} goals; the line is ${c.line}.`);
      if (c.type === 'moneyline') L.push(`We give ${esc(c.team)} ${Math.round(c.ours * 100)}% to win.`);
      if (c.type === 'spread') L.push(`Puck line ${esc(c.pick)}: wins in ${Math.round(c.ours * 100)}% of our outcomes.`);
      L.push(`That bet wins ${Math.round(c.ours * 100)}% of the time by our numbers, against the book's ${Math.round(c.book * 100)}% once its margin is taken out.`);
      return L;
    };
    const card = (kind) => {
      const c = LK.today[kind], R = LK.record[kind];
      const recb = `<div class="lkrec"><span>Record <b>${R.w}–${R.l}${R.p ? `–${R.p}` : ''}</b></span><span>Units <b>${R.units >= 0 ? '+' : ''}${R.units.toFixed(2)}</b></span></div>`;
      if (!c) {
        const msg = kind === 'player' ? (LK.log && LK.log.props && LK.log.props.startsWith('no ODDS') ? 'Waiting for player prop odds: the odds key isn\'t set up yet.' : 'No player prop today cleared our checks.') : 'No game line today where we disagree with the book.';
        return `<div class="lkpane" data-k="${kind}"${kind === 'game' ? '' : ' hidden'}><p class="pnote">${msg}</p>${recb}</div>`;
      }
      const g = D.games.find((x) => x.id === String(c.gid));
      const locked = g && g.state !== 'pre';
      const runners = (LK.today[kind + '_runners'] || []).slice(0, 4).map((r) => `<tr><td>${esc(r.pick)}${r.away ? `<small>${esc(r.away)} @ ${esc(r.home)}</small>` : ''}</td><td>${odds(r.price)}</td><td>${Math.round(r.book * 100)}%</td><td>${Math.round(r.ours * 100)}%</td><td>+${(r.edge * 100).toFixed(1)}%</td></tr>`).join('');
      return `<div class="lkpane" data-k="${kind}"${kind === 'game' ? '' : ' hidden'}>
        <div class="lkpick">${esc(c.pick)} <span>${odds(c.price)} · DraftKings</span></div>
        <div class="lksub">${esc(c.away)} @ ${esc(c.home)} · ${tm(c.time)} · ${locked ? 'locked at puck drop' : 'can still change until puck drop'}</div>
        <div class="mstat6 lkst"><div><span class="gl">Book says</span><b>${Math.round(c.book * 100)}%</b><small>its price, margin removed</small></div><div><span class="gl">We say</span><b class="gold">${Math.round(c.ours * 100)}%</b><small>our model</small></div><div><span class="gl">Edge</span><b>+${(c.edge * 100).toFixed(1)}%</b><small>our chance minus the book's</small></div></div>
        <ul class="lkwhy">${why(c, kind).map((x) => `<li>${x}</li>`).join('')}</ul>
        ${runners ? `<details class="lkrun"><summary>Runners-up</summary><table class="bxt"><thead><tr><th>Bet</th><th>Price</th><th>Book</th><th>Us</th><th>Edge</th></tr></thead><tbody>${runners}</tbody></table></details>` : ''}
        ${recb}</div>`;
    };
    return `<div class="lkhead"><span class="lkword">Lock of the day</span><div class="bxtabs"><button class="lktab bxtab on" data-k="game">Game lock</button><button class="lktab bxtab" data-k="player">Player lock</button></div></div>
      ${card('game')}${card('player')}
      <p class="foot nbfoot">Just for fun, not betting advice. Game lines from DraftKings via ESPN; player shot props via The Odds API. The player lock's "We say" is pulled halfway toward the book. Picks can change until puck drop, then they're locked and graded the next morning (1 unit per lock at the listed price), misses included.</p>`;
  }
  $('lock').innerHTML = lockBox();
  $('lock').addEventListener('click', (e) => {
    const b = e.target.closest('.lktab'); if (!b) return;
    $('lock').querySelectorAll('.lktab').forEach((x) => x.classList.toggle('on', x === b));
    $('lock').querySelectorAll('.lkpane').forEach((x) => { x.hidden = x.dataset.k !== b.dataset.k; });
  });

  // ---------- track record ----------
  const graded = Object.entries(P).filter(([, p]) => p.final).sort((x, y) => y[1].date.localeCompare(x[1].date));
  const s = D.summary, stat = (v, l, t) => `<div class="mstat"><div class="gl">${l}</div><div class="kv">${v}</div><small>${t}</small></div>`;
  const first = Object.values(P).map((p) => p.date).sort()[0];
  $('recSub').textContent = first ? `Since ${dd(first)}` : '';
  $('recStats').innerHTML = stat(s.n ? `${s.right} / ${s.n}` : '0 / 0', 'Picked right', s.n ? `${Math.round((s.right / s.n) * 100)}%` : 'grading starts after the first games finish') +
    stat(s.brier != null ? s.brier.toFixed(3) : '–', 'Brier, live', 'lower is better; a coin flip is 0.250');
  $('recList').innerHTML = graded.length ? graded.slice(0, 40).map(([, p]) => {
    const pick = p.p >= 0.5 ? p.home : p.away, w = p.final[1] > p.final[0] ? p.home : p.away;
    return `<div class="recrow"><span>${esc(p.away)} @ ${esc(p.home)}<small>${dd(p.date)}</small></span><span>${esc(pick)} ${pct(Math.max(p.p, 1 - p.p))}</span><span class="prr ${p.right ? 'good' : 'bad'}">${p.right ? 'Right' : 'Wrong'}<small>${esc(w)} ${Math.max(...p.final)}–${Math.min(...p.final)}</small></span></div>`;
  }).join('') : '<p class="pnote" style="padding:0 0 10px">No finished picks yet. Each pick is saved before puck drop and graded the next morning, misses included.</p>';
  if (D.locks) H.locks($('lockRec'), D.locks.record, [{ date: D.date, ...D.locks.today }, ...(D.locks.history || [])].filter((d) => d.game || d.player),
    (d) => new Date(d.date + 'T12:00:00').toLocaleDateString('en-US', { month: 'short', day: 'numeric' }));

  // ---------- backtest ----------
  if (V && V.test) {
    const t = V.test, k = Object.keys(t), n = k.reduce((x, y) => x + t[y].n, 0);
    const avg = (f) => k.reduce((x, y) => x + t[y][f] * t[y].n, 0) / n;
    $('btStats').innerHTML = stat(avg('brier').toFixed(3), 'Brier', `vs ${avg('brier_home').toFixed(3)} always picking home`) +
      stat(`${(avg('right') * 100).toFixed(1)}%`, 'Picked right', `${n.toLocaleString('en-US')} games, 2024-25 and 2025-26`) +
      stat(V.xg_test.auc.toFixed(3), 'xG model (AUC)', 'tells goals from non-goals, on shots it never saw') +
      (V.players ? stat(`${V.players[k[k.length - 1]].sog.mae.toFixed(2)}`, 'Shots miss per player', `vs ${V.players[k[k.length - 1]].sog.mae_naive.toFixed(2)} using his own average`) : '');
    $('btFoot').textContent = 'Every 2024-25 and 2025-26 regular-season game, predicted from earlier games only, with every setting chosen on 2023-24 (xG fit on 2022-24). Hockey is close to a coin flip game to game: even a good model rarely calls more than 60% right.';
  }
  window.RS_NHL_PAGE = { games: D.games.length };
})();
