"""All upstream and sandbox calls here are test doubles, including the maximum-length run."""

from datetime import datetime
import json

import httpx
import pytest

from backend.config import Settings
from backend.llm import ModelError
from backend.schemas import TaskRequest, ValidationResult
from backend.service import AssistantService
from evaluation.meter import BJ, MODEL, BASE, StopRun, Metered
from evaluation.protocol import PIPELINE, sha
from evaluation.release_cases import CASES, FEATURES, PROJECTS
from evaluation.release_feature import FeatureOnly
from evaluation.release_live import budget, SLOTS, LIMIT, window, measure
from evaluation.release_offline import checks


@pytest.mark.parametrize(
    "hm,allowed",
    [
        ("08:57", False),
        ("09:00", False),
        ("11:59", False),
        ("12:00", True),
        ("13:56", True),
        ("13:57", False),
        ("14:00", False),
        ("17:59", False),
        ("18:00", True),
        ("23:59", False),
    ],
)
def test_release_time(hm, allowed):
    at = datetime.fromisoformat("2026-12-29T" + hm).replace(tzinfo=BJ)
    if allowed:
        assert window(at) == at.isoformat()
    else:
        with pytest.raises(StopRun):
            window(at)
    with pytest.raises(StopRun):
        window(at.replace(day=30))


def test_release_cap(tmp_path):
    assert sum(SLOTS.values()) == 73 and len(SLOTS) == 36 and len(list(checks())) == 46
    ledger = budget(tmp_path / "fake.db", lambda: "mock")
    with pytest.raises(StopRun):
        ledger.reserve("P01-A", 2, "a", 1)
    key, _ = ledger.reserve("F01", 1, "a", LIMIT)
    with pytest.raises(StopRun):
        ledger.finish(key, {"usage": {}})
    with pytest.raises(StopRun):
        ledger.reserve("F02", 1, "b", 1)
    ledger.finish(key, {"usage": {"prompt_tokens": LIMIT - 4, "completion_tokens": 1}})
    with pytest.raises(StopRun):
        ledger.reserve("F02", 1, "b", 1)


async def test_feature_lock():
    only = FeatureOnly(None)
    with pytest.raises(ModelError, match="冻结样例"):
        await only.generate(TaskRequest(**FEATURES["F01"], code="unexpected"))
    assert not only.done


async def test_maximum_release_offline(tmp_path, monkeypatch):
    assert len(CASES) == 12
    settings = Settings(
        _env_file=None, model=MODEL, api_base=BASE, api_key="fixture", database=str(tmp_path / "fake.db")
    )
    service = AssistantService(settings)
    book = budget(tmp_path / "meter.db", lambda: "mock")
    client = service.llm = Metered(settings, book)
    posted = []

    class Fake:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            slot = client.slot
            posted.append(slot)
            payload = kwargs["json"]
            assert payload["model"] == "deepseek-flash" and url == BASE + "/chat/completions"
            assert 0 < payload["max_tokens"] <= 3072
            result = dict(code="BAD", explanation="demo", documentation="demo", suggestions=["demo"])
            if slot.startswith(("P", "W")):
                row = PROJECTS[slot[:3]]
                body = payload["messages"][1]["content"]
                assert row["test"] not in body and "def test_policy_" not in body
                if slot.endswith("-A"):
                    assert "project_files" not in json.loads(body) or not json.loads(body)["project_files"]
                if slot == "W01" and client.seq == 1:
                    result["suggestions"] = PIPELINE
                elif slot.startswith("W") and client.seq == (2 if slot == "W01" else 1):
                    dep = row["dep"]
                    result["changes"] = [dict(path=dep, before=row["files"][dep], after=row["correct_dep"])]
                elif slot.startswith("W") and client.seq == SLOTS[slot] - 1:
                    result["code"] = "OK"
            elif slot in CASES:
                if client.seq == 1:
                    assert "def test_case_" not in str(payload)
                if client.seq == 3:
                    result["code"] = "OK"
            return httpx.Response(
                200,
                json=dict(
                    choices=[dict(finish_reason="stop", message=dict(content=json.dumps(result)))],
                    usage=dict(prompt_tokens=100, completion_tokens=20),
                ),
            )

    async def verify(code, tests, project=None):
        ok = code == "OK"
        return ValidationResult(
            status="passed" if ok else "failed", exit_code=0 if ok else 1, tests_sha256=sha(tests)
        )

    async def host(meter):
        feature = FeatureOnly(meter)
        for data in FEATURES.values():
            await feature.generate(TaskRequest(**data))
        return feature.done

    found = {
        key: dict(
            files=[
                dict(path=path, kind="rule" if path.endswith(".md") else "import", content=row["files"][path])
                for path in row["gold"]
            ]
        )
        for key, row in PROJECTS.items()
    }
    monkeypatch.setattr(httpx, "AsyncClient", Fake)
    monkeypatch.setattr(service.sandbox, "verify", verify)
    with pytest.raises(StopRun):
        await measure(service, tmp_path, "finish", found, host=host)
    assert len(await measure(service, tmp_path, "pilot", found, host=host)) == 3
    for _ in range(2):
        assert await measure(service, tmp_path, "finish", found, host=host) == set(SLOTS)
    assert len(posted) == 73
    assert all(c["state"] == "done" for c in book.rows())
