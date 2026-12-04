"""Weekly NFL run: refresh this season from nflverse, rate every team, simulate this week's games 10,000 times.

  python scripts/nfl_weekly.py            # downloads the latest 2026 play-by-play (~14 MB) and schedule first
  python scripts/nfl_weekly.py --no-fetch

Writes nfl/data/week.js, keeps nfl/data/picks.json and nfl/data/locks.json (picks lock at kickoff).
Last season's ratings come from ../raw/nfl/team_games.parquet locally, or nfl/data/prior.json in the GitHub Action.
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

import nba_locks as LK
import nfl_data as ND
import nfl_model as NM

HERE = Path(__file__).resolve().parents[1]
RAW = HERE.parent / "raw" / "nfl"
OUT = HERE / "nfl" / "data"
ET = ZoneInfo("America/New_York")
SEASON = 2026
ESPN = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"
ODDS = "https://api.the-odds-api.com/v4/sports/americanfootball_nfl"
PROP_MARKETS = os.environ.get("NFL_ODDS_MARKETS", "player_pass_yds,player_reception_yds")
PROP_STAT = {"player_pass_yds": ("pass", "passing yards"), "player_reception_yds": ("rec", "receiving yards"), "player_rush_yds": ("rush", "rushing yards")}
CODE = {"WSH": "WAS", "LAR": "LA"}            # ESPN -> nflverse team codes
S = requests.Session(); S.headers["User-Agent"] = "rinksense-nfl/1.0"


def fetch_season():
    (RAW / "pbp").mkdir(parents=True, exist_ok=True)
    for url, path in ((f"https://github.com/nflverse/nflverse-data/releases/download/pbp/play_by_play_{SEASON}.csv.gz", RAW / "pbp" / f"play_by_play_{SEASON}.csv.gz"),
                      ("https://github.com/nflverse/nfldata/raw/master/data/games.csv", RAW / "games.csv")):
        r = S.get(url, timeout=120); r.raise_for_status(); path.write_bytes(r.content)


def team_rows():
    """Last season (prior) + this season so far, in the backtest's shape."""
    G = pd.read_csv(RAW / "games.csv")
    t26, p26 = ND.season(SEASON)
    keep = ["game_id", "gameday", "gametime", "home_score", "away_score", "away_rest", "home_rest", "spread_line", "total_line", "away_moneyline",
            "home_moneyline", "home_spread_odds", "away_spread_odds", "div_game", "roof", "temp", "wind", "away_qb_id", "home_qb_id", "espn"]
    t26 = t26.merge(G[keep], on="game_id", how="left")
    t26["pts"] = np.where(t26.home == 1, t26.home_score, t26.away_score)
    t26["opp_pts"] = np.where(t26.home == 1, t26.away_score, t26.home_score)
    if (RAW / "team_games.parquet").exists():
        prev = pd.read_parquet(RAW / "team_games.parquet")
        prev = prev[prev.season == SEASON - 1]
        (OUT / "prior.json").write_text(prev.drop(columns=[c for c in prev.columns if prev[c].dtype == "datetime64[ns]"]).to_json(orient="records"))
    else:
        prev = pd.read_json(OUT / "prior.json")
    T = pd.concat([prev, t26], ignore_index=True)
    T["date"] = pd.to_datetime(T.gameday)
    o = T[["game_id", "team"] + NM.OUTC + ["drives", "pass_epa", "dropbacks"]].rename(columns={"team": "opp", **{c: "d_" + c for c in NM.OUTC + ["drives", "pass_epa", "dropbacks"]}})
    T = T.merge(o, on=["game_id", "opp"]).sort_values(["date", "game_id", "home"]).reset_index(drop=True)
    return T, p26, G


def week_events():
    sb = S.get(f"{ESPN}/scoreboard", timeout=30).json()
    return sb["events"], sb.get("week", {}).get("number")


def summary(eid):
    d = S.get(f"{ESPN}/summary", params={"event": eid}, timeout=30).json()
    pc = d.get("pickcenter") or []
    pc = ([p for p in pc if "draftkings" in p.get("provider", {}).get("name", "").lower()] or pc)
    odds = None
    if pc:
        p = pc[0]; h, a = p.get("homeTeamOdds", {}), p.get("awayTeamOdds", {})
        num = lambda v: float(v) if v not in (None, "", "OFF") else None
        odds = {"details": p.get("details"), "spread": num(p.get("spread")), "home_spread_odds": num(h.get("spreadOdds")), "away_spread_odds": num(a.get("spreadOdds")),
                "total": num(p.get("overUnder")), "over_odds": num(p.get("overOdds")), "under_odds": num(p.get("underOdds")),
                "home_ml": num(h.get("moneyLine")), "away_ml": num(a.get("moneyLine"))}
    inj = {}
    for t in d.get("injuries", []):
        inj[CODE.get(t["team"]["abbreviation"], t["team"]["abbreviation"])] = [{"name": i["athlete"]["displayName"], "pos": i["athlete"].get("position", {}).get("abbreviation", ""),
                                                                              "status": i.get("status", "")} for i in t.get("injuries", [])]
    w = d.get("gameInfo", {}).get("weather") or {}
    return odds, inj, {"temp": w.get("temperature"), "gust": w.get("gust"), "precip": w.get("precipitation")}


def starter(T, P26, team, inj):
    """Most recent starting QB, unless ESPN lists him Out: then the team's next QB by dropbacks this season."""
    x = T[(T.team == team) & (T.season == SEASON)].sort_values("date")
    if not len(x):
        return None, None
    qid = x.qb_id.iloc[-1]
    names = P26[(P26.role == "pass") & (P26.team == team)].groupby("pid").agg(n=("att", "sum"), name=("name", "first")).sort_values("n", ascending=False)
    out = {LK.name_key(i["name"]) for i in inj.get(team, []) if i["pos"] == "QB" and i["status"] == "Out"}
    nm = names.name.get(qid, "")
    def key(abbr):                                   # nflverse names are like "P.Mahomes"
        return abbr.split(".")[-1].lower()
    if any(key(nm) in o for o in out):
        alt = [(pid, r["name"]) for pid, r in names.iterrows() if pid != qid]
        if alt:
            return alt[0]
    return qid, nm


def player_box(P26, team, inj, pass_y, rush_y, rec_share_noise, rng):
    """Experimental: split simulated team yards by each player's share over his team's last 5 games."""
    x = P26[P26.team == team]
    weeks = sorted(x.week.unique())[-5:]
    x = x[x.week.isin(weeks)]
    out_names = {LK.name_key(i["name"]).split()[-1] for i in inj.get(team, []) if i["status"] == "Out"}
    rows = []
    for role, tot in (("rec", pass_y), ("rush", rush_y)):
        y = x[x.role == role].groupby(["pid", "name"]).yds.sum().reset_index()
        y = y[~y.name.str.split(".").str[-1].str.lower().isin(out_names)]
        if not len(y):
            continue
        share = np.clip(y.yds.values, 1, None) / np.clip(y.yds.values, 1, None).sum()
        D = rng.dirichlet(share * rec_share_noise + 1e-3, size=len(tot))
        sims = D * tot[:, None]
        for j, (pid, name) in enumerate(zip(y.pid, y.name)):
            rows.append({"pid": pid, "name": name, "role": role, "samples": sims[:, j]})
    return rows


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--no-fetch", action="store_true"); a = ap.parse_args()
    if not a.no_fetch:
        fetch_season()
    M = json.loads((RAW / "model.json").read_text()) if (RAW / "model.json").exists() else json.loads((OUT / "model_params.json").read_text())
    QA = json.loads((RAW / "qb_adj.json").read_text()) if (RAW / "qb_adj.json").exists() else M["qb_adj"]
    (OUT / "model_params.json").write_text(json.dumps({**{k: M[k] for k in ("chosen", "keep", "stack")}, "qb_adj": QA}))
    T, P26, G = team_rows()
    R = NM.Ratings(T, SEASON, M["chosen"]["rho"], M["chosen"]["K"])
    for _, r in T[T.season == SEASON].iterrows():
        R.add(r)
    lg = R.norm(sum(v for v in R.co.values()) + R.lg0 * 200)
    events, week = week_events()
    now = datetime.now(timezone.utc)
    picks_path, locks_path = OUT / "picks.json", OUT / "locks.json"
    picks = json.loads(picks_path.read_text()) if picks_path.exists() else {}
    games, game_c, prop_c, log = [], [], [], {}
    key = os.environ.get("ODDS_API_KEY")
    prop_events = {}
    if key:
        try:
            ev = S.get(f"{ODDS}/events", params={"apiKey": key}, timeout=30).json()
            for e in ev:
                kick = datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00"))
                if timedelta(0) < kick - now < timedelta(hours=36):        # only games within a day and a half: credits
                    r = S.get(f"{ODDS}/events/{e['id']}/odds", params={"apiKey": key, "regions": "us", "markets": PROP_MARKETS, "bookmakers": "draftkings", "oddsFormat": "american"}, timeout=30)
                    log["credits_left"] = r.headers.get("x-requests-remaining")
                    if r.ok:
                        rows = [{"market": m["key"], "side": o["name"], "player": o.get("description", ""), "line": o.get("point"), "price": o.get("price")}
                                for b in r.json().get("bookmakers", []) for m in b.get("markets", []) for o in m.get("outcomes", [])]
                        prop_events[LK.nickname(e["home_team"])] = rows
        except requests.RequestException as ex:
            log["errors"] = str(ex)[:160]
    else:
        log["props"] = "no ODDS_API_KEY set"
    st = M["stack"]
    for e in events:
        c = {x["homeAway"]: x for x in e["competitions"][0]["competitors"]}
        a_, h_ = (CODE.get(c[s]["team"]["abbreviation"], c[s]["team"]["abbreviation"]) for s in ("away", "home"))
        state = e["status"]["type"]["state"]
        g = {"id": e["id"], "time": e["date"], "away": a_, "home": h_, "state": state, "status": e["status"]["type"]["shortDetail"],
             "names": {a_: c["away"]["team"]["displayName"], h_: c["home"]["team"]["displayName"]},
             "rec": {a_: c["away"].get("records", [{}])[0].get("summary", ""), h_: c["home"].get("records", [{}])[0].get("summary", "")},
             "score": [c["away"].get("score"), c["home"].get("score")]}
        if state == "pre":
            odds, inj, wx = summary(e["id"])
            g.update(odds=odds, weather=wx, injuries={t: [i for i in v if i["status"] in ("Out", "Doubtful", "Questionable")] for t, v in inj.items()})
            qh, qa = starter(T, P26, h_, inj), starter(T, P26, a_, inj)
            ph = NM.matchup(R.side(h_, "o"), R.side(a_, "d"), lg, M["chosen"]["h"])
            pa = NM.matchup(R.side(a_, "o"), R.side(h_, "d"), lg, -M["chosen"]["h"])
            pace = (R.team_pace(h_) + R.team_pace(a_)) / 2
            rng = np.random.default_rng(int(e["id"]) % 100000)
            A, H, ot = NM.simulate(ph, pa, pace, rng)
            # tonight's QBs vs each team's usual passing, in points (measured on 2021-23; margins only, it hurt totals)
            qadj = QA["b_margin"] * (R.qb_rel(h_, qh[0]) - R.qb_rel(a_, qa[0]))
            half = int(round(qadj / 2))
            H, A = H + half, A - (int(round(qadj)) - half)
            p_sim = float((H > A).mean() + 0.5 * (H == A).mean())
            feats = {"qb": R.qb_epa(qh[0]) - R.qb_epa(qa[0]), "rest": 0.0, "div": 0}
            z = st["b0"] + st["coef"][0] * NM.lg_(np.clip(p_sim, 1e-3, 1 - 1e-3)) + sum(cf * feats[k] for cf, k in zip(st["coef"][1:], M["keep"]))
            p = float(1 / (1 + np.exp(-z)))
            q = np.percentile(H - A, [10, 25, 50, 75, 90])
            drive = lambda pp: {k: round(float(v), 3) for k, v in zip(NM.OUTC, pp)}
            g.update(p=round(p, 4), p_sim=round(p_sim, 4), qb={h_: qh[1], a_: qa[1]}, qb_adj=round(float(qadj), 1),
                     margin={"mean": round(float((H - A).mean()), 1), "sd": round(float((H - A).std()), 1), "q": [int(v) for v in q]},
                     total=int(np.median(A + H)), pts=[round(float(A.mean()), 1), round(float(H.mean()), 1)], ot=round(float(ot.mean()), 4),
                     close=round(float((np.abs(H - A) <= 3).mean()), 3), drives={h_: drive(ph), a_: drive(pa)}, pace=round(pace, 1))
            if g["id"] not in picks or picks[g["id"]].get("state", "pre") == "pre":
                picks[g["id"]] = {"week": week, "time": e["date"], "away": a_, "home": h_, "p": g["p"], "margin": g["margin"]["mean"], "made": now.strftime("%Y-%m-%dT%H:%MZ")}
            for x in LK.game_candidates(e["id"], a_, h_, odds, H - A, A + H, p):
                x["raw"] = x["ours"]
                x["ours"] = x["book"] + LK.SHRINK * (x["raw"] - x["book"])     # the market beat us in testing: meet it halfway
                x["edge"] = x["ours"] - x["book"]
                game_c.append({**x, "away": a_, "home": h_, "time": e["date"]})
            # experimental player yards: team yards scaled with simulated scoring
            box = {}
            for tm, opp, pts_s, ep in ((h_, a_, H, float(H.mean())), (a_, h_, A, float(A.mean()))):
                x26 = T[(T.season == SEASON) & (T.team == tm)]
                o26 = T[(T.season == SEASON) & (T.team == opp)]
                lgp, lgr = T[T.season == SEASON].pass_yds.mean(), T[T.season == SEASON].rush_yds.mean()
                exp_p = (x26.pass_yds.mean() if len(x26) else lgp) * ((T[(T.season == SEASON) & (T.opp == opp)].pass_yds.mean() if len(o26) else lgp) / lgp)
                exp_r = (x26.rush_yds.mean() if len(x26) else lgr) * ((T[(T.season == SEASON) & (T.opp == opp)].rush_yds.mean() if len(o26) else lgr) / lgr)
                f = np.clip(pts_s / max(ep, 1), 0.2, 3) ** 0.5 * np.exp(rng.normal(0, 0.12, len(pts_s)))
                rows = player_box(P26, tm, inj, exp_p * f, exp_r * f, 40, rng)
                qn = (g["qb"].get(tm) or "")
                rows.append({"pid": "qb", "name": qn, "role": "pass", "samples": exp_p * f * 1.07})   # passing yards include sack yardage lost; ~7% back
                box[tm] = rows
            g["box"] = {tm: sorted([{"name": r_["name"], "role": r_["role"], "yds": int(np.median(r_["samples"]))} for r_ in rows if np.median(r_["samples"]) >= 8],
                                   key=lambda r_: (r_["role"] != "pass", -r_["yds"]))[:9] for tm, rows in box.items()}
            pr = prop_events.get(LK.nickname(g["names"][h_]))
            if pr:
                allp = {}
                for tm, rows in box.items():
                    for r_ in rows:
                        allp[LK.name_key(r_["name"].replace(".", " "))] = (tm, r_)
                for (mk, pk, line), sides in {}.items():
                    pass
                pairs = {}
                for r_ in pr:
                    if r_["market"] in PROP_STAT and r_["line"] is not None:
                        pairs.setdefault((r_["market"], r_["player"], r_["line"]), {})[r_["side"].lower()] = r_
                for (mk, player, line), sides in pairs.items():
                    if "over" not in sides or "under" not in sides:
                        continue
                    last = LK.name_key(player).split()[-1]
                    first = LK.name_key(player)[0]
                    hit = [(tm, r_) for tm, rows in box.items() for r_ in rows if r_["role"] == PROP_STAT[mk][0] and r_["name"].split(".")[-1].lower() == last and r_["name"][0].lower() == first]
                    if not hit:
                        continue
                    tm, r_ = hit[0]
                    xs = r_["samples"]
                    raw = float((xs > line).mean())
                    bo, bu = LK.fair(sides["over"]["price"], sides["under"]["price"])
                    for side, rr, book in (("over", raw, bo), ("under", 1 - raw, bu)):
                        ours = book + LK.SHRINK * (rr - book)
                        prop_c.append({"gid": e["id"], "type": "prop", "stat": PROP_STAT[mk][1], "player": player, "pid": r_["pid"], "team": tm,
                                       "pick": f"{player} {side} {line:g} {PROP_STAT[mk][1]}", "side": side, "line": line, "price": sides[side]["price"],
                                       "ours": ours, "raw": rr, "book": book, "edge": ours - book, "proj": int(np.median(xs)), "away": a_, "home": h_, "time": e["date"]})
        elif g["id"] in picks:
            g["p"] = picks[g["id"]]["p"]; g["locked"] = True
        games.append(g)
    # grade finished picks from nflverse results
    res = G.set_index("espn")
    for gid, pk in picks.items():
        try:
            row = res.loc[int(gid)]
        except (KeyError, ValueError):
            continue
        if pd.notna(row.home_score):
            pk["final"] = [int(row.away_score), int(row.home_score)]
            pk["right"] = int((pk["p"] > 0.5) == (row.home_score > row.away_score)) if row.home_score != row.away_score else None
    picks_path.write_text(json.dumps(picks, indent=1))
    # lock of the week: changes until its game kicks off, then frozen
    locks = json.loads(locks_path.read_text()) if locks_path.exists() else {}
    wk = locks.setdefault(str(week), {})
    state = {g["id"]: g["state"] for g in games}
    for kind, cands in (("game", game_c), ("player", prop_c)):
        cur = wk.get(kind)
        if cur is None or state.get(cur["gid"], "post") == "pre":
            top = LK.best(cands)
            if top:
                wk[kind] = {**top[0], "made": now.strftime("%Y-%m-%dT%H:%MZ")}
            wk[kind + "_runners"] = top[1:]
    for w, v in locks.items():
        lk = v.get("game")
        if lk and "result" not in lk:
            fin = picks.get(lk["gid"], {}).get("final")
            if fin:
                lk["result"] = LK.grade_game(lk, fin, lk["home"], lk["away"]); lk["units"] = round(LK.units(lk["result"], lk["price"]), 3)
        lk = v.get("player")
        if lk and "result" not in lk:
            gm = G[G.espn == int(lk["gid"])] if "espn" in G else pd.DataFrame()
            if len(gm) and pd.notna(gm.home_score.iloc[0]):
                pg = P26[(P26.game_id == gm.game_id.iloc[0]) & (P26.role == {"passing yards": "pass", "receiving yards": "rec", "rushing yards": "rush"}[lk["stat"]])]
                last = LK.name_key(lk["player"]).split()[-1]
                m = pg[pg.name.str.split(".").str[-1].str.lower() == last]
                lk["result"] = "void" if not len(m) else LK.grade_prop(lk, float(m.yds.iloc[0]))
                if len(m):
                    lk["actual"] = float(m.yds.iloc[0])
                lk["units"] = round(LK.units(lk["result"], lk["price"]), 3)
    locks_path.write_text(json.dumps(locks, indent=1))
    rec = {k: {"w": 0, "l": 0, "p": 0, "units": 0.0} for k in ("game", "player")}
    for v in locks.values():
        for k in ("game", "player"):
            lk = v.get(k)
            if lk and lk.get("result") in ("win", "loss", "push"):
                rec[k][{"win": "w", "loss": "l", "push": "p"}[lk["result"]]] += 1; rec[k]["units"] = round(rec[k]["units"] + lk["units"], 2)
    graded = [p_ for p_ in picks.values() if p_.get("right") is not None]
    out = {"week": week, "made": now.strftime("%Y-%m-%dT%H:%MZ"), "games": games, "locks": {"week": wk, "record": rec, "log": log},
           "summary": {"n": len(graded), "right": int(sum(p_["right"] for p_ in graded))}, "season_games": int(T[T.season == SEASON].game_id.nunique())}
    (OUT / "week.js").write_text("window.RS_NFL_WEEK=" + json.dumps(out, separators=(",", ":"), default=float) + ";\n", encoding="utf-8")
    print("week", week, len(games), "games |", out["season_games"], "played this season |", log)
    for g in games:
        if "margin" in g:
            print(f"  {g['away']} @ {g['home']}: home {g['p']:.1%}  margin {g['margin']['mean']:+.1f}  total {g['total']}  QBs {g['qb']}")


if __name__ == "__main__":
    main()
