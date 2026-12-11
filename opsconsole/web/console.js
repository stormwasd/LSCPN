import { icon } from "./icons.js";
import { attachChart } from "./chart.js";
import { enhanceSelects, mountModelPicker } from "./ui-select.js";
import { adminPages, badgeFor, button, centerLabels, channels, chipLabels, clock, date, deviceLabels, e, metrics, pageContent, pages, reportDownload, reportReasons, roleLabels, selectOption, serverCell, serverRows, table } from "./views.js";

const $ = id => document.getElementById(id);
const dialog = $("dialog");
dialog.addEventListener("close",()=>{
  if (!dialog.open) dialog.replaceChildren();
});
const state = {
  data:null, aiModels:null, pickerModels:null, agentModelId:null, users:null, topology:null,
  topoCenter:"tangxia", topoZone:"", topoBiz:"",
  dispatchForm:{business:"",source_center:"",strategy:"balanced",shift_pct:25},
  dispatchRecs:null, agentResult:null, agentLoading:false, agentQuestion:"",
  demo:false, page:"overview", filter:{status:"",term:"",center:"",device:""},
  trendServer:"", hours:24, stale:false,
};
let chartDispose, toastCount=0, refreshing=false, chartTicket=0;
const headers = {"Content-Type":"application/json","X-Ops-Action":"1"};
const isAdmin = () => state.data?.user?.role === "admin";

async function request(url,{method="GET",body,sessionCheck=true,timeout=12000,simulate=false}={}) {
  const requestHeaders=simulate ? {...headers,"X-Ops-Simulation":"1"} : headers;
  const opts={method,headers:method==="GET" ? undefined : requestHeaders,
    body:body === undefined ? undefined : JSON.stringify(body)};
  let response;
  for (let attempt=0; attempt < (method==="GET" ? 2 : 1); attempt++) {
    try {
      response = await fetch(`/api${url}`,{...opts,signal:AbortSignal.timeout(timeout)});
      break;
    } catch (err) {
      if (attempt === 0 && method === "GET" && err?.name !== "TimeoutError") {
        await new Promise(resolve => setTimeout(resolve, 350));
        continue;
      }
      throw new Error(err?.name === "TimeoutError" ? "请求超时，请稍后重试。" : "无法连接控制台服务，请确认服务正在运行或刷新重试。");
    }
  }
  const data = await response.json();
  if (!response.ok) {
    if (response.status===401 && sessionCheck) loginScreen("会话已过期，请重新登录。");
    const detail = data.detail;
    const error = new Error(typeof detail==="string" ? detail : detail?.message || "请检查输入内容。");
    error.detail=detail;
    throw error;
  }
  return data;
}

function toast(text,error=false) {
  if (toastCount>=3) return;
  toastCount++;
  const item = document.createElement("p");
  item.textContent = text;
  if (error) item.className="error";
  $("toast").append(item);
  setTimeout(()=>{item.remove();toastCount--;},4200);
}

function screen() {
  $("boot").hidden=true;
  $("app").hidden=false;
  state.page = getPage();
  render();
  void loadPageData(state.page, true);
}
function getPage() {
  const route = location.hash.slice(1);
  if (!Object.hasOwn(pages,route)) return "overview";
  if (adminPages.has(route) && !isAdmin()) return "overview";
  return route;
}
function navigation(data) {
  const groups = [
    ["态势感知",["overview","topology","servers","reports","alerts"]],
    ["智能调度",["dispatch","agent","clusters","audit"]],
  ];
  if (isAdmin()) groups.push(["系统设置",["settings","ai","users"]]);
  const user = data.user || { display_name: "运维管理员", username: "admin", role: "admin", builtin: true };
  const initial = (user.display_name || user.username || "运").slice(0, 1).toUpperCase();
  const roleLabel = roleLabels[user.role] || user.role;
  $("nav").innerHTML=groups.map(([label,keys])=>`<div class="nav-group"><div class="nav-label">${label}</div>
    ${keys.map(key=>`<a href="#${key}" class="nav-item ${key===state.page ? "active":""}" aria-label="${pages[key][0]}" ${key === state.page ? 'aria-current="page"' : ""}>
      ${icon(pages[key][2],17)}<span>${pages[key][0]}</span>${key==="alerts" && data.alert_counts.unacknowledged
      ? `<span class="counter">${data.alert_counts.unacknowledged}</span>`:""}</a>`).join("")}</div>`).join("");
  $("crumb").innerHTML=`<span>工作台</span>${icon("chevron",13)}<strong>${pages[state.page][0]}</strong>`;
  $("toolbar").innerHTML=`<span class="live-marker ${state.stale ? "error" : data.demo ? "sample" : ""}"><i></i>
    ${state.stale ? "刷新失败" : data.demo ? "样例数据" : "实时监控"}</span><span class="separator"></span>
    <a class="icon-button" href="#alerts" aria-label="告警中心">${icon("bell",18)}${data.alert_counts.unacknowledged ? '<i class="notice"></i>' : ""}</a>
    <span class="separator"></span><div class="profile"><span class="avatar" aria-hidden="true">${e(initial)}</span>
    <span>${e(user.display_name || user.username)}</span>
    <span class="profile-role ${user.role === "admin" ? "" : "operator"}">${e(roleLabel)}</span></div>
    ${!data.demo && !user.builtin ? `<button class="icon-button" type="button" aria-label="修改密码" title="修改密码" data-do="change-password">${icon("key",16)}</button>` : ""}
    ${data.demo ? "" : `<button class="icon-button" type="button" aria-label="退出登录" title="退出登录" data-do="logout">${icon("exit",17)}</button>`}`;
  $("side-footer").innerHTML=`<div class="side-status"><i class="side-dot ${state.stale ? "down" : ""}"></i><div>
    <strong>${state.stale ? "控制台连接异常" : "控制台已连接"}</strong><small>最近刷新 ${clock(data.time)}</small></div></div>`;
  document.querySelector(".menu-toggle").innerHTML=icon("menu",19);
}

function render() {
  if (!state.data || $("app").hidden) return;
  if (adminPages.has(state.page) && !isAdmin()) {
    state.page = "overview";
    if (location.hash !== "#overview") location.hash = "overview";
  }
  chartDispose?.();
  chartDispose=undefined;
  navigation(state.data);
  $("main").innerHTML=pageContent(state.page,state.data,state);
  enhanceSelects($("main"));
  if (state.page==="overview") void trend();
  if (state.page==="dispatch") bindDispatchForm();
  if (state.page==="agent") bindAgentForm();
}

async function loadAdminData(page = state.page, force = false) {
  if (!isAdmin()) return;
  if (page === "ai" && (force || !state.aiModels)) {
    const res = await request("/settings/ai/models");
    state.aiModels = res.models;
    if (state.page === "ai") render();
  } else if (page === "users" && (force || !state.users)) {
    const res = await request("/users");
    state.users = res.users;
    if (state.page === "users") render();
  }
}

async function loadPickerModels(force = false) {
  if (!force && state.pickerModels) return;
  const res = await request("/ai/models");
  state.pickerModels = res.models;
  if (!state.agentModelId || !res.models.some(m => m.id === state.agentModelId)) {
    state.agentModelId = res.default_id;
  }
}

function dispatchPayload() {
  return {
    business: state.dispatchForm.business || null,
    source_center: state.dispatchForm.source_center || null,
    strategy: state.dispatchForm.strategy || "balanced",
    shift_pct: Number(state.dispatchForm.shift_pct || 25),
  };
}

async function loadPageData(page = state.page, force = false) {
  try {
    if (page === "ai" || page === "users") {
      await loadAdminData(page, force);
    } else if (page === "agent") {
      await loadPickerModels(force);
      if (state.page === "agent") render();
    } else if (page === "topology" || page === "dispatch") {
      if (force || !state.topology) {
        state.topology = await request("/topology");
      }
      if (page === "dispatch" && (force || !state.dispatchRecs)) {
        const rec = await request("/dispatch/recommend", { method: "POST", body: dispatchPayload() });
        state.dispatchRecs = rec.recommendations;
      }
      if (state.page === page) render();
    }
  } catch (error) {
    toast(error.message, true);
  }
}

async function trend() {
  const ticket=++chartTicket;
  const canvas=$("trend-chart");
  if (!canvas) return;
  const message=$("chart-message");
  const suffix=state.trendServer ? `&server_id=${encodeURIComponent(state.trendServer)}` : "";
  try {
    const data=await request(`/trends?hours=${state.hours}${suffix}`);
    if (ticket!==chartTicket || !canvas.isConnected) return;
    chartDispose?.();
    chartDispose=attachChart(canvas,data);
    message.textContent=data.points.length ? "" : "所选范围内暂无采样";
    const accEl=$("forecast-accuracy");
    if (accEl) accEl.textContent=data.accuracy ? `态势预测（拟合精度 ${data.accuracy}%）` : "虚线为态势预测";
  } catch (error) {
    if (ticket===chartTicket) message.textContent=error.message;
  }
}

async function refresh({background=false}={}) {
  if (refreshing) return;
  refreshing=true;
  try {
    state.data=await request("/overview");
    state.stale=false;
    if (background && (dialog.open || state.page === "agent" || document.activeElement?.matches("#main input, #main select, #main canvas"))) return;
    if (state.page === "topology" || state.page === "dispatch") {
      state.topology = await request("/topology");
    }
    render();
    if (!background && (state.page === "ai" || state.page === "users")) void loadAdminData(state.page, true);
  } catch (error) {
    state.stale=true;
    if (!$("app").hidden && state.data) navigation(state.data);
    if (!background) throw error;
  } finally {
    refreshing=false;
  }
}

function loginScreen(message="") {
  if (dialog.open) dialog.close();
  $("app").hidden=true;
  state.data=null;
  state.aiModels=null;
  state.pickerModels=null;
  state.agentModelId=null;
  state.users=null;
  state.topology=null;
  state.dispatchRecs=null;
  state.agentResult=null;
  $("boot").hidden=false;
  $("boot").className="login-area";
  $("boot").innerHTML=`<div class="panel login-box"><img src="/mark.svg" alt=""><h1>算网智调</h1>
    <p>${e(message || "登录多元算力智能调度平台")}</p>
    <form id="login" class="form-grid">
    <label>用户名<input class="control" name="username" autocomplete="username" autocapitalize="none" spellcheck="false" required maxlength="100"></label>
    <label>密码<input class="control" name="password" type="password" autocomplete="current-password" required maxlength="512"></label>
    <button class="btn primary" type="submit">登录</button><div class="error-text" aria-live="polite"></div></form></div>`;
  $("login").addEventListener("submit",async event=>{
    event.preventDefault();
    const form=event.currentTarget;
    const submit=form.querySelector("button");
    submit.disabled=true;
    try {
      await request("/login",{method:"POST",body:Object.fromEntries(new FormData(form)),sessionCheck:false});
      await refresh();
      screen();
    } catch (error) {
      form.querySelector(".error-text").textContent=error.message;
    } finally { submit.disabled=false; }
  });
}

function modal(title,html,submitHandler=null,wide=false) {
  dialog.className=wide ? "wide" : "";
  dialog.innerHTML=`<div class="dialog-head"><h2 id="dialog-title">${e(title)}</h2>
    <button class="icon-button" type="button" aria-label="关闭" data-do="close">${icon("x",17)}</button></div>
    <div class="dialog-body">${html}</div>`;
  dialog.setAttribute("aria-labelledby","dialog-title");
  if (!dialog.open) dialog.showModal();
  enhanceSelects(dialog);
  const form=dialog.querySelector("form");
  if (form && submitHandler) form.addEventListener("submit",async event=>{
    event.preventDefault();
    const submit=form.querySelector('[type="submit"]');
    submit.disabled=true;
    form.querySelector(".error-text").textContent="";
    try { await submitHandler(new FormData(form)); }
    catch (error) { form.querySelector(".error-text").textContent=error.message; }
    finally { submit.disabled=false; }
  });
}

const formEnd = (label, type="primary") => `<div class="error-text" aria-live="polite"></div><div class="form-actions">
  ${button("取消","close")}<button class="btn ${type}" type="submit">${e(label)}</button></div>`;
const collectorLabels = {agent:"采集端上报",ssh:"Linux · SSH",winrm:"Windows · WinRM HTTPS"};

function sampleNotice() {
  const live = new URL(location.origin);
  live.port="8000";
  live.hash="servers";
  const link=live.origin===location.origin ? "" : ` <a class="btn" href="${e(live.href)}">打开真实控制台${icon("arrow",14)}</a>`;
  return `<p class="onboarding-note sample-notice"><span>样例控制台只生成演示指标。真实连接请到真实控制台。</span>${link}</p>`;
}

function collectorFields(current, allowAgent) {
  const selected=current?.collector === "winrm" ? "winrm" : "ssh";
  return `<label>采集方式<select class="control" name="collector">
    ${selectOption("ssh",collectorLabels.ssh,selected)}
    ${selectOption("winrm",collectorLabels.winrm,selected)}
    ${allowAgent ? selectOption("agent",collectorLabels.agent,selected) : ""}
  </select></label>
  <fieldset class="collector-fields form-grid">
    <legend>${state.demo ? "模拟采集" : "远程登录"}</legend>
    <p class="collector-hint"></p>
    ${state.demo ? "" : `<div class="credential-fields">
      <label>用户名<input class="control" name="username" maxlength="256" autocomplete="off" required></label>
      <label>密码<input class="control" name="password" type="password" maxlength="1024" autocomplete="new-password" required></label>
      <label>端口<input class="control" name="port" type="number" min="1" max="65535"
        value="${e(selected===current?.collector ? current.collector_port ?? "" : "")}"></label>
    </div>`}
    <div class="fingerprint-check" hidden>
      <p class="identity-message"></p><code class="code identity-value"></code>
      <label><input type="checkbox" name="confirm_fingerprint"> 已核对服务器的 SSH 指纹</label>
    </div>
    <div class="connection-actions">
      <button class="btn" type="button" data-test-connection>${icon("pulse",15)}${state.demo ? "运行模拟" : "测试连接"}</button>
      <span role="status" class="connection-feedback"></span>
    </div>
  </fieldset>`;
}

function serverForm(id) {
  const current=id ? state.data.servers.find(row=>row.id===id) : null;
  if (id && !current) return;
  const title=current ? "设置远程采集" : "登记服务器";
  modal(title,`${state.demo ? sampleNotice() : ""}
    ${current ? `<p><strong>${e(current.name)}</strong> · ${e(current.address)}</p>` : ""}
    <form class="form-grid">
    ${current ? "" : `<div class="asset-fields">
      <label>服务器名称<input class="control" name="name" required maxlength="100" placeholder="例如 tangxia-ai-01"></label>
      <label>IP 或主机名<input class="control" name="address" required maxlength="253" placeholder="例如 10.0.1.104"></label>
      <label>所属数据中心<select class="control" name="center_id">${Object.entries(centerLabels).map(([k,v])=>selectOption(k,v,"tangxia")).join("")}</select></label>
      <label>安全分区<select class="control" name="security_zone">${["III区","IV区","V区","互联网"].map(z=>selectOption(z,z,"IV区")).join("")}</select></label>
      <label>算力设备类型<select class="control" name="device_type">${Object.entries(deviceLabels).map(([k,v])=>selectOption(k,v,"cpu")).join("")}</select></label>
      <label>芯片架构（国产化）<select class="control" name="chip_arch">${Object.entries(chipLabels).map(([k,v])=>selectOption(k,v,"kunpeng")).join("")}</select></label>
      <label>承载核心业务<select class="control" name="business">${["电网管理平台","95598","南网在线","统一物联网"].map(b=>selectOption(b,b,"电网管理平台")).join("")}</select></label>
      <label>用途备注<input class="control" name="role" required maxlength="100" value="应用服务器"></label>
      <input type="hidden" name="zone" value="华南">
    </div>`}
    ${collectorFields(current,!current)}
    ${formEnd(current ? "连接并保存" : "连接并登记")}</form>`, fields=>submit(fields),true);
  const form=dialog.querySelector("form");
  const panel=form.querySelector(".collector-fields");
  const method=form.elements.collector;
  const port=form.elements.port;
  const identity=panel.querySelector(".fingerprint-check");
  const checkbox=form.elements.confirm_fingerprint;
  const feedback=panel.querySelector(".connection-feedback");
  const test=panel.querySelector("[data-test-connection]");
  const submitButton=form.querySelector('[type="submit"]');
  let fingerprint=current?.collector_fingerprint || "";
  let candidate="";
  let testing=false;

  function syncMethod() {
    panel.hidden=panel.disabled=method.value==="agent";
    if (port) port.placeholder=method.value==="winrm" ? "5986" : "22";
    panel.querySelector(".collector-hint").textContent=state.demo
      ? "模拟采集会展示一条示例指标，无需输入账号密码。"
      : method.value==="winrm"
        ? "使用已启用的 WinRM HTTPS 服务。填写证书对应的主机名和有巡检权限的账号。"
        : "使用服务器现有的 SSH 服务。首次连接时核对主机指纹。";
    if (method.value==="agent") submitButton.textContent="登记并生成令牌";
    else if (state.demo) submitButton.textContent=current ? "保存样例配置" : "登记样例资产";
    else submitButton.textContent=current ? "连接并保存" : "连接并登记";
  }

  function clearResult() {
    feedback.textContent="";
    form.querySelector(".error-text").textContent="";
  }

  function readRemote(fields) {
    if (state.demo) return {method:fields.get("collector"),username:"sample",password:"sample"};
    if (!identity.hidden && !checkbox.checked) throw new Error("请先核对并勾选 SSH 主机指纹。");
    const remote={method:fields.get("collector"),username:fields.get("username"),password:fields.get("password")};
    if (fields.get("port")) remote.port=Number(fields.get("port"));
    const trusted=checkbox.checked ? candidate : fingerprint;
    if (remote.method==="ssh" && trusted) remote.fingerprint=trusted;
    return remote;
  }

  function testingMessage() {
    return state.demo ? "正在生成演示指标…" : "正在连接并读取指标…";
  }

  function showIdentity(error) {
    if (!["ssh_fingerprint_required","ssh_fingerprint_changed"].includes(error.detail?.code)) return false;
    candidate=error.detail.fingerprint;
    identity.hidden=false;
    checkbox.checked=false;
    panel.querySelector(".identity-message").textContent=error.detail.code==="ssh_fingerprint_changed"
      ? "主机指纹已变化。请先向服务器管理员核实，再确认新指纹。"
      : "请与服务器管理员提供的 SSH 指纹比对。勾选后点击测试连接或保存。";
    panel.querySelector(".identity-value").textContent=candidate;
    checkbox.focus();
    return true;
  }

  function resetIdentity() {
    if (testing) return;
    fingerprint=candidate="";
    identity.hidden=true;
    checkbox.checked=false;
    clearResult();
  }

  async function submit(fields) {
    if (testing) return;
    clearResult();
    const asset=current ? null : Object.fromEntries(
      ["name","address","role","zone","device_type","chip_arch","center_id","security_zone","business"]
        .map(key=>[key,fields.get(key)])
    );
    if (asset && asset.center_id) asset.zone = centerLabels[asset.center_id] || asset.zone;
    const remote=method.value==="agent" ? null : readRemote(fields);
    if (remote) test.disabled=true;
    try {
      if (remote) feedback.textContent=testingMessage();
      const row=await request(current ? `/servers/${encodeURIComponent(current.id)}/collector` : "/servers",{
        method:current ? "PUT" : "POST",body:current ? {remote} : {...asset,remote},timeout:remote ? 75000 : 12000,
        simulate:state.demo && Boolean(remote),
      });
      if (!form.isConnected) return;
      if (row.token) showToken(row.id,row.token);
      else {
        dialog.close();
        toast(state.demo ? "样例采集配置已保存" : "远程采集已启用");
      }
      await refresh();
    } catch (error) {
      feedback.textContent="";
      if (!showIdentity(error)) throw error;
    } finally {
      test.disabled=false;
    }
  }

  syncMethod();
  method.addEventListener("change",()=>{
    if (port) port.value="";
    resetIdentity();
    syncMethod();
  });
  port?.addEventListener("input",resetIdentity);
  form.elements.address?.addEventListener("input",resetIdentity);
  form.elements.username?.addEventListener("input",clearResult);
  form.elements.password?.addEventListener("input",clearResult);
  test.addEventListener("click",async ()=>{
    if (!form.reportValidity()) return;
    clearResult();
    const fields=new FormData(form);
    const address=current?.address ?? fields.get("address");
    testing=true;
    test.disabled=submitButton.disabled=true;
    const locked=[method,port,form.elements.address,form.elements.username,form.elements.password,checkbox].filter(Boolean);
    locked.forEach(field=>field.disabled=true);
    try {
      feedback.textContent=testingMessage();
      const remote=readRemote(fields);
      const data=await request("/servers/connection-test",{
        method:"POST",body:{address,remote},timeout:75000,simulate:state.demo,
      });
      fingerprint=remote.fingerprint || "";
      identity.hidden=true;
      checkbox.checked=false;
      const {cpu,memory,disk}=data.sample;
      feedback.textContent=`${data.simulated ? "演示指标" : "认证成功，已读取实时指标"} · CPU ${cpu.toFixed(1)}% · 内存 ${memory.toFixed(1)}% · 磁盘 ${disk.toFixed(1)}%`;
    } catch (error) {
      feedback.textContent="";
      if (!showIdentity(error)) form.querySelector(".error-text").textContent=error.message;
    } finally {
      locked.forEach(field=>field.disabled=false);
      test.disabled=submitButton.disabled=false;
      testing=false;
    }
  });
}
function agentCommands(system) {
  const url = /^[a-z0-9:/.[\]-]+$/i.test(location.origin) ? location.origin : "https://ops.example.com";
  if (system === "windows") {
    return [
      "& {",
      "  python -m pip install psutil==7.1.3 python-dotenv==1.2.2",
      "  if ($LASTEXITCODE -ne 0) { return }",
      `  $env:OPS_URL = '${url}'`,
      "  $opsToken = Read-Host 'OPS_AGENT_TOKEN' -AsSecureString",
      "  $env:OPS_AGENT_TOKEN = [System.Net.NetworkCredential]::new('', $opsToken).Password",
      "  try { python -m opsconsole.agent }",
      "  finally { Remove-Item Env:OPS_AGENT_TOKEN }",
      "}",
    ].join("\n");
  }
  return [
    "(",
    "  python3 -m venv .venv || exit 1",
    "  .venv/bin/python -m pip install psutil==7.1.3 python-dotenv==1.2.2 || exit 1",
    `  export OPS_URL='${url}'`,
    "  read -rsp 'OPS_AGENT_TOKEN: ' OPS_AGENT_TOKEN || exit 1",
    "  printf '\\n'",
    "  export OPS_AGENT_TOKEN",
    "  .venv/bin/python -m opsconsole.agent",
    ")",
  ].join("\n");
}

function showToken(id, token, rotated = false) {
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  modal("接入采集端",`
    <p>${rotated ? "在目标服务器上用新令牌重启采集端。" : "服务器已登记。目标服务器启动采集端后，控制台才会收到 CPU、内存等指标。"}</p>
    ${state.demo ? '<p class="onboarding-note">当前是样例模式。预置服务器已有示例指标，新登记的服务器需要上报才会显示实际指标。</p>' : ""}
    <div class="onboarding">
      <section>
        <h3>复制采集令牌</h3>
        <p>令牌只显示一次。运行下方命令时，按提示粘贴令牌并回车。</p>
        <code class="code" id="current-token">${e(token)}</code>
        ${button("复制令牌","copy-agent",{key:"current-token",symbol:"copy"})}
      </section>
      <section>
        <div class="onboarding-heading">
          <h3>在目标服务器启动采集端</h3>
          <select id="agent-system" class="control" aria-label="目标服务器系统">
            ${selectOption("windows","Windows PowerShell","windows")}
            ${selectOption("linux","Linux Bash","windows")}
          </select>
        </div>
        <p>目标服务器需安装 Python 3.11 或以上版本。复制项目中的 <code>opsconsole</code> 目录，在它的上一级目录运行命令。</p>
        ${local ? `<p>${state.demo ? "当前样例控制台只能接收本机上报。可在这台电脑上运行命令。" :
          "同一台机器可直接使用下方地址。跨机器接入时，将 OPS_URL 换成目标服务器可访问的 HTTPS 控制台地址。"}</p>` : ""}
        <code class="code" id="agent-command">${e(agentCommands("windows"))}</code>
        ${button("复制启动命令","copy-agent",{key:"agent-command",symbol:"copy"})}
      </section>
      <div class="onboarding-heading">
        <p>保持采集端运行。收到首条采样后，资产列表会显示最近采样时间。</p>
        ${button("检查采集状态","check-agent",{key:id,symbol:"refresh"})}
      </div>
      <p id="agent-feedback" class="onboarding-feedback" role="status"></p>
    </div>`,null,true);
  $("agent-system").addEventListener("change",event=>{
    $("agent-command").textContent=agentCommands(event.target.value);
    $("agent-feedback").textContent="";
  });
}

async function copyAgentText(id) {
  const field = $(id);
  const feedback = $("agent-feedback");
  feedback.textContent = "";
  try {
    await navigator.clipboard.writeText(field.textContent);
    feedback.textContent = id === "current-token" ? "令牌已复制。" : "启动命令已复制。";
  } catch {
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(field);
    selection.removeAllRanges();
    selection.addRange(range);
    feedback.textContent = "内容已选中，请使用系统复制快捷键。";
  }
}

async function checkAgent(id) {
  const feedback = $("agent-feedback");
  try {
    const data = await request("/overview");
    const row = data.servers.find(server=>server.id===id);
    if (!row) {
      feedback.textContent = "找不到这台服务器，请刷新资产列表。";
    } else if (!row.observed) {
      feedback.textContent = "尚未收到采样。请查看目标服务器上的采集端输出。";
    } else {
      const label = {offline:"已离线",maintenance:"维护中",online:"在线"}[row.status] || "已收到采样";
      feedback.textContent = `${label}。最近采样 ${clock(row.observed)}。`;
    }
    state.data = data;
    render();
  } catch (error) {
    feedback.textContent = error.message;
  }
}
function serverDetails(id) {
  const row=state.data.servers.find(item=>item.id===id);
  if (!row) return;
  const uptime=row.uptime===null ? "—" : `${Math.floor(row.uptime/86400)} 天 ${Math.floor(row.uptime/3600)%24} 小时`;
  const value = (key,suffix) => row[key]==null ? "—" : `${row[key].toLocaleString()} ${suffix}`;
  const details = [["采集状态",badgeFor(row.status)],["最后采样",date(row.observed)],["地址",e(row.address)],
    ["所属中心 / 分区",`${e(centerLabels[row.center_id] || row.zone)} · ${e(row.security_zone || "IV区")}`],
    ["算力类型 / 芯片",`${e(deviceLabels[row.device_type] || "通算 CPU")} · ${e(chipLabels[row.chip_arch] || row.chip_arch || "x86")}`],
    ["承载业务 / 用途",`${e(row.business || "—")} · ${e(row.role)}`],
    ["采集方式",e(collectorLabels[row.collector] || collectorLabels.agent)],
    ["主机名 / 系统",`${e(row.hostname || "—")} · ${e(row.platform || "—")}`],
    ["磁盘 / 时延",`${value("disk","%")} · ${row.rtt_ms != null ? `${row.rtt_ms.toFixed(1)} ms` : "—"}`],
    ["GPU 利用率 / 显存",row.gpu_util != null ? `${row.gpu_util.toFixed(1)}% / ${row.gpu_mem != null ? row.gpu_mem.toFixed(1) + "%" : "—"}` : "—"],
    ["功耗 / 温度",row.power_w != null ? `${row.power_w.toFixed(0)} W · ${row.temp_c != null ? row.temp_c.toFixed(0) + "℃" : "—"}` : "—"],
    ["运行时长",uptime]];
  modal(row.name,`${row.collector_error ? `<p class="error-text">${e(row.collector_error)}</p>` : row.observed === null ? "<p>尚未收到首条采样。</p>" : ""}
    <div class="detail-list">${details.map(([label,val])=>`<div><small>${label}</small>${val}</div>`).join("")}</div>
    <div class="form-actions">${button("删除资产","remove-server",{key:id,symbol:"trash",type:"danger push-left"})}
    ${!state.demo && row.collector==="ssh" && row.collector_fingerprint ? button("SSH 终端","open-terminal",{key:id,symbol:"terminal",type:"primary"}) : ""}
    ${button("算力归属","edit-profile",{key:id,symbol:"cpu"})}
    ${button("资源趋势","server-trend",{key:id,symbol:"chart"})}
    ${button(row.status==="maintenance" ? "结束维护" : "进入维护","maintenance",{key:id})}
    ${button(row.collector==="agent" ? "设为远程采集" : "更新远程凭据","configure-collector",{key:id,symbol:"key"})}
    ${row.collector==="agent" ? button("轮换令牌","rotate",{key:id,symbol:"key",type:"danger"}) : ""}</div>`,null,true);
}
function editProfileForm(id) {
  const row=state.data.servers.find(item=>item.id===id);
  if (!row) return;
  modal(`算力归属与芯片属性 · ${row.name}`,`<form class="form-grid">
    <div class="asset-fields">
      <label>所属数据中心<select class="control" name="center_id">${Object.entries(centerLabels).map(([k,v])=>selectOption(k,v,row.center_id)).join("")}</select></label>
      <label>安全分区<select class="control" name="security_zone">${["III区","IV区","V区","互联网"].map(z=>selectOption(z,z,row.security_zone)).join("")}</select></label>
      <label>算力设备类型<select class="control" name="device_type">${Object.entries(deviceLabels).map(([k,v])=>selectOption(k,v,row.device_type)).join("")}</select></label>
      <label>芯片架构（国产化）<select class="control" name="chip_arch">${Object.entries(chipLabels).map(([k,v])=>selectOption(k,v,row.chip_arch)).join("")}</select></label>
      <label>承载核心业务<select class="control" name="business">${["电网管理平台","95598","南网在线","统一物联网"].map(b=>selectOption(b,b,row.business)).join("")}</select></label>
      <label>用途备注<input class="control" name="role" value="${e(row.role)}" required maxlength="100"></label>
    </div>
    ${formEnd("保存属性")}</form>`,async fd=>{
    const centerId=fd.get("center_id");
    await request(`/servers/${encodeURIComponent(id)}/profile`,{
      method:"PUT",
      body:{
        center_id:centerId, zone:centerLabels[centerId] || row.zone,
        security_zone:fd.get("security_zone"), device_type:fd.get("device_type"),
        chip_arch:fd.get("chip_arch"), business:fd.get("business"), role:fd.get("role"),
      },
    });
    dialog.close();
    await refresh();
    toast("节点算力归属已更新");
  },true);
}
async function openTerminal(id) {
  const row=state.data.servers.find(server=>server.id===id);
  if (state.demo || row?.collector!=="ssh" || !row.collector_fingerprint) return;
  const {mountTerminal}=await import("./terminal.js");
  if (!dialog.open) return;
  modal("SSH 终端",`<div class="terminal-identity">
    <strong>${e(row.name)}</strong><span>${e(row.address)}</span></div>
    <span class="terminal-state" role="status">正在连接…</span>
    <div class="terminal-surface" aria-label="SSH 终端输出"></div>
    <div class="terminal-assistant-bar">
      <button type="button" data-assistant-toggle aria-controls="terminal-assistant-panel" aria-expanded="false">AI 助手 <kbd>Ctrl+K</kbd></button>
      <button type="button" data-assistant-selection disabled>分析选中输出</button>
    </div>
    <section id="terminal-assistant-panel" class="terminal-assistant" aria-label="终端助手" hidden>
      <div class="assistant-heading"><strong>AI 运维助手</strong><button type="button" data-assistant-close>收起助手</button></div>
      <div class="assistant-model-row"><span>推理模型</span><div class="assistant-model-slot" data-assistant-model></div></div>
      <p class="assistant-disclosure">正在读取模型列表…</p>
      <form>
        <label>用途<select name="mode"><option value="command">问命令</option><option value="analysis">分析输出</option></select></label>
        <label>问题<textarea name="question" rows="2" maxlength="500"></textarea></label>
        <label hidden>选中输出<textarea name="output" rows="3" maxlength="6000"></textarea></label>
        <button type="submit">获取建议</button>
      </form>
      <p class="assistant-status" role="status"></p>
      <div class="assistant-result" aria-live="polite"></div>
    </section>`,null,true);
  dialog.classList.add("terminal-dialog");
  dialog.dataset.admin = isAdmin() ? "1" : "0";
  const header=dialog.querySelector(".dialog-head");
  const close=header.querySelector('[data-do="close"]');
  close.setAttribute("aria-label","关闭终端");
  header.insertBefore(dialog.querySelector(".terminal-identity"),close);
  header.insertBefore(dialog.querySelector(".terminal-state"),close);
  mountTerminal(dialog,id);
}
function removeServerForm(id) {
  const row=state.data.servers.find(item=>item.id===id);
  if (!row) return;
  modal("删除服务器资产",`<p>确定从监控列表删除 <strong>${e(row.name)}</strong>（${e(row.address)}）？</p>
    <p>删除后停止采集并关闭活动告警。已生成的报告和历史记录可以继续查询。</p>
    <form class="form-grid">${formEnd("确认删除","danger-solid")}</form>`,async ()=>{
    await request(`/servers/${encodeURIComponent(id)}`,{method:"DELETE"});
    if (state.trendServer===id) state.trendServer="";
    state.data.servers=state.data.servers.filter(server=>server.id!==id);
    dialog.close();
    render();
    toast("服务器资产已删除");
    try {
      await refresh();
    } catch {
      toast("刷新失败，稍后将自动重试",true);
    }
  });
}
function maintenanceForm(id) {
  const row=state.data.servers.find(item=>item.id===id);
  const exiting=row.status==="maintenance";
  modal(exiting ? "结束维护窗口" : "设置维护窗口",`<p>${e(row.name)} · ${exiting ? "结束后恢复告警判断。" : "维护期间继续采集指标，暂停触发新的告警。"}
    </p><form class="form-grid">${exiting ? "" : '<label>维护分钟数<input type="number" name="minutes" class="control" required value="60" min="1" max="10080"></label>'}
    ${formEnd("确认")}</form>`,async form=>{
    await request(`/servers/${id}/maintenance`,{method:"PUT",body:{minutes:exiting ? 0 : Number(form.get("minutes"))}});
    dialog.close();
    await refresh();
    toast(exiting ? "维护窗口已结束" : "维护窗口已开启");
  });
}
function rotateForm(id) {
  modal("轮换采集令牌",`<p>旧令牌立即失效，需要在服务器上更新环境变量并重启采集端。</p>
    <form class="form-grid">${formEnd("确认轮换")}</form>`,async ()=>{
    const row=await request(`/servers/${id}/token`,{method:"POST"});
    showToken(row.id,row.token,true);
    await refresh();
  });
}
function ruleForm(id) {
  const rule=id ? state.data.rules.find(item=>item.id===id) :
    {name:"",metric:"cpu",threshold:85,duration:0,channels:[],enabled:false};
  if (!rule) return;
  modal(id ? "编辑告警规则" : "创建告警规则",`<form class="form-grid">
    <label>规则名称<input name="name" class="control" value="${e(rule.name)}" required maxlength="100" placeholder="例如 CPU 持续过高"></label>
    <fieldset class="rule-section form-grid">
      <legend>触发条件</legend>
      <label>指标<select name="metric" class="control">${Object.entries(metrics).map(([key,label])=>selectOption(key,label,rule.metric)).join("")}</select></label>
      <label id="threshold-label" ${rule.metric==="offline" ? "hidden":""}>阈值（%）<input type="number" name="threshold" class="control" value="${rule.threshold}" required min="0" max="100" step=".1"></label>
      <label>持续秒数（0 为立即触发）<input type="number" name="duration" class="control" value="${rule.duration}" required min="0" max="3600"></label>
    </fieldset>
    <fieldset class="rule-section form-grid">
      <legend>通知渠道</legend>
      <p>触发后会记录到站内告警，可额外发送到以下渠道。</p>
      <div class="checks">${Object.entries(channels).map(([key,label])=>{
        const selected=rule.channels.includes(key);
        const configured=state.data.channels[key];
        return `<label><input type="checkbox" name="channels" value="${key}" ${selected ? "checked" : ""}
          ${!configured && !selected ? "disabled" : ""}>${label}${configured ? "" : "（未配置）"}</label>`;
      }).join("")}</div>
      ${isAdmin() && Object.keys(channels).some(key=>!state.data.channels[key]) ? '<p><a class="link" href="#settings" data-do="close-link">查看通知设置</a></p>' : ""}
    </fieldset>
    ${id ? `<fieldset class="rule-section form-grid">
      <legend>规则状态</legend>
      <label>保存后的状态<select name="enabled" class="control">
        ${selectOption("off","停用",rule.enabled ? "on" : "off")}
        ${selectOption("on","启用",rule.enabled ? "on" : "off")}
      </select></label>
    </fieldset>` : '<p class="rule-hint">新建规则先保存为停用，之后可在列表或编辑页启用。</p>'}
    ${formEnd("保存规则")}</form>`,
  async form=>{
    const body={name:form.get("name"),metric:form.get("metric"),threshold:Number(form.get("threshold")),duration:Number(form.get("duration")),
      channels:form.getAll("channels"),enabled:form.get("enabled")==="on"};
    await request(id ? `/rules/${id}` : "/rules",{method:id ? "PUT" : "POST",body});
    dialog.close();
    await refresh();
    toast("告警规则已保存");
  });
  dialog.querySelector('[name="metric"]').addEventListener("change",event=>{
    $("threshold-label").hidden=event.target.value==="offline";
  });
}

async function clusterDialog(id) {
  const cluster=state.data.clusters.find(item=>item.id===id);
  if (!cluster) return;
  const data=await request(`/clusters/${encodeURIComponent(id)}/candidates`);
  modal(cluster.name,`<p>扩容候选须在线，且 CPU、内存、磁盘均低于 75%。移出节点时至少保留 ${cluster.min_members} 个健康接流节点。</p>
    ${table(["节点","HAProxy 状态","CPU / 内存 / 磁盘","调配"],data.servers.map(row=>[
      serverCell(row),badgeFor(row.state),[row.cpu,row.memory,row.disk].map(value=>value==null ? "—" : `${value.toFixed(1)}%`).join(" / "),
      row.blocked ? `<span title="${e(row.blocked)}">${e(row.blocked)}</span>` :
      button(row.action==="add" ? "扩容" : "移出","cluster-action",{key:id,type:row.action==="add" ? "primary":"danger",
      extra:`data-server="${e(row.id)}" data-action="${row.action}"`})
    ]),"没有已登记的候选节点。登记时使用集群清单中的地址。")}`,null,true);
}
function operationForm(element,id) {
  const row=state.data.servers.find(item=>item.id===element.dataset.server);
  if (!row) return;
  const action=element.dataset.action;
  const add=action==="add";
  modal(add ? "确认扩容" : "确认移出",`<p>${e(row.name)} · ${add ? "通过健康验证后接入负载均衡。" : "节点会先停止接收新连接，待已有连接排空后移出。"}
    ${state.demo ? "当前为样例数据。" : ""}</p><form class="form-grid">${formEnd(add ? "提交扩容" : "提交移出")}</form>`,async ()=>{
    await request(`/clusters/${encodeURIComponent(id)}/operations`,{method:"POST",body:{server_id:row.id,action}});
    dialog.close();
    await refresh();
    toast("任务已提交，可在集群调配记录查看进度。");
  });
}
async function report() {
  const row=await request("/reports",{method:"POST"});
  const reasons=reportReasons(row.counts);
  modal("巡检报告已生成",`<p>已保存 ${row.total} 台服务器的巡检快照，其中 ${row.healthy} 台健康。</p>
    ${reasons ? `<p>${reasons}</p>` : ""}
    <div class="form-actions">${reportDownload(row,true)}</div>`);
  await refresh();
}

function aiModelForm(id = null) {
  const existing = id ? state.aiModels?.find(m => m.id === id) : null;
  if (id && !existing) return;
  const cur = existing || {
    name: "", provider: "openai_compatible", base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    model: "", enabled: true, is_default: !state.aiModels?.length, has_api_key: false,
  };
  modal(existing ? `编辑 AI 模型 · ${existing.name}` : "添加 AI 模型", `<p>支持 OpenAI 兼容协议（通义千问 DashScope、DeepSeek、Kimi、硅基流动、本机 Ollama 等）及 OpenAI Responses API。API Key 加密保存，不回显明文。</p>
    <form class="form-grid" id="ai-model-modal-form">
      <div class="asset-fields">
        <label>显示名称<input class="control" name="name" value="${e(cur.name)}" required maxlength="100" placeholder="例如 通义千问 3.6 Plus"></label>
        <label>模型 ID<input class="control" name="model" value="${e(cur.model)}" required maxlength="128" placeholder="例如 qwen3.6-plus / deepseek-chat"></label>
      </div>
      <label>接口协议<select class="control" name="provider">
        ${selectOption("openai_compatible", "OpenAI 兼容接口（推荐：通义千问 / DeepSeek / Ollama / OpenAI 等）", cur.provider)}
        ${selectOption("openai_responses", "OpenAI Responses API（官方新协议）", cur.provider)}
      </select></label>
      <label>接口地址（Base URL）<input class="control" name="base_url" value="${e(cur.base_url)}" required maxlength="256" placeholder="例如 https://dashscope.aliyuncs.com/compatible-mode/v1"></label>
      <label>API Key<input class="control" name="api_key" type="password" maxlength="1024" autocomplete="new-password"
        placeholder="${cur.has_api_key ? "已加密保存（留空则保持不变）" : "输入 API Key（本机 Ollama 可留空）"}"></label>
      <div class="checks">
        <label class="check-inline"><input type="checkbox" name="enabled" ${cur.enabled ? "checked" : ""}> 启用模型</label>
        <label class="check-inline"><input type="checkbox" name="is_default" ${cur.is_default ? "checked" : ""}> 设为默认模型</label>
        <label class="check-inline"><input type="checkbox" name="test_after_save" checked> 保存后自动检测连通性</label>
        ${cur.has_api_key ? '<label class="check-inline"><input type="checkbox" name="clear_api_key"> 清除已保存 Key</label>' : ""}
      </div>
      <div class="connection-actions">
        <button type="button" class="btn" id="modal-test-ai">${icon("pulse", 15)}测试连接</button>
        <span id="modal-ai-feedback" class="connection-feedback" role="status"></span>
      </div>
      ${formEnd(existing ? "保存修改" : "添加并保存")}</form>`, async fd => {
    const body = {
      name: fd.get("name"),
      model: fd.get("model"),
      provider: fd.get("provider"),
      base_url: fd.get("base_url"),
      enabled: Boolean(fd.get("enabled")),
      is_default: Boolean(fd.get("is_default")),
      test_after_save: Boolean(fd.get("test_after_save")),
      clear_api_key: Boolean(fd.get("clear_api_key")),
    };
    const key = (fd.get("api_key") || "").trim();
    if (key) body.api_key = key;
    const saved = await request(existing ? `/settings/ai/models/${encodeURIComponent(existing.id)}` : "/settings/ai/models", {
      method: existing ? "PUT" : "POST", body, timeout: 30000,
    });
    dialog.close();
    state.pickerModels = null;
    await loadAdminData("ai", true);
    if (saved.status === "ok") {
      toast(`模型已保存且连通正常（${saved.latency_ms} ms）`);
    } else if (saved.status === "error") {
      toast(`模型已保存，但连通测试失败：${saved.status_error || "请检查接口或协议"}`, true);
    } else {
      toast(existing ? "AI 模型已更新" : "AI 模型已添加");
    }
  }, true);

  const form = $("ai-model-modal-form");
  const testBtn = $("modal-test-ai");
  const fb = $("modal-ai-feedback");
  testBtn?.addEventListener("click", async () => {
    if (!form.reportValidity()) return;
    const errEl = form.querySelector(".error-text");
    errEl.textContent = "";
    fb.textContent = "正在测试连通性…";
    testBtn.disabled = true;
    try {
      const fd = new FormData(form);
      const key = (fd.get("api_key") || "").trim();
      if (existing && !key && !fd.get("clear_api_key")) {
        const r = await request(`/settings/ai/models/${encodeURIComponent(existing.id)}/test`, { method: "POST", timeout: 28000 });
        if (!r.ok) throw new Error(r.message || "模型测试失败");
        fb.textContent = r.message || "连接成功";
      } else {
        const r = await request("/settings/ai/test", {
          method: "POST",
          body: { provider: fd.get("provider"), base_url: fd.get("base_url"), model: fd.get("model"), api_key: key || undefined, use_saved_key: false },
          timeout: 28000,
        });
        fb.textContent = r.message || "连接成功";
      }
    } catch (error) {
      fb.textContent = "";
      errEl.textContent = error.message;
    } finally {
      if (testBtn.isConnected) testBtn.disabled = false;
    }
  });
}

async function testSavedAiModel(id) {
  toast("正在检测模型连通性…");
  const res = await request(`/settings/ai/models/${encodeURIComponent(id)}/test`, { method: "POST", timeout: 28000 });
  state.pickerModels = null;
  await loadAdminData("ai", true);
  if (res.ok) toast(`${res.model.name} 可用（${res.latency_ms} ms）`);
  else toast(`${res.model.name} 不可用：${res.message}`, true);
}

async function testAllAiModels() {
  toast("正在批量检测已启用模型…");
  const res = await request("/settings/ai/models/test-all", { method: "POST", timeout: 60000 });
  state.pickerModels = null;
  await loadAdminData("ai", true);
  const okCount = res.results.filter(r => r.ok).length;
  toast(`检测完成：${okCount}/${res.results.length} 个模型可用`, okCount < res.results.length);
}

function deleteAiModelForm(id) {
  const row = state.aiModels?.find(m => m.id === id);
  if (!row) return;
  modal("删除 AI 模型", `<p>确定删除模型 <strong>${e(row.name)}</strong>（${e(row.model)}）？删除后加密密钥将一并移除。</p>
    <form class="form-grid">${formEnd("确认删除", "danger-solid")}</form>`, async () => {
    await request(`/settings/ai/models/${encodeURIComponent(id)}`, { method: "DELETE" });
    dialog.close();
    state.pickerModels = null;
    await loadAdminData("ai", true);
    toast("AI 模型已删除");
  });
}

function userCreateForm() {
  modal("新建用户", `<form class="form-grid">
    <label>用户名（字母、数字、点、横线或下划线）<input class="control" name="username" required minlength="2" maxlength="64" pattern="[A-Za-z0-9_.-]+" autocomplete="off" placeholder="例如 ops_zhang"></label>
    <label>显示名称（可选）<input class="control" name="display_name" maxlength="64" placeholder="例如 张工"></label>
    <label>角色权限<select class="control" name="role">
      ${selectOption("operator", "运维人员（不可进入系统设置）", "operator")}
      ${selectOption("admin", "管理员（可进入全部系统设置）", "operator")}
    </select></label>
    <label>初始密码（至少 6 位）<input class="control" name="password" type="password" required minlength="6" maxlength="512" autocomplete="new-password"></label>
    ${formEnd("创建用户")}</form>`, async fd => {
    await request("/users", {
      method: "POST",
      body: {
        username: fd.get("username"),
        display_name: fd.get("display_name") || "",
        role: fd.get("role"),
        password: fd.get("password"),
        enabled: true,
      },
    });
    dialog.close();
    await loadAdminData("users", true);
    toast("用户已创建");
  });
}

function userEditForm(id) {
  const user = state.users?.find(item => item.id === id);
  if (!user || user.builtin) return;
  const isSelf = state.data?.user?.id === user.id;
  modal(`编辑用户 · ${user.username}`, `<form class="form-grid">
    <label>显示名称<input class="control" name="display_name" maxlength="64" value="${e(user.display_name)}"></label>
    <label>角色权限<select class="control" name="role" ${isSelf ? "disabled" : ""}>
      ${selectOption("operator", "运维人员（不可进入系统设置）", user.role)}
      ${selectOption("admin", "管理员（可进入全部系统设置）", user.role)}
    </select></label>
    ${isSelf ? '<p class="rule-hint">当前登录账号不能修改自身角色或停用。</p>' : `
    <label>账号状态<select class="control" name="enabled">
      ${selectOption("on", "已启用", user.enabled ? "on" : "off")}
      ${selectOption("off", "已停用", user.enabled ? "on" : "off")}
    </select></label>`}
    ${formEnd("保存修改")}</form>`, async fd => {
    const body = { display_name: fd.get("display_name") || "" };
    if (!isSelf) {
      body.role = fd.get("role");
      body.enabled = fd.get("enabled") === "on";
    }
    await request(`/users/${encodeURIComponent(id)}`, { method: "PUT", body });
    dialog.close();
    await loadAdminData("users", true);
    await refresh();
    toast("用户信息已更新");
  });
}

function userPasswordForm(id) {
  const user = state.users?.find(item => item.id === id);
  if (!user || user.builtin) return;
  modal(`重置密码 · ${user.username}`, `<p>重置密码后，该用户现有的登录会话和终端连接将立即失效。</p>
    <form class="form-grid">
    <label>新密码（至少 6 位）<input class="control" name="password" type="password" required minlength="6" maxlength="512" autocomplete="new-password"></label>
    <label>确认新密码<input class="control" name="confirm" type="password" required minlength="6" maxlength="512" autocomplete="new-password"></label>
    ${formEnd("确认重置")}</form>`, async fd => {
    if (fd.get("password") !== fd.get("confirm")) throw new Error("两次输入的密码不一致。");
    await request(`/users/${encodeURIComponent(id)}`, { method: "PUT", body: { password: fd.get("password") } });
    dialog.close();
    toast("密码已重置");
  });
}

function userDeleteForm(id) {
  const user = state.users?.find(item => item.id === id);
  if (!user || user.builtin) return;
  modal("删除用户", `<p>确定删除账号 <strong>${e(user.username)}</strong>（${e(user.display_name)}）？删除后该账号立即无法登录。</p>
    <form class="form-grid">${formEnd("确认删除", "danger-solid")}</form>`, async () => {
    await request(`/users/${encodeURIComponent(id)}`, { method: "DELETE" });
    dialog.close();
    await loadAdminData("users", true);
    toast("用户已删除");
  });
}

function changePasswordForm() {
  modal("修改登录密码", `<form class="form-grid">
    <label>当前密码<input class="control" name="current_password" type="password" required maxlength="512" autocomplete="current-password"></label>
    <label>新密码（至少 6 位）<input class="control" name="new_password" type="password" required minlength="6" maxlength="512" autocomplete="new-password"></label>
    <label>确认新密码<input class="control" name="confirm" type="password" required minlength="6" maxlength="512" autocomplete="new-password"></label>
    ${formEnd("更新密码")}</form>`, async fd => {
    if (fd.get("new_password") !== fd.get("confirm")) throw new Error("两次输入的新密码不一致。");
    await request("/account/password", {
      method: "PUT",
      body: { current_password: fd.get("current_password"), new_password: fd.get("new_password") },
    });
    dialog.close();
    toast("登录密码已更新");
  });
}

function editCenterForm(id) {
  const center = state.topology?.centers?.find(c => c.id === id) || state.data?.centers?.find(c => c.id === id);
  if (!center) return;
  modal(`调整电算协同参数 · ${center.name}`, `<p>用于模拟或同步电网调度信号与机房能耗指标，修改后智能选路引擎与算网智能体将实时重新评估。</p>
    <form class="form-grid">
      <label>电网运行信号<select class="control" name="grid_signal">
        ${selectOption("normal", "电网常规运行", center.grid_signal)}
        ${selectOption("peak_shaving", "电网削峰响应（建议迁出负载）", center.grid_signal)}
        ${selectOption("valley_filling", "绿电填谷消纳（建议优先承接）", center.grid_signal)}
      </select></label>
      <div class="asset-fields">
        <label>绿电占比（%）<input class="control" name="green_ratio" type="number" min="0" max="100" step="1" value="${center.green_ratio}" required></label>
        <label>机房 PUE<input class="control" name="pue" type="number" min="1.0" max="3.0" step="0.01" value="${center.pue}" required></label>
        <label>电价（元/kWh）<input class="control" name="elec_price" type="number" min="0.05" max="5.0" step="0.01" value="${center.elec_price}" required></label>
      </div>
      ${formEnd("保存电算参数")}</form>`, async fd => {
    await request(`/centers/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: {
        grid_signal: fd.get("grid_signal"),
        green_ratio: Number(fd.get("green_ratio")),
        pue: Number(fd.get("pue")),
        elec_price: Number(fd.get("elec_price")),
      },
    });
    dialog.close();
    state.dispatchRecs = null;
    await refresh();
    if (state.page === "dispatch") await loadPageData("dispatch", true);
    toast(`${center.name} 电算参数已更新`);
  });
}

function bindDispatchForm() {
  const form = $("dispatch-form");
  if (!form) return;
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const fd = new FormData(form);
    state.dispatchForm = {
      business: fd.get("business") || "",
      source_center: fd.get("source_center") || "",
      strategy: fd.get("strategy") || "balanced",
      shift_pct: Number(fd.get("shift_pct") || 25),
    };
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    try {
      const res = await request("/dispatch/recommend", { method: "POST", body: dispatchPayload() });
      state.dispatchRecs = res.recommendations;
      render();
      toast(`已生成 ${res.recommendations.length} 套跨中心选路方案`);
    } catch (error) {
      toast(error.message, true);
    } finally {
      if (submit.isConnected) submit.disabled = false;
    }
  });
}

async function executeDispatchCard(idxStr) {
  const plan = state.dispatchRecs?.[Number(idxStr)];
  if (!plan) return;
  modal("审批并执行跨中心智能调度", `<p>确认执行以下跨中心调度策略？系统将校验安全分区合规性并同步更新广域拓扑与业务流量权重。</p>
    <div class="detail-list" style="margin-bottom:12px">
      <div><small>目标业务 / 安全分区</small><strong>${e(plan.business)}</strong> · ${e(plan.security_zone)}</div>
      <div><small>调度路径 / 迁移比例</small><strong>${e(plan.path)}</strong> · ${plan.shift_pct}%</div>
      <div><small>源中心负载变化</small>${plan.impact.source_load_before}% → <strong>${plan.impact.source_load_after}%</strong></div>
      <div><small>绿电增益 / 时延变化</small><strong class="good">${plan.impact.green_gain_pct >= 0 ? "+" : ""}${plan.impact.green_gain_pct}%</strong> · +${plan.impact.latency_delta_ms} ms</div>
    </div>
    <form class="form-grid">${formEnd("确认下发执行")}</form>`, async () => {
    await request("/dispatch/execute", {
      method: "POST",
      body: {
        business: plan.business, source_center: plan.source_center, target_center: plan.target_center,
        shift_pct: plan.shift_pct, strategy: plan.strategy,
      },
    });
    dialog.close();
    state.dispatchRecs = null;
    await loadPageData("dispatch", true);
    await refresh();
    toast("跨中心智能调度已执行生效");
  });
}

async function rollbackDispatchAction(id) {
  modal("回滚跨中心调度", "<p>确认将该次调度回滚至执行前的跨中心流量权重配比？</p><form class='form-grid'>" + formEnd("确认回滚", "danger-solid") + "</form>", async () => {
    await request(`/dispatch/${encodeURIComponent(id)}/rollback`, { method: "POST" });
    dialog.close();
    state.dispatchRecs = null;
    await loadPageData("dispatch", true);
    await refresh();
    toast("调度已回滚至原配比");
  });
}

function bindAgentForm() {
  const slot = $("agent-model-picker");
  if (slot) {
    mountModelPicker(slot, {
      models: state.pickerModels || [],
      selectedId: state.agentModelId || "local",
      onChange(item) { state.agentModelId = item.id; },
    });
  }
  const form = $("agent-form");
  if (!form) return;
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const q = (new FormData(form).get("question") || "").trim();
    await runGlobalAgent(q);
  });
}

async function runGlobalAgent(question = "") {
  state.agentQuestion = question;
  state.agentLoading = true;
  render();
  try {
    state.agentResult = await request("/agent/analyze", {
      method: "POST",
      body: { question, model_id: state.agentModelId || null },
      timeout: 130000,
    });
    await loadPickerModels(true);
  } catch (error) {
    toast(error.message, true);
  } finally {
    state.agentLoading = false;
    render();
  }
}

async function executeAgentAction(idxStr) {
  const act = state.agentResult?.actions?.[Number(idxStr)];
  if (!act) return;
  if (act.kind === "report") {
    await report();
    return;
  }
  if (act.kind === "dispatch") {
    modal("审批算网智能体调度建议", `<p><strong>${e(act.title)}</strong></p><p>${e(act.summary)}</p>
      <form class="form-grid">${formEnd("确认执行调度")}</form>`, async () => {
      await request("/dispatch/execute", { method: "POST", body: act.payload });
      dialog.close();
      state.topology = null;
      state.dispatchRecs = null;
      await refresh();
      toast("智能体调度方案已执行生效");
      await runGlobalAgent(state.agentQuestion);
    });
  }
}

async function configChannelForm(channel) {
  if (state.demo) return;
  const current = await request("/settings/notifications");
  if (channel === "email") {
    const email = current.email;
    modal("配置邮件通知（SMTP）", `<p>保存后立即生效，SMTP 密码使用服务端 Fernet 密钥加密存储，不回显明文。清空服务器地址可停用邮件通知。</p>
      <form class="form-grid">
        <div class="asset-fields">
          <label>SMTP 服务器地址<input class="control" name="smtp_host" value="${e(email.smtp_host)}" maxlength="253" placeholder="例如 smtp.qq.com 或 smtp.exmail.qq.com"></label>
          <label>加密方式<select class="control" name="smtp_mode">
            ${selectOption("starttls", "STARTTLS（常用 587）", email.smtp_mode)}
            ${selectOption("ssl", "SSL/TLS（常用 465）", email.smtp_mode)}
          </select></label>
          <label>端口<input class="control" name="smtp_port" type="number" min="1" max="65535" value="${email.smtp_port || 587}" required></label>
          <label>登录账号（通常与发件人一致）<input class="control" name="smtp_user" value="${e(email.smtp_user)}" maxlength="256" placeholder="ops@example.com"></label>
        </div>
        <label>发件人邮箱<input class="control" name="smtp_from" value="${e(email.smtp_from)}" maxlength="256" placeholder="ops@example.com"></label>
        <label>收件人邮箱（多个请用逗号分隔）<input class="control" name="smtp_to" value="${e(email.smtp_to)}" maxlength="1024" placeholder="oncall@example.com, ops@example.com"></label>
        <label>SMTP 密码 / 授权码<input class="control" name="smtp_password" type="password" maxlength="1024" autocomplete="new-password"
          placeholder="${email.has_password ? "已加密保存（留空则保持不变）" : "输入邮箱密码或授权码"}"></label>
        ${email.has_password ? '<label class="check-inline"><input type="checkbox" name="clear_password"> 清除已保存的密码</label>' : ""}
        ${formEnd("保存邮件配置")}</form>`, async fd => {
      const body = {
        smtp_host: fd.get("smtp_host") || "",
        smtp_port: Number(fd.get("smtp_port") || 587),
        smtp_mode: fd.get("smtp_mode") || "starttls",
        smtp_user: fd.get("smtp_user") || "",
        smtp_from: fd.get("smtp_from") || "",
        smtp_to: fd.get("smtp_to") || "",
        clear_password: Boolean(fd.get("clear_password")),
      };
      const pw = fd.get("smtp_password") || "";
      if (pw) body.smtp_password = pw;
      await request("/settings/notifications/email", { method: "PUT", body });
      dialog.close();
      await refresh();
      toast("邮件通知配置已保存");
    }, true);
    return;
  }
  const wecom = current.wecom;
  modal("配置企业微信群机器人", `<p>可直接粘贴完整的企业微信群机器人 Webhook 链接，或仅填写链接中的 <code>key</code> 参数。密钥加密保存，永不明文回显。</p>
    <form class="form-grid">
      <label>Webhook 链接或 Key<input class="control" name="wecom_key" type="password" maxlength="512" autocomplete="new-password"
        placeholder="${wecom.has_key ? "已加密保存（输入新值以替换）" : "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=..."}"></label>
      ${wecom.has_key ? '<label class="check-inline"><input type="checkbox" name="clear_key"> 清除已保存的企业微信配置</label>' : ""}
      ${formEnd("保存企业微信配置")}</form>`, async fd => {
    const body = { clear_key: Boolean(fd.get("clear_key")) };
    const key = (fd.get("wecom_key") || "").trim();
    if (key) body.wecom_key = key;
    await request("/settings/notifications/wecom", { method: "PUT", body });
    dialog.close();
    await refresh();
    toast("企业微信配置已保存");
  });
}

const handlers={
  "open-terminal":openTerminal,
  "edit-profile":editProfileForm,
  "edit-center":editCenterForm,
  "quick-dispatch":id=>{
    state.dispatchForm = { ...state.dispatchForm, source_center: id };
    state.dispatchRecs = null;
    location.hash = "dispatch";
  },
  "exec-dispatch":executeDispatchCard,
  "rollback-dispatch":rollbackDispatchAction,
  "agent-run":()=>runGlobalAgent(""),
  "agent-preset":q=>runGlobalAgent(q),
  "agent-action":executeAgentAction,
  menu:()=> $("sidebar").classList.toggle("open"), close:()=>dialog.close(),
  "close-link":()=>dialog.close(),
  logout:async()=>{await request("/logout",{method:"POST"});loginScreen();},
  refresh:async()=>{await refresh();toast("数据已刷新");},
  "add-server":serverForm, server:serverDetails, maintenance:maintenanceForm, rotate:rotateForm, rule:ruleForm,
  "rule-status":async (id,element)=>{
    const result=await request(`/rules/${encodeURIComponent(id)}/status`,{
      method:"PUT",body:{enabled:element.dataset.enabled==="true"},
    });
    await refresh();
    toast(result.enabled ? "告警规则已启用" : "告警规则已停用");
  },
  "configure-collector":serverForm,
  "remove-server":removeServerForm,
  report, cluster:clusterDialog, "cluster-action":(id,element)=>operationForm(element,id),
  "server-trend":id=>{dialog.close();state.trendServer=id;if (state.page==="overview") render();else location.hash="overview";},
  ack:async id=>{await request(`/alerts/${id}/ack`,{method:"POST"});await refresh();toast("告警已确认");},
  "config-channel":configChannelForm,
  "test-channel":async key=>{await request(`/channels/${key}/test`,{method:"POST"});await refresh();toast("测试消息已入队");},
  "ai-create":()=>aiModelForm(null),
  "ai-edit":id=>aiModelForm(id),
  "ai-test-one":testSavedAiModel,
  "ai-test-all":testAllAiModels,
  "ai-set-default":async id=>{
    await request(`/settings/ai/models/${encodeURIComponent(id)}/default`, { method: "POST" });
    state.pickerModels = null;
    await loadAdminData("ai", true);
    toast("已设为默认模型");
  },
  "ai-delete":deleteAiModelForm,
  "user-create":userCreateForm,
  "user-edit":userEditForm,
  "user-password":userPasswordForm,
  "user-toggle":async (id,element)=>{
    const enabled = element.dataset.enabled === "true";
    await request(`/users/${encodeURIComponent(id)}`, { method: "PUT", body: { enabled } });
    await loadAdminData("users", true);
    toast(enabled ? "用户已启用" : "用户已停用");
  },
  "user-delete":userDeleteForm,
  "change-password":changePasswordForm,
  "copy-agent":copyAgentText,
  "check-agent":checkAgent,
};
document.addEventListener("click",async event=>{
  const topoCenter = event.target.closest("[data-topo-center]");
  if (topoCenter) {
    state.topoCenter = topoCenter.dataset.topoCenter;
    render();
    return;
  }
  const topoBiz = event.target.closest("[data-topo-business]");
  if (topoBiz) {
    const name = topoBiz.dataset.topoBusiness;
    state.topoBiz = state.topoBiz === name ? "" : name;
    render();
    return;
  }
  const element=event.target.closest("[data-do]");
  if (!element || element.disabled) return;
  const run=handlers[element.dataset.do];
  if (!run) return;
  if (element.tagName==="BUTTON") element.disabled=true;
  try { await run(element.dataset.key,element); }
  catch (error) { toast(error.message,true); }
  finally { if (element.tagName==="BUTTON") element.disabled=false; }
});
function filterRows() {
  $("server-table").innerHTML=serverRows(state.data,state.filter,state.page==="overview");
}
document.addEventListener("input",event=>{
  if (event.target.id!=="server-search") return;
  state.filter.term=event.target.value;
  filterRows();
});
document.addEventListener("change",event=>{
  const id=event.target.id;
  if (id==="server-status" || id==="server-center" || id==="server-device") {
    if ($("server-status")) state.filter.status=$("server-status").value;
    if ($("server-center")) state.filter.center=$("server-center").value;
    if ($("server-device")) state.filter.device=$("server-device").value;
    filterRows();
  } else if (id==="topo-zone" || id==="topo-biz") {
    state.topoZone=$("topo-zone")?.value || "";
    state.topoBiz=$("topo-biz")?.value || "";
    render();
  } else if (id==="trend-server" || id==="trend-hours") {
    state.trendServer=$("trend-server").value;
    state.hours=Number($("trend-hours").value);
    void trend();
  }
});
window.addEventListener("hashchange",()=>{
  const rawRoute = location.hash.slice(1);
  if (adminPages.has(rawRoute) && !isAdmin()) {
    toast("系统设置仅管理员可访问", true);
    location.hash = "overview";
    return;
  }
  state.page=getPage();
  state.filter={status:"",term:"",center:"",device:""};
  $("sidebar").classList.remove("open");
  render();
  void loadPageData(state.page, true);
  $("main").focus({preventScroll:true});
  window.scrollTo(0,0);
});
setInterval(()=>{
  if (!$("app").hidden && !document.hidden && !dialog.open) void refresh({background:true});
}, 12000);

async function bootstrap() {
  try {
    const session=await request("/session");
    state.demo=session.demo;
    document.title=session.demo ? "算网智调 · 南网 3+1+X 演示模式" : "算网智调 · 多元算力智能调度平台";
    if (!session.authenticated) { loginScreen();return; }
    await refresh();
    screen();
    if (state.page === "ai" || state.page === "users") void loadAdminData(state.page, true);
  } catch (error) {
    $("boot").hidden=false;
    $("boot").textContent=`连接失败。${error.message}。请刷新页面重试。`;
  }
}
void bootstrap();
