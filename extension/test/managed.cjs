// Opt-in integration. Use an isolated profile and the VSIX payload, never the user's project.
const path=require('node:path');
const assert=require('node:assert/strict');
const http=require('node:http');
const {mkdir,writeFile}=require('node:fs/promises');
const out=path.resolve(process.argv[2]||'extension/out');
const {BackendManager,localUrl,readStream}=require(path.join(out,'backend.js'));
const {prepare,installed,pythonLocation}=require(path.join(out,'setup.js'));
const root=path.join(out,'server'), cwd=path.resolve(process.env.CODEPILOT_SETUP_TEST_HOME || 'build/setup-test');
const frames=[];
let calls=0;
const provider=http.createServer((req,res)=>{
  let raw='';
  req.on('data',part=>{raw+=part;});
  req.on('end',()=>{
    ++calls;
    const payload=JSON.parse(raw);
    if(!payload.stream){
      assert.ok(payload.messages[0].content.includes('后续最多 7 次'));
      assert.deepEqual(JSON.parse(payload.messages[1].content),{goal:'review then test',language:'rust'});
      res.setHeader('Content-Type','application/json');
      res.end(JSON.stringify({choices:[{message:{content:JSON.stringify({suggestions:['review','tests','verify','repair']})},finish_reason:'stop'}]}));
      return;
    }
    assert.ok(payload.messages[1].content.includes('rust'));
    if(calls===5)assert.equal(JSON.parse(payload.messages[1].content).project_files[0].content,'fn amount() {}');
    res.setHeader('Content-Type','text/event-stream');
    const event=(content,finish_reason=null)=>'data: '+JSON.stringify({choices:[{delta:{content},finish_reason}]})+'\n\n';
    res.write(event('{"code":"fn 范例'));
    setTimeout(()=>res.end(event('() {}"}','stop')+'data: [DONE]\n\n'),350);
  });
});
async function main(){
  if(await fetch(localUrl+'/health').catch(()=>null))throw Error('Port 8765 in use, test skipped');
  if(!installed(cwd)){
    if(!process.argv.includes('--prepare'))throw Error('Use --prepare to install isolated test dependencies');
    await prepare(cwd,root,console.log);
  }
  await new Promise(resolve=>provider.listen(0,'127.0.0.1',resolve));
  const runtime={python:pythonLocation(cwd),cwd,root,env:{
    CODEPILOT_API_BASE:'http://127.0.0.1:'+provider.address().port,CODEPILOT_API_KEY:'fixture-only',
    CODEPILOT_MODEL:'fixture-only',CODEPILOT_DATABASE:path.join(cwd,'fixture-'+process.pid+'-'+Date.now()+'.sqlite3')}};
  const manager=new BackendManager();
  let starts=0;
  try{
    const launch=()=>manager.connect(localUrl,runtime,()=>starts++);
    const [a,b]=await Promise.all([launch(),launch()]);
    assert.equal(a.version,require('../package.json').version);assert.ok(b.streaming);assert.equal(starts,1);
    await launch();assert.equal(starts,1);
    const task=await fetch(localUrl+'/api/tasks/stream',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({task:'generate',language:'rust',requirement:'sample'})});
    const result=await readStream(task,p=>frames.push(p));
    assert.equal(frames[0].code,'fn 范例');assert.equal(result.code,'fn 范例() {}');assert.equal(calls,1);
    assert.ok(a.workflows);
    const post=(suffix,body)=>fetch(localUrl+'/api/workflows'+suffix,{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const draft={goal:'review then test',actions:['review','tests','verify','repair']};
    let plan=await (await post('',{request:{task:'review',language:'rust',requirement:draft.goal,code:'fn orig() {}'},draft})).json();
    assert.equal(plan.status,'draft');assert.equal(calls,1);
    plan=await readStream(await post('/'+plan.id,{action:'smart',draft,revision:plan.revision}),()=>{});
    assert.equal(plan.status,'draft');assert.equal(calls,2);assert.equal(plan.calls,1);
    assert.ok(plan.message.includes('请核对'));
    for(const state of ['ready','completed']){
      const previews=[];
      plan=await readStream(await post('/'+plan.id,{action:'step',revision:plan.revision}),v=>previews.push(v));
      assert.equal(plan.status,state);assert.ok(previews.some(v=>v.code==='fn 范例'));
    }
    assert.equal(calls,4);assert.equal(plan.calls,3);
    assert.equal(plan.tests,'fn 范例() {}');
    assert.deepEqual(plan.steps.map(s=>s.status),['success','success','skipped','skipped']);
    assert.ok(a.projects);
    const project={main:'src/main.rs',files:[{path:'src/math.rs',content:'fn amount() {}',kind:'import'}]};
    const job={request:{task:'review',language:'rust',requirement:'review',code:'fn main() {}'},
      project,draft:{goal:'review',actions:['review']}};
    const initial=await (await post('',job)).json();
    assert.equal(calls,4);assert.equal(initial.project.main,project.main);
    assert.equal(initial.project.files[0].content,undefined);
    const final=await readStream(await post('/'+initial.id,{action:'step',revision:0}),()=>{});
    assert.equal(final.status,'completed');assert.equal(final.steps[0].context[0].path,'src/math.rs');
    assert.equal(calls,5);
    const usage=async()=>await (await fetch(localUrl+'/api/usage?thread='+plan.thread_id)).json();
    const bill=await usage();
    assert.equal(bill.all.calls,5);assert.equal(bill.thread.calls,3);
    assert.equal(bill.all.missing,5);assert.equal(bill.all.amount,null);
    const save=await fetch(localUrl+'/api/usage/policy',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({rates:{input:1,cached:0.02,output:4},stop:1})});
    assert.ok(save.ok);
    const blocked=await fetch(localUrl+'/api/tasks',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({task:'generate',language:'rust',requirement:'sample'})});
    assert.equal(blocked.status,409);assert.equal(calls,5);
    await manager.stopOwned();
    assert.equal(await fetch(localUrl+'/health').catch(()=>null),null);
    await launch();assert.equal(starts,2);
    assert.ok((await usage()).blocked);
    await manager.stopOwned();
    const receipt={passed:16,provider:'loopback mock SSE + JSON',version:a.version,python:'isolated venv',
      checks:['cold start','shared in-flight startup','reuse','stream preview and final','free local draft','explicit planning goal, language and remaining limits','workflow streaming and call count','non-Python execution skipped','project draft without content echo','project prompt and per-step trace','stop on pipe close','restart','per-thread planning and usage','missing rates stay unknown','stop before request','budget persists after restart']};
    await mkdir('artifacts',{recursive:true});
    await writeFile('artifacts/managed-tests-'+require('../package.json').version+'.json',JSON.stringify(receipt,null,2));
    console.log(receipt);
  }finally{manager.dispose();provider.closeAllConnections();provider.close();}
}
main().catch(err=>{console.error(err);process.exitCode=1;});
