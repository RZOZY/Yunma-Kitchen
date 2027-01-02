/* ==================== 节点监控：单主力机资源 + 近 7 天历史 ==================== */
function vmNum(v) { const n = Number(v); return Number.isFinite(n) ? n : 0; }
/* 可选读数：缺失或非法返回 null，真实的 0 原样保留；vmOptText 将缺失显示为 -- */
function vmOptNum(v) {
  if (typeof v !== 'number' && (typeof v !== 'string' || !v.trim())) return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}
function vmOptText(v, unit = '') {
  const n = vmOptNum(v);
  return n === null ? '--' : n + unit;
}
function fmtKbps(k) { k = vmNum(k); return k >= 1024 ? (k / 1024).toFixed(2) + ' MB/s' : k.toFixed(1) + ' KB/s'; }
function fmtUptimeSec(sec) {
  sec = vmOptNum(sec);
  if (sec === null || sec < 0) return '--';
  if (sec === 0) return '0 分钟';
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return `${d} 天 ${h} 小时`;
  if (h) return `${h} 小时 ${m} 分`;
  return `${Math.max(1, m)} 分钟`;
}
/* 最近一次概览中的本机节点名与实时指标，供历史汇总的『当前』值取用 */
const VPS_LIVE = { nodeId: '', vps: null };

/* pending 为在途历史请求的序号，0 表示空闲 */
const VPS_HIST = { range: '24h', metric: 'cpu', data: null, error: '', seq: 0, loadedAt: 0, pending: 0 };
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
  if (vmOptNum(v) === null) return '--';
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
/* 缺失或非法的读数返回 null，不参与绘图与汇总 */
function vhValue(pt, metric) {
  if (!pt || typeof pt !== 'object') return null;
  if (metric === 'cpu') return vmOptNum(pt.cpu_percent);
  if (metric === 'mem') return vmOptNum(pt.mem_percent);
  if (metric === 'net') {
    const rx = vmOptNum(pt.net_rx_kbps), tx = vmOptNum(pt.net_tx_kbps);
    return rx === null && tx === null ? null : (rx ?? 0) + (tx ?? 0);
  }
  return vmOptNum(pt.req_ok);
}
function renderVpsHistory() {
  const chart = document.getElementById('vhChart');
  const legend = document.getElementById('vhLegend');
  const summary = document.getElementById('vhSummary');
  if (!chart) return;
  const metric = VPS_HIST.metric, range = VPS_HIST.range;
  const data = VPS_HIST.data || {};
  const series = data.series && typeof data.series === 'object' ? data.series : {};
  /* 单主力机只画一条主线：优先取本机节点，节点名未上报时取首条有数据的序列 */
  const ids = Object.keys(series).filter(k => Array.isArray(series[k]) && series[k].length);
  const id = ids.includes(VPS_LIVE.nodeId) ? VPS_LIVE.nodeId : (ids[0] || '');
  const pts = (id ? series[id] : [])
    .filter(p => p && typeof p === 'object')
    .map(p => ({ t: vhTs(p.ts), v: vhValue(p, metric), err: vmOptNum(p.req_err), peak: vmOptNum(p.cpu_peak) }))
    .filter(p => p.t > 0).sort((a, b) => a.t - b.t);
  const validPts = pts.filter(p => p.v !== null);
  if (!validPts.length) {
    chart.innerHTML = `<div class="vh-empty">${VPS_HIST.error ? '历史数据暂不可用：' + escHtml(VPS_HIST.error) : (pts.length ? '所选时间范围内暂无有效采样数据' : '所选时间范围内暂无采样数据')}</div>`;
    if (legend) legend.innerHTML = '';
    if (summary) summary.innerHTML = '';
    return;
  }
  const label = chainSafeName(id, CHAIN_PRIMARY_NODE);
  const lines = [{ label, color: 'var(--primary)', pts: validPts }];
  const errPts = pts.filter(p => p.err !== null);
  if (metric === 'req' && errPts.some(p => p.err > 0)) {
    lines.push({ label: label + ' 异常', color: 'var(--err)', pts: errPts.map(p => ({ t: p.t, v: p.err })), dash: true });
  }
  /* 实时值只用于本机序列；节点名不一致时退回末次采样 */
  const live = !VPS_LIVE.nodeId || VPS_LIVE.nodeId === id ? VPS_LIVE.vps : null;
  const tMin = pts[0].t;
  const tMax = Math.max(pts[pts.length - 1].t, tMin + 1);
  const vMax = Math.max(0, ...lines.flatMap(ln => ln.pts.map(p => p.v)));
  const quotaMap = data.quota_map || {};
  const quota = metric !== 'cpu' ? 0
    : (quotaMap[id] != null ? vmNum(quotaMap[id]) : (live && live.is_container_quota ? vmNum(live.cpu_quota_percent) : 0));
  const yMax = metric === 'cpu'
    ? Math.max(100, quota, Math.ceil(vMax / 25) * 25)
    : (metric === 'mem' ? 100 : vhNiceMax(vMax * 1.1));
  /* 左侧留白按最长纵轴标签动态预留，保证标签左缘始终落在 viewBox 内 */
  const yLabels = [0, 1, 2, 3, 4].map(g => vhFmtVal(yMax * g / 4, metric));
  const maxTickChars = Math.max(...yLabels.map(s => s.length));
  const L = Math.min(200, Math.max(68, Math.ceil(maxTickChars * 13) + 18));
  const W = 720, H = 240, Rp = 12, T = 16, B = 30;
  const x = t => L + (t - tMin) / (tMax - tMin) * (W - L - Rp);
  const y = v => T + (1 - Math.min(v, yMax) / yMax) * (H - T - B);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="负载趋势"><defs><linearGradient id="vhGrad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" style="stop-color:var(--primary);stop-opacity:0.28"/><stop offset="100%" style="stop-color:var(--primary);stop-opacity:0"/></linearGradient></defs>`;
  for (let g = 0; g <= 4; g++) {
    const gy = y(yMax * g / 4);
    svg += `<line class="vh-grid" x1="${L}" x2="${W - Rp}" y1="${gy.toFixed(1)}" y2="${gy.toFixed(1)}"/>`;
    svg += `<text class="vh-axis" x="${L - 6}" y="${(gy + 3).toFixed(1)}" text-anchor="end">${escHtml(yLabels[g])}</text>`;
  }
  for (let k = 0; k <= 4; k++) {
    const tt = tMin + (tMax - tMin) * k / 4;
    const anchor = k === 0 ? 'start' : (k === 4 ? 'end' : 'middle');
    svg += `<text class="vh-axis" x="${x(tt).toFixed(1)}" y="${H - 8}" text-anchor="${anchor}">${escHtml(vhFmtTime(tt, range))}</text>`;
  }
  if (quota > 100) svg += `<line x1="${L}" x2="${W - Rp}" y1="${y(quota).toFixed(1)}" y2="${y(quota).toFixed(1)}" style="stroke:var(--primary);opacity:.45" stroke-dasharray="3 5" vector-effect="non-scaling-stroke"><title>CPU 配额 ${quota}%</title></line>`;
  lines.forEach(ln => {
    const path = ln.pts.map((p, j) => `${j ? 'L' : 'M'}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join(' ');
    const last = ln.pts[ln.pts.length - 1];
    if (!ln.dash) {
      const base = y(0).toFixed(1);
      svg += `<path d="${path} L${x(last.t).toFixed(1)},${base} L${x(ln.pts[0].t).toFixed(1)},${base} Z" fill="url(#vhGrad)" stroke="none"/>`;
    }
    svg += `<path d="${path}" fill="none" style="stroke:${ln.color}" stroke-width="${ln.dash ? 1.4 : 2}" stroke-linejoin="round" stroke-linecap="round"${ln.dash ? ' stroke-dasharray="4 4"' : ''} vector-effect="non-scaling-stroke"/>`;
    svg += `<circle cx="${x(last.t).toFixed(1)}" cy="${y(last.v).toFixed(1)}" r="3" style="fill:${ln.color}"><title>${escHtml(ln.label)} · ${escHtml(vhFmtVal(last.v, metric))}</title></circle>`;
  });
  chart.innerHTML = svg + '</svg>';
  const metricNote = metric === 'net' ? '（Rx + Tx 总吞吐）' : (metric === 'req' ? '（实线成功 / 虚线异常）' : '');
  if (legend) legend.innerHTML = lines.map(ln =>
    `<span class="vh-leg"><i style="background:${ln.color};${ln.dash ? 'opacity:.7;' : ''}"></i>${escHtml(ln.label)}</span>`).join('') +
    (metricNote ? `<span class="muted" style="font-size:0.72rem;">${metricNote}</span>` : '');
  if (!summary) return;
  const vals = validPts.map(p => p.v);
  const total = vals.reduce((a, b) => a + b, 0);
  const liveVal = live && (metric === 'cpu' || metric === 'mem') ? vhValue(live, metric) : null;
  const cur = liveVal ?? vals[vals.length - 1];
  /* 末尾采样缺失且无实时值时，所示为更早的读数，不得标为当前 */
  const isNow = liveVal !== null || (live && pts[pts.length - 1].v !== null);
  /* 采样点为聚合桶均值，CPU 峰值须取后端桶内真实峰值 */
  const peak = Math.max(...validPts.map(p => metric === 'cpu' ? Math.max(p.v, p.peak ?? p.v) : p.v));
  const errSum = errPts.length ? errPts.reduce((a, p) => a + p.err, 0) : null;
  const extra = metric === 'req'
    ? `<span>累计成功 <b class="tnum">${Math.round(total)}</b></span><span>累计异常 <b class="tnum" style="color:${errSum ? 'var(--err)' : 'inherit'};">${vhFmtVal(errSum, 'req')}</b></span>`
    : '';
  summary.innerHTML = `<div class="vh-sum"><span class="vh-leg"><i style="background:var(--primary);"></i><b>${escHtml(label)}</b></span>
      <span>${isNow ? '当前' : '末次采样'} <b class="tnum">${escHtml(vhFmtVal(cur, metric))}</b></span>
      <span>峰值 <b class="tnum">${escHtml(vhFmtVal(peak, metric))}</b></span>
      <span>均值 <b class="tnum">${escHtml(vhFmtVal(total / vals.length, metric))}</b></span>${extra}</div>`;
}

/* 主机运行信息条：只列四项指标未覆盖的内容，不重复占用数值与核心数 */
function renderHostMeta(d) {
  const box = document.getElementById('vpsHostMeta');
  if (!box) return;
  const v = (d && d.vps) || {};
  const host = v.hostname ? chainSafeName(v.hostname, '地址已脱敏') : '--';
  const load = [v.load_avg, v.loadavg].find(Array.isArray);
  const cpuNote = !Object.keys(v).length ? '--'
    : (v.is_container_quota ? '容器配额' : '整机核心') + (load && load.length ? ' · 均载 ' + load.slice(0, 3).map(x => { const n = vmOptNum(x); return n === null ? '--' : n.toFixed(2); }).join(' / ') : '');
  const units = chainUnits(d);
  const count = st => units.filter(u => u.proc === st).length;
  const active = [`${count('ok')} 项正常`, count('warn') && `${count('warn')} 项告警`, count('err') && `${count('err')} 项异常`, count('unknown') && `${count('unknown')} 项未上报`].filter(Boolean).join(' · ');
  const facts = [['主机名', host], ['网关运行', fmtUptimeSec(v.gateway_uptime_sec)], ['CPU 口径', cpuNote], ['服务概况', active]];
  box.innerHTML = `<div class="hm-facts">${facts.map(([k, val]) =>
    `<div class="hm-fact"><span class="k">${k}</span><span class="v tnum">${escHtml(val)}</span></div>`).join('')}</div>
    <div class="hm-svcs" role="list" aria-label="进程健康">${units.map(u =>
      `<span class="topo-cap ${u.proc}" role="listitem">${escHtml(u.label)} ${escHtml(u.procTxt)}</span>`).join('')}</div>`;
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
    const v = d.vps || {};
    VPS_LIVE.nodeId = chainNodeId(d);
    VPS_LIVE.vps = Object.keys(v).length ? v : null;
    renderPeerCluster(d);
    /* 静默轮询不顶替仍有效的在途历史请求，但已有历史数据时须立即按最新指标刷新汇总 */
    const histPending = VPS_HIST.pending > 0 && VPS_HIST.pending === VPS_HIST.seq;
    if (VPS_HIST.data) renderVpsHistory();
    if (!silent || (!histPending && (!VPS_HIST.loadedAt || Date.now() - VPS_HIST.loadedAt > 60000))) loadVpsHistory();
    const kpis = document.getElementById('vpsKpis');
    if (kpis) kpis.innerHTML = `
      <div class="kpi surface"><div class="lbl">CPU 负载</div><div class="val">${vmOptText(v.cpu_percent, '%')}</div><div class="kpi-sub">${v.is_container_quota ? `配额 ${vmOptText(v.cpu_quota_percent, '%')} (${vmOptText(v.cpu_cores, ' 核')})` : vmOptText(v.cpu_cores, ' 核心')}</div></div>
      <div class="kpi surface"><div class="lbl">内存占用</div><div class="val">${vmOptText(v.mem_used_mb, ' MB')}</div><div class="kpi-sub">总计 ${vmOptText(v.mem_total_mb, ' MB')}</div></div>
      <div class="kpi surface"><div class="lbl">磁盘占用</div><div class="val">${vmOptText(v.disk_used_gb, ' GB')}</div><div class="kpi-sub">总计 ${vmOptText(v.disk_total_gb, ' GB')}</div></div>
      <div class="kpi surface"><div class="lbl">实时网速 (↓ / ↑)</div><div class="val">${vmOptText(v.net_rx_kbps)} / ${vmOptText(v.net_tx_kbps)}</div><div class="kpi-sub">KB/s</div></div>
    `;
    renderHostMeta(d);
  } catch (e) { if (!silent && seq === MON_POLL_SEQ) toast(e.message); }
  finally { if (MON_ACTIVE_SEQ === seq) MON_ACTIVE_SEQ = 0; }
}

/* ---------- VPS 监控页事件委托 ---------- */
/* 静态分段按钮：只认显式白名单动作，载荷取自 data-vh-range / data-vh-metric */
document.addEventListener('click', e => {
  const btn = e.target && e.target.closest ? e.target.closest('[data-mon-action]') : null;
  if (!btn || btn.disabled) return;
  switch (btn.dataset.monAction) {
    case 'hist-range': setVpsHistRange(btn.dataset.vhRange); break;
    case 'hist-metric': setVpsHistMetric(btn.dataset.vhMetric); break;
  }
});
