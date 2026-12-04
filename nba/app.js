/* RINKSENSE NBA predictor page: tonight's simulated games, locked track record, backtest. */
(() => {
  'use strict';
  const D = window.RS_NBA_TODAY, P = window.RS_NBA_PICKS || {}, V = window.RS_NBA_MODEL, PM = window.RS_NBA_PMODEL;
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
  $('nbLede').textContent = `Each game played out 10,000 times, possession by possession, player by player. Updated ${made.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' })} ET from ${D.season_games} games this season. Injuries come from ESPN's list at the time of the run. Picks lock at tip-off and never change.`;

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
    const STN = { creator: 'scoring creators', bigcreator: 'big creators', shooter: 'spot-up shooters', rimbig: 'rim-running bigs', forward: 'versatile forwards', passer: 'pass-first guards' };
    const mixTxt = (t) => {
      const f = g.feat && g.feat[t]; if (!f) return '';
      const top = Object.keys(STN).map((k) => [k, f['st_' + k] || 0]).sort((x, y) => y[1] - x[1]).slice(0, 2);
      return `${esc(t)} leans on ${top.map(([k, v]) => `${STN[k]} (${Math.round(v * 100)}% of minutes)`).join(' and ')}`;
    };
    const fm = (t) => (g.feat && g.feat[t] ? `${g.feat[t].form >= 0 ? '+' : '−'}${Math.abs(g.feat[t].form * 100).toFixed(0)}%` : '');
    const miss = (t) => (g.missing && g.missing[t] && g.missing[t].length ? `${esc(t)} is missing ${g.missing[t].map(esc).join(', ')}` : '');
    const used = PM && PM.final ? PM.final.cols : [];
    const playersTxt = g.parts.players == null ? '' : `The player-by-player simulation plays tonight's actual rosters: who is out (from ESPN's injury list), each player's own shooting, passing and rebounding, and his minutes. ${[miss(h), miss(a)].filter(Boolean).join('. ') || 'No regular rotation player is out on either side'}. Recent form, last 10 games vs his season: ${esc(h)}'s rotation ${fm(h)}, ${esc(a)}'s ${fm(a)}. ${mixTxt(h)}; ${mixTxt(a)}. ${used.some((c) => c.startsWith('d_st')) ? 'Playstyle mix is part of the final model.' : 'Playstyle mix and the other extras were tested and only kept if they improved predictions on 2024-25 (see How it works).'}`;
    const edge = (t) => (g.edges[t] || []).map(([v, k]) => `${RATE[k]} (${sgn(v)} per 100)`).join(' and ');
    return `<div class="whybox">${line('prior', 'Last season', lastS)}${line('season', 'This season so far', thisS)}${line('home', 'Home court', home)}${line('rest', 'Rest', rest)}${p.players != null ? line('players', 'Players: who is in, form and playstyles', playersTxt) : ''}
      <div class="whyrow"><div class="whyh"><b>Where the points come from</b></div><p>${esc(h)}'s offense against ${esc(a)}'s defense: the biggest pieces are ${edge(h)}. ${esc(a)}'s offense against ${esc(h)}'s defense: ${edge(a)}. Each is how many points per 100 possessions that piece adds compared with a league-average matchup.</p></div>
      <p class="whynote">Each piece is what it adds when switched on, averaged over every order of switching them on (Shapley values), so they add up to ${esc(fav)}'s edge over 50%. Amounts are percentage points of win chance, not basketball points.</p></div>`;
  }

  // ---------- margin box ----------
  function margin(g) {
    const m = (g.player && g.player.margin) || g.margin, [p10, p25, p50, p75, p90] = m.q, a = g.away, h = g.home;
    const ot = g.player ? g.player.ot : g.ot, total = g.player ? g.player.total : g.total;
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
      <div class="mstat6">${st('Average result', by(m.mean, 1), 'across 10,000 games')}${st('Middle result', by(p50), 'half the games go better, half worse')}${st('Typical swing', `± ${m.sd.toFixed(0)} pts`, 'how far a game usually lands from the average')}${st('8 in 10 games', `${by(p10)} to ${by(p90)}`, 'land somewhere in this range', 'sm')}${st('Overtime', `${(ot * 100).toFixed(1)}%`, 'tied after four quarters')}${st('Total points', total, 'both teams, middle result')}</div>${svg}
      <p class="foot nbfoot">Every simulated final margin. The box holds the middle half of the games; the lines stretch to where 8 in 10 land. The model calls overtime too rarely (about 2.5% of games, vs 4.6% in real life).</p>`;
  }

  // ---------- projected box score ----------
  const STYLE = { creator: 'Scoring creator', bigcreator: 'Big creator', shooter: 'Spot-up shooter', rimbig: 'Rim-running big', forward: 'Versatile forward', passer: 'Pass-first guard' };
  const ARROW = (k) => `<span class="farrow f${k > 0 ? 'u' : k < 0 ? 'd' : 'n'}" style="transform:rotate(${-k * 22.5}deg)" title="Form ${k > 0 ? '+' : ''}${k} of 4">→</span>`;
  function projTable(g, t, hide) {
    const rows = g.box[t].map((r) => {
      const tag = r.status ? `<small class="inj">${esc(r.status)}${r.detail ? ` · ${esc(r.detail)}` : ''}</small>` : '';
      if (!r.plays) return `<tr class="out"><td>${esc(r.name)}${tag}</td><td colspan="6">Out</td></tr>`;
      return `<tr><td>${esc(r.name)} <span class="pos">${esc(r.pos)}${r.style ? ` · ${esc(STYLE[r.style] || r.style)}` : ''}</span>${r.plays < 1 ? `<small class="inj">${esc(r.status)}: plays in ${Math.round(r.plays * 100)}% of sims</small>` : tag}</td><td>${r.min}</td><td>${r.pts.toFixed(0)}</td><td>${r.reb.toFixed(0)}</td><td>${r.ast.toFixed(0)}</td><td>${r.tpm.toFixed(0)}</td><td>${ARROW(r.form)}</td></tr>`;
    }).join('');
    return `<table class="bxt" data-t="${esc(t)}"${hide ? ' hidden' : ''}><thead><tr><th>Player</th><th>Min</th><th>Pts</th><th>Reb</th><th>Ast</th><th>3PM</th><th>Form</th></tr></thead><tbody>${rows}</tbody></table>`;
  }
  // finished games: ESPN's real box score, our saved projection, and the two side by side
  const HCFG = {
    when: (iso) => `${new Date(iso).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'America/New_York' })} · ${tm(iso)}`,
    proj: (g) => (g.player && g.player.pts) || g.pts || null,
    projTable: (g, t) => `<div class="tablebox nfbx">${projTable(g, t, false)}</div>`,
    finalTable: (rows) => `<div class="tablebox nfbx"><table class="bxt"><thead><tr><th>Player</th><th>Min</th><th>Pts</th><th>Reb</th><th>Ast</th><th>3PM</th><th>FG</th><th>Stl</th><th>Blk</th></tr></thead><tbody>${rows.map((r) => (r.dnp
      ? `<tr class="out"><td>${esc(r.name)}</td><td colspan="8">${esc(r.dnp)}</td></tr>`
      : `<tr><td>${esc(r.name)} <span class="pos">${esc(r.pos)}</span></td><td>${r.min}</td><td>${r.pts}</td><td>${r.reb}</td><td>${r.ast}</td><td>${r.tpm}</td><td>${r.fgm}/${r.fga}</td><td>${r.stl}</td><td>${r.blk}</td></tr>`)).join('')}</tbody></table></div>`,
    compare: (proj, fin) => {
      const m = window.RSHist.match(fin), out = [];
      proj.filter((r) => r.plays && r.min >= 15).forEach((r) => {
        const f = m(r.name), nm = esc(r.name.replace(/^(\S)\S*\s+/, '$1. ')), v = (k) => (f && !f.dnp ? f[k] : null);
        out.push([`${nm} pts`, Math.round(r.pts), v('pts')], [`${nm} reb`, Math.round(r.reb), v('reb')], [`${nm} ast`, Math.round(r.ast), v('ast')]);
      });
      return out;
    },
  };
  function boxHTML(g) {
    if (!g.box) return '';
    const tab = (t, on) => `<button class="bxtab${on ? ' on' : ''}" data-t="${esc(t)}">${esc(g.names[t])}</button>`;
    const table = (t) => projTable(g, t, t !== g.home);
    return `<div class="bx"><div class="gl bxh">Projected box score · middle result of 10,000 games</div><div class="bxtabs">${tab(g.home, true)}${tab(g.away, false)}</div>
      ${table(g.home)}${table(g.away)}
      <p class="foot nbfoot">Minutes come from each player's last five games, with injured players' minutes shared out to teammates. Injuries are from ESPN's list this morning. Form: last 10 games against his season, on points + rebounds + assists per 36 minutes (${ARROW(-4)} well below · ${ARROW(0)} normal · ${ARROW(4)} well above). Playstyle groups come from how each player shoots, passes and rebounds (2023-25 data). Typical miss on a player's points in testing: ${PM ? PM.player_pts.mae_sim.toFixed(1) : '–'} points.</p></div>`;
  }
  function sampleHTML(g) {
    if (!g.sample) return '';
    const [fa, fh] = g.sample.final;
    const rows = g.sample.log.map(([t, s, txt, as, hs]) => `<li class="${s}"><span class="st">${esc(t)}</span><span>${esc(txt)}</span><span class="ss">${as}–${hs}</span></li>`).join('');
    return `<details class="smp"><summary>Watch one of the 10,000 games, play by play <small>${esc(g.away)} ${fa} – ${fh} ${esc(g.home)}</small></summary><ol>${rows}</ol>
      <p class="foot nbfoot">One random simulation, not a forecast of what will happen. Game clock is spread evenly over possessions.</p></details>`;
  }

  function card(g) {
    if (g.fin) return window.RSHist.card(g, HCFG);
    const a = g.away, h = g.home;
    const head = `<div class="nbtop"><span class="gl">${tm(g.time)}</span><span class="tag ${g.state === 'pre' ? '' : 'lock'}">${g.state === 'pre' ? 'Open until tip-off' : g.nopick ? 'No pick: started before the run' : `Locked · ${esc(g.status)}`}</span></div>`;
    if (g.nopick) return `<article class="card nbcard">${head}<div class="nbteam"><span>${esc(g.names[a])}</span></div><div class="nbteam"><span>${esc(g.names[h])}</span></div></article>`;
    const ph = Math.round(g.p * 100);
    const row = (t, v, cls, side) => `<div class="nbteam"><span><i class="tdot ${cls}"></i>${esc(g.names[t])} <small>${g.rec[t][0]}-${g.rec[t][1]} · ${side}${g.b2b[t] ? ' · 2nd night of back-to-back' : ''}</small></span><b>${v}%</b></div>`;
    const full = g.margin != null;
    const exp_ = g.m_final != null ? g.m_final : g.margin ? g.margin.mean : 0;
    return `<article class="card nbcard">${head}${row(a, 100 - ph, 'a', 'away')}${row(h, ph, 'd', 'home')}
      <div class="prbar nbbar"><i style="width:${100 - ph}%"></i><i style="width:${ph}%"></i></div>
      ${full ? `<div class="nbline"><span>Expected: ${esc(exp_ >= 0 ? h : a)} by ${Math.abs(exp_).toFixed(1)}</span><button class="whybtn" aria-expanded="false">Why ${pct(Math.max(g.p, 1 - g.p))}?</button></div>
      <div class="whywrap" hidden>${why(g)}</div>${margin(g)}${boxHTML(g)}${sampleHTML(g)}` : `<p class="foot nbfoot">Locked earlier at ${esc(h)} ${pct(g.p)}.</p>`}</article>`;
  }
  const H = window.RSHist;
  const render = (games, empty) => {
    $('nbGames').innerHTML = games.map(card).join('') || `<p class="empty">${empty}</p>`;
    document.querySelectorAll('#nbGames .whybtn:not(.hbtn)').forEach((b) => { b.dataset.orig = b.textContent; });
  };
  const head0 = [$('nbTitle').textContent, $('nbLede').textContent];
  render(D.games, 'No NBA games today.');
  H.bind($('nbGames'));
  // the day scroller: earlier days load from data/history, today is this file
  H.strip($('nbStrip'), {
    index: window.RS_HIST_INDEX, current: D.date, currentLabel: 'Today',
    onPick: (key, isNow) => {
      if (isNow) { [$('nbTitle').textContent, $('nbLede').textContent] = head0; render(D.games, 'No NBA games today.'); return; }
      $('nbGames').innerHTML = '<p class="empty">Loading…</p>';
      H.load(key, (W) => {
        const gs = W ? Object.values(W.games).sort((x, y) => x.time.localeCompare(y.time)).map((g) => (g.fin || g.state !== 'pre' ? g : { ...g, state: 'post', status: 'result after the next update' })) : [];
        const meta = (window.RS_HIST_INDEX || {})[key] || {};
        $('nbTitle').textContent = `${dd(key)}: results`;
        $('nbLede').textContent = `Final scores and box scores next to the predictions we saved before each tip-off. Picks right: ${meta.right || 0} of ${(meta.right || 0) + (meta.wrong || 0)}${meta.pending ? `, ${meta.pending} still to be graded` : ''}.`;
        render(gs, 'No games saved for this day.');
      });
    },
  });
  $('nbGames').addEventListener('click', (e) => {
    const b = e.target.closest('.whybtn:not(.hbtn)');
    if (!b) return;
    const w = b.closest('.nbcard').querySelector('.whywrap'), open = w.hidden;
    w.hidden = !open;
    b.setAttribute('aria-expanded', String(open));
    b.textContent = open ? 'Hide why' : b.dataset.orig;
  });
  $('nbGames').addEventListener('click', (e) => {
    const b = e.target.closest('.bxtab');
    if (!b) return;
    const box = b.closest('.bx');
    box.querySelectorAll('.bxtab').forEach((x) => x.classList.toggle('on', x === b));
    box.querySelectorAll('.bxt').forEach((x) => { x.hidden = x.dataset.t !== b.dataset.t; });
  });

  // ---------- lock of the day ----------
  function lockBox() {
    const LK = D.locks;
    if (!LK) return '';
    const odds = (p) => (p > 0 ? `+${p}` : `${p}`);
    const team = (t) => esc(t);
    const why = (c, kind) => {
      if (kind === 'player') {
        const g = D.games.find((x) => x.id === c.gid);
        const row = g && g.box ? (g.box[c.team] || []).find((r) => r.pid === c.pid) : null;
        const opp = g ? (c.team === g.home ? g.away : g.home) : '';
        const lines = [`Our 10,000 simulations project ${c.proj} ${esc(c.stat)} in ${c.min} minutes; he goes ${c.side} ${c.line} in ${Math.round(c.ours * 100)}% of them (pushes left out).`];
        if (row && row.form) lines.push(`Form: ${row.form > 0 ? 'running hot' : 'running cold'} over his last 10 games (${row.form > 0 ? '+' : ''}${row.form} on our 9-step scale). Form is shown for context; testing found it doesn't improve predictions.`);
        if (row && row.style) lines.push(`Playstyle: ${esc(STYLE[row.style] || row.style)}, against ${esc(opp)}.`);
        if (g && g.missing && g.missing[c.team] && g.missing[c.team].length) lines.push(`${esc(c.team)} is missing ${g.missing[c.team].map(esc).join(', ')}, so his minutes and shots go up in the sims.`);
        lines.push('Home/away and history against this team are only lightly reflected (through his season numbers), because single-player samples are small.');
        return lines;
      }
      const g = D.games.find((x) => x.id === c.gid);
      if (!g) return [];
      const L = [];
      if (c.type === 'total') L.push(`Our team simulations put the middle total at ${g.total}; the line is ${c.line}.`);
      if (c.type === 'spread') L.push(`Our combined model expects ${esc(g.m_final >= 0 ? g.home : g.away)} by ${Math.abs(g.m_final).toFixed(1)}; the line is ${esc(g.odds.details)}.`);
      if (c.type === 'moneyline') L.push(`Our combined model gives ${team(c.team)} ${Math.round(c.ours * 100)}% to win.`);
      L.push(`That bet wins in ${Math.round(c.ours * 100)}% of 10,000 simulated games, against the book's ${Math.round(c.book * 100)}% once its margin is taken out.`);
      if (g.missing) Object.entries(g.missing).forEach(([t, m]) => { if (m.length) L.push(`${esc(t)} is missing ${m.map(esc).join(', ')}.`); });
      return L;
    };
    const card = (kind) => {
      const c = LK.today[kind], R = LK.record[kind];
      const rec = `<div class="lkrec"><span>Record <b>${R.w}–${R.l}${R.p ? `–${R.p}` : ''}</b></span><span>Units <b>${R.units >= 0 ? '+' : ''}${R.units.toFixed(2)}</b></span></div>`;
      if (!c) {
        const msg = kind === 'player' ? (LK.log && LK.log.props && LK.log.props.startsWith('no ODDS') ? 'Waiting for player prop odds: the odds key isn\'t set up yet.' : 'No player prop today cleared our checks.') : 'No game line today where we disagree with the book.';
        return `<div class="lkpane" data-k="${kind}"${kind === 'game' ? '' : ' hidden'}><p class="pnote">${msg}</p>${rec}</div>`;
      }
      const g = D.games.find((x) => x.id === c.gid);
      const locked = g && g.state !== 'pre';
      const runners = (LK.today[kind + '_runners'] || []).slice(0, 4).map((r) => `<tr><td>${esc(r.pick)}${r.away ? `<small>${esc(r.away)} @ ${esc(r.home)}</small>` : ''}</td><td>${odds(r.price)}</td><td>${Math.round(r.book * 100)}%</td><td>${Math.round(r.ours * 100)}%</td><td>+${(r.edge * 100).toFixed(1)}%</td></tr>`).join('');
      return `<div class="lkpane" data-k="${kind}"${kind === 'game' ? '' : ' hidden'}>
        <div class="lkpick">${esc(c.pick)} <span>${odds(c.price)} · DraftKings</span></div>
        <div class="lksub">${esc(c.away)} @ ${esc(c.home)} · ${tm(c.time)} · ${locked ? 'locked at tip-off' : 'can still change until tip-off'}</div>
        <div class="mstat6 lkst"><div><span class="gl">Book says</span><b>${Math.round(c.book * 100)}%</b><small>its price, margin removed</small></div><div><span class="gl">We say</span><b class="gold">${Math.round(c.ours * 100)}%</b><small>share of 10,000 sims</small></div><div><span class="gl">Edge</span><b>+${(c.edge * 100).toFixed(1)}%</b><small>our chance minus the book's</small></div></div>
        <ul class="lkwhy">${why(c, kind).map((x) => `<li>${x}</li>`).join('')}</ul>
        ${runners ? `<details class="lkrun"><summary>Runners-up</summary><table class="bxt"><thead><tr><th>Bet</th><th>Price</th><th>Book</th><th>Us</th><th>Edge</th></tr></thead><tbody>${runners}</tbody></table></details>` : ''}
        ${rec}</div>`;
    };
    return `<div class="lkhead"><span class="lkword">Lock of the day</span><div class="bxtabs"><button class="lktab bxtab on" data-k="game">Game lock</button><button class="lktab bxtab" data-k="player">Player lock</button></div></div>
      ${card('game')}${card('player')}
      <p class="foot nbfoot">The Player lock is experimental: our player projections aren't yet as sharp as the books', so its "We say" is pulled halfway toward the book's number. Just for fun, not betting advice. Sportsbooks price these very well, our model hasn't been tested against betting lines before, and every miss stays in the record. Picks can change until their game tips off, then they're locked and graded the next morning (1 unit per lock at the listed price).</p>`;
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
    const home = p.p >= 0.5, pick = home ? p.home : p.away, w = p.final[1] > p.final[0] ? p.home : p.away;
    return `<div class="recrow"><span>${esc(p.away)} @ ${esc(p.home)}<small>${dd(p.date)}</small></span><span>${esc(pick)} ${pct(Math.max(p.p, 1 - p.p))}</span><span class="prr ${p.right ? 'good' : 'bad'}">${p.right ? 'Right' : 'Wrong'}<small>${esc(w)} ${Math.max(...p.final)}–${Math.min(...p.final)}</small></span></div>`;
  }).join('') : '<p class="pnote" style="padding:0 0 10px">No finished picks yet. Each pick is saved before tip-off and graded the next morning, misses included.</p>';
  if (D.locks) H.locks($('lockRec'), D.locks.record, [{ date: D.date, ...D.locks.today }, ...(D.locks.history || [])].filter((d) => d.game || d.player),
    (d) => new Date(d.date + 'T12:00:00').toLocaleDateString('en-US', { month: 'short', day: 'numeric' }));

  // ---------- backtest ----------
  if (PM && PM.test) {
    const T_ = PM.test, [d, lo, hi] = PM.vs_team;
    $('btStats').innerHTML = stat(T_.final.brier.toFixed(3), 'Brier, combined', `vs ${T_.home.brier.toFixed(3)} always picking home`) +
      stat(`${(T_.final.acc * 100).toFixed(1)}%`, 'Picked right', `${T_.final.right.toLocaleString('en-US')} of ${PM.n.toLocaleString('en-US')} games, 2025-26`) +
      stat(T_.team.brier.toFixed(3), 'Team model alone', `${(T_.team.acc * 100).toFixed(1)}% right`) +
      stat(`${PM.margin_rmse.final.toFixed(1)}`, 'Margin miss (RMSE)', 'points per game');
    $('btFoot').textContent = `Every 2025-26 regular-season game, predicted from earlier games only, with settings chosen on 2024-25. The combined model (team simulator + player simulator + playstyle mix + missing rotation minutes) beat the team model alone by ${Math.abs(d).toFixed(4)} in Brier score (95% interval ${lo} to ${hi}): a small edge, but not luck. In testing it knew who actually played; live, it relies on the morning injury list.`;
  } else if (V) {
    $('btStats').innerHTML = stat(V.test.brier.toFixed(3), 'Brier', `vs ${V.test_home.brier.toFixed(3)} always picking home`) +
      stat(`${(V.test.acc * 100).toFixed(1)}%`, 'Picked right', `${V.test.right} of ${V.test.n} games`);
  }
  window.RS_NBA_PAGE = { games: D.games.length };
})();
