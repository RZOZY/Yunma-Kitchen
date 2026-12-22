/* ==================== 6.5. 用户审计（申诉工单 + 违规调控） ==================== */
let SEC_PENALIZED = new Map();
let SEC_PEN_SEL = '';
let SEC_BUSY = false;
function secAvatarHtml(u) {
  const name = String(u.global_name || u.username || '成员');
  const url = String(u.avatar_url || '');
  const inner = /^https:\/\//i.test(url)
    ? `<img src="${escAttr(url)}" alt="" loading="lazy" referrerpolicy="no-referrer" />`
    : escAttr(name.slice(0, 1).toUpperCase());
  return `<div class="du-member"><span class="du-avatar">${inner}</span><span class="du-member-name" title="${escAttr(name)}">${escAttr(name)}</span></div>`;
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

/* ==================== 6/7/8. LOGS, SETTINGS, OPS ==================== */
async function loadLogsTab() {
  const q = encodeURIComponent(document.getElementById('logSearch').value.trim());
  try {
    const d = await api(`/__zy/admin/logs?limit=120&search=${q}`);
    const rows = (d.items || []).map(l => {
      const ok = Number(l.status_code) === 200;
      const err = !ok && l.error_message ? ` title="${escAttr(l.error_message)}"` : '';
      return `<tr>
      <td class="muted nowrap tnum">${escAttr(fmtBjtTs(l.ts))}</td>
      <td><b>${escAttr(l.key_name || '--')}</b></td>
      <td class="nowrap"><span class="mono">${escAttr(l.model || l.bucket_id || '--')}</span></td>
      <td class="nowrap"><span class="badge ${ok ? 'b-ok' : 'b-err'}"${err}>${escAttr(l.status_code)}</span></td>
      <td class="nowrap tnum">${Math.round(Number(l.duration_ms) || 0)} ms</td>
      <td class="nowrap tnum">${Number(l.total_tokens) || 0}</td>
    </tr>`;
    }).join('');
    document.getElementById('logsTable').innerHTML =
      '<colgroup><col style="width:18%" /><col style="width:20%" /><col /><col style="width:10%" /><col style="width:12%" /><col style="width:12%" /></colgroup>' +
      '<thead><tr><th>时间</th><th>成员 / Key</th><th>模型</th><th>状态</th><th>耗时</th><th>Tokens</th></tr></thead><tbody>' +
      (rows || '<tr><td colspan="6" class="muted">暂无调用记录</td></tr>') + '</tbody>';
  } catch (e) { toast(e.message); }
}
const DEFAULT_MAINT_MSG = '雲妈小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
const SETTINGS_KEYS = [
  'site_title', 'public_base_url', 'discord_client_id', 'discord_allowed_guild_ids',
  'discord_guild_name', 'discord_redirect_uri',
  'global_save_payload', 'site_announcement', 'gate_subtitle',
  'site_maintenance_closed', 'site_maintenance_message',
];
function syncMaintSwitchUi() {
  const inp = document.getElementById('set_site_maintenance_closed');
  const sw = document.getElementById('set_site_maintenance_closed_sw');
  const badge = document.getElementById('maintStatusBadge');
  const card = document.getElementById('maintSettingCard');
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
  try {
    const s = await api('/__zy/admin/settings');
    for (const k of SETTINGS_KEYS) {
      const el = document.getElementById('set_' + k);
      if (el && s[k] !== undefined) el.value = s[k];
    }
    const msgEl = document.getElementById('set_site_maintenance_message');
    if (msgEl && !String(msgEl.value || '').trim()) msgEl.value = DEFAULT_MAINT_MSG;
    syncMaintSwitchUi();
  } catch (e) { toast(e.message); }
}
async function saveSettings() {
  const payload = {};
  for (const k of SETTINGS_KEYS) {
    const el = document.getElementById('set_' + k);
    if (el) payload[k] = el.value;
  }
  const sec = document.getElementById('set_discord_client_secret').value.trim();
  if (sec) payload.discord_client_secret = sec;
  try {
    await api('/__zy/admin/settings', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    toast('设置已保存');
    document.getElementById('set_discord_client_secret').value = '';
  } catch (e) { toast(e.message); }
}
async function loadCompLog() {
  const c = document.getElementById('logCompSel').value;
  const nodeSel = document.getElementById('logNodeSel');
  const node = nodeSel ? nodeSel.value : '';
  let url = `/__zy/admin/ops/logs?component=${encodeURIComponent(c)}&lines=120`;
  if (node) url += `&node=${encodeURIComponent(node)}`;
  try {
    const r = await api(url);
    document.getElementById('compLogBox').textContent = r.content || '';
  } catch (e) { toast(e.message); }
}
async function restartComp() {
  const c = document.getElementById('logCompSel').value;
  const nodeSel = document.getElementById('logNodeSel');
  const node = nodeSel ? nodeSel.value : '';
  const cur = window._ADM_CUR_NODE || '';
  const remote = node && node !== cur;
  const msg = remote
    ? `确认请求 ${node} 节点重启 ${c}？\n（需后端支持跨节点重启；不支持时只会重启当前节点）`
    : `确认重启${cur ? ' ' + cur + ' 节点的' : ''} ${c}？`;
  if (!confirm(msg)) return;
  const body = { component: c };
  if (node) body.node = node;
  try {
    const r = await api('/__zy/admin/ops/restart', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
    });
    toast(r.message);
  } catch (e) { toast(e.message); }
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
});
