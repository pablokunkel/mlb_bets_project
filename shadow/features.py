"""Pre-game features for the shadow model.

A port of the December 2026 research code (independent_hr_study/code/features.py and
model-tuning/code/extras.py), kept numerically identical for the columns the model uses.

Rules that make it leak-safe:
  * every history lookup uses games strictly before the row's date;
  * league averages, and the memory length and shrinkage of each rate, come only from
    seasons before the season being scored.

Inputs
  P      plate appearances (shadow.data.season_pa joined to its game)
  R      one row per starting hitter per game, today's slate included
  daily  pitch totals per game and player (shadow.data.pitch_totals)
"""
from __future__ import annotations

import numpy as np
import pandas as pd

EPOCH = pd.Timestamp("2021-01-01")
FIRST_ROW_SEASON = 2022          # 2021 is history only
HALF_LIVES = (30, 60, 150, 365, 1500)      # days
K = (20, 60, 150, 400, 1000)               # prior strength, in units of the denominator
KP = K + (2500,)
K_EV = (5, 20, 60, 150)
K_SWING = (3, 10, 40, 120)

# name: (numerator, denominator, prior strengths tried, use log)
BATTER_RATES = {
    "barrel_pa": ("barrel", "pa", K, True), "barrel_bbe": ("barrel", "bbe", K, True),
    "hard": ("hard", "bbe", K, False), "xwcon": ("xw", "bbe", K, False), "air": ("air", "bbe", K, False),
    "pullair_pa": ("pullair", "pa", K, True), "ev_air": ("ev_air", "air", K_EV, False),
    "k": ("k", "pa", K, False), "bb": ("bb", "pa", K, False), "whiff": ("whiff", "swing", K, False),
}
PITCHER_RATES = {
    "barrel_pa": ("barrel", "pa", KP, True), "air": ("air", "bbe", K, False), "hard": ("hard", "bbe", K, False),
    "xwcon": ("xw", "bbe", KP, False), "k": ("k", "pa", K, False), "bb": ("bb", "pa", K, False),
    "ffv": ("ffv", "ffn", (10, 50), False), "whiff": ("whiff", "swing", K, False),
}
BAT_TRACKING = {
    "batspeed": ("bs", "sw", K_SWING, False), "fast": ("fast", "sw", K_SWING, False),
    "swlen": ("sl", "sw", K_SWING, False), "attack": ("aa", "sw", K_SWING, False),
}


def day_number(dates) -> np.ndarray:
    return (pd.to_datetime(dates) - EPOCH).dt.days.values


def _decayed_sums(src, keys, cols, half_life, rows, row_keys):
    """Decayed sums of `cols` over `src` rows dated before each row, aligned to `rows`."""
    a = src.groupby(keys + ["d"], observed=True)[cols].sum().reset_index().sort_values(keys + ["d"])
    w = np.power(2.0, a.d.values / half_life) if half_life else np.ones(len(a))
    cum = a[cols].mul(w, axis=0).groupby([a[k] for k in keys]).cumsum()
    m = pd.concat([a[keys + ["d"]], cum], axis=1).sort_values("d")
    q = rows[row_keys + ["d"]].copy()
    q.columns = keys + ["d"]
    q["i"] = np.arange(len(q))
    for k in keys + ["d"]:
        q[k] = q[k].astype(m[k].dtype)
    o = pd.merge_asof(q.sort_values("d"), m, on="d", by=keys, allow_exact_matches=False).sort_values("i")
    decay = np.power(2.0, -o.d.values / half_life) if half_life else 1.0
    return {c: np.nan_to_num(o[c].values) * decay for c in cols}


def _window_sums(src, keys, cols, days, rows, row_keys):
    """Plain sums over the `days` days before each row."""
    a = src.groupby(keys + ["d"])[cols].sum().reset_index().sort_values(keys + ["d"])
    m = pd.concat([a[keys + ["d"]], a.groupby(keys)[cols].cumsum()], axis=1).sort_values("d")
    ends = []
    for off in (0, days):
        q = rows[row_keys].copy()
        q.columns = keys
        q["d"] = rows.d - off
        q["i"] = np.arange(len(q))
        for k in keys + ["d"]:
            q[k] = q[k].astype(m[k].dtype)
        o = pd.merge_asof(q.sort_values("d"), m, on="d", by=keys, allow_exact_matches=False).sort_values("i")
        ends.append(o[cols].fillna(0).values)
    return {c: (ends[0] - ends[1])[:, j] for j, c in enumerate(cols)}


def _one_variable_loss(x, y):
    """Training log loss of a logistic on one standardised feature; used to pick settings."""
    s = x.std()
    if not s > 0:
        return 1.0
    x = (x - x.mean()) / s
    b = np.array([np.log(y.mean() / (1 - y.mean())), 0.0])
    for _ in range(5):
        p = 1 / (1 + np.exp(-(b[0] + b[1] * x)))
        w = p * (1 - p)
        g = np.array([(y - p).sum(), ((y - p) * x).sum()])
        h = np.array([[w.sum(), (w * x).sum()], [(w * x).sum(), (w * x * x).sum()]])
        b = b + np.linalg.solve(h, g)
    p = 1 / (1 + np.exp(-(b[0] + b[1] * x)))
    return -(y * np.log(p) + (1 - y) * np.log(1 - p)).mean()


def build(P: pd.DataFrame, R: pd.DataFrame, daily: dict[str, pd.DataFrame], season: int):
    """Return (R, F): the rows kept, and the model's feature table aligned to them."""
    P = P[P.season <= season].copy()
    R = R[(R.season <= season) & (R.season >= FIRST_ROW_SEASON) & ~R.split_date & R.sp.notna()].reset_index(drop=True)
    P["d"], R["d"] = day_number(P.hist_date), day_number(R.date)
    train = (R.season < season).values
    y_train = R.y.values[train].astype(float)
    P["same"] = P.stand.eq(P.p_throws).astype(int)

    # The side each hitter bats from against this starter's hand.
    side = (P.groupby(["batter", "p_throws", "stand"]).size().reset_index(name="n").sort_values("n")
            .drop_duplicates(["batter", "p_throws"], keep="last"))
    R = R.merge(side.rename(columns={"p_throws": "sp_hand"})[["batter", "sp_hand", "stand"]], on=["batter", "sp_hand"], how="left")
    usual_side = P.groupby("batter").stand.agg(lambda s: s.mode()[0])
    R["stand"] = R.stand.fillna(R.batter.map(usual_side)).fillna("R")

    R["fld_id"] = np.where(R.home.eq(1), R.away_id, R.home_id)
    teams = P[["game_pk"]].merge(R.drop_duplicates("game_pk")[["game_pk", "home_id", "away_id"]], on="game_pk", how="left")
    P["fld_id"] = np.where(P.home.eq(1), teams.away_id, teams.home_id)
    past = P[P.season < season]
    F = pd.DataFrame(index=R.index)

    def rates(league, key, row_key, specs, prefix):
        cols = sorted({c for v in specs.values() for c in v[:2]})
        sums = {h: _decayed_sums(P, [key], cols, h, R, [row_key]) for h in HALF_LIVES}
        for name, (num, den, strengths, use_log) in specs.items():
            mean = league[num].sum() / max(league[den].sum(), 1)
            best = None
            for h in HALF_LIVES:
                for k in strengths:
                    x = (sums[h][num] + k * mean) / (sums[h][den] + k)
                    x = np.log(np.clip(x, 1e-5, None)) if use_log else x
                    loss = _one_variable_loss(x[train], y_train)
                    if best is None or loss < best[0]:
                        best = (loss, x)
            F[prefix + name] = best[1]

    rates(past, "batter", "batter", {"hr": ("hr", "pa", K, True)}, "b_")
    rates(past, "batter", "batter", BATTER_RATES, "b_")
    rates(past, "pitcher", "sp", {"hr": ("hr", "pa", KP, True)}, "p_")
    rates(past, "pitcher", "sp", PITCHER_RATES, "p_")
    rates(past[past.sw > 0], "batter", "batter", BAT_TRACKING, "bt_")
    F["bt_known"] = (_decayed_sums(P, ["batter"], ["sw"], None, R, ["batter"])["sw"] >= 50).astype(int)

    # Handedness.
    F["same_hand"] = R.stand.eq(R.sp_hand).astype(int)
    F["bat_L"] = R.stand.eq("L").astype(int)
    R["same"] = F.same_hand
    barrel = past.barrel.mean()
    by_same = past.groupby("same").barrel.sum() / past.groupby("same").pa.sum()
    for who, key, row_key in (("b", "batter", "batter"), ("p", "pitcher", "sp")):
        s = _decayed_sums(P, [key, "same"], ["barrel", "pa"], 1500, R, [row_key, "same"])
        a = _decayed_sums(P, [key], ["barrel", "pa"], 1500, R, [row_key])
        base = (a["barrel"] + 150 * barrel) / (a["pa"] + 150)
        rel = R.same.map(by_same / barrel).values
        F[f"split_{who}"] = np.log((s["barrel"] + 300 * base * rel) / (s["pa"] + 300) / (base * rel))

    # League home run level over the last month or so.
    league = P.groupby("d")[["hr", "pa"]].sum().reset_index()
    w = 2.0 ** (league.d.values / 30)
    hr, pa = np.r_[0, np.cumsum(league.hr * w)], np.r_[0, np.cumsum(league.pa * w)]
    i = np.searchsorted(league.d.values, R.d.values)
    prior = 5000 * 2.0 ** (R.d.values / 30)
    F["lg_hr"] = np.log((hr[i] + prior * past.hr.mean()) / (pa[i] + prior))

    # Usual lineup spot: median of his last ten starts. The posted spot is not used, because
    # the model was tested on what the morning run knows.
    F["home"] = R.home
    order = R[["batter", "date", "slot"]].assign(o=np.arange(len(R))).sort_values(["batter", "date", "o"])
    order["usual"] = order.groupby("batter").slot.transform(lambda s: s.shift(1).rolling(10, min_periods=1).median())
    usual = order.sort_values("o").usual.fillna(8).round().values
    R["usual_slot"] = usual.astype(int)
    for s in range(2, 10):
        F[f"slot{s}"] = (usual == s).astype(int)

    # Starter depth and the opposing bullpen.
    sp = P[P.is_sp.eq(1)].groupby(["pitcher", "game_pk", "d"]).pa.sum().reset_index()
    sp["gs"] = 1
    q = _decayed_sums(sp, ["pitcher"], ["pa", "gs"], 60, R, ["sp"])
    F["sp_bf"] = (q["pa"] + 3 * 22) / (q["gs"] + 3)
    pen = P[P.is_sp.eq(0)]
    q = _decayed_sums(pen, ["fld_id"], ["hr", "barrel", "k", "pa"], 90, R, ["fld_id"])
    for c, k in (("hr", 1500), ("barrel", 800), ("k", 800)):
        F["bp_" + c] = (q[c] + k * pen[pen.season < season][c].mean()) / (q["pa"] + k)

    # Park, judged against the home runs its hitters and starters were expected to produce.
    E = P.groupby(["game_pk", "batter", "d", "season", "venue_id", "stand"]).agg(hr=("hr", "sum"), pa=("pa", "sum")).reset_index()
    E = E.merge(R[["game_pk", "batter"]].assign(eb=np.exp(F.b_hr), ep=np.exp(F.p_hr)), on=["game_pk", "batter"], how="left")
    lg = past.hr.mean()
    E["ex"] = E.pa * (E.eb.fillna(lg) * E.ep.fillna(lg) / lg)
    year = E.groupby("season")[["hr", "ex"]].transform("sum")
    E["ex"] *= np.where(E.season < season, year.hr / year.ex, past.hr.sum() / past.pa.sum() / lg)
    a = _decayed_sums(E, ["venue_id"], ["hr", "ex"], 730, R, ["venue_id"])
    s = _decayed_sums(E, ["venue_id", "stand"], ["hr", "ex"], 730, R, ["venue_id", "stand"])
    park = (a["hr"] + 60) / (a["ex"] + 60)
    F["park"] = np.log(park)
    F["park_side"] = np.log((s["hr"] + 80 * park) / (s["ex"] + 80) / park)
    F["elev"] = pd.to_numeric(R.elev).fillna(0) / 1000

    # Recent form as a departure from long-run skill.
    skill_brl, skill_hr = np.exp(F.b_barrel_pa), np.exp(F.b_hr)
    for n in (7, 15, 30):
        q = _window_sums(P, ["batter"], ["hr", "barrel", "pa"], n, R, ["batter"])
        F[f"form_hr{n}"] = (q["hr"] - q["pa"] * skill_hr) / np.sqrt(q["pa"] * skill_hr + 1)
        F[f"form_brl{n}"] = (q["barrel"] - q["pa"] * skill_brl) / np.sqrt(q["pa"] * skill_brl + 1)
    q = _window_sums(P, ["pitcher"], ["barrel", "pa", "ffv", "ffn"], 30, R, ["sp"])
    allowed = np.exp(F.p_barrel_pa)
    F["form_p30"] = (q["barrel"] - q["pa"] * allowed) / np.sqrt(q["pa"] * allowed + 1)
    F["form_pvelo"] = np.where(q["ffn"] >= 30, q["ffv"] / np.maximum(q["ffn"], 1) - F.p_ffv, 0)

    # Hitter damage by pitch group against this starter's mix.
    groups = ("FB", "BR", "OS")
    mb = _decayed_sums(P, ["batter"], ["n_" + g for g in groups] + ["brl_" + g for g in groups], 730, R, ["batter"])
    mp = _decayed_sums(P, ["pitcher", "stand"], ["n_" + g for g in groups], 365, R, ["sp", "stand"])
    total = sum(past["n_" + g].sum() for g in groups)
    share = {g: past["n_" + g].sum() / total for g in groups}
    dmg = {g: past["brl_" + g].sum() / past["n_" + g].sum() for g in groups}
    rel = np.exp(F.b_barrel_pa) / barrel
    den = sum(mp["n_" + g] for g in groups) + 200
    num = ref = mix_only = 0
    for g in groups:
        r = (mb["brl_" + g] + 600 * dmg[g] * rel) / (mb["n_" + g] + 600)
        m = (mp["n_" + g] + 200 * share[g]) / den
        num, ref, mix_only = num + r * m, ref + r * share[g], mix_only + dmg[g] * m
    F["fit_mix"] = np.log(mix_only / sum(dmg[g] * share[g] for g in groups))
    F["fit_batter"] = np.log(num / ref) - F.fit_mix

    # Context.
    F["night"], F["dh"] = R.night, R.dh
    played = P.drop_duplicates(["batter", "d"]).assign(gd=1)
    F["games7"] = _window_sums(played, ["batter"], ["gd"], 7, R, ["batter"])["gd"]
    aged = P.dropna(subset=["age_bat"])
    birth = (aged.season - aged.age_bat).groupby(aged.batter).median()
    F["age"] = (R.season - R.batter.map(birth)).fillna(28)
    F["age2"] = (F.age - 28) ** 2 / 10

    # 105+ mph air balls and expected home runs, per pitch seen or thrown.
    for who, key, row_key, k in (("b", "batter", "batter", 600), ("p", "pitcher", "sp", 1500)):
        t = daily[key]
        t = t[t.season <= season].assign(d=lambda z: day_number(z.hist_date))
        old = t[t.season < season]
        for h in (90, 365):
            q = _decayed_sums(t, [key], ["xhr", "ev105", "n"], h, R, [row_key])
            for m in ("xhr", "ev105"):
                mean = old[m].sum() / old.n.sum()
                F[f"E_{who}_{m}{'_' if m == 'ev105' else ''}{h}"] = np.log((q[m] + k * mean) / (q["n"] + k))
    return R, F.replace([np.inf, -np.inf], np.nan).fillna(0.0)
