"""Conservative final-output checks. Never execute a snippet or touch user tests."""
import ast
import keyword
import re

from .schemas import ModelOutput, TaskRequest, TaskType


def python_module(path: str) -> str | None:
    if not path.endswith(".py"):
        return None
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts.pop()
    if parts and all(p.isidentifier() and not keyword.iskeyword(p) for p in parts):
        return ".".join(parts)
    return None


def parse(source):
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, UnicodeError):
        return None


def imports(source, module, *, local_names=()):
    """Patch import tokens only. AST offsets are UTF-8 byte offsets, even on Windows."""
    tree = parse(source)
    if tree is None:
        return source
    targets = {"solution", "your_module", "your_module_name", "module_name"} if local_names else {"solution"}
    lines = source.encode().split(b"\n")
    edits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and not node.level and node.module in targets:
            line = lines[node.lineno-1]
            start = node.col_offset + len(b"from")
            match = re.match(rb"[ \t]+(\w+)\b", line[start:])
            if not match:
                continue
            if module:
                edits.append((node.lineno-1, start+match.start(1), start+match.end(1), module))
            elif (node.lineno == node.end_lineno and not node.col_offset
                  and not line[node.end_col_offset:].strip()
                  and all(n.name in local_names and not n.asname for n in node.names)):
                edits.append((node.lineno-1, 0, node.end_col_offset, "# 在函数定义之后运行"))
        elif module and isinstance(node, ast.Import):
            for name in node.names:
                if name.name in targets and name.name != module:
                    bound = module if name.asname else f"{module} as {name.name}"
                    edits.append((name.lineno-1, name.col_offset, name.col_offset+len(name.name), bound))
    for i, start, end, value in sorted(edits, reverse=True):
        lines[i] = lines[i][:start] + value.encode() + lines[i][end:]
    updated = b"\n".join(lines).decode()
    return updated if not edits or parse(updated) is not None else source


def simple_body(tree):
    if tree and len(tree.body) == 1 and isinstance(tree.body[0], ast.FunctionDef):
        fn = tree.body[0]
        body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
        if not fn.decorator_list and len(body) == 2:
            return body[0], body[1], {a.arg for a in fn.args.posonlyargs + fn.args.args}
    return None, None, set()


def empty_return(tree):
    """Recognize only a zero-iteration loop followed by an integer return."""
    loop, ret, args = simple_body(tree)
    if (not isinstance(loop, ast.For) or loop.orelse or not isinstance(ret, ast.Return)
            or {"range", "len"} & args or any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(loop))):
        return None
    match loop.iter:
        case ast.Name(id=name):
            pass
        case ast.Call(func=ast.Name(id="range"), args=[stop], keywords=[]):
            match stop:
                case ast.BinOp(left=left, op=ast.Sub(), right=ast.Constant(value=int())):
                    stop = left
            match stop:
                case ast.Call(func=ast.Name(id="len"), args=[ast.Name(id=name)], keywords=[]):
                    pass
                case _:
                    return None
        case _:
            return None
    if name not in args:
        return None
    match ret.value:
        case ast.Constant(value=n) if type(n) is int:
            return n
        case ast.UnaryOp(op=ast.USub(), operand=ast.Constant(value=n)) if type(n) is int:
            return -n
    return None


def review(tree, requirement, output):
    value = empty_return(tree)
    # Explicit empty-input requirements can differ from a generic "not found" value.
    if re.search(r"空(?:数组|列表|序列|输入)|empty|\[\s*\]", requirement, re.I):
        return
    if value is None or not re.search(rf"(?:返回|return)\s*`?{value}(?![\d.])", requirement, re.I):
        return
    kept = []
    for issue in output.issues:
        msg = issue.message
        if (issue.severity == "info" and not issue.replacement_line
                and re.search(r"未(?:显式|单独)?处理空(?:数组|列表|序列)", msg)
                and re.search(rf"返回\s*`?{value}`?\s*(?:恰好|仍然|是)?正确", msg)
                and not re.search(r"越界|异常|单元素|末尾|最后|遗漏|抛出", msg)
                and len(output.suggestions) < 100):
            output.suggestions.append(f"空序列时循环执行 0 次，随后返回 {value}。可补充回归用例。")
        else:
            kept.append(issue)
    output.issues = kept


def guarded_division(tree, text):
    """Only qualify a TypeError bullet for a simple guarded division."""
    guard, ret, args = simple_body(tree)
    match guard, ret:
        case (ast.If(test=ast.Compare(left=ast.Name(id=den), ops=[ast.LtE()], comparators=[ast.Constant(value=0)]),
                     body=[ast.Raise()], orelse=[]),
              ast.Return(value=ast.BinOp(left=ast.Name(id=num), op=ast.Div(), right=ast.Name(id=divisor)))):
            if den == divisor and {den, num} <= args:
                def clarify(m):
                    if "除法" not in m[2] or "比较" in m[2] or den not in m[2]:
                        return m[0]
                    return (f"{m[1]}若 `{den}` 无法与 0 比较，在 `{den} <= 0` 时触发。"
                            f"若通过检查但两个操作数不支持相除，则在 `{num} / {den}` 时触发。")
                return re.sub(r"(?m)^([ \t]*[-*] [*`]*TypeError[*`]*[：:][ \t]*)([^\r\n]*)", clarify, text)
    return text


def refine(req: TaskRequest, output: ModelOutput):
    if req.language != "python":
        return
    module = python_module(req._project.main) if req._project else None
    if req.task == TaskType.tests and req._project:
        if module:
            updated = imports(output.code, module)
            if len(updated) <= 60000:
                output.code = updated
        elif len(output.suggestions) < 100:
            output.suggestions.append("无法从主文件路径确定 Python 模块名，请核对项目的导入配置。")
    elif req.task == TaskType.review:
        review(parse(req.code), req.requirement, output)
    elif req.task == TaskType.docs:
        tree = parse(req.code)
        names = {n.name for n in (tree.body if tree else [])
                 if isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef))}
        text = re.sub(r"(?ims)^(```(?:python|py)[ \t]*\r?\n)(.*?)(?=^```[ \t]*\r?$)",
                      lambda m: m[1] + imports(m[2], module, local_names=names), output.documentation)
        text = guarded_division(tree, text)
        if len(text) <= 80000:
            output.documentation = text
