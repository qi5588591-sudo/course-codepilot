"""Local, non-billable intent routing and validation of all proposed plans."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Action = Literal["generate", "review", "fix", "explain", "tests", "verify", "repair", "docs", "naming", "suggest"]
ACTIONS = Action.__args__
IMPLEMENTATION = {"generate", "review", "fix"}
LOCAL = {"verify", "repair"}
LABELS = dict(zip(ACTIONS, ("生成或转换代码", "审查与优化", "诊断与修复", "解释代码",
                             "生成单元测试", "执行验证", "按测试反馈修复", "生成 API 文档", "命名建议", "函数建议")))

# Find actions by their position. Never treat "生成文档" as two independent actions.
_PHRASES = {
    "docs": r"(?:生成|写|补充)?\s*(?:api\s*)?文档|使用说明|docstring|javadoc|\b(?:docs?|documentation)\b",
    "naming": r"命名|改名|起名|重命名|\brename\b",
    "suggest": r"(?:推荐|建议).{0,6}(?:函数|方法)|函数建议|suggest functions",
    "verify": r"运行(?:单元)?测试|执行(?:单元)?测试|(?<=测试并)运行|(?<=测试并)执行|跑(?:一下|一遍|完)?(?:单元)?测试|验证(?:通过)?|跑通|(?<!修复)测试通过|(?<!修复)测试失败|\b(?:verify|run tests?)\b",
    "tests": r"(?:写|生成|编写|补充|补|加)(?:一些|一组|一个|一份|个|几个|对应的|相应的)?(?:单元)?测试|测试用例|单元测试|(?<=[并再和及、])测试(?!失败|通过)|pytest|\b(?:unit )?tests?\b",
    "fix": r"(?:自动)?修复|修正|修好|修一下|纠错|改错|解决报错|\b(?:fix|debug|repair)\b",
    "review": r"(?:补上|加上|增加|添加|加|补充)(?:类型注解|类型标注|注释)|审查|审阅|优化|重构|检查|评审|改进(?!版|后)|\b(?:review|optimi[sz]e|refactor)\b",
    "explain": r"(?:只|仅|只需)分析|解释|讲解|说明原因|分析原因|解读|\bexplain\b",
    "generate": r"实现(?!的|中)|生成(?:一个|一段)?(?:代码|函数|程序)|写(?:一个|个|一段)|编写(?:代码|程序)|改写|转为|转成|转换|翻译成|改成|改为|重写|\b(?:implement|convert|translate)\b",
}
_EVENTS = re.compile("|".join(f"(?P<{k}>{p})" for k, p in _PHRASES.items()), re.I)
_NEG = re.compile(r"(?:不要|不必|禁止|不用|无需|别再|不|别|不想|不能|不需要|do not|don't|without|never)\s*(?:再|去|自动|进行|帮我|生成|做|写|执行|修改)?\s*$", re.I)


# A conversion may be the subject of another action ("解释单位转换").
# Only make it a separate step when the request uses it as a verb.
_CONVERT_COMMAND = re.compile(
    r"(?:^|[，。；、,;：:\n]|再|先|然后|接着|最后|并|同时|请|帮我|需要|直接|自动|不要|别|禁止|无需|不用|不必)\s*$"
)
_CONVERT_TARGET = re.compile(r"\s*(?:为|成|至|到|一下|这段|该段|以下|下面的)")


def analyze(text: str) -> tuple[list[str], set[str]]:
    text = text.lower()
    steps, denied = [], set()
    for match in _EVENTS.finditer(text):
        kind = match.lastgroup
        prefix = text[max(0, match.start()-18):match.start()]
        if (match[0] == "转换" and not _CONVERT_TARGET.match(text, match.end())
                and not _CONVERT_COMMAND.search(prefix) and not _NEG.search(prefix)):
            continue
        if _NEG.search(prefix):
            denied.add(kind)
            if kind == "fix":
                denied.add("repair")
            continue
        if kind == "fix":
            if "verify" in steps or re.search(r"(失败|没通过|未通过|不通过).{0,7}$", prefix):
                kind = "repair"
                if "verify" not in steps:
                    steps.append("verify")
            elif "review" in steps and re.search(r"如果|若|有问题|发现问题", prefix):
                continue  # review already returns an improved candidate when needed
        if kind not in steps:
            steps.append(kind)
    if re.search(r"(?:不要|别|无需|不必|禁止|不允许|不用)(?:直接|自动)?(?:改动|修改|改写|动|更改|改)(?:代码|原文件|源码)?", text):
        denied.update(("fix", "repair", "generate"))
    if re.search(r"(?:不要|不用|别|无需|禁止)(?:进行|做)?测试", text):
        denied.update(("tests", "verify", "repair"))
    if re.search(r"(?:只|仅|只需要|仅需|只要)(?:帮我)?(?:解释|讲解|分析|说明原因)", text):
        denied.update(set(ACTIONS) - {"explain"})
    if "verify" in denied:
        denied.add("repair")
    steps = [kind for kind in steps if kind not in denied]
    return steps, denied


def route(text: str, fallback: str, language: str, has_code: bool) -> dict:
    steps, denied = analyze(text)
    # Preserve single-turn follow-ups referring to artifacts, e.g. “给修复后的代码写测试”.
    if fallback in ("tests", "docs") and re.search(
            r"(?:给|为|用|针对|基于|对).{0,9}(?:修复|优化|改进|生成|重构)(?:后|过|版|的)", text):
        steps = [k for k in steps if k not in IMPLEMENTATION]
    if fallback == "explain" and re.match(r"^\s*(为何|为什么|解释为什么|请解释为什么|why )", text, re.I):
        steps = ["explain"]
    if not steps and (fallback in denied or denied):
        steps = ["explain"] if "explain" not in denied else []
    conditional = steps == ["review"] and fallback == "fix" and re.search(r"如果|若|有问题|发现问题", text)
    single = steps[0] if steps and (denied or conditional) else fallback
    result = {"task": single, "language": language}
    if len(steps) > 1 or set(steps) & LOCAL or not steps and denied or single in denied:
        result["plan"] = steps
    return result


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str = Field(min_length=1, max_length=8000)
    actions: list[Action] = Field(min_length=1, max_length=8)
    tests: str = Field(default="", max_length=60000)
    max_repairs: int = Field(default=2, ge=0, le=2)
    budget: int = Field(default=8, ge=1, le=8)


def estimate_calls(draft: Draft, language: str, spent: int = 0) -> tuple[int, int]:
    minimum = spent + sum(k not in LOCAL for k in draft.actions)
    extra = draft.max_repairs if language == "python" and "repair" in draft.actions else 0
    return minimum, minimum + extra


def validate(draft: Draft, language: str, has_code: bool, spent: int = 0, *, acceptance: bool = False) -> tuple[int, int]:
    if not draft.goal.strip():
        raise ValueError("请填写具体需求")
    actions = draft.actions
    if len(set(actions)) != len(actions):
        raise ValueError("请移除重复任务")
    denied = analyze(draft.goal)[1]
    if denied.intersection(actions):
        raise ValueError("计划与需求中的禁止项冲突，请检查步骤或修改需求")
    if acceptance and draft.tests:
        raise ValueError("已锁定项目验收用例，不可同时粘贴测试")
    if "tests" in actions and draft.tests:
        raise ValueError("已提供固定测试，请取消生成测试步骤")
    if "repair" in actions and ("verify" not in actions or actions.index("repair") != actions.index("verify")+1):
        raise ValueError("反馈修复需要紧接验证步骤")
    if "repair" in actions and not draft.max_repairs:
        raise ValueError("修复轮数为 0，请关闭修复步骤")
    fixed, verified = acceptance or bool(draft.tests.strip()), False
    for kind in actions:
        if kind == "generate":
            has_code = True
        if not has_code and kind != "generate":
            raise ValueError("需要选中源代码，或先生成实现")
        if kind in IMPLEMENTATION and verified:
            raise ValueError("修改实现的步骤应在验证之前")
        if kind == "tests":
            fixed = True
        if kind in LOCAL and language != "python":
            continue
        if kind == "verify":
            if not fixed:
                raise ValueError("验证需要先生成测试，或粘贴固定 pytest 测试")
            verified = True
        elif kind == "repair":
            if not verified:
                raise ValueError("反馈修复必须在执行验证之后")
    minimum, maximum = estimate_calls(draft, language, spent)
    if maximum > draft.budget:
        raise ValueError(f"预计最多调用 {maximum} 次，超过预算 {draft.budget} 次。请明确调整预算或减少任务")
    return minimum, maximum
