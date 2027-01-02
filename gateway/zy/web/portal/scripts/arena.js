/* ==================== 博弈台 (#p-page-arena) ==================== */
const ARENA_STATE = {
  timer: null,
  seq: 0,
  data: null,
  error: '',
  selectedBucket: '',
  simQuota: null,
  simServerProb: null,
  simTimer: null,
  simSeq: 0,
  simBoundsKey: '',
  /* 试算所依据的池容量与需求指纹，变化即作废服务端试算缓存 */
  simPoolSig: '',
  busy: false,
  lastProb: null,
  lastDelta: 0,
  pulseDir: '',
  lastCloseAt: 0,
  /* 试算草稿所属锅次；needConfirm 取 '' / 'window' / 'pool' / 'acked'（换锅已提示，仅保留文案） */
  draftWindowKey: '',
  needConfirm: '',
  clampNote: false,
  dragging: false,
  renderPending: false,
};
const ARENA_PROB_HIST = [];
/* 各容器上次写入的 HTML，内容未变时不重建节点 */
const ARENA_DOM = Object.create(null);
const ARENA_EMPTY_CAT = `<div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div>`;
const ARENA_PROB_LABEL = '实时快照试算概率';
const ARENA_PROB_HINT = '基于当前只读快照实时试算';
/* 开奖快照状态：awaiting 等待同步，void 超时流局。title / sub 用于休锅空态，badge 用于角标与按钮 */
const ARENA_SNAP = {
  awaiting: { title: '正在同步开奖快照…', sub: '快照就绪后自动开奖，无需操作。', badge: '快照同步' },
  void: { title: '开奖快照超时免责流局', sub: '不计连黑、不计浪费惩罚，可继续参与后续锅次。', badge: '免责流局' },
};
const ARENA_PEER_HINT = '<div class="arena-peer-note">入锅报名后将为你匹配同池胜率 ±10% 内的相近对手</div>';

function arenaNum(v, fb = 0) {
  const n = Number(v);
  return Number.isFinite(n) ? n : fb;
}
function arenaFmtCd(sec) {
  sec = Math.max(0, Math.floor(arenaNum(sec, 0)));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const p2 = x => String(x).padStart(2, '0');
  return h > 0 ? `${p2(h)}:${p2(m)}:${p2(s)}` : `${p2(m)}:${p2(s)}`;
}
function arenaRemainSec(d) {
  const my = (d && d.my_state) || {};
  const w = (d && d.window) || {};
  return arenaNum(w.remaining_seconds ?? (d && d.remaining_seconds) ?? my.seconds_until_close ?? (d && d.seconds_until_close), 0);
}
function arenaSnapState(...states) {
  if (states.includes('awaiting_snapshot')) return 'awaiting';
  return states.includes('void_unsettled') || states.includes('cancelled_outage') ? 'void' : '';
}
function arenaWindowSnap(d) {
  const w = (d && d.window) || {};
  return d ? arenaSnapState(w.state, w.status, d.window_state, d.window_status) : '';
}
/* 休锅期展示状态：锅次优先；部分模型池流局时锅次仍为已开奖，以本人申请状态为准 */
function arenaClosedSnap(d) {
  const my = (d && d.my_state) || {};
  return !d || d.window_open ? '' : (arenaWindowSnap(d) || arenaSnapState(my.status, my.application_status));
}
function arenaPoolSnap(pool) {
  if (!pool) return '';
  return pool.void_outage === true ? 'void' : arenaSnapState(pool.state, pool.status, pool.block_reason);
}
/* 当前开放锅次；未开窗时返回 null */
function arenaOpenWindow(d) { return (d && d.window_open && d.window) || null; }
/* 锅次日期，锅次标识与预期锅次共用：依次取锅次对象、快照顶层、大厅同一锅；均缺失时返回空串 */
function arenaWindowDay(d) {
  const win = arenaOpenWindow(d);
  if (!win) return '';
  const own = win.pt_date || win.bjt_date || d.pt_date || d.bjt_date;
  if (own) return String(own);
  const hallWin = (STATE.lottery && STATE.lottery.current_open_window) || null;
  const sameWin = hallWin && win.window_idx != null && hallWin.window_idx != null
    && Number(hallWin.window_idx) === Number(win.window_idx) ? hallWin : null;
  return String((sameWin && (sameWin.pt_date || sameWin.bjt_date)) || '');
}
function arenaWindowKey(d) {
  const win = arenaOpenWindow(d);
  return win ? lotWindowKey({ pt_date: arenaWindowDay(d), window_idx: win.window_idx }) : '';
}
/* 核对草稿所属锅次，换锅时标记需重新确认。返回本次是否发生换锅 */
function arenaSyncWindowKey(d) {
  const prev = ARENA_STATE.draftWindowKey;
  const key = arenaWindowKey(d);
  /* 同一锅序暂时取不到日期时保留原标识，待日期恢复后再比对 */
  if (!key || key === prev || (key.startsWith(':') && prev.endsWith(key))) return false;
  ARENA_STATE.draftWindowKey = key;
  if (!prev) return false;
  if (ARENA_STATE.needConfirm !== 'pool') ARENA_STATE.needConfirm = 'window';
  return true;
}
/* 预期锅次：加开锅的 window_idx 为 0，只按是否缺失判断。
   日期或锅次无法确定时返回 null，调用方不得提交 */
function arenaExpectedWindow(d) {
  const win = arenaOpenWindow(d);
  if (!win || win.window_idx == null || win.window_idx === '') return null;
  const idx = Number(win.window_idx);
  if (!Number.isInteger(idx)) return null;
  const day = arenaWindowDay(d);
  return day ? { expected_pt_date: day, expected_window_idx: idx } : null;
}
const ARENA_WINDOW_SYNC_TEXT = '当前摇号锅次信息同步中，请稍候确认新锅次后重试';
/* 无法确定预期锅次：拦截提交并立即同步大厅与博弈台快照 */
function arenaBlockUnknownWindow() {
  showToast(ARENA_WINDOW_SYNC_TEXT);
  refreshLotterySilent();
  loadArenaData(false);
}
/* 写操作返回的大厅快照是否仍处于提交时的锅次；未附带快照时不作判断 */
function arenaSameReturnedWindow(lot, expected) {
  if (!lot) return true;
  const win = lot.current_open_window;
  return Boolean(win) && win.window_idx != null && Number(win.window_idx) === expected.expected_window_idx
    && [win.pt_date, win.bjt_date].some(day => day && String(day) === expected.expected_pt_date);
}
function arenaPoolsOf(d) {
  const raw = (d && (d.pools || d.buckets)) || [];
  return Array.isArray(raw) ? raw : [];
}
function arenaBucketId(p) { return String((p && (p.bucket_id || p.bucket || p.id)) || ''); }
function arenaPoolLabel(p) { return String((p && (p.short_label || p.display_name || p.label || p.bucket_id || p.bucket)) || '未知池'); }
function arenaPoolEntries(p) {
  const raw = (p && (p.participants || p.entries || p.applicants)) || [];
  return Array.isArray(raw) ? raw : [];
}
function arenaTitleCls(title) {
  const t = String(title || '');
  if (!t) return 'neutral';
  if (/欧|连中|神抽|幸运/.test(t)) return 'lucky';
  if (/非|连黑|翻车|保底/.test(t)) return 'unlucky';
  return 'neutral';
}
function arenaAvatarHtml(item) {
  const rawName = String((item && (item.display_name || item.global_name || item.username || item.name)) || '社区成员');
  const name = /^\d{15,22}$/.test(rawName) ? '社区成员' : (typeof portalScrubText === 'function' ? portalScrubText(rawName) : rawName);
  /* 仅允许站内代理路径，禁止外部 https:// 直连 Discord CDN */
  const raw = String((item && (item.avatar_url || item.avatar)) || '').trim();
  const url = (typeof portalSafeAvatar === 'function')
    ? portalSafeAvatar(raw)
    : (((raw.startsWith('/api/portal/avatar/') || raw.startsWith('/__zy/admin/avatar/')) && !raw.includes('..') && !raw.includes('\\')) ? raw : '');
  const iniChar = escHtml(name.replace(/^[@#]+/, '').trim().slice(0, 1).toUpperCase() || '社');
  return `<span class="arena-ava" aria-hidden="true"><span class="arena-ava-ini">${iniChar}</span>${url ? `<img src="${escHtml(url)}" alt="" loading="lazy" referrerpolicy="no-referrer" data-zy-avatar-img="1" />` : ''}</span>`;
}
function arenaTitlePill(title) {
  const t = String(title || '').trim();
  if (!t) return '';
  return `<span class="arena-title-pill ${arenaTitleCls(t)}">${escHtml(t)}</span>`;
}
function arenaNormProb(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return 0;
  return Math.max(0, Math.min(100, n));
}
/* 本锅容量：window_pool 为规范字段，其余为旧接口别名 */
function arenaPoolCap(pool) {
  return arenaNum(pool && (pool.window_pool ?? pool.window_pool_available ?? pool.pool_available ?? pool.available_quota ?? pool.capacity), 0);
}
function arenaSimWinProb(pool, myBaseWeight, newQuota, alpha = 1.2, runs = 250) {
  const cap = arenaPoolCap(pool);
  const q = Math.max(1, Math.round(arenaNum(newQuota, 1)));
  if (cap <= 0 || q > cap) return 0;
  const a = Math.max(0.1, arenaNum(alpha, 1.2));
  const minQ = Math.max(1, arenaNum(pool && pool.min_claim, 1));
  const others = arenaPoolEntries(pool).filter(e => !e.is_me).map(e => {
    const eq = Math.max(1, Math.round(arenaNum(e.requested_quota ?? e.quota, 1)));
    return {
      q: eq,
      w: Math.max(0.0001, arenaNum(e.weight, 0) || Math.pow(minQ / Math.max(minQ, eq), a)),
    };
  });
  const meW = Math.max(0.0001, arenaNum(myBaseWeight, 1) * Math.pow(minQ / Math.max(minQ, q), a));
  if (!others.length) {
    const reqSum = arenaNum(pool && pool.requested_sum, 0);
    if (reqSum <= 0) return 100;
    return Math.round(Math.min(100, (cap / Math.max(1, reqSum + q)) * 100) * 10) / 10;
  }
  const totalReq = others.reduce((s, x) => s + x.q, 0) + q;
  if (totalReq <= cap) return 100;
  let wins = 0;
  for (let r = 0; r < runs; r++) {
    let left = cap;
    const bag = others.map(x => ({ q: x.q, w: x.w, me: false }));
    bag.push({ q, w: meW, me: true });
    while (bag.length && left > 0) {
      let wSum = 0;
      for (let i = 0; i < bag.length; i++) wSum += bag[i].w;
      if (wSum <= 0) break;
      let pick = Math.random() * wSum;
      let idx = bag.length - 1;
      for (let i = 0; i < bag.length; i++) {
        pick -= bag[i].w;
        if (pick <= 0) { idx = i; break; }
      }
      const chosen = bag.splice(idx, 1)[0];
      if (chosen.q <= left) {
        left -= chosen.q;
        if (chosen.me) { wins++; break; }
      } else if (chosen.me) {
        break;
      }
    }
  }
  return Math.round((wins / runs) * 1000) / 10;
}
function arenaEcgSvg(hist) {
  const pts = hist.length ? hist : [0];
  const W = 360, H = 112, L = 32, R = 10, T = 10, B = 18;
  const cw = W - L - R, ch = H - T - B;
  const vals = pts.map(p => arenaNormProb(p.v));
  const minV = Math.max(0, Math.floor((Math.min(...vals) - 8) / 10) * 10);
  const maxV = Math.min(100, Math.max(minV + 20, Math.ceil((Math.max(...vals) + 8) / 10) * 10));
  const x = i => pts.length === 1 ? L + cw / 2 : L + (i / (pts.length - 1)) * cw;
  const y = v => T + (1 - (v - minV) / Math.max(1, maxV - minV)) * ch;
  const d = pts.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(arenaNormProb(p.v)).toFixed(1)}`).join(' ');
  const lastX = x(pts.length - 1).toFixed(1);
  const lastY = y(arenaNormProb(pts[pts.length - 1].v)).toFixed(1);
  const area = pts.length > 1
    ? `${d} L${x(pts.length - 1).toFixed(1)},${(T + ch).toFixed(1)} L${x(0).toFixed(1)},${(T + ch).toFixed(1)} Z`
    : '';
  const ticks = [minV, Math.round((minV + maxV) / 2), maxV];
  let grid = '';
  ticks.forEach(t => {
    const yy = y(t).toFixed(1);
    grid += `<line x1="${L}" x2="${W - R}" y1="${yy}" y2="${yy}" stroke="currentColor" stroke-opacity="0.1" stroke-dasharray="3 4" vector-effect="non-scaling-stroke"/>`;
    grid += `<text x="${L - 5}" y="${(Number(yy) + 3).toFixed(1)}" text-anchor="end" font-size="9.5" fill="currentColor" fill-opacity="0.5">${t}%</text>`;
  });
  return `<svg class="arena-ecg-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="${ARENA_PROB_LABEL}波形">
    <defs>
      <linearGradient id="arenaEcgGrad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" style="stop-color:var(--primary);stop-opacity:0.28"/>
        <stop offset="100%" style="stop-color:var(--primary);stop-opacity:0.02"/>
      </linearGradient>
    </defs>
    ${grid}
    ${area ? `<path d="${area}" fill="url(#arenaEcgGrad)"/>` : ''}
    ${pts.length > 1 ? `<path d="${d}" fill="none" style="stroke:var(--primary)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>` : ''}
    <circle cx="${lastX}" cy="${lastY}" r="7" style="fill:var(--primary);opacity:0.18"/>
    <circle cx="${lastX}" cy="${lastY}" r="3.4" style="fill:var(--primary);stroke:var(--surface,#fff)" stroke-width="1.5"/>
  </svg>`;
}
function arenaPickActivePool(d) {
  const pools = arenaPoolsOf(d);
  if (!pools.length) {
    /* 开窗中模型池整体消失：草稿作废，池恢复后仍须重新确认 */
    if (ARENA_STATE.selectedBucket && d && d.window_open) {
      ARENA_STATE.needConfirm = 'pool';
      ARENA_STATE.simQuota = null;
    }
    return null;
  }
  const my = (d && d.my_state) || {};
  const myBid = String(my.bucket_id || my.bucket || '');
  if (ARENA_STATE.selectedBucket) {
    const found = pools.find(p => arenaBucketId(p) === ARENA_STATE.selectedBucket);
    if (found) return found;
    /* 原选池已消失：界面改显示其他池，但提交前必须由用户重新确认 */
    ARENA_STATE.needConfirm = 'pool';
    ARENA_STATE.simQuota = null;
  }
  if (my.applied && myBid) {
    const found = pools.find(p => arenaBucketId(p) === myBid);
    if (found) { ARENA_STATE.selectedBucket = myBid; return found; }
  }
  ARENA_STATE.selectedBucket = arenaBucketId(pools[0]);
  return pools[0];
}
function arenaMyBaseMult(d) {
  const my = (d && d.my_state) || {};
  // effective_weight_multiplier already includes penalty_factor; never multiply it again.
  const m = arenaNum(my.effective_weight_multiplier ?? my.pity_multiplier_effective ?? my.user_weight_multiplier ?? my.pity_mult ?? my.streak_mult, 0);
  if (m > 0) return m;
  const a = arenaNum(d && d.alpha, 1.2);
  const w = arenaNum(my.weight, 0);
  const q = arenaNum(my.requested_quota, 0);
  if (w > 0 && q > 0) {
    const pools = arenaPoolsOf(d);
    const myBid = String(my.bucket_id || my.bucket || '');
    const p = pools.find(x => arenaBucketId(x) === myBid) || pools[0];
    const minQ = Math.max(1, arenaNum(p && p.min_claim, 1));
    return w / Math.pow(minQ / Math.max(minQ, q), a);
  }
  return 1;
}
function arenaPoolBounds(pool, my) {
  my = my || {};
  const myBid = String(my.bucket_id || my.bucket || '');
  const sameInPool = Boolean(my.applied && pool && arenaBucketId(pool) === myBid);
  const minQ = Math.max(1, arenaNum(pool && pool.min_claim, 1));
  const rawMax = arenaNum(pool && (pool.effective_max_claim ?? pool.max_claim), sameInPool ? Math.max(minQ, arenaNum(my.requested_quota, minQ)) : minQ);
  const isExhausted = Boolean(pool && pool.all_daily_exhausted === true);
  const isCooldown = Boolean(pool && !isExhausted && (pool.health === 'cooldown' || pool.health === 'down' || pool.block_reason === 'upstream_unavailable' || pool.block_reason === 'upstream_daily_exhausted'));
  const isUnknown = Boolean(pool && (pool.health === 'unknown' || pool.block_reason === 'snapshot_unavailable'));
  const isHeadroom = Boolean(pool && !isExhausted && (pool.block_reason === 'insufficient_headroom'));
  const isPoolLow = Boolean(pool && !isExhausted && (pool.block_reason === 'insufficient_pool'));
  const canApply = pool ? pool.can_apply !== false : true;
  const snap = arenaPoolSnap(pool);
  const claimable = Boolean(pool) && canApply && !snap && !(rawMax <= 0 || rawMax < minQ || isExhausted || isCooldown || isUnknown || isHeadroom || isPoolLow);
  return { minQ, maxQ: claimable ? Math.max(minQ, Math.floor(rawMax)) : minQ, claimable, sameInPool, isExhausted, isCooldown, isUnknown, isHeadroom, isPoolLow, canApply, snap };
}
/* 持票状态：blocked 为旧票在本锅开奖后仍有效；early 为旧票用到开奖、可提前入锅 */
function arenaHoldState(d) {
  const my = (d && d.my_state) || {};
  const early = Boolean(d && d.window_open) && my.can_apply_early === true;
  return { early, blocked: !early && my.expires_at != null && lotGrantOutlivesDraw(my.expires_at, d && d.window) };
}
function arenaResetSimProb() {
  ARENA_STATE.simSeq++;
  ARENA_STATE.simServerProb = null;
  if (ARENA_STATE.simTimer) { clearTimeout(ARENA_STATE.simTimer); ARENA_STATE.simTimer = null; }
}
function arenaSyncSimQuota(pool, my, reset) {
  if (!pool) return null;
  const b = arenaPoolBounds(pool, my);
  const slotKey = `${arenaOpenWindow(ARENA_STATE.data) ? ARENA_STATE.draftWindowKey : ''}|${arenaBucketId(pool)}`;
  const sameSlot = ARENA_STATE.simBoundsKey.startsWith(`${slotKey}:`);
  const boundsKey = `${slotKey}:${b.minQ}:${b.maxQ}:${b.claimable ? 1 : 0}`;
  /* 容量与需求单独成指纹，不并入 simBoundsKey：后者决定滑块节点能否复用 */
  const poolSig = `${arenaPoolCap(pool)}:${pool.requested_sum ?? ''}:${pool.applicants_count ?? ''}`;
  const boundsChanged = Boolean(ARENA_STATE.simBoundsKey && (ARENA_STATE.simBoundsKey !== boundsKey || ARENA_STATE.simPoolSig !== poolSig));
  ARENA_STATE.simBoundsKey = boundsKey;
  ARENA_STATE.simPoolSig = poolSig;
  if (!b.claimable) {
    ARENA_STATE.simQuota = null;
    arenaResetSimProb();
    return b;
  }
  if (reset || ARENA_STATE.simQuota == null) {
    const baseQ = b.sameInPool ? arenaNum(my && my.requested_quota, b.minQ) : b.minQ;
    ARENA_STATE.simQuota = Math.max(b.minQ, Math.min(b.maxQ, Math.round(baseQ)));
    if (reset || boundsChanged) arenaResetSimProb();
    return b;
  }
  const prevQ = ARENA_STATE.simQuota;
  const curQ = Math.max(b.minQ, Math.min(b.maxQ, Math.round(arenaNum(prevQ, b.minQ))));
  if (curQ !== prevQ) ARENA_STATE.simQuota = curQ;
  if (sameSlot && curQ < prevQ) ARENA_STATE.clampNote = true;
  if (boundsChanged || curQ !== prevQ) arenaResetSimProb();
  return b;
}
function arenaSchedulePoll(open) {
  if (ARENA_STATE.timer) { clearInterval(ARENA_STATE.timer); ARENA_STATE.timer = null; }
  const ms = open ? 2500 : 12000;
  ARENA_STATE.timer = setInterval(() => {
    if (STATE.activePage !== 'arena' || STATE.view !== 'portal') { window.leaveArenaPage(); return; }
    if (document.hidden) return;
    loadArenaData(true);
  }, ms);
}
window.enterArenaPage = function () {
  if (!ARENA_STATE.data) renderArena();
  loadArenaData(false);
  arenaSchedulePoll(Boolean(ARENA_STATE.data && ARENA_STATE.data.window_open));
};
window.leaveArenaPage = function () {
  /* 作废在途的博弈数据与试算响应 */
  ARENA_STATE.seq++;
  ARENA_STATE.simSeq++;
  if (ARENA_STATE.timer) { clearInterval(ARENA_STATE.timer); ARENA_STATE.timer = null; }
  if (ARENA_STATE.simTimer) { clearTimeout(ARENA_STATE.simTimer); ARENA_STATE.simTimer = null; }
  ARENA_STATE.dragging = false;
  ARENA_STATE.renderPending = false;
};
/* 会话切换：清空上一账号的博弈数据、试算草稿与胜率轨迹（seq / simSeq 只增不减） */
window.resetArenaState = function () {
  window.leaveArenaPage();
  Object.assign(ARENA_STATE, {
    data: null, error: '', selectedBucket: '', simQuota: null, simServerProb: null, simBoundsKey: '', simPoolSig: '',
    busy: false, lastProb: null, lastDelta: 0, pulseDir: '', lastCloseAt: 0,
    draftWindowKey: '', needConfirm: '', clampNote: false,
  });
  ARENA_PROB_HIST.length = 0;
  Object.keys(ARENA_DOM).forEach(id => { delete ARENA_DOM[id]; });
};
async function loadArenaData(silent = false) {
  if (STATE.view !== 'portal' || STATE.activePage !== 'arena') return;
  const seq = ++ARENA_STATE.seq;
  const session = STATE.sessionSeq;
  const isStale = () => seq !== ARENA_STATE.seq || STATE.sessionSeq !== session
    || STATE.view !== 'portal' || STATE.activePage !== 'arena';
  try {
    const r = await fetch('/api/portal/lottery/arena', { cache: 'no-store' });
    if (isStale()) return;
    if (r.status === 401) {
      const j = await r.json().catch(() => ({}));
      if (isStale()) return;
      window.leaveArenaPage();
      showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效，请重新登录。');
      return;
    }
    if (r.status === 503) {
      const j = await r.json().catch(() => ({}));
      if (isStale()) return;
      if (j?.error === 'site_maintenance') {
        window.leaveArenaPage();
        enterMaintenanceGate(j);
        return;
      }
    }
    if (!r.ok) {
      ARENA_STATE.error = r.status === 404 ? '博弈接口尚未就绪，稍后再来看看' : `博弈数据暂时不可用 (${r.status})`;
      if (!ARENA_STATE.data) renderArena();
      return;
    }
    const d = await r.json();
    if (isStale()) return;
    /* 等待开奖快照或已流局的锅次一律按关窗处理，不再接受投注 */
    if (arenaWindowSnap(d)) d.window_open = false;
    const prevOpen = ARENA_STATE.data ? Boolean(ARENA_STATE.data.window_open) : null;
    ARENA_STATE.error = '';
    ARENA_STATE.data = d;
    const my = d.my_state || {};
    const titleTxt = my.title_label || my.luck_title || my.title || '';
    if (titleTxt && typeof window.setProfileTitle === 'function') window.setProfileTitle(titleTxt);
    if (d.window_open && my.applied && my.win_prob_pct != null) {
      const curP = arenaNormProb(my.win_prob_pct);
      if (ARENA_STATE.lastProb != null) {
        const diff = Math.round((curP - ARENA_STATE.lastProb) * 10) / 10;
        if (Math.abs(diff) >= 0.1) {
          ARENA_STATE.lastDelta = diff;
          ARENA_STATE.pulseDir = diff > 0 ? 'up' : 'down';
        } else {
          ARENA_STATE.pulseDir = '';
        }
      }
      ARENA_STATE.lastProb = curP;
      ARENA_PROB_HIST.push({ ts: Date.now(), v: curP });
      if (ARENA_PROB_HIST.length > 24) ARENA_PROB_HIST.shift();
    }
    const secClose = arenaRemainSec(d);
    ARENA_STATE.lastCloseAt = secClose > 0 ? Date.now() + secClose * 1000 : (d.close_at ? bjtToDate(d.close_at).getTime() : 0);
    /* 换锅后保留试算份数，但首次提交前须重新确认 */
    arenaSyncWindowKey(d);
    const activePool = arenaPickActivePool(d);
    arenaSyncSimQuota(activePool, my, false);
    if (prevOpen !== Boolean(d.window_open)) {
      arenaSchedulePoll(Boolean(d.window_open));
    }
    renderArena();
  } catch (e) {
    if (!silent && !isStale()) {
      ARENA_STATE.error = '网络波动，暂未连上博弈台';
      if (!ARENA_STATE.data) renderArena();
    }
  }
}
function arenaSelectPool(bid) {
  ARENA_STATE.selectedBucket = String(bid || '');
  ARENA_STATE.needConfirm = '';
  ARENA_STATE.clampNote = false;
  arenaResetSimProb();
  const pool = arenaPickActivePool(ARENA_STATE.data);
  const my = (ARENA_STATE.data && ARENA_STATE.data.my_state) || {};
  arenaSyncSimQuota(pool, my, true);
  renderArena();
}
function arenaOnSimInput(val) {
  const d = ARENA_STATE.data;
  const pool = arenaPickActivePool(d);
  if (!pool) return;
  const bnd = arenaPoolBounds(pool, (d && d.my_state) || {});
  if (!bnd.claimable) {
    ARENA_STATE.simQuota = null;
    arenaResetSimProb();
    return;
  }
  const q = Math.max(bnd.minQ, Math.min(bnd.maxQ, Math.round(arenaNum(val, bnd.minQ))));
  ARENA_STATE.simQuota = q;
  /* 按住期间发生的下调提示保留到松手 */
  if (!ARENA_STATE.dragging) ARENA_STATE.clampNote = false;
  arenaResetSimProb();
  const simSeq = ++ARENA_STATE.simSeq;
  const session = STATE.sessionSeq;
  const isStale = () => simSeq !== ARENA_STATE.simSeq || STATE.sessionSeq !== session
    || STATE.view !== 'portal' || STATE.activePage !== 'arena';
  arenaUpdateSimReadout();
  const bid = arenaBucketId(pool);
  ARENA_STATE.simTimer = setTimeout(async () => {
    if (isStale()) return;
    ARENA_STATE.simTimer = null;
    try {
      const r = await fetch(`/api/portal/lottery/arena?sim_bucket=${encodeURIComponent(bid)}&sim_quota=${encodeURIComponent(q)}`, { cache: 'no-store' });
      if (isStale()) return;
      const j = await r.json().catch(() => null);
      if (isStale()) return;
      if (r.status === 503 && j?.error === 'site_maintenance') { enterMaintenanceGate(j); return; }
      if (!r.ok) return;
      const sp = j && (j.sim_win_prob_pct ?? (j.simulation && j.simulation.win_prob_pct));
      if (sp != null && ARENA_STATE.simQuota === q && ARENA_STATE.selectedBucket === bid) {
        ARENA_STATE.simServerProb = arenaNormProb(sp);
        arenaUpdateSimReadout();
      }
    } catch {}
  }, 450);
}
function arenaUpdateSimReadout() {
  const el = document.querySelector('#arenaRoot [data-arena-sim="readout"]');
  const qEl = document.querySelector('#arenaRoot [data-arena-sim="quota"]');
  const d = ARENA_STATE.data;
  if (!el || !d) return;
  const my = d.my_state || {};
  const myBid = String(my.bucket_id || my.bucket || '');
  const simPool = arenaPickActivePool(d);
  if (!simPool) return;
  const bnd = arenaPoolBounds(simPool, my);
  if (!bnd.claimable || ARENA_STATE.simQuota == null) {
    let msg = '该池当前暂不可申领';
    const rLabel = simPool.next_reset_bjt_label || '16:00';
    if (bnd.snap) msg = ARENA_SNAP[bnd.snap].title;
    else if (bnd.isExhausted) msg = `今日物理额度已耗尽（${rLabel} 刷新）`;
    else if (bnd.isCooldown) msg = '当前号池临时冷却中（请稍后重试）';
    else if (bnd.isUnknown) msg = '上游状态同步中';
    else if (bnd.isHeadroom) msg = '本锅余量不足停发（已持票可继续短请求）';
    else if (bnd.isPoolLow) msg = '本锅余量低于起申线';
    else if (arenaHoldState(d).blocked) msg = LOT_HOLD_BLOCK_TEXT;
    else if (!bnd.canApply) msg = '当前暂不可申报该模型';
    el.textContent = msg;
    if (qEl) qEl.textContent = '--';
    return;
  }
  const q = Math.max(1, Math.round(arenaNum(ARENA_STATE.simQuota, simPool.min_claim || 1)));
  if (qEl) qEl.textContent = `${q} 次`;
  const est = ARENA_STATE.simServerProb != null
    ? ARENA_STATE.simServerProb
    : arenaSimWinProb(simPool, arenaMyBaseMult(d), q, arenaNum(d.alpha, 1.2), 250);
  if (my.applied && my.win_prob_pct != null && arenaBucketId(simPool) === myBid) {
    const cur = arenaNormProb(my.win_prob_pct);
    const diff = Math.round((est - cur) * 10) / 10;
    const cls = diff > 0.1 ? 'up' : (diff < -0.1 ? 'down' : '');
    const sign = diff > 0 ? '+' : '';
    el.innerHTML = `试算改申 <b>${q}</b> 次 → 试算概率 <b>${est.toFixed(1)}%</b> ${cls ? `<span class="arena-delta ${cls}">${sign}${diff.toFixed(1)}%</span>` : ''}`;
  } else {
    el.innerHTML = `${my.applied ? '试算转投' : '试算申领'} <b>${q}</b> 次 → 试算概率 <b>${est.toFixed(1)}%</b>`;
  }
}
function arenaConfirmText() { return ARENA_STATE.needConfirm === 'pool' ? LOT_POOL_LOST_TEXT : LOT_WINDOW_CHANGED_TEXT; }
/* 后端判定锅次已变：写回最新快照并提示，绝不自动重投 */
async function arenaHandleWindowChanged(j) {
  window.bumpLotStateEpoch();
  if (j.lottery) renderLotterySnapshot(j.lottery);
  showToast(j.message || LOT_WINDOW_CHANGED_TEXT);
  await loadArenaData(false);
  if (ARENA_STATE.needConfirm === 'window') ARENA_STATE.needConfirm = 'acked';
}
/* 写操作成功后收起换锅提示。请求期间轮询新标记的 'window' / 'pool' 属于新草稿，必须保留 */
function arenaSettleConfirm(submitWinKey, expected, lot) {
  if (ARENA_STATE.needConfirm === 'window' || ARENA_STATE.needConfirm === 'pool') return false;
  if (ARENA_STATE.draftWindowKey !== submitWinKey || !arenaSameReturnedWindow(lot, expected)) return false;
  ARENA_STATE.needConfirm = '';
  return true;
}
async function arenaSubmitApply(bid, quota) {
  const maintBlocked = STATE.maintenanceClosed && !(STATE.lastUser && STATE.lastUser.is_admin);
  if (maintBlocked) return showToast('技术性闭站维护中，暂不可报名');
  if (ARENA_STATE.busy || !bid) return;
  const subD = ARENA_STATE.data;
  const subPool = arenaPoolsOf(subD).find(p => arenaBucketId(p) === String(bid));
  const subBnd = subPool ? arenaPoolBounds(subPool, (subD && subD.my_state) || {}) : null;
  if (!subBnd || !subBnd.claimable || quota == null) return showToast('该池当前暂不可申领');
  const expected = arenaExpectedWindow(subD);
  if (!expected) return arenaBlockUnknownWindow();
  /* 大厅快照可能先于博弈台得知换日，提交前再核对一次 */
  if (arenaSyncWindowKey(subD)) renderArena();
  /* 原选池消失后须重新选池；仅剩一个池、无从切换时，提示一次后视为已确认 */
  if (ARENA_STATE.needConfirm === 'pool') {
    if (arenaPoolsOf(subD).length <= 1) ARENA_STATE.needConfirm = '';
    return showToast(LOT_POOL_LOST_TEXT);
  }
  /* 换锅后的首次点击只提示确认，再次点击才真正提交 */
  if (ARENA_STATE.needConfirm === 'window') {
    ARENA_STATE.needConfirm = 'acked';
    return showToast(LOT_WINDOW_CHANGED_TEXT);
  }
  quota = Math.max(subBnd.minQ, Math.min(subBnd.maxQ, Math.round(arenaNum(quota, subBnd.minQ))));
  const submitWinKey = ARENA_STATE.draftWindowKey;
  const submitBid = String(bid);
  ARENA_STATE.busy = true;
  window.bumpLotStateEpoch();
  const session = STATE.sessionSeq;
  const isStale = () => STATE.sessionSeq !== session || STATE.view !== 'portal';
  try {
    const r = await fetch('/api/portal/lottery/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bucket_id: submitBid, requested_quota: Math.max(1, Math.round(arenaNum(quota, 1))), ...expected }),
    });
    const j = await r.json().catch(() => ({}));
    if (isStale()) return;
    if (r.status === 503 && j?.error === 'site_maintenance') { enterMaintenanceGate(j); return; }
    if (r.status === 401) { showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效'); return; }
    if (r.status === 409 && j.code === 'window_changed') { await arenaHandleWindowChanged(j); return; }
    if (!r.ok || j.ok === false) { showToast(j.message || j.detail || '操作失败'); return; }
    showToast(j.message || '已更新博弈投注');
    ARENA_STATE.simServerProb = null;
    if (ARENA_STATE.selectedBucket === submitBid && arenaSettleConfirm(submitWinKey, expected, j.lottery)) ARENA_STATE.clampNote = false;
    window.bumpLotStateEpoch();
    if (j.lottery) renderLotterySnapshot(j.lottery);
    await loadArenaData(false);
  } catch { if (!isStale()) showToast('网络错误，请重试'); }
  finally { if (STATE.sessionSeq === session) ARENA_STATE.busy = false; }
}
async function arenaCancelApply() {
  if (ARENA_STATE.busy) return;
  const expected = arenaExpectedWindow(ARENA_STATE.data);
  if (!expected) return arenaBlockUnknownWindow();
  if (arenaSyncWindowKey(ARENA_STATE.data)) {
    renderArena();
    return showToast(LOT_WINDOW_CHANGED_TEXT);
  }
  const submitWinKey = ARENA_STATE.draftWindowKey;
  if (!confirm('确认撤回本锅申请？撤回后可随时重选模型池。')) return;
  ARENA_STATE.busy = true;
  window.bumpLotStateEpoch();
  const session = STATE.sessionSeq;
  const isStale = () => STATE.sessionSeq !== session || STATE.view !== 'portal';
  try {
    const r = await fetch('/api/portal/lottery/cancel', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(expected),
    });
    const j = await r.json().catch(() => ({}));
    if (isStale()) return;
    if (r.status === 503 && j?.error === 'site_maintenance') { enterMaintenanceGate(j); return; }
    if (r.status === 401) { showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效'); return; }
    if (r.status === 409 && j.code === 'window_changed') { await arenaHandleWindowChanged(j); return; }
    if (!r.ok || j.ok === false) { showToast(j.message || j.detail || '撤回失败'); return; }
    showToast(j.message || '已撤回本锅申请');
    ARENA_STATE.lastProb = null;
    ARENA_STATE.lastDelta = 0;
    ARENA_STATE.pulseDir = '';
    ARENA_PROB_HIST.length = 0;
    arenaSettleConfirm(submitWinKey, expected, j.lottery);
    window.bumpLotStateEpoch();
    if (j.lottery) renderLotterySnapshot(j.lottery);
    await loadArenaData(false);
  } catch { if (!isStale()) showToast('网络错误，请重试'); }
  finally { if (STATE.sessionSeq === session) ARENA_STATE.busy = false; }
}
function arenaRenderPoolPills(d, selBid, myBid, applied) {
  const pools = arenaPoolsOf(d);
  if (pools.length <= 1) return '';
  const pills = pools.map(p => {
    const bid = arenaBucketId(p);
    const cls = bid === selBid ? 'btn-primary' : 'btn-ghost';
    const mine = applied && bid === myBid ? ' · 已入锅' : '';
    const bnd = arenaPoolBounds(p, d.my_state);
    let tag = '';
    if (bnd.snap) tag = ` · ${ARENA_SNAP[bnd.snap].badge}`;
    else if (bnd.isExhausted) tag = ' · 已耗尽';
    else if (bnd.isCooldown) tag = ' · 冷却中';
    return `<button type="button" class="btn ${cls} btn-sm" aria-pressed="${bid === selBid ? 'true' : 'false'}" data-arena-action="select" data-arena-bid="${escHtml(bid)}">${escHtml(arenaPoolLabel(p))}${escHtml(mine)}${tag}</button>`;
  }).join('');
  return `<div class="arena-pool-pills" role="group" aria-label="切换模型池" style="display:flex;flex-wrap:wrap;gap:6px;margin:0 0 10px;">${pills}</div>`;
}
/* 开窗态主体；标题、实时角标与倒计时由常驻面板头承载 */
function arenaRenderHero(d) {
  const my = d.my_state || {};
  const myBid = String(my.bucket_id || my.bucket || '');
  const selPool = arenaPickActivePool(d);
  const selBid = selPool ? arenaBucketId(selPool) : '';
  const applied = Boolean(my.applied);
  const sameInPool = applied && selBid && selBid === myBid;
  if (!selPool) {
    return arenaEmptyHtml('暂无开放模型池', '请稍后刷新查看。');
  }
  const earlyNote = arenaHoldState(d).early ? `<div class="lot-early-note">${lotEarlyNoteHtml(my.expires_at)}</div>` : '';
  const pills = earlyNote + arenaRenderPoolPills(d, selBid, myBid, applied);
  const bnd = arenaSyncSimQuota(selPool, my, false);
  const claimable = bnd.claimable;
  const minQ = bnd.minQ;
  const maxQ = bnd.maxQ;
  const curQ = claimable ? Math.max(minQ, Math.min(maxQ, Math.round(arenaNum(ARENA_STATE.simQuota, minQ)))) : minQ;
  const dis = claimable ? '' : ' disabled';
  let primaryLbl = '入锅参战';
  if (applied) primaryLbl = sameInPool ? '确认改额' : '转投该池';
  const cancelBtn = applied ? `<button type="button" class="btn btn-ghost btn-sm" data-arena-action="cancel">撤单换池</button>` : '';
  let disHint = '该池当前无可申领额度，暂不可申领';
  let disBtnLbl = '暂不可申领';
  if (!claimable) {
    const rLabel = selPool.next_reset_bjt_label || '16:00';
    if (bnd.snap) { disHint = ARENA_SNAP[bnd.snap].title; disBtnLbl = ARENA_SNAP[bnd.snap].badge; }
    else if (bnd.isExhausted) { disHint = `今日物理额度已耗尽（${rLabel} 刷新）`; disBtnLbl = '物理耗尽'; }
    else if (bnd.isCooldown) { disHint = '当前号池临时冷却中（请稍后重试）'; disBtnLbl = '临时冷却'; }
    else if (bnd.isUnknown) { disHint = '上游状态同步中'; disBtnLbl = '状态同步'; }
    else if (bnd.isHeadroom) { disHint = '本锅余量不足停发（已持票可继续短请求）'; disBtnLbl = '余量不足'; }
    else if (bnd.isPoolLow) { disHint = '本锅余量低于起申线'; disBtnLbl = '余量不足'; }
    else if (arenaHoldState(d).blocked) { disHint = LOT_HOLD_BLOCK_TEXT; disBtnLbl = '持票中'; }
    else if (!bnd.canApply) { disHint = '当前暂不可申报该模型'; disBtnLbl = '暂不可申'; }
  }
  const notes = [];
  if (ARENA_STATE.needConfirm) notes.push(arenaConfirmText());
  if (ARENA_STATE.clampNote && claimable) notes.push(LOT_CLAMP_TEXT);
  const noteHtml = notes.length ? `<div class="notice notice-warn" role="status"><span>${notes.join('<br>')}</span></div>` : '';
  const simKey = `${ARENA_STATE.simBoundsKey}|${applied ? 1 : 0}`;
  const simBox = `<div class="arena-sim-box">
        <div class="arena-sim-head">
          <b style="flex:1 1 100%;" title="${ARENA_PROB_HINT}">${ARENA_PROB_LABEL}</b>
          <span>选中 <b>${escHtml(arenaPoolLabel(selPool))}</b> · <span data-arena-sim="readout">拖动滑块试算不同额度概率</span></span>
          <span class="muted">当前试算 <b data-arena-sim="quota">${claimable ? `${curQ} 次` : '--'}</b></span>
        </div>
        <input type="range" class="arena-sim-range" data-sim-key="${escHtml(simKey)}" data-sim-bid="${escHtml(selBid)}" min="${minQ}" max="${maxQ}" step="1" value="${curQ}" aria-label="试算申领次数"${dis} />
        <div class="arena-sim-foot">
          <span class="muted" style="font-size:0.74rem;">${claimable ? `范围 ${minQ}–${maxQ} 次 · ${ARENA_PROB_HINT}` : escHtml(disHint)}</span>
          <div class="arena-sim-btns">
            <button type="button" class="btn btn-primary btn-sm" data-arena-action="apply" data-arena-bid="${escHtml(selBid)}"${dis}>${claimable ? primaryLbl : escHtml(disBtnLbl)}</button>
            ${cancelBtn}
          </div>
        </div>
      </div>`;
  if (!applied) {
    return `${pills}${simBox}${noteHtml}`;
  }
  const pools = arenaPoolsOf(d);
  const myPool = pools.find(p => arenaBucketId(p) === myBid) || {};
  const poolName = my.bucket_label || my.display_name || arenaPoolLabel(myPool);
  const curP = arenaNormProb(my.win_prob_pct);
  const mult = arenaMyBaseMult(d);
  const titleTxt = my.title_label || my.luck_title || my.title || '';
  const pulseCls = ARENA_STATE.pulseDir === 'up' ? ' pulse-up' : (ARENA_STATE.pulseDir === 'down' ? ' pulse-down' : '');
  const deltaHtml = Math.abs(ARENA_STATE.lastDelta) >= 0.1
    ? `<span class="arena-delta ${ARENA_STATE.lastDelta > 0 ? 'up' : 'down'}">${ARENA_STATE.lastDelta > 0 ? '▲ +' : '▼ '}${ARENA_STATE.lastDelta.toFixed(1)}%</span>`
    : '';
  return `${pills}
      <div class="arena-hero">
        <div class="arena-prob-box">
          <div class="arena-meta">
            <b>${escHtml(poolName)}</b>
            ${arenaTitlePill(titleTxt)}
          </div>
          <span class="arena-meta" title="${ARENA_PROB_HINT}">${ARENA_PROB_LABEL}</span>
          <div class="arena-prob-row">
            <span class="arena-prob-big${pulseCls}">${curP.toFixed(1)}%</span>
            ${deltaHtml}
          </div>
          <div class="arena-kv">
            <span>申领 <b>${arenaNum(my.requested_quota, 0)}</b> 次</span>
            <span>权重 <b>${arenaNum(my.weight, 0).toFixed(3)}</b></span>
            <span>保底倍率 <b>×${mult.toFixed(2)}</b></span>
          </div>
        </div>
        <div class="arena-ecg-wrap">
          <div class="arena-ecg-top"><span title="${ARENA_PROB_HINT}">${ARENA_PROB_LABEL}</span><span>${ARENA_PROB_HIST.length}/24 点</span></div>
          ${arenaEcgSvg(ARENA_PROB_HIST)}
        </div>
      </div>
      ${simBox}${noteHtml}`;
}
function arenaPeerCardHtml(r) {
  const rawName = String((r && (r.display_name || r.global_name || r.username)) || '成员');
  const name = /^\d{15,22}$/.test(rawName) ? '成员' : (typeof portalScrubText === 'function' ? portalScrubText(rawName) : rawName);
  const pct = arenaNormProb(r && r.win_probability);
  const q = arenaNum(r && r.requested_quota, 0);
  return `<div class="arena-peer">
    ${arenaAvatarHtml({ display_name: name, avatar_url: r && r.avatar_url })}
    <span class="arena-peer-name" title="${escHtml(name)}">${escHtml(name)}</span>
    <span class="arena-peer-sub">申 ${escHtml(String(q))} 次</span>
    <span class="arena-peer-pct">${escHtml(pct.toFixed(1))}%</span>
  </div>`;
}
/* 对手只取后端按本人实际报名池给出的 peer_band，试算切池不影响此处 */
function arenaRenderPeers(d) {
  const pb = d && d.peer_band;
  let body = '';
  let meta = '';
  const snap = arenaClosedSnap(d);
  if (!pb || !pb.active) {
    body = snap ? `<div class="arena-peer-note">${ARENA_SNAP[snap].title}</div>` : ARENA_PEER_HINT;
  } else {
    const total = Math.max(0, Math.round(arenaNum(pb.total_in_band, 0)));
    const myP = pb.my_win_probability != null ? arenaNormProb(pb.my_win_probability) : null;
    meta = myP != null ? `<span class="muted" title="${ARENA_PROB_HINT}">我的试算概率 <b>${escHtml(myP.toFixed(1))}%</b></span>` : '';
    if (pb.hidden_by_crowd === true) {
      body = `<div class="arena-peer-note strong">同池胜率 ±10% 内共 <b>${escHtml(String(total))}</b> 位相近对手，超过 25 人已自动隐藏名单</div>`;
    } else {
      const rivals = Array.isArray(pb.rivals) ? pb.rivals : [];
      body = rivals.length
        ? `<div class="arena-peer-grid">${rivals.map(arenaPeerCardHtml).join('')}</div>`
        : `<div class="arena-peer-note">当前暂无胜率差距 ±10% 内的同池对手</div>`;
    }
  }
  return { body, meta };
}
function arenaEmptyHtml(title, sub) {
  return `<div class="empty-state">${ARENA_EMPTY_CAT}<div class="empty-title">${escHtml(title)}</div><div class="empty-sub">${escHtml(sub)}</div></div>`;
}
let ARENA_EVENTS_BOUND = false;
function arenaBindEvents() {
  if (ARENA_EVENTS_BOUND) return;
  ARENA_EVENTS_BOUND = true;
  document.addEventListener('click', ev => {
    const t = ev.target;
    const btn = t && t.closest ? t.closest('#arenaRoot [data-arena-action]') : null;
    if (!btn || btn.disabled) return;
    const act = btn.dataset.arenaAction;
    const bid = btn.dataset.arenaBid || '';
    if (act === 'select') arenaSelectPool(bid);
    else if (act === 'apply') arenaSubmitApply(bid, ARENA_STATE.simQuota);
    else if (act === 'cancel') arenaCancelApply();
  });
  const root = document.getElementById('arenaRoot');
  if (!root) return;
  const isRange = t => Boolean(t && t.matches && t.matches('.arena-sim-range'));
  root.addEventListener('input', ev => { if (isRange(ev.target)) arenaOnSimInput(ev.target.value); });
  root.addEventListener('pointerdown', ev => {
    if (!isRange(ev.target)) return;
    ARENA_STATE.dragging = true;
    ARENA_STATE.clampNote = false;
  });
  /* 松手位置可能在舞台之外，故在 window 上收尾，并补做拖动期间推迟的重建 */
  ['pointerup', 'pointercancel'].forEach(type => window.addEventListener(type, () => {
    if (!ARENA_STATE.dragging) return;
    ARENA_STATE.dragging = false;
    if (!ARENA_STATE.renderPending) return;
    setTimeout(() => { if (ARENA_STATE.renderPending && !ARENA_STATE.dragging) renderArena(); }, 0);
  }, true));
}
function arenaPutHtml(id, html) {
  const el = document.getElementById(id);
  if (!el || (ARENA_DOM[id] === html && (el.firstChild || !html))) return;
  ARENA_DOM[id] = html;
  el.innerHTML = html;
}
function arenaFlow(html) { return `<div class="zy-panel-flow">${html}</div>`; }
/* 写入试算台主体；同一取值范围内保留滑块节点，仅更新其余内容 */
function arenaPutConsole(html) {
  const body = document.getElementById('arenaConsoleBody');
  if (!body) return;
  const live = body.querySelector('.arena-sim-range');
  const focused = Boolean(live) && document.activeElement === live;
  const next = live ? htmlToFragment(html) : null;
  const nextRange = next ? next.querySelector('.arena-sim-range') : null;
  if (live) {
    const sameKey = Boolean(nextRange) && live.dataset.simKey === nextRange.dataset.simKey;
    const samePool = Boolean(nextRange) && live.dataset.simBid === nextRange.dataset.simBid && !live.disabled && !nextRange.disabled;
    if (sameKey || ((ARENA_STATE.dragging || focused) && samePool)) {
      delete ARENA_DOM.arenaConsoleBody;
      if (patchAroundNode(body, next, live, nextRange)) {
        syncRangeNode(live, nextRange, nextRange.getAttribute('value'));
        live.dataset.simKey = nextRange.dataset.simKey;
        return;
      }
    } else if (ARENA_STATE.dragging) {
      /* 按住期间关窗或换池：推迟到松手后重建 */
      ARENA_STATE.renderPending = true;
      return;
    }
  }
  arenaPutHtml('arenaConsoleBody', html);
  if (focused) {
    const fresh = body.querySelector('.arena-sim-range');
    if (fresh && !fresh.disabled) fresh.focus({ preventScroll: true });
  }
}
/* 各态（加载 / 错误 / 休锅 / 快照同步 / 流局 / 开窗未报名 / 已报名）都只写入两张常驻面板的内容区，不触碰面板外壳 */
function renderArena() {
  arenaBindEvents();
  const root = document.getElementById('arenaRoot');
  if (!root) return;
  const scrollers = Array.from(root.querySelectorAll('.zy-panel-body')).map(el => [el, el.scrollTop]);
  const d = ARENA_STATE.data;
  const open = Boolean(d && d.window_open);
  const snap = ARENA_SNAP[arenaClosedSnap(d)] || null;
  ARENA_STATE.renderPending = false;

  let meta = '<span class="tnum" data-arena-cd></span>';
  if (open) meta = `<span class="arena-live-dot">2.5s 实时</span>${meta}`;
  else if (d) meta = `<span class="arena-live-dot closed">${snap ? snap.badge : '休锅期'}</span>${meta}`;
  arenaPutHtml('arenaHeadMeta', meta);
  const cdEl = root.querySelector('#arenaHeadMeta [data-arena-cd]');
  if (cdEl) {
    const cdSec = ARENA_STATE.lastCloseAt > 0 ? Math.max(0, (ARENA_STATE.lastCloseAt - Date.now()) / 1000) : arenaRemainSec(d);
    cdEl.textContent = !open ? '' : (cdSec > 0 ? `距关窗 ${arenaFmtCd(cdSec)}` : '开窗进行中');
  }

  let main;
  if (!d) main = arenaEmptyHtml(ARENA_STATE.error || '正在同步博弈台...', ARENA_STATE.error ? '请稍后重试。' : '连接实时胜率引擎中。');
  else if (open) main = arenaRenderHero(d);
  else if (snap) main = arenaEmptyHtml(snap.title, snap.sub);
  else main = arenaEmptyHtml('当前休锅中', '下一锅开窗后可入锅并实时追踪胜率（北京时间）。');
  arenaPutConsole(arenaFlow(main));
  if (open && !ARENA_STATE.renderPending) arenaUpdateSimReadout();

  const peers = arenaRenderPeers(d);
  arenaPutHtml('arenaPeersMeta', peers.meta);
  arenaPutHtml('arenaPeersBody', arenaFlow(peers.body));

  scrollers.forEach(([el, top]) => { if (el.scrollTop !== top) el.scrollTop = top; });
}
setInterval(() => {
  if (STATE.activePage !== 'arena' || ARENA_STATE.lastCloseAt <= 0 || !(ARENA_STATE.data && ARENA_STATE.data.window_open)) return;
  const el = document.querySelector('#arenaRoot [data-arena-cd]');
  if (!el) return;
  const left = Math.max(0, (ARENA_STATE.lastCloseAt - Date.now()) / 1000);
  el.textContent = left > 0 ? `距关窗 ${arenaFmtCd(left)}` : '正在结算开奖...';
}, 1000);
