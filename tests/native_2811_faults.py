"""Fault injection in disposable candidate copies, never in a user installation."""
from pathlib import Path
from tempfile import TemporaryDirectory
import native_schedulers as n
from native_2811 import wait
import json,shutil,time,sys,uuid
def scenario(ready,queues,requests,cwd):
    other='sdk' if role=='desktop' else 'desktop'
    first,host=ready(role)
    owner='chat-a'
    state=lambda:n.auto.panel(owner)['sessions'][0]
    at=int(time.time())+(28 if phase=='copy' else 13)
    count=1 if phase=='copy' else 2
    target={'copy':'this_session','reserve':'new','created':'new_once'}[phase]
    args=dict(title='fault injection',prompt='test',target=target,rrule=time.strftime('DTSTART:%Y%m%dT%H%M%SZ',time.gmtime(at))+f'\nRRULE:FREQ=MINUTELY;COUNT={count}')
    req=dict(action='run',request=uuid.uuid4().hex,session='',monitorResume=False,agent='standard',effort='low',cwd=str(cwd),sandbox='read-only',permission='read-only',prompt='local fixture',noSubagents=True)
    chosen=n.auto.prepare(dict(conversation=owner,id=uuid.uuid4().hex),req,host if role=='desktop' else None)
    queues[role].append(n.call('schedule_create',args,'standard'))
    rows=list(n.native.desktop_rows(dict(req,host=chosen),timeout=30))
    assert rows[-1]['ok']
    ident=state()['plans'][0]['id']
    root=n.auto.root()
    if phase=='copy':
        proc,dst=ready(other)
        n.stop(first)
        assert proc.wait(timeout=25)==75
        with n.auto.ledger() as db:
            assert db.execute("select phase from handoffs").fetchone()[0]=='copying'
        ready(other,dst['instance'])
        wait(lambda:state()['host']==other,22)
        ready(role,host['instance'])
        wait(lambda:state()['plans'][0]['execution']=='completed',44)
        with n.auto.ledger() as db:
            assert [tuple(x) for x in db.execute('SELECT plan,slot,state FROM runs')]==[(ident,at*1000,'completed')]
        assert sum(map(len,requests.values()))==3
        print('PASS unregistered replica resumed, one occurrence across both hosts')
        return
    assert first.wait(timeout=30)==75
    path=(root/'sdk-schedules' if role=='sdk' else root.parent/'storages')/'schedule.json'
    def raw():
        return json.loads(path.read_bytes())['tables']['tasks'][ident]
    def history():
        return [x['targetSessionId'] for x in raw()['deliveryHistory']['records']]
    reserved=raw()['target']['sessionId'] if phase=='created' else raw()['pendingDelivery']['targetSessionId']
    assert (root/('stop-'+phase)).read_text()==reserved
    assert not history()
    print('stopped at',phase,reserved[-6:])
    ready(role,host['instance'])
    wait(lambda:len(history())==1,35)
    assert history()[0]==reserved
    print('PASS first delivery reused reservation')
    wait(lambda:len(history())==2,80)
    wait(lambda:len(requests[role])==4,15)
    assert len(set(history()))==(1 if phase=='created' else 2)
    assert len(n.auto.panel(owner)['sessions'])==1 and not n.auto.panel(owner)['notices']
    wait(lambda:state()['plans'][0]['status']=='ended',10)
    print('PASS',phase,role,'two deliveries',len(set(history())),'target sessions, no additional binding')
if __name__=='__main__':
    phase,role=sys.argv[2:4]
    if phase not in ('copy','created','reserve') or role not in ('desktop','sdk'):
        raise SystemExit("Usage: native_2811_faults.py DSH_CLI copy|created|reserve desktop|sdk")
    with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        candidate=Path(tmp).resolve()/'plugin'
        shutil.copytree(n.PLUGIN/'scripts',candidate/'scripts')
        shutil.copyfile(n.PLUGIN/'dsh-resident.yml',candidate/'dsh-resident.yml')
        n.PLUGIN=candidate
        path=candidate/'scripts'/('dsh-schedules.mjs' if phase=='copy' else 'dsh-automation.mjs')
        code=path.read_text('utf8')
        marker="const f=join(home,'stop-"+phase+"'); if(!existsSync(f)){writeFileSync(f,"+("'copied'" if phase=='copy' else "sessionId")+");process.exit(75)}"
        if phase!='copy' and role=='sdk':
            path=candidate/'scripts/dsh-resident.mjs'
            code=path.read_text('utf8')
            point='return {sessionId};' if phase=='created' else 'const agent=await activate(ctx,{reserved:'
            assert point in code
            code="import {existsSync} from 'node:fs';\n"+code.replace(point,marker+'\n'+point)
        elif phase=='copy':
            point='const original=items.length?offline(s.host):{};'
            assert point in code
            code=code.replace(point,marker+'\n'+point)
        else:
            point="  const file=join(home,'automation.sqlite'), schedule=ctx.get('schedule');"
            assert point in code
            patch="""
  const ctrl=ctx.get('sessionController');
  if(ctrl){
    const original=ctrl.create.bind(ctrl);
    ctrl.create=async function(req,...args){
      const {sessionId}=req;
      if(!sessionId)return original(req,...args);
      BEFORE
      const result=await original(req,...args);
      AFTER
      return result;
    };
  }
"""
            code=code.replace(point,point+patch.replace('BEFORE',marker if phase=='reserve' else '').replace('AFTER',marker if phase=='created' else ''))
        path.write_text("import {writeFileSync} from 'node:fs';\n"+code,encoding='utf8')
        n.main(scenario)
