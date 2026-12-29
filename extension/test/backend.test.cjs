const test = require('node:test');
const assert = require('node:assert/strict');
const {BackendManager,localUrl,checkedBackend,readStream,NeedsSetup}=require('../out/backend');

test('missing directory, occupied port and remote URL never launch a process',async()=>{
  const saved=global.fetch;
  const manager=new BackendManager();
  try{
    global.fetch=async()=>{throw new Error('refused',{cause:{code:'ECONNREFUSED'}});};
    await assert.rejects(manager.connect(localUrl,''),NeedsSetup);
    await assert.rejects(manager.connect('https://example.invalid','demo'),/自定义/);
    assert.throws(()=>checkedBackend('../workspace'),/本机/);
    global.fetch=async()=>Response.json({status:'ok',version:'fake'});
    await assert.rejects(manager.connect(localUrl,'demo'),/端口/);
    assert.equal(manager.managing,false);
  }finally{global.fetch=saved;manager.dispose();}
});

test('split multibyte data and partial NDJSON are decoded safely',async()=>{
  const frames=[];
  const bytes=new TextEncoder().encode('{"type":"preview","preview":{"code":"中文"}}\n{"type":"result","result":{"id":"x"}}');
  const body=new ReadableStream({start(c){for(const b of bytes)c.enqueue(Uint8Array.of(b));c.close();}});
  const value=await readStream(new Response(body),v=>frames.push(v));
  assert.equal(value.id,'x');
  assert.equal(frames[0].code,'中文');
  await assert.rejects(readStream(new Response('{"type":"error","detail":"测试失败"}\n'),()=>{}),/测试失败/);
  await assert.rejects(readStream(new Response(''),()=>{}),/中断/);
});
