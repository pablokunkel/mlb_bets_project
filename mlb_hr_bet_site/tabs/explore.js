/* Explore tab: hitter vs pitcher history, game logs and a combo leaderboard.
   Everything is computed in the browser from data/explore/ (one packed file of
   plate appearances per season, written by build_explorer_data.py). The core
   half has no DOM use, so tests/explore_smoke.js can run it in Node. */
(function () {
  'use strict';

  // ══ Core: decoding, filters, sums ═════════════════════════════════════
  const FORMAT = 1;
  const TEAMS = {
    ATH: 'Athletics', ATL: 'Braves', AZ: 'Diamondbacks', BAL: 'Orioles', BOS: 'Red Sox', CHC: 'Cubs',
    CIN: 'Reds', CLE: 'Cleveland', COL: 'Rockies', CWS: 'White Sox', DET: 'Tigers', HOU: 'Astros',
    KC: 'Royals', LAA: 'Angels', LAD: 'Dodgers', MIA: 'Marlins', MIL: 'Brewers', MIN: 'Twins',
    NYM: 'Mets', NYY: 'Yankees', PHI: 'Phillies', PIT: 'Pirates', SD: 'Padres', SEA: 'Mariners',
    SF: 'Giants', STL: 'Cardinals', TB: 'Rays', TEX: 'Rangers', TOR: 'Blue Jays', WSH: 'Nationals'
  };
  const PITCH_NAMES = {
    FF: 'Four-seam', SI: 'Sinker', FT: 'Two-seam', FC: 'Cutter', SL: 'Slider', ST: 'Sweeper', SV: 'Slurve',
    CU: 'Curveball', KC: 'Knuckle curve', CS: 'Slow curve', CH: 'Changeup', FS: 'Splitter', FO: 'Forkball',
    SC: 'Screwball', KN: 'Knuckleball', EP: 'Eephus', FA: 'Fastball'
  };
  const PITCH_GROUPS = {
    fast: ['Any fastball', ['FF', 'SI', 'FT', 'FC', 'FA']],
    brk: ['Any breaking ball', ['SL', 'ST', 'SV', 'CU', 'KC', 'CS']],
    off: ['Any offspeed', ['CH', 'FS', 'FO', 'SC', 'KN', 'EP']]
  };
  const EVENT_NAMES = {
    single: 'Single', double: 'Double', triple: 'Triple', home_run: 'Home run', walk: 'Walk',
    intent_walk: 'Intentional walk', hit_by_pitch: 'Hit by pitch', strikeout: 'Strikeout',
    strikeout_double_play: 'Strikeout, double play', field_out: 'Out', grounded_into_double_play: 'Double play',
    double_play: 'Double play', triple_play: 'Triple play', field_error: 'Reached on error',
    fielders_choice: "Fielder's choice", fielders_choice_out: "Fielder's choice", force_out: 'Force out',
    sac_fly: 'Sac fly', sac_fly_double_play: 'Sac fly, double play', sac_bunt: 'Sac bunt',
    sac_bunt_double_play: 'Sac bunt, double play', catcher_interf: "Catcher's interference"
  };
  const NOT_AB = new Set(['walk', 'intent_walk', 'hit_by_pitch', 'sac_fly', 'sac_fly_double_play', 'sac_bunt',
    'sac_bunt_double_play', 'catcher_interf']);
  // Kind of result, as one small number per event code.
  const K = { OUT: 0, S1: 1, S2: 2, S3: 3, HR: 4, BB: 5, HBP: 6, SO: 7, SF: 8, OTHER: 9 };
  const KIND_OF = {
    single: K.S1, double: K.S2, triple: K.S3, home_run: K.HR, walk: K.BB, intent_walk: K.BB,
    hit_by_pitch: K.HBP, strikeout: K.SO, strikeout_double_play: K.SO, sac_fly: K.SF, sac_fly_double_play: K.SF,
    sac_bunt: K.OTHER, sac_bunt_double_play: K.OTHER, catcher_interf: K.OTHER
  };
  const NONE = -128;

  // Code lists from index.json, turned into lookup arrays.
  const codes = { events: [], pitches: [], kind: [], ab: [] };
  function setCodes(events, pitches) {
    codes.events = events; codes.pitches = pitches;
    codes.kind = events.map(e => KIND_OF[e] || K.OUT);
    codes.ab = events.map(e => (NOT_AB.has(e) ? 0 : 1));
  }

  /* Decode one season (already gunzipped) and work out what the file leaves
     implicit: each row's game, the hitter's lineup spot, whether the pitcher
     started, and how many times the pitcher has now faced him that day. */
  function decode(buf) {
    const hlen = new DataView(buf).getUint32(0, true);
    const S = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 4, hlen)));
    if (S.format !== FORMAT) throw new Error('Explore data format ' + S.format + ', expected ' + FORMAT);
    let at = 4 + hlen;
    const n = S.n;
    for (const [name, type] of S.columns) {
      const size = type === 'u2' ? 2 : 1;
      const part = buf.slice(at, at + n * size);
      S[name] = type === 'u2' ? new Uint16Array(part) : type === 'i1' ? new Int8Array(part) : new Uint8Array(part);
      at += n * size;
    }
    S.games = S.games.map(g => ({
      pk: g[0], date: g[1], month: +g[1].slice(5, 7), home: g[2], away: g[3], venue: S.venues[g[4]][0],
      night: g[5], temp: g[6], hs: g[7], as: g[8], n: g[9]
    }));
    S.game = new Uint16Array(n); S.slot = new Uint8Array(n); S.starter = new Uint8Array(n); S.tto = new Uint8Array(n);
    let i = 0;
    S.games.forEach((g, gi) => {
      g.from = i;
      const count = [0, 0], first = [-1, -1], met = new Map();
      for (const end = i + g.n; i < end; i++) {
        const side = (S.flags[i] >> 2) & 1;
        if (first[side] < 0) { first[side] = S.pitcher[i]; if (side) g.spAway = S.pitcher[i]; else g.spHome = S.pitcher[i]; }
        S.game[i] = gi;
        S.slot[i] = (count[side]++ % 9) + 1;
        S.starter[i] = S.pitcher[i] === first[side] ? 1 : 0;
        const key = S.pitcher[i] * 65536 + S.batter[i], m = (met.get(key) || 0) + 1;
        met.set(key, m); S.tto[i] = m;
      }
    });
    S.where = new Map(S.players.map((id, k) => [id, k]));
    return S;
  }

  const newSum = () => ({ pa: 0, ab: 0, s1: 0, s2: 0, s3: 0, hr: 0, bb: 0, hbp: 0, so: 0, sf: 0, runs: 0, seen: 0,
    bbe: 0, evSum: 0, evMax: 0, hard: 0, barrel: 0, far: 0 });
  function add(t, S, i) {
    const e = S.event[i], ev = S.ev[i];
    t.pa++; t.ab += codes.ab[e]; t.runs += S.runs[i]; t.seen += S.seen[i];
    switch (codes.kind[e]) {
      case K.S1: t.s1++; break; case K.S2: t.s2++; break; case K.S3: t.s3++; break;
      case K.HR: t.hr++; if (S.dist[i] > t.far) t.far = S.dist[i]; break;
      case K.BB: t.bb++; break; case K.HBP: t.hbp++; break; case K.SO: t.so++; break; case K.SF: t.sf++; break;
    }
    if (ev) {
      const mph = ev / 10;
      t.bbe++; t.evSum += mph; if (mph > t.evMax) t.evMax = mph;
      if (mph >= 95) t.hard++;
      if (S.count[i] & 32) t.barrel++;
    }
  }
  const div = (a, b) => (b ? a / b : null);
  const hits = t => t.s1 + t.s2 + t.s3 + t.hr;
  const bases = t => t.s1 + 2 * t.s2 + 3 * t.s3 + 4 * t.hr;
  const avg = t => div(hits(t), t.ab);
  const obp = t => div(hits(t) + t.bb + t.hbp, t.ab + t.bb + t.hbp + t.sf);
  const slg = t => div(bases(t), t.ab);
  const ops = t => (t.ab ? obp(t) + slg(t) : null);

  /* Filters. Each entry makes a test (S, row) -> bool for one chosen value.
     `game: true` tests a whole game at once, which is much cheaper. */
  const two = (f) => (v) => (S, i) => f(S, i) === (v === '1');
  const FILTERS = {
    hand: { label: 'Pitcher throws', opts: [['L', 'Left'], ['R', 'Right']],
      make: v => (S, i) => ((S.flags[i] >> 1) & 1) === (v === 'L' ? 1 : 0) },
    side: { label: 'Hitter bats', opts: [['L', 'Left'], ['R', 'Right']],
      make: v => (S, i) => (S.flags[i] & 1) === (v === 'L' ? 1 : 0) },
    pitch: { label: 'Last pitch', opts: () => Object.entries(PITCH_GROUPS).map(([k, g]) => [k, g[0]])
      .concat(['FF', 'SI', 'FC', 'SL', 'ST', 'CU', 'KC', 'CH', 'FS', 'KN', 'EP'].map(p => [p, PITCH_NAMES[p]])),
      make: v => { const ok = codes.pitches.map(p => (PITCH_GROUPS[v] ? PITCH_GROUPS[v][1].includes(p) : p === v));
        return (S, i) => ok[S.pitch[i]]; } },
    velo: { label: 'Pitch speed', opts: [['0-79', 'Under 80 mph'], ['80-89', '80 to 89'], ['90-94', '90 to 94'],
      ['95-97', '95 to 97'], ['98-120', '98 and up']],
      make: v => { const [a, b] = v.split('-').map(Number); return (S, i) => S.velo[i] > 0 && S.velo[i] >= a && S.velo[i] <= b; } },
    count: { label: 'Count', opts: [['first', 'First pitch'], ['two', 'Two strikes'], ['full', 'Full count'],
      ['ahead', 'Hitter ahead'], ['behind', 'Hitter behind']],
      make: v => (S, i) => { const b = (S.count[i] >> 2) & 7, s = S.count[i] & 3;
        return v === 'first' ? S.seen[i] === 1 : v === 'two' ? s === 2 : v === 'full' ? b === 3 && s === 2
          : v === 'ahead' ? b > s : s > b; } },
    on: { label: 'Runners', opts: [['none', 'Bases empty'], ['any', 'Anyone on'], ['risp', 'Scoring position'], ['full', 'Bases loaded']],
      make: v => (S, i) => { const r = S.flags[i] >> 5;
        return v === 'none' ? r === 0 : v === 'any' ? r > 0 : v === 'risp' ? r > 1 : r === 7; } },
    outs: { label: 'Outs', opts: [['0', 'None'], ['1', 'One'], ['2', 'Two']],
      make: v => (S, i) => ((S.flags[i] >> 3) & 3) === +v },
    inn: { label: 'Inning', opts: [['1-1', 'First'], ['1-3', '1 to 3'], ['4-6', '4 to 6'], ['7-9', '7 to 9'], ['10-99', 'Extras']],
      make: v => { const [a, b] = v.split('-').map(Number); return (S, i) => S.inning[i] >= a && S.inning[i] <= b; } },
    slot: { label: 'Lineup spot', opts: [['1-2', '1st or 2nd'], ['3-5', '3rd to 5th'], ['6-9', '6th to 9th']]
      .concat([1, 2, 3, 4, 5, 6, 7, 8, 9].map(k => [k + '-' + k, 'Batting ' + k])),
      make: v => { const [a, b] = v.split('-').map(Number); return (S, i) => S.slot[i] >= a && S.slot[i] <= b; } },
    role: { label: 'Pitcher role', opts: [['1', 'Starter'], ['0', 'Reliever']], make: two((S, i) => S.starter[i] === 1) },
    tto: { label: 'Meeting that day', opts: [['1', 'First'], ['2', 'Second'], ['3', 'Third or later']],
      make: v => (S, i) => (v === '3' ? S.tto[i] >= 3 : S.tto[i] === +v) },
    where: { label: 'Hitter is', opts: [['1', 'At home'], ['0', 'On the road']], make: two((S, i) => (S.flags[i] & 4) > 0) },
    bt: { label: 'Hitting team', opts: () => Object.entries(TEAMS),
      make: v => (S, i) => { const g = S.games[S.game[i]]; return (S.flags[i] & 4 ? g.home : g.away) === v; } },
    pt: { label: 'Pitching team', opts: () => Object.entries(TEAMS),
      make: v => (S, i) => { const g = S.games[S.game[i]]; return (S.flags[i] & 4 ? g.away : g.home) === v; } },
    park: { label: 'Park', opts: null, game: true, make: v => g => g.venue === +v },
    night: { label: 'Time of day', opts: [['0', 'Day'], ['1', 'Night']], game: true, make: v => g => g.night === +v },
    temp: { label: 'Temperature', opts: [['-50-54', 'Under 55°'], ['55-69', '55° to 69°'], ['70-84', '70° to 84°'], ['85-130', '85° and up']],
      game: true, make: v => { const m = v.match(/^(-?\d+)-(\d+)$/); return g => g.temp != null && g.temp >= +m[1] && g.temp <= +m[2]; } },
    month: { label: 'Month', opts: [['4', 'March and April'], ['5', 'May'], ['6', 'June'], ['7', 'July'], ['8', 'August'], ['9', 'September on']],
      game: true, make: v => g => Math.min(9, Math.max(4, g.month)) === +v }
  };

  /* Visit every row that passes. who = {batter, pitcher} narrows to one player each. */
  function scan(seasons, filters, who, visit) {
    const row = [], game = [];
    for (const [k, v] of Object.entries(filters || {})) {
      if (v === '' || v == null || !FILTERS[k]) continue;
      (FILTERS[k].game ? game : row).push(FILTERS[k].make(v));
    }
    for (const S of seasons) {
      let b = -1, p = -1;
      if (who && who.batter) { b = S.where.has(who.batter) ? S.where.get(who.batter) : -2; }
      if (who && who.pitcher) { p = S.where.has(who.pitcher) ? S.where.get(who.pitcher) : -2; }
      if (b === -2 || p === -2) continue;
      for (const g of S.games) {
        if (!game.every(f => f(g))) continue;
        next: for (let i = g.from, end = g.from + g.n; i < end; i++) {
          if (b >= 0 && S.batter[i] !== b) continue;
          if (p >= 0 && S.pitcher[i] !== p) continue;
          for (let k = 0; k < row.length; k++) if (!row[k](S, i)) continue next;
          visit(S, i, g);
        }
      }
    }
  }
  function sumOf(seasons, filters, who) {
    const t = newSum(); scan(seasons, filters, who, (S, i) => add(t, S, i)); return t;
  }

  // Ways to split or group rows. key() returns a string or number.
  const batTeam = (S, i, g) => (S.flags[i] & 4 ? g.home : g.away);
  const pitTeam = (S, i, g) => (S.flags[i] & 4 ? g.away : g.home);
  const countName = (S, i) => ((S.count[i] >> 2) & 7) + '-' + (S.count[i] & 3);
  const GROUPS = {
    batter: { label: 'hitters', key: (S, i) => S.players[S.batter[i]] },
    pitcher: { label: 'pitchers', key: (S, i) => S.players[S.pitcher[i]] },
    pair: { label: 'hitter and pitcher pairs', key: (S, i) => S.players[S.batter[i]] * 1e7 + S.players[S.pitcher[i]] },
    bteam: { label: 'hitting teams', key: batTeam }, pteam: { label: 'pitching teams', key: pitTeam },
    park: { label: 'parks', key: (S, i, g) => g.venue },
    pitch: { label: 'pitch types', key: (S, i) => codes.pitches[S.pitch[i]] },
    velo: { label: 'pitch speeds', key: (S, i) => S.velo[i] },
    count: { label: 'counts', key: countName }, slot: { label: 'lineup spots', key: (S, i) => S.slot[i] },
    inn: { label: 'innings', key: (S, i) => Math.min(10, S.inning[i]) },
    month: { label: 'months', key: (S, i, g) => Math.min(10, Math.max(3, g.month)) },
    season: { label: 'seasons', key: S => S.season },
    hand: { label: 'pitcher hands', key: (S, i) => (S.flags[i] & 2 ? 'L' : 'R') },
    side: { label: 'hitter sides', key: (S, i) => (S.flags[i] & 1 ? 'L' : 'R') },
    where: { label: 'home and road', key: (S, i) => (S.flags[i] & 4 ? 'Home' : 'Road') },
    night: { label: 'day and night', key: (S, i, g) => (g.night ? 'Night' : 'Day') },
    on: { label: 'base situations', key: (S, i) => S.flags[i] >> 5 },
    role: { label: 'pitcher roles', key: (S, i) => (S.starter[i] ? 'Starter' : 'Reliever') }
  };
  function groupBy(seasons, filters, who, by) {
    const out = new Map(), key = GROUPS[by].key;
    scan(seasons, filters, who, (S, i, g) => {
      const k = key(S, i, g);
      let t = out.get(k); if (!t) out.set(k, t = newSum());
      add(t, S, i);
    });
    return out;
  }

  const core = { decode, setCodes, scan, sumOf, groupBy, newSum, add, avg, obp, slg, ops, hits, bases, FILTERS, GROUPS, codes, K };
  if (typeof module !== 'undefined' && module.exports) { module.exports = core; return; }

  // ══ Page ══════════════════════════════════════════════════════════════
  const panel = document.getElementById('panel-explore');
  if (!panel) return;
  const BASE = 'data/explore/';
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
  const $ = s => panel.querySelector(s);
  const rate3 = v => (v == null ? '–' : v >= 1 ? v.toFixed(3) : v.toFixed(3).slice(1));
  const pct = (v, d = 1) => (v == null ? '–' : (100 * v).toFixed(d) + '%');
  const int = v => (v == null ? '–' : Math.round(v).toLocaleString('en-US'));
  const plural = (n, w, many) => int(n) + ' ' + (n === 1 ? w : many || w + 's');
  const MONTHS = ['', 'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const shortDate = (d, year) => MONTHS[+d.slice(5, 7)] + ' ' + (+d.slice(8, 10)) + (year ? ', ' + d.slice(0, 4) : '');
  const face = (id, cls) => `<img class="xp-face ${cls || ''}" loading="lazy" alt="" src="https://img.mlbstatic.com/mlb-photos/image/upload/d_people:generic:headshot:67:current.png/w_120,q_auto:best/v1/people/${+id}/headshot/67/current">`;

  let IDX = null;                 // index.json
  let people = new Map();         // id -> player
  const parks = new Map();        // venue id -> latest name
  const loaded = new Map();       // season -> promise of decoded season
  const ready = new Map();        // season -> decoded season

  const latest = () => IDX.seasons[IDX.seasons.length - 1].season;
  const st = {
    view: 'matchup',
    m: { b: null, p: null },
    log: { id: null, role: 'bat', season: null, f: {}, split: 'hand' },
    c: { by: 'batter', metric: 'hr', from: null, to: null, min: '', f: {} }
  };

  async function gunzip(resp) {
    const buf = await resp.arrayBuffer(), b = new Uint8Array(buf, 0, 2);
    // Some hosts unzip a .gz on the way, so look at the bytes, not the name.
    if (b[0] !== 0x1f || b[1] !== 0x8b) return buf;
    if (typeof DecompressionStream === 'undefined') throw new Error('This browser is too old to open the data files.');
    return new Response(new Blob([buf]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer();
  }
  function loadSeason(y) {
    if (!loaded.has(y)) {
      const meta = IDX.seasons.find(s => s.season === y);
      loaded.set(y, fetch(`${BASE}pa_${y}.bin.gz?v=${meta.through}-${meta.pa}`).then(async r => {
        if (!r.ok) throw new Error(`Season ${y} did not load (HTTP ${r.status}).`);
        const S = decode(await gunzip(r));
        ready.set(y, S);
        for (const [id, name] of S.venues) {
          const old = parks.get(id);
          if (!old || old.y < y) parks.set(id, { y, name });
        }
        return S;
      }).catch(e => { loaded.delete(y); throw e; }));
    }
    return loaded.get(y);
  }
  // Load several seasons, three at a time, saying how far along it is.
  async function loadSeasons(from, to, note) {
    const want = IDX.seasons.map(s => s.season).filter(y => y >= from && y <= to);
    const queue = want.filter(y => !ready.has(y)).reverse(), total = queue.length;
    let done = 0;
    const say = () => { if (total && note) note(`Loading seasons: ${done} of ${total}`); };
    say();
    await Promise.all([0, 1, 2].map(async () => {
      while (queue.length) { await loadSeason(queue.shift()); done++; say(); }
    }));
    return want.map(y => ready.get(y));
  }

  const nameOf = id => (people.get(id) || {}).name || 'Player ' + id;
  const teamName = t => TEAMS[t] || t;
  const parkName = id => (parks.get(+id) || {}).name || 'Park ' + id;
  const mostlyPitches = p => p.bf > p.pa;

  // ── Small building blocks ──
  const seg = (name, opts, on) => `<div class="xp-seg" role="group">` + opts.map(([v, l]) =>
    `<button type="button" data-${name}="${esc(v)}" aria-pressed="${v === on}">${esc(l)}</button>`).join('') + '</div>';
  const select = (id, label, opts, val, blank) => `<label class="xp-field"><span>${esc(label)}</span><select id="${id}">` +
    (blank ? `<option value="">${esc(blank)}</option>` : '') + opts.map(([v, l]) =>
      `<option value="${esc(v)}"${String(v) === String(val) ? ' selected' : ''}>${esc(l)}</option>`).join('') + '</select></label>';
  const empty = msg => `<div class="xp-empty">${msg}</div>`;

  /* A sortable table. cols: {h, v(row) sort value, c(row) cell html, cls, tip}.
     The caller handles row clicks through opts.onRow. */
  function table(host, cols, rows, opts) {
    const o = Object.assign({ sort: 0, desc: true, limit: 50 }, opts);
    let shown = o.limit;
    const draw = () => {
      const col = cols[o.sort];
      if (col.v) {
        rows.sort((a, b) => {
          const x = col.v(a), y = col.v(b);
          if (x == null || y == null) return (x == null) - (y == null);
          return (x < y ? -1 : x > y ? 1 : 0) * (o.desc ? -1 : 1);
        });
      }
      host.innerHTML = '<div class="xp-scroll"><table class="xp-table"><thead><tr>' + cols.map((c, k) =>
        `<th class="${c.cls || ''}"${c.v ? ` aria-sort="${k === o.sort ? (o.desc ? 'descending' : 'ascending') : 'none'}"` : ''}>` +
        (c.v ? `<button type="button" data-k="${k}"${c.tip ? ` title="${esc(c.tip)}"` : ''}>${esc(c.h)}</button>` : esc(c.h)) + '</th>').join('') +
        '</tr></thead><tbody>' + rows.slice(0, shown).map((r, n) =>
          `<tr data-n="${n}"${o.onRow ? ' class="xp-click" tabindex="0"' : ''}>` + cols.map(c => `<td class="${c.cls || ''}">${c.c(r, n)}</td>`).join('') + '</tr>').join('') +
        '</tbody></table></div>' + (rows.length > shown
        ? `<button type="button" class="xp-btn xp-more">Show more (${int(rows.length - shown)} left)</button>` : '');
      host.querySelectorAll('th button').forEach(b => b.onclick = () => {
        const k = +b.dataset.k;
        o.desc = k === o.sort ? !o.desc : !cols[k].asc;
        o.sort = k; draw();
        host.querySelector(`th button[data-k="${k}"]`).focus();
      });
      const more = host.querySelector('.xp-more');
      if (more) more.onclick = () => { shown += 100; draw(); };
      if (o.onRow) host.querySelectorAll('tbody tr').forEach(tr => {
        const go = () => o.onRow(rows[+tr.dataset.n], tr);
        tr.onclick = go;
        tr.onkeydown = e => { if (e.target === tr && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); go(); } };
      });
    };
    draw();
  }

  // Player search box with a keyboard-friendly list.
  const plain = s => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  function picker(host, o) {
    const id = 'xp-pk-' + o.key, cur = o.value && people.get(o.value);
    host.innerHTML = `<label class="xp-field xp-pick"><span>${esc(o.label)}</span>
      <input id="${id}" type="text" role="combobox" autocomplete="off" spellcheck="false" aria-expanded="false" aria-controls="${id}-l"
        placeholder="${esc(o.hint)}" value="${esc(cur ? cur.name : '')}">
      ${cur && o.clear ? `<button type="button" class="xp-x" aria-label="Clear ${esc(o.label.toLowerCase())}">×</button>` : ''}
      <div class="xp-list" id="${id}-l" role="listbox" hidden></div></label>`;
    const inp = host.querySelector('input'), list = host.querySelector('.xp-list');
    let found = [], at = 0;
    const close = () => { list.hidden = true; inp.setAttribute('aria-expanded', 'false'); inp.removeAttribute('aria-activedescendant'); };
    const pick = p => { close(); o.onPick(p.id); };
    const mark = () => [...list.children].forEach((el, k) => {
      el.setAttribute('aria-selected', k === at);
      if (k === at) { inp.setAttribute('aria-activedescendant', el.id); el.scrollIntoView({ block: 'nearest' }); }
    });
    const open = () => {
      const words = plain(cur && inp.value === cur.name ? '' : inp.value).split(/\s+/).filter(Boolean);
      found = o.pool.filter(p => words.every(w => p.find.includes(w))).slice(0, 12); at = 0;
      list.innerHTML = found.length ? found.map((p, k) => `<div role="option" id="${id}-${k}" data-k="${k}">${esc(p.name)}
        <small>${esc(p.team)} · ${p.first === p.last ? p.first : p.first + ' to ' + p.last} · ${esc(o.stat(p))}</small></div>`).join('')
        : '<div class="xp-none">Nobody by that name since 2015</div>';
      list.hidden = false; inp.setAttribute('aria-expanded', 'true');
      if (found.length) mark();
    };
    inp.onfocus = () => { inp.select(); open(); };
    inp.oninput = open;
    inp.onblur = () => { close(); inp.value = cur ? cur.name : ''; };
    inp.onkeydown = e => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        if (list.hidden) return open();
        if (found.length) { at = (at + (e.key === 'ArrowDown' ? 1 : found.length - 1)) % found.length; mark(); }
      } else if (e.key === 'Enter' && !list.hidden && found[at]) { e.preventDefault(); pick(found[at]); }
      else if (e.key === 'Escape') close();
    };
    // mousedown, not click: it runs before the input's blur hides the list.
    list.onmousedown = e => { e.preventDefault(); const el = e.target.closest('[data-k]'); if (el) pick(found[+el.dataset.k]); };
    const x = host.querySelector('.xp-x');
    if (x) x.onclick = e => { e.preventDefault(); o.onPick(null); };
  }

  // ── Tooltip shared by the charts ──
  const tip = document.createElement('div');
  tip.className = 'xp-tip'; tip.hidden = true; document.body.appendChild(tip);
  function bindTips(host, html) {
    const show = (el, x, y) => {
      tip.innerHTML = html(+el.dataset.t); tip.hidden = false;
      const w = tip.offsetWidth, h = tip.offsetHeight;
      tip.style.left = Math.max(6, Math.min(innerWidth - w - 6, x - w / 2)) + 'px';
      tip.style.top = (y - h - 12 < 6 ? y + 16 : y - h - 12) + 'px';
    };
    host.onpointermove = host.onpointerdown = e => {
      const el = e.target.closest('[data-t]');
      if (el) show(el, e.clientX, e.clientY); else tip.hidden = true;
    };
    host.onpointerleave = () => { tip.hidden = true; };
  }
  addEventListener('scroll', () => { tip.hidden = true; }, { passive: true });

  // ── One plate appearance ──
  const pitchName = c => PITCH_NAMES[c] || (c || 'Not recorded');
  const kindClass = e => { const k = codes.kind[e]; return k === K.HR ? 'hr' : k >= 1 && k <= 3 ? 'hit' : k === K.BB || k === K.HBP ? 'bb' : 'out'; };
  const result = (S, i) => { const k = kindClass(S.event[i]);
    return `<span class="xp-res ${k}">${k === 'hr' ? '★ ' : ''}${esc(EVENT_NAMES[codes.events[S.event[i]]])}</span>`; };
  const contact = (S, i) => [S.ev[i] ? (S.ev[i] / 10).toFixed(1) + ' mph' : '', S.ev[i] ? S.angle[i] + '°' : '',
    S.dist[i] ? S.dist[i] + ' ft' : ''].filter(Boolean).join(', ');
  const paTip = ([S, i]) => { const g = S.games[S.game[i]];
    return `<b>${esc(EVENT_NAMES[codes.events[S.event[i]]])}</b><br>${shortDate(g.date, true)}, ${esc(parkName(g.venue))}<br>` +
      `${S.velo[i] ? S.velo[i] + ' mph ' : ''}${S.pitch[i] ? esc(pitchName(codes.pitches[S.pitch[i]]).toLowerCase()) : ''}` + (contact(S, i) ? '<br>' + contact(S, i) : ''); };
  function paCols(show) {
    const c = [
      { h: 'Date', v: r => r[0].games[r[0].game[r[1]]].date + String(r[1]).padStart(7, '0'), c: ([S, i]) => shortDate(S.games[S.game[i]].date, true) }];
    if (show.batter) c.push({ h: 'Hitter', c: ([S, i]) => esc(nameOf(S.players[S.batter[i]])) });
    if (show.pitcher) c.push({ h: 'Pitcher', c: ([S, i]) => esc(nameOf(S.players[S.pitcher[i]])) });
    c.push(
      { h: 'Result', c: ([S, i]) => result(S, i) },
      { h: 'Pitch', c: ([S, i]) => (S.pitch[i] ? esc(pitchName(codes.pitches[S.pitch[i]])) : '–') + (S.velo[i] ? ' <span class="xp-dim">' + S.velo[i] + '</span>' : '') },
      { h: 'Exit speed', cls: 'num', tip: 'Miles per hour off the bat', v: ([S, i]) => S.ev[i] || null, c: ([S, i]) => (S.ev[i] ? (S.ev[i] / 10).toFixed(1) : '–') },
      { h: 'Angle', cls: 'num', v: ([S, i]) => (S.ev[i] ? S.angle[i] : null), c: ([S, i]) => (S.ev[i] ? S.angle[i] + '°' : '–') },
      { h: 'Distance', cls: 'num', v: ([S, i]) => S.dist[i] || null, c: ([S, i]) => (S.dist[i] ? S.dist[i] + ' ft' : '–') },
      { h: 'Inning', cls: 'num', c: ([S, i]) => S.inning[i] },
      { h: 'Count', cls: 'num', c: ([S, i]) => countName(S, i) },
      { h: 'Park', c: ([S, i, g]) => esc(parkName(S.games[S.game[i]].venue)) });
    return c;
  }

  // ── Spray chart: where the ball landed, by angle and distance ──
  function spray(host, rows) {
    const pts = rows.filter(([S, i]) => S.spray[i] !== NONE && S.dist[i] > 0 && Math.abs(S.spray[i]) <= 60);
    if (!pts.length) { host.innerHTML = empty('No tracked batted balls.'); return; }
    const X = (a, d) => 210 + Math.sin(a * Math.PI / 180) * d * 0.82, Y = (a, d) => 372 - Math.cos(a * Math.PI / 180) * d * 0.82;
    const arc = d => `M${X(-45, d)} ${Y(-45, d)}A${d * 0.82} ${d * 0.82} 0 0 1 ${X(45, d)} ${Y(45, d)}`;
    const wall = []; // a generic park: 330 ft down the lines, 400 ft to center
    for (let a = -45; a <= 45; a += 3) wall.push(X(a, 330 + 70 * Math.cos(a * 2 * Math.PI / 180)) + ' ' + Y(a, 330 + 70 * Math.cos(a * 2 * Math.PI / 180)));
    const order = { out: 0, bb: 0, hit: 1, hr: 2 };
    const ds = pts.map((r, t) => [r, t]).sort((a, b) => order[kindClass(a[0][0].event[a[0][1]])] - order[kindClass(b[0][0].event[b[0][1]])]);
    host.innerHTML = `<svg class="xp-spray" viewBox="0 0 420 385" role="img" aria-label="Spray chart of ${pts.length} batted balls, listed in the table below">
      <path class="grass" d="M${wall.join('L')}L210 372Z"/><path class="dirt" d="${arc(150)}L210 372Z"/>
      ${[200, 300, 400].map(d => `<path class="ring" d="${arc(d)}"/><text x="${X(0, d)}" y="${Y(0, d) - 3}">${d}</text>`).join('')}
      <path class="line" d="M${X(-45, 330)} ${Y(-45, 330)}L210 372L${X(45, 330)} ${Y(45, 330)}"/>
      ${ds.map(([[S, i], t]) => { const k = kindClass(S.event[i]), x = X(S.spray[i], S.dist[i]), y = Y(S.spray[i], S.dist[i]);
        return `<g data-t="${t}"><circle class="hitbox" cx="${x}" cy="${y}" r="11"/>` + (k === 'hr'
          ? `<path class="hr" transform="translate(${x} ${y})" d="M0-8 2.2-2.6 8-2.4 3.5 1.2 5 7 0 3.7-5 7-3.5 1.2-8-2.4-2.2-2.6Z"/>`
          : `<circle class="${k}" cx="${x}" cy="${y}" r="4.5"/>`) + '</g>'; }).join('')}</svg>
      <div class="xp-key"><span><i class="hr">★</i>Home run</span><span><i class="hit"></i>Other hit</span><span><i class="out"></i>Out</span></div>
      <p class="xp-note">The fence is a typical park, not the one each ball was hit in.</p>`;
    bindTips(host, t => paTip(pts[t]));
  }

  const statCols = first => [first,
    { h: 'PA', cls: 'num', tip: 'Plate appearances', v: r => r.t.pa, c: r => int(r.t.pa) },
    { h: 'HR', cls: 'num', v: r => r.t.hr, c: r => `<b class="${r.t.hr ? 'xp-hr' : ''}">${int(r.t.hr)}</b>` },
    { h: 'HR rate', cls: 'num', tip: 'Home runs per plate appearance', v: r => div(r.t.hr, r.t.pa), c: r => pct(div(r.t.hr, r.t.pa)) },
    { h: 'AVG', cls: 'num', v: r => avg(r.t), c: r => rate3(avg(r.t)) },
    { h: 'OPS', cls: 'num', tip: 'On-base plus slugging', v: r => ops(r.t), c: r => rate3(ops(r.t)) },
    { h: 'K', cls: 'num', tip: 'Strikeouts per plate appearance', v: r => div(r.t.so, r.t.pa), c: r => pct(div(r.t.so, r.t.pa), 0) },
    { h: 'BB', cls: 'num', tip: 'Walks per plate appearance', v: r => div(r.t.bb, r.t.pa), c: r => pct(div(r.t.bb, r.t.pa), 0) },
    { h: 'Barrels', cls: 'num', tip: 'Batted balls with ideal speed and angle for extra bases', v: r => r.t.barrel, c: r => int(r.t.barrel) }];

  // ── View 1: matchup ──
  let runNo = 0;                  // newest render wins if the user clicks ahead
  async function viewMatchup(host) {
    const { b, p } = st.m, my = ++runNo;
    host.innerHTML = `<div class="xp-bar"><div id="xpB"></div><div class="xp-vs">vs</div><div id="xpP"></div>
        <button type="button" class="xp-btn main" id="xpDice">Deal me one</button></div><div id="xpOut"></div>`;
    picker($('#xpB'), { key: 'b', label: 'Hitter', hint: 'Any hitter since 2015', value: b, clear: true,
      pool: people.hitters, stat: q => q.hr + ' HR', onPick: id => { st.m.b = id; go(); } });
    picker($('#xpP'), { key: 'p', label: 'Pitcher', hint: 'Any pitcher since 2015', value: p, clear: true,
      pool: people.pitchers, stat: q => int(q.bf) + ' faced', onPick: id => { st.m.p = id; go(); } });
    $('#xpDice').onclick = () => {
      const all = IDX.pairs.hr.concat(IDX.pairs.pa).filter(q => q[0] !== st.m.b || q[1] !== st.m.p);
      const q = all[Math.floor(Math.random() * all.length)];
      st.m = { b: q[0], p: q[1] }; go();
    };
    const out = $('#xpOut');
    if (!b && !p) return drawNotable(out);
    const who = [b, p].filter(Boolean).map(id => people.get(id));
    const from = Math.max(...who.map(q => q.first)), to = Math.min(...who.map(q => q.last));
    if (from > to) { out.innerHTML = empty(`${esc(who[0].name)} and ${esc(who[1].name)} were never active in the same season.`); return; }
    const S = await loadSeasons(from, to, m => { if (my === runNo) out.innerHTML = empty(m); });
    if (my !== runNo) return;
    if (b && p) drawPair(out, S, b, p); else drawOpponents(out, S, b, p);
  }
  function drawNotable(out) {
    const block = (title, rows, f) => `<section class="xp-card"><h3>${title}</h3><ol class="xp-duels">` + rows.slice(0, 10).map(q =>
      `<li><button type="button" data-b="${q[0]}" data-p="${q[1]}">${face(q[0])}<span><b>${esc(nameOf(q[0]))}</b><small>vs ${esc(nameOf(q[1]))}</small></span><em>${f(q)}</em></button></li>`).join('') + '</ol></section>';
    out.innerHTML = `<p class="xp-lead">Pick a hitter, a pitcher or both. With only one, you get everyone they have faced.</p><div class="xp-two">` +
      block('Most home runs off one pitcher', IDX.pairs.hr, q => `${q[3]} HR in ${q[2]}`) +
      block('Met the most', IDX.pairs.pa, q => `${q[2]} times, ${q[3]} HR`) + '</div>';
    out.querySelectorAll('[data-b]').forEach(el => el.onclick = () => { st.m = { b: +el.dataset.b, p: +el.dataset.p }; go(); });
  }
  function drawPair(out, S, b, p) {
    const rows = [], t = newSum(), hand = {}, side = {};
    scan(S, {}, { batter: b, pitcher: p }, (s, i) => {
      rows.push([s, i]); add(t, s, i);
      hand[s.flags[i] & 2 ? 'L' : 'R'] = 1; side[s.flags[i] & 1 ? 'L' : 'R'] = 1;
    });
    const B = people.get(b), P = people.get(p);
    const last = n => esc(n.split(' ').slice(1).join(' ') || n);
    if (!rows.length) {
      out.innerHTML = empty(`${esc(B.name)} has never faced ${esc(P.name)} in the regular season.`) + '<div id="xpOther"></div>'; return;
    }
    // Yardstick: the same seasons, the same hands, everybody else.
    const h = Object.keys(hand), d = Object.keys(side);
    const usual = sumOf(S, h.length === 1 ? { hand: h[0] } : {}, { batter: b });
    const allow = sumOf(S, d.length === 1 ? { side: d[0] } : {}, { pitcher: p });
    const word = { L: 'left-handed', R: 'right-handed' };
    const line = (label, q, me) => `<tr${me ? ' class="me"' : ''}><th scope="row">${label}</th><td>${int(q.pa)}</td><td>${int(q.hr)}</td><td>${pct(div(q.hr, q.pa))}</td><td>${rate3(avg(q))}</td><td>${rate3(ops(q))}</td><td>${pct(div(q.so, q.pa), 0)}</td></tr>`;
    out.innerHTML = `<div class="xp-board">
        <div class="xp-who">${face(b, 'big')}<b>${esc(B.name)}</b><small>${esc(teamName(B.team))}</small></div>
        <div class="xp-score"><div class="xp-digits">${t.hr}</div><div class="xp-unit">${t.hr === 1 ? 'home run' : 'home runs'} in ${plural(t.pa, 'plate appearance')}</div>
          <div class="xp-line">${hits(t)} for ${t.ab} · ${t.s2} 2B · ${t.s3} 3B · ${t.bb} BB · ${t.so} K</div></div>
        <div class="xp-who">${face(p, 'big')}<b>${esc(P.name)}</b><small>${esc(teamName(P.team))}</small></div></div>
      <div class="xp-two"><section class="xp-card"><h3>Where the ball went</h3><div id="xpSpray"></div></section>
      <section class="xp-card"><h3>Is that unusual?</h3><div class="xp-scroll"><table class="xp-table xp-cmp"><thead><tr><th></th><th>PA</th><th>HR</th><th>HR rate</th><th>AVG</th><th>OPS</th><th>K</th></tr></thead><tbody>
        ${line('This matchup', t, true)}
        ${line(`${last(B.name)} vs ${h.length === 1 ? word[h[0]] + ' pitchers' : 'all pitchers'}`, usual)}
        ${line(`${last(P.name)} vs ${d.length === 1 ? word[d[0]] + ' hitters' : 'all hitters'}`, allow)}</tbody></table></div>
        <p class="xp-note">Lower rows cover ${S[0].season === S[S.length - 1].season ? S[0].season : S[0].season + ' to ' + S[S.length - 1].season}. Head-to-head history is fun, not a forecast: when we tested it in December 2026, it did not improve home run predictions.</p>
        <h3 class="xp-gap">How each one ended</h3><div id="xpMix"></div></section></div>
      <section class="xp-card"><h3>Every meeting</h3><div id="xpPas"></div></section>
      <div class="xp-links"><button type="button" class="xp-btn" data-only="b">Everyone ${last(B.name)} has faced</button>
        <button type="button" class="xp-btn" data-only="p">Everyone ${last(P.name)} has faced</button></div>`;
    spray($('#xpSpray'), rows);
    const mix = [...groupBy(S, {}, { batter: b, pitcher: p }, 'pitch')].map(([k, q]) => ({ k, t: q }));
    table($('#xpMix'), [{ h: 'Last pitch', c: r => esc(pitchName(r.k)) }].concat(
      statCols({}).slice(1, 3), [{ h: 'Hits', cls: 'num', v: r => hits(r.t), c: r => hits(r.t) }, { h: 'Strikeouts', cls: 'num', v: r => r.t.so, c: r => r.t.so }]), mix, { sort: 1 });
    table($('#xpPas'), paCols({}), rows, { sort: 0, limit: 25 });
    out.querySelectorAll('[data-only]').forEach(el => el.onclick = () => { st.m[el.dataset.only === 'b' ? 'p' : 'b'] = null; go(); });
  }
  function drawOpponents(out, S, b, p) {
    const me = people.get(b || p), by = b ? 'pitcher' : 'batter';
    const all = [...groupBy(S, {}, b ? { batter: b } : { pitcher: p }, by)].map(([id, t]) => ({ id, t }));
    out.innerHTML = `<section class="xp-card"><div class="xp-head"><h3>Every ${b ? 'pitcher' : 'hitter'} ${esc(me.name)} has faced <span class="xp-dim">(${int(all.length)})</span></h3>
      ${select('xpMin', 'At least', [[1, '1 PA'], [5, '5 PA'], [10, '10 PA'], [20, '20 PA'], [40, '40 PA']], 10)}</div><div id="xpOpp"></div></section>`;
    const draw = () => {
      const min = +$('#xpMin').value, rows = all.filter(r => r.t.pa >= min);
      if (!rows.length) { $('#xpOpp').innerHTML = empty('Nobody meets that minimum. Try a lower one.'); return; }
      table($('#xpOpp'), statCols({ h: b ? 'Pitcher' : 'Hitter', asc: true, v: r => nameOf(r.id), c: r => `<span class="xp-name">${face(r.id)}${esc(nameOf(r.id))}</span>` }),
        rows, { sort: 2, onRow: r => { st.m[b ? 'p' : 'b'] = r.id; go(true); } });
    };
    $('#xpMin').onchange = draw; draw();
  }

  // ── Filters shared by game logs and combos ──
  function filterGrid(keys, f, pre) {
    const opts = k => (k === 'park' ? [...parks].map(([id, q]) => [id, q.name]).sort((a, b) => a[1].localeCompare(b[1]))
      : typeof FILTERS[k].opts === 'function' ? FILTERS[k].opts() : FILTERS[k].opts);
    return '<div class="xp-grid">' + keys.map(k => select(pre + k, FILTERS[k].label, opts(k), f[k], 'Any')).join('') + '</div>';
  }
  const bindGrid = (keys, f, pre, then) => keys.forEach(k => {
    $('#' + pre + k).onchange = e => { if (e.target.value) f[k] = e.target.value; else delete f[k]; then(); };
  });
  const optLabel = (k, v) => { if (k === 'park') return parkName(v); const o = FILTERS[k].opts;
    return ((typeof o === 'function' ? o() : o).find(x => x[0] === v) || [0, v])[1]; };
  const chips = f => Object.entries(f).map(([k, v]) => `<button type="button" class="xp-chip" data-off="${k}" aria-label="Remove filter: ${esc(FILTERS[k].label)}">${esc(FILTERS[k].label)}: <b>${esc(optLabel(k, v))}</b> ×</button>`).join('');

  const BASE_NAMES = ['Bases empty', 'Runner on 1st', 'Runner on 2nd', '1st and 2nd', 'Runner on 3rd', '1st and 3rd', '2nd and 3rd', 'Bases loaded'];
  function groupName(by, k) {
    switch (by) {
      case 'batter': case 'pitcher': return nameOf(k);
      case 'pair': return nameOf(Math.floor(k / 1e7)) + ' vs ' + nameOf(k % 1e7);
      case 'bteam': case 'pteam': return teamName(k);
      case 'park': return parkName(k); case 'pitch': return pitchName(k);
      case 'velo': return k ? k + ' mph' : 'Not tracked';
      case 'slot': return 'Batting ' + k; case 'inn': return k === 10 ? 'Extra innings' : 'Inning ' + k;
      case 'month': return MONTHS[k]; case 'on': return BASE_NAMES[k];
      case 'hand': return k === 'L' ? 'Left-handed pitchers' : 'Right-handed pitchers';
      case 'side': return k === 'L' ? 'Left-handed hitters' : 'Right-handed hitters';
      default: return String(k);
    }
  }

  // ── View 2: game log ──
  const LOG_FILTERS = ['hand', 'side', 'role', 'pitch', 'velo', 'where', 'night', 'inn', 'on', 'count', 'temp', 'month'];
  async function viewLog(host) {
    const L = st.log, my = ++runNo;
    if (!L.id) L.id = IDX.top;
    const me = people.get(L.id);
    if (!(me.pa && me.bf)) L.role = me.bf ? 'pit' : 'bat';
    if (!L.season || L.season < me.first || L.season > me.last) L.season = me.last;
    const years = IDX.seasons.map(s => s.season).filter(y => y >= me.first && y <= me.last).reverse();
    host.innerHTML = `<div class="xp-bar"><div id="xpWho"></div>${select('xpYear', 'Season', years.map(y => [y, y]), L.season)}
        ${me.pa && me.bf ? seg('role', [['bat', 'Hitting'], ['pit', 'Pitching']], L.role) : ''}</div>
      <details class="xp-more-f"${Object.keys(L.f).length ? ' open' : ''}><summary>Filter plate appearances</summary>${filterGrid(LOG_FILTERS, L.f, 'xpl-')}</details>
      <div class="xp-chips">${chips(L.f)}</div><div id="xpOut">${empty('Loading ' + L.season)}</div>`;
    picker($('#xpWho'), { key: 'l', label: 'Player', hint: 'Any hitter or pitcher', value: L.id, pool: people.everyone,
      stat: q => (mostlyPitches(q) ? int(q.bf) + ' faced' : q.hr + ' HR'),
      onPick: id => { L.id = id; L.role = mostlyPitches(people.get(id)) ? 'pit' : 'bat'; L.season = null; go(); } });
    $('#xpYear').onchange = e => { L.season = +e.target.value; go(); };
    host.querySelectorAll('[data-role]').forEach(el => el.onclick = () => { L.role = el.dataset.role; go(); });
    bindGrid(LOG_FILTERS, L.f, 'xpl-', go);
    bindChips(host, L.f);
    const S = await loadSeason(L.season);
    if (my !== runNo) return;
    const bat = L.role === 'bat', who = bat ? { batter: L.id } : { pitcher: L.id };
    const games = new Map(), t = newSum();
    scan([S], L.f, who, (s, i, g) => {
      let r = games.get(g.pk);
      if (!r) games.set(g.pk, r = { g, t: newSum(), pas: [], home: ((s.flags[i] & 4) > 0) === bat, slot: s.slot[i], start: s.starter[i] });
      add(r.t, s, i); add(t, s, i); r.pas.push([s, i]);
    });
    const rows = [...games.values()], out = $('#xpOut');
    if (!rows.length) { out.innerHTML = empty(`Nothing for ${esc(me.name)} in ${L.season} with those filters.`); return; }
    const tile = (v, l) => `<div><b>${v}</b><span>${l}</span></div>`;
    out.innerHTML = `<div class="xp-tiles">${tile(rows.length, 'Games')}${tile(int(t.pa), bat ? 'Plate appearances' : 'Hitters faced')}${tile(t.hr, bat ? 'Home runs' : 'Home runs allowed')}
        ${tile(rate3(avg(t)) + ' / ' + rate3(obp(t)) + ' / ' + rate3(slg(t)), 'AVG / OBP / SLG')}${tile(pct(div(t.so, t.pa)), 'Strikeout rate')}${tile(t.evMax ? t.evMax.toFixed(1) : '–', 'Hardest hit, mph')}${tile(t.far ? t.far + ' ft' : '–', 'Longest HR')}</div>
      <section class="xp-card"><h3>Total bases${bat ? '' : ' allowed'}, game by game</h3><div id="xpStrip"></div></section>
      <section class="xp-card"><div class="xp-head"><h3>Splits</h3>${select('xpSplit', 'Split by', SPLITS.filter(([k]) => k !== (bat ? 'x' : 'role')), L.split)}</div><div id="xpSplits"></div></section>
      <section class="xp-card"><h3>Game log</h3><p class="xp-note">Click a game to see each plate appearance.</p><div id="xpLog"></div></section>`;
    const opp = r => (r.home ? r.g.away : r.g.home), won = r => (r.home ? r.g.hs > r.g.as : r.g.as > r.g.hs);
    const score = r => (r.g.hs == null ? '' : `${won(r) ? 'W' : r.g.hs === r.g.as ? 'T' : 'L'} ${Math.max(r.g.hs, r.g.as)}-${Math.min(r.g.hs, r.g.as)}`);
    const num = (h, f, tipText) => ({ h, cls: 'num', tip: tipText, v: r => f(r.t), c: r => { const v = f(r.t); return v ? int(v) : '<span class="xp-dim">0</span>'; } });
    strip($('#xpStrip'), rows, r => `<b>${shortDate(r.g.date)} ${r.home ? 'vs' : 'at'} ${esc(teamName(opp(r)))}</b><br>${hits(r.t)} for ${r.t.ab}, ${plural(bases(r.t), 'total base')}${r.t.hr ? '<br>★ ' + plural(r.t.hr, 'home run') : ''}`,
      k => { const el = $('#xpLog'); openGame(el, rows[k].g.pk); });
    const splits = () => {
      const by = L.split, list = [...groupBy([S], L.f, who, by)].map(([k, q]) => ({ k, t: q }));
      table($('#xpSplits'), statCols({ h: 'Split', asc: true, v: r => (typeof r.k === 'number' && by !== 'park' ? r.k : groupName(by, r.k)), c: r => esc(groupName(by, r.k)) }), list,
        { sort: ['month', 'inn', 'slot', 'on'].includes(by) ? 0 : 1, desc: !['month', 'inn', 'slot', 'on'].includes(by), limit: 12 });
    };
    $('#xpSplit').onchange = e => { L.split = e.target.value; splits(); remember(); };
    splits();
    // What happened comes first, so a phone shows it without scrolling sideways.
    const cols = [
      { h: 'Date', v: r => r.g.date + r.g.pk, c: r => `<span class="xp-date" data-pk="${r.g.pk}">${shortDate(r.g.date)}</span>` },
      { h: 'Opponent', asc: true, v: r => opp(r), c: r => `${r.home ? 'vs' : 'at'} ${esc(teamName(opp(r)))}` },
      bat ? num('AB', q => q.ab) : num('Faced', q => q.pa, 'Hitters faced'), num('H', hits),
      { h: 'HR', cls: 'num', v: r => r.t.hr, c: r => (r.t.hr ? `<b class="xp-hr">★ ${r.t.hr}</b>` : '<span class="xp-dim">0</span>') },
      num('BB', q => q.bb), num('K', q => q.so), num('2B', q => q.s2), num('3B', q => q.s3),
      num('Runs in', q => q.runs, 'Runs that scored on these plate appearances. Close to RBI, but counts runs on errors and double plays too.'),
      { h: 'Hardest', cls: 'num', tip: 'Top exit speed, mph', v: r => r.t.evMax || null, c: r => (r.t.evMax ? r.t.evMax.toFixed(1) : '–') }];
    if (bat) cols.push({ h: 'Spot', cls: 'num', tip: 'Lineup spot', v: r => r.slot, c: r => r.slot },
      { h: 'Faced starter', asc: true, v: r => nameOf(spOf(S, r)), c: r => esc(nameOf(spOf(S, r))) });
    else cols.push(num('Pitches', q => q.seen), { h: 'Role', c: r => (r.start ? 'Start' : 'Relief') });
    cols.push({ h: 'Score', c: r => `<span class="xp-dim">${score(r)}</span>` });
    table($('#xpLog'), cols, rows, { sort: 0, limit: 30, onRow: (r, tr) => expand(tr, r.pas, bat ? { pitcher: true } : { batter: true }) });
  }
  // The starter the hitter's team faced: a home hitter sees the visitors' starter.
  const spOf = (S, r) => S.players[r.home ? r.g.spAway : r.g.spHome];
  const SPLITS = [['hand', 'Pitcher hand'], ['side', 'Hitter side'], ['role', 'Starter or reliever'], ['pitch', 'Pitch type'], ['month', 'Month'], ['where', 'Hitter home or road'],
    ['night', 'Day or night'], ['pteam', 'Pitching team'], ['bteam', 'Hitting team'], ['park', 'Park'], ['inn', 'Inning'], ['slot', 'Lineup spot'], ['on', 'Runners on'], ['count', 'Count']];
  function expand(tr, pas, show, title) {
    const open = tr.nextElementSibling && tr.nextElementSibling.classList.contains('xp-sub');
    tr.parentNode.querySelectorAll('.xp-sub').forEach(x => x.remove());
    tr.parentNode.querySelectorAll('.xp-open').forEach(x => x.classList.remove('xp-open'));
    if (open) return null;
    const sub = document.createElement('tr'), td = document.createElement('td');
    sub.className = 'xp-sub'; td.colSpan = tr.children.length; sub.appendChild(td); tr.after(sub); tr.classList.add('xp-open');
    td.innerHTML = (title || '') + '<div class="xp-in"></div>';
    table(td.querySelector('.xp-in'), paCols(show).map(c => ({ ...c, v: null })), pas, { limit: 25 });
    return td;
  }
  function openGame(host, pk) {
    let guard = 0, el;
    while (!(el = host.querySelector(`[data-pk="${pk}"]`)) && host.querySelector('.xp-more') && guard++ < 5) host.querySelector('.xp-more').click();
    if (!el) return;
    const tr = el.closest('tr');
    if (!tr.classList.contains('xp-open')) tr.click();
    tr.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }
  function strip(host, rows, html, onClick) {
    const top = Math.max(4, ...rows.map(r => bases(r.t))), W = Math.max(320, rows.length * 7), H = 120, w = W / rows.length;
    let month = 0;
    host.innerHTML = `<div class="xp-scroll"><svg class="xp-strip" viewBox="0 0 ${W} ${H + 20}" style="min-width:${Math.min(W, rows.length * 5)}px" preserveAspectRatio="none" role="img" aria-label="Total bases in each of ${rows.length} games, listed in the game log below">
      <line class="axis" x1="0" x2="${W}" y1="${H}" y2="${H}"/>${rows.map((r, k) => { const n = bases(r.t), h = Math.max(2, n / top * (H - 14));
        return `<g data-t="${k}"><rect class="hitbox" x="${k * w}" y="0" width="${w}" height="${H}"/><rect class="${r.t.hr ? 'hr' : 'other'}" x="${k * w + Math.min(1, w * 0.12)}" y="${H - h}" width="${Math.min(22, w - Math.min(2, w * 0.24))}" height="${h}" rx="1.5"/></g>`; }).join('')}
      </svg><div class="xp-months" style="min-width:${Math.min(W, rows.length * 5)}px">${rows.map((r, k) => { if (r.g.month === month) return ''; month = r.g.month;
        return `<span style="left:${100 * k / rows.length}%">${MONTHS[month]}</span>`; }).join('')}</div></div>
      <div class="xp-key"><span><i class="bar hr"></i>Game with a home run</span><span><i class="bar other"></i>No home run</span><span class="xp-dim">Tallest bar: ${plural(Math.max(...rows.map(r => bases(r.t))), 'total base')}</span></div>`;
    const svg = host.querySelector('svg');
    bindTips(svg, k => html(rows[k]));
    svg.onclick = e => { const el = e.target.closest('[data-t]'); if (el) onClick(+el.dataset.t); };
  }
  const bindChips = (host, f) => host.querySelectorAll('[data-off]').forEach(el => el.onclick = () => { delete f[el.dataset.off]; go(); });

  // ── View 3: combos ──
  const METRICS = {
    hr: { l: 'home runs', v: t => t.hr, f: int }, hrr: { l: 'home run rate', v: t => div(t.hr, t.pa), f: v => pct(v), rate: 1 },
    ops: { l: 'OPS', v: ops, f: rate3, rate: 1 }, avg: { l: 'batting average', v: avg, f: rate3, rate: 1 },
    slg: { l: 'slugging', v: slg, f: rate3, rate: 1 }, brl: { l: 'barrels', v: t => t.barrel, f: int },
    brr: { l: 'barrel rate', v: t => div(t.barrel, t.bbe), f: v => pct(v), rate: 1 },
    ev: { l: 'average exit speed', v: t => div(t.evSum, t.bbe), f: v => (v == null ? '–' : v.toFixed(1)), rate: 1, floor: 1 },
    // floor: speeds and distances sit far from zero, so a bar would mislead
    max: { l: 'hardest hit ball', v: t => t.evMax || null, f: v => (v == null ? '–' : v.toFixed(1)), floor: 1 },
    far: { l: 'longest home run', v: t => t.far || null, f: v => (v == null ? '–' : v + ' ft'), floor: 1 },
    k: { l: 'strikeout rate', v: t => div(t.so, t.pa), f: v => pct(v), rate: 1 }, bb: { l: 'walk rate', v: t => div(t.bb, t.pa), f: v => pct(v), rate: 1 },
    pa: { l: 'plate appearances', v: t => t.pa, f: int }
  };
  const COMBO_FILTERS = ['hand', 'side', 'pitch', 'velo', 'count', 'on', 'outs', 'inn', 'slot', 'role', 'tto', 'where', 'bt', 'pt', 'park', 'night', 'temp', 'month'];
  const IDEAS = [
    ['Heat eaters', 'batter', 'hr', { velo: '98-120' }], ['Ice cold bombs', 'batter', 'hr', { temp: '-50-54' }],
    ['Lefty on lefty', 'batter', 'hr', { hand: 'L', side: 'L' }], ['First-pitch ambush', 'batter', 'hr', { count: 'first' }],
    ['Grand slams', 'batter', 'hr', { on: 'full' }], ['Two-strike power', 'batter', 'hrr', { count: 'two' }],
    ['Third time through', 'pitcher', 'hrr', { tto: '3' }], ['Sweeper crushers', 'batter', 'ops', { pitch: 'ST' }],
    ['Leadoff thump', 'batter', 'hr', { slot: '1-1', inn: '1-1' }], ['Late and loud', 'batter', 'hr', { inn: '7-9', on: 'any' }],
    ['Launching pads', 'park', 'hrr', {}], ['Hangers', 'pitcher', 'hr', { pitch: 'brk' }],
    ['Personal nemesis', 'pair', 'hr', {}], ['Best count to hit in', 'count', 'hrr', {}],
    ['Moonshots', 'batter', 'far', {}], ['Day-game sluggers', 'batter', 'ops', { night: '0' }]
  ];
  const autoMin = (by, metric, pa) => {
    if (!METRICS[metric].rate) return 1;
    if (by === 'pair') return 10;
    if (by !== 'batter' && by !== 'pitcher') return Math.max(1, Math.min(1000, Math.round(pa / 500)));
    return Math.max(5, Math.min(300, Math.round(pa / 1200)));
  };
  function dealCombo() {
    const pick = a => a[Math.floor(Math.random() * a.length)], C = st.c;
    const keys = COMBO_FILTERS.filter(k => !['park', 'bt', 'pt', 'outs'].includes(k)).sort(() => Math.random() - 0.5).slice(0, 2);
    C.f = {}; keys.forEach(k => { const o = FILTERS[k].opts; C.f[k] = pick(typeof o === 'function' ? o() : o)[0]; });
    C.by = pick(['batter', 'batter', 'pitcher', 'bteam']); C.metric = pick(['hr', 'hr', 'hrr', 'ops', 'brl']); C.min = '';
  }
  async function viewCombos(host) {
    const C = st.c, my = ++runNo, ys = IDX.seasons.map(s => s.season);
    C.from = C.from || Math.max(ys[0], latest() - 2); C.to = C.to || latest();
    const mb = ys.filter(y => y >= C.from && y <= C.to && !ready.has(y)).reduce((a, y) => a + IDX.seasons.find(s => s.season === y).bytes, 0) / 1e6;
    if (!ready.has(latest())) await loadSeason(latest()); // park names for the filter
    if (my !== runNo) return;
    host.innerHTML = `<div class="xp-ideas"><button type="button" class="xp-btn main" id="xpDeal">Deal me a combo</button>${IDEAS.map((q, k) => `<button type="button" class="xp-btn" data-idea="${k}">${esc(q[0])}</button>`).join('')}</div>
      <div class="xp-bar combo">${select('xpBy', 'Rank', Object.entries(GROUPS).map(([k, g]) => [k, g.label[0].toUpperCase() + g.label.slice(1)]), C.by)}
        ${select('xpMet', 'By', Object.entries(METRICS).map(([k, m]) => [k, m.l[0].toUpperCase() + m.l.slice(1)]), C.metric)}
        ${select('xpFrom', 'From', ys.map(y => [y, y]), C.from)}${select('xpTo', 'To', ys.map(y => [y, y]), C.to)}
        <label class="xp-field xp-min"><span>Minimum PA</span><input id="xpLeast" type="number" min="1" inputmode="numeric" value="${esc(C.min)}" placeholder="Auto"></label></div>
      <details class="xp-more-f" open><summary>When</summary>${filterGrid(COMBO_FILTERS, C.f, 'xpc-')}</details>
      <div class="xp-chips">${chips(C.f)}${Object.keys(C.f).length > 1 ? '<button type="button" class="xp-chip" id="xpClear">Clear all</button>' : ''}</div><div id="xpOut"></div>`;
    if (innerWidth <= 768 && !st.gridOpen) host.querySelector('details').open = false;
    host.querySelector('details').ontoggle = e => { st.gridOpen = e.target.open; };
    $('#xpDeal').onclick = () => { dealCombo(); go(); };
    host.querySelectorAll('[data-idea]').forEach(el => el.onclick = () => { const q = IDEAS[+el.dataset.idea];
      Object.assign(C, { by: q[1], metric: q[2], f: { ...q[3] }, min: '' }); go(); });
    $('#xpBy').onchange = e => { C.by = e.target.value; C.min = ''; go(); };
    $('#xpMet').onchange = e => { C.metric = e.target.value; C.min = ''; go(); };
    $('#xpFrom').onchange = e => { C.from = +e.target.value; if (C.to < C.from) C.to = C.from; go(); };
    $('#xpTo').onchange = e => { C.to = +e.target.value; if (C.from > C.to) C.from = C.to; go(); };
    $('#xpLeast').onchange = e => { C.min = e.target.value > 0 ? +e.target.value : ''; go(); };
    bindGrid(COMBO_FILTERS, C.f, 'xpc-', go); bindChips(host, C.f);
    if ($('#xpClear')) $('#xpClear').onclick = () => { C.f = {}; go(); };
    const out = $('#xpOut');
    const S = await loadSeasons(C.from, C.to, m => { if (my === runNo) out.innerHTML = empty(`${m} (about ${Math.max(1, Math.round(mb))} MB in all)`); });
    if (my !== runNo) return;
    const M = METRICS[C.metric], groups = groupBy(S, C.f, null, C.by), total = newSum();
    for (const t of groups.values()) for (const k in total) total[k] = k === 'evMax' || k === 'far' ? Math.max(total[k], t[k]) : total[k] + t[k];
    if (!total.pa) { out.innerHTML = empty('That never happened. Take off a filter.'); return; }
    const least = C.min || autoMin(C.by, C.metric, total.pa);
    const rows = [...groups].filter(([, t]) => t.pa >= least && M.v(t) != null).map(([k, t]) => ({ k, t }));
    const all = Object.keys(C.f).length ? sumOf(S, {}, null) : total;
    const a = div(total.hr, total.pa), z = div(all.hr, all.pa);
    const span = C.from === C.to ? C.from : `${C.from} to ${C.to}`;
    out.innerHTML = `<p class="xp-lead"><b>${int(total.pa)}</b> plate appearances and <b>${int(total.hr)}</b> home runs fit, ${span}. That is a home run rate of <b>${pct(a, 2)}</b>${all === total ? '.' : `, against ${pct(z, 2)} overall.`}</p>
      <section class="xp-card"><h3>Top ${esc(GROUPS[C.by].label)} by ${esc(M.l)} ${least > 1 ? `<span class="xp-dim">(at least ${int(least)} PA)</span>` : ''}</h3><div id="xpRank"></div></section>`;
    if (!rows.length) { $('#xpRank').innerHTML = empty('Nobody reaches that minimum. Lower "Minimum PA".'); return; }
    // Pairs can run past 100,000 rows, too many for Math.max(...rows).
    const best = rows.reduce((m, r) => Math.max(m, M.v(r.t)), 0);
    const cols = [
      { h: '', cls: 'rk', c: (r, n) => n + 1 },
      { h: GROUPS[C.by].label[0].toUpperCase() + GROUPS[C.by].label.slice(1), asc: true, v: r => (typeof r.k === 'number' && !['batter', 'pitcher', 'pair', 'park'].includes(C.by) ? r.k : groupName(C.by, r.k)),
        c: r => `<span class="xp-name">${C.by === 'batter' || C.by === 'pitcher' ? face(r.k) : C.by === 'pair' ? face(Math.floor(r.k / 1e7)) : ''}${esc(groupName(C.by, r.k))}</span>` },
      { h: M.l[0].toUpperCase() + M.l.slice(1), cls: 'met', v: r => M.v(r.t), c: r => `<span class="xp-meter"${M.floor ? '' : ` style="--w:${(100 * M.v(r.t) / (best || 1)).toFixed(1)}%"`}><b>${M.f(M.v(r.t))}</b></span>` }];
    const skip = { hr: 'HR', hrr: 'HR rate', avg: 'AVG', ops: 'OPS', k: 'K', bb: 'BB', brl: 'Barrels', pa: 'PA' }[C.metric];
    table($('#xpRank'), cols.concat(statCols({}).slice(1).filter(c => c.h !== skip)), rows, { sort: 2, onRow: (r, tr) => {
      const pas = [];
      scan(S, C.f, null, (s, i, g) => { if (GROUPS[C.by].key(s, i, g) === r.k) pas.push([s, i]); });
      pas.reverse();
      const order = { hr: 0, hit: 1 }, big = pas.filter(([s, i]) => kindClass(s.event[i]) === 'hr');
      const list = big.length ? big : pas;
      const td = expand(tr, list, { batter: C.by !== 'batter', pitcher: true }, `<div class="xp-head"><b>${big.length ? 'The home runs' : 'The plate appearances'}, newest first</b>
        ${C.by === 'pair' ? '<button type="button" class="xp-btn" data-go="m">Open matchup</button>' : C.by === 'batter' || C.by === 'pitcher' ? '<button type="button" class="xp-btn" data-go="l">Game log</button><button type="button" class="xp-btn" data-go="o">Everyone faced</button>' : ''}</div>`);
      if (!td) return;
      td.querySelectorAll('[data-go]').forEach(el => el.onclick = () => {
        const w = el.dataset.go;
        if (w === 'm') { st.view = 'matchup'; st.m = { b: Math.floor(r.k / 1e7), p: r.k % 1e7 }; }
        else if (w === 'o') { st.view = 'matchup'; st.m = C.by === 'batter' ? { b: r.k, p: null } : { b: null, p: r.k }; }
        else { st.view = 'log'; Object.assign(st.log, { id: r.k, role: C.by === 'batter' ? 'bat' : 'pit', season: null, f: {} }); }
        go(true);
      });
    } });
  }

  // ── Shell ──
  const VIEWS = { matchup: ['Matchups', viewMatchup], log: ['Game logs', viewLog], combos: ['Combos', viewCombos] };
  // The address bar carries the current view, so a link reopens it.
  function remember() {
    if (!panel.classList.contains('active')) return;
    const s = st.view === 'matchup' ? st.m : st.view === 'log' ? st.log : st.c, q = new URLSearchParams();
    for (const [k, v] of Object.entries(s)) if (k !== 'f' && v) q.set(k, v);
    for (const [k, v] of Object.entries(s.f || {})) q.set('f.' + k, v);
    history.replaceState(null, '', '#explore/' + st.view + (q.toString() ? '?' + q : ''));
  }
  function recall() {
    const m = location.hash.match(/^#explore(?:\/(\w+))?(?:\?(.*))?$/);
    if (!m) return false;
    if (Object.hasOwn(VIEWS, m[1] || '')) st.view = m[1];
    const s = st.view === 'matchup' ? st.m : st.view === 'log' ? st.log : st.c;
    for (const [k, v] of new URLSearchParams(m[2] || '')) {
      if (k.startsWith('f.')) { const n = k.slice(2); if (s.f && Object.hasOwn(FILTERS, n)) s.f[n] = v; }
      else if (k !== 'f' && Object.hasOwn(s, k)) s[k] = /^\d+$/.test(v) ? +v : v;
    }
    return true;
  }
  // A link can be old or hand-edited: drop anything that no longer exists.
  function tidy() {
    const okF = f => { for (const k in f) { const o = FILTERS[k].opts;
      if (k === 'park' ? !/^\d+$/.test(f[k]) : !(typeof o === 'function' ? o() : o).some(x => x[0] === String(f[k]))) delete f[k]; else f[k] = String(f[k]); } };
    okF(st.log.f); okF(st.c.f);
    const player = (id, k) => (people.has(id) && people.get(id)[k] ? id : null), year = y => (IDX.seasons.some(s => s.season === y) ? y : null);
    st.m.b = player(st.m.b, 'pa'); st.m.p = player(st.m.p, 'bf');
    if (!people.has(st.log.id)) st.log.id = null;
    if (!SPLITS.some(([k]) => k === st.log.split)) st.log.split = 'hand';
    st.log.season = year(st.log.season); st.c.from = year(st.c.from); st.c.to = year(st.c.to);
    if (!Object.hasOwn(GROUPS, st.c.by)) st.c.by = 'batter';
    if (!Object.hasOwn(METRICS, st.c.metric)) st.c.metric = 'hr';
    if (!(st.c.min > 0)) st.c.min = '';
  }
  async function go(toTop) {
    tip.hidden = true;
    panel.querySelectorAll('[data-view]').forEach(b => b.setAttribute('aria-pressed', b.dataset.view === st.view));
    remember();
    try { await VIEWS[st.view][1]($('#xpBody')); remember(); } catch (e) {
      const host = $('#xpOut') || $('#xpBody');
      host.innerHTML = empty(esc(e.message) + ' <button type="button" class="xp-btn" id="xpAgain">Try again</button>');
      $('#xpAgain').onclick = () => go();
    }
    if (toTop === true) panel.scrollIntoView({ block: 'start' });
  }
  let started = false;
  async function start() {
    if (started) { remember(); return; }
    started = true;
    panel.innerHTML = empty('Loading players');
    try {
      const r = await fetch(BASE + 'index.json?t=' + Date.now());
      if (!r.ok) throw new Error('The player list did not load (HTTP ' + r.status + ').');
      IDX = await r.json();
      setCodes(IDX.events, IDX.pitches);
    } catch (e) { started = false; panel.innerHTML = empty(esc(e.message) + ' Open the tab again to retry.'); return; }
    IDX.players.forEach(row => { const p = {}; IDX.player_columns.forEach((c, k) => { p[c] = row[k]; }); p.find = plain(p.name); people.set(p.id, p); });
    const list = [...people.values()], busy = p => Math.max(p.pa, p.bf);
    people.hitters = list.filter(p => p.pa).sort((a, b) => b.hr - a.hr || b.pa - a.pa);
    people.pitchers = list.filter(p => p.bf).sort((a, b) => b.bf - a.bf);
    people.everyone = list.sort((a, b) => busy(b) - busy(a));
    IDX.top = people.hitters.find(p => p.last === latest()).id;
    tidy();
    const s = IDX.seasons[IDX.seasons.length - 1];
    panel.innerHTML = `<div class="xp"><div class="xp-top"><div class="xp-seg big" role="group" aria-label="Explore view">${Object.entries(VIEWS).map(([k, v]) =>
      `<button type="button" data-view="${k}" aria-pressed="false">${v[0]}</button>`).join('')}</div>
      <span class="xp-dim">Every regular-season plate appearance, ${IDX.seasons[0].season} through ${shortDate(s.through, true)}</span></div><div id="xpBody"></div></div>`;
    panel.querySelectorAll('[data-view]').forEach(b => b.onclick = () => { st.view = b.dataset.view; go(); });
    go();
  }
  const tabs = [...document.querySelectorAll('.tab')], mine = tabs.find(t => t.dataset.panel === 'explore');
  mine.addEventListener('click', start);
  // Leaving the tab takes its link out of the address bar.
  tabs.filter(t => t !== mine).forEach(t => t.addEventListener('click', () => {
    tip.hidden = true;
    if (location.hash.startsWith('#explore')) history.replaceState(null, '', location.pathname + location.search);
  }));
  if (recall()) { mine.click(); mine.scrollIntoView({ block: 'nearest', inline: 'center' }); }
})();
