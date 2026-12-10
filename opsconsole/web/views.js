import { icon } from "./icons.js";
import { renderTopologySvg } from "./topology.js";

export const pages = {
  overview: ["运行总览", "掌握「3+1+X」多元算力态势、超前预测与电算协同指标", "grid"],
  topology: ["算网拓扑", "南方电网「3+1+X」广域算力网络全景与安全分区视图", "network"],
  servers: ["服务器资产", "纳管通算 CPU、智算 GPU/NPU 与网络节点，支持国产化体系标识", "server"],
  reports: ["巡检报告", "查看服务器巡检快照并导出 Excel", "file"],
  alerts: ["告警中心", "处理活动告警、态势超前预警并管理指标阈值", "bell"],
  dispatch: ["跨中心调度", "多目标智能选路与电算协同调度决策控制", "bolt"],
  agent: ["算网智能体", "自主态势研判、根因定位与人机协同调度闭环", "sparkles"],
  clusters: ["集群管理", "检查 HAProxy 集群健康，调配候选节点并跟踪执行结果", "layers"],
  audit: ["操作审计", "跟踪节点、调度、告警、巡检和系统配置的关键操作", "history"],
  settings: ["通知设置", "查看邮件与企业微信渠道状态和发送结果", "settings"],
  ai: ["AI 模型设置", "配置终端助手与算网智能体的模型接口、协议与密钥", "cpu"],
  users: ["用户管理", "管理控制台账号、角色权限与启用状态", "users"],
};
export const adminPages = new Set(["settings", "ai", "users"]);
export const roleLabels = { admin: "管理员", operator: "运维人员" };
export const centerLabels = { tangxia: "棠下中心", jidi: "基地中心", guizhou: "贵州中心" };
export const deviceLabels = { cpu: "通算 CPU", gpu: "智算 GPU/NPU", network: "网络设备" };
export const chipLabels = {
  ascend: "昇腾 NPU", kunpeng: "鲲鹏 ARM", hygon: "海光 x86/DCU",
  phytium: "飞腾 ARM", nvidia: "NVIDIA GPU", x86: "通用 x86",
};
export const domesticChips = new Set(["ascend", "kunpeng", "hygon", "phytium"]);
export const gridSignalInfo = {
  normal: ["电网常规", "gray"],
  peak_shaving: ["削峰响应", "warn"],
  valley_filling: ["绿电填谷", "ok"],
};
export const strategyLabels = {
  balanced: "综合最优（算力 + 电算 + 时延）",
  green_energy: "电算协同优先（绿电消纳 + 削峰填谷）",
  low_latency: "低时延优先（最短广域 RTT）",
  load_balance: "算力均衡优先（消除热点中心）",
};
export const status = {
  online:["在线","ok"], offline:["离线","bad"], maintenance:["维护中","warn"], pending:["待接入","gray"],
  ready:["接流中","ok"], standby:["备用","info"], drain:["排空中","warn"], unhealthy:["不健康","bad"],
  queued:["排队中","info"], running:["执行中","info"], success:["完成","ok"], failed:["失败","bad"],
  rolled_back:["已回退","warn"], attention:["需核对","bad"], sending:["发送中","info"],
  sent:["渠道已接收","ok"], uncertain:["待核对","warn"], cancelled:["已取消","gray"],
  unconfigured:["未配置","gray"],
};
export const metrics = {cpu:"CPU",memory:"内存",disk:"磁盘",offline:"节点离线"};
export const channels = {email:"邮件",wecom:"企业微信"};
export const e = value => String(value ?? "").replace(/[&<>"']/g, char => ({
  "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
}[char]));
export const clock = value => value
  ? new Intl.DateTimeFormat("zh-CN", {hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false}).format(value*1000)
  : "—";
export const date = value => value
  ? new Intl.DateTimeFormat("zh-CN", {month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false}).format(value*1000)
  : "—";
export const badge = (text, tone = "gray") => `<span class="pill ${tone}"><i class="dot"></i>${e(text)}</span>`;
export const badgeFor = key => badge(...(status[key] || ["未知","gray"]));
export const tile = (name, color = "") => `<span class="tile ${color}">${icon(name,17)}</span>`;
export function button(label, action, {symbol, type="", key="", extra=""} = {}) {
  return `<button type="button" class="btn ${type}" data-do="${action}" data-key="${e(key)}" ${extra}>${symbol ? icon(symbol,15) : ""}${e(label)}</button>`;
}
export const empty = message => `<div class="empty">${e(message)}</div>`;
export function selectOption(value, label, selected) {
  return `<option value="${e(value)}" ${String(value) === String(selected) ? "selected" : ""}>${e(label)}</option>`;
}
function bar(value, markThreshold = true) {
  const percent = Math.max(0,Math.min(100,Number(value) || 0));
  const tone = markThreshold ? (percent >= 85 ? "hot" : percent >= 75 ? "warm" : "") : "";
  return `<span class="bar-track" aria-hidden="true"><b class="${tone}" style="width:${percent}%"></b></span>`;
}
function usage(value) {
  if (value === null || value === undefined) return "—";
  return `<div class="metric">${bar(value)}<span class="${value >= 85 ? "text-alert" : ""}">${value.toFixed(1)}%</span></div>`;
}
export function heading(page, actions="") {
  const [title, summary] = pages[page];
  return `<div class="heading"><div><h1>${title}</h1><p>${summary}</p></div><div class="actions">${actions}</div></div>`;
}
function panel(title, subtitle, body, actions="", className="") {
  return `<section class="panel ${className}"><div class="panel-head"><div><h2>${title}</h2>${subtitle ? `<p>${subtitle}</p>` : ""}</div>${actions}</div>${body}</section>`;
}
export function table(labels, rows, fallback) {
  if (!rows.length) return empty(fallback);
  return `<div class="table-wrap"><table><thead><tr>${labels.map(label => `<th scope="col">${label}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(columns => `<tr>${columns.map(content => `<td>${content}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}
export function serverCell(row) {
  return `<div class="server-cell">${tile("server","gray")}<div><strong>${e(row.name)}</strong><small>${e(row.address)}</small></div></div>`;
}
export function serverRows(data, filter, preview) {
  const term = filter.term.trim().toLowerCase();
  const matches = data.servers.filter(row =>
    (!filter.status || row.status === filter.status) &&
    (!filter.center || row.center_id === filter.center) &&
    (!filter.device || row.device_type === filter.device) &&
    (!term || [row.name, row.address, row.role, row.zone, row.business || "", row.security_zone || "", row.hostname || ""]
      .some(field => field.toLowerCase().includes(term))));
  return table(["服务器 / 地址", "中心 / 分区", "算力 / 芯片", "状态", "CPU", "内存", "磁盘", "智算 GPU", "操作"],
    matches.slice(0, preview ? 6 : undefined).map(row => {
      const chip = chipLabels[row.chip_arch] || row.chip_arch || "x86";
      const isDomestic = domesticChips.has(row.chip_arch);
      let gpuCell = row.rtt_ms != null ? `<span class="muted-text">时延 ${row.rtt_ms.toFixed(1)} ms</span>` : "—";
      if (row.gpu_util != null || row.gpu_mem != null) {
        const u = row.gpu_util ?? 0;
        const m = row.gpu_mem ?? 0;
        const tip = [
          row.gpu_util != null ? `算力 ${row.gpu_util.toFixed(1)}%` : null,
          row.gpu_mem != null ? `显存 ${row.gpu_mem.toFixed(1)}%` : null,
          row.power_w != null ? `功耗 ${row.power_w.toFixed(1)}W` : null,
          row.temp_c != null ? `温度 ${row.temp_c.toFixed(0)}℃` : null,
        ].filter(Boolean).join(" · ");
        gpuCell = `<div title="${e(tip)}">
          <div class="metric">${bar(Math.max(u, m))}<span>算力 ${u.toFixed(0)}%</span></div>
          <div class="sub-cell">显存 ${m.toFixed(1)}%${row.power_w != null ? ` · ${row.power_w.toFixed(0)}W` : ""}</div>
        </div>`;
      }
      return [
        serverCell(row),
        `<div><strong>${e(centerLabels[row.center_id] || row.zone)}</strong><div class="sub-cell">${e(row.security_zone || "IV区")} · ${e(row.business || row.role)}</div></div>`,
        `<div class="chip-cell">${badge(deviceLabels[row.device_type] || "通算 CPU", row.device_type === "gpu" ? "info" : row.device_type === "network" ? "warn" : "gray")}
          <span class="sub-chip ${isDomestic ? "domestic" : ""}">${e(chip)}${isDomestic ? " · 国产" : ""}</span></div>`,
        badgeFor(row.status),
        usage(row.cpu),
        usage(row.memory),
        usage(row.disk),
        gpuCell,
        `<button type="button" class="icon-button" aria-label="${e(row.name)} 详情" data-do="server" data-key="${e(row.id)}">${icon("more", 17)}</button>`,
      ];
    }), data.servers.length ? "没有匹配的服务器" : "登记服务器并启动采集端后，资源指标将显示在这里。");
}
function servers(data, filter, preview = false) {
  const tools = `<div class="table-tools"><label>${icon("search", 14)}<input id="server-search" aria-label="搜索服务器" placeholder="搜索节点/业务…" value="${e(filter.term)}"></label>
    ${preview ? "" : `<select id="server-center" class="control" aria-label="筛选中心">${selectOption("", "全部中心", filter.center || "")}
      ${Object.entries(centerLabels).map(([k, v]) => selectOption(k, v, filter.center || "")).join("")}</select>
      <select id="server-device" class="control" aria-label="筛选设备类型">${selectOption("", "全部算力", filter.device || "")}
      ${Object.entries(deviceLabels).map(([k, v]) => selectOption(k, v, filter.device || "")).join("")}</select>`}
    <select id="server-status" class="control" aria-label="筛选状态">${selectOption("", "全部状态", filter.status)}
    ${["online", "offline", "maintenance", "pending"].map(key => selectOption(key, status[key][0], filter.status)).join("")}</select>
    ${preview ? `<a class="link" href="#servers">查看全部 ${icon("chevron", 14)}</a>` : ""}</div>`;
  return panel(preview ? "算力节点列表" : `全部算力节点（${data.servers.length}）`, "",
    `<div id="server-table">${serverRows(data, filter, preview)}</div>`, tools);
}
function stat(label, count, symbol, tone, tip) {
  return `<article class="card"><div class="stat-top">${label}${tile(symbol,tone)}</div><div class="stat-number">${count}</div><div class="stat-foot">${tip}</div></article>`;
}
function centerSummaryList(centers) {
  if (!centers?.length) return empty("等待算力中心数据…");
  return `<div class="cluster-list">${centers.map((c, index) => {
    const [sigLabel, sigTone] = gridSignalInfo[c.grid_signal] || ["常规", "gray"];
    return `<div class="cluster-item"><div class="cluster-header">${tile("network", ["", "blue", "green"][index % 3])}
      <h3>${e(c.name)}</h3>${badge(sigLabel, sigTone)}</div>
      <div class="cluster-progress">${bar(c.composite_load)}
      <small>负载 ${c.composite_load}% · 绿电 ${Math.round(c.green_ratio)}% · PUE ${c.pue.toFixed(2)}</small></div></div>`;
  }).join("")}</div>`;
}
function chart(data, state) {
  const controls = `<div class="chart-controls"><select id="trend-server" class="control" aria-label="趋势服务器">${selectOption("","全平台平均",state.trendServer)}
    ${data.servers.map(row=>selectOption(row.id,row.name,state.trendServer)).join("")}</select>
    <select id="trend-hours" class="control" aria-label="趋势时间范围">
      ${[[1,"近 1 小时"],[6,"近 6 小时"],[24,"近 24 小时"],[168,"近 7 天"]].map(([key,label])=>selectOption(key,label,state.hours)).join("")}</select></div>`;
  return panel("算力态势与超前预测","实线为实时采样，右侧虚线与阴影带为未来态势预测与置信区间",`<div class="chart-wrap">
    <canvas id="trend-chart" tabindex="0" aria-label="算力态势趋势与预测图"></canvas><div id="chart-message" class="chart-empty">正在加载采样…</div></div>
    <div class="legend"><span><i style="color:#7959f2"></i>CPU 使用率</span><span><i style="color:#4288ef"></i>内存使用率</span>
    <span><i style="color:#31ad87"></i>磁盘使用率</span><span id="forecast-accuracy" class="forecast-tag">态势预测已开启</span></div>`, controls,"chart-panel");
}
function overview(data, state) {
  const count = key => data.servers.filter(row => row.status === key).length;
  const gpuCount = data.servers.filter(row => row.device_type === "gpu").length;
  const domestic = data.servers.filter(row => domesticChips.has(row.chip_arch)).length;
  const domesticPct = data.servers.length ? Math.round(domestic / data.servers.length * 100) : 0;
  const centers = data.centers || [];
  const avgGreen = centers.length ? Math.round(centers.reduce((sum, c) => sum + c.green_ratio, 0) / centers.length) : 0;
  const warnings = data.proactive_warnings || [];
  const warningBanner = warnings.length ? `<div class="proactive-banner section">
    <div class="proactive-head">${tile("warning", "amber")}<div><strong>态势超前预判：检测到 ${warnings.length} 项潜在越限风险</strong>
      <p>${e(warnings[0].summary)}</p></div></div>
    <div class="actions"><a class="btn" href="#dispatch">${icon("bolt", 14)}跨中心智能调度</a>
      <a class="btn primary" href="#agent">${icon("sparkles", 14)}算网智能体研判</a></div></div>` : "";
  return heading("overview", button("刷新数据","refresh",{symbol:"refresh"}) +
      `<a class="btn" href="#topology">${icon("network",15)}算网拓扑</a>` +
      button("生成巡检报告","report",{type:"primary",symbol:"file",extra:data.servers.length ? "" : "disabled"})) +
    warningBanner +
    `<div class="cards">${stat("纳管算力节点",data.servers.length,"server","",`<strong>${gpuCount} 智算</strong> · 国产化 ${domesticPct}%`)}
    ${stat("在线节点",count("online"),"circle","green",`<strong class="good">${data.servers.length ? Math.round(count("online")/data.servers.length*100) : 0}%</strong> 实时在线`)}
    ${stat("告警 / 超前预警",`${data.alert_counts.active} / ${warnings.length}`,"bell","amber",`<strong>${data.alert_counts.unacknowledged} 条</strong> 待确认`)}
    ${stat("电算绿电均值",`${avgGreen}%`,"bolt","blue",`<strong>${centers.length} 核心中心</strong> 跨区协同`)}</div>
    <div class="middle">${chart(data,state)}${panel("三大核心中心电算态势","棠下 · 基地 · 贵州 实时负载与绿电状态",centerSummaryList(centers),`<a href="#topology" class="link">全景拓扑 ${icon("chevron",14)}</a>`)}</div>` +
    servers(data,state.filter,true);
}
function alerts(data) {
  const resolutions = {
    rule_updated: ["规则已更新","ok"],
    rule_disabled: ["规则已停用","gray"],
    server_removed: ["资产已删除","gray"],
  };
  const list = table(["告警","服务器","触发时间","状态","操作"],data.alerts.map(row=>[
    `<strong title="${e(row.message)}">${e(row.rule_name)}</strong>`, e(row.server_name),date(row.opened),
    row.resolved ? badge(...(resolutions[row.resolution] || ["已恢复","ok"])) :
      row.acknowledged ? badge("已确认","info") : badge("待确认","warn"),
    row.resolved || row.acknowledged ? "—" : button("确认","ack",{key:row.id})
  ]),"暂无告警记录");
  const rules = table(["规则","指标","持续时间","通知渠道","状态","操作"],data.rules.map(row=>[
    `<strong>${e(row.name)}</strong>`, row.metric === "offline" ? "节点离线" : `${metrics[row.metric]} ≥ ${row.threshold}%`,
    row.duration ? `${row.duration} 秒` : "立即",["站内",...row.channels.map(key=>channels[key])].join("、"),
    row.enabled ? badge("已启用","ok") : badge("已停用","gray"),
    `<div class="actions">${button("编辑","rule",{key:row.id})}
    ${button(row.enabled ? "停用" : "启用","rule-status",{key:row.id,extra:`data-enabled="${!row.enabled}"`})}</div>`
  ]),"暂无阈值规则");
  return heading("alerts",button("创建规则","rule",{symbol:"add",type:"primary"})) +
    panel("告警记录",`${data.alert_counts.active} 条活动，${data.alert_counts.unacknowledged} 条待确认`,list,"","section") +
    panel("告警规则","阈值适用于全部已登记节点",rules);
}
export function reportReasons(counts) {
  const categories = [
    ["maintenance","维护中","warn"], ["offline","离线","bad"], ["pending","待接入","gray"],
    ["alerting","有活动告警","bad"], ["unknown","状态未知","gray"],
  ];
  return categories.filter(([key]) => counts?.[key]>0)
    .map(([key,label,tone])=>badge(`${label} ${counts[key]} 台`,tone)).join(" ");
}

export function reportDownload(row, prominent = false) {
  return `<a class="btn ${prominent ? "primary" : ""}" download
    href="/api/reports/${e(row.id)}/xlsx">${icon("download",15)}导出 Excel</a>`;
}

function reports(data) {
  const rows = table(["生成时间","巡检节点","健康节点","状态说明","操作"],data.reports.map(row=>[
    date(row.created),`${row.total} 台`,`${row.healthy} 台`,
    reportReasons(row.counts) || (row.total > 0 && row.healthy === row.total ? badge("全部健康","ok") : "待核对"),
    reportDownload(row)
  ]),"生成报告后，可随时下载原始快照。");
  return heading("reports",button("生成巡检报告","report",{symbol:"file",type:"primary",extra:data.servers.length ? "" : "disabled"})) +
    panel("历史报告","统计以报告生成时的快照为准。健康节点指采集在线且无活动告警的节点，维护中的节点单独列出。", rows);
}
function clusters(data) {
  const items = data.clusters.map(row=>`<section class="panel tile-panel"><h3>${tile("layers")}${e(row.name)}</h3>
    <p>${e(row.description || `已配置 ${row.slots} 个节点槽位`)}</p>
    <p>${row.ready} 接流 · ${row.slots-row.members.length} 备用 · 至少保留 ${row.min_members} 个健康节点</p>
    <div class="horizontal">${row.error ? badge("同步异常","warn") : badge(row.ready >= row.min_members ? "已同步":"需关注",row.ready >= row.min_members ? "ok":"warn")}
    ${button("查看与调配","cluster",{key:row.id})}</div>${row.error ? `<p class="error-text">${e(row.error)}</p>` : ""}</section>`);
  const operations = table(["集群","节点","操作","状态","最后更新","结果"],data.operations.map(row=>[
    e(data.clusters.find(item=>item.id===row.cluster_id)?.name || row.cluster_id),
    e(row.server_name),row.action === "add" ? "扩容" : "移出",badgeFor(row.status),date(row.updated),e(row.detail || "—")
  ]),"暂无节点调配记录");
  return heading("clusters",button("刷新状态","refresh",{symbol:"refresh"})) +
    (items.length ? `<div class="panels">${items.join("")}</div>` :
      panel("已配置集群","",empty("在服务端设置 OPS_CLUSTERS_FILE 后重启，即可管理已预留节点的 HAProxy 集群。"),"","section")) +
    panel("调配记录","记录提交、验证与回退结果",operations);
}
function audit(data) {
  const labels = {system:"系统",server:"服务器",alert:"告警",report:"巡检",operation:"集群"};
  return heading("audit") + panel("最近操作","最多显示最近 100 条操作",
    table(["时间","操作人","类别","事件","详情"],data.audit.map(row=>[
      date(row.ts),e(row.actor || "系统"),badge(labels[row.kind] || row.kind,"info"),
      `<strong>${e(row.title)}</strong>`,e(row.detail || "—")
    ]),"暂无操作记录。"));
}
function settings(data) {
  const descriptions = {email:"使用 SMTP SSL 或 STARTTLS 发送至配置的收件人。",
    wecom:"使用企业微信群机器人向配置的群发送文本告警。"};
  return heading("settings") + `<div class="panels">${Object.entries(channels).map(([key,title])=>`
    <section class="panel tile-panel"><h3>${tile(key === "email" ? "mail":"chat")}${title}</h3><p>${descriptions[key]}</p>
    <div class="horizontal">${data.channels[key]&&!data.demo ? badge("已配置","ok") : badge("未配置","gray")}
    <div class="actions">${button("配置","config-channel",{key,extra:data.demo ? "disabled" : ""})}
    ${button("发送测试","test-channel",{key,type:data.channels[key]&&!data.demo ? "primary" : "",extra:data.channels[key]&&!data.demo ? "" : "disabled"})}</div></div></section>`).join("")}</div>` +
    panel("发送记录","支持管理员点击上方「配置」在页面加密保存凭据（亦兼容 .env 环境变量），保存后即时生效，无需重启。",
      table(["时间","渠道","标题","状态","尝试","详情"],data.deliveries.map(row=>[
        date(row.updated),channels[row.channel],e(row.title),badgeFor(row.status),row.attempts,e(row.error || "—")
      ]),"尚无通知发送记录。"));
}
function aiPage(data, state) {
  const list = state.aiModels;
  const providerLabels = { openai_compatible: "OpenAI 兼容", openai_responses: "Responses API" };
  const statusCell = row => {
    if (row.status === "ok") {
      const ms = row.latency_ms != null ? ` · ${row.latency_ms}ms` : "";
      return badge(`可用${ms}`, "ok");
    }
    if (row.status === "error") {
      return `<div title="${e(row.status_error || "连接失败")}">${badge("不可用", "bad")}<div class="sub-cell">${e((row.status_error || "").slice(0, 34))}</div></div>`;
    }
    return badge("未测试", "gray");
  };
  const body = data.demo
    ? empty("样例模式下不连接外部模型，请在真实数据模式（8000 端口）中添加、测试与管理 AI 模型。")
    : !list
      ? empty("正在加载已配置模型列表…")
      : table(["名称 / 模型 ID", "协议 / 接口地址", "连通状态", "启用状态", "最近检测", "操作"], list.map(row => [
          `<div><strong>${e(row.name)}</strong>${row.is_default ? ' <span class="pill info">默认</span>' : ""}<div class="sub-cell">${e(row.model)}</div></div>`,
          `<div>${badge(providerLabels[row.provider] || row.provider, "gray")}<div class="sub-cell">${e(row.base_url)}</div></div>`,
          statusCell(row),
          row.enabled ? badge("已启用", "ok") : badge("已停用", "gray"),
          row.checked_at ? date(row.checked_at) : "—",
          `<div class="actions">
            ${button("测试连通", "ai-test-one", { key: row.id, symbol: "pulse" })}
            ${row.is_default ? "" : button("设为默认", "ai-set-default", { key: row.id })}
            ${button("编辑", "ai-edit", { key: row.id })}
            ${button("删除", "ai-delete", { key: row.id, type: "danger" })}
          </div>`,
        ]), "尚未添加任何 AI 模型。点击右上角「添加模型」即可接入通义千问、DeepSeek、OpenAI 或本机 Ollama。");
  return heading("ai",
      button("批量检测连通性", "ai-test-all", { symbol: "pulse", extra: data.demo || !list?.length ? "disabled" : "" }) +
      button("添加模型", "ai-create", { symbol: "add", type: "primary", extra: data.demo ? "disabled" : "" })) +
    panel("已配置 AI 模型列表",
      "支持同时接入多个模型。在「算网智能体」和「SSH 终端 AI 助手」中可通过下拉框随时切换模型并查看实时可用状态。通义千问（DashScope）、DeepSeek、Ollama 等请选择「OpenAI 兼容接口」。",
      body);
}
function usersPage(data, state) {
  const me = data.user;
  const rows = state.users;
  const body = data.demo
    ? empty("样例模式免登录，不支持用户与角色管理。请切换到真实控制台。")
    : !rows
      ? empty("正在加载用户列表…")
      : table(["用户名", "显示名称", "角色", "来源", "状态", "创建时间", "操作"], rows.map(row => {
          const isSelf = me && row.id === me.id;
          const actions = row.builtin
            ? '<span class="muted-text">由 .env 管理</span>'
            : `<div class="actions">
                ${button("编辑", "user-edit", { key: row.id })}
                ${button("重置密码", "user-password", { key: row.id })}
                ${isSelf ? "" : button(row.enabled ? "停用" : "启用", "user-toggle", { key: row.id, extra: `data-enabled="${!row.enabled}"` })}
                ${isSelf ? "" : button("删除", "user-delete", { key: row.id, type: "danger" })}
              </div>`;
          return [
            `<strong>${e(row.username)}</strong>${isSelf ? ' <span class="pill info">当前</span>' : ""}`,
            e(row.display_name),
            badge(roleLabels[row.role] || row.role, row.role === "admin" ? "info" : "gray"),
            row.builtin ? badge("主管理员 (.env)", "ok") : "平台账号",
            row.enabled ? badge("已启用", "ok") : badge("已停用", "gray"),
            date(row.created),
            actions,
          ];
        }), "暂无用户");
  return heading("users", button("新建用户", "user-create", { symbol: "add", type: "primary", extra: data.demo ? "disabled" : "" })) +
    panel("控制台账号列表", "「管理员」可进入系统设置（通知设置、AI 模型设置、用户管理）；「运维人员」可查看监控、操作服务器与使用终端 AI 助手，不可进入系统设置。", body);
}
function topologyPage(data, state) {
  const topo = state.topology;
  if (!topo) return heading("topology") + panel("算网拓扑", "", empty("正在加载「3+1+X」广域算力拓扑…"));
  const selectedId = state.topoCenter || "tangxia";
  const center = topo.centers.find(c => c.id === selectedId) || topo.centers[0];
  const centerNodes = data.servers.filter(s => s.center_id === center.id);
  const [sigLabel, sigTone] = gridSignalInfo[center.grid_signal] || ["常规", "gray"];
  const filters = `<div class="table-tools">
    <select id="topo-zone" class="control" aria-label="安全分区筛选">
      ${selectOption("", "全部安全分区", state.topoZone || "")}
      ${["III区", "IV区", "V区", "互联网"].map(z => selectOption(z, z, state.topoZone || "")).join("")}
    </select>
    <select id="topo-biz" class="control" aria-label="业务系统筛选">
      ${selectOption("", "全部核心业务", state.topoBiz || "")}
      ${topo.businesses.map(b => selectOption(b.name, `${b.name}（${b.security_zone}）`, state.topoBiz || "")).join("")}
    </select></div>`;
  const bizList = topo.businesses.filter(b => b.allocations[center.id] !== undefined).map(b =>
    `<div class="biz-chip"><span>${e(b.name)} <small>${e(b.security_zone)}</small></span><strong>${Math.round(b.allocations[center.id])}%</strong></div>`
  ).join("");
  const nodeItems = centerNodes.length ? centerNodes.map(s => `
    <div class="topo-node-row">
      <div><strong>${e(s.name)}</strong><small>${e(s.address)} · ${e(s.security_zone)} · ${e(chipLabels[s.chip_arch] || s.chip_arch)}</small></div>
      <div class="actions">
        ${badgeFor(s.status)}
        ${!data.demo && s.collector === "ssh" && s.collector_fingerprint ? button("SSH", "open-terminal", { key: s.id, symbol: "terminal" }) : ""}
        ${button("详情", "server", { key: s.id })}
      </div>
    </div>`).join("")
    : empty("当前中心暂无实测节点，可在「服务器资产」中将节点归属调整至此中心。");
  return heading("topology", button("刷新拓扑", "refresh", { symbol: "refresh" }) +
      `<a class="btn primary" href="#dispatch">${icon("bolt", 15)}发起跨中心调度</a>`) +
    `<div class="topo-layout">
      ${panel("「3+1+X」广域算力网络拓扑", "点击三大核心中心（棠下 / 基地 / 贵州）或业务标签可交互下钻查看详情",
        `<div class="topo-stage">${renderTopologySvg(topo, center.id, state.topoZone, state.topoBiz)}</div>`, filters)}
      <div class="topo-side">
        <section class="panel tile-panel section">
          <div class="cluster-header">${tile("network", "blue")}<div><h3>${e(center.name)}</h3><small class="muted-text">${e(center.region)} · 支持 ${e(center.zones.join(" / "))}</small></div>${badge(sigLabel, sigTone)}</div>
          <div class="detail-list" style="margin:12px 0">
            <div><small>综合负载 / CPU</small><strong>${center.composite_load}%</strong> / ${center.avg_cpu}%</div>
            <div><small>智算 GPU / 内存</small>${center.avg_gpu != null ? `<strong>${center.avg_gpu}%</strong>` : "—"} / ${center.avg_memory}%</div>
            <div><small>绿电占比 / PUE</small><strong class="good">${Math.round(center.green_ratio)}%</strong> / ${center.pue.toFixed(2)}</div>
            <div><small>综合电价 / 国产化率</small>¥${center.elec_price.toFixed(2)}/kWh · ${center.domestic_ratio}%</div>
            <div><small>纳管规划规模</small>${center.cpu_nodes.toLocaleString()} 通算 · ${center.gpu_pflops}P 智算</div>
            <div><small>机房功耗负载</small>${Math.round(center.power_used_kw)} / ${Math.round(center.power_cap_kw)} kW</div>
          </div>
          <div class="actions">
            ${button("调整电算状态", "edit-center", { key: center.id, symbol: "bolt" })}
            ${button("从此中心迁出调度", "quick-dispatch", { key: center.id, type: "primary", symbol: "arrow" })}
          </div>
        </section>
        <section class="panel tile-panel section">
          <h3>${tile("layers")}承载核心业务权重</h3>
          <div class="biz-grid">${bizList || empty("暂无业务权重")}</div>
        </section>
        <section class="panel tile-panel">
          <h3>${tile("server", "gray")}中心实测接入节点（${centerNodes.length}）</h3>
          <div class="topo-nodes">${nodeItems}</div>
        </section>
      </div>
    </div>`;
}

function dispatchPage(data, state) {
  const topo = state.topology;
  if (!topo) return heading("dispatch") + panel("跨中心智能调度", "", empty("正在加载调度态势…"));
  const centerCards = `<div class="panels">${topo.centers.map(c => {
    const [sigLabel, sigTone] = gridSignalInfo[c.grid_signal] || ["常规", "gray"];
    return `<section class="panel tile-panel">
      <div class="cluster-header">${tile("network", c.grid_signal === "valley_filling" ? "green" : c.grid_signal === "peak_shaving" ? "amber" : "")}
        <h3>${e(c.name)}</h3>${badge(sigLabel, sigTone)}</div>
      <p>综合负载 <strong>${c.composite_load}%</strong> · 绿电 <strong>${Math.round(c.green_ratio)}%</strong> · PUE <strong>${c.pue.toFixed(2)}</strong> · 电价 ¥${c.elec_price.toFixed(2)}</p>
      <div class="horizontal"><small class="muted-text">支持分区：${e(c.zones.join(" / "))}</small>
        ${button("调整电算参数", "edit-center", { key: c.id })}</div></section>`;
  }).join("")}</div>`;

  const form = state.dispatchForm || { business: "", source_center: "", strategy: "balanced", shift_pct: 25 };
  const recs = state.dispatchRecs || [];
  const recCards = recs.length ? `<div class="dispatch-cards">${recs.map((plan, idx) => `
    <article class="dispatch-card ${idx === 0 ? "best" : ""}">
      <div class="dispatch-top">
        <div>
          ${idx === 0 ? badge("最优推荐", "ok") : badge(`备选 #${idx + 1}`, "info")}
          <strong>${e(plan.business)}</strong>
          <span class="pill gray">${e(plan.security_zone)} 合规</span>
        </div>
        <span class="dispatch-score">决策评分 <b>${plan.score}</b></span>
      </div>
      <div class="dispatch-route">${e(plan.source_name)} → ${e(plan.target_name)} · 建议迁移 <strong>${plan.shift_pct}%</strong> 流量/负载</div>
      <div class="dispatch-metrics">
        <span>源中心负载 <b>${plan.impact.source_load_before}% → ${plan.impact.source_load_after}%</b></span>
        <span>目标中心负载 <b>${plan.impact.target_load_before}% → ${plan.impact.target_load_after}%</b></span>
        <span>绿电增益 <b class="${plan.impact.green_gain_pct >= 0 ? "good" : ""}">${plan.impact.green_gain_pct >= 0 ? "+" : ""}${plan.impact.green_gain_pct}%</b></span>
        <span>能耗电费降幅 <b>${plan.impact.energy_saving_pct >= 0 ? "-" : "+"}${Math.abs(plan.impact.energy_saving_pct)}%</b></span>
        <span>广域时延变化 <b>+${plan.impact.latency_delta_ms} ms</b>（链路 ${plan.impact.link_rtt_ms}ms）</span>
      </div>
      <p class="dispatch-rationale">${e(plan.rationale)}</p>
      <div class="form-actions">
        ${button("审批并执行调度", "exec-dispatch", { key: String(idx), type: idx === 0 ? "primary" : "", symbol: "bolt" })}
      </div>
    </article>`).join("")}</div>` : empty("点击「计算最优选路方案」，系统将综合算力负载、安全分区边界、广域时延与电算绿电指标生成最优跨中心调度建议。");

  const bizRows = table(["核心业务", "安全分区", "棠下权重", "基地权重", "贵州权重"], topo.businesses.map(b => [
    `<strong>${e(b.name)}</strong>`, badge(b.security_zone, "info"),
    b.allocations.tangxia !== undefined ? `${b.allocations.tangxia}%` : "—",
    b.allocations.jidi !== undefined ? `${b.allocations.jidi}%` : "—",
    b.allocations.guizhou !== undefined ? `${b.allocations.guizhou}%` : "—（分区不承接）",
  ]), "暂无业务分配");

  const historyRows = table(["时间", "业务 / 分区", "调度路径", "迁移比例", "评分", "状态", "执行人", "操作"],
    (topo.dispatches || []).map(d => [
      date(d.created), `<strong>${e(d.business)}</strong> · ${e(d.security_zone)}`,
      `${e(centerLabels[d.source_center] || d.source_center)} → ${e(centerLabels[d.target_center] || d.target_center)}`,
      `${d.shift_pct}%`, d.score,
      d.status === "completed" ? badge("已生效", "ok") : badge("已回滚", "warn"),
      e(d.actor || "系统"),
      d.status === "completed" ? button("一键回滚", "rollback-dispatch", { key: d.id, type: "danger" }) : "—",
    ]), "暂无跨中心调度记录");

  return heading("dispatch", `<a class="btn" href="#topology">${icon("network", 15)}查看拓扑</a>` +
      `<a class="btn primary" href="#agent">${icon("sparkles", 15)}算网智能体</a>`) +
    centerCards +
    `<section class="panel section">
      <div class="panel-head"><div><h2>多目标智能选路与电算协同决策</h2><p>自动校验安全分区隔离（如 V区仅在棠下与基地间调度），综合算力余量、链路 RTT、PUE、绿电占比和电网削峰填谷信号评分选路。</p></div></div>
      <div class="settings-body">
        <form id="dispatch-form" class="dispatch-controls">
          <label>目标业务<select class="control" name="business">
            ${selectOption("", "全部核心业务", form.business)}
            ${topo.businesses.map(b => selectOption(b.name, `${b.name}（${b.security_zone}）`, form.business)).join("")}
          </select></label>
          <label>迁出中心<select class="control" name="source_center">
            ${selectOption("", "自动识别热点中心", form.source_center)}
            ${Object.entries(centerLabels).map(([k, v]) => selectOption(k, v, form.source_center)).join("")}
          </select></label>
          <label>优化策略<select class="control" name="strategy">
            ${Object.entries(strategyLabels).map(([k, v]) => selectOption(k, v, form.strategy)).join("")}
          </select></label>
          <label>迁移比例（%）<input class="control" name="shift_pct" type="number" min="5" max="50" step="5" value="${e(form.shift_pct)}"></label>
          <button type="submit" class="btn primary">${icon("bolt", 15)}计算最优选路方案</button>
        </form>
        <div id="dispatch-results">${recCards}</div>
      </div>
    </section>` +
    `<div class="middle">${panel("业务跨中心流量权重", "执行或回滚调度后实时更新并联动全景拓扑", bizRows)}
      ${panel("广域骨干链路状态", "棠下 · 基地 · 贵州 互联时延与带宽占用", table(["链路", "带宽", "利用率", "RTT 时延", "丢包"],
        topo.links.map(l => [
          `<strong>${e(centerLabels[l.source_id])} ↔ ${e(centerLabels[l.target_id])}</strong>`,
          `${l.bandwidth_gbps}G`, `${Math.round(l.utilization)}%`, `${l.rtt_ms} ms`, `${l.loss_pct}%`,
        ]), "暂无链路"))}</div>` +
    panel("跨中心调度执行历史", "全流程审计留痕，支持异常一键回滚至调度前配比", historyRows);
}

function agentPage(data, state) {
  const res = state.agentResult;
  const presets = [
    "对当前「3+1+X」算力网络做全局态势研判，并给出电算协同调度建议。",
    "如果广东电网发布削峰响应指令，应该把哪些业务向贵州绿电中心迁移？",
    "未来两小时有哪些节点存在算力越限风险？如何提前处置？",
    "95598 与电网管理平台当前的跨中心分布是否均衡？",
  ];
  const resultHtml = state.agentLoading
    ? empty("算网智能体正在综合拓扑负载、电算绿电指标与态势预测进行研判…")
    : !res
      ? empty("点击上方「一键全局研判」或输入自然语言问题，智能体将基于实时算网数据生成研判报告与可执行决策卡片。")
      : `<div class="agent-answer-box">
          <div class="agent-meta">
            <span class="pill ${res.source === "ai" ? "ok" : "info"}">${e(res.source === "ai" ? `大模型引擎 · ${res.model}` : res.model)}</span>
            <span class="pill ${res.health_score >= 85 ? "ok" : res.health_score >= 70 ? "warn" : "bad"}">算网健康度 ${res.health_score} 分</span>
            ${res.notice ? `<span class="muted-text">${e(res.notice)}</span>` : ""}
          </div>
          <div class="agent-text">${e(res.answer)}</div>
          ${res.actions?.length ? `<h3 class="agent-sub">可执行决策建议（人工确认后下发）</h3>
            <div class="agent-actions">${res.actions.map((act, idx) => `
              <div class="agent-action-card">
                <div><strong>${e(act.title)}</strong><p>${e(act.summary)}</p></div>
                ${button(act.kind === "dispatch" ? "审批并执行调度" : "立即执行", "agent-action", {
                  key: String(idx), type: idx === 0 ? "primary" : "", symbol: act.kind === "dispatch" ? "bolt" : "file",
                })}
              </div>`).join("")}</div>` : ""}
        </div>`;

  return heading("agent", button("一键全局研判", "agent-run", { type: "primary", symbol: "sparkles" }) +
      `<a class="btn" href="#dispatch">${icon("bolt", 15)}跨中心调度</a>`) +
    `<section class="panel section">
      <div class="panel-head">
        <div><h2>分布式算力网络智能体</h2><p>融合实时监控、态势超前预测、安全分区约束与电算绿电指标，提供“自主感知 → 智能决策 → 审批可控执行”闭环。</p></div>
      </div>
      <div class="settings-body">
        <div class="model-picker-bar">
          <label>推理模型</label>
          <div id="agent-model-picker" class="model-picker-slot"></div>
          ${data.user?.role === "admin" ? '<a class="link" href="#ai">管理模型列表 →</a>' : ""}
        </div>
        <div class="preset-chips">${presets.map(p => `<button type="button" class="chip-btn" data-do="agent-preset" data-key="${e(p)}">${e(p)}</button>`).join("")}</div>
        <form id="agent-form" class="agent-input-row">
          <input class="control" name="question" maxlength="500" placeholder="输入运调问题，例如：当前如何做电算协同削峰？" value="${e(state.agentQuestion || "")}">
          <button type="submit" class="btn primary">${icon("sparkles", 15)}询问智能体</button>
        </form>
        <div id="agent-output">${resultHtml}</div>
      </div>
    </section>`;
}

export function pageContent(page,data,state) {
  if (page === "overview") return overview(data,state);
  if (page === "topology") return topologyPage(data,state);
  if (page === "dispatch") return dispatchPage(data,state);
  if (page === "agent") return agentPage(data,state);
  if (page === "servers") return heading(page,button("登记服务器","add-server",{symbol:"add",type:"primary"})) + servers(data,state.filter);
  if (page === "ai") return aiPage(data,state);
  if (page === "users") return usersPage(data,state);
  return {alerts,reports,clusters,audit,settings}[page](data);
}
