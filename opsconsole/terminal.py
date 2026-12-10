import asyncio
import json
from contextlib import ExitStack, suppress

import paramiko
from anyio import to_thread

from .remote import HostIdentity, RemoteError, ssh_connection, ssh_request_timeout

FRAME_SIZE = 16384


def open_shell(stack, asset, vault):
    username, password = vault.open(asset["id"], asset["credentials"])
    connection, sock = stack.enter_context(ssh_connection(
        asset["address"], asset["port"], username, password, asset["fingerprint"]))
    channel = connection.open_session(timeout=5)
    # Closing the per-terminal transport also closes its only channel.
    channel.set_combine_stderr(True)
    with ssh_request_timeout(sock):
        channel.get_pty(term="xterm-256color", width=80, height=24)
        channel.invoke_shell()
    channel.settimeout(3)
    return channel


def apply_input(channel, event):
    chunk = event.get("bytes")
    if chunk is not None:
        if len(chunk) > FRAME_SIZE:
            raise RemoteError("终端输入过长")
        if chunk:
            channel.sendall(chunk)
        return
    try:
        control = json.loads(event["text"])
        if control.get("type") == "resize":
            cols, rows = control["cols"], control["rows"]
            if type(cols) is int and type(rows) is int and 2 <= cols <= 500 and 2 <= rows <= 250:
                channel.resize_pty(width=cols, height=rows)
                return
    except (ValueError, AttributeError, KeyError, TypeError):
        pass
    raise RemoteError("无效的终端控制消息")


async def relay(websocket, channel, check_access):
    loop = asyncio.get_running_loop()
    incoming = asyncio.create_task(websocket.receive())
    next_check = loop.time()
    try:
        while True:
            if loop.time() >= next_check:
                if not await to_thread.run_sync(check_access):
                    return "控制台会话或 SSH 配置已变更"
                next_check = loop.time() + 2
            if incoming.done():
                event = incoming.result()
                if event["type"] == "websocket.disconnect":
                    return None
                await to_thread.run_sync(apply_input, channel, event)
                incoming = asyncio.create_task(websocket.receive())
            if channel.recv_ready():
                chunk = channel.recv(FRAME_SIZE)
                if chunk:
                    await asyncio.wait_for(websocket.send_bytes(chunk), timeout=10)
            elif channel.closed or channel.exit_status_ready():
                return "远程会话已结束"
            else:
                await asyncio.wait((incoming,), timeout=.04)
    finally:
        incoming.cancel()
        with suppress(asyncio.CancelledError):
            await incoming


def terminal_error(error):
    if isinstance(error, HostIdentity):
        return "SSH 主机指纹已变更，请核对后在资产详情更新远程凭据"
    if isinstance(error, RemoteError):
        return str(error)
    if isinstance(error, paramiko.AuthenticationException):
        return "SSH 认证失败，请检查该资产的远程凭据"
    if isinstance(error, TimeoutError):
        return "SSH 连接或终端响应超时"
    if isinstance(error, paramiko.SSHException):
        return "无法打开交互 Shell，请检查该账号的 SSH 登录及终端权限"
    return "SSH 连接中断，请检查目标服务器状态"
