import { syncSelects } from './picker';
type ApprovalCall=(data:Record<string,unknown>)=>Promise<any>;
let epoch=0, owner='', english=false, call:ApprovalCall;
const id=(name:string)=>document.getElementById('approval-'+name)!;
const text=(zh:string,en:string)=>english?en:zh;
const escapeText=(v:unknown)=>String(v??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]!));
const time=(v:number)=>new Date(v).toLocaleString(english?'en':'zh-CN');
const option=(v:string,label:string)=>'<option value="'+escapeText(v)+'">'+escapeText(label)+'</option>';
const control=(a:string,v:string,i='')=>'<button type="button" data-approval="'+a+'" data-index="'+i+'">'+v+'</button>';
const field=(n:string)=>id(n) as HTMLInputElement;
const scopeName=(v:string)=>({session:text('此会话','Session'),chat:text('此聊天','Chat'),global:text('全部已绑定聊天','All bound chats')}[v]||'');

export function bindApprovals(address:string,en:boolean,request:ApprovalCall){
  if(address!==owner||english!==en)++epoch;
  owner=address;english=en;call=request;
}

// Mount only on the first visit. Keep edits when switching sections, but
// discard the view and ignore old responses when the drawer or chat changes.
export function mountApprovals(panel:HTMLElement){
  if(!owner||panel.childElementCount)return;
  const session=++epoch;
  let filter_sid='', filter_grant='';
  panel.innerHTML='<div id="approval-content"></div><div id="approval-msg" role="status"></div>';
  const content=id('content'),msg=id('msg');
  const active=()=>content.isConnected&&!!content.closest('dialog[open]')&&epoch===session;
  let busy=false;
  async function update(action='inspect',data:Record<string,unknown>={}){
    if(!active()||busy)return;
    busy=true;
    content.inert=true;
    msg.textContent=text('正在处理…','Working…');
    try{
      const result=await call({action,...data,filter_sid,filter_grant});
      if(!active())return;
      msg.textContent='';
      draw(result);
    }catch(error){
      if(active())msg.textContent=error instanceof Error?error.message:text('请求失败','Request failed');
    }finally{
      busy=false;
      if(active())content.inert=false;
    }
  }
  function draw(result:any){
    const {grants,sessions,audit,pending,recoveries=[]}=result;
    let editing:any=null;
    const unlimited=text('不限','Unlimited');
    const amount=(v:number)=>v===-1?unlimited:String(v);
    const ceiling=(v:string)=>v==='danger-full-access'?text('完全访问','Full access'):text('工作区可写','Workspace write');
    const choices=sessions.map((sid:string)=>option(sid,sid)).join('');
    const notices=pending.map((p:any,i:number)=>'<section>'+(p.ordinary?text('等待反重力代答普通提问','Waiting for Antigravity to answer'):text('正在等待反重力审批','Waiting for Antigravity to decide'))+
      '<p>'+text('会话：','Session: ')+escapeText(p.sid)+'\n'+(p.queued?
        text('等待送达，授权到期时间：','Queued. Grant expires: '):text('答复截止时间：','Reply due: '))+time(p.deadline)+'</p><p>'+escapeText(p.action)+'</p>'+
      control('take',text('本人接管','Take over'),String(i))+'</section>').join('');
    const states:Record<string,string>={active:text('已开启委托','Delegation active'),paused:text('已暂停委托','Delegation paused'),blocked:text('仅限本人审批','Only you can approve')};
    const operations:Record<string,string>={
      answer_question:text('代答 DSH 普通提问','Answer ordinary DSH questions'),
      create_text_report:text('新建报告','New report')+' (.txt / .md)',
      create:text('新建文件','Create file'), edit:text('编辑匹配文本','Edit matching text'),
      replace:text('覆盖整个文件','Replace entire file'),
      delete:text('移除派单工作区中的单个文件，保留恢复副本','Remove one dispatch file with recovery'),
    };
    const box=(name:string)=>field(name==='create_text_report'?'operation':name);
    const selected=()=>Object.keys(operations).filter(k=>box(k).checked);
    const answersOnly=(ops:string[])=>ops?.length===1&&ops[0]==='answer_question';
    const list=grants.map((g:any,i:number)=>'<section><b>'+scopeName(g.scope)+text('：',': ')+
      (g.status==='active'&&g.expires<=Date.now()?text('已到期','Expired'):
       g.status==='active'&&g.remaining===0?text('次数已用尽','Quota exhausted'):states[g.status])+'</b>'+
      '<p>'+(g.sid?text('会话：','Session: ')+escapeText(g.sid):'')+'</p><p>'+(g.directory?text('允许的目录：','Allowed folder: ')+escapeText(g.directory):'')+'</p>'+
      (g.status!=='blocked'?'<p>'+text('允许的操作：','Allowed actions: ')+escapeText((g.operations||['create_text_report']).map((k:string)=>operations[k]).join(text('、',', ')))+
       (g.extensions?.length?'\n'+text('文件类型：','File types: ')+escapeText(g.extensions.join(', ')):'')+'</p>':'')+
      (g.status!=='blocked'?'<p>'+(answersOnly(g.operations)?'':text('权限上限：','Permission ceiling: ')+ceiling(g.ceiling)+'\n'+
        text('单个文件上限：','Limit per file: ')+amount(g.max_bytes)+(g.max_bytes===-1?'':' B')+'\n')+
        text('剩余次数：','Remaining uses: ')+amount(g.remaining)+
        text('\n授权到期时间：','\nExpires: ')+time(g.expires)+'</p>':'')+
      '<div class="approval-row">'+(g.status!=='blocked'?control('edit',text('编辑与续期','Edit or renew'),String(i)):'')+
      (g.status==='active'?control('pause',text('暂停','Pause'),String(i)):'')+
      control('revoke',text('撤销','Revoke'),String(i))+control('filter',text('查看审计','View audit'),String(i))+'</div></section>').join('');
    const limit=(key:string,label:string,value:number)=>'<div><label>'+label+
      '<input type="number" min="1" required step="1" id="approval-'+key+'" max="9007199254740991" value="'+value+'"></label>'+
      '<label><input type="checkbox" id="approval-unlimited-'+key+'"> '+unlimited+'</label></div>';
    const recovery=recoveries.map((r:any,i:number)=>'<section><b>'+(r.unknown?
      text('执行结果待核对，请勿重试','Outcome unknown. Check before retrying.'):text('已保存恢复副本','Recovery copy saved'))+
      '</b><p>'+escapeText(r.path)+'\n'+escapeText(r.digest)+'</p>'+
      (!r.unknown&&r.deletion?control('restore',text('恢复到原位置','Restore at original location'),String(i)):'')+'</section>').join('');
    const translations:Record<string,string>={question:'普通提问','agent answer':'反重力代答','user answer':'本人回答','agent allow':'反重力允许','agent deny':'反重力拒绝','user allow':'用户允许','user deny':'用户拒绝',
      'user cancel':'用户取消',consume:'使用许可',manual:'转人工',native:'原生决定',file:'写入结果',request:'审批请求',revoke:'撤销',active:'开启委托',pause:'暂停',blocked:'仅限本人审批'};
    const events=audit.map((a:any)=>'<details><summary>'+escapeText(!english&&translations[a.event]||a.event)+
      text('（',' (')+time(a.stamp)+text('）',')')+'</summary><p>'+escapeText(a.sid)+'<br>'+
      escapeText(a.detail)+'</p><small>'+[a.grant_id&&text('授权编号：','Grant ID: ')+escapeText(a.grant_id),
        a.qid&&text('请求编号：','Request ID: ')+escapeText(a.qid)].filter(Boolean).join('<br>')+'</small></details>').join('');
    content.innerHTML='<p>'+text('默认由你回答问题和审批操作。可单独委托普通提问，或另选文件操作。命令和联网仍由你审批。','You answer questions and approve actions by default. You can delegate ordinary questions and file actions separately. Commands and network access still require your approval.')+'</p>'+
      notices+recovery+list+'<form id="approval-form"><b id="approval-summary"></b><label>'+text('范围','Scope')+'<select id="approval-scope">'+
      ['session','chat','global'].map(v=>option(v,scopeName(v))).join('')+'</select></label>'+
      '<label id="approval-session-label">'+text('DSH 会话','DSH session')+'<select id="approval-sid">'+option('',text('选择会话','Choose a session'))+choices+'</select></label>'+
      '<fieldset><legend>'+text('允许反重力处理','Allow Antigravity to handle')+'</legend>'+
      Object.entries(operations).map(([k,label])=>'<label><input type="checkbox" id="approval-'+
        (k==='create_text_report'?'operation':k)+'"> '+label+'</label>'+
        (k==='answer_question'?'<p id="approval-answers" hidden>'+text('事件跟进时，反重力按你的指示回答。每份答复扣一次，与所选文件操作共用次数。聊天忙时排队，送达后 60 秒未答复或授权到期，转回你处理。','In event mode, Antigravity follows your instructions. Each reply counts once toward the limit shared with file actions. Questions wait while the chat is busy and return to you 60 seconds after delivery or when the grant expires, whichever comes first.')+'</p>':'')).join('')+
      '<p id="approval-deletion" hidden>'+text('仅限 Monitor 登记、当前派单独占的外置工作区。原项目和宿主数据目录不可代删。','Only a registered external workspace used exclusively by this dispatch qualifies. Project sources and host data are protected.')+'</p>'+
      '<label id="approval-types" hidden>'+text('可操作的文件扩展名','Allowed file extensions')+
      '<input id="approval-extensions" type="text" value=".txt, .md" maxlength="240" required></label></fieldset>'+
      '<label id="approval-ceiling-label">'+text('权限上限','Permission ceiling')+'<select id="approval-ceiling">'+
      ['workspace-write','danger-full-access'].map(v=>option(v,ceiling(v))).join('')+'</select></label>'+
      '<p id="approval-full" hidden>'+text('所选上限不会提高派单权限。完全访问时仅检查经过 Monitor 的文件请求，原生命令仍按宿主策略执行。','This ceiling cannot raise dispatch permissions. With full access, Monitor checks only controlled file requests. Native commands follow the host policy.')+'</p>'+
      '<div class="approval-limits">'+limit('size',text('字节上限','Bytes'),65536)+limit('count',text('次数','Uses'),1)+'</div>'+
      '<label>'+text('有效时长（小时）','Duration in hours')+'<input type="number" min="1" step="1" id="approval-hours" value="24"></label>'+
      '<div class="approval-row">'+[24,48].map(h=>control('duration',String(h)+text(' 小时',' hours'),String(h))).join('')+'</div>'+
      '<label>'+text('本地截止时间','Local deadline')+'<input type="datetime-local" id="approval-until"></label>'+
      '<small>'+text('时长和截止时间至少填一项，同时设置时取较早者。','Set a duration or deadline. The earlier one applies.')+'</small>'+
      '<p id="approval-end"></p><label hidden id="approval-change-label"><input id="approval-change" type="checkbox"> '+text('重新选择目录','Change folder')+'</label>'+
      '<div class="approval-row">'+control('grant',text('选择目录并确认','Select folder and confirm'))+control('block',text('仅限本人审批','Human only'))+
      '<button type="button" hidden data-approval="cancel">'+text('取消编辑','Cancel edit')+'</button></div></form>'+
      '<h3>'+text('审批记录','Audit')+'</h3><label>'+text('按会话筛选','Filter by session')+
      '<select id="approval-filter">'+option('',text('所有会话','All sessions'))+choices+'</select></label>'+
      '<div class="approval-row">'+(filter_grant?control('reset',text('清除授权筛选','All grants')):'')+
      control('inspect',text('刷新','Refresh'))+'</div>'+events;
    field('filter').value=filter_sid;
    syncSelects(content);
    field('filter').onchange=()=>{filter_sid=field('filter').value;void update()};
    const button=(key:string)=>content.querySelector<HTMLButtonElement>('[data-approval="'+key+'"]')!;
    const localEnd=()=>field('until').value?new Date(field('until').value).getTime():undefined;
    const validate=()=>{
      const sessionScope=field('scope').value==='session';
      id('session-label').hidden=!sessionScope;
      const missing=sessionScope&&!field('sid').value;
      const ops=selected(), onlyAnswers=answersOnly(ops);
      id('answers').hidden=!field('answer_question').checked;
      id('ceiling-label').hidden=onlyAnswers;
      field('size').closest('div')!.hidden=onlyAnswers;
      const files=ops.some(k=>k!=='create_text_report'&&k!=='answer_question');
      id('types').hidden=!files;
      field('extensions').disabled=!files;
      for(const k of ['count','size'])field(k).disabled=field('unlimited-'+k).checked;
      if(onlyAnswers)field('size').disabled=true;
      id('full').hidden=onlyAnswers||field('ceiling').value!=='danger-full-access';
      id('deletion').hidden=!field('delete').checked;
      const deleteOnly=field('delete').checked&&ops.every(k=>k==='delete'||k==='answer_question');
      id('change-label').hidden=!editing?.directory||deleteOnly||onlyAnswers;
      button('grant').textContent=onlyAnswers?text('确认代答授权','Confirm answer delegation'):deleteOnly?text('确认派单工作区授权','Confirm workspace grant'):
        editing?.directory?text('确认更改并启用','Confirm and activate'):text('选择目录并确认','Select folder and confirm');
      const now=Date.now(), end=Math.min(localEnd()??Infinity,field('hours').value?now+Number(field('hours').value)*3600000:Infinity);
      const valid=Number.isFinite(end)&&end>now;
      id('end').textContent=valid?text('预计到期时间：','Expected expiry: ')+time(end):text('请选择有效时长或未来时间。','Choose a duration or future date.');
      button('grant').disabled=missing||!selected().length||!valid;
      button('block').disabled=missing;
    };
    id('form').oninput=id('form').onchange=validate;validate();
    id('form').onsubmit=e=>e.preventDefault();
    content.onclick=e=>{
      const b=(e.target as Element).closest<HTMLButtonElement>('button[data-approval]');
      if(!b||!active()||b.disabled)return;
      const key=b.dataset.approval, i=Number(b.dataset.index);
      if(key==='edit'){
        const g=grants[i];editing=g;
        field('scope').value=g.scope;field('sid').value=g.sid||'';
        field('sid').disabled=field('scope').disabled=true;
        field('ceiling').value=g.ceiling||'workspace-write';
        for(const k of Object.keys(operations))box(k).checked=(g.operations||['create_text_report']).includes(k);
        field('extensions').value=g.extensions?.length?g.extensions.join(', '):'.txt, .md';
        for(const [k,value,initial] of [['size',g.max_bytes,65536],['count',g.count??g.remaining,1]] as const){
          field('unlimited-'+k).checked=value===-1;
          field(k).value=String(value>0?value:initial);
        }
        field('hours').value='24';field('until').value='';field('change').checked=false;
        id('summary').textContent=text('编辑并重新启用 · ','Edit and reactivate · ')+(g.directory||(answersOnly(g.operations)?operations.answer_question:text('已登记工作区','Registered workspace')));
        button('cancel').hidden=false;
        button('block').hidden=true;
        syncSelects(content);validate();id('form').scrollIntoView({block:'start'});
      }else if(key==='cancel')draw(result);
      else if(key==='duration'){field('hours').value=String(i);validate()}
      else if(key==='restore')void update('restore',{qid:recoveries[i].qid});
      else if(key==='grant'||key==='block'){
        if(key==='grant'&&!(id('form') as HTMLFormElement).reportValidity())return;
        void update(editing?'edit':key,{scope:field('scope').value,sid:field('sid').value,
          ...(editing?{id:editing.id,revision:editing.revision,change_directory:field('change').checked}:{}),
          operations:selected(),extensions:field('extensions').value.toLowerCase().split(/[,，\s]+/).filter(Boolean),
          max_bytes:field('unlimited-size').checked?'unlimited':Number(field('size').value),
          count:field('unlimited-count').checked?'unlimited':Number(field('count').value),
          ceiling:field('ceiling').value,hours:field('hours').value?Number(field('hours').value):undefined,
          expires_at:localEnd(),local_time:field('until').value||undefined});
      }else if(key==='pause'||key==='revoke')void update(key,{id:grants[i].id,revision:grants[i].revision});
      else if(key==='take')void update(key,{qid:pending[i].qid,attempt:pending[i].attempt});
      else if(key==='filter'||key==='reset'){
        filter_grant=key==='reset'?'':grants[i].id;
        filter_sid='';
        void update().then(()=>{if(active())id('filter').scrollIntoView({block:'center'})});
      }else if(key==='inspect')void update();
    };
  }
  void update();
}
