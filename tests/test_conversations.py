"""Only fixture model responses. Intent classification runs without a provider."""
import json
import sqlite3

import pytest

from backend.prompts import build_messages
from backend.schemas import ModelOutput
from backend.storage import Store


@pytest.mark.parametrize("text,task,language", [
    ("给刚才的改进版写测试", "tests", "python"),
    ("给修复后的代码写单元测试", "tests", "python"),
    ("帮我修一下这个函数", "fix", "python"),
    ("为这个函数生成单元测试", "tests", "python"),
    ("检查是否漏掉了边界情况", "review", "python"),
    ("这段代码的时间复杂度是多少？", "explain", "python"),
    ("解释为什么会报错", "explain", "python"),
    ("修复测试失败的问题", "fix", "python"),
    ("改成 Java 实现", "generate", "java"),
    ("用 JavaScript 实现二分查找", "generate", "javascript"),
    ("write a function in C++", "generate", "cpp"),
    ("帮我生成 API 文档", "docs", "python"),
    ("推荐几个相关函数", "suggest", "python"),
    ("变量名还有什么选择", "naming", "python"),
])
def test_intent(client, text, task, language):
    result = client.post("/api/intent", json={"text": text})
    assert result.json() == {"task": task, "language": language}
    assert not client.get("/api/history").json()


def test_override(client):
    body = {"text": "再简洁一点", "previous": "review"}
    assert client.post("/api/intent", json=body).json()["task"] == "review"
    body.update(text="用 Java 实现", language="cpp", auto_language=False, has_error=True)
    assert client.post("/api/intent", json=body).json() == {"task": "fix", "language": "cpp"}


def test_grouped_history_and_bounded_followups(client, monkeypatch):
    payloads = []

    async def fake(req):
        payloads.append(json.loads(build_messages(req)[1]["content"]))
        return ModelOutput(explanation="fixture answer " + req.requirement), {}

    monkeypatch.setattr(client.app.state.service.llm, "generate", fake)
    a, b = "a" * 32, "b" * 32
    for thread, question in [(b, "unrelated")] + [(a, str(i)) for i in range(6)]:
        body = {"thread_id": thread, "requirement": question, "task": "explain",
                "error_log": "never replay raw logs", "code": "original input"}
        assert client.post("/api/tasks", json=body).status_code == 200
    assert "recent_turns" not in payloads[1]
    recent = payloads[-1]["recent_turns"]
    assert [r["request"] for r in recent] == list("1234")
    assert "fixture answer 4" in recent[-1]["answer"]
    assert "never replay" not in str(recent) and "original input" not in str(recent)
    assert len(client.get("/api/history").json()) == 7
    assert [r["thread_id"] for r in client.get("/api/history?grouped=true").json()] == [a, b]
    assert [t["requirement"] for t in client.get("/api/conversations/" + a).json()] == list("012345")
    assert client.get("/api/conversations/unknown").status_code == 404
    assert client.post("/api/tasks", json={**body, "thread_id": "invalid"}).status_code == 422


def test_legacy_history_survives_upgrade(tmp_path):
    path = str(tmp_path / "old.sqlite3")
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, created_at TEXT, kind TEXT, "
                   "language TEXT, requirement TEXT, result TEXT NOT NULL)")
        db.execute("""INSERT INTO tasks VALUES ('old','2025','explain','python','why','{"ok":1}')""")
    store = Store(path)
    store.save("new", "review", "python", "review", {}, "a" * 32)
    assert [r["id"] for r in Store(path).list(grouped=True)] == ["new", "old"]
    assert store.get("old") == {"ok": 1}
