"""Bounded, explicitly selected context. Paths are logical keys, never host reads."""
import ast
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def safe_path(value: str) -> str:
    parts = value.split("/")
    if (len(parts) > 20 or any(not re.fullmatch(r"[\w][\w .+()-]*", part) or part.endswith((" ", "."))
                              for part in parts)
            or any(part.casefold() in {"node_modules", "__pycache__", "venv"} for part in parts)
            or re.search(r"(?i)(^|/)(credentials|id_rsa|id_ed25519)(\.|$)|\.(pem|key|pfx|p12)$", value)):
        raise ValueError("仅允许工作区内的相对源文件路径")
    return value


def estimate(text: str) -> int:
    # Shared with projectCore.ts. Count ASCII in groups of three and non-ASCII by code point.
    ascii_count = sum(c.isascii() for c in text)
    return len(text) - ascii_count + (ascii_count + 2) // 3


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(max_length=240)
    start: int = Field(default=1, ge=1, le=1000000)
    content: str = Field(min_length=1, max_length=60000)
    kind: Literal["import", "definition", "reference", "test", "rule", "manual"]
    editable: bool = False
    sandbox: bool = False
    fixed: bool = False
    pinned: bool = False
    _path = field_validator("path")(safe_path)

    @model_validator(mode="after")
    def check(self):
        if "\x00" in self.content:
            raise ValueError("不支持二进制文件")
        if self.fixed and (self.editable or not self.sandbox):
            raise ValueError("固定验收测试必须只读且仅用于容器")
        if self.sandbox and (not self.path.endswith(".py") or self.start != 1):
            raise ValueError("容器只接受完整 Python 模块")
        if self.sandbox and self.kind == "test" and not self.fixed:
            raise ValueError("选作容器测试时请明确指定为固定验收用例")
        if self.editable and (self.kind in ("test", "rule") or re.search(
                r"(?i)(^|/)(tests?/|test_[^/]+$)|_test\.py$|\.(test|spec)\.", self.path)):
            raise ValueError("测试与项目规范不接受修改")
        return self


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid")
    main: str = Field(max_length=240)
    whole: bool = True
    budget: Literal[2000, 8000, 16000] = 8000
    files: list[Source] = Field(max_length=16)
    _main = field_validator("main")(safe_path)

    @model_validator(mode="after")
    def check(self):
        names = [self.main.casefold(), *(f.path.casefold() for f in self.files)]
        if len(set(names)) != len(names) or any(
                f.path.casefold() == "solution.py" or (f.path.casefold() == "test_solution.py" and not f.fixed)
                for f in self.files):
            raise ValueError("路径重复或与容器保留名冲突")
        if any(f.sandbox for f in self.files) and (not self.whole or not self.main.endswith(".py")):
            raise ValueError("需确认使用完整 Python 主文件")
        if sum(f.fixed for f in self.files) > 1:
            raise ValueError("每次只选择一个固定测试文件")
        if sum(estimate(f.content) for f in self.files if not f.fixed) > self.budget:
            raise ValueError("项目上下文超出预算，请取消部分文件")
        if sum(len(f.content) for f in self.files) > 120000:
            raise ValueError("所选文件总长度超过限制")
        return self

    def check_actions(self, actions, language):
        if language == "python" and "verify" in actions:
            if not self.main.endswith(".py") or not self.whole:
                raise ValueError("项目验证需要完整 Python 主文件，请返回调整上下文")
            if any(f.editable and not f.sandbox for f in self.files):
                raise ValueError("验证时请将允许改动的模块也加入容器，或取消验证")

    @property
    def main_editable(self):
        return not re.search(r"(?i)(^|/)(tests?/|test_[^/]+$)|_test\.py$|\.(test|spec)\.|Test\.java$|\.(json|toml|ini|txt|ya?ml|md)$", self.main)

    @property
    def fixed(self):
        return next((f for f in self.files if f.fixed), None)

    def for_task(self, task: str, repair=False):
        allowed = {
            "docs": {"definition", "import", "reference", "rule"},
            "explain": {"definition", "import", "reference"},
            "tests": {"test", "rule", "definition", "import"},
            "naming": {"definition", "reference", "rule"},
            "fix": {"definition", "import", "rule", "reference"},
        }.get(task)
        remaining = self.budget
        result = []
        for f in sorted(self.files, key=lambda f: (not f.pinned, not f.editable)):
            if f.fixed or (repair and f.kind == "test"):
                continue
            if not (f.pinned or f.editable or f.kind == "manual" or allowed is None or f.kind in allowed):
                continue
            size = estimate(f.content)
            if size <= remaining:
                result.append(f)
                remaining -= size
        return result


class Change(BaseModel):
    path: str = Field(max_length=240)
    before: str = Field(min_length=1, max_length=60000)
    after: str = Field(min_length=1, max_length=60000)


class Citation(BaseModel):
    path: str = Field(max_length=240)
    line: int = Field(ge=1, le=1000000)
    reason: str = Field(default="", max_length=500)


def context_payload(req):
    entries = []
    for f in req._project.for_task(req.task.value, req._repair):
        entry = {"path": f.path, "start_line": f.start, "kind": f.kind, "content": f.content,
                 "editable": f.editable and req.task.value in ("review", "generate", "fix") and not req._repair}
        if f.path.endswith(".py"):
            try:
                tree = ast.parse(f.content)
                entry["symbols"] = [{"name": n.name, "line": f.start+n.lineno-1}
                                    for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))][:30]
            except (SyntaxError, ValueError, RecursionError):
                pass
        entries.append(entry)
    return entries


def accept_output(run, req, output, step):
    """Resolve only citations in actual sent ranges and edits with a unique exact match."""
    project = req._project
    sent = {f.path: f for f in project.for_task(req.task.value, req._repair)}
    step["context"] = [{"path": f.path, "start": f.start, "end": f.start + len(f.content.splitlines()) - 1,
                        "kind": f.kind, "tokens": estimate(f.content)} for f in sent.values()]
    output.citations = [c for c in output.citations if c.path in sent
                        and 0 <= c.line - sent[c.path].start < len(sent[c.path].content.splitlines())]
    if not output.changes:
        return
    if req._repair or req.task.value not in ("review", "fix", "generate") or run.validation:
        raise ValueError("此步骤禁止修改关联文件")
    updates = {}
    for change in output.changes:
        f = sent.get(change.path)
        if not f or not f.editable or change.path in updates or change.path in run.changes:
            raise ValueError("模型提出未授权或重复的关联修改，已拦截")
        if "\r\n" in f.content:
            change.before = change.before.replace("\r\n", "\n").replace("\n", "\r\n")
            change.after = change.after.replace("\r\n", "\n").replace("\n", "\r\n")
        if (not change.before.strip() or not change.after.strip() or "\x00" in change.after
                or change.before not in f.content or f.content.find(change.before) != f.content.rfind(change.before)):
            raise ValueError("关联修改无法唯一匹配原文，已拦截")
        updates[f.path] = f.content.replace(change.before, change.after, 1)
    # Subsequent tasks see the proposed version. The original snapshot remains immutable.
    for path, text in updates.items():
        if len(text) > 60000:
            raise ValueError("关联修改超过文件长度上限")
    for path, text in updates.items():
        sent[path].content = text
        sent[path].editable = False
    run.changes.update({c.path: c.model_dump() for c in output.changes})
