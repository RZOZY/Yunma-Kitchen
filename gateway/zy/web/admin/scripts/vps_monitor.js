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
function syncLogNodeOptions(nodeIds) {
  const sel = document.getElementById('logNodeSel');
  if (!sel) return;
  const ids = Array.from(new Set((nodeIds || []).map(x => String(x || '').trim()).filter(x => x && x !== '本机')));
  const prev = sel.value;
  const wanted = [''].concat(ids);
  if (prev && !wanted.includes(prev)) wanted.push(prev);
  const curOpts = Array.from(sel.options).map(o => o.value);
  if (curOpts.length === wanted.length && curOpts.every((v, i) => v === wanted[i])) return;
  sel.innerHTML = wanted.map(v => `<option value="${escAttr(v)}">${escAttr(v || '当前节点')}</option>`).join('');
  sel.value = prev;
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
function renderDualNodes(d) {
  const grid = document.getElementById('dualNodesGrid');
  if (!grid) return;
  let nodes = Array.isArray(d && d.nodes) ? d.nodes.filter(n => n && typeof n === 'object') : [];
  if (!nodes.length) {
    const ps = (d && d.peer_sync) || {};
    nodes = [{ node_id: ps.node_id || '本机', role: ps.role || 'primary', is_current: true, online: true, vps: (d && d.vps) || {}, services: (d && d.services) || {} }];
  }
  const cur = nodes.find(n => n.is_current);
  if (cur && cur.node_id) window._ADM_CUR_NODE = cur.node_id;
  const byId = {};
  nodes.forEach(n => { byId[String(n.node_id || '')] = n; });
  window._ADM_LAST_NODES = byId;
  const ps = window._ADM_PS || {};
  const primaryNode = vmPrimaryNodeId(byId);
  const ordered = vmSortNodes(Object.keys(byId), byId).map(k => byId[k]);
  syncLogNodeOptions(ordered.map(n => n.node_id));
  grid.innerHTML = ordered.map(n => {
    const id = String(n.node_id || '未知节点');
    const v = n.vps || {};
    const online = n.online !== false;
    const title = id;
    const isPrimary = n.is_primary != null ? Boolean(n.is_primary) : Boolean(primaryNode && id === primaryNode);
    const tunnelState = n.tunnel_state || ps.tunnel_state || '';
    let roleBadge = isPrimary
      ? '<span class="badge b-primary">主站 · 承接公网</span>'
      : (tunnelState === 'failover' ? '<span class="badge b-warn">应急接管中</span>' : '<span class="badge b-standby">热备待命</span>');
    if (n.is_current) roleBadge += '<span class="badge b-dim">当前命中</span>';
    const promoteBtn = isPrimary ? '' : `<button type="button" class="btn btn-ghost btn-sm nd-promote" data-node="${escAttr(id)}" onclick="setClusterPrimary(this.dataset.node, this)">设为主站</button>`;
    const st = online
      ? '<span class="dot-st dot-ok">在线</span>'
      : `<span class="dot-st nd-off">离线 · ${escAttr(peerAgo(n.last_seen_at))}</span>`;
    const cpuP = vmNum(v.cpu_percent);
    const cpuQuota = vmNum(v.cpu_quota_percent);
    const quotaScale = Boolean(v.is_container_quota) && cpuQuota > 100;
    const cpuBarP = quotaScale ? Math.min(100, (cpuP / cpuQuota) * 100) : cpuP;
    const cpuText = quotaScale ? `${cpuP.toFixed(1)}% / ${cpuQuota}%` : `${cpuP.toFixed(1)}%`;
    const cpuSub = v.is_container_quota && v.cpu_quota_percent
      ? `容器配额 ${vmNum(v.cpu_quota_percent)}%${v.cpu_cores ? ' · ' + v.cpu_cores + ' 核' : ''}`
      : (v.cpu_cores ? `${v.cpu_cores} 核心` : '');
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
        <div class="nd-badges">${roleBadge}${st}</div>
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
      ${promoteBtn ? `<div class="nd-actions">${promoteBtn}</div>` : ''}
    </div>`;
  }).join('');
}

const VPS_HIST = { range: '24h', metric: 'cpu', data: null, error: '', seq: 0, loadedAt: 0 };
async function setClusterPrimary(nodeId, btn) {
  if (!nodeId) return;
  if (!confirm(`确认将 ${nodeId} 设为主站？公网流量将切换到该节点。`)) return;
  if (btn) btn.disabled = true;
  try {
    const r = await api('/__zy/admin/cluster/primary', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ node_id: nodeId })
    });
    toast((r && r.message) || `正在切换主站至 ${nodeId}…`);
    loadMonitorTab(true);
    setTimeout(() => loadMonitorTab(true), 2500);
  } catch (e) { toast(e.message); }
  finally { if (btn) btn.disabled = false; }
}
const VH_COLORS = ['var(--primary)', '#38bdf8', '#a78bfa', '#f59e0b'];
function setVpsHistRange(r) {
  VPS_HIST.range = ['1h', '24h', '7d'].includes(r) ? r : '24h';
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
  try {
    const r = await api(`/__zy/admin/vps/history?range=${encodeURIComponent(VPS_HIST.range)}`);
    VPS_HIST.loadedAt = Date.now();
    if (seq !== VPS_HIST.seq) return;
    VPS_HIST.data = (r && typeof r === 'object') ? r : null;
    VPS_HIST.error = '';
  } catch (e) {
    if (seq !== VPS_HIST.seq) return;
    VPS_HIST.data = null;
    VPS_HIST.error = (e && e.message) || '历史接口暂不可用';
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
  const W = 720, H = 240, L = 52, Rp = 12, T = 12, B = 28;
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
  const x = t => L + (t - tMin) / (tMax - tMin) * (W - L - Rp);
  const y = v => T + (1 - Math.min(v, yMax) / yMax) * (H - T - B);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="负载趋势"><defs>`;
  lines.forEach((ln, i) => {
    svg += `<linearGradient id="vhGrad${i}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" style="stop-color:${ln.color};stop-opacity:${ln.fill === 'strong' ? 0.28 : 0.12}"/><stop offset="100%" style="stop-color:${ln.color};stop-opacity:0"/></linearGradient>`;
  });
  svg += '</defs>';
  for (let g = 0; g <= 4; g++) {
    const gv = yMax * g / 4, gy = y(gv);
    svg += `<line class="vh-grid" x1="${L}" x2="${W - Rp}" y1="${gy.toFixed(1)}" y2="${gy.toFixed(1)}"/>`;
    svg += `<text class="vh-axis" x="${L - 6}" y="${(gy + 3).toFixed(1)}" text-anchor="end">${escAttr(vhFmtVal(gv, metric))}</text>`;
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
    if (metric === 'cpu' && live && live.vps && live.vps.cpu_percent != null) cur = vmNum(live.vps.cpu_percent);
    const peak = Math.max(...vals), mean = vals.reduce((a, b) => a + b, 0) / vals.length;
    let extra = '';
    if (metric === 'req') {
      const errSum = ln.pts.reduce((a, p) => a + vmNum(p.raw.req_err), 0);
      const okSum = vals.reduce((a, b) => a + b, 0);
      extra = `<span>累计成功 <b class="tnum">${Math.round(okSum)}</b></span><span>累计异常 <b class="tnum" style="color:${errSum ? 'var(--err)' : 'inherit'};">${Math.round(errSum)}</b></span>`;
    }
    return `<div class="vh-sum"><span class="vh-leg"><i style="background:${ln.color};"></i><b>${escAttr(ln.label)}</b></span>
      <span>当前 <b class="tnum">${escAttr(vhFmtVal(cur, metric))}</b></span>
      <span>峰值 <b class="tnum">${escAttr(vhFmtVal(peak, metric))}</b></span>
      <span>均值 <b class="tnum">${escAttr(vhFmtVal(mean, metric))}</b></span>${extra}</div>`;
  }).join('');
}

/* ==================== 5. PURE MONITOR DASHBOARD ==================== */
async function loadMonitorTab(silent = false) {
  try {
    const d = await api('/__zy/admin/overview');
    renderPeerCluster(d.peer_sync, d.peer_remote_status);
    try { renderDualNodes(d); } catch (e) { console.warn('dual nodes render failed', e); }
    if (!silent || !VPS_HIST.loadedAt || Date.now() - VPS_HIST.loadedAt > 60000) loadVpsHistory();
    else renderVpsHistory();
    const v = d.vps || {};
    const s = d.summary || {};
    document.getElementById('vpsKpis').innerHTML = `
      <div class="kpi surface"><div class="lbl">CPU 负载</div><div class="val">${v.cpu_percent}%</div><div class="kpi-sub">${v.is_container_quota ? `配额 ${v.cpu_quota_percent}% (${v.cpu_cores} 核)` : `${v.cpu_cores} 核心`}</div></div>
      <div class="kpi surface"><div class="lbl">内存占用</div><div class="val">${v.mem_used_mb} MB</div><div class="kpi-sub">总计 ${v.mem_total_mb} MB</div></div>
      <div class="kpi surface"><div class="lbl">磁盘占用</div><div class="val">${v.disk_used_gb} GB</div><div class="kpi-sub">总计 ${v.disk_total_gb} GB</div></div>
      <div class="kpi surface"><div class="lbl">实时网速 (↓ / ↑)</div><div class="val">${v.net_rx_kbps} / ${v.net_tx_kbps}</div><div class="kpi-sub">KB/s</div></div>
      <div class="kpi surface"><div class="lbl">社区成员</div><div class="val">${s.discord_users_total || 0}</div><div class="kpi-sub">已验证身份</div></div>
      <div class="kpi surface"><div class="lbl">活跃密钥</div><div class="val">${s.keys_active || 0} / ${s.keys_total || 0}</div><div class="kpi-sub">启用 / 总数</div></div>
      <div class="kpi surface"><div class="lbl">今日成功</div><div class="val" style="color:var(--primary-ink);">${s.today_success || 0}</div><div class="kpi-sub">北京时间 ${escAttr(s.bjt_date || fmtBjtDate())}</div></div>
      <div class="kpi surface"><div class="lbl">今日异常</div><div class="val">${s.today_errors || 0}</div><div class="kpi-sub">非 200 响应</div></div>
    `;
    const svcs = d.services || {};
    document.getElementById('svcHealth').innerHTML = Object.entries(svcs).map(([k, info]) => `
      <div class="kpi">
        <div class="lbl">${escAttr(k)}</div>
        <div class="val" style="font-size:0.96rem;">
          <span class="dot-st ${info.online ? 'dot-ok' : 'dot-err'}">${info.online ? '在线' : '离线'}</span>
        </div>
        <div class="kpi-sub mono" title="${escAttr(info.detail || '')}">${escAttr(info.detail || '--')}</div>
      </div>
    `).join('');

  } catch (e) { if (!silent) toast(e.message); }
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

async function reverifyDiscordUser(did) {
  try {
    const r = await api(`/__zy/admin/discord-users/${encodeURIComponent(did)}/reverify`, { method: 'POST' });
    toast(r.message || (r.verified ? '复核通过' : '复核未通过'));
    loadKeysTab();
  } catch (e) { toast(e.message); }
}
async function extendDiscordActivation(did) {
  try {
    await api(`/__zy/admin/discord-users/${encodeURIComponent(did)}`, {
      method: 'PATCH', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ extend_activation: true })
    });
    toast('已手动续满饭票周期');
    loadKeysTab();
  } catch (e) { toast(e.message); }
}
async function clearDiscordUaFlags(did) {
  try {
    await api(`/__zy/admin/discord-users/${encodeURIComponent(did)}`, {
      method: 'PATCH', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ clear_ua_flags: true })
    });
    toast('已清空可疑 UA 告警');
    loadKeysTab();
  } catch (e) { toast(e.message); }
}

async function quickPenaltyAction(did, action) {
  let reason = '';
  if (action === 'freeze_apply') {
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
    loadKeysTab();
    const auditPanel = document.getElementById('tab-audit');
    if (auditPanel && auditPanel.classList.contains('active')) loadSecurityTab();
  } catch (e) { toast(e.message); }
}

let APPEALS = new Map();
let APPEAL_SEL = '';
let APPEAL_BUSY = false;
const APPEAL_ACTS = { ban: ['unban', 'reject'], penalty: ['clear', 'reduce', 'reject'] };
function appealTypeOf(a) { return a && a.appeal_type === 'ban' ? 'ban' : 'penalty'; }
function renderAppealsList(items) {
  const box = document.getElementById('secAppealsBox');
  if (!box) return;
  const list = Array.isArray(items) ? items : [];
  const pendingCnt = list.filter(a => a.status === 'pending').length;
  const badge = document.getElementById('secPendingAppealsBadge');
  if (badge) badge.textContent = `${pendingCnt} 待审`;
  APPEALS = new Map(list.map(a => [String(a.id), a]));
  if (!APPEALS.has(APPEAL_SEL)) APPEAL_SEL = '';
  if (!list.length) {
    box.innerHTML = '<div class="muted tc" style="padding:10px 0;">暂无申诉工单</div>';
    syncAppealActionBar();
    return;
  }
  const stMap = {
    pending: ['b-warn', '待审核'], approved: ['b-ok', '已通过'], cleared: ['b-ok', '已清零'],
    unbanned: ['b-ok', '已解封'], reduced: ['b-info', '已减免'], rejected: ['b-err', '已驳回'],
  };
  box.innerHTML = list.map(a => {
    const id = String(a.id);
    const type = appealTypeOf(a);
    const [cls, txt] = stMap[a.status] || ['b-dim', String(a.status || '--')];
    const typeBadge = type === 'ban'
      ? '<span class="badge b-err">封禁申诉</span>'
      : '<span class="badge b-warn">DEBUFF 申诉</span>';
    const facts = type === 'ban'
      ? `<div class="appeal-line"><span class="muted">封禁理由：</span>${escHtml(a.ban_reason_snapshot || '未填理由')}</div>`
      : `<div class="appeal-line tnum"><span class="muted">层数：</span>提交时 ${escHtml(a.stacks_at_submit ?? 0)} 层 · 当前 ${escHtml(a.current_stacks ?? a.stacks_at_submit ?? 0)} 层${a.frozen_at_submit ? ' · 已冻结' : ''}</div>`;
    const snaps = (Array.isArray(a.events_snapshot) ? a.events_snapshot : []).slice(0, 4).map(ev => {
      const code = ev.reason_code || ev.reason || 'event';
      const detail = ev.snapshot ? (typeof ev.snapshot === 'string' ? ev.snapshot : JSON.stringify(ev.snapshot)) : '';
      return `<div class="muted mono appeal-snap">[${escHtml(code)}] ${escHtml(detail.slice(0, 140))}</div>`;
    }).join('');
    const on = id === APPEAL_SEL;
    return `<div class="appeal-item${on ? ' selected' : ''}${a.status === 'pending' ? '' : ' is-closed'}" data-appeal-id="${escHtml(id)}" role="option" tabindex="0" aria-selected="${on}">
      <div class="appeal-head">
        <div class="row-flex">
          <b>${escHtml(a.global_name || a.username || '成员')}</b>
          ${typeBadge}
          <span class="badge ${cls}">${escHtml(txt)}</span>
        </div>
        <span class="muted tnum appeal-time">${escHtml(fmtBjtTs(a.created_at))}</span>
      </div>
      ${facts}
      <div class="appeal-line"><span class="muted">申诉理由：</span>${escHtml(a.user_reason || '--')}</div>
      ${snaps ? `<div class="appeal-snaps">${snaps}</div>` : ''}
      ${a.admin_reply ? `<div class="appeal-line muted">管理员回复：${escHtml(a.admin_reply)}</div>` : ''}
    </div>`;
  }).join('');
  syncAppealActionBar();
}
function syncAppealActionBar() {
  const a = APPEAL_SEL ? APPEALS.get(APPEAL_SEL) : null;
  const pending = !!a && a.status === 'pending';
  document.querySelectorAll('#secAppealsBox .appeal-item').forEach(el => {
    const on = el.dataset.appealId === APPEAL_SEL;
    el.classList.toggle('selected', on);
    el.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const bar = document.getElementById('auditAppealActionBar');
  if (bar) bar.classList.toggle('active', !!a);
  const txt = document.getElementById('appealSelText');
  if (txt) {
    txt.classList.toggle('hidden', !a);
    txt.innerHTML = a ? `已选 <b>${escHtml(a.global_name || a.username || '成员')}</b> · ${appealTypeOf(a) === 'ban' ? '封禁申诉' : 'DEBUFF 申诉'}` : '';
  }
  const inp = document.getElementById('appealReplyInput');
  if (inp) inp.classList.toggle('hidden', !pending);
  const allowed = a ? APPEAL_ACTS[appealTypeOf(a)] : [];
  document.querySelectorAll('#auditAppealActionBar [data-appeal-act]').forEach(b => {
    const act = b.getAttribute('data-appeal-act');
    const fit = !a || allowed.includes(act);
    b.classList.toggle('hidden', !fit);
    b.disabled = !pending || !fit || APPEAL_BUSY;
    if (act === 'reject') b.textContent = a && appealTypeOf(a) === 'ban' ? '驳回并清退' : '驳回';
  });
}
(function bindAppealsBox() {
  const box = document.getElementById('secAppealsBox');
  if (!box) return;
  const pick = el => {
    const id = el.dataset.appealId;
    if (APPEAL_SEL !== id) {
      const inp = document.getElementById('appealReplyInput');
      if (inp) inp.value = '';
    }
    APPEAL_SEL = APPEAL_SEL === id ? '' : id;
    syncAppealActionBar();
  };
  box.addEventListener('click', e => {
    const el = e.target && e.target.closest ? e.target.closest('.appeal-item') : null;
    if (el) pick(el);
  });
  box.addEventListener('keydown', e => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const el = e.target && e.target.closest ? e.target.closest('.appeal-item') : null;
    if (el) { e.preventDefault(); pick(el); }
  });
})();

async function loadAppealsList() {
  const st = document.getElementById('appealFilterSel') ? document.getElementById('appealFilterSel').value : 'pending';
  try {
    const r = await api(`/__zy/admin/appeals?status=${encodeURIComponent(st)}`);
    renderAppealsList(r.items || []);
  } catch (e) { toast(e.message); }
}

async function resolveAppeal(decision) {
  const a = APPEAL_SEL ? APPEALS.get(APPEAL_SEL) : null;
  if (!a || a.status !== 'pending' || APPEAL_BUSY) return;
  if (!APPEAL_ACTS[appealTypeOf(a)].includes(decision)) return;
  if (appealTypeOf(a) === 'ban' && decision === 'reject'
    && !confirm('确认驳回该封禁申诉？驳回后将直接删除该成员账号与 Key，并累计封禁前科 +1（满 3 次永久禁入）！')) return;
  const inp = document.getElementById('appealReplyInput');
  const admin_reply = inp ? inp.value.trim() : '';
  const body = { decision, admin_reply, appeal_type: appealTypeOf(a) };
  if (decision === 'reduce') body.reduce_by = 1;
  APPEAL_BUSY = true;
  syncAppealActionBar();
  try {
    await api(`/__zy/admin/appeals/${encodeURIComponent(a.id)}/resolve`, {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
    });
    toast('申诉已裁决');
    if (inp) inp.value = '';
    APPEAL_SEL = '';
    await loadSecurityTab();
  } catch (e) { toast(e.message); }
  finally { APPEAL_BUSY = false; syncAppealActionBar(); }
}
