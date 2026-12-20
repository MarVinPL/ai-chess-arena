(function () {
  'use strict';
  var REPO = 'https://github.com/MarVinPL/ai-chess-arena/issues/';
  var $ = function (id) { return document.getElementById(id); };
  var stateEl = $('ag-state'), sourceEl = $('ag-source'), tilesEl = $('ag-tiles'), infoEl = $('ag-info');
  var canvas = $('ag-canvas'), cx = canvas.getContext('2d');
  var model = null, nodes = new Map(), G = [], E = [], gmap = new Map();
  var sel = null, cam = {x: 0, y: 0, k: 1}, W = 0, H = 0, dpr = 1;
  var F = {}, layout = 'force', laidOut = null;
  var GROUPS = {
    kind: [['ISSUE', 'Issue'], ['PR', 'PR'], ['EPIC', 'EPIC']],
    state: [['OPEN', 'Otwarte'], ['CLOSED', 'Zamknięte']],
    draft: [['DRAFT', 'Draft'], ['READY', 'Nie draft']],
    hold: [['HOLD', 'HOLD'], ['UNKNOWN', 'Nieznany'], ['NONE', 'Brak']],
    coverage: [['YES', 'Blokowany'], ['NO', 'Niezablokowany'], ['UNKNOWN', 'Nieznane']],
    edge: [['PARENT_OF', 'Rodzic → dziecko'], ['BLOCKS', 'Blokuje'], ['QUEUE_NEXT', 'Kolejka']]
  };
  function defaults() {
    F = {kind: new Set(), state: new Set(['OPEN']), draft: new Set(), hold: new Set(),
      coverage: new Set(), queue: new Set(), label: new Set(), edge: new Set(['PARENT_OF', 'BLOCKS'])};
  }
  function el(tag, text, cls) {
    var e = document.createElement(tag);
    if (text !== undefined) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  }
  function link(n) {
    var a = el('a', '#' + n);
    a.href = REPO + String(n);
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    return a;
  }
  function checkbox(group, value, label) {
    var l = el('label'), c = document.createElement('input');
    c.type = 'checkbox';
    c.dataset.group = group;
    c.dataset.value = value;
    c.checked = F[group].has(value);
    l.appendChild(c);
    l.appendChild(document.createTextNode(label));
    return l;
  }
  function buildFilters() {
    Object.keys(GROUPS).forEach(function (g) {
      var box = document.querySelector('[data-group="' + g + '"]');
      while (box.lastChild && box.lastChild.nodeName !== 'LEGEND') box.removeChild(box.lastChild);
      GROUPS[g].forEach(function (o) { box.appendChild(checkbox(g, o[0], o[1])); });
    });
    ['queue', 'label'].forEach(function (g) {
      var box = document.querySelector('[data-group="' + g + '"]'), seen = new Set();
      box.textContent = '';
      model.nodes.forEach(function (n) { (g === 'queue' ? n.queues : n.labels).forEach(function (v) { seen.add(v); }); });
      Array.from(seen).sort().forEach(function (v) { box.appendChild(checkbox(g, v, v)); });
    });
  }
  function any(set, test) { return set.size === 0 || test(set); }
  function pass(n) {
    return any(F.kind, function (s) { return s.has(n.classification); }) &&
      any(F.state, function (s) { return s.has(n.state); }) &&
      any(F.draft, function (s) { return s.has(n.draft === true ? 'DRAFT' : 'READY'); }) &&
      any(F.hold, function (s) { return s.has(n.hold.value); }) &&
      any(F.coverage, function (s) { return s.has(n.blocked); }) &&
      any(F.queue, function (s) { return n.queues.some(function (q) { return s.has(q); }); }) &&
      any(F.label, function (s) { return n.labels.some(function (q) { return s.has(q); }); });
  }
  function tile(label, value) {
    var t = el('div', undefined, 'ag-tile');
    t.appendChild(el('b', String(value)));
    t.appendChild(el('span', label));
    return t;
  }
  function rebuild() {
    var vis = new Set();
    model.nodes.forEach(function (n) { if (pass(n)) vis.add(n.number); });
    var edges = model.edges.filter(function (e) { return F.edge.has(e.type) && vis.has(e.from) && vis.has(e.to); });
    var touched = new Set();
    edges.forEach(function (e) { touched.add(e.from); touched.add(e.to); });
    var old = laidOut === layout ? new Map(G.map(function (g) { return [g.n, g]; })) : new Map();
    G = Array.from(touched).sort(function (a, b) { return a - b; }).map(function (num, i) {
      var n = nodes.get(num), prev = old.get(num), a = i * 2.399963;
      var deg = edges.filter(function (e) { return e.from === num; }).length;
      return prev ? prev : {n: num, d: n, x: Math.cos(a) * (30 + i * 3), y: Math.sin(a) * (30 + i * 3), vx: 0, vy: 0,
        rad: 5 + Math.min(12, Math.sqrt(deg) * 3) + (n.classification === 'EPIC' ? 3 : 0)};
    });
    gmap = new Map(G.map(function (g) { return [g.n, g]; }));
    E = edges.map(function (e) { return {t: e.type, a: gmap.get(e.from), b: gmap.get(e.to), e: e}; });
    tilesEl.textContent = '';
    tilesEl.appendChild(tile('Węzły w widoku', vis.size));
    tilesEl.appendChild(tile('Na grafie', G.length));
    tilesEl.appendChild(tile('Krawędzie', E.length));
    ['PARENT_OF', 'BLOCKS', 'QUEUE_NEXT'].forEach(function (t) {
      tilesEl.appendChild(tile(GROUPS.edge.filter(function (o) { return o[0] === t; })[0][1], E.filter(function (x) { return x.t === t; }).length));
    });
    tilesEl.appendChild(tile('Wszystkie węzły', model.nodes.length));
    sel = null;
    infoEl.textContent = G.length ? 'Dotknij węzła, żeby zobaczyć szczegóły i dowody krawędzi.' : 'Nic nie pasuje do filtrów lub brak krawędzi wybranych rodzajów.';
    laidOut = layout;
    if (layout === 'tree') treeLayout(); else for (var i = 0; i < 260; i++) step(1 - i / 300);
    syncTools();
    fit();
    draw();
  }
  function treeLayout() {
    var kids = new Map(), hasParent = new Set(), pos = new Map(), row = 0;
    G.forEach(function (g) { kids.set(g.n, []); });
    E.forEach(function (x) {
      if (x.t !== 'PARENT_OF' || hasParent.has(x.b.n)) return;
      hasParent.add(x.b.n); kids.get(x.a.n).push(x.b);
    });
    function place(g, depth, seen) {
      seen.add(g.n);
      var ys = [];
      kids.get(g.n).forEach(function (c) { if (!seen.has(c.n)) ys.push(place(c, depth + 1, seen)); });
      var y = ys.length ? (ys[0] + ys[ys.length - 1]) / 2 : row++ * 34;
      g.x = depth * 130; g.y = y; g.vx = 0; g.vy = 0;
      return y;
    }
    var seen = new Set();
    G.filter(function (g) { return !hasParent.has(g.n); }).sort(function (a, b) {
      return (b.d.classification === 'EPIC') - (a.d.classification === 'EPIC') || a.n - b.n;
    }).forEach(function (g) { place(g, 0, seen); row += 0.6; });
    G.forEach(function (g) { if (!seen.has(g.n)) { place(g, 0, seen); row += 0.6; } });
  }
  function syncTools() {
    $('ag-closed').setAttribute('aria-pressed', String(F.state.has('CLOSED')));
    $('ag-force').setAttribute('aria-pressed', String(layout === 'force'));
    $('ag-tree').setAttribute('aria-pressed', String(layout === 'tree'));
  }
  function step(alpha) {
    var n = G.length, i, j, a, b, dx, dy, d2, d, f;
    for (i = 0; i < n; i++) {
      a = G[i];
      for (j = i + 1; j < n; j++) {
        b = G[j]; dx = b.x - a.x; dy = b.y - a.y; d2 = dx * dx + dy * dy + 0.01;
        if (d2 > 360000) continue;
        d = Math.sqrt(d2); f = 3600 / d2 * alpha;
        a.vx -= dx / d * f; a.vy -= dy / d * f; b.vx += dx / d * f; b.vy += dy / d * f;
      }
    }
    E.forEach(function (x) {
      var len = (x.t === 'PARENT_OF' ? 60 : 90) + x.a.rad + x.b.rad, k = x.t === 'PARENT_OF' ? 0.04 : 0.015;
      var ex = x.b.x - x.a.x, ey = x.b.y - x.a.y, dd = Math.sqrt(ex * ex + ey * ey) || 1, ff = (dd - len) * k * alpha;
      x.a.vx += ex / dd * ff; x.a.vy += ey / dd * ff; x.b.vx -= ex / dd * ff; x.b.vy -= ey / dd * ff;
    });
    G.forEach(function (g) { g.vx -= g.x * 0.012 * alpha; g.vy -= g.y * 0.012 * alpha; g.x += g.vx; g.y += g.vy; g.vx *= 0.6; g.vy *= 0.6; });
  }
  function fit(all) {
    var rc = canvas.getBoundingClientRect();
    dpr = window.devicePixelRatio || 1; W = rc.width; H = rc.height;
    canvas.width = Math.max(1, Math.round(W * dpr)); canvas.height = Math.max(1, Math.round(H * dpr));
    if (!G.length) { cam = {x: W / 2, y: H / 2, k: 1}; return; }
    var xs = G.map(function (g) { return g.x; }).sort(function (a, b) { return a - b; });
    var ys = G.map(function (g) { return g.y; }).sort(function (a, b) { return a - b; });
    var lo = Math.floor(G.length * 0.03), hi = G.length - 1 - lo;
    if (all || layout === 'tree' || hi <= lo) { lo = 0; hi = G.length - 1; }
    var x0 = xs[lo], x1 = xs[hi], y0 = ys[lo], y1 = ys[hi];
    var k = Math.min(W / (x1 - x0 + 80), H / (y1 - y0 + 80));
    if (layout === 'tree' && !all) {
      cam.k = Math.min(Math.max(W / (x1 - x0 + 120), 0.3), 1.2);
      cam.x = 40 - x0 * cam.k; cam.y = 30 - y0 * cam.k;
      return;
    }
    cam.k = Math.min(Math.max(k, 0.05), 2);
    cam.x = W / 2 - (x0 + x1) / 2 * cam.k; cam.y = H / 2 - (y0 + y1) / 2 * cam.k;
  }
  function css(name) { return getComputedStyle(document.querySelector('.ag')).getPropertyValue(name).trim() || '#888'; }
  function arrow(a, b, color) {
    var dx = b.x - a.x, dy = b.y - a.y, d = Math.hypot(dx, dy) || 1, ux = dx / d, uy = dy / d, L = 7 / Math.sqrt(cam.k);
    var ex = b.x - ux * (b.rad + 2), ey = b.y - uy * (b.rad + 2);
    cx.setLineDash([]); cx.fillStyle = color; cx.beginPath(); cx.moveTo(ex, ey);
    cx.lineTo(ex - ux * L - uy * L * 0.45, ey - uy * L + ux * L * 0.45);
    cx.lineTo(ex - ux * L + uy * L * 0.45, ey - uy * L - ux * L * 0.45); cx.closePath(); cx.fill();
  }
  function near(g) {
    var s = new Set([g]);
    E.forEach(function (x) { if (x.a === g) s.add(x.b); if (x.b === g) s.add(x.a); });
    return s;
  }
  function draw() {
    cx.setTransform(dpr, 0, 0, dpr, 0, 0); cx.clearRect(0, 0, W, H);
    cx.fillStyle = getComputedStyle(canvas).color;
    if (!G.length) { cx.textAlign = 'center'; cx.font = '14px system-ui'; cx.fillText('Brak węzłów do pokazania', W / 2, H / 2); return; }
    cx.setTransform(dpr * cam.k, 0, 0, dpr * cam.k, dpr * cam.x, dpr * cam.y);
    var nb = sel ? near(sel) : null, sk = 1 / Math.sqrt(cam.k);
    var colors = {PARENT_OF: css('--ag-line'), BLOCKS: css('--ag-blk'), QUEUE_NEXT: css('--ag-q')};
    ['PARENT_OF', 'QUEUE_NEXT', 'BLOCKS'].forEach(function (t) {
      E.forEach(function (x) {
        if (x.t !== t) return;
        var on = !sel || x.a === sel || x.b === sel;
        cx.globalAlpha = on ? (sel ? 1 : 0.65) : 0.07; cx.strokeStyle = colors[t]; cx.lineWidth = (on && sel ? 3 : 1.6) * sk;
        cx.setLineDash(t === 'BLOCKS' ? [7 * sk, 5 * sk] : t === 'QUEUE_NEXT' ? [2 * sk, 4 * sk] : []);
        cx.beginPath(); cx.moveTo(x.a.x, x.a.y); cx.lineTo(x.b.x, x.b.y); cx.stroke();
        if (on && (sel || cam.k > 0.8)) arrow(x.a, x.b, colors[t]);
      });
    });
    cx.setLineDash([]);
    G.forEach(function (g) {
      cx.globalAlpha = nb && !nb.has(g) ? 0.15 : 1; cx.beginPath();
      if (g.d.classification === 'EPIC') {
        var q = g.rad * 1.25; cx.moveTo(g.x, g.y - q); cx.lineTo(g.x + q, g.y); cx.lineTo(g.x, g.y + q); cx.lineTo(g.x - q, g.y); cx.closePath();
      } else cx.arc(g.x, g.y, g.rad, 0, 6.2832);
      cx.fillStyle = css(g.d.state === 'OPEN' ? '--ag-open' : '--ag-closed'); cx.fill();
      if (g.d.blocked === 'YES') { cx.lineWidth = 2.4 * sk; cx.strokeStyle = css('--ag-blk'); cx.stroke(); }
      if (g === sel) { cx.lineWidth = 3.2 * sk; cx.strokeStyle = getComputedStyle(canvas).color; cx.stroke(); }
    });
    cx.globalAlpha = 1; cx.font = '600 ' + 12 * sk + 'px system-ui'; cx.textAlign = 'center';
    G.forEach(function (g) {
      if (sel ? !nb.has(g) : !(g.d.classification === 'EPIC' || cam.k > 1.4)) return;
      cx.fillStyle = getComputedStyle(canvas).color; cx.fillText('#' + g.n, g.x, g.y - g.rad - 4 * sk);
    });
  }
  function select(g) {
    sel = g; infoEl.textContent = '';
    if (!g) { infoEl.textContent = 'Dotknij węzła, żeby zobaczyć szczegóły i dowody krawędzi.'; draw(); return; }
    var d = g.d, line = el('div');
    line.appendChild(link(g.n));
    line.appendChild(document.createTextNode(' · ' + d.classification + ' · ' + (d.state === 'OPEN' ? 'otwarte' : 'zamknięte') +
      (d.draft === true ? ' · draft' : '') + ' · HOLD: ' + d.hold.value + (d.hold.markers.length ? ' (' + d.hold.markers.join(', ') + ')' : '') +
      ' · blokada: ' + d.blocked + (d.queues.length ? ' · kolejka: ' + d.queues.join(', ') : '')));
    infoEl.appendChild(line);
    var ul = el('ul');
    E.filter(function (x) { return x.a === g || x.b === g; }).forEach(function (x) {
      var li = el('li'), other = x.a === g ? x.b : x.a;
      li.appendChild(document.createTextNode(x.t + (x.a === g ? ' → ' : ' ← ')));
      li.appendChild(link(other.n));
      li.appendChild(document.createTextNode(' (dowód: ' + x.e.evidence.join(', ') + (x.e.queue ? '; kolejka ' + x.e.queue : '') + ')'));
      ul.appendChild(li);
    });
    infoEl.appendChild(ul); draw();
  }
  function toWorld(px, py) { return [(px - cam.x) / cam.k, (py - cam.y) / cam.k]; }
  function hit(px, py) {
    var w = toWorld(px, py), best = null, bd = 1e9;
    G.forEach(function (g) { var d = Math.hypot(g.x - w[0], g.y - w[1]); if (d <= g.rad * 1.3 + 6 / cam.k && d < bd) { bd = d; best = g; } });
    return best;
  }
  var pan = null, moved = 0, ptrs = new Map(), pinch = 0;
  function pos(e) { var r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; }
  function zoom(px, py, f) {
    var k = Math.min(Math.max(cam.k * f, 0.03), 8), r = k / cam.k;
    cam.x = px - (px - cam.x) * r; cam.y = py - (py - cam.y) * r; cam.k = k; draw();
  }
  canvas.addEventListener('pointerdown', function (e) {
    try { canvas.setPointerCapture(e.pointerId); } catch (err) { /* synthetic or ended pointer */ }
    var p = pos(e); ptrs.set(e.pointerId, p);
    if (ptrs.size === 2) { var a = Array.from(ptrs.values()); pinch = Math.hypot(a[0][0] - a[1][0], a[0][1] - a[1][1]); pan = null; moved = 99; return; }
    pan = {x: p[0], y: p[1]}; moved = 0;
  });
  canvas.addEventListener('pointermove', function (e) {
    if (!ptrs.has(e.pointerId)) return; var p = pos(e); ptrs.set(e.pointerId, p);
    if (ptrs.size === 2) {
      var a = Array.from(ptrs.values()), d = Math.hypot(a[0][0] - a[1][0], a[0][1] - a[1][1]);
      if (pinch > 0 && d > 0) zoom((a[0][0] + a[1][0]) / 2, (a[0][1] + a[1][1]) / 2, d / pinch);
      pinch = d; moved = 99; return;
    }
    if (!pan) return;
    moved += Math.abs(p[0] - pan.x) + Math.abs(p[1] - pan.y);
    cam.x += p[0] - pan.x; cam.y += p[1] - pan.y; pan.x = p[0]; pan.y = p[1]; draw();
  });
  function up(e) {
    var was = ptrs.size; ptrs.delete(e.pointerId); if (ptrs.size < 2) pinch = 0;
    if (was === 1 && pan && moved < 6) { var p = pos(e); select(hit(p[0], p[1])); }
    pan = null;
  }
  canvas.addEventListener('pointerup', up);
  canvas.addEventListener('pointercancel', function (e) { ptrs.delete(e.pointerId); pinch = 0; pan = null; });
  canvas.addEventListener('wheel', function (e) {
    e.preventDefault(); var p = pos(e); zoom(p[0], p[1], e.deltaY < 0 ? 1.15 : 1 / 1.15);
  }, {passive: false});
  $('ag-closed').addEventListener('click', function () {
    if (!model) return; if (F.state.has('CLOSED')) F.state.delete('CLOSED'); else F.state.add('CLOSED');
    buildFilters(); rebuild();
  });
  function setLayout(m) { if (!model || layout === m) return; layout = m; rebuild(); }
  $('ag-force').addEventListener('click', function () { setLayout('force'); });
  $('ag-tree').addEventListener('click', function () { setLayout('tree'); });
  $('ag-fit').addEventListener('click', function () { if (model) { fit(true); draw(); } });
  document.querySelector('.ag-filters').addEventListener('change', function (e) {
    var c = e.target; if (!c.dataset || !c.dataset.group) return;
    var s = F[c.dataset.group]; if (c.checked) s.add(c.dataset.value); else s.delete(c.dataset.value);
    rebuild();
  });
  $('ag-reset').addEventListener('click', function () { defaults(); buildFilters(); rebuild(); });
  window.addEventListener('resize', function () { if (model) { fit(); draw(); } });
  // #753: redraw with the new palette when the panel theme changes.
  document.addEventListener('arena-theme-change', function () { if (model) draw(); });
  if (window.matchMedia) { var scheme = window.matchMedia('(prefers-color-scheme: light)'); if (scheme.addEventListener) scheme.addEventListener('change', function () { if (model) draw(); }); }
  function fail(text) { stateEl.textContent = text; }
  defaults();
  fetch('/api/arena-graph/model', {credentials: 'same-origin', cache: 'no-store'}).then(function (r) {
    if (!r.ok) throw new Error('HTTP');
    return r.json();
  }).then(function (data) {
    if (data.state === 'EMPTY') { fail('Brak pliku modelu grafu. Skopiuj ag03-model-complete.json do katalogu danych panelu.'); return; }
    if (data.state !== 'OK' || !data.model) { fail('Model grafu jest nieprawidłowy (' + String(data.reason || 'błąd') + ').'); return; }
    model = data.model; model.nodes.forEach(function (n) { nodes.set(n.number, n); });
    stateEl.textContent = 'Model ' + model.schema + ', status ' + model.status + '.';
    sourceEl.textContent = 'SHA-256 pliku: ' + String(data.sha256).slice(0, 16) + '…';
    buildFilters(); rebuild();
  }).catch(function () { fail('Nie udało się pobrać modelu grafu. Sprawdź logowanie i stan serwera.'); });
}());
