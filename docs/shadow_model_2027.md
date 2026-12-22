# Shadow model, 2027

A second home run model that scores every morning's slate beside the live score. It publishes nothing: the
site, `hr_bets.db` and the live card are untouched. The question it answers is whether it should replace the
live score.

## What it is

One ridge logistic regression on 69 inputs: hitter power and contact quality, bat tracking, the rate of 105+
mph balls in the air, the starter, the park, handedness, recent form and the hitter's usual lineup spot. It
uses no weather, no betting prices and none of the live model's scores. It is refitted each morning on completed
seasons from 2022 on, so its coefficients do not move during a season.

It came out of the December 2026 tuning work. On the same 2026 games it hit 23.1% with its daily top eight
against 20.1% for the live score, a difference of 3.0 points [0.3, 5.8]. In the 21 days after the September
2026 live fixes there was no difference.

Those figures use the hitters who really started and the real starting pitcher. A replay of 2026 using each
team's previous lineup and the listed probable starter hit 22.6%, with 3.7% of picks not batting. Expect about that.

## How it runs

`.github/workflows/shadow-model.yml` starts when "Daily picks" finishes. It updates its own season files from
Baseball Savant and the MLB schedule, scores games that have not started, and files the day in R2 as
`shadow/log/YYYY-MM-DD.parquet`, with the live board as it stood at that moment. The first run of a day is the
record; later runs do nothing. If a download fails, the run stops and files nothing.

| Task | How |
|---|---|
| Build the season files (once, before opening day) | Actions, "Shadow model (silent)", Run workflow, `bootstrap` |
| Compare with the live score | the same, `report`; or `python -m shadow.report` with the R2 keys in `.env` |
| Look at one past day | `python -m shadow.run_daily --date 2027-04-20 --replay` |
| Tests | `python -m tests.shadow_smoke` |

Workflow logs are public, so they show counts and totals, never names.

## The test, fixed before opening day

Agreed by Pablo on 2026-12-22. It must not change once the first day is filed.

- **Measure:** daily ranking. For each day, how often a hitter who homered was ranked above one who did not
  (AUC), pooled over days, shadow minus live. Only hitters scored by both who batted.
- **When:** once, after the last regular-season day of 2027. `report` can be run sooner to see that it works, but
  not to decide.
- **Switch** if the 95% interval, resampling whole days, is entirely above zero.
- **Also reported:** hit rate of each card's top eight, where a pick who does not bat counts as a miss. One season
  cannot settle that figure, so it does not decide.

A full season should detect a ranking difference of about 0.011. The difference was 0.032 over 147 days of 2026,
and 0.006 [-0.022, 0.034] in the 21 days after the September fixes.

If the live score changes during the season (for example the open input fixes are merged), note the date. The test
still compares against whatever was live that day.

## Known limits

- It does not check injuries. When a lineup is not posted yet it uses the team's last one from the past 14 days.
- A team with no posted or recent lineup is skipped, which mostly affects opening day.
- The live card is swapped before first pitch when a pick is scratched. The comparison uses both cards as they
  stood in the morning.
- An unknown or first-time starter is treated as league average.
