from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import Response

from .facade import gw

__all__ = (
    '_lottery_background_loop', '_peer_files_changed', '_startup', '_shutdown',
    'quota_model_defaults_get', 'quota_model_defaults_set', 'quota_keys', 'quota_get',
    'quota_set_default', 'quota_set_model', 'quota_reset', 'QUOTA_HTML', 'quota_page',
    'LOGS_HTML', 'logs_page', 'logs_api', 'native_admin_page', 'legacy_admin_page',
    'gateway_liveness', 'health', '_collect_local_ips', 'gateway_access_info',
    'gateway_upstream_status', 'debug_host', 'cache_list', 'cache_one', 'cache_arm',
    'cache_disarm', 'cache_clear', 'api_token_list', 'api_token_create', 'api_token_toggle',
    'api_token_toggle_search', 'api_token_delete', 'my_quota_page', 'my_quota_api',
    'upstream_root_redirect', 'upstream_root_proxy', 'upstream_subpath_proxy',
    'upstream_vite_assets_fallback', 'zy_admin_ssh_sso',
)


async def _lottery_background_loop() -> None:
    """Background ticker ensuring closed lottery windows, midnight PT waste audits, and FlClash profile auto-updates run on schedule."""
    try:
        from gateway.zy import mihomo_mgr
    except ModuleNotFoundError:
        from zy import mihomo_mgr

    tick_n = 0
    sampled_minute = int(gw().time.time() // 60)
    while True:
        minute = int(gw().time.time() // 60)
        if tick_n == 0 or minute != sampled_minute:
            store = gw().zy_db.get_store()
            if tick_n:
                with gw().contextlib.suppress(Exception):
                    await gw().asyncio.to_thread(gw().vps_monitor.local_telemetry, store, sample=True, force=True)
                    sampled_minute = minute
            if gw()._client is not None:
                with gw().contextlib.suppress(Exception):
                    store.peer.local_services = await gw().vps_monitor.check_services_health(
                        gw()._client, upstream_url=gw().UPSTREAM, mihomo_api_url=mihomo_mgr.mihomo_controller_url())
        await gw().asyncio.sleep(5.0)
        tick_n += 1
        try:
            await gw().zy_db.get_store().peer.tick()
        except Exception:
            pass
        if tick_n % 6 == 0 and gw()._client is not None:
            try:
                await mihomo_mgr.maybe_run_sticky_failover(gw()._client, gw().zy_db.get_store())
            except Exception:
                pass
        if tick_n % 12 == 0 and gw()._client is not None:
            try:
                await mihomo_mgr.maybe_auto_refresh_due_profiles(gw()._client)
            except Exception:
                pass


async def _peer_files_changed(changed: set[str]) -> None:
    if gw()._client is None:
        return
    if any(name.startswith("aistudio/") for name in changed):
        with gw().contextlib.suppress(gw().httpx.HTTPError, ValueError):
            headers = {"Authorization": f"Bearer {gw()._upstream_admin_token()}"}
            await gw()._client.post(f"{gw().UPSTREAM}/api/accounts/reload", headers=headers, timeout=5)
    if any(name.startswith("mihomo/") for name in changed):
        from gateway.zy import mihomo_mgr
        active = mihomo_mgr.list_profiles().get("active_profile_id")
        if active and (f"mihomo/profiles/{active}.yaml" in changed or "mihomo/profiles/profiles.json" in changed):
            with gw().contextlib.suppress(gw().httpx.HTTPError, ValueError, OSError):
                await mihomo_mgr.activate_profile(gw()._client, active)


async def _startup() -> None:
    gw()._client = gw().httpx.AsyncClient(
        timeout=gw().httpx.Timeout(connect=15.0, read=None, write=120.0, pool=15.0),
        limits=gw().httpx.Limits(max_connections=300, max_keepalive_connections=80),
        follow_redirects=False,
    )
    loaded = gw().cache_store.load()
    print("[gateway] cache loaded: %d entries" % loaded, flush=True)
    lloaded = gw().log_store.load()
    print("[gateway] logs loaded: %d entries" % lloaded, flush=True)
    qloaded = gw().quota_store.load()
    print("[gateway] quota loaded: %d keys" % qloaded, flush=True)
    tloaded = gw().token_store.load()
    print("[gateway] tokens loaded: %d keys" % tloaded, flush=True)
    store = gw().zy_db.get_store()
    gw().app.state.peer = store.peer
    await gw().asyncio.to_thread(gw().vps_monitor.local_telemetry, store, sample=True)
    if store.peer.enabled:
        store.peer.on_files = gw()._peer_files_changed
        store.peer.start()
    store.tick_lottery_and_audits()
    gw()._lottery_ticker_task = gw().asyncio.create_task(gw()._lottery_background_loop())
    print("[gateway] zy SQLite store & 4-window lottery ticker initialized", flush=True)
    topped = gw()._ensure_admin_unlimited_quota()
    if topped:
        print("[gateway] admin quota topped up: %d user(s)" % topped, flush=True)
    if not (gw().os.getenv("GATEWAY_ADMIN_PASSWORD") or "").strip():
        gw()._admin_password()
    gw()._admin_portal_token()


async def _shutdown() -> None:
    if gw()._lottery_ticker_task is not None:
        gw()._lottery_ticker_task.cancel()
        if gw()._lottery_ticker_task.get_loop() is gw().asyncio.get_running_loop():
            await gw().asyncio.gather(gw()._lottery_ticker_task, return_exceptions=True)
        gw()._lottery_ticker_task = None
    if getattr(gw().app.state, "peer", None) is not None:
        await gw().app.state.peer.stop()
        gw().app.state.peer = None
    # 停机前强制落盘，别把最近 1 秒的日志丢了
    gw().log_store.save(force=True)
    gw()._stop_quick_tunnels()
    if gw()._client is not None:
        await gw()._client.aclose()


async def quota_model_defaults_get(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    cfg = gw().quota_store.get_model_defaults()
    rows = []
    for m in await gw()._fetch_known_models():
        custom = cfg["model_defaults"].get(m)
        rows.append(
            {
                "model": m,
                "custom": custom,
                "effective": (custom if custom is not None else cfg["fallback_default"]),
            }
        )
    return gw().JSONResponse(
        {
            "success": True,
            "rows": rows,
            "fallback_default": cfg["fallback_default"],
        }
    )


async def quota_model_defaults_set(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        return gw().JSONResponse({"success": False, "message": "请求格式错误"}, status_code=400)

    # 设置兜底默认值
    if "fallback_default" in body:
        try:
            n = int(body["fallback_default"])
        except Exception:
            return gw().JSONResponse({"success": False, "message": "必须是整数"}, status_code=400)
        gw().quota_store.set_fallback_default(n)

    model = str(body.get("model") or "").strip()
    if model:
        raw = body.get("n", None)
        if raw is None or str(raw).strip() == "":
            gw().quota_store.set_model_default(model, None)
        else:
            try:
                n = int(raw)
            except Exception:
                return gw().JSONResponse({"success": False, "message": "必须是整数"}, status_code=400)
            gw().quota_store.set_model_default(model, n)

    cfg = gw().quota_store.get_model_defaults()
    rows = []
    for m in await gw()._fetch_known_models():
        custom = cfg["model_defaults"].get(m)
        rows.append(
            {
                "model": m,
                "custom": custom,
                "effective": (custom if custom is not None else cfg["fallback_default"]),
            }
        )
    return gw().JSONResponse(
        {"success": True, "rows": rows, "fallback_default": cfg["fallback_default"]}
    )


async def quota_keys(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    keys = gw().quota_store.list_all_keys()
    idx, db_ok = gw()._load_token_index()
    if db_ok:
        keys = [k for k in keys if k["key_id"] in idx]
    for k in keys:
        info = idx.get(k["key_id"]) or {}
        k["name"] = info.get("name") or ""
        k["key"] = info.get("key") or ""
    # 把 New API 里有、但还没被调用过的密钥也补进来，方便提前设配额
    seen = {k["key_id"] for k in keys}
    for kid, info in idx.items():
        if kid in seen:
            continue
        keys.append(
            {
                "key_id": kid,
                "name": info.get("name") or "",
                "key": info.get("key") or "",
                "preview": gw().quota_store.key_preview(info.get("key") or ""),
                "default": gw().quota_store.default_quota(),
                "custom_models": 0,
                "total_used": 0,
                "updated_at": 0,
            }
        )
    return gw().JSONResponse({"success": True, "keys": keys})


async def quota_get(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    key = (request.query_params.get("key") or "").strip()
    if not key:
        return gw().JSONResponse({"success": False, "message": "缺少 key"}, status_code=400)
    known = await gw()._fetch_known_models()
    data = gw().quota_store.summary(key, known)
    return gw().JSONResponse({"success": True, **data})


async def quota_set_default(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        return gw().JSONResponse({"success": False, "message": "请求格式错误"}, status_code=400)
    key = str(body.get("key") or "").strip()
    if not key:
        return gw().JSONResponse({"success": False, "message": "缺少 key"}, status_code=400)
    try:
        n = int(body.get("n"))
    except Exception:
        return gw().JSONResponse({"success": False, "message": "次数必须是整数"}, status_code=400)
    gw().quota_store.set_default(key, n)
    known = gw()._known_models()
    return gw().JSONResponse({"success": True, **gw().quota_store.summary(key, known)})


async def quota_set_model(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        return gw().JSONResponse({"success": False, "message": "请求格式错误"}, status_code=400)
    key = str(body.get("key") or "").strip()
    model = str(body.get("model") or "").strip()
    if not key or not model:
        return gw().JSONResponse({"success": False, "message": "缺少 key 或 model"}, status_code=400)

    known = gw()._known_models()
    # n 为空 / null 表示「取消该模型的个性化，回落到默认」
    raw = body.get("n", None)
    if raw is None or str(raw).strip() == "":
        gw().quota_store.remove_model(key, model)
    else:
        try:
            n = int(raw)
        except Exception:
            return gw().JSONResponse({"success": False, "message": "次数必须是整数"}, status_code=400)
        gw().quota_store.set_model(key, model, n)
    return gw().JSONResponse({"success": True, **gw().quota_store.summary(key, known)})


async def quota_reset(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    key = str(body.get("key") or "").strip()
    if not key:
        return gw().JSONResponse({"success": False, "message": "缺少 key"}, status_code=400)
    model = body.get("model")
    gw().quota_store.reset(key, str(model) if model else None)
    known = gw()._known_models()
    return gw().JSONResponse({"success": True, **gw().quota_store.summary(key, known)})


QUOTA_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>模型次数配额</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{min-height:100vh;padding:36px 20px;background:#f5f6f8;
font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;color:#1a1a1a}
.wrap{max-width:860px;margin:0 auto}
h1{font-size:24px;font-weight:600;margin-bottom:6px}
.desc{font-size:13px;color:#6b7280;margin-bottom:24px}
.card{background:#fff;border-radius:14px;padding:22px;margin-bottom:16px;box-shadow:0 2px 12px rgba(0,0,0,.05)}
.label{font-size:13px;color:#6b7280;margin-bottom:8px}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
select,input{height:40px;padding:0 12px;font-size:14px;border:1px solid #dcdfe6;border-radius:9px;outline:none;background:#fff}
select{min-width:260px}
input:focus,select:focus{border-color:#3b82f6}
input[type=number]{width:110px}
button{height:40px;padding:0 16px;font-size:13px;font-weight:500;border:none;border-radius:9px;cursor:pointer}
.b1{background:#3b82f6;color:#fff}.b1:hover{background:#2563eb}
.b2{background:#eef2ff;color:#3b82f6}.b2:hover{background:#e0e7ff}
.b3{background:#f3f4f6;color:#374151}.b3:hover{background:#e5e7eb}
table{width:100%;border-collapse:collapse;margin-top:6px}
th,td{padding:11px 8px;text-align:left;font-size:13px;border-bottom:1px solid #f0f1f3}
th{font-size:12px;color:#6b7280;font-weight:500}
td.mono{font-family:ui-monospace,Menlo,monospace;font-size:12.5px}
.tag{display:inline-block;padding:1px 7px;border-radius:5px;font-size:11px;margin-left:6px}
.tag-c{background:#eef2ff;color:#3b82f6}
.tag-d{background:#f3f4f6;color:#9ca3af}
.bar{height:5px;border-radius:3px;background:#eef0f3;overflow:hidden;margin-top:5px;width:120px}
.bar>i{display:block;height:100%;background:#3b82f6}
.bar.warn>i{background:#f59e0b}
.bar.danger>i{background:#ef4444}
.msg{font-size:13px;min-height:18px;margin-top:10px}
.ok{color:#10b981}.err{color:#ef4444}
.hint{font-size:12px;color:#9ca3af;margin-top:12px;line-height:1.7}
@media (prefers-color-scheme:dark){
body{background:#141414;color:#e5e5e5}
.card{background:#1e1e1e;box-shadow:0 2px 12px rgba(0,0,0,.4)}
select,input{background:#262626;border-color:#3a3a3a;color:#e5e5e5}
th,td{border-bottom-color:#2a2a2a}
.b3{background:#2a2a2a;color:#d1d5db}
.bar{background:#2a2a2a}
.desc,.label,.hint,th{color:#8b8f96}
}
</style>
</head>
<body>
<div class="wrap">
  <a href="/dashboard/overview" style="display:inline-block;margin-bottom:14px;font-size:13px;color:#3b82f6;text-decoration:none">&#8592; 返回控制台</a>
  <h1>模型次数配额</h1>
  <p class="desc">按密钥给每个模型单独设次数；留空表示用「默认次数」。缓存回放不计次。</p>

  <div class="card">
    <div class="label">选择密钥</div>
    <div class="row">
      <select id="keySel"></select>
      <button class="b3" onclick="reloadKeys()">刷新</button>
    </div>
    <div class="row" style="margin-top:14px">
      <span class="label" style="margin:0">默认次数</span>
      <input type="number" id="defInp" placeholder="100">
      <button class="b1" onclick="saveDefault()">保存默认</button>
      <button class="b2" onclick="resetAll()">重置全部已用</button>
    </div>
    <div class="msg" id="msg"></div>
  </div>

  <div class="card">
    <div class="label">模型默认配额（新建密钥自动继承这套）</div>
    <div class="row" style="margin-bottom:14px">
      <span class="label" style="margin:0">兜底默认</span>
      <input type="number" id="fallbackInp" placeholder="100">
      <button class="b1" onclick="saveFallback()">保存兜底</button>
    </div>
    <table>
      <thead><tr><th>模型</th><th>默认配额</th><th>说明</th></tr></thead>
      <tbody id="defaultTbody"><tr><td colspan="3" style="color:#9ca3af">加载中...</td></tr></tbody>
    </table>
    <div class="hint">
      这里设的是<b>所有密钥共享</b>的模型默认值。留空 = 跟随「兜底默认」。<br>
      单个密钥还能在下面的表格里再单独覆盖，覆盖优先于这里。
    </div>
  </div>

  <div class="card">
    <div class="label">各模型配额</div>
    <table>
      <thead><tr><th>模型</th><th>上限</th><th>已用</th><th>剩余</th><th></th></tr></thead>
      <tbody id="tbody"><tr><td colspan="5" style="color:#9ca3af">加载中...</td></tr></tbody>
    </table>
    <div class="hint">
      「上限」留空 = 跟随默认次数。填 -1 = 该模型不限次数。<br>
      改完立即生效，无需重启。点「重置」只清该模型的已用计数。
    </div>
  </div>
</div>
<script>
var curKey = '';
function msg(t, ok){
  var m=document.getElementById('msg');
  m.textContent=t; m.className='msg '+(ok===false?'err':'ok');
}
async function api(path, opt){
  var r = await fetch(path, opt);
  return await r.json();
}
async function reloadKeys(){
  var j = await api('/__gateway/quota/keys');
  var sel = document.getElementById('keySel');
  var keys = (j.keys||[]);
  if(!keys.length){
    sel.innerHTML = '<option value="">（还没有任何密钥被使用过）</option>';
    return;
  }
  var html='';
  keys.forEach(function(k){
    var label = (k.name || k.preview || k.key_id) + '  ·  已用 ' + k.total_used;
    html += '<option value="' + (k.key || k.preview || k.key_id) + '">' + label + '</option>';
  });
  sel.innerHTML = html;
  if(!curKey) curKey = keys[0].key || keys[0].preview || keys[0].key_id;
  sel.value = curKey;
  sel.onchange = function(){ curKey = sel.value; loadQuota(); };
  loadQuota();
}
async function loadQuota(){
  if(!curKey){ return; }
  var j = await api('/__gateway/quota?key=' + encodeURIComponent(curKey));
  if(!j.success){ msg(j.message||'读取失败', false); return; }
  document.getElementById('defInp').value = j.default;
  render(j.rows);
}
function render(rows){
  var tb = document.getElementById('tbody');
  if(!rows || !rows.length){
    tb.innerHTML = '<tr><td colspan="5" style="color:#9ca3af">还没有调用记录</td></tr>';
    return;
  }
  var html='';
  rows.forEach(function(r){
    var q = r.quota;
    var unlimited = (q === -1);
    var pct = unlimited ? 0 : (q>0 ? Math.min(100, Math.round(r.used*100/q)) : 100);
    var cls = unlimited ? '' : (pct>=100 ? 'danger' : (pct>=80 ? 'warn' : ''));
    var remainTxt = unlimited ? '不限' : r.remaining;
    var srcLabel = r.source === 'personal' ? '个性化' : (r.source === 'model_default' ? '模型默认' : '兜底');
    var tagCls = r.source === 'personal' ? 'tag-c' : 'tag-d';
    var tag = '<span class="tag ' + tagCls + '">' + srcLabel + '</span>';
    html += '<tr>'
      + '<td class="mono">' + r.model + tag + '</td>'
      + '<td><input type="number" data-model="' + r.model + '" value="' + (r.personal ? q : '') + '" placeholder="' + q + '" style="width:96px"></td>'
      + '<td>' + r.used + '<div class="bar ' + cls + '"><i style="width:' + pct + '%"></i></div></td>'
      + '<td>' + remainTxt + '</td>'
      + '<td><button class="b3" data-reset="' + r.model + '">重置</button></td>'
      + '</tr>';
  });
  tb.innerHTML = html;
  tb.querySelectorAll('input[data-model]').forEach(function(inp){
    inp.onchange = function(){ saveModel(inp.dataset.model, inp.value); };
  });
  tb.querySelectorAll('button[data-reset]').forEach(function(btn){
    btn.onclick = function(){ resetOne(btn.dataset.reset); };
  });
}
async function loadModelDefaults(){
  var j = await api('/__gateway/quota/model-defaults');
  if(!j.success) return;
  document.getElementById('fallbackInp').value = j.fallback_default;
  var tb = document.getElementById('defaultTbody');
  var html = '';
  (j.rows||[]).forEach(function(r){
    var isCustom = (r.custom !== null && r.custom !== undefined);
    html += '<tr>'
      + '<td class="mono">' + r.model + '</td>'
      + '<td><input type="number" data-dm="' + r.model + '" value="' + (isCustom ? r.custom : '') + '" placeholder="' + r.effective + '" style="width:110px"></td>'
      + '<td style="font-size:12px;color:#8b8f96">' + (isCustom ? '自定义' : '跟随兜底 ' + r.effective) + '</td>'
      + '</tr>';
  });
  tb.innerHTML = html || '<tr><td colspan="3" style="color:#9ca3af">无模型</td></tr>';
  tb.querySelectorAll('input[data-dm]').forEach(function(inp){
    inp.onchange = function(){ saveModelDefault(inp.dataset.dm, inp.value); };
  });
}
async function saveModelDefault(model, val){
  var j = await api('/__gateway/quota/model-defaults', {method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({model: model, n: (val===''? null : parseInt(val,10))})});
  if(j.success){ loadModelDefaults(); load(); msg(model + ' 的默认配额已更新'); }
  else { msg(j.message||'保存失败', false); }
}
async function saveFallback(){
  var v = document.getElementById('fallbackInp').value;
  var j = await api('/__gateway/quota/model-defaults', {method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({fallback_default: (v===''?100:parseInt(v,10))})});
  if(j.success){ loadModelDefaults(); load(); msg('兜底默认已更新'); }
  else { msg(j.message||'保存失败', false); }
}
async function saveDefault(){
  var v = document.getElementById('defInp').value;
  var j = await api('/__gateway/quota/default', {method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({key: curKey, n: v===''?100:parseInt(v,10)})});
  if(j.success){ document.getElementById('defInp').value=j.default; render(j.rows); msg('默认次数已保存'); }
  else { msg(j.message||'保存失败', false); }
}
async function saveModel(model, val){
  var j = await api('/__gateway/quota/model', {method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({key: curKey, model: model, n: (val===''? null : parseInt(val,10))})});
  if(j.success){ render(j.rows); msg(val===''? (model+' 已回落到默认') : (model+' 上限已设为 '+val)); }
  else { msg(j.message||'保存失败', false); }
}
async function resetOne(model){
  var j = await api('/__gateway/quota/reset', {method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({key: curKey, model: model})});
  if(j.success){ render(j.rows); msg(model+' 已用已清零'); }
  else { msg(j.message||'重置失败', false); }
}
async function resetAll(){
  var j = await api('/__gateway/quota/reset', {method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({key: curKey})});
  if(j.success){ render(j.rows); msg('全部已用已清零'); }
  else { msg(j.message||'重置失败', false); }
}
loadModelDefaults();
reloadKeys();
</script>
</body>
</html>"""


async def quota_page(request: Request) -> Response:
    if not gw()._is_admin_entry(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    if not gw()._admin_cookie_ok(request):
        return gw().RedirectResponse(url="/login", status_code=302)
    return gw().HTMLResponse(gw().QUOTA_HTML, headers={"Cache-Control": "no-store"})


LOGS_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>调用日志</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{min-height:100vh;padding:36px 20px;background:#f5f6f8;
font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;color:#1a1a1a}
.wrap{max-width:1100px;margin:0 auto}
h1{font-size:24px;font-weight:600;margin-bottom:6px}
.desc{font-size:13px;color:#6b7280;margin-bottom:24px}
.card{background:#fff;border-radius:14px;padding:22px;margin-bottom:16px;box-shadow:0 2px 12px rgba(0,0,0,.05)}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.label{font-size:13px;color:#6b7280}
select,input{height:40px;padding:0 12px;font-size:14px;border:1px solid #dcdfe6;border-radius:9px;outline:none;background:#fff}
select{min-width:240px}
button{height:40px;padding:0 16px;font-size:13px;font-weight:500;border:none;border-radius:9px;cursor:pointer}
.b1{background:#3b82f6;color:#fff}.b1:hover{background:#2563eb}
.b3{background:#f3f4f6;color:#374151}.b3:hover{background:#e5e7eb}
.stats{display:flex;gap:26px;flex-wrap:wrap;margin-top:4px}
.stat b{font-size:20px;font-weight:600;display:block}
.stat span{font-size:12px;color:#6b7280}
.cycle{font-size:13px;font-family:ui-monospace,Menlo,monospace;color:#374151;
padding:6px 12px;border:1px solid #e5e7eb;border-radius:9px;background:#fafafa;white-space:nowrap}
table{width:100%;border-collapse:collapse;margin-top:4px}
th,td{padding:10px 8px;text-align:left;font-size:13px;border-bottom:1px solid #f0f1f3;vertical-align:top}
th{font-size:12px;color:#6b7280;font-weight:500;white-space:nowrap}
td.mono{font-family:ui-monospace,Menlo,monospace;font-size:12px}
td.num{font-family:ui-monospace,Menlo,monospace;font-size:12px;white-space:nowrap;font-variant-numeric:tabular-nums}
.s-ok{color:#10b981;font-weight:500}
.s-err{color:#ef4444;font-weight:500}
.s-warn{color:#f59e0b;font-weight:500}
.tip{cursor:help;border-bottom:1px dotted currentColor}
.tag{display:inline-block;padding:1px 7px;border-radius:5px;font-size:11px}
.t-cache{background:#ecfdf5;color:#10b981}
.t-stream{background:#eff6ff;color:#3b82f6}
.t-plain{background:#f3f4f6;color:#9ca3af}
.t-err{background:#fef2f2;color:#ef4444}
.empty{color:#9ca3af;font-size:13px;padding:20px 0;text-align:center}
.hint{font-size:12px;color:#9ca3af;margin-top:12px;line-height:1.7}
@media (prefers-color-scheme:dark){
body{background:#141414;color:#e5e5e5}
.card{background:#1e1e1e;box-shadow:0 2px 12px rgba(0,0,0,.4)}
select,input{background:#262626;border-color:#3a3a3a;color:#e5e5e5}
th,td{border-bottom-color:#2a2a2a}
.b3{background:#2a2a2a;color:#d1d5db}
.desc,.label,.hint,th,.stat span{color:#8b8f96}
.t-plain{background:#2a2a2a;color:#9ca3af}
.cycle{background:#262626;border-color:#3a3a3a;color:#d1d5db}
td.num{color:#c9ccd1}
}
</style>
</head>
<body>
<div class="wrap">
  <a href="/dashboard/overview" style="display:inline-block;margin-bottom:14px;font-size:13px;color:#3b82f6;text-decoration:none">&#8592; 返回控制台</a>
  <h1>调用日志</h1>
  <p class="desc">按密钥查看每一次调用。缓存回放不消耗次数，会标成「缓存」。</p>

  <div class="card">
    <div class="row">
      <span class="label">密钥</span>
      <select id="keySel"><option value="">全部</option></select>
      <span class="label">模型</span>
      <select id="modelSel"><option value="">全部</option></select>
      <button class="b1" onclick="load()">刷新</button>
      <button class="b3" onclick="toggleErr()" id="errBtn">只看失败</button>
    </div>
    <div class="row" style="margin-top:12px">
      <span class="label">周期</span>
      <span id="cycleLabel" class="cycle">-</span>
      <button class="b3" onclick="shiftCycle(-1)">上一周期</button>
      <button class="b1" onclick="shiftCycle(0)">当前周期</button>
      <button class="b3" onclick="shiftCycle(1)">下一周期</button>
      <button class="b3" onclick="showAll()" id="allBtn">全部记录</button>
    </div>
    <div class="stats" id="stats" style="margin-top:18px"></div>
  </div>

  <div class="card">
    <table>
      <thead><tr>
        <th>时间</th><th>密钥</th><th>模型</th><th>状态</th><th>耗时</th><th>类型</th><th>输入</th><th>输出</th><th>总Token</th><th>说明</th>
      </tr></thead>
      <tbody id="tbody"><tr><td colspan="10" class="empty">加载中...</td></tr></tbody>
    </table>
    <div class="hint">统计与列表默认按「每天 16:00 换日」的周期口径，可切上一/下一周期或看全部。<br>最多显示最近 300 条；持久保留最近 7 个 16:00 周期，网关重启不丢。<b>鼠标悬停状态码</b>可看具体错误内容，悬停 Token 数可看入/出/总明细。<br>Token 列为「-」表示上游这次没返回 usage，或这是一次缓存回放（不消耗新 Token）。499 = 下游客户端主动断开（客户端超时或用户停止），不算服务端故障。New API 自带的「通用日志」看不到缓存回放和配额拒绝，这里才有。</div>
  </div>
</div>
<script>
var onlyErr = false, keys = [];
var cycleMode = 'cycle', cycleOffset = 0, cycleStart = 0, cycleEnd = 0;
function pad2(n){ return n < 10 ? '0' + n : '' + n; }
// 16:00 分界：当前时间 < 16:00 时，本周期从昨天 16:00 开始
function cycleAnchor(offset){
  var now = new Date();
  var d = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 16, 0, 0, 0);
  if(now.getTime() < d.getTime()){ d.setDate(d.getDate() - 1); }
  d.setDate(d.getDate() + (offset || 0));
  return d;
}
function syncCycle(){
  var all = document.getElementById('allBtn');
  if(cycleMode !== 'cycle'){
    document.getElementById('cycleLabel').textContent = '全部记录（不限时间）';
    all.className = 'b1';
    return;
  }
  var s = cycleAnchor(cycleOffset);
  var e = new Date(s.getTime());
  e.setDate(e.getDate() + 1);
  cycleStart = Math.floor(s.getTime() / 1000);
  cycleEnd = Math.floor(e.getTime() / 1000);
  document.getElementById('cycleLabel').textContent =
    pad2(s.getMonth() + 1) + '-' + pad2(s.getDate()) + ' 16:00 ~ '
    + pad2(e.getMonth() + 1) + '-' + pad2(e.getDate()) + ' 16:00';
  all.className = 'b3';
}
function shiftCycle(n){
  cycleMode = 'cycle';
  cycleOffset = (n === 0) ? 0 : cycleOffset + n;
  syncCycle();
  load();
}
function showAll(){
  cycleMode = 'all';
  syncCycle();
  load();
}
function fmtTime(ts){
  var d = new Date(ts * 1000);
  var p = function(n){ return n<10?'0'+n:n; };
  return d.getFullYear()+'-'+p(d.getMonth()+1)+'-'+p(d.getDate())+' '
    + p(d.getHours())+':'+p(d.getMinutes())+':'+p(d.getSeconds());
}
function fmtMs(ms){
  if(ms >= 1000) return (ms/1000).toFixed(1)+'s';
  return Math.round(ms)+'ms';
}
function fmtNum(n){
  return Number(n || 0).toLocaleString();
}
function tokCell(v, tip){
  var title = tip ? ' title="' + esc(tip) + '"' : '';
  if(v === null || v === undefined) return '<td class="mono num"' + title + '>-</td>';
  return '<td class="mono num"' + title + '>' + Number(v).toLocaleString() + '</td>';
}
function tokCells(r){
  if(r.is_cache){
    var cacheTip = '缓存命中（未消耗新 Token）';
    return tokCell(null, cacheTip) + tokCell(null, cacheTip) + tokCell(null, cacheTip);
  }
  var p = r.prompt_tokens, c = r.completion_tokens, t = r.total_tokens;
  var miss = function(v){ return v === null || v === undefined; };
  if(miss(p) && miss(c) && miss(t)){
    var noTip = '上游未返回 usage';
    return tokCell(null, noTip) + tokCell(null, noTip) + tokCell(null, noTip);
  }
  var detail = '输入 ' + Number(p || 0).toLocaleString()
    + ' / 输出 ' + Number(c || 0).toLocaleString()
    + ' / 总 ' + Number(t || 0).toLocaleString();
  return tokCell(p, detail) + tokCell(c, detail) + tokCell(t, detail);
}
function esc(s){
  return String(s||'').replace(/[&<>"]/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];
  });
}
async function loadKeys(){
  var r = await fetch('/__gateway/quota/keys');
  var j = await r.json();
  keys = j.keys || [];
  var sel = document.getElementById('keySel');
  var html = '<option value="">全部</option>';
  keys.forEach(function(k){
    html += '<option value="' + k.key_id + '">' + esc(k.name || k.preview || k.key_id) + '</option>';
  });
  sel.innerHTML = html;
}
async function load(){
  var kid = document.getElementById('keySel').value;
  var model = document.getElementById('modelSel').value;
  var q = '/__gateway/logs?limit=300';
  if(cycleMode === 'cycle'){ q += '&start_ts=' + cycleStart + '&end_ts=' + cycleEnd; }
  if(kid) q += '&key_id=' + encodeURIComponent(kid);
  if(model) q += '&model=' + encodeURIComponent(model);
  if(onlyErr) q += '&only_error=1';

  var r = await fetch(q);
  var j = await r.json();
  renderStats(j.stats || {});
  renderRows(j.logs || []);
  if(!model && j.models){ renderModels(j.models); }
}
function renderStats(s){
  document.getElementById('stats').innerHTML =
    '<div class="stat"><b>' + (s.total||0) + '</b><span>总请求</span></div>' +
    '<div class="stat"><b style="color:#10b981">' + (s.ok||0) + '</b><span>成功</span></div>' +
    '<div class="stat"><b style="color:#ef4444">' + (s.error||0) + '</b><span>失败</span></div>' +
    '<div class="stat"><b style="color:#3b82f6">' + (s.cache_hits||0) + '</b><span>缓存回放</span></div>' +
    '<div class="stat"><b>' + fmtNum(s.prompt_tokens) + '</b><span>输入 Token</span></div>' +
    '<div class="stat"><b>' + fmtNum(s.completion_tokens) + '</b><span>输出 Token</span></div>' +
    '<div class="stat"><b>' + fmtNum(s.total_tokens) + '</b><span>总 Token</span></div>';
}
function renderModels(models){
  var sel = document.getElementById('modelSel');
  var cur = sel.value;
  var html = '<option value="">全部</option>';
  models.forEach(function(m){ html += '<option value="' + esc(m) + '">' + esc(m) + '</option>'; });
  sel.innerHTML = html;
  sel.value = cur;
}
function renderRows(rows){
  var tb = document.getElementById('tbody');
  if(!rows.length){
    tb.innerHTML = '<tr><td colspan="10" class="empty">没有记录</td></tr>';
    return;
  }
  var html = '';
  rows.forEach(function(r){
    var ok = r.status === 200;
    var cls = ok ? 's-ok' : (r.status === 499 ? 's-warn' : 's-err');
    var tip = r.error_message || (ok ? '请求成功' : '无详细信息');
    var typeTag = r.is_cache
      ? '<span class="tag t-cache">缓存</span>'
      : (r.is_stream ? '<span class="tag t-stream">流式</span>' : '<span class="tag t-plain">非流</span>');
    var note = '';
    if(r.error_type){ note += '<span class="tag t-err">' + esc(r.error_type) + '</span> '; }
    if(r.error_message){ note += esc(r.error_message.length > 60 ? r.error_message.slice(0,60)+'…' : r.error_message); }
    if(!note && r.quota_limit !== null && r.quota_limit !== undefined){
      note = '额度 ' + r.quota_used + ' / ' + r.quota_limit;
    }
    html += '<tr>'
      + '<td class="mono">' + fmtTime(r.ts) + '</td>'
      + '<td>' + esc(r.key_name || r.key_id) + '</td>'
      + '<td class="mono">' + esc(r.model) + '</td>'
      + '<td class="' + cls + ' tip" title="' + esc(tip) + '">' + r.status + '</td>'
      + '<td>' + fmtMs(r.duration_ms) + '</td>'
      + '<td>' + typeTag + '</td>'
      + tokCells(r)
      + '<td style="font-size:12px;color:#8b8f96">' + note + '</td>'
      + '</tr>';
  });
  tb.innerHTML = html;
}
function toggleErr(){
  onlyErr = !onlyErr;
  document.getElementById('errBtn').textContent = onlyErr ? '显示全部' : '只看失败';
  load();
}
(async function(){
  syncCycle();
  await loadKeys();
  document.getElementById('keySel').onchange = load;
  document.getElementById('modelSel').onchange = load;
  await load();
  setInterval(load, 5000);
})();
</script>
</body>
</html>"""


async def logs_page(request: Request) -> Response:
    if not gw()._is_admin_entry(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    if not gw()._admin_cookie_ok(request):
        return gw().RedirectResponse(url="/login", status_code=302)
    return gw().HTMLResponse(gw().LOGS_HTML, headers={"Cache-Control": "no-store"})


async def logs_api(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    kid = (request.query_params.get("key_id") or "").strip() or None
    model = (request.query_params.get("model") or "").strip() or None
    only_err = (request.query_params.get("only_error") or "").strip() in ("1", "true", "yes")
    try:
        limit = int(request.query_params.get("limit") or 300)
    except ValueError:
        limit = 300
    limit = max(1, min(limit, 1000))
    start_ts = gw()._opt_ts(request.query_params.get("start_ts"))
    end_ts = gw()._opt_ts(request.query_params.get("end_ts"))
    rows = gw().log_store.query(kid, model, only_err, limit, start_ts, end_ts)

    # 密钥可能已被删除：用全量 token 表把脱敏名补成真实名字（只影响展示）
    names = gw()._all_token_names()
    logs = []
    for row in rows:
        item = dict(row)
        name = str(item.get("key_name") or "").strip()
        if not name or name.startswith("sk-****"):
            real = names.get(str(item.get("key_id") or ""))
            if real:
                item["key_name"] = real
        logs.append(item)

    key_list = [{"key_id": k, "name": v} for k, v in sorted(names.items(), key=lambda kv: kv[1])]
    return gw().JSONResponse(
        {
            "success": True,
            "stats": gw().log_store.stats(kid, model, only_err, start_ts, end_ts),
            "models": gw().log_store.models_of(kid, start_ts, end_ts),
            "keys": key_list,
            "logs": logs,
        }
    )


async def native_admin_page(request: Request) -> Response:
    if not gw()._is_admin_entry(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    if not gw()._admin_cookie_ok(request):
        return gw().RedirectResponse(url="/login", status_code=302)
    try:
        from gateway.zy.admin_zy_ui import ADMIN_ZY_HTML
    except ModuleNotFoundError:
        from zy.admin_zy_ui import ADMIN_ZY_HTML

    return gw().HTMLResponse(ADMIN_ZY_HTML, headers={"Cache-Control": "no-store"})


async def legacy_admin_page(request: Request) -> Response:
    if not gw()._is_admin_entry(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    if not gw()._admin_cookie_ok(request):
        return gw().RedirectResponse(url="/login", status_code=302)
    return gw().HTMLResponse(gw().admin_ui.ADMIN_HTML, headers={"Cache-Control": "no-store"})


async def gateway_liveness() -> dict[str, bool]:
    """轻量存活探针，不含任何敏感配置或统计。"""
    return {"ok": True}


async def health(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    return {
        "ok": True,
        "upstream": gw().UPSTREAM,
        "grace": gw().GRACE,
        "interval": gw().INTERVAL,
        "stats": gw()._stats,
        "cache": gw().cache_store.stats(),
    }


def _collect_local_ips() -> tuple[list[str], list[str]]:
    """Return (tailscale_ips, lan_ips) without blocking network I/O."""
    ts_ips: list[str] = []
    lan_ips: list[str] = []
    seen: set[str] = set()

    def _add(ip_str: str) -> None:
        ip_str = (ip_str or "").strip()
        if not ip_str or ip_str in seen:
            return
        try:
            addr = gw().ipaddress.ip_address(ip_str)
        except ValueError:
            return
        if addr.version != 4 or addr.is_loopback or addr.is_link_local or addr.is_unspecified:
            return
        seen.add(ip_str)
        if addr in gw().ipaddress.ip_network("100.64.0.0/10"):
            ts_ips.append(ip_str)
        else:
            lan_ips.append(ip_str)

    try:
        with gw().socket.socket(gw().socket.AF_INET, gw().socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            _add(s.getsockname()[0])
    except Exception:
        pass

    try:
        for info in gw().socket.getaddrinfo(gw().socket.gethostname(), None, gw().socket.AF_INET):
            _add(str(info[4][0]))
    except Exception:
        pass

    return ts_ips, lan_ips


async def gateway_access_info(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    bind_host = gw().os.getenv("GATEWAY_HOST", "127.0.0.1").strip() or "127.0.0.1"
    ts_ips, lan_ips = gw()._collect_local_ips()
    req_host = request.headers.get("host") or f"127.0.0.1:{gw().GATEWAY_PORT}"
    scheme = "https" if gw()._is_https_request(request) else "http"
    current_admin_url = f"{scheme}://{req_host}/admin"

    admin_urls = [current_admin_url]
    local_url = f"http://127.0.0.1:{gw().GATEWAY_PORT}/admin"
    if local_url not in admin_urls:
        admin_urls.append(local_url)
    for ip in ts_ips:
        u = f"http://{ip}:{gw().GATEWAY_PORT}/admin"
        if u not in admin_urls:
            admin_urls.append(u)
    for ip in lan_ips:
        u = f"http://{ip}:{gw().GATEWAY_PORT}/admin"
        if u not in admin_urls:
            admin_urls.append(u)

    quick_url = gw()._read_quick_url()
    portal_path = f"/portal-{gw()._admin_portal_token()}"
    quick_portal_url = f"{quick_url}{portal_path}" if quick_url else ""
    return {
        "success": True,
        "bind_host": bind_host,
        "port": gw().GATEWAY_PORT,
        "current_admin_url": current_admin_url,
        "admin_urls": admin_urls,
        "tailscale_ips": ts_ips,
        "lan_ips": lan_ips,
        "domain_suffix": gw().DOMAIN_SUFFIX,
        "admin_slug": gw().ADMIN_SLUG,
        "quick_url": quick_url,
        "portal_path": portal_path,
        "quick_portal_url": quick_portal_url,
        "quick_allow_admin": gw().QUICK_ALLOW_ADMIN,
        "upstream": gw().UPSTREAM,
    }


async def gateway_upstream_status(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    assert gw()._client is not None

    base_info: dict[str, Any] = {
        "reachable": False,
        "upstream": gw().UPSTREAM,
        "auth_enabled": None,
        "auth_ok": None,
        "accounts_total": 0,
        "accounts_active": 0,
        "accounts_cooling": 0,
        "accounts_expired": 0,
        "total_requests": 0,
        "error": "",
    }
    adm_tok = gw()._upstream_admin_token()
    hdrs: dict[str, str] = {"X-Relay-Source": "sumo-gateway"}
    if adm_tok:
        hdrs["Authorization"] = f"Bearer {adm_tok}"

    try:
        r_health, r_auth, r_rot, r_stats = await gw().asyncio.gather(
            gw()._client.get(f"{gw().UPSTREAM}/health", headers=hdrs, timeout=3.0),
            gw()._client.get(f"{gw().UPSTREAM}/auth/check", headers=hdrs, timeout=3.0),
            gw()._client.get(f"{gw().UPSTREAM}/rotation", headers=hdrs, timeout=3.0),
            gw()._client.get(f"{gw().UPSTREAM}/stats", headers=hdrs, timeout=3.0),
            return_exceptions=True,
        )
        if isinstance(r_health, Exception) or r_health.status_code >= 500:
            err = str(r_health) if isinstance(r_health, Exception) else f"HTTP {r_health.status_code}"
            base_info["error"] = f"无法连接本地反代 ({gw().UPSTREAM}): {err}"
            return base_info

        base_info["reachable"] = r_health.status_code == 200
        if not isinstance(r_auth, Exception) and r_auth.status_code == 200:
            try:
                base_info["auth_enabled"] = bool(r_auth.json().get("auth_enabled"))
            except Exception:
                pass

        if not isinstance(r_rot, Exception):
            if r_rot.status_code == 200:
                base_info["auth_ok"] = True
                try:
                    accs = r_rot.json().get("accounts") or {}
                    if isinstance(accs, dict):
                        base_info["accounts_total"] = len(accs)
                        for st in accs.values():
                            if not isinstance(st, dict):
                                continue
                            if st.get("session_expired"):
                                base_info["accounts_expired"] += 1
                            elif float(st.get("cooldown_remaining") or 0) > 0:
                                base_info["accounts_cooling"] += 1
                            elif st.get("enabled", True):
                                base_info["accounts_active"] += 1
                except Exception:
                    pass
            elif r_rot.status_code == 401:
                base_info["auth_ok"] = False

        if not isinstance(r_stats, Exception) and r_stats.status_code == 200:
            base_info["auth_ok"] = True
            try:
                totals = (r_stats.json() or {}).get("totals") or {}
                base_info["total_requests"] = int(totals.get("requests") or 0)
            except Exception:
                pass
    except Exception as exc:
        base_info["error"] = str(exc)

    return base_info


async def debug_host(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    host = gw()._host_of(request)
    return {
        "raw_host_header": request.headers.get("host"),
        "parsed_host": host,
        "suffix": gw().DOMAIN_SUFFIX,
        "slug": gw()._slug_of(host),
        "allowed_slug": gw()._allowed_slug(),
        "admin_slug": gw().ADMIN_SLUG,
        "slug_file": str(gw().SLUG_FILE),
        "slug_file_exists": gw().SLUG_FILE.exists(),
        "is_public": gw()._is_public(request),
    }


async def cache_list(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    items = gw().cache_store.list_all()
    names = gw()._token_display_index()
    for it in items:
        kid = str(it.get("key_id") or "")
        info = names.get(kid)
        if info:
            if info.get("name"):
                it["key_name"] = info["name"]
            it["key_deleted"] = bool(info.get("deleted"))
    return {"stats": gw().cache_store.stats(), "items": items}


async def cache_one(request: Request, key: str, model: str) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    item = gw().cache_store.peek(key, model)
    if not item:
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    return item


async def cache_arm(request: Request, key: str, model: str) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    item = gw().cache_store.arm(key, model)
    if not item:
        return gw().JSONResponse({"error": "no cache for this key+model"}, status_code=404)
    return {"armed": True, "model": model, "key_id": item.get("key_id"), "chars": item.get("chars")}


async def cache_disarm(request: Request, key: str, model: str) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    return {"disarmed": gw().cache_store.disarm(key, model)}


async def cache_clear(
    request: Request,
    key: str | None = None,
    key_id: str | None = None,
    model: str | None = None,
) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    if key_id is not None:
        kid_clean = key_id.strip().lower()
        if not gw().re.fullmatch(r"[0-9a-f]{16}", kid_clean):
            return gw().JSONResponse({"error": "invalid key_id"}, status_code=400)
        return {"removed": gw().cache_store.clear(model=model, key_id_val=kid_clean)}
    return {"removed": gw().cache_store.clear(key, model)}


async def api_token_list(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    return {"success": True, "data": {"items": gw().token_store.list_all()}}


async def api_token_create(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    name = str((body or {}).get("name") or "friend").strip()
    item = gw().token_store.create(name)
    gw()._TOKEN_IDX_CACHE["at"] = 0.0
    return {"success": True, "data": item}


async def api_token_toggle(request: Request, token_id: int) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    item = gw().token_store.toggle(token_id)
    if not item:
        return gw().JSONResponse({"success": False, "message": "密钥不存在"}, status_code=404)
    gw()._TOKEN_IDX_CACHE["at"] = 0.0
    return {"success": True, "data": item}


async def api_token_toggle_search(request: Request, token_id: int) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    item = gw().token_store.toggle_web_search(token_id)
    if not item:
        return gw().JSONResponse({"success": False, "message": "密钥不存在"}, status_code=404)
    return {"success": True, "data": item}


async def api_token_delete(request: Request, token_id: int) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    ok = gw().token_store.delete(token_id)
    gw()._TOKEN_IDX_CACHE["at"] = 0.0
    if not ok:
        return gw().JSONResponse({"success": False, "message": "密钥不存在"}, status_code=404)
    return {"success": True}


async def my_quota_page(request: Request) -> Response:
    host = gw()._host_of(request)
    slug = gw()._slug_of(host)
    if slug and slug != gw().ADMIN_SLUG:
        allowed = gw()._allowed_slug()
        if allowed and slug != allowed:
            return gw()._slug_reject("该地址已失效，请向管理员获取最新地址。")
    reject = gw()._quick_guard(host, "GET", "my", request)
    if reject is not None:
        return reject
    return gw().HTMLResponse(gw().MY_QUOTA_HTML, headers={"Cache-Control": "no-store"})


async def my_quota_api(request: Request) -> Response:
    host = gw()._host_of(request)
    slug = gw()._slug_of(host)
    if slug and slug != gw().ADMIN_SLUG:
        allowed = gw()._allowed_slug()
        if allowed and slug != allowed:
            return gw()._slug_reject("该地址已失效，请向管理员获取最新地址。")
    reject = gw()._quick_guard(host, "POST", "__gateway/my-quota", request)
    if reject is not None:
        return reject
    try:
        body = await request.json()
    except Exception:
        body = {}
    key = str((body or {}).get("key") or gw()._api_key(request) or "").strip()
    tok = gw().token_store.verify(key)
    if not tok:
        return gw().JSONResponse({"success": False, "message": "密钥无效或已被禁用"}, status_code=401)
    known = await gw()._fetch_known_models()
    summary = gw().quota_store.summary(key, known)
    for m in summary.get("models") or []:
        m["cooldown_remaining"] = 0  # No gateway-wide model cooldown.
    kid = gw().quota_store.key_id(key)
    st = gw().log_store.stats(kid)
    return gw().JSONResponse(
        {
            "success": True,
            "name": tok.get("name") or "",
            "allow_web_search": bool(tok.get("allow_web_search", True)),
            "stats": st,
            **summary,
        }
    )


async def upstream_root_redirect(request: Request) -> Response:
    if not gw()._is_admin_entry(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    if not gw()._admin_cookie_ok(request):
        return gw().RedirectResponse(url="/login", status_code=302)
    qs = f"?{request.url.query}" if request.url.query else ""
    return gw().RedirectResponse(url=f"/upstream/{qs}", status_code=302)


async def upstream_root_proxy(request: Request) -> Response:
    return await gw()._handle_upstream_console(request, "")


async def upstream_subpath_proxy(request: Request, subpath: str) -> Response:
    return await gw()._handle_upstream_console(request, subpath)


async def upstream_vite_assets_fallback(request: Request, subpath: str) -> Response:
    """Fallback proxy for Vite dynamic chunk/CSS imports emitted with root `/assets/*` base."""
    return await gw()._handle_upstream_console(request, f"assets/{subpath}")


async def zy_admin_ssh_sso(request: Request, t: str = "") -> Response:
    """Single-use short-lived SSH-minted ticket -> issues gw_admin cookie & redirects to /admin."""
    direct_admin = gw()._is_admin_entry(request, check_cookie=False)
    if not direct_admin and not gw().GATEWAY_ADMIN_HOST and not gw()._is_portal_login_allowed(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)

    def _fail() -> Response:
        if direct_admin:
            return gw().RedirectResponse(url="/login", status_code=302)
        return gw().JSONResponse({"error": "not found"}, status_code=404)

    ticket = (t or "").strip()
    if len(ticket) < 24:
        return _fail()
    t_path = gw().zy_db.default_db_path().parent / ".ssh_sso_ticket.json"
    try:
        if not t_path.is_file():
            return _fail()
        saved = gw().json.loads(t_path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            t_path.unlink(missing_ok=True)
            return _fail()
        if float(saved.get("exp") or 0) < gw().time.time():
            t_path.unlink(missing_ok=True)
            return _fail()
        if not gw().hmac.compare_digest(ticket.encode(), str(saved.get("ticket") or "").encode()):
            return _fail()
        if gw().GATEWAY_ADMIN_HOST and not direct_admin:
            # Redeem only on the dedicated host so no admin cookie lands on the community domain.
            return gw().RedirectResponse(f"https://{gw().GATEWAY_ADMIN_HOST}/__zy/admin/ssh-sso?" + gw().urlencode({"t": ticket}),
                                    302, headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
        try:
            gw().os.remove(t_path)
        except FileNotFoundError:
            return _fail()
    except Exception:
        with gw().contextlib.suppress(Exception):
            t_path.unlink(missing_ok=True)
        return _fail()
    resp = gw().RedirectResponse(url="/admin", status_code=302)
    gw()._issue_admin_cookie(resp, secure=gw()._is_https_request(request), mfa=True)
    return resp
