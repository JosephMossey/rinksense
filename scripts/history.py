"""Saved predictions and real box scores: one file per NFL week or NBA day.

Each game's pregame prediction is saved while the game hasn't started and frozen at kickoff.
After the game, ESPN's final box score is added next to it, so the site can show what we said
and what happened. Files: <sport>/data/history/<key>.js plus history/index.js (the list of weeks/days).
"""
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import requests

ESPN = {"nfl": "https://site.api.espn.com/apis/site/v2/sports/football/nfl",
        "nba": "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"}
DROP = ("sample",)                       # the NBA play-by-play sample game is too big to keep for every game
S = requests.Session()
S.headers["User-Agent"] = "rinksense-history/1.0"


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _pair(v):
    a, _, b = str(v).partition("/") if "/" in str(v) else str(v).partition("-")
    return int(_num(a)), int(_num(b))


def nfl_box(d, code):
    """ESPN summary -> {team: [player lines]} with passing, rushing and receiving."""
    out = {}
    for t in d.get("boxscore", {}).get("players", []):
        tm = code.get(t["team"]["abbreviation"], t["team"]["abbreviation"])
        rows = {}
        for cat in t.get("statistics", []):
            lab = cat.get("labels", [])
            for a in cat.get("athletes", []):
                nm = a["athlete"]["displayName"]
                s = dict(zip(lab, a.get("stats", [])))
                r = rows.setdefault(nm, {"name": nm, "pos": a["athlete"].get("position", {}).get("abbreviation", "")})
                if cat["name"] == "passing":
                    r["cmp"], r["att"] = _pair(s.get("C/ATT", "0/0"))
                    r.update(pass_yds=int(_num(s.get("YDS"))), pass_td=int(_num(s.get("TD"))), int=int(_num(s.get("INT"))))
                elif cat["name"] == "rushing":
                    r.update(car=int(_num(s.get("CAR"))), rush_yds=int(_num(s.get("YDS"))), rush_td=int(_num(s.get("TD"))))
                elif cat["name"] == "receiving":
                    r.update(rec=int(_num(s.get("REC"))), rec_yds=int(_num(s.get("YDS"))), rec_td=int(_num(s.get("TD"))), tgt=int(_num(s.get("TGTS"))))
        keep = [r for r in rows.values() if r.get("att") or r.get("car") or r.get("tgt") or r.get("rec")]
        keep.sort(key=lambda r: (-(r.get("att") or 0), -((r.get("rush_yds") or 0) + (r.get("rec_yds") or 0))))
        out[tm] = keep
    return out


def nba_box(d, code):
    """ESPN summary -> {team: [player lines]}; players who didn't play are listed with dnp."""
    out = {}
    for t in d.get("boxscore", {}).get("players", []):
        tm = code.get(t["team"]["abbreviation"], t["team"]["abbreviation"])
        rows = []
        for cat in t.get("statistics", [])[:1]:
            keys = cat.get("keys", [])
            for a in cat.get("athletes", []):
                nm = a["athlete"]["displayName"]
                if a.get("didNotPlay") or not a.get("stats"):
                    rows.append({"name": nm, "dnp": a.get("reason") or "DNP"})
                    continue
                s = dict(zip(keys, a["stats"]))
                fgm, fga = _pair(s.get("fieldGoalsMade-fieldGoalsAttempted", "0-0"))
                tpm, tpa = _pair(s.get("threePointFieldGoalsMade-threePointFieldGoalsAttempted", "0-0"))
                rows.append({"name": nm, "pos": a["athlete"].get("position", {}).get("abbreviation", ""), "starter": bool(a.get("starter")),
                             "min": int(_num(s.get("minutes"))), "pts": int(_num(s.get("points"))), "reb": int(_num(s.get("rebounds"))),
                             "ast": int(_num(s.get("assists"))), "tpm": tpm, "tpa": tpa, "fgm": fgm, "fga": fga,
                             "stl": int(_num(s.get("steals"))), "blk": int(_num(s.get("blocks"))), "to": int(_num(s.get("turnovers")))})
        out[tm] = rows
    return out


class History:
    def __init__(self, sport, data_dir, code):
        self.sport, self.code = sport, code
        self.dir = Path(data_dir) / "history"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.files = {}
        self.index = self._read(self.dir / "index.js") or {}

    @staticmethod
    def _read(path):
        if not path.exists():
            return None
        t = path.read_text(encoding="utf-8").strip().splitlines()[-1]
        return json.loads(re.sub(r"^window\.\w+(\[[^\]]*\])?=", "", t).rstrip(";"))

    def file(self, key):
        if key not in self.files:
            self.files[key] = self._read(self.dir / f"{key}.js") or {"key": key, "games": {}}
        return self.files[key]

    def get(self, key, gid):
        return self.file(key)["games"].get(gid)

    def record(self, key, label, g):
        """Save a game. Before it starts the newest prediction wins; after that the saved one is frozen."""
        f = self.file(key)
        f["label"] = label
        g = json.loads(json.dumps({k: v for k, v in g.items() if k not in DROP and not k.startswith("_")}, default=float))
        old = f["games"].get(g["id"])
        if g.get("state") == "pre" or old is None:
            if old and "fin" in old:
                g["fin"] = old["fin"]
            f["games"][g["id"]] = g
        else:
            old.update({k: g[k] for k in ("state", "status", "score") if k in g})

    def finalize(self, now, wait_hours=3.5):
        """Add ESPN's final score and box score to every saved game that has ended."""
        for key in sorted(set(self.index) | set(self.files)):
            meta = self.index.get(key, {})
            if key not in self.files and not meta.get("pending"):
                continue
            for gid, g in self.file(key)["games"].items():
                if "fin" in g or datetime.fromisoformat(g["time"].replace("Z", "+00:00")) > now - timedelta(hours=wait_hours):
                    continue
                try:
                    d = S.get(f"{ESPN[self.sport]}/summary", params={"event": gid}, timeout=30).json()
                except (requests.RequestException, ValueError):
                    continue
                comp = (d.get("header", {}).get("competitions") or [{}])[0]
                if not comp.get("status", {}).get("type", {}).get("completed"):
                    continue
                sc = {c["homeAway"]: int(_num(c.get("score"))) for c in comp.get("competitors", [])}
                box = (nfl_box if self.sport == "nfl" else nba_box)(d, self.code)
                g["fin"] = {"score": [sc.get("away", 0), sc.get("home", 0)], "box": box, "status": comp["status"]["type"].get("shortDetail", "Final")}
                g["state"] = "post"
                if g.get("p") is not None and sc.get("home") != sc.get("away"):
                    g["right"] = int((g["p"] > 0.5) == (sc["home"] > sc["away"]))

    def save(self):
        for key, f in self.files.items():
            gs = list(f["games"].values())
            self.index[key] = {"key": key, "label": f.get("label", key), "n": len(gs),
                               "right": sum(g.get("right") == 1 for g in gs), "wrong": sum(g.get("right") == 0 for g in gs),
                               "pending": sum("fin" not in g for g in gs), "first": min((g["time"] for g in gs), default="")}
            body = json.dumps(f, separators=(",", ":"))
            (self.dir / f"{key}.js").write_text(f"window.RS_HIST=window.RS_HIST||{{}};\nwindow.RS_HIST[{json.dumps(key)}]={body};\n", encoding="utf-8")
        idx = dict(sorted(self.index.items(), key=lambda kv: kv[1]["first"]))
        (self.dir / "index.js").write_text("window.RS_HIST_INDEX=" + json.dumps(idx, separators=(",", ":")) + ";\n", encoding="utf-8")
