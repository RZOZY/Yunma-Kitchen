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

async function refreshLotterySilent() {
  try {
    const r = await fetch('/api/portal/lottery', { cache: 'no-store' });
    if (r.status === 401) {
      const sj = await r.json().catch(() => ({}));
      showGateView(STATE.lastGate, sj.reason || 'unauthenticated', sj.message || '登录态已失效，请重新登录。');
      return;
    }
    if (r.ok) {
      const lot = await r.json().catch(() => null);
      if (lot) {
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
/* held：持有有效饭票；blocked：该票锁定报名；early：可持票提前报名 */
function lotHoldState(my, openW) {
  const m = my || {};
  const g = m.active_grant || null;
  if (!g) return { held: false, blocked: Boolean(m.blocked_by_active_grant), early: false };
  let blocked;
  if (m.can_apply_early === true || m.can_apply === true) blocked = false;
  else if (typeof m.blocked_by_active_grant === 'boolean') blocked = m.blocked_by_active_grant;
  else blocked = lotGrantOutlivesDraw(g.expires_at, openW);
  /* 后端已综合冻结与各池余量给出 can_apply_early；仅旧接口缺字段时才本地推断 */
  const early = typeof m.can_apply_early === 'boolean' ? m.can_apply_early : !blocked && !m.application_frozen;
  return { held: true, blocked, early: Boolean(openW) && early };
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
  const g = STATE.lottery && STATE.lottery.my_status && STATE.lottery.my_status.active_grant;
  const exp = Number(g && g.expires_at) || 0;
  if (!exp) return;
  const el = document.getElementById('bowlExpireCd');
  const left = lotSecondsLeft(exp);
  if (el) el.textContent = left > 0 ? `剩余 ${fmtCountdown(left)}` : '正在结算收回';
}

function renderLotteryClockOnly() {
  const lot = STATE.lottery;
  if (!lot || !lot.lottery_mode_enabled) return;
  syncLotReclaimClock();
  const clk = document.getElementById('lotBannerClock');
  if (!clk) return;
  if (lot.current_open_window) {
    clk.textContent = fmtMMSS(STATE.lotWindowRemSec);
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
  const winName = winIdx > 0 ? `第 ${winIdx} 锅` : '加开锅';
  const label = String(notice.label_bjt || '').trim();
  const granted = Number(notice.granted_quota || 0);
  const egg = Number(notice.easter_egg_quota || 0);
  const settledStr = notice.settled_at ? fmtBjtDateTime(notice.settled_at) : '';
  const expAt = Number(notice.expires_at) > 0 ? fmtBjtDateTime(notice.expires_at) : '';
  const eggHtml = egg > 0 ? `，另含彩蛋加赠 <b class="tnum">${escHtml(egg)}</b> 次` : '';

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

// 首屏、轮询与操作结果同步完整快照，手动刷新只渲染当前页面。
function renderLotterySnapshot(lot) {
  renderLotteryHall(lot);
  renderMyTicketSection(lot);
  renderReputationSection(lot);
  syncNavBadges();
}

function updateLotteryState(lot) {
  if (STATE.lottery === lot) return;
  STATE.lottery = lot;
  if (!lot || !lot.lottery_mode_enabled) return;
  const openW = lot.current_open_window;
  const nextW = lot.next_window;
  STATE.lotServerSkew = Number(lot.server_now) > 0 ? Number(lot.server_now) - Date.now() / 1000 : 0;
  STATE.lotWindowRemSec = openW ? Math.max(0, Number(openW.remaining_seconds || 0)) : 0;
  STATE.lotNextOpenSec = nextW ? Math.max(0, Number(nextW.seconds_until_open || 0)) : 0;
  if (lot.reset_bjt_hm || lot.seconds_until_reset) STATE.resetHm = getBjtResetHm(lot);
}

function renderLotteryHall(lot) {
  updateLotteryState(lot);
  const sec = document.getElementById('lotterySection');
  const legacyQuota = document.getElementById('myQuotaSection');
  if (!lot || !lot.lottery_mode_enabled) {
    sec.classList.add('hidden');
    legacyQuota.classList.remove('hidden');
    return;
  }
  sec.classList.remove('hidden');
  legacyQuota.classList.add('hidden');

  const cfg = lot.config || {};
  const my = lot.my_status || {};
  const wins = lot.windows || [];
  const openW = lot.current_open_window || null;
  const nextW = lot.next_window || null;
  const pools = lot.pools || [];

  // 1) Timeline pills
  document.getElementById('lotTimeline').innerHTML = wins.map(w => {
    const cls = w.state === 'open' ? 'w-open' : (w.settled || w.state === 'settled' ? 'w-settled' : 'w-upcoming');
    const stTxt = w.state === 'open' ? '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 11h16v3a6 6 0 0 1-6 6h-4a6 6 0 0 1-6-6z"/><path d="M2 11h20M9 7c0-1 1-1 1-2M14 7c0-1 1-1 1-2"/></svg>报名中' : (w.settled || w.state === 'settled' ? '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12 5 5 9-10"/></svg>已开奖' : '待开放');
    const namePrefix = w.is_bonus ? '加开锅' : `第${w.window_idx}锅`;
    return `<div class="lot-win-pill ${cls}">
      <div class="lot-win-title">${escHtml(namePrefix)} · ${escHtml(w.label_bjt || '')}</div>
      <div class="lot-win-sub">${stTxt}</div>
    </div>`;
  }).join('');

  // 2) Banner
  const banner = document.getElementById('lotWindowBanner');
  banner.classList.toggle('closed', !openW);
  if (openW) {
    const wName = openW.is_bonus ? `临时加开锅 (${openW.label_bjt || ''})` : `第 ${openW.window_idx} 锅 (${openW.label_bjt || ''})`;
    document.getElementById('lotBannerTitle').textContent = `${wName} 正在接受申请 · 关窗统一摇号倒计时`;
    document.getElementById('lotBannerSub').textContent = '关窗瞬间按加权随机算法一次性开奖，申请份数越少中签权重越高';
  } else if (nextW) {
    const nName = nextW.is_bonus ? `加开锅 (${nextW.label_bjt || ''})` : `第 ${nextW.window_idx} 锅 (${nextW.label_bjt || ''})`;
    document.getElementById('lotBannerTitle').textContent = `距离 ${nName} 开锅还有`;
    document.getElementById('lotBannerSub').textContent = '开奖时先收回上一锅余票，再按剩余容量重新抽签';
  } else {
    document.getElementById('lotBannerTitle').textContent = `今日 ${Number(cfg.daily_window_count) || wins.length} 锅已全部开奖完毕`;
    document.getElementById('lotBannerSub').textContent = `距北京时间 ${STATE.resetHm || '16:00'} 总池刷新`;
  }
  renderLotteryClockOnly();

  const metaChips = [];
  const streak = Number(my.daily_loss_streak || 0);
  const pityMult = Number(cfg.pity_multiplier ?? 1.25);
  if (streak > 0) {
    metaChips.push(`<span class="badge b-ok tnum"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v4M12 17v4M3 12h4M17 12h4M6.3 6.3l2.5 2.5M15.2 15.2l2.5 2.5M6.3 17.7l2.5-2.5M15.2 8.8l2.5-2.5"/></svg>连黑保底 ×${Math.pow(pityMult, streak).toFixed(2)}（连未中 ${streak} 锅）</span>`);
  }
  const stacks = Number(my.penalty_stacks || 0);
  const penFactor = Number(cfg.penalty_factor ?? 0.5);
  if (stacks > 0) {
    metaChips.push(`<span class="badge ${stacks >= Number(cfg.freeze_stacks || 3) ? 'b-err' : 'b-warn'} tnum"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>惩罚 DEBUFF ${stacks} 层 (权重 ×${Math.pow(penFactor, stacks).toFixed(2)})</span>`);
  }
  if (my.application_frozen) {
    metaChips.push('<span class="badge b-err"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/></svg>申请窗口已冻结</span>');
  }
  document.getElementById('lotBannerMeta').innerHTML = metaChips.join('');
  const wSumEl = document.getElementById('lotWeightSummary');
  if (wSumEl) {
    const pityPart = Math.pow(pityMult, streak);
    const penPart = Math.pow(penFactor, stacks);
    const effMult = Number(my.user_weight_multiplier ?? (pityPart * penPart));
    wSumEl.textContent = `保底倍率 ×${pityPart.toFixed(2)} × 信誉折减系数 ×${penPart.toFixed(2)} = 实际综合权重 ×${effMult.toFixed(2)}`;
    wSumEl.classList.toggle('hidden', !lot.my_status);
  }

  const grant = my.active_grant || null;
  const hold = lotHoldState(my, openW);
  const wastePct = lotWastePct(cfg);
  // 3) Model pool grid
  const curApp = my.current_application || null;
  const setRule = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
  [['ruleC', true], ['ruleNP', false]].forEach(([id, isCarbon]) => {
    const rule = lotTicketRule(cfg, isCarbon);
    setRule(`${id}Unit`, `${lotFmtTokens(rule.unit)} Token / 票`);
    setRule(`${id}Hard`, `单次输入上限 ${lotFmtTokens(rule.hard)}`);
  });
  document.querySelectorAll('[data-rule-waste]').forEach(el => { el.textContent = String(wastePct); });

  if (!STATE.selectedBucketId || !pools.some(p => p.id === STATE.selectedBucketId)) {
    const firstAvail = pools.find(p => p.can_apply !== false && Number(p.window_pool_available || 0) >= Number(p.min_claim || 1) && Number(p.effective_max_claim ?? 0) >= Number(p.min_claim || 1));
    STATE.selectedBucketId = (curApp && curApp.bucket_id) || (firstAvail && firstAvail.id) || (pools[0] && pools[0].id) || '';
    const initPool = pools.find(p => p.id === STATE.selectedBucketId);
    if (initPool) {
      const rMin = Number(initPool.min_claim || 1);
      const effMax = Number(initPool.effective_max_claim ?? 0);
      const clampMax = effMax >= rMin ? effMax : Number(initPool.max_claim || rMin);
      STATE.selectedQuota = (curApp && curApp.bucket_id === initPool.id)
        ? Math.min(clampMax, Math.max(rMin, Number(curApp.requested_quota || rMin)))
        : rMin;
    }
  }

  const gridEl = document.getElementById('lotPoolsGrid');
  const frozen = Boolean(my.application_frozen);
  const earlyEl = document.getElementById('lotEarlyNotice');
  if (earlyEl) {
    earlyEl.classList.toggle('hidden', !hold.early);
    earlyEl.innerHTML = hold.early ? lotEarlyNoteHtml(grant.expires_at) : '';
  }
  if (pools.length) {
    gridEl.innerHTML = pools.map(p => {
      const ratio = Number(p.demand_ratio || 0);
      const avail = Number(p.window_pool_available || 0);
      const rMin = Number(p.min_claim || 1);
      const rMax = Number(p.max_claim || rMin);
      const effMax = Number(p.effective_max_claim ?? 0);
      const dailyTot = Number(p.daily_pool_total ?? p.daily_pool_limit ?? 0) || 0;
      const remDaily = Number(p.daily_pool_remaining ?? dailyTot) || 0;
      const man = Number(p.manual_reserved ?? p.manual_reserved_quota ?? 0) || 0;
      const rollover = Number(p.rollover_from_prev || 0);
      const isAllExhausted = Boolean(p.all_daily_exhausted === true);
      const isCooldown = Boolean(!isAllExhausted && (p.health === 'cooldown' || p.health === 'down' || p.block_reason === 'upstream_unavailable' || p.block_reason === 'upstream_daily_exhausted'));
      const isUnknown = Boolean(p.health === 'unknown' || p.block_reason === 'snapshot_unavailable');
      const isHeadroomInsufficient = Boolean(!isAllExhausted && p.block_reason === 'insufficient_headroom');
      const isPoolLow = Boolean(!isAllExhausted && p.block_reason === 'insufficient_pool');
      const resetLabel = p.next_reset_bjt_label || STATE.resetHm || '16:00';
      const daySettled = p.block_reason === 'day_settled' || (!openW && !nextW);
      const upcoming = p.block_reason === 'upcoming_window' || (!openW && Boolean(nextW));
      const isApplied = Boolean(curApp && curApp.bucket_id === p.id);
      const canJoin = Boolean(openW) && !hold.blocked && !frozen && avail >= rMin && effMax >= rMin && p.can_apply !== false && !isAllExhausted && !isCooldown && !isUnknown && !isHeadroomInsufficient && !isPoolLow;

      let stCls = 'b-dim', stTxt = '余量不足', ctaCls = 'b-dim', ctaHint = '本锅余量不足起申线';
      if (isAllExhausted) {
        stCls = 'b-err'; stTxt = '物理耗尽'; ctaCls = 'b-err'; ctaHint = `今日物理额度已耗尽（${resetLabel} 刷新）`;
      } else if (isCooldown) {
        stCls = 'b-warn'; stTxt = '临时冷却'; ctaCls = 'b-warn'; ctaHint = '当前号池临时冷却中（请稍后重试）';
      } else if (isUnknown) {
        stCls = 'b-info'; stTxt = '状态同步'; ctaCls = 'b-info'; ctaHint = '上游状态同步中';
      } else if (isHeadroomInsufficient) {
        stCls = 'b-dim'; stTxt = '停发短求'; ctaCls = 'b-dim'; ctaHint = '本锅余量不足停发（已持票可继续短请求）';
      } else if (isPoolLow) {
        stCls = 'b-dim'; stTxt = '余量不足'; ctaCls = 'b-dim'; ctaHint = '本锅余量低于起申线';
      } else if (isApplied) {
        stCls = 'b-ok'; stTxt = '已报名'; ctaCls = 'b-ok'; ctaHint = '已报名 · 点击修改';
      } else if (canJoin) {
        stCls = ratio <= 1.0 ? 'b-ok' : (ratio <= 2.0 ? 'b-warn' : 'b-err');
        stTxt = (ratio <= 1.0 ? '充裕' : (ratio <= 2.0 ? '竞争' : '火爆')) + ' ' + ratio.toFixed(2) + 'x';
        ctaCls = 'b-primary'; ctaHint = hold.early ? '持票可提前报名' : '点击弹出申报台';
      } else if (openW && frozen) {
        stCls = 'b-err'; stTxt = '已冻结'; ctaCls = 'b-err'; ctaHint = '申领权限冻结中';
      } else if (openW && hold.blocked) {
        stCls = 'b-info'; stTxt = '持票中'; ctaCls = 'b-info'; ctaHint = '手中饭票跨锅有效，暂不可报名';
      } else if (openW && avail >= rMin && p.can_apply === false) {
        ctaHint = '当前暂不可申报该模型'; stTxt = '暂不可申';
      } else if (daySettled) {
        stCls = 'b-dim'; stTxt = '已收锅'; ctaCls = 'b-dim'; ctaHint = `${STATE.resetHm || '16:00'} 新周期刷新`;
      } else if (upcoming && avail >= rMin) {
        stCls = 'b-info'; stTxt = '待开锅'; ctaCls = 'b-info';
        ctaHint = (nextW && nextW.label_bjt) ? `${nextW.label_bjt} 开锅可申` : '等待下一锅开放';
      }

      const mainNum = daySettled ? remDaily : avail;
      const mainUnit = openW ? '次本锅可抽' : (nextW ? '次下锅可抽' : (remDaily > 0 ? '次今日余量' : '次 · 今日收锅'));
      const dailyLine = man > 0
        ? (remDaily >= dailyTot ? `今日总上限 ${dailyTot} 次（直发占 ${man}）` : `总上限 ${dailyTot} 次 · 余 ${remDaily} 次（直发占 ${man}）`)
        : (remDaily >= dailyTot ? `今日总上限 ${dailyTot} 次` : `总上限 ${dailyTot} 次 · 余 ${remDaily} 次`);
      const isSel = STATE.selectedBucketId === p.id;
      const fullTitle = p.display_name || p.id;
      const shortTitle = shortBucketTitle(p.display_name, p.id);
      return `<div class="lot-pool-card ${isSel ? 'selected' : ''} ${isApplied ? 'applied' : ''}" data-bid="${escHtml(p.id)}" onclick="selectLotteryPool(this.dataset.bid, true)">
        <div class="lot-pool-name" title="${escHtml(fullTitle)}">${escHtml(shortTitle)}</div>
        <div class="lot-pool-avail tnum">${escHtml(mainNum)} <span style="font-size:0.74rem;font-weight:500;color:var(--muted);">${mainUnit}</span></div>
        <div class="lot-pool-sub tnum" style="font-weight:600;color:var(--text);">${dailyLine}</div>
        <div class="lot-pool-tags">
          <span class="badge ${stCls}">${escHtml(stTxt)}</span>
          ${rollover > 0 && !daySettled ? `<span class="badge b-info tnum">+${escHtml(rollover)} 滚存</span>` : ''}
        </div>
        <div class="lot-pool-sub">${escHtml(p.applicants_count || 0)} 人报名 · 申领 ${escHtml(p.requested_sum || 0)} 次</div>
        <div class="lot-pool-sub">规则区间 ${escHtml(rMin)} ~ ${escHtml(rMax)} 次</div>
        <span class="badge ${ctaCls}" style="margin-top:2px;font-size:0.7rem;">${escHtml(ctaHint)}</span>
      </div>`;
    }).join('');
  } else {
    gridEl.innerHTML = `<div class="card" style="grid-column:1/-1;"><div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无开放模型池</div><div class="empty-sub">请稍后刷新查看。</div></div></div>`;
  }

  // Keep modal content synced if currently open
  renderLotteryApplyBox();
}

function renderMyTicketSection(lot) {
  updateLotteryState(lot);
  syncResetHmLabels();
  if (!lot || !lot.lottery_mode_enabled) {
    renderWinNoticeCard(null);
    document.getElementById('lotBowlCard').replaceChildren();
    document.getElementById('lotHistoryList').replaceChildren();
    return;
  }
  const cfg = lot.config || {};
  const my = lot.my_status || {};
  const openW = lot.current_open_window || null;
  renderWinNoticeCard(my.latest_win_notice || null);

  const bowlEl = document.getElementById('lotBowlCard');
  const grant = my.active_grant || null;
  const hold = lotHoldState(my, openW);
  const wastePct = lotWastePct(cfg);
  const pausedList = Array.isArray(my.paused_grants) ? my.paused_grants : [];
  let pausedHtml = '';
  if (pausedList.length > 0) {
    const pRows = pausedList.map(pg => {
      const expAt = Number(pg.expires_at) > 0 ? fmtBjtDateTime(pg.expires_at) : '';
      return `<div class="paused-grant-row">
        <span><b>${escHtml(shortBucketTitle(null, pg.bucket_id))}</b> (ID: ${escHtml(pg.id)})：今日该池物理耗尽暂停占坑 · 跨日余额 <b class="tnum">${escHtml(pg.remaining)}</b> 次完整保留${expAt ? ` · 有效期至 ${escHtml(expAt)}` : ''}</span>
      </div>`;
    }).join('');
    pausedHtml = `<div class="paused-grants-box">
      <div class="paused-grants-head">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/></svg>
        <span>饭票暂停使用 · 已解锁健康池改抽</span>
      </div>
      <div class="muted" style="font-size:0.75rem;margin-bottom:6px;">以下饭票在上游池物理耗尽期间暂停扣减，跨日余额原样保留，不阻碍今日申领其他可用号池：</div>
      ${pRows}
    </div>`;
  }

  if (grant) {
    const gTotal = Math.max(1, Number(grant.granted_quota || 1));
    const gRem = Math.max(0, Number(grant.remaining ?? (gTotal - Number(grant.used_valid || 0))));
    const gUsed = Math.max(0, Number(grant.used_valid || 0));
    const gCalls = Number(grant.calls_valid != null ? grant.calls_valid : gUsed);
    const pct = Math.min(100, Math.round((gRem / gTotal) * 100));
    const relPrev = grant.release_preview || null;
    const relBlocked = Boolean(relPrev && relPrev.can_release === false);
    const exemptHint = relPrev && relPrev.hint
      ? String(relPrev.hint)
      : (grant.early_return_exempt
        ? '当前退回可并入下锅并免计浪费度'
        : '今日窗口已全部结束，此时退回不免计浪费度');
    const relMeta = relPrev
      ? `已用 ${Number(relPrev.used_pct || 0)}%${relPrev.can_release !== false ? ` · 可退 ${Number(relPrev.refundable_quota || 0)} 次` : ''}${Number(relPrev.free_deadline_ts) > 0 ? ` · 免责退票截止 ${fmtBjtDateTime(relPrev.free_deadline_ts)}` : ''}`
      : '';
    const eggQ = Number(grant.easter_egg_quota || 0);
    const isManual = Number(grant.window_idx) === 0 || !!grant.is_manual;
    const expAt = Number(grant.expires_at) > 0 ? fmtBjtDateTime(grant.expires_at) : '';
    const expireHtml = expAt
      ? `<div class="bowl-expire tnum"><span>${isManual ? '有效至' : '到点自动收回'}：北京时间 <b>${escHtml(expAt)}</b></span><span id="bowlExpireCd"></span></div>`
      : `<div class="bowl-expire tnum"><span>有效至北京时间 <b>${escHtml(STATE.resetHm || '16:00')}</b></span></div>`;
    const earlyHtml = hold.early ? `<div class="lot-early-note">${lotEarlyNoteHtml(grant.expires_at)}</div>` : '';
    const bowlBadge = isManual
      ? '<span class="badge b-primary">我的碗里饭票 · 管理员直发</span>'
      : `<span class="badge b-primary">我的碗里饭票 · 第 ${escHtml(grant.window_idx)} 锅中签</span>`;
    const bowlWarn = isManual
      ? '<div class="bowl-warn">管理员直发饭票 · 到期未用完免计浪费度惩罚。刷新 <code class="inline">/v1/models</code> 即可选用 <code class="inline">pg-*</code> 模型。</div>'
      : `<div class="bowl-warn">刷新 <code class="inline">/v1/models</code> 即可选用中签 <code class="inline">pg-*</code> 模型。${grant.shortened_exempt ? '本票因排班提前而缩短，到点收回时免审计。' : `到点未用余票自动收回：0 使用 +2 层，浪费超过 ${wastePct}% +1 层 DEBUFF，不超过 ${wastePct}% 免罚。`}</div>`;
    bowlEl.className = 'bowl-card';
    bowlEl.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:center;gap:6px;flex-wrap:wrap;">
        ${bowlBadge}
        ${eggQ > 0 ? `<span class="badge b-ok tnum" title="彩蛋额度免计浪费度">彩蛋免责 +${escHtml(eggQ)} 次</span>` : ''}
      </div>
      <div class="bowl-model mono" title="${escHtml(grant.display_name || grant.bucket_id)}">${escHtml(shortBucketTitle(grant.display_name, grant.bucket_id))}</div>
      <div class="bowl-num">剩余 ${escHtml(gRem)} / ${escHtml(gTotal)} 次</div>
      <div class="muted tnum" style="font-size:0.79rem;">有效调用 ${escHtml(gCalls)} 次 · 核销 ${escHtml(gUsed)} 票${grant.junk_strikes > 0 ? ` · <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>水字告警 ${escHtml(grant.junk_strikes)} 次` : ''}</div>
      <div class="bar-track" style="max-width:360px;"><div class="bar-fill" style="width:${pct}%"></div></div>
      ${expireHtml}
      ${earlyHtml}
      ${pausedHtml}
      ${bowlWarn}
      <div class="bowl-actions">
        <button class="btn btn-primary btn-sm" type="button" onclick="switchPortalPage('connect');copyText(document.getElementById('oaiBaseUrl').textContent, '已复制酒馆接入地址')">复制酒馆地址并接入</button>
        <button class="btn btn-tonal btn-sm" type="button" onclick="releaseLotteryGrant()"${relBlocked ? ` disabled aria-disabled="true" title="${escHtml(exemptHint)}"` : ` title="${escHtml(exemptHint)}"`}>退回剩余额度</button>
      </div>
      <div class="bowl-release-hint${relBlocked ? ' blocked' : ''}" role="note">
        <span>${escHtml(exemptHint)}</span>
        ${relMeta ? `<span class="muted tnum">${escHtml(relMeta)}</span>` : ''}
      </div>
    `;
  } else if (pausedList.length > 0) {
    bowlEl.className = 'bowl-card';
    bowlEl.innerHTML = `
      <div class="bowl-model">今日未持有效饭票</div>
      ${pausedHtml}
      <button class="btn btn-primary btn-sm" type="button" style="margin-top:8px;" onclick="switchPortalPage('lottery')">前往休栖厅申领健康号池</button>
    `;
  } else {
    bowlEl.className = 'card';
    bowlEl.innerHTML = `<div class="empty-state">
      <div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div>
      <div class="empty-title">碗里还没有中签饭票</div>
      <div class="empty-sub">前往休栖厅选择心仪的标准 pg-* 模型并调节份数，申请越少中签权重越高。</div>
      <button class="btn btn-primary btn-sm" type="button" style="margin-top:6px;" onclick="switchPortalPage('lottery')">前往休栖厅</button>
    </div>`;
  }

  syncTicketExpiryClock();

  // 今日摇号记录
  const hist = my.today_history || [];
  const stMap = Object.assign(Object.create(null), {
    won: ['b-ok', '已中签'],
    expired_reclaimed: ['b-dim', '周期到点自动收回'],
    lost: ['b-dim', '未中签'],
    cancelled: ['b-dim', '已撤回'],
    disqualified: ['b-err', '已取消资格'],
    pending: ['b-primary', '等待开奖'],
  });
  document.getElementById('lotHistoryList').innerHTML = hist.length ? hist.map(h => {
    const rawStatus = (h.grant_status === 'expired_reclaimed' || h.status === 'expired_reclaimed') ? 'expired_reclaimed' : (h.status || '--');
    const [cls, txt] = (typeof rawStatus === 'string' && Object.prototype.hasOwnProperty.call(stMap, rawStatus))
      ? stMap[rawStatus] : ['b-dim', escHtml(rawStatus)];
    const noteStr = String(h.note || '').trim();
    const eggBadge = noteStr.includes('彩蛋')
      ? `<span class="badge b-ok" style="margin-left:6px;" title="${escHtml(noteStr)}">${escHtml(noteStr.length <= 10 ? noteStr : '彩蛋')}</span>`
      : '';
    return `<div class="pen-item" style="margin-bottom:6px;">
      <div>
        ${Number(h.window_idx) === 0 ? '<span class="badge b-dim">管理员直发</span>' : `<span class="badge b-dim">第${escHtml(h.window_idx)}锅</span>`}
        <b class="mono" style="margin-left:6px;font-size:0.82rem;">${escHtml(shortBucketTitle(h.display_name, h.bucket_id))}</b>
        <span class="muted tnum" style="margin-left:8px;">申请 ${escHtml(h.requested_quota)} 次${h.granted_quota > 0 ? ` → 中签 ${escHtml(h.granted_quota)} 次` : ''}</span>
        ${eggBadge}
      </div>
      <span class="badge ${cls}">${txt}</span>
    </div>`;
  }).join('') : '<div class="muted" style="text-align:center;padding:8px 0;">今日暂无个人摇号记录</div>';
}

function renderReputationSection(lot) {
  updateLotteryState(lot);
  if (!lot || !lot.lottery_mode_enabled) {
    STATE.appealDraft = '';
    const staleInput = document.getElementById('appealReasonInput');
    if (staleInput) staleInput.value = '';
    document.getElementById('repKpiGrid').replaceChildren();
    document.getElementById('lotAppealCard').replaceChildren();
    return;
  }
  const cfg = lot.config || {};
  const my = lot.my_status || {};
  const stacks = Number(my.penalty_stacks || 0);
  /* 无惩罚且未冻结时不展示申诉框，草稿同步作废 */
  if (!(stacks > 0 || my.application_frozen)) STATE.appealDraft = '';
  const penFactor = Number(cfg.penalty_factor ?? 0.5);
  const streak = Number(my.daily_loss_streak || 0);
  const pityMult = Number(cfg.pity_multiplier ?? 1.25);
  const repGrid = document.getElementById('repKpiGrid');
  if (repGrid) {
    const repStatus = my.application_frozen
      ? '<span style="color:var(--err);"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/></svg>申请已冻结</span>'
      : (stacks > 0 ? `<span style="color:var(--warn);"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>DEBUFF ${stacks} 层</span>` : '<span style="color:var(--ok);"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/></svg>履约良好</span>');
    const repSub = my.application_frozen
      ? '满 3 层已关闭申请，可下方申诉'
      : (stacks > 0 ? `当前权重系数 ×${Math.pow(penFactor, stacks).toFixed(2)}` : '无惩罚 DEBUFF，权重满额');
    repGrid.innerHTML = `
      <div class="rep-kpi">
        <span class="muted" style="font-size:0.76rem;">当前信誉状态</span>
        <b style="font-size:1.15rem;">${repStatus}</b>
        <span class="muted" style="font-size:0.75rem;">${repSub}</span>
      </div>
      <div class="rep-kpi">
        <span class="muted" style="font-size:0.76rem;">当前综合权重倍率</span>
        <b class="tnum" style="font-size:1.25rem;color:var(--primary-ink);">×${Number(my.user_weight_multiplier ?? 1).toFixed(2)}</b>
        <span class="muted" style="font-size:0.75rem;">保底加成 × 惩罚系数</span>
      </div>
      <div class="rep-kpi">
        <span class="muted" style="font-size:0.76rem;">今日连黑保底</span>
        <b class="tnum" style="font-size:1.25rem;">${streak > 0 ? '×' + Math.pow(pityMult, streak).toFixed(2) : '0 锅'}</b>
        <span class="muted" style="font-size:0.75rem;">${streak > 0 ? `连未中 ${streak} 锅，下锅概率提升` : '暂未触发连黑保底'}</span>
      </div>
    `;
  }

  const appealEl = document.getElementById('lotAppealCard');
  const pens = my.recent_penalties || [];
  const appeals = my.appeals || [];
  const penHtml = pens.slice(0, 6).map(p => {
    const tsStr = fmtLocalTime(p.created_at);
    const snapTxt = portalScrubText(typeof p.snapshot === 'string' ? p.snapshot : (p.snapshot ? JSON.stringify(p.snapshot) : ''));
    const dStacks = Number(p.delta_stacks) || 0;
    const aStacks = Number(p.stacks_after) || 0;
    return `<div class="pen-item">
      <div>
        <span class="badge b-warn">${escHtml(portalScrubText(p.reason_code || 'penalty'))}</span>
        <span class="tnum" style="margin-left:6px;font-weight:600;">层数变化 ${dStacks > 0 ? '+' + escHtml(dStacks) : escHtml(dStacks)} → ${escHtml(aStacks)} 层</span>
        ${snapTxt ? `<div class="muted mono" style="font-size:0.72rem;margin-top:3px;">${escHtml(snapTxt.slice(0, 140))}</div>` : ''}
      </div>
      <span class="muted tnum" style="font-size:0.74rem;">${escHtml(tsStr)}</span>
    </div>`;
  }).join('');
  const appHtml = appeals.slice(0, 6).map(a => {
    const stMap = Object.assign(Object.create(null), {
      pending: ['b-warn', '待审核'],
      approved: ['b-ok', '已通过清零'],
      reduced: ['b-info', '已减免'],
      rejected: ['b-err', '已驳回'],
    });
    const status = a.status;
    const [cls, txt] = (typeof status === 'string' && Object.prototype.hasOwnProperty.call(stMap, status))
      ? stMap[status] : ['b-dim', escHtml(status || '--')];
    return `<div class="pen-item">
      <div style="flex:1;min-width:200px;">
        <span class="badge ${cls}">${txt}</span>
        <span style="margin-left:6px;">${escHtml(portalScrubText(a.user_reason || ''))}</span>
        ${a.admin_reply ? `<div class="muted" style="font-size:0.75rem;margin-top:3px;">管理员回复：${escHtml(portalScrubText(a.admin_reply))}</div>` : ''}
      </div>
      <span class="muted tnum" style="font-size:0.74rem;">${escHtml(fmtLocalTime(a.created_at))}</span>
    </div>`;
  }).join('');
  const hasPending = appeals.some(a => a.status === 'pending');
  /* 含 15-22 位数字 ID 的草稿不回填；已有待审核申诉时也不恢复旧草稿 */
  if (/\d{15,22}/.test(STATE.appealDraft)) STATE.appealDraft = '';
  const draftInput = document.getElementById('appealReasonInput');
  const liveDraft = draftInput ? draftInput.value : STATE.appealDraft;
  const curDraft = hasPending || /\d{15,22}/.test(liveDraft) ? '' : liveDraft;
  appealEl.style.borderColor = (stacks > 0 || my.application_frozen) ? 'rgba(214, 54, 56, 0.28)' : 'var(--border)';
  appealEl.innerHTML = `
    <div class="kv-row" style="margin-bottom:10px;">
      <div style="font-weight:700;font-size:0.93rem;color:${(stacks > 0 || my.application_frozen) ? 'var(--err)' : 'var(--text)'};">
        ${my.application_frozen ? '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/></svg>申请窗口已关闭（满 ' + Number(cfg.freeze_stacks || 3) + ' 层惩罚）' : (stacks > 0 ? '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>惩罚记录与在线申诉' : '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/></svg>惩罚记录与在线申诉')}
      </div>
      <span class="badge ${my.application_frozen ? 'b-err' : (stacks > 0 ? 'b-warn' : 'b-ok')} tnum">当前 ${stacks} 层 DEBUFF</span>
    </div>
    ${my.freeze_reason ? `<div class="notice notice-err" style="margin-bottom:10px;"><span>冻结说明：${escHtml(portalScrubText(my.freeze_reason))}</span></div>` : ''}
    ${penHtml ? `<div style="margin-bottom:12px;"><div class="muted" style="font-size:0.77rem;margin-bottom:5px;">最近惩罚记录</div>${penHtml}</div>` : ''}
    ${(stacks > 0 || my.application_frozen) ? `
      <div style="margin-bottom:12px;">
        <textarea id="appealReasonInput" rows="3" placeholder="如因误判、临时断网或特殊情况导致未用完，请如实说明理由提交管理员复核..." oninput="STATE.appealDraft=this.value">${escHtml(curDraft)}</textarea>
        <div style="display:flex;justify-content:flex-end;margin-top:8px;">
          <button class="btn btn-primary btn-sm" type="button" onclick="submitAppeal()" ${hasPending ? 'disabled' : ''}>${hasPending ? '已有待审核申诉' : '提交申诉'}</button>
        </div>
      </div>
    ` : `<div class="notice notice-ok" style="margin-bottom:10px;"><span>当前信誉满分，无需申诉。继续保持良性使用即可！</span></div>`}
    ${appHtml ? `<div><div class="muted" style="font-size:0.77rem;margin-bottom:5px;">历史申诉进度</div>${appHtml}</div>` : ''}
  `;
}

function selectLotteryPool(bid, openModalFlag = false) {
  const lot = STATE.lottery;
  if (!lot) return;
  const pool = (lot.pools || []).find(p => p.id === bid);
  if (!pool) return;
  STATE.selectedBucketId = bid;
  const curApp = (lot.my_status || {}).current_application;
  const ruleMin = Number(pool.min_claim || 1);
  const ruleMax = Math.max(ruleMin, Number(pool.max_claim || ruleMin));
  const avail = Number(pool.window_pool_available || 0);
  const effMax = Number(pool.effective_max_claim ?? 0);
  const hasQuota = avail >= ruleMin && effMax >= ruleMin;
  const clampMax = hasQuota ? effMax : ruleMax;
  if (curApp && curApp.bucket_id === bid) {
    STATE.selectedQuota = Math.min(clampMax, Math.max(ruleMin, Number(curApp.requested_quota || ruleMin)));
  } else {
    STATE.selectedQuota = ruleMin;
  }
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
  const avail = Number(pool.window_pool_available || 0);
  const effMax = Number(pool.effective_max_claim ?? 0);
  if (avail < ruleMin || effMax < ruleMin) return;
  const q = Math.min(effMax, Math.max(ruleMin, Math.round(Number(val) || ruleMin)));
  STATE.selectedQuota = q;
  const r = document.getElementById('lotQuotaRange');
  const qLbl = document.getElementById('lotQuotaVal');
  const wLbl = document.getElementById('lotWeightVal');
  if (r) r.value = String(q);
  if (qLbl) qLbl.textContent = `${q} 次`;
  if (wLbl) wLbl.textContent = calcWeightPreview(pool, q, lot).toFixed(4);
}

function renderLotteryApplyBox() {
  const lot = STATE.lottery;
  const box = document.getElementById('lotApplyBox');
  if (!box) return;
  if (!lot || !lot.lottery_mode_enabled) { box.innerHTML = ''; return; }
  const pool = (lot.pools || []).find(p => p.id === STATE.selectedBucketId);
  if (!pool) { box.innerHTML = ''; return; }

  const my = lot.my_status || {};
  const openW = lot.current_open_window || null;
  const curApp = my.current_application || null;
  const hold = lotHoldState(my, openW);
  const frozen = Boolean(my.application_frozen);

  const ruleMin = Number(pool.min_claim || 1);
  const ruleMax = Math.max(ruleMin, Number(pool.max_claim || ruleMin));
  const avail = Number(pool.window_pool_available || 0);
  const effMax = Number(pool.effective_max_claim ?? 0);
  const nextW = lot.next_window || null;
  const daySettled = pool.block_reason === 'day_settled' || (!openW && !nextW);
  const dailyTotal = Number(pool.daily_pool_total || 0);
  const remDaily = pool.daily_pool_remaining != null ? Number(pool.daily_pool_remaining) : dailyTotal;
  const insufficient = avail < ruleMin || effMax < ruleMin;
  const fixedOnly = !insufficient && effMax === ruleMin;
  const sliderMin = ruleMin;
  const sliderMax = insufficient ? ruleMax : effMax;
  const q = insufficient ? ruleMin : Math.min(effMax, Math.max(ruleMin, Number(STATE.selectedQuota || ruleMin)));
  STATE.selectedQuota = q;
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

  const isAllExhausted = Boolean(pool.all_daily_exhausted === true);
  const isCooldown = Boolean(!isAllExhausted && (pool.health === 'cooldown' || pool.health === 'down' || pool.block_reason === 'upstream_unavailable' || pool.block_reason === 'upstream_daily_exhausted'));
  const isUnknown = Boolean(pool.health === 'unknown' || pool.block_reason === 'snapshot_unavailable');
  const isHeadroomInsufficient = Boolean(!isAllExhausted && pool.block_reason === 'insufficient_headroom');
  const isPoolLow = Boolean(!isAllExhausted && pool.block_reason === 'insufficient_pool');
  const resetLabel = pool.next_reset_bjt_label || STATE.resetHm || '16:00';

  let disabledReason = '';
  const maintBlocked = STATE.maintenanceClosed && !(STATE.lastUser && STATE.lastUser.is_admin);
  if (maintBlocked) disabledReason = '技术性闭站维护中，暂不可报名';
  else if (isAllExhausted) disabledReason = `今日物理额度已耗尽（${resetLabel} 刷新）`;
  else if (isCooldown) disabledReason = '当前号池临时冷却中（请稍后重试）';
  else if (isUnknown) disabledReason = '上游状态同步中';
  else if (isHeadroomInsufficient) disabledReason = '本锅余量不足停发（已持票可继续短请求）';
  else if (isPoolLow) disabledReason = `本锅余量 ${avail} 次低于起申线 ${ruleMin} 次，已自动滚存至下一锅`;
  else if (daySettled) disabledReason = '今日已收锅，请等待下一锅开放';
  else if (!openW) disabledReason = (nextW && nextW.label_bjt) ? `待开锅，${nextW.label_bjt} 开放申领` : '当前不在开窗期，请等待下一锅开放';
  else if (frozen) disabledReason = '申请窗口已因惩罚冻结，请先提交申诉';
  else if (hold.blocked) disabledReason = LOT_HOLD_BLOCK_TEXT;
  else if (insufficient) {
    disabledReason = dailyTotal <= 0
      ? '当前号池暂无支持该模型的在线账号'
      : `本锅余量 ${avail} 次低于起申线 ${ruleMin} 次，已自动滚存至下一锅`;
  } else if (pool.can_apply === false) {
    disabledReason = '当前暂不可申报该模型';
  }
  const winAvailTxt = openW ? `本锅可抽 ${avail} 次` : (nextW ? `下锅可抽 ${avail} 次` : `今日余 ${remDaily} 次`);
  const capSummaryTxt = `${winAvailTxt} · 总上限 ${dailyTotal} 次 · 报名 ${pool.applicants_count || 0} 人`;

  const sliderDisabled = insufficient || fixedOnly;
  const isEditing = Boolean(curApp);
  const btnText = disabledReason ? disabledReason : (isEditing ? '修改志愿并更新权重' : `${hold.early ? '提前报名' : '报名'}${openW.is_bonus ? '加开锅' : `第 ${openW.window_idx} 锅`}摇号`);

  const unitRule = lotTicketRule(wCfg, String(pool.id || '').includes('carbon'));
  const newExp = openW && Number(openW.expires_at) > 0 ? fmtBjtDateTime(openW.expires_at) : '';
  const tierRuleText = `每票 ${lotFmtTokens(unitRule.unit)} 总 Token（输入 + 输出 + 思考），多退少补 · 单次输入上限 ${lotFmtTokens(unitRule.hard)}${newExp ? ` · 中签后可用至 ${escHtml(newExp)}` : ''}`;

  box.innerHTML = `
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
      <button class="btn btn-ghost btn-sm" type="button" onclick="closeApplyModal()" title="关闭" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
    </div>
    ${hold.early ? `<div class="lot-early-note">${lotEarlyNoteHtml(my.active_grant.expires_at)}</div>` : ''}
    <div style="margin-bottom:10px;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
      <span class="badge ${rangeBadgeCls} tnum">${escHtml(rangeBadgeTxt)}</span>
      <span class="muted tnum" style="font-size:0.76rem;">${escHtml(capSummaryTxt)}</span>
    </div>
    <div class="lot-slider-row">
      <button class="btn btn-ghost btn-sm" type="button" onclick="updateSelectedQuota(STATE.selectedQuota - 1)" ${sliderDisabled ? 'disabled' : ''}>−</button>
      <input id="lotQuotaRange" class="lot-range" type="range" min="${sliderMin}" max="${sliderMax}" step="1" value="${q}" oninput="updateSelectedQuota(this.value)" ${sliderDisabled ? 'disabled' : ''} />
      <button class="btn btn-ghost btn-sm" type="button" onclick="updateSelectedQuota(STATE.selectedQuota + 1)" ${sliderDisabled ? 'disabled' : ''}>+</button>
    </div>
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
      <button class="btn btn-primary" type="button" onclick="submitLotteryApply()" ${disabledReason ? 'disabled' : ''}>${escHtml(btnText)}</button>
      ${isEditing && openW ? '<button class="btn btn-danger btn-sm" type="button" onclick="cancelLotteryApply()">撤回本锅申请</button>' : ''}
    </div>
  `;
}

async function submitLotteryApply() {
  const maintBlocked = STATE.maintenanceClosed && !(STATE.lastUser && STATE.lastUser.is_admin);
  if (maintBlocked) return showToast('技术性闭站维护中，暂不可报名');
  if (!STATE.selectedBucketId) return;
  try {
    const r = await fetch('/api/portal/lottery/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bucket_id: STATE.selectedBucketId, requested_quota: STATE.selectedQuota }),
    });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401) {
      showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效，请重新登录。');
      return;
    }
    if (!r.ok || j.ok === false) return showToast(j.message || j.detail || '报名失败');
    showToast(`${j.message || '志愿已提交，关窗时统一公平摇号'} · 正在进入博弈台`);
    closeApplyModal();
    if (j.lottery) renderLotterySnapshot(j.lottery);
    else await refreshLotterySilent();
    setTimeout(() => switchPortalPage('arena'), 450);
  } catch {
    showToast('网络错误，请重试');
  }
}

async function cancelLotteryApply() {
  if (!confirm('确认撤回本锅摇号申请？')) return;
  try {
    const r = await fetch('/api/portal/lottery/cancel', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) return showToast(j.message || j.detail || '撤回失败');
    showToast(j.message || '已撤回本锅申请');
    closeApplyModal();
    if (j.lottery) renderLotterySnapshot(j.lottery);
    else await refreshLotterySilent();
  } catch {
    showToast('网络错误，请重试');
  }
}

async function releaseLotteryGrant() {
  const grant = STATE.lottery && STATE.lottery.my_status && STATE.lottery.my_status.active_grant;
  const relPrev = grant && grant.release_preview;
  if (relPrev && relPrev.can_release === false) {
    showToast(relPrev.hint || '当前暂不可退票，请先有效使用部分额度');
    return;
  }
  const msg = relPrev && relPrev.hint
    ? `${relPrev.hint}

退回后剩余 ${Number(relPrev.refundable_quota || 0)} 次将并入下一锅，你的今日调用额度将清零。确认退回？`
    : grant && grant.early_return_exempt
    ? '确认退回碗里剩余额度？退回后剩余次数将并入下一锅且本次免计浪费度，同时你的今日调用额度将清零。'
    : '今日窗口已全部结束，此时退回不免计浪费度。仍确认退回剩余额度吗？';
  if (!confirm(msg)) return;
  try {
    const r = await fetch('/api/portal/lottery/release', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) return showToast(j.message || j.detail || '退回失败');
    showToast(j.message || '已退回剩余额度');
    if (j.lottery) renderLotterySnapshot(j.lottery);
    else await refreshLotterySilent();
  } catch {
    showToast('网络错误，请重试');
  }
}

async function submitAppeal() {
  const inp = document.getElementById('appealReasonInput');
  const reason = (inp ? inp.value : STATE.appealDraft || '').trim();
  /* 取值后立即清空，避免原始数字 ID 在请求失败后滞留页面 */
  if (inp) inp.value = '';
  STATE.appealDraft = '';
  if (!reason) return showToast('请先填写申诉理由');
  try {
    const r = await fetch('/api/portal/appeals', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason }),
    });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401) {
      showGateView(STATE.lastGate, j?.reason || 'unauthenticated', j?.message || '登录态已失效，请重新登录。');
      return;
    }
    if (!r.ok || j.ok === false) return showToast(j.message || j.detail || '提交申诉失败');
    showToast(j.message || '申诉已提交，请等待管理员审核');
    await refreshLotterySilent();
  } catch {
    showToast('网络错误，请重试');
  }
}
