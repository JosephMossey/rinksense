/* RINKSENSE NFL predictor page: this week's simulated games, Lock of the week, honest backtest. */
(() => {
  'use strict';
  const D = window.RS_NFL_WEEK, V = window.RS_NFL_MODEL;
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const pct = (p) => `${Math.round(p * 100)}%`;
  const when = (iso) => new Date(iso).toLocaleString('en-US', { weekday: 'short', hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' }) + ' ET';
  const odds = (p) => (p > 0 ? `+${p}` : `${p}`);
  if (!D) { $('nfGames').innerHTML = '<p class="empty">No games yet. Run scripts/nfl_weekly.py.</p>'; return; }
  const H = window.RSHist;
  const setHead = () => { $('nfTitle').textContent = `Week ${D.week}: ${D.games.length} games`; $('nfLede').textContent = lede; };
  const lede = `Every game played out 10,000 times, drive by drive, with this week's starting quarterbacks, injuries and weather. Built from ${D.season_games} games this season. Picks lock at kickoff. In testing, the betting market was more accurate than this model, so read the numbers with that in mind.`;
  setHead();

  const OUT = { td: 'touchdown', fg: 'field goal', none: 'punt or nothing', to: 'turnover' };
  function why(g) {
    const a = g.away, h = g.home, dr = g.drives;
    const line = (t) => `${esc(t)}'s offense against this defense: ${Math.round(dr[t].td * 100)}% of drives end in a touchdown and ${Math.round(dr[t].fg * 100)}% in a field goal (${Math.round(dr[t].to * 100)}% in a turnover), over about ${g.pace} drives.`;
    const qb = `Quarterbacks: ${esc(g.qb[a] || '?')} for ${esc(a)} and ${esc(g.qb[h] || '?')} for ${esc(h)}.${Math.abs(g.qb_adj) >= 0.5 ? ` Compared with how each team has passed so far, that's worth ${Math.abs(g.qb_adj).toFixed(1)} points to ${esc(g.qb_adj > 0 ? h : a)}.` : ' Both are their team\'s usual passers, so no adjustment.'}`;
    const outs = Object.entries(g.injuries || {}).map(([t, v]) => { const k = v.filter((i) => i.status === 'Out' && ['QB', 'RB', 'WR', 'TE'].includes(i.pos)); return k.length ? `${esc(t)} without ${k.map((i) => `${esc(i.name)} (${i.pos})`).join(', ')}` : ''; }).filter(Boolean);
    const W = g.weather || {};
    const wind = W.roof && W.roof !== 'outdoors' && W.roof !== 'open' ? 'Indoors, so no wind.' : W.wind != null ? `Wind at kickoff about ${W.wind} mph${Math.abs(W.adj || 0) >= 0.5 ? `, which takes ${Math.abs(W.adj).toFixed(1)} points off the expected total` : ', too light to matter'}.` : '';
    const wx = W.temp != null || wind ? `${W.temp != null ? `Forecast ${W.temp}°F${W.gust != null ? `, gusts ${W.gust} mph` : ''}. ` : ''}${wind} Wind changes the total only, not who wins; temperature and rain aren't used.` : '';
    return `<div class="whybox"><div class="whyrow"><p>${line(h)}</p><p>${line(a)}</p></div><div class="whyrow"><p>${qb}</p></div>
      ${outs.length ? `<div class="whyrow"><p>Skill players out: ${outs.join('; ')}. Their yards are shared out to teammates in the box score.</p></div>` : ''}
      <div class="whyrow"><p>Home field is worth about ${V ? V.chosen.home_pts.toFixed(1) : '2'} points (2021-23). ${wx}</p></div></div>`;
  }
  function margin(g) {
    const m = g.margin, [p10, , p50, , p90] = m.q, a = g.away, h = g.home;
    const by = (v) => (v === 0 ? 'Tie' : `${esc(v > 0 ? h : a)} by ${Math.abs(v)}`);
    const st = (l, v, s) => `<div><span class="gl">${l}</span><b>${v}</b><small>${s}</small></div>`;
    const fav = m.mean >= 0 ? h : a, dog = fav === h ? a : h;
    return `<p class="nbplain">On average, ${esc(fav)} wins by about ${Math.abs(m.mean).toFixed(0)}. A game usually lands around ${m.sd.toFixed(0)} points from that, so ${esc(dog)} still wins about ${Math.round(Math.min(g.p, 1 - g.p) * 100)} times out of 100. One score or less (3 points) decides ${Math.round(g.close * 100)}% of the sims.</p>
      <div class="mstat6">${st('Middle result', by(p50), 'half the games go better, half worse')}${st('Typical swing', `± ${m.sd.toFixed(0)} pts`, 'how far a game usually lands from the average')}${st('8 in 10 games', `${by(p10)} to ${by(p90)}`, 'land in this range')}${st('Total points', g.total, 'both teams, middle result')}${st('Overtime', `${(g.ot * 100).toFixed(1)}%`, 'tied after four quarters')}${st('Line', g.odds ? esc(g.odds.details) : '–', g.odds ? `total ${g.odds.total}` : '')}</div>`;
  }
  const SP = { qb1: 'QB', rb1: 'RB1', rb2: 'RB2', rb3: 'RB3', wr1: 'WR1', wr2: 'WR2', wr3: 'WR3', te1: 'TE1', te2: 'TE2' };
  const dash = (v) => (v ? v : '–');
  function projTable(g, t, hide) {
    const rows = (g.box[t] || []).map((r) => {
      if (!r.plays) return `<tr class="out"><td>${esc(r.name)} <span class="pos">${SP[r.spot] || ''}</span><small class="inj">${esc(r.note || 'out')}</small></td><td colspan="8">Out</td></tr>`;
      const q = r.plays < 1 ? `<small class="inj">${esc(r.note)}: plays in ${Math.round(r.plays * 100)}% of sims</small>` : '';
      return `<tr><td>${esc(r.name)} <span class="pos">${SP[r.spot] || ''}</span>${q}</td><td>${r.att ? `${r.cmp}/${r.att}` : '–'}</td><td>${r.pass_yds ? r.pass_yds : '–'}</td><td>${r.att ? `${r.pass_td} / ${r.int}` : '–'}</td><td>${dash(r.car)}</td><td>${r.car ? r.rush_yds : '–'}</td><td>${r.tgt ? `${r.rec}/${r.tgt}` : '–'}</td><td>${r.tgt ? r.rec_yds : '–'}</td><td>${Math.round(r.td_any * 100)}%</td></tr>`;
    }).join('');
    return `<div class="tablebox nfbx"><table class="bxt" data-t="${esc(t)}"${hide ? ' hidden' : ''}><thead><tr><th>Player</th><th>C/Att</th><th>Pass</th><th>TD/INT</th><th>Car</th><th>Rush</th><th>Rec/Tgt</th><th>Rec yds</th><th>Any TD</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }
  // finished games: ESPN's real box score, our saved projection, and the two side by side
  const HCFG = {
    when,
    proj: (g) => g.pts || null,
    projTable: (g, t) => projTable(g, t, false),
    finalTable: (rows) => `<div class="tablebox nfbx"><table class="bxt"><thead><tr><th>Player</th><th>C/Att</th><th>Pass</th><th>TD/INT</th><th>Car</th><th>Rush</th><th>Rec/Tgt</th><th>Rec yds</th><th>TD</th></tr></thead><tbody>${rows.map((r) => `<tr><td>${esc(r.name)}</td><td>${r.att ? `${r.cmp}/${r.att}` : '–'}</td><td>${r.att ? r.pass_yds : '–'}</td><td>${r.att ? `${r.pass_td} / ${r.int}` : '–'}</td><td>${dash(r.car)}</td><td>${r.car ? r.rush_yds : '–'}</td><td>${r.tgt || r.rec ? `${r.rec || 0}/${r.tgt || 0}` : '–'}</td><td>${r.tgt || r.rec ? r.rec_yds : '–'}</td><td>${(r.rush_td || 0) + (r.rec_td || 0) || '–'}</td></tr>`).join('')}</tbody></table></div>`,
    // Compare tab: each cell is actual / projected (projected numbers are the middle of 10,000 sims, so they can be fractions)
    cols: (() => {
      const n = (v) => (v ? Math.round(v) : null);
      return [
        { h: 'C–Att', a: (f) => (f.att ? `${f.cmp}–${f.att}` : null), p: (r) => (r.att ? `${Math.round(r.cmp)}–${Math.round(r.att)}` : null) },
        { h: 'Pass', a: (f) => (f.att ? f.pass_yds : null), p: (r) => (r.att ? Math.round(r.pass_yds) : null) },
        { h: 'TD–INT', a: (f) => (f.att ? `${f.pass_td}–${f.int}` : null), p: (r) => (r.att ? `${Math.round(r.pass_td)}–${Math.round(r.int)}` : null) },
        { h: 'Car', a: (f) => f.car || null, p: (r) => n(r.car) },
        { h: 'Rush', a: (f) => (f.car ? f.rush_yds : null), p: (r) => (r.car ? Math.round(r.rush_yds) : null) },
        { h: 'Rec–Tgt', a: (f) => (f.tgt || f.rec ? `${f.rec || 0}–${f.tgt || 0}` : null), p: (r) => (r.tgt ? `${Math.round(r.rec)}–${Math.round(r.tgt)}` : null) },
        { h: 'Rec yds', a: (f) => (f.tgt || f.rec ? f.rec_yds : null), p: (r) => (r.tgt ? Math.round(r.rec_yds) : null) },
      ];
    })(),
  };
  function box(g) {
    if (!g.box) return '';
    const tab = (t, on) => `<button class="bxtab${on ? ' on' : ''}" data-t="${esc(t)}">${esc(g.names[t])}</button>`;
    const tbl = (t) => projTable(g, t, t !== g.home);
    const outs = (t) => (g.out && g.out[t] && g.out[t].length ? `<p class="foot nbfoot"><b>${esc(t)} out:</b> ${g.out[t].map(esc).join(', ')}</p>` : '');
    return `<div class="bx"><div class="gl bxh">Projected box score · middle result of 10,000 games</div><div class="bxtabs">${tab(g.home, true)}${tab(g.away, false)}</div>${tbl(g.home)}${tbl(g.away)}
      ${outs(g.home)}${outs(g.away)}
      <p class="foot nbfoot">Who plays: active roster, the official injury report (Out 0%, Doubtful 25%, Questionable 75% of sims) and ESPN's depth chart. Usage from each player's last 8 games he actually played. Every sim builds the box play by play: pass attempts and carries (more runs when ahead), targets and carries by share, catches, yards, touchdowns from the simulated scoring drives. Not yet tested against real box scores.</p></div>`;
  }
  function card(g) {
    if (g.fin) return H.card(g, HCFG);
    const a = g.away, h = g.home;
    const head = `<div class="nbtop"><span class="gl">${when(g.time)}</span><span class="tag ${g.state === 'pre' ? '' : 'lock'}">${g.state === 'pre' ? 'Open until kickoff' : esc(g.status)}</span></div>`;
    if (g.p == null) return `<article class="card nbcard">${head}<div class="nbteam"><span>${esc(g.names[a])}</span></div><div class="nbteam"><span>${esc(g.names[h])}</span></div></article>`;
    const ph = Math.round(g.p * 100);
    const row = (t, v, cls, side) => `<div class="nbteam"><span><i class="tdot ${cls}"></i>${esc(g.names[t])} <small>${esc(g.rec[t] || '')} · ${side}${g.qb && g.qb[t] ? ` · QB ${esc(g.qb[t])}` : ''}</small></span><b>${v}%</b></div>`;
    if (!g.margin) return `<article class="card nbcard">${head}${row(a, 100 - ph, 'a', 'away')}${row(h, ph, 'd', 'home')}<p class="foot nbfoot">Locked at kickoff.</p></article>`;
    return `<article class="card nbcard">${head}${row(a, 100 - ph, 'a', 'away')}${row(h, ph, 'd', 'home')}
      <div class="prbar nbbar"><i style="width:${100 - ph}%"></i><i style="width:${ph}%"></i></div>
      <div class="nbline"><span>Expected: ${esc(g.margin.mean >= 0 ? h : a)} by ${Math.abs(g.margin.mean).toFixed(1)}</span><button class="whybtn" aria-expanded="false">Why ${pct(Math.max(g.p, 1 - g.p))}?</button></div>
      <div class="whywrap" hidden>${why(g)}</div>${margin(g)}${box(g)}</article>`;
  }
  const render = (games) => {
    $('nfGames').innerHTML = games.map(card).join('') || '<p class="empty">No games saved for this week.</p>';
    document.querySelectorAll('#nfGames .whybtn:not(.hbtn)').forEach((b) => { b.dataset.orig = b.textContent; });
  };
  render(D.games);
  H.bind($('nfGames'));
  // the week scroller: past weeks load from data/history, the current week is this file
  H.strip($('nfStrip'), {
    index: window.RS_HIST_INDEX, current: D.hkey, currentLabel: D.hlabel || `Wk ${D.week}`,
    onPick: (key, isNow) => {
      if (isNow) { setHead(); render(D.games); return; }
      $('nfGames').innerHTML = '<p class="empty">Loading…</p>';
      H.load(key, (W) => {
        const gs = W ? Object.values(W.games).sort((x, y) => x.time.localeCompare(y.time)).map((g) => (g.fin || g.state !== 'pre' ? g : { ...g, state: 'post', status: 'Result after the next update' })) : [];
        const meta = (window.RS_HIST_INDEX || {})[key] || {};
        $('nfTitle').textContent = `${(W && W.label) || key}: results`.replace(/^Wk /, 'Week ');
        $('nfLede').textContent = `Final scores and box scores next to the predictions we saved before each kickoff. Picks right: ${meta.right || 0} of ${(meta.right || 0) + (meta.wrong || 0)}${meta.pending ? `, ${meta.pending} still to be graded` : ''}.`;
        render(gs);
      });
    },
  });
  $('nfGames').addEventListener('click', (e) => {
    const b = e.target.closest('.whybtn:not(.hbtn)');
    if (b) { const w = b.closest('.nbcard').querySelector('.whywrap'), open = w.hidden; w.hidden = !open; b.textContent = open ? 'Hide why' : b.dataset.orig; return; }
    const t = e.target.closest('.bxtab');
    if (t) { const bx = t.closest('.bx'); bx.querySelectorAll('.bxtab').forEach((x) => x.classList.toggle('on', x === t)); bx.querySelectorAll('.bxt').forEach((x) => { x.hidden = x.dataset.t !== t.dataset.t; }); }
  });

  // ---------- lock of the week ----------
  const LK = D.locks;
  const pane = (kind) => {
    const c = LK.week[kind], R = LK.record[kind] || { w: 0, l: 0, p: 0, units: 0 };
    const rec = `<div class="lkrec"><span>Record <b>${R.w}–${R.l}${R.p ? `–${R.p}` : ''}</b></span><span>Units <b>${R.units >= 0 ? '+' : ''}${R.units.toFixed(2)}</b></span></div>`;
    if (!c) return `<div class="lkpane" data-k="${kind}"${kind === 'game' ? '' : ' hidden'}><p class="pnote">${kind === 'player_sun' ? 'Sunday props come in Saturday morning: odds are only pulled within a day and a half of kickoff, to stay inside the free odds plan.' : kind === 'player' ? 'No Thursday or Monday night prop cleared our checks yet. Props are pulled within a day and a half of kickoff.' : 'No game line this week cleared our checks.'}</p>${rec}</div>`;
    const runners = (LK.week[kind + '_runners'] || []).slice(0, 4).map((r) => `<tr><td>${esc(r.pick)}<small>${esc(r.away)} @ ${esc(r.home)}</small></td><td>${odds(r.price)}</td><td>${Math.round(r.book * 100)}%</td><td>${Math.round(r.ours * 100)}%</td><td>+${(r.edge * 100).toFixed(1)}%</td></tr>`).join('');
    return `<div class="lkpane" data-k="${kind}"${kind === 'game' ? '' : ' hidden'}>
      <div class="lkpick">${esc(c.pick)} <span>${odds(c.price)} · DraftKings</span></div>
      <div class="lksub">${esc(c.away)} @ ${esc(c.home)} · ${when(c.time)}</div>
      <div class="mstat6 lkst"><div><span class="gl">Book says</span><b>${Math.round(c.book * 100)}%</b><small>its price, margin removed</small></div><div><span class="gl">We say</span><b class="gold">${Math.round(c.ours * 100)}%</b><small>halfway between our ${c.raw != null ? Math.round(c.raw * 100) + '%' : 'sims'} and the book</small></div><div><span class="gl">Edge</span><b>+${(c.edge * 100).toFixed(1)}%</b><small>our chance minus the book's</small></div></div>
      ${runners ? `<details class="lkrun"><summary>Runners-up</summary><table class="bxt"><thead><tr><th>Bet</th><th>Price</th><th>Book</th><th>Us</th><th>Edge</th></tr></thead><tbody>${runners}</tbody></table></details>` : ''}${rec}</div>`;
  };
  $('lock').innerHTML = `<div class="lkhead"><span class="lkword">Lock of the week</span><div class="bxtabs"><button class="lktab bxtab on" data-k="game">Game lock</button><button class="lktab bxtab" data-k="player">Thu/Mon player</button><button class="lktab bxtab" data-k="player_sun">Sunday player</button></div></div>${pane('game')}${pane('player')}${pane('player_sun')}
    <p class="foot nbfoot">Just for fun, not betting advice. In 2024-25 the closing betting lines were more accurate than this model, and betting its side against the spread won ${V ? (V.ats.win * 100).toFixed(1) : '–'}% (about 52.4% is needed to break even). So "We say" meets the book halfway. Locks freeze at kickoff and are graded after the game.</p>`;
  $('lock').addEventListener('click', (e) => {
    const b = e.target.closest('.lktab'); if (!b) return;
    $('lock').querySelectorAll('.lktab').forEach((x) => x.classList.toggle('on', x === b));
    $('lock').querySelectorAll('.lkpane').forEach((x) => { x.hidden = x.dataset.k !== b.dataset.k; });
  });

  // ---------- track record: every saved pick and lock, graded ----------
  {
    const IX = Object.values(window.RS_HIST_INDEX || {});
    const right = IX.reduce((s, x) => s + x.right, 0), n = right + IX.reduce((s, x) => s + x.wrong, 0);
    const st = (v, l, t) => `<div class="mstat"><div class="gl">${l}</div><div class="kv">${v}</div><small>${t}</small></div>`;
    $('recSub').textContent = IX.length ? `Since ${IX.slice().sort((a, b) => a.first.localeCompare(b.first))[0].label.replace('Wk', 'Week')}` : '';
    $('recStats').innerHTML = st(`${right} / ${n}`, 'Games picked right', n ? `${Math.round((right / n) * 100)}%` : 'grading starts after the first games finish') +
      st(IX.length, 'Weeks saved', 'use the week scroller to look back');
    H.locks($('lockRec'), LK.record, [{ week: D.week, ...LK.week }, ...(LK.history || [])].filter((d) => d.game || d.player || d.player_sun), (d) => `Wk ${d.week}`);
  }

  // ---------- backtest ----------
  if (V) {
    const st = (v, l, s) => `<div class="mstat"><div class="gl">${l}</div><div class="kv">${v}</div><small>${s}</small></div>`;
    $('btStats').innerHTML = st(V.test.brier.toFixed(3), 'Our Brier', `${(V.test.acc * 100).toFixed(1)}% picked right`) +
      st(V.market.brier.toFixed(3), 'Betting market', `${(V.market.acc * 100).toFixed(1)}% picked right`) +
      st(V.home_only.brier.toFixed(3), 'Always home', `${(V.home_only.acc * 100).toFixed(1)}%`) +
      st(`${(V.ats.win * 100).toFixed(1)}%`, 'Against the spread', `${V.ats.n} games; 52.4% breaks even`);
    $('btFoot').textContent = `${V.test.n} games from 2024 and 2025, each predicted from earlier games only, with settings chosen on 2021-23. The model clearly beats picking the home team, but the closing betting lines beat the model (Brier gap ${V.vs_market[0]}, 95% interval ${V.vs_market[1]} to ${V.vs_market[2]}). Starting QB and rest earned a place in the model; division games didn't.`;
  }
  window.RS_NFL_PAGE = { games: D.games.length };
})();
