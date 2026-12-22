"""Checks for the shadow model. No network, no database, no R2.

    python -m tests.shadow_smoke
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from shadow import data, features, model, report, run_daily


def fake_pitches(day, rng, games=2, first_pk=None):
    """A small day of Statcast-shaped pitches: 18 hitters a game, 3 trips each, 1 pitch a trip."""
    out = []
    for g in range(games):
        pk = (first_pk or int(day.replace("-", ""))) * 10 + g
        for ab in range(54):
            top, order = ab % 2 == 0, (ab // 2) % 9
            ev, la = rng.normal(90, 12), rng.normal(15, 20)
            out.append(dict(game_pk=pk, game_date=day, game_type="R", at_bat_number=ab + 1, pitch_number=1, inning=ab // 6 + 1,
                            batter=1000 + g * 100 + top * 20 + order, pitcher=5000 + g * 10 + top, stand="L" if order % 2 else "R",
                            p_throws="R", inning_topbot="Top" if top else "Bot", events="home_run" if ev > 102 and la > 15 else "field_out",
                            description="hit_into_play", pitch_type="FF", release_speed=94.0, launch_speed=ev, launch_angle=la,
                            launch_speed_angle=6 if ev > 100 else 3, hc_x=120.0, hc_y=80.0, estimated_woba_using_speedangle=0.4,
                            bat_speed=72.0, swing_length=7.2, attack_angle=9.0, age_bat=27))
    return pd.DataFrame(out).reindex(columns=data.TEXT + data.NUMBERS)


def fake_schedule(day, final=True, games=2, utc="T23:05:00Z"):
    out = []
    for g in range(games):
        team = lambda side: {"team": {"id": g * 2 + side}, "probablePitcher": {"id": 5000 + g * 10 + side}}
        line = lambda top: [{"id": 1000 + g * 100 + top * 20 + i} for i in range(9)]
        out.append(dict(gamePk=int(day.replace("-", "")) * 10 + g, officialDate=day, gameDate=day + utc, dayNight="night", doubleHeader="N",
                        status=dict(codedGameState="F" if final else "S", abstractGameState="Final" if final else "Preview",
                                    detailedState="Final" if final else "Scheduled"),
                        teams={"home": team(1), "away": team(0)}, venue={"id": g + 1, "location": {"elevation": 100}},
                        lineups={"homePlayers": line(0), "awayPlayers": line(1)}))
    return out


def make_state(folder):
    """Two weeks in each season 2021-2023 plus one week of 2024."""
    rng, state = np.random.default_rng(0), data.State(Path(folder))
    for season, n in ((2021, 14), (2022, 14), (2023, 14), (2024, 7)):
        days = [str(d.date()) for d in pd.date_range(f"{season}-04-01", periods=n)]
        parts = [data.reduce_pitches(fake_pitches(d, rng), season) for d in days]
        for i, name in enumerate(("pa", "bat", "pit")):
            state.save(f"{name}_{season}", pd.concat([p[i].assign(fetched_day=d) for p, d in zip(parts, days)], ignore_index=True))
        G, L = data.parse_schedule([g for d in days for g in fake_schedule(d)], season)
        state.save(f"sched_{season}", G)
        state.save(f"lineup_{season}", L)
        state.save(f"done_{season}", pd.DataFrame({"through": [days[-1] if season == 2024 else f"{season}-10-06"]}))
    return state


def check_card_rules():
    s = pd.DataFrame(dict(p=[.9, .8, .7, .6, .5, .4], game_pk=[1, 1, 1, 2, 3, 3], batter=[1, 2, 3, 1, 4, 5]))
    assert model.card(s, size=4).tolist() == [1, 2, 0, 0, 3, 4], "two per game, one entry per hitter"


def check_features_ignore_the_future():
    with tempfile.TemporaryDirectory() as t:
        state = make_state(t)
        G, L = data.parse_schedule(fake_schedule("2024-04-05", final=False), 2024)
        a = run_daily.score(state, "2024-04-05", G, L)
        pa = state.load("pa_2024")
        pa.loc[pa.fetched_day >= "2024-04-05", ["hr", "barrel"]] = 1
        state.save("pa_2024", pa)
        b = run_daily.score(state, "2024-04-05", G, L)
        assert len(a) == 36 and a.p.between(0, 1).all()
        assert np.array_equal(a.p, b.p), "results from the slate date onward changed a prediction"


def check_slate_rules():
    with tempfile.TemporaryDirectory() as t:
        state = make_state(t)
        _, R, _ = data.load_history(state, 2024, "2024-04-05")
        games = fake_schedule("2024-04-05", final=False)
        games[0]["lineups"] = {}                                  # not posted: use the last one
        games[1]["teams"]["home"].pop("probablePitcher")          # starter not announced
        G, L = data.parse_schedule(games, 2024)
        s = run_daily.build_slate(G, L, R, "2024-04-05", now=pd.Timestamp("2024-04-05T15:00Z"))
        assert s[s.game_pk == games[0]["gamePk"]].lineup_source.eq("recent:2024-04-04").all()
        assert s[s.game_pk == games[1]["gamePk"]].lineup_source.eq("posted").all()
        assert run_daily.build_slate(G, L, R, "2024-04-05", now=pd.Timestamp("2024-04-05T23:30Z")).empty, "started games must be dropped"
        out = run_daily.score(state, "2024-04-05", G, L)
        assert (~out.sp_known).sum() == 9 and out.p.notna().all(), "an unknown starter still gets a prediction"
        games[1]["status"]["detailedState"] = "Postponed: Rain"
        G, L = data.parse_schedule(games, 2024)
        assert run_daily.build_slate(G, L, R, "2024-04-05").game_pk.nunique() == 1


def check_failed_download_is_retried():
    real = data.fetch_schedule
    with tempfile.TemporaryDirectory() as t:
        state, rng, asked = make_state(t), np.random.default_rng(1), []

        def fetch(day):
            asked.append(day)
            if day == "2024-04-09" and len(asked) < 6:
                raise RuntimeError("down")
            return fake_pitches(day, rng)

        data.fetch_schedule = lambda a, b: [g for d in pd.date_range("2024-04-01", b) for g in fake_schedule(str(d.date()))]
        try:
            before = len(state.load("pa_2024"))
            try:
                data.update_season(state, 2024, "2024-04-09", fetch=fetch, workers=1)
                raise AssertionError("a failed day must stop the run")
            except RuntimeError:
                pass
            assert state.load("done_2024").through[0] == "2024-04-07" and len(state.load("pa_2024")) == before
            data.update_season(state, 2024, "2024-04-09", fetch=fetch, workers=1)
        finally:
            data.fetch_schedule = real
        pa = state.load("pa_2024")
        assert state.load("done_2024").through[0] == "2024-04-09" and min(asked) == "2024-04-05"
        assert not pa.duplicated(["game_pk", "at_bat_number"]).any() and len(pa) == 9 * 108


def check_missing_season_stops():
    with tempfile.TemporaryDirectory() as t:
        state = make_state(t)
        state.path("done_2022").unlink()
        try:
            data.load_history(state, 2024, "2024-04-05")
        except RuntimeError:
            return
        raise AssertionError("a missing past season must stop the run")


def check_live_board_and_first_run_wins():
    real_fetch, real_board = data.fetch_schedule, run_daily.live_board
    today = str(pd.Timestamp.now(tz="America/New_York").date())
    with tempfile.TemporaryDirectory() as t:
        db = Path(t) / "x.db"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE daily_picks(date, game_pk, batter_id, composite, selected, batting_order, created_at)")
        con.executemany("INSERT INTO daily_picks VALUES (?,?,?,?,?,?,?)", [(today, 1, 2, 70.0, 0, "1", "x"), (today, 1, 2, 70.0, 1, "1", "x"), (today, None, 3, 60.0, 0, "2", "x")])
        con.commit()
        con.close()
        board = run_daily.live_board(today, db)
        assert len(board) == 1 and board.live_selected.iloc[0] == 1
        assert run_daily.live_board(today, Path(t) / "none.db").empty

        state = data.State(Path(t) / "s")
        (state.folder / "log").mkdir()
        state.save(f"log/{today}", pd.DataFrame({"p": [0.5]}))
        data.fetch_schedule = lambda a, b: fake_schedule(today, final=False)
        try:
            assert run_daily.main(["--local", "--state", str(state.folder)]) == 0
        finally:
            data.fetch_schedule, run_daily.live_board = real_fetch, real_board
        assert len(state.load(f"log/{today}")) == 1, "a filed day must not be replaced"


def check_report():
    rows = []
    for d in range(40):
        for b in range(20):
            hit = b < 3
            rows.append(dict(date=f"2027-05-{d:02d}", game_pk=d * 10 + b // 4, batter=b, p=0.3 if hit else 0.1 + b / 1000, live_score=50 + b,
                             card_rank=b + 1 if b < 8 else 0, live_selected=int(b >= 12), hr=int(hit)))
    log = pd.DataFrame(rows)
    out = report.compare(log.drop(columns="hr"), log[["game_pk", "batter", "hr"]], set(log.game_pk))
    assert out["daily ranking"]["shadow"] == 1 and out["daily ranking"]["live"] == 0
    assert abs(out["card hit rate"]["shadow"] - 3 / 8) < 1e-12 and out["card hit rate"]["live"] == 0
    assert out["card hit rate"]["diff"][1] > 0


def check_expected_hr_file():
    X = pd.DataFrame({"launch_speed": [108.0, 70.0], "launch_angle": [28.0, 28.0], "pull": [20.0, 20.0]}).astype("float32")
    p = data._expected_hr_model().predict(X)
    assert p[0] > 0.8 and p[1] < 0.05


def main() -> int:
    failed = 0
    for name, check in list(globals().items()):
        if name.startswith("check_"):
            try:
                check()
                print("PASS", name[6:])
            except Exception as e:
                failed += 1
                print("FAIL", name[6:], type(e).__name__, e)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
