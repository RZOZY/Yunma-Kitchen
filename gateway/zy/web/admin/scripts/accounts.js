let ACC_LOAD_SEQ = 0;
let ACC_POOL_SEQ = 0;
/* 在途号池请求的序号，0 表示空闲；仅当它仍等于 ACC_POOL_SEQ 时才算有效单飞 */
let ACC_POOL_ACTIVE = 0;
/* 最近一次静默请求的序号，用于离开页面时只作废静默刷新，不影响手动刷新 */
let ACC_POOL_SILENT = 0;
let ACC_RUNTIME_SEQ = 0;

/* 矩阵快照元数据：at 为折算到本机时钟的采样时刻（0 表示未知），fresh 为服务端新鲜度判定；接口未提供时为 null */
let ACC_SNAP = null;
const ACC_SNAP_MAX_AGE = 300;
function accApplySnapshot(d) {
  /* 本轮没有矩阵时画面仍是上一份快照，只更新陈旧标记 */
  if (!d.matrix) {
    if (d.snapshot_fresh === false) ACC_SNAP = { at: ACC_SNAP ? ACC_SNAP.at : 0, fresh: false };
    return;
  }
  const now = Date.now() / 1000;
  const age = accNumOrNull(d.snapshot_age_sec);
  const sampled = accEpoch(d.sampled_at);
  /* 优先用服务端算好的年龄，避免本机时钟偏差 */
  const at = age != null ? now - Math.max(0, age) : (sampled > 0 ? Math.min(sampled, now) : 0);
  const fresh = typeof d.snapshot_fresh === 'boolean' ? d.snapshot_fresh : null;
  ACC_SNAP = at > 0 || fresh != null ? { at, fresh } : null;
}
function accSyncSnapshotText() {
  const el = document.querySelector('#accPoolStats [data-acc-snap]');
  if (!el || !ACC_SNAP) return;
  const age = ACC_SNAP.at > 0 ? Math.max(0, Math.floor(Date.now() / 1000 - ACC_SNAP.at)) : null;
  const ago = age == null ? '' : (age < 600 ? `${age} 秒前` : `${Math.floor(age / 60)} 分钟前`);
  /* 页面久未刷新时，曾经新鲜的快照同样会过期 */
  const stale = ACC_SNAP.fresh === false || (ACC_SNAP.fresh === true && age != null && age > ACC_SNAP_MAX_AGE);
  const txt = stale ? `快照陈旧${ago ? ` · ${ago}` : ''}` : (ago ? `快照 ${ago}` : '快照已同步');
  if (el.textContent !== txt) el.textContent = txt;
  el.classList.toggle('badge', stale);
  el.classList.toggle('b-warn', stale);
}

async function fetchAccountsPool(isStale) {
  const d = await api('/__zy/admin/accounts');
  if (accountsSessionInactive() || (typeof isStale === 'function' && isStale())) return null;
  if (!d.matrix) {
    try {
      const ov = await api('/__zy/admin/overview');
      d.matrix = ov.matrix;
      if (ov.matrix) ['sampled_at', 'snapshot_age_sec', 'snapshot_fresh'].forEach(k => { if (ov[k] != null) d[k] = ov[k]; });
    } catch {}
  }
  return d;
}

function renderAccountsData(d) {
  window._ACC_MATRIX = d.matrix || null;
  accApplySnapshot(d);
  /* 矩阵内的剩余秒数以采样时刻为起点，避免陈旧快照让倒计时回跳 */
  window._ACC_MATRIX_AT = (d.matrix && ACC_SNAP && ACC_SNAP.at) || Date.now() / 1000;
  renderPoolQuotaView(window._ACC_MATRIX);
  renderAccountsPool(d);
  /* 硬表汇流折算行随在库账号档位实时变化 */
  if (window._TIER_REF_DATA) renderTierQuotaPanel(window._TIER_REF_DATA);
  if (!d.matrix) throw new Error('未能获取上游额度矩阵');
}

// 账号操作只刷新列表和矩阵，独立排序，不取消整页加载。
async function refreshAccountsOnly() {
  if (accountsSessionInactive()) return;
  const seq = ++ACC_POOL_SEQ;
  ACC_POOL_ACTIVE = seq;
  try {
    const pool = await fetchAccountsPool(() => seq !== ACC_POOL_SEQ || accountsSessionInactive());
    if (seq !== ACC_POOL_SEQ || accountsSessionInactive() || !pool) return;
    renderAccountsData(pool);
  } finally {
    if (ACC_POOL_ACTIVE === seq) ACC_POOL_ACTIVE = 0;
  }
}

function accountsTabActive() {
  return Boolean(document.getElementById('tab-accounts')?.classList.contains('active'));
}
function accountsSessionInactive() {
  return Boolean(ADM_LOCKED || (typeof ADM_LOGGING_OUT !== 'undefined' && ADM_LOGGING_OUT));
}
/* 运行态摘要独立排序，慢回包不得覆盖更新的结果；静默刷新取不到时保留上次内容 */
async function refreshAccountsRuntime(silent = false) {
  if (accountsSessionInactive()) return;
  const seq = ++ACC_RUNTIME_SEQ;
  const cap = await api('/__zy/admin/pool-capacity').catch(() => null);
  if (seq !== ACC_RUNTIME_SEQ || accountsSessionInactive() || (silent && (!cap || !accountsTabActive()))) return;
  renderAccountsRuntimeSummary(cap);
}
/* 静默重绘会替换节点，键盘焦点按业务标识还原，避免每次轮询都丢失 */
function accKeepFocus(render) {
  const el = document.activeElement;
  const attr = el && el.closest && el.closest('#tab-accounts')
    ? ['data-pq-model', 'data-tq-id', 'data-acc-card', 'data-acc-filter', 'data-acc-copy'].find(a => el.hasAttribute(a)) : '';
  const val = attr ? el.getAttribute(attr) : '';
  render();
  if (!attr || el.isConnected) return;
  const next = [...document.querySelectorAll(`#tab-accounts [${attr}]`)].find(x => x.getAttribute(attr) === val);
  if (next) next.focus({ preventScroll: true });
}
/* 离开号池页时作废静默与运行态请求；锁屏或登出时作废全部在途号池与硬表加载 */
function bumpAccountsPollSeq() {
  if (accountsSessionInactive()) {
    ACC_POOL_SEQ++;
    ACC_LOAD_SEQ++;
  } else if (ACC_POOL_SILENT && ACC_POOL_SILENT === ACC_POOL_SEQ) {
    ACC_POOL_SEQ++;
  }
  ACC_RUNTIME_SEQ++;
}
/* 轮询专用：已有静默或手动请求在途时跳过；后台偶发失败不弹提示，保留上次画面等待下一轮 */
async function refreshAccountsSilent() {
  if (accountsSessionInactive() || !accountsTabActive()) return;
  if (ACC_POOL_ACTIVE > 0 && ACC_POOL_ACTIVE === ACC_POOL_SEQ) return;
  const seq = ++ACC_POOL_SEQ;
  ACC_POOL_ACTIVE = ACC_POOL_SILENT = seq;
  const runtime = refreshAccountsRuntime(true);
  try {
    const pool = await fetchAccountsPool(() => seq !== ACC_POOL_SEQ || accountsSessionInactive() || !accountsTabActive());
    if (seq === ACC_POOL_SEQ && !accountsSessionInactive() && accountsTabActive() && pool && Array.isArray(pool.accounts)) {
      accKeepFocus(() => {
        /* 矩阵偶发缺失时只更新账号列表，不清空已有水位 */
        if (pool.matrix) renderAccountsData(pool);
        else { accApplySnapshot(pool); renderAccountsPool(pool); }
      });
    }
  } catch (e) {
    /* 静默刷新：等待下一轮 */
  } finally {
    await runtime;
    if (ACC_POOL_ACTIVE === seq) ACC_POOL_ACTIVE = 0;
  }
}

function reportAccountsRefreshError(e) {
  toast('刷新账号蓄池失败：' + e.message);
}

/* 只发 GET：号池与矩阵、系统硬表、运行态摘要；运行态为可选项，取不到时不影响其余内容 */
async function loadAccountsTab() {
  if (accountsSessionInactive()) return;
  // 默认页也可能绕过 showTab 直接加载。
  ADM_TAB_LOADED.set('accounts', true);
  // 首屏直达号池页时由此启动轮询；不在号池页时为空操作。
  startAccountsPoll();
  const seq = ++ACC_LOAD_SEQ;
  const [pool, reference] = await Promise.allSettled([
    refreshAccountsOnly(),
    api('/__zy/admin/tier-reference?refresh=1'),
    refreshAccountsRuntime(),
  ]);
  if (seq !== ACC_LOAD_SEQ || accountsSessionInactive()) return;
  const errors = [];
  if (pool.status === 'rejected') errors.push(pool.reason);
  if (reference.status === 'rejected') errors.push(reference.reason);
  else {
    const ref = reference.value;
    if (ref && Array.isArray(ref.reference_rows)) {
      window._TIER_REF_DATA = ref;
      renderTierQuotaPanel(ref);
    } else errors.push(new Error('硬表数据不完整'));
  }
  if (errors.length) toast('读取账号蓄池失败：' + errors.map(e => (e && e.message) || e).join('；'));
}

async function pasteImpCookies() {
  try {
    const txt = await navigator.clipboard.readText();
    if (!txt) return toast('剪贴板为空');
    document.getElementById('impAccCookies').value = txt;
    toast('已从剪贴板粘贴');
  } catch {
    toast('无法自动读取剪贴板，请长按手动粘贴');
  }
}
async function doImportAccounts() {
  const cookies = document.getElementById('impAccCookies').value.trim();
  const name_prefix = document.getElementById('impAccPrefix').value.trim() || 'Google';
  const auth_user = (document.getElementById('impAccAuthUser') ? document.getElementById('impAccAuthUser').value.trim() : '');
  if (!cookies) return toast('请先粘贴 Cookie');
  const btn = document.getElementById('btnDoImportAcc');
  btn.disabled = true; btn.textContent = '探测中...';
  try {
    const r = await api('/__zy/admin/accounts/probe-import', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ cookies, name_prefix, auth_user })
    });
    toast(`导入成功，共探测入库 ${r.imported_count || 0} 个 Google 账号`);
    document.getElementById('impAccCookies').value = '';
    if (document.getElementById('impAccAuthUser')) document.getElementById('impAccAuthUser').value = '';
    closeModal('modalImportAcc');
    await refreshAccountsOnly().catch(reportAccountsRefreshError);
  } catch (e) { toast('导入失败: ' + e.message); }
  finally { btn.disabled = false; btn.textContent = '开始探测并导入'; }
}
async function accAction(id, action, model, btn) {
  if (!id || !action) return;
  const body = { action };
  if (model) body.model = model;
  if (btn) btn.disabled = true;
  try {
    await api(`/__zy/admin/accounts/${encodeURIComponent(id)}/action`, {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
    });
    toast(Object.hasOwn(ACC_ACTION_TOAST, action) ? (model && action === 'clear_cooldown' ? `已清除 ${model} 冷却` : ACC_ACTION_TOAST[action]) : '操作已生效');
    await refreshAccountsOnly().catch(reportAccountsRefreshError);
  } catch (e) { toast(accScrubId(e.message, id)); }
  finally { if (btn) btn.disabled = false; }
}

/* ---------- 账号池 7 级健康态 / 地区急停 / PT 零点倒计时 / 单模型冷却 ---------- */
const ACC_HEALTH = {
  healthy: { label: '在线可用' },
  cooldown: { label: '冷却中' },
  restricted: { label: '风控受限' },
  session_expired: { label: '登录过期' },
  verification_required: { label: '需网页验证' },
  region_blocked: { label: '地区急停' },
  disabled: { label: '已停用' },
};
const ACC_HEALTH_ORDER = ['healthy', 'cooldown', 'restricted', 'session_expired', 'verification_required', 'region_blocked', 'disabled'];
const ACC_ACTION_TOAST = {
  clear_cooldown: '已清除冷却', unlock_verification: '已解除验证挂起', clear_emergency_stop: '已解除全局地区急停',
  rotate_cookies: '已触发 Cookie 轮换刷新', toggle: '账号状态已切换', detect_tier: '已发起档位探测', delete: '账号已删除',
};
let ACC_FILTER = 'all';
let ACC_LAST = { accounts: [], region_emergency_stop: false, fetchedAt: 0 };
let ACC_SEL = '';
/* 账号 id 可能就是邮箱，DOM 只写不透明键；同一账号的键跨轮询不变，选中与焦点才能对上 */
let ACC_ID_TO_KEY = new Map();
let ACC_KEY_TO_ID = new Map();
let ACC_KEY_SEQ = 0;
function accKeyFor(id) {
  const sid = String(id ?? '');
  if (!sid) return '';
  let key = ACC_ID_TO_KEY.get(sid);
  if (!key) {
    key = 'k_' + (++ACC_KEY_SEQ);
    ACC_ID_TO_KEY.set(sid, key);
    ACC_KEY_TO_ID.set(key, sid);
  }
  return key;
}
function accIdFromKey(key) { return ACC_KEY_TO_ID.get(String(key || '')) || ''; }
/* 按当前列表重建映射：沿用已有键，移除已消失的账号；键不复用 */
function accRebuildKeys(accs) {
  const prev = ACC_ID_TO_KEY;
  ACC_ID_TO_KEY = new Map();
  ACC_KEY_TO_ID = new Map();
  accs.forEach(a => {
    const sid = String(a.id ?? '');
    const key = prev.get(sid);
    if (key) { ACC_ID_TO_KEY.set(sid, key); ACC_KEY_TO_ID.set(key, sid); }
    else accKeyFor(sid);
  });
}
let ACC_BUSY = false;
/* 以账号 id 为键，无原型以免特殊 id 命中继承属性 */
const ACC_PONG_RESULTS = Object.create(null);
function escHtml(s) {
  return escAttr(s).replace(/'/g, '&#39;');
}
function accNum(v) { const n = Number(v); return Number.isFinite(n) ? n : 0; }
function accNormState(a) {
  let s = String((a && a.health_state) || '').trim();
  // legacy aliases from older upstream builds: 'verify_required' (需网页验证) / 'login_required'
  if (s === 'verify_required') s = 'verification_required';
  else if (s === 'login_required') s = 'session_expired';
  if (Object.hasOwn(ACC_HEALTH, s)) return s;
  if (a.session_expired) return 'session_expired';
  if (a.verification_required) return 'verification_required';
  if (!a.enabled) return 'disabled';
  if (accNum(a.restricted_remaining) > 0) return 'restricted';
  if (accNum(a.cooldown_remaining) > 0) return 'cooldown';
  return 'healthy';
}
function accFmtCd(sec) {
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const p2 = n => String(n).padStart(2, '0');
  return h > 0 ? `${h}:${p2(m)}:${p2(s)}` : (m > 0 ? `${m}:${p2(s)}` : `${s}s`);
}
function accEpoch(v) {
  if (v == null || v === '') return 0;
  if (typeof v === 'number' || /^\d+(\.\d+)?$/.test(String(v))) { const n = Number(v); return n > 1e12 ? n / 1000 : n; }
  const t = Date.parse(String(v));
  return Number.isFinite(t) ? t / 1000 : 0;
}
function accBjtTime(epoch, withDate) {
  const n = accEpoch(epoch);
  if (!n) return '--';
  try {
    const opts = { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' };
    if (withDate) { opts.month = '2-digit'; opts.day = '2-digit'; }
    return new Intl.DateTimeFormat('zh-CN', opts).format(new Date(n * 1000));
  } catch { return '--'; }
}
function accBjtHm(epoch) {
  const n = accEpoch(epoch);
  if (!n) return '--';
  try {
    return new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date(n * 1000));
  } catch { return '--'; }
}
function accPongNorm(x) {
  const o = (x && typeof x === 'object') ? x : { ok: x === true };
  const text = String(o.result ?? o.reply ?? o.text ?? o.output ?? '');
  const denied = o.ok === false || o.success === false || o.pong === false;
  /* 否定表述（如 no PONG、无 PONG 响应）一律不算测活成功 */
  const negated = /\b(?:no|not|non|without|missing|fail(?:ed)?|invalid)(?:\s+\w+){0,2}[\s-]+pong\b/i.test(text) || /(?:无|未|没)[^，。；,;]{0,6}pong/i.test(text);
  const errRaw = o.error ?? o.error_message ?? o.reason ?? (denied ? o.message : '');
  const err = errRaw ? String(errRaw) : '';
  const ok = !err && !denied && !negated && (o.ok === true || o.success === true || o.pong === true || /\bpong\b/i.test(text));
  const lat = Number(o.latency_ms ?? o.elapsed_ms ?? o.duration_ms ?? o.ms ?? o.latency);
  return { ok, latency: Number.isFinite(lat) && lat >= 0 ? Math.round(lat) : null, error: ok ? '' : (err || text || '无 PONG 响应'), at: Date.now() };
}
function accPongRecord(id, x) {
  if (id == null || id === '') return null;
  const r = accPongNorm(x);
  ACC_PONG_RESULTS[String(id)] = r;
  return r;
}
function accPongIngest(resp) {
  let n = 0, ok = 0;
  const take = (id, x) => { const r = accPongRecord(id, x); if (r) { n++; if (r.ok) ok++; } };
  if (resp && Array.isArray(resp.results)) {
    resp.results.forEach(x => take(x && (x.id ?? x.account_id ?? x.accountId), x));
  } else if (resp && resp.accounts && typeof resp.accounts === 'object' && !Array.isArray(resp.accounts)) {
    Object.keys(resp.accounts).forEach(id => take(id, resp.accounts[id]));
  } else if (resp && Array.isArray(resp.accounts)) {
    resp.accounts.forEach(x => take(x && (x.id ?? x.account_id), x));
  }
  return { n, ok };
}
function accPongBadgeHtml(id) {
  const key = String(id);
  const r = Object.hasOwn(ACC_PONG_RESULTS, key) ? ACC_PONG_RESULTS[key] : null;
  if (!r) return '';
  if (r.ok) return `<span class="acc-pong ok tnum">PONG${r.latency != null ? ' ' + escHtml(r.latency) + 'ms' : ''}</span>`;
  const err = accScrubId(r.error, id);
  const msg = err.slice(0, 40);
  return `<span class="acc-pong fail" title="${escHtml(err)}">测活失败: ${escHtml(msg)}</span>`;
}
async function probeAllAccountsPong() {
  const btn = document.getElementById('accProbeAllBtn');
  if (btn && btn.disabled) return;
  const label = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '测活中...'; }
  try {
    const r = await api('/__zy/admin/accounts/probe-pong', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({})
    });
    const st = accPongIngest(r);
    toast(st.n ? `测活完成：${st.ok}/${st.n} 个账号返回 PONG` : ((r && r.message) || '测活请求已完成'));
    await refreshAccountsOnly().catch(reportAccountsRefreshError);
  } catch (e) { toast('测活失败: ' + e.message); }
  finally { if (btn) { btn.disabled = false; btn.textContent = label || '测活'; } }
}
async function probeAccountPong(id) {
  if (!id) return;
  const r = await api(`/__zy/admin/accounts/${encodeURIComponent(id)}/action`, {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ action: 'probe_pong' })
  });
  const res = accPongRecord(id, (r && (r.result && typeof r.result === 'object' ? r.result : r)) || {});
  toast(res && res.ok ? `PONG ${res.latency != null ? res.latency + 'ms' : ''}`.trim() : `测活失败: ${accScrubId(res ? res.error : '未知错误', id)}`);
  await refreshAccountsOnly().catch(reportAccountsRefreshError);
}
function accFindById(id) {
  return (ACC_LAST.accounts || []).find(a => String(a.id ?? '') === id) || null;
}
function syncAccActionBar() {
  const a = ACC_SEL ? accFindById(ACC_SEL) : null;
  if (!a) ACC_SEL = '';
  document.querySelectorAll('#accountsContainer .acc-card[data-acc-card]').forEach(el => {
    const on = !!ACC_SEL && accIdFromKey(el.getAttribute('data-acc-card')) === ACC_SEL;
    el.classList.toggle('selected', on);
    el.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const bar = document.getElementById('accActionBar');
  if (bar) bar.classList.toggle('active', !!a);
  const txt = document.getElementById('accSelText');
  if (txt) {
    txt.classList.toggle('hidden', !a);
    txt.innerHTML = a ? `已选 <b>${escHtml(accDisplayLabel(a))}</b>` : '';
  }
  const hs = a ? accNormState(a) : '';
  document.querySelectorAll('#accActionBar [data-acc-bar]').forEach(b => {
    const act = b.getAttribute('data-acc-bar');
    let off = !a || ACC_BUSY;
    if (!off && act === 'clear_cooldown' && hs === 'session_expired') off = true;
    b.disabled = off;
  });
  const tg = document.getElementById('accToggleBtn');
  if (tg) tg.textContent = a ? (a.enabled ? '停用账号' : '启用账号') : '启用或停用';
}
async function onAccBarClick(e) {
  const b = e.target && e.target.closest ? e.target.closest('[data-acc-bar]') : null;
  if (!b || b.disabled) return;
  const a = ACC_SEL ? accFindById(ACC_SEL) : null;
  if (!a || ACC_BUSY) return;
  const id = String(a.id ?? '');
  const act = b.getAttribute('data-acc-bar');
  if (act === 'delete' && !confirm('确认删除该账号？')) return;
  ACC_BUSY = true;
  syncAccActionBar();
  try {
    if (act === 'probe_pong') await probeAccountPong(id);
    else {
      await accAction(id, act, '', null);
      if (act === 'delete') { ACC_SEL = ''; delete ACC_PONG_RESULTS[id]; }
    }
  } catch (err) { toast('测活失败: ' + accScrubId(err.message, id)); }
  finally { ACC_BUSY = false; syncAccActionBar(); }
}
function accPtReset(nowMs) {
  // seconds until the real next 00:00:00 in America/Los_Angeles (PT), DST-aware (23h / 25h switch days)
  const out = { sec: 0, label: 'PT', bjt: '--:--' };
  try {
    const now = Number.isFinite(nowMs) ? nowMs : Date.now();
    const fmt = new Intl.DateTimeFormat('en-US', {
      timeZone: 'America/Los_Angeles', year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23', timeZoneName: 'short',
    });
    const read = ms => {
      const p = {};
      fmt.formatToParts(new Date(ms)).forEach(x => { p[x.type] = x.value; });
      return p;
    };
    const parts = read(now);
    const y = Number(parts.year), m = Number(parts.month), d = Number(parts.day);
    const next = new Date(Date.UTC(y, m - 1, d + 1));
    const ny = next.getUTCFullYear(), nm = next.getUTCMonth() + 1, nd = next.getUTCDate();
    const desired = Date.UTC(ny, nm - 1, nd, 0, 0, 0);
    let target = Date.UTC(ny, nm - 1, nd, 8, 0, 0);
    let nParts = read(target);
    for (let i = 0; i < 3; i++) {
      const wall = Date.UTC(Number(nParts.year), Number(nParts.month) - 1, Number(nParts.day),
        Number(nParts.hour) % 24, Number(nParts.minute), Number(nParts.second));
      const diff = desired - wall;
      if (!diff) break;
      target += diff;
      nParts = read(target);
    }
    /* 标签与北京时间都取自下一个零点所在时区，切换日当天也不会互相矛盾 */
    const nZone = String(nParts.timeZoneName || '');
    const dst = nZone === 'PDT' || nZone.includes('-7');
    out.sec = Math.max(0, Math.round((target - now) / 1000));
    out.label = dst ? 'PDT 夏令时' : 'PST 冬令时';
    out.bjt = dst ? '15:00' : '16:00';
  } catch {}
  return out;
}
function accTickCountdowns() {
  const pt = accPtReset();
  const cdEl = document.getElementById('accPtCountdown');
  if (cdEl) { const p2 = n => String(n).padStart(2, '0'); cdEl.textContent = `${p2(Math.floor(pt.sec / 3600))}:${p2(Math.floor((pt.sec % 3600) / 60))}:${p2(pt.sec % 60)}`; }
  const hint = document.getElementById('accPtHint');
  if (hint) hint.textContent = `${pt.label} · 北京时间 ${pt.bjt}`;
  const now = Date.now() / 1000;
  document.querySelectorAll('#tab-accounts [data-cd-until]').forEach(el => {
    const left = accNum(el.getAttribute('data-cd-until')) - now;
    el.textContent = left > 0 ? accFmtCd(left) : '已恢复';
  });
  accSyncSnapshotText();
}
setInterval(() => { if (!document.hidden) accTickCountdowns(); }, 1000);

function renderEmergencyBanner(d, accs) {
  const ban = document.getElementById('regionEmergencyBanner');
  if (!ban) return;
  const on = d && d.region_emergency_stop === true;
  ban.classList.toggle('hidden', !on);
  if (!on) return;
  const reason = document.getElementById('regionEmergencyReason');
  if (reason) reason.innerHTML = d.region_emergency_reason ? `原因：${escHtml(accs.reduce((s, a) => accScrubId(s, a.id), accMaskEmail(d.region_emergency_reason)))}` : '原因：未提供';
  const at = document.getElementById('regionEmergencyAt');
  if (at) at.textContent = d.region_emergency_at ? `触发于北京时间 ${accBjtTime(d.region_emergency_at, true)}` : '';
  const btn = document.getElementById('regionEmergencyClearBtn');
  if (btn) btn.setAttribute('data-acc-id', '_global');
}
function renderHealthFilter(counts, total) {
  const bar = document.getElementById('accHealthFilterBar');
  if (!bar) return;
  if (!total) { bar.innerHTML = ''; return; }
  const pills = [`<button type="button" class="acc-hf-pill${ACC_FILTER === 'all' ? ' active' : ''}" data-acc-filter="all">全部 ${total}</button>`];
  ACC_HEALTH_ORDER.forEach(st => {
    if (!Object.hasOwn(ACC_HEALTH, st) || !Object.hasOwn(counts, st) || !counts[st]) return;
    pills.push(`<button type="button" class="acc-hf-pill hs-${st}${ACC_FILTER === st ? ' active' : ''}" data-acc-filter="${st}"><i></i>${ACC_HEALTH[st].label} ${counts[st]}</button>`);
  });
  bar.innerHTML = pills.join('');
}
/* 模型级隔离：锁模型只影响该号的这一个模型，与普通单模型冷却分开展示 */
function accModelLocksHtml(locks) {
  if (!locks.length) return '';
  const now = Date.now() / 1000;
  const rows = locks.map(x => `<div class="acc-mcd-row">
      <span class="acc-mcd-model mono" title="${escHtml(x.model)}">${escHtml(x.model)}</span>
      <span class="acc-mcd-meta tnum"><b data-cd-until="${x.until.toFixed(0)}">${accFmtCd(x.until - now)}</b><span>解除 ${escHtml(accBjtTime(x.until))}</span></span>
    </div>`);
  return `<div class="acc-mcd is-lock"><div class="acc-mcd-head"><span>模型隔离</span><span class="tnum">${locks.length} 个</span></div>${rows.join('')}</div>`;
}
function accModelCooldownsHtml(a, baseNow, locks = []) {
  const mc = a && a.model_cooldowns;
  if (!mc || typeof mc !== 'object') return '';
  const now = Date.now() / 1000;
  const base = Number.isFinite(baseNow) && baseNow > 0 ? baseNow : now;
  const rows = Object.keys(mc).map(model => {
    const v = mc[model];
    const info = (v && typeof v === 'object') ? v : { cooldown_remaining: v };
    const rem = accNum(info.cooldown_remaining);
    let until = accEpoch(info.cooldown_until);
    if (!(until > 0)) until = rem > 0 ? base + rem : 0;
    if (!(until > now)) return '';
    /* 上游把隔离时长并入 cooldown_remaining，冷却不长于隔离时只保留隔离行 */
    if (locks.some(x => accModelKey(x.model) === accModelKey(model) && until <= x.until + 2)) return '';
    const resets = info.resets_at ? accBjtTime(info.resets_at) : accBjtTime(until);
    const drip = info.drip_mode === true
      ? '<span class="acc-drip" title="涓流放行中"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3c3 4 6 7.2 6 10.5a6 6 0 0 1-12 0C6 10.2 9 7 12 3z"/></svg>涓流</span>'
      : '';
    return `<div class="acc-mcd-row">
      <span class="acc-mcd-model mono" title="${escHtml(model)}">${escHtml(model)}</span>
      <span class="acc-mcd-meta tnum"><b data-cd-until="${until.toFixed(0)}">${accFmtCd(until - now)}</b><span>恢复 ${escHtml(resets)}</span>${drip}</span>
    </div>`;
  }).filter(Boolean);
  if (!rows.length) return '';
  return `<div class="acc-mcd"><div class="acc-mcd-head"><span>单模型冷却</span><span class="tnum">${rows.length} 个</span></div>${rows.join('')}</div>`;
}
function accCardHtml(a, idx, regionStop, baseNow) {
  const id = String(a.id ?? '');
  const t = String(a.tier || 'Free');
  const mx = accMatrixAccount(id) || {};
  const now = Date.now() / 1000;
  const base = Number.isFinite(baseNow) && baseNow > 0 ? baseNow : now;
  const cdText = until => (until - now > 0 ? accFmtCd(until - now) : '已恢复');
  const cd = accNum(a.cooldown_remaining);
  const rr = accNum(a.restricted_remaining);
  const inFlight = accNum(a.in_flight);
  const hs = accNormState(a);
  const label = ACC_HEALTH[hs].label;
  let badgeTail = '';
  let note = '';
  if (hs === 'healthy') {
    if (inFlight > 0) badgeTail = ` · 并发 ${inFlight}`;
  } else if (hs === 'cooldown') {
    if (cd > 0) badgeTail = ` · <b data-cd-until="${(base + cd).toFixed(0)}">${cdText(base + cd)}</b>`;
  } else if (hs === 'restricted') {
    if (rr > 0) badgeTail = ` · <b data-cd-until="${(base + rr).toFixed(0)}">${cdText(base + rr)}</b>`;
    if (a.restricted_reason) note = `<div class="acc-hs-note hs-restricted">受限原因：${escHtml(accScrubId(a.restricted_reason, id))}</div>`;
  } else if (hs === 'session_expired') {
    note = '<div class="acc-hs-note hs-session_expired"><b>登录已过期</b>：请重新抓号或刷新 Cookie，普通清冷却无法恢复。</div>';
  } else if (hs === 'verification_required') {
    const why = a.verification_reason || a.restricted_reason || '';
    note = `<div class="acc-hs-note hs-verification_required"><b>需网页验证</b>：去 AI Studio 完成验证后选中此号点「解锁验证」${why ? `<br>${escHtml(accScrubId(why, id))}` : ''}</div>`;
  } else if (hs === 'region_blocked') {
    note = `<div class="acc-hs-note hs-region_blocked"><b>受全局地区急停阻断</b>${regionStop ? '：解除顶部地区急停后自动恢复' : ''}</div>`;
  }
  const email = String(a.email || '').includes('@') ? String(a.email) : '';
  const title = accDisplayLabel(a, idx);
  const sel = id && id === ACC_SEL;
  const authAt = accEpoch(a.last_auth_verified_at);
  const authHtml = authAt
    ? `<span class="acc-auth ok tnum" title="北京时间 ${escHtml(accBjtTime(authAt, true))}">真验权 ${escHtml(accBjtHm(authAt))}</span>`
    : '<span class="acc-auth">未验权</span>';
  const laneHtml = `<div class="acc-meta-row"><span class="muted">物理车道</span>${accLaneCapsuleHtml(a.lanes || mx.lanes, a.in_flight)}</div>`;
  const tierHtml = accTierReconcileHtml({
    tier_checked_at: a.tier_checked_at || mx.tier_checked_at,
    tier_reconcile_status: a.tier_reconcile_status || mx.tier_reconcile_status,
  });
  const locks = accModelLocks(a, mx, base);
  const expireWhy = a.session_expired && a.session_expired_reason
    ? `<div class="acc-expire-why">失权原因：${escHtml(accScrubId(a.session_expired_reason, id))}</div>` : '';
  return `
    <div class="acc-card hs-${hs}${sel ? ' selected' : ''}" data-acc-card="${escHtml(accKeyFor(id))}" tabindex="0" role="option" aria-selected="${sel ? 'true' : 'false'}">
      <div class="acc-top">
        <div class="acc-id-row">
          <span class="acc-idx tnum">${idx + 1}</span>
          <span class="acc-title" title="${escHtml(title)}">${escHtml(title)}</span>
          <span class="badge ${accTierCls(t)}">${escHtml(t)}</span>
        </div>
        <span class="badge ${a.enabled ? 'b-ok' : 'b-dim'}">${a.enabled ? '已启用' : '已停用'}</span>
      </div>
      <div class="row-flex" style="justify-content:space-between; min-width:0;">
        <span class="acc-hs-badge hs-${hs} tnum">${label}${badgeTail}</span>
        <span class="muted mono" style="font-size:0.74rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escHtml(accOpaqueRef(id, idx))}</span>
      </div>
      ${laneHtml}
      ${note}
      ${expireWhy}
      <div class="acc-meta-row">${tierHtml}${authHtml}${accPongBadgeHtml(id)}</div>
      ${accModelLocksHtml(locks)}
      ${accModelCooldownsHtml(a, base, locks)}
      <div class="email-pill">
        <svg viewBox="0 0 24 24"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/></svg>
        <span class="em-txt mono">${escHtml(email ? accMaskEmail(email) : '邮箱待探测')}</span>
        ${email ? `<button class="icon-btn" type="button" title="复制邮箱" data-acc-action="copy_email" data-acc-copy="${escHtml(accKeyFor(id))}">
          <svg viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
        </button>` : ''}
      </div>
      <div class="row-flex" style="justify-content:space-between;">
        <div class="usage-strip tnum">
          <span class="muted">本周期调用</span>
          <b>${accNum(a.today_total_requests)} 次 · ${fmtTok(a.today_total_tokens)} tok</b>
        </div>
      </div>
    </div>`;
}
function renderAccountCards() {
  const box = document.getElementById('accountsContainer');
  if (!box) return;
  const accs = ACC_LAST.accounts || [];
  accRebuildKeys(accs);
  if (!accs.length) {
    box.innerHTML = `
      <div class="card">
        <div class="empty-state">
          <div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div>
          <div class="empty-title">黑猫打盹中 · 暂无 Google 账号</div>
          <div class="empty-sub">添加 Pro 或 Ultra 账号后按 C=3 物理车道与二维反注水自动调度，可使用上方「本地抓号」或「导入 Cookie」。</div>
        </div>
      </div>`;
    ACC_SEL = '';
    syncAccActionBar();
    return;
  }
  const shown = accs.map((a, idx) => ({ a, idx })).filter(x => ACC_FILTER === 'all' || accNormState(x.a) === ACC_FILTER);
  box.innerHTML = shown.length
    ? '<div class="acc-grid">' + shown.map(x => accCardHtml(x.a, x.idx, ACC_LAST.region_emergency_stop === true, ACC_LAST.fetchedAt || (Date.now() / 1000))).join('') + '</div>'
    : `<div class="card"><div class="muted tc" style="padding:18px;">没有处于「${Object.hasOwn(ACC_HEALTH, ACC_FILTER) ? escHtml(ACC_HEALTH[ACC_FILTER].label) : escHtml(ACC_FILTER)}」状态的账号</div></div>`;
  if (ACC_SEL && !shown.some(x => String(x.a.id ?? '') === ACC_SEL)) ACC_SEL = '';
  accTickCountdowns();
  syncAccActionBar();
}
function renderAccountsPool(d) {
  const accs = Array.isArray(d && d.accounts) ? d.accounts : [];
  const fetchedAt = Date.now() / 1000;
  ACC_LAST = { accounts: accs, region_emergency_stop: Boolean(d && d.region_emergency_stop), fetchedAt };
  const total = accs.length;
  const counts = Object.create(null);
  accs.forEach(a => { const s = accNormState(a); counts[s] = (counts[s] || 0) + 1; });
  if (ACC_FILTER !== 'all' && !counts[ACC_FILTER]) ACC_FILTER = 'all';
  const todayCalls = accs.reduce((sum, a) => sum + accNum(a.today_total_requests), 0);
  const todayTok = accs.reduce((sum, a) => sum + accNum(a.today_total_tokens), 0);
  const inFlight = accs.reduce((sum, a) => sum + accNum(a.in_flight), 0);

  renderEmergencyBanner(d, accs);
  document.getElementById('accAvailHero').textContent = String(counts.healthy || 0);
  document.getElementById('accTotalHero').textContent = `/ ${total} 可参与调度`;
  document.getElementById('accTodayHero').textContent = `今日 ${todayCalls} 次`;
  document.getElementById('accCountLabel').textContent = `共 ${total} 个账号`;
  const stats = document.getElementById('accPoolStats');
  if (stats) {
    stats.innerHTML = `今日调用 ${escHtml(todayCalls)} 次 · 今日 Token ${escHtml(fmtTok(todayTok))} · 在途并发 ${escHtml(inFlight)}${ACC_SNAP ? ' · <span data-acc-snap></span>' : ''}`;
    accSyncSnapshotText();
  }
  if (!total) setAddAccountSection(true);
  else if (!_addAccUserToggled) setAddAccountSection(false);

  const bar = document.getElementById('accPoolBar');
  if (bar) {
    bar.innerHTML = total
      ? ACC_HEALTH_ORDER.filter(st => counts[st]).map(st =>
          `<div class="pool-seg hs-seg hs-${st}" style="width:${((counts[st] / total) * 100).toFixed(2)}%;" title="${ACC_HEALTH[st].label} ${counts[st]}"></div>`).join('')
      : '<div class="pool-seg" style="width:100%; background:var(--track);"></div>';
  }
  renderHealthFilter(counts, total);
  renderAccPulse();
  renderAccountCards();
}
function setAccHealthFilter(st) {
  ACC_FILTER = (st === 'all' || Object.hasOwn(ACC_HEALTH, st)) ? st : 'all';
  const counts = Object.create(null);
  (ACC_LAST.accounts || []).forEach(a => { const s = accNormState(a); counts[s] = (counts[s] || 0) + 1; });
  renderHealthFilter(counts, (ACC_LAST.accounts || []).length);
  if (typeof setAccountsView === 'function' && _ACC_VIEW !== 'accounts') setAccountsView('accounts');
  renderAccountCards();
}
function onAccDelegatedClick(e) {
  const t = e.target && e.target.closest ? e.target.closest('[data-acc-action], [data-acc-filter]') : null;
  if (!t) {
    const card = e.target && e.target.closest ? e.target.closest('.acc-card[data-acc-card]') : null;
    if (card) {
      const cid = accIdFromKey(card.getAttribute('data-acc-card'));
      ACC_SEL = ACC_SEL === cid ? '' : cid;
      syncAccActionBar();
    }
    return;
  }
  if (t.hasAttribute('data-acc-filter')) { setAccHealthFilter(t.getAttribute('data-acc-filter')); return; }
  const action = t.getAttribute('data-acc-action');
  if (action === 'copy_email') {
    const hit = accFindById(accIdFromKey(t.getAttribute('data-acc-copy')));
    const em = hit ? accMaskEmail(hit.email) : '';
    if (em && navigator.clipboard) navigator.clipboard.writeText(em).then(() => toast('已复制脱敏邮箱')).catch(() => toast('复制失败'));
    return;
  }
  const id = t.getAttribute('data-acc-id') || '';
  const model = t.getAttribute('data-acc-model') || '';
  if (action === 'delete' && !confirm('确认删除该账号？')) return;
  if (action === 'clear_emergency_stop' && !confirm('确认解除全局地区急停？所有被阻断账号将恢复调度。')) return;
  accAction(id, action, model, t);
}
['accountsContainer', 'regionEmergencyBanner', 'accHealthFilterBar'].forEach(elId => {
  const el = document.getElementById(elId);
  if (el) el.addEventListener('click', onAccDelegatedClick);
});
(function bindAccSelectKeys() {
  const box = document.getElementById('accountsContainer');
  if (box) box.addEventListener('keydown', e => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const card = e.target && e.target.closest ? e.target.closest('.acc-card[data-acc-card]') : null;
    if (!card || e.target !== card) return;
    e.preventDefault();
    const cid = accIdFromKey(card.getAttribute('data-acc-card'));
    ACC_SEL = ACC_SEL === cid ? '' : cid;
    syncAccActionBar();
  });
  const bar = document.getElementById('accActionBar');
  if (bar) bar.addEventListener('click', onAccBarClick);
})();
accTickCountdowns();

