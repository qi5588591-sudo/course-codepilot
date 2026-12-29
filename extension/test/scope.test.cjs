const test=require('node:test');
const assert=require('node:assert/strict');
const Module=require('node:module');
const original=Module._load;
Module._load=function(id,...args){return id==='vscode'?{}:original.call(this,id,...args);};
const {chooseScope,pythonBlock}=require('../out/scope');
Module._load=original;
test('new generation inserts while conversions and source rewrites keep the file',()=>{
  assert.equal(chooseScope('auto','generate','用 Go 实现加法',false),'cursor');
  for(const goal of ['把当前文件转换为 JavaScript','用 Go 重写当前文件','改写成 Go','convert to Rust']){
    assert.equal(chooseScope('auto','generate',goal,false),'file');
  }
  assert.equal(chooseScope('auto','generate','转换为 Go',true),'selection');
  assert.equal(chooseScope('auto','review','优化这个函数',false),'function');
});
test('manual scope wins, and an unknown scope cannot opt into full file',()=>{
  for(const scope of ['selection','file','function','cursor','previous']){
    assert.equal(chooseScope(scope,'generate','用 Rust 重写整个文件',true),scope);
  }
  assert.throws(()=>chooseScope('folder','generate','',false));
});
test('Python fallback respects method boundaries, decorators and nested definitions',()=>{
  const code='class Box:\n    @staticmethod\n    def open(x):\n        def view():\n            return x\n        return view()\n\ndef next(): return 1';
  assert.deepEqual(pythonBlock(code,4),[3,4]);
  assert.deepEqual(pythonBlock(code,5),[1,5]);
  assert.deepEqual(pythonBlock(code,7),[7,7]);
  assert.equal(pythonBlock(code,6),undefined);
  assert.equal(pythonBlock('text = """\ndef fake():\n    pass\n"""',2),undefined);
});
test('Python fallback refuses a truncated parenthesized expression',()=>{
  assert.equal(pythonBlock('def fn():\n    return (\n0\n    )\n',1),undefined);
});
