# CodePilot 1.0.1 工程验收方法

## 如何复核

1. 按 [README](../README.md) 从锁文件安装依赖，运行 Python 和 Node 测试并构建 VSIX。没有显式启用 Docker 时，容器集成用例跳过。普通测试不发起模型请求。
2. 在新的 VS Code 配置目录安装生成的 VSIX，测试首次配置、重启及命令注册。使用临时配置进行测试，避免覆盖日常环境。
3. 检查固定测试摘要。仅当测试、受测文件和依赖均匹配时，才把此前的通过记录视为当前结果。使用独立 Docker 验证不调用模型。
4. 在原工程下运行 `.venv\Scripts\python.exe scripts/package-source.py --release`，解压至独立目录，按 README 从头构建。回到原工程，运行 `.venv\Scripts\python.exe scripts/verify-release.py <重建的VSIX路径>` 核对 MANIFEST.json 及两个 VSIX 的全部条目内容，忽略 ZIP 时间戳。

### 可选的 Windows 集成检查

需要现有 VS Code、WSL2 Ubuntu 中的 Docker 镜像及 Playwright 和 Chrome。先完成基础构建，再在项目根目录执行。下面使用一次性测试目录，已有冻结记录时停止。

```powershell
$env:CODEPILOT_VSCODE_PATH="$env:LOCALAPPDATA\Programs\Microsoft VS Code\Code.exe"
$env:CODEPILOT_DOCKER_WSL_DISTRO='Ubuntu'
$env:CODEPILOT_DOCKER_TESTS='1'
.venv\Scripts\python.exe -m pytest -q --junitxml=artifacts/backend-tests-1.0.1.xml
node extension/test/run-host.cjs
# CODEPILOT_PLAYWRIGHT 指向本机 Playwright 模块，CODEPILOT_CHROME 可覆盖浏览器路径
node scripts/ui-check.cjs
$stage="$PWD\build\release-1.0.1"
$vsix="$PWD\artifacts\course-codepilot-1.0.1.vsix"
.venv\Scripts\python.exe -m zipfile -e $vsix "$stage\unpacked"
$env:CODEPILOT_SETUP_TEST_HOME="$stage\fresh"
node extension/test/managed.cjs "$stage\unpacked\extension\out" --prepare
code --user-data-dir "$stage\profile" --extensions-dir "$stage\extensions" --install-extension $vsix
.venv\Scripts\python.exe -m evaluation.release_offline fixtures
.venv\Scripts\python.exe -m evaluation.release_feature
.venv\Scripts\python.exe -m evaluation.release_offline audit
.venv\Scripts\python.exe -m evaluation.release_offline preflight
```

这些命令不访问模型服务。依赖安装可能需要联网。确保本机 8765 端口空闲。隔离宿主使用临时测试值检查密钥存储、重启与移除，九个操作使用固定响应。Java 补全由命令触发，通过回执核对提供器请求，其他八项核对结果事件。此检查不替代人工检视模型输出质量。

## 1.0.1 测试生成定向复核

从 1.0.0 存档恢复 W01 停车计费、W02 电池回收、W03 单车计价的候选实现、规则和依赖。先用存档测试检查告警行，核对新旧请求的用户消息摘要相同，固定测试不发给模型。仅改变测试生成指令，每项使用 DeepSeek Flash 生成一次测试，合计上限 3 次、0.10 元。不开启反馈修复，也不挑选多次生成中的最好结果。

每份新测试使用同一 SHA256，在 Docker 内分别验证候选实现、独立参考实现、仅主文件有错、仅依赖有错和两处都有错的版本。前两项应通过，后三项应由断言检出缺陷。导入失败、收集错误和超时不计为检出。候选实现还需独立通过原固定验收文件。三个样本已用于定位故障，结果只反映这些样本的回归情况。发布包不含历史私有请求或可复用的付费授权。

## 1.0.0 独立样本与评价规则

所有题目、参考实现和错误实现见 [release_cases.py](../evaluation/release_cases.py)。本批样例在本轮开发结束后新建。与 0.5.1 的 45 题和参与过调试的旧项目分表。均为小型合成工程，单轮观察不代表任意真实工程的成功率。

| 分组 | 操作 | 判据 |
| --- | --- | --- |
| G01–06、R01–06 | 生成与缺陷修复各 6 题。首次不给参考答案、测试或失败日志 | 首次通过数与最终通过数分开。原断言不变，失败后最多反馈两轮，目标最终至少 11/12 |
| P01–04 | 相同主文件、需求和正确依赖。A 只发主文件，B 自动选择，C 人工指定依赖和规则。独立对话，每组仅一次请求 | 三组使用同一组外部断言，只有主文件允许改变。自动组目标至少 3/4。两个文件均被检索到时 B、C 可能使用相同上下文 |
| W01–03 | 三个新项目的主文件和依赖同时出错。审查、生成测试、验证、必要时修复、文档。第一个项目额外评估一次智能规划，再按预定计划执行 | 三项均应完成流程并通过原固定测试。单独记录新增测试、依赖修改、实际计划和修复次数 |
| F01–09 | 隔离 VS Code 宿主，Go 生成、Java 补全、JavaScript 解释、C++ 审查、Python 测试、Java 文档、Python 修复、Rust 命名、JavaScript 函数建议 | 检查请求与显示，Python 另用容器检查，其他语言仅静态审阅。不得自动写回源文件 |

参考实现和故障副本单独跑容器，W 组额外运行只改一处的两个中间版本。它们只校验测试是否有效。单文件修复阶段允许使用原测试和失败日志，项目固定验收的断言正文不发给模型。测试摘要采用 SHA256。

## 1.0.0 实验边界

仅使用 DeepSeek Flash 的非思考 JSON 输出，温度 0.2。实验上游使用单次非流式请求以取得完整用量，插件接收本地服务结果。G/R 和 P/W 由后端驱动，项目候选来自已安装 VSIX。流式预览另以模拟服务测试。Python 执行限 Docker 容器，未授权文件必须始终只读。

本轮固定 36 个观察单元，正常完成预计 43 至 73 次请求。先试 G01、R01、P01-B，试跑计入总数，不另发一轮。试跑若触发修复也计入各题上限。台账在发送前预留费用，估算输入按请求的 UTF-8 字节数加 1024 计，输出按最大长度计，结算时扣减保守的未命中价。仅限北京时间 2026-12-29 空闲时段，进入高峰前 3 分钟停发。总预算 1 元，其中 0.10 元留作余量。用量未知、连接异常、超限或冻结文件变化会暂停。按[官方价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)核算，最终以服务商账单为准。

未通过的样本与已通过的样本一起保留。隐私、写回、重复收费等阻断性问题需先解决。发布页只包含汇总、脱敏明细及校验值，不附密钥、个人目录、原始响应或本机数据库。
