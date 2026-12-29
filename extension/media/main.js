/* Every model response and history entry is untrusted text. */
const vscode = acquireVsCodeApi();
window.mountPlan(vscode);
const $ = id => document.getElementById(id);
const names = Object.fromEntries(Array.from($('task').options, o => [o.value, o.text]));
const langs = new Map([['python','Python'],['javascript','JavaScript'],['cpp','C++'],['java','Java']]);
const label = id => langs.get(id) || id || 'Python';
const send = (action, fields = {}) => vscode.postMessage({action,...fields});
let busy = false, result, canApply = false, current = {}, contextCount = 0;
const projectUI=window.mountProject(vscode);
let sentKey, sentFromForm = false;
window.mountControls(send,request);
function refresh() {
  const follow = !!result && $('follow').checked;
  const lang = label(follow ? result.language : current.language);
  $('language').options[0].text = '自动 · ' + lang;
  $('customLanguage').hidden = $('language').value !== 'custom';
  $('greeting').textContent=current.selected?'已选中 '+(current.symbol||current.file):'想写点什么？';
  $('welcomeHint').textContent=current.selected?label(current.language)+' · '+current.range:'描述需求即可生成代码，也可以选中代码再提问。';
  $('quick').hidden=!current.selected;
  const scope=$('scope').value;
  const first=follow?'上一版代码':current.file||'未关联文件';
  const range=scope==='auto'?current.range:$('scope').selectedOptions[0]?.text;
  const target=first+(follow||!current.file?'':' · '+range);
  $('scopeText').textContent=target;
  $('scope').title=target+' · 点击切换代码范围';
  const extra=$('useContext').checked||$('errorLog').value.trim();
  $('privacy').textContent = (follow?'追问会附带上一轮及最近 4 轮问答'
    :scope==='file'?'将发送 '+current.file+' 全文，不再询问'
    :scope==='cursor'?'光标插入 · 仅提交需求'
    :scope==='function'?'发送光标所在函数，找不到时提示'
    :current.file&&!current.selected?'自动选择范围，全文发送前确认':'将向模型发送所示范围与问题')+(extra?' · 含附件或日志':'');
  $('requirement').placeholder=follow?'继续提问，或切换到编辑器代码':'描述需求，或用 @ 引用文件';
  $('more').textContent=extra?'＋•':'＋';
  $('tune').textContent=$('language').value!=='auto'?($('language').value==='custom'?$('customLanguage').value||'自定义':label($('language').value)):
    $('mode').value!=='plan'?$('mode').selectedOptions[0].text:'选项';
  $('contextCount').textContent=contextCount+' 个文件';
  for (const el of document.querySelectorAll('button, textarea, select, input')) if(!el.closest('#workflow,#drawer'))el.disabled = busy;
  $('run').hidden = busy;
  $('cancel').hidden = !busy || document.body.classList.contains('onboarding');
  $('cancel').disabled = !busy;
  $('preview').disabled = $('apply').disabled = busy || !canApply;
  for (const button of document.querySelectorAll('[data-task]')) button.disabled = busy || !current.file;
  $('scope').querySelector('[value="previous"]').disabled=!result||result.hasCandidate===false;
  $('scope').querySelector('[value="previous"]').textContent=result?'上一版代码 · 追问':'上一版代码';
  $('inspect').hidden=!!projectUI.form();
  $('scope').querySelector('[value="selection"]').disabled=!current.selected;
  projectUI.refresh();
}
function toggle(button, panel, open = $(panel).hidden) {
  $(panel).hidden = !open;
  $(button).setAttribute('aria-expanded',String(open));
}
function request(quickTask,inspect=false) {
  if (busy || (!quickTask && $('run').disabled)) return;
  const quick = !!quickTask;
  let language=$('language').value;
  if(language==='custom'){
    language=$('customLanguage').value.trim();
    if(!/^[a-z0-9][a-z0-9+#_.-]{0,63}$/i.test(language)){
      $('status').textContent='请输入语言名称或标识，例如 Rust、C#、my-dsl';
      $('customLanguage').focus();
      return;
    }
  }
  sentKey = current.key;
  sentFromForm = !inspect;
  send(inspect?'inspect':'run', {project:projectUI.form(),scope:quick&&$('scope').value==='previous'?'auto':$('scope').value,task:quickTask || $('task').value, language, mode:$('mode').value,
    requirement:$('requirement').value.trim(), quick, follow:!quick && !!result && $('follow').checked,
    errorLog:$('errorLog').value, useContext:$('useContext').checked});
}
$('scope').onchange=()=>{$('follow').checked=$('scope').value==='previous';refresh();};
$('language').onchange=()=>{refresh();if(!$('customLanguage').hidden)$('customLanguage').focus();};
$('search').oninput=()=>{
  const query=$('search').value.trim().toLowerCase();
  for(const item of $('historyList').children)item.hidden=!item.textContent.toLowerCase().includes(query);
};
document.addEventListener('keydown',e=>{if(e.key==='Escape')toggle('history','historyPanel',false);});
$('tune').onclick=()=>{$('options').hidden=!$('options').hidden;$('extras').hidden=true;refresh();};
$('resultMore').onclick=()=>{$('secondary').hidden=!$('secondary').hidden;};
$('mention').onclick=()=>send('projectAdd',{goal:$('requirement').value,mention:true});
$('history').onclick = () => {
  toggle('history','historyPanel');
  if (!$('historyPanel').hidden) { $('search').focus(); send('history'); }
};
$('more').onclick = () => {toggle('more','extras');$('options').hidden=true;refresh();};
for (const id of ['setup','buildImage','copy','configureBackend','startBackend','reset','cancel','addContext','clearContext','preview','apply','newFile','save']) {
  $(id).onclick = () => send(id);
}
for (const id of ['verify','repair']) $(id).onclick = () => send(id,{tests:$('testCode').value});
for (const button of document.querySelectorAll('[data-task]')) button.onclick = () => request(button.dataset.task);
for (const button of document.querySelectorAll('.example')) button.onclick = () => {
  $('requirement').value = button.textContent;
  $('requirement').focus();
};
$('mode').onchange=()=>{
  refresh();
  $('status').textContent=$('mode').value==='auto'?'组合任务将自动执行本地计划，最多 8 次模型调用。文件仍需确认写入。':
    $('mode').value==='step'?'组合任务每一步及每轮修复都需要确认。':'组合任务先显示本地草案，确认一次后执行。';
};
$('nextReview').onclick=()=>{
  $('scope').value='previous';$('follow').checked=true;$('task').value='review';
  $('requirement').value='审查这段代码，检查边界情况并给出改进建议';
  $('requirement').focus();refresh();
};
$('copyText').onclick=()=>send('copyDoc');
$('saveDoc').onclick=()=>send('save');
$('nextTest').onclick=()=>{
  $('scope').value='previous';
  $('task').value='workflow';
  $('follow').checked=true;
  $('requirement').value=result.language==='python'?'给改进版生成单元测试并执行验证':'给改进版生成单元测试';
  $('requirement').focus();refresh();
};
$('run').onclick = () => request();
$('requirement').onkeydown = e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();request();
  }
};
$('follow').oninput=()=>{$('scope').value='auto';refresh();};
for (const id of ['useContext','errorLog']) $(id).oninput = refresh;
$('testCode').oninput = () => {
  $('verification').classList.remove('passed');
  $('verification').textContent = '测试已修改，需重新验证';
  $('validation').textContent = '';
  $('repairDiffs').replaceChildren();
  $('status').textContent = '';
};
function add(parent, tag, text, cls = '') {
  const element = document.createElement(tag);
  element.className = cls;
  element.textContent = text;
  parent.appendChild(element);
  return element;
}
function showPreview(data) {
  if (!busy) return;
  const chat=$('chat');
  const atEnd=$('stream').hidden || chat.scrollHeight-chat.scrollTop-chat.clientHeight<50;
  $('stream').hidden=false;
  $('resultSection').hidden=$('welcome').hidden=true;
  $('streamTitle').textContent=names[data.task]+' · '+label(data.language);
  $('streamQuestion').textContent=data.question;
  const {explanation,documentation,notes,code}=data.value;
  $('streamText').textContent=[explanation,documentation,notes].filter(Boolean).join('\n\n');
  if(code && code.length<12000)renderText.highlight($('streamCode'),code,data.language);
  else $('streamCode').textContent=code||'';
  if(atEnd)chat.scrollTop=chat.scrollHeight;
}
function closePreview(){
  $('stream').hidden=true;
  $('streamText').replaceChildren();
  $('streamCode').replaceChildren();
  $('welcome').hidden=!!result;
  $('resultSection').hidden=!result;
}
function renderDifference(before,after){
  const root=$('compactDiff');root.replaceChildren();
  if(!before||!after)return;
  const a=before.trimEnd().split(/\r?\n/),b=after.trimEnd().split(/\r?\n/);
  let i=0,x=a.length,y=b.length;
  while(i<x&&i<y&&a[i]===b[i])i++;
  while(x>i&&y>i&&a[x-1]===b[y-1]){x--;y--;}
  if(x===i&&y===i)return;
  add(root,'div','改动摘要 · −'+(x-i)+' / +'+(y-i)+' 行','hint');
  const pre=add(root,'pre','','delta');
  for(const [lines,end,sign,cls] of [[a,x,'−','removed'],[b,y,'+','added']]){
    for(const line of lines.slice(i,Math.min(i+3,end)))add(pre,'span',sign+' '+line.slice(0,155)+(line.length>155?'…':''),cls);
    if(end-i>3)add(pre,'span','  …','hint');
  }
}
function render(data) {
  result = {...data.result,hasCandidate:data.hasCandidate};
  closePreview();
  canApply = !!data.canApply;
  const turns = data.turns || [];
  $('earlier').replaceChildren();
  for (const entry of turns.slice(0,-1)) {
    const details = add($('earlier'),'details','','past');
    add(details,'summary',entry.requirement || entry.title);
    details.ontoggle=()=>{
      if (!details.open || details.children.length>1) return;
      renderText.markdown(add(details,'div','','prose'),entry.text || '',entry.result.language);
      if (entry.result.code) renderText.highlight(add(details,'pre','','snippet'),entry.result.code,entry.result.language);
    };
  }
  $('welcome').hidden = true;
  $('resultSection').hidden = false;
  $('question').textContent = turns.at(-1)?.requirement || names[result.task] || 'CodePilot';
  $('title').textContent = (names[result.task] || 'CodePilot') + ' · ' + label(result.language);
  $('verification').textContent = data.canVerify ? result.verification || '未验证' : '';
  $('codeBox').hidden=!result.code;
  $('secondary').hidden=true;
  $('codeBox').open=!['review','fix'].includes(result.task);
  $('explanationBox').open=!['review','fix'].includes(result.task);
  $('explanationBox').hidden=false;
  $('conclusion').textContent='';
  renderDifference(data.original,result.code);
  $('codeLanguage').textContent=label(result.language);
  renderText.highlight($('code'),result.code,result.language);
  const issues=result.issues||[];
  const issueScope=result.task==='tests'?'生成测试':'选区内';
  renderText.issues($('issues'),issues.slice(0,2),issueScope);
  if(issues.length>2){
    const more=add($('issues'),'details','','extraIssues');
    add(more,'summary','展开其余 '+(issues.length-2)+' 项');
    renderText.issues(add(more,'div',''),issues.slice(2),issueScope);
  }
  if(['review','fix'].includes(result.task)){
    if(issues.length)$('title').textContent='发现 '+issues.length+' 项问题 · '+label(result.language);
    else $('conclusion').textContent=(result.explanation||'').split(/(?<=[。！？])|\n/)[0].slice(0,120);
    $('verification').textContent=result.verification||'未验证';
  }
  $('nextTest').hidden=!!result.workflow || !result.code || !['generate','review','fix'].includes(result.task);
  $('nextTest').textContent=result.language==='python'?'生成测试并验证':'生成单元测试';
  $('nextReview').hidden=!!result.workflow||result.task!=='explain'||!data.hasCandidate;
  $('copyText').hidden=result.task!=='docs';
  $('saveDoc').hidden=result.task!=='docs';
  const cards=$('issues').querySelectorAll('.issue');
  for(const item of data.links||[]){
    const card=cards[item.index];if(!card)continue;
    const actions=add(card,'div','','actions');
    add(actions,'button','定位第 '+item.line+' 行').onclick=()=>send('diagnostic',{index:item.index});
    if(item.edit)add(actions,'button','修复这一处').onclick=()=>send('diagnostic',{index:item.index,fix:true});
  }
  const prose=[result.explanation,result.documentation,...(result.suggestions||[]).map(item=>'- '+item)].filter(Boolean).join('\n\n');
  renderText.markdown($('explanation'),prose || (result.issues?.length?'':data.text),result.language);
  $('explanationBox').hidden=!$('explanation').textContent;
  $('verification').classList.toggle('passed',result.verification==='测试通过');
  $('buildImage').hidden=true;
  $('meta').textContent = [result.scopeLabel,result.model,result.duration_ms && result.duration_ms + ' ms',
    result.usage?.total_tokens && result.usage.total_tokens + ' tokens'].filter(Boolean).join(' · ');
  $('preview').hidden = $('apply').hidden = !canApply;
  $('apply').textContent = result.task === 'tests' ? '应用被测实现' : result.task==='generate'?'插入或替换':'应用到原位置';
  $('pythonValidation').hidden = !data.canVerify;
  $('pythonValidation').open = data.canVerify && result.task === 'tests';
  $('testCode').value = result.task === 'tests' ? result.code || '' : '';
  $('validation').textContent = '';
  $('repairDiffs').replaceChildren();
  $('follow').checked = data.hasCandidate!==false&&(!busy || sentKey === current.key);
  $('scope').value=$('follow').checked?'previous':'auto';
  toggle('history','historyPanel',false);
  refresh();
  $('question').scrollIntoView({block:'start'});
}
function clearExtras() {
  $('useContext').checked = false;
  $('errorLog').value = '';
  toggle('more','extras',false);$('options').hidden=true;
}
window.addEventListener('message', ({data}) => {
  switch (data.type) {
    case 'languages':
      for(const {id,title} of data.items){
        if(langs.has(id) && Array.from($('language').options).some(o=>o.value===id))continue;
        langs.set(id,title);
        $('language').add(new Option(title,id));
      }
      break;
    case 'workflow':
      if(data.plan?.interrupted&&!$('requirement').value)$('requirement').value=data.plan.draft.goal;
      break;
    case 'preview': showPreview(data); return;
    case 'editor':
      if (result && current.key !== data.key && $('follow').checked) {
        $('follow').checked = false;
        if (!busy) $('status').textContent = '编辑位置已变。要继续上一轮，请勾选“接着追问”。';
      }
      if(current.key!==data.key)$('scope').value='auto';
      current = data;

      break;
    case 'busy':
      busy = data.value;
      if (busy && !sentFromForm) sentKey = current.key;
      if (!busy) {sentFromForm=false;closePreview();}
      break;
    case 'health':
      const firstRun=!!data.firstRun;
      document.body.classList.toggle('onboarding',firstRun);
      $('onboarding').hidden=!firstRun;
      $('offlineMessage').hidden=firstRun;
      $('health').textContent = data.text;
      $('health').title=data.detail || (data.version?'CodePilot '+data.version+' · 点击刷新':'点击重试');
      $('offline').hidden=!!data.online || !!data.starting || data.connected===undefined;
      $('reconnect').hidden=firstRun||data.connected!==false||!!data.starting;
      $('offlineMessage').textContent=data.detail || (data.connected?'后端已连接，配置模型后即可生成。':'首次使用，请准备本机后端。');
      $('setup').textContent=data.connected?'配置模型':firstRun?'开始配置':'准备本机后端';
      if(firstRun)toggle('history','historyPanel',false);
      $('advanced').hidden=!!data.connected;
      $('health').classList.toggle('online',!!data.online);
      break;
    case 'status':
      $('status').textContent = data.text;
      $('status').classList.toggle('error',!!data.error);
      break;
    case 'context':
      contextCount = data.count;
      $('useContext').checked = !!contextCount;
      break;
    case 'task':
      $('scope').value = 'auto';
      $('task').value = data.task;
      $('follow').checked = false;
      $('requirement').focus();
      break;
    case 'sourceStale':
      canApply = false;
      if(result){$('verification').classList.remove('passed');$('verification').textContent='源文件已变 · 仅保留历史结果';}
      break;
    case 'applied': canApply = false; break;
    case 'result': render(data); break;
    case 'done':
      if (sentFromForm) {
        $('requirement').value = '';
        clearExtras();
      }
      $('scope').value=$('follow').checked?'previous':'auto';
      $('task').value=$('language').value='auto';
      $('mode').value='plan';
      break;
    case 'reset':
      result = undefined;
      canApply = false;
      contextCount = 0;
      $('scope').value = $('task').value = $('language').value = 'auto';
      $('requirement').value = $('status').textContent = '';
      $('follow').checked = false;
      $('welcome').hidden = false;
      $('resultSection').hidden = true;
      toggle('history','historyPanel',false);
      clearExtras();
      $('requirement').focus();
      break;
    case 'validation':
      $('validation').textContent = data.text;
      $('repairDiffs').replaceChildren();
      for(const round of data.rounds||[]){
        add($('repairDiffs'),'button','对比第 '+round+' 轮修改').onclick=()=>send('roundDiff',{id:data.id,round});
      }
      $('verification').textContent = data.status;
      $('verification').classList.toggle('passed',data.status==='测试通过');
      $('buildImage').hidden=!String(data.status).includes('执行环境不可用');
      if (data.tests !== undefined) $('testCode').value = data.tests;
      $('pythonValidation').open = true;
      $('validation').scrollIntoView({block:'nearest'});
      break;
    case 'history':
      $('historyList').replaceChildren();
      if (!data.rows.length) add($('historyList'),'p','还没有对话记录','hint');
      for (const row of data.rows) {
        const b = add($('historyList'),'button', (row.title || row.kind) + ' · ' + label(row.language),'historyItem');
        add(b,'span',row.requirement || row.created_at || '');
        b.onclick = () => send('loadHistory',{id:row.id,threadId:row.thread_id,requirement:row.requirement});
      }
      $('search').oninput();
      break;
  }
  refresh();
});
refresh();
send('ready');
