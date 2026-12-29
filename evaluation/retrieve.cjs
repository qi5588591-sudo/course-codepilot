// Exercise the compiled extension's discovery and inclusion in an isolated, local VS Code host.
const path = require('node:path');
const fs = require('node:fs');
const stage = path.resolve(__dirname, '../build/acceptance-b-20261228');

if (require.main === module) {
  const {runTests} = require('../extension/node_modules/@vscode/test-electron');
  const profile = fs.mkdtempSync(path.join(stage, 'profile-'));
  const exe = process.env.CODEPILOT_VSCODE_PATH;
  if (!exe || !fs.existsSync(exe)) throw Error('Set CODEPILOT_VSCODE_PATH to the installed executable');
  runTests({
    vscodeExecutablePath: exe,
    extensionDevelopmentPath: path.resolve(__dirname, '../extension'),
    extensionTestsPath: __filename,
    launchArgs: ['--user-data-dir='+profile, '--extensions-dir='+path.join(profile,'extensions'),
      '--disable-extensions','--disable-gpu','--skip-welcome','--skip-release-notes','--disable-workspace-trust',
      '--disable-telemetry',path.join(stage,'fixtures.code-workspace')]
  }).catch(e => { console.error(e); process.exitCode=1; });
}

exports.run = async () => {
  const vscode = require('vscode');
  return collect(vscode,stage,path.resolve(__dirname,'../extension/out'));
};

async function collect(vscode,stage,out) {
  const {ProjectSession} = require(path.join(out,'project.js'));
  const {tokens} = require(path.join(out,'projectCore.js'));
  const specs = JSON.parse(fs.readFileSync(path.join(stage,'queries.json'),'utf8'));
  const results = {};
  for (const folder of vscode.workspace.workspaceFolders) {
    const {main, goal} = specs[folder.name];
    if (path.relative(path.join(stage,'workspaces'),folder.uri.fsPath) !== folder.name) throw Error('Unexpected fixture');
    const doc = await vscode.workspace.openTextDocument(vscode.Uri.joinPath(folder.uri,main));
    const code = doc.getText();
    const range = new vscode.Range(doc.positionAt(0),doc.positionAt(code.length));
    const session = await ProjectSession.create({uri:doc.uri,version:doc.version,fullText:code,code,
      language:'python',range,selection:false,position:0},goal,true);
    const {items} = session.state();
    // Identical to the fresh, unpinned selection in extension/media/project.js, with the standard budget.
    let left = 8000;
    const files = items.filter((f,i) => {
      if (i>=5 || f.test || tokens(f.content)>left) return false;
      left -= tokens(f.content);
      return true;
    }).map(f => ({path:f.path}));
    const {project} = await session.prepare({id:session.id, whole:true, budget:8000, files});
    results[folder.name] = {files:project.files,candidates:items.map(({path,kind,reason})=>({path,kind,reason}))};
  }
  fs.writeFileSync(path.join(stage,'retrieved.json'),JSON.stringify(results,null,2));
}
exports.collect=collect;
