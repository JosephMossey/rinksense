"""Pregame MLB predictor: plate-appearance simulator + a small logistic stack, with no peeking.

  python scripts/mlb_predict.py            # uses cached features if present
  python scripts/mlb_predict.py --rebuild  # recompute features (a few minutes)

Protocol, fixed before looking at any result:
  * Every feature for a game uses only games on EARLIER dates.
  * Optional inputs are kept only if they lower log loss in walk-forward checks inside May-July
    (fit through May -> June, fit through June -> July) by more than KEEP.
  * Fit on May-July, score August-September once. Refit on May-September, score the playoffs once.
  * The 2026 playoffs take no part in choosing or fitting anything.
Writes mlb/data/predict.js (validation, playoff picks, and end-of-season ratings for the matchup tool).
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss

import mlb_models as mm

HERE = Path(__file__).resolve().parents[1]
RAW = HERE.parent / "raw" / "mlb"
DATA = HERE / "mlb" / "data"
CACHE = RAW / "predict_features.parquet"
CLS = ["out", "k", "bb", "s1", "s2", "s3", "hr"]
OUT_EV = {"field_out", "force_out", "grounded_into_double_play", "sac_fly", "field_error", "sac_bunt", "fielders_choice",
          "double_play", "fielders_choice_out", "sac_fly_double_play", "triple_play", "catcher_interf"}
CMAP = {**{e: 0 for e in OUT_EV}, "strikeout": 1, "strikeout_double_play": 1, "walk": 2, "intent_walk": 2,
        "hit_by_pitch": 2, "single": 3, "double": 4, "triple": 5, "home_run": 6}
# plate appearances of league average mixed into each rate (noisier outcomes get more). Set once, not tuned.
KB = np.array([100, 60, 120, 300, 300, 500, 170.])
KP = np.array([150, 70, 170, 700, 600, 1000, 600.])
BF_MEAN, BF_SD, NSIM, KEEP = 22.0, 4.0, 10000, 0.0002
ADDONS = {"sp_xwoba": ["sp_xwoba"], "sp_stuff": ["sp_stuff"], "strength": ["strength"], "rest": ["rest"],
          "split": ["split"], "h2h_team": ["h2h_team"], "h2h_bvp": ["h2h_bvp"]}


# ------------------------------------------------------------------ simulator
def base_rates(df):
    """Runner advancement rates from March-July plate appearances."""
    p = df[df.events.map(CMAP).notna() & (df.game_date < "2026-08-01") & (df.game_type == "R")].copy()
    p["cls"] = p.events.map(CMAP)
    same = (p.game_pk == p.game_pk.shift(-1)) & (p.inning == p.inning.shift(-1)) & (p.inning_topbot == p.inning_topbot.shift(-1))
    p["n3"] = p.on_3b.shift(-1).where(same)
    o1, o2, o3 = p.on_1b.notna(), p.on_2b.notna(), p.on_3b.notna()
    sc = (p.post_bat_score - p.bat_score) >= 1
    lt2 = p.outs_when_up < 2
    r = {"s1_2h": sc[(p.cls == 3) & o2 & ~o1 & ~o3].mean(),
         "s1_13": (p.n3 == p.on_1b)[(p.cls == 3) & o1 & ~o2 & ~o3 & same].mean(),
         "s2_1h": sc[(p.cls == 4) & o1 & ~o2 & ~o3].mean(),
         "o_3h": sc[(p.cls == 0) & o3 & ~o1 & ~o2 & lt2].mean(),
         "o_23": (p.n3 == p.on_2b)[(p.cls == 0) & o2 & ~o1 & ~o3 & lt2 & same].mean(),
         "dp": p.events.isin(["grounded_into_double_play", "double_play"])[(p.cls == 0) & o1 & lt2].mean()}
    return {k: round(float(v), 4) for k, v in r.items()}


def sim_runs(Psp, Ppen, bf, br, rng, n=NSIM):
    """Runs scored in nine innings by one lineup, n times. Psp/Ppen: 9 x 7 outcome probabilities."""
    Csp, Cpen = np.cumsum(Psp, 1), np.cumsum(Ppen, 1)
    limit = np.clip(np.round(rng.normal(bf, BF_SD, n)), 9, 36)
    runs, outs = np.zeros(n, int), np.zeros(n, int)
    b1, b2, b3 = (np.zeros(n, bool) for _ in range(3))
    for i in range(110):
        live = outs < 27
        if not live.any():
            break
        C = np.where((i < limit)[:, None], Csp[i % 9], Cpen[i % 9])
        c = np.minimum((rng.random(n)[:, None] > C).sum(1), 6)
        u, v = rng.random(n), rng.random(n)
        o = outs % 3
        is_ = lambda k: live & (c == k)
        nb1, nb2, nb3, r, add = b1.copy(), b2.copy(), b3.copy(), np.zeros(n, int), np.zeros(n, int)
        # out in play
        m = is_(0); lt = m & (o < 2); dp = lt & b1 & (u < br["dp"])
        add += m.astype(int) + dp
        nb1[dp] = False
        go = lt & ~(dp & (o == 1))                      # no advance on an inning-ending double play
        s = go & b3 & (v < br["o_3h"]); r += s; nb3[s] = False
        a = go & b2 & ~nb3 & (v < br["o_23"]); nb3[a] = True; nb2[a] = False
        # strikeout
        add += is_(1)
        # walk
        m = is_(2); r += m & b1 & b2 & b3
        nb3 = np.where(m, b3 | (b1 & b2), nb3); nb2 = np.where(m, b2 | b1, nb2); nb1 = np.where(m, True, nb1)
        # single
        m = is_(3); h2 = b2 & (u < br["s1_2h"]); st3 = b2 & ~h2; t3 = b1 & ~st3 & (v < br["s1_13"])
        r += np.where(m, b3.astype(int) + h2, 0)
        nb3 = np.where(m, st3 | t3, nb3); nb2 = np.where(m, b1 & ~t3, nb2); nb1 = np.where(m, True, nb1)
        # double
        m = is_(4); h1 = b1 & (u < br["s2_1h"])
        r += np.where(m, b3.astype(int) + b2 + h1, 0)
        nb3 = np.where(m, b1 & ~h1, nb3); nb2 = np.where(m, True, nb2); nb1 = np.where(m, False, nb1)
        # triple, homer
        for k in (5, 6):
            m = is_(k); r += np.where(m, b1.astype(int) + b2 + b3 + (k == 6), 0)
            nb1 = np.where(m, False, nb1); nb2 = np.where(m, False, nb2); nb3 = np.where(m, k == 5, nb3)
        runs += r
        newouts = outs + add
        end = live & (newouts // 3 > outs // 3)
        outs = np.where(end, (outs // 3 + 1) * 3, newouts)
        b1, b2, b3 = nb1 & ~end, nb2 & ~end, nb3 & ~end
    return runs


def win_prob(ra, rh, cap=40):
    """P(home wins) from two independent run distributions; ties split by each side's scoring rate."""
    fa = np.bincount(np.minimum(ra, cap), minlength=cap + 1) / len(ra)
    fh = np.bincount(np.minimum(rh, cap), minlength=cap + 1) / len(rh)
    tie = float((fa * fh).sum())
    return float((fh * np.concatenate([[0], np.cumsum(fa)[:-1]])).sum() + tie * rh.mean() / max(rh.mean() + ra.mean(), 1e-9))


def matchup(b, p, lg, m, park):
    x = b * p / lg * m
    x = x * np.array([1, 1, 1, park, park, park, park]) if park != 1 else x
    return x / x.sum()


# ------------------------------------------------------------------ as-of state
class State:
    """Everything known before a date. update() is called only after that date's games are predicted."""

    def __init__(self):
        z = lambda: np.zeros(7)
        self.bat, self.pit, self.pen = defaultdict(z), defaultdict(z), defaultdict(z)
        self.hand = np.zeros((2, 2, 7))
        self.bf, self.gp = defaultdict(list), defaultdict(lambda: [0, 0.0])
        self.home, self.away = defaultdict(lambda: [0, 0.0]), defaultdict(lambda: [0, 0.0])
        self.rh, self.rr = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])   # total runs at home / on the road
        self.h2h, self.bvp = defaultdict(lambda: [0, 0.0]), defaultdict(lambda: [0, 0.0])
        self.xw, self.stuff = defaultdict(lambda: [0, 0.0]), defaultdict(lambda: [0, 0.0])
        self.penlog = defaultdict(list)
        self.wsum, self.wn = 0.0, 0

    def lg(self):
        t = self.hand.sum((0, 1))
        return t / t.sum()

    def rate(self, c, K):
        lg = self.lg()
        x = (c + K * lg) / (c.sum() + K)
        return x / x.sum()

    def inter(self, s, t):
        """Platoon effect only: league rate for this batter side vs this pitcher hand, beyond the two marginals."""
        H = self.hand
        f = lambda a: a / a.sum()
        return f(H[s, t]) * self.lg() / (f(H[s].sum(0)) * f(H[:, t].sum(0)))

    def park(self, t):
        (nh, rh), (nr, rr) = self.rh[t], self.rr[t]
        if nh < 5 or nr < 5:
            return 1.0
        return float(1 + (rh / nh / (rr / nr) - 1) * nh / (nh + 60))

    def starter_bf(self, p):
        x = self.bf[p]
        return (sum(x) + BF_MEAN * 3) / (len(x) + 3)

    def shrunk(self, d, k, n0, mean=0.0):
        n, s = d[k] if k in d else (0, 0.0)
        return (s + mean * n0) / (n + n0)


def probs(S, g, on=("sp", "lu", "pen", "park")):
    """Run-distribution inputs for both offenses, with any component switched to league average."""
    lg = S.lg()
    out = []
    park = S.park(g["home"]) ** 0.5 if "park" in on else 1.0
    for side, opp in (("away", "home"), ("home", "away")):
        sp = g[f"sp_{opp}"]
        ps = S.rate(S.pit[sp["id"]], KP) if "sp" in on else lg
        pp = S.rate(S.pen[g[opp]], KP * 2) if "pen" in on else lg
        bf = S.starter_bf(sp["id"]) if "sp" in on else BF_MEAN
        A, B = [], []
        for bid, stand in g[f"lu_{side}"]:
            b = S.rate(S.bat[bid], KB) if "lu" in on else lg
            m = S.inter(stand, sp["t"]) if "lu" in on and "sp" in on else 1.0
            A.append(matchup(b, ps, lg, m, park))
            B.append(matchup(b, pp, lg, 1.0, park))
        out.append((np.array(A), np.array(B), bf))
    return out


def sim_game(S, g, br, seed, on=("sp", "lu", "pen", "park")):
    (aA, aB, abf), (hA, hB, hbf) = probs(S, g, on)
    ra = sim_runs(aA, aB, abf, br, np.random.default_rng(seed))
    rh = sim_runs(hA, hB, hbf, br, np.random.default_rng(seed + 1))
    return win_prob(ra, rh), float(ra.mean()), float(rh.mean())


# ------------------------------------------------------------------ games + features
def build(df):
    df = df.sort_values(["game_date", "game_pk", "at_bat_number", "pitch_number"])
    early = df[(df.game_date < "2026-05-01") & (df.game_type == "R")]
    feats = mm.ST_FEATS[:8]                       # no "vs his fastball" inputs: those use season averages
    s, _ = mm.stuff_frame(df)
    es = s[s.index.isin(early.index)]
    cnt = lambda d: d.balls.clip(upper=3).astype(str) + d.strikes.clip(upper=2).astype(str)
    y = es.delta_run_exp - es.groupby(cnt(es)).delta_run_exp.transform("mean")
    sm = HistGradientBoostingRegressor(max_iter=200, learning_rate=0.05, min_samples_leaf=500, random_state=7).fit(es[feats].values, y)
    mu, sd = sm.predict(es[feats].values).mean(), sm.predict(es[feats].values).std()
    s["stf"] = 100 - 10 * (sm.predict(s[feats].values) - mu) / sd
    stuff_g = s.groupby(["game_pk", "pitcher"]).stf.agg(["size", "sum"])

    pa = df[df.events.map(CMAP).notna()].copy()
    pa["cls"] = pa.events.map(CMAP).astype(int)
    # Savant's xwOBA is used here, not the site's model, because that one was fit on the full season
    pa["xwv"] = np.where((pa.type == "X") & pa.estimated_woba_using_speedangle.notna(), pa.estimated_woba_using_speedangle, pa.woba_value)
    pa["s_"], pa["t_"] = (pa.stand == "R").astype(int), (pa.p_throws == "R").astype(int)
    games = []
    npitch = df.groupby(["game_pk", "pitcher"]).size()
    for pk, gp in pa.groupby("game_pk", sort=False):
        f, last = gp.iloc[0], gp.iloc[-1]
        g = {"pk": int(pk), "date": f.game_date, "type": f.game_type, "home": f.home_team, "away": f.away_team}
        for side, tb in (("away", "Top"), ("home", "Bot")):
            x = gp[gp.inning_topbot == tb]
            opp = "home" if side == "away" else "away"
            g[f"lu_{side}"] = [(int(b), int(v)) for b, v in x.drop_duplicates("batter")[["batter", "s_"]].head(9).values]
            g[f"sp_{opp}"] = {"id": int(x.iloc[0].pitcher), "t": int(x.iloc[0].t_)}
        games.append((g, gp))
    fin = df.groupby("game_pk").tail(1).set_index("game_pk")
    br = base_rates(df)
    S, rows, post = State(), [], []
    by_date = defaultdict(list)
    for g, gp in games:
        by_date[g["date"]].append((g, gp))
    for date in sorted(by_date):
        if date >= "2026-05-01":
            for g, _ in by_date[date]:
                if min(len(g["lu_home"]), len(g["lu_away"])) < 9:
                    continue
                p, ra, rh = sim_game(S, g, br, g["pk"])
                h, a, sph, spa = g["home"], g["away"], g["sp_home"]["id"], g["sp_away"]["id"]
                lgw = S.wsum / S.wn
                st = lambda t: S.shrunk(S.gp, t, 40)
                spl = lambda t, d: (d[t][1] / d[t][0] - S.gp[t][1] / S.gp[t][0]) * d[t][0] / (d[t][0] + 60) if d[t][0] else 0.0
                pen3 = lambda t: sum(n for dd, n in S.penlog[t] if 0 < (pd.Timestamp(date) - pd.Timestamp(dd)).days <= 3)
                bvp = lambda lu, sp: np.mean([S.bvp[(b, sp)][1] / (S.bvp[(b, sp)][0] + 100) for b, _ in lu])
                row = {"pk": g["pk"], "date": date, "type": g["type"], "home": h, "away": a, "p_sim": p, "ra": ra, "rh": rh,
                       "sp_xwoba": S.shrunk(S.xw, spa, 200, lgw) - S.shrunk(S.xw, sph, 200, lgw),
                       "sp_stuff": S.shrunk(S.stuff, sph, 300, 100) - S.shrunk(S.stuff, spa, 300, 100),
                       "strength": st(h) - st(a), "rest": (pen3(a) - pen3(h)) / 100,
                       "split": spl(h, S.home) - spl(a, S.away),
                       "h2h_team": S.h2h[(h, a)][1] / (S.h2h[(h, a)][0] + 20),
                       "h2h_bvp": bvp(g["lu_home"], spa) - bvp(g["lu_away"], sph)}
                fr = fin.loc[g["pk"]]
                row["y"] = int(fr.post_home_score > fr.post_away_score)
                row["ah"], row["hh"] = int(fr.post_away_score), int(fr.post_home_score)
                if g["type"] != "R":                  # what each piece is worth, for the playoff breakdowns
                    for k in range(8):
                        on = tuple(c for j, c in enumerate(("sp", "lu", "pen")) if k >> j & 1)
                        row[f"c{k}"] = sim_game(S, g, br, g["pk"], on + ("park",))[0]
                    row["sph"], row["spa"] = sph, spa
                rows.append(row)
        for g, gp in by_date[date]:                   # only now learn from this date
            fr = fin.loc[g["pk"]]
            h, a, rd = g["home"], g["away"], float(fr.post_home_score - fr.post_away_score)
            tot = int(fr.post_home_score + fr.post_away_score)
            for b, p_, c, s_, t_, w, xw in zip(gp.batter, gp.pitcher, gp.cls, gp.s_, gp.t_, gp.woba_value, gp.xwv):
                S.bat[b][c] += 1; S.pit[p_][c] += 1; S.hand[s_, t_, c] += 1
                if w == w:
                    S.wsum += w; S.wn += 1
                    q = S.bvp[(b, p_)]; q[0] += 1; q[1] += w - 0.32
                if xw == xw:
                    q = S.xw[p_]; q[0] += 1; q[1] += xw
            for side, tb in (("home", "Top"), ("away", "Bot")):
                x = gp[gp.inning_topbot == tb]
                sp = g[f"sp_{side}"]["id"]
                S.bf[sp].append(int((x.pitcher == sp).sum()))
                pn, t = x[x.pitcher != sp], g[side]
                for c in pn.cls:
                    S.pen[t][c] += 1
                S.penlog[t].append((date, int(sum(npitch.get((g["pk"], q), 0) for q in pn.pitcher.unique()))))
                for pid in x.pitcher.unique():
                    if (g["pk"], pid) in stuff_g.index:
                        v = stuff_g.loc[(g["pk"], pid)]; q = S.stuff[pid]; q[0] += v["size"]; q[1] += v["sum"]
            for t, d in ((h, rd), (a, -rd)):
                S.gp[t][0] += 1; S.gp[t][1] += d
            S.home[h][0] += 1; S.home[h][1] += rd; S.away[a][0] += 1; S.away[a][1] -= rd
            S.rh[h][0] += 1; S.rh[h][1] += tot; S.rr[a][0] += 1; S.rr[a][1] += tot
            S.h2h[(h, a)][0] += 1; S.h2h[(h, a)][1] += rd; S.h2h[(a, h)][0] += 1; S.h2h[(a, h)][1] -= rd
        if date == "2026-09-27":
            ratings = export_ratings(S, df, games, br)
    F = pd.DataFrame(rows)
    F.to_parquet(CACHE)
    (RAW / "predict_ratings.json").write_text(json.dumps(ratings))
    return F, ratings


def export_ratings(S, df, games, br):
    """End-of-regular-season ratings for the matchup tool: 30 teams, usual lineups, starters."""
    reg = df[df.game_type == "R"]
    pa = reg[reg.events.map(CMAP).notna()]
    sep = pa[pa.game_date >= "2026-09-01"]
    nm = reg.drop_duplicates("pitcher").set_index("pitcher").player_name
    starts = defaultdict(list)
    for g, _ in games:
        if g["type"] == "R":
            for s in ("home", "away"):
                starts[g[f"sp_{s}"]["id"]].append((g["date"], g[s], g[f"sp_{s}"]["t"]))
    R4 = lambda a: [round(float(x), 4) for x in a]
    T = {}
    for t in sorted(reg.home_team.unique()):
        bt = np.where(sep.inning_topbot == "Top", sep.away_team, sep.home_team)
        order = sep[bt == t].batter.value_counts().head(9).index
        sps = [(p, v) for p, v in starts.items() if sorted(v)[-1][1] == t and len(v) >= 8 and sorted(v)[-1][0] >= "2026-08-15"]
        sps.sort(key=lambda x: -len(x[1]))
        bats = []
        for b in order:
            st = pa[pa.batter == b].groupby("p_throws").stand.agg(lambda x: x.mode().iat[0]).to_dict()
            alt = next(iter(st.values()))
            bats.append({"id": int(b), "s": [int(st.get("L", alt) == "R"), int(st.get("R", alt) == "R")], "r": R4(S.rate(S.bat[b], KB))})
        T[t] = {"bats": bats, "pen": R4(S.rate(S.pen[t], KP * 2)), "park": round(S.park(t) ** 0.5, 4), "str": round(S.shrunk(S.gp, t, 40), 4),
                "sp": [{"id": int(p), "n": nm[p], "t": v[-1][2], "r": R4(S.rate(S.pit[p], KP)), "bf": round(S.starter_bf(p), 1),
                        "gs": len(v), "xw": round(S.shrunk(S.xw, p, 200, S.wsum / S.wn), 4), "st": round(S.shrunk(S.stuff, p, 300, 100), 2)}
                       for p, v in sps[:6]]}
    return {"lg": R4(S.lg()), "inter": [[R4(S.inter(s, t)) for t in (0, 1)] for s in (0, 1)], "br": br, "bf": BF_MEAN, "bfsd": BF_SD, "teams": T}


# ------------------------------------------------------------------ stack + validation
def logit(p):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


def design(F, cols):
    return np.column_stack([logit(F.p_sim.values)] + [F[c].values for c in cols])


class Stack:
    def __init__(self, F, cols):
        self.cols = cols
        X = design(F, cols)
        self.sd = np.r_[1.0, X[:, 1:].std(0)] if cols else np.ones(1)
        self.m = LogisticRegression(C=1.0, max_iter=1000).fit(X / self.sd, F.y.values)
        self.coef = self.m.coef_[0] / self.sd
        self.b0 = float(self.m.intercept_[0])

    def predict(self, F):
        return 1 / (1 + np.exp(-(self.b0 + design(F, self.cols) @ self.coef)))


def walk(F, cols):
    """Walk-forward log loss inside May-July."""
    P, Y = [], []
    for cut, end in (("2026-06-01", "2026-07-01"), ("2026-07-01", "2026-08-01")):
        te = F[(F.date >= cut) & (F.date < end)]
        P.append(Stack(F[F.date < cut], cols).predict(te)); Y.append(te.y.values)
    return log_loss(np.concatenate(Y), np.concatenate(P))


def score(y, p):
    return {"n": int(len(y)), "brier": round(brier_score_loss(y, p), 4), "ll": round(log_loss(y, p, labels=[0, 1]), 4),
            "acc": round(float(((p > 0.5) == (y == 1)).mean()), 4), "right": int(((p > 0.5) == (y == 1)).sum())}


def boot_diff(y, p, q, n=4000):
    """95% interval for Brier(p) - Brier(q) over resampled games."""
    d = (p - y) ** 2 - (q - y) ** 2
    rng = np.random.default_rng(1)
    b = d[rng.integers(0, len(d), (n, len(d)))].mean(1)
    return [round(float(d.mean()), 4)] + [round(float(x), 4) for x in np.percentile(b, [2.5, 97.5])]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true")
    a = ap.parse_args()
    if CACHE.exists() and not a.rebuild:
        F, ratings = pd.read_parquet(CACHE), json.loads((RAW / "predict_ratings.json").read_text())
    else:
        F, ratings = build(pd.read_parquet(RAW / "statcast_2026.parquet"))
    R = F[F.type == "R"]
    tr, te = R[R.date < "2026-08-01"], R[R.date >= "2026-08-01"]
    po = F[F.type != "R"]

    base = walk(tr, [])
    abl, keep = {}, []
    for k, cols in ADDONS.items():
        d = walk(tr, cols) - base
        abl[k] = {"dll": round(d, 5), "kept": bool(d < -KEEP)}
        if d < -KEEP:
            keep += cols
    if len(keep) > 1 and walk(tr, keep) >= min(base, *(base + abl[k]["dll"] for k in ADDONS)):   # together no better: best single
        keep = ADDONS[min(abl, key=lambda k: abl[k]["dll"])]
        for k in abl:
            abl[k]["kept"] = ADDONS[k] == keep
    print("selection (May-July only): base", round(base, 5), abl, "-> keep", keep)

    M = Stack(tr, keep)
    pt, hb = M.predict(te), np.full(len(te), tr.y.mean())
    M2 = Stack(R, keep)
    pp, hp = M2.predict(po), np.full(len(po), R.y.mean())
    V = {"train": [int(len(tr)), "May-Jul"], "keep": keep, "ablation": abl, "home_rate": round(float(tr.y.mean()), 4),
         "test": score(te.y.values, pt), "test_home": score(te.y.values, hb), "test_vs_home": boot_diff(te.y.values, pt, hb),
         "post": score(po.y.values, pp), "post_home": score(po.y.values, hp),
         "sim_rpg": [round(float(R.ra.mean()), 2), round(float(R.rh.mean()), 2)], "act_rpg": [round(float(R.ah.mean()), 2), round(float(R.hh.mean()), 2)],
         "spread": [round(float(x), 3) for x in np.percentile(pt, [5, 50, 95])], "h2h_test": {}}
    for k in ("h2h_team", "h2h_bvp"):                 # what head-to-head would have done on the test games, reported either way
        q = Stack(tr, list(dict.fromkeys(keep + ADDONS[k]))).predict(te)
        V["h2h_test"][k] = round(brier_score_loss(te.y.values, q) - brier_score_loss(te.y.values, Stack(tr, [c for c in keep if c != k]).predict(te)), 5)
    qs = np.quantile(pt, np.linspace(0, 1, 6)); ix = np.clip(np.searchsorted(qs, pt, "right") - 1, 0, 4)
    V["calib"] = [[round(float(pt[ix == i].mean()), 3), round(float(te.y.values[ix == i].mean()), 3), int((ix == i).sum())] for i in range(5)]
    print(json.dumps(V, indent=1))

    names = {g["pk"]: g for g in json.loads((DATA / "games.js").read_text(encoding="utf-8").split("=", 1)[1].rstrip().rstrip(";"))}
    picks = []
    for (_, r), p in zip(po.iterrows(), pp):
        g = names[int(r.pk)]
        v = [logit(r[f"c{k}"]) * M2.coef[0] for k in range(8)]      # Shapley split over sp / lu / pen
        sh = lambda j: sum({0: 2, 1: 1, 2: 2}[bin(k).count("1")] / 6 * (v[k | 1 << j] - v[k]) for k in range(8) if not k >> j & 1)
        parts = {"sp": sh(0), "lu": sh(1), "pen": sh(2), "home": M2.b0 + v[0]}
        for c, w in zip(keep, M2.coef[1:]):
            parts[c] = w * r[c]
        tot = logit(p)
        scale = (p - 0.5) / tot if abs(tot) > 1e-6 else 0.25
        picks.append({"pk": int(r.pk), "date": r.date, "desc": g["desc"], "away": g["teams"]["away"]["abbr"], "home": g["teams"]["home"]["abbr"],
                      "spa": int(r.spa), "sph": int(r.sph), "p": round(float(p), 3), "f": g["final"], "y": int(r.y),
                      "parts": {k: round(float(x * scale), 4) for k, x in parts.items()}})
        assert g["final"] == [int(r.ah), int(r.hh)], g
        assert abs(sum(parts.values()) - tot) < 0.02, (sum(parts.values()), tot)
    out = {"V": V, "picks": picks, "R": ratings, "stack": {"b0": round(M2.b0, 5), "coef": [round(float(x), 5) for x in M2.coef], "cols": keep}}
    (DATA / "predict.js").write_text("window.RS_MLB_PREDICT=" + json.dumps(out, separators=(",", ":")) + ";\n", encoding="utf-8")


if __name__ == "__main__":
    main()
