#!/usr/bin/env python3
"""Compare the shadow model with the live score on the filed days. Prints totals only, no names.

    python -m shadow.report [--since 2027-03-25] [--local] [--state DIR]

The measures and the decision rule are fixed in docs/shadow_model_2027.md.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from etl.db import DATA_DIR
from shadow import data


def results(state, seasons):
    """Homers per hitter per finished game. A filed hitter with no row did not bat."""
    G = pd.concat([state.load(f"sched_{s}") for s in seasons])
    P = pd.concat([state.load(f"pa_{s}") for s in seasons])
    finished = set(G[G.state == "F"].game_pk)
    return P.groupby(["game_pk", "batter"]).hr.sum().reset_index(), finished & set(P.game_pk)


def day_auc(y, score):
    """(correctly ordered pairs, pairs) for one day."""
    r, n1 = pd.Series(score).rank().values, y.sum()
    return r[y == 1].sum() - n1 * (n1 + 1) / 2, n1 * (len(y) - n1)


def ratio_ci(num, den, rng, n=4000):
    """Pooled ratio with a 95% interval from resampling whole days."""
    num, den = np.atleast_2d(num), np.atleast_2d(den)
    w = rng.multinomial(num.shape[1], np.ones(num.shape[1]) / num.shape[1], n)
    value = lambda a, b: (a / np.where(b > 0, b, np.nan)) @ np.array([1, -1][: len(num)])
    boot = value(w @ num.T, w @ den.T)
    return value(num.sum(1)[None], den.sum(1)[None])[0], *np.nanpercentile(boot, [2.5, 97.5])


def compare(log, hr, finished):
    log = log.merge(hr, on=["game_pk", "batter"], how="left")
    log["batted"], log["y"] = log.hr.notna(), (log.hr.fillna(0) > 0).astype(int)
    both = log[log.batted & log.p.notna() & log.live_score.notna()]
    auc, cards = [], []
    for _, d in both.groupby("date"):
        if 0 < d.y.sum() < len(d):
            auc.append([*day_auc(d.y.values, d.p.values), *day_auc(d.y.values, d.live_score.values)])
    for _, d in log.groupby("date"):
        d = d[d.game_pk.isin(finished)]
        s, l = d[d.card_rank > 0], d[d.live_selected == 1]
        if len(s) and len(l):          # only days both filed a card
            cards.append([s.y.sum(), len(s), l.y.sum(), len(l)])
    rng, out = np.random.default_rng(1), {}
    for name, rows in (("daily ranking", auc), ("card hit rate", cards)):
        if rows:
            a = np.array(rows, float).T
            out[name] = dict(days=a.shape[1], shadow=a[0].sum() / a[1].sum(), live=a[2].sum() / a[3].sum(),
                             diff=ratio_ci(a[[0, 2]], a[[1, 3]], rng))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Shadow model against the live score")
    ap.add_argument("--since", default="2027-01-01")
    ap.add_argument("--local", action="store_true", help="read local files only")
    ap.add_argument("--state", default=str(DATA_DIR / "shadow"))
    a = ap.parse_args(argv)
    if a.local:
        remote = None
        names = [f"log/{p.stem}" for p in (Path(a.state) / "log").glob("*.parquet")]
    else:
        from shadow.remote import R2
        remote = R2()
        names = remote.names("log")
    state = data.State(Path(a.state), remote)
    names = sorted(n for n in names if n[4:] >= a.since)
    if not names:
        print("[shadow] no filed days yet")
        return 0
    log = pd.concat([state.load(n) for n in names], ignore_index=True)
    hr, finished = results(state, sorted({int(n[4:8]) for n in names}))
    print(f"{len(names)} days filed, {names[0][4:]} to {names[-1][4:]}")
    for name, r in compare(log[log.game_pk.isin(finished)], hr, finished).items():
        d, lo, hi = r["diff"]
        print(f"{name:14} {r['days']:4d} days  shadow {r['shadow']:.4f}  live {r['live']:.4f}  difference {d:+.4f} [{lo:+.4f}, {hi:+.4f}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
