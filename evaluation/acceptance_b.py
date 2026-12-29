"""CodePilot B. Explicit paid entry point. The offline staging tool never calls this main()."""
import argparse
import ast
import asyncio
import re
import time

from backend.config import Settings
from backend.executor import dispatch
from backend.llm import ModelError
from backend.schemas import RepairRequest, TaskRequest
from backend.service import AssistantService
from backend.workflow import Command, Run, Start
from evaluation.meter import BASE, MODEL, SLOTS, Ledger, Metered, StopRun, window
from evaluation.prepare_b import frozen
from evaluation.protocol import (CASES, PILOT, PIPELINE, RESULTS, STAGE, basic, contract, project_arm,
                                 projects, read_json, sha, workflow_input, write_json)
from evaluation.run import first_request

DATA = {case["id"]: case for case in CASES}
BASIC = basic()
STRUCTURE = {
    "java": (r"\bclass\s+Search\b", r"\bstatic\b", r"int\s*\[\s*\]"),
    "javascript": (r"\bfunction\s+binary_search\b",),
    "cpp": (r'#include\s*[<"]vector', r"vector\s*<\s*int\s*>"),
    "go": (r"\bpackage\s+search\b", r"func\s+binary_search\b", r"\[\]int"),
    "rust": (r"fn\s+binary_search\b", r"&\[i32\]", r"->\s*i32"),
    "typescript": (r"number\s*\[\]", r"\)\s*:\s*number"),
}


def schedule():
    # Interleave and rotate arm order to spread time effects. The same pilot slots are reused.
    plan = list(BASIC)
    for index, key in enumerate(DATA):
        plan.extend(key + "-" + a for a in ("BA" if index % 2 else "AB"))
    for i in range(6):
        plan.extend(f"P{i+1:02}-{a}" for a in ("ABC", "BCA", "CAB", "ACB", "BAC", "CBA")[i])
    plan.extend(["W01", "W02", "W03"])
    pilot = [x for x in plan if x.rsplit("-", 1)[0] in PILOT or x in PILOT]
    return pilot, [x for x in plan if x not in pilot]


def verify_result(validation, tests):
    if validation["tests_sha256"] != sha(tests):
        raise StopRun("固定测试校验值变化")
    if validation["status"] == "unavailable" or (validation["status"] == "error" and validation["exit_code"] is None):
        raise StopRun("Docker 不可用，停止发送")
    return validation


async def verify(service, code, tests, project=None):
    actual = await service.sandbox.verify(code, tests, project=project)
    return verify_result(actual.model_dump(), tests)


async def feature(service, slot):
    req = TaskRequest(**BASIC[slot])
    output = await service.task(req)
    result = dict(task=req.task.value, language=req.language, output=output.model_dump(mode="json"))
    if slot in ("F01", "F02", "F04", "F07"):
        index = {"F01": 6, "F02": 0, "F04": 6, "F07": 19}[slot]
        v = await verify(service, req.prefix + output.code + req.suffix, CASES[index]["tests"])
        result.update(status=v["status"], validation=v)
    elif slot == "F05":
        positive = await verify(service, CASES[6]["reference"], output.code)
        negative = await verify(service, CASES[7]["buggy"], output.code)
        ok = positive["status"] == "passed" and negative["status"] == "failed" and negative["exit_code"] == 1
        result.update(status="detected" if ok else "undetected", reference=positive, mutant=negative)
    elif req.language != "python":
        checks = [r"\bbinary_search\s*\(", r"-\s*1\b", *STRUCTURE[req.language]]
        missing = [p for p in checks if not re.search(p, output.code)]
        result.update(status="structure_missing" if missing else "structure_present", missing=missing, executed=False)
    else:
        result.update(status="needs_review", executed=False)
    return result


async def dataset(service, slot):
    key, arm = slot.rsplit("-", 1)
    case = DATA[key]
    tests = case["tests"]
    req = TaskRequest(**first_request(case, "baseline" if arm == "A" else "context"))
    result = {"kind": case["kind"], "test_sha256": sha(tests)}
    try:
        answer = await service.task(req)
    except ModelError as exc:
        result.update(status="model_error", error=str(exc))
        if arm == "B":
            result["C"] = dict(status="model_error", reused=True, repairs=0)
        return result
    validation = await verify(service, answer.code, tests)
    result.update(output=answer.model_dump(mode="json"), validation=validation, status=validation["status"])
    if arm == "B":
        c = result["C"] = dict(reused=True, status=result["status"], repairs=0)
        if result["status"] in ("syntax_error", "failed"):
            started = time.perf_counter()
            retry = await service.repair(RepairRequest(code=answer.code, tests=tests,
                                         requirement=case["requirement"], max_repairs=2))
            c["extra_ms"] = round((time.perf_counter()-started)*1000)
            for item in retry.rounds:
                verify_result(item.validation.model_dump(), tests)
            if retry.rounds[0].code != answer.code or retry.rounds[0].validation.status != result["status"]:
                raise StopRun("B 组复验与首次验证结果不符")
            c.update(status=retry.status, repairs=len(retry.rounds)-1, detail=retry.model_dump(mode="json"))
    return result


def reuses(code, row):
    """Static evidence only. Count imports used as calls or as a map function."""
    try:
        nodes = list(ast.walk(ast.parse(code)))
    except (SyntaxError, RecursionError, ValueError):
        return False
    module = row["dep"][:-3].replace("/", ".")
    symbol = row["symbol"]
    names = {n.asname or n.name for node in nodes if isinstance(node, ast.ImportFrom) and node.module == module
             for n in node.names if n.name == symbol}
    names.update((n.asname or n.name)+"."+symbol for node in nodes if isinstance(node, ast.Import)
                 for n in node.names if n.name == module)
    def name(f):
        if isinstance(f, (ast.Name, ast.Attribute)):
            try:
                return ast.unparse(f)
            except RecursionError:
                return None
        return None
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        if name(node.func) in names:
            return True
        if name(node.func) == "map" and node.args and name(node.args[0]) in names:
            return True
    return False


async def advance(run, action, draft=None):
    revision = run.revision
    async for _ in dispatch(run, Command(revision=revision, action=action, draft=draft)):
        pass
    if run.revision <= revision:
        raise StopRun("计划未推进")


async def project_case(service, slot, found, *, samples=None, limits=None):
    key = slot[:3]
    row = (projects() if samples is None else samples)[key]
    workflow = key.startswith("W")
    if workflow:
        project, local = workflow_input(row, found[key])
    else:
        project, local = project_arm(row, slot[-1], found[key]), []
    goal = row["requirement"]
    actions = PIPELINE if workflow else ["fix"]
    req = TaskRequest(task=actions[0], code=row["files"][row["main"]], requirement=goal, use_context=False)
    body = Start(request=req, stream=False, project=project, mode="step",
                 draft=dict(goal=goal, actions=actions, budget=(limits or SLOTS)[slot], max_repairs=2))
    run = Run(body, service)
    result = dict(title=row["title"], gold=row["gold"], local_plan=local, approved=actions)
    if not run.cost:
        raise StopRun("无法执行预定计划 " + run.message)
    if slot == "W01":
        approved = run.draft.model_copy(deep=True)
        await advance(run, "smart", approved)
        result["smart"] = dict(actions=run.draft.actions, message=run.message)
        await advance(run, "edit", approved)
    while run.state in ("draft", "ready"):
        await advance(run, "step")
        if run.baseline:
            verify_result(run.baseline, row["files"][row["test"]])
        if run.validation:
            verify_result(run.validation, row["files"][row["test"]])
        if run.revision > 10:
            raise StopRun("计划超出授权步骤")
    tests = row["files"][row["test"]]
    result.update(snapshot=run.view(), test_sha256=sha(tests), reused_api=reuses(run.code, row),
                  context_tokens=sum(f["tokens"] for step in run.steps for f in step.get("context", [])))
    if workflow:
        if set(run.changes) - {row["dep"]} or run.acceptance.content != tests:
            raise StopRun("超出项目授权范围")
        result.update(status=(run.validation or {}).get("status", "not_verified"),
                      completed=run.state == "completed", dependency_changed=bool(run.changes),
                      new_tests_sha256=sha(run.tests) if run.tests else None)
    else:
        result["selected"] = [f.path for f in project.for_task("fix")]
        if run.changes:
            raise StopRun("只读文件被更改")
        if run.state == "completed" and run.steps[0]["output"]["code"].strip():
            v = await verify(service, run.code, tests, contract(row))
            result.update(validation=v, status=v["status"])
        else:
            result.update(status="blocked_or_invalid", reused_api=False)
    return result


async def evaluate(service, slot, found):
    if slot.startswith("F"):
        return await feature(service, slot)
    if slot.startswith(("P", "W")):
        return await project_case(service, slot, found)
    return await dataset(service, slot)


def rowpath(root, slot):
    return root / "rows" / (slot + ".json")


async def run_slots(service, root, slots, found):
    for slot in slots:
        path = rowpath(root, slot)
        if path.exists():
            continue
        service.llm.begin(slot)
        started = time.perf_counter()
        try:
            result = await evaluate(service, slot, found)
        except ModelError as exc:
            result = dict(status="model_error", error=str(exc))
        result.update(slot=slot, duration_ms=round((time.perf_counter()-started)*1000))
        calls = service.llm.ledger.rows()
        own = [c for c in calls if c["slot"] == slot]
        if not own or any(c["state"] != "done" for c in own):
            raise StopRun("请求证据缺失")
        result["calls"] = [c["id"] for c in own]
        write_json(path, result)
        print(slot, result["status"], len(calls), f'{sum(c["charged"] for c in calls)/1e6:.6f}', flush=True)
        if len(calls) >= 2 and all(c.get("error") for c in calls[-2:]):
            raise StopRun("连续两次输出无效，暂停检查")


def check_evidence(root, ledger, *, require_pilot):
    pilot, rest = schedule()
    calls = ledger.rows()
    if any(c["state"] != "done" for c in calls):
        raise StopRun("存在未结请求，禁止重发")
    done = {c["id"]: c["slot"] for c in calls}
    for slot in pilot + rest:
        path = rowpath(root, slot)
        if path.exists():
            row = read_json(path)
            if not row["calls"] or row["slot"] != slot or any(done.get(x) != slot for x in row["calls"]):
                raise StopRun("既有实验记录与台账不一致")
        elif require_pilot and slot in pilot:
            raise StopRun("请先完成试跑并检查结果")


async def main(phase):
    window()
    frozen()
    settings = Settings(model=MODEL, api_base=BASE, database=str(RESULTS / "history.sqlite3"),
                        model_timeout=90, docker_wsl_distro="Ubuntu", execution_timeout=30,
                        sandbox_image="course-codepilot-sandbox:0.1")
    if not settings.api_key:
        raise StopRun("现有后端未配置可用密钥")
    RESULTS.mkdir(exist_ok=True, parents=True)
    ledger = Ledger(RESULTS / "calls.sqlite3")
    check_evidence(RESULTS, ledger, require_pilot=phase == "--finish")
    pilot, rest = schedule()
    service = AssistantService(settings)
    service.llm = Metered(settings, ledger)
    v = await verify(service, CASES[0]["reference"], CASES[0]["tests"])
    if v["status"] != "passed":
        raise StopRun("Docker 冒烟失败，未启动付费实验")
    try:
        await run_slots(service, RESULTS, pilot if phase == "--pilot" else rest, read_json(STAGE / "retrieved.json"))
    finally:
        from evaluation.export_b import export
        export(RESULTS)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    phases = parser.add_mutually_exclusive_group(required=True)
    phases.add_argument("--pilot", action="store_true")
    phases.add_argument("--finish", action="store_true")
    try:
        asyncio.run(main("--pilot" if parser.parse_args().pilot else "--finish"))
    except StopRun as exc:
        raise SystemExit(str(exc)) from None
