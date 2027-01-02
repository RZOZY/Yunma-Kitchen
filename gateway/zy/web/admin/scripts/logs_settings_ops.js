/* ==================== 4. 站点设置：闭站 + 图文情绪公告编辑器 ==================== */
const DEFAULT_MAINT_MSG = '雲猫小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
/* site_announcement 已由图文公告编辑器接管；循环只读取页面上存在的元素 */
const SETTINGS_KEYS = [
  'site_title', 'public_base_url', 'discord_client_id', 'discord_allowed_guild_ids',
  'discord_guild_name', 'discord_redirect_uri',
  'global_save_payload', 'gate_subtitle', 'gate_login_btn_text', 'gate_foot_hint', 'gate_rules_json',
  'site_maintenance_closed', 'site_maintenance_message',
];
const DEFAULT_GATE_RULES = [
  { icon: 'shield', text: '仅限 {guild_name} 社区成员进入', enabled: true },
  { icon: 'lock', text: '请妥善保管个人密钥，不要分享给他人', enabled: true },
  { icon: 'clock', text: '每 {cycle_days} 天需重新验证一次成员身份', enabled: true },
];
const GATE_RULE_ICONS = { shield: '盾牌', lock: '锁', clock: '时钟', spark: '闪光' };
const GATE_RULE_MAX = 6;
const gateRulesList = document.getElementById('gateRulesEditorList');
const gateRuleAdd = document.getElementById('gateRuleAddBtn');
function syncGateRuleCount() {
  const count = gateRulesList.childElementCount;
  document.getElementById('gateRuleCountLbl').textContent = `${count} / ${GATE_RULE_MAX} 条`;
  gateRuleAdd.disabled = count >= GATE_RULE_MAX;
  Array.from(gateRulesList.children).forEach((row, i) => {
    row.querySelector('.ann-item-no').textContent = '#' + (i + 1);
    row.setAttribute('aria-label', `第 ${i + 1} 条登录页规则`);
  });
}
function setGateRuleEnabled(row, enabled) {
  row.querySelector('[data-gate-toggle]').setAttribute('aria-checked', String(enabled));
  row.classList.toggle('is-off', !enabled);
  row.querySelector('.ann-item-state').textContent = enabled ? '启用' : '停用';
}
function appendGateRule(rule) {
  if (gateRulesList.childElementCount >= GATE_RULE_MAX) return;
  const row = document.createElement('div');
  row.className = 'ann-item';
  row.setAttribute('role', 'group');
  row.innerHTML = `<div class="ann-item-head">
    <span class="ann-item-no tnum"></span>
    <button type="button" role="switch" class="g-switch" data-gate-toggle aria-label="启用规则"></button>
    <span class="muted ann-item-state"></span>
    <select aria-label="规则图标" style="width:auto;flex:1;min-width:5em;">
      ${Object.entries(GATE_RULE_ICONS).map(([key, name]) => `<option value="${key}">${name}</option>`).join('')}
    </select>
    <button type="button" class="btn btn-ghost btn-sm" data-gate-remove>删除</button>
  </div>
  <textarea class="ann-text" rows="2" maxlength="80" required placeholder="规则文案（1 至 80 字）" aria-label="规则文案"></textarea>`;
  const text = row.querySelector('textarea');
  row.querySelector('select').value = rule.icon;
  text.value = rule.text;
  setGateRuleEnabled(row, rule.enabled);
  gateRulesList.appendChild(row);
  syncGateRuleCount();
  return text;
}
function renderGateRules(raw) {
  const rules = typeof raw === 'string' ? JSON.parse(raw) : (raw ?? DEFAULT_GATE_RULES);
  if (!Array.isArray(rules) || rules.length > GATE_RULE_MAX ||
      rules.some(r => !r || typeof r.text !== 'string' || typeof r.enabled !== 'boolean' ||
        !Object.hasOwn(GATE_RULE_ICONS, r.icon))) {
    throw new Error('登录页规则格式无效');
  }
  gateRulesList.replaceChildren();
  rules.forEach(appendGateRule);
  syncGateRuleCount();
}
gateRulesList.addEventListener('click', e => {
  const btn = e.target.closest('[data-gate-toggle], [data-gate-remove]');
  const row = btn && btn.closest('.ann-item');
  if (!row) return;
  if (btn.hasAttribute('data-gate-remove')) {
    row.remove();
    syncGateRuleCount();
  } else setGateRuleEnabled(row, btn.getAttribute('aria-checked') !== 'true');
});
gateRuleAdd.addEventListener('click', () => appendGateRule({ icon: 'shield', text: '', enabled: true })?.focus());
document.getElementById('gateRuleResetBtn').addEventListener('click', () => renderGateRules(DEFAULT_GATE_RULES));
function readGateRules() {
  return Array.from(gateRulesList.children, (row, i) => {
    const text = row.querySelector('textarea');
    const icon = row.querySelector('select').value;
    if (!Object.hasOwn(GATE_RULE_ICONS, icon)) throw new Error(`请选择第 ${i + 1} 条规则的图标`);
    if (!text.value.trim() || Array.from(text.value).length > 80) {
      text.focus();
      throw new Error(`第 ${i + 1} 条登录页规则须为 1 至 80 字`);
    }
    return { icon, text: text.value.trim(), enabled: row.querySelector('[role="switch"]').getAttribute('aria-checked') === 'true' };
  });
}

const ANN_MAX_ITEMS = 12;
const ANN_MAX_TEXT = 500;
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
let SETTINGS_LOAD_SEQ = 0;
/* 自动持久化：单飞锁 + 合并重放；ANN_EDIT_VER 为本地编辑版本戳，用于判断请求在途期间是否有新改动 */
/* error 为最近一次落库失败的具体原因，供『保存』合并提示 */
const ANN_PERSIST = { busy: false, pending: null, waiters: [], error: '' };
let ANN_EDIT_VER = 0;
/* 未保存检测基线：常规设置与登录页规则的原始值快照，以及最近一次已落库的公告版本戳 */
let _SETTINGS_CLEAN_SNAP = null;
let _ANN_CLEAN_VER = 0;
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
  /* 纯空草稿仅保留在本地，不提交、不阻断其他公告（尤其是刚选好的配图）落库 */
  const valid = [];
  const fail = (reason, msg) => { ANN_PERSIST.error = reason; toast(msg); return false; };
  ANN_PERSIST.error = '';
  for (let i = 0; i < ANN_ITEMS.length; i++) {
    const it = ANN_ITEMS[i];
    if (!it) continue;
    const text = String(it.text || '').trim();
    if (!text && !it.image_webp) continue;
    if (text.length > ANN_MAX_TEXT) {
      const why = `第 ${i + 1} 条公告文字超过 ${ANN_MAX_TEXT} 字`;
      return fail(why, `${why}，公告未自动保存`);
    }
    if (it.image_webp && !annValidWebp(it.image_webp)) {
      const why = `第 ${i + 1} 条公告配图不是有效的 WebP（或超过 64 KB）`;
      return fail(why, `${why}，公告未自动保存`);
    }
    valid.push({ src: it, data: annNormItem(Object.assign({}, it, { text })) });
  }
  const ver = ANN_EDIT_VER;
  try {
    const r = await api('/__zy/admin/announcements', {
      method: 'PUT', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ announcements: valid.map(v => v.data) })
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
    ANN_LEGACY_SEEDED = false;
    if (fresh) _ANN_CLEAN_VER = ver;
    annRenderKeepFocus();
    if (toastMsg && !ANN_PERSIST.pending) toast(toastMsg);
    return true;
  } catch (err) {
    return fail(err.message, '公告自动保存失败: ' + err.message);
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
      /* 先记本地改动再尝试落库：设置未加载时 persist 会拒绝写入，未保存提醒仍须生效 */
      ANN_EDIT_VER++;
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
    const nextText = String(t.value || '').slice(0, ANN_MAX_TEXT);
    if (nextText !== it.text) {
      it.text = nextText;
      ANN_EDIT_VER++;
    }
    /* 失焦提交：清空已落库公告的文字也需同步（纯空项由 persist 过滤，不提交） */
    persistAnnouncementsNow('公告已自动保存');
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
    ANN_EDIT_VER++;
    renderAnnouncementsEditor();
    persistAnnouncementsNow('公告已自动保存');
  });
})();
function syncMaintSwitchUi() {
  const inp = document.getElementById('set_site_maintenance_closed');
  const sw = document.getElementById('set_site_maintenance_closed_sw');
  const badge = document.getElementById('maintStatusBadge');
  const card = document.getElementById('announcementSettingCard') || document.getElementById('maintSettingCard');
  const closed = !inp || String(inp.value) !== '0';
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
  inp.value = String(inp.value) !== '0' ? '0' : '1';
  syncMaintSwitchUi();
}
/* 直接读取控件原始值，不做校验：未填完的规则草稿同样算未保存修改 */
function settingsSnapshot() {
  return JSON.stringify([
    SETTINGS_KEYS.map(k => document.getElementById('set_' + k)?.value ?? null),
    Array.from(gateRulesList.children, row => [
      row.querySelector('select').value,
      row.querySelector('textarea').value,
      row.querySelector('[role="switch"]').getAttribute('aria-checked') === 'true',
    ]),
  ]);
}
/* 不看 SETTINGS_LOADED：刷新在途或失败时控件仍保留草稿，须继续与上次成功加载的基线比较 */
window.settingsHasUnsavedChanges = function settingsHasUnsavedChanges() {
  if (!_SETTINGS_CLEAN_SNAP) return false;
  return ANN_PERSIST.busy
    || Boolean(ANN_PERSIST.pending)
    || ANN_EDIT_VER !== _ANN_CLEAN_VER
    || Boolean(document.getElementById('set_discord_client_secret')?.value.trim())
    || settingsSnapshot() !== _SETTINGS_CLEAN_SNAP;
};
async function loadSettingsTab() {
  const seq = ++SETTINGS_LOAD_SEQ;
  SETTINGS_LOADED = false;
  try {
    const [s, a] = await Promise.all([
      api('/__zy/admin/settings'),
      api('/__zy/admin/announcements'),
    ]);
    if (seq !== SETTINGS_LOAD_SEQ) return;
    for (const k of SETTINGS_KEYS) {
      if (k === 'gate_rules_json') {
        renderGateRules(s[k]);
        continue;
      }
      const el = document.getElementById('set_' + k);
      if (el && k === 'site_maintenance_closed') el.value = String(s[k]) === '0' ? '0' : '1';
      else if (el && s[k] !== undefined) el.value = s[k];
    }
    const msgEl = document.getElementById('set_site_maintenance_message');
    if (msgEl && !String(msgEl.value || '').trim()) msgEl.value = DEFAULT_MAINT_MSG;
    ANN_ITEMS = (Array.isArray(a && a.announcements) ? a.announcements : []).slice(0, ANN_MAX_ITEMS).map(annNormItem);
    /* 旧版单条文本公告：编辑器为空时导入为第 1 条，保存后迁移为图文公告 */
    const legacy = String(s.site_announcement || '').trim();
    ANN_LEGACY_SEEDED = !ANN_ITEMS.length && !!legacy;
    if (ANN_LEGACY_SEEDED) ANN_ITEMS.push(annNormItem({ text: legacy, enabled: true }));
    renderAnnouncementsEditor();
    syncMaintSwitchUi();
    _SETTINGS_CLEAN_SNAP = settingsSnapshot();
    _ANN_CLEAN_VER = ANN_EDIT_VER;
    SETTINGS_LOADED = true;
  } catch (e) { if (seq === SETTINGS_LOAD_SEQ) toast(e.message); }
}
async function saveSettings() {
  if (!SETTINGS_LOADED) { toast('站点设置尚未加载成功，请先刷新后再保存'); return; }
  const payload = {};
  for (const k of SETTINGS_KEYS) {
    if (k === 'gate_rules_json') {
      try { payload[k] = JSON.stringify(readGateRules()); }
      catch (e) { return toast(e.message); }
      continue;
    }
    const el = document.getElementById('set_' + k);
    if (k.startsWith('gate_') && el && el.maxLength > 0 && Array.from(el.value).length > el.maxLength) {
      el.focus();
      return toast(`${el.labels[0].textContent}最多 ${el.maxLength} 字`);
    }
    if (el) payload[k] = k === 'site_maintenance_closed' ? (String(el.value) === '0' ? '0' : '1') : el.value;
  }
  /* 须在公告持久化之前读取：persistAnnouncementsNow 成功后会重置 ANN_LEGACY_SEEDED */
  const legacyEl = document.getElementById('set_site_announcement');
  if (legacyEl) payload.site_announcement = legacyEl.value;
  else if (ANN_LEGACY_SEEDED) payload.site_announcement = '';
  const secEl = document.getElementById('set_discord_client_secret');
  const sec = secEl ? secEl.value.trim() : '';
  if (sec) payload.discord_client_secret = sec;
  /* 与提交内容同一时刻取样，保存在途期间的新修改仍算未保存 */
  const submitted = settingsSnapshot();
  /* 先经单飞队列落公告（校验与空草稿过滤规则与自动保存完全一致），成功后再写常规设置 */
  const annOk = await persistAnnouncementsNow('');
  if (!annOk) {
    toast(`公告保存失败，常规设置未提交${ANN_PERSIST.error ? `：${ANN_PERSIST.error}` : ''}`);
    return;
  }
  try {
    await api('/__zy/admin/settings', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    ANN_LEGACY_SEEDED = false;
    _SETTINGS_CLEAN_SNAP = submitted;
    if (secEl) secEl.value = '';
    toast('设置与公告已保存');
  } catch (e) { toast(`公告已保存，但常规设置保存失败：${e.message}`); }
}
initCsrf().then(() => {
  /* 取令牌时已判定失权并开始跳转，不再发起任何首屏请求 */
  if (ADM_LOCKED) return;
  /* 尽早取得绑定态与锁屏状态，使首屏树菜单拓扑立即收敛 */
  if (typeof checkAdminSession === 'function') checkAdminSession(true);
  /* 首屏强制对齐一次云端布局；随后 showTab 内的拉取会并入同一在途请求 */
  if (window.ZyLayoutPrefs) window.ZyLayoutPrefs.pull('admin', { force: true });
  /* 首屏页签已由 core_nav_tree.js 同步选定；此处只读实时页签，等待期间用户已切换并加载过的页面不再重复拉取 */
  if (!ADM_TAB_LOADED.has(ADM_ACTIVE_TAB)) showTab(ADM_ACTIVE_TAB, { pushHistory: false });
  if (typeof ADM_TREE_CTRL !== 'undefined' && ADM_TREE_CTRL) {
    if (typeof ADM_TREE_CTRL.syncIdentity === 'function') ADM_TREE_CTRL.syncIdentity();
    if (typeof ADM_TREE_CTRL.syncActive === 'function') ADM_TREE_CTRL.syncActive();
  }
  if (ADM_BOOT_FLAGS.bound) toast('管理员 Discord 已成功绑定');
  else if (ADM_BOOT_FLAGS.err) toast('操作未完成：' + ADM_BOOT_FLAGS.err);
});
