"""Install, upgrade, validate and roll back only in an isolated synthetic profile."""
import json,os,site,sqlite3,subprocess,sys,tempfile,zipfile
from pathlib import Path
repo=Path(__file__).resolve().parents[1]
z=Path(sys.argv[1]).resolve()
candidate=json.loads((repo/'plugin/plugin.json').read_bytes())['version']
assert z.stem.endswith('-v'+candidate)
base='2.8.10'
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    temp=Path(folder).resolve()
    env={**os.environ,'HOME':folder,'USERPROFILE':folder,'CODEX_HOME':str(temp/'codex'),'DSH_HOME':str(temp/'dsh'),
         'APPDATA':str(temp/'AppData/Roaming'),'LOCALAPPDATA':str(temp/'AppData/Local'),'PYTHONDONTWRITEBYTECODE':'1',
         'ANTIGRAVITY_EXECUTABLE_DATA_DIR':str(temp/'app'),'PYTHONUSERBASE':site.getuserbase(),'PYTHONPATH':'','PYTHONUTF8':'1','GIT_CONFIG_COUNT':'0'}
    for k in ['CODEX_HOME','DSH_HOME','APPDATA','LOCALAPPDATA']:
        Path(env[k]).mkdir(parents=True)
    with zipfile.ZipFile(z) as bundle:
        assert not bundle.testzip()
        bundle.extractall(temp)
    old=temp/'old.zip'
    subprocess.run(['git','archive','--format=zip','--prefix=old/','-o',str(old),'482e8501170dad8d6c92dc09f216daa776d4e8fe'],cwd=repo,check=True)
    with zipfile.ZipFile(old) as bundle:bundle.extractall(temp)
    old=temp/'old'
    new=temp/z.stem
    target=temp/'.gemini/config/plugins/antigravity-codex-monitor'
    def invoke(cwd,*args):
        p=subprocess.run([sys.executable,*args],cwd=cwd,env=env,capture_output=True,encoding='utf8',errors='replace',timeout=95)
        if p.returncode:
            print(p.stdout[-800:],p.stderr[-800:])
            raise RuntimeError(str(args))
        return json.loads(p.stdout)
    def install(src,version,*args):
        invoke(src,'install.py','install','--python',sys.executable,'--target-dir',str(target),'--json','--panel-only',*args)
        invoke(src,'install.py','verify','--target-dir',str(target),'--json','--panel-only')
        assert json.loads((target/'plugin.json').read_bytes())['version']==version
        print('PASS',version,'install and verify',*args,flush=True)
    install(old,base)
    db=temp/'codex/antigravity-monitor.sqlite'
    proc=subprocess.run([sys.executable,'-c',"""import sqlite3,dsh_watch,routing
with sqlite3.connect(routing.database()) as c:
    dsh_watch.install(c)
    for state in ['active','paused','expired']:
        c.execute('INSERT INTO monitor_watch(id,owner,root,revision,state,host,targets,minutes,expires,command,current_job,touched) VALUES(?,?,?,1,?,?,?,?,?,?,?,?)',
            (state,state,state,state,'desktop','[]',5,routing.now_ms()+(-60000 if state=='expired' else 86400000),'create',state,routing.now_ms()))
"""],cwd=target,env=env,capture_output=True)
    assert not proc.returncode,proc.stderr
    with sqlite3.connect(db) as c:
        c.execute('CREATE TABLE IF NOT EXISTS monitor_watch_preferences(owner TEXT PRIMARY KEY,policy TEXT,desktop INTEGER,revision INTEGER)')
        c.execute("INSERT INTO monitor_watch_preferences VALUES('demo','silent',0,3)")
    c.close()
    blocked=subprocess.run([sys.executable,'install.py','install','--python',sys.executable,'--target-dir',str(target),'--json','--panel-only','--force','--update-from',base],cwd=new,env=env,capture_output=True)
    assert blocked.returncode and json.loads((target/'plugin.json').read_bytes())['version']==base,blocked.stdout[-300:]
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT count(*) FROM monitor_watch WHERE state='active'").fetchone()[0]==1
        c.execute("UPDATE monitor_watch SET state='paused' WHERE state='active'")
    c.close()
    print('PASS active legacy Watch blocks replacement and preserves ledger')
    install(new,candidate,'--force','--update-from',base)
    assert (target/'dsh-resident.yml').is_file()
    assert not (target/'dsh_watch.py').exists() and not (target/'dsh-watch.yml').exists()
    assert (target/'scripts/dsh-schedules.mjs').is_file()
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT policy FROM monitor_watch_preferences WHERE owner="demo"').fetchone()[0]=='silent'
        assert sorted(r[0] for r in c.execute('SELECT state FROM monitor_watch'))==['expired','paused','paused']
    c.close()
    print('PASS existing chat preference preserved')
    inventory='SELECT id,sid,revision,state,source FROM monitor_conversions ORDER BY id'
    with sqlite3.connect(db) as c:
        expected=c.execute(inventory).fetchall()
        assert sorted(r[3] for r in expected)==['archived','draft','draft']
    c.close()
    previous=temp/'early.zip'
    subprocess.run(['git','archive','--format=zip','--prefix=early/','-o',str(previous),
                    '207abb4817ce9194b91fef6041878ea1921feead'],cwd=repo,check=True)
    with zipfile.ZipFile(previous) as bundle:
        bundle.extractall(temp)
    install(temp/'early','2.8.11','--force')
    assert not (target/'session_routes.py').exists()
    install(new,candidate,'--force')
    assert (target/'session_routes.py').is_file()
    assert 'sessionOwnership' in (target/'scripts/monitor-view/bridge.mjs').read_text(encoding='utf8')
    assert (target/'ui/app.html').read_bytes()==(new/'plugin/ui/app.html').read_bytes()
    print('PASS 207abb4 to current candidate, same version, route and bridge files refreshed')
    with sqlite3.connect(db) as c:
        assert c.execute(inventory).fetchall()==expected
    c.close()
    assert not (target/'dsh_watch.py').exists() and not (target/'dsh-watch.yml').exists()
    print('PASS same-version reinstall preserves legacy reservations and states')
    for action in ['status','pause-and-revoke']:
        print(action,invoke(new,'plugin/dsh_automation.py',action))
    install(old,base,'--force')
    install(new,candidate,'--force')
    assert invoke(new,'plugin/dsh_automation.py','status')['paused']
    assert not invoke(new,'plugin/dsh_automation.py','enable-host')['paused']
    print('PASS temporary rollback and re-upgrade')
    previous=temp/'stable.zip'
    subprocess.run(['git','archive','--format=zip','--prefix=stable/','-o',str(previous),
                    '68137d1af635d56bf84f3e39dce6a923fab8c9b0'],cwd=repo,check=True)
    with zipfile.ZipFile(previous) as bundle:
        bundle.extractall(temp)
    install(temp/'stable','2.8.11','--force')
    personal=target/'rules/AGENTS.local.md'
    content='\ufeff---\r\ntrigger: always_on\r\n---\r\n仅按点名派单。'.encode()
    personal.write_bytes(content)
    install(new,candidate,'--force')
    assert personal.read_bytes()==content
    assert 'rules/AGENTS.local.md' not in json.loads((target/'.monitor-package-files.json').read_bytes())
    def panel_policy(mode=None):
        program = "import json,routing\n"
        if mode:
            program += f"routing.save_global_defaults(dispatch_policy={mode!r})\n"
        return invoke(target,'-B','-c',program+"print(json.dumps(routing.dispatch_policy()))")
    assert panel_policy()=='proactive'
    assert panel_policy('on-demand')=='on-demand'
    panel_rule=target/'rules/monitor-on-demand.md'
    assert panel_rule.is_file() and personal.read_bytes()==content
    install(new,candidate,'--force')
    assert panel_policy()=='on-demand' and personal.read_bytes()==content
    assert 'rules/monitor-on-demand.md' not in json.loads((target/'.monitor-package-files.json').read_bytes())
    assert panel_policy('proactive')=='proactive'
    assert not panel_rule.exists() and personal.read_bytes()==content
    print('PASS v2.8.11 upgrade, reinstall and policy reset preserve personal rules')
    invoke(new,'install.py','uninstall','--target-dir',str(target),'--json')
    assert not (target/'plugin.json').exists()
    print('PASS uninstall')
