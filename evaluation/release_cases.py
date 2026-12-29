"""Independent synthetic inputs for v1.0. Tests and reference bodies stay out of initial prompts."""

from evaluation.protocol import sha

CASES = {}


def case(name, signature, goal, good, bad, checks, *, fix=False):
    def body(expression):
        return f"def {signature}:\n    return {expression}\n"

    tests = f"from solution import {name}\n"
    for i, (args, result) in enumerate(checks, 1):
        tests += f"\ndef test_case_{i}():\n    assert {name}(*{args!r}) == {result!r}\n"
    key = ("R" if fix else "G") + f"{len(CASES)%6+1:02}"
    task = "fix" if fix else "generate"
    prompt = ("修复 " if fix else "实现 ") + signature + "。" + goal + " 保持签名，只返回完整 Python 实现。"
    CASES[key] = dict(
        request=dict(task=task, code=body(bad) if fix else "", requirement=prompt),
        reference=body(good),
        buggy=body(bad),
        tests=tests,
        test_hash=sha(tests),
    )


case(
    "clashes",
    "clashes(slots, start, end)",
    "整数时间段左闭右开，所有区间非空。新时段与任一已有时段重叠返回 True，否则 False。",
    "any(a < end and start < b for a,b in slots)",
    "any(a <= end and start <= b for a,b in slots)",
    [
        (([], 1, 3), False),
        (([(1, 4), (7, 9)], 4, 7), False),
        (([(0, 2), (4, 6)], 3, 5), True),
        (([(3, 4)], 0, 9), True),
    ],
)
case(
    "versions",
    "versions(items)",
    "输入是非空数字段以点连接的版本字符串列表。逐段按整数升序，尾部缺段视作零，等价时稳定，返回新列表。",
    "sorted(items,key=lambda s: tuple(map(int,s.split('.'))) + (0,)*(max(x.count('.') for x in items)-s.count('.')))",
    "sorted(items)",
    [
        (([],), []),
        ((["2", "1.10", "1.9", "1.09"],), ["1.9", "1.09", "1.10", "2"]),
        ((["1.0.0", "1", "1.0", "1.0.1"],), ["1.0.0", "1", "1.0", "1.0.1"]),
        ((["0.0", "00"],), ["0.0", "00"]),
    ],
)
case(
    "window_ids",
    "window_ids(events, now, span)",
    "事件为 (时间戳,字符串ID) 列表，按输入顺序返回时间在 (now-span,now] 的去重 ID，保留窗口内首次出现次序。",
    "list(dict.fromkeys(k for t,k in events if now-span < t <= now))",
    "[k for t,k in events if now-span <= t <= now]",
    [
        (([], 8, 3), []),
        (([(7, "x"), (8, "b"), (9, "x"), (10, "b"), (11, "z")], 10, 3), ["b", "x"]),
        (([(9, "q"), (6, "p")], 10, 5), ["q", "p"]),
        (([(1, "a")], 1, 0), []),
    ],
)
case(
    "mirrored",
    "mirrored(seq, center)",
    "返回以 center 为中心左右相等的最远连续半径，只计配对数。center 为合法下标，遇到不等或越界即停止。",
    "next((i-1 for i in range(1,len(seq)+1) if center-i<0 or center+i>=len(seq) or seq[center-i]!=seq[center+i]),0)",
    "min(center,len(seq)-1-center)",
    [(("x", 0), 0), (("abccba", 2), 0), (("ababa", 2), 2), (("abcbx", 2), 1), (("xxy", 0), 0)],
)
case(
    "streak",
    "streak(days)",
    "给定无序且可能重复的整数日期编号列表，返回不同日期中最长连续段的天数。空列表为 0。",
    "max((j-i+1 for i,x in enumerate(sorted(set(days))) for j,y in enumerate(sorted(set(days))) if y-x == j-i),default=0)",
    "len(set(days))",
    [(([],), 0), (([3, 4, 2, 2, 9, 8],), 3), (([-3, -1, -2, 0, 9],), 4), (([6, 6],), 1)],
)
case(
    "eta",
    "eta(clock, offset)",
    "给定 24 小时制 HH:MM 和有符号分钟偏移，返回 (相对原日的整数天数, 新的 HH:MM)，支持负数和跨多天。",
    "(lambda d,m:(d,f'{m//60:02}:{m%60:02}'))(*divmod(int(clock[:2])*60+int(clock[3:])+offset,1440))",
    "(0,clock)",
    [
        (("23:59", 1), (1, "00:00")),
        (("00:01", -2), (-1, "23:59")),
        (("12:30", 2941), (2, "13:31")),
        (("00:00", 0), (0, "00:00")),
    ],
)
case(
    "page",
    "page(items, number, size)",
    "页号从 1 起，页号或每页条数非正及超出范围均返回空列表。",
    "items[(number-1)*size:number*size] if number>0 and size>0 else []",
    "items[number*size:(number+1)*size]",
    [
        (([1, 2, 3], 1, 2), [1, 2]),
        (([1, 2, 3], 2, 2), [3]),
        (([4], 0, 1), []),
        (([1, 2], 1, -1), []),
        (([], 3, 1), []),
    ],
    fix=True,
)
case(
    "billable",
    "billable(minutes, grace)",
    "停车分钟数减免费分钟数后，正数每开始 15 分钟计 1 单位，不足 15 分钟向上取整，否则 0。",
    "max(0,(minutes-grace+14)//15)",
    "(minutes-grace)//15",
    [((9, 10), 0), ((10, 10), 0), ((11, 10), 1), ((25, 10), 1), ((26, 10), 2)],
    fix=True,
)
case(
    "even_split",
    "even_split(cents, n)",
    "非负整数分均分给 n 个用户，前面的用户依次多拿 1 分直至分完。n 为正整数，返回整数列表。",
    "[cents//n+int(i<cents%n) for i in range(n)]",
    "[cents//n]*n",
    [((8, 3), [3, 3, 2]), ((1, 3), [1, 0, 0]), ((0, 2), [0, 0]), ((6, 2), [3, 3])],
    fix=True,
)
case(
    "escape_key",
    "escape_key(s)",
    "一次转义，将原始 % 变成 %25，将原始 / 变成 %2F，其他字符原样保留。",
    "s.replace('%','%25').replace('/','%2F')",
    "s.replace('/','%2F').replace('%','%25')",
    [(("",), ""), (("a/b%",), "a%2Fb%25"), (("%2F//",), "%252F%2F%2F"), (("好",), "好")],
    fix=True,
)
case(
    "combine",
    "combine(left, right)",
    "两个字典冲突时优先右侧，右侧值 None 才回退到左侧。右边独有的 None 键保留。",
    "{k:right.get(k) if right.get(k) is not None else left.get(k) for k in left.keys()|right.keys()}",
    "{k:right.get(k) or left.get(k) for k in left.keys()|right.keys()}",
    [
        (({"q": 4}, {"q": 0}), {"q": 0}),
        (({"p": "a"}, {"p": ""}), {"p": ""}),
        (({"a": 9}, {"a": None, "b": None}), {"a": 9, "b": None}),
        (({}, {}), {}),
    ],
    fix=True,
)
case(
    "first_free",
    "first_free(occupied, start, stop)",
    "整数编号区间 [start, stop) 内返回未被列表 occupied 占用的最小整数编号，全部占用或空区间返回 None。",
    "next((n for n in range(start,stop) if n not in occupied),None)",
    "next((n for n in range(start,stop+1) if n not in occupied),None)",
    [(([], 4, 4), None), (([4, 5], 4, 6), None), (([4, 6, 4], 4, 7), 5), (([], 0, 1), 0), (([0], -1, 2), -1)],
    fix=True,
)


PROJECTS = {}


def project(key, title, module, signature, dep, helper, rule, good, bad, rule_ok, rule_bad, checks):
    workflow = key.startswith("W")
    main, dependency = module + ".py", dep + ".py"
    name, symbol = signature.split("(")[0], helper.split("(")[0]
    header = f"from {dep} import {symbol}\n\ndef {signature}:\n    return "
    dh = f"def {helper}:\n    return "
    test = f"tests/test_{module}.py"
    tests = f"from {module} import {name}\n"
    for i, (args, result) in enumerate(checks, 1):
        tests += f"\ndef test_policy_{i}():\n    assert {name}(*{args!r}) == {result!r}\n"
    files = {
        main: header + bad + "\n",
        dependency: dh + rule_bad + "\n",
        test: tests,
        "README.md": f"# {title}\n\n{rule}\n",
    }
    goal = (
        f"审查并优化{title}，生成单元测试并验证，失败时修复，最后补充 API 文档。"
        f"依据项目规则同时纠正主文件和 {dependency} 中的业务错误。保留原接口。"
        if workflow
        else f"按项目规则修复{title}。仅修改当前主文件，保持函数签名并复用已有接口。"
    )
    PROJECTS[key] = dict(
        title=title,
        main=main,
        dep=dependency,
        symbol=symbol,
        test=test,
        files=files,
        gold=[dependency, "README.md"],
        reference=header + good + "\n",
        correct_dep=dh + rule_ok + "\n",
        requirement=goal,
    )
    assert workflow == (rule_ok != rule_bad)


project(
    "P01",
    "自习室预约",
    "rooms",
    "reserve(start, duration, vip)",
    "hours",
    "cap(vip)",
    "时刻和时长单位为分钟。开门 495，关门 1290，结束恰好关门允许。时长须正且不超过 cap(vip)。成功返回结束时刻，否则返回 -7。",
    "start+duration if 495<=start and 0<duration<=cap(vip) and start+duration<=1290 else -7",
    "start+cap(vip)",
    "135 if vip else 75",
    "135 if vip else 75",
    [
        ((495, 75, False), 570),
        ((494, 5, True), -7),
        ((1215, 75, True), 1290),
        ((600, 76, False), -7),
        ((1290, 1, True), -7),
        ((600, 0, True), -7),
    ],
)
project(
    "P02",
    "快递计费",
    "parcel",
    "quote(grams, remote)",
    "zones",
    "base(remote)",
    "重量为整数克。非正返回 0。首重 750 克含在 base(remote) 内，其后每开始 250 克加 137 分。返回整数分。",
    "base(remote)+max(0,(grams-750+249)//250)*137 if grams>0 else 0",
    "grams+base(remote)",
    "1230 if remote else 840",
    "1230 if remote else 840",
    [((0, False), 0), ((750, False), 840), ((751, True), 1367), ((1000, False), 977), ((1001, False), 1114)],
)
project(
    "P03",
    "课程候补",
    "enrol",
    "place(rank, track)",
    "quota",
    "seats(track)",
    'rank 从 1 开始。非正返回 "INVALID"。名额 seats(track) 内为 "IN"。紧随的 7 个名次为 "WAIT"。其余为 "OUT"。',
    '"INVALID" if rank<=0 else "IN" if rank<=seats(track) else "WAIT" if rank<=seats(track)+7 else "OUT"',
    "rank<seats(track)",
    '18 if track=="lab" else 35',
    '18 if track=="lab" else 35',
    [
        ((0, "lab"), "INVALID"),
        ((18, "lab"), "IN"),
        ((19, "lab"), "WAIT"),
        ((42, "talk"), "WAIT"),
        ((43, "talk"), "OUT"),
    ],
)
project(
    "P04",
    "行李托运",
    "bags",
    "excess(weight, cabin)",
    "airline",
    "allowance(cabin)",
    "重量为非负整数千克。先扣 allowance(cabin)，另宽限 2 千克。超过 32 千克直接拒运返回 -3。否则返回需付费的超重千克数，最少 0。",
    "-3 if weight>32 else max(0,weight-allowance(cabin)-2)",
    "weight-allowance(cabin)",
    '25 if cabin=="plus" else 17',
    '25 if cabin=="plus" else 17',
    [((0, "plus"), 0), ((19, "lite"), 0), ((20, "lite"), 1), ((32, "plus"), 5), ((33, "plus"), -3)],
)
project(
    "W01",
    "停车场计费",
    "parking",
    "fee(hours, member)",
    "tariff",
    "hourly(member)",
    "时长为非负整数小时。hourly 返回会员 5 元、普通 8 元。首小时免费，其后按小时收费，累计最多 36 元。返回整数元。",
    "min(36,max(0,hours-1)*hourly(member))",
    "hours*hourly(member)",
    "5 if member else 8",
    "8 if member else 8",
    [((0, True), 0), ((1, False), 0), ((3, True), 10), ((4, False), 24), ((20, True), 36)],
)
project(
    "W02",
    "旧电池回收",
    "recycle",
    "points(count, certified)",
    "reward",
    "unit(certified)",
    "数量为非负整数。unit 返回认证用户每节 9 分、普通用户 4 分。每天最多计入 12 节，返回积分总和。",
    "min(12,count)*unit(certified)",
    "count*unit(certified)",
    "9 if certified else 4",
    "6 if certified else 4",
    [((0, False), 0), ((1, True), 9), ((12, False), 48), ((13, True), 108), ((25, False), 48)],
)
project(
    "W03",
    "共享单车计价",
    "bike",
    "cost(minutes, weekend)",
    "rate",
    "step(weekend)",
    "时长为非负整数分钟。step 返回周末 3 元，工作日 2 元。前 10 分钟免费，之后每开始 20 分钟收一次 step 的费用。返回整数元。",
    "max(0,(minutes-10+19)//20)*step(weekend)",
    "(minutes//20)*step(weekend)",
    "3 if weekend else 2",
    "2 if weekend else 2",
    [((0, True), 0), ((10, False), 0), ((11, True), 3), ((30, False), 2), ((31, True), 6)],
)

FEATURES = {
    "F01": dict(
        task="generate",
        language="go",
        requirement="生成 Go 函数 FirstGap(nums []int) int，输入升序不重复整数，返回首个相邻差值大于 1 的右端下标，否则 -1，包名 sequence。",
    ),
    "F02": dict(
        task="complete",
        language="java",
        prefix="class Twice {\n    static int twice(int n) {\n        // return n multiplied by 2\n        ",
        suffix="\n    }\n}",
        requirement="补全光标处代码",
    ),
    "F03": dict(
        task="explain",
        language="javascript",
        code="const first = arr => arr.find(x => x.active)?.id ?? null;",
        requirement="解释查找顺序、空数组返回值和时间复杂度。",
    ),
    "F04": dict(
        task="review",
        language="cpp",
        code="int tail(const std::vector<int>& a) { return a[a.size()]; }",
        requirement="审查越界和空容器问题，空容器返回 -1。",
    ),
    "F05": dict(
        task="tests",
        language="python",
        code="def band(x):\n    return 'high' if x >= 7 else 'low'",
        requirement="生成 pytest，从 solution 导入 band，覆盖阈值左右和等于阈值的情况。",
    ),
    "F06": dict(
        task="docs",
        language="java",
        code="static int times(int a,int b){return a*b;}",
        requirement="用中文写 API 文档，提供参数、返回值、溢出风险和示例。",
    ),
    "F07": dict(
        task="fix",
        language="python",
        code="def last_or_none(xs):\n    return xs[-1]",
        requirement="修复空列表崩溃，空时返回 None，其余返回最后一个元素，保留签名。",
    ),
    "F08": dict(
        task="naming",
        language="rust",
        code="fn f(a: &[i32]) -> usize { a.iter().filter(|&&v| v < 0).count() }",
        requirement="为函数和参数提出两个语义清楚的命名建议。",
    ),
    "F09": dict(
        task="suggest",
        language="javascript",
        code="const isBooked = slot => slot.status === 'taken';",
        requirement="推荐两个相关函数，给出签名和用途。",
    ),
}
LAST_TEST = "from solution import last_or_none\n\ndef test_empty(): assert last_or_none([]) is None\ndef test_last(): assert last_or_none([1,2])==2\n"
