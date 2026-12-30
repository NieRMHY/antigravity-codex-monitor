import {createHash} from 'node:crypto';
const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');

// Native edit I/O cannot be enclosed in a SQLite transaction. Persist the
// immutable selection first, then read back every step under the same owner.
export function scheduleControls({instance,role,session,primary,retired,one,many,write,active,edit,stop}) {
  const changing = new Map();
  const selected = sid => many(`SELECT p.id,substr(p.title,1,160) AS title,p.status,p.due,p.modified
    FROM plans p LEFT JOIN plan_targets t ON t.id=p.id WHERE p.sid=? AND p.host=?
    AND p.status IN ('active','paused','ended') AND coalesce(t.kind,'this_session')='this_session'
    ORDER BY p.id`,sid,role);
  function inspect(req) {
    const s=session(req.sid);
    if (!s || s.owner!==req.owner || !primary(s) || retired(s) || req.instance!==instance)
      throw Error('Scheduler or owner changed. Refresh schedules.');
    const plans=selected(s.sid);
    const run=active(s.sid);
    const version=one('SELECT value FROM metadata WHERE key=?','owner-version/'+s.sid)?.value || '1';
    const revision=digest([s.owner,version,s.sid,req.dispatch,role,instance,plans,run]);
    return {plans,run,control_revision:revision};
  }
  async function apply(req) {
    const snapshot=inspect(req);
    if (req.scope==='inspect') return snapshot;
    const {sid,operation,scope,ids,revision}=req;
    if (!operation || !Array.isArray(ids) || new Set(ids).size!==ids.length ||
        !['schedule_turn','pause_schedules','pause_and_stop'].includes(scope))
      throw Error('Invalid schedule request');
    const key='stop-op/'+digest([req.owner,operation]);
    const fingerprint=digest([req.dispatch,sid,scope,ids,revision]);
    const prior=one('SELECT value FROM metadata WHERE key=?',key);
    if (prior) {
      const saved=JSON.parse(prior.value);
      if (saved.fingerprint!==fingerprint) throw Error('Operation ID reused with different parameters');
      if (saved.result?.state!=='pending' || changing.get(sid)?.key===key) return saved.result;
      // Interrupted between native I/O and the last commit. Read back the
      // original selection only. Never replay a stop against a newer turn.
      const plans=ids.map(id=>({id,before:saved.targets?.find(p=>p.id===id)?.status,
        status:snapshot.plans.find(p=>p.id===id)?.status || 'unconfirmed'}));
      const turn=scope==='pause_schedules'?'unchanged':saved.run?'unconfirmed':'idle';
      const result={plans,turn,state:plans.every(p=>p.status==='paused') && turn!=='unconfirmed'?'applied':'partial',
        remaining:snapshot.plans.filter(p=>p.status==='active').map(p=>p.id)};
      write('UPDATE metadata SET value=? WHERE key=? AND value=?',JSON.stringify({...saved,result}),key,prior.value);
      return result;
    }
    if (changing.has(sid) || revision!==snapshot.control_revision)
      throw Error('Schedule changed. Refresh schedules.');
    const run=snapshot.run;
    if (scope!=='pause_schedules' && (run?.blocked || (scope==='schedule_turn' && !run?.key)))
      throw Error('No verified autonomous scheduled turn');
    if (scope==='pause_and_stop' && run?.plans.some(id=>!ids.includes(id)))
      throw Error('The active turn also runs other schedules. Pause selected plans only.');
    const targets=ids.map(id=>snapshot.plans.find(p=>p.id===id));
    if (scope==='schedule_turn' ? ids.length : !ids.length || targets.some(p=>!p || p.status==='ended'))
      throw Error('Specify active or paused schedules in this session');
    const result={state:'pending',turn:scope==='pause_schedules'?'unchanged':run?.key?'pending':'idle',plans:[]};
    const created=Date.now();
    const save=()=>write("INSERT OR REPLACE INTO metadata VALUES(?,?)",key,
      JSON.stringify({fingerprint,sid,created,targets:targets.map(({id,status,modified})=>({id,status,modified})),
        run:run?.key,result}));
    changing.set(sid,{key,ids:new Set(ids)});
    try {
      save();
      for (const plan of targets) {
        let state='unconfirmed';
        try {
          const current=inspect(req).plans.find(p=>p.id===plan.id);
          if (current?.modified!==plan.modified) throw Error('Schedule changed');
          if (current.status==='active') await edit({...req,task:plan.id,operation:'pause',modified:plan.modified});
          state=inspect(req).plans.find(p=>p.id===plan.id)?.status || 'unconfirmed';
        } catch {
          try {
            if (inspect(req).plans.find(p=>p.id===plan.id)?.status==='paused') state='paused';
          } catch { /* retain uncertainty if the owner changed */ }
        }
        result.plans.push({id:plan.id,before:plan.status,status:state});
        save();
      }
      result.state=result.plans.every(p=>p.status==='paused')?'applied':'partial';
      if (scope!=='pause_schedules' && run?.key) {
        result.turn='unchanged';
        if (result.state==='applied') {
          try {
            const check=inspect(req).run;
            if (!check) result.turn='ended';
            else if (check.key!==run.key) { result.turn='changed'; result.state='partial'; }
            else {
              const status=stop({...req,key:run.key});
              result.turn='requested';
              if (status.settled) result.turn=await status.settled ? 'stopped' : 'unconfirmed';
              if (result.turn!=='stopped') result.state='partial';
            }
          } catch { result.turn='unconfirmed'; result.state='partial'; }
        }
      }
      result.remaining=inspect(req).plans.filter(p=>p.status==='active').map(p=>p.id);
      save();
      return result;
    } finally { changing.delete(sid); }
  }
  return {apply,changing};
}
