// uPlot wrappers. Each <script type="application/json" data-chart="ID"> holds {x:[unix s], series:[{label,color,data}], marks:[{t,label}], height, stacked}
(function () {
  const cv = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const col = c => c && c.startsWith('var(') ? cv(c.slice(4, -1)) : c; // series colours arrive as CSS tokens
  const live = [];
  function stack(data) { const out = [data[0]]; let acc = new Array(data[0].length).fill(0); for (let i = 1; i < data.length; i++) { acc = acc.map((a, j) => a + (data[i][j] || 0)); out.push(acc); } return out; }
  function area(el, cfg) {
    const raw = [cfg.x, ...cfg.series.map(s => s.data)], labels = cfg.series.map(s => s.label);
    const series = [{}, ...cfg.series.map(s => ({ label: s.label, stroke: col(s.color), fill: col(s.color) + '38', width: 1.5, points: { show: false } }))];
    const bands = []; for (let i = series.length - 1; i > 1; i--) bands.push({ series: [i, i - 1] });
    let tip;
    const plugin = { hooks: {
      init: u => { tip = document.createElement('div'); tip.className = 'utip'; u.over.appendChild(tip); u.over.addEventListener('mouseleave', () => tip.style.display = 'none'); },
      draw: u => { const ctx = u.ctx; ctx.save(); ctx.setLineDash([4, 4]); ctx.strokeStyle = cv('--accent'); ctx.lineWidth = 1;
        (cfg.marks || []).forEach(m => { const x = u.valToPos(m.t, 'x', true); if (x < u.bbox.left || x > u.bbox.left + u.bbox.width) return; ctx.beginPath(); ctx.moveTo(x, u.bbox.top); ctx.lineTo(x, u.bbox.top + u.bbox.height); ctx.stroke(); }); ctx.restore(); },
      setCursor: u => { const i = u.cursor.idx; if (i == null || !tip) { if (tip) tip.style.display = 'none'; return; }
        const d = new Date(u.data[0][i] * 1000); let h = '<b>' + d.toISOString().slice(5, 16).replace('T', ' ') + 'Z</b>';
        labels.forEach((l, k) => { const v = raw[k + 1][i]; if (v) h += '<div><span class="sw" style="background:' + cfg.series[k].color + '"></span>' + l + ' <b>' + v + '</b></div>'; });
        tip.innerHTML = h; tip.style.display = 'block'; tip.style.left = Math.max(0, Math.min(u.cursor.left + 12, el.clientWidth - 170)) + 'px'; tip.style.top = Math.max(0, u.cursor.top - 10) + 'px'; }
    } };
    const opts = { width: el.clientWidth || 600, height: cfg.height || 220, series, bands, legend: { show: false }, scales: { y: { range: (u, min, max) => [0, Math.max(1, max) * 1.08] } }, cursor: { points: { size: 6 }, y: false }, plugins: [plugin],
      axes: [{ stroke: cv('--dim'), grid: { show: false }, ticks: { show: false }, font: '11px ui-monospace' }, { stroke: cv('--dim'), grid: { stroke: cv('--line') }, ticks: { show: false }, size: 44, font: '11px ui-monospace' }] };
    const u = new uPlot(opts, cfg.stacked === false ? raw : stack(raw), el);
    live.push({ el, cfg, u });
    addEventListener('resize', () => u.setSize({ width: el.clientWidth, height: cfg.height || 220 }));
    el.closest('[hx-target]')?.addEventListener('htmx:beforeSwap', () => u.destroy(), { once: true });
    return u;
  }
  function init(root) {
    (root || document).querySelectorAll('script[type="application/json"][data-chart]').forEach(sc => {
      const el = document.getElementById(sc.dataset.chart); if (!el || el.dataset.done) return; el.dataset.done = 1;
      let cfg; try { cfg = JSON.parse(sc.textContent); } catch (e) { el.textContent = 'chart data error'; return; }
      if (!cfg.x || cfg.x.length < 2) { el.innerHTML = '<div class="empty small">not enough hourly data yet (needs 2+ hours)</div>'; return; }
      try { area(el, cfg); } catch (e) { el.textContent = 'chart error: ' + e.message; console.error(e); }
    });
  }
  addEventListener('themechange', () => { live.splice(0).forEach(x => { x.u.destroy(); delete x.el.dataset.done; }); init(); });
  window.steroidCharts = { init };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => init()); else init();
  document.body.addEventListener('htmx:afterSwap', e => init(e.target));
})();
