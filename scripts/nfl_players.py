"""NFL player projections: who plays (roster status, official injury report, ESPN depth chart) and a full
box score built play by play inside each of the 10,000 simulated games.

Who plays: active-roster players only (injured reserve and other reserve lists are out), then the official
injury report: Out = 0%, Doubtful = 25%, Questionable = 75% of simulations.
Roles: ESPN's depth chart (QB1, RB1-2, WR1-3, TE1-2). Usage: each player's share of his team's carries and
targets in the games he actually played (his last 8), pulled toward what his depth-chart spot usually gets.
Each simulation: team pass attempts and carries (more runs when ahead), targets and carries handed out by share,
catches by catch rate, yards per catch / per carry with noise, touchdowns from the simulated scoring drives,
interceptions from the simulated turnovers. Team passing yards = the sum of the catches, so the box adds up.
"""
from pathlib import Path

import numpy as np
import pandas as pd
import requests

RAW = Path(__file__).resolve().parents[2] / "raw" / "nfl"
EXTRA = RAW / "extra"
NFLV = "https://github.com/nflverse/nflverse-data/releases/download"
ESPN = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"
PLAYS = {"Out": 0.0, "Doubtful": 0.25, "Questionable": 0.75}
# typical share by depth-chart spot (carries, targets), used to steady small samples
PRIOR = {"qb1": (0.08, 0.0), "rb1": (0.55, 0.09), "rb2": (0.25, 0.04), "rb3": (0.08, 0.01), "wr1": (0.01, 0.24), "wr2": (0.01, 0.19),
         "wr3": (0.0, 0.14), "te1": (0.0, 0.16), "te2": (0.0, 0.05)}
S = requests.Session(); S.headers["User-Agent"] = "rinksense-nfl/1.0"


def fetch(season):
    EXTRA.mkdir(parents=True, exist_ok=True)
    for name, url in ((f"roster_weekly_{season}.csv", f"{NFLV}/weekly_rosters/roster_weekly_{season}.csv"),
                      (f"injuries_{season}.csv", f"{NFLV}/injuries/injuries_{season}.csv"),
                      (f"snap_counts_{season}.csv", f"{NFLV}/snap_counts/snap_counts_{season}.csv")):
        r = S.get(url, timeout=120); r.raise_for_status(); (EXTRA / name).write_bytes(r.content)


def status(season):
    """gsis_id -> (team, full_name, position, espn_id, chance he plays, report text)."""
    R = pd.read_csv(EXTRA / f"roster_weekly_{season}.csv", low_memory=False)
    R = R[R.week == R.week.max()]
    I = pd.read_csv(EXTRA / f"injuries_{season}.csv", low_memory=False)
    I = I[I.week == I.week.max()].set_index("gsis_id")
    out = {}
    for r in R.itertuples():
        if r.status != "ACT":
            play, note = 0.0, {"RES": "injured reserve", "INA": "inactive", "DEV": "practice squad"}.get(r.status, r.status)
        else:
            rep = I.report_status.get(r.gsis_id) if r.gsis_id in I.index else None
            rep = rep if isinstance(rep, str) else None
            play, note = PLAYS.get(rep, 1.0), (rep or "")
        out[r.gsis_id] = {"team": r.team, "name": r.full_name, "pos": r.position, "espn": str(int(r.espn_id)) if pd.notna(r.espn_id) else None,
                          "play": play, "note": note}
    return out


def depth(espn_team_id, st):
    """Role -> gsis ids in depth order, from ESPN's offensive depth chart."""
    by_espn = {v["espn"]: k for k, v in st.items() if v["espn"]}
    d = S.get(f"{ESPN}/teams/{espn_team_id}/depthcharts", timeout=30).json()
    roles = {}
    for grp in d.get("depthchart", []):
        ps = grp.get("positions", {})
        if "qb" not in ps:
            continue
        for key, role in (("qb", "qb"), ("rb", "rb"), ("wr1", "wr1"), ("wr2", "wr2"), ("wr3", "wr3"), ("te", "te")):
            ids = [by_espn.get(str(a.get("id"))) for a in ps.get(key, {}).get("athletes", [])]
            roles[role] = [i for i in ids if i]
        break
    return roles


def usage(P26, snaps, team, gid, st):
    """A player's per-game numbers over the last 8 games he actually played for this team."""
    played_names = set(snaps[(snaps.team == team) & (snaps.offense_snaps > 0)].player)
    x = P26[(P26.team == team)]
    games = sorted(x.week.unique())
    tw = x.groupby("week").apply(lambda g: pd.Series({"car": g[g.role == "rush"].att.sum(), "tgt": g[g.role == "rec"].att.sum()}), include_groups=False)
    me = x[x.pid == gid]
    name = st.get(gid, {}).get("name", "")
    my_weeks = set(me.week) | set(snaps[(snaps.team == team) & (snaps.player == name) & (snaps.offense_snaps > 0)].week)
    wk = [w for w in games if w in my_weeks][-8:]
    mine = me[me.week.isin(wk)]
    r = lambda role, col: float(mine[mine.role == role][col].sum())
    return {"n": len(wk), "car": r("rush", "att"), "rush_yds": r("rush", "yds"), "rush_td": r("rush", "td"),
            "tgt": r("rec", "att"), "rec": r("rec", "rec"), "rec_yds": r("rec", "yds"), "rec_td": r("rec", "td"),
            "team_car": float(tw.loc[wk, "car"].sum()) if wk else 0.0, "team_tgt": float(tw.loc[wk, "tgt"].sum()) if wk else 0.0,
            "att": r("pass", "att"), "cmp": r("pass", "cmp"), "pass_yds": r("pass", "yds"), "int": r("pass", "int")}


def project(team, P26, T26, snaps, st, roles, qb_id, sims, rng):
    """sims: dict with this team's per-sim 'pts', 'td', 'to', 'margin'. Returns box rows and per-player samples."""
    n = len(sims["pts"])
    x = T26[T26.team == team]
    lgx = T26
    pass_att = (x.dropbacks.mean() if len(x) else lgx.dropbacks.mean()) * 0.93          # dropbacks minus sacks and scrambles
    rush_att = x.rush_plays.mean() if len(x) else lgx.rush_plays.mean()
    pass_td_share = (x.pass_td.sum() + 30) / (x.pass_td.sum() + x.rush_td.sum() + 48)
    lg_ypc = lgx.rush_yds.sum() / max(lgx.rush_plays.sum(), 1)
    # who's in, with depth-chart spot
    cand = {}
    for role, ids in roles.items():
        for i, gid in enumerate(ids[:3 if role == "rb" else 2 if role in ("te",) else 1]):
            spot = ("qb1" if role == "qb" else f"rb{i + 1}" if role == "rb" else f"te{i + 1}" if role == "te" else role)
            cand.setdefault(gid, spot)
    if qb_id:
        cand = {k: v for k, v in cand.items() if v != "qb1"}
        cand[qb_id] = "qb1"
    rows = []
    for gid, spot in cand.items():
        s = st.get(gid, {"name": gid, "pos": "", "play": 1.0, "note": ""})
        u = usage(P26, snaps, team, gid, st)
        pc, pt = PRIOR.get(spot, (0.02, 0.03))
        k = 3.0
        car_sh = (u["car"] + k * pc * (u["team_car"] / max(u["n"], 1) if u["n"] else 25)) / (u["team_car"] + k * (u["team_car"] / max(u["n"], 1) if u["n"] else 25)) if u["n"] else pc
        tgt_sh = (u["tgt"] + k * pt * (u["team_tgt"] / max(u["n"], 1) if u["n"] else 33)) / (u["team_tgt"] + k * (u["team_tgt"] / max(u["n"], 1) if u["n"] else 33)) if u["n"] else pt
        rows.append({"gid": gid, "name": s["name"], "pos": s["pos"], "spot": spot, "play": s["play"], "note": s["note"],
                     "car_sh": car_sh, "tgt_sh": tgt_sh, "u": u,
                     "ypc": (u["rush_yds"] + 40 * lg_ypc) / (u["car"] + 40), "catch": (u["rec"] + 20 * 0.66) / (u["tgt"] + 20),
                     "ypr": (u["rec_yds"] + 15 * 11.0) / (u["rec"] + 15),
                     "td_w_rush": (u["rush_td"] + 1) / (u["car"] + 25), "td_w_rec": (u["rec_td"] + 1) / (u["rec"] + 15),
                     "cmp": (u["cmp"] + 80 * 0.65) / (u["att"] + 80)})
    k_ = len(rows)
    avail = (rng.random((n, k_)) < np.array([r["play"] for r in rows])[None, :]).astype(float)
    # game script: teams ahead run more and throw less
    tilt = np.clip(sims["margin"] * 0.012, -0.3, 0.3)
    drv = sims["drives"] / max(sims["drives"].mean(), 1)
    PA = rng.poisson(np.clip(pass_att * drv * (1 - tilt), 10, None))
    RA = rng.poisson(np.clip(rush_att * drv * (1 + tilt), 8, None))
    car_w = np.array([r["car_sh"] for r in rows])[None, :] * avail + 1e-9
    tgt_w = np.array([r["tgt_sh"] for r in rows])[None, :] * avail + 1e-9
    # the listed healthy players get the usual 93% of carries and 88% of targets (an injured player's share goes to them);
    # unlisted depth players take the rest
    car_w = car_w / car_w.sum(1, keepdims=True) * 0.93
    tgt_w = tgt_w / tgt_w.sum(1, keepdims=True) * 0.88
    car_p = np.concatenate([car_w, np.full((n, 1), 0.07)], 1)
    tgt_p = np.concatenate([tgt_w, np.full((n, 1), 0.12)], 1)
    CAR = np.stack([rng.multinomial(RA[i], car_p[i]) for i in range(n)])[:, :k_]
    TGT = np.stack([rng.multinomial(PA[i], tgt_p[i]) for i in range(n)])[:, :k_]
    REC = rng.binomial(TGT, np.array([r["catch"] for r in rows])[None, :])
    RECY = np.round(REC * np.array([r["ypr"] for r in rows])[None, :] + np.sqrt(REC) * 9.0 * rng.standard_normal(REC.shape))
    RUSHY = np.round(CAR * np.array([r["ypc"] for r in rows])[None, :] + np.sqrt(CAR) * 5.5 * rng.standard_normal(CAR.shape))
    # touchdowns from the simulated scoring drives, split pass / rush, then by each player's touchdown pull
    td = sims["td"]
    ptd = rng.binomial(td, pass_td_share)
    rtd = td - ptd
    def share_tds(count, base, w):
        weights = base * np.array(w)[None, :] + 1e-9
        weights = np.concatenate([weights, np.full((n, 1), weights.sum(1).mean() * 0.15)], 1)
        weights /= weights.sum(1, keepdims=True)
        return np.stack([rng.multinomial(count[i], weights[i]) for i in range(n)])[:, :k_]
    RECTD = share_tds(ptd, REC, [r["td_w_rec"] for r in rows])
    RUSHTD = share_tds(rtd, CAR, [r["td_w_rush"] for r in rows])
    out, samples = [], {}
    q = [j for j, r in enumerate(rows) if r["spot"] == "qb1"]
    pass_yds = RECY.sum(1) / 0.88                    # unlisted receivers see the other 12% of targets
    for j, r in enumerate(rows):
        on = avail[:, j] > 0
        if not on.any():
            out.append({"name": r["name"], "pos": r["pos"], "spot": r["spot"], "note": r["note"] or "out", "plays": 0}); continue
        med = lambda a: int(np.median(a[on]))
        line = {"name": r["name"], "pos": r["pos"], "spot": r["spot"], "note": r["note"], "plays": round(float(on.mean()), 2),
                "car": med(CAR[:, j]), "rush_yds": med(RUSHY[:, j]), "tgt": med(TGT[:, j]), "rec": med(REC[:, j]), "rec_yds": med(RECY[:, j]),
                "td_any": round(float(((RECTD[:, j] + RUSHTD[:, j]) > 0)[on].mean()), 2)}
        samples[r["name"]] = {"rush": RUSHY[on, j], "rec": RECY[on, j], "receptions": REC[on, j]}
        if r["spot"] == "qb1":
            att = PA
            cmp_ = rng.binomial(att, r["cmp"])
            ints = rng.binomial(sims["to"], 0.55)
            line.update(att=int(np.median(att)), cmp=int(np.median(cmp_)), pass_yds=int(np.median(pass_yds)), pass_td=round(float(np.median(ptd)), 1),
                        int=round(float(ints.mean()), 1))
            samples[r["name"]]["pass"] = np.round(pass_yds[on])
        out.append(line)
    out.sort(key=lambda z: ({"qb1": 0}.get(z["spot"], 1), -(z.get("rush_yds", 0) + z.get("rec_yds", 0))))
    return out, samples
