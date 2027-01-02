/* 服务端确认登出后才清理本地会话；失败时保留现场，不伪造已远程撤权的假象 */
async function logoutPortal() {
  if (STATE.logoutBusy) return;
  STATE.logoutBusy = true;
  try {
    let done = false;
    try {
      const r = await fetch('/auth/discord/logout', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Accept': 'application/json' },
      });
      const j = await r.json().catch(() => null);
      done = r.ok && Boolean(j) && (j.ok === true || j.success === true);
    } catch {}
    if (!done) {
      showToast('退出登录失败，请重试');
      return;
    }
    if (window.ZyLayoutPrefs) window.ZyLayoutPrefs.abortPending('portal');
    resetPortalSession();
    showToast('已退出登录');
    await loadPortal();
  } finally {
    STATE.logoutBusy = false;
  }
}

function syncCountdownText() {
  const text = fmtCountdown(STATE.resetSec);
  ['heroCountdown', 'modelsCountdown'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.textContent = text;
  });
}

/* 闭站维护：退回全屏门禁。首屏尚无门禁资料，须补拉一次站点标题、登录入口与公告；已登录时由 showGateView 自行补拉 */
function enterMaintenanceGate(res) {
  const coldStart = STATE.view !== 'portal' && STATE.view !== 'banned';
  showGateView(Object.assign({}, STATE.lastGate, { maintenance_closed: true, maintenance_message: res?.message || STATE.maintenanceMessage }), 'site_maintenance', '');
  if (coldStart) void refreshSessionGate('site_maintenance', '');
}

/* ---------- 模型页：各模型独立遥测舱，绝不跨模型合并平均 ---------- */
const MODEL_FLAGSHIPS = ['pg-gemini-4-carbon', 'pg-gemini-4-neon', 'pg-gemini-helium'];
const MODEL_HEALTH = {
  ok: ['b-ok', '健康'],
  busy: ['b-warn', '紧张'],
  cooldown: ['b-info', '冷却'],
  down: ['b-err', '耗尽'],
  unknown: ['b-dim', '同步中'],
};
/* 缺失、空串与非数值一律视为未知，不得当作 0 */
function modelNum(...values) {
  for (const v of values) {
    if (v === null || v === undefined || v === '' || typeof v === 'boolean') continue;
    const n = Number(v);
    if (Number.isFinite(n)) return n;
  }
  return null;
}
function modelExhausted(b) {
  return b.all_daily_exhausted === true || b.block_reason === 'all_daily_exhausted' || b.block_reason === 'upstream_daily_exhausted';
}
function modelHealthKey(b) {
  /* 停用原因优先于余量：上游不可用时残留的正余量不代表可用 */
  const reason = b.block_reason;
  if (modelExhausted(b)) return 'down';
  if (reason === 'snapshot_unavailable') return 'unknown';
  if (reason === 'upstream_unavailable') return modelNum(b.cooling_accounts) > 0 ? 'cooldown' : 'down';
  if (Object.prototype.hasOwnProperty.call(MODEL_HEALTH, b.health)) return b.health;
  if (reason === 'insufficient_headroom' || reason === 'insufficient_pool') return 'busy';
  /* 旧接口不下发 health 时按余量推断 */
  const left = modelNum(b.effective_remaining, b.remaining, b.pool_remaining_pct);
  return left === null ? 'unknown' : (left > 0 ? 'ok' : 'down');
}
function modelPoolHealthText(keys) {
  const has = k => keys.includes(k);
  if (!keys.length) return '--';
  if (keys.every(k => k === 'unknown')) return '同步中';
  if (keys.every(k => k === 'down')) return '已耗尽';
  if (keys.every(k => k === 'down' || k === 'cooldown')) return '全部冷却';
  if (keys.every(k => k === 'busy')) return '紧张';
  if (has('cooldown')) return '部分冷却';
  if (has('down')) return '部分耗尽';
  if (has('busy')) return '部分紧张';
  return has('unknown') ? '部分同步' : '正常';
}
/* 余量向下取整，避免高估 */
function fmtModelCount(n) { return Math.floor(n).toLocaleString('en-US'); }
function fmtModelTokens(n) {
  if (n < 10000) return Math.floor(n).toLocaleString('en-US');
  const wan = n / 10000;
  return `${(wan < 100 ? Math.floor(wan * 10) / 10 : Math.floor(wan)).toLocaleString('en-US')} 万`;
}
/* 返回 { text, pct }；pct 为 null 表示比例未知 */
function modelAxis(left, cap, fallbackPct, fmt, unit, unknown) {
  /* 快照缺失时后端以 0 占位，不能据此显示为耗尽 */
  const synced = !(unknown && !left);
  if (synced && cap !== null && cap < 0) return { text: '不限', pct: 100 };
  const clamp = v => Math.max(0, Math.min(100, v));
  const hasLeft = synced && left !== null;
  const pct = hasLeft && cap > 0 ? clamp(left / cap * 100) : (synced && fallbackPct !== null ? clamp(fallbackPct) : null);
  if (hasLeft) return { text: fmt(Math.max(0, left)) + (cap > 0 ? ` / ${fmt(cap)}` : '') + unit, pct };
  return { text: pct === null ? '待同步' : `${Math.floor(pct)}%`, pct };
}
/* 余量条：pct 为 null 时画虚线空轨，表示未知而非耗尽 */
function modelBarHtml(pct) {
  if (pct === null) return '<div class="bar-track is-unknown" aria-hidden="true"></div>';
  const tone = pct <= 0 ? ' err' : (pct < 20 ? ' warn' : '');
  return `<div class="bar-track" aria-hidden="true"><div class="bar-fill${tone}" style="width:${pct.toFixed(1)}%"></div></div>`;
}
function modelAxisHtml(label, axis, isNeck) {
  return `<div class="model-axis-row${isNeck ? ' is-neck' : ''}">
      <div class="model-axis-meta"><span>${label}</span><b class="tnum">${escHtml(axis.text)}</b></div>
      ${modelBarHtml(axis.pct)}
    </div>`;
}
const MODEL_NECK = {
  requests: ['b-warn', '次数受限'],
  tokens: ['b-warn', 'Token 受限'],
  balanced: ['b-ok', '双轴均衡'],
  exhausted: ['b-err', '已耗尽'],
};
/* 短板轴只认后端判定；缺失或不认识的取值返回空串，前端绝不按百分比猜测 */
function modelNeckKey(b) {
  if (b.all_daily_exhausted === true) return 'exhausted';
  const given = String(b.bottleneck_axis || '').toLowerCase();
  return Object.prototype.hasOwnProperty.call(MODEL_NECK, given) ? given : '';
}
/* unit 为空表示 value 是状态文案而非数字 */
function modelKpiHtml(label, value, unit, hint, cls) {
  return `<div class="model-kpi${cls ? ` ${cls}` : ''}">
        <span class="model-kpi-lbl">${escHtml(label)}</span>
        <b class="model-kpi-val tnum${unit ? '' : ' is-text'}">${escHtml(value)}${unit ? `<i>${escHtml(unit)}</i>` : ''}</b>
        <span class="model-kpi-hint tnum">${escHtml(hint)}</span>
      </div>`;
}
/* 本锅可抽票数只取自摇号快照，与上游等效余量互不替代 */
function modelPotKpiHtml(lot, id) {
  const openW = lot.current_open_window || null;
  const nextW = lot.next_window || null;
  const label = lotPotLabel(openW, nextW);
  const lp = (STATE.lottery?.pools || []).find(p => p && p.id === id);
  if (!lp) return modelKpiHtml(label, '暂无摇号池', '', '未参与本站摇号', 'is-pot');
  const draw = lotDrawState(lp, openW, nextW);
  return draw.blocked
    ? modelKpiHtml(label, draw.text, '', draw.hint, `is-pot is-stop ${draw.tone}`)
    : modelKpiHtml(label, fmtModelCount(draw.num), '票', draw.hint, 'is-pot');
}
function modelCardHtml(b) {
  const key = modelHealthKey(b);
  const [cls, label] = MODEL_HEALTH[key];
  const unknown = key === 'unknown';
  const lot = STATE.lottery && STATE.lottery.lottery_mode_enabled ? STATE.lottery : null;
  const poolPct = modelNum(b.pool_remaining_pct);
  /* 次数轴只反映原始剩余次数；Token 折算后的等效余量单独成格，二者不得混用 */
  const reqLeft = modelNum(b.remaining);
  const effLeft = modelNum(b.effective_remaining);
  let reqCap = modelNum(b.limit);
  /* 默认上限仅在没有其他比例来源、且不小于余量时才可作分母 */
  if (!reqCap && poolPct === null) {
    const def = modelNum(b.default_daily_limit);
    if (def > 0 && reqLeft !== null && def >= reqLeft) reqCap = def;
  }
  const reqs = modelAxis(reqLeft, reqCap, poolPct, fmtModelCount, ' 次', unknown);
  const toks = modelAxis(modelNum(b.tokens_remaining), modelNum(b.token_limit),
    modelNum(b.tokens_remaining_pct, b.token_remaining_pct), fmtModelTokens, '', unknown);
  /* 快照未同步时短板与冷却数均不可信，一律按待同步处理 */
  const neck = unknown ? '' : modelNeckKey(b);
  const [neckCls, neckLabel] = neck ? MODEL_NECK[neck] : ['b-dim', '短板待同步'];
  const cooling = unknown || neck === 'exhausted' || modelExhausted(b) ? 0 : Math.floor(modelNum(b.cooling_accounts) || 0);
  const effKnown = effLeft !== null && !(unknown && !effLeft);
  const rule = lotTicketRule(lot ? lot.config : null, String(b.id || '').includes('carbon'));
  const id = portalScrubText(b.id || b.display_name || '--');
  return `<article class="model-axis-card">
    <div class="model-axis-head">
      <span class="model-axis-name mono" title="${escHtml(portalScrubText(b.display_name || id))}">${escHtml(id)}</span>
      <span class="badge ${cls}">${label}</span>
    </div>
    <div class="model-kpis">
      ${modelKpiHtml(lot ? '上游等效总余量' : '上游等效余量', effKnown ? fmtModelCount(Math.max(0, effLeft)) : '待同步', effKnown ? '次' : '', '全池双轴折算')}
      ${lot ? modelPotKpiHtml(lot, b.id) : ''}
    </div>
    ${modelAxisHtml('次数余量', reqs, neck === 'requests')}
    ${modelAxisHtml('Token 余量', toks, neck === 'tokens')}
    <div class="model-pills">
      <span class="badge ${neckCls}">${neckLabel}</span>
      ${cooling > 0 ? `<span class="badge b-info tnum" title="临时冷却中的号，恢复后自动回池">冷却 ${escHtml(cooling)} 号</span>` : ''}
      <span class="badge b-dim tnum">${escHtml(`${lotTicketUnitText(rule)} · 输入上限 ${lotFmtTokens(rule.hard).replace(/\s+/g, '')}`)}</span>
    </div>
    <div class="model-axis-reset tnum"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>${escHtml(b.next_reset_bjt_label || STATE.resetHm || '16:00')} 重置</div>
  </article>`;
}
function portalEnabledBuckets(stRes) {
  return (Array.isArray(stRes.buckets) ? stRes.buckets : []).filter(b => b && b.enabled !== false);
}
/* 摇号每 6 秒轮询，status 只在进入模型页时更新：同池遥测取采样更新的一份；采样时刻缺失或相同时比较落地先后 */
function lotPoolIsNewer(stRes, b, lot, p) {
  const lotTs = lotSampledAt(lot, p);
  const stTs = lotEpochSec(stRes.sampled_at ?? stRes.snapshot_updated_at ?? b.sampled_at);
  if (lotTs && stTs && lotTs !== stTs) return lotTs > stTs;
  return Number(STATE.lotSnapshotAt || 0) >= Number(STATE.lastStatusAt || 0);
}
function modelLiveBucket(stRes, b) {
  const lot = STATE.lottery && STATE.lottery.lottery_mode_enabled ? STATE.lottery : null;
  const p = lot && (lot.pools || []).find(x => x && x.id === b.id);
  if (!p || !lotPoolIsNewer(stRes, b, lot, p)) return b;
  const out = Object.assign({}, b);
  const has = k => p[k] !== undefined && p[k] !== null;
  ['effective_remaining', 'limit', 'token_limit', 'all_daily_exhausted', 'next_reset_bjt_label']
    .forEach(k => { if (has(k)) out[k] = p[k]; });
  /* 短板与冷却数：新快照明确下发 null 即表示当前未知，须覆盖旧值 */
  ['bottleneck_axis', 'cooling_accounts'].forEach(k => { if (p[k] !== undefined) out[k] = p[k]; });
  /* 余量与百分比成对替换：新快照只给其中一项时，另一项的旧值一并作废，避免新旧混算 */
  [['remaining', 'pool_remaining_pct'], ['tokens_remaining', 'tokens_remaining_pct']].forEach(pair => {
    if (pair.some(has)) pair.forEach(k => { out[k] = has(k) ? p[k] : null; });
  });
  if (has('tokens_remaining') || has('tokens_remaining_pct')) out.token_remaining_pct = null;
  /* 收锅、低于起申线等摇号专属原因不代表上游状态，不带入模型健康度 */
  const upstream = ['all_daily_exhausted', 'upstream_daily_exhausted', 'snapshot_unavailable', 'upstream_unavailable'].includes(p.block_reason);
  if (Object.prototype.hasOwnProperty.call(MODEL_HEALTH, p.health)) {
    out.health = p.health;
    out.all_daily_exhausted = p.all_daily_exhausted === true;
    out.block_reason = upstream ? p.block_reason : '';
  } else if (upstream) out.block_reason = p.block_reason;
  if (modelHealthKey(out) === 'unknown' || out.block_reason === 'snapshot_unavailable') {
    out.bottleneck_axis = null;
    out.cooling_accounts = null;
  }
  return out;
}
/* 票仓概况与模型页共用同一份合并后的遥测，两页口径一致 */
function renderModelsPage(stRes) {
  const buckets = portalEnabledBuckets(stRes).map(b => modelLiveBucket(stRes, b));
  const healthKeys = buckets.map(modelHealthKey);
  const bmEl = document.getElementById('heroBucketMetric');
  if (bmEl) bmEl.textContent = `${healthKeys.filter(k => k === 'ok' || k === 'busy').length} / ${buckets.length}`;
  const phEl = document.getElementById('heroPoolHealth');
  if (phEl) phEl.textContent = modelPoolHealthText(healthKeys);

  const badge = document.getElementById('modelsResetBadge');
  if (badge) badge.textContent = `北京时间 ${STATE.resetHm || '16:00'} 重置`;
  syncCountdownText();
  const grid = document.getElementById('modelsDualGrid');
  if (!grid) return;
  /* 只展示后端实际下发且启用的模型，主力模型固定在前，不再为缺席模型占位 */
  const flagships = MODEL_FLAGSHIPS.map(id => buckets.find(b => b.id === id)).filter(Boolean);
  const others = buckets.filter(b => !MODEL_FLAGSHIPS.includes(b.id));
  grid.innerHTML = flagships.concat(others).map(modelCardHtml).join('')
    || '<div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无启用的模型</div><div class="empty-sub">模型启用后会显示在这里。</div></div>';
}

function renderStatus(stRes) {
  STATE.lastStatus = stRes;
  STATE.lastStatusAt = Date.now();
  if (stRes.site_title) document.title = stRes.site_title;
  const maintClosed = Boolean(stRes.maintenance_closed);
  const maintMsg = String(stRes.maintenance_message || '').trim() || '雲猫小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
  const maintChanged = Boolean(STATE.maintenanceClosed) !== maintClosed;
  STATE.maintenanceClosed = maintClosed;
  STATE.maintenanceMessage = maintMsg;
  const pMaintBox = document.getElementById('portalMaintenanceBox');
  const pMaintMsg = document.getElementById('portalMaintenanceMsg');
  if (pMaintBox) pMaintBox.classList.toggle('hidden', !maintClosed);
  if (pMaintMsg) pMaintMsg.textContent = maintMsg;
  if (STATE.lottery) { try { renderLotteryApplyBox(); } catch {} }
  if (STATE.lottery && maintChanged) { try { renderReputationSection(STATE.lottery); } catch {} }
  renderAnnouncementCard(document.getElementById('announcementBox'), stRes.active_announcement);
  if (stRes.public_base_url) STATE.baseOrigin = stRes.public_base_url.replace(/\/+$/, '');
  document.getElementById('oaiBaseUrl').textContent = `${STATE.baseOrigin}/v1`;
  document.getElementById('gemBaseUrl').textContent = STATE.baseOrigin;
  renderHeroEndpoint(STATE.baseOrigin);

  STATE.resetSec = Number(stRes.seconds_until_reset ?? STATE.resetSec ?? 0);
  STATE.resetHm = getBjtResetHm(stRes);
  syncResetHmLabels();
  renderModelsPage(stRes);

  /* status 若携带信誉数据则同步刷新横幅；仅在已登录门户内生效 */
  if (stRes.standing_notice && typeof stRes.standing_notice === 'object') {
    try { renderStandingNotice(stRes.standing_notice); } catch {}
  } else if (STATE.lastUser && STATE.standingNotice !== undefined) {
    try { renderStandingNotice(); } catch {}
  }
}

const STANDING_FOLD_KEY = 'egg_standing_folded_uid';

function fmtStandingCountdown(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  return h > 0 ? `${h} 小时 ${m} 分` : `${m} 分`;
}

/* 横幅由 render 反复重绘，点击委托仅在脚本顶层单次注册，动作一律走显式白名单 */
document.addEventListener('click', e => {
  const btn = e.target instanceof Element ? e.target.closest('[data-boot-action]') : null;
  if (!btn) return;
  switch (btn.dataset.bootAction) {
    case 'standing-appeal': openStandingAppeal(); break;
    case 'standing-fold': toggleStandingBanner(); break;
    case 'probe-v1-models': probeV1Models(); break;
    default: break;
  }
});

/* ---------- /v1/models 连接实测：只展示本机真实往返耗时，失败如实报错 ---------- */
const MODELS_PROBE_TIMEOUT_MS = 15000;
let MODELS_PROBE_SEQ = 0;
function setModelsProbe(cls, text, busy) {
  const el = document.getElementById('modelsProbeStatus');
  if (el) { el.className = `badge tnum ${cls}`; el.textContent = text; }
  const btn = document.getElementById('modelsProbeBtn');
  if (btn) btn.disabled = Boolean(busy);
}
/* 换 Key 或换账号后旧结果不再成立：作废在途实测并恢复默认文案 */
function resetModelsProbe() {
  MODELS_PROBE_SEQ++;
  setModelsProbe('b-primary', '热快照秒连就绪', false);
}
window.resetV1ModelsProbe = resetModelsProbe;
async function probeV1Models() {
  const key = STATE.rawKey;
  if (!key) { setModelsProbe('b-warn', '暂无可用 Key', false); return; }
  const session = STATE.sessionSeq;
  const seq = ++MODELS_PROBE_SEQ;
  setModelsProbe('b-info', '实测中…', true);
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), MODELS_PROBE_TIMEOUT_MS);
  let cls = 'b-err';
  let text;
  try {
    const t0 = performance.now();
    const r = await fetch('/v1/models', { headers: { Authorization: 'Bearer ' + STATE.rawKey }, cache: 'no-store', signal: ctl.signal });
    const body = await r.text();
    const ms = Math.max(1, Math.round(performance.now() - t0));
    let list = null;
    try { list = JSON.parse(body).data; } catch {}
    if (r.status === 401) text = 'Key 未通过校验 · HTTP 401';
    else if (!r.ok) text = `实测失败 · HTTP ${r.status}`;
    else if (!Array.isArray(list)) text = '实测失败 · 返回异常';
    else { cls = 'b-ok'; text = `实测 ${ms} ms`; }
  } catch {
    text = ctl.signal.aborted ? '实测失败 · 超时' : '实测失败 · 网络错误';
  } finally {
    clearTimeout(timer);
  }
  if (seq !== MODELS_PROBE_SEQ) return;
  if (STATE.sessionSeq !== session || STATE.rawKey !== key) { resetModelsProbe(); return; }
  setModelsProbe(cls, text, false);
}

function openStandingAppeal() {
  switchPortalPage('profile');
  /* 等页面切换完成布局后再定位申诉卡片 */
  requestAnimationFrame(() => {
    const card = document.getElementById('lotAppealCard');
    if (card) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
}

function toggleStandingBanner() {
  const el = document.getElementById('standingNoticeBanner');
  if (!el) return;
  const folded = !el.classList.contains('folded');
  el.classList.toggle('folded', folded);
  const uid = el.dataset.latestUid || '';
  try {
    if (folded && uid) localStorage.setItem(STANDING_FOLD_KEY, uid);
    else localStorage.removeItem(STANDING_FOLD_KEY);
  } catch {}
  const btn = document.getElementById('standingFoldBtn');
  if (btn) {
    btn.textContent = folded ? '展开' : '收起';
    btn.setAttribute('aria-expanded', folded ? 'false' : 'true');
  }
}

/* 头像仅允许站内代理路径（如 /api/portal/avatar/...），禁止外部直连 */
function portalSafeAvatar(url) {
  const u = String(url || '').trim();
  if (/\d{15,22}/.test(u)) return '';
  if ((u.startsWith('/api/portal/avatar/') || u.startsWith('/__zy/admin/avatar/')) && !u.includes('..') && !u.includes('\\')) return u;
  return '';
}

/* 无参调用时复用最近一次信誉数据，并合并最新摇号状态（冻结/层数），供轮询刷新横幅 */
function standingNoticeFromState() {
  const base = Object.assign({}, STATE.standingNotice || {});
  const my = STATE.lottery && STATE.lottery.my_status;
  if (my && typeof my === 'object') {
    if (my.standing_notice && typeof my.standing_notice === 'object') Object.assign(base, my.standing_notice);
    if (my.application_frozen != null) base.application_frozen = Boolean(my.application_frozen);
    if (my.penalty_stacks != null) base.penalty_stacks = my.penalty_stacks;
  }
  return base;
}

function renderStandingNotice(sn) {
  const el = document.getElementById('standingNoticeBanner');
  if (!el) return;
  if (sn === undefined) sn = standingNoticeFromState();
  else STATE.standingNotice = sn || null;
  sn = sn || {};
  const stacks = Number(sn.penalty_stacks || 0);
  const strikes = Number(sn.code_strike_count || 0);
  const junk = Number(sn.active_junk_strikes || 0);
  const events = Array.isArray(sn.events) ? sn.events : [];
  const isAdmin = Boolean(STATE.lastUser && STATE.lastUser.is_admin === true);
  const isBanned = sn.is_banned === true || Boolean(STATE.lastUser && STATE.lastUser.is_banned === true);
  const show = isBanned || stacks > 0 || strikes > 0 || junk > 0 || Boolean(sn.application_frozen) || events.length > 0;
  if (!show) {
    el.classList.add('hidden');
    el.classList.remove('folded', 'is-warn');
    el.innerHTML = '';
    delete el.dataset.latestUid;
    return;
  }
  const latest = events[0] || null;
  const latestUid = latest && latest.event_uid ? String(latest.event_uid) : '';
  let foldedUid = '';
  try { foldedUid = localStorage.getItem(STANDING_FOLD_KEY) || ''; } catch {}
  const folded = Boolean(latestUid) && foldedUid === latestUid;
  const warn = isBanned || stacks > 0 || strikes > 0 || junk > 0 || Boolean(sn.application_frozen);

  const chips = [];
  if (isBanned) chips.push(`<span class="p-standing-chip is-err">${PORTAL_STANDING_TEXT.banned}</span>`);
  if (sn.application_frozen) chips.push(`<span class="p-standing-chip is-err">${PORTAL_STANDING_TEXT.frozen}</span>`);
  if (isAdmin && !isBanned) chips.push(`<span class="p-standing-chip">${PORTAL_STANDING_TEXT.adminExempt}</span>`);
  else if (STATE.maintenanceClosed) chips.push(`<span class="p-standing-chip is-warn">${PORTAL_STANDING_TEXT.maintenance}</span>`);
  chips.push(`<span class="p-standing-chip ${stacks > 0 ? 'is-warn' : ''} tnum">DEBUFF ${stacks}/${Number(sn.penalty_cap ?? 4)} 层</span>`);
  chips.push(`<span class="p-standing-chip ${junk > 0 ? 'is-warn' : ''} tnum">水字告警 ${junk}/${Number(sn.junk_strike_limit ?? 4)}</span>`);
  chips.push(`<span class="p-standing-chip ${strikes > 0 ? 'is-warn' : ''} tnum">防码拦截 ${strikes}/${Number(sn.code_strike_limit ?? 3)}</span>`);
  const decayAt = Number(sn.next_auto_decay_at || 0);
  if (stacks > 0 && decayAt > 0) {
    const left = decayAt - Math.floor(Date.now() / 1000);
    chips.push(`<span class="p-standing-chip tnum" title="连续 72 小时无新违规后自动减免一层">72h 自愈 ${left > 0 ? fmtStandingCountdown(left) : '即将生效'}</span>`);
  }

  const evHtml = latest ? `
      <div class="p-standing-event">
        <div class="p-standing-title">${escHtml(portalScrubText(latest.title || latest.kind || '信誉变动'))}</div>
        ${latest.detail ? `<div class="p-standing-detail">${escHtml(portalScrubText(latest.detail || ''))}</div>` : ''}
        ${Number(latest.created_at) > 0 && typeof fmtLocalTime === 'function' ? `<div class="p-standing-time muted tnum">${escHtml(fmtLocalTime(latest.created_at))}</div>` : ''}
      </div>` : '';

  el.dataset.latestUid = latestUid;
  el.classList.toggle('is-warn', warn);
  el.classList.toggle('folded', folded);
  el.innerHTML = `
    <div class="p-standing-head">
      <span class="p-standing-label">信誉与风控</span>
      <div class="p-standing-chips">${chips.join('')}</div>
      <div class="p-standing-actions">
        <button class="btn btn-tonal btn-sm" type="button" data-boot-action="standing-appeal">信誉申诉</button>
        <button class="btn btn-ghost btn-sm" type="button" id="standingFoldBtn" aria-expanded="${folded ? 'false' : 'true'}" data-boot-action="standing-fold">${folded ? '展开' : '收起'}</button>
      </div>
    </div>
    <div class="p-standing-body">${evHtml}</div>`;
  el.classList.remove('hidden');
}

async function refreshSessionGate(reason, message) {
  const previous = STATE.lastGate;
  try {
    const response = await fetch('/api/portal/gate', { cache: 'no-store' });
    if (!response.ok) return;
    const gate = await response.json();
    // 只更新触发请求的这次门禁，避免迟到的响应覆盖新会话。
    if (gate && gate.ok !== false && STATE.view === 'gate' && STATE.lastGate === previous) {
      showGateView(gate, reason, message);
    }
  } catch {
    // 网络异常时保留首次渲染的门禁和登录失效原因。
  }
}

function showBannedSession(meRes) {
  if (window.ZyLayoutPrefs) window.ZyLayoutPrefs.abortPending('portal');
  resetPortalSession();
  clearPortalAppealDrafts();
  STATE.adminTerminal = null;
  STATE.lastUser = meRes.user;
  if (typeof window.syncZyPanelDeck === 'function') window.syncZyPanelDeck({ surface: 'portal', closeMenus: true, clearTemp: true });
  STATE.rawKey = '';
  STATE.maskedKey = '';
  STATE.showKey = false;
  STATE.keyDestroyed = false;
  const keyDisplay = document.getElementById('myKeyDisplay');
  if (keyDisplay) keyDisplay.textContent = 'sk-••••••••';
  renderBannedView(meRes);
  switchView('banned');
}

/* 管理终端状态只认服务端下发；单调序号确保旧 /me 响应绝不覆盖更新的核验或锁定/解锁结果 */
function syncAdminTerminal(meRes, reqSeq) {
  if (typeof reqSeq === 'number' && reqSeq < STATE.adminTerminalAppliedSeq) return;
  STATE.adminTerminalAppliedSeq = typeof reqSeq === 'number' ? reqSeq : ++STATE.adminTerminalSeq;
  const wasUnlocked = portalAdminUnlocked();
  const wasUnavailable = STATE.adminTerminal?.auth_unavailable === true;
  const terminal = meRes.user && meRes.user.is_admin === true && !meRes.user.is_banned
    && meRes.admin_terminal && typeof meRes.admin_terminal === 'object'
    ? meRes.admin_terminal : null;
  /* 认证主站失联时无法核验租约，一律按未解锁处理 */
  STATE.adminTerminal = terminal && terminal.auth_unavailable === true
    ? Object.assign({}, terminal, { unlocked: false, unlock_expires_at: 0 }) : terminal;
  STATE.adminTerminalCheckedAt = Date.now();
  if (!STATE.adminTerminal) closePortalAdminUnlock();
  else if (typeof refreshPortalAdminUnlock === 'function') refreshPortalAdminUnlock(wasUnavailable);
  syncPortalAdminLockBtn();
  if (STATE.view !== 'portal' || !window.PORTAL_TREE_CTRL) return;
  /* 解锁态翻转时『中心』归属改变，菜单须回到当前页所在层级；否则就地重绘，保留浏览位置 */
  if (portalAdminUnlocked() !== wasUnlocked) window.PORTAL_TREE_CTRL.syncActive();
  else window.PORTAL_TREE_CTRL.render();
}

function renderConnectInfo(meRes, opts) {
  // Populate authenticated user, key, activation, and personal quota.
  STATE.lastUser = meRes.user;
  syncAdminTerminal(meRes, opts ? opts.adminReqSeq : undefined);
  /* 仅正常登录会走到这里；旧节点不下发 layout_prefs 时保留本地布局 */
  if (window.ZyLayoutPrefs && meRes.layout_prefs) window.ZyLayoutPrefs.applySnapshot('portal', meRes.layout_prefs);
  STATE.lastQuota = meRes.quota || {};
  STATE.activation = meRes.activation || null;
  STATE.keyDestroyed = Boolean(meRes.key.destroyed);
  const keyBefore = STATE.rawKey;
  STATE.rawKey = STATE.keyDestroyed ? '' : (meRes.key.key_value || '');
  if (STATE.rawKey !== keyBefore) resetModelsProbe();
  STATE.maskedKey = meRes.key.key_preview || 'sk-••••••••';
  STATE.showKey = false;
  STATE.resetSec = Number((meRes.quota && meRes.quota.seconds_until_reset) || 0);
  if (meRes.quota && (meRes.quota.reset_bjt_hm || meRes.quota.seconds_until_reset)) STATE.resetHm = getBjtResetHm(meRes.quota);

  renderKeyStateUI();
  const rawUname = meRes.user.display_name || meRes.user.global_name || meRes.user.username || '社区成员';
  const uname = /^\d{15,22}$/.test(rawUname) ? '社区成员' : (typeof portalScrubText === 'function' ? portalScrubText(rawUname) : rawUname);
  const tierName = (meRes.quota && meRes.quota.tier_name) || meRes.user.tier_name || '默认档';
  const rpm = (meRes.quota && meRes.quota.rpm_limit) ?? '--';
  const isAdmin = meRes.user.is_admin === true;
  const adminBadgeHtml = isAdmin ? '<span class="badge b-ultra admin-badge" title="' + PORTAL_STANDING_TEXT.adminExempt + '">管理员直通</span>' : '';
  document.getElementById('userMeta').innerHTML = `${escHtml(`${uname} · 档位 ${tierName} · 限速 ${rpm} 次/分`)}${adminBadgeHtml ? ` ${adminBadgeHtml}` : ''}`;
  renderActivationCard();
  syncCountdownText();

  document.getElementById('oaiBaseUrl').textContent = `${STATE.baseOrigin}/v1`;
  document.getElementById('gemBaseUrl').textContent = STATE.baseOrigin;
  renderHeroEndpoint(STATE.baseOrigin);

  // 个人名片随最新会话同步，切换账号后刷新接入页即时生效。
  const safeAvatar = portalSafeAvatar(meRes.user.avatar_url);
  renderProfileCard(uname, tierName, safeAvatar);

  // 饭票页原地刷新可能换了账号：立即切换树菜单的身份、钉住偏好与安全道；首次加载由 loadPortal 在切换视图后同步。
  if (STATE.view === 'portal' && window.PORTAL_TREE_CTRL && typeof window.PORTAL_TREE_CTRL.syncIdentity === 'function') {
    window.PORTAL_TREE_CTRL.syncIdentity();
  }
}

async function loadPortal(preferredPage) {
  const wantPage = typeof preferredPage === 'string' ? resolvePortalPage(preferredPage) : '';
  const session = STATE.sessionSeq;
  switchView('boot');
  const urlParams = new URLSearchParams(window.location.search);
  const urlReason = urlParams.get('reason') || '';
  const urlError = urlParams.get('error') || '';
  const loginOk = urlParams.get('login') === 'success';

  // 1) Strict Gate Handshake: only call /api/portal/me first.
  const adminReqSeq = ++STATE.adminTerminalSeq;
  let meStatus = 0;
  let meRes = {};
  try {
    const r = await fetch('/api/portal/me', { cache: 'no-store' });
    meStatus = r.status;
    meRes = await r.json().catch(() => ({}));
  } catch {
    if (STATE.sessionSeq !== session) return;
    showGateView(STATE.lastGate, 'discord_api_error', '无法连接门户服务，请稍后刷新重试。');
    return;
  }

  // 等待期间会话已被重置（退出或失效）时，丢弃这次迟到的身份响应。
  if (STATE.sessionSeq !== session) return;

  if (meStatus === 503 && meRes?.error === 'site_maintenance') {
    enterMaintenanceGate(meRes);
    return;
  }

  // 2) HTTP 401 or not logged_in -> render full-screen Gate View in-place (never call /api/portal/status).
  const meReason = typeof meRes.reason === 'string' ? meRes.reason : '';
  const meMessage = typeof meRes.message === 'string' ? meRes.message.trim() : '';
  const gateReason = urlReason || meReason || 'unauthenticated';
  const gateMsg = urlError || (urlReason ? getReasonMessage(urlReason) : (meReason && meReason !== 'unauthenticated' ? meMessage : ''));
  if (meStatus === 401 || !meRes.logged_in || !meRes.user) {
    showGateView(meRes.gate, gateReason, gateMsg);
    return;
  }

  // 2b) Banned within 7-day appeal window -> dedicated banned view (no key, never call /api/portal/status).
  if (meRes.user_state === 'banned') {
    if (loginOk || urlReason || urlError) window.history.replaceState({}, '', window.location.pathname);
    showBannedSession(meRes);
    return;
  }
  STATE.banInfo = null;
  STATE.banRemSec = 0;

  // 2c) Logged in but no key issued -> gate view.
  if (!meRes.key) {
    showGateView(meRes.gate, gateReason, gateMsg);
    return;
  }

  // 3) Clean OAuth query params once inside authenticated portal, preserving any deep-link hash.
  const initPage = wantPage || resolvePortalPage(window.location.hash);
  if (loginOk || urlReason || urlError) {
    const nextHash = initPage ? '#' + initPage : (window.location.hash || '');
    window.history.replaceState({}, '', window.location.pathname + nextHash);
    if (loginOk) showToast('欢迎回来！饭票已为你刷新');
  }

  renderConnectInfo(meRes, { adminReqSeq });
  renderStandingNotice(meRes.standing_notice || (meRes.lottery && meRes.lottery.my_status && meRes.lottery.my_status.standing_notice) || null);
  renderLotterySnapshot(meRes.lottery || null);
  switchView('portal');
  /* 先占用单飞标记再切页：直达模型页时不重复请求 /api/portal/status */
  const loading = { session };
  STATE.statusLoading = loading;
  try {
    switchPortalPage(initPage || 'lottery', Boolean(initPage));
    /* 视图与身份均就绪后，再按当前成员恢复树菜单钉住偏好 */
    if (window.PORTAL_TREE_CTRL && typeof window.PORTAL_TREE_CTRL.syncIdentity === 'function') window.PORTAL_TREE_CTRL.syncIdentity();
    startLotteryPoll();
    await loadPortalStatus(session);
  } finally {
    if (STATE.statusLoading === loading) STATE.statusLoading = null;
  }
}

// 4) Fetch gated /api/portal/status after authentication succeeds.
async function loadPortalStatus(session) {
  const isStale = () => STATE.sessionSeq !== session || STATE.view !== 'portal';
  try {
    const sr = await fetch('/api/portal/status', { cache: 'no-store' });
    if (isStale()) return;
    if (sr.status === 401) {
      const sj = await sr.json().catch(() => ({}));
      if (isStale()) return;
      showGateView(STATE.lastGate, sj.reason || 'unauthenticated', sj.message || '登录态已失效，请重新登录。');
      return;
    }
    if (sr.status === 503) {
      const sj = await sr.json().catch(() => ({}));
      if (isStale()) return;
      if (sj?.error === 'site_maintenance') {
        enterMaintenanceGate(sj);
        return;
      }
    }
    if (sr.ok) {
      const stRes = await sr.json().catch(() => ({}));
      if (isStale()) return;
      renderStatus(stRes);
    }
  } catch {
    if (isStale()) return;
    document.getElementById('portalAlert').innerHTML = '<span>暂时无法获取模型池状态，请稍后刷新。</span>';
    document.getElementById('portalAlert').classList.remove('hidden');
  }
}

function syncBanCountdown() {
  const el = document.getElementById('banCountdown');
  if (!el) return;
  const bi = STATE.banInfo || {};
  const untilStr = bi.ban_expires_at ? fmtBjtDateTime(bi.ban_expires_at) : '';
  const startEl = document.getElementById('banStartText');
  if (startEl) startEl.textContent = `封禁开始：${bi.banned_at ? `北京时间 ${fmtBjtDateTime(bi.banned_at)}` : '--'}`;
  if (STATE.banRemSec > 0) {
    el.textContent = `申诉期剩余 ${fmtDurationDHM(STATE.banRemSec)}${untilStr ? ` · 北京时间 ${untilStr} 截止` : ''}`;
  } else {
    el.textContent = untilStr ? `申诉期已截止（北京时间 ${untilStr}），等待系统处理` : '--';
  }
}

function renderBanAppealBlock() {
  const bi = STATE.banInfo || {};
  const ap = bi.active_appeal || null;
  const statusEl = document.getElementById('banAppealStatus');
  const formEl = document.getElementById('banAppealForm');
  const input = document.getElementById('banAppealInput');
  if (ap && (!ap.status || ap.status === 'pending')) {
    /* 提交期间的编辑不得滞留在隐藏表单中 */
    if (input) { input.value = ''; input.disabled = true; }
    const ts = ap.created_at || ap.submitted_at || ap.ts || '';
    const tsStr = ts ? fmtBjtDateTime(ts) : '';
    if (statusEl) {
      statusEl.innerHTML = `<div><span class="badge b-info">审核中</span> 申诉已提交，管理员将在封禁期内处理。</div>
        <div class="muted" style="margin-top:6px;">申诉理由：${escHtml(portalScrubText(ap.user_reason || ap.reason || '--'))}</div>
        ${tsStr ? `<div class="muted tnum" style="margin-top:4px;">提交时间：北京时间 ${escHtml(tsStr)}</div>` : ''}`;
      statusEl.classList.remove('hidden');
    }
    if (formEl) formEl.classList.add('hidden');
  } else {
    if (statusEl) { statusEl.classList.add('hidden'); statusEl.innerHTML = ''; }
    if (formEl) formEl.classList.remove('hidden');
    if (input) input.disabled = false;
  }
}

function renderBannedView(meRes) {
  const bi = (meRes && meRes.ban_info) || {};
  STATE.banInfo = bi;
  STATE.banRemSec = Math.max(0, Math.floor(Number(bi.remaining_seconds || 0)));
  const titleEl = document.getElementById('banTitle');
  if (titleEl) titleEl.textContent = PORTAL_STANDING_TEXT.banned;
  const reasonEl = document.getElementById('banReasonText');
  if (reasonEl) reasonEl.textContent = portalScrubText(String(bi.ban_reason || '').trim() || '管理员未填写具体原因');
  const banCount = Number(bi.ban_count || 0);
  const countEl = document.getElementById('banCountText');
  if (countEl) countEl.textContent = `累计封禁前科 ${banCount} / 3 次（满 3 次永久禁入；7 天内未申诉或驳回自动计入 +1）`;
  syncBanCountdown();
  renderBanAppealBlock();
}

async function submitBanAppeal() {
  const input = document.getElementById('banAppealInput');
  const btn = document.getElementById('banAppealSubmitBtn');
  /* 提交进行中不重复处理，避免校验分支提前解锁输入框 */
  if (btn && btn.disabled) return;
  const reason = String((input && input.value) || '').trim();
  /* 取值后立即清空并锁定，避免原始数字 ID 在 401 或网络错误后滞留页面 */
  STATE.appealDraft = '';
  if (input) { input.value = ''; input.disabled = true; }
  if (reason.length < 6) {
    showToast('申诉理由请至少输入 6 个字');
    if (input) { input.disabled = false; input.focus(); }
    return;
  }
  if (reason.length > 800) {
    showToast('申诉理由不能超过 800 字');
    if (input) { input.disabled = false; input.focus(); }
    return;
  }
  if (btn) { btn.disabled = true; btn.textContent = '提交中…'; }
  const appealSession = STATE.sessionSeq;
  const isStale = () => STATE.sessionSeq !== appealSession || STATE.view !== 'banned';
  try {
    const r = await fetch('/api/portal/appeals', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
      body: JSON.stringify({ reason }),
    });
    const j = await r.json().catch(() => ({}));
    if (isStale()) return;
    if (r.status === 503 && j?.error === 'site_maintenance') { clearPortalAppealDrafts(); enterMaintenanceGate(j); return; }
    if (r.status === 401) {
      clearPortalAppealDrafts();
      showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效，请重新登录。');
      return;
    }
    if (!r.ok || j.ok === false) {
      clearPortalAppealDrafts();
      if (input) input.disabled = false;
      showToast(j.message || '申诉提交失败，请稍后重试');
      return;
    }
    if (j && j.ban_info) {
      renderBannedView({ ban_info: (j && j.ban_info) || STATE.banInfo });
    } else if (typeof loadPortal === 'function') {
      await loadPortal();
      if (STATE.sessionSeq !== appealSession) return;
    } else {
      renderBannedView({ ban_info: STATE.banInfo });
    }
    showToast(j.message || '申诉已提交，请耐心等待管理员审核');
  } catch {
    if (isStale()) return;
    clearPortalAppealDrafts();
    if (input) input.disabled = false;
    showToast('网络错误，请稍后重试');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '提交申诉'; }
  }
}
window.submitBanAppeal = submitBanAppeal;

/* 已触发过到期核验的租约时点：同一到期时间只核验一次，避免本机时钟偏快时每秒重复请求 */
let ADMIN_EXPIRY_CHECKED = 0;
setInterval(() => {
  if (STATE.resetSec > 0) STATE.resetSec -= 1;
  syncCountdownText();
  if (STATE.view === 'portal' && STATE.lottery && STATE.lottery.lottery_mode_enabled) {
    if (STATE.lottery.current_open_window && STATE.lotWindowRemSec > 0) {
      STATE.lotWindowRemSec -= 1;
      if (STATE.lotWindowRemSec === 0) refreshLotterySilent();
    } else if (!STATE.lottery.current_open_window && STATE.lottery.next_window && STATE.lotNextOpenSec > 0) {
      STATE.lotNextOpenSec -= 1;
      if (STATE.lotNextOpenSec === 0) refreshLotterySilent();
    }
    renderLotteryClockOnly();
    syncTicketExpiryClock();
  }
  /* 管理解锁到期：『中心』立即回到「用户」终端，并核验一次租约是否已在管理端续期 */
  if (STATE.view === 'portal' && STATE.adminTerminal && STATE.adminTerminal.unlocked
    && Number(STATE.adminTerminal.unlock_expires_at || 0) > 0
    && Date.now() / 1000 >= Number(STATE.adminTerminal.unlock_expires_at)) {
    const expiredAt = Number(STATE.adminTerminal.unlock_expires_at);
    STATE.adminTerminal.unlocked = false;
    syncPortalAdminLockBtn();
    if (window.PORTAL_TREE_CTRL) window.PORTAL_TREE_CTRL.syncActive();
    /* 后台标签页不发请求，也不占用本次核验额度；切回时由 visibilitychange 补查 */
    if (!document.hidden && ADMIN_EXPIRY_CHECKED !== expiredAt) {
      ADMIN_EXPIRY_CHECKED = expiredAt;
      recheckPortalAdminTerminal(true);
    }
  }
  if (STATE.view === 'banned' && STATE.banInfo && STATE.banRemSec > 0) {
    STATE.banRemSec -= 1;
    syncBanCountdown();
    if (STATE.banRemSec === 0) loadPortal();
  }
}, 1000);

loadPortal();
