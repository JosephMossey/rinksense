"""Lock of the day: the game line and the player prop where our simulations disagree most with DraftKings.

Game lines (spread, total, moneyline) come from ESPN's free feed. Player props come from The Odds API
(key in the ODDS_API_KEY environment variable; on the free plan only points are pulled,
about 1 credit per game per day, so NBA and NFL together fit in 500 credits a month). Our chance for each bet = share of the 10,000 simulations where it
wins (pushes left out). The book's chance = its two prices with the margin removed. Edge = ours minus
the book's. Picks lock when their game starts and are graded from the final box score.
"""
import os
import re
import unicodedata

import numpy as np
import requests

ODDS = "https://api.the-odds-api.com/v4/sports/basketball_nba"
MARKETS = os.environ.get("ODDS_MARKETS", "player_points")   # points only: keeps NBA + NFL inside the free 500 credits/month
STAT = {"player_points": ("pts", "points"), "player_rebounds": ("reb", "rebounds"), "player_assists": ("ast", "assists"),
        "player_threes": ("tpm", "threes"), "player_points_rebounds_assists": ("pra", "points + rebounds + assists")}
MAX_EDGE = 0.25             # bigger "edges" are almost always a stale line or a name mix-up, so they are skipped
ODDS_RANGE = (-250, 250)


def implied(price):
    return 100 / (price + 100) if price > 0 else -price / (-price + 100)


def fair(p1, p2):
    """Book's chance for each side with its margin (vig) removed."""
    a, b = implied(p1), implied(p2)
    return a / (a + b), b / (a + b)


def payout(price):
    return price / 100 if price > 0 else 100 / -price


def name_key(s):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(jr|sr|ii|iii|iv)\b\.?", "", s).replace(".", "").replace("'", "")
    return " ".join(s.split())


def nickname(team_full):
    return team_full.replace("Trail Blazers", "Blazers").split()[-1].lower()


# ------------------------------------------------------------------ fetch props
def fetch_props(date_et, log):
    """Player props for today's games from The Odds API, keyed by home-team nickname. {} when there is no key."""
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        log["props"] = "no ODDS_API_KEY set"
        return {}
    out = {}
    try:
        ev = requests.get(f"{ODDS}/events", params={"apiKey": key}, timeout=30)
        ev.raise_for_status()
        from datetime import datetime
        from zoneinfo import ZoneInfo
        for e in ev.json():
            when = datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York")).date()
            if when != date_et:                     # only today's games: each request costs credits
                continue
            for mk_try in (MARKETS,):
                r = requests.get(f"{ODDS}/events/{e['id']}/odds", params={"apiKey": key, "regions": "us", "markets": mk_try,
                                                                         "bookmakers": "draftkings", "oddsFormat": "american"}, timeout=30)
                log["credits_left"] = r.headers.get("x-requests-remaining")
                if r.status_code != 200:
                    log.setdefault("errors", []).append(f"{r.status_code} {r.text[:120]}")
                    continue
                d = r.json()
                rows = []
                for b in d.get("bookmakers", []):
                    for m in b.get("markets", []):
                        for o in m.get("outcomes", []):
                            rows.append({"market": m["key"], "side": o["name"], "player": o.get("description", ""), "line": o.get("point"), "price": o.get("price")})
                out[nickname(e["home_team"])] = {"time": e["commence_time"], "rows": rows}
    except requests.RequestException as ex:
        log.setdefault("errors", []).append(str(ex)[:160])
    log["props"] = f"{sum(len(v['rows']) for v in out.values())} prop prices for {len(out)} games"
    return out


# ------------------------------------------------------------------ evaluate
def game_candidates(gid, a, hm, odds, margin, total, p_home):
    """Spread, total and moneyline for one game. margin = home minus away per sim, total = both teams per sim."""
    out = []
    if not odds:
        return out
    if odds.get("spread") is not None and odds.get("home_spread_odds") and odds.get("away_spread_odds"):
        line = odds["spread"]                                   # home team's line, e.g. -4.5
        win, push = (margin + line > 0).mean(), (margin + line == 0).mean()
        ph = win / max(1 - push, 1e-9)
        bh, ba = fair(odds["home_spread_odds"], odds["away_spread_odds"])
        out += [{"gid": gid, "type": "spread", "pick": f"{hm} {line:+g}", "team": hm, "line": line, "price": odds["home_spread_odds"], "ours": ph, "book": bh},
                {"gid": gid, "type": "spread", "pick": f"{a} {-line:+g}", "team": a, "line": -line, "price": odds["away_spread_odds"], "ours": 1 - ph, "book": ba}]
    if odds.get("total") and odds.get("over_odds") and odds.get("under_odds"):
        t = odds["total"]
        ov, push = (total > t).mean(), (total == t).mean()
        po = ov / max(1 - push, 1e-9)
        bo, bu = fair(odds["over_odds"], odds["under_odds"])
        out += [{"gid": gid, "type": "total", "pick": f"Over {t:g}", "line": t, "side": "over", "price": odds["over_odds"], "ours": po, "book": bo},
                {"gid": gid, "type": "total", "pick": f"Under {t:g}", "line": t, "side": "under", "price": odds["under_odds"], "ours": 1 - po, "book": bu}]
    if odds.get("home_ml") and odds.get("away_ml"):
        bh, ba = fair(odds["home_ml"], odds["away_ml"])
        out += [{"gid": gid, "type": "moneyline", "pick": f"{hm} to win", "team": hm, "price": odds["home_ml"], "ours": p_home, "book": bh},
                {"gid": gid, "type": "moneyline", "pick": f"{a} to win", "team": a, "price": odds["away_ml"], "ours": 1 - p_home, "book": ba}]
    for c in out:
        c["edge"] = c["ours"] - c["book"]
        c["ev"] = c["ours"] * payout(c["price"]) - (1 - c["ours"])
    return out


SHRINK = 0.5      # "We say" = halfway between our simulations and the book, until the player lock has a track record


def prop_candidates(gid, team_of, players, rows, offsets=None):
    """players: name_key -> {"name","team","pid","min","samples": {stat: array}} (sims where he plays).
    offsets: per-market shift so our middle projection matches the slate's lines on average (see slate_offsets)."""
    pairs = {}
    for r in rows:
        if r["market"] not in STAT or r["line"] is None or r["price"] is None:
            continue
        pairs.setdefault((r["market"], name_key(r["player"]), r["line"]), {})[r["side"].lower()] = r
    out = []
    for (mk, pk, line), sides in pairs.items():
        if "over" not in sides or "under" not in sides or pk not in players:
            continue
        P = players[pk]
        if P["min"] < 20:                                       # 20+ projected minutes (injury bumps count)
            continue
        x = P["samples"][STAT[mk][0]] + (offsets or {}).get(mk, 0.0)
        over, push = (x > line).mean(), (x == line).mean()
        po = over / max(1 - push, 1e-9)
        bo, bu = fair(sides["over"]["price"], sides["under"]["price"])
        for side, raw, book in (("over", po, bo), ("under", 1 - po, bu)):
            price = sides[side]["price"]
            ours = book + SHRINK * (raw - book)
            out.append({"gid": gid, "type": "prop", "market": mk, "stat": STAT[mk][1], "player": P["name"], "pid": P["pid"], "team": P["team"],
                        "pick": f"{P['name']} {side} {line:g} {STAT[mk][1]}", "side": side, "line": line, "price": price,
                        "ours": ours, "raw": raw, "book": book, "edge": ours - book, "ev": ours * payout(price) - (1 - ours),
                        "proj": round(float(np.median(x)), 1), "min": round(P["min"])})
    return out


GUARD = 0.20        # no prop that bets against a player's own season average by more than this
GUARD_GAMES = 5


def season_guardrail(cands, season_rows):
    """Drop props where our projection sits more than GUARD below (for an under) or above (for an over) the
    player's own per-game average this season. The player model pads rates with league average, which drags
    down rookies and breakout players with no last season; those gaps show up as fake edges, not real ones."""
    if season_rows is None or not len(season_rows):
        return cands, []
    R = season_rows.assign(reb=season_rows.oreb + season_rows.dreb, tpm=season_rows.fgm3)
    R = R.assign(pra=R.pts + R.reb + R.ast)
    g = R.groupby("pid")
    avg, gp = g[["pts", "reb", "ast", "tpm", "pra"]].mean(), g.size()
    keep, dropped = [], []
    for c in cands:
        col = STAT.get(c.get("market"), (None,))[0]
        pid = str(c.get("pid"))
        if col and pid in avg.index and gp[pid] >= GUARD_GAMES:
            a = float(avg.at[pid, col])
            off = (c["proj"] - a) / max(a, 1e-9)
            if (c["side"] == "under" and off < -GUARD) or (c["side"] == "over" and off > GUARD):
                dropped.append(f"{c['pick']} (we say {c['proj']:g}, his season {a:.1f})")
                continue
        keep.append(c)
    return keep, dropped


def slate_offsets(all_players, props):
    """Per stat: median gap between the book's line and our median projection across tonight's props."""
    gaps = {}
    for v in props.values():
        for r in v["rows"]:
            pk = name_key(r["player"])
            if r["market"] in STAT and r["line"] is not None and pk in all_players and r["side"].lower() == "over":
                gaps.setdefault(r["market"], []).append(r["line"] - float(np.median(all_players[pk]["samples"][STAT[r["market"]][0]])))
    return {k: float(np.median(v)) for k, v in gaps.items() if len(v) >= 8}


def best(cands):
    ok = [c for c in cands if 0 < c["edge"] <= MAX_EDGE and ODDS_RANGE[0] <= c["price"] <= ODDS_RANGE[1]]
    ok.sort(key=lambda c: -c["edge"])
    clean = lambda c: {k: (round(v, 4) if isinstance(v, float) else v) for k, v in c.items()}
    return [clean(c) for c in ok[:6]]


# ------------------------------------------------------------------ grading
def grade_game(lock, final, home, away):
    a, h = final
    if lock["type"] == "moneyline":
        won = (h > a) if lock["team"] == home else (a > h)
        return "win" if won else "loss"
    if lock["type"] == "spread":
        m = (h - a) if lock["team"] == home else (a - h)
        v = m + lock["line"]
    else:
        v = (a + h - lock["line"]) * (1 if lock["side"] == "over" else -1)
    return "push" if v == 0 else "win" if v > 0 else "loss"


def grade_prop(lock, stat_value):
    v = (stat_value - lock["line"]) * (1 if lock["side"] == "over" else -1)
    return "push" if v == 0 else "win" if v > 0 else "loss"


def units(res, price):
    return payout(price) if res == "win" else -1.0 if res == "loss" else 0.0
