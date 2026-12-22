#!/usr/bin/env python3
"""Score today's slate with the shadow model and file the result. Publishes nothing.

    python -m shadow.run_daily                       score today, once
    python -m shadow.run_daily --bootstrap           build the season files, then stop
    python -m shadow.run_daily --date D --replay     rescore a past day to a local file only

The first run of a day is the record. Later runs that day leave it alone, so nothing scored
after a game starts can replace a pre-game prediction. Logs show counts, never names: this
repository's logs are public.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

from etl.db import DATA_DIR, DB_PATH
from shadow import data, features, model

FALLBACK_DAYS = 14        # how far back to look for a team's last lineup, as the live run does
NOT_PLAYING = ("Postponed", "Cancelled", "Suspended")


def build_slate(G, L, history, date, now=None, posted=True):
    """Rows to score. `now` drops games already started; posted=False ignores today's lineups."""
    G = G[(G.date == date) & (G.resumed == 0) & ~G.detail.str.startswith(NOT_PLAYING)].drop_duplicates("game_pk")
    if now is not None:
        G = G[(G.phase == "Preview") & (pd.to_datetime(G.utc, utc=True) > now)]
    cutoff = str(dt.date.fromisoformat(date) - dt.timedelta(FALLBACK_DAYS))
    recent = history[history.date >= cutoff].sort_values(["date", "utc"])
    recent = recent.assign(team=np.where(recent.home.eq(1), recent.home_id, recent.away_id))
    out, skipped = [], 0
    for g in G.to_dict("records"):
        for home in (1, 0):
            team = g["home_id"] if home else g["away_id"]
            line = L[(L.game_pk == g["game_pk"]) & (L.home == home)] if posted else L.iloc[:0]
            source = "posted"
            if len(line) < 9:
                past = recent[recent.team == team]
                if past.empty:
                    skipped += 1
                    continue
                line = past[past.game_pk == past.game_pk.iloc[-1]]
                source = "recent:" + line.date.iloc[0]
            sp = g["prob_away"] if home else g["prob_home"]
            for batter, slot in zip(line.batter, line.slot):
                out.append({**{k: g[k] for k in ("game_pk", "season", "date", "utc", "venue_id", "elev", "night", "dh", "home_id", "away_id")},
                            "home": home, "slot": slot, "batter": batter, "sp": sp, "lineup_source": source})
    if skipped:
        print(f"[shadow] {skipped} teams skipped: no lineup posted or recent")
    return pd.DataFrame(out)


def score(state, date, slate_games, slate_lineups, now=None, posted=True):
    season = int(date[:4])
    P, R, daily = data.load_history(state, season, before=date)
    S = build_slate(slate_games, slate_lineups, R, date, now, posted)
    if S.empty:
        return S
    hand = P.groupby("pitcher").p_throws.last()
    S["sp_known"] = S.sp.notna() & S.sp.isin(hand.index)
    S["sp"] = S.sp.fillna(-1).astype("int64")         # unknown starter: league average
    S["sp_hand"] = S.sp.map(hand).fillna("R")
    S["split_date"], S["today"], S["y"] = False, True, 0
    rows, F = features.build(P, pd.concat([R.assign(today=False), S], ignore_index=True), daily, season)
    today = rows.today.astype(bool).values
    out = rows[today].reset_index(drop=True).astype({"sp_known": bool})
    out["p"] = model.fit_predict(F, rows.season.values, rows.y.values, season, today)
    out["card_rank"] = model.card(out)
    return out[["date", "utc", "game_pk", "batter", "home", "sp", "sp_known", "usual_slot", "lineup_source", "p", "card_rank"]]


def live_board(date, db=DB_PATH):
    """The live run's board for the date, read only. Empty if it has none."""
    cols = "game_pk, batter_id AS batter, composite AS live_score, selected AS live_selected, batting_order AS live_order, created_at AS live_at"
    if not Path(db).exists():
        return pd.DataFrame(columns=["game_pk", "batter", "live_score", "live_selected", "live_order", "live_at"])
    con = sqlite3.connect(f"{Path(db).resolve().as_uri()}?mode=ro", uri=True)
    try:
        live = pd.read_sql_query(f"SELECT {cols} FROM daily_picks WHERE date = ?", con, params=(date,))
    finally:
        con.close()
    live = live.dropna(subset=["game_pk", "batter"]).astype({"game_pk": "int64", "batter": "int64"})
    return live.sort_values("live_selected", ascending=False).drop_duplicates(["game_pk", "batter"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Shadow home run model, daily run")
    ap.add_argument("--date", default=None, help="slate date, YYYY-MM-DD (default: today in New York)")
    ap.add_argument("--bootstrap", action="store_true", help="build missing season files and stop")
    ap.add_argument("--replay", action="store_true", help="rescore a past date to a local file; never filed")
    ap.add_argument("--local", action="store_true", help="do not read or write R2")
    ap.add_argument("--state", default=str(DATA_DIR / "shadow"), help="folder for the season files")
    a = ap.parse_args(argv)

    now = pd.Timestamp.now(tz="UTC")
    date = a.date or str(now.tz_convert("America/New_York").date())
    season = int(date[:4])
    yesterday = str(dt.date.fromisoformat(date) - dt.timedelta(1))
    if a.local:
        remote = None
    else:
        from shadow.remote import R2
        remote = R2()
    state = data.State(Path(a.state), remote)

    if not a.bootstrap:
        if a.date and not a.replay and date != str(now.tz_convert("America/New_York").date()):
            ap.error("a past or future date needs --replay")
        G, L = data.parse_schedule(data.fetch_schedule(date, date), season)
        if G.empty:
            print(f"[shadow] {date}: no regular-season games")
            return 0
        if not a.replay and state.has(f"log/{date}"):
            print(f"[shadow] {date}: already filed; leaving it alone")
            return 0

    for s in range(data.FIRST_SEASON, season + 1):
        data.update_season(state, s, yesterday)
        print(f"[shadow] season {s} ready")
    if a.bootstrap:
        return 0

    out = score(state, date, G, L, now=None if a.replay else now)
    if out.empty:
        print(f"[shadow] {date}: nothing left to score")
        return 0
    out = out.merge(live_board(date), on=["game_pk", "batter"], how="outer")
    out["date"] = date
    out["filed_at"], out["code"] = now.isoformat(), os.environ.get("GITHUB_SHA", "")
    (state.folder / "log").mkdir(exist_ok=True)
    if a.replay:
        out.to_parquet(state.folder / f"replay_{date}.parquet", index=False)
    else:
        state.save(f"log/{date}", out)
    print(f"[shadow] {date}: scored {out.p.notna().sum()} hitters in {out[out.p.notna()].game_pk.nunique()} games; "
          f"live board has {out.live_score.notna().sum()}, both have {(out.p.notna() & out.live_score.notna()).sum()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
