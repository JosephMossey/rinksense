"""Player-level NBA simulator, built from play-by-play, and its backtest.

  python scripts/nba_players.py          # build player games from history, backtest, write nba/data/players_model.js

Each possession: a player is picked to finish it (in proportion to his minutes and how much of the
offense he uses), and his own rates decide turnover / free-throw trip / two / three, make or miss.
Misses can be rebounded by a teammate (offense) or an opponent, both picked by minutes and rebounding
rate. Made shots can be assisted by a teammate. Team defense, home court and rest work as in the
team model (nba_model.py). Every simulated game produces a full box score.

Player rates = this season's counts + half of last season's counts + a fixed amount of league average.
Minutes = average of his last five games. The backtest knows who actually played in each game
(standing in for the injury report), which the team-level model did not: the comparison says so.
"""
import json
import tarfile
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss

import nba_model as nm

HERE = Path(__file__).resolve().parents[1]
RAW = HERE.parent / "raw" / "nba"
OUT = HERE / "nba" / "data"
STATS = ["min", "fga2", "fgm2", "fga3", "fgm3", "fta", "ftm", "tov", "oreb", "dreb", "ast", "pts"]
# league average mixed into each player rate, in attempts (set once; "use" lowered 300 -> 75 after a
# 2024-25 check showed it dragged high scorers and rookies down, confirmed on 2025-26)
K = {"to": 120, "ft": 150, "s3": 100, "p2": 150, "p3": 250, "ftp": 100, "use": 75, "orb": 300, "drb": 300, "ast": 300}
NSIM = 10000


# ------------------------------------------------------------------ history: player games from play-by-play
def clock_s(c):
    m = c[2:].split("M")
    return int(m[0]) * 60 + float(m[1].rstrip("S"))


def minutes(g):
    """Seconds on court per player, from period starters and substitutions."""
    on, secs = {}, defaultdict(float)
    for per, p in g.groupby("period", sort=True):
        length = 720 if per <= 4 else 300
        subs = p[p.actionType == "substitution"]
        seen = p[(p.personId > 0) & p.teamId.notna()].sort_values("orderNumber")
        starters = set()
        for pid, x in seen.groupby("personId", sort=False):
            first = x.iloc[0]                      # a starter's first event is anything but "subbed in"
            if not (first.actionType == "substitution" and first.subType == "in"):
                starters.add(pid)
        on = {pid: length for pid in starters}
        for _, s in subs.iterrows():
            t = clock_s(s.clock)
            if s.subType == "out" and s.personId in on:
                secs[s.personId] += on.pop(s.personId) - t
            elif s.subType == "in":
                on[s.personId] = t
        for pid, start in on.items():
            secs[pid] += start
    return secs


def player_games(season):
    f = RAW / "pbp" / f"cdnnba_{season}.tar.xz"
    tf = tarfile.open(f)
    df = pd.read_csv(tf.extractfile(tf.getmembers()[0]), low_memory=False)
    df["made"] = df.shotResult.eq("Made") | (df.actionType.eq("freethrow") & ~df.description.fillna("").str.startswith("MISS"))
    df.loc[df.actionType == "heave", "actionType"] = "3pt"
    T = pd.read_parquet(RAW / "team_games.parquet")
    T = T[(T.season == season) & ~T.po].set_index(["gid", "team"])
    rows = []
    for gid, g in df.groupby("gameId", sort=False):
        codes = g.dropna(subset=["teamTricode"]).drop_duplicates("teamId").set_index("teamId").teamTricode
        secs = minutes(g)
        x = g[g.personId > 0]
        names = x.drop_duplicates("personId").set_index("personId").playerNameI
        teamof = x.dropna(subset=["teamId"]).drop_duplicates("personId").set_index("personId").teamId
        ast = g[g.made & g.assistPersonId.notna()].assistPersonId.astype(int).value_counts()
        for pid, p in x.groupby("personId"):
            if pid not in teamof:
                continue
            t = codes.get(teamof[pid])
            if (gid, t) not in T.index:
                continue
            fg = p[p.actionType.isin(["2pt", "3pt"])]
            ft = p[p.actionType == "freethrow"]
            rb = p[p.actionType == "rebound"]
            r = {"gid": int(gid), "team": t, "pid": int(pid), "name": names.get(pid, ""), "min": secs.get(pid, 0) / 60,
                 "fga2": int((fg.actionType == "2pt").sum()), "fgm2": int(((fg.actionType == "2pt") & fg.made).sum()),
                 "fga3": int((fg.actionType == "3pt").sum()), "fgm3": int(((fg.actionType == "3pt") & fg.made).sum()),
                 "fta": len(ft), "ftm": int(ft.made.sum()), "tov": int((p.actionType == "turnover").sum()),
                 "oreb": int((rb.subType == "offensive").sum()), "dreb": int((rb.subType == "defensive").sum()), "ast": int(ast.get(pid, 0))}
            r["pts"] = 2 * r["fgm2"] + 3 * r["fgm3"] + r["ftm"]
            rows.append(r)
    P = pd.DataFrame(rows)
    P = P.merge(T.reset_index()[["gid", "team", "date"]], on=["gid", "team"])
    P = P[P["min"] > 0]
    P["season"] = season
    return P


# ------------------------------------------------------------------ playstyles
STYLE_NAMES = {"creator": ("Scoring creator", "G"), "bigcreator": ("Big creator", "F/C"), "shooter": ("Spot-up shooter", "G/F"),
               "rimbig": ("Rim-running big", "C"), "forward": ("Versatile forward", "F"), "passer": ("Pass-first guard", "G")}
STYLE_KEYS = list(STYLE_NAMES)


def style_features(c):
    """Per-player style numbers from summed counts (STATS order)."""
    s = dict(zip(STATS, c))
    fga = s["fga2"] + s["fga3"]; used = fga + 0.44 * s["fta"] + s["tov"]; m = max(s["min"], 1)
    return [used / m * 36, s["fga3"] / max(fga, 1), s["fta"] / max(fga, 1), s["ast"] / m * 36, s["oreb"] / m * 36, s["dreb"] / m * 36, s["tov"] / max(used, 1)]


def fit_styles(PG, seasons):
    """Six playstyle groups from season totals (players with 400+ minutes), named by what defines each group."""
    from sklearn.cluster import KMeans
    from sklearn.preprocessing import StandardScaler
    S = PG[PG.season.isin(seasons)].groupby(["season", "pid"])[STATS].sum()
    S = S[S["min"] >= 400]
    F = np.array([style_features(r) for r in S.values])
    sc = StandardScaler().fit(F)
    km = KMeans(6, n_init=20, random_state=0).fit(sc.transform(F))
    C = sc.inverse_transform(km.cluster_centers_)
    # name each group by its centre: 0 use, 1 three share, 2 FT rate, 3 ast, 4 oreb, 5 dreb, 6 tov
    left, label = set(range(6)), {}
    def take(key, score):
        j = max(left, key=score); left.discard(j); label[j] = key
    take("rimbig", lambda j: C[j][4] - 10 * C[j][1])
    take("bigcreator", lambda j: C[j][0] + C[j][3] + C[j][5])
    take("creator", lambda j: C[j][0] + C[j][3])
    take("shooter", lambda j: C[j][1])
    take("passer", lambda j: C[j][3] - C[j][0])
    take("forward", lambda j: 0)
    return {"scaler": sc, "km": km, "label": label, "centres": {label[j]: [round(float(x), 3) for x in C[j]] for j in range(6)}}


def style_of(ST, c):
    if c is None or c[0] < 100:
        return None
    return ST["label"][int(ST["km"].predict(ST["scaler"].transform([style_features(c)]))[0])]


# ------------------------------------------------------------------ as-of player book
class Book:
    """Each player's counts known before a date: half of last season's plus this season's."""

    def __init__(self, prev=None):
        self.c = defaultdict(lambda: np.zeros(len(STATS)))
        self.recent = defaultdict(list)
        self.log = defaultdict(list)                      # (pts + reb + ast, minutes) per game, for form
        self.meta = {}
        if prev is not None and len(prev):
            for pid, x in prev.groupby("pid"):
                self.c[pid] += 0.5 * x[STATS].sum().values
                self.recent[pid] = list(x.sort_values("date")["min"].tail(5))
        self.lg = None

    def add(self, rows):
        for r in rows.itertuples():
            self.c[r.pid] += np.array([getattr(r, s) for s in STATS], float)
            self.recent[r.pid] = (self.recent[r.pid] + [r.min])[-5:]
            self.log[r.pid].append((r.pts + r.oreb + r.dreb + r.ast, r.min))

    def form(self, pid):
        """Last 10 games vs the whole log, on points + rebounds + assists per 36: a fraction like +0.12."""
        L = self.log.get(pid, [])
        if len(L) < 6:
            return 0.0
        a = np.array(L)
        rate = lambda x: x[:, 0].sum() / max(x[:, 1].sum(), 1)
        s = rate(a)
        return float(rate(a[-10:]) / s - 1) if s > 0 else 0.0

    def league(self):
        tot = sum(self.c.values())
        return tot

    def rates(self, pid, L):
        """Player rates, each mixed with league average by its own K."""
        c = dict(zip(STATS, self.c[pid] if pid in self.c else np.zeros(len(STATS))))
        l = dict(zip(STATS, L))
        fga = c["fga2"] + c["fga3"]; lfga = l["fga2"] + l["fga3"]
        used = fga + 0.44 * c["fta"] + c["tov"]; lused = lfga + 0.44 * l["fta"] + l["tov"]
        mix = lambda num, den, lnum, lden, k: (num + k * lnum / lden) / (den + k)
        return {"to": mix(c["tov"], used, l["tov"], lused, K["to"]),
                "ft": mix(c["fta"] / 2, fga + c["fta"] / 2, l["fta"] / 2, lfga + l["fta"] / 2, K["ft"]),
                "s3": mix(c["fga3"], fga, l["fga3"], lfga, K["s3"]),
                "p2": mix(c["fgm2"], c["fga2"], l["fgm2"], l["fga2"], K["p2"]),
                "p3": mix(c["fgm3"], c["fga3"], l["fgm3"], l["fga3"], K["p3"]),
                "ftp": mix(c["ftm"], c["fta"], l["ftm"], l["fta"], K["ftp"]),
                "use": mix(used, c["min"], lused, l["min"], K["use"]),
                "orb": mix(c["oreb"], c["min"], l["oreb"], l["min"], K["orb"]),
                "drb": mix(c["dreb"], c["min"], l["dreb"], l["min"], K["drb"]),
                "ast": mix(c["ast"], c["min"], l["ast"], l["min"], K["ast"])}

    def proj_min(self, pid):
        m = self.recent.get(pid) or [12.0]
        return float(np.mean(m))


# ------------------------------------------------------------------ simulator
def roster_arrays(book, L, players, avail=None):
    """Rates matrix (k x 7: to, ft, s3, p2, p3, ftp) plus weights for finishing, rebounding, assisting."""
    R = [book.rates(p, L) for p in players]
    mins = np.array([book.proj_min(p) for p in players])
    return R, mins


def sim_side(R, mins, dfn, lg, orb_team, ast_share, shift, n_poss, rng, avail, opp_R, opp_mins, opp_avail):
    """One team's offense for n sims. Returns per-player box counts (n x k x 9) and opponent defensive rebounds."""
    n, k = avail.shape
    m = mins[None, :] * avail
    m = m / m.sum(1, keepdims=True) * 240                  # minutes always add up to 240
    use = np.array([r["use"] for r in R]); orb = np.array([r["orb"] for r in R]); ast = np.array([r["ast"] for r in R])
    W = np.cumsum(m * use, 1); Wo = np.cumsum(m * orb, 1); Wa = np.cumsum(m * ast, 1)
    om = opp_mins[None, :] * opp_avail
    om = om / om.sum(1, keepdims=True) * 240
    Wd = np.cumsum(om * np.array([r["drb"] for r in opp_R]), 1)
    rate = np.array([[r["to"], r["ft"], r["s3"], r["p2"], r["p3"], r["ftp"]] for r in R])
    x = nm.lg_(np.clip(rate, 1e-3, 1 - 1e-3)) + (nm.lg_(dfn[:6]) - nm.lg_(lg[:6]))[None, :]
    x[:, 5] = nm.lg_(np.clip(rate[:, 5], 1e-3, 1 - 1e-3))
    x[:, 3] += shift; x[:, 4] += shift
    Q = nm.ex_(x)
    pick = lambda Wc, u: np.minimum((u[:, None] * Wc[:, -1:] > Wc).sum(1), Wc.shape[1] - 1)   # cap by THIS roster's size
    box = np.zeros((n, k, 9), np.int32)        # fga2 fgm2 fga3 fgm3 fta ftm tov oreb ast
    dreb = np.zeros((n, len(opp_R)), np.int32)
    idx = np.arange(n)
    for step in range(int(n_poss.max())):
        live = step < n_poss
        f = pick(W, rng.random(n))
        to = live & (rng.random(n) < Q[f, 0])
        np.add.at(box, (idx[to], f[to], 6), 1)
        shooting = live & ~to
        for _ in range(6):
            if not shooting.any():
                break
            q = Q[f]
            ftrip = shooting & (rng.random(n) < q[:, 1])
            made1, made2 = rng.random(n) < q[:, 5], rng.random(n) < q[:, 5]
            np.add.at(box, (idx[ftrip], f[ftrip], 4), 2)
            np.add.at(box, (idx[ftrip], f[ftrip], 5), made1[ftrip].astype(int) + made2[ftrip].astype(int))
            fg = shooting & ~ftrip
            three = fg & (rng.random(n) < q[:, 2])
            two = fg & ~three
            mk = rng.random(n) < np.where(three, q[:, 4], q[:, 3])
            np.add.at(box, (idx[two], f[two], 0), 1); np.add.at(box, (idx[two & mk], f[two & mk], 1), 1)
            np.add.at(box, (idx[three], f[three], 2), 1); np.add.at(box, (idx[three & mk], f[three & mk], 3), 1)
            asd = fg & mk & (rng.random(n) < ast_share)
            if asd.any():
                a = pick(Wa, rng.random(n))
                a = np.where(a == f, pick(Wa, rng.random(n)), a)          # not himself (one redraw)
                ok = asd & (a != f)
                np.add.at(box, (idx[ok], a[ok], 8), 1)
            miss = fg & ~mk
            oreb = miss & (rng.random(n) < orb_team)
            r = pick(Wo, rng.random(n))
            np.add.at(box, (idx[oreb], r[oreb], 7), 1)
            dr = miss & ~oreb
            d = pick(Wd, rng.random(n))
            np.add.at(dreb, (idx[dr], d[dr]), 1)
            shooting = oreb
            f = np.where(oreb, pick(W, rng.random(n)), f)
    return box, dreb


def points(box):
    return 2 * box[..., 1] + 3 * box[..., 3] + box[..., 5]


def sim_game(home, away, rng, shift_h, shift_a, pace, c, n=NSIM):
    """home/away: dicts with R, mins, avail (n x k), dfn (team defense rates), orb (team OREB rate), ast (assisted share).
    Returns away/home team points (n), box tallies and overtime flags."""
    P = np.clip(np.round(rng.normal(pace, 4.0, n)), 70, 130).astype(int)
    bh, dra = sim_side(home["R"], home["mins"], away["dfn"], home["lg"], home["orb"], home["ast"], shift_h, P, rng, home["avail"], away["R"], away["mins"], away["avail"])
    ba, drh = sim_side(away["R"], away["mins"], home["dfn"], away["lg"], away["orb"], away["ast"], shift_a, P, rng, away["avail"], home["R"], home["mins"], home["avail"])
    A, H = points(ba).sum(1), points(bh).sum(1)
    if c != 1.0:
        A = np.round(A.mean() + c * (A - A.mean())).astype(int); H = np.round(H.mean() + c * (H - H.mean())).astype(int)
    ot = np.zeros(n, int)
    for _ in range(6):                                   # overtime: five-minute periods at the same per-possession rates
        tie = A == H
        if not tie.any():
            break
        ot += tie
        ppa, pph = points(ba).sum(1).mean() / P.mean(), points(bh).sum(1).mean() / P.mean()
        m = int(tie.sum()); otp = max(8, int(round(pace * 5 / 48)))
        A[tie] += rng.poisson(ppa * otp, m); H[tie] += rng.poisson(pph * otp, m)
    tie = A == H
    H[tie] += np.where(rng.random(int(tie.sum())) < 0.5, 1, -1)
    return A, H, ot, ba, bh, dra, drh


# ------------------------------------------------------------------ backtest
def team_features(book, ST, ids, mins, team_hist):
    """Minutes-weighted playstyle mix, rotation form, and usual rotation minutes missing tonight."""
    w = np.array(mins) / max(np.sum(mins), 1)
    mix = dict.fromkeys(STYLE_KEYS, 0.0)
    for p, wi in zip(ids, w):
        st = style_of(ST, book.c.get(p))
        if st:
            mix[st] += wi
    form = float(np.sum([wi * book.form(p) for p, wi in zip(ids, w)]))
    usual = defaultdict(float)
    for g in team_hist[-5:]:
        for p, m in g.items():
            usual[p] += m / max(len(team_hist[-5:]), 1)
    missing = float(sum(m for p, m in usual.items() if m >= 15 and p not in ids))
    return {**{f"st_{k}": v for k, v in mix.items()}, "form": form, "missing": missing}


def walk(T, PG, s, M, c=1.0, n=2000, seed=0, ST=None):
    prev, lgp, pacep = nm.season_table(T, s - 1)
    R = nm.Ratings(prev, lgp, pacep, M["rho"], M["K"])
    book = Book(PG[PG.season == s - 1])
    L = book.league()
    x, px = T[T.season == s], PG[PG.season == s]
    team_ast = defaultdict(lambda: [0, 0])
    team_hist = defaultdict(list)
    rows, prow = [], []
    for date, day in x.groupby("date", sort=True):
        for _, g in day[day.home == 1].iterrows():
            a, hm = g.opp, g.team
            ga = day[(day.team == a) & (day.gid == g.gid)].iloc[0]
            sides = {}
            for t, opp in ((hm, a), (a, hm)):
                played = px[(px.gid == g.gid) & (px.team == t)]           # who played: the injury report stand-in
                ids = list(played.pid)
                Rr = [book.rates(p, L) for p in ids]
                mins = np.array([book.proj_min(p) for p in ids])
                o = R.team(t, "o"); lg = R.lg()
                ast_rate = (team_ast[t][0] + 0.6 * 20) / (team_ast[t][1] + 20)
                sides[t] = {"R": Rr, "mins": mins, "avail": np.ones((n, len(ids))), "dfn": R.team(t, "d"), "lg": lg,
                            "orb": float(nm.combine(o, R.team(opp, "d"), lg)[6]), "ast": ast_rate, "ids": ids}
            feats = {}
            if ST is not None:
                for t, pre in ((hm, "h_"), (a, "a_")):
                    f = team_features(book, ST, sides[t]["ids"], sides[t]["mins"], team_hist[t])
                    feats.update({pre + k: v for k, v in f.items()})
            pace = R.team_pace(a) * R.team_pace(hm) / R.pace0
            sh, sa = M["h"] - M["rest"] * g.b2b, -M["h"] - M["rest"] * ga.b2b
            A, H, ot, ba, bh, dra, drh = sim_game(sides[hm], sides[a], np.random.default_rng(seed + int(g.gid) % 100000), sh, sa, pace, c, n)
            rows.append({"gid": g.gid, "date": date, "p_sim": float((H > A).mean()), "m_mean": float((H - A).mean()), "m_sd": float((H - A).std()),
                         **feats, "b2b_h": int(g.b2b), "b2b_a": int(ga.b2b),
                         "y": int(g.pts > ga.pts), "margin": g.pts - ga.pts, "ot": float((ot > 0).mean()), "tot": float((A + H).mean()), "tot_real": g.pts + ga.pts})
            for t, box in ((hm, bh), (a, ba)):
                pts = points(box)
                dr = drh if t == hm else dra
                for j, pid in enumerate(sides[t]["ids"]):
                    prow.append({"gid": g.gid, "pid": pid, "proj": float(np.median(pts[:, j])), "proj_mean": float(pts[:, j].mean()),
                                 "s_reb": float((box[:, j, 7] + dr[:, j]).mean()), "s_ast": float(box[:, j, 8].mean()), "s_tpm": float(box[:, j, 3].mean())})
        for _, g in day.iterrows():
            opp = day[(day.gid == g.gid) & (day.team != g.team)].iloc[0]
            R.add(g, opp, g.team)
            team_ast[g.team][0] += px[(px.gid == g.gid) & (px.team == g.team)].ast.sum()
            team_ast[g.team][1] += g.fgm2 + g.fgm3
        dp = px[px.date == date]
        for (gid_, t_), x_ in dp.groupby(["gid", "team"]):
            team_hist[t_].append(dict(zip(x_.pid, x_["min"])))
        # naive comparison for player points: his own average so far (this season, else last season)
        book.add(dp)
    return pd.DataFrame(rows), pd.DataFrame(prow)


def main():
    T = nm.load()
    path = RAW / "player_games.parquet"
    if path.exists():
        PG = pd.read_parquet(path)
    else:
        PG = pd.concat([player_games(s) for s in (2023, 2024, 2025)], ignore_index=True)
        PG["date"] = pd.to_datetime(PG.date)
        PG.to_parquet(path)
    chk = PG.groupby(["gid", "team"]).agg(pts=("pts", "sum"), mins=("min", "sum")).reset_index().merge(T[["gid", "team", "pts"]], on=["gid", "team"], suffixes=("", "_t"))
    print("player points add up to team points:", round(float((chk.pts == chk.pts_t).mean()), 4), "| team minutes median", round(float(chk.mins.median()), 1))
    M = json.loads((RAW / "model.json").read_text())
    ST = fit_styles(PG, [2023, 2024])                 # playstyle groups from 2023-24 and 2024-25 only
    print("style groups", json.dumps(ST["centres"]))
    tune, pp_tune = walk(T, PG, 2024, M, 1.0, n=1000, ST=ST)
    walk_cache = {"tune": (tune, pp_tune)}
    test, pp = walk(T, PG, 2025, M, 1.0, n=2000, ST=ST)   # 2,000 sims per game for the backtest; live runs use 10,000

    def team(s):
        e, _ = nm.walk(T, s, M["rho"], M["K"], M["h"], M["rest"], sims=True, c=M["c"])
        e["p_team"] = 1 / (1 + np.exp(-(M["stack"][0] + M["stack"][1] * nm.lg_(np.clip(e.p_sim.values, 1e-3, 1 - 1e-3)))))
        return e[["gid", "p_team", "m_mean"]].rename(columns={"m_mean": "m_team"})
    tune, test = tune.merge(team(2024), on="gid"), test.merge(team(2025), on="gid")
    c = float((tune.margin - tune.m_mean).std() / tune.m_sd.mean())
    for d in (tune, test):
        d["lt"], d["lp"] = nm.lg_(np.clip(d.p_team, 1e-3, 1 - 1e-3)), nm.lg_(np.clip(d.p_sim, 1e-3, 1 - 1e-3))
        for k in STYLE_KEYS + ["form", "missing"]:
            d["d_" + k] = d["h_" + (f"st_{k}" if k in STYLE_KEYS else k)] - d["a_" + (f"st_{k}" if k in STYLE_KEYS else k)]
    GROUPS = {"styles": ["d_" + k for k in STYLE_KEYS[:-1]], "form": ["d_form"], "missing": ["d_missing"]}
    BASE = ["lt", "lp"]

    def fitp(tr, cols):
        mu, sd = tr[cols].mean(), tr[cols].std().replace(0, 1)
        m = LogisticRegression(C=1.0, max_iter=2000).fit(((tr[cols] - mu) / sd).values, tr.y.values)
        return lambda d: m.predict_proba(((d[cols] - mu) / sd).values)[:, 1], m, mu, sd

    def cv(cols):
        """Walk-forward inside 2024-25: fit on earlier games, predict the next block (4 blocks)."""
        d = tune.sort_values("date").reset_index(drop=True)
        cuts = np.linspace(len(d) * 0.4, len(d), 5).astype(int)
        P, Y = [], []
        for a, b in zip(cuts[:-1], cuts[1:]):
            f = fitp(d.iloc[:a], cols)[0]
            P.append(f(d.iloc[a:b])); Y.append(d.y.values[a:b])
        return log_loss(np.concatenate(Y), np.concatenate(P))
    base_ll, keep, abl = cv(BASE), list(BASE), {}
    for gname, cols in GROUPS.items():
        dll = cv(BASE + cols) - base_ll
        abl[gname] = {"dll": round(dll, 5), "kept": bool(dll < -0.0005)}
        if dll < -0.0005:
            keep += cols
    abl["player_sim"] = {"dll": round(cv(["lt"]) - base_ll, 5)}         # positive = the player sim helps on top of the team model
    print("selection on 2024-25:", abl, "->", keep)
    final, fm, fmu, fsd = fitp(tune, keep)
    p_final = final(test)
    p_team = test.p_team.values
    p_play = fitp(tune, ["lp"])[0](test)
    y = test.y.values
    sc = lambda q: {"brier": round(brier_score_loss(y, q), 4), "ll": round(log_loss(y, q), 4), "acc": round(float(((q > 0.5) == (y == 1)).mean()), 4), "right": int(((q > 0.5) == (y == 1)).sum())}
    d = (p_final - y) ** 2 - (p_team - y) ** 2
    bs = d[np.random.default_rng(1).integers(0, len(d), (4000, len(d)))].mean(1)
    from sklearn.linear_model import LinearRegression
    mcols = ["m_team", "m_mean"]
    mr = LinearRegression().fit(tune[mcols].values, tune.margin.values)
    mb = mr.predict(test[mcols].values)
    # per-stat scale: simulated player totals vs real, measured on 2024-25, checked on 2025-26
    def stat_join(pp_, season):
        X_ = PG[PG.season == season].assign(reb=lambda d: d.oreb + d.dreb)[["gid", "pid", "pts", "reb", "ast", "fgm3"]]
        return pp_.merge(X_, on=["gid", "pid"])
    _, pp_tune = walk_cache["tune"]
    jt, jx = stat_join(pp_tune, 2024), stat_join(pp, 2025)
    SC = {"pts": float(jt.pts.sum() / jt.proj_mean.sum()), "reb": float(jt.reb.sum() / jt.s_reb.sum()),
          "ast": float(jt.ast.sum() / jt.s_ast.sum()), "tpm": float(jt.fgm3.sum() / jt.s_tpm.sum())}
    chk = {k: {"raw": round(float(jx[a_].sum() / jx[s_].sum()), 3)} for k, a_, s_ in (("pts", "pts", "proj_mean"), ("reb", "reb", "s_reb"), ("ast", "ast", "s_ast"), ("tpm", "fgm3", "s_tpm"))}
    print("stat scale (2024-25):", {k: round(v, 3) for k, v in SC.items()}, "| real/sim on 2025-26 before scaling:", chk)
    act = PG[PG.season == 2025][["gid", "pid", "pts", "date"]].sort_values("date")
    act["avg_before"] = act.groupby("pid").pts.transform(lambda s: s.shift().expanding().mean())
    J = pp.merge(act, on=["gid", "pid"]); J = J[J.avg_before.notna()]
    out = {"c": round(c, 3), "n": int(len(y)),
           "final": {"cols": keep, "coef": [round(float(x), 5) for x in fm.coef_[0]], "b0": round(float(fm.intercept_[0]), 5),
                     "mu": [round(float(fmu[k]), 6) for k in keep], "sd": [round(float(fsd[k]), 6) for k in keep]},
           "margin_blend": [round(float(mr.intercept_), 3)] + [round(float(x), 4) for x in mr.coef_],
           "test": {"team": sc(p_team), "player": sc(p_play), "final": sc(p_final), "home": sc(np.full(len(y), tune.y.mean()))},
           "vs_team": [round(float(d.mean()), 4)] + [round(float(v), 4) for v in np.percentile(bs, [2.5, 97.5])],
           "ablation": abl, "margin_rmse": {"team": round(float(((test.margin - test.m_team) ** 2).mean() ** .5), 2),
                                            "player": round(float(((test.margin - test.m_mean) ** 2).mean() ** .5), 2),
                                            "final": round(float(((test.margin - mb) ** 2).mean() ** .5), 2)},
           "scale": {k: round(v, 4) for k, v in SC.items()}, "scale_check": chk,
           "totals": {"sim_minus_real_2025": round(float((test.tot - test.tot_real).mean()), 2)},
           "player_pts": {"n": int(len(J)), "mae_sim": round(float((J.proj_mean * SC["pts"] - J.pts).abs().mean()), 2), "mae_sim_raw": round(float((J.proj_mean - J.pts).abs().mean()), 2),
                          "mae_avg": round(float((J.avg_before - J.pts).abs().mean()), 2)},
           "styles": {"names": STYLE_NAMES, "centres": ST["centres"], "mean": ST["scaler"].mean_.round(6).tolist(),
                      "scale": ST["scaler"].scale_.round(6).tolist(), "km": {ST["label"][j]: ST["km"].cluster_centers_[j].round(6).tolist() for j in range(6)}},
           "use_for_win": True}
    qs = np.quantile(p_final, np.linspace(0, 1, 6)); ix = np.clip(np.searchsorted(qs, p_final, "right") - 1, 0, 4)
    out["calib"] = [[round(float(p_final[ix == i].mean()), 3), round(float(y[ix == i].mean()), 3), int((ix == i).sum())] for i in range(5)]
    print(json.dumps({k: v for k, v in out.items() if k != "styles"}, indent=1))
    (RAW / "players_model.json").write_text(json.dumps(out))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "players_model.js").write_text("window.RS_NBA_PMODEL=" + json.dumps(out, separators=(",", ":")) + ";\n", encoding="utf-8")


if __name__ == "__main__":
    main()
