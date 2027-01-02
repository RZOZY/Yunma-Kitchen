/* ==================== Admin 2FA, Passkey & Step-up ==================== */
let STEPUP_UNTIL = 0;
let ADMIN_AUTH = null;
/* 每次打开弹窗生成唯一等待对象；异步回调须核对仍属本轮，才能改动弹窗或结束等待 */
let _stepUpPending = null;

function zyB64uToBuf(str) {
  let s = String(str || '').replace(/-/g, '+').replace(/_/g, '/');
  while (s.length % 4) s += '=';
  const bin = atob(s);
  const u = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
  return u;
}
function zyBufToB64u(buf) {
  if (!buf) return null;
  const u = new Uint8Array(buf);
  let s = '';
  for (let i = 0; i < u.length; i++) s += String.fromCharCode(u[i]);
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
function zyPkOptions(o) {
  o = o || {};
  return o.publicKey || (o.options && (o.options.publicKey || o.options)) || o;
}
function zyAssertionJson(cred) {
  return {
    id: cred.id, rawId: zyBufToB64u(cred.rawId), type: cred.type,
    response: {
      authenticatorData: zyBufToB64u(cred.response.authenticatorData),
      clientDataJSON: zyBufToB64u(cred.response.clientDataJSON),
      signature: zyBufToB64u(cred.response.signature),
      userHandle: zyBufToB64u(cred.response.userHandle),
    },
  };
}
async function zyRawPost(url, body, _csrfRetried = false) {
  const headers = { 'Content-Type': 'application/json' };
  const tok = readCsrfCookie() || CSRF;
  if (tok) headers['X-CSRF-Token'] = tok;
  const r = await fetch(url, { method: 'POST', headers, credentials: 'same-origin', body: JSON.stringify(body || {}) });
  await guardPublicStealth404(url, r.status);
  const j = await r.json().catch(() => ({}));
  if (isAdminLockedResponse(r.status, j)) {
    handleAdminLocked({ manual: false });
    throw admLockedError(j);
  }
  if (!_csrfRetried && isCsrfFailure(r.status, j)) {
    await initCsrf();
    if (ADM_LOCKED) throw admLockedError();
    return zyRawPost(url, body, true);
  }
  /* 主动锁定的回包由 lockAdminSession 自行收敛，以保留其门户回跳地址 */
  if (r.ok && j && j.admin_locked === true && url !== '/__zy/admin/auth/lock') {
    settleAdminLockedOk(j);
    return j;
  }
  if (!r.ok || j.success === false) throw admHttpError(j.message || j.detail || (j.error && (j.error.message || j.error)), r.status, j);
  return j;
}
function zyTs(ts) {
  let t = Number(ts || 0);
  if (!t) return '从未';
  if (t < 1e12) t *= 1000;
  const d = new Date(t);
  const p2 = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())} ${p2(d.getHours())}:${p2(d.getMinutes())}`;
}
function stepUpActive() { return STEPUP_UNTIL > Date.now() / 1000 + 5; }
/* allowReset 仅用于采纳后端配置：后端明确给出 0 或已过期时归零，其余调用只延长不缩短 */
function noteStepUpUntil(v, allowReset = false) {
  let t = Number(v || 0);
  if (t > 1e12) t = t / 1000;
  if (allowReset && !(t > Date.now() / 1000)) { STEPUP_UNTIL = 0; return; }
  if (t > STEPUP_UNTIL) STEPUP_UNTIL = t;
}

/* ---------- Step-up modal ---------- */
function setStepUpMsg(text, cls) {
  const el = document.getElementById('stepUpMsg');
  if (el) { el.textContent = text || ''; el.className = 'su-msg' + (cls ? ' ' + cls : ''); }
}
/* 是否存在独立于父域的管理子域；主域同源、单主域与本地回环均无法使用旧管理域密钥 */
function hasDedicatedAdminHost(cfg) {
  if (isAdmPublicSameOrigin()) return false;
  const norm = v => String(v || '').trim().toLowerCase()
    .replace(/^\[([^\]]*)\](?::\d+)?$/, '$1').replace(/^([^:]*):\d+$/, '$1').replace(/\.+$/, '');
  const admin = norm(cfg && cfg.admin_host);
  const parent = norm(cfg && cfg.parent_rp_id);
  return Boolean(admin && parent) && admin !== parent
    && ![admin, parent, norm(window.location.hostname)].some(isAdmLoopback);
}
function applyStepUpMethods(methods) {
  const list = Array.isArray(methods) ? methods : ['totp', 'passkey'];
  const hasTotp = list.includes('totp');
  const hasPk = list.includes('passkey') && Boolean(window.PublicKeyCredential);
  document.getElementById('stepUpTotpBox').classList.toggle('hidden', !hasTotp);
  document.getElementById('stepUpPkBtn').classList.toggle('hidden', !hasPk);
  /* 仅当存在独立管理域，且同时持有父域与旧管理域密钥时，才展示旧管理域回退入口 */
  const showLegacy = hasDedicatedAdminHost(ADMIN_AUTH) && Boolean(hasPk && ADMIN_AUTH.has_parent_passkey && ADMIN_AUTH.has_legacy_passkey);
  document.getElementById('stepUpLegacyPkBtn').classList.toggle('hidden', !showLegacy);
  document.getElementById('stepUpOr').classList.toggle('hidden', !(hasTotp && hasPk));
  const noMethodMsg = Array.isArray(methods) && methods.length === 0
    ? '当前访问域名无可用的二步验证凭据，请通过主域或本机 SSH 回环票据进入'
    : '当前浏览器不支持可用的验证方式';
  setStepUpMsg(hasTotp || hasPk ? '' : noMethodMsg, hasTotp || hasPk ? '' : 'err');
  return { hasTotp, hasPk };
}
function ensureStepUp(methods, force) {
  if (ADM_LOCKED) return Promise.resolve(false);
  if (!force && stepUpActive()) return Promise.resolve(true);
  if (_stepUpPending) {
    if (Array.isArray(methods)) {
      _stepUpPending.token = {};
      _stepUpTotpOwner = null;
      _stepUpPkOwner = null;
      ['stepUpPkBtn', 'stepUpLegacyPkBtn'].forEach(id => { const b = document.getElementById(id); if (b) b.removeAttribute('aria-busy'); });
      document.getElementById('stepUpTotpBtn').disabled = false;
      setStepUpPkDisabled(false);
      applyStepUpMethods(methods);
    }
    return _stepUpPending.promise;
  }
  const { hasTotp } = applyStepUpMethods(methods);
  document.getElementById('stepUpCode').value = '';
  document.getElementById('stepUpTotpBtn').disabled = false;
  setStepUpPkDisabled(false);
  let resolveFn;
  const promise = new Promise(res => { resolveFn = res; });
  const pending = { token: {}, promise, resolve: resolveFn };
  _stepUpPending = pending;
  openModal('modalStepUp');
  if (hasTotp) setTimeout(() => { const c = document.getElementById('stepUpCode'); if (c) c.focus(); }, 80);
  return promise;
}
function finishStepUp(ok, validUntil, expectedPending) {
  if (expectedPending && _stepUpPending !== expectedPending) return;
  if (ok) {
    ++_admAuthSeq;
    noteStepUpUntil(validUntil || (Date.now() / 1000 + 300));
    /* 同步到已缓存配置，避免下方就地重绘时被验证前的旧值归零 */
    if (ADMIN_AUTH) ADMIN_AUTH.stepup_valid_until = STEPUP_UNTIL;
  }
  closeModal('modalStepUp');
  const p = _stepUpPending;
  _stepUpPending = null;
  if (p) p.resolve(Boolean(ok));
  if (ok && ADMIN_AUTH) renderAdminAuth(ADMIN_AUTH);
}
function cancelStepUp() { finishStepUp(false); }
let _stepUpTotpOwner = null;
let _stepUpPkOwner = null;
async function submitStepUpTotp() {
  const pending = _stepUpPending;
  if (!pending) return;
  const token = pending.token;
  const stale = () => _stepUpPending !== pending || pending.token !== token;
  const code = String(document.getElementById('stepUpCode').value || '').replace(/[^0-9]/g, '');
  if (code.length !== 6) { setStepUpMsg('请输入 6 位验证码', 'err'); return; }
  if (_stepUpTotpOwner === token) return;
  _stepUpTotpOwner = token;
  const btn = document.getElementById('stepUpTotpBtn');
  btn.disabled = true;
  setStepUpMsg('验证中...');
  try {
    const j = await zyRawPost('/__zy/admin/auth/stepup/totp', { code });
    if (stale()) return;
    setStepUpMsg('验证通过', 'ok');
    finishStepUp(true, j.stepup_valid_until || j.valid_until, pending);
  } catch (e) {
    if (stale()) return;
    setStepUpMsg(e.message || '验证码错误或已过期', 'err');
    document.getElementById('stepUpCode').value = '';
  } finally {
    if (_stepUpTotpOwner === token) _stepUpTotpOwner = null;
    if (!stale()) btn.disabled = false;
  }
}
/* 两个 Passkey 入口共用同一次验证流程，须同时禁用与恢复 */
function setStepUpPkDisabled(off) {
  ['stepUpPkBtn', 'stepUpLegacyPkBtn'].forEach(id => { const b = document.getElementById(id); if (b) b.disabled = off; });
}
async function stepUpPasskey(rpScope, btnEl) {
  const pending = _stepUpPending;
  if (!pending) return;
  const token = pending.token;
  const stale = () => _stepUpPending !== pending || pending.token !== token;
  if (!window.PublicKeyCredential || !navigator.credentials) { setStepUpMsg('当前浏览器不支持 Passkey', 'err'); return; }
  if (_stepUpPkOwner === token) return;
  _stepUpPkOwner = token;
  setStepUpPkDisabled(true);
  if (btnEl) btnEl.setAttribute('aria-busy', 'true');
  setStepUpMsg('请使用设备指纹完成验证...');
  try {
    const optBody = rpScope === 'admin_host' && hasDedicatedAdminHost(ADMIN_AUTH) ? { rp_scope: 'admin_host' } : {};
    const res = await zyRawPost('/__zy/admin/auth/stepup/passkey/options', optBody);
    if (stale()) return;
    if (res.has_legacy_fallback === true && hasDedicatedAdminHost(ADMIN_AUTH) && !document.getElementById('stepUpPkBtn').classList.contains('hidden')) {
      document.getElementById('stepUpLegacyPkBtn').classList.remove('hidden');
    }
    const o = zyPkOptions(res);
    const publicKey = Object.assign({}, o, { challenge: zyB64uToBuf(o.challenge) });
    if (Array.isArray(o.allowCredentials)) publicKey.allowCredentials = o.allowCredentials.map(c => Object.assign({}, c, { id: zyB64uToBuf(c.id) }));
    const cred = await navigator.credentials.get({ publicKey });
    if (stale()) return;
    if (!cred) throw new Error('未获取到 Passkey 凭据');
    const payload = { credential: zyAssertionJson(cred) };
    if (res.challenge_ticket) payload.challenge_ticket = res.challenge_ticket;
    const j = await zyRawPost('/__zy/admin/auth/stepup/passkey/verify', payload);
    if (stale()) return;
    setStepUpMsg('验证通过', 'ok');
    finishStepUp(true, j.stepup_valid_until || j.valid_until, pending);
  } catch (e) {
    if (stale()) return;
    setStepUpMsg(e && e.name === 'NotAllowedError' ? '已取消 Passkey 验证或操作超时' : (e.message || 'Passkey 验证失败'), 'err');
  } finally {
    if (_stepUpPkOwner === token) {
      _stepUpPkOwner = null;
      if (btnEl) btnEl.removeAttribute('aria-busy');
    }
    if (!stale()) setStepUpPkDisabled(false);
  }
}
document.addEventListener('input', e => {
  if (!e.target) return;
  if (e.target.id === 'stepUpCode' || e.target.id === 'aasTotpCode') {
    const v = String(e.target.value || '').replace(/[^0-9]/g, '').slice(0, 6);
    if (v !== e.target.value) e.target.value = v;
    if (e.target.id === 'stepUpCode' && v.length === 6) submitStepUpTotp();
  }
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && _stepUpPending) cancelStepUp();
  if (e.key === 'Enter' && e.target && e.target.id === 'stepUpCode') { e.preventDefault(); submitStepUpTotp(); }
});

/* ---------- Admin auth config panel ---------- */
function guessDeviceName() {
  const ua = navigator.userAgent || '';
  if (/iPhone/.test(ua)) return 'iPhone';
  if (/iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return 'iPad';
  if (/Android/.test(ua)) return 'Android';
  if (/Macintosh|Mac OS X/.test(ua)) return 'Mac';
  if (/Windows/.test(ua)) return 'Windows PC';
  return '当前设备';
}
let _admAuthSeq = 0;
async function loadAdminAuthConfig() {
  if (ADM_LOCKED) return;
  const seq = ++_admAuthSeq;
  const note = document.getElementById('aasFallbackNote');
  try {
    const cfg = await api('/__zy/admin/auth/config');
    if (ADM_LOCKED || seq !== _admAuthSeq) return;
    ADMIN_AUTH = (cfg && typeof cfg === 'object') ? cfg : {};
    if (note) note.classList.add('hidden');
  } catch (e) {
    if (ADM_LOCKED || seq !== _admAuthSeq) return;
    ADMIN_AUTH = ADMIN_AUTH || {};
    if (note) note.classList.remove('hidden');
  }
  renderAdminAuth(ADMIN_AUTH);
}
/* 共享父域密钥可通用于门户提权与后台登录；归属为空或仅限管理域的旧密钥只能在后台使用 */
function isParentScopePasskey(pk, cfg) {
  const norm = v => String(v || '').trim().toLowerCase().replace(/:\d+$/, '');
  const rp = norm(pk.rp_id);
  if (!rp) return false;
  const parent = norm(cfg.parent_rp_id);
  if (parent) return rp === parent;
  /* 未下发父域时按管理域推断；本地回环只有单一主机，视为通用 */
  const host = norm(cfg.admin_host);
  return host.endsWith('.' + rp) || (rp === host && /^(localhost|127\.0\.0\.1)$/.test(rp));
}
const PK_ATTACHMENT_LABELS = { platform: '设备指纹', 'cross-platform': '外部密钥' };
function pkBadgesHtml(pk, cfg) {
  const kind = PK_ATTACHMENT_LABELS[pk.attachment];
  const legacy = '旧管理域专属' + (pk.rp_id ? ` · ${pk.rp_id}` : '');
  return (kind ? `<span class="badge b-dim">${kind}</span>` : '')
    + (isParentScopePasskey(pk, cfg)
      ? `<span class="badge b-ok" title="${escAttr(pk.rp_id)}">父域通用</span>`
      : `<span class="badge b-warn" title="${escAttr(legacy)}">${escAttr(legacy)}</span>`);
}
let _admBoundCfg = null;
function renderAdminAuth(cfg) {
  cfg = cfg || {};
  syncAdmSameOriginPortal(cfg);
  /* 二次验证后会用旧配置就地重绘，同一份配置只采纳一次绑定态；读取失败的空配置不含该字段，保持现状 */
  if (cfg !== _admBoundCfg && 'admin_discord_id' in cfg) {
    _admBoundCfg = cfg;
    syncAdmDiscordBound(Boolean(cfg.admin_discord_id));
  }
  if ('stepup_valid_until' in cfg) noteStepUpUntil(cfg.stepup_valid_until, true);
  const badges = [];
  const twoFa = Boolean(cfg.two_fa_active || cfg.totp_enabled || (cfg.passkeys || []).length);
  badges.push(twoFa ? '<span class="badge b-ok">2FA 已开启</span>' : '<span class="badge b-warn">未开启 2FA</span>');
  if (cfg.admin_host) badges.push(`<span class="badge b-dim mono">${escAttr(cfg.admin_host)}</span>`);
  if (stepUpActive()) badges.push(`<span class="badge b-info tnum">高危验证剩余 ${Math.max(1, Math.ceil((STEPUP_UNTIL - Date.now() / 1000) / 60))} 分钟</span>`);
  const bEl = document.getElementById('aasBadges');
  if (bEl) bEl.innerHTML = badges.join('');

  const pwNote = document.getElementById('aasPwNote');
  if (pwNote) {
    pwNote.textContent = stepUpActive()
      ? '高危验证有效期内，可直接修改密码（仍建议填写当前密码）。'
      : (cfg.has_custom_password ? '修改密码属于高危操作，提交时可能需要完成二次验证。' : '当前使用部署时的初始密码，建议尽快设置自定义密码。');
  }

  const rawAdminUname = String(cfg.admin_discord_username || cfg.admin_username || '');
  /* 用户名字段若含 15-22 位数字 ID，则视为空，避免泄露 */
  const adminUname = /\d{15,22}/.test(rawAdminUname) ? '' : rawAdminUname;
  const adminHandle = adminUname ? (adminUname.startsWith('@') ? adminUname : '@' + adminUname) : '';
  const dEl = document.getElementById('aasDiscordStatus');
  if (dEl) {
    dEl.innerHTML = cfg.admin_discord_id
      ? `<span class="badge b-ok">已绑定</span> <b>${escAttr(adminHandle || '已绑定成员')}</b>`
      : '<span class="badge b-dim">未绑定</span> 绑定后可在登录页使用本人 Discord 一键验证进入后台。';
  }
  const dIn = document.getElementById('aasDiscordId');
  /* 禁止回填 18 位原始 admin_discord_id，仅展示 @username */
  if (dIn && document.activeElement !== dIn) {
    dIn.value = '';
    dIn.placeholder = adminHandle ? `已绑定 ${adminHandle}（留空保持，输入新 @username 修改）` : '输入 @username（兼容 Discord 数字 ID）';
  }
  const unb = document.getElementById('aasDiscordUnbindBtn');
  if (unb) unb.disabled = !cfg.admin_discord_id;

  const tBadge = document.getElementById('aasTotpBadge');
  if (tBadge) { tBadge.className = 'badge ' + (cfg.totp_enabled ? 'b-ok' : 'b-dim'); tBadge.textContent = cfg.totp_enabled ? '已启用' : '未启用'; }
  const tDis = document.getElementById('aasTotpDisableBtn');
  if (tDis) tDis.classList.toggle('hidden', !cfg.totp_enabled);

  const list = document.getElementById('aasPkList');
  const pks = Array.isArray(cfg.passkeys) ? cfg.passkeys : [];
  if (list) {
    list.innerHTML = pks.length ? pks.map(pk => `<div class="aas-pk-row">
        <div class="aas-pk-main">
          <div class="aas-pk-title-row">
            <span class="aas-pk-name" title="${escAttr(pk.name || pk.id)}">${escAttr(pk.name || '未命名 Passkey')}</span>
            <span class="aas-pk-badges">${pkBadgesHtml(pk, cfg)}</span>
          </div>
          <span class="aas-pk-meta">添加于 ${zyTs(pk.created_at)} · 最近使用 ${zyTs(pk.last_used_at)}</span>
        </div>
        <button class="btn btn-red btn-sm" type="button" data-pk-delete="${escAttr(pk.id)}">删除</button>
      </div>`).join('') : '<div class="aas-note">暂无已注册的 Passkey，添加后可在登录页使用设备指纹一键进入。</div>';
  }
  const nameIn = document.getElementById('aasPkName');
  if (nameIn && !nameIn.value) nameIn.value = guessDeviceName();
  const ver = document.getElementById('aasSessVer');
  if (ver) ver.textContent = cfg.trusted_sessions_ver != null ? String(cfg.trusted_sessions_ver) : '--';
  renderAdminDevices(cfg);
}

/* ---------- 信任设备与管理会话 ---------- */
/* 注销请求在途标记；期间二次验证会触发整页重绘，按钮禁用态须由此推导，不能只改单个节点 */
let _admDeviceBusy = false;
function admDeviceList(cfg) {
  return cfg && Array.isArray(cfg.devices) ? cfg.devices.filter(d => d && typeof d === 'object') : [];
}
function syncAdminDeviceButtons(cfg) {
  const devices = admDeviceList(cfg);
  document.querySelectorAll('#aasDeviceList [data-device-revoke]').forEach(b => { b.disabled = _admDeviceBusy; });
  const others = document.getElementById('aasRevokeOthersBtn');
  if (others) others.disabled = _admDeviceBusy || devices.filter(d => !d.is_current).length === 0;
  const all = document.getElementById('aasRevokeAllBtn');
  if (all) all.disabled = _admDeviceBusy;
}
function adminDeviceRowHtml(d) {
  const label = escAttr(d.device_label || '已授权设备');
  const act = d.is_current ? '锁定本机' : '移除';
  return `<div class="aas-device-row">
        <div class="aas-device-main">
          <div class="aas-device-title-row">
            <span class="aas-device-name" title="${label}">${label}</span>
            <span class="aas-device-badges">${d.is_current ? '<span class="badge b-primary">当前设备</span>' : ''}${d.trusted ? '<span class="badge b-ok">已信任 30 天</span>' : '<span class="badge b-dim">当前会话</span>'}</span>
          </div>
          <span class="aas-device-meta">IP ${escAttr(d.ip_masked || '--')} · <span class="aas-device-time">最近活跃 ${zyTs(d.last_active_at)}</span> · <span class="aas-device-time">有效至 ${zyTs(d.expires_at)}</span></span>
        </div>
        <button class="btn ${d.is_current ? 'btn-ghost' : 'btn-red'} btn-sm" type="button" data-device-revoke="${escAttr(d.device_id)}"${d.is_current ? ' data-device-current="1"' : ''} aria-label="${act} ${label}">${act}</button>
      </div>`;
}
function renderAdminDevices(cfg) {
  const list = document.getElementById('aasDeviceList');
  if (list) {
    const devices = admDeviceList(cfg);
    const emptyText = Array.isArray(cfg.devices) ? '暂无有效的管理会话' : '设备列表暂不可用，请稍后刷新';
    list.innerHTML = devices.length ? devices.map(adminDeviceRowHtml).join('') : `<div class="aas-note">${emptyText}</div>`;
  }
  syncAdminDeviceButtons(cfg);
}
async function postAdminDeviceRevoke(body, okMsg, btnEl) {
  if (_admDeviceBusy || ADM_LOCKED) return;
  _admDeviceBusy = true;
  if (btnEl) btnEl.setAttribute('aria-busy', 'true');
  syncAdminDeviceButtons(ADMIN_AUTH);
  try {
    const j = await api('/__zy/admin/auth/devices/revoke', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    });
    /* 本机一并失权时 api() 已负责退出后台 */
    if (ADM_LOCKED) return;
    if (ADMIN_AUTH && j && Array.isArray(j.devices)) {
      ++_admAuthSeq;
      ADMIN_AUTH.devices = j.devices;
      renderAdminAuth(ADMIN_AUTH);
    } else {
      loadAdminAuthConfig();
    }
    toast(okMsg);
  } catch (e) {
    if (ADM_LOCKED) return;
    toast(e.message || '注销失败，请重试');
    /* 目标设备可能已自行失效，重新读取以免列表停留在旧状态 */
    if (e.status === 404) loadAdminAuthConfig();
  } finally {
    /* 已锁定时保持禁用，等待页面跳转 */
    if (!ADM_LOCKED) {
      _admDeviceBusy = false;
      if (btnEl) btnEl.removeAttribute('aria-busy');
      syncAdminDeviceButtons(ADMIN_AUTH);
    }
  }
}
async function revokeAdminDevice(deviceId, isCurrent, btnEl) {
  if (!deviceId || _admDeviceBusy) return;
  const target = admDeviceList(ADMIN_AUTH).find(d => d.device_id === deviceId);
  const label = (target && target.device_label) || '已授权设备';
  if (!confirm(isCurrent
    ? '确认锁定本机？将立即退出后台并取消本机信任，再次进入需重新验证。'
    : `确认移除设备「${label}」？该设备将立即退出后台，再次进入需重新验证。`)) return;
  await postAdminDeviceRevoke({ mode: 'single', device_id: deviceId }, '已移除该设备', btnEl);
}
async function revokeAdminDevicesMode(mode, btnEl) {
  if ((mode !== 'others' && mode !== 'all') || _admDeviceBusy) return;
  if (!confirm(mode === 'all'
    ? '确认注销全部设备（含本机）？所有设备将立即退出后台，再次进入需重新验证。'
    : '确认注销其他设备？除本机外的所有设备将立即退出后台，再次进入需重新验证。')) return;
  await postAdminDeviceRevoke({ mode }, mode === 'all' ? '已注销全部设备' : '已注销其他设备', btnEl);
}

async function changeAdminPassword() {
  const cur = document.getElementById('aasCurPw').value;
  const n1 = document.getElementById('aasNewPw').value;
  const n2 = document.getElementById('aasNewPw2').value;
  if (!n1 || n1.length < 10) { toast('新密码至少 10 位'); return; }
  if (n1 !== n2) { toast('两次输入的新密码不一致'); return; }
  if (!cur && !stepUpActive()) { toast('请输入当前密码'); return; }
  const btn = document.getElementById('aasPwBtn');
  btn.disabled = true;
  try {
    await api('/__zy/admin/auth/password', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ current_password: cur, new_password: n1 })
    });
    ['aasCurPw', 'aasNewPw', 'aasNewPw2'].forEach(id => { document.getElementById(id).value = ''; });
    toast('管理员密码已更新');
    loadAdminAuthConfig();
  } catch (e) { toast(e.message); }
  finally { btn.disabled = false; }
}
async function startAdminDiscordBind() {
  try {
    if (!ADMIN_AUTH) await loadAdminAuthConfig();
    if (ADM_LOCKED) return;
    const cfg = ADMIN_AUTH || {};
    if (cfg.two_fa_active && !stepUpActive()) {
      const methods = [];
      if (cfg.totp_enabled) methods.push('totp');
      if (Boolean(cfg.has_parent_passkey || (hasDedicatedAdminHost(cfg) && cfg.has_legacy_passkey))) methods.push('passkey');
      const ok = await ensureStepUp(methods);
      if (!ok) return;
    }
    window.location.href = '/auth/discord/admin-bind';
  } catch (e) { toast(e.message || '二次验证已取消'); }
}
async function postAdminDiscord(id, okMsg) {
  try {
    await api('/__zy/admin/auth/discord', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ admin_discord_id: id })
    });
    if (ADM_LOCKED) return;
    toast(okMsg);
    loadAdminAuthConfig();
  } catch (e) { toast(e.message); }
}
function saveAdminDiscord() {
  const id = String(document.getElementById('aasDiscordId').value || '').trim();
  document.getElementById('aasDiscordId').value = '';
  if (!id) { toast('请输入要绑定的目标成员（@username 或 Discord 数字 ID）'); return; }
  postAdminDiscord(id, '管理员 Discord 绑定已保存');
}
function unbindAdminDiscord() {
  if (!confirm('确认解绑管理员 Discord？解绑后将无法使用 Discord 通道登录后台。')) return;
  postAdminDiscord('', '已解绑管理员 Discord');
}

let ADMIN_TOTP_SECRET = '';
/* 仅接受纯 SVG 二维码：DOM 解析后按标签与属性白名单严格校验，任一不符即整体拒绝 */
const TOTP_QR_TAGS = new Set(['svg', 'rect', 'path', 'g']);
const TOTP_QR_ATTRS = new Set(['viewbox', 'xmlns', 'shape-rendering', 'width', 'height', 'fill', 'd', 'x', 'y']);
function isSafeTotpQrDoc(doc) {
  if (doc.querySelector('parsererror') || doc.documentElement.nodeName.toLowerCase() !== 'svg') return false;
  const all = [doc.documentElement, ...doc.querySelectorAll('*')];
  for (const el of all) {
    if (!TOTP_QR_TAGS.has(el.nodeName.toLowerCase())) return false;
    for (const attr of el.attributes) {
      if (!TOTP_QR_ATTRS.has(attr.name.toLowerCase()) || attr.value.toLowerCase().includes('javascript:')) return false;
    }
  }
  return true;
}
function renderSafeTotpQr(container, rawSvg) {
  container.innerHTML = '';
  if (typeof rawSvg !== 'string' || !rawSvg) {
    container.innerHTML = '<span class="aas-note">未返回二维码</span>';
    return;
  }
  const doc = new DOMParser().parseFromString(rawSvg, 'image/svg+xml');
  if (!isSafeTotpQrDoc(doc)) {
    container.innerHTML = '<span class="aas-note">未返回二维码</span>';
    return;
  }
  container.appendChild(document.importNode(doc.documentElement, true));
}
async function setupAdminTotp() {
  const btn = document.getElementById('aasTotpSetupBtn');
  btn.disabled = true;
  try {
    const j = await api('/__zy/admin/auth/totp/setup', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    ADMIN_TOTP_SECRET = j.secret || '';
    renderSafeTotpQr(document.getElementById('aasTotpQr'), j.qr_svg);
    document.getElementById('aasTotpSecret').textContent = ADMIN_TOTP_SECRET || '--';
    const link = document.getElementById('aasTotpUri');
    const otpUri = typeof j.otpauth_uri === 'string' && j.otpauth_uri.startsWith('otpauth://') ? j.otpauth_uri : '';
    link.href = otpUri || '#';
    link.classList.toggle('hidden', !otpUri);
    document.getElementById('aasTotpCode').value = '';
    document.getElementById('aasTotpSetup').classList.remove('hidden');
    setTimeout(() => document.getElementById('aasTotpCode').focus(), 80);
  } catch (e) { toast(e.message); }
  finally { btn.disabled = false; }
}
function copyAdminTotpSecret() {
  if (!ADMIN_TOTP_SECRET) return;
  navigator.clipboard.writeText(ADMIN_TOTP_SECRET).then(() => toast('已复制 TOTP 密钥')).catch(() => toast('复制失败，请手动选择复制'));
}
async function enableAdminTotp() {
  const code = String(document.getElementById('aasTotpCode').value || '').replace(/[^0-9]/g, '');
  if (code.length !== 6) { toast('请输入密码 App 中显示的 6 位验证码'); return; }
  const btn = document.getElementById('aasTotpEnableBtn');
  btn.disabled = true;
  try {
    await api('/__zy/admin/auth/totp/enable', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code })
    });
    document.getElementById('aasTotpSetup').classList.add('hidden');
    ADMIN_TOTP_SECRET = '';
    toast('TOTP 已启用');
    loadAdminAuthConfig();
  } catch (e) { toast(e.message); }
  finally { btn.disabled = false; }
}
/* 移除验证方式失败的统一提示：后端拒绝移除最后一种二步验证时给出可读原因 */
function toastRemove2faError(e) {
  if (e.status !== 409 && e.code !== 'last_2fa_protected') { toast(e.message); return; }
  if (/^(HTTP 409|last_2fa_protected)$/.test(e.message)) e.message = '';
  toast(e.message || '不可移除最后一种二步验证方式，请先添加备用验证方式后再移除。');
}
async function disableAdminTotp() {
  if (!confirm('确认停用 TOTP 动态验证码？')) return;
  try {
    await api('/__zy/admin/auth/totp/disable', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    toast('TOTP 已停用');
    loadAdminAuthConfig();
  } catch (e) { toastRemove2faError(e); }
}

function zyPkCreate(o) {
  // authenticatorSelection / residentKey / userVerification are passed through untouched from the server
  const publicKey = Object.assign({}, o, { challenge: zyB64uToBuf(o.challenge) });
  if (o.user) publicKey.user = Object.assign({}, o.user, { id: zyB64uToBuf(o.user.id) });
  if (Array.isArray(o.excludeCredentials)) publicKey.excludeCredentials = o.excludeCredentials.map(c => Object.assign({}, c, { id: zyB64uToBuf(c.id) }));
  return navigator.credentials.create({ publicKey });
}
function zyPkErrZh(e) {
  const name = (e && e.name) || '';
  const msg = String((e && e.message) || '');
  if (name === 'NotAllowedError') return '已取消 Passkey 操作或等待超时，请重试';
  if (name === 'InvalidStateError') return '本设备已注册过 Passkey，无需重复添加';
  if (name === 'NotSupportedError' || name === 'UnknownError' || /credential manager/i.test(msg)) {
    return '当前设备系统凭据管理器不支持设备指纹，可尝试更换浏览器，或使用动态验证码';
  }
  if (name === 'SecurityError') return '当前连接不满足 Passkey 安全要求（需 HTTPS 且域名与后台一致）';
  if (name === 'AbortError') return 'Passkey 操作已中断，请重试';
  return msg || 'Passkey 添加失败';
}
async function registerAdminPasskey(attachment = 'platform', btnEl = null) {
  if (!window.PublicKeyCredential || !navigator.credentials) { toast('当前浏览器不支持 Passkey'); return; }
  attachment = attachment === 'cross-platform' ? 'cross-platform' : 'platform';
  const name = String(document.getElementById('aasPkName').value || '').trim() || guessDeviceName();
  const btn = btnEl || document.getElementById('aasPkAddBtn');
  btn.disabled = true;
  try {
    const rawOpt = await api('/__zy/admin/auth/passkey/register/options', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name, attachment })
    });
    const cred = await zyPkCreate(zyPkOptions(rawOpt));
    if (!cred) throw new Error('未创建 Passkey 凭据');
    const transports = (cred.response && typeof cred.response.getTransports === 'function') ? cred.response.getTransports() : [];
    const payload = {
      name,
      credential: {
        id: cred.id, rawId: zyBufToB64u(cred.rawId), type: cred.type,
        response: {
          attestationObject: zyBufToB64u(cred.response.attestationObject),
          clientDataJSON: zyBufToB64u(cred.response.clientDataJSON),
          transports,
        },
      },
    };
    if (rawOpt && rawOpt.challenge_ticket) payload.challenge_ticket = rawOpt.challenge_ticket;
    await api('/__zy/admin/auth/passkey/register/verify', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    toast(`已添加 Passkey：${name}`);
    loadAdminAuthConfig();
  } catch (e) {
    toast(zyPkErrZh(e));
  } finally { btn.disabled = false; }
}
async function deleteAdminPasskey(credId) {
  if (!credId || !confirm('确认删除该 Passkey？删除后该设备将无法使用通行密钥登录。')) return;
  try {
    await api(`/__zy/admin/auth/passkey/${encodeURIComponent(credId)}`, { method: 'DELETE' });
    toast('Passkey 已删除');
    loadAdminAuthConfig();
  } catch (e) { toastRemove2faError(e); }
}
async function revokeAdminSessions() {
  if (!confirm('确认注销所有已信任的手机和电脑？这些设备下次登录需重新完成二步验证。')) return;
  try {
    await api('/__zy/admin/auth/revoke-sessions', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    toast('已注销所有已信任设备');
    loadAdminAuthConfig();
  } catch (e) { toast(e.message); }
}

async function initCsrf() {
  try {
    const r = await fetch('/__zy/admin/csrf', { credentials: 'same-origin', cache: 'no-store' });
    if (r.status === 404 && isAdmPublicSameOrigin()) { handleAdminLocked({ manual: false }); return; }
    const z = await r.json();
    if (isAdminLockedResponse(r.status, z)) { handleAdminLocked({ manual: false }); return; }
    if (z && z.csrf) CSRF = z.csrf;
  } catch {}
  readCsrfCookie();
}
let ADM_LOGGING_OUT = false;
async function logoutAdmin() {
  if (ADM_LOCKED || ADM_LOGGING_OUT) return;
  ADM_LOGGING_OUT = true;
  if (window.ZyLayoutPrefs) window.ZyLayoutPrefs.abortPending('admin');
  stopFlPoll();
  stopMonitorPoll();
  stopAccountsPoll();
  try {
    await api('/__gateway/logout', { method: 'POST' });
  } catch (e) {
    ADM_LOGGING_OUT = false;
    /* 会话已先行失权：跳转由锁屏流程负责；其余失败留在原页，不伪造已退出 */
    if (ADM_LOCKED) return;
    if (ADM_ACTIVE_TAB === 'mihomo') startFlPoll();
    if (ADM_ACTIVE_TAB === 'monitor') startMonitorPoll();
    if (ADM_ACTIVE_TAB === 'accounts') startAccountsPoll();
    toast(e.message);
    return;
  }
  if (ADM_LOCKED) return;
  window.location.href = isAdmPublicSameOrigin() ? '/portal' : '/login';
}
