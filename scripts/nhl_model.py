"""NHL game model: expected goals (xG), team ratings by manpower, goalies, schedule spots, then every final score.

  python scripts/nhl_model.py        # fit on 2022-23 / 2023-24, backtest 2024-25 and 2025-26, write ../raw/nhl/model.json

How a game is built (home team shown; the away side is the same with the roles swapped):
  5-on-5 xG   = home's 5v5 attack x away's 5v5 defense, per minute, over the expected 5v5 minutes
  power play  = home's PP attack x away's penalty kill, over the PP minutes (home draws penalties x away takes them)
  finishing   = home's goals per xG (pulled hard toward league average)
  goalie      = away starter's goals allowed per xG faced (pulled toward league average)
  schedule    = home ice, back-to-backs (team and goalie), rest days, time-zone travel: a Poisson model fit on 2023-24
Regulation goals are Poisson; empty-net goals, 3-on-3 overtime and the shootout come from how often they happened in 2023-24.
"""
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parents[1]
RAW = HERE.parent / "raw" / "nhl"
XG_SEASONS, FIT, TEST = (2022, 2023), 2023, (2024, 2025)
ALIAS = {"ARI": "UTA"}                                   # Arizona moved to Utah in 2024
TZ = {**{t: 0 for t in "BOS BUF DET FLA MTL OTT TBL TOR CAR CBJ NJD NYI NYR PHI PIT WSH".split()},
      **{t: -1 for t in "CHI DAL MIN NSH STL WPG".split()},
      **{t: -2 for t in "COL CGY EDM UTA".split()},
      **{t: -3 for t in "ANA LAK SJS SEA VAN VGK".split()}}
TYPES = ["wrist", "snap", "slap", "backhand", "tip-in", "deflected", "wrap-around"]
MAXG = 16
# rating settings (chosen on 2023-24 only, see tune())
P0 = {"K_ev": 900.0, "K_pp": 600.0, "K_pen": 8.0, "K_fin": 150.0, "K_gl": 60.0, "decay": 0.985, "carry": 0.45}


def team(t):
    return ALIAS.get(t, t)


def load(seasons):
    G = []
    for s in seasons:
        d = RAW / "games" / str(s)
        for f in sorted(d.glob("*.json")) if d.exists() else []:
            g = json.loads(f.read_text())
            g["season"], g["home"], g["away"] = s, team(g["home"]), team(g["away"])
            for x in g["shots"]:
                x[2] = team(x[2]) if x[2] else x[2]
            for x in g["sk"]:
                x[1] = team(x[1])
            for x in g["gl"]:
                x[1] = team(x[1])
            G.append(g)
    G.sort(key=lambda g: (g["start"], g["id"]))
    return G


def side(code, is_home):
    """situationCode 'aGaS hS hG' -> (own skaters, opp skaters, own goalie in, opp goalie in)."""
    if not code or len(code) != 4:
        return 5, 5, 1, 1
    ag, as_, hs, hg = (int(c) for c in code)
    return (hs, as_, hg, ag) if is_home else (as_, hs, ag, hg)


# ------------------------------------------------------------------ expected goals
def shot_table(G):
    rows = []
    for g in G:
        last = {}
        for per, t, tm, kind, shooter, x, y, typ, code, goalie, _ in g["shots"]:
            if tm is None:
                continue
            ih = tm == g["home"]
            own, opp, og, eg = side(code, ih)
            reb = int(tm in last and last[tm][0] == per and 0 <= t - last[tm][1] <= 3)
            last[tm] = (per, t)
            if kind == "B" or x is None or y is None or per > 4:
                continue
            dx, dy = 89 - abs(x), y
            rows.append((g["id"], g["season"], per, t, tm, ih, kind == "G", shooter, goalie, math.hypot(dx, dy),
                         abs(math.degrees(math.atan2(dy, dx))) if dx != 0 else 90.0, typ or "", reb, own - opp, eg == 0))
    return pd.DataFrame(rows, columns=["gid", "season", "per", "t", "team", "home", "goal", "shooter", "goalie", "dist", "angle",
                                       "type", "reb", "adv", "en"])


def xg_design(S):
    d = np.clip(S.dist.values, 1, 100)
    X = [np.log(d), d / 30, (d / 30) ** 2, S.angle.values / 45, (S.angle.values / 45) ** 2, S.reb.values,
         (S.adv.values > 0).astype(float), (S.adv.values < 0).astype(float), S.reb.values * np.log(d)]
    X += [(S.type.values == t).astype(float) for t in TYPES]
    return np.column_stack(X)


def fit_xg(S):
    from sklearn.linear_model import LogisticRegression
    T = S[S.season.isin(XG_SEASONS) & ~S.en]
    m = LogisticRegression(C=10.0, max_iter=2000).fit(xg_design(T), T.goal.values)
    return {"coef": m.coef_[0].tolist(), "b": float(m.intercept_[0])}


def xg(S, X):
    z = X["b"] + xg_design(S) @ np.array(X["coef"])
    return 1 / (1 + np.exp(-z))


# ------------------------------------------------------------------ one row per team per game
def game_table(G, S):
    """What happened in each game, from each team's side, plus the schedule facts known before it."""
    agg = S[~S.en].groupby(["gid", "team", "adv"]).agg(xg=("xg", "sum"), g=("goal", "sum"))
    rows = []
    for g in G:
        st = g.get("str") or {}
        for ih, tm, op in ((1, g["home"], g["away"]), (0, g["away"], g["home"])):
            ev = pp = sh = 0
            for code, sec in st.items():
                own, opp, og, eg = side(code, ih)
                if og and eg:
                    if own == opp:
                        ev += sec
                    elif own > opp:
                        pp += sec
                    else:
                        sh += sec
            def a(adv_test, col):
                tot = 0.0
                for adv in (-2, -1, 0, 1, 2):
                    if adv_test(adv) and (g["id"], tm, adv) in agg.index:
                        tot += float(agg.loc[(g["id"], tm, adv), col])
                return tot
            reg = [x for x in g["shots"] if x[3] == "G" and x[0] <= 3 and x[2] == tm]
            reg_ne = sum(side(x[8], ih)[3] == 1 for x in reg)
            gls = [x for x in g["gl"] if x[1] == tm]
            starter = next((x[0] for x in gls if x[7]), max(gls, key=lambda x: x[3])[0] if gls else None)
            rows.append({"gid": g["id"], "season": g["season"], "date": g["date"], "start": g["start"], "team": tm, "opp": op, "home": ih,
                         "gf": g["hs"] if ih else g["as"], "ga": g["as"] if ih else g["hs"], "last": g["last"],
                         "ev_sec": ev, "pp_sec": pp, "sh_sec": sh,
                         "ev_xgf": a(lambda v: v == 0, "xg"), "pp_xgf": a(lambda v: v > 0, "xg"), "sh_xgf": a(lambda v: v < 0, "xg"),
                         "xgf": a(lambda v: True, "xg"), "gf_ne": a(lambda v: True, "g"),
                         "reg_ne": reg_ne, "reg_en": len(reg) - reg_ne, "starter": starter})
    T = pd.DataFrame(rows)
    T["date"] = pd.to_datetime(T.date)
    o = T[["gid", "team", "ev_xgf", "pp_xgf", "xgf", "gf_ne", "starter", "ev_sec", "pp_sec"]].rename(
        columns={"team": "opp", "ev_xgf": "ev_xga", "pp_xgf": "pk_xga", "xgf": "xga", "gf_ne": "ga_ne", "starter": "opp_starter",
                 "ev_sec": "_e", "pp_sec": "_p"})
    T = T.merge(o.drop(columns=["_e", "_p"]), on=["gid", "opp"])
    T = T.sort_values(["start", "gid", "home"]).reset_index(drop=True)
    # schedule: back-to-back, rest, time zones moved since the last game (by where the last game was played)
    T["venue"] = np.where(T.home == 1, T.team, T.opp)
    T["prev_date"] = T.groupby(["season", "team"]).date.shift()
    T["prev_venue"] = T.groupby(["season", "team"]).venue.shift()
    T["rest"] = (T.date - T.prev_date).dt.days.fillna(4).clip(upper=4)
    T["b2b"] = (T.rest == 1).astype(int)
    T["tz"] = [abs(TZ.get(v, 0) - TZ.get(p, TZ.get(v, 0))) if isinstance(p, str) else 0 for v, p in zip(T.venue, T.prev_venue)]
    gs = T[["season", "team", "date", "starter"]].copy()
    gs["date"] = gs.date + pd.Timedelta(days=1)
    gs = gs.rename(columns={"team": "opp", "starter": "opp_starter"}).assign(opp_g_b2b=1)
    T = T.merge(gs, on=["season", "opp", "date", "opp_starter"], how="left")
    T["opp_g_b2b"] = T.opp_g_b2b.fillna(0).astype(int)
    T = T.drop_duplicates(["gid", "team"]).sort_values(["start", "gid", "home"]).reset_index(drop=True)
    for c in ("b2b", "rest", "tz"):
        m = T[["gid", "team", c]].rename(columns={"team": "opp", c: "opp_" + c})
        T = T.merge(m, on=["gid", "opp"])
    return T.sort_values(["start", "gid", "home"]).reset_index(drop=True)


# ------------------------------------------------------------------ ratings, updated game by game
COLS = ["ev_sec", "ev_xgf", "ev_xga", "pp_sec", "pp_xgf", "sh_sec", "pk_xga", "gp", "xgf", "gf_ne"]


class Ratings:
    def __init__(self, P=P0):
        self.P, self.t, self.gk = P, {}, {}
        self.lg = None

    def season_break(self):
        for k in self.t:
            self.t[k] *= self.P["carry"]
        for k in self.gk:
            self.gk[k] *= 0.7

    def league(self):
        if not self.t:
            return None
        A = np.sum(list(self.t.values()), axis=0)
        c = dict(zip(COLS, A))
        if c["ev_sec"] < 1:
            return None
        return {"ev": c["ev_xgf"] / c["ev_sec"] * 3600, "pp": c["pp_xgf"] / max(c["pp_sec"], 1) * 3600,
                "pp_min": c["pp_sec"] / max(c["gp"], 1) / 60, "fin": c["gf_ne"] / max(c["xgf"], 1e-9)}

    def team(self, tm, lg):
        c = dict(zip(COLS, self.t.get(tm, np.zeros(len(COLS)))))
        P = self.P
        kev, kpp = P["K_ev"], P["K_pp"]
        return {"ev_o": (c["ev_xgf"] + lg["ev"] * kev / 3600) / (c["ev_sec"] + kev) * 3600,
                "ev_d": (c["ev_xga"] + lg["ev"] * kev / 3600) / (c["ev_sec"] + kev) * 3600,
                "pp_o": (c["pp_xgf"] + lg["pp"] * kpp / 3600) / (c["pp_sec"] + kpp) * 3600,
                "pk_d": (c["pk_xga"] + lg["pp"] * kpp / 3600) / (c["sh_sec"] + kpp) * 3600,
                "draw": (c["pp_sec"] / 60 + lg["pp_min"] * P["K_pen"]) / (c["gp"] + P["K_pen"]),
                "take": (c["sh_sec"] / 60 + lg["pp_min"] * P["K_pen"]) / (c["gp"] + P["K_pen"]),
                "fin": (c["gf_ne"] + P["K_fin"] * lg["fin"]) / (c["xgf"] + P["K_fin"]) / lg["fin"], "gp": c["gp"]}

    def goalie(self, pid, lg):
        x = self.gk.get(pid, np.zeros(3))
        return (x[1] + self.P["K_gl"] * lg["fin"]) / (x[0] + self.P["K_gl"]) / lg["fin"], x

    def add(self, r):
        d = self.P["decay"]
        v = np.array([r.ev_sec, r.ev_xgf, r.ev_xga, r.pp_sec, r.pp_xgf, r.sh_sec, r.pk_xga, 1, r.xgf, r.gf_ne], float)
        self.t[r.team] = self.t.get(r.team, np.zeros(len(COLS))) * d + v
        if r.opp_starter:
            self.gk[r.opp_starter] = self.gk.get(r.opp_starter, np.zeros(3)) * 0.995 + np.array([r.xgf, r.gf_ne, 1])


def expected(A, B, ga, lg, off=()):
    """Team A's expected regulation goals (empty nets aside) against team B and goalie factor ga.
    off: parts switched to league average, for the "what moves it" chips."""
    o = {k: (lg["ev"] if k.startswith("ev") else lg["pp"] if k in ("pp_o", "pk_d") else lg["pp_min"] if k in ("draw", "take") else 1.0)
         for k in ("ev_o", "ev_d", "pp_o", "pk_d", "draw", "take", "fin")}
    a = {k: (o[k] if (("5v5" in off and k.startswith("ev")) or ("pp" in off and k in ("pp_o", "pk_d", "draw", "take"))
                       or ("fin" in off and k == "fin")) else A[k]) for k in o}
    b = {k: (o[k] if (("5v5" in off and k.startswith("ev")) or ("pp" in off and k in ("pp_o", "pk_d", "draw", "take"))) else B[k]) for k in o}
    if "goalie" in off:
        ga = 1.0
    pp_min = a["draw"] * b["take"] / lg["pp_min"]
    sh_min = b["draw"] * a["take"] / lg["pp_min"]
    ev_min = max(60 - pp_min - sh_min - 1.5, 30)
    x = a["ev_o"] * b["ev_d"] / lg["ev"] * ev_min / 60 + a["pp_o"] * b["pk_d"] / lg["pp"] * pp_min / 60 + 0.1 * sh_min / 60 * lg["ev"]
    return x * lg["fin"] * a["fin"] * ga, {"ev_min": ev_min, "pp_min": pp_min}


SCHED = ["home", "b2b", "opp_b2b", "rest2", "opp_rest2", "tz", "opp_tz"]   # goalie back-to-back was tested: too rare (about 2% of starts) to measure


def sched_x(r):
    return np.array([r["home"], r["b2b"], r["opp_b2b"], float(r["rest"] >= 3), float(r["opp_rest"] >= 3),
                     min(r["tz"], 3), min(r["opp_tz"], 3)], float)


def walk(T, P=P0, seasons=None, start_ratings=None):
    """Pre-game expected goals for every team-game, updating ratings one date at a time (nothing from later)."""
    R = start_ratings or Ratings(P)
    out, cur = [], None
    for (season, date), day in T.groupby(["season", "date"], sort=True):
        if seasons is not None and season > max(seasons):
            break
        if cur is not None and season != cur:
            R.season_break()
        cur = season
        lg = R.league()
        if lg is not None and (seasons is None or season in seasons):
            for _, r in day.iterrows():
                A, B = R.team(r.team, lg), R.team(r.opp, lg)
                gf, _ = R.goalie(r.opp_starter, lg)
                base, _ = expected(A, B, gf, lg)
                out.append({"gid": r.gid, "team": r.team, "base": base, "gk": gf, "gpA": A["gp"], "gpB": B["gp"], **{k: r[k] for k in (
                    "season", "home", "reg_ne", "reg_en", "gf", "ga", "last", "b2b", "opp_b2b", "opp_g_b2b", "rest", "opp_rest", "tz", "opp_tz")}})
        for _, r in day.iterrows():
            R.add(r)
    return pd.DataFrame(out), R


def fit_sched(W):
    """Poisson model: log(goals) = b0 + b1 log(base) + schedule effects, fit on regulation non-empty-net goals."""
    from sklearn.linear_model import PoissonRegressor
    X = np.column_stack([np.log(W.base.values)] + [np.array([sched_x(r) for r in W.to_dict("records")])])
    m = PoissonRegressor(alpha=1e-4, max_iter=1000).fit(X, W.reg_ne.values)
    return {"b0": float(m.intercept_), "b1": float(m.coef_[0]), "sched": dict(zip(SCHED, map(float, m.coef_[1:])))}


def lam(base, x, M, off=()):
    s = M["sched"]
    z = M["b0"] + M["b1"] * math.log(base)
    for k, v in zip(SCHED, x):
        if ("home" in off and k == "home") or ("rest" in off and k != "home"):
            continue
        z += s[k] * v
    return math.exp(z)


def extras(W):
    """Empty-net goals by regulation lead, overtime and shootout rates (from the fit season)."""
    H = W[W.home == 1]
    A = W[W.home == 0].set_index("gid")
    en = {}
    for m in (1, 2, 3):
        ks = []
        for _, r in H.iterrows():
            a = A.loc[r.gid]
            d = r.reg_ne - a.reg_ne
            if abs(d) == m or (m == 3 and abs(d) >= 3):
                ks.append(int(r.reg_en if d > 0 else a.reg_en))
        c = np.bincount(np.clip(ks, 0, 2), minlength=3) / max(len(ks), 1)
        en[m] = c.tolist()
    tied = H[H["last"].isin(["OT", "SO"])]
    ot = float((tied["last"] == "OT").mean())
    so = tied[tied["last"] == "SO"]
    return {"en": en, "ot_decided": ot, "so_home": float((so.gf > so.ga).mean()) if len(so) else 0.5}


def score_grid(lh, la, E):
    """Every final score (away, home) and its chance: regulation Poisson, empty nets, then OT/shootout (+1 to the winner)."""
    k = np.arange(MAXG)
    ph = np.exp(-lh) * lh ** k / np.array([math.factorial(i) for i in k])
    pa = np.exp(-la) * la ** k / np.array([math.factorial(i) for i in k])
    reg = np.outer(pa, ph)                        # [away, home]
    # independent Poisson goals give too few ties (real games stay close more often); boost the diagonal
    reg[np.diag_indices(MAXG)] *= E.get("tie", 1.0)
    reg /= reg.sum()
    F = np.zeros((MAXG + 3, MAXG + 3))
    p_ot = 0.0
    p_home_ot = lh / (lh + la)
    for a in range(MAXG):
        for h in range(MAXG):
            p = reg[a, h]
            d = h - a
            if d == 0:
                p_ot += p
                ph_ = E["ot_decided"] * p_home_ot + (1 - E["ot_decided"]) * E["so_home"]
                F[a, h + 1] += p * ph_
                F[a + 1, h] += p * (1 - ph_)
            else:
                en = E["en"][str(min(abs(d), 3))] if isinstance(next(iter(E["en"])), str) else E["en"][min(abs(d), 3)]
                for j, q in enumerate(en):
                    if d > 0:
                        F[a, h + j] += p * q
                    else:
                        F[a + j, h] += p * q
    return F, p_ot


def summarize(F, p_ot):
    a_, h_ = np.indices(F.shape)
    mar, tot = h_ - a_, h_ + a_
    p = float(F[mar > 0].sum())
    return {"p": p, "ot": p_ot, "home_m15": float(F[mar >= 2].sum()), "away_p15": float(F[mar >= -1].sum()),
            "exp": [float((F * a_).sum()), float((F * h_).sum())], "F": F}


def fit_tie(W, M):
    """Tie boost so the share of games tied after regulation matches the fit season."""
    H = W[W.home == 1].set_index("gid")
    A = W[W.home == 0].set_index("gid")
    pt, act = [], []
    for gid, r in H.iterrows():
        a = A.loc[gid]
        _, p = score_grid(lam(r.base, sched_x(r), M), lam(a.base, sched_x(a), M), {**M["extras"], "tie": 1.0})
        pt.append(p)
        act.append(int(r["last"] != "REG"))
    pt, target = np.array(pt), float(np.mean(act))
    lo, hi = 1.0, 3.0
    for _ in range(40):
        d = (lo + hi) / 2
        if np.mean(d * pt / (1 - pt + d * pt)) < target:
            lo = d
        else:
            hi = d
    print("tie boost", round(d, 3), "ties", round(float(pt.mean()), 3), "->", round(target, 3))
    return d


def backtest(T, M, X):
    W, _ = walk(T, M["P"], seasons=set(TEST))
    out = {}
    for s in TEST:
        Ws = W[W.season == s]
        H = Ws[Ws.home == 1].set_index("gid")
        A = Ws[Ws.home == 0].set_index("gid")
        ps, ys, tots, act, pl, cov, ot, ota = [], [], [], [], [], [], [], []
        for gid, r in H.iterrows():
            a = A.loc[gid]
            lh = lam(r.base, sched_x(r), M)
            la = lam(a.base, sched_x(a), M)
            S_ = summarize(*score_grid(lh, la, M["extras"]))
            ps.append(S_["p"]); ys.append(int(r.gf > r.ga))
            fav = S_["p"] >= 0.5
            pl.append(S_["home_m15"] if fav else 1 - S_["away_p15"]); cov.append(int((r.gf - r.ga >= 2) if fav else (r.ga - r.gf >= 2)))
            ot.append(S_["ot"]); ota.append(int(r["last"] != "REG"))
            tots.append(sum(S_["exp"])); act.append(r.gf + r.ga)
        ps, ys = np.array(ps), np.array(ys)
        hr = ys.mean()
        out[str(s)] = {"n": int(len(ys)), "brier": round(float(((ps - ys) ** 2).mean()), 4),
                       "brier_home": round(float(((hr - ys) ** 2).mean()), 4),
                       "logloss": round(float(-(ys * np.log(ps) + (1 - ys) * np.log(1 - ps)).mean()), 4),
                       "right": round(float(((ps > 0.5) == ys).mean()), 4),
                       "puck_line": [round(float(np.mean(pl)), 3), round(float(np.mean(cov)), 3)], "ot": [round(float(np.mean(ot)), 3), round(float(np.mean(ota)), 3)],
                       "total_bias": round(float(np.mean(tots) - np.mean(act)), 3), "total_mae": round(float(np.mean(np.abs(np.array(tots) - act))), 3),
                       "calib": [[round(float(ps[(ps >= lo) & (ps < lo + 0.1)].mean()), 3), round(float(ys[(ps >= lo) & (ps < lo + 0.1)].mean()), 3),
                                  int(((ps >= lo) & (ps < lo + 0.1)).sum())] for lo in np.arange(0.2, 0.8, 0.1) if ((ps >= lo) & (ps < lo + 0.1)).sum() > 20]}
    return out


def fit_season_score(T, P):
    """Poisson deviance of 2023-24 regulation goals with these rating settings (used to pick settings)."""
    W, _ = walk(T, P, seasons={FIT})
    M = fit_sched(W)
    mu = np.array([lam(r["base"], sched_x(r), M) for r in W.to_dict("records")])
    y = W.reg_ne.values
    return float(np.mean(2 * (np.where(y > 0, y * np.log(np.maximum(y, 1) / mu), 0) - (y - mu))))


def tune(T):
    best = (fit_season_score(T, P0), dict(P0))
    print("start", round(best[0], 5))
    for key, vals in (("K_ev", [400, 900, 1800, 3600]), ("decay", [0.97, 0.985, 0.995, 1.0]), ("carry", [0.25, 0.45, 0.7]),
                      ("K_pp", [300, 600, 1500]), ("K_fin", [50, 150, 500, 2000]), ("K_gl", [20, 60, 150, 400]), ("K_pen", [4, 8, 20])):
        for v in vals:
            P = {**best[1], key: float(v)}
            sc = fit_season_score(T, P)
            if sc < best[0] - 1e-6:
                best = (sc, P)
        print(key, best[1][key], round(best[0], 5), flush=True)
    return best[1]


def main():
    G = load(range(2022, 2026))
    print(len(G), "games")
    S = shot_table(G)
    X = fit_xg(S)
    S["xg"] = xg(S, X)
    from sklearn.metrics import roc_auc_score
    te = S[S.season.isin(TEST) & ~S.en]
    xg_test = {"auc": round(float(roc_auc_score(te.goal, te.xg)), 4), "xg": round(float(te.xg.sum()), 1), "goals": int(te.goal.sum()), "n": int(len(te))}
    print("xG on 2024-26:", xg_test)
    T = game_table(G, S)
    T.to_parquet(RAW / "team_games.parquet")
    S.to_parquet(RAW / "shots.parquet")
    P = tune(T)
    W, _ = walk(T, P, seasons={FIT})
    M = {"P": P, **fit_sched(W), "extras": extras(W), "xg": X, "xg_test": xg_test}
    M["extras"]["tie"] = fit_tie(W, M)
    M["test"] = backtest(T, M, X)
    print(json.dumps({k: v for k, v in M.items() if k not in ("xg",)}, indent=1))
    (RAW / "model.json").write_text(json.dumps(M))


if __name__ == "__main__":
    main()
