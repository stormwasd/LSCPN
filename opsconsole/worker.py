import json
import logging
import smtplib
import threading
import time

from .integrations import HAProxy, IntegrationError, resolve_notification_config, send
from .remote import RemoteError, collect
from .store import audit, now

LOG = logging.getLogger("opsconsole")


def integration_message(exc):
    if isinstance(exc, IntegrationError):
        return str(exc)
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"SMTP 服务器返回 {exc.smtp_code}"
    if isinstance(exc, TimeoutError):
        return "连接或响应超时"
    if isinstance(exc, FileNotFoundError):
        return "找不到 HAProxy 管理套接字或状态目录"
    if isinstance(exc, PermissionError):
        return "集成服务访问权限不足"
    return f"集成操作失败（{type(exc).__name__}）"


class Worker:
    collection_interval = 30

    def __init__(self, store, vault=None):
        self.store = store
        self.vault = vault
        self.stop = threading.Event()
        self.threads = []

    def start(self):
        with self.store.connect(write=True) as db:
            db.execute("""UPDATE operations SET phase='rollback',detail='控制台在验证完成前重启'
                          WHERE status='running' AND phase='applying'""")
            db.execute("UPDATE operations SET status='queued' WHERE status='running'")
            db.execute("""UPDATE deliveries SET status='uncertain', error='发送中断，请核对渠道是否已收到',
                          updated=? WHERE status='sending'""", (now(),))
        handlers = [self.reconcile, self.operations, self.deliveries]
        if self.vault:
            handlers.extend([self.collect_remote] * 4)
        for handler in handlers:
            thread = threading.Thread(target=self.loop, args=(handler,), daemon=True)
            self.threads.append(thread)
            thread.start()

    def close(self):
        self.stop.set()
        for thread in self.threads:
            thread.join(timeout=12)

    def loop(self, handler):
        while not self.stop.is_set():
            try:
                delay = handler()
            except Exception:
                LOG.exception("Background process failed: %s", handler.__name__)
                delay = 5
            self.stop.wait(delay)

    def reconcile(self):
        with self.store.connect(write=True) as db:
            if self.store.settings.demo:
                db.execute("""UPDATE servers SET observed=? WHERE id GLOB 'demo-*' AND id!='demo-11'
                              AND id NOT IN (SELECT server_id FROM remote_collectors)""", (now(),))
            else:
                self.store.evaluate(db)
        if getattr(self, "next_retention", 0) < now():
            self.store.retention()
            self.next_retention = now() + 3600
        if not self.store.settings.demo:
            for cfg in self.store.settings.clusters:
                self.sync_cluster(cfg)
        return 10

    def collect_remote(self):
        with self.store.connect() as db:
            due = db.execute("SELECT 1 FROM remote_collectors WHERE next_at<=? LIMIT 1", (now(),)).fetchone()
        if not due:
            return 2
        with self.store.connect(write=True) as db:
            task = db.execute("""SELECT remote_collectors.*,servers.address FROM remote_collectors
                                 JOIN servers ON servers.id=server_id WHERE next_at<=?
                                 ORDER BY next_at LIMIT 1""", (now(),)).fetchone()
            if not task:
                return 2
            key, version = task["server_id"], task["version"]
            db.execute("UPDATE remote_collectors SET next_at=? WHERE server_id=?", (now() + 120, key))

        sample, error = None, None
        try:
            if self.store.settings.demo:
                username, password = "", ""
            else:
                username, password = self.vault.open(key, task["credentials"])
            sample = collect(self.store.settings, task["method"], task["address"], task["port"],
                             username, password, task["fingerprint"])
        except RemoteError as exc:
            error = str(exc)
        except Exception as exc:
            LOG.warning("Remote capture failed for %s (%s)", key, type(exc).__name__)
            error = "远程采集失败，请重试连接测试"

        if self.stop.is_set():
            return 0
        at = now()
        with self.store.connect(write=True) as db:
            changed = db.execute("""UPDATE remote_collectors SET error=?,next_at=?
                                    WHERE server_id=? AND version=?""",
                                 (error, at + (180 if error else self.collection_interval), key, version)).rowcount
            if changed and sample:
                row = db.execute("SELECT id,observed FROM servers WHERE id=?", (key,)).fetchone()
                self.store.record_sample(db, row, sample, at)
        return 0

    def sync_cluster(self, cfg):
        try:
            current = {key: value.state for key, value in HAProxy(cfg).read(verify_mapping=True).items()}
            status = json.dumps(current)
            with self.store.connect(write=True) as db:
                db.execute("""INSERT OR REPLACE INTO cluster_status(id,states,updated,error)
                              VALUES(?,?,?,NULL)""", (cfg["id"], status, now()))
        except Exception as exc:
            with self.store.connect(write=True) as db:
                db.execute("""INSERT INTO cluster_status VALUES(?,?,?,?)
                              ON CONFLICT(id) DO UPDATE SET error=excluded.error""",
                           (cfg["id"], "{}", now(), integration_message(exc)))

    def deliveries(self):
        with self.store.connect(write=True) as db:
            row = db.execute("""SELECT * FROM deliveries WHERE status='queued' AND next_at<=?
                                ORDER BY next_at LIMIT 1""", (now(),)).fetchone()
            if not row:
                return 1
            attempts = row["attempts"] + 1
            db.execute("UPDATE deliveries SET status='sending',attempts=?,updated=? WHERE id=?",
                       (attempts, now(), row["id"]))
        status, error, next_at = "sent", None, now()
        try:
            with self.store.connect() as db:
                nrow = db.execute("SELECT * FROM notification_settings WHERE id=1").fetchone()
            cfg = resolve_notification_config(self.store.settings, nrow, self.vault) if nrow else self.store.settings
            send(cfg, row["channel"], row["title"], row["message"])
        except Exception as exc:
            status, error = "failed", integration_message(exc)
            # Timeout or disconnect can follow acceptance, so delivery is ambiguous.
            if isinstance(exc, (TimeoutError, smtplib.SMTPServerDisconnected)):
                status, error = "uncertain", "渠道未确认接收，请核对收件记录"
            if isinstance(exc, smtplib.SMTPConnectError) and 400 <= exc.smtp_code < 500 and attempts < 3:
                status, next_at = "queued", now() + 30 * attempts
        with self.store.connect(write=True) as db:
            db.execute("UPDATE deliveries SET status=?,error=?,next_at=?,updated=? WHERE id=?",
                       (status, error, next_at, now(), row["id"]))
        return 0

    def operations(self):
        with self.store.connect(write=True) as db:
            row = db.execute("""SELECT o.*, s.address,s.name FROM operations o
                                JOIN servers s ON s.id=o.server_id WHERE o.status='queued'
                                ORDER BY o.created LIMIT 1""").fetchone()
            if not row:
                return 1
            db.execute("UPDATE operations SET status='running',updated=? WHERE id=?", (now(), row["id"]))
        cfg = next((item for item in self.store.settings.clusters if item["id"] == row["cluster_id"]), None)
        if not cfg:
            self.finish(row, "attention" if row["phase"] != "queued" else "failed", "集群配置已变更")
        elif row["phase"] == "queued" and now() - row["created"] > 900:
            self.finish(row, "failed", "排队超过 15 分钟，请重新确认并提交")
        elif self.store.settings.demo:
            self.simulate(row, cfg)
        else:
            self.execute(row, cfg)
            self.sync_cluster(cfg)
        return 0

    def phase(self, row, phase, detail=""):
        with self.store.connect(write=True) as db:
            db.execute("UPDATE operations SET phase=?,detail=?,updated=? WHERE id=?",
                       (phase, detail, now(), row["id"]))

    def finish(self, row, status, detail):
        with self.store.connect(write=True) as db:
            self.finish_in(db, row, status, detail)

    def finish_in(self, db, row, status, detail):
        db.execute("UPDATE operations SET status=?,detail=?,updated=? WHERE id=?",
                   (status, detail, now(), row["id"]))
        label = {"success": "操作完成", "failed": "操作失败", "rolled_back": "操作已回退",
                 "attention": "操作需人工核对"}[status]
        audit(db, "operation", label, f'{row["name"]} · {detail}')

    def simulate(self, row, cfg):
        with self.store.connect(write=True) as db:
            record = db.execute("SELECT states FROM cluster_status WHERE id=?", (cfg["id"],)).fetchone()
            states = json.loads(record["states"])
            states[row["address"].casefold()] = "ready" if row["action"] == "add" else "standby"
            db.execute("UPDATE cluster_status SET states=?,updated=? WHERE id=?",
                       (json.dumps(states), now(), cfg["id"]))
            self.finish_in(db, row, "success", "样例集群状态已更新")

    def execute(self, row, cfg):
        balancer = HAProxy(cfg)
        key = row["address"].casefold()
        add = row["action"] == "add"
        phase = row["phase"]
        if key not in cfg["slots"]:
            self.finish(row, "attention" if phase != "queued" else "failed", "目标节点已移出集群清单")
            return

        def wait_for(predicate):
            deadline = time.monotonic() + int(cfg.get("verify_seconds", 25))
            while True:
                info = balancer.read()
                if predicate(info):
                    return
                if time.monotonic() >= deadline:
                    raise IntegrationError("健康检查或连接排空超时")
                if self.stop.wait(0.75):
                    raise InterruptedError

        def enough(info):
            return sum(server.state == "ready" for address, server in info.items() if address != key) >= int(
                cfg.get("min_members", 1))

        def rollback(reason):
            try:
                balancer.read(verify_mapping=True)
                balancer.set(key, "maint" if add else "ready")
                wait_for(lambda info: info[key].state == ("standby" if add else "ready"))
                balancer.persist()
                self.finish(row, "rolled_back", reason + "，已恢复原状态")
            except InterruptedError:
                return
            except Exception as exc:
                self.finish(row, "attention", reason + "，回退未确认：" + integration_message(exc))

        if phase == "rollback":
            rollback(row["detail"])
            return
        try:
            current = balancer.read(verify_mapping=True)
            if phase == "queued":
                if add:
                    with self.store.connect() as db:
                        server = db.execute("SELECT * FROM servers WHERE id=?", (row["server_id"],)).fetchone()
                    if (self.store.server_status(server, now()) != "online" or
                            max(server["cpu"], server["memory"], server["disk"]) >= 75):
                        raise IntegrationError("候选节点需在线且 CPU、内存、磁盘均低于 75%")
                    if current[key].state != "standby":
                        raise IntegrationError("候选节点须处于 HAProxy 备用状态")
                elif current[key].state != "ready" or not enough(current):
                    raise IntegrationError("移出需要目标健康，且其余健康节点达到最低数量")
                self.phase(row, "applying")
                phase = "applying"
            if add:
                if current[key].state != "ready":
                    # 退出 MAINT 后覆写运行状态，在 DRAIN 中等待主动检查重新标记健康。
                    balancer.set(key, "drain")
                    balancer.reset_health(key)
                    wait_for(lambda info: info[key].state == "drain" and info[key].checked)
                balancer.set(key, "ready")
                wait_for(lambda info: info[key].state == "ready")
            else:
                if current[key].state != "standby":
                    if not enough(current):
                        raise IntegrationError("其余健康节点低于最低数量")
                    balancer.set(key, "drain")
                    def drained(info):
                        if not enough(info):
                            raise IntegrationError("排空期间其余健康节点低于最低数量")
                        return info[key].state == "drain" and info[key].sessions == 0
                    wait_for(drained)
                    balancer.set(key, "maint")
                wait_for(lambda info: info[key].state == "standby" and enough(info))
            balancer.persist()
            self.finish(row, "success", "节点已通过健康检查并加入流量池" if add else "连接已排空，节点已移出流量池")
        except InterruptedError:
            return
        except Exception as exc:
            reason = integration_message(exc)
            if phase == "queued":
                self.finish(row, "failed", reason)
            else:
                self.phase(row, "rollback", reason)
                rollback(reason)

