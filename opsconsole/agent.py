import argparse
import json
import logging
import os
import platform
import socket
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import psutil
from dotenv import load_dotenv


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description="观澜运维采集端")
    parser.add_argument("--url", default=os.getenv("OPS_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--interval", type=int, default=int(os.getenv("OPS_INTERVAL", "15")))
    parser.add_argument("--disk", action="append", help="要检查的挂载点，可多次指定")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    target = urlsplit(args.url)
    if (not target.hostname or target.username or target.password or target.query or target.fragment or
            (target.scheme != "https" and
             (target.scheme != "http" or target.hostname not in {"localhost", "127.0.0.1", "::1"}))):
        parser.error("远程控制台须使用 HTTPS，HTTP 仅用于本机。")
    token = os.getenv("OPS_AGENT_TOKEN", "")
    if len(token) != 43 or args.interval < 5:
        parser.error("请设置 OPS_AGENT_TOKEN，采样间隔至少 5 秒。")
    disk_paths = args.disk or ([p for p in os.getenv("OPS_DISKS", "").split(os.pathsep) if p]
                               or [Path.home().anchor])
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    opener = build_opener(NoRedirect)
    psutil.cpu_percent()
    previous_net = psutil.net_io_counters()
    previous_time = time.monotonic()
    if args.once:
        time.sleep(1)
    elif previous_net:
        time.sleep(1)
    delay = args.interval
    while True:
        scheduled = time.monotonic()
        elapsed = max(0.001, scheduled - previous_time)
        try:
            cpu = psutil.cpu_percent()
            net = psutil.net_io_counters()
            rx = max(0, net.bytes_recv - previous_net.bytes_recv) / elapsed if net and previous_net else 0
            tx = max(0, net.bytes_sent - previous_net.bytes_sent) / elapsed if net and previous_net else 0
            previous_net, previous_time = net, scheduled
            sample = {
                "cpu": cpu, "memory": psutil.virtual_memory().percent,
                "disk": max(psutil.disk_usage(path).percent for path in disk_paths),
                "rx_bps": round(rx, 2), "tx_bps": round(tx, 2),
                "uptime": max(0, int(time.time() - psutil.boot_time())),
                "hostname": socket.gethostname()[:100], "platform": platform.platform()[:100],
            }
            request = Request(args.url.rstrip("/") + "/api/metrics", json.dumps(sample).encode(), method="POST",
                              headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            with opener.open(request, timeout=10):
                delay = args.interval
            if args.once:
                logging.info("采样已接收")
                return 0
        except HTTPError as exc:
            logging.error("采集接口返回 HTTP %s", exc.code)
            if exc.code in {401, 403} or args.once:
                return 1
            delay = min(delay * 2, 60)
        except (OSError, ValueError) as exc:
            logging.error("上报或本机采集失败：%s", type(exc).__name__)
            if args.once:
                return 1
            delay = min(delay * 2, 60)
        time.sleep(max(0, delay - (time.monotonic() - scheduled)))


if __name__ == "__main__":
    raise SystemExit(main())

