"""NHL skater projections: shots on goal, goals and points for one game.

  python scripts/nhl_players.py     # pick settings on 2023-24, backtest 2024-25 and 2025-26, write ../raw/nhl/players_model.json

For each skater:
  ice time  = his recent average (last 10 games), padded toward his position's average when he has few games
  shots     = his shots per minute (padded toward his position) x ice time x what tonight's opponent allows
              to his position (centers, left wings, right wings, defensemen) per minute
  goals     = shots x his shooting % (padded hard toward his position) x the opposing starter's goals per xG
  points    = his points per minute x ice time x what the opponent allows to his position
              x how many goals the game model expects his team to score tonight (vs an average team)
Shots follow a negative binomial (more spread than Poisson); goals and points are Poisson.
"""
import json
import math
from collections import defaultdict, deque
from pathlib import Path

import numpy as np
import pandas as pd

import nhl_model as N

RAW = N.RAW
POS = ["C", "L", "R", "D"]
PP0 = {"K_s": 150.0, "K_sh": 60.0, "K_p": 300.0, "K_d": 2500.0, "decay": 0.99, "carry": 0.6, "n_toi": 10}


def player_table(G):
    rows = []
    for g in G:
        for pid, tm, pos, name, toi, sog, gl, a, pts, ppg in g["sk"]:
            opp = g["away"] if tm == g["home"] else g["home"]
            rows.append((g["id"], g["season"], g["date"], g["start"], pid, tm, opp, int(tm == g["home"]), pos if pos in POS else "C",
                         name, toi, sog, gl, a, pts))
    P = pd.DataFrame(rows, columns=["gid", "season", "date", "start", "pid", "team", "opp", "home", "pos", "name", "toi", "sog", "g", "a", "pts"])
    return P[P.toi > 0].sort_values(["start", "gid"]).reset_index(drop=True)


class Book:
    """Running (decayed) totals: each skater's own numbers, and what each team allows to each position."""

    def __init__(self, P=PP0):
        self.P = P
        self.me = defaultdict(lambda: np.zeros(6))             # toi, sog, g, a, pts, gp
        self.toi = defaultdict(lambda: deque(maxlen=int(P["n_toi"])))
        self.vs = defaultdict(lambda: np.zeros(4))             # (team, pos): opp toi, sog, g, pts
        self.lgp = {p: np.zeros(6) for p in POS}
        self.pos, self.name, self.team = {}, {}, {}

    def season_break(self):
        for k in self.me:
            self.me[k] *= self.P["carry"]
        for k in self.vs:
            self.vs[k] *= 0.5
        for p in POS:
            self.lgp[p] *= 0.5

    def lg(self, pos):
        x = self.lgp[pos]
        if x[0] < 1:
            base = {"D": (0.075, 0.045, 0.024), "C": (0.13, 0.105, 0.045)}.get(pos, (0.13, 0.105, 0.045))
            return {"sog": base[0], "sh": base[1], "pts": base[2], "toi": 21.0 if pos == "D" else 15.5}
        return {"sog": x[1] / x[0], "sh": x[2] / max(x[1], 1), "pts": x[4] / x[0], "toi": x[0] / max(x[5], 1)}

    def project(self, pid, pos, opp, goalie=1.0, env=1.0, toi=None):
        P, L = self.P, self.lg(pos)
        m = self.me[pid]
        recent = self.toi[pid]
        t = toi if toi is not None else (sum(recent) + 3 * L["toi"]) / (len(recent) + 3)
        sog_r = (m[1] + P["K_s"] * L["sog"]) / (m[0] + P["K_s"])
        sh = (m[2] + P["K_sh"] * L["sh"]) / (m[1] + P["K_sh"])
        pts_r = (m[4] + P["K_p"] * L["pts"]) / (m[0] + P["K_p"])
        v = self.vs[(opp, pos)]
        f_s = (v[1] + P["K_d"] * L["sog"]) / (v[0] + P["K_d"]) / L["sog"]
        f_p = (v[3] + P["K_d"] * L["pts"]) / (v[0] + P["K_d"]) / L["pts"]
        sog = sog_r * t * f_s
        return {"toi": t, "sog": sog, "g": sog * sh * goalie, "pts": pts_r * t * f_p * env, "f_s": f_s, "f_p": f_p, "gp": m[5]}

    def add(self, r):
        d = self.P["decay"]
        v = np.array([r.toi, r.sog, r.g, r.a, r.pts, 1.0])
        self.me[r.pid] = self.me[r.pid] * d + v
        self.toi[r.pid].append(r.toi)
        self.vs[(r.opp, r.pos)] = self.vs[(r.opp, r.pos)] * 0.995 + v[[0, 1, 2, 4]]
        self.lgp[r.pos] = self.lgp[r.pos] * 0.999 + v
        self.pos[r.pid], self.name[r.pid], self.team[r.pid] = r.pos, r.name, r.team


def walk(PT, ctx, P=PP0, seasons=None, book=None):
    """Projections before every skater-game (nothing from that date or later). ctx[(gid, team)] = (goalie factor, env)."""
    B = book or Book(P)
    out, cur = [], None
    for (season, date), day in PT.groupby(["season", "date"], sort=True):
        if seasons is not None and season > max(seasons):
            break
        if cur is not None and season != cur:
            B.season_break()
        cur = season
        if seasons is None or season in seasons:
            for r in day.itertuples():
                gk, env = ctx.get((r.gid, r.team), (1.0, 1.0))
                pr = B.project(r.pid, r.pos, r.opp, gk, env)
                naive = B.me[r.pid]
                out.append((r.gid, r.season, r.pid, r.pos, r.home, r.toi, r.sog, r.g, r.pts, pr["toi"], pr["sog"], pr["g"], pr["pts"], pr["gp"],
                            naive[1] / naive[5] if naive[5] else np.nan, naive[4] / naive[5] if naive[5] else np.nan,
                            naive[2] / naive[5] if naive[5] else np.nan))
        for r in day.itertuples():
            B.add(r)
    cols = ["gid", "season", "pid", "pos", "home", "toi", "sog", "g", "pts", "p_toi", "p_sog", "p_g", "p_pts", "gp", "n_sog", "n_pts", "n_g"]
    return pd.DataFrame(out, columns=cols), B


def nb_logpmf(k, mu, r):
    from scipy.special import gammaln
    p = r / (r + mu)
    return gammaln(k + r) - gammaln(r) - gammaln(k + 1) + r * np.log(p) + k * np.log1p(-p)


def pois_dev(y, mu):
    mu = np.maximum(mu, 1e-6)
    return float(np.mean(2 * (np.where(y > 0, y * np.log(np.maximum(y, 1e-9) / mu), 0) - (y - mu))))


def score(W):
    W = W[W.gp >= 5]
    return pois_dev(W.sog.values, W.p_sog.values) + pois_dev(W.pts.values, W.p_pts.values) + 3 * pois_dev(W.g.values, W.p_g.values)


def context(T, M):
    """(opposing starter's goal factor, scoring environment) for each team-game, from the game model's walk."""
    W, _ = N.walk(T, M["P"])
    lg_goals = W.groupby("season").reg_ne.mean().to_dict()
    return {(r["gid"], r["team"]): (r["gk"], N.lam(r["base"], N.sched_x(r), M) / lg_goals[r["season"]]) for r in W.to_dict("records")}


def tune(PT, ctx):
    best = (score(walk(PT, ctx, PP0, {N.FIT})[0]), dict(PP0))
    print("players start", round(best[0], 5))
    for key, vals in (("K_s", [25, 50, 150, 400]), ("K_sh", [20, 60, 200, 600]), ("K_p", [100, 300, 900]), ("K_d", [800, 2500, 8000]),
                      ("decay", [0.98, 0.99, 0.997]), ("carry", [0.3, 0.6, 0.9, 1.0])):
        for v in vals:
            P = {**best[1], key: float(v)}
            sc = score(walk(PT, ctx, P, {N.FIT})[0])
            if sc < best[0] - 1e-6:
                best = (sc, P)
        print(" ", key, best[1][key], round(best[0], 5), flush=True)
    return best[1]


def main():
    M = json.loads((RAW / "model.json").read_text())
    T = pd.read_parquet(RAW / "team_games.parquet")
    G = N.load(range(2022, 2026))
    PT = player_table(G)
    PT.to_parquet(RAW / "player_games.parquet")
    ctx = context(T, M)
    P = tune(PT, ctx)
    W, _ = walk(PT, ctx, P, {N.FIT})
    W = W[W.gp >= 5]
    cal = {k: float(W[k].sum() / W["p_" + k].sum()) for k in ("sog", "g", "pts")}
    # negative binomial spread for shots, by method of moments on the fit season
    mu = W.p_sog * cal["sog"]
    r_nb = float((mu ** 2).sum() / max(((W.sog - mu) ** 2 - mu).sum(), 1e-9))
    out = {"P": P, "cal": cal, "nb_r": r_nb, "test": {}}
    Wt, _ = walk(PT, ctx, P, set(N.TEST))
    Wt = Wt[(Wt.gp >= 5) & Wt.n_sog.notna()]
    for s in N.TEST:
        x = Wt[Wt.season == s]
        res = {"n": int(len(x))}
        for k in ("sog", "pts", "g"):
            p = x["p_" + k] * cal[k]
            res[k] = {"mae": round(float((p - x[k]).abs().mean()), 3), "mae_naive": round(float((x["n_" + k] - x[k]).abs().mean()), 3),
                      "dev": round(pois_dev(x[k].values, p.values), 4), "dev_naive": round(pois_dev(x[k].values, x["n_" + k].values), 4),
                      "bias": round(float((p - x[k]).mean()), 3)}
        # anytime goal and 1+ point: Brier vs the player's own per-game rate
        for k, col in (("goal1", "g"), ("point1", "pts")):
            p = 1 - np.exp(-x["p_" + col] * cal[col])
            pn = 1 - np.exp(-x["n_" + col])
            y = (x[col] > 0).astype(float)
            res[k] = {"brier": round(float(((p - y) ** 2).mean()), 4), "brier_naive": round(float(((pn - y) ** 2).mean()), 4)}
        # shots over 2.5: Brier vs the player's own per-game rate
        from scipy.stats import nbinom, poisson
        mu_ = x.p_sog * cal["sog"]
        p25 = 1 - nbinom.cdf(2, r_nb, r_nb / (r_nb + mu_))
        y = (x.sog >= 3).astype(float)
        res["sog_o25"] = {"brier": round(float(((p25 - y) ** 2).mean()), 4),
                          "brier_naive": round(float((((1 - poisson.cdf(2, x.n_sog)) - y) ** 2).mean()), 4)}
        out["test"][str(s)] = res
    print(json.dumps(out, indent=1))
    (RAW / "players_model.json").write_text(json.dumps(out))


if __name__ == "__main__":
    main()
