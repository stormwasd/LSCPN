"""Run an isolated real HAProxy and exercise the production adapter and worker."""
import argparse
import os
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from opsconsole.config import Settings
from opsconsole.integrations import HAProxy
from opsconsole.store import Store, digest, now, uid
from opsconsole.worker import Worker


@contextmanager
def backend(name, address, is_healthy):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            code = 200 if is_healthy() or self.path != "/healthz" else 503
            self.send_response(code)
            body = name.encode()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer((address, 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def wait(predicate, seconds=8):
    timeout = time.monotonic() + seconds
    while time.monotonic() < timeout:
        try:
            if predicate():
                return
        except OSError:
            pass
        time.sleep(.1)
    raise AssertionError("等待条件超时")


@contextmanager
def proxy(binary, cfg):
    child = subprocess.Popen([binary, "-db", "-f", str(cfg)])
    try:
        yield
    finally:
        child.terminate()
        child.wait(timeout=8)


def check(binary):
    live_ip, reserve_ip, bad_ip = "127.0.0.2", "127.0.0.3", "127.0.0.4"
    reserve_healthy = True
    with tempfile.TemporaryDirectory(prefix="ops-check-") as tmp, backend("active", live_ip, lambda: True) as active, \
            backend("reserve", reserve_ip, lambda: reserve_healthy) as standby, \
            backend("unhealthy", bad_ip, lambda: False) as unhealthy:
        root = Path(tmp)
        path = root / "runtime.sock"
        state = root / "backend.state"
        state.write_text("1\n")
        cfg = root / "haproxy.cfg"
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            frontend = sock.getsockname()[1]
        cfg.write_text(f"""global
  stats socket {path} mode 600 level admin
  server-state-file {state}
defaults
  mode http
  timeout connect 1s
  timeout client 2s
  timeout server 2s
  load-server-state-from-file global
frontend public
  bind 127.0.0.1:{frontend}
  default_backend service
backend service
  option httpchk GET /healthz
  http-check expect status 200
  server live {live_ip}:{active} check inter 300ms rise 1 fall 1
  server reserve {reserve_ip}:{standby} check inter 500ms rise 1 fall 1 disabled
  server invalid {bad_ip}:{unhealthy} check inter 300ms rise 1 fall 1 disabled
""")
        os.environ.setdefault("OPS_ADMIN_PASSWORD", "only-for-isolated-proxy-check")
        settings = Settings(database=root / "test.db")
        cluster = {"id":"cluster","name":"service","backend":"service","socket":str(path),
                   "state_file":str(state),"slots":{live_ip:"live",reserve_ip:"reserve",bad_ip:"invalid"},
                   "min_members":1,"verify_seconds":2}
        settings.clusters = [cluster]
        store = Store(settings)
        worker = Worker(store)
        adapter = HAProxy(cluster)

        def operate(address, action, expected):
            key = uid()
            with store.connect(write=True) as db:
                db.execute("""INSERT INTO operations(id,cluster_id,server_id,action,status,created,updated)
                              VALUES(?,?,?,?,?,?,?)""", (key, "cluster", address, action, "queued", now(), now()))
            worker.operations()
            with store.connect() as db:
                row = dict(db.execute("SELECT * FROM operations WHERE id=?", (key,)).fetchone())
            assert row["status"] == expected, row
            print(f"{address} {action}: {row['status']} ({row['detail']})", flush=True)

        def traffic():
            with urlopen(f"http://127.0.0.1:{frontend}/", timeout=2) as response:
                return response.read().decode()

        with store.connect(write=True) as db:
            for name in cluster["slots"]:
                db.execute("""INSERT INTO servers(id,name,address,role,zone,token,created,observed,cpu,memory,disk)
                              VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                           (name, name, name, "test", "test", digest(uid()), now(), now(), 10, 20, 30))

        with proxy(binary, cfg):
            wait(lambda: adapter.read(verify_mapping=True)[live_ip].state == "ready")
            assert traffic() == "active"
            operate(reserve_ip, "add", "success")
            assert {traffic() for _ in range(6)} == {"active", "reserve"}
            operate(bad_ip, "add", "rolled_back")
            assert adapter.read()[bad_ip].state == "standby"

        with proxy(binary, cfg):
            wait(lambda: adapter.read()[reserve_ip].state == "ready")
            assert {traffic() for _ in range(6)} == {"active", "reserve"}
            print("HAProxy restart restored active nodes", flush=True)
            operate(reserve_ip, "remove", "success")
            assert {traffic() for _ in range(4)} == {"active"}
            reserve_healthy = False
            operate(reserve_ip, "add", "rolled_back")
            operate(live_ip, "remove", "failed")
            assert traffic() == "active"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--haproxy", default="haproxy")
    check(parser.parse_args().haproxy)

