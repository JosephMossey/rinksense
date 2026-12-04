"""nflverse play-by-play -> team drives and player lines per game.

  python scripts/nfl_data.py

Reads ../raw/nfl/pbp/play_by_play_<year>.csv.gz (nflverse, CC-BY-4.0) and ../raw/nfl/games.csv.
Writes ../raw/nfl/team_games.parquet (drive results, yards, QB, lines) and ../raw/nfl/player_games.parquet.
"""
from pathlib import Path

import numpy as np
import pandas as pd

RAW = Path(__file__).resolve().parents[2] / "raw" / "nfl"
OUTCOMES = ["td", "fg", "none", "to", "opp_td", "safety"]
DRIVE_MAP = {"Touchdown": "td", "Field goal": "fg", "Punt": "none", "Turnover on downs": "none", "Missed field goal": "none",
             "End of half": "none", "Turnover": "to", "Opp touchdown": "opp_td", "Safety": "safety"}
COLS = ["game_id", "season", "season_type", "week", "posteam", "defteam", "home_team", "away_team", "fixed_drive", "fixed_drive_result",
        "play_type", "yards_gained", "pass_attempt", "rush_attempt", "sack", "complete_pass", "pass_touchdown", "rush_touchdown",
        "interception", "passer_player_id", "passer_player_name", "rusher_player_id", "rusher_player_name", "receiver_player_id",
        "receiver_player_name", "qb_dropback", "epa", "two_point_attempt", "extra_point_result", "two_point_conv_result"]


def season(y):
    d = pd.read_csv(RAW / "pbp" / f"play_by_play_{y}.csv.gz", usecols=lambda c: c in COLS, low_memory=False)
    d = d[d.season_type == "REG"]
    teams, players = [], []
    for gid, g in d.groupby("game_id", sort=False):
        home, away = g.home_team.iloc[0], g.away_team.iloc[0]
        for t, opp in ((home, away), (away, home)):
            x = g[g.posteam == t]
            dr = x.dropna(subset=["fixed_drive"]).groupby("fixed_drive").fixed_drive_result.first().map(DRIVE_MAP).dropna()
            cnt = dr.value_counts()
            pas = x[(x.play_type == "pass")]
            run = x[(x.play_type == "run")]
            pat = x[x.extra_point_result.notna()]
            two = x[x.two_point_conv_result.notna()]
            qb = x[x.qb_dropback == 1].passer_player_id.dropna()
            r = {"game_id": gid, "season": y, "week": int(g.week.iloc[0]), "team": t, "opp": opp, "home": int(t == home),
                 **{o: int(cnt.get(o, 0)) for o in OUTCOMES}, "drives": int(len(dr)),
                 "pass_yds": float(pas.yards_gained.sum()), "rush_yds": float(run.yards_gained.sum()),
                 "pass_td": int(x.pass_touchdown.sum()), "rush_td": int(x.rush_touchdown.sum()),
                 "dropbacks": int((x.qb_dropback == 1).sum()), "pass_epa": float(x[x.qb_dropback == 1].epa.sum()),
                 "rush_plays": len(run), "rush_epa": float(run.epa.sum()),
                 "pat_good": int((pat.extra_point_result == "good").sum()), "pat_att": len(pat),
                 "two_good": int((two.two_point_conv_result == "success").sum()), "two_att": len(two),
                 "qb_id": qb.mode().iat[0] if len(qb) else None}
            teams.append(r)
            # player lines
            for pid, p in pas.groupby("passer_player_id"):
                players.append({"game_id": gid, "season": y, "week": r["week"], "team": t, "opp": opp, "home": r["home"], "pid": pid,
                                "name": p.passer_player_name.iloc[0], "role": "pass", "att": int(p.pass_attempt.sum() - p.sack.sum()), "cmp": int(p.complete_pass.sum()),
                                "yds": float(p[p.sack == 0].yards_gained.sum()), "td": int(p.pass_touchdown.sum()), "int": int(p.interception.sum())})
            for pid, p in run.groupby("rusher_player_id"):
                players.append({"game_id": gid, "season": y, "week": r["week"], "team": t, "opp": opp, "home": r["home"], "pid": pid,
                                "name": p.rusher_player_name.iloc[0], "role": "rush", "att": len(p), "yds": float(p.yards_gained.sum()),
                                "td": int(p.rush_touchdown.sum()), "int": 0})
            for pid, p in pas.groupby("receiver_player_id"):
                players.append({"game_id": gid, "season": y, "week": r["week"], "team": t, "opp": opp, "home": r["home"], "pid": pid,
                                "name": p.receiver_player_name.iloc[0], "role": "rec", "att": len(p), "yds": float(p[p.complete_pass == 1].yards_gained.sum()),
                                "td": int(p.pass_touchdown.sum()), "int": 0, "rec": int(p.complete_pass.sum())})
    return pd.DataFrame(teams), pd.DataFrame(players)


def main():
    G = pd.read_csv(RAW / "games.csv")
    T, P = [], []
    for y in range(2020, 2027):
        t, p = season(y)
        print(y, t.game_id.nunique(), "games", round(t.drives.mean(), 2), "drives/team", round(t.td.sum() / t.drives.sum(), 3), "TD rate")
        T.append(t); P.append(p)
    T, P = pd.concat(T, ignore_index=True), pd.concat(P, ignore_index=True)
    keep = ["game_id", "gameday", "gametime", "home_score", "away_score", "result", "total", "overtime", "away_rest", "home_rest",
            "spread_line", "total_line", "away_moneyline", "home_moneyline", "home_spread_odds", "away_spread_odds", "over_odds", "under_odds",
            "div_game", "roof", "temp", "wind", "away_qb_id", "home_qb_id", "away_qb_name", "home_qb_name", "espn"]
    T = T.merge(G[keep], on="game_id", how="left")
    T["pts"] = np.where(T.home == 1, T.home_score, T.away_score)
    T["opp_pts"] = np.where(T.home == 1, T.away_score, T.home_score)
    T.to_parquet(RAW / "team_games.parquet")
    P.to_parquet(RAW / "player_games.parquet")
    # check: drive results reproduce the score (TD 6 + kicks/2-pt, FG 3, safeties and defensive scores to the other side)
    o = T.set_index(["game_id", "team"])
    calc = 6 * T.td + 3 * T.fg + T.pat_good + 2 * T.two_good
    opp = T[["game_id", "team", "opp_td", "safety"]].rename(columns={"team": "opp", "opp_td": "their_opp_td", "safety": "their_safety"})
    T2 = T.merge(opp, on=["game_id", "opp"])
    calc2 = 6 * T2.td + 3 * T2.fg + T2.pat_good + 2 * T2.two_good + 6 * T2.their_opp_td + 2 * T2.their_safety
    ok = T2.pts.notna()
    print("points rebuilt from drives (within 2):", round(float(((calc2 - T2.pts).abs() <= 2)[ok].mean()), 3), "exact:", round(float((calc2 == T2.pts)[ok].mean()), 3))
    print(len(T), "team-games,", len(P), "player lines")


if __name__ == "__main__":
    main()
