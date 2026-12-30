import { panelIcon } from './panel-views';
import { syncSelects } from './picker';

type Grant = {scope:string;project:string;full:boolean;children:boolean;revision:string};
type Grants = Record<string,Grant>;

export async function showAccess(en:boolean, request:(data:object)=>Promise<Grants>) {
  const dialog=document.getElementById('session-access') as HTMLDialogElement;
  if(dialog.open) return;
  const title=dialog.querySelector('h2')!;
  const body=dialog.querySelector('form[data-grant]') as HTMLFormElement;
  const status=dialog.querySelector('[role=status]')!;
  title.textContent=en?'Session access':'会话查询权限';
  body.hidden=true;
  status.textContent=en?'Loading…':'正在读取…';
  dialog.showModal();
  const failure=(e:unknown,saving=false)=>{
    switch(e instanceof Error ? e.message : ''){
      case 'invalid_project': return en?'Enter the full path to an existing project folder.':'请输入已存在的项目文件夹的绝对路径。';
      case 'settings_changed': return en?'Permissions changed elsewhere. Reopen this dialog before saving.':'权限已在别处更改。请重新打开此窗口，核对后再保存。';
      case 'unsafe_store': return en?'Check the session permissions database for symbolic or hard links.':'请检查 Monitor 权限数据库的路径是否包含链接。';
      default: return saving ? (en?'Could not confirm the change. Reopen permissions to check.':'未能确认更改。请重新打开权限设置核对。')
        : (en?'Could not load permissions. Reopen this dialog to try again.':'无法读取权限。请重新打开此窗口重试。');
    }
  };
  let grants:Grants;
  try { grants=await request({}); }
  catch(e) { status.textContent=failure(e);return; }
  if(!dialog.open) return;
  body.innerHTML=`
    <div class="pv-access-fields">
    <div class="pv-field">${en?'Allow queries from':'允许谁查询'}
      <select data-segmented aria-label="${en?'Allow queries from':'允许谁查询'}" id="access-target" name="target">
        <option value="host">${en?'Antigravity chats':'反重力主聊天'}</option>
        <option value="worker">${en?'Dispatched tasks':'派出的任务'}</option>
      </select>
      <small class="pv-worker-hint" hidden>${en?'Applies to dispatched Codex and DSH tasks.':'适用于派出的 Codex 和 DSH 任务。'}</small>
    </div>
    <div class="pv-field">${en?'Visible sessions':'可读取的会话'}
      <select data-segmented aria-label="${en?'Visible sessions':'可读取的会话'}" id="access-scope" name="scope">
        <option value="off">${en?'Off':'关闭查询'}</option>
        <option value="chat">${en?'Current chat and its tasks':'当前聊天及其派单'}</option>
        <option value="project">${en?'One project directory':'指定项目目录'}</option>
        <option value="all">${en?'All local sessions':'全部本地会话'}</option>
      </select>
    </div>
    <label data-project>${en?'Absolute project path':'项目绝对路径'}
      <input name="project" type="text" maxlength="1024" autocomplete="off" spellcheck="false">
    </label>
    <div class="pv-grants"><label><input type="checkbox" role="switch" name="full">${en?'Allow full tool inputs and outputs':'允许读取完整工具参数和输出'}</label>
    <label><input type="checkbox" role="switch" name="children">${en?'Allow subagent logs':'允许读取子代理日志'}</label>
    </div>
    <small class="pv-note">${panelIcon('info')}${en?'Logs may contain private code and personal data.':'日志可能含有私有代码和个人信息。'}</small>
    </div>
    <div class="access-actions">
      <button type="button" data-revoke></button>
      <button type="submit">${en?'Save':'保存'}</button>
    </div>`;
  const target=body.elements.namedItem('target') as HTMLSelectElement;
  const scope=body.elements.namedItem('scope') as HTMLSelectElement;
  const project=body.elements.namedItem('project') as HTMLInputElement;
  const full=body.elements.namedItem('full') as HTMLInputElement;
  const children=body.elements.namedItem('children') as HTMLInputElement;
  const revoke=body.querySelector('button[data-revoke]') as HTMLButtonElement;
  const toggle=()=>{
    status.textContent='';
    body.querySelector<HTMLElement>('.pv-worker-hint')!.hidden=target.value!=='worker';
    project.parentElement!.hidden=scope.value!=='project';
    project.required=scope.value==='project';
    full.disabled=children.disabled=scope.value==='off';
    revoke.textContent=target.value==='worker' ? (en?'Revoke task access':'撤销派单任务权限') : (en?'Revoke chat access':'撤销主聊天权限');
    revoke.disabled=grants[target.value].scope==='off';
    syncSelects(body);
  };
  const load=()=>{
    body.querySelector('.pv-access-fields')!.scrollTop=0;
    const value=grants[target.value];
    scope.value=value.scope;
    project.value=value.project;
    full.checked=value.full;
    children.checked=value.children;
    toggle();
  };
  const save=async (off:boolean)=>{
    const controls=Array.from(body.querySelectorAll('button,input,select'));
    controls.forEach(el=>(el as HTMLInputElement).disabled=true);
    body.inert=true;
    status.textContent=en?'Saving…':'正在保存…';
    try{
      const next=await request({target:target.value,revision:grants[target.value].revision,
        scope:off?'off':scope.value,project:project.value.trim(),full:full.checked,children:children.checked});
      if(!target.isConnected)return;
      grants=next;
      load();
      const worker=target.value==='worker';
      status.textContent=scope.value==='off'
        ? worker ? (en?'Task access revoked. Chat permissions are unchanged.':'已撤销派单任务的查询权限，主聊天权限不变。')
                 : (en?'Chat access revoked. Task permissions are unchanged.':'已撤销主聊天的查询权限，派单任务权限不变。')
        : worker ? (en?'Saved task permissions.':'已保存派单任务权限。') : (en?'Saved chat permissions.':'已保存主聊天权限。');
    } catch(e) {
      if(target.isConnected)status.textContent=failure(e,true);
    } finally {
      body.inert=false;
      controls.forEach(el=>(el as HTMLInputElement).disabled=false);
      full.disabled=children.disabled=scope.value==='off';
      revoke.disabled=grants[target.value].scope==='off';
      syncSelects(body);
    }
  };
  body.oninput=()=>{status.textContent=''};
  target.onchange=load;
  scope.onchange=toggle;
  body.onsubmit=e=>{e.preventDefault();void save(false)};
  revoke.onclick=()=>void save(true);
  load();
  body.hidden=false;
}
