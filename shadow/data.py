"""Data for the shadow model: Statcast pitches and MLB schedules, reduced to small season files.

State, one set per season, under <data dir>/shadow/ and mirrored to R2 under shadow/:
  pa_YYYY      one row per plate appearance
  bat_YYYY     pitch totals per game and hitter     (expected HR, 105+ mph air balls, pitches)
  pit_YYYY     the same per game and pitcher
  sched_YYYY   games;  lineup_YYYY  starting hitters
"""
from __future__ import annotations

import datetime as dt
import gzip
import io
import os
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
import requests

FIRST_SEASON = 2021
RECHECK_DAYS = 3        # Statcast revises recent games, so refetch the last few days
SAVANT = "https://baseballsavant.mlb.com/statcast_search/csv?all=true&type=details&hfGT=R%7C&game_date_gt={d}&game_date_lt={d}"
SCHEDULE = ("https://statsapi.mlb.com/api/v1/schedule?sportId=1&gameType=R&startDate={a}&endDate={b}"
            "&hydrate=lineups,probablePitcher,venue(location)")
FASTBALLS, BREAKING, OFFSPEED = {"FF", "SI", "FC", "FT", "FA"}, {"SL", "CU", "KC", "ST", "SV", "CS"}, {"CH", "FS", "FO", "SC", "KN", "EP"}
TEXT = ["game_date", "game_type", "stand", "p_throws", "inning_topbot", "events", "description", "pitch_type"]
NUMBERS = ["game_pk", "at_bat_number", "pitch_number", "batter", "pitcher", "inning", "release_speed", "launch_speed", "launch_angle",
           "launch_speed_angle", "hc_x", "hc_y", "estimated_woba_using_speedangle", "bat_speed", "swing_length", "attack_angle", "age_bat"]
SUMS = ["bbe", "barrel", "hard", "air", "pullair", "ev_air", "xw", "sw", "bs", "fast", "sl", "aa", "whiff", "swing", "ffv", "ffn",
        "n_FB", "n_BR", "n_OS", "brl_FB", "brl_BR", "brl_OS"]


def _get(url: str, tries: int = 5) -> requests.Response:
    for k in range(tries):
        try:
            r = requests.get(url, timeout=120)
            r.raise_for_status()
            return r
        except requests.RequestException:
            if k == tries - 1:
                raise
            time.sleep(3 * 2 ** k)
    raise AssertionError("unreachable")


# ── Statcast ────────────────────────────────────────────────────────────────

def fetch_pitches(day: str) -> pd.DataFrame:
    text = _get(SAVANT.format(d=day)).content.decode("utf-8-sig")
    if not text.startswith(('"pitch_type"', "pitch_type")):
        raise RuntimeError(f"Savant did not return a CSV for {day}")
    p = pd.read_csv(io.StringIO(text), low_memory=False)
    if len(p) >= 25000:
        raise RuntimeError(f"Savant result for {day} may be cut off")
    return p.reindex(columns=TEXT + NUMBERS)


@lru_cache(maxsize=1)
def _expected_hr_model():
    import lightgbm as lgb
    raw = gzip.decompress((Path(__file__).parent / "xhr_2021.txt.gz").read_bytes())
    return lgb.Booster(model_str=raw.decode())


def reduce_pitches(p: pd.DataFrame, season: int):
    """Pitches -> (plate appearances, totals per game and hitter, totals per game and pitcher)."""
    p = p.copy()
    for c in NUMBERS:
        p[c] = pd.to_numeric(p[c], errors="coerce")
    p = p[p.game_type == "R"].drop_duplicates(["game_pk", "at_bat_number", "pitch_number"])
    p = p.sort_values(["game_pk", "at_bat_number", "pitch_number"]).reset_index(drop=True)
    hit = p.launch_speed.notna() & p.launch_angle.notna() & p.description.eq("hit_into_play")
    p["bbe"] = hit.astype(int)
    p["barrel"] = (hit & p.launch_speed_angle.eq(6)).astype(int)
    p["hard"] = (hit & p.launch_speed.ge(95)).astype(int)
    p["air"] = (hit & p.launch_angle.between(20, 50)).astype(int)
    spray = np.degrees(np.arctan2(p.hc_x - 125.42, 198.27 - p.hc_y))
    pull = np.where(p.stand.eq("R"), -spray, spray)
    p["pullair"] = (p.air.eq(1) & (pull > 15)).astype(int)
    p["ev_air"] = np.where(p.air.eq(1), p.launch_speed, 0.0)
    p["xw"] = np.where(hit, p.estimated_woba_using_speedangle.fillna(0), 0.0)
    speed = p.bat_speed.where(p.bat_speed > 50)
    p["sw"], p["bs"], p["fast"] = speed.notna().astype(int), speed.fillna(0.0), (speed >= 75).astype(int)
    p["sl"] = np.where(speed.notna(), p.swing_length.fillna(0), 0.0)
    p["aa"] = np.where(speed.notna(), p.attack_angle.fillna(0), 0.0)
    p["whiff"] = p.description.isin(["swinging_strike", "swinging_strike_blocked", "foul_tip"]).astype(int)
    p["swing"] = (p.whiff.eq(1) | p.description.isin(["foul", "hit_into_play"])).astype(int)
    p["ffv"] = np.where(p.pitch_type.isin(["FF", "SI"]), p.release_speed.fillna(0), 0.0)
    p["ffn"] = (p.ffv > 0).astype(int)
    for g, kinds in (("FB", FASTBALLS), ("BR", BREAKING), ("OS", OFFSPEED)):
        p["n_" + g] = p.pitch_type.isin(kinds).astype(int)
        p["brl_" + g] = p["n_" + g] * p.barrel

    keys = ["game_pk", "at_bat_number"]
    last = p.groupby(keys).last()[["batter", "pitcher", "stand", "p_throws", "inning", "inning_topbot", "events", "age_bat"]]
    pa = last.join(p.groupby(keys)[SUMS].sum()).reset_index()
    pa = pa[pa.events.notna() & ~pa.events.eq("truncated_pa")].copy()
    pa["hr"] = pa.events.eq("home_run").astype(int)
    pa["k"] = pa.events.str.startswith("strikeout").astype(int)
    pa["bb"] = pa.events.isin(["walk", "hit_by_pitch"]).astype(int)
    pa["pa"], pa["season"] = 1, season

    p["xhr"] = 0.0
    if hit.any():
        X = pd.DataFrame({"launch_speed": p.launch_speed, "launch_angle": p.launch_angle, "pull": pull}).astype("float32")
        p.loc[hit, "xhr"] = _expected_hr_model().predict(X[hit])
    p["ev105"] = ((p.launch_speed >= 105) & p.launch_angle.between(10, 45)).astype(float)
    p["n"] = 1.0
    totals = [p.groupby(["game_pk", who])[["xhr", "ev105", "n"]].sum().reset_index().assign(season=season) for who in ("batter", "pitcher")]
    return pa, *totals


# ── Schedule ────────────────────────────────────────────────────────────────

def fetch_schedule(start: str, end: str) -> list[dict]:
    """Regular-season games from the MLB Stats API, in two-week requests."""
    out, a, stop = [], dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    while a <= stop:
        b = min(a + dt.timedelta(13), stop)
        for d in _get(SCHEDULE.format(a=a, b=b)).json()["dates"]:
            out += d["games"]
        a = b + dt.timedelta(1)
    return out


def parse_schedule(games: list[dict], season: int):
    """Schedule JSON -> (one row per listing of a game, starting hitters)."""
    G, L = [], []
    for g in games:
        home, away, venue = g["teams"]["home"], g["teams"]["away"], g["venue"]
        resumed = [str(g[k])[:10] for k in ("resumeDate", "resumeGameDate") if g.get(k)]
        G.append(dict(
            game_pk=g["gamePk"], season=season, resumed=int(bool(resumed) or "resumedFrom" in g), end=max(resumed + [g["officialDate"]]),
            date=g["officialDate"], utc=g["gameDate"], state=g["status"]["codedGameState"], phase=g["status"]["abstractGameState"],
            detail=g["status"]["detailedState"], venue_id=venue["id"], elev=venue.get("location", {}).get("elevation"),
            night=int(g["dayNight"] == "night"), dh=int(g["doubleHeader"] != "N"), home_id=home["team"]["id"], away_id=away["team"]["id"],
            prob_home=home.get("probablePitcher", {}).get("id"), prob_away=away.get("probablePitcher", {}).get("id"), has_lineups="lineups" in g))
        for side in ("home", "away"):
            for i, pl in enumerate(g.get("lineups", {}).get(side + "Players", [])):
                L.append(dict(game_pk=g["gamePk"], home=int(side == "home"), slot=i + 1, batter=pl["id"]))
    G = pd.DataFrame(G)
    L = pd.DataFrame(L, columns=["game_pk", "home", "slot", "batter"]).drop_duplicates(["game_pk", "batter"])
    return G, L


# ── State files ─────────────────────────────────────────────────────────────

class State:
    """Season files on disk, optionally mirrored to R2."""

    def __init__(self, folder: Path, remote=None):
        self.folder, self.remote = Path(folder), remote
        self.folder.mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path:
        return self.folder / f"{name}.parquet"

    def has(self, name: str) -> bool:
        return self.path(name).exists() or bool(self.remote and self.remote.pull(name, self.path(name)))

    def load(self, name: str) -> pd.DataFrame:
        if not self.has(name):
            raise FileNotFoundError(f"shadow state {name} is missing")
        return pd.read_parquet(self.path(name))

    def save(self, name: str, frame: pd.DataFrame) -> None:
        tmp = self.path(name).with_suffix(".tmp")
        frame.to_parquet(tmp, index=False)
        os.replace(tmp, self.path(name))
        if self.remote:
            self.remote.push(name, self.path(name))


def update_season(state: State, season: int, through: str, fetch=fetch_pitches, workers: int = 3) -> None:
    """Bring one season's files up to `through` (inclusive). Raises if any day cannot be fetched."""
    first, last = dt.date(season, 3, 15), min(dt.date(season, 10, 6), dt.date.fromisoformat(through))
    if last < first:
        return
    parts = ("pa", "bat", "pit")
    old = None
    if state.has(f"done_{season}"):
        done = dt.date.fromisoformat(str(state.load(f"done_{season}").through[0]))
        if done >= last:
            return
        first = max(first, done - dt.timedelta(RECHECK_DAYS - 1))
        old = [state.load(f"{n}_{season}") for n in parts] if state.has(f"pa_{season}") else None
    days = [str(first + dt.timedelta(i)) for i in range((last - first).days + 1)]

    def one_day(day):       # reduce inside the worker, so a season of raw pitches is never in memory
        p = fetch(day)
        return [f.assign(fetched_day=day) for f in reduce_pitches(p, season)] if len(p) else None

    with ThreadPoolExecutor(workers) as ex:
        reduced = [r for r in ex.map(one_day, days) if r]
    new = [[r[i] for r in reduced] for i in range(len(parts))]
    for i, name in enumerate(parts):
        frames = ([old[i][~old[i].fetched_day.isin(days)]] if old else []) + new[i]
        if frames:
            state.save(f"{name}_{season}", pd.concat(frames, ignore_index=True))
    G, L = parse_schedule(fetch_schedule(f"{season}-03-01", str(last)), season)
    state.save(f"sched_{season}", G)
    state.save(f"lineup_{season}", L)
    state.save(f"done_{season}", pd.DataFrame({"through": [str(last)]}))      # last, so a crash is retried


def load_history(state: State, season: int, before: str):
    """(P, R, daily) from completed games dated before `before`."""
    seasons = [s for s in range(FIRST_SEASON, season + 1) if state.has(f"done_{s}") and state.has(f"pa_{s}")]
    if not set(range(FIRST_SEASON, season)) <= set(seasons):
        raise RuntimeError("shadow state is missing a past season; run the workflow once with bootstrap")
    cat = lambda n: pd.concat([state.load(f"{n}_{s}") for s in seasons], ignore_index=True)
    G, L, P = cat("sched"), cat("lineup"), cat("pa")
    G = G[(G.state == "F") & G.has_lineups]
    span = G.groupby("game_pk").agg(resumed=("resumed", "max"), end=("end", "max"))
    G = G.drop(columns=["resumed", "end"]).drop_duplicates("game_pk").set_index("game_pk")
    G["split_date"], G["hist_date"] = span.resumed > 0, span.end
    G = G[G.hist_date < before].reset_index()

    P = P.merge(G[["game_pk", "date", "hist_date", "venue_id"]], on="game_pk")
    P["home"] = P.inning_topbot.eq("Bot").astype(int)
    first = P.sort_values(["game_pk", "at_bat_number"]).drop_duplicates(["game_pk", "home"])
    starters = first[["game_pk", "home", "pitcher", "p_throws"]].rename(columns={"pitcher": "sp", "p_throws": "sp_hand"})
    P = P.merge(starters[["game_pk", "home", "sp"]], on=["game_pk", "home"])
    P["is_sp"] = P.pitcher.eq(P.sp).astype(int)
    y = P.groupby(["game_pk", "batter"]).agg(hrs=("hr", "sum"), npa=("pa", "sum")).reset_index()
    R = L.merge(G, on="game_pk").merge(y, on=["game_pk", "batter"], how="left").merge(starters, on=["game_pk", "home"], how="left")
    R["y"] = (R.hrs.fillna(0) > 0).astype(int)
    dates = G[["game_pk", "hist_date"]]
    daily = {"batter": cat("bat").merge(dates, on="game_pk"), "pitcher": cat("pit").merge(dates, on="game_pk")}
    return P, R, daily
