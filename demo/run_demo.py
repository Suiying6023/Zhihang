"""Start the loopback-only synthetic workbench without loading any real source."""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import uvicorn

from demo.seed_demo_db import DEFAULT_DEMO_DB, DEMO_TIME, seed_demo_db
from zhihang.adapters import FakeClock
from zhihang.web import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="启动职航中文隔离演示工作台（全合成数据、本地草稿）")
    parser.add_argument("--port", type=int, default=8781)
    parser.add_argument("--no-browser", action="store_true", help="启动服务但不打开浏览器")
    parser.add_argument("--reset", action="store_true", help="重置已标记的演示库；请先停止旧服务")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1–65535 之间")
    result = seed_demo_db(DEFAULT_DEMO_DB, reset=args.reset)
    app = create_app(DEFAULT_DEMO_DB, clock=FakeClock(DEMO_TIME))
    url = f"http://127.0.0.1:{args.port}"
    print(f"职航 · 隔离演示：{url}\n数据库：runtime/demo.sqlite3\n全部为合成数据；回复仅保存本地草稿。")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port))
    finished = threading.Event()
    if not args.no_browser:
        def open_when_ready() -> None:
            while not finished.wait(0.1):
                if server.started:
                    webbrowser.open(url)
                    return
        threading.Thread(target=open_when_ready, daemon=True).start()
    try:
        server.run()
    finally:
        finished.set()


if __name__ == "__main__":
    main()
