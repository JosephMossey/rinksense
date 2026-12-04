"""ESPN game feed helpers: fetch a game once, keep only what the NBA pages need.

Each finished game is saved as ../raw/nba/espn/game_<id>.json with team box scores, player box scores
(minutes, points, shots, rebounds, assists, turnovers) and a trimmed play-by-play. Upcoming games are
fetched fresh for their injury lists.
"""
import json
import time
from pathlib import Path

import requests

RAW = Path(__file__).resolve().parents[2] / "raw" / "nba"
CACHE = RAW / "espn"
API = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
CODE = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}
S = requests.Session()
S.headers["User-Agent"] = "rinksense-nba/1.0"
PLAY_KEYS = ("text", "scoringPlay", "scoreValue", "shootingPlay", "pointsAttempted")


def code(abbr):
    return CODE.get(abbr, abbr)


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


def trim(full):
    """Keep team and player box scores, injuries and a slim play-by-play."""
    teams = [{"team": {"id": t["team"]["id"], "abbreviation": t["team"]["abbreviation"]}, "homeAway": t.get("homeAway"),
              "statistics": [{"name": s["name"], "displayValue": s["displayValue"]} for s in t["statistics"]]} for t in full["boxscore"]["teams"]]
    players = []
    for p in full["boxscore"].get("players", []):
        s = p["statistics"][0] if p.get("statistics") else {"keys": [], "athletes": []}
        players.append({"team": code(p["team"]["abbreviation"]), "keys": s.get("keys", []),
                        "athletes": [{"id": a["athlete"]["id"], "name": a["athlete"]["displayName"],
                                      "short": a["athlete"].get("shortName", a["athlete"]["displayName"]),
                                      "pos": a["athlete"].get("position", {}).get("abbreviation", ""),
                                      "starter": a.get("starter", False), "dnp": a.get("didNotPlay", False),
                                      "reason": a.get("reason", ""), "stats": a.get("stats", [])} for a in s.get("athletes", [])]})
    plays = [{"t": p["type"]["text"], "team": p.get("team", {}).get("id"), "who": [x["athlete"]["id"] for x in p.get("participants", [])],
              "per": p["period"]["number"], "clock": p["clock"]["displayValue"], **{k: p.get(k) for k in PLAY_KEYS}}
             for p in full.get("plays", [])]
    return {"teams": teams, "players": players, "plays": plays, "injuries": injuries(full), "odds": odds(full)}


def odds(full):
    """DraftKings line from ESPN's pickcenter: home spread (e.g. -4.5), total, moneylines and their prices."""
    pc = [p for p in full.get("pickcenter", []) if "draftkings" in p.get("provider", {}).get("name", "").lower()] or full.get("pickcenter", [])
    if not pc:
        return None
    p = pc[0]
    h, a = p.get("homeTeamOdds", {}), p.get("awayTeamOdds", {})
    num = lambda v: float(v) if v not in (None, "", "OFF") else None
    return {"book": p.get("provider", {}).get("name"), "details": p.get("details"), "spread": num(p.get("spread")),
            "home_spread_odds": num(h.get("spreadOdds")), "away_spread_odds": num(a.get("spreadOdds")),
            "total": num(p.get("overUnder")), "over_odds": num(p.get("overOdds")), "under_odds": num(p.get("underOdds")),
            "home_ml": num(h.get("moneyLine")), "away_ml": num(a.get("moneyLine"))}


def injuries(full):
    out = {}
    for t in full.get("injuries", []):
        out[code(t["team"]["abbreviation"])] = [{"id": i["athlete"]["id"], "name": i["athlete"]["displayName"], "status": i.get("status", ""),
                                                  "detail": (i.get("details") or {}).get("type", "") or i.get("shortComment", "")[:80]}
                                                 for i in t.get("injuries", [])]
    return out


def game(event_id, final=True):
    """A game's trimmed feed. Finished games are cached forever; upcoming games are always fetched fresh."""
    path = CACHE / f"game_{event_id}.json"
    if final and path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    g = trim(get(f"{API}/summary?event={event_id}"))
    if final:
        path.write_text(json.dumps(g), encoding="utf-8")
    return g


def player_rows(g, event_id, date):
    """One row per player who played: minutes and box-score counts."""
    rows = []
    for p in g["players"]:
        k = p["keys"]
        for a in p["athletes"]:
            if a["dnp"] or not a["stats"]:
                continue
            s = dict(zip(k, a["stats"]))
            sp = lambda key: tuple(int(x) for x in s[key].split("-"))
            try:
                fgm, fga = sp("fieldGoalsMade-fieldGoalsAttempted"); f3m, f3a = sp("threePointFieldGoalsMade-threePointFieldGoalsAttempted")
                ftm, fta = sp("freeThrowsMade-freeThrowsAttempted")
                mins = float(s.get("minutes") or 0)
            except (KeyError, ValueError):
                continue
            rows.append({"gid": int(event_id), "date": date, "team": p["team"], "pid": a["id"], "name": a["name"], "short": a["short"], "pos": a["pos"],
                         "starter": int(a["starter"]), "min": mins, "pts": int(s.get("points", 0)), "fga2": fga - f3a, "fgm2": fgm - f3m,
                         "fga3": f3a, "fgm3": f3m, "fta": fta, "ftm": ftm, "oreb": int(s.get("offensiveRebounds", 0)),
                         "dreb": int(s.get("defensiveRebounds", 0)), "ast": int(s.get("assists", 0)), "tov": int(s.get("turnovers", 0))})
    return rows
