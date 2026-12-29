"""
export_season_history.py - season_history.json, the data behind the History tab.

picks_history.json holds the last 60 calendar days, so the tab went blank once
the season was 60 days gone. This file holds every live card of the season.

build_season_history() is pure: it takes the dict that
diagnostics/batter_ab_heatmap.py::build_dataset returns. A pick counts once per
day (doubleheaders are folded) and only if the hitter has an outcome.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

# daily_picks rows up to this date were written after the fact by
# backfill_from_csv.py (raw_data.csv replay). Nobody saw those cards before
# first pitch, so they are not part of the record.
REPLAY_END = "2026-04-15"


def build_season_history(data: dict) -> dict:
    who = {str(b["id"]): b for b in data["batters"]}
    days = defaultdict(list)
    for bid, row in data["cells"].items():
        b = who.get(bid)
        if b is None:
            continue
        for d, c in row.items():
            if not c.get("sel") or d <= REPLAY_END:
                continue
            pick = {
                "id": b["id"], "name": b["name"], "team": b.get("team"),
                "opp": c.get("opp"), "score": c.get("c"), "rank": c.get("rk"),
                "hr": c.get("hr") or 0, "ab": c.get("ab"), "h": c.get("h"),
                "d2": c.get("d2"), "d3": c.get("d3"), "rbi": c.get("rbi"),
            }
            shots = [e for e in c.get("hrs") or [] if e.get("dist")]
            if shots:
                far = max(shots, key=lambda e: e["dist"])
                pick.update(dist=far["dist"], ev=far.get("ev"), off=far.get("pit"))
            days[d].append({k: v for k, v in pick.items() if v is not None})
    return {
        "generated": data.get("generated"),
        "days": [{"date": d, "picks": sorted(days[d], key=lambda p: -(p.get("score") or 0))}
                 for d in sorted(days)],
    }


def write_season_history(out_dir: Path, data: dict) -> Path:
    from export_site_data import atomic_write_json
    out = Path(out_dir) / "season_history.json"
    atomic_write_json(out, build_season_history(data), indent=None)
    return out


if __name__ == "__main__":   # regenerate from the committed export, no DB needed
    site = Path(__file__).parent / "mlb_hr_bet_site" / "data"
    head = json.loads((site / "heatmap.json").read_text(encoding="utf-8"))
    head["cells"] = {}
    for name in head["cells_shards"]:
        head["cells"].update(json.loads((site / name).read_text(encoding="utf-8"))["cells"])
    p = write_season_history(site, head)
    print(f"wrote {p} ({p.stat().st_size:,} bytes)")
