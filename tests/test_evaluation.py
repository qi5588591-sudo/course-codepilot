"""Offline contract checks. Never call a provider or run generated code here."""
import json
from argparse import Namespace

import httpx
import pytest

from evaluation.run import evaluate
from evaluation.summarize import summarize


def options(tmp_path, **overrides):
    defaults = dict(kind="fix", mode="repair", limit=1, dry_run=False, fail_fast=False,
                    output=tmp_path / "fixture.jsonl", url="http://testserver")
    return Namespace(**{**defaults, **overrides})


@pytest.mark.parametrize("mode,limit,first,maximum", [
    ("all", 2, 6, 10), ("all", 0, 135, 225), ("baseline", 2, 2, 2),
])
async def test_offline_budget(tmp_path, capsys, mode, limit, first, maximum):
    args = options(tmp_path, kind="all", mode=mode, limit=limit, dry_run=True)
    await evaluate(args)
    result = json.loads(capsys.readouterr().out)
    assert (result["model_calls_at_least"], result["model_calls_at_most"]) == (first, maximum)
    assert not args.output.exists()


@pytest.mark.parametrize("original_status", ["failed", "unavailable"])
async def test_initial_fix_is_blind_and_feedback_keeps_tests(tmp_path, monkeypatch, original_status):
    args = options(tmp_path)
    requests = []
    case = dict(id="unit", kind="fix", requirement="return x", buggy="def f(x): return 0",
                reference="private_reference", tests="independent_test", context_files=[])
    monkeypatch.setattr("evaluation.run.records", lambda: [case])

    def reply(request):
        if request.url.path == "/health":
            return httpx.Response(200, json={"model_configured": True, "model": "fixture"})
        data = json.loads(request.content)
        requests.append((request.url.path, data))
        if request.url.path == "/api/verify":
            if len(requests) == 1:
                return httpx.Response(200, json={"status": "passed"})
            return httpx.Response(200, json={"status": original_status, "output": "private_trace"})
        if request.url.path == "/api/tasks":
            assert data["code"] == case["buggy"]
            assert not any(marker in request.content for marker in
                           [b"private_trace", b"private_reference", b"independent_test"])
            return httpx.Response(200, json={"code": "candidate", "usage": {"total_tokens": 3}})
        assert request.url.path == "/api/repair"
        assert data["tests"] == case["tests"] and data["max_repairs"] == 2
        return httpx.Response(200, json={"status": "passed", "usage": {"total_tokens": 4}})

    client = httpx.AsyncClient
    monkeypatch.setattr("evaluation.run.httpx.AsyncClient",
                        lambda **kw: client(transport=httpx.MockTransport(reply), **kw))
    await evaluate(args)
    row = json.loads(args.output.read_text(encoding="utf8"))
    assert row["original_validation"]["output"] == "private_trace"
    if original_status == "unavailable":
        assert len(requests) == 2 and row["final_status"] == "error"
    else:
        assert [path for path, _ in requests] == [
            "/api/verify", "/api/verify", "/api/tasks", "/api/verify", "/api/repair"]
        assert next(summarize(args.output))["total_tokens"] == 7


async def test_fail_fast_saves_sanitized_error_without_retry(tmp_path, monkeypatch):
    args = options(tmp_path, kind="generate", mode="all", limit=2, fail_fast=True)
    paths = []

    def reply(request):
        paths.append(request.url.path)
        if request.url.path == "/health":
            return httpx.Response(200, json={"model_configured": True, "model": "fixture"})
        if request.url.path == "/api/verify":
            return httpx.Response(200, json={"status": "passed"})
        return httpx.Response(402, text="provider-private")

    client = httpx.AsyncClient
    monkeypatch.setattr("evaluation.run.httpx.AsyncClient",
                        lambda **kw: client(transport=httpx.MockTransport(reply), **kw))
    with pytest.raises(SystemExit, match="402"):
        await evaluate(args)
    assert paths == ["/health", "/api/verify", "/api/tasks"]
    saved = args.output.read_text(encoding="utf8")
    assert "provider-private" not in saved and json.loads(saved)["final_status"] == "error"
