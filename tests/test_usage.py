"""Offline billing tests. The provider is a MockTransport or a fixed usage record."""
from datetime import datetime

import os
import httpx
import pytest

from backend.usage import CN, BudgetBlocked, Ledger, Policy, Rate, peak, usage_values
from backend.storage import Store

THREAD = "a"*32
PRICE = Rate(input=1, cached=0.02, output=4)


@pytest.mark.parametrize("month,day,hour,expected", [
    (12,29,8,False),(12,29,9,True),(12,29,12,False),(12,29,14,True),
    (12,29,18,False),(12,27,10,False),(10,1,10,False)])
def test_price_windows(month, day, hour, expected):
    assert peak(datetime(2026,month,day,hour,tzinfo=CN)) == expected


def test_price_cache_and_missing():
    assert usage_values(dict(prompt_tokens=100, completion_tokens=10,prompt_cache_hit_tokens=20),
                        PRICE) == (100,10,110,0.0001204)
    assert usage_values(dict(total_tokens=10),PRICE) == (None,None,10,None)
    assert usage_values(dict(prompt_tokens=10, completion_tokens=0),None)[3] is None
    assert usage_values(dict(prompt_tokens=1, completion_tokens=1, prompt_cache_hit_tokens=2),PRICE)[3] is None


def test_threshold_and_rate_snapshot(settings):
    settings.api_base="https://api.deepseek.com/v1"
    settings.model="deepseek-flash"
    ledger=Ledger(Store(settings.database),settings)
    assert ledger.report()["preset"]
    ledger.configure(Policy(rates=PRICE,warn=.001,stop=.002))
    t=ledger.begin(THREAD)
    with pytest.raises(BudgetBlocked):
        ledger.begin(None)
    ledger.configure(Policy(rates=Rate(input=2, cached=1,output=1),warn=.001,stop=.002))
    ledger.finish(t,dict(prompt_tokens=1000,completion_tokens=0),"complete")
    ledger.finish(ledger.begin(None),dict(prompt_tokens=500,completion_tokens=0),"complete")
    r=Ledger(Store(settings.database),settings).report(THREAD)
    assert r["thread"]["calls"]==1 and r["today"]["calls"]==2
    assert r["warning"] and r["blocked"] and r["all"]["amount"]==.002
    with pytest.raises(BudgetBlocked):
        ledger.begin(None)
    ledger.acknowledge(100)
    with pytest.raises(BudgetBlocked):
        ledger.begin(None)


def test_missing_usage_requires_explicit_confirmation(client):
    service=client.app.state.service
    ledger=service.ledger
    assert client.post("/api/usage/policy",json={"stop":1}).status_code==400
    assert client.post("/api/usage/policy",json={"warn":3,"stop":1}).status_code==422
    assert client.post("/api/usage/policy",json={"stop":1,"rates":PRICE.model_dump()}).is_success
    t=ledger.begin(THREAD)
    ledger.acknowledge(t[0])
    ledger.finish(t,{},"interrupted")
    with pytest.raises(BudgetBlocked):
        ledger.begin(THREAD)
    assert client.get("/api/usage").json()["today"]["missing"]==1
    assert client.post("/api/usage/acknowledge",json={"through":t[0]}).is_success
    assert not client.get("/api/usage").json()["blocked"]
    ledger.finish(ledger.begin(THREAD),{"total_tokens":21},"complete")
    ledger.acknowledge(t[0])
    assert client.get("/api/usage").json()["blocked"]
    assert client.post("/api/intent",json={"text":"解释一下"}).is_success
    assert client.post("/api/verify",json={"code":"def nope(:","tests":"def test_a(): pass"}).json()["status"]=="syntax_error"
    assert ledger.report()["today"]["calls"]==2


@pytest.mark.parametrize("stream", [True,False])
def test_count_http_once_before_json_validation(settings, monkeypatch, stream):
    from backend.main import create_app
    from fastapi.testclient import TestClient
    calls=[]
    settings.api_base="https://mock.invalid/v1"
    settings.api_key="fixture-only"
    settings.model="test"
    def respond(request):
        calls.append(1)
        return httpx.Response(200,json={"choices":[{"message":{"content":"not valid json"}}],
            "usage":{"prompt_tokens":1000,"completion_tokens":0}})
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,"AsyncClient",lambda **kw:original(transport=httpx.MockTransport(respond),**kw))
    with TestClient(create_app(settings)) as client:
        client.post("/api/usage/policy",json={"stop":.001,"rates":PRICE.model_dump()})
        for _ in range(2):
            client.post("/api/tasks"+("/stream" if stream else ""),json={
                "task":"generate","thread_id":THREAD,"requirement":"never store this in the ledger"})
        report=client.get("/api/usage?thread="+THREAD).json()
        assert report["thread"]["calls"]==1 and report["last"]["amount"]==.001
        assert len(calls)==1 and report["blocked"]
        assert "never store" not in str(report) and "fixture-only" not in str(report)


def test_other_host_never_uses_flash_pricing(settings):
    settings.api_base="https://example.invalid/api"
    settings.model="deepseek-flash"
    assert Ledger(Store(settings.database),settings).report()["effective"] is None

@pytest.mark.skipif(os.environ.get("CODEPILOT_DOCKER_TESTS")!="1",reason="Docker opt-in")
def test_environment_probe_in_real_docker(client):
    result = client.get("/api/environment")
    assert result.is_success and result.json()["ready"], result.text


def test_stream_receipt_and_free_draft(settings,monkeypatch):
    from backend.main import create_app
    from fastapi.testclient import TestClient
    settings.api_base="https://mock.invalid"
    settings.api_key="fixture"
    settings.model="test"
    def respond(request):
        import json
        frames = [{"choices":[{"delta":{"content":json.dumps({"code":"a=2"})},"finish_reason":"stop"}]},
                  {"usage":{"prompt_tokens":10,"completion_tokens":5,"prompt_tokens_details":{"cached_tokens":5}}}]
        return httpx.Response(200,headers={"content-type":"text/event-stream"},
            text="".join("data: "+json.dumps(e)+"\n\n" for e in frames)+"data: [DONE]\n\n")
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,"AsyncClient",lambda **kw:original(transport=httpx.MockTransport(respond),**kw))
    with TestClient(create_app(settings)) as client:
        client.post("/api/usage/policy",json={"rates":PRICE.model_dump()})
        r=client.post("/api/workflows",json={"request":{"task":"generate","thread_id":THREAD,"requirement":"demo"},
            "draft":{"goal":"demo","actions":["generate"]}})
        assert client.get("/api/usage").json()["all"]["calls"]==0
        client.post("/api/workflows/"+r.json()["id"],json={"revision":0,"action":"step"})
        report=client.get("/api/usage?thread="+THREAD).json()
        assert report["thread"]["calls"]==1 and report["last"]["amount"]==.0000251
        assert report["last"]["state"]=="complete"


def test_offline_usage_controls_require_token(settings):
    from backend.main import create_app
    from fastapi.testclient import TestClient
    settings.backend_token="fixture-token"
    with TestClient(create_app(settings)) as client:
        for route in ["/api/usage","/api/environment"]:
            assert client.get(route).status_code==401
        for route in ["/api/usage/policy","/api/usage/acknowledge"]:
            assert client.post(route,json={"through":1} if "acknowledge" in route else {}).status_code==401
