/* Native VS Code host integration, executed only by test/run-host.cjs. */
import * as vscode from 'vscode';
import * as assert from 'assert';
import * as http from 'http';
import * as fs from 'fs/promises';
import * as os from 'os';
import * as path from 'path';

export async function run(): Promise<void> {
  let hold = false;
  let plan:any;const workflowRequests:any[]=[];
  const requests: any[] = [];
  const server = http.createServer((req,res)=>{
    let body=''; req.on('data',chunk=>body+=chunk);
    req.on('end',()=>{
      if (req.url?.startsWith('/api/tasks') && hold) return;
      let data: any;
      if (req.url === '/health') data={status:'ok',model_configured:true,model:'integration-fixture',service:'course-codepilot',version:'1.0.1',streaming:true,workflows:true,projects:true};
      else if (req.url?.startsWith('/api/history')) data=[];
      else if(req.url==='/api/intent'&&JSON.parse(body).text==='帮我处理一下')
        data={task:'explain',language:'python',plan:['explain'],clarification:'请确认'};
      else if (req.url === '/api/intent') data={task:'tests',language:'python',
        ...(JSON.parse(body).text==='用改进版写测试并验证'?{plan:['tests','verify']}:{})};
      else if(req.url==='/api/workflows'){
        const start=JSON.parse(body);workflowRequests.push(start);
        data=plan={id:'fixture-plan',revision:0,status:'draft',mode:start.mode,language:'python',
          cost:[1,1],calls:0,code:start.request.code,index:0,steps:[{action:'tests'},{action:'verify'}],
          thread_id:start.request.thread_id,draft:start.draft};
        if(start.project)plan.project={...start.project,main_editable:true,changes:[]};
      }
      else if(req.url==='/api/workflows/fixture-plan/verify-selection'){
        const choice=JSON.parse(body);
        requests.push(choice);
        data={id:plan.id,...choice,validation:{status:'failed',output:'2 failed',tests_sha256:'test',inputs_sha256:'selected'}};
      }
      else if(req.url==='/api/workflows/fixture-plan'){
        const command=JSON.parse(body);workflowRequests.push(command);
        assert.equal(command.revision,plan.revision++);
        if(command.action==='step'){
          ++plan.index;
          plan.status=plan.index===1?'ready':'completed';
          plan.calls=1;
          if(plan.project && plan.index===2){
            plan.test_source='fixed';plan.validation={status:'passed',tests_sha256:'test',inputs_sha256:'whole'};
            plan.code=plan.code.replace('qty * rate()', 'rate() * qty');
            plan.project.changes=[{path:'pricing.py',before:'return 2',after:'return 3'}];
          }
        }
        res.setHeader('Content-Type','application/x-ndjson');
        res.end(JSON.stringify({type:'result',result:plan})+'\n');return;
      }
      else if (req.url?.startsWith('/api/conversations/')) data=[{requirement:'旧消息',result:{task:'review',code:'old',language:'python'}}];
      else if (req.url === '/api/repair') {
        const code=JSON.parse(body).code;
        data={id:'fixture-repair',status:'passed',final_code:code,model:'integration-fixture',
          rounds:[{round:0,code,validation:{status:'failed',output:'1 failed'}},
            {round:1,code:code+'# fixed',validation:{status:'passed',output:'1 passed'}}]};
        data.final_code=data.rounds[1].code;
      }
      else if (req.url === '/api/verify') {
        requests.push(JSON.parse(body));
        data={status:'unavailable',output:'Docker unavailable fixture',tests_sha256:'fixed'};
      }
      else {
        const payload=JSON.parse(body);requests.push(payload);
        data={id:'fixture',task:payload.task,language:payload.language,code:payload.task==='tests'?'def test_add(): assert True':payload.task==='review'?'def add(a,b): return a+b\n':'def add(a, b):\n    return a + b\n',explanation:'集成测试模拟模型',issues:[],suggestions:[],documentation:'# API',verification:'未验证',model:'integration-fixture',usage:{},duration_ms:1};
      }
      if(req.url === '/api/tasks/stream'){
        res.setHeader('Content-Type','application/x-ndjson');
        res.write(JSON.stringify({type:'preview',preview:{code:'def add'}})+'\n');
        res.end(JSON.stringify({type:'result',result:data})+'\n');return;
      }
      res.setHeader('Content-Type','application/json');res.end(JSON.stringify(data));
    });
  });
  await new Promise<void>(resolve=>server.listen(0,'127.0.0.1',resolve));
  const dir=await fs.mkdtemp(path.join(os.tmpdir(),'codepilot-host-'));
  let passed=0;
  try {
    const port=(server.address() as any).port;
    await vscode.workspace.getConfiguration('codepilot').update('backendUrl',`http://127.0.0.1:${port}`,vscode.ConfigurationTarget.Global);
    const extension=vscode.extensions.getExtension('course-project.course-codepilot');
    assert.ok(extension,'extension is installed in development host');
    const api=await extension.activate();
    const assistant=api.assistant as any;
    const messages: any[]=[];
    assistant.send=(message:any)=>{messages.push(message);assistant.plans.relay(message);};
    const file=path.join(dir,'source.py');await fs.writeFile(file,'# existing\n');
    let doc=await vscode.workspace.openTextDocument(file);
    let editor=await vscode.window.showTextDocument(doc);
    editor.selection=new vscode.Selection(new vscode.Position(1,0),new vscode.Position(1,0));
    const firstApproval=assistant.approveFile;
    const initialTask={action:'run',task:'generate',language:'python',requirement:'加法',useContext:true};
    assistant.approveFile=async()=>false;
    await assistant.handle(initialTask);
    assert.equal(requests.length,0);passed++;
    assistant.approveFile=async()=>true;
    await assistant.handle(initialTask);
    assert.equal(requests.at(-1).code,''); assert.equal(assistant.result.verification,'未验证');passed++;
    assert.ok(messages.some(m=>m.type==='preview' && m.value.code==='def add'));passed++;
    await assistant.handle({action:'preview'});passed++;
    // Restore the original editor after diff preview, then apply to captured location.
    editor=await vscode.window.showTextDocument(doc);
    await assistant.handle({action:'apply'});
    assert.equal(doc.getText(),'# existing\ndef add(a, b):\n    return a + b\n');passed++;
    editor.selection=new vscode.Selection(new vscode.Position(1,0),doc.positionAt(doc.getText().length));
    await assistant.handle({action:'run',task:'review',language:'python',requirement:'审查',useContext:true});
    assistant.approveFile=firstApproval;
    await editor.edit(edit=>edit.insert(new vscode.Position(0,0),'# user change\n'));
    const changed=doc.getText();await assistant.handle({action:'apply'});
    assert.equal(doc.getText(),changed);assert.ok(messages.some(m=>m.type==='status' && /已经修改/.test(m.text)));passed++;
    editor.selection=new vscode.Selection(new vscode.Position(2,0),doc.positionAt(doc.getText().length));
    assistant.contextFiles=[{path:'helper.py',content:'private context'}];
    await assistant.handle({action:'run',task:'review',language:'python',requirement:'检查选区',
      useContext:false,errorLog:'previous crash'});
    const standalone=requests.at(-1);
    assert.equal(standalone.code,doc.getText(editor.selection));
    assert.equal(standalone.use_context,false);
    assert.equal(standalone.error_log,'');
    for(const key of ['prefix','suffix','context_files'])assert.ok(!(key in standalone));
    passed++;
    await assistant.handle({action:'verify',tests:'def test_x(): assert True'});
    assert.ok(messages.some(m=>m.type==='validation' && /未验证/.test(m.status)));passed++;
    await assistant.handle({action:'repair',tests:'def test_x(): assert True'});
    await assistant.handle({action:'roundDiff',id:'fixture-repair',round:1});
    assert.deepEqual([...assistant.previews.values()].slice(-2),[assistant.result.repairRounds[0].code,assistant.result.code]);
    assert.equal(doc.getText(),changed);passed++;
    editor=await vscode.window.showTextDocument(doc);
    editor.selection=new vscode.Selection(new vscode.Position(2,0),doc.positionAt(doc.getText().length));
    const before=requests.length;
    const picked=doc.getText(editor.selection);
    await vscode.commands.executeCommand('codepilot.review');
    const quick=requests.at(-1);
    assert.equal(requests.length,before+1);
    assert.ok(quick.thread_id && quick.thread_id!==standalone.thread_id);
    assert.equal(quick.task,'review');assert.equal(quick.language,'python');
    assert.equal(quick.code,picked);assert.ok(!quick.use_context && !quick.context_files);passed++;
    const prior=editor.selection;
    const issue={line:2,message:'检查加法',severity:'warning',original_line:'    return a + b',replacement_line:'    return (a + b)'};
    const reviewed={issues:[issue,{...issue,line:99}],code:picked.replace(issue.original_line,issue.replacement_line)};
    assistant.diagnostics.update(assistant.source,reviewed);
    assert.deepEqual(assistant.diagnostics.links(),[{index:0,line:4,edit:issue.replacement_line}]);
    assert.equal(assistant.diagnostics.provideCodeActions(doc,prior)[0].command.command,'codepilot.localFix');passed++;
    await assistant.diagnostics.act(0,false);
    assert.equal(doc.getText(editor.selection),issue.original_line);passed++;
    editor.selection=prior;
    assistant.diagnostics.update(assistant.source,{...reviewed,issues:[{...issue,original_line:'stale text'}]});
    assert.equal(assistant.diagnostics.provideCodeActions(doc,prior).length,0);passed++;
    const candidate=assistant.result.code;
    assert.notEqual(candidate,picked);
    await assistant.handle({action:'run',task:'auto',language:'auto',requirement:'给改进版写测试',follow:true});
    assert.equal(requests.at(-1).thread_id,quick.thread_id);
    assert.equal(requests.at(-1).code,candidate);assert.equal(requests.at(-1).task,'tests');
    assert.equal(assistant.turns.length,2);passed++;
    await assistant.handle({action:'verify',tests:assistant.result.code});
    assert.equal(requests.at(-1).code,candidate);assert.equal(requests.at(-1).tests,'def test_add(): assert True');
    await assistant.handle({action:'run',task:'auto',language:'auto',requirement:'用改进版写测试并验证',follow:true,mode:'step'});
    assert.equal(workflowRequests.length,1);
    const start=workflowRequests[0];
    assert.equal(start.request.code,candidate);assert.equal(start.comparison_code,picked);
    assert.equal(start.request.thread_id,quick.thread_id);
    assert.equal(assistant.plans.current.status,'draft');passed++;
    const confirm=(revision:number)=>assistant.handle({action:'planAction',id:'fixture-plan',revision,op:'step',
      ...(revision===0?{form:{mode:'step',draft:start.draft}}:{})});
    await confirm(0);
    assert.equal(assistant.plans.current.index,1);assert.equal(workflowRequests.length,3);
    await confirm(0);
    assert.equal(workflowRequests.length,3);passed++;
    await confirm(2);
    assert.equal(assistant.plans.current.status,'completed');
    assert.equal(assistant.replacement(),candidate);assert.equal(doc.getText(),changed);passed++;
    await assistant.handle({action:'apply'});
    assert.equal(doc.getText(),'# user change\n# existing\n'+candidate);passed++;
    await assistant.handle({action:'loadHistory',threadId:quick.thread_id});
    assert.equal(assistant.candidate,'old');assert.equal(assistant.source,undefined);
    await assistant.handle({action:'apply'});
    assert.equal(doc.getText(),'# user change\n# existing\n'+candidate);passed++;
    await assistant.handle({action:'reset'});
    assert.equal(assistant.turns.length,0);assert.ok(!assistant.candidate && !assistant.contextFiles.length);passed++;
    editor=await vscode.window.showTextDocument(doc);
    editor.selection=new vscode.Selection(new vscode.Position(1,0),doc.positionAt(doc.getText().length));
    await assistant.handle({action:'run',task:'generate',language:'Rust',requirement:'转换为 Rust'});
    assert.equal(requests.at(-1).language,'rust');assert.equal(requests.at(-1).source_language,'python');
    assert.equal(assistant.source,undefined);
    const current=doc.getText();
    await assistant.handle({action:'apply'});assert.equal(doc.getText(),current);passed++;
    editor.selection=new vscode.Selection(new vscode.Position(2,4),new vscode.Position(2,4));
    const approvals:string[]=[];
    const previous=assistant.approveFile;
    assistant.approveFile=async(name:string)=>{approvals.push(name);return false;};
    const conversion={action:'run',task:'generate',language:'javascript',requirement:'把当前文件转换为 JavaScript'};
    const sent=requests.length;
    await assistant.handle({...conversion,action:'inspect'});
    const disclosure=messages.filter(m=>m.type==='privacyPreview').at(-1);
    assert.equal(disclosure.parts[1].text,doc.getText());
    assert.equal(requests.length,sent);assert.equal(approvals.length,0);passed++;
    await assistant.handle(conversion);
    assert.equal(requests.length,sent);assert.deepEqual(approvals,['source.py']);passed++;
    await assistant.handle({...conversion,scope:'file'});
    assert.equal(requests.at(-1).code,doc.getText());assert.equal(approvals.length,1);passed++;
    assistant.approveFile=async()=>true;
    await assistant.handle(conversion);
    assert.equal(requests.at(-1).code,doc.getText());assert.equal(assistant.source,undefined);passed++;
    assistant.approveFile=previous;
    await assistant.handle({action:'run',scope:'function',task:'explain',language:'python',requirement:'解释这个函数'});
    assert.equal(requests.at(-1).code,candidate.trimEnd(),JSON.stringify(messages.at(-2)));passed++;
    await assistant.handle({action:'run',task:'auto',language:'auto',requirement:'帮我处理一下',mode:'auto'});
    assert.equal(assistant.plans.current?.mode,'plan');assert.equal(assistant.plans.current?.status,'draft');passed++;
    assistant.reset();
    const go=path.join(dir,'sample.go');
    await fs.writeFile(go,'package demo\nfunc Add(a, b int) int { return a + b }');
    const goDoc=await vscode.workspace.openTextDocument(go);
    const goEditor=await vscode.window.showTextDocument(goDoc);
    goEditor.selection=new vscode.Selection(new vscode.Position(1,0),goDoc.positionAt(goDoc.getText().length));
    await vscode.commands.executeCommand('codepilot.explain');
    assert.equal(requests.at(-1).language,'go');
    assert.equal(requests.at(-1).code,goDoc.getText(goEditor.selection));passed++;
    await assistant.handle({action:'run',task:'tests',language:'python',requirement:'跨语言测试'});
    assert.equal(assistant.candidateLanguage,'go');
    assert.ok(!messages.filter(m=>m.type==='result').at(-1).canVerify);passed++;
    const old=assistant.result;
    hold=true;
    assistant.approveFile=async()=>true;
    const pending=assistant.handle({action:'run',task:'generate',language:'python',requirement:'cancel',useContext:true});
    setTimeout(()=>void assistant.handle({action:'cancel'}),200);
    await pending;
    assert.equal(assistant.result,old);assert.equal(assistant.controller,undefined);passed++;
    assert.ok(messages.some(m=>m.type==='status' && /已取消/.test(m.text)));
    hold=false;
    assistant.approveFile=firstApproval;
    await assistant.handle({action:'reset'});
    const root=vscode.workspace.workspaceFolders![0].uri.fsPath;
    const moduleFile=path.join(root,'pricing.py'),mainFile=path.join(root,'order.py');
    await fs.writeFile(mainFile,'from pricing import rate\n\ndef total(qty):\n    return qty * rate()\n');
    await fs.writeFile(moduleFile,'def rate():\n    return 2\n');
    await fs.writeFile(path.join(root,'test_order.py'),'from order import total\ndef test_total(): assert total(3)==9\n');
    await fs.mkdir(path.join(root,'docs'));
    await fs.writeFile(path.join(root,'README.md'),'收费依据见 [区域规则](docs/regions.md#prices)。另见 local.md。');
    await fs.writeFile(path.join(root,'docs','regions.md'),'费率按区域选择。见 nested.md。');
    await fs.writeFile(path.join(root,'local.md'),'password = "fixture-only-value"');
    await fs.writeFile(path.join(root,'nested.md'),'Only a second-hop reference.');
    const mainDoc=await vscode.workspace.openTextDocument(mainFile);
    await vscode.window.showTextDocument(mainDoc);
    const projectGoal={action:'run',language:'auto',task:'auto',requirement:'跨文件审查并验证',mode:'auto'};
    const count=requests.length;
    assistant.approveProject=async()=>false;
    await assistant.handle(projectGoal);
    assert.ok(!assistant.projectDraft);assert.equal(requests.length,count);passed++;
    assistant.approveProject=async()=>true;
    await assistant.handle(projectGoal);
    assert.equal(requests.length,count);assert.ok(assistant.projectDraft);passed++;
    const prepared=messages.filter(m=>m.type==='projectContext').at(-1)?.project;
    assert.ok(prepared,JSON.stringify(messages.at(-1)));
    assert.equal(prepared.main,'order.py');
    assert.ok(prepared.items.find((f:any)=>f.path==='pricing.py').writable);
    assert.ok(!prepared.items.find((f:any)=>f.path==='test_order.py').writable);passed++;
    const guide=prepared.items.find((f:any)=>f.path==='docs/regions.md');
    assert.ok(guide&&guide.kind==='rule'&&!guide.writable&&guide.reason.includes('README.md'));passed++;
    assert.ok(!prepared.items.some((f:any)=>f.path==='nested.md'||f.path==='local.md'));passed++;
    await assert.rejects(assistant.projectDraft.prepare({id:prepared.id,whole:true,budget:8000,
      files:[{path:guide.path,editable:true}]}),/仅供参考/);passed++;
    await assert.rejects(assistant.projectDraft.include(vscode.Uri.file(file)),/范围/);passed++;
    const job={id:prepared.id,whole:true,budget:8000,files:[{path:'pricing.py',editable:true,sandbox:true},
      {path:'test_order.py',fixed:true}]};
    await assistant.handle({action:'projectExpand',form:job});
    assert.ok(assistant.projectPanel);
    assert.ok(assistant.projectPanel.webview.html.includes('projectWide'));
    await assistant.handle({action:'cancel'});
    assert.ok(!assistant.projectPanel);assert.ok(assistant.projectDraft);passed++;
    await assistant.handle({action:'run',task:'review',language:'python',requirement:'审查并验证',project:job,mode:'auto'});
    assert.equal(assistant.plans.current?.status,'draft',JSON.stringify(messages.at(-2)));
    assert.equal(assistant.plans.current.mode,'plan');
    assert.ok(!workflowRequests.at(-1).request.prefix && workflowRequests.at(-1).project.files[1].fixed);passed++;
    assert.ok(!workflowRequests.at(-1).project.files.some((f:any)=>f.path===guide.path));passed++;
    await assistant.handle({action:'planAction',id:'fixture-plan',revision:0,op:'step'});
    const session=assistant.projectRun;
    const confirmed=assistant.plans.current;
    assert.ok(confirmed.status==='completed');
    const paths=['order.py','pricing.py'];
    await assert.rejects(session.apply(confirmed,paths),/差异/);
    assert.equal(assistant.replacement(),'');passed++;
    for(const p of paths)await assistant.handle({action:'projectDiff',id:confirmed.id,revision:confirmed.revision,path:p});
    assert.equal(session.reviewed.size,2);passed++;
    const subset={action:'projectApply',id:confirmed.id,revision:confirmed.revision,paths:[paths[0]]};
    const choices:any[]=[];
    assistant.askCheck=async()=> '跳过验证';
    assistant.confirmApply=async(p:string[],partial:boolean,v:any)=>{choices.push({p,partial,v});return false;};
    const sentBeforeSkip=requests.length;
    await assistant.handle(subset);
    assert.equal(requests.length,sentBeforeSkip);
    assert.deepEqual(choices,[{p:subset.paths,partial:true,v:undefined}]);
    assert.ok(mainDoc.getText().includes('qty * rate()'));passed++;
    assistant.askCheck=async()=> '先验证所选修改';
    await assistant.handle(subset);
    assert.equal(choices.at(-1).v.status,'failed');
    assert.ok(mainDoc.getText().includes('qty * rate()'));passed++;
    await assistant.handle({...subset,action:'projectVerify'});
    assert.deepEqual(requests.at(-1),{revision:confirmed.revision,paths:[paths[0]]});
    assert.equal(assistant.selectionResult.validation.status,'failed');
    assert.equal(confirmed.validation.status,'passed');passed++;
    await session.apply(confirmed,paths);
    const moduleDoc=await vscode.workspace.openTextDocument(moduleFile);
    assert.ok(moduleDoc.getText().includes('return 3'));
    assert.ok(mainDoc.getText().includes('rate() * qty'));
    assert.ok((await fs.readFile(moduleFile,'utf8')).includes('return 2'));passed++;
    await assert.rejects(session.checkAll(),/修改/);passed++;
    assert.ok(messages.some(m=>m.type==='sourceStale'&&m.id===confirmed.id));
    assert.equal(assistant.selectionResult,undefined);passed++;
    const output=process.env.CODEPILOT_HOST_RESULT;
    if(output)await fs.writeFile(output,JSON.stringify({passed,model:'mock local HTTP provider',native_vscode:true,scenarios:['generation context','stream preview','diff preview','apply insertion','stale source protection','context opt-out','unavailable verification','one-click selected code','diagnostic selection offsets and quick fix','navigate to issue','mismatched original line blocked','follow candidate in thread','verify and apply implementation, not tests','draft tracks original and improved code','duplicate confirmation guarded','completed workflow still requires apply','history isolation','new conversation','cross-language isolation','Go quick action','block non-Python verification','request cancellation','workspace imports and tests','read-only linked guide','no sensitive or nested guide','guide edit denied','outside workspace denied','project scope locked before execution','unchosen guide stays local','unreviewed edit blocked','two native project diffs','one workspace edit without saving','stale project snapshot rejected','decline automatic whole file','explicit whole file','conversion keeps original','current function only','ambiguous auto mode waits','selection verification isolated','change invalidates verification','decline project discovery','project preview before dispatch','skip still confirms','verify before applying subset','read-only repair diff','whole cursor context needs consent','local preview without sending','cancel expanded project preserves original']},null,2));
  } finally {
    server.closeAllConnections();server.close();
    // Test files are in an OS-generated temporary directory, never the user's workspace.
  }
}
