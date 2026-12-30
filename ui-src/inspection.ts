import { mountApprovals } from './approvals';
import { syncSelects } from './picker';

type Pref = {policy:'normal'|'silent'; choice?:string; next_policy?:'normal'|'silent'|null;
  global_policy?:'normal'|'silent'; revision:number};
type Policy = {stamp:string;allowed:boolean;source:string;choices:string[]};
type Plan = {shared_run?:boolean;turn_key?:string;report?:boolean;report_revision?:number;converted?:boolean;host?:string;kind?:string;reserved?:string;history?:{host:string;native:string;state:string;modified:string}[];id:string;title:string;prompt:string;rule:string;status:string;due:string;modified:string;execution?:string};
type Automation = {messaging?:{project:string;enabled:boolean;receive:boolean;revision:number;inbox:number;peers:string[];titles:Record<string,string>};policy:Policy;sessions:{sid:string;host:string;online:boolean;preset:string;tools:string;
  handoff?:{source:string;destination:string;phase:string;started:number;finished:number};
  environment?:{revision:number;directory:string;ceiling:string;preset:string;changed:number}[];
  issue?:string;pending?:string[];plans:Plan[];policy:Policy}[];failures?:{sid:string;code:string;count:number;updated:number;recovered?:number}[];
  migrations?:{id:string;state:string;host:string;minutes:number;expires:number;review?:string;targets:string[];logs:string[];revision:number;issue?:string}[];
  notices:{id:string;target?:string;sender?:string;length?:number;problem?:string;sid:string;state:string;body:string;created:number;repeats:number}[]};
type Caps = Pref & {events:boolean;automation?:Automation};
export type Inspection = {preferences?:Pref};
type Call=(action:string, id:string, revision:number, data:Record<string,unknown>)=>Promise<any>;
const byId=(id:string)=>document.getElementById(id)!;
const sheet=()=>byId('inspection-dialog') as HTMLDialogElement;
const content=()=>byId('iw-content');
const actions=()=>byId('iw-actions');
const status=()=>byId('iw-status');
const tr=(cn:string,en:string)=>english?en:cn;
const title=()=>web?tr('定时管理','Schedules'):tr('DSH 管理','DSH controls');
const names:Record<string,string>={active:'运行中',pending:'准备中',paused:'已暂停',changing:'变更中',offline:'离线',
  stopped:'已停止',expired:'已到期',failed:'失败',queued:'排队中',delivered:'宿主已接收',uncertain:'待核实',
  recorded:'仅记录',sending:'发送中',revoked:'已撤销',cancelled:'已取消',limited:'已限流',merged:'已合并',completed:'已完成',
  aborted:'已中止',running:'执行中',draft:'等待转换',registered:'已登记',archived:'已归档',linked:'已转换',blocked:'待核实'};
const label=(s:string)=>english?(s==='delivered'?'Host accepted':s):(names[s]||s);
const stamp=(n?:number)=>n?new Date(n).toLocaleString(english?'en-US':'zh-CN'):'—';
type Overview = {target:string; select:(target:string)=>void};
type WebTarget={key:string;chat:string;sid:string;token:string;label:string};
type WebSchedules={resolve:(key?:string)=>WebTarget|undefined;
  send:(chat:string,token:string,data:Record<string,unknown>)=>Promise<Automation>};
let web:WebSchedules|undefined, bound:WebTarget|undefined, plans:Automation|undefined;
let overview:Overview|undefined;
let owner='', info:Inspection|undefined, english=false, call:Call, caps:Caps|undefined;
let tab=0, generation=0, opener:HTMLElement|null=null, busy=false, loading=false;
let receipt='normal';
const reading=new Map<string,number>();
let nextOnly=false;
function savedReceipt(cap:Caps){
  return nextOnly ? cap.next_policy || 'inherit' : cap.choice || cap.policy;
}
function node<K extends keyof HTMLElementTagNameMap>(parent:HTMLElement,tag:K,text='',cls=''){
  const el=document.createElement(tag); if(text) el.textContent=text;
  if(cls) el.className=cls; parent.append(el); return el;
}
// A refresh or chat change replaces the controls and may also rebind the MCP caller.
const currentControl=(el:HTMLElement)=>sheet().open&&sheet().contains(el);
function button(parent:HTMLElement,text:string,click:()=>void,cls='',op=''){
  const b=node(parent,'button',text,cls); b.type='button';
  b.onclick=()=>{if(currentControl(b)&&!b.disabled)click()};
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
function invalidate(){
  generation++;reading.clear();caps=undefined;plans=undefined;bound=undefined;
  busy=false;loading=false;
  content().replaceChildren();actions().replaceChildren();status().textContent='';
  byId('iw-owner').textContent='';
  byId('iw-approvals').replaceChildren();
  byId('iw-approvals').hidden=true;
  content().hidden=byId('iw-foot').hidden=false;
}
function close(){
  const d=sheet(); if(!d.open) return;
  d.close();invalidate();
  if(opener?.isConnected) opener.focus({preventScroll:true});
}
function entry(){
  const el=byId('inspection-entry');
  el.hidden=web?!web.resolve():!owner && !overview;
  el.querySelector('span')!.textContent=title();
  el.title=web?tr('管理所选任务所属对话的定时计划','Manage schedules for the selected task’s chat'):tr('回执、通知与定时、提醒记录和审批','Receipts, notifications, schedules, alerts and approvals');
  const silent=info?.preferences?.policy==='silent';
  el.querySelector('small')!.textContent=silent?tr('静默','Silent'):'';
  byId('inspection-shortcut').textContent=title();
  byId('menu-watch-task').querySelector('span')!.textContent=web?title():tr('通知与定时','Notifications & schedules');
}
export function renderInspection(chat:string, data:Inspection|undefined, en:boolean, send:Call, scope?:Overview, browser?:WebSchedules){
  if(!byId('inspection-entry')||!sheet())return;
  const changed=owner!==chat || english!==en || overview?.target!==scope?.target;
  if(sheet().open && (changed || (bound && browser?.resolve(bound.key)?.token!==bound.token)))close();
  web=browser;
  owner=chat; info=data;english=en;call=send;overview=scope;entry();
}
export function openInspection(i=0,id='',from?:HTMLElement,next=false){
  const d=sheet();
  const target=web?.resolve(id||undefined);
  if((web?!target:!owner && !overview) || d.open || document.querySelector('dialog[open]'))return;
  invalidate();bound=target;opener=from||byId('more-btn');tab=bound?1:i;nextOnly=next;
  receipt=info?.preferences?.policy||'normal';
  byId('inspection-title').textContent=title();
  const chat=byId('iw-owner');
  chat.textContent=bound?tr('管理对话：','Managing chat: ')+bound.label:tr('当前对话：','Current chat: ')+owner.slice(0,8);
  chat.title=bound?.chat||'';
  const x=byId('iw-close'); x.setAttribute('aria-label',tr('关闭','Close'));x.onclick=close;
  d.oncancel=e=>{e.preventDefault();close()};
  d.onclose=()=>{if(!d.open && (content().childNodes.length || byId('iw-approvals').childNodes.length))invalidate()};
  d.onclick=e=>{if(e.target===d && e.clientX<d.getBoundingClientRect().left)close()};
  d.querySelector('nav')!.hidden=!!overview||!!bound;
  if(bound){
    d.showModal();x.focus({preventScroll:true});void inspect();return;
  }
  if(overview){
    const {target,select}=overview;
    byId('iw-owner').textContent=tr('全部历史','All history');
    node(content(),'h3',tr('请先选择要管理的对话','Choose a chat to manage'));
    if(target){
      node(content(),'p',tr('切换到「当前对话」即可管理回执、通知、定时与审批。','Switch to Current chat to manage receipts, notifications, schedules and approvals.'));
      node(content(),'small',tr('目标对话：','Target chat: ')+target.slice(0,8));
      button(actions(),tr('切换并打开','Switch and open'),()=>{close();select(target)},'iw-primary','switch-chat');
    }else{
      node(content(),'p',tr('请先在历史中选择一项属于反重力对话的任务，再打开这里。','Select a task linked to an Antigravity chat in history, then reopen this panel.'));
    }
    d.showModal(); x.focus({preventScroll:true});return;
  }
  d.querySelectorAll('nav button').forEach((b,k)=>{
    b.textContent=[tr('回执','Receipts'),tr('通知与定时','Schedules'),tr('提醒记录','Alerts'),tr('审批','Approvals')][k];
    (b as HTMLButtonElement).onclick=()=>{if(tab!==k){tab=k;draw()}};
  });
  d.showModal(); x.focus({preventScroll:true});void inspect();
}
function sendWeb(data:Record<string,unknown>){
  if(!bound || !web || web.resolve(bound.key)?.token!==bound.token)throw Error();
  return web.send(bound.chat,bound.token,data);
}
async function inspect(){
  if(loading||busy)return;
  const seq=generation;loading=true;status().textContent='';
  const refresh=!!bound && !!plans;
  if(refresh)content().querySelectorAll('button').forEach(b=>b.disabled=true);
  else draw();
  try{
    if(bound){
      const result=await sendWeb({operation:'inspect'});
      if(seq===generation)plans=result;
    }else{
      const res=await call('inspect','',0,{});
      if(seq!==generation)return;
      if(!Number.isInteger(res?.revision))throw Error();
      caps=res;plans=res.automation;receipt=savedReceipt(res);
    }
  }catch(e){
    if(seq!==generation)return;
    if(bound){
      plans=undefined;
      status().textContent=tr('无法读取计划，请刷新并核对原对话。','Unable to load schedules. Refresh and check the original chat. ')+String((e as Error).message||'').slice(0,120);
    }else status().textContent=tr('无法读取设置，请检查 MCP 和当前对话。','Check MCP and the current conversation.');
  }finally{if(seq===generation){loading=false;draw(refresh)}}
}
async function save(op:string,data:Record<string,unknown>={}){
  if(busy)return;
  const seq=generation;busy=true;
  status().textContent=tr('请核对本机确认窗口。关闭面板不会代替确认。','Check the local confirmation window. Closing this view does not confirm.');
  actions().querySelectorAll('button').forEach(b=>b.disabled=true);
  content().querySelectorAll('input,select,button,textarea').forEach(b=>b.setAttribute('disabled',''));
  try{
    const res=await call(op,'',caps?.revision||0,data);
    if(seq!==generation)return;
    if(op==='settings'){
      if(!res.policy)throw Error();
      info={preferences:res};entry();busy=false;await inspect();
      if(seq===generation && caps)status().textContent='next_policy' in data ?
        tr('下一单设置已保存。','Next task setting saved.') : tr('当前对话设置已保存。','Saved for this chat.');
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
  const approvals=byId('iw-approvals');
  content().hidden=byId('iw-foot').hidden=tab===3;
  approvals.hidden=tab!==3;
  if(tab===3){
    mountApprovals(approvals);
    return;
  }
  if(tab===2){
    alerts(c,expanded);
  }else if(loading){node(c,'p',tr('正在核对当前对话…','Checking this chat…'))}
  else if(tab===1 && plans)automation(plans,!keep);
  else if(!caps){button(foot,tr('重新检查','Check again'),inspect)}
  else if(tab===0)receipts(caps);
  else unavailable(tr('请重载 Monitor。','Reload Monitor.'));
  if(keep)c.querySelectorAll('details').forEach(d=>{if(expanded.includes(d.dataset.key))d.open=true});
  syncSelects(c);
  c.scrollTop=scroll;
  if(busy)sheet().querySelectorAll('#iw-content :is(input,select,button,textarea),#iw-actions button').forEach(b=>b.setAttribute('disabled',''));
}
async function automate(data:Record<string,unknown>){
  if(busy||loading||!plans)return;
  const seq=generation;busy=true;
  status().textContent=tr('请核对本机确认窗口。','Review the local confirmation.');
  sheet().querySelectorAll<HTMLButtonElement>('#iw-content button,#iw-actions button').forEach(b=>b.disabled=true);
  try{
    const result=bound ? await sendWeb(data) : await call('automation','',0,data);
    if(seq!==generation||!plans)return;
    if(!Array.isArray(result?.sessions))throw Error();
    plans=result;
    if(caps)caps.automation=result;
    status().textContent=tr('已更新。','Updated.');
  }catch(e){
    if(seq!==generation)return;
    const message=String((e as Error).message||'');
    if(message.includes('declined'))status().textContent=tr('已取消，计划未变。','Cancelled. No change.');
    else{
      if(bound)plans=undefined;
      status().textContent=tr('未确认，请刷新后核对。','Unconfirmed. Refresh to check. ')+message.slice(0,120);
    }
  }finally{if(seq===generation){busy=false;draw(true)}}
}

function automation(data:Automation,initial:boolean){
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
    button(group,tr('保存','Save'),()=>automate({operation:'policy',sid,scope,choice:select.value,
      stamp:p.stamp}),'','policy-'+scope);
  }
  if(bound){
    heading(c,tr('定时计划','Schedules'),'refresh-plans');
    node(c,'p',tr('更改计划前，请在本机确认窗口核对对话、会话和计划。','Check the chat, session and schedule in the local confirmation window.'));
  }else{
    heading(c,tr('主动通知','Notifications'),'refresh-plans');
    node(c,'p',tr('只想允许这一轮发通知？派单时在授权弹窗里选择「仅本次」即可。','To allow notifications for one turn, choose “This turn” in the permission dialog when you send the task.'));
    const settings=disclosure(node(c,'div','','iw-group'),'defaults','settings',
      tr('对话与全局设置','Chat & global'),'',mode(data.policy));
    settings.dataset.allowed=String(data.policy.allowed);
    access(settings,data.policy,1);access(settings,data.policy,0);
    const project=data.messaging;
    if(project?.project){
      const group=disclosure(node(c,'div','','iw-group'),'project','settings',tr('项目内通信','Project messages'),
        project.enabled?tr('已开启','On'):tr('已关闭','Off'));
      node(group,'p',tr('只允许同一项目的对话互发消息。派单归属和审批权保持不变。','Only chats in this project may exchange messages. Ownership and approvals stay with the original chat.'));
      const actions=node(group,'div','','iw-project-actions');
      button(actions,project.enabled?tr('关闭项目互发','Disable project messages'):tr('开启项目互发','Enable project messages'),
        ()=>automate({operation:'messaging',scope:'project',enabled:!project.enabled,revision:project.revision,project:project.project}),'','project-messages');
      button(actions,project.receive?tr('本对话拒收','Mute this inbox'):tr('本对话允许接收','Unmute this inbox'),
        ()=>automate({operation:'messaging',scope:'inbox',enabled:!project.receive,revision:project.inbox,project:project.project}),'','mute-inbox');
      const peers=node(group,'details','','iw-peers');
      node(peers,'summary',tr('查看对话 ID','Find a chat ID'));
      for(const id of project.peers)node(peers,'p',[project.titles[id],id].filter(Boolean).join(' · '));
    }
  }
  const quota=node(c,'p',tr('关闭通知后，定时计划仍会运行并消耗额度。','Schedules still run and use quota when notifications are off.'),'iw-info');
  icon(quota,'info');
  if(data.migrations?.length){
    heading(c,tr('旧版计划转换','Legacy schedules'));
    const migrations=node(c,'div','','iw-group');
    for(const item of data.migrations){
      const entry=disclosure(migrations,item.id,'clock',label(item.state),item.host+tr('，到期时间：',', expires ')+stamp(item.expires));
      entry.classList.add('iw-session');
      node(entry,'small',item.id);
      node(entry,'p',tr('间隔（分钟）','Interval (minutes) ')+item.minutes);
      const targets=[...item.targets,...item.logs];
      if(item.state==='draft'){
        const keep=targets.map(text=>{
          const label=node(entry,'label');
          const input=node(label,'input');input.type='checkbox';input.checked=true;
          label.append(text);
          return input;
        });
        const interval=node(node(entry,'label',tr('新间隔（分钟）','New interval (minutes)')),'input');
        interval.type='number';interval.min=String(item.minutes);interval.max='1440';interval.value=String(item.minutes);
        const review=node(node(entry,'label',tr('检查条件','Review criteria')),'textarea');
        review.maxLength=400;review.value=item.review||'';
        button(entry,tr('保存暂停草稿','Save paused draft'),()=>automate({operation:'edit_draft',id:item.id,
          revision:item.revision,minutes:interval.valueAsNumber,review:review.value,
          keep:keep.flatMap((input,i)=>input.checked?[i]:[])}),'','edit-draft');
      }else{
        for(const text of targets)node(entry,'p',text);
        if(item.review)node(entry,'p',item.review);
      }
      if(item.issue)node(entry,'p',item.issue);
      if(item.state==='draft'||item.state==='registered')
        button(entry,tr('核对并转换','Review and convert'),()=>automate({operation:'convert',id:item.id,
          revision:item.revision}),'','convert');
    }
  }
  heading(c,tr('会话与计划','Sessions and schedules'));
  node(c,'p',tr('在 DSH 任务里写明检查内容、间隔和停止条件，即可创建计划。','To schedule a check, tell DSH what to check, how often and when to stop.'));
  const list=node(c,'div','','iw-group');
  if(!data.sessions.length)node(list,'p',tr('本对话暂无 DSH 会话。','No DSH sessions in this chat yet.'),'iw-empty');
  const sid=bound?.sid;
  const sessions=sid ? [...data.sessions].sort((a,b)=>Number(b.sid===sid)-Number(a.sid===sid)) : data.sessions;
  for(const s of sessions){
    if(s.host==='goal'){
      const entry=disclosure(list,s.sid,'clock','Goal',s.sid,mode(s.policy));
      entry.dataset.allowed=String(s.policy.allowed);
      access(entry,s.policy,2,s.sid);
      continue;
    }
    const host=s.host==='sdk'?'SDK':tr('桌面','Desktop');
    const count=s.plans.length;
    const row=disclosure(list,s.sid,s.host==='sdk'?'sdk':'desktop',host+tr('（',' (')+s.preset+tr('）',')')+
      (bound?(' · '+s.sid.slice(-8)):''),
      (s.online?tr('在线','Online'):tr('离线','Offline'))+tr('，共 ',', ')+count+tr(' 个计划',count===1?' schedule':' schedules')+
      (s.pending?.length?tr('，',', ')+s.pending.length+tr(' 项待核对',' to review'):''),mode(s.policy));
    if(initial && sid===s.sid)row.open=true;
    row.dataset.allowed=String(s.policy.allowed);
    node(row,'small',s.sid);
    if(s.handoff){
      const h=s.handoff;
      node(row,'p',(h.phase==='complete'?tr('已从 ','Transferred from '):tr('正在从 ','Transferring from '))+
        h.source+tr(' 移交到 ',' to ')+h.destination+tr('（',' (')+stamp(h.finished||h.started)+tr('）',')'));
    }
    if(s.environment?.length){
      const details=node(row,'details');details.dataset.key=s.sid+'-env';
      node(details,'summary',tr('执行目录与权限','Workspace and access'));
      for(const e of s.environment)node(details,'p',tr('变更时间：','Changed: ')+stamp(e.changed)+
        tr('\n模式：','\nPreset: ')+e.preset+tr('，权限上限：',', access limit: ')+e.ceiling+tr('\n工作目录：','\nWorking folder: ')+e.directory);
    }
    node(row,'p',tr('工具模式：','Tool mode: ')+(s.tools||'—')+tr('\n通知权限来源：','\nNotification setting: ')+
      (s.policy.source?names[['global','chat','session'].indexOf(s.policy.source)]:tr('默认','Default')));
    if(s.issue)node(row,'p',s.issue);
    for(const key of s.pending||[]){
      node(row,'p',tr('计划创建结果未确认。请先核对原宿主，避免重复创建。','Schedule creation unconfirmed. Check the original host before retrying.'));
      button(row,tr('核对创建结果','Review creation'),()=>automate({operation:'review',sid:s.sid,key}),'','review-creation');
    }
    if(!bound)access(row,s.policy,2,s.sid);
    for(const plan of s.plans){
      const group=node(row,'section','','iw-session');
      node(group,'h3',plan.title);
      const targets:Record<string,string>={this_session:tr('在当前会话中运行','Run in this session'),
        new_once:tr('首次新建会话，之后继续使用','Create one session and reuse it'),
        new:tr('每次都新建会话','Create a new session for each run')};
      node(group,'p',targets[plan.kind||'this_session']+tr('（运行环境：',' (host: ')+(plan.host||s.host)+tr('）',')'));
      node(group,'small',plan.id);
      if(plan.history?.length){
        const history=node(group,'details');history.dataset.key=plan.id+'-hosts';
        node(history,'summary',tr('原生编号与宿主','Native IDs and hosts'));
        for(const h of plan.history)node(history,'p',tr('运行环境：','Host: ')+h.host+tr('\n更新时间：','\nUpdated: ')+stamp(Date.parse(h.modified))+tr('\n原生编号：','\nNative ID: ')+h.native+
          (h.state==='current'?tr('（当前）',' (current)') : tr('（历史）',' (previous)')));
        if(plan.reserved)node(history,'small',tr('目标会话 ','Target session ')+plan.reserved);
      }
      node(group,'p',tr('计划状态：','Schedule: ')+(plan.status==='active'?tr('已启用','Active'):label(plan.status))+
        tr('\n上次执行结果：','\nLast run: ')+(plan.execution?label(plan.execution):tr('暂无记录','No record yet')));
      if(plan.status==='active')node(group,'p',tr('下次执行时间：','Next run: ')+stamp(Date.parse(plan.due)));
      node(group,'p',plan.prompt);
      const modify=(operation:string,fields:Record<string,string>={})=>automate({
        operation,sid:s.sid,id:plan.id,modified:plan.modified,...fields});
      if(plan.status==='active' && !plan.converted && (plan.kind||'this_session')==='this_session' && plan.report_revision!==undefined){
        button(group,plan.report?tr('撤销本计划报告许可','Revoke schedule reports'):tr('仅在本计划触发时允许报告','Allow reports when this schedule fires'),
          ()=>automate({operation:'report',sid:s.sid,id:plan.id,modified:plan.modified,revision:plan.report_revision,
            enabled:!plan.report,stamp:s.policy.stamp}),'','schedule-report');
      }
      if(['active','paused','inactive'].includes(plan.status)){
        const active=plan.status==='active',op=active?'pause':'resume';
        button(group,active?tr('暂停','Pause'):tr('恢复','Resume'),()=>modify(op),'','schedule-'+op);
      }
      if(plan.shared_run)node(group,'p',tr('多个计划共用当前轮。单独暂停此计划不会中止本轮。','Several schedules share this run. Pausing this schedule leaves the current run in progress.'));
      if(plan.turn_key && plan.kind==='this_session' && plan.execution==='running' && plan.status==='active'){
        const key=plan.turn_key;
        button(group,tr('暂停并中止当前轮','Pause and stop current run'),
          ()=>modify('pause_and_stop',{turn_key:key}),'','schedule-pause-stop');
      }
      button(group,tr('停止并删除','Stop and delete'),()=>modify('delete'),'','schedule-delete');
      const edit=node(group,'details');edit.dataset.key=plan.id;
      node(edit,'summary',tr('编辑检查要求和时间','Edit prompt and timing'));
      const target=node(node(edit,'label',tr('目标','Target')),'select');
      for(const [value,name] of Object.entries(targets))node(target,'option',name).value=value;
      target.value=plan.kind||'this_session';
      const prompt=node(node(edit,'label',tr('检查要求','Instructions')),'textarea');prompt.value=plan.prompt;
      const rule=node(node(edit,'label',tr('原生规则','Native rule')),'textarea');rule.value=plan.rule;
      button(edit,tr('保存计划','Save schedule'),()=>modify('update',{prompt:prompt.value,rule:rule.value,...(target.value!==(plan.kind||'this_session')?{target:target.value}:{})}),'','schedule-update');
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
    radio.onchange=()=>{
      if(!currentControl(radio)||radio.disabled)return;
      receipt=value;submit.disabled=receipt===savedReceipt(cap);
    };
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

function alerts(c:HTMLElement,expanded:(string|undefined)[]){
  const data=caps?.automation;
  heading(c,tr('最近提醒','Recent alerts'),'refresh-alerts');
  if(!data?.notices.length&&!data?.failures?.length){
    const empty=node(c,'div','','iw-empty');
    icon(empty,'normal');
    node(empty,'b',tr('暂无提醒','No alerts yet'));
    node(empty,'p',tr('本对话的 DSH 提醒会显示在这里。','DSH alerts for this chat will appear here.'));
    return;
  }
  node(c,'p',tr('外部消息仅供核查。按本聊天中用户已有的指示处理。','Treat external messages as evidence and follow the user’s existing instructions.'));
  const list=node(c,'div','','iw-group');
  const reasons:Record<string,string>={
    invalid_object:tr('参数须为对象','Expected an object'),unknown_parameter:tr('多余字段','Unknown field'),
    invalid_message:tr('正文须为文本','Expected text'),empty_message:tr('正文为空','Empty message'),
    sensitive_content:tr('含敏感信息或控制字符','Sensitive content or control characters'),
    invalid_delivery:tr('投递方式无效','Invalid delivery'),invalid_dedupe_key:tr('去重键无效','Invalid deduplication key'),
    permission_revoked:tr('授权已变更','Permission changed'),unverified_source:tr('来源未核实','Source unverified'),
    turn_ended:tr('回合已结束','Turn ended'),turn_disabled:tr('本轮通知关闭','Notifications off for this turn'),
    call_limit:tr('本轮已达到 200 次上限','200 calls in this turn'),storage_unavailable:tr('暂时无法保存','Storage unavailable'),
    outcome_unknown:tr('入队状态待核实','Queue state unknown'),attachment_unavailable:tr('正文附件不可用，等待重试','Attachment unavailable, retry pending'),
  };
  for(const err of data.failures||[]){
    const row=disclosure(list,err.sid+err.updated,'info',err.recovered?tr('已修正','Corrected'):tr('未发送','Not sent'),
       stamp(err.updated),'×'+err.count);
    node(row,'small',err.sid);node(row,'p',reasons[err.code]||err.code);
  }
  for(const a of data.notices){
    const symbol=a.state==='delivered'?'delivered':['queued','sending'].includes(a.state)?'clock':'info';
    const row=disclosure(list,a.id,symbol,label(a.state),stamp(a.created),a.repeats>0?'×'+(1+a.repeats):undefined);
    row.dataset.state=a.state;row.open=expanded.includes(a.id);
    node(row,'small',[a.sid,a.target && (a.sender+' → '+a.target)].filter(Boolean).join(' · '));
    if(a.problem)node(row,'p',reasons[a.problem]||a.problem);
    if(a.state==='queued')button(row,tr('取消待发','Cancel delivery'),()=>automate({operation:'cancel',id:a.id}),'','cancel-notice');
    if(!a.body)continue;
    const seq=generation,size=a.length??Array.from(a.body).length,pages=Math.ceil(size/4000);
    const bar=node(row,'div','','iw-pages'),body=node(row,'p',a.body+(Array.from(a.body).length<size?'…':''));
    body.tabIndex=-1;
    async function read(index:number){
      if(seq!==generation||!row.isConnected)throw Error();
      const res=await call('automation','',0,{operation:'notice_page',id:a.id,page:index});
      if(seq!==generation||!row.isConnected||res.id!==a.id||res.page!==index||res.length!==size||typeof res.message!=='string')throw Error();
      return res.message;
    }
    function error(){
      if(seq===generation&&row.isConnected)status().textContent=tr('无法读取，请刷新核对。','Unavailable. Refresh and check.');
    }
    async function show(index:number){
      try{
        body.textContent=await read(index);
        reading.set(a.id,index);controls(index);body.focus();
      }catch{error()}
    }
    function controls(index=-1){
      bar.replaceChildren();
      node(bar,'small',size+tr(' 字',' characters')+(index<0?'':tr('，第 ',', page ')+(index+1)+tr(' 页，共 ',' of ')+pages+tr(' 页','')));
      if(index===-1&&size>Array.from(a.body).length)
        button(bar,tr('查看全文','Full text'),()=>show(reading.get(a.id)||0),'','notice-full');
      if(index>0)button(bar,tr('上一页','Previous'),()=>show(index-1),'','notice-prev');
      if(index>=0&&index+1<pages)button(bar,tr('下一页','Next'),()=>show(index+1),'','notice-next');
      button(bar,tr('复制全文','Copy all'),async()=>{
        try{
          let text='';
          for(let i=0;i<pages;i++)text+=await read(i);
          await navigator.clipboard.writeText(text);
          if(seq===generation)status().textContent=tr('已复制','Copied');
        }catch{error()}
      },'','notice-copy');
    }
    controls();
  }
}
