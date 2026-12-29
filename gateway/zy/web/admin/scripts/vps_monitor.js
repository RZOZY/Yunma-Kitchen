/* ==================== VPS监控: dual nodes + 7-day history ==================== */
const NODE_SVC_KEYS = [['gateway', 'gateway'], ['aistudio_api', 'aistudio-api'], ['mihomo', 'mihomo'], ['cloudflared', 'cloudflared']];
function vmNum(v) { const n = Number(v); return Number.isFinite(n) ? n : 0; }
function fmtKbps(k) { k = vmNum(k); return k >= 1024 ? (k / 1024).toFixed(2) + ' MB/s' : k.toFixed(1) + ' KB/s'; }
function fmtUptimeSec(sec) {
  sec = vmNum(sec);
  if (!sec) return '--';
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return `${d} 天 ${h} 小时`;
  if (h) return `${h} 小时 ${m} 分`;
  return `${Math.max(1, m)} 分钟`;
}
function vmPrimaryNodeId(byId) {
  const map = byId || window._ADM_LAST_NODES || {};
  const ps = window._ADM_PS || {};
  if (ps.primary_node) return String(ps.primary_node);
  const flagged = Object.values(map).find(n => n && n.is_primary);
  if (flagged && flagged.node_id) return String(flagged.node_id);
  return ps.node_id ? String(ps.node_id) : '';
}
function vmSortNodes(list, byId) {
  const pri = vmPrimaryNodeId(byId);
  return list.slice().sort((a, b) => {
    const ka = String(a), kb = String(b);
    const pa = pri && ka === pri ? 0 : 1;
    const pb = pri && kb === pri ? 0 : 1;
    if (pa !== pb) return pa - pb;
    return ka.localeCompare(kb);
  });
}
function nodeBar(label, percent, text, sub) {
  const p = Math.max(0, Math.min(100, vmNum(percent)));
  const cls = p >= 90 ? ' err' : (p >= 75 ? ' warn' : '');
  return `<div class="nd-bar">
    <div class="nd-bar-top"><span>${label}</span><span class="tnum">${text}</span></div>
    <div class="nd-track"><span class="nd-fill${cls}" style="width:${p.toFixed(1)}%"></span></div>
    ${sub ? `<div class="nd-sub">${sub}</div>` : ''}
  </div>`;
}
/* 主站切换进行中：轮询重绘节点卡片时保持切主按钮禁用 */
let SWITCH_PRIMARY_BUSY = false;
function renderDualNodes(d) {
  const grid = document.getElementById('dualNodesGrid');
  if (!grid) return;
  let nodes = Array.isArray(d && d.nodes) ? d.nodes.filter(n => n && typeof n === 'object') : [];
  if (!nodes.length) {
    const ps = (d && d.peer_sync) || {};
    const vpsObj = d && d.vps && typeof d.vps === 'object' && Object.keys(d.vps).length ? d.vps : null;
    nodes = [{ node_id: ps.node_id || '本机', role: ps.role || 'primary', is_current: true, online: Boolean(vpsObj), vps: vpsObj || {}, services: (d && d.services) || {} }];
  }
  const cur = nodes.find(n => n.is_current);
  if (cur && cur.node_id) window._ADM_CUR_NODE = cur.node_id;
  const byId = {};
  nodes.forEach(n => { byId[String(n.node_id || '')] = n; });
  window._ADM_LAST_NODES = byId;
  const ps = window._ADM_PS || {};
  const primaryNode = vmPrimaryNodeId(byId);
  const ordered = vmSortNodes(Object.keys(byId), byId).map(k => byId[k]);
  grid.innerHTML = ordered.map(n => {
    const id = String(n.node_id || '未知节点');
    const v = n.vps || {};
    const online = n.online !== false;
    const title = id;
    const isPrimary = n.is_primary != null ? Boolean(n.is_primary) : Boolean(primaryNode && id === primaryNode);
    const tunnelState = n.tunnel_state || ps.tunnel_state || '';
    const roleCtl = isPrimary
      ? '<span class="badge b-primary">当前主站</span>'
      : `${tunnelState === 'failover' ? '<span class="badge b-warn">应急接管中</span>' : ''}<button type="button" class="btn btn-tonal btn-sm nd-promote" data-node="${escAttr(id)}" data-mon-action="set-primary"${SWITCH_PRIMARY_BUSY ? ' disabled' : ''}>设为主站</button>`;
    const st = online
      ? '<span class="dot-st dot-ok">在线</span>'
      : `<span class="dot-st nd-off">离线 · ${escAttr(peerAgo(n.last_seen_at))}</span>`;
    const cpuP = vmNum(v.cpu_percent);
    const cpuQuota = vmNum(v.cpu_quota_percent);
    const quotaScale = Boolean(v.is_container_quota) && cpuQuota > 100;
    const cpuBarP = quotaScale ? Math.min(100, (cpuP / cpuQuota) * 100) : cpuP;
    const cpuText = quotaScale ? `${cpuP.toFixed(1)}% / ${cpuQuota}%` : `${cpuP.toFixed(1)}%`;
    const cpuSub = v.is_container_quota && v.cpu_quota_percent
      ? `容器配额 ${vmNum(v.cpu_quota_percent)}%${vmNum(v.cpu_cores) ? ' · ' + vmNum(v.cpu_cores) + ' 核' : ''}`
      : (vmNum(v.cpu_cores) ? `${vmNum(v.cpu_cores)} 核心` : '');
    const memP = v.mem_percent != null ? vmNum(v.mem_percent) : (vmNum(v.mem_total_mb) ? vmNum(v.mem_used_mb) / vmNum(v.mem_total_mb) * 100 : 0);
    const diskP = v.disk_percent != null ? vmNum(v.disk_percent) : (vmNum(v.disk_total_gb) ? vmNum(v.disk_used_gb) / vmNum(v.disk_total_gb) * 100 : 0);
    const svcs = n.services || {};
    const svcHtml = NODE_SVC_KEYS.map(([k, label]) => {
      const info = svcs[k] || (k === 'aistudio_api' ? svcs.aistudio : null);
      if (!info) return `<span class="nd-svc unknown" title="未上报">${label}</span>`;
      if (info.standby === true || info.detail === '热备待命') return `<span class="nd-svc standby" title="${escAttr(info.detail || '热备待命')}">${label}</span>`;
      return `<span class="nd-svc ${info.online ? 'ok' : 'err'}" title="${escAttr(info.detail || (info.online ? '在线' : '离线'))}">${label}</span>`;
    }).join('');
    return `<div class="card nd-card${online ? '' : ' offline'}${n.is_current ? ' current' : ''}">
      <div class="nd-head">
        <div class="nd-title"><b>${escAttr(title)}</b>${v.hostname ? `<span class="muted mono" style="font-size:0.72rem;">${escAttr(v.hostname)}</span>` : ''}</div>
        <div class="nd-badges">${st}${roleCtl}</div>
      </div>
      <div class="nd-bars">
        ${nodeBar('CPU', cpuBarP, cpuText, cpuSub)}
        ${nodeBar('内存', memP, `${vmNum(v.mem_used_mb)} / ${vmNum(v.mem_total_mb)} MB`, '')}
        ${nodeBar('磁盘', diskP, `${vmNum(v.disk_used_gb)} / ${vmNum(v.disk_total_gb)} GB`, '')}
      </div>
      <div class="nd-meta">
        <span>Rx <b class="tnum">${fmtKbps(v.net_rx_kbps)}</b></span>
        <span>Tx <b class="tnum">${fmtKbps(v.net_tx_kbps)}</b></span>
        <span>运行 <b class="tnum">${fmtUptimeSec(v.gateway_uptime_sec)}</b></span>
      </div>
      <div class="nd-svcs">${svcHtml}</div>
    </div>`;
  }).join('');
}

/* pending 为在途历史请求的序号，0 表示空闲 */
const VPS_HIST = { range: '24h', metric: 'cpu', data: null, error: '', seq: 0, loadedAt: 0, pending: 0 };
function setPromoteBtnsDisabled(off) {
  document.querySelectorAll('#dualNodesGrid .nd-promote').forEach(b => { b.disabled = off; });
}
async function setClusterPrimary(nodeId, btn) {
  if (!nodeId || SWITCH_PRIMARY_BUSY) return;
  if (!confirm(`确认将 ${nodeId} 设为主站？公网流量将切换到该节点。`)) return;
  SWITCH_PRIMARY_BUSY = true;
  setPromoteBtnsDisabled(true);
  if (btn) btn.disabled = true;
  bumpMonitorPollSeq(); /* 切换前发出的概览/历史回包带有旧主站，作废以免恢复旧控件 */
  try {
    const r = await api('/__zy/admin/cluster/primary', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ node_id: nodeId })
    });
    toast((r && r.message) || `正在切换主站至 ${nodeId}…`);
    bumpMonitorPollSeq(); /* 切换期间的轮询可能仍读到旧主站，一并作废 */
    loadMonitorTab(true, true);
    setTimeout(() => {
      if (document.getElementById('tab-monitor')?.classList.contains('active')) loadMonitorTab(true, true);
    }, 2500);
  } catch (e) { toast(e.message); }
  finally {
    SWITCH_PRIMARY_BUSY = false;
    setPromoteBtnsDisabled(false);
    if (btn) btn.disabled = false;
  }
}
const VH_COLORS = ['var(--primary)', '#38bdf8', '#a78bfa', '#f59e0b'];
function setVpsHistRange(r) {
  VPS_HIST.range = ['1h', '24h', '7d'].includes(r) ? r : '24h';
  VPS_HIST.loadedAt = 0; /* 旧数据不属于新范围；若本次请求被作废，下次轮询须重取 */
  document.querySelectorAll('#vhRangeSeg [data-vh-range]').forEach(b => b.classList.toggle('active', b.dataset.vhRange === VPS_HIST.range));
  loadVpsHistory();
}
function setVpsHistMetric(m) {
  VPS_HIST.metric = ['cpu', 'mem', 'net', 'req'].includes(m) ? m : 'cpu';
  document.querySelectorAll('#vhMetricSeg [data-vh-metric]').forEach(b => b.classList.toggle('active', b.dataset.vhMetric === VPS_HIST.metric));
  renderVpsHistory();
}
async function loadVpsHistory() {
  const seq = ++VPS_HIST.seq;
  VPS_HIST.pending = seq;
  try {
    const r = await api(`/__zy/admin/vps/history?range=${encodeURIComponent(VPS_HIST.range)}`);
    if (seq !== VPS_HIST.seq) return;
    VPS_HIST.loadedAt = Date.now();
    VPS_HIST.data = (r && typeof r === 'object') ? r : null;
    VPS_HIST.error = '';
  } catch (e) {
    if (seq !== VPS_HIST.seq) return;
    VPS_HIST.data = null;
    VPS_HIST.error = (e && e.message) || '历史接口暂不可用';
  } finally {
    if (VPS_HIST.pending === seq) VPS_HIST.pending = 0;
  }
  renderVpsHistory();
}
function vhTs(t) { t = vmNum(t); return t > 1e12 ? t / 1000 : t; }
function vhFmtTime(ts, range) {
  const p = bjtClockParts(new Date(ts * 1000));
  return range === '7d' ? `${p.month || '--'}-${p.day || '--'}` : `${p.hour || '--'}:${p.minute || '--'}`;
}
function vhFmtVal(v, metric) {
  if (metric === 'cpu' || metric === 'mem') return vmNum(v).toFixed(1) + '%';
  if (metric === 'net') return fmtKbps(v);
  return String(Math.round(vmNum(v)));
}
function vhNiceMax(v) {
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  const f = v / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p;
}
function vhValue(pt, metric) {
  if (metric === 'cpu') return vmNum(pt.cpu_percent);
  if (metric === 'mem') return pt.mem_percent != null ? vmNum(pt.mem_percent) : 0;
  if (metric === 'net') return vmNum(pt.net_rx_kbps) + vmNum(pt.net_tx_kbps);
  return vmNum(pt.req_ok);
}
function renderVpsHistory() {
  const chart = document.getElementById('vhChart');
  const legend = document.getElementById('vhLegend');
  const summary = document.getElementById('vhSummary');
  if (!chart) return;
  const metric = VPS_HIST.metric, range = VPS_HIST.range;
  const series = (VPS_HIST.data && VPS_HIST.data.series && typeof VPS_HIST.data.series === 'object') ? VPS_HIST.data.series : {};
  const nodeIds = vmSortNodes(Object.keys(series).filter(k => Array.isArray(series[k]) && series[k].length));
  const lines = [];
  nodeIds.forEach((id, i) => {
    const pts = series[id].map(p => ({ t: vhTs(p.ts), v: vhValue(p, metric), raw: p })).filter(p => p.t > 0).sort((a, b) => a.t - b.t);
    if (!pts.length) return;
    const color = VH_COLORS[i % VH_COLORS.length];
    lines.push({ id, label: id, color, pts, fill: i === 0 ? 'strong' : 'soft' });
    if (metric === 'req') {
      const errPts = pts.map(p => ({ t: p.t, v: vmNum(p.raw.req_err) }));
      if (errPts.some(p => p.v > 0)) lines.push({ id: id + '-err', label: id + ' 异常', color: 'var(--err)', pts: errPts, dash: true });
    }
  });
  if (!lines.length) {
    chart.innerHTML = `<div class="vh-empty">${VPS_HIST.error ? '历史数据暂不可用：' + escAttr(VPS_HIST.error) : '所选时间范围内暂无采样数据'}</div>`;
    if (legend) legend.innerHTML = '';
    if (summary) summary.innerHTML = '';
    return;
  }
  let tMin = Infinity, tMax = -Infinity, vMax = 0;
  lines.forEach(ln => ln.pts.forEach(p => { tMin = Math.min(tMin, p.t); tMax = Math.max(tMax, p.t); vMax = Math.max(vMax, p.v); }));
  if (tMax <= tMin) tMax = tMin + 1;
  const quotaOf = id => {
    const qm = VPS_HIST.data && VPS_HIST.data.quota_map;
    if (qm && qm[id] != null) return vmNum(qm[id]);
    const ln = window._ADM_LAST_NODES && window._ADM_LAST_NODES[id];
    return ln && ln.vps && ln.vps.is_container_quota ? vmNum(ln.vps.cpu_quota_percent) : 0;
  };
  const maxQuota = metric === 'cpu' ? Math.max(0, ...nodeIds.map(quotaOf)) : 0;
  const yMax = metric === 'cpu'
    ? Math.max(100, maxQuota, Math.ceil(vMax / 25) * 25)
    : (metric === 'mem' ? 100 : vhNiceMax(vMax * 1.1));
  /* 左侧留白按最长纵轴标签动态预留，保证标签左缘始终落在 viewBox 内 */
  const yLabels = [0, 1, 2, 3, 4].map(g => vhFmtVal(yMax * g / 4, metric));
  const maxTickChars = Math.max(...yLabels.map(s => s.length));
  const L = Math.min(200, Math.max(68, Math.ceil(maxTickChars * 13) + 18));
  const W = 720, H = 240, Rp = 12, T = 16, B = 30;
  const x = t => L + (t - tMin) / (tMax - tMin) * (W - L - Rp);
  const y = v => T + (1 - Math.min(v, yMax) / yMax) * (H - T - B);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="负载趋势"><defs>`;
  lines.forEach((ln, i) => {
    svg += `<linearGradient id="vhGrad${i}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" style="stop-color:${ln.color};stop-opacity:${ln.fill === 'strong' ? 0.28 : 0.12}"/><stop offset="100%" style="stop-color:${ln.color};stop-opacity:0"/></linearGradient>`;
  });
  svg += '</defs>';
  for (let g = 0; g <= 4; g++) {
    const gy = y(yMax * g / 4);
    svg += `<line class="vh-grid" x1="${L}" x2="${W - Rp}" y1="${gy.toFixed(1)}" y2="${gy.toFixed(1)}"/>`;
    svg += `<text class="vh-axis" x="${L - 6}" y="${(gy + 3).toFixed(1)}" text-anchor="end">${escAttr(yLabels[g])}</text>`;
  }
  for (let k = 0; k <= 4; k++) {
    const tt = tMin + (tMax - tMin) * k / 4;
    const anchor = k === 0 ? 'start' : (k === 4 ? 'end' : 'middle');
    svg += `<text class="vh-axis" x="${x(tt).toFixed(1)}" y="${H - 8}" text-anchor="${anchor}">${escAttr(vhFmtTime(tt, range))}</text>`;
  }
  if (metric === 'cpu') {
    nodeIds.forEach((id, i) => {
      const q = quotaOf(id);
      if (q > 100) svg += `<line x1="${L}" x2="${W - Rp}" y1="${y(q).toFixed(1)}" y2="${y(q).toFixed(1)}" style="stroke:${VH_COLORS[i % VH_COLORS.length]};opacity:.45" stroke-dasharray="3 5" vector-effect="non-scaling-stroke"><title>${escAttr(id)} 配额 ${q}%</title></line>`;
    });
  }
  lines.forEach((ln, i) => {
    const d = ln.pts.map((p, j) => `${j ? 'L' : 'M'}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join(' ');
    if (ln.fill) {
      const base = y(0).toFixed(1);
      svg += `<path d="${d} L${x(ln.pts[ln.pts.length - 1].t).toFixed(1)},${base} L${x(ln.pts[0].t).toFixed(1)},${base} Z" fill="url(#vhGrad${i})" stroke="none"/>`;
    }
    svg += `<path d="${d}" fill="none" style="stroke:${ln.color}" stroke-width="${ln.dash ? 1.4 : 2}" stroke-linejoin="round" stroke-linecap="round"${ln.dash ? ' stroke-dasharray="4 4"' : ''} vector-effect="non-scaling-stroke"/>`;
    const last = ln.pts[ln.pts.length - 1];
    svg += `<circle cx="${x(last.t).toFixed(1)}" cy="${y(last.v).toFixed(1)}" r="3" style="fill:${ln.color}"><title>${escAttr(ln.label)} · ${escAttr(vhFmtVal(last.v, metric))}</title></circle>`;
  });
  svg += '</svg>';
  chart.innerHTML = svg;
  const metricNote = metric === 'net' ? '（Rx + Tx 总吞吐）' : (metric === 'req' ? '（实线成功 / 虚线异常）' : '');
  if (legend) legend.innerHTML = lines.map(ln =>
    `<span class="vh-leg"><i style="background:${ln.color};${ln.dash ? 'opacity:.7;' : ''}"></i>${escAttr(ln.label)}</span>`).join('') +
    (metricNote ? `<span class="muted" style="font-size:0.72rem;">${metricNote}</span>` : '');
  if (summary) summary.innerHTML = lines.filter(ln => !ln.dash).map(ln => {
    const vals = ln.pts.map(p => p.v);
    let cur = vals[vals.length - 1];
    const live = window._ADM_LAST_NODES && window._ADM_LAST_NODES[ln.id];
    const hasVps = Boolean(live && live.vps && typeof live.vps === 'object' && Object.keys(live.vps).length > 0);
    const isOnline = Boolean(live && live.online !== false && hasVps);
    if (metric === 'cpu' && isOnline && live.vps.cpu_percent != null) cur = vmNum(live.vps.cpu_percent);
    /* 采样点为聚合桶均值，CPU 峰值须取后端桶内真实峰值 */
    const peak = metric === 'cpu'
      ? Math.max(...ln.pts.map(p => Math.max(p.v, vmNum(p.raw && p.raw.cpu_peak))))
      : Math.max(...vals);
    const mean = vals.reduce((a, b) => a + b, 0) / vals.length;
    let extra = '';
    if (metric === 'req') {
      const errSum = ln.pts.reduce((a, p) => a + vmNum(p.raw.req_err), 0);
      const okSum = vals.reduce((a, b) => a + b, 0);
      extra = `<span>累计成功 <b class="tnum">${Math.round(okSum)}</b></span><span>累计异常 <b class="tnum" style="color:${errSum ? 'var(--err)' : 'inherit'};">${Math.round(errSum)}</b></span>`;
    }
    return `<div class="vh-sum"><span class="vh-leg"><i style="background:${ln.color};"></i><b>${escAttr(ln.label)}</b></span>
      <span>${isOnline ? '当前' : '离线 · 末次'} <b class="tnum">${escAttr(vhFmtVal(cur, metric))}</b></span>
      <span>峰值 <b class="tnum">${escAttr(vhFmtVal(peak, metric))}</b></span>
      <span>均值 <b class="tnum">${escAttr(vhFmtVal(mean, metric))}</b></span>${extra}</div>`;
  }).join('');
}

/* ==================== 5. PURE MONITOR DASHBOARD ==================== */
/* MON_ACTIVE_SEQ 为在途请求的序号，0 表示空闲；仅当它仍等于最新序号时才算有效单飞。
   已作废的在途请求不阻塞后续静默轮询，过期回包一律丢弃；force 用于强制顶替在途请求 */
let MON_POLL_SEQ = 0;
let MON_ACTIVE_SEQ = 0;
function getMonitorPollSeq() { return MON_POLL_SEQ; }
function bumpMonitorPollSeq() { MON_POLL_SEQ++; VPS_HIST.seq++; }
async function loadMonitorTab(silent = false, force = false) {
  if (silent && !force && MON_ACTIVE_SEQ > 0 && MON_ACTIVE_SEQ === MON_POLL_SEQ) return;
  const seq = ++MON_POLL_SEQ;
  MON_ACTIVE_SEQ = seq;
  try {
    const d = await api('/__zy/admin/overview');
    if (seq !== MON_POLL_SEQ) return;
    if (silent && !document.getElementById('tab-monitor')?.classList.contains('active')) return;
    renderPeerCluster(d.peer_sync, d.peer_remote_status);
    try { renderDualNodes(d); } catch (e) { console.warn('dual nodes render failed', e); }
    /* 静默轮询不顶替仍有效的在途历史请求，但已有历史数据时须立即按最新节点在线态刷新汇总标签 */
    const histPending = VPS_HIST.pending > 0 && VPS_HIST.pending === VPS_HIST.seq;
    if (VPS_HIST.data) renderVpsHistory();
    if (!silent || (!histPending && (!VPS_HIST.loadedAt || Date.now() - VPS_HIST.loadedAt > 60000))) loadVpsHistory();
    const v = d.vps || {};
    const kpis = document.getElementById('vpsKpis');
    if (kpis) kpis.innerHTML = `
      <div class="kpi surface"><div class="lbl">CPU 负载</div><div class="val">${vmNum(v.cpu_percent)}%</div><div class="kpi-sub">${v.is_container_quota ? `配额 ${vmNum(v.cpu_quota_percent)}% (${vmNum(v.cpu_cores)} 核)` : `${vmNum(v.cpu_cores)} 核心`}</div></div>
      <div class="kpi surface"><div class="lbl">内存占用</div><div class="val">${vmNum(v.mem_used_mb)} MB</div><div class="kpi-sub">总计 ${vmNum(v.mem_total_mb)} MB</div></div>
      <div class="kpi surface"><div class="lbl">磁盘占用</div><div class="val">${vmNum(v.disk_used_gb)} GB</div><div class="kpi-sub">总计 ${vmNum(v.disk_total_gb)} GB</div></div>
      <div class="kpi surface"><div class="lbl">实时网速 (↓ / ↑)</div><div class="val">${vmNum(v.net_rx_kbps)} / ${vmNum(v.net_tx_kbps)}</div><div class="kpi-sub">KB/s</div></div>
    `;
  } catch (e) { if (!silent && seq === MON_POLL_SEQ) toast(e.message); }
  finally { if (MON_ACTIVE_SEQ === seq) MON_ACTIVE_SEQ = 0; }
}
async function saveStrategy() {
  const sel = document.getElementById('rotatorStrategySel');
  if (!sel) return;
  const strategy = sel.value;
  try {
    await api('/__zy/admin/rotator/strategy', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ strategy })
    });
    toast('已切换策略: ' + strategy);
    loadAccountsTab();
  } catch (e) { toast(e.message); }
}

/* ==================== 用户审计 · 申诉工单（复合筛选 + 多选 + 底部浮动批量坞） ==================== */
const APPEAL = { status: 'pending', type: '', q: '', page: 1, pageSize: 100, items: new Map(), sel: new Set(), busy: false, seq: 0 };
const APPEAL_ST_MAP = {
  pending: ['b-warn', '待审核'], approved: ['b-ok', '已通过'], cleared: ['b-ok', '已清零'],
  unbanned: ['b-ok', '已解封'], reduced: ['b-info', '已减免'], rejected: ['b-err', '已驳回'],
};
function appealTypeOf(a) { return a && a.appeal_type === 'ban' ? 'ban' : 'penalty'; }
function appealKey(a) { return String(a && a.id != null ? a.id : ''); }
function renderAppealsList(items, pendingTotal) {
  const box = document.getElementById('secAppealsBox');
  if (!box) return;
  const list = Array.isArray(items) ? items : [];
  const badge = document.getElementById('secPendingAppealsBadge');
  if (badge) badge.textContent = `${pendingTotal != null ? pendingTotal : list.filter(a => a.status === 'pending').length} 待审`;
  APPEAL.items = new Map(list.map(a => [appealKey(a), a]));
  APPEAL.sel.forEach(id => { const a = APPEAL.items.get(id); if (!a || a.status !== 'pending') APPEAL.sel.delete(id); });
  if (!list.length) {
    box.innerHTML = '<div class="muted tc" style="padding:10px 0;">当前筛选下暂无申诉工单</div>';
    syncAppealActionBar();
    return;
  }
  box.innerHTML = list.map(a => {
    const id = appealKey(a);
    const type = appealTypeOf(a);
    const pending = a.status === 'pending';
    const [cls, txt] = APPEAL_ST_MAP[a.status] || ['b-dim', String(a.status || '--')];
    const typeBadge = type === 'ban'
      ? '<span class="badge b-err">封禁申诉</span>'
      : '<span class="badge b-warn">DEBUFF 申诉</span>';
    const facts = type === 'ban'
      ? `<div class="appeal-line"><span class="muted">封禁理由：</span>${escHtml(admScrubText(a.ban_reason_snapshot || '未填理由'))}</div>`
      : `<div class="appeal-line tnum"><span class="muted">层数：</span>提交时 ${escHtml(a.stacks_at_submit ?? 0)} 层 · 当前 ${escHtml(a.current_stacks ?? a.stacks_at_submit ?? 0)} 层${a.frozen_at_submit ? ' · 已冻结' : ''}</div>`;
    const snaps = (Array.isArray(a.events_snapshot) ? a.events_snapshot : []).slice(0, 4).map(ev => {
      const code = ev.reason_code || ev.reason || 'event';
      const detail = ev.snapshot ? (typeof ev.snapshot === 'string' ? ev.snapshot : JSON.stringify(ev.snapshot)) : '';
      return `<div class="muted mono appeal-snap">[${escHtml(code)}] ${escHtml(admScrubText(detail).slice(0, 140))}</div>`;
    }).join('');
    const on = APPEAL.sel.has(id);
    const name = admDisplayName(a);
    return `<div class="appeal-item${on ? ' selected' : ''}${pending ? '' : ' is-closed'}" data-appeal-id="${escHtml(id)}" role="option" tabindex="0" aria-selected="${on}"${pending ? '' : ' aria-disabled="true"'}>
      <div class="appeal-head">
        <div class="row-flex appeal-head-main">
          <input type="checkbox" class="du-cb appeal-cb" data-appeal-id="${escHtml(id)}" aria-label="选择 ${escHtml(name)} 的申诉"${on ? ' checked' : ''}${pending ? '' : ' disabled'} />
          ${admMemberHtml(a, name, 'appeal-member')}
          ${typeBadge}
          <span class="badge ${cls}">${escHtml(txt)}</span>
        </div>
        <span class="muted tnum appeal-time">${escHtml(fmtBjtTs(a.created_at))}</span>
      </div>
      ${facts}
      <div class="appeal-line"><span class="muted">申诉理由：</span>${escHtml(admScrubText(a.user_reason || '--'))}</div>
      ${snaps ? `<div class="appeal-snaps">${snaps}</div>` : ''}
      ${a.admin_reply ? `<div class="appeal-line muted">管理员回复：${escHtml(admScrubText(a.admin_reply))}</div>` : ''}
    </div>`;
  }).join('');
  syncAppealActionBar();
}
function appealSelected() { return [...APPEAL.sel].map(id => APPEAL.items.get(id)).filter(a => a && a.status === 'pending'); }
function syncAppealActionBar() {
  const picked = appealSelected();
  const n = picked.length;
  document.querySelectorAll('#secAppealsBox .appeal-item').forEach(el => {
    const on = APPEAL.sel.has(el.dataset.appealId);
    el.classList.toggle('selected', on);
    el.setAttribute('aria-selected', on ? 'true' : 'false');
    const cb = el.querySelector('.appeal-cb');
    if (cb) cb.checked = on;
  });
  const pendingIds = [...APPEAL.items.values()].filter(a => a.status === 'pending').map(appealKey);
  const all = document.getElementById('appealSelectAll');
  if (all) {
    all.disabled = !pendingIds.length;
    all.checked = pendingIds.length > 0 && n === pendingIds.length;
    all.indeterminate = n > 0 && n < pendingIds.length;
  }
  const bar = document.getElementById('auditAppealActionBar');
  if (bar) bar.classList.toggle('active', n > 0);
  if (typeof syncAuditActionBars === 'function') syncAuditActionBars();
  const inp = document.getElementById('appealReplyInput');
  if (inp) inp.classList.toggle('hidden', !n);
  const txt = document.getElementById('appealSelText');
  if (txt) {
    txt.classList.toggle('hidden', !n);
    if (n === 1) txt.innerHTML = `已选 <b>${escHtml(admDisplayName(picked[0]))}</b> · ${appealTypeOf(picked[0]) === 'ban' ? '封禁申诉' : 'DEBUFF 申诉'}`;
    else if (n > 1) {
      const bans = picked.filter(a => appealTypeOf(a) === 'ban').length;
      txt.innerHTML = `已选 <b class="tnum">${n}</b> 条${bans ? ` · 含封禁申诉 ${bans} 条` : ''}`;
    } else txt.innerHTML = '';
  }
  const clr = document.getElementById('appealClearBtn');
  if (clr) clr.classList.toggle('hidden', !n);
  document.querySelectorAll('#auditAppealActionBar [data-appeal-act]').forEach(b => {
    const act = b.getAttribute('data-appeal-act');
    if (act === 'reduce') {
      const fit = n === 1 && appealTypeOf(picked[0]) === 'penalty';
      b.disabled = APPEAL.busy || !fit;
      return;
    }
    b.disabled = APPEAL.busy || !n;
    if (act === 'reject') b.textContent = picked.some(a => appealTypeOf(a) === 'ban') ? '批量驳回并清退' : '批量驳回';
  });
}
function appealToggle(id) {
  const a = APPEAL.items.get(id);
  if (!a || a.status !== 'pending') return;
  if (APPEAL.sel.has(id)) APPEAL.sel.delete(id); else APPEAL.sel.add(id);
  syncAppealActionBar();
}
function appealClearSelection() { APPEAL.sel.clear(); syncAppealActionBar(); }
(function bindAppealsBox() {
  const box = document.getElementById('secAppealsBox');
  if (box) {
    box.addEventListener('change', e => {
      const t = e.target;
      if (!t || !t.classList || !t.classList.contains('appeal-cb')) return;
      const id = t.dataset.appealId;
      if (t.checked) APPEAL.sel.add(id); else APPEAL.sel.delete(id);
      syncAppealActionBar();
    });
    box.addEventListener('click', e => {
      const t = e.target;
      if (!t || !t.closest || t.closest('input, button, a, label')) return;
      const sel = window.getSelection ? String(window.getSelection()) : '';
      if (sel && sel.trim()) return;
      const el = t.closest('.appeal-item');
      if (el) appealToggle(el.dataset.appealId);
    });
    box.addEventListener('keydown', e => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      if (e.target && e.target.classList && e.target.classList.contains('appeal-cb')) return;
      const el = e.target && e.target.closest ? e.target.closest('.appeal-item') : null;
      if (el) { e.preventDefault(); appealToggle(el.dataset.appealId); }
    });
  }
  const all = document.getElementById('appealSelectAll');
  if (all) all.addEventListener('change', () => {
    if (all.checked) APPEAL.items.forEach((a, id) => { if (a.status === 'pending') APPEAL.sel.add(id); });
    else APPEAL.sel.clear();
    syncAppealActionBar();
  });
})();

async function loadAppealsList(page) {
  if (page) APPEAL.page = page;
  const stSel = document.getElementById('appealFilterSel');
  const tpSel = document.getElementById('appealTypeSel');
  APPEAL.status = stSel ? (stSel.value || 'pending') : 'pending';
  APPEAL.type = tpSel ? (tpSel.value || '') : '';
  const qs = new URLSearchParams({ status: APPEAL.status, page: String(APPEAL.page), page_size: String(APPEAL.pageSize) });
  if (APPEAL.type) qs.set('appeal_type', APPEAL.type);
  if (APPEAL.q) qs.set('q', APPEAL.q);
  const seq = ++APPEAL.seq;
  try {
    const r = await api(`/__zy/admin/appeals?${qs.toString()}`);
    if (seq !== APPEAL.seq) return;
    const items = Array.isArray(r && r.items) ? r.items : [];
    const meta = admPageMeta(r && r.pagination, APPEAL.pageSize);
    if (!r || !r.pagination) { meta.total = items.length; meta.pages = 1; meta.page = 1; }
    APPEAL.page = meta.page;
    const s = (r && r.summary) || {};
    const pendingTotal = s.pending ?? (r && r.pending_count) ?? (APPEAL.status === 'pending' ? meta.total : null);
    renderAppealsList(items, pendingTotal);
    renderAdmPager('appealPager', 'appeals', meta, pg => loadAppealsList(pg));
  } catch (e) { toast(e.message); }
}
function onAppealFilterChange() {
  APPEAL.sel.clear();
  loadAppealsList(1);
}
const onAppealSearchInput = admDebounce(v => {
  APPEAL.q = String(v || '').trim();
  APPEAL.sel.clear();
  loadAppealsList(1);
}, 300);

/* 批量裁决：仅处理仍为 pending 的工单，后端对已处理工单幂等记入 skipped */
async function batchResolveAppeals(decision) {
  const picked = appealSelected();
  const n = picked.length;
  if (!n || APPEAL.busy || (decision !== 'approve' && decision !== 'reject')) return;
  const bans = picked.filter(a => appealTypeOf(a) === 'ban').length;
  if (decision === 'reject') {
    const warn = bans
      ? `确认驳回选中的 ${n} 条申诉？其中 ${bans} 条封禁申诉驳回后将直接删除对应成员账号与 Key，并累计封禁前科 +1（满 3 次永久禁入）！`
      : `确认驳回选中的 ${n} 条 DEBUFF 申诉？`;
    if (!confirm(warn)) return;
  } else if (n > 1 && !confirm(`确认批量通过选中的 ${n} 条申诉？封禁申诉将解封恢复，DEBUFF 申诉将清零。`)) return;
  const inp = document.getElementById('appealReplyInput');
  const admin_note = inp ? inp.value.trim() : '';
  APPEAL.busy = true;
  syncAppealActionBar();
  try {
    const r = await admPostJson('/__zy/admin/appeals/batch', {
      appeal_ids: picked.map(a => Number(a.id)).filter(Number.isFinite), decision, admin_note,
    });
    toast(admBatchSummary(r, n, `已${decision === 'approve' ? '通过' : '驳回'} ${n} 条申诉`));
    if (inp) inp.value = '';
    APPEAL.sel.clear();
    await loadAppealsList();
  } catch (e) { toast(e.message); }
  finally { APPEAL.busy = false; syncAppealActionBar(); }
}
/* 单条精细裁决（减免 1 层）沿用逐条接口 */
async function resolveAppeal(decision) {
  const picked = appealSelected();
  if (picked.length !== 1 || APPEAL.busy) return;
  const a = picked[0];
  if (decision !== 'reduce' || appealTypeOf(a) !== 'penalty') return;
  const inp = document.getElementById('appealReplyInput');
  const admin_reply = inp ? inp.value.trim() : '';
  APPEAL.busy = true;
  syncAppealActionBar();
  try {
    await admPostJson(`/__zy/admin/appeals/${encodeURIComponent(a.id)}/resolve`, {
      decision: 'reduce', reduce_by: 1, admin_reply, appeal_type: 'penalty',
    });
    toast(`已为「${admDisplayName(a)}」减免 1 层 DEBUFF`);
    if (inp) inp.value = '';
    APPEAL.sel.clear();
    await loadAppealsList();
  } catch (e) { toast(e.message); }
  finally { APPEAL.busy = false; syncAppealActionBar(); }
}

/* ---------- VPS 监控页事件委托 ---------- */
/* 静态分段按钮与节点卡片模板：只认显式白名单动作，载荷取自 data-vh-range / data-vh-metric / data-node */
document.addEventListener('click', e => {
  const btn = e.target && e.target.closest ? e.target.closest('[data-mon-action]') : null;
  if (!btn || btn.disabled) return;
  switch (btn.dataset.monAction) {
    case 'hist-range': setVpsHistRange(btn.dataset.vhRange); break;
    case 'hist-metric': setVpsHistMetric(btn.dataset.vhMetric); break;
    case 'set-primary': setClusterPrimary(btn.dataset.node, btn); break;
  }
});
