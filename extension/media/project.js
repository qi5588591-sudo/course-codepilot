// This view is local. It returns choices by relative path; never take file content from the webview.
window.mountProject=bridge=>{
  const $=id=>document.getElementById(id);
  const root=$('projectContext');
  const wide=document.body.classList.contains('projectWide');
  const post=(action,values={})=>bridge.postMessage({action,...values});
  const ask=(action,values={})=>post(action,{goal:$('requirement').value,...values});
  let project,endpoint,choices=new Map(),budget=8000,whole=false,busy=false,problem='';
  const cost=text=>{
    let ascii=0,other=0;
    for(const ch of text)ch.codePointAt(0)<128?ascii++:other++;
    return other+Math.ceil(ascii/3);
  };
  const add=(parent,tag,text='',cls='')=>{
    const e=document.createElement(tag);e.textContent=text;e.className=cls;parent.append(e);return e;
  };
  const button=(parent,label,fn,cls='')=>{
    const b=add(parent,'button',label,cls);b.onclick=fn;return b;
  };
  function check(parent,label,checked,change){
    const l=add(parent,'label');
    const box=add(l,'input');box.type='checkbox';box.checked=checked;
    box.onchange=()=>{change(box.checked);render();};
    add(l,'span',label);return box;
  }
  const full=r=>r.full||r.editable||r.sandbox||r.fixed;
  const content=(f,r)=>full(r)?f.fullText:f.content;
  const included=()=>project.items.filter(f=>choices.get(f.path).on);
  function preview(el,text,start,path){
    const details=add(el,'details','','contextPreview');
    const end=start+text.trimEnd().split(/\r?\n/).length-1;
    add(details,'summary','预览 · 第 '+start+'–'+end+' 行');
    add(details,'pre',text,'snippet');
    if(path)button(details,'定位原文',()=>post('projectLocate',{id:project.id,path,line:start}));
  }
  function render(){
    const scroll=$('chat').scrollTop;
    root.replaceChildren();
    root.hidden=!project;
    document.body.classList.toggle('projectOpen',!!project);
    if(!wide)$('run').textContent=project?'生成计划':'发送 ↑';
    if(!project)return;
    const top=add(root,'div','','row projectTitle');
    add(top,'h2','项目上下文');
    if(!wide)button(top,'仅当前代码',()=>post('projectDismiss'));
    const tools=add(root,'div','','actions contextTools');
    if(!wide){
      button(tools,'展开 ↗',()=>ask('projectExpand',{form:form()}));
      button(tools,'智能推荐',()=>ask('projectOpen',{auto:true}));
      button(tools,'手动指定',()=>ask('projectOpen',{auto:false}));
      button(tools,'@ 添加文件',()=>ask('projectAdd',{mention:true}));
    }else add(tools,'div','本地预览 · 确认后返回侧栏生成计划','hint');
    if(project.summary.length)add(root,'div','本地识别 · '+project.summary.join('  /  '),'hint');
    if(project.directories?.length){
      const structure=add(root,'details','','contextPreview');
      add(structure,'summary','项目目录 · 仅本机');
      add(structure,'div',project.directories.join(' / '),'hint');
    }
    const main=add(root,'section','','contextItem mainSource');
    add(main,'b',project.main);
    add(main,'div',whole?'主文件 · 全文':'主文件 · 仅当前选区','hint');
    if(project.selected&&project.wholeText!==undefined)check(main,'使用完整主文件',whole,v=>whole=v);
    preview(main,whole?project.wholeText:project.code,whole?1:project.mainLine||1);
    const files=included();
    const tokens=files.reduce((sum,f)=>{const r=choices.get(f.path);return sum+(r.fixed?0:cost(content(f,r)));},0);
    const panel=add(root,'section','','contextBudget');
    const row=add(panel,'div','','row');
    add(row,'b','关联文件 '+files.length+' / 16');
    const sel=add(row,'select');sel.setAttribute('aria-label','额外上下文预算');
    for(const [k,t] of [[2000,'精简'],[8000,'标准'],[16000,'深度']])sel.add(new Option(t+' · '+k,k));
    sel.value=budget;sel.onchange=()=>{budget=Number(sel.value);render();};
    const progress=add(panel,'progress');progress.max=budget;progress.value=tokens;
    add(panel,'div','约 '+tokens.toLocaleString()+' / '+budget.toLocaleString()+' tokens · 不含主代码','hint');
    const errors=[];
    if(tokens>budget||files.length>16)errors.push('超出预算或文件数，请减少勾选或调整档位。');
    if(files.some(f=>{const r=choices.get(f.path);return r.sandbox||r.fixed;})&&!whole)errors.push('使用项目容器需勾选上方的完整主文件。');
    problem=errors.join(' ');
    if(problem)add(panel,'p',problem,'contextError');
    if(!project.items.length)add(root,'p','暂无关联文件。可用 @ 添加文件，或点击智能推荐。','hint');
    for(const f of project.items){
      const r=choices.get(f.path);
      const card=add(root,'section','','contextItem'+(r.on?' chosen':''));
      check(card,f.path,r.on,v=>{r.on=v;if(!v){r.fixed=r.pinned=r.sandbox=r.editable=false;}});
      const meta=add(card,'div','','hint');
      meta.textContent=f.reason+' · '+(r.fixed?'仅容器验收':(full(r)?'全文':'片段')+' · 约 '+cost(content(f,r))+' tokens');
      if(r.on||f.test){
        const flags=add(card,'div','','contextFlags');
        if(f.py&&project.language==='python'&&(f.test||f.kind==='manual'))check(flags,'固定验收用例',r.fixed,v=>{
          if(v){for(const other of choices.values())if(other.fixed){other.fixed=other.on=false;}r.editable=r.pinned=r.sandbox=false;}
          r.on=v;
          r.fixed=v;
        });
        if(r.on&&!r.fixed){
          if(f.writable)check(flags,'允许建议修改',r.editable,v=>r.editable=v);
          if(f.py&&!f.test&&project.language==='python')check(flags,'加入容器',r.sandbox,v=>r.sandbox=v);
          if(!r.editable&&!r.sandbox&&f.content!==f.fullText)check(flags,'发送全文',r.full,v=>r.full=v);
          check(flags,'固定参考',r.pinned,v=>r.pinned=v);
        }
      }
      preview(card,content(f,r),full(r)?1:f.start,f.path);
    }
    add(root,'p','生成计划会把主代码和勾选内容提交给 '+endpoint+'。模型仅在执行时按步骤接收所需片段。固定验收用例只用于容器，新增测试另存。','hint');
    add(root,'p','允许建议修改或加入容器时使用全文。固定参考会在下次打开项目上下文时重新列出，新对话清空。','hint');
    $('chat').scrollTop=scroll;
    refresh();
  }
  function refresh(){
    if(!project)return;
    $('run').disabled=busy||!!problem;
    if(wide)return;
    $('privacy').textContent='项目模式 · 先生成草案，再确认执行。勾选内容将提交至 '+endpoint;
    $('requirement').placeholder='描述项目任务，输入 @ 添加文件';
    for(const el of root.querySelectorAll('button,input,select'))el.disabled=busy;
  }
  if(!wide)$('projectOpen').onclick=()=>ask('projectOpen',{auto:true});
  if(!wide)$('requirement').addEventListener('input',ev=>{
    const pos=ev.target.selectionStart;
    if(!busy&&!ev.isComposing&&ev.data==='@'&&pos&&/(^|[^a-zA-Z0-9_.-])@$/.test(ev.target.value.slice(0,pos))){
      ask('projectAdd',{mention:true});
    }
  });
  window.addEventListener('message',({data})=>{
    if(data.type==='busy'){busy=data.value;refresh();}
    if(data.type==='reset'||data.type==='projectContext'||(data.type==='workflow'&&data.plan)){
      const next=data.type==='projectContext'?data.project:undefined;
      if(!next&&!project)return;
      const same=next&&next.id===project?.id;
      project=next;endpoint=data.endpoint;
      if(!same){choices.clear();budget=8000;whole=!!project&&!project.selected;$('chat').scrollTop=0;}
      if(project){
        if(!wide){$('follow').checked=false;$('extras').hidden=true;$('language').value='auto';$('scope').value='auto';}
        let left=budget;
        for(const f of project.items){
          const pin=data.pins?.includes(f.path);
          const r=choices.get(f.path)||{path:f.path,on:!!pin||(!same&&!f.test&&choices.size<5&&cost(f.content)<=left),pinned:!!pin};
          if(data.added?.includes(f.path))r.on=true;
          if(r.on)left-=cost(content(f,r));
          choices.set(f.path,r);
        }
        if(data.restore){
          if(!wide&&data.goal!==undefined)$('requirement').value=data.goal;
          whole=data.restore.whole;budget=data.restore.budget;
          for(const [k] of choices)choices.set(k,{path:k,on:false});
          for(const c of data.restore.files)choices.set(c.path,{...c,on:true});
        }
        if(data.mention&&data.added?.length){
          const field=$('requirement'),pos=field.selectionStart;
          const start=field.value[pos-1]==='@'?pos-1:pos;
          field.setRangeText(data.added.map(path=>'@'+path).join(' ')+' ',start,field.selectionEnd,'end');
          field.focus();
        }
      }
      render();
    }
  });
  function form(){return project?{id:project.id,budget,whole,files:included().map(f=>choices.get(f.path))}:undefined;}
  if(wide){
    $('run').onclick=()=>{if(!problem&&project)post('acceptProject',{form:form()});};
    $('discardProject').onclick=()=>post('discardProject');
    post('projectReady');
  }
  return {refresh,form};
};
if(document.body.classList.contains('projectWide'))window.mountProject(acquireVsCodeApi());
