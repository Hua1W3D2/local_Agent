import json
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.errors import AgentError, SessionBusy
from app.service import AgentService
from domain.run import AgentMode
from domain.session import Session, public_message


class MessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=32000)
    mode: AgentMode = AgentMode.REACT

    @field_validator("text")
    @classmethod
    def nonempty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("消息不能为空。")
        return value


def session_payload(session: Session) -> dict:
    data = session.model_dump(mode="json", exclude={"messages"})
    data["messages"] = [public_message(message) for message in session.messages]
    return data


class WebApi:
    def __init__(self, service: AgentService, health: dict, frontend_dist: Path | None = None):
        self.service = service

        @asynccontextmanager
        async def lifespan(app: FastAPI):
            service.recover()
            yield
            await service.shutdown()
            close = getattr(service.model_client, "close", None)
            if close:
                await close()

        app = FastAPI(title="Local Agent", version="0.1.0", lifespan=lifespan)
        self.app = app
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]"])
        app.add_middleware(CORSMiddleware,
                           allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                           allow_methods=["GET", "POST", "DELETE"], allow_headers=["Content-Type", "Last-Event-ID"])

        @app.middleware("http")
        async def local_origin(request: Request, call_next):
            origin = request.headers.get("origin")
            if origin and urlparse(origin).hostname not in {"localhost", "127.0.0.1", "::1"}:
                return JSONResponse({"detail": "仅允许来自本机页面的请求。"}, status_code=403)
            return await call_next(request)

        @app.exception_handler(KeyError)
        async def not_found(request: Request, exc: KeyError):
            return JSONResponse({"detail": "找不到指定的会话或运行。"}, status_code=404)

        @app.exception_handler(SessionBusy)
        async def busy(request: Request, exc: SessionBusy):
            return JSONResponse({"detail": str(exc)}, status_code=409)

        @app.exception_handler(AgentError)
        async def agent_error(request: Request, exc: AgentError):
            return JSONResponse({"detail": str(exc)}, status_code=500)

        @app.get("/health")
        async def get_health():
            return {"status": "ok", **health,
                    "storage_warnings": getattr(service.session_store, "warnings", [])}

        @app.post("/sessions", status_code=201)
        async def post_session():
            return session_payload(service.new_session())

        @app.get("/sessions")
        async def get_sessions():
            return [session.model_dump(mode="json", exclude={"messages", "runs"}) |
                    {"active_run_id": next((r.id for r in reversed(session.runs)
                                             if r.status.value in {"queued", "running"}), None)}
                    for session in service.list_session()]

        @app.get("/sessions/{session_id}")
        async def get_session(session_id: str):
            return session_payload(service.get_session(session_id))

        @app.delete("/sessions/{session_id}")
        async def delete_session(session_id: str):
            await service.delete_session(session_id)
            return {"deleted": True, "session_id": session_id}

        @app.post("/sessions/{session_id}/message", status_code=202)
        async def post_message(session_id: str, body: MessageRequest):
            if not health.get("api_key_configured", False):
                raise HTTPException(503, "尚未配置 DEEPSEEK_API_KEY，请填写项目 .env 后重启服务。")
            run = await service.start_chat(session_id, body.text, body.mode)
            return {"run_id": run.id, "session_id": session_id}

        @app.get("/runs/{run_id}")
        async def get_run(run_id: str):
            return service.get_run(run_id).model_dump(mode="json")

        @app.post("/runs/{run_id}/cancel")
        async def cancel_run(run_id: str):
            return (await service.cancel(run_id)).model_dump(mode="json")

        @app.get("/runs/{run_id}/events")
        async def get_events(run_id: str, request: Request, after: int = Query(default=0, ge=0)):
            service.get_run(run_id)
            last_id = request.headers.get("last-event-id")
            if last_id:
                try:
                    after = max(after, int(last_id))
                except ValueError:
                    raise HTTPException(400, "Last-Event-ID 必须为整数。")

            async def stream():
                async for event in service.events(run_id, after):
                    if await request.is_disconnected():
                        return
                    if event is None:
                        yield ": heartbeat\n\n"
                    else:
                        yield f"id: {event.seq}\ndata: {json.dumps(event.model_dump(mode='json'), ensure_ascii=False)}\n\n"

            return StreamingResponse(stream(), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

        if frontend_dist and (frontend_dist / "index.html").is_file():
            assets = frontend_dist / "assets"
            if assets.is_dir():
                app.mount("/assets", StaticFiles(directory=assets), name="assets")

            @app.get("/", include_in_schema=False)
            async def index():
                return FileResponse(frontend_dist / "index.html")
        else:
            @app.get("/", include_in_schema=False)
            async def index():
                return JSONResponse({"message": "后端已启动。请运行前端 npm run build，或通过 Vite 开发服务器访问。",
                                     "api_docs": "/docs"})
