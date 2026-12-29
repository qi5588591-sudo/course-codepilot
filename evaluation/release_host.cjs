// Load the installed VSIX in a disposable profile. The harness extension is empty.
const path=require('node:path'), fs=require('node:fs'), assert=require('node:assert/strict');
const {version}=require('../extension/package.json');
const stage=path.resolve(__dirname,'../build/release-'+version);
const installed=path.join(stage,'extensions','course-project.course-codepilot-'+version);
const mode=process.env.CP_HOST_PHASE;
const origin=process.env.CP_LOOPBACK;
const read=name=>JSON.parse(fs.readFileSync(path.join(stage,name+'.json'),'utf8'));
const write=(name,obj)=>fs.writeFileSync(path.join(stage,name+'.json'),JSON.stringify(obj,null,2));
if(require.main===module){
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  assert.ok(['offline','live'].includes(mode));
  const {runTests}=require('../extension/node_modules/@vscode/test-electron');
  const harness=path.join(stage,'harness');
  fs.mkdirSync(harness,{recursive:true});
  write('harness/package',{name:'release-tester',publisher:'local',version:'1.0.0',engines:{vscode:'^1.90.0'}});
  runTests({vscodeExecutablePath:process.env.CODEPILOT_VSCODE_PATH,
    extensionDevelopmentPath:harness,extensionTestsPath:__filename,
    extensionTestsEnv:{CP_HOST_PHASE:mode,CP_LOOPBACK:origin},
    launchArgs:['--user-data-dir='+path.join(stage,'profile'),'--extensions-dir='+path.join(stage,'extensions'),
      '--disable-gpu','--skip-welcome','--skip-release-notes','--disable-workspace-trust',
      '--disable-telemetry',path.join(stage,'fixtures.code-workspace')]
  }).catch(e=>{console.error(e);process.exitCode=1;});
}
exports.run=async()=>{
  const vs=require('vscode');
  const extension=vs.extensions.getExtension('course-project.course-codepilot');
  assert.equal(path.relative(installed,extension.extensionPath),'');
  assert.equal(extension.packageJSON.version,version);
  const settings=vs.workspace.getConfiguration('codepilot');
  const {assistant}=await extension.activate();
  const relative=path.relative(path.join(stage,'profile'),assistant.home);
  assert.ok(relative && !relative.startsWith('..') && !path.isAbsolute(relative),'isolated profile required');
  const sent=[];
  assistant.send=m=>sent.push(m);
  if(mode==='offline'){
    await settings.update('backendUrl',undefined,vs.ConfigurationTarget.Global);
    const {prepare,installed:ready}=require(path.join(installed,'out/setup.js'));
    if(!ready(assistant.home)){
      await assert.rejects(()=>assistant.connect());
      assert.ok(sent.some(m=>m.firstRun));
      await prepare(assistant.home,assistant.bundle,()=>{});
    }
    const storage=assistant.context.secrets;
    const key='managedDeepSeekKey';
    assert.equal(await storage.get(key),undefined);
    const first=await assistant.connect();
    assert.ok(assistant.backend.managing && !first.model_configured);
    try{
      await assistant.backend.stopOwned();
      await storage.store(key,'fixture-offline-not-an-api-key');
      const configured=await assistant.connect();
      assert.ok(configured.model_configured && configured.model==='deepseek-flash');
    }finally{
      await storage.delete(key);
      await assistant.backend.stopOwned();
    }
    assert.ok(!(await assistant.connect()).model_configured);
    await assistant.backend.stopOwned();
    write('first-run',{isolated:true,unconfigured:true,storedFixture:true,removed:true,modelCalls:0});
    await require('./retrieve.cjs').collect(vs,stage,path.join(installed,'out'));
  }
  await settings.update('backendUrl',origin,vs.ConfigurationTarget.Global);
  const report={version,mode,tasks:[],events:[]};
  const ext={java:'java',cpp:'cpp',rust:'rs',python:'py',javascript:'js',go:'go'};
  for(const [slot,sample] of Object.entries(read('features'))){
    const {task,language,requirement,code='',prefix='',suffix=''}=sample;
    const file=path.join(stage,slot+'.'+ext[language]);
    fs.writeFileSync(file,prefix+code+suffix);
    const doc=await vs.workspace.openTextDocument(file);
    const editor=await vs.window.showTextDocument(doc);
    const pos=doc.positionAt(prefix.length);
    editor.selection=new vs.Selection(pos,doc.positionAt(prefix.length+code.length));
    sent.length=0;
    if(task==='complete'){
      await vs.commands.executeCommand('codepilot.complete');
      for(let i=0;i<400;i++){
        const res=await fetch(origin+'/progress');
        if((await res.json()).includes(slot))break;
        await new Promise(resolve=>setTimeout(resolve,200));
      }
      assert.ok((await (await fetch(origin+'/progress')).json()).includes(slot),'completion did not return');
      await new Promise(resolve=>setTimeout(resolve,500));
      await vs.commands.executeCommand('editor.action.inlineSuggest.hide');
    }else{
      await assistant.handle({action:'run',task,language,requirement,useContext:false,scope:code?'selection':'cursor'});
      const output=sent.find(m=>m.type==='result');
      if(!output)console.error('missing',slot,sent.filter(m=>m.type==='status').map(m=>m.text));
      assert.equal(output?.result?.task,task);
      assert.equal(output.result.language,language);
    }
    assert.equal(doc.getText(),prefix+code+suffix);
    report.tasks.push(slot);
    report.events.push({slot,task,language,output:task==='complete'?'completion provider':'result event',unchanged:!doc.isDirty});
    write(mode+'-host',report);
  }
};
