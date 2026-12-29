/* Hitters tab: season strips, a day grid, and one page per hitter.
   Reads data/hitters.json (written by export_hitters.py). The raw model
   inputs for one game stay in the heatmap_cells_<i>.json shards and are only
   fetched, one shard at a time, when someone asks for them. */
(() => {
  const PAGE = 40;
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
  const pct = (a, b) => b ? Math.round(100 * a / b) + '%' : '–';
  const dec = v => v == null ? '–' : v.toFixed(3).replace(/^0/, '');
  const ymd = s => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d); };
  const day = (s, o = { month: 'short', day: 'numeric' }) => ymd(s).toLocaleDateString('en-US', o);
  const FACTORS = { pw: 'Power', mu: 'Matchup', pk: 'Park', fm: 'Form', wx: 'Weather', ln: 'Lineup' };
  const HEATS = { c: 'Model score', rk: 'Board rank', ...FACTORS };
  const SORTS = {
    hr: 'Most home runs', rate: 'Homers most often', picked: 'Picked most',
    missed: 'Homers we ranked past 100', barrel: 'Barrel rate', name: 'Name',
  };
  const RANGES = [['all', 'Season'], ['30', 'Last 30 days'], ['14', 'Last 14']];
  const INPUTS = {
    barrel: 'Barrel %', ev: 'Exit velocity', hrfb: 'HR per fly ball %', iso: 'Isolated power',
    xwoba: 'xwOBA on contact', pullfb: 'Pulled fly ball %', rhr10g: 'HR, last 10 games',
    riso30g: 'Isolated power, 30 games', ravg30g: 'Average, 30 games', phr9: 'Pitcher HR per 9',
    pera: 'Pitcher ERA', phh: 'Pitcher hard-hit %', pk9: 'Pitcher K per 9', pfb: 'Pitcher fly ball exit velo',
    wobah: 'wOBA v this hand', vegasr: 'Team run total', vegasp: 'Run total percentile', pf: 'Park HR factor',
    temp: 'Temperature °F', wind: 'Wind mph', hum: 'Humidity %', bo: 'Batting order', throws: 'Pitcher throws',
  };
  // Pale paper to deep clay. Stops short of red, which means "home run".
  const RAMP = [[246, 239, 222], [229, 205, 163], [212, 164, 112], [190, 122, 70]];
  const S = { q: '', team: '', sort: 'hr', range: 'all', month: '', view: 'strips', heat: 'c', show: PAGE };
  const shards = {};
  let D, loading, open;

  const ramp = t => {
    const x = Math.max(0, Math.min(1, t)) * (RAMP.length - 1), i = Math.min(x | 0, RAMP.length - 2);
    return `rgb(${RAMP[i].map((a, k) => Math.round(a + (RAMP[i + 1][k] - a) * (x - i)))})`;
  };
  // Rank is on a log scale: #1 v #20 matters far more than #201 v #220.
  const heat = (g, m) => {
    const v = g[m];
    if (v == null) return null;
    return m === 'rk' ? ramp(1 - Math.log(v) / Math.log(300)) : ramp((v - 20) / 65);
  };
  const face = (b, cls = 'ht-face') => {
    const initials = b.name.split(' ').map(w => w[0]).join('').slice(0, 2);
    return `<span class="${cls}" data-i="${esc(initials)}"><img loading="lazy" alt="" src="${esc(headshotUrl(b.id))}"></span>`;
  };
  // error events do not bubble, so listen in the capture phase
  const faceFallback = root => root.addEventListener('error', e => {
    if (e.target.tagName === 'IMG') e.target.parentNode.textContent = e.target.parentNode.dataset.i;
  }, true);

  function unpack(raw) {
    raw.batters.forEach(b => {
      b.games = b.games.map(a => {
        const g = {};
        raw.gameCols.forEach((k, i) => { g[k] = a[i]; });
        g.date = raw.dates[g.d]; g.opp = raw.people[g.opp];
        return g;
      });
      b.homers = b.homers.map(a => {
        const h = {};
        raw.hrCols.forEach((k, i) => { h[k] = a[i]; });
        h.date = raw.dates[h.d]; h.pit = raw.people[h.pit]; h.ven = raw.parks[h.ven];
        return h;
      });
      b.byDate = Object.fromEntries(b.games.map(g => [g.date, g]));
    });
    return raw;
  }
  function sums(games) {
    const r = { g: games.length, hr: 0, hrg: 0, pk: 0, pkhr: 0, missed: 0 };
    games.forEach(g => {
      r.hr += g.hr;
      if (g.hr) { r.hrg++; if (g.rk > 100) r.missed++; }
      if (g.sel) { r.pk++; if (g.hr) r.pkhr++; }
    });
    return r;
  }

  function rows() {
    // Strips cover the season or its last days; the grid covers one month.
    const grid = S.view === 'grid', all = !grid && S.range === 'all';
    const inMonth = D.dates.map((d, i) => d.startsWith(S.month) ? i : -1).filter(i => i >= 0);
    const from = grid ? inMonth[0] : all ? 0 : Math.max(0, D.dates.length - +S.range);
    const n = grid ? inMonth.length : D.dates.length - from;
    const q = S.q.trim().toLowerCase();
    const list = [];
    D.batters.forEach(b => {
      if (S.team && b.team !== S.team) return;
      if (q && !(b.name + ' ' + (b.team || '')).toLowerCase().includes(q)) return;
      const games = all ? b.games : b.games.filter(g => g.d >= from && g.d < from + n);
      if (games.length) list.push({ b, games, s: sums(games) });
    });
    // "Most often" needs a floor or a 1-for-2 September call-up leads it.
    const floor = all ? 50 : Math.round(n / 3);
    const by = {
      hr: r => r.s.hr, rate: r => r.s.g >= floor ? r.s.hrg / r.s.g : -1, picked: r => r.s.pk,
      missed: r => r.s.missed, barrel: r => r.b.season?.pa >= 100 ? r.b.season.barrel ?? -1 : -1,
    }[S.sort];
    list.sort((x, y) => (by ? by(y) - by(x) : 0) || (by ? y.s.hr - x.s.hr : 0) || x.b.name.localeCompare(y.b.name));
    return { list, from, n };
  }

  function strip(games, from, n) {
    let g = '', h = '', p = '';
    games.forEach(x => {
      const at = x.d - from + 0.5;
      if (x.hr) h += `M${at} ${x.hr > 1 ? 0 : 6}V26`; else g += `M${at} 20V26`;
      if (x.sel) p += `M${at - 0.5} 31H${at + 0.5}`;
    });
    return `<svg class="ht-strip" viewBox="0 0 ${n} 34" preserveAspectRatio="none" aria-hidden="true">` +
      `<path class="g" stroke-width="1.5" d="${g}"/><path class="p" stroke-width="3" d="${p}"/><path class="h" stroke-width="2.5" d="${h}"/></svg>`;
  }
  function drawStrips({ list, from, n }) {
    let marks = '', last = from ? '' : D.dates[0].slice(0, 7);   // skip the March stub
    for (let i = from; i < from + n; i++) {
      const m = D.dates[i].slice(0, 7);
      if (m === last) continue;
      last = m;
      marks += `<span style="left:${100 * (i - from) / n}%">${day(D.dates[i], from ? undefined : { month: 'short' })}</span>`;
    }
    const alt = { missed: ['Ranked past 100', r => [r.s.missed, `of ${r.s.hrg} HR games`]],
      barrel: ['Barrel rate', r => [r.b.season?.barrel == null ? '–' : r.b.season.barrel + '%', 'season']] }[S.sort]
      || ['Homered in', r => [pct(r.s.hrg, r.s.g), `of ${r.s.g} games`]];
    return `<div class="ht-list"><div class="ht-cols"><span></span><span></span><span>Hitter</span><span class="r">HR</span>` +
      `<span class="ht-months">${marks}</span><span class="r">${alt[0]}</span><span class="r">When picked</span></div>` +
      list.slice(0, S.show).map((r, i) => {
        const [v, sub] = alt[1](r);
        return `<button class="ht-row" data-id="${+r.b.id}"><span class="ht-n">${i + 1}</span>${face(r.b)}` +
          `<span class="ht-who"><b>${esc(r.b.name)}</b><small>${esc(r.b.team)}${r.b.bats ? ', bats ' + esc(r.b.bats) : ''}</small></span>` +
          `<span class="ht-hr" title="Home runs">${r.s.hr}</span>${strip(r.games, from, n)}` +
          `<span class="ht-stat a">${v}<small>${sub}</small></span>` +
          `<span class="ht-stat b">${r.s.pk ? `${r.s.pkhr} of ${r.s.pk}<small>${pct(r.s.pkhr, r.s.pk)} homered</small>` : '<small>never picked</small>'}</span></button>`;
      }).join('') + '</div>';
  }

  const line = g => g.h == null ? 'played' : `${g.h}-for-${g.ab ?? '?'}`;
  function cell(b, g, label) {
    const c = heat(g, S.heat), v = g[S.heat];
    const tip = `${b.name}, ${day(g.date)}: ${g.hr ? g.hr + ' HR, ' : ''}${line(g)}${v == null ? ', no model score' : `, ${HEATS[S.heat].toLowerCase()} ${v}`}${g.sel ? ', picked' : ''}`;
    return `<button class="ht-day${g.sel ? ' pick' : ''}${c ? '' : ' none'}" data-id="${+b.id}" data-d="${g.date}" title="${esc(tip)}" aria-label="${esc(tip)}"` +
      `${c ? ` style="background:${c}"` : ''}>${g.hr ? `<span class="ht-ball">${g.hr > 1 ? g.hr : ''}</span>` : label}</button>`;
  }
  function drawGrid({ list, from, n }) {
    const ds = D.dates.slice(from, from + n);
    return `<div class="ht-grid"><table><thead><tr><th>Hitter</th>${ds.map(d => `<th>${+d.slice(5, 7)}/${+d.slice(8)}</th>`).join('')}</tr></thead><tbody>` +
      list.slice(0, S.show).map(r => `<tr><th><button data-id="${+r.b.id}"><b>${esc(r.b.name)}</b><small>${r.s.hr} HR</small></button></th>` +
        ds.map(d => {
          const g = r.b.byDate[d];
          return `<td>${g ? cell(r.b, g, g.xb ? g.xb + 'B' : g.h ? '1B' : '') : ''}</td>`;
        }).join('') + '</tr>').join('') + '</tbody></table></div>';
  }
  const rampKey = () => `<span>${HEATS[S.heat]}: low <i class="ramp" style="background:linear-gradient(90deg,${RAMP.map(c => `rgb(${c})`)})"></i> high</span>`;
  const ballKey = '<span><span class="ht-ball"></span> home run</span><span><i class="ring"></i> we picked them</span>';

  function draw() {
    const r = rows(), grid = S.view === 'grid';
    $('htHeat').hidden = $('htMonth').hidden = !grid;
    $('htRange').hidden = grid;
    $('htKey').innerHTML = (grid ? rampKey() + ballKey
      : '<span><i class="hr"></i> home run (taller for two or more)</span><span><i class="gm"></i> game without one</span><span><i class="pk"></i> we picked them</span>') +
      `<span>${r.list.length} hitters</span>`;
    $('htOut').innerHTML = r.list.length ? (grid ? drawGrid(r) : drawStrips(r))
      + (r.list.length > S.show ? `<button class="ht-more" id="htMore">Show ${Math.min(PAGE, r.list.length - S.show)} more</button>` : '')
      : '<div class="ht-msg">No hitters match. Clear the search or pick another team.</div>';
  }

  function calendar(b) {
    const months = [...new Set(b.games.map(g => g.date.slice(0, 7)))];
    return months.map(m => {
      const first = ymd(m + '-01'), len = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate();
      const hr = b.games.reduce((n, g) => n + (g.date.startsWith(m) ? g.hr : 0), 0);
      let out = '<span></span>'.repeat(first.getDay());
      for (let i = 1; i <= len; i++) {
        const g = b.byDate[`${m}-${String(i).padStart(2, '0')}`];
        out += g ? cell(b, g, i) : `<span class="ht-day off">${i}</span>`;
      }
      return `<div><h4>${first.toLocaleDateString('en-US', { month: 'long' })} <span>${hr} HR</span></h4><div class="m">${out}</div></div>`;
    }).join('');
  }
  function gamePanel(b, g) {
    const hrs = b.homers.filter(h => h.date === g.date);
    const facts = [line(g) + (g.xb ? `, ${g.xb === 3 ? 'triple' : 'double'}` : ''), g.rbi ? g.rbi + ' RBI' : ''].filter(Boolean).join(', ');
    return `<h4>${day(g.date, { weekday: 'long', month: 'long', day: 'numeric' })}${g.opp ? ' v ' + esc(g.opp) : ''}</h4>` +
      `<p>${g.hr ? (g.hr > 1 ? g.hr + ' home runs, ' : 'Home run, ') : ''}${facts}. ` +
      (g.c == null ? 'No model score that day.' : `Model score ${g.c}, #${g.rk} on the board${g.sel ? ', and one of our picks' : ''}.`) + '</p>' +
      hrs.map(h => `<p>${[h.inn && 'Inning ' + h.inn, h.pit && 'off ' + esc(h.pit), h.dist && h.dist + ' ft', h.ev && h.ev + ' mph', h.la != null && h.la + '°'].filter(Boolean).join(', ')}</p>`).join('') +
      (g.c == null ? '' : `<div class="ht-bars">${Object.keys(FACTORS).filter(k => g[k] != null).map(k =>
        `<div><span>${FACTORS[k]}</span><i style="width:${Math.max(1, g[k])}%"></i><em>${g[k]}</em></div>`).join('')}</div>` +
        (b.sh == null ? '' : '<button class="ht-link" id="htRaw">Show every model input for this game</button>'));
  }
  async function rawInputs(b, g, btn) {
    btn.textContent = 'Loading inputs…';
    try {
      shards[b.sh] ||= fetch(`data/heatmap_cells_${+b.sh}.json`).then(r => { if (!r.ok) throw Error(r.status); return r.json(); });
      const c = (await shards[b.sh]).cells[b.id]?.[g.date];
      if (!btn.isConnected) return;
      const list = Object.entries(INPUTS).filter(([k]) => c?.in?.[k] != null);
      btn.outerHTML = list.length ? `<div class="ht-raw">${list.map(([k, l]) => `<div><span>${l}</span>${esc(c.in[k])}</div>`).join('')}</div>`
        : '<p>No inputs were stored for this game.</p>';
    } catch {
      delete shards[b.sh];
      if (btn.isConnected) btn.textContent = 'Could not load the inputs. Try again';
    }
  }
  function pickDay(date) {
    const g = open.byDate[date];
    if (!g) return;
    $('htDlg').querySelectorAll('.ht-day.on').forEach(x => x.classList.remove('on'));
    $('htDlg').querySelector(`.ht-day[data-d="${date}"]`)?.classList.add('on');
    $('htGame').innerHTML = gamePanel(open, g);
    $('htRaw')?.addEventListener('click', e => rawInputs(open, g, e.currentTarget));
  }
  function drawCalendar() {
    $('htCal').innerHTML = calendar(open);
    $('htCalKey').innerHTML = rampKey() + ballKey;
  }
  function player(id, date) {
    const b = open = D.batters.find(x => x.id === id);
    if (!b) return;
    const s = sums(b.games), l = b.season || {}, passed = s.g - s.pk;
    const last = [...b.games].reverse().find(g => g.hr) || b.games[b.games.length - 1];
    const fig = (k, v, sub = '') => `<div><dt>${k}</dt><dd>${v}${sub ? `<small>${sub}</small>` : ''}</dd></div>`;
    $('htDlg').innerHTML = `<div class="ht-top">${face(b)}<div><h2 id="htName">${esc(b.name)}</h2><p>${esc(b.team)}${b.bats ? ', bats ' + esc(b.bats) : ''}</p></div>` +
      '<button class="ht-x" aria-label="Close" autofocus>×</button></div><div class="ht-body"><dl class="ht-figs">' +
      fig('Home runs', s.hr, `in ${s.g} games`) +
      fig('Average', dec(l.avg), `${dec(l.obp)} on base, ${dec(l.slg)} slugging`) +
      fig('Barrel rate', l.barrel == null ? '–' : l.barrel + '%', l.ev ? l.ev + ' mph average exit velocity' : '') +
      fig('When we picked them', s.pk ? pct(s.pkhr, s.pk) : '–', s.pk ? `homered in ${s.pkhr} of ${s.pk}` : 'never picked') +
      fig('When we passed', pct(s.hrg - s.pkhr, passed), `homered in ${s.hrg - s.pkhr} of ${passed}`) + '</dl>' +
      `<div class="ht-sec"><h3>Season calendar</h3><label>Shade by <select id="htDlgHeat">${options(HEATS, S.heat)}</select></label></div>` +
      '<div class="ht-key" id="htCalKey"></div><div class="ht-cal" id="htCal"></div><div class="ht-game" id="htGame" aria-live="polite"></div>' +
      `<div class="ht-sec"><h3>Every home run</h3></div>` + (b.homers.length ? '<table class="ht-log"><thead><tr><th class="l">Date</th><th class="l">Off</th><th class="l x">Park</th><th>Feet</th><th class="x">Exit mph</th><th>Our rank</th></tr></thead><tbody>' +
        b.homers.slice().reverse().map(h => {
          const g = b.byDate[h.date] || {};
          return `<tr><td class="l">${day(h.date)}</td><td class="l w">${esc(h.pit || '–')}<small>${esc(h.ven || '')}</small></td><td class="l w x">${esc(h.ven || '–')}</td><td>${h.dist ?? '–'}</td><td class="x">${h.ev ?? '–'}</td>` +
            `<td${g.sel ? ' class="pick"' : ''}>${g.rk ? '#' + g.rk : '–'}${g.sel ? ' picked' : ''}</td></tr>`;
        }).join('') + '</tbody></table>' : '<p>None yet this season.</p>') + '</div>';
    drawCalendar();
    pickDay(date || last.date);
    if (!$('htDlg').open) $('htDlg').showModal();
    $('htDlg').scrollTop = 0;
    if (date) $('htGame').scrollIntoView({ block: 'center' });
  }
  const options = (o, v) => Object.entries(o).map(([k, l]) => `<option value="${k}"${k === v ? ' selected' : ''}>${l}</option>`).join('');
  const seg = (id, pairs, v, label) => `<div class="ht-seg" id="${id}" role="group" aria-label="${label}">` +
    pairs.map(([k, l]) => `<button data-v="${k}" aria-pressed="${k === v}">${l}</button>`).join('') + '</div>';

  function build(root) {
    const days = {};
    D.dates.forEach(d => { days[d.slice(0, 7)] = (days[d.slice(0, 7)] || 0) + 1; });
    const months = Object.fromEntries(Object.keys(days).map(m => [m, day(m + '-01', { month: 'long' })]));
    // Open the grid on the latest full month, not on a few playoff games.
    S.month = Object.keys(days).filter(m => days[m] >= 24).pop() || Object.keys(days).pop();
    const teams = [...new Set(D.batters.map(b => b.team).filter(t => t && t !== '???'))].sort();
    root.innerHTML = `<div class="ht"><div class="ht-head"><h2>Hitters</h2><p>${D.dates[0].slice(0, 4)} season, ${day(D.through.start)} to ${day(D.through.outcomes)}. Pick a hitter to see every game.</p></div>` +
      '<div class="ht-ctl"><input id="htQ" type="search" placeholder="Search a hitter or team" aria-label="Search a hitter or team">' +
      `<select id="htTeam" aria-label="Team"><option value="">All teams</option>${teams.map(t => `<option>${esc(t)}</option>`).join('')}</select>` +
      `<select id="htSort" aria-label="Sort by">${options(SORTS, S.sort)}</select>` +
      `<select id="htMonth" aria-label="Month" hidden>${options(months, S.month)}</select>` +
      `<select id="htHeat" aria-label="Shade days by" hidden>${options(HEATS, S.heat)}</select>` +
      seg('htRange', RANGES, S.range, 'Dates') +
      seg('htView', [['strips', 'Season strips'], ['grid', 'Day grid']], S.view, 'View') +
      '</div><div class="ht-key" id="htKey"></div><div id="htOut"></div></div><dialog class="ht-dlg" id="htDlg" aria-labelledby="htName"></dialog>';
    const set = (k, v) => { S[k] = v; S.show = PAGE; draw(); };
    let t;
    $('htQ').addEventListener('input', e => { clearTimeout(t); t = setTimeout(() => set('q', e.target.value), 120); });
    $('htTeam').addEventListener('change', e => set('team', e.target.value));
    $('htSort').addEventListener('change', e => set('sort', e.target.value));
    $('htMonth').addEventListener('change', e => set('month', e.target.value));
    $('htHeat').addEventListener('change', e => set('heat', e.target.value));
    [['htRange', 'range'], ['htView', 'view']].forEach(([id, k]) => $(id).addEventListener('click', e => {
      const v = e.target.dataset.v;
      if (!v) return;
      [...$(id).children].forEach(x => x.setAttribute('aria-pressed', x.dataset.v === v));
      set(k, v);
    }));
    $('htOut').addEventListener('click', e => {
      if (e.target.id === 'htMore') { S.show += PAGE; draw(); return; }
      const x = e.target.closest('[data-id]');
      if (x) player(+x.dataset.id, x.dataset.d);
    });
    const dlg = $('htDlg');
    dlg.addEventListener('click', e => {
      if (e.target === dlg || e.target.closest('.ht-x')) { dlg.close(); return; }
      const d = e.target.closest('.ht-day[data-d]');
      if (d) pickDay(d.dataset.d);
    });
    dlg.addEventListener('change', e => {
      if (e.target.id !== 'htDlgHeat') return;
      S.heat = $('htHeat').value = e.target.value;
      const on = dlg.querySelector('.ht-day.on')?.dataset.d;
      drawCalendar();
      if (on) dlg.querySelector(`.ht-day[data-d="${on}"]`).classList.add('on');
      if (S.view === 'grid') draw();
    });
    faceFallback(root);
    draw();
  }

  // Called by the tab switcher in index.html each time the tab opens.
  window.renderHitters = () => loading ||= (async () => {
    const root = $('htRoot');
    try {
      const r = await fetch('data/hitters.json');
      if (!r.ok) throw Error('hitters.json HTTP ' + r.status);
      D = unpack(await r.json());
      if (!D.dates.length) { root.innerHTML = '<div class="ht-msg">The season has not started yet.</div>'; return; }
      build(root);
    } catch (err) {
      console.error(err);
      loading = null;
      root.innerHTML = '<div class="ht-msg">Could not load the hitters. Open the tab again to retry.</div>';
    }
  })();
})();
