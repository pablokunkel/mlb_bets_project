import test from "node:test";
import assert from "node:assert/strict";
import { gunzipSync } from "node:zlib";
import { diff, nextPollMinutes } from "../src/core.js";
import { tick } from "../src/index.js";

const outcome = (price, x = {}) => ({
  name: "Over", description: "Jackson Chourio", player_id: "mlb:694192",
  point: 0.5, price, last_change_at: "a", last_seen_at: "b", ...x,
});
const game = (price, x = {}) => ({
  id: "539799", live: false, commence_time: "2027-04-01T20:00:00Z",
  home_team: "Rays", away_team: "Brewers",
  bookmakers: [{ key: "fanduel", markets: [{
    key: "batter_home_runs", description: "Home Runs", last_update: "u",
    suspended_at: null, outcomes: [outcome(price)],
  }] }],
  ...x,
});

function bucket() {
  const files = new Map();
  return {
    files,
    async get(k) {
      return files.has(k) ? { body: new Blob([files.get(k)]).stream() } : null;
    },
    async put(k, v) { files.set(k, Buffer.from(v)); },
    rows(k) { return gunzipSync(files.get(k)).toString().trim().split("\n").map(JSON.parse); },
  };
}
function serve(replies) {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init });
    const r = replies.shift();
    if (r instanceof Error) throw r;
    return new Response(JSON.stringify(r.body), {
      status: r.status ?? 200, headers: { "X-Daily-Remaining": String(r.left ?? 900) },
    });
  };
  return calls;
}
const at = (s) => new Date(`2027-04-01T${s}Z`);

test("only changes are logged", () => {
  const a = diff({}, [game(425)], "t1");
  assert.equal(a.rows.length, 1);
  assert.equal(a.rows[0].price, 425);
  assert.equal(diff(a.prices, [game(425)], "t2").rows.length, 0);
  assert.equal(diff(a.prices, [game(450)], "t2").rows[0].price, 450);
});

test("a suspended or pulled price is logged, a finished game is not", () => {
  const a = diff({}, [game(425)], "t1");
  const off = game(425);
  off.bookmakers[0].markets[0].suspended_at = "2027-04-01T21:00:00Z";
  assert.equal(diff(a.prices, [off], "t2").rows[0].off, 1);
  assert.equal(diff(a.prices, [game(425, { bookmakers: [] })], "t2").rows[0].k, "x");
  assert.equal(diff(a.prices, [], "t2").rows.length, 0);
});

test("one-sided books with no line are kept apart by player", () => {
  const g = game(425);
  g.bookmakers[0].markets[0].outcomes = [
    outcome(425, { name: "A", description: "A", player_id: null, point: null }),
    outcome(900, { name: "B", description: "B", player_id: null, point: null }),
  ];
  assert.equal(diff({}, [g], "t").rows.length, 2);
});

test("poll timing", () => {
  assert.equal(nextPollMinutes([], at("12:00:00"), 900), 60);
  assert.equal(nextPollMinutes([game(1)], at("12:00:00"), 900), 10);
  assert.equal(nextPollMinutes([game(1)], at("19:00:00"), 900), 1);
  assert.equal(nextPollMinutes([game(1, { live: true })], at("23:30:00"), 900), 1);
  assert.equal(nextPollMinutes([game(1, { live: true })], at("20:00:00"), 100), 3);
  assert.equal(nextPollMinutes([game(1, { live: true })], at("23:00:00"), 0), 60);
});

test("a normal busy day stays inside 1,000 requests", () => {
  // Late games run to 06:00 UTC; the next slate runs from 16:05 UTC past midnight.
  let left = 1000, polls = 0;
  for (let m = 0; m < 1440;) {
    const now = new Date(Date.UTC(2027, 5, 1, 0, m));
    const live = m < 360 || m >= 965;
    const start = new Date(Date.UTC(2027, 5, 1, 0, 965)).toISOString();
    const wait = nextPollMinutes([game(1, { live, commence_time: start })], now, --left);
    polls++; m += wait;
  }
  assert.ok(polls < 1000, `used ${polls}`);
});

test("a full run: baseline, skip, change, outage, recovery", async () => {
  const env = { PRICES: bucket(), PROPLINE_API_KEY: "k" };
  const calls = serve([
    { body: [game(425)] }, { body: [game(450)] }, new Error("boom"), { body: [game(450)] },
  ]);
  await tick(env, at("19:30:00"));
  assert.equal(calls[0].init.headers["X-API-Key"], "k");
  assert.equal(calls[0].url.includes("k="), false);
  let r = env.PRICES.rows("prices/2027-04-01/193000.ndjson.gz");
  assert.deepEqual([r[0].full, r[1].price], [true, 425]);

  assert.equal((await tick(env, at("19:30:30"))).skipped, true);

  await tick(env, at("19:31:00"));
  r = env.PRICES.rows("prices/2027-04-01/193100.ndjson.gz");
  assert.deepEqual([r[0].full, r.length, r[1].price], [false, 2, 450]);

  await tick(env, at("19:32:00"));
  r = env.PRICES.rows("prices/2027-04-01/193200.ndjson.gz");
  assert.deepEqual([r.length, r[0].ok, r[0].error], [1, false, "boom"]);

  await tick(env, at("19:33:00"));
  r = env.PRICES.rows("prices/2027-04-01/193300.ndjson.gz");
  assert.deepEqual([r.length, r[0].ok], [1, true]);
});

test("an outage at midnight does not lose the day's full board", async () => {
  const env = { PRICES: bucket(), PROPLINE_API_KEY: "k" };
  const g = game(425, { live: true });
  serve([{ body: [g] }, { status: 500, body: {} }, { body: [g] }]);
  await tick(env, at("23:59:00"));
  await tick(env, new Date("2027-04-02T00:00:00Z"));
  await tick(env, new Date("2027-04-02T00:01:00Z"));
  const r = env.PRICES.rows("prices/2027-04-02/000100.ndjson.gz");
  assert.deepEqual([r[0].full, r.length], [true, 2]);
});
