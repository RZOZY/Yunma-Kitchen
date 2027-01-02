/* 单发与批量直发共用的模型池清单：只含启用中的三主力，按固定顺序返回池 ID。
   后端已下发清单时以其为准，空清单或主力池全部停用均返回空数组；两处清单都未加载时才回退默认三池 */
const DU_NO_BUCKET_TEXT = '当前无启用中的主力模型池，暂不可直发';
function duBucketChoices() {
  /* window._BUCKETS 初始即为空数组，须凭 _BUCKETS_LOADED 区分「尚未加载」与「已加载但为空」 */
  const authoritative = window._BUCKETS_LOADED === true;
  const loaded = Array.isArray(window._BUCKETS) && (authoritative || window._BUCKETS.length > 0) ? window._BUCKETS : null;
  const overview = DU_LAST && Array.isArray(DU_LAST.buckets) ? DU_LAST.buckets : null;
  const list = overview || loaded;
  if (!list) return [...DU_DEFAULT_BUCKETS];
  const state = new Map();
  for (const b of list) {
    const o = b && typeof b === 'object' ? b : { id: b };
    const id = String(o.bucket_id || o.id || '');
    state.set(id, !([false, 0, '0', 'false'].includes(o.enabled) || o.is_retired || o.retired || o.is_retired_model));
  }
  return DU_DEFAULT_BUCKETS.filter(id => state.get(id) === true);
}
/* 直发弹窗的模型池下拉与提交按钮，与批量直发同源；无可选池时一并禁用。返回可选池数量 */
function duFillGrantBuckets() {
  const ids = duBucketChoices();
  const sel = document.getElementById('gdBucketId');
  if (sel) {
    const nameOf = id => {
      const hit = (window._BUCKETS || []).find(b => b && String(b.id || '') === id);
      return (hit && hit.display_name) || id;
    };
    /* 弹窗打开期间后台刷新清单时，保留已选中的池 */
    const modal = document.getElementById('modalGrantDirect');
    const picked = modal && modal.classList.contains('open') ? sel.value : '';
    sel.innerHTML = ids.length
      ? ids.map(id => `<option value="${escAttr(id)}">${escHtml(nameOf(id))}</option>`).join('')
      : '<option value="">暂无启用中的模型池</option>';
    if (picked && ids.includes(picked)) sel.value = picked;
    sel.disabled = !ids.length;
  }
  const submit = document.querySelector('#modalGrantDirect [data-adm-action="grant-submit"]');
  if (submit) submit.disabled = !ids.length;
  return ids.length;
}
/* 直发失败提示：原样展示服务端文案，仅遮蔽夹带的长数字 ID */
function duGrantErrorText(e) {
  return admScrubText(String((e && e.message) || '').trim()) || '直发失败，请稍后重试';
}
/* 批量直发逐人返回结果：汇总句不含失败原因，需从失败行提取并去重 */
function duGrantBatchText(r, n, okText) {
  const rows = Array.isArray(r && r.results) ? r.results : [];
  const why = [...new Set(rows.filter(x => x && x.ok === false)
    .map(x => String(x.message || x.detail || x.error || '').trim()).filter(Boolean))].slice(0, 3).join('；');
  const base = duBatchResultText(r, n, okText);
  return why && !base.includes(why) ? admScrubText(`${why}（${base}）`) : base;
}
async function duBatchGrantDirect() {
  const refs = [...duSelectedIds];
  const n = refs.length;
  if (!n || DU_BUSY) return;
  const buckets = duBucketChoices();
  if (!buckets.length) { toast(DU_NO_BUCKET_TEXT); return; }
  const listTxt = buckets.map((b, i) => `${i + 1}. ${b}`).join('\n');
  const pick = prompt(`批量直发 · 第 1 步：选择模型池（输入序号或池 ID）\n${listTxt}`, '1');
  if (pick == null) return;
  const pk = String(pick).trim();
  const idx = /^\d+$/.test(pk) ? Number(pk) - 1 : -1;
  const bucket_id = idx >= 0 && idx < buckets.length ? buckets[idx] : pk;
  if (!bucket_id) { toast('未选择模型池'); return; }
  if (!buckets.includes(bucket_id)) { toast('模型池不存在或未启用：' + bucket_id); return; }
  const qRaw = prompt(`批量直发 · 第 2 步：每人额度（次数，正整数）\n模型池：${bucket_id}`, '10');
  if (qRaw == null) return;
  const quota = Number(String(qRaw).trim());
  if (!Number.isInteger(quota) || quota < 1) { toast('额度必须为正整数'); return; }
  const eRaw = prompt('批量直发 · 第 3 步：过期策略\n留空或输入 cycle = 用到下一常规锅开奖\n输入分钟数（1~10080）= 自定义时长', 'cycle');
  if (eRaw == null) return;
  const ev = String(eRaw).trim().toLowerCase();
  const body = { targets: refs, action: 'grant_direct', bucket_id, quota, expire_mode: 'cycle' };
  let expTxt = '到下一常规锅开奖';
  if (ev && ev !== 'cycle') {
    const mins = Number(ev);
    if (!Number.isInteger(mins) || mins < 1 || mins > 10080) { toast('有效期必须为 1 至 10080 分钟'); return; }
    body.expire_mode = 'custom';
    body.duration_minutes = mins;
    expTxt = `${mins} 分钟`;
  }
  const validTargets = duTargetsOf([...duSelectedIds]);
  const count = validTargets.length;
  if (!count) { toast('选中的成员缺少有效目标标识'); return; }
  if (!confirm(`确认为选中的 ${count} 位成员直发饭票？\n模型池：${bucket_id}\n每人额度：${quota}\n有效期：${expTxt}`)) return;
  body.targets = body.discord_ids = validTargets;
  DU_BUSY = true;
  syncDuSelectionUi();
  try {
    const r = await admPostJson('/__zy/admin/discord-users/batch', body);
    toast(duGrantBatchText(r, count, '已为 ' + count + ' 位成员直发 ' + bucket_id + ' × ' + quota));
    await loadKeysTab();
  } catch (e) { toast(duGrantErrorText(e)); }
  finally {
    DU_BUSY = false;
    syncDuSelectionUi();
  }
}
function duGrantDirect() {
  if (duSelectedIds.size !== 1) { toast('直发饭票仅支持单选 1 位成员'); return; }
  if (!duBucketChoices().length) { toast(DU_NO_BUCKET_TEXT); return; }
  const selU = DU_USERS.get([...duSelectedIds][0]) || {};
  const uname = admClean(selU.username).replace(/^@/, '');
  const targetCode = (uname && !ADM_RAW_ID_RE.test(uname) && !admHasInlineRawId(uname))
    ? '@' + uname
    : (admClean(selU.member_ref) || '');
  /* 统一入口：openGrantDirectModal 会重置有效期为「到下一锅开奖」并刷新到期预估 */
  if (typeof openGrantDirectModal === 'function') openGrantDirectModal();
  else {
    if (typeof gdResetExpire === 'function') gdResetExpire();
    openModal('modalGrantDirect');
  }
  duFillGrantBuckets();
  const inp = document.getElementById('gdDiscordId');
  if (inp) inp.value = targetCode;
}

/* ---------- 封禁理由弹窗 ---------- */
function openBanReasonModal() {
  const n = duSelectedIds.size;
  if (!n) return;
  const t = document.getElementById('banTargetText');
  if (t) {
    if (n === 1) {
      const u = DU_USERS.get([...duSelectedIds][0]) || {};
      t.innerHTML = `即将封禁 <b>${duEsc(duName(u))}</b>，封禁后进入「封禁」列表。`;
    } else {
      t.innerHTML = `即将封禁 <b class="tnum">${n}</b> 位成员，封禁后进入「封禁」列表。`;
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
  const targets = duTargetsOf(ids);
  if (!targets.length) { toast('选中的成员缺少有效目标标识，无法提交封禁'); return; }
  const reasonInput = document.getElementById('banReasonInput');
  const reason = String((reasonInput || {}).value || '').trim();
  if (reasonInput) reasonInput.value = '';
  banSyncPills();
  const body = { discord_ids: targets, targets, action: 'ban' };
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
    toast(duBatchResultText(r, targets.length, `已封禁 ${targets.length} 人`));
    await loadKeysTab();
  } catch (e) { toast(e.message); }
  finally {
    DU_BUSY = false;
    if (btn) btn.disabled = false;
    syncDuSelectionUi();
  }
}

/* ---------- 身份组门禁（四态准入 + 最低等级线 + 预览 / 实时复核移出） ---------- */
let PR_ROLES = [];
/* 快照为 null 表示开关关闭。草稿按 ID 选组，接口只保存等级线的优先级。 */
let PR_PRE_ACCESS = null;
const PR_MANUAL_COSMETIC = new Set();
let PR_RANKED_ID = '';
let PR_MIN_RANKED = null;
let PR_VERSION = null;
let PR_REQUIRE_GATE = false;
let PR_BUSY = false;
const PR_ACCESS = [['ranked', '等级阶梯'], ['whitelist', '特许白名单'], ['cosmetic', '仅展示装饰'], ['blocked', '禁入黑名单']];
/* 空值、小数与科学计数一律视为无效（NaN），绝不当作 0，否则会被静默提权为最高等级 */
function prParsePrio(raw) {
  const s = String(raw == null ? '' : raw).trim();
  if (!/^-?\d+$/.test(s)) return NaN;
  const n = Number(s);
  return Number.isSafeInteger(n) ? n : NaN;
}
/* 已绑定的 Role ID 只存内存，DOM 仅写入不透明行键；id_raw 为管理员本次手动输入的内容 */
function prBoundId(r) {
  return String(r.bound_id ?? (r.id_raw ? '' : r.role_id) ?? '').trim();
}
function prRowHtml(r, i, all) {
  const bound = prBoundId(r);
  const acc = PR_ACCESS.some(([k]) => k === r.access) ? r.access : 'cosmetic';
  const last = (all ? all.length : PR_ROLES.length) - 1;
  const prio = r.priority_raw !== undefined ? r.priority_raw : (Number.isSafeInteger(r.priority) ? String(r.priority) : String(i + 1));
  /* 两行 × 4 列：[上移 名称 RoleID 删除] / [下移 准入 优先级 删除]，删除按钮跨两行 */
  return `<div class="pr-row" data-pr-index="${i}"${bound ? ` data-pr-row-key="${duEsc(duRoleOptKey(bound))}"` : ''} data-access="${acc}">
    <button type="button" class="btn btn-ghost btn-sm pr-move pr-move-up" data-pr-move="up" data-pr-index="${i}" aria-label="上移"${i === 0 ? ' disabled' : ''}>↑</button>
    <input class="pr-name" placeholder="名称" maxlength="40" value="${duEsc(r.name || '')}" aria-label="名称" />
    <input class="mono pr-id" value="" placeholder="${bound ? '已绑定 Role ID（留空保持不变）' : 'Role ID'}" inputmode="numeric" aria-label="Role ID" />
    <button type="button" class="btn btn-ghost btn-sm pr-del" data-pr-remove="${i}" aria-label="删除" title="删除"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
    <button type="button" class="btn btn-ghost btn-sm pr-move pr-move-down" data-pr-move="down" data-pr-index="${i}" aria-label="下移"${i === last ? ' disabled' : ''}>↓</button>
    <select class="pr-access" aria-label="准入类型">${PR_ACCESS.map(([k, l]) => `<option value="${k}"${k === acc ? ' selected' : ''}>${l}</option>`).join('')}</select>
    <input class="pr-prio tnum" type="number" step="1" placeholder="优先级" value="${duEsc(prio)}" aria-label="优先级" />
  </div>`;
}
function prCollect() {
  return [...document.querySelectorAll('#prRolesList .pr-row')].map(row => {
    const typed = String(row.querySelector('.pr-id').value || '').trim();
    const bound = duRoleIdOf(row.getAttribute('data-pr-row-key'));
    return {
      role_id: typed || bound,
      bound_id: bound,
      id_raw: typed,
      name: String(row.querySelector('.pr-name').value || '').trim(),
      priority_raw: String(row.querySelector('.pr-prio').value ?? '').trim(),
      priority: prParsePrio(row.querySelector('.pr-prio').value),
      access: row.querySelector('.pr-access').value || 'cosmetic',
    };
  });
}
function renderPrimaryRolesEditor() {
  const box = document.getElementById('prRolesList');
  if (!box) return;
  box.innerHTML = PR_ROLES.length ? PR_ROLES.map(prRowHtml).join('') : '<div class="muted pr-empty">暂无身份组，点击下方新增</div>';
  /* 重绘后还原未保存的手动输入，只写 value 属性值，不进入 HTML */
  if (PR_ROLES.some(r => r.id_raw)) {
    box.querySelectorAll('.pr-id').forEach((el, i) => { el.value = PR_ROLES[i].id_raw || ''; });
  }
  renderPrGate(PR_ROLES);
}
function prSnapshot(roles, saved = {}) {
  return new Map(duAvailableRoles(roles).map(r => [r.role_id, saved[r.role_id] ?? r.access]));
}
function prLinkRoles(roles) {
  if (!PR_PRE_ACCESS || !PR_RANKED_ID) return;
  const revert = r => {
    if (r.access !== 'ranked' || PR_MANUAL_COSMETIC.has(r.role_id)) return;
    r.access = PR_PRE_ACCESS.get(r.role_id) === 'whitelist' ? 'whitelist' : 'cosmetic';
  };
  const selected = roles.find(r => r.role_id === PR_RANKED_ID && r.access !== 'blocked');
  if (!selected || !Number.isSafeInteger(selected.priority)) {
    PR_RANKED_ID = '';
    PR_MIN_RANKED = null;
    duAvailableRoles(roles).forEach(revert);
    return;
  }
  PR_MIN_RANKED = selected.priority;
  for (const r of duAvailableRoles(roles)) {
    if (PR_MANUAL_COSMETIC.has(r.role_id)) r.access = 'cosmetic';
    else if (!Number.isSafeInteger(r.priority)) revert(r);
    else if (r.priority <= PR_MIN_RANKED) r.access = 'ranked';
    else if (PR_PRE_ACCESS.get(r.role_id) === 'whitelist') r.access = 'whitelist';
    else if (r.access === 'ranked') r.access = 'cosmetic';
  }
}
/* 原地同步联动结果，避免重建正在输入的行而丢失焦点。 */
function prRefreshDraft(roles) {
  document.querySelectorAll('#prRolesList .pr-row').forEach((row, i) => {
    if (row.dataset.access === roles[i].access) return;
    row.dataset.access = roles[i].access;
    row.querySelector('.pr-access').value = roles[i].access;
  });
  renderPrGate(roles);
  prMarkStale();
}
function onPrRankedToggle(enabled) {
  if (!PR_LOADED || PR_BUSY || enabled === (PR_PRE_ACCESS !== null)) return;
  const roles = prCollect();
  if (enabled) {
    PR_PRE_ACCESS = prSnapshot(roles);
  } else {
    for (const r of duAvailableRoles(roles)) {
      r.access = PR_PRE_ACCESS.get(r.role_id) ?? r.access;
    }
    PR_PRE_ACCESS = null;
  }
  PR_RANKED_ID = '';
  PR_MIN_RANKED = null;
  prRefreshDraft(roles);
}
function onPrMinRankedChange(optKey) {
  if (!PR_LOADED || PR_BUSY || !PR_PRE_ACCESS) return;
  const roles = prCollect();
  PR_RANKED_ID = duRoleIdOf(optKey);
  prLinkRoles(roles);
  prRefreshDraft(roles);
}
function renderPrGate(roles) {
  const hasPrio = r => Number.isSafeInteger(r.priority);
  /* 有效优先级升序在前，未填写或无效的排在最后 */
  const available = duAvailableRoles(roles).sort((a, b) =>
    hasPrio(a) && hasPrio(b) ? a.priority - b.priority : Number(hasPrio(b)) - Number(hasPrio(a)));
  const ranked = available.filter(r => r.access === 'ranked');
  const nameOf = r => String(r.name || '未命名身份组');
  const toggle = document.getElementById('prRankedEnabled');
  if (toggle) toggle.checked = PR_PRE_ACCESS !== null;
  const sel = document.getElementById('prMinRanked');
  if (sel) {
    sel.innerHTML = '';
    for (const r of available.filter(hasPrio)) {
      const opt = document.createElement('option');
      opt.value = duRoleOptKey(r.role_id);
      opt.textContent = `${nameOf(r)} 及以上（优先级 ≤ ${r.priority}）`;
      sel.appendChild(opt);
    }
    sel.value = duRoleOptKey(PR_RANKED_ID);
  }
  prSyncButtons();
  const box = document.getElementById('prGateSummary');
  if (!box) return;
  const names = list => list.map(r => duEsc(nameOf(r))).join('、');
  const line = (label, text, cls) => `<div${cls ? ` class="${cls}"` : ''}><b>${label}</b>${text}</div>`;
  const byRank = PR_MIN_RANKED === null ? [] : ranked.filter(r => hasPrio(r) && r.priority <= PR_MIN_RANKED);
  const white = roles.filter(r => r.access === 'whitelist');
  const blocked = roles.filter(r => r.access === 'blocked');
  const rows = [];
  if (!available.length) rows.push(line('提示', '请先添加非禁入身份组，再启用等级线', 'warn'));
  if (PR_PRE_ACCESS && PR_MIN_RANKED === null) {
    rows.push(line('等级线', '请选择最低准入身份组', 'warn'));
  } else if (PR_MIN_RANKED === null && !white.length && !PR_REQUIRE_GATE) {
    rows.push(line('放行', '未设准入条件，除禁入组外全部放行', 'warn'));
  } else if (!byRank.length && !white.length) {
    rows.push(line('放行', '没有任何身份组可准入，保存后将全员拒入', 'err'));
  } else {
    if (byRank.length) rows.push(line('等级线内', names(byRank)));
    if (white.length) rows.push(line('白名单', names(white)));
  }
  if (PR_MIN_RANKED !== null && !PR_RANKED_ID) rows.push(line('当前等级线', `优先级 ≤ ${PR_MIN_RANKED}，暂无对应身份组`, 'warn'));
  if (!PR_PRE_ACCESS && ranked.length) rows.push(line('提示', '等级线未启用，等级阶梯组暂不赋予准入权', 'warn'));
  if (blocked.length) rows.push(line('一票否决', names(blocked)));
  box.innerHTML = rows.join('');
}
/* 结果面板：统计格子仅接收数值，文案均为静态文本 */
let PR_RESULT_KIND = '';
function prShowResult(kind, title, tiles, note) {
  const box = document.getElementById('prResult');
  if (!box) return;
  PR_RESULT_KIND = kind;
  box.classList.toggle('hidden', !kind);
  box.innerHTML = kind ? `<div class="pr-result-title">${duEsc(title)}</div>` +
    (tiles.length ? `<div class="pr-result-grid">${tiles.map(([label, n, cls]) =>
      `<div class="pr-result-tile${cls ? ' ' + cls : ''}"><b class="tnum">${duNum(n)}</b><span>${duEsc(label)}</span></div>`).join('')}</div>` : '') +
    (note ? `<div class="pr-result-note">${duEsc(note)}</div>` : '') : '';
  if (kind && box.scrollIntoView) box.scrollIntoView({ block: 'nearest' });
}
function prMarkStale() {
  if (PR_RESULT_KIND === 'preview') prShowResult('stale', '规则已修改，请重新预览影响人数', [], '');
}
let PR_LOADED = false;
function prSyncButtons() {
  const on = PR_LOADED && !PR_BUSY;
  const sel = document.getElementById('prMinRanked');
  const toggle = document.getElementById('prRankedEnabled');
  const hasRoles = sel && sel.options.length > 0;
  if (toggle) toggle.disabled = !on || (!hasRoles && !PR_PRE_ACCESS);
  if (sel) sel.disabled = !on || !hasRoles || !PR_PRE_ACCESS;
  ['prPreviewBtn', 'prSaveBtn', 'prEvictBtn', 'btnAddPrimaryRole'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.disabled = !on;
  });
  const box = document.getElementById('prRolesList');
  if (box) box.inert = PR_BUSY;
}
function prApplyGate(gate) {
  const g = gate && typeof gate === 'object' ? gate : {};
  PR_ROLES = Array.isArray(g.roles) ? g.roles : [];
  PR_MIN_RANKED = Number.isInteger(g.min_ranked_priority) ? g.min_ranked_priority : null;
  PR_VERSION = Number.isInteger(g.version) ? g.version : null;
  PR_PRE_ACCESS = PR_MIN_RANKED === null ? null : prSnapshot(PR_ROLES, g.pre_ranked_access || {});
  /* 已保存的装饰例外需还原，否则改动其他身份组的优先级会把它们误升为等级阶梯 */
  PR_MANUAL_COSMETIC.clear();
  for (const r of duAvailableRoles(PR_ROLES)) {
    if (r.access === 'cosmetic' && PR_MIN_RANKED !== null && Number.isInteger(r.priority) && r.priority <= PR_MIN_RANKED) {
      PR_MANUAL_COSMETIC.add(r.role_id);
    }
  }
  PR_RANKED_ID = duAvailableRoles(PR_ROLES).find(r => r.priority === PR_MIN_RANKED)?.role_id || '';
  PR_REQUIRE_GATE = g.require_gate === true;
  renderPrimaryRolesEditor();
}
async function openPrimaryRolesModal() {
  /* 上一次实时复核仍在进行：只重新展示弹窗，不重载以免覆盖结果 */
  if (PR_BUSY) { openModal('modalPrimaryRoles'); return; }
  PR_LOADED = false;
  prApplyGate(null);
  prShowResult('', '', [], '');
  prSyncButtons();
  const sum = document.getElementById('prGateSummary');
  if (sum) sum.textContent = '正在读取门禁规则...';
  openModal('modalPrimaryRoles');
  try {
    prApplyGate(await api('/__zy/admin/primary-roles'));
    PR_LOADED = true;
  } catch (e) {
    const box = document.getElementById('prRolesList');
    if (box) box.innerHTML = '<div class="muted pr-empty">身份组加载失败，请关闭后重试</div>';
    if (sum) sum.textContent = '';
    toast(`身份组加载失败：${e.message}`);
  }
  prSyncButtons();
}
function addPrimaryRoleRow() {
  if (!PR_LOADED || PR_BUSY) return;
  PR_ROLES = prCollect();
  const maxPrio = PR_ROLES.reduce((m, r) => Math.max(m, Number.isInteger(r.priority) ? r.priority : 0), 0);
  PR_ROLES.push({ role_id: '', name: '', priority: maxPrio + 1, access: 'cosmetic' });
  renderPrimaryRolesEditor();
  prMarkStale();
}
(function bindPrimaryRoles() {
  const box = document.getElementById('prRolesList');
  if (!box) return;
  const onEdit = e => {
    if (!PR_LOADED || PR_BUSY || !e.target || !e.target.closest) return;
    const row = e.target.closest('.pr-row');
    if (!row) return;
    const roles = prCollect();
    const role = roles[Number(row.dataset.prIndex)];
    if (e.target.matches('.pr-access')) {
      if (role.access === 'cosmetic') PR_MANUAL_COSMETIC.add(role.role_id);
      else PR_MANUAL_COSMETIC.delete(role.role_id);
      if (role.access === 'blocked' && role.role_id === PR_RANKED_ID) prLinkRoles(roles);
    } else if (e.target.matches('.pr-prio, .pr-id') && e.type === 'change') {
      prLinkRoles(roles);
    }
    prRefreshDraft(roles);
  };
  box.addEventListener('input', onEdit);
  box.addEventListener('change', onEdit);
  box.addEventListener('click', e => {
    if (!PR_LOADED || PR_BUSY || !e.target || !e.target.closest) return;
    const mv = e.target.closest('[data-pr-move]');
    if (mv) {
      if (mv.disabled) return;
      PR_ROLES = prCollect();
      const i = Number(mv.getAttribute('data-pr-index'));
      const j = mv.getAttribute('data-pr-move') === 'up' ? i - 1 : i + 1;
      if (!Number.isInteger(i) || j < 0 || j >= PR_ROLES.length) return;
      if (!Number.isSafeInteger(PR_ROLES[i].priority) || !Number.isSafeInteger(PR_ROLES[j].priority)) {
        toast('请先填写有效整数优先级后再调整顺序');
        return;
      }
      /* 只互换两条的优先级数值，保留 10 / 20 / 30… 等原始阶梯，不再整表重编号 */
      const { priority: tmpPrio, priority_raw: tmpRaw } = PR_ROLES[i];
      PR_ROLES[i].priority = PR_ROLES[j].priority;
      PR_ROLES[i].priority_raw = PR_ROLES[j].priority_raw;
      PR_ROLES[j].priority = tmpPrio;
      PR_ROLES[j].priority_raw = tmpRaw;
      [PR_ROLES[i], PR_ROLES[j]] = [PR_ROLES[j], PR_ROLES[i]];
      prLinkRoles(PR_ROLES);
      renderPrimaryRolesEditor();
      prMarkStale();
      const again = box.querySelector(`.pr-row[data-pr-index="${j}"] [data-pr-move="${mv.getAttribute('data-pr-move')}"]`);
      if (again && !again.disabled) again.focus();
      return;
    }
    const b = e.target.closest('[data-pr-remove]');
    if (!b) return;
    PR_ROLES = prCollect();
    const [removed] = PR_ROLES.splice(Number(b.getAttribute('data-pr-remove')), 1);
    PR_MANUAL_COSMETIC.delete(removed.role_id);
    if (removed.role_id === PR_RANKED_ID) prLinkRoles(PR_ROLES);
    renderPrimaryRolesEditor();
    prMarkStale();
  });
})();
/* 收集并校验门禁规则；整行留空视为未填写，其余问题直接提示，绝不静默丢弃 */
function prBuildGate() {
  if (!PR_LOADED) { toast('身份组尚未加载成功，无法提交'); return null; }
  if (PR_VERSION === null) { toast('缺少门禁版本，请重新打开弹窗'); return null; }
  if (PR_PRE_ACCESS && PR_MIN_RANKED === null) { toast('请选择最低准入身份组或关闭等级线'); return null; }
  const roles = prCollect().filter(r => r.role_id || r.name);
  const seen = new Set();
  for (const r of roles) {
    if (!/^[1-9][0-9]{0,19}$/.test(r.role_id) || BigInt(r.role_id) >= 18446744073709551616n) {
      toast(`「${r.name || '未命名'}」的 Role ID 无效，须为 1~20 位纯数字且小于 2^64`);
      return null;
    }
    if (seen.has(r.role_id)) { toast(`「${r.name || '未命名'}」的 Role ID 与其他行重复`); return null; }
    seen.add(r.role_id);
    if (!r.name) { toast('有身份组未填写名称'); return null; }
    if (!Number.isSafeInteger(r.priority)) { toast(`「${r.name}」的优先级须为整数`); return null; }
  }
  /* 后端严格校验字段，仅提交四个约定键，剔除 priority_raw */
  const cleanRoles = roles.map(r => ({ role_id: r.role_id, name: r.name, priority: r.priority, access: r.access }));
  return { roles: cleanRoles, min_ranked_priority: PR_MIN_RANKED, require_gate: PR_REQUIRE_GATE, expected_version: PR_VERSION };
}
function prShowPreview(r) {
  const missing = duNum(r && r.missing_oauth_token_count);
  prShowResult('preview', '本地预估，尚未保存任何改动', [
    ['活跃用户', r && r.total_active_users],
    ['预计不达标', r && r.local_non_compliant_count, duNum(r && r.local_non_compliant_count) > 0 ? 'err' : 'ok'],
    ['缺少授权凭证', missing, missing > 0 ? 'warn' : ''],
  ], '移出前会向 Discord 实时复核，以最新身份组为准；缺少授权凭证的用户无法复核，将暂缓处理。');
}
function prShowEviction(r) {
  const n = k => duNum(r && r[k]);
  prShowResult('evict', `规则已保存，实时复核完成，共 ${n('total_active_users')} 人`, [
    ['复核保留', n('kept_compliant'), 'ok'],
    ['已移出', n('evicted_count'), n('evicted_count') > 0 ? 'err' : ''],
    ['网络暂缓', n('deferred_transient_count'), n('deferred_transient_count') > 0 ? 'warn' : ''],
    ['无凭证暂缓', n('deferred_unverified_count'), n('deferred_unverified_count') > 0 ? 'warn' : ''],
    ['状态已变跳过', n('deferred_stale_count')],
  ], '被移出者需重新登录，旧 Key 已失效，未用饭票免责回池；暂缓的用户未受影响，待后续复核。');
}
function prRequest(url, method, body) {
  return api(url, { method, headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
}
async function previewPrimaryRoles() {
  if (PR_BUSY) return;
  const gate = prBuildGate();
  if (!gate) return;
  PR_BUSY = true;
  prSyncButtons();
  try {
    prShowPreview(await prRequest('/__zy/admin/primary-roles/preview-eviction', 'POST', gate));
  } catch (e) { toast(e.message); }
  finally {
    PR_BUSY = false;
    prSyncButtons();
  }
}
async function savePrimaryRoles(evict) {
  if (PR_BUSY) return;
  const gate = prBuildGate();
  if (!gate) return;
  if (gate.min_ranked_priority === null && !gate.roles.some(r => r.access === 'whitelist')) {
    const impact = gate.require_gate ? '当前要求身份组准入，保存后将全员拒入。' : '保存后，除禁入组外的所有成员都可通行。';
    if (!confirm(`等级线已关闭，且没有白名单身份组。\n${impact}\n确认保存？`)) return;
    gate.allow_open_gate = true;
  }
  PR_BUSY = true;
  prSyncButtons();
  try {
    if (evict) {
      const pv = await prRequest('/__zy/admin/primary-roles/preview-eviction', 'POST', gate);
      prShowPreview(pv);
      if (!confirm(`确认保存规则并立即移出不达标用户？\n活跃用户 ${duNum(pv && pv.total_active_users)} 人，本地预计不达标 ${duNum(pv && pv.local_non_compliant_count)} 人。\n将向 Discord 逐一实时复核，明确不达标者会被清除登录与旧 Key，需重新登录。`)) return;
      prShowResult('running', '规则保存中，正在向 Discord 实时复核，请勿关闭页面...', [], '');
    }
    const r = await prRequest('/__zy/admin/primary-roles', 'PUT', { ...gate, evict_non_compliant: Boolean(evict) });
    prApplyGate(r);
    if (evict) {
      prShowEviction(r);
      const kept = duNum(r.kept_compliant);
      const evicted = duNum(r.evicted_count);
      const deferred = duNum(r.deferred_transient_count) + duNum(r.deferred_unverified_count);
      toast(`已保留合规 ${kept} 人 · 已移出并免责收票 ${evicted} 人 · 暂缓(网络/无凭证) ${deferred} 人`);
    } else {
      toast('门禁规则已保存，未移出任何用户');
      closeModal('modalPrimaryRoles');
    }
    loadKeysTab();
  } catch (e) {
    if (PR_RESULT_KIND === 'running') prShowResult('error', '本次提交未返回结果，请重新打开弹窗核对规则是否已保存', [], '');
    toast(e.message);
  } finally {
    PR_BUSY = false;
    prSyncButtons();
  }
}
