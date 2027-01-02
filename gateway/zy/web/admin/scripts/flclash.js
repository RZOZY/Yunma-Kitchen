/* ==================== 4. 出口代理管家（单页） ==================== */
function flDelayBadge(ms) {
  const n = Number(ms || 0);
  if (n < 0) return '<span class="badge b-err">超时</span>';
  if (n === 0) return '<span class="badge b-dim">--</span>';
  const cls = n < 200 ? 'b-ok' : (n <= 500 ? 'b-warn' : 'b-err');
  return `<span class="badge ${cls} tnum">${n} ms</span>`;
}

/* vals 中的 null 为缺失采样：跳过不画，其余点保持原有时间位置；仅一个有效点时按该真实值画平线 */
function buildSmoothAreaPath(vals, w, h, maxVal, padTop) {
  let pts = vals.map((v, i) => {
    if (v === null) return null;
    const x = vals.length === 1 ? w : (i / (vals.length - 1)) * w;
    const y = h - (Math.min(maxVal, Math.max(0, v)) / maxVal) * (h - padTop);
    return [x, y];
  }).filter(Boolean);
  if (!pts.length) return { line: '', area: '' };
  if (pts.length === 1) pts = [[0, pts[0][1]], [w, pts[0][1]]];
  let d = `M ${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
  for (let i = 1; i < pts.length; i++) {
    const [x0, y0] = pts[i - 1];
    const [x1, y1] = pts[i];
    const cx = ((x0 + x1) / 2).toFixed(1);
    d += ` C ${cx} ${y0.toFixed(1)}, ${cx} ${y1.toFixed(1)}, ${x1.toFixed(1)} ${y1.toFixed(1)}`;
  }
  const area = `${d} L ${pts[pts.length - 1][0].toFixed(1)} ${h} L ${pts[0][0].toFixed(1)} ${h} Z`;
  return { line: d, area };
}

function fmtCoreVer(raw) {
  const ver = String(raw || '').trim().replace(/^v+/i, '');
  return ver ? 'v' + ver : '--';
}
function fcSetText(id, txt) {
  const el = document.getElementById(id);
  if (el) el.textContent = txt;
}

/* 遥测可选数值：缺失或非法返回 null，真实的 0 原样保留 */
function fcOptNum(v) {
  if (typeof v !== 'number' && (typeof v !== 'string' || !v.trim())) return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}
function fcOptText(v, fmt) {
  const n = fcOptNum(v);
  return n === null ? '--' : fmt(n);
}

function renderFcDashboard(d) {
  const tr = d.traffic || {};
  const sub = d.subscription || {};
  const mode = String(d.mode || 'rule').toLowerCase();

  const modeBadge = document.getElementById('fcHeaderModeBadge');
  if (modeBadge) modeBadge.textContent = mode.toUpperCase();

  const dot = document.getElementById('fcDashReachDot');
  if (dot) {
    dot.className = `dot-st ${d.reachable ? 'dot-ok' : 'dot-err'}`;
    dot.textContent = d.reachable ? '运行中' : '未启动';
  }
  fcSetText('fcDashVersion', fmtCoreVer(d.version || d.core_version));
  fcSetText('fcDashPort', d.proxy_url || '--');
  fcSetText('fcDashProfile', sub.profile_title || '未激活配置');
  const profEl = document.getElementById('fcDashProfile');
  if (profEl) profEl.title = sub.profile_title || '';

  fcSetText('fcDashDown', `↓ ${fcOptText(tr.down_bps, fmtSpeed)}`);
  fcSetText('fcDashUp', `↑ ${fcOptText(tr.up_bps, fmtSpeed)}`);
  fcSetText('fcDashTotals', `累计 ↓ ${fcOptText(tr.down_total, fmtBytes)} / ↑ ${fcOptText(tr.up_total, fmtBytes)}`);
  fcSetText('fcDashMem', fcOptText(tr.memory_bytes, fmtBytes));
  fcSetText('fcDashConnCnt', fcOptText(tr.active_connections, n => `${n} 条活跃连接`));

  // Dual-area smooth speed waveform SVG
  const hist = Array.isArray(d.speed_history) ? d.speed_history : [];
  const downs = hist.map(x => fcOptNum(x?.down_bps));
  const ups = hist.map(x => fcOptNum(x?.up_bps));
  const valid = [...downs, ...ups].filter(v => v !== null);
  const maxSpd = Math.max(1024, ...valid);
  const wDown = buildSmoothAreaPath(downs, 600, 112, maxSpd, 14);
  const wUp = buildSmoothAreaPath(ups, 600, 112, maxSpd, 14);
  const box = document.getElementById('fcSpeedWaveBox');
  if (box) box.innerHTML = !valid.length ? '<div class="muted tc" style="padding:36px 0;font-size:0.78rem;">暂无网速采样数据</div>' : `
    <svg class="fc-wave-svg" viewBox="0 0 600 112" preserveAspectRatio="none">
      <defs>
        <linearGradient id="fcGradDown" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="var(--primary)" stop-opacity="0.35"/>
          <stop offset="100%" stop-color="var(--primary)" stop-opacity="0.02"/>
        </linearGradient>
        <linearGradient id="fcGradUp" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="var(--info)" stop-opacity="0.28"/>
          <stop offset="100%" stop-color="var(--info)" stop-opacity="0.02"/>
        </linearGradient>
      </defs>
      <path d="${wDown.area}" fill="url(#fcGradDown)"/>
      <path d="${wDown.line}" fill="none" stroke="var(--primary)" stroke-width="2.2"/>
      <path d="${wUp.area}" fill="url(#fcGradUp)"/>
      <path d="${wUp.line}" fill="none" stroke="var(--info)" stroke-width="1.8"/>
    </svg>`;

  renderFcEgressGate(d.egress_gate, d.mode);
  renderFcSticky(d.sticky_policy || null, d.egress_gate);
}

/* --- 台湾出口跨进程硬门禁总闸 --- */
/* ok: true 亮绿 / false 亮红 / null 未知中性 */
function fcSetLamp(id, ok, okText, errText, name, idleText) {
  const el = document.getElementById(id);
  if (!el) return;
  const text = ok === true ? okText : (ok === false ? errText : (idleText || '待校验'));
  el.dataset.lamp = ok === true ? 'ok' : (ok === false ? 'err' : 'idle');
  el.title = name ? `${text} · ${name}` : text;
  const sub = el.querySelector('.fc-lamp-sub');
  if (sub) sub.textContent = el.title;
}
/* 归一为 allow / grace / block，空串表示尚未同步。以 decision 为准，缺失时回退旧字段；
   任一阻断信号（含过期与校验失败）优先于宽限和放行，一律按失败关闭处理 */
function fcGateRaw(g) {
  const dec = String(g.decision || '').trim().toLowerCase();
  if (g.blocked === true || g.config_blocked === true || g.stale === true || g.effective_ok === false || dec === 'block') return 'block';
  if (dec) return dec === 'allow' || dec === 'grace' ? dec : '';
  return (g.effective_ok === true || g.blocked === false) ? 'allow' : '';
}
/* 后端给出 valid_until 却非法、非正或已过去时视为到期；未给出则不设期限 */
function fcGateExpired(g) {
  if (g.valid_until == null) return false;
  const until = Number(g.valid_until);
  return !Number.isFinite(until) || until <= 0 || until * 1000 <= Date.now();
}
/* 最终判定：放行与宽限一旦到期，一律转为阻断。代理页与服务链路共用 */
function fcGateDecision(g) {
  const raw = fcGateRaw(g);
  return (raw === 'allow' || raw === 'grace') && fcGateExpired(g) ? 'block' : raw;
}
/* 放行或宽限的权威截止时刻（Unix 秒），未给出或非法时为 0 */
function fcGraceUntil(g) {
  const n = Number(g.valid_until);
  return Number.isFinite(n) && n > 0 ? n : 0;
}
/* 宽限倒计时：同一次真实核验只对应一个截止时刻，后续回包只能让它提前，不能延后 */
const _FC_GRACE = { key: '', deadline: null, timer: null, gate: null, mode: '' };
function fcGraceReset() {
  clearTimeout(_FC_GRACE.timer);
  Object.assign(_FC_GRACE, { key: '', deadline: null, timer: null, gate: null, mode: '' });
}
/* 返回 { left, expired }；left 为剩余整秒，后端未给出期限时为 null */
function fcGraceSync(g, mode) {
  const G = _FC_GRACE;
  const now = Date.now();
  const until = fcGraceUntil(g);
  const capMs = until > 0 ? until * 1000 - now : Infinity;
  const given = g.grace_remaining_sec == null ? NaN : Number(g.grace_remaining_sec);
  const sec = Number.isFinite(given) ? given : (until > 0 ? capMs / 1000 : NaN);
  const key = String(until || g.last_verified_at || '');
  if (key !== G.key) { G.key = key; G.deadline = null; }
  if (Number.isFinite(sec)) {
    /* 剩余秒数不得越过 valid_until */
    const next = now + Math.max(0, Math.min(120000, sec * 1000, capMs));
    G.deadline = G.deadline === null ? next : Math.min(G.deadline, next);
  }
  G.gate = g;
  G.mode = mode;
  clearTimeout(G.timer);
  G.timer = null;
  if (G.deadline === null) return { left: null, expired: false };
  const ms = G.deadline - now;
  /* 越过 valid_until 立即按到期阻断；仅有剩余秒数时，归零后留 1 秒等待后端发布新决策 */
  const expired = capMs <= 0 || ms <= -1000;
  if (!expired) G.timer = setTimeout(fcGraceTick, ms > 0 ? (ms % 1000 || 1000) : ms + 1000);
  return { left: Math.max(0, Math.ceil(ms / 1000)), expired };
}
/* 放行授权到期时重绘一次，不依赖下次轮询；setTimeout 上限为 2^31-1 毫秒，更远的期限分段等待 */
function fcAllowWatch(g, mode) {
  fcGraceReset();
  const until = fcGraceUntil(g);
  if (!until) return;
  const ms = Math.min(2147483647, Math.max(1, Math.ceil(until * 1000 - Date.now())));
  Object.assign(_FC_GRACE, { gate: g, mode, timer: setTimeout(fcGraceTick, ms) });
}
function fcGraceTick() {
  _FC_GRACE.timer = null;
  if (!_FC_GRACE.gate) return;
  /* 离开本页即停表，返回后由状态轮询重新启动；已到期的仍须重绘，避免返回时残留放行 */
  if (!fcGateExpired(_FC_GRACE.gate) && !document.getElementById('tab-mihomo')?.classList.contains('active')) return;
  renderFcEgressGate(_FC_GRACE.gate, _FC_GRACE.mode);
}
function renderFcEgressGate(eg, rawMode) {
  const g = eg && typeof eg === 'object' ? eg : {};
  const raw = fcGateRaw(g);
  let decision = fcGateDecision(g);
  let grace = null;
  if (decision === 'grace') {
    grace = fcGraceSync(g, rawMode);
    if (grace.expired) decision = 'block';
  } else if (decision === 'allow') fcAllowWatch(g, rawMode);
  else fcGraceReset();
  /* 原始决策并非阻断、最终却阻断，即为到期所致 */
  const lapsed = decision !== 'block' ? '' : raw === 'allow' ? '门禁授权已到期' : raw === 'grace' ? '防抖宽限已到期' : '';

  const locked = (Array.isArray(g.locked_groups) ? g.locked_groups : []).map(x => String(x ?? '')).filter(Boolean);
  const primary = String(g.primary_group || '');
  const primaryOk = g.primary_group_ok === false ? false
    : ((g.primary_group_ok === true || (primary && locked.includes(primary))) ? true : null);
  fcSetLamp('fcLampPrimary', primaryOk, '已锁定', '未锁定', primary);
  const google = locked.find(n => /google|谷歌/i.test(n)) || '';
  const googleOk = g.google_group_ok === false ? false : ((g.google_group_ok === true || google) ? true : null);
  const ruleOk = typeof g.top_google_rule_ok === 'boolean' ? g.top_google_rule_ok : null;
  /* Global 模式全部流量只走主策略组的单一叶子，分流组与规则前缀不适用，不参与放行判定 */
  const mode = String(rawMode || g.mode || '').trim().toLowerCase();
  const isGlobal = mode ? mode === 'global' : /^global$/i.test(primary);
  const leafOk = primaryOk === true ? true : null;
  if (isGlobal && googleOk !== true) fcSetLamp('fcLampGoogle', leafOk, 'Global 单叶子', '', '', 'Global 单叶子');
  else fcSetLamp('fcLampGoogle', googleOk, '已锁定', '未锁定', google);
  if (isGlobal) fcSetLamp('fcLampRule', leafOk, 'Global 单叶子', '', '', 'Global 单叶子');
  else fcSetLamp('fcLampRule', ruleOk, '已置顶', '未置顶', '');

  /* 放行横幅以适用的锁定校验为依据：全部确认才亮绿，明确失败告警，缺失保持中性 */
  const locks = isGlobal ? [primaryOk] : [primaryOk, googleOk, ruleOk];
  const [gate, cls, text] = decision === 'block' ? ['err', 'b-err', '503 熔断阻断']
    : decision === 'grace' ? ['warn', 'b-warn', '120s 防抖宽限中']
    : decision !== 'allow' ? ['idle', 'b-dim', '门禁待同步']
    : locks.every(x => x === true) ? ['ok', 'b-ok', '门禁放行 · 已锁台湾白名单']
    : locks.includes(false) ? ['warn', 'b-warn', '门禁放行 · 锁定校验异常']
    : ['idle', 'b-info', '门禁放行 · 锁定待核验'];
  const box = document.getElementById('fcEgressGate');
  if (box) box.dataset.gate = gate;
  const state = document.getElementById('fcGateState');
  if (state) {
    state.className = `badge ${cls} fc-gate-state`;
    state.textContent = text;
  }
  fcSetText('fcGateGrace', decision === 'grace' ? `剩余 ${grace.left === null ? '--' : grace.left} s` : '');
  document.getElementById('fcGateGrace')?.classList.toggle('hidden', decision !== 'grace');

  const code = String(g.reason_code || '');
  const detail = String(g.reason || '');
  let reason = '';
  if (decision === 'block' || decision === 'grace') {
    reason = detail && code && detail !== code ? `${detail}（${code}）` : (detail || code);
  }
  if (decision === 'block') {
    if (lapsed) reason = reason ? `${lapsed} · ${reason}` : lapsed;
    else if (!reason) reason = g.stale === true ? '门禁校验已过期' : '未返回阻断原因';
  }
  fcSetText('fcGateReason', reason);
  document.getElementById('fcGateReason')?.classList.toggle('hidden', !reason);
  const at = fmtBjtTs(g.last_verified_at || g.verified_at);
  fcSetText('fcGateAt', at === '--' ? '核验时间 --' : `核验于 ${at}（北京时间）`);

  const leaf = String(g.live_leaf || '');
  const saved = String(g.selected_node || '');
  const leafEl = document.getElementById('fcLiveLeaf');
  if (leafEl) {
    const differs = Boolean(leaf && saved && leaf !== saved);
    leafEl.textContent = leaf || '--';
    leafEl.title = differs ? `${leaf} · 与已保存粘性节点不一致` : leaf;
    leafEl.dataset.differs = differs ? '1' : '0';
  }
}

/* --- 粘性出口与自动低延迟容灾 --- */
/* *Gen 为各字段的编辑世代，用于识别保存请求在途期间的新修改 */
window._FC_STICKY = { autoDirty: false, busy: false, policy: null, regionGen: 0, nodeGen: 0, autoGen: 0 };

function fmtBjtTs(sec) {
  const n = Number(sec || 0);
  if (!(n > 0)) return '--';
  try {
    return new Date(n * 1000).toLocaleString('zh-CN', {
      timeZone: 'Asia/Shanghai', hour12: false,
      month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
    });
  } catch (e) { return '--'; }
}
function fcStickyEditing(el) {
  return Boolean(el) && (document.activeElement === el || el.dataset.dirty === '1');
}
function fcStickySetAuto(on) {
  const sw = document.getElementById('fcStickyAuto');
  if (sw) sw.setAttribute('aria-checked', on ? 'true' : 'false');
}
function toggleFcStickyAuto() {
  const sw = document.getElementById('fcStickyAuto');
  if (!sw) return;
  const on = sw.getAttribute('aria-checked') !== 'true';
  sw.setAttribute('aria-checked', on ? 'true' : 'false');
  window._FC_STICKY.autoDirty = true;
  window._FC_STICKY.autoGen++;
}
function bindFcStickyForm() {
  [['fcStickyRegion', 'regionGen'], ['fcStickyNodeSel', 'nodeGen']].forEach(([id, genKey]) => {
    const el = document.getElementById(id);
    if (!el || el.dataset.bound === '1') return;
    el.dataset.bound = '1';
    const mark = () => { el.dataset.dirty = '1'; window._FC_STICKY[genKey]++; };
    el.addEventListener('input', mark);
    el.addEventListener('change', mark);
  });
}
/* 首次渲染前的编辑也须计入世代与 dirty，故脚本加载即绑定（按 dataset.bound 幂等） */
bindFcStickyForm();
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bindFcStickyForm);
function renderFcSticky(sp, eg) {
  bindFcStickyForm();
  const hasPolicy = Boolean(sp) && typeof sp === 'object';
  /* 展示以门禁文件记录的节点为准；下方表单仍以策略节点为准，避免保存其他字段时误改节点 */
  const node = String((hasPolicy && sp.sticky_node) || '');
  const shown = String((eg && eg.selected_node) || node);
  fcSetText('fcStickyNode', shown || '--');
  const nodeEl = document.getElementById('fcStickyNode');
  if (nodeEl) nodeEl.title = shown;
  /* 延迟是策略节点的测速值，两处节点不同时不张冠李戴 */
  const delayEl = document.getElementById('fcStickyDelay');
  if (delayEl) delayEl.innerHTML = flDelayBadge(hasPolicy && shown === node ? sp.sticky_delay_ms : 0);
  if (!hasPolicy) return;
  window._FC_STICKY.policy = sp;
  fcSetText('fcStickyCandCnt', String(Number(sp.candidate_count || 0)));
  fcSetText('fcStickyLastAt', fmtBjtTs(sp.last_failover_at));
  const reason = String(sp.last_failover_reason || '');
  fcSetText('fcStickyReason', reason || '--');
  const reasonEl = document.getElementById('fcStickyReason');
  if (reasonEl) reasonEl.title = reason;

  const auto = Boolean(sp.auto_failover);
  const badge = document.getElementById('fcStickyAutoBadge');
  if (badge) {
    badge.className = `badge ${auto ? 'b-ok' : 'b-dim'}`;
    badge.textContent = auto ? '自动容灾已开启' : '自动容灾已关闭';
  }
  if (!window._FC_STICKY.autoDirty) fcStickySetAuto(auto);

  const regionEl = document.getElementById('fcStickyRegion');
  if (regionEl && !fcStickyEditing(regionEl)) regionEl.value = String(sp.region_keywords || '');

  const sel = document.getElementById('fcStickyNodeSel');
  if (sel && !fcStickyEditing(sel)) {
    const cands = Array.isArray(sp.candidate_nodes) ? sp.candidate_nodes.map(x => String(x)) : [];
    if (node && !cands.includes(node)) cands.unshift(node);
    sel.innerHTML = '<option value="">保持当前节点</option>' + cands.map(n =>
      `<option value="${escAttr(n)}"${n === node ? ' selected' : ''}>${escHtml(n)}${n === node ? '（当前）' : ''}</option>`
    ).join('');
    sel.value = node && cands.includes(node) ? node : '';
  }
}
/* 仅清除世代仍与提交快照一致的字段；在途期间又改过的字段保留 dirty */
function fcStickyClearDirty(snap) {
  const S = window._FC_STICKY;
  const same = key => !snap || snap[key] === S[key];
  [['fcStickyRegion', 'regionGen'], ['fcStickyNodeSel', 'nodeGen']].forEach(([id, genKey]) => {
    const el = document.getElementById(id);
    if (el && same(genKey)) delete el.dataset.dirty;
  });
  if (same('autoGen')) S.autoDirty = false;
}
async function saveFcStickyPolicy(triggerFailover) {
  const S = window._FC_STICKY;
  if (S.busy) return;
  const regionEl = document.getElementById('fcStickyRegion');
  const sel = document.getElementById('fcStickyNodeSel');
  const sw = document.getElementById('fcStickyAuto');
  const cur = (S.policy && S.policy.sticky_node) || '';
  const picked = sel ? String(sel.value || '').trim() : '';
  const body = {
    region_keywords: regionEl ? regionEl.value.trim() : '',
    auto_failover: sw && sw.getAttribute('aria-checked') === 'true' ? 1 : 0,
    sticky_node: triggerFailover ? '' : (picked && picked !== cur ? picked : ''),
  };
  if (triggerFailover) body.trigger_failover = true;
  const snap = { regionGen: S.regionGen, nodeGen: S.nodeGen, autoGen: S.autoGen };
  const btn = document.getElementById(triggerFailover ? 'fcStickyFailBtn' : 'fcStickySaveBtn');
  S.busy = true;
  if (btn) { btn.disabled = true; btn.dataset.fcLabel = btn.textContent; btn.textContent = triggerFailover ? '测速择优中...' : '保存中...'; }
  try {
    const r = await api('/__zy/admin/mihomo/sticky-policy', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    });
    bumpFlPollSeq(); /* 保存前发出的状态请求带有旧策略，作废以免覆盖保存结果 */
    fcStickyClearDirty(snap);
    if (r && r.sticky_policy) renderFcSticky(r.sticky_policy);
    if (triggerFailover) toast(r && r.switched ? '已切换至最优白名单节点' : '当前节点已是最优，无需切换');
    else toast(r && r.switched ? '粘性策略已保存并切换节点' : '粘性策略已保存');
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
  finally {
    S.busy = false;
    if (btn) { btn.disabled = false; if (btn.dataset.fcLabel != null) { btn.textContent = btn.dataset.fcLabel; delete btn.dataset.fcLabel; } }
  }
}

/* --- FlClash 服务状态 (Service Status): dashboard card (5 core links) --- */
const FC_SVC_DEFS = [
  { id: 'gemini', label: 'Gemini' }, { id: 'claude', label: 'Claude' }, { id: 'chatgpt', label: 'ChatGPT' },
  { id: 'discord', label: 'Discord' }, { id: 'google', label: 'Google' },
];
const FC_SVC_ICONS = {
  'google': '<path d="M20 11.2h-8v3.2h4.6a4.9 4.9 0 1 1-1.5-5.3l2.3-2.3A8.1 8.1 0 1 0 20.1 12c0-.3 0-.5-.1-.8z"/>',
  'chatgpt': '<path d="M12 3l7.8 4.5v9L12 21l-7.8-4.5v-9z"/><path d="M12 8l3.5 2v4L12 16l-3.5-2v-4z"/>',
  'claude': '<path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6 5.6 18.4"/>',
  'gemini': '<path d="M12 2.5c.6 5.1 4.4 8.9 9.5 9.5-5.1.6-8.9 4.4-9.5 9.5-.6-5.1-4.4-8.9-9.5-9.5 5.1-.6 8.9-4.4 9.5-9.5z"/>',
  'discord': '<path d="M8.5 7.6a13 13 0 0 1 7 0M8.5 16.6c2.3.7 4.7.7 7 0"/><path d="M7.4 7.8 5 8.6C3.5 11.3 2.8 14 3 17c1.4 1.1 2.9 1.8 4.5 2.2l1-1.8M16.6 7.8l2.4.8c1.5 2.7 2.2 5.4 2 8.4-1.4 1.1-2.9 1.8-4.5 2.2l-1-1.8"/><circle cx="9.5" cy="13" r="1"/><circle cx="14.5" cy="13" r="1"/>',
};
const FC_SVC_UI = {
  close: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>',
  back: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m15 18-6-6 6-6"/></svg>',
  bolt: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg>',
  sliders: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/></svg>',
  up: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m18 15-6-6-6 6"/></svg>',
  down: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>',
};
window._FC_SVC = { items: Object.create(null), probing: new Set(), probingAll: false, manage: false, note: '', noteWarn: false, loaded: false, loading: false };

function fcSvcIds() { return FC_SVC_DEFS.map(d => d.id); }
function fcSvcDef(id) { return FC_SVC_DEFS.find(d => d.id === id) || { id, label: id }; }
function fcSvcCfg() {
  const ids = fcSvcIds();
  try {
    const c = JSON.parse(localStorage.getItem('zy_fc_services_cfg') || 'null');
    if (c && Array.isArray(c.order)) {
      const order = c.order.filter(id => ids.includes(id));
      ids.forEach(id => { if (!order.includes(id)) order.push(id); });
      const disabled = (Array.isArray(c.disabled) ? c.disabled : []).filter(id => ids.includes(id));
      return { order, disabled };
    }
  } catch (e) {}
  return { order: ids.slice(), disabled: [] };
}
function fcSvcSaveCfg(cfg) {
  try { localStorage.setItem('zy_fc_services_cfg', JSON.stringify({ order: cfg.order, disabled: cfg.disabled })); } catch (e) {}
}
function fcSvcEnabledIds() {
  const cfg = fcSvcCfg();
  return cfg.order.filter(id => !cfg.disabled.includes(id));
}
/* 只认已定义的服务项；字典与条目均无原型，回包键名不会命中继承属性 */
function fcSvcItem(id) {
  const items = window._FC_SVC.items;
  return Object.hasOwn(items, id) ? items[id] : null;
}
function fcSvcMerge(list) {
  const ids = fcSvcIds();
  (Array.isArray(list) ? list : []).forEach(sv => {
    if (sv && ids.includes(sv.id)) window._FC_SVC.items[sv.id] = Object.assign(Object.create(null), fcSvcItem(sv.id), sv);
  });
}
function fcSvcSetNote(msg, warn) { window._FC_SVC.note = msg || ''; window._FC_SVC.noteWarn = Boolean(warn); }

async function loadFcServices() {
  const S = window._FC_SVC;
  if (S.loading) return;
  S.loading = true;
  try {
    const r = await api('/__zy/admin/mihomo/services');
    fcSvcMerge(r && r.services);
    fcSvcSetNote('', false);
  } catch (e) {
    fcSvcSetNote('服务状态接口暂未就绪，已显示默认 5 项核心链路（待检测）。后端上线后点击闪电按钮即可检测。', true);
  } finally {
    S.loading = false;
    S.loaded = true;
    renderFcServices();
  }
}

async function probeFcServices(targets) {
  const S = window._FC_SVC;
  const single = Array.isArray(targets) && targets.length > 0;
  const ids = single ? targets.filter(id => fcSvcIds().includes(id)) : fcSvcEnabledIds();
  if (!ids.length) { toast('请先在「管理服务项」中启用至少一项服务'); return; }
  if (!single) { if (S.probingAll) return; S.probingAll = true; }
  else if (ids.every(id => S.probing.has(id))) return;
  ids.forEach(id => S.probing.add(id));
  renderFcServices();
  try {
    let r;
    try {
      r = await api('/__zy/admin/mihomo/services/probe', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ targets: ids })
      });
    } catch (e404) {
      if (e404 && String(e404.message || '').includes('404')) {
        r = await api('/__zy/admin/mihomo/probe-targets', { method: 'POST' });
      } else {
        throw e404;
      }
    }
    fcSvcMerge(r && (r.services || r.targets));
    fcSvcSetNote('', false);
  } catch (e) {
    fcSvcSetNote('服务探测暂不可用：' + (e && e.message ? e.message : '未知错误'), true);
  } finally {
    ids.forEach(id => S.probing.delete(id));
    if (!single) S.probingAll = false;
    renderFcServices();
  }
}

function fcSvcToggleManage() {
  window._FC_SVC.manage = !window._FC_SVC.manage;
  renderFcServices();
}
function fcSvcMove(id, dir) {
  const cfg = fcSvcCfg();
  const i = cfg.order.indexOf(id);
  const j = i + (dir < 0 ? -1 : 1);
  if (i < 0 || j < 0 || j >= cfg.order.length) return;
  const tmp = cfg.order[i]; cfg.order[i] = cfg.order[j]; cfg.order[j] = tmp;
  fcSvcSaveCfg(cfg);
  renderFcServices();
}
function fcSvcToggleEnabled(id) {
  const cfg = fcSvcCfg();
  if (cfg.disabled.includes(id)) cfg.disabled = cfg.disabled.filter(x => x !== id);
  else cfg.disabled.push(id);
  fcSvcSaveCfg(cfg);
  renderFcServices();
}

function fcSvcLogo(id, status) {
  return `<span class="fc-svc-logo"><svg viewBox="0 0 24 24" aria-hidden="true">${FC_SVC_ICONS[id] || '<circle cx="12" cy="12" r="8"/>'}</svg>${status ? `<span class="fc-svc-dot ${escAttr(status)}"></span>` : ''}</span>`;
}
function fcSvcDelayHtml(id, sv) {
  if (window._FC_SVC.probing.has(id)) return '<span class="fc-svc-delay"><span class="fc-svc-spin" aria-label="检测中"></span></span>';
  const st = sv.status || 'pending';
  if (st === 'pending') return '<span class="fc-svc-delay pending">待检测</span>';
  if (st === 'timeout') return '<span class="fc-svc-delay err">超时</span>';
  if (st === 'failed') return '<span class="fc-svc-delay err">失败</span>';
  if (st === 'restricted') return '<span class="fc-svc-delay warn">受限</span>';
  const d = Number(sv.delay_ms);
  return `<span class="fc-svc-delay">${Number.isFinite(d) && sv.delay_ms != null ? Math.round(d) + ' ms' : '—'}</span>`;
}
function fcSvcListHtml() {
  const ids = fcSvcEnabledIds();
  if (!ids.length) return '<div class="fc-svc-note">所有服务项均已停用，点击右上角调节按钮启用需要检测的服务。</div>';
  return `<div class="fc-svc-list">${ids.map(id => {
    const def = fcSvcDef(id);
    const sv = fcSvcItem(id) || {};
    const st = sv.status || 'pending';
    const region = String(sv.region || '').trim().toUpperCase();
    const ip = String(sv.ip || '').trim();
    const sub = (region || ip)
      ? `${region ? `<span class="fc-svc-region">${escAttr(region)}</span>` : ''}${ip ? `<span class="fc-svc-ip" title="${escAttr(ip)}">${escAttr(ip)}</span>` : ''}`
      : '<span>—</span>';
    const tip = `点击重新检测 ${def.label}${sv.node ? ' · 出口节点 ' + sv.node : ''}`;
    return `<button type="button" class="fc-svc-row" title="${escAttr(tip)}" data-fl-action="svc-probe" data-fl-id="${id}">
      ${fcSvcLogo(id, st)}
      <span class="fc-svc-mid"><span class="fc-svc-name">${escAttr(def.label)}</span><span class="fc-svc-sub">${sub}</span></span>
      ${fcSvcDelayHtml(id, sv)}
    </button>`;
  }).join('')}</div>`;
}
function fcSvcManageHtml() {
  const cfg = fcSvcCfg();
  const n = cfg.order.length;
  return `<div class="fc-svc-list">${cfg.order.map((id, i) => {
    const on = !cfg.disabled.includes(id);
    return `<div class="fc-svc-row mrow${on ? '' : ' off'}">
      ${fcSvcLogo(id, '')}
      <span class="fc-svc-mid"><span class="fc-svc-name">${escAttr(fcSvcDef(id).label)}</span></span>
      <span class="fc-svc-mbtns">
        <button type="button" class="fc-svc-iconbtn" title="上移" aria-label="上移" ${i === 0 ? 'disabled' : ''} data-fl-action="svc-move" data-fl-id="${id}" data-fl-dir="-1">${FC_SVC_UI.up}</button>
        <button type="button" class="fc-svc-iconbtn" title="下移" aria-label="下移" ${i === n - 1 ? 'disabled' : ''} data-fl-action="svc-move" data-fl-id="${id}" data-fl-dir="1">${FC_SVC_UI.down}</button>
        <button type="button" class="g-switch" role="switch" aria-checked="${on}" aria-label="启用 ${escAttr(fcSvcDef(id).label)}" data-fl-action="svc-toggle" data-fl-id="${id}"></button>
      </span>
    </div>`;
  }).join('')}</div><div class="fc-svc-note">启用状态与排序保存在本机浏览器，仅影响服务状态列表与一键检测范围。</div>`;
}
function fcSvcComponentHtml(inSheet) {
  const S = window._FC_SVC;
  let lead = '';
  if (S.manage) lead = `<button type="button" class="fc-svc-iconbtn" title="返回" aria-label="返回" data-fl-action="svc-manage">${FC_SVC_UI.back}</button>`;
  const head = `<div class="fc-svc-head">
    <span class="fc-svc-title">${lead}<span>${S.manage ? '管理服务项' : '服务状态'}</span></span>
    <span class="fc-svc-actions">
      <button type="button" class="fc-svc-iconbtn${S.probingAll ? ' spinning' : ''}" title="并发检测全部已启用服务" aria-label="并发检测全部已启用服务" ${S.probingAll ? 'disabled' : ''} data-fl-action="svc-probe-all">${FC_SVC_UI.bolt}</button>
      <button type="button" class="fc-svc-iconbtn${S.manage ? ' on' : ''}" title="管理服务项" aria-label="管理服务项" aria-pressed="${S.manage}" data-fl-action="svc-manage">${FC_SVC_UI.sliders}</button>
    </span>
  </div>`;
  const note = (!S.manage && S.note) ? `<div class="fc-svc-note${S.noteWarn ? ' warn' : ''}">${escAttr(S.note)}</div>` : '';
  return `<div class="fc-svc">${head}${note}${S.manage ? fcSvcManageHtml() : fcSvcListHtml()}</div>`;
}
function renderFcServices() {
  const dash = document.getElementById('fcSvcDash');
  if (dash) dash.innerHTML = fcSvcComponentHtml(false);
}

/* --- 4.3 Profiles Repository --- */
/* _FL_PROF_ACTIVE 仅在有效回包落定后归零；非零且不等于最新序号，说明上次加载被作废、尚需补载 */
let _FL_PROF_SEQ = 0;
let _FL_PROF_ACTIVE = 0;
async function loadFcProfiles() {
  const seq = ++_FL_PROF_SEQ;
  _FL_PROF_ACTIVE = seq;
  try {
    const d = await api('/__zy/admin/mihomo/profiles');
    if (seq !== _FL_PROF_SEQ) return;
    window._FL_PROFILES = d;
    const list = d.profiles || [];
    const grid = document.getElementById('fcProfilesGrid');
    if (!list.length) {
      grid.innerHTML = '<div class="muted tc fc-prof-empty">暂无已保存配置，点击上方「新增订阅」或「导入 YAML」添加。</div>';
      return;
    }
    grid.innerHTML = list.map(p => {
      const ui = p.userinfo || {};
      const quotaHtml = ui.has_quota ? `
        <div>
          <div class="tnum fp-quota">
            <span>已用 ${escHtml(fmtBytes(ui.used))} / ${escHtml(fmtBytes(ui.total))}</span>
            <span class="muted">剩余 ${escHtml(fmtBytes(ui.remaining))}</span>
          </div>
          <div class="kpi-bar"><span style="width:${Math.min(100, Math.max(0, Math.round(Number(ui.used_pct) || 0)))}%;"></span></div>
          ${ui.expire ? `<div class="muted tnum" style="font-size:0.72rem;margin-top:3px;">到期：${escAttr(fmtExpire(ui.expire))}</div>` : ''}
        </div>` : `<div class="muted" style="font-size:0.75rem;">未上报订阅流量头</div>`;
      let upTime = '--';
      if (p.updated_at) {
        const up = bjtClockParts(new Date(Number(p.updated_at) * 1000));
        const today = fmtBjtDate().slice(5);
        upTime = up.hour ? `${(up.month + '-' + up.day) === today ? '' : up.month + '-' + up.day + ' '}${up.hour}:${up.minute}` : '--';
      }
      const autoMin = Number(p.auto_update_minutes || 0);
      const autoTxt = p.type === 'url' ? ` · ${autoMin ? (autoMin % 60 === 0 ? autoMin / 60 + 'h' : autoMin + 'm') + ' 自动' : '手动更新'}` : '';
      return `<div class="fc-prof-card ${p.active ? 'active' : ''}">
        <div class="row-flex fp-head">
          <b class="fp-name" title="${escAttr(p.name || p.id)}">${escAttr(p.name || p.id)}</b>
          <div class="row-flex fp-badges">
            <span class="badge ${p.type === 'url' ? 'b-info' : 'b-dim'}">${p.type === 'url' ? '远程订阅' : '本地 YAML'}</span>
            ${p.active ? '<span class="badge b-primary">当前激活</span>' : ''}
          </div>
        </div>
        ${p.url_masked ? `<div class="muted mono fp-url" title="${escAttr(p.url_masked)}">${escAttr(p.url_masked)}</div>` : ''}
        <div class="row-flex tnum" style="gap:6px;">
          <span class="badge b-dim">${Number(p.node_count || 0)} 节点</span>
          <span class="badge b-dim">${Number(p.group_count || 0)} 策略组</span>
          <span class="badge b-dim">${Number(p.rule_count || 0)} 规则</span>
        </div>
        ${quotaHtml}
        <div class="muted tnum" style="font-size:0.73rem;">更新 ${escAttr(upTime)}${escAttr(autoTxt)}</div>
        <div class="row-flex fp-actions" style="margin-top:auto;">
          ${!p.active ? `<button class="btn btn-primary btn-sm fp-activate" data-pid="${escAttr(p.id)}" data-fl-action="profile-activate">启用</button>` : ''}
          ${p.type === 'url' ? `<button class="btn btn-tonal btn-sm" data-pid="${escAttr(p.id)}" data-fl-action="profile-refresh">更新</button>` : ''}
          <button class="btn btn-ghost btn-sm" data-pid="${escAttr(p.id)}" data-pname="${escAttr(p.name || p.id)}" data-fl-action="profile-yaml-edit">编辑 YAML</button>
          <button class="btn btn-ghost btn-sm" data-pid="${escAttr(p.id)}" data-fl-action="profile-meta">设置</button>
          <button class="btn btn-red btn-sm" data-pid="${escAttr(p.id)}" data-fl-action="profile-delete">删除</button>
        </div>
      </div>`;
    }).join('');
  } catch (e) { if (seq === _FL_PROF_SEQ) toast(e.message); }
  finally { if (seq === _FL_PROF_SEQ) _FL_PROF_ACTIVE = 0; }
}

function openFcUrlProfileModal() {
  document.getElementById('fcUrlProfName').value = '';
  document.getElementById('fcUrlProfUrl').value = '';
  document.getElementById('fcUrlProfAutoMin').value = '720';
  openModal('modalFcUrlProfile');
}
async function saveFcUrlProfile() {
  const name = document.getElementById('fcUrlProfName').value.trim();
  const url = document.getElementById('fcUrlProfUrl').value.trim();
  const auto_update_minutes = Number(document.getElementById('fcUrlProfAutoMin').value || 0);
  if (!url) return toast('请输入订阅链接');
  try {
    const r = await api('/__zy/admin/mihomo/profiles/url', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ name, url, auto_update_minutes, activate: true })
    });
    toast(r.reload_message || '已拉取并激活订阅');
    closeModal('modalFcUrlProfile');
    loadFcProfiles();
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
}
function openFcYamlProfileModal() {
  document.getElementById('fcYamlModalTitle').textContent = '导入本地 YAML 配置';
  document.getElementById('fcYamlProfId').value = '';
  document.getElementById('fcYamlProfName').value = 'FlClash 本地配置';
  document.getElementById('fcYamlProfContent').value = '';
  openModal('modalFcYamlProfile');
}
async function editFcProfileYaml(pid, pname) {
  try {
    const r = await api(`/__zy/admin/mihomo/profiles/${encodeURIComponent(pid)}/yaml`);
    document.getElementById('fcYamlModalTitle').textContent = `查看 / 编辑 YAML：${pname}`;
    document.getElementById('fcYamlProfId').value = pid;
    document.getElementById('fcYamlProfName').value = r.name || pname;
    document.getElementById('fcYamlProfContent').value = r.yaml || '';
    openModal('modalFcYamlProfile');
  } catch (e) { toast(e.message); }
}
async function saveFcYamlProfile() {
  const id = document.getElementById('fcYamlProfId').value.trim() || undefined;
  const name = document.getElementById('fcYamlProfName').value.trim() || 'FlClash 本地配置';
  const yaml = document.getElementById('fcYamlProfContent').value.trim();
  if (!yaml) return toast('YAML 内容不能为空');
  try {
    const r = await api('/__zy/admin/mihomo/profiles/yaml', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ id, name, yaml, activate: true })
    });
    toast(r.reload_message || 'YAML 已保存并热重载');
    closeModal('modalFcYamlProfile');
    loadFcProfiles();
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
}
async function activateFcProfile(pid) {
  try {
    const r = await api(`/__zy/admin/mihomo/profiles/${encodeURIComponent(pid)}/activate`, { method: 'POST' });
    toast(r.reload_message || '已切换激活配置');
    loadFcProfiles();
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
}
async function refreshFcProfile(pid) {
  toast('正在更新订阅...');
  try {
    const r = await api(`/__zy/admin/mihomo/profiles/${encodeURIComponent(pid)}/refresh`, { method: 'POST' });
    toast(r.reload_message || '订阅已更新');
    loadFcProfiles();
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
}
async function refreshAllFcProfiles() {
  toast('正在刷新全部远程订阅...');
  try {
    await api('/__zy/admin/mihomo/profiles/refresh-all', { method: 'POST' });
    toast('全部订阅刷新完成');
    loadFcProfiles();
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
}
function openFcProfileMetaModal(pid) {
  const list = (window._FL_PROFILES && window._FL_PROFILES.profiles) || [];
  const p = list.find(x => x.id === pid);
  if (!p) return;
  document.getElementById('fcMetaProfId').value = pid;
  document.getElementById('fcMetaProfName').value = p.name || '';
  document.getElementById('fcMetaProfAutoMin').value = p.auto_update_minutes ?? 720;
  document.getElementById('fcMetaProfUrl').value = '';
  openModal('modalFcProfileMeta');
}
async function saveFcProfileMeta() {
  const pid = document.getElementById('fcMetaProfId').value;
  const payload = {
    name: document.getElementById('fcMetaProfName').value.trim(),
    auto_update_minutes: Number(document.getElementById('fcMetaProfAutoMin').value || 0),
  };
  const u = document.getElementById('fcMetaProfUrl').value.trim();
  if (u) payload.url = u;
  try {
    await api(`/__zy/admin/mihomo/profiles/${encodeURIComponent(pid)}`, {
      method: 'PATCH', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    toast('已更新配置设置');
    closeModal('modalFcProfileMeta');
    loadFcProfiles();
  } catch (e) { toast(e.message); }
}
async function deleteFcProfile(pid) {
  if (!confirm('确认删除该配置？')) return;
  try {
    await api(`/__zy/admin/mihomo/profiles/${encodeURIComponent(pid)}`, { method: 'DELETE' });
    toast('已删除配置');
    loadFcProfiles();
  } catch (e) { toast(e.message); }
}
function openFcOverrideModal() {
  const rules = (window._FL_PROFILES && window._FL_PROFILES.override_rules) || [];
  document.getElementById('fcOverrideRulesInput').value = rules.join('\n');
  openModal('modalFcOverrideRules');
}
function insertAnthropicOverrideRule() {
  const ta = document.getElementById('fcOverrideRulesInput');
  const line = 'DOMAIN-SUFFIX,anthropic.com,静态家宽组';
  ta.value = ta.value.trim() ? `${line}\n${ta.value}` : line;
}
async function saveFcOverrideRules() {
  const rules = document.getElementById('fcOverrideRulesInput').value.split('\n').map(s => s.trim()).filter(Boolean);
  try {
    await api('/__zy/admin/mihomo/override-rules', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ rules })
    });
    toast(`已保存 ${rules.length} 条前置分流规则并热重载`);
    closeModal('modalFcOverrideRules');
    loadFcProfiles();
  } catch (e) { toast(e.message); }
}

async function closeAllFcConnections() {
  try {
    const r = await api('/__zy/admin/mihomo/close-connections', { method: 'POST' });
    toast(r.message || '已断开全部活跃连接');
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
}

/* _FL_ACTIVE_SEQ 为在途请求的序号，0 表示空闲；仅当它仍等于最新序号时才算有效单飞。
   已作废的在途请求不阻塞后续静默轮询，过期回包一律丢弃 */
let _FL_POLL_SEQ = 0;
let _FL_ACTIVE_SEQ = 0;
function bumpFlPollSeq() { _FL_POLL_SEQ++; _FL_PROF_SEQ++; }
async function loadMihomoTab(silent = false) {
  if (!window._FC_SVC.loaded && !window._FC_SVC.loading) { renderFcServices(); loadFcServices(); }
  if (silent && _FL_ACTIVE_SEQ > 0 && _FL_ACTIVE_SEQ === _FL_POLL_SEQ) return;
  /* 切页或保存会作废在途的订阅列表请求，而切回时不再整页加载，由静默轮询补载 */
  const profStale = _FL_PROF_ACTIVE > 0 && _FL_PROF_ACTIVE !== _FL_PROF_SEQ;
  if (!silent || profStale) loadFcProfiles();
  const seq = ++_FL_POLL_SEQ;
  _FL_ACTIVE_SEQ = seq;
  try {
    const d = await api('/__zy/admin/mihomo/status');
    if (seq !== _FL_POLL_SEQ) return;
    if (silent && !document.getElementById('tab-mihomo')?.classList.contains('active')) return;
    window._FL_STATE.data = d;
    renderFcDashboard(d);
  } catch (e) {
    if (!silent && seq === _FL_POLL_SEQ) toast(e.message);
  } finally {
    if (_FL_ACTIVE_SEQ === seq) _FL_ACTIVE_SEQ = 0;
  }
}

/* ---------- 页面事件委托 ---------- */
/* 出口代理页静态控件、服务探测行与配置卡片模板：只认显式白名单动作。
   closest 取最内层动作，行内排序与开关按钮不会连带触发外层行 */
document.addEventListener('click', e => {
  const btn = e.target && e.target.closest ? e.target.closest('[data-fl-action]') : null;
  if (!btn || btn.disabled) return;
  const d = btn.dataset;
  switch (d.flAction) {
    case 'connections-close': closeAllFcConnections(); break;
    case 'sticky-auto': toggleFcStickyAuto(); break;
    case 'sticky-failover': saveFcStickyPolicy(true); break;
    case 'svc-probe': probeFcServices([d.flId]); break;
    case 'svc-probe-all': probeFcServices(); break;
    case 'svc-manage': fcSvcToggleManage(); break;
    case 'svc-move': fcSvcMove(d.flId, Number(d.flDir)); break;
    case 'svc-toggle': fcSvcToggleEnabled(d.flId); break;
    case 'profile-url-add': openFcUrlProfileModal(); break;
    case 'profile-yaml-import': openFcYamlProfileModal(); break;
    case 'profiles-refresh': refreshAllFcProfiles(); break;
    case 'override-open': openFcOverrideModal(); break;
    case 'profile-activate': activateFcProfile(d.pid); break;
    case 'profile-refresh': refreshFcProfile(d.pid); break;
    case 'profile-yaml-edit': editFcProfileYaml(d.pid, d.pname); break;
    case 'profile-meta': openFcProfileMetaModal(d.pid); break;
    case 'profile-delete': deleteFcProfile(d.pid); break;
  }
});
