import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS installation(mode TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS users(
    id TEXT PRIMARY KEY, username TEXT COLLATE NOCASE NOT NULL UNIQUE,
    display_name TEXT NOT NULL DEFAULT '', role TEXT NOT NULL CHECK(role IN ('admin','operator')),
    password_hash TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
    created INTEGER NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, expires INTEGER NOT NULL, user_id TEXT);
CREATE TABLE IF NOT EXISTS ai_settings(
    id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0,
    provider TEXT NOT NULL DEFAULT 'openai_compatible',
    base_url TEXT NOT NULL DEFAULT 'https://api.openai.com/v1',
    model TEXT NOT NULL DEFAULT 'gpt-4.1-mini',
    api_key BLOB, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_models(
    id TEXT PRIMARY KEY, name TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT 'openai_compatible',
    base_url TEXT NOT NULL, model TEXT NOT NULL,
    api_key BLOB, enabled INTEGER NOT NULL DEFAULT 1,
    is_default INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'unknown',
    latency_ms INTEGER, status_error TEXT, checked_at INTEGER,
    created INTEGER NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS notification_settings(
    id INTEGER PRIMARY KEY CHECK(id=1),
    email_override INTEGER NOT NULL DEFAULT 0,
    smtp_host TEXT NOT NULL DEFAULT '',
    smtp_port INTEGER NOT NULL DEFAULT 587,
    smtp_mode TEXT NOT NULL DEFAULT 'starttls',
    smtp_user TEXT NOT NULL DEFAULT '',
    smtp_password BLOB,
    smtp_from TEXT NOT NULL DEFAULT '',
    smtp_to TEXT NOT NULL DEFAULT '',
    wecom_override INTEGER NOT NULL DEFAULT 0,
    wecom_key BLOB,
    updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS servers(
    id TEXT PRIMARY KEY, name TEXT NOT NULL, address TEXT COLLATE NOCASE NOT NULL UNIQUE,
    role TEXT NOT NULL, zone TEXT NOT NULL, token TEXT NOT NULL UNIQUE,
    created INTEGER NOT NULL, maintenance INTEGER NOT NULL DEFAULT 0,
    observed INTEGER, hostname TEXT, platform TEXT, cpu REAL, memory REAL, disk REAL,
    rx_bps REAL, tx_bps REAL, uptime INTEGER,
    device_type TEXT NOT NULL DEFAULT 'cpu', chip_arch TEXT NOT NULL DEFAULT 'x86',
    center_id TEXT NOT NULL DEFAULT 'tangxia', security_zone TEXT NOT NULL DEFAULT 'IV区',
    business TEXT NOT NULL DEFAULT '电网管理平台',
    gpu_util REAL, gpu_mem REAL, power_w REAL, temp_c REAL, rtt_ms REAL
);
CREATE TABLE IF NOT EXISTS removed_servers(
    server_id TEXT PRIMARY KEY REFERENCES servers(id), address TEXT NOT NULL, removed INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS remote_collectors(
    server_id TEXT PRIMARY KEY REFERENCES servers(id), method TEXT NOT NULL, port INTEGER NOT NULL,
    credentials BLOB NOT NULL, fingerprint TEXT, version TEXT NOT NULL,
    next_at INTEGER NOT NULL, error TEXT
);
CREATE INDEX IF NOT EXISTS remote_collectors_due ON remote_collectors(next_at);
CREATE TABLE IF NOT EXISTS metrics(
    server_id TEXT NOT NULL REFERENCES servers(id), ts INTEGER NOT NULL,
    cpu REAL NOT NULL, memory REAL NOT NULL, disk REAL NOT NULL,
    PRIMARY KEY(server_id, ts)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS metrics_time ON metrics(ts);
CREATE TABLE IF NOT EXISTS rules(
    id TEXT PRIMARY KEY, name TEXT NOT NULL, metric TEXT NOT NULL, threshold REAL NOT NULL,
    duration INTEGER NOT NULL, channels TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS pending_conditions(
    rule_id TEXT NOT NULL REFERENCES rules(id), server_id TEXT NOT NULL REFERENCES servers(id),
    since INTEGER NOT NULL, PRIMARY KEY(rule_id, server_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS alerts(
    id TEXT PRIMARY KEY, rule_id TEXT NOT NULL REFERENCES rules(id),
    server_id TEXT NOT NULL REFERENCES servers(id), message TEXT NOT NULL,
    opened INTEGER NOT NULL, acknowledged INTEGER, resolved INTEGER, resolution TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS alert_open ON alerts(rule_id,server_id) WHERE resolved IS NULL;
CREATE TABLE IF NOT EXISTS deliveries(
    id TEXT PRIMARY KEY, alert_id TEXT, channel TEXT NOT NULL, title TEXT NOT NULL,
    message TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL, next_at INTEGER NOT NULL, updated INTEGER NOT NULL, error TEXT
);
CREATE INDEX IF NOT EXISTS delivery_queue ON deliveries(status,next_at);
CREATE TABLE IF NOT EXISTS reports(
    id TEXT PRIMARY KEY, created INTEGER NOT NULL, total INTEGER NOT NULL,
    healthy INTEGER NOT NULL, snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit(
    id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL,
    detail TEXT NOT NULL, actor TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS operations(
    id TEXT PRIMARY KEY, cluster_id TEXT NOT NULL, server_id TEXT NOT NULL REFERENCES servers(id),
    action TEXT NOT NULL, status TEXT NOT NULL, created INTEGER NOT NULL,
    updated INTEGER NOT NULL, phase TEXT NOT NULL DEFAULT 'queued', detail TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS cluster_operation ON operations(cluster_id)
    WHERE status IN ('queued','running');
CREATE UNIQUE INDEX IF NOT EXISTS server_operation ON operations(server_id)
    WHERE status IN ('queued','running');
CREATE TABLE IF NOT EXISTS cluster_status(
    id TEXT PRIMARY KEY, states TEXT NOT NULL, updated INTEGER NOT NULL, error TEXT
);
CREATE TABLE IF NOT EXISTS centers(
    id TEXT PRIMARY KEY, name TEXT NOT NULL, short_name TEXT NOT NULL, region TEXT NOT NULL,
    zones TEXT NOT NULL, pue REAL NOT NULL, green_ratio REAL NOT NULL, elec_price REAL NOT NULL,
    grid_signal TEXT NOT NULL DEFAULT 'normal', power_cap_kw REAL NOT NULL, power_used_kw REAL NOT NULL,
    cpu_nodes INTEGER NOT NULL DEFAULT 0, gpu_pflops REAL NOT NULL DEFAULT 0,
    net_devices INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS center_links(
    id TEXT PRIMARY KEY, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
    bandwidth_gbps REAL NOT NULL, utilization REAL NOT NULL, rtt_ms REAL NOT NULL,
    loss_pct REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'online', updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS business_allocations(
    id TEXT PRIMARY KEY, business TEXT NOT NULL, security_zone TEXT NOT NULL,
    center_id TEXT NOT NULL, weight REAL NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS dispatch_plans(
    id TEXT PRIMARY KEY, business TEXT NOT NULL, security_zone TEXT NOT NULL,
    source_center TEXT NOT NULL, target_center TEXT NOT NULL, shift_pct REAL NOT NULL,
    strategy TEXT NOT NULL, score REAL NOT NULL, status TEXT NOT NULL,
    before_weights TEXT NOT NULL, after_weights TEXT NOT NULL,
    metrics_impact TEXT NOT NULL, rationale TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL, updated INTEGER NOT NULL
);
"""


def now():
    return int(time.time())


def uid():
    return secrets.token_hex(10)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def hash_password(password):
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${derived.hex()}"


def verify_password(password, encoded):
    try:
        scheme, n, r, p, salt_hex, key_hex = encoded.split("$")
        if scheme != "scrypt":
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"), salt=bytes.fromhex(salt_hex),
            n=int(n), r=int(r), p=int(p), dklen=len(bytes.fromhex(key_hex)),
        )
    except (ValueError, TypeError):
        return False
    return secrets.compare_digest(derived, bytes.fromhex(key_hex))


def audit(db, kind, title, detail="", actor=""):
    db.execute("INSERT INTO audit(ts,kind,title,detail,actor) VALUES(?,?,?,?,?)",
               (now(), kind, title, detail, actor))


def many(cursor):
    return [dict(row) for row in cursor]


class Store:
    def __init__(self, settings):
        self.settings = settings
        self.path = settings.database.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            session_cols = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
            if "user_id" not in session_cols:
                db.execute("ALTER TABLE sessions ADD COLUMN user_id TEXT")
                db.execute("DELETE FROM sessions WHERE user_id IS NULL")
            audit_cols = {row[1] for row in db.execute("PRAGMA table_info(audit)")}
            if "actor" not in audit_cols:
                db.execute("ALTER TABLE audit ADD COLUMN actor TEXT NOT NULL DEFAULT ''")
            server_cols = {row[1] for row in db.execute("PRAGMA table_info(servers)")}
            for col, ddl in (
                ("device_type", "TEXT NOT NULL DEFAULT 'cpu'"),
                ("chip_arch", "TEXT NOT NULL DEFAULT 'x86'"),
                ("center_id", "TEXT NOT NULL DEFAULT 'tangxia'"),
                ("security_zone", "TEXT NOT NULL DEFAULT 'IV区'"),
                ("business", "TEXT NOT NULL DEFAULT '电网管理平台'"),
                ("gpu_util", "REAL"),
                ("gpu_mem", "REAL"),
                ("power_w", "REAL"),
                ("temp_c", "REAL"),
                ("rtt_ms", "REAL"),
            ):
                if col not in server_cols:
                    db.execute(f"ALTER TABLE servers ADD COLUMN {col} {ddl}")
            db.commit()
        with self.connect(write=True) as db:
            expected = "demo" if settings.demo else "live"
            db.execute("INSERT INTO installation SELECT ? WHERE NOT EXISTS(SELECT 1 FROM installation)", (expected,))
            mode = db.execute("SELECT mode FROM installation").fetchone()[0]
            if mode != expected:
                raise ValueError("数据库的数据模式与本次启动参数不一致")
            self._seed_topology(db)
            self._migrate_ai_models(db)
            if not settings.demo:
                self._sync_root_admin(db)

    def _migrate_ai_models(self, db):
        if db.execute("SELECT 1 FROM ai_models LIMIT 1").fetchone():
            return
        old = db.execute("SELECT * FROM ai_settings WHERE id=1").fetchone()
        if old is None:
            return
        at = old["updated"] or now()
        db.execute("""INSERT INTO ai_models
            (id,name,provider,base_url,model,api_key,enabled,is_default,status,created,updated)
            VALUES('default-model',?,?,?,?,?,?,1,'unknown',?,?)""",
            (old["model"] or "默认模型", old["provider"], old["base_url"], old["model"],
             old["api_key"], old["enabled"], at, at))

    def _seed_topology(self, db):
        if db.execute("SELECT 1 FROM centers LIMIT 1").fetchone():
            return
        at = now()
        centers = [
            ("tangxia", "棠下数据中心", "棠下", "广州天河", json.dumps(["III区", "IV区", "V区", "互联网"], ensure_ascii=False),
             1.38, 34.0, 0.86, "peak_shaving", 4200.0, 3180.0, 5200, 620.0, 1950, at),
            ("jidi", "基地数据中心", "基地", "广州南沙", json.dumps(["III区", "IV区", "V区", "互联网"], ensure_ascii=False),
             1.31, 46.0, 0.78, "normal", 4800.0, 2920.0, 4600, 540.0, 1680, at),
            ("guizhou", "贵州数据中心", "贵州", "贵安新区", json.dumps(["III区", "IV区", "互联网"], ensure_ascii=False),
             1.16, 88.0, 0.41, "valley_filling", 6500.0, 2680.0, 4200, 765.0, 1420, at),
        ]
        db.executemany("""INSERT INTO centers
            (id,name,short_name,region,zones,pue,green_ratio,elec_price,grid_signal,
             power_cap_kw,power_used_kw,cpu_nodes,gpu_pflops,net_devices,updated)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", centers)
        links = [
            ("tangxia-jidi", "tangxia", "jidi", 400.0, 48.0, 1.8, 0.00, "online", at),
            ("tangxia-guizhou", "tangxia", "guizhou", 200.0, 54.0, 14.6, 0.02, "online", at),
            ("jidi-guizhou", "jidi", "guizhou", 200.0, 36.0, 15.2, 0.01, "online", at),
        ]
        db.executemany("""INSERT INTO center_links
            (id,source_id,target_id,bandwidth_gbps,utilization,rtt_ms,loss_pct,status,updated)
            VALUES(?,?,?,?,?,?,?,?,?)""", links)
        allocations = [
            ("grid-tangxia", "电网管理平台", "IV区", "tangxia", 50.0, at),
            ("grid-jidi", "电网管理平台", "IV区", "jidi", 30.0, at),
            ("grid-guizhou", "电网管理平台", "IV区", "guizhou", 20.0, at),
            ("95598-tangxia", "95598", "IV区", "tangxia", 55.0, at),
            ("95598-jidi", "95598", "IV区", "jidi", 45.0, at),
            ("csg-tangxia", "南网在线", "V区", "tangxia", 55.0, at),
            ("csg-jidi", "南网在线", "V区", "jidi", 45.0, at),
            ("iot-tangxia", "统一物联网", "III区", "tangxia", 40.0, at),
            ("iot-jidi", "统一物联网", "III区", "jidi", 35.0, at),
            ("iot-guizhou", "统一物联网", "III区", "guizhou", 25.0, at),
        ]
        db.executemany("""INSERT INTO business_allocations(id,business,security_zone,center_id,weight,updated)
                          VALUES(?,?,?,?,?,?)""", allocations)

    def _sync_root_admin(self, db):
        at = now()
        root = db.execute("SELECT * FROM users WHERE id='root'").fetchone()
        conflict = db.execute("SELECT id FROM users WHERE username=? AND id!='root'",
                              (self.settings.username,)).fetchone()
        if conflict:
            raise ValueError(f"环境变量 OPS_ADMIN_USERNAME ({self.settings.username}) 与现有平台账号冲突")
        if root is None:
            db.execute("""INSERT INTO users(id,username,display_name,role,password_hash,enabled,created,updated)
                          VALUES('root',?,'运维管理员','admin',?,1,?,?)""",
                       (self.settings.username, hash_password(self.settings.password), at, at))
        else:
            changed_name = root["username"] != self.settings.username
            changed_pw = not verify_password(self.settings.password, root["password_hash"])
            if changed_name or changed_pw or root["role"] != "admin" or not root["enabled"]:
                pw_hash = hash_password(self.settings.password) if changed_pw else root["password_hash"]
                db.execute("""UPDATE users SET username=?,role='admin',password_hash=?,enabled=1,updated=?
                              WHERE id='root'""", (self.settings.username, pw_hash, at))
                if changed_name or changed_pw:
                    db.execute("DELETE FROM sessions WHERE user_id='root'")

    @contextmanager
    def process_lock(self):
        path = self.path.with_name(self.path.name + ".lock")
        # The operating system releases the lock on exit, including after a crash.
        with path.open("a+b") as handle:
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError("已有一个控制台实例在使用此数据库") from exc
            yield

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=8, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def servers(self, db, at=None, server_id=None):
        at = now() if at is None else at
        query = """
            SELECT id,name,address,role,zone,created,maintenance,observed,hostname,platform,
                   cpu,memory,disk,rx_bps,tx_bps,uptime,
                   device_type,chip_arch,center_id,security_zone,business,
                   gpu_util,gpu_mem,power_w,temp_c,rtt_ms,
                   COALESCE(remote.method,'agent') AS collector,
                   remote.port AS collector_port,remote.error AS collector_error,
                   remote.fingerprint AS collector_fingerprint
            FROM servers LEFT JOIN remote_collectors remote ON remote.server_id=servers.id
            WHERE NOT EXISTS (SELECT 1 FROM removed_servers WHERE server_id=servers.id)
        """
        if server_id is not None:
            query += " AND id=?"
        rows = many(db.execute(query + " ORDER BY created,name", (server_id,) if server_id is not None else ()))
        for row in rows:
            row["status"] = self.server_status(row, at)
        return rows

    def record_sample(self, db, row, sample, at):
        key = row["id"]
        if row["observed"] is None or at - row["observed"] > self.settings.offline:
            db.execute("""DELETE FROM pending_conditions WHERE server_id=? AND
                          rule_id IN (SELECT id FROM rules WHERE metric!='offline')""", (key,))
        db.execute("""UPDATE servers SET observed=?,hostname=?,platform=?,cpu=?,memory=?,disk=?,
                      rx_bps=?,tx_bps=?,uptime=?,gpu_util=?,gpu_mem=?,power_w=?,temp_c=?,rtt_ms=? WHERE id=?""",
                   (at, sample.hostname, sample.platform, sample.cpu, sample.memory, sample.disk,
                    sample.rx_bps, sample.tx_bps, sample.uptime,
                    sample.gpu_util, sample.gpu_mem, sample.power_w, sample.temp_c, sample.rtt_ms, key))
        db.execute("""INSERT OR REPLACE INTO metrics VALUES(?,?,?,?,?)""",
                   (key, at, sample.cpu, sample.memory, sample.disk))
        self.evaluate(db, at, server_id=key)

    def server_status(self, row, at):
        if row["maintenance"] > at:
            return "maintenance"
        if row["observed"] is None:
            return "pending" if at - row["created"] <= self.settings.offline else "offline"
        return "offline" if at - row["observed"] > self.settings.offline else "online"

    def clusters(self, db):
        statuses = {row["id"]: dict(row) for row in db.execute("SELECT * FROM cluster_status")}
        clusters = []
        for cfg in self.settings.clusters:
            record = statuses.get(cfg["id"])
            states = json.loads(record["states"]) if record else {}
            members = [address for address, state in states.items() if state != "standby"]
            clusters.append({
                "id": cfg["id"], "name": cfg["name"], "description": cfg.get("description", ""),
                "min_members": cfg.get("min_members", 1), "members": members, "states": states,
                "slots": len(cfg["slots"]), "ready": sum(state == "ready" for state in states.values()),
                "error": record["error"] if record else "等待同步集群状态",
                "updated": record["updated"] if record else None,
            })
        return clusters

    def notification_channels(self, db):
        row = db.execute("SELECT * FROM notification_settings WHERE id=1").fetchone()
        if row is None:
            return dict(self.settings.channels)
        if row["email_override"]:
            email_ok = bool(row["smtp_host"] and row["smtp_from"] and row["smtp_to"].strip())
        else:
            email_ok = self.settings.channels["email"]
        if row["wecom_override"]:
            wecom_ok = bool(row["wecom_key"])
        else:
            wecom_ok = self.settings.channels["wecom"]
        return {"email": email_ok, "wecom": wecom_ok}

    def delivery(self, db, channel, title, message, alert_id=None):
        key, at = uid(), now()
        status = "queued" if self.notification_channels(db)[channel] else "unconfigured"
        db.execute("""INSERT INTO deliveries(id,alert_id,channel,title,message,status,created,next_at,updated)
                      VALUES(?,?,?,?,?,?,?,?,?)""", (key, alert_id, channel, title, message, status, at, at, at))
        return key

    def evaluate(self, db, at=None, server_id=None):
        at = now() if at is None else at
        rules = many(db.execute("SELECT * FROM rules WHERE enabled=1"))
        filter_clause = " AND server_id=?" if server_id is not None else ""
        args = (server_id,) if server_id is not None else ()
        active = {(r["rule_id"], r["server_id"]): r for r in db.execute(
            "SELECT * FROM alerts WHERE resolved IS NULL" + filter_clause, args)}
        starts = {(r["rule_id"], r["server_id"]): r["since"] for r in db.execute(
            "SELECT * FROM pending_conditions WHERE 1=1" + filter_clause, args)}
        for server in self.servers(db, at, server_id):
            for rule in rules:
                key = (rule["id"], server["id"])
                metric = rule["metric"]
                status = server["status"]
                eligible = status != "maintenance" if metric == "offline" else status == "online"
                value = int(status == "offline") if metric == "offline" else server[metric]
                threshold = 1 if metric == "offline" else rule["threshold"]
                raised = key in active
                if not eligible or value is None or value < threshold:
                    db.execute("DELETE FROM pending_conditions WHERE rule_id=? AND server_id=?", key)
                    # 缺测和维护会暂停资源告警，新的有效读数才能确认恢复。
                    if raised and eligible and value is not None:
                        db.execute("UPDATE alerts SET resolved=?,resolution='recovered' WHERE id=?",
                                   (at, active[key]["id"]))
                        audit(db, "alert", "告警已恢复", server["name"] + " · " + rule["name"])
                    continue
                if raised:
                    continue
                start = starts.get(key)
                if start is None:
                    start = at
                    db.execute("INSERT INTO pending_conditions VALUES(?,?,?)", (*key, at))
                if at - start < rule["duration"]:
                    continue
                # 资源规则持续计时只能在有新的高位采样之后触发。
                if metric != "offline" and rule["duration"] and server["observed"] < start + rule["duration"]:
                    continue
                label = {"cpu": "CPU", "memory": "内存", "disk": "磁盘", "offline": "采集离线"}[metric]
                detail = "在超时窗口内未收到采样" if metric == "offline" else f"{label} {value:.1f}% ≥ {threshold:g}%"
                message = f'{server["name"]}（{server["address"]}） · {detail}'
                alert_id = uid()
                db.execute("INSERT INTO alerts(id,rule_id,server_id,message,opened) VALUES(?,?,?,?,?)",
                           (alert_id, *key, message, at))
                audit(db, "alert", rule["name"], message)
                for channel in json.loads(rule["channels"]):
                    self.delivery(db, channel, rule["name"], message, alert_id)

    def retention(self):
        at = now()
        with self.connect(write=True) as db:
            db.execute("DELETE FROM sessions WHERE expires < ?", (at,))
            db.execute("DELETE FROM metrics WHERE ts < ?", (at - self.settings.keep_days * 86400,))

