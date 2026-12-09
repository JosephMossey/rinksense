"""Daily NHL run: pull this season's finished games, update every team, goalie and skater, predict today's games.

  python scripts/nhl_daily.py                 # today (US Eastern date)
  python scripts/nhl_daily.py --date 2026-12-10

Needs ../raw/nhl/model.json and players_model.json locally (nhl_model.py, nhl_players.py); the GitHub Action
uses the saved copy in nhl/data/prior.json instead. Writes nhl/data/today.js, record.js, locks.json, picks.json
and history/. A pick can change until its game starts, then it is locked; finished games get graded.
"""
import argparse
import json
import math
import os
import re
from collections import Counter, deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
from scipy.stats import nbinom, poisson

import history as HI
import nba_locks as L_
import nhl_fetch as F
import nhl_model as N
import nhl_players as NP

HERE = Path(__file__).resolve().parents[1]
RAW = N.RAW
OUT = HERE / "nhl" / "data"
ET = ZoneInfo("America/New_York")
ESPN = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl"
ESPN_CODE = {"NJ": "NJD", "SJ": "SJS", "TB": "TBL", "LA": "LAK", "UTAH": "UTA", "MON": "MTL", "CLB": "CBJ", "WAS": "WSH"}
ODDS = "https://api.the-odds-api.com/v4/sports/icehockey_nhl"
MARKETS = os.environ.get("NHL_ODDS_MARKETS", "player_shots_on_goal")       # one market keeps NBA + NFL + NHL inside 500 credits/month
PROP_GAMES = int(os.environ.get("NHL_PROP_GAMES", "4"))                     # props for this many of tonight's games at most
RESERVE = 100                                                                # leave this many credits for NBA and NFL
STAT = {"player_shots_on_goal": ("sog", "shots on goal"), "player_points": ("pts", "points"), "player_goals": ("g", "goals")}
NSIM = 10000
S = requests.Session()
S.headers["User-Agent"] = "rinksense-nhl/1.0"


def jget(url, **kw):
    try:
        r = S.get(url, timeout=30, **kw)
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError):
        return None


# ------------------------------------------------------------------ saved state (for the GitHub Action)
def save_state(R, B):
    return {"R": {"t": {k: v.tolist() for k, v in R.t.items()}, "gk": {str(k): v.tolist() for k, v in R.gk.items()}},
            "B": {"me": {str(k): v.tolist() for k, v in B.me.items()}, "toi": {str(k): list(v) for k, v in B.toi.items()},
                  "vs": {f"{k[0]}|{k[1]}": v.tolist() for k, v in B.vs.items()}, "lgp": {k: v.tolist() for k, v in B.lgp.items()},
                  "pos": {str(k): v for k, v in B.pos.items()}, "name": {str(k): v for k, v in B.name.items()},
                  "team": {str(k): v for k, v in B.team.items()}}}


def load_state(st, M, PM):
    R = N.Ratings(M["P"])
    R.t = {k: np.array(v) for k, v in st["R"]["t"].items()}
    R.gk = {int(k): np.array(v) for k, v in st["R"]["gk"].items()}
    B = NP.Book(PM["P"])
    for k, v in st["B"]["me"].items():
        B.me[int(k)] = np.array(v)
    for k, v in st["B"]["toi"].items():
        B.toi[int(k)] = deque(v, maxlen=int(PM["P"]["n_toi"]))
    for k, v in st["B"]["vs"].items():
        t, p = k.split("|")
        B.vs[(t, p)] = np.array(v)
    B.lgp = {k: np.array(v) for k, v in st["B"]["lgp"].items()}
    B.pos = {int(k): v for k, v in st["B"]["pos"].items()}
    B.name = {int(k): v for k, v in st["B"]["name"].items()}
    B.team = {int(k): v for k, v in st["B"]["team"].items()}
    return R, B


def prior(season):
    """Ratings at the end of last season. Built from the raw history locally (and saved), read from the saved copy otherwise."""
    path = OUT / "prior.json"
    if (RAW / "model.json").exists() and (RAW / "team_games.parquet").exists() and (RAW / "players_model.json").exists():
        M = json.loads((RAW / "model.json").read_text())
        PM = json.loads((RAW / "players_model.json").read_text())
        T = pd.read_parquet(RAW / "team_games.parquet")
        T = T[T.season < season]
        W, R = N.walk(T, M["P"], seasons=set(range(2022, season)))
        PT = pd.read_parquet(RAW / "player_games.parquet")
        _, B = NP.walk(PT[PT.season < season], {}, PM["P"], seasons=set(range(2022, season)))
        lg_goals = float(W[W.season == season - 1].reg_ne.mean())
        P = {"season": season - 1, "M": M, "PM": PM, "lg_goals": lg_goals, **save_state(R, B)}
        OUT.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(P, separators=(",", ":")))
    P = json.loads(path.read_text())
    R, B = load_state(P, P["M"], P["PM"])
    return P["M"], P["PM"], P["lg_goals"], R, B


# ------------------------------------------------------------------ today's facts
def espn_board(day):
    d = jget(f"{ESPN}/scoreboard", params={"dates": f"{day:%Y%m%d}"}) or {}
    out = {}
    num = lambda s: float(re.sub(r"[^0-9.+-]", "", str(s))) if s not in (None, "", "OFF", "EVEN") else (100.0 if s == "EVEN" else None)
    for e in d.get("events", []):
        c = e["competitions"][0]
        side = {x["homeAway"]: x for x in c["competitors"]}
        ab = {k: ESPN_CODE.get(v["team"]["abbreviation"], v["team"]["abbreviation"]) for k, v in side.items()}
        gl = {}
        for k, v in side.items():
            for p in v.get("probables") or []:
                if p.get("name") == "probableStartingGoalie":
                    gl[ab[k]] = p["athlete"]["displayName"]
        odds = None
        if c.get("odds"):
            o = c["odds"][0]
            try:
                ml, sp, tt = o.get("moneyline") or {}, o.get("pointSpread") or {}, o.get("total") or {}
                odds = {"home_ml": num(ml["home"]["close"]["odds"]), "away_ml": num(ml["away"]["close"]["odds"]),
                        "spread": num(sp["home"]["close"]["line"]), "home_spread_odds": num(sp["home"]["close"]["odds"]),
                        "away_spread_odds": num(sp["away"]["close"]["odds"]),
                        "total": num(o.get("overUnder")), "over_odds": num(tt["over"]["close"]["odds"]), "under_odds": num(tt["under"]["close"]["odds"])}
            except (KeyError, TypeError, ValueError):
                odds = None
        out[(ab["away"], ab["home"])] = {"goalies": gl, "odds": odds, "espn": e["id"]}
    return out


def roster_names(tm):
    """Full names for a team's current roster (box scores only carry 'J. Hughes')."""
    d = jget(f"{F.API}/roster/{tm}/current") or {}
    out = {}
    for grp in ("forwards", "defensemen", "goalies"):
        for p in d.get(grp, []):
            out[p["id"]] = f"{p['firstName']['default']} {p['lastName']['default']}"
    return out


def likely_goalie(tm, T, today, espn_name, gnames):
    """ESPN's probable starter when listed; otherwise the goalie with the most of the team's last 10 starts
    (skipping him if he started last night)."""
    rows = T[T.team == tm].sort_values("start")
    if espn_name:
        last = espn_name.split()[-1].lower()
        for pid, nm in gnames.items():
            if nm.split()[-1].lower() == last and any(rows.starter == pid):
                return pid, "probable"
        for pid, nm in gnames.items():
            if nm.split()[-1].lower() == last:
                return pid, "probable"
    rec = rows.tail(10)
    if not len(rec):
        return None, "guess"
    cnt = Counter(rec.starter.dropna().astype(int))
    order = [p for p, _ in cnt.most_common()]
    yday = pd.Timestamp(today - timedelta(days=1))
    last = rows.iloc[-1]
    if last.date == yday and len(order) > 1 and order[0] == int(last.starter):
        return order[1], "guess"
    return order[0], "guess"


# ------------------------------------------------------------------ one game
PARTS = [("5v5", "5-on-5 play"), ("pp", "Special teams"), ("goalie", "Goalies"), ("fin", "Finishing"), ("home", "Home ice"), ("rest", "Rest and travel")]


def predict(R, M, lg, h, a, gh, ga, xh, xa):
    """Home win chance, score grid and a "what moves it" line for each part."""
    A_, B_ = R.team(h, lg), R.team(a, lg)
    fa, _ = R.goalie(ga, lg)           # away goalie faces the home team
    fh, _ = R.goalie(gh, lg)

    def run(off=()):
        bh, mh = N.expected(A_, B_, fa, lg, off)
        ba, ma = N.expected(B_, A_, fh, lg, off)
        lh, la = N.lam(bh, xh, M, off), N.lam(ba, xa, M, off)
        return lh, la, mh

    lh, la, mh = run()
    Fg, p_ot = N.score_grid(lh, la, M["extras"])
    S_ = N.summarize(Fg, p_ot)
    why = []
    for key, label in PARTS:
        l1, l2, _ = run((key,))
        p_off = N.summarize(*N.score_grid(l1, l2, M["extras"]))["p"]
        why.append({"k": key, "label": label, "v": round(S_["p"] - p_off, 4)})
    return S_, Fg, lh, la, why, {"pp_min": [round(mh["pp_min"], 1)], "fa": fa, "fh": fh, "A": A_, "B": B_}


def sims(Fg, seed):
    rng = np.random.default_rng(seed)
    flat = Fg.ravel() / Fg.sum()
    idx = rng.choice(flat.size, size=NSIM, p=flat)
    a, h = np.unravel_index(idx, Fg.shape)
    return h - a, h + a


def skaters(tm, opp, B, PM, PT_cur, gk, env, names, home):
    """Tonight's projected lineup (from the team's last game) with shots, goals and points."""
    last = PT_cur[PT_cur.team == tm]
    if len(last):
        lineup = last[last.gid == last.gid.iloc[-1]][["pid", "pos", "name"]].values.tolist()
    else:
        lineup = [[pid, B.pos.get(pid, "C"), B.name.get(pid, "")] for pid, t in B.team.items() if t == tm][:18]
    cal, r_nb = PM["cal"], PM["nb_r"]
    out = []
    for pid, pos, nm in lineup:
        pr = B.project(int(pid), pos, opp, gk, env)
        sog, g, pts = pr["sog"] * cal["sog"], pr["g"] * cal["g"], pr["pts"] * cal["pts"]
        m = B.me[int(pid)]
        out.append({"pid": int(pid), "name": names.get(int(pid), nm), "short": nm, "pos": pos, "toi": round(pr["toi"], 1),
                    "sog": round(sog, 2), "g": round(g, 3), "pts": round(pts, 3), "p_g": round(1 - math.exp(-g), 3),
                    "p_pt": round(1 - math.exp(-pts), 3), "vs_pos": round(pr["f_s"], 3), "gp": round(float(m[5]), 1)})
    out.sort(key=lambda r: -r["sog"])
    return out


# ------------------------------------------------------------------ props
def fetch_props(day, names_home, log):
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        log["props"] = "no ODDS_API_KEY set"
        return {}
    out = {}
    try:
        r = S.get(f"{ODDS}/events", params={"apiKey": key}, timeout=30)
        r.raise_for_status()
        evs = [e for e in r.json() if datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00")).astimezone(ET).date() == day
               and e["home_team"] in names_home]
        evs.sort(key=lambda e: e["commence_time"])
        for e in evs[:PROP_GAMES]:
            left = log.get("credits_left")
            if left is not None and int(left) < RESERVE:
                log["props_skipped"] = f"only {left} credits left"
                break
            r = S.get(f"{ODDS}/events/{e['id']}/odds", params={"apiKey": key, "regions": "us", "markets": MARKETS,
                                                             "bookmakers": "draftkings", "oddsFormat": "american"}, timeout=30)
            log["credits_left"] = r.headers.get("x-requests-remaining")
            if r.status_code != 200:
                log.setdefault("errors", []).append(f"{r.status_code} {r.text[:120]}")
                continue
            rows = []
            for b in r.json().get("bookmakers", []):
                for m in b.get("markets", []):
                    for o in m.get("outcomes", []):
                        rows.append({"market": m["key"], "side": o["name"], "player": o.get("description", ""), "line": o.get("point"), "price": o.get("price")})
            out[names_home[e["home_team"]]] = rows
    except requests.RequestException as ex:
        log.setdefault("errors", []).append(str(ex)[:160])
    log["props"] = f"{sum(len(v) for v in out.values())} prop prices for {len(out)} games"
    return out


def prop_candidates(gid, players, rows, r_nb, season_avg):
    pairs = {}
    for r in rows:
        if r["market"] in STAT and r["line"] is not None and r["price"] is not None:
            pairs.setdefault((r["market"], L_.name_key(r["player"]), r["line"]), {})[r["side"].lower()] = r
    out = []
    for (mk, pk, line), sides in pairs.items():
        if "over" not in sides or "under" not in sides or pk not in players:
            continue
        P = players[pk]
        if P["toi"] < 10 or P["gp"] < 5:
            continue
        col = STAT[mk][0]
        mu = P[col]
        k = math.floor(line)
        po = 1 - (nbinom.cdf(k, r_nb, r_nb / (r_nb + mu)) if col == "sog" else poisson.cdf(k, mu))
        bo, bu = L_.fair(sides["over"]["price"], sides["under"]["price"])
        avg = season_avg.get((P["pid"], col))
        for side, raw, book in (("over", po, bo), ("under", 1 - po, bu)):
            # season-average check: no bet against his own average this season by more than 20%
            if avg is not None and avg[1] >= L_.GUARD_GAMES:
                off = (mu - avg[0]) / max(avg[0], 1e-9)
                if (side == "under" and off < -L_.GUARD) or (side == "over" and off > L_.GUARD):
                    continue
            price = sides[side]["price"]
            ours = book + L_.SHRINK * (raw - book)
            out.append({"gid": gid, "type": "prop", "market": mk, "stat": STAT[mk][1], "player": P["name"], "pid": P["pid"], "team": P["team"],
                        "pick": f"{P['name']} {side} {line:g} {STAT[mk][1]}", "side": side, "line": line, "price": price,
                        "ours": ours, "raw": raw, "book": book, "edge": ours - book, "ev": ours * L_.payout(price) - (1 - ours),
                        "proj": round(mu, 2)})
    return out


# ------------------------------------------------------------------ history
class NHLHistory(HI.History):
    def __init__(self, data_dir, cache):
        super().__init__("nhl", data_dir, {})
        self.cache = cache

    def finalize(self, now, wait_hours=3.0):
        for key in sorted(set(self.index) | set(self.files)):
            if key not in self.files and not self.index.get(key, {}).get("pending"):
                continue
            for gid, g in self.file(key)["games"].items():
                c = self.cache.get(int(gid))
                if "fin" in g or not c:
                    continue
                box = {}
                for t in (g["away"], g["home"]):
                    rows = [{"name": x[3], "pos": x[2], "toi": x[4], "sog": x[5], "g": x[6], "a": x[7], "pts": x[8]} for x in c["sk"] if x[1] == t]
                    rows.sort(key=lambda r: (-r["pts"], -r["sog"]))
                    box[t] = rows
                gls = {t: [{"name": x[2], "sa": x[4], "sv": x[5], "toi": x[3]} for x in c["gl"] if x[1] == t and x[3] > 0] for t in (g["away"], g["home"])}
                g["fin"] = {"score": [c["as"], c["hs"]], "box": box, "goalies": gls, "status": {"REG": "Final", "OT": "Final/OT", "SO": "Final/SO"}.get(c["last"], "Final")}
                g["state"] = "post"
                if g.get("p") is not None:
                    g["right"] = int((g["p"] > 0.5) == (c["hs"] > c["as"]))


# ------------------------------------------------------------------ locks
def update_locks(today, now, game_c, prop_c, state, cache, log):
    path = OUT / "locks.json"
    locks = json.loads(path.read_text()) if path.exists() else {}
    day = locks.setdefault(str(today), {})
    for kind, cands in (("game", game_c), ("player", prop_c)):
        cur = day.get(kind)
        started = cur is not None and state.get(str(cur["gid"]), "post") not in ("FUT", "PRE")
        if not started:
            top = L_.best(cands)
            if top:
                day[kind] = {**top[0], "made": now}
            elif cur is not None:
                pass                                       # keep the earlier pick if tonight's lines disappeared
            day[kind + "_runners"] = top[1:]
    for d, v in locks.items():
        for kind in ("game", "player"):
            lk = v.get(kind)
            if not lk or "result" in lk:
                continue
            c = cache.get(int(lk["gid"]))
            if not c:
                continue
            if kind == "game":
                lk["result"] = L_.grade_game(lk, [c["as"], c["hs"]], lk["home"], lk["away"])
            else:
                row = [x for x in c["sk"] if x[0] == lk["pid"]]
                if not row:
                    lk["result"] = "void"
                else:
                    val = {"shots on goal": row[0][5], "goals": row[0][6], "points": row[0][8]}[lk["stat"]]
                    lk["actual"] = val
                    lk["result"] = L_.grade_prop(lk, val)
            lk["units"] = round(L_.units(lk["result"], lk["price"]), 3)
    path.write_text(json.dumps(locks, indent=1))
    rec = {}
    for kind in ("game", "player"):
        done = [v[kind] for v in locks.values() if v.get(kind, {}).get("result") in ("win", "loss", "push")]
        rec[kind] = {"w": sum(x["result"] == "win" for x in done), "l": sum(x["result"] == "loss" for x in done),
                     "p": sum(x["result"] == "push" for x in done), "units": round(sum(x["units"] for x in done), 2)}
    hist = [{"date": d, **{k: v.get(k) for k in ("game", "player")}} for d, v in sorted(locks.items(), reverse=True) if d != str(today)][:30]
    return {"today": locks.get(str(today), {}), "record": rec, "history": hist, "log": log}


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--no-fetch", action="store_true")
    a_ = ap.parse_args()
    today = datetime.strptime(a_.date, "%Y-%m-%d").date() if a_.date else datetime.now(ET).date()
    season = F.this_season(today)
    M, PM, lg_goals, R, B = prior(season)
    R.season_break()
    B.season_break()
    if not a_.no_fetch:
        F.fetch_season(season, until=today)
    G = N.load([season])
    G = [g for g in G if g["date"] < str(today)]
    cache = {g["id"]: g for g in G}
    if G:
        Sh = N.shot_table(G)
        Sh["xg"] = N.xg(Sh, M["xg"])
        T = N.game_table(G, Sh)
        for _, day in T.groupby("date", sort=True):
            for _, r in day.iterrows():
                R.add(r)
        PT_cur = NP.player_table(G)
        for _, day in PT_cur.groupby("date", sort=True):
            for r in day.itertuples():
                B.add(r)
    else:
        T = pd.DataFrame(columns=["team", "start", "date", "starter", "gf", "ga", "last", "home", "opp"])
        PT_cur = pd.DataFrame(columns=["team", "gid", "pid", "pos", "name", "sog", "pts", "g"])
    lg = R.league()
    season_avg = {}
    if len(PT_cur):
        g_ = PT_cur.groupby("pid")
        for col in ("sog", "pts", "g"):
            mean, n = g_[col].mean(), g_.size()
            for pid in mean.index:
                season_avg[(int(pid), col)] = (float(mean[pid]), int(n[pid]))

    wk = (F.get(f"{F.API}/schedule/{today.isoformat()}") or {}).get("gameWeek", [])
    sched = [g for d in wk if d["date"] == str(today) for g in d["games"] if g.get("gameType") == 2]
    board = espn_board(today)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    picks_path = OUT / "picks.json"
    picks = json.loads(picks_path.read_text()) if picks_path.exists() else {}
    rec = {}
    for t in set(T.team) if len(T) else []:
        x = T[T.team == t]
        rec[t] = [int((x.gf > x.ga).sum()), int(((x.gf < x.ga) & (x["last"] == "REG")).sum()), int(((x.gf < x.ga) & (x["last"] != "REG")).sum())]
    HS = NHLHistory(OUT, cache)
    hkey, hlabel = str(today), f"{today:%b} {today.day}"
    games, game_c, players_all, state = [], [], {}, {}
    names_home = {}
    lastg = {t: x.sort_values("start").iloc[-1] for t, x in T.groupby("team")} if len(T) else {}
    for s in sched:
        h, a = N.team(s["homeTeam"]["abbrev"]), N.team(s["awayTeam"]["abbrev"])
        gid = str(s["id"])
        st = s.get("gameState", "FUT")
        state[gid] = st
        full = {t: f"{x['placeName']['default']} {x['commonName']['default']}" for t, x in ((h, s["homeTeam"]), (a, s["awayTeam"]))}
        names_home[full[h]] = h
        g = {"id": gid, "time": s["startTimeUTC"], "away": a, "home": h, "state": "pre" if st in ("FUT", "PRE") else "in" if st in ("LIVE", "CRIT") else "post",
             "status": st, "names": full, "rec": {t: rec.get(t, [0, 0, 0]) for t in (a, h)},
             "score": [s["awayTeam"].get("score"), s["homeTeam"].get("score")]}
        if g["state"] == "pre" and lg is not None:
            bd = board.get((a, h), {})
            gnames = {t: roster_names(t) for t in (a, h)}
            names = {**gnames[a], **gnames[h]}
            gk = {t: likely_goalie(t, T, today, bd.get("goalies", {}).get(t), gnames[t]) if len(T) else (None, "guess") for t in (a, h)}
            # schedule facts
            xs, info = {}, {}
            for t, o, home in ((h, a, 1), (a, h, 0)):
                lt = lastg.get(t)
                rest = min((pd.Timestamp(today) - lt.date).days, 4) if lt is not None else 4
                prev_venue = (lt.team if lt.home == 1 else lt.opp) if lt is not None else h
                info[t] = {"rest": rest, "b2b": int(rest == 1), "tz": abs(N.TZ.get(h, 0) - N.TZ.get(prev_venue, N.TZ.get(h, 0)))}
            for t, o, home in ((h, a, 1), (a, h, 0)):
                xs[t] = N.sched_x({"home": home, "b2b": info[t]["b2b"], "opp_b2b": info[o]["b2b"], "rest": info[t]["rest"],
                                   "opp_rest": info[o]["rest"], "tz": info[t]["tz"], "opp_tz": info[o]["tz"]})
            S_, Fg, lh, la, why, ex = predict(R, M, lg, h, a, gk[h][0], gk[a][0], xs[h], xs[a])
            margin, total = sims(Fg, int(gid) % 100000)
            tot_q = np.percentile(total, [10, 50, 90]).astype(int).tolist()
            gl_out = {}
            for t in (a, h):
                pid, src = gk[t]
                f_, x = R.goalie(pid, lg)
                gl_out[t] = {"pid": int(pid) if pid else None, "name": names.get(pid) or B.name.get(pid, "Unknown"), "src": src,
                             "gsax": round(float(x[0] - x[1]), 1) if pid else None, "starts": round(float(x[2]), 0) if pid else 0, "factor": round(f_, 3)}
            env_h, env_a = lh / lg_goals, la / lg_goals
            sk = {h: skaters(h, a, B, PM, PT_cur, ex["fa"], env_h, gnames[h], 1), a: skaters(a, h, B, PM, PT_cur, ex["fh"], env_a, gnames[a], 0)}
            for t in (a, h):
                for r in sk[t]:
                    players_all.setdefault(gid, {})[L_.name_key(r["name"])] = {**r, "team": t}
            A_, B_ = ex["A"], ex["B"]
            g.update({"p": round(S_["p"], 4), "ot": round(S_["ot"], 4), "exp": [round(S_["exp"][0], 2), round(S_["exp"][1], 2)],
                      "pl": {"home_m15": round(S_["home_m15"], 4), "away_p15": round(S_["away_p15"], 4)}, "total_q": tot_q,
                      "why": why, "goalies": gl_out, "sched": info,
                      "teams": {t: {k: round(float(v), 3) for k, v in R.team(t, lg).items()} for t in (a, h)}, "lg": {k: round(v, 3) for k, v in lg.items()},
                      "players": {t: sk[t][:6] for t in (a, h)}, "odds": bd.get("odds"),
                      "box": {t: [{**r, "name": r["short"], "full": r["name"], "plays": 1} for r in sk[t]] for t in (a, h)}})
            picks[gid] = {"date": str(today), "time": g["time"], "away": a, "home": h, "p": g["p"], "made": now}
            game_c += [{**c_, "away": a, "home": h, "time": g["time"]} for c_ in L_.game_candidates(gid, a, h, bd.get("odds"), margin, total, S_["p"])]
        else:
            saved = HS.get(hkey, gid)
            if saved and saved.get("p") is not None:
                g = {**saved, **{k: g[k] for k in ("state", "status", "score")}}
            elif gid in picks:
                g["p"] = picks[gid]["p"]
            else:
                g["nopick"] = True
        HS.record(hkey, hlabel, g)
        games.append(g)
    HS.finalize(datetime.now(timezone.utc))
    for g in games:
        fin = (HS.get(hkey, g["id"]) or {}).get("fin")
        if fin:
            g["fin"] = fin
    HS.save()
    lock_log = {}
    prop_c = []
    props = fetch_props(today, names_home, lock_log) if players_all else {}
    for s in sched:
        gid = str(s["id"])
        h = N.team(s["homeTeam"]["abbrev"])
        if h in props and gid in players_all:
            g = next(x for x in games if x["id"] == gid)
            prop_c += [{**c_, "away": g["away"], "home": g["home"], "time": g["time"]}
                       for c_ in prop_candidates(gid, players_all[gid], props[h], PM["nb_r"], season_avg)]
    for gid, p in picks.items():
        c = cache.get(int(gid))
        if c:
            p["final"] = [c["as"], c["hs"]]
            p["right"] = int((p["p"] > 0.5) == (c["hs"] > c["as"]))
    picks_path.write_text(json.dumps(picks, indent=1))
    locks = update_locks(today, now, game_c, prop_c, state, cache, lock_log)
    graded = [p for p in picks.values() if "final" in p]
    y = np.array([int(p["final"][1] > p["final"][0]) for p in graded])
    pr = np.array([p["p"] for p in graded])
    summary = {"n": len(graded), "right": int(sum(p["right"] for p in graded)), "brier": round(float(((pr - y) ** 2).mean()), 4) if len(graded) else None}
    out = {"date": str(today), "made": now, "games": games, "summary": summary, "locks": locks, "season_games": len(G)}
    (OUT / "today.js").write_text("window.RS_NHL_TODAY=" + json.dumps(out, separators=(",", ":"), default=float) + ";\n", encoding="utf-8")
    (OUT / "record.js").write_text("window.RS_NHL_PICKS=" + json.dumps(picks, separators=(",", ":")) + ";\n", encoding="utf-8")
    if not (OUT / "model.js").exists() or (RAW / "model.json").exists():
        mdl = {"test": M.get("test"), "xg_test": M.get("xg_test"), "sched": M.get("sched"), "extras": M.get("extras"), "P": M.get("P"),
               "players": PM.get("test"), "players_P": PM.get("P")}
        (OUT / "model.js").write_text("window.RS_NHL_MODEL=" + json.dumps(mdl, separators=(",", ":")) + ";\n", encoding="utf-8")
    print(today, len(games), "games |", len(G), "games this season |", summary, "|", lock_log)
    for g in games:
        if "p" in g:
            print(f"  {g['away']} @ {g['home']}: home {g['p']:.1%}", "" if "exp" not in g else f"exp {g['exp'][0]:.2f}-{g['exp'][1]:.2f}")


if __name__ == "__main__":
    main()
