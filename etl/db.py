#!/usr/bin/env python3
"""
db.py — SQLite database layer for Daily HR Bet.

Single-file database storing all data needed for scoring:
  - batter_hr_events: every HR a batter has hit (Statcast pitch-level)
  - pitcher_arsenals: pitch mix, velocity, spin per pitcher per season
  - victim_profiles: pre-computed batter victim archetype vectors
  - daily_slate: each day's games, lineups, pitchers, weather
  - daily_lineup: confirmed lineup entries per game
  - daily_picks: model predictions with all factor scores
  - outcomes: what actually happened (HR counts per batter per game)
  - etl_log: tracks what's been fetched and when

Usage:
    from etl.db import get_db, create_tables

    db = get_db()
    create_tables(db)
"""

import os
import sqlite3
from pathlib import Path

# Default database location.
#
# Resolve the canonical DB from the HR_BETS_DB environment variable first
# (cwd / worktree-independent), and fall back to the repo-relative
# sibling-of-project path only when the env var is unset. The relative
# fallback stays correct on GitHub Actions and the local *main* checkout
# (<project_parent>/data/hr_bets.db). The env var is what fixes local
# *worktree* runs: from a worktree, __file__'s .parent.parent.parent lands
# in `.claude\worktrees\data\`, a stray copy that silently diverged from
# canonical — the root cause of B16's slate_pct backfill never landing on
# the real DB (B24). One-time dev setup (PowerShell, run once per machine):
#   setx HR_BETS_DB "C:\dev\Claude\Projects\data\hr_bets.db"
DB_PATH = (Path(os.environ["HR_BETS_DB"]) if os.environ.get("HR_BETS_DB")
           else Path(__file__).parent.parent.parent / "data" / "hr_bets.db")
DB_DIR = DB_PATH.parent  # retained for back-compat with importers of DB_DIR

# B26 (2026-06-02): shared path anchors, derived from the SAME canonical root
# as DB_PATH so no script resolves a non-canonical data / cache / results
# location from any cwd (worktree included). With HR_BETS_DB set these are
# worktree-independent; with it unset they fall back to the repo-sibling
# layout that the Linux/main checkout + GitHub Actions rely on — that fallback
# is a hard portability constraint, do NOT change it. Importers replace their
# ad-hoc relative `.parent`-count path math with these shared names, so there
# is exactly ONE place that computes them.
DATA_DIR = DB_DIR                          # <root>/data        (DB + caches live here)
CACHE_DIR = DATA_DIR / "cache"             # <root>/data/cache  (API/Statcast caches)
RESULTS_DIR = DATA_DIR.parent / "results"  # <root>/results     (sibling of data/; picks_<DATE>.json)

# SITE_DATA_DIR is the ONE anchor that is intentionally NOT canonical: the
# dashboard's exported JSON is committed to the repo and deployed from the
# checkout, so it must stay REPO-relative (worktree-local) — the opposite of
# DB_PATH. Derived from this file's location, never from HR_BETS_DB, so an
# export from a worktree lands in that worktree's tree to be committed.
_REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_DATA_DIR = _REPO_ROOT / "mlb_hr_bet_site" / "data"


def get_db(db_path: Path | str | None = None) -> sqlite3.Connection:
    """
    Get a SQLite connection with WAL mode enabled.
    WAL allows concurrent reads while the ETL writes.

    Path resolution:
      - db_path given (explicit): use it, creating parent dirs + an empty
        DB file if absent. This is the bootstrap / backfill path — callers
        that pass --db to target a throwaway or alternate DB rely on
        create-on-demand, so it is preserved.
      - db_path is None (the default): use the canonical DB_PATH and FAIL
        LOUD with FileNotFoundError if it doesn't exist, rather than
        silently mkdir+creating a stray empty DB. A missing canonical DB
        means the caller is in a worktree without HR_BETS_DB set, or hasn't
        pulled from R2 — both are operator errors we want surfaced, not
        papered over with an empty DB the pipeline then writes picks into
        (B24).
    """
    if db_path is None:
        path = DB_PATH
        if not path.exists():
            raise FileNotFoundError(
                f"canonical DB not found at {DB_PATH}; set HR_BETS_DB or run "
                f"from the main checkout"
            )
    else:
        path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row  # dict-like access on rows
    return conn


def create_tables(conn: sqlite3.Connection):
    """Create all tables if they don't exist. Safe to call repeatedly."""

    conn.executescript("""
    -- ================================================================
    -- Statcast HR events per batter (nightly ETL)
    -- ================================================================
    CREATE TABLE IF NOT EXISTS batter_hr_events (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        batter_id       INTEGER NOT NULL,
        batter_name     TEXT,
        pitcher_id      INTEGER NOT NULL,
        pitcher_name    TEXT,
        game_date       TEXT NOT NULL,
        game_pk         INTEGER,
        p_throws        TEXT,           -- R/L
        pitch_type      TEXT,           -- FF, SL, CH, etc.
        release_speed   REAL,
        release_spin    REAL,
        release_ext     REAL,
        launch_speed    REAL,
        launch_angle    REAL,
        hit_distance    REAL,
        fetched_at      TEXT DEFAULT (datetime('now')),
        UNIQUE(batter_id, game_date, pitcher_id, pitch_type, release_speed)
    );

    CREATE INDEX IF NOT EXISTS idx_hr_events_batter
        ON batter_hr_events(batter_id);
    CREATE INDEX IF NOT EXISTS idx_hr_events_pitcher
        ON batter_hr_events(pitcher_id);
    CREATE INDEX IF NOT EXISTS idx_hr_events_date
        ON batter_hr_events(game_date);

    -- ================================================================
    -- Pitcher arsenal profiles (nightly ETL, 7-day refresh)
    -- ================================================================
    CREATE TABLE IF NOT EXISTS pitcher_arsenals (
        pitcher_id      INTEGER NOT NULL,
        season          INTEGER NOT NULL,
        pitcher_name    TEXT,
        avg_fb_velo     REAL,
        fb_usage_pct    REAL,
        breaking_pct    REAL,
        offspeed_pct    REAL,
        avg_fb_spin     REAL,
        avg_extension   REAL,
        p_throws        TEXT,
        total_pitches   INTEGER,
        source          TEXT,           -- 'statcast' or 'mlb_api_estimate'
        fetched_at      TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (pitcher_id, season)
    );

    -- ================================================================
    -- Pre-computed victim profiles (nightly ETL, derived from above)
    -- ================================================================
    CREATE TABLE IF NOT EXISTS victim_profiles (
        batter_id       INTEGER NOT NULL,
        season          INTEGER NOT NULL,
        batter_name     TEXT,
        avg_fb_velo     REAL,
        fb_usage_pct    REAL,
        breaking_pct    REAL,
        offspeed_pct    REAL,
        hand_r_pct      REAL,
        avg_fb_spin     REAL,
        avg_extension   REAL,
        hr_count        INTEGER,
        n_victim_pitchers INTEGER,
        confidence      REAL,
        computed_at     TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (batter_id, season)
    );

    -- ================================================================
    -- Batter park archetype centroid — career snapshots
    -- (added 2026-05-25, Phase 1 scaffolding for the park-archetype
    -- sub-signal of score_park)
    --
    -- One row per (batter, date_through). Stores a JSON-encoded
    -- 6-element feature centroid built from the venues where the
    -- batter has homered in their career, weighted by 1 /
    -- park_neutral_hr_factor (so HRs at Coors count for less than HRs
    -- at Petco). See docs/park_archetype_design.md for the full math.
    --
    -- `feature_centroid_json` is NULL when the batter has fewer than
    -- PARK_ARCHETYPE_MIN_HRS HRs as of `date_through` — None+skip
    -- policy means score_park bypasses the archetype term and falls
    -- back to the base handedness-weighted park-factor logic.
    --
    -- Empty in Phase 1 (this PR introduces the schema only).
    -- Phase 2 populates via etl/backfill_park_archetype.py + nightly
    -- ETL hook. See docs/park_archetype_design.md.
    -- ================================================================
    CREATE TABLE IF NOT EXISTS batter_park_archetype (
        player_id            INTEGER NOT NULL,
        date_through         TEXT NOT NULL,
        feature_centroid_json TEXT,
        n_hrs_used           INTEGER,
        fetched_at           TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (player_id, date_through)
    );

    CREATE INDEX IF NOT EXISTS idx_bpa_date
        ON batter_park_archetype(date_through);
    CREATE INDEX IF NOT EXISTS idx_bpa_player
        ON batter_park_archetype(player_id);

    -- ================================================================
    -- Batter pitch-type SLG splits — season-to-date snapshots
    -- (added 2026-05-25, Phase 1 scaffolding for the pitch-type
    -- archetype matchup signal)
    --
    -- One row per (batter, date_through). Each row stores SLG against
    -- the FB / BR / OS pitch-type groups (see
    -- docs/pitch_type_archetype_design.md for the bucket definitions),
    -- aggregated from Statcast pitch-level data for games strictly
    -- before date_through. `*_pa` carries the batted-ball count for
    -- sample-size gating — under PITCH_TYPE_SPLIT_MIN_BB (30) the
    -- helper returns None and score_matchup skips the term. No
    -- league-avg fallback (per Phase 1 follow-up #83).
    --
    -- Empty in Phase 1 (this PR introduces the schema only).
    -- Phase 2 populates via etl/backfill_pitch_type_splits.py +
    -- nightly ETL hook. See docs/pitch_type_archetype_design.md.
    -- ================================================================
    CREATE TABLE IF NOT EXISTS batter_pitch_type_splits (
        player_id       INTEGER NOT NULL,
        date_through    TEXT NOT NULL,
        fb_slg          REAL,
        fb_pa           INTEGER,
        br_slg          REAL,
        br_pa           INTEGER,
        os_slg          REAL,
        os_pa           INTEGER,
        fetched_at      TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (player_id, date_through)
    );

    CREATE INDEX IF NOT EXISTS idx_bpts_date
        ON batter_pitch_type_splits(date_through);
    CREATE INDEX IF NOT EXISTS idx_bpts_player
        ON batter_pitch_type_splits(player_id);

    -- ================================================================
    -- Per-batter Form archetype centroid (Phase 1 scaffolding for the
    -- form-archetype sub-signal of score_form, added 2026-05-26).
    --
    -- One row per (batter, date_through, window_days). Each row stores
    -- the centroid of the batter's pre-HR state-of-play across all
    -- HRs they hit in the prior two seasons (strictly before
    -- date_through). The state-of-play vector is a 7-element list
    -- covering recent xwoba / barrel% / swstr% / pull% / days_since_*
    -- / recent_avg_30g — see docs/form_archetype_design.md for the
    -- full feature list, window choice, and non-overlap-with-score_form
    -- guardrail.
    --
    -- Empty in Phase 1 (this PR introduces the schema only).
    -- Phase 2 populates via etl/backfill_form_archetype.py + nightly
    -- ETL hook. See docs/form_archetype_design.md for the rollout plan.
    --
    -- *window_days* lets the Phase-3 backtest sweep 7d / 14d / 21d
    -- prior-snapshot windows without schema changes — one row per
    -- (batter, date, window) tuple.
    -- ================================================================
    CREATE TABLE IF NOT EXISTS batter_form_archetype (
        player_id            INTEGER NOT NULL,
        date_through         TEXT NOT NULL,
        window_days          INTEGER NOT NULL,
        feature_centroid_json TEXT NOT NULL,
        n_hrs_used           INTEGER NOT NULL,
        fetched_at           TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (player_id, date_through, window_days)
    );

    CREATE INDEX IF NOT EXISTS idx_bfa_date
        ON batter_form_archetype(date_through);
    CREATE INDEX IF NOT EXISTS idx_bfa_player
        ON batter_form_archetype(player_id);

    -- ================================================================
    -- Daily game slate (morning ETL)
    -- ================================================================
    CREATE TABLE IF NOT EXISTS daily_slate (
        game_pk         INTEGER NOT NULL,
        date            TEXT NOT NULL,
        home_team       TEXT,
        away_team       TEXT,
        venue           TEXT,
        home_pitcher_id INTEGER,
        home_pitcher    TEXT,
        away_pitcher_id INTEGER,
        away_pitcher    TEXT,
        game_time       TEXT,
        temperature_f   REAL,
        wind_mph        REAL,
        wind_dir_deg    REAL,
        humidity_pct    REAL,
        dome            INTEGER DEFAULT 0,
        fetched_at      TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (game_pk, date)
    );

    -- ================================================================
    -- Confirmed lineup entries (morning ETL)
    -- ================================================================
    CREATE TABLE IF NOT EXISTS daily_lineup (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        game_pk         INTEGER NOT NULL,
        date            TEXT NOT NULL,
        side            TEXT NOT NULL,       -- 'home' or 'away'
        batting_order   INTEGER,
        player_id       INTEGER NOT NULL,
        player_name     TEXT,
        position        TEXT,
        bats            TEXT,               -- R/L/S
        team            TEXT,
        -- B7 (2026-05-25): lineup_source — where this row's batting_order
        -- came from (one of "posted" / "recent:YYYY-MM-DD" /
        -- "roster_fallback"). Computed at fetch time in
        -- fetch_daily_data.fetch_lineups_for_date but historically never
        -- persisted into daily_lineup. ETL Step 2.5 (the IL/scratch filter)
        -- needs to know whether a row is a posted lineup (trust it) vs.
        -- a fallback (override with roster status).
        lineup_source   TEXT,
        fetched_at      TEXT DEFAULT (datetime('now')),
        UNIQUE(game_pk, date, player_id)
    );

    CREATE INDEX IF NOT EXISTS idx_lineup_date
        ON daily_lineup(date);
    CREATE INDEX IF NOT EXISTS idx_lineup_player
        ON daily_lineup(player_id);

    -- ================================================================
    -- B7 (2026-05-25): Daily player roster status — IL / Paternity /
    -- Bereavement / Suspended / Restricted detection.
    --
    -- Populated by etl_morning Step 2.5 (after lineups). For each Tier
    -- 2/3 fallback-sourced daily_lineup row, we look the player up via
    -- /teams/{team_id}/roster?rosterType=fullRoster&date=DATE and stash
    -- their status_code.
    --
    -- is_likely_out = (status_code != 'A') — the single rule that
    -- covers IL + Paternity + Bereavement + Suspended + Restricted.
    --
    -- Filter scope (V1): TIER 2/3 FALLBACK ROWS ONLY. We do NOT override
    -- a posted (Tier 1) lineup — if the team posted it, the player is
    -- active, period. The fallback window is the residual where IL'd
    -- players slip through (e.g., Ryan Jeffers on 5/20 — placed on IL
    -- 5/19 evening, the recent-lineup fallback for 5/20 still had him
    -- penciled in until the team posted today's actual lineup).
    --
    -- Consumed by generate_picks's eligible_batters assembly: rows with
    -- is_likely_out=1 stay in the scored output (composite preserved,
    -- big-board diagnostic intact) but get selected=0 so the top-8 card
    -- promotes ranks 9+.
    -- ================================================================
    CREATE TABLE IF NOT EXISTS daily_player_status (
        date                TEXT    NOT NULL,
        player_id           INTEGER NOT NULL,
        status_code         TEXT,           -- 'A' (active), 'D10'/'D60' (10/60-day IL),
                                            -- 'PL' (paternity), 'BRV' (bereavement),
                                            -- 'SU' (suspended), 'RM' (restricted)
        status_description  TEXT,           -- human-readable: '10-Day IL', 'Active',
                                            -- 'Bereavement List', etc.
        is_likely_out       INTEGER NOT NULL DEFAULT 0,  -- (status_code != 'A')
        source              TEXT,           -- 'mlb_roster_api' / 'manual_override'
        fetched_at          TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (date, player_id)
    );

    CREATE INDEX IF NOT EXISTS idx_player_status_date
        ON daily_player_status(date);
    CREATE INDEX IF NOT EXISTS idx_player_status_player
        ON daily_player_status(player_id);

    -- ================================================================
    -- Season batting stats (nightly ETL)
    -- ================================================================
    CREATE TABLE IF NOT EXISTS season_batting (
        player_id       INTEGER NOT NULL,
        season          INTEGER NOT NULL,
        player_name     TEXT,
        team            TEXT,
        bats            TEXT,
        games           INTEGER,
        pa              INTEGER,
        ab              INTEGER,
        hr              INTEGER,
        hr_per_pa       REAL,
        avg             REAL,
        slg             REAL,
        obp             REAL,
        iso             REAL,
        woba            REAL,
        barrel_pct      REAL,
        exit_velo       REAL,
        hr_fb_pct       REAL,
        tier            INTEGER,            -- 1, 2, 3, or NULL (untiered)
        fetched_at      TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (player_id, season)
    );

    -- ================================================================
    -- Career batting stats (for Bayesian shrinkage prior). Refreshed
    -- quarterly by sync_career_batting.py — distinct from season_batting
    -- (one row per player per season) in that this is one row per
    -- player covering their full MLB career. Used by score_power's
    -- USE_CAREER_PRIOR path to pull current-season stats toward the
    -- player's career rate when sample size is low (e.g., a slow-start
    -- veteran like Marcell Ozuna in early May with only 100 ABs).
    --
    -- Statcast-era columns (barrel_pct / exit_velo / hr_fb_pct) are
    -- only populated for players with 2015+ data. Pre-Statcast careers
    -- have those NULL — shrinkage falls back to current-only for
    -- those metrics.
    -- ================================================================
    CREATE TABLE IF NOT EXISTS career_batting (
        player_id           INTEGER PRIMARY KEY,
        player_name         TEXT,
        career_pa           INTEGER,
        career_ab           INTEGER,
        career_hr           INTEGER,
        career_hits         INTEGER,
        career_avg          REAL,
        career_slg          REAL,
        career_obp          REAL,
        career_iso          REAL,            -- derived: SLG - AVG
        career_woba         REAL,            -- est. (real wOBA needs full event log)
        career_hr_per_pa    REAL,            -- HR / PA (the cleanest career rate)
        career_barrel_pct   REAL,            -- 2015+ only (Statcast)
        career_exit_velo    REAL,            -- 2015+ only
        career_hr_fb_pct    REAL,            -- 2015+ only
        seasons_played      INTEGER,         -- # of MLB seasons (used as shrinkage strength signal)
        first_season        INTEGER,
        last_season         INTEGER,
        fetched_at          TEXT DEFAULT (datetime('now'))
    );

    CREATE INDEX IF NOT EXISTS idx_career_batting_pa
        ON career_batting(career_pa DESC);

    -- ================================================================
    -- Season pitching stats (nightly ETL)
    -- ================================================================
    CREATE TABLE IF NOT EXISTS season_pitching (
        pitcher_id      INTEGER NOT NULL,
        season          INTEGER NOT NULL,
        pitcher_name    TEXT,
        team            TEXT,
        p_throws        TEXT,
        ip              REAL,
        era             REAL,
        hr_per_9        REAL,
        k_per_9         REAL,
        whip            REAL,
        hard_hit_pct    REAL,
        fetched_at      TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (pitcher_id, season)
    );

    -- ================================================================
    -- Model picks with all factor scores (generate_picks writes here)
    -- ================================================================
    CREATE TABLE IF NOT EXISTS daily_picks (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        date            TEXT NOT NULL,
        batter_id       INTEGER NOT NULL,
        batter_name     TEXT,
        team            TEXT,
        tier            INTEGER,
        tier_label      TEXT,
        game_pk         INTEGER,
        opp_pitcher     TEXT,
        opp_pitcher_id  INTEGER,
        composite       REAL,
        power_score     REAL,
        matchup_score   REAL,
        matchup_version TEXT,           -- 'v1' or 'v2'
        park_score      REAL,
        form_score      REAL,
        weather_score   REAL,
        lineup_score    REAL,
        batting_order   TEXT,           -- 1-9, 'bench', 'roster_only'
        archetype_sim   REAL,           -- NULL if v1
        vulnerability   REAL,           -- NULL if v1
        weight_config   TEXT,
        selected        INTEGER DEFAULT 0,  -- 1 if in final 8-pick card
        rank_in_board   INTEGER,
        mode            TEXT,               -- 'live' / 'offline_simulation' (added 2026-05-03)
        created_at      TEXT DEFAULT (datetime('now'))
    );

    CREATE INDEX IF NOT EXISTS idx_picks_date
        ON daily_picks(date);
    CREATE INDEX IF NOT EXISTS idx_picks_selected
        ON daily_picks(date, selected);

    -- ================================================================
    -- Per-date slate status (B33 follow-up, 2026-12-16).
    -- load_picks_to_db writes a row when the picks JSON says no_games.
    -- export_site_data reads it so the slate date no longer depends on
    -- results/picks_<date>.json existing in the running workflow.
    -- ================================================================
    CREATE TABLE IF NOT EXISTS slate_status (
        date            TEXT PRIMARY KEY,
        no_games        INTEGER NOT NULL DEFAULT 0,
        updated_at      TEXT DEFAULT (datetime('now'))
    );

    -- ================================================================
    -- Actual outcomes (overnight ETL after games finish)
    -- ================================================================
    CREATE TABLE IF NOT EXISTS outcomes (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        date            TEXT NOT NULL,
        batter_id       INTEGER NOT NULL,
        batter_name     TEXT,
        game_pk         INTEGER NOT NULL,
        ab              INTEGER,
        hits            INTEGER,
        hr_count        INTEGER DEFAULT 0,
        rbi             INTEGER,
        doubles         INTEGER DEFAULT 0,
        triples         INTEGER DEFAULT 0,
        total_bases     INTEGER DEFAULT 0,
        hit             INTEGER GENERATED ALWAYS AS (hr_count > 0) STORED,
        fetched_at      TEXT DEFAULT (datetime('now')),
        UNIQUE(date, batter_id, game_pk)
    );

    CREATE INDEX IF NOT EXISTS idx_outcomes_date
        ON outcomes(date);

    -- ================================================================
    -- Per-HR Statcast events (overnight ETL, after games finish).
    -- Distinct from `outcomes`, which aggregates to (date, batter, game)
    -- with a single hr_count column. This table stores ONE ROW PER HR
    -- with full Statcast detail — coordinates, launch metrics, trajectory,
    -- pitcher attribution. Powers the diamond SVG + per-HR stats in the
    -- dashboard's Topps card modal.
    --
    -- Populated by etl_outcomes.fetch_hr_events_for_date() which mirrors
    -- the live worker's extractHRs() in workers/live-hr/src/index.js.
    -- The live worker writes today's HRs to KV (36h TTL); this table is
    -- the persistent counterpart for past days. Backfill via
    -- backfill_hr_events.py.
    -- ================================================================
    CREATE TABLE IF NOT EXISTS hr_events (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        date                TEXT NOT NULL,
        game_pk             INTEGER NOT NULL,
        at_bat_index        INTEGER,    -- play.about.atBatIndex; stable per-game
        batter_id           INTEGER NOT NULL,
        batter_name         TEXT,
        batting_team        TEXT,
        pitcher_id          INTEGER,
        pitcher_name        TEXT,
        pitching_team       TEXT,
        inning              INTEGER,
        half_inning         TEXT,        -- 'top' or 'bottom'
        play_time           TEXT,        -- ISO 8601 (about.endTime)
        -- Statcast hitData (any can be NULL when Statcast didn't track)
        launch_speed        REAL,
        launch_angle        REAL,
        total_distance      INTEGER,
        coord_x             REAL,        -- spray-chart X, ~0–250
        coord_y             REAL,        -- spray-chart Y, ~0–250 (low = deep OF)
        trajectory          TEXT,        -- 'fly_ball' / 'line_drive' / 'popup'
        location            TEXT,        -- '7'/'8'/'9'/'78'/'89' zone code
        hardness            TEXT,        -- 'hard' / 'medium' / 'soft'
        -- Game state at the moment of the HR
        home_score_after    INTEGER,
        away_score_after    INTEGER,
        description         TEXT,        -- result.description (broadcast call)
        venue               TEXT,
        fetched_at          TEXT DEFAULT (datetime('now')),
        UNIQUE(game_pk, at_bat_index)
    );

    -- Note: index names use `idx_hrevt_*` (not `idx_hr_events_*`) to
    -- avoid collision with the existing `batter_hr_events` table's
    -- indexes (idx_hr_events_batter / idx_hr_events_pitcher /
    -- idx_hr_events_date) defined above. SQLite's CREATE INDEX IF NOT
    -- EXISTS no-ops on the conflict, so reusing those names would
    -- silently leave this table un-indexed.
    CREATE INDEX IF NOT EXISTS idx_hrevt_date
        ON hr_events(date);
    CREATE INDEX IF NOT EXISTS idx_hrevt_batter
        ON hr_events(batter_id);
    CREATE INDEX IF NOT EXISTS idx_hrevt_game
        ON hr_events(game_pk);

    -- ================================================================
    -- Raw factor inputs per (date, batter) — written by load_picks_to_db
    -- after generate_picks emits them. Lets the dashboard's per-factor
    -- decomposition charts compare HR hitters vs misses on each underlying
    -- input (e.g., did the HR hitter have high xwoba_contact, or low?).
    -- ================================================================
    CREATE TABLE IF NOT EXISTS pick_inputs (
        date            TEXT NOT NULL,
        batter_id       INTEGER NOT NULL,

        -- Power inputs
        barrel_pct              REAL,
        exit_velo               REAL,
        hr_fb_pct               REAL,
        iso                     REAL,
        xwoba_contact           REAL,
        pull_fb_pct             REAL,

        -- Form inputs
        recent_hr_14d           REAL,    -- legacy proxies (pre-2026-05-19),
        recent_barrel_pct_14d   REAL,    -- retained for historical rows only
        ev_trend_14d            REAL,
        -- Form rebuild 2026-05-19: split game-count windows, honest names.
        -- recent_barrel_pct_14d was min(25, recent_ISO*100); ev_trend_14d was
        -- (recent_SLG - season_SLG)*30 -- these new columns replace them.
        recent_hr_10g           REAL,    -- HR over the last ~10 games
        recent_iso_30g          REAL,    -- ISO over the last ~30 games
        recent_avg_30g          REAL,    -- AVG over the last ~30 games
        recent_window_days      INTEGER, -- calendar span of the 30-game window
        ev_trend                REAL,    -- real EV trend vs season (Phase 2)

        -- Power rebuild B6a (2026-05-21): rolling 14-day quality-contact
        -- inputs from bulk Statcast pitch-level data. Fed into score_power
        -- when USE_RECENT_STATCAST_BLEND is on; otherwise stored only for
        -- backfill / refit observation. *_real_* suffix distinguishes from
        -- the legacy synthetic recent_barrel_pct_14d above (which was
        -- min(25, recent_ISO*100), kept for historical rows only).
        recent_barrel_real_14d   REAL,   -- real Statcast barrel% (events / batted balls)
        recent_xwoba_contact_14d REAL,   -- mean est_woba_using_speedangle on contact
        recent_iso_14d           REAL,   -- (TB - H) / AB in window

        -- Phase 2 (2026-05-25): pitch-type archetype matchup sub-signal
        -- inputs. Batter's season-to-date SLG against each bucket (FB / BR
        -- / OS), with the AB-with-pitch-in-bucket count for sample-size
        -- gating. Populated by features_v2.fetch_batter_pitch_type_splits
        -- via etl/backfill_pitch_type_splits.py + load_picks_to_db.py.
        -- See docs/pitch_type_archetype_design.md.
        fb_slg                  REAL,    -- SLG on FB-bucket pitches (FF/FT/SI/FC/FA)
        fb_pa                   INTEGER, -- ABs with a FB-bucket pitch (denominator)
        br_slg                  REAL,    -- SLG on BR-bucket pitches (SL/CU/KC/ST/SV)
        br_pa                   INTEGER,
        os_slg                  REAL,    -- SLG on OS-bucket pitches (CH/FS/KN/SP)
        os_pa                   INTEGER,

        -- Matchup: pitcher inputs
        pitcher_hr_per_9        REAL,
        pitcher_era             REAL,
        pitcher_hh_pct          REAL,
        pitcher_k_per_9         REAL,
        pitcher_fb_pct_allowed  REAL,
        -- Pitcher recency (added 2026-05-13): rolling 21-day HR/9 + start
        -- count from MLB API gameLog. Blended 60/40 with pitcher_hr_per_9
        -- inside score_pitcher_vulnerability when starts_21d >= 2; persisted
        -- here so the next refit can learn its own coefficient instead of
        -- inheriting season HR/9's standardized weight (form 0.496,
        -- matchup 0.468 from the 2026-05-01 refit baseline).
        --
        -- B4 (2026-05-21): the _21d suffix is retained for backward compat
        -- with the prior schema. The value reflects the *configured*
        -- recency window (pitcher_profile.PITCHER_RECENT_WINDOW_TYPE +
        -- PITCHER_RECENT_WINDOW_N), which may be last-N-starts post-
        -- backtest. recent_era + recent_k9 added — same gameLog payload,
        -- aligns the whole pitcher pipeline on consistent recent windows.
        pitcher_recent_hr9_21d    REAL,
        pitcher_recent_starts_21d INTEGER,
        pitcher_recent_era_21d    REAL,
        pitcher_recent_k9_21d     REAL,

        -- Matchup: batter + game inputs
        woba_vs_hand            REAL,
        archetype_similarity    REAL,
        -- Vegas team total (renamed 2026-05-03; see migration block below)
        --   *_pct = slate-relative percentile rank 0-100 (this is what feeds
        --           the matchup score; the column was misleadingly named
        --           `vegas_implied_total` for months because the field was
        --           originally a raw run total)
        --   *_raw = the actual Vegas implied team total in runs (4.5, 5.2,
        --           etc.); was JSON-only previously, now persisted
        vegas_team_total_pct    REAL,
        vegas_team_total_raw    REAL,
        platoon_advantage       INTEGER,        -- 0/1

        -- Park
        hr_park_factor          REAL,

        -- Weather
        temperature_f           REAL,
        wind_mph                REAL,
        wind_direction_deg      INTEGER,
        humidity_pct            REAL,
        is_dome                 INTEGER,        -- 0/1

        -- Lineup (already in daily_picks but mirrored here for self-contained queries)
        batting_order           INTEGER,        -- 1-9 only; null if not a starter

        -- Handedness (added 2026-05-03 — diagnostic value for platoon analysis)
        bats                    TEXT,           -- 'L' / 'R' / 'S'
        throws                  TEXT,           -- 'L' / 'R' (the opposing pitcher)

        -- Provenance (added 2026-05-03)
        weather_source          TEXT,           -- 'open_meteo' / 'open_meteo_stored' / 'dome_default' /
                                                -- 'coords_missing_default' / 'api_failed_default'
        barrel_pct_source       TEXT,           -- 'statcast' / 'synthetic_hr_per_pa' /
                                                -- 'season_batting_fallback' / 'career_shrunk'

        -- Lineup provenance (added 2026-05-04, after PR #33's recent-lineup
        -- fallback shipped). Tells us where the batter's batting_order
        -- came from so the dashboard can flag stale rows:
        --   'posted'            — statsapi posted lineup for today (canonical)
        --   'recent:YYYY-MM-DD' — team's last posted lineup before today
        --                        (PR #33 fallback when today's not yet posted)
        --   'roster_fallback'   — bdfed alphabetical roster (last resort,
        --                        batting_order will be NULL)
        lineup_source           TEXT,

        fetched_at              TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (date, batter_id)
    );

    CREATE INDEX IF NOT EXISTS idx_pick_inputs_date
        ON pick_inputs(date);

    -- ================================================================
    -- Park HR factors with L/R handedness splits (nightly ETL, weekly refresh)
    -- ================================================================
    CREATE TABLE IF NOT EXISTS park_factors (
        venue           TEXT NOT NULL,
        season          INTEGER NOT NULL,
        hr_pf_overall   REAL NOT NULL,      -- Overall HR factor (100 = neutral)
        hr_pf_lhb       REAL NOT NULL,      -- HR factor for left-handed batters
        hr_pf_rhb       REAL NOT NULL,      -- HR factor for right-handed batters
        source          TEXT NOT NULL DEFAULT 'seed',  -- 'seed' (curated prior), 'empirical_blend_v1' (B35)
        notes           TEXT,
        fetched_at      TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (venue, season, source)
    );

    -- ================================================================
    -- Historical calibration (prior-season backfill for environmental
    -- factor diagnostics). Populated by etl/historical_calibration.py.
    -- ================================================================
    CREATE TABLE IF NOT EXISTS historical_batter_games (
        date         TEXT NOT NULL,
        game_pk      INTEGER NOT NULL,
        batter_id    INTEGER NOT NULL,
        home_team    TEXT,
        season       INTEGER NOT NULL,
        hr_count     INTEGER DEFAULT 0,
        pa_count     INTEGER DEFAULT 0,
        PRIMARY KEY (date, game_pk, batter_id)
    );

    CREATE INDEX IF NOT EXISTS idx_historical_bg_season
        ON historical_batter_games(season);

    CREATE TABLE IF NOT EXISTS historical_game_weather (
        date            TEXT NOT NULL,
        venue           TEXT NOT NULL,
        home_team       TEXT,
        season          INTEGER NOT NULL,
        temperature_f   REAL,
        wind_mph        REAL,
        wind_dir_deg    REAL,
        humidity_pct    REAL,
        dome            INTEGER DEFAULT 0,
        fetched_at      TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (date, venue)
    );

    CREATE INDEX IF NOT EXISTS idx_historical_gw_season
        ON historical_game_weather(season);

    -- Materialized join (built by build_historical_calibration_table).
    -- Read by export_site_data._temp_humidity_heatmap_historical and
    -- related diagnostics.
    CREATE TABLE IF NOT EXISTS historical_calibration (
        date            TEXT NOT NULL,
        game_pk         INTEGER NOT NULL,
        batter_id       INTEGER NOT NULL,
        home_team       TEXT,
        venue           TEXT,
        season          INTEGER NOT NULL,
        temperature_f   REAL,
        wind_mph        REAL,
        wind_dir_deg    REAL,
        humidity_pct    REAL,
        dome            INTEGER,
        hr_count        INTEGER DEFAULT 0,
        pa_count        INTEGER DEFAULT 0,
        PRIMARY KEY (date, game_pk, batter_id)
    );

    CREATE INDEX IF NOT EXISTS idx_historical_cal_season
        ON historical_calibration(season);

    -- ================================================================
    -- Sportsbook HR-prop odds on published picks (B34, 2026-08-21).
    --
    -- One row per (date, batter, book, market, side, snapshot). Written by
    -- fetch_pick_odds.py right after the picks are published; nothing reads
    -- it yet. Purpose is to bank the price we could actually have taken, so
    -- break-even can be computed from real numbers instead of the assumed
    -- flat +300, and so picks can be scored against the de-vigged market.
    --
    -- BOTH sides are stored: the two-way (Over + Under) price is what makes
    -- de-vigging possible. Over-only would leave the vig unrecoverable.
    --
    -- `snapshot` is in the primary key so B34b can add a close-line capture
    -- ('close') without a migration and without overwriting the noon row.
    -- `market` is in the key for the same reason (a future 2+ HR market
    -- would otherwise collide with batter_home_runs).
    --
    -- price_american is the American price as posted (e.g. 310, -145).
    -- point is the market line (0.5 for the standard HR prop).
    -- fetched_at is UTC ISO8601 — the moment we saw the price, which is the
    -- whole point of the table.
    -- ================================================================
    CREATE TABLE IF NOT EXISTS hr_prop_odds (
        date            TEXT NOT NULL,
        batter_id       INTEGER NOT NULL,
        batter_name     TEXT,
        game_pk         INTEGER,
        event_id        TEXT,               -- the-odds-api event id
        bookmaker       TEXT NOT NULL,      -- 'draftkings'
        market          TEXT NOT NULL,      -- 'batter_home_runs'
        side            TEXT NOT NULL,      -- 'Over' / 'Under'
        price_american  INTEGER,
        point           REAL,
        fetched_at      TEXT,               -- UTC ISO8601
        snapshot        TEXT NOT NULL,      -- 'noon' (B34b adds 'close')
        PRIMARY KEY (date, batter_id, bookmaker, market, side, snapshot)
    );

    CREATE INDEX IF NOT EXISTS idx_hr_prop_odds_date
        ON hr_prop_odds(date);

    -- ================================================================
    -- ETL run log (tracks freshness)
    -- ================================================================
    CREATE TABLE IF NOT EXISTS etl_log (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        job             TEXT NOT NULL,       -- 'nightly', 'morning', 'outcomes'
        date            TEXT NOT NULL,       -- date the ETL ran for
        status          TEXT NOT NULL,       -- 'started', 'completed', 'failed'
        detail          TEXT,
        started_at      TEXT DEFAULT (datetime('now')),
        completed_at    TEXT,
        rows_affected   INTEGER DEFAULT 0,
        error           TEXT
    );
    """)

    # Idempotent migrations for existing DBs that pre-date a column add.
    # SQLite ALTER TABLE doesn't support IF NOT EXISTS, so PRAGMA-check first.
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(outcomes)").fetchall()
    }
    for col, ddl in [
        ("doubles",     "ALTER TABLE outcomes ADD COLUMN doubles INTEGER DEFAULT 0"),
        ("triples",     "ALTER TABLE outcomes ADD COLUMN triples INTEGER DEFAULT 0"),
        ("total_bases", "ALTER TABLE outcomes ADD COLUMN total_bases INTEGER DEFAULT 0"),
    ]:
        if col not in existing_cols:
            conn.execute(ddl)

    # Migration for existing DBs: add etl_log.error column if missing
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(etl_log)").fetchall()
    }
    if 'error' not in existing_cols:
        try:
            conn.execute("ALTER TABLE etl_log ADD COLUMN error TEXT")
        except Exception:
            pass

    # 2026-05-03 schema-cleanup PR: mode column on daily_picks
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(daily_picks)").fetchall()
    }
    if 'mode' not in existing_cols:
        try:
            conn.execute("ALTER TABLE daily_picks ADD COLUMN mode TEXT")
        except Exception:
            pass

    # 2026-05-25: B7 IL/scratch filter columns on daily_picks. Three
    # additive NULL-safe columns the site reads to render the IL badge
    # and (optionally) the calibration audit lever:
    #   is_likely_out       — 1 when status_code != 'A' (Tier 2/3 fallback
    #                         rows only — posted lineups stay 0)
    #   status_description  — human-readable label ('10-Day IL', etc.)
    #                         shown on the big-board badge
    #   promoted_due_to     — 'il_filter' when this rank-9+ player got
    #                         promoted into the top-8 because an IL row
    #                         above them was skipped. NULL otherwise.
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(daily_picks)").fetchall()
    }
    for col, ddl in [
        ("is_likely_out",
         "ALTER TABLE daily_picks ADD COLUMN is_likely_out INTEGER DEFAULT 0"),
        ("status_description",
         "ALTER TABLE daily_picks ADD COLUMN status_description TEXT"),
        ("promoted_due_to",
         "ALTER TABLE daily_picks ADD COLUMN promoted_due_to TEXT"),
    ]:
        if col not in existing_cols:
            try:
                conn.execute(ddl)
            except Exception:
                pass

    # 2026-05-03 schema-cleanup PR: bats/throws + weather_source/barrel_pct_source
    # on pick_inputs. All four are NULL-safe additive columns; older rows
    # stay NULL until they're regenerated by a future load_picks_to_db run.
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(pick_inputs)").fetchall()
    }
    for col, ddl in [
        ("bats",              "ALTER TABLE pick_inputs ADD COLUMN bats TEXT"),
        ("throws",            "ALTER TABLE pick_inputs ADD COLUMN throws TEXT"),
        ("weather_source",    "ALTER TABLE pick_inputs ADD COLUMN weather_source TEXT"),
        ("barrel_pct_source", "ALTER TABLE pick_inputs ADD COLUMN barrel_pct_source TEXT"),
        # 2026-05-04: lineup_source — flags where batting_order came from
        # (posted / recent:DATE / roster_fallback). See pick_inputs CREATE
        # block for the column comment.
        ("lineup_source",     "ALTER TABLE pick_inputs ADD COLUMN lineup_source TEXT"),
    ]:
        if col not in existing_cols:
            try:
                conn.execute(ddl)
            except Exception:
                pass

    # 2026-05-03 schema-cleanup PR: rename pick_inputs.vegas_implied_total ->
    # vegas_team_total_pct (the column was misnamed for months — it stores a
    # 0-100 percentile, not a Vegas run total) + add vegas_team_total_raw to
    # persist the actual run total which had been JSON-only. SQLite's
    # ALTER TABLE RENAME COLUMN is supported in 3.25+ (Sep 2018).
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(pick_inputs)").fetchall()
    }
    if ('vegas_implied_total' in existing_cols
            and 'vegas_team_total_pct' not in existing_cols):
        try:
            conn.execute(
                "ALTER TABLE pick_inputs RENAME COLUMN "
                "vegas_implied_total TO vegas_team_total_pct"
            )
        except Exception:
            pass
        existing_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(pick_inputs)").fetchall()
        }
    if 'vegas_team_total_raw' not in existing_cols:
        try:
            conn.execute(
                "ALTER TABLE pick_inputs ADD COLUMN vegas_team_total_raw REAL"
            )
        except Exception:
            pass

    # 2026-05-13: pitcher recency columns — rolling 21-day HR/9 and start
    # count from MLB API gameLog. NULL-safe additive; older rows stay NULL
    # until rerun against the new pipeline. See pick_inputs CREATE block
    # comment for the blend semantics.
    #
    # B4 (2026-05-21): added recent_era + recent_k9. The _21d suffix is
    # retained for backward compat; the actual window is configurable via
    # pitcher_profile.PITCHER_RECENT_WINDOW_TYPE + PITCHER_RECENT_WINDOW_N.
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(pick_inputs)").fetchall()
    }
    for col, ddl in [
        ("pitcher_recent_hr9_21d",
         "ALTER TABLE pick_inputs ADD COLUMN pitcher_recent_hr9_21d REAL"),
        ("pitcher_recent_starts_21d",
         "ALTER TABLE pick_inputs ADD COLUMN pitcher_recent_starts_21d INTEGER"),
        ("pitcher_recent_era_21d",
         "ALTER TABLE pick_inputs ADD COLUMN pitcher_recent_era_21d REAL"),
        ("pitcher_recent_k9_21d",
         "ALTER TABLE pick_inputs ADD COLUMN pitcher_recent_k9_21d REAL"),
    ]:
        if col not in existing_cols:
            try:
                conn.execute(ddl)
            except Exception:
                pass

    # 2026-05-19: Form factor rebuild -- split game-count windows. The old
    # recent_*_14d columns were mislabeled proxies (recent_barrel_pct_14d was
    # min(25, recent_ISO*100); ev_trend_14d a SLG delta). New honest columns;
    # old ones retained for historical rows. NULL-safe additive.
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(pick_inputs)").fetchall()
    }
    for col, ddl in [
        ("recent_hr_10g",
         "ALTER TABLE pick_inputs ADD COLUMN recent_hr_10g REAL"),
        ("recent_iso_30g",
         "ALTER TABLE pick_inputs ADD COLUMN recent_iso_30g REAL"),
        ("recent_avg_30g",
         "ALTER TABLE pick_inputs ADD COLUMN recent_avg_30g REAL"),
        ("recent_window_days",
         "ALTER TABLE pick_inputs ADD COLUMN recent_window_days INTEGER"),
        ("ev_trend",
         "ALTER TABLE pick_inputs ADD COLUMN ev_trend REAL"),
    ]:
        if col not in existing_cols:
            try:
                conn.execute(ddl)
            except Exception:
                pass

    # 2026-05-20: B8 -- season-HR floor decoupled from MLB-API lag.
    # The /api/v1/stats?byDateRange endpoint that _fetch_season_batting_splits
    # uses lags HR aggregation by ~3 days while updating games count
    # immediately. Producing wrong floor tiers (Burger 8 HR scored
    # power_score=50 instead of 60 on 2026-05-20). Source the floor from
    # outcomes-cumulative HR instead, and persist into pick_inputs so
    # backtest_factors.rescore_row can apply the floor consistently.
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(pick_inputs)").fetchall()
    }
    for col, ddl in [
        ("season_hr",
         "ALTER TABLE pick_inputs ADD COLUMN season_hr INTEGER"),
        # 2026-09-07: PA behind the synthetic power inputs at pick time,
        # so backtest/refit can replay score_power's small-sample shrink.
        ("power_sample_pa",
         "ALTER TABLE pick_inputs ADD COLUMN power_sample_pa INTEGER"),
    ]:
        if col not in existing_cols:
            try:
                conn.execute(ddl)
            except Exception:
                pass

    # 2026-05-25: B7 -- lineup_source column on daily_lineup. Computed in
    # fetch_daily_data.fetch_lineups_for_date but never persisted previously.
    # ETL Step 2.5 (IL/scratch filter) needs this to know which rows came
    # from fallback (tier 2 "recent:DATE" / tier 3 "roster_fallback") so it
    # only overrides those with roster-status data, never a posted lineup.
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(daily_lineup)").fetchall()
    }
    if "lineup_source" not in existing_cols:
        try:
            conn.execute("ALTER TABLE daily_lineup ADD COLUMN lineup_source TEXT")
        except Exception:
            pass

    # 2026-05-21: B6a -- recent quality-contact blend for score_power.
    # Three rolling 14-day inputs sourced from bulk Statcast pitch-level
    # data (no per-player Statcast calls -- those hung the noon run
    # 2026-04-29). Populated by features_v2.fetch_batter_recent_statcast_14d,
    # which is as_of_date-aware so the 2025-season backfill can target
    # historical dates without look-ahead bias. NULL-safe additive;
    # score_power skips on None so flag-off behavior is unchanged.
    #
    # *recent_barrel_real_14d* has the _real_ suffix to distinguish from
    # the dead legacy *recent_barrel_pct_14d* column above, which was
    # min(25, recent_ISO*100) -- a synthetic proxy retained only for
    # historical rows.
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(pick_inputs)").fetchall()
    }
    for col, ddl in [
        ("recent_barrel_real_14d",
         "ALTER TABLE pick_inputs ADD COLUMN recent_barrel_real_14d REAL"),
        ("recent_xwoba_contact_14d",
         "ALTER TABLE pick_inputs ADD COLUMN recent_xwoba_contact_14d REAL"),
        ("recent_iso_14d",
         "ALTER TABLE pick_inputs ADD COLUMN recent_iso_14d REAL"),
        # B12 (2026-05-25): wider real-Statcast windows. Backtest-only for
        # now -- nightly ETL still populates only the _14d columns. If the
        # 21d/28d variant wins the backtest, the nightly fetcher gets wired
        # to populate these too.
        ("recent_barrel_real_21d",
         "ALTER TABLE pick_inputs ADD COLUMN recent_barrel_real_21d REAL"),
        ("recent_xwoba_contact_21d",
         "ALTER TABLE pick_inputs ADD COLUMN recent_xwoba_contact_21d REAL"),
        ("recent_iso_21d",
         "ALTER TABLE pick_inputs ADD COLUMN recent_iso_21d REAL"),
        ("recent_barrel_real_28d",
         "ALTER TABLE pick_inputs ADD COLUMN recent_barrel_real_28d REAL"),
        ("recent_xwoba_contact_28d",
         "ALTER TABLE pick_inputs ADD COLUMN recent_xwoba_contact_28d REAL"),
        ("recent_iso_28d",
         "ALTER TABLE pick_inputs ADD COLUMN recent_iso_28d REAL"),
    ]:
        if col not in existing_cols:
            try:
                conn.execute(ddl)
            except Exception:
                pass

    # 2026-05-25/26: Phase 2 sub-signal columns on pick_inputs.
    # - Pitch-type: fb/br/os SLG+PA splits (from fetch_batter_pitch_type_splits).
    # - Form-archetype: per-batter centroid + window + sample size.
    # - Park-archetype: per-batter centroid + HR count snapshotted at scoring
    #   time. Lets backtest_park_archetype.py sweep min-HR thresholds and
    #   sub-signal weights without re-running the centroid builder.
    # All NULL-safe additive — scoring helpers ignore when their
    # USE_* flag is False (Phase 2 default).
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(pick_inputs)").fetchall()
    }
    for col, ddl in [
        ("fb_slg", "ALTER TABLE pick_inputs ADD COLUMN fb_slg REAL"),
        ("fb_pa",  "ALTER TABLE pick_inputs ADD COLUMN fb_pa INTEGER"),
        ("br_slg", "ALTER TABLE pick_inputs ADD COLUMN br_slg REAL"),
        ("br_pa",  "ALTER TABLE pick_inputs ADD COLUMN br_pa INTEGER"),
        ("os_slg", "ALTER TABLE pick_inputs ADD COLUMN os_slg REAL"),
        ("os_pa",  "ALTER TABLE pick_inputs ADD COLUMN os_pa INTEGER"),
        ("form_archetype_centroid_json",
         "ALTER TABLE pick_inputs ADD COLUMN form_archetype_centroid_json TEXT"),
        ("form_archetype_window",
         "ALTER TABLE pick_inputs ADD COLUMN form_archetype_window INTEGER"),
        ("form_archetype_n_hrs",
         "ALTER TABLE pick_inputs ADD COLUMN form_archetype_n_hrs INTEGER"),
        ("park_archetype_centroid_json",
         "ALTER TABLE pick_inputs ADD COLUMN park_archetype_centroid_json TEXT"),
        ("park_archetype_n_hrs",
         "ALTER TABLE pick_inputs ADD COLUMN park_archetype_n_hrs INTEGER"),
    ]:
        if col not in existing_cols:
            try:
                conn.execute(ddl)
            except Exception:
                pass

    # B16 (2026-05-27): slate-percentile snapshot columns on pick_inputs.
    # Production scoring runs park/weather/pitcher-vulnerability through
    # compute_slate_context, producing within-slate percentile ranks that
    # then feed score_park / score_weather / score_matchup. Backtest and
    # refit code paths previously fed an empty park_factors DataFrame and
    # slate_ctx=None, taking the v1 fallback formulas for 3 of 6 factors —
    # which means every weight refit since 2026-05-13 trained on scores
    # that didn't match production composites. Persisting the slate
    # percentile at INSERT time lets rescore_row pass it through to the
    # score_* functions as a kwarg, making backtest/refit byte-identical
    # to production. All three columns are NULL-safe additive; pre-B16
    # rows stay NULL and the rescore code falls through to the legacy
    # path (matching pre-B16 backtest behavior, so old rows remain
    # comparable). See BACKLOG.md B16 for design.
    existing_cols = {
        r[1] for r in conn.execute("PRAGMA table_info(pick_inputs)").fetchall()
    }
    for col, ddl in [
        ("slate_park_pct",
         "ALTER TABLE pick_inputs ADD COLUMN slate_park_pct REAL"),
        ("slate_weather_pct",
         "ALTER TABLE pick_inputs ADD COLUMN slate_weather_pct REAL"),
        ("slate_pitcher_vulnerability_pct",
         "ALTER TABLE pick_inputs ADD COLUMN slate_pitcher_vulnerability_pct REAL"),
    ]:
        if col not in existing_cols:
            try:
                conn.execute(ddl)
            except Exception:
                pass

    # B35 (2026-08-21): park_factors PK (venue, season) -> (venue, season,
    # source) so the curated seed rows (the prior) and the nightly
    # empirical_blend_v1 rows coexist for the same season. SQLite cannot
    # alter a PK in place, so rebuild once; idempotent on already-migrated DBs.
    _migrate_park_factors_pk(conn)

    conn.commit()


def _migrate_park_factors_pk(conn: sqlite3.Connection) -> bool:
    """Rebuild park_factors with PK (venue, season, source). Returns True if
    a rebuild happened."""
    cols = conn.execute("PRAGMA table_info(park_factors)").fetchall()
    pk_cols = {c[1] for c in cols if c[5]}  # c[5] = pk ordinal (0 = not in PK)
    if "source" in pk_cols:
        return False
    # One transaction: a crash between DROP and RENAME must not leave the
    # canonical DB with no park_factors table (executescript alone does
    # not open one).
    conn.executescript("""
        BEGIN;
        CREATE TABLE park_factors__b35 (
            venue           TEXT NOT NULL,
            season          INTEGER NOT NULL,
            hr_pf_overall   REAL NOT NULL,
            hr_pf_lhb       REAL NOT NULL,
            hr_pf_rhb       REAL NOT NULL,
            source          TEXT NOT NULL DEFAULT 'seed',
            notes           TEXT,
            fetched_at      TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (venue, season, source)
        );
        INSERT OR REPLACE INTO park_factors__b35
            (venue, season, hr_pf_overall, hr_pf_lhb, hr_pf_rhb, source, notes, fetched_at)
        SELECT venue, season, hr_pf_overall, hr_pf_lhb, hr_pf_rhb,
               COALESCE(source, 'seed'), notes, fetched_at
        FROM park_factors;
        DROP TABLE park_factors;
        ALTER TABLE park_factors__b35 RENAME TO park_factors;
        COMMIT;
    """)
    return True


# ---------------------------------------------------------------------------
# Helper queries used by multiple ETL scripts
# ---------------------------------------------------------------------------

def get_latest_hr_date(conn: sqlite3.Connection, batter_id: int) -> str | None:
    """Get the most recent game_date for a batter's HR events."""
    row = conn.execute(
        "SELECT MAX(game_date) FROM batter_hr_events WHERE batter_id = ?",
        (batter_id,)
    ).fetchone()
    return row[0] if row and row[0] else None


def get_park_factors_age_days(conn: sqlite3.Connection, season: int):
    """How many days old is the park_factors data for this season? None if missing."""
    row = conn.execute(
        "SELECT CAST(julianday('now') - julianday(MIN(fetched_at)) AS INTEGER) "
        "FROM park_factors WHERE season = ?",
        (season,)
    ).fetchone()
    return row[0] if row and row[0] is not None else None


def get_arsenal_age_days(conn, pitcher_id, season):
    """How many days old is the pitcher_arsenals data for one pitcher+season? None if missing."""
    row = conn.execute(
        "SELECT CAST(julianday('now') - julianday(fetched_at) AS INTEGER) "
        "FROM pitcher_arsenals WHERE pitcher_id = ? AND season = ?",
        (pitcher_id, season),
    ).fetchone()
    return row[0] if row and row[0] is not None else None


def log_etl_start(conn, job, date_str):
    """Insert a row into etl_log marking the start of a job. Returns the row id."""
    cur = conn.execute(
        "INSERT INTO etl_log (job, date, status, started_at) "
        "VALUES (?, ?, 'running', datetime('now'))",
        (job, date_str),
    )
    conn.commit()
    return cur.lastrowid


def log_etl_complete(conn, log_id, rows=0, detail=""):
    """Mark a previously-started etl_log row as completed."""
    conn.execute(
        "UPDATE etl_log SET status='completed', completed_at=datetime('now'), "
        "rows_affected=?, error=? WHERE id=?",
        (rows, detail, log_id),
    )
    conn.commit()


def log_etl_fail(conn, log_id, error_msg):
    """Mark a previously-started etl_log row as failed."""
    conn.execute(
        "UPDATE etl_log SET status='failed', completed_at=datetime('now'), "
        "error=? WHERE id=?",
        (str(error_msg)[:500], log_id),
    )
    conn.commit()
