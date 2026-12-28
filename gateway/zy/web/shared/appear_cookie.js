
  var VALID_ACCENTS = ['mint', 'ocean', 'indigo', 'emerald', 'amber', 'sakura'];
  /* Bare public suffixes: second-level registries under a ccTLD, then shared multi-tenant platforms */
  var CC_SUFFIX_RE = /^(?:co|com|net|org|gov|govt|edu|ac|mil|go|or|ne|gr|ad|ed|lg|nic|nom|sch|school|id|biz|info|gob|gouv|gv|re|asso|presse|tm|ltd|plc|me|nhs|police|mod|gen|ind|firm|web|store|arts|rec|pp|msk|spb|asn|csiro|conf|oz|cri|geek|iwi|kiwi|maori|health|parliament|act|nsw|nt|qld|sa|tas|vic|wa|int|pro|ngo|soc|med|law|eng|agr|art|bio|blog|coop|eco|emp|esp|etc|eti|far|fot|fst|g12|ggf|imb|inf|jor|jus|leg|lel|mat|mus|not|ntr|odo|ppg|psc|psi|qsl|radio|slg|srv|taxi|teo|tmp|trd|tur|vet|vlog|wiki|zlg|bj|sh|tj|cq|he|sx|nm|ln|jl|hl|js|zj|ah|fj|jx|sd|ha|hb|hn|gd|gx|hi|sc|gz|yn|xz|sn|gs|qh|nx|xj|tw|hk|mo)\.[a-z]{2}$/;
  var PLATFORM_SUFFIXES = ['github.io', 'gitlab.io', 'pages.dev', 'workers.dev', 'netlify.app', 'vercel.app', 'herokuapp.com', 'appspot.com', 'cloudfront.net', 'azurewebsites.net', 'onrender.com', 'fly.dev', 'railway.app', 'eu.org', 'uk.com', 'us.com', 'de.com', 'eu.com', 'blogspot.com', 'firebaseapp.com', 'web.app', 's3.amazonaws.com'];
  /* '' = host-only cookie: localhost, IPv4, IPv6 and single-label hosts, or a bare public suffix.
     Otherwise the portal host itself, so the admin. / www. siblings share it and nothing wider does. */
  function appearCookieDomain(hostname) {
    var h = String(hostname || '').toLowerCase().replace(/\.+$/, '');
    if (!h || h === 'localhost' || /^\d+(?:\.\d+){3}$/.test(h) || h.indexOf(':') >= 0 || h.indexOf('.') < 0) return '';
    var cand = h.replace(/^(?:admin|www)\./, '');
    if (cand.indexOf('.') < 0 || CC_SUFFIX_RE.test(cand) || PLATFORM_SUFFIXES.indexOf(cand) >= 0) return '';
    return '.' + cand;
  }
  function readAppearCookie() {
    try {
      var parts = document.cookie.split(';');
      for (var i = 0; i < parts.length; i++) {
        var item = parts[i].trim();
        if (item.indexOf('zy_appear=') !== 0) continue;
        var v = item.slice(10).split('.');
        if (v.length === 2 && (v[0] === 'light' || v[0] === 'dark') && VALID_ACCENTS.indexOf(v[1]) >= 0) return { mode: v[0], accent: v[1] };
      }
    } catch (e) {}
    return null;
  }
  function writeAppearCookie(mode, accent) {
    try {
      var base = 'zy_appear=' + mode + '.' + accent + '; Path=/; Max-Age=31536000; SameSite=Lax'
        + (location.protocol === 'https:' ? '; Secure' : '');
      var domain = appearCookieDomain(location.hostname);
      document.cookie = base + (domain ? '; Domain=' + domain : '');
      var cur = domain ? readAppearCookie() : null;
      if (domain && (!cur || cur.mode !== mode || cur.accent !== accent)) document.cookie = base;
    } catch (e) {}
  }
  /* null when this origin has never stored a valid preference */
  function readStoredAppear() {
    try {
      var m = localStorage.getItem('egg_theme'), a = localStorage.getItem('zy_fc_accent');
      var okMode = m === 'light' || m === 'dark', okAccent = VALID_ACCENTS.indexOf(a) >= 0;
      if (okMode || okAccent) return { mode: okMode ? m : 'light', accent: okAccent ? a : 'mint' };
    } catch (e) {}
    return null;
  }
