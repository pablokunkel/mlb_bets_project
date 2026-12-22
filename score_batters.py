#!/usr/bin/env python3
"""
score_batters.py — Composite 0-100 scoring engine for Daily HR Bet.

Scores each batter across 5 factors (power, matchup, park, form, weather)
and produces a ranked list. Supports multiple weight configurations.

Usage:
    python score_batters.py --date 2024-07-15
    python score_batters.py --date 2024-07-15 --config power_heavy
"""

import argparse
import json
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Weight Configurations
# ---------------------------------------------------------------------------

WEIGHT_CONFIGS = {
    # Default — A1 refit, shipped 2026-06-02 (closes the A1 cycle).
    # Power-led weights fit against the 2025-season backfill
    # (pick_inputs ⨝ outcomes); see WEIGHT_REFIT_LOG.md 2026-06-02 for the
    # FREE/PINNED OOS analysis and the judgment-call rationale for this
    # blend (chosen over the raw FREE candidate's form≈0 / lineup-0
    # concentration). Park returns as a 0.04 WEIGHTED factor, replacing the
    # 2026-05-03 `+0.05*park` additive bonus (removed in the same PR —
    # within-slate park signal now lives inside the weighted mean).
    # Power bucket includes xwoba_contact + pull_fb_pct sub-scores.
    # Matchup bucket includes fb_pct_allowed + Vegas implied_total when avail.
    # Prior-default top-8 progression (history): 36.04% (legacy) -> 38.75%
    # (v1 learned + percentile rerank) -> 40.00% (v2 enriched); A1 re-weights
    # against the 2025 backfill (metrics in the log).
    "default":       {"power": 0.48, "matchup": 0.28, "park": 0.04, "form": 0.12, "weather": 0.08, "lineup": 0.00},
    # v1 weights — kept for ablation comparison.
    "v1_learned":    {"power": 0.217, "matchup": 0.270, "park": 0.000, "form": 0.304, "weather": 0.060, "lineup": 0.150},
    # Legacy fixed-anchor default (kept for ablation comparison).
    "legacy":        {"power": 0.25,  "matchup": 0.20,  "park": 0.08,  "form": 0.25,  "weather": 0.07,  "lineup": 0.15},
    "matchup_heavy": {"power": 0.20,  "matchup": 0.30,  "park": 0.00,  "form": 0.27,  "weather": 0.05,  "lineup": 0.18},
    "power_heavy":   {"power": 0.35,  "matchup": 0.20,  "park": 0.00,  "form": 0.23,  "weather": 0.05,  "lineup": 0.17},
    "form_heavy":    {"power": 0.20,  "matchup": 0.20,  "park": 0.00,  "form": 0.40,  "weather": 0.05,  "lineup": 0.15},
    "no_weather":    {"power": 0.23,  "matchup": 0.29,  "park": 0.00,  "form": 0.32,  "weather": 0.00,  "lineup": 0.16},
}

# Legacy compat: configs without "lineup" key get it defaulted to 0
for _cfg in WEIGHT_CONFIGS.values():
    _cfg.setdefault("lineup", 0.0)


# ---------------------------------------------------------------------------
# Park orientation data — compass bearing from home plate to center field.
# Used to compute whether wind is blowing out, in, or crosswind.
# Bearings are approximate degrees from true north.
# ---------------------------------------------------------------------------

PARK_CF_BEARING = {
    "Angel Stadium":                50,
    "Busch Stadium":                180,
    "Chase Field":                  15,
    "Citi Field":                   112,
    "Citizens Bank Park":           68,
    "Comerica Park":                110,
    "Coors Field":                  68,
    "Dodger Stadium":               0,
    "Fenway Park":                  68,
    "Globe Life Field":             18,
    "Great American Ball Park":     0,
    "Guaranteed Rate Field":        335,
    "Kauffman Stadium":             10,
    "loanDepot park":               0,
    "Minute Maid Park":             352,
    "Nationals Park":               340,
    "Oakland Coliseum":             308,
    "Oracle Park":                  225,
    "Oriole Park at Camden Yards":  352,
    "Petco Park":                   340,
    "PNC Park":                     45,
    "Progressive Field":            10,
    "Rogers Centre":                0,
    "T-Mobile Park":                0,
    "Target Field":                 345,
    "Tropicana Field":              0,    # dome
    "Truist Park":                  2,
    "Wrigley Field":                68,
    "Yankee Stadium":               18,
    "American Family Field":        0,    # retractable
    # B35 / audit P3-9 + LOW-5. Sutter: park is oriented to the northeast
    # (sun rises behind RF, sets behind the LF corner — Itinerant Fan
    # stadium guide); the old 340 (NNW) was wrong. Las Vegas: home plate
    # faces northeast, sun rises over CF (Shaded Seats guide). Field of
    # Dreams: the movie site sits beyond the RF wall (windows in the RF
    # wall face it — Wikipedia); MLB field is W/NW of the movie field, so
    # RF ~ESE and CF ~ENE.
    "Sutter Health Park":           45,
    "Las Vegas Ballpark":           50,
    "Field of Dreams":              60,
}


# ---------------------------------------------------------------------------
# Normalization helpers
# ---------------------------------------------------------------------------

def min_max_scale(value: float, min_val: float, max_val: float) -> float:
    """Scale a value to 0-100 range."""
    if max_val == min_val:
        return 50.0
    return max(0, min(100, (value - min_val) / (max_val - min_val) * 100))


def percentile_rank(value: float, values: list) -> float:
    """Return percentile rank (0-100) of value within a list."""
    if not values:
        return 50.0
    arr = np.array(values)
    return float(np.searchsorted(np.sort(arr), value) / len(arr) * 100)


def percentile_rank_dict(values_by_key: dict) -> dict:
    """
    Convert {key: raw_value} -> {key: percentile_rank_0_to_100}.

    Used by compute_slate_context to spread within-slate values across the
    full 0-100 range so park/weather/matchup don't compress into a thin band.

    Ties get the average rank (mid-rank), so two venues with identical
    park factors both end up at 50 rather than splitting 25/75.

    If only one key is present, returns 50 (neutral) for that key.
    """
    if not values_by_key:
        return {}
    keys = list(values_by_key.keys())
    vals = [values_by_key[k] for k in keys]
    n = len(vals)
    if n == 1:
        return {keys[0]: 50.0}

    sorted_vals = sorted(vals)
    out = {}
    for k, v in values_by_key.items():
        # Mid-rank: average of (count_less, count_less_or_equal)
        lt = sum(1 for x in sorted_vals if x < v)
        lte = sum(1 for x in sorted_vals if x <= v)
        mid_rank = (lt + lte) / 2.0
        # Map to 0-100; mid_rank ranges 0.5..n-0.5, scale to 0..100
        out[k] = (mid_rank / n) * 100.0
    return out


# ---------------------------------------------------------------------------
# Slate context — pre-computed within-slate percentile rankings
# ---------------------------------------------------------------------------

def compute_slate_context(
    games: list,
    weather_by_gpk: dict,
    pitcher_stats_by_name: dict,
    park_factors: pd.DataFrame,
    implied_totals_by_team: dict | None = None,
) -> dict:
    """
    Pre-compute within-slate percentile rankings for park, weather,
    pitcher vulnerability, and (optionally) Vegas implied team totals.

    Called once per day in score_live_slate; the returned context is then
    passed into compute_composite so each batter's park/weather/vulnerability/
    game-environment score reflects rank-within-today rather than absolute
    fixed-anchor scaling.

    Returns:
        {
            "park_pct":      {venue:        0-100},
            "weather_pct":   {game_pk:      0-100},
            "pitcher_pct":   {pitcher_name: 0-100},
            "team_total_pct":{team_abbrev:  0-100},   # may be empty
            "active": True
        }
    """
    # Park: percentile rank of overall HR park factor
    venue_pf = {}
    if park_factors is not None and not park_factors.empty:
        for g in games:
            venue = g.get("venue", "")
            if not venue or venue in venue_pf:
                continue
            match = park_factors[park_factors["venue"] == venue]
            if match.empty:
                continue
            row = match.iloc[0]
            if "hr_pf_overall" in row.index:
                venue_pf[venue] = float(row["hr_pf_overall"])
            elif "hr_park_factor" in row.index:
                venue_pf[venue] = float(row["hr_park_factor"])
            else:
                lhb = float(row.get("hr_pf_lhb", 100))
                rhb = float(row.get("hr_pf_rhb", 100))
                venue_pf[venue] = (lhb + rhb) / 2.0
    park_pct = percentile_rank_dict(venue_pf)

    # Weather: base quality per game (temp + wind speed + humidity proxy).
    # Direction/handedness is per-batter, so we percentile the base
    # "is this a HR-conducive ballpark conditions day?" only.
    #
    # 2026-05-02 fix: was using `or 70`/`or 0`/`or 50` league-mean fill on
    # missing components. Two problems with the old version: (a) `or 0`
    # on wind triggered on real calm-day readings (0 mph is a valid value),
    # (b) silent fill made it impossible to tell a Missing-data game from
    # a real-league-average game. Now we require all 3 components — Open-
    # Meteo returns all three for non-dome venues, so missing values here
    # almost always mean the fetch hit the etl_morning fallback path
    # (temp=68, wind=5, dome=0) and that path correctly populates them.
    game_weather_q = {}
    for gpk, w in (weather_by_gpk or {}).items():
        if not w:
            continue
        if w.get("dome", False):
            # Not ranked: score_weather returns a flat 50. Ranking domes at a
            # raw 50 (outdoor games run ~80) filled the bottom ranks and
            # pushed the outdoor average to ~59, so 50 stopped being neutral.
            continue
        temp = w.get("temperature_f")
        wind = w.get("wind_mph")
        humidity = w.get("humidity_pct")
        if temp is None or wind is None or humidity is None:
            # No real forecast: score_weather returns a neutral 50.
            # Don't pollute the percentile rank with a partial signal.
            continue
        game_weather_q[gpk] = temp + wind * 0.5 + humidity * 0.05
    weather_pct = percentile_rank_dict(game_weather_q)

    # Pitcher vulnerability: HR/9-driven raw vulnerability, no caps.
    # Now includes fly-ball% allowed: FB pitchers give up more HRs at the
    # same HR/9 (deeper carry on fly balls means more leave the yard).
    # League-average FB% allowed ~35; elite GB pitchers ~25; FB pitchers ~45.
    #
    # 2026-05-02 fix (audit HIGH #3): was using `or 1.2`/`or 4.0`/`or 35`
    # league-mean fill. That made a pitcher with a partial MLB-API response
    # (everything fetched but fb_pct_allowed missing) score as if that
    # signal had been measured at league mean. Worse, the `or X` after
    # `.get(..., X)` re-applied the default whenever the value was 0
    # (truthy-tested), so a real GB pitcher with low FB% got bumped up to
    # league avg. There was no provenance flag distinguishing measured 1.2
    # HR/9 from a missing-data fallback. Now: skip-on-missing per input;
    # build raw from only what's measured; pitchers with <2 signals are
    # skipped from pitcher_pct entirely so score_matchup falls through to
    # the v1 path (which is also fixed below).
    # Lazy import to keep the module-load graph simple (mirrors the
    # `from pitcher_profile import score_matchup_v2` pattern at line 995).
    from pitcher_profile import effective_hr9, effective_era, effective_k9

    pitcher_vuln_raw = {}
    for pname, p in (pitcher_stats_by_name or {}).items():
        if not p:
            continue

        components = []
        # 2026-05-13: blend season + recent (21d) HR/9. The percentile rank
        # below then orders pitchers by their blended vulnerability — fixes
        # the "season HR/9 lags recent collapse" gap that left Brady Singer
        # ranked below Mikolas on the 2026-05-12 slate.
        # B4 (2026-05-21): same blend for ERA + K/9 when recent values
        # arrive — keeps the whole pitcher pipeline on consistent windows.
        hr9 = effective_hr9(
            p.get("hr_per_9"),
            p.get("recent_hr9_21d"),
            p.get("recent_starts_21d"),
        )
        if hr9 is not None and hr9 > 0:
            components.append(hr9 * 30.0)
        era = effective_era(
            p.get("era"),
            p.get("recent_era_21d"),
            p.get("recent_starts_21d"),
        )
        if era is not None and era > 0:
            components.append(era * 5.0)
        hh = p.get("hard_hit_pct_allowed")
        if hh is not None and hh > 0:
            components.append(hh * 0.6)
        k9 = effective_k9(
            p.get("k_per_9"),
            p.get("recent_k9_21d"),
            p.get("recent_starts_21d"),
        )
        if k9 is not None and k9 > 0:
            components.append(-k9 * 2.0)
        fb_pct_allowed = p.get("fb_pct_allowed")
        if fb_pct_allowed is not None:
            # FB% is centered at 35 (league avg). Real 0% is impossible
            # for a starter, so None-only check is sufficient here.
            components.append((fb_pct_allowed - 35) * 0.8)

        if len(components) < 2:
            continue   # not enough signal — let v1 fallback handle this pitcher

        raw = sum(components)

        # Low-IP pull-toward-neutral when IP is genuinely measured + low.
        # Use a league baseline computed from the SAME components measured
        # (apples-to-apples) rather than the original all-component baseline.
        ip = p.get("ip")
        if ip is not None and 0 < ip < 10:
            league = 0.0
            if hr9 is not None and hr9 > 0:               league += 1.2 * 30.0
            if era is not None and era > 0:               league += 4.0 * 5.0
            if hh is not None and hh > 0:                 league += 35 * 0.6
            if k9 is not None and k9 > 0:                 league += -8.0 * 2.0
            # fb_pct contribution at league mean = 0 (centered at 35), no add
            raw = (raw + league * 2) / 3.0

        pitcher_vuln_raw[pname] = raw
    pitcher_pct = percentile_rank_dict(pitcher_vuln_raw)

    # Vegas implied team totals: percentile within today's slate AND the
    # raw run-total dict. score_matchup feeds the percentile into the
    # composite (so it's slate-relative), but the raw value is what
    # diagnostic dashboards / future refit experiments want — e.g.,
    # "did picks from teams with implied total >= 5.5 runs hit at a
    # higher rate than teams below 4.5". Persisting the raw alongside
    # the pct lets us answer that without re-querying the odds API.
    #
    # If no totals are provided (no API key, or feed unavailable), both
    # dicts are empty and score_matchup falls back to neutral 50 for the
    # game-environment signal.
    team_total_pct = {}
    team_total_raw = {}
    if implied_totals_by_team:
        clean = {t: float(v) for t, v in implied_totals_by_team.items() if v is not None}
        team_total_pct = percentile_rank_dict(clean)
        team_total_raw = clean

    return {
        "park_pct": park_pct,
        "weather_pct": weather_pct,
        "pitcher_pct": pitcher_pct,
        "team_total_pct": team_total_pct,
        "team_total_raw": team_total_raw,   # NEW: raw run totals (audit MED)
        "active": True,
    }


# ---------------------------------------------------------------------------
# Factor scoring functions
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Career-rate Bayesian shrinkage (prototype, off by default)
# ---------------------------------------------------------------------------
# When True, generate_picks pulls each batter's per-PA rate stats
# toward their career rate (loaded from the `career_batting` table).
# Strength of the prior is governed by `CAREER_PRIOR_K` — how many
# pseudo-PAs the prior is "worth" in the weighted average:
#
#     shrunk = (current_pa * current_value + K * career_value) / (current_pa + K)
#
# Effect: a slow-start veteran (Ozuna 3 HR / 112 PA in early May) gets
# his power inputs pulled toward his career rate (299 HR / 6833 PA),
# preventing him from scoring as bottom-of-board purely because of
# small-sample bad luck. By August + 500 PA the prior's influence
# fades to ~30% of the weight; by season's end it's ~25%.
#
# Off by default for now — first run should be a backtest comparison
# (USE_CAREER_PRIOR=False vs True over the last 30 days) to validate
# that shrinkage actually improves AUC / lift before we flip it on
# for production. Set to True via env var or by editing this constant.
USE_CAREER_PRIOR = False
CAREER_PRIOR_K = 200   # ~ "career is worth 200 plate appearances of evidence"


def shrink_to_career(
    current_value: float | None,
    current_n: int | None,
    career_value: float | None,
    k: int = CAREER_PRIOR_K,
) -> float | None:
    """Bayesian shrinkage of a per-PA rate toward the player's career rate.

    Used when USE_CAREER_PRIOR is True. Returns the original
    `current_value` unchanged when:
      - current is None (no current data; nothing to shrink toward)
      - career is None or zero (no prior; can't shrink)
      - current_n is None or <= 0 (can't compute a weight)

    The shrinkage strength is inversely proportional to current_n:
    early in the season (low PA) the career rate dominates; late in
    the season (high PA) the current rate dominates. K=200 means the
    prior is worth ~200 plate appearances of evidence — by mid-season
    a starter has 200+ PA and the prior's weight drops below 50%.
    """
    if current_value is None:
        return current_value
    if career_value is None or career_value <= 0:
        return current_value
    if current_n is None or current_n <= 0:
        # Edge case: no current sample — return career rate verbatim
        return career_value
    return (current_n * current_value + k * career_value) / (current_n + k)


# ---------------------------------------------------------------------------
# League-average pitcher fallback
# ---------------------------------------------------------------------------
# Audit MED fix: was copy-pasted across 4 sites in generate_picks.py and
# 1 in diagnostics/factor_diagnostics.py with no provenance flag — a
# pitcher whose MLB-API call returned an empty stat block was scored
# identically to a real league-average pitcher.
#
# This single dict is the source of truth. Each consumer uses
# `dict(LEAGUE_AVG_PITCHER, name=pname)` to copy + override the name —
# the dict() constructor returns a fresh copy so callers can mutate
# without polluting other uses.
#
# `_source` field lets downstream consumers (refit_weights, dashboard
# diagnostics, etc.) filter out league-mean rows. NOTE: the audit's
# fix for HIGH #3 already made compute_slate_context skip-on-missing
# at the input level — these defaults now only matter when the
# pitcher dict is fed directly to the v1 fallback paths.
#
# Drift watch: 2026 league averages per Savant aggregates (refresh
# annually). Real 2026 HR/9 is closer to 1.27, hard-hit% closer to 39%.
# Current values match what was in the old inline copies for diff
# minimization; bump after a refit cycle when we want to update.
# Platoon dampener — multiplicative haircut on composite for batters
# who don't start every game. The model otherwise treats a part-time
# platoon hitter the same as a daily starter with identical stats, even
# though the part-timer is more likely to be late-scratched, get pulled
# mid-game when the matchup flips, or simply have fewer ABs to homer.
#
# Applied as: composite *= floor + (1.0 - floor) * play_rate
#   where play_rate = batter.games / slate_max_games (clamped to [0, 1])
# So a daily starter (play_rate=1.0) takes no haircut. A platoon batter
# at 50% play rate takes a 5% haircut. A barely-used backup at ~10% play
# rate takes a 9% haircut. Floor at 0.90 — never more than a 10%
# reduction even for someone with zero games.
#
# Tuning: 0.90 floor calibrated to be visible (~3-5 rank shift on a
# typical 8-pick board) without hiding hot platoon bats entirely. Bump
# to 0.85 if part-timers continue over-representing in our picks; bump
# to 0.95 if real platoon hitters disappear from the board after this.
PLATOON_DAMPENER_FLOOR = 0.90


def _platoon_dampener(games: int | None, slate_max_games: int | None) -> float:
    """Multiplier in [PLATOON_DAMPENER_FLOOR, 1.0] for a batter's composite.

    Returns 1.0 (no dampening) when:
      - games is None (no info — don't penalize rookies/IL returns)
      - slate_max_games is None or <= 0 (caller didn't compute the
        normalizer; safe to no-op)
      - games >= slate_max_games (this batter is the daily benchmark)

    Otherwise scales linearly: play_rate=0 → floor, play_rate=1 → 1.0.
    """
    if games is None or slate_max_games is None or slate_max_games <= 0:
        return 1.0
    play_rate = max(0.0, min(1.0, games / slate_max_games))
    return PLATOON_DAMPENER_FLOOR + (1.0 - PLATOON_DAMPENER_FLOOR) * play_rate


# Rookie pitcher matchup bonus — see score_matchup() for the rationale.
# Applied additively to the matchup score (capped at 100) when the
# opposing pitcher has < 300 career Statcast pitches (the rookie set is
# computed by generate_picks.load_rookie_pitcher_ids and stamped on the
# pitcher dict as `is_rookie=True`).
#
# 15 calibrated to roughly match the lift from a strong vs middling
# pitcher in the existing matchup distribution — moves a "facing a
# fresh callup" batter up ~5-10 ranks on a typical board.
ROOKIE_MATCHUP_BONUS = 15


LEAGUE_AVG_PITCHER = {
    "name": "league_avg",
    "hr_per_9": 1.2,
    "era": 4.0,
    "hard_hit_pct_allowed": 35,
    "k_per_9": 8.0,
    "fb_pct_allowed": 35,
    "throws": "R",
    "_source": "league_avg_default",
}


# ---------------------------------------------------------------------------
# Season-HR floor (prototype, off by default)
# ---------------------------------------------------------------------------
# Originating case: 2026-05-02 HR autopsy. 25 batters homered. Average
# rank on our big board: 107.7 (middle of 277 batters). Drake Baldwin
# hit his 8th HR of the season ranked #97. Jake Burger hit his 6th
# ranked #243. Pattern: HR signal is being muffled by noise from the
# other 5 composite factors. Same season-HR count produced wildly
# different ranks (Buxton 10 HR rank #8, Walker 10 HR rank #85,
# Baldwin 8 HR rank #97, Burger 6 HR rank #243).
#
# This flag adds a discrete-tier floor on power_score keyed off the
# batter's season HR count. The floor only ELEVATES — never pulls a
# good score down. Composite then propagates the floored power forward
# at the live power weight (0.48 as of the A1 refit; see
# WEIGHT_REFIT_LOG.md).
#
# Off by default; flip to True after backtest validation. Different
# from USE_CAREER_PRIOR (which Bayesian-shrinks per-PA rates toward
# career mean): this is a hard, score-level floor. The two could stack
# (career-prior fixes "his rates LOOK bad due to small sample"; HR-floor
# fixes "his accumulated season HR count is real proof").
# 2026-09-07: small-sample shrink on the synthetic power inputs.
#
# barrel_pct / exit_velo / hr_fb_pct are algebraic transforms of hr_per_pa
# and slg (see fetch_daily_data._splits_to_batters). On a 4-PA season line
# (3 HR in 4 AB in September call-up, say) they blow up to the anchor caps
# and score_power returns 100 — and the 0.48 weight then puts a batter with
# no track record at the top of the card. Backtest 2026-06-03 → 09-06: the
# 30 published picks whose batter had <= 30 season AB at pick time went
# 0-for-30; 13 of them carried power_score = 100. The ranks 9-12 they
# displaced hit at 16.7%.
#
# Fix: the score is pulled toward neutral (50) in proportion to how much
# of MIN_POWER_SAMPLE_PA the batter's sample covers. 60 PA at 100 stays
# 100; 30 PA at 100 becomes 75; 4 PA at 100 becomes 53. Real, plausible
# inputs on a full-season hitter are untouched. The season-HR floor still
# applies afterward (it only elevates, and a sub-5-HR sample never fires
# it), so an established slugger's floor is unaffected.
#
# The sample size is the PA behind the synthetic inputs: `pa` on the live
# tier dict (season-to-date, or the cur+prior blend build_live_tiers
# applies below window_games — which is exactly the sample those inputs
# were computed on) and season_batting.pa on T4 stubs. Persisted to
# pick_inputs.power_sample_pa so backtest_factors / refit_weights replay
# the same shrink; NULL (pre-2026-09-07 rows) → no shrink, matching how
# those rows were scored.
USE_SMALL_SAMPLE_SHRINK = True
MIN_POWER_SAMPLE_PA = 60


def small_sample_weight(sample_pa: float | int | None) -> float:
    """Fraction of the power score's deviation from neutral that survives.

    1.0 when the sample is unknown (None) or >= MIN_POWER_SAMPLE_PA;
    linear toward 0.0 as the sample shrinks to 0 PA.
    """
    if sample_pa is None:
        return 1.0
    try:
        pa = float(sample_pa)
    except (TypeError, ValueError):
        return 1.0
    if pa != pa:  # NaN
        return 1.0
    return max(0.0, min(1.0, pa / MIN_POWER_SAMPLE_PA))


USE_SEASON_HR_FLOOR = True   # 2026-05-03: flipped on after 14d harness showed
                              # decisive wins on all 4 metrics. 30d window was
                              # ambiguous because most April hitters hadn't yet
                              # crossed the 5/8/12 HR thresholds. Today's
                              # Soderstrom miss (4 HR going in, hit a 5th) and
                              # the Drake Baldwin pattern (8 HR, ranked #97)
                              # confirmed the qualitative case.


# B6a (2026-05-21): blend rolling-14d Statcast quality-contact metrics into
# score_power alongside the season inputs. OFF by default — flip True after
# (1) backfilling 2025 + 2026 with the new columns populated, and (2)
# documenting the backtest comparison vs season-only in WEIGHT_REFIT_LOG.md.
#
# When on, three new inputs (recent_barrel_real_14d, recent_xwoba_contact_14d,
# recent_iso_14d) join the season-level inputs in score_power's mean, with the
# same skip-on-missing semantics. The intent is that a slow-starter-now-hot
# hitter (Bohm-class: 4 HR season but elite contact last 2 weeks) gets credit
# for the recent quality before the season aggregate catches up.
USE_RECENT_STATCAST_BLEND = False


# Phase 1 (2026-05-25): park archetype sub-signal for score_park. OFF by
# default — flip True in Phase 3 after backtest validates the lift.
#
# Per-batter centroid of "park features at venues where this batter has
# historically hit HRs", scored against today's park by L2 distance.
# Intuition: does today's park look like the parks this hitter normally
# goes deep in? When on, the resulting score joins the base handedness-
# weighted park-factor logic inside score_park's mean.
#
# Foundation only this PR: helper exists, gate is in score_park, the
# sub-signal weight is 0 (no signal contribution while the flag is off).
# The full math + rollout is in docs/park_archetype_design.md.
USE_PARK_ARCHETYPE = False

# Sub-signal weight applied when USE_PARK_ARCHETYPE is True. Phase 3
# backtest sets the empirical value; the harness sweeps 0.25 / 0.50 / 0.75.
# Lives here so the helper math is fully transparent without touching
# WEIGHT_CONFIGS["default"] (which would require an A1 refit). Inert in
# Phase 1 because the gate is off.
PARK_ARCHETYPE_SUBSIGNAL_WEIGHT = 0.5

# L2-distance anchors for mapping standardized-feature distance to 0-100.
# Picked from the design doc's expected range: a batter whose centroid sits
# exactly on today's park's vector gets distance 0 -> score 100; a batter
# whose centroid is ~3 standard deviations away (the design-doc cap) gets
# distance ~7 (in 6-D standardized space) -> score 0. Re-tunable in Phase 3.
PARK_ARCHETYPE_DIST_NEAR = 0.0
PARK_ARCHETYPE_DIST_FAR = 7.0

# Phase 1 (2026-05-25): pitch-type archetype matchup sub-signal. OFF by
# default — flip True in Phase 3 after backtest validates the lift.
#
# Blends pitcher arsenal usage (fb / breaking / offspeed %) with the
# batter's SLG-by-pitch-type-group to produce an expected SLG vs the
# specific arsenal this pitcher throws. When on, the resulting score
# joins vuln / sim / total / woba inside score_matchup's mean.
#
# Foundation only this PR: helper exists, gate is in score_matchup,
# weight is 0 (no signal contribution). The full math + rollout is in
# docs/pitch_type_archetype_design.md.
USE_ARSENAL_SUBSIGNAL = False

# (season_hr_threshold, power_score_floor_when_qualified)
# Calibrated on 2026-05-02 HR data:
#   - 5 HR  → 50  (a guy with 5 HR shouldn't score below league average)
#   - 8 HR  → 60  (Drake Baldwin / Pete Alonso pace)
#   - 12 HR → 70  (Jordan Walker / Christian Walker / Kazuma Okamoto)
#   - 18 HR → 78  (Judge / Ohtani-class All-Star pace)
#   - 25 HR → 85  (top-of-leaderboard MVP trajectory)
# Highest qualifying tier wins. Adjust if backtest shows over- or
# under-correction.
SEASON_HR_FLOOR_TIERS: list[tuple[int, float]] = [
    (5,  50.0),
    (8,  60.0),
    (12, 70.0),
    (18, 78.0),
    (25, 85.0),
]


# B6b (2026-05-21): smooth HR-floor curve as alternative to the 5-tier cliff.
# Off by default — flip USE_SMOOTH_HR_FLOOR=True (and run the backtest harness)
# to evaluate against the tiered baseline.
#
# Form: floor(hr) = SMOOTH_HR_FLOOR_C * ln(hr + 1)
#
# Constant chosen so the 18-HR floor (78) matches the existing tier exactly
# (Schwarber-class all-star), preserving the most-load-bearing calibration
# point. Resulting values vs cliff:
#
#   season_hr  | cliff | smooth (log)
#   ----------- + ----- + ------------
#         0    |  0.0  |   0.0
#         3    |  0.0  |  36.7
#         5    | 50.0  |  47.5  (just under cliff — 5-HR cliff intentionally
#                                generous, smooth's lower value is honest)
#         8    | 60.0  |  58.2  (Burger case — smooth lands between old
#                                cliff-50 and cliff-60, the right answer)
#        12    | 70.0  |  68.0
#        18    | 78.0  |  78.0  (calibration anchor)
#        25    | 85.0  |  86.5
#        40    | 85.0  |  98.2  (cliff capped; smooth still rewards 40+ HR)
#
# Trade-off: smooth removes the 10pt jump at every cliff edge (a 7-HR
# hitter at cliff=50 vs 8-HR at cliff=60 reads as a wildly different
# class of player despite ~12% empirical HR-rate difference). Smooth
# distributes the lift continuously so the model can express "this guy
# is closer to a 60-floor type, this guy closer to 50."
USE_SMOOTH_HR_FLOOR = False
SMOOTH_HR_FLOOR_C = 26.5


def compute_season_hr_floor(season_hr: int | None, smooth: bool | None = None) -> float:
    """Look up the power-score floor for a batter's season HR count.

    Returns 0.0 (no floor effect) when:
      - season_hr is None or <= 0
      - season_hr is below the lowest tier threshold (cliff mode only)

    Otherwise:
      - cliff mode (default): returns the highest SEASON_HR_FLOOR_TIERS
        tier the batter meets-or-exceeds.
      - smooth mode: returns SMOOTH_HR_FLOOR_C * ln(season_hr + 1),
        capped at 100.

    *smooth* — overrides the module-level USE_SMOOTH_HR_FLOOR flag when
    set (mostly for tests / backtest harness). None means "use the flag."
    """
    if season_hr is None or season_hr <= 0:
        return 0.0
    use_smooth = USE_SMOOTH_HR_FLOOR if smooth is None else smooth
    if use_smooth:
        return min(100.0, SMOOTH_HR_FLOOR_C * float(np.log(season_hr + 1)))
    floor = 0.0
    for threshold, tier_floor in SEASON_HR_FLOOR_TIERS:
        if season_hr >= threshold:
            floor = max(floor, tier_floor)
    return floor


# Audit 2026-08-21 P0-2a: hard physical plausibility bounds for the synthetic
# contact-quality inputs. `barrel_pct`, `exit_velo` and `hr_fb_pct` are
# algebraic transforms of hr_per_pa / slg (never real Statcast on live rows),
# and tiny-sample `season_batting_fallback` batters can blow the formulas up —
# a published pick carried a season-average exit_velo of 127.0 mph and scored
# power = 100.0. A value outside these bounds carries ZERO information, so it
# is treated as MISSING (the standard skip-on-missing path), NOT clamped: a
# clamp would still hand a garbage row the top of the anchor range.
#
# Bounds are deliberately wide so no legitimate season-average value is ever
# touched (Aaron Judge's real avg EV is ~96-97; best real barrel% ~20-25;
# best real HR/FB% ~30). Single choke point here in the scorer per the
# audit's fix shape (i) — not at the ETL write.
POWER_INPUT_PLAUSIBLE_BOUNDS: dict[str, tuple[float, float]] = {
    "exit_velo": (75.0, 99.0),
    "barrel_pct": (0.0, 28.0),
    "hr_fb_pct": (0.0, 35.0),
}


def _power_input_plausible(batter: dict, key: str, value: float) -> bool:
    """True if *value* is inside the hard physical bounds for *key*.

    Prints a one-line warning and returns False for an impossible value so
    score_power can skip it exactly like a missing input.
    """
    lo, hi = POWER_INPUT_PLAUSIBLE_BOUNDS[key]
    if lo <= value <= hi:
        return True
    print(
        f"    [power-guard] {batter.get('name', 'unknown')}: "
        f"{key}={value} outside plausible [{lo}, {hi}] -> treated as missing"
    )
    return False


def score_power(batter: dict) -> float:
    """
    Factor 1: Power Profile (barrel%, exit velo, HR/FB, ISO as xHR proxy).
    Returns 0-100.

    Critical: every metric uses `is not None and > 0` — a missing or zero
    value is SKIPPED, not scored as 0. Previously `barrel_pct` and
    `hr_fb_pct` accepted 0, so a player whose live tier estimate
    happened to land at zero (or who was renormalized down to zero in
    fetch_daily_data._splits_to_batters) had their power score dragged
    to ~13 even with elite real Statcast inputs (Buxton 5/1, refit notes).

    2026-08-21 (audit P0-2a): barrel_pct / exit_velo / hr_fb_pct additionally
    pass a plausibility guard (POWER_INPUT_PLAUSIBLE_BOUNDS) — a physically
    impossible synthetic value (e.g. season-avg EV 127.0 mph from a 3-AB
    fallback row) is skipped like a missing input, with a printed warning.

    2026-05-03 anchor re-tune: original min_max ranges were generous on
    the upside (barrel 0-25, EV 80-100, HR/FB 0-30) so even MLB-leading
    Statcast values capped at 50-70%. Real elite cutoffs land much
    tighter — Aaron Judge's 17% barrel was scoring 68 instead of ~100.

    2026-05-27 anchor recal (B17): the 2026-05-03 anchors were set against
    a presumed "MLB regular" population (league avg → 0, elite → 100).
    Empirical pick_inputs is a broader board (T1-T4 + bench), so the
    distribution sits much lower. Five anchors recalibrated per the rule
    `empirical p10 → 0, empirical p90 → 100` on the 2025 backfill sample
    (~55k rows) — xwoba_contact uses 2026 live (n=7,711) because backfill
    skips Savant bulk to avoid look-ahead. recent_xwoba_contact_14d uses
    its own (wider) 2025 BF empirical distribution rather than matching
    the live xwoba_contact anchor (the 14d window has heavier tails).
    See WEIGHT_REFIT_LOG.md 2026-05-27 for raw p10/p50/p90.
      barrel%      3-11   (was 5-15)
      exit velo    85-95  (unchanged — within bounds at current anchor)
      HR/FB%       3-10   (was 8-20; was clamping 75% to score=0)
      ISO          0.100-0.250  (was 0.130-0.300)
      xwOBA contact 0.260-0.390  (was 0.330-0.450)
      pull FB%     8-22   (unchanged — 100% NULL upstream, see B20)
      recent_xwoba_contact_14d  0.225-0.410  (was 0.330-0.450)
    """
    scores = []

    # P0-2a: the three synthetic inputs pass through the plausibility guard
    # (POWER_INPUT_PLAUSIBLE_BOUNDS above) — an impossible value is skipped
    # like a missing one, never clamped to the anchor boundary.
    barrel = batter.get("barrel_pct")
    if (
        barrel is not None
        and barrel > 0
        and _power_input_plausible(batter, "barrel_pct", barrel)
    ):
        scores.append(min_max_scale(barrel, 3, 11))

    ev = batter.get("exit_velo")
    if (
        ev is not None
        and ev > 0
        and _power_input_plausible(batter, "exit_velo", ev)
    ):
        scores.append(min_max_scale(ev, 85, 95))

    hr_fb = batter.get("hr_fb_pct")
    if hr_fb is not None and hr_fb > 0:
        if hr_fb < 1:
            hr_fb *= 100
        if _power_input_plausible(batter, "hr_fb_pct", hr_fb):
            scores.append(min_max_scale(hr_fb, 3, 10))

    iso = batter.get("iso")
    if iso is not None and iso > 0:
        scores.append(min_max_scale(iso, 0.100, 0.250))

    xwoba_contact = batter.get("xwoba_contact")
    if xwoba_contact is not None and xwoba_contact > 0:
        scores.append(min_max_scale(xwoba_contact, 0.260, 0.390))

    # Pull-FB%: percentage of contact that is pulled fly balls. HRs come
    # almost exclusively from pulled fly balls. League avg ~12%, elite ~22%.
    pull_fb = batter.get("pull_fb_pct")
    if pull_fb is not None and pull_fb > 0:
        if pull_fb < 1:
            pull_fb *= 100
        scores.append(min_max_scale(pull_fb, 8, 22))

    # B6a (2026-05-21): rolling 14d quality-contact inputs. Gated by
    # USE_RECENT_STATCAST_BLEND (default False) — when off, these inputs
    # are stored on the batter dict for backfill / refit observation but
    # not consumed here, so the season-only score is unchanged. When on,
    # they join the season inputs in the same mean with skip-on-missing.
    #
    # Anchors:
    #   recent_barrel_real_14d   8-18   (out of B17 scope; see B-series)
    #   recent_xwoba_contact_14d 0.225-0.410  (B17 2026-05-27 recal: 14d
    #                                          empirical p10/p90 on 2025
    #                                          BF n=47,373 is wider than
    #                                          live xwoba_contact, so this
    #                                          anchor deviates from live)
    #   recent_iso_14d           0.100-0.300  (out of B17 scope; mirrors
    #                                          Form's recent_iso_30g)
    if USE_RECENT_STATCAST_BLEND:
        rb = batter.get("recent_barrel_real_14d")
        if rb is not None and rb > 0:
            scores.append(min_max_scale(rb, 8, 18))

        rx = batter.get("recent_xwoba_contact_14d")
        if rx is not None and rx > 0:
            scores.append(min_max_scale(rx, 0.225, 0.410))

        ri = batter.get("recent_iso_14d")
        if ri is not None and ri > 0:
            scores.append(min_max_scale(ri, 0.100, 0.300))

    base_score = float(np.mean(scores)) if scores else 50.0

    # 2026-09-07: small-sample shrink toward neutral. See the
    # USE_SMALL_SAMPLE_SHRINK comment block for the mechanism and the
    # 0-for-30 backtest that motivated it. Applied BEFORE the season-HR
    # floor so an established slugger's floor still elevates.
    if USE_SMALL_SAMPLE_SHRINK:
        sample_pa = batter.get("power_sample_pa")
        if sample_pa is None:
            sample_pa = batter.get("pa")
        w = small_sample_weight(sample_pa)
        if w < 1.0:
            base_score = 50.0 + (base_score - 50.0) * w

    # Season-HR floor (off by default; gated by USE_SEASON_HR_FLOOR).
    # Hard floor based on the batter's accumulated season HR count.
    # Only ELEVATES the score; never pulls a good score down.
    # See SEASON_HR_FLOOR_TIERS comment block above for tier rationale.
    #
    # As of B8 (2026-05-20) `season_hr` is sourced from outcomes-cumulative
    # in generate_picks.load_season_hr_lookup — authoritative because it
    # comes from hr_events (Statcast pitch-level) via the morning ETL, not
    # the MLB API byDateRange endpoint which lags HR aggregation by ~3 days.
    # The `hr` fallback below is retained for callers (backtests, ad-hoc)
    # that haven't been wired through B8; safe to remove once all callers
    # are confirmed migrated.
    if USE_SEASON_HR_FLOOR:
        season_hr = batter.get("season_hr")
        if season_hr is None:
            season_hr = batter.get("hr")  # legacy fallback (live tier dict)
        floor = compute_season_hr_floor(season_hr)
        if floor > base_score:
            return floor

    return base_score


def _compute_xslg_vs_arsenal(batter: dict, pitcher: dict) -> float | None:
    """Phase 1 helper: blended expected SLG vs. today's pitcher arsenal.

    Formula:
        xSLG = pitcher.fb_usage_pct  * batter.fb_slg
             + pitcher.br_usage_pct  * batter.br_slg
             + pitcher.os_usage_pct  * batter.os_slg

    Small-sample policy: **None+skip, NOT league-avg fallback** (changed
    2026-05-26 per user feedback). If ANY of the three pitch-type groups
    is below the PA threshold (features_v2.PITCH_TYPE_SPLIT_MIN_BB, 30 BB),
    return None and let score_matchup skip the whole sub-signal. Rationale:
    a league-avg fill artificially compresses every small-sample batter to
    a neutral xSLG, which inflates their matchup score above where their
    actual signal would land. "No data" should mean "no opinion," not
    "average opinion" — same convention score_form uses for None inputs.

    Returns None when:
      - The pitcher arsenal usages aren't available (no measured mix), OR
      - Any of the batter's three group splits is missing or below
        PITCH_TYPE_SPLIT_MIN_BB. The composite is honest about uncertainty;
        the missing-data hit gets absorbed by the other matchup signals.

    See docs/pitch_type_archetype_design.md for the rationale.
    """
    fb_use = pitcher.get("fb_usage_pct")
    br_use = pitcher.get("breaking_usage_pct")
    os_use = pitcher.get("offspeed_usage_pct")
    if fb_use is None and br_use is None and os_use is None:
        return None

    # Import here so the module doesn't pay for it at top level.
    from features_v2 import PITCH_TYPE_SPLIT_MIN_BB

    def _slg(group: str) -> float | None:
        slg = batter.get(f"{group}_slg")
        pa = batter.get(f"{group}_pa") or 0
        if slg is None or pa < PITCH_TYPE_SPLIT_MIN_BB:
            return None
        return float(slg)

    fb_slg = _slg("fb")
    br_slg = _slg("br")
    os_slg = _slg("os")
    if fb_slg is None or br_slg is None or os_slg is None:
        # Insufficient sample on at least one group — skip the term entirely.
        # Don't impute league-avg; that would falsely flatten small-sample
        # batters into the middle of the distribution.
        return None

    # Treat missing pitcher usage as 0 (its events contribute nothing
    # to the blend); typical pitcher dict has all three filled, so this
    # only fires for league-avg-default pitchers without a measured mix.
    fb_use = fb_use or 0.0
    br_use = br_use or 0.0
    os_use = os_use or 0.0

    return fb_use * fb_slg + br_use * br_slg + os_use * os_slg


def score_matchup(
    batter: dict,
    pitcher: dict,
    slate_ctx: dict | None = None,
    batter_team: str | None = None,
    slate_pitcher_vulnerability_pct: float | None = None,
) -> float:
    """
    Factor 2: Matchup quality.
    Returns 0-100.

    With slate_ctx active, the pitcher-vulnerability portion is replaced by
    the within-slate percentile rank — fixes the HR/9 cap compression where
    the 5 worst HR-allowing pitchers all clustered at score ~70.

    If slate_ctx contains a non-empty team_total_pct map and *batter_team*
    is provided, the Vegas implied team total percentile is added as a
    third equal-weighted signal (game environment).

    B16 (2026-05-27): *slate_pitcher_vulnerability_pct* — backtest/refit
    rescore path. When provided (non-None), this value is used directly
    as the pitcher vulnerability term, bypassing the slate_ctx lookup
    AND the v1 fallback. Set by backtest_factors.rescore_row /
    refit_weights.rescore_row from the persisted pick_inputs column so
    historical rescoring matches what production computed on the day.
    None (default) preserves the legacy live-production path byte-for-byte.
    """
    scores = []

    pname = pitcher.get("name", "")
    if slate_pitcher_vulnerability_pct is not None:
        # B16: rescore path — use the persisted slate percentile directly.
        scores.append(float(slate_pitcher_vulnerability_pct))
    elif slate_ctx and slate_ctx.get("active") and pname in slate_ctx.get("pitcher_pct", {}):
        scores.append(slate_ctx["pitcher_pct"][pname])
    else:
        # v1 fallback. 2026-05-02 fix (audit HIGH #3 + MED): was using
        # `pitcher.get("hr_per_9", 1.2)` and `pitcher.get("hard_hit_pct_allowed", 35)`
        # which silently injected league means whenever the key was missing.
        # The `if hr9 is not None` guard never tripped because the .get
        # default already coerced None to 1.2. Now: drop the .get default
        # so the guard works, and require >0 to also guard against the
        # truthy-test bug (real 0 should also skip, since 0 HR/9 means
        # the pitcher hasn't pitched yet).
        hr9 = pitcher.get("hr_per_9")
        if hr9 is not None and hr9 > 0:
            scores.append(min_max_scale(hr9, 0, 4.5))

        hh = pitcher.get("hard_hit_pct_allowed")
        if hh is not None and hh > 0:
            scores.append(min_max_scale(hh, 25, 50))

    # 2026-05-02 fix (audit HIGH #4): was using
    # `batter.get("woba_vs_hand", batter.get("woba", 0.320))` which silently
    # filled missing-everywhere woba with 0.320 (league mean) and the
    # `if woba:` guard never triggered for that case. Result: a batter
    # with no measured woba would score min_max_scale(0.320, 0.290, 0.395)
    # ≈ 28.6 — i.e., scored as a below-average matchup at league-mean
    # contact, which is the wrong default. Now: skip-on-missing.
    #
    # Anchor history: 2026-05-01 tightened to (0.290, 0.395) from
    # (0.280, 0.420) because woba was SIGNAL_NOT_CAPTURED — empirical HR
    # rate climbed 4.5x across quintiles but the wider range only shifted
    # matchup score 2 points. The 105pt woba range now maps to 100 score,
    # steepening the gradient where the actual HR signal lives.
    woba = batter.get("woba_vs_hand")
    if woba is None:
        woba = batter.get("woba")
    if woba is not None and woba > 0:
        scores.append(min_max_scale(woba, 0.290, 0.395))

    # Vegas implied team total — game environment signal. Bundles park,
    # weather, lineup quality, and opposing pitcher into a market-blessed
    # number. Only applied if slate has the data (silently skipped otherwise).
    if (
        slate_ctx
        and batter_team
        and slate_ctx.get("team_total_pct")
        and batter_team in slate_ctx["team_total_pct"]
    ):
        scores.append(slate_ctx["team_total_pct"][batter_team])

    # Phase 1 (2026-05-25): pitch-type archetype matchup sub-signal.
    # Gated by USE_ARSENAL_SUBSIGNAL (default False — additive, no-op
    # until Phase 3 flips it). When on, blended xSLG-vs-arsenal joins
    # the matchup mean. None propagation means a missing arsenal /
    # missing batter splits skip cleanly. Score mapping: 0.350-0.500
    # SLG -> 0-100, matching the league-distribution anchors documented
    # in docs/pitch_type_archetype_design.md (re-tuned in Phase 3).
    if USE_ARSENAL_SUBSIGNAL:
        xslg = _compute_xslg_vs_arsenal(batter, pitcher)
        if xslg is not None:
            scores.append(min_max_scale(xslg, 0.350, 0.500))

    batter_hand = batter.get("bats", "R")
    pitcher_hand = pitcher.get("throws", "R")
    platoon_bonus = 10 if batter_hand != pitcher_hand else 0

    # 2026-05-03 rookie pitcher bonus: pitchers with < 300 career Statcast
    # pitches (or no pitcher_arsenals row) get LEAGUE_AVG_PITCHER stat
    # defaults from `fetch_pitcher_stats_mlb`, which scores them as a
    # middling matchup. Reality: rookie pitchers historically allow ~20%
    # higher HR/9 than their final career rate as the league learns them.
    # The Aaron Judge vs Trey Gibson type spot is a HUGE edge — adding a
    # +15 baseline so batters facing rookies move up the board.
    # `is_rookie` is stamped on the pitcher dict by
    # generate_picks.load_rookie_pitcher_ids(). Missing key (False) = veteran.
    rookie_bonus = ROOKIE_MATCHUP_BONUS if pitcher.get("is_rookie") else 0

    base = float(np.mean(scores)) if scores else 50.0
    return min(100, base + platoon_bonus + rookie_bonus)


def _compute_park_archetype_match(
    today_park_features: list[float] | None,
    batter_archetype_vector: list[float] | None,
) -> float | None:
    """Phase 1 helper: park-archetype match score for today's park.

    Computes L2 distance between the batter's career HR-venue centroid and
    today's park's feature vector (both in standardized 6-D space), then
    maps the distance to 0-100 via the
    [PARK_ARCHETYPE_DIST_NEAR, PARK_ARCHETYPE_DIST_FAR] anchors. Close to
    the centroid -> 100; far away -> 0. Re-tunable in Phase 3 after the
    backtest is run on real backfill data.

    **Returns None** when either input is None (or empty/mismatched
    dimension). None propagation lets score_park skip the archetype term
    cleanly — NOT a league-average fallback. See
    docs/park_archetype_design.md for the rationale (#small-sample-policy).
    """
    if today_park_features is None or batter_archetype_vector is None:
        return None
    if not today_park_features or not batter_archetype_vector:
        return None
    if len(today_park_features) != len(batter_archetype_vector):
        return None

    sq = 0.0
    for a, b in zip(today_park_features, batter_archetype_vector):
        sq += (float(a) - float(b)) ** 2
    dist = sq ** 0.5

    # Inverse mapping: smaller distance -> higher score. min_max_scale
    # would do the opposite, so we flip via the [FAR, NEAR] swap and let
    # clamping handle out-of-range values.
    return min_max_scale(
        PARK_ARCHETYPE_DIST_FAR - dist,
        PARK_ARCHETYPE_DIST_FAR - PARK_ARCHETYPE_DIST_FAR,  # = 0
        PARK_ARCHETYPE_DIST_FAR - PARK_ARCHETYPE_DIST_NEAR,
    )


def score_park(
    batter: dict,
    venue: str,
    park_factors: pd.DataFrame,
    slate_ctx: dict | None = None,
    slate_park_pct: float | None = None,
) -> float:
    """
    Factor 3: Park Factor for HRs.
    Returns 0-100.

    With slate_ctx active, returns within-slate percentile rank for this
    venue (with small L/R adjustment). Without slate_ctx, falls back to
    fixed-anchor 70-130 -> 0-100 scaling.

    Note: park_score is currently weighted 0 in the default config (the
    20-day backfit found near-zero predictive coefficient). Function is
    retained so it can be brought back if future seasons show signal.

    Phase 1 (2026-05-25): park-archetype sub-signal gated by
    USE_PARK_ARCHETYPE (default False — additive, no-op until Phase 3
    flips it). When on, the per-batter centroid-based archetype score
    blends additively with the base handedness-weighted park factor.
    None propagation means a missing batter centroid (small sample) or
    missing today-park features skip cleanly. See
    docs/park_archetype_design.md.

    B16 (2026-05-27): *slate_park_pct* — backtest/refit rescore path.
    When provided (non-None), this value is used directly as the
    handedness-adjusted base park score, bypassing the slate_ctx lookup
    AND the v1 fixed-anchor fallback. Set by backtest_factors.rescore_row
    / refit_weights.rescore_row from the persisted pick_inputs column,
    which captured the same post-handedness value production computed on
    the day. None (default) preserves the legacy live-production path
    byte-for-byte.
    """
    if not venue:
        return 50.0

    # Base score: existing handedness-weighted park-factor logic.
    base_score: float
    # B16: rescore path — use the persisted handedness-adjusted percentile
    # directly. Skips both the slate_ctx lookup and the v1 fallback.
    if slate_park_pct is not None:
        base_score = float(slate_park_pct)
    # Slate-relative path
    elif slate_ctx and slate_ctx.get("active") and venue in slate_ctx.get("park_pct", {}):
        base_pct = slate_ctx["park_pct"][venue]
        if park_factors is not None and not park_factors.empty:
            match = park_factors[park_factors["venue"] == venue]
            if not match.empty:
                row = match.iloc[0]
                if "hr_pf_lhb" in row.index and "hr_pf_rhb" in row.index:
                    bats = batter.get("bats", "R") or "R"
                    lhb = float(row["hr_pf_lhb"])
                    rhb = float(row["hr_pf_rhb"])
                    overall = float(row.get("hr_pf_overall", (lhb + rhb) / 2.0))
                    if overall > 0:
                        if bats == "L":
                            adj = (lhb - overall) / overall
                        elif bats == "R":
                            adj = (rhb - overall) / overall
                        else:
                            adj = 0.0
                        base_pct = max(0, min(100, base_pct + adj * 50))
        base_score = base_pct
    else:
        # Fallback: fixed-anchor scaling (legacy)
        pf = 100.0
        if park_factors is not None and not park_factors.empty:
            match = park_factors[park_factors["venue"] == venue]
            if not match.empty:
                row = match.iloc[0]
                bats = batter.get("bats", "R") or "R"
                if "hr_pf_lhb" in row.index and "hr_pf_rhb" in row.index:
                    lhb = float(row["hr_pf_lhb"])
                    rhb = float(row["hr_pf_rhb"])
                    if bats == "L":
                        pf = lhb
                    elif bats == "R":
                        pf = rhb
                    elif bats == "S":
                        pf = (lhb + rhb) / 2.0
                    else:
                        pf = float(row.get("hr_pf_overall", (lhb + rhb) / 2.0))
                else:
                    pf = float(row.get("hr_park_factor", row.get("hr_pf_overall", 100.0)))

        base_score = min_max_scale(pf, 70, 130)

    # Phase 1 (2026-05-25): park-archetype sub-signal. Gated by
    # USE_PARK_ARCHETYPE (default False — additive, no-op until Phase 3
    # flips it). When on, the archetype score blends additively with
    # base_score via PARK_ARCHETYPE_SUBSIGNAL_WEIGHT. None propagation
    # means a missing batter centroid (small sample) or missing today-park
    # features skip cleanly — base_score is returned unchanged.
    if USE_PARK_ARCHETYPE:
        centroid = batter.get("park_archetype_centroid")
        if centroid is not None:
            from features_v2 import build_park_feature_vector
            today_vec = build_park_feature_vector(venue)
            arch_score = _compute_park_archetype_match(today_vec, centroid)
            if arch_score is not None:
                w = PARK_ARCHETYPE_SUBSIGNAL_WEIGHT
                # Weighted blend: base contributes (1-w), archetype w.
                # When w=0.5 -> equal-mean addition (same pattern as
                # pitch-type's `scores.append(...)` inside score_matchup).
                return float(max(0.0, min(100.0,
                    (1.0 - w) * base_score + w * arch_score)))

    return base_score


def _layoff_dampener(form: float, window_days) -> float:
    """
    Pull a form score toward neutral (50) when the 30-game rate window spans
    an abnormally long calendar period — i.e. the batter missed significant
    time (IL stint) and the "recent" stats are actually stale.

    A 30-game window for an everyday player spans ~36-42 days. Below 55 days
    there is no dampening; from 55d it ramps linearly to a 60% pull toward
    neutral at 90d+ (a window that long is mostly pre-injury data).
    """
    if window_days is None or window_days <= 55:
        return form
    pull = min(0.60, (window_days - 55) / 35.0 * 0.60)
    return form * (1.0 - pull) + 50.0 * pull


# ---------------------------------------------------------------------------
# Form archetype sub-signal (Phase 1 — added 2026-05-26)
# ---------------------------------------------------------------------------
# Sub-signal of score_form that compares today's pre-HR state-of-play vector
# to the batter's own pre-HR centroid (built from their past HRs). L2
# distance -> similarity -> 0-100 score. Strictly additive: gated behind
# USE_FORM_ARCHETYPE (default False), so production scoring is byte-
# identical until Phase 3 enables it.
#
# Centroid features are deliberately ORTHOGONAL to score_form's base inputs
# (recent_hr_10g, recent_iso_30g, ev_trend) — see
# docs/form_archetype_design.md "non-overlap-with-Form-inputs" guardrail
# and the corresponding smoke test.
USE_FORM_ARCHETYPE = False

# Sub-signal weight inside score_form's mean. 1.0 = same weight as each of
# the 3 base terms (equal-mean). Phase 3 backtest may justify a different
# value; ships at 1.0 to keep the Phase-1 math simple.
FORM_ARCHETYPE_SUBSIGNAL_WEIGHT = 1.0

# L2-similarity -> 0-100 anchors (typical observed similarity is 0.30-0.65;
# 0.70+ marks "very strong match to past pre-HR pattern"). Re-tuned in
# Phase 3 against the empirical distribution. See design doc Score mapping.
FORM_ARCHETYPE_SIM_LO = 0.20
FORM_ARCHETYPE_SIM_HI = 0.80


def _compute_form_archetype_match(
    today_state_vector: list[float | None] | None,
    batter_archetype_vector: list[float | None] | None,
) -> float | None:
    """Return the 0-100 archetype-match score, or None if missing inputs.

    Both inputs are positional lists keyed by features_v2.FORM_ARCHETYPE_FEATURES.
    None propagation:
      - either input is None  -> return None (no centroid for this batter,
                                 or no today-state computed -> caller skips)
      - per-slot: if EITHER vector's slot is None for a feature, that
                  feature is dropped from the L2 sum (skip-on-missing per
                  feature, not zero-fill)
      - if no features overlap -> return None (no information to compare)

    Distance -> similarity: `sim = 1 / (1 + L2)`, then mapped to 0-100 via
    min_max_scale(sim, FORM_ARCHETYPE_SIM_LO, FORM_ARCHETYPE_SIM_HI).

    No league-average fallback — by design. A batter without a centroid
    (FORM_ARCHETYPE_MIN_HRS not met) is honestly missing this signal;
    pretending he matches a "league archetype" would be the same provenance
    bug the 2026-05-02 audit fixed across compute_slate_context.
    """
    if today_state_vector is None or batter_archetype_vector is None:
        return None
    if len(today_state_vector) != len(batter_archetype_vector):
        return None

    sq_diffs: list[float] = []
    for a, b in zip(today_state_vector, batter_archetype_vector):
        if a is None or b is None:
            continue
        try:
            sq_diffs.append(float(a - b) ** 2)
        except (TypeError, ValueError):
            continue

    if not sq_diffs:
        return None

    # NOTE: L2 is feature-scale-sensitive. Phase 2 will z-score the input
    # vectors before passing them in here. Phase 1 ships raw L2 because the
    # math is verifiable from a fresh read of this function.
    l2 = float(np.sqrt(sum(sq_diffs)))
    sim = 1.0 / (1.0 + l2)
    return min_max_scale(sim, FORM_ARCHETYPE_SIM_LO, FORM_ARCHETYPE_SIM_HI)


def score_form(batter: dict) -> float:
    """
    Factor 4: Recent form, on split game-count windows (rebuilt 2026-05-19,
    AVG term dropped 2026-05-26 per B11).
    Returns 0-100.

      - recent_hr_10g    HR over the last ~10 games — HRs are lumpy, short window
      - recent_iso_30g   ISO over the last ~30 games — rate stat, bigger sample
      - ev_trend         real exit-velocity trend vs season (mph). Phase 2:
                         populated by the nightly Statcast ETL; None until then
                         and simply skipped.

    B11 (2026-05-26): dropped recent_avg_30g. `backtest_form_anchors.py` showed
    on 3 sample sizes (90 / 148 / 188 dates) that the AVG term is net-noise for
    HR prediction — dropping it lifts AUC +0.018 consistently. Mechanism: AVG
    mostly captures singles + groundballs falling in; ISO already covers the
    power dimension; feast-or-famine power hitters (Bader 5/23 grand slam,
    Form 35.1 under the old formula) have lower AVG by definition, so the AVG
    term anti-correlates with the HR signal we want. Column stays in
    pick_inputs so backtest replay of pre-B11 dates remains possible.

    Phase 1 archetype sub-signal (2026-05-26): when USE_FORM_ARCHETYPE is True
    AND both batter_archetype_vector + today_state_vector are present on the
    batter dict, an L2-distance similarity score joins the mean. None
    propagates cleanly — a batter with <FORM_ARCHETYPE_MIN_HRS career HRs
    has no centroid and the sub-signal is skipped (Form falls back to base
    inputs only). Strictly additive; flag-off behavior is byte-identical
    to pre-Phase-1.

    None vs 0: a None input is SKIPPED (no data); a real 0 is scored honestly.
    Score is the mean of whatever was measured, then run through the long-rest
    dampener (stale 30-game window -> blend toward neutral).
    """
    scores: list[tuple[float, float]] = []  # (weight, value) — same shape as backtest_form_anchors

    recent_hr = batter.get("recent_hr_10g")
    if recent_hr is not None:
        scores.append((1.0, min_max_scale(recent_hr, 0, 5)))

    recent_iso = batter.get("recent_iso_30g")
    if recent_iso is not None and recent_iso > 0:
        scores.append((1.0, min_max_scale(recent_iso, 0.100, 0.300)))

    ev_trend = batter.get("ev_trend")
    if ev_trend is not None:
        scores.append((1.0, min_max_scale(ev_trend, -3.0, 3.0)))

    # Phase 1 (2026-05-26): form-archetype sub-signal. Gated by
    # USE_FORM_ARCHETYPE (default False — additive, no-op until Phase 3
    # flips it). When on, the L2-similarity score blends into the mean
    # at weight FORM_ARCHETYPE_SUBSIGNAL_WEIGHT. None propagation means
    # a missing centroid (batter <MIN_HRS) or missing today-state skips
    # cleanly — Form falls back to the base 3-input mean.
    if USE_FORM_ARCHETYPE:
        archetype_score = _compute_form_archetype_match(
            batter.get("form_archetype_today_vector"),
            batter.get("form_archetype_centroid"),
        )
        if archetype_score is not None:
            scores.append((FORM_ARCHETYPE_SUBSIGNAL_WEIGHT, archetype_score))

    if not scores:
        return 50.0
    total_w = sum(w for w, _ in scores)
    form = sum(w * v for w, v in scores) / total_w
    return _layoff_dampener(form, batter.get("recent_window_days"))


def score_lineup_position(batting_order) -> float:
    """
    Factor 6: Lineup position (AB opportunity).
    Returns 0-100.

    Based on real MLB AB-per-game averages by batting order position:
      1: 4.7 AB/G   2: 4.6   3: 4.5   4: 4.4   5: 4.2
      6: 4.0   7: 3.7   8: 3.4   9: 3.2
    """
    SCORES = {
        1: 85, 2: 82, 3: 78, 4: 75, 5: 65,
        6: 58, 7: 48, 8: 42, 9: 38,
    }

    if batting_order is None:
        return 35.0
    if isinstance(batting_order, int) and 1 <= batting_order <= 9:
        return float(SCORES[batting_order])
    if str(batting_order) in ("bench", "roster_only"):
        return 15.0
    # Audit LOW: fallthrough handles unexpected `batting_order` values
    # ("DH", 10+, etc.). In production these never reach here —
    # generate_picks.score_live_slate emits only int 1-9, "bench",
    # "roster_only", or None. Logging instead of silently returning 35
    # would surface the assumption breaking. Kept as 35.0 for now to
    # preserve daily-run resilience; any new caller should be updated
    # to feed one of the documented inputs.
    return 35.0


def score_temperature(temp_f: float) -> float:
    """
    Piecewise temperature -> 0-100 score.

    Anchor curve sourced from the empirical HR-rate-vs-temperature
    relationship in the historical_calibration table (see
    `temp_humidity_heatmap` in export_site_data and the diagnostic
    Performance tab → Temp × Humidity Heatmap). Hand-tuned so that:
      - ≤40°F (frigid)   → ~25 (suppressed carry)
      - 68°F (neutral)   → 50  (anchor for "average" night)
      - 95°F (hot+humid) → 72  (peak carry per Statcast distance models)
      - ≥100°F           → 78  (asymptote — beyond which player fatigue
                                offsets the air-density gain)

    Score is fed as one input into score_weather AND into
    compute_slate_context's percentile-ranked weather_pct (which
    already corrects for slate-specific temp distributions). Use the
    slate-percentile path when slate_ctx is active — anchors only
    matter on the v1 fallback.

    Effective range on a typical April-October MLB slate: 50-65 (most
    games are 60-85°F outdoors). The wider anchor table covers Marlins
    Park summers and April Coors snow games at the tails.
    """
    anchors = [
        (40, 25),
        (50, 35),
        (60, 44),
        (68, 50),
        (75, 55),
        (85, 63),
        (95, 72),
        (100, 78),
    ]
    if temp_f <= anchors[0][0]:
        return float(anchors[0][1])
    if temp_f >= anchors[-1][0]:
        return float(anchors[-1][1])
    for (t0, s0), (t1, s1) in zip(anchors, anchors[1:]):
        if t0 <= temp_f <= t1:
            frac = (temp_f - t0) / (t1 - t0)
            return s0 + frac * (s1 - s0)
    return 50.0


def _angular_diff(a: float, b: float) -> float:
    """Smallest signed angle between two bearings (degrees). Result in -180..180."""
    d = (b - a) % 360
    return d if d <= 180 else d - 360


def score_wind(
    wind_mph: float,
    wind_dir_from: float | None,
    venue: str,
    batter_hand: str = "R",
) -> float:
    """
    Wind scoring relative to park orientation and batter handedness.

    wind_dir_from: compass direction the wind is COMING FROM (meteorological).
    venue: canonical venue name -> looks up CF bearing from PARK_CF_BEARING.
    batter_hand: "L", "R", or "S" (switch).

    LHB pull to RF; RHB pull to LF; switch averages both.
    """
    if wind_dir_from is None or wind_mph < 2:
        return 50.0

    cf_bearing = PARK_CF_BEARING.get(venue, 0)
    wind_to = (wind_dir_from + 180) % 360

    if batter_hand == "L":
        target = (cf_bearing + 45) % 360
    elif batter_hand == "R":
        target = (cf_bearing - 45) % 360
    else:
        rf_target = (cf_bearing + 45) % 360
        lf_target = (cf_bearing - 45) % 360
        rf_align = np.cos(np.radians(_angular_diff(wind_to, rf_target)))
        lf_align = np.cos(np.radians(_angular_diff(wind_to, lf_target)))
        alignment = (rf_align + lf_align) / 2
        speed_factor = min(1.0, wind_mph / 15)
        return 50 + alignment * 25 * speed_factor

    angle_diff = _angular_diff(wind_to, target)
    alignment = np.cos(np.radians(angle_diff))
    speed_factor = min(1.0, wind_mph / 15)

    return 50 + alignment * 25 * speed_factor


def score_humidity(humidity_pct: float | None) -> float:
    """
    Humidity -> 0-100 score.
    Humid air carries baseballs farther; mild linear boost.
    """
    if humidity_pct is None:
        return 50.0
    h = max(0, min(100, humidity_pct))
    return 35 + h * 0.30


def score_weather(
    weather: dict,
    venue: str = "",
    batter_hand: str = "R",
    slate_ctx: dict | None = None,
    game_pk: int | None = None,
    slate_weather_pct: float | None = None,
) -> float:
    """
    Factor 5: Weather conditions (temperature + wind + humidity).
    Returns 0-100.

    With slate_ctx active and a game_pk match, blends:
      - 60% within-slate base-quality percentile (temp + speed + humidity)
      - 40% per-batter wind-alignment score (handedness-specific)

    Without slate_ctx, falls back to fixed-anchor blend.

    B16 (2026-05-27): *slate_weather_pct* — backtest/refit rescore path.
    When provided (non-None), this value replaces the slate_ctx lookup
    and the function blends it 60/40 with wind_score (computed at score
    time from the raw weather dict, same as the live path). The v1
    fixed-anchor fallback is bypassed when the kwarg is set, even if
    slate_ctx is None. Domes still short-circuit to 50.0. None (default)
    preserves the legacy live-production path byte-for-byte.
    """
    if weather.get("dome", False):
        return 50.0

    wind_mph = weather.get("wind_mph", 5) or 0
    wind_dir = weather.get("wind_direction_deg", None)
    wind_score = score_wind(wind_mph, wind_dir, venue, batter_hand)

    # B16: rescore path — use the persisted slate percentile directly.
    # The 60/40 blend with wind_score matches production's slate_ctx path
    # at score_batters.py:1376.
    if slate_weather_pct is not None:
        return float(slate_weather_pct) * 0.60 + wind_score * 0.40

    if (
        slate_ctx
        and slate_ctx.get("active")
        and game_pk is not None
        and game_pk in slate_ctx.get("weather_pct", {})
    ):
        base_pct = slate_ctx["weather_pct"][game_pk]
        return base_pct * 0.60 + wind_score * 0.40

    # Failed or missing forecast. get_weather's placeholder (68F, 5 mph from
    # due north) carries no humidity; scoring it invents a wind direction.
    if any(weather.get(k) is None
           for k in ("temperature_f", "wind_mph", "humidity_pct")):
        return 50.0

    # Fallback: fixed-anchor blend
    temp = weather.get("temperature_f", 68)
    temp_score = score_temperature(temp)

    humidity = weather.get("humidity_pct", None)
    humidity_score = score_humidity(humidity)

    return temp_score * 0.45 + wind_score * 0.35 + humidity_score * 0.20


# ---------------------------------------------------------------------------
# Composite scoring
# ---------------------------------------------------------------------------

def compute_composite(
    batter: dict,
    pitcher: dict,
    venue: str,
    weather: dict,
    park_factors: pd.DataFrame,
    config_name: str = "default",
    victim_profile: dict | None = None,
    pitcher_profile: dict | None = None,
    batting_order: int | str | None = None,
    slate_ctx: dict | None = None,
    game_pk: int | None = None,
) -> dict:
    """
    Compute composite score for a single batter.
    Returns dict with factor scores and weighted composite.

    *slate_ctx* — optional pre-computed slate context. When provided,
    park/weather/matchup-vulnerability scoring uses within-slate percentile
    rankings instead of fixed-anchor scaling.
    """
    weights = WEIGHT_CONFIGS[config_name]

    power = score_power(batter)

    batter_team = batter.get("team", "")

    if victim_profile is not None and pitcher_profile is not None:
        from pitcher_profile import score_matchup_v2
        matchup = score_matchup_v2(
            batter, pitcher, victim_profile, pitcher_profile,
            slate_ctx=slate_ctx,
            batter_team=batter_team,
        )
        matchup_version = "v2"
    else:
        matchup = score_matchup(
            batter, pitcher,
            slate_ctx=slate_ctx,
            batter_team=batter_team,
        )
        matchup_version = "v1"

    # Audit HIGH #5: stamp which optional signals were active for this pick.
    # Cross-day stratification matters because availability varies — e.g.,
    # a day without VEGAS_ODDS_API_KEY produces a 2/3-signal blend while a
    # day with it produces 3/4. Backtest_factors / refit_weights training
    # over a mixed window otherwise treats them as the same composite scale.
    #
    # NOTE: this duplicates the availability checks inside score_matchup
    # / score_matchup_v2. If the signal-blend logic in those functions
    # changes, update this list to match. Keeping it here (rather than
    # making the score functions return a tuple) preserves the existing
    # call signatures used by backtest_factors, factor_diagnostics, and
    # the smoke tests.
    matchup_signals_used = ["vuln"]
    if matchup_version == "v2":
        matchup_signals_used.append("sim")
    if (slate_ctx and batter_team
            and slate_ctx.get("team_total_pct")
            and batter_team in slate_ctx["team_total_pct"]):
        matchup_signals_used.append("total")
    woba_for_check = batter.get("woba_vs_hand")
    if woba_for_check is None:
        woba_for_check = batter.get("woba")
    if woba_for_check is not None and woba_for_check > 0:
        matchup_signals_used.append("woba")

    park = score_park(batter, venue, park_factors, slate_ctx=slate_ctx)
    form = score_form(batter)

    batter_hand = batter.get("bats", "R") or "R"
    weather_score = score_weather(
        weather, venue=venue, batter_hand=batter_hand,
        slate_ctx=slate_ctx, game_pk=game_pk,
    )

    lineup = score_lineup_position(batting_order)

    composite = (
        weights["power"] * power
        + weights["matchup"] * matchup
        + weights["park"] * park
        + weights["form"] * form
        + weights["weather"] * weather_score
        + weights.get("lineup", 0) * lineup
    )

    # 2026-06-02 (A1): the 2026-05-03 `composite += 0.05 * park` additive
    # bonus was REMOVED here. Park returned as a 0.04 weighted factor in
    # WEIGHT_CONFIGS["default"] (see the weighted sum above), so within-slate
    # park signal now lives inside the weighted mean — no separate additive.
    # Do not re-add: park-counted-twice (weight + additive) was exactly the
    # redundancy A1 closed. See WEIGHT_REFIT_LOG.md 2026-06-02.

    # 2026-05-04 platoon dampener: multiplicative haircut for batters
    # who don't start every game. The model otherwise treats Cortes
    # (~75% play rate, platoon hitter) the same as a daily starter with
    # identical stats, even though Cortes is more likely to be late-
    # scratched or pulled mid-game when the matchup flips. Floor at
    # 0.90 (max 10% reduction) so platoon bats stay visible but slip
    # a few ranks. See _platoon_dampener() docstring for the formula.
    # Applied AFTER the park bonus so the dampener scales the entire
    # composite (including the bonus) — keeps the multiplicative
    # interpretation clean.
    #
    # `slate_max_games` is plumbed via slate_ctx — score_live_slate +
    # score_untiered_starters compute it once per slate (the highest
    # `games` count in the day's batter pool — daily-starter benchmark).
    # When unavailable (offline / pre-slate-context paths), the helper
    # returns 1.0 and this is a no-op.
    slate_max_games = (slate_ctx or {}).get("max_games")
    composite *= _platoon_dampener(batter.get("games"), slate_max_games)

    # Snapshot all raw inputs that fed each factor — used by load_picks_to_db
    # to populate pick_inputs so the dashboard's per-factor decomposition
    # charts can compare HR hitters vs misses on each underlying signal.
    pf_overall = None
    if park_factors is not None and not park_factors.empty and venue:
        pf_match = park_factors[park_factors["venue"] == venue]
        if not pf_match.empty:
            row = pf_match.iloc[0]
            pf_overall = float(row.get("hr_pf_overall", row.get("hr_park_factor", 100)))

    archetype_sim = None
    if victim_profile is not None and pitcher_profile is not None:
        try:
            from pitcher_profile import archetype_similarity
            archetype_sim = archetype_similarity(victim_profile, pitcher_profile)
        except Exception:
            archetype_sim = None

    # Vegas team total — two distinct values:
    #   *_pct: slate-relative percentile rank 0-100 — this feeds the
    #          matchup score. compute_slate_context normalizes raw run
    #          totals to a percentile so they're commensurate with the
    #          other matchup signals.
    #   *_raw: the actual implied team total in runs (4.5, 5.2, etc.)
    #          — pure diagnostic value, doesn't feed any score.
    # Both persist to pick_inputs as of 2026-05-03 (the *_pct column was
    # previously named `vegas_implied_total`, which was misleading
    # because it stored a percentile not runs — renamed in the same PR).
    vegas_total_pct = None
    vegas_total_raw = None
    if slate_ctx and batter_team:
        vegas_total_pct = slate_ctx.get("team_total_pct", {}).get(batter_team)
        vegas_total_raw = slate_ctx.get("team_total_raw", {}).get(batter_team)

    # B16 (2026-05-27): persist the slate percentile values that fed
    # park / weather / matchup. Without these, backtest_factors.rescore_row
    # and refit_weights.rescore_row had to recompute slate-relative
    # percentiles from a non-existent today's-slate context, fell back to
    # the v1 anchored formulas, and trained refit weights on scores that
    # didn't match what production composited. Persisting at INSERT time
    # lets the rescore path pass these as kwargs to the score_* functions
    # so historical rescoring is byte-identical to production. NULL when
    # the slate context didn't cover this row (e.g., dome game has no
    # weather_pct, offline simulation has no slate_ctx) — rescore falls
    # through to the legacy path in that case.
    slate_park_pct_snap: float | None = None
    slate_weather_pct_snap: float | None = None
    slate_pitcher_vulnerability_pct_snap: float | None = None
    if slate_ctx and slate_ctx.get("active"):
        # Park: compute the post-handedness-adjusted value (matches
        # score_park's slate-relative path). Persisting the
        # already-adjusted value means score_park can use it directly
        # as base_score on the rescore path without needing to look up
        # park_factors again — the handedness adjustment is encoded.
        park_pct_map = slate_ctx.get("park_pct", {})
        if venue and venue in park_pct_map:
            base_pct = park_pct_map[venue]
            if park_factors is not None and not park_factors.empty:
                pf_row_match = park_factors[park_factors["venue"] == venue]
                if not pf_row_match.empty:
                    pf_row = pf_row_match.iloc[0]
                    if "hr_pf_lhb" in pf_row.index and "hr_pf_rhb" in pf_row.index:
                        bats = batter.get("bats", "R") or "R"
                        lhb = float(pf_row["hr_pf_lhb"])
                        rhb = float(pf_row["hr_pf_rhb"])
                        overall = float(pf_row.get("hr_pf_overall", (lhb + rhb) / 2.0))
                        if overall > 0:
                            if bats == "L":
                                adj = (lhb - overall) / overall
                            elif bats == "R":
                                adj = (rhb - overall) / overall
                            else:
                                adj = 0.0
                            base_pct = max(0, min(100, base_pct + adj * 50))
            slate_park_pct_snap = float(base_pct)

        # Weather: the game-level base percentile (compute_slate_context
        # only enters games with non-None temp/wind/humidity, so domes /
        # missing-data games stay NULL here; score_weather's dome
        # short-circuit and v1 fallback handle those at rescore time).
        weather_pct_map = slate_ctx.get("weather_pct", {})
        if game_pk is not None and game_pk in weather_pct_map:
            slate_weather_pct_snap = float(weather_pct_map[game_pk])

        # Pitcher vulnerability: the within-slate composite that
        # score_matchup / score_pitcher_vulnerability use. Pitchers with
        # <2 measured signals are skipped from pitcher_pct by
        # compute_slate_context (which is correct — they take the v1
        # fallback in score_matchup), so the snapshot stays NULL for them.
        pitcher_pct_map = slate_ctx.get("pitcher_pct", {})
        pname_snap = pitcher.get("name", "")
        if pname_snap and pname_snap in pitcher_pct_map:
            slate_pitcher_vulnerability_pct_snap = float(pitcher_pct_map[pname_snap])

    inputs_snapshot = {
        # Power
        "barrel_pct":              batter.get("barrel_pct"),
        "exit_velo":               batter.get("exit_velo"),
        "hr_fb_pct":               batter.get("hr_fb_pct"),
        "iso":                     batter.get("iso"),
        "xwoba_contact":           batter.get("xwoba_contact"),
        "pull_fb_pct":             batter.get("pull_fb_pct"),
        # B6a (2026-05-21): rolling 14d quality-contact. Persisted to
        # pick_inputs regardless of USE_RECENT_STATCAST_BLEND so backfills
        # and refits can use them.
        "recent_barrel_real_14d":  batter.get("recent_barrel_real_14d"),
        "recent_xwoba_contact_14d": batter.get("recent_xwoba_contact_14d"),
        "recent_iso_14d":          batter.get("recent_iso_14d"),
        # Form (rebuilt 2026-05-19 — split game-count windows, honest names)
        "recent_hr_10g":           batter.get("recent_hr_10g"),
        "recent_iso_30g":          batter.get("recent_iso_30g"),
        "recent_avg_30g":          batter.get("recent_avg_30g"),
        "recent_window_days":      batter.get("recent_window_days"),
        "ev_trend":                batter.get("ev_trend"),
        # Matchup — pitcher
        "pitcher_hr_per_9":        pitcher.get("hr_per_9"),
        "pitcher_era":             pitcher.get("era"),
        "pitcher_hh_pct":          pitcher.get("hard_hit_pct_allowed"),
        "pitcher_k_per_9":         pitcher.get("k_per_9"),
        "pitcher_fb_pct_allowed":  pitcher.get("fb_pct_allowed"),
        # Pitcher recency (added 2026-05-13). Blended 60/40 with
        # pitcher_hr_per_9 inside score_pitcher_vulnerability when
        # recent_starts_21d >= 2. Persisted as its own input column so the
        # next refit can learn an independent coefficient.
        # B4 (2026-05-21): + recent ERA + recent K/9 (same gameLog payload).
        "pitcher_recent_hr9_21d":     pitcher.get("recent_hr9_21d"),
        "pitcher_recent_starts_21d":  pitcher.get("recent_starts_21d"),
        "pitcher_recent_era_21d":     pitcher.get("recent_era_21d"),
        "pitcher_recent_k9_21d":      pitcher.get("recent_k9_21d"),
        # Matchup — batter / game
        # NOTE on woba_vs_hand: this can be a synthetic estimate when the
        # batter dict came from MLB Stats API splits via _splits_to_batters
        # (uses 0.7*OBP + 0.3*SLG, not real wOBA weights). Audit MED flag.
        "woba_vs_hand":            batter.get("woba_vs_hand", batter.get("woba")),
        "archetype_similarity":    archetype_sim,
        # Renamed 2026-05-03: vegas_implied_total -> vegas_team_total_pct
        # (it always stored a 0-100 percentile, not runs). The actual
        # implied run total now persists alongside as vegas_team_total_raw.
        "vegas_team_total_pct":    vegas_total_pct,
        "vegas_team_total_raw":    vegas_total_raw,
        "platoon_advantage":       1 if batter_hand != pitcher.get("throws", "R") else 0,
        # Park
        "hr_park_factor":          pf_overall,
        # Weather
        "temperature_f":           weather.get("temperature_f"),
        "wind_mph":                weather.get("wind_mph"),
        "wind_direction_deg":      weather.get("wind_direction_deg"),
        "humidity_pct":            weather.get("humidity_pct"),
        "is_dome":                 1 if weather.get("dome") else 0,
        # Lineup
        "batting_order":           batting_order if isinstance(batting_order, int) else None,
        # Handedness (added 2026-05-03 — diagnostic value for platoon analysis)
        "bats":                    batter_hand,
        "throws":                  pitcher.get("throws"),
        # Provenance (added 2026-05-03)
        # weather["_source"] is set by fetch_daily_data.get_weather; missing
        # only on legacy code paths that pre-date the source-stamping change.
        "weather_source":          weather.get("_source"),
        # batter["_barrel_pct_source"] is set wherever barrel_pct gets its
        # value: "synthetic_hr_per_pa" (default from MLB splits),
        # "season_batting_fallback" (DB overwrite when synthetic was 0),
        # or "career_shrunk" (when career-prior shrinkage modified it).
        "barrel_pct_source":       batter.get("_barrel_pct_source"),
        # 2026-05-04: lineup_source — where this batter's batting_order
        # came from. Set by generate_picks at scoring time:
        #   "posted"            — statsapi schedule?hydrate=lineups (today)
        #   "recent:YYYY-MM-DD" — team's last posted lineup before today
        #   "roster_fallback"   — bdfed alphabetical roster (last resort)
        #   None                — pre-PR-33 code path or missing data
        # Surfaces on the dashboard Topps modal as a "📋 from {date}"
        # badge when source is "recent:*", so we know when to discount
        # the lineup-derived signals (lineup_score, score_lineup_position).
        "lineup_source":           batter.get("_lineup_source"),
        # B8 (2026-05-20): outcomes-cumulative season HR. Authoritative
        # source for score_power's SEASON_HR_FLOOR_TIERS lookup. Set on the
        # batter dict by generate_picks.load_season_hr_lookup; persisted
        # here so backtest_factors.rescore_row can apply the same floor.
        "season_hr":               batter.get("season_hr"),
        # 2026-09-07: PA behind the synthetic power inputs (small-sample
        # shrink input). Live tier dict `pa` (season-to-date or the
        # cur+prior blend); T4 stubs carry season_batting.pa.
        "power_sample_pa":         (batter.get("power_sample_pa")
                                    if batter.get("power_sample_pa") is not None
                                    else batter.get("pa")),
        # Phase 2 (2026-05-25): pitch-type archetype matchup sub-signal
        # inputs. Set by fetch_batter_pitch_type_splits via generate_picks;
        # persist here so backtest_arsenal_inputs.py can replay variants
        # off pick_inputs without re-pulling Statcast.
        "fb_slg":                  batter.get("fb_slg"),
        "fb_pa":                   batter.get("fb_pa"),
        "br_slg":                  batter.get("br_slg"),
        "br_pa":                   batter.get("br_pa"),
        "os_slg":                  batter.get("os_slg"),
        "os_pa":                   batter.get("os_pa"),
        # Phase 2 form-archetype (2026-05-26): persist the per-batter
        # centroid so backtest_factors.rescore_row can replay archetype-match
        # scores from pick_inputs without touching batter_form_archetype again.
        # None+skip when no row for (batter, date, window).
        "form_archetype_centroid_json": batter.get("form_archetype_centroid_json"),
        "form_archetype_window":        batter.get("form_archetype_window"),
        "form_archetype_n_hrs":         batter.get("form_archetype_n_hrs"),
        # B16 (2026-05-27): slate-relative percentile snapshots that fed
        # score_park / score_weather / score_matchup. Computed above from
        # slate_ctx; NULL when the slate-relative path wasn't active for
        # this row (offline sim, dome game weather, pitcher with <2
        # signals, etc.). backtest_factors / refit_weights rescore_row
        # pass these as kwargs to make historical rescoring byte-identical
        # to production. See BACKLOG.md B16.
        "slate_park_pct":                  slate_park_pct_snap,
        "slate_weather_pct":               slate_weather_pct_snap,
        "slate_pitcher_vulnerability_pct": slate_pitcher_vulnerability_pct_snap,
    }

    return {
        "name": batter.get("name", "Unknown"),
        "team": batter.get("team", ""),
        "bats": batter_hand,
        "venue": venue,
        "power_score": round(power, 1),
        "matchup_score": round(matchup, 1),
        "park_score": round(park, 1),
        "form_score": round(form, 1),
        "weather_score": round(weather_score, 1),
        "lineup_score": round(lineup, 1),
        "batting_order": batting_order,
        "composite": round(composite, 1),
        "config": config_name,
        "matchup_version": matchup_version,
        # Audit HIGH #5: list of which matchup signals were available for
        # this pick. ["vuln"] = pure HR/9-style vulnerability only;
        # adds "sim" (archetype) when v2; "total" when Vegas data live;
        # "woba" when batter's wOBA vs hand is measurable. Backtest /
        # refit can stratify training/eval on this to keep cross-day
        # comparisons honest. Future: persist to pick_inputs as a TEXT
        # column once we want refit_weights to filter on it directly.
        "matchup_signals_used": matchup_signals_used,
        "inputs": inputs_snapshot,
    }


def score_all_batters(batters, pitchers, games, weather_data, park_factors, config_name="default"):
    """Score all batters for a given day. Returns sorted list (highest composite first)."""
    results = []
    for batter in batters:
        game_pk = batter.get("game_pk")
        venue = batter.get("venue", "")
        pitcher = pitchers.get(batter.get("opposing_pitcher_id"), {})
        weather = weather_data.get(game_pk, {})
        score = compute_composite(batter, pitcher, venue, weather, park_factors, config_name)
        score["game_pk"] = game_pk
        score["player_id"] = batter.get("player_id")
        results.append(score)
    results.sort(key=lambda x: x["composite"], reverse=True)
    return results


def select_top_picks(scored, n=8, max_per_game=2, min_score=0):
    """Select top N picks with diversification constraint. Max 2 batters from same game."""
    picks = []
    game_counts = {}
    seen_names = set()
    for batter in scored:
        if len(picks) >= n:
            break
        if batter["composite"] < min_score:
            continue
        name = batter.get("name", "")
        if name in seen_names:
            continue
        gp = batter.get("game_pk")
        if game_counts.get(gp, 0) >= max_per_game:
            continue
        picks.append(batter)
        seen_names.add(name)
        game_counts[gp] = game_counts.get(gp, 0) + 1
    return picks


def main():
    parser = argparse.ArgumentParser(description="Score batters for HR parlay")
    parser.add_argument("--date", required=True, help="Date (YYYY-MM-DD)")
    parser.add_argument("--config", default="default", choices=WEIGHT_CONFIGS.keys())
    parser.add_argument("--top", type=int, default=8, help="Number of picks")
    parser.add_argument("--output", default=None, help="Output JSON path")
    args = parser.parse_args()

    from etl.db import DATA_DIR  # single anchor (B26)
    data_file = DATA_DIR / f"daily_{args.date}.json"

    if not data_file.exists():
        print(f"No data file found for {args.date}. Run fetch_daily_data.py first.")
        sys.exit(1)

    with open(data_file) as f:
        data = json.load(f)

    print(f"Scoring batters for {args.date} with config '{args.config}'")
    print(f"Games: {len(data['games'])}")
    print(f"Config weights: {WEIGHT_CONFIGS[args.config]}")


if __name__ == "__main__":
    main()
