# 观澜运维

自托管的服务器监控和运维控制台。支持 Windows、Linux 本机指标采集，Linux 控制台可通过 HAProxy Runtime API 管理业务集群接流。Web 前端由 Python 服务直接提供。

## 启动真实数据模式

需要 Python 3.11+。在项目目录运行 Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
.\.venv\Scripts\python.exe -m opsconsole
```

Linux 使用 `python3 -m venv .venv`、`.venv/bin/python -m pip install -r requirements.txt`、`cp .env.example .env`、`.venv/bin/python -m opsconsole`。

访问 http://127.0.0.1:8000，使用本机初始账密 `admin / 123456` 登录。可在 `.env` 中修改 `OPS_ADMIN_USERNAME` 和 `OPS_ADMIN_PASSWORD`，重启后生效。也可用 `--demo --port 8001` 打开本机样例模式。真实和样例模式各有独立的 SQLite 数据库，模式不符时拒绝启动。

## 接入真实服务器

### 免安装远程采集

1. 在 **服务器资产 → 登记服务器** 填写主机名或 IP、登录账号和密码。Linux 选择 SSH（默认端口 22），Windows 选择 WinRM HTTPS（默认端口 5986）。已有资产可从详情选择 **设为远程采集**。
2. 点击 **测试连接**。Linux 首次连接时，核对弹窗里 SSH 主机指纹，例如用服务器管理员提供的 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` 结果。使用实际协商的主机密钥对应的公钥。Windows 使用可受信任且与地址匹配的证书，内网签发机构可通过 `OPS_WINRM_CA` 指定 CA 证书包。
3. 点击 **连接并登记** 或 **连接并保存**。控制台保存首条采样，随后约每 30 秒采集一次。账号或密码变更时，在详情使用 **更新远程凭据**。连接错误可在资产详情查看。

目标服务器只需启用并允许控制台访问相应的管理服务。Linux SSH 巡检账号需要能用密码登录并读取 `/proc` 和根盘使用率。Windows 需要配置 WinRM HTTPS 和 NTLM 支持，并给账号授予远程会话及 CIM 指标读取权限。Windows 磁盘指标基于系统盘。

凭据在 SQLite 中加密保存。控制台默认在数据库旁生成 `.remote.key` 密钥文件，也可通过 `OPS_REMOTE_KEY` 配置 Fernet 密钥。部署时限制数据库及密钥的权限，并分别备份。远程访问控制台时通过 HTTPS 输入凭据。样例模式通过「运行模拟」展示演示指标。

### 网页 SSH 运维终端

在真实控制台打开 **服务器资产 → ··· → SSH 终端**。终端使用该资产已验证的主机指纹和已保存的 SSH 账号。账号在服务器上的权限决定可以执行的操作。打开和关闭会话会写入操作审计。通过 HTTPS 反向代理访问控制台时，代理需转发 WebSocket 升级请求并保留来源主机名。

在终端里按 **Ctrl+K** 可以问命令。选中几行终端输出，点 **分析选中输出**，可以编辑将提交的片段。助手返回的只读命令可通过 **填入终端** 插入，按回车后执行。

默认使用本地排障规则。设置控制台的 `OPS_AI_API_KEY` 后重启，即可启用 OpenAI 模型分析。`OPS_AI_MODEL` 默认是 `gpt-4.1-mini`。模型接收提交的问题和选中输出，发送前可在面板里编辑内容。

### 采集端主动上报

需要使用主动上报时，登记资产时把采集方式切换为 **采集端上报**。

1. 在 **服务器资产 → 登记服务器** 输名称、IP 或主机名，复制一次性显示的采集令牌。
2. 把此项目部署到目标服务器，安装采集端依赖 `psutil==7.1.3` 和 `python-dotenv==1.2.2`。配置 `OPS_AGENT_TOKEN` 以及 `OPS_URL`，远程地址用 HTTPS。
3. 用 `python -m opsconsole.agent --once` 验证上报，确认在线后去掉 `--once` 持续运行。默认 15 秒采样一次。通过 `--disk` 指定监控盘符或挂载点，可多次指定，取最大使用率。Linux 可参考 `deploy/ops-agent.service` 交给 systemd 管理，Windows 可交给 Windows 服务包装器或任务计划。采集账号需要能访问所选磁盘。
4. 在 **告警中心** 配置 CPU、内存、磁盘或采集离线规则。支持持续超阈值、确认、恢复和维护期暂停新告警。持续告警需要采集到覆盖指定时长的新指标。
5. 在 **巡检报告** 生成并下载 Excel（`.xlsx`），其中包含节点状态汇总和指标明细。健康节点为采集在线且无活动告警的节点，维护中、离线和待接入等状态单独统计。每份报告保存生成时的快照。

## 接入邮件或企业微信

在服务端配置 `.env.example` 中相应的 SMTP 或 `OPS_WECOM_KEY` 环境变量并重启。企业微信使用群机器人 webhook URL 的 `key`。告警规则可选择单个渠道、两个渠道或仅站内。在 **通知设置** 发送测试消息并查看结果。邮件服务或企业微信返回成功时，页面标记“渠道已接收”。发生发送超时等结果不明确的情况时显示“待核对”。请使用真实收件箱或群消息完成上线验收。

## 接入 HAProxy 集群

此处的“扩容”是把已部署同一应用、通过健康检查的候选服务器加入既有负载均衡流量池。控制台不分发程序、迁移数据或组建数据库集群。

1. 在 HAProxy 中配置真实的应用健康路径和现有节点。为候选服务器预留启用主动健康检查的 `disabled` 槽位。示例使用 HTTP 200 健康检查。
2. 使用本机 Unix 套接字管理 HAProxy。参照 [HAProxy 示例](deploy/haproxy.example.cfg) 与 [集群清单](deploy/clusters.example.json)，将清单里的每个资产地址绑定到对应的槽位。控制台核对 HAProxy 槽位的 IP 或主机名。采用单 HAProxy 进程，每个受管后端的清单须覆盖全部服务器槽位。受管后端应禁用会让排空节点继续接收新请求的粘滞路由配置。
3. 设置 `OPS_CLUSTERS_FILE` 并重启控制台。给予其服务账号套接字读写权限，以及状态文件所在目录的写权限。开启 `load-server-state-from-file` 并设置同一个状态文件，可在 HAProxy 重启后恢复节点状态。上线前用低流量测试集群验证角色、端口、状态文件权限和 HAProxy 重启行为。
4. 在 **集群管理 → 查看与调配** 操作。扩容候选须在线，且 CPU、内存、磁盘均低于 75%。扩容先进入不接受常规新流量的 DRAIN 状态并等待主动健康检查。移出先停止常规新流量并排空现有会话，最低健康接流数不足时拒绝。验证失败时尝试恢复原状态，回退失败显示待人工核对。应避免同时通过其他工具变更受管槽位。

## 常驻部署

- 控制台使用单实例和本地 SQLite。默认只监听回环地址。通过有证书的 HTTPS 反向代理对内提供服务，设置 `OPS_SECURE_COOKIE=1` 并配置至少 16 字符的管理员密码。代理仅转发预期域名，建议对 API 请求限制为 16 KB。采集令牌每台独立，可轮换。审计记录当前单一管理员账号的操作事件。
- Linux 可参考 `deploy/opsconsole.service` 背景运行。部署前创建对应的专用服务账号和目录，限制环境变量文件、数据库、代理管理套接字与状态目录的访问。
- SQLite 默认保存 14 天原始指标，可通过 `OPS_METRICS_DAYS` 调整。报告、告警、审计、操作历史持久化。服务运行期间请使用 SQLite 在线备份接口备份，或先停服务再备份数据库和配置。

## 验证

```text
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
python -m tests.agent_check
python -m tests.haproxy_check --haproxy /usr/sbin/haproxy
postman collection run postman/collections/opsconsole
```

HAProxy 验证需要 Linux 和 HAProxy，在临时目录使用回环端口运行独立实例。Postman 默认访问本机 8000 端口，可通过 `--env-var base_url=http://127.0.0.1:8001` 检查样例实例。另见 [HTTP 接口](deploy/API.md)。

