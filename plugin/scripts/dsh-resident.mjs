import {startBridge} from './monitor-view/bridge.mjs';
import {DatabaseSync} from 'node:sqlite';
import {join} from 'node:path';
import {home} from './dsh-session.mjs';
import {installAutomation} from './dsh-automation.mjs';

export function apply(ctx){
  const hooks=installAutomation(ctx,'sdk');
  const exit=ctx.get('appExit');
  const hold=setInterval(()=>{},60000);
  ctx.effect(()=>()=>clearInterval(hold));
  async function start(){
    await ctx.get('loader').await();
    await hooks.sync();
    const db=new DatabaseSync(join(home,'automation.sqlite'),{readOnly:true});
    const check=setInterval(()=>{
      try{
        if(db.prepare("SELECT 1 FROM metadata WHERE key='rollback'").get())exit(0);
      }catch{}
    },3000);
    ctx.effect(()=>()=>{clearInterval(check);db.close()});
    await startBridge(ctx,'sdk');
  }
  void start().catch(e=>{console.error(String(e));exit(1)});
}
