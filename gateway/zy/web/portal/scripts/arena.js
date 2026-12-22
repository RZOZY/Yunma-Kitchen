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
  feed: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 11a9 9 0 0 1 9 9"/><path d="M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1"/></svg>',
  award: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="8" r="5"/><path d="M8.5 13 7 21l5-2.5L17 21l-1.5-8"/></svg>',
  crown: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 18 2 7l5.5 4L12 5l4.5 6L22 7l-1 11z"/></svg>',
  cloud: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M17.5 19H7a4 4 0 0 1-.5-7.97A5.5 5.5 0 0 1 17 9a4 4 0 0 1 .5 10z"/></svg>',
};

function arenaNum(v, fb = 0) {
  const n = Number(v);
  return Number.isFinite(n) ? n : fb;
}
function arenaFmtTime(ts) {
  if (!ts) return '--:--:--';
  const d = bjtToDate(ts);
  if (isNaN(d.getTime())) return '--:--:--';
  const p = bjtParts(d);
  return p.hour ? `${p.hour}:${p.minute}:${p.second || '00'}` : '--:--:--';
}
function arenaFmtCd(sec) {
  sec = Math.max(0, Math.floor(arenaNum(sec, 0)));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const p2 = x => String(x).padStart(2, '0');
  return h > 0 ? `${p2(h)}:${p2(m)}:${p2(s)}` : `${p2(m)}:${p2(s)}`;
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
  const name = String((item && (item.display_name || item.username || item.name)) || '?');
  const url = String((item && (item.avatar_url || item.avatar)) || '').trim();
  if (url && (/^https?:\/\//i.test(url) || (url.startsWith('/') && !url.startsWith('//')))) {
    return `<img class="arena-ava" src="${escHtml(url)}" alt="" loading="lazy" referrerpolicy="no-referrer" />`;
  }
  return `<span class="arena-ava" aria-hidden="true">${escHtml(name.slice(0, 1).toUpperCase())}</span>`;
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
  const cap = arenaNum(pool && (pool.pool_available ?? pool.available_quota ?? pool.capacity), 0);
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
  if (!others.length) return 100;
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
  const m = arenaNum(my.user_weight_multiplier ?? my.pity_mult ?? my.streak_mult, 0);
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
function arenaSchedulePoll(open) {
  if (ARENA_STATE.timer) { clearInterval(ARENA_STATE.timer); ARENA_STATE.timer = null; }
  const ms = open ? 2500 : 12000;
  ARENA_STATE.timer = setInterval(() => {
    if (STATE.activePage !== 'arena') { window.leaveArenaPage(); return; }
    if (document.hidden) return;
    loadArenaData(true);
  }, ms);
}
window.enterArenaPage = function () {
  loadArenaData(false);
  arenaSchedulePoll(Boolean(ARENA_STATE.data && ARENA_STATE.data.window_open));
};
window.leaveArenaPage = function () {
  if (ARENA_STATE.timer) { clearInterval(ARENA_STATE.timer); ARENA_STATE.timer = null; }
  if (ARENA_STATE.simTimer) { clearTimeout(ARENA_STATE.simTimer); ARENA_STATE.simTimer = null; }
};
async function loadArenaData(silent = false) {
  const seq = ++ARENA_STATE.seq;
  try {
    const r = await fetch('/api/portal/lottery/arena', { cache: 'no-store' });
    if (seq !== ARENA_STATE.seq) return;
    if (r.status === 401) {
      const j = await r.json().catch(() => ({}));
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
    if (seq !== ARENA_STATE.seq) return;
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
    const secClose = arenaNum(my.seconds_until_close ?? d.seconds_until_close, 0);
    ARENA_STATE.lastCloseAt = secClose > 0 ? Date.now() + secClose * 1000 : (d.close_at ? bjtToDate(d.close_at).getTime() : 0);
    const activePool = arenaPickActivePool(d);
    if (activePool && ARENA_STATE.simQuota == null) {
      const minQ = Math.max(1, arenaNum(activePool.min_claim, 1));
      const maxQ = Math.max(minQ, arenaNum(activePool.effective_max_claim ?? activePool.max_claim, minQ));
      const baseQ = my.applied && arenaBucketId(activePool) === String(my.bucket_id || my.bucket || '')
        ? arenaNum(my.requested_quota, minQ) : minQ;
      ARENA_STATE.simQuota = Math.max(minQ, Math.min(maxQ, Math.round(baseQ)));
    }
    if (prevOpen !== Boolean(d.window_open) && STATE.activePage === 'arena') {
      arenaSchedulePoll(Boolean(d.window_open));
    }
    renderArena();
  } catch (e) {
    if (!silent) {
      ARENA_STATE.error = '网络波动，暂未连上博弈台';
      if (!ARENA_STATE.data) renderArena();
    }
  }
}
function arenaSelectPool(bid) {
  ARENA_STATE.selectedBucket = String(bid || '');
  ARENA_STATE.simServerProb = null;
  const pool = arenaPickActivePool(ARENA_STATE.data);
  if (pool) {
    const my = (ARENA_STATE.data && ARENA_STATE.data.my_state) || {};
    const minQ = Math.max(1, arenaNum(pool.min_claim, 1));
    const maxQ = Math.max(minQ, arenaNum(pool.effective_max_claim ?? pool.max_claim, minQ));
    const baseQ = my.applied && arenaBucketId(pool) === String(my.bucket_id || my.bucket || '')
      ? arenaNum(my.requested_quota, minQ) : minQ;
    ARENA_STATE.simQuota = Math.max(minQ, Math.min(maxQ, Math.round(baseQ)));
  }
  renderArena();
}
function arenaOnSimInput(val) {
  const q = Math.max(1, Math.round(arenaNum(val, 1)));
  ARENA_STATE.simQuota = q;
  ARENA_STATE.simServerProb = null;
  arenaUpdateSimReadout();
  if (ARENA_STATE.simTimer) clearTimeout(ARENA_STATE.simTimer);
  const d = ARENA_STATE.data;
  const pool = arenaPickActivePool(d);
  if (!pool) return;
  const bid = arenaBucketId(pool);
  ARENA_STATE.simTimer = setTimeout(async () => {
    try {
      const r = await fetch(`/api/portal/lottery/arena?sim_bucket=${encodeURIComponent(bid)}&sim_quota=${encodeURIComponent(q)}`, { cache: 'no-store' });
      if (!r.ok) return;
      const j = await r.json();
      const sp = j && (j.sim_win_prob_pct ?? (j.sim && j.sim.win_prob_pct));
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
  const pools = arenaPoolsOf(d);
  const simPool = my.applied ? (pools.find(p => arenaBucketId(p) === myBid) || arenaPickActivePool(d)) : arenaPickActivePool(d);
  if (!simPool) return;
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
    el.innerHTML = `试算申领 <b>${q}</b> 次 → 预计胜率 <b>${est.toFixed(1)}%</b>`;
  }
}
async function arenaSubmitApply(bid, quota) {
  if (STATE.maintenanceClosed) return showToast('技术性闭站维护中，暂不可报名');
  if (ARENA_STATE.busy || !bid) return;
  ARENA_STATE.busy = true;
  try {
    const r = await fetch('/api/portal/lottery/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bucket_id: String(bid), requested_quota: Math.max(1, Math.round(arenaNum(quota, 1))) }),
    });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401) { showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效'); return; }
    if (!r.ok || j.ok === false) { showToast(j.message || j.detail || '操作失败'); return; }
    showToast(j.message || '已更新博弈投注');
    ARENA_STATE.selectedBucket = String(bid);
    ARENA_STATE.simServerProb = null;
    if (j.lottery) renderLotteryHall(j.lottery);
    await loadArenaData(false);
  } catch { showToast('网络错误，请重试'); }
  finally { ARENA_STATE.busy = false; }
}
async function arenaCancelApply() {
  if (ARENA_STATE.busy) return;
  if (!confirm('确认撤回本锅申请？撤回后可随时重选模型池。')) return;
  ARENA_STATE.busy = true;
  try {
    const r = await fetch('/api/portal/lottery/cancel', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) { showToast(j.message || j.detail || '撤回失败'); return; }
    showToast(j.message || '已撤回本锅申请');
    ARENA_STATE.lastProb = null;
    ARENA_STATE.pulseDir = '';
    ARENA_PROB_HIST.length = 0;
    if (j.lottery) renderLotteryHall(j.lottery);
    await loadArenaData(false);
  } catch { showToast('网络错误，请重试'); }
  finally { ARENA_STATE.busy = false; }
}
function arenaRenderHero(d) {
  const my = d.my_state || {};
  const pools = arenaPoolsOf(d);
  const myBid = String(my.bucket_id || my.bucket || '');
  const cdSec = ARENA_STATE.lastCloseAt > 0 ? Math.max(0, (ARENA_STATE.lastCloseAt - Date.now()) / 1000) : arenaNum(my.seconds_until_close ?? d.seconds_until_close, 0);
  const cdTxt = cdSec > 0 ? `距关窗 ${arenaFmtCd(cdSec)}` : '开窗进行中';
  if (my.applied) {
    const myPool = pools.find(p => arenaBucketId(p) === myBid) || arenaPickActivePool(d) || {};
    const poolName = my.bucket_label || my.display_name || arenaPoolLabel(myPool);
    const minQ = Math.max(1, arenaNum(myPool.min_claim, 1));
    const maxQ = Math.max(minQ, arenaNum(myPool.effective_max_claim ?? myPool.max_claim, Math.max(minQ, arenaNum(my.requested_quota, minQ))));
    const curQ = Math.max(minQ, Math.min(maxQ, Math.round(arenaNum(ARENA_STATE.simQuota ?? my.requested_quota, minQ))));
    const curP = arenaNormProb(my.win_prob_pct);
    const mult = arenaMyBaseMult(d);
    const titleTxt = my.title_label || my.luck_title || my.title || '';
    const pulseCls = ARENA_STATE.pulseDir === 'up' ? ' pulse-up' : (ARENA_STATE.pulseDir === 'down' ? ' pulse-down' : '');
    const deltaHtml = Math.abs(ARENA_STATE.lastDelta) >= 0.1
      ? `<span class="arena-delta ${ARENA_STATE.lastDelta > 0 ? 'up' : 'down'}">${ARENA_STATE.lastDelta > 0 ? '▲ +' : '▼ '}${ARENA_STATE.lastDelta.toFixed(1)}%</span>`
      : '';
    return `<div class="arena-card">
      <div class="arena-head">
        <h3 class="arena-title">${ARENA_ICO.pulse}实时胜率心电仪</h3>
        <div class="arena-meta">
          <span class="arena-live-dot">2.5s 实时</span>
          <span data-arena-cd class="tnum">${escHtml(cdTxt)}</span>
        </div>
      </div>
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
      <div class="arena-sim-box">
        <div class="arena-sim-head">
          <span data-arena-sim="readout">拖动滑块试算不同额度胜率</span>
          <span class="muted">当前试算 <b data-arena-sim="quota">${curQ} 次</b></span>
        </div>
        <input type="range" class="arena-sim-range" min="${minQ}" max="${maxQ}" step="1" value="${curQ}" oninput="arenaOnSimInput(this.value)" aria-label="试算申领次数" />
        <div class="arena-sim-foot">
          <span class="muted" style="font-size:0.74rem;">范围 ${minQ}–${maxQ} 次 · 本地 250 次加权模拟</span>
          <div class="arena-sim-btns">
            <button type="button" class="btn btn-primary btn-sm" onclick="arenaSubmitApply('${escHtml(myBid)}', ARENA_STATE.simQuota)">确认改额</button>
            <button type="button" class="btn btn-ghost btn-sm" onclick="arenaCancelApply()">撤单换池</button>
          </div>
        </div>
      </div>
    </div>`;
  }
  const selPool = arenaPickActivePool(d);
  const minQ = selPool ? Math.max(1, arenaNum(selPool.min_claim, 1)) : 1;
  const maxQ = selPool ? Math.max(minQ, arenaNum(selPool.effective_max_claim ?? selPool.max_claim, minQ)) : 1;
  const curQ = Math.max(minQ, Math.min(maxQ, Math.round(arenaNum(ARENA_STATE.simQuota, minQ))));
  return `<div class="arena-card">
    <div class="arena-head">
      <h3 class="arena-title">${ARENA_ICO.pulse}开窗博弈中</h3>
      <div class="arena-meta">
        <span class="arena-live-dot">2.5s 实时</span>
        <span data-arena-cd class="tnum">${escHtml(cdTxt)}</span>
      </div>
    </div>
    ${selPool ? `<div class="arena-join-grid">
      <div class="arena-sim-head">
        <span>选中 <b>${escHtml(arenaPoolLabel(selPool))}</b> · <span data-arena-sim="readout">拖动滑块预估胜率</span></span>
        <span class="muted">申领 <b data-arena-sim="quota">${curQ} 次</b></span>
      </div>
      <input type="range" class="arena-sim-range" min="${minQ}" max="${maxQ}" step="1" value="${curQ}" oninput="arenaOnSimInput(this.value)" aria-label="快捷入锅次数" />
      <div class="arena-sim-foot">
        <span class="muted" style="font-size:0.75rem;">先入锅即可实时追踪中签率波形跳动</span>
        <button type="button" class="btn btn-primary btn-sm" onclick="arenaSubmitApply('${escHtml(arenaBucketId(selPool))}', ARENA_STATE.simQuota)">入锅参战</button>
      </div>
    </div>` : `<div class="empty-state">${ARENA_EMPTY_CAT}<div class="empty-title">暂无开放模型池</div><div class="empty-sub">请稍后刷新查看。</div></div>`}
  </div>`;
}
function arenaRenderPools(d) {
  const pools = arenaPoolsOf(d);
  const my = d.my_state || {};
  const myBid = String(my.bucket_id || my.bucket || '');
  const sel = arenaPickActivePool(d);
  const selBid = sel ? arenaBucketId(sel) : '';
  const cards = pools.map(p => {
    const bid = arenaBucketId(p);
    const avail = arenaNum(p.window_pool_available ?? p.pool_available, 0);
    const dailyTot = arenaNum(p.daily_pool_total, 0);
    const ratio = arenaNum(p.crowding_ratio ?? (avail > 0 ? arenaNum(p.total_requested, 0) / avail : 0), 0);
    const cCls = ratio < 1 ? 'safe' : (ratio <= 1.8 ? 'mid' : 'hot');
    const cLbl = ratio < 1 ? '稳中' : (ratio <= 1.8 ? '争夺' : '修罗场');
    const entryP = p.entry_prob_at_min_pct != null ? `${arenaNormProb(p.entry_prob_at_min_pct).toFixed(0)}%` : '--';
    return `<button type="button" class="arena-pool-btn${bid === selBid ? ' active' : ''}" onclick="arenaSelectPool('${escHtml(bid)}')">
      <div class="arena-pool-top">
        <span class="arena-pool-name">${escHtml(arenaPoolLabel(p))}</span>
        <span class="arena-crowd ${cCls}">${ratio.toFixed(1)}x ${cLbl}</span>
      </div>
      <div class="arena-pool-sub">
        <span>${arenaNum(p.total_requested, 0)} / ${avail}</span>
        <span>${dailyTot > 0 ? `总上限 ${dailyTot}` : `入场约 ${entryP}`}</span>
      </div>
    </button>`;
  }).join('');
  const entries = sel ? arenaPoolEntries(sel) : [];
  const switchBtn = (sel && selBid && selBid !== myBid && d.window_open)
    ? `<button type="button" class="btn btn-tonal btn-sm" onclick="arenaSubmitApply('${escHtml(selBid)}', ${Math.max(1, arenaNum(sel.min_claim, 1))})">一键转投此池</button>`
    : '';
  const roster = entries.length ? entries.map(e => {
    const pct = arenaNormProb(e.win_prob_pct);
    const name = String(e.display_name || e.username || e.name || '成员');
    const title = e.title_label || e.luck_title || e.title || e.badge || '';
    return `<div class="arena-p-row${e.is_me ? ' is-me' : ''}">
      <div class="arena-who">
        ${arenaAvatarHtml(e)}
        <div class="arena-name-col">
          <div class="arena-name-line">
            <span class="arena-name">${escHtml(name)}</span>
            ${e.is_me ? '<span class="arena-me-tag">我</span>' : ''}
            ${arenaTitlePill(title)}
          </div>
        </div>
      </div>
      <span class="arena-quota-txt">申 ${arenaNum(e.requested_quota ?? e.quota, 0)} 次</span>
      <div class="arena-bar-cell">
        <div class="arena-bar"><i style="width:${pct.toFixed(1)}%"></i></div>
        <span class="arena-pct">${pct.toFixed(1)}%</span>
      </div>
    </div>`;
  }).join('') : `<div class="empty-state">${ARENA_EMPTY_CAT}<div class="empty-title">暂无成员报名此池</div><div class="empty-sub">现在入锅就是头筹。</div></div>`;
  return `<div class="arena-card">
    <div class="arena-head">
      <h3 class="arena-title">${ARENA_ICO.users}各池修罗场 · 参赛名单</h3>
      <div class="arena-meta">${switchBtn}<span class="muted">共 ${entries.length} 人</span></div>
    </div>
    <div class="arena-pools">${cards}</div>
    <div class="arena-roster">${roster}</div>
  </div>`;
}
function arenaRenderFeed(d) {
  const feed = Array.isArray(d && d.live_feed) ? d.live_feed.slice(0, 15) : [];
  const rows = feed.length ? feed.map(f => {
    const ts = arenaFmtTime(f.ts || f.created_at || f.time);
    const name = String(f.display_name || f.username || f.name || '');
    const title = f.title_label || f.luck_title || f.title || '';
    const act = String(f.text || f.message || f.action || '');
    const bucket = f.bucket_label ? ` · ${escHtml(f.bucket_label)}` : '';
    return `<div class="arena-feed-row">
      <span class="arena-feed-ts">${escHtml(ts)}</span>
      ${arenaTitlePill(title)}
      ${name ? `<b>${escHtml(name)}</b>` : ''}
      <span>${escHtml(act)}${bucket}</span>
    </div>`;
  }).join('') : `<div class="muted" style="font-size:0.8rem;padding:8px 0;text-align:center;">暂无最新战报</div>`;
  return `<div class="arena-card">
    <div class="arena-head">
      <h3 class="arena-title">${ARENA_ICO.feed}实时战报</h3>
      <span class="muted" style="font-size:0.74rem;">北京时间</span>
    </div>
    <div class="arena-feed">${rows}</div>
  </div>`;
}
function arenaRenderSettlementAndBoards(d) {
  const st = (d && d.latest_settlement) || null;
  const stEntries = st && Array.isArray(st.entries || st.participants) ? (st.entries || st.participants) : [];
  const stTitle = st ? [st.window_label || st.label || '最近一锅', st.settled_at ? fmtBjtDateTime(st.settled_at) : (st.bjt_date || '')].filter(Boolean).join(' · ') : '';
  const stRows = stEntries.length ? stEntries.map(e => {
    const won = Boolean(e.won ?? e.is_winner);
    const prob = e.win_prob_pct != null ? arenaNormProb(e.win_prob_pct) : null;
    const rawTag = String(e.highlight_tag || e.tag || '').trim();
    const isEgg = Boolean(e.is_easter_egg) || rawTag.includes('彩蛋');
    const tag = rawTag || (isEgg ? '彩蛋' : (prob != null && won && prob < 35 ? '神抽' : (prob != null && !won && prob >= 70 ? '翻车' : '')));
    const tagCls = (tag === '神抽' || isEgg) ? 'god' : (tag === '翻车' ? 'flip' : 'lost');
    const q = arenaNum(e.granted_quota ?? e.requested_quota ?? e.quota, 0);
    return `<div class="arena-settle-row">
      <div class="arena-who">
        ${arenaAvatarHtml(e)}
        <div class="arena-name-line">
          <span class="arena-name">${escHtml(String(e.display_name || e.username || '成员'))}</span>
          ${arenaTitlePill(e.title_label || e.luck_title || e.title)}
          ${tag ? `<span class="arena-res-pill ${tagCls}">${escHtml(tag)}</span>` : ''}
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:6px;">
        ${prob != null ? `<span class="muted tnum" style="font-size:0.73rem;">${prob.toFixed(0)}%</span>` : ''}
        <span class="arena-res-pill ${won ? 'won' : 'lost'}">${won ? `中签 (+${q}次)` : '落榜'}</span>
      </div>
    </div>`;
  }).join('') : `<div class="empty-state">${ARENA_EMPTY_CAT}<div class="empty-title">暂无开奖公示</div><div class="empty-sub">下一锅开奖后将在此揭晓战果。</div></div>`;
  const settleCard = `<div class="arena-card">
    <div class="arena-head">
      <h3 class="arena-title">${ARENA_ICO.award}开锅公示</h3>
      <div class="arena-meta">
        ${!d.window_open ? '<span class="arena-live-dot closed">休锅期</span>' : ''}
        <span>${escHtml(stTitle)}</span>
      </div>
    </div>
    <div class="arena-settle-list">${stRows}</div>
  </div>`;
  const lucky = (d && (d.lucky_board || (d.leaderboards && d.leaderboards.lucky))) || [];
  const unlucky = (d && (d.unlucky_board || (d.leaderboards && d.leaderboards.unlucky))) || [];
  const renderBoard = (list, isLucky) => {
    if (!Array.isArray(list) || !list.length) return `<div class="muted" style="font-size:0.8rem;padding:10px 0;text-align:center;">暂无上榜成员</div>`;
    return `<div class="arena-lb-list">${list.slice(0, 10).map((u, idx) => {
      const rankHtml = idx === 0
        ? `<span class="arena-rank top" aria-label="第1名">${isLucky ? ARENA_ICO.crown : ARENA_ICO.cloud}</span>`
        : `<span class="arena-rank">${idx + 1}</span>`;
      const stat = isLucky
        ? `中 ${arenaNum(u.wins ?? u.win_count, 0)} 次 · 胜率 ${arenaNormProb(u.win_rate_pct ?? u.win_rate).toFixed(0)}%`
        : `黑 ${arenaNum(u.losses ?? u.loss_streak ?? u.loss_count, 0)} 次 · 保底 ×${arenaNum(u.pity_mult ?? u.streak_mult ?? 1, 1).toFixed(2)}`;
      return `<div class="arena-lb-row">
        <div class="arena-who">
          ${rankHtml}
          ${arenaAvatarHtml(u)}
          <div class="arena-name-line">
            <span class="arena-name">${escHtml(String(u.display_name || u.username || '成员'))}</span>
            ${arenaTitlePill(u.title_label || u.luck_title || u.title)}
          </div>
        </div>
        <span class="arena-lb-stat">${stat}</span>
      </div>`;
    }).join('')}</div>`;
  };
  const boards = `<div class="arena-boards">
    <div class="arena-card">
      <div class="arena-head"><h3 class="arena-title">${ARENA_ICO.award}欧皇榜</h3><span class="muted" style="font-size:0.74rem;">手气最旺</span></div>
      ${renderBoard(lucky, true)}
    </div>
    <div class="arena-card">
      <div class="arena-head"><h3 class="arena-title">${ARENA_ICO.pulse}非酋榜</h3><span class="muted" style="font-size:0.74rem;">保底蓄力</span></div>
      ${renderBoard(unlucky, false)}
    </div>
  </div>`;
  return settleCard + boards;
}
function renderArena() {
  const root = document.getElementById('arenaRoot');
  if (!root) return;
  const d = ARENA_STATE.data;
  if (!d) {
    root.innerHTML = `<div class="arena-card"><div class="empty-state">${ARENA_EMPTY_CAT}<div class="empty-title">${escHtml(ARENA_STATE.error || '正在同步博弈台...')}</div><div class="empty-sub">${ARENA_STATE.error ? '请稍后重试。' : '连接实时胜率引擎中。'}</div></div></div>`;
    return;
  }
  const open = Boolean(d.window_open);
  const b4 = arenaRenderSettlementAndBoards(d);
  const b3 = arenaRenderFeed(d);
  if (open) {
    root.innerHTML = `<div class="arena-stack">${arenaRenderHero(d)}${arenaRenderPools(d)}${b3}${b4}</div>`;
    arenaUpdateSimReadout();
  } else {
    root.innerHTML = `<div class="arena-stack">${b4}${b3}</div>`;
  }
}
setInterval(() => {
  if (STATE.activePage !== 'arena' || ARENA_STATE.lastCloseAt <= 0) return;
  const el = document.querySelector('#arenaRoot [data-arena-cd]');
  if (!el) return;
  const left = Math.max(0, (ARENA_STATE.lastCloseAt - Date.now()) / 1000);
  el.textContent = left > 0 ? `距关窗 ${arenaFmtCd(left)}` : '正在结算开奖…';
}, 1000);
