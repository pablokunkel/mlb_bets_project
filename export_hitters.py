"""
export_hitters.py - compact season file for the Hitters tab.

heatmap.json + heatmap_cells_<i>.json carry every raw model input for every
batter-game (about 29 MB) and the old Hitters tab downloaded all of it on
open. This writes hitters.json: one short array per batter-game with only what
the tab draws. The full inputs for a single game are still one click away; the
tab then fetches just the shard that holds that batter ("sh").

build_hitters() is pure: it takes the dict that
diagnostics/batter_ab_heatmap.py::build_dataset returns.
"""
from __future__ import annotations

import json
from pathlib import Path

# daily_picks rows up to this date were written after the fact by
# backfill_from_csv.py (raw_data.csv replay), so "selected" there is not a pick
# anyone saw before first pitch. The tab must not count them as picks.
REPLAY_END = "2026-04-15"

# Column order of each game array. The front end reads this from the file, so
# adding a column here does not break it.
GAME_COLS = ["d", "ab", "h", "hr", "xb", "rbi", "c", "rk", "sel", "opp",
             "pw", "mu", "pk", "fm", "wx", "ln"]
HR_COLS = ["d", "inn", "pit", "ev", "la", "dist", "ven"]


class _Names:
    """Intern repeated strings so each game stores a small integer."""

    def __init__(self):
        self.items: list[str] = []
        self._ix: dict[str, int] = {}

    def add(self, s):
        if not s:
            return None
        if s not in self._ix:
            self._ix[s] = len(self.items)
            self.items.append(s)
        return self._ix[s]


def _whole(v):
    return None if v is None else int(round(v))


def build_hitters(data: dict, shard_of: dict | None = None) -> dict:
    dates = data["dates"]
    dix = {d: i for i, d in enumerate(dates)}
    people, parks = _Names(), _Names()
    shard_of = shard_of or {}
    batters = []
    for b in data["batters"]:
        bid = str(b["id"])
        games, homers = [], []
        for d, c in sorted((data["cells"].get(bid) or {}).items()):
            f = c.get("f") or {}
            # xb: best extra-base hit short of a homer (3 = triple, 2 = double)
            xb = 3 if c.get("d3") else 2 if c.get("d2") else 0
            games.append([
                dix[d], c.get("ab"), c.get("h"), c.get("hr") or 0, xb, c.get("rbi"),
                c.get("c"), c.get("rk"),
                1 if c.get("sel") and d > REPLAY_END else 0,
                people.add(c.get("opp")),
                *(_whole(f.get(k)) for k in ("pw", "mu", "pk", "fm", "wx", "ln")),
            ])
            for e in c.get("hrs") or []:
                homers.append([dix[d], e.get("inn"), people.add(e.get("pit")),
                               e.get("ev"), e.get("la"), e.get("dist"),
                               parks.add(e.get("ven") or c.get("ven"))])
        batters.append({
            "id": b["id"], "name": b["name"], "team": b.get("team"),
            "bats": b.get("bats"), "season": b.get("season"),
            "sh": shard_of.get(bid), "games": games, "homers": homers,
        })
    return {
        "generated": data.get("generated"), "through": data.get("through"),
        "replayEnd": REPLAY_END, "dates": dates,
        "gameCols": GAME_COLS, "hrCols": HR_COLS,
        "people": people.items, "parks": parks.items, "batters": batters,
    }


def write_hitters(out_dir: Path, data: dict) -> Path:
    """Write hitters.json next to the heatmap shards (call after they exist)."""
    from export_site_data import HEATMAP_SHARD_PREFIX
    shard_of = {}
    for p in sorted(out_dir.glob(f"{HEATMAP_SHARD_PREFIX}*.json")):
        ix = int(p.stem[len(HEATMAP_SHARD_PREFIX):])
        for bid in json.loads(p.read_text(encoding="utf-8"))["cells"]:
            shard_of[bid] = ix
    out = out_dir / "hitters.json"
    # Minified on purpose: indent=0 puts every array item on its own line,
    # which doubles this file.
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(build_hitters(data, shard_of), separators=(",", ":"),
                              ensure_ascii=False, allow_nan=False), encoding="utf-8")
    tmp.replace(out)
    return out


def load_heatmap(out_dir: Path) -> dict:
    """Rebuild build_dataset()'s dict from the exported heatmap files."""
    head = json.loads((out_dir / "heatmap.json").read_text(encoding="utf-8"))
    head["cells"] = {}
    for name in head.pop("cells_shards"):
        head["cells"].update(json.loads((out_dir / name).read_text(encoding="utf-8"))["cells"])
    return head


if __name__ == "__main__":   # regenerate from the committed export, no DB needed
    site = Path(__file__).parent / "mlb_hr_bet_site" / "data"
    p = write_hitters(site, load_heatmap(site))
    print(f"wrote {p} ({p.stat().st_size:,} bytes)")
