import json
import ipaddress
import os
import re
from pathlib import Path

NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
BASE = Path(__file__).resolve().parent.parent
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
INITIAL_ADMIN_PASSWORD = "123456"


def safe_name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError("HAProxy 标识只能使用字母、数字、点、横线和下划线")
    return value


def canonical_address(value):
    value = value.strip().casefold()
    try:
        return ipaddress.ip_address(value).compressed
    except ValueError:
        if len(value) > 253 or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in value.rstrip(".").split(".")
        ):
            raise ValueError("请输入有效的 IP 地址或主机名") from None
        return value.rstrip(".")


class Settings:
    def __init__(self, demo=False, database=None):
        self.demo = demo
        self.database = Path(database or os.getenv("OPS_DB") or BASE / "data" /
                             ("preview.sqlite3" if demo else "ops.sqlite3"))
        self.secure = os.getenv("OPS_SECURE_COOKIE", "0") == "1"
        self.allow_lan_http = os.getenv("OPS_ALLOW_LAN_HTTP", "0") == "1"
        self.username = os.getenv("OPS_ADMIN_USERNAME", "admin").strip()
        self.password = os.getenv("OPS_ADMIN_PASSWORD", INITIAL_ADMIN_PASSWORD)
        if not demo:
            if not 1 <= len(self.username) <= 100 or not 1 <= len(self.password) <= 512:
                raise ValueError("请检查 .env 中的管理员用户名和密码长度")
            if self.secure and len(self.password) < 16:
                raise ValueError("HTTPS 对外部署请在 .env 中设置至少 16 字符的 OPS_ADMIN_PASSWORD")
        self.offline = int(os.getenv("OPS_OFFLINE_SECONDS", "120"))
        self.keep_days = int(os.getenv("OPS_METRICS_DAYS", "14"))
        self.remote_key = os.getenv("OPS_REMOTE_KEY", "")
        self.winrm_ca = os.getenv("OPS_WINRM_CA", "")
        self.ai_key = os.getenv("OPS_AI_API_KEY", "").strip()
        self.ai_model = os.getenv("OPS_AI_MODEL", "gpt-4.1-mini").strip() or "gpt-4.1-mini"
        if self.offline < 30 or self.keep_days < 1:
            raise ValueError("OPS_OFFLINE_SECONDS 须至少 30，OPS_METRICS_DAYS 须至少 1")
        path = os.getenv("OPS_CLUSTERS_FILE")
        self.clusters = []
        if not demo and path:
            self.clusters = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            if not isinstance(self.clusters, list):
                raise ValueError("集群清单须为数组")
            used_ids = set()
            used_backends = set()
            for cluster in self.clusters:
                cid = safe_name(cluster["id"])
                backend = safe_name(cluster["backend"])
                socket_path = cluster["socket"]
                slots = cluster["slots"]
                if (cid in used_ids or (socket_path, backend) in used_backends or
                        not socket_path.startswith("/") or not slots or
                        len(set(slots.values())) != len(slots) or
                        len(set(canonical_address(address) for address in slots)) != len(slots) or
                        not 1 <= int(cluster.get("min_members", 1)) <= len(slots) or
                        not 1 <= int(cluster.get("verify_seconds", 25)) <= 180):
                    raise ValueError(f"集群清单配置无效：{cid}")
                used_ids.add(cid)
                used_backends.add((socket_path, backend))
                for slot in slots.values():
                    safe_name(slot)
                cluster["slots"] = {canonical_address(address): slot for address, slot in slots.items()}
        self.smtp_host = os.getenv("OPS_SMTP_HOST", "")
        self.smtp_port = int(os.getenv("OPS_SMTP_PORT", "587"))
        self.smtp_mode = os.getenv("OPS_SMTP_MODE", "starttls")
        if self.smtp_mode not in {"starttls", "ssl"}:
            raise ValueError("OPS_SMTP_MODE 须为 starttls 或 ssl")
        self.smtp_user = os.getenv("OPS_SMTP_USER", "")
        self.smtp_password = os.getenv("OPS_SMTP_PASSWORD", "")
        self.smtp_from = os.getenv("OPS_SMTP_FROM", "")
        self.smtp_to = [item.strip() for item in os.getenv("OPS_SMTP_TO", "").split(",") if item.strip()]
        self.wecom_key = os.getenv("OPS_WECOM_KEY", "")
        if self.wecom_key and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", self.wecom_key):
            raise ValueError("OPS_WECOM_KEY 格式无效")

    @property
    def channels(self):
        return {"email": bool(self.smtp_host and self.smtp_from and self.smtp_to),
                "wecom": bool(self.wecom_key)}

