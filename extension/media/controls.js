// Secondary controls share a single local drawer. Never interpolate provider HTML.
window.mountControls=(send,request)=>{
  const $=id=>document.getElementById(id), body=$('drawerBody');
  let health={},tab='',restore;
  const node=(tag,text,cls='',parent=body)=>{
    const n=document.createElement(tag); n.className=cls;n.textContent=text;parent.append(n);return n;
  };
  const row=(a,b)=>{
    const r=node('div','','accountRow');
    node('span',a,'',r);node('b',b,'',r);return r;
  };
  function close(){
    if($('drawer').hidden)return;
    $('drawer').hidden=true;tab='';body.replaceChildren();restore?.focus();
  }
  function open(key,title){
    if(!tab)restore=document.activeElement;
    tab=key;$('drawerTitle').textContent=title;$('drawer').hidden=false;
    $('historyPanel').hidden=true;$('history').setAttribute('aria-expanded','false');
    body.replaceChildren();$('drawer').scrollTop=0;$('closeDrawer').focus();
  }
  function action(title,click,cls=''){
    const btn=node('button',title,cls);btn.onclick=click;return btn;
  }
  function invoke(a,fields={}){close();send(a,fields);}
  function menu(){
    open('settings','更多设置');
    action('连接、费用与每日阈值',account);
    action('目标语言与执行模式',()=>{close();$('tune').click();});
    action('配置模型或准备环境',()=>invoke('setup'));
    action('准备 Python 测试镜像',()=>invoke('buildImage'));
    action('后端地址与扩展设置',()=>invoke('openSettings'));
    action('配置本机后端令牌',()=>invoke('setToken'));
  }
  function account(){
    open('account','连接与用量');
    row('后端',health.connected?'已连接':health.starting?'启动中':'未连接');
    if(health.endpoint)node('p',health.endpoint,'hint');
    row('模型配置',health.online?health.text+' · 已填写':health.connected?'未填写':'待检查');
    node('div','配置状态不代表密钥或余额已通过验证。','hint');
    if(health.detail)node('p',health.detail,'hint');
    action('重新连接',()=>invoke('health'));
    action('配置模型',()=>invoke('setup'));
    action('后端设置',()=>invoke('openSettings'));
    if(!health.connected)return;
    if(!health.usage){node('p','详细用量和环境检查需要 0.7.0 或更新后端。');return;}
    node('div','Docker · 仅 Python 执行需要','drawerLabel');
    const status=node('div','未检查','hint');status.id='environmentResult';
    action('检查 Docker',()=>{status.textContent='检查中…';send('environment');});
    action('准备镜像',()=>invoke('buildImage'));
    const slot=node('div','正在读取用量…');slot.id='usageBody';
    send('getUsage');
  }
  const money=n=>n==null?'未知':'¥'+Number(n.toFixed(9)).toLocaleString('zh-CN',{maximumFractionDigits:9});
  function stats(x){
    if(!x?.calls)return '暂无请求';
    const count=x.total==null?'用量未知':x.total.toLocaleString()+' tokens';
    return x.calls+' 次 · '+count+' · '+money(x.amount)+(x.missing?'（'+x.missing+' 次费用未知）':'');
  }
  function usage(u){
    const alert=$('budgetAlert');
    alert.hidden=!(u.blocked||u.warning);
    alert.textContent=u.blocked||(u.warning?'今日估算已达提醒金额 · '+money(u.today.amount):'');
    if(tab!=='account')return;
    const old=$('usageBody');if(!old||old.dataset.ready)return;
    old.dataset.ready='1';old.textContent='';
    node('div',u.model+' · '+u.provider,'drawerLabel');
    if(u.last)node('p','最近一次 · 输入 '+(u.last.input??'未知')+'，输出 '+(u.last.output??'未知')+' tokens · '+money(u.last.amount),'hint');
    if(u.plan)row('当前计划',u.plan.calls+' / '+u.plan.limit+' 次');
    row('当前对话',stats(u.thread));row('今日',stats(u.today));row('累计',stats(u.all));
    node('p','从升级后开始，按北京时间统计同一后端的所有模型。金额只合计已知估算，实际以服务商账单为准。','hint');
    if(u.blocked)node('p',u.blocked,'budgetReason');
    if(u.today.through&&u.policy.stop){
      action('我已核对账单…',()=>send('acknowledge',{through:u.today.through}));
    }
    const fields={};
    function number(key,title,value){
      const label=node('label',title,'accountRow');
      const input=node('input','','',label);input.type='number';input.min='0';input.max='100000';
      input.step='any';input.value=String(value??'');input.setAttribute('aria-label',title);fields[key]=input;
    }
    node('div','每日预算 · 元','drawerLabel');
    number('warn','提醒金额',u.policy.warn);number('stop','停止阈值',u.policy.stop);
    node('p','0 表示关闭。达到阈值后拦截下一次模型调用，最后一次可能超出。开启后如用量不明，须先核对。Docker 验证不受影响。','hint');
    node('div','当前模型费率 · 元 / 百万 tokens','drawerLabel');
    if(u.preset){
      node('p','DeepSeek Flash 官方费率 · 核对于 '+u.preset+'。北京工作日 9–12、14–18 时按高峰估算，周末及已收录假日除外。','hint');
      node('p','输入 / 命中 / 输出：空闲 1 / 0.02 / 4，高峰 2 / 0.04 / 8。当前'+(u.policy.rates?'采用自定义固定费率':u.peak?'为高峰':'为空闲')+'。','hint');
      action('核对官方费率 ↗',()=>send('pricing'));
      action('服务商账户 ↗',()=>send('billing'));
    }
    const l=node('label','自定义固定费率','customRate');
    const override=node('input','','',l);override.type='checkbox';override.checked=!!u.policy.rates;
    for(const [key,name] of [['input','未命中输入'],['cached','缓存命中输入'],['output','输出']])number(key,name,u.effective?.[key]);
    function toggle(){for(const key of ['input','cached','output'])fields[key].parentNode.hidden=!override.checked;}
    override.onchange=toggle;toggle();
    node('p','自定义费率只影响之后的请求。缺少费率或用量时标为未知。','hint');
    const problem=node('div','','budgetReason');
    action('保存设置',()=>{
      const values={};
      for(const [key,el] of Object.entries(fields)){
        if(el.parentNode.hidden)continue;
        if(!el.value||!el.validity.valid||(['input','output'].includes(key)&&+el.value<=0)){
          problem.textContent='请检查金额，输入和输出单价须大于 0。';el.focus();return;
        }
        values[key]=Number(el.value);
      }
      const {warn,stop,...rates}=values;
      if(stop&&warn>stop){problem.textContent='提醒金额不能高于停止阈值';return;}
      if(stop&&!override.checked&&!u.preset){problem.textContent='请先设置当前模型的费率';return;}
      problem.textContent='';
      send('policy',{policy:{warn,stop,rates:override.checked?rates:null}});
    },'primary');
  }
  function recovery(message){
    const box=$('recovery');box.replaceChildren();
    let label,action;
    if(/余额|额度/.test(message)){label='查看用量与账户';action=account;}
    else if(/认证失败|模型密钥|配置模型|API 密钥/.test(message)){label='检查模型配置';action=menu;}
    else if(/本地后端令牌/.test(message)){label='配置后端令牌';action=()=>send('setToken');}
    else if(/端口|后端地址|自定义后端/.test(message)){label='查看后端设置';action=()=>send('openSettings');}
    else if(/Python 3|虚拟环境|安装依赖/.test(message)){label='重新准备环境';action=()=>send('setup');}
    else if(/中断|超时|fetch failed|未连接/.test(message)){label='重新检测连接';action=()=>send('health');}
    else if(/阈值|暂停新调用|用量未知/.test(message)){label='核对用量';action=account;}
    if(label)node('button',label,'',box).onclick=action;
  }
  function inspect(data){
    open('privacy','本次发送预览');
    row('接收后端',data.endpoint);
    row('模型',data.model||'按后端配置');
    node('p',data.scope,'hint');
    for(const part of data.parts){
      const d=node('details','','contextPreview');node('summary',part.label+' · '+part.text.length+' 字符','',d);
      node('pre',part.text,'snippet',d);
    }
    node('p','预览用户内容，实际请求还包括任务提示。历史按最近四轮截取。发送前会重新检查当前范围。','hint');
    action('返回编辑',close,'primary');
  }
  $('closeDrawer').onclick=close;
  $('budgetAlert').onkeydown=e=>{if(e.key==='Enter'||e.key===' ')account();};
  $('health').onclick=account;$('settings').onclick=menu;$('budgetAlert').onclick=account;
  $('reconnect').onclick=()=>send('health');
  $('inspect').onclick=()=>request(undefined,true);
  $('quickMore').onclick=()=>{
    open('quick','更多快捷操作');
    for(const [kind,title] of [['docs','生成 API 文档'],['naming','命名建议'],['suggest','函数建议']])
      action(title,()=>{close();request(kind);});
  };
  document.addEventListener('keydown',e=>{if(e.key==='Escape')close();});
  window.addEventListener('message',({data})=>{
    if(data.type==='health'){
      health=data;
      if(data.connected===false||data.starting)$('budgetAlert').hidden=true;
      recovery(data.detail||'');
    }
    if(data.type==='status')recovery(data.error?data.text:'');
    if(data.type==='reset'||data.type==='result')close();
    if(data.type==='usage')usage(data.value);
    if(data.type==='environment'&&$('environmentResult'))$('environmentResult').textContent=data.message;
    if(data.type==='privacyPreview')inspect(data);
    if(data.type==='usageSaved'){account();node('p',data.text,'hint');}
    if(data.type==='status'&&data.error&&tab){
      const target=$('usageBody')||body;
      node('p',data.text,'budgetReason',target);
    }
  });
};
