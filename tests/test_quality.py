"""Synthetic edge cases. The original paid examples are replayed separately."""
import pytest

from backend.project import Project
from backend.prompts import build_messages
from backend.quality import imports, python_module, refine
from backend.schemas import ModelOutput, TaskRequest

LOOP = "def find(items, x):\n    for i in range(len(items)-2):\n        if items[i]==x: return i\n    return -2"
NOTE = "未显式处理空数组，当前返回 -2 恰好正确"
COST = "def average(s, n):\n    if n <= 0: raise ValueError\n    return s / n"
DOC = "- `TypeError`：当 n 是字符串时，除法报错。\n```python\nfrom your_module import average\nprint(average(9, 3))\n```"


def test_avoid_false_alarm_without_losing_real_bug():
    req = TaskRequest(task="review", code=LOOP, requirement="失败返回 -2")
    out = ModelOutput(issues=[dict(message=NOTE), dict(message="最后两项漏掉", severity="error")])
    refine(req, out)
    assert [i.message for i in out.issues] == ["最后两项漏掉"]
    assert "循环执行 0 次" in out.suggestions[0]


@pytest.mark.parametrize("code,goal,level,msg", [
    (LOOP, "空数组应抛出异常，其余未命中返回 -2", "info", NOTE),
    (LOOP, "未命中返回 -1", "info", NOTE), (LOOP, "返回 -2", "warning", NOTE),
    (LOOP, "返回 -2", "info", NOTE + "，单元素会越界"),
    (LOOP.replace("-2):", "+1):"), "返回 -2", "info", NOTE),
    (LOOP.replace("return -2", "return items[0]"), "返回 -2", "info", NOTE),
    (LOOP + "\ndef other(): pass", "返回 -2", "info", NOTE),
    (LOOP.replace("for i", "if not items: raise ValueError\n    for i"), "返回 -2", "info", NOTE),
    ("invalid(", "返回 -2", "info", NOTE),
])
def test_keep_uncertain_or_real_issues(code, goal, level, msg):
    out = ModelOutput(issues=[dict(message=msg, severity=level)])
    refine(TaskRequest(task="review", code=code, requirement=goal), out)
    assert len(out.issues) == 1 and not out.suggestions


def test_documentation_scope_and_exceptions():
    req = TaskRequest(task="docs", code=COST)
    out = ModelOutput(documentation=DOC)
    refine(req, out)
    assert "your_module" not in out.documentation and "average(9, 3)" in out.documentation
    assert "n <= 0" in out.documentation and "s / n" in out.documentation
    req._project = Project(main="lib/calc.py", files=[])
    out = ModelOutput(documentation=DOC)
    refine(req, out)
    assert "from lib.calc import average" in out.documentation
    original = DOC.replace("import average", "import external")
    out = ModelOutput(documentation=original)
    refine(TaskRequest(task="docs", code=COST.replace("s / n", "s * n")), out)
    assert out.documentation == original


@pytest.mark.parametrize("path,expected", [
    ("logic/price.py", "logic.price"), ("src/p/__init__.py", "src.p"),
    ("__init__.py", None), ("a-b.py", None), ("for/x.py", None), ("a.b.py", None),
    ("1.py", None), ("src/app.ts", None), ("数据.py", "数据"),
])
def test_module_paths(path, expected):
    assert python_module(path) == expected


def test_import_tokens_only():
    src = ("# from solution import z\r\n"
           "expected = 'from solution import foo'\r\n"
           "from solution import (a, b as c)  # keep\r\n"
           "from .solution import local\r\n"
           "import solution, solution as other\r\n"
           "def test_a(): assert solution.f() == other.f()\r\n")
    updated = imports(src, "lib.work")
    assert updated == src.replace("from solution import (", "from lib.work import (").replace(
        "import solution, solution as other", "import lib.work as solution, lib.work as other")
    assert imports(updated, "lib.work") == updated
    assert imports("from solution import (", "lib") == "from solution import ("


def test_project_scope_distinct_from_single_file():
    req = TaskRequest(task="tests", code=COST)
    out = ModelOutput(code="from solution import average")
    refine(req, out)
    assert "从 solution 导入" in build_messages(req)[0]["content"] and out.code.startswith("from solution")
    req._project = Project(main="lib/price.py", files=[])
    assert "lib.price" in build_messages(req)[0]["content"] and "从 solution 导入" not in build_messages(req)[0]["content"]
    refine(req, out)
    assert out.code == "from lib.price import average"
    req._project = Project(main="bad-name.py", files=[])
    refine(req, out)
    assert out.suggestions and out.code == "from lib.price import average"
    req.language = "java"
    out = ModelOutput(code="from solution import average")
    refine(req, out)
    assert out.code == "from solution import average"

@pytest.mark.parametrize("task,required,excluded", [
    ("tests", "code 必须非空", "当前主代码的完整替换"),
    ("docs", "code 为空字符串", "当前主代码的完整替换"),
    ("review", "当前主代码的完整替换", "code 为空字符串"),
    ("explain", "不得修改关联文件", "当前主代码的完整替换"),
])
def test_disjoint_project_delivery(task, required, excluded):
    req = TaskRequest(task=task, code=COST)
    req._workflow = True
    req._project = Project(main="lib/price.py", files=[])
    system = build_messages(req)[0]["content"]
    assert required in system and excluded not in system

def test_tests_require_defined_exception_behavior():
    req = TaskRequest(task="tests", code=COST)
    assert "仅声明输入前提不代表要求校验" in build_messages(req)[0]["content"]
