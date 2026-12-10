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

import history as HI
import nba_locks as LK
import nfl_data as ND
import nfl_model as NM
import nfl_players as NP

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
    wk, typ = sb.get("week", {}).get("number"), sb.get("season", {}).get("type", 2)
    key = f"{SEASON}-{wk:02d}" if typ == 2 else f"{SEASON}-p{wk}"
    return sb["events"], wk, key, (f"Wk {wk}" if typ == 2 else f"Playoffs {wk}")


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


# home stadiums (lat, lon) for the kickoff wind forecast; domes and closed roofs get no wind, as in the history
STADIUM = {"ARI": (33.528, -112.263), "ATL": (33.755, -84.401), "BAL": (39.278, -76.623), "BUF": (42.774, -78.787), "CAR": (35.226, -80.853),
           "CHI": (41.862, -87.617), "CIN": (39.095, -84.516), "CLE": (41.506, -81.700), "DAL": (32.748, -97.093), "DEN": (39.744, -105.020),
           "DET": (42.340, -83.046), "GB": (44.501, -88.062), "HOU": (29.685, -95.411), "IND": (39.760, -86.164), "JAX": (30.324, -81.637),
           "KC": (39.049, -94.484), "LV": (36.091, -115.184), "LAC": (33.953, -118.339), "LA": (33.953, -118.339), "MIA": (25.958, -80.239),
           "MIN": (44.974, -93.258), "NE": (42.091, -71.264), "NO": (29.951, -90.081), "NYG": (40.813, -74.074), "NYJ": (40.813, -74.074),
           "PHI": (39.901, -75.168), "PIT": (40.447, -80.016), "SF": (37.403, -121.970), "SEA": (47.595, -122.332), "TB": (27.976, -82.503),
           "TEN": (36.166, -86.771), "WAS": (38.908, -76.864)}


def kickoff_wind(home, kick_iso, roof):
    """Sustained wind (mph, 10 m) at kickoff from Open-Meteo's free forecast; 0 under a roof. None if unavailable."""
    if roof not in ("outdoors", "open"):
        return 0.0
    if home not in STADIUM:
        return None
    k = datetime.fromisoformat(kick_iso.replace("Z", "+00:00")).astimezone(timezone.utc)
    lat, lon = STADIUM[home]
    try:
        d = S.get("https://api.open-meteo.com/v1/forecast", params={"latitude": lat, "longitude": lon, "hourly": "wind_speed_10m", "wind_speed_unit": "mph",
                                                                     "timezone": "UTC", "start_date": f"{k:%Y-%m-%d}", "end_date": f"{k:%Y-%m-%d}"}, timeout=30).json()
        hrs, ws = d["hourly"]["time"], d["hourly"]["wind_speed_10m"]
        i = min(range(len(hrs)), key=lambda j: abs(datetime.fromisoformat(hrs[j]).replace(tzinfo=timezone.utc) - k))
        return float(ws[i]) if ws[i] is not None else None
    except (requests.RequestException, KeyError, ValueError):
        return None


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


SHOWN_RUNNERS = 4      # the NFL page shows the first 4 runners-up


def on_sunday(c):
    return datetime.fromisoformat(c["time"].replace("Z", "+00:00")).astimezone(ET).weekday() == 6


def player_slate(cur, runners, cands, state, now):
    """Player lock of the week + runners-up.

    Props are only pulled for games within 36 hours (odds credits), so early in the week only the
    Thursday game has lines. Each pick freezes at its own game's kickoff; everything else keeps updating
    as later games' lines come in, so Sunday props get a look. Thursday picks can stay if they are truly
    the best, but once any Sunday prop qualifies, at least one is always in the lock or the shown runners."""
    started = lambda c: state.get(c["gid"], "post") != "pre"
    key = lambda c: (c["gid"], c["pick"])
    made = now.strftime("%Y-%m-%dT%H:%MZ")
    fresh = LK.best(cands)
    if cur is None or not started(cur):
        lock = {**fresh[0], "made": made} if fresh else cur         # no lines this run (e.g. odds error): keep the last pick
    else:
        lock = cur
    used = {key(lock)} if lock else set()
    keep = [r for r in runners if started(r) and key(r) not in used]            # frozen at their kickoff
    used |= {key(r) for r in keep}
    out = keep + [c for c in fresh if key(c) not in used]
    out.sort(key=lambda c: -c["edge"])
    out = out[:SHOWN_RUNNERS + 1]
    shown = ([lock] if lock else []) + out[:SHOWN_RUNNERS]
    if not any(on_sunday(c) for c in shown):
        sun = [c for c in LK.best([c for c in cands if on_sunday(c)]) if key(c) not in used]
        if sun:
            # the best Sunday prop takes the place of the weakest runner-up that hasn't started yet
            slot = next((i for i in range(min(len(out), SHOWN_RUNNERS) - 1, -1, -1) if not started(out[i])), None)
            if slot is None or len(out) < SHOWN_RUNNERS:
                out.insert(min(len(out), SHOWN_RUNNERS - 1), sun[0])
            else:
                out[slot] = sun[0]
            out = out[:SHOWN_RUNNERS + 1]
    return lock, out


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--rebuild", nargs="*", default=[], help="ESPN ids of started games: rebuild the projection from pregame data, labeled as rebuilt")
    a = ap.parse_args()
    if not a.no_fetch:
        fetch_season()
        NP.fetch(SEASON)
    ST = NP.status(SEASON)
    SNAPS = pd.read_csv(NP.EXTRA / f"snap_counts_{SEASON}.csv", low_memory=False)
    M = json.loads((RAW / "model.json").read_text()) if (RAW / "model.json").exists() else json.loads((OUT / "model_params.json").read_text())
    QA = json.loads((RAW / "qb_adj.json").read_text()) if (RAW / "qb_adj.json").exists() else M["qb_adj"]
    (OUT / "model_params.json").write_text(json.dumps({**{k: M[k] for k in ("chosen", "keep", "stack", "wind") if k in M}, "qb_adj": QA}))
    T, P26, G = team_rows()
    R = NM.Ratings(T, SEASON, M["chosen"]["rho"], M["chosen"]["K"])
    for _, r in T[T.season == SEASON].iterrows():
        R.add(r)
    lg = R.norm(sum(v for v in R.co.values()) + R.lg0 * 200)
    events, week, hkey, hlabel = week_events()
    HS = HI.History("nfl", OUT, CODE)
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
        rebuild = state != "pre" and e["id"] in a.rebuild
        if state == "pre" or rebuild:
            odds, inj, wx = summary(e["id"])
            g.update(odds=odds, weather=wx, injuries={t: [i for i in v if i["status"] in ("Out", "Doubtful", "Questionable")] for t, v in inj.items()})
            roles = {}
            for side_, tm in (("home", h_), ("away", a_)):
                try:
                    roles[tm] = NP.depth(c[side_]["team"]["id"], ST)
                except requests.RequestException:
                    roles[tm] = {}
            def qb_pick(tm):                      # depth-chart QB1 if he's healthy, else the next healthy one
                for gid in roles[tm].get("qb", []):
                    if ST.get(gid, {}).get("play", 1) >= 0.5:
                        return gid, ST[gid]["name"]
                return starter(T, P26, tm, inj)
            qh, qa = qb_pick(h_), qb_pick(a_)
            ph = NM.matchup(R.side(h_, "o"), R.side(a_, "d"), lg, M["chosen"]["h"])
            pa = NM.matchup(R.side(a_, "o"), R.side(h_, "d"), lg, -M["chosen"]["h"])
            pace = (R.team_pace(h_) + R.team_pace(a_)) / 2
            rng = np.random.default_rng(int(e["id"]) % 100000)
            A, H, ot, DET = NM.simulate(ph, pa, pace, rng, detail=True)
            # tonight's QBs vs each team's usual passing, in points (measured on 2021-23; margins only, it hurt totals)
            qadj = QA["b_margin"] * (R.qb_rel(h_, qh[0]) - R.qb_rel(a_, qa[0]))
            half = int(round(qadj / 2))
            H, A = H + half, A - (int(round(qadj)) - half)
            p_sim = float((H > A).mean() + 0.5 * (H == A).mean())
            # wind at kickoff lowers scoring (fit on 2021-23, checked on 2024-25); it moves totals, not who wins
            grow = G[G.espn.astype(str) == str(e["id"])]
            roof = grow.roof.iloc[0] if len(grow) else None
            wmph = kickoff_wind(h_, e["date"], roof)
            W_ = M.get("wind") or {}
            wadj = float(W_.get("b", 0.0) * max((wmph or 0.0) - W_.get("thr", 99), 0.0))
            wx = {**(wx or {}), "wind": None if wmph is None else round(wmph), "roof": roof, "adj": round(wadj, 1)}
            g["weather"] = wx
            TOT = A + H + wadj
            feats = {"qb": R.qb_epa(qh[0]) - R.qb_epa(qa[0]), "rest": 0.0, "div": 0}
            z = st["b0"] + st["coef"][0] * NM.lg_(np.clip(p_sim, 1e-3, 1 - 1e-3)) + sum(cf * feats[k] for cf, k in zip(st["coef"][1:], M["keep"]))
            p = float(1 / (1 + np.exp(-z)))
            q = np.percentile(H - A, [10, 25, 50, 75, 90])
            drive = lambda pp: {k: round(float(v), 3) for k, v in zip(NM.OUTC, pp)}
            g.update(p=round(p, 4), p_sim=round(p_sim, 4), qb={h_: qh[1], a_: qa[1]}, qb_adj=round(float(qadj), 1),
                     margin={"mean": round(float((H - A).mean()), 1), "sd": round(float((H - A).std()), 1), "q": [int(v) for v in q]},
                     total=int(round(float(np.median(TOT)))), pts=[round(float(A.mean() + wadj / 2), 1), round(float(H.mean() + wadj / 2), 1)], ot=round(float(ot.mean()), 4),
                     close=round(float((np.abs(H - A) <= 3).mean()), 3), drives={h_: drive(ph), a_: drive(pa)}, pace=round(pace, 1))
            if rebuild:
                pass
            elif g["id"] not in picks or picks[g["id"]].get("state", "pre") == "pre":
                picks[g["id"]] = {"week": week, "time": e["date"], "away": a_, "home": h_, "p": g["p"], "margin": g["margin"]["mean"], "made": now.strftime("%Y-%m-%dT%H:%MZ")}
            for x in ([] if rebuild else LK.game_candidates(e["id"], a_, h_, odds, H - A, TOT, p)):
                x["raw"] = x["ours"]
                x["ours"] = x["book"] + LK.SHRINK * (x["raw"] - x["book"])     # the market beat us in testing: meet it halfway
                x["edge"] = x["ours"] - x["book"]
                game_c.append({**x, "away": a_, "home": h_, "time": e["date"]})
            # player box scores: who plays (roster, injury report, depth chart), built play by play in every simulation
            T26 = T[T.season == SEASON]
            box, samples = {}, {}
            for tm, key_, pts_s in ((h_, "h", H), (a_, "a", A)):
                sims_ = {"pts": pts_s, "td": DET[key_]["td"], "to": DET[key_]["to"], "drives": DET[key_]["drives"],
                         "margin": (H - A) if key_ == "h" else (A - H)}
                box[tm], samples[tm] = NP.project(tm, P26, T26, SNAPS, ST, roles.get(tm, {}), (qh if tm == h_ else qa)[0], sims_, rng)
            g["box"] = box
            g["out"] = {tm: sorted({v["name"] + (f" ({v['note']})" if v["note"] else "") for v in ST.values()
                                    if v["team"] == tm and v["play"] == 0 and v["pos"] in ("QB", "RB", "WR", "TE") and v["note"] in ("Out", "injured reserve")})[:8] for tm in (h_, a_)}
            pr = None if rebuild else prop_events.get(LK.nickname(g["names"][h_]))
            if pr:
                pairs = {}
                for r_ in pr:
                    if r_["market"] in PROP_STAT and r_["line"] is not None:
                        pairs.setdefault((r_["market"], r_["player"], r_["line"]), {})[r_["side"].lower()] = r_
                for (mk, player, line), sides in pairs.items():
                    if "over" not in sides or "under" not in sides:
                        continue
                    hit = [(tm, s_) for tm, d_ in samples.items() for nm_, s_ in d_.items() if LK.name_key(nm_) == LK.name_key(player)]
                    stat = PROP_STAT[mk][0]
                    if not hit or stat not in hit[0][1]:
                        continue
                    tm, s_ = hit[0]
                    xs = s_[stat]
                    raw = float((xs > line).mean() / max(1 - (xs == line).mean(), 1e-9))
                    bo, bu = LK.fair(sides["over"]["price"], sides["under"]["price"])
                    for side, rr, book in (("over", raw, bo), ("under", 1 - raw, bu)):
                        ours = book + LK.SHRINK * (rr - book)
                        prop_c.append({"gid": e["id"], "type": "prop", "stat": PROP_STAT[mk][1], "player": player, "pid": player, "team": tm,
                                       "pick": f"{player} {side} {line:g} {PROP_STAT[mk][1]}", "side": side, "line": line, "price": sides[side]["price"],
                                       "ours": ours, "raw": rr, "book": book, "edge": ours - book, "proj": int(np.median(xs)), "away": a_, "home": h_, "time": e["date"]})
            if rebuild:                                   # keep the real pregame pick; add the rebuilt projection next to it
                saved = HS.get(hkey, g["id"]) or {}
                g.update({k: saved[k] for k in ("p", "fin", "right") if k in saved}, rebuilt=True, locked=True)
                HS.file(hkey)["games"][g["id"]] = json.loads(json.dumps(g, default=float))
        else:
            saved = HS.get(hkey, g["id"])
            if saved and saved.get("p") is not None:          # the pregame prediction, frozen at kickoff
                g = {**saved, **{k: g[k] for k in ("state", "status", "score", "rec")}, "locked": True}
            elif g["id"] in picks:
                g["p"] = picks[g["id"]]["p"]; g["locked"] = True
        HS.record(hkey, hlabel, g)
        games.append(g)
    HS.finalize(now)
    for g in games:
        fin = (HS.get(hkey, g["id"]) or {}).get("fin")
        if fin:
            g["fin"] = fin
            if g.get("p") is not None and fin["score"][0] != fin["score"][1]:
                g["right"] = int((g["p"] > 0.5) == (fin["score"][1] > fin["score"][0]))
    HS.save()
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
        if kind == "player":
            wk["player"], wk["player_runners"] = player_slate(cur, wk.get("player_runners", []), cands, state, now)
            if wk["player"] is None:
                wk.pop("player")
            continue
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
            # ESPN's final box score first (ready right after the game); nflverse as a fallback
            fin = next((f["games"][lk["gid"]].get("fin") for f in [HS.file(k) for k in HS.index] if lk["gid"] in f["games"]), None)
            if fin:
                col = {"passing yards": "pass_yds", "receiving yards": "rec_yds", "rushing yards": "rush_yds"}[lk["stat"]]
                row = [r for r in fin["box"].get(lk["team"], []) if LK.name_key(r["name"]) == LK.name_key(lk["player"])]
                lk["result"] = "void" if not row else LK.grade_prop(lk, float(row[0].get(col, 0)))
                if row:
                    lk["actual"] = float(row[0].get(col, 0))
                lk["units"] = round(LK.units(lk["result"], lk["price"]), 3)
                continue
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
    hist = [{"week": w, **{k: v.get(k) for k in ("game", "player")}} for w, v in sorted(locks.items(), key=lambda kv: -int(kv[0])) if w != str(week)][:30]
    out = {"week": week, "hkey": hkey, "hlabel": hlabel, "made": now.strftime("%Y-%m-%dT%H:%MZ"), "games": games, "locks": {"week": wk, "record": rec, "log": log, "history": hist},
           "summary": {"n": len(graded), "right": int(sum(p_["right"] for p_ in graded))}, "season_games": int(T[T.season == SEASON].game_id.nunique())}
    (OUT / "week.js").write_text("window.RS_NFL_WEEK=" + json.dumps(out, separators=(",", ":"), default=float) + ";\n", encoding="utf-8")
    print("week", week, len(games), "games |", out["season_games"], "played this season |", log)
    for g in games:
        if "margin" in g:
            print(f"  {g['away']} @ {g['home']}: home {g['p']:.1%}  margin {g['margin']['mean']:+.1f}  total {g['total']}  QBs {g['qb']}")


if __name__ == "__main__":
    main()
