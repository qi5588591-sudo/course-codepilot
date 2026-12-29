const path = require('node:path');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const root = path.resolve(__dirname,'..');
const extension = path.join(root,'extension');
execFileSync(process.execPath,[path.join(extension,'node_modules/typescript/bin/tsc'),'-p',extension],{stdio:'inherit'});
fs.mkdirSync(path.join(root,'artifacts'),{recursive:true});
// Ship only the runtime code. Never stage a project directory, credentials or databases.
const server=path.join(extension,'out','server');
fs.mkdirSync(path.join(server,'backend'),{recursive:true});
for(const file of fs.readdirSync(path.join(root,'backend')).filter(name=>/^[a-z_]+\.py$/.test(name))){
  fs.copyFileSync(path.join(root,'backend',file),path.join(server,'backend',file));
}
const runtime=fs.readFileSync(path.join(root,'requirements.lock.txt'),'utf8')
  .split(/\r?\n/).filter(line=>line && !/^(pytest|iniconfig|pluggy|pygments)/i.test(line));
fs.writeFileSync(path.join(server,'requirements.txt'),runtime.join('\n')+'\n');
fs.mkdirSync(path.join(server,'sandbox'),{recursive:true});
for(const file of ['Dockerfile','runner.py'])fs.copyFileSync(path.join(root,'sandbox',file),path.join(server,'sandbox',file));
// Package through the official vsce API. Compilation above replaces the npm prepublish hook.
const {createVSIX} = require(path.join(extension,'node_modules/@vscode/vsce'));
const version = require(path.join(extension,'package.json')).version;
createVSIX({cwd:extension,packagePath:path.join(root,'artifacts','course-codepilot-'+version+'.vsix'),
  dependencies:false,prepublish:false,allowMissingRepository:true}).catch(error=>{console.error(error);process.exitCode=1;});
