/* ==================== 3. MODELS, LOTTERY, BUCKETS & INDEPENDENT UPSTREAMS ==================== */
/* --- 四锅抽签调控面板：pill 控件、开窗时刻编辑、可交互锅次卡片 --- */
const LOT_UI = { lot: null, editIdx: -1, seedOpen: new Set(), bonusOpen: false };
const LOT_FIELD = {
  minutes: 'lot_window_minutes', safety: 'lot_pool_safety_ratio', alpha: 'lot_weight_alpha',
  pity: 'lot_pity_multiplier', penalty: 'lot_penalty_factor',
};
const LOT_PRESETS = {
  minutes: [[15, '15 分钟'], [30, '30 分钟'], [45, '45 分钟'], [60, '60 分钟']],
  safety: [[0.70, '70%'], [0.85, '85%'], [0.95, '95%'], [1.00, '100% 推荐']],
  alpha: [[0.8, '0.8 温和'], [1.2, '1.2 标准'], [1.8, '1.8 抑大额']],
  pity: [[1.0, '1.0x 关'], [1.25, '1.25x'], [1.5, '1.5x 强']],
  penalty: [[0.7, '0.7x 轻'], [0.5, '0.5x'], [0.3, '0.3x 严']],
};
const LOT_ICON_CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12 5 5 9-10"/></svg>';
function lotEl(id) { return document.getElementById(id); }

const FLAGSHIP_BUCKETS = ['pg-gemini-4-carbon', 'pg-gemini-4-neon', 'pg-gemini-3.1-pro-preview'];
function setLotMode(on) {
  const el = lotEl('lot_enabled');
  if (el) el.value = '1';
  if (!on) toast('固定直扣已下线，统一按四锅摇号');
  syncLotUi();
}
function setLotPreset(key, val) {
  const el = lotEl(LOT_FIELD[key]);
  if (el) el.value = String(val);
  syncLotUi();
}
function stepLotMinutes(delta) {
  const el = lotEl('lot_window_minutes');
  if (!el) return;
  el.value = String(Math.max(5, Math.min(180, (Number(el.value) || 30) + delta)));
  syncLotUi();
}
function renderLotPills(key) {
  const host = lotEl('lotPills_' + key);
  const field = lotEl(LOT_FIELD[key]);
  if (!host || !field) return;
  const cur = Number(field.value);
  host.innerHTML = LOT_PRESETS[key].map(([v, label]) =>
    `<button type="button" class="lot-pill${Math.abs(cur - v) < 1e-6 ? ' active' : ''}" onclick="setLotPreset('${key}', ${v})">${label}</button>`
  ).join('');
}

function lotNormTime(v) {
  const m = String(v || '').trim().match(/^([0-9]{1,2}):([0-9]{2})/);
  if (!m) return '';
  const h = Math.min(23, Number(m[1]));
  const mi = Math.min(59, Number(m[2]));
  return String(h).padStart(2, '0') + ':' + String(mi).padStart(2, '0');
}
function lotTimes() {
  const el = lotEl('lot_window_times_bjt');
  return String((el && el.value) || '').split(',').map(t => t.trim()).filter(Boolean);
}
function setLotTimes(arr) {
  const el = lotEl('lot_window_times_bjt');
  if (el) el.value = arr.join(',');
}
function renderLotTimeChips() {
  const host = lotEl('lotTimeChips');
  if (!host) return;
  const ts = lotTimes();
  host.innerHTML = ts.map((t, i) => {
    if (LOT_UI.editIdx === i) {
      return `<span class="lot-chip editing"><span>第${i + 1}锅</span><input type="time" id="lotTimeEdit" value="${escAttr(lotNormTime(t) || '12:00')}" onkeydown="if(event.key==='Enter'){event.preventDefault();commitLotTime(${i});}else if(event.key==='Escape'){cancelLotTimeEdit();}" /><button type="button" class="lot-chip-x" title="确定" aria-label="确定" onclick="commitLotTime(${i})">${LOT_ICON_CHECK}</button></span>`;
    }
    const only = ts.length <= 1;
    return `<span class="lot-chip"><button type="button" class="lot-chip-main" title="点击修改开窗时刻" onclick="editLotTime(${i})">第${i + 1}锅 <b>${escAttr(t)}</b></button><button type="button" class="lot-chip-x" title="${only ? '至少保留一锅' : '移除该锅'}" aria-label="移除第${i + 1}锅" ${only ? 'disabled' : ''} onclick="removeLotTime(${i})">&times;</button></span>`;
  }).join('');
  if (LOT_UI.editIdx >= 0) {
    const inp = lotEl('lotTimeEdit');
    if (inp) inp.focus();
  }
}
function editLotTime(i) { LOT_UI.editIdx = i; renderLotTimeChips(); }
function cancelLotTimeEdit() { LOT_UI.editIdx = -1; renderLotTimeChips(); }
function commitLotTime(i) {
  const inp = lotEl('lotTimeEdit');
  const v = lotNormTime(inp && inp.value);
  const ts = lotTimes();
  if (v && i >= 0 && i < ts.length) { ts[i] = v; setLotTimes(ts); }
  LOT_UI.editIdx = -1;
  renderLotTimeChips();
}
function removeLotTime(i) {
  const ts = lotTimes();
  if (ts.length <= 1) { toast('至少保留一锅'); return; }
  ts.splice(i, 1);
  setLotTimes(ts);
  LOT_UI.editIdx = -1;
  renderLotTimeChips();
}
function addLotTime() {
  const ts = lotTimes();
  const last = lotNormTime(ts[ts.length - 1]) || '11:00';
  const h = (Number(last.slice(0, 2)) + 1) % 24;
  ts.push(String(h).padStart(2, '0') + ':' + last.slice(3));
  setLotTimes(ts);
  LOT_UI.editIdx = ts.length - 1;
  renderLotTimeChips();
}
function applyLotTimePreset(str) {
  setLotTimes(String(str).split(','));
  LOT_UI.editIdx = -1;
  renderLotTimeChips();
}

function syncLotUi() {
  const enabledEl = lotEl('lot_enabled');
  const on = !enabledEl || enabledEl.value === '1';
  const a = lotEl('lotModeOnBtn');
  const b = lotEl('lotModeOffBtn');
  if (a) { a.classList.toggle('active', on); a.setAttribute('aria-pressed', on ? 'true' : 'false'); }
  if (b) { b.classList.toggle('active', !on); b.setAttribute('aria-pressed', on ? 'false' : 'true'); }
  const notice = lotEl('lotFixedNotice');
  if (notice) notice.classList.toggle('hidden', on);
  const params = lotEl('lotParamsSection');
  if (params) { params.classList.toggle('dim', !on); params.setAttribute('aria-disabled', on ? 'false' : 'true'); }
  Object.keys(LOT_PRESETS).forEach(renderLotPills);
  renderLotTimeChips();
}

function toggleLotBonusPicker(force) {
  LOT_UI.bonusOpen = typeof force === 'boolean' ? force : !LOT_UI.bonusOpen;
  const pk = lotEl('lotBonusPicker');
  if (pk) pk.classList.toggle('hidden', !LOT_UI.bonusOpen);
  const btn = lotEl('lotBonusBtn');
  if (btn) btn.setAttribute('aria-expanded', LOT_UI.bonusOpen ? 'true' : 'false');
}

async function lotWindowAction(idx, action) {
  if (action === 'settle_now' && !confirm(`确认立即截止第 ${idx} 锅报名并执行公平加权开奖？`)) return;
  try {
    const r = await api(`/__zy/admin/lottery/windows/${encodeURIComponent(idx)}/action`, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ action })
    });
    toast(r.message || (action === 'open_now' ? `已提前开放第 ${idx} 锅` : `第 ${idx} 锅已截止并完成开奖`));
    loadModelsTab();
  } catch (e) { toast(e.message); }
}
function toggleLotSeed(idx) {
  const key = String(idx);
  if (LOT_UI.seedOpen.has(key)) LOT_UI.seedOpen.delete(key); else LOT_UI.seedOpen.add(key);
  renderLotWindows();
}
function lotCopy(text, label) {
  const done = () => toast(label || '已复制');
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(() => toast('复制失败，请手动选择复制'));
  } else {
    toast('当前浏览器不支持自动复制，请手动选择复制');
  }
}
function renderLotWindows() {
  const grid = lotEl('lotAdminWindowsGrid');
  const lot = LOT_UI.lot;
  if (!grid || !lot) return;
  const wins = lot.windows || [];
  const apps = lot.today_applications || [];
  const grants = lot.today_grants || [];
  grid.innerHTML = wins.map(w => {
    const idx = Number(w.window_idx);
    const isOpen = w.state === 'open';
    const isSettled = Boolean(w.settled || w.state === 'settled');
    const stCls = isOpen ? 'b-primary' : (isSettled ? 'b-ok' : 'b-dim');
    const stTxt = isOpen ? '报名中' : (isSettled ? '已开奖' : '待开放');
    const title = w.is_bonus ? `加开锅 · ${w.label_bjt || ''}` : `第 ${idx} 锅 · ${w.label_bjt || ''}`;
    const sub = w.server_seed ? `种子 ${String(w.server_seed).slice(0, 10)}…` : (w.seed_hash ? `封印 ${String(w.seed_hash).slice(0, 10)}…` : '--');
    const expanded = isSettled && LOT_UI.seedOpen.has(String(idx));
    let act = '';
    if (isOpen) act = `<button type="button" class="btn btn-primary btn-sm" onclick="lotWindowAction(${idx}, 'settle_now')">立即截止开奖</button>`;
    else if (isSettled) act = `<button type="button" class="btn btn-ghost btn-sm" aria-expanded="${expanded}" onclick="toggleLotSeed(${idx})">${expanded ? '收起种子' : '开奖种子'}</button>`;
    else act = `<button type="button" class="btn btn-tonal btn-sm" onclick="lotWindowAction(${idx}, 'open_now')">立即提前开锅</button>`;
    let seedPanel = '';
    if (expanded) {
      const wApps = apps.filter(a => Number(a.window_idx) === idx);
      const applied = w.applied_count ?? w.applied ?? wApps.length;
      const won = w.won_count ?? w.won ?? wApps.filter(a => a.status === 'won').length;
      const granted = w.granted_total ?? w.granted ?? grants.filter(g => Number(g.window_idx) === idx).reduce((sum, g) => sum + Number(g.granted_quota || 0), 0);
      const row = (k, v, label) => v ? `<div class="lot-seed-row"><span class="k"><span>${k}</span><button type="button" class="lot-copy" data-v="${escAttr(v)}" onclick="lotCopy(this.dataset.v, '${label}')">复制</button></span><code class="mono">${escAttr(v)}</code></div>` : '';
      seedPanel = `<div class="lot-seed">
        ${row('公开种子 server_seed', w.server_seed || '', '已复制开奖种子')}
        ${row('种子封印 SHA-256', w.seed_hash || '', '已复制种子封印')}
        ${(!w.server_seed && !w.seed_hash) ? '<span class="muted" style="font-size:0.72rem;">本锅未返回种子数据</span>' : ''}
        <div class="lot-seed-sum">
          <div><b>${Number(applied) || 0}</b><span>报名</span></div>
          <div><b>${Number(won) || 0}</b><span>中签</span></div>
          <div><b>${Number(granted) || 0}</b><span>发放额度</span></div>
        </div>
      </div>`;
    }
    return `<div class="kpi lot-win${isOpen ? ' open' : ''}">
      <div class="lbl"><span class="kpi-title">${escAttr(title)}</span></div>
      <div class="val" style="font-size:0.95rem;"><span class="badge ${stCls}">${stTxt}</span></div>
      <div class="kpi-sub mono" title="${escAttr(w.server_seed || w.seed_hash || '')}">${escAttr(sub)}</div>
      <div class="kpi-act">${act}</div>
      ${seedPanel}
    </div>`;
  }).join('');
}

function renderAdminLotteryPanel(lot) {
  if (!lot) return;
  const cfg = lot.config || {};
  document.getElementById('lot_enabled').value = cfg.enabled ? '1' : '0';
  document.getElementById('lot_window_times_bjt').value = cfg.window_times_bjt || '16:00,20:00,00:00,10:00';
  document.getElementById('lot_window_minutes').value = cfg.window_minutes ?? 30;
  document.getElementById('lot_pool_safety_ratio').value = cfg.pool_safety_ratio ?? 1.0;
  document.getElementById('lot_weight_alpha').value = cfg.weight_alpha ?? 1.2;
  document.getElementById('lot_pity_multiplier').value = cfg.pity_multiplier ?? 1.25;
  document.getElementById('lot_penalty_factor').value = cfg.penalty_factor ?? 0.5;
  LOT_UI.lot = lot;
  LOT_UI.editIdx = -1;
  syncLotUi();

  const openW = lot.current_open_window;
  const nextW = lot.next_window;
  const settleBtn = document.getElementById('lotSettleBtn');
  const settleHint = document.getElementById('lotSettleHint');
  if (settleBtn) {
    settleBtn.disabled = !openW;
    settleBtn.title = openW ? `提前截止第 ${openW.window_idx} 锅并立即开奖` : '当前无正在报名的锅次';
  }
  if (settleHint) settleHint.classList.toggle('hidden', Boolean(openW));
  document.getElementById('lotAdminStatusSummary').textContent = openW
    ? `当前开窗：第 ${openW.window_idx} 锅 (${openW.label_bjt}) · 剩余 ${Math.ceil((openW.remaining_seconds || 0) / 60)} 分钟`
    : (nextW ? `下一锅：第 ${nextW.window_idx} 锅 (${nextW.label_bjt})` : `今日全部已开奖 (北京时间 ${lot.bjt_date || fmtBjtDate()})`);

  renderLotWindows();

  const apps = lot.today_applications || [];
  const grants = lot.today_grants || [];
  document.getElementById('lotActivityCounts').textContent = `${apps.length} 报名 · ${grants.length} 中签`;
  const appStMap = { pending: ['b-primary', '待开奖'], won: ['b-ok', '已中签'], lost: ['b-dim', '未中签'], cancelled: ['b-dim', '已撤回'], disqualified: ['b-err', '取消资格'] };
  const lotName = x => escAttr(x.global_name || x.username || '成员');
  document.getElementById('lotAppsTable').innerHTML =
    '<colgroup><col style="width:11%" /><col style="width:21%" /><col style="width:22%" /><col style="width:11%" /><col style="width:11%" /><col style="width:11%" /><col style="width:13%" /></colgroup>' +
    '<thead><tr><th class="tc">锅次</th><th class="tc">成员</th><th class="tc">模型</th><th class="tc">申请量</th><th class="tc">权重</th><th class="tc">中签量</th><th class="tc">状态</th></tr></thead><tbody>' +
    (apps.map(a => {
      const [cls, txt] = appStMap[a.status] || ['b-dim', String(a.status || '--')];
      const wVal = Number(a.final_weight || a.weight_preview || 0).toFixed(3);
      return `<tr>
        <td class="tc nowrap"><span class="badge b-dim">第${escAttr(a.window_idx)}锅</span></td>
        <td class="tc"><b>${lotName(a)}</b></td>
        <td class="tc nowrap"><span class="badge b-primary mono">${escAttr(a.bucket_id || '--')}</span></td>
        <td class="tc tnum nowrap">${escAttr(Number(a.requested_quota) || 0)}</td>
        <td class="tc tnum nowrap">${escAttr(wVal)}</td>
        <td class="tc tnum nowrap"><b>${escAttr(Number(a.granted_quota) || 0)}</b></td>
        <td class="tc nowrap"><span class="badge ${cls}">${escAttr(txt)}</span></td>
      </tr>`;
    }).join('') || '<tr><td colspan="7" class="muted tc">今日暂无报名记录</td></tr>') + '</tbody>';

  const grantStMap = { active: ['b-ok', '生效中'], expired: ['b-dim', '已过期'], revoked: ['b-err', '已吊销'], returned: ['b-dim', '已退回'], exhausted: ['b-dim', '已用完'] };
  document.getElementById('lotGrantsTable').innerHTML =
    '<colgroup><col style="width:11%" /><col style="width:21%" /><col style="width:22%" /><col style="width:13%" /><col style="width:10%" /><col style="width:10%" /><col style="width:13%" /></colgroup>' +
    '<thead><tr><th class="tc">锅次</th><th class="tc">成员</th><th class="tc">模型</th><th class="tc">已用 / 发放</th><th class="tc">退回</th><th class="tc">水字告警</th><th class="tc">状态</th></tr></thead><tbody>' +
    (grants.map(g => {
      const [gCls, gTxt] = grantStMap[g.status] || ['b-dim', String(g.status || '--')];
      const junk = Number(g.junk_strikes) || 0;
      return `<tr>
      <td class="tc nowrap"><span class="badge b-dim">${Number(g.window_idx) > 0 ? '第' + escAttr(g.window_idx) + '锅' : '直发'}</span></td>
      <td class="tc"><b>${lotName(g)}</b></td>
      <td class="tc nowrap"><span class="badge b-primary mono">${escAttr(g.bucket_id || '--')}</span></td>
      <td class="tc tnum nowrap">${escAttr(Number(g.used_valid) || 0)} / ${escAttr(Number(g.granted_quota) || 0)}</td>
      <td class="tc tnum nowrap">${escAttr(Number(g.returned_quota) || 0)}</td>
      <td class="tc tnum nowrap">${junk > 0 ? `<span class="badge b-err">${junk}</span>` : '<span class="muted">0</span>'}</td>
      <td class="tc nowrap"><span class="badge ${gCls}">${escAttr(gTxt)}</span></td>
    </tr>`;
    }).join('') || '<tr><td colspan="7" class="muted tc">今日暂无饭票发放记录</td></tr>') + '</tbody>';
}

async function saveLotteryConfig() {
  const payload = {
    enabled: document.getElementById('lot_enabled').value === '1',
    window_times_bjt: document.getElementById('lot_window_times_bjt').value.trim(),
    window_minutes: Number(document.getElementById('lot_window_minutes').value || 30),
    pool_safety_ratio: Number(document.getElementById('lot_pool_safety_ratio').value || 1.0),
    weight_alpha: Number(document.getElementById('lot_weight_alpha').value || 1.2),
    pity_multiplier: Number(document.getElementById('lot_pity_multiplier').value || 1.25),
    penalty_factor: Number(document.getElementById('lot_penalty_factor').value || 0.5),
  };
  try {
    const r = await api('/__zy/admin/lottery/config', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    toast('已保存四锅抽签配置');
    if (r.activity) renderAdminLotteryPanel(r.activity);
    else loadModelsTab();
  } catch (e) { toast(e.message); }
}

async function openBonusLotteryWindow(mins) {
  const duration_minutes = Math.max(5, Math.min(180, Number(mins) || 30));
  toggleLotBonusPicker(false);
  try {
    const r = await api('/__zy/admin/lottery/bonus-window', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ duration_minutes, label: '临时加开' })
    });
    toast(r.message || `已临时加开 ${duration_minutes} 分钟摇号窗口`);
    loadModelsTab();
  } catch (e) { toast(e.message); }
}

async function settleLotteryNow() {
  const btn = document.getElementById('lotSettleBtn');
  if (btn && btn.disabled) { toast('当前无正在报名的锅次'); return; }
  if (!confirm('确认提前截止当前开窗并立即执行公平加权开奖？')) return;
  try {
    const r = await api('/__zy/admin/lottery/settle-now', { method: 'POST' });
    toast(r.message || '已提前截止并完成开奖');
    loadModelsTab();
  } catch (e) { toast(e.message); }
}

function openGrantDirectModal() {
  const sel = document.getElementById('gdBucketId');
  const gdList = (window._BUCKETS || []).length ? window._BUCKETS : FLAGSHIP_BUCKETS.map(id => ({ id }));
  sel.innerHTML = gdList.map(b =>
    `<option value="${escAttr(b.id)}">${escAttr(b.display_name || b.id)}</option>`
  ).join('');
  document.getElementById('gdDiscordId').value = '';
  document.getElementById('gdQuota').value = '20';
  openModal('modalGrantDirect');
}

async function submitGrantDirect() {
  const discord_id = document.getElementById('gdDiscordId').value.trim();
  const bucket_id = document.getElementById('gdBucketId').value;
  const quota = Number(document.getElementById('gdQuota').value || 20);
  if (!discord_id || !bucket_id) return toast('请填写 Discord ID 并选择模型池');
  try {
    await api('/__zy/admin/lottery/grant-direct', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ discord_id, bucket_id, quota })
    });
    toast(`已向 ${discord_id} 直发 ${bucket_id} (${quota} 次)`);
    closeModal('modalGrantDirect');
    loadModelsTab();
  } catch (e) { toast(e.message); }
}

/* --- 模型池卡片：纯展示 + 点选唤醒底部操作栏 --- */
let BUCKET_SEL = '';
function sortFlagshipFirst(list) {
  const arr = Array.isArray(list) ? list.slice() : [];
  const rank = id => { const i = FLAGSHIP_BUCKETS.indexOf(String(id || '')); return i < 0 ? FLAGSHIP_BUCKETS.length : i; };
  return arr.map((b, i) => ({ b, i })).sort((x, y) => (rank(x.b.id) - rank(y.b.id)) || (x.i - y.i)).map(x => x.b);
}
function renderBucketsGrid() {
  const grid = document.getElementById('bucketsGrid');
  if (!grid) return;
  const buckets = window._BUCKETS || [];
  const lotPoolMap = window._LOT_POOL_MAP || {};
  if (!buckets.some(b => String(b.id) === BUCKET_SEL)) BUCKET_SEL = '';
  grid.innerHTML = buckets.map(b => {
    const id = String(b.id || '');
    const fullTitle = b.display_name || id;
    const shortTitle = shortBucketTitle(b.display_name, id);
    const minC = b.min_claim ?? 10;
    const maxC = b.max_claim ?? 30;
    const ov = b.daily_pool_override ?? -1;
    const lp = lotPoolMap[id] || null;
    const poolText = ov >= 0 ? `每日总池 ${ov}（手动）` : (lp && lp.daily_pool_total != null ? `每日总池 ${lp.daily_pool_total}` : '每日总池 自动 100%');
    const patterns = (b.match_patterns || []).join(', ') || id;
    const on = id === BUCKET_SEL;
    const flag = FLAGSHIP_BUCKETS.includes(id) ? '<span class="badge b-primary">旗舰</span>' : '';
    return `<div class="kpi bucket-card${on ? ' selected' : ''}" data-bucket-id="${escAttr(id)}" tabindex="0" role="option" aria-selected="${on}" title="${escAttr(fullTitle + ' · 匹配 ' + patterns)}">
      <div class="lbl"><span class="kpi-title">${escAttr(shortTitle)}</span>${flag}</div>
      <div class="val">${escAttr(minC)}~${escAttr(maxC)}<span class="val-unit">次起申</span></div>
      <div class="kpi-sub">${escAttr(poolText)}</div>
      <div class="kpi-sub mono">${escAttr(id)}</div>
    </div>`;
  }).join('') || '<div class="muted tc" style="grid-column:1/-1;padding:12px 0;">暂无模型池</div>';
  syncBucketActionBar();
}
function syncBucketActionBar() {
  const b = (window._BUCKETS || []).find(x => String(x.id) === BUCKET_SEL) || null;
  document.querySelectorAll('#bucketsGrid .bucket-card[data-bucket-id]').forEach(el => {
    const on = !!b && el.getAttribute('data-bucket-id') === BUCKET_SEL;
    el.classList.toggle('selected', on);
    el.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const bar = document.getElementById('bucketActionBar');
  if (bar) bar.classList.toggle('active', !!b);
  const txt = document.getElementById('bucketSelText');
  if (txt) {
    txt.classList.toggle('hidden', !b);
    txt.innerHTML = b ? `已选 <b>${escAttr(b.display_name || b.id)}</b>` : '';
  }
  const btn = document.getElementById('bucketEditBtn');
  if (btn) btn.disabled = !b;
}
function editSelectedBucket() {
  const b = (window._BUCKETS || []).find(x => String(x.id) === BUCKET_SEL);
  if (b) editBucket(b);
}
(function bindBucketsGrid() {
  const grid = document.getElementById('bucketsGrid');
  if (!grid) return;
  const pick = el => {
    const id = el.getAttribute('data-bucket-id') || '';
    BUCKET_SEL = BUCKET_SEL === id ? '' : id;
    syncBucketActionBar();
  };
  grid.addEventListener('click', e => {
    const el = e.target && e.target.closest ? e.target.closest('.bucket-card[data-bucket-id]') : null;
    if (el) pick(el);
  });
  grid.addEventListener('keydown', e => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const el = e.target && e.target.closest ? e.target.closest('.bucket-card[data-bucket-id]') : null;
    if (el && e.target === el) { e.preventDefault(); pick(el); }
  });
})();

async function loadModelsTab() {
  try {
    const [d, upRes, lotRes] = await Promise.all([
      api('/__zy/admin/tier-reference'),
      api('/__zy/admin/upstreams').catch(() => ({ upstreams: [] })),
      api('/__zy/admin/lottery/overview').catch(() => null),
    ]);
    window._BUCKETS = d.buckets || [];
    renderAdminLotteryPanel(lotRes);
    const lotPoolMap = {};
    if (lotRes && Array.isArray(lotRes.pools)) {
      lotRes.pools.forEach(p => { if (p && p.id) lotPoolMap[p.id] = p; });
    }
    window._BUCKETS = sortFlagshipFirst(window._BUCKETS);
    window._LOT_POOL_MAP = lotPoolMap;
    renderBucketsGrid();

    const cntBadge = document.getElementById('liveModelCountBadge');
    if (d.live_model_count > 0) {
      cntBadge.textContent = `AI Studio 实时同步 (${d.live_model_count} 个在线模型)`;
      cntBadge.className = 'badge b-primary';
    } else {
      cntBadge.textContent = '配置基准表';
      cntBadge.className = 'badge b-dim';
    }
    window._TIER_REF_DATA = d;
    renderTierQuotaPanel(d);

    renderUpstreamsList(upRes.upstreams || []);
  } catch (e) { toast(e.message); }
}
let _TQ_TIER = 'pro';
let _TQ_EXPANDED = new Set();
function setTierRefTab(tier) {
  _TQ_TIER = ['free', 'pro', 'ultra'].includes(tier) ? tier : 'pro';
  [['tqSegFree', 'free'], ['tqSegPro', 'pro'], ['tqSegUltra', 'ultra']].forEach(([id, k]) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.toggle('active', k === _TQ_TIER);
    el.setAttribute('aria-selected', k === _TQ_TIER ? 'true' : 'false');
  });
  if (window._TIER_REF_DATA) renderTierQuotaPanel(window._TIER_REF_DATA);
}
function toggleTqExpand(id) {
  if (_TQ_EXPANDED.has(id)) _TQ_EXPANDED.delete(id);
  else _TQ_EXPANDED.add(id);
  if (window._TIER_REF_DATA) renderTierQuotaPanel(window._TIER_REF_DATA);
}
function fmtTierQuotaVal(r, tier) {
  const obj = r && r.tiers && (r.tiers[tier] ?? r.tiers[tier.toUpperCase()] ?? r.tiers[tier[0].toUpperCase() + tier.slice(1)]);
  if (obj != null) {
    if (typeof obj === 'object') {
      if (obj.supported === false) return { text: '不可用', na: true };
      const lim = obj.limit ?? obj.requests ?? obj.daily_requests;
      const tok = obj.token_limit ?? obj.tokens ?? obj.daily_tokens;
      if (lim == null && tok == null) {
        const s = String(obj.text || obj.label || '').trim();
        return s ? { text: s, na: s === '—' || s === '-' || s === '不可用' } : { text: '未知', na: true };
      }
      const parts = [];
      if (lim != null) parts.push(`次数 ${Number(lim).toLocaleString()}`);
      if (tok != null) parts.push(`Token ${Number(tok).toLocaleString()}`);
      return { text: parts.join(' · '), na: false };
    }
    const s = String(obj).trim();
    if (!s || s === '—' || s === '-') return { text: '不可用', na: true };
    return { text: s, na: false };
  }
  const raw = String((r && r[tier]) ?? '').trim();
  if (!raw || raw === '—' || raw === '-') return { text: '不可用', na: true };
  if (/未知|unknown/i.test(raw)) return { text: '未知', na: true };
  const m = raw.match(/(\d+)\s*次\s*\/\s*([\d.]+\s*[KMGT]?)\s*tok/i);
  if (m) return { text: `次数 ${m[1]} · Token ${m[2]}`, na: false };
  return { text: raw, na: false };
}
function renderTierQuotaPanel(d) {
  const rows = (d && Array.isArray(d.reference_rows)) ? d.reference_rows : [];
  const cntEl = document.getElementById('tqPoolStat');
  const subEl = document.getElementById('tqSubHead');
  const listEl = document.getElementById('tierRefTable');
  const tierLabel = _TQ_TIER === 'ultra' ? 'Ultra' : (_TQ_TIER === 'free' ? 'Free' : 'Pro');
  const rawCounts = (d && d.account_tier_counts) || {};
  const parts = [];
  for (const [k, label] of [['ultra', 'Ultra'], ['pro', 'Pro'], ['free', 'Free']]) {
    const n = Number(rawCounts[k] ?? rawCounts[label] ?? rawCounts[k.toUpperCase()] ?? 0);
    if (n > 0) parts.push(`${label} ×${n}`);
  }
  if (cntEl) cntEl.textContent = parts.length ? `当前号池：${parts.join(' · ')}` : '当前号池：暂无启用账号';
  if (subEl) subEl.textContent = `${tierLabel} · ${rows.length} 个模型`;
  if (!listEl) return;
  if (!rows.length) {
    listEl.innerHTML = `<div class="muted tc" style="padding:18px 10px;">暂无模型配额基准</div>`;
    return;
  }
  listEl.innerHTML = rows.map(r => {
    const id = String(r.model_id || r.family || '');
    const exp = _TQ_EXPANDED.has(id);
    const cur = fmtTierQuotaVal(r, _TQ_TIER);
    const fVal = fmtTierQuotaVal(r, 'free').text;
    const pVal = fmtTierQuotaVal(r, 'pro').text;
    const uVal = fmtTierQuotaVal(r, 'ultra').text;
    const dotCls = r.live_discovered === false ? 'tq-dot off' : 'tq-dot';
    return `<div class="tq-item${exp ? ' expanded' : ''}">
      <button type="button" class="tq-row-btn" onclick="toggleTqExpand('${escAttr(id)}')" aria-expanded="${exp ? 'true' : 'false'}">
        <div class="tq-main">
          <div class="tq-name-line">
            <span class="${dotCls}" title="${r.live_discovered === false ? '未在线发现' : '在线'}"></span>
            <span class="tq-name mono" title="${escAttr(id)}">${escAttr(id)}</span>
          </div>
          <div class="tq-val${cur.na ? ' na' : ''}">${escAttr(cur.text)}</div>
        </div>
        <svg class="tq-arrow" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>
      </button>
      <div class="tq-detail">
        <div class="tq-meta-line">
          <span>思考档位：<b>${escAttr(r.thinking_levels || '--')}</b></span>
          ${r.upstream_id ? `<span>上游 ID：<b class="mono">${escAttr(r.upstream_id)}</b></span>` : ''}
          ${r.min_tier ? `<span>最低门槛：<b>${escAttr(r.min_tier)}</b></span>` : ''}
        </div>
        <div class="tq-tier-grid">
          <div class="tq-tier-box"><div class="k">Free</div><div class="v">${escAttr(fVal)}</div></div>
          <div class="tq-tier-box"><div class="k">Pro</div><div class="v">${escAttr(pVal)}</div></div>
          <div class="tq-tier-box"><div class="k">Ultra</div><div class="v">${escAttr(uVal)}</div></div>
        </div>
      </div>
    </div>`;
  }).join('');
}
let UPSTREAM_SEL = '';
let UPSTREAM_BUSY = false;
function renderUpstreamsList(list) {
  list = Array.isArray(list) ? list : [];
  window._UPSTREAMS = list;
  const box = document.getElementById('upstreamsBox');
  if (!box) return;
  if (!list.some(u => String(u.id) === UPSTREAM_SEL)) UPSTREAM_SEL = '';
  if (!list.length) {
    box.innerHTML = '<div class="muted tc">当前使用主账号池供电；如需接入 Claude Code OAuth、官方 API Key 或外部 OpenAI 兼容中转上游，点击右上角「新增上游」即可配置。</div>';
    syncUpstreamActionBar();
    return;
  }
  const scopeMap = { public: ['b-ok', '全站公开'], whitelist: ['b-info', '白名单'], admin_only: ['b-warn', '仅管理员'] };
  const outMap = { direct: ['b-dim', 'VPS直连'], flclash: ['b-primary', 'FlClash锁IP'], custom_proxy: ['b-info', '自定义代理'] };
  box.innerHTML = list.map(u => {
    const id = String(u.id || '');
    const mCount = Array.isArray(u.models) ? u.models.length : (Number(u.model_count) || 0);
    const [scCls, scTxt] = scopeMap[u.access_scope || 'public'] || ['b-dim', String(u.access_scope || 'public')];
    const [obCls, obTxt] = outMap[u.outbound_mode || 'direct'] || ['b-dim', String(u.outbound_mode || 'direct')];
    const interval = Number(u.min_interval_sec || 0);
    const on = id === UPSTREAM_SEL;
    return `<div class="up-row${on ? ' selected' : ''}" data-up-id="${escAttr(id)}" tabindex="0" role="option" aria-selected="${on}">
      <div class="up-main">
        <div class="row-flex" style="gap:6px;">
          <b>${escAttr(u.name || id)}</b>
          <span class="badge ${u.enabled ? 'b-ok' : 'b-dim'}">${u.enabled ? '已启用' : '已停用'}</span>
          <span class="badge b-primary mono">${escAttr(u.prefix || '')}*</span>
          <span class="badge b-dim tnum">${escAttr(mCount)} 模型 · 并发 ${escAttr(Number(u.max_concurrency) || 1)}${interval > 0 ? ` · 冷却 ${escAttr(interval)}s` : ''}</span>
          <span class="badge ${scCls}">${escAttr(scTxt)}</span>
          <span class="badge ${obCls}">${escAttr(obTxt)}${u.outbound_mode === 'flclash' && u.flclash_group ? ' · ' + escAttr(u.flclash_group) : ''}</span>
        </div>
        <div class="muted mono up-url" title="${escAttr(u.base_url || '')}">${escAttr(u.base_url || '')}</div>
        ${u.protection_note ? `<div class="muted up-note"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>${escAttr(u.protection_note)}</div>` : ''}
      </div>
    </div>`;
  }).join('');
  syncUpstreamActionBar();
}
function syncUpstreamActionBar() {
  const u = (window._UPSTREAMS || []).find(x => String(x.id) === UPSTREAM_SEL) || null;
  document.querySelectorAll('#upstreamsBox .up-row[data-up-id]').forEach(el => {
    const on = !!u && el.getAttribute('data-up-id') === UPSTREAM_SEL;
    el.classList.toggle('selected', on);
    el.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const bar = document.getElementById('upstreamActionBar');
  if (bar) bar.classList.toggle('active', !!u);
  const txt = document.getElementById('upstreamSelText');
  if (txt) {
    txt.classList.toggle('hidden', !u);
    txt.innerHTML = u ? `已选 <b>${escAttr(u.name || u.id)}</b>` : '';
  }
  document.querySelectorAll('#upstreamActionBar [data-up-act]').forEach(b => { b.disabled = !u || UPSTREAM_BUSY; });
  const tg = document.getElementById('upToggleBtn');
  if (tg) tg.textContent = u ? (u.enabled ? '停用上游' : '启用上游') : '启用或停用';
}
(function bindUpstreams() {
  const box = document.getElementById('upstreamsBox');
  if (box) {
    const pick = el => {
      const id = el.getAttribute('data-up-id') || '';
      UPSTREAM_SEL = UPSTREAM_SEL === id ? '' : id;
      syncUpstreamActionBar();
    };
    box.addEventListener('click', e => {
      const el = e.target && e.target.closest ? e.target.closest('.up-row[data-up-id]') : null;
      if (el) pick(el);
    });
    box.addEventListener('keydown', e => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      const el = e.target && e.target.closest ? e.target.closest('.up-row[data-up-id]') : null;
      if (el && e.target === el) { e.preventDefault(); pick(el); }
    });
  }
  const bar = document.getElementById('upstreamActionBar');
  if (bar) bar.addEventListener('click', async e => {
    const b = e.target && e.target.closest ? e.target.closest('[data-up-act]') : null;
    if (!b || b.disabled || UPSTREAM_BUSY) return;
    const u = (window._UPSTREAMS || []).find(x => String(x.id) === UPSTREAM_SEL);
    if (!u) return;
    const act = b.getAttribute('data-up-act');
    if (act === 'edit') { openUpstreamModal(u); return; }
    UPSTREAM_BUSY = true;
    syncUpstreamActionBar();
    try {
      if (act === 'refresh') await refreshUpstream(String(u.id));
      else if (act === 'toggle') await toggleUpstream(String(u.id), !u.enabled);
      else if (act === 'delete') await deleteUpstream(String(u.id));
    } finally { UPSTREAM_BUSY = false; syncUpstreamActionBar(); }
  });
})();
function syncUpstreamFormFields() {
  const scope = document.getElementById('upAccessScope').value;
  const outMode = document.getElementById('upOutboundMode').value;
  document.getElementById('upWhitelistWrap').classList.toggle('hidden', scope !== 'whitelist');
  document.getElementById('upFlclashGrpWrap').classList.toggle('hidden', outMode !== 'flclash');
  document.getElementById('upCustomProxyWrap').classList.toggle('hidden', outMode !== 'custom_proxy');
}
function applyClaudeOAuthPreset() {
  document.getElementById('upName').value = 'Claude Code OAuth';
  document.getElementById('upPrefix').value = 'claude-';
  document.getElementById('upMaxConc').value = '1';
  document.getElementById('upMinInterval').value = '15';
  document.getElementById('upAccessScope').value = 'admin_only';
  document.getElementById('upOutboundMode').value = 'flclash';
  document.getElementById('upProtectionNote').value = '单并发 + 15s 间隔冷却 + 固定纯净节点防跳 IP';
  syncUpstreamFormFields();
  toast('已填入 Claude Code OAuth 防封保护预设，请补充 Base URL、Token 与锁定策略组');
}
async function populateFcGroupDatalist() {
  const dl = document.getElementById('fcGroupsDatalist');
  if (!dl) return;
  let groups = (window._FL_STATE.data && window._FL_STATE.data.groups) || [];
  if (!groups.length) {
    try {
      const st = await api('/__zy/admin/mihomo/status');
      window._FL_STATE.data = st;
      groups = st.groups || [];
    } catch {}
  }
  dl.innerHTML = groups.map(g => `<option value="${escAttr(g.name)}">${escAttr(g.type || '')}</option>`).join('');
}
function openUpstreamModal(u = null) {
  document.getElementById('upId').value = u ? (u.id || '') : '';
  document.getElementById('upModalTitle').textContent = u ? '编辑独立上游' : '新增独立上游';
  document.getElementById('upName').value = u ? (u.name || '') : '';
  document.getElementById('upPrefix').value = u ? (u.prefix || '') : 'bonus-';
  document.getElementById('upBaseUrl').value = u ? (u.base_url || '') : '';
  document.getElementById('upApiKey').value = '';
  document.getElementById('upApiKey').placeholder = u ? '留空保持原 API Key / Token 不变' : 'sk-... 或 OAuth Token';
  document.getElementById('upMaxConc').value = u ? (u.max_concurrency ?? 1) : 1;
  document.getElementById('upMinInterval').value = u ? (u.min_interval_sec ?? 0) : 0;
  document.getElementById('upAccessScope').value = u ? (u.access_scope || 'public') : 'public';
  const wl = u && u.whitelist_discord_ids;
  document.getElementById('upWhitelistIds').value = Array.isArray(wl) ? wl.join(', ') : (wl || '');
  document.getElementById('upOutboundMode').value = u ? (u.outbound_mode || 'direct') : 'direct';
  document.getElementById('upFlclashGroup').value = u ? (u.flclash_group || '') : '';
  document.getElementById('upCustomProxyUrl').value = u ? (u.custom_proxy_url || '') : '';
  document.getElementById('upProtectionNote').value = u ? (u.protection_note || '') : '';
  syncUpstreamFormFields();
  populateFcGroupDatalist();
  openModal('modalUpstream');
}
async function saveUpstream() {
  const id = document.getElementById('upId').value.trim();
  const name = document.getElementById('upName').value.trim();
  const prefix = document.getElementById('upPrefix').value.trim();
  const base_url = document.getElementById('upBaseUrl').value.trim();
  const api_key = document.getElementById('upApiKey').value.trim();
  const max_concurrency = Math.max(1, Number(document.getElementById('upMaxConc').value || 1));
  const min_interval_sec = Math.max(0, Number(document.getElementById('upMinInterval').value || 0));
  const access_scope = document.getElementById('upAccessScope').value;
  const whitelist_discord_ids = document.getElementById('upWhitelistIds').value.split(/[\s,]+/).map(s => s.trim()).filter(Boolean);
  const outbound_mode = document.getElementById('upOutboundMode').value;
  const flclash_group = document.getElementById('upFlclashGroup').value.trim();
  const custom_proxy_url = document.getElementById('upCustomProxyUrl').value.trim();
  const protection_note = document.getElementById('upProtectionNote').value.trim();
  if (!prefix || !base_url) return toast('请填写模型前缀与 Base URL');
  const payload = {
    name: name || prefix, prefix, base_url, max_concurrency, min_interval_sec,
    access_scope, whitelist_discord_ids, outbound_mode, flclash_group, custom_proxy_url, protection_note,
  };
  if (api_key || !id) payload.api_key = api_key;
  try {
    const url = id ? `/__zy/admin/upstreams/${encodeURIComponent(id)}` : '/__zy/admin/upstreams';
    const r = await api(url, {
      method: id ? 'PUT' : 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    renderUpstreamsList(r.upstreams || []);
    closeModal('modalUpstream');
    toast(id ? '已更新独立上游' : '已添加独立上游');
  } catch (e) { toast(e.message); }
}
async function toggleUpstream(id, enabled) {
  try {
    const r = await api(`/__zy/admin/upstreams/${encodeURIComponent(id)}`, {
      method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ enabled })
    });
    renderUpstreamsList(r.upstreams || []);
  } catch (e) { toast(e.message); }
}
async function refreshUpstream(id) {
  toast('正在拉取该上游模型列表...');
  try {
    const r = await api(`/__zy/admin/upstreams/${encodeURIComponent(id)}/refresh`, { method: 'POST' });
    if (r.upstreams) renderUpstreamsList(r.upstreams);
    else loadModelsTab();
    toast(r.ok === false ? ('拉取失败: ' + (r.error || '')) : '已同步上游模型');
  } catch (e) { toast(e.message); }
}
async function deleteUpstream(id) {
  if (!confirm('确认删除该独立上游？')) return;
  try {
    const r = await api(`/__zy/admin/upstreams/${encodeURIComponent(id)}`, { method: 'DELETE' });
    renderUpstreamsList(r.upstreams || []);
    toast('已删除');
  } catch (e) { toast(e.message); }
}

function editBucket(b) {
  document.getElementById('bkId').value = b.id || '';
  document.getElementById('bkName').value = b.display_name || '';
  document.getElementById('bkMinClaim').value = b.min_claim ?? 10;
  document.getElementById('bkMaxClaim').value = b.max_claim ?? 30;
  document.getElementById('bkPoolOverride').value = b.daily_pool_override ?? -1;
  document.getElementById('bkLimit').value = b.default_daily_limit ?? 25;
  document.getElementById('bkPatterns').value = (b.match_patterns || []).join(', ');
  openModal('modalBucket');
}
async function saveBucket() {
  const id = document.getElementById('bkId').value.trim();
  const display_name = document.getElementById('bkName').value.trim() || id;
  const min_claim = Math.max(1, Number(document.getElementById('bkMinClaim').value || 10));
  const max_claim = Math.max(min_claim, Number(document.getElementById('bkMaxClaim').value || 30));
  const daily_pool_override = Number(document.getElementById('bkPoolOverride').value ?? -1);
  const default_daily_limit = Number(document.getElementById('bkLimit').value);
  const match_patterns = document.getElementById('bkPatterns').value.split(',').map(s => s.trim()).filter(Boolean);
  if (!id) return toast('请输入桶 ID');
  try {
    await api('/__zy/admin/buckets', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ id, display_name, min_claim, max_claim, daily_pool_override, default_daily_limit, match_patterns })
    });
    toast('已更新模型池 ' + id);
    closeModal('modalBucket');
    loadModelsTab();
  } catch (e) { toast(e.message); }
}

