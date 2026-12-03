"""Turn shufinskiy/nba_data play-by-play (cdn.nba.com format) into one row per team per game.

  python scripts/nba_parse.py

Reads ../raw/nba/pbp/cdnnba_*.tar.xz, writes ../raw/nba/team_games.parquet.
Counts what the possession simulator needs: two- and three-point attempts and makes, shooting
free-throw trips, and-ones, free throws, turnovers, offensive and defensive rebounds, possessions.
"""
import tarfile
from pathlib import Path

import numpy as np
import pandas as pd

RAW = Path(__file__).resolve().parents[2] / "raw" / "nba"   # rinksense/scripts -> ../raw/nba


def team_games(df, season, playoffs):
    df = df[df.periodType.notna() | df.actionType.notna()].copy()
    df["made"] = df.shotResult.eq("Made") | (df.actionType.eq("freethrow") & ~df.description.fillna("").str.startswith("MISS"))
    df["deadball"] = df.qualifiers.fillna("").str.contains("deadball")
    rows = []
    for gid, g in df.groupby("gameId", sort=False):
        teams = g.teamId.dropna().unique()
        if len(teams) != 2:
            continue
        # the home team is the one whose points move scoreHome
        sc = g[g.actionType.isin(["2pt", "3pt", "heave", "freethrow"]) & g.made]
        dh = sc.scoreHome.diff().fillna(sc.scoreHome)
        home = sc.loc[dh > 0, "teamId"].mode()
        if home.empty:
            continue
        home = int(home.iat[0])
        away = int([t for t in teams if int(t) != home][0])
        t0 = pd.to_datetime(g.timeActual.dropna().iloc[0], utc=True).tz_convert("America/New_York")
        last = g[g.actionType.eq("game") | g.scoreHome.notna()].iloc[-1]
        final = {home: int(last.scoreHome), away: int(last.scoreAway)}
        ot = int((g.period > 4).any())
        codes = g.dropna(subset=["teamTricode"]).drop_duplicates("teamId").set_index("teamId").teamTricode
        for t, o in ((home, away), (away, home)):
            x = g[g.teamId == t]
            fg = x[x.actionType.isin(["2pt", "3pt", "heave"])].replace({"actionType": {"heave": "3pt"}})
            ft = x[x.actionType == "freethrow"]
            st = ft.subType.fillna("")
            reb = x[(x.actionType == "rebound") & (x.personId.fillna(0) > 0)]
            r = {"gid": int(gid), "season": season, "po": playoffs, "date": t0.strftime("%Y-%m-%d"), "team": codes.get(t, str(t)),
                 "opp": codes.get(o, str(o)), "home": int(t == home), "pts": final[t], "opp_pts": final[o], "ot": ot,
                 "fga2": int((fg.actionType == "2pt").sum()), "fgm2": int(((fg.actionType == "2pt") & fg.made).sum()),
                 "fga3": int((fg.actionType == "3pt").sum()), "fgm3": int(((fg.actionType == "3pt") & fg.made).sum()),
                 "fta": len(ft), "ftm": int(ft.made.sum()),
                 "trips2": int(st.eq("1 of 2").sum()), "trips3": int(st.eq("1 of 3").sum()), "and1": int(st.eq("1 of 1").sum()),
                 "tov": int((x.actionType == "turnover").sum()),
                 "oreb": int((reb.subType == "offensive").sum()), "dreb": int((reb.subType == "defensive").sum())}
            rows.append(r)
    T = pd.DataFrame(rows)
    T["poss"] = T.fga2 + T.fga3 - T.oreb + T.tov + 0.44 * T.fta   # standard box-score estimate, same as for ESPN data
    return T


def main():
    out = []
    for f in sorted((RAW / "pbp").glob("cdnnba_*.tar.xz")):
        po = "_po_" in f.name
        season = int(f.stem.split("_")[-1].split(".")[0])
        tf = tarfile.open(f)
        df = pd.read_csv(tf.extractfile(tf.getmembers()[0]), low_memory=False)
        T = team_games(df, season, po)
        print(f.name, T.gid.nunique(), "games", round(T.pts.mean(), 1), "pts/team", round(T.poss.mean(), 1), "poss/team")
        out.append(T)
    T = pd.concat(out, ignore_index=True)
    T.to_parquet(RAW / "team_games.parquet")
    chk = T.groupby("gid").size()
    print("games with two rows:", int((chk == 2).sum()), "of", len(chk))
    # sanity: points from counted events vs final score
    calc = 2 * T.fgm2 + 3 * T.fgm3 + T.ftm
    print("event points match final score:", round(float((calc == T.pts).mean()), 4), "| median gap", float((calc - T.pts).abs().median()))


if __name__ == "__main__":
    main()
