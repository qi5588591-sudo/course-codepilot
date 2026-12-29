"""Workflow fixtures never call an external model."""
import asyncio
import hashlib
import json
import os

import pytest

from backend.executor import dispatch
from backend.intent import IntentRequest, classify
from backend.llm import ModelError
from backend.planner import Draft, validate
from backend.prompts import build_messages
from backend.schemas import ModelOutput, ValidationResult
from backend.service import AssistantService
from backend.workflow import Command, Run, Start

ORIGINAL = "def add(a,b): return a-b"
CANDIDATE = "def add(a,b): return b-a"
FINAL = "def add(a,b): return a+b"
TESTS = "from solution import add\ndef test_one(): assert add(2,3)==5\n"
FULL = ["review", "tests", "verify", "repair", "docs"]


@pytest.mark.parametrize("text,expected", [
    ("只解释原因，不要修复", "explain"),
    ("只解释错误，不要修改代码", "explain"),
    ("请优化代码，不要生成测试", "review"),
    ("优化一下", "review"),
    ("检查代码，如果有问题再修复", "review"),
    ("优化后再生成测试", ["review", "tests"]),
    ("先审查，写测试，如果失败就修复", ["review", "tests", "verify", "repair"]),
    ("优化并测试", ["review", "tests"]),
    ("写测试并运行，失败时修复", ["tests","verify","repair"]),
    ("先审查这段代码，再生成单元测试", ["review", "tests"]),
    ("修复这个 Bug 并生成测试", ["fix", "tests"]),
    ("帮我审查并优化这段代码，生成单元测试，如果测试失败就自动修复，最后给我一份 API 文档", FULL),
    ("优化代码、写测试、运行测试，不要修复", ["review", "tests", "verify"]),
    ("把 Python 改成 Go，再生成文档", ["generate", "docs"]),
    ("审查并优化成绩统计及等级转换，生成单元测试并验证，失败时修复，最后补充 API 文档。", FULL),
    ("解释类型转换的原理", "explain"),
    ("审查货币转换逻辑，并生成单元测试", ["review", "tests"]),
    ("修复日期格式转换失败的问题", "fix"),
    ("检查单位转换，再补充文档", ["review", "docs"]),
    ("先审查，再把现有实现转换成 Go，然后生成单元测试", ["review", "generate", "tests"]),
    ("请将这段程序转换为 Rust，再写文档", ["generate", "docs"]),
    ("转换这段代码，再写测试", ["generate", "tests"]),
    ("检查函数，再转换一下代码，最后写文档", ["review", "generate", "docs"]),
    ("不要转换代码，解释类型转换", "explain"),
    ("review and write unit tests, run tests and fix if needed", ["review","tests","verify","repair"]),
])
def test_intent(text,expected):
    found = classify(IntentRequest(text=text,has_code=True))
    assert found.get("plan", found["task"]) == expected


@pytest.mark.parametrize("changes", [
    {"actions": ["shell"]}, {"actions": ["docs"]*9}, {"actions":["verify"]},
    {"actions":["docs","docs"]}, {"actions":["repair","verify"]},
    {"actions":["fix","docs"],"goal":"只解释，不要修复"},
    {"max_repairs":3}, {"budget":9}, {"budget":3},
    {"actions":["tests","verify","review"]}, {"actions":["tests","verify"],"tests":TESTS},
])
def test_invalid_drafts(changes):
    with pytest.raises(ValueError):
        validate(Draft(**{"goal":"sample","actions":FULL,**changes}),"python",True)


def start(client, actions=FULL, language="python", mode="plan", **changes):
    response=client.post("/api/workflows",json={
        "mode":mode,"request":{"requirement":"sample","task":"review","code":ORIGINAL,"language":language},
        "draft":{"actions":actions,"goal":"sample",**changes}})
    assert response.status_code==200
    return response.json()


def command(client,run,action="step",**extra):
    body={"action":action,"revision":run["revision"],**extra}
    response=client.post("/api/workflows/"+run["id"],json=body)
    assert response.status_code==200
    return [json.loads(line) for line in response.iter_lines()]


def step(client,run,action="step",**extra):
    event=command(client,run,action,**extra)[-1]
    assert event["type"]=="result",event
    return event["result"]


def fake(service,monkeypatch,repair=True,passed=False,unavailable=False):
    requests,verified=[],[]

    async def events(req, stream):
        requests.append(req)
        yield {"type":"preview","preview":{"code":"partial"}}
        code={"review":FINAL if passed else CANDIDATE,"tests":TESTS,
              "fix":FINAL if repair else CANDIDATE}.get(req.task.value,"")
        yield {"type":"final","output":ModelOutput(code=code,documentation="API" if req.task.value=="docs" else ""),
               "usage":{"total_tokens":7}}

    async def check(code,tests):
        verified.append((code,tests))
        return ValidationResult(status="unavailable" if unavailable else "passed" if code==FINAL else "failed",
                                output="fixture",tests_sha256=hashlib.sha256(tests.encode()).hexdigest())
    monkeypatch.setattr(service.llm,"events",events)
    monkeypatch.setattr(service.sandbox,"verify",check)
    return requests,verified


def test_plan_repair_and_docs(client,monkeypatch):
    requests,checks=fake(client.app.state.service,monkeypatch)
    plan=start(client,mode="step")
    assert plan["cost"]==[3,5] and plan["status"]=="draft" and not requests
    run=step(client,plan)
    assert run["index"]==1 and len(requests)==1
    assert command(client,plan)[-1]["type"]=="error" and len(requests)==1
    run=step(client,run)
    assert requests[-1].code==CANDIDATE and run["tests"]==TESTS
    run=step(client,run)
    assert run["baseline"]["status"]=="failed" and run["index"]==3
    run=step(client,run)
    assert run["validation"]["status"]=="passed"
    assert checks==[(ORIGINAL,TESTS),(CANDIDATE,TESTS),(FINAL,TESTS)]
    assert requests[-1].context_files[0].content==TESTS
    run=step(client,run)
    assert run["calls"]==4 and run["usage"]["total_tokens"]==28
    assert run["status"]=="completed" and requests[-1].code==FINAL
    assert run["code"]==FINAL and run["steps"][-1]["output"]["documentation"]=="API"
    assert client.get("/api/history/"+run["id"]).json()["workflow"]==run
    assert command(client,run)[-1]["type"]=="error"


def test_pass_skips_repair(client,monkeypatch):
    requests,_=fake(client.app.state.service,monkeypatch,passed=True)
    run=start(client)
    for _ in range(4):
        run=step(client,run)
    assert run["status"]=="completed" and run["steps"][3]["status"]=="skipped"
    assert run["rounds"]==0 and len(requests)==3


def test_two_failures_pause_and_continue(client,monkeypatch):
    requests,_=fake(client.app.state.service,monkeypatch,repair=False)
    run=start(client,actions=["verify","repair","docs"],tests=TESTS)
    for _ in range(3):
        run=step(client,run)
    assert run["status"]=="waiting" and run["rounds"]==2 and run["can_continue"]
    run=step(client,run,"retry")
    assert len(requests)==2 and run["status"]=="waiting"
    run=step(client,run,"continue")
    run=step(client,run)
    assert run["status"]=="completed" and run["validation"]["status"]=="failed"


def test_unavailable_and_non_python(client,monkeypatch):
    requests,checks=fake(client.app.state.service,monkeypatch,unavailable=True)
    run=step(client,start(client,actions=["verify","repair","docs"],tests=TESTS))
    assert run["status"]=="waiting" and not requests
    run=step(client,run,"continue")
    assert run["steps"][1]["status"]=="skipped"
    other=start(client,language="go")
    for _ in range(3):
        other=step(client,other)
    assert len(checks)==1 and other["status"]=="completed"
    assert other["steps"][2]["status"]=="skipped" and not other["validation"]


def test_smart_requires_click_and_counts_once(client,monkeypatch):
    seen=[]
    async def generate(req):
        seen.append(build_messages(req))
        return ModelOutput(suggestions=["review","docs"]),{"total_tokens":11}
    monkeypatch.setattr(client.app.state.service.llm,"generate",generate)
    run=start(client)
    assert not seen
    run=step(client,run,"smart",draft=run["draft"])
    assert run["cost"]==[3,3] and run["calls"]==1 and run["status"]=="draft"
    assert ORIGINAL not in str(seen) and run["usage"]["total_tokens"]==11
    run=step(client,run,"smart",draft=run["draft"])
    assert len(seen)==1
    run=step(client,run,"edit",draft={**run["draft"],"actions":["verify"]})
    assert run["message"] and run["cost"] is None
    assert command(client,run)[-1]["type"]=="error"


def test_smart_reserves_current_plan_and_merges_only_redundant_fix(client, monkeypatch):
    prompts = []
    async def generate(req):
        prompts.append(build_messages(req))
        return ModelOutput(suggestions=["review", "fix", *FULL[1:]]), {"total_tokens": 42}
    monkeypatch.setattr(client.app.state.service.llm, "generate", generate)
    goal = "先审查，生成单元测试并验证，失败时修复，写文档"
    short = start(client, budget=4, goal=goal)
    short = step(client, short, "smart", draft=short["draft"])
    assert short["cost"] is None and short["calls"] == 0 and not prompts
    run = start(client, budget=5, goal=goal)
    run = step(client, run, "smart", draft=run["draft"])
    assert run["cost"] == [3, 5] and not run["planned"] and not prompts and run["calls"] == 0
    run = step(client, run, "smart", draft={**run["draft"], "budget": 6})
    assert run["draft"]["actions"] == FULL and run["cost"] == [4, 6] and "合并" in run["message"]
    assert run["calls"] == 1 and "后续最多 5 次" in prompts[0][0]["content"]
    assert json.loads(prompts[0][1]["content"]) == {"goal": goal, "language": "python"}
    explicit = start(client, goal="审查再单独修复，然后写单元测试并验证，失败时修复，写文档")
    explicit = step(client, explicit, "smart", draft=explicit["draft"])
    assert explicit["draft"]["actions"][1] == "fix" and explicit["cost"] == [5, 7]


def test_smart_keeps_explicit_steps(client, monkeypatch):
    async def generate(req):
        return ModelOutput(suggestions=["review", "docs"]), {}
    monkeypatch.setattr(client.app.state.service.llm, "generate", generate)
    run = start(client, goal="先审查，写测试并验证，失败时修复，补充文档")
    run = step(client, run, "smart", draft=run["draft"])
    assert run["draft"]["actions"] == FULL and run["calls"] == 1 and "保留" in run["message"]


def test_bad_smart_keeps_local_draft(client,monkeypatch):
    async def generate(req):
        return ModelOutput(suggestions=["shell"]),{}
    monkeypatch.setattr(client.app.state.service.llm,"generate",generate)
    run=start(client)
    run=step(client,run,"smart",draft=run["draft"])
    assert run["draft"]["actions"]==FULL and run["cost"]==[4,6]
    assert run["status"]=="draft" and run["planned"]


def test_failure_budget_cancel(client,monkeypatch):
    attempts=[]
    async def failed(req,stream):
        attempts.append(req)
        raise ModelError("额度不足")
        yield
    monkeypatch.setattr(client.app.state.service.llm,"events",failed)
    run=step(client,start(client,actions=["review","docs"],budget=2))
    assert run["status"]=="waiting"
    run=step(client,run,"retry")
    run=step(client,run,"retry")
    assert len(attempts)==2
    run=step(client,run,"cancel")
    assert run["status"]=="cancelled" and run["steps"][-1]["status"]=="cancelled"


async def test_cancellation_mid_step(settings,monkeypatch):
    service=AssistantService(settings)
    async def hold(req,stream):
        await asyncio.sleep(50)
        yield
    monkeypatch.setattr(service.llm,"events",hold)
    run=Run(Start(request={"task":"review","code":ORIGINAL},draft={"actions":FULL,"goal":"test"}),service)
    gen=dispatch(run,Command(revision=0,action="step"))
    assert (await anext(gen))["stage"]=="running"
    pending=asyncio.create_task(anext(gen))
    await asyncio.sleep(0.01)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):await pending
    assert run.state=="cancelled" and run.code==ORIGINAL and not run.changed


@pytest.mark.skipif(os.environ.get("CODEPILOT_DOCKER_TESTS")!="1",reason="Docker opt-in")
def test_fixed_reference_in_real_docker(client,monkeypatch):
    service=client.app.state.service
    original=service.sandbox.verify
    fake(service,monkeypatch)
    monkeypatch.setattr(service.sandbox,"verify",original)
    run=start(client,actions=["review","verify","repair","docs"],tests=TESTS)
    for _ in range(4):
        run=step(client,run)
    assert run["status"]=="completed" and run["rounds"]==1
    assert run["baseline"]["status"]=="failed" and run["validation"]["status"]=="passed"
    assert run["baseline"]["tests_sha256"]==run["validation"]["tests_sha256"]


def test_follow_up_compares_selected_original_without_changing_model_input(client,monkeypatch):
    requests,checks=fake(client.app.state.service,monkeypatch)
    run=client.post("/api/workflows",json={
        "comparison_code":ORIGINAL,
        "request":{"task":"tests","language":"python","code":FINAL},
        "draft":{"goal":"写测试并验证","actions":["tests","verify"]},
    }).json()
    run=step(client,run)
    assert requests[0].code==FINAL and ORIGINAL not in str(build_messages(requests[0]))
    run=step(client,run)
    assert run["code"]==FINAL and run["status"]=="completed"
    assert checks==[(ORIGINAL,TESTS),(FINAL,TESTS)]
    assert run["baseline"]["status"]=="failed" and run["validation"]["status"]=="passed"

@pytest.mark.parametrize("text,expected", [
    ("帮我看看这里有什么 bug", "review"), ("分析一下这段代码有没有 bug", "review"),
    ("只分析，不改动", "explain"), ("只分析，不修改代码", "explain"),
    ("只解释这段程序，不要重写", "explain"),
    ("帮我解释代码，顺便写个单元测试", ["explain", "tests"]),
    ("解释代码，再写一个测试用例", ["explain", "tests"]),
    ("给这个函数补上类型注解", "review"), ("给这段代码加注释", "review"),
    ("写个函数计算平均值，再写个测试", ["generate", "tests"]),
    ("请把当前文件转换为 JavaScript", "generate"),
    ("解释一下为什么出现这个 bug", "explain"),
])
def test_natural_intents(text, expected):
    r = classify(IntentRequest(text=text, has_code=True))
    assert r.get("plan", r["task"]) == expected


@pytest.mark.parametrize("phrase", ["帮我处理一下这段", "帮忙弄一下？", "不要解释，不要修复"])
def test_unclear_intent_drafts_without_charging(client, phrase):
    r = client.post("/api/intent", json={"text":phrase, "has_code":True}).json()
    assert r["clarification"] and r["plan"] == (["review"] if "不要解释" in phrase else ["explain"])
    assert not client.get("/api/history").json()
    assert "clarification" not in classify(IntentRequest(text="实现一个排序函数", has_code=True))


@pytest.mark.parametrize("state", ["timeout", "unavailable", "error"])
def test_repair_environment_retry_is_local_even_at_budget_limit(client, monkeypatch, state):
    service = client.app.state.service
    requests, _ = fake(service, monkeypatch)
    statuses = iter(["failed", state, state, "passed"])
    checks = []
    async def check(code, tests):
        checks.append((code, tests))
        return ValidationResult(status=next(statuses), tests_sha256=hashlib.sha256(tests.encode()).hexdigest())
    monkeypatch.setattr(service.sandbox, "verify", check)
    r = start(client, actions=["verify", "repair"], tests=TESTS, max_repairs=1, budget=1)
    r = step(client, step(client, r))
    assert r["status"] == "waiting" and r["retry_validation"]
    r = step(client, r, "retry")
    assert r["status"] == "waiting" and r["retry_validation"]
    r = step(client, r, "retry")
    assert r["status"] == "completed" and r["validation"]["status"] == "passed"
    assert len(requests) == r["calls"] == r["rounds"] == 1
    assert checks == [(ORIGINAL, TESTS)] + [(FINAL, TESTS)] * 3
    assert r["test_source"] == "pasted"
    assert [x["status"] for x in r["steps"][1]["rounds"][0]["attempts"]] == [state, state, "passed"]

def test_invalid_test_hash_after_repair_retries_candidate_without_billing(client, monkeypatch):
    service = client.app.state.service
    requests, _ = fake(service, monkeypatch)
    seen = []
    async def check(code, tests):
        seen.append(code)
        digest = "wrong" if len(seen) == 2 else hashlib.sha256(tests.encode()).hexdigest()
        return ValidationResult(status="failed" if len(seen) == 1 else "passed", tests_sha256=digest)
    monkeypatch.setattr(service.sandbox, "verify", check)
    run = start(client, actions=["verify", "repair"], tests=TESTS, max_repairs=1, budget=1)
    run = step(client, step(client, run))
    assert run["status"] == "waiting" and run["retry_validation"] and not run["validation"]
    assert "校验值" in run["message"]
    run = step(client, run, "retry")
    assert run["status"] == "completed" and run["validation"]["status"] == "passed"
    assert seen == [ORIGINAL, FINAL, FINAL] and run["calls"] == len(requests) == 1
