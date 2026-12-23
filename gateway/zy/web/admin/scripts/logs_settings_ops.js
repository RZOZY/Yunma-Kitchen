/* ==================== 6.5. 用户审计（申诉工单 + 违规调控） ==================== */
let SEC_PENALIZED = new Map();
let SEC_PEN_SEL = '';
let SEC_BUSY = false;
/* 头像 URL 白名单：https://、站内绝对路径、data:image/(svg+xml|webp|png|jpeg)（沙盒假人） */
function admSafeAvatar(url) {
  const u = String(url || '').trim();
  if (/^https:\/\//i.test(u)) return u;
  /* 站内相对路径：拒绝协议相对 // 与浏览器会当作 // 处理的反斜杠变体 */
  if (u.startsWith('/') && !u.startsWith('//') && !u.includes('\\')) return u;
  if (/^data:image\/(?:svg\+xml|webp|png|jpeg)[;,]/i.test(u)) return u;
  return '';
}
function admAvatarHtml(u, name) {
  const url = admSafeAvatar(u && u.avatar_url);
  const nm = String(name || (u && (u.global_name || u.username)) || '成员');
  const inner = url
    ? `<img src="${escAttr(url)}" alt="" loading="lazy" referrerpolicy="no-referrer" />`
    : escAttr(nm.slice(0, 1).toUpperCase());
  return `<span class="du-avatar">${inner}</span>`;
}
function admMemberHtml(u, name, extraCls) {
  const nm = String(name || (u && (u.global_name || u.username)) || '成员');
  return `<div class="du-member${extraCls ? ' ' + extraCls : ''}">${admAvatarHtml(u, nm)}<span class="du-member-name" title="${escAttr(nm)}">${escAttr(nm)}</span></div>`;
}
function secAvatarHtml(u) {
  return admMemberHtml(u, String(u.global_name || u.username || '成员'));
}
async function loadSecurityTab() {
  try {
    const d = await api('/__zy/admin/model-security');
    const selSt = document.getElementById('appealFilterSel') ? document.getElementById('appealFilterSel').value : 'pending';
    if (selSt === 'pending' && Array.isArray(d.pending_appeals)) renderAppealsList(d.pending_appeals);
    else await loadAppealsList();
    renderPenalizedTable(d.penalized_users || []);
  } catch (e) { toast(e.message); }
}
function renderPenalizedTable(list) {
  SEC_PENALIZED = new Map(list.map(u => [String(u.discord_id), u]));
  if (!SEC_PENALIZED.has(SEC_PEN_SEL)) SEC_PEN_SEL = '';
  const rows = list.map(u => {
    const did = String(u.discord_id);
    const on = did === SEC_PEN_SEL;
    const stacks = Number(u.penalty_stacks || 0);
    return `<tr class="sec-row${on ? ' selected' : ''}" data-did="${escAttr(did)}" aria-selected="${on}">
      <td>${secAvatarHtml(u)}</td>
      <td class="tnum nowrap"><span class="badge ${stacks >= 3 ? 'b-err' : 'b-warn'}">${stacks} 层</span></td>
      <td class="nowrap">${u.application_frozen ? '<span class="badge b-err">已冻结</span>' : '<span class="badge b-ok">开放</span>'}</td>
      <td class="muted" style="font-size:0.78rem;">${escAttr(u.freeze_reason || '--')}</td>
    </tr>`;
  }).join('');
  document.getElementById('secPenalizedTable').innerHTML =
    '<colgroup><col style="width:26%" /><col style="width:16%" /><col style="width:16%" /><col /></colgroup>' +
    '<thead><tr><th>成员</th><th>DEBUFF 层数</th><th>申请窗口</th><th>冻结 / 惩罚说明</th></tr></thead><tbody>' +
    (rows || '<tr><td colspan="4" class="muted">当前无带惩罚或冻结成员</td></tr>') + '</tbody>';
  syncPenaltyActionBar();
}
function syncPenaltyActionBar() {
  const u = SEC_PEN_SEL ? SEC_PENALIZED.get(SEC_PEN_SEL) : null;
  document.querySelectorAll('#secPenalizedTable tr.sec-row').forEach(tr => {
    const on = tr.dataset.did === SEC_PEN_SEL;
    tr.classList.toggle('selected', on);
    tr.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const bar = document.getElementById('auditPenaltyActionBar');
  if (bar) bar.classList.toggle('active', !!u);
  const txt = document.getElementById('penaltySelText');
  if (txt) {
    txt.classList.toggle('hidden', !u);
    txt.innerHTML = u ? `已选 <b>${escAttr(u.global_name || u.username || '成员')}</b>` : '';
  }
  document.querySelectorAll('#auditPenaltyActionBar [data-pen-act]').forEach(b => { b.disabled = !u || SEC_BUSY; });
  const fb = document.getElementById('penFreezeBtn');
  if (fb) fb.textContent = u ? (u.application_frozen ? '解冻申请' : '冻结申请') : '冻结或解冻';
}
(function bindPenalizedTable() {
  const tbl = document.getElementById('secPenalizedTable');
  if (!tbl) return;
  tbl.addEventListener('click', e => {
    const tr = e.target && e.target.closest ? e.target.closest('tr.sec-row') : null;
    if (!tr) return;
    SEC_PEN_SEL = SEC_PEN_SEL === tr.dataset.did ? '' : tr.dataset.did;
    syncPenaltyActionBar();
  });
})();
async function secPenaltyAct(act) {
  const u = SEC_PEN_SEL ? SEC_PENALIZED.get(SEC_PEN_SEL) : null;
  if (!u || SEC_BUSY) return;
  const action = act === 'toggle_freeze' ? (u.application_frozen ? 'unfreeze_apply' : 'freeze_apply') : act;
  SEC_BUSY = true;
  syncPenaltyActionBar();
  try { await secUserAction(String(u.discord_id), action); }
  finally { SEC_BUSY = false; syncPenaltyActionBar(); }
}
async function secUserAction(did, action) {
  let reason = '';
  if (action === 'ban') {
    const r = prompt('请输入封禁原因（可选）：', '违规调控后台手动封禁');
    if (r === null) return;
    reason = r.trim();
  } else if (action === 'freeze_apply') {
    const r = prompt('请输入冻结申请窗口原因（可选）：', '管理员手动关闭申请窗口');
    if (r === null) return;
    reason = r.trim();
  }
  try {
    await api(`/__zy/admin/model-security/users/${encodeURIComponent(did)}/action`, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ action, reason })
    });
    toast('操作已完成');
    await loadSecurityTab();
  } catch (e) { toast(e.message); }
}

/* ==================== 6. 调用日志：今日 + 近 7 天折叠历史 + 底部筛选栏 ==================== */
const LOGS_STATE = { model: '', status: 'all', member: '', todayDate: '', openDays: new Set(), dayCache: new Map(), dayLoading: new Set(), memberTimer: null, seq: 0, groups: [] };
const LOGS_DAY_LIMIT = 200;
const LOGS_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
function logsFilterQs(extra) {
  const qs = new URLSearchParams();
  if (LOGS_STATE.model) qs.set('model', LOGS_STATE.model);
  qs.set('status', LOGS_STATE.status || 'all');
  if (LOGS_STATE.member) qs.set('member', LOGS_STATE.member);
  Object.entries(extra || {}).forEach(([k, v]) => qs.set(k, String(v)));
  return qs.toString();
}
function logsReadFilters() {
  const m = document.getElementById('logsFilterModel');
  const s = document.getElementById('logsFilterStatus');
  const q = document.getElementById('logsFilterMember');
  const next = {
    model: m ? String(m.value || '').trim() : '',
    status: s ? (String(s.value || 'all').trim() || 'all') : 'all',
    member: q ? String(q.value || '').trim() : '',
  };
  const changed = next.model !== LOGS_STATE.model || next.status !== LOGS_STATE.status || next.member !== LOGS_STATE.member;
  Object.assign(LOGS_STATE, next);
  if (changed) {
    LOGS_STATE.openDays.clear();
    LOGS_STATE.dayCache.clear();
  }
  return changed;
}
function logsIsOk(code) { const c = Number(code); return c >= 200 && c < 400; }
function logsSafeAvatar(url) { return admSafeAvatar(url); }
function logsMemberCell(l) {
  const name = String(l.display_name || l.global_name || l.username || l.key_name || l.discord_id || '--');
  return admMemberHtml(l, name, 'logs-member');
}
function renderLogsTableHtml(items, emptyMsg) {
  const rows = (Array.isArray(items) ? items : []).map(l => {
    const ok = logsIsOk(l.status_code);
    const err = !ok && l.error_message ? ` title="${escAttr(l.error_message)}"` : '';
    return `<tr>
      <td class="tc muted nowrap tnum">${escAttr(fmtBjtTs(l.ts))}</td>
      <td class="tc">${logsMemberCell(l)}</td>
      <td class="tc nowrap"><span class="mono">${escAttr(l.model || l.bucket_id || '--')}</span></td>
      <td class="tc nowrap"><span class="badge ${ok ? 'b-ok' : 'b-err'}"${err}>${escAttr(l.status_code)}</span></td>
      <td class="tc nowrap tnum">${Math.round(Number(l.duration_ms) || 0)} ms</td>
      <td class="tc nowrap tnum">${Number(l.total_tokens) || 0}</td>
    </tr>`;
  }).join('');
  return '<colgroup><col style="width:18%" /><col style="width:20%" /><col /><col style="width:10%" /><col style="width:12%" /><col style="width:12%" /></colgroup>' +
    '<thead><tr><th class="tc">时间</th><th class="tc">成员</th><th class="tc">模型</th><th class="tc">状态</th><th class="tc">耗时</th><th class="tc">Tokens</th></tr></thead><tbody>' +
    (rows || `<tr><td colspan="6" class="muted tc">${escAttr(emptyMsg || '暂无调用记录')}</td></tr>`) + '</tbody>';
}
function logsSyncFilterSummary() {
  const el = document.getElementById('logsFilterSummary');
  if (!el) return;
  const parts = [];
  if (LOGS_STATE.model) parts.push(LOGS_STATE.model);
  if (LOGS_STATE.status === 'ok') parts.push('仅成功');
  else if (LOGS_STATE.status === 'err') parts.push('仅异常');
  if (LOGS_STATE.member) parts.push(`成员「${LOGS_STATE.member}」`);
  el.textContent = parts.length ? `筛选：${parts.join(' · ')}` : '未筛选';
}
function logsHistoryGroups() {
  const todayDate = LOGS_STATE.todayDate;
  return (LOGS_STATE.groups || []).filter(g => g && LOGS_DATE_RE.test(String(g.pt_date || '')) && g.pt_date !== todayDate).slice(0, 7);
}
function logsDayBodyHtml(day) {
  if (LOGS_STATE.dayLoading.has(day)) return '<div class="muted tc logs-acc-loading">加载中...</div>';
  const items = LOGS_STATE.dayCache.get(day);
  if (!items) return '<div class="muted tc logs-acc-loading">加载中...</div>';
  const note = items.length >= LOGS_DAY_LIMIT ? `<div class="muted tc" style="font-size:0.74rem;margin-top:6px;">仅显示当日最新 ${LOGS_DAY_LIMIT} 条</div>` : '';
  return `<div class="logs-acc-scroll"><table>${renderLogsTableHtml(items, '当日暂无匹配记录')}</table></div>${note}`;
}
function renderLogsHistory() {
  const box = document.getElementById('logsHistoryAccordion');
  if (!box) return;
  const groups = logsHistoryGroups();
  const meta = document.getElementById('logsHistoryMeta');
  if (meta) meta.textContent = groups.length ? `${groups.length} 天有记录 · 默认折叠 · 点击日期按需加载` : '默认折叠 · 点击日期按需加载';
  [...LOGS_STATE.openDays].forEach(d => { if (!groups.some(g => g.pt_date === d)) LOGS_STATE.openDays.delete(d); });
  box.innerHTML = groups.length ? groups.map(g => {
    const day = String(g.pt_date);
    const open = LOGS_STATE.openDays.has(day);
    return `<div class="logs-acc-item${open ? ' open' : ''}" data-day="${day}">
      <div class="logs-acc-head" role="button" tabindex="0" aria-expanded="${open}" onclick="toggleLogHistoryDay('${day}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();toggleLogHistoryDay('${day}');}">
        <svg class="ico logs-acc-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>
        <b class="mono tnum">${day}</b>
        <span class="muted tnum">共 ${Number(g.total) || 0} 条（成功 ${Number(g.ok) || 0} / 异常 ${Number(g.err) || 0}）</span>
        <span class="lot-gap" style="flex:1;"></span>
        <button type="button" class="btn btn-ghost btn-sm logs-acc-del" onclick="event.stopPropagation(); deleteLogsByDate('${day}')" onkeydown="event.stopPropagation()">删除</button>
      </div>
      <div class="logs-acc-body"${open ? '' : ' hidden'}>${open ? logsDayBodyHtml(day) : ''}</div>
    </div>`;
  }).join('') : '<div class="muted tc" style="padding:10px 0;">近 7 天暂无历史调用记录</div>';
}
function renderLogsDayBody(day) {
  const item = [...document.querySelectorAll('#logsHistoryAccordion .logs-acc-item')].find(el => el.dataset.day === day);
  if (!item) return;
  const open = LOGS_STATE.openDays.has(day);
  item.classList.toggle('open', open);
  const head = item.querySelector('.logs-acc-head');
  if (head) head.setAttribute('aria-expanded', open ? 'true' : 'false');
  const body = item.querySelector('.logs-acc-body');
  if (!body) return;
  body.hidden = !open;
  body.innerHTML = open ? logsDayBodyHtml(day) : '';
}
async function loadLogsDay(day) {
  if (!LOGS_DATE_RE.test(String(day || '')) || LOGS_STATE.dayLoading.has(day)) return;
  const seq = LOGS_STATE.seq;
  LOGS_STATE.dayLoading.add(day);
  renderLogsDayBody(day);
  try {
    const d = await api(`/__zy/admin/logs?${logsFilterQs({ pt_date: day, limit: LOGS_DAY_LIMIT })}`);
    if (seq !== LOGS_STATE.seq) return;
    LOGS_STATE.dayCache.set(day, Array.isArray(d && d.items) ? d.items : []);
  } catch (e) {
    if (seq === LOGS_STATE.seq) { LOGS_STATE.openDays.delete(day); toast(e.message); }
  } finally {
    LOGS_STATE.dayLoading.delete(day);
    if (seq === LOGS_STATE.seq) renderLogsDayBody(day);
  }
}
function toggleLogHistoryDay(date) {
  const day = String(date || '');
  if (!LOGS_DATE_RE.test(day)) return;
  if (LOGS_STATE.openDays.has(day)) LOGS_STATE.openDays.delete(day);
  else LOGS_STATE.openDays.add(day);
  renderLogsDayBody(day);
  if (LOGS_STATE.openDays.has(day) && !LOGS_STATE.dayCache.has(day)) loadLogsDay(day);
}
async function loadLogsTab() {
  logsReadFilters();
  logsSyncFilterSummary();
  const seq = ++LOGS_STATE.seq;
  LOGS_STATE.dayLoading.clear();
  try {
    /* 先取服务端 today_date + daily_groups，再严格按 pt_date=today 拉取今日日志，避免混入历史记录 */
    const head = await api(`/__zy/admin/logs?${logsFilterQs({ limit: 1 })}`);
    if (seq !== LOGS_STATE.seq) return;
    const today = String((head && head.today_date) || '');
    LOGS_STATE.todayDate = LOGS_DATE_RE.test(today) ? today : '';
    LOGS_STATE.groups = Array.isArray(head && head.daily_groups) ? head.daily_groups : [];
    let items = [];
    if (LOGS_STATE.todayDate) {
      const d = await api(`/__zy/admin/logs?${logsFilterQs({ pt_date: LOGS_STATE.todayDate, limit: LOGS_DAY_LIMIT })}`);
      if (seq !== LOGS_STATE.seq) return;
      items = Array.isArray(d && d.items) ? d.items : [];
    }
    const tbl = document.getElementById('logsTable');
    if (tbl) tbl.innerHTML = renderLogsTableHtml(items, '今日暂无调用记录');
    const g = LOGS_STATE.groups.find(x => x && x.pt_date === LOGS_STATE.todayDate);
    const meta = document.getElementById('logsTodayMeta');
    if (meta) {
      const total = g ? Number(g.total) || 0 : items.length;
      meta.textContent = LOGS_STATE.todayDate
        ? `${LOGS_STATE.todayDate} · ${total} 条${total > items.length ? ` · 显示最新 ${items.length}` : ''}`
        : '--';
    }
    const clr = document.getElementById('logsClearTodayBtn');
    if (clr) clr.disabled = !LOGS_STATE.todayDate;
    /* 刷新时丢弃旧缓存，已展开的日期重新按当前筛选拉取 */
    LOGS_STATE.dayCache.clear();
    renderLogsHistory();
    [...LOGS_STATE.openDays].forEach(day => loadLogsDay(day));
  } catch (e) { if (seq === LOGS_STATE.seq) toast(e.message); }
}
function onLogsFilterChange() {
  clearTimeout(LOGS_STATE.memberTimer);
  loadLogsTab();
}
function onLogsMemberInput(v) {
  clearTimeout(LOGS_STATE.memberTimer);
  LOGS_STATE.memberTimer = setTimeout(() => { loadLogsTab(); }, 300);
}
async function deleteLogsByDate(ptDate) {
  const day = String(ptDate || '').trim();
  if (!LOGS_DATE_RE.test(day)) { toast('暂无可删除的日期'); return; }
  const isToday = day === LOGS_STATE.todayDate;
  if (!confirm(`确认删除 ${day}${isToday ? '（今日）' : ''} 的全部调用日志？该操作不可恢复，且不受当前筛选条件限制。`)) return;
  try {
    const r = await api(`/__zy/admin/logs?pt_date=${encodeURIComponent(day)}`, { method: 'DELETE' });
    toast(`已删除 ${day} 日志 ${Number(r && r.deleted) || 0} 条`);
    LOGS_STATE.openDays.delete(day);
    LOGS_STATE.dayCache.clear();
    await loadLogsTab();
  } catch (e) { toast(e.message); }
}
async function clearAllLogs() {
  if (!confirm('确认清空全部调用日志？所有日期的记录将被永久删除，且不受当前筛选条件限制。')) return;
  try {
    const r = await api('/__zy/admin/logs/clear?all=true', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}'
    });
    toast(`已清空全部日志（${Number(r && r.deleted) || 0} 条）`);
    LOGS_STATE.openDays.clear();
    LOGS_STATE.dayCache.clear();
    await loadLogsTab();
  } catch (e) { toast(e.message); }
}

/* ==================== 4. 站点设置：标语 + 闭站 + 图文情绪公告编辑器 ==================== */
const DEFAULT_MAINT_MSG = '雲妈小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
/* site_announcement 已由图文公告编辑器接管；循环只读取页面上存在的元素 */
const SETTINGS_KEYS = [
  'site_title', 'public_base_url', 'discord_client_id', 'discord_allowed_guild_ids',
  'discord_guild_name', 'discord_redirect_uri',
  'global_save_payload', 'gate_subtitle',
  'site_maintenance_closed', 'site_maintenance_message',
];
const ANN_MAX_ITEMS = 12;
const ANN_MAX_TEXT = 500;
const ANN_MAX_TAGLINE = 120;
const ANN_MAX_WEBP_BYTES = 65536;
const ANN_WEBP_PREFIX = 'data:image/webp;base64,';
const ANN_IMG_EDGES = [360, 260, 180];
const ANN_IMG_QUALITIES = [0.82, 0.72, 0.62, 0.50];
function annSvg(paths) { return `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">${paths}</svg>`; }
/* 单色线性情绪图标：mood_value 只保存纯字母 key */
const ANN_SVG_ICONS = {
  sparkle: { label: '闪耀', svg: annSvg('<path d="M12 3v4M12 17v4M3 12h4M17 12h4"/><path d="m12 8 1.2 2.8L16 12l-2.8 1.2L12 16l-1.2-2.8L8 12l2.8-1.2z"/>') },
  bell: { label: '提醒', svg: annSvg('<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>') },
  coffee: { label: '休憩', svg: annSvg('<path d="M17 8h1a4 4 0 1 1 0 8h-1"/><path d="M3 8h14v9a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4z"/><path d="M6 2v2M10 2v2M14 2v2"/>') },
  heart: { label: '温暖', svg: annSvg('<path d="M19 14c1.5-1.5 3-3.2 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.8 0-3 .5-4.5 2-1.5-1.5-2.7-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4 3 5.5l7 7z"/>') },
  moon: { label: '夜间', svg: annSvg('<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9z"/>') },
  shield: { label: '守护', svg: annSvg('<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>') },
  zap: { label: '加速', svg: annSvg('<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>') },
  gift: { label: '福利', svg: annSvg('<rect x="3" y="8" width="18" height="4" rx="1"/><path d="M12 8v13M19 12v7a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-7"/><path d="M7.5 8a2.5 2.5 0 0 1 0-5C10 3 12 8 12 8s2-5 4.5-5a2.5 2.5 0 0 1 0 5"/>') },
};
/* 猫猫纯文本颜文字：不含尖括号、不含彩色 Emoji */
const ANN_KAOMOJIS = ['(=^･ω･^=)', '(=^･ｪ･^=)', '(^･o･^)ﾉ"', '(=‐ω‐=)', '(^._.^)ﾉ', '(=^‥^=)', '(=ＴェＴ=)', 'ฅ^•ﻌ•^ฅ'];
const ANN_MOODS = [['none', '无'], ['svg', '图标'], ['kaomoji', '颜文字']];
let ANN_ITEMS = [];
let ANN_LEGACY_SEEDED = false;
let ANN_PICK_IDX = -1;
let SETTINGS_LOADED = false;
/* 自动持久化：单飞锁 + 合并重放；ANN_EDIT_VER 为本地编辑版本戳，用于判断请求在途期间是否有新改动 */
const ANN_PERSIST = { busy: false, pending: null, waiters: [] };
let ANN_EDIT_VER = 0;
function annHasIcon(key) { return Object.prototype.hasOwnProperty.call(ANN_SVG_ICONS, key); }
function annMoodSvgHtml(key) { return ANN_SVG_ICONS[annHasIcon(key) ? key : 'sparkle'].svg; }
function annNormItem(raw) {
  const r = raw && typeof raw === 'object' ? raw : {};
  const mood = ['none', 'svg', 'kaomoji'].includes(r.mood_type) ? r.mood_type : 'none';
  let value = String(r.mood_value || '');
  if (mood === 'svg' && !annHasIcon(value)) value = 'sparkle';
  if (mood === 'kaomoji' && (!value || /[<>]/.test(value))) value = ANN_KAOMOJIS[0];
  return {
    id: String(r.id || ''),
    text: String(r.text || '').slice(0, ANN_MAX_TEXT),
    mood_type: mood,
    mood_value: mood === 'none' ? '' : value,
    image_webp: annValidWebp(r.image_webp) ? String(r.image_webp) : '',
    enabled: r.enabled !== false,
  };
}
/* 严格校验 WebP data URL：前缀 + Base64 格式 + atob 解码 + 12..64KB + RIFF....WEBP 头；合法返回精确字节数，否则 0 */
function annValidWebp(dataUrl) {
  if (typeof dataUrl !== 'string' || !dataUrl.startsWith(ANN_WEBP_PREFIX)) return 0;
  const b64 = dataUrl.slice(ANN_WEBP_PREFIX.length);
  if (!b64 || b64.length % 4 !== 0 || !/^[A-Za-z0-9+/]+={0,2}$/.test(b64)) return 0;
  let bin;
  try { bin = atob(b64); } catch (e) { return 0; }
  const bytes = bin.length;
  if (bytes < 12 || bytes > ANN_MAX_WEBP_BYTES) return 0;
  if (bin.slice(0, 4) !== 'RIFF' || bin.slice(8, 12) !== 'WEBP') return 0;
  return bytes;
}
function annFmtKb(bytes) { return (Math.max(0, Number(bytes) || 0) / 1024).toFixed(1) + ' KB'; }
function annMoodPickerHtml(it, i) {
  if (it.mood_type === 'svg') {
    return `<div class="ann-mood-picker ann-mood-svg-grid" role="group" aria-label="选择情绪图标">${Object.keys(ANN_SVG_ICONS).map(k =>
      `<button type="button" class="ann-mood-opt${it.mood_value === k ? ' active' : ''}" data-ann-act="svg" data-ann-idx="${i}" data-ann-val="${k}" title="${escAttr(ANN_SVG_ICONS[k].label)}" aria-label="${escAttr(ANN_SVG_ICONS[k].label)}" aria-pressed="${it.mood_value === k}">${ANN_SVG_ICONS[k].svg}</button>`
    ).join('')}</div>`;
  }
  if (it.mood_type === 'kaomoji') {
    return `<div class="ann-mood-picker" role="group" aria-label="选择颜文字">${ANN_KAOMOJIS.map((k, j) =>
      `<button type="button" class="ann-mood-opt ann-kaomoji${it.mood_value === k ? ' active' : ''}" data-ann-act="kaomoji" data-ann-idx="${i}" data-ann-val="${j}" aria-pressed="${it.mood_value === k}">${escAttr(k)}</button>`
    ).join('')}</div>`;
  }
  return '';
}
function annImageHtml(it, i) {
  const imgBytes = annValidWebp(it.image_webp);
  if (imgBytes) {
    return `<div class="ann-image has-img">
      <img class="ann-img-preview" src="${escAttr(it.image_webp)}" alt="公告配图预览" />
      <span class="muted tnum ann-img-size">WebP · ${annFmtKb(imgBytes)}</span>
      <button type="button" class="btn btn-ghost btn-sm" data-ann-act="pick-img" data-ann-idx="${i}">更换</button>
      <button type="button" class="btn btn-ghost btn-sm" data-ann-act="clear-img" data-ann-idx="${i}">移除配图</button>
    </div>`;
  }
  return `<div class="ann-image">
    <button type="button" class="btn btn-ghost btn-sm" data-ann-act="pick-img" data-ann-idx="${i}">选择配图</button>
    <span class="muted ann-img-size">自动压缩为 WebP（不超过 64 KB）</span>
  </div>`;
}
function annItemHtml(it, i) {
  return `<div class="ann-item${it.enabled ? '' : ' is-off'}" data-ann-idx="${i}">
    <div class="ann-item-head">
      <span class="ann-item-no tnum">#${i + 1}</span>
      <button type="button" role="switch" class="g-switch" aria-checked="${it.enabled}" aria-label="启用第 ${i + 1} 条公告" data-ann-act="toggle" data-ann-idx="${i}"></button>
      <span class="muted ann-item-state">${it.enabled ? '启用' : '停用'}</span>
      <span class="lot-gap" style="flex:1;"></span>
      <button type="button" class="btn btn-ghost btn-sm" data-ann-act="remove" data-ann-idx="${i}">删除</button>
    </div>
    <textarea class="ann-text" rows="2" maxlength="${ANN_MAX_TEXT}" style="text-align:center;" placeholder="公告正文（最多 ${ANN_MAX_TEXT} 字，可仅放配图）" data-ann-text="${i}" aria-label="第 ${i + 1} 条公告正文">${escAttr(it.text)}</textarea>
    <div class="muted tnum ann-text-count" style="font-size:0.72rem;text-align:center;">${it.text.length} / ${ANN_MAX_TEXT}</div>
    <div class="ann-mood">
      <div class="seg-ctrl ann-mood-seg" role="group" aria-label="情绪点缀">${ANN_MOODS.map(([k, l]) =>
        `<button type="button" class="${it.mood_type === k ? 'active' : ''}" data-ann-act="mood" data-ann-idx="${i}" data-ann-val="${k}" aria-pressed="${it.mood_type === k}">${l}</button>`
      ).join('')}</div>
      ${annMoodPickerHtml(it, i)}
    </div>
    ${annImageHtml(it, i)}
  </div>`;
}
function renderAnnouncementsEditor() {
  const box = document.getElementById('annEditorList');
  if (box) {
    box.innerHTML = ANN_ITEMS.length
      ? ANN_ITEMS.map(annItemHtml).join('')
      : '<div class="muted tc ann-empty" style="padding:10px 0;">暂无公告，点击右上角新增（门户将不展示公告）</div>';
  }
  const lbl = document.getElementById('annCountLbl');
  if (lbl) lbl.textContent = `${ANN_ITEMS.length} / ${ANN_MAX_ITEMS} 条（启用 ${ANN_ITEMS.filter(x => x.enabled).length} 条随机推送）`;
  const add = document.getElementById('annAddBtn');
  if (add) add.disabled = ANN_ITEMS.length >= ANN_MAX_ITEMS;
}
function annRenderKeepFocus() {
  const ae = document.activeElement;
  const idx = ae && ae.hasAttribute && ae.hasAttribute('data-ann-text') ? ae.getAttribute('data-ann-text') : null;
  const sel = idx != null ? [ae.selectionStart, ae.selectionEnd] : null;
  renderAnnouncementsEditor();
  if (idx == null) return;
  const ta = document.querySelector(`#annEditorList [data-ann-text="${idx}"]`);
  if (!ta) return;
  ta.focus();
  try { ta.setSelectionRange(sel[0], sel[1]); } catch (e) {}
}
async function annPersistOnce(toastMsg) {
  const tag = document.getElementById('set_site_tagline');
  const site_tagline = String((tag && tag.value) || '').trim();
  if (site_tagline.length > ANN_MAX_TAGLINE) { toast(`标语最多 ${ANN_MAX_TAGLINE} 字，公告未自动保存`); return false; }
  /* 纯空草稿仅保留在本地，不提交、不阻断其他公告（尤其是刚选好的配图）落库 */
  const valid = [];
  for (let i = 0; i < ANN_ITEMS.length; i++) {
    const it = ANN_ITEMS[i];
    if (!it) continue;
    const text = String(it.text || '').trim();
    if (!text && !it.image_webp) continue;
    if (text.length > ANN_MAX_TEXT) { toast(`第 ${i + 1} 条公告文字超过 ${ANN_MAX_TEXT} 字，公告未自动保存`); return false; }
    if (it.image_webp && !annValidWebp(it.image_webp)) { toast(`第 ${i + 1} 条公告配图不是有效的 WebP（或超过 64 KB），公告未自动保存`); return false; }
    valid.push({ src: it, data: annNormItem(Object.assign({}, it, { text })) });
  }
  const ver = ANN_EDIT_VER;
  try {
    const r = await api('/__zy/admin/announcements', {
      method: 'PUT', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ site_tagline, announcements: valid.map(v => v.data) })
    });
    if (r && r.ok === false) throw new Error(r.error || r.message || '服务器拒绝保存');
    const saved = Array.isArray(r && r.announcements) ? r.announcements : null;
    const fresh = ver === ANN_EDIT_VER;
    valid.forEach((v, j) => {
      const sv = saved && saved.length === valid.length ? annNormItem(saved[j]) : v.data;
      /* 在途期间无新编辑：采用服务端规范化结果；否则仅回填 id，保留用户最新输入（随后由重放提交） */
      if (fresh) Object.assign(v.src, sv);
      else if (!v.src.id && sv.id) v.src.id = sv.id;
    });
    if (fresh && tag && document.activeElement !== tag) tag.value = r && typeof r.site_tagline === 'string' ? r.site_tagline : site_tagline;
    ANN_LEGACY_SEEDED = false;
    annRenderKeepFocus();
    if (toastMsg && !ANN_PERSIST.pending) toast(toastMsg);
    return true;
  } catch (err) {
    toast('公告自动保存失败: ' + err.message);
    return false;
  }
}
async function persistAnnouncementsNow(toastMsg, opts) {
  if (!SETTINGS_LOADED) return false;
  ANN_EDIT_VER++;
  if (ANN_PERSIST.busy) {
    /* 保存中又有新操作：合并为一次待重放任务，完成后按最新本地状态再提交 */
    const prev = ANN_PERSIST.pending;
    ANN_PERSIST.pending = { toastMsg: toastMsg || (prev && prev.toastMsg) || '', opts: opts || (prev && prev.opts) || null };
    return new Promise(resolve => ANN_PERSIST.waiters.push(resolve));
  }
  ANN_PERSIST.busy = true;
  let job = { toastMsg: toastMsg || '', opts: opts || null };
  let ok = false;
  try {
    while (job) {
      ok = await annPersistOnce(job.toastMsg, job.opts);
      job = ANN_PERSIST.pending;
      ANN_PERSIST.pending = null;
    }
  } finally {
    ANN_PERSIST.busy = false;
    const waiters = ANN_PERSIST.waiters.splice(0);
    waiters.forEach(fn => fn(ok));
  }
  return ok;
}
function addAnnouncementItem() {
  if (ANN_ITEMS.length >= ANN_MAX_ITEMS) { toast(`公告最多 ${ANN_MAX_ITEMS} 条`); return; }
  ANN_EDIT_VER++;
  ANN_ITEMS.push(annNormItem({ enabled: true, mood_type: 'none' }));
  renderAnnouncementsEditor();
  const ta = document.querySelector(`#annEditorList [data-ann-text="${ANN_ITEMS.length - 1}"]`);
  if (ta) ta.focus();
}
function annLoadImage(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片无法读取')); };
    img.src = url;
  });
}
async function annCompressToWebp(file) {
  if (!file || !/^image\//.test(file.type || '')) throw new Error('请选择图片文件');
  const img = await annLoadImage(file);
  const w0 = img.naturalWidth || img.width;
  const h0 = img.naturalHeight || img.height;
  if (!w0 || !h0) throw new Error('图片尺寸无效');
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('浏览器不支持 Canvas 压缩');
  for (const edge of ANN_IMG_EDGES) {
    const scale = Math.min(1, edge / Math.max(w0, h0));
    canvas.width = Math.max(1, Math.round(w0 * scale));
    canvas.height = Math.max(1, Math.round(h0 * scale));
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    for (const q of ANN_IMG_QUALITIES) {
      const url = canvas.toDataURL('image/webp', q);
      if (!url.startsWith(ANN_WEBP_PREFIX)) throw new Error('当前浏览器不支持导出 WebP，请更换 Chrome / Edge / Firefox');
      const bytes = annValidWebp(url);
      if (bytes) return { url, bytes };
    }
  }
  throw new Error('图片压缩后仍超过 64 KB，请换一张更简单的图片');
}
function annFileInput() {
  let inp = document.getElementById('annImageFileInput');
  if (inp) return inp;
  inp = document.createElement('input');
  inp.type = 'file';
  inp.accept = 'image/*';
  inp.id = 'annImageFileInput';
  inp.className = 'hidden';
  inp.setAttribute('aria-hidden', 'true');
  inp.tabIndex = -1;
  inp.addEventListener('change', async () => {
    const idx = ANN_PICK_IDX;
    const file = inp.files && inp.files[0];
    inp.value = '';
    ANN_PICK_IDX = -1;
    if (!file || !ANN_ITEMS[idx]) return;
    const target = ANN_ITEMS[idx];
    try {
      const { url, bytes } = await annCompressToWebp(file);
      if (ANN_ITEMS.indexOf(target) < 0) return;
      target.image_webp = url;
      renderAnnouncementsEditor();
      await persistAnnouncementsNow(`配图已上传并保存（WebP · ${annFmtKb(bytes)}）`);
    } catch (err) { toast(err.message); }
  });
  document.body.appendChild(inp);
  return inp;
}
function pickAnnImage(idx) {
  const i = Number(idx);
  if (!ANN_ITEMS[i]) return;
  ANN_PICK_IDX = i;
  annFileInput().click();
}
(function bindAnnEditor() {
  const box = document.getElementById('annEditorList');
  if (!box) return;
  box.addEventListener('input', e => {
    const t = e.target;
    if (!t || !t.hasAttribute || !t.hasAttribute('data-ann-text')) return;
    const it = ANN_ITEMS[Number(t.getAttribute('data-ann-text'))];
    if (!it) return;
    it.text = String(t.value || '').slice(0, ANN_MAX_TEXT);
    ANN_EDIT_VER++;
    const cnt = t.parentElement && t.parentElement.querySelector('.ann-text-count');
    if (cnt) cnt.textContent = `${it.text.length} / ${ANN_MAX_TEXT}`;
  });
  box.addEventListener('change', e => {
    const t = e.target;
    if (!t || !t.hasAttribute || !t.hasAttribute('data-ann-text')) return;
    const it = ANN_ITEMS[Number(t.getAttribute('data-ann-text'))];
    if (!it) return;
    it.text = String(t.value || '').slice(0, ANN_MAX_TEXT);
    /* 失焦提交：清空已落库公告的文字也需同步（纯空项由 persist 过滤，不提交） */
    persistAnnouncementsNow('公告与标语已自动保存');
  });
  box.addEventListener('click', e => {
    const b = e.target && e.target.closest ? e.target.closest('[data-ann-act]') : null;
    if (!b) return;
    const i = Number(b.getAttribute('data-ann-idx'));
    const it = ANN_ITEMS[i];
    if (!it) return;
    const act = b.getAttribute('data-ann-act');
    const val = b.getAttribute('data-ann-val') || '';
    if (act === 'pick-img') { pickAnnImage(i); return; }
    if (act === 'remove') {
      if ((it.text || it.image_webp) && !confirm(`确认删除第 ${i + 1} 条公告？将立即保存生效。`)) return;
      ANN_ITEMS.splice(i, 1);
    } else if (act === 'toggle') {
      it.enabled = !it.enabled;
    } else if (act === 'mood') {
      if (it.mood_type === val) return;
      it.mood_type = ['none', 'svg', 'kaomoji'].includes(val) ? val : 'none';
      it.mood_value = it.mood_type === 'svg' ? 'sparkle' : (it.mood_type === 'kaomoji' ? ANN_KAOMOJIS[0] : '');
    } else if (act === 'svg') {
      if (annHasIcon(val)) it.mood_value = val;
    } else if (act === 'kaomoji') {
      const k = ANN_KAOMOJIS[Number(val)];
      if (k) it.mood_value = k;
    } else if (act === 'clear-img') {
      it.image_webp = '';
    } else return;
    renderAnnouncementsEditor();
    persistAnnouncementsNow('公告已自动保存');
  });
})();
(function bindTaglineAutoSave() {
  const tag = document.getElementById('set_site_tagline');
  if (!tag) return;
  tag.addEventListener('change', () => { persistAnnouncementsNow('公告与标语已自动保存'); });
})();
function syncMaintSwitchUi() {
  const inp = document.getElementById('set_site_maintenance_closed');
  const sw = document.getElementById('set_site_maintenance_closed_sw');
  const badge = document.getElementById('maintStatusBadge');
  const card = document.getElementById('announcementSettingCard') || document.getElementById('maintSettingCard');
  const closed = inp && String(inp.value) === '1';
  if (sw) sw.setAttribute('aria-checked', closed ? 'true' : 'false');
  if (badge) {
    badge.className = 'badge ' + (closed ? 'b-warn' : 'b-ok');
    badge.textContent = closed ? '技术性闭站中' : '正常营业';
  }
  if (card) card.classList.toggle('is-closed', closed);
}
function toggleMaintClosedSwitch() {
  const inp = document.getElementById('set_site_maintenance_closed');
  if (!inp) return;
  inp.value = String(inp.value) === '1' ? '0' : '1';
  syncMaintSwitchUi();
}
async function loadSettingsTab() {
  SETTINGS_LOADED = false;
  try {
    const [s, a] = await Promise.all([
      api('/__zy/admin/settings'),
      api('/__zy/admin/announcements'),
    ]);
    for (const k of SETTINGS_KEYS) {
      const el = document.getElementById('set_' + k);
      if (el && s[k] !== undefined) el.value = s[k];
    }
    const msgEl = document.getElementById('set_site_maintenance_message');
    if (msgEl && !String(msgEl.value || '').trim()) msgEl.value = DEFAULT_MAINT_MSG;
    const tag = document.getElementById('set_site_tagline');
    if (tag) tag.value = String((a && a.site_tagline != null ? a.site_tagline : s.site_tagline) || '');
    ANN_ITEMS = (Array.isArray(a && a.announcements) ? a.announcements : []).slice(0, ANN_MAX_ITEMS).map(annNormItem);
    /* 旧版单条文本公告：编辑器为空时导入为第 1 条，保存后迁移为图文公告 */
    const legacy = String(s.site_announcement || '').trim();
    ANN_LEGACY_SEEDED = !ANN_ITEMS.length && !!legacy;
    if (ANN_LEGACY_SEEDED) ANN_ITEMS.push(annNormItem({ text: legacy, enabled: true }));
    renderAnnouncementsEditor();
    syncMaintSwitchUi();
    SETTINGS_LOADED = true;
  } catch (e) { toast(e.message); }
}
async function saveSettings() {
  if (!SETTINGS_LOADED) { toast('站点设置尚未加载成功，请先刷新后再保存'); return; }
  const payload = {};
  for (const k of SETTINGS_KEYS) {
    const el = document.getElementById('set_' + k);
    if (el) payload[k] = el.value;
  }
  /* 须在公告持久化之前读取：persistAnnouncementsNow 成功后会重置 ANN_LEGACY_SEEDED */
  const legacyEl = document.getElementById('set_site_announcement');
  if (legacyEl) payload.site_announcement = legacyEl.value;
  else if (ANN_LEGACY_SEEDED) payload.site_announcement = '';
  const secEl = document.getElementById('set_discord_client_secret');
  const sec = secEl ? secEl.value.trim() : '';
  if (sec) payload.discord_client_secret = sec;
  /* 先经单飞队列落公告（含标语，校验与空草稿过滤规则与自动保存完全一致），成功后再写常规设置 */
  const annOk = await persistAnnouncementsNow('');
  if (!annOk) return;
  try {
    await api('/__zy/admin/settings', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    ANN_LEGACY_SEEDED = false;
    if (secEl) secEl.value = '';
    toast('设置与公告已保存');
  } catch (e) { toast('保存失败: ' + e.message); }
}
initCsrf().then(() => {
  const qs = new URLSearchParams(location.search);
  const tab = qs.get('tab');
  const bound = qs.get('discord_bound') === '1';
  const err = qs.get('error');
  if (tab || bound || err) {
    try { history.replaceState({}, '', location.pathname + location.hash); } catch (e) {}
  }
  let target = tab ? (ADM_LEGACY_TABS[tab] || tab) : '';
  if (bound || target === 'admin-security') target = 'admin-security';
  if (target && target !== 'accounts' && ADM_TABS.includes(target) && document.getElementById('tab-' + target)) showTab(target);
  else loadAccountsTab();
  if (bound) toast('管理员 Discord 已成功绑定');
  else if (err) toast('操作未完成：' + err);
  if (typeof loadAdminMockSandbox === 'function') loadAdminMockSandbox();
});
