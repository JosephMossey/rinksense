/* RINKSENSE MLB predictor: browser copy of the simulator in scripts/mlb_predict.py, plus the playoff backtest. */
(() => {
  'use strict';
  const D = window.RS_MLB_PREDICT;
  const { esc, day, roundLabel, partsHTML } = window.RSM;
  const $ = (id) => document.getElementById(id);
  if (!D) { $('prOut').innerHTML = '<p class="empty">No predictor data. Run scripts/mlb_predict.py.</p>'; return; }
  const { V, R, stack, picks } = D, T = R.teams, br = R.br, NSIM = 10000;

  // ---------- simulator (same rules as sim_runs / win_prob in Python) ----------
  const rng = (a) => () => { a = (a + 0x6d2b79f5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  const mix = (b, p, m, park) => {
    const x = b.map((v, i) => ((v * p[i]) / R.lg[i]) * (m ? m[i] : 1) * (i >= 3 ? park : 1));
    const s = x.reduce((a, v) => a + v, 0);
    let c = 0;
    return x.map((v) => (c += v / s));
  };
  function simRuns(Csp, Cpen, bf, seed) {
    const r = rng(seed), F = new Float64Array(41);
    let sum = 0;
    for (let n = 0; n < NSIM; n++) {
      const z = Math.sqrt(-2 * Math.log(1 - r())) * Math.cos(2 * Math.PI * r());
      const lim = Math.max(9, Math.min(36, Math.round(bf + R.bfsd * z)));
      let runs = 0, i = 0;
      for (let inn = 0; inn < 9; inn++) {
        let o = 0, b1 = false, b2 = false, b3 = false;
        while (o < 3) {
          const C = (i < lim ? Csp : Cpen)[i % 9]; i++;
          const q = r(), u = r(), v = r();
          let c = 0; while (c < 6 && q > C[c]) c++;
          if (c === 0) {
            const lt = o < 2, dp = lt && b1 && u < br.dp, end = dp && o === 1, w3 = b3, w2 = b2;
            o += dp ? 2 : 1;
            if (dp) b1 = false;
            if (lt && !end) {
              if (w3 && v < br.o_3h) { runs++; b3 = false; }
              if (w2 && !b3 && v < br.o_23) { b3 = true; b2 = false; }
            }
          } else if (c === 1) o++;
          else if (c === 2) {
            if (b1 && b2 && b3) runs++;
            const n3 = b3 || (b1 && b2), n2 = b2 || b1;
            b3 = n3; b2 = n2; b1 = true;
          } else if (c === 3) {
            const h2 = b2 && u < br.s1_2h, st3 = b2 && !h2, t3 = b1 && !st3 && v < br.s1_13;
            runs += (b3 ? 1 : 0) + (h2 ? 1 : 0);
            b3 = st3 || t3; b2 = b1 && !t3; b1 = true;
          } else if (c === 4) {
            const h1 = b1 && u < br.s2_1h;
            runs += (b3 ? 1 : 0) + (b2 ? 1 : 0) + (h1 ? 1 : 0);
            b3 = b1 && !h1; b2 = true; b1 = false;
          } else {
            runs += (b1 ? 1 : 0) + (b2 ? 1 : 0) + (b3 ? 1 : 0) + (c === 6 ? 1 : 0);
            b1 = b2 = false; b3 = c === 5;
          }
        }
      }
      F[Math.min(runs, 40)]++; sum += runs;
    }
    return { F: F.map((x) => x / NSIM), mean: sum / NSIM };
  }
  function winProb(a, h) {
    let p = 0, tie = 0, cum = 0;
    for (let k = 0; k <= 40; k++) { p += h.F[k] * cum; tie += a.F[k] * h.F[k]; cum += a.F[k]; }
    return p + (tie * h.mean) / Math.max(h.mean + a.mean, 1e-9);
  }
  function offense(team, opp, sp, park, on, seed) {
    const ps = on.sp ? sp.r : R.lg, pp = on.pen ? T[opp].pen : R.lg, bf = on.sp ? sp.bf : R.bf;
    const A = [], B = [];
    for (const b of T[team].bats) {
      const br_ = on.lu ? b.r : R.lg;
      A.push(mix(br_, ps, on.lu && on.sp ? R.inter[b.s[sp.t]][sp.t] : null, park));
      B.push(mix(br_, pp, null, park));
    }
    return simRuns(A, B, bf, seed);
  }
  const logit = (p) => Math.log(p / (1 - p));
  const expit = (x) => 1 / (1 + Math.exp(-x));
  function predict(a, spa, h, sph) {
    const park = T[h].park, v = [];
    let full;
    for (let k = 0; k < 8; k++) {
      const on = { sp: !!(k & 1), lu: !!(k & 2), pen: !!(k & 4) };
      const ra = offense(a, h, sph, park, on, 11), rh = offense(h, a, spa, park, on, 29);
      if (k === 7) full = [ra.mean, rh.mean];
      v.push(stack.coef[0] * logit(winProb(ra, rh)));
    }
    const W = [2, 1, 2], bits = (k) => (k & 1) + ((k >> 1) & 1) + ((k >> 2) & 1);
    const sh = (j) => { let t = 0; for (let k = 0; k < 8; k++) if (!((k >> j) & 1)) t += (W[bits(k)] / 6) * (v[k | (1 << j)] - v[k]); return t; };
    const tot = stack.b0 + v[7], p = expit(tot), sc = Math.abs(tot) > 1e-6 ? (p - 0.5) / tot : 0.25;
    return { p, runs: full, parts: { sp: sh(0) * sc, lu: sh(1) * sc, pen: sh(2) * sc, home: (stack.b0 + v[0]) * sc } };
  }

  // ---------- matchup tool ----------
  const nm = (n) => n.split(', ').reverse().join(' ');
  const opts = (sel, list, val) => { $(sel).innerHTML = list.map(([v, l]) => `<option value="${esc(v)}"${String(v) === String(val) ? ' selected' : ''}>${esc(l)}</option>`).join(''); };
  const spOpts = (sel, t, val) => opts(sel, T[t].sp.map((s) => [s.id, `${nm(s.n)} (${s.t ? 'R' : 'L'}HP)`]), val);
  const codes = Object.keys(T);
  opts('awT', codes.map((t) => [t, t]), 'TB'); opts('hmT', codes.map((t) => [t, t]), 'MIL');
  spOpts('awP', 'TB', 656876); spOpts('hmP', 'MIL', 694819);
  let job = 0;
  function run() {
    const a = $('awT').value, h = $('hmT').value;
    if (a === h) { $('prOut').innerHTML = '<p class="pnote prmsg">Pick two different teams.</p>'; return; }
    const spa = T[a].sp.find((s) => String(s.id) === $('awP').value), sph = T[h].sp.find((s) => String(s.id) === $('hmP').value);
    const me = ++job;
    $('prOut').innerHTML = '<p class="pnote prmsg">Simulating…</p>';
    setTimeout(() => {
      if (me !== job) return;
      const r = predict(a, spa, h, sph);
      const ph = Math.round(r.p * 100);
      $('prOut').innerHTML = `<div class="prnum"><span><b class="aw">${esc(a)}</b><i>${100 - ph}%</i></span><em>${NSIM.toLocaleString('en-US')} simulated games</em><span><i>${ph}%</i><b class="hm">${esc(h)}</b></span></div>
        <div class="prbar"><i style="width:${100 - ph}%"></i><i style="width:${ph}%"></i></div>
        <div class="gl prwhy">What moves it from 50/50</div>${partsHTML(r.parts, a, h)}`;
      window.RS_MLB_PRED.last = r;
    }, 20);
  }
  $('awT').addEventListener('change', () => { spOpts('awP', $('awT').value); run(); });
  $('hmT').addEventListener('change', () => { spOpts('hmP', $('hmT').value); run(); });
  ['awP', 'hmP'].forEach((x) => $(x).addEventListener('change', run));

  // ---------- playoff backtest ----------
  const list = [...picks].sort((x, y) => y.date.localeCompare(x.date) || y.pk - x.pk);
  $('prRec').textContent = `${V.post.right} of ${V.post.n} right`;
  $('prList').innerHTML = list.map((g) => {
    const home = g.p > 0.5, pick = home ? g.home : g.away, ok = home === !!g.y;
    const w = g.y ? g.home : g.away;
    return `<details><summary><span class="prg">${esc(roundLabel(g))}<small>${esc(g.away)} @ ${esc(g.home)} · ${day(g.date)}</small></span><span class="prp">${esc(pick)} ${Math.round(Math.max(g.p, 1 - g.p) * 100)}%</span><span class="prr ${ok ? 'good' : 'bad'}">${ok ? 'Right' : 'Wrong'}<small>${esc(w)} ${Math.max(...g.f)}–${Math.min(...g.f)}</small></span></summary>
      <div class="prdet">${partsHTML(g.parts, g.away, g.home)}<a class="gold" href="game.html?g=${g.pk}">Watch the replay</a></div></details>`;
  }).join('');

  // ---------- scorecard ----------
  const stat = (v, l, s) => `<div class="mstat"><div class="gl">${l}</div><div class="kv">${v}</div><small>${s}</small></div>`;
  const [d, lo, hi] = V.test_vs_home;
  $('prStats').innerHTML = stat(V.test.brier.toFixed(3), 'Brier, Aug–Sep', `vs ${V.test_home.brier.toFixed(3)} home field only`) +
    stat(`${(V.test.acc * 100).toFixed(1)}%`, 'Picked right, Aug–Sep', `${V.test.right} of ${V.test.n}; always home: ${(V.test_home.acc * 100).toFixed(1)}%`) +
    stat(`${V.post.right} / ${V.post.n}`, 'Playoffs', `tiny sample; always home: ${V.post_home.right}`) +
    stat(d.toFixed(4).replace('-', '−'), 'Brier vs home only', `95% interval ${lo.toFixed(4).replace('-', '−')} to ${hi.toFixed(4).replace('-', '−')}`);
  const X = (p) => 40 + ((p - 0.3) / 0.4) * 300, Y = (p) => 200 - ((p - 0.3) / 0.4) * 180;
  let s = '<rect x="40" y="20" width="300" height="180" fill="none" stroke="#1b2740"/>';
  for (const t of [0.3, 0.4, 0.5, 0.6, 0.7]) s += `<text x="${X(t)}" y="216" font-size="10" fill="#8593ad" text-anchor="middle">${Math.round(t * 100)}%</text><text x="34" y="${Y(t) + 3}" font-size="10" fill="#8593ad" text-anchor="end">${Math.round(t * 100)}%</text>`;
  s += `<line x1="${X(0.3)}" y1="${Y(0.3)}" x2="${X(0.7)}" y2="${Y(0.7)}" stroke="#5a6883" stroke-dasharray="4 4"/><polyline fill="none" stroke="#ffd166" stroke-width="1.6" points="${V.calib.map(([p, a]) => `${X(p)},${Y(a)}`).join(' ')}"/>`;
  s += V.calib.map(([p, a, n]) => `<circle cx="${X(p)}" cy="${Y(a)}" r="4" fill="#ffd166"><title>Predicted ${Math.round(p * 100)}%, actual ${Math.round(a * 100)}% (${n} games)</title></circle>`).join('');
  $('prCal').innerHTML = s + '<text x="190" y="229" font-size="10" fill="#8593ad" text-anchor="middle">Predicted home win chance (up: actual)</text>';
  const AB = { sp_xwoba: 'Starter xwOBA allowed', sp_stuff: 'Starter Stuff+', strength: 'Team run differential', rest: 'Bullpen pitches, last 3 days', split: 'Team home/away splits', h2h_team: 'Team vs team record', h2h_bvp: 'Batter vs pitcher history' };
  const ab = Object.entries(V.ablation);
  $('prAbl').innerHTML = '<tr><td>Extra input</td><td>Log loss change</td></tr>' + ab.map(([k, v]) => `<tr><td>${AB[k]}${v.kept ? ' (kept)' : ''}</td><td>${v.dll >= 0 ? '+' : '−'}${Math.abs(v.dll).toFixed(4)}</td></tr>`).join('');
  $('prAblFoot').textContent = `Walk-forward checks inside May–July, on top of the simulator. Positive means it made predictions worse, so it was left out. ${ab.some(([, v]) => v.kept) ? '' : 'None of them helped in one season of games. That is not proof they never matter, only that this data could not show it.'}`;

  window.RS_MLB_PRED = { predict, T, last: null };
  run();
})();
