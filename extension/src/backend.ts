import { spawn, ChildProcess } from 'node:child_process';
import { existsSync } from 'node:fs';
import { isAbsolute, join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

export class NeedsSetup extends Error {}
export const localUrl = 'http://127.0.0.1:8765';
export type Runtime = {python:string; cwd:string; root:string; env?:Record<string,string>};
export type Health = {status: string; model_configured: boolean; model: string; version: string; streaming?: boolean; workflows?: boolean; projects?: boolean; usage?:boolean};

export function checkedBackend(root: string) {
  if (!root || !isAbsolute(root) || /^[/\\]{2}/.test(root)) throw new Error('请选择本机 CodePilot 工程根目录');
  const python = join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
  if (!existsSync(python) || !existsSync(join(root, 'backend/managed.py')) || !existsSync(join(root, 'backend/main.py'))) {
    throw new Error('目录中缺少 .venv 或新版 backend，请先按 README 准备工程');
  }
  return python;
}

async function probe(url:string): Promise<Health | undefined> {
  let response:Response;
  try {
    response = await fetch(url + '/health',{signal:AbortSignal.timeout(url===localUrl?1800:6000),redirect:'error'});
  } catch (e:any) {
    if(e.cause?.code==='ECONNREFUSED') return undefined;
    throw new Error('后端暂时无法访问，请检查服务地址和网络');
  }
  const health:any = await response.json().catch(()=>null);
  if (!response.ok || health?.status!=='ok' || typeof health.model_configured!=='boolean' ||
      !(health.service==='course-codepilot' || (health.execution==='docker-only' && health.version))) {
    throw new Error('当前地址未提供 CodePilot 服务，请检查端口占用和后端地址');
  }
  return health;
}

/** Only start the explicitly registered directory. Never use the workspace or invoke a shell. */
export class BackendManager {
  private connecting?: {url:string; promise:Promise<Health>};
  private owned?: ChildProcess;
  private closed = false;

  get managing(){ return !!this.owned; }

  async stopOwned(){
    const child=this.owned;
    if(!child)return;
    await new Promise<void>((resolve,reject)=>{
      const timer=setTimeout(()=>reject(new Error('后端仍在处理请求，稍后重试')),10000);
      child.once('exit',()=>{clearTimeout(timer);resolve();});
      child.stdin?.end();
    });
  }

  connect(url:string, approvedRoot:string|Runtime, starting:()=>void = ()=>{}):Promise<Health> {
    if(this.connecting?.url===url)return this.connecting.promise;
    const promise=this.open(url,approvedRoot,starting).finally(()=>{
      if(this.connecting?.promise===promise)this.connecting=undefined;
    });
    this.connecting={url,promise};
    return promise;
  }

  private async open(url:string, root:string|Runtime, starting:()=>void):Promise<Health> {
    const ready=await probe(url);
    if(ready)return ready;
    if(url!==localUrl)throw new Error('自定义后端未连接，请手动启动后重试');
    if(!root)throw new NeedsSetup('首次使用，请先准备本机后端');
    if(this.closed)throw new Error('插件已关闭');
    const runtime:Runtime=typeof root==='string'?{python:checkedBackend(root),root,cwd:root}:root;
    const env={...process.env,PYTHONUTF8:'1',PYTHONNOUSERSITE:'1',PYTHONPATH:''};
    if(runtime.env){
      for(const key of Object.keys(env))if(key.toUpperCase().startsWith('CODEPILOT_'))Reflect.deleteProperty(env,key);
      Object.assign(env,runtime.env);
    }
    starting();
    if(!this.owned){
      const child=spawn(runtime.python,['-I','-B',join(runtime.root,'backend','managed.py')],{
        cwd:runtime.cwd,windowsHide:true,shell:false,stdio:['pipe','ignore','ignore'],env
      });
      this.owned=child;
      const release=()=>{if(this.owned===child)this.owned=undefined;};
      child.once('exit',release);
      child.once('error',release);
      child.stdin?.on('error',()=>{ /* process already exited */ });
    }
    for(let i=0;i<60 && !this.closed;i++){
      await delay(200);
      const health=await probe(url);
      if(health)return health;
      if(!this.owned)break;
    }
    throw new Error('启动失败，请检查虚拟环境和端口，或运行 scripts/start.ps1 查看日志');
  }

  dispose(){
    this.closed=true;
    this.owned?.stdin?.end();
  }
}

export async function readStream(response:Response, preview:(value:any)=>void) {
  if(!response.body)throw new Error('后端没有返回数据流');
  const reader=response.body.getReader();
  const decoder=new TextDecoder();
  let tail='';
  try{
    while(true){
      const {done,value}=await reader.read();
      tail+=decoder.decode(value,{stream:!done});
      const lines=tail.split('\n');
      tail=done?'':lines.pop()!;
      for(const line of lines){
        if(!line.trim())continue;
        const event=JSON.parse(line);
        if(event.type==='preview')preview(event.preview);
        else if(event.type==='error')throw new Error(String(event.detail || '生成失败'));
        else if(event.type==='result' && event.result?.id)return event.result;
      }
      if(done)throw new Error('输出提前中断，未收到完整结果');
    }
  }finally{
    await reader.cancel().catch(()=>{});
    reader.releaseLock();
  }
}
