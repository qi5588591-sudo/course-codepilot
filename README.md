# CodePilot 面向开发者的智能代码生成与辅助工具

智能应用系统课程设计第 32 题。以 VS Code 为入口，Python 后端调用云模型，支持开放语言标识的代码生成和辅助功能，并对 Python 实现测试验证及最多两轮自动修复。

[上手指南](docs/QUICKSTART.md) · [示例项目](examples/shop/README.md) · [工程验收](docs/RELEASE.md) · [版本记录](CHANGELOG.md)

## 从代码审查到验证

在编辑器选中一个函数，点击“审查”。如果还希望生成测试并修复，可以一次写出完整目标。先读本地草案，确认后再执行。运行测试需要 Docker。自动补全和每日费用限制均默认关闭。

| 审查定位到选区行号 | 计划区分模型调用和本地验证 |
| --- | --- |
| ![审查与局部差异](docs/images/review-v1.png) | ![组合任务及请求上限](docs/images/plan-v1.png) |

上图为本地 Webview 使用模拟数据的界面示例。

```mermaid
flowchart LR
  E[VS Code 选区与用户需求] --> P[本地识别与发送预览]
  P -->|确认范围| B[Python 后端]
  B -->|授权的代码和上下文| M[模型服务]
  M -->|候选实现| B
  B -->|锁定测试| D[Docker 验证 Python]
  D -->|失败反馈 最多两轮| B
  B --> R[差异与验证结果]
  R -->|确认并校验文件版本| E
```

## 首次使用

1. 在 VS Code 1.90+ 的扩展页点右上角菜单，选择“从 VSIX 安装”，打开 `course-codepilot-1.0.1.vsix`。升级后如果看见旧版界面，先保存工作再运行“开发人员: 重新加载窗口”。
2. 打开自己信任的工程，点击活动栏的 CodePilot 图标。选择“开始配置”。电脑需要 Python 3.11+（含 venv 和 pip），推荐 Python 3.12 或 3.13。确认后，插件会在自己的用户数据目录中创建独立环境，从 PyPI 下载固定版本的依赖。无需下载源码或安装 Node。
3. 在 VS Code 的密钥输入框填写自己的 DeepSeek API Key。密钥存入 VS Code SecretStorage。可先跳过，以后用命令“CodePilot: 准备本机后端与配置模型”更新或移除密钥。内置模式使用 DeepSeek Flash。主动发起请求才会把所用代码和问题交给模型，可能产生费用。
4. 选择一段代码，右键打开“CodePilot 智能助手”，或在侧栏直接输入需求。Enter 发送，Shift + Enter 换行。输入“用 Rust 实现二分查找”可指定语言。名单外的语言用“自定义语言…”输入简短标识，如 `my-dsl`。
5. 代码生成、解释、审查等功能不需要 Docker。仅在执行 Python 测试时需要可用的 Docker Linux 容器环境。安装好 Docker 后，按 Ctrl+Shift+P 运行“CodePilot: 准备 Python 测试镜像”。确认后才会下载和构建镜像。

打开助手时，插件优先复用已启动的本机服务。内置后端按需启动，默认只监听 `127.0.0.1:8765`。启动它的扩展宿主退出后，内置进程随之退出。不会设置系统开机自启。端口冲突时请核对占用者。插件不会停止其他程序。

## 独立部署与开发

源码部署可保留自己的 SQLite 历史、模型配置和 WSL2 设置。VSIX 在构建后的 `artifacts/` 目录。插件开发另需 Node 22+ 和 pnpm。

1. 新机器首次使用时准备模型配置。已有本地配置请直接启动。
2. Windows PowerShell 在工程根目录运行：

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install --index-url https://pypi.org/simple -r requirements.lock.txt
if (-not (Test-Path -LiteralPath .env)) { Copy-Item .env.example .env }
# 初次安装时在本机编辑 .env 并保存，切勿提交密钥
.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
```

也可以使用 `powershell -ExecutionPolicy Bypass -File scripts/start.ps1` 自动准备环境并启动。
模型接口采用常见的 `POST /chat/completions` 协议，API_BASE 填到 `/v1` 等基础路径，不能再包含 `/chat/completions`。
DeepSeek 示例见[官方接入说明](https://api-docs.deepseek.com/zh-cn/)。将 `CODEPILOT_API_BASE` 设为
`https://api.deepseek.com`，`CODEPILOT_MODEL` 设为 `deepseek-flash`，密钥只填入本机的 `CODEPILOT_API_KEY`。
后端对该域名使用非思考模式和 JSON 输出。可选 `CODEPILOT_MAX_TOKENS=1024` 限制单次输出，过长会提示截断。
改配置后重启服务。模型调用按用量计费，[官方价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)随时段变化。

3. VS Code 扩展页右上角菜单选择“从 VSIX 安装”，选取 `artifacts/course-codepilot-1.0.1.vsix`。
4. 在活动栏打开 CodePilot，保存一个 `.py` 文件，选中函数并右键使用 CodePilot，或在底部输入需求按 Enter。
5. API 健康检查：`http://127.0.0.1:8765/health`，交互文档：`http://127.0.0.1:8765/docs`。

**未填写 API 时后端仍能启动，生成请求会明确提示尚未配置。没有内置密钥或模拟的生成结果。**

## 功能与操作

| 功能 | 入口与行为 |
|---|---|
| 自然语言生成 | 直接输入需求，支持指定目标语言并预览生成结果 |
| 语言支持 | 保留 Python、Java、JavaScript、C++，也支持 C、Go、Rust、TypeScript 等 VS Code 语言和自定义标识。可在需求中指定常见目标语言。跨语言转换只可另存或新建 |
| 补全 | 命令面板执行 CodePilot: 请求代码补全；可选开启自动补全 |
| 解释、审查、命名、函数建议 | 右键处理选中代码。侧栏无选区时优先定位当前函数，自动发送全文前确认 |
| 单元测试 | Python 使用 pytest，单文件从 `solution` 导入，项目使用真实模块名；其他语言按对应习惯生成 |
| 文档 | 生成 Markdown API 文档，可打开或保存为 .md |
| 错误诊断 | 选中代码，输入错误日志并选择诊断与修复 |
| Python 验证修复 | 在结果区填写 pytest 测试，执行测试或验证并修复 |
| 历史 | 本机 SQLite 按对话分组，打开旧记录可追问或另存 |

代码修改先用“查看差异”检查，再点击“应用到原位置”。无选区时，生成新代码默认插入光标位置。审查与修复只替换发送时确定的范围。跨语言结果请另存。
测试与文档请打开为新文件，避免替换源函数。若原文件已变化，禁止应用旧结果，需重新生成。

快捷操作从编辑器开始新对话。跟进模型给出的实现时，在范围标签选择“上一版代码”并输入问题。追问会发送当前实现及最近四轮的部分问答。选择新位置会退出追问。自动模式基于本机词语规则，含糊或多目标的指令可能误判，可手动指定任务。
默认不附加前后文。普通模式展开“附件与日志”可主动提供光标前后代码、Python 符号摘要和最多 4 个相关文件，每个最多 12000 字符。
手填的错误日志仅随“诊断与修复”任务提交。行内补全是独立命令，需要光标附近代码。

生成时先预览，收到完整且通过结构校验的结果后才开放复制和写回。问题卡中的行号相对于提交的代码。高亮使用本地词法规则，Markdown 支持常用标题、列表、粗体、行内代码和代码块。历史搜索范围为最近 30 组对话的标题和末次请求。服务商不支持流式接口时可关闭 `codepilot.streaming`，插件不会自动重发收费请求。

## Python 测试与修复

生成测试时，CodePilot 会检查是否引用了候选实现新增的名称，或断言了需求中没有明确约定的异常。发现疑点后会标出测试行号，保留断言供你核对。多步计划有固定验收文件时继续按原文件验证。没有固定验收文件时，自动验证和修复会暂停。点“已审阅，运行本地验证”只执行 Docker 测试，后续模型修复需另行继续。检查有可能漏报或误报，建议保留独立验收用例。

使用 Docker Desktop 的 Linux containers 或 WSL2 中的 Docker Engine。以下构建方式二选一。

```powershell
# 使用原生 Docker CLI
powershell -ExecutionPolicy Bypass -File scripts/build-sandbox.ps1
# 或使用 WSL2，并在 .env 中设置 CODEPILOT_DOCKER_WSL_DISTRO=Ubuntu
powershell -ExecutionPolicy Bypass -File scripts/build-sandbox.ps1 -WslDistro Ubuntu
```

生成测试后可以直接验证原选中函数。也可对生成代码粘贴独立测试后执行。
普通模式需提交可独立导入的 Python 代码。项目模式使用完整 Python 主文件，主动选择要加入容器的依赖模块和固定验收测试。验证不会挂载整个工程或自动安装依赖。
单文件模式下，被测代码位于容器 `solution.py`，测试位于 `test_solution.py`，示例：

```python
from solution import binary_search

def test_last_element():
    assert binary_search([1, 3, 5], 5) == 2
```

容器禁网、限制内存/CPU/进程数，以非 root 身份运行，根文件系统只读；代码通过 stdin 传入，未挂载宿主目录。
默认超时 15 秒，最多并行 2 个执行任务。未安装 Docker 或镜像不存在时返回未验证，不会在宿主 Python 中执行模型代码。
首版支持标准库与镜像中的 pytest，第三方依赖需显式维护专用镜像。

自动修复只替换实现代码，保留提交的测试文本与 SHA256，最多两轮。验证期间锁定测试框，编辑测试后清空旧结果。
WSL 方式以发行版内的 root 身份调用 Docker CLI，容器内仍以 UID 65534 运行。

## 开发与检查

```powershell
New-Item -ItemType Directory -Force -Path artifacts | Out-Null
.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.venv\Scripts\python.exe -m pytest -q --junitxml=artifacts/backend-tests-1.0.1.xml
cd extension
pnpm install --frozen-lockfile
pnpm run compile
pnpm test
cd ..
node scripts/package-extension.cjs
```

可选安装测试需先打包并确保本机 8765 端口空闲。运行 `node extension/test/managed.cjs extension/out --prepare` 会创建隔离测试环境、从 PyPI 安装依赖并用本机模拟服务检查启动与流式传输。

插件 F5 配置位于 `extension/.vscode`。也可以打开 extension 目录并执行上面的构建命令。
真实 Docker 集成测试需在进程环境中设置 `CODEPILOT_DOCKER_TESTS=1`。WSL 路径另设
`CODEPILOT_DOCKER_WSL_DISTRO=Ubuntu`。具体命令见[本机试用](docs/QUICKSTART.md)。
安装包的打包过程不依赖发布账户，不会发布到 Marketplace。

## 验收与发布

[验收方法](docs/RELEASE.md)区分模拟模型、真实容器参考样例和云端模型实验。工程测试不需要 API 密钥。实验工具的真实请求会收费，默认检查和打包均不会运行它们。

从仓库根目录运行 `.venv\Scripts\python.exe scripts/package-source.py --release` 生成带 MANIFEST.json 的版本化源码包。VSIX 位于构建目录 `artifacts/`，与源码 ZIP 分开发放。使用发布包时可直接安装 VSIX，无需配置开发工具。

[开源参考与原创实现记录](THIRD_PARTY_NOTICES.md) · [MIT 许可证](LICENSE)
