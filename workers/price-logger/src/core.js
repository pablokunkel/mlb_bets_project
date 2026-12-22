/** Pure logic for the price logger. No network or storage, so it can be tested. */

const MIN = 60_000;

export const utcDay = (d) => d.toISOString().slice(0, 10);

/**
 * Compare the board with the last known prices.
 *
 * prices: { "<game>|<book>|<market>|<player id>|<player>|<name>|<line>": "<price>|<0 or 1>" }
 *         where 1 means the book had the market suspended.
 * Rows:
 *   k "p"  new or changed price
 *   k "x"  price no longer offered while its game is still listed
 * A game that leaves the list altogether is dropped without "x" rows.
 */
export function diff(prev, events, t) {
  const prices = {};
  const rows = [];
  const games = [];
  const listed = new Set();

  for (const ev of events) {
    const id = String(ev.id);
    const books = [];
    for (const bk of ev.bookmakers ?? []) {
      let n = 0;
      let seen = "";
      for (const m of bk.markets ?? []) {
        if (m.key !== "batter_home_runs") continue;
        if ((m.last_update ?? "") > seen) seen = m.last_update;
        for (const o of m.outcomes ?? []) {
          if (o.price === null || o.price === undefined) continue;
          const key = [
            id, bk.key, m.description ?? "", o.player_id ?? "",
            o.description ?? "", o.name ?? "", o.point ?? "",
          ].join("|");
          if (key in prices) continue;
          n++;
          const off = m.suspended_at ? 1 : 0;
          const value = `${o.price}|${off}`;
          prices[key] = value;
          if (prev[key] === value) continue;
          rows.push({
            k: "p", t, game: id, book: bk.key, market: m.description ?? null,
            pid: o.player_id ?? null, player: o.description ?? null,
            name: o.name ?? null, line: o.point ?? null, price: o.price, off,
            changed: o.last_change_at ?? null, seen: o.last_seen_at ?? null,
          });
        }
      }
      if (n) books.push([bk.key, n, seen]);
    }
    listed.add(id);
    if (books.length) {
      games.push({
        id, live: !!ev.live, start: ev.commence_time,
        home: ev.home_team, away: ev.away_team, books,
      });
    }
  }

  for (const key of Object.keys(prev)) {
    if (key in prices) continue;
    const [game, book, market, pid, player, name, line] = key.split("|");
    if (!listed.has(game)) continue;
    rows.push({ k: "x", t, game, book, market, pid, player, name, line });
  }
  return { prices, rows, games };
}

/**
 * Minutes until the next poll.
 *   1   a game is live, starts within the hour, or is up to 90 minutes late
 *   10  a game starts within a day
 *   60  nothing on (off days, off-season)
 * If the daily request allowance runs low, polls are spread to last until it
 * resets at 00:00 UTC.
 */
export function nextPollMinutes(events, now, left) {
  let wait = 60;
  for (const ev of events) {
    const mins = (Date.parse(ev.commence_time) - now.getTime()) / MIN;
    if (ev.live || (mins <= 60 && mins > -90)) wait = Math.min(wait, 1);
    else if (mins > 0 && mins <= 24 * 60) wait = Math.min(wait, 10);
  }
  if (left !== null && left < 200) {
    const toReset = 24 * 60 - (now.getUTCHours() * 60 + now.getUTCMinutes());
    wait = Math.min(Math.max(wait, Math.ceil(toReset / Math.max(left - 10, 1))), toReset);
  }
  return wait;
}
