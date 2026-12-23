"""Install, upgrade, validate and roll back only in an isolated synthetic profile."""
import json,os,site,sqlite3,subprocess,sys,tempfile,zipfile
from pathlib import Path
repo=Path(__file__).resolve().parents[1]
z=Path(sys.argv[1]).resolve()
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
    subprocess.run(['git','archive','--format=zip','--prefix=old/','-o',str(old),'264f93ab7c113389c1f908167b37367e45f33bef'],cwd=repo,check=True)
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
    install(old,'2.8.9')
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
    blocked=subprocess.run([sys.executable,'install.py','install','--python',sys.executable,'--target-dir',str(target),'--json','--panel-only','--force','--update-from','2.8.9'],cwd=new,env=env,capture_output=True)
    assert blocked.returncode and json.loads((target/'plugin.json').read_bytes())['version']=='2.8.9',blocked.stdout[-300:]
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT count(*) FROM monitor_watch WHERE state='active'").fetchone()[0]==1
        c.execute("UPDATE monitor_watch SET state='paused' WHERE state='active'")
    c.close()
    print('PASS active legacy Watch blocks replacement and preserves ledger')
    install(new,'2.8.10','--force','--update-from','2.8.9')
    assert (target/'dsh-resident.yml').is_file()
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT policy FROM monitor_watch_preferences WHERE owner="demo"').fetchone()[0]=='silent'
        assert sorted(r[0] for r in c.execute('SELECT state FROM monitor_watch'))==['expired','paused','paused']
    c.close()
    print('PASS existing chat preference preserved')
    for action in ['status','pause-and-revoke']:
        print(action,invoke(new,'plugin/dsh_automation.py',action))
    install(old,'2.8.9','--force')
    install(new,'2.8.10','--force')
    assert invoke(new,'plugin/dsh_automation.py','status')['paused']
    assert not invoke(new,'plugin/dsh_automation.py','enable-host')['paused']
    print('PASS temporary rollback and re-upgrade')
