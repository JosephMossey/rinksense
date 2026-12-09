"""Download NHL regular-season games from the free NHL API (api-web.nhle.com) into a compact cache.

  python scripts/nhl_fetch.py                    # 2022-23 through this season (finished games only)
  python scripts/nhl_fetch.py --seasons 2026     # just this season (season = the year it starts)

One small JSON per game in ../raw/nhl/games/<season>/<id>.json: every shot attempt (with location, strength,
shooter, goalie), every penalty, each skater's box score (with position) and each goalie's line.
Finished games never change, so each is fetched once.
"""
import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parents[1]
RAW = HERE.parent / "raw" / "nhl"
API = "https://api-web.nhle.com/v1"
S = requests.Session()
S.headers["User-Agent"] = "rinksense-nhl/1.0"
SHOTS = {"shot-on-goal": "S", "missed-shot": "M", "blocked-shot": "B", "goal": "G"}


def get(url, tries=4):
    for k in range(tries):
        try:
            r = S.get(url, timeout=30)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.json()
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(2 + 3 * k)


def secs(t):
    m, s = t.split(":")
    return int(m) * 60 + int(s)


def toi(t):
    return round(secs(t) / 60, 2) if t else 0.0


def schedule(season, until=None):
    """All regular-season games of a season: [{id, date, start, home, away, state}]."""
    d, end = date(season, 9, 25), date(season + 1, 5, 1)
    if until:
        end = min(end, until)
    games = {}
    while d <= end:
        js = get(f"{API}/schedule/{d.isoformat()}") or {}
        for wk in js.get("gameWeek", []):
            for g in wk.get("games", []):
                if g.get("gameType") == 2:
                    games[g["id"]] = {"id": g["id"], "date": wk["date"], "start": g["startTimeUTC"],
                                      "home": g["homeTeam"]["abbrev"], "away": g["awayTeam"]["abbrev"],
                                      "state": g.get("gameState"), "venue": (g.get("venue") or {}).get("default", "")}
        d += timedelta(days=7)
    return sorted(games.values(), key=lambda g: (g["start"], g["id"]))


def compact(gid, meta):
    p = get(f"{API}/gamecenter/{gid}/play-by-play")
    b = get(f"{API}/gamecenter/{gid}/boxscore")
    if not p or not b:
        return None
    home, away = p["homeTeam"], p["awayTeam"]
    tid = {home["id"]: home["abbrev"], away["id"]: away["abbrev"]}
    pos = {r["playerId"]: r["positionCode"] for r in p.get("rosterSpots", [])}
    shots, pens = [], []
    strength, prev = {}, None              # seconds played at each situationCode (goalie/skaters, away then home)
    for e in p["plays"]:
        pd_ = e["periodDescriptor"]
        if pd_.get("periodType") != "SO":
            at = (pd_["number"] - 1) * 1200 + secs(e["timeInPeriod"])
            if prev and e.get("situationCode") and prev[0] <= at:
                strength[prev[1]] = strength.get(prev[1], 0) + at - prev[0]
            if e.get("situationCode"):
                prev = (at, e["situationCode"])
        k, d = e["typeDescKey"], e.get("details") or {}
        per = e["periodDescriptor"]["number"]
        if per > 4 and e["periodDescriptor"].get("periodType") == "SO":
            continue
        t = secs(e["timeInPeriod"])
        if k in SHOTS:
            team = tid.get(d.get("eventOwnerTeamId"))
            shooter = d.get("shootingPlayerId") or d.get("scoringPlayerId")
            shots.append([per, t, team, SHOTS[k], shooter, d.get("xCoord"), d.get("yCoord"), d.get("shotType"),
                          e.get("situationCode"), d.get("goalieInNetId"),
                          [d.get("assist1PlayerId"), d.get("assist2PlayerId")] if k == "goal" else None])
        elif k == "penalty":
            pens.append([per, t, tid.get(d.get("eventOwnerTeamId")), d.get("duration", 0), d.get("typeCode"),
                         d.get("committedByPlayerId"), d.get("drawnByPlayerId")])
    sk, gl = [], []
    for side in ("homeTeam", "awayTeam"):
        ab = p[side]["abbrev"]
        st = b["playerByGameStats"][side]
        for grp in ("forwards", "defense"):
            for x in st.get(grp, []):
                sk.append([x["playerId"], ab, pos.get(x["playerId"], x.get("position")), x["name"]["default"], toi(x.get("toi")),
                           x.get("sog", 0), x.get("goals", 0), x.get("assists", 0), x.get("points", 0),
                           x.get("powerPlayGoals", 0)])
        for x in st.get("goalies", []):
            gl.append([x["playerId"], ab, x["name"]["default"], toi(x.get("toi")), x.get("shotsAgainst", 0),
                       x.get("saves", 0), x.get("goalsAgainst", 0), bool(x.get("starter"))])
    last = (p.get("gameOutcome") or {}).get("lastPeriodType", "REG")
    return {**meta, "hs": home.get("score"), "as": away.get("score"), "last": last,
            "shots": shots, "pens": pens, "str": strength, "sk": sk, "gl": gl}


def fetch_season(season, until=None, workers=6):
    out = RAW / "games" / str(season)
    out.mkdir(parents=True, exist_ok=True)
    sched = schedule(season, until)
    (RAW / f"schedule_{season}.json").write_text(json.dumps(sched))
    todo = [g for g in sched if g["state"] in ("OFF", "FINAL") and not (out / f"{g['id']}.json").exists()]
    print(f"{season}: {len(sched)} games scheduled, {len(todo)} to fetch", flush=True)

    def one(g):
        try:
            c = compact(g["id"], g)
            if c:
                (out / f"{g['id']}.json").write_text(json.dumps(c, separators=(",", ":")))
        except Exception as ex:
            print("  failed", g["id"], ex, flush=True)

    with ThreadPoolExecutor(workers) as ex:
        for i, _ in enumerate(ex.map(one, todo)):
            if i % 200 == 0:
                print(f"  {season}: {i}/{len(todo)}", flush=True)
    return sched


def this_season(today=None):
    today = today or date.today()
    return today.year if today.month >= 8 else today.year - 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seasons", nargs="*", type=int)
    a = ap.parse_args()
    cur = this_season()
    for s in a.seasons or range(2022, cur + 1):
        fetch_season(s, until=date.today() if s == cur else None)


if __name__ == "__main__":
    main()
