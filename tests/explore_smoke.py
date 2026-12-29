"""Smoke test for the Explore tab's data files. Offline.

    python -m tests.explore_smoke

Packs a few made-up plate appearances and checks they come back unchanged,
then checks that every committed season file is readable and that index.json
agrees with it.
"""
import json

import numpy as np
import pandas as pd

from build_explorer_data import EVENTS, FORMAT, NO_ANGLE, OUT, PITCHES, pack, unpack

nan = np.nan
ROWS = pd.DataFrame([
    # Two plate appearances out of order, one untracked strikeout, and one row
    # from a game that is not in the schedule (must be dropped).
    dict(game_pk=1, at_bat_number=2, batter=30, pitcher=10, events="strikeout", type="S", stand="R",
         p_throws="L", inning_topbot="Top", outs_when_up=1, on_1b=nan, on_2b=nan, on_3b=nan, inning=1,
         balls=1, strikes=2, pitch_type=nan, release_speed=nan, launch_speed=nan, launch_angle=nan,
         launch_speed_angle=nan, hc_x=nan, hc_y=nan, hit_distance_sc=nan, bat_speed=nan,
         bat_score=0, post_bat_score=0, pitch_number=4, home_team="BOS", away_team="NYY"),
    dict(game_pk=1, at_bat_number=1, batter=20, pitcher=10, events="home_run", type="X", stand="L",
         p_throws="L", inning_topbot="Top", outs_when_up=0, on_1b=99.0, on_2b=nan, on_3b=98.0, inning=1,
         balls=3, strikes=2, pitch_type="FF", release_speed=97.6, launch_speed=110.4, launch_angle=28,
         launch_speed_angle=6, hc_x=125.42, hc_y=50.0, hit_distance_sc=431, bat_speed=76.2,
         bat_score=0, post_bat_score=3, pitch_number=7, home_team="BOS", away_team="NYY"),
])
ROWS = pd.concat([ROWS, ROWS.iloc[[0]].assign(game_pk=2)], ignore_index=True)
GAMES = {1: {"date": "2026-04-01", "venue": [3, "Fenway Park"], "night": 1, "temp": None, "hs": 0, "as": 3}}


def check_round_trip():
    blob, n, ng = pack(2026, ROWS, GAMES)
    head, c = unpack(blob)
    assert (n, ng, head["format"], head["n"]) == (2, 1, FORMAT, 2)
    assert head["games"] == [[1, "2026-04-01", "BOS", "NYY", 0, 1, None, 0, 3, 2]]
    assert [head["players"][i] for i in c["batter"]] == [20, 30]
    assert [EVENTS[i] for i in c["event"]] == ["home_run", "strikeout"]
    assert [PITCHES[i] for i in c["pitch"]] == ["FF", ""]
    want = dict(ev=[1104, 0], dist=[431, 0], velo=[98, 0], angle=[28, NO_ANGLE], spray=[0, NO_ANGLE],
                bat=[76, 0], runs=[3, 0], seen=[7, 4], count=[2 + 12 + 32, 2 + 4],
                flags=[1 + 2 + 32 + 128, 2 + 8])
    for k, v in want.items():
        assert c[k].tolist() == v, (k, c[k].tolist())


def check_committed():
    index = json.loads((OUT / "index.json").read_text(encoding="utf-8"))
    known = {p[0] for p in index["players"]}
    assert index["events"] == EVENTS and index["pitches"] == PITCHES
    for s in index["seasons"]:
        head, c = unpack((OUT / f"pa_{s['season']}.bin.gz").read_bytes())
        assert head["n"] == s["pa"] == sum(g[9] for g in head["games"])
        assert set(head["players"]) <= known
        assert c["event"].max() < len(EVENTS) and c["batter"].max() < len(head["players"])
        rate = (c["event"] == EVENTS.index("home_run")).mean()
        assert 0.02 < rate < 0.045, (s["season"], rate)
    print(f"  {len(index['seasons'])} season files readable")


if __name__ == "__main__":
    check_round_trip()
    check_committed()
    print("explore smoke: OK")
