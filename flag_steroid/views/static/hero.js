// ASCII sine-field behind the wordmark. ~20 fps, one textContent write per frame; reduced-motion gets one static frame.
(function () {
  const pre = document.getElementById('wave'); if (!pre) return;
  const R = ' .:-=+*#%@', calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
  let cols = 120, rows = 16, t = 0, last = 0;
  function size() { const w = pre.clientWidth || 900; cols = Math.max(60, Math.min(180, Math.floor(w / 8.4))); }
  function frame(now) {
    if (now - last < 50) return requestAnimationFrame(frame);
    last = now; let s = '';
    for (let y = 0; y < rows; y++) {
      for (let x = 0; x < cols; x++) {
        const v = Math.sin(x / 9 + t) + Math.sin(y / 3 + t * .6) + Math.sin((x + y) / 7 - t * .4);
        s += R[Math.max(0, Math.min(R.length - 1, ((v + 3) / 6 * R.length) | 0))];
      }
      s += '\n';
    }
    pre.textContent = s; t += .035;
    if (!calm) requestAnimationFrame(frame);
  }
  size(); addEventListener('resize', size); frame(0);
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !calm) { last = 0; requestAnimationFrame(frame); } });
  // counters: count up from 0 to data-n once
  document.querySelectorAll('[data-n]').forEach(el => {
    const n = +el.dataset.n, t0 = performance.now(); if (calm || !n) { el.textContent = n.toLocaleString(); return; }
    (function tick(now) { const p = Math.min(1, (now - t0) / 900), e = 1 - Math.pow(1 - p, 3); el.textContent = Math.round(n * e).toLocaleString(); if (p < 1) requestAnimationFrame(tick); })(t0);
  });
})();
