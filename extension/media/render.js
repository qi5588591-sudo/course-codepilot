/* Local text-only renderer. No HTML interpreter, link activation or network resources. */
const renderText = (() => {
  const keywords = new Set(('as async await break case catch class const continue crate def default defer del do ' +
    'elif else enum except export extends finally fn for from func function global if impl import in include ' +
    'interface let match mod mut namespace new not of or and pass private protected pub public raise ref ' +
    'return self static struct super switch this throw trait try type typedef use using val var virtual void ' +
    'while with yield select where order by join group insert update delete into values limit having ' +
    'create table alter distinct inner left right set end then begin echo fi done local lambda is' ).split(' '));
  const types = new Set('string str bool boolean char double float number int long usize i32 i64 uint list dict any auto vector vec'.split(' '));
  function node(parent,tag,text,cls='') {
    const element=document.createElement(tag);
    element.className=cls;
    element.textContent=text;
    parent.appendChild(element);
    return element;
  }
  function highlight(parent, input, language) {
    const code=String(input||'');
    const hash=/^(py|python|ruby|sh|bash|shellscript|perl|r|yaml|powershell|toml|php|julia)$/i.test(language);
    const sql=/sql|lua|haskell/i.test(language);
    const pattern=new RegExp((hash?'#[^\\n]*|':sql?'--[^\\n]*|':'//[^\\n]*|')+
      String.raw`/\*[\s\S]*?\*/|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|\x60(?:\\.|[^\x60\\])*\x60|\b(?:0x[0-9a-fA-F]+|\d+(?:\.\d+)?)\b|[A-Za-z_$][\w$]*`,'g');
    const fragment=document.createDocumentFragment();
    let offset=0;
    // Bound the number of nodes for very large responses. Always preserve the complete text.
    for(const match of code.slice(0,30000).matchAll(pattern)){
      const token=match[0], lower=token.toLowerCase();
      let cls;
      if(/^(?:#|\/\/|--|\/\*)/.test(token))cls='comment';
      else if(/^["'\x60]/.test(token))cls='string';
      else if(/^\d/.test(token)||['true','false','none','null','undefined','nil'].includes(lower))cls='number';
      else if(keywords.has(lower))cls='keyword';
      else if(types.has(lower))cls='type';
      else if(code[match.index+token.length]==='(')cls='call';
      if(!cls)continue;
      if(offset<match.index)fragment.append(code.slice(offset,match.index));
      node(fragment,'span',token,'tok-'+cls);
      offset=match.index+token.length;
    }
    fragment.append(code.slice(offset));
    parent.replaceChildren(fragment);
  }
  function inline(parent,text){
    let last=0;
    for(const m of text.matchAll(/\*\*([^*\n]+)\*\*|\x60([^\x60\n]+)\x60/g)){
      parent.append(text.slice(last,m.index));
      node(parent,m[1]?'strong':'code',m[1]||m[2]);
      last=m.index+m[0].length;
    }
    parent.append(text.slice(last));
  }
  function markdown(parent,text,language){
    parent.replaceChildren();
    if(!text)return;
    const lines=String(text).split(/\r?\n/);
    if(lines.length>1600){node(parent,'pre',text);return;}
    let fence=null, block=[], list;
    for(const line of lines){
      const marker=line.match(/^\s*\x60{3}([\w#+.-]*)\s*$/);
      if(marker){
        list=null;
        if(fence!==null){
          highlight(node(parent,'pre','','snippet'),block.join('\n'),fence);
          fence=null;block=[];
        }else fence=marker[1]||language;
        continue;
      }
      if(fence!==null){block.push(line);continue;}
      const item=line.match(/^\s*(?:[-*+] |(\d+)\. )(.*)/);
      if(item){
        const tag=item[1]?'ol':'ul';
        if(!list||list.localName!==tag)list=node(parent,tag,'');
        inline(node(list,'li',''),item[2]);
        continue;
      }
      list=null;
      if(!line.trim())continue;
      const head=line.match(/^#{1,6}\s+(.+)/);
      inline(node(parent,head?'h3':'p',''),head?head[1]:line);
    }
    if(fence!==null)highlight(node(parent,'pre','','snippet'),block.join('\n'),fence);
  }
  function issues(parent,items,scope='选区内'){
    parent.replaceChildren();
    if(!items?.length)return;
    const groups={error:'错误',warning:'警告',info:'提示'};
    const summary=node(parent,'div','','issue-count');
    for(const [level,name] of Object.entries(groups)){
      const count=items.filter(i=>i.severity===level).length;
      if(count)node(summary,'span',name+' '+count,level);
    }
    for(const issue of items){
      const card=node(parent,'article','','issue '+issue.severity);
      node(card,'b',(groups[issue.severity]||'提示')+(issue.line?' · '+scope+'第 '+issue.line+' 行':''));
      inline(node(card,'div',''),issue.message||'');
      if(issue.suggestion)inline(node(card,'div','','suggestion'),issue.suggestion);
    }
  }
  return {highlight,markdown,issues};
})();
