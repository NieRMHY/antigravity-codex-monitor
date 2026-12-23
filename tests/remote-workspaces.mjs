// A badge can never grant access or move a session between workspaces.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { visibleBadges } from '../plugin/scripts/monitor-view/remote.mjs';

const guest = { kind:'guest' }, owner = { kind:'owner' };
const sources = { s1:{ target:'old', conversation:'private', dispatch:'job' },
  s2:{ target:'other', label:'manual' }, s3:{ target:'old' } };
let items = [{ id:'real', sessionIds:['s1'] }, { id:'other', sessionIds:['s2'] }];
const grants = [];
const grant = (kind, id, action) => grants.push({resource:{kind,id}, actions:[action]});
const ctx = { get:key => ({
  remoteAccess:{snapshotFor:()=>({grants})}, workspaceRegistry:{list:()=>items},
})[key] };
const badges = () => visibleBadges(ctx, guest, sources);
grant('session','s1','session.events');
grant('workspace','old','workspace.list');
switch (process.argv[2]) {
  case 'membership': {
    const before = JSON.stringify(items);
    assert.deepEqual(badges(), {});
    grant('workspace','real','workspace.list');
    assert.deepEqual(badges(), { s1:{} });
    assert.equal(JSON.stringify(items),before);
    assert.deepEqual(visibleBadges(ctx,owner,sources),sources);
    break;
  }
  case 'refresh':
    grant('workspace','real','workspace.read');
    assert.deepEqual(badges(),{s1:{}});
    items = [{ id:'new',sessionIds:['s1'] }];
    assert.deepEqual(badges(),{});
    grant('workspace','new','workspace.list');
    assert.deepEqual(badges(),{s1:{}});
    items = [];
    assert.deepEqual(badges(),{});
    break;
  case 'grants':
    grant('workspace','other','workspace.list');
    grant('session','s2','session.write');
    assert.deepEqual(badges(),{});
    grant('session','s2','session.read');
    assert.deepEqual(badges(),{s2:{}});
    grants.length = 0;
    assert.deepEqual(badges(),{});
    assert.equal(visibleBadges({get:()=>undefined},guest,sources),null);
    break;
  case 'unassigned':
    grant('session','s3','session.events');
    // Even if the old mapping is visible, no native membership means no badge.
    items.push({ id:'old', sessionIds:[] });
    assert.deepEqual(badges(),{});
    break;
  case 'lifecycle': {
    let mod, dispose, timer, cleared;
    const slots = new Map();
    const code = await readFile(new URL('../plugin/scripts/monitor-view/client.js',import.meta.url),'utf8');
    const React = {createElement:(fn, props)=>typeof fn==='function'? fn(props):props,
      useSyncExternalStore:(_,get)=>get()};
    const sandbox = {window:{__ModuleLoader__:{load:def=>{mod=def.factory(()=>React)}}},
      document:{hidden:false,documentElement:{lang:'en'}},
      setTimeout:fn=>{timer=fn;return 7}, clearTimeout:v=>cleared=v,
      fetch:async()=>({ok:true,json:async()=>({sources:{s1:{dispatch:'job'},s2:{imported:true}}})})};
    vm.runInNewContext(code,sandbox);
    mod.apply({effect:fn=>dispose=fn(), slots:{inject:(_,cb)=>cb(),register:(spec,render)=>slots.set(spec.name,render)}});
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(slots.has('sidebar.workspaces'),false);
    assert.equal(slots.has('sidebar.footer.action'),false);
    const badge = slots.get('sidebar.session.row.trailing');
    assert.equal(badge({sessionId:'s1'})['data-monitor-origin'],'s1');
    assert.equal(badge({sessionId:'s2'}),null);
    sandbox.fetch = async()=>({ok:false,status:403});
    await timer();
    assert.equal(badge({sessionId:'s1'}),null);
    dispose();
    assert.equal(cleared,7);
    break;
  }
  default: throw Error('Unknown badge scenario');
}
