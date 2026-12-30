import { language } from './language';
import { syncSelects } from './picker';

type Branch = {sid:string; attempt:string; root:string; parent:string; name:string; task:string; state:string;
  activity:number; mode:string; token?:string; delivery?:string[]};
type Receipt = {id:string; sid:string; attempt:string; state:string; mode:string; reason?:string};
type Row = {mid:string;stamp:number;seq?:number};
type Message = Row & {role:string;body:string};
type Activity = Row & {state:string;duration_ms?:number} & (
  {role:'turn';number:number}|{role:'tool';name:string;detail?:string;exit_code?:number});
type Entry = Message | Activity;
type Page = {dispatch:string;children:Branch[];messages:Message[];events?:Activity[];before?:number;receipts?:Receipt[];selected?:string};
type Request = (owner:string,dispatch:string,action:string,data:Record<string,unknown>)=>Promise<any>;
type Draft = {text:string;mode:string;request?:string;error?:string;busy?:boolean;uncertain?:boolean;top?:number};
const mounted = new WeakSet<HTMLElement>();
const drafts = new Map<string,Draft>();
const heights = new Map<string,number>();
const targets = new Map<string,{attempt:string;sid:string}>();
const expanded = new Set<string>();
const text = (zh:string,en:string) => language==='en'?en:zh;
const labels:Record<string,[string,string]> = {
  running:['运行中','Running'],idle:['空闲','Idle'],completed:['已完成','Completed'],failed:['失败','Failed'],
  interrupted:['已中断','Interrupted'],unavailable:['不可用','Unavailable'],external:['外部','External'],
  unknown:['结果未知，请核对原生记录','Unknown. Check the native session.'],task:['委派任务','Task'],
  assistant:['子代理','Subagent'],agent:['来自代理','From agent'],user:['用户输入','User input'],
  steer:['当前回合','Current turn'],followup:['下一回合','Next turn'],pending:['等待投递','Pending'],
  claimed:['等待确认','Awaiting receipt'],accepted:['收件箱已接收','Inbox accepted'],
  expired:['目标已退出或授权失效','Offline or expired'],closed:['连接已关闭','Connection closed'],
  'subagent/unauthorized':['无权限','Not authorized'],'subagent/delivery-unavailable':['当前无可用容量','At capacity'],
  'subagent/not-resumable':['无法续接','Not resumable'],turn:['该回合不可用','Turn unavailable']
};
function label(key:string) {return labels[key]?text(...labels[key]):key;}
function elapsed(ms:number) {
  if(ms<1000)return ms+text(' 毫秒',' ms');
  if(ms<60000)return (Math.floor(ms/100)/10)+text(' 秒',' s');
  return Math.floor(ms/60000)+text(' 分 ',' min ')+Math.floor(ms/1000)%60+text(' 秒',' s');
}

function mergeHistory(entries:Entry[], page:Page, older:boolean):Entry[] {
  const incoming:Entry[]=[...page.messages,...(page.events||[])];
  const combined=older?[...incoming,...entries]:[...entries,...incoming];
  const rows=new Map(combined.map(row=>[row.mid,row]));
  // A result replaces its start row. A turn header can also span two pages.
  for(const row of incoming)rows.set(row.mid,row);
  return [...rows.values()].sort((a,b)=>(a.seq??0)-(b.seq??0));
}

async function catchUpHistory(entries:Entry[], page:Page, read:(before:number)=>Promise<Page|undefined>) {
  const last=entries[entries.length-1]?.seq;
  let before=page.before;
  if(last==null||before==null||before<=last)return page;
  // Row IDs are shared by all children. Only the pagination cursor, not a
  // repeated turn header or the distance between IDs, proves page overlap.
  const messages=[...page.messages], events=[...(page.events||[])];
  while(before!=null&&before>last){
    const part=await read(before);
    if(!part)return;
    if(part.before!=null&&part.before>=before)throw Error(text('历史记录未更新，请重试','History did not advance. Retry.'));
    messages.push(...part.messages);
    events.push(...(part.events||[]));
    before=part.before;
  }
  return {...page,messages,events};
}

function renderHistory(entries:Entry[], esc:(value:unknown)=>string, compactCommand:(raw:string)=>string, now:number) {
  let grouped=false;
  const html=entries.map(row=>{
    const time=row.stamp?new Date(row.stamp).toLocaleTimeString(language):'';
    if('body' in row)return `<div><small>${esc(label(row.role))}${time?' · '+time:''}</small><p>${esc(row.body)}</p></div>`;
    const live=row.state==='running'&&row.stamp>0;
    const duration=live?Math.max(0,now-row.stamp):row.duration_ms;
    const timer=duration==null?'':`<span class="branch-elapsed"${live?` data-start="${esc(row.stamp)}"`:''}>${elapsed(duration)}</span>`;
    const status=`<span class="branch-status" data-state="${esc(row.state)}">${esc(label(row.state))}</span>`;
    if(row.role==='turn'){
      const title=text(`第 ${row.number} 回合`,`Turn ${row.number}`);
      const prefix=grouped?'</section>':'';
      grouped=true;
      return `${prefix}<section class="branch-group"><div class="branch-turn">
        <strong>${esc(title)}</strong>${time?`<time>${time}</time>`:''}${status}${timer}</div>`;
    }
    const code=row.exit_code==null?'':`<span>${text('退出码','Exit code')} ${esc(row.exit_code)}</span>`;
    const detail=row.name==='shell'&&row.detail?compactCommand(row.detail):row.detail;
    // A long command can scroll under the sticky turn heading. Keep its result at the visible end.
    return `<div class="branch-tool">${detail?`<code>${esc(detail)}</code>`:''}
      <div><strong>${esc(row.name)}</strong>${status}${code}${timer}</div></div>`;
  }).join('');
  return html+(grouped?'</section>':'');
}

function keyOf(b:{sid:string;attempt:string}) {return JSON.stringify([b.attempt,b.sid]);}
function reconcileReceipt(draft:Draft, child:Branch, receipt?:Receipt) {
  if(!receipt||!draft.request||receipt.id!==draft.request||keyOf(receipt)!==keyOf(child)||receipt.mode!==draft.mode)return false;
  draft.busy=receipt.state==='pending'||receipt.state==='claimed';
  draft.uncertain=!draft.busy&&!['accepted','failed'].includes(receipt.state);
  draft.error=draft.uncertain?label('unknown'):'';
  if(receipt.state==='accepted')draft.text='';
  if(!draft.busy&&!draft.uncertain)draft.request=undefined;
  return true;
}

function remember(key:string, value?:string) {
  // Persist only the selected identity, never private message text or prompt grants.
  try {
    if(value!==undefined) sessionStorage.setItem(key,value);
    return sessionStorage.getItem(key);
  } catch {return null;}
}

export function bindChildren(feed:HTMLElement, esc:(value:unknown)=>string, compactCommand:(raw:string)=>string, request:Request) {
  feed.querySelectorAll<HTMLElement>('section[data-children]').forEach(section=>{
    if (mounted.has(section)) return;
    mounted.add(section);
    const dispatch = section.dataset.children!, owner = section.dataset.owner!;
    const scope = 'branches:'+JSON.stringify([owner,dispatch,section.dataset.attempt || '']);
    let selected = targets.get(scope);
    if (!selected) {
      try {
        const prior = JSON.parse(remember(scope)||'null');
        if(typeof prior?.sid==='string'&&typeof prior.attempt==='string') selected=prior;
      } catch {}
    }
    const tabs = [text('派单会话','Dispatch'),text('子代理','Subagents')];
    section.innerHTML = `<nav class="branch-tabs"><button type="button" aria-pressed="true">${tabs[0]}</button>
      <button type="button" aria-pressed="false" ${dispatch ? '' : 'disabled'}>${tabs[1]}</button></nav>
      <div class="branch-pane" hidden>
        <div class="branch-list"></div>
        <div class="branch-split" tabindex="0" role="separator" aria-orientation="horizontal"
             aria-label="${text('调整列表高度','Resize subagent list')}" aria-valuemin="74" aria-valuemax="360"></div>
        <div class="branch-target"></div>
        <div class="branch-history" tabindex="0"></div>
        <div class="branch-compose"></div>
        <div class="branch-receipt" role="status"></div>
        <div class="branch-error" role="alert"></div>
      </div>`;
    const get = (cls:string) => section.querySelector<HTMLElement>('.branch-'+cls)!;
    const [main, children] = section.querySelectorAll<HTMLButtonElement>('nav button');
    if (!dispatch) return;
    main.onkeydown = children.onkeydown = event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      const button = event.key === 'ArrowLeft' ? main : children;
      button.focus();
      button.click();
    };
    const pane=get('pane'), list=get('list'), history=get('history'), compose=get('compose'), split=get('split');
    let generation=0, timer:number|undefined, previous='', target:Branch|undefined, entries:Entry[] = [];
    let cursor:number|undefined;
    let watchOffset=0;
    const alive=()=>section.isConnected&&!pane.hidden;
    const size=(px:number)=>{
      const height=Math.round(Math.min(360,Math.max(74,px)));
      heights.set(scope,height);list.style.height=height+'px';split.setAttribute('aria-valuenow',String(height));
    };
    size(heights.get(scope)||120);
    split.onpointerdown=event=>{
      const start=event.clientY, initial=list.offsetHeight;
      split.setPointerCapture(event.pointerId);
      split.onpointermove=e=>size(initial+e.clientY-start);
    };
    split.onlostpointercapture=()=>{split.onpointermove=null;};
    split.onkeydown=e=>{
      if(['ArrowDown','ArrowUp'].includes(e.key)){
        e.preventDefault();size(list.offsetHeight+(e.key==='ArrowDown'?18:-18));
      }
    };
    const draftFor=(child:Branch)=>{
      const id=scope+keyOf(child);
      if(!drafts.has(id))drafts.set(id,{text:'',mode:'steer'});
      return drafts.get(id)!;
    };
    function editor(child:Branch) {
      const draft=draftFor(child);
      const modes=child.delivery||[];
      const writable=child.state==='running'&&!!child.token&&!!modes.length;
      const key=JSON.stringify([keyOf(child),child.token,child.state,child.mode,modes,!writable&&!!draft.text]);
      if (compose.dataset.key!==key) {
        compose.dataset.key=key;
        if(!writable) {
          compose.textContent=child.state==='completed' ? text('已完成 · 记录只读','Completed · Read-only history') :
            ['failed','interrupted','unavailable','closed'].includes(child.state) ?
              label(child.state)+text(' · 记录只读',' · Read-only history') :
            child.mode==='exec' ? text('Codex exec 仅支持查看','Codex exec is read-only') :
              label(child.state)+text(' · 目标当前不接受输入',' · Input unavailable');
          if(draft.text){
            const copy=document.createElement('textarea');
            copy.readOnly=true;copy.value=draft.text;copy.setAttribute('aria-label',text('保留的草稿','Retained draft'));
            compose.append(copy);
          }
          return;
        }
        if(!draft.request&&!modes.includes(draft.mode))draft.mode=modes[0];
        compose.innerHTML=`<textarea rows="2" maxlength="4000" placeholder="${text('给子代理的消息','Message to subagent')}" aria-label="${text('给子代理的消息','Message to subagent')}"></textarea>
          <div><select aria-label="${text('投递方式','Delivery')}">${modes.map(mode=>
            `<option value="${esc(mode)}">${esc(label(mode))}</option>`).join('')}</select>
          <button type="button" class="branch-send">${text('发送给子代理','Send to subagent')}</button></div>`;
        const input=compose.querySelector('textarea')!, select=compose.querySelector('select')!, button=compose.querySelector<HTMLButtonElement>('.branch-send')!;
        input.value=draft.text;select.value=draft.mode;
        input.oninput=()=>{draft.text=input.value;draft.request=undefined;draft.uncertain=false;draft.error='';button.disabled=!draft.text.trim();};
        select.onchange=()=>{draft.mode=select.value;draft.request=undefined;};
        button.onclick=async()=>{
          if(!alive()||!button.isConnected||draft.busy||draft.uncertain||!draft.text.trim()||child.token!==target?.token||
              keyOf(child)!==keyOf(target)||!modes.includes(draft.mode))return;
          draft.busy=true;draft.error='';
          draft.request ||= crypto.randomUUID();
          const args={sid:child.sid,attempt:child.attempt,token:child.token,request:draft.request,
            mode:draft.mode,message:draft.text};
          editor(child);
          try {
            const result=await request(owner,dispatch,'send',args);
            const r:Receipt=result?.receipt;
            if(result?.error)throw Error(result.error);
            if(draft.request===args.request&&!reconcileReceipt(draft,child,r))throw Error(label('unknown'));
          } catch (e) {
            if(draft.request===args.request){draft.busy=false;draft.error=String(e);}
          }
          finally {
            if(alive()&&target&&keyOf(target)===keyOf(child)) {
              editor(target);void refresh();
            }
          }
        };
      }
      if(!writable)return;
      const input=compose.querySelector('textarea');
      if(!input)return;
      if(input.value!==draft.text)input.value=draft.text;
      input.readOnly=!!draft.busy;
      compose.querySelector<HTMLButtonElement>('.branch-send')!.disabled=!!draft.busy||!!draft.uncertain||!draft.text.trim()||!modes.includes(draft.mode);
      compose.querySelector('select')!.disabled=!!draft.busy||!!draft.uncertain;
      syncSelects(compose);
    }
    function choose(b:Branch) {
      if(selected&&keyOf(selected)===keyOf(b))return;
      // Clearing an overflowing list may emit a scroll before the new RPC
      // returns. Detach the old handler before the browser resets scrollTop.
      if(target&&history.clientHeight)draftFor(target).top=history.scrollTop;
      history.onscroll=null;
      selected={sid:b.sid,attempt:b.attempt};
      targets.set(scope,selected);remember(scope,JSON.stringify(selected));
      target=undefined;entries=[];cursor=undefined;watchOffset=0;
      history.replaceChildren();compose.replaceChildren();delete compose.dataset.key;
      get('target').textContent=b.name;get('receipt').textContent='';get('error').textContent='';
      void refresh();
    }
    function showList(branches:Branch[]) {
      const signature=JSON.stringify(branches);
      if(signature===previous)return;
      previous=signature;
      const focused=list.contains(document.activeElement);
      const position=list.scrollTop;
      list.innerHTML=branches.map((b,i)=>`<button type="button" data-child="${i}" title="${esc(b.sid)}"
        aria-pressed="${!!selected&&keyOf(b)===keyOf(selected)}"><strong>${b.parent!==b.root?'↳ ':''}${esc(b.name)}</strong>
        <span>${esc(label(b.state))}</span><small>${esc(b.task||b.sid)}</small></button>`).join('');
      const controls=list.querySelectorAll('button');
      controls.forEach((button,i)=>{
        button.onclick=()=>{previous='';choose(branches[i]);};
        button.onkeydown=event=>{
          if(!['ArrowUp','ArrowDown'].includes(event.key))return;
          event.preventDefault();
          const next=controls[i+(event.key==='ArrowUp'?-1:1)];
          if(next){next.focus();next.click();}
        };
      });
      list.scrollTop=position;
      if(focused)list.querySelector<HTMLButtonElement>('[aria-pressed=true]')?.focus();
    }
    async function refresh(older=false) {
      if(!alive())return;
      const id=++generation;
      window.clearTimeout(timer);
      const outstanding=selected&&drafts.get(scope+keyOf(selected))?.request;
      const running=older?[]:entries.flatMap(row=>'state' in row&&row.state==='running'&&row.seq?[row.seq]:[]);
      if(watchOffset>=running.length)watchOffset=0;
      const watch=running.slice(watchOffset,watchOffset+128);
      const args={...selected,...(older&&cursor?{before:cursor}:{}),...(watch.length?{watch}:{}),
        ...(outstanding?{receipt_id:outstanding}:{})};
      try {
        const response=await request(owner,dispatch,'read',args);
        if(!alive()||id!==generation)return;
        if(response?.error)throw Error(response.error);
        const page:Page=response;
        if(page.dispatch!==dispatch||!page.children?.length)throw Error(text('暂无子代理记录','No subagent history'));
        const current=page.children.find(b=>selected&&keyOf(b)===keyOf(selected));
        if(!current){
          if(!selected){choose(page.children[0]);return;}
          selected=undefined;targets.delete(scope);remember(scope,'null');previous='';
          showList(page.children);
          throw Error(text('原目标已失效，请重新选择','Target expired. Select a subagent.'));
        }
        if(page.selected!==current.sid)throw Error(label('unknown'));
        const historyPage=older?page:await catchUpHistory(entries,page,async before=>{
          const part=await request(owner,dispatch,'read',{...args,before});
          if(!alive()||id!==generation)return;
          if(part?.error)throw Error(part.error);
          if(part?.dispatch!==dispatch||part.selected!==current.sid||
              !part.children?.some((b:Branch)=>keyOf(b)===keyOf(current)))throw Error(label('unknown'));
          return part;
        });
        if(!historyPage||!alive()||id!==generation)return;
        target=current;
        const draft=draftFor(current);
        watchOffset+=watch.length;
        if(outstanding)reconcileReceipt(draft,current,page.receipts?.find(r=>r.id===outstanding));
        showList(page.children);
        const title=get('target');
        title.textContent=`${current.name} · ${current.sid} · ${text('最近活动','Last active')} ${new Date(current.activity).toLocaleString(language)}`;
        if(!entries.length||older)cursor=page.before;
        const merged=mergeHistory(entries,historyPage,older);
        if(older||!entries.length||merged.length!==entries.length||
            merged.some((row,i)=>!('body' in row)&&row!==entries[i]&&JSON.stringify(row)!==JSON.stringify(entries[i]))) {
          const top=history.scrollTop, height=history.scrollHeight;
          const atEnd=height-history.clientHeight-top<18;
          const first=!entries.length;
          entries=merged;
          history.innerHTML=(cursor?`<button type="button" data-older>${text('查看更早消息','Earlier messages')}</button>`:'')+
            renderHistory(entries,esc,compactCommand,Date.now());
          const earlier=history.querySelector<HTMLButtonElement>('[data-older]');
          if(earlier)earlier.onclick=()=>{earlier.disabled=true;void refresh(true);};
          history.scrollTop=older?top+history.scrollHeight-height:first?draft.top??history.scrollHeight:atEnd?history.scrollHeight:top;
          history.onscroll=()=>{if(alive()&&history.clientHeight)draft.top=history.scrollTop;};
        } else {
          history.querySelectorAll<HTMLElement>('.branch-elapsed[data-start]').forEach(timer=>{
            timer.textContent=elapsed(Math.max(0,Date.now()-Number(timer.dataset.start)));
          });
        }
        editor(current);
        const receipt=get('receipt');
        receipt.textContent=(page.receipts||[]).slice(0,3).map(r=>
          [label(r.mode),label(r.state),r.reason&&label(r.reason)].filter(Boolean).join(' · ')).join('\n');
        get('error').textContent=draft.error||'';
      } catch(e) {
        if(!alive()||id!==generation)return;
        get('error').textContent=String(e);
        const earlier=history.querySelector('button');
        if(earlier)earlier.disabled=false;
        target=undefined;
        compose.replaceChildren();delete compose.dataset.key;
      } finally {
        if(alive()&&id===generation)timer=window.setTimeout(()=>void refresh(),1600);
      }
    }
    function show(open:boolean) {
      pane.hidden=!open;
      children.setAttribute('aria-pressed',String(open));main.setAttribute('aria-pressed',String(!open));
      if(open){expanded.add(scope);void refresh();}
      else{expanded.delete(scope);generation++;window.clearTimeout(timer);}
    }
    main.onclick=()=>show(false);
    children.onclick=()=>show(true);
    const retired = new MutationObserver(() => {
      if (section.isConnected) return;
      generation++;
      window.clearTimeout(timer);
      retired.disconnect();
    });
    retired.observe(feed,{childList:true});
    if(expanded.has(scope))show(true);
  });
}
