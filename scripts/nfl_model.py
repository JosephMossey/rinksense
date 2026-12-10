"""NFL drive-by-drive simulator and its backtest, including a check against closing betting lines.

  python scripts/nfl_model.py        # writes ../raw/nfl/model.json and nfl/data/model.js

Every drive ends one of six ways: touchdown, field goal, nothing (punt / downs / missed kick / end of half),
turnover, a defensive touchdown, or a safety. A team's chance of each comes from its offense against the
other team's defense (log-odds against league average). Both teams get about the same number of drives,
set by their usual pace; ties play a short overtime. Every game is simulated 10,000 times.

Team rates before a game = last season pulled toward league average + this season's earlier games only.
Settings are chosen on 2021-2023; 2024 and 2025 are scored once. Extras (starting QB, rest, division game)
stay only if they help in a walk-forward check inside 2021-2023.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss

HERE = Path(__file__).resolve().parents[1]
RAW = HERE.parent / "raw" / "nfl"
OUT = HERE / "nfl" / "data"
OUTC = ["td", "fg", "none", "to", "opp_td", "safety"]
TUNE, TEST = [2021, 2022, 2023], [2024, 2025]
NSIM = 10000
lg_ = lambda p: np.log(p / (1 - p))


def load():
    T = pd.read_parquet(RAW / "team_games.parquet")
    T["date"] = pd.to_datetime(T.gameday)
    o = T[["game_id", "team"] + OUTC + ["drives", "pass_epa", "dropbacks"]].rename(columns={"team": "opp", **{c: "d_" + c for c in OUTC + ["drives", "pass_epa", "dropbacks"]}})
    T = T.merge(o, on=["game_id", "opp"])          # d_* = what the opponent's offense did, i.e. what this defense allowed
    return T.sort_values(["date", "game_id", "home"]).reset_index(drop=True)


class Ratings:
    def __init__(self, T, s, rho, K):
        prev = T[T.season == s - 1]
        self.lg0 = prev[OUTC].sum().values + 1.0
        self.lg0 = self.lg0 / self.lg0.sum()
        self.pace0 = float(prev.drives.mean())
        self.rho, self.K = rho, K
        self.prior = {}
        for t, x in prev.groupby("team"):
            o = (x[OUTC].sum().values + 1) / (x.drives.sum() + 6)
            d = (x[["d_" + c for c in OUTC]].sum().values + 1) / (x.d_drives.sum() + 6)
            self.prior[t] = {"o": self.lg0 ** (1 - rho) * o ** rho, "d": self.lg0 ** (1 - rho) * d ** rho, "pace": x.drives.mean()}
        self.co, self.cd, self.n, self.pace = {}, {}, {}, {}
        self.qb = {}                                   # QB id -> [dropbacks, epa] across this and last season
        self.tqb = {t: [0.5 * x.dropbacks.sum(), 0.5 * x.pass_epa.sum()] for t, x in prev.groupby("team")}   # team's own passing, all its QBs
        for q, x in prev.groupby("qb_id"):
            self.qb[q] = [0.5 * x.dropbacks.sum(), 0.5 * x.pass_epa.sum()]

    def norm(self, v):
        v = np.clip(v, 1e-4, None)
        return v / v.sum()

    def side(self, t, which):
        pr = self.prior.get(t, {"o": self.lg0, "d": self.lg0})[which]
        c = (self.co if which == "o" else self.cd).get(t)
        if c is None:
            return pr
        w = c.sum() / (c.sum() + self.K)               # K = drives' worth of weight on last season
        return self.norm(w * c / c.sum() + (1 - w) * pr)

    def team_pace(self, t):
        pr = self.prior.get(t, {"pace": self.pace0})["pace"]
        n = self.n.get(t, 0)
        return (pr * 4 + self.pace.get(t, 0)) / (4 + n)

    def qb_epa(self, q):
        db, e = self.qb.get(q, [0, 0])
        return (e + 0.0 * 150) / (db + 150)           # EPA per dropback, pulled to 0 (about league average) by 150 dropbacks

    def add(self, r):
        self.co[r.team] = self.co.get(r.team, 0) + r[OUTC].values.astype(float)
        self.cd[r.team] = self.cd.get(r.team, 0) + r[["d_" + c for c in OUTC]].values.astype(float)
        self.n[r.team] = self.n.get(r.team, 0) + 1
        self.pace[r.team] = self.pace.get(r.team, 0) + r.drives
        if r.qb_id:
            q = self.qb.setdefault(r.qb_id, [0, 0]); q[0] += r.dropbacks; q[1] += r.pass_epa
        tq = self.tqb.setdefault(r.team, [0, 0]); tq[0] += r.dropbacks; tq[1] += r.pass_epa

    def qb_rel(self, team, q):
        """Tonight's starter vs the team's own passing so far (EPA per dropback); 0 when the usual starter plays."""
        db, e = self.tqb.get(team, [0, 0])
        return self.qb_epa(q) - e / (db + 150)


def matchup(o, d, lg, shift=0.0):
    """Drive outcome chances for this offense vs this defense; shift moves TD and FG odds (home field)."""
    x = np.log(o) + np.log(d) - np.log(lg)
    x[0] += shift; x[1] += shift
    p = np.exp(x - x.max())
    return p / p.sum()


def simulate(ph, pa, pace, rng, n=NSIM, pat=0.94, detail=False):
    """Home and away scores for n games, drive by drive. detail=True also returns touchdowns, turnovers and drives."""
    N = np.clip(np.round(rng.normal(pace, 1.0, n)), 7, 16).astype(int)
    m = int(N.max())
    pts = {}
    for key, p in (("h", ph), ("a", pa)):
        out = np.searchsorted(np.cumsum(p), rng.random((n, m)))
        out = np.where(np.arange(m)[None, :] < N[:, None], out, 2)          # drives past N count as nothing
        own = np.where(out == 0, 6 + (rng.random((n, m)) < pat), 0) + np.where(out == 1, 3, 0)
        give = np.where(out == 4, 7, 0) + np.where(out == 5, 2, 0)           # points for the other team
        pts[key] = (own.sum(1), give.sum(1), (out == 0).sum(1), ((out == 3) | (out == 4)).sum(1))
    H = pts["h"][0] + pts["a"][1]
    A = pts["a"][0] + pts["h"][1]
    # overtime: each side gets up to two drives; first score wins, otherwise a tie
    tie = H == A
    ot = tie.copy()
    k = int(tie.sum())
    if k:
        sc_h = 1 - ph[2] - ph[3] - ph[4] - ph[5]
        sc_a = 1 - pa[2] - pa[3] - pa[4] - pa[5]
        r = rng.random((k, 4))
        hw = (r[:, 0] < sc_h) | ((r[:, 1] >= sc_a) & (r[:, 2] < sc_h))
        aw = ~hw & ((r[:, 1] < sc_a) | (r[:, 3] < sc_a))
        idx = np.where(tie)[0]
        H[idx[hw]] += 3; A[idx[aw]] += 3
    if detail:
        return A, H, ot, {"h": {"td": pts["h"][2], "to": pts["h"][3], "drives": N}, "a": {"td": pts["a"][2], "to": pts["a"][3], "drives": N}}
    return A, H, ot


def walk(T, s, rho, K, h, sims=False, n=NSIM, seed=0):
    R = Ratings(T, s, rho, K)
    x = T[T.season == s]
    rows = []
    for date, day in x.groupby("date", sort=True):
        for _, g in day[day.home == 1].iterrows():
            a, hm = g.opp, g.team
            lg = R.norm(sum(v for v in R.co.values()) + R.lg0 * 200) if R.co else R.lg0
            ph = matchup(R.side(hm, "o"), R.side(a, "d"), lg, h)
            pa = matchup(R.side(a, "o"), R.side(hm, "d"), lg, -h)
            pace = (R.team_pace(hm) + R.team_pace(a)) / 2
            ppd = lambda p: 6.94 * p[0] + 3 * p[1]
            give = lambda p: 7 * p[4] + 2 * p[5]
            eh, ea = pace * (ppd(ph) + give(pa)), pace * (ppd(pa) + give(ph))
            row = {"game_id": g.game_id, "date": date, "season": s, "week": g.week, "home": hm, "away": a, "eh": eh, "ea": ea,
                   "margin": g.pts - g.opp_pts, "y": int(g.pts > g.opp_pts) if g.pts != g.opp_pts else 0.5, "tot": g.pts + g.opp_pts,
                   "spread_line": g.spread_line, "total_line": g.total_line, "home_ml": g.home_moneyline, "away_ml": g.away_moneyline,
                   "home_spread_odds": g.home_spread_odds, "away_spread_odds": g.away_spread_odds,
                   "rest": (g.home_rest or 7) - (g.away_rest or 7), "div": int(g.div_game or 0),
                   "qb": R.qb_epa(g.home_qb_id) - R.qb_epa(g.away_qb_id),
                   "rel_h": R.qb_rel(hm, g.home_qb_id), "rel_a": R.qb_rel(a, g.away_qb_id),
                   "wind": float(g.wind) if pd.notna(g.wind) and g.roof not in ("dome", "closed") else 0.0}
            if sims:
                A, H, ot = simulate(ph, pa, pace, np.random.default_rng(seed + hash(g.game_id) % 100000), n)
                row.update(p_sim=float((H > A).mean() + 0.5 * (H == A).mean()), m_mean=float((H - A).mean()), m_sd=float((H - A).std()),
                           t_mean=float((H + A).mean()), p_cover=float(((H - A) > g.spread_line).mean() / max(1 - ((H - A) == g.spread_line).mean(), 1e-9)) if pd.notna(g.spread_line) else np.nan,
                           p_over=float(((H + A) > g.total_line).mean() / max(1 - ((H + A) == g.total_line).mean(), 1e-9)) if pd.notna(g.total_line) else np.nan)
            rows.append(row)
        for _, r in day.iterrows():
            R.add(r)
    return pd.DataFrame(rows)


def implied(p):
    return 100 / (p + 100) if p > 0 else -p / (-p + 100)


def main():
    T = load()
    best = None
    for rho in (0.3, 0.5, 0.7):
        for K in (20, 40, 80):
            e = pd.concat([walk(T, s, rho, K, 0.0) for s in TUNE])
            r = (e.margin - (e.eh - e.ea)); mse = float(((r - r.mean()) ** 2).mean())
            print("rho", rho, "K", K, "margin rmse", round(mse ** .5, 3))
            if best is None or mse < best[0]:
                best = (mse, rho, K)
    _, rho, K = best
    e = pd.concat([walk(T, s, rho, K, 0.0) for s in TUNE])
    home_pts = float((e.margin - (e.eh - e.ea)).mean())
    lg = T[T.season.isin(TUNE)][OUTC].sum().values; lg = lg / lg.sum()
    d = (matchup(lg, lg, lg, 0.05) - matchup(lg, lg, lg, 0.0))
    per_shift = 11 * (6.94 * d[0] + 3 * d[1]) / 0.05 * 2
    h = home_pts / per_shift
    print("chosen rho", rho, "K", K, "| home edge", round(home_pts, 2), "pts -> shift", round(h, 4))
    tr = pd.concat([walk(T, s, rho, K, h, sims=True, n=4000) for s in TUNE])
    te = pd.concat([walk(T, s, rho, K, h, sims=True, n=NSIM) for s in TEST])
    tr, te = tr[tr.y != 0.5], te[te.y != 0.5]                              # ties left out of win/loss scoring
    def fitp(d_, cols):
        X = np.column_stack([lg_(np.clip(d_.p_sim.values, 1e-3, 1 - 1e-3))] + [d_[c].values for c in cols])
        return LogisticRegression(C=1.0).fit(X, d_.y.values.astype(int)), X
    def cv(cols):
        d_ = tr.sort_values("date"); cut = np.linspace(len(d_) * 0.4, len(d_), 5).astype(int); P, Y = [], []
        for a_, b_ in zip(cut[:-1], cut[1:]):
            m, _ = fitp(d_.iloc[:a_], cols); _, X = fitp(d_.iloc[a_:b_], cols) if False else (None, np.column_stack([lg_(np.clip(d_.iloc[a_:b_].p_sim.values, 1e-3, 1 - 1e-3))] + [d_.iloc[a_:b_][c].values for c in cols]))
            P.append(m.predict_proba(X)[:, 1]); Y.append(d_.iloc[a_:b_].y.values.astype(int))
        return log_loss(np.concatenate(Y), np.concatenate(P))
    base, keep, abl = cv([]), [], {}
    for c in ("qb", "rest", "div"):
        dll = cv([c]) - base
        abl[c] = {"dll": round(dll, 5), "kept": bool(dll < -0.0005)}
        if dll < -0.0005:
            keep.append(c)
    print("selection on 2021-23:", abl)
    m, _ = fitp(tr, keep)
    X = np.column_stack([lg_(np.clip(te.p_sim.values, 1e-3, 1 - 1e-3))] + [te[c].values for c in keep])
    p = m.predict_proba(X)[:, 1]; y = te.y.values.astype(int)
    ok = te.home_ml.notna() & te.away_ml.notna()
    ih, ia = te.home_ml.map(implied), te.away_ml.map(implied)
    pm = (ih / (ih + ia)).values
    sc = lambda q, msk=None: {"n": int(len(y) if msk is None else msk.sum()), "brier": round(brier_score_loss(y if msk is None else y[msk], q if msk is None else q[msk]), 4),
                              "acc": round(float((((q > 0.5) == (y == 1)) if msk is None else ((q[msk] > 0.5) == (y[msk] == 1))).mean()), 4)}
    okv = ok.values
    dd = (p - y) ** 2 - (pm - y) ** 2
    bs = dd[okv][np.random.default_rng(1).integers(0, okv.sum(), (4000, okv.sum()))].mean(1)
    # against the spread: bet our side when our expected margin differs from the line (pushes left out)
    pred = te.m_mean.values
    line = te.spread_line.values
    side_home = pred > line
    res = te.margin.values - line
    push = res == 0
    win = np.where(side_home, res > 0, res < 0) & ~push
    ats = {"n": int((~push).sum()), "win": round(float(win[~push].mean()), 4)}
    big = np.abs(pred - line) >= 3
    ats_big = {"n": int((~push & big).sum()), "win": round(float(win[~push & big].mean()), 4) if (~push & big).any() else None}
    # wind: real totals fall short of ours in windy outdoor games. Shape chosen on 2021-23 only (points per mph above a threshold).
    best_w = None
    for thr in range(0, 19, 2):
        x = np.maximum(tr.wind - thr, 0).values
        yv = ((tr.tot - tr.t_mean) - (tr.tot - tr.t_mean).mean()).values
        b = float((x * yv).sum() / max((x * x).sum(), 1e-9))
        sse = float(((yv - b * x) ** 2).sum())
        if best_w is None or sse < best_w[0]:
            best_w = (sse, thr, b)
    _, wthr, wb = best_w
    xt = np.maximum(te.wind - wthr, 0)
    rt = (te.tot - te.t_mean) - (te.tot - te.t_mean).mean()
    windy = te.wind >= 15
    gap = te.t_mean - te.total_line
    wind = {"thr": wthr, "b": round(wb, 4), "test_mae": [round(float(rt.abs().mean()), 3), round(float((rt - wb * xt).abs().mean()), 3)],
            "test_windy_miss": [round(float(rt[windy].mean()), 2), round(float((rt - wb * xt)[windy].mean()), 2)], "test_windy_n": int(windy.sum()),
            "test_windy_vs_line": [round(float(gap[windy].mean() - gap.mean()), 2), round(float((gap + wb * xt)[windy].mean() - (gap + wb * xt).mean()), 2)]}
    print("wind:", wind)
    totals = {"sim_minus_real": round(float((te.t_mean - te.tot).mean()), 2), "sim_minus_line": round(float((te.t_mean - te.total_line).mean()), 2)}
    out = {"chosen": {"rho": rho, "K": K, "home_pts": round(home_pts, 2), "h": h}, "keep": keep, "ablation": abl,
           "stack": {"b0": float(m.intercept_[0]), "coef": [float(c) for c in m.coef_[0]]},
           "test": sc(p), "market": sc(pm, okv), "ours_on_market_games": sc(p, okv), "vs_market": [round(float(dd[okv].mean()), 4)] + [round(float(v), 4) for v in np.percentile(bs, [2.5, 97.5])],
           "home_only": sc(np.full(len(y), float(tr.y.mean()))), "wind": wind, "ats": ats, "ats_3plus": ats_big, "totals": totals,
           "margin_rmse": round(float(((te.margin - te.m_mean) ** 2).mean() ** .5), 2), "margin_sd_sim": round(float(te.m_sd.mean()), 2),
           "margin_sd_real_resid": round(float((te.margin - te.m_mean).std()), 2)}
    print(json.dumps(out, indent=1))
    (RAW / "model.json").write_text(json.dumps(out))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "model.js").write_text("window.RS_NFL_MODEL=" + json.dumps(out, separators=(",", ":")) + ";\n", encoding="utf-8")


if __name__ == "__main__":
    main()
