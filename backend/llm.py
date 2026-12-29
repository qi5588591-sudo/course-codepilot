import json
import time
from collections.abc import AsyncIterator

import httpx
from pydantic import ValidationError
from pydantic_core import from_json

from .config import Settings
from .usage import BudgetBlocked
from .prompts import build_messages
from .schemas import ModelOutput, TaskRequest


class ModelError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def parse_output(content: str) -> ModelOutput:
    content = content.strip()
    if content.startswith("```") and content.endswith("```"):
        content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    try:
        return ModelOutput.model_validate(json.loads(content))
    except (ValueError, ValidationError) as exc:
        raise ModelError("模型返回格式无效，请重试或更换支持 JSON 输出的模型") from exc


class LLMClient:
    def __init__(self, settings: Settings, ledger=None):
        self.ledger = ledger
        self.settings = settings

    def payload(self, req: TaskRequest) -> dict:
        s = self.settings
        messages = build_messages(req)
        body = {"model": s.model, "messages": messages, "temperature": 0.2}
        if s.max_tokens is not None:
            body["max_tokens"] = s.max_tokens
        if httpx.URL(s.api_base).host == "api.deepseek.com":
            body["thinking"] = {"type": "disabled"}
            body["response_format"] = {"type": "json_object"}
            example = {"code": "", "explanation": "", "documentation": "", "issues": [], "suggestions": []}
            if req._project:
                example.update(changes=[], citations=[])
            messages[0]["content"] += "\njson 结构示例：" + json.dumps(example, separators=(",", ":")) + "。按任务填入实际内容。"
        return body

    @staticmethod
    def check_status(response: httpx.Response):
        if response.status_code == 429:
            raise ModelError("模型额度不足或请求过于频繁，请检查账户额度", 429)
        if response.status_code == 402:
            raise ModelError("模型账户余额不足，请检查服务商账户余额", 402)
        if response.status_code in (401, 403):
            raise ModelError("模型服务认证失败，请检查 API 密钥", 502)
        if response.is_error:
            raise ModelError(f"模型服务返回 HTTP {response.status_code}", 502)

    @staticmethod
    def validated(req: TaskRequest, content: str) -> ModelOutput:
        output = parse_output(content)
        required = {"generate": output.code, "complete": output.code, "tests": output.code,
                    "fix": output.code, "docs": output.documentation, "explain": output.explanation}
        if req.task.value in required and not required[req.task.value].strip():
            raise ModelError("模型返回内容为空，请重试", 502)
        if req.task.value in ("naming", "suggest") and not any(item.strip() for item in output.suggestions):
            raise ModelError("模型没有返回有效建议，请重试")
        if req.task.value == "review" and not (output.issues or output.code.strip() or output.explanation.strip()):
            raise ModelError("模型没有返回审查结果，请重试")
        return output

    async def generate(self, req: TaskRequest) -> tuple[ModelOutput, dict[str, int]]:
        async for event in self.events(req, stream=False):
            if event["type"] == "final":
                return event["output"], event["usage"]
        raise ModelError("未收到模型结果")

    async def events(self, req: TaskRequest, *, stream: bool) -> AsyncIterator[dict]:
        """One upstream call per task. Never automatically repeat a paid request."""
        s = self.settings
        if not s.api_key or not s.model or s.api_base == "https://your-provider.example/v1":
            raise ModelError("请在 .env 配置 CODEPILOT_API_BASE、CODEPILOT_API_KEY 和 CODEPILOT_MODEL", 503)
        payload = self.payload(req)
        if stream:
            payload["stream"] = True
        usage = {}
        try:
            ticket = self.ledger.begin(req.thread_id) if self.ledger else None
        except BudgetBlocked as exc:
            raise ModelError(str(exc), 409) from exc
        try:
            async for event in self._request(req, payload, usage):
                if ticket and event["type"] == "final":
                    self.ledger.finish(ticket, usage, "complete")
                    ticket = None
                yield event
        finally:
            if ticket:
                self.ledger.finish(ticket, usage, "interrupted")

    async def _request(self, req, payload, usage):
        s = self.settings
        try:
            async with httpx.AsyncClient(timeout=s.model_timeout) as client:
                async with client.stream(
                    "POST", s.api_base.rstrip("/") + "/chat/completions",
                    headers={"Authorization": f"Bearer {s.api_key}"}, json=payload,
                ) as response:
                    self.check_status(response)
                    if "text/event-stream" in response.headers.get("content-type", ""):
                        async for event in self._sse(req, response, usage):
                            yield event
                    else:
                        # Providers may return a single JSON response even with stream=true.
                        await response.aread()
                        body = response.json()
                        usage.update(usage_of(body))
                        choice = body["choices"][0]
                        check_finish(choice.get("finish_reason"))
                        output = self.validated(req, choice["message"]["content"])
                        yield {"type": "final", "output": output, "usage": usage}
        except httpx.TimeoutException as exc:
            raise ModelError("模型请求超时，请稍后重试", 504) from exc
        except httpx.RequestError as exc:
            raise ModelError("模型连接中断，请检查服务地址与网络", 502) from exc
        except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
            raise ModelError("模型服务响应结构无效", 502) from exc

    async def _sse(self, req: TaskRequest, response: httpx.Response, usage=None) -> AsyncIterator[dict]:
        usage = {} if usage is None else usage
        content, finished, last = "", False, 0.0
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "[DONE]":
                finished = True
                break
            if not raw:
                continue
            message = json.loads(raw)
            if "error" in message:
                raise ModelError("模型服务中断了输出")
            usage.update(usage_of(message))
            if not message.get("choices"):
                continue
            choice = message["choices"][0]
            reason = choice.get("finish_reason")
            check_finish(reason)
            finished |= reason == "stop"
            delta = choice.get("delta", {}).get("content")
            if not delta:
                continue
            content += delta
            if len(content) > 500_000:
                raise ModelError("模型返回内容过长，请缩小处理范围")
            now = time.monotonic()
            if now - last >= 0.08:
                preview = partial_result(content)
                if preview:
                    last = now
                    yield {"type": "preview", "preview": preview}
        if not finished:
            raise ModelError("输出提前中断，本次结果未保存")
        yield {"type": "final", "output": self.validated(req, content), "usage": usage}


def check_finish(reason):
    if reason == "length":
        raise ModelError("模型输出达到长度上限，请缩短任务或调整 CODEPILOT_MAX_TOKENS")
    if reason not in (None, "stop"):
        raise ModelError("模型未正常结束输出，未保存本次结果")


def usage_of(body: dict) -> dict[str, int]:
    raw = body.get("usage") or {}
    fields = {k: v for k, v in raw.items() if type(v) is int}
    hit = (raw.get("prompt_tokens_details") or {}).get("cached_tokens")
    if type(hit) is int:
        fields.setdefault("prompt_cache_hit_tokens", hit)
    return fields


def partial_result(content: str) -> dict:
    """Show only human-readable fields, never the JSON envelope or internal reasoning."""
    try:
        body = from_json(content.strip().removeprefix("```json").removeprefix("```").lstrip(),
                         allow_partial="trailing-strings")
    except ValueError:
        return {}
    if not isinstance(body, dict):
        return {}
    preview = {k: body[k] for k in ("code", "explanation", "documentation")
               if isinstance(body.get(k), str) and body[k]}
    parts = []
    for key in ("issues", "suggestions"):
        if not isinstance(body.get(key), list):
            continue
        for item in body[key]:
            value = item.get("message") if isinstance(item, dict) else item
            if isinstance(value, str) and value:
                parts.append(value)
    if parts:
        preview["notes"] = "\n".join(parts)
    return preview
