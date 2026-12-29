"""Build the data files behind the site's Explore tab.

One row per regular-season plate appearance, 2015 onward, packed into one
gzipped file per season so the browser can load a season in about 2 MB and
filter it in memory. No database is involved: rows come from Baseball Savant
and game details from the MLB Stats API, so any season can be rebuilt alone.

    python build_explorer_data.py --season 2027        # one season
    python build_explorer_data.py --all                # 2015 to this year
    python build_explorer_data.py --players-only       # just the name index

Output (mlb_hr_bet_site/data/explore/):
    pa_<season>.bin.gz   header JSON + one packed column after another
    index.json           seasons, code lists and the player name index

File layout after gunzip: uint32 (little endian) header length, header JSON
padded with spaces to a multiple of 4, then the columns in COLUMNS order. The
reader is mlb_hr_bet_site/tabs/explore.js; change both together and bump
FORMAT.
"""
import argparse
import datetime as dt
import gzip
import io
import json
import os
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import requests

FORMAT = 1
FIRST_SEASON = 2015          # first Statcast season
OUT = Path(__file__).parent / "mlb_hr_bet_site" / "data" / "explore"
SAVANT = "https://baseballsavant.mlb.com/statcast_search/csv"
MLB = "https://statsapi.mlb.com/api/v1"
SAVANT_ROW_CAP = 25000       # Savant silently cuts a download at this size
CHUNK_DAYS = 14              # about 15,000 plate appearances

# Order matters: the position in the list is the code stored in the file.
EVENTS = ["single", "double", "triple", "home_run", "walk", "intent_walk", "hit_by_pitch",
          "strikeout", "strikeout_double_play", "field_out", "grounded_into_double_play",
          "double_play", "triple_play", "field_error", "fielders_choice", "fielders_choice_out",
          "force_out", "sac_fly", "sac_fly_double_play", "sac_bunt", "sac_bunt_double_play",
          "catcher_interf"]
PITCHES = ["", "FF", "SI", "FC", "SL", "ST", "SV", "CU", "KC", "CS", "CH", "FS", "FO", "SC",
           "KN", "EP", "FA", "FT", "PO", "IN", "AB", "UN"]
COLUMNS = [("batter", "<u2"), ("pitcher", "<u2"), ("ev", "<u2"), ("dist", "<u2"),
           ("event", "u1"), ("flags", "u1"), ("inning", "u1"), ("count", "u1"),
           ("pitch", "u1"), ("velo", "u1"), ("angle", "i1"), ("spray", "i1"),
           ("bat", "u1"), ("runs", "u1"), ("seen", "u1")]
NO_ANGLE = -128              # angle / spray when the ball was not tracked


def get(url, params, tries=5):
    for k in range(tries):
        try:
            r = requests.get(url, params=params, timeout=180)
            r.raise_for_status()
            return r
        except requests.RequestException:
            if k == tries - 1:
                raise
            time.sleep(3 * 2 ** k)


def fetch_games(season):
    """Finished regular-season games: {game_pk: details}."""
    js = get(f"{MLB}/schedule", {"sportId": 1, "season": season, "gameType": "R",
                                 "hydrate": "weather"}).json()
    out = {}
    for day in js.get("dates", []):
        for g in day["games"]:
            if g["status"]["codedGameState"] != "F":
                continue
            temp = str(g.get("weather", {}).get("temp", ""))
            out[g["gamePk"]] = {
                "date": g["officialDate"], "venue": [g["venue"]["id"], g["venue"]["name"]],
                "night": int(g.get("dayNight") == "night"),
                "temp": int(temp) if temp.isdigit() else None,
                "hs": g["teams"]["home"].get("score"), "as": g["teams"]["away"].get("score")}
    return out


def fetch_pas(first, last):
    """Last pitch of every plate appearance between two dates."""
    want = "|".join(e.replace("_", "\\.\\.") for e in EVENTS) + "|"

    def chunk(a):
        b = min(a + dt.timedelta(days=CHUNK_DAYS - 1), last)
        r = get(SAVANT, {"all": "true", "type": "details", "hfGT": "R|", "hfAB": want,
                         "game_date_gt": str(a), "game_date_lt": str(b)})
        text = r.content.decode("utf-8-sig")
        if not text.lstrip('"').startswith("pitch_type"):
            raise RuntimeError(f"Savant did not return a CSV for {a} to {b}: {text[:80]!r}")
        x = pd.read_csv(io.StringIO(text), low_memory=False)
        if len(x) >= SAVANT_ROW_CAP:
            raise RuntimeError(f"Savant cut off {a} to {b}; lower CHUNK_DAYS")
        print(f"  {a} to {b}: {len(x):,}", flush=True)
        return x

    starts = [first + dt.timedelta(days=i) for i in range(0, (last - first).days + 1, CHUNK_DAYS)]
    with ThreadPoolExecutor(3) as ex:      # three at a time is as hard as we lean on Savant
        frames = [x for x in ex.map(chunk, starts) if len(x)]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def pack(season, p, games):
    """Season frame + game details -> bytes of the gzipped file."""
    p = p[p.events.isin(EVENTS) & p.game_pk.isin(games)].copy()
    p["date"] = p.game_pk.map(lambda k: games[k]["date"])
    p = (p.drop_duplicates(["game_pk", "at_bat_number"])
          .sort_values(["date", "game_pk", "at_bat_number"]).reset_index(drop=True))

    venues, rows = [], []
    for pk, g in p.groupby("game_pk", sort=False):
        d = games[pk]
        if d["venue"] not in venues:
            venues.append(d["venue"])
        rows.append([int(pk), d["date"], g.home_team.iloc[0], g.away_team.iloc[0],
                     venues.index(d["venue"]), d["night"], d["temp"], d["hs"], d["as"], len(g)])

    players = sorted(set(p.batter.astype(int)) | set(p.pitcher.astype(int)))
    where = {pid: i for i, pid in enumerate(players)}
    num = lambda c: pd.to_numeric(p[c], errors="coerce")
    clip = lambda s, hi: s.round().clip(0, hi).fillna(0)
    ev, la = num("launch_speed"), num("launch_angle")
    tracked = ev.notna() & la.notna() & p.type.eq("X")
    # Degrees from straightaway center, left field negative.
    spray = np.degrees(np.arctan2(num("hc_x") - 125.42, 198.27 - num("hc_y")))
    pitch = p.pitch_type.fillna("")
    unknown = set(pitch) - set(PITCHES)
    if unknown:
        print(f"  WARNING: unlisted pitch types stored as blank: {sorted(unknown)}")
    cols = {
        "batter": p.batter.astype(int).map(where), "pitcher": p.pitcher.astype(int).map(where),
        "ev": (ev * 10).where(tracked).round().fillna(0),
        "dist": clip(num("hit_distance_sc").where(p.type.eq("X")), 600),
        "event": p.events.map(EVENTS.index),
        "flags": (p.stand.eq("L") * 1 + p.p_throws.eq("L") * 2 + p.inning_topbot.eq("Bot") * 4
                  + num("outs_when_up").fillna(0).astype(int) * 8 + p.on_1b.notna() * 32
                  + p.on_2b.notna() * 64 + p.on_3b.notna() * 128),
        "inning": clip(num("inning"), 255),
        # strikes in bits 0-1, balls in bits 2-4, Statcast's barrel flag in bit 5
        "count": (num("strikes").fillna(0) + num("balls").fillna(0) * 4
                  + (tracked & num("launch_speed_angle").eq(6)) * 32),
        "pitch": pitch.map(lambda t: PITCHES.index(t) if t in PITCHES else 0),
        "velo": clip(num("release_speed"), 255),
        "angle": la.where(tracked).round().clip(-90, 90).fillna(NO_ANGLE),
        "spray": spray.where(p.type.eq("X")).round().clip(-90, 90).fillna(NO_ANGLE),
        "bat": clip(num("bat_speed"), 255),
        "runs": clip(num("post_bat_score") - num("bat_score"), 4),
        "seen": clip(num("pitch_number"), 255),
    }
    head = json.dumps({"format": FORMAT, "season": season, "n": len(p), "players": players,
                       "venues": venues, "games": rows,
                       "columns": [[c, t.lstrip("<")] for c, t in COLUMNS]},
                      separators=(",", ":"), ensure_ascii=False).encode()
    head += b" " * (-len(head) % 4)
    raw = struct.pack("<I", len(head)) + head
    for c, t in COLUMNS:
        raw += np.asarray(cols[c]).astype(t).tobytes()
    return gzip.compress(raw, 9, mtime=0), len(p), len(rows)


def unpack(blob):
    """Inverse of pack(): (header, {column: array}). Used by the index and the tests."""
    raw = gzip.decompress(blob)
    n = struct.unpack("<I", raw[:4])[0]
    head, at, cols = json.loads(raw[4:4 + n]), 4 + n, {}
    for c, t in head["columns"]:
        a = np.frombuffer(raw, np.dtype("<" + t if t == "u2" else t), head["n"], at)
        cols[c], at = a, at + a.nbytes
    return head, cols


def notable_pairs(out, keep=40):
    """Hitter-pitcher pairs with the most home runs, and those who met most often."""
    pa, hr = {}, {}
    for f in sorted(out.glob("pa_*.bin.gz")):
        head, c = unpack(f.read_bytes())
        ids = np.array(head["players"], dtype=np.int64)
        key = ids[c["batter"]] * 10_000_000 + ids[c["pitcher"]]
        for d, k in ((pa, key), (hr, key[c["event"] == EVENTS.index("home_run")])):
            for a, n in zip(*np.unique(k, return_counts=True)):
                d[int(a)] = d.get(int(a), 0) + int(n)
    row = lambda k: [k // 10_000_000, k % 10_000_000, pa[k], hr.get(k, 0)]
    return {"hr": [row(k) for k in sorted(hr, key=lambda k: (-hr[k], pa[k], k))[:keep]],
            "pa": [row(k) for k in sorted(pa, key=lambda k: (-pa[k], k))[:keep]]}


def write(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def build_index(out):
    """index.json: which seasons exist, code lists, and everyone's name."""
    seasons, who = [], {}
    for f in sorted(out.glob("pa_*.bin.gz")):
        head, c = unpack(f.read_bytes())
        s, ids = head["season"], head["players"]
        n = len(ids)
        seasons.append({"season": s, "pa": head["n"], "bytes": f.stat().st_size,
                        "through": max(g[1] for g in head["games"])})
        pa, bf = np.bincount(c["batter"], minlength=n), np.bincount(c["pitcher"], minlength=n)
        is_hr = c["event"] == EVENTS.index("home_run")
        hr = np.bincount(c["batter"][is_hr], minlength=n)
        hra = np.bincount(c["pitcher"][is_hr], minlength=n)
        # Last team seen, batting and pitching side alike.
        g = np.repeat(np.arange(len(head["games"])), [x[9] for x in head["games"]])
        bot, team = (c["flags"] & 4) > 0, {}
        for i, (gi, b, q, h) in enumerate(zip(g, c["batter"], c["pitcher"], bot)):
            team[b] = head["games"][gi][2 if h else 3]
            team[q] = head["games"][gi][3 if h else 2]
        for i, pid in enumerate(ids):
            w = who.setdefault(pid, {"first": s, "pa": 0, "bf": 0, "hr": 0, "hra": 0})
            w.update(last=s, team=team[i])
            for k, v in (("pa", pa), ("bf", bf), ("hr", hr), ("hra", hra)):
                w[k] += int(v[i])
    ids, bio = sorted(who), {}
    for i in range(0, len(ids), 200):
        js = get(f"{MLB}/people", {"personIds": ",".join(map(str, ids[i:i + 200])),
                 "fields": "people,id,fullName,batSide,pitchHand,code,primaryPosition,abbreviation"}).json()
        bio.update({q["id"]: q for q in js["people"]})
    rows = []
    for pid in ids:
        q, w = bio.get(pid, {}), who[pid]
        rows.append([pid, q.get("fullName", f"Player {pid}"), q.get("batSide", {}).get("code", ""),
                     q.get("pitchHand", {}).get("code", ""),
                     q.get("primaryPosition", {}).get("abbreviation", ""),
                     w["team"], w["first"], w["last"], w["pa"], w["hr"], w["bf"], w["hra"]])
    write(out / "index.json", json.dumps(
        {"format": FORMAT, "built": str(dt.date.today()), "seasons": seasons, "events": EVENTS,
         "pitches": PITCHES,
         "player_columns": ["id", "name", "bats", "throws", "pos", "team", "first", "last",
                            "pa", "hr", "bf", "hra"],
         "pairs": notable_pairs(out), "players": rows}, separators=(",", ":"), ensure_ascii=False).encode())
    print(f"index.json: {len(rows):,} players, {len(seasons)} seasons")


def main():
    ap = argparse.ArgumentParser(description="Build the Explore tab's data files")
    ap.add_argument("--season", type=int, action="append", help="season to build (repeatable)")
    ap.add_argument("--all", action="store_true", help="every season from 2015")
    ap.add_argument("--players-only", action="store_true", help="only rebuild index.json")
    ap.add_argument("--no-index", action="store_true", help="skip index.json (parallel builds)")
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args()
    today = dt.date.today()
    seasons = list(range(FIRST_SEASON, today.year + 1)) if a.all else (a.season or [])
    if not seasons and not a.players_only:
        ap.error("give --season, --all or --players-only")
    a.out.mkdir(parents=True, exist_ok=True)
    for s in seasons:
        games = fetch_games(s)
        if not games:
            print(f"{s}: no finished games yet, skipped")
            continue
        days = [dt.date.fromisoformat(g["date"]) for g in games.values()]
        # Two spare days: a suspended game's later pitches carry the later date.
        print(f"{s}: {len(games):,} games", flush=True)
        p = fetch_pas(min(days), max(days) + dt.timedelta(days=2))
        blob, n, ng = pack(s, p, games)
        if ng < 0.98 * len(games):
            raise RuntimeError(f"{s}: Savant had {ng} of {len(games)} games; file not written")
        write(a.out / f"pa_{s}.bin.gz", blob)
        print(f"{s}: {n:,} plate appearances, {ng:,} games, {len(blob) / 1e6:.2f} MB")
    if not a.no_index:
        build_index(a.out)


if __name__ == "__main__":
    sys.exit(main())
