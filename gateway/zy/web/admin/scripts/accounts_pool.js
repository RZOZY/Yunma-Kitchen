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
/* 主力模型固定排在水位看板最前；矩阵键可能带或不带 pg- 前缀 */
const ACC_POOL_MODELS = ['pg-gemini-4-carbon', 'pg-gemini-4-neon', 'pg-gemini-helium'];
function accPoolModelRank(m) {
  const i = ACC_POOL_MODELS.indexOf('pg-' + String(m || '').replace(/^pg-/, ''));
  return i < 0 ? ACC_POOL_MODELS.length : i;
}
/* 缺失或非法数值返回 null，避免把未知当成 0 */
function accNumOrNull(v) {
  if (v == null || v === '') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}
function accFmtLevel(v) {
  const n = accNumOrNull(v);
  if (n == null) return '--';
  return Number.isInteger(n) ? String(n) : n.toFixed(1);
}
function accFmtWan(v) {
  const n = accNumOrNull(v);
  if (n == null || n <= 0) return '';
  return n >= 1e4 ? `${(n / 1e4).toFixed(1).replace(/\.0$/, '')} 万` : String(Math.round(n));
}
/* 在途车道占用：4C / 非4C / 单号上限；上游未提供 lanes 时返回空串 */
function accLaneText(lanes) {
  if (!lanes || typeof lanes !== 'object') return '';
  return `4C ${accNum(lanes.active_carbon)} · 非4C ${accNum(lanes.active_non_carbon)} / ${accNum(lanes.limit) || 3}`;
}
/* 邮箱前缀脱敏：文本中的每个 local@domain 独立脱敏（含逗号/括号相邻），保留前 2 位（<=2 位保留 1 位）；独立长数字 ID 整体遮蔽 */
function accMaskEmail(raw) {
  return String(raw ?? '').replace(
    /([A-Za-z0-9._%+-]+)@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)/g,
    (_, local, domain) => `${local.slice(0, local.length <= 2 ? 1 : 2)}***@${domain}`
  ).replace(/\b\d{15,22}\b/g, '已脱敏');
}
/* 服务端原因文案或名称可能夹带内部 ID：逐一遮蔽账号 ID（含短标识边界匹配）及通用内部标识形态 */
function accScrubId(text, id) {
  let s = String(text ?? '');
  const raw = String(id ?? '').trim();
  const key = raw.replace(/\.json$/i, '');
  const tokens = [...new Set([raw, key].filter(t => t && !t.includes('@')))].sort((a, b) => b.length - a.length);
  for (const tok of tokens) {
    if (s.trim() === tok) { s = '已脱敏'; break; }
    if (tok.length >= 6) {
      s = s.split(tok).join('已脱敏');
    } else {
      const esc = tok.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      s = s.replace(new RegExp(`(^|[^A-Za-z0-9_])${esc}(?=$|[^A-Za-z0-9_])`, 'g'), '$1已脱敏');
    }
  }
  s = s.replace(/(^|[^A-Za-z0-9_])(?:acc|acct|account)[_-][A-Za-z0-9._-]+/gi, '$1已脱敏')
    .replace(/\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b/gi, '已脱敏')
    .replace(/(^|[^A-Za-z0-9._-])[A-Za-z0-9._-]+\.json(?=$|[^A-Za-z0-9_-])/gi, '$1已脱敏');
  return accMaskEmail(s);
}
/* 是否形似内部账号标识：纯数字、长数字 ID、UUID、.json 文件名、acc_ 类前缀，或与账号自身的非邮箱 ID 相同 */
function accIsRawId(val, rawId) {
  const s = String(val ?? '').trim();
  if (!s) return false;
  const raw = String(rawId ?? '').trim();
  return /^\d{6,}$/.test(s) || /\d{15,22}/.test(s)
    || /[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}/i.test(s)
    || /\.json$/i.test(s) || /^(?:acc|acct|account)[_-]/i.test(s)
    || (s === raw && !raw.includes('@'));
}
/* 账号对外展示名：名称（先清除内嵌内部 ID） > 脱敏邮箱 > 不透明编号，任何情况下都不返回原始 ID */
function accDisplayLabel(acc, idx) {
  const a = acc || {};
  const rawId = String(a.id ?? a.account_id ?? '');
  const rawName = String(a.name ?? '').trim();
  if (rawName && rawName !== 'Google' && !accIsRawId(rawName, rawId)) {
    const scrubbed = accScrubId(rawName, rawId);
    const residue = scrubbed.replace(/已脱敏/g, '').replace(/Google/gi, '').replace(/[\s()（）\[\]【】·:：,，_-]+/g, '');
    if (residue) return scrubbed;
  }
  const email = String(a.email ?? '').trim();
  if (email.includes('@')) return accMaskEmail(email);
  if (typeof accKeyFor === 'function' && rawId) return '账号 #' + accKeyFor(rawId).replace(/^k_/, '');
  return Number.isInteger(idx) ? '账号 #' + (idx + 1) : '未命名账号';
}
function accOpaqueRef(id, idx) {
  return '编号 #' + (Number.isInteger(idx) ? idx + 1
    : (typeof accKeyFor === 'function' && id ? accKeyFor(id).replace(/^k_/, '') : '--'));
}
function accModelKey(m) { return String(m || '').replace(/^pg-/, ''); }
function accTierKey(t) {
  const s = String(t || '').toLowerCase();
  return s.includes('ultra') ? 'ultra' : (s === 'pro' ? 'pro' : 'free');
}
function accTierCls(t) { return { ultra: 'b-ultra', pro: 'b-info', free: 'b-dim' }[accTierKey(t)]; }
/* 账号列表接口不一定带车道与对账字段，按账号 id 从矩阵补齐 */
function accMatrixAccount(id) {
  const key = String(id ?? '').replace(/\.json$/, '');
  const accs = window._ACC_MATRIX && window._ACC_MATRIX.accounts;
  if (!key || !Array.isArray(accs)) return null;
  return accs.find(x => x && String(x.account_id ?? x.id ?? '').replace(/\.json$/, '') === key) || null;
}
/* 3 格物理车道胶囊；缺少 lanes 时退回 in_flight，两者都没有则显示未知 */
function accLaneCapsuleHtml(lanes, inFlight) {
  const has = lanes && typeof lanes === 'object';
  const limit = has ? (accNum(lanes.limit) || 3) : 3;
  const known = has || accNumOrNull(inFlight) != null;
  const cells = [];
  if (has) {
    for (let i = 0; i < accNum(lanes.active_carbon); i++) cells.push(['4C', 'is-4c']);
    for (let i = 0; i < accNum(lanes.active_non_carbon); i++) cells.push(['常规', 'is-reg']);
  } else {
    for (let i = 0; i < accNum(inFlight); i++) cells.push(['在途', 'is-reg']);
  }
  const slots = [0, 1, 2].map(i => cells[i] || (!known ? ['--', 'is-off'] : (i < limit ? ['闲', ''] : ['--', 'is-off'])));
  const desc = slots.map(([txt], i) => `槽${i + 1} ${txt}`).join('，');
  return `<span class="lane-caps" role="img" aria-label="${escAttr(desc)}" title="${escAttr(accLaneText(lanes) || desc)}">${slots.map(([txt, cls]) => `<i class="lane-slot ${cls}">${txt}</i>`).join('')}</span>`;
}
const ACC_RECONCILE = {
  downgraded: { label: '自动降级', cls: 'b-warn' },
  upgraded: { label: '自动升档', cls: 'b-ok' },
  pending: { label: '待对账', cls: 'b-dim' },
  failed: { label: '对账未果', cls: 'b-warn' },
};
function accReconcileKind(raw) {
  const s = String(raw || '').toLowerCase();
  if (s.includes('downgrad')) return 'downgraded';
  if (s.includes('upgrad')) return 'upgraded';
  if (/fail|error|timeout|blocked/.test(s)) return 'failed';
  if (/pending|unknown|uncertain|unconfirmed/.test(s)) return 'pending';
  return '';
}
/* 档位对账徽标：状态优先，其次对账时间，最后退回真验权时间 */
function accTierReconcileHtml(acc) {
  const at = accEpoch(acc.tier_checked_at);
  const auth = accEpoch(acc.last_auth_verified_at);
  const kind = accReconcileKind(acc.tier_reconcile_status);
  const tip = at ? `对账于北京时间 ${accBjtTime(at, true)}` : '尚无对账时间';
  const badge = (cls, label) => `<span class="badge tnum ${cls}" title="${escAttr(tip)}">${escHtml(label)}</span>`;
  if (kind) return badge(ACC_RECONCILE[kind].cls, ACC_RECONCILE[kind].label + (at ? ` ${accBjtHm(at)}` : ''));
  if (at) return badge('b-ok', `已对账 ${accBjtHm(at)}`);
  if (acc.tier_reconcile_status) return badge('b-ok', '已对账');
  if (auth) return `<span class="badge tnum b-dim" title="${escAttr(`验权于北京时间 ${accBjtTime(auth, true)}`)}">真验权 ${escHtml(accBjtHm(auth))}</span>`;
  return badge(ACC_RECONCILE.pending.cls, ACC_RECONCILE.pending.label);
}
/* 汇总某账号仍生效的模型级隔离，同一模型取较晚的解除时间 */
function accModelLocks(a, mx, baseNow) {
  const now = Date.now() / 1000;
  const out = new Map();
  const take = (src, base) => {
    if (!src || typeof src !== 'object') return;
    Object.keys(src).forEach(model => {
      const rem = accNum(src[model] && src[model].model_locked_remaining);
      const until = rem > 0 ? base + rem : 0;
      const key = accModelKey(model);
      if (until > now && until > (out.get(key)?.until || 0)) out.set(key, { model, until });
    });
  };
  take(a && a.model_cooldowns, baseNow || now);
  take(mx && mx.models, window._ACC_MATRIX_AT || now);
  return [...out.values()];
}
/* 单账号 × 单模型状态：账号级异常优先，其次模型冷却与耗尽 */
function accPoolCellStatus(acc, c, rem, tokRem) {
  const hs = accNormState(acc);
  if (hs !== 'healthy' && hs !== 'cooldown') return { cls: 'err', html: escHtml(ACC_HEALTH[hs].label) };
  if (c.supported === false) return { cls: '', html: c.required_tier ? `需 ${escHtml(c.required_tier)}` : '不支持' };
  const cd = accNum(c.cooldown_remaining) || (hs === 'cooldown' ? accNum(acc.cooldown_remaining) : 0);
  const lock = accNum(c.model_locked_remaining);
  const timer = (label, sec) => {
    const until = (window._ACC_MATRIX_AT || Date.now() / 1000) + sec;
    const left = until - Date.now() / 1000;
    return `${label} <b data-cd-until="${until.toFixed(0)}">${left > 0 ? accFmtCd(left) : '已恢复'}</b>`;
  };
  /* cooldown_remaining 已含隔离时长，仅当冷却明显更长时才并列显示 */
  if (lock > 0) return { cls: 'warn', html: timer('模型隔离', lock) + (cd > lock + 2 ? ` · ${timer('冷却', cd)}` : '') };
  if (cd > 0) return { cls: 'warn', html: timer('冷却', cd) };
  if (hs === 'cooldown') return { cls: 'warn', html: escHtml(ACC_HEALTH.cooldown.label) };
  if (rem === 0 || tokRem === 0) return { cls: 'err', html: '已耗尽' };
  if (c.available === false || (rem == null && tokRem == null)) return { cls: 'warn', html: '不可用' };
  return { cls: 'ok', html: escHtml(ACC_HEALTH.healthy.label) };
}
function accPoolAccRowHtml(acc, c) {
  const em = accDisplayLabel(acc);
  const t = String(acc.tier || 'Free');
  const limit = accNum(c.limit);
  const tokLim = accNum(c.token_limit);
  const rem = limit > 0 ? Math.max(0, accNumOrNull(c.remaining) ?? limit - accNum(c.used)) : null;
  const tokRem = tokLim > 0 ? Math.max(0, accNumOrNull(c.tokens_remaining) ?? tokLim - accNum(c.tokens_used)) : null;
  const level = accNumOrNull(c.water_level_h) ?? accNumOrNull(c.effective_remaining);
  const parts = [];
  if (c.supported !== false) {
    if (rem != null) parts.push(`<span>次数余 <b>${escHtml(rem)} / ${escHtml(limit)}</b></span>`);
    if (tokRem != null) parts.push(`<span>Token 余 <b>${fmtTok(tokRem)} / ${fmtTok(tokLim)}</b></span>`);
    if (level != null) parts.push(`<span>水位 <b>${accFmtLevel(level)}</b></span>`);
  }
  const st = accPoolCellStatus(acc, c, rem, tokRem);
  parts.push(`<span class="${st.cls}">${st.html}</span>`);
  return `<div class="pq-acc-row">
        <div class="pq-acc-left"><span class="badge ${accTierCls(t)}">${escHtml(t)}</span><span class="pq-acc-email mono" title="${escHtml(em)}">${escHtml(em)}</span></div>
        ${accLaneCapsuleHtml(acc.lanes, acc.in_flight)}
        <div class="pq-acc-stat">${accTierReconcileHtml(acc)}${parts.join('')}</div>
      </div>`;
}
/* 主力模型短板轴；上游未给出时按等效可用次数推断，相差一成以内视为均衡 */
const ACC_NECK = {
  requests: { label: '次数受限', cls: 'b-primary' },
  tokens: { label: 'Token 受限', cls: 'b-primary' },
  balanced: { label: '双轴均衡', cls: 'b-ok' },
  exhausted: { label: '已耗尽', cls: 'b-err' },
};
function accNeckAxis(x, raw) {
  if (x.exhausted) return 'exhausted';
  const given = String(raw || '').toLowerCase();
  if (Object.hasOwn(ACC_NECK, given)) return given;
  const hasReq = x.limit > 0, hasTok = x.tokLim > 0;
  if (!hasReq && !hasTok) return '';
  if ((hasReq && x.rem <= 0) || (hasTok && x.tokRem <= 0)) return 'exhausted';
  if (!hasTok) return 'requests';
  if (!hasReq) return 'tokens';
  const bm = x.benchmarkTokens;
  const req = bm > 0 ? x.rem : x.rem / x.limit;
  const tok = bm > 0 ? x.tokRem / bm : x.tokRem / x.tokLim;
  if (Math.abs(req - tok) <= Math.max(req, tok) * 0.1) return 'balanced';
  return req < tok ? 'requests' : 'tokens';
}
function accBenchmarkSource(src, count) {
  const n = accNumOrNull(count);
  switch (String(src || '').toLowerCase()) {
    case 'live': return { label: n != null ? `今日实测 ${n} 笔` : '今日实测', cls: 'b-ok' };
    case 'prior_blend': return { label: '跨日先验过渡', cls: 'b-info' };
    case 'cold_default': return { label: '理论基准冷启', cls: 'b-dim' };
    default: return null;
  }
}
/* 只读二维水位看板：次数余量、Token 余量、二维水位 H 与池级滑动基准 */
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
  const models = (mat && Array.isArray(mat.models)) ? mat.models.slice().sort((a, b) => accPoolModelRank(a) - accPoolModelRank(b)) : [];
  const accs = (mat && Array.isArray(mat.accounts)) ? mat.accounts : [];
  const totals = (mat && mat.pool_totals) || {};
  const labels = (mat && mat.model_labels) || {};
  if (!models.length || (!accs.length && !models.some(m => totals[m]?.all_daily_exhausted === true))) {
    if (bar) bar.classList.add('hidden');
    host.innerHTML = `<div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无全池额度数据</div><div class="empty-sub">添加并启用 Google 账号后自动汇总各模型总池。</div></div>`;
    return;
  }
  const items = models.map(m => {
    const pt = totals[m] || {};
    let used = 0, limit = 0, tokUsed = 0, tokLim = 0, availAccs = 0, reqTier = '';
    const perAcc = [];
    for (const acc of accs) {
      const c = (acc.models || {})[m] || {};
      perAcc.push({ acc, c });
      if (c.supported === false) { if (!reqTier && c.required_tier) reqTier = c.required_tier; continue; }
      used += accNum(c.used);
      limit += accNum(c.limit);
      tokUsed += accNum(c.tokens_used);
      tokLim += accNum(c.token_limit);
      if (c.available !== false && acc.enabled && !acc.session_expired) availAccs++;
    }
    used = accNumOrNull(pt.used) ?? used;
    limit = accNumOrNull(pt.limit) ?? limit;
    tokUsed = accNumOrNull(pt.tokens_used) ?? accNumOrNull(pt.token_used) ?? tokUsed;
    tokLim = accNumOrNull(pt.token_limit) ?? tokLim;
    availAccs = accNumOrNull(pt.available_accounts) ?? availAccs;
    const exhausted = pt.all_daily_exhausted === true;
    /* 封顶只影响水位与短板轴，次数与 Token 余量按各自上报值保留 */
    const rem = Math.max(0, accNumOrNull(pt.remaining) ?? limit - used);
    const tokRem = Math.max(0, accNumOrNull(pt.tokens_remaining) ?? tokLim - tokUsed);
    const effRem = accNumOrNull(pt.effective_remaining);
    const item = {
      m, flagship: accPoolModelRank(m) < ACC_POOL_MODELS.length, label: labels[m] || m, used, limit, rem, tokUsed, tokLim, tokRem, effRem, availAccs, reqTier, exhausted, perAcc,
      level: exhausted ? 0 : (accNumOrNull(pt.water_level_h) ?? effRem ?? rem),
      benchmark: accFmtWan(pt.sliding_benchmark_tokens),
      benchmarkTokens: accNum(pt.sliding_benchmark_tokens),
      source: accBenchmarkSource(pt.benchmark_source, pt.benchmark_sample_count),
      dual: accModelKey(m) === 'gemini-4-carbon' ? accDualText(pt.carbon_dual_active, pt.carbon_dual_max) : '',
      resetLabel: pt.next_reset_bjt_label ? String(pt.next_reset_bjt_label) : '',
    };
    item.neck = item.flagship ? accNeckAxis(item, pt.bottleneck_axis) : '';
    return item;
  });
  const isUnused = x => !x.exhausted && x.used === 0 && x.limit > 0;
  const unusedCount = items.filter(isUnused).length;
  if (bar) {
    bar.classList.toggle('hidden', unusedCount === 0);
    const lbl = document.getElementById('pqUnusedLbl');
    const arr = document.getElementById('pqUnusedArrow');
    if (lbl) lbl.textContent = _ACC_SHOW_UNUSED ? `收起 ${unusedCount} 个未使用的模型` : `展开 ${unusedCount} 个未使用的模型`;
    if (arr) arr.textContent = _ACC_SHOW_UNUSED ? '▾' : '▸';
  }
  const visible = _ACC_SHOW_UNUSED ? items : items.filter(x => !isUnused(x));
  /* 进度条表示剩余比例，与「余」数值同向；上限未知时为 null，不参与告警着色 */
  const remPct = (rem, limit) => limit > 0 ? Math.max(0, Math.min(100, rem / limit * 100)) : null;
  const pctCls = pct => pct == null ? '' : (pct <= 5 ? 'err' : (pct <= 25 ? 'warn' : ''));
  const gauge = (name, pct, txt, tip, neck) => `<div class="pq-gauge${neck ? ' is-neck' : ''}" title="${escHtml(tip)}">
            <div class="pq-g-lbl"><span>${name}</span><b>${escHtml(txt)}</b></div>
            <div class="pq-track"><div class="pq-fill ${pctCls(pct)}" style="width:${(pct ?? 0).toFixed(1)}%"></div></div>
          </div>`;
  host.innerHTML = visible.map(x => {
    const reqPct = remPct(x.rem, x.limit);
    const tokPct = remPct(x.tokRem, x.tokLim);
    let remTxt, remCls = 'dim';
    if (x.exhausted) {
      remTxt = `已触发上游日限额封顶 · ${x.resetLabel || accPtReset().bjt} 刷新`;
      remCls = 'err';
    } else if (x.limit <= 0) {
      remTxt = x.reqTier ? `需 ${x.reqTier}` : '不可用';
    } else {
      remTxt = `水位 ${accFmtLevel(x.level)}`;
      const worst = [pctCls(reqPct), pctCls(tokPct)];
      if (worst.includes('err') || x.level <= 0 || x.availAccs <= 0) remCls = 'err';
      else remCls = worst.includes('warn') ? 'warn' : 'ok';
    }
    const meta = [];
    const tags = [];
    if (x.flagship) {
      /* 封顶说明较长，主力卡移到独立一行，标题行只留水位 */
      if (x.exhausted) meta.push(remTxt);
      if (x.exhausted || x.limit > 0) remTxt = `水位 H ${accFmtLevel(x.exhausted ? 0 : x.level)}`;
      if (x.neck) tags.push(`<span class="badge pq-neck ${ACC_NECK[x.neck].cls}">${ACC_NECK[x.neck].label}</span>`);
      if (x.dual) tags.push(`<span class="badge b-ultra">双槽 ${escHtml(x.dual)}</span>`);
      if (x.source) tags.push(`<span class="badge ${x.source.cls}">${escHtml(x.source.label)}</span>`);
      meta.push(`P75 标尺 ${x.benchmark || '--'}`);
    } else if (x.benchmark) meta.push(`基准 ${x.benchmark}`);
    if (!x.exhausted && x.limit > 0) {
      if (x.effRem != null && x.effRem !== x.level) meta.push(`有效剩余 ${accFmtLevel(x.effRem)} 次`);
      meta.push(`可用 ${x.availAccs} 号`);
    }
    const exp = _ACC_EXPANDED.has(x.m);
    return `<div class="pq-row${x.flagship ? ' is-flagship' : ''}${exp ? ' expanded' : ''}">
      <button type="button" class="pq-row-btn" data-pq-model="${escHtml(x.m)}" aria-expanded="${exp ? 'true' : 'false'}">
        <div class="pq-top">
          <span class="pq-name mono" title="${escHtml(x.m)}">${escHtml(x.label)}</span>
          <span class="pq-rem-wrap"><span class="pq-rem ${remCls}">${escHtml(remTxt)}</span><svg class="pq-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg></span>
        </div>
        ${tags.length ? `<div class="pq-tags">${tags.join('')}</div>` : ''}
        <div class="pq-gauges">
          ${gauge('次数余', reqPct, x.limit > 0 ? `${x.rem} / ${x.limit}` : '--', `已用 ${x.used} / ${x.limit}`, x.neck === 'requests')}
          ${gauge('Token 余', tokPct, x.tokLim > 0 ? `${fmtTok(x.tokRem)} / ${fmtTok(x.tokLim)}` : '--', `已用 ${fmtTok(x.tokUsed)} / ${fmtTok(x.tokLim)}`, x.neck === 'tokens')}
        </div>
        ${meta.length ? `<div class="pq-meta">${meta.map(t => `<span>${escHtml(t)}</span>`).join('')}</div>` : ''}
      </button>
      <div class="pq-detail">${x.perAcc.map(({ acc, c }) => accPoolAccRowHtml(acc, c)).join('')}</div>
    </div>`;
  }).join('');
}
function accDualText(active, max) {
  const d = accNumOrNull(active), m = accNumOrNull(max);
  return d == null && m == null ? '' : `${d ?? '--'}/${m ?? '--'}`;
}
/* C=3 车道遥测：干线只计每号首个 4C，第二个 4C 归入机会双槽，三项相加即在途总数 */
function renderAccLaneStrip() {
  const host = document.getElementById('accLaneStrip');
  if (!host) return;
  const mat = window._ACC_MATRIX || {};
  const cap = (window._ACC_CAPACITY && window._ACC_CAPACITY.capacity) || {};
  const rt = (window._ACC_CAPACITY && window._ACC_CAPACITY.runtime) || {};
  const listed = ACC_LAST.accounts || [];
  const accs = Array.isArray(mat.accounts) ? mat.accounts : listed;
  let hasLanes = false, trunk = 0, doubled = 0, regular = 0, ultra = 0, active = 0, limit = 0;
  accs.forEach(a => {
    const lanes = (a && a.lanes && typeof a.lanes === 'object') ? a.lanes : null;
    const carbon = accNum(lanes && lanes.active_carbon);
    const usable = ['healthy', 'cooldown'].includes(accNormState(a));
    if (accTierKey(a.tier) === 'ultra' && (usable || carbon > 0)) ultra++;
    if (!lanes) return;
    hasLanes = true;
    if (carbon > 0) trunk++;
    if (carbon > 1) doubled++;
    regular += accNum(lanes.active_non_carbon);
    active += carbon + accNum(lanes.active_non_carbon);
    if (usable) limit += accNum(lanes.limit) || 3;
  });
  const totals = mat.pool_totals || {};
  const pt = [totals['gemini-4-carbon'], totals['pg-gemini-4-carbon']]
    .find(x => x && (x.carbon_dual_active != null || x.carbon_dual_max != null));
  const dual = pt ? accDualText(pt.carbon_dual_active, pt.carbon_dual_max)
    : (hasLanes ? accDualText(doubled, Math.floor(ultra / 2)) : '');
  const total = hasLanes ? active
    : (accNumOrNull(rt.in_flight_total) ?? (listed.length ? listed.reduce((n, a) => n + accNum(a.in_flight), 0) : null));
  const totalMax = accNumOrNull(rt.max_concurrent_requests) ?? (limit > 0 ? limit : null);
  const stagger = accNumOrNull(mat.launch_stagger_sec) ?? accNumOrNull(rt.launch_stagger_sec) ?? accNumOrNull(cap.launch_stagger_sec);
  const vals = {
    trunk: hasLanes ? `${trunk} / ${ultra}` : '--',
    dual: dual ? dual.replace('/', ' / ') : '--',
    regular: hasLanes ? `${regular} 路` : '--',
    total: total == null ? '--' : (totalMax != null ? `${total} / ${totalMax}` : `${total} 路`),
    stagger: stagger == null ? '--' : `${stagger}s 错峰`,
  };
  host.querySelectorAll('[data-lane-val]').forEach(el => { el.textContent = vals[el.dataset.laneVal] ?? '--'; });
}
/* 依次尝试候选字段名，数组按长度计数；全部缺失返回 null */
function accPickCount(o, keys) {
  for (const k of keys) {
    const v = o ? o[k] : null;
    const n = Array.isArray(v) ? v.length : accNumOrNull(v);
    if (n != null) return n;
  }
  return null;
}
function renderAccHealStrip() {
  const host = document.getElementById('accHealStrip');
  if (!host) return;
  const mat = window._ACC_MATRIX || {};
  const sum = (mat.healing_summary && typeof mat.healing_summary === 'object') ? mat.healing_summary : null;
  const accs = Array.isArray(mat.accounts) ? mat.accounts : [];
  const down = accPickCount(sum, ['auto_downgrades', 'auto_downgraded', 'downgraded', 'downgraded_count', 'downgrade_count', 'downgrades']) || 0;
  const up = accPickCount(sum, ['auto_upgrades', 'auto_upgraded', 'upgraded', 'upgraded_count', 'upgrade_count', 'upgrades']) || 0;
  const locked = accPickCount(sum, ['active_model_locks', 'model_locked', 'model_locked_count', 'model_locked_accounts', 'locked_count', 'isolated_count'])
    ?? accs.filter(x => accModelLocks(null, x).length > 0).length;
  const reconciled = accPickCount(sum, ['reconciled_count', 'checked_accounts']) || 0;
  /* 矩阵与账号列表按账号合并，任一来源未果或待对账，都不得作为对账正常的依据 */
  const keyOf = x => String(x.account_id ?? x.id ?? '').replace(/\.json$/, '') || x;
  const unsettled = new Map();
  [...accs, ...(ACC_LAST.accounts || [])].forEach(x => {
    const kind = accReconcileKind(x?.tier_reconcile_status);
    if (kind === 'failed' || (kind === 'pending' && !unsettled.has(keyOf(x)))) unsettled.set(keyOf(x), kind);
  });
  const failed = Math.max([...unsettled.values()].filter(kind => kind === 'failed').length,
    ...['failed_count', 'reconcile_errors', 'failed'].map(k => accPickCount(sum, [k]) || 0));
  const lastKey = ['last_reconcile_at', 'last_reconciled_at', 'last_checked_at', 'last_run_at'].find(k => sum && accEpoch(sum[k]) > 0);
  const last = lastKey ? accEpoch(sum[lastKey]) : accs.reduce((t, x) => (x && !unsettled.has(keyOf(x)) ? Math.max(t, accEpoch(x.tier_checked_at)) : t), 0);
  const badges = [];
  if (failed > 0) badges.push(`<span class="badge b-warn">对账未果 ${escHtml(failed)}</span>`);
  if (down > 0) badges.push(`<span class="badge b-warn">自动降级 ${escHtml(down)}</span>`);
  if (up > 0) badges.push(`<span class="badge b-ok">自动升档 ${escHtml(up)}</span>`);
  if (locked > 0) badges.push(`<span class="badge b-warn">模型隔离 ${escHtml(locked)}</span>`);
  /* 没有任何对账依据时不宣称正常 */
  if (!badges.length) badges.push(reconciled > 0 || last > 0 ? `<span class="badge b-ok">${reconciled > 0 ? `对账正常 · ${escHtml(reconciled)} 次` : '对账正常'}</span>` : '<span class="badge b-dim">等待对账</span>');
  const html = badges.join('');
  const box = host.querySelector('[data-heal="badges"]');
  const at = host.querySelector('[data-heal="at"]');
  /* 内容不变时不重写，避免读屏在每次轮询时重复播报 */
  if (box && box.dataset.healSig !== html) { box.dataset.healSig = html; box.innerHTML = html; }
  const atTxt = last ? `北京时间 ${accBjtHm(last)}` : '';
  if (at && at.textContent !== atTxt) at.textContent = atTxt;
}
function renderAccPulse() {
  renderAccLaneStrip();
  renderAccHealStrip();
}
/* 运行态摘要与调度模式徽标：只读展示 GET pool-capacity 的返回，缺失字段直接省略 */
const ACC_ROTATOR_MODES = {
  waterfilling_2d: '二维反注水', per_model_round_robin: '轮询', quota_balanced: '配额均衡', least_used: '最少调用', sticky: '黏性优先',
};
function renderAccountsRuntimeSummary(capRes) {
  window._ACC_CAPACITY = capRes || null;
  renderAccLaneStrip();
  const cap = (capRes && capRes.capacity) || {};
  const rt = (capRes && capRes.runtime) || {};
  const sum = document.getElementById('accRuntimeSummary');
  if (sum) {
    const parts = [];
    if (rt.max_concurrent_requests != null) parts.push(`最多同时处理 ${rt.max_concurrent_requests} 路`);
    if (rt.active_accounts != null) parts.push(`可用 ${rt.active_accounts} 号`);
    if (rt.in_flight_total != null) parts.push(`在途 ${rt.in_flight_total} 路`);
    if (rt.proxy_timezone) parts.push(`指纹时区 ${rt.proxy_timezone}`);
    sum.textContent = parts.join(' · ');
  }
  const badge = document.getElementById('rotatorModeBadge');
  if (badge && capRes) {
    const mode = String(rt.strategy || cap.strategy || 'waterfilling_2d');
    const lanes = accNum(rt.per_account_concurrency ?? cap.per_account_concurrency) || 3;
    badge.textContent = `${Object.hasOwn(ACC_ROTATOR_MODES, mode) ? ACC_ROTATOR_MODES[mode] : mode} · C=${lanes}`;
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
  if (window._TIER_REF_DATA) accKeepFocus(() => renderTierQuotaPanel(window._TIER_REF_DATA));
}
const TQ_TIERS = [['ultra', 'Ultra'], ['pro', 'Pro'], ['free', 'Free']];
function tqTokNum(s) {
  const m = String(s ?? '').replace(/,/g, '').match(/([\d.]+)\s*([KMGT]?)/i);
  return m ? Math.round(Number(m[1]) * ({ K: 1e3, M: 1e6, G: 1e9, T: 1e12 }[m[2].toUpperCase()] || 1)) : null;
}
/* 归一为 { req, tok, na, text }：na 表示该档位禁用，数值为 null 表示未知 */
function fmtTierQuotaVal(r, tier) {
  const off = { req: 0, tok: 0, na: true, text: '不可用' };
  const nums = (req, tok) => (!req && !tok ? off : { req, tok, na: false, text: '' });
  const rule = r.editable?.[tier];
  if (rule && rule.daily_limit != null && rule.daily_token_limit != null) return nums(accNumOrNull(rule.daily_limit), accNumOrNull(rule.daily_token_limit));
  const obj = r.tiers && (r.tiers[tier] ?? r.tiers[tier.toUpperCase()] ?? r.tiers[tier[0].toUpperCase() + tier.slice(1)]);
  let raw = obj ?? r[tier];
  if (obj && typeof obj === 'object') {
    if (obj.supported === false) return off;
    const lim = accNumOrNull(obj.limit ?? obj.requests ?? obj.daily_requests);
    const tok = accNumOrNull(obj.token_limit ?? obj.tokens ?? obj.daily_tokens);
    if (lim != null || tok != null) return nums(lim, tok);
    raw = obj.text ?? obj.label;
    if (raw == null || raw === '') return { req: null, tok: null, na: false, text: '未知' };
  }
  const txt = String(raw ?? '').trim();
  if (!txt || txt === '—' || txt === '-' || txt === '不可用') return off;
  const m = txt.match(/([\d,]+)\s*次(?:\s*\/\s*([\d.,]+\s*[KMGT]?)\s*tok)?/i);
  if (m) return nums(Number(m[1].replace(/,/g, '')), m[2] ? tqTokNum(m[2]) : null);
  return { req: null, tok: null, na: false, text: /unknown/i.test(txt) ? '未知' : txt };
}
function tqFmtReq(n) { return n == null ? '-- 次' : `${Number(n).toLocaleString('en-US')} 次`; }
function tqFmtTok(n) { return n == null ? '-- tok' : `${fmtTok(n).replace('.0M', 'M')} tok`; }
function tqCellHtml(q) {
  if (q.na || q.text) return `<span class="tq-mx-na">${escHtml(q.text)}</span>`;
  const full = `次数 ${q.req == null ? '--' : q.req.toLocaleString('en-US')} · Token ${q.tok == null ? '--' : q.tok.toLocaleString('en-US')}`;
  return `<span class="tq-mx-val" title="${escAttr(full)}"><b>${tqFmtReq(q.req)}</b><small>${tqFmtTok(q.tok)}</small></span>`;
}
/* 在库 (U, P, F)：优先取随轮询更新的矩阵，口径与硬表接口一致，只计已启用账号 */
function tqTierCounts(d) {
  const accs = window._ACC_MATRIX && window._ACC_MATRIX.accounts;
  const out = { ultra: 0, pro: 0, free: 0 };
  if (Array.isArray(accs)) {
    accs.forEach(a => { if (a && a.enabled !== false) out[accTierKey(a.tier)]++; });
    return out;
  }
  const raw = d && d.account_tier_counts;
  if (!raw || typeof raw !== 'object') return null;
  TQ_TIERS.forEach(([k, label]) => { out[k] = accNum(raw[k] ?? raw[label] ?? raw[k.toUpperCase()]); });
  return out;
}
/* 账号数 × 单号日配额；有在库账号但配额未知时整项记为未知，不低报 */
function tqSumCapacity(pairs) {
  const add = key => pairs.reduce((sum, [n, q]) => {
    if (sum == null || n == null) return null;
    if (!n || q.na) return sum;
    return q[key] == null ? null : sum + n * q[key];
  }, 0);
  return { req: add('req'), tok: add('tok') };
}
function tqDetailHtml(r, id) {
  const totals = (window._ACC_MATRIX && window._ACC_MATRIX.pool_totals) || {};
  const rawId = accModelKey(id);
  const accPt = totals[id] || totals[rawId] || totals[r.upstream_id] || null;
  const eff = accPt?.effective_remaining ?? accPt?.remaining ?? null;
  let dualInfo = '';
  if (eff != null) {
    const bits = [`有效余 ${accFmtLevel(eff)} 次`];
    if (accPt.token_limit > 0) bits.push(`Token ${fmtTok(accPt.tokens_used ?? accPt.token_used ?? 0)}/${fmtTok(accPt.token_limit)}`);
    if (accPt.outstanding_committed != null) bits.push(`在途承诺 ${accPt.outstanding_committed} 票`);
    dualInfo = `<span>号池双木桶：<b>${escHtml(bits.join(' · '))}</b></span>`;
  }
  return `<div class="tq-meta-line">
          <span>思考档位：<b>${escHtml(r.thinking_levels || '--')}</b></span>
          ${dualInfo}
          ${r.upstream_id ? `<span>上游 ID：<b class="mono">${escHtml(r.upstream_id)}</b></span>` : ''}
          ${r.min_tier ? `<span>最低门槛：<b>${escHtml(r.min_tier)}</b></span>` : ''}
        </div>`;
}
/* V3.2 口径说明：滑动标尺、理论日上限与单次输入上限互不混算 */
const TQ_NOTE_HTML = `<div class="tq-meta-line" style="margin-top:10px; justify-content:center;">
      <span>P75 标尺：冷启基准 → 12 笔先验 → 今日实测</span>
      <span>理论日算力：账号数 × 单号日配额，仅作上限参考</span>
      <span>Helium：单次输入硬上限 20 万（与日配额独立核算）</span>
    </div>`;
/* 硬表矩阵：3 主力模型 × 3 档位同屏，末尾折算当前号池理论日算力 */
function renderTierQuotaPanel(d) {
  if (!d) return;
  const cntBadge = document.getElementById('liveModelCountBadge');
  if (!cntBadge) return;
  if (d.live_model_count > 0) {
    cntBadge.textContent = `AI Studio 实时同步 (${d.live_model_count} 个在线模型)`;
    cntBadge.className = 'badge b-primary';
  } else {
    cntBadge.textContent = '配置基准表';
    cntBadge.className = 'badge b-dim';
  }

  const rows = (Array.isArray(d.reference_rows) ? d.reference_rows : [])
    .map(r => ({ r, id: String(r.model_id || r.family || r.upstream_id || '') }))
    .filter(x => accPoolModelRank(x.id) < ACC_POOL_MODELS.length)
    .sort((a, b) => accPoolModelRank(a.id) - accPoolModelRank(b.id))
    .map(x => ({ ...x, quota: Object.fromEntries(TQ_TIERS.map(([k]) => [k, fmtTierQuotaVal(x.r, k)])) }));
  const cntEl = document.getElementById('tqPoolStat');
  const subEl = document.getElementById('tqSubHead');
  const listEl = document.getElementById('tierRefTable');
  if (listEl && !listEl.dataset.tqBound) {
    listEl.dataset.tqBound = '1';
    listEl.addEventListener('click', ev => {
      const btn = ev.target.closest('.tq-mx-btn[data-tq-id]');
      if (btn && listEl.contains(btn)) toggleTqExpand(btn.dataset.tqId);
    });
  }
  const counts = tqTierCounts(d);
  const parts = counts ? TQ_TIERS.filter(([k]) => counts[k] > 0).map(([k, label]) => `${label} ×${counts[k]}`) : [];
  if (cntEl) cntEl.textContent = parts.length ? `当前号池：${parts.join(' · ')}` : (counts ? '当前号池：暂无启用账号' : '当前号池：账号数未知');
  if (subEl) subEl.textContent = `高亮 ${TQ_TIERS.find(([k]) => k === _TQ_TIER)[1]} · ${rows.length} 个主力模型`;
  if (!listEl) return;
  if (!rows.length) {
    listEl.innerHTML = `<div class="muted tc" style="padding:18px 10px;">暂无模型配额基准</div>`;
    return;
  }
  const hl = k => (k === _TQ_TIER ? ' class="is-hl"' : '');
  const num = k => (counts ? counts[k] : null);
  const body = rows.map(({ r, id, quota }) => {
    const exp = _TQ_EXPANDED.has(id);
    const off = r.live_discovered === false;
    return `<tr>
        <th scope="row"><button type="button" class="tq-mx-btn" data-tq-id="${escAttr(id)}" aria-expanded="${exp ? 'true' : 'false'}" title="${escAttr(id)}">
          <span class="tq-mx-name mono">${escHtml(accModelKey(id))}</span>
          <span class="tq-mx-sub"><i class="tq-dot${off ? ' off' : ''}" title="${off ? '未在线发现' : '在线'}"></i>详情<svg class="tq-arrow" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg></span>
        </button></th>
        ${TQ_TIERS.map(([k]) => `<td${hl(k)}>${tqCellHtml(quota[k])}</td>`).join('')}
      </tr>${exp ? `<tr class="tq-mx-detail"><td colspan="4">${tqDetailHtml(r, id)}</td></tr>` : ''}`;
  }).join('');
  const byTier = TQ_TIERS.map(([k]) => {
    const sum = tqSumCapacity(rows.map(x => [num(k), x.quota[k]]));
    return `<td${hl(k)}><span class="tq-mx-val"><em>×${num(k) ?? '--'} 号</em><b>${tqFmtReq(sum.req)}</b><small>${tqFmtTok(sum.tok)}</small></span></td>`;
  }).join('');
  const pairsOf = x => TQ_TIERS.map(([k]) => [num(k), x.quota[k]]);
  const roll = (name, sum, cls) => `<div class="tq-roll${cls}"><span class="tq-roll-k" title="${escAttr(name)}">${escHtml(name)}</span><b>${tqFmtReq(sum.req)}</b><small>${tqFmtTok(sum.tok)}</small></div>`;
  const byModel = rows.map(x => roll(accModelKey(x.id), tqSumCapacity(pairsOf(x)), '')).join('')
    + roll('合计', tqSumCapacity(rows.flatMap(pairsOf)), ' is-total');
  listEl.innerHTML = `<table class="tq-mx tnum">
      <thead><tr><th scope="col">主力模型</th>${TQ_TIERS.map(([k, label]) => `<th scope="col"${hl(k)}>${label}</th>`).join('')}</tr></thead>
      <tbody>${body}</tbody>
      <tfoot>
        <tr><th scope="row">当前号池理论日算力</th>${byTier}</tr>
        <tr><td colspan="4"><div class="tq-roll-grid">${byModel}</div></td></tr>
      </tfoot>
    </table>${TQ_NOTE_HTML}`;
}

/* 账号蓄池页静态控件的事件委托：只认显式白名单动作 */
document.addEventListener('click', e => {
  const btn = e.target && e.target.closest ? e.target.closest('[data-acct-action]') : null;
  if (!btn || btn.disabled) return;
  switch (btn.dataset.acctAction) {
    case 'probe-all': probeAllAccountsPong(); break;
    case 'local-bat-download': toast('下载完成，双击 yunma-kitchen-local-login.bat 登录即可'); break;
    case 'local-guide-open': openModal('modalLocalGuide'); break;
    case 'import-open': openModal('modalImportAcc'); break;
    case 'tier-tab': setTierRefTab(btn.dataset.acctTier); break;
    case 'view-tab': setAccountsView(btn.dataset.acctView); break;
    case 'unused-toggle': toggleUnusedQuotaModels(); break;
  }
});
