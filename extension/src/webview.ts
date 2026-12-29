import * as vscode from 'vscode';
import { randomBytes } from 'crypto';

export function html(view: vscode.Webview, extension: vscode.Uri): string {
  const nonce = randomBytes(18).toString('base64');
  const script = view.asWebviewUri(vscode.Uri.joinPath(extension, 'media', 'main.js'));
  const controls = view.asWebviewUri(vscode.Uri.joinPath(extension, 'media', 'controls.js'));
  const project = view.asWebviewUri(vscode.Uri.joinPath(extension, 'media', 'project.js'));
  const workflow = view.asWebviewUri(vscode.Uri.joinPath(extension, 'media', 'workflow.js'));
  const render = view.asWebviewUri(vscode.Uri.joinPath(extension, 'media', 'render.js'));
  const style = view.asWebviewUri(vscode.Uri.joinPath(extension, 'media', 'style.css'));
  return `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src ${view.cspSource}; script-src 'nonce-${nonce}';">
  <link href="${style}" rel="stylesheet"><title>CodePilot</title></head><body>
  <header>
    <button id="health" title="连接与用量">正在连接…</button>
    <button id="history" aria-expanded="false" aria-controls="historyPanel" title="历史对话" aria-label="历史对话"><svg viewBox="0 0 24 24"><path d="M3 11a9 9 0 1 1 3 7M3 4v7h7M12 7v5l3 2"/></svg></button>
    <button id="reset" title="开始新对话" aria-label="新对话">＋</button>
    <button id="settings" title="更多设置" aria-label="更多设置">···</button>
  </header>
  <div id="budgetAlert" class="hint" role="button" tabindex="0" hidden></div>
  <aside id="drawer" hidden>
    <div class="row drawerHead"><h2 id="drawerTitle"></h2><button id="closeDrawer" aria-label="关闭">✕</button></div>
    <div id="drawerBody"></div>
  </aside>
  <section id="offline" hidden>
    <div id="onboarding" hidden>
      <span class="brand" aria-hidden="true">&lt;/&gt;</span>
      <h1>欢迎使用 CodePilot</h1>
      <p>直接在编辑器里生成、审查和改进代码。</p>
      <ol class="steps">
        <li><strong>准备本机环境</strong><p>需要 Python 3.11 或更高版本。首次使用会联网下载依赖，保存在扩展专用目录。</p></li>
        <li><strong>连接 DeepSeek</strong><p>在 VS Code 密钥输入框填写自己的 API Key。主动请求会发送所用代码并可能产生费用。</p></li>
        <li><strong>按需准备测试环境</strong><p>只有执行 Python 测试需要 Docker，可在连接面板稍后准备。</p></li>
      </ol>
    </div>
    <div id="offlineMessage"></div>
    <button id="reconnect" class="primary" hidden>重新连接</button>
    <div class="actions"><button id="setup" class="primary">准备本机后端</button>
      <details id="advanced"><summary>已有工程</summary><div class="actions">
        <button id="startBackend">启动一次</button><button id="configureBackend">按需启动</button>
      </div></details></div>
  </section>
  <section id="historyPanel" aria-label="历史对话" hidden>
    <input id="search" type="search" placeholder="搜索最近对话" aria-label="搜索最近对话">
    <div id="historyList"></div>
  </section>
  <main id="chat">
    <section id="projectContext" hidden></section>
    <section id="workflow" hidden></section>
    <section id="welcome">
      <span class="brand" aria-hidden="true"><svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M7 7 2 12l5 5M17 7l5 5-5 5M14 3l-4 18"/></svg></span>
      <h1 id="greeting">从代码开始</h1>
      <p id="welcomeHint">选中代码使用上方快捷操作，或输入需求。</p>
      <div id="quick" role="group" aria-label="处理选区" hidden>
        <button data-task="explain">解释</button><button data-task="review">审查</button>
        <button data-task="tests">测试</button><button data-task="fix">修复</button>
        <button id="quickMore" title="更多任务" aria-label="更多任务">···</button>
      </div>
      <div class="hint promptHint">也可以这样问</div>
      <button class="example">检查是否漏掉了边界情况</button>
      <button class="example">审查代码，写测试并验证，失败时修复</button>
    </section>
    <section id="stream" hidden>
      <div class="question" id="streamQuestion"></div>
      <div class="row heading"><h2 id="streamTitle"></h2><span class="pulse">正在生成</span></div>
      <pre id="streamText"></pre>
      <pre id="streamCode" class="snippet"></pre>
    </section>
    <section id="resultSection" hidden>
      <div id="earlier"></div>
      <div id="question" class="question"></div>
      <div class="row heading"><h2 id="title"></h2><span id="verification"></span></div>
      <div id="issues"></div>
      <div id="conclusion"></div>
      <div id="compactDiff"></div>
      <div class="actions" id="resultActions">
        <button id="preview" class="primary">查看差异</button><button id="apply">应用到原位置</button>
        <button id="nextTest" hidden>生成测试并验证</button>
        <button id="nextReview" hidden>继续审查</button>
        <button id="copyText" hidden>复制文档</button><button id="saveDoc" hidden>另存文档</button>
        <button id="resultMore" aria-label="更多结果操作">···</button>
      </div>
      <div class="actions" id="secondary" hidden><button id="newFile">打开为新文件</button><button id="save">另存</button></div>
      <details id="explanationBox"><summary>详细说明</summary>
      <div class="prose" id="explanation"></div>
      </details>
      <details id="codeBox"><summary>完整代码</summary>
        <div class="row codeBar"><span id="codeLanguage"></span><button id="copy">复制代码</button></div>
        <pre id="code" class="snippet" tabindex="0"></pre>
      </details>
      <div id="meta" class="hint"></div>
      <details id="pythonValidation">
        <summary>Python 测试验证与修复</summary>
        <p class="hint">在 Docker 中运行。用 from solution import 导入函数。修复最多两轮，测试保持不变。</p>
        <textarea aria-label="pytest 测试代码" id="testCode" rows="6" placeholder="from solution import binary_search&#10;&#10;def test_last():&#10;    assert binary_search([1,3,5], 5) == 2"></textarea>
        <div class="actions">
          <button id="verify">执行测试</button><button id="repair" class="primary">验证并修复</button>
        </div>
        <div id="repairDiffs" class="actions"></div><pre id="validation"></pre>
        <button id="buildImage" hidden>准备 Docker 测试镜像</button>
      </details>
    </section>
  </main>
  <footer>
    <div id="status" role="status" aria-live="polite"></div><div id="recovery"></div>
    <div id="options" hidden>
      <div class="row"><label for="language">目标语言</label>
        <select id="language" aria-label="目标语言"><option value="auto">自动识别</option><option value="custom">自定义语言…</option></select>
      </div>
      <input type="text" id="customLanguage" maxlength="64" placeholder="语言名称或标识，如 Zig、Solidity" aria-label="自定义目标语言" hidden>
      <div class="row"><label for="mode">组合任务</label>
        <select id="mode" aria-label="多任务执行方式">
          <option value="plan">计划确认</option><option value="step">逐步确认</option><option value="auto">自动执行</option>
        </select>
      </div>
    </div>
    <div id="extras" hidden>
      <div class="actions"><button id="projectOpen">项目上下文</button><button id="mention">@ 引用文件</button></div>
      <label><input type="checkbox" id="useContext">附带光标附近代码与相关文件</label>
      <div class="actions"><button id="addContext">选择文件</button><button id="clearContext">清空</button><span id="contextCount">0 个文件</span></div>
      <textarea id="errorLog" aria-label="错误日志" rows="3" placeholder="粘贴报错信息，自动模式将执行修复"></textarea>
    </div>
    <div class="composer">
      <div id="scopeBox"><span id="scopeText"></span>
        <select id="scope" aria-label="代码范围" title="选择本次使用的代码范围">
          <option value="auto">自动范围</option><option value="selection">当前选区</option>
          <option value="function">当前函数</option><option value="file">当前文件</option>
          <option value="cursor">光标插入</option><option value="previous">上一版代码</option>
        </select>
      </div>
      <input type="checkbox" id="follow" hidden>
      <textarea id="requirement" aria-label="输入问题" maxlength="8000" rows="3" placeholder="描述需求，Enter 发送，Shift + Enter 换行"></textarea>
      <div class="row toolbar"><button id="more" title="附件与日志" aria-label="附件与日志" aria-controls="extras" aria-expanded="false">＋</button><select id="task" aria-label="处理方式">
        <option value="auto">自动</option><option value="workflow">制定任务计划</option><option value="generate">生成代码</option><option value="explain">解释代码</option><option value="review">审查与优化</option>
        <option value="tests">生成单元测试</option><option value="docs">生成 API 文档</option><option value="fix">诊断与修复</option>
        <option value="naming">命名建议</option><option value="suggest">函数建议</option></select>
        <button id="tune" title="语言与执行方式" aria-label="语言与执行方式">选项</button>
        <button id="run" class="primary">发送 ↑</button><button id="cancel" hidden>取消</button>
      </div>
    </div>
    <div class="hint disclosure"><span id="privacy"></span> <button id="inspect">预览</button></div>
  </footer>
  <script nonce="${nonce}" src="${render}"></script>
  <script nonce="${nonce}" src="${project}"></script>
  <script nonce="${nonce}" src="${workflow}"></script>
  <script nonce="${nonce}" src="${controls}"></script>
  <script nonce="${nonce}" src="${script}"></script></body></html>`;
}

export function planHtml(view: vscode.Webview, extension: vscode.Uri): string {
  const nonce=randomBytes(18).toString('base64');
  const file=(name:string)=>view.asWebviewUri(vscode.Uri.joinPath(extension,'media',name));
  return `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src ${view.cspSource}; script-src 'nonce-${nonce}';">
    <link href="${file('style.css')}" rel="stylesheet"><title>CodePilot 任务计划</title>
    </head><body class="wide"><main id="chat"><section id="workflow"></section></main>
    <footer><div id="status" role="status"></div></footer>
    <script nonce="${nonce}" src="${file('render.js')}"></script>
    <script nonce="${nonce}" src="${file('workflow.js')}"></script></body></html>`;
}

export function projectHtml(view:vscode.Webview,extension:vscode.Uri){
  const nonce=randomBytes(18).toString('base64');
  const file=(name:string)=>view.asWebviewUri(vscode.Uri.joinPath(extension,'media',name));
  return `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src ${view.cspSource}; script-src 'nonce-${nonce}'">
    <link rel="stylesheet" href="${file('style.css')}"><title>CodePilot 项目上下文</title></head>
    <body class="projectWide"><main id="chat"><section id="projectContext"></section></main>
    <footer><button id="discardProject">取消</button><button class="primary" id="run">使用此范围并返回侧栏</button></footer>
    <script nonce="${nonce}" src="${file('project.js')}"></script></body></html>`;
}
