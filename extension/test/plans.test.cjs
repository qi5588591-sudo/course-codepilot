const test=require('node:test');
const assert=require('node:assert/strict');
const Module=require('node:module');
const load=Module._load;
Module._load=function(id,...args){return id==='vscode'?{}:load.call(this,id,...args);};
const {PlanController}=require('../out/plans');
Module._load=load;

function fixture(mode,states=['ready','completed'],cost=[2,2]){
  const requests=[],messages=[];
  let plan={id:'run',revision:0,status:'draft',mode,cost};
  const ctrl=new PlanController({},async (path,body,signal,preview)=>{
    assert.equal(path,'/api/workflows'+(body.action?'/run':''));
    requests.push(body.action||'create');
    if(!body.action)return plan;
    assert.equal(body.revision,plan.revision);
    const status=body.action==='cancel'?'cancelled':['smart','edit'].includes(body.action)?'draft':states.shift();
    if(body.action==='step')preview({index:0,code:'preview'});
    return plan={...plan,revision:plan.revision+1,status,mode:body.mode||plan.mode};
  },m=>messages.push(m),async()=>{});
  return {ctrl,requests,messages};
}
const signal=new AbortController().signal;
test('accepting generated tests runs Docker only and stops before feedback repair',async()=>{
  const {ctrl,requests}=fixture('auto',['waiting','ready','completed']);
  await ctrl.start({},signal);
  await ctrl.run('approve_tests',signal);
  assert.deepEqual(requests,['create','step','approve_tests']);
  assert.equal(ctrl.current.status,'ready');
  await ctrl.run('step',signal);
  assert.equal(ctrl.current.status,'completed');
});
test('draft waits, smart planning is explicit, confirmation runs until finished',async()=>{
  const {ctrl,requests,messages}=fixture('plan');
  await ctrl.start({},signal);
  assert.deepEqual(requests,['create']);
  const form={mode:'plan',draft:{actions:['review','docs']}};
  ctrl.setForm({id:'other',revision:0,form});
  assert.equal(messages.length,1);
  ctrl.setForm({id:'run',revision:0,form});
  assert.equal(messages.at(-1).type,'planForm');
  await ctrl.run('smart',signal,form);
  assert.deepEqual(requests,['create','smart']);
  assert.equal(ctrl.current.status,'draft');
  await ctrl.run('step',signal,form);
  assert.deepEqual(requests,['create','smart','edit','step','step']);
  assert.equal(messages.filter(m=>m.type==='planPreview').length,2);
});
test('step mode stops after each confirmation',async()=>{
  const {ctrl,requests}=fixture('plan');
  await ctrl.start({},signal);
  await ctrl.run('step',signal,{mode:'step',draft:{}});
  assert.deepEqual(requests,['create','edit','step']);
  assert.equal(ctrl.current.status,'ready');
  await ctrl.run('step',signal);
  assert.equal(ctrl.current.status,'completed');
  await ctrl.run('step',signal);
  assert.equal(requests.length,4);
});
test('auto mode never invokes smart and pauses on failure until explicit retry',async()=>{
  const {ctrl,requests}=fixture('auto',['ready','waiting','completed']);
  await ctrl.start({},signal);
  assert.deepEqual(requests,['create','step','step']);
  assert.equal(ctrl.current.status,'waiting');
  await ctrl.run('retry',signal);
  assert.equal(ctrl.current.status,'completed');
});
test('invalid estimate prevents auto start and cancellation stops future actions',async()=>{
  const {ctrl,requests}=fixture('auto',[],null);
  await ctrl.start({},signal);
  await ctrl.run('cancel');
  await ctrl.run('step',signal);
  assert.deepEqual(requests,['create','cancel']);
});
test('Docker-only retry stops before a subsequent billable step in continuous mode',async()=>{
  const {ctrl,requests}=fixture('plan',['ready','completed']);
  await ctrl.start({},signal);
  ctrl.current.status='waiting';
  ctrl.current.retry_validation=true;
  await ctrl.run('retry',signal);
  assert.deepEqual(requests,['create','retry']);
  assert.equal(ctrl.current.status,'ready');
});
test('lost connection keeps only confirmed steps and disallows future execution and writes',async()=>{
  const {ctrl,requests,messages}=fixture('step');
  await ctrl.start({},signal);
  ctrl.current.steps=[{status:'success',output:{code:'a=1'}},{status:'running'}];
  ctrl.current.draft={goal:'test'};
  ctrl.detach();
  assert.equal(ctrl.current.status,'cancelled');
  assert.ok(ctrl.current.interrupted);
  assert.equal(ctrl.current.steps[0].output.code,'a=1');
  assert.equal(ctrl.current.steps[1].status,'cancelled');
  assert.equal(messages.at(-1).canApply,false);
  await ctrl.run('retry',signal);
  assert.deepEqual(requests,['create']);
});
