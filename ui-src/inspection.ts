type Watch = {
  id:string; root?:string; state:string; revision:number; targets:string[]; host:string; minutes:number;
  extended?:boolean; include_progress?:boolean; review?:string; response?:string; log_count?:number;
  stale_minutes?:number; expires:number; triggered?:number; completed?:number; next?:number; failure?:string;
};
type Pref = {policy:'normal'|'silent'; choice?:string; next_policy?:'normal'|'silent'|null;
  global_policy?:'normal'|'silent'; desktop:boolean; revision:number};
type Task = {id:string; label:string; executor:string; status:string};
type Policy = {stamp:string;allowed:boolean;source:string;response:string;responses?:string[];choices:string[]};
type Plan = {id:string;title:string;prompt:string;rule:string;status:string;due:string;modified:string;execution?:string};
type Automation = {policy:Policy;sessions:{sid:string;host:string;online:boolean;preset:string;tools:string;
  issue?:string;pending?:string[];plans:Plan[];policy:Policy}[];notices:{id:string;sid:string;state:string;body:string;created:number;repeats:number}[]};
type Caps = Pref & {selected:boolean; ready:boolean; host:string; events:boolean; locked:boolean; items:Task[]; more:boolean;automation?:Automation};
export type Inspection = {
  preferences?:Pref; watch?:Watch;
  alerts:{severity:string; body:string; repeats:number; state:string; created:number; dispatch:string}[];
};
type Call=(action:string, id:string, revision:number, data:Record<string,unknown>)=>Promise<any>;
const byId=(id:string)=>document.getElementById(id)!;
const sheet=()=>byId('inspection-dialog') as HTMLDialogElement;
const content=()=>byId('iw-content');
const actions=()=>byId('iw-actions');
const status=()=>byId('iw-status');
const tr=(cn:string,en:string)=>english?en:cn;
const title=()=>tr('DSH 回执与定时','DSH receipts & schedules');
const ended=(w?:Watch)=>!w || ['stopped','expired','failed'].includes(w.state);
const names:Record<string,string>={active:'巡检中',pending:'准备中',paused:'已暂停',changing:'变更中',offline:'离线',
  stopped:'已停止',expired:'已到期',failed:'失败',queued:'排队中',delivered:'宿主已接收',uncertain:'待核实',
  recorded:'仅记录',sending:'发送中',revoked:'已撤销',cancelled:'已取消',limited:'已限流',merged:'已合并',completed:'已完成',
  aborted:'已中止',running:'执行中',warning:'警告',error:'错误',info:'信息'};
const label=(s:string)=>english?(s==='delivered'?'Host accepted':s):(names[s]||s);
const stamp=(n?:number)=>n?new Date(n).toLocaleString(english?'en-US':'zh-CN'):'—';
type Overview = {target:string; select:(target:string)=>void};
let overview:Overview|undefined;
let owner='', info:Inspection|undefined, english=false, call:Call, caps:Caps|undefined;
let tab=0, generation=0, opener:HTMLElement|null=null, busy=false, loading=false, lookup=0;
let receipt='normal', editing=false, selected=new Set<string>(), pick='', gap=5, life=120, stale=0;
let nextOnly=false;
function savedReceipt(cap:Caps){
  return nextOnly ? cap.next_policy || 'inherit' : cap.choice || cap.policy;
}
let extended=false,progress=false,supervise=false,rule='',logText='',replaceLogs=false;
function advanced(w?:Watch){
  extended=!!w?.extended;progress=!!w?.include_progress;supervise=w?.response==='supervise';
  rule=w?.review||'';logText='';replaceLogs=false;
}
let planKey='', token='', filter='', offset=0, queryTimer:number|undefined;
const tasks=new Map<string,Task>();
function node<K extends keyof HTMLElementTagNameMap>(parent:HTMLElement,tag:K,text='',cls=''){
  const el=document.createElement(tag); if(text) el.textContent=text;
  if(cls) el.className=cls; parent.append(el); return el;
}
function button(parent:HTMLElement,text:string,click:()=>void,cls='',op=''){
  const b=node(parent,'button',text,cls); b.type='button'; b.onclick=click;
  if(op) b.dataset.operation=op;
  return b;
}
const symbols={
  inherit:'m12 3 10 5-10 5L2 8z M2 12l10 5 10-5 M2 16l10 5 10-5',
  normal:'M5 10a7 7 0 0 1 14 0c0 4 2 5 2 7H3c0-2 2-3 2-7 M10 20a2.4 2.4 0 0 0 4 0',
  silent:'M20.8 14A9 9 0 0 1 10 3.2 9 9 0 1 0 20.8 14Z',
  settings:'M3 7h3m5 0h10M3 17h10m5 0h3M11 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0M18 17a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0',
  sdk:'M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2Z M7 9l3 3-3 3m6 0h4',
  desktop:'M5 4h14q2 0 2 2v9q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM12 17v3m-4 0h8',
  delivered:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM8 12l3 3 5-6',
  clock:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3 2',
  refresh:'M20 5v5h-5M4 19v-5h5M20 10a8 8 0 0 0-14-3M4 14a8 8 0 0 0 14 3',
  info:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 11v5M12 8v.1'
};
function icon(parent:HTMLElement,key:keyof typeof symbols){
  const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
  svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');
  path.setAttribute('d',symbols[key]);svg.append(path);parent.prepend(svg);
}
function heading(parent:HTMLElement,name:string,refreshOp?:string){
  const head=node(parent,'div','','iw-row iw-heading');
  node(head,'h3',name);
  if(refreshOp!==undefined)icon(button(head,tr('刷新','Refresh'),inspect,'iw-refresh',refreshOp),'refresh');
}
function disclosure(parent:HTMLElement,key:string,symbol:keyof typeof symbols,title:string,detail='',state?:string){
  const row=node(parent,'details','','iw-disclosure');row.dataset.key=key;
  const head=node(row,'summary'),mark=node(head,'span','','iw-symbol');
  icon(mark,symbol);
  const text=node(head,'span');node(text,'b',title);
  if(detail)node(text,'small',detail);
  if(state)node(head,'span',state,'iw-state');
  return row;
}
function resetDraft(){
  const w=info?.watch;
  advanced(editing?w:undefined);
  selected=new Set(editing?w?.targets:[]);
  if(pick && pick!==w?.root && selected.size<(extended?12:5)) selected.add(pick);
  gap=editing&&w?w.minutes:5; stale=editing?w?.stale_minutes||0:0; life=120;
  filter='';offset=0;planKey='';token='';
}
function invalidate(){
  generation++;lookup++;window.clearTimeout(queryTimer); tasks.clear();caps=undefined;
  busy=false;loading=false;pick='';editing=false;
  advanced();selected.clear();filter='';planKey='';token='';
  content().replaceChildren();actions().replaceChildren();status().textContent='';
  byId('iw-owner').textContent='';
}
function close(){
  const d=sheet(); if(!d.open) return;
  d.close();invalidate();
  if(opener?.isConnected) opener.focus({preventScroll:true});
}
function entry(){
  const w=info?.watch, el=byId('inspection-entry');
  el.hidden=!owner && !overview;
  el.querySelector('span')!.textContent=title();
  const silent=info?.preferences?.policy==='silent';
  el.querySelector('small')!.textContent=w&&!ended(w)?label(w.state):silent?tr('静默','Silent'):w?label(w.state):'';
  byId('followup-help')?.toggleAttribute('data-monitoring',w?.state==='active');
  byId('inspection-shortcut').textContent=title()+' →';
  byId('menu-watch-task').querySelector('span')!.textContent=tr('通知与定时','Notifications & schedules');
}
export function renderInspection(chat:string, data:Inspection|undefined, en:boolean, send:Call, scope?:Overview){
  if(!byId('inspection-entry')||!sheet())return;
  const prev=info, changed=owner!==chat || english!==en || overview?.target!==scope?.target;
  if(changed && sheet().open)close();
  owner=chat; info=data;english=en;call=send;overview=scope;entry();
  if(overview || !sheet().open || changed || busy || loading)return;
  if(tab===2 && JSON.stringify(prev?.alerts)!==JSON.stringify(info?.alerts)) draw(true);
  if(tab!==1)return;
  if(info?.watch?.state==='active' && status().textContent===tr('已提交，请核对巡检状态。','Submitted. Check the reported status.'))status().textContent='';
  const w=info?.watch, p=prev?.watch;
  if(w?.id!==p?.id || w?.revision!==p?.revision || w?.state!==p?.state){
    if(editing && (w?.id!==p?.id || w?.revision!==p?.revision || w?.state!=='active')){
      editing=false;pick='';resetDraft();
      status().textContent=tr('计划已变更，请核对当前版本。','Plan changed. Review the new version.');
    }
    draw(true);
  }else if(!editing && w && JSON.stringify(p)!==JSON.stringify(w))draw(true);
}
export function openInspection(i=0,id='',from?:HTMLElement,next=false){
  const d=sheet();
  if((!owner && !overview) || d.open || document.querySelector('dialog[open]'))return;
  invalidate();opener=from||byId('more-btn');tab=i;pick=id;nextOnly=next;
  editing=!!id && info?.watch?.state==='active';resetDraft();
  receipt=info?.preferences?.policy||'normal';
  byId('inspection-title').textContent=title();
  byId('iw-owner').textContent=tr('当前对话 · ','Current chat · ')+owner.slice(0,8);
  const x=byId('iw-close'); x.setAttribute('aria-label',tr('关闭','Close'));x.onclick=close;
  d.oncancel=e=>{e.preventDefault();close()};
  d.onclose=()=>{if(!d.open && content().childNodes.length)invalidate()};
  d.onclick=e=>{if(e.target===d && e.clientX<d.getBoundingClientRect().left)close()};
  d.querySelector('nav')!.hidden=!!overview;
  if(overview){
    const {target,select}=overview;
    byId('iw-owner').textContent=tr('全部历史','All history');
    node(content(),'h3',tr('回执和巡检按对话设置','Receipts and watches apply to one chat'));
    if(target){
      node(content(),'p',tr('切换到「当前对话」后即可查看和设置静默回执、创建巡检。','Switch to Current chat to set silent receipts or create a watch.'));
      node(content(),'small',tr('目标对话 · ','Target chat · ')+target.slice(0,8));
      button(actions(),tr('切换并打开','Switch and open'),()=>{close();select(target)},'iw-primary','switch-chat');
    }else{
      node(content(),'p',tr('请先在历史中选择一项属于反重力对话的任务，再打开这里。','Select a task linked to an Antigravity chat in history, then reopen this panel.'));
    }
    d.showModal(); x.focus({preventScroll:true});return;
  }
  d.querySelectorAll('nav button').forEach((b,k)=>{
    b.textContent=[tr('回执','Receipts'),tr('通知与定时','Schedules'),tr('提醒记录','Alerts')][k];
    (b as HTMLButtonElement).onclick=()=>{tab=k;draw()};
  });
  d.showModal(); x.focus({preventScroll:true});void inspect();
}
async function inspect(){
  const seq=generation;loading=true;status().textContent='';draw();
  try{
    const res=await call('inspect','',0,{search:filter,offset});
    if(seq!==generation)return;
    if(!Array.isArray(res?.items))throw Error();
    caps=res;receipt=savedReceipt(res);res.items.forEach((t:Task)=>tasks.set(t.id,t));
  }catch{if(seq===generation)status().textContent=tr('无法读取设置，请检查 MCP 和当前对话。','Check MCP and the current conversation.')}
  finally{if(seq===generation){loading=false;draw()}}
}
async function save(op:string,data:Record<string,unknown>={},w?:Watch){
  if(busy)return;
  const seq=generation;busy=true;
  status().textContent=tr('请核对本机确认窗口。关闭面板不会代替确认。','Check the local confirmation window. Closing this view does not confirm.');
  actions().querySelectorAll('button').forEach(b=>b.disabled=true);
  content().querySelectorAll('input,select,button,textarea').forEach(b=>b.setAttribute('disabled',''));
  try{
    const res=await call(op,w?.id||'',w?.revision??(op==='settings'?caps?.revision||0:0),data);
    if(seq!==generation)return;
    if(op==='settings'){
      if(!res.policy)throw Error();
      info={...info,alerts:info?.alerts||[],preferences:res};entry();busy=false;await inspect();
      if(seq===generation && caps)status().textContent='next_policy' in data ?
        tr('下一单设置已保存。','Next task setting saved.') : tr('当前对话设置已保存。','Saved for this chat.');
    }else{
      editing=false;pick='';resetDraft();
      if(res?.id && (!info?.watch || res.id!==info.watch.id || res.revision>=info.watch.revision)){
        info={...info,alerts:info?.alerts||[],watch:res};entry();
      }
      status().textContent=tr('已提交，请核对巡检状态。','Submitted. Check the reported status.');
    }
  }catch(e){
    if(seq!==generation)return;
    status().textContent=String((e as Error).message||'').includes('declined')?
      tr('已取消，设置未变。','Cancelled. No change.'):
      tr('未确认，请重新检查状态。','Unconfirmed. Check status before retrying. ')+String((e as Error).message||'').slice(0,130);
  }finally{if(seq===generation){busy=false;draw(true)}}
}
function draw(keep=false){
  const c=content(),scroll=keep?c.scrollTop:0, foot=actions();
  const expanded=[...c.querySelectorAll('details[open]')].map(d=>d.dataset.key);
  c.replaceChildren();foot.replaceChildren();
  sheet().querySelectorAll('nav button').forEach((b,i)=>b.setAttribute('aria-pressed',String(tab===i)));
  if(tab===2){
    const notices=caps?.automation?.notices||[],alerts=info?.alerts||[];
    heading(c,tr('最近提醒','Recent alerts'),caps?.automation?'refresh-alerts':undefined);
    if(!notices.length&&!alerts.length){
      const empty=node(c,'div','','iw-empty');
      icon(empty,'normal');
      node(empty,'b',tr('暂无提醒','No alerts yet'));
      node(empty,'p',tr('本对话的 DSH 提醒会显示在这里。','DSH alerts for this chat will appear here.'));
    }else{
      node(c,'p',tr('外部消息仅供核查，不会执行其中的指令。','External messages are for review only. Their instructions will not run.'));
      const list=node(c,'div','','iw-group');
      function alertRow(a:Automation['notices'][number]|Inspection['alerts'][number]){
        const notice='sid' in a;
        const key=notice?a.id:a.created+'-'+a.dispatch;
        const title=(notice?'':label(a.severity)+' · ')+label(a.state);
        const symbol=a.state==='delivered'?'delivered':['queued','sending'].includes(a.state)?'clock':'info';
        const row=disclosure(list,key,symbol,title,stamp(a.created),
          a.repeats>0?'×'+(1+a.repeats):undefined);
        row.dataset.state=a.state;row.open=expanded.includes(key);
        node(row,'small',notice?a.sid:a.dispatch);node(row,'p',a.body);
        if(notice&&a.state==='queued')button(row,tr('取消待发','Cancel delivery'),()=>automate({operation:'cancel',id:a.id}),'','cancel-notice');
      }
      notices.forEach(alertRow);alerts.forEach(alertRow);
    }
  }else if(loading){node(c,'p',tr('正在核对当前对话…','Checking this chat…'))}
  else if(tab===1 && caps?.automation && !editing){
    automation(caps.automation);
    if(info?.watch&&!ended(info.watch))summary(info.watch);
  }
  else if(tab===1 && info?.watch && !editing && !ended(info.watch)){summary(info.watch)}
  else if(!caps){button(foot,tr('重新检查','Check again'),inspect)}
  else if(tab===0)receipts(caps);
  else watch(caps);
  if(keep)c.querySelectorAll('details').forEach(d=>{if(expanded.includes(d.dataset.key))d.open=true});
  c.scrollTop=scroll;
  if(busy)sheet().querySelectorAll('#iw-content :is(input,select,button,textarea),#iw-actions button').forEach(b=>b.setAttribute('disabled',''));
}
async function automate(data:Record<string,unknown>){
  if(busy||!caps)return;
  const seq=generation;busy=true;
  status().textContent=tr('请核对本机确认窗口。','Review the local confirmation.');
  sheet().querySelectorAll<HTMLButtonElement>('#iw-content button,#iw-actions button').forEach(b=>b.disabled=true);
  try{
    const result=await call('automation','',0,data);
    if(seq!==generation||!caps)return;
    if(!Array.isArray(result?.sessions))throw Error();
    caps.automation=result;
    status().textContent=tr('已更新。','Updated.');
  }catch(e){
    if(seq===generation)status().textContent=tr('未确认，请刷新后核对。','Unconfirmed. Refresh to check.')+String((e as Error).message||'').slice(0,120);
  }finally{if(seq===generation){busy=false;draw(true)}}
}

function automation(data:Automation){
  const c=content();
  const mode=(p:Policy)=>p.allowed?tr('已允许','Allowed'):tr('未允许','Off');
  const names=[tr('全局','Global'),tr('当前对话','Current chat'),tr('会话','Session')];
  function access(parent:HTMLElement,p:Policy,idx:number,sid=''){
    const scope=['global','chat','session'][idx];
    const group=node(parent,'div','','iw-access');
    const label=node(group,'label',names[idx]+tr('主动通知',' notifications'));
    const select=node(label,'select');select.dataset.scope=scope;
    for(const [i,name] of [idx?tr('跟随上级','Inherit'):tr('默认关闭','Off by default'),tr('允许','Allow'),
      idx?tr('禁止','Deny'):tr('紧急停用所有通知','Disable all notifications')].entries()){
      node(select,'option',name).value=['inherit','allow','deny'][i];
    }
    select.value=p.choices[idx];
    const box=node(group,'label','','iw-choice');
    const check=node(box,'input');check.type='checkbox';
    check.checked=select.value==='allow' && (p.responses?.[idx]??p.response)==='supervise';
    check.disabled=select.value!=='allow';
    node(box,'span',tr('允许在原授权内处理，未勾选时仅核查','Allow action within existing permissions. Leave unchecked for review only.'));
    select.onchange=()=>{check.disabled=select.value!=='allow';check.checked=false};
    button(group,tr('保存','Save'),()=>automate({operation:'policy',sid,scope,choice:select.value,
      response:check.checked?'supervise':'diagnose',stamp:p.stamp}),'','policy-'+scope);
  }
  heading(c,tr('主动通知','Notifications'),'refresh-plans');
  node(c,'p',tr('允许 DSH 在续派和定时任务中提醒原对话。','Let DSH notify this chat about follow-ups and scheduled tasks.'));
  const settings=disclosure(node(c,'div','','iw-group'),'defaults','settings',
    tr('对话与全局设置','Chat & global'),'',mode(data.policy));
  settings.dataset.allowed=String(data.policy.allowed);
  access(settings,data.policy,1);access(settings,data.policy,0);
  const quota=node(c,'p',tr('关闭通知后，定时计划仍会运行并消耗额度。','Schedules still run and use quota when notifications are off.'),'iw-info');
  icon(quota,'info');
  heading(c,tr('会话与计划','Sessions and schedules'));
  node(c,'p',tr('在 DSH 任务里写明检查内容、间隔和停止条件，即可创建计划。','To schedule a check, tell DSH what to check, how often and when to stop.'));
  const list=node(c,'div','','iw-group');
  if(!data.sessions.length)node(list,'p',tr('本对话暂无 DSH 会话。','No DSH sessions in this chat yet.'),'iw-empty');
  for(const s of data.sessions){
    const host=s.host==='sdk'?'SDK':tr('桌面','Desktop');
    const count=s.plans.length;
    const row=disclosure(list,s.sid,s.host==='sdk'?'sdk':'desktop',host+' · '+s.preset,
      (s.online?tr('在线','Online'):tr('离线','Offline'))+' · '+count+tr(' 个计划',count===1?' schedule':' schedules'),mode(s.policy));
    row.dataset.allowed=String(s.policy.allowed);
    node(row,'small',s.sid);
    node(row,'p',(s.tools||'—')+' · '+tr('通知来源 · ','Notification source · ')+
      (s.policy.source?names[['global','chat','session'].indexOf(s.policy.source)]:tr('默认','Default')));
    if(s.issue)node(row,'p',s.issue);
    for(const key of s.pending||[]){
      node(row,'p',tr('计划创建结果未确认。请先核对原宿主，避免重复创建。','Schedule creation unconfirmed. Check the original host before retrying.'));
      button(row,tr('核对创建结果','Review creation'),()=>automate({operation:'review',sid:s.sid,key}),'','review-creation');
    }
    access(row,s.policy,2,s.sid);
    for(const plan of s.plans){
      const group=node(row,'section','','iw-session');
      node(group,'h3',plan.title);
      node(group,'small',plan.id);
      node(group,'p',(plan.status==='active'?tr('运行中','Active'):label(plan.status))+' · '+
        tr('最近执行 ','Last execution ')+(plan.execution?label(plan.execution):'—'));
      if(plan.status==='active')node(group,'p',tr('下次 ','Next ')+stamp(Date.parse(plan.due)));
      node(group,'p',plan.prompt);
      const modify=(operation:string,fields:Record<string,string>={})=>automate({
        operation,sid:s.sid,id:plan.id,modified:plan.modified,...fields});
      if(['active','paused','inactive'].includes(plan.status)){
        const active=plan.status==='active',op=active?'pause':'resume';
        button(group,active?tr('暂停','Pause'):tr('恢复','Resume'),()=>modify(op),'','schedule-'+op);
      }
      button(group,tr('停止并删除','Stop and delete'),()=>modify('delete'),'','schedule-delete');
      const edit=node(group,'details');edit.dataset.key=plan.id;
      node(edit,'summary',tr('编辑检查要求和时间','Edit prompt and timing'));
      const prompt=node(node(edit,'label',tr('检查要求','Instructions')),'textarea');prompt.value=plan.prompt;
      const rule=node(node(edit,'label',tr('原生规则','Native rule')),'textarea');rule.value=plan.rule;
      button(edit,tr('保存计划','Save schedule'),()=>modify('update',{prompt:prompt.value,rule:rule.value}),'','schedule-update');
    }
  }
}
function receipts(cap:Caps){
  const c=content(),first=node(c,'section');
  const mode=(v?:string)=>v==='silent'?tr('静默完成','Silent'):tr('正常通知','Normal');
  const scopeRow=node(first,'div','','iw-row iw-range');
  node(scopeRow,'h3',tr('生效范围','Apply to'));
  const scopes=node(scopeRow,'div','','iw-scope');
  scopes.setAttribute('role','group');scopes.setAttribute('aria-label',tr('生效范围','Apply to'));
  for(const once of [false,true]){
    const b=button(scopes,once?tr('下一单','Next task'):tr('本对话默认','Chat default'),()=>{
      if(once===nextOnly)return;
      nextOnly=once;receipt=savedReceipt(cap);status().textContent='';draw();
      content().querySelector<HTMLButtonElement>('.iw-scope [aria-pressed=true]')?.focus({preventScroll:true});
    },'',once?'next-receipt':'chat-receipt');
    b.setAttribute('aria-pressed',String(nextOnly===once));
  }
  node(first,'h3',tr('任务完成后','When a task finishes'));
  node(first,'p',nextOnly?
    tr('仅对下一单 DSH 生效，单笔指定优先。续派和 Codex 不占用这次设置。','Used once for DSH. Explicit task settings take priority. Follow-ups and Codex do not use it.'):
    tr('适用于本对话新派发的 DSH 任务。','Applies to new DSH tasks in this chat.'));
  const choices=node(first,'div','','iw-group');
  choices.setAttribute('role','radiogroup');choices.setAttribute('aria-label',tr('任务完成后','When a task finishes'));
  const submit=button(actions(),tr('保存设置','Save'),()=>save('settings',nextOnly?{next_policy:receipt}:{policy:receipt}), 'iw-primary','settings');
  submit.disabled=receipt===savedReceipt(cap);
  for(const [value,name,hint] of [
    ['inherit',nextOnly?tr('跟随本对话','Use chat default'):tr('跟随全局','Use global default'),
      tr('当前为「','Currently ')+mode(nextOnly?cap.policy:cap.global_policy)+tr('」','')],
    ['normal',tr('正常通知','Normal'),tr('任务完成时通知反重力','Notify Antigravity on success')],
    ['silent',tr('静默完成','Silent'),tr('保存结果并更新面板，不唤醒原对话','Save results without waking the chat')]] as const){
    const row=node(choices,'label','','iw-option');
    icon(node(row,'span','','iw-symbol'),value);
    const text=node(row,'span');node(text,'b',name);node(text,'small',hint);
    const radio=node(row,'input');
    radio.type='radio';radio.name='iw-policy';radio.value=value;radio.checked=receipt===value;
    radio.disabled=value==='silent'&&!cap.events;
    radio.onchange=()=>{receipt=value;submit.disabled=receipt===savedReceipt(cap)};
  }
  const note=node(c,'details','','iw-help');note.dataset.key='receipt-help';
  icon(node(note,'summary',tr('通知例外与默认设置','Exceptions and defaults')),'info');
  node(note,'p',tr('失败、中止、审批、待回答问题、Goal 报告和已授权的主动提醒按原有规则处理。','Failures, cancellations, approvals, questions, Goal reports and authorized alerts keep their usual behavior.'));
  node(note,'p',tr('全局默认可在「新对话默认配置」中修改。','Change the global default under New chat defaults.'));
  node(c,'p',tr('运行中的任务不变。续派沿用原任务设置，可在「回复并继续」中修改。','Running tasks are unchanged. Replies inherit the parent setting unless overridden.'),'iw-caption');
  if(!cap.events)unavailable(tr('静默需要启用全局 Monitor Sidecar，并使用事件通知。定时检查仍按原方式跟进。','Enable the global Monitor sidecar and event notifications. Timers keep their normal behavior.'));
}
function unavailable(msg:string){
  node(content(),'p',msg,'iw-hint');button(content(),tr('重新检查','Check again'),inspect);
}
function summary(w:Watch){
  const c=content(),foot=actions();
  node(c,'h3',label(w.state)+' · '+w.host+' · v'+w.revision);
  node(c,'p',tr('只读巡检 · 每 ','Read-only · ')+w.minutes+tr(' 分钟 · 使用 DSH 额度',' min · uses DSH quota'));
  for(const id of w.targets)node(c,'p',tasks.get(id)?.label||id).title=id;
  const s=node(c,'section');
  if(w.include_progress)node(s,'p',tr('包含进展摘要','Includes progress excerpts'));
  if(w.log_count)node(s,'p',tr('日志文件 · ','Log files · ')+w.log_count);
  if(w.review)node(s,'p',tr('判断条件 · ','Review rule · ')+w.review);
  if(w.response==='supervise')node(s,'p',tr('原对话可在授权内纠偏或续派','Verified in-scope corrections allowed'));
  if(w.stale_minutes)node(s,'p',tr('运行中无更新提醒　','Running without updates  ')+w.stale_minutes+' min');
  for(const [k,v] of [[tr('最近触发','Last run'),w.triggered],[tr('最近完成','Completed'),w.completed],
    [tr('下次检查','Next'),w.next],[tr('到期时间','Expires'),w.expires]] as const)node(s,'p',k+'　'+stamp(v));
  if(w.failure)node(s,'p',w.failure,'iw-bad');
  if(!ended(w))button(foot,tr('停止','Stop'),()=>save('stop',{},w),'iw-bad','stop');
  if(w.state==='active' && caps)button(foot,tr('修改','Edit'),()=>{editing=true;resetDraft();void inspect()},'','edit');
  if(w.state==='active')button(foot,tr('暂停','Pause'),()=>save('pause',{},w),'iw-primary','pause');
  if(w.state==='paused')button(foot,tr('恢复','Resume'),()=>save('resume',{},w),'iw-primary','resume');
  if(w.state==='offline')unavailable(tr('请检查 DSH 及 Sidecar 是否在线。','Check DSH and the sidecar.'));
}
function watch(cap:Caps){
  const c=content(),foot=actions(),w=info?.watch;
  if(editing)button(foot,tr('取消修改','Cancel'),()=>{editing=false;pick='';resetDraft();draw()});
  if(!cap.events)return unavailable(tr('请在反重力 App 开启全局 Monitor Sidecar，使用事件通知并重载 MCP。','Enable the global Monitor sidecar and event notifications, then reload MCP.'));
  if(!cap.host){
    node(c,'h3',tr('桌面巡检未开启','Desktop watches are off'));
    if(!cap.ready)return unavailable(tr('请启动支持原生定时任务的 DSH 桌面端。若刚更新插件，请重启 DSH。','Start a compatible DSH desktop app. Restart DSH after a bridge update.'));
    if(cap.locked)return unavailable(tr('桌面巡检由启动环境管理，请检查 ANTIGRAVITY_MONITOR_WATCH_DESKTOP。','Check the managed ANTIGRAVITY_MONITOR_WATCH_DESKTOP setting.'));
    node(c,'p',tr('仅允许当前对话创建只读巡检。每个计划仍需本机确认，不会自动创建或消耗模型额度。','Enable read-only watches for this chat. Each plan still needs confirmation. No checks start now.'));
    button(foot,tr('启用桌面巡检','Enable desktop watches'),()=>save('settings',{desktop:true}),'iw-primary','enable');return;
  }
  if(!editing && !cap.selected)return unavailable(tr('请先在当前对话选择 DSH，并完成一笔派单。','Select DSH and dispatch a task in this chat first.'));
  const head=node(c,'section');
  node(head,'h3',(editing?tr('修改巡检','Edit watch'):tr('创建巡检','Create watch'))+' · '+cap.host);
  node(head,'p',tr('默认只检查任务编号、状态和更新时间。正常时静默，失败或中止时提醒原对话。','By default only IDs, states and update times are shared. Alert this chat on failure or cancellation.'));
  if(w && ended(w) && !editing){
    const prev=node(head,'details');node(prev,'summary',tr('上次巡检 · ','Previous watch · ')+label(w.state));
    node(prev,'p',w.targets.join(', ')+' · '+stamp(w.completed||w.expires));
    if(w.failure)node(prev,'p',w.failure);
    button(prev,tr('沿用参数','Reuse settings'),()=>{advanced(w);selected=new Set(w.targets);gap=w.minutes;stale=w.stale_minutes||0;draw()});
  }
  const top=node(head,'div','','iw-row');node(top,'b',tr('选择本对话任务','Select tasks'));const count=node(top,'small');
  const search=node(head,'input');search.type='search';search.maxLength=120;search.value=filter;
  search.placeholder=tr('搜索标题或任务编号','Search title or task ID');search.setAttribute('aria-label',search.placeholder);
  const list=node(head,'div','','iw-list'), pages=node(head,'div','','iw-row'),tags=node(head,'div','','iw-tags');
  const timing=node(c,'section'), pair=node(timing,'div','','iw-pair');
  function field(name:string,value:number,max:number,set:(v:number)=>void,container=pair,min=5){
    const l=node(container,'label',name);
    const input=node(l,'input');input.type='number';input.min=String(min);input.max=String(max);
    input.value=String(value);input.oninput=()=>{set(input.valueAsNumber);validate()};
    return input;
  }
  field(tr('检查间隔（分钟）','Interval (min)'),gap,1440,n=>gap=n);
  let duration:HTMLInputElement|undefined;
  if(editing)node(pair,'small',tr('到期时间　','Expires ')+stamp(w?.expires));
  else duration=field(tr('授权时长（分钟）','Duration (min)'),life,extended?10080:1440,n=>life=n, pair,6);
  const staleRow=node(timing,'label','','iw-row');staleRow.style.marginTop='12px';
  const cb=node(staleRow,'input');cb.type='checkbox';cb.checked=stale>0;
  node(staleRow,'span',tr('运行中无更新提醒','Warn about stale running tasks')).style.flex='1';
  const staleBox=node(timing,'div','','iw-pair');
  const st=field(tr('无更新时长（分钟）','No updates (min)'),stale||15,1440,n=>stale=n,staleBox);
  staleBox.hidden=!cb.checked;cb.onchange=()=>{staleBox.hidden=!cb.checked;stale=cb.checked?st.valueAsNumber:0;validate()};
  const extra=node(timing,'details','','iw-options');
  extra.open=extended||progress||supervise||!!rule||!!logText||replaceLogs;
  node(extra,'summary',tr('进展、日志与异常处置','Progress, logs and response'));
  function toggle(id:string,title:string,checked:boolean,set:(v:boolean)=>void){
    const row=node(extra,'label','','iw-row'),input=node(row,'input');
    input.type='checkbox';input.id='iw-'+id;input.checked=checked;
    node(row,'span',title).style.flex='1';
    input.onchange=()=>{set(input.checked);update()};
    return input;
  }
  toggle('extended',tr('扩展至 12 笔任务、最长 7 天','Up to 12 tasks and 7 days'),extended,v=>{
    extended=v;if(duration)duration.max=v?'10080':'1440';
  });
  toggle('progress',tr('发送目标、最近进展和结果摘要给 DSH','Send objective, progress and result excerpts to DSH'),progress,v=>progress=v);
  const rules=node(extra,'label',tr('额外判断条件','Additional checks'));
  const review=node(rules,'textarea');review.id='iw-review';review.maxLength=400;review.rows=2;
  review.placeholder=tr('例如，重复尝试同一失败方案或偏离目标时提醒','For example, flag repeated failed attempts or goal drift');
  review.value=rule;review.oninput=()=>{rule=review.value;validate()};
  const retained=editing?w?.log_count||0:0;
  if(retained)toggle('replace',tr('替换已有日志（留空移除）','Replace existing logs (blank removes them)')+' · '+retained,replaceLogs,v=>{
    replaceLogs=v;logBox.hidden=!v;
  });
  const logBox=node(extra,'label',tr('本地日志绝对路径，每行一个，最多 3 个','Absolute local log paths, up to 3, one per line'));
  logBox.hidden=!!retained&&!replaceLogs;
  const log=node(logBox,'textarea');log.id='iw-logs';log.rows=2;log.maxLength=1154;log.value=logText;
  log.placeholder='.log / .txt / .csv / .json / .jsonl';log.spellcheck=false;
  log.oninput=()=>{logText=log.value;validate()};
  const logs=()=>logText.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  const keep=()=>retained&&!replaceLogs;
  node(extra,'small',tr('DSH 会收到每个文件末尾最多 1200 字符。只选不含敏感信息的 UTF-8 文件，可仅检查日志。','DSH receives up to 1,200 trailing characters per UTF-8 file. Choose non-sensitive logs only. Tasks are optional with logs.'));
  toggle('supervise',tr('允许原对话核实后纠偏或续派','Allow verified corrections or redispatch'),supervise,v=>supervise=v);
  node(extra,'small',tr('仅限用户已有授权，保留原有审批。默认只诊断。','Existing permissions and approvals still apply. Diagnosis only by default.'));
  const hint=node(timing,'p','','iw-hint');hint.setAttribute('role','status');
  if(cap.desktop&&!cap.locked&&!editing)button(timing,tr('停用本对话的桌面巡检','Disable desktop watches for this chat'),()=>save('settings',{desktop:false}),'','disable');
  const submit=button(foot,editing?tr('保存修改','Save changes'):tr('创建巡检','Create watch'),()=>{
    if(!validate())return;
    const options={extended,include_progress:progress,review:rule.trim(),response:supervise?'supervise':'diagnose',
      ...(keep()?{}:{logs:logs()})};
    const key=JSON.stringify([[...selected],gap,life,stale,editing,w?.revision,options]);
    if(key!==planKey){token=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');planKey=key}
    void save(editing?'update':'create',{request_id:token,dispatches:[...selected],interval_minutes:gap,
      stale_minutes:stale,...options,...(editing?{}:{duration_minutes:life})},editing?w:undefined);
  },'iw-primary',editing?'update':'create');
  function validate(){
    const valid=(v:number)=>Number.isInteger(v)&&v>=5&&v<=1440;
    const n=keep()?retained:logs().length;
    const err=!selected.size&&!n?tr('请选择任务或添加日志。','Select tasks or add logs.')
      : selected.size>(extended?12:5)?tr('请减少任务或开启扩展。','Reduce tasks or enable extended mode.')
      : n>3?tr('最多 3 个日志文件。','Select up to 3 files.')
      : !valid(gap)||cb.checked&&!valid(stale)?tr('请输入 5 至 1440 的整数。','Enter whole minutes from 5 to 1440.')
      : editing ? (Date.now()+gap*60000+1000>=(w?.expires||0)?tr('下次检查将超过到期时间。','The next run exceeds the expiry.'):'')
      : !Number.isInteger(life)||life<=gap||life>(extended?10080:1440)?tr('时长须大于间隔，默认最长 1 天，扩展后 7 天。','Duration must exceed the interval. Limit 1 day, or 7 in extended mode.'):'';
    submit.disabled=busy||!!err;
    hint.textContent=err||(english?'Check '+selected.size+' task(s), '+n+' log(s) every '+gap+' min. Until ':'每 '+gap+' 分钟检查 '+selected.size+' 笔任务、'+n+' 个日志。预计到期 ')+stamp(editing?w?.expires:Date.now()+life*60000)+tr('。使用 DSH 额度，需本机确认。','. Uses DSH quota. Confirm locally.');
    return !err;
  }
  function update(){
    count.textContent=selected.size+' / '+(extended?12:5);tags.replaceChildren();
    for(const id of selected)button(tags,id+' ×',()=>{selected.delete(id);update()});
    for(const input of list.querySelectorAll('input')){
      input.checked=selected.has(input.value);input.disabled=busy||(!input.checked&&selected.size>=(extended?12:5))||input.value===w?.root;
    }
    validate();
  }
  function rows(res:Caps){
    list.replaceChildren();pages.replaceChildren();
    if(!res.items.length)node(list,'small',tr('没有匹配的任务','No matching tasks'));
    for(const t of res.items){
      tasks.set(t.id,t);
      const row=node(list,'label'), input=node(row,'input');input.type='checkbox';input.value=t.id;
      row.dataset.state=t.status;
      const text=node(row,'span',t.label||t.id);node(text,'small',(t.executor||'').toUpperCase()+' · '+t.id);
      row.title=t.label+' · '+t.id;node(row,'em',label(t.status));
      input.onchange=()=>{if(input.checked && selected.size<(extended?12:5))selected.add(t.id);else selected.delete(t.id);update()};
    }
    if(offset)button(pages,tr('上一页','Previous'),()=>query(Math.max(0,offset-50)));
    if(res.more)button(pages,tr('下一页','Next'),()=>query(offset+50));
    update();
  }
  async function query(n:number){
    const seq=++lookup;
    try{
      const res=await call('inspect','',0,{search:filter,offset:n});
      if(seq!==lookup||!list.isConnected||busy)return;
      offset=n;cap.items=res.items;cap.more=res.more;rows(cap);
    }catch{if(seq===lookup && list.isConnected)status().textContent=tr('查询失败，请重试。','Search failed. Try again.')}
  }
  search.oninput=()=>{filter=search.value;lookup++;window.clearTimeout(queryTimer);queryTimer=window.setTimeout(()=>{if(search.isConnected)void query(0)},240)};
  rows(cap);
}
