import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from backend.intent import IntentRequest, classify
from backend.prompts import build_messages
from backend.schemas import TaskRequest


@pytest.mark.parametrize("text,expected", [
    ("用 Rust 实现二分查找", "rust"), ("把选中函数改成 Go，保持接口不变", "go"),
    ("用 TypeScript 写一个排序函数", "typescript"), ("用 C 写一个函数", "c"),
    ("用 C# 重写", "csharp"), ("转成 Kotlin", "kotlin"), ("用 SQL 写一个查询", "sql"),
    ("用 MATLAB 实现", "matlab"), ("用 ZiggyLang 实现", "ziggylang"),
    ("Rewrite in C++", "cpp"), ("how to optimize", "python"), ("用 API 实现", "python"),
])
def test_targets(text, expected):
    assert classify(IntentRequest(text=text))["language"] == expected
    assert classify(IntentRequest(text=text, auto_language=False, language="lua"))["language"] == "lua"


def test_cross_language_prompt():
    task = TaskRequest(task="generate", code="x = 2", source_language="Python", language="TS")
    data = json.loads(build_messages(task)[1]["content"])
    assert (data["source_language"], data["language"]) == ("python", "typescript")


@pytest.mark.parametrize("invalid", ["", "x\nrun", "bad/path", "a" * 65, 55])
def test_bad_language(invalid):
    with pytest.raises(ValidationError):
        TaskRequest(task="explain", code="x", language=invalid)


def frame(text="", reason=None):
    event = {"choices": [{"delta": {"content": text, "reasoning_content": "hidden"}, "finish_reason": reason}]}
    return ("data: " + json.dumps(event, ensure_ascii=False) + "\r\n\r\n").encode()


def fixture_provider(client, monkeypatch, reply):
    settings = client.app.state.service.llm.settings
    settings.api_base, settings.api_key, settings.model = "https://example.invalid", "fixture", "mock"
    calls = []
    original = httpx.AsyncClient

    def transport(request):
        calls.append(json.loads(request.content))
        return reply()

    monkeypatch.setattr("backend.llm.httpx.AsyncClient", lambda **kw:
                        original(transport=httpx.MockTransport(transport), **kw))
    return calls


def events(client):
    r = client.post("/api/tasks/stream", json={"task": "generate", "language": "rust",
                                               "requirement": "hello", "thread_id": "a" * 32})
    assert "ndjson" in r.headers["content-type"]
    return [json.loads(line) for line in r.iter_lines()]


def test_stream_only_valid_result_stored(client, monkeypatch):
    raw = (b": keep-alive\n\n" + frame('{"code":"fn 界') + frame('() {}\\n"}', "stop") +
           b'data: {"choices":[],"usage":{"total_tokens":9}}\n\ndata: [DONE]\n\n')
    calls = fixture_provider(client, monkeypatch, lambda: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=raw))
    rows = events(client)
    assert len(calls) == 1 and calls[0]["stream"]
    assert rows[0] == {"type": "preview", "preview": {"code": "fn 界"}}
    assert "hidden" not in str(rows)
    assert rows[-1]["result"]["code"] == "fn 界() {}\n"
    assert rows[-1]["result"]["usage"] == {"total_tokens": 9}
    assert len(client.get("/api/history").json()) == 1


@pytest.mark.parametrize("raw", [
    frame('{"code":"partial"}'), frame('{"code":"partial"}', "length"),
    frame("bad", "stop"), frame("{}", "stop"), b'data: {"error":"private"}\n',
])
def test_interrupted_stream_never_committed(client, monkeypatch, raw):
    calls = fixture_provider(client, monkeypatch, lambda: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=raw))
    rows = events(client)
    assert len(calls) == 1 and rows[-1]["type"] == "error"
    assert "private" not in str(rows)
    assert client.get("/api/history").json() == []


def test_non_streaming_provider_one_request(client, monkeypatch):
    calls = fixture_provider(client, monkeypatch, lambda: httpx.Response(200, json={
        "choices": [{"message": {"content": '{"code":"fn main(){}"}'}}]}))
    assert events(client)[0]["type"] == "result"
    assert len(calls) == 1


async def test_preview_precedes_finish_and_cancel_closes_upstream(client, monkeypatch):
    closed = asyncio.Event()

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield frame('{"explanation":"先显示')
            await asyncio.sleep(30)

        async def aclose(self):
            closed.set()

    fixture_provider(client, monkeypatch, lambda: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=Slow()))
    result = client.app.state.service.stream(TaskRequest(task="explain", code="x"))
    assert (await asyncio.wait_for(anext(result), 2))["preview"]["explanation"] == "先显示"
    pending = asyncio.create_task(anext(result))
    await asyncio.sleep(0.01)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert closed.is_set()
    assert not client.app.state.service.store.list()
