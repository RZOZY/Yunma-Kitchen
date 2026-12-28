/* ==================== 1. ACCOUNTS (GGGateway Accounts.kt Card Pattern) ==================== */
var _addAccUserToggled = false;
function setAddAccountSection(open) {
  var sec = document.getElementById('addAccountSection');
  var btn = document.getElementById('addAccountToggle');
  var lbl = document.getElementById('addAccountToggleLbl');
  if (!sec) return;
  /* 独立成面板后常驻展开，避免有号时自动折叠成空卡 */
  if (!btn || sec.closest('.zy-panel')) open = true;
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
/* 账号操作栏仅在账号列表视图显示 */
function syncAccActionBarView() {
  const bar = document.getElementById('accActionBar');
  if (bar) bar.classList.toggle('hidden', _ACC_VIEW !== 'accounts');
}
syncAccActionBarView();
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
  syncAccActionBarView();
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
  const bar = document.getElementById('pqUnusedBar');
  if (!host) return;
  if (!host.dataset.pqBound) {
    host.dataset.pqBound = '1';
    host.addEventListener('click', ev => {
      const btn = ev.target.closest('.pq-row-btn[data-pq-model]');
      if (btn && host.contains(btn)) togglePqExpand(btn.dataset.pqModel);
    });
  }
  const models = (mat && Array.isArray(mat.models)) ? mat.models : [];
  const accs = (mat && Array.isArray(mat.accounts)) ? mat.accounts : [];
  const totals = (mat && mat.pool_totals) || {};
  const labels = (mat && mat.model_labels) || {};
  if (!models.length || (!accs.length && !models.some(m => totals[m]?.all_daily_exhausted === true))) {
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
  const isUnused = x => !x.allDailyExhausted && x.used === 0 && x.limit > 0;
  const unusedCount = items.filter(isUnused).length;
  if (bar) {
    bar.classList.toggle('hidden', unusedCount === 0);
    const lbl = document.getElementById('pqUnusedLbl');
    const arr = document.getElementById('pqUnusedArrow');
    if (lbl) lbl.textContent = _ACC_SHOW_UNUSED ? `收起 ${unusedCount} 个未使用的模型` : `展开 ${unusedCount} 个未使用的模型`;
    if (arr) arr.textContent = _ACC_SHOW_UNUSED ? '▾' : '▸';
  }
  const defaultResetBjt = (typeof accPtReset === 'function') ? accPtReset().bjt : '16:00';
  const visible = _ACC_SHOW_UNUSED ? items : items.filter(x => !isUnused(x));
  host.innerHTML = visible.map(x => {
    const percent = (used, limit) => x.allDailyExhausted ? 100 : (limit > 0 ? Math.min(100, used / limit * 100) : 0);
    const reqPct = percent(x.used, x.limit);
    const tokPct = percent(x.tokUsed, x.tokLim);
    const maxPct = Math.max(reqPct, tokPct);
    const reqCls = reqPct >= 95 ? 'err' : (reqPct >= 75 ? 'warn' : '');
    const tokCls = tokPct >= 95 ? 'err' : (tokPct >= 75 ? 'warn' : '');
    let remTxt = '不可用', remCls = 'dim';
    if (x.allDailyExhausted === true) {
      remTxt = `已触发上游日限额封顶 · ${x.nextResetBjtLabel || defaultResetBjt} 刷新`;
      remCls = 'err';
    } else if (x.limit <= 0) {
      remTxt = x.reqTier ? `需 ${x.reqTier}` : '不可用';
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
  accStrategy.value = capStrategy.value;
  renderCapacitySummary(res.runtime || {});
}
function renderCapacitySummary(rt) {
  const sum = document.getElementById('poolCapSummary');
  if (sum) {
    const maxC = rt.max_concurrent_requests != null ? rt.max_concurrent_requests : '--';
    const actA = rt.active_accounts != null ? rt.active_accounts : '--';
    const inF = rt.in_flight_total != null ? rt.in_flight_total : '--';
    const tz = rt.proxy_timezone || 'Auto';
    sum.textContent = `最多同时处理 ${maxC} 路 · 可用 ${actA} 号 · 在途 ${inF} 路 · 指纹时区 ${tz}`;
  }
}

let _TQ_TIER = 'pro';
let _TQ_EXPANDED = new Set();
function setTierRefTab(tier) {
  _TQ_TIER = ['free', 'pro', 'ultra'].includes(tier) ? tier : 'pro';
  [['tqSegFree', 'free'], ['tqSegPro', 'pro'], ['tqSegUltra', 'ultra']].forEach(([id, k]) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.toggle('active', k === _TQ_TIER);
    el.setAttribute('aria-selected', k === _TQ_TIER ? 'true' : 'false');
  });
  if (window._TIER_REF_DATA) renderTierQuotaPanel(window._TIER_REF_DATA);
}
function toggleTqExpand(id) {
  if (_TQ_EXPANDED.has(id)) _TQ_EXPANDED.delete(id);
  else _TQ_EXPANDED.add(id);
  if (window._TIER_REF_DATA) renderTierQuotaPanel(window._TIER_REF_DATA);
}
function fmtTierQuotaVal(r, tier) {
  const rule = r.editable?.[tier];
  if (rule) {
    return { text: `次数 ${rule.daily_limit.toLocaleString()} · Token ${rule.daily_token_limit.toLocaleString()}`, na: false };
  }
  const obj = r && r.tiers && (r.tiers[tier] ?? r.tiers[tier.toUpperCase()] ?? r.tiers[tier[0].toUpperCase() + tier.slice(1)]);
  if (obj != null) {
    if (typeof obj === 'object') {
      if (obj.supported === false) return { text: '不可用', na: true };
      const lim = obj.limit ?? obj.requests ?? obj.daily_requests;
      const tok = obj.token_limit ?? obj.tokens ?? obj.daily_tokens;
      if (lim == null && tok == null) {
        const s = String(obj.text || obj.label || '').trim();
        return s ? { text: s, na: s === '—' || s === '-' || s === '不可用' } : { text: '未知', na: true };
      }
      const parts = [];
      if (lim != null) parts.push(`次数 ${Number(lim).toLocaleString()}`);
      if (tok != null) parts.push(`Token ${Number(tok).toLocaleString()}`);
      return { text: parts.join(' · '), na: false };
    }
    const s = String(obj).trim();
    if (!s || s === '—' || s === '-') return { text: '不可用', na: true };
    return { text: s, na: false };
  }
  const raw = String((r && r[tier]) ?? '').trim();
  if (!raw || raw === '—' || raw === '-') return { text: '不可用', na: true };
  if (/未知|unknown/i.test(raw)) return { text: '未知', na: true };
  const m = raw.match(/(\d+)\s*次\s*\/\s*([\d.]+\s*[KMGT]?)\s*tok/i);
  if (m) return { text: `次数 ${m[1]} · Token ${m[2]}`, na: false };
  return { text: raw, na: false };
}
function renderTierQuotaPanel(d) {
  const cntBadge = document.getElementById('liveModelCountBadge');
  if (d.live_model_count > 0) {
    cntBadge.textContent = `AI Studio 实时同步 (${d.live_model_count} 个在线模型)`;
    cntBadge.className = 'badge b-primary';
  } else {
    cntBadge.textContent = '配置基准表';
    cntBadge.className = 'badge b-dim';
  }

  const rows = (d && Array.isArray(d.reference_rows)) ? d.reference_rows : [];
  const cntEl = document.getElementById('tqPoolStat');
  const subEl = document.getElementById('tqSubHead');
  const listEl = document.getElementById('tierRefTable');
  if (listEl && !listEl.dataset.tqBound) {
    listEl.dataset.tqBound = '1';
    listEl.addEventListener('click', ev => {
      const btn = ev.target.closest('.tq-row-btn[data-tq-id]');
      if (btn && listEl.contains(btn)) toggleTqExpand(btn.dataset.tqId);
    });
  }
  const tierLabel = _TQ_TIER === 'ultra' ? 'Ultra' : (_TQ_TIER === 'free' ? 'Free' : 'Pro');
  const rawCounts = (d && d.account_tier_counts) || {};
  const totals = (window._ACC_MATRIX && window._ACC_MATRIX.pool_totals) || {};
  const parts = [];
  for (const [k, label] of [['ultra', 'Ultra'], ['pro', 'Pro'], ['free', 'Free']]) {
    const n = Number(rawCounts[k] ?? rawCounts[label] ?? rawCounts[k.toUpperCase()] ?? 0);
    if (n > 0) parts.push(`${label} ×${n}`);
  }
  if (cntEl) cntEl.textContent = parts.length ? `当前号池：${parts.join(' · ')}` : '当前号池：暂无启用账号';
  if (subEl) subEl.textContent = `${tierLabel} · ${rows.length} 个模型`;
  if (!listEl) return;
  if (!rows.length) {
    listEl.innerHTML = `<div class="muted tc" style="padding:18px 10px;">暂无模型配额基准</div>`;
    return;
  }
  listEl.innerHTML = rows.map(r => {
    const id = String(r.model_id || r.family || '');
    const exp = _TQ_EXPANDED.has(id);
    const cur = fmtTierQuotaVal(r, _TQ_TIER);
    const fVal = fmtTierQuotaVal(r, 'free').text;
    const pVal = fmtTierQuotaVal(r, 'pro').text;
    const uVal = fmtTierQuotaVal(r, 'ultra').text;
    const dotCls = r.live_discovered === false ? 'tq-dot off' : 'tq-dot';
    const rawId = String(id || '').replace(/^pg-/, '');
    const accPt = totals[id] || totals[rawId] || totals[r.upstream_id] || null;
    const lotPt = window._LOT_POOL_MAP?.[id] || window._LOT_POOL_MAP?.[rawId];
    let dualInfo = '';
    const eff = accPt?.effective_remaining ?? lotPt?.effective_remaining ?? accPt?.remaining ?? lotPt?.remaining ?? null;
    const tokU = accPt ? (accPt.tokens_used != null ? accPt.tokens_used : accPt.token_used) : null;
    const tokL = accPt ? accPt.token_limit : null;
    const tokStr = (tokL != null && tokL > 0) ? ` · Token ${fmtTok(tokU || 0)}/${fmtTok(tokL)}` : '';
    const commVal = (lotPt && lotPt.outstanding_committed != null) ? lotPt.outstanding_committed : (accPt && accPt.outstanding_committed != null ? accPt.outstanding_committed : null);
    const commStr = (commVal != null) ? ` · 在途承诺 ${commVal} 票` : '';
    const slotVal = (lotPt && lotPt.active_reserved_slots != null) ? ` · 物理槽位 ${lotPt.active_reserved_slots}` : '';
    const idleVal = (lotPt && lotPt.idle_unspent_grants != null) ? ` · 闲置未用 ${lotPt.idle_unspent_grants} 票` : '';
    if (eff != null) {
      dualInfo = `<span>号池双木桶：<b>有效余 ${escHtml(eff)} 次${escHtml(tokStr)}${escHtml(commStr)}${escHtml(slotVal)}${escHtml(idleVal)}</b></span>`;
    }
    return `<div class="tq-item${exp ? ' expanded' : ''}">
      <button type="button" class="tq-row-btn" data-tq-id="${escAttr(id)}" aria-expanded="${exp ? 'true' : 'false'}">
        <div class="tq-main">
          <div class="tq-name-line">
            <span class="${dotCls}" title="${r.live_discovered === false ? '未在线发现' : '在线'}"></span>
            <span class="tq-name mono" title="${escAttr(id)}">${escAttr(id)}</span>
          </div>
          <div class="tq-val${cur.na ? ' na' : ''}">${escAttr(cur.text)}</div>
        </div>
        <svg class="tq-arrow" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>
      </button>
      <div class="tq-detail">
        <div class="tq-meta-line">
          <span>思考档位：<b>${escAttr(r.thinking_levels || '--')}</b></span>
          ${dualInfo}
          ${r.upstream_id ? `<span>上游 ID：<b class="mono">${escAttr(r.upstream_id)}</b></span>` : ''}
          ${r.min_tier ? `<span>最低门槛：<b>${escAttr(r.min_tier)}</b></span>` : ''}
        </div>
        <div class="tq-tier-grid">
          <div class="tq-tier-box"><div class="k">Free</div><div class="v">${escAttr(fVal)}</div></div>
          <div class="tq-tier-box"><div class="k">Pro</div><div class="v">${escAttr(pVal)}</div></div>
          <div class="tq-tier-box"><div class="k">Ultra</div><div class="v">${escAttr(uVal)}</div></div>
        </div>
      </div>
    </div>`;
  }).join('');
}

const TQ_MODELS = [
  { key: 'carbon', id: 'gemini-4-carbon', label: '4C', tiers: ['ultra'] },
  { key: 'neon', id: 'gemini-4-neon', label: '4N', tiers: ['pro', 'ultra'] },
  { key: 'pro', id: 'gemini-3.1-pro-preview', label: '3.1-Pro', tiers: ['pro', 'ultra'] },
];
const TICKET_UNIT_RULES = [
  { prefix: 'carbon', label: 'Carbon (4C)' },
  { prefix: 'neon_pro', label: 'Neon & Pro' },
];
function tierReferenceRow(data, model) {
  return data.reference_rows.find(row => {
    const id = String(row.upstream_id || row.model_id || row.family || '').replace(/^pg-/, '');
    return id === model.id || id === model.key;
  });
}
// tier-reference 可能包含回退值，只用于展示。编辑框只接受 tier-quotas 的完整配置。
function fillAccountLimits(data, settings, editableQuotas) {
  const fields = {};
  for (const model of TQ_MODELS) {
    for (const tier of model.tiers) {
      for (const key of ['daily_limit', 'daily_token_limit']) {
        const value = editableQuotas?.[model.key]?.[tier]?.[key];
        const [min, max] = key === 'daily_limit' ? [1, 100000] : [100000, 1000000000];
        if (!Number.isSafeInteger(value) || value < min || value > max) {
          throw new Error(`${model.label} ${tier} 理论上限缺失或无效，已禁用保存，请刷新重试`);
        }
        fields[`tq_${model.key}_${tier}_${key}`] = value;
      }
    }
  }
  for (const {prefix, label} of TICKET_UNIT_RULES) {
    for (const key of [prefix + '_ticket_tokens', prefix + '_hard_max']) {
      if (settings[key] == null) throw new Error(`${label} 输入限制缺失`);
      fields['set_' + key] = settings[key];
    }
  }
  for (const [id, value] of Object.entries(fields)) document.getElementById(id).value = value;
  window._TIER_REF_DATA = data;
  renderTierQuotaPanel(data);
  window._TIER_QUOTAS_AUTHORITATIVE = editableQuotas;
  syncTicketUnitUi();
}

// 读取表单上的上下限，禁止对越界草稿静默取整或截断。
function accountNumber(id) {
  const el = document.getElementById(id);
  const value = Number(el.value);
  const valid = el.value !== '' && Number.isSafeInteger(value) &&
    (!el.min || value >= Number(el.min)) && (!el.max || value <= Number(el.max));
  el.setAttribute('aria-invalid', String(!valid));
  return valid ? value : null;
}
function readPoolCapacity() {
  const capacity = {
    strategy: document.getElementById('cap_strategy').value,
    queue_timeout_sec: Number(_POOL_CAP_LAST.queue_timeout_sec ?? 45),
    protect_ultra_tier: document.getElementById('cap_protect_ultra_tier').getAttribute('aria-checked') === 'true',
  };
  for (const key of ['resident_workers', 'max_workers', 'startup_concurrency', 'per_account_concurrency',
    'switch_max_retries', 'quota_exhausted_switch_limit', 'min_switch_interval_sec']) {
    const id = 'cap_' + key;
    capacity[key] = accountNumber(id);
    if (capacity[key] === null) {
      const el = document.getElementById(id);
      const label = el.labels[0].textContent;
      throw new Error(el.min ? `${label}须为 ${el.min} 至 ${el.max} 的整数` : `请选择${label}`);
    }
  }
  if (!capacity.strategy) throw new Error('请选择调度策略');
  if (capacity.resident_workers > capacity.max_workers) throw new Error('常驻 Worker 不能超过峰值 Worker');
  return capacity;
}

function readTierQuotas() {
  const editable_quotas = {};
  const benchmarks = { carbon: [], neon_pro: [] };
  let error = '';
  for (const {key, label, tiers} of TQ_MODELS) {
    editable_quotas[key] = {};
    for (const tier of tiers) {
      const id = `tq_${key}_${tier}_`;
      const daily_limit = accountNumber(id + 'daily_limit');
      const daily_token_limit = accountNumber(id + 'daily_token_limit');
      editable_quotas[key][tier] = { daily_limit, daily_token_limit };
      if (!daily_limit || !daily_token_limit) {
        const hint = !daily_limit ? '每日次数须为 1 至 100,000 的整数' : '每日 Token 须为 100,000 至 1,000,000,000 的整数';
        error ||= `${label} ${tier === 'ultra' ? 'Ultra' : 'Pro'} ${hint}`;
      }
      const bm = daily_limit && daily_token_limit ? Math.floor(daily_token_limit / daily_limit) : 0;
      benchmarks[key === 'carbon' ? 'carbon' : 'neon_pro'].push(bm);
    }
  }
  return { editable_quotas, benchmarks, error };
}

// 提示和提交读取同一份草稿，避免沿用保存前的单票基准。
function syncTicketUnitUi() {
  if (!window._TIER_QUOTAS_AUTHORITATIVE) return;
  const quotas = readTierQuotas();
  const settings = {};
  const pending_ticket_tokens = {};
  let error = '';
  const hints = TICKET_UNIT_RULES.map(({prefix, label}) => {
    const max = Math.min(...quotas.benchmarks[prefix]);
    const ticketKey = prefix + '_ticket_tokens';
    const hardKey = prefix + '_hard_max';
    const ticket = document.getElementById('set_' + ticketKey);
    const hardInput = document.getElementById('set_' + hardKey);
    ticket.max = max ? String(max) : '';
    const unit = accountNumber(ticket.id);
    const hard = accountNumber(hardInput.id);
    pending_ticket_tokens[ticketKey] = unit;
    settings[ticketKey] = unit;
    settings[hardKey] = hard;
    let issue = '';
    if (!max) issue = '请先修正理论上限';
    else if (max < 10000) issue = '单次基准不足 10,000 Token，请调整理论上限';
    else if (unit === null) issue = `单票当量须为 10,000 至 ${max.toLocaleString()} 的整数`;
    else if (hard === null) issue = '输入硬上限须为 10,001 至 2,147,483,647 的整数';
    else if (unit >= hard) {
      issue = '输入硬上限须大于单票当量';
      hardInput.setAttribute('aria-invalid', 'true');
    }
    const title = `${escAttr(label)} · 单票上限 ${max ? max.toLocaleString() : '--'} Token`;
    if (issue) {
      error ||= `${label} ${issue}`;
      return `<div style="color:var(--err);">${title} · ${escAttr(issue)}</div>`;
    }
    const step = n => (unit * n).toLocaleString();
    return `<div>${title} · 总量 &le; ${step(1)} 扣 1 票 · &le; ${step(2)} 扣 2 票 · &le; ${step(3)} 扣 3 票，依此类推</div>`;
  });
  document.getElementById('ticketUnitLadder').innerHTML = hints.join('');
  return { quotas, settings, pending_ticket_tokens, error };
}
document.getElementById('tierQuotaEditor').addEventListener('input', syncTicketUnitUi);

/* 账号蓄池页静态控件的事件委托：只认显式白名单动作。
   调度策略下拉框 #rotatorStrategySel 由 accounts.js 的 accStrategy.onchange 独占处理，此处不得再接，否则会重复提交 */
document.addEventListener('click', e => {
  const btn = e.target && e.target.closest ? e.target.closest('[data-acct-action]') : null;
  if (!btn || btn.disabled) return;
  switch (btn.dataset.acctAction) {
    case 'probe-all': probeAllAccountsPong(); break;
    case 'switch-toggle': btn.setAttribute('aria-checked', btn.getAttribute('aria-checked') === 'true' ? 'false' : 'true'); break;
    case 'local-bat-download': toast('下载完成，双击 yunma-kitchen-local-login.bat 登录即可'); break;
    case 'local-guide-open': openModal('modalLocalGuide'); break;
    case 'import-open': openModal('modalImportAcc'); break;
    case 'tier-tab': setTierRefTab(btn.dataset.acctTier); break;
    case 'view-tab': setAccountsView(btn.dataset.acctView); break;
    case 'unused-toggle': toggleUnusedQuotaModels(); break;
  }
});
document.addEventListener('input', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-acct-input]') : null;
  if (!el) return;
  switch (el.dataset.acctInput) {
    case 'ticket-unit': syncTicketUnitUi(); break;
  }
});
