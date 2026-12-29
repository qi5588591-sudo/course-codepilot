"""Local checks of generated pytest files, never of manually supplied acceptance tests."""

import ast
import re

from .quality import parse, python_module
from .schemas import Issue, TaskRequest


def _names(source):
    tree = parse(source)
    if tree is None:
        return None
    symbols = set()
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else (node.target,):
                symbols.update(
                    n.id for n in ast.walk(target) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
                )
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            symbols.update(n.asname or n.name.split(".")[0] for n in node.names)
    return symbols


def added_symbols(req: TaskRequest):
    if not req._test_origin or req.code == req._test_origin:
        return set()
    before = _names(req._test_origin)
    after = _names(req.code)
    return after - before if before and after else set()


def _rules(req):
    rules = [req.requirement]
    if req._project:
        rules.extend(f.content for f in req._project.for_task("tests") if f.kind == "rule")
    return "\n".join(rules)


def _exception_specified(rules, name):
    for clause in re.split(r"[\n。；;!?！？]", rules):
        if not re.search(rf"(?<![a-zA-Z0-9_]){re.escape(name)}(?![a-zA-Z0-9_])", clause):
            continue
        if re.search(
            r"不(?:得|应|要|必|用|会|允许)?(?:抛|触发|引发)|禁止|无需|\b(?:not|never|without)\b", clause, re.I
        ):
            continue
        if re.search(r"抛出?|触发|引发|应报|报错|\b(?:raises?|throws?|expect(?:s|ed)?)\b", clause, re.I):
            return True
    return False


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        if len(parts) > 20:
            return ""
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([node.id, *reversed(parts)])


def review_tests(req: TaskRequest, tests: str) -> list[Issue]:
    """Report conservative signals, without rewriting or silently omitting any assertion."""
    if req.language != "python" or req.task != "tests":
        return []
    tree = parse(tests)
    if tree is None:
        return []  # Existing syntax diagnostics handle malformed code.
    rules = _rules(req)
    module = python_module(req._project.main) if req._project else "solution"
    modules = {m for m in ("solution", module) if m}
    added = added_symbols(req)
    aliases, raises = set(), {"pytest.raises"}
    found = {}

    def warn(node, name, reason):
        found.setdefault(
            (node.lineno, name),
            Issue(
                line=node.lineno,
                severity="warning",
                message=reason,
                suggestion="请核对原始需求和公开接口，再决定是否使用这条测试。",
            ),
        )

    def symbol(node, name):
        if name in added or name.startswith("_") or (name.isupper() and len(name) > 1):
            if not any(
                re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", clause)
                and not re.search(r"禁止|不要|不得|不应|无需|\b(?:not|never|without)\b", clause, re.I)
                for clause in re.split(r"[\n。；;!?！？]", rules)
            ):
                kind = "候选实现新增的符号" if name in added else "未明确约定的内部名称或常量"
                warn(node, name, f"依赖{kind} {name}，其他实现可能无法导入。")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                if item.name in modules:
                    aliases.add(item.asname or item.name)
                if item.name == "pytest":
                    raises.add((item.asname or "pytest") + ".raises")
        elif isinstance(node, ast.ImportFrom):
            for item in node.names:
                if node.module in modules and not node.level:
                    if item.name == "*":
                        warn(item, "*", "通配导入隐藏了测试依赖，请改用明确的公开接口。")
                    else:
                        symbol(item, item.name)
                if f"{node.module}.{item.name}" in modules:
                    aliases.add(item.asname or item.name)
                if node.module == "pytest" and item.name == "raises":
                    raises.add(item.asname or "raises")
    justified = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and _dotted(node.value) in aliases:
            symbol(node, node.attr)
        if not isinstance(node, ast.Call):
            continue
        fn = _dotted(node.func)
        if fn not in raises and fn.rsplit(".", 1)[-1] not in {"assertRaises", "assertRaisesRegex"}:
            continue
        expected = (
            node.args[0]
            if node.args
            else next((k.value for k in node.keywords if k.arg == "expected_exception"), None)
        )
        for part in expected.elts if isinstance(expected, ast.Tuple) else [expected]:
            name = _dotted(part).rsplit(".", 1)[-1]
            if name not in justified:
                justified[name] = bool(name) and _exception_specified(rules, name)
            if not justified[name]:
                warn(node, name, f"未找到明确要求抛出 {name or '该异常'} 的约定，可能只适用于当前实现。")
    return [found[k] for k in sorted(found)[:20]]
