const test=require('node:test');
const assert=require('node:assert/strict');
const {seeds,linkedRules,sensitive,safePath,protectedPath,excerpt,tokens,replaceOnce,rank}=require('../out/projectCore');
test('Python relative, package and test paths are bounded and deduplicable',()=>{
 const hits=seeds('src/orders.py','from .fees import rate\nfrom models.client import User','rate(user)');
 for(const p of ['src/fees.py','models/client.py','tests/test_orders.py','pyproject.toml'])assert.ok(hits.some(h=>h.path===p));
});
test('JS, TS, Java, and local C includes have direct candidates',()=>{
 for(const [file,line,path] of [['a.js',"import {get} from './lib'",'lib.js'],['a.ts',"import './foo'",'foo.ts'],
   ['App.java','import org.test.Fee;', 'src/main/java/org/test/Fee.java'],['src/app.cpp','#include "a.h"','src/a.h']])
   assert.ok(seeds(file,line,'').some(h=>h.path===path));
});
test('project paths and common credential markers filtered',()=>{
 for(const value of ['../x','folder/.env','/config.py','key.pem','D:/demo','node_modules/test.js','tmp\\x','pwd.db','credentials.json'])assert.ok(!safePath(value));
 assert.ok(safePath('业务/订单.py'));assert.ok(sensitive('api_key = "fake-value"'));
 assert.ok(protectedPath('tests/test_shop.py'));assert.ok(protectedPath('payment.spec.ts'));
});
test('bounded symbol snippets retain original line numbers',()=>{
 const fragment=excerpt('def first(): pass\n@cache\ndef price(qty):\n    return qty\nclass Other: pass',{path:'pricing.py',symbol:'price'});
 assert.equal(fragment.start,2);assert.ok(!fragment.content.includes('Other'));assert.equal(tokens('中文test'),4);
});
test('ranking reflects goal and keywords',()=>{
 const f={path:'tests/test_shop.py',kind:'test'};
 assert.ok(rank(f,'测试 shop')>rank(f,'解释'));
});
test('exact multi-file patch preserves CRLF and rejects ambiguous matches',()=>{
 assert.equal(replaceOnce('a\r\nb\r\nc','a\nb','d\ne'),'d\r\ne\r\nc');
 assert.throws(()=>replaceOnce('xxx','x','z'));
 assert.throws(()=>replaceOnce('old','stale','new'));
});
test('local documentation links provide read-only project rules with provenance',()=>{
 const hits=linkedRules('README.md','格式说明见 FORMAT.md。详见 [时区](./docs/时区.md#日期) 和 `docs/Policy.md`，见 FORMAT.md。');
 assert.deepEqual(hits.map(h=>h.path),['FORMAT.md','docs/时区.md','docs/Policy.md']);
 assert.ok(hits.every(h=>h.kind==='rule'&&protectedPath(h.path)&&h.reason.includes('README.md')));
 assert.ok(rank(hits[0],'审查')>rank({kind:'rule',path:'package.json'},'审查'));
});
test('ignore outside, sensitive, generated, test and non-document references',()=>{
 const text=['https://example.org/public.md','[外部](https://example.org/a.md)','见 ../private.md',
   '[跨目录](docs/../notes.md)','见 /other.md','见 C:/keys.md','见 .secrets/tokens.md',
   'see secrets/terms.md','see tests/contract.md','see build/out.md','see run.py',
   '`docs/credentials.md`','`README.md`','[ignore](//example.org/root.md)',
   '![image](image.md)','```md','see wrong.md','```'].join('\n');
 assert.deepEqual(linkedRules('README.md',text),[]);
});
test('documentation discovery is one hop and bounded',()=>{
 assert.deepEqual(linkedRules('docs/rules.md','见 other.md'),[]);
 const many=Array.from({length:20},(_,i)=>'see docs/rule'+i+'.md').join('\n');
 assert.equal(linkedRules('CONTRIBUTING.md',many).length,4);
});
