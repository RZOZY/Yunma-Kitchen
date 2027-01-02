// ==================== 调用记录 (#p-page-records) 与摇号流水 (#p-page-ticket)，共用 /api/portal/records ====================
const REC = {
  range: 'current_cycle', status: 'all', protocol: '', model: '', q: '',
  limit: 80, loaded: false, loading: false, seq: 0, data: null, note: '',
};
const REC_PAGE_SIZE = 80;
const REC_RANGES = [['current_cycle', '本周期'], ['previous_cycle', '上周期'], ['last_24h', '近 24 小时'], ['all', '全部']];
const REC_PROTOS = [['', '不限'], ['openai', 'OpenAI'], ['gemini', 'Gemini']];
const REC_LOT_STATUS = {
  won: ['中签', 'b-ok'], lost: ['未中', 'b-dim'], pending: ['待开奖', 'b-warn'],
  cancelled: ['已取消', 'b-dim'], direct: ['直扣', 'b-info'],
  expired_reclaimed: ['周期到点自动收回', 'b-dim'],
  cancelled_outage: ['开奖快照超时免责流局', 'b-dim'],
  void_unsettled: ['开奖快照超时免责流局', 'b-dim'],
};
let _recSearchTimer = null;
/* 筛选条件已变更、等待新列表落地后回到顶部；加载更多与静默刷新不置位，保持阅读位置 */
let _recScrollReset = false;

function recListScroller() { return document.querySelector('[data-panel-id="rec-call-list"] > .zy-panel-body'); }
/* 切换筛选或检索：先把列表面板滚回顶部，再从第一页重新加载 */
function reloadRecordsFromTop() {
  REC.limit = REC_PAGE_SIZE;
  _recScrollReset = true;
  const scroller = recListScroller();
  if (scroller) scroller.scrollTop = 0;
  loadRecords();
}

function recNum(v) { const n = Number(v); return Number.isFinite(n) ? n : 0; }
/* 缺失、空串、布尔与非数值返回 null，明确的 0 予以保留 */
function recOptNum(v) {
  if (v === null || v === undefined || v === '' || typeof v === 'boolean') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}
function recTrim0(str) { return str.endsWith('.0') ? str.slice(0, -2) : str; }
function recCompact(v) {
  const n = recNum(v);
  if (Math.abs(n) >= 1e9) return recTrim0((n / 1e9).toFixed(1)) + 'B';
  if (Math.abs(n) >= 1e6) return recTrim0((n / 1e6).toFixed(1)) + 'M';
  if (Math.abs(n) >= 1e3) return recTrim0((n / 1e3).toFixed(1)) + 'K';
  return String(Math.round(n));
}
function recDurParts(ms) {
  const n = recNum(ms);
  if (n >= 1000) return [(n / 1000).toFixed(2), 's'];
  return [String(Math.round(n)), 'ms'];
}
function recDateKey(d) {
  return fmtBjtDate(d);
}
function recDayLabel(key) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(key)) return key;
  const now = new Date();
  if (key === recDateKey(now)) return '今天';
  if (key === recDateKey(new Date(now.getTime() - 86400000))) return '昨天';
  return key.slice(5);
}
function recClock(ts) {
  const n = recNum(ts);
  if (!n) return '--:--:--';
  const p = bjtParts(new Date(n * 1000));
  return p.hour ? `${p.hour}:${p.minute}:${p.second}` : '--:--:--';
}
function recGroupByDay(items, tsOf) {
  const groups = [];
  const map = new Map();
  items.forEach(it => {
    const ts = recNum(tsOf(it));
    const key = ts ? recDateKey(new Date(ts * 1000)) : String(it.bjt_date || it.pt_date || '未知日期');
    if (!map.has(key)) { const g = { key, items: [] }; map.set(key, g); groups.push(g); }
    map.get(key).items.push(it);
  });
  return groups;
}

function recNormalize(d) {
  d = (d && typeof d === 'object') ? d : {};
  const records = Array.isArray(d.records) ? d.records : [];
  const c = d.counts || {};
  const okN = records.filter(r => r && r.ok).length;
  const st = d.stats || {};
  const total = st.total_calls != null ? recNum(st.total_calls) : records.length;
  const succ = st.success_calls != null ? recNum(st.success_calls) : okN;
  const fail = st.failure_calls != null ? recNum(st.failure_calls) : Math.max(0, total - succ);
  const durs = records.map(r => recNum(r.duration_ms)).filter(x => x > 0);
  const tpss = records.map(r => recNum(r.tps)).filter(x => x > 0);
  const sum = (arr, k) => arr.reduce((a, r) => a + recNum(r[k]), 0);
  const pIn = st.prompt_tokens != null ? recNum(st.prompt_tokens) : sum(records, 'prompt_tokens');
  const pOut = st.completion_tokens != null ? recNum(st.completion_tokens) : sum(records, 'completion_tokens');
  return {
    pt_date: d.pt_date || '',
    counts: {
      all: c.all != null ? recNum(c.all) : total,
      success: c.success != null ? recNum(c.success) : succ,
      failure: c.failure != null ? recNum(c.failure) : fail,
    },
    stats: {
      total_calls: total, success_calls: succ, failure_calls: fail,
      success_rate_pct: st.success_rate_pct != null ? recNum(st.success_rate_pct) : (total ? (succ / total) * 100 : 0),
      avg_duration_ms: st.avg_duration_ms != null ? recNum(st.avg_duration_ms) : (durs.length ? durs.reduce((a, b) => a + b, 0) / durs.length : 0),
      avg_tps: st.avg_tps != null ? recNum(st.avg_tps) : (tpss.length ? tpss.reduce((a, b) => a + b, 0) / tpss.length : 0),
      prompt_tokens: pIn, completion_tokens: pOut,
      total_tokens: st.total_tokens != null ? recNum(st.total_tokens) : pIn + pOut,
      cache_hits: st.cache_hits != null ? recNum(st.cache_hits) : records.filter(r => r && r.is_cache).length,
    },
    models: Array.isArray(d.models) ? d.models.filter(m => m && m.model) : [],
    records,
    lottery_history: Array.isArray(d.lottery_history) ? d.lottery_history : [],
  };
}

async function loadRecords() {
  if (STATE.view !== 'portal') return;
  const seq = ++REC.seq;
  const session = STATE.sessionSeq;
  REC.loading = true;
  const btn = document.getElementById('recRefreshBtn');
  if (btn) btn.disabled = true;
  const qs = new URLSearchParams({
    range: REC.range, status: REC.status, protocol: REC.protocol,
    model: REC.model, q: REC.q, limit: String(REC.limit),
  });
  let data = null;
  let note = '';
  let isAuth401 = false;
  let auth401 = null;
  let maint503 = null;
  try {
    const r = await fetch('/api/portal/records?' + qs.toString(), { cache: 'no-store' });
    if (r.status === 401) {
      isAuth401 = true;
      auth401 = await r.json().catch(() => null);
    } else if (r.status === 503) {
      const payload = await r.json().catch(() => null);
      if (payload?.error === 'site_maintenance') maint503 = payload;
      else note = `调用记录加载失败（HTTP ${r.status}），请稍后点击刷新重试。`;
    } else if (r.status === 404) note = '调用记录服务即将上线，暂时没有可展示的数据。';
    else if (!r.ok) note = `调用记录加载失败（HTTP ${r.status}），请稍后点击刷新重试。`;
    else data = await r.json().catch(() => null);
  } catch (e) {
    note = '网络异常，调用记录加载失败，请稍后重试。';
  }
  /* 先释放加载标记再判断是否过期，否则视图短暂切走后将无法再次加载；换了会话的旧响应不得改动新会话的标记 */
  if (seq === REC.seq && STATE.sessionSeq === session) REC.loading = false;
  if (btn) btn.disabled = REC.loading;
  if (seq !== REC.seq || STATE.sessionSeq !== session || STATE.view !== 'portal') return;
  if (isAuth401) {
    const payload = auth401 && typeof auth401 === 'object' ? auth401 : null;
    const reason = (payload && payload.reason) || 'unauthenticated';
    showGateView((payload && payload.gate) || STATE.lastGate, reason, (payload && payload.message) || getReasonMessage(reason) || '登录态已失效，请重新登录。');
    return;
  }
  if (maint503) { enterMaintenanceGate(maint503); return; }
  REC.loaded = true;
  REC.data = recNormalize(data);
  REC.note = note;
  const nEl = document.getElementById('recNotice');
  if (nEl) { nEl.textContent = note; nEl.classList.toggle('hidden', !note); }
  const scroller = recListScroller();
  const keepTop = scroller && !_recScrollReset ? scroller.scrollTop : 0;
  _recScrollReset = false;
  renderRecords();
  if (scroller) scroller.scrollTop = keepTop;
}

/* 刷新调用记录 / 摇号流水与信誉保底；刷新按钮存在时旋转至少 450ms */
window.refreshProfileData = async function () {
  const btn = document.getElementById('recRefreshBtn');
  if (btn && btn.classList.contains('is-spinning')) return;
  if (btn) btn.classList.add('is-spinning');
  const minSpin = new Promise(resolve => setTimeout(resolve, 450));
  const jobs = [loadRecords()];
  if (typeof refreshLotterySilent === 'function') jobs.push(refreshLotterySilent());
  try {
    await Promise.allSettled(jobs);
  } finally {
    await minSpin;
    if (btn) btn.classList.remove('is-spinning');
  }
};

/* 兼容旧入口：两个列表已分属独立页面，仅转为切页 */
function switchRecTab(tab) {
  switchPortalPage(tab === 'lottery' ? 'ticket' : 'records');
}
function onRecSearchInput(v) {
  const clr = document.getElementById('recSearchClear');
  if (clr) clr.classList.toggle('hidden', !v);
  clearTimeout(_recSearchTimer);
  _recSearchTimer = setTimeout(() => {
    REC.q = String(v || '').trim();
    reloadRecordsFromTop();
  }, 250);
}
function clearRecSearch() {
  const inp = document.getElementById('recSearch');
  if (inp) inp.value = '';
  const clr = document.getElementById('recSearchClear');
  if (clr) clr.classList.add('hidden');
  clearTimeout(_recSearchTimer);
  REC.q = '';
  reloadRecordsFromTop();
}
function setRecFilter(key, val) {
  if (!['range', 'status', 'protocol', 'model'].includes(key)) return;
  REC[key] = (key === 'model' && REC.model === val) ? '' : val;
  reloadRecordsFromTop();
}
function setRecModelIdx(i) {
  const m = (REC.data && REC.data.models[i]) || null;
  if (m) setRecFilter('model', String(m.model));
}
function clearRecChip(key) {
  if (key === 'q') { clearRecSearch(); return; }
  if (key === 'range') REC.range = 'current_cycle';
  else if (key === 'status') REC.status = 'all';
  else if (key === 'protocol') REC.protocol = '';
  else if (key === 'model') REC.model = '';
  reloadRecordsFromTop();
}
function clearAllRecFilters() {
  REC.range = 'current_cycle'; REC.status = 'all'; REC.protocol = ''; REC.model = '';
  const inp = document.getElementById('recSearch');
  if (inp) inp.value = '';
  const clr = document.getElementById('recSearchClear');
  if (clr) clr.classList.add('hidden');
  clearTimeout(_recSearchTimer);
  REC.q = '';
  reloadRecordsFromTop();
}
function loadMoreRecords() {
  REC.limit += REC_PAGE_SIZE;
  loadRecords();
}

/* 筛选控件由 render 反复重绘，点击委托仅在脚本顶层单次注册，动作一律走显式白名单 */
document.addEventListener('click', e => {
  const btn = e.target instanceof Element ? e.target.closest('[data-rec-action]') : null;
  if (!btn) return;
  const { recAction, recKey, recVal, recIdx } = btn.dataset;
  switch (recAction) {
    case 'filter': setRecFilter(recKey, recVal); break;
    case 'model': setRecModelIdx(Number(recIdx)); break;
    case 'chip-clear': clearRecChip(recKey); break;
    case 'clear-all': clearAllRecFilters(); break;
    default: break;
  }
});

function renderRecFilters() {
  const d = REC.data || recNormalize(null);
  const segEl = document.getElementById('recStatusSeg');
  if (segEl) {
    const opts = [['all', '全部', d.counts.all], ['success', '成功', d.counts.success], ['failure', '失败', d.counts.failure]];
    segEl.innerHTML = opts.map(([k, lbl, n]) =>
      `<button type="button" role="tab" class="${REC.status === k ? 'active' : ''}" aria-selected="${REC.status === k}" data-rec-action="filter" data-rec-key="status" data-rec-val="${k}">${lbl} <span class="cnt tnum">${recNum(n)}</span></button>`
    ).join('');
  }
  const pill = (key, val, label, active) =>
    `<button type="button" class="rec-pill${active ? ' active' : ''}" data-rec-action="filter" data-rec-key="${key}" data-rec-val="${val}">${escHtml(label)}</button>`;
  const rEl = document.getElementById('recRangePills');
  if (rEl) rEl.innerHTML = REC_RANGES.map(([v, l]) => pill('range', v, l, REC.range === v)).join('');
  REC.protocol = '';
  const mRow = document.getElementById('recModelRow');
  const mEl = document.getElementById('recModelPills');
  if (mEl && mRow) {
    mRow.classList.toggle('hidden', !d.models.length);
    mEl.innerHTML = d.models.map((m, i) =>
      `<button type="button" class="rec-pill${REC.model === m.model ? ' active' : ''}" title="${escHtml(m.model)}" data-rec-action="model" data-rec-idx="${i}"><span class="mono">${escHtml(m.model)}</span><span class="cnt">(${recNum(m.count)})</span></button>`
    ).join('');
  }
  const chips = [];
  const chip = (key, label) => `<span class="rec-chip"><span>${escHtml(label)}</span><button type="button" aria-label="移除筛选" data-rec-action="chip-clear" data-rec-key="${key}">&times;</button></span>`;
  if (REC.q) chips.push(chip('q', '搜索：' + REC.q));
  if (REC.status !== 'all') chips.push(chip('status', REC.status === 'success' ? '仅成功' : '仅失败'));
  if (REC.range !== 'current_cycle') chips.push(chip('range', (REC_RANGES.find(x => x[0] === REC.range) || ['', REC.range])[1]));
  if (REC.model) chips.push(chip('model', REC.model));
  const aEl = document.getElementById('recActiveChips');
  if (aEl) aEl.innerHTML = chips.length ? chips.join('') + '<button type="button" class="rec-clear-all" data-rec-action="clear-all">全部清除</button>' : '';
}

function renderRecStats() {
  const el = document.getElementById('recStats');
  if (!el) return;
  const s = (REC.data || recNormalize(null)).stats;
  const [dv, du] = recDurParts(s.avg_duration_ms);
  const tile = (lbl, val, unit, sub) =>
    `<div class="rec-stat"><div class="rec-stat-lbl">${lbl}</div><div class="rec-stat-val">${val}${unit ? `<small>${unit}</small>` : ''}</div><div class="rec-stat-sub">${sub}</div></div>`;
  el.innerHTML = [
    tile('调用', recNum(s.total_calls).toLocaleString(), '次', `成功率 ${recNum(s.success_rate_pct).toFixed(1)}% · 失败 ${recNum(s.failure_calls)}`),
    tile('平均耗时', s.avg_duration_ms ? dv : '--', s.avg_duration_ms ? du : '', `生成均速 ${Math.round(recNum(s.avg_tps))} t/s`),
    tile('输入 Token', recCompact(s.prompt_tokens), '', `缓存命中 ${recNum(s.cache_hits)} 次`),
    tile('输出 Token', recCompact(s.completion_tokens), '', `总计 ${recCompact(s.total_tokens)} Tokens`),
  ].join('');
}

function recStatusBadge(r) {
  const code = recNum(r.status_code);
  if (r.ok) return `<span class="badge b-ok tnum">${code || 200} 成功</span>`;
  if (code === 429) return '<span class="badge b-warn tnum">429 限流</span>';
  return `<span class="badge b-err tnum">${code || 'ERR'} 失败</span>`;
}
/* 核销票数胶囊：后端未返回票数字段时不渲染 */
function recTicketCap(r) {
  const rawCost = r.billed_tickets ?? r.ticket_cost;
  if (rawCost == null) return '';
  const cost = recNum(rawCost);
  const total = recNum(r.total_tokens);
  const est = recNum(r.est_input_tokens);
  const tip = [total > 0 ? `真实总量 ${total.toLocaleString()} Tokens` : '',
    est > 0 ? `估算输入 ${est.toLocaleString()} Tokens` : ''].filter(Boolean).join(' · ');
  const tone = cost === 0 ? 'b-dim' : (cost === 1 ? 'b-ok' : 'b-warn');
  const txt = cost === 0 ? (r.ok ? '0 票 · 未扣' : '0 票 · 免扣') : `核销 ${cost} 票`;
  return `<span class="rec-cap rec-cap-ticket ${tone}"${tip ? ` title="${escHtml(tip)}"` : ''}><span class="rec-cap-val">${escHtml(txt)}</span></span>`;
}
/* Token 胶囊：思考 / 工具仅在记录真实返回有限数值时出现，缺失时不补 0 */
function recTokenCaps(r) {
  const prompt = recOptNum(r.prompt_tokens);
  const completion = recOptNum(r.completion_tokens);
  const thinking = recOptNum(r.thinking_tokens ?? r.reasoning_tokens ?? r.thoughts_token_count);
  const tool = recOptNum(r.tool_tokens ?? r.tool_use_prompt_tokens);
  const rawTotal = recOptNum(r.total_tokens);
  const items = [];
  if (prompt !== null) items.push(['输入', prompt]);
  if (completion !== null) items.push(['输出', completion]);
  /* 上游总计优先；缺失时仅在输入输出齐备时推算，否则不展示 */
  if (rawTotal !== null) items.push(['总计', rawTotal]);
  else if (prompt !== null && completion !== null) items.push(['总计', prompt + completion + (thinking ?? 0) + (tool ?? 0)]);
  if (thinking !== null) items.push(['思考', thinking]);
  if (tool !== null) items.push(['工具', tool]);
  if (items.length === 0) return '';
  return items.map(([lbl, n]) =>
    `<span class="rec-cap"><span class="rec-cap-lbl">${lbl}</span> <span class="rec-cap-val">${escHtml(n.toLocaleString())}</span></span>`
  ).join('');
}
/* 错误文案脱敏：先遮蔽邮箱前缀再抹去数字 ID，避免 ID 被替换后邮箱残段漏遮 */
function recScrubError(s) {
  const masked = String(s ?? '').replace(/([A-Za-z0-9._%+-]+)@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)/g,
    (_, local, domain) => `${local.slice(0, local.length <= 2 ? 1 : 2)}***@${domain}`);
  return portalScrubText(masked);
}
function recRowHtml(r) {
  const meta = [];
  meta.push(`<span class="badge b-dim">${r.is_stream ? '流式' : '非流'}</span>`);
  if (r.is_cache) meta.push('<span class="badge b-info">缓存命中</span>');
  const caps = recTicketCap(r) + (r.ok ? recTokenCaps(r) : '');
  let detail = '';
  if (!r.ok) {
    const msg = recScrubError([r.error_type, r.error_message].filter(Boolean).join(' · ') || '请求失败，未返回详细错误信息');
    detail = `<div class="rec-err" title="${escHtml(msg)}">${escHtml(msg)}</div>`;
  }
  const [dv, du] = recDurParts(r.duration_ms);
  const foot = [];
  if (recNum(r.duration_ms) > 0) foot.push(`耗时 ${dv}${du}`);
  if (recNum(r.tps) > 0) foot.push(`${Math.round(recNum(r.tps))} t/s`);
  return `<div class="rec-row">
    <div class="rec-top">${recStatusBadge(r)}<span class="rec-model" title="${escHtml(r.model)}">${escHtml(r.model || '未知模型')}</span><span class="rec-time">${recClock(r.ts)}</span></div>
    <div class="rec-meta">${meta.join('')}</div>
    ${caps ? `<div class="rec-capsules">${caps}</div>` : ''}
    ${detail}
    ${foot.length ? `<div class="rec-foot">${foot.join(' · ')}</div>` : ''}
  </div>`;
}
function renderRecList() {
  const el = document.getElementById('recList');
  const more = document.getElementById('recMoreWrap');
  if (!el) return;
  const recs = (REC.data || recNormalize(null)).records;
  if (!recs.length) {
    el.innerHTML = `<div class="card"><div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无调用记录</div><div class="empty-sub">试试切换时间范围或清除筛选。</div></div></div>`;
    if (more) more.classList.add('hidden');
    return;
  }
  el.innerHTML = recGroupByDay(recs, r => r.ts).map(g =>
    `<div class="rec-day"><div class="rec-day-head"><span>${escHtml(recDayLabel(g.key))}</span><span class="cnt">${g.items.length} 条</span></div><div class="rec-group">${g.items.map(recRowHtml).join('')}</div></div>`
  ).join('');
  if (more) more.classList.toggle('hidden', recs.length < REC.limit);
}
const AUDIT_STATUS_MAP = {
  pending: ['待审计', 'b-warn'],
  audited: ['已审计', 'b-dim'],
  exempt_upstream_exhausted: ['上游耗尽自动免责', 'b-ok'],
  exempt_manual: ['人工票免责', 'b-ok'],
  exempt_returned: ['退票免责', 'b-ok'],
  exempt_easter_egg: ['彩蛋免责', 'b-ok'],
  exempt_admin: ['管理员免责', 'b-ok'],
  exempt_outage: ['故障免责', 'b-ok'],
  exempt_retired: ['模型下线免责', 'b-ok'],
  already_penalized_junk: ['水字已处罚', 'b-err'],
  penalized: ['违规扣罚', 'b-err'],
};

/* 状态映射只认自有键，未知值转义后原样展示 */
function recMapBadge(map, key) {
  const k = String(key || '');
  return Object.hasOwn(map, k) ? map[k] : [escHtml(k || '未知'), 'b-dim'];
}
/* 来源徽标：source 优先，旧记录缺失时按锅次推断；带其他来源的 0 号锅为加开锅 */
function recLotSourceBadge(it) {
  const winIdx = recNum(it.window_idx);
  const source = String(it.source || '');
  let label = '加开锅';
  if (source === 'manual' || (!source && winIdx === 0)) label = '直发额度';
  else if (source === 'compensation' || winIdx < 0) label = '系统补偿';
  else if (winIdx > 0) label = `第 ${winIdx} 锅`;
  return `<span class="badge b-primary tnum">${escHtml(label)}</span>`;
}
/* 额度拆分：退票返还与到期回收分列；后端未返回的数值显示 --，不补 0 */
function recLotSplitHtml(it, reclaimed) {
  const optTxt = v => { const n = recOptNum(v); return n === null ? '--' : String(n); };
  const callsValid = recNum(it.calls_valid != null ? it.calls_valid : it.used_valid);
  const cells = [
    ['申请 / 获批', `${recNum(it.requested_quota)} / ${recNum(it.granted_quota)}`],
    ['有效调用 / 核销', `${callsValid} 次 / ${recNum(it.used_valid)} 票`],
    ['退票返还', optTxt(it.returned_quota)],
  ];
  if (reclaimed || it.reclaimed_quota != null) cells.push(['到期回收', optTxt(it.reclaimed_quota)]);
  return `<div class="rec-split${cells.length === 4 ? ' rec-split-4' : ''}">${cells.map(([l, v]) =>
    `<div><span class="l">${l}</span><span class="v">${escHtml(v)}</span></div>`).join('')}</div>`;
}

function renderRecLottery() {
  const el = document.getElementById('recLotList');
  if (!el) return;
  const items = (REC.data || recNormalize(null)).lottery_history;
  /* #recNotice 位于调用页，加载失败时在此处单独提示，避免误显示为空流水 */
  if (REC.note) {
    el.innerHTML = `<div class="notice notice-info">${escHtml(REC.note)}</div>`;
    return;
  }
  if (!items.length) {
    el.innerHTML = `<div class="card"><div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无摇号流水</div><div class="empty-sub">参与摇号或获得饭票后会显示在这里。</div></div></div>`;
    return;
  }
  el.innerHTML = recGroupByDay(items, it => it.updated_at).map(g =>
    `<div class="rec-day"><div class="rec-day-head"><span>${escHtml(recDayLabel(g.key))}</span><span class="cnt">${g.items.length} 条</span></div><div class="rec-group">${g.items.map(it => {
      const st = recMapBadge(REC_LOT_STATUS, it.status);
      const stBadge = `<span class="badge ${st[1]}">${st[0]}</span>`;
      const outage = it.status === 'cancelled_outage' || it.status === 'void_unsettled';
      const aud = it.audit_status ? recMapBadge(AUDIT_STATUS_MAP, it.audit_status) : null;
      const audBadge = aud ? `<span class="badge ${aud[1]}">${aud[0]}</span>` : '';
      const reclaimed = it.grant_status === 'expired_reclaimed' || it.status === 'expired_reclaimed';
      const reclaimBadge = reclaimed && it.status !== 'expired_reclaimed'
        ? `<span class="badge ${REC_LOT_STATUS.expired_reclaimed[1]}">${REC_LOT_STATUS.expired_reclaimed[0]}</span>` : '';
      /* 流局文案较长，与收回、审计徽标一起另起一行，避免挤掉模型名 */
      const metaBadges = reclaimed || outage ? `${outage ? stBadge : ''}${reclaimBadge}${audBadge}` : '';
      return `<div class="rec-row">
        <div class="rec-top">${recLotSourceBadge(it)}<span class="rec-model" title="${escHtml(it.bucket_id)}">${escHtml(it.bucket_id || '未知模型池')}</span>${reclaimed || outage ? '' : audBadge}${outage ? '' : stBadge}</div>
        ${metaBadges ? `<div class="rec-meta">${metaBadges}</div>` : ''}
        ${recLotSplitHtml(it, reclaimed)}
        <div class="rec-foot">${escHtml(it.bjt_date || it.pt_date || '')}${recNum(it.updated_at) ? ' · 更新于 ' + recClock(it.updated_at) : ''}</div>
      </div>`;
    }).join('')}</div></div>`
  ).join('');
}
function renderRecords() {
  renderRecFilters();
  renderRecStats();
  renderRecList();
  renderRecLottery();
}
