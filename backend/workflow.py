"""Short-lived execution contexts. Only explicit, revision-checked commands advance a run."""
import asyncio
import time
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .planner import Draft, LABELS, LOCAL, validate
from .schemas import TaskRequest
from .project import Project

Mode = Literal["plan", "step", "auto"]


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: TaskRequest
    draft: Draft
    mode: Mode = "plan"
    stream: bool = True
    project: Project | None = None
    comparison_code: str | None = Field(default=None, max_length=60000)


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["edit", "smart", "step", "retry", "continue", "cancel", "approve_tests"]
    revision: int = Field(ge=0)
    draft: Draft | None = None
    mode: Mode | None = None


class SelectionCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    paths: list[str] = Field(min_length=1, max_length=17)


class Run:
    def __init__(self, body: Start, service):
        self.req, self.service = body.request, service
        self.original_project = body.project
        self.project = body.project.model_copy(deep=True) if body.project else None
        self.acceptance = self.project.fixed if self.project else None
        self.changes = {}
        if self.project:
            if self.req.context_files or self.req.prefix or self.req.suffix:
                raise ValueError("项目模式只使用已预览的片段")
            if self.req.language != "python" and any(f.sandbox for f in self.project.files):
                raise ValueError("仅 Python 允许容器文件")
            if self.acceptance and not self.project.main.endswith(".py"):
                raise ValueError("固定测试需要 Python 主文件")
        self.id = uuid.uuid4().hex
        self.req.thread_id = self.req.thread_id or uuid.uuid4().hex
        self.mode, self.stream = body.mode, body.stream
        self.code = self.req.code
        # On a follow-up, the selected original is only a reference for local comparison.
        self.original = self.code if body.comparison_code is None else body.comparison_code
        self.language = self.req.language
        self.input_language = self.req.source_language or self.language
        self.code_language = self.input_language
        self.calls = self.revision = self.duration = self.index = self.rounds = 0
        self.smart_used = False
        self.retry_validation = False
        self.test_review = None
        self.usage = {}
        self.baseline = self.validation = None
        self.changed = self.original != self.code
        self.cancelled = self.saved = False
        self.lock = asyncio.Lock()
        self.updated = time.monotonic()
        self.edit(body.draft)

    def edit(self, draft: Draft):
        if self.state_started:
            raise ValueError("执行开始后不能修改计划或测试")
        self.draft, self.tests = draft, draft.tests
        self.state = "draft"
        self.message = ""
        self.steps = [{"action": action, "label": LABELS[action], "status": "pending"}
                      for action in draft.actions]
        self.cost = None
        try:
            if self.project:
                self.project.check_actions(draft.actions, self.language)
            self.cost = validate(draft, self.language, bool(self.code.strip()), self.calls, acceptance=bool(self.acceptance))
        except ValueError as exc:
            self.message = str(exc)

    @property
    def state_started(self):
        return getattr(self, "state", "draft") != "draft"

    @property
    def needs_test_review(self):
        return bool(self.test_review and not self.test_review["approved"] and not self.acceptance)

    @property
    def test_source(self):
        if self.acceptance:
            return "fixed"
        if self.draft.tests.strip():
            return "pasted"
        return "generated" if self.tests.strip() else None

    def view(self):
        return {
            "id": self.id, "revision": self.revision, "language": self.language,
            "mode": self.mode, "draft": self.draft.model_dump(), "status": self.state,
            "steps": self.steps, "index": self.index, "message": self.message,
            "calls": self.calls, "cost": self.cost, "planned": self.smart_used,
            "usage": self.usage, "duration_ms": self.duration, "rounds": self.rounds,
            "project": None if not self.project else {
                "main": self.project.main, "whole": self.project.whole, "main_editable": self.project.main_editable, "budget": self.project.budget,
                "files": [f.model_dump(exclude={"content"}) for f in self.original_project.files],
                "fixed": self.acceptance.path if self.acceptance else None,
                "changes": list(self.changes.values())},
            "test_source": self.test_source, "test_review": self.test_review,
            "retry_validation": self.retry_validation and self.state == "waiting",
            "baseline": self.baseline, "validation": self.validation, "tests": self.tests,
            "code": self.code if self.changed else "", "thread_id": self.req.thread_id,
            "can_continue": self.state == "waiting" and self.index < len(self.steps)
                            and self.steps[self.index]["action"] in LOCAL,
        }

    def reserve(self):
        if self.calls >= self.draft.budget or self.calls >= 8:
            raise ValueError("已到本次计划调用上限，停止执行。请检查已有结果")
        self.calls += 1

    def skip(self, message: str):
        self.steps[self.index].update(status="skipped", note=message)
        self.index += 1

    def finish(self, cancelled=False):
        if self.saved:
            return
        if cancelled:
            self.state, self.message = "cancelled", "已停止，保留已完成的结果"
            for step in self.steps[self.index:]:
                if step["status"] not in ("failed", "success"):
                    step.update(status="cancelled")
        else:
            self.state = "completed"
            self.message = "计划已结束"
            if self.validation and self.validation["status"] != "passed":
                status = self.validation["status"]
                self.message = ("计划已结束，当前代码未通过验证" if status in ("failed", "syntax_error")
                                else "计划已结束，当前代码未完成验证")
            elif self.language != "python" and any(k in LOCAL for k in self.draft.actions):
                self.message = "计划已结束，非 Python 代码未执行"
        self.saved = True
        if not self.calls and not self.index:
            return
        # No original file, editor bindings, manually provided logs or context files in metadata.
        snapshot = self.view()
        summary = {"id": self.id, "task": "review" if self.changed else "explain",
                   "language": self.language, "model": self.service.settings.model,
                   "explanation": self.message, "code": snapshot["code"], "usage": self.usage,
                   "duration_ms": self.duration, "workflow": snapshot}
        self.service.store.save(self.id, "workflow", self.language, self.draft.goal,
                                summary, self.req.thread_id)


class Runs:
    def __init__(self):
        self.items: dict[str, Run] = {}

    def expire(self):
        now = time.monotonic()
        for key, run in list(self.items.items()):
            if not run.lock.locked() and now - run.updated > 1800:
                del self.items[key]

    def create(self, body: Start, service):
        self.expire()
        if len(self.items) >= 64:
            closed = [k for k, r in self.items.items() if r.saved and not r.lock.locked()]
            if not closed:
                raise ValueError("当前活动计划过多，请先关闭不用的计划")
            del self.items[closed[0]]
        run = Run(body, service)
        self.items[run.id] = run
        return run
