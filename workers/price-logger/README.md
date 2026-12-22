# dingersonly-price-logger

Logs every sportsbook's home run prices once a minute, before and during games,
to a private R2 bucket. It feeds the 2027 betting tests. It does not touch the
picks, the site or `hr_bets.db`.

**Keep the data private.** PropLine's terms allow storing it and modelling on it
but ban resharing it in bulk, and this repo is public.

## Turning it on

Merging does not start anything. In order:

1. Get a free PropLine key at https://prop-line.com.
2. Put the Cloudflare account on the Workers Paid plan ($5 a month).
3. From `workers/price-logger/`:

   ```bash
   npm install
   npx wrangler login
   npx wrangler r2 bucket create mlb-hr-prices
   npx wrangler deploy --config wrangler.toml
   npx wrangler secret put PROPLINE_API_KEY --config wrangler.toml
   ```

Always pass `--config wrangler.toml`. Without it wrangler can pick up the site's
config in the repo root.

To stop it: `npx wrangler delete --config wrangler.toml`. The logged prices stay.

## How often it polls

| Situation | Every |
|---|---|
| A game is live, starts within the hour, or is up to 90 minutes late | 1 minute |
| A game starts within a day | 10 minutes |
| Nothing on | 60 minutes |

One request covers the whole slate. If fewer than 200 of the day's 1,000 free
requests are left, polls are spread out to last until the reset at 00:00 UTC.

## What it writes

`prices/<UTC date>/<HHMMSS>.ndjson.gz`, one JSON object per line. Each UTC day
opens with the full board; after that only changes are written.

- `k: "h"`: one per poll. `ok` false means we saw nothing that minute, so do not
  read it as a steady price. `games` lists each game, whether it is live, and
  each book with its price count and last update.
- `k: "p"`: a new or changed price. `price` is American odds. `off: 1` means the
  book had it suspended. `pid` is the MLB player id when PropLine knows it.
- `k: "x"`: the price is no longer offered.

Inning, pitcher, pitch count and results are joined later from MLB's feed.

## Tests

`npm test`

## Check in spring training

- Home run prices keep appearing after first pitch. If they don't, slow the
  one-minute polling down.
- FanDuel and DraftKings are in `games[].books`.
- Computing time per run in the Cloudflare dashboard.
