"""Frozen CodePilot B protocol. All examples are self-authored, and all tests are external."""
import hashlib
import json
from pathlib import Path

from backend.intent import IntentRequest, classify
from backend.project import Project, Source
from evaluation.build_dataset import records

ROOT = Path(__file__).resolve().parents[1]
STAGE = ROOT / "build" / "acceptance-b-20261228"
RESULTS = ROOT / "artifacts" / "acceptance-b-20261228"
CASES = records()
PIPELINE = ["review", "tests", "verify", "repair", "docs"]
PILOT = ("F01", "F05", "F10", "gen-01", "P01", "W01")
# Gold annotations are locked before retrieval. Gold and reference code live outside fixture workspaces.
SPECS = [
    ("订单计价", "shop", "order.py", "utils/pricing.py", "discount_percent", "订单总金额计算及会员折扣",
     "README.md", "return unit_price *", "return unit_price * quantity *"),
    ("学生成绩", "grades", "grades.py", "policy.py", "result_band", "成绩统计及等级转换",
     "README.md", "    if not scores:", """    scores = [s for s in scores if s is not None]
    if any(not 0 <= s <= 100 for s in scores):
        raise ValueError("invalid score")
    if not scores:"""),
    ("图书归还", "library", "loans.py", "calendar_rules.py", "deadline", "图书归还状态及逾期天数计算",
     "README.md", '    due = deadline', '''    if record.get("status") != "open" or returned < record["start"]:
        raise ValueError("invalid return")
    record["returned"] = returned
    due = deadline'''),
    ("库存预留", "stock", "inventory.py", "warehouse.py", "available", "库存预留和异常处理", "README.md",
     '''    item["on_hand"] -= quantity
    return item["on_hand"]''', '''    if type(quantity) is not int or quantity <= 0:
        raise ValueError("invalid quantity")
    if quantity > available(item):
        raise NotEnoughStock()
    item["reserved"] = item.get("reserved", 0) + quantity
    return available(item)'''),
    ("日志格式", "logs", "events.py", "formatter.py", "compact", "日志事件格式化", "FORMAT.md",
     '    return compact(event["message"])', '''    level = event.get("level", "info").upper()
    trace = event.get("trace") or "-"
    message = compact(event.get("message", ""))
    return f"[{level}] {trace} {message}".rstrip()'''),
    ("数据统计", "stats", "metrics.py", "readings.py", "parse_reading", "传感器记录统计和缺失值处理",
     "README.md", '    return sum(row["value"] for row in rows) / len(rows)', '''    from decimal import Decimal, ROUND_HALF_UP
    data = [v for v in map(parse_reading, rows) if v is not None]
    avg = (sum(data) / len(data)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if data else None
    return {"count": len(data), "mean": avg}'''),
]
MUTATIONS = [("return 10 if", "return 5 if"), ("value >= 85", "value > 85"),
             ('days = 7 if', 'days = 14 if')]


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def projects():
    result = {}
    for i, (name, folder, main, dep, symbol, goal, rule, old, new) in enumerate(SPECS, 1):
        base = ROOT / ("examples" if i == 1 else "evaluation/fixtures") / folder
        test = "tests/test_" + main
        paths = {main, dep, test, rule, "README.md"}
        if i == 4:
            paths.add("requirements.txt")
        if i == 6:
            paths.add("CONTRIBUTING.md")
        files = {f: (base / f).read_text(encoding="utf-8") for f in sorted(paths)}
        if i == 1:
            # Only the business rule, never the demo directions or bug count, enters the prompt.
            files[rule] = files[rule].split("\n\n")[1] + "\n"
            files[dep] = files[dep].replace("return 5 if", "return 10 if")
        assert files[main].count(old) == 1
        reference = files[main].replace(old, new)
        if i == 2:
            reference = reference.replace("round(mean)", "round(mean, 1)")
        if i == 3:
            reference = reference.replace("return (returned - due).days", "return max(0, (returned - due).days)")
        row = dict(title=name, main=main, dep=dep, gold=[dep, rule], symbol=symbol, test=test, files=files,
                   requirement=f"按项目规则修复{goal}。仅修改当前主文件，保持函数签名并复用已有接口。",
                   reference=reference, correct_dep=files[dep])
        result[f"P{i:02}"] = row
        if i <= 3:
            good, bad = MUTATIONS[i-1]
            assert files[dep].count(good) == 1
            problem = f"审查并优化{goal}，生成单元测试并验证，失败时修复，最后补充 API 文档。"
            problem += f"依据项目规则同时纠正主文件和 {dep} 中的业务错误。保留原接口。"
            result[f"W{i:02}"] = {**row, "files": {**files, dep: files[dep].replace(good, bad)}, "requirement": problem}
    return result


def contract(row, *, correct=False):
    """A constant external environment for all three P arms; never pass this to their model."""
    files = row["files"]
    return Project(main=row["main"], files=[
        Source(path=row["dep"], content=row["correct_dep"] if correct else files[row["dep"]],
               kind="import", sandbox=True),
        Source(path=row["test"], content=files[row["test"]], kind="test", fixed=True, sandbox=True)])


def project_arm(row, arm, retrieved):
    if arm == "A":
        selected = []
    elif arm == "B":
        selected = retrieved["files"]
    elif arm == "C":
        selected = [dict(path=f, content=row["files"][f], kind="rule" if f.endswith(".md") else "import")
                    for f in row["gold"]]
    else:
        raise ValueError(arm)
    return Project(main=row["main"], files=selected)


def workflow_input(row, retrieved):
    # This allow-list represents approval for the designated fixture only.
    chosen = {f["path"]: f for f in retrieved["files"]}
    if row["dep"] not in chosen:
        raise ValueError("缺少指定的依赖文件")
    selected = [f for f in chosen.values() if f["path"] != row["dep"]]
    selected.extend([dict(path=row["dep"], content=row["files"][row["dep"]], kind="import",
                          sandbox=True, editable=True), contract(row).fixed])
    actions = classify(IntentRequest(text=row["requirement"], has_code=True)).get("plan", [])
    return Project(main=row["main"], files=selected), actions


def basic():
    binary = CASES[6]
    example = CASES[7]["buggy"]
    desc = binary["requirement"] + "保持函数名 binary_search，时间复杂度 O(log n)，只返回完整源代码。"
    result = [
        dict(task="generate", requirement=desc),
        dict(task="complete", requirement="只补全一行 return 语句，计算 nums 的偶数和。光标前已有四个空格。",
             prefix="def sum_even(nums):\n    ", suffix="\n"),
        dict(task="explain", requirement="解释递归算法、终止条件、参数限制与时间和空间复杂度。",
             code="def fact(n):\n    if n < 0: raise ValueError()\n    return 1 if n == 0 else n * fact(n-1)"),
        dict(task="review", requirement="升序无重复输入。分析查找的正确性和性能，给出 O(log n) 改进版，未命中返回 -1。", code=example),
        dict(task="tests", requirement="为升序无重复数组二分查找写 pytest，含首尾、空数组、单元素、未命中等边界。从 solution 导入。",
             code="def binary_search(nums,target):\n    '''查找并返回下标，未找到返回 -1。'''\n    ..."),
        dict(task="docs", requirement="提供中文 API 文档，包含参数、返回值、异常与示例。", code="def unit_cost(total, count):\n    if count <= 0: raise ValueError()\n    return total / count"),
        dict(task="fix", requirement=CASES[19]["requirement"], code=CASES[19]["buggy"]),
        dict(task="naming", requirement="给参数和局部变量提出 2 至 3 个语义清楚的命名建议。", code="def total(x):\n    y=sum(v.price*v.quantity for v in x)\n    return y"),
        dict(task="suggest", requirement="推荐 2 至 3 个相关函数，给出签名和用途。", code="def available(item):\n    return item['stock'] - item['reserved']"),
    ]
    for lang, convention in [
        ("java", "类名 Search，提供静态方法，参数 int[] 和 int。"),
        ("javascript", "使用函数声明，参数 nums 和 target。"),
        ("cpp", "参数 const std::vector<int>& 和 int，包含所需头文件。"),
        ("go", "包名 search，参数 []int 和 int。"),
        ("rust", "参数 &[i32] 和 i32，返回 i32。"),
        ("typescript", "参数 number[] 和 number，标注返回类型 number。"),
    ]:
        result.append(dict(task="generate", language=lang, requirement=desc+convention))
    return {f"F{i:02}": item for i, item in enumerate(result, 1)}
