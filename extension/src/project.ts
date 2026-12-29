import * as vscode from 'vscode';
import {randomUUID} from 'node:crypto';
import {lstat, realpath} from 'node:fs/promises';
import {relative, join, resolve, sep, isAbsolute} from 'node:path';
import {Hit, budgets, excerpt, linkedRules, maxLinkedRules, protectedPath, rank, replaceOnce, rules, safePath, seeds, sensitive, testPath, tokens} from './projectCore';

export type Snapshot = { uri:vscode.Uri;version:number;range:vscode.Range;fullText:string;code:string;language:string;position:number;selection:boolean;functionBlock?:boolean };
type RecordFile = {uri:vscode.Uri;version:number;fullText:string};
type Item = Hit & RecordFile & {start:number;content:string};
type Choice = {path:string;editable?:boolean;sandbox?:boolean;fixed?:boolean;pinned?:boolean;full?:boolean};
type Preview = (uri:vscode.Uri,text:string,title:string)=>Promise<void>;

function inside(root:string,file:string){
  const name=relative(root,file);
  if(!name||isAbsolute(name)||name.split(sep).includes('..'))throw Error('文件超出项目范围');
  const path=name.split(sep).join('/');
  if(!safePath(path))throw Error('路径不受支持，已排除隐藏目录、凭据及构建产物');
  return path;
}
async function checked(root:string,uri:vscode.Uri){
  if(!vscode.workspace.isTrusted||uri.scheme!=='file'||uri.authority)throw Error('项目上下文仅支持受信任的本地文件夹');
  const path=inside(root,uri.fsPath);
  let part=root;
  for(const name of path.split('/')){
    part=join(part,name);
    if((await lstat(part)).isSymbolicLink())throw Error('不读取链接或目录联接');
  }
  if(inside(await realpath(root),await realpath(uri.fsPath))!==path)throw Error('文件实际路径不一致');
  const stat=await lstat(part);
  if(!stat.isFile()||stat.size>240000)throw Error('请选择不超过 240 KB 的源文件');
  return path;
}
async function locations(doc:vscode.TextDocument,source:Snapshot,root:string){
  const out:Hit[]=[];
  const base=doc.offsetAt(source.range.start);
  const names=new Set<string>();
  const pending:Promise<void>[]=[];
  for(const m of source.code.matchAll(/\b([A-Za-z_]\w*)\b(?=\s*\(|\s*:|\s*<)/g)){
    const name=m[1];
    if(names.size>=6)break;
    if(names.has(name)||/^(if|for|while|return|else|switch|catch|print|range|len|str|int)$/.test(name))continue;
    names.add(name);
    const origin=doc.positionAt(base+m.index!);
    for(const kind of (names.size<=2?['definition','reference']:['definition']) as ('definition'|'reference')[]){
      pending.push((async()=>{
        const command=kind==='definition'?'vscode.executeDefinitionProvider':'vscode.executeReferenceProvider';
        const found=await vscode.commands.executeCommand<(vscode.Location|vscode.LocationLink)[]>(command,doc.uri,origin);
        for(const l of (found||[]).slice(0,20)){
          const uri='uri' in l?l.uri:l.targetUri;
          if(uri.scheme!=='file'||uri.authority||uri.toString()===doc.uri.toString())continue;
          try{
            const path=inside(root,uri.fsPath);
            const line=('range' in l?l.range:l.targetRange).start.line+1;
            out.push({path,line,kind:testPath(path)?'test':kind,symbol:name,reason:(kind==='definition'?'定义':'引用')+' · '+name});
          }catch{/* Ignore external definitions. */}
        }
      })());
    }
  }
  await Promise.race([Promise.allSettled(pending),new Promise(r=>setTimeout(r,1400))]);
  return out.slice();
}

export class ProjectSession {
  readonly id=randomUUID();
  readonly items=new Map<string,Item>();
  readonly reviewed=new Set<string>();
  private approved=new Map<string,Choice>();
  private summary:string[]=[];
  private directories:string[]=[];
  private whole=false;
  private budget=8000;
  restore(){return {whole:this.whole,budget:this.budget,files:[...this.approved.values()]};}
  get canEditMain(){return !protectedPath(this.main);}
  get pinned(){return [...this.approved.values()].filter(c=>c.pinned&&!c.fixed).map(c=>this.items.get(c.path)!.uri);}
  private constructor(readonly source:Snapshot,readonly root:string,readonly main:string,readonly goal:string){}
  static async create(source:Snapshot,goal:string,auto:boolean){
    const folder=vscode.workspace.getWorkspaceFolder(source.uri);
    if(!folder||folder.uri.scheme!=='file')throw Error('请先在 VS Code 打开一个本机项目文件夹');
    const root=folder.uri.fsPath;
    const main=await checked(root,source.uri);
    if(source.code.length>60000||sensitive(source.code))throw Error('主代码过长或含疑似凭据，请缩小范围');
    const session=new ProjectSession(source,root,main,goal);
    if(auto)await session.discover();
    return session;
  }
  private async read(hit:Hit){
    if(hit.path===this.main||this.items.has(hit.path))return;
    const uri=vscode.Uri.file(resolve(this.root,hit.path));
    if(await checked(this.root,uri)!==hit.path)throw Error('文件路径发生变化');
    const doc=await vscode.workspace.openTextDocument(uri);
    const fullText=doc.getText();
    if(!fullText.trim()||fullText.length>60000||sensitive(fullText))throw Error('文件为空、过大或含疑似凭据');
    const piece=excerpt(fullText,hit);
    if(piece.content.trim())this.items.set(hit.path,{...hit,...piece,uri,version:doc.version,fullText});
  }
  private async discover(){
    const doc=await this.fresh(this.main,this.source);
    // Summarize only the root's immediate, conventional directories on an explicit lookup.
    const layout=await vscode.workspace.fs.readDirectory(vscode.Uri.file(this.root));
    this.directories=layout.filter(([name,kind])=>kind===vscode.FileType.Directory&&
      /^(src|app|lib|utils|services?|api|models?|views?|tests?|components|docs|frontend|backend|packages|controllers?|schemas|examples|config)$/i.test(name))
      .slice(0,12).map(([name])=>name);
    const found=await locations(doc,this.source,this.root);
    const functions=Array.from(this.source.code.matchAll(/\b(?:def|class|function|func|fn)\s+([a-zA-Z_]\w*)/g),m=>m[1]).slice(0,5);
    // When there is no language provider, only inspect already open, local editor buffers.
    if(functions.length)for(const other of vscode.window.visibleTextEditors.map(e=>e.document)){
      if(other===doc||other.uri.scheme!=='file'||other.uri.authority)continue;
      try{
        const path=inside(this.root,other.uri.fsPath);
        const text=other.getText().slice(0,60000);
        for(const name of functions){
          const index=text.search(new RegExp('\\b'+name+'\\s*\\('));
          if(index>=0)found.push({path,kind:testPath(path)?'test':'reference',line:other.positionAt(index).line+1,
            reason:'打开的文件 · 可能调用 '+name,symbol:name});
        }
      }catch{/* Only the active project. */}
    }
    const all=[...found,...seeds(this.main,this.source.fullText,this.source.code)];
    const sort=(a:Hit,b:Hit)=>rank(b,this.goal)-rank(a,this.goal)||a.path.localeCompare(b.path);
    const unique=[...new Map(all.sort(sort).reverse().map(h=>[h.path,h])).values()].sort(sort);
    for(let i=0;i<unique.length && this.items.size<24;i+=8){
      await Promise.allSettled(unique.slice(i,i+Math.min(8,24-this.items.size)).map(h=>this.read(h)));
    }
    // Follow a single hop from the two root guides, never recursively scan directories.
    const links=new Map<string,Hit>();
    for(const guide of ['README.md','CONTRIBUTING.md']){
      const item=this.items.get(guide);
      if(!item||item.kind!=='rule')continue;
      for(const hit of linkedRules(guide,item.content)){
        if(!this.items.has(hit.path)&&!links.has(hit.path))links.set(hit.path,hit);
      }
    }
    const limit=Math.min(maxLinkedRules,24-this.items.size);
    await Promise.allSettled([...links.values()].slice(0,limit).map(h=>this.read(h)));
    const detected=new Set<string>([this.source.language]);
    for(const item of this.items.values()){
      if(!rules.includes(item.path))continue;
      for(const m of item.fullText.matchAll(/\b(fastapi|django|flask|react|vue|spring|express|pytest|jest|vitest|junit)\b/gi)){
        detected.add(m[0].toLowerCase());
      }
    }
    this.summary=[...detected];
  }
  async include(uri:vscode.Uri){
    const path=await checked(this.root,uri);
    if(path===this.main)throw Error('当前代码已包含在请求中');
    if(!this.items.has(path)){
      if(this.items.size>=32)throw Error('候选文件已达 32 个，请新建上下文');
      await this.read({path,kind:testPath(path)?'test':'manual',reason:'手动引用'});
    }
    if(!this.items.has(path))throw Error('没有可预览的代码');
    return path;
  }
  state(){
    return {id:this.id,main:this.main,language:this.source.language,mainLine:this.source.range.start.line+1,directories:this.directories,summary:this.summary,selected:this.source.selection,
      code:this.source.code,wholeText:this.source.fullText.length<=60000&&!sensitive(this.source.fullText)?this.source.fullText:undefined,
      items:[...this.items.values()].sort((a,b)=>rank(b,this.goal)-rank(a,this.goal)||a.path.localeCompare(b.path)).map(f=>({
        path:f.path,start:f.start,kind:f.kind,reason:f.reason,content:f.content,fullText:f.fullText,
        writable:!protectedPath(f.path),py:f.path.endsWith('.py'),test:testPath(f.path)}))};
  }
  async fresh(path:string,file:RecordFile){
    if(await checked(this.root,file.uri)!==path)throw Error('文档路径已改变，请刷新项目上下文');
    const doc=await vscode.workspace.openTextDocument(file.uri);
    if(doc.uri.toString()!==file.uri.toString()||doc.version!==file.version||doc.getText()!==file.fullText)
      throw Error(path+' 已被修改，请重新分析项目');
    return doc;
  }
  async prepare(form:{id:string;budget:number;whole:boolean;files:Choice[]}){
    if(form.id!==this.id||!budgets.includes(form.budget)||form.files.length>16)throw Error('请重新确认项目上下文和预算');
    const doc=await this.fresh(this.main,this.source);
    const whole=!!form.whole||!this.source.selection;
    const code=whole?this.source.fullText:this.source.code;
    if(!code.trim()||code.length>60000||sensitive(code))throw Error('主代码为空、过长或含疑似凭据');
    const approved=new Map<string,Choice>();
    const files=[];
    for(const c of form.files){
      const item=this.items.get(c.path);
      if(!item||approved.has(c.path))throw Error('引用文件不在本次候选范围');
      await this.fresh(c.path,item);
      if(c.editable && (protectedPath(c.path)||c.fixed))throw Error('测试与配置文件仅供参考');
      if(c.fixed && !c.path.endsWith('.py'))throw Error('请选择 Python 验收测试');
      if((c.sandbox||c.fixed)&&(!whole||!this.main.endsWith('.py')||!c.path.endsWith('.py')))throw Error('项目验证需要完整的 Python 主文件和模块');
      const full=!!(c.full||c.editable||c.sandbox||c.fixed);
      files.push({path:c.path,kind:item.kind,start:full?1:item.start,content:full?item.fullText:item.content,
        editable:!!c.editable,sandbox:!!(c.sandbox||c.fixed),fixed:!!c.fixed,pinned:!!c.pinned});
      approved.set(c.path,{...c,full});
    }
    if(files.filter(f=>f.fixed).length>1)throw Error('每个计划仅允许一个固定测试文件');
    if(files.reduce((n,f)=>n+(f.fixed?0:tokens(f.content)),0)>form.budget)throw Error('已超过上下文预算');
    if(files.reduce((n,f)=>n+f.content.length,0)>120000)throw Error('所选文件总长超过 12 万字符');
    this.approved=approved;this.whole=whole;this.budget=form.budget;
    const range=whole?new vscode.Range(0,0,doc.lineCount-1,doc.lineAt(doc.lineCount-1).text.length):this.source.range;
    return {source:{...this.source,selection:true,range,code},project:{main:this.main,whole,budget:form.budget,files}};
  }
  includes(uri:vscode.Uri){
    const key=uri.toString();
    return this.source.uri.toString()===key||[...this.approved.keys()].some(path=>this.items.get(path)?.uri.toString()===key);
  }
  selected(plan:any,paths:string[]){
    if(!paths.length||new Set(paths).size!==paths.length||paths.some(p=>!this.reviewed.has(p)))throw Error('请先逐个查看所选文件差异');
    const all=[...(plan.code&&this.canEditMain?[this.main]:[]),...plan.project.changes.map((c:any)=>c.path)];
    if(paths.some(path=>!all.includes(path)))throw Error('未获准的修改');
    return {partial:paths.length<all.length,key:JSON.stringify([...paths].sort())};
  }
  async checkAll(){
    await this.fresh(this.main,this.source);
    for(const path of this.approved.keys())await this.fresh(path,this.items.get(path)!);
  }
  async jump(path:string,line:number){
    const item=this.items.get(path);
    if(!item||!Number.isInteger(line))throw Error('引用无法定位');
    const doc=await this.fresh(path,item);
    if(line<1||line>doc.lineCount)throw Error('行号超出范围');
    await vscode.window.showTextDocument(doc,{selection:doc.lineAt(line-1).range,preview:true,preserveFocus:true});
  }
  private async proposed(plan:any,path:string){
    if(path===this.main && plan.code && this.canEditMain){
      const doc=await this.fresh(path,this.source);
      const range=this.whole?new vscode.Range(doc.positionAt(0),doc.positionAt(this.source.fullText.length)):this.source.range;
      const text=this.source.fullText.slice(0,doc.offsetAt(range.start))+plan.code+this.source.fullText.slice(doc.offsetAt(range.end));
      return {doc,text};
    }
    const item=this.items.get(path);
    const change=plan.project.changes.find((c:any)=>c.path===path);
    if(!item||!this.approved.get(path)?.editable||!change||protectedPath(path))throw Error('文件未获准修改');
    return {doc:await this.fresh(path,item),text:replaceOnce(item.fullText,change.before,change.after)};
  }
  async diff(plan:any,path:string,preview:Preview){
    const {doc,text}=await this.proposed(plan,path);
    await preview(doc.uri,text,'CodePilot · '+path);
    this.reviewed.add(path);
  }
  async apply(plan:any,paths:string[]){
    this.selected(plan,paths);
    const batch=new vscode.WorkspaceEdit();
    const changes=[];
    for(const path of paths){
      const {doc,text}=await this.proposed(plan,path);
      changes.push({doc,version:doc.version,original:doc.getText()});
      batch.replace(doc.uri,new vscode.Range(doc.positionAt(0),doc.positionAt(doc.getText().length)),text);
    }
    await this.checkAll();
    if(changes.some(c=>c.doc.isClosed||c.doc.version!==c.version||c.doc.getText()!==c.original))throw Error('文件已变化，取消全部修改');
    if(!await vscode.workspace.applyEdit(batch))throw Error('编辑器未能应用这组修改');
    this.reviewed.clear();
  }
}
