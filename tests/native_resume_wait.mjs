// Real elapsed time, no provider or user session.
import assert from 'node:assert/strict';
import {awaitResumeSlot} from '../plugin/scripts/dsh-session.mjs';

async function probe(ms) {
  const agent = {session:{id:String(ms)},status:'running',inbox:{nextTurn:[]}};
  const start = performance.now(), abort = new AbortController();
  if (ms) setTimeout(()=>{ agent.status='idle'; },ms);
  const pending = awaitResumeSlot(agent,abort.signal);
  if (ms) await pending;
  else await assert.rejects(pending,/No prompt submitted/);
  const elapsed = performance.now()-start;
  assert(elapsed >= (ms||120000)-5 && elapsed < (ms||120000)+5000);
  assert.equal(agent.status, ms?'idle':'running');
  console.log('PASS',ms?'released':'timed out',Math.round(elapsed),'ms');
}
await Promise.all([35000,90000,118000,0].map(probe));
