import * as vscode from 'vscode';
import { randomUUID } from 'node:crypto';

type Source = {uri:vscode.Uri; range:vscode.Range; version:number; fullText:string; code:string};
type Finding = {highlight:vscode.Diagnostic; edit?:string; index:number};

export class ReviewDiagnostics implements vscode.CodeActionProvider {
  private readonly collection=vscode.languages.createDiagnosticCollection('CodePilot');
  private source?:Source;
  private findings:Finding[]=[];
  private key='';
  constructor(context:vscode.ExtensionContext,private changed:()=>void){
    context.subscriptions.push(this.collection,
      vscode.languages.registerCodeActionsProvider({scheme:'file'},this,{providedCodeActionKinds:[vscode.CodeActionKind.QuickFix]}),
      vscode.workspace.onDidChangeTextDocument(e=>{
        if(this.source?.uri.toString()===e.document.uri.toString() && e.contentChanges.length)this.clear();
      }),
      vscode.commands.registerCommand('codepilot.localFix',(key:string,index:number)=>{
        if(key===this.key)return this.act(index,true).catch(e=>vscode.window.showWarningMessage(e.message));
      })
    );
  }
  clear(){this.collection.clear();this.source=undefined;this.findings=[];this.key='';}
  update(source:Source|undefined,review:any){
    this.clear();
    if(!source || !review?.issues?.length)return;
    const doc=vscode.workspace.textDocuments.find(d=>d.uri.toString()===source.uri.toString());
    if(!doc || doc.version!==source.version || doc.getText()!==source.fullText)return;
    this.key=randomUUID();this.source=source;
    const before=source.code.split(/\r?\n/),after=(review.code||'').split(/\r?\n/);
    if(after.length===before.length+1 && !after.at(-1))after.pop();
    for(const [index,item] of review.issues.entries()){
      const i=item.line-1;
      if(!Number.isInteger(i) || i<0 || i>=before.length || !before[i].trim())continue;
      const line=source.range.start.line+i;
      const start=i===0?source.range.start.character:0;
      const range=new vscode.Range(line,start,line,start+before[i].length);
      if(!source.range.contains(range) || doc.getText(range)!==before[i])continue;
      const severity=item.severity==='error'?vscode.DiagnosticSeverity.Error:
        item.severity==='warning'?vscode.DiagnosticSeverity.Warning:vscode.DiagnosticSeverity.Information;
      const highlight=new vscode.Diagnostic(range,[item.message,item.suggestion].filter(Boolean).join('\n'),severity);
      highlight.source='CodePilot';
      let edit;
      if(item.original_line===before[i] && item.replacement_line)edit=item.replacement_line;
      else if(!item.original_line && !item.replacement_line && review.code && before.length===after.length && before.every((s,k)=>k===i||s===after[k]))edit=after[i];
      if(!edit?.trim() || edit===before[i] || /[\r\n\0\u2028\u2029]/.test(edit))edit=undefined;
      this.findings.push({highlight,index,edit});
    }
    this.collection.set(source.uri,this.findings.map(item=>item.highlight));
  }
  links(){return this.findings.map(f=>({index:f.index,line:f.highlight.range.start.line+1,edit:f.edit}));}
  provideCodeActions(doc:vscode.TextDocument,range:vscode.Range){
    if(!this.source || this.source.uri.toString()!==doc.uri.toString() || this.source.version!==doc.version)return [];
    return this.findings.filter(f=>f.edit && f.highlight.range.intersection(range)).map(f=>{
      const action=new vscode.CodeAction('CodePilot · 查看并修复此行',vscode.CodeActionKind.QuickFix);
      action.diagnostics=[f.highlight];
      action.command={command:'codepilot.localFix',arguments:[this.key,f.index],title:action.title};
      return action;
    });
  }
  async act(index:number,fix:boolean){
    const source=this.source;
    const found=this.findings.find(i=>i.index===index);
    if(!source || !found)throw new Error('诊断已过期，请重新审查');
    const doc=await vscode.workspace.openTextDocument(source.uri);
    const fresh=()=>this.source===source && doc.uri.toString()===source.uri.toString() &&
      doc.version===source.version && doc.getText()===source.fullText;
    if(!fresh())throw new Error('原文档已变化，无法定位旧结果');
    const range=found.highlight.range;
    const editor=await vscode.window.showTextDocument(doc,{preview:false});
    editor.selection=new vscode.Selection(range.start,range.end);
    editor.revealRange(range,vscode.TextEditorRevealType.InCenterIfOutsideViewport);
    if(!fix || !found.edit)return;
    const confirmed=await vscode.window.showInformationMessage('只替换第 '+(range.start.line+1)+' 行选中内容？',
      {modal:true,detail:'原文\n'+doc.getText(range)+'\n\n建议\n'+found.edit},'应用这一处');
    if(!confirmed)return;
    if(!fresh())throw new Error('原文档已变化，请重新审查');
    const edit=new vscode.WorkspaceEdit();
    edit.replace(source.uri,range,found.edit);
    if(!await vscode.workspace.applyEdit(edit))throw new Error('未能写入修改');
    this.clear();this.changed();
  }
}
