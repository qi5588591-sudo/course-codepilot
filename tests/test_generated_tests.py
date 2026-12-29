"""Regression tests for separation of generated tests and the approved acceptance suite."""

import hashlib
import json

import pytest

from backend.executor import dispatch, verify_selection
from backend.project import Project, Source
from backend.prompts import build_messages
from backend.schemas import TaskRequest, ModelOutput, ValidationResult
from backend.test_contract import review_tests
from backend.workflow import Command, Run, SelectionCheck, Start

OLD = "def square(x): return x*x"
NEW = "FACTOR=2\ndef square(x):\n    if x<0: raise ValueError()\n    return x**FACTOR"
RISK = "from solution import square, FACTOR\nimport pytest\n\ndef test_private():\n    with pytest.raises(ValueError): square(-1)\n"
FIXED = "from main import square\n\ndef test_external(): assert square(3)==9\n"


def req(goal="为现有公开接口生成单元测试", rules=""):
    body = TaskRequest(task="tests", requirement=goal, code=NEW)
    body._test_origin = OLD
    if rules:
        body._project = Project(main="main.py", files=[Source(path="README.md", kind="rule", content=rules)])
    return body


def test_prompt_and_public_contract():
    r = req()
    messages = build_messages(r)
    assert "公开接口" in messages[0]["content"] and "FACTOR" in messages[0]["content"]
    assert OLD not in str(messages)
    assert [w.line for w in review_tests(r, RISK)] == [1, 5]
    assert not review_tests(r, "from solution import square\ndef test_normal(): assert square(3)==9")
    assert not review_tests(req("负数必须抛出 ValueError，公开常量 FACTOR"), RISK)
    assert not review_tests(req(rules="负数触发 ValueError"), "with pytest.raises(ValueError): square(-1)")
    assert review_tests(req("不得抛出 ValueError"), "with pytest.raises(ValueError): square(-1)")


@pytest.mark.parametrize(
    "src,line",
    [
        ("from solution import FACTOR as K", 1),
        ("import solution as x\nassert x.FACTOR", 2),
        ("from solution import (\n square,\n FACTOR,\n)", 3),
        ("import pytest as p\nwith p.raises(ValueError): pass", 2),
        ("from pytest import raises as error\nwith error(TypeError): pass", 2),
        ("self.assertRaises(KeyError, square, -1)", 1),
        ("from solution import _cache", 1),
        ("from solution import *", 1),
    ],
)
def test_aliases(src, line):
    issues = review_tests(req(), src)
    assert len(issues) == 1 and issues[0].line == line


def test_nonmatching_and_extra_helpers():
    r = req()
    r.code += "\ndef helper(): pass"
    assert review_tests(r, "from solution import helper")
    assert not review_tests(r, "from math import pi\n# pytest.raises(Error)\ns='from solution import FACTOR'")
    assert not review_tests(r, "from solution import (")
    r.language = "javascript"
    assert not review_tests(r, RISK)
    assert "黑盒" not in build_messages(r)[0]["content"]


def test_fixed_and_private_markers_never_sent():
    r = req()
    r._project = Project(
        main="lib/main.py",
        files=[Source(path="test_main.py", content=FIXED, kind="test", sandbox=True, fixed=True)],
    )
    assert "test_external" not in str(build_messages(r))
    assert review_tests(r, "import lib.main\nassert lib.main.FACTOR")
    assert review_tests(r, "from lib import main as m\nassert m.FACTOR")
    assert not review_tests(r, "import unrelated as m\nassert m.FACTOR")


def simulation(service, monkeypatch, fixed=False, failed=False, project_mode=False):
    sent, checks = [], []

    async def events(r, stream):
        sent.append(r)
        yield {
            "type": "final",
            "output": ModelOutput(code=NEW if r.task.value != "tests" else RISK),
            "usage": {},
        }

    async def verify(code, tests, **kwargs):
        checks.append((code, tests))
        return ValidationResult(
            status="failed" if failed else "passed", tests_sha256=hashlib.sha256(tests.encode()).hexdigest()
        )

    monkeypatch.setattr(service.llm, "events", events)
    monkeypatch.setattr(service.sandbox, "verify", verify)
    project = (
        Project(
            main="main.py",
            files=[Source(path="test_main.py", content=FIXED, kind="test", sandbox=True, fixed=True)],
        )
        if fixed
        else Project(main="main.py", files=[]) if project_mode else None
    )
    run = Run(
        Start(
            request=dict(task="review", code=OLD),
            draft=dict(goal="审查和测试", actions=["review", "tests", "verify", "repair"]),
            mode="auto",
            project=project,
        ),
        service,
    )
    return run, sent, checks


async def act(run, action="step", revision=None):
    cmd = Command(action=action, revision=run.revision if revision is None else revision)
    async for _ in dispatch(run, cmd):
        pass


async def test_review_pauses_and_requires_exact_approval(client, monkeypatch):
    run, sent, checks = simulation(client.app.state.service, monkeypatch, failed=True)
    await act(run)
    await act(run)
    assert run.state == "waiting" and run.needs_test_review and run.tests == RISK and not checks
    assert run.test_review["sha256"] == hashlib.sha256(RISK.encode()).hexdigest()
    assert len(run.test_review["warnings"]) == 2
    for action in ("step", "retry"):
        with pytest.raises(ValueError):
            await act(run, action)
    with pytest.raises(ValueError):
        await act(run, "approve_tests", 0)
    run.tests += " "
    with pytest.raises(ValueError):
        await act(run, "approve_tests")
    run.tests = RISK
    assert not checks and len(sent) == run.calls == 2
    await act(run, "approve_tests")
    assert run.test_review["approved"] and checks == [(OLD, RISK), (NEW, RISK)]
    assert run.state == "ready" and run.steps[run.index]["action"] == "repair" and run.calls == 2
    with pytest.raises(ValueError):
        await act(run, "approve_tests")
    assert len(sent) == 2


async def test_skip_review_never_repairs(client, monkeypatch):
    run, sent, checks = simulation(client.app.state.service, monkeypatch)
    await act(run)
    await act(run)
    await act(run, "continue")
    assert run.state == "completed" and run.needs_test_review and run.validation is None
    assert len(sent) == 2 and not checks and run.steps[3]["status"] == "skipped"


async def test_subset_cannot_bypass_skipped_review(client, monkeypatch):
    run, sent, checks = simulation(client.app.state.service, monkeypatch, project_mode=True)
    await act(run)
    await act(run)
    await act(run, "continue")
    with pytest.raises(ValueError, match="审阅"):
        await verify_selection(run, SelectionCheck(revision=run.revision, paths=["main.py"]))
    assert len(sent) == 2 and not checks


async def test_bound_acceptance_always_wins(client, monkeypatch):
    run, sent, checks = simulation(client.app.state.service, monkeypatch, fixed=True)
    for _ in range(3):
        await act(run)
    assert run.state == "completed" and run.test_source == "fixed" and not run.needs_test_review
    assert run.test_review and not run.test_review["approved"]
    assert run.tests == RISK.replace("from solution", "from main")
    assert checks == [(OLD, FIXED), (NEW, FIXED)]
    assert "test_external" not in json.dumps(build_messages(sent[1]))
    assert run.view()["test_review"]["warnings"][0]["line"] == 1


async def test_single_task_marks_lines_without_filtering(client, monkeypatch):
    service = client.app.state.service
    simulation(service, monkeypatch)
    result = await service.task(req())
    assert result.code == RISK and [i.line for i in result.issues] == [1, 5]
