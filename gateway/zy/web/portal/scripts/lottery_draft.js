function fmtMMSS(sec) {
  sec = Math.max(0, Math.floor(sec));
  const h = Math.floor(sec / 3600);
  const m = String(Math.floor((sec % 3600) / 60)).padStart(2, '0');
  const s = String(sec % 60).padStart(2, '0');
  return h > 0 ? `${String(h).padStart(2, '0')}:${m}:${s}` : `${m}:${s}`;
}

function stopLotteryPoll() {
  if (STATE.lotPollTimer) {
    clearInterval(STATE.lotPollTimer);
    STATE.lotPollTimer = null;
  }
}

function startLotteryPoll() {
  stopLotteryPoll();
  STATE.lotPollTimer = setInterval(() => {
    if (!document.hidden && !document.getElementById('portalView').classList.contains('hidden')) {
      refreshLotterySilent();
    }
  }, 6000);
}

window.bumpLotStateEpoch = function () {
  STATE.lotStateEpoch = Number(STATE.lotStateEpoch || 0) + 1;
  return STATE.lotStateEpoch;
};
/* 所有 /api/portal/lottery 读取共用一套序号：发出前登记，渲染前核验。
   发出后有写操作、或更晚发出的读取已先落地时返回 false，该快照必须丢弃 */
window.beginLotGet = function () {
  return { epoch: STATE.lotStateEpoch, seq: ++STATE.lotGetSeq };
};
window.commitLotGet = function (tok) {
  if (tok.epoch !== STATE.lotStateEpoch || tok.seq < STATE.lotAppliedGetSeq) return false;
  STATE.lotAppliedGetSeq = tok.seq;
  return true;
};

async function refreshLotterySilent() {
  if (STATE.view !== 'portal') return;
  const session = STATE.sessionSeq;
  const userBefore = STATE.lastUser;
  const subjBefore = window.ZyLayoutPrefs && typeof window.ZyLayoutPrefs.subjectKey === 'function' ? window.ZyLayoutPrefs.subjectKey('portal') : '';
  const tok = window.beginLotGet();
  const isStale = () => {
    const subjNow = window.ZyLayoutPrefs && typeof window.ZyLayoutPrefs.subjectKey === 'function' ? window.ZyLayoutPrefs.subjectKey('portal') : '';
    return STATE.sessionSeq !== session || STATE.view !== 'portal'
      || (typeof portalSameAccount === 'function' && !portalSameAccount(userBefore, subjBefore, STATE.lastUser, subjNow));
  };
  try {
    const r = await fetch('/api/portal/lottery', { cache: 'no-store' });
    if (isStale()) return;
    if (r.status === 401) {
      const sj = await r.json().catch(() => ({}));
      if (isStale()) return;
      showGateView(STATE.lastGate, sj.reason || 'unauthenticated', sj.message || '登录态已失效，请重新登录。');
      return;
    }
    if (r.status === 503) {
      const sj = await r.json().catch(() => ({}));
      if (isStale()) return;
      if (sj?.error === 'site_maintenance') enterMaintenanceGate(sj);
      return;
    }
    if (r.ok) {
      const lot = await r.json().catch(() => null);
      if (lot && !isStale() && window.commitLotGet(tok)) {
        renderLotterySnapshot(lot);
        /* 同步刷新信誉横幅：优先使用最新 standing_notice，否则合并最新 my_status */
        const my = lot.my_status || {};
        const sn = lot.standing_notice || my.standing_notice;
        if (typeof renderStandingNotice === 'function') {
          try { if (sn && typeof sn === 'object') renderStandingNotice(sn); else renderStandingNotice(); } catch {}
        }
      }
    }
  } catch {}
}

/* 兜底：遮蔽文本中夹带的 15~22 位纯数字 Discord ID */
function portalScrubText(s) {
  return String(s == null ? '' : s).replace(/(^|[^\d])\d{15,22}(?!\d)/g, '$1***');
}

function calcWeightPreview(pool, q, lot) {
  const cfg = (lot && lot.config) || {};
  const my = (lot && lot.my_status) || {};
  const minC = Math.max(1, Number(pool.min_claim || 1));
  const alpha = Number(cfg.weight_alpha ?? 1.2);
  const mult = Number(my.user_weight_multiplier ?? 1);
  const ratio = minC / Math.max(minC, Number(q || minC));
  return Math.pow(ratio, alpha) * mult;
}

/* ---------- 局部更新、锅次标识与报名草稿保护（博弈台共用前两项） ---------- */
/* 用 next 的内容更新 live，但保留 keep 节点本身：拖动、焦点与输入法组合均不中断 */
function patchAroundNode(live, next, keep, nextKeep) {
  const olds = Array.from(live.childNodes);
  const news = Array.from(next.childNodes);
  const at = olds.findIndex(n => n.contains(keep));
  const to = news.findIndex(n => n.contains(nextKeep));
  if (at < 0 || to < 0) return false;
  const swap = (from, into, anchor) => {
    if (from.length === into.length) {
      from.forEach((n, i) => { if (!n.isEqualNode(into[i])) n.replaceWith(into[i]); });
      return;
    }
    from.forEach(n => n.remove());
    into.forEach(n => live.insertBefore(n, anchor));
  };
  swap(olds.slice(0, at), news.slice(0, to), olds[at]);
  swap(olds.slice(at + 1), news.slice(to + 1), null);
  if (olds[at] === keep) return true;
  Array.from(news[to].attributes).forEach(a => {
    if (olds[at].getAttribute(a.name) !== a.value) olds[at].setAttribute(a.name, a.value);
  });
  return patchAroundNode(olds[at], news[to], keep, nextKeep);
}
function htmlToFragment(html) {
  const tpl = document.createElement('template');
  tpl.innerHTML = html;
  return tpl.content;
}
/* 保留原滑块节点，仅同步取值范围与当前值 */
function syncRangeNode(live, next, value) {
  ['min', 'max'].forEach(k => { if (live[k] !== next.getAttribute(k)) live[k] = next.getAttribute(k); });
  const val = String(value);
  if (live.value !== val) live.value = val;
}
function lotWindowKey(win) {
  return win ? `${win.pt_date || win.bjt_date || ''}:${win.window_idx}` : '';
}
/* 加开锅的 window_idx 为 0，只按是否缺失判断 */
function lotExpectedWindow(win) {
  if (!win || win.window_idx == null) return {};
  return { expected_pt_date: String(win.pt_date || win.bjt_date || ''), expected_window_idx: Number(win.window_idx) };
}
/* ---------- V3.2 快照状态、可抽票数与多票归一（摇号、票仓、模型页共用） ---------- */
const LOT_AWAIT_TEXT = '正在同步开奖快照…';
const LOT_VOID_TEXT = '开奖快照超时免责流局';
/* 「我的」、信誉横幅与封禁页共用的身份与限制文案 */
const PORTAL_STANDING_TEXT = {
  maintenance: '技术性闭站维护中',
  frozen: '申请窗口已冻结',
  banned: '账号已封禁',
  adminExempt: '管理员直通（免闭站与摇号限制）',
};
function lotSnapState(...states) {
  if (states.includes('awaiting_snapshot')) return 'awaiting';
  return states.some(s => s === 'void_unsettled' || s === 'cancelled_outage' || s === 'void_outage') ? 'void' : '';
}
function lotWindowSnap(w) {
  return w ? lotSnapState(w.state, w.status, w.void_outage === true ? 'void_outage' : '') : '';
}
/* 休锅期大厅状态：有锅次在等快照即为 awaiting；否则看最近结束的一锅与本人申请是否流局 */
function lotHallSnap(lot) {
  const wins = (lot && lot.windows) || [];
  if (wins.some(w => lotWindowSnap(w) === 'awaiting')) return 'awaiting';
  const ended = wins.filter(w => w.settled || w.state === 'settled' || lotWindowSnap(w));
  const last = ended.reduce((a, w) => (!a || Number(w.end_ts || 0) >= Number(a.end_ts || 0) ? w : a), null);
  const app = ((lot && lot.my_status) || {}).current_application;
  return lotWindowSnap(last) || lotSnapState(app && app.status);
}
/* 仍在等待开奖的报名；已撤回、已开奖或已流局的记录不算已报名 */
function lotActiveApp(my) {
  const app = (my && my.current_application) || null;
  if (!app || lotSnapState(app.status) === 'void') return null;
  return ['cancelled', 'won', 'lost'].includes(app.status) ? null : app;
}
/* 本锅可抽票数；未下发时为 null，不得当作 0 */
function lotWindowPool(p) { return modelNum(p.window_pool ?? p.window_pool_available); }
/* 秒级时间戳；兼容毫秒与 ISO 字符串，无效时为 0 */
function lotEpochSec(v) {
  if (v === null || v === undefined || v === '') return 0;
  const n = Number(v);
  const sec = Number.isFinite(n) ? (n > 1e12 ? n / 1000 : n) : Date.parse(v) / 1000;
  return sec > 0 ? sec : 0;
}
function lotSampledAt(lot, p) {
  return lotEpochSec(lot.sampled_at ?? lot.snapshot_updated_at ?? p.sampled_at);
}
function lotGrantId(g) { return String(g.grant_id ?? g.id ?? ''); }
/* 名下全部饭票，可用票在前；旧接口没有 active_grants 时由 active_grant 与 paused_grants 按票号去重合并 */
function lotGrantList(my) {
  const m = my || {};
  const base = m.active_grant || null;
  const paused = (Array.isArray(m.paused_grants) ? m.paused_grants : []).filter(Boolean);
  const pausedIds = new Set(paused.map(lotGrantId));
  const full = Array.isArray(m.active_grants);
  const seen = new Set();
  const list = [];
  (full ? m.active_grants : [base, ...paused]).forEach(g => {
    if (!g || typeof g !== 'object') return;
    const id = lotGrantId(g);
    if (id && seen.has(id)) return;
    seen.add(id);
    /* 展示名与退票预览等字段可能只随 active_grant 下发，同票时补齐 */
    const item = Object.assign({}, base && id && lotGrantId(base) === id ? base : null, g);
    if (!full && pausedIds.has(id)) item.is_paused = true;
    list.push(item);
  });
  return list.filter(g => g.is_paused !== true).concat(list.filter(g => g.is_paused === true));
}
const LOT_WINDOW_CHANGED_TEXT = '当前摇号锅次已切换或已关窗，请确认新锅次后重新操作。';
const LOT_POOL_LOST_TEXT = '原选模型池已下线，请重新选择模型池后再提交';
const LOT_CLAMP_TEXT = '本锅可用余量已变化，已为你调整至当前上限，请确认后提交';
function lotApplyModalOpen() {
  const m = document.getElementById('lotApplyModal');
  return Boolean(m && m.classList.contains('open'));
}
/* 用最新快照核对草稿：换锅、关窗或原池消失时标记需重新确认；同锅同池仅在上限缩水时下调。返回本次是否发生下调 */
function syncLotDraft(lot) {
  if (!lot || !lot.lottery_mode_enabled) return false;
  const openW = lot.current_open_window || null;
  const key = lotWindowKey(openW);
  const hasDraft = Boolean(STATE.selectedBucketId);
  if (STATE.draftWindowKey !== key) {
    if (hasDraft && (STATE.draftWindowKey || STATE.lotDraftReconfirm) && STATE.lotDraftReconfirm !== 'pool') STATE.lotDraftReconfirm = 'window';
    STATE.draftWindowKey = key;
    STATE.lotDraftClamped = false;
  }
  if (!hasDraft) return false;
  const pool = (lot.pools || []).find(p => p.id === STATE.selectedBucketId);
  if (!pool) { STATE.lotDraftReconfirm = 'pool'; return false; }
  const minQ = Number(pool.min_claim || 1);
  const effMax = Number(pool.effective_max_claim ?? 0);
  if ((lotWindowPool(pool) || 0) < minQ || effMax < minQ) return false;
  if (Number(STATE.selectedQuota) > effMax) {
    STATE.selectedQuota = effMax;
    STATE.lotDraftClamped = true;
    return true;
  }
  return false;
}
/* 用户主动选池或报名成功后，草稿重新绑定当前锅次 */
function rebindLotDraft() {
  STATE.draftWindowKey = lotWindowKey(STATE.lottery && STATE.lottery.current_open_window);
  STATE.lotDraftReconfirm = '';
  STATE.lotDraftClamped = false;
}
/* 后端判定锅次已变：写回最新快照并提示，由用户确认后再次操作，绝不自动重投 */
async function handleLotWindowChanged(j) {
  window.bumpLotStateEpoch();
  if (j.lottery) renderLotterySnapshot(j.lottery);
  else await refreshLotterySilent();
  if (STATE.lotDraftReconfirm === 'window') STATE.lotDraftReconfirm = 'acked';
  showToast(j.message || LOT_WINDOW_CHANGED_TEXT);
}
/* 滑块按住或持有键盘焦点期间只做局部更新，松手且失焦后补一次完整同步 */
let lotApplyDeferred = false;
let lotPointerDown = false;
let appealComposingEl = null;
/* 等浏览器派发完本次指针与点击事件再重建节点，避免吞掉紧接着的按钮点击 */
function flushLotApplyBox() {
  if (!lotApplyDeferred) return;
  setTimeout(() => {
    if (lotApplyDeferred && !lotPointerDown && !STATE.lotRangeDrag) renderLotteryApplyBox(true);
  }, 0);
}
document.addEventListener('pointerdown', e => {
  lotPointerDown = true;
  if (!e.target || e.target.id !== 'lotQuotaRange') return;
  STATE.lotRangeDrag = true;
  STATE.lotDraftClamped = false;
}, true);
['pointerup', 'pointercancel'].forEach(type => window.addEventListener(type, () => {
  lotPointerDown = false;
  STATE.lotRangeDrag = false;
  flushLotApplyBox();
}, true));
document.addEventListener('focusout', e => {
  if (e.target && e.target.id === 'lotQuotaRange') flushLotApplyBox();
});
document.addEventListener('compositionstart', e => {
  if (e.target && e.target.id === 'appealReasonInput') appealComposingEl = e.target;
});
document.addEventListener('compositionend', e => {
  if (e.target === appealComposingEl) appealComposingEl = null;
});
/* 休栖厅、饭票、申诉与申报台共用的点击委托：仅在此单次注册，只执行最内层动作，一律走显式白名单 */
document.addEventListener('click', e => {
  const el = e.target instanceof Element ? e.target.closest('[data-lot-action]') : null;
  if (!el || el.disabled) return;
  switch (el.dataset.lotAction) {
    case 'close': closeApplyModal(); break;
    case 'pool-select': selectLotteryPool(el.dataset.bid, true); break;
    case 'quota-dec': updateSelectedQuota(STATE.selectedQuota - 1); break;
    case 'quota-inc': updateSelectedQuota(STATE.selectedQuota + 1); break;
    case 'apply-submit': submitLotteryApply(); break;
    case 'apply-cancel': cancelLotteryApply(); break;
    case 'grant-release': releaseLotteryGrant(el.dataset.grantId, el.dataset.grantGen); break;
    case 'appeal-submit': submitAppeal(); break;
    case 'copy-base-url': copyText(document.getElementById('oaiBaseUrl').textContent, '已复制酒馆接入地址'); break;
    case 'goto-lottery': switchPortalPage('lottery'); break;
    case 'goto-ticket': switchPortalPage('ticket'); break;
    default: break;
  }
});
document.addEventListener('input', e => {
  const t = e.target instanceof Element ? e.target.closest('[data-lot-input]') : null;
  if (!t) return;
  switch (t.dataset.lotInput) {
    case 'quota': updateSelectedQuota(t.value); break;
    case 'appeal-draft': STATE.appealDraft = t.value; break;
    default: break;
  }
});

/* ---------- 单票当量 / 到点收回 / 提前报名 公共判定（博弈台共用） ---------- */
function lotFmtTokens(n) {
  n = Math.round(Number(n) || 0);
  return n >= 10000 && n % 100 === 0 ? `${n / 10000} 万` : n.toLocaleString();
}
/* 返回该池的单票总 Token 当量与单次输入硬上限 */
function lotTicketRule(cfg, isCarbon) {
  const c = cfg || {};
  const pos = (v, def) => (Number(v) > 0 ? Number(v) : def);
  return isCarbon
    ? { unit: pos(c.carbon_ticket_tokens, 80000), hard: pos(c.carbon_hard_max, 120000) }
    : { unit: pos(c.neon_pro_ticket_tokens, 100000), hard: pos(c.neon_pro_hard_max, 200000) };
}
function lotWastePct(cfg) { return Number((cfg && cfg.waste_threshold_pct) ?? 70); }
/* 饭票在该锅开奖后仍有效时才阻止报名；用到开奖为止的旧票可提前报名 */
function lotGrantOutlivesDraw(expiresAt, win) {
  const exp = Number(expiresAt) || 0;
  return exp <= 0 || !win || exp > Number(win.end_ts || 0);
}
/* held：持有有效饭票；blocked：该票锁定报名；early：可持票提前报名；grant：说明文案所指的那张票。暂停票不占用报名资格 */
function lotHoldState(my, openW) {
  const m = my || {};
  const live = lotGrantList(m).filter(x => x.is_paused !== true);
  const g = live[0] || null;
  if (!g) return { held: false, blocked: Boolean(m.blocked_by_active_grant), early: false, grant: null };
  let blocked;
  if (m.can_apply_early === true || m.can_apply === true) blocked = false;
  else if (typeof m.blocked_by_active_grant === 'boolean') blocked = m.blocked_by_active_grant;
  else blocked = live.some(x => lotGrantOutlivesDraw(x.expires_at, openW));
  /* 后端已综合冻结与各池余量给出 can_apply_early；仅旧接口缺字段时才本地推断 */
  const early = typeof m.can_apply_early === 'boolean' ? m.can_apply_early : !blocked && !m.application_frozen;
  return { held: true, blocked, early: Boolean(openW) && early, grant: g };
}
const LOT_HOLD_BLOCK_TEXT = '手中饭票在本锅开奖后仍有效，用完或退回后可报名';
/* 以服务端时间为准的剩余秒数，避免本机时钟偏差 */
function lotSecondsLeft(ts) {
  return Math.max(0, Number(ts || 0) - (Date.now() / 1000 + Number(STATE.lotServerSkew || 0)));
}
function lotEarlyNoteHtml(expiresAt) {
  const at = fmtBjtDateTime(expiresAt);
  return `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 8a2 2 0 0 0 2-2h14a2 2 0 0 0 2 2v2a2 2 0 0 0 0 4v2a2 2 0 0 0-2 2H5a2 2 0 0 0-2-2v-2a2 2 0 0 0 0-4z"/><path d="M13 6v12"/></svg><span>当前旧票可继续使用至本锅开奖前${at ? `（北京时间 <b class="tnum">${escHtml(at)}</b>）` : ''}；开奖瞬间将自动收回旧票余量并无缝参与新锅摇号</span>`;
}
function syncLotReclaimClock() {
  const lot = STATE.lottery;
  if (!lot) return;
  const put = (id, txt) => { const el = document.getElementById(id); if (el && el.textContent !== txt) el.textContent = txt; };
  const next = Number(lot.next_regular_end_ts) || 0;
  put('ruleReclaimAt', next ? fmtBjtDateTime(next) : '--');
  put('ruleReclaimCd', next ? (lotSecondsLeft(next) > 0 ? `还有 ${fmtCountdown(lotSecondsLeft(next))}` : '正在结算开奖') : '等待排班同步');
}

function syncTicketExpiryClock() {
  document.querySelectorAll('#lotBowlCard [data-grant-exp]').forEach(el => {
    const left = lotSecondsLeft(el.dataset.grantExp);
    el.textContent = left > 0 ? `剩余 ${fmtCountdown(left)}` : '正在结算收回';
  });
}

function renderLotteryClockOnly() {
  const lot = STATE.lottery;
  if (!lot || !lot.lottery_mode_enabled) return;
  syncLotReclaimClock();
  const clk = document.getElementById('lotBannerClock');
  if (!clk) return;
  if (lot.current_open_window) {
    clk.textContent = fmtMMSS(STATE.lotWindowRemSec);
  } else if (lotHallSnap(lot) === 'awaiting') {
    clk.textContent = '--:--';
  } else if (lot.next_window) {
    clk.textContent = fmtCountdown(STATE.lotNextOpenSec);
  } else {
    clk.textContent = fmtCountdown(STATE.resetSec);
  }
}

function renderWinNoticeCard(notice) {
  const card = document.getElementById('lotWinNoticeCard');
  if (!card) return;
  if (!notice || typeof notice !== 'object') {
    card.classList.add('hidden');
    card.innerHTML = '';
    return;
  }
  const isExpiredExempt = notice.status === 'expired_upstream_exhausted';
  const modelName = shortBucketTitle(notice.display_name, notice.bucket_id) || '--';
  const winIdx = Number(notice.window_idx || 0);
  const isComp = winIdx < 0;
  const winName = isComp ? '系统退票补偿' : (winIdx > 0 ? `第 ${winIdx} 锅` : '加开锅');
  const label = String(notice.label_bjt || '').trim();
  const granted = Number(notice.granted_quota || 0);
  const egg = Number(notice.easter_egg_quota || 0);
  const settledStr = notice.settled_at ? fmtBjtDateTime(notice.settled_at) : '';
  const expAt = Number(notice.expires_at) > 0 ? fmtBjtDateTime(notice.expires_at) : '';
  const eggHtml = egg > 0 ? `，另含彩蛋加赠 <b class="tnum">${escHtml(egg)}</b> 次` : '';

  /* 系统退票补偿票（window_idx < 0）并非摇号中签，优先于常规收回/免责分支按票面状态分别说明 */
  if (isComp) {
    const quotaHtml = `<b class="tnum">${escHtml(granted)}</b> 次${eggHtml}`;
    let title;
    let text;
    if (notice.status === 'active') {
      title = '历史锁票已自动退还 · 24 小时补偿饭票已到账';
      text = `系统已为你补发 <b>${escHtml(modelName)}</b> 饭票 ${quotaHtml}。本票自发放起 24 小时内有效，到期未用完<b>免除浪费度审计</b>。`;
    } else if (notice.status === 'exhausted') {
      title = '24 小时退票补偿饭票已用尽';
      text = `你的 <b>${escHtml(modelName)}</b> 退票补偿饭票（共发放 ${quotaHtml}）已全部用完。`;
    } else if (notice.status === 'returned') {
      title = '24 小时退票补偿饭票已手动退回';
      text = `你的 <b>${escHtml(modelName)}</b> 退票补偿饭票（共发放 ${quotaHtml}）已由你手动退回，不再可用。`;
    } else if (notice.status === 'revoked') {
      title = '24 小时退票补偿饭票已失效';
      text = `你的 <b>${escHtml(modelName)}</b> 退票补偿饭票（共发放 ${quotaHtml}）已失效，不计浪费度惩罚。`;
    } else if (isExpiredExempt) {
      title = '24 小时退票补偿饭票已提前结单';
      text = `你的 <b>${escHtml(modelName)}</b> 退票补偿饭票（共发放 ${quotaHtml}）因上游号池耗尽提前结单，已<b>免除浪费度审计</b>。`;
    } else {
      title = '24 小时退票补偿饭票已到期结束';
      text = `你的 <b>${escHtml(modelName)}</b> 退票补偿饭票（共发放 ${quotaHtml}）已到期结束，未用完的余量不计浪费度惩罚。`;
    }
    const timeLine = settledStr
      ? `发放时间：北京时间 ${escHtml(settledStr)}${expAt ? ` · 有效至 ${escHtml(expAt)}` : ''}`
      : (expAt ? `发放时间：有效至北京时间 ${escHtml(expAt)}` : '');
    card.className = 'win-notice-card';
    card.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>
      <div class="win-notice-body">
        <div class="win-notice-title">${title}</div>
        <div class="win-notice-text">${text}</div>
        ${timeLine ? `<div class="muted tnum" style="font-size:0.78rem;margin-top:4px;">${timeLine}</div>` : ''}
      </div>`;
    card.classList.remove('hidden');
    return;
  }

  if (notice.status === 'expired_reclaimed') {
    card.className = 'win-notice-card';
    card.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>
      <div class="win-notice-body">
        <div class="win-notice-title">上一锅饭票已周期到点自动收回</div>
        <div class="win-notice-text">你在 <b>${escHtml(winName)}</b> 的 <b>${escHtml(modelName)}</b> 饭票未用余量已自动全额收回汇入新锅奖池重抽。</div>
        ${expAt ? `<div class="muted tnum" style="font-size:0.78rem;margin-top:4px;">收回时间：北京时间 ${escHtml(expAt)}</div>` : ''}
      </div>`;
    card.classList.remove('hidden');
    return;
  }

  if (isExpiredExempt) {
    card.className = 'win-notice-card exempt-notice';
    card.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true" style="color:var(--ok);"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/></svg>
      <div class="win-notice-body">
        <div class="win-notice-title" style="color:var(--ok);"><span class="badge b-ok" style="font-size:0.82rem;padding:3px 8px;">上游池提前耗尽 · 已自动免责并解锁改抽资格</span></div>
        <div class="win-notice-text">你先前持有的 <b>${escHtml(modelName)}</b> 饭票因上游号池全量物理耗尽提前结单。系统已为你<b>免除浪费度审计</b>，并已<b>解锁今日改抽其他健康号池资格</b>！</div>
        ${settledStr ? `<div class="muted tnum" style="font-size:0.78rem;margin-top:4px;">结单时间：北京时间 ${escHtml(settledStr)}</div>` : ''}
      </div>`;
    card.classList.remove('hidden');
    return;
  }

  const isExemptAudit = notice.status === 'active' && notice.audit_status === 'exempt_upstream_exhausted';
  card.className = 'win-notice-card';
  card.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12v9H4v-9"/><rect x="2" y="7" width="20" height="5" rx="1"/><path d="M12 21V7"/><path d="M12 7H7.5a2.5 2.5 0 0 1 0-5C11 2 12 7 12 7z"/><path d="M12 7h4.5a2.5 2.5 0 0 0 0-5C13 2 12 7 12 7z"/></svg>
    <div class="win-notice-body">
      <div class="win-notice-title">恭喜中签！你的专属饭票已发放${isExemptAudit ? ' <span class="badge b-ok" style="font-size:0.75rem;padding:2px 6px;margin-left:6px;">上游耗尽免责 · 余额已保留</span>' : ''}</div>
      <div class="win-notice-text">在 <b>${escHtml(winName)}</b>${label ? `（${escHtml(label)}）` : ''} 中签 <b>${escHtml(modelName)}</b>，发放 <b class="tnum">${escHtml(granted)}</b> 次${eggHtml}。${isExemptAudit ? '因上游号池波动，系统已为你<b>免除浪费度审计</b>，饭票余量继续保留。' : ''}</div>
      ${settledStr ? `<div class="muted tnum" style="font-size:0.78rem;margin-top:4px;">开奖时间：北京时间 ${escHtml(settledStr)}${expAt ? ` · 可用至 ${escHtml(expAt)}` : ''}</div>` : ''}
    </div>`;
  card.classList.remove('hidden');
}

function selectLotteryPool(bid, openModalFlag = false) {
  const lot = STATE.lottery;
  if (!lot) return;
  const pool = (lot.pools || []).find(p => p.id === bid);
  if (!pool) return;
  STATE.selectedBucketId = bid;
  const curApp = lotActiveApp(lot.my_status);
  const ruleMin = Number(pool.min_claim || 1);
  const ruleMax = Math.max(ruleMin, Number(pool.max_claim || ruleMin));
  const avail = lotWindowPool(pool) || 0;
  const effMax = Number(pool.effective_max_claim ?? 0);
  const hasQuota = avail >= ruleMin && effMax >= ruleMin;
  const clampMax = hasQuota ? effMax : ruleMax;
  if (curApp && curApp.bucket_id === bid) {
    STATE.selectedQuota = Math.min(clampMax, Math.max(ruleMin, Number(curApp.requested_quota || ruleMin)));
  } else {
    STATE.selectedQuota = ruleMin;
  }
  rebindLotDraft();
  document.querySelectorAll('.lot-pool-card').forEach(el => {
    el.classList.toggle('selected', el.dataset.bid === bid);
  });
  renderLotteryApplyBox();
  if (openModalFlag) openApplyModal();
}

function updateSelectedQuota(val) {
  const lot = STATE.lottery;
  if (!lot) return;
  const pool = (lot.pools || []).find(p => p.id === STATE.selectedBucketId);
  if (!pool) return;
  const ruleMin = Number(pool.min_claim || 1);
  const avail = lotWindowPool(pool) || 0;
  const effMax = Number(pool.effective_max_claim ?? 0);
  if (avail < ruleMin || effMax < ruleMin) return;
  const q = Math.min(effMax, Math.max(ruleMin, Math.round(Number(val) || ruleMin)));
  STATE.selectedQuota = q;
  /* 按住期间发生的下调提示保留到松手，其余主动调整视为已确认 */
  if (!STATE.lotRangeDrag) STATE.lotDraftClamped = false;
  const r = document.getElementById('lotQuotaRange');
  const qLbl = document.getElementById('lotQuotaVal');
  const wLbl = document.getElementById('lotWeightVal');
  if (r && r.value !== String(q)) r.value = String(q);
  if (qLbl) qLbl.textContent = `${q} 次`;
  if (wLbl) wLbl.textContent = calcWeightPreview(pool, q, lot).toFixed(4);
}

/* 滑块正被按住或持有焦点：只补提示文案，整体重建推迟到松手且失焦后 */
function deferLotApplyBox(range, note) {
  lotApplyDeferred = true;
  if (!note) return;
  let el = document.getElementById('lotDraftNote');
  if (!el) {
    el = htmlToFragment('<div class="notice notice-warn" id="lotDraftNote" style="margin:0 0 12px;" role="status"><span></span></div>').firstChild;
    (range.closest('.lot-slider-row') || range).after(el);
  }
  if (el.textContent !== note) el.firstElementChild.textContent = note;
}
function renderLotteryApplyBox(force = false) {
  const lot = STATE.lottery;
  const box = document.getElementById('lotApplyBox');
  if (!box) return;
  const range = box.querySelector('#lotQuotaRange');
  /* 按住或聚焦期间无论池况如何变化都不得重写 box，否则滑块节点被替换、拖动或键盘操作中断。
     用户已主动改选其他池时，原池滑块的残留焦点不再受保护 */
  const dragging = Boolean(range) && STATE.lotRangeDrag;
  const held = dragging || (Boolean(range) && document.activeElement === range
    && range.dataset.bid === String(STATE.selectedBucketId));
  if (!lot || !lot.lottery_mode_enabled) {
    if (held) return deferLotApplyBox(range);
    box.innerHTML = '';
    return;
  }
  syncLotDraft(lot);
  if (STATE.lotDraftReconfirm === 'pool') {
    if (held) return deferLotApplyBox(range, LOT_POOL_LOST_TEXT);
    lotApplyDeferred = false;
    box.innerHTML = `
    <div class="lot-apply-head">
      <div class="notice notice-warn" style="margin:0;flex:1;min-width:0;" role="status"><span>${LOT_POOL_LOST_TEXT}</span></div>
      <button class="btn btn-ghost btn-sm" type="button" data-lot-action="close" title="关闭" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
    </div>`;
    return;
  }
  const pool = (lot.pools || []).find(p => p.id === STATE.selectedBucketId);
  if (!pool) {
    if (held) return deferLotApplyBox(range);
    box.innerHTML = '';
    return;
  }

  const my = lot.my_status || {};
  const openW = lot.current_open_window || null;
  const curApp = lotActiveApp(my);
  const hold = lotHoldState(my, openW);
  const frozen = Boolean(my.application_frozen);

  const ruleMin = Number(pool.min_claim || 1);
  const ruleMax = Math.max(ruleMin, Number(pool.max_claim || ruleMin));
  const avail = lotWindowPool(pool) || 0;
  const effMax = Number(pool.effective_max_claim ?? 0);
  const nextW = lot.next_window || null;
  const daySettled = pool.block_reason === 'day_settled' || (!openW && !nextW);
  /* 简化响应可能不含日池总量：仅在明确为 0 时判定无在线账号 */
  const noAccounts = modelNum(pool.daily_pool_total) === 0;
  const insufficient = avail < ruleMin || effMax < ruleMin;
  const fixedOnly = !insufficient && effMax === ruleMin;
  const sliderMin = ruleMin;
  const sliderMax = insufficient ? ruleMax : effMax;
  const q = insufficient ? ruleMin : Math.min(effMax, Math.max(ruleMin, Number(STATE.selectedQuota || ruleMin)));
  /* 余量暂时不足时只改显示，不丢弃已选份数 */
  if (!insufficient) STATE.selectedQuota = q;
  const weight = calcWeightPreview(pool, q, lot);
  const wCfg = lot.config || {};
  const wStreak = Number(my.daily_loss_streak || 0);
  const wStacks = Number(my.penalty_stacks || 0);
  const pityPart = Math.pow(Number(wCfg.pity_multiplier ?? 1.25), wStreak);
  const penPart = Math.pow(Number(wCfg.penalty_factor ?? 0.5), wStacks);
  const effMult = Number(my.user_weight_multiplier ?? (pityPart * penPart));

  let rangeBadgeCls = 'b-primary';
  let rangeBadgeTxt = `可申区间 ${ruleMin} ~ ${effMax} 次`;
  if (daySettled) {
    rangeBadgeCls = 'b-dim';
    rangeBadgeTxt = `今日已收锅（规则 ${ruleMin} ~ ${ruleMax} 次）`;
  } else if (insufficient) {
    rangeBadgeCls = 'b-warn';
    rangeBadgeTxt = `本锅暂无可申配额（规则 ${ruleMin} ~ ${ruleMax} 次）`;
  } else if (fixedOnly) {
    rangeBadgeCls = 'b-info';
    rangeBadgeTxt = `本锅固定可申 ${ruleMin} 次（池余 ${avail} 次）`;
  }

  const isAllExhausted = pool.all_daily_exhausted === true || pool.block_reason === 'all_daily_exhausted' || pool.block_reason === 'upstream_daily_exhausted';
  const isCooldown = Boolean(!isAllExhausted && (pool.health === 'cooldown' || pool.health === 'down' || pool.block_reason === 'upstream_unavailable'));
  const isUnknown = Boolean(pool.health === 'unknown' || pool.block_reason === 'snapshot_unavailable');
  const isHeadroomInsufficient = Boolean(!isAllExhausted && pool.block_reason === 'insufficient_headroom');
  const isPoolLow = Boolean(!isAllExhausted && pool.block_reason === 'insufficient_pool');
  const resetLabel = pool.next_reset_bjt_label || STATE.resetHm || '16:00';

  let disabledReason = '';
  const maintBlocked = STATE.maintenanceClosed && !(STATE.lastUser && STATE.lastUser.is_admin);
  const poolAwaiting = lotSnapState(pool.state, pool.status, pool.block_reason) === 'awaiting';
  if (maintBlocked) disabledReason = `${PORTAL_STANDING_TEXT.maintenance}，暂不可报名`;
  else if (poolAwaiting) disabledReason = LOT_AWAIT_TEXT;
  else if (isAllExhausted) disabledReason = `今日物理额度已耗尽（${resetLabel} 刷新）`;
  else if (isCooldown) disabledReason = '当前号池临时冷却中（请稍后重试）';
  else if (isUnknown) disabledReason = '上游状态同步中';
  else if (isHeadroomInsufficient) disabledReason = '本锅余量不足停发（已持票可继续短请求）';
  else if (isPoolLow) disabledReason = `本锅余量 ${avail} 次低于起申线 ${ruleMin} 次`;
  else if (daySettled) disabledReason = '今日已收锅，请等待下一锅开放';
  else if (!openW) disabledReason = (nextW && nextW.label_bjt) ? `待开锅，${nextW.label_bjt} 开放申领` : '当前不在开窗期，请等待下一锅开放';
  else if (frozen) disabledReason = `${PORTAL_STANDING_TEXT.frozen}，请先提交申诉`;
  else if (hold.blocked) disabledReason = LOT_HOLD_BLOCK_TEXT;
  else if (insufficient) {
    disabledReason = noAccounts
      ? '当前号池暂无支持该模型的在线账号'
      : `本锅余量 ${avail} 次低于起申线 ${ruleMin} 次`;
  } else if (pool.can_apply === false) {
    disabledReason = '当前暂不可申报该模型';
  }
  const winAvailTxt = openW ? `本锅可抽 ${avail} 次` : (nextW ? `下锅可抽 ${avail} 次` : '今日已收锅');
  const capSummaryTxt = `${winAvailTxt} · 报名 ${pool.applicants_count || 0} 人`;

  const sliderDisabled = insufficient || fixedOnly;
  const isEditing = Boolean(curApp);
  const btnText = disabledReason ? disabledReason : (isEditing ? '修改志愿并更新权重' : `${hold.early ? '提前报名' : '报名'}${openW.is_bonus ? '加开锅' : `第 ${openW.window_idx} 锅`}摇号`);

  const unitRule = lotTicketRule(wCfg, String(pool.id || '').includes('carbon'));
  const newExp = openW && Number(openW.expires_at) > 0 ? fmtBjtDateTime(openW.expires_at) : '';
  const tierRuleText = `每票 ${lotFmtTokens(unitRule.unit)} 总 Token（输入 + 输出 + 思考），多退少补 · 输入上限 ${lotFmtTokens(unitRule.hard)}${newExp ? ` · 中签后可用至 ${escHtml(newExp)}` : ''}`;

  const draftNotes = [];
  if (STATE.lotDraftReconfirm) draftNotes.push(LOT_WINDOW_CHANGED_TEXT);
  if (STATE.lotDraftClamped && !insufficient) draftNotes.push(LOT_CLAMP_TEXT);
  const draftNoteHtml = draftNotes.length
    ? `<div class="notice notice-warn" id="lotDraftNote" style="margin:0 0 12px;" role="status"><span>${draftNotes.join('<br>')}</span></div>` : '';

  const boxHtml = `
    <div class="lot-apply-head">
      <div style="min-width:0;flex:1;">
        <div class="mono" style="font-weight:700;font-size:0.94rem;word-break:break-all;"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/></svg>${escHtml(shortBucketTitle(pool.display_name, pool.id))}</div>
        <div class="muted" style="font-size:0.78rem;margin-top:3px;">
          ${isEditing ? `当前已报名：${escHtml(shortBucketTitle(curApp.display_name, curApp.bucket_id))} ${escHtml(curApp.requested_quota)} 次（权重 ${Number(curApp.weight_preview || 0).toFixed(4)}）` : '拖动滑块调整期望申请次数，申请越少中签权重越高'}
        </div>
        <div class="muted" style="font-size:0.74rem;margin-top:4px;color:var(--primary-ink);">
          ${tierRuleText}
        </div>
      </div>
      <button class="btn btn-ghost btn-sm" type="button" data-lot-action="close" title="关闭" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
    </div>
    ${hold.early ? `<div class="lot-early-note">${lotEarlyNoteHtml(hold.grant.expires_at)}</div>` : ''}
    <div style="margin-bottom:10px;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
      <span class="badge ${rangeBadgeCls} tnum">${escHtml(rangeBadgeTxt)}</span>
      <span class="muted tnum" style="font-size:0.76rem;">${escHtml(capSummaryTxt)}</span>
    </div>
    <div class="lot-slider-row">
      <button class="btn btn-ghost btn-sm" type="button" data-lot-action="quota-dec" ${sliderDisabled ? 'disabled' : ''}>−</button>
      <input id="lotQuotaRange" data-bid="${escHtml(pool.id)}" class="lot-range" type="range" min="${sliderMin}" max="${sliderMax}" step="1" value="${q}" data-lot-input="quota" ${sliderDisabled ? 'disabled' : ''} />
      <button class="btn btn-ghost btn-sm" type="button" data-lot-action="quota-inc" ${sliderDisabled ? 'disabled' : ''}>+</button>
    </div>
    ${draftNoteHtml}
    <div class="lot-calc-strip">
      <div class="lot-calc-tile">
        <span class="lot-calc-lbl">本次申请份数</span>
        <span class="lot-calc-val" id="lotQuotaVal">${insufficient ? '--' : q + ' 次'}</span>
      </div>
      <div class="lot-calc-tile">
        <span class="lot-calc-lbl">实时中签权重系数</span>
        <span class="lot-calc-val" style="color:var(--primary-ink);" id="lotWeightVal">${insufficient ? '--' : weight.toFixed(4)}</span>
      </div>
      <div class="lot-calc-tile">
        <span class="lot-calc-lbl">实际综合权重倍率</span>
        <span class="lot-calc-val">×${effMult.toFixed(2)}</span>
      </div>
    </div>
    <div class="lot-mult-formula muted tnum" id="lotMultFormula">
      保底倍率 ×${pityPart.toFixed(2)}${wStreak > 0 ? `（连黑 ${wStreak} 锅）` : ''} × 信誉折减系数 ×${penPart.toFixed(2)}${wStacks > 0 ? `（DEBUFF ${wStacks} 层）` : ''} = 实际综合权重 ×${effMult.toFixed(2)}
    </div>
    <div style="display:flex;align-items:center;justify-content:center;gap:10px;flex-wrap:wrap;">
      <button class="btn btn-primary" type="button" data-lot-action="apply-submit" ${disabledReason || STATE.lotApplyBusy ? 'disabled' : ''}>${escHtml(btnText)}</button>
      ${isEditing && openW ? '<button class="btn btn-danger btn-sm" type="button" data-lot-action="apply-cancel">撤回本锅申请</button>' : ''}
    </div>
  `;
  if (range && (held || force) && range.dataset.bid === String(pool.id)) {
    const next = htmlToFragment(boxHtml);
    const nextRange = next.querySelector('#lotQuotaRange');
    if (patchAroundNode(box, next, range, nextRange)) {
      /* 滑块转为不可用时保留手中的滑块，松手且失焦后再换成禁用态 */
      if (!held) range.replaceWith(nextRange);
      else if (!sliderDisabled) syncRangeNode(range, nextRange, q);
      lotApplyDeferred = held && (dragging || sliderDisabled);
      return;
    }
  }
  if (held) return deferLotApplyBox(range);
  lotApplyDeferred = false;
  box.innerHTML = boxHtml;
}
