// Shell behaviour: theme, sidebar, drawer, env switcher, tabs, reveal-on-scroll, tooltips, copy, lazy Lottie, ⌘K palette + AI headers.
(function () {
  const H = document.documentElement, LS = { get: k => { try { return localStorage.getItem(k); } catch (e) { return null; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch (e) {} } };
  // theme
  function themeNow() { return H.dataset.theme || (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'); }
  function applyThemeUI() { const t = themeNow(); document.querySelectorAll('.only-dark').forEach(e => e.style.display = t === 'dark' ? '' : 'none'); document.querySelectorAll('.only-light').forEach(e => e.style.display = t === 'light' ? '' : 'none'); }
  window.setTheme = function (t) { if (t === 'system') { delete H.dataset.theme; LS.set('theme', ''); } else { H.dataset.theme = t; LS.set('theme', t); } applyThemeUI(); dispatchEvent(new CustomEvent('themechange', { detail: themeNow() })); };
  window.toggleTheme = () => setTheme(themeNow() === 'dark' ? 'light' : 'dark');
  matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => { if (!H.dataset.theme) { applyThemeUI(); dispatchEvent(new CustomEvent('themechange', { detail: themeNow() })); } });
  window.cssVar = n => getComputedStyle(H).getPropertyValue(n).trim();
  // sidebar + drawer
  window.toggleSide = () => { const c = H.dataset.side === 'collapsed'; if (c) delete H.dataset.side; else H.dataset.side = 'collapsed'; LS.set('side', c ? '' : 'collapsed'); dispatchEvent(new Event('resize')); };
  window.openDrawer = () => H.dataset.drawer = 'open'; window.closeDrawer = () => delete H.dataset.drawer;
  // detail drawer: htmx swaps a partial into #drawer, then any page calls showDrawer()
  window.showDrawer = () => { H.dataset.drawerOpen = '1'; };
  window.closeDetail = () => { delete H.dataset.drawerOpen; };
  document.body.addEventListener('htmx:afterSwap', e => { if (e.target && e.target.id === 'drawer') showDrawer(); });
  // env switcher keeps the current page, swaps ?env=
  window.setEnv = v => { const u = new URL(location.href); u.searchParams.set('env', v); location.href = u.toString(); };
  // tabs: <div class="tabs" data-tabs="id"><button data-tab="a" class="on">…  + .tabpanel[data-tab=a]
  document.addEventListener('click', e => {
    const b = e.target.closest('.tabs button[data-tab]'); if (!b) return;
    const wrap = b.closest('[data-tabs]') || document; const name = b.dataset.tab;
    b.parentElement.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
    (wrap === document ? document : wrap.parentElement).querySelectorAll('.tabpanel').forEach(p => p.classList.toggle('on', p.dataset.tab === name));
  });
  // reveal on scroll
  const io = 'IntersectionObserver' in window ? new IntersectionObserver(es => es.forEach(x => { if (x.isIntersecting) { x.target.classList.add('in'); io.unobserve(x.target); } }), { rootMargin: '0px 0px -8% 0px' }) : null;
  function reveal(root) { (root || document).querySelectorAll('.reveal:not(.in)').forEach(el => io ? io.observe(el) : el.classList.add('in')); }
  // count-up for [data-n]
  function counters(root) { (root || document).querySelectorAll('[data-n]:not([data-done])').forEach(el => { el.dataset.done = 1; const n = +el.dataset.n || 0, t0 = performance.now(), d = 900; if (matchMedia('(prefers-reduced-motion: reduce)').matches) { el.textContent = n.toLocaleString(); return; } (function f(t) { const p = Math.min(1, (t - t0) / d), e = 1 - Math.pow(1 - p, 3); el.textContent = Math.round(n * e).toLocaleString(); if (p < 1) requestAnimationFrame(f); })(t0); }); }
  // copy
  window.copy = function (id, btn) { navigator.clipboard.writeText(document.getElementById(id).textContent); if (!btn) return; const o = btn.innerHTML; btn.textContent = 'copied'; setTimeout(() => btn.innerHTML = o, 1500); };
  // lottie: <div class="lottie" data-lottie="/static/lottie/x.json" data-loop="1"> lazy-loaded, reduced motion → first frame
  let lottieLoading;
  function lotties(root) {
    const els = (root || document).querySelectorAll('.lottie[data-lottie]:not([data-done])'); if (!els.length) return;
    const start = () => els.forEach(el => { el.dataset.done = 1; const a = lottie.loadAnimation({ container: el, renderer: 'svg', loop: el.dataset.loop !== '0', autoplay: !matchMedia('(prefers-reduced-motion: reduce)').matches, path: el.dataset.lottie }); a.addEventListener('DOMLoaded', () => { el.querySelector('.fallback')?.remove(); }); a.addEventListener('data_failed', () => { el.dataset.failed = 1; }); });
    if (window.lottie) return start();
    if (!lottieLoading) { lottieLoading = new Promise(r => { const s = document.createElement('script'); s.src = '/static/vendor/lottie_light.min.js'; s.onload = r; s.onerror = r; document.head.appendChild(s); }); }
    lottieLoading.then(() => window.lottie && start());
  }
  // ⌘K palette + BYO AI key headers
  function aiHeaders() { const h = {}; const m = { key: 'X-AI-Key', provider: 'X-AI-Provider', model: 'X-AI-Model', base: 'X-AI-Base-URL' }; for (const k in m) { const v = sessionStorage.getItem('ai_' + k); if (v) h[m[k]] = v; } return h; }
  window.aiHeaders = aiHeaders;
  document.body.addEventListener('htmx:configRequest', e => { Object.assign(e.detail.headers, aiHeaders()); });
  const K = document.getElementById('k'), KQ = document.getElementById('kq'), KR = document.getElementById('kr');
  window.openK = () => { K.showModal(); KQ.focus(); };
  document.addEventListener('keydown', e => { if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); K.open ? K.close() : openK(); } if (e.key === 'Escape') { if (H.dataset.drawerOpen) closeDetail(); else if (H.dataset.drawer) closeDrawer(); } });
  const env = () => (typeof ENV !== 'undefined' ? ENV : '1');
  function items(d) { return (d.matches || []).map(m => '<a class="kitem" href="' + m.href + '"><span class="muted">' + m.kind + '</span> ' + m.label + '</a>').join(''); }
  async function ask(q) { const r = await fetch('/ai/ask', { method: 'POST', headers: { 'content-type': 'application/json', ...aiHeaders() }, body: JSON.stringify({ q, env: env(), page: (document.body.dataset.page || '') }) }); const d = await r.json(); let h = '';
    if (d.mode === 'ai') { h += '<div class="ai"><b>AI</b> ' + d.answer.replace(/</g, '&lt;') + '<div class="muted small">read-only tool ' + d.tool + ' ' + JSON.stringify(d.args) + ' · ' + d.usage.model + ' · ' + d.usage.input + ' in / ' + d.usage.output + ' out</div></div>'; }
    if (d.error) h += '<div class="muted small">' + d.error + '</div>'; KR.innerHTML = (h + items(d)) || '<span class="muted">no matches</span>'; }
  let t; KQ && KQ.addEventListener('input', () => { clearTimeout(t); t = setTimeout(() => fetch('/ai/ask', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ q: KQ.value, env: env(), page: (document.body.dataset.page || '') }) }).then(r => r.json()).then(d => { KR.innerHTML = items(d) || '<span class="muted">no matches — press Enter to ask</span>'; }), 150); });
  KQ && KQ.addEventListener('keydown', e => { if (e.key === 'Enter') { KR.innerHTML = '<span class="muted">asking…</span>'; ask(KQ.value); } });
  // boot
  // intro splash: plays /static/lottie/intro.json once on first load or hard refresh (decided in <head> so there is no flash). Navy outline layers are recoloured to the theme before load.
  function intro() {
    const box = document.getElementById('intro'), el = document.getElementById('intro-l'); if (!box || !H.dataset.intro) return;
    const done = () => { if (box.classList.contains('out')) return; box.classList.add('out'); try { sessionStorage.setItem('intro', '1'); } catch (e) {} setTimeout(() => { delete H.dataset.intro; box.remove(); }, 400); };
    const fail = setTimeout(done, 4000);
    const swap = { '0e1117': themeNow() === 'light' ? cssVar('--text') : cssVar('--bg'), '151922': cssVar('--surface') }; // dark: #0E1117/#151922, light: #14171F/#FFFFFF (spec)
    const hex = c => '#' + c.slice(0, 3).map(x => Math.round(x * 255).toString(16).padStart(2, '0')).join('');
    const rgb = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255);
    const recolor = o => { if (Array.isArray(o)) o.forEach(recolor); else if (o && typeof o === 'object') { if ((o.ty === 'fl' || o.ty === 'st') && o.c && Array.isArray(o.c.k) && typeof o.c.k[0] === 'number') { const h = hex(o.c.k).slice(1); if (swap[h]) o.c.k = [...rgb(swap[h]), o.c.k[3] ?? 1]; } Object.values(o).forEach(recolor); } };
    const load = () => new Promise(r => { if (window.lottie) return r(); const s = document.createElement('script'); s.src = '/static/vendor/lottie_light.min.js'; s.onload = r; s.onerror = r; document.head.appendChild(s); });
    Promise.all([fetch('/static/lottie/intro.json').then(r => r.json()), load()]).then(([data]) => {
      if (!window.lottie) return done(); recolor(data.layers); recolor(data.assets || []);
      const a = lottie.loadAnimation({ container: el, renderer: 'svg', loop: false, autoplay: true, animationData: data });
      a.addEventListener('complete', () => { clearTimeout(fail); done(); }); a.addEventListener('data_failed', done);
    }).catch(done);
    box.addEventListener('click', done);
  }
  // stamp the layout width onto <html> so scripts/overflow.py can assert no page scrolls sideways
  function ovf() {
    const d = document.documentElement; d.dataset.ovf = d.scrollWidth + '|' + d.clientWidth;
    if (d.scrollWidth <= d.clientWidth + 1) { delete d.dataset.ovfWho; return; }
    // name the widest element that sticks out, so the fix lands on the cause
    let worst = null, worstRight = d.clientWidth + 1;
    document.querySelectorAll('body *').forEach(el => {
      const r = el.getBoundingClientRect();
      if (r.width && r.right > worstRight) { worstRight = r.right; worst = el; }
    });
    d.dataset.ovfWho = worst ? (worst.tagName.toLowerCase() + '.' + (worst.className || '').toString().split(' ').slice(0, 3).join('.')
      + ' w=' + Math.round(worst.getBoundingClientRect().width) + ' right=' + Math.round(worstRight)) : '?';
  }
  addEventListener('resize', ovf); addEventListener('load', ovf);

  function boot(root) { reveal(root); counters(root); lotties(root); }
  applyThemeUI();
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => boot()); else boot(); intro(); ovf();
  document.body.addEventListener('htmx:afterSwap', e => boot(e.target));
  window.steroidUI = { boot, themeNow };
})();
