/* Performance tab: are the picks any good, and is the ranking behind them?
   Reads data/track_record.json (export_track_record.py) and the market_edge
   block of performance.json. The older diagnostics stay below, folded away,
   and are still drawn by renderPerformance() in index.html. */
(() => {
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
  const rate = ([n, h]) => n ? 100 * h / n : 0;
  const p1 = v => v.toFixed(1) + '%';
  const num = n => n.toLocaleString('en-US');
  const day = (s, o) => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d || 1).toLocaleDateString('en-US', o); };
  // 95% Wilson interval, in percent: where the true rate plausibly sits.
  const range = ([n, h]) => {
    const z = 1.96, p = h / n, k = 1 + z * z / n, mid = (p + z * z / 2 / n) / k;
    const w = z * Math.sqrt(p * (1 - p) / n + z * z / 4 / n / n) / k;
    return [mid - w, mid + w].map(v => Math.round(100 * v));
  };
  let loading;

  function headline(t) {
    const us = rate(t.picks), all = rate(t.board), [lo, hi] = range(t.picks);
    return `<section class="pf-box top"><p class="pf-hero">${p1(us)}</p><p>of our picks homered: ${num(t.picks[1])} of ${num(t.picks[0])}, over ${t.days} days.</p>` +
      `<div class="pf-vs"><span>Our picks</span><div class="pf-bar us" style="width:100%"></div><span class="pf-num">${p1(us)}</span>` +
      `<span>All hitters</span><div class="pf-bar" style="width:${100 * all / us}%"></div><span class="pf-num">${p1(all)}</span></div>` +
      `<p class="pf-note">That is ${(us / all).toFixed(1)} times the rate of a typical hitter on the board. With this many picks, our true rate could be anywhere from ${lo}% to ${hi}%.</p></section>`;
  }
  function months(t) {
    const top = Math.max(...t.months.map(m => rate(m.picks)), rate(t.board)) * 1.15;
    return '<section class="pf-box"><h3>Month by month</h3><p class="pf-sub">Share of hitters who homered that day.</p>' +
      '<div class="pf-key"><span><i class="us"></i> our picks</span><span><i></i> all hitters</span></div><div class="pf-months">' +
      t.months.map(m => {
        const a = rate(m.picks), b = rate(m.board);
        return `<div title="Our picks ${p1(a)} (${m.picks[1]} of ${m.picks[0]}), all hitters ${p1(b)}"><div class="pf-cols"><div class="us" style="height:${100 * a / top}%"><span>${Math.round(a)}%</span></div><div style="height:${100 * b / top}%"></div></div>` +
          `<p>${day(m.month, { month: 'short' })}<br><small>${m.picks[0]} picks</small></p></div>`;
      }).join('') + '</div></section>';
  }
  function ranks(t) {
    // Bars get 78% of the row so the longest one still has room for its label.
    const top = Math.max(...t.ranks.map(r => rate(r.tally))), w = v => 78 * v / top, all = rate(t.board);
    const first = t.ranks.filter(r => r.hi && r.hi <= 8).reduce((n, r) => n + r.tally[1], 0);
    const total = t.ranks.reduce((n, r) => n + r.tally[1], 0);
    return '<section class="pf-box"><h3>Do hitters we rank higher homer more?</h3><p class="pf-sub">Each day we rank every hitter. This is how often each part of the board homered. Red marks the top 8, where most of our picks come from.</p>' +
      `<div class="pf-ranks" style="--avg:${w(all)}%">` + t.ranks.map(r => {
        const v = rate(r.tally);
        return `<span>${r.hi ? `${r.lo} to ${r.hi}` : `${r.lo}+`}</span><div class="t" title="${num(r.tally[1])} of ${num(r.tally[0])}"><div class="pf-bar${r.hi && r.hi <= 8 ? ' us' : ''}" style="width:${w(v)}%"></div><span class="pf-num">${p1(v)}</span></div>`;
      }).join('') + `<span></span><span class="pf-avg" style="grid-column:2">board average ${p1(all)}</span></div>` +
      `<p class="pf-note">Most homers still come from further down: hitters ranked 1 to 8 had ${num(first)} of the ${num(total)} homer games (${Math.round(100 * first / total)}%).</p></section>`;
  }
  function factors(t) {
    const list = t.factors.map(f => ({ ...f, a: rate(f.low), b: rate(f.high) })).sort((x, y) => (y.key === 'score') - (x.key === 'score') || (y.b - y.a) - (x.b - x.a));
    const lo = Math.floor(Math.min(...list.flatMap(f => [f.a, f.b]))) - 3, hi = Math.ceil(Math.max(...list.flatMap(f => [f.a, f.b]))) + 3;
    const x = v => 100 * (v - lo) / (hi - lo);
    const flat = list.filter(f => f.key !== 'score' && f.b - f.a < 2).map(f => f.label.toLowerCase());
    return '<section class="pf-box"><h3>Which parts of the score matter?</h3><p class="pf-sub">Home run rate for the lowest and highest fifth of hitters on each part. A wide gap means it separates homer hitters from the rest.</p>' +
      '<div class="pf-key"><span><i class="dot lo"></i> lowest fifth</span><span><i class="dot hi"></i> highest fifth</span></div><div class="pf-f">' +
      list.map(f => {
        const l = Math.min(f.a, f.b), r = Math.max(f.a, f.b), left = v => v === l;
        const lab = v => `<span style="${left(v) ? `right:calc(${100 - x(v)}% + 13px)` : `left:calc(${x(v)}% + 13px)`}">${v.toFixed(1)}%</span>`;
        return `<span>${f.label}</span><div class="pf-track" title="${num(f.n)} hitter-days"><i style="left:${x(l)}%;width:${x(r) - x(l)}%"></i><b style="left:${x(f.a)}%"></b><b class="hi" style="left:${x(f.b)}%"></b>${lab(f.a)}${lab(f.b)}</div>`;
      }).join('') + '</div>' +
      (flat.length ? `<p class="pf-note">So far ${flat.join(' and ')} barely ${flat.length > 1 ? 'move' : 'moves'} the home run rate.</p>` : '') + '</section>';
  }
  function book(me) {
    const head = '<section class="pf-box"><h3>Against the sportsbooks</h3>';
    if (!me || me.error || !me.n_days || !me.card?.n) {
      return head + '<p class="pf-sub">No priced picks in the current window. This fills in once games and odds are back.</p></section>';
    }
    const c = me.card, sign = v => (v > 0 ? '+' : v < 0 ? '−' : ''), pc = v => (100 * v).toFixed(1) + '%';
    const fig = (k, v, s) => `<div><dt>${k}</dt><dd>${v}<small>${s}</small></dd></div>`;
    const b = me.brier || {}, z = b.model == null || b.book == null ? '' : b.model < b.book ? 'our odds were a little closer to what happened than the book’s'
      : 'the book’s odds were a little closer to what happened than ours';
    return head + `<p class="pf-sub">One unit on every pick we had a price for: ${num(c.n)} picks over ${me.n_days} days, at the best line we captured.</p><dl class="pf-book">` +
      fig('Result', `${sign(c.units)}${Math.abs(c.units).toFixed(1)} units`, `${sign(c.roi)}${pc(Math.abs(c.roi))} return`) +
      fig('Picks that homered', pc(c.hit_rate), `${c.hits} of ${c.n}`) +
      fig('What the book expected', pc(c.mean_book_prob), 'average chance in its price') +
      fig('What we expected', pc(c.mean_model_prob), 'average chance from our score') + '</dl>' +
      `<p class="pf-note">${c.n < 1000 ? 'This is too few bets to call an edge; a handful of homers either way flips it. ' : ''}${z ? `Across ${num(b.n)} priced hitters, ${z}.` : ''}</p></section>`;
  }
  const hitters = t => '<section class="pf-box"><h3>Hitters we picked most</h3><p class="pf-sub">Tap a name for their card.</p>' +
    '<table class="pf-t"><thead><tr><th>Hitter</th><th>Picked</th><th>Homered</th><th>Rate</th></tr></thead><tbody>' +
    t.hitters.map(h => `<tr data-pid="${+h.id}"><td><button>${esc(h.name)}</button> <span class="pf-soft">${esc(h.team)}</span></td><td>${h.picks[0]}</td><td>${h.picks[1]}</td><td>${Math.round(rate(h.picks))}%</td></tr>`).join('') + '</tbody></table></section>';

  function open() {
    return loading ||= (async () => {
      const root = $('pfRoot');
      try {
        const r = await fetch('data/track_record.json');
        if (!r.ok) throw Error('track_record.json HTTP ' + r.status);
        const t = await r.json(), perf = await fetchJSON('performance');
        if (!t.picks[0]) { root.innerHTML = '<div class="pf-msg">No finished picks yet. This fills in the morning after opening day.</div>'; return; }
        const long = { month: 'long', day: 'numeric' };
        root.innerHTML = `<div class="pf"><div class="pf-head"><h2>Performance</h2><p>Live picks only, ${day(t.from, long)} to ${day(t.through, { ...long, year: 'numeric' })}.</p></div>` +
          `<div class="pf-grid">${headline(t)}${months(t)}${ranks(t)}${factors(t)}${hitters(t)}${book(perf?.market_edge)}</div></div>`;
        root.addEventListener('click', e => { const x = e.target.closest('[data-pid]'); if (x) openPlayerModal(x.dataset.pid); });
      } catch (err) {
        console.error(err);
        loading = null;
        root.innerHTML = '<div class="pf-msg">Could not load the numbers. Open the tab again to retry.</div>';
      }
    })();
  }
  document.querySelector('.tab[data-panel="stats"]').addEventListener('click', open);
  $('pfMore').addEventListener('toggle', () => renderPerformance(), { once: true });
})();
