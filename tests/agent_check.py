"""Smoke-test the Windows or Linux system collector against a real local console."""
import argparse
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn

from opsconsole.app import create_app
from opsconsole.config import Settings


def check():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    password = secrets.token_urlsafe(32)
    url = f"http://127.0.0.1:{port}"
    action = {"X-Ops-Action": "1"}
    with tempfile.TemporaryDirectory(prefix="ops-agent-") as root, httpx.Client(base_url=url) as client:
        with patch.dict(os.environ, {"OPS_ADMIN_USERNAME": "admin", "OPS_ADMIN_PASSWORD": password, "OPS_SECURE_COOKIE": "0",
                                     "OPS_CLUSTERS_FILE": "", "OPS_REMOTE_KEY": ""}):
            app = create_app(Settings(database=Path(root) / "test.db"))
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            for _ in range(70):
                if not thread.is_alive():
                    raise RuntimeError("无法启动本地验证实例")
                try:
                    client.get("/api/health").raise_for_status()
                    break
                except httpx.ConnectError:
                    time.sleep(.1)
            else:
                raise RuntimeError("验证实例启动超时")
            client.post("/api/login", headers=action, json={"username": "admin", "password": password}).raise_for_status()
            asset = client.post("/api/servers", headers=action,
                                json={"name": "real-collector-check", "address": "127.0.0.1"}).raise_for_status().json()
            client.post("/api/rules", headers=action,
                        json={"name": "Collect sample signal", "metric": "cpu", "threshold": 0}).raise_for_status()
            subprocess.run([sys.executable, "-m", "opsconsole.agent", "--url", url, "--once"],
                           check=True, timeout=20, env=dict(os.environ, OPS_AGENT_TOKEN=asset["token"]))
            data = client.get("/api/overview").raise_for_status().json()
            row = data["servers"][0]
            assert row["status"] == "online" and row["hostname"] == socket.gethostname(), row
            assert data["alert_counts"]["active"] == 1
            for metric in ("cpu", "memory", "disk"):
                assert 0 <= row[metric] <= 100, row
            reports = client.post("/api/reports", headers=action).raise_for_status().json()
            assert reports["total"] == 1
            downloaded = client.get(f'/api/reports/{reports["id"]}/csv').raise_for_status()
            assert b'real-collector-check' in downloaded.content
            print("Real collector → HTTP ingest → threshold alert → CSV passed.")
        finally:
            server.should_exit = True
            thread.join(timeout=8)
            if thread.is_alive():
                raise RuntimeError("本地验证实例未正常退出")


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    check()

