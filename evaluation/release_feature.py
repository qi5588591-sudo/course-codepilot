"""Installed VSIX via a disposable loopback API restricted to nine exact synthetic requests."""

import asyncio
import os
import socket
import subprocess
import uuid

import uvicorn
from fastapi.responses import JSONResponse

from backend.config import Settings
from backend.llm import ModelError
from backend.main import create_app
from backend.schemas import ModelOutput
from evaluation.protocol import read_json
from evaluation.release_offline import BASE, ROOT, FEATURES


class FeatureOnly:
    def __init__(self, meter):
        self.meter = meter
        self.done = {}
        self.busy = False

    async def generate(self, req):
        async for ev in self.events(req, stream=False):
            return ev["output"], ev["usage"]

    async def events(self, req, *, stream):
        if self.busy or len(self.done) >= len(FEATURES):
            raise ModelError("非预期并发或重复请求")
        key = list(FEATURES)[len(self.done)]
        f = FEATURES[key]
        for field in ("task", "language", "code", "prefix", "suffix", "requirement"):
            if getattr(req, field) != f.get(field, ""):
                raise ModelError("请求与冻结样例不符 " + key + " " + field)
        if (
            req.error_log
            or req.context_files
            or req._recent
            or req._project
            or req._planning
            or req.source_language not in (None, req.language, "plaintext")
        ):
            raise ModelError("附加上下文超出样例")
        self.busy = True
        if self.meter:
            self.meter.begin(key)
            async for event in self.meter.events(req, stream=False):
                result = event
        else:
            output = ModelOutput(
                code="return n * 2;" if key == "F02" else "sample",
                explanation="fixture",
                documentation="fixture",
                suggestions=["fixture"],
            )
            result = dict(type="final", output=output, usage=dict(prompt_tokens=11, completion_tokens=6))
        self.done[key] = result["output"].model_dump(mode="json")
        self.busy = False
        yield result


async def drive(meter=None):
    mode = "live" if meter else "offline"
    fixture = FeatureOnly(meter)
    # Only the meter receives a real credential. The local service is isolated.
    opts = Settings(
        _env_file=None,
        api_key="fixture",
        api_base="http://127.0.0.1:1",
        backend_token="",
        model="deepseek-flash" if meter else "fixture",
        database=str(BASE / f"host-{uuid.uuid4().hex}.sqlite3"),
    )
    app = create_app(opts)

    @app.get("/progress")
    async def progress():
        return list(fixture.done)

    @app.middleware("http")
    async def restrict(request, call_next):
        if request.url.path not in (
            "/health",
            "/api/history",
            "/api/usage",
            "/progress",
            "/api/tasks",
            "/api/tasks/stream",
        ):
            return JSONResponse({}, status_code=403)
        return await call_next(request)

    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        env = dict(
            os.environ, CP_HOST_PHASE=mode, CP_LOOPBACK="http://127.0.0.1:" + str(sock.getsockname()[1])
        )
        runner = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                if runner.done():
                    await runner
                    raise RuntimeError("VSIX test API could not start")
                await asyncio.sleep(0.05)
            app.state.service.llm = fixture
            with (BASE / f"{mode}-vscode.log").open("wb") as log:
                await asyncio.to_thread(
                    subprocess.run,
                    ["node", "evaluation/release_host.cjs"],
                    env=env,
                    cwd=ROOT,
                    timeout=420,
                    check=True,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
        finally:
            server.should_exit = True
            await runner
    receipt = read_json(BASE / f"{mode}-host.json")
    if list(fixture.done) != list(FEATURES) or not all(r["unchanged"] for r in receipt["events"]):
        raise ValueError("Incomplete installed VSIX run")
    print(mode, receipt["tasks"])
    return fixture.done


if __name__ == "__main__":
    if (BASE / "freeze.json").exists():
        raise SystemExit("Already frozen")
    asyncio.run(drive())
