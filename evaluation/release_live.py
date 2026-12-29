"""One approved v1 run. No automated retries. Private outputs live outside public packages."""

import argparse
import asyncio
import time
from datetime import datetime, timedelta

from backend.config import Settings
from backend.llm import ModelError
from backend.schemas import TaskRequest, RepairRequest
from backend.service import AssistantService
from backend.usage import peak
from evaluation.acceptance_b import project_case, verify, verify_result, rowpath
from evaluation.meter import BJ, BASE as API, MODEL, Ledger, Metered, StopRun
from evaluation.protocol import read_json, write_json
from evaluation.release_cases import CASES, PROJECTS, FEATURES, LAST_TEST
from evaluation.release_feature import drive
from evaluation.release_offline import BASE, frozen

OUT = BASE / "private"
PILOT = ["G01", "R01", "P01-B"]
SLOTS = {k: 3 for k in CASES}
for i, order in enumerate(("BCA", "CAB", "ABC", "ACB"), 1):
    SLOTS.update({f"P{i:02}-{a}": 1 for a in order})
SLOTS.update(W01=6, W02=5, W03=5)
SLOTS.update({k: 1 for k in FEATURES})
LIMIT = 900_000  # microyuan, another 0.10 yuan kept out of the allowance


def window(now=None):
    at = now or datetime.now(BJ)
    if (
        at.date().isoformat() != "2026-12-29"
        or peak(at)
        or peak(at + timedelta(minutes=3))
        or at.hour == 23
        and at.minute >= 57
    ):
        raise StopRun("不在本轮空闲时段或已临近边界")
    return at.isoformat()


def budget(path, clock=window):
    if sum(SLOTS.values()) != 73 or len(SLOTS) != 36:
        raise StopRun("实验范围有变")
    return Ledger(path, slots=SLOTS, limit=LIMIT, clock=clock)


async def single(service, row):
    tests = row["tests"]
    answer = await service.task(TaskRequest(**row["request"]))
    trial = await verify(service, answer.code, tests)
    item = dict(
        first=trial["status"],
        status=trial["status"],
        test_sha256=row["test_hash"],
        validation=trial,
        repairs=0,
    )
    if trial["status"] in ("failed", "syntax_error"):
        repair = await service.repair(
            RepairRequest(
                code=answer.code, tests=tests, max_repairs=2, requirement=row["request"]["requirement"]
            )
        )
        for attempt in repair.rounds:
            verify_result(attempt.validation.model_dump(), tests)
        if repair.rounds[0].validation.status != trial["status"] or repair.rounds[0].code != answer.code:
            raise StopRun("原始验证不一致")
        item.update(
            status=repair.status, repairs=len(repair.rounds) - 1, detail=repair.model_dump(mode="json")
        )
    return item


async def feature(service, key, output):
    if key == "F05":
        ref = FEATURES[key]["code"]
        positive = await verify(service, ref, output["code"])
        negative = await verify(service, ref.replace(">=", ">"), output["code"])
        ok = positive["status"] == "passed" and negative["status"] == "failed" and negative["exit_code"] == 1
        return dict(status="detected" if ok else "undetected", reference=positive, mutant=negative)
    if key == "F07":
        v = await verify(service, output["code"], LAST_TEST)
        return dict(status=v["status"], validation=v)
    return dict(status="received", executed=False)


def inspect(root, ledger):
    calls = ledger.rows()
    if any(c["state"] != "done" for c in calls):
        raise StopRun("存在未结请求，禁止重发，请核对账单")
    if any(c["slot"] not in SLOTS for c in calls):
        raise StopRun("存在非本次实验调用")
    by_slot = {}
    for c in calls:
        by_slot.setdefault(c["slot"], []).append(c["id"])
    done = set()
    for key in SLOTS:
        p = rowpath(root, key)
        if p.exists():
            row = read_json(p)
            if row["slot"] != key or not row["calls"] or row["calls"] != by_slot.get(key):
                raise StopRun("台账与记录不符 " + key)
            done.add(key)
    return done


def save(root, ledger, key, result):
    calls = ledger.rows()
    ids = [c["id"] for c in calls if c["slot"] == key]
    if not ids or any(c["state"] != "done" for c in calls):
        raise StopRun("未取得完整用量")
    write_json(rowpath(root, key), dict(result, slot=key, calls=ids))
    print(key, result["status"], len(calls), f"{sum(c['estimated_cny'] for c in calls):.8f}", flush=True)
    if len(calls) >= 2 and all(c.get("error") for c in calls[-2:]):
        raise StopRun("连续模型输出无效，暂停检查")


async def measure(service, root, phase, found, *, host=drive):
    client = service.llm
    done = inspect(root, client.ledger)
    if phase != "pilot" and not set(PILOT) <= done:
        raise StopRun("请先完成试跑")
    for key in PILOT if phase == "pilot" else SLOTS:
        if key in done or key in FEATURES:
            continue
        client.begin(key)
        started = time.perf_counter()
        try:
            if key in CASES:
                result = await single(service, CASES[key])
            else:
                result = await project_case(service, key, found, samples=PROJECTS, limits=SLOTS)
        except ModelError as exc:
            result = dict(status="model_error", error=str(exc))
        result["duration_ms"] = round(1000 * (time.perf_counter() - started))
        save(root, client.ledger, key, result)
    if phase == "finish" and not set(FEATURES) <= done:
        outputs = await host(client)
        for key in FEATURES:
            if key not in done:
                save(root, client.ledger, key, await feature(service, key, outputs[key]))
    return inspect(root, client.ledger)


async def main(phase):
    if BASE.name != "release-b":
        raise StopRun("1.0.0 的独立验收已结束，请使用归档结果")
    frozen()
    window()
    OUT.mkdir(exist_ok=True)
    ledger = budget(OUT / "calls.sqlite3")
    done = inspect(OUT, ledger)
    if len(done) == len(SLOTS):
        raise StopRun("已完成，禁止重复调用")
    opts = Settings(
        model=MODEL,
        api_base=API,
        database=str(OUT / "history.sqlite3"),
        model_timeout=90,
        docker_wsl_distro="Ubuntu",
        execution_timeout=30,
        sandbox_image="course-codepilot-sandbox:0.1",
    )
    if not opts.api_key:
        raise StopRun("本地模型设置不可用")
    service = AssistantService(opts)
    service.llm = Metered(opts, ledger)
    sample = CASES["G01"]
    check = await verify(service, sample["reference"], sample["tests"])
    if check["status"] != "passed":
        raise StopRun("Docker 冒烟失败")
    done = await measure(service, OUT, phase, read_json(BASE / "retrieved.json"))
    print("Finished", len(done), "observations")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["pilot", "finish"])
    try:
        asyncio.run(main(parser.parse_args().phase))
    except StopRun as exc:
        raise SystemExit(str(exc)) from None
