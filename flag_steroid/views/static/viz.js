// ECharts helpers themed from CSS variables. Markup: <div class="chart ec" id="X"></div> + <script type="application/json" data-viz="X" data-kind="sankey|funnel|gauge|calendar">{…}</script>
(function () {
  const live = new Map();
  const v = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const col = c => (typeof c === 'string' && c.startsWith('var(')) ? v(c.slice(4, -1)) : c;
  const T = () => ({ fg: v('--fg'), muted: v('--muted'), dim: v('--dim'), line: v('--line'), surface: v('--surface'), accent: v('--accent'), ok: v('--ok'), warn: v('--warn'), fail: v('--fail'), blue: v('--blue'), violet: v('--violet'), teal: v('--teal'), pink: v('--pink') });
  const mono = 'ui-monospace, Menlo, monospace';
  const base = t => ({ animationDuration: 600, textStyle: { color: t.fg, fontFamily: 'ui-sans-serif, system-ui, sans-serif' }, tooltip: { backgroundColor: t.surface, borderColor: t.line, textStyle: { color: t.fg, fontSize: 12 }, extraCssText: 'box-shadow:' + v('--shadow-2') + ';border-radius:6px' } });
  const kinds = {
    sankey(cfg, t) {
      const pal = { match: t.accent, kept: t.ok, gained: t.blue, lost: t.fail, untouched: t.dim, 'no match': t.dim };
      return { ...base(t), series: [{ type: 'sankey', layout: 'none', left: 8, right: 92, top: 8, bottom: 8, nodeWidth: 14, nodeGap: 18, draggable: false, emphasis: { focus: 'adjacency' },
        label: { color: t.fg, fontSize: 12, formatter: p => p.name + (p.value != null ? '  ' + p.value : '') },
        lineStyle: { color: 'gradient', opacity: .35, curveness: .5 },
        data: cfg.nodes.map(n => ({ name: n.name, value: n.value, itemStyle: { color: n.color ? (t[n.color] || col(n.color)) : (pal[n.name.toLowerCase().split(' ')[0]] || t.muted), borderWidth: 0 } })),
        links: cfg.links.map(l => ({ source: l.source, target: l.target, value: Math.max(l.value, .0001) })) }] };
    },
    funnel(cfg, t) {
      const cols = [t.accent, t.blue, t.violet, t.teal, t.pink];
      return { ...base(t), tooltip: { ...base(t).tooltip, trigger: 'item', formatter: p => p.name + ': <b>' + p.value + '</b>' }, legend: { bottom: 0, textStyle: { color: t.muted, fontSize: 11 } },
        series: cfg.groups.map((g, i) => ({ type: 'funnel', name: g.name, left: (i * 100 / cfg.groups.length) + '%', width: (100 / cfg.groups.length - 4) + '%', top: 10, bottom: 30, sort: 'descending', gap: 2, minSize: '12%',
          label: { color: v('--accent-ink'), fontWeight: 600, fontSize: 11, position: 'inside', formatter: p => p.name === 'exposed' ? p.value : p.value + ' · ' + g.rate }, itemStyle: { borderWidth: 0 },
          data: [{ name: 'exposed', value: g.exposed, itemStyle: { color: cols[i % cols.length] } }, { name: 'converted', value: g.converted, itemStyle: { color: cols[i % cols.length], opacity: .62 } }] })) };
    },
    gauge(cfg, t) {
      const c = cfg.value >= 70 ? t.fail : cfg.value >= 40 ? t.warn : t.ok;
      return { ...base(t), series: [{ type: 'gauge', startAngle: 210, endAngle: -30, min: 0, max: 100, radius: '100%', center: ['50%', '62%'], progress: { show: true, width: 10, itemStyle: { color: c } },
        axisLine: { lineStyle: { width: 10, color: [[1, t.line]] } }, axisTick: { show: false }, splitLine: { show: false }, axisLabel: { show: false }, pointer: { show: false },
        detail: { valueAnimation: true, offsetCenter: [0, '-5%'], fontSize: 22, fontWeight: 700, fontFamily: mono, color: t.fg, formatter: '{value}' }, title: { offsetCenter: [0, '40%'], fontSize: 11, color: t.muted },
        data: [{ value: cfg.value, name: cfg.label || 'risk' }] }] };
    },
    calendar(cfg, t) {
      // cfg.days: [["2026-11-01", share 0..1, "label"], …]; share = dominant-value share, colour by value index
      const cols = [t.accent, t.blue, t.violet, t.teal, t.pink];
      const end = cfg.days[cfg.days.length - 1][0], start = cfg.days[0][0];
      return { ...base(t), tooltip: { ...base(t).tooltip, formatter: p => p.value[0] + '<br>' + (p.value[2] || '') },
        visualMap: { show: false, min: 0, max: 1, inRange: { color: [t.line, cfg.color ? (t[cfg.color] || cfg.color) : t.accent] } },
        calendar: { top: 20, left: 24, right: 8, bottom: 4, cellSize: ['auto', 14], range: [start, end], splitLine: { show: false }, itemStyle: { color: 'transparent', borderWidth: 2, borderColor: t.surface }, dayLabel: { color: t.dim, fontSize: 10, nameMap: ['S', 'M', 'T', 'W', 'T', 'F', 'S'] }, monthLabel: { color: t.muted, fontSize: 10 }, yearLabel: { show: false } },
        series: [{ type: 'heatmap', coordinateSystem: 'calendar', data: cfg.days }] };
    },
    // radar: one axis per experiment check. value 100 PASS / 50 WARN / 0 FAIL, SKIP left out of the ring.
    radar(cfg, t) {
      const col = cfg.status === 'FAIL' ? t.fail : cfg.status === 'WARN' ? t.warn : t.ok;
      return { ...base(t), tooltip: { ...base(t).tooltip, formatter: p => cfg.indicator.map((a, i) => a.name + ': ' + (cfg.labels[i] || '')).join('<br>') },
        radar: { indicator: cfg.indicator, radius: '66%', center: ['50%', '54%'], splitNumber: 2, shape: 'polygon',
          axisName: { color: t.muted, fontSize: 10 },
          splitLine: { lineStyle: { color: t.line } }, axisLine: { lineStyle: { color: t.line } },
          splitArea: { areaStyle: { color: ['transparent', 'transparent'] } } },
        series: [{ type: 'radar', symbolSize: 4, data: [{ value: cfg.values,
          itemStyle: { color: col }, lineStyle: { color: col, width: 2 },
          areaStyle: { color: col, opacity: .18 } }] }] };
    },
    // errorbar: conversion rate per arm with its 95% interval. Replaces the hand-rolled SVG,
    // which scaled absurdly when an experiment had a single arm.
    errorbar(cfg, t) {
      const cols = [t.accent, t.violet, t.blue, t.ok, t.pink];
      const pct = v => (v * 100).toFixed(1) + ' %';
      return { ...base(t), grid: { left: 8, right: 16, top: 28, bottom: 8, containLabel: true },
        tooltip: { ...base(t).tooltip, trigger: 'item', formatter: p => {
          const a = cfg.arms[p.dataIndex]; if (!a) return '';
          return '<b>' + a.name + '</b><br>' + pct(a.rate) + '  (' + pct(a.lo) + ' – ' + pct(a.hi) + ')<br>' + a.conv + ' of ' + a.n + ' converted'; } },
        xAxis: { type: 'category', data: cfg.arms.map(a => a.name), axisLabel: { color: t.fg, fontFamily: mono, fontSize: 11 },
          axisLine: { lineStyle: { color: t.line } }, axisTick: { show: false } },
        yAxis: { type: 'value', max: cfg.max, axisLabel: { color: t.dim, fontFamily: mono, fontSize: 10, formatter: v => (v * 100).toFixed(0) + '%' },
          splitLine: { lineStyle: { color: t.line } } },
        series: [
          { type: 'bar', barMaxWidth: 54, data: cfg.arms.map((a, i) => ({ value: a.rate, itemStyle: { color: cols[i % cols.length], opacity: .85, borderRadius: [4, 4, 0, 0] } })),
            label: { show: true, position: 'top', color: t.fg, fontFamily: mono, fontSize: 11, formatter: p => pct(p.value) } },
          { type: 'custom', data: cfg.arms.map(a => [a.lo, a.hi]), z: 5, renderItem: (params, api) => {
              const x = api.coord([params.dataIndex, 0])[0], lo = api.coord([0, api.value(0)])[1], hi = api.coord([0, api.value(1)])[1], w = 9;
              const line = (x1, y1, x2, y2) => ({ type: 'line', shape: { x1, y1, x2, y2 }, style: { stroke: t.fg, lineWidth: 1.5 } });
              return { type: 'group', children: [line(x, lo, x, hi), line(x - w, hi, x + w, hi), line(x - w, lo, x + w, lo)] }; } },
        ] };
    },
    // heatmap: a labelled matrix, used for segment overlap
    heatmap(cfg, t) {
      return { ...base(t), grid: { left: 8, right: 8, top: 8, bottom: 8, containLabel: true },
        tooltip: { ...base(t).tooltip, formatter: p => cfg.y[p.value[1]] + ' ∩ ' + cfg.x[p.value[0]] + ': <b>' + p.value[2] + '</b>' },
        xAxis: { type: 'category', data: cfg.x, splitArea: { show: true }, axisLabel: { color: t.muted, fontSize: 10, rotate: cfg.x.length > 5 ? 30 : 0 }, axisLine: { show: false }, axisTick: { show: false } },
        yAxis: { type: 'category', data: cfg.y, splitArea: { show: true }, axisLabel: { color: t.muted, fontSize: 10 }, axisLine: { show: false }, axisTick: { show: false } },
        visualMap: { show: false, min: 0, max: cfg.max || 1, inRange: { color: [t.surface, t.accent] } },
        series: [{ type: 'heatmap', data: cfg.data, label: { show: true, color: t.fg, fontFamily: mono, fontSize: 10 },
          itemStyle: { borderColor: t.line, borderWidth: 1 } }] };
    },
    bar(cfg, t) {
      const cols = [t.accent, t.blue, t.violet, t.teal, t.pink, t.ok];
      return { ...base(t), grid: { left: 8, right: 16, top: 8, bottom: 8, containLabel: true }, tooltip: { ...base(t).tooltip, trigger: 'axis', axisPointer: { type: 'shadow' } },
        xAxis: { type: 'value', axisLabel: { color: t.dim, fontFamily: mono, fontSize: 10 }, splitLine: { lineStyle: { color: t.line } } }, yAxis: { type: 'category', data: cfg.labels, inverse: true, axisLabel: { color: t.fg, fontFamily: mono, fontSize: 11 }, axisLine: { show: false }, axisTick: { show: false } },
        series: cfg.series.map((s, i) => ({ type: 'bar', name: s.label, stack: cfg.stacked ? 'a' : undefined, data: s.data, barMaxWidth: 18, itemStyle: { color: s.color ? (t[s.color] || s.color) : cols[i % cols.length], borderRadius: cfg.stacked ? 0 : 4 } })) };
    },
  };
  function render(el, cfg) {
    if (!window.echarts) return;
    const t = T(); const prev = live.get(el); if (prev) prev.dispose();
    const ch = echarts.init(el, null, { renderer: 'canvas' }); ch.setOption(kinds[cfg.kind](cfg, t)); live.set(el, ch);
  }
  function init(root) {
    (root || document).querySelectorAll('script[type="application/json"][data-viz]').forEach(sc => {
      const el = document.getElementById(sc.dataset.viz); if (!el || el.dataset.done) return; el.dataset.done = 1;
      let cfg; try { cfg = JSON.parse(sc.textContent); } catch (e) { el.textContent = 'chart data error'; return; }
      cfg.kind = cfg.kind || sc.dataset.kind; el.__cfg = cfg;
      try { render(el, cfg); } catch (e) { el.textContent = 'chart error: ' + e.message; console.error(e); }
    });
  }
  addEventListener('resize', () => live.forEach(c => c.resize()));
  addEventListener('themechange', () => live.forEach((c, el) => render(el, el.__cfg)));
  document.body.addEventListener('htmx:beforeSwap', e => { live.forEach((c, el) => { if (e.target.contains(el)) { c.dispose(); live.delete(el); } }); });
  document.body.addEventListener('htmx:afterSwap', e => init(e.target));
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => init()); else init();
  window.steroidViz = { init, render };
})();
