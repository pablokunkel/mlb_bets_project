/* History tab: a calendar of every live card this season, and what each pick did.
   Reads data/season_history.json (written by export_season_history.py). */
(() => {
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
  const ymd = s => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d); };
  const day = (s, o = { month: 'short', day: 'numeric' }) => ymd(s).toLocaleDateString('en-US', o);
  const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
  let days, at, find = '', loading;

  // Longest stretch of consecutive cards where test() holds.
  function longest(test) {
    let best = { n: 0 }, from = 0;
    days.forEach((d, i) => {
      if (!test(d)) { from = i + 1; return; }
      if (i - from + 1 > best.n) best = { n: i - from + 1, a: days[from].date, b: d.date };
    });
    return best;
  }
  const span = r => r.n ? `${day(r.a)} to ${day(r.b)}` : '';

  function figures() {
    const picks = days.reduce((n, d) => n + d.picks.length, 0), hits = days.reduce((n, d) => n + d.hits, 0);
    const good = days.filter(d => d.hits).length;
    const hot = longest(d => d.hits), cold = longest(d => !d.hits);
    return [
      ['Picks that homered', (100 * hits / picks).toFixed(1) + '%', `${hits.toLocaleString()} of ${picks.toLocaleString()}`],
      ['Cards with a homer', Math.round(100 * good / days.length) + '%', `${good} of ${days.length} days`],
      ['Longest run with one', plural(hot.n, 'day'), span(hot)],
      ['Longest run without', plural(cold.n, 'day'), span(cold)],
    ].map(([k, v, s]) => `<div><dt>${k}</dt><dd>${v}<small>${s}</small></dd></div>`).join('');
  }

  const found = d => find ? d.picks.filter(p => p.name.toLowerCase().includes(find)) : [];
  function calendar() {
    const byDate = Object.fromEntries(days.map((d, i) => [d.date, i]));
    const months = [...new Set(days.map(d => d.date.slice(0, 7)))], now = days[at].date.slice(0, 7);
    $('hyMonths').innerHTML = months.map(m => `<button data-m="${m}" aria-pressed="${m === now}">${day(m + '-01', { month: 'short' })}</button>`).join('');
    $('hyCal').innerHTML = months.map(m => {
      const first = ymd(m + '-01'), len = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate();
      let out = '<span></span>'.repeat(first.getDay()), n = 0, h = 0;
      for (let i = 1; i <= len; i++) {
        const ix = byDate[`${m}-${String(i).padStart(2, '0')}`], d = days[ix];
        if (!d) { out += `<span class="hy-d off">${i}</span>`; continue; }
        // While searching, a day shows only that hitter's result.
        const mine = found(d), v = find ? mine.filter(p => p.hr).length : d.hits;
        n += find ? mine.length : d.picks.length; h += v;
        const tip = `${day(d.date)}: ${d.hits} of ${d.picks.length} homered`;
        out += `<button class="hy-d hy-${find && v ? 4 : Math.min(5, v)}${find && !mine.length ? ' dim' : ''}" data-i="${ix}" aria-pressed="${ix === at}" title="${tip}" aria-label="${tip}">${find ? (mine.length ? (v ? 'HR' : '–') : '') : v}</button>`;
      }
      return `<div class="hy-m${m === now ? ' on' : ''}" data-m="${m}"><h4>${first.toLocaleDateString('en-US', { month: 'long' })} <span>${h} of ${n} picks</span></h4><div>${out}</div></div>`;
    }).join('');
  }
  function key() {
    if (!find) {
      $('hyKey').innerHTML = [0, 1, 2, 3, 4, 5].map(n => `<i class="hy-${n}">${n === 5 ? '5+' : n}</i>`).join('') + '<span>homers from that day’s card</span>';
      return;
    }
    const all = days.flatMap(found), names = new Set(all.map(p => p.name));
    const hr = all.filter(p => p.hr).length;
    $('hyKey').innerHTML = all.length
      ? `<span>${names.size === 1 ? esc([...names][0]) : plural(names.size, 'hitter')}: picked ${plural(all.length, 'time')}, homered in ${hr} (${Math.round(100 * hr / all.length)}%)</span>`
      : '<span>We never picked a hitter by that name.</span>';
  }

  function result(p) {
    if (p.hr) return `<strong>${p.hr > 1 ? p.hr + ' HR' : 'HR'}</strong>${p.dist ? `<small>${p.dist} ft</small>` : ''}`;
    const extra = p.d3 ? 'triple' : p.d2 ? 'double' : '';
    return `${p.h == null ? 'played' : `${p.h}-for-${p.ab ?? '?'}`}${extra ? `<small>${extra}</small>` : ''}`;
  }
  function card() {
    const d = days[at];
    $('hyCard').innerHTML = `<header><button class="hy-nav" data-step="-1" aria-label="Previous card"${at ? '' : ' disabled'}>‹</button>` +
      `<div aria-live="polite"><h3>${day(d.date, { weekday: 'long', month: 'long', day: 'numeric' })}</h3><span class="hy-soft">${d.hits} of ${d.picks.length} homered</span></div>` +
      `<button class="hy-nav" data-step="1" aria-label="Next card"${at < days.length - 1 ? '' : ' disabled'}>›</button></header>` +
      d.picks.map(p => `<button class="hy-p${found(d).includes(p) ? ' mark' : ''}" data-pid="${+p.id}">` +
        `<span class="hy-face" data-i="${esc(p.name.split(' ').map(w => w[0]).join('').slice(0, 2))}"><img alt="" loading="lazy" src="${esc(headshotUrl(p.id))}"></span>` +
        `<span><b>${esc(p.name)}</b><small>${esc(p.team)}${p.opp && p.opp !== 'TBD' ? ' v ' + esc(p.opp) : ''}</small><small>Score ${p.score?.toFixed(1) ?? '–'}, #${p.rank ?? '–'} on the board</small></span>` +
        `<span class="hy-res">${result(p)}</span></button>`).join('');
  }
  function go(i) { at = Math.max(0, Math.min(days.length - 1, i)); calendar(); card(); }

  function lists() {
    const best = days.map((d, i) => ({ d, i })).sort((a, b) => b.d.hits - a.d.hits || b.d.hits / b.d.picks.length - a.d.hits / a.d.picks.length || b.i - a.i).slice(0, 5);
    const far = days.flatMap((d, i) => d.picks.filter(p => p.dist).map(p => ({ d, i, p }))).sort((a, b) => b.p.dist - a.p.dist).slice(0, 5);
    const row = (i, a, b, c) => `<li><button data-i="${i}"><b>${a}</b><span>${b}</span><span class="hy-soft">${c}</span></button></li>`;
    return `<section><h3>Best cards</h3><ol>${best.map(x => row(x.i, `${x.d.hits} of ${x.d.picks.length}`, esc(x.d.picks.filter(p => p.hr).map(p => p.name.replace(/^\S+ /, '')).join(', ')), day(x.d.date))).join('')}</ol></section>` +
      `<section><h3>Longest homers from our picks</h3><ol>${far.map(x => row(x.i, x.p.dist + ' ft', `${esc(x.p.name)}${x.p.off ? ' off ' + esc(x.p.off) : ''}`, day(x.d.date))).join('')}</ol></section>`;
  }

  function build(root) {
    at = days.length - 1;
    const names = [...new Set(days.flatMap(d => d.picks.map(p => p.name)))].sort();
    root.innerHTML = `<div class="hy"><div class="hy-head"><h2>History</h2><p>Every card since we went live on ${day(days[0].date, { month: 'long', day: 'numeric', year: 'numeric' })}. Tap a day to see its picks.</p></div>` +
      `<dl class="hy-figs">${figures()}</dl><div class="hy-main"><div><div class="hy-tools">` +
      `<input id="hyFind" type="search" list="hyNames" placeholder="Find a hitter in our picks" aria-label="Find a hitter in our picks"><datalist id="hyNames">${names.map(n => `<option value="${esc(n)}">`).join('')}</datalist>` +
      '<div class="hy-key" id="hyKey" aria-live="polite"></div></div><div class="hy-months" id="hyMonths" role="group" aria-label="Month"></div><div class="hy-cal" id="hyCal"></div></div>' +
      `<aside class="hy-card" id="hyCard"></aside></div><div class="hy-lists" id="hyLists">${lists()}</div></div>`;
    $('hyCal').addEventListener('click', e => { const b = e.target.closest('[data-i]'); if (b) go(+b.dataset.i); });
    $('hyMonths').addEventListener('click', e => {
      const m = e.target.dataset.m;
      if (m) go(days.findLastIndex(d => d.date.startsWith(m)));
    });
    $('hyLists').addEventListener('click', e => {
      const b = e.target.closest('[data-i]');
      if (b) { go(+b.dataset.i); $('hyCard').scrollIntoView({ block: 'nearest' }); }
    });
    $('hyCard').addEventListener('click', e => {
      const s = e.target.closest('[data-step]'), p = e.target.closest('[data-pid]');
      if (s) { go(at + +s.dataset.step); $('hyCard').querySelector(`[data-step="${s.dataset.step}"]`).focus(); }
      if (p) openPlayerModal(p.dataset.pid);
    });
    $('hyFind').addEventListener('input', e => {
      find = e.target.value.trim().toLowerCase();
      if (find.length < 2) find = '';
      const last = days.findLastIndex(d => found(d).length);
      if (last >= 0) at = last;
      key(); calendar(); card();
    });
    root.addEventListener('error', e => { if (e.target.tagName === 'IMG') e.target.parentNode.textContent = e.target.parentNode.dataset.i; }, true);
    key(); go(at);
  }

  function open() {
    return loading ||= (async () => {
      const root = $('hyRoot');
      try {
        const r = await fetch('data/season_history.json');
        if (!r.ok) throw Error('season_history.json HTTP ' + r.status);
        days = (await r.json()).days;
        days.forEach(d => { d.hits = d.picks.filter(p => p.hr).length; });
        if (days.length) build(root);
        else root.innerHTML = '<div class="hy-msg">No finished cards yet. The first one shows up the morning after opening day.</div>';
      } catch (err) {
        console.error(err);
        loading = null;
        root.innerHTML = '<div class="hy-msg">Could not load the history. Open the tab again to retry.</div>';
      }
    })();
  }
  document.querySelector('.tab[data-panel="history"]').addEventListener('click', open);
})();
