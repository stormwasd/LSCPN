import csv
import json
import os
import smtplib
import socket
import ssl
import tempfile
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import NamedTuple
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .config import canonical_address


@dataclass(frozen=True)
class NotificationConfig:
    smtp_host: str
    smtp_port: int
    smtp_mode: str
    smtp_user: str
    smtp_password: str
    smtp_from: str
    smtp_to: list
    wecom_key: str
    email_origin: str = "none"
    wecom_origin: str = "none"
    updated: int | None = None

    @property
    def channels(self):
        return {
            "email": bool(self.smtp_host and self.smtp_from and self.smtp_to),
            "wecom": bool(self.wecom_key),
        }


def extract_wecom_key(raw):
    value = (raw or "").strip()
    if not value:
        return ""
    if "://" in value:
        parsed = urlsplit(value)
        keys = parse_qs(parsed.query).get("key", [])
        value = keys[0].strip() if keys else ""
    return value


def resolve_notification_config(settings, db_row=None, vault=None):
    if db_row is not None and db_row["email_override"]:
        smtp_password = vault.open_secret("smtp_password", db_row["smtp_password"]) if db_row["smtp_password"] else ""
        smtp_host = db_row["smtp_host"]
        smtp_port = int(db_row["smtp_port"])
        smtp_mode = db_row["smtp_mode"]
        smtp_user = db_row["smtp_user"]
        smtp_from = db_row["smtp_from"]
        smtp_to = [item.strip() for item in db_row["smtp_to"].split(",") if item.strip()]
        email_origin = "db" if (smtp_host and smtp_from and smtp_to) else "none"
    else:
        smtp_host = settings.smtp_host
        smtp_port = settings.smtp_port
        smtp_mode = settings.smtp_mode
        smtp_user = settings.smtp_user
        smtp_password = settings.smtp_password
        smtp_from = settings.smtp_from
        smtp_to = list(settings.smtp_to)
        email_origin = "env" if settings.channels["email"] else "none"

    if db_row is not None and db_row["wecom_override"]:
        wecom_key = vault.open_secret("wecom_key", db_row["wecom_key"]) if db_row["wecom_key"] else ""
        wecom_origin = "db" if wecom_key else "none"
    else:
        wecom_key = settings.wecom_key
        wecom_origin = "env" if settings.channels["wecom"] else "none"

    return NotificationConfig(
        smtp_host=smtp_host, smtp_port=smtp_port, smtp_mode=smtp_mode,
        smtp_user=smtp_user, smtp_password=smtp_password, smtp_from=smtp_from,
        smtp_to=smtp_to, wecom_key=wecom_key,
        email_origin=email_origin, wecom_origin=wecom_origin,
        updated=db_row["updated"] if db_row else None,
    )


class IntegrationError(Exception):
    pass


class BackendServer(NamedTuple):
    state: str
    sessions: int
    checked: bool


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send(settings, channel, title, message):
    if channel == "wecom":
        url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=" + settings.wecom_key
        payload = {"msgtype": "text", "text": {"content": f"{title}\n{message}"}}
        req = Request(url, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
        try:
            with build_opener(NoRedirect).open(req, timeout=10) as response:
                result = json.loads(response.read(32768))
        except HTTPError as exc:
            raise IntegrationError(f"企业微信返回 HTTP {exc.code}") from None
        if result.get("errcode") != 0:
            code = result.get("errcode")
            raise IntegrationError(f"企业微信拒绝消息（错误码 {code if isinstance(code, int) else '未知'}）")
        return

    email = EmailMessage()
    email["Subject"] = title
    email["From"] = settings.smtp_from
    email["To"] = ", ".join(settings.smtp_to)
    email.set_content(message)
    context = ssl.create_default_context()
    if settings.smtp_mode == "ssl":
        client = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=10, context=context)
    else:
        client = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10)
    with client:
        if settings.smtp_mode == "starttls":
            client.starttls(context=context)
        if settings.smtp_user:
            client.login(settings.smtp_user, settings.smtp_password)
        refused = client.send_message(email)
        if refused:
            raise IntegrationError("SMTP 拒绝了部分收件人")


class HAProxy:
    def __init__(self, config):
        self.config = config
        self.backend = config["backend"]

    def command(self, command):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(4)
            client.connect(self.config["socket"])
            client.sendall((command + "\n").encode())
            client.shutdown(socket.SHUT_WR)
            result = bytearray()
            while chunk := client.recv(8192):
                result.extend(chunk)
                if len(result) > 16 * 1024 * 1024:
                    raise IntegrationError("HAProxy 返回的数据过大")
        return result.decode("utf-8", errors="replace").strip()

    def read(self, verify_mapping=False):
        output = self.command("show stat")
        if not output.startswith("# "):
            raise IntegrationError("HAProxy 未返回统计表")
        rows = csv.DictReader(output[2:].splitlines())
        slots = {slot: address for address, slot in self.config["slots"].items()}
        result = {}
        for row in rows:
            if row["pxname"] != self.backend or row.get("type") != "2":
                continue
            if row["svname"] not in slots:
                raise IntegrationError("HAProxy 有节点未列入集群清单")
            status = row["status"].split()[0]
            state = "standby" if status == "MAINT" else "unhealthy"
            if status == "DRAIN":
                state = "drain"
            # UP 可能来自未配置检查的服务器。必须看到成功的主动检查。
            checked = row.get("check_status") in {"L4OK", "L6OK", "L7OK"}
            if status == "UP" and checked:
                state = "ready"
            result[slots[row["svname"]]] = BackendServer(state, int(row["scur"] or 0), checked)
        if len(result) != len(slots):
            raise IntegrationError("HAProxy 缺少集群清单中的节点")
        if verify_mapping:
            self.verify_mapping(slots)
        return result

    def verify_mapping(self, slots):
        output = self.command("show servers state " + self.backend).splitlines()
        if len(output) < 3 or output[0] != "1" or not output[1].startswith("# "):
            raise IntegrationError("HAProxy 未返回可验证的节点地址")
        fields = output[1][2:].split()
        verified = set()
        for line in output[2:]:
            row = dict(zip(fields, line.split()))
            if row.get("be_name") != self.backend or row.get("srv_name") not in slots:
                continue
            slot = row["srv_name"]
            expected = slots[slot]
            actual = set()
            for key in ("srv_addr", "srv_fqdn"):
                try:
                    actual.add(canonical_address(row.get(key, "")))
                except ValueError:
                    pass
            if expected not in actual:
                raise IntegrationError(f"HAProxy 槽位 {slot} 的目标地址与清单不符")
            verified.add(slot)
        if verified != slots.keys():
            raise IntegrationError("无法核对 HAProxy 全部槽位的目标地址")

    def set(self, address, state):
        self.set_attribute(address, "state", state)

    def reset_health(self, address):
        self.set_attribute(address, "health", "down")

    def set_attribute(self, address, attribute, value):
        slot = self.config["slots"][address]
        output = self.command(f"set server {self.backend}/{slot} {attribute} {value}")
        if output:
            raise IntegrationError("HAProxy 拒绝更新节点状态，请检查管理套接字权限")

    def persist(self):
        if not self.config.get("state_file"):
            return
        path = Path(self.config["state_file"])
        content = self.command("show servers state")
        if not content.splitlines() or content.splitlines()[0] != "1":
            raise IntegrationError("HAProxy 未导出有效的节点状态文件")
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf8") as file:
                temp = file.name
                file.write(content + "\n")
                file.flush()
                os.fsync(file.fileno())
            if path.exists():
                os.chmod(temp, path.stat().st_mode & 0o777)
            else:
                os.chmod(temp, 0o640)
            os.replace(temp, path)
        finally:
            if temp and os.path.exists(temp):
                os.unlink(temp)

