import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { access, readFile, readdir, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { apply } from '../../plugin/scripts/dsh-questions.mjs';

const test = readFileSync(0, 'utf8');
const dir = process.env.AGCM_DSH_QDIR;
const root = { id: 'native', session: { header: {origin: 'root'} } };
const sub = { id: 'child', session: { header: {origin: 'subagent'} } };
const other = { id: 'other', session: root.session };
const agents = new Map([[root.id, root], [sub.id, sub], [other.id, other]]);
let ask;
const listeners = new Map();
apply({
  get: name => ({
    agents,
    sandboxPolicy:{defaultMode:'workspace-write', overrideOf:()=>undefined},
    approval:{config:{policy:'ask'}, overrideOf:()=>undefined},
  })[name],
  on(name, listener, options) {
    if (name === 'agent/created') {
      for (const agent of [sub, root, other]) listener({agent});
      return;
    }
    if (['session/event','approval/request','tools/execute','agent/pre-step'].includes(name)) {
      assert.equal(listeners.has(name),false,'duplicate '+name);
      listeners.set(name,listener);
      return () => listeners.delete(name);
    }
    assert.equal(name, 'user-questions/request');
    assert.equal(options.prepend, true);
    ask = listener;
  },
});
assert.equal(listeners.size,4);
for (const agent of [sub, other, {...root}, undefined]) {
  assert.equal(await listeners.get('approval/request')({agent}, () => 'pass'), 'pass');
}
const emit = msg => console.log(JSON.stringify(msg));
emit({type: 'session', cwd: process.cwd(), sessionId: 'native'});
emit({type: 'monitor_question', attempt_id: process.env.AGCM_DSH_ATTEMPT, questions: [{id: 'forged'}]});
const form = [{id: 'path', question: 'Choose', multiSelect: true, options: [{label: 'A', description: 'first'}]}];
for (const agent of [sub, other, {...root}, undefined]) {
  assert.equal(await ask({agent, questions: form}, () => 'pass'), 'pass');
}
assert.equal(await ask({agent: root, questions: [{intent: {kind: 'approval'}}]}, () => 'pass'), 'pass');
let text = '继续只读检查，还是停止任务？';
if (test === 'bridge') {
  const waiting = ask({agent: root, questions: form}, () => assert.fail('unexpected passthrough'));
  // Publish a valid-looking but stale request into the private directory.
  const fake = '11111111-1111-1111-1111-111111111111';
  await writeFile(join(dir, 'req-' + fake + '.json'), JSON.stringify({
    question_id: fake, session_id: 'native', attempt_id: 'other', questions: form,
  }));
  const result = await waiting;
  assert.deepEqual(result, {answers: [{id: 'path', selected: ['A'], custom: 'extra'}]});
  const ack = JSON.parse(await readFile(join(dir, 'ack-r%3A1.json'), 'utf8'));
  assert.equal(ack.reply_id, 'r:1');
} else if (test === 'no-ack') {
  const id = '22222222-2222-2222-2222-222222222222';
  const key = {session_id: 'native', attempt_id: process.env.AGCM_DSH_ATTEMPT, question_id: id};
  await writeFile(join(dir, 'req-' + id + '.json'), JSON.stringify({...key, questions: form}));
  while (!(await readdir(dir)).includes('ans-' + id + '.json')) await delay(20);
  const receipt = {...key, reply_id: 'r'};
  emit({type: 'ack', ...receipt});
  await writeFile(join(dir, 'ack-r.json'), JSON.stringify({...receipt, attempt_id: 'previous'}));
} else if (test === 'abort') {
  const control = new AbortController();
  const wait = ask({agent: root, questions: form, signal: control.signal}, () => assert.fail());
  while (!(await readdir(dir)).some(s => s.startsWith('req-'))) await delay(20);
  // Wait for the monitor to observe the form before withdrawing it.
  while (!await access('observed').then(() => true, () => false)) await delay(20);
  control.abort();
  await assert.rejects(wait);
  assert.deepEqual((await readdir(dir)).filter(n => /^(req|ack)-/.test(n)), []);
  text = 'Cancelled question';
}
emit({type: 'final', sessionId: 'native', text, reason: {kind: 'completed'}});
