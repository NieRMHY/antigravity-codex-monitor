import {DatabaseSync} from 'node:sqlite';
import {join,resolve} from 'node:path';
import {mkdirSync, realpathSync} from 'node:fs';

// Hold a separate OS-backed SQLite lock for the backend's entire lifetime.
// Losing the process releases it even if no cleanup hooks ran.
export function apply(ctx){
  const profile=realpathSync(process.env.DSH_HOME);
  const folder=join(profile,'antigravity-monitor','sdk-schedules');
  mkdirSync(folder,{recursive:true,mode:0o700});
  if(realpathSync(folder)!==resolve(folder))throw Error('Unexpected SDK storage root');
  const mutex=new DatabaseSync(join(folder,'owner.sqlite'));
  try{mutex.exec('BEGIN EXCLUSIVE')}catch(e){mutex.close();throw Error('DSH SDK scheduler already running')}
  const storage=ctx.get('storage');
  const Backend=storage.backend.get('json')?.constructor;
  if(!Backend||Backend===Object)throw Error('Unsupported DSH storage backend');
  const backend=new Backend(folder);
  if(!backend.kv?.open)throw Error('Unsupported DSH key-value backend');
  const journal=new DatabaseSync(join(profile,'antigravity-monitor','automation.sqlite'));
  journal.exec('PRAGMA busy_timeout=3500;PRAGMA trusted_schema=OFF');
  // Persist the native receipt identity before the backend commit. The
  // independent execution gate can then recognize a replay with a new ID.
  const routed={kv:{open:async domain=>{
    const unit=await backend.kv.open(domain);
    return new Proxy(unit,{get(target,key){
      if(key==='putRecord')return async(table,id,value)=>{
        const rec=value.lastDelivery;
        if(rec?.messageId && rec.targetSessionId && Number.isFinite(Date.parse(rec.scheduledAt)))
          journal.prepare('INSERT OR IGNORE INTO deliveries VALUES(?,?,?,?,?)')
            .run(id,Date.parse(rec.scheduledAt),rec.targetSessionId,rec.messageId,Date.now());
        return target.putRecord(table,id,value);
      };
      const fn=target[key];
      return typeof fn==='function'?fn.bind(target):fn;
    }});
  }}};
  ctx.effect(()=>{
    const release=storage.backend.register('monitor-sdk',routed);
    return async()=>{release();await backend.close();journal.close();mutex.close()};
  });
  ctx.provide('storage.backend.monitor-sdk',routed);
  // The scheduler itself must remain pending until the *effective* route
  // is verified. Testing the patch file alone cannot detect a later override.
  ctx.inject(['storageDomain'],scope=>{
    if(scope.get('storageDomain')?.config?.routes?.schedule!=='monitor-sdk'){
      scope.get('appExit')?.(1);
      throw Error('Refusing to start a shared DSH schedule domain');
    }
    scope.provide('monitorScheduleRoute',true);
  });
}
