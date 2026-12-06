"""Start the documented CLI and exercise its local HTTP workflow without a browser."""
from pathlib import Path
import json
import os
import socket
import subprocess
import sys
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def main():
    (ROOT / "runtime").mkdir(exist_ok=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    with (ROOT / "runtime" / "smoke-server.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-B", "demo/run_demo.py", "--no-browser", "--port", str(port)],
            cwd=ROOT, env=env, stdout=log, stderr=log,
        )
        base = f"http://127.0.0.1:{port}"

        def request(path, body=None):
            data = json.dumps(body).encode() if body is not None else None
            req = Request(base + path, data=data, headers={"Content-Type": "application/json"})
            with urlopen(req, timeout=10) as response:
                return response.read().decode("utf-8")

        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise AssertionError("Demo CLI exited before readiness; see runtime/smoke-server.log")
                try:
                    page = request("/")
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                raise AssertionError("Demo CLI did not become ready")
            assert "每个机会" in page
            assert "renderMaterials" in request("/demo.js")
            assert ".sidebar" in request("/demo.css")
            before = json.loads(request("/api/demo/state"))
            assert before["counts"]["opportunities"] == 158
            assert before["db_path"] == "runtime/demo.sqlite3"
            for name in ("arrival", "interview"):
                payload = json.loads(request("/api/demo/scenarios/" + name))
                request("/api/conversations/local/import", payload)
                assert json.loads(request("/api/conversations/local/import", payload))["added"] == 0
            result = json.loads(request("/api/demo/fact-change", {}))
            assert result["sent_unchanged"]
            state = json.loads(request("/api/demo/state"))
            assert state["counts"]["reply_drafts"] == 1
            assert state["counts"]["open_attentions"] == 1
            assert state["counts"]["platform_sends"] == 0
            assert state["sent_unchanged"]
            search = json.loads(request("/api/demo/search", {"query": "重排", "mode": "hybrid", "compare": True}))
            assert search["total_hits"] >= 3 and search["comparison"]["total_hits"] == 0
            sql_ok = json.loads(request("/api/demo/sql", {"sql": "SELECT city, COUNT(*) FROM v_active_opportunities GROUP BY city"}))
            sql_bad = json.loads(request("/api/demo/sql", {"sql": "DELETE FROM opportunities"}))
            assert sql_ok["allowed"] and not sql_bad["allowed"]
            print("CLI HTTP smoke: PASS; 158 synthetic jobs; 1 reply draft; 1 attention; 0 sends; sandbox verified")
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    main()
