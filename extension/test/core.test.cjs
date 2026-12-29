const test = require('node:test');
const assert = require('node:assert/strict');
const {languageFor, languageOptions, fileExtension, validSource, modelText, shouldSendFile} = require('../out/core');
test('maps supported editor languages', () => {
  assert.equal(languageFor('python'),'python'); assert.equal(languageFor('cpp'),'cpp'); assert.equal(languageFor('markdown'),'markdown');
});
test('preserves VS Code ids, canonical names and custom languages', () => {
  for (const [source,id] of Object.entries({'C++':'cpp',c:'c','C#':'csharp',Go:'go',Rust:'rust',TSX:'typescriptreact','new-dsl':'new-dsl'}))assert.equal(languageFor(source),id);
  assert.equal(languageFor('../file'),undefined);
  assert.ok(languageOptions(['foo']).some(item=>item.id==='foo'));
  assert.equal(fileExtension('c'),'c');
  assert.equal(fileExtension('foo',[{id:'foo',extensions:['.abc']}]),'abc');
  assert.equal(fileExtension('foo',[{id:'foo',extensions:['../abc']}]),'txt');
});
test('rejects edits based on stale or different documents', () => {
  assert.equal(validSource(2,3,'a','a'),false); assert.equal(validSource(2,2,'a','b'),false); assert.equal(validSource(2,2,'a','a'),true);
});
test('blocks common credential files without blocking normal source code', () => {
  for (const path of ['a/.env','a/.env.local','C:\\x\\secret.key','credentials.json','id_ed25519','.npmrc','.netrc']) assert.equal(shouldSendFile(path),false);
  assert.equal(shouldSendFile('a/main.py'),true);
});
test('formats issue positions and suggestions without HTML interpretation', () => {
  const text = modelText({explanation:'<script>text</script>',issues:[{severity:'warning',line:3,message:'边界',suggestion:'修复'}],suggestions:['rename']});
  assert.match(text,/第 3 行/); assert.match(text,/<script>/); assert.match(text,/rename/);
});
