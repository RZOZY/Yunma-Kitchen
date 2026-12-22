/* ==================== 6.5. MODEL SECURITY (UA AUDIT) ==================== */
async function loadSecurityTab() {
  try {
    const d = await api('/__zy/admin/model-security');
    const blPanel = document.getElementById('tab-blacklist');
    if (Array.isArray(d.banned_users) || (blPanel && blPanel.classList.contains('active'))) loadBlacklistBanned(d);
    const mode = d.mode || 'audit';
    document.getElementById('sec_mode').value = mode;
    document.getElementById('secModeBadge').textContent = mode;
    document.getElementById('sec_denylist').value = (d.denylist_patterns || []).join('\n');
    document.getElementById('sec_allowlist').value = (d.allowlist_patterns || []).join('\n');

    const selSt = document.getElementById('appealFilterSel') ? document.getElementById('appealFilterSel').value : 'pending';
    if (selSt === 'pending' && Array.isArray(d.pending_appeals)) {
      renderAppealsList(d.pending_appeals);
    } else {
      await loadAppealsList();
    }

    const penalized = d.penalized_users || [];
    document.getElementById('secPenalizedTable').innerHTML =
      '<thead><tr><th>成员</th><th class="tc">DEBUFF 层数</th><th class="tc">申请窗口</th><th>冻结/惩罚说明</th><th class="tc">操作</th></tr></thead><tbody>' +
      (penalized.map(u => `<tr>
        <td><b>${escAttr(u.global_name || u.username)}</b><div class="muted mono" style="font-size:0.75rem;">${escAttr(u.discord_id)}</div></td>
        <td class="tc tnum nowrap"><span class="badge ${u.penalty_stacks >= 3 ? 'b-err' : 'b-warn'}">${u.penalty_stacks || 0} 层</span></td>
        <td class="tc nowrap">${u.application_frozen ? '<span class="badge b-err">已冻结</span>' : '<span class="badge b-ok">开放</span>'}</td>
        <td class="muted" style="font-size:0.78rem;">${escAttr(u.freeze_reason || '--')}</td>
        <td class="tc"><div class="row-flex jc">
          <button class="btn btn-green btn-sm" data-did="${escAttr(u.discord_id)}" onclick="secUserAction(this.dataset.did, 'clear_penalties')">清零解封</button>
          <button class="btn btn-ghost btn-sm" data-did="${escAttr(u.discord_id)}" onclick="secUserAction(this.dataset.did, 'add_debuff')">+1 层</button>
          <button class="btn ${u.application_frozen ? 'btn-tonal' : 'btn-red'} btn-sm" data-did="${escAttr(u.discord_id)}" onclick="secUserAction(this.dataset.did, '${u.application_frozen ? 'unfreeze_apply' : 'freeze_apply'}')">${u.application_frozen ? '解冻' : '冻结'}</button>
        </div></td>
      </tr>`).join('') || '<tr><td colspan="5" class="muted tc">当前无带惩罚或冻结成员</td></tr>') + '</tbody>';

    const flagged = d.flagged_users || [];
    document.getElementById('secFlaggedCount').textContent = `${flagged.length} 人`;
    const fRows = flagged.map(u => {
      const recent = (u.recent_uas || []).slice(0, 3).map(x => `<span class="badge b-dim mono" style="font-size:0.71rem;" title="${escAttr(x)}">${escAttr(x.slice(0, 26))}</span>`).join(' ');
      return `<tr>
        <td><b>${escAttr(u.global_name || u.username)}</b><div class="muted mono" style="font-size:0.75rem;">${escAttr(u.discord_id)}</div></td>
        <td class="tc nowrap">${u.is_banned ? '<span class="badge b-err">已封禁</span>' : (u.guild_status === 'revoked' ? '<span class="badge b-warn">已吊销</span>' : '<span class="badge b-ok">正常</span>')}</td>
        <td class="tc tnum nowrap"><span class="badge b-err">${u.ua_flag_count || 0}</span></td>
        <td class="tc tnum nowrap">${u.recent_ips_count || 0}</td>
        <td><div class="mono" style="font-size:0.76rem;max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escAttr(u.last_flagged_ua || '')}">${escAttr(u.last_flagged_ua || '--')}</div><div style="margin-top:3px;display:flex;gap:3px;flex-wrap:wrap;">${recent}</div></td>
        <td class="tc"><div class="row-flex jc">
          <button class="btn btn-ghost btn-sm" data-did="${escAttr(u.discord_id)}" onclick="secUserAction(this.dataset.did, 'clear_flags')">清告警</button>
          <button class="btn btn-tonal btn-sm" data-did="${escAttr(u.discord_id)}" onclick="secUserAction(this.dataset.did, 'revoke_lease')">吊销饭票</button>
          <button class="btn ${u.is_banned ? 'btn-green' : 'btn-red'} btn-sm" data-did="${escAttr(u.discord_id)}" onclick="secUserAction(this.dataset.did, '${u.is_banned ? 'unban' : 'ban'}')">${u.is_banned ? '解封' : '封禁'}</button>
        </div></td>
      </tr>`;
    }).join('');
    document.getElementById('secFlaggedTable').innerHTML =
      '<thead><tr><th>成员</th><th class="tc">状态</th><th class="tc">告警数</th><th class="tc">今日IP</th><th>最近可疑 / 观测 UA</th><th class="tc">操作</th></tr></thead><tbody>' +
      (fRows || '<tr><td colspan="6" class="muted tc">暂无触发 UA 告警的成员</td></tr>') + '</tbody>';

    const obs = d.observed_uas || [];
    document.getElementById('secObservedCount').textContent = `${obs.length} 条`;
    const denySet = new Set(d.denylist_patterns || []);
    const allowSet = new Set(d.allowlist_patterns || []);
    const oRows = obs.map(o => {
      const ua = o.user_agent || '<empty>';
      const vCls = (o.verdict === 'flagged' || o.verdict === 'blocked') ? 'b-err' : (o.verdict === 'allowed' ? 'b-ok' : 'b-dim');
      const vTxt = o.verdict === 'blocked' ? '已拦截' : (o.verdict === 'flagged' ? '告警' : (o.verdict === 'allowed' ? '白名单' : '普通'));
      const inDeny = denySet.has(ua);
      const inAllow = allowSet.has(ua);
      const lastSeen = o.last_seen ? fmtBjtTs(o.last_seen) : '--';
      return `<tr>
        <td class="mono" style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escAttr(ua)}">${escAttr(ua)}</td>
        <td class="tc nowrap"><span class="badge ${vCls}">${vTxt}</span></td>
        <td class="mono muted" style="font-size:0.76rem;">${escAttr(o.matched_rule || '--')}</td>
        <td class="tc tnum nowrap">${o.request_count || 0}</td>
        <td class="tc tnum nowrap">${o.distinct_users || 0}</td>
        <td class="tc muted nowrap" style="font-size:0.76rem;">${escAttr(lastSeen)}</td>
        <td class="tc"><div class="row-flex jc">
          ${inAllow
            ? `<button class="btn btn-ghost btn-sm" data-ua="${escAttr(ua)}" onclick="secQuickRule('remove_allow', this.dataset.ua)">移白</button>`
            : `<button class="btn btn-tonal btn-sm" data-ua="${escAttr(ua)}" onclick="secQuickRule('allow', this.dataset.ua)">加白</button>`}
          ${inDeny
            ? `<button class="btn btn-ghost btn-sm" data-ua="${escAttr(ua)}" onclick="secQuickRule('remove_deny', this.dataset.ua)">移黑</button>`
            : `<button class="btn btn-red btn-sm" data-ua="${escAttr(ua)}" onclick="secQuickRule('deny', this.dataset.ua)">拉黑</button>`}
        </div></td>
      </tr>`;
    }).join('');
    document.getElementById('secObservedTable').innerHTML =
      '<thead><tr><th>User-Agent</th><th class="tc">判定</th><th>命中规则</th><th class="tc">请求数</th><th class="tc">用户数</th><th class="tc">最近出现</th><th class="tc">快捷规则</th></tr></thead><tbody>' +
      (oRows || '<tr><td colspan="7" class="muted tc">暂无 /v1 User-Agent 观测记录</td></tr>') + '</tbody>';
  } catch (e) { toast(e.message); }
}
async function saveSecurityPolicy() {
  const payload = {
    mode: document.getElementById('sec_mode').value,
    denylist_patterns: document.getElementById('sec_denylist').value,
    allowlist_patterns: document.getElementById('sec_allowlist').value,
  };
  try {
    await api('/__zy/admin/model-security/policy', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    toast('安全策略已保存');
    loadSecurityTab();
  } catch (e) { toast(e.message); }
}
async function secQuickRule(action, pattern) {
  try {
    await api('/__zy/admin/model-security/quick-rule', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ action, pattern })
    });
    toast('已更新 UA 规则');
    loadSecurityTab();
  } catch (e) { toast(e.message); }
}
async function secUserAction(did, action) {
  let reason = '';
  if (action === 'ban') {
    const r = prompt('请输入封禁原因（可选）：', '检测到异常脚本或聚合器转发');
    if (r === null) return;
    reason = r.trim();
  } else if (action === 'revoke_lease') {
    if (!confirm('确认吊销该用户的当前饭票？其酒馆调用将暂停直至重新核验。')) return;
  }
  try {
    await api(`/__zy/admin/model-security/users/${encodeURIComponent(did)}/action`, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ action, reason })
    });
    toast('操作已完成');
    loadSecurityTab();
  } catch (e) { toast(e.message); }
}

/* ==================== 6/7/8. LOGS, SETTINGS, OPS ==================== */
async function loadLogsTab() {
  const q = encodeURIComponent(document.getElementById('logSearch').value.trim());
  try {
    const d = await api(`/__zy/admin/logs?limit=120&search=${q}`);
    const rows = (d.items || []).map(l => {
      const uaText = l.client_ua || '--';
      const uaHtml = `${l.ua_flagged ? '<span class="badge b-err" style="margin-right:4px;">UA告警</span>' : ''}<span class="mono muted" style="font-size:0.74rem;display:inline-block;max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:middle;" title="${escAttr(uaText)}">${escAttr(uaText)}</span>${l.client_ip ? `<div class="muted mono" style="font-size:0.72rem;">${escAttr(l.client_ip)}</div>` : ''}`;
      return `<tr>
      <td class="muted nowrap">${escAttr(fmtBjtTs(l.ts))}</td>
      <td><b>${escAttr(l.key_name)}</b></td>
      <td class="nowrap"><span class="badge b-info">${escAttr(l.protocol)}</span> <span class="mono">${escAttr(l.model)}</span> <span class="badge b-primary">${escAttr(l.bucket_id)}</span></td>
      <td class="tc nowrap"><span class="badge ${l.status_code === 200 ? 'b-ok' : 'b-err'}">${l.status_code}</span></td>
      <td class="tc nowrap">${Math.round(l.duration_ms)} ms</td>
      <td class="tc nowrap">${l.total_tokens || 0}</td>
      <td>${uaHtml}</td>
      <td class="muted">${escAttr(l.error_message || (l.has_payload ? '已留存' : '隐私隔离'))}</td>
    </tr>`;
    }).join('');
    document.getElementById('logsTable').innerHTML =
      '<thead><tr><th>时间</th><th>Key</th><th>协议 / 模型 / 桶</th><th class="tc">状态</th><th class="tc">耗时</th><th class="tc">Tokens</th><th>客户端 UA / IP</th><th>说明</th></tr></thead><tbody>' +
      (rows || '<tr><td colspan="8" class="muted tc">暂无调用记录</td></tr>') + '</tbody>';
  } catch (e) { toast(e.message); }
}
const DEFAULT_MAINT_MSG = '雲妈小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
const SETTINGS_KEYS = [
  'site_title', 'public_base_url', 'discord_client_id', 'discord_allowed_guild_ids',
  'discord_guild_name', 'discord_redirect_uri',
  'discord_auth_mode', 'global_save_payload', 'site_announcement',
  'gate_subtitle', 'discord_required_role_ids', 'discord_blocked_role_ids',
  'portal_activation_days', 'discord_reverify_hours',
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
