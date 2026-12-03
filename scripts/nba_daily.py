"""Daily NBA run: pull this season's finished games from ESPN, update every team, simulate today's games.

  python scripts/nba_daily.py               # today (US Eastern date)
  python scripts/nba_daily.py --date 2026-12-02

Needs ../raw/nba/team_games.parquet (nba_parse.py) and ../raw/nba/model.json (nba_model.py).
ESPN responses are cached in ../raw/nba/espn/ (finished games never change, so each is fetched once).
Writes nba/data/today.js and keeps nba/data/picks.json: a pick can change until its game starts,
then it is locked and never edited; finished games get graded.
"""
import argparse
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

import nba_model as nm

HERE = Path(__file__).resolve().parents[1]
RAW = HERE.parent / "raw" / "nba"
CACHE = RAW / "espn"
OUT = HERE / "nba" / "data"
ET = ZoneInfo("America/New_York")
SEASON, SEASON_START = 2026, "2026-10-15"          # 2026-27, named by its starting year like the history
API = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
CODE = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}
NAMES = {"to": "turnovers", "ft": "getting to the free-throw line", "s3": "how many threes they take", "p2": "two-point shooting",
         "p3": "three-point shooting", "ftp": "free-throw shooting", "orb": "offensive rebounding"}
S = requests.Session()
S.headers["User-Agent"] = "rinksense-nba/1.0"


def get(url, cache=None, fresh=False):
    if cache and cache.exists() and not fresh:
        return json.loads(cache.read_text(encoding="utf-8"))
    for i in range(3):
        try:
            r = S.get(url, timeout=30)
            r.raise_for_status()
            d = r.json()
            if cache:
                cache.write_text(json.dumps(d), encoding="utf-8")
            time.sleep(0.4)
            return d
        except requests.RequestException as e:
            print("  retry", i + 1, e)
            time.sleep(3 * (i + 1))
    raise RuntimeError(url)


def board(day, fresh):
    return get(f"{API}/scoreboard?dates={day:%Y%m%d}", CACHE / f"sb_{day:%Y%m%d}.json", fresh)


def team_rows(event, date):
    """Box-score counts for both teams of a finished game, in the same shape as the history."""
    path = CACHE / f"box_{event['id']}.json"
    if path.exists():
        s = json.loads(path.read_text(encoding="utf-8"))
    else:                                            # keep only the two team box scores, not the full ~400 KB summary
        full = get(f"{API}/summary?event={event['id']}")
        s = {"boxscore": {"teams": [{"team": t["team"], "statistics": t["statistics"]} for t in full["boxscore"]["teams"]]}}
        path.write_text(json.dumps(s), encoding="utf-8")
    rows = {}
    comp = {c["team"]["id"]: c for c in event["competitions"][0]["competitors"]}
    for t in s["boxscore"]["teams"]:
        st = {x["name"]: x["displayValue"] for x in t["statistics"]}
        fgm, fga = map(int, st["fieldGoalsMade-fieldGoalsAttempted"].split("-"))
        f3m, f3a = map(int, st["threePointFieldGoalsMade-threePointFieldGoalsAttempted"].split("-"))
        ftm, fta = map(int, st["freeThrowsMade-freeThrowsAttempted"].split("-"))
        c = comp[t["team"]["id"]]
        code = CODE.get(t["team"]["abbreviation"], t["team"]["abbreviation"])
        rows[code] = {"gid": int(event["id"]), "season": SEASON, "date": pd.Timestamp(date), "team": code, "home": int(c["homeAway"] == "home"),
                      "pts": int(c["score"]), "fga2": fga - f3a, "fgm2": fgm - f3m, "fga3": f3a, "fgm3": f3m, "fta": fta, "ftm": ftm,
                      "tov": int(st.get("totalTurnovers", st.get("turnovers", 0))), "oreb": int(st["offensiveRebounds"]), "dreb": int(st["defensiveRebounds"])}
    a, b = list(rows)
    for x, y in ((a, b), (b, a)):
        r = rows[x]
        r.update(opp=y, opp_pts=rows[y]["pts"], opp_dreb=rows[y]["dreb"])
        r["poss"] = r["fga2"] + r["fga3"] - r["oreb"] + r["tov"] + 0.44 * r["fta"]
    for x, y in ((a, b), (b, a)):
        rows[x]["opp_poss"] = rows[y]["poss"]
    return list(rows.values())


def season_so_far(today):
    rows, slate = [], []
    day = datetime.strptime(SEASON_START, "%Y-%m-%d").date()
    while day <= today:
        sb = board(day, fresh=(today - day).days <= 1)
        for e in sb.get("events", []):
            if e["season"]["type"] != 2:
                continue                             # preseason, play-in and playoffs are left out
            st = e["status"]["type"]["state"]
            if day == today:
                slate.append(e)
            elif st == "post":
                rows += team_rows(e, day)
        day += timedelta(days=1)
    X = pd.DataFrame(rows)
    if len(X):
        X = X.sort_values(["date", "gid", "home"]).reset_index(drop=True)
        X["b2b"] = (X.groupby("team").date.diff().dt.days == 1).astype(int)
    return X, slate


def team_info(R, t, lg):
    k = np.arange(13)
    ppp = lambda o, d: float(nm.possession_dist(nm.combine(o, d, lg)) @ k) * 100
    return {"o_prior": ppp(R.prior_only(t, "o"), lg), "d_prior": ppp(lg, R.prior_only(t, "d")),
            "o_now": ppp(R.team(t, "o"), lg), "d_now": ppp(lg, R.team(t, "d")), "n": R.np_.get(t, 0)}


def edges(o, d, lg, h):
    """The rate that matters most for this offense against this defense, by points per 100 when set to league average."""
    k = np.arange(13)
    base = nm.possession_dist(nm.combine(o, d, lg, h)) @ k
    out = []
    for i, name in enumerate(nm.RATES):
        o2, d2 = o.copy(), d.copy()
        o2[i] = lg[i]; d2[i] = lg[i]
        out.append((float(base - nm.possession_dist(nm.combine(o2, d2, lg, h)) @ k) * 100, name))
    return sorted(out, key=lambda x: -abs(x[0]))[:2]


def predict(R, a, hm, b2b_a, b2b_h, M, seed):
    lg, pace = R.lg(), R.team_pace(a) * R.team_pace(hm) / R.pace0
    P = {t: {"p": (R.prior_only(t, "o"), R.prior_only(t, "d")), "b": (R.team(t, "o"), R.team(t, "d"))} for t in (a, hm)}
    k = np.arange(13)

    def run(prior, season, home, rest, full=False):
        def rt(t, i):
            return np.clip(lg + prior * (P[t]["p"][i] - lg) + season * (P[t]["b"][i] - P[t]["p"][i]), 0.01, 0.99)
        sa, sh = -M["rest"] * b2b_a * rest, -M["rest"] * b2b_h * rest
        pa = nm.possession_dist(nm.combine(rt(a, 0), rt(hm, 1), lg, -M["h"] * home + sa))
        ph = nm.possession_dist(nm.combine(rt(hm, 0), rt(a, 1), lg, M["h"] * home + sh))
        A, H, ot = nm.simulate(pa, ph, pace, np.random.default_rng(seed), c=M["c"])
        return (A, H, ot) if full else float((H > A).mean())

    st = lambda p: 1 / (1 + np.exp(-(M["stack"][0] + M["stack"][1] * nm.lg_(np.clip(p, 1e-3, 1 - 1e-3)))))
    A, H, ot = run(1, 1, 1, 1, full=True)
    p_sim = float((H > A).mean())
    p = float(st(p_sim))
    # Shapley split of the gap from 50% over: last season, this season, home court, rest
    keys = ["prior", "season", "home", "rest"]
    v = {}
    for m in range(16):
        on = [(m >> j) & 1 for j in range(4)]
        v[m] = nm.lg_(np.clip(st(run(*on)), 1e-3, 1 - 1e-3)) if m != 15 else nm.lg_(np.clip(p, 1e-3, 1 - 1e-3))
    from math import factorial
    sh = {}
    for j, key in enumerate(keys):
        tot = 0.0
        for m in range(16):
            if (m >> j) & 1:
                continue
            s = bin(m).count("1")
            tot += factorial(s) * factorial(3 - s) / factorial(4) * (v[m | 1 << j] - v[m])
        sh[key] = tot
    base = v[0]
    gap = v[15] - base
    scale = (p - float(st(run(0, 0, 0, 0)))) / gap if abs(gap) > 1e-9 else 0.0
    parts = {k_: round(sh[k_] * scale, 4) for k_ in keys}
    parts["base"] = round(float(st(run(0, 0, 0, 0))) - 0.5, 4)
    M_ = H - A
    q = np.percentile(M_, [10, 25, 50, 75, 90])
    lg_h = M["h"]
    return {"p": round(p, 4), "p_sim": round(p_sim, 4), "parts": parts, "pace": round(pace, 1),
            "margin": {"mean": round(float(M_.mean()), 1), "sd": round(float(M_.std()), 1), "q": [int(x) for x in q]},
            "ot": round(float((ot > 0).mean()), 4), "total": int(np.median(A + H)), "pts": [round(float(A.mean()), 1), round(float(H.mean()), 1)],
            "info": {a: team_info(R, a, lg), hm: team_info(R, hm, lg)},
            "edges": {hm: edges(R.team(hm, "o"), R.team(a, "d"), lg, lg_h), a: edges(R.team(a, "o"), R.team(hm, "d"), lg, -lg_h)}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    args = ap.parse_args()
    today = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else datetime.now(ET).date()
    CACHE.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    prior_path = OUT / "prior.json"
    if (RAW / "team_games.parquet").exists() and (RAW / "model.json").exists():
        # local run: rebuild last season's ratings from the raw history and save a small copy for the GitHub Action
        M = json.loads((RAW / "model.json").read_text())
        prev, lgp, pacep = nm.season_table(nm.load(), SEASON - 1)
        prior_path.write_text(json.dumps({"M": M, "lg": lgp.tolist(), "pace": pacep,
                                          "teams": {t: {"o": v["o"].tolist(), "d": v["d"].tolist(), "pace": v["pace"]} for t, v in prev.items()}}))
    else:
        # GitHub Action: no raw history there, so use the saved copy
        P = json.loads(prior_path.read_text())
        M, lgp, pacep = P["M"], np.array(P["lg"]), P["pace"]
        prev = {t: {"o": np.array(v["o"]), "d": np.array(v["d"]), "pace": v["pace"]} for t, v in P["teams"].items()}
    R = nm.Ratings(prev, lgp, pacep, M["rho"], M["K"])
    X, slate = season_so_far(today)
    for _, day in X.groupby("date", sort=True) if len(X) else []:
        for _, g in day.iterrows():
            R.add(g, day[(day.gid == g.gid) & (day.team != g.team)].iloc[0], g.team)
    last = X.groupby("team").date.max() if len(X) else pd.Series(dtype="datetime64[ns]")
    yday = pd.Timestamp(today - timedelta(days=1))
    rec = {(t): (int((X[(X.team == t)].pts > X[(X.team == t)].opp_pts).sum()), int((X[(X.team == t)].pts < X[(X.team == t)].opp_pts).sum())) for t in R.np_}

    picks_path = OUT / "picks.json"
    picks = json.loads(picks_path.read_text()) if picks_path.exists() else {}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    games = []
    for e in slate:
        c = {x["homeAway"]: x for x in e["competitions"][0]["competitors"]}
        a, hm = (CODE.get(c[s]["team"]["abbreviation"], c[s]["team"]["abbreviation"]) for s in ("away", "home"))
        state = e["status"]["type"]["state"]
        g = {"id": e["id"], "time": e["date"], "away": a, "home": hm, "state": state, "status": e["status"]["type"]["shortDetail"],
             "names": {a: c["away"]["team"]["displayName"], hm: c["home"]["team"]["displayName"]},
             "rec": {a: rec.get(a, (0, 0)), hm: rec.get(hm, (0, 0))},
             "b2b": {a: int(a in last and last[a] == yday), hm: int(hm in last and last[hm] == yday)}}
        if state == "pre" or e["id"] not in picks:
            if state == "pre":
                g.update(predict(R, a, hm, g["b2b"][a], g["b2b"][hm], M, seed=int(e["id"]) % 100000))
                picks[e["id"]] = {"date": str(today), "time": e["date"], "away": a, "home": hm, "p": g["p"], "made": now,
                                  "margin": g["margin"]["mean"]}
            else:
                g["nopick"] = True
        else:
            g["locked"] = picks[e["id"]]
            g["p"] = picks[e["id"]]["p"]
        games.append(g)
    # grade every pick whose game is now final
    finals = {}
    for d in pd.date_range(min([p["date"] for p in picks.values()] or [str(today)]), today):
        for e in board(d.date(), fresh=(today - d.date()).days <= 1).get("events", []):
            if e["status"]["type"]["state"] == "post":
                c = {x["homeAway"]: int(x["score"]) for x in e["competitions"][0]["competitors"]}
                finals[e["id"]] = [c["away"], c["home"]]
    for gid, p in picks.items():
        if gid in finals:
            p["final"] = finals[gid]
            p["right"] = int((p["p"] > 0.5) == (finals[gid][1] > finals[gid][0]))
    picks_path.write_text(json.dumps(picks, indent=1))
    graded = [p for p in picks.values() if "final" in p]
    y = np.array([int(p["final"][1] > p["final"][0]) for p in graded]); pr = np.array([p["p"] for p in graded])
    summary = {"n": len(graded), "right": int(sum(p["right"] for p in graded)),
               "brier": round(float(((pr - y) ** 2).mean()), 4) if len(graded) else None}
    out = {"date": str(today), "made": now, "games": games, "summary": summary, "season_games": int(X.gid.nunique()) if len(X) else 0}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "today.js").write_text("window.RS_NBA_TODAY=" + json.dumps(out, separators=(",", ":")) + ";\n", encoding="utf-8")
    (OUT / "record.js").write_text("window.RS_NBA_PICKS=" + json.dumps(picks, separators=(",", ":")) + ";\n", encoding="utf-8")
    print(today, len(games), "games |", out["season_games"], "games this season so far |", summary)
    for g in games:
        if "p" in g:
            print(f"  {g['away']} @ {g['home']}: home {g['p']:.1%}", "" if "margin" not in g else f"margin {g['margin']['mean']:+.1f}")


if __name__ == "__main__":
    main()
