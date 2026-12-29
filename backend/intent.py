"""Resolve sidebar requests locally. Explicit quick actions bypass this endpoint."""
import re

from pydantic import BaseModel, Field

from .languages import Language, detect_target
from .schemas import TaskType
from .planner import analyze, route


class IntentRequest(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    language: Language = "python"
    auto_language: bool = True
    previous: TaskType | None = None
    has_code: bool = False
    has_error: bool = False


# Action-specific phrases take priority over generic verbs like 写 or 生成.
RULES = (
    ("tests", r"单元测试|测试用例|边界测试|写.{0,6}测试|生成.{0,6}测试|补.{0,4}测试|^测试|pytest|\b(?:unit\s*)?tests?\b"),
    ("docs", r"文档|使用说明|接口说明|docstring|javadoc|\bdocs?\b|documentation"),
    ("naming", r"重命名|起名|改名|命名|变量名|函数名|rename|naming"),
    ("suggest", r"(?:推荐|建议|需要|缺少|还[能可]).{0,14}(?:函数|方法|接口)|(?:函数|方法|接口).{0,5}(?:建议|推荐)|suggest.*function"),
    ("fix", r"修复|修正|修好|修一下|改正|纠错|排错|调试|报错|异常原因|诊断|改掉|解决.{0,6}(?:错误|问题)|\b(?:fix|debug|traceback)\b"),
    ("review", r"(?:补上|加上|增加|添加|加|补充)(?:类型注解|类型标注|注释)|(?:有什么|有没有|是否有|找出|查找|看看|有无).{0,6}(?:bug|缺陷|错误|问题)|优化|改进|重构|审查|检查|评审|提速|性能问题|哪里错|找.{0,6}(?:问题|错误|漏洞)|有没有.{0,4}问题|\b(?:review|optimi[sz]e|refactor)\b"),
    ("explain", r"解释|分析|讲解|说明|读懂|看懂|什么意思|做什么|为什么|怎么回事|复杂度|逐行|举.{0,3}例|原理|区别|explain|\bwhy\b"),
    ("generate", r"实现|生成|编写|写一|写个|改写|改成|改为|重写|转换|翻译成|补全|添加|增加|加上|写出|\b(?:write|generate|implement|convert)\b"),
)


def classify(req: IntentRequest) -> dict:
    text = req.text.strip().lower()
    target = detect_target(text) if req.auto_language else None
    language = target or req.language
    if req.has_error:
        return route(text, "fix", language, req.has_code)
    if re.search(r"修复|修好|修正|修一下|\bfix\b", text) and not re.search(
            r"(?:修复|修好|修正)后.{0,12}(?:测试|文档|解释)", text):
        task = "fix"
    elif re.search(r"^(?:为什么|解释|请解释|how|why|explain)", text):
        task = "explain"
    else:
        task = next((kind for kind, pattern in RULES if re.search(pattern, text)), None)
    if re.search(r"(?:只|仅|只需)分析", text):
        task = "explain"
    unclear = not task and not target and not req.previous
    if not task:
        if target and language != req.language:
            task = "generate"
        elif req.previous and req.previous != TaskType.complete:
            task = req.previous.value
        else:
            task = "explain" if req.has_code and text.endswith(("?", "？")) else "generate"
    result = route(text, task, language, req.has_code)
    if ("plan" in result and not result["plan"]) or (unclear and not result.get("plan")):
        # A tentative action is editable in the free draft, even when auto-run is enabled.
        steps, denied = analyze(text)
        tentative = next((kind for kind in [*steps, "explain" if req.has_code else "generate", "explain", "review"]
                          if kind not in denied), "explain")
        result.update(task=tentative, plan=[tentative], clarification="任务不明确，请核对或调整步骤后执行")
    return result
