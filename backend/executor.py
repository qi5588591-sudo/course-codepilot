"""Execute exactly one approved action (or one repair round) per request."""
import asyncio
import hashlib
import re
import time

from .llm import ModelError
from .planner import Draft, IMPLEMENTATION, LOCAL, analyze, estimate_calls, validate
from .schemas import TaskRequest
from .quality import refine
from .test_contract import review_tests
from .service import add_usage
from .project import accept_output
from .workflow import Command, Run, SelectionCheck


def check_cancel(run):
    if run.cancelled:
        raise asyncio.CancelledError


async def suggest(run: Run):
    if run.smart_used:
        raise ValueError("本次计划已经调用过智能规划")
    if not run.draft.goal.strip():
        raise ValueError("请填写具体需求")
    if estimate_calls(run.draft, run.language, run.calls)[1] >= run.draft.budget:
        raise ValueError("智能规划还需 1 次调用，请调整上限或直接执行符合预算的草案")
    run.reserve()
    run.smart_used = True
    req = TaskRequest(task="suggest", thread_id=run.req.thread_id, language=run.language, requirement=run.draft.goal,
                      use_context=False)
    req._planning = True
    req._planning_limits = (run.draft.budget - run.calls, run.draft.max_repairs if run.language == "python" else 0)
    try:
        result, usage = await run.service.llm.generate(req)
        check_cancel(run)
        add_usage(run.usage, usage)
        actions = result.suggestions
        # Only fold one extra pre-test fix when this exactly recovers the user's draft.
        explicit, _ = analyze(run.draft.goal)
        i = actions.index("fix") if "fix" in actions else -1
        merged = (i > 0 and actions[i-1:i+2] == ["review", "fix", "tests"]
                  and actions[:i] + actions[i+1:] == run.draft.actions
                  and "fix" not in explicit)
        proposed = run.draft if merged else Draft.model_validate({**run.draft.model_dump(), "actions": actions})
        requested = set(explicit).intersection(run.draft.actions)
        if not requested.issubset(proposed.actions):
            raise ValueError("缺少已明确要求的步骤")
        if run.project:
            run.project.check_actions(proposed.actions, run.language)
        validate(proposed, run.language, bool(run.code.strip()), run.calls, acceptance=bool(run.acceptance))
    except (ValueError, ModelError) as error:
        if isinstance(error, ModelError) and error.status == 409:
            run.calls -= 1
            run.smart_used = False
        run.edit(run.draft)
        run.message = (str(error) if isinstance(error, ModelError) else "模型计划未通过本地检查") + "，已保留原草案"
        return
    run.edit(proposed)
    note = "审查已提供改进版，已合并测试前的重复修复。" if merged else ""
    run.message = note + "智能规划已用 1 次调用，请核对后执行"


async def verify(run: Run, code: str, *, baseline=False, selected_project=None):
    check_cancel(run)
    if run.needs_test_review:
        raise ValueError("请先审阅新增测试，确认后再验证")
    if run.language != "python" or run.code_language != "python":
        raise ValueError("仅允许对 Python 实现执行验证")
    tests = run.acceptance.content if run.acceptance else run.tests
    project = selected_project or (run.original_project if baseline else run.project)
    result = await run.service.sandbox.verify(code, tests, **({"project": project} if project else {}))
    check_cancel(run)
    if result.tests_sha256 != hashlib.sha256(tests.encode()).hexdigest():
        raise ValueError("固定测试校验值不一致，已中止验证")
    return result.model_dump()


async def verify_selection(run: Run, body: SelectionCheck):
    """Reconstruct the proposed subset from retained snapshots. No model, edits or history writes."""
    async with run.lock:
        if run.revision != body.revision:
            raise ValueError("计划已更新，请重新检查修改")
        if run.state != "completed" or not run.project or not run.original_project or not run.test_source:
            raise ValueError("需要已完成的项目计划和可用测试")
        if run.language != "python" or run.input_language != "python":
            raise ValueError("仅支持 Python 项目")
        base = run.original_project.model_copy(deep=True)
        base.check_actions(["verify"], run.language)
        available = set(run.changes)
        if run.changed and base.main_editable:
            available.add(base.main)
        paths = set(body.paths)
        if len(paths) != len(body.paths) or not paths <= available:
            raise ValueError("请只选择本次计划中有修改的文件")
        updated = {f.path: f.content for f in run.project.files}
        for f in base.files:
            if f.path in paths:
                if not f.editable or not f.sandbox or f.fixed:
                    raise ValueError("所选文件未获准验证")
                f.content = updated[f.path]
        code = run.code if base.main in paths else run.original
        validation = await verify(run, code, selected_project=base)
        return dict(id=run.id, revision=run.revision, paths=sorted(paths), validation=validation,
                    test_source=run.test_source)


def repairable(result):
    return result and (result["status"] == "failed" or
                       result["status"] == "syntax_error" and not result["output"].startswith("test_solution.py:"))


def advance(run: Run):
    while run.index < len(run.steps):
        action = run.steps[run.index]["action"]
        if action in LOCAL and run.language != "python":
            run.skip("仅 Python 支持 Docker 执行，未验证")
        elif action == "verify" and run.needs_test_review:
            run.state = "waiting"
            run.message = "自动验证和修复已暂停。请核对测试原文，确认后只运行本地验证。"
            return
        elif action == "repair" and not repairable(run.validation):
            run.skip("测试已通过" if (run.validation or {}).get("status") == "passed" else "无可修复的测试结果")
        else:
            break
    if run.index == len(run.steps):
        run.state = "finished"
    else:
        run.state = "ready"


async def model(run: Run, action: str):
    repair = action == "repair"
    if repair and (not repairable(run.validation) or run.rounds >= run.draft.max_repairs):
        raise ValueError("无法继续修复，已到上限或没有有效失败日志")
    if len(run.code) > 60000:
        raise ValueError("当前实现过长，请缩小处理范围")
    fields = run.req.model_dump()
    fields.update(task="fix" if repair else action, code=run.code, requirement=run.draft.goal,
                  source_language=run.code_language, error_log=run.req.error_log if action == "fix" else "")
    if repair:
        fields.update(error_log=run.validation["output"][:16000], prefix="", suffix="", use_context=True,
                      context_files=[{"path": "test_solution.py (read-only)", "content": run.tests[:12000]}])
    if repair and run.acceptance:
        # Keep the fixed test body and pytest's source excerpts out of model input.
        summary = re.findall(r"(?m)^FAILED [^\r\n]+?::(test_\w+)", run.validation["output"])
        summary.extend(re.findall(r"\b\d+ (?:failed|passed|errors?)\b", run.validation["output"]))
        fields.update(context_files=[], error_log="固定验收未通过。\n" + "\n".join(summary)[:2000])
    req = TaskRequest(**fields)
    req._project, req._repair = run.project, repair
    req._workflow = True
    if action == "tests" and run.input_language == "python":
        req._test_origin = run.original
    req._recent = run.service.store.turns(run.req.thread_id, limit=4)
    run.reserve()
    if repair:
        run.rounds += 1
    async for event in run.service.llm.events(req, stream=run.stream):
        check_cancel(run)
        if event["type"] == "final":
            add_usage(run.usage, event["usage"])
            refine(req, event["output"])
            if run.project:
                if len(event["output"].code) > 60000:
                    raise ValueError("输出超出长度上限")
                accept_output(run, req, event["output"], run.steps[run.index])
            if action == "tests":
                event["test_warnings"] = review_tests(req, event["output"].code)
        yield event


async def execute_one(run: Run):
    step = run.steps[run.index]
    action = step["action"]
    step.update(status="running", note="")
    yield {"stage": "running", "index": run.index, "calls": run.calls}
    if action == "repair" and run.retry_validation:
        # The candidate already exists. Only retry Docker, even if all model calls were used.
        run.validation = await verify(run, run.code)
        current = step["rounds"][-1]
        current["attempts"].append(run.validation)
        current["validation"] = step["validation"] = run.validation
    elif action == "verify":
        if not (run.acceptance or run.tests.strip()) or not run.code.strip():
            raise ValueError("缺少被测实现或固定测试")
        if (run.changed or run.changes) and run.original.strip() and run.input_language == "python":
            run.baseline = await verify(run, run.original, baseline=True)
        run.validation = await verify(run, run.code)
        step["validation"] = run.validation
        if not run.baseline and not run.changed:
            run.baseline = run.validation
    else:
        if action == "review" and run.code == run.original:
            step["original"] = True
        async for event in model(run, action):
            if event["type"] == "preview":
                yield {"index": run.index, "calls": run.calls, **event["preview"]}
            else:
                output = event["output"]
        step["output"] = output.model_dump()
        if action == "tests":
            if len(output.code) > 60000:
                raise ValueError("测试超过长度上限，未执行")
            run.tests = output.code
            warnings = event["test_warnings"]
            if warnings:
                run.test_review = {"approved": False,
                                   "sha256": hashlib.sha256(run.tests.encode()).hexdigest(),
                                   "warnings": [w.model_dump() for w in warnings]}
        elif action in IMPLEMENTATION or action == "repair":
            if output.code.strip():
                if len(output.code) > 60000:
                    raise ValueError("生成的实现过长，无法继续")
                run.code, run.code_language = output.code, run.language
                run.changed = not run.project or run.code.replace("\r\n", "\n") != run.original.replace("\r\n", "\n")
                run.validation = None
            if action == "repair":
                # Keep the candidate even if Docker cannot return a trustworthy result.
                current = {"round": run.rounds, "code": run.code, "attempts": [], "explanation": output.explanation}
                step.setdefault("rounds", []).append(current)
                run.retry_validation = True
                run.validation = None
                run.validation = await verify(run, run.code)
                current["attempts"].append(run.validation)
                current["validation"] = step["validation"] = run.validation
    run.retry_validation = action == "repair" and run.validation["status"] in ("unavailable", "timeout", "error", "no_tests")
    if action in LOCAL and run.validation["status"] != "passed":
        step["status"] = "failed"
        if repairable(run.validation):
            if action == "verify" and run.index + 1 < len(run.steps) and run.steps[run.index+1]["action"] == "repair":
                run.index += 1
                advance(run)
                return
            if action == "repair" and run.rounds < run.draft.max_repairs:
                step["status"], run.state = "pending", "ready"
                return
        run.state = "waiting"
        run.message = ("修复版本未完成验证。可仅重跑容器，不调用模型。" if run.retry_validation else
                       "验证未通过或环境不可用。可停止，或明确跳过剩余验证继续其他任务")
        return
    step["status"] = "success"
    run.index += 1
    advance(run)


async def dispatch(run: Run, cmd: Command):
    if cmd.action == "cancel":
        run.cancelled = True
    async with run.lock:
        if cmd.action == "cancel":
            if not run.saved:
                run.revision += 1
                run.finish(True)
            return
        if cmd.revision != run.revision or run.saved:
            raise ValueError("计划已更新或结束，请使用当前版本")
        if cmd.action in ("edit", "smart"):
            if run.state != "draft" or not cmd.draft:
                raise ValueError("只能修改尚未执行的草案")
            run.edit(cmd.draft)
            if cmd.mode:
                run.mode = cmd.mode
        elif cmd.action == "continue":
            if run.state != "waiting" or run.steps[run.index]["action"] not in LOCAL:
                raise ValueError("当前步骤不可跳过")
            run.retry_validation = False
            run.index += 1
            while run.index < len(run.steps) and run.steps[run.index]["action"] in LOCAL:
                run.skip("用户选择跳过")
            run.message = ""
            advance(run)
        elif cmd.action == "approve_tests":
            if (run.state != "waiting" or not run.needs_test_review
                    or run.steps[run.index]["action"] != "verify"
                    or run.test_review["sha256"] != hashlib.sha256(run.tests.encode()).hexdigest()):
                raise ValueError("测试已变化或无需确认，请重新检查")
            run.test_review["approved"] = True
        elif cmd.action == "retry":
            if run.state != "waiting":
                raise ValueError("当前步骤无需重试")
            if run.needs_test_review and run.steps[run.index]["action"] == "verify":
                raise ValueError("请先明确确认测试，不能直接重试")
        elif run.state not in ("draft", "ready") or not run.cost:
            raise ValueError(run.message or "当前计划无法执行")
        run.revision += 1
        started = time.monotonic()
        try:
            if cmd.action == "smart":
                await suggest(run)
            if cmd.action in ("step", "retry", "approve_tests"):
                run.message = ""
                if not (cmd.action == "retry" and run.retry_validation):
                    advance(run)
                if run.state != "finished":
                    async for partial in execute_one(run):
                        yield partial
            check_cancel(run)
        except (ModelError, ValueError) as error:
            if isinstance(error, ModelError) and error.status == 409:
                run.calls -= 1
                if run.steps[run.index]["action"] == "repair":
                    run.rounds -= 1
            run.message = str(error) if type(error) is ValueError or isinstance(error, ModelError) else "参数不符合约束，请检查输入"
            if run.state_started and run.index < len(run.steps):
                run.state = "waiting"
                run.steps[run.index].update(status="failed", note=run.message)
        except (asyncio.CancelledError, GeneratorExit):
            run.cancelled = True
            raise
        finally:
            run.updated = time.monotonic()
            run.duration += round((run.updated - started) * 1000)
            if run.cancelled or run.state == "finished":
                run.finish(run.cancelled)
