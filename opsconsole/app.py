import csv
import io
import json
import secrets
import sqlite3
import threading
import time
from contextlib import ExitStack, asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Literal

import paramiko
from anyio import CancelScope, to_thread
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr, StringConstraints, field_validator

from .agent_brain import run_agent
from .config import INITIAL_ADMIN_PASSWORD, LOCAL_HOSTS, Settings, canonical_address
from .forecast import forecast_series, proactive_warnings
from .inspection import STATUS_LABELS, XLSX_TYPE, inspection_counts, inspection_xlsx, saved_report_summary
from .integrations import HAProxy, IntegrationError, extract_wecom_key, resolve_notification_config
from .remote import CredentialVault, HostIdentity, RemoteError, collect
from .samples import Percent, Sample, Text
from .scheduler import execute_dispatch, recommend_dispatch, rollback_dispatch, topology_snapshot
from .store import Store, audit, digest, hash_password, many, now, uid, verify_password
from .terminal import open_shell, relay, terminal_error
from .terminal_assistant import (
    AIConfig, DEFAULT_BASE_URL, advise, is_loopback_url, resolve_ai_config, test_ai_connection, validate_base_url,
)
from .worker import Worker

COOKIE = "ops_session"
SESSION_SECONDS = 8 * 3600
Address = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=253)]
Username = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")]


class RemoteInput(BaseModel):
    method: Literal["ssh", "winrm"]
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
    password: Annotated[SecretStr, Field(min_length=1, max_length=1024)]
    port: Annotated[int, Field(ge=1, le=65535)] | None = None
    fingerprint: Annotated[str, StringConstraints(pattern=r"^SHA256:[A-Za-z0-9+/]{43}$")] | None = None

    @property
    def actual_port(self):
        return self.port or (22 if self.method == "ssh" else 5986)


class HostInput(BaseModel):
    address: Address

    @field_validator("address")
    @classmethod
    def validate_address(cls, value):
        address = canonical_address(value)
        if "%" in address:
            raise ValueError("请填写不带区域标识的 IPv6 地址")
        return address


DeviceType = Literal["cpu", "gpu", "network"]
ChipArch = Literal["ascend", "kunpeng", "hygon", "phytium", "nvidia", "x86"]
CenterId = Literal["tangxia", "jidi", "guizhou"]
SecurityZone = Literal["III区", "IV区", "V区", "互联网"]


class ServerInput(HostInput):
    name: Text
    role: Text = "应用服务器"
    zone: Text = "默认区域"
    device_type: DeviceType = "cpu"
    chip_arch: ChipArch = "x86"
    center_id: CenterId = "tangxia"
    security_zone: SecurityZone = "IV区"
    business: Text = "电网管理平台"
    remote: RemoteInput | None = None


class ServerProfileInput(BaseModel):
    name: Text | None = None
    role: Text | None = None
    zone: Text | None = None
    device_type: DeviceType | None = None
    chip_arch: ChipArch | None = None
    center_id: CenterId | None = None
    security_zone: SecurityZone | None = None
    business: Text | None = None


class CenterUpdateInput(BaseModel):
    pue: Annotated[float, Field(ge=1.0, le=3.0)] | None = None
    green_ratio: Percent | None = None
    elec_price: Annotated[float, Field(ge=0.05, le=5.0)] | None = None
    grid_signal: Literal["normal", "peak_shaving", "valley_filling"] | None = None


class DispatchRecommendInput(BaseModel):
    business: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    source_center: CenterId | None = None
    strategy: Literal["balanced", "green_energy", "low_latency", "load_balance"] = "balanced"
    shift_pct: Annotated[float, Field(ge=5, le=50)] = 25.0

    @field_validator("business", "source_center", mode="before")
    @classmethod
    def empty_to_none(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value


class DispatchExecuteInput(BaseModel):
    business: Text
    source_center: CenterId
    target_center: CenterId
    shift_pct: Annotated[float, Field(ge=5, le=50)] = 25.0
    strategy: Literal["balanced", "green_energy", "low_latency", "load_balance"] = "balanced"


class AgentQueryInput(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    model_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None


class CollectorInput(BaseModel):
    remote: RemoteInput


class ConnectionInput(HostInput, CollectorInput):
    pass


class RuleInput(BaseModel):
    name: Text
    metric: Literal["cpu", "memory", "disk", "offline"]
    threshold: Percent = 85
    duration: Annotated[int, Field(ge=0, le=3600)] = 0
    channels: set[Literal["email", "wecom"]] = Field(default_factory=set)
    enabled: bool = True


class RuleStatusInput(BaseModel):
    enabled: bool


class Login(BaseModel):
    username: Text
    password: Annotated[SecretStr, Field(min_length=1, max_length=512)]


class Maintenance(BaseModel):
    minutes: Annotated[int, Field(ge=0, le=7 * 1440)]


class Operation(BaseModel):
    server_id: Annotated[str, Field(max_length=64)]
    action: Literal["add", "remove"]


class TerminalQuestion(BaseModel):
    mode: Literal["command", "analysis"]
    use_model: bool = False
    model_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    question: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    output: Annotated[str, StringConstraints(max_length=6000)] = ""


class AIModelInput(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    provider: Literal["openai_compatible", "openai_responses"] = "openai_compatible"
    base_url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    api_key: Annotated[SecretStr, Field(max_length=1024)] | None = None
    clear_api_key: bool = False
    enabled: bool = True
    is_default: bool = False
    test_after_save: bool = False


class AISettingsInput(BaseModel):
    enabled: bool = True
    provider: Literal["openai_compatible", "openai_responses"] = "openai_compatible"
    base_url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    api_key: Annotated[SecretStr, Field(max_length=1024)] | None = None
    clear_api_key: bool = False


class AITestInput(BaseModel):
    provider: Literal["openai_compatible", "openai_responses"] = "openai_compatible"
    base_url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    api_key: Annotated[SecretStr, Field(max_length=1024)] | None = None
    use_saved_key: bool = True


class EmailSettingsInput(BaseModel):
    smtp_host: Annotated[str, StringConstraints(strip_whitespace=True, max_length=253)] = ""
    smtp_port: Annotated[int, Field(ge=1, le=65535)] = 587
    smtp_mode: Literal["starttls", "ssl"] = "starttls"
    smtp_user: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] = ""
    smtp_password: Annotated[SecretStr, Field(max_length=1024)] | None = None
    clear_password: bool = False
    smtp_from: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] = ""
    smtp_to: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1024)] = ""


class WeComSettingsInput(BaseModel):
    wecom_key: Annotated[SecretStr, Field(max_length=512)] | None = None
    clear_key: bool = False


class UserCreate(BaseModel):
    username: Username
    display_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] = ""
    role: Literal["admin", "operator"] = "operator"
    password: Annotated[SecretStr, Field(min_length=6, max_length=512)]
    enabled: bool = True


class UserUpdate(BaseModel):
    display_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    role: Literal["admin", "operator"] | None = None
    enabled: bool | None = None
    password: Annotated[SecretStr, Field(min_length=6, max_length=512)] | None = None


class PasswordChange(BaseModel):
    current_password: Annotated[SecretStr, Field(min_length=1, max_length=512)]
    new_password: Annotated[SecretStr, Field(min_length=6, max_length=512)]


def fail(code, message):
    raise HTTPException(code, message)


def require_row(db, table, key):
    # Only called with internal table names.
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (key,)).fetchone()
    if row is None:
        fail(404, "记录不存在")
    return row


def require_server(db, key):
    row = require_row(db, "servers", key)
    if db.execute("SELECT 1 FROM removed_servers WHERE server_id=?", (key,)).fetchone():
        fail(404, "此服务器资产已删除")
    return row


def csv_value(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def create_app(settings: Settings):
    store = Store(settings)
    vault = CredentialVault(store)
    worker = Worker(store, vault)
    connection_slots = threading.BoundedSemaphore(4)
    terminal_slots = threading.BoundedSemaphore(8)
    assistant_slots = threading.BoundedSemaphore(4)
    attempts = {}
    login_lock = threading.Lock()

    @asynccontextmanager
    async def lifespan(_):
        with store.process_lock():
            vault.start()
            if settings.demo:
                from .preview import seed
                seed(store)
            worker.start()
            try:
                yield
            finally:
                worker.close()

    app = FastAPI(title="算网智调", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        path = request.url.path.rstrip("/")
        sensitive = (
            path == "/api/login"
            or path.startswith("/api/users")
            or path.startswith("/api/settings/ai")
            or path.startswith("/api/settings/notifications")
            or path == "/api/account/password"
            or (request.method in {"POST", "PUT"} and path.startswith("/api/servers"))
        )
        if sensitive:
            errors = [{"loc": error["loc"], "type": error["type"]} for error in exc.errors()]
            return JSONResponse(status_code=422, content={"detail": errors})
        return await request_validation_exception_handler(request, exc)

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def public_user(row):
        return {
            "id": row["id"], "username": row["username"],
            "display_name": row["display_name"] or row["username"],
            "role": row["role"], "builtin": row["id"] == "root",
        }

    def session_user(db, token):
        row = db.execute("""SELECT u.id, u.username, u.display_name, u.role
                            FROM sessions s JOIN users u ON u.id=s.user_id
                            WHERE s.token=? AND s.expires>? AND u.enabled=1""",
                         (digest(token), now())).fetchone()
        return public_user(row) if row else None

    def current_user(request: Request):
        if settings.demo:
            return {"id": "demo", "username": "demo", "display_name": "样例管理员", "role": "admin", "builtin": True}
        token = request.cookies.get(COOKIE, "")
        if len(token) != 43:
            return None
        with store.connect() as db:
            return session_user(db, token)

    def action(request: Request):
        if request.headers.get("X-Ops-Action") != "1":
            fail(403, "缺少同源操作标识")

    def require_user(request: Request):
        user = current_user(request)
        if not user:
            fail(401, "请登录运维控制台")
        if request.method not in {"GET", "HEAD"}:
            action(request)
        request.state.user = user
        return user

    def require_admin(request: Request):
        user = require_user(request)
        if user["role"] != "admin":
            fail(403, "需要管理员权限")
        return user

    def actor(request: Request):
        user = getattr(request.state, "user", None)
        return user["username"] if user else ""

    def require_https_or_local(request: Request, message: str):
        if not settings.demo and not settings.allow_lan_http and request.url.scheme != "https":
            if request.url.hostname not in LOCAL_HOSTS or not request.client or request.client.host not in LOCAL_HOSTS:
                fail(403, message)

    def model_row_to_config(row):
        api_key = vault.open_secret("ai_api_key", row["api_key"]) if row["api_key"] else ""
        return AIConfig(
            enabled=bool(row["enabled"]),
            provider=row["provider"],
            base_url=row["base_url"],
            model=row["model"],
            api_key=api_key,
            origin="db",
        )

    def load_ai_config(db, model_id=None):
        if model_id == "local":
            return AIConfig(False, "openai_compatible", DEFAULT_BASE_URL, settings.ai_model, "", "local"), None
        if model_id == "env":
            return resolve_ai_config(settings, None, vault), None
        if model_id:
            row = db.execute("SELECT * FROM ai_models WHERE id=? AND enabled=1", (model_id,)).fetchone()
            if row is not None:
                return model_row_to_config(row), row
            fail(404, "所选 AI 模型不存在或已停用")
        # Default resolution: default enabled model in ai_models -> any enabled model -> legacy ai_settings -> env
        row = db.execute("""SELECT * FROM ai_models WHERE enabled=1
                            ORDER BY is_default DESC, updated DESC LIMIT 1""").fetchone()
        if row is not None:
            return model_row_to_config(row), row
        any_row = db.execute("SELECT * FROM ai_models ORDER BY is_default DESC, updated DESC LIMIT 1").fetchone()
        if any_row is not None:
            return model_row_to_config(any_row), any_row
        legacy = db.execute("SELECT * FROM ai_settings WHERE id=1").fetchone()
        return resolve_ai_config(settings, legacy, vault), legacy

    def ai_ready(config: AIConfig):
        return bool(config.enabled and (config.api_key or is_loopback_url(config.base_url)))

    def ai_model_public(row, include_url=False):
        has_key = bool(row["api_key"])
        ready = bool(row["enabled"] and (has_key or is_loopback_url(row["base_url"])))
        item = {
            "id": row["id"],
            "name": row["name"],
            "model": row["model"],
            "provider": row["provider"],
            "enabled": bool(row["enabled"]),
            "is_default": bool(row["is_default"]),
            "has_api_key": has_key,
            "ready": ready,
            "status": row["status"] or "unknown",
            "latency_ms": row["latency_ms"],
            "status_error": row["status_error"],
            "checked_at": row["checked_at"],
            "created": row["created"],
            "updated": row["updated"],
        }
        if include_url:
            item["base_url"] = row["base_url"]
        return item

    def picker_models_payload(db):
        rows = db.execute("SELECT * FROM ai_models WHERE enabled=1 ORDER BY is_default DESC, created ASC").fetchall()
        models = []
        default_id = "local"
        for row in rows:
            entry = ai_model_public(row, include_url=False)
            if entry["ready"]:
                models.append(entry)
                if entry["is_default"] and default_id == "local":
                    default_id = entry["id"]
        if models and default_id == "local":
            default_id = models[0]["id"]
        if not models and settings.ai_key:
            models.append({
                "id": "env", "name": f"{settings.ai_model}（.env）", "model": settings.ai_model,
                "provider": "openai_responses", "enabled": True, "is_default": True,
                "has_api_key": True, "ready": True, "status": "unknown",
                "latency_ms": None, "status_error": None, "checked_at": None,
            })
            default_id = "env"
        models.append({
            "id": "local", "name": "本地规则与算网决策引擎", "model": "内置离线引擎",
            "provider": "local", "enabled": True, "is_default": default_id == "local",
            "has_api_key": False, "ready": True, "status": "ok",
            "latency_ms": 0, "status_error": None, "checked_at": None,
        })
        return {"default_id": default_id, "models": models}

    def probe_saved_model(key):
        with store.connect() as db:
            row = require_row(db, "ai_models", key)
            try:
                config = model_row_to_config(row)
            except RemoteError as exc:
                fail(500, str(exc))
        at = now()
        ok, latency_ms, err_msg, message = False, None, None, ""
        if not config.api_key and not is_loopback_url(config.base_url):
            err_msg = "未配置 API Key"
        else:
            try:
                res = test_ai_connection(config)
                ok = True
                latency_ms = res["latency_ms"]
                message = res["message"]
            except ValueError as exc:
                err_msg = str(exc)
        with store.connect(write=True) as db:
            db.execute("""UPDATE ai_models SET status=?,latency_ms=?,status_error=?,checked_at=? WHERE id=?""",
                       ("ok" if ok else "error", latency_ms, err_msg, at, key))
            updated = db.execute("SELECT * FROM ai_models WHERE id=?", (key,)).fetchone()
        return {
            "ok": ok,
            "message": message if ok else err_msg,
            "latency_ms": latency_ms,
            "model": ai_model_public(updated, include_url=True),
        }

    user_dep = [Depends(require_user)]
    admin_only_dep = [Depends(require_admin)]

    def test_remote(request, address, remote):
        simulation_requested = request.headers.get("X-Ops-Simulation") == "1"
        if settings.demo and not simulation_requested:
            fail(409, "当前是样例控制台。请刷新页面运行模拟，或打开真实控制台测试连接")
        if simulation_requested and not settings.demo:
            fail(409, "当前是真实控制台，请刷新页面后测试连接")
        if not settings.demo and not settings.allow_lan_http and request.url.scheme != "https":
            local = {"127.0.0.1", "::1", "localhost"}
            if request.url.hostname not in local or not request.client or request.client.host not in local:
                fail(403, "请通过 HTTPS 控制台配置远程采集")
        if not connection_slots.acquire(blocking=False):
            fail(429, "连接测试较多，请稍后重试")
        try:
            return collect(settings, remote.method, address, remote.actual_port, remote.username,
                           remote.password.get_secret_value(), remote.fingerprint)
        except HostIdentity as exc:
            raise HTTPException(409, {"code": "ssh_fingerprint_changed" if exc.changed else "ssh_fingerprint_required",
                                     "message": str(exc), "fingerprint": exc.fingerprint}) from None
        except RemoteError as exc:
            raise HTTPException(502, str(exc)) from None
        finally:
            connection_slots.release()

    def save_remote(db, row, remote, sample, at):
        key = row["id"]
        encrypted = vault.seal(key, remote.username, remote.password.get_secret_value())
        db.execute("""INSERT OR REPLACE INTO remote_collectors
                      (server_id,method,port,credentials,fingerprint,version,next_at,error)
                      VALUES(?,?,?,?,?,?,?,NULL)""",
                   (key, remote.method, remote.actual_port, encrypted,
                    remote.fingerprint if remote.method == "ssh" else None,
                    uid(), at + worker.collection_interval))
        db.execute("UPDATE servers SET token=? WHERE id=?", ("!remote:" + key, key))
        store.record_sample(db, row, sample, at)

    @app.post("/api/servers/connection-test", dependencies=user_dep)
    def connection_test(data: ConnectionInput, request: Request):
        return {"ok": True, "simulated": settings.demo, "sample": test_remote(request, data.address, data.remote)}

    @app.put("/api/servers/{key}/collector", dependencies=user_dep)
    def configure_collector(key: str, data: CollectorInput, request: Request):
        with store.connect() as db:
            original = require_server(db, key)
            version = db.execute("SELECT version FROM remote_collectors WHERE server_id=?", (key,)).fetchone()
        sample = test_remote(request, original["address"], data.remote)
        with store.connect(write=True) as db:
            row = require_server(db, key)
            current = db.execute("SELECT version FROM remote_collectors WHERE server_id=?", (key,)).fetchone()
            if version != current:
                fail(409, "采集配置已更新，请重新打开后重试")
            save_remote(db, row, data.remote, sample, now())
            audit(db, "server", "更新远程采集", row["name"], actor=actor(request))
        return {"id": key, "collector": data.remote.method}

    @app.get("/api/health")
    def health():
        with store.connect() as db:
            db.execute("SELECT 1").fetchone()
        return {"status": "ok"}

    @app.get("/api/session")
    def session(request: Request):
        user = current_user(request)
        return {"authenticated": user is not None, "demo": settings.demo,
                "retention_days": settings.keep_days, "user": user}

    @app.post("/api/login", dependencies=[Depends(action)])
    def login(data: Login, request: Request, response: Response):
        if settings.demo:
            return {"authenticated": True, "user": current_user(request)}
        remote = request.client.host if request.client else "unknown"
        at = time.monotonic()
        with login_lock:
            for host, history in list(attempts.items()):
                if not history or at - history[-1] > 60:
                    del attempts[host]
            history = attempts.get(remote, [])
            history = [stamp for stamp in history if at - stamp <= 60]
            if history:
                attempts[remote] = history
            else:
                attempts.pop(remote, None)
            if len(history) >= 8 or len(attempts) > 2048:
                fail(429, "登录尝试过多，请一分钟后重试")
            with store.connect() as db:
                user = db.execute("SELECT * FROM users WHERE username=?", (data.username,)).fetchone()
            if user and user["id"] == "root" and settings.password == INITIAL_ADMIN_PASSWORD and not settings.allow_lan_http and (
                remote not in LOCAL_HOSTS or request.url.hostname not in LOCAL_HOSTS
            ):
                fail(403, "初始密码仅可在本机登录")
            password_ok = bool(user and verify_password(data.password.get_secret_value(), user["password_hash"]))
            if not password_ok:
                attempts.setdefault(remote, []).append(at)
                fail(401, "用户名或密码错误")
            if not user["enabled"]:
                attempts.setdefault(remote, []).append(at)
                fail(403, "该账号已停用，请联系管理员")
            attempts.pop(remote, None)
        token = secrets.token_urlsafe(32)
        with store.connect(write=True) as db:
            previous = request.cookies.get(COOKIE, "")
            if previous:
                db.execute("DELETE FROM sessions WHERE token=?", (digest(previous),))
            db.execute("INSERT INTO sessions(token,expires,user_id) VALUES(?,?,?)",
                       (digest(token), now() + SESSION_SECONDS, user["id"]))
            audit(db, "system", "管理员登录" if user["role"] == "admin" else "用户登录",
                  user["username"], actor=user["username"])
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                            samesite="strict", secure=settings.secure)
        return {"authenticated": True, "user": public_user(user)}

    @app.post("/api/logout", dependencies=[Depends(action)])
    def logout(request: Request, response: Response):
        with store.connect(write=True) as db:
            db.execute("DELETE FROM sessions WHERE token=?", (digest(request.cookies.get(COOKIE, "")),))
        response.delete_cookie(COOKIE, secure=settings.secure, httponly=True, samesite="strict")
        return {"authenticated": settings.demo}

    @app.get("/api/overview", dependencies=user_dep)
    def overview(request: Request):
        at = now()
        user = request.state.user
        is_admin = user["role"] == "admin"
        with store.connect() as db:
            rules = many(db.execute("SELECT * FROM rules ORDER BY name"))
            for rule in rules:
                rule["channels"] = json.loads(rule["channels"])
            alert_counts = dict(db.execute("""SELECT COUNT(*) AS active,
                                    COALESCE(SUM(acknowledged IS NULL),0) AS unacknowledged
                                    FROM alerts WHERE resolved IS NULL""").fetchone())
            deliveries = many(db.execute("""SELECT id,channel,title,status,attempts,updated,error
                                            FROM deliveries ORDER BY rowid DESC LIMIT 40""")) if is_admin else []
            topo = topology_snapshot(store, db, at)
            return {
                "demo": settings.demo, "time": at, "offline_seconds": settings.offline, "user": user,
                "servers": store.servers(db, at), "clusters": store.clusters(db),
                "channels": store.notification_channels(db),
                "centers": topo["centers"], "proactive_warnings": proactive_warnings(store, db, at),
                "rules": rules, "alert_counts": alert_counts,
                "alerts": many(db.execute("""SELECT a.*, r.name AS rule_name, r.metric, s.name AS server_name
                    FROM alerts a JOIN rules r ON r.id=a.rule_id JOIN servers s ON s.id=a.server_id
                    ORDER BY a.resolved IS NOT NULL,a.opened DESC LIMIT 100""")),
                "reports": [saved_report_summary(row) for row in db.execute("""
                    SELECT id,created,total,healthy,CASE WHEN healthy < total THEN snapshot END AS snapshot
                    FROM reports ORDER BY created DESC, rowid DESC LIMIT 100""")],
                "audit": many(db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 100")),
                "deliveries": deliveries,
                "operations": many(db.execute("""SELECT o.*,s.name AS server_name FROM operations o JOIN servers s
                    ON s.id=o.server_id ORDER BY o.rowid DESC LIMIT 100""")),
            }

    @app.get("/api/trends", dependencies=user_dep)
    def trends(hours: Annotated[int, Query(ge=1, le=168)] = 24,
               server_id: Annotated[str | None, Query(max_length=64)] = None,
               forecast: bool = True):
        bucket = max(60, hours * 60)
        at = now()
        start = (at - hours * 3600) // bucket * bucket
        with store.connect() as db:
            if server_id:
                require_row(db, "servers", server_id)
            query = """WITH per_server AS (
                SELECT ts/?*? AS bucket, server_id, AVG(cpu) cpu, AVG(memory) memory, AVG(disk) disk
                FROM metrics WHERE ts>=? AND ts<=?"""
            args = [bucket, bucket, start, at]
            if server_id:
                query += " AND server_id=?"
                args.append(server_id)
            query += """ GROUP BY bucket,server_id)
                SELECT bucket AS ts, ROUND(AVG(cpu),1) cpu, ROUND(AVG(memory),1) memory,
                ROUND(AVG(disk),1) disk FROM per_server GROUP BY bucket ORDER BY bucket"""
            points = many(db.execute(query, args))
        fc_points, accuracy = forecast_series(points, bucket, steps=6) if forecast else ([], None)
        return {"start": start, "end": at, "bucket": bucket, "points": points,
                "forecast": fc_points, "accuracy": accuracy}

    @app.post("/api/servers", status_code=201, dependencies=user_dep)
    def add_server(data: ServerInput, request: Request):
        sample = None
        if data.remote:
            with store.connect() as db:
                if db.execute("SELECT 1 FROM servers WHERE address=?", (data.address,)).fetchone():
                    fail(409, "此地址已登记")
            sample = test_remote(request, data.address, data.remote)
        token, key, at = secrets.token_urlsafe(32), uid(), now()
        with store.connect(write=True) as db:
            if db.execute("SELECT 1 FROM servers WHERE address=?", (data.address,)).fetchone():
                fail(409, "此地址已登记")
            db.execute("""INSERT INTO servers
                (id,name,address,role,zone,token,created,device_type,chip_arch,center_id,security_zone,business)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (key, data.name, data.address, data.role, data.zone, digest(token), at,
                 data.device_type, data.chip_arch, data.center_id, data.security_zone, data.business))
            audit(db, "server", "登记服务器", data.name + " · " + data.address, actor=actor(request))
            if data.remote:
                save_remote(db, require_server(db, key), data.remote, sample, at)
                return {"id": key, "collector": data.remote.method}
        return {"id": key, "token": token}

    @app.put("/api/servers/{key}/profile", dependencies=user_dep)
    def update_server_profile(key: str, data: ServerProfileInput, request: Request):
        with store.connect(write=True) as db:
            row = require_server(db, key)
            fields = {
                "name": data.name or row["name"],
                "role": data.role or row["role"],
                "zone": data.zone or row["zone"],
                "device_type": data.device_type or row["device_type"],
                "chip_arch": data.chip_arch or row["chip_arch"],
                "center_id": data.center_id or row["center_id"],
                "security_zone": data.security_zone or row["security_zone"],
                "business": data.business or row["business"],
            }
            db.execute("""UPDATE servers SET name=?,role=?,zone=?,device_type=?,chip_arch=?,
                          center_id=?,security_zone=?,business=? WHERE id=?""",
                       (*fields.values(), key))
            audit(db, "server", "更新资产归属与算力属性",
                  f"{fields['name']} · {fields['center_id']} / {fields['security_zone']} / {fields['chip_arch']}",
                  actor=actor(request))
        return {"id": key, **fields}

    @app.delete("/api/servers/{key}", dependencies=user_dep)
    def remove_server(key: str, request: Request):
        with store.connect(write=True) as db:
            row = require_server(db, key)
            if db.execute("""SELECT 1 FROM operations WHERE server_id=?
                             AND status IN ('queued','running')""", (key,)).fetchone():
                fail(409, "节点有调配任务正在执行，请等待完成后再删除")

            address = row["address"].casefold()
            for cluster in settings.clusters:
                if address not in cluster["slots"]:
                    continue
                if settings.demo:
                    record = db.execute("SELECT states,error FROM cluster_status WHERE id=?",
                                        (cluster["id"],)).fetchone()
                    state = json.loads(record["states"]).get(address) if record and not record["error"] else None
                else:
                    try:
                        state = HAProxy(cluster).read(verify_mapping=True)[address].state
                    except (OSError, IntegrationError, ValueError, KeyError):
                        state = None
                if state is None:
                    fail(409, "无法确认集群节点处于备用状态，请检查集群连接")
                if state != "standby":
                    fail(409, "该节点仍在集群中，请先在集群管理中将其移至备用状态")

            at = now()
            db.execute("INSERT INTO removed_servers VALUES(?,?,?)", (key, row["address"], at))
            # The historical row keeps its foreign keys. Release its unique address
            # and replace its token hash with an invalid value.
            marker = "!" + key
            db.execute("UPDATE servers SET address=?,token=? WHERE id=?", (marker, marker, key))
            db.execute("DELETE FROM remote_collectors WHERE server_id=?", (key,))
            db.execute("DELETE FROM pending_conditions WHERE server_id=?", (key,))
            db.execute("""UPDATE deliveries SET status='cancelled',updated=? WHERE status='queued'
                          AND alert_id IN (SELECT id FROM alerts WHERE server_id=?)""", (at, key))
            db.execute("""UPDATE alerts SET resolved=?,resolution='server_removed'
                          WHERE server_id=? AND resolved IS NULL""", (at, key))
            audit(db, "server", "删除服务器资产", row["name"] + " · " + row["address"], actor=actor(request))
        return {"ok": True}

    @app.post("/api/servers/{key}/token", dependencies=user_dep)
    def reset_token(key: str, request: Request):
        token = secrets.token_urlsafe(32)
        with store.connect(write=True) as db:
            row = require_server(db, key)
            if db.execute("SELECT 1 FROM remote_collectors WHERE server_id=?", (key,)).fetchone():
                fail(409, "该资产使用远程采集，请更新采集凭据")
            db.execute("UPDATE servers SET token=? WHERE id=?", (digest(token), key))
            audit(db, "server", "轮换采集令牌", row["name"], actor=actor(request))
        return {"id": key, "token": token}

    @app.put("/api/servers/{key}/maintenance", dependencies=user_dep)
    def maintenance(key: str, data: Maintenance, request: Request):
        end = now() + data.minutes * 60 if data.minutes else 0
        with store.connect(write=True) as db:
            row = require_server(db, key)
            db.execute("UPDATE servers SET maintenance=? WHERE id=?", (end, key))
            db.execute("DELETE FROM pending_conditions WHERE server_id=?", (key,))
            audit(db, "server", "进入维护窗口" if end else "结束维护窗口", row["name"], actor=actor(request))
            if not settings.demo:
                store.evaluate(db, server_id=key)
        return {"until": end}

    @app.post("/api/metrics", status_code=202)
    def ingest(data: Sample, authorization: Annotated[str | None, Header()] = None):
        prefix = "Bearer "
        if not authorization or not authorization.startswith(prefix) or len(authorization) != len(prefix) + 43:
            fail(401, "采集令牌无效")
        at = now()
        with store.connect(write=True) as db:
            row = db.execute("SELECT * FROM servers WHERE token=?",
                             (digest(authorization[len(prefix):]),)).fetchone()
            if not row:
                fail(401, "采集令牌无效")
            if row["observed"] is not None and at - row["observed"] < 3:
                fail(429, "采集频率过高，请稍后重试")
            store.record_sample(db, row, data, at)
        return {"received": at}

    def reset_rule_conditions(db, key, at, resolution):
        db.execute("DELETE FROM pending_conditions WHERE rule_id=?", (key,))
        db.execute("""UPDATE deliveries SET status='cancelled',updated=? WHERE status='queued'
                      AND alert_id IN (SELECT id FROM alerts WHERE rule_id=? AND resolved IS NULL)""", (at, key))
        db.execute("""UPDATE alerts SET resolved=?,resolution=?
                      WHERE rule_id=? AND resolved IS NULL""", (at, resolution, key))

    def save_rule(data, key=None, acting=""):
        at, rule_id = now(), key or uid()
        args = (data.name, data.metric, 1.0 if data.metric == "offline" else data.threshold,
                data.duration, json.dumps(sorted(data.channels)), int(data.enabled))
        with store.connect(write=True) as db:
            if key:
                old = require_row(db, "rules", key)
                db.execute("UPDATE rules SET name=?,metric=?,threshold=?,duration=?,channels=?,enabled=? WHERE id=?",
                           (*args, key))
                if not data.enabled or (old["metric"], old["threshold"], old["duration"]) != args[1:4]:
                    reset_rule_conditions(db, key, at, "rule_updated" if data.enabled else "rule_disabled")
            else:
                db.execute("INSERT INTO rules VALUES(?,?,?,?,?,?,?)", (rule_id, *args))
            audit(db, "alert", "更新告警规则" if key else "创建告警规则", data.name, actor=acting)
            if not settings.demo:
                store.evaluate(db)
        return {"id": rule_id}

    @app.post("/api/rules", status_code=201, dependencies=user_dep)
    def add_rule(data: RuleInput, request: Request):
        return save_rule(data, acting=actor(request))

    @app.put("/api/rules/{key}", dependencies=user_dep)
    def update_rule(key: str, data: RuleInput, request: Request):
        return save_rule(data, key, acting=actor(request))

    @app.put("/api/rules/{key}/status", dependencies=user_dep)
    def update_rule_status(key: str, data: RuleStatusInput, request: Request):
        with store.connect(write=True) as db:
            row = require_row(db, "rules", key)
            if bool(row["enabled"]) != data.enabled:
                db.execute("UPDATE rules SET enabled=? WHERE id=?", (int(data.enabled), key))
                at = now()
                if not data.enabled:
                    reset_rule_conditions(db, key, at, "rule_disabled")
                elif not settings.demo:
                    store.evaluate(db, at)
                audit(db, "alert", "启用告警规则" if data.enabled else "停用告警规则", row["name"], actor=actor(request))
        return {"id": key, "enabled": data.enabled}

    @app.post("/api/alerts/{key}/ack", dependencies=user_dep)
    def acknowledge(key: str, request: Request):
        with store.connect(write=True) as db:
            row = require_row(db, "alerts", key)
            if row["resolved"] is not None:
                fail(409, "告警已恢复")
            if row["acknowledged"] is None:
                db.execute("UPDATE alerts SET acknowledged=? WHERE id=?", (now(), key))
                audit(db, "alert", "确认告警", row["message"], actor=actor(request))
        return {"ok": True}

    @app.post("/api/channels/{channel}/test", status_code=202, dependencies=admin_only_dep)
    def test_channel(channel: Literal["email", "wecom"]):
        if settings.demo:
            fail(409, "请在真实数据模式中测试通知渠道")
        with store.connect(write=True) as db:
            if not store.notification_channels(db)[channel]:
                fail(409, "请先配置该通知渠道")
            if db.execute("SELECT 1 FROM deliveries WHERE alert_id IS NULL AND channel=? AND created>?",
                          (channel, now() - 30)).fetchone():
                fail(429, "测试消息发送间隔为 30 秒")
            key = store.delivery(db, channel, "算网智调 · 渠道测试", "通知渠道测试成功。")
        return {"id": key}

    def notification_settings_view(db):
        row = db.execute("SELECT * FROM notification_settings WHERE id=1").fetchone()
        cfg = resolve_notification_config(settings, row, vault)
        return {
            "demo": settings.demo,
            "email": {
                "ready": cfg.channels["email"],
                "origin": cfg.email_origin,
                "smtp_host": cfg.smtp_host,
                "smtp_port": cfg.smtp_port,
                "smtp_mode": cfg.smtp_mode,
                "smtp_user": cfg.smtp_user,
                "has_password": bool(cfg.smtp_password),
                "smtp_from": cfg.smtp_from,
                "smtp_to": ", ".join(cfg.smtp_to),
            },
            "wecom": {
                "ready": cfg.channels["wecom"],
                "origin": cfg.wecom_origin,
                "has_key": bool(cfg.wecom_key),
            },
            "updated": cfg.updated,
        }

    @app.get("/api/settings/notifications", dependencies=admin_only_dep)
    def read_notification_settings():
        with store.connect() as db:
            try:
                return notification_settings_view(db)
            except RemoteError as exc:
                fail(500, str(exc))

    @app.put("/api/settings/notifications/email", dependencies=admin_only_dep)
    def update_email_settings(data: EmailSettingsInput, request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中配置通知渠道")
        require_https_or_local(request, "请通过 HTTPS 控制台配置通知渠道")
        to_list = [item.strip() for item in data.smtp_to.replace("；", ",").replace(";", ",").split(",") if item.strip()]
        if data.smtp_host:
            if not data.smtp_from or not to_list:
                fail(422, "配置邮件通知时请填写发件人邮箱和收件人邮箱")
        at = now()
        submitted_pw = data.smtp_password.get_secret_value() if data.smtp_password else ""
        with store.connect(write=True) as db:
            existing = db.execute("SELECT * FROM notification_settings WHERE id=1").fetchone()
            if data.clear_password or not data.smtp_host:
                encrypted_pw = None
            elif submitted_pw:
                encrypted_pw = vault.seal_secret("smtp_password", submitted_pw)
            elif existing and existing["smtp_password"]:
                encrypted_pw = existing["smtp_password"]
            elif not (existing and existing["email_override"]) and settings.smtp_password:
                encrypted_pw = vault.seal_secret("smtp_password", settings.smtp_password)
            else:
                encrypted_pw = None
            wecom_override = existing["wecom_override"] if existing else 0
            wecom_key = existing["wecom_key"] if existing else None
            db.execute("""INSERT OR REPLACE INTO notification_settings
                (id,email_override,smtp_host,smtp_port,smtp_mode,smtp_user,smtp_password,
                 smtp_from,smtp_to,wecom_override,wecom_key,updated)
                VALUES(1,1,?,?,?,?,?,?,?,?,?,?)""",
                (data.smtp_host, data.smtp_port, data.smtp_mode, data.smtp_user, encrypted_pw,
                 data.smtp_from, ", ".join(to_list), wecom_override, wecom_key, at))
            audit(db, "system", "更新邮件通知配置",
                  f"{data.smtp_host}:{data.smtp_port}" if data.smtp_host else "已清空邮件配置",
                  actor=actor(request))
            return notification_settings_view(db)

    @app.put("/api/settings/notifications/wecom", dependencies=admin_only_dep)
    def update_wecom_settings(data: WeComSettingsInput, request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中配置通知渠道")
        require_https_or_local(request, "请通过 HTTPS 控制台配置通知渠道")
        raw = data.wecom_key.get_secret_value() if data.wecom_key else ""
        extracted = extract_wecom_key(raw)
        if not data.clear_key and raw.strip():
            import re as _re
            if not _re.fullmatch(r"[A-Za-z0-9_-]{1,128}", extracted):
                fail(422, "企业微信机器人 Key 或 Webhook URL 格式无效")
        at = now()
        with store.connect(write=True) as db:
            existing = db.execute("SELECT * FROM notification_settings WHERE id=1").fetchone()
            if data.clear_key:
                encrypted_key = None
            elif extracted:
                encrypted_key = vault.seal_secret("wecom_key", extracted)
            elif existing and existing["wecom_key"]:
                encrypted_key = existing["wecom_key"]
            else:
                fail(422, "请填写企业微信机器人 Key 或完整 Webhook 链接")
            email_override = existing["email_override"] if existing else 0
            smtp_host = existing["smtp_host"] if existing else ""
            smtp_port = existing["smtp_port"] if existing else 587
            smtp_mode = existing["smtp_mode"] if existing else "starttls"
            smtp_user = existing["smtp_user"] if existing else ""
            smtp_password = existing["smtp_password"] if existing else None
            smtp_from = existing["smtp_from"] if existing else ""
            smtp_to = existing["smtp_to"] if existing else ""
            db.execute("""INSERT OR REPLACE INTO notification_settings
                (id,email_override,smtp_host,smtp_port,smtp_mode,smtp_user,smtp_password,
                 smtp_from,smtp_to,wecom_override,wecom_key,updated)
                VALUES(1,?,?,?,?,?,?,?,?,1,?,?)""",
                (email_override, smtp_host, smtp_port, smtp_mode, smtp_user, smtp_password,
                 smtp_from, smtp_to, encrypted_key, at))
            audit(db, "system", "更新企业微信通知配置",
                  "已清空企业微信配置" if data.clear_key else "已配置企业微信群机器人",
                  actor=actor(request))
            return notification_settings_view(db)

    @app.post("/api/reports", status_code=201, dependencies=user_dep)
    def report(request: Request):
        at, key = now(), uid()
        with store.connect(write=True) as db:
            servers = store.servers(db, at)
            if not servers:
                fail(409, "请先登记服务器")
            active = {r[0] for r in db.execute("SELECT DISTINCT server_id FROM alerts WHERE resolved IS NULL")}
            for server in servers:
                server["alerting"] = server["id"] in active
            counts = inspection_counts(servers)
            healthy = counts["healthy"]
            db.execute("INSERT INTO reports VALUES(?,?,?,?,?)",
                       (key, at, len(servers), healthy, json.dumps(servers, ensure_ascii=False)))
            audit(db, "report", "生成巡检报告", f"{len(servers)} 台服务器 · {healthy} 台健康", actor=actor(request))
        return {"id": key, "created": at, "total": len(servers), "healthy": healthy, "counts": counts}

    @app.get("/api/reports/{key}/xlsx", dependencies=user_dep)
    def download_xlsx(key: str):
        with store.connect() as db:
            report_row = require_row(db, "reports", key)
        return Response(inspection_xlsx(report_row), media_type=XLSX_TYPE,
                        headers={"Content-Disposition": f'attachment; filename="inspection-{report_row["id"]}.xlsx"'})

    @app.get("/api/reports/{key}/csv", dependencies=user_dep)
    def download(key: str):
        with store.connect() as db:
            report_row = require_row(db, "reports", key)
        content = io.StringIO()
        writer = csv.writer(content)
        writer.writerow(["巡检时间 (UTC)", "服务器", "地址", "区域", "用途", "状态", "活动告警", "CPU (%)",
                         "内存 (%)", "磁盘 (%)", "接收 (B/s)", "发送 (B/s)", "最后采样时间 (UTC)"])
        def utc(ts):
            return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts)) if ts else ""
        for row in json.loads(report_row["snapshot"]):
            values = [utc(report_row["created"]), row["name"], row["address"], row["zone"], row["role"],
                      STATUS_LABELS[row["status"]], "有" if row["alerting"] else "无"]
            values += [row[key] for key in ("cpu", "memory", "disk", "rx_bps", "tx_bps")]
            values.append(utc(row["observed"]))
            writer.writerow([csv_value(value) for value in values])
        return Response(content.getvalue().encode("utf-8-sig"), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="inspection-{key}.csv"'})

    def candidates(db, key):
        cfg = next((item for item in settings.clusters if item["id"] == key), None)
        if not cfg:
            fail(404, "集群不存在")
        cluster = next(item for item in store.clusters(db) if item["id"] == key)
        busy = {r["server_id"] for r in db.execute("SELECT server_id FROM operations WHERE status IN ('queued','running')")}
        rows = []
        for server in store.servers(db):
            address = server["address"].casefold()
            if address not in cfg["slots"]:
                continue
            state = cluster["states"].get(address)
            add = state == "standby"
            reason = cluster["error"] or ""
            if not reason and server["id"] in busy:
                reason = "节点有任务正在执行"
            if not reason and add and (server["status"] != "online" or
                                        max(server["cpu"], server["memory"], server["disk"]) >= 75):
                reason = "需在线且三项负载均低于 75%"
            if not reason and not add and (state != "ready" or cluster["ready"] <= cluster["min_members"]):
                reason = "需健康接流，且其余健康节点达到最低数量"
            rows.append({**server, "state": state, "action": "add" if add else "remove", "blocked": reason})
        return rows

    @app.get("/api/clusters/{key}/candidates", dependencies=user_dep)
    def read_candidates(key: str):
        with store.connect() as db:
            return {"servers": candidates(db, key)}

    @app.post("/api/clusters/{key}/operations", status_code=202, dependencies=user_dep)
    def queue_operation(key: str, data: Operation, request: Request):
        op, at = uid(), now()
        try:
            with store.connect(write=True) as db:
                existing = db.execute("""SELECT id FROM operations WHERE cluster_id=? AND server_id=? AND action=?
                                         AND status IN ('queued','running')""",
                                      (key, data.server_id, data.action)).fetchone()
                if existing:
                    return {"id": existing["id"]}
                server = next((row for row in candidates(db, key) if row["id"] == data.server_id), None)
                if not server:
                    fail(404, "节点未绑定到此集群")
                if server["blocked"] or server["action"] != data.action:
                    fail(409, server["blocked"] or "节点状态已改变，请刷新后重试")
                db.execute("""INSERT INTO operations(id,cluster_id,server_id,action,status,created,updated)
                              VALUES(?,?,?,?,'queued',?,?)""", (op, key, data.server_id, data.action, at, at))
                audit(db, "operation", "提交扩容" if data.action == "add" else "提交节点移出",
                      server["name"], actor=actor(request))
        except sqlite3.IntegrityError:
            fail(409, "当前集群或节点有任务正在执行")
        return {"id": op}

    @app.get("/api/operations/{key}", dependencies=user_dep)
    def operation(key: str):
        with store.connect() as db:
            return dict(require_row(db, "operations", key))

    @app.get("/api/topology", dependencies=user_dep)
    def read_topology():
        at = now()
        with store.connect() as db:
            snap = topology_snapshot(store, db, at)
            snap["warnings"] = proactive_warnings(store, db, at)
            return snap

    @app.put("/api/centers/{key}", dependencies=user_dep)
    def update_center(key: str, data: CenterUpdateInput, request: Request):
        with store.connect(write=True) as db:
            row = require_row(db, "centers", key)
            pue = row["pue"] if data.pue is None else data.pue
            green = row["green_ratio"] if data.green_ratio is None else data.green_ratio
            price = row["elec_price"] if data.elec_price is None else data.elec_price
            signal = row["grid_signal"] if data.grid_signal is None else data.grid_signal
            db.execute("""UPDATE centers SET pue=?,green_ratio=?,elec_price=?,grid_signal=?,updated=?
                          WHERE id=?""", (pue, green, price, signal, now(), key))
            audit(db, "operation", "调整数据中心电算参数",
                  f"{row['name']} · 绿电 {green:.0f}% · PUE {pue:.2f} · 信号 {signal}",
                  actor=actor(request))
            snap = topology_snapshot(store, db)
        return next(c for c in snap["centers"] if c["id"] == key)

    @app.get("/api/forecast/summary", dependencies=user_dep)
    def forecast_summary():
        with store.connect() as db:
            return {"warnings": proactive_warnings(store, db)}

    @app.post("/api/dispatch/recommend", dependencies=user_dep)
    def dispatch_recommend(data: DispatchRecommendInput):
        with store.connect() as db:
            return recommend_dispatch(store, db, business=data.business or None,
                                      source_center=data.source_center,
                                      strategy=data.strategy, shift_pct=data.shift_pct)

    @app.post("/api/dispatch/execute", status_code=201, dependencies=user_dep)
    def dispatch_execute(data: DispatchExecuteInput, request: Request):
        if data.source_center == data.target_center:
            fail(422, "源中心与目标中心不能相同")
        try:
            with store.connect(write=True) as db:
                return execute_dispatch(store, db, data.business, data.source_center, data.target_center,
                                        data.shift_pct, data.strategy, actor=actor(request))
        except ValueError as exc:
            fail(409, str(exc))

    @app.post("/api/dispatch/{key}/rollback", dependencies=user_dep)
    def dispatch_rollback(key: str, request: Request):
        try:
            with store.connect(write=True) as db:
                return rollback_dispatch(db, key, actor=actor(request))
        except KeyError as exc:
            fail(404, str(exc))
        except ValueError as exc:
            fail(409, str(exc))

    @app.post("/api/agent/analyze", dependencies=user_dep)
    def agent_analyze(data: AgentQueryInput):
        if not assistant_slots.acquire(blocking=False):
            fail(429, "算网智能体正在处理其他请求，请稍后重试")
        try:
            with store.connect() as db:
                try:
                    config, model_row = load_ai_config(db, data.model_id)
                except RemoteError:
                    config, model_row = AIConfig(False, "openai_compatible", DEFAULT_BASE_URL, settings.ai_model, "", "none"), None
                t0 = time.monotonic()
                result = run_agent(store, db, config, question=data.question)
                elapsed_ms = int((time.monotonic() - t0) * 1000)
            if model_row is not None and "id" in model_row.keys() and model_row["id"] != 1:
                with store.connect(write=True) as db:
                    if result["source"] == "ai":
                        db.execute("UPDATE ai_models SET status='ok',latency_ms=?,status_error=NULL,checked_at=? WHERE id=?",
                                   (elapsed_ms, now(), model_row["id"]))
                    elif result.get("failure_kind") == "connection":
                        db.execute("UPDATE ai_models SET status='error',status_error=?,checked_at=? WHERE id=?",
                                   ("模型接口不可达或鉴权失败", now(), model_row["id"]))
            result["model_id"] = data.model_id or (model_row["id"] if model_row is not None and "id" in model_row.keys() and model_row["id"] != 1 else ("env" if config.origin == "env" else "local"))
            return result
        finally:
            assistant_slots.release()

    @app.get("/api/ai/models", dependencies=user_dep)
    def list_picker_models():
        with store.connect() as db:
            return picker_models_payload(db)

    @app.get("/api/settings/ai/models", dependencies=admin_only_dep)
    def list_admin_ai_models():
        with store.connect() as db:
            rows = db.execute("SELECT * FROM ai_models ORDER BY is_default DESC, created ASC").fetchall()
            items = [ai_model_public(row, include_url=True) for row in rows]
        env_fallback = None
        if not items and settings.ai_key:
            env_fallback = {"model": settings.ai_model, "base_url": DEFAULT_BASE_URL, "provider": "openai_responses"}
        return {"demo": settings.demo, "models": items, "env_fallback": env_fallback}

    @app.post("/api/settings/ai/models", status_code=201, dependencies=admin_only_dep)
    def create_ai_model(data: AIModelInput, request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中配置 AI 模型")
        require_https_or_local(request, "请通过 HTTPS 控制台配置 AI 模型")
        try:
            base_url = validate_base_url(data.base_url)
        except ValueError as exc:
            fail(422, str(exc))
        submitted_key = data.api_key.get_secret_value().strip() if data.api_key else ""
        if data.enabled and not submitted_key and not is_loopback_url(base_url):
            fail(422, "启用远程模型接口时请填写 API Key")
        encrypted = vault.seal_secret("ai_api_key", submitted_key) if submitted_key else None
        key, at = uid(), now()
        with store.connect(write=True) as db:
            count = db.execute("SELECT COUNT(*) FROM ai_models").fetchone()[0]
            make_default = data.is_default or count == 0
            if make_default:
                db.execute("UPDATE ai_models SET is_default=0")
            db.execute("""INSERT INTO ai_models
                (id,name,provider,base_url,model,api_key,enabled,is_default,status,created,updated)
                VALUES(?,?,?,?,?,?,?,?,'unknown',?,?)""",
                (key, data.name, data.provider, base_url, data.model, encrypted,
                 int(data.enabled), int(make_default), at, at))
            audit(db, "system", "添加 AI 模型", f"{data.name} ({data.model})", actor=actor(request))
            row = db.execute("SELECT * FROM ai_models WHERE id=?", (key,)).fetchone()
        if data.test_after_save:
            return probe_saved_model(key)["model"]
        return ai_model_public(row, include_url=True)

    @app.put("/api/settings/ai/models/{key}", dependencies=admin_only_dep)
    def update_ai_model(key: str, data: AIModelInput, request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中配置 AI 模型")
        require_https_or_local(request, "请通过 HTTPS 控制台配置 AI 模型")
        try:
            base_url = validate_base_url(data.base_url)
        except ValueError as exc:
            fail(422, str(exc))
        submitted_key = data.api_key.get_secret_value().strip() if data.api_key else ""
        at = now()
        with store.connect(write=True) as db:
            existing = require_row(db, "ai_models", key)
            if data.clear_api_key:
                encrypted = None
            elif submitted_key:
                encrypted = vault.seal_secret("ai_api_key", submitted_key)
            else:
                encrypted = existing["api_key"]
            if data.enabled and not encrypted and not is_loopback_url(base_url):
                fail(422, "启用远程模型接口时请填写 API Key")
            if data.is_default:
                db.execute("UPDATE ai_models SET is_default=0 WHERE id!=?", (key,))
            is_default = int(data.is_default or bool(existing["is_default"]))
            conn_changed = (
                data.provider != existing["provider"] or base_url != existing["base_url"] or
                data.model != existing["model"] or bool(submitted_key) or data.clear_api_key
            )
            status = "unknown" if conn_changed else existing["status"]
            latency_ms = None if conn_changed else existing["latency_ms"]
            status_error = None if conn_changed else existing["status_error"]
            checked_at = None if conn_changed else existing["checked_at"]
            db.execute("""UPDATE ai_models SET name=?,provider=?,base_url=?,model=?,api_key=?,
                          enabled=?,is_default=?,status=?,latency_ms=?,status_error=?,checked_at=?,updated=?
                          WHERE id=?""",
                       (data.name, data.provider, base_url, data.model, encrypted,
                        int(data.enabled), is_default, status, latency_ms, status_error, checked_at, at, key))
            audit(db, "system", "更新 AI 模型", f"{data.name} ({data.model})", actor=actor(request))
            row = db.execute("SELECT * FROM ai_models WHERE id=?", (key,)).fetchone()
        if data.test_after_save:
            return probe_saved_model(key)["model"]
        return ai_model_public(row, include_url=True)

    @app.post("/api/settings/ai/models/{key}/default", dependencies=admin_only_dep)
    def set_default_ai_model(key: str, request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中配置 AI 模型")
        with store.connect(write=True) as db:
            row = require_row(db, "ai_models", key)
            db.execute("UPDATE ai_models SET is_default=0")
            db.execute("UPDATE ai_models SET is_default=1, enabled=1, updated=? WHERE id=?", (now(), key))
            audit(db, "system", "设为默认 AI 模型", f"{row['name']} ({row['model']})", actor=actor(request))
            updated = db.execute("SELECT * FROM ai_models WHERE id=?", (key,)).fetchone()
        return ai_model_public(updated, include_url=True)

    @app.post("/api/settings/ai/models/{key}/test", dependencies=admin_only_dep)
    def test_saved_ai_model(key: str, request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中测试 AI 模型")
        require_https_or_local(request, "请通过 HTTPS 控制台测试 AI 模型")
        if not assistant_slots.acquire(blocking=False):
            fail(429, "AI 请求较多，请稍后重试")
        try:
            return probe_saved_model(key)
        finally:
            assistant_slots.release()

    @app.post("/api/settings/ai/models/test-all", dependencies=admin_only_dep)
    def test_all_ai_models(request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中测试 AI 模型")
        require_https_or_local(request, "请通过 HTTPS 控制台测试 AI 模型")
        with store.connect() as db:
            keys = [r[0] for r in db.execute("SELECT id FROM ai_models WHERE enabled=1 ORDER BY is_default DESC")]
        results = []
        for key in keys:
            results.append(probe_saved_model(key))
        return {"results": results}

    @app.delete("/api/settings/ai/models/{key}", dependencies=admin_only_dep)
    def delete_ai_model(key: str, request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中管理 AI 模型")
        with store.connect(write=True) as db:
            row = require_row(db, "ai_models", key)
            db.execute("DELETE FROM ai_models WHERE id=?", (key,))
            if row["is_default"]:
                nxt = db.execute("SELECT id FROM ai_models WHERE enabled=1 ORDER BY updated DESC LIMIT 1").fetchone()
                if nxt:
                    db.execute("UPDATE ai_models SET is_default=1 WHERE id=?", (nxt["id"],))
            audit(db, "system", "删除 AI 模型", f"{row['name']} ({row['model']})", actor=actor(request))
        return {"ok": True}

    def ai_settings_view(config: AIConfig, row):
        return {
            "demo": settings.demo,
            "origin": config.origin,
            "enabled": config.enabled,
            "provider": config.provider,
            "base_url": config.base_url,
            "model": config.model,
            "has_api_key": bool(config.api_key),
            "ready": ai_ready(config),
            "updated": row["updated"] if row else None,
        }

    @app.get("/api/settings/ai", dependencies=admin_only_dep)
    def read_ai_settings():
        with store.connect() as db:
            try:
                config, row = load_ai_config(db)
            except RemoteError as exc:
                fail(500, str(exc))
        return ai_settings_view(config, row)

    @app.put("/api/settings/ai", dependencies=admin_only_dep)
    def update_ai_settings(data: AISettingsInput, request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中配置 AI 模型")
        require_https_or_local(request, "请通过 HTTPS 控制台配置 AI 模型")
        try:
            base_url = validate_base_url(data.base_url)
        except ValueError as exc:
            fail(422, str(exc))
        at = now()
        submitted_key = data.api_key.get_secret_value().strip() if data.api_key else ""
        with store.connect(write=True) as db:
            existing = db.execute("SELECT * FROM ai_settings WHERE id=1").fetchone()
            if data.clear_api_key:
                encrypted = None
                has_key = False
            elif submitted_key:
                encrypted = vault.seal_secret("ai_api_key", submitted_key)
                has_key = True
            elif existing and existing["api_key"]:
                encrypted = existing["api_key"]
                has_key = True
            else:
                encrypted = None
                has_key = False
            if data.enabled and not has_key and not is_loopback_url(base_url):
                fail(422, "启用远程模型接口时请填写 API Key")
            db.execute("""INSERT OR REPLACE INTO ai_settings(id,enabled,provider,base_url,model,api_key,updated)
                          VALUES(1,?,?,?,?,?,?)""",
                       (int(data.enabled), data.provider, base_url, data.model, encrypted, at))
            default_row = db.execute("SELECT id FROM ai_models WHERE is_default=1 LIMIT 1").fetchone()
            if default_row:
                db.execute("""UPDATE ai_models SET name=?,provider=?,base_url=?,model=?,api_key=?,enabled=?,updated=?
                              WHERE id=?""",
                           (data.model, data.provider, base_url, data.model, encrypted, int(data.enabled), at, default_row["id"]))
            else:
                db.execute("""INSERT INTO ai_models
                    (id,name,provider,base_url,model,api_key,enabled,is_default,status,created,updated)
                    VALUES('default-model',?,?,?,?,?,?,1,'unknown',?,?)""",
                    (data.model, data.provider, base_url, data.model, encrypted, int(data.enabled), at, at))
            audit(db, "system", "更新 AI 模型配置",
                  f"{data.model} · {'已启用' if data.enabled else '已停用'}", actor=actor(request))
            config, row = load_ai_config(db)
        return ai_settings_view(config, row)

    @app.post("/api/settings/ai/test", dependencies=admin_only_dep)
    def test_ai_settings(data: AITestInput, request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中测试 AI 模型")
        require_https_or_local(request, "请通过 HTTPS 控制台测试 AI 模型")
        try:
            base_url = validate_base_url(data.base_url)
        except ValueError as exc:
            fail(422, str(exc))
        submitted_key = data.api_key.get_secret_value().strip() if data.api_key else ""
        api_key = submitted_key
        if not api_key and data.use_saved_key:
            with store.connect() as db:
                row = db.execute("SELECT api_key FROM ai_settings WHERE id=1").fetchone()
            if row and row["api_key"]:
                try:
                    api_key = vault.open_secret("ai_api_key", row["api_key"])
                except RemoteError as exc:
                    fail(500, str(exc))
            elif settings.ai_key and base_url == DEFAULT_BASE_URL:
                api_key = settings.ai_key
        if not api_key and not is_loopback_url(base_url):
            fail(422, "测试远程模型接口请先填写 API Key")
        if not assistant_slots.acquire(blocking=False):
            fail(429, "AI 请求较多，请稍后重试")
        try:
            return test_ai_connection(AIConfig(True, data.provider, base_url, data.model, api_key, "test"))
        except ValueError as exc:
            raise HTTPException(502, str(exc)) from None
        finally:
            assistant_slots.release()

    def user_record(row):
        return {
            "id": row["id"], "username": row["username"],
            "display_name": row["display_name"] or row["username"],
            "role": row["role"], "enabled": bool(row["enabled"]),
            "created": row["created"], "updated": row["updated"],
            "builtin": row["id"] == "root",
        }

    @app.get("/api/users", dependencies=admin_only_dep)
    def list_users():
        if settings.demo:
            return {"demo": True, "users": []}
        with store.connect() as db:
            rows = db.execute("SELECT * FROM users ORDER BY id='root' DESC, created ASC").fetchall()
        return {"demo": False, "users": [user_record(row) for row in rows]}

    @app.post("/api/users", status_code=201, dependencies=admin_only_dep)
    def create_user(data: UserCreate, request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中管理用户")
        require_https_or_local(request, "请通过 HTTPS 控制台管理用户")
        key, at = uid(), now()
        display_name = data.display_name or data.username
        pw_hash = hash_password(data.password.get_secret_value())
        with store.connect(write=True) as db:
            if db.execute("SELECT 1 FROM users WHERE username=?", (data.username,)).fetchone():
                fail(409, "用户名已存在")
            db.execute("""INSERT INTO users(id,username,display_name,role,password_hash,enabled,created,updated)
                          VALUES(?,?,?,?,?,?,?,?)""",
                       (key, data.username, display_name, data.role, pw_hash, int(data.enabled), at, at))
            audit(db, "system", "创建用户",
                  f"{data.username}（{'管理员' if data.role == 'admin' else '运维人员'}）", actor=actor(request))
            row = db.execute("SELECT * FROM users WHERE id=?", (key,)).fetchone()
        return user_record(row)

    @app.put("/api/users/{key}", dependencies=admin_only_dep)
    def update_user(key: str, data: UserUpdate, request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中管理用户")
        require_https_or_local(request, "请通过 HTTPS 控制台管理用户")
        if key == "root":
            fail(409, "主管理员账号由 .env 配置管理，不能在此修改")
        me = request.state.user
        if key == me["id"]:
            if data.enabled is False or (data.role is not None and data.role != "admin"):
                fail(409, "不能停用当前登录账号或降级自身权限")
        at = now()
        with store.connect(write=True) as db:
            row = require_row(db, "users", key)
            display_name = row["display_name"] if data.display_name is None else (data.display_name or row["username"])
            role = row["role"] if data.role is None else data.role
            enabled = bool(row["enabled"]) if data.enabled is None else data.enabled
            pw_hash = hash_password(data.password.get_secret_value()) if data.password else row["password_hash"]
            revoke = (data.password is not None or role != row["role"] or not enabled)
            db.execute("UPDATE users SET display_name=?,role=?,enabled=?,password_hash=?,updated=? WHERE id=?",
                       (display_name, role, int(enabled), pw_hash, at, key))
            if revoke:
                db.execute("DELETE FROM sessions WHERE user_id=?", (key,))
            changes = []
            if role != row["role"]:
                changes.append("管理员" if role == "admin" else "运维人员")
            if bool(row["enabled"]) != enabled:
                changes.append("已启用" if enabled else "已停用")
            if data.password is not None:
                changes.append("已重置密码")
            detail = row["username"] + (" · " + "，".join(changes) if changes else "")
            audit(db, "system", "更新用户", detail, actor=actor(request))
            updated = db.execute("SELECT * FROM users WHERE id=?", (key,)).fetchone()
        return user_record(updated)

    @app.delete("/api/users/{key}", dependencies=admin_only_dep)
    def delete_user(key: str, request: Request):
        if settings.demo:
            fail(409, "请在真实数据模式中管理用户")
        if key == "root":
            fail(409, "不能删除主管理员账号")
        if key == request.state.user["id"]:
            fail(409, "不能删除当前登录账号")
        with store.connect(write=True) as db:
            row = require_row(db, "users", key)
            db.execute("DELETE FROM sessions WHERE user_id=?", (key,))
            db.execute("DELETE FROM users WHERE id=?", (key,))
            audit(db, "system", "删除用户", row["username"], actor=actor(request))
        return {"ok": True}

    @app.put("/api/account/password", dependencies=user_dep)
    def change_own_password(data: PasswordChange, request: Request):
        if settings.demo:
            fail(409, "样例模式不支持修改密码")
        require_https_or_local(request, "请通过 HTTPS 控制台修改密码")
        me = request.state.user
        if me["id"] == "root":
            fail(409, "主管理员密码请在 .env 中修改 OPS_ADMIN_PASSWORD 后重启服务")
        current_token = digest(request.cookies.get(COOKIE, ""))
        with store.connect(write=True) as db:
            row = require_row(db, "users", me["id"])
            if not verify_password(data.current_password.get_secret_value(), row["password_hash"]):
                fail(401, "当前密码不正确")
            db.execute("UPDATE users SET password_hash=?,updated=? WHERE id=?",
                       (hash_password(data.new_password.get_secret_value()), now(), me["id"]))
            db.execute("DELETE FROM sessions WHERE user_id=? AND token!=?", (me["id"], current_token))
            audit(db, "system", "修改登录密码", me["username"], actor=me["username"])
        return {"ok": True}

    def terminal_assistant_context(key, request, model_id=None):
        if settings.demo:
            fail(403, "请在真实控制台使用终端助手")
        require_https_or_local(request, "请通过 HTTPS 控制台使用终端助手")
        with store.connect() as db:
            require_server(db, key)
            eligible = db.execute("""SELECT 1 FROM remote_collectors WHERE server_id=?
                                    AND method='ssh' AND fingerprint IS NOT NULL""", (key,)).fetchone()
            if not eligible:
                fail(409, "请先完成该资产的 SSH 接入")
            try:
                config, model_row = load_ai_config(db, model_id)
            except RemoteError:
                config, model_row = AIConfig(False, "openai_compatible", DEFAULT_BASE_URL, settings.ai_model, "", "none"), None
            picker = picker_models_payload(db)
        return ("ai" if ai_ready(config) else "local"), config, model_row, picker

    @app.get("/api/servers/{key}/terminal-assistant", dependencies=user_dep)
    def terminal_assistant_mode(key: str, request: Request):
        source, config, _, picker = terminal_assistant_context(key, request)
        return {"source": source, "model": config.model if source == "ai" else None,
                "default_id": picker["default_id"], "models": picker["models"]}

    @app.post("/api/servers/{key}/terminal-assistant", dependencies=user_dep)
    def terminal_assistant(key: str, data: TerminalQuestion, request: Request):
        source, config, model_row, _ = terminal_assistant_context(key, request, data.model_id)
        if not data.use_model or data.model_id == "local":
            source = "local"
        if data.mode == "command" and not data.question:
            fail(422, "请描述需要检查的内容")
        if data.mode == "analysis" and not data.output.strip():
            fail(422, "请选择需要分析的终端输出")
        output = data.output if data.mode == "analysis" else ""
        if not assistant_slots.acquire(blocking=False):
            fail(429, "终端助手正在处理其他请求，请稍后重试")
        try:
            t0 = time.monotonic()
            result = advise(settings, data.mode, data.question, output, source, config=config)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            if model_row is not None and "id" in model_row.keys() and model_row["id"] != 1 and data.use_model and data.model_id != "local":
                with store.connect(write=True) as db:
                    if result["source"] == "ai":
                        db.execute("UPDATE ai_models SET status='ok',latency_ms=?,status_error=NULL,checked_at=? WHERE id=?",
                                   (elapsed_ms, now(), model_row["id"]))
                    elif result.get("failure_kind") == "connection":
                        db.execute("UPDATE ai_models SET status='error',status_error=?,checked_at=? WHERE id=?",
                                   ("模型接口不可达或鉴权失败", now(), model_row["id"]))
            result["model"] = config.model if result["source"] == "ai" else None
            return result
        finally:
            assistant_slots.release()

    @app.websocket("/api/servers/{key}/terminal")
    async def server_terminal(websocket: WebSocket, key: str):
        local = {"127.0.0.1", "::1", "localhost"}
        secure = websocket.url.scheme == "wss"
        same_origin = websocket.headers.get("origin") == (
            ("https://" if secure else "http://") + websocket.url.netloc)
        local_connection = settings.allow_lan_http or (
            websocket.url.hostname in local and
            websocket.client is not None and websocket.client.host in local
        )
        token = websocket.cookies.get(COOKIE, "")
        if settings.demo or not same_origin or not (secure or local_connection) or len(token) != 43:
            await websocket.close(code=1008)
            return

        def check_access(version=None):
            with store.connect() as db:
                user = session_user(db, token)
                if not user:
                    return False, None, None
                asset = db.execute("""SELECT s.id,s.address,s.name,r.port,r.credentials,r.fingerprint,r.version
                                      FROM servers s JOIN remote_collectors r ON s.id=r.server_id
                                      WHERE s.id=? AND r.method='ssh' AND r.fingerprint IS NOT NULL""",
                                   (key,)).fetchone()
                if version is not None:
                    return bool(asset and asset["version"] == version), None, user
                return True, asset, user

        authenticated, asset, ws_user = await to_thread.run_sync(check_access)
        if not authenticated:
            await websocket.close(code=1008)
            return
        await websocket.accept()

        async def status(kind, message):
            await websocket.send_json({"type": kind, "message": message})

        if not asset or not terminal_slots.acquire(blocking=False):
            error = "终端会话较多，请稍后重试" if asset else "该资产需要先完成 SSH 接入"
            await status("error", error)
            await websocket.close(code=1008)
            return

        def record(title):
            with store.connect(write=True) as db:
                audit(db, "server", title, asset["name"] + " · " + asset["address"], actor=ws_user["username"])

        def still_allowed():
            return check_access(asset["version"])[0]

        stack = ExitStack()
        connected = False
        try:
            channel = await to_thread.run_sync(open_shell, stack, asset, vault)
            if not await to_thread.run_sync(still_allowed):
                await status("error", "控制台会话或 SSH 配置已变更")
                return
            await to_thread.run_sync(record, "打开 SSH 终端")
            connected = True
            await status("ready", "SSH 已连接")
            message = await relay(websocket, channel, still_allowed)
            if message:
                await status("exit", message)
        except WebSocketDisconnect:
            pass
        except (OSError, RemoteError, paramiko.SSHException, EOFError) as exc:
            with suppress(WebSocketDisconnect, OSError):
                await status("error", terminal_error(exc))
        finally:
            with CancelScope(shield=True):
                try:
                    await to_thread.run_sync(stack.close)
                    if connected:
                        await to_thread.run_sync(record, "关闭 SSH 终端")
                finally:
                    terminal_slots.release()
                    with suppress(WebSocketDisconnect, OSError, RuntimeError):
                        await websocket.close()

    app.mount("/", StaticFiles(directory=Path(__file__).parent / "web", html=True), name="console")
    return app

