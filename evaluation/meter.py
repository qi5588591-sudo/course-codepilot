"""Guarded DeepSeek transport. Defaults belong to the closed 0.5.1 B experiment."""
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone

import httpx

from backend.llm import LLMClient, ModelError, check_finish, usage_of
from backend.schemas import ModelOutput
from evaluation.protocol import CASES, basic, sha

MODEL = "deepseek-flash"
BASE = "https://api.deepseek.com"
BJ = timezone(timedelta(hours=8))
START = datetime(2026, 12, 28, 18, 0, 1, tzinfo=BJ)
END = datetime(2026, 12, 29, tzinfo=BJ)
# Integer millionths of a yuan. Reserve another 0.10 yuan outside this allowance.
LIMIT = 1_900_000
MAX_CALLS = 229
SLOTS = {key: 1 for key in basic()}
for _case in CASES:
    SLOTS[_case["id"] + "-A"] = 1
    SLOTS[_case["id"] + "-B"] = 3
SLOTS.update({f"P{i:02}-{arm}": 1 for i in range(1, 7) for arm in "ABC"})
SLOTS.update(W01=6, W02=5, W03=5)


class StopRun(RuntimeError):
    """A stop condition must not be converted into a model error by the workflow."""


def window():
    now = datetime.now(BJ)
    if not START <= now < END:
        raise StopRun("超出本次授权时段，未发送请求")
    return now.isoformat()


def price(usage):
    """Actual off-peak estimate in 1/100 microyuan and conservative microyuan debit."""
    prompt, output = usage.get("prompt_tokens"), usage.get("completion_tokens")
    hit = usage.get("prompt_cache_hit_tokens", 0)
    if (not all(type(n) is int for n in (prompt, output, hit)) or prompt <= 0
            or not 0 <= hit <= prompt or output < 0):
        raise StopRun("用量缺失或异常，保持全额预留")
    gross = prompt + 4 * output
    return gross * 100 - hit * 98, gross


class Ledger:
    """A durable reservation precedes every send, including interrupted calls."""
    def __init__(self, path, *, slots=None, limit=LIMIT, clock=None):
        self.path = path
        self.slots = SLOTS if slots is None else slots
        self.limit = limit
        self.clock = clock or window
        with closing(sqlite3.connect(path)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS calls (
                id TEXT PRIMARY KEY, slot TEXT, digest TEXT, state TEXT, charged INTEGER,
                reserved INTEGER, started TEXT, record TEXT)""")

    def reserve(self, slot, seq, digest, maximum):
        if not 1 <= seq <= self.slots.get(slot, 0) or maximum <= 0:
            raise StopRun("请求超出约定范围")
        key = f"{slot}.{seq}"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT digest,state,record FROM calls WHERE id=?", (key,)).fetchone()
            if existing:
                if existing[0] != digest or existing[1] != "done":
                    raise StopRun("已有不确定请求或请求内容变化，不自动重试 " + key)
                return key, json.loads(existing[2])
            n, spent, pending = db.execute(
                "SELECT COUNT(*),COALESCE(SUM(charged),0),SUM(state!='done') FROM calls").fetchone()
            if pending or n >= sum(self.slots.values()) or spent + maximum > self.limit:
                raise StopRun("存在未结请求、达到次数或预算上限，停止发送")
            db.execute("INSERT INTO calls VALUES(?,?,?,'pending',?,?,?,NULL)",
                       (key, slot, digest, maximum, maximum, self.clock()))
        return key, None

    def hold(self, key, reason):
        # Keep the full reservation. Never persist transport objects, exception bodies or headers.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE calls SET record=? WHERE id=? AND state='pending'",
                       (json.dumps({"incident": reason}, ensure_ascii=False), key))

    def finish(self, key, record):
        estimate, debit = price(record["usage"])
        record["estimated_cny"] = estimate / 100_000_000
        with closing(sqlite3.connect(self.path)) as db, db:
            cur = db.execute("""UPDATE calls SET state='done',charged=?,record=? WHERE id=?
                                AND state='pending' AND reserved>=?""",
                             (debit, json.dumps(record, ensure_ascii=False), key, debit))
            if cur.rowcount != 1:
                raise StopRun("计量超过预留或重复结算，立即停机")

    def rows(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = [dict(row) for row in db.execute("SELECT * FROM calls ORDER BY rowid")]
        for item in rows:
            item.update(json.loads(item.pop("record") or "{}"))
        return rows


class Metered(LLMClient):
    """Keep the product prompts, status and schema checks. Record usage even on bad model JSON."""
    def __init__(self, settings, ledger):
        super().__init__(settings)
        self.ledger = ledger
        self.slot = ""
        self.seq = 0

    def begin(self, slot):
        if slot not in self.ledger.slots:
            raise StopRun("未授权的请求")
        self.slot, self.seq = slot, 0
        self.settings.max_tokens = 3072 if slot.startswith(("P", "W")) else 1536

    async def events(self, req, *, stream):
        self.ledger.clock()
        s = self.settings
        if s.model != MODEL or s.api_base != BASE or not s.api_key or stream or not self.slot:
            raise StopRun("模型、地址或配置不符合本次验收约定")
        self.seq += 1
        payload = self.payload(req)
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        # One token per UTF-8 byte plus envelope allowance, hard output limit.
        maximum = len(encoded.encode()) + 1024 + 4 * s.max_tokens
        key, record = self.ledger.reserve(self.slot, self.seq, sha(encoded), maximum)
        if record is None:
            start = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=s.model_timeout, follow_redirects=False) as client:
                    self.ledger.clock()
                    response = await client.post(BASE + "/chat/completions", json=payload,
                                                 headers={"Authorization": "Bearer " + s.api_key})
                    self.check_status(response)
                    body = response.json()
                    choice = body["choices"][0]
                    usage = usage_of(body)
            except (httpx.HTTPError, KeyError, TypeError, IndexError, ValueError, ModelError, AttributeError) as exc:
                reason = str(exc) if isinstance(exc, ModelError) else type(exc).__name__
                self.ledger.hold(key, reason)
                raise StopRun(f"{key} 请求异常，保留预留并停止。{reason}") from None
            record = dict(usage=usage, request=payload, duration_ms=round((time.perf_counter()-start)*1000),
                          action="planning" if req._planning else req.task.value, language=req.language,
                          model=body.get("model"), finish=choice.get("finish_reason"))
            try:
                check_finish(record["finish"])
                result = self.validated(req, choice["message"]["content"])
                record["output"] = result.model_dump(mode="json")
            except ModelError as exc:
                record["error"] = str(exc)
                record["invalid_output"] = (choice.get("message") or {}).get("content")
            except (KeyError, TypeError, AttributeError):
                record["error"] = "模型没有返回文本"
            try:
                self.ledger.finish(key, record)
            except StopRun as exc:
                self.ledger.hold(key, str(exc))
                raise
        if record.get("error"):
            raise ModelError(record["error"])
        yield {"type": "final", "output": ModelOutput.model_validate(record["output"]), "usage": record["usage"]}
