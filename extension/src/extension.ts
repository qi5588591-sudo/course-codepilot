import * as vscode from 'vscode';
import { join } from 'node:path';
import { prepare, pythonLocation, installed, buildImage } from './setup';
import { randomUUID } from 'crypto';
import { PlanController, closed } from './plans';
import { ReviewDiagnostics } from './diagnostics';
import { html, projectHtml } from './webview';
import { BackendManager, checkedBackend, localUrl, NeedsSetup, readStream } from './backend';
import { displayLanguage, fileExtension, languageOptions, languageFor, modelText, shouldSendFile, taskNames, validSource } from './core';

import {ProjectSession, Snapshot} from './project';
import {needsProjectPreview,resolveScope} from './scope';
import {sensitive} from './projectCore';
type ContextFile = { path: string; content: string };
const statuses: Record<string, string> = { passed: '测试通过', failed: '测试失败', syntax_error: '语法错误',
  timeout: '执行超时', unavailable: '执行环境不可用，未验证', no_tests: '缺少有效测试，未验证', error: '执行失败，未验证' };

export function backendUrl(): string {
  const raw = vscode.workspace.getConfiguration('codepilot').get<string>('backendUrl', 'http://127.0.0.1:8765');
  const url = new URL(raw);
  if (!['http:', 'https:'].includes(url.protocol)) throw new Error('后端地址必须是 HTTP 或 HTTPS');
  if (url.protocol !== 'https:' && !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) throw new Error('远程后端请使用 HTTPS');
  return raw.replace(/\/$/, '');
}

async function api(context: vscode.ExtensionContext, path: string, body?: unknown, signal?: AbortSignal, preview?:(value:any)=>void): Promise<any> {
  const token = await context.secrets.get('backendToken');
  const timeout = vscode.workspace.getConfiguration('codepilot').get<number>('requestTimeoutSeconds', 120);
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal?.addEventListener('abort', abort);
  if (signal?.aborted) controller.abort();
  const timer = setTimeout(abort, timeout * 1000);
  try {
    const response = await fetch(backendUrl() + path, { method: body === undefined ? 'GET' : 'POST',
      headers: { 'Content-Type': 'application/json', ...(token ? {Authorization: `Bearer ${token}`} : {}) },
      body: body === undefined ? undefined : JSON.stringify(body), signal: controller.signal });
    if (response.ok && preview) return await readStream(response,preview);
    const result: any = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : `请求失败 HTTP ${response.status}，请检查输入长度与格式`);
    return result;
  } finally { clearTimeout(timer); signal?.removeEventListener('abort', abort); }
}

type Turn = {requirement:string; result:any};
const threadKey = () => randomUUID().replace(/-/g,'');

function capture(): Snapshot | undefined {
  const editor = vscode.window.activeTextEditor;
  if (!editor || editor.document.uri.scheme !== 'file') return undefined;
  const doc = editor.document;
  if (!shouldSendFile(doc.uri.fsPath)) throw new Error('凭据文件不能作为输入，请切到源代码文件');
  if (!languageFor(doc.languageId)) return undefined;
  const text = doc.getText();
  const range = editor.selection.isEmpty ? new vscode.Range(doc.positionAt(0),doc.positionAt(text.length)) : editor.selection;
  return {uri:doc.uri,version:doc.version,range,fullText:text,code:doc.getText(range),
    language:doc.languageId,position:doc.offsetAt(editor.selection.active),selection:!editor.selection.isEmpty};
}

function fromHistory(row:any) {
  if (row.final_code === undefined) return row;
  return {id:row.id,code:row.final_code,task:'fix',language:'python',model:row.model,
    usage:row.usage,verification:statuses[row.status],explanation:roundLog(row)};
}
function validationLog(v:any) {
  return v.output+'\n测试 SHA256: '+v.tests_sha256+(v.inputs_sha256?'\n输入 SHA256: '+v.inputs_sha256:'');
}
function roundLog(response:any) {
  return response.rounds.map((r:any)=>'第 '+r.round+' 轮 · '+statuses[r.validation.status]+'\n'+
    validationLog(r.validation)+'\n'+(r.explanation||'')).join('\n\n')+
    (response.repair_error ? '\n修复中断：'+response.repair_error : '');
}
function implementation(result:any) {
  return ['generate','fix','review'].includes(result.task) && !!result.code;
}

class AssistantView implements vscode.WebviewViewProvider {
  readonly backend=new BackendManager();
  private readonly plans:PlanController;
  private readonly diagnostics:ReviewDiagnostics;
  private planSource?:Snapshot;
  private planCode='';
  private planFollow=false;
  private view?: vscode.WebviewView;
  private controller?: AbortController;
  private activeSignal() { return this.controller?.signal; }
  private source?: Snapshot;
  private result: any;
  private thread = threadKey();
  private turns: Turn[] = [];
  private candidate = '';
  private candidateLanguage?:string;
  private contextFiles: ContextFile[] = [];
  private projectDraft?:ProjectSession;
  private projectRun?:ProjectSession;
  private pins:vscode.Uri[]=[];
  private projectBusy=false;
  private projectPanel?:vscode.WebviewPanel;
  private expandProject(form:any){
    const draft=this.projectDraft;
    if(!draft||draft.state().id!==form?.id)throw Error('项目范围已失效，请重新预览');
    if(this.projectPanel){this.projectPanel.reveal(vscode.ViewColumn.Beside);return;}
    const panel=vscode.window.createWebviewPanel('codepilot.project','CodePilot · 项目上下文',vscode.ViewColumn.Beside,{
      enableScripts:true,retainContextWhenHidden:true,localResourceRoots:[vscode.Uri.joinPath(this.context.extensionUri,'media')]});
    this.projectPanel=panel;
    const context={type:'projectContext',project:draft.state(),endpoint:new URL(backendUrl()).origin};
    panel.onDidDispose(()=>{
      if(this.projectPanel===panel){this.projectPanel=undefined;this.send({type:'busy',value:!!this.controller});}
    });
    panel.webview.onDidReceiveMessage(m=>{
      if(this.projectPanel!==panel||this.projectDraft!==draft)return;
      if(m.action==='projectReady')void panel.webview.postMessage({...context,restore:form});
      if(m.action==='projectLocate')void draft.jump(m.path,m.line).catch(e=>vscode.window.showErrorMessage(e.message));
      if(m.action==='discardProject')panel.dispose();
      if(m.action==='acceptProject'&&m.form?.id===form.id){
        this.send({...context,restore:m.form});
        panel.dispose();
        void vscode.commands.executeCommand('codepilot.assistant.focus');
      }
    });
    this.send({type:'busy',value:true});
    panel.webview.html=projectHtml(panel.webview,this.context.extensionUri);
  }
  private selectionResult?:any;
  private applying=false;
  private appliedProject?:ProjectSession;
  private appliedSource?:vscode.Uri;
  private async approveFile(file:string, lines:number, chars:number){
    return await vscode.window.showInformationMessage('发送 '+file+' 的完整内容？',{
      modal:true,detail:'第 1–'+lines+' 行，共 '+chars+' 个字符。将提交至当前后端，执行时会发给模型。可取消后选择更小范围。'
    },'确认发送全文')==='确认发送全文';
  }
  private previews = new Map<string, string>();
  private ready = false;
  private pending: any[] = [];
  constructor(private context: vscode.ExtensionContext) {
    this.plans=new PlanController(context,(url,body,signal,preview)=>api(this.context,url,body,signal,preview),
      data=>this.send(data),data=>this.handle(data));
    this.diagnostics=new ReviewDiagnostics(context,()=>{
      this.source=undefined;this.send({type:'applied'});
      this.send({type:'status',text:'已修改这一处，可撤销。要继续处理，请重新审查。'});
    });
    context.subscriptions.push(this.plans,vscode.commands.registerCommand('codepilot.plan',()=>this.plans.expand()));
    context.subscriptions.push(vscode.workspace.registerTextDocumentContentProvider('codepilot-preview', {
      provideTextDocumentContent: uri => this.previews.get(uri.toString()) || ''
    }),vscode.window.onDidChangeActiveTextEditor(()=>this.editorInfo()),
      vscode.window.onDidChangeTextEditorSelection(e=>{
        if(e.textEditor===vscode.window.activeTextEditor)this.editorInfo();
      }),vscode.workspace.onDidChangeTextDocument(e=>{
        if(e.document===vscode.window.activeTextEditor?.document)this.editorInfo();
        const uri=e.document.uri;
        if(this.applying||!e.contentChanges.length)return;
        const active=this.plans.current;
        const relevant=active?.project?(this.projectRun||this.appliedProject)?.includes(uri):
          (active?this.planSource?.uri:this.source?.uri||this.appliedSource)?.toString()===uri.toString();
        if(relevant){
          this.selectionResult=undefined;
          this.send({type:'sourceStale',id:active?.id});
        }
      }));
  }
  resolveWebviewView(view: vscode.WebviewView) {
    this.view = view;
    this.ready = false;
    view.webview.options = { enableScripts:true,localResourceRoots:[vscode.Uri.joinPath(this.context.extensionUri,'media')] };
    view.webview.onDidReceiveMessage(message=>{void this.handle(message);},undefined,this.context.subscriptions);
    view.onDidDispose(()=>{
      if(this.view===view){if(closed(this.plans.current))this.controller?.abort();this.view=undefined;this.ready=false;this.pending=[];}
    },undefined,this.context.subscriptions);
    view.webview.html = html(view.webview,this.context.extensionUri);
  }
  private send(message:any) {
    this.plans.relay(message);
    if(this.ready && this.view) void this.view.webview.postMessage(message);
    else if(this.view && message.type!=='editor')this.pending.push(message);
  }
  private editorInfo() {
    if(!this.view)return;
    const ed=vscode.window.activeTextEditor;
    const valid=ed && ed.document.uri.scheme==='file' && shouldSendFile(ed.document.uri.fsPath);
    const lang=valid && languageFor(ed.document.languageId);
    if(!ed || !lang){this.send({type:'editor',language:'',file:'',range:'未关联代码文件'});return;}
    const {start,end,isEmpty}=ed.selection;
    const last=end.character===0 && end.line>start.line?end.line:end.line+1;
    const symbol=isEmpty?undefined:/^\s*(?:async\s+)?(?:def|function|fn|func)\s+([\w$]+)/.exec(ed.document.lineAt(start.line).text)?.[1];
    this.send({type:'editor',file:ed.document.uri.path.split('/').pop(),language:lang,selected:!isEmpty,symbol,
      key:[ed.document.uri.toString(),ed.document.version,start.line,start.character,end.line,end.character].join('|'),
      range:isEmpty?'未选中 · 第 '+(start.line+1)+' 行':'选中第 '+(start.line+1)+(last>start.line+1?'–'+last:'')+' 行'});
  }
  async open(task?:string) {
    const quick=task && task!=='generate';
    // Capture before shifting focus to the side bar, even on the first activation.
    let source: Snapshot|undefined;
    try { if(quick)source=capture(); }
    catch(e:any){void vscode.window.showWarningMessage(e.message);return;}
    await vscode.commands.executeCommand('codepilot.assistant.focus');
    if(!task)return;
    if(!quick || !source?.selection){
      this.send({type:'task',task});
      if(quick)this.send({type:'status',text:'请选择代码，或在侧栏确认使用当前文件'});
      return;
    }
    await this.handle({action:'run',task,language:'auto',quick:true,useContext:false},source);
  }
  private replacement() {
    if(!this.result || !this.source || this.result.workflow?.project)return '';
    if(this.source.functionBlock&&this.source.language==='python'&&this.candidate&&
       this.source.code.match(/^[ \t]*/)?.[0]!==this.candidate.match(/^[ \t]*/)?.[0])return '';
    if(implementation(this.result))return this.result.code;
    return this.result.task==='tests' && this.candidate!==this.source.code ? this.candidate : '';
  }
  private display() {
    if(!this.result)return;
    this.send({type:'result',result:this.result,text:modelText(this.result),links:this.diagnostics.links(),
      original:this.source&&this.source.selection&&['review','fix'].includes(this.result.task)?this.source.code:undefined,
      turns:this.turns.map(t=>({...t,text:modelText(t.result),title:taskNames[t.result.task]})),
      canApply:!!this.replacement(),hasCandidate:!!this.candidate,
      canVerify:!this.result.workflow?.project && this.result.language==='python' && (implementation(this.result) ||
        (this.result.task==='tests' && this.candidateLanguage==='python' && !!this.candidate))});
  }
  private get home(){return this.context.globalStorageUri.fsPath;}
  private get bundle(){return this.context.asAbsolutePath('out/server');}
  private configuring=false;
  private hasUsage=false;
  private modelName='';
  async refreshUsage(){
    if(!this.hasUsage)return;
    const plan=this.plans.current;
    const thread=plan?.thread_id||this.thread;
    const usage=await api(this.context,'/api/usage?thread='+encodeURIComponent(thread));
    if(plan)usage.plan={calls:plan.calls,limit:plan.draft.budget};
    this.send({type:'usage',value:usage});
  }
  private async inspect(m:any){
    const follow=m.follow&&!!this.result;
    const question=String(m.requirement||'');
    const parts:{label:string,text:string}[]=[];
    const add=(label:string,text:string)=>{if(text)parts.push({label,text});};
    const original=follow?this.source:capture();
    // Inspect locally, before any intent or model request. Explicit task/scope uses the same resolver.
    const automatic=['auto','workflow'].includes(m.task);
    const task=automatic?(m.scope==='cursor'?'generate':'review'):m.task;
    const scoped=follow?{source:this.source,label:'上一版代码'}:
      await resolveScope(original,m.scope,task,question,async()=>true);
    const scope=scoped.label;
    add('需求',question);
    add('处理代码',follow?this.candidate:scoped.source?.code||'');
    if(automatic&&!follow&&(!m.scope||m.scope==='auto')&&!original?.selection&&original&&scoped.source?.code!==original.fullText){
      if(!sensitive(original.fullText)&&original.fullText.length<=60000)add('若识别为文件转换，需另行确认的全文',original.fullText);
    }
    if(follow){
      for(const turn of this.turns.slice(-4)){
        const answer:any={};
        for(const k of ['code','final_code','explanation','documentation','suggestions','issues'])
          if(turn.result[k])answer[k]=turn.result[k];
        add('最近对话参考',turn.requirement.slice(0,800)+'\n'+JSON.stringify(answer).slice(0,3000));
      }
      if(original&&original.code!==this.candidate)add('组合计划可能附带的原始对照（仅后端）',original.code);
    }
    if(m.useContext){
      if(original){
        const {position:p,fullText:f}=original;
        add('光标前文',f.slice(Math.max(0,p-16000),p));add('光标后文',f.slice(p,p+8000));
      }
      for(const f of this.contextFiles)add('附件 · '+f.path,f.content);
    }
    if(m.errorLog)add('修复时附加日志',m.errorLog);
    this.send({type:'privacyPreview',scope:scope+(automatic?' · 自动任务按候选范围预览，生成新代码可能仅提交需求。':''),
      parts,endpoint:new URL(backendUrl()).origin,model:this.modelName});
  }

  private async runtime(){
    const root=vscode.workspace.getConfiguration('codepilot').get<string>('backendDirectory','');
    if(root || !installed(this.home))return root;
    const key=await this.context.secrets.get('managedDeepSeekKey');
    return {python:pythonLocation(this.home),root:this.bundle,cwd:this.home,env:{
      CODEPILOT_API_BASE:'https://api.deepseek.com',CODEPILOT_MODEL:'deepseek-flash',
      CODEPILOT_API_KEY:key||'',CODEPILOT_DATABASE:join(this.home,'history.sqlite3')
    }};
  }

  async setup(image=false){
    if(!vscode.workspace.isTrusted || this.configuring || this.controller)return;
    this.configuring=true;
    try{
      if(backendUrl()!==localUrl)throw new Error('当前使用自定义后端，请由服务端管理模型和 Docker');
      if(image){
        const ok=await vscode.window.showInformationMessage('使用本机 Docker 构建 Python 测试镜像？',
          {modal:true,detail:'会下载 Python 基础镜像及 pytest，使用本机磁盘。仅 Python 验证需要此镜像。'},'构建镜像');
        if(!ok)return;
        await vscode.window.withProgress({location:vscode.ProgressLocation.Notification,title:'CodePilot · 准备 Python 测试镜像'},()=>buildImage(this.bundle));
        void vscode.window.showInformationMessage('CodePilot 的 Docker 测试镜像已准备好');
        return;
      }
      if(vscode.workspace.getConfiguration('codepilot').get<string>('backendDirectory','')){
        throw new Error('当前使用独立工程目录，请在该后端配置模型。如需使用内置后端，先清空 codepilot.backendDirectory。');
      }
      if(!installed(this.home)){
        const ok=await vscode.window.showInformationMessage('准备 CodePilot 本机后端？',
          {modal:true,detail:'需要 Python 3.11+。将在扩展用户目录创建独立环境并从 PyPI 下载依赖。之后打开助手会按需启动，仅监听 127.0.0.1:8765。普通代码辅助无需 Docker。'},'准备环境');
        if(!ok)return;
        this.send({type:'busy',value:true,setup:true});
        await vscode.window.withProgress({location:vscode.ProgressLocation.Notification,title:'CodePilot'},
          progress=>prepare(this.home,this.bundle,message=>{
            progress.report({message});
            this.send({type:'status',text:message+'…'});
          }));
      }
      const existing=await this.context.secrets.get('managedDeepSeekKey');
      const choice=await vscode.window.showQuickPick([existing?'更新 DeepSeek API Key':'填写 DeepSeek API Key',
        '暂不更改密钥',...(existing?['移除现有密钥']:[])],{title:'CodePilot · 内置后端使用 DeepSeek Flash'});
      if(choice?.endsWith('API Key')){
        const key=await vscode.window.showInputBox({password:true,ignoreFocusOut:true,
          prompt:'保存到 VS Code 密钥存储。主动请求会将代码发往 api.deepseek.com 并可能计费。'});
        if(key?.trim()){
          await this.context.secrets.store('managedDeepSeekKey',key.trim());
          await this.backend.stopOwned();
        }
      }else if(choice==='移除现有密钥'){
        await this.context.secrets.delete('managedDeepSeekKey');
        await this.backend.stopOwned();
      }
      await this.connect();
      await this.refreshHistory();
      this.send({type:'status',text:this.backend.managing?'内置后端已就绪':'已连接其他窗口或独立运行的后端。新密钥在内置后端下次启动时生效。'});
    }catch(e:any){
      this.send({type:'status',text:e.message,error:true});
      void vscode.window.showErrorMessage('CodePilot · '+e.message);
    }finally{
      this.configuring=false;
      this.send({type:'busy',value:!!this.controller});
    }
  }

  async connect(manualRoot?:string) {
    if(!vscode.workspace.isTrusted)throw new Error('请先信任当前工作区');
    const root=manualRoot ?? await this.runtime();
    try {
      const health=await this.backend.connect(backendUrl(),root,()=>{
        this.send({type:'health',online:false,starting:true,text:'正在启动本机后端…'});
      });
      this.hasUsage=!!health.usage;this.modelName=health.model;
      this.send({type:'health',online:health.model_configured,connected:true,version:health.version,
        endpoint:new URL(backendUrl()).origin,usage:this.hasUsage,
        text:health.model_configured?health.model:'已连接 · 请配置模型'});
      return health;
    } catch(e:any) {
      this.hasUsage=false;this.modelName='';
      this.send({type:'health',online:false,connected:false,firstRun:e instanceof NeedsSetup,
        text:e instanceof NeedsSetup?'首次配置 · 重新检测':'未连接 · 重试',detail:e.message});
      throw e;
    }
  }

  async startBackend(remember=false) {
    try{
      if(!vscode.workspace.isTrusted || backendUrl()!==localUrl)
        throw new Error('仅在受信任的本机默认服务地址下支持启动');
      const config=vscode.workspace.getConfiguration('codepilot');
      let root=remember?'':config.get<string>('backendDirectory','');
      if(!root){
        const selected=await vscode.window.showOpenDialog({
          canSelectFiles:false,canSelectFolders:true,canSelectMany:false,
          title:'选择已安装依赖的 CodePilot 工程目录',
          openLabel:remember?'信任此目录并按需启动':'仅启动这一次'
        });
        if(!selected?.length || selected[0].scheme!=='file')return;
        root=selected[0].fsPath;
        checkedBackend(root);
        if(remember)await config.update('backendDirectory',root,vscode.ConfigurationTarget.Global);
      }
      await this.connect(root);
      await this.refreshHistory();
      this.send({type:'status',text:'本机服务已连接'});
    }catch(e:any){void vscode.window.showErrorMessage('CodePilot · '+e.message);}
  }

  private async history() {
    const rows=await api(this.context,'/api/history?grouped=true');
    this.send({type:'history',rows:rows.map((r:any)=>({...r,title:taskNames[r.kind] || (r.kind==='workflow'?'组合计划':'反馈修复')}))});
  }
  private async refreshHistory() {
    try{await this.history();}catch{this.send({type:'status',text:'结果已保留，暂时无法刷新历史记录'});}
  }
  private async approveProject(){
    return await vscode.window.showInformationMessage('打开项目上下文预览？',
      {modal:true,detail:'需求可能涉及多个文件。确认后只在本机查找关联文件，预览并选择范围后再发送。'},
      '打开预览')==='打开预览';
  }
  private async askCheck(paths:string[]){
    return vscode.window.showInformationMessage('先验证所选的 '+paths.length+' 个文件？',
      {modal:true,detail:'只应用部分修改，整套结果不再适用。验证只运行 Docker，不调用模型。\n'+paths.join('\n')},
      '先验证所选修改','跳过验证');
  }
  private async confirmApply(paths:string[],partial:boolean,validation:any){
    const status=validation?statuses[validation.status]:'未验证';
    const accept=validation?.status==='passed'?'应用选中修改':'仍然应用';
    return await vscode.window.showWarningMessage('所选修改 · '+status+'，确认应用？',
      {modal:true,detail:paths.join('\n')+'\n\n仅修改编辑器内容，不主动保存。'+
        (partial?'未选文件保留原样。':'')+(validation?.status==='failed'?'\n所选版本仍有测试失败。':'')},accept)===accept;
  }
  private async checkSelection(plan:any,session:ProjectSession,paths:string[]){
    await session.checkAll();
    const {key}=session.selected(plan,paths);
    this.send({type:'status',text:'正在用 Docker 验证所选修改，不调用模型…'});
    const result=await api(this.context,'/api/workflows/'+plan.id+'/verify-selection',
      {revision:plan.revision,paths},this.controller?.signal);
    await session.checkAll();
    if(this.activeSignal()?.aborted||result.id!==plan.id||result.revision!==plan.revision||
       JSON.stringify([...result.paths].sort())!==key||!result.validation?.inputs_sha256||
       (plan.validation?.tests_sha256&&plan.validation.tests_sha256!==result.validation.tests_sha256))
      throw Error('验证结果与当前选择不一致，请重新验证');
    this.selectionResult={...result,key};
    this.send({type:'selectionResult',id:plan.id,result:this.selectionResult});
    this.send({type:'status',text:'所选修改 · '+statuses[result.validation.status]});
    return result.validation;
  }
  private async projectAction(m:any){
    if(this.projectBusy)return;
    this.projectBusy=true;
    try{
      if(m.action==='projectExpand'){this.expandProject(m.form);return;}
      if(m.action==='projectDismiss'){
        this.projectDraft=undefined;this.send({type:'projectContext'});return;
      }
      if(m.action==='projectLocate'){
        if(m.id===this.projectDraft?.id)await this.projectDraft?.jump(m.path,m.line);
        return;
      }
      if(m.action==='projectOpen'||m.action==='projectAdd'){
        if(!closed(this.plans.current))throw Error('请先完成或停止当前计划');
        this.send({type:'status',text:'正在本地查找项目关联…'});
        let draft=this.projectDraft;
        if(!draft||m.action==='projectOpen'){
          const source=capture();
          if(!source)throw Error('请先在工作区中打开源代码文件');
          draft=await ProjectSession.create(source,String(m.goal||''),m.action==='projectOpen'&&m.auto!==false);
          for(const uri of this.pins){
            try{await draft.include(uri);}catch{/* Never reuse a file outside the active root. */}
          }
        }
        const added:string[]=[];
        if(m.action==='projectAdd'){
          const uris=await vscode.window.showOpenDialog({defaultUri:vscode.Uri.file(draft.root),canSelectMany:true,
            title:'引用当前工作区中的文件',openLabel:'加入预览'});
          if(!uris){this.send({type:'status',text:''});return;}
          for(const uri of uris)added.push(await draft.include(uri));
        }
        this.projectDraft=draft;
        this.send({type:'projectContext',project:draft.state(),added,mention:m.mention,
          pins:[...draft.items.values()].filter(item=>this.pins.some(u=>u.toString()===item.uri.toString())).map(item=>item.path),
          endpoint:new URL(backendUrl()).origin});
        this.send({type:'status',text:''});
        return;
      }
      const plan=this.plans.current,session=this.projectRun;
      if(!plan?.project||!this.plans.matches(m)||!session)throw Error('仅当前会话的项目结果可操作');
      if(m.action==='projectBack' && plan.status==='draft'&&!plan.calls){
        await this.plans.run('cancel');
        this.plans.reset();this.projectDraft=session;this.projectRun=undefined;
        this.send({type:'projectContext',project:session.state(),restore:session.restore(),
          goal:m.goal||plan.draft.goal,endpoint:new URL(backendUrl()).origin});
        this.send({type:'status',text:''});return;
      }
      if(m.action==='projectJump'){await session.jump(m.path,m.line);return;}
      if(plan.status!=='completed')throw Error('请先完成计划');
      if(m.action==='projectDiff'){
        await session.diff(plan,m.path,async(uri,txt,title)=>{
          const temp=vscode.Uri.parse('codepilot-preview:/'+randomUUID()+'/'+uri.path.split('/').pop());
          this.previews.set(temp.toString(),txt);
          await vscode.commands.executeCommand('vscode.diff',uri,temp,title);
        });
        this.send({type:'projectReviewed',id:plan.id,path:m.path});
      }else if(m.action==='projectApply'||m.action==='projectVerify'){
        const paths:string[]=m.paths;
        const {partial,key}=session.selected(plan,paths);
        const canCheck=plan.language==='python'&&plan.test_source&&plan.project.whole!==false&&
          !(plan.test_source==='generated'&&plan.test_review&&!plan.test_review.approved)&&
          !plan.project.files.some((f:any)=>f.editable&&!f.sandbox);
        if(m.action==='projectVerify'){
          if(!canCheck)throw Error('请使用完整 Python 主文件、容器依赖和已确定的测试');
          await this.checkSelection(plan,session,paths);
          return;
        }
        await session.checkAll();
        const cached=this.selectionResult;
        let validation=cached?.id===plan.id&&cached?.key===key&&cached?.revision===plan.revision?
          cached.validation:partial?undefined:plan.validation;
        if(partial&&canCheck&&!validation){
          const choice=await this.askCheck(paths);
          if(!choice)return;
          if(choice==='先验证所选修改')validation=await this.checkSelection(plan,session,paths);
        }
        if(this.activeSignal()?.aborted)return;
        const status=validation?statuses[validation.status]:'未验证';
        if(!await this.confirmApply(paths,partial,validation)||this.activeSignal()?.aborted)return;
        this.applying=true;
        try{await session.apply(plan,paths);}finally{this.applying=false;}
        this.appliedProject=session;
        this.projectRun=undefined;this.source=undefined;this.diagnostics.clear();
        this.send({type:'applied',id:plan.id,paths,partial,validation});
        this.send({type:'status',text:'已应用 '+paths.length+' 个文件 · '+status+'，可撤销。请核对后保存。'});
      }
    }finally{this.projectBusy=false;}
  }
  private reset() {
    this.projectRun=this.projectDraft=this.appliedProject=undefined;this.pins=[];this.selectionResult=undefined;this.appliedSource=undefined;
    this.diagnostics.clear();this.plans.reset();this.planSource=undefined;this.planCode='';
    this.thread=threadKey();this.turns=[];this.result=undefined;
    this.source=undefined;this.candidate='';this.candidateLanguage=undefined;this.contextFiles=[];
    this.send({type:'reset'});this.editorInfo();
  }
  private async runTask(m:any,snapshot?:Snapshot) {
    const session=m.project?this.projectDraft:undefined;
    if(m.project&&!session)throw Error('请重新预览项目范围');
    const prepared=session?await session.prepare(m.project):undefined;
    const project=prepared?.project;
    const follow=!project&&!m.quick&&!!this.result&&(m.scope==='previous'||(!!m.follow&&(!m.scope||m.scope==='auto')));
    if(m.scope==='previous'&&!project&&(!follow||!this.candidate))throw Error('还没有可处理的上一版代码');
    let source=prepared?.source??(follow ? this.source : snapshot ?? capture());
    const question=String(m.requirement||'').trim();
    const log=project?'':String(m.errorLog||'').trim();
    const auto=!m.language || m.language==='auto';
    let language=project?languageFor(source!.language):auto?(follow?this.result.language:languageFor(source?.language||'')) || 'python':languageFor(String(m.language));
    if(!language)throw new Error('请填写有效的目标语言');
    let task=m.task || 'auto';
    let steps:string[]|undefined;
    let clarification='';
    const signal=this.controller!.signal;
    if(!project&&!m.quick&&!follow&&(!m.scope||m.scope==='auto')&&needsProjectPreview(question)){
      if(!await this.approveProject()||signal.aborted){
        this.send({type:'status',text:'未发送。可指定当前选区、函数或文件后重试。'});return;
      }
      if(!source||capture()?.uri.toString()!==source.uri.toString())throw Error('请先打开要分析的主文件');
      await this.projectAction({action:'projectOpen',goal:question,auto:true});
      return;
    }
    const health=await this.connect();
    if(signal.aborted)throw new Error('已取消');
    if(task==='auto' || task==='workflow' || (auto && question && !m.quick)){
      if(!question)throw new Error('请输入问题，或点击上方快捷操作');
      const intent=await api(this.context,'/api/intent',{text:question,language,auto_language:auto&&!project,
        previous:follow?this.result.task:null,has_code:follow?!!this.candidate:!!source?.code,has_error:!!log},signal);
      if(task==='workflow'||task==='auto'){
        clarification=intent.clarification||'';
        if(task==='workflow'||Array.isArray(intent.plan))steps=intent.plan?.length?intent.plan:[intent.task];
        task=steps?.[0]||intent.task;
        if(steps && !Object.hasOwn(taskNames,task))task='review';
      }
      language=intent.language;
    }
    language=languageFor(String(language));
    if(!Object.hasOwn(taskNames,task) || !language || task==='complete')throw new Error('不支持的任务或语言');
    if(project){
      if(!health.projects)throw Error('项目模式要求 0.5.0 或更新的后端');
      if(language!==languageFor(source!.language))throw Error('项目修改仅支持主文件语言，转换语言请切回普通模式');
      if(!question)throw Error('请填写项目任务');
      steps=steps||[task];
    }
    if(task==='generate' && !question)throw new Error('请描述想生成的代码');
    let scopeLabel=project?'项目 · '+project.main:'接着追问 · 上一轮';
    let approved=m.scope==='file'||!!(source?.selection&&source?.code===source?.fullText&&!follow);
    if(!project&&!follow){
      const scoped=await resolveScope(source,m.scope,task,question,async(...a)=>approved=await this.approveFile(...a));
      source=scoped.source;scopeLabel=scoped.label;
      if(signal.aborted)throw Error('已取消');
    }
    const code=follow?this.candidate:source?.code||'';
    if(!question && !code.trim())throw new Error('请先选择代码或输入问题');
    if(code.length>60000)throw new Error('代码超过 60000 字符，请缩小选区');
    const full=source?.fullText||'',pos=source?.position||0;
    const useContext=!project && !!m.useContext;
    const prefix=useContext?full.slice(Math.max(0,pos-16000),pos):'';
    const suffix=useContext?full.slice(pos,pos+8000):'';
    if(useContext&&source&&full){
      if(sensitive(prefix+suffix))throw Error('光标附近含疑似凭据，请关闭附带上下文');
      const doc=vscode.workspace.textDocuments.find(d=>d.uri.toString()===source!.uri.toString());
      const first=doc&&!follow?doc.offsetAt(source.range.start):pos;
      const last=doc&&!follow?doc.offsetAt(source.range.end):pos;
      const coversFile=Math.min(first,pos-prefix.length)===0 && Math.max(last,pos+suffix.length)===full.length;
      if(!approved&&coversFile&&doc&&!await this.approveFile(source.uri.path.split('/').pop()!,doc.lineCount,full.length))
        throw Error('已取消发送，可关闭附带上下文');
      if(!doc||doc.isClosed||doc.version!==source.version||doc.getText()!==full)throw Error('上下文文件已变，请重新选择');
      if(signal.aborted)throw Error('已取消');
    }
    const thread=follow?this.thread:threadKey();
    const stream=health.streaming && vscode.workspace.getConfiguration('codepilot').get<boolean>('streaming',true);
    this.send({type:'status',text:scopeLabel+' · '+taskNames[task]+'，正在处理…'});
    const sourceLanguage=follow?this.candidateLanguage:languageFor(source?.language||'');
    const request={
      task,language,thread_id:thread,requirement:question,code,use_context:useContext,source_language:sourceLanguage,
      ...(useContext?{prefix,suffix,
        context_files:this.contextFiles}:{}),error_log:steps||task==='fix'?log:''
    };
    if(steps){
      if(!health.workflows)throw new Error('组合任务需要 0.4.0 或更新版本后端');
      if(steps.length>8)throw new Error('单次计划最多 8 步，请拆分需求');
      this.planSource=source && languageFor(source.language)===language?source:undefined;
      this.planCode=code;this.planFollow=follow;
      this.diagnostics.clear();
      const mode=m.mode==='step'?'step':m.task==='workflow'||/先看计划|先给.*计划|等我确认/.test(question)?'plan':m.mode||'plan';
      this.send({type:'status',text:'正在创建本地计划…'});
      const comparison_code=follow && this.planSource && sourceLanguage===language && code!==this.planSource.code
        ?this.planSource.code:undefined;
      await this.plans.start({request,comparison_code,project,draft:{goal:question,actions:steps},
        mode:(project||clarification)&&mode==='auto'?'plan':mode,stream:!!stream},signal,{scopeLabel,clarification});
      this.selectionResult=undefined;this.appliedProject=undefined;this.appliedSource=undefined;
      this.projectRun=session;
      if(session){this.pins=session.pinned;this.projectDraft=undefined;this.send({type:'projectContext'});}
      else if(!follow)this.pins=[];
      if(useContext){this.contextFiles=[];this.send({type:'context',count:0});}
      this.send({type:'done',quick:false,follow});
      await this.afterPlan();
      return;
    }
    if(!health.model_configured)throw new Error('请先配置模型密钥，再发起请求');
    if(this.plans.current)this.plans.reset();
    const result=await api(this.context,stream?'/api/tasks/stream':'/api/tasks',request,signal,stream?(value:any)=>{
      if(!signal.aborted)this.send({type:'preview',task,language,value,question:question||taskNames[task]});
    }:undefined);
    if(signal.aborted)throw new Error('已取消');
    this.thread=thread;
    if(!follow){this.turns=[];this.pins=[];}
    this.projectRun=this.appliedProject=undefined;this.appliedSource=undefined;
    this.source=source && languageFor(source.language)===language?source:undefined;
    this.candidate=implementation(result)?result.code:code;
    this.candidateLanguage=implementation(result)?result.language:sourceLanguage;
    this.result={...result,scopeLabel};
    this.diagnostics.update(result.task==='review' && code===this.source?.code?this.source:undefined,result);
    if(useContext){
      this.contextFiles=[];
      this.send({type:'context',count:0});
    }
    this.turns=[...this.turns,{requirement:question||taskNames[task],result}].slice(-30);
    this.display();
    this.send({type:'done',quick:!!m.quick,follow});
    this.send({type:'status',text:''});
    await this.refreshHistory();
  }
  private async afterPlan(){
    const p=this.plans.current;
    if(!p)return;
    this.send({type:'status',text:''});
    const reviewed=p.steps.find((s:any)=>s.action==='review'&&s.original&&s.output);
    if(reviewed && this.planSource?.code===this.planCode){
      // Project edits must go through the shared diff review, including one-line changes.
      const diagnostic=p.project?{issues:reviewed.output.issues?.map(({line,severity,message,suggestion}:any)=>
        ({line,severity,message,suggestion}))}:reviewed.output;
      this.diagnostics.update(this.planSource,diagnostic);
    }
    if(!closed(p)){
      this.send({type:'planLinks',links:this.diagnostics.links()});
      return;
    }
    if(!p.index && !p.calls && p.status==='cancelled'){this.plans.reset();return;}
    this.thread=p.thread_id;
    if(!this.planFollow)this.turns=[];
    this.source=this.planSource;
    this.candidate=p.code||this.planCode;
    this.candidateLanguage=p.code?p.language:this.planSource && languageFor(this.planSource.language);
    this.result={id:p.id,task:p.code?'review':'explain',language:p.language,code:p.code,workflow:p,
      verification:statuses[p.validation?.status]||'未验证',explanation:p.message,usage:p.usage,duration_ms:p.duration_ms};
    this.turns=[...this.turns,{requirement:p.draft.goal,result:this.result}].slice(-30);
    this.display();
    this.plans.enableApply(p.project?!!this.projectRun:!!this.replacement());
    this.send({type:'planLinks',links:this.diagnostics.links()});
    await this.refreshHistory();
  }
  private async load(m:any) {
    const signal=this.controller?.signal;
    const records:Turn[]=m.threadId?
      await api(this.context,'/api/conversations/'+encodeURIComponent(m.threadId),undefined,signal):
      [{requirement:m.requirement||'',result:await api(this.context,'/api/history/'+encodeURIComponent(m.id),undefined,signal)}];
    if(signal?.aborted)return;
    if(!records.length)throw new Error('没有可显示的记录');
    this.reset();
    this.thread=m.threadId||threadKey();
    this.turns=records.map(t=>({requirement:t.requirement,result:fromHistory(t.result)}));
    this.result=this.turns.at(-1)!.result;
    const last=[...this.turns].reverse().find(t=>implementation(t.result))?.result;
    this.candidate=last?.code||'';
    this.candidateLanguage=last?.language;
    this.display();
    if(this.result.workflow)this.plans.reset(this.result.workflow);
    this.send({type:'status',text:this.candidate?'已打开历史记录。可追问或另存，不能覆盖原文件。':
      '历史只保留问答，未保存原选区。处理原代码请重新选中并点击快捷操作。'});
  }
  private async roundDiff(m:any){
    let before:string|undefined,after:string|undefined;
    const plan=this.plans.current;
    if(plan&&this.plans.matches(m)&&Number.isInteger(m.step)){
      const step=plan.steps[m.step];
      if(step?.action!=='repair')throw Error('未找到修复步骤');
      before=this.planCode;
      for(const item of plan.steps.slice(0,m.step)){
        if(['generate','review','fix'].includes(item.action)&&item.output?.code?.trim())before=item.output.code;
      }
      for(const r of step.rounds||[]){
        if(r.round===m.round){after=r.code;break;}
        before=r.code;
      }
    }else if(this.result?.id===m.id&&this.result?.repairRounds){
      const rounds=this.result.repairRounds;
      const index=rounds.findIndex((r:any)=>r.round===m.round);
      if(index>0){before=rounds[index-1].code;after=rounds[index].code;}
    }
    if(before===undefined||after===undefined)throw Error('当前会话没有这轮代码');
    const preview=(code:string)=>{
      const uri=vscode.Uri.parse('codepilot-preview:/'+randomUUID()+'/solution.py');
      this.previews.set(uri.toString(),code);
      return uri;
    };
    await vscode.commands.executeCommand('vscode.diff',preview(before),preview(after),'CodePilot · 第 '+m.round+' 轮主代码修改');
  }
  private async freshSource(): Promise<vscode.TextDocument> {
    if (!this.source) throw new Error('历史记录没有原位置，请打开为新文件');
    const doc = await vscode.workspace.openTextDocument(this.source.uri);
    if (!validSource(this.source.version, doc.version, this.source.uri.toString(), doc.uri.toString()) || doc.getText() !== this.source.fullText) {
      throw new Error('原文件已经修改，请重新生成或打开结果为新文件，避免覆盖新内容');
    }
    return doc;
  }
  private async handle(message:any, snapshot?:Snapshot) {
    if (!message || typeof message.action !== 'string') return;
    const action=message.action;
    if(action==='cancel'){if(this.projectPanel)this.projectPanel.dispose();else this.controller?.abort();return;}
    if(action==='expandPlan'){this.plans.expand();return;}
    if(action==='planForm'){this.plans.setForm(message);return;}
    if(action==='setup'&&!closed(this.plans.current)){
      this.send({type:'status',text:'请先停止或完成当前计划，再更改后端配置。'});return;
    }
    if(action==='setup' || action==='buildImage')return this.setup(action==='buildImage');
    if(action==='startBackend' || action==='configureBackend')return this.startBackend(action==='configureBackend');
    if(action==='ready' || action==='health'){
      this.ready=true;this.editorInfo();
      if(action==='ready'&&this.plans.current)this.plans.publish();
      if(action==='ready' && this.result && !this.pending.some(m=>m.type==='result'))this.display();
      for(const m of this.pending.splice(0))this.send(m);
      this.send({type:'busy',value:!!this.controller});
      try{
        if(action==='ready')this.send({type:'languages',items:languageOptions(await vscode.languages.getLanguages())});
        await this.connect();
        await this.refreshHistory();
        await this.refreshUsage();
        if(action==='health')this.send({type:'status',text:'连接已恢复，未自动重发请求。'});
      }catch(e:any){this.send({type:'status',text:e.message,error:true});}
      return;
    }
    if(this.projectPanel){this.projectPanel.reveal(vscode.ViewColumn.Beside);return;}
    if(this.configuring||this.projectBusy)return;
    if(this.controller){this.send({type:'status',text:'请等待当前任务完成或取消'});return;}
    if(!closed(this.plans.current)&&['reset','run','verify','repair','loadHistory','apply','preview'].includes(action)){
      this.send({type:'status',text:'请先完成或停止当前计划'});return;
    }
    const network=['run','verify','repair','loadHistory','planAction','projectApply','projectVerify'].includes(action);
    if(network){
      this.controller=new AbortController();
      this.send({type:'busy',value:true});
      this.send({type:'status',text:action==='planAction'?'正在处理计划…':action==='run'?'正在处理…':action==='loadHistory'?'正在读取对话…':'正在容器中验证…'});
    }
    try {
      if(!vscode.workspace.isTrusted)throw new Error('请先信任当前工作区');
      if(action==='inspect')return await this.inspect(message);
      if(action==='openSettings')return void await vscode.commands.executeCommand('workbench.action.openSettings','@ext:course-project.course-codepilot');
      if(action==='setToken')return void await vscode.commands.executeCommand('codepilot.setToken');
      if(action==='billing')return void await vscode.env.openExternal(vscode.Uri.parse('https://platform.deepseek.com/'));
      if(action==='pricing')return void await vscode.env.openExternal(vscode.Uri.parse('https://api-docs.deepseek.com/zh-cn/quick_start/pricing/'));
      if(action==='environment'){
        const data=await api(this.context,'/api/environment');
        this.send({type:'environment',message:data.message});return;
      }
      if(action==='getUsage')return await this.refreshUsage();
      if(action==='policy'||action==='acknowledge'){
        if(action==='acknowledge'){
          const answer=await vscode.window.showWarningMessage('已核对服务商账单，继续允许模型请求？',
            {modal:true,detail:'未知费用将保留未知标记，不计入估算。仍在处理的请求需等待完成，中断记录最长等待 6 分钟。不会重发原请求。'},'确认继续');
          if(!answer)return;
          await api(this.context,'/api/usage/acknowledge',{through:message.through});
        }else{
          await api(this.context,'/api/usage/policy',message.policy);
        }
        this.send({type:'usageSaved',text:action==='policy'?'设置已保存，仅对后续请求生效。':'已核对。请查看当前预算状态。'});return;
      }
      if(['loadHistory','verify','repair','history'].includes(action))await this.connect();
      if(action.startsWith('project')){await this.projectAction(message);return;}
      if(action==='planAction'){
        if(!this.plans.matches(message))throw new Error('计划已更新，请刷新后重试');
        if(message.op==='close' && closed(this.plans.current)){this.plans.reset();this.send({type:'status',text:''});return;}
        if(this.plans.current?.project && ['step','retry','continue','smart','approve_tests'].includes(message.op)){
          if(!this.projectRun)throw Error('计划未绑定当前工程');
          await this.projectRun.checkAll();
        }
        await this.plans.run(message.op,this.activeSignal(),message.form);
        await this.afterPlan();
      }else if(action==='roundDiff'){
        await this.roundDiff(message);
      }else if(action==='planArtifact'){
        if(this.plans.matches(message))await this.plans.openArtifact(message.kind);
      }else if(action==='diagnostic'){
        await this.diagnostics.act(message.index,message.fix);
      }else if(action==='copyDoc'&&this.result?.task==='docs'){
        await vscode.env.clipboard.writeText(this.result.documentation||modelText(this.result));
        this.send({type:'status',text:'已复制文档'});
      }else if(action==='copy'){
        if(this.result?.code)await vscode.env.clipboard.writeText(this.result.code);
        this.send({type:'status',text:'已复制代码'});
      }else if(action==='reset')this.reset();
      else if(action==='history')await this.history();
      else if(action==='run')await this.runTask(message,snapshot);
      else if(action==='loadHistory')await this.load(message);
      else if(action==='clearContext'){
        this.contextFiles=[];this.send({type:'context',count:0});
      } else if (action === 'addContext') {
        const uris = await vscode.window.showOpenDialog({canSelectMany:true, title:'添加文本格式的源文件'});
        if (uris) {
          if (uris.length > 4) throw new Error('最多选择 4 个相关文件');
          const files: ContextFile[] = [];
          for (const uri of uris) {
            if (!shouldSendFile(uri.fsPath)) throw new Error('不能添加凭据文件');
            if((await vscode.workspace.fs.stat(uri)).size>48000)throw new Error('文件过大，请选择更小的文本文件');
            const bytes = await vscode.workspace.fs.readFile(uri);
            if(bytes.includes(0))throw new Error('请选择 UTF-8 文本文件');
            const content = Buffer.from(bytes).toString('utf8');
            if (content.length > 12000) throw new Error(`${vscode.workspace.asRelativePath(uri)} 超过 12000 字符，请选择更小的上下文文件`);
            if(sensitive(content))throw Error('附件中含疑似凭据，请检查文件');
            files.push({path: vscode.workspace.asRelativePath(uri), content});
          }
          this.contextFiles = files; this.send({type:'context',count:files.length});
        }
      } else if (action === 'preview' || action === 'apply') {
        const replacement=this.replacement();
        if (!replacement) throw new Error('该结果请打开为新文件');
        const doc = await this.freshSource();
        const source = this.source!;
        if (action === 'preview') {
          this.previews.clear();
          const uri = vscode.Uri.parse(`codepilot-preview:/${randomUUID()}/${source.uri.path.split('/').pop()}`);
          this.previews.set(uri.toString(), source.fullText.slice(0,doc.offsetAt(source.range.start)) + replacement + source.fullText.slice(doc.offsetAt(source.range.end)));
          await vscode.commands.executeCommand('vscode.diff',source.uri,uri,'CodePilot 修改预览');
        } else {
          const edit = new vscode.WorkspaceEdit(); edit.replace(source.uri,source.range,replacement);
          this.applying=true;
          try{if (!await vscode.workspace.applyEdit(edit)) throw new Error('编辑未成功应用');}
          finally{this.applying=false;}
          this.appliedSource=source.uri;
          this.source = undefined; this.send({type:'applied'}); this.send({type:'status',text:'已应用，可通过编辑器撤销'});
        }
      } else if (action === 'newFile' || action === 'save') {
        if (!this.result) throw new Error('请先生成内容');
        const docs = this.result.task === 'docs' || !this.result.code;
        const text = docs ? this.result.documentation || modelText(this.result) : this.result.code;
        if (action === 'newFile') {
          const registered=await vscode.languages.getLanguages();
          const mode=registered.find(id=>languageFor(id)===this.result.language);
          const document = await vscode.workspace.openTextDocument({content:text,language:docs?'markdown':mode||'plaintext'});
          await vscode.window.showTextDocument(document,{preview:false});
        } else {
          const ext = docs ? 'md' : fileExtension(this.result.language,
            vscode.extensions.all.flatMap(e=>e.packageJSON.contributes?.languages || []));
          const uri = await vscode.window.showSaveDialog({filters:{'结果文件':[ext]}});
          if (uri) await vscode.workspace.fs.writeFile(uri,Buffer.from(text,'utf8'));
        }
      } else if (action === 'verify' || action === 'repair') {
        if (!this.result || this.result.language !== 'python') throw new Error('首版仅支持 Python 自动执行验证');
        const code=this.candidate;
        if(!code || this.candidateLanguage!=='python' || !(implementation(this.result)||this.result.task==='tests'))throw new Error('没有可独立验证的实现');
        const tests=String(message.tests||'');
        if(!tests.trim())throw new Error('请提供 pytest 测试');
        const started=Date.now();
        const req=this.turns.at(-1)?.requirement||'';
        const response=await api(this.context,action==='repair'?'/api/repair':'/api/verify',
          {code,tests,...(action==='repair'?{requirement:req,thread_id:this.thread,max_repairs:2}:{})},this.controller?.signal);
        if(this.activeSignal()?.aborted)return;
        if(action==='repair'){
          this.candidate=response.final_code;
          this.result={id:response.id,task:'fix',language:'python',model:response.model,
            code:response.final_code,repairRounds:response.rounds,usage:response.usage,duration_ms:Date.now()-started,
            explanation:response.rounds.at(-2)?.explanation||'',verification:statuses[response.status]};
          this.turns=[...this.turns,{requirement:'验证并修复',result:this.result}].slice(-30);
          this.display();
          this.send({type:'validation',status:statuses[response.status],text:roundLog(response),tests,id:response.id,
            rounds:response.rounds.slice(1).map((r:any)=>r.round)});
          await this.refreshHistory();
        }else this.send({type:'validation',status:statuses[response.status],
          text:validationLog(response),tests});
        this.send({type:'status',text:statuses[response.status]});
      }
    } catch (error: any) {
      const canceled = this.activeSignal()?.aborted;
      if(!canceled&&/fetch failed|terminated/.test(error.message||'')){
        this.hasUsage=false;
        this.send({type:'health',online:false,connected:false,text:'连接中断',detail:'无法访问后端。输入已保留，请重新连接。'});
      }
      if((canceled || error.name==='AbortError') && !closed(this.plans.current)){
        try{await this.plans.run('cancel');await this.afterPlan();}catch{this.plans.detach();}
      }
      if(['run','planAction'].includes(action)&&!canceled&&!closed(this.plans.current)&&
         (error instanceof TypeError||/计划已过期|fetch failed|输出提前中断|未收到完整结果|terminated/.test(error.message||''))){
        this.plans.detach();this.diagnostics.clear();
      }
      this.send({type:'status',text:canceled ? '已取消当前请求' : error.name === 'AbortError' ? '请求超时，请重试' : error.message==='fetch failed'?'后端连接中断，请检查服务。请求可能已发出，请确认后手动重试。':error.message || '操作失败',error:!canceled});
    } finally {
      if (network) {
        this.controller = undefined;this.send({type:'busy',value:false});
        if(['run','planAction','repair','loadHistory'].includes(action))void this.refreshUsage().catch(()=>{});
      }
    }
  }
}

export function activate(context: vscode.ExtensionContext) {
  const provider = new AssistantView(context);
  context.subscriptions.push(provider.backend,
    vscode.commands.registerCommand('codepilot.setup',()=>provider.setup()),
    vscode.commands.registerCommand('codepilot.buildImage',()=>provider.setup(true)),
    vscode.commands.registerCommand('codepilot.startBackend',()=>provider.startBackend()),
    vscode.commands.registerCommand('codepilot.configureBackend',()=>provider.startBackend(true)));
  context.subscriptions.push(vscode.window.registerWebviewViewProvider('codepilot.assistant',provider,{webviewOptions:{retainContextWhenHidden:true}}));
  context.subscriptions.push(vscode.commands.registerCommand('codepilot.open',()=>provider.open()));
  for (const task of Object.keys(taskNames).filter(t=>t!=='complete')) context.subscriptions.push(vscode.commands.registerCommand(`codepilot.${task}`,()=>provider.open(task)));
  context.subscriptions.push(vscode.commands.registerCommand('codepilot.setToken',async()=>{
    const token = await vscode.window.showInputBox({prompt:'本地后端令牌（不是模型 API 密钥），留空清除',password:true});
    if (token !== undefined) { if (token) await context.secrets.store('backendToken',token); else await context.secrets.delete('backendToken'); }
  }));
  let manualCompletion = false;
  context.subscriptions.push(vscode.commands.registerCommand('codepilot.complete',async()=>{
    manualCompletion = true;
    try { await vscode.commands.executeCommand('editor.action.inlineSuggest.trigger'); }
    finally { manualCompletion = false; }
  }));
  context.subscriptions.push(vscode.languages.registerInlineCompletionItemProvider(
    {scheme:'file'}, {
      async provideInlineCompletionItems(doc,position,_completionContext,cancellation) {
        if (!vscode.workspace.isTrusted || !shouldSendFile(doc.uri.fsPath) || !languageFor(doc.languageId)) return [];
        if (!manualCompletion && ['plaintext','log','dotenv','json','jsonc','yaml','markdown','ini','properties','xml','toml'].includes(doc.languageId)) return [];
        if (!manualCompletion && !vscode.workspace.getConfiguration('codepilot').get<boolean>('inlineCompletion',false)) return [];
        const controller = new AbortController();
        const listener = cancellation.onCancellationRequested(()=>controller.abort());
        try {
          if (cancellation.isCancellationRequested) return [];
          await new Promise(resolve=>setTimeout(resolve,450));
          if (cancellation.isCancellationRequested) return [];
          const version = doc.version, full = doc.getText(), offset = doc.offsetAt(position);
          await provider.connect();
          if (cancellation.isCancellationRequested || doc.version !== version) return [];
          const result = await api(context,'/api/tasks',{task:'complete',language:languageFor(doc.languageId),
            prefix:full.slice(Math.max(0,offset-12000),offset),suffix:full.slice(offset,offset+4000),requirement:'补全光标处代码'},controller.signal);
          if (doc.version !== version || cancellation.isCancellationRequested || !result.code) return [];
          return [new vscode.InlineCompletionItem(result.code,new vscode.Range(position,position))];
        } catch { return []; } finally { listener.dispose();void provider.refreshUsage().catch(()=>{}); }
      }
    }
  ));
  return { assistant: provider };
}

export function deactivate() {}
