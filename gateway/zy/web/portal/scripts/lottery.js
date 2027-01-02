// 首屏、轮询与操作结果同步完整快照，手动刷新只渲染当前页面。
function renderLotterySnapshot(lot) {
  renderLotteryHall(lot);
  renderMyTicketSection(lot);
  renderReputationSection(lot);
  syncNavBadges();
  /* 模型页随摇号快照同步：renderModelsPage 会以更新的池遥测覆盖 STATE.lastStatus 中的旧值 */
  if (STATE.lastStatus && typeof renderModelsPage === 'function') renderModelsPage(STATE.lastStatus);
}

function updateLotteryState(lot) {
  if (STATE.lottery === lot) return;
  STATE.lottery = lot;
  STATE.lotSnapshotAt = Date.now();
  /* 已关窗等快照或已流局的锅次不再接受报名，倒计时与报名入口一律按未开窗处理 */
  if (lot && lotWindowSnap(lot.current_open_window)) lot.current_open_window = null;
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
  const snap = lotSnapState(p.state, p.status, reason);
  if (snap === 'awaiting') return stop('同步快照中', '', LOT_AWAIT_TEXT);
  if (snap === 'void' && !openW) return stop('免责流局', '', LOT_VOID_TEXT);
  if (reason === 'day_settled' || (!openW && !nextW)) return stop('今日已收锅', '', `${STATE.resetHm || '16:00'} 新周期刷新`);
  if (p.all_daily_exhausted === true || reason === 'all_daily_exhausted' || reason === 'upstream_daily_exhausted') return stop('物理耗尽', 'err', `${resetLabel} 刷新`);
  if (reason === 'snapshot_unavailable' || p.health === 'unknown') return stop('同步中', '', '上游状态同步中');
  if (reason === 'upstream_unavailable' || p.health === 'cooldown' || p.health === 'down') return stop('暂不可抽', 'warn', '号池临时冷却中');
  if (reason === 'insufficient_headroom') return stop('停发短求', 'warn', '已持票可继续短请求');
  if (reason === 'insufficient_pool') return stop('低于起申线', 'warn', `起申线 ${Number(p.min_claim || 1)} 次`);
  const num = lotWindowPool(p);
  if (num === null) return stop('同步中', '', '上游状态同步中');
  return { blocked: false, text: '', tone: '', hint: openW ? '本锅可抽' : '下锅可抽', num: Math.max(0, Math.floor(num)) };
}
function lotPotLabel(openW, nextW) { return !openW && nextW ? '下锅可抽票数' : '本锅可抽票数'; }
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

/* 已报名后的票仓快捷入口；摇号页不再自动跳转 */
const LOT_GOTO_TICKET_HTML = '<button class="btn btn-tonal btn-sm" type="button" data-lot-action="goto-ticket">已报名 · 查看票仓</button>';
/* 池卡只保留可抽票数、简明限制原因、双轴水位与更新时间；限制口径与模型页同用 lotDrawState */
function lotPoolCardHtml(p, ctx) {
  const { lot, cfg, openW, nextW, hold, frozen, curApp } = ctx;
  const draw = lotDrawState(p, openW, nextW);
  const ratio = modelNum(p.demand_ratio);
  const rMin = Number(p.min_claim || 1);
  const rMax = Number(p.max_claim || rMin);
  const isUnknown = p.health === 'unknown' || p.block_reason === 'snapshot_unavailable';
  const isApplied = Boolean(curApp && curApp.bucket_id === p.id);
  const enough = !draw.blocked && draw.num >= rMin && Number(p.effective_max_claim ?? 0) >= rMin;

  let ctaCls = 'b-dim';
  let ctaHint = '当前暂不可申报该模型';
  if (draw.blocked) {
    ctaCls = draw.tone ? `b-${draw.tone}` : 'b-dim'; ctaHint = draw.hint;
  } else if (!openW) {
    ctaCls = 'b-info'; ctaHint = nextW && nextW.label_bjt ? `${nextW.label_bjt} 开锅可申` : '等待下一锅开放';
  } else if (frozen) {
    ctaCls = 'b-err'; ctaHint = PORTAL_STANDING_TEXT.frozen;
  } else if (hold.blocked) {
    ctaCls = 'b-info'; ctaHint = '手中饭票跨锅有效，暂不可报名';
  } else if (!enough) {
    ctaHint = '本锅余量低于起申线';
  } else if (p.can_apply !== false) {
    ctaCls = 'b-primary'; ctaHint = isApplied ? '点击卡片可修改' : (hold.early ? '持票可提前报名' : '点击弹出申报台');
  }

  /* 竞争热度只在开窗且本锅可抽时成立；缺少比值时不推断 */
  const heat = openW && !draw.blocked && draw.num > 0 && ratio !== null
    ? [ratio <= 1.0 ? 'b-ok' : (ratio <= 2.0 ? 'b-warn' : 'b-err'), `${ratio <= 1.0 ? '充裕' : (ratio <= 2.0 ? '竞争' : '火爆')} ${ratio.toFixed(2)}x`]
    : null;
  const tags = [
    heat ? `<span class="badge tnum ${heat[0]}">${escHtml(heat[1])}</span>` : '',
    p.void_outage === true && !openW && !draw.blocked ? `<span class="badge b-info">${LOT_VOID_TEXT}</span>` : '',
    `<span class="badge b-dim tnum" title="单票 Token 当量">${escHtml(lotTicketUnitText(lotTicketRule(cfg, String(p.id || '').includes('carbon'))))}</span>`,
  ].join('');
  const mainHtml = draw.blocked
    ? `<div class="lot-pool-avail is-stop ${draw.tone}">${escHtml(draw.text)}</div>`
    : `<div class="lot-pool-avail tnum">${escHtml(draw.num.toLocaleString('en-US'))} <span class="lot-pool-unit">次</span></div>`;
  const reqAxis = modelAxis(modelNum(p.remaining), modelNum(p.limit), modelNum(p.pool_remaining_pct), fmtModelCount, ' 次', isUnknown);
  const tokAxis = modelAxis(modelNum(p.tokens_remaining), modelNum(p.token_limit), modelNum(p.tokens_remaining_pct), fmtModelTokens, '', isUnknown);
  const sampled = lotSampledAt(lot, p);
  return `<div class="lot-pool-card ${STATE.selectedBucketId === p.id ? 'selected' : ''} ${isApplied ? 'applied' : ''}" data-bid="${escHtml(p.id)}" data-lot-action="pool-select">
        <div class="lot-pool-name" title="${escHtml(p.display_name || p.id)}">${escHtml(shortBucketTitle(p.display_name, p.id))}</div>
        <div class="lot-pool-sub">${lotPotLabel(openW, nextW)}</div>
        ${mainHtml}
        <div class="lot-axis">
          ${lotMiniAxisHtml('次数', reqAxis)}
          ${lotMiniAxisHtml('Token', tokAxis)}
        </div>
        <div class="lot-pool-tags">${tags}</div>
        <div class="lot-pool-sub tnum">${escHtml(p.applicants_count || 0)} 人报名 · 单次 ${escHtml(rMin)} ~ ${escHtml(rMax)} 次</div>
        <span class="badge ${ctaCls} lot-pool-cta">${escHtml(ctaHint)}</span>
        ${isApplied ? LOT_GOTO_TICKET_HTML : ''}
        <div class="lot-pool-time tnum">${sampled ? `更新于 ${escHtml(fmtBjtDateTime(sampled))}` : '更新时间待同步'}</div>
      </div>`;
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
  const winIco = d => `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;
  const winStates = {
    open: ['w-open', `${winIco('<path d="M4 11h16v3a6 6 0 0 1-6 6h-4a6 6 0 0 1-6-6z"/><path d="M2 11h20M9 7c0-1 1-1 1-2M14 7c0-1 1-1 1-2"/>')}报名中`],
    awaiting: ['w-sync', `${winIco('<path d="M20 11a8 8 0 0 0-14.9-3M4 4v4h4M4 13a8 8 0 0 0 14.9 3M20 20v-4h-4"/>')}同步快照中`],
    void: ['w-void', LOT_VOID_TEXT],
    settled: ['w-settled', `${winIco('<path d="m5 12 5 5 9-10"/>')}已开奖`],
    upcoming: ['w-upcoming', '待开放'],
  };
  document.getElementById('lotTimeline').innerHTML = wins.map(w => {
    const key = lotWindowSnap(w) || (w.state === 'open' ? 'open' : (w.settled || w.state === 'settled' ? 'settled' : 'upcoming'));
    const [cls, stTxt] = winStates[key];
    const namePrefix = w.is_bonus ? '加开锅' : `第${w.window_idx}锅`;
    return `<div class="lot-win-pill ${cls}">
      <div class="lot-win-title">${escHtml(namePrefix)} · ${escHtml(w.label_bjt || '')}</div>
      <div class="lot-win-sub">${stTxt}</div>
    </div>`;
  }).join('');

  // 2) Banner
  const banner = document.getElementById('lotWindowBanner');
  const snap = lotHallSnap(lot);
  banner.classList.toggle('closed', !openW);
  if (openW) {
    const wName = openW.is_bonus ? `临时加开锅 (${openW.label_bjt || ''})` : `第 ${openW.window_idx} 锅 (${openW.label_bjt || ''})`;
    document.getElementById('lotBannerTitle').textContent = `${wName} 正在接受申请 · 关窗统一摇号倒计时`;
    document.getElementById('lotBannerSub').textContent = '申请份数越少，中签权重越高';
  } else if (snap === 'awaiting') {
    document.getElementById('lotBannerTitle').textContent = LOT_AWAIT_TEXT;
    document.getElementById('lotBannerSub').textContent = `快照就绪后自动开奖${nextW && nextW.label_bjt ? ` · 下一锅 ${nextW.label_bjt}` : ''}`;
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
  const curApp = lotActiveApp(my);
  if (curApp) metaChips.push(LOT_GOTO_TICKET_HTML);
  /* 上一锅仍在等快照、但新一锅已开窗时，横幅主体留给新锅，同步状态以徽标说明 */
  if (openW && snap === 'awaiting') metaChips.push(`<span class="badge b-info">${LOT_AWAIT_TEXT}</span>`);
  else if (!openW && snap === 'void') metaChips.push(`<span class="badge b-info" title="不计连黑，不计浪费惩罚">${LOT_VOID_TEXT}</span>`);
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
    metaChips.push('<span class="badge b-err"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/></svg>' + PORTAL_STANDING_TEXT.frozen + '</span>');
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

  const hold = lotHoldState(my, openW);
  const wastePct = lotWastePct(cfg);
  // 3) Model pool grid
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
    const firstAvail = pools.find(p => p.can_apply !== false && (lotWindowPool(p) || 0) >= Number(p.min_claim || 1) && Number(p.effective_max_claim ?? 0) >= Number(p.min_claim || 1));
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
    earlyEl.innerHTML = hold.early ? lotEarlyNoteHtml(hold.grant.expires_at) : '';
  }
  if (pools.length) {
    gridEl.innerHTML = pools.map(p => lotPoolCardHtml(p, { lot, cfg, openW, nextW, hold, frozen, curApp })).join('');
  } else {
    gridEl.innerHTML = `<div class="card" style="grid-column:1/-1;"><div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无开放模型池</div><div class="empty-sub">请稍后刷新查看。</div></div></div>`;
  }

  // Keep modal content synced if currently open
  renderLotteryApplyBox();
}

/* 饭票来源：source 优先；旧接口缺字段时按 is_manual 与 window_idx 判断（加开锅的 window_idx 也是 0，故不得先看序号） */
function lotGrantSource(g) {
  const src = String(g.source || '').toLowerCase();
  const idx = modelNum(g.window_idx);
  if (src === 'compensation' || (src !== 'manual' && idx !== null && idx < 0)) return 'compensation';
  if (src === 'manual' || g.is_manual === true || g.is_manual === 1 || (!src && idx === 0)) return 'manual';
  return 'lottery';
}
const LOT_GRANT_SOURCE = {
  lottery: ['b-primary', '摇号中签'],
  manual: ['b-info', '管理直发'],
  compensation: ['b-ok', '异常补偿'],
};
/* 四项额度互不混用：在途冻结尚未核销，但也不可再用 */
function lotGrantQuota(g) {
  const n = v => Math.max(0, modelNum(v) ?? 0);
  const used = n(g.used_valid);
  const inflight = n(g.inflight_reserved ?? 0);
  const total = n(g.eff_limit ?? g.granted_quota ?? (modelNum(g.remaining) === null ? 0 : n(g.remaining) + used));
  return { total, used, inflight, spendable: n(g.spendable_now ?? Math.max(0, total - used - inflight)) };
}
/* 退票说明只转述后端给出的判定；两种字段都没有时不推断是否免责 */
function lotReleaseHint(g) {
  if (g.release_preview && g.release_preview.hint) return String(g.release_preview.hint);
  if (g.early_return_exempt === true) return '当前退回可并入下锅并免计浪费度';
  return g.early_return_exempt === false ? '今日窗口已全部结束，此时退回不免计浪费度' : '';
}
function lotGrantCardHtml(g, wastePct) {
  const q = lotGrantQuota(g);
  const source = lotGrantSource(g);
  const [srcCls, srcTxt] = LOT_GRANT_SOURCE[source];
  const paused = g.is_paused === true;
  const idx = modelNum(g.window_idx);
  const egg = modelNum(g.easter_egg_quota) || 0;
  const junk = modelNum(g.junk_strikes) || 0;
  const calls = modelNum(g.calls_valid, g.used_valid) || 0;
  const pct = q.total > 0 ? Math.min(100, q.spendable / q.total * 100) : 0;
  const exp = Number(g.expires_at) || 0;
  const pre = g.release_preview || null;
  const relBlocked = Boolean(pre && pre.can_release === false);
  const hint = lotReleaseHint(g);
  const relMeta = pre
    ? `已用 ${Number(pre.used_pct || 0)}%${relBlocked ? '' : ` · 可退 ${Number(pre.refundable_quota || 0)} 次`}${Number(pre.free_deadline_ts) > 0 ? ` · 免责退票截止 ${fmtBjtDateTime(pre.free_deadline_ts)}` : ''}`
    : '';
  const auditNote = source === 'compensation' ? '24 小时有效，到期未用完免计浪费。'
    : source === 'manual' ? '到期未用完免计浪费。'
    : g.shortened_exempt ? '本票因排班提前而缩短，到点收回时免审计。' : `0 使用 +2 层，浪费 > ${wastePct}% +1 层。`;
  const metric = (label, value, cls) => `<div class="bowl-metric${cls ? ` ${cls}` : ''}"><span>${label}</span><b class="tnum">${escHtml(value.toLocaleString('en-US'))}<i>次</i></b></div>`;
  return `<article class="bowl-grant${paused ? ' is-paused' : ''}">
        <div class="bowl-badges">
          <span class="badge ${srcCls}">${srcTxt}</span>
          ${paused ? '<span class="badge b-warn">暂停使用</span>' : ''}
          ${source === 'lottery' && idx !== null && idx >= 0 ? `<span class="badge b-dim tnum">${idx > 0 ? `第 ${escHtml(idx)} 锅` : '加开锅'}</span>` : ''}
          ${egg > 0 ? `<span class="badge b-ok tnum" title="彩蛋额度免计浪费度">彩蛋免责 +${escHtml(egg)} 次</span>` : ''}
        </div>
        <div class="bowl-model mono" title="${escHtml(g.display_name || g.bucket_id)}">${escHtml(shortBucketTitle(g.display_name, g.bucket_id))}</div>
        <div class="bowl-metrics">
          ${metric('总额度', q.total)}
          ${metric('已核销', q.used)}
          ${metric('在途冻结', q.inflight)}
          ${metric('立即可用', q.spendable, 'is-now')}
        </div>
        <div class="bar-track" aria-hidden="true"><div class="bar-fill" style="width:${pct.toFixed(1)}%"></div></div>
        <div class="bowl-expire tnum"><span>${source === 'lottery' && exp ? '到点自动收回' : '有效至'}：北京时间 <b>${escHtml(exp ? fmtBjtDateTime(exp) : (STATE.resetHm || '16:00'))}</b></span>${exp ? `<span class="bowl-expire-cd" data-grant-exp="${escHtml(exp)}"></span>` : ''}</div>
        <div class="bowl-warn tnum">有效调用 ${escHtml(calls)} 次${junk > 0 ? ` · 水字告警 ${escHtml(junk)} 次` : ''} · ${escHtml(auditNote)}</div>
        ${paused ? '<div class="bowl-warn">该池今日物理耗尽，本票暂停占坑，余额跨日完整保留，可改抽其他健康号池。</div>' : ''}
        <div class="bowl-actions">
          <button class="btn btn-tonal btn-sm" type="button" data-lot-action="grant-release" data-grant-id="${escHtml(lotGrantId(g))}" data-grant-gen="${escHtml(g.grant_gen)}"${hint ? ` title="${escHtml(hint)}"` : ''}${relBlocked ? ' disabled aria-disabled="true"' : ''}>退回剩余额度</button>
        </div>
        ${hint || relMeta ? `<div class="bowl-release-hint${relBlocked ? ' blocked' : ''}" role="note">
          ${hint ? `<span>${escHtml(hint)}</span>` : ''}
          ${relMeta ? `<span class="muted tnum">${escHtml(relMeta)}</span>` : ''}
        </div>` : ''}
      </article>`;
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
  const grants = lotGrantList(my);
  const usable = grants.some(g => g.is_paused !== true);
  const hold = lotHoldState(my, openW);
  if (grants.length) {
    bowlEl.className = 'bowl-card';
    bowlEl.innerHTML = `
      ${hold.early ? `<div class="lot-early-note">${lotEarlyNoteHtml(hold.grant.expires_at)}</div>` : ''}
      <div class="bowl-grants${grants.length > 1 ? ' is-multi' : ''}">${grants.map(g => lotGrantCardHtml(g, lotWastePct(cfg))).join('')}</div>
      <div class="bowl-actions">
        ${usable
          ? '<button class="btn btn-primary btn-sm" type="button" data-lot-action="copy-base-url">复制酒馆地址并接入</button>'
          : '<button class="btn btn-primary btn-sm" type="button" data-lot-action="goto-lottery">前往摇号申领健康号池</button>'}
      </div>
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
  const freezeStacks = Number(cfg.freeze_stacks || 3);
  const isAdmin = Boolean(STATE.lastUser && STATE.lastUser.is_admin === true);
  const isBanned = Boolean(STATE.lastUser && STATE.lastUser.is_banned === true);
  const maintBlocked = Boolean(STATE.maintenanceClosed) && !isAdmin;
  const repGrid = document.getElementById('repKpiGrid');
  if (repGrid) {
    const banIco = '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/></svg>';
    const warnIco = '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>';
    const okIco = '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/></svg>';
    /* 由重到轻只取一项：封禁 > 闭站 > 冻结 > 惩罚 > 良好 */
    const [repTone, repIco, repTxt, repNote] = isBanned ? ['err', banIco, PORTAL_STANDING_TEXT.banned, '请退出后重新登录，查看封禁说明']
      : maintBlocked ? ['warn', warnIco, PORTAL_STANDING_TEXT.maintenance, '期间暂停摇号与调用']
      : my.application_frozen ? ['err', banIco, PORTAL_STANDING_TEXT.frozen, `满 ${freezeStacks} 层已冻结申请，可下方申诉`]
      : stacks > 0 ? ['warn', warnIco, `DEBUFF ${stacks} 层`, `当前权重系数 ×${Math.pow(penFactor, stacks).toFixed(2)}`]
      : ['ok', okIco, '履约良好', '无惩罚 DEBUFF，权重满额'];
    const repStatus = `<span style="color:var(--${repTone});">${repIco}${escHtml(repTxt)}</span>`;
    const repSub = escHtml(isAdmin && !isBanned ? PORTAL_STANDING_TEXT.adminExempt : repNote);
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
        ${my.application_frozen ? '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/></svg>' + PORTAL_STANDING_TEXT.frozen + '（满 ' + freezeStacks + ' 层惩罚）' : (stacks > 0 ? '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>惩罚记录与在线申诉' : '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/></svg>惩罚记录与在线申诉')}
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
  if (maintBlocked) return showToast(`${PORTAL_STANDING_TEXT.maintenance}，暂不可报名`);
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
    showToast(j.message || '志愿已提交，关窗时统一公平摇号');
    closeApplyModal();
    window.bumpLotStateEpoch();
    if (j.lottery) renderLotterySnapshot(j.lottery);
    else await refreshLotterySilent();
    if (isStale()) return;
    /* 停留在当前页：报名状态已就地刷新，票仓由「已报名 · 查看票仓」按钮进入 */
    rebindLotDraft();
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

const LOT_GRANT_STALE_TEXT = '票据状态已变更，请刷新后重试';
/* 票号与代际双键必须来自用户点击的那张票，缺一不可，避免轮询换票后误退另一张 */
async function releaseLotteryGrant(grantId, grantGen) {
  const validKey = v => /^\d+$/.test(String(v ?? ''));
  if (!validKey(grantId) || !validKey(grantGen)) {
    showToast(LOT_GRANT_STALE_TEXT);
    await refreshLotterySilent();
    return;
  }
  const grant = lotGrantList(STATE.lottery && STATE.lottery.my_status)
    .find(g => lotGrantId(g) === String(grantId) && String(g.grant_gen) === String(grantGen)) || null;
  const relPrev = grant && grant.release_preview;
  if (relPrev && relPrev.can_release === false) {
    showToast(relPrev.hint || '当前暂不可退票，请先有效使用部分额度');
    return;
  }
  const hint = grant ? lotReleaseHint(grant) : '';
  const refundable = relPrev ? modelNum(relPrev.refundable_quota) : null;
  const msg = `${hint ? `${hint}\n\n` : ''}退回后${refundable === null ? '剩余额度' : `剩余 ${refundable} 次`}将并入下一锅，这张票随即失效。确认退回？`;
  if (!confirm(msg)) return;
  const session = STATE.sessionSeq;
  window.bumpLotStateEpoch();
  try {
    const r = await fetch('/api/portal/lottery/release', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ grant_id: Number(grantId), grant_gen: Number(grantGen) }),
    });
    const j = await r.json().catch(() => ({}));
    if (STATE.sessionSeq !== session || STATE.view !== 'portal') return;
    if (r.status === 503 && j?.error === 'site_maintenance') { enterMaintenanceGate(j); return; }
    if (r.status === 409) {
      showToast(j.message || j.detail || '票据状态已变更，请刷新后重试');
      window.bumpLotStateEpoch();
      await refreshLotterySilent();
      return;
    }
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
