
(function initZyPanelDeckEngine() {
  /* ---------- 固定偏好：-1 跟随出厂默认，0 明确不固定，1 明确固定 ---------- */
  const PREF_PREFIX = 'zy_layout_pref';
  const memory = new Map();
  /* 孤立代理项会让 encodeURIComponent 抛 URIError，逐字符编码并以 U+FFFD 代替 */
  const encPart = v => {
    const text = String(v == null ? '' : v);
    try { return encodeURIComponent(text); } catch (e) {}
    return Array.from(text, ch => {
      try { return encodeURIComponent(ch); } catch (e) { return '%EF%BF%BD'; }
    }).join('');
  };
  const joinKey = parts => parts.map(encPart).join('|');
  const prefKey = (surface, subjectKey, pageId, panelId) => joinKey([PREF_PREFIX, surface, subjectKey, pageId, panelId]);
  /* 仅后台全局主体与后端签发的门户主体可落盘；匿名或无效主体只留在本次会话内存 */
  const canPersist = (surface, subjectKey) =>
    (surface === 'admin' && subjectKey === 'admin:global')
    || (surface === 'portal' && /^user:u_[0-9a-f]{16}$/.test(String(subjectKey || '')));
  const cleanMode = v => (v === 1 || v === '1' ? 1 : (v === 0 || v === '0' ? 0 : -1));

  /* ---------- 本地缓存：localStorage 优先，不可写时退回本次会话内存（null 表示已删除） ---------- */
  const storeRead = key => {
    if (memory.has(key)) return memory.get(key);
    try { return localStorage.getItem(key); } catch (e) { return null; }
  };
  const storeWrite = (key, text) => {
    try { localStorage.setItem(key, text); memory.delete(key); } catch (e) { memory.set(key, text); }
  };
  const storeRemove = key => {
    try { localStorage.removeItem(key); memory.delete(key); } catch (e) { memory.set(key, null); }
  };
  const isCount = (v, min) => Number.isSafeInteger(v) && v >= min;
  const parseJson = text => {
    try { return JSON.parse(text); } catch (e) { return null; }
  };
  /* 主体屏障 (gen, epoch)：代际或重置纪元不同的单卡记录一律失效 */
  const barrierKey = (surface, subjectKey) => joinKey(['zy_layout_barrier', surface, subjectKey]);
  const sameBarrier = (a, b) => Boolean(a && b) && a.gen === b.gen && a.epoch === b.epoch;
  const compareBarrier = (a, b) => a.gen - b.gen || a.epoch - b.epoch;
  /* 初代未重置态：只有此时，屏障未知的历史点击才可能仍然有效 */
  const isPristine = b => b.gen === 1 && b.epoch === 0;
  function readBarrier(surface, subjectKey) {
    const b = parseJson(storeRead(barrierKey(surface, subjectKey)));
    return b && isCount(b.gen, 1) && isCount(b.epoch, 0) ? { gen: b.gen, epoch: b.epoch } : null;
  }
  /* 单卡记录两种形态：V2.8.1 遗留纯 "0" / "1"（无屏障信息），或带屏障与云端版本的 JSON；rev 为 0 表示尚未获云端确认 */
  function readRecord(key) {
    const text = storeRead(key);
    if (text === '0' || text === '1') return { legacy: true, mode: Number(text) };
    const r = text ? parseJson(text) : null;
    if (!r || ![-1, 0, 1].includes(r.mode) || !isCount(r.gen, 1) || !isCount(r.epoch, 0) || !isCount(r.rev, 0)) return null;
    return { legacy: false, mode: r.mode, gen: r.gen, epoch: r.epoch, rev: r.rev };
  }
  function writeRecord(key, mode, barrier, rev) {
    storeWrite(key, JSON.stringify({ v: 2, mode, gen: barrier.gen, epoch: barrier.epoch, rev }));
  }
  /* 列出某主体在本机的全部单卡记录 */
  function listRecords(surface, subjectKey) {
    const prefix = joinKey([PREF_PREFIX, surface, subjectKey]) + '|';
    const keys = new Set(memory.keys());
    try {
      for (let i = 0; i < localStorage.length; i += 1) keys.add(localStorage.key(i));
    } catch (e) {}
    const out = [];
    keys.forEach(key => {
      if (typeof key !== 'string' || !key.startsWith(prefix) || storeRead(key) === null) return;
      const parts = key.slice(prefix.length).split('|');
      try {
        out.push({ key, pageId: decodeURIComponent(parts[0]), panelId: decodeURIComponent(parts[1] || ''), record: readRecord(key) });
      } catch (e) {}
    });
    return out;
  }

  /* ---------- 云端同步：乐观写本地，防抖批量上行，静默拉取对齐 ---------- */
  const SYNC_ENDPOINTS = new Map([
    ['portal', '/api/portal/layout-prefs'],
    ['admin', '/__zy/admin/layout-prefs'],
  ]);
  const SYNC_ID = /^[a-z0-9][a-z0-9_-]{1,47}$/;
  const PUSH_DELAY_MS = 150;
  const PULL_GAP_MS = 5000;
  const PUSH_MAX_ITEMS = 64;
  const transports = new Map();
  /* surface -> 当前会话的同步状态；中止或换号时整体换新，迟到响应凭对象身份判定作废 */
  const syncStates = new Map();
  function abortSync(surface) {
    const st = syncStates.get(surface);
    if (!st) return;
    syncStates.delete(surface);
    clearTimeout(st.timer);
    st.timer = 0;
    st.dirty.clear();
    st.aborters.forEach(ctrl => { try { ctrl.abort(); } catch (e) {} });
    st.aborters.clear();
  }
  function syncStateOf(surface) {
    const subject = window.ZyLayoutPrefs.subjectKey(surface);
    const known = syncStates.get(surface);
    if (known && known.subject === subject) return known;
    abortSync(surface);
    const st = {
      subject,
      dirty: new Map(),        /* 单卡键 -> { pageId, panelId, mode, barrier }，含在途未确认项 */
      timer: 0,
      writing: false,
      again: false,
      seeding: false,
      seedOff: false,
      pulling: null,
      pulledAt: 0,
      resetting: null,
      aborters: new Set(),
    };
    syncStates.set(surface, st);
    return st;
  }
  const isLive = (surface, st) => syncStates.get(surface) === st && window.ZyLayoutPrefs.subjectKey(surface) === st.subject;
  /* 请求本身被服务端判定无效时放弃该批，避免反复重发；其余失败留待下次拉取成功后再补推 */
  const isRejected = status => [400, 409, 413, 422].includes(status);

  /* 传输适配器与 fetch 同参 (url, init)，可返回 Response 或已解析的 JSON；任何异常都折算为失败结果，绝不外抛 */
  async function syncRequest(surface, st, method, path, body) {
    const init = { method, cache: 'no-store', headers: { 'Accept': 'application/json' } };
    const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    if (ctrl) {
      init.signal = ctrl.signal;
      st.aborters.add(ctrl);
    }
    if (body) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
      init.keepalive = true;
    }
    try {
      const url = SYNC_ENDPOINTS.get(surface) + path;
      const custom = transports.get(surface);
      const res = await (custom ? custom(url, init) : fetch(url, init));
      let status = 200;
      let data = res;
      if (res && typeof res.json === 'function') {
        status = Number(res.status) || (res.ok ? 200 : 0);
        data = await res.json();
      }
      const good = status >= 200 && status < 300 && Boolean(data) && typeof data === 'object' && data.ok !== false;
      return { ok: good, status, data };
    } catch (e) {
      return { ok: false, status: Number(e && e.status) || 0, data: null };
    } finally {
      if (ctrl) st.aborters.delete(ctrl);
    }
  }

  /* 快照可位于顶层或 layout_prefs 之下；结构不符、终端不符或非当前主体时返回 null */
  function readSnapshot(surface, raw) {
    if (!raw || typeof raw !== 'object' || raw.ok === false) return null;
    const snap = raw.layout_prefs && typeof raw.layout_prefs === 'object' ? raw.layout_prefs : raw;
    if (snap.ok === false || !Array.isArray(snap.items)) return null;
    if (snap.surface !== undefined && snap.surface !== surface) return null;
    const subjectKey = window.ZyLayoutPrefs.subjectKey(surface);
    const given = typeof snap.prefs_subject === 'string' ? snap.prefs_subject.trim() : '';
    const subject = surface === 'portal' && /^u_[0-9a-f]{16}$/.test(given) ? 'user:' + given : given;
    if (!canPersist(surface, subjectKey) || subject !== subjectKey) return null;
    if (!isCount(snap.subject_gen, 1) || !isCount(snap.reset_epoch, 0)) return null;
    const items = new Map();
    snap.items.forEach(it => {
      if (!it || typeof it.page_id !== 'string' || typeof it.panel_id !== 'string' || ![-1, 0, 1].includes(it.pin_mode)) return;
      items.set(prefKey(surface, subjectKey, it.page_id, it.panel_id), { mode: it.pin_mode, rev: isCount(it.revision, 1) ? it.revision : 1 });
    });
    return { subjectKey, barrier: { gen: snap.subject_gen, epoch: snap.reset_epoch }, items };
  }
  /* 屏障未知的点击只能归入初代未重置态；一旦发生过重置或删档，便无从证明它晚于该事件，连同旧屏障的点击一并作废 */
  function settleDirty(st, barrier) {
    Array.from(st.dirty).forEach(([key, entry]) => {
      if (!entry.barrier && isPristine(barrier)) entry.barrier = barrier;
      else if (!sameBarrier(entry.barrier, barrier)) st.dirty.delete(key);
    });
  }
  /* 快照有效但屏障落后于本机 */
  function isStaleSnapshot(surface, raw) {
    const snap = readSnapshot(surface, raw);
    const known = snap && readBarrier(surface, snap.subjectKey);
    return Boolean(known) && compareBarrier(snap.barrier, known) < 0;
  }
  /*
   * 采纳云端快照并静默重绘。屏障落后于本机的快照视为迟到响应或对端尚未同步，一律丢弃；
   * 拉取、冲突与重置回执同此规则，本机屏障只进不退。
   */
  function adoptSnapshot(surface, raw) {
    const snap = readSnapshot(surface, raw);
    if (!snap) return false;
    const { subjectKey, barrier, items } = snap;
    const st = syncStateOf(surface);
    const known = readBarrier(surface, subjectKey);
    const order = known ? compareBarrier(barrier, known) : 1;
    if (order < 0) return false;
    const merge = order === 0;
    settleDirty(st, barrier);
    storeWrite(barrierKey(surface, subjectKey), JSON.stringify(barrier));

    const seedOpen = isPristine(barrier);
    const seeds = [];
    listRecords(surface, subjectKey).forEach(({ key, pageId, panelId, record }) => {
      if (items.has(key) || st.dirty.has(key)) return;
      if (record && record.legacy && seedOpen) {
        if (SYNC_ID.test(pageId) && SYNC_ID.test(panelId)) seeds.push({ key, pageId, panelId, mode: record.mode });
        return;
      }
      /* 同屏障内已获确认的记录不会从云端消失，缺失只说明这份快照较旧 */
      if (merge && record && !record.legacy && record.rev > 0 && sameBarrier(record, barrier)) return;
      storeRemove(key);
    });
    const revOf = key => {
      const local = readRecord(key);
      return local && !local.legacy && sameBarrier(local, barrier) ? local.rev : 0;
    };
    items.forEach((item, key) => {
      if (st.dirty.has(key) || (merge && revOf(key) > item.rev)) return;
      writeRecord(key, item.mode, barrier, item.rev);
    });
    st.dirty.forEach((entry, key) => {
      const item = items.get(key);
      writeRecord(key, entry.mode, barrier, Math.max(revOf(key), item ? item.rev : 0));
    });

    if (typeof window.syncZyPanelDeck === 'function') window.syncZyPanelDeck({ surface, keepTemp: true });
    if (seeds.length) pushSeeds(surface, st, seeds.slice(0, PUSH_MAX_ITEMS));
    if (st.dirty.size && !st.timer && !st.writing) schedulePush(surface, st);
    return true;
  }
  const toItem = e => ({ page_id: e.pageId, panel_id: e.panelId, pin_mode: e.mode });

  /* V2.8.1 遗留偏好首台导入：成功后才转为带版本记录，失败则原样保留到下次快照 */
  async function pushSeeds(surface, st, seeds) {
    if (st.seeding || st.seedOff) return;
    st.seeding = true;
    const res = await syncRequest(surface, st, 'PUT', '', { expected_subject: st.subject, seed_only: true, items: seeds.map(toItem) });
    st.seeding = false;
    if (!isLive(surface, st)) return;
    if (!res.ok) {
      if (isRejected(res.status)) st.seedOff = true;
      return;
    }
    seeds.forEach(({ key }) => {
      const local = readRecord(key);
      if (local && local.legacy && !st.dirty.has(key)) writeRecord(key, local.mode, { gen: 1, epoch: 0 }, 1);
    });
    adoptSnapshot(surface, res.data);
  }
  function schedulePush(surface, st) {
    clearTimeout(st.timer);
    st.timer = setTimeout(() => pushDirty(surface, st), PUSH_DELAY_MS);
  }
  /* 同一时刻至多一个批次在途，保证同一面板连续点击按顺序到达 */
  async function pushDirty(surface, st) {
    clearTimeout(st.timer);
    st.timer = 0;
    if (!isLive(surface, st) || !st.dirty.size || st.resetting) return;
    if (st.writing) { st.again = true; return; }
    st.writing = true;
    st.again = false;
    let more = false;
    try { more = await pushBatch(surface, st); } finally { st.writing = false; }
    if (isLive(surface, st) && st.dirty.size && (more || st.again)) schedulePush(surface, st);
  }
  /* 返回 true 表示本批已了结，可继续发送剩余项 */
  async function pushBatch(surface, st) {
    let current = readBarrier(surface, st.subject);
    if (!current) {
      await window.ZyLayoutPrefs.pull(surface, { force: true });
      if (!isLive(surface, st) || st.resetting) return false;
      current = readBarrier(surface, st.subject);
      if (!current) return false;
    }
    /* 屏障可能由其他标签页先行取得，未绑定的点击在此按同一规则归入或作废 */
    const unbound = Array.from(st.dirty).filter(([, entry]) => !entry.barrier);
    if (unbound.length && isPristine(current)) {
      unbound.forEach(([, entry]) => { entry.barrier = current; });
    } else if (unbound.length) {
      unbound.forEach(([key]) => {
        const local = readRecord(key);
        st.dirty.delete(key);
        if (local && local.legacy) storeRemove(key);
      });
      window.syncZyPanelDeck({ surface, keepTemp: true });
    }
    const queue = Array.from(st.dirty);
    if (!queue.length) return false;
    const base = queue[0][1].barrier;
    const batch = queue.filter(([, entry]) => sameBarrier(entry.barrier, base)).slice(0, PUSH_MAX_ITEMS);
    const res = await syncRequest(surface, st, 'PUT', '', {
      expected_subject: st.subject,
      base_subject_gen: base.gen,
      base_reset_epoch: base.epoch,
      seed_only: false,
      items: batch.map(([, entry]) => toItem(entry)),
    });
    if (!isLive(surface, st)) return false;
    if (!res.ok && !isRejected(res.status)) return false;
    /* 冲突来自尚未同步到本机屏障的节点：点击仍有效，留待下次拉取成功后补推，不立即重发 */
    if (res.ok && res.data.conflict === true && isStaleSnapshot(surface, res.data)) return false;
    /* 等待期间又被点击过的面板已换成新条目，继续留在队列 */
    batch.forEach(([key, entry]) => {
      entry.settled = true;
      if (st.dirty.get(key) === entry) st.dirty.delete(key);
    });
    /* 其余冲突以服务端快照为准，本批不重发 */
    if (res.ok) adoptSnapshot(surface, res.data);
    return true;
  }
  /* 门户页面存在 id 为 toast 的元素，因此按终端取函数，不可互相兜底 */
  function notify(surface, text) {
    if (surface === 'portal' && typeof showToast === 'function') showToast(text);
    else if (surface === 'admin' && typeof toast === 'function') toast(text);
  }

  window.ZyLayoutPrefs = {
    subjectKey(surface) {
      if (surface === 'admin') return 'admin:global';
      try {
        /* 门户以顶层 const 声明 STATE，不会挂到 window；声明前访问会抛错，按未登录处理 */
        const user = (window.STATE || STATE).lastUser;
        /* 只认后端下发的不可逆主体标识 prefs_subject，绝不回退到其他账号字段 */
        const raw = user && user.prefs_subject;
        const uid = typeof raw === 'string' ? raw.trim() : '';
        if (/^u_[0-9a-f]{16}$/.test(uid)) return 'user:' + uid;
      } catch (e) {}
      return 'user:anon';
    },
    get(surface, subjectKey, pageId, panelId) {
      const key = prefKey(surface, subjectKey, pageId, panelId);
      if (!canPersist(surface, subjectKey)) return memory.has(key) ? memory.get(key) : -1;
      const record = readRecord(key);
      if (!record) return -1;
      const barrier = record.legacy ? null : readBarrier(surface, subjectKey);
      return barrier && !sameBarrier(record, barrier) ? -1 : record.mode;
    },
    set(surface, subjectKey, pageId, panelId, mode) {
      const key = prefKey(surface, subjectKey, pageId, panelId);
      const clean = cleanMode(mode);
      if (!canPersist(surface, subjectKey)) {
        memory.set(key, clean);
        return clean;
      }
      /* 屏障未知时沿用无屏障的纯值写法，待首次取得云端快照后再升级 */
      const barrier = readBarrier(surface, subjectKey);
      if (barrier) {
        const prev = readRecord(key);
        writeRecord(key, clean, barrier, prev && !prev.legacy && sameBarrier(prev, barrier) ? prev.rev : 0);
      } else if (clean === -1) {
        storeRemove(key);
      } else {
        storeWrite(key, String(clean));
      }
      if (subjectKey === this.subjectKey(surface) && SYNC_ID.test(pageId) && SYNC_ID.test(panelId)) {
        const st = syncStateOf(surface);
        st.dirty.set(key, { pageId, panelId, mode: clean, barrier });
        schedulePush(surface, st);
      }
      return clean;
    },
    /* 采纳 /me 等接口随附的快照；返回是否已采纳 */
    applySnapshot(surface, snap) {
      return SYNC_ENDPOINTS.has(surface) && adoptSnapshot(surface, snap);
    },
    /* 静默拉取：单飞去重并节流，opts.force 跳过节流；任何失败都只返回 false，不清空本地、不提示 */
    pull(surface, opts) {
      if (!canPersist(surface, this.subjectKey(surface))) return Promise.resolve(false);
      const st = syncStateOf(surface);
      if (st.pulling) return st.pulling;
      const now = Date.now();
      if (!(opts && opts.force) && st.pulledAt && Math.abs(now - st.pulledAt) < PULL_GAP_MS) return Promise.resolve(false);
      st.pulledAt = now;
      st.pulling = syncRequest(surface, st, 'GET', '').then(res => {
        st.pulling = null;
        return isLive(surface, st) && res.ok ? adoptSnapshot(surface, res.data) : false;
      });
      return st.pulling;
    },
    /* 恢复当前终端全部页面的默认布局；成功返回 true，失败返回 false，会话已切换返回 null */
    reset(surface) {
      if (!canPersist(surface, this.subjectKey(surface))) return Promise.resolve(false);
      const st = syncStateOf(surface);
      if (st.resetting) return st.resetting;
      /* 重置前的点击只在发出请求前清空；等待期间的新点击由 adoptSnapshot 按屏障决定去留 */
      const before = Array.from(st.dirty);
      clearTimeout(st.timer);
      st.timer = 0;
      st.dirty.clear();
      const resume = () => { if (st.dirty.size && !st.timer) schedulePush(surface, st); };
      const run = async () => {
        const res = await syncRequest(surface, st, 'POST', '/reset', { expected_subject: st.subject });
        if (!isLive(surface, st)) return null;
        st.resetting = null;
        if (!res.ok) {
          /* 重置未生效：仍属当前屏障且未被新点击取代的旧点击放回队列 */
          const known = readBarrier(surface, st.subject);
          before.forEach(([key, entry]) => {
            const current = known ? sameBarrier(entry.barrier, known) : !entry.barrier;
            if (current && !entry.settled && !st.dirty.has(key)) st.dirty.set(key, entry);
          });
          resume();
          return false;
        }
        /* 迟到的旧回执整体忽略：本机屏障、缓存与新点击均已更新，不得回退 */
        if (isStaleSnapshot(surface, res.data)) {
          resume();
          return false;
        }
        if (!adoptSnapshot(surface, res.data)) {
          const pulled = await this.pull(surface, { force: true });
          if (!isLive(surface, st)) return null;
          resume();
          if (!pulled) return false;
        }
        resume();
        window.syncZyPanelDeck({ surface, closeMenus: true, clearTemp: true });
        notify(surface, '已恢复默认面板布局');
        return true;
      };
      st.resetting = run();
      return st.resetting;
    },
    /* 退出、失效或封禁时调用：取消防抖、中止在途请求、清空待推队列，迟到响应一律作废 */
    abortPending(surface) {
      abortSync(surface);
    },
    /* fn(url, init) 与 fetch 同参；传入非函数则恢复默认 fetch */
    setTransport(surface, fn) {
      if (typeof fn === 'function') transports.set(surface, fn);
      else transports.delete(surface);
    },
  };
  /* 离开页面前立即送出仍在防抖中的点击 */
  window.addEventListener('pagehide', () => {
    syncStates.forEach((st, surface) => { if (st.timer) pushDirty(surface, st); });
  });

  /* ---------- 图标与控件 ---------- */
  const glyph = (inner, extra) => '<span class="zy-act-glyph" aria-hidden="true"><svg viewBox="0 0 24 24">' + inner + '</svg>' + (extra || '') + '</span>';
  const PIN_PATHS = '<g transform="rotate(45 12 12)"><path d="M12 17v5"/><path class="zy-act-fill" d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/></g>';
  const TEMP_PATHS = '<path class="zy-act-out" d="M13.5 10.5 20 4M14.5 4H20v5.5M10.5 13.5 4 20M9.5 20H4v-5.5"/>'
    + '<path class="zy-act-in" d="M20.5 3.5 14 10M14 4.5V10h5.5M3.5 20.5 10 14M10 19.5V14H4.5"/>';
  const ACTS_HTML = '<div class="zy-panel-acts">'
    + '<button type="button" class="zy-act-btn zy-act-hub" data-tip="展开方式" aria-label="展开方式" aria-expanded="false">' + glyph(PIN_PATHS, '<i class="zy-act-dot"></i>') + '</button>'
    + '<button type="button" class="zy-act-btn zy-act-pin" data-tip="固定展开" aria-label="固定展开">' + glyph(PIN_PATHS) + '</button>'
    + '<button type="button" class="zy-act-btn zy-act-temp" data-tip="临时展开" aria-label="临时展开">' + glyph(TEMP_PATHS) + '</button>'
    + '</div>';

  /* ---------- 状态与渲染 ---------- */
  const temporaryPanelIds = new Map();   /* (surface, subjectKey, pageId) -> 该主体该页唯一的 temporaryPanelId */
  let openActs = null;                   /* 当前展开的收纳抽屉，全页至多一个 */
  const headOf = panel => panel.querySelector(':scope > .zy-panel-head');
  const actsOf = panel => panel.querySelector(':scope > .zy-panel-head > .zy-panel-acts');
  function pageKeyOf(deck) {
    const surface = deck.dataset.surface || '';
    return joinKey([surface, window.ZyLayoutPrefs.subjectKey(surface), deck.dataset.pageId || '']);
  }
  function clearTempForDeck(deck) {
    const surface = encPart(deck.dataset.surface || '');
    const pageId = encPart(deck.dataset.pageId || '');
    for (const k of Array.from(temporaryPanelIds.keys())) {
      if (k.startsWith(surface + '|') && k.endsWith('|' + pageId)) temporaryPanelIds.delete(k);
    }
    /* 匿名偏好不落盘，随退出或会话重置一并清除，避免带给下一位访客 */
    const anonPrefix = joinKey([PREF_PREFIX, deck.dataset.surface || '', 'user:anon', deck.dataset.pageId || '']) + '|';
    for (const k of Array.from(memory.keys())) {
      if (k.startsWith(anonPrefix)) memory.delete(k);
    }
  }
  function prefArgs(panel, deck) {
    const surface = deck.dataset.surface || '';
    return [surface, window.ZyLayoutPrefs.subjectKey(surface), deck.dataset.pageId || '', panel.dataset.panelId || ''];
  }
  function isPinned(panel, deck) {
    const mode = window.ZyLayoutPrefs.get(...prefArgs(panel, deck));
    return mode === 1 || (mode === -1 && panel.dataset.defaultPin === '1');
  }
  function setTip(btn, text) {
    btn.dataset.tip = text;
    btn.setAttribute('aria-label', text);
  }
  /* 隐藏编码只在首次见到面板时绑定一次序号，之后重绘一律沿用，绝不按视觉坐标重编号 */
  /* 合法序号仅限 1..max（max 为本舞台面板数），越界一律视为无效并走兜底补位 */
  const seqFrom = (text, max) => {
    const n = /^[0-9]+$/.test(text || '') ? Number(text) : 0;
    return n >= 1 && n <= max ? n : 0;
  };
  function bindPanelSeqs(deck, panels) {
    const prefix = (deck.dataset.surface || '') + '.' + (deck.dataset.pageId || '') + '.';
    const max = panels.length;
    const used = new Set();
    const seqs = new Map();
    const claim = (panel, seq) => {
      if (!seq || used.has(seq)) return;
      used.add(seq);
      seqs.set(panel, seq);
    };
    panels.forEach(panel => claim(panel, seqFrom(panel.dataset.panelSeq, max)));
    panels.forEach(panel => {
      const code = panel.dataset.panelCode || '';
      if (!seqs.has(panel) && code.startsWith(prefix)) claim(panel, seqFrom(code.slice(prefix.length), max));
    });
    /* 缺失、非法、越界、前缀不符或重复的编码：按初始 DOM 顺序补最小空位 */
    let next = 1;
    panels.forEach(panel => {
      if (!seqs.has(panel)) {
        while (used.has(next)) next += 1;
        claim(panel, next);
      }
      const seq = String(seqs.get(panel));
      const code = prefix + seq.padStart(2, '0');
      if (panel.dataset.panelSeq !== seq) panel.dataset.panelSeq = seq;
      if (panel.dataset.panelCode !== code) panel.dataset.panelCode = code;
    });
    return seqs;
  }
  function renderDeck(deck, keepTemp) {
    const pageKey = pageKeyOf(deck);
    let tempId = temporaryPanelIds.get(pageKey);
    const panels = Array.from(deck.querySelectorAll(':scope > .zy-panel'));
    const seqs = bindPanelSeqs(deck, panels);
    const maxSeq = Math.max(0, ...seqs.values());
    panels.forEach(panel => {
      const pinned = isPinned(panel, deck);
      if (!keepTemp && pinned && tempId !== undefined && tempId === panel.dataset.panelId) {
        temporaryPanelIds.delete(pageKey);
        tempId = undefined;
      }
      const temp = !pinned && tempId !== undefined && tempId === panel.dataset.panelId;
      panel.classList.toggle('is-pinned', pinned);
      panel.classList.toggle('is-temp-open', temp);
      /* 双区排序：未展开区按序号在上，展开区整体下沉且同样按序号升序 */
      const seq = seqs.get(panel);
      panel.style.setProperty('--zy-order', String(pinned || temp ? maxSeq + seq : seq));
      const acts = actsOf(panel);
      if (!acts) return;
      setTip(acts.querySelector('.zy-act-pin'), pinned ? '取消固定' : '固定展开');
      const tempBtn = acts.querySelector('.zy-act-temp');
      setTip(tempBtn, temp ? '收起面板' : '临时展开');
      tempBtn.disabled = pinned;
    });
  }
  function closeDrawer() {
    if (!openActs) return;
    const acts = openActs;
    const hub = acts.querySelector('.zy-act-hub');
    const hadFocus = acts.contains(document.activeElement);
    openActs = null;
    acts.classList.remove('is-act-open');
    hub.setAttribute('aria-expanded', 'false');
    hideTip();
    if (hadFocus) hub.focus({ preventScroll: true });
  }
  function openDrawer(acts) {
    closeDrawer();
    openActs = acts;
    acts.classList.add('is-act-open');
    acts.querySelector('.zy-act-hub').setAttribute('aria-expanded', 'true');
    hideTip();
    acts.querySelector('.zy-act-pin').focus({ preventScroll: true });
  }
  /* 布局切换前后，让被操作面板的标题停在视口同一高度；仅限手动点击，初始化与偏好同步不得调用 */
  function keepHeadInPlace(panel, change) {
    const head = headOf(panel);
    const before = head.getBoundingClientRect().top;
    change();
    const diff = head.getBoundingClientRect().top - before;
    if (Math.abs(diff) >= 1) window.scrollBy({ top: diff, left: 0, behavior: 'instant' });
    /* 滚动到页面尽头仍补偿不足时，至少保证标题完整可见 */
    const rect = head.getBoundingClientRect();
    if (rect.top < 0 || rect.bottom > window.innerHeight) head.scrollIntoView({ block: 'nearest', behavior: 'instant' });
  }
  function runAct(btn) {
    const acts = btn.closest('.zy-panel-acts');
    if (btn.matches('.zy-act-hub')) { openDrawer(acts); return; }
    const panel = btn.closest('.zy-panel');
    const deck = panel.closest('.zy-deck');
    const pageKey = pageKeyOf(deck);
    keepHeadInPlace(panel, () => {
      if (btn.matches('.zy-act-pin')) {
        const pinned = isPinned(panel, deck);
        window.ZyLayoutPrefs.set(...prefArgs(panel, deck), pinned ? 0 : 1);
        if (temporaryPanelIds.get(pageKey) === panel.dataset.panelId) temporaryPanelIds.delete(pageKey);
      } else if (temporaryPanelIds.get(pageKey) === panel.dataset.panelId) {
        temporaryPanelIds.delete(pageKey);
      } else {
        temporaryPanelIds.set(pageKey, panel.dataset.panelId);
      }
      closeDrawer();
      renderDeck(deck);
    });
  }

  /*
   * 按当前主体的偏好重绘面板。opts 均可省略：
   *   closeMenus / clearTemp   收起收纳抽屉 / 释放临时展开名额并清除匿名偏好
   *   surface / pageId         只处理匹配的面板舞台，缺省处理全部
   *   keepTemp                 云端静默重绘专用：即使面板已固定，也不释放其临时展开名额
   */
  window.syncZyPanelDeck = function(opts) {
    const o = opts || {};
    document.querySelectorAll('.zy-deck').forEach(deck => {
      if (o.surface && deck.dataset.surface !== o.surface) return;
      if (o.pageId && deck.dataset.pageId !== o.pageId) return;
      if (o.closeMenus && openActs && deck.contains(openActs)) closeDrawer();
      if (o.clearTemp) clearTempForDeck(deck);
      renderDeck(deck, Boolean(o.keepTemp));
    });
  };
  /* 可重复调用：只为尚无控件的面板头补上收纳激活器 */
  window.initZyPanelDeck = function() {
    document.querySelectorAll('.zy-deck > .zy-panel > .zy-panel-head').forEach(head => {
      if (!head.querySelector(':scope > .zy-panel-acts')) head.insertAdjacentHTML('beforeend', ACTS_HTML);
    });
    window.syncZyPanelDeck();
  };

  /* ---------- 悬浮提示：复用 #zyTipBox，.tip 仍由主题脚本负责 ---------- */
  const TIP_TARGET = '.zy-act-btn[data-tip], .zy-tip[data-tip]:not(.tip)';
  const tipFrom = e => (e.target && e.target.closest ? e.target.closest(TIP_TARGET) : null);
  let activeTip = null;
  function showTip(el) {
    const box = document.getElementById('zyTipBox');
    const text = el.dataset.tip;
    if (!box || !text) return;
    activeTip = el;
    box.textContent = text;
    box.style.left = '0px';
    box.style.top = '0px';
    box.classList.add('show');
    const r = el.getBoundingClientRect();
    const pad = 10, w = box.offsetWidth, h = box.offsetHeight;
    const top = r.top < h + 20 ? r.bottom + 8 : r.top - h - 8;
    const left = r.left + r.width / 2 - w / 2;
    box.style.left = Math.round(Math.max(pad, Math.min(left, window.innerWidth - w - pad))) + 'px';
    box.style.top = Math.round(Math.max(pad, Math.min(top, window.innerHeight - h - pad))) + 'px';
  }
  function hideTip() {
    if (!activeTip) return;
    activeTip = null;
    const box = document.getElementById('zyTipBox');
    if (!box) return;
    box.classList.remove('show');
    box.style.left = '-9999px';
    box.style.top = '-9999px';
  }
  document.addEventListener('mouseover', e => {
    const el = tipFrom(e);
    if (el && el !== activeTip) showTip(el);
  });
  document.addEventListener('mouseout', e => {
    if (activeTip && !activeTip.contains(e.relatedTarget)) hideTip();
  });
  document.addEventListener('focusin', e => {
    const el = tipFrom(e);
    if (el && el.matches(':focus-visible')) showTip(el);
  });
  document.addEventListener('focusout', hideTip);
  window.addEventListener('scroll', hideTip, true);

  /* ---------- 委托交互 ---------- */
  document.addEventListener('click', e => {
    const btn = e.target && e.target.closest ? e.target.closest('.zy-panel-acts > .zy-act-btn') : null;
    if (btn && !btn.disabled) runAct(btn);
  });
  document.addEventListener('click', async e => {
    const btn = e.target && e.target.closest ? e.target.closest('[data-zy-layout-reset]') : null;
    const surface = btn ? btn.getAttribute('data-zy-layout-reset') : '';
    if (!SYNC_ENDPOINTS.has(surface)) return;
    if (surface === 'admin' && !confirm("确认恢复管理后台全部页面的默认面板布局？该操作将同步至所有管理员设备（明暗主题与强调色不受影响）。")) return;
    if (await window.ZyLayoutPrefs.reset(surface) === false) notify(surface, '恢复失败，请稍后重试');
  });
  const dismissOutside = e => { if (openActs && !e.composedPath().includes(openActs)) closeDrawer(); };
  document.addEventListener('pointerdown', dismissOutside, true);
  document.addEventListener('click', dismissOutside, true);
  /* 早于树菜单注册的捕获监听：弹窗优先，其次收起抽屉并截断事件，最后才轮到树菜单 */
  window.addEventListener('keydown', e => {
    if (e.key !== 'Escape' || !openActs) return;
    if (document.querySelector('.modal-bg.open, .p-modal-bg.open')) return;
    const visible = openActs.getClientRects().length > 0;
    closeDrawer();
    if (visible) e.stopImmediatePropagation();
  }, true);

  window.initZyPanelDeck();
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => window.initZyPanelDeck());
})();
