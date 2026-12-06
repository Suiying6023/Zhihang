"""Loopback-only workbench over a marked synthetic database."""
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from .adapters import Clock, FakeClock, FakeMessageChannel
from .conversations import routes
from .db import init_db, jload
from .engine import ZhihangEngine


class GapDecision(BaseModel):
    decision: Literal["approved", "parked", "abandoned"]


def create_app(db_path: Path, *, clock: Clock | None = None) -> FastAPI:
    from demo.seed_demo_db import DEMO_TIME, read_demo_manifest, validate_demo_path
    from demo.workbench import install_demo_routes

    db_path = validate_demo_path(db_path)
    read_demo_manifest(db_path)
    conn = init_db(db_path)
    clock = clock or FakeClock(DEMO_TIME)
    engine = ZhihangEngine(conn, clock=clock, channel=FakeMessageChannel(clock),
                           forge_dir=db_path.parent / "forged")

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            conn.close()

    app = FastAPI(title="Zhihang synthetic workbench", lifespan=lifespan)
    app.state.engine = engine

    @app.middleware("http")
    async def local_browser_only(request: Request, call_next):
        port = request.url.port or 80
        origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        if (not request.client or request.client.host not in {"127.0.0.1", "::1"}
                or str(request.base_url).rstrip("/") not in origins
                or request.headers.get("origin", str(request.base_url).rstrip("/")) not in origins):
            return JSONResponse({"detail": "请从本机演示页面访问"}, status_code=403)
        return await call_next(request)

    app.include_router(routes(db_path, clock=clock))
    install_demo_routes(app, engine, db_path)

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(Path(__file__).resolve().parents[2] / "demo" / "demo.html",
                            media_type="text/html")

    @app.get("/api/attentions")
    def attentions():
        return [dict(row) for row in conn.execute(
            "SELECT * FROM attentions ORDER BY status,created_at DESC")]

    @app.get("/api/gap-cards")
    def gap_cards():
        rows = conn.execute("SELECT * FROM gap_cards ORDER BY tier,unlock_count DESC")
        return [{**dict(row), "action_plan": jload(row["action_plan_json"], []),
                 "unlock_preview": jload(row["unlock_preview_json"], []),
                 "digestion_pack": jload(row["digestion_pack_json"], None)} for row in rows]

    @app.post("/api/gap-cards/{skill_key:path}/decide")
    def decide_gap(skill_key: str, body: GapDecision):
        try:
            return engine.decide_gap(skill_key, body.decision)
        except KeyError as exc:
            raise HTTPException(404, "缺口卡不存在") from exc

    return app
