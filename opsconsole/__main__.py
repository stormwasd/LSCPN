import argparse
import os

import uvicorn
from dotenv import load_dotenv

from .app import create_app
from .config import Settings


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description="观澜运维控制台")
    parser.add_argument("--host", default=os.getenv("OPS_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("OPS_PORT", "8000")))
    parser.add_argument("--database")
    parser.add_argument("--demo", action="store_true", help="启动独立样例数据库")
    args = parser.parse_args()
    try:
        settings = Settings(args.demo, args.database)
        if args.demo and args.host not in {"127.0.0.1", "::1", "localhost"} and not settings.allow_lan_http:
            parser.error("样例模式只能绑定回环地址（内网演示请设置 OPS_ALLOW_LAN_HTTP=1）")
        if args.host not in {"127.0.0.1", "::1", "localhost"} and not settings.secure and not settings.allow_lan_http:
            parser.error("非回环部署请设置 OPS_SECURE_COOKIE=1，并在前置代理终止 HTTPS")
        app = create_app(settings)
    except (TypeError, ValueError, KeyError, OSError) as exc:
        parser.error(str(exc))
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=settings.secure,
                ws_max_size=65536, ws_max_queue=8, ws_per_message_deflate=False)


if __name__ == "__main__":
    main()

