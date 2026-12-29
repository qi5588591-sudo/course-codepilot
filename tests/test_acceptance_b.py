"""Offline fixtures only. The full schedule rehearsal stubs both HTTP and Docker."""
import json
import os
from datetime import datetime, timedelta

import httpx
import pytest

from backend.config import Settings
from backend.prompts import build_messages
from backend.schemas import TaskRequest, ValidationResult
from backend.service import AssistantService
from evaluation import meter
from evaluation.acceptance_b import (BASIC, DATA, check_evidence, reuses, rowpath, run_slots, schedule)
from evaluation.export_b import export
from evaluation.prepare_b import checks, corpus
from evaluation.protocol import PIPELINE, project_arm, projects, read_json, sha, workflow_input
from evaluation.run import first_request


def test_corpus():
    assert len(corpus()) == 64
    assert len(list(checks())) == 66
    assert sum(r["kind"] == "generate" for r in DATA.values()) == 30
    for key, case in DATA.items():
        if case["kind"] == "fix":
            assert case["tests"] == DATA[key.replace("fix-", "gen-")]["tests"]
        for mode in ["baseline", "context"]:
            req = TaskRequest(**first_request(case, mode))
            payload = json.loads(build_messages(req)[-1]["content"])
            assert not payload["error_log"] and "tests" not in payload and "reference" not in payload
            assert payload.get("context_files", []) == (case["context_files"] if mode == "context" else [])


def test_schedule_and_caps():
    pilot, rest = schedule()
    assert len(pilot) == 9 and sum(meter.SLOTS[x] for x in pilot) == 16
    assert len(pilot+rest) == len(set(pilot+rest)) == 126
    assert set(pilot+rest) == set(meter.SLOTS)
    assert sum(meter.SLOTS.values()) == meter.MAX_CALLS == 229
    assert len(BASIC) == 15 and len({r["task"] for r in BASIC.values()}) == 9


def fake_folders():
    return {key: {"files": project_arm(row, "C", {}).model_dump()["files"]} for key, row in projects().items()}


def test_separation_and_visibility():
    rows = projects()
    for key, row in rows.items():
        assert reuses(row["reference"], row)
        assert not reuses("print('comment')", row)
        visible = fake_folders()[key]
        if key.startswith("P"):
            arms = [project_arm(row, a, visible) for a in "ABC"]
            assert not arms[0].files and all(not f.editable for p in arms for f in p.files)
            assert row["files"][row["dep"]] == row["correct_dep"]
        else:
            twin = rows["P"+key[1:]]
            assert row["files"][row["dep"]] != twin["files"][row["dep"]]
            assert row["files"][row["test"]] == twin["files"][row["test"]]
            assert row["files"][row["main"]] == twin["files"][row["main"]]
            p, actions = workflow_input(row, visible)
            assert actions and p.fixed.content == row["files"][row["test"]]
            assert [f.path for f in p.files if f.editable] == [row["dep"]]
            arms = [p]
        for project in arms:
            for task in ["fix", "review", "tests", "docs"]:
                req = TaskRequest(task=task, code=row["files"][row["main"]])
                req._project = project
                payload = json.loads(build_messages(req)[-1]["content"])
                assert row["test"] not in [f["path"] for f in payload["project_files"]]
                assert row["files"][row["test"]] not in str(payload)


@pytest.mark.parametrize("moment,allowed", [(meter.START-timedelta(seconds=1), False), (meter.START, True),
                                           (meter.END-timedelta(seconds=1), True), (meter.END, False)])
def test_time(monkeypatch, moment, allowed):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz)
    monkeypatch.setattr(meter, "datetime", Clock)
    if allowed:
        assert meter.window() == moment.isoformat()
    else:
        with pytest.raises(meter.StopRun):
            meter.window()


def test_ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(meter, "window", lambda: "offline")
    first = meter.Ledger(tmp_path / "offline.sqlite3")
    again = meter.Ledger(first.path)
    for label, seq in [("F01", 2), ("unknown", 1), ("gen-01-B", 4), ("W02", 6)]:
        with pytest.raises(meter.StopRun):
            first.reserve(label, seq, "demo", 100)
    key, data = first.reserve("F01", 1, "a", 100)
    assert data is None
    with pytest.raises(meter.StopRun):
        again.reserve("F01", 1, "a", 100)
    with pytest.raises(meter.StopRun):
        again.reserve("F02", 1, "b", 100)
    with pytest.raises(meter.StopRun):
        first.finish(key, {"usage": {}})
    with pytest.raises(meter.StopRun):
        first.finish(key, {"usage": {"prompt_tokens": 101, "completion_tokens": 0}})
    first.finish(key, {"usage": {"prompt_tokens": 40, "completion_tokens": 10, "prompt_cache_hit_tokens": 20}})
    assert again.rows()[0]["charged"] == 80
    assert again.reserve("F01", 1, "a", 100)[1]["estimated_cny"] == pytest.approx(.0000604)
    with pytest.raises(meter.StopRun):
        again.reserve("F01", 1, "changed", 100)
    with pytest.raises(meter.StopRun):
        again.reserve("F02", 1, "b", meter.LIMIT-79)
    again.reserve("F02", 1, "b", meter.LIMIT-80)
    assert sum(c["charged"] for c in first.rows()) == meter.LIMIT


def demo_service(tmp_path, monkeypatch):
    monkeypatch.setattr(meter, "window", lambda: "offline")
    service = AssistantService(Settings(_env_file=None, model=meter.MODEL, api_base=meter.BASE, api_key="mock",
                                        database=str(tmp_path/"mock.sqlite3")))
    service.llm = meter.Metered(service.settings, meter.Ledger(tmp_path/"calls.sqlite3"))
    return service


class StubHTTP:
    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def post(self, *args, **kwargs):
        raise httpx.ConnectError("offline")


async def test_outage_is_never_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", StubHTTP)
    service = demo_service(tmp_path, monkeypatch)
    for _ in range(2):
        service.llm.begin("F01")
        with pytest.raises(meter.StopRun):
            await service.task(TaskRequest(**BASIC["F01"]))
    rows = service.llm.ledger.rows()
    assert len(rows) == 1 and rows[0]["state"] == "pending" and rows[0]["charged"] == rows[0]["reserved"]


async def test_full_rehearsal(tmp_path, monkeypatch, capsys):
    service = demo_service(tmp_path, monkeypatch)
    client = service.llm
    rows = projects()
    posted = []

    class OfflineHTTP(StubHTTP):
        async def post(self, url, **kwargs):
            payload = kwargs["json"]
            assert url == meter.BASE+"/chat/completions" and payload["model"] == meter.MODEL
            assert 0 < payload["max_tokens"] <= 3072
            posted.append(client.slot)
            result = dict(code="BAD", explanation="demo", documentation="demo", suggestions=["demo"])
            if client.slot.startswith("W"):
                row = rows[client.slot]
                sent = json.loads(payload["messages"][1]["content"])
                assert row["test"] not in [f["path"] for f in sent.get("project_files", [])]
                if client.slot == "W01" and client.seq == 1:
                    result["suggestions"] = PIPELINE
                elif client.seq == (2 if client.slot == "W01" else 1):
                    dep = row["dep"]
                    result["changes"] = [dict(path=dep, before=row["files"][dep], after=row["correct_dep"])]
                elif client.seq == meter.SLOTS[client.slot]-1:
                    result["code"] = "OK"
            if client.slot.endswith("-B") and client.seq == 3:
                result["code"] = "OK"
            body = dict(choices=[dict(finish_reason="stop", message=dict(content=json.dumps(result)))],
                        usage=dict(prompt_tokens=10, completion_tokens=10))
            return httpx.Response(200, json=body)

    async def fake_verify(code, tests, *, project=None):
        passed = code == "OK"
        return ValidationResult(status="passed" if passed else "failed", exit_code=0 if passed else 1,
                                tests_sha256=sha(tests))

    monkeypatch.setattr(httpx, "AsyncClient", OfflineHTTP)
    monkeypatch.setattr(service.sandbox, "verify", fake_verify)
    pilot, rest = schedule()
    with pytest.raises(meter.StopRun):
        check_evidence(tmp_path, client.ledger, require_pilot=True)
    await run_slots(service, tmp_path, pilot, fake_folders())
    assert len(posted) == 16
    check_evidence(tmp_path, client.ledger, require_pilot=True)
    await run_slots(service, tmp_path, pilot+rest, fake_folders())
    assert len(posted) == meter.MAX_CALLS
    client.begin("F01")
    await service.task(TaskRequest(**BASIC["F01"]))
    assert len(posted) == meter.MAX_CALLS
    export(tmp_path)
    summary = read_json(tmp_path / "summary.json")
    assert summary["calls"] == 229 and summary["observations"] == 171
    assert summary["unassigned_calls"] == 0 and summary["finished_slots"] == 126
    assert summary["groups"]["python45C"]["passed"] == 45
    assert summary["groups"]["python45C"]["mean"]["input_tokens"] == 30
    assert summary["groups"]["python45B"]["mean"]["input_tokens"] == 10
    assert summary["groups"]["python45C"]["recovery_rate"] == 1
    assert summary["groups"]["python45C"]["mean_repairs"] == 2
    assert "Authorization" not in (tmp_path / "raw.jsonl").read_text(encoding="utf-8")
    assert summary["groups"]["workflow"]["completed_and_passed"] == 3
    assert summary["groups"]["feature"]["n"] == 15
    assert summary["groups"]["projectB"]["n"] == 6
    assert read_json(rowpath(tmp_path, "W02"))["dependency_changed"]
    capsys.readouterr()


@pytest.mark.skipif(os.environ.get("CODEPILOT_DOCKER_TESTS") != "1", reason="requires the sandbox image")
async def test_order_workflow_mock_model_real_docker(tmp_path, monkeypatch):
    """W01: bad main, correct patch, failing independent test, one correction, docs."""
    service = demo_service(tmp_path, monkeypatch)
    row = projects()["W01"]
    tests = row["files"][row["test"]]
    example_test = "def test_other():\n    assert False\n"
    received = []

    class OfflineOrder(StubHTTP):
        async def post(self, url, **kwargs):
            sent = json.loads(kwargs["json"]["messages"][1]["content"])
            received.append(sent)
            dep = row["dep"]
            result = [
                dict(suggestions=PIPELINE),
                dict(code=row["files"][row["main"]], changes=[dict(
                    path=dep, before=row["files"][dep], after=row["correct_dep"])]),
                dict(code=example_test),
                dict(code=row["reference"]),
                dict(documentation="mock docs"),
            ][len(received)-1]
            return httpx.Response(200, json=dict(choices=[dict(finish_reason="stop", message=dict(
                content=json.dumps(result)))], usage=dict(prompt_tokens=10, completion_tokens=10)))

    monkeypatch.setattr(httpx, "AsyncClient", OfflineOrder)
    await run_slots(service, tmp_path, ["W01"], fake_folders())
    result = read_json(rowpath(tmp_path, "W01"))
    snap = result["snapshot"]
    assert result["completed"] and result["dependency_changed"] and snap["rounds"] == 1
    assert snap["baseline"]["status"] == snap["steps"][2]["validation"]["status"] == "failed"
    assert snap["validation"]["status"] == "passed" and snap["tests"] == example_test
    assert all(v["tests_sha256"] == sha(tests) for v in (
        snap["baseline"], snap["steps"][2]["validation"], snap["validation"]))
    assert received[3]["context_files"] == [] and "固定验收未通过" in received[3]["error_log"]
    assert received[4]["code"] == row["reference"]
    assert all("assert order_total(" not in str(req) and "test_order.py" not in str(req) for req in received)


async def test_truncated_answer_is_charged_once(tmp_path, monkeypatch):
    class Truncated(StubHTTP):
        async def post(self, url, **kwargs):
            body = dict(choices=[dict(finish_reason="length", message=dict(content="{"))],
                        usage=dict(prompt_tokens=100, completion_tokens=1536))
            return httpx.Response(200, json=body)

    monkeypatch.setattr(httpx, "AsyncClient", Truncated)
    service = demo_service(tmp_path, monkeypatch)
    await run_slots(service, tmp_path, ["gen-01-B"], {})
    export(tmp_path)
    summary = read_json(tmp_path / "summary.json")
    assert summary["invalid"] == summary["calls"] == 1
    assert summary["groups"]["python45C"]["recovery_rate"] is None
    assert summary["groups"]["python45B"]["statuses"] == {"model_error": 1}
    assert summary["conservative_cny"] == pytest.approx(.006244)
    assert service.llm.ledger.rows()[0]["invalid_output"] == "{"
