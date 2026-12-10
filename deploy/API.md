# 运维平台 API

同源浏览器使用 HttpOnly 会话。控制台的写请求带 `X-Ops-Action: 1`。采集接口使用单台服务器的 Bearer Token。所有 JSON 写操作校验输入，错误在 `detail` 返回，状态冲突用 409。

| 方法和路径 | 请求和结果 |
| --- | --- |
| GET /api/health | 进程及数据库探活 |
| GET /api/session | 会话状态、数据模式 |
| POST /api/login、POST /api/logout | 登录提交 `{username,password}`。认证成功设置会话 Cookie，账号或密码不匹配时返回 401。退出撤销当前会话 |
| GET /api/overview | 节点最新指标、集群、规则、告警、报告、审计及渠道状态 |
| GET /api/trends?hours=24&server_id=... | 按时间桶返回 CPU、内存、磁盘历史均值，允许指定节点 |
| POST /api/servers | 登记 `{name,address,role,zone,remote?}`。提供 remote 时测试并启用远程采集，省略时一次性返回采集令牌 |
| POST /api/servers/connection-test | 测试 `{address,remote}`，成功返回指标及 `simulated`。首次 SSH 连接返回待核对的指纹，密码在指纹匹配后才用于认证 |
| PUT /api/servers/{id}/collector | 提交 `{remote}`，测试并启用或更新远程采集 |
| DELETE /api/servers/{id} | 删除资产，返回 `{ok:true}`。停止采集和告警，保留历史记录，释放登记地址。节点有调配任务、仍在集群接流或无法确认备用状态时返回 409 |
| POST /api/servers/{id}/token | 轮换采集令牌 |
| PUT /api/servers/{id}/maintenance | 设置 `{minutes}`，0 退出维护 |
| POST /api/metrics | 采集端提交 `{cpu,memory,disk,rx_bps,tx_bps,uptime,hostname,platform}`，以服务器接收时间为准 |
| POST /api/rules | 创建 `{name,metric,threshold,duration,channels,enabled}`，支持 cpu、memory、disk、offline。控制台新建时显式提交 `enabled:false` |
| PUT /api/rules/{id} | 更新规则、通知渠道和启用状态 |
| PUT /api/rules/{id}/status | 使用 `{enabled}` 单独设置规则的启用状态，返回 `{id,enabled}` |
| POST /api/alerts/{id}/ack | 确认告警 |
| POST /api/channels/{channel}/test | 排队发送真实渠道测试消息，delivery 记录展示进度 |
| POST /api/reports | 保存当前巡检快照，返回节点总数、健康数和分类计数 `counts` |
| GET /api/reports/{id}/xlsx | 下载巡检快照的 Excel 工作簿，支持既有报告 |
| GET /api/reports/{id}/csv | 下载历史巡检快照，UTF-8 BOM |
| GET /api/clusters/{id}/candidates | 查看候选节点、负载、可操作状态 |
| POST /api/clusters/{id}/operations | 提交 `{server_id,action}`，action 为 add 或 remove |
| GET /api/operations/{id} | 查询执行、验证、回退结果 |
| WS /api/servers/{id}/terminal | 使用真实模式的同源会话打开已登记 SSH 资产的交互终端 |
| GET /api/servers/{id}/terminal-assistant | 返回此 SSH 资产的助手模式 `{source,model}`，值为 `local` 或 `ai` |
| POST /api/servers/{id}/terminal-assistant | 提交 `{mode,question,output,use_model}`。使用 `command` 问命令或 `analysis` 分析选中的终端输出。启用 `use_model` 时使用已配置的模型。返回 `{source,answer,suggestions}`，每条建议含 `command` 和 `description` |
| GET /api/settings/ai、PUT /api/settings/ai | 仅管理员。读取或更新终端 AI 助手配置 `{enabled,provider,base_url,model,api_key?,clear_api_key?}`，支持 `openai_compatible` 与 `openai_responses`，API Key 加密存储且永不回显明文 |
| POST /api/settings/ai/test | 仅管理员。测试模型接口连通性与凭据，支持使用刚填写或已保存的 API Key |
| GET /api/users、POST /api/users | 仅管理员。查询平台账号或新建 `{username,display_name,role,password,enabled}`（角色支持 `admin` / `operator`） |
| PUT /api/users/{id}、DELETE /api/users/{id} | 仅管理员。修改显示名称、角色、启停状态、重置密码或删除账号（变更密码/角色/停用会立即吊销其会话；主管理员由 `.env` 管理不可改删） |
| PUT /api/account/password | 非主管理员用户修改自身登录密码 `{current_password,new_password}` |

助手接口使用真实模式管理员会话。建议来自只读 Linux 运维命令清单。配置模型后，仅提交的问题及编辑后的选中文本会发给模型。上游服务异常时使用本地排障规则，并返回 `source=local` 和提示信息。

终端 WebSocket 使用二进制帧传递输入和输出。客户端使用 JSON `{"type":"resize","cols":100,"rows":28}` 调整终端大小。服务端以 JSON `{"type":"ready","message":"…"}`、`{"type":"error","message":"…"}` 或 `{"type":"exit","message":"…"}` 报告会话状态。退出控制台、凭据配置变更或资产删除后，已打开会话会关闭。

样例模式下，远程采集相关写请求使用 `X-Ops-Simulation: 1` 显式选择模拟。真实模式拒绝带该请求头的远程采集请求。

`remote` 包含 `method`（ssh 或 winrm）、`username`、`password`，以及可选的 `port` 和 `fingerprint`。默认端口分别为 22 和 5986。首次 SSH 连接返回 409，`detail` 中含 `code: ssh_fingerprint_required`、`fingerprint` 与 `message`。已确认的指纹不匹配时返回 `ssh_fingerprint_changed`。连接测试失败返回 502。日志、响应和巡检快照均不含用户名、密码或其密文。

