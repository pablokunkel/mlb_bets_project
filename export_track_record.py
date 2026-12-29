"""
export_track_record.py - track_record.json, the numbers behind the Performance tab.

performance.json's "overall" block counts every selected daily_picks row in the
DB: the 2025 training backfill, the raw_data.csv replay and the live 2026 cards
together. This file counts live 2026 cards only, and puts each number next to
the same number for every hitter on the board.

build_track_record() is pure: it takes the dict that
diagnostics/batter_ab_heatmap.py::build_dataset returns. The unit is one hitter
on one day (doubleheaders are folded) with a board rank and an outcome.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

# daily_picks rows up to this date were written after the fact by
# backfill_from_csv.py (raw_data.csv replay). They hit 36% against 20% for the
# live cards, so mixing them in flatters the record.
REPLAY_END = "2026-04-15"

RANK_BANDS = [(1, 3), (4, 8), (9, 20), (21, 50), (51, 100), (101, 200), (201, None)]
FACTORS = [("score", "Overall score"), ("pw", "Power"), ("mu", "Matchup"), ("fm", "Form"),
           ("pk", "Park"), ("wx", "Weather"), ("ln", "Lineup spot")]


def _tally(rows) -> list[int]:
    """[hitter-days, of which with a homer]"""
    rows = list(rows)
    return [len(rows), sum(1 for r in rows if r["hr"])]


def _ends(rows, value) -> dict | None:
    """Homer tally in the bottom and top fifth of one factor. Ties are kept
    together (a factor can give hundreds of hitters the same score), so a
    "fifth" can hold more than 20% of the rows."""
    vals = sorted(v for v in map(value, rows) if v is not None)
    if len(vals) < 500:
        return None
    lo, hi = vals[len(vals) // 5 - 1], vals[-(len(vals) // 5)]
    if lo >= hi:
        return None
    return {"n": len(vals),
            "low": _tally(r for r in rows if value(r) is not None and value(r) <= lo),
            "high": _tally(r for r in rows if value(r) is not None and value(r) >= hi)}


def build_track_record(data: dict) -> dict:
    who = {str(b["id"]): b for b in data["batters"]}
    rows = []
    for bid, row in data["cells"].items():
        for d, c in row.items():
            if d <= REPLAY_END or c.get("rk") is None or c.get("ab") is None:
                continue
            rows.append({"d": d, "id": bid, "hr": (c.get("hr") or 0) > 0, "rk": c["rk"],
                         "sel": bool(c.get("sel")), "score": c.get("c"), **(c.get("f") or {})})
    picks = [r for r in rows if r["sel"]]

    by_month = defaultdict(list)
    for r in rows:
        by_month[r["d"][:7]].append(r)
    months = [{"month": m, "picks": _tally(r for r in v if r["sel"]), "board": _tally(v)}
              for m, v in sorted(by_month.items()) if any(r["sel"] for r in v)]

    by_hitter = defaultdict(list)
    for r in picks:
        by_hitter[r["id"]].append(r)
    hitters = [{"id": who[b]["id"], "name": who[b]["name"], "team": who[b].get("team"), "picks": _tally(v)}
               for b, v in by_hitter.items() if b in who]
    hitters.sort(key=lambda h: (-h["picks"][0], -h["picks"][1], h["name"]))

    factors = []
    for key, label in FACTORS:
        ends = _ends(rows, lambda r, k=key: r.get(k))
        if ends:
            factors.append({"key": key, "label": label, **ends})
    dates = sorted({r["d"] for r in picks})
    return {
        "generated": data.get("generated"),
        "from": dates[0] if dates else None, "through": dates[-1] if dates else None,
        "days": len(dates), "picks": _tally(picks), "board": _tally(rows),
        "months": months,
        "ranks": [{"lo": lo, "hi": hi, "tally": _tally(r for r in rows if r["rk"] >= lo and (hi is None or r["rk"] <= hi))}
                  for lo, hi in RANK_BANDS],
        "factors": factors, "hitters": hitters[:8],
    }


def export_track_record(out_dir: Path) -> Path:
    """Build from the heatmap files export_heatmap() has just written."""
    from export_site_data import atomic_write_json
    out_dir = Path(out_dir)
    data = json.loads((out_dir / "heatmap.json").read_text(encoding="utf-8"))
    data["cells"] = {}
    for name in data["cells_shards"]:
        data["cells"].update(json.loads((out_dir / name).read_text(encoding="utf-8"))["cells"])
    out = out_dir / "track_record.json"
    atomic_write_json(out, build_track_record(data))
    return out


if __name__ == "__main__":   # regenerate from the committed export, no DB needed
    print("wrote", export_track_record(Path(__file__).parent / "mlb_hr_bet_site" / "data"))
