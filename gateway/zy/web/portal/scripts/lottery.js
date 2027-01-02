// 首屏、轮询与操作结果同步完整快照，手动刷新只渲染当前页面。
function renderLotterySnapshot(lot) {
  renderLotteryHall(lot);
  renderMyTicketSection(lot);
  renderReputationSection(lot);
  syncNavBadges();
  /* 模型页的本锅可抽票数取自摇号快照，须随快照同步 */
  if (STATE.lastStatus && typeof renderModelsPage === 'function') renderModelsPage(STATE.lastStatus);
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

/* 本锅可抽口径（摇号页与模型页共用）：停抽时只给出原因，绝不展示不可抽的票数 */
function lotDrawState(p, openW, nextW) {
  const reason = p.block_reason || '';
  const resetLabel = p.next_reset_bjt_label || STATE.resetHm || '16:00';
  const stop = (text, tone, hint) => ({ blocked: true, text, tone, hint, num: null });
  if (reason === 'day_settled' || (!openW && !nextW)) return stop('今日已收锅', '', `${STATE.resetHm || '16:00'} 新周期刷新`);
  if (p.all_daily_exhausted === true || reason === 'all_daily_exhausted' || reason === 'upstream_daily_exhausted') return stop('物理耗尽', 'err', `${resetLabel} 刷新`);
  if (reason === 'snapshot_unavailable' || p.health === 'unknown') return stop('同步中', '', '上游状态同步中');
  if (reason === 'upstream_unavailable' || p.health === 'cooldown' || p.health === 'down') return stop('暂不可抽', 'warn', '号池临时冷却中');
  if (reason === 'insufficient_headroom') return stop('停发短求', 'warn', '已持票可继续短请求');
  if (reason === 'insufficient_pool') return stop('低于起申线', 'warn', `起申线 ${Number(p.min_claim || 1)} 次`);
  const num = modelNum(p.window_pool_available);
  if (num === null) return stop('同步中', '', '上游状态同步中');
  return { blocked: false, text: '', tone: '', hint: openW ? '本锅可抽' : '下锅可抽', num: Math.max(0, Math.floor(num)) };
}
/* 单票当量紧凑写法，如 8万/票 */
function lotTicketUnitText(rule) {
  return `${lotFmtTokens(rule.unit).replace(/\s+/g, '')}/票`;
}
/* 摇号卡微型双轨条：比例未知时显示虚线空轨，不补满 */
function lotMiniAxisHtml(label, axis) {
  const pct = axis.pct;
  const short = pct === null || axis.text === '不限' ? axis.text : (pct > 0 && pct < 1 ? '<1%' : `${Math.floor(pct)}%`);
  return `<div class="lot-axis-row" title="${escHtml(`${label}余量 ${axis.text}`)}">
            <span>${escHtml(label)}</span>
            ${modelBarHtml(pct)}
            <b class="tnum">${escHtml(short)}</b>
          </div>`;
}
/* 快照缺失或未启用摇号：保留两个面板，仅呈现空态 */
function renderLotteryEmpty(lot) {
  const put = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
  ['lotTimeline', 'lotBannerMeta'].forEach(id => document.getElementById(id)?.replaceChildren());
  ['lotWeightSummary', 'lotEarlyNotice'].forEach(id => document.getElementById(id)?.classList.add('hidden'));
  document.getElementById('lotWindowBanner')?.classList.add('closed');
  put('lotBannerTitle', lot ? '摇号暂未开放' : '正在同步摇号窗口…');
  put('lotBannerClock', '--:--');
  put('lotBannerSub', '');
  const grid = document.getElementById('lotPoolsGrid');
  if (grid) grid.innerHTML = `<div class="card"><div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">${lot ? '摇号暂未开放' : '摇号快照待同步'}</div><div class="empty-sub">${lot ? '开放后将在此展示模型池。' : '同步完成后自动展示模型池。'}</div></div></div>`;
  renderLotteryApplyBox();
}

function renderLotteryHall(lot) {
  updateLotteryState(lot);
  if (!lot || !lot.lottery_mode_enabled) {
    renderLotteryEmpty(lot);
    return;
  }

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
    document.getElementById('lotBannerSub').textContent = '申请份数越少，中签权重越高';
  } else if (nextW) {
    const nName = nextW.is_bonus ? `加开锅 (${nextW.label_bjt || ''})` : `第 ${nextW.window_idx} 锅 (${nextW.label_bjt || ''})`;
    document.getElementById('lotBannerTitle').textContent = `距离 ${nName} 开锅还有`;
    document.getElementById('lotBannerSub').textContent = '开奖时收回上一锅余票';
  } else {
    document.getElementById('lotBannerTitle').textContent = `今日 ${Number(cfg.daily_window_count) || wins.length} 锅已全部开奖完毕`;
    document.getElementById('lotBannerSub').textContent = `北京时间 ${STATE.resetHm || '16:00'} 刷新`;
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
  [['ruleC', true], ['ruleNP', false], ['ruleH', false]].forEach(([id, isCarbon]) => {
    const rule = lotTicketRule(cfg, isCarbon);
    setRule(`${id}Unit`, `${lotFmtTokens(rule.unit)} Token / 票`);
    setRule(`${id}Hard`, `输入上限 ${lotFmtTokens(rule.hard)}`);
  });
  document.querySelectorAll('[data-rule-waste]').forEach(el => { el.textContent = String(wastePct); });

  /* 原选池消失时先标记草稿需重选；申报台打开期间不改选，避免静默换池投递 */
  syncLotDraft(lot);
  if (!STATE.selectedBucketId || (!pools.some(p => p.id === STATE.selectedBucketId) && !lotApplyModalOpen())) {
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
      const ratio = modelNum(p.demand_ratio);
      const avail = Number(p.window_pool_available || 0);
      const rMin = Number(p.min_claim || 1);
      const rMax = Number(p.max_claim || rMin);
      const effMax = Number(p.effective_max_claim ?? 0);
      const dailyTot = Number(p.daily_pool_total ?? p.daily_pool_limit ?? 0) || 0;
      const remDaily = Number(p.daily_pool_remaining ?? dailyTot) || 0;
      const man = Number(p.manual_reserved ?? p.manual_reserved_quota ?? 0) || 0;
      const rollover = Number(p.rollover_from_prev || 0);
      const isAllExhausted = Boolean(p.all_daily_exhausted === true || p.block_reason === 'all_daily_exhausted' || p.block_reason === 'upstream_daily_exhausted');
      const isCooldown = Boolean(!isAllExhausted && (p.health === 'cooldown' || p.health === 'down' || p.block_reason === 'upstream_unavailable'));
      const isUnknown = Boolean(p.health === 'unknown' || p.block_reason === 'snapshot_unavailable');
      const isHeadroomInsufficient = Boolean(!isAllExhausted && p.block_reason === 'insufficient_headroom');
      const isPoolLow = Boolean(!isAllExhausted && p.block_reason === 'insufficient_pool');
      const resetLabel = p.next_reset_bjt_label || STATE.resetHm || '16:00';
      const daySettled = p.block_reason === 'day_settled' || (!openW && !nextW);
      const upcoming = p.block_reason === 'upcoming_window' || (!openW && Boolean(nextW));
      const isApplied = Boolean(curApp && curApp.bucket_id === p.id);
      const draw = lotDrawState(p, openW, nextW);
      const canJoin = Boolean(openW) && !draw.blocked && !hold.blocked && !frozen && avail >= rMin && effMax >= rMin && p.can_apply !== false && !isAllExhausted && !isCooldown && !isUnknown && !isHeadroomInsufficient && !isPoolLow;
      /* 竞争热度只在开窗且本锅可抽时成立；缺少比值时不推断 */
      const heat = openW && !draw.blocked && avail > 0 && ratio !== null
        ? [ratio <= 1.0 ? 'b-ok' : (ratio <= 2.0 ? 'b-warn' : 'b-err'), `${ratio <= 1.0 ? '充裕' : (ratio <= 2.0 ? '竞争' : '火爆')} ${ratio.toFixed(2)}x`]
        : null;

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
        stCls = 'b-primary'; stTxt = '可申领';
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

      const mainHtml = draw.blocked
        ? `<div class="lot-pool-avail is-stop ${draw.tone}">${escHtml(draw.text)}</div>`
        : `<div class="lot-pool-avail tnum">${escHtml(draw.num.toLocaleString('en-US'))} <span class="lot-pool-unit">${openW ? '次本锅可抽' : '次下锅可抽'}</span></div>`;
      const dailyLine = isUnknown && dailyTot <= 0
        ? '今日总上限待同步'
        : (remDaily >= dailyTot ? `今日总上限 ${dailyTot} 次` : `总上限 ${dailyTot} 次 · 余 ${remDaily} 次`) + (man > 0 ? `（直发占 ${man}）` : '');
      const reqAxis = modelAxis(modelNum(p.remaining), modelNum(p.limit), modelNum(p.pool_remaining_pct), fmtModelCount, ' 次', isUnknown);
      const tokAxis = modelAxis(modelNum(p.tokens_remaining), modelNum(p.token_limit), modelNum(p.tokens_remaining_pct), fmtModelTokens, '', isUnknown);
      const unitRule = lotTicketRule(cfg, String(p.id || '').includes('carbon'));
      /* 主行已写明停抽原因时不再重复同义徽标；可申领时由热度徽标代表状态 */
      const tags = [
        draw.text.includes(stTxt) || (canJoin && heat) ? '' : `<span class="badge ${stCls}">${escHtml(stTxt)}</span>`,
        heat ? `<span class="badge tnum ${heat[0]}">${escHtml(heat[1])}</span>` : '',
        `<span class="badge b-dim tnum" title="单票 Token 当量">${escHtml(lotTicketUnitText(unitRule))}</span>`,
        rollover > 0 && !daySettled ? `<span class="badge b-info tnum">+${escHtml(rollover)} 滚存</span>` : '',
      ].join('');
      const isSel = STATE.selectedBucketId === p.id;
      const fullTitle = p.display_name || p.id;
      const shortTitle = shortBucketTitle(p.display_name, p.id);
      return `<div class="lot-pool-card ${isSel ? 'selected' : ''} ${isApplied ? 'applied' : ''}" data-bid="${escHtml(p.id)}" data-lot-action="pool-select">
        <div class="lot-pool-name" title="${escHtml(fullTitle)}">${escHtml(shortTitle)}</div>
        ${mainHtml}
        <div class="lot-pool-sub lot-pool-daily tnum">${escHtml(dailyLine)}</div>
        <div class="lot-axis">
          ${lotMiniAxisHtml('次数', reqAxis)}
          ${lotMiniAxisHtml('Token', tokAxis)}
        </div>
        <div class="lot-pool-tags">${tags}</div>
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
    const isComp = Number(grant.window_idx) < 0;
    const isManual = !isComp && (Number(grant.window_idx) === 0 || !!grant.is_manual);
    const expAt = Number(grant.expires_at) > 0 ? fmtBjtDateTime(grant.expires_at) : '';
    const expireHtml = expAt
      ? `<div class="bowl-expire tnum"><span>${isComp || isManual ? '有效至' : '到点自动收回'}：北京时间 <b>${escHtml(expAt)}</b></span><span id="bowlExpireCd"></span></div>`
      : `<div class="bowl-expire tnum"><span>有效至北京时间 <b>${escHtml(STATE.resetHm || '16:00')}</b></span></div>`;
    const earlyHtml = hold.early ? `<div class="lot-early-note">${lotEarlyNoteHtml(grant.expires_at)}</div>` : '';
    const bowlBadge = isComp
      ? '<span class="badge b-primary">我的碗里饭票 · 系统退票补偿</span>'
      : isManual
      ? '<span class="badge b-primary">我的碗里饭票 · 管理员直发</span>'
      : `<span class="badge b-primary">我的碗里饭票 · 第 ${escHtml(grant.window_idx)} 锅中签</span>`;
    const bowlWarn = isComp
      ? '<div class="bowl-warn">24 小时有效，到期未用完免计浪费。</div>'
      : isManual
      ? '<div class="bowl-warn">到期未用完免计浪费。</div>'
      : `<div class="bowl-warn">${grant.shortened_exempt ? '本票因排班提前而缩短，到点收回时免审计。' : `0 使用 +2 层，浪费 > ${wastePct}% +1 层。`}</div>`;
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
        <button class="btn btn-primary btn-sm" type="button" data-lot-action="copy-base-url">复制酒馆地址并接入</button>
        <button class="btn btn-tonal btn-sm" type="button" data-lot-action="grant-release"${relBlocked ? ` disabled aria-disabled="true" title="${escHtml(exemptHint)}"` : ` title="${escHtml(exemptHint)}"`}>退回剩余额度</button>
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
      <button class="btn btn-primary btn-sm" type="button" style="margin-top:8px;" data-lot-action="goto-lottery">前往摇号申领健康号池</button>
    `;
  } else {
    bowlEl.className = 'card';
    bowlEl.innerHTML = `<div class="empty-state">
      <div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div>
      <div class="empty-title">碗里还没有中签饭票</div>
      <div class="empty-sub">申请份数越少，中签权重越高。</div>
      <button class="btn btn-primary btn-sm" type="button" style="margin-top:6px;" data-lot-action="goto-lottery">前往摇号</button>
    </div>`;
  }

  syncTicketExpiryClock();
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
  const canAppeal = stacks > 0 || Boolean(my.application_frozen);
  const appealCardHtml = `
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
        <textarea id="appealReasonInput" rows="3" placeholder="如因误判、临时断网或特殊情况导致未用完，请如实说明理由提交管理员复核..." data-lot-input="appeal-draft">${escHtml(curDraft)}</textarea>
        <div style="display:flex;justify-content:flex-end;margin-top:8px;">
          <button class="btn btn-primary btn-sm" type="button" data-lot-action="appeal-submit" ${hasPending ? 'disabled' : ''}>${hasPending ? '已有待审核申诉' : '提交申诉'}</button>
        </div>
      </div>
    ` : `<div class="notice notice-ok" style="margin-bottom:10px;"><span>当前信誉满分，无需申诉。继续保持良性使用即可！</span></div>`}
    ${appHtml ? `<div><div class="muted" style="font-size:0.77rem;margin-bottom:5px;">历史申诉进度</div>${appHtml}</div>` : ''}
  `;
  /* 正在输入（含输入法组合）且仍可申诉时，只更新输入框以外的内容 */
  if (draftInput && canAppeal && appealEl.contains(draftInput)
    && (document.activeElement === draftInput || appealComposingEl === draftInput)) {
    const next = htmlToFragment(appealCardHtml);
    if (patchAroundNode(appealEl, next, draftInput, next.querySelector('#appealReasonInput'))) return;
  }
  appealEl.innerHTML = appealCardHtml;
}


async function submitLotteryApply() {
  const maintBlocked = STATE.maintenanceClosed && !(STATE.lastUser && STATE.lastUser.is_admin);
  if (maintBlocked) return showToast('技术性闭站维护中，暂不可报名');
  if (STATE.lotApplyBusy || !STATE.selectedBucketId) return;
  const clamped = syncLotDraft(STATE.lottery);
  if (STATE.lotDraftReconfirm === 'pool') {
    renderLotteryApplyBox();
    return showToast(LOT_POOL_LOST_TEXT);
  }
  const openW = (STATE.lottery && STATE.lottery.current_open_window) || null;
  if (!openW) {
    renderLotteryApplyBox();
    return showToast('当前不在开窗期，请等待下一锅开放');
  }
  /* 换锅后的首次点击只提示确认；文案保留在申报台，再次点击才真正提交 */
  if (STATE.lotDraftReconfirm === 'window') {
    STATE.lotDraftReconfirm = 'acked';
    renderLotteryApplyBox();
    return showToast(LOT_WINDOW_CHANGED_TEXT);
  }
  if (clamped) {
    renderLotteryApplyBox();
    return showToast(LOT_CLAMP_TEXT);
  }
  const applySession = STATE.sessionSeq;
  const applyPage = STATE.activePage;
  const isStale = () => STATE.sessionSeq !== applySession || STATE.view !== 'portal';
  const payload = { bucket_id: STATE.selectedBucketId, requested_quota: STATE.selectedQuota, ...lotExpectedWindow(openW) };
  STATE.lotApplyBusy = true;
  window.bumpLotStateEpoch();
  renderLotteryApplyBox();
  try {
    const r = await fetch('/api/portal/lottery/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const j = await r.json().catch(() => ({}));
    if (isStale()) return;
    if (r.status === 503 && j?.error === 'site_maintenance') { enterMaintenanceGate(j); return; }
    if (r.status === 401) {
      showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效，请重新登录。');
      return;
    }
    if (r.status === 409 && j.code === 'window_changed') { await handleLotWindowChanged(j); return; }
    if (!r.ok || j.ok === false) return showToast(j.message || j.detail || '报名失败');
    showToast(`${j.message || '志愿已提交，关窗时统一公平摇号'} · 正在进入票仓`);
    closeApplyModal();
    window.bumpLotStateEpoch();
    if (j.lottery) renderLotterySnapshot(j.lottery);
    else await refreshLotterySilent();
    if (isStale()) return;
    rebindLotDraft();
    setTimeout(() => {
      /* 延迟期间会话已变更或用户已自行切页时，取消自动跳转 */
      if (STATE.sessionSeq !== applySession || STATE.activePage !== applyPage || STATE.view !== 'portal') return;
      const alreadyOnTicket = STATE.activePage === 'ticket';
      switchPortalPage('ticket');
      if (alreadyOnTicket && typeof loadRecords === 'function') loadRecords();
    }, 450);
  } catch {
    if (!isStale()) showToast('网络错误，请重试');
  } finally {
    /* 会话已切换时，新会话的提交标记由新会话自行管理 */
    if (STATE.sessionSeq === applySession) {
      STATE.lotApplyBusy = false;
      renderLotteryApplyBox();
    }
  }
}

async function cancelLotteryApply() {
  const openW = (STATE.lottery && STATE.lottery.current_open_window) || null;
  if (!confirm('确认撤回本锅摇号申请？')) return;
  const session = STATE.sessionSeq;
  window.bumpLotStateEpoch();
  try {
    const r = await fetch('/api/portal/lottery/cancel', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(lotExpectedWindow(openW)),
    });
    const j = await r.json().catch(() => ({}));
    if (STATE.sessionSeq !== session || STATE.view !== 'portal') return;
    if (r.status === 503 && j?.error === 'site_maintenance') { enterMaintenanceGate(j); return; }
    if (r.status === 409 && j.code === 'window_changed') { await handleLotWindowChanged(j); return; }
    if (!r.ok || j.ok === false) return showToast(j.message || j.detail || '撤回失败');
    showToast(j.message || '已撤回本锅申请');
    closeApplyModal();
    window.bumpLotStateEpoch();
    if (j.lottery) renderLotterySnapshot(j.lottery);
    else await refreshLotterySilent();
  } catch {
    if (STATE.sessionSeq === session && STATE.view === 'portal') showToast('网络错误，请重试');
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
  const session = STATE.sessionSeq;
  window.bumpLotStateEpoch();
  try {
    const r = await fetch('/api/portal/lottery/release', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (STATE.sessionSeq !== session || STATE.view !== 'portal') return;
    if (r.status === 503 && j?.error === 'site_maintenance') { enterMaintenanceGate(j); return; }
    if (!r.ok || j.ok === false) return showToast(j.message || j.detail || '退回失败');
    showToast(j.message || '已退回剩余额度');
    window.bumpLotStateEpoch();
    if (j.lottery) renderLotterySnapshot(j.lottery);
    else await refreshLotterySilent();
    /* 退票在票仓操作，同步更新下方摇号流水 */
    if (STATE.view === 'portal' && STATE.activePage === 'ticket') loadRecords();
  } catch {
    if (STATE.sessionSeq === session && STATE.view === 'portal') showToast('网络错误，请重试');
  }
}

async function submitAppeal() {
  const inp = document.getElementById('appealReasonInput');
  const reason = (inp ? inp.value : STATE.appealDraft || '').trim();
  /* 取值后立即清空，避免原始数字 ID 在请求失败后滞留页面 */
  if (inp) inp.value = '';
  STATE.appealDraft = '';
  if (!reason) return showToast('请先填写申诉理由');
  const session = STATE.sessionSeq;
  window.bumpLotStateEpoch();
  try {
    const r = await fetch('/api/portal/appeals', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason }),
    });
    const j = await r.json().catch(() => ({}));
    if (STATE.sessionSeq !== session || STATE.view !== 'portal') return;
    if (r.status === 503 && j?.error === 'site_maintenance') { enterMaintenanceGate(j); return; }
    if (r.status === 401) {
      showGateView(STATE.lastGate, j?.reason || 'unauthenticated', j?.message || '登录态已失效，请重新登录。');
      return;
    }
    if (!r.ok || j.ok === false) return showToast(j.message || j.detail || '提交申诉失败');
    showToast(j.message || '申诉已提交，请等待管理员审核');
    window.bumpLotStateEpoch();
    if (j.lottery) renderLotterySnapshot(j.lottery);
    else await refreshLotterySilent();
  } catch {
    if (STATE.sessionSeq === session && STATE.view === 'portal') showToast('网络错误，请重试');
  }
}
