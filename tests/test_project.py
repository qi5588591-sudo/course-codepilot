"""Project tests use known sources and a fixture model, never API credentials."""
import hashlib
import json
import os

import pytest

from backend.project import Project, Source, estimate
from backend.prompts import build_messages
from backend.schemas import ModelOutput, ValidationResult

MAIN = "from utils.pricing import rate\n\ndef price(n):\n    return n * rate()\n"
DEP = "def rate():\n    return 2\n"
FIXED = "from shop.order import price\n\ndef test_total():\n    assert price(3)==9  # holdout\n"
NEW = "from solution import price\ndef test_example(): assert price(0)==0"
PROJECT = {"main": "shop/order.py", "files": [
    {"path": "utils/pricing.py", "kind": "import", "content": DEP, "editable": True, "sandbox": True},
    {"path": "tests/test_price.py", "kind": "test", "content": FIXED, "fixed": True, "sandbox": True},
    {"path": "shop/ui.py", "kind": "reference", "content": "print(price(3))", "start": 19},
]}
CHANGE = {"path": "utils/pricing.py", "before": "return 2", "after": "return 3"}


def draft(client, project=PROJECT, actions=None):
    res = client.post("/api/workflows", json={
        "project": project, "request": {"task": "review", "code": MAIN, "language": "python"},
        "draft": {"goal": "review then test", "actions": actions or ["review", "tests", "verify", "repair"]}})
    assert res.status_code == 200
    return res.json()


def step(client, run, op="step"):
    res = client.post("/api/workflows/"+run["id"], json={"action": op, "revision": run["revision"]})
    return json.loads(list(res.iter_lines())[-1])["result"]


def mock(client, monkeypatch, changes=None):
    seen = []

    async def events(req, stream):
        seen.append(json.loads(build_messages(req)[1]["content"]))
        out = ModelOutput(code=NEW if req.task.value == "tests" else MAIN,
                          citations=[{"path":"shop/ui.py", "line":19}, {"path":"shop/ui.py","line":3},
                                     {"path":"other.py", "line":1}],
                          changes=(changes if changes is not None else [CHANGE]) if req.task.value == "review" else [])
        yield {"type":"final","output":out,"usage":{}}
    monkeypatch.setattr(client.app.state.service.llm,"events",events)
    return seen


@pytest.mark.parametrize("invalid", ["../a.py", "D:/x.py", ".env", "/root.py", "a\\x.py", "id_rsa", "node_modules/a.py", "a/./x.py"])
def test_reject_project_path(invalid):
    with pytest.raises(ValueError):
        Source(path=invalid, kind="manual", content="x")


def test_permissions_budget_and_duplicate():
    for changes in ({"editable":True,"fixed":True,"sandbox":True},{"editable":True,"kind":"test"},
                    {"sandbox":True,"start":2},{"fixed":True}):
        with pytest.raises(ValueError):
            Source.model_validate({**PROJECT["files"][0],**changes})
    with pytest.raises(ValueError):
        Project(main="shop/order.py", files=PROJECT["files"]*2)
    with pytest.raises(ValueError):
        Project(main="a.py", files=[{"path":"other.py","content":"文"*2001,"kind":"manual"}],budget=2000)
    assert estimate("中文test")==4


@pytest.mark.parametrize("change", [{**CHANGE, "path":"../../escape.py"},
                                     {**CHANGE, "path":"tests/test_price.py"},
                                     {**CHANGE, "path":"shop/ui.py"},
                                     {**CHANGE, "before":"return 0"}])
def test_denied_change_is_not_applied(client, monkeypatch,change):
    mock(client,monkeypatch,[change])
    run=step(client,draft(client))
    assert run["status"]=="waiting" and run["project"]["changes"]==[] and not run["code"]


def test_fixed_snapshot_and_per_task_context(client,monkeypatch):
    seen=mock(client,monkeypatch)
    checks=[]

    async def verify(code,tests,*,project):
        checks.append((tests,project.files[0].content))
        return ValidationResult(status="passed" if "return 3" in checks[-1][1] else "failed",
                                output="fixture",tests_sha256=hashlib.sha256(tests.encode()).hexdigest())
    monkeypatch.setattr(client.app.state.service.sandbox,"verify",verify)
    run=draft(client)
    assert run["cost"]==[2,4] and not seen and "holdout" not in str(run)
    for _ in range(3):
        run=step(client,run)
    assert run["status"]=="completed" and run["steps"][-1]["status"]=="skipped"
    assert checks==[(FIXED,DEP),(FIXED,DEP.replace("2","3"))]
    assert run["tests"] == NEW.replace("from solution import", "from shop.order import")
    assert run["project"]["changes"] == [CHANGE]
    assert len(run["steps"][0]["output"]["citations"])==1
    assert len(seen[0]["project_files"])==2 and len(seen[1]["project_files"])==1
    assert seen[0]["project_files"][0]["symbols"][0]["name"]=="rate"
    assert "holdout" not in str(seen)
    assert run["validation"]["tests_sha256"]==run["baseline"]["tests_sha256"]


def test_fixed_test_not_forwarded_during_repair(client,monkeypatch):
    seen=mock(client,monkeypatch,[])
    async def verify(code,tests,*,project):
        return ValidationResult(status="failed",output="assert holdout\nFAILED tests/test_price.py::test_total - holdout",
                                tests_sha256=hashlib.sha256(tests.encode()).hexdigest())
    monkeypatch.setattr(client.app.state.service.sandbox,"verify",verify)
    run=draft(client,actions=["verify","repair"])
    run=step(client,step(client,run))
    assert run["rounds"]==1 and "holdout" not in str(seen) and "test_total" in seen[-1]["error_log"]


@pytest.mark.skipif(os.environ.get("CODEPILOT_DOCKER_TESTS")!="1",reason="Docker opt-in")
def test_project_container(client,monkeypatch):
    mock(client,monkeypatch)
    run=draft(client)
    for _ in range(3):
        run=step(client,run)
    assert run["baseline"]["status"]=="failed",run["baseline"]
    assert run["validation"]["status"]=="passed",run["validation"]
    assert run["baseline"]["tests_sha256"]==hashlib.sha256(FIXED.encode()).hexdigest()
    assert run["validation"]["tests_sha256"]==run["baseline"]["tests_sha256"]


def test_scope_is_checked_before_execution(client):
    project={**PROJECT,"files":[{**PROJECT["files"][0],"sandbox":False},PROJECT["files"][1]]}
    invalid=draft(client,project)
    assert not invalid["cost"] and "容器" in invalid["message"]
    with pytest.raises(ValueError):
        Project.model_validate({**PROJECT,"whole":False})


def test_windows_patch_normalization(client,monkeypatch):
    project={**PROJECT,"files":[{**PROJECT["files"][0],"content":DEP.replace("\n","\r\n")}]}
    mock(client,monkeypatch,[{**CHANGE,"before":DEP,"after":DEP.replace("2","3")}])
    run=step(client,draft(client,project,["review"]))
    assert run["status"]=="completed" and "\r\n" in run["project"]["changes"][0]["after"]


@pytest.mark.skipif(os.environ.get("CODEPILOT_DOCKER_TESTS")!="1",reason="Docker opt-in")
async def test_demo_fixed_examples_in_container(settings):
    from pathlib import Path
    from backend.sandbox import DockerSandbox
    base=Path(__file__).resolve().parents[1]/"examples"/"shop"
    text=lambda path:(base/path).read_text(encoding="utf-8")
    code=text("order.py")
    tests=text("tests/test_order.py")
    project=Project(main="order.py",files=[
        {**PROJECT["files"][0],"content":text("utils/pricing.py")},
        {**PROJECT["files"][1],"path":"tests/test_order.py","content":tests}])
    sandbox=DockerSandbox(settings)
    before=await sandbox.verify(code,tests,project=project)
    assert before.status=="failed" and "4 failed, 1 passed" in before.output,before
    project.files[0].content=project.files[0].content.replace("return 5","return 10")
    after=await sandbox.verify(code.replace("unit_price *","unit_price * quantity *"),tests,project=project)
    assert after.status=="passed" and "5 passed" in after.output,after
    assert before.tests_sha256==after.tests_sha256==hashlib.sha256(tests.encode()).hexdigest()


def test_provider_example_and_project_change_limits(settings):
    from backend.llm import LLMClient
    from backend.schemas import TaskRequest
    settings.api_base="https://api.deepseek.com"
    req=TaskRequest(task="review",code=MAIN)
    req._project=Project.model_validate(PROJECT)
    prompt=LLMClient(settings).payload(req)["messages"]
    assert '"changes":[]' in prompt[0]["content"] and '"citations":[]' in prompt[0]["content"]
    assert "holdout" not in str(prompt)
    fixed={**PROJECT["files"][1],"path":"test_solution.py"}
    assert Project(main="shop/order.py",files=[fixed]).fixed.path==fixed["path"]

def test_verify_reviewed_subset_is_isolated(client, monkeypatch):
    seen = mock(client, monkeypatch)
    checked = []
    async def verify(code, tests, *, project):
        checked.append((code, tests, project.files[0].content))
        return ValidationResult(status="passed" if "return 3" in project.files[0].content else "failed",
                                tests_sha256=hashlib.sha256(tests.encode()).hexdigest())
    monkeypatch.setattr(client.app.state.service.sandbox, "verify", verify)
    r = draft(client, actions=["review", "tests", "verify"])
    for _ in range(3):
        r = step(client, r)
    assert r["test_source"] == "fixed" and r["validation"]["status"] == "passed"
    url = "/api/workflows/" + r["id"] + "/verify-selection"
    body = {"revision": r["revision"], "paths": [CHANGE["path"]]}
    assert client.post(url, json={**body,"revision":0}).status_code == 409
    for invalid in [[], ["shop/ui.py"], [PROJECT["files"][1]["path"]], [CHANGE["path"]]*2]:
        assert client.post(url, json={**body,"paths":invalid}).status_code in (400,422)
    result = client.post(url, json=body)
    assert result.status_code == 200 and result.json()["validation"]["status"] == "passed"
    assert len(seen)==2 and len(checked)==3 and all(t == FIXED for _, t, _ in checked)
    assert client.get("/api/history/"+r["id"]).json()["workflow"] == r

@pytest.mark.skipif(os.environ.get("CODEPILOT_DOCKER_TESTS") != "1", reason="Docker opt-in")
def test_real_selection_uses_only_picked_versions(client, monkeypatch):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "examples" / "shop"
    def text(name):
        return (root/name).read_text(encoding="utf8")
    main, dep, tests = text("order.py"), text("utils/pricing.py"), text("tests/test_order.py")
    async def events(req, stream):
        yield {"type":"final", "usage":{}, "output":ModelOutput(
            code=main.replace("unit_price *", "unit_price * quantity *"),
            changes=[dict(path="utils/pricing.py", before="return 5", after="return 10")])}
    monkeypatch.setattr(client.app.state.service.llm,"events",events)
    p = {"main":"order.py", "files":[
        {**PROJECT["files"][0], "content":dep},
        {**PROJECT["files"][1], "path":"tests/test_order.py", "content":tests}]}
    r = client.post("/api/workflows",json={"project":p, "request":{"task":"review","code":main},
        "draft":{"goal":"修复并验证","actions":["review","verify"]}}).json()
    r = step(client, step(client, r))
    assert r["status"] == "completed" and r["validation"]["status"] == "passed", r["message"]
    def subset(*paths):
        res = client.post("/api/workflows/"+r["id"]+"/verify-selection",json={
            "revision":r["revision"],"paths":paths})
        assert res.status_code == 200
        return res.json()["validation"]
    primary, related = subset("order.py"), subset("utils/pricing.py")
    both = subset("order.py","utils/pricing.py")
    assert "2 failed, 3 passed" in primary["output"]
    assert related["status"] == "failed" and "5 passed" in both["output"]
    assert both["inputs_sha256"] == r["validation"]["inputs_sha256"]
    outcomes = [primary,related,both,r["baseline"]]
    assert len({x["inputs_sha256"] for x in outcomes}) == 4
    assert {x["tests_sha256"] for x in outcomes} == {hashlib.sha256(tests.encode()).hexdigest()}
    assert client.get("/api/history/"+r["id"]).json()["workflow"] == r
