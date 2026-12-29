"""Only Docker executes submitted code. No host-Python fallback."""
import ast
import asyncio
import hashlib
import json
import os
import shutil
import time
import uuid
from pathlib import Path

from .project import Project

from .config import Settings
from .schemas import ValidationResult


def tests_present(source: str) -> bool:
    tree = ast.parse(source)
    return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_")
               for n in ast.walk(tree))


async def limited_output(stream, max_bytes=65536):
    chunks, total = [], 0
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        if total < max_bytes:
            chunks.append(chunk[:max_bytes - total])
        total += len(chunk)
    return b"".join(chunks).decode("utf-8", errors="replace")


class DockerSandbox:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.slots = asyncio.Semaphore(2)

    @property
    def docker(self) -> list[str]:
        # Opt in explicitly. Only the CLI talks to the daemon as root.
        # The Python runner always uses the unprivileged container user below.
        if self.settings.docker_wsl_distro:
            return ["wsl.exe", "-d", self.settings.docker_wsl_distro, "-u", "root",
                    "--exec", "/usr/bin/docker"]
        return ["docker"]

    def command(self, name: str) -> list[str]:
        return [*self.docker, "run", "--rm", "--name", name, "--pull=never", "-i",
                "--network=none", "--memory=256m", "--memory-swap=256m", "--cpus=1", "--pids-limit=64",
                "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534",
                "--tmpfs=/work:rw,nosuid,nodev,noexec,size=16m,mode=1777", self.settings.sandbox_image]

    async def inspect_environment(self):
        """Opt-in probe, without pulling an image or starting a container."""
        if not shutil.which(self.docker[0]):
            return {"ready": False, "message": "未找到 Docker 或 WSL 入口"}
        for args, error in ((["info", "--format", "{{.ServerVersion}}"], "Docker 服务未就绪，请检查引擎与权限"),
                            (["image", "inspect", self.settings.sandbox_image], "测试镜像未就绪，请准备镜像")):
            try:
                proc = await asyncio.create_subprocess_exec(*self.docker, *args,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    creationflags=0x08000000 if os.name == "nt" else 0)
                try:
                    if await asyncio.wait_for(proc.wait(), 6):
                        return {"ready": False, "message": error}
                finally:
                    if proc.returncode is None:
                        proc.kill()
                        await proc.wait()
            except (OSError, asyncio.TimeoutError):
                return {"ready": False, "message": error}
        return {"ready": True, "message": "Docker 与镜像已就绪"}

    async def verify(self, code: str, tests: str, *, project: Project | None = None) -> ValidationResult:
        started = time.perf_counter()
        digest = hashlib.sha256(tests.encode()).hexdigest()
        payload = {"code": code, "tests": tests}
        if project:
            payload.update(main=project.main,
                           modules={f.path: f.content for f in project.files if f.sandbox and not f.fixed},
                           test_path=project.fixed.path if project.fixed else "test_solution.py")
        # Stable across dependency ordering, different for any changed test, source or module.
        inputs = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

        def result(status, output="", exit_code=None):
            return ValidationResult(status=status, output=output, exit_code=exit_code,
                                    duration_ms=int((time.perf_counter() - started) * 1000), tests_sha256=digest, inputs_sha256=inputs)
        if project:
            main = project.main
            if not main.endswith(".py") or main == "test_solution.py":
                return result("error", "请使用非测试 Python 主文件")
            try:
                for path, content in payload["modules"].items():
                    ast.parse(content, filename=path)
            except (SyntaxError, RecursionError, ValueError):
                return result("error", "依赖模块语法有误，请检查 " + path)
        try:
            ast.parse(code, filename="solution.py")
            ast.parse(tests, filename="test_solution.py")
        except SyntaxError as exc:
            return result("syntax_error", f"{exc.filename}:{exc.lineno}: {exc.msg}\n{exc.text or ''}")
        if not tests.strip() or not tests_present(tests):
            return result("no_tests", "请提供含 test_ 函数的 pytest 测试；语法检查成功不代表功能正确")
        if not shutil.which(self.docker[0]):
            return result("unavailable", "未找到 Docker 或配置的 WSL 入口。请检查环境并构建 sandbox 镜像。代码未执行。")
        async with self.slots:
            name = "codepilot-" + uuid.uuid4().hex
            proc = None
            try:
                env = {**os.environ, "WSL_UTF8": "1"} if self.settings.docker_wsl_distro else None
                command = self.command(name)
                if project:
                    # The bundled runner also supports existing 0.1 images. No source/paths from
                    # the workspace are interpolated into the command; all travel as JSON on stdin.
                    script = (Path(__file__).resolve().parents[1] / "sandbox" / "runner.py").read_text(encoding="utf8")
                    command.insert(-1, "--entrypoint=python")
                    command.extend(["-I", "-B", "-c", script])
                proc = await asyncio.create_subprocess_exec(*command, env=env, stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
                reader = asyncio.create_task(limited_output(proc.stdout))
                async def run():
                    proc.stdin.write(json.dumps(payload).encode())
                    await proc.stdin.drain()
                    proc.stdin.close()
                    await proc.wait()
                    return await reader
                try:
                    output = await asyncio.wait_for(run(), timeout=self.settings.execution_timeout)
                except asyncio.TimeoutError:
                    return result("timeout", "测试执行超时，容器已请求清理")
                if project and proc.returncode in (2, 3, 4):
                    return result("error", "项目收集失败，请检查模块路径和依赖。\n" + output, proc.returncode)
                if proc.returncode not in range(6):
                    return result("unavailable", output, proc.returncode)
                if self.settings.docker_wsl_distro:
                    # WSL can prepend local networking diagnostics on a cold start.
                    # Keep those machine details out of model feedback.
                    while output.startswith("wsl:") and "\n" in output:
                        output = output.partition("\n")[2]
                # pytest exit 5 means no tests collected, not a successful validation.
                status = "passed" if proc.returncode == 0 else "no_tests" if proc.returncode == 5 else "failed"
                return result(status, output, proc.returncode)
            except (OSError, BrokenPipeError, ConnectionResetError) as exc:
                return result("error", f"容器执行失败：{type(exc).__name__}")
            finally:
                # A canceled HTTP request must not leave an executing container behind.
                try:
                    cleanup = await asyncio.create_subprocess_exec(*self.docker, "rm", "-f", name,
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                    await asyncio.wait_for(cleanup.wait(), 5)
                except (OSError, asyncio.TimeoutError):
                    pass
                if proc and proc.returncode is None:
                    proc.kill()
                    await proc.wait()
                if 'reader' in locals() and not reader.done():
                    reader.cancel()
