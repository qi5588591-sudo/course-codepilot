"""Local request accounting. Never store model content or credentials here."""
import json
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

CN = timezone(timedelta(hours=8))
# https://api-docs.deepseek.com/zh-cn/quick_start/pricing/  checked 2026-12-29
CHECKED = "2026-12-29"
HOLIDAYS_2026 = ((101, 103), (215, 223), (404, 406), (501, 505),
                 (619, 621), (925, 927), (1001, 1007))


def peak(at):
    day = at.month * 100 + at.day
    holiday = at.year == 2026 and any(start <= day <= end for start, end in HOLIDAYS_2026)
    return at.weekday() < 5 and not holiday and (9 <= at.hour < 12 or 14 <= at.hour < 18)


class Rate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    input: float = Field(gt=0, le=100000)
    cached: float = Field(ge=0, le=100000)
    output: float = Field(gt=0, le=100000)


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    warn: float = Field(0, ge=0, le=100000)
    stop: float = Field(0, ge=0, le=100000)
    rates: Rate | None = None

    @model_validator(mode="after")
    def validate_limits(self):
        if self.stop and self.warn > self.stop:
            raise ValueError("提醒金额不能高于停止阈值")
        return self


class Acknowledge(BaseModel):
    through: int = Field(gt=0)


def usage_values(usage, rate):
    def count(k):
        n = usage.get(k)
        return n if type(n) is int and 0 <= n <= 10**9 else None
    prompt = count("prompt_tokens")
    output = count("completion_tokens")
    hit = count("prompt_cache_hit_tokens")
    total = count("total_tokens")
    if prompt is None or output is None:
        return prompt, output, total, None
    total = prompt + output
    if not rate or not total or (hit is not None and hit > prompt):
        return prompt, output, total, None
    # Without a cache breakdown estimate as uncached input.
    hit = hit or 0
    cost = ((prompt-hit)*Decimal(str(rate.input)) + hit*Decimal(str(rate.cached)) +
            output*Decimal(str(rate.output))) / 1_000_000
    return prompt, output, total, float(cost)


class Ledger:
    def __init__(self, store, settings):
        self.store = store
        self.model = settings.model
        self.host = urlsplit(settings.api_base).hostname or ""
        self.key = json.dumps([self.host, self.model])
        self.flash = self.host == "api.deepseek.com" and self.model in {
            "deepseek-flash", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp"}
        with store.connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS model_usage (
                id INTEGER PRIMARY KEY, day TEXT, thread TEXT, provider TEXT,
                input INTEGER, output INTEGER, total INTEGER, amount REAL,
                rate TEXT, started REAL, state TEXT NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS usage_day ON model_usage(day);
            CREATE INDEX IF NOT EXISTS usage_thread ON model_usage(thread);
            CREATE TABLE IF NOT EXISTS budget (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)

    def _policy(self, db):
        values = dict(db.execute("SELECT key,value FROM budget WHERE key IN ('limits',?)", (self.key,)))
        return Policy(**json.loads(values.get("limits","{}")), rates=json.loads(values.get(self.key,"null")))

    def _rate(self, at, policy):
        if policy.rates or not self.flash:
            return policy.rates
        return Rate(input=2, cached=0.04, output=8) if peak(at) else Rate(input=1, cached=0.02, output=4)

    def configure(self, policy):
        if policy.stop and not self.flash and not policy.rates:
            raise ValueError("启用停止阈值前请先填写模型费率")
        with self.store.connect() as db:
            db.executemany("INSERT OR REPLACE INTO budget VALUES (?,?)", [
                ("limits",policy.model_dump_json(exclude={"rates"})),
                (self.key,policy.rates.model_dump_json() if policy.rates else "null")])

    @staticmethod
    def _summary(db, where="", args=()):
        row = db.execute("""SELECT count(*), sum(input), sum(output), sum(total),
            round(sum(amount),12), sum(amount IS NULL),
            max(CASE WHEN amount IS NULL AND acknowledged=0 THEN id END)
            FROM model_usage """ + where, args).fetchone()
        return dict(zip(("calls","input","output","total","amount","missing","through"),row))

    @staticmethod
    def _blocked(today, policy, rate):
        if policy.stop:
            if not rate:
                return "未配置模型费率，已暂停新调用"
            if (today["amount"] or 0) >= policy.stop:
                return "已达到今日停止阈值，已暂停新调用"
            if today["through"]:
                return "有请求尚未结算或用量未知，已暂停新调用。请在用量面板核对账单"

    def report(self, thread=None):
        now = datetime.now(CN)
        with self.store.connect() as db:
            db.execute("BEGIN")
            policy = self._policy(db)
            rate = self._rate(now, policy)
            today = self._summary(db, "WHERE day=?", (now.date().isoformat(),))
            last = db.execute("SELECT input,output,total,amount,state FROM model_usage ORDER BY id DESC LIMIT 1").fetchone()
            return dict(day=now.date().isoformat(), model=self.model, provider=self.host,
                        policy=policy, effective=rate, preset=CHECKED if self.flash else None,
                        peak=peak(now), today=today, all=self._summary(db),
                        thread=self._summary(db,"WHERE thread=?", (thread,)) if thread else None,
                        last=dict(zip(("input","output","total","amount","state"),last)) if last else None,
                        warning=bool(policy.warn and (today["amount"] or 0) >= policy.warn),
                        blocked=self._blocked(today, policy, rate))

    def acknowledge(self, through):
        with self.store.connect() as db:
            db.execute("""UPDATE model_usage SET acknowledged=1 WHERE day=? AND id<=?
                       AND amount IS NULL AND (state!='pending' OR started<?)""",
                       (datetime.now(CN).date().isoformat(), through, time.time()-360))

    def begin(self, thread):
        now = datetime.now(CN)
        day = now.date().isoformat()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            policy = self._policy(db)
            rate = self._rate(now, policy)
            today = self._summary(db, "WHERE day=?", (day,))
            reason = self._blocked(today, policy, rate)
            if reason:
                raise BudgetBlocked(reason)
            row = db.execute("""INSERT INTO model_usage(day,thread,provider,rate,started,state)
                VALUES (?,?,?,?,?,'pending')""", (day,thread,self.key,rate.model_dump_json() if rate else None,time.time()))
            return row.lastrowid, rate

    def finish(self, ticket, usage, state):
        key, rate = ticket
        values = usage_values(usage, rate)
        with self.store.connect() as db:
            db.execute("UPDATE model_usage SET input=?,output=?,total=?,amount=?,state=? WHERE id=?",
                       (*values, state, key))


class BudgetBlocked(Exception):
    pass
