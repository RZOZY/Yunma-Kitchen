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
  busy: false,
  lastProb: null,
  lastDelta: 0,
  pulseDir: '',
  lastCloseAt: 0,
};
const ARENA_PROB_HIST = [];
const ARENA_EMPTY_CAT = `<div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div>`;
const ARENA_ICO = {
  pulse: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12h4l3-7 4 14 3-7h4"/></svg>',
  users: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
};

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
  return `<span class="arena-ava" aria-hidden="true"><span class="arena-ava-ini">${iniChar}</span>${url ? `<img src="${escHtml(url)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()" />` : ''}</span>`;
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
function arenaSimWinProb(pool, myBaseWeight, newQuota, alpha = 1.2, runs = 250) {
  const cap = arenaNum(pool && (pool.window_pool_available ?? pool.pool_available ?? pool.available_quota ?? pool.capacity), 0);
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
  return `<svg class="arena-ecg-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="实时中签率波形">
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
  if (!pools.length) return null;
  const my = (d && d.my_state) || {};
  const myBid = String(my.bucket_id || my.bucket || '');
  if (ARENA_STATE.selectedBucket) {
    const found = pools.find(p => arenaBucketId(p) === ARENA_STATE.selectedBucket);
    if (found) return found;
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
  const claimable = Boolean(pool) && canApply && !(rawMax <= 0 || rawMax < minQ || isExhausted || isCooldown || isUnknown || isHeadroom || isPoolLow);
  return { minQ, maxQ: claimable ? Math.max(minQ, Math.floor(rawMax)) : minQ, claimable, sameInPool, isExhausted, isCooldown, isUnknown, isHeadroom, isPoolLow, canApply };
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
  const boundsKey = `${arenaBucketId(pool)}:${b.minQ}:${b.maxQ}:${b.claimable ? 1 : 0}`;
  const boundsChanged = Boolean(ARENA_STATE.simBoundsKey && ARENA_STATE.simBoundsKey !== boundsKey);
  ARENA_STATE.simBoundsKey = boundsKey;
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
  loadArenaData(false);
  arenaSchedulePoll(Boolean(ARENA_STATE.data && ARENA_STATE.data.window_open));
};
window.leaveArenaPage = function () {
  /* 作废在途的博弈数据与试算响应 */
  ARENA_STATE.seq++;
  ARENA_STATE.simSeq++;
  if (ARENA_STATE.timer) { clearInterval(ARENA_STATE.timer); ARENA_STATE.timer = null; }
  if (ARENA_STATE.simTimer) { clearTimeout(ARENA_STATE.simTimer); ARENA_STATE.simTimer = null; }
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
    if (!r.ok) {
      ARENA_STATE.error = r.status === 404 ? '博弈接口尚未就绪，稍后再来看看' : `博弈数据暂时不可用 (${r.status})`;
      if (!ARENA_STATE.data) renderArena();
      return;
    }
    const d = await r.json();
    if (isStale()) return;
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
      if (!r.ok) return;
      const j = await r.json();
      if (isStale()) return;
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
    if (bnd.isExhausted) msg = `今日物理额度已耗尽（${rLabel} 刷新）`;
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
    el.innerHTML = `试算改申 <b>${q}</b> 次 → 预计胜率 <b>${est.toFixed(1)}%</b> ${cls ? `<span class="arena-delta ${cls}">${sign}${diff.toFixed(1)}%</span>` : ''}`;
  } else {
    el.innerHTML = `${my.applied ? '试算转投' : '试算申领'} <b>${q}</b> 次 → 预计胜率 <b>${est.toFixed(1)}%</b>`;
  }
}
async function arenaSubmitApply(bid, quota) {
  const maintBlocked = STATE.maintenanceClosed && !(STATE.lastUser && STATE.lastUser.is_admin);
  if (maintBlocked) return showToast('技术性闭站维护中，暂不可报名');
  if (ARENA_STATE.busy || !bid) return;
  const subD = ARENA_STATE.data;
  const subPool = arenaPoolsOf(subD).find(p => arenaBucketId(p) === String(bid));
  const subBnd = subPool ? arenaPoolBounds(subPool, (subD && subD.my_state) || {}) : null;
  if (!subBnd || !subBnd.claimable || quota == null) return showToast('该池当前暂不可申领');
  quota = Math.max(subBnd.minQ, Math.min(subBnd.maxQ, Math.round(arenaNum(quota, subBnd.minQ))));
  ARENA_STATE.busy = true;
  const session = STATE.sessionSeq;
  const isStale = () => STATE.sessionSeq !== session || STATE.view !== 'portal';
  try {
    const r = await fetch('/api/portal/lottery/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bucket_id: String(bid), requested_quota: Math.max(1, Math.round(arenaNum(quota, 1))) }),
    });
    const j = await r.json().catch(() => ({}));
    if (isStale()) return;
    if (r.status === 401) { showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效'); return; }
    if (!r.ok || j.ok === false) { showToast(j.message || j.detail || '操作失败'); return; }
    showToast(j.message || '已更新博弈投注');
    ARENA_STATE.selectedBucket = String(bid);
    ARENA_STATE.simServerProb = null;
    if (j.lottery) renderLotteryHall(j.lottery);
    await loadArenaData(false);
  } catch { if (!isStale()) showToast('网络错误，请重试'); }
  finally { ARENA_STATE.busy = false; }
}
async function arenaCancelApply() {
  if (ARENA_STATE.busy) return;
  if (!confirm('确认撤回本锅申请？撤回后可随时重选模型池。')) return;
  ARENA_STATE.busy = true;
  const session = STATE.sessionSeq;
  const isStale = () => STATE.sessionSeq !== session || STATE.view !== 'portal';
  try {
    const r = await fetch('/api/portal/lottery/cancel', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (isStale()) return;
    if (!r.ok || j.ok === false) { showToast(j.message || j.detail || '撤回失败'); return; }
    showToast(j.message || '已撤回本锅申请');
    ARENA_STATE.lastProb = null;
    ARENA_STATE.pulseDir = '';
    ARENA_PROB_HIST.length = 0;
    if (j.lottery) renderLotteryHall(j.lottery);
    await loadArenaData(false);
  } catch { if (!isStale()) showToast('网络错误，请重试'); }
  finally { ARENA_STATE.busy = false; }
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
    if (bnd.isExhausted) tag = ' · 已耗尽';
    else if (bnd.isCooldown) tag = ' · 冷却中';
    return `<button type="button" class="btn ${cls} btn-sm" aria-pressed="${bid === selBid ? 'true' : 'false'}" data-arena-action="select" data-arena-bid="${escHtml(bid)}">${escHtml(arenaPoolLabel(p))}${escHtml(mine)}${tag}</button>`;
  }).join('');
  return `<div class="arena-pool-pills" role="group" aria-label="切换模型池" style="display:flex;flex-wrap:wrap;gap:6px;margin:0 0 10px;">${pills}</div>`;
}
function arenaRenderHero(d) {
  const my = d.my_state || {};
  const myBid = String(my.bucket_id || my.bucket || '');
  const cdSec = ARENA_STATE.lastCloseAt > 0 ? Math.max(0, (ARENA_STATE.lastCloseAt - Date.now()) / 1000) : arenaRemainSec(d);
  const cdTxt = cdSec > 0 ? `距关窗 ${arenaFmtCd(cdSec)}` : '开窗进行中';
  const selPool = arenaPickActivePool(d);
  const selBid = selPool ? arenaBucketId(selPool) : '';
  const applied = Boolean(my.applied);
  const sameInPool = applied && selBid && selBid === myBid;
  const head = `<div class="arena-head">
      <h3 class="arena-title">${ARENA_ICO.pulse}${applied ? '实时胜率心电仪' : '开窗博弈中'}</h3>
      <div class="arena-meta">
        <span class="arena-live-dot">2.5s 实时</span>
        <span data-arena-cd class="tnum">${escHtml(cdTxt)}</span>
      </div>
    </div>`;
  if (!selPool) {
    return `<div class="arena-card">${head}<div class="empty-state">${ARENA_EMPTY_CAT}<div class="empty-title">暂无开放模型池</div><div class="empty-sub">请稍后刷新查看。</div></div></div>`;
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
    if (bnd.isExhausted) { disHint = `今日物理额度已耗尽（${rLabel} 刷新）`; disBtnLbl = '物理耗尽'; }
    else if (bnd.isCooldown) { disHint = '当前号池临时冷却中（请稍后重试）'; disBtnLbl = '临时冷却'; }
    else if (bnd.isUnknown) { disHint = '上游状态同步中'; disBtnLbl = '状态同步'; }
    else if (bnd.isHeadroom) { disHint = '本锅余量不足停发（已持票可继续短请求）'; disBtnLbl = '余量不足'; }
    else if (bnd.isPoolLow) { disHint = '本锅余量低于起申线'; disBtnLbl = '余量不足'; }
    else if (arenaHoldState(d).blocked) { disHint = LOT_HOLD_BLOCK_TEXT; disBtnLbl = '持票中'; }
    else if (!bnd.canApply) { disHint = '当前暂不可申报该模型'; disBtnLbl = '暂不可申'; }
  }
  const simBox = `<div class="arena-sim-box">
        <div class="arena-sim-head">
          <span>选中 <b>${escHtml(arenaPoolLabel(selPool))}</b> · <span data-arena-sim="readout">拖动滑块试算不同额度胜率</span></span>
          <span class="muted">当前试算 <b data-arena-sim="quota">${claimable ? `${curQ} 次` : '--'}</b></span>
        </div>
        <input type="range" class="arena-sim-range" min="${minQ}" max="${maxQ}" step="1" value="${curQ}" oninput="arenaOnSimInput(this.value)" aria-label="试算申领次数"${dis} />
        <div class="arena-sim-foot">
          <span class="muted" style="font-size:0.74rem;">${claimable ? `范围 ${minQ}–${maxQ} 次 · 滑动试算 · 自动同步服务端精确概率` : escHtml(disHint)}</span>
          <div class="arena-sim-btns">
            <button type="button" class="btn btn-primary btn-sm" data-arena-action="apply" data-arena-bid="${escHtml(selBid)}"${dis}>${claimable ? primaryLbl : escHtml(disBtnLbl)}</button>
            ${cancelBtn}
          </div>
        </div>
      </div>`;
  if (!applied) {
    return `<div class="arena-card">${head}${pills}${simBox}</div>`;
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
  return `<div class="arena-card">
      ${head}
      ${pills}
      <div class="arena-hero">
        <div class="arena-prob-box">
          <div class="arena-meta">
            <b>${escHtml(poolName)}</b>
            ${arenaTitlePill(titleTxt)}
          </div>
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
          <div class="arena-ecg-top"><span>会话胜率轨迹</span><span>${ARENA_PROB_HIST.length}/24 点</span></div>
          ${arenaEcgSvg(ARENA_PROB_HIST)}
        </div>
      </div>
      ${simBox}
    </div>`;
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
function arenaRenderPeers(d) {
  const pb = d && d.peer_band;
  let body = '';
  let meta = '';
  if (!pb || !pb.active) {
    body = `<div class="arena-peer-note">入锅报名后将为你匹配同池胜率 ±10% 内的相近对手</div>`;
  } else {
    const total = Math.max(0, Math.round(arenaNum(pb.total_in_band, 0)));
    const myP = pb.my_win_probability != null ? arenaNormProb(pb.my_win_probability) : null;
    meta = myP != null ? `<span class="muted">我的胜率 <b>${escHtml(myP.toFixed(1))}%</b></span>` : '';
    if (pb.hidden_by_crowd === true) {
      body = `<div class="arena-peer-note strong">同池胜率 ±10% 内共 <b>${escHtml(String(total))}</b> 位相近对手，超过 25 人已自动隐藏名单</div>`;
    } else {
      const rivals = Array.isArray(pb.rivals) ? pb.rivals : [];
      body = rivals.length
        ? `<div class="arena-peer-grid">${rivals.map(arenaPeerCardHtml).join('')}</div>`
        : `<div class="arena-peer-note">当前暂无胜率差距 ±10% 内的同池对手</div>`;
    }
  }
  return `<div class="arena-card">
    <div class="arena-head">
      <h3 class="arena-title">${ARENA_ICO.users}同池 ±10% 相近对手</h3>
      <div class="arena-meta">${meta}</div>
    </div>
    ${body}
  </div>`;
}
function arenaRenderClosed() {
  return `<div class="arena-card">
    <div class="arena-head">
      <h3 class="arena-title">${ARENA_ICO.pulse}博弈台</h3>
      <div class="arena-meta"><span class="arena-live-dot closed">休锅期</span></div>
    </div>
    <div class="empty-state">${ARENA_EMPTY_CAT}<div class="empty-title">当前休锅中</div><div class="empty-sub">下一锅开窗后可入锅并实时追踪胜率（北京时间）。</div></div>
  </div>`;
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
}
function renderArena() {
  arenaBindEvents();
  const root = document.getElementById('arenaRoot');
  if (!root) return;
  const d = ARENA_STATE.data;
  if (!d) {
    root.innerHTML = `<div class="arena-card"><div class="empty-state">${ARENA_EMPTY_CAT}<div class="empty-title">${escHtml(ARENA_STATE.error || '正在同步博弈台...')}</div><div class="empty-sub">${ARENA_STATE.error ? '请稍后重试。' : '连接实时胜率引擎中。'}</div></div></div>`;
    return;
  }
  if (d.window_open) {
    root.innerHTML = `<div class="arena-stack">${arenaRenderHero(d)}${arenaRenderPeers(d)}</div>`;
    arenaUpdateSimReadout();
  } else {
    root.innerHTML = `<div class="arena-stack">${arenaRenderClosed()}</div>`;
  }
}
setInterval(() => {
  if (STATE.activePage !== 'arena' || ARENA_STATE.lastCloseAt <= 0) return;
  const el = document.querySelector('#arenaRoot [data-arena-cd]');
  if (!el) return;
  const left = Math.max(0, (ARENA_STATE.lastCloseAt - Date.now()) / 1000);
  el.textContent = left > 0 ? `距关窗 ${arenaFmtCd(left)}` : '正在结算开奖...';
}, 1000);
