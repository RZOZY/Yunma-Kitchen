/* ==================== 2. KEYS ==================== */
/* ---------- Discord 社区成员：行选择 + 横向液态操作栏 ---------- */
const duSelectedIds = new Set();
let DU_USERS = new Map();
let DU_BUSY = false;
const DU_ACTION_LABELS = {
  extend: '续期', reverify: '复核', set_tier: '改档位', clear_ua_flags: '清告警',
  reset_key: '重置Key', ban: '封禁', unban: '解封',
};
function duSetTiers(tiers, users) {
  const sel = document.getElementById('duBatchTierSel');
  if (!sel) return;
  let ids = [];
  if (Array.isArray(tiers) && tiers.length) {
    ids = tiers.map(t => (t && typeof t === 'object') ? [String(t.id || t.tier_id || ''), String(t.name || t.label || t.id || t.tier_id || '')] : [String(t), String(t)]);
  } else {
    ids = [...new Set((users || []).map(u => String(u.tier_id || '')).filter(Boolean))].map(t => [t, t]);
  }
  ids = ids.filter(([id]) => id);
  const prev = sel.value;
  sel.innerHTML = '<option value="">选择档位</option>' + ids.map(([id, label]) =>
    `<option value="${escAttr(id)}">${escAttr(label === id ? id : label + ' (' + id + ')')}</option>`).join('');
  if (prev && ids.some(([id]) => id === prev)) sel.value = prev;
}
function syncDuSelectionUi() {
  const n = duSelectedIds.size;
  document.querySelectorAll('#dcUsersTable tr.du-row').forEach(tr => {
    const on = duSelectedIds.has(tr.dataset.did);
    tr.classList.toggle('selected', on);
    tr.setAttribute('aria-selected', on ? 'true' : 'false');
    const cb = tr.querySelector('.du-row-cb');
    if (cb) cb.checked = on;
  });
  const all = document.getElementById('duSelectAll');
  if (all) {
    const total = DU_USERS.size;
    all.checked = total > 0 && n === total;
    all.indeterminate = n > 0 && n < total;
  }
  const txt = document.getElementById('duSelText');
  if (txt) {
    if (!n) txt.textContent = '点击上方成员行或勾选框进行操作';
    else if (n === 1) {
      const u = DU_USERS.get([...duSelectedIds][0]) || {};
      txt.innerHTML = `已选 1 人 · <b>${escAttr(u.global_name || u.username || [...duSelectedIds][0])}</b>`;
    } else txt.textContent = `已选 ${n} 人`;
  }
  const clr = document.getElementById('duClearBtn');
  if (clr) clr.classList.toggle('hidden', !n);
  const bar = document.getElementById('duActionBar');
  if (bar) bar.classList.toggle('active', n > 0);
  document.querySelectorAll('#duActionBar [data-du-act]').forEach(el => {
    const singleOnly = el.hasAttribute('data-du-single');
    el.disabled = DU_BUSY || !n || (singleOnly && n !== 1);
  });
}
function duClearSelection() {
  duSelectedIds.clear();
  syncDuSelectionUi();
}
(function bindDuTable() {
  const tbl = document.getElementById('dcUsersTable');
  if (!tbl) return;
  tbl.addEventListener('change', e => {
    const t = e.target;
    if (!t) return;
    if (t.id === 'duSelectAll') {
      if (t.checked) DU_USERS.forEach((_, id) => duSelectedIds.add(id));
      else duSelectedIds.clear();
      syncDuSelectionUi();
    } else if (t.classList && t.classList.contains('du-row-cb')) {
      if (t.checked) duSelectedIds.add(t.dataset.did); else duSelectedIds.delete(t.dataset.did);
      syncDuSelectionUi();
    }
  });
  tbl.addEventListener('click', e => {
    const t = e.target;
    if (!t || !t.closest) return;
    if (t.closest('input, button, a, select, textarea, label')) return;
    const tr = t.closest('tr.du-row');
    if (!tr) return;
    const sel = window.getSelection ? String(window.getSelection()) : '';
    if (sel && sel.trim()) return;
    const id = tr.dataset.did;
    if (e.ctrlKey || e.metaKey || e.shiftKey) {
      if (duSelectedIds.has(id)) duSelectedIds.delete(id); else duSelectedIds.add(id);
    } else if (duSelectedIds.size === 1 && duSelectedIds.has(id)) {
      duSelectedIds.clear();
    } else {
      duSelectedIds.clear();
      duSelectedIds.add(id);
    }
    syncDuSelectionUi();
  });
})();
async function duBatch(action) {
  const n = duSelectedIds.size;
  if (!n || DU_BUSY || !DU_ACTION_LABELS[action]) return;
  const body = { discord_ids: [...duSelectedIds], action };
  if (action === 'set_tier') {
    const tier = (document.getElementById('duBatchTierSel') || {}).value || '';
    if (!tier) { toast('请先选择目标档位'); return; }
    body.tier_id = tier;
  } else if (action === 'reset_key') {
    if (!confirm(`确认为选中的 ${n} 位成员重置 Key？旧 Key 将立即失效，今日已用次数保留。`)) return;
  } else if (action === 'ban') {
    openBanReasonModal();
    return;
  }
  DU_BUSY = true;
  syncDuSelectionUi();
  try {
    const r = await api('/__zy/admin/discord-users/batch', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
    });
    const affected = r && (r.affected ?? r.updated ?? r.count);
    toast((r && r.message) || `已对 ${affected != null ? affected : n} 位成员执行「${DU_ACTION_LABELS[action]}」`);
    await loadKeysTab();
  } catch (e) { toast(e.message); }
  finally {
    DU_BUSY = false;
    syncDuSelectionUi();
  }
}
function duEditSingle() {
  if (duSelectedIds.size !== 1) { toast('编辑配额仅支持单选 1 位成员'); return; }
  const did = [...duSelectedIds][0];
  const u = DU_USERS.get(did) || {};
  openEditUser(did, u.global_name || u.username || did);
}

/* ---------- 封禁理由弹窗 ---------- */
function openBanReasonModal() {
  const n = duSelectedIds.size;
  if (!n) return;
  const t = document.getElementById('banTargetText');
  if (t) {
    if (n === 1) {
      const u = DU_USERS.get([...duSelectedIds][0]) || {};
      t.innerHTML = `即将封禁 <b>${escAttr(u.global_name || u.username || [...duSelectedIds][0])}</b>，封禁后自动归入「风险黑名单」。`;
    } else {
      t.innerHTML = `即将封禁 <b class="tnum">${n}</b> 位成员，封禁后自动归入「风险黑名单」。`;
    }
  }
  const inp = document.getElementById('banReasonInput');
  if (inp) inp.value = '';
  banSyncPills();
  openModal('modalBanReason');
  setTimeout(() => { if (inp) inp.focus(); }, 60);
}
function banPickReason(btn) {
  const inp = document.getElementById('banReasonInput');
  if (inp && btn) inp.value = btn.dataset.reason || '';
  banSyncPills();
}
function banSyncPills() {
  const v = String((document.getElementById('banReasonInput') || {}).value || '').trim();
  document.querySelectorAll('#banReasonPills .ban-pill').forEach(b => b.classList.toggle('active', b.dataset.reason === v));
}
async function confirmBan() {
  const ids = [...duSelectedIds];
  if (!ids.length || DU_BUSY) return;
  const reason = String((document.getElementById('banReasonInput') || {}).value || '').trim();
  const body = { discord_ids: ids, action: 'ban' };
  if (reason) body.ban_reason = reason;
  const btn = document.getElementById('banConfirmBtn');
  if (btn) btn.disabled = true;
  DU_BUSY = true;
  syncDuSelectionUi();
  try {
    const r = await api('/__zy/admin/discord-users/batch', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
    });
    closeModal('modalBanReason');
    ids.forEach(id => duSelectedIds.delete(id));
    duOptimisticSet(ids, true, reason);
    const affected = r && (r.affected ?? r.updated ?? r.count);
    toast(`已封禁 ${affected != null ? affected : ids.length} 人，已归入风险黑名单`);
    duRefreshBothPanels();
  } catch (e) { toast(e.message); }
  finally {
    if (btn) btn.disabled = false;
    DU_BUSY = false;
    syncDuSelectionUi();
  }
}

/* ---------- 风险黑名单：封禁名单（按理由分组） ---------- */
const BL = { users: [], reason: '__all__', selected: new Set(), busy: false };
function fmtBjtDate(d) {
  try {
    let date = d instanceof Date ? d : (d ? new Date(Number(d) > 1e12 ? Number(d) : Number(d) * 1000) : new Date());
    if (isNaN(date.getTime())) date = new Date();
    return new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(date);
  } catch { return ''; }
}
function bjtClockParts(date) {
  const out = {};
  try {
    new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
      .formatToParts(date).forEach(p => { out[p.type] = p.value; });
  } catch {}
  if (out.hour === '24') out.hour = '00';
  return out;
}
function fmtBjtTs(ts) {
  const n = Number(ts || 0);
  if (!n) return '--';
  try { return new Date((n > 1e12 ? n : n * 1000)).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }); } catch { return '--'; }
}
function blReasonOf(u) { return String((u && (u.ban_reason || u.banned_reason)) || '').trim() || '未填理由'; }
function blSetUsers(list) {
  BL.users = Array.isArray(list) ? list.filter(u => u && u.discord_id != null) : [];
  const ids = new Set(BL.users.map(u => String(u.discord_id)));
  BL.selected.forEach(id => { if (!ids.has(id)) BL.selected.delete(id); });
  if (BL.reason !== '__all__' && !BL.users.some(u => blReasonOf(u) === BL.reason)) BL.reason = '__all__';
  renderBlBanned();
}
function blPickReason(reason) {
  BL.reason = reason || '__all__';
  renderBlBanned();
}
function blVisibleUsers() {
  return BL.reason === '__all__' ? BL.users : BL.users.filter(u => blReasonOf(u) === BL.reason);
}
function renderBlBanned() {
  const box = document.getElementById('blBannedBox');
  if (!box) return;
  const cnt = document.getElementById('blBannedCount');
  if (cnt) cnt.textContent = `${BL.users.length} 人`;
  const counts = new Map();
  BL.users.forEach(u => { const r = blReasonOf(u); counts.set(r, (counts.get(r) || 0) + 1); });
  const pills = document.getElementById('blReasonPills');
  if (pills) {
    const sorted = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
    pills.innerHTML = BL.users.length
      ? `<button type="button" class="bl-pill${BL.reason === '__all__' ? ' active' : ''}" data-reason="__all__" onclick="blPickReason(this.dataset.reason)">全部 (${BL.users.length})</button>` +
        sorted.map(([r, n]) => `<button type="button" class="bl-pill${BL.reason === r ? ' active' : ''}" data-reason="${escAttr(r)}" onclick="blPickReason(this.dataset.reason)">${escAttr(r)} (${n})</button>`).join('')
      : '';
  }
  if (!BL.users.length) {
    box.innerHTML = '<div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无封禁成员</div></div>';
    syncBlSelectionUi();
    return;
  }
  const rows = blVisibleUsers().map(u => {
    const did = String(u.discord_id);
    const on = BL.selected.has(did);
    return `<tr class="bl-row${on ? ' selected' : ''}" data-did="${escAttr(did)}">
      <td class="tc du-cb-col"><input type="checkbox" class="bl-row-cb du-cb" data-did="${escAttr(did)}"${on ? ' checked' : ''} aria-label="选择 ${escAttr(u.global_name || u.username || did)}" /></td>
      <td><b>${escAttr(u.global_name || u.username || did)}</b><div class="muted mono" style="font-size:0.75rem;">${escAttr(did)}</div></td>
      <td class="tc nowrap"><span class="badge b-primary">${escAttr(u.tier_id || '--')}</span></td>
      <td><span class="badge b-err">${escAttr(blReasonOf(u))}</span>${u.banned_at ? `<div class="muted tnum" style="font-size:0.72rem;">${escAttr(fmtBjtTs(u.banned_at))}</div>` : ''}</td>
      <td class="tc"><button type="button" class="btn btn-green btn-sm" data-did="${escAttr(did)}" onclick="event.stopPropagation(); blUnban([this.dataset.did])">解封</button></td>
    </tr>`;
  }).join('');
  box.innerHTML = `<div style="overflow-x:auto;"><table id="blBannedTable">
    <thead><tr><th class="tc du-cb-col"><input type="checkbox" id="blSelectAll" class="du-cb" aria-label="全选封禁成员" /></th><th>成员</th><th class="tc">档位</th><th>封禁理由</th><th class="tc">操作</th></tr></thead>
    <tbody>${rows || '<tr><td colspan="5" class="muted tc">该理由下暂无成员</td></tr>'}</tbody></table></div>`;
  syncBlSelectionUi();
}
function syncBlSelectionUi() {
  const visible = blVisibleUsers().map(u => String(u.discord_id));
  document.querySelectorAll('#blBannedBox tr.bl-row').forEach(tr => {
    const on = BL.selected.has(tr.dataset.did);
    tr.classList.toggle('selected', on);
    const cb = tr.querySelector('.bl-row-cb');
    if (cb) cb.checked = on;
  });
  const all = document.getElementById('blSelectAll');
  if (all) {
    const selVisible = visible.filter(id => BL.selected.has(id)).length;
    all.checked = visible.length > 0 && selVisible === visible.length;
    all.indeterminate = selVisible > 0 && selVisible < visible.length;
  }
  const n = BL.selected.size;
  const txt = document.getElementById('blSelText');
  if (txt) txt.textContent = n ? `已选 ${n} 人` : '勾选成员后可批量解封';
  const btn = document.getElementById('blBulkUnbanBtn');
  if (btn) btn.disabled = BL.busy || !n;
  const bar = document.getElementById('blBulkBar');
  if (bar) bar.classList.toggle('hidden', !BL.users.length);
}
(function bindBlBox() {
  const box = document.getElementById('blBannedBox');
  if (!box) return;
  box.addEventListener('change', e => {
    const t = e.target;
    if (!t) return;
    if (t.id === 'blSelectAll') {
      blVisibleUsers().forEach(u => { const id = String(u.discord_id); if (t.checked) BL.selected.add(id); else BL.selected.delete(id); });
      syncBlSelectionUi();
    } else if (t.classList && t.classList.contains('bl-row-cb')) {
      if (t.checked) BL.selected.add(t.dataset.did); else BL.selected.delete(t.dataset.did);
      syncBlSelectionUi();
    }
  });
  box.addEventListener('click', e => {
    const t = e.target;
    if (!t || !t.closest || t.closest('input, button, a, select, textarea, label')) return;
    const tr = t.closest('tr.bl-row');
    if (!tr) return;
    const sel = window.getSelection ? String(window.getSelection()) : '';
    if (sel && sel.trim()) return;
    const id = tr.dataset.did;
    if (BL.selected.has(id)) BL.selected.delete(id); else BL.selected.add(id);
    syncBlSelectionUi();
  });
})();
async function blUnban(ids) {
  ids = (ids || []).filter(Boolean);
  if (!ids.length || BL.busy) return;
  if (ids.length > 1 && !confirm(`确认解封选中的 ${ids.length} 位成员？解封后将回到「用户密钥 → 社区成员」。`)) return;
  BL.busy = true;
  syncBlSelectionUi();
  try {
    const r = await api('/__zy/admin/discord-users/batch', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ discord_ids: ids, action: 'unban' })
    });
    ids.forEach(id => BL.selected.delete(id));
    duOptimisticSet(ids, false);
    const affected = r && (r.affected ?? r.updated ?? r.count);
    toast(`已解封 ${affected != null ? affected : ids.length} 人，已回到社区成员`);
    duRefreshBothPanels();
  } catch (e) { toast(e.message); }
  finally { BL.busy = false; syncBlSelectionUi(); }
}
function blUnbanSelected() { blUnban([...BL.selected]); }
async function loadBlacklistBanned(d) {
  if (d && Array.isArray(d.banned_users)) { blSetUsers(d.banned_users); return; }
  try {
    const k = await api('/__zy/admin/keys-overview');
    blSetUsers(((k && k.discord_users) || []).filter(u => u && u.is_banned === true));
  } catch (e) { renderBlBanned(); }
}

let DU_LAST = null;
async function loadKeysTab() {
  try {
    const d = await api('/__zy/admin/keys-overview');
    DU_LAST = d;
    renderKeysOverview(d);
  } catch (e) { toast(e.message); }
}
function duOptimisticSet(ids, banned, reason) {
  const set = new Set((ids || []).map(String));
  if (!set.size) return;
  if (DU_LAST && Array.isArray(DU_LAST.discord_users)) {
    DU_LAST.discord_users.forEach(u => {
      if (!set.has(String(u.discord_id))) return;
      u.is_banned = banned;
      if (banned) { u.ban_reason = reason || u.ban_reason || ''; u.banned_at = Date.now() / 1000; }
    });
    renderKeysOverview(DU_LAST);
  }
  if (!banned) {
    blSetUsers(BL.users.filter(u => !set.has(String(u.discord_id))));
  } else if (!DU_LAST) {
    const extra = [...set].map(id => Object.assign({}, DU_USERS.get(id) || { discord_id: id }, { is_banned: true, ban_reason: reason || '', banned_at: Date.now() / 1000 }));
    blSetUsers(BL.users.filter(u => !set.has(String(u.discord_id))).concat(extra));
  }
}
function duRefreshBothPanels() {
  Promise.all([loadKeysTab(), loadSecurityTab()]).catch(e => console.warn('panel refresh failed', e));
}
function renderKeysOverview(d) {
  try {
    const duAll = d.discord_users || [];
    const duList = duAll.filter(u => !u.is_banned);
    const bannedUsers = duAll.filter(u => u.is_banned);
    blSetUsers(bannedUsers);
    const headStat = document.getElementById('duHeadStat');
    if (headStat) {
      headStat.innerHTML = `<span class="muted tnum">正常 ${duList.length} 人</span>` +
        (bannedUsers.length ? `<button type="button" class="du-banned-pill tnum" onclick="showTab('blacklist')">已封禁 ${bannedUsers.length} 人 →</button>` : '');
    }
    DU_USERS = new Map(duList.map(u => [String(u.discord_id), u]));
    duSelectedIds.forEach(id => { if (!DU_USERS.has(id)) duSelectedIds.delete(id); });
    duSetTiers(d.tiers, duList);
    const uRows = duList.map(u => {
      const tu = u.today_usage || {};
      const uText = Object.entries(tu).filter(([k]) => k !== '__total__').map(([k,v]) => `${k}:${v}`).join(' ') || '0';
      const revoked = u.guild_status === 'revoked';
      const actOk = Boolean(u.activation_active);
      const actUntil = u.activated_until ? fmtBjtDate(u.activated_until) : '';
      const flagCnt = Number(u.ua_flag_count || 0);
      const ipCnt = Number(u.recent_ips_count || 0);
      const penStacks = Number(u.penalty_stacks || 0);
      const frozen = Boolean(u.application_frozen);
      const guildHtml = revoked
        ? `<span class="badge b-err" title="${escAttr(u.revoke_reason || '身份已吊销')}">已吊销</span>${u.revoke_reason ? `<div class="muted" style="font-size:0.72rem;">${escAttr(u.revoke_reason)}</div>` : ''}`
        : `<span class="badge b-ok">在群有效</span>${u.has_oauth_token ? '<div class="muted" style="font-size:0.72rem;">支持复核</div>' : ''}`;
      const actHtml = actOk
        ? `<span class="badge b-primary">饭票有效</span>${actUntil ? `<div class="muted tnum" style="font-size:0.72rem;">至 ${escAttr(actUntil)}</div>` : ''}`
        : `<span class="badge b-warn">待续期</span>`;
      const debuffHtml = frozen
        ? `<span class="badge b-err" title="${escAttr(u.freeze_reason || '')}">冻结 (${penStacks}层)</span>`
        : (penStacks > 0 ? `<span class="badge b-warn">${penStacks} 层 DEBUFF</span>` : '<span class="badge b-dim">0 层</span>');
      const secHtml = `${flagCnt > 0 ? `<span class="badge b-err" title="${escAttr(u.last_flagged_ua || '')}">UA告警 ${flagCnt}</span>` : '<span class="badge b-dim">正常</span>'}<div class="muted tnum" style="font-size:0.72rem;">IP ${ipCnt}</div>`;
      const did = String(u.discord_id);
      const isSel = duSelectedIds.has(did);
      return `<tr class="du-row${isSel ? ' selected' : ''}" data-did="${escAttr(did)}" aria-selected="${isSel}">
        <td class="tc du-cb-col"><input type="checkbox" class="du-row-cb du-cb" data-did="${escAttr(did)}" aria-label="选择 ${escAttr(u.global_name || u.username)}"${isSel ? ' checked' : ''} /></td>
        <td><b>${escAttr(u.global_name || u.username)}</b><div class="muted mono" style="font-size:0.76rem;">${escAttr(u.discord_id)}</div></td>
        <td class="tc nowrap"><span class="badge b-primary">${escAttr(u.tier_id)}</span></td>
        <td class="mono">${escAttr(uText)}</td>
        <td class="tc nowrap">${escAttr(u.custom_rpm_limit ?? '默认')}</td>
        <td class="tc nowrap">${guildHtml}</td>
        <td class="tc nowrap">${actHtml}</td>
        <td class="tc nowrap">${debuffHtml}</td>
        <td class="tc nowrap">${secHtml}</td>
        <td class="tc nowrap">${u.is_banned ? '<span class="badge b-err">已封禁</span>' : '<span class="badge b-ok">正常</span>'}</td>
      </tr>`;
    }).join('');
    document.getElementById('dcUsersTable').innerHTML =
      '<thead><tr><th class="tc du-cb-col"><input type="checkbox" id="duSelectAll" class="du-cb" aria-label="全选成员" /></th><th>Discord 成员</th><th class="tc">档位</th><th>今日已用</th><th class="tc">RPM</th><th class="tc">群身份</th><th class="tc">饭票</th><th class="tc">DEBUFF / 冻结</th><th class="tc">UA/IP</th><th class="tc">账号状态</th></tr></thead><tbody>' +
      (uRows || '<tr><td colspan="10" class="muted tc">暂无 Discord 领取记录</td></tr>') + '</tbody>';
    syncDuSelectionUi();

    window._KEYS_BY_ID = {};
    const kRows = (d.keys || []).map(k => {
      window._KEYS_BY_ID[k.id] = k;
      const stCls = k.status_label === 'active' ? 'b-ok' : (k.status_label === 'disabled' ? 'b-warn' : 'b-err');
      const isManual = k.owner_type === 'manual' || !k.discord_id;
      return `<tr>
        <td><b>${escAttr(k.name)}</b><div class="muted mono" style="font-size:0.76rem;">${escAttr(k.owner_type)} · ${escAttr(k.key_preview)}</div></td>
        <td class="tc nowrap">
          <div class="row-flex jc">
            <button type="button" role="switch" class="g-switch" aria-checked="${k.enabled ? 'true' : 'false'}"
              onclick="toggleKeyField(${k.id}, 'enabled', ${!k.enabled})" title="启停该 Key"></button>
            <span class="badge ${stCls}">${escAttr(k.status_label)}</span>
          </div>
        </td>
        <td class="tc nowrap">${k.total_used} / ${k.total_limit < 0 ? '∞' : k.total_limit}</td>
        <td class="tc nowrap">
          <button class="btn ${k.save_payload ? 'btn-ghost' : 'btn-tonal'} btn-sm" onclick="toggleKeyField(${k.id}, 'save_payload', ${!k.save_payload})">
            ${k.save_payload ? '存正文' : '隐私隔离'}
          </button>
        </td>
        <td class="tc"><div class="row-flex jc">
          ${isManual ? `<button class="btn btn-ghost btn-sm" onclick="openKeyModal(window._KEYS_BY_ID[${k.id}])">编辑</button>` : ''}
          <button class="btn btn-tonal btn-sm" data-kv="${escAttr(k.key_value)}" onclick="navigator.clipboard.writeText(this.dataset.kv);toast('已复制 Key')">复制</button>
          <button class="btn btn-red btn-sm" onclick="deleteKey(${k.id})">删除</button>
        </div></td>
      </tr>`;
    }).join('');
    document.getElementById('allKeysTable').innerHTML =
      '<thead><tr><th>Key 备注</th><th class="tc">启用状态</th><th class="tc">累计用量</th><th class="tc">隐私策略</th><th class="tc">操作</th></tr></thead><tbody>' +
      (kRows || '<tr><td colspan="5" class="muted tc">暂无 API Key</td></tr>') + '</tbody>';
  } catch (e) { toast(e.message); }
}
const MK_DEFAULT_BUCKETS = [
  ['pg-gemini-4-carbon', 0],
  ['pg-gemini-4-neon', 0],
  ['pg-gemini-3.1-pro-preview', 0],
  ['pg-gemini-4-hydrogen', 0],
  ['pg-gemini-helium', 0],
  ['pg-gemini-3.8-flash', 0],
];
const MK_DEFAULT_VAL_MAP = Object.fromEntries(MK_DEFAULT_BUCKETS);
function mkShortModelLabel(bid) {
  return String(bid || '')
    .replace(/^pg-gemini-/, '')
    .replace(/-preview$/, '');
}
function mkResolvedBuckets() {
  const list = [];
  const seen = new Set();
  const live = Array.isArray(window._BUCKETS) ? window._BUCKETS.filter(b => b && b.enabled !== false && b.id) : [];
  for (const b of live) {
    const id = String(b.id);
    if (!seen.has(id)) { seen.add(id); list.push(id); }
  }
  for (const [id] of MK_DEFAULT_BUCKETS) {
    if (!seen.has(id)) { seen.add(id); list.push(id); }
  }
  return list;
}
function renderMkBucketsGrid(valuesMap, isEdit) {
  const grid = document.getElementById('mkBucketsGrid');
  if (!grid) return;
  const ids = mkResolvedBuckets();
  const ov = (valuesMap && typeof valuesMap === 'object') ? valuesMap : {};
  grid.innerHTML = ids.map(bid => {
    let val;
    if (isEdit) val = ov[bid] != null ? Number(ov[bid]) : 0;
    else val = ov[bid] != null ? Number(ov[bid]) : (MK_DEFAULT_VAL_MAP[bid] != null ? MK_DEFAULT_VAL_MAP[bid] : 0);
    if (!Number.isFinite(val)) val = 0;
    return `<div><label class="fld" title="${escAttr(bid)}">${escAttr(mkShortModelLabel(bid))} 日额</label><input type="number" data-mk-bucket="${escAttr(bid)}" value="${val}" /></div>`;
  }).join('');
}
async function openKeyModal(keyObj = null) {
  if (!Array.isArray(window._BUCKETS) || !window._BUCKETS.length) {
    try {
      const tr = await api('/__zy/admin/tier-reference');
      if (tr && Array.isArray(tr.buckets)) window._BUCKETS = tr.buckets;
    } catch {}
  }
  const isEdit = Boolean(keyObj && keyObj.id != null);
  document.getElementById('mkEditKeyId').value = isEdit ? String(keyObj.id) : '';
  document.getElementById('mkModalTitle').textContent = isEdit ? '编辑独立 Key' : '签发手工独立 Key';
  document.getElementById('mkSubmitBtn').textContent = isEdit ? '保存修改' : '创建并复制 Key';
  const expWrap = document.getElementById('mkExpWrap');
  if (expWrap) expWrap.classList.toggle('hidden', isEdit);
  document.getElementById('mkName').value = isEdit ? (keyObj.name || '') : '';
  document.getElementById('mkRpm').value = isEdit ? String(keyObj.rpm_override != null ? keyObj.rpm_override : 10) : '10';
  document.getElementById('mkTotal').value = isEdit ? String(keyObj.total_limit != null ? keyObj.total_limit : -1) : '-1';
  document.getElementById('mkExpHours').value = '';
  const am = isEdit ? (Array.isArray(keyObj.allowed_models) ? keyObj.allowed_models.join(', ') : String(keyObj.allowed_models || '')) : '';
  document.getElementById('mkModels').value = am;
  renderMkBucketsGrid(isEdit ? keyObj.bucket_limits_override : null, isEdit);
  openModal('modalNewKey');
}
function mkParseNum(el, fb) {
  if (!el) return fb;
  const raw = String(el.value).trim();
  if (raw === '') return fb;
  const n = Number(raw);
  return Number.isFinite(n) ? n : fb;
}
async function createManualKey() {
  const editId = document.getElementById('mkEditKeyId') ? document.getElementById('mkEditKeyId').value.trim() : '';
  const expH = document.getElementById('mkExpHours').value;
  const models = document.getElementById('mkModels').value.split(',').map(s => s.trim()).filter(Boolean);
  const limits = {};
  document.querySelectorAll('#mkBucketsGrid input[data-mk-bucket]').forEach(inp => {
    const bid = inp.getAttribute('data-mk-bucket');
    if (bid) limits[bid] = mkParseNum(inp, 0);
  });
  const body = {
    name: document.getElementById('mkName').value.trim() || 'friend',
    bucket_limits_override: limits,
    rpm_override: mkParseNum(document.getElementById('mkRpm'), 10),
    total_limit: mkParseNum(document.getElementById('mkTotal'), -1),
    allowed_models: models,
  };
  try {
    if (editId) {
      await api(`/__zy/admin/keys/${encodeURIComponent(editId)}`, {
        method: 'PATCH', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
      });
      toast('已保存独立 Key 修改');
    } else {
      body.expires_in_hours = expH ? Number(expH) : null;
      const r = await api('/__zy/admin/keys', {
        method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
      });
      await navigator.clipboard.writeText(r.key.key_value).catch(() => {});
      toast('已创建并复制: ' + r.key.key_preview);
    }
    closeModal('modalNewKey');
    loadKeysTab();
  } catch (e) { toast(e.message); }
}
function openEditUser(did, name) {
  document.getElementById('euDiscordId').value = did;
  document.getElementById('editUserTitle').textContent = `调整「${name}」个人额度`;
  openModal('modalEditUser');
}
async function saveUserQuota() {
  const did = document.getElementById('euDiscordId').value;
  const proVal = Number(document.getElementById('euPro').value || 25);
  const flashVal = Number(document.getElementById('euFlash').value || 50);
  try {
    await api(`/__zy/admin/discord-users/${did}`, {
      method: 'PATCH', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({
        custom_bucket_limits: {
          'pg-gemini-4-carbon': Number(document.getElementById('eu4C').value || 25),
          'pg-gemini-4-neon': Number(document.getElementById('eu4N').value || 25),
          'pg-gemini-helium': Number(document.getElementById('eu4He').value || 50),
          'pg-gemini-4-hydrogen': Number(document.getElementById('eu4H').value || 50),
          'pg-gemini-3.1-pro-preview': proVal,
          'pg-gemini-3.8-flash': flashVal,
        },
        custom_rpm_limit: Number(document.getElementById('euRpm').value || 10),
      })
    });
    toast('已保存单人额度覆写');
    closeModal('modalEditUser');
    loadKeysTab();
  } catch (e) { toast(e.message); }
}
async function toggleKeyField(id, field, val) {
  try {
    await api(`/__zy/admin/keys/${id}`, {
      method: 'PATCH', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ [field]: val })
    });
    loadKeysTab();
  } catch (e) { toast(e.message); }
}
async function deleteKey(id) {
  if (!confirm('确认删除该 Key？')) return;
  try { await api(`/__zy/admin/keys/${id}`, { method: 'DELETE' }); loadKeysTab(); }
  catch (e) { toast(e.message); }
}
async function toggleBan(did, ban) {
  try {
    await api(`/__zy/admin/discord-users/${did}`, {
      method: 'PATCH', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ is_banned: ban })
    });
    loadKeysTab();
  } catch (e) { toast(e.message); }
}

