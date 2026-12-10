import base64
import hashlib
import hmac
import json
import os
import shlex
import socket
import time
from contextlib import contextmanager, suppress
from threading import Timer

import paramiko
import requests
from cryptography.fernet import Fernet, InvalidToken
from pydantic import ValidationError
from winrm.exceptions import InvalidCredentialsError, WinRMOperationTimeoutError, WinRMTransportError
from winrm.protocol import Protocol

from .samples import Sample

LINUX = """set -eu
export LC_ALL=C
cpu() { awk 'NR==1 { print $2, $3, $4, $5, $6, $7, $8, $9; exit }' /proc/stat; }
net() { awk -F: 'NR>2 { gsub(/[[:space:]]/, "", $1); if ($1 != "lo") { split($2, v, " "); rx+=v[1]; tx+=v[9] } }
  END { printf "%.0f %.0f\\n", rx, tx }' /proc/net/dev; }
cpu
net
cut -d ' ' -f 1 /proc/uptime
sleep 1
cpu
net
cut -d ' ' -f 1 /proc/uptime
awk '/^MemTotal:/{total=$2} /^MemAvailable:/{available=$2; seen=1}
  END { if (!total || !seen) exit 1; printf "%.3f\\n", 100*(1-available/total) }' /proc/meminfo
df -Pk / | awk 'NR==2 { sub(/%$/, "", $5); print $5 }'
hostname
uname -sr
if command -v nvidia-smi >/dev/null 2>&1; then
  nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total,power.draw,temperature.gpu --format=csv,noheader,nounits 2>/dev/null | awk -F',' '{if($1~/[0-9]/){u=$1+0;if(!uc||u>umax)umax=u;usum+=u;uc++} if($2~/[0-9]/&&$3~/[0-9]/&&($3+0)>0){mu+=$2+0;mt+=$3+0} if($4~/[0-9]/){psum+=$4+0;pc++} if($5~/[0-9]/){t=$5+0;if(!tc||t>tmax)tmax=t;tc++}} END{if(uc||mt>0){uout=uc?sprintf("%.1f",(umax>0&&usum/uc<1?umax:usum/uc)):"-"; mout=mt>0?sprintf("%.1f",100*mu/mt):"-"; pout=pc?sprintf("%.1f",psum):"-"; tout=tc?sprintf("%.1f",tmax):"-"; printf "%s %s %s %s\\n",uout,mout,pout,tout}else print "- - - -"}' 2>/dev/null || echo "- - - -"
elif command -v npu-smi >/dev/null 2>&1; then
  npu-smi info 2>/dev/null | awk '/[0-9]+[[:space:]]+[0-9]+[[:space:]]+[0-9]+\\.[0-9]+/{printf "%.1f 0.0 %.1f %.1f\\n",$10+0,$3+0,$4+0; found=1; exit} END{if(!found) print "- - - -"}' 2>/dev/null || echo "- - - -"
else
  echo "- - - -"
fi
"""

WINDOWS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$os = Get-CimInstance Win32_OperatingSystem
$cpu = Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'"
$disk = Get-CimInstance Win32_LogicalDisk | Where-Object DeviceID -eq $os.SystemDrive
$net = Get-CimInstance Win32_PerfFormattedData_Tcpip_NetworkInterface
@{
  cpu = [double]$cpu.PercentProcessorTime
  memory = 100 * (1 - $os.FreePhysicalMemory / $os.TotalVisibleMemorySize)
  disk = 100 * (1 - $disk.FreeSpace / $disk.Size)
  rx_bps = [double]($net | Measure-Object BytesReceivedPersec -Sum).Sum
  tx_bps = [double]($net | Measure-Object BytesSentPersec -Sum).Sum
  uptime = [long]((Get-Date) - $os.LastBootUpTime).TotalSeconds
  hostname = $env:COMPUTERNAME
  platform = $os.Caption
} | ConvertTo-Json -Compress
"""

MAX_OUTPUT = 65536


class RemoteError(Exception):
    pass


class HostIdentity(RemoteError):
    def __init__(self, fingerprint, changed=False):
        super().__init__("SSH 主机指纹与已确认的指纹不同" if changed else "请核对并确认 SSH 主机指纹")
        self.fingerprint = fingerprint
        self.changed = changed


class CredentialVault:
    def __init__(self, store):
        self.store = store
        self.cipher = None

    def start(self):
        if self.store.settings.demo:
            return
        key = self.store.settings.remote_key
        if not key:
            path = self.store.path.with_suffix(self.store.path.suffix + ".remote.key")
            if not path.exists():
                with self.store.connect() as db:
                    has_remote = db.execute("SELECT 1 FROM remote_collectors LIMIT 1").fetchone()
                    has_ai = db.execute("SELECT 1 FROM ai_settings WHERE api_key IS NOT NULL LIMIT 1").fetchone()
                    has_models = db.execute("SELECT 1 FROM ai_models WHERE api_key IS NOT NULL LIMIT 1").fetchone()
                    has_notify = db.execute("""SELECT 1 FROM notification_settings
                                               WHERE smtp_password IS NOT NULL OR wecom_key IS NOT NULL LIMIT 1""").fetchone()
                    if has_remote or has_ai or has_models or has_notify:
                        raise RuntimeError("缺少远程采集密钥，请恢复密钥文件或设置 OPS_REMOTE_KEY")
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                with os.fdopen(os.open(path, flags, 0o600), "wb") as handle:
                    handle.write(Fernet.generate_key())
                    handle.flush()
                    os.fsync(handle.fileno())
            key = path.read_bytes().strip()
        self.cipher = Fernet(key)

    def seal(self, server_id, username, password):
        if self.store.settings.demo:
            return b""
        return self.cipher.encrypt(json.dumps([server_id, username, password]).encode())

    def open(self, server_id, encrypted):
        try:
            owner, username, password = json.loads(self.cipher.decrypt(encrypted))
            if owner != server_id:
                raise ValueError
        except (InvalidToken, ValueError, TypeError):
            raise RemoteError("采集凭据无法解密，请检查控制台密钥并重新配置凭据") from None
        return username, password

    def seal_secret(self, scope, value):
        if self.store.settings.demo:
            return b""
        return self.cipher.encrypt(json.dumps(["secret:" + scope, value]).encode())

    def open_secret(self, scope, encrypted):
        try:
            owner, value = json.loads(self.cipher.decrypt(encrypted))
            if owner != "secret:" + scope or not isinstance(value, str):
                raise ValueError
        except (InvalidToken, ValueError, TypeError):
            raise RemoteError("凭据无法解密，请检查控制台密钥并重新配置") from None
        return value


def _opt_float(token):
    if not token or token == "-":
        return None
    try:
        value = float(token)
        return value if value >= 0 else None
    except ValueError:
        return None


def linux_sample(output, rtt_ms=None):
    lines = output.splitlines()
    if len(lines) < 10:
        raise ValueError
    first, net_first, start, last, net_last, stop, memory, disk, hostname, platform = lines[:10]
    cpu_delta = [int(b) - int(a) for a, b in zip(first.split(), last.split(), strict=True)]
    if len(cpu_delta) != 8 or sum(cpu_delta) <= 0:
        raise ValueError
    idle = cpu_delta[3] + cpu_delta[4]
    interval = float(stop) - float(start)
    if interval <= 0:
        raise ValueError
    rx, tx = [max(0, int(b) - int(a)) / interval
              for a, b in zip(net_first.split(), net_last.split(), strict=True)]
    gpu_util = gpu_mem = power_w = temp_c = None
    if len(lines) >= 11:
        parts = lines[10].split()
        if len(parts) >= 4:
            gpu_util = _opt_float(parts[0])
            gpu_mem = _opt_float(parts[1])
            power_w = _opt_float(parts[2])
            temp_c = _opt_float(parts[3])
            if gpu_util is not None:
                gpu_util = min(100.0, gpu_util)
            if gpu_mem is not None:
                gpu_mem = min(100.0, gpu_mem)
    return Sample(cpu=100 * (1 - idle / sum(cpu_delta)), memory=float(memory), disk=float(disk),
                  rx_bps=rx, tx_bps=tx, uptime=int(float(stop)), hostname=hostname, platform=platform[:100],
                  gpu_util=gpu_util, gpu_mem=gpu_mem, power_w=power_w, temp_c=temp_c,
                  rtt_ms=round(rtt_ms, 2) if rtt_ms is not None else None)


@contextmanager
def ssh_connection(address, port, username, password, fingerprint):
    with socket.create_connection((address, port), timeout=5) as sock, paramiko.Transport(sock) as connection:
        connection.banner_timeout = 5
        connection.auth_timeout = 5
        connection.start_client(timeout=6)
        if not connection.is_active() or not connection.initial_kex_done:
            raise TimeoutError
        host_key = connection.get_remote_server_key()
        encoded = base64.b64encode(hashlib.sha256(host_key.asbytes()).digest()).decode().rstrip("=")
        actual = "SHA256:" + encoded
        if not fingerprint or not hmac.compare_digest(fingerprint, actual):
            raise HostIdentity(actual, changed=bool(fingerprint))
        remaining = connection.auth_password(username, password, fallback=False)
        if remaining or not connection.is_authenticated():
            raise RemoteError("SSH 账号需要额外认证，请使用允许密码认证的账号")
        yield connection, sock


@contextmanager
def ssh_request_timeout(sock, seconds=8):
    def interrupt():
        with suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)

    timer = Timer(seconds, interrupt)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


def ssh_sample(address, port, username, password, fingerprint):
    t0 = time.monotonic()
    with ssh_connection(address, port, username, password, fingerprint) as (connection, sock):
        rtt_ms = (time.monotonic() - t0) * 1000.0
        with connection.open_session(timeout=5) as channel:
            with ssh_request_timeout(sock):
                channel.exec_command("sh -c " + shlex.quote(LINUX))
                deadline = time.monotonic() + 8
                output = bytearray()
                while time.monotonic() < deadline:
                    if channel.recv_stderr_ready():
                        raise RemoteError("SSH 已登录，但读取 Linux 指标时出错，请检查账号权限")
                    if channel.recv_ready():
                        output.extend(channel.recv(MAX_OUTPUT))
                        if len(output) > MAX_OUTPUT:
                            raise RemoteError("SSH 返回的指标超出大小限制")
                        continue
                    if channel.exit_status_ready():
                        if channel.recv_exit_status() != 0:
                            raise RemoteError("SSH 已登录，但读取 Linux 指标时出错，请检查账号权限")
                        return linux_sample(output.decode("utf-8"), rtt_ms=rtt_ms)
                    time.sleep(.05)
                raise TimeoutError


def winrm_sample(settings, address, port, username, password):
    host = f"[{address}]" if ":" in address else address
    protocol = Protocol(
        endpoint=f"https://{host}:{port}/wsman", transport="ntlm", username=username, password=password,
        server_cert_validation="validate", ca_trust_path=settings.winrm_ca or None, proxy=None,
        operation_timeout_sec=4, read_timeout_sec=6, message_encryption="never",
    )
    transport = protocol.transport
    session = transport.build_session()
    session.trust_env = False
    # requests follows redirects by default. Keep NTLM bound to the configured HTTPS endpoint.
    send = session.send

    def send_direct(request, **kwargs):
        kwargs["allow_redirects"] = False
        response = send(request, **kwargs)
        if 300 <= response.status_code < 400:
            response.close()
            raise RemoteError("WinRM HTTPS 地址返回了重定向，请使用目标服务器的地址")
        return response

    session.send = send_direct
    shell = command = None
    try:
        shell = protocol.open_shell(codepage=65001)
        encoded = base64.b64encode(WINDOWS.encode("utf-16-le")).decode("ascii")
        command = protocol.run_command(shell, "powershell.exe", ["-NoProfile", "-NonInteractive", "-EncodedCommand", encoded])
        output = bytearray()
        for _ in range(4):
            try:
                stdout, _, status, finished = protocol.get_command_output_raw(shell, command)
            except WinRMOperationTimeoutError:
                continue
            output.extend(stdout)
            if len(output) > MAX_OUTPUT:
                raise RemoteError("WinRM 返回的指标超出大小限制")
            if finished:
                if status != 0:
                    raise RemoteError("WinRM 已登录，但读取 Windows 指标时出错，请检查 PowerShell 和 CIM 权限")
                return Sample.model_validate_json(bytes(output))
        raise TimeoutError
    finally:
        if command:
            with suppress(Exception):
                protocol.cleanup_command(shell, command)
        if shell:
            with suppress(Exception):
                protocol.close_shell(shell)
        transport.close_session()


def collect(settings, method, address, port, username, password, fingerprint=None):
    if settings.demo:
        # Demonstration requests never dial the entered address.
        cpu = 26 + int(time.time()) % 12
        return Sample(cpu=cpu, memory=42, disk=31, hostname=address[:100],
                      platform="Linux（样例）" if method == "ssh" else "Windows（样例）")
    try:
        if method == "ssh":
            return ssh_sample(address, port, username, password, fingerprint)
        return winrm_sample(settings, address, port, username, password)
    except (paramiko.AuthenticationException, InvalidCredentialsError):
        raise RemoteError("账号或密码认证失败，请检查账号和远程登录权限") from None
    except requests.exceptions.SSLError:
        raise RemoteError("WinRM TLS 证书校验失败，请检查地址、证书及受信任的签发机构") from None
    except (TimeoutError, requests.exceptions.Timeout):
        raise RemoteError("连接或读取超时，请检查网络、管理端口和服务器状态") from None
    except (socket.gaierror, ConnectionError, requests.exceptions.ConnectionError):
        raise RemoteError("无法连接目标服务器，请检查地址、管理端口和防火墙") from None
    except (ValidationError, ValueError, UnicodeError):
        raise RemoteError("服务器返回了无法读取的指标") from None
    except (OSError, paramiko.SSHException, WinRMTransportError, requests.exceptions.RequestException):
        raise RemoteError("远程管理协议连接失败，请检查服务配置和账号权限") from None
