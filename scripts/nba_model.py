"""NBA team-level possession simulator + honest backtest.

  python scripts/nba_model.py          # backtest, writes nba/data/model.js (+ ../raw/nba/model.json for the daily run)

Each team has offense and defense rates for every piece of a possession: turnover, free-throw trip,
three-point share, 2P%, 3P%, FT%, offensive rebound. A game pairs one team's offense with the other's
defense (log-odds, relative to league average), plays out each possession, and repeats 10,000 times.

Rates before a game = last season's full rates pulled toward league average (prior worth K games)
+ this season's box-score counts from earlier dates only. Box scores only, because that is all the
live season has. Settings are chosen on 2021-22..2023-24 (by squared error of the predicted margin);
2024-25 and 2025-26 are scored once. A season is named by its starting year (2025 = 2025-26).
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss

HERE = Path(__file__).resolve().parents[1]
RAW = HERE.parent / "raw" / "nba"
OUT = HERE / "nba" / "data"
RATES = ["to", "ft", "s3", "p2", "p3", "ftp", "orb"]
TUNE, TEST = [2021, 2022, 2023], [2024, 2025]
NSIM = 10000
lg_ = lambda p: np.log(p / (1 - p))
ex_ = lambda x: 1 / (1 + np.exp(-x))


# ------------------------------------------------------------------ counts -> rates
def counts(df):
    """Per-row offensive counts with the opponent's defensive rebounds attached."""
    c = pd.DataFrame({"poss": df.poss, "tov": df.tov, "fga": df.fga2 + df.fga3, "fga3": df.fga3, "fga2": df.fga2,
                      "fgm2": df.fgm2, "fgm3": df.fgm3, "fta": df.fta, "ftm": df.ftm, "oreb": df.oreb, "odreb": df.opp_dreb})
    return c


def rates(c):
    """Rates from summed counts. ft = share of shot events that are free-throw trips (2 FTs each)."""
    trips = c["fta"] / 2
    return np.array([c["tov"] / c["poss"], trips / (c["fga"] + trips), c["fga3"] / c["fga"], c["fgm2"] / c["fga2"],
                     c["fgm3"] / c["fga3"], c["ftm"] / c["fta"], c["oreb"] / (c["oreb"] + c["odreb"])])


def possession_dist(r, depth=8):
    """Exact points-per-possession distribution (0..12) for rates r, following offensive-rebound loops."""
    to, ft, s3, p2, p3, ftp, orb = r
    out = np.zeros(13)
    live = 1 - to
    out[0] += to
    for _ in range(depth):
        # free-throw trip: two shots, possession ends
        for k, pk in ((0, (1 - ftp) ** 2), (1, 2 * ftp * (1 - ftp)), (2, ftp ** 2)):
            out[k] += live * ft * pk
        out[2] += live * (1 - ft) * (1 - s3) * p2
        out[3] += live * (1 - ft) * s3 * p3
        miss = live * (1 - ft) * ((1 - s3) * (1 - p2) + s3 * (1 - p3))
        out[0] += miss * (1 - orb)
        live = miss * orb
    out[0] += live
    return out / out.sum()


def combine(o, d, lg, shift=0.0):
    """Offense rates vs defense rates in log-odds against league; shift moves 2P%/3P% (home court, rest, this-season form)."""
    x = lg_(o) + lg_(d) - lg_(lg)
    x[5] = lg_(o[5])                       # free-throw shooting belongs to the shooter
    x[3] += shift; x[4] += shift
    return ex_(x)


# ------------------------------------------------------------------ data
def load():
    T = pd.read_parquet(RAW / "team_games.parquet")
    T = T[~T.po].copy()
    opp = T[["gid", "team", "dreb", "poss"]].rename(columns={"team": "opp", "dreb": "opp_dreb", "poss": "opp_poss"})
    T = T.merge(opp, on=["gid", "opp"])
    T["date"] = pd.to_datetime(T.date)
    T = T.sort_values(["date", "gid", "home"]).reset_index(drop=True)
    # second night of a back-to-back: played the previous calendar day
    T["b2b"] = (T.groupby(["season", "team"]).date.diff().dt.days == 1).astype(int)
    return T


def season_table(T, s):
    """End-of-season offense/defense rates and pace for every team in season s."""
    x = T[T.season == s]
    lg = rates(counts(x).sum())
    out = {}
    for t, g in x.groupby("team"):
        o = rates(counts(g).sum())
        opp = x[x.gid.isin(g.gid) & (x.team != t)]
        d = rates(counts(opp).sum())
        out[t] = {"o": o, "d": d, "pace": float(((g.poss + g.opp_poss) / 2).mean()), "n": len(g)}
    return out, lg, float(((x.poss + x.opp_poss) / 2).mean())


# ------------------------------------------------------------------ as-of ratings
class Ratings:
    """Team rates known before a date: prior (last season, regressed) + this season's earlier games."""

    def __init__(self, prior, lg_prev, pace_prev, rho, K):
        self.rho, self.K = rho, K
        self.lg0, self.pace0 = lg_prev, pace_prev
        self.prior = {t: {"o": lg_prev + rho * (v["o"] - lg_prev), "d": lg_prev + rho * (v["d"] - lg_prev),
                          "pace": pace_prev + rho * (v["pace"] - pace_prev)} for t, v in prior.items()}
        self.co, self.cd, self.np_, self.pace = {}, {}, {}, {}
        self.lgc = None

    def add(self, row_off, row_def, team):
        c = counts(pd.DataFrame([row_off])).iloc[0]
        d = counts(pd.DataFrame([row_def])).iloc[0]
        self.co[team] = self.co.get(team, 0) + c
        self.cd[team] = self.cd.get(team, 0) + d
        self.np_[team] = self.np_.get(team, 0) + 1
        self.pace[team] = self.pace.get(team, 0) + (row_off["poss"] + row_def["poss"]) / 2
        self.lgc = c + d if self.lgc is None else self.lgc + c + d

    def lg(self):
        """League rates: last season blended with this season so far."""
        if self.lgc is None:
            return self.lg0
        n = self.lgc["poss"] / 100 / 2 / 30          # rough games-per-team so far
        return (self.lg0 * 10 + rates(self.lgc) * n) / (10 + n)

    def team(self, t, which):
        lg = self.lg()
        pr = self.prior.get(t, {"o": lg, "d": lg, "pace": self.pace0})
        base = pr[which] - self.lg0 + lg          # prior expressed relative to the current league level
        c = (self.co if which == "o" else self.cd).get(t)
        n = self.np_.get(t, 0)
        if c is None:
            return np.clip(base, 0.01, 0.99)
        cur = rates(c)
        w = n / (n + self.K)
        return np.clip(np.where(np.isfinite(cur), w * cur + (1 - w) * base, base), 0.01, 0.99)

    def team_pace(self, t):
        pr = self.prior.get(t, {"pace": self.pace0})["pace"]
        n = self.np_.get(t, 0)
        return (pr * self.K + self.pace.get(t, 0)) / (self.K + n)

    def prior_only(self, t, which):
        lg = self.lg()
        pr = self.prior.get(t, {"o": lg, "d": lg})
        return np.clip(pr[which] - self.lg0 + lg, 0.01, 0.99)


def expected(ra, rh, lg, pace, h, ra_shift=0.0, rh_shift=0.0):
    """Mean points for away and home from possession distributions."""
    pa = possession_dist(combine(ra[0], rh[1], lg, -h + ra_shift))
    ph = possession_dist(combine(rh[0], ra[1], lg, h + rh_shift))
    k = np.arange(13)
    return pace * (pa @ k), pace * (ph @ k), pa, ph


# ------------------------------------------------------------------ simulation
def simulate(pa, ph, pace, rng, n=NSIM, sd_pace=4.0, ot_poss=None, c=1.0):
    """10,000 games: each team gets the same number of possessions; ties go to five-minute overtimes.
    c narrows each team's score around its average: independent possessions spread games wider than real
    ones (blowouts ease off, close games tighten), so c is measured on the tuning seasons."""
    P = np.clip(np.round(rng.normal(pace, sd_pace, n)), 70, 130).astype(int)
    m = int(P.max())
    ca, ch = np.cumsum(pa), np.cumsum(ph)
    mask = np.arange(m)[None, :] < P[:, None]
    A = (np.searchsorted(ca, rng.random((n, m))) * mask).sum(1)
    H = (np.searchsorted(ch, rng.random((n, m))) * mask).sum(1)
    if c != 1.0:
        k = np.arange(13)
        A = np.round(P * (pa @ k) + c * (A - P * (pa @ k))).astype(int)
        H = np.round(P * (ph @ k) + c * (H - P * (ph @ k))).astype(int)
    ot = np.zeros(n, int)
    otp = ot_poss or max(8, int(round(pace * 5 / 48)))
    for _ in range(6):
        tie = A == H
        if not tie.any():
            break
        ot += tie
        k = int(tie.sum())
        A[tie] += np.searchsorted(ca, rng.random((k, otp))).sum(1)
        H[tie] += np.searchsorted(ch, rng.random((k, otp))).sum(1)
    tie = A == H
    H[tie] += np.where(rng.random(int(tie.sum())) < 0.5, 1, -1)        # rare triple-OT ties: coin flip
    return A, H, ot


# ------------------------------------------------------------------ walk a season
def walk(T, s, rho, K, h, rest, sims=False, parts=False, seed=0, c=1.0):
    prev, lgp, pacep = season_table(T, s - 1)
    R = Ratings(prev, lgp, pacep, rho, K)
    x = T[T.season == s]
    rows = []
    rng = np.random.default_rng(seed)
    for date, day in x.groupby("date", sort=True):
        games = day[day.home == 1]
        for _, g in games.iterrows():
            a, hm = g.opp, g.team
            ra, rh = (R.team(a, "o"), R.team(a, "d")), (R.team(hm, "o"), R.team(hm, "d"))
            ga = day[(day.team == a) & (day.gid == g.gid)].iloc[0]
            pace = R.team_pace(a) * R.team_pace(hm) / R.pace0 if R.pace0 else 98
            sa, sh = -rest * ga.b2b, -rest * g.b2b
            ea, eh, pa, ph = expected(ra, rh, R.lg(), pace, h, sa, sh)
            k = np.arange(13)
            var = pace * ((pa @ k ** 2) - (pa @ k) ** 2 + (ph @ k ** 2) - (ph @ k) ** 2)
            row = {"var": float(var), "gid": g.gid, "date": date, "season": s, "away": a, "home": hm, "ea": ea, "eh": eh,
                   "pa_pts": ga.pts, "ph_pts": g.pts, "y": int(g.pts > ga.pts), "b2b_a": int(ga.b2b), "b2b_h": int(g.b2b), "pace": pace}
            if sims:
                A, H, ot = simulate(pa, ph, pace, np.random.default_rng(seed + int(g.gid) % 100000), c=c)
                row.update(p_sim=float((H > A).mean()), m_mean=float((H - A).mean()), m_sd=float((H - A).std()), ot=float((ot > 0).mean()))
            rows.append(row)
        for _, g in day.iterrows():                      # learn from this date only after predicting it
            opp = day[(day.gid == g.gid) & (day.team != g.team)].iloc[0]
            R.add(g, opp, g.team)
    return pd.DataFrame(rows), R


def tune(T):
    """Pick rho (how much of last season carries over) and K (games of weight it gets) by margin error on 2021-23."""
    best = None
    for rho in (0.4, 0.55, 0.7, 0.85):
        for K in (8, 15, 25, 40):
            e = pd.concat([walk(T, s, rho, K, 0.0, 0.0)[0] for s in TUNE])
            err = ((e.ph_pts - e.pa_pts) - (e.eh - e.ea) - ((e.ph_pts - e.pa_pts) - (e.eh - e.ea)).mean()) ** 2
            mse = float(err.mean())
            print(f"rho {rho} K {K} margin rmse {mse ** .5:.3f}")
            if best is None or mse < best[0]:
                best = (mse, rho, K)
    return best


def fit_shift(T, rho, K, target_col):
    """Log-odds shift on 2P%/3P% that matches the average home edge (or back-to-back cost) on 2021-23."""
    e = pd.concat([walk(T, s, rho, K, 0.0, 0.0)[0] for s in TUNE])
    if target_col == "home":
        gap = float(((e.ph_pts - e.pa_pts) - (e.eh - e.ea)).mean())          # points the model misses for home
    else:
        r = (e.ph_pts - e.pa_pts) - (e.eh - e.ea)
        gap = float(r[e.b2b_h == 1].mean() - r[e.b2b_a == 1].mean()) / -2     # points lost on night two
    # points per unit of shift, measured on a league-average matchup
    _, _, lg, pace = None, None, *season_table(T, 2023)[1:]
    k = np.arange(13)
    d = (possession_dist(combine(lg, lg, lg, 0.05)) @ k - possession_dist(combine(lg, lg, lg, 0.0)) @ k) / 0.05 * pace
    return gap / (2 * d) if target_col == "home" else gap / d, gap


def score(y, p):
    return {"n": int(len(y)), "brier": round(brier_score_loss(y, p), 4), "ll": round(log_loss(y, p, labels=[0, 1]), 4),
            "acc": round(float(((p > 0.5) == (y == 1)).mean()), 4), "right": int(((p > 0.5) == (y == 1)).sum())}


def boot(y, p, q, n=4000):
    d = (p - y) ** 2 - (q - y) ** 2
    b = d[np.random.default_rng(1).integers(0, len(d), (n, len(d)))].mean(1)
    return [round(float(d.mean()), 4)] + [round(float(v), 4) for v in np.percentile(b, [2.5, 97.5])]


def margin_baseline(T, s, K):
    """Comparison model from scores only: each team's average point margin so far (pulled toward last season), plus home edge."""
    x, prev = T[T.season == s], T[T.season == s - 1]
    pm = (prev.pts - prev.opp_pts).groupby(prev.team).mean()
    sums, ns, rows = {}, {}, []
    for date, day in x.groupby("date", sort=True):
        for _, g in day[day.home == 1].iterrows():
            r = lambda t: (0.5 * pm.get(t, 0) * K + sums.get(t, 0)) / (K + ns.get(t, 0))
            rows.append({"gid": g.gid, "d": r(g.team) - r(g.opp)})
        for _, g in day.iterrows():
            sums[g.team] = sums.get(g.team, 0) + g.pts - g.opp_pts; ns[g.team] = ns.get(g.team, 0) + 1
    return pd.DataFrame(rows)


def main():
    T = load()
    mse, rho, K = tune(T)
    h, home_pts = fit_shift(T, rho, K, "home")
    rest, rest_pts = fit_shift(T, rho, K, "rest")
    e = pd.concat([walk(T, s, rho, K, h, rest)[0] for s in TUNE])
    r = (e.ph_pts - e.pa_pts) - (e.eh - e.ea)
    c = float(np.sqrt(max(r.var() - 0.0, 1) / e["var"].mean()))      # spread narrowing, measured on 2021-23 only
    print("spread factor c", round(c, 3), "(real residual sd", round(float(r.std()), 2), "vs independent-possession sd", round(float(np.sqrt(e["var"].mean())), 2), ")")
    print("chosen rho", rho, "K", K, "| home", round(h, 4), f"({home_pts:.2f} pts)", "| back-to-back", round(rest, 4), f"({rest_pts:.2f} pts)")
    tr = pd.concat([walk(T, s, rho, K, h, rest, sims=True, c=c)[0] for s in TUNE])
    te = pd.concat([walk(T, s, rho, K, h, rest, sims=True, c=c)[0] for s in TEST])
    st = LogisticRegression(C=10.0).fit(lg_(np.clip(tr.p_sim.values, 1e-3, 1 - 1e-3))[:, None], tr.y.values)
    stack = lambda e: st.predict_proba(lg_(np.clip(e.p_sim.values, 1e-3, 1 - 1e-3))[:, None])[:, 1]
    pt = stack(te)
    hb = np.full(len(te), tr.y.mean())
    # comparison: scores-only margin rating, same no-peeking rules, logistic fit on the tuning seasons
    mb = {s: margin_baseline(T, s, K) for s in TUNE + TEST}
    mtr = pd.concat([mb[s] for s in TUNE]).set_index("gid").loc[tr.gid]
    mte = pd.concat([mb[s] for s in TEST]).set_index("gid").loc[te.gid]
    lm = LogisticRegression().fit(mtr[["d"]].values, tr.y.values)
    pm = lm.predict_proba(mte[["d"]].values)[:, 1]
    resid = (te.ph_pts - te.pa_pts) - te.m_mean
    V = {"chosen": {"c": round(c, 3), "rho": rho, "K": K, "home_pts": round(home_pts, 2), "rest_pts": round(rest_pts, 2), "tune_rmse": round(mse ** .5, 3)},
         "test": score(te.y.values, pt), "test_home": score(te.y.values, hb), "test_margin": score(te.y.values, pm),
         "vs_home": boot(te.y.values, pt, hb), "vs_margin": boot(te.y.values, pt, pm),
         "by_season": {str(s): score(te.y.values[te.season == s], pt[te.season.values == s]) for s in TEST},
         "margin": {"rmse": round(float((resid ** 2).mean() ** .5), 2), "sim_sd": round(float(te.m_sd.mean()), 2),
                    "bias": round(float(resid.mean()), 2), "real_sd": round(float((te.ph_pts - te.pa_pts).std()), 2),
                    "z_sd": round(float((resid / te.m_sd).std()), 3)},
         "pts": {"sim": round(float((te.ea + te.eh).mean() / 2), 1), "real": round(float((te.pa_pts + te.ph_pts).mean() / 2), 1)},
         "ot": {"sim": round(float(te.ot.mean()), 3), "real": round(float(T[T.season.isin(TEST)].groupby("gid").ot.first().mean()), 3)},
         "stack": [round(float(st.intercept_[0]), 4), round(float(st.coef_[0][0]), 4)]}
    qs = np.quantile(pt, np.linspace(0, 1, 6)); ix = np.clip(np.searchsorted(qs, pt, "right") - 1, 0, 4)
    V["calib"] = [[round(float(pt[ix == i].mean()), 3), round(float(te.y.values[ix == i].mean()), 3), int((ix == i).sum())] for i in range(5)]
    print(json.dumps(V, indent=1))
    OUT.mkdir(parents=True, exist_ok=True)
    (RAW / "model.json").write_text(json.dumps({"c": c, "rho": rho, "K": K, "h": h, "rest": rest, "stack": V["stack"]}))
    (OUT / "model.js").write_text("window.RS_NBA_MODEL=" + json.dumps(V, separators=(",", ":")) + ";\n", encoding="utf-8")


if __name__ == "__main__":
    main()
