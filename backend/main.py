import asyncio
import json
import secrets
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .config import Settings, get_settings
from .intent import IntentRequest, classify
from .llm import ModelError
from .usage import Policy, Acknowledge
from .schemas import RepairRequest, RepairResponse, TaskRequest, TaskResponse, ValidationResult, VerifyRequest
from .service import AssistantService
from .workflow import Start, Command, Runs, SelectionCheck
from .executor import dispatch, verify_selection


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app):
        app.state.service = AssistantService(config)
        app.state.runs = Runs()
        yield

    app = FastAPI(title="CodePilot 课程智能编程助手", version="1.0.1", lifespan=lifespan)

    async def authorize(request: Request, authorization: str = Header(default="")):
        # Browser pages must not trigger local model calls. VS Code uses Node fetch (no Origin).
        if request.headers.get("origin") and request.headers['origin'].rstrip('/') != str(request.base_url).rstrip('/'):
            raise HTTPException(403, "不接受浏览器跨域请求")
        if config.backend_token and not secrets.compare_digest(authorization, "Bearer " + config.backend_token):
            raise HTTPException(401, "本地后端令牌无效")

    @app.exception_handler(ModelError)
    async def model_error(request, exc):
        return JSONResponse(status_code=exc.status, content={"detail": str(exc)})

    @app.get("/health")
    async def health():
        return {"status": "ok", "model_configured": bool(config.api_key and config.model and config.api_base != 'https://your-provider.example/v1'),
                "model": config.model, "version": app.version, "execution": "docker-only",
                "service": "course-codepilot", "streaming": True, "workflows": True, "projects": True, "selection_verification": True, "usage": True}

    @app.get("/api/usage", dependencies=[Depends(authorize)])
    async def usage(request: Request, thread: str | None = Query(None, pattern="^[a-f0-9]{32}$")):
        return request.app.state.service.ledger.report(thread)

    @app.post("/api/usage/policy", dependencies=[Depends(authorize)])
    async def set_policy(body: Policy, request: Request):
        try:
            request.app.state.service.ledger.configure(body)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"saved": True}

    @app.post("/api/usage/acknowledge", dependencies=[Depends(authorize)])
    async def acknowledge(body: Acknowledge, request: Request):
        request.app.state.service.ledger.acknowledge(body.through)
        return {"saved": True}

    @app.get("/api/environment", dependencies=[Depends(authorize)])
    async def environment(request: Request):
        return await request.app.state.service.sandbox.inspect_environment()

    @app.post("/api/intent", dependencies=[Depends(authorize)])
    async def intent(body: IntentRequest):
        return classify(body)

    async def until_disconnected(request: Request, operation):
        job = asyncio.create_task(operation)
        try:
            while not job.done():
                await asyncio.wait({job}, timeout=0.1)
                if await request.is_disconnected():
                    job.cancel()
                    raise HTTPException(499, "请求已取消")
            return await job
        finally:
            if not job.done():
                job.cancel()
            if job.cancelled() or not job.done():
                try:
                    await job
                except asyncio.CancelledError:
                    pass

    @app.post("/api/tasks", response_model=TaskResponse, dependencies=[Depends(authorize)])
    async def task(body: TaskRequest, request: Request):
        return await until_disconnected(request, request.app.state.service.task(body))

    @app.post("/api/tasks/stream", dependencies=[Depends(authorize)])
    async def stream_task(body: TaskRequest, request: Request):
        async def lines():
            try:
                async for event in request.app.state.service.stream(body):
                    yield json.dumps(event, ensure_ascii=False) + "\n"
            except ModelError as exc:
                yield json.dumps({"type": "error", "detail": str(exc)}, ensure_ascii=False) + "\n"

        return StreamingResponse(lines(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/workflows", dependencies=[Depends(authorize)])
    async def create_workflow(body: Start, request: Request):
        try:
            return request.app.state.runs.create(body, request.app.state.service).view()
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/workflows/{run_id}", dependencies=[Depends(authorize)])
    async def workflow(run_id: str, body: Command, request: Request):
        runs = request.app.state.runs
        runs.expire()
        run = runs.items.get(run_id)
        if not run:
            raise HTTPException(404, "计划已过期或后端已重启，请重新创建")

        async def lines():
            try:
                async for partial in dispatch(run, body):
                    yield json.dumps({"type": "preview", "preview": partial}, ensure_ascii=False) + "\n"
                yield json.dumps({"type": "result", "result": run.view()}, ensure_ascii=False) + "\n"
            except ValueError as exc:
                yield json.dumps({"type": "error", "detail": str(exc)}, ensure_ascii=False) + "\n"

        return StreamingResponse(lines(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/workflows/{run_id}/verify-selection", dependencies=[Depends(authorize)])
    async def check_selection(run_id: str, body: SelectionCheck, request: Request):
        runs = request.app.state.runs
        runs.expire()
        run = runs.items.get(run_id)
        if not run:
            raise HTTPException(404, "计划已过期或后端已重启，请重新创建")
        if body.revision != run.revision:
            raise HTTPException(409, "计划已更新，请重新检查修改")
        try:
            return await until_disconnected(request, verify_selection(run, body))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/verify", response_model=ValidationResult, dependencies=[Depends(authorize)])
    async def verify(body: VerifyRequest, request: Request):
        return await until_disconnected(request, request.app.state.service.sandbox.verify(body.code, body.tests))

    @app.post("/api/repair", response_model=RepairResponse, dependencies=[Depends(authorize)])
    async def repair(body: RepairRequest, request: Request):
        return await until_disconnected(request, request.app.state.service.repair(body))

    @app.get("/api/history", dependencies=[Depends(authorize)])
    async def history(request: Request, limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
                      grouped: bool = False):
        return request.app.state.service.store.list(limit, offset, grouped)

    @app.get("/api/conversations/{thread_id}", dependencies=[Depends(authorize)])
    async def conversation(thread_id: str, request: Request):
        turns = request.app.state.service.store.turns(thread_id)
        if not turns:
            raise HTTPException(404, "对话不存在")
        return turns

    @app.get("/api/history/{task_id}", dependencies=[Depends(authorize)])
    async def detail(task_id: str, request: Request):
        result = request.app.state.service.store.get(task_id)
        if result is None:
            raise HTTPException(404, "记录不存在")
        return result

    return app


app = create_app()
