/* One renderer for the sidebar and the optional wide editor. All values stay text. */
window.mountPlan = bridge => {
  const root=document.getElementById('workflow');
  const wide=document.body.classList.contains('wide');
  const origin=wide?'tab':'sidebar';
  const actions={generate:'生成或转换代码',review:'审查与优化',fix:'诊断与修复',explain:'解释代码',
    tests:'生成单元测试',verify:'执行验证',repair:'按测试反馈修复',docs:'生成 API 文档',naming:'命名建议',suggest:'函数建议'};
  const modes={plan:'计划确认',step:'逐步确认',auto:'自动执行'};
  const state={pending:'等待',running:'执行中',success:'已完成',failed:'失败',skipped:'跳过',cancelled:'停止'};
  const results={passed:'通过',failed:'未通过',syntax_error:'语法错误',unavailable:'环境不可用',timeout:'超时',error:'执行错误',no_tests:'未找到测试'};
  let editing=wide;
  let reviewed=new Set(),picks=new Set(),selection,applied,stale=false,details;
  const sources={fixed:'项目固定验收',generated:'AI 生成测试',pasted:'手动固定测试'};
  let plan,form,links=[],busy=false,canApply=false,live;
  function add(parent,tag,text='',cls=''){
    const el=document.createElement(tag);
    el.className=cls;el.textContent=text;parent.append(el);return el;
  }
  function send(action,fields={}){
    bridge.postMessage({action,id:plan?.id,revision:plan?.revision,...fields});
  }
  function button(parent,title,click,cls='',locked=false){
    const b=add(parent,'button',title,cls);
    b.disabled=locked;b.dataset.locked=String(locked);b.onclick=click;return b;
  }
  function operation(op,withForm=false){send('planAction',{op,...(withForm?{form}:{})});}
  function select(parent,title,values,value,change){
    const el=add(parent,'select');el.setAttribute('aria-label',title);
    for(const [id,name] of Object.entries(values))el.add(new Option(name,id));
    el.value=String(value);el.onchange=()=>change(el.value);return el;
  }
  function sync(redraw=false){
    form.draft.actions=selected();
    send('planForm',{form,sender:origin});
    if(redraw)render();
    else updateEstimate();
  }
  function selected(){return form.rows.filter(r=>r.on).map(r=>r.id);}
  function updateEstimate(){
    if(!form)return;
    form.draft.actions=selected();
    const cost=root.querySelector('.estimate');
    if(!cost)return;
    const kinds=selected();
    const base=plan.calls+kinds.filter(a=>!['verify','repair'].includes(a)).length;
    const max=base+(kinds.includes('repair')&&plan.language==='python'?form.draft.max_repairs:0);
    cost.textContent='预计共 '+(max===base?base:base+'–'+max)+' 次模型调用 · 已用 '+plan.calls+' 次';
    const warning=root.querySelector('.draftError');
    const problems=[];
    if(!form.draft.goal.trim())problems.push('请填写需求。');
    if(kinds.length<1||kinds.length>8)problems.push('请选择 1 至 8 步。');
    if(max>form.draft.budget)problems.push('预计调用超过上限，请调整预算或删减任务。');
    if(kinds.includes('verify')&&plan.project&&plan.language==='python'){
      if(plan.project.whole===false)problems.push('验证需要完整主文件，请调整项目范围。');
      if(plan.project.files.some(f=>f.editable&&!f.sandbox))problems.push('请把允许修改的模块加入容器，或取消验证。');
    }
    if(kinds.includes('tests')&&form.draft.tests.trim())problems.push('使用固定测试时，请取消“生成单元测试”。');
    if(kinds.includes('repair')&&(!kinds.includes('verify')||kinds.indexOf('verify')+1!==kinds.indexOf('repair')||!form.draft.max_repairs))problems.push('反馈修复应紧随验证，且至少允许一轮。');
    if(kinds.includes('verify') && plan.language==='python' && !plan.project?.fixed && !form.draft.tests.trim() &&
      (!kinds.includes('tests') || kinds.indexOf('tests')>kinds.indexOf('verify')))problems.push('请在验证前生成测试或粘贴固定测试。');
    if(kinds.includes('verify') && kinds.slice(kinds.indexOf('verify')+1).some(k=>['review','fix','generate'].includes(k)))problems.push('修改代码的步骤需排在验证前面。');
    warning.textContent=problems.join(' ');
    const smart=root.querySelector('.smartPlan');
    const noSpare=max>=form.draft.budget;
    smart.title=!plan.planned&&noSpare?'智能规划还需 1 次调用，请直接执行或调整上限。':'';
    if(!plan.planned&&noSpare)cost.textContent+=' · 智能规划还需 1 次';
    smart.dataset.locked=String(plan.planned||noSpare||kinds.length<1||kinds.length>8||!form.draft.goal.trim());
    smart.disabled=busy||smart.dataset.locked==='true';
    root.querySelector('.repairPrivacy').hidden=!kinds.includes('repair')||plan.language!=='python';
    const go=root.querySelector('.runPlan');
    go.dataset.locked=String(!!problems.length);go.disabled=busy||!!problems.length;
  }
  function projectInfo(section){
    const p=plan.project;if(!p)return;
    const panel=add(section,'details','','projectInfo');
    add(panel,'summary','项目范围 · '+p.main+' + '+p.files.length);
    if(p.fixed)add(panel,'b','固定验收 · '+p.fixed);
    add(panel,'div','每步最多约 '+p.budget+' 个额外 tokens，按任务使用。','hint');
    for(const f of p.files){
      add(panel,'div',f.path+' · '+(f.fixed?'仅固定验收':[(f.editable?'允许建议修改':'只读'),f.sandbox?'容器':'',f.pinned?'固定参考':''].filter(Boolean).join(' · ')),'hint');
    }
    if(p.fixed)add(panel,'div','新增测试与固定验收用例分开，验证只使用固定用例。','hint');
    if(plan.status==='draft'){
      panel.open=true;
      if(!plan.calls)button(panel,'调整项目范围',()=>send('projectBack',{goal:form.draft.goal}));
    }
    const callers=p.files.filter(f=>f.kind==='reference');
    if(callers.length)add(panel,'div','可能受影响的引用位置 · '+callers.map(f=>f.path).join('、')+'。请复核接口兼容性。','hint');
  }
  function patches(section){
    const p=plan.project;
    const paths=[...(plan.code&&p.main_editable?[p.main]:[]),...p.changes.map(c=>c.path)];
    if(!paths.length)return;
    const card=add(section,'div','','projectPatch');
    add(card,'b','建议修改 · '+paths.length+' 个文件');
    if(!canApply||plan.status!=='completed'){
      for(const path of paths)add(card,'div',path,'hint');
      add(card,'div','仅当前会话中已完成且尚未应用的计划可写回。','hint');return;
    }
    add(card,'div','逐个查看差异再勾选。选取部分修改时可单独验证，或确认跳过。','hint');
    for(const path of paths){
      const row=add(card,'div','','row');
      const label=add(row,'label');
      const box=add(label,'input');box.type='checkbox';box.checked=picks.has(path);
      box.dataset.locked=String(!reviewed.has(path));
      box.onchange=()=>{if(box.checked)picks.add(path);else picks.delete(path);update();};
      add(label,'span',path);
      button(row,reviewed.has(path)?'再看差异':'查看差异',()=>send('projectDiff',{path}));
    }
    const state=add(card,'div','','subsetState');
    const controls=add(card,'div','','actions');
    const verify=button(controls,'验证所选修改',()=>send('projectVerify',{paths:[...picks]}));
    verify.hidden=plan.language!=='python'||!plan.test_source||p.whole===false||p.files.some(f=>f.editable&&!f.sandbox)
      ||(plan.test_source==='generated'&&plan.test_review&&!plan.test_review.approved);
    const apply=button(controls,'应用选中修改',()=>send('projectApply',{paths:[...picks]}),'primary');
    function update(){
      for(const b of [verify,apply]){
        b.dataset.locked=String(!picks.size);b.disabled=busy||!picks.size;
      }
      state.replaceChildren();
      if(picks.size){
        const complete=picks.size===paths.length;
        const v=selection?.key===JSON.stringify([...picks].sort())?selection.validation:complete?plan.validation:null;
        add(state,'b','所选 '+picks.size+' / '+paths.length+' 个文件 · '+metric(v));
        state.classList.toggle('warn',v?.status!=='passed');
        if(v)showValidation(state,v);
        else if(!complete)add(state,'div','整套方案的结果不适用于此选择。','hint');
      }
      apply.textContent='应用选中修改（'+picks.size+'）';
    }
    update();
  }
  function edit(container){
    const d=form.draft;
    if(!wide){
      const header=add(container,'div','','row');
      add(header,'b',editing?'调整计划':'执行前确认');
      button(header,editing?'收起设置':'调整计划',()=>{editing=!editing;render();},'editPlan');
    }
    const summary=add(container,'div','','draftSummary');summary.hidden=editing;
    add(summary,'p',d.goal);
    selected().forEach((kind,i)=>{
      const r=add(summary,'div','','accountRow');
      add(r,'span',(i+1)+'　'+actions[kind]);
      add(r,'small',['verify','repair'].includes(kind)&&plan.language!=='python'?'跳过':
        kind==='verify'?'本机 Docker':kind==='repair'?'0–'+d.max_repairs+' 次':'1 次','hint');
    });
    add(summary,'div',modes[form.mode]+' · 上限 '+d.budget+' 次'+(d.tests?' · 手动固定测试':''),'hint');
    const section=add(container,'div','','advancedPlan');section.hidden=!editing;
    const goal=add(section,'textarea');goal.value=d.goal;goal.rows=3;goal.maxLength=8000;
    goal.setAttribute('aria-label','计划目标');
    goal.oninput=()=>{d.goal=goal.value;sync();};
    const list=add(section,'div','','stepsList');
    form.rows.forEach((r,index)=>{
      const row=add(list,'div','','row planRow');
      const label=add(row,'label');
      const box=add(label,'input');box.type='checkbox';box.checked=r.on;
      box.onchange=()=>{r.on=box.checked;sync();};
      add(label,'span',String(index+1).padStart(2,'0'),'number');
      add(label,'span',actions[r.id]);
      if(['verify','repair'].includes(r.id)&&plan.language!=='python')add(label,'small','将跳过');
      const move=add(row,'div','','move');
      for(const direction of [-1,1]){
        const dest=index+direction;
        const b=button(move,direction<0?'↑':'↓',()=>{
          form.rows.splice(index,1);form.rows.splice(dest,0,r);sync(true);
        },'',dest<0||dest>=form.rows.length);
        b.setAttribute('aria-label',(direction<0?'上移':'下移')+actions[r.id]);
      }
    });
    const more=Object.fromEntries(Object.entries(actions).filter(([k])=>!form.rows.some(r=>r.id===k)));
    if(Object.keys(more).length)select(section,'添加步骤',{'':'＋ 添加步骤',...more},'',v=>{
      if(v){form.rows.push({id:v,on:true});sync(true);}
    });
    const options=add(section,'div','','planOptions');
    select(options,'确认方式',modes,form.mode,v=>{form.mode=v;sync(true);});
    select(options,'最大修复次数',{0:'不修复',1:'修复 ≤ 1 轮',2:'修复 ≤ 2 轮'},d.max_repairs,v=>{d.max_repairs=Number(v);sync();});
    select(options,'调用上限',Object.fromEntries(Array.from({length:8},(_,i)=>[i+1,'上限 '+(i+1)+' 次'])),d.budget,v=>{d.budget=Number(v);sync();});
    if(plan.language==='python'&&!plan.project?.fixed){
      const tests=add(section,'details');
      add(tests,'summary','使用固定的 pytest 测试');
      const field=add(tests,'textarea');field.rows=5;field.value=d.tests;field.maxLength=60000;
      field.placeholder=(plan.project?'从项目实际模块导入函数。':'从 solution 导入函数。')+'粘贴测试后取消生成测试步骤。';
      field.oninput=()=>{d.tests=field.value;sync();};
    }
    add(container,'div','','estimate');
    add(container,'div',plan.planned?'智能规划已计入上限。执行不会直接改文件。':'本地草案不调用模型。智能规划发送目标、语言和次数上限，额外 1 次计入预算。执行不会直接改文件。','hint');
    add(container,'div',plan.project?.fixed?'反馈修复只发送失败摘要，不附验收代码。':'反馈修复会把测试片段和失败日志发给模型。','hint repairPrivacy');
    add(container,'div','','draftError');
    if(plan.message)add(container,'div',plan.message,'planMessage');
    const bar=add(container,'div','','actions planBar');
    button(bar,form.mode==='step'?'执行第一步':'执行计划',()=>operation('step',true),'primary runPlan');
    button(bar,plan.planned?'已智能规划':'智能规划 · 1 次',()=>operation('smart',true),'smartPlan',
      plan.planned||plan.calls>=d.budget);
    button(bar,'取消',()=>operation('cancel'));
    updateEstimate();
  }
  function showValidation(parent,v){
    const body=add(parent,'details','','record');
    add(body,'summary','测试结果 · '+results[v.status]);
    const output=v.output||'';
    const failed=Array.from(output.matchAll(/^FAILED\s+(\S+)/gm),m=>m[1]).slice(0,5);
    const assertions=Array.from(output.matchAll(/^E\s+assert\s+(.+)$/gm),m=>m[1]).slice(0,3);
    if(failed.length)add(body,'div','失败用例 · '+failed.join('、'),'failedCase');
    for(const line of assertions)add(body,'div','断言 · '+line.slice(0,300),'failedCase');
    add(body,'pre',v.output||'');
    add(body,'div','测试 SHA256 · '+v.tests_sha256,'hint hash');
    if(v.inputs_sha256)add(body,'div','输入 SHA256 · '+v.inputs_sha256,'hint hash');
  }
  function metric(v){
    if(!v)return '未验证';
    const summaries=(v.output||'').match(/\d+ (?:passed|failed|skipped|errors?)\b/g);
    return results[v.status]+(summaries?' · '+summaries.join(', '):'');
  }
  function detailsForDiff(){return !!details?.scopeLabel;}
  function displaySteps(section){
    const list=add(section,'div','','stepsList');
    plan.steps.forEach((step,i)=>{
      const details=add(list,'details','','planStep '+step.status);
      details.dataset.index=i;
      const head=add(details,'summary');
      add(head,'span',String(i+1).padStart(2,'0'),'number');
      add(head,'span',step.label);
      add(head,'span',state[step.status],'badge');
      if(step.note)add(details,'div',step.note,'planMessage');
      if(step.output&&!step.rounds?.length){
        const out=step.output;
        if(step.context){
          const used=add(details,'details','','projectInfo');
          add(used,'summary','实际引用 · '+step.context.length+' 个片段');
          for(const f of step.context){
            const label=f.path+' · '+f.start+'–'+f.end+' 行 · 约 '+f.tokens+' tokens';
            if(canApply)button(used,label,()=>send('projectJump',{path:f.path,line:f.start}));
            else add(used,'div',label,'hint');
          }
          for(const c of out.citations||[]){
            const title='模型依据 · '+c.path+' 第 '+c.line+' 行 '+c.reason;
            if(canApply)button(details,title,()=>send('projectJump',{path:c.path,line:c.line}),'citation');
            else add(details,'div',title,'hint');
          }
        }
        const cards=add(details,'div');
        renderText.issues(cards,out.issues);
        if(step.original)for(const link of links){
          const card=cards.querySelectorAll('.issue')[link.index];if(!card)continue;
          const bar=add(card,'div','','actions');
          button(bar,'定位第 '+link.line+' 行',()=>send('diagnostic',{index:link.index}));
          if(link.edit&&plan.status==='completed')button(bar,'修复这一处',()=>send('diagnostic',{index:link.index,fix:true}));
        }
        renderText.markdown(add(details,'div','','prose'),[out.explanation,out.documentation,...(out.suggestions||[])].filter(Boolean).join('\n\n'),plan.language);
        if(out.code)renderText.highlight(add(details,'pre','','snippet'),out.code,plan.language);
      }
      if(step.rounds?.length){
        for(const round of step.rounds){
          add(details,'b','第 '+round.round+' 轮');
          renderText.markdown(add(details,'div','','prose'),round.explanation,plan.language);
          renderText.highlight(add(details,'pre','','snippet'),round.code,plan.language);
          if(detailsForDiff())button(details,'对比第 '+round.round+' 轮主代码',()=>send('roundDiff',{step:i,round:round.round}));
          const attempts=round.attempts||[];
          if(attempts.length>1)add(details,'div','验证历程 · '+attempts.map(v=>results[v.status]).join(' → '),'hint');
          if(round.validation)showValidation(details,round.validation);
        }
      }else if(step.validation)showValidation(details,step.validation);
      if(step.status==='failed'&&i===plan.index)details.open=true;
    });
    live=add(section,'pre','','live');
  }

  function summary(section,done){
    const stats=add(section,'div','','planStats');
    add(stats,'b','已调用 '+plan.calls+' / '+plan.draft.budget+' 次');
    add(stats,'span','修复 '+plan.rounds+' 轮');
    add(stats,'span',(plan.duration_ms/1000).toFixed(1)+' 秒');
    if(plan.usage?.total_tokens)add(stats,'span',plan.usage.total_tokens+' tokens');
    const review=plan.test_review;
    const pending=review&&!review.approved&&plan.test_source==='generated';
    if(review?.warnings?.length){
      const card=add(section,'div','','subsetState warn testReview');
      add(card,'b',plan.test_source==='fixed'?'新增测试需审阅 · 固定验收不受影响':
        review.approved?'已确认使用本次测试':'请审阅生成的测试');
      const lines=(plan.tests||'').split(/\r?\n/);
      for(const warning of review.warnings){
        add(card,'div','第 '+warning.line+' 行 · '+warning.message);
        add(card,'code',(lines[warning.line-1]||'').trim().slice(0,200));
      }
      button(card,'打开测试原文',()=>send('planArtifact',{kind:'tests'}));
      if(pending&&!done)add(card,'div','确认仅使用本计划中的测试原文，另存的编辑不会自动同步。','hint');
    }
    if(plan.baseline||plan.validation){
      const card=add(section,'div','','comparison');
      add(card,'b',(sources[plan.test_source]||'固定测试')+' · '+(stale?'历史结果':plan.project?'整套候选方案':'版本对比'));
      if(plan.baseline)add(card,'div','原始实现  '+metric(plan.baseline));
      add(card,'div','当前实现  '+metric(plan.validation));
      if(plan.baseline)showValidation(card,plan.baseline);
      if(plan.validation)showValidation(card,plan.validation);
    }
    if(stale)add(section,'div','文件已改变，原验证仅适用于当时的版本，请重新分析。','subsetState warn');
    else if(applied?.paths){
      const actual=add(section,'div','','subsetState'+(applied.validation?.status==='passed'?'':' warn'));
      add(actual,'b','已应用 '+applied.paths.length+' 个文件 · '+metric(applied.validation));
      add(actual,'div',applied.paths.join('、'),'hint');
      if(applied.validation)showValidation(actual,applied.validation);
    }
    if(plan.message)add(section,'div',plan.message,'planMessage');
    if(plan.status==='waiting'&&!busy){
      const choices=add(section,'div','','actions');
      const item=plan.steps[plan.index];
      if(pending&&item?.action==='verify')button(choices,'已审阅，运行本地验证',()=>operation('approve_tests'),'primary',stale);
      else if(plan.retry_validation||item?.action==='verify')button(choices,'重跑验证 · 不调用模型',()=>operation('retry'));
      else if(plan.calls<plan.draft.budget&&(item?.action!=='repair'||plan.rounds<plan.draft.max_repairs))
        button(choices,'重试当前步骤 · 1 次调用',()=>operation('retry'));
      if(plan.can_continue)button(choices,'跳过验证继续',()=>operation('continue'));
    }
    const bar=add(section,'div','','actions planBar');
    if(done){
      if(plan.project)patches(section);
      if(canApply&&!plan.project){
        button(bar,'查看差异',()=>send('preview'));
        button(bar,'应用到原位置',()=>send('apply'),'primary');
      }
      if(!wide)button(bar,'返回对话',()=>operation('close'));
    }else if(!busy){
      if(plan.status==='ready'){
        const paidRepair=review?.approved&&plan.steps[plan.index]?.action==='repair';
        button(bar,paidRepair?'继续修复 · 调用模型':plan.mode==='step'?'执行下一步':'继续执行',()=>operation('step'),'primary');
      }
      button(bar,'停止计划',()=>operation('cancel'));
    }
    const outputs=add(section,'div','','actions outputs');
    for(const [kind,title,value] of [['code','生成代码',plan.code],['tests',plan.project?.fixed?'新增测试（另存）':'测试代码',plan.tests],
      ['docs','API 文档',plan.steps.some(s=>s.output?.documentation)],['report','执行报告',true]]){
      if(value)button(outputs,'打开'+title,()=>send('planArtifact',{kind}));
    }
    if(plan.code){
      const details=add(section,'details','','candidate');details.open=wide;
      add(details,'summary','当前候选代码');
      renderText.highlight(add(details,'pre','','snippet'),plan.code,plan.language);
    }
  }
  function lock(){
    for(const b of root.querySelectorAll('button, input, textarea, select')){
      b.disabled=(busy&&!b.classList.contains('stopFlow')&&!b.classList.contains('expandFlow'))||b.dataset.locked==='true';
    }
    const stop=root.querySelector('.stopFlow');if(stop)stop.hidden=!busy;
  }
  function render(){
    const expanded=[...root.querySelectorAll('.planStep[open]')].map(x=>x.dataset.index);
    root.replaceChildren();
    root.hidden=!plan&&!wide;
    document.body.classList.toggle('hasPlan',!!plan);
    if(!plan){if(wide)add(root,'p','当前没有计划。在侧栏输入组合需求即可创建。');return;}
    const done=['completed','cancelled'].includes(plan.status);
    const header=add(root,'div','','row planHead');
    add(header,'h2',({draft:'执行计划',ready:'计划进度',waiting:'等待决定',completed:'执行结果',cancelled:'已停止'})[plan.status]+' · '+({python:'Python',java:'Java',cpp:'C++',javascript:'JavaScript'}[plan.language]||plan.language));
    const buttons=add(header,'div','','actions');
    if(!wide)button(buttons,'展开 ↗',()=>send('expandPlan'),'expandFlow');
    button(buttons,'停止',()=>send('cancel'),'stopFlow');
    const grid=add(root,'div','','planGrid');
    const section=add(grid,'section');
    if(details?.scopeLabel)add(section,'div',details.scopeLabel,'hint scopeNote');
    if(plan.status==='draft'&&details?.clarification)add(section,'div',details.clarification+'。可修改任务，或主动点击智能规划。','subsetState warn');
    projectInfo(section);
    if(plan.status==='draft'){
      edit(section);
      if(wide){
        const help=add(grid,'section','','planAside');
        add(help,'h3','执行范围');
        add(help,'p','勾选并排序步骤。每个任务接收上一步留下的实现，文档和测试不会覆盖代码。');
        add(help,'p','验证在 Docker 中执行 Python。失败后仅修改实现，固定测试保持不变。');
        add(help,'p','逐步确认会在每一步和每轮修复前暂停。计划确认或自动执行会连续完成获准的步骤。');
      }
    }else{
      add(section,'div',plan.draft.goal,'question');
      add(section,'div',modes[plan.mode]+' · 已处理 '+plan.index+' / '+plan.steps.length+' 步','hint');
      const progress=add(section,'progress');progress.max=plan.steps.length;progress.value=plan.index;
      displaySteps(section);
      for(const i of expanded){const detail=root.querySelector('[data-index="'+i+'"]');if(detail)detail.open=true;}
      summary(add(grid,'section','','planAside'),done);
    }
    lock();
  }
  window.addEventListener('message',({data})=>{
    if(data.type==='workflow'){
      const changed=plan?.id!==data.plan?.id;
      if(changed){editing=wide;picks.clear();reviewed.clear();}
      for(const p of data.reviewed||[])reviewed.add(p);
      details=data.details;selection=data.selection;applied=data.applied;stale=!!data.stale;
      plan=data.plan;canApply=!!data.canApply&&!stale;links=stale?[]:data.links||[];
      if(plan){
        const d=plan.draft;
        form=data.form||{mode:plan.mode,draft:{...d},rows:d.actions.map(id=>({id,on:true}))};
      }
      render();
      if(changed)document.getElementById('chat').scrollTop=0;
    }else if(data.type==='planForm'&&plan?.id===data.id&&data.sender!==origin){
      form=data.form;render();
    }else if(data.type==='planLinks'&&plan){
      links=data.links||[];render();
    }else if(data.type==='busy'){
      const previous=busy;busy=data.value;
      if(previous&&!busy&&plan&&plan.status!=='draft')render();
      lock();
    }else if(data.type==='projectReviewed'&&plan?.id===data.id){
      reviewed.add(data.path);render();
    }else if(data.type==='selectionResult'&&plan?.id===data.id){
      selection=data.result;render();
    }else if(data.type==='sourceStale'&&plan?.id===data.id){
      stale=true;canApply=false;selection=undefined;links=[];render();
    }else if(data.type==='applied'&&plan){
      applied=data;canApply=false;links=[];render();
    }else if(data.type==='status'&&wide){
      document.getElementById('status').textContent=data.text;
    }else if(data.type==='planPreview'&&plan?.id===data.id){
      if(plan.status==='draft'){
        plan={...plan,status:'ready'};
        render();
      }
      const v=data.value,step=root.querySelector('[data-index="'+v.index+'"]');
      if(step){
        step.classList.add('running');step.querySelector('.badge').textContent='执行中';
        if(live)live.textContent=[v.explanation,v.notes,v.documentation,v.code].filter(Boolean).join('\n\n').slice(-3500);
      }
    }
  });
  if(wide)send('panelReady');
};
if(document.body.classList.contains('wide'))window.mountPlan(acquireVsCodeApi());
