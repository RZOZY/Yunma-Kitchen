/* ==================== 1. ACCOUNTS (GGGateway Accounts.kt Card Pattern) ==================== */
var _addAccUserToggled = false;
function setAddAccountSection(open) {
  var sec = document.getElementById('addAccountSection');
  var btn = document.getElementById('addAccountToggle');
  var lbl = document.getElementById('addAccountToggleLbl');
  if (!sec) return;
  sec.classList.toggle('open', !!open);
  if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  if (lbl) lbl.textContent = open ? '收起添加' : '添加账号';
}
function toggleAddAccountSection() {
  var sec = document.getElementById('addAccountSection');
  _addAccUserToggled = true;
  setAddAccountSection(!(sec && sec.classList.contains('open')));
}
let _ACC_VIEW = 'quota';
let _ACC_SHOW_UNUSED = true;
let _ACC_EXPANDED = new Set();
window._ACC_MATRIX = null;
function setAccountsView(view) {
  _ACC_VIEW = view === 'quota' ? 'quota' : 'accounts';
  const a = document.getElementById('accSegList');
  const b = document.getElementById('accSegQuota');
  const va = document.getElementById('accountsViewList');
  const vb = document.getElementById('accountsViewQuota');
  if (a) { a.classList.toggle('active', _ACC_VIEW === 'accounts'); a.setAttribute('aria-selected', _ACC_VIEW === 'accounts' ? 'true' : 'false'); }
  if (b) { b.classList.toggle('active', _ACC_VIEW === 'quota'); b.setAttribute('aria-selected', _ACC_VIEW === 'quota' ? 'true' : 'false'); }
  if (va) va.classList.toggle('hidden', _ACC_VIEW !== 'accounts');
  if (vb) vb.classList.toggle('hidden', _ACC_VIEW !== 'quota');
  if (_ACC_VIEW === 'quota' && window._ACC_MATRIX) renderPoolQuotaView(window._ACC_MATRIX);
}
function toggleUnusedQuotaModels() {
  _ACC_SHOW_UNUSED = !_ACC_SHOW_UNUSED;
  if (window._ACC_MATRIX) renderPoolQuotaView(window._ACC_MATRIX);
}
function togglePqExpand(m) {
  if (_ACC_EXPANDED.has(m)) _ACC_EXPANDED.delete(m);
  else _ACC_EXPANDED.add(m);
  if (window._ACC_MATRIX) renderPoolQuotaView(window._ACC_MATRIX);
}
function renderPoolQuotaView(mat) {
  const host = document.getElementById('matrixTable');
  const sel = document.getElementById('rotatorStrategySel');
  const bar = document.getElementById('pqUnusedBar');
  if (!host) return;
  if (!host.dataset.pqBound) {
    host.dataset.pqBound = '1';
    host.addEventListener('click', ev => {
      const btn = ev.target.closest('.pq-row-btn[data-pq-model]');
      if (btn && host.contains(btn)) togglePqExpand(btn.dataset.pqModel);
    });
  }
  if (mat && mat.strategy && sel) sel.value = mat.strategy;
  const models = (mat && Array.isArray(mat.models)) ? mat.models : [];
  const accs = (mat && Array.isArray(mat.accounts)) ? mat.accounts : [];
  const totals = (mat && mat.pool_totals) || {};
  const labels = (mat && mat.model_labels) || {};
  if (!models.length || !accs.length) {
    if (bar) bar.classList.add('hidden');
    host.innerHTML = `<div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无全池额度数据</div><div class="empty-sub">添加并启用 Google 账号后自动汇总各模型总池。</div></div>`;
    return;
  }
  const items = models.map(m => {
    const pt = totals[m] || null;
    let used = 0, limit = 0, tokUsed = 0, tokLim = 0, availAccs = 0, reqTier = '';
    const perAcc = [];
    for (const acc of accs) {
      const c = (acc.models || {})[m] || {};
      perAcc.push({ acc, c });
      if (c.supported === false) { if (!reqTier && c.required_tier) reqTier = c.required_tier; continue; }
      used += Number(c.used || 0);
      limit += Number(c.limit || 0);
      tokUsed += Number(c.tokens_used || 0);
      tokLim += Number(c.token_limit || 0);
      if (c.available !== false && acc.enabled && !acc.session_expired) availAccs++;
    }
    let effectiveRem = null;
    let settledEffectiveRem = null;
    let allDailyExhausted = false;
    let nextResetBjtLabel = '';
    if (pt) {
      if (pt.used != null) used = Number(pt.used);
      if (pt.limit != null) limit = Number(pt.limit);
      if (pt.tokens_used != null) tokUsed = Number(pt.tokens_used);
      else if (pt.token_used != null) tokUsed = Number(pt.token_used);
      if (pt.token_limit != null) tokLim = Number(pt.token_limit);
      if (pt.available_accounts != null) availAccs = Number(pt.available_accounts);
      if (pt.effective_remaining != null) effectiveRem = Number(pt.effective_remaining);
      if (pt.settled_effective_remaining != null) settledEffectiveRem = Number(pt.settled_effective_remaining);
      if (pt.all_daily_exhausted === true) allDailyExhausted = true;
      if (pt.next_reset_bjt_label) nextResetBjtLabel = String(pt.next_reset_bjt_label);
    }
    const rem = pt && pt.remaining != null ? Number(pt.remaining) : Math.max(0, limit - used);
    const effRem = effectiveRem != null ? effectiveRem : rem;
    return {
      m, label: labels[m] || m, used, limit, rem, effRem,
      settledEffectiveRem, tokUsed, tokLim, availAccs, reqTier,
      allDailyExhausted, nextResetBjtLabel, perAcc
    };
  });
  const unusedCount = items.filter(x => x.used === 0 && x.limit > 0).length;
  if (bar) {
    bar.classList.toggle('hidden', unusedCount === 0);
    const lbl = document.getElementById('pqUnusedLbl');
    const arr = document.getElementById('pqUnusedArrow');
    if (lbl) lbl.textContent = _ACC_SHOW_UNUSED ? `收起 ${unusedCount} 个未使用的模型` : `展开 ${unusedCount} 个未使用的模型`;
    if (arr) arr.textContent = _ACC_SHOW_UNUSED ? '▾' : '▸';
  }
  const defaultResetBjt = (typeof accPtReset === 'function') ? accPtReset().bjt : '16:00';
  const visible = _ACC_SHOW_UNUSED ? items : items.filter(x => !(x.used === 0 && x.limit > 0));
  host.innerHTML = visible.map(x => {
    const unsupported = x.limit <= 0;
    const reqPct = x.limit > 0 ? Math.min(100, (x.used / x.limit) * 100) : 0;
    const tokPct = x.tokLim > 0 ? Math.min(100, (x.tokUsed / x.tokLim) * 100) : 0;
    const maxPct = Math.max(reqPct, tokPct);
    const reqCls = reqPct >= 95 ? 'err' : (reqPct >= 75 ? 'warn' : '');
    const tokCls = tokPct >= 95 ? 'err' : (tokPct >= 75 ? 'warn' : '');
    let remTxt = '不可用', remCls = 'dim';
    if (unsupported) {
      remTxt = x.reqTier ? `需 ${escHtml(x.reqTier)}` : '不可用';
      remCls = 'dim';
    } else if (x.allDailyExhausted === true) {
      remTxt = `今日物理额度已耗尽 · ${escHtml(x.nextResetBjtLabel || defaultResetBjt)} 刷新`;
      remCls = 'err';
    } else {
      if (x.settledEffectiveRem != null && x.settledEffectiveRem < x.rem) {
        if (x.effRem < x.settledEffectiveRem) {
          remTxt = `有效剩余 ${escHtml(x.effRem)} 次（次数余 ${escHtml(x.rem)} · 受 Token 折算与在途预占）`;
        } else {
          remTxt = `有效剩余 ${escHtml(x.effRem)} 次（次数余 ${escHtml(x.rem)} · 受 Token 木桶折算）`;
        }
      } else if (x.effRem < x.rem) {
        remTxt = `有效剩余 ${escHtml(x.effRem)} 次（次数余 ${escHtml(x.rem)} · 在途预占核减）`;
      } else {
        remTxt = `有效剩余 ${escHtml(x.effRem)} 次`;
      }
      if (maxPct >= 95 || x.effRem <= 0 || x.availAccs <= 0) remCls = 'err';
      else if (maxPct >= 75) remCls = 'warn';
      else remCls = 'ok';
    }
    const exp = _ACC_EXPANDED.has(x.m);
    const accRows = x.perAcc.map(({ acc, c }) => {
      const em = acc.email || acc.name || acc.account_id || '--';
      const t = String(acc.tier || 'Free');
      const tCls = t.toLowerCase().includes('ultra') ? 'b-ultra' : (t.toLowerCase() === 'pro' ? 'b-info' : 'b-dim');
      let st = '';
      if (acc.session_expired) st = '需重登';
      else if (!acc.enabled) st = '已停用';
      else if (c.supported === false) st = '不支持';
      else if (Number(c.cooldown_remaining || 0) > 0) st = `冷却 ${c.cooldown_remaining}s`;
      else st = `${c.used || 0}/${c.limit || 0}${c.token_limit > 0 ? ` · ${fmtTok(c.tokens_used)}/${fmtTok(c.token_limit)}` : ''}`;
      return `<div class="pq-acc-row">
        <div class="pq-acc-left"><span class="badge ${tCls}">${escAttr(t)}</span><span class="pq-acc-email mono" title="${escAttr(em)}">${escAttr(em)}</span></div>
        <span class="pq-acc-stat">${escAttr(st)}</span>
      </div>`;
    }).join('');
    return `<div class="pq-row${exp ? ' expanded' : ''}">
      <button type="button" class="pq-row-btn" data-pq-model="${escAttr(x.m)}" aria-expanded="${exp ? 'true' : 'false'}">
        <div class="pq-top">
          <span class="pq-name mono" title="${escAttr(x.m)}">${escAttr(x.label)}</span>
          <span class="pq-rem-wrap"><span class="pq-rem ${remCls}">${escAttr(remTxt)}</span><svg class="pq-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg></span>
        </div>
        <div class="pq-gauges">
          <div class="pq-gauge">
            <div class="pq-g-lbl"><span>次数</span><b>${x.used} / ${x.limit}</b></div>
            <div class="pq-track"><div class="pq-fill ${reqCls}" style="width:${reqPct.toFixed(1)}%"></div></div>
          </div>
          <div class="pq-gauge">
            <div class="pq-g-lbl"><span>Token</span><b>${fmtTok(x.tokUsed)} / ${fmtTok(x.tokLim)}</b></div>
            <div class="pq-track"><div class="pq-fill ${tokCls}" style="width:${tokPct.toFixed(1)}%"></div></div>
          </div>
        </div>
      </button>
      <div class="pq-detail">${accRows}</div>
    </div>`;
  }).join('');
}
let _POOL_CAP_LAST = { queue_timeout_sec: 45 };
function togglePoolCapacityCard(force) {
  const body = document.getElementById('poolCapBody');
  const btn = document.getElementById('capToggleBtn');
  if (!body || !btn) return;
  const open = typeof force === 'boolean' ? force : body.classList.contains('hidden');
  body.classList.toggle('hidden', !open);
  btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  btn.textContent = open ? '收起' : '展开';
}
function renderPoolCapacity(res) {
  if (!res || typeof res !== 'object') return;
  const c = res.capacity || {};
  const rt = res.runtime || {};
  _POOL_CAP_LAST = Object.assign({ queue_timeout_sec: 45 }, c);
  const setVal = (id, v) => { const el = document.getElementById(id); if (el && v != null) el.value = String(v); };
  setVal('cap_resident_workers', c.resident_workers ?? 2);
  setVal('cap_max_workers', c.max_workers ?? 4);
  setVal('cap_startup_concurrency', c.startup_concurrency ?? 2);
  setVal('cap_per_account_concurrency', c.per_account_concurrency ?? 4);
  setVal('cap_strategy', c.strategy || 'per_model_round_robin');
  setVal('cap_switch_max_retries', c.switch_max_retries ?? 3);
  setVal('cap_quota_exhausted_switch_limit', c.quota_exhausted_switch_limit ?? 0);
  setVal('cap_min_switch_interval_sec', c.min_switch_interval_sec ?? 0);
  const sw = document.getElementById('cap_protect_ultra_tier');
  if (sw) sw.setAttribute('aria-checked', c.protect_ultra_tier === false ? 'false' : 'true');
  const sum = document.getElementById('poolCapSummary');
  if (sum) {
    const maxC = rt.max_concurrent_requests != null ? rt.max_concurrent_requests : '--';
    const actA = rt.active_accounts != null ? rt.active_accounts : '--';
    const inF = rt.in_flight_total != null ? rt.in_flight_total : '--';
    const tz = rt.proxy_timezone || 'Auto';
    sum.textContent = `最多同时处理 ${maxC} 路 · 可用 ${actA} 号 · 在途 ${inF} 路 · 指纹时区 ${tz}`;
  }
  const matSel = document.getElementById('rotatorStrategySel');
  if (matSel && c.strategy) matSel.value = c.strategy;
}
async function loadPoolCapacity() {
  try {
    const r = await api('/__zy/admin/pool-capacity');
    renderPoolCapacity(r);
  } catch {}
}
async function savePoolCapacity() {
  const btn = document.getElementById('capSaveBtn');
  if (btn) btn.disabled = true;
  const clamp = (id, min, max, fb) => {
    const n = Number(document.getElementById(id)?.value);
    if (!Number.isFinite(n)) return fb;
    return Math.max(min, Math.min(max, Math.round(n)));
  };
  const sw = document.getElementById('cap_protect_ultra_tier');
  const payload = {
    resident_workers: clamp('cap_resident_workers', 1, 16, 2),
    max_workers: clamp('cap_max_workers', 1, 24, 4),
    startup_concurrency: clamp('cap_startup_concurrency', 1, 8, 2),
    per_account_concurrency: clamp('cap_per_account_concurrency', 1, 10, 4),
    strategy: document.getElementById('cap_strategy')?.value || 'per_model_round_robin',
    switch_max_retries: clamp('cap_switch_max_retries', 1, 10, 3),
    quota_exhausted_switch_limit: Number(document.getElementById('cap_quota_exhausted_switch_limit')?.value || 0),
    min_switch_interval_sec: Number(document.getElementById('cap_min_switch_interval_sec')?.value || 0),
    queue_timeout_sec: Number(_POOL_CAP_LAST.queue_timeout_sec ?? 45),
    protect_ultra_tier: sw ? sw.getAttribute('aria-checked') === 'true' : true,
  };
  try {
    const r = await api('/__zy/admin/pool-capacity', {
      method: 'PUT', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    renderPoolCapacity(r);
    toast('容量与调度已生效');
  } catch (e) { toast('保存失败: ' + e.message); }
  finally { if (btn) btn.disabled = false; }
}
async function loadAccountsTab() {
  loadPoolCapacity();
  try {
    const d = await api('/__zy/admin/accounts');
    const accs = d.accounts || [];
    let mat = d.matrix || null;
    if (!mat) {
      try { const ov = await api('/__zy/admin/overview'); mat = ov && ov.matrix; } catch {}
    }
    window._ACC_MATRIX = mat || null;
    renderPoolQuotaView(window._ACC_MATRIX);
    renderAccountsPool(d);
  } catch (e) { toast('读取账号池失败: ' + e.message); }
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
    loadAccountsTab();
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
    toast(ACC_ACTION_TOAST[action] ? (model && action === 'clear_cooldown' ? `已清除 ${model} 冷却` : ACC_ACTION_TOAST[action]) : '操作已生效');
    await loadAccountsTab();
  } catch (e) { toast(e.message); }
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
let ACC_BUSY = false;
const ACC_PONG_RESULTS = {};
function escHtml(s) {
  return escAttr(s).replace(/'/g, '&#39;');
}
function accNum(v) { const n = Number(v); return Number.isFinite(n) ? n : 0; }
function accNormState(a) {
  let s = String((a && a.health_state) || '').trim();
  // legacy aliases from older upstream builds: 'verify_required' (需网页验证) / 'login_required'
  if (s === 'verify_required') s = 'verification_required';
  else if (s === 'login_required') s = 'session_expired';
  if (ACC_HEALTH[s]) return s;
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
  const errRaw = o.error ?? o.error_message ?? o.reason ?? (o.ok === false ? o.message : '');
  const err = errRaw ? String(errRaw) : '';
  const ok = !err && (o.ok === true || o.success === true || o.pong === true || /pong/i.test(text));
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
  const r = ACC_PONG_RESULTS[String(id)];
  if (!r) return '';
  if (r.ok) return `<span class="acc-pong ok tnum">PONG${r.latency != null ? ' ' + escHtml(r.latency) + 'ms' : ''}</span>`;
  const msg = String(r.error || '').slice(0, 40);
  return `<span class="acc-pong fail" title="${escHtml(r.error)}">测活失败: ${escHtml(msg)}</span>`;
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
    await loadAccountsTab();
  } catch (e) { toast('测活失败: ' + e.message); }
  finally { if (btn) { btn.disabled = false; btn.textContent = label || '测活'; } }
}
async function probeAccountPong(id) {
  if (!id) return;
  const r = await api(`/__zy/admin/accounts/${encodeURIComponent(id)}/action`, {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ action: 'probe_pong' })
  });
  const res = accPongRecord(id, (r && (r.result && typeof r.result === 'object' ? r.result : r)) || {});
  toast(res && res.ok ? `PONG ${res.latency != null ? res.latency + 'ms' : ''}`.trim() : `测活失败: ${res ? res.error : '未知错误'}`);
  await loadAccountsTab();
}
function accFindById(id) {
  return (ACC_LAST.accounts || []).find(a => String(a.id ?? '') === id) || null;
}
function syncAccActionBar() {
  const a = ACC_SEL ? accFindById(ACC_SEL) : null;
  if (!a) ACC_SEL = '';
  document.querySelectorAll('#accountsContainer .acc-card[data-acc-card]').forEach(el => {
    const on = !!ACC_SEL && el.getAttribute('data-acc-card') === ACC_SEL;
    el.classList.toggle('selected', on);
    el.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const bar = document.getElementById('accActionBar');
  if (bar) bar.classList.toggle('active', !!a);
  const txt = document.getElementById('accSelText');
  if (txt) {
    txt.classList.toggle('hidden', !a);
    const email = a ? String(a.email || '') : '';
    const name = a ? ((a.name && a.name !== 'Google') ? String(a.name) : (email || String(a.id))) : '';
    txt.innerHTML = a ? `已选 <b>${escHtml(name)}</b>` : '';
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
  } catch (err) { toast('测活失败: ' + err.message); }
  finally { ACC_BUSY = false; syncAccActionBar(); }
}
function accPtReset(nowMs) {
  // seconds until the real next 00:00:00 in America/Los_Angeles (PT), DST-aware (23h / 25h switch days)
  const out = { sec: 0, zone: 'PT', bjt: '16:00' };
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
    const nZone = String(nParts.timeZoneName || '');
    out.sec = Math.max(0, Math.round((target - now) / 1000));
    out.zone = parts.timeZoneName || 'PT';
    out.bjt = (nZone === 'PDT' || nZone.includes('-7')) ? '15:00' : '16:00';
  } catch {}
  return out;
}
function accTickCountdowns() {
  const pt = accPtReset();
  const cdEl = document.getElementById('accPtCountdown');
  if (cdEl) { const p2 = n => String(n).padStart(2, '0'); cdEl.textContent = `${p2(Math.floor(pt.sec / 3600))}:${p2(Math.floor((pt.sec % 3600) / 60))}:${p2(pt.sec % 60)}`; }
  const hint = document.getElementById('accPtHint');
  if (hint) hint.textContent = `${pt.zone} · 北京时间 ${pt.bjt}`;
  const now = Date.now() / 1000;
  document.querySelectorAll('#tab-accounts [data-cd-until]').forEach(el => {
    const left = accNum(el.getAttribute('data-cd-until')) - now;
    el.textContent = left > 0 ? accFmtCd(left) : '已恢复';
  });
}
setInterval(() => { if (!document.hidden) accTickCountdowns(); }, 1000);

function renderEmergencyBanner(d, accs) {
  const ban = document.getElementById('regionEmergencyBanner');
  if (!ban) return;
  const on = d && d.region_emergency_stop === true;
  ban.classList.toggle('hidden', !on);
  if (!on) return;
  const reason = document.getElementById('regionEmergencyReason');
  if (reason) reason.innerHTML = d.region_emergency_reason ? `原因：${escHtml(d.region_emergency_reason)}` : '原因：未提供';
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
    if (!counts[st]) return;
    pills.push(`<button type="button" class="acc-hf-pill hs-${st}${ACC_FILTER === st ? ' active' : ''}" data-acc-filter="${st}"><i></i>${ACC_HEALTH[st].label} ${counts[st]}</button>`);
  });
  bar.innerHTML = pills.join('');
}
function accModelCooldownsHtml(a, baseNow) {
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
  const tCls = t.toLowerCase().includes('ultra') ? 'b-ultra' : (t.toLowerCase() === 'pro' ? 'b-info' : 'b-dim');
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
    if (a.restricted_reason) note = `<div class="acc-hs-note hs-restricted">受限原因：${escHtml(a.restricted_reason)}</div>`;
  } else if (hs === 'session_expired') {
    note = '<div class="acc-hs-note hs-session_expired"><b>登录已过期</b>：请重新抓号或刷新 Cookie，普通清冷却无法恢复。</div>';
  } else if (hs === 'verification_required') {
    const why = a.verification_reason || a.restricted_reason || '';
    note = `<div class="acc-hs-note hs-verification_required"><b>需网页验证</b>：去 AI Studio 完成验证后选中此号点「解锁验证」${why ? `<br>${escHtml(why)}` : ''}</div>`;
  } else if (hs === 'region_blocked') {
    note = `<div class="acc-hs-note hs-region_blocked"><b>受全局地区急停阻断</b>${regionStop ? '：解除顶部地区急停后自动恢复' : ''}</div>`;
  }
  const email = String(a.email || '');
  const title = (a.name && a.name !== 'Google') ? String(a.name) : (email || id);
  const sel = id && id === ACC_SEL;
  const authAt = accEpoch(a.last_auth_verified_at);
  const authHtml = authAt
    ? `<span class="acc-auth ok tnum" title="北京时间 ${escHtml(accBjtTime(authAt, true))}">真验权 ${escHtml(accBjtHm(authAt))}</span>`
    : '<span class="acc-auth">未验权</span>';
  const expireWhy = a.session_expired && a.session_expired_reason
    ? `<div class="acc-expire-why">失权原因：${escHtml(a.session_expired_reason)}</div>` : '';
  return `
    <div class="acc-card hs-${hs}${sel ? ' selected' : ''}" data-acc-card="${escHtml(id)}" tabindex="0" role="option" aria-selected="${sel ? 'true' : 'false'}">
      <div class="acc-top">
        <div class="acc-id-row">
          <span class="acc-idx tnum">${idx + 1}</span>
          <span class="acc-title" title="${escHtml(title)}">${escHtml(title)}</span>
          <span class="badge ${tCls}">${escHtml(t)}</span>
        </div>
        <span class="badge ${a.enabled ? 'b-ok' : 'b-dim'}">${a.enabled ? '已启用' : '已停用'}</span>
      </div>
      <div class="row-flex" style="justify-content:space-between; min-width:0;">
        <span class="acc-hs-badge hs-${hs} tnum">${label}${badgeTail}</span>
        <span class="muted mono" style="font-size:0.74rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escHtml(id)}</span>
      </div>
      ${note}
      ${expireWhy}
      <div class="acc-meta-row">${authHtml}${accPongBadgeHtml(id)}</div>
      ${accModelCooldownsHtml(a, base)}
      <div class="email-pill">
        <svg viewBox="0 0 24 24"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/></svg>
        <span class="em-txt mono">${escHtml(email || '邮箱待探测')}</span>
        ${email ? `<button class="icon-btn" type="button" title="复制邮箱" data-acc-action="copy_email" data-acc-email="${escHtml(email)}">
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
  if (!accs.length) {
    box.innerHTML = `
      <div class="card">
        <div class="empty-state">
          <div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div>
          <div class="empty-title">黑猫打盹中 · 暂无 Google 账号</div>
          <div class="empty-sub">添加 Pro 或 Ultra 账号后自动按比例均衡调度，可使用上方「本地抓号」或「导入 Cookie」。</div>
        </div>
      </div>`;
    ACC_SEL = '';
    syncAccActionBar();
    return;
  }
  const shown = accs.map((a, idx) => ({ a, idx })).filter(x => ACC_FILTER === 'all' || accNormState(x.a) === ACC_FILTER);
  box.innerHTML = shown.length
    ? '<div class="acc-grid">' + shown.map(x => accCardHtml(x.a, x.idx, ACC_LAST.region_emergency_stop === true, ACC_LAST.fetchedAt || (Date.now() / 1000))).join('') + '</div>'
    : `<div class="card"><div class="muted tc" style="padding:18px;">没有处于「${ACC_HEALTH[ACC_FILTER] ? escHtml(ACC_HEALTH[ACC_FILTER].label) : escHtml(ACC_FILTER)}」状态的账号</div></div>`;
  if (ACC_SEL && !shown.some(x => String(x.a.id ?? '') === ACC_SEL)) ACC_SEL = '';
  accTickCountdowns();
  syncAccActionBar();
}
function renderAccountsPool(d) {
  const accs = Array.isArray(d && d.accounts) ? d.accounts : [];
  const fetchedAt = Date.now() / 1000;
  ACC_LAST = { accounts: accs, region_emergency_stop: Boolean(d && d.region_emergency_stop), fetchedAt };
  const total = accs.length;
  const counts = {};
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
  if (stats) stats.textContent = `今日调用 ${todayCalls} 次 · 今日 Token ${fmtTok(todayTok)} · 在途并发 ${inFlight}`;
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
  renderAccountCards();
}
function setAccHealthFilter(st) {
  ACC_FILTER = (st === 'all' || ACC_HEALTH[st]) ? st : 'all';
  const counts = {};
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
      const cid = card.getAttribute('data-acc-card') || '';
      ACC_SEL = ACC_SEL === cid ? '' : cid;
      syncAccActionBar();
    }
    return;
  }
  if (t.hasAttribute('data-acc-filter')) { setAccHealthFilter(t.getAttribute('data-acc-filter')); return; }
  const action = t.getAttribute('data-acc-action');
  if (action === 'copy_email') {
    const em = t.getAttribute('data-acc-email') || '';
    if (em && navigator.clipboard) navigator.clipboard.writeText(em).then(() => toast('已复制邮箱')).catch(() => toast('复制失败'));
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
    const cid = card.getAttribute('data-acc-card') || '';
    ACC_SEL = ACC_SEL === cid ? '' : cid;
    syncAccActionBar();
  });
  const bar = document.getElementById('accActionBar');
  if (bar) bar.addEventListener('click', onAccBarClick);
})();
accTickCountdowns();

