/* RINKSENSE NBA predictor page: tonight's simulated games, locked track record, backtest. */
(() => {
  'use strict';
  const D = window.RS_NBA_TODAY, P = window.RS_NBA_PICKS || {}, V = window.RS_NBA_MODEL;
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const pct = (p) => `${Math.round(p * 100)}%`;
  const sgn = (v, d = 1) => `${v >= 0 ? '+' : '−'}${Math.abs(v).toFixed(d)}`;
  const tm = (iso) => new Date(iso).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' }) + ' ET';
  const dd = (iso) => new Date(iso + 'T12:00:00').toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric' });
  const RATE = { to: 'turnovers', ft: 'free-throw trips', s3: 'three-point volume', p2: 'two-point shooting', p3: 'three-point shooting', ftp: 'free-throw shooting', orb: 'offensive rebounding' };
  if (!D) { $('nbGames').innerHTML = '<p class="empty">No games yet. Run scripts/nba_daily.py.</p>'; return; }

  const made = new Date(D.made.replace(/Z$/, ':00Z'));
  $('nbTitle').textContent = D.games.length ? `${dd(D.date)}: ${D.games.length} game${D.games.length === 1 ? '' : 's'}` : `${dd(D.date)}: no games`;
  $('nbLede').textContent = `Each game played out 10,000 times, possession by possession. Updated ${made.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' })} ET from ${D.season_games} games this season. Picks lock at tip-off and never change. It doesn't know about injuries.`;

  // ---------- the "why" explanation ----------
  function why(g) {
    const a = g.away, h = g.home, I = g.info, fav = g.p >= 0.5 ? h : a;
    const p = { ...g.parts, home: g.parts.home + (g.parts.base || 0) };     // calibration correction shown with home court
    const net = (t, w) => I[t][`o_${w}`] - I[t][`d_${w}`];
    const who = (v) => (v >= 0 ? h : a);
    const line = (key, title, body) => `<div class="whyrow"><div class="whyh"><b>${title}</b><span class="${p[key] >= 0 ? 'hm' : 'aw'}">${Math.abs(p[key]) < 0.0005 ? 'even' : `${esc(who(p[key]))} +${(Math.abs(p[key]) * 100).toFixed(1)}%`}</span></div><p>${body}</p></div>`;
    const lastS = `Last season (pulled toward average, because rosters change), ${esc(h)} scored ${I[h].o_prior.toFixed(1)} and allowed ${I[h].d_prior.toFixed(1)} points per 100 possessions against an average opponent: a net of ${sgn(net(h, 'prior'))}. ${esc(a)} was ${sgn(net(a, 'prior'))} (${I[a].o_prior.toFixed(1)} scored, ${I[a].d_prior.toFixed(1)} allowed).`;
    const thisS = `This season, ${esc(h)} is ${g.rec[h][0]}-${g.rec[h][1]} and ${esc(a)} is ${g.rec[a][0]}-${g.rec[a][1]}. Counting those games (${I[h].n} and ${I[a].n} so far), ${esc(h)} now rates ${sgn(net(h, 'now'))} per 100 (${net(h, 'now') - net(h, 'prior') >= 0 ? 'up' : 'down'} ${Math.abs(net(h, 'now') - net(h, 'prior')).toFixed(1)}) and ${esc(a)} ${sgn(net(a, 'now'))} (${net(a, 'now') - net(a, 'prior') >= 0 ? 'up' : 'down'} ${Math.abs(net(a, 'now') - net(a, 'prior')).toFixed(1)}). The more games played, the more this season counts.`;
    const home = `Teams score about ${V ? V.chosen.home_pts.toFixed(1) : '2'} more points at home than away, measured on 2021-24. This line also holds a small correction from the calibration step.`;
    const tired = [a, h].filter((t) => g.b2b[t]);
    const rest = tired.length ? `${tired.map(esc).join(' and ')} played last night. Teams on the second night of a back-to-back scored about ${V ? V.chosen.rest_pts.toFixed(1) : '2'} fewer points in 2021-24.` : 'Neither team played last night, so rest is even.';
    const edge = (t) => (g.edges[t] || []).map(([v, k]) => `${RATE[k]} (${sgn(v)} per 100)`).join(' and ');
    return `<div class="whybox">${line('prior', 'Last season', lastS)}${line('season', 'This season so far', thisS)}${line('home', 'Home court', home)}${line('rest', 'Rest', rest)}
      <div class="whyrow"><div class="whyh"><b>Where the points come from</b></div><p>${esc(h)}'s offense against ${esc(a)}'s defense: the biggest pieces are ${edge(h)}. ${esc(a)}'s offense against ${esc(h)}'s defense: ${edge(a)}. Each is how many points per 100 possessions that piece adds compared with a league-average matchup.</p></div>
      <p class="whynote">Each piece is what it adds when switched on, averaged over every order of switching them on (Shapley values), so they add up to ${esc(fav)}'s edge over 50%. Amounts are percentage points of win chance, not basketball points.</p></div>`;
  }

  // ---------- margin box ----------
  function margin(g) {
    const m = g.margin, [p10, p25, p50, p75, p90] = m.q, a = g.away, h = g.home;
    const by = (v, d = 0) => (Math.abs(v) < 0.5 ? 'Tie' : `${esc(v > 0 ? h : a)} by ${Math.abs(v).toFixed(d)}`);
    const short = (v) => (v === 0 ? '0' : `${v > 0 ? h : a} +${Math.abs(v)}`);
    const lo = Math.min(-30, p10 - 4), hi = Math.max(30, p90 + 4), X = (v) => 8 + ((v - lo) / (hi - lo)) * 284;
    const svg = `<svg viewBox="0 0 300 50" class="mbox" role="img" aria-label="Spread of final margins">
      <line x1="8" y1="22" x2="292" y2="22" stroke="#1b2740"/><line x1="${X(0)}" y1="12" x2="${X(0)}" y2="38" stroke="#5a6883" stroke-dasharray="2 3"/>
      <line x1="${X(p10)}" y1="22" x2="${X(p90)}" y2="22" stroke="#8593ad" stroke-width="1.5"/><line x1="${X(p10)}" y1="16" x2="${X(p10)}" y2="28" stroke="#8593ad"/><line x1="${X(p90)}" y1="16" x2="${X(p90)}" y2="28" stroke="#8593ad"/>
      <rect x="${X(p25)}" y="13" width="${X(p75) - X(p25)}" height="18" fill="none" stroke="#e6ecf7"/><line x1="${X(p50)}" y1="11" x2="${X(p50)}" y2="33" stroke="#e6ecf7" stroke-width="2"/>
      ${[p10, p50, p90].map((v) => `<text x="${X(v)}" y="47" font-size="9" fill="#8593ad" text-anchor="middle">${short(v)}</text>`).join('')}
      <text x="${X(0) - 4}" y="1" font-size="8" fill="#ff8a80" text-anchor="end" dominant-baseline="hanging">◀ ${esc(a)} wins</text>
      <text x="${X(0) + 4}" y="1" font-size="8" fill="#7aa0ff" dominant-baseline="hanging">${esc(h)} wins ▶</text></svg>`;
    const st = (l, v, s, cls = '') => `<div><span class="gl">${l}</span><b class="${cls}">${v}</b><small>${s}</small></div>`;
    const fav = m.mean >= 0 ? h : a, dog = fav === h ? a : h, upset = Math.round(Math.min(g.p, 1 - g.p) * 100);
    return `<p class="nbplain">On average, ${esc(fav)} wins by about ${Math.abs(m.mean).toFixed(0)}. But a game usually ends up around ${m.sd.toFixed(0)} points away from that average, either way. That's why ${esc(dog)} still wins about ${upset} times out of 100.</p>
      <div class="mstat6">${st('Average result', by(m.mean, 1), 'across 10,000 games')}${st('Middle result', by(p50), 'half the games go better, half worse')}${st('Typical swing', `± ${m.sd.toFixed(0)} pts`, 'how far a game usually lands from the average')}${st('8 in 10 games', `${by(p10)} to ${by(p90)}`, 'land somewhere in this range', 'sm')}${st('Overtime', `${(g.ot * 100).toFixed(1)}%`, 'tied after four quarters')}${st('Total points', g.total, 'both teams, middle result')}</div>${svg}
      <p class="foot nbfoot">Every simulated final margin. The box holds the middle half of the games; the lines stretch to where 8 in 10 land. The model calls overtime too rarely (about 2.5% of games, vs 4.6% in real life).</p>`;
  }

  function card(g) {
    const a = g.away, h = g.home;
    const head = `<div class="nbtop"><span class="gl">${tm(g.time)}</span><span class="tag ${g.state === 'pre' ? '' : 'lock'}">${g.state === 'pre' ? 'Open until tip-off' : g.nopick ? 'No pick: started before the run' : `Locked · ${esc(g.status)}`}</span></div>`;
    if (g.nopick) return `<article class="card nbcard">${head}<div class="nbteam"><span>${esc(g.names[a])}</span></div><div class="nbteam"><span>${esc(g.names[h])}</span></div></article>`;
    const ph = Math.round(g.p * 100);
    const row = (t, v, cls, side) => `<div class="nbteam"><span><i class="tdot ${cls}"></i>${esc(g.names[t])} <small>${g.rec[t][0]}-${g.rec[t][1]} · ${side}${g.b2b[t] ? ' · 2nd night of back-to-back' : ''}</small></span><b>${v}%</b></div>`;
    const full = g.margin != null;
    return `<article class="card nbcard">${head}${row(a, 100 - ph, 'a', 'away')}${row(h, ph, 'd', 'home')}
      <div class="prbar nbbar"><i style="width:${100 - ph}%"></i><i style="width:${ph}%"></i></div>
      ${full ? `<div class="nbline"><span>Expected: ${esc(g.margin.mean >= 0 ? h : a)} by ${Math.abs(g.margin.mean).toFixed(1)} · ${g.pts[0].toFixed(0)}–${g.pts[1].toFixed(0)}</span><button class="whybtn" aria-expanded="false">Why ${pct(Math.max(g.p, 1 - g.p))}?</button></div>
      <div class="whywrap" hidden>${why(g)}</div>${margin(g)}` : `<p class="foot nbfoot">Locked earlier at ${esc(h)} ${pct(g.p)}.</p>`}</article>`;
  }
  $('nbGames').innerHTML = D.games.map(card).join('') || '<p class="empty">No NBA games today.</p>';
  $('nbGames').addEventListener('click', (e) => {
    const b = e.target.closest('.whybtn');
    if (!b) return;
    const w = b.closest('.nbcard').querySelector('.whywrap'), open = w.hidden;
    w.hidden = !open;
    b.setAttribute('aria-expanded', String(open));
    b.textContent = open ? 'Hide why' : b.dataset.orig;
  });
  document.querySelectorAll('.whybtn').forEach((b) => { b.dataset.orig = b.textContent; });

  // ---------- track record ----------
  const graded = Object.entries(P).filter(([, p]) => p.final).sort((x, y) => y[1].date.localeCompare(x[1].date));
  const s = D.summary, stat = (v, l, t) => `<div class="mstat"><div class="gl">${l}</div><div class="kv">${v}</div><small>${t}</small></div>`;
  const first = Object.values(P).map((p) => p.date).sort()[0];
  $('recSub').textContent = first ? `Since ${dd(first)}` : '';
  $('recStats').innerHTML = stat(s.n ? `${s.right} / ${s.n}` : '0 / 0', 'Picked right', s.n ? `${Math.round((s.right / s.n) * 100)}%` : 'grading starts after the first games finish') +
    stat(s.brier != null ? s.brier.toFixed(3) : '–', 'Brier, live', 'lower is better; a coin flip is 0.250');
  $('recList').innerHTML = graded.length ? graded.slice(0, 40).map(([, p]) => {
    const home = p.p >= 0.5, pick = home ? p.home : p.away, w = p.final[1] > p.final[0] ? p.home : p.away;
    return `<div class="recrow"><span>${esc(p.away)} @ ${esc(p.home)}<small>${dd(p.date)}</small></span><span>${esc(pick)} ${pct(Math.max(p.p, 1 - p.p))}</span><span class="prr ${p.right ? 'good' : 'bad'}">${p.right ? 'Right' : 'Wrong'}<small>${esc(w)} ${Math.max(...p.final)}–${Math.min(...p.final)}</small></span></div>`;
  }).join('') : '<p class="pnote" style="padding:0 0 10px">No finished picks yet. Each pick is saved before tip-off and graded the next morning, misses included.</p>';

  // ---------- backtest ----------
  if (V) {
    $('btStats').innerHTML = stat(V.test.brier.toFixed(3), 'Brier', `vs ${V.test_home.brier.toFixed(3)} always picking home`) +
      stat(`${(V.test.acc * 100).toFixed(1)}%`, 'Picked right', `${V.test.right.toLocaleString('en-US')} of ${V.test.n.toLocaleString('en-US')} games`) +
      stat(V.test_margin.brier.toFixed(3), 'Simple margin model', `${(V.test_margin.acc * 100).toFixed(1)}% right · same rules`) +
      stat(`${V.margin.rmse.toFixed(1)}`, 'Margin miss (RMSE)', 'points per game');
    $('btFoot').textContent = `2024-25 and 2025-26, every regular-season game, predicted the way the live version works: last season's play-by-play plus this season's box scores from earlier dates. It clearly beats picking the home team (95% interval for the Brier gap ${V.vs_home[1]} to ${V.vs_home[2]}). It ties a simple model built only on each team's average point margin (${V.vs_margin[1]} to ${V.vs_margin[2]}): the simulator adds the margin, overtime and scoring detail, not extra accuracy.`;
  }
  window.RS_NBA_PAGE = { games: D.games.length };
})();
