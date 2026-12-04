"""Player side of the daily NBA run: rosters, minutes, injuries, form, simulated box scores, one sample game.

Called by nba_daily.py. Uses nba_players.py's simulator. This season's player numbers come from ESPN
box scores; last season's come from the NBA.com play-by-play history and are matched to ESPN players
by first initial + last name (the two sources use different player IDs).
"""
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

import nba_model as nm
import nba_players as npl

RAW = Path(__file__).resolve().parents[2] / "raw" / "nba"
PLAYS = {"Out": 0.0, "Doubtful": 0.25, "Questionable": 0.5, "Day-To-Day": 0.6, "Probable": 0.9}


def norm(name):
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(jr|sr|ii|iii|iv)\b\.?", "", s).replace(".", " ").replace("'", "")
    parts = [p for p in s.split() if p]
    return f"{parts[0][0]} {parts[-1]}" if len(parts) >= 2 else s


def prior_book(espn_rows):
    """Book seeded with last season (history play-by-play) under ESPN player IDs, matched by name."""
    hist = pd.read_parquet(RAW / "player_games.parquet")
    last = hist[hist.season == hist.season.max()]
    key = {}
    for (name), g in espn_rows.groupby("name"):
        key[norm(name)] = g.pid.iloc[0]
    book = npl.Book()
    matched = 0
    for (pid, name), x in last.groupby(["pid", "name"]):
        k = norm(name)
        if k in key:
            e = key[k]
            book.c[e] += 0.5 * x[npl.STATS].sum().values
            book.recent[e] = list(x.sort_values("date")["min"].tail(5))
            matched += 1
    lg_last = last[npl.STATS].sum().values
    return book, lg_last, matched


def style_live(PM, c):
    """Playstyle group from a player's counts, using the groups saved by the backtest (nearest group centre)."""
    if c is None or c[0] < 100 or "styles" not in PM:
        return None
    S = PM["styles"]
    x = (np.array(npl.style_features(c)) - np.array(S["mean"])) / np.array(S["scale"])
    return min(S["km"], key=lambda k: float(((x - np.array(S["km"][k])) ** 2).sum()))


def team_features_live(PM, book, keep, side, team_hist):
    """Same inputs as the backtest: minutes-weighted style mix, rotation form, usual rotation minutes missing."""
    m = (side["mins"][None, :] * side["avail"]).mean(0)
    w = m / max(m.sum(), 1)
    mix = dict.fromkeys(npl.STYLE_KEYS, 0.0)
    for r, wi in zip(keep, w):
        st = style_live(PM, book.c.get(r["pid"]))
        r["style"] = st
        if st:
            mix[st] += wi
    form = float(np.sum([wi * book.form(r["pid"]) for r, wi in zip(keep, w)]))
    usual = defaultdict(float)
    for g in team_hist[-5:]:
        for pid, mm in g.items():
            usual[pid] += mm / max(len(team_hist[-5:]), 1)
    playing = {r["pid"]: wi for r, wi in zip(keep, w)}
    missing = float(sum(mm for pid, mm in usual.items() if mm >= 15 and playing.get(pid, 0) < 0.01))
    out = {**{f"st_{k}": v for k, v in mix.items()}, "form": form, "missing": missing}
    out["missing_list"] = [r["name"] for r in keep if r["play"] == 0 and usual.get(r["pid"], 0) >= 15]
    return out


def form_arrow(rows):
    """-4..4: last 10 games vs his season, on points + rebounds + assists per 36 minutes."""
    if len(rows) < 6 or rows["min"].sum() < 60:
        return 0
    v = lambda r: (r.pts + r.oreb + r.dreb + r.ast).sum() / max(r["min"].sum(), 1) * 36
    season, recent = v(rows), v(rows.tail(10))
    if season <= 0:
        return 0
    d = (recent - season) / season
    for k, cut in ((4, 0.30), (3, 0.20), (2, 0.12), (1, 0.05)):
        if d >= cut:
            return k
        if d <= -cut:
            return -k
    return 0


def build_side(team, opp, R, book, L, X, inj, n, rng):
    """Roster, minutes and availability (n sims) for one team tonight."""
    recent_ids = X[X.team == team].sort_values("date").groupby("pid").date.max().sort_values().index[-17:]
    roster = []
    for pid in recent_ids:
        rows = X[(X.team == team) & (X.pid == pid)].sort_values("date")
        roster.append({"pid": pid, "name": rows.name.iloc[-1], "short": rows.short.iloc[-1], "pos": rows.pos.iloc[-1],
                       "form": form_arrow(rows), "gp": len(rows), "last": str(rows.date.iloc[-1].date())})
    status = {i["id"]: i for i in inj.get(team, [])}
    keep = []
    for r in roster:
        s = status.get(r["pid"])
        r["status"] = s["status"] if s else ""
        r["detail"] = s["detail"] if s else ""
        r["play"] = PLAYS.get(r["status"], 1.0) if s else 1.0
        r["min"] = book.proj_min(r["pid"])
        if r["min"] >= 4 or r["play"] < 1:
            keep.append(r)
    # minutes add up to 240: the rotation keeps its recent minutes and the deep bench gets what's left
    order = sorted(range(len(keep)), key=lambda i: -keep[i]["min"])
    left = 240.0
    for i in order:
        exp = keep[i]["min"] * keep[i]["play"]
        give = min(exp, max(left, 0.0))
        keep[i]["min"] = give / keep[i]["play"] if keep[i]["play"] > 0 else 0.0
        left -= give
    keep = [r for r in keep if r["min"] > 0.5 or r["play"] < 1]
    ids = [r["pid"] for r in keep]
    avail = (rng.random((n, len(ids))) < np.array([r["play"] for r in keep])[None, :]).astype(float)
    avail[avail.sum(1) < 5] = 1.0
    # minutes swing from night to night (foul trouble, blowouts, hot hands): about +/-15% per player per game
    avail = avail * np.exp(rng.normal(0, 0.15, avail.shape))
    lg = R.lg()
    side = {"R": [book.rates(p, L) for p in ids], "mins": np.array([r["min"] for r in keep]), "avail": avail,
            "dfn": R.team(team, "d"), "lg": lg, "orb": float(nm.combine(R.team(team, "o"), R.team(opp, "d"), lg)[6]),
            "ast": float(np.clip(X[X.team == team].ast.sum() / max((X[X.team == team].fgm2 + X[X.team == team].fgm3).sum(), 1), 0.4, 0.8)),
            "ids": ids}
    return side, keep


def box_out(keep, box, dreb, avail, mins, sc=None):
    """Median box score per player across sims (only sims where he plays count for his line)."""
    m = mins[None, :] * avail
    m = m / m.sum(1, keepdims=True) * 240
    sc = sc or {}
    pts = npl.points(box) * sc.get("pts", 1.0)          # backtest-measured correction per stat
    out = []
    for j, r in enumerate(keep):
        on = avail[:, j] > 0
        if not on.any():
            out.append({**{k: r[k] for k in ("pid", "name", "short", "pos", "form", "status", "detail")}, "plays": 0})
            continue
        med = lambda a: float(np.median(a[on]))
        reb = (box[:, j, 7] + dreb[:, j]) * sc.get("reb", 1.0)
        astj, tpmj = box[:, j, 8] * sc.get("ast", 1.0), box[:, j, 3] * sc.get("tpm", 1.0)
        out.append({**{k: r[k] for k in ("pid", "name", "short", "pos", "form", "status", "detail")}, "style": r.get("style"), "plays": round(float(on.mean()), 2),
                    "min": round(med(m[:, j])), "pts": round(med(pts[:, j]), 1), "pts_mean": round(float(pts[on, j].mean()), 1),
                    "reb": round(med(reb), 1), "ast": round(med(astj), 1), "tpm": round(med(tpmj), 1),
                    "p20": round(float((pts[on, j] >= 20).mean()), 3)})
    out.sort(key=lambda x: (-(x.get("min") or 0)))
    return out


def sample_game(home, away, hk, ak, M, pace, shift_h, shift_a, rng, names):
    """One simulated game told play by play (scalar version of the same rules)."""
    log, score = [], {"a": 0, "h": 0}
    sides = {"h": (home, away, shift_h), "a": (away, home, shift_a)}
    P = int(np.clip(round(rng.normal(pace, 4)), 80, 120))
    pick = lambda w: int(np.searchsorted(np.cumsum(w), rng.random() * w.sum()))
    for i in range(2 * P):
        s = "a" if i % 2 == 0 else "h"
        off, dfn, sh = sides[s]
        k = len(off["ids"])
        m = off["mins"] * off["avail"][0]
        rates = off["R"]
        lg = off["lg"]
        q = lambda j: nm.ex_(np.r_[nm.lg_(np.clip([rates[j]["to"], rates[j]["ft"], rates[j]["s3"], rates[j]["p2"], rates[j]["p3"]], 1e-3, 1 - 1e-3)) + nm.lg_(dfn["dfn"][:5]) - nm.lg_(lg[:5]) + np.r_[0, 0, 0, sh, sh]])
        sec = 2880 * (1 - i / (2 * P))
        per, clock = min(4, int((2880 - sec) // 720) + 1), sec % 720 if sec % 720 else 720
        t = f"Q{per} {int(clock // 60)}:{int(clock % 60):02d}"
        f = pick(m * np.array([r["use"] for r in rates]))
        nm_ = lambda j, side=off: names.get(side["ids"][j], "?")
        qq = q(f)
        if rng.random() < qq[0]:
            log.append([t, s, f"{nm_(f)} turnover", score["a"], score["h"]]); continue
        for _ in range(4):
            if rng.random() < qq[1]:
                made = int(rng.random() < rates[f]["ftp"]) + int(rng.random() < rates[f]["ftp"])
                score[s] += made
                log.append([t, s, f"{nm_(f)} makes {made} of 2 free throws", score["a"], score["h"]]); break
            three = rng.random() < qq[2]
            mk = rng.random() < (qq[4] if three else qq[3])
            if mk:
                score[s] += 3 if three else 2
                txt = f"{nm_(f)} makes a {'three' if three else 'two'}"
                if rng.random() < off["ast"]:
                    a = pick(m * np.array([r["ast"] for r in rates]))
                    if a != f:
                        txt += f" (assist {nm_(a)})"
                log.append([t, s, txt, score["a"], score["h"]]); break
            log.append([t, s, f"{nm_(f)} misses a {'three' if three else 'two'}", score["a"], score["h"]])
            if rng.random() < off["orb"]:
                r = pick(m * np.array([x["orb"] for x in rates]))
                log.append([t, s, f"{nm_(r)} offensive rebound", score["a"], score["h"]])
                f = pick(m * np.array([x["use"] for x in rates])); qq = q(f)
                continue
            dm = dfn["mins"] * dfn["avail"][0]
            d = pick(dm * np.array([x["drb"] for x in dfn["R"]]))
            log.append([t, "h" if s == "a" else "a", f"{nm_(d, dfn)} defensive rebound", score["a"], score["h"]]); break
    return log, score
