"""Offline regression on six archived replies. Requires local B evidence and real Docker."""
import ast
import asyncio
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from backend.config import Settings
from backend.executor import suggest
from backend.llm import LLMClient
from backend.project import Source
from backend.prompts import build_messages
from backend.schemas import ModelOutput, TaskRequest
from backend.service import AssistantService
from backend.workflow import Run, Start
from evaluation.acceptance_b import advance
from evaluation.protocol import (CASES, PIPELINE, RESULTS, STAGE, basic, contract, projects,
                                 read_json, sha, workflow_input, write_json)

# SHA-256 of each original user message. Only the system instructions may change.
INPUTS = {
    "W01.1": "ad7669891d3f75a1d3ad59aa9c39308ce5c0444e66904bdbb523ea077254ac9c",
    "F04.1": "5e5c862294999faa606b45b079d3499e0c7b5df49de41a22938e1a0e0ee84d52",
    "F06.1": "f41cb14326c2b8b38d127634aa2c78e14afad29076a962db9ee37a9794c64d0d",
    "W01.3": "7b0b05ca39d89fdaf40e8798ede531b8621f4202bf9ef9fe5ab926a25dcf2f0c",
    "W02.2": "56935f5823b6ce3a1583212184fcb9e89736296b475b161354eb1d14b98526ec",
    "W03.2": "6d419f75d42c523caf86003ba5acf9210618f7efd02adf0432dd3ce3e61b988c",
}
OUT = STAGE.parent / "quality-0.5.2"
# In the disposable container only. Pytest loads this before collecting tests.
STRICT = """from pathlib import Path
import importlib.util
Path(__file__).with_name("solution.py").unlink()
assert importlib.util.find_spec("solution") is None
"""
TRACE = """import pytest
from solution import unit_cost


def test_guard():
    with pytest.raises(ValueError):
        unit_cost(1, 0)
    with pytest.raises(TypeError) as guard:
        unit_cost(1, "bad")
    assert guard.traceback[-1].lineno == 1
    with pytest.raises(TypeError) as division:
        unit_cost("bad", 1)
    assert division.traceback[-1].lineno == 2
"""


class Replay(LLMClient):
    async def events(self, req, *, stream):
        with closing(sqlite3.connect((RESULTS / "calls.sqlite3").as_uri()+"?mode=ro", uri=True)) as db:
            raw, = db.execute("SELECT record FROM calls WHERE id=? AND state='done'", (self.key,)).fetchone()
        record = json.loads(raw)
        sent = build_messages(req)[1]["content"]
        if sha(sent) != INPUTS[self.key] or sent != record["request"]["messages"][1]["content"]:
            raise RuntimeError("Original input differs: " + self.key)
        yield {"type": "final", "output": ModelOutput.model_validate(record["output"]), "usage": {}}


async def check(service, code, tests, project=None):
    result = await service.sandbox.verify(code, tests, project=project)
    if result.tests_sha256 != sha(tests):
        raise RuntimeError("Test digest mismatch")
    if result.status != "passed":
        raise RuntimeError(result.status + "\n" + result.output[:1200])
    return {"passed": int(re.search(r"(\d+) passed", result.output)[1]), "sha256": result.tests_sha256}


async def exercise(service, key, folder):
    slot = key[:3]
    service.llm.key = key
    if slot.startswith("F"):
        req = TaskRequest(**basic()[slot])
        result = await service.task(req)
        write_json(folder / (key+".json"), result.model_dump(mode="json"))
        if slot == "F04":
            valid = await check(service, result.code, CASES[6]["tests"])
            return dict(contract=valid, issues=[i.message for i in result.issues])
        samples = re.findall(r"(?ims)^```(?:python|py)[ \t]*\r?\n(.*?)^```", result.documentation)
        # A standalone copy of the source signature is a declaration, not a usage example.
        header = req.code.splitlines()[0]
        signatures = sum(s.strip() == header for s in samples)
        samples = [s for s in samples if s.strip() != header]
        if not samples or "your_module" in result.documentation:
            raise RuntimeError("No usable Python documentation example")
        if not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "unit_cost"
                   for sample in samples for n in ast.walk(ast.parse(sample))):
            raise RuntimeError("No call to documented function")
        checks = [await check(service, req.code + "\n\n" + sample, TRACE) for sample in samples]
        return dict(samples=checks, separate_signatures=signatures, type_error_lines=[2, 3])

    row = projects()[slot]
    project, _ = workflow_input(row, read_json(STAGE/"retrieved.json")[slot])
    plan = key == "W01.1"
    if plan:
        code = row["files"][row["main"]]
    else:
        saved = read_json(RESULTS/"rows"/(slot+".json"))["snapshot"]
        code = saved["code"]
        for change in saved["project"]["changes"]:
            dep = next(f for f in project.files if f.path == change["path"])
            dep.content = dep.content.replace(change["before"], change["after"], 1)
            dep.editable = False
    goal = row["requirement"]
    run = Run(Start(request=TaskRequest(task="review", requirement=goal, code=code, use_context=False),
                    draft=dict(actions=PIPELINE if plan else ["tests"], goal=goal, budget=6),
                    project=project, mode="step", stream=False), service)
    if plan:
        await suggest(run)
        return dict(actions=run.draft.actions, cost=list(run.cost or []), message=run.message)
    await advance(run, "step")
    if run.state != "completed":
        raise RuntimeError(run.message)
    write_json(folder / (key+".json"), run.view())
    module = row["main"][:-3]
    if not any(isinstance(n, ast.ImportFrom) and n.module == module or
               isinstance(n, ast.Import) and any(a.name == module for a in n.names)
               for n in ast.walk(ast.parse(run.tests))):
        raise RuntimeError("Missing project module " + module)
    # One unchanged holdout, then independent new tests without the sandbox alias.
    strict = contract(row)
    next(f for f in strict.files if f.path == row["dep"]).content = next(
        f.content for f in project.files if f.path == row["dep"])
    strict.files.append(Source(path="conftest.py", content=STRICT, kind="manual", sandbox=True))
    fixed = await check(service, code, strict.fixed.content, strict)
    strict.files = [f for f in strict.files if not f.fixed]
    new = await check(service, code, run.tests, strict)
    return dict(module=module, fixed=fixed, generated=new, sandbox_alias=False)


async def offline():
    with tempfile.TemporaryDirectory() as tmp:
        s = Settings(_env_file=None, api_key="", model="replay", database=str(Path(tmp)/"test.db"),
                     docker_wsl_distro=os.getenv("CODEPILOT_DOCKER_WSL_DISTRO", ""), execution_timeout=30)
        service = AssistantService(s)
        service.llm = Replay(s)
        results = {}
        for key in INPUTS:
            results[key] = await exercise(service, key, OUT/"replay")
            print(key, results[key], flush=True)
        write_json(OUT/"replay.json", results)


if __name__ == "__main__":
    asyncio.run(offline())
