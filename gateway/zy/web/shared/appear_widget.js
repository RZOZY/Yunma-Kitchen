
(function initEggThemeAndTips() {__APPEAR_COOKIE_JS__  function syncThemeButtons(mode) {
    document.querySelectorAll('[data-theme-set]').forEach(function(btn) {
      btn.setAttribute('aria-pressed', btn.getAttribute('data-theme-set') === mode ? 'true' : 'false');
    });
  }
  function syncAccentButtons(accent) {
    document.querySelectorAll('[data-accent-set]').forEach(function(btn) {
      btn.setAttribute('aria-pressed', btn.getAttribute('data-accent-set') === accent ? 'true' : 'false');
    });
  }
  function currentMode() { return document.documentElement.dataset.themeMode === 'dark' ? 'dark' : 'light'; }
  function currentAccent() {
    var a = document.documentElement.dataset.fcAccent;
    return VALID_ACCENTS.indexOf(a) >= 0 ? a : 'mint';
  }
  function storeLocal(key, value) {
    try { if (localStorage.getItem(key) !== value) localStorage.setItem(key, value); } catch (e) {}
  }
  /* The cookie is written before localStorage: other tabs re-read it on the storage event */
  window.setEggTheme = function(mode) {
    var clean = (mode === 'dark') ? 'dark' : 'light';
    document.documentElement.dataset.themeMode = clean;
    writeAppearCookie(clean, currentAccent());
    storeLocal('egg_theme', clean);
    syncThemeButtons(clean);
  };
  window.setEggAccent = function(accent) {
    var clean = (VALID_ACCENTS.indexOf(accent) >= 0) ? accent : 'mint';
    document.documentElement.dataset.fcAccent = clean;
    writeAppearCookie(currentMode(), clean);
    storeLocal('zy_fc_accent', clean);
    syncAccentButtons(clean);
  };
  /* Align this tab with a choice made in another tab or on a sibling subdomain */
  function syncAppear() {
    var look = readAppearCookie() || readStoredAppear();
    if (look) {
      var root = document.documentElement;
      if (root.dataset.themeMode !== look.mode) root.dataset.themeMode = look.mode;
      if (root.dataset.fcAccent !== look.accent) root.dataset.fcAccent = look.accent;
      storeLocal('egg_theme', look.mode);
      storeLocal('zy_fc_accent', look.accent);
    }
    syncThemeButtons(currentMode());
    syncAccentButtons(currentAccent());
  }
  syncAppear();
  window.addEventListener('focus', syncAppear);
  window.addEventListener('pageshow', syncAppear);
  window.addEventListener('storage', function(e) {
    if (!e.key || e.key === 'egg_theme' || e.key === 'zy_fc_accent') syncAppear();
  });
  document.addEventListener('visibilitychange', function() {
    if (document.visibilityState === 'visible') syncAppear();
  });
  document.addEventListener('click', function(e) {
    var btn = e.target && e.target.closest ? e.target.closest('[data-theme-set]') : null;
    if (btn) { window.setEggTheme(btn.getAttribute('data-theme-set')); return; }
    var ab = e.target && e.target.closest ? e.target.closest('[data-accent-set]') : null;
    if (ab) window.setEggAccent(ab.getAttribute('data-accent-set'));
  });

  var box = document.getElementById('zyTipBox');
  if (!box) return;
  var activeTip = null;
  function showTip(el) {
    var text = el.getAttribute('data-tip');
    if (!text) return;
    activeTip = el;
    box.textContent = text;
    box.style.left = '0px';
    box.style.top = '0px';
    box.classList.add('show');
    var r = el.getBoundingClientRect();
    var bw = box.offsetWidth, bh = box.offsetHeight, pad = 10;
    var top = (r.top < bh + 20) ? (r.bottom + 8) : (r.top - bh - 8);
    if (top + bh > window.innerHeight - pad) top = Math.max(pad, r.top - bh - 8);
    if (top < pad) top = pad;
    var left = r.left + (r.width / 2) - (bw / 2);
    if (left < pad) left = pad;
    if (left + bw > window.innerWidth - pad) left = Math.max(pad, window.innerWidth - bw - pad);
    box.style.left = Math.round(left) + 'px';
    box.style.top = Math.round(top) + 'px';
  }
  function hideTip() {
    activeTip = null;
    box.classList.remove('show');
    box.style.left = '-9999px';
    box.style.top = '-9999px';
  }
  document.addEventListener('mouseover', function(e) {
    var t = e.target && e.target.closest ? e.target.closest('.tip[data-tip]') : null;
    if (t) showTip(t);
  });
  document.addEventListener('mouseout', function(e) {
    if (activeTip && (!e.relatedTarget || !activeTip.contains(e.relatedTarget))) hideTip();
  });
  document.addEventListener('focusin', function(e) {
    var t = e.target && e.target.closest ? e.target.closest('.tip[data-tip]') : null;
    if (t) showTip(t);
  });
  document.addEventListener('focusout', function() { if (activeTip) hideTip(); });
  window.addEventListener('scroll', hideTip, true);
})();
