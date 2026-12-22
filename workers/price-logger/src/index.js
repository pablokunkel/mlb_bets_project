/**
 * dingersonly-price-logger: Cloudflare Worker
 *
 * Logs every sportsbook's home run prices, before and during games, so that
 * betting ideas can be tested against prices that were really on offer.
 *
 * scheduled() runs every minute. When a poll is due it makes one PropLine
 * request (one request covers the whole slate), compares the answer with the
 * last known prices and writes only what changed to a private R2 bucket.
 *
 * There is no public endpoint. PropLine's terms allow keeping the data but ban
 * resharing it in bulk, so never copy these files into this (public) repo or
 * onto the site.
 */

import { diff, nextPollMinutes, utcDay } from "./core.js";

const URL_ODDS =
  "https://api.prop-line.com/v1/sports/baseball_mlb/odds?markets=batter_home_runs";
const STATE_KEY = "state/latest.json.gz";
const FETCH_TIMEOUT_MS = 30_000;

async function gzip(text) {
  const stream = new Blob([text]).stream().pipeThrough(new CompressionStream("gzip"));
  return await new Response(stream).arrayBuffer();
}

async function gunzip(body) {
  return await new Response(body.pipeThrough(new DecompressionStream("gzip"))).text();
}

async function loadState(env) {
  const obj = await env.PRICES.get(STATE_KEY);
  return obj ? JSON.parse(await gunzip(obj.body)) : null;
}

export async function tick(env, now) {
  // A failed state read throws and skips this minute. Carrying on without it
  // would log the whole board again as if every price had just changed.
  const saved = await loadState(env);
  if (saved && now.getTime() < saved.nextPoll) return { skipped: true };

  const t = now.toISOString();
  const day = utcDay(now);
  // Each UTC day opens with the full board, so any day can be read alone.
  const fresh = !saved || saved.day !== day;
  const prev = fresh ? {} : saved.prices;

  let status = 0;
  let left = null;
  let events = null;
  let error = null;
  try {
    const resp = await fetch(URL_ODDS, {
      headers: { "X-API-Key": env.PROPLINE_API_KEY, "Accept-Encoding": "gzip" },
      signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
    });
    status = resp.status;
    const h = resp.headers.get("X-Daily-Remaining");
    left = h === null ? null : Number(h);
    if (!resp.ok) throw new Error(`status ${status}`);
    const data = await resp.json();
    if (!Array.isArray(data)) throw new Error("response is not a list of games");
    events = data;
  } catch (err) {
    error = String(err.message || err);
  }

  let rows;
  let state;
  if (events) {
    const d = diff(prev, events, t);
    const wait = nextPollMinutes(events, now, left);
    rows = [{ k: "h", t, ok: true, full: fresh, left, wait, games: d.games }, ...d.rows];
    state = { day, prices: d.prices, nextPoll: due(now, wait) };
  } else {
    // An outage is logged as an outage. The last known prices are kept, and
    // nothing is marked as pulled, because we did not see the board.
    const wait = status === 429 ? 10 : 1;
    rows = [{ k: "h", t, ok: false, status, left, wait, error }];
    state = {
      day: fresh ? null : day, // still owe today's opening full board
      prices: prev,
      nextPoll: due(now, wait),
    };
  }

  // Prices first, state second. If the second write fails, the next run repeats
  // a few changes, which is harmless. The other order could lose them.
  const name = `prices/${day}/${t.slice(11, 19).replaceAll(":", "")}.ndjson.gz`;
  await env.PRICES.put(name, await gzip(rows.map((r) => JSON.stringify(r)).join("\n") + "\n"));
  await env.PRICES.put(STATE_KEY, await gzip(JSON.stringify(state)));
  console.log(`price-logger ${t} ok=${!!events} rows=${rows.length - 1} left=${left} ${error || ""}`);
  return { name, rows: rows.length };
}

// Ten seconds early, so that cron jitter can't turn 1 minute into 2.
const due = (now, wait) => now.getTime() + wait * 60_000 - 10_000;

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(tick(env, new Date(event.scheduledTime)));
  },
};
