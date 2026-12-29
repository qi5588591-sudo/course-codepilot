import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { existsSync } from 'node:fs';
import { mkdir, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

const run = promisify(execFile);
const platform = process.platform;
export function pythonLocation(home:string) {
  return join(home,'runtime-v1',platform==='win32'?'Scripts/python.exe':'bin/python');
}
export function installed(home:string) {
  return existsSync(join(home,'runtime-v1','ready')) && existsSync(pythonLocation(home));
}

export async function prepare(home:string, bundle:string, progress:(step:string)=>void) {
  if(!existsSync(join(bundle,'backend','managed.py')))throw new Error('安装包缺少后端，请从完整 VSIX 重新安装');
  await mkdir(home,{recursive:true});
  const options = {cwd:home,windowsHide:true,timeout:180000};
  progress('检查 Python 3.11 或更高版本');
  const candidates=platform==='win32'?[['py','-3'],['python']]:[['python3'],['python']];
  let interpreter:string|undefined;
  for(const [command,...args] of candidates) {
    try {
      const check=await run(command,[...args,'-I','-c',
        'import sys, venv; assert sys.version_info >= (3,11); print(sys.executable)'],{...options,timeout:8000});
      interpreter=check.stdout.trim();
      break;
    }catch{ /* try the next installed interpreter */ }
  }
  if(!interpreter)throw new Error('需要安装 Python 3.11+（含 venv），完成后重新打开 VS Code 并重试');
  progress('创建独立 Python 环境');
  try{
    await run(interpreter,['-I','-m','venv',join(home,'runtime-v1')],options);
  }catch{throw new Error('创建虚拟环境失败，请检查 Python venv 组件及用户目录写入权限');}
  progress('从 PyPI 安装后端依赖');
  const python=pythonLocation(home);
  try{
    await run(python,['-I','-m','pip','--isolated','install','--disable-pip-version-check',
      '--only-binary=:all:','--index-url','https://pypi.org/simple','-r',join(bundle,'requirements.txt')],options);
    await run(python,['-I','-c','import uvicorn,fastapi,httpx,pydantic_settings'],options);
  }catch{throw new Error('依赖安装失败，请检查 PyPI 网络连接和 Python 版本后重试。也可连接单独部署的后端。');}
  await writeFile(join(home,'runtime-v1','ready'),'ok');
}

export async function buildImage(bundle:string){
  try{
    await run('docker',['build','--tag','course-codepilot-sandbox:0.1',join(bundle,'sandbox')],
      {cwd:bundle,windowsHide:true,timeout:600000});
  }catch{
    throw new Error('镜像构建失败，请确认 Docker 可用且能下载 Python 镜像和 pytest');
  }
}
