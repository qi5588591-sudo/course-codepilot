import * as vscode from 'vscode';
import type {Snapshot} from './project';
import {sensitive} from './projectCore';

export type Scope = 'auto'|'cursor'|'function'|'selection'|'file'|'previous';
const names:Record<Scope,string>={auto:'自动',cursor:'光标插入',function:'当前函数',selection:'选中代码',file:'当前文件',previous:'上一版代码'};

export function chooseScope(scope:string|undefined, task:string, question:string, selected:boolean):Scope {
  if(scope && !Object.hasOwn(names,scope))throw Error('代码范围无效，请重新选择');
  if(scope && scope!=='auto')return scope as Scope;
  if(/(?:整个|当前|整份|本|这个|全部)(?:源|代码)?文件|全文|\b(?:entire|whole|current) file\b/i.test(question))return 'file';
  if(selected)return 'selection';
  if(/(?:这个|当前|光标所在|此|该)(?:方法|函数)|\b(?:this|current) (?:function|method)\b/i.test(question))return 'function';
  if(task==='generate'&&!/(?:改写|重写|翻译成|转成|转换为|转换成|改为|改成|转为|这段代码|已有代码|\b(?:rewrite|convert|translate)\b)/i.test(question))return 'cursor';
  return task==='generate'?'file':'auto';
}

export function needsProjectPreview(goal:string):boolean{
  return /整个项目|整个工程|全项目|跨文件|整个工作区|项目中所有|多个文件|\b(?:whole project|across files|entire workspace)\b/i.test(goal);
}

// For a basic Python file without a language service, only take an unambiguous def block.
export function pythonBlock(text:string,line:number):[number,number]|undefined{
  const lines=text.split(/\r?\n/);
  if(/\t/.test(text)||lines.some(s=>/'''|"""/.test(s)&&!/^\s*(?:""".*"""|'''.*''')\s*$/.test(s)))return;
  for(let i=line;i>=0;i--){
    const match=/^( *)(?:async +)?def +[^\s(]+\s*\(.*\)\s*(?:->[^:]*)?:/.exec(lines[i]);
    if(!match)continue;
    const depth=match[1].length;
    let end=i, start=i;
    for(let j=i+1;j<lines.length;j++){
      if(!lines[j].trim())continue;
      if(lines[j].search(/\S/)<=depth)break;
      end=j;
    }
    // Column-zero continuation lines can look like the end of a block.
    const body=lines.slice(i,end+1).join('\n');
    if(/\\\s*$/m.test(body)||[...body].reduce((level,ch)=>level+('([{'.includes(ch)?1:')]}'.includes(ch)?-1:0),0)!==0)return;
    while(start>0 && lines[start-1].startsWith(match[1]+'@'))start--;
    if(start<=line && line<=end)return [start,end];
  }
}

async function enclosing(doc:vscode.TextDocument, position:vscode.Position, text:string){
  const ranges:vscode.Range[]=[];
  const visit=(symbols:vscode.DocumentSymbol[])=>{
    for(const symbol of symbols){
      if(!symbol.range?.contains(position))continue;
      if([vscode.SymbolKind.Function,vscode.SymbolKind.Method,vscode.SymbolKind.Constructor].includes(symbol.kind))
        ranges.push(symbol.range);
      if(symbol.children?.length)visit(symbol.children);
    }
  };
  try {
    const symbols=await Promise.race([
      vscode.commands.executeCommand<vscode.DocumentSymbol[]>('vscode.executeDocumentSymbolProvider',doc.uri),
      new Promise<undefined>(resolve=>setTimeout(resolve,1200))
    ]);
    if(symbols)visit(symbols);
  }catch{ /* Language providers are optional. */ }
  const range=ranges.at(-1);
  if(range){
    const end=range.end.character===0&&range.end.line>range.start.line?range.end.line-1:range.end.line;
    const before=doc.lineAt(range.start.line).text.slice(0,range.start.character);
    if(before.trim() || (end===range.end.line && doc.lineAt(end).text.slice(range.end.character).trim()))return;
    return new vscode.Range(doc.lineAt(range.start.line).range.start,doc.lineAt(end).range.end);
  }
  if(doc.languageId==='python'){
    const block=pythonBlock(text,position.line);
    if(block)return new vscode.Range(doc.lineAt(block[0]).range.start,doc.lineAt(block[1]).range.end);
  }
}

export async function resolveScope(source:Snapshot|undefined, choice:string|undefined, task:string, goal:string,
    approve:(name:string,lines:number,chars:number)=>Promise<boolean>){
  const desired=chooseScope(choice,task,goal,!!source?.selection);
  if(!source){
    if(desired!=='cursor' && desired!=='auto')throw Error('请先打开保存过的源代码文件');
    return {source:undefined,label:'新建文件'};
  }
  const doc=vscode.workspace.textDocuments.find(d=>d.uri.toString()===source.uri.toString());
  const unchanged=()=>doc&&!doc.isClosed&&doc.version===source.version&&doc.getText()===source.fullText;
  if(!doc||!unchanged())throw Error('文件已经修改，请重新发送');
  const pos=doc.positionAt(source.position);
  let scope=desired, range=source.range;
  if(scope==='cursor'){
    if(task!=='generate')throw Error('光标插入用于生成代码。分析现有代码请改选其他范围。');
    range=new vscode.Range(pos,pos);
  }else if(scope==='selection'){
    if(!source.selection)throw Error('还没有选中代码，请先选择代码段');
  }else if(scope==='function'||scope==='auto'){
    const block=await enclosing(doc,pos,source.fullText);
    if(!unchanged())throw Error('定位函数期间文件已变化，请重新发送');
    if(block){range=block;scope='function';}
    else if(choice==='function')throw Error('无法准确定位函数，请手动选中代码或改选当前文件');
    else scope='file';
  }
  if(scope==='file')range=new vscode.Range(doc.positionAt(0),doc.positionAt(source.fullText.length));
  const code=doc.getText(range);
  if(code.length>60000||sensitive(code))throw Error('所用代码过长或含疑似凭据，请缩小范围');
  const file=source.uri.path.split('/').pop()||'当前文件';
  const autoWholeFunction=scope==='function'&&(!choice||choice==='auto')&&!source.selection&&
    code.trim()===source.fullText.trim();
  if(((scope==='file'&&choice!=='file')||autoWholeFunction)&&code){
    if(!await approve(file,doc.lineCount,source.fullText.length))throw Error('已取消全文发送，可手动选择范围');
    if(!unchanged())throw Error('确认期间文件已变化，请重新发送');
  }
  const span=scope==='cursor'?'第 '+(pos.line+1)+' 行':'第 '+(range.start.line+1)+'–'+
    (range.end.character===0&&range.end.line>range.start.line?range.end.line:range.end.line+1)+' 行';
  return {source:{...source,range,code,selection:scope!=='cursor',functionBlock:scope==='function'},label:file+' · '+names[scope]+' · '+span};
}
