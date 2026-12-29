import * as vscode from 'vscode';
import { planHtml } from './webview';

export type PlanRequest = (url:string,body:any,signal?:AbortSignal,preview?:(value:any)=>void)=>Promise<any>;
export function closed(plan:any) {return !plan || ['completed','cancelled'].includes(plan.status);}

export class PlanController {
  current:any;
  private panel?:vscode.WebviewPanel;
  private busy=false;
  private lastPreview:any;
  private status:any;
  private links:any[]=[];
  private draft:any;
  private canApply=false;
  private details?:{scopeLabel:string;clarification:string};
  private selection?:any;
  private applied?:any;
  private stale=false;
  private reviewed:string[]=[];
  private readonly post:(data:any)=>void;

  constructor(private context:vscode.ExtensionContext,private request:PlanRequest,
      send:(data:any)=>void,private handle:(data:any)=>Promise<void>){
    this.post=data=>{send(data);void this.panel?.webview.postMessage(data);};
  }
  relay(data:any){
    if(data.type==='projectReviewed')this.reviewed.push(data.path);
    if(data.type==='busy')this.busy=data.value;
    if(data.type==='planLinks')this.links=data.links;
    if(data.type==='status')this.status=data;
    if(['busy','status','applied','planLinks','projectReviewed'].includes(data.type))void this.panel?.webview.postMessage(data);
    if(data.type==='selectionResult')this.selection=data.result;
    if(data.type==='applied'){this.canApply=false;this.applied=data;}
    if(data.type==='sourceStale'){this.stale=true;this.selection=undefined;this.canApply=false;}
    if(['selectionResult','sourceStale'].includes(data.type))void this.panel?.webview.postMessage(data);
  }
  publish(){
    this.post({type:'workflow',plan:this.current||null,canApply:this.canApply,reviewed:this.reviewed,form:this.draft,links:this.links,details:this.details,selection:this.selection,applied:this.applied,stale:this.stale});
  }
  setForm(m:any){
    if(this.busy || this.current?.status!=='draft'|| !this.matches(m))return;
    this.draft=m.form;
    this.post({type:'planForm',id:this.current.id,form:m.form,sender:m.sender});
  }
  matches(m:any){return this.current && m.id===this.current.id && m.revision===this.current.revision;}
  reset(plan?:any,details?:{scopeLabel:string;clarification:string}){
    this.details=details;this.selection=undefined;this.applied=undefined;this.stale=false;
    this.links=[];this.reviewed=[];
    this.current=plan;
    this.canApply=false;this.draft=undefined;this.lastPreview=undefined;
    this.publish();
  }
  expand(){
    if(!this.current){void vscode.window.showInformationMessage('请先输入组合需求，或选择“制定任务计划”');return;}
    if(this.panel){this.panel.reveal(vscode.ViewColumn.Beside);return;}
    const panel=vscode.window.createWebviewPanel('codepilot.plan','CodePilot · 任务计划',vscode.ViewColumn.Beside,{
      enableScripts:true,retainContextWhenHidden:true,localResourceRoots:[vscode.Uri.joinPath(this.context.extensionUri,'media')]});
    this.panel=panel;
    panel.onDidDispose(()=>{this.panel=undefined;});
    panel.webview.onDidReceiveMessage(m=>{
      if(m.action==='panelReady'){
        this.publish();
        if(this.status)void panel.webview.postMessage(this.status);
        void panel.webview.postMessage({type:'busy',value:this.busy});
        if(this.lastPreview)void panel.webview.postMessage(this.lastPreview);
      }else if(this.matches(m))void this.handle(m);
    });
    panel.webview.html=planHtml(panel.webview,this.context.extensionUri);
  }
  async start(body:any,signal:AbortSignal,details?:{scopeLabel:string;clarification:string}){
    const plan=await this.request('/api/workflows',body,signal);
    this.reset(plan,details);
    if(plan.mode==='auto' && plan.cost)await this.run('step',signal);
  }
  detach(){
    if(closed(this.current))return;
    const saved=this.current;
    this.lastPreview=undefined;this.links=[];this.canApply=false;
    this.current={...saved,status:'cancelled',interrupted:true,
      message:'连接中断，保留上次收到的完整结果。最后一次请求可能已计费，未自动重发。可打开报告或返回对话。',
      draft:this.draft?.draft||saved.draft,
      steps:saved.steps.map((step:any)=>['pending','running'].includes(step.status)?{...step,status:'cancelled'}:step)};
    this.draft=undefined;
    this.publish();
  }
  private async command(action:string,signal?:AbortSignal,form?:any){
    const plan=this.current;
    if(!plan)throw new Error('计划不存在');
    this.lastPreview=undefined;
    const result=await this.request('/api/workflows/'+plan.id,
      {action,revision:plan.revision,...(form?{mode:form.mode,draft:form.draft}:{})},signal,value=>{
        this.lastPreview={type:'planPreview',value,id:plan.id};
        this.post(this.lastPreview);
      });
    this.lastPreview=undefined;this.draft=undefined;
    this.current=result;this.publish();
  }
  async run(op:string,signal?:AbortSignal,form?:any){
    if(closed(this.current))return;
    if(op==='cancel'){await this.command('cancel');return;}
    if(op==='smart' || op==='edit'){await this.command(op,signal,form);return;}
    if(this.current.status==='draft' && form){
      await this.command('edit',signal,form);
      if(!this.current.cost)return;
    }
    if(!['retry','step','continue','approve_tests'].includes(op))throw new Error('无效操作');
    const retryOnly=op==='approve_tests'||(op==='retry'&&(this.current.retry_validation||this.current.steps?.[this.current.index]?.action==='verify'));
    do {
      if(signal?.aborted)throw new Error('已停止');
      await this.command(op,signal);
      op='step';
    }while(!retryOnly && this.current.status==='ready' && this.current.mode!=='step');
  }
  enableApply(allowed:boolean){
    this.canApply=allowed&&!this.stale;
    this.publish();
  }
  async openArtifact(kind:string){
    const plan=this.current;
    if(!plan)return;
    let content='',language=plan.language;
    if(kind==='tests')content=plan.tests;
    if(kind==='code')content=plan.code;
    if(kind==='docs'){
      content=plan.steps.find((s:any)=>s.action==='docs')?.output?.documentation;
      language='markdown';
    }
    if(kind==='report'){
      const {language:lang,status,steps,calls,usage,duration_ms,baseline,validation}=plan;
      content=JSON.stringify({language:lang,status,interrupted:!!plan.interrupted,message:plan.message,calls,usage,duration_ms,baseline,validation,
        test_source:plan.test_source,test_review:plan.test_review,selected:this.selection,applied:this.applied,stale:this.stale,
        project:plan.project&&{main:plan.project.main,budget:plan.project.budget,files:plan.project.files},
        steps:steps.map(({action,status,note,context,validation,rounds}:any)=>({action,status,note,context,validation,
          rounds:rounds?.map((r:any)=>({round:r.round,validation:r.validation,attempts:r.attempts}))}))},null,2);
      language='json';
    }
    if(!content)throw new Error('当前还没有此项结果');
    if(!(await vscode.languages.getLanguages()).includes(language))language='plaintext';
    await vscode.window.showTextDocument(await vscode.workspace.openTextDocument({content,language}),{preview:false});
  }
  dispose(){this.panel?.dispose();}
}
