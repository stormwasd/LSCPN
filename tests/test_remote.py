import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from queue import SimpleQueue
from unittest.mock import patch

import paramiko
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from opsconsole.app import create_app
from opsconsole.config import Settings
from opsconsole.remote import LINUX
from opsconsole.store import Store
from opsconsole.worker import Worker

ACTION = {"X-Ops-Action": "1"}
ADMIN = "admin-password-for-test"
ACCOUNT = "monitor"
METRICS = b"100 0 0 900 0 0 0 0\n1000 2000\n300.5\n120 0 0 980 0 0 0 0\n1200 2100\n301.5\n42\n31\nfixture\nLinux 6.0\n"


class SSHFixture(paramiko.ServerInterface):
    def __init__(self, password, output):
        self.password = password
        self.output = output
        self.executed = threading.Event()
        self.auth_attempted = False
        self.interactive = threading.Event()
        self.resized = SimpleQueue()

    def check_auth_password(self, username, password):
        self.auth_attempted = True
        if (username, password) == (ACCOUNT, self.password):
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, channel_id):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        import shlex
        if shlex.split(command.decode()) != ["sh", "-c", LINUX]:
            return False
        channel.sendall(self.output)
        channel.send_exit_status(0)
        self.executed.set()
        return True

    def check_channel_pty_request(self, channel, term, width, height, pixelwidth, pixelheight, modes):
        return term == b"xterm-256color"

    def check_channel_shell_request(self, channel):
        self.interactive.set()
        return True

    def check_channel_window_change_request(self, channel, width, height, pixelwidth, pixelheight):
        self.resized.put((width, height))
        return True

    def respond(self, channel):
        deadline = time.monotonic() + 2
        while not channel.closed and time.monotonic() < deadline:
            if self.interactive.is_set():
                channel.sendall(b"fixture-shell$ ")
                while not channel.closed:
                    chunk = channel.recv(256)
                    if not chunk:
                        return
                    channel.sendall(b"received: " + chunk)
                return
            if self.executed.wait(.05):
                time.sleep(.06)
                return


class RemoteTests(unittest.TestCase):
    def test_remote_registration_and_periodic_sampling_over_ssh(self):
        password = secrets.token_urlsafe(19)
        env = {"OPS_ADMIN_USERNAME": "admin", "OPS_ADMIN_PASSWORD": ADMIN, "OPS_SECURE_COOKIE": "0",
               "OPS_CLUSTERS_FILE": "", "OPS_REMOTE_KEY": ""}
        output = METRICS
        if os.getenv("OPS_TEST_LINUX_METRICS") == "1":
            shell = ["wsl", "--exec", "sh", "-s"] if sys.platform == "win32" else ["sh", "-s"]
            output = subprocess.run(shell, input=LINUX.encode(), capture_output=True, check=True, timeout=15).stdout
        key = paramiko.RSAKey.generate(2048)
        sessions = SimpleQueue()
        stop = threading.Event()

        with socket.socket() as listener, tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, env):
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(.15)
            port = listener.getsockname()[1]

            def serve():
                while not stop.is_set():
                    try:
                        client, _ = listener.accept()
                    except TimeoutError:
                        continue
                    with client, paramiko.Transport(client) as transport:
                        fixture = SSHFixture(password, output)
                        sessions.put(fixture)
                        transport.add_server_key(key)
                        try:
                            transport.start_server(server=fixture)
                            channel = transport.accept(2)
                            if channel:
                                fixture.respond(channel)
                        except (EOFError, OSError, paramiko.SSHException):
                            pass

            listener_thread = threading.Thread(target=serve, daemon=True)
            listener_thread.start()
            try:
                settings = Settings(database=Path(directory) / "test.sqlite3")
                with patch.object(Worker, "collection_interval", 2), TestClient(
                    create_app(settings), base_url="http://127.0.0.1", client=("127.0.0.1", 12345)
                ) as http:
                    self.assertEqual(http.post("/api/login", headers=ACTION, json={"username": "admin", "password": ADMIN}).status_code, 200)
                    remote = {"method": "ssh", "port": port, "username": ACCOUNT, "password": password}
                    asset = {"name": "first", "address": "127.0.0.1", "remote": remote}
                    malformed = http.post("/api/servers", headers=ACTION,
                                          json={"remote": dict(remote, port=70000)})
                    self.assertEqual(malformed.status_code, 422)
                    self.assertNotIn(password, malformed.text)
                    challenge = http.post("/api/servers/connection-test", headers=ACTION, json=asset)
                    self.assertEqual(challenge.status_code, 409)
                    self.assertFalse(sessions.get(timeout=2).auth_attempted)
                    remote["fingerprint"] = challenge.json()["detail"]["fingerprint"]
                    rejected = http.post("/api/servers", headers=ACTION, json=dict(asset, remote=dict(remote, password="bad")))
                    self.assertEqual(rejected.status_code, 502)
                    self.assertTrue(sessions.get(timeout=2).auth_attempted)
                    legacy = http.post("/api/servers", headers=ACTION, json={"name": "first", "address": "127.0.0.1"})
                    self.assertEqual(legacy.status_code, 201)
                    server = legacy.json()
                    saved = http.put(f'/api/servers/{server["id"]}/collector', headers=ACTION, json={"remote": remote})
                    self.assertEqual(saved.status_code, 200, saved.text)
                    self.assertTrue(sessions.get(timeout=2).executed.wait(2))
                    self.assertEqual(http.post("/api/metrics", headers={"Authorization": "Bearer " + server["token"]},
                                               json={"cpu": 5, "memory": 5, "disk": 5, "hostname": "legacy", "platform": "Linux"}).status_code, 401)
                    overview = http.get("/api/overview")
                    self.assertNotIn(password, overview.text)
                    row = overview.json()["servers"][0]
                    self.assertEqual(row["collector"], "ssh")
                    self.assertEqual(row["status"], "online")
                    if output == METRICS:
                        self.assertAlmostEqual(row["cpu"], 20)
                        self.assertEqual(row["tx_bps"], 100)
                    self.assertTrue(sessions.get(timeout=7).executed.wait(2))
                    self.assertGreaterEqual(http.get("/api/overview").json()["servers"][0]["observed"], row["observed"])
                    with Store(settings).connect() as db:
                        sealed = db.execute("SELECT credentials FROM remote_collectors").fetchone()[0]
                        self.assertNotIn(password.encode(), sealed)
                    terminal = f'ws://127.0.0.1/api/servers/{server["id"]}/terminal'
                    assistant = f'/api/servers/{server["id"]}/terminal-assistant'
                    question = {"mode": "command", "question": "哪个磁盘快满了？"}
                    self.assertEqual(http.post(assistant, json=question).status_code, 403)
                    with patch.object(settings, "ai_key", ""):
                        self.assertEqual(http.get(assistant).json()["source"], "local")
                        suggestions = http.post(assistant, headers=ACTION, json=question).json()
                        self.assertEqual(suggestions["suggestions"][0]["command"], "df -h")
                        analysis = http.post(assistant, headers=ACTION, json={
                            "mode": "analysis", "output": "No space left on device",
                        }).json()
                        self.assertEqual([item["command"] for item in analysis["suggestions"]], ["df -h", "df -i"])
                    with patch.object(settings, "ai_key", "test-only"), patch(
                        "opsconsole.terminal_assistant.requests.post"
                    ) as upstream:
                        response = upstream.return_value.__enter__.return_value
                        response.json.return_value = {"status": "completed", "output": [{"content": [{
                            "type": "output_text", "text": '{"answer":"检查磁盘","checks":["disk"]}',
                        }]}]}
                        ai_question = dict(question, use_model=True)
                        ai = http.post(assistant, headers=ACTION, json=ai_question).json()
                        self.assertEqual(ai["source"], "ai")
                        self.assertEqual(ai["suggestions"][0]["command"], "df -h")
                        self.assertNotIn("127.0.0.1", upstream.call_args.kwargs["json"]["input"])
                        self.assertNotIn(password, upstream.call_args.kwargs["json"]["input"])
                        response.json.return_value["output"][0]["content"][0]["text"] = (
                            '{"answer":"invalid","checks":["unknown"]}')
                        fallback = http.post(assistant, headers=ACTION, json=ai_question).json()
                        self.assertEqual(fallback["source"], "local")
                        self.assertIsNotNone(fallback["notice"])
                    origin = {"Origin": "http://127.0.0.1"}
                    with self.assertRaises(WebSocketDisconnect):
                        with http.websocket_connect(terminal, headers={"Origin": "http://other.test"}):
                            self.fail("cross-origin terminal request accepted")
                    with http.websocket_connect(terminal, headers=origin) as terminal_socket:
                        self.assertEqual(terminal_socket.receive_json()["type"], "ready")
                        self.assertEqual(terminal_socket.receive_bytes(), b"fixture-shell$ ")
                        terminal_fixture = sessions.get(timeout=2)
                        self.assertTrue(terminal_fixture.interactive.is_set())
                        terminal_socket.send_json({"type": "resize", "cols": 94, "rows": 36})
                        self.assertEqual(terminal_fixture.resized.get(timeout=2), (94, 36))
                        terminal_socket.send_bytes(b"operator input\r")
                        self.assertEqual(terminal_socket.receive_bytes(), b"received: operator input\r")
                        self.assertEqual(http.post("/api/logout", headers=ACTION).status_code, 200)
                        self.assertEqual(terminal_socket.receive_json()["type"], "exit")
                        self.assertEqual(terminal_socket.receive()["type"], "websocket.close")
                    with self.assertRaises(WebSocketDisconnect):
                        with http.websocket_connect(terminal, headers=origin):
                            self.fail("logged-out terminal request accepted")
                    self.assertEqual(http.post(assistant, headers=ACTION, json=question).status_code, 401)
                    self.assertEqual(http.post("/api/login", headers=ACTION, json={"username": "admin", "password": ADMIN}).status_code, 200)
                    events = [entry["title"] for entry in http.get("/api/overview").json()["audit"]]
                    self.assertIn("打开 SSH 终端", events)
                    self.assertIn("关闭 SSH 终端", events)
                    self.assertEqual(http.delete(f'/api/servers/{server["id"]}', headers=ACTION).status_code, 200)
                    with Store(settings).connect() as db:
                        self.assertFalse(db.execute("SELECT 1 FROM remote_collectors").fetchone())
            finally:
                stop.set()
                listener_thread.join(timeout=3)
