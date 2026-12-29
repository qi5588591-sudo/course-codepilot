export const taskNames: Record<string, string> = {
  generate: '生成代码', complete: '代码补全', explain: '解释代码', review: '审查与优化',
  tests: '生成测试', docs: 'API 文档', fix: '诊断与修复', naming: '命名建议', suggest: '函数建议'
};
// Presets provide spelling and save defaults. Other VS Code language IDs pass through.
const presets: Record<string, [string,string]> = {
  python:['Python','py'],java:['Java','java'],javascript:['JavaScript','js'],cpp:['C++','cpp'],
  c:['C','c'],typescript:['TypeScript','ts'],javascriptreact:['JSX','jsx'],typescriptreact:['TSX','tsx'],
  csharp:['C#','cs'],fsharp:['F#','fs'],go:['Go','go'],rust:['Rust','rs'],sql:['SQL','sql'],
  matlab:['MATLAB','m'],kotlin:['Kotlin','kt'],ruby:['Ruby','rb'],php:['PHP','php'],swift:['Swift','swift'],
  dart:['Dart','dart'],r:['R','r'],lua:['Lua','lua'],shellscript:['Shell','sh'],powershell:['PowerShell','ps1'],
  html:['HTML','html'],css:['CSS','css'],vue:['Vue','vue'],json:['JSON','json'],yaml:['YAML','yaml'],
  markdown:['Markdown','md'],scala:['Scala','scala'],'objective-c':['Objective-C','m'],plaintext:['纯文本','txt']
};
const aliases=new Map(Object.entries(presets).map(([id,[title]])=>[title.toLowerCase(),id]));
for(const [name,id] of Object.entries({js:'javascript',ts:'typescript',py:'python',golang:'go',rs:'rust',sh:'shellscript',bash:'shellscript',md:'markdown'}))aliases.set(name,id);
export function languageFor(id:string):string|undefined{
  const name=id.trim().toLowerCase();
  if(!/^[a-z0-9][a-z0-9_.+#-]{0,63}$/.test(name) || name==='auto')return undefined;
  return aliases.get(name) || name;
}
export function displayLanguage(id:string):string{
  return Object.hasOwn(presets,id)?presets[id][0]:id;
}
export function languageOptions(registered:string[]){
  return [...new Set([...Object.keys(presets),...registered.map(languageFor).filter((id):id is string=>!!id)])]
    .map(id=>({id,title:displayLanguage(id)}));
}
export function fileExtension(id:string,contributions:any[]=[]):string{
  if(Object.hasOwn(presets,id))return presets[id][1];
  const suffix=contributions.find(item=>item?.id===id)?.extensions?.[0];
  return typeof suffix==='string' && /^\.[a-z0-9_+-]{1,20}$/i.test(suffix)?suffix.slice(1):'txt';
}
export function validSource(version: number, currentVersion: number, uri: string, currentUri: string): boolean {
  return version === currentVersion && uri === currentUri;
}
export function modelText(result: any): string {
  return [result.explanation || '', result.documentation || '',
    ...(result.issues || []).map((i: any) => `[${i.severity}] ${i.line ? '第 ' + i.line + ' 行 ' : ''}${i.message}\n${i.suggestion || ''}`),
    ...(result.suggestions || [])].filter(Boolean).join('\n\n');
}
export function shouldSendFile(name: string): boolean {
  return !/(^|[\\/])(\.env(?:\..*)?|.*\.(pem|key|p12|pfx)|id_(?:rsa|ed25519|dsa|ecdsa)|\.npmrc|\.pypirc|\.netrc|credentials(?:\..*)?)$/i.test(name);
}
