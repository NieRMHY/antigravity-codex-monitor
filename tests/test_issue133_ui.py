"""Use the bundled HTML in the host simulator, including both sides of 780px."""

import unittest
from test_issue128_ui import PREFIX, END, PANEL, chromium, exercise_panel

ACTIONS = r"""
async function exercise(lang,width) {
  const label=lang+' '+width;
  const inspect=()=>q('#session-access');
  const field=name=>q('#session-access [name="'+name+'"]');
  q('#more-btn').click();
  const entry=q('#access-entry');
  check(entry.offsetWidth>0&&entry.textContent.includes(lang==='en'?'Session access':'查询权限'),'entry '+label);
  entry.click();
  const group=key=>q('#access-'+key+'-segments');
  const radio=(key,value)=>group(key).querySelector('[data-value="'+value+'"]');
  await until(()=>inspect().open&&group('target')?.offsetHeight,'load '+label);
  await wait(230);
  const win=doc().defaultView;
  const visible=el=>{
    el.scrollIntoView({block:'nearest'});
    const r=el.getBoundingClientRect();
    return r.width>0&&r.height>0&&r.left>=0&&r.right<=width+1&&
      el.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2));
  };
  for(const key of ['target','scope']){
    check(field(key).hidden&&parseFloat(win.getComputedStyle(group(key)).borderRadius)===0,'sharp endfield field '+key+label);
    for(const b of group(key).querySelectorAll('[role=radio]'))
      check(visible(b)&&parseFloat(win.getComputedStyle(b).borderRadius)===0&&b.scrollWidth<=b.clientWidth+1,'visible options '+key+label);
  }
  check(inspect().scrollWidth<=inspect().clientWidth+1,'overflow '+label);
  const set=(key,value)=>{
    const btn=radio(key,value);
    check(visible(btn),'clickable '+value+label);
    btn.click();
    check(btn.ariaChecked==='true'&&field(key).value===value&&group(key).querySelectorAll('[aria-checked=true]').length===1,'chosen '+key+label);
  };
  const revoke=()=>q('#session-access [data-revoke]');
  check(revoke().textContent===(lang==='en'?'Revoke chat access':'撤销主聊天权限'),'host label '+label);
  check(field('scope').value==='chat','default '+label);
  const key=(node,k)=>node.dispatchEvent(new win.KeyboardEvent('keydown',{key:k,bubbles:true,cancelable:true}));
  key(radio('scope','chat'),'End');
  check(doc().activeElement===radio('scope','all')&&field('scope').value==='all','keyboard move '+label);
  set('target','worker');
  set('scope','project');
  check(field('project').offsetHeight>0,'directory '+label);
  field('project').value='relative';
  q('#session-access [type=submit]').click();
  await until(()=>/full path|绝对路径/.test(q('#session-access [role=status]').textContent),'invalid path '+label);
  check(field('project').value==='relative','retain project for correction '+label);
  set('scope','all');
  field('full').click();
  field('children').click();
  const status=()=>q('#session-access [role=status]').textContent;
  q('#session-access [type=submit]').click();
  await until(()=>/Saved|已保存/.test(status()),'save '+label);
  check(field('full').checked&&field('children').checked,'detail '+label);
  set('target','host');
  check(!field('full').checked&&field('scope').value==='chat'&&radio('scope','chat').ariaChecked==='true','separate '+label);
  set('target','worker');
  check(field('scope').value==='all'&&radio('scope','all').ariaChecked==='true','worker '+label);
  check(revoke().textContent===(lang==='en'?'Revoke task access':'撤销派单任务权限')&&visible(revoke()),'worker label '+label);
  revoke().click();
  await until(()=>field('scope').value==='off'&&!field('full').checked,'revoke '+label);
  check(/Task access revoked|已撤销派单任务/.test(status())&&grants.host.scope==='chat','separate revoke '+label);
  check(radio('scope','off').ariaChecked==='true'&&!radio('scope','off').disabled&&field('children').disabled,'revoke UI '+label);
  q('#session-access .choice-later').click();
  await until(()=>!inspect().open,'close '+label);
}
"""


@unittest.skipUnless(chromium(), "requires Chromium")
class SessionUI(unittest.TestCase):
    def test_embedded_settings(self):
        page = (
            PREFIX.replace(
                "  if(name==='get_monitor_text'){",
                r"""
  if(name==='control_session_access'){
    const d=args.data;
    if(d.scope==='project'&&d.project==='relative')return reply(data.id,{code:'invalid_project'});
    if(d.target)grants[d.target]={...d,full:d.scope!=='off'&&d.full,children:d.scope!=='off'&&d.children};
    return reply(data.id,grants);
  }
  if(name==='get_monitor_text'){""",
            )
            + ACTIONS
            + r"""
let grants;
async function run(){
  for(const lang of ['zh-CN','en'])for(const width of [320,360,780,781,1080]){
    count=2;
    grants={host:{scope:'chat',project:''},worker:{scope:'chat',project:''}};
    await start(width,lang);
    await exercise(lang,width);
  }
}
"""
            + END
        )
        self.assertEqual(exercise_panel(PANEL, page), "passed")
