import {posix} from 'node:path';
import {shouldSendFile} from './core';

export type Kind='definition'|'import'|'reference'|'test'|'rule'|'manual';
export type Hit={path:string;kind:Kind;reason:string;symbol?:string;line?:number;via?:string};
export const budgets=[2000,8000,16000];
export const rules=['CONTRIBUTING.md','README.md','pyproject.toml','requirements.txt','package.json','tsconfig.json','pom.xml','go.mod','Cargo.toml'];
export const weights={manual:100,definition:95,import:88,reference:73,test:81,rule:52};

export function tokens(text:string){
  let ascii=0,other=0;
  for(const ch of text){if(ch.charCodeAt(0)<128)ascii++;else other++;}
  return other+Math.ceil(ascii/3);
}

export function safePath(path:string){
  const parts=path.split('/');
  return path.length<=240 && parts.length<=20 && shouldSendFile(path) && parts.every(p=>
    /^[\p{L}\p{N}_][\p{L}\p{N}_ .+()-]*$/u.test(p)&&!/[. ]$/.test(p)
    && !/^(node_modules|__pycache__|venv|dist|build|out|target|vendor|coverage|secrets?|credentials?)(\.|$)/i.test(p))
    && !/\.(?:zip|lock|log|db|sqlite\d*|map|png|jpe?g|gif|exe|dll|bin|docx?|pdf|vsix|pfx|crt)$/i.test(path);
}
export function sensitive(text:string){
  return /\0|-----BEGIN (?:\w+ )?PRIVATE KEY-----|(?:\b(?:api[_-]?key|access[_-]?token|secret|password)\b["']?\s*[:=]\s*["'][^'"\r\n]{6,}["'])|\b(?:sk-|ghp_)[\w-]{18,}/i.test(text);
}
export function testPath(path:string){
  return /(^|\/)(tests?\/|test_[^/]+$)|_test\.py$|\.(test|spec)\.|Test\.java$/i.test(path);
}
export function protectedPath(path:string){
  return testPath(path)||rules.includes(posix.basename(path))||/\.(json|toml|ini|txt|ya?ml|md)$/i.test(path);
}
export function rank(hit:Hit,goal:string){
  const terms=(goal.toLowerCase().match(/[\w]{3,}/g)||[]);
  const keywords=terms.some(t=>(hit.path+' '+hit.symbol).toLowerCase().includes(t));
  const boost=hit.kind==='test'&&/测试|验证|test|修复/i.test(goal)?10:
    hit.kind==='reference'&&/影响|引用|调用|改动|重构|refactor/i.test(goal)?16:
    hit.kind==='rule'&&/规范|约定|风格|style/i.test(goal)?25:0;
  return weights[hit.kind]+boost+(keywords?8:0)+(hit.via?10:0);
}

// Follow explicit local Markdown references in the already previewable root rule excerpts.
// Paths are candidates only. ProjectSession.read still checks workspace boundaries and content.
export const maxLinkedRules=4;
export function linkedRules(source:string,text:string):Hit[]{
  if(!rules.includes(source)||!source.endsWith('.md'))return [];
  const hits=new Map<string,Hit>();
  let fence='';
  const references=/(?<!!)\[[^\]\n]*\]\(\s*([^\s)]+)\s*\)|`([^`\n]+)`|(?:参见|详见|见|参考|遵循|按照|(?:\bsee|\brefer to|\bfollow)\s+)\s*[:：]?\s*([^\s，。；、,;）)]+?\.md)(?=$|[\s，。；、,;）).])/gi;
  for(const line of text.slice(0,5000).split(/\r?\n/)){
    const marker=line.trimStart().match(/^(`{3,}|~{3,})/)?.[1];
    if(marker){
      if(!fence)fence=marker;
      else if(marker.startsWith(fence))fence='';
      continue;
    }
    if(fence)continue;
    for(const match of line.matchAll(references)){
      const path=(match[1]||match[2]||match[3]).split('#')[0].replace(/^\.\//,'');
      if(!/\.md$/i.test(path)||rules.includes(path)||!safePath(path)||testPath(path))continue;
      hits.set(path,{path,kind:'rule',via:source,reason:source+' · 明确引用的规范'});
      if(hits.size===maxLinkedRules)return [...hits.values()];
    }
  }
  return [...hits.values()];
}

// Resolve known relative module names without globbing the workspace.
export function seeds(main:string,source:string,selection:string):Hit[]{
  const dir=posix.dirname(main),ext=posix.extname(main),base=posix.basename(main,ext);
  const hits:Hit[]=[];
  const add=(path:string,kind:Kind,reason:string,symbol?:string)=>{
    if(path!==main && safePath(path))hits.push({path,kind,reason,symbol});
  };
  const imports:Hit[]=[];
  function module(path:string,symbol?:string){
    if(path!==main && safePath(path))imports.push({path,kind:'import',symbol,reason:'直接导入'+(symbol?' · '+symbol:'')});
  }
  if(ext==='.py'){
    for(const m of source.matchAll(/^\s*(?:from\s+([\w.]+)\s+import\s+([^\n#]+)|import\s+([\w.]+))/gm)){
      const id=m[1]||m[3],dots=id.match(/^\.+/)?.[0].length||0;
      const suffix=id.slice(dots).replaceAll('.','/');
      const dirs=dots?[posix.join(dir,'../'.repeat(dots-1))]:[...new Set(['.',dir])];
      const names=(m[2]||'').replace(/[()]/g,'').split(',').map(n=>n.trim().split(/\s+/)[0]);
      const symbol=names.find(n=>n&&selection.includes(n))||names[0];
      for(const root of dirs){
        const path=posix.join(root,suffix);
        if(suffix){module(path+'.py',symbol);module(posix.join(path,'__init__.py'),symbol);}
        if(symbol)module(posix.join(path,symbol+'.py'),symbol);
      }
    }
    for(const folder of [dir,'tests','test',posix.join(dir,'tests'),posix.join('tests',dir)]){
      for(const file of ['test_'+base+'.py',base+'_test.py'])add(posix.join(folder,file),'test','同名测试');
    }
  }else{
    for(const m of source.matchAll(/(?:from\s*|import\s*|require\(\s*|#include\s*)["']([^'"]+)["']/g)){
      if(!m[1].startsWith('.')&&!m[0].startsWith('#'))continue;
      const file=posix.join(dir,m[1]);
      if(posix.extname(file))module(file);
      else for(const e of new Set([ext,'.ts','.js','.tsx','.jsx'])){module(file+e);module(posix.join(file,'index'+e));}
    }
    for(const m of source.matchAll(/^\s*import\s+([\w.]+)\s*;/gm)){
      const file=m[1].replaceAll('.','/')+'.java';
      module(file);module('src/main/java/'+file);
    }
    for(const suffix of ['.test','.spec','_test','Test'])add(posix.join(dir,base+suffix+ext),'test','同名测试');
  }
  for(const path of rules)add(path,'rule','项目约定或依赖');
  return [...imports.sort((a,b)=>Number(!!b.symbol&&selection.includes(b.symbol))-Number(!!a.symbol&&selection.includes(a.symbol))).slice(0,48),...hits];
}

export function excerpt(text:string,hit:Hit){
  const lines=text.split(/\r?\n/);
  let n=hit.line?hit.line-1:-1;
  if(n<0&&hit.symbol&&/^\w+$/.test(hit.symbol)){
    const def=new RegExp('^\\s*(?:export\\s+)?(?:async\\s+)?(?:def|class|function|const|interface)\\s+'+hit.symbol+'\\b');
    n=lines.findIndex(s=>def.test(s));
  }
  let start=n<0?0:Math.max(0,n-5),end=Math.min(lines.length,start+80);
  if(n>=0 && hit.path.endsWith('.py') && /^(?:async )?(def|class) /.test(lines[n])){
    start=n;
    while(start>0 && lines[start-1].startsWith('@'))start--;
    const next=lines.findIndex((s,i)=>i>n&&/^\S/.test(s));
    end=next<0?Math.min(n+100,lines.length):Math.min(n+100,next);
  }else if(n<0&&hit.kind!=='rule'&&text.length<=4500)return {start:1,content:text};
  return {start:start+1,content:lines.slice(start,end).join('\n').slice(0,5000)};
}
export function replaceOnce(text:string,before:string,after:string){
  const source=text.replace(/\r\n/g,'\n'),needle=before.replace(/\r\n/g,'\n');
  const pos=source.indexOf(needle);
  if(!needle.trim()||!after.trim()||pos<0||source.lastIndexOf(needle)!==pos)throw Error('原文无法唯一匹配');
  const result=source.slice(0,pos)+after.replace(/\r\n/g,'\n')+source.slice(pos+needle.length);
  return text.includes('\r\n')?result.replace(/\n/g,'\r\n'):result;
}
