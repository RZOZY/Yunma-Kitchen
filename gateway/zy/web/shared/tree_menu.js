
(function initZyTreeMenuFactory() {
  const CENTER_PRIORITY = ['admin', 'contrib', 'user'];
  /* 『中心』全局唯一：归属已解锁终端中权限最高者 */
  window.resolveZyCenterOwner = function(terminals) {
    const list = typeof terminals === 'string' ? [terminals] : Array.from(terminals || []);
    const ids = list.map(id => String(id).replace(/^term-/, ''));
    return CENTER_PRIORITY.find(id => ids.includes(id)) || null;
  };

  const ICONS = {
    ops: '<path d="M4 6h16M4 12h16M4 18h16"/>',
    refresh: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/>',
    save: '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/>',
    back: '<path d="M20 12H4M10 6l-6 6 6 6"/>',
  };
  const PIN_ICON = '<g transform="rotate(45 12 12)"><path d="M12 17v5"/><path class="zy-tree-pin-fill" d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/></g>';
  const CAT_FACE = '<span class="cat-img zy-tree-cat cat-mirror" aria-hidden="true"></span>';
  const MODAL_OPEN = '.modal-bg.open, .p-modal-bg.open';
  const svg = inner => '<svg viewBox="0 0 24 24" aria-hidden="true">' + inner + '</svg>';
  const esc = v => String(v == null ? '' : v).replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
  const hasOpenModal = () => Boolean(document.querySelector(MODAL_OPEN));
  const reducedMotion = () => Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  const resolveEl = ref => (typeof ref === 'string' ? document.getElementById(ref) : ref) || null;

  /* ---------- 钉住偏好：仅存本机，按 surface 与身份隔离；localStorage 不可写时退回会话内存 ---------- */
  const PIN_MIN_WIDTH = 1276;    /* 76px 左道 + 1172px 三列舞台 + 28px 右内边距 */
  const PIN_MIN_HEIGHT = 500;
  const LEAVE_MS = 300;          /* 须大于 240ms 的切层动画 */
  const HOVER_CLICK_MS = 320;
  const pinMemory = new Map();
  function readPin(key) {
    if (pinMemory.has(key)) return pinMemory.get(key);
    try { return localStorage.getItem(key) === '1'; } catch (e) { return false; }
  }
  function writePin(key, on) {
    try {
      if (on) localStorage.setItem(key, '1');
      else localStorage.removeItem(key);
      pinMemory.delete(key);
    } catch (e) {
      pinMemory.set(key, on);
    }
  }
  /* 任一可见实例处于有效钉住展开态时，页面主体为其让出左侧安全道 */
  const pinnedProbes = [];
  function syncPinnedFlag() {
    const root = document.documentElement;
    if (pinnedProbes.some(probe => probe())) root.dataset.zyTreePinnedOpen = '1';
    else delete root.dataset.zyTreePinnedOpen;
  }

  /*
   * 单点 N 级树菜单工厂（每个容器只创建一次）。
   * 节点：{ id, label, icon?, enabled?, children? | tab? | action? }，icon 为 SVG 内部标记，enabled: false 不渲染。
   * opts：
   *   menu / stack / base      元素或其 id
   *   nodes                    顶层节点数组，或返回该数组的函数
   *   getActiveTab()           当前业务页的 tab
   *   onSelect(node)           点击页面叶节点；未钉住时菜单已先行收起
   *   onAction(node, btn)      点击动作节点，可返回 Promise；完成前显示忙碌，完成后收起
   *   onRefresh() / onSave()   底部操作；未钉住时菜单已先行收起
   *   canSave() / isBusy()     动态可用性；saveDisabled: true 或未提供 canSave 时，保存常驻置灰
   *   opIds                    { refresh, save, back } 操作按钮的可选 id
   *   getIcon(node) / getTitle(node) / getItemBadgeHtml(node)   可选；角标返回可信 HTML 或空值
   *   idleMs                   闲置半隐时长，默认 4500
   *   surface                  'admin' | 'portal'，钉住偏好的存储分区
   *   surfaceBreakpoint        桌面断点（820 / 859），视口宽于它才启用悬停与钉住
   *   pinScope()               当前身份（'admin:global' / 'user:u_xxxx'）；返回空串时钉住只在本次会话内有效，不落盘
   */
  window.createZyTreeMenu = function(opts) {
    const menu = resolveEl(opts.menu);
    const stack = resolveEl(opts.stack);
    const base = resolveEl(opts.base);
    if (!menu || !stack || !base) {
      const noop = () => {};
      return { open: noop, collapse: noop, reset: noop, resetIdle: noop, syncOps: noop, render: noop, isOpen: () => false,
        syncActive: noop, syncIdentity: noop, isPinnedPref: () => false, isPinnedOpen: () => false, setPinnedPref: noop };
    }
    const idleMs = opts.idleMs || 4500;
    const opIds = opts.opIds || {};
    const prefix = menu.id.replace(/TreeMenu$/, '') || 'zy';
    const surface = opts.surface || (prefix === 'adm' ? 'admin' : prefix);
    const surfaceBreakpoint = opts.surfaceBreakpoint || (surface === 'admin' ? 820 : 859);
    const mqlFine = window.matchMedia ? window.matchMedia('(hover: hover) and (pointer: fine)') : null;
    /* menuPath 只描述菜单浏览位置，与当前业务页互不影响；gen 递增后，旧动画定时器全部作废 */
    const state = { open: false, ops: false, animating: false, pending: false, menuPath: [], gen: 0, idleTimer: 0,
      hovering: false, shifted: false, hoverOpenedAt: 0, leaveTimer: 0, scope: '', pinPref: false, tempCollapsed: false, held: false };
    const pointer = { x: null, y: null };
    let lastPointerType = '';
    let glyphHtml = null;

    /* 钉住钮必须是 menu 的直接子节点：栈内只允许出现导航与操作项 */
    const pin = document.getElementById(`${prefix}TreePinBtn`) || document.createElement('button');
    pin.type = 'button';
    pin.className = 'zy-tree-pin';
    pin.id = `${prefix}TreePinBtn`;
    pin.setAttribute('aria-label', '钉住菜单');
    pin.innerHTML = svg(PIN_ICON);
    menu.insertBefore(pin, stack);

    /* ---------- 钉住状态 ---------- */
    const desktopWide = () => window.innerWidth > surfaceBreakpoint;
    const desktopFine = () => window.innerWidth > surfaceBreakpoint && Boolean((mqlFine && mqlFine.matches) || lastPointerType === 'mouse');
    const canHoldPin = () => desktopFine() && document.documentElement.clientWidth >= PIN_MIN_WIDTH && window.innerHeight >= PIN_MIN_HEIGHT;
    const effectivePinned = () => Boolean(state.pinPref && !state.tempCollapsed && canHoldPin());
    const isPinnedOpen = () => state.open && effectivePinned();
    const keepAlive = () => state.hovering || effectivePinned() || state.animating || state.pending || Boolean(menu.querySelector(':focus-visible'));
    const pinKey = scope => `zy_tree_pin|${surface}|${scope}`;
    function readScope() {
      const scope = typeof opts.pinScope === 'function' ? String(opts.pinScope() || '') : '';
      return scope === 'user:anon' ? '' : scope;
    }
    function loadPin() {
      state.scope = readScope();
      state.pinPref = Boolean(state.scope) && readPin(pinKey(state.scope));
    }
    function syncPin() {
      const yielded = state.pinPref && !canHoldPin();
      pin.setAttribute('aria-pressed', String(state.pinPref));
      if (yielded) pin.dataset.pinYielded = '1';
      else delete pin.dataset.pinYielded;
      pin.title = yielded ? '已开启钉住（当前窗口较窄已自动让位）' : (state.pinPref ? '取消钉住' : '钉住菜单');
      syncPinnedFlag();
    }
    /* 视口、指针或身份变化后重新判定：够宽则恢复常驻，刚失去条件则自动让位 */
    function syncViewport() {
      const holds = canHoldPin();
      const yielding = state.held && !holds && state.pinPref && state.open;
      state.held = holds;
      menu.classList.toggle('is-desktop-fine', desktopFine());
      if (effectivePinned()) open();
      else if (yielding) {
        if (keepAlive()) armLeave();
        else collapse();
      }
      syncPin();
    }
    function setPinnedPref(on) {
      state.pinPref = Boolean(on);
      state.tempCollapsed = false;
      /* 写入前重读身份，避免用过期的 scope 覆盖上一账号的偏好 */
      state.scope = readScope();
      if (state.scope) writePin(pinKey(state.scope), state.pinPref);
      syncViewport();
      if (!state.pinPref) armLeave();
    }
    /* 登录或切换成员后重读偏好；身份变化时不沿用上一身份的展开状态 */
    function syncIdentity() {
      if (readScope() !== state.scope) {
        loadPin();
        state.tempCollapsed = false;
        if (state.open && !effectivePinned()) close(true);
      } else if (state.scope) {
        state.pinPref = readPin(pinKey(state.scope));
      }
      syncViewport();
    }

    /* ---------- 树与路径 ---------- */
    const roots = () => (typeof opts.nodes === 'function' ? opts.nodes() : opts.nodes) || [];
    const kidsOf = node => ((node ? node.children : roots()) || []).filter(n => n.enabled !== false);
    /* 只有一个可用终端时锁定在该终端内，不开放第 0 层 */
    function minDepth() {
      const topEnabled = kidsOf(null);
      return topEnabled.length <= 1 ? 1 : 0;
    }
    const nodeAt = path => path.reduce((node, id) => kidsOf(node).find(n => n.id === id) || node, null);
    function pathToTab(tab, node, trail) {
      for (const n of kidsOf(node)) {
        if (n.tab && n.tab === tab) return trail;
        const hit = n.children ? pathToTab(tab, n, trail.concat(n.id)) : null;
        if (hit) return hit;
      }
      return null;
    }
    const activeTab = () => (typeof opts.getActiveTab === 'function' ? opts.getActiveTab() : null);
    const activePath = () => pathToTab(activeTab(), null, []);
    const homePath = () => activePath() || kidsOf(null).slice(0, minDepth()).map(n => n.id);
    /* 节点可能在运行期被停用：路径中断时退回仍有效的上层 */
    function trimPath() {
      const valid = [];
      let node = null;
      for (const id of state.menuPath) {
        node = kidsOf(node).find(n => n.id === id);
        if (!node) break;
        valid.push(id);
      }
      state.menuPath = valid.length < minDepth() ? homePath() : valid;
    }

    /* ---------- 渲染 ---------- */
    const isBusy = () => Boolean(typeof opts.isBusy === 'function' && opts.isBusy());
    const canSave = () => opts.saveDisabled !== true && typeof opts.canSave === 'function' && Boolean(opts.canSave());
    function opDisabled(op) {
      if (op === 'back') return state.menuPath.length <= minDepth();
      if (op === 'save') return isBusy() || !canSave();
      return op === 'refresh' && isBusy();
    }
    function opHtml(op, i, label) {
      const off = opDisabled(op);
      return '<button type="button" role="menuitem" class="zy-tree-item icon-only" style="--i:' + i + '"'
        + (opIds[op] ? ' id="' + esc(opIds[op]) + '"' : '')
        + ' data-tree-op="' + op + '" aria-label="' + label + '" title="' + label + '" aria-disabled="' + off + '"' + (off ? ' disabled' : '')
        + '>' + svg(ICONS[op]) + '</button>';
    }
    function nodeFace(node) {
      const icon = node.icon || (typeof opts.getIcon === 'function' ? opts.getIcon(node) : '');
      return (icon ? svg(icon) : '') + '<span>' + esc(node.label) + '</span>';
    }
    function nodeHtml(node, i, trail) {
      const active = node.tab ? node.tab === activeTab() : trail.includes(node.id);
      const title = (typeof opts.getTitle === 'function' && opts.getTitle(node)) || node.label;
      const badge = typeof opts.getItemBadgeHtml === 'function' ? opts.getItemBadgeHtml(node) : '';
      return '<button type="button" role="menuitem" class="zy-tree-item' + (active ? ' active' : '') + '" style="--i:' + i + '"'
        + ' data-tree-node="' + esc(node.id) + '" title="' + esc(title) + '"'
        + (node.tab ? ' data-mtab="' + esc(node.tab) + '"' + (active ? ' aria-current="page"' : '') : (node.children ? ' aria-haspopup="menu"' : ''))
        + '>' + nodeFace(node) + (badge ? '<span class="zy-tree-badge" aria-hidden="true">' + badge + '</span>' : '') + '</button>';
    }
    /* DOM 自上而下排列；--i 从底部起算，保证自下而上错峰展开 */
    function stackHtml() {
      if (state.ops) return opHtml('back', 2, '返回上一级') + opHtml('save', 1, '保存当前页') + opHtml('refresh', 0, '刷新当前页');
      const kids = kidsOf(nodeAt(state.menuPath));
      const trail = activePath() || [];
      return kids.map((n, i) => nodeHtml(n, kids.length - i, trail)).join('') + opHtml('ops', 0, '页面操作与返回');
    }
    /* 只更新内层图标元素：底座内的异常角标是它的兄弟节点，绝不能被整体重写 */
    function drawGlyph() {
      let glyph = base.querySelector('.zy-tree-base-glyph');
      if (!glyph) {
        glyph = document.createElement('span');
        glyph.className = 'zy-tree-base-glyph';
        glyph.setAttribute('aria-hidden', 'true');
        base.prepend(glyph);
        glyphHtml = null;
      }
      const node = state.open && !state.ops ? nodeAt(state.menuPath) : null;
      const face = state.open && state.ops ? svg(ICONS.ops) : (node ? nodeFace(node) : CAT_FACE);
      if (face === glyphHtml) return;
      glyphHtml = face;
      glyph.innerHTML = '<span class="zy-tree-face">' + face + '</span>';
    }
    function labelBase() {
      base.setAttribute('aria-expanded', String(state.open));
      base.setAttribute('aria-label', !state.open ? '打开导航菜单' : (state.ops ? '返回当前菜单' : '收起导航菜单'));
      stack.setAttribute('aria-hidden', String(!state.open));
    }
    function syncAria() {
      // 栈内容即将被替换或隐藏，先把键盘焦点交还底座；收起时钉住钮同样会消失
      const focused = document.activeElement;
      if (stack.contains(focused) || (!state.open && pin === focused)) base.focus({ preventScroll: true });
      labelBase();
    }
    function syncOps() {
      const busy = isBusy();
      stack.querySelectorAll('[data-tree-op]').forEach(btn => {
        const op = btn.dataset.treeOp;
        if (op === 'ops') return;
        const off = opDisabled(op);
        btn.disabled = off;
        btn.setAttribute('aria-disabled', String(off));
        if (op === 'back') return;
        btn.setAttribute('aria-busy', String(busy));
        btn.classList.toggle('is-busy', busy);
        if (op === 'save') btn.title = canSave() ? '保存当前页' : '当前页无需保存';
      });
    }
    function draw() {
      trimPath();
      drawGlyph();
      stack.innerHTML = stackHtml();
      menu.style.setProperty('--tree-count', stack.children.length);
      syncOps();
    }
    /* 切换层级：旧节点淡出，picked 下滑落入底座，随后子项自下而上展开 */
    function transition(picked) {
      const gen = ++state.gen;
      const wasOpen = menu.classList.contains('is-open');
      menu.classList.add('is-open');
      syncAria();
      const commit = () => {
        if (gen !== state.gen) return;
        state.animating = false;
        menu.classList.remove('is-dropping');
        stack.classList.add('entering');
        draw();
      };
      if (!wasOpen || !stack.children.length || reducedMotion()) { commit(); return; }
      state.animating = true;
      stack.classList.remove('entering');
      for (const el of stack.children) if (el !== picked) el.classList.add('leaving');
      if (picked) {
        // offset 系列不受进行中的 transform 影响，连点时落点仍准确
        const from = stack.offsetTop + picked.offsetTop + picked.offsetHeight / 2;
        picked.style.setProperty('--drop', (base.offsetTop + base.offsetHeight / 2 - from) + 'px');
        picked.classList.add('picked');
        menu.classList.add('is-dropping');
      }
      setTimeout(commit, picked ? 240 : 150);
    }
    /* 数据变化后的就地重绘：不播放动画，并保留键盘焦点；切层动画进行中由其收尾统一绘制 */
    function render() {
      if (!state.open) { drawGlyph(); return; }
      if (state.animating) return;
      const focused = stack.contains(document.activeElement) ? document.activeElement : null;
      const key = focused && focused.matches(':focus-visible') && (focused.dataset.treeNode || focused.dataset.treeOp);
      // 鼠标点击留下的焦点先交还底座；重绘后再聚焦会被浏览器当成键盘焦点，导致移开鼠标也不收起
      if (focused && !key) base.focus({ preventScroll: true });
      stack.classList.remove('entering');
      draw();
      if (!key) return;
      const next = Array.from(stack.children).find(el => !el.disabled && (el.dataset.treeNode || el.dataset.treeOp) === key);
      (next || base).focus({ preventScroll: true });
    }
    /* 业务页已切换：展开中的菜单回到该页所在层级并刷新高亮 */
    function syncActive() {
      if (state.open) {
        state.ops = false;
        state.menuPath = homePath();
        labelBase();
      }
      render();
      syncOps();
      syncViewport();
    }

    /* ---------- 展开、收起与闲置半隐 ---------- */
    function open() {
      if (state.open) return;
      clearTimeout(state.leaveTimer);
      state.open = true;
      state.ops = false;
      state.tempCollapsed = false;
      state.menuPath = homePath();
      resetIdle();
      transition(null);
      syncPin();
    }
    function close(instant) {
      const gen = ++state.gen;
      clearTimeout(state.leaveTimer);
      state.open = false;
      state.ops = false;
      state.animating = false;
      state.hoverOpenedAt = 0;
      if (state.shifted) state.hovering = state.shifted = false;
      syncAria();
      menu.classList.remove('is-open', 'is-dropping');
      stack.classList.remove('entering');
      drawGlyph();
      if (instant || reducedMotion()) {
        stack.innerHTML = '';
      } else {
        for (const el of stack.children) el.classList.add('leaving');
        setTimeout(() => { if (gen === state.gen) stack.innerHTML = ''; }, 170);
      }
      resetIdle();
      syncPin();
    }
    /* 有效钉住时的收起只是本轮暂时收起，不改动钉住偏好；下次展开即恢复常驻 */
    function collapse() {
      if (!state.open) return;
      if (effectivePinned()) state.tempCollapsed = true;
      close(false);
    }
    /* 菜单外点击、选页等顺带收起：钉住期间保持常驻 */
    function dismiss() { if (!effectivePinned()) collapse(); }
    /* 会话切换时使用：立即收起、清空浏览路径，并按新身份重读钉住偏好 */
    function reset() {
      close(true);
      /* close 会重新武装闲置计时；复位后不得残留任何计时器或半隐态，由下次进入门户时重新计时 */
      clearTimeout(state.idleTimer);
      state.idleTimer = 0;
      clearTimeout(state.leaveTimer);
      state.leaveTimer = 0;
      menu.classList.remove('is-peeking');
      state.menuPath = [];
      state.hovering = false;
      state.tempCollapsed = false;
      loadPin();
      syncPin();
    }
    /* 收起后闲置贴边半隐；任一弹窗打开期间暂停，弹窗关闭后重新计时 */
    function resetIdle() {
      clearTimeout(state.idleTimer);
      menu.classList.remove('is-peeking');
      if (state.open) return;
      state.idleTimer = setTimeout(() => {
        if (hasOpenModal()) resetIdle();
        else menu.classList.add('is-peeking');
      }, idleMs);
    }

    /* ---------- 鼠标悬停唤醒与离开收起 ---------- */
    function armLeave() {
      clearTimeout(state.leaveTimer);
      if (!state.open) return;
      state.leaveTimer = setTimeout(() => {
        if (!state.open) return;
        if (!keepAlive()) collapse();
        // 仅被动画或进行中的动作挡住时，稍后再判定一次
        else if (!state.hovering && (state.animating || state.pending)) armLeave();
      }, LEAVE_MS);
    }
    function hoverIn() {
      clearTimeout(state.leaveTimer);
      state.hovering = true;
      state.shifted = false;
      if (state.open) return;
      open();
      state.hoverOpenedAt = Date.now();
    }
    function hoverOut() {
      state.hovering = state.shifted = false;
      if (desktopWide()) armLeave();
    }
    const isMouse = e => e.pointerType === 'mouse';
    /* 菜单切层、滑出会让元素在静止的鼠标下移动，浏览器随之补发进出事件；坐标未变即不是用户的动作 */
    const isStill = e => e.clientX === pointer.x && e.clientY === pointer.y;
    menu.addEventListener('pointerenter', e => {
      if (isMouse(e) && desktopWide() && !e.buttons && (state.open || !isStill(e))) hoverIn();
    });
    menu.addEventListener('pointerleave', e => {
      if (!isMouse(e)) return;
      if (state.open && e.relatedTarget && isStill(e)) state.shifted = true;
      else hoverOut();
    });
    function trackPointer(e) {
      if (e.pointerType !== lastPointerType) {
        lastPointerType = e.pointerType;
        syncViewport();
      }
      if (!isMouse(e)) return;
      pointer.x = e.clientX;
      pointer.y = e.clientY;
      if (!state.hovering || state.shifted) {
        if (menu.contains(e.target)) {
          if (e.type === 'pointerdown') state.hovering = true;
          else if (desktopWide() && !e.buttons) hoverIn();
        } else if (state.shifted && e.clientX > menu.getBoundingClientRect().right) {
          // 切层后栈变矮时，鼠标仍在菜单竖列内移动不算离开
          hoverOut();
        }
      }
    }
    window.addEventListener('pointermove', trackPointer, { capture: true, passive: true });
    window.addEventListener('pointerdown', trackPointer, { capture: true, passive: true });

    /* ---------- 交互 ---------- */
    function runOp(op, btn) {
      if (op === 'ops') {
        state.ops = true;
        transition(btn);
      } else if (op === 'back') {
        if (opDisabled('back')) return;
        state.menuPath = state.menuPath.slice(0, -1);
        state.ops = false;
        transition(null);
      } else {
        const fn = op === 'save' ? opts.onSave : opts.onRefresh;
        if (opDisabled(op)) { syncOps(); return; }
        if (effectivePinned()) {
          state.ops = false;
          transition(null);
        } else {
          collapse();
        }
        if (typeof fn === 'function') fn();
      }
    }
    async function runAction(node, btn) {
      if (state.pending || typeof opts.onAction !== 'function') return;
      const gen = state.gen;
      state.pending = true;
      btn.classList.add('is-busy');
      btn.setAttribute('aria-busy', 'true');
      try {
        await opts.onAction(node, btn);
      } catch (e) {
        console.error(e);
      } finally {
        state.pending = false;
        btn.classList.remove('is-busy');
        btn.removeAttribute('aria-busy');
        // 等待期间用户已自行操作菜单时，不再强制收起
        if (gen === state.gen) dismiss();
      }
    }
    stack.addEventListener('click', e => {
      const btn = e.target.closest('.zy-tree-item');
      if (!btn || btn.disabled || !state.open || btn.matches('.leaving, .picked')) return;
      if (btn.dataset.treeOp) { runOp(btn.dataset.treeOp, btn); return; }
      const node = kidsOf(nodeAt(state.menuPath)).find(n => n.id === btn.dataset.treeNode);
      if (!node) return;
      if (node.action) {
        runAction(node, btn);
      } else if (node.children) {
        // 父级节点只展开下一层，绝不切换业务页
        state.menuPath = state.menuPath.concat(node.id);
        transition(btn);
      } else if (node.tab) {
        dismiss();
        if (typeof opts.onSelect === 'function') opts.onSelect(node);
        if (state.open) syncActive();
      }
    });
    base.addEventListener('click', () => {
      if (!state.open) { open(); return; }
      // 悬停刚自动展开，紧随其后的点击本意是打开而非收起
      if (Date.now() - state.hoverOpenedAt < HOVER_CLICK_MS) return;
      if (!state.ops) { collapse(); return; }
      state.ops = false;
      transition(null);
    });
    pin.addEventListener('click', e => {
      // 桥接热区属于按钮的伪元素，落在缝隙里的点击不算点中图钉
      if (e.detail && e.clientY > pin.getBoundingClientRect().bottom) return;
      setPinnedPref(!state.pinPref);
    });
    menu.addEventListener('keydown', e => {
      if (!state.open || (e.key !== 'ArrowUp' && e.key !== 'ArrowDown')) return;
      const stops = Array.from(stack.querySelectorAll('.zy-tree-item:not(:disabled):not(.leaving):not(.picked)')).concat(base);
      const at = stops.indexOf(document.activeElement);
      e.preventDefault();
      stops[(at + (e.key === 'ArrowUp' ? -1 : 1) + stops.length) % stops.length].focus({ preventScroll: true });
    });
    /* 捕获阶段先于页面自身的 Escape 处理判断弹窗，避免同一次按键既关弹窗又收菜单 */
    window.addEventListener('keydown', e => {
      if (e.key === 'Escape' && !hasOpenModal() && !document.querySelector('.zy-panel-acts.is-act-open')) collapse();
    }, true);
    /* 点击重绘会让 e.target 脱离文档，统一用 composedPath 判断是否点在组件外 */
    const dismissOutside = e => { if (!e.composedPath().includes(menu)) dismiss(); };
    document.addEventListener('pointerdown', dismissOutside);
    document.addEventListener('click', dismissOutside);

    window.addEventListener('resize', syncViewport);
    if (mqlFine && mqlFine.addEventListener) mqlFine.addEventListener('change', syncViewport);

    pinnedProbes.push(() => isPinnedOpen() && menu.getClientRects().length > 0);
    loadPin();
    syncAria();
    drawGlyph();
    resetIdle();
    syncPin();
    // 等页面脚本全部就绪后再恢复钉住常驻，避免回调读到尚未初始化的页面状态
    Promise.resolve().then(syncViewport);
    return { open, collapse, reset, resetIdle, syncOps, render, isOpen: () => state.open,
      syncActive, syncIdentity, isPinnedPref: () => state.pinPref, isPinnedOpen, setPinnedPref };
  };
})();
