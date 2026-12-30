"""Desktop model policy inheritance is opt-in at the source and scoped to a dispatch."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

import test_v284
import dsh_subagent_models as models


class DesktopModels(unittest.TestCase):
    def setUp(self):
        test_v284.LocalProfile.setUp(self)
        self.env = dict(DSH_HOME=str(self.home/'other-dsh'))
        self.profiles = Path(self.env['DSH_HOME'])/'profiles'
        self.source = self.profiles/'desktop'/'cordis.patch.yml'
        self.source.parent.mkdir(parents=True)
        self.data = """# unrelated entry with a tagged value
- id: adapter
  config: !!js process.env.TEST_PRIVATE
- id: subagent-model-selection-settings
  config:
    enabled: true
    allowedModels:
      - {provider: magpie, model: group/flash-2}
      - provider: deepseek-official
        model: deepseek-flash
    defaultModel: {provider: magpie, model: group/flash-2}
    other: private-data
"""
        self.source.write_text(self.data,encoding='utf-8-sig')

    def test_both_profiles_isolated_and_correct_launch_options(self):
        for name in ('headless','sdk-preset'):
            private=self.home/name
            private.mkdir()
            args=[]
            models.apply(args,name,private,self.env)
            self.assertEqual(args[0],'--patch')
            data=Path(args[1]).read_text(encoding='utf8')
            self.assertNotIn('private',data.lower())
            rows=json.loads(data)
            if name=='headless':
                self.assertEqual(rows[1]['config'],dict(provider='spawn',toolName='subagent',
                                                        modelSelection=True,modelDiscovery=True))
                row=rows[0]['insert'][0]
            else:
                self.assertEqual(len(rows),1)
                row=rows[0]
            self.assertEqual(row['id'],models.SETTING)
            config=row['config']
            self.assertTrue(config['enabled'])
            self.assertEqual(len(config['allowedModels']),2)
            self.assertEqual(config['allowedModels'][0],dict(provider='magpie',model='group/flash-2'))
            self.assertEqual(config['defaultModel'],config['allowedModels'][0])
            self.assertFalse((self.profiles/name).exists())
            self.assertEqual(self.source.read_text(encoding='utf-8-sig'),self.data)

    def test_explicit_disabled_empty_insert_and_common_layer_win(self):
        for profile in ('sdk-preset','headless'):
            target=self.profiles/profile/'cordis.patch.yml'
            target.parent.mkdir()
            for row in (dict(id=models.SETTING,config=dict(enabled=False)),dict(id=models.SETTING,config={}),
                        dict(insert=[dict(id=models.SETTING,config=dict(enabled=True))])):
                raw=json.dumps([row])
                target.write_text(raw,encoding='utf8')
                self.assertIsNone(models.inherited(profile,self.env))
                self.assertEqual(target.read_text(encoding='utf8'),raw)
            target.write_text('[]',encoding='utf8')
            self.assertTrue(models.inherited(profile,self.env))
        (self.profiles.parent/'cordis.patch.yml').write_text('- id: '+models.SETTING,encoding='utf8')
        self.assertIsNone(models.inherited('sdk-preset',self.env))

    def test_unsafe_ambiguous_disabled_and_missing_sources_are_ignored(self):
        self.source.unlink()
        self.assertIsNone(models.inherited('headless',self.env))
        for text in ('[]','[','- id: unrelated',self.data+self.data,
                     self.data.replace('true','false'),self.data.replace('true','"true"'),
                     self.data.replace('true','!!js process.env.ON'),
                     self.data.replace('magpie','!!js process.env.PROVIDER'),
                     self.data.replace('model: group/flash-2','model: ""'),
                     self.data.replace('enabled: true','enabled: true\n    enabled: false')):
            with self.subTest(text=text[:35]):
                self.source.write_text(text,encoding='utf8')
                self.assertIsNone(models.inherited('sdk-preset',self.env))

    @unittest.skipUnless(shutil.which('node'),'Node required')
    def test_concurrent_resident_requests_do_not_mutate_profile_or_schedules(self):
        subprocess.run(['node','--input-type=module','-e',"""
import { withChildModels } from './plugin/scripts/dsh-resident.mjs';
import assert from 'node:assert/strict';
const native={allowedRoutes:()=>['own'],defaultRoute:()=>undefined};
const cleanup=[];
const ctx={get:()=>native,effect:cb=>cleanup.push(cb())};
const run=withChildModels(ctx,async (_,r)=>{
  await new Promise(resolve=>setTimeout(resolve,r.delay));
  const routes=native.allowedRoutes();
  assert.deepEqual(routes,[r.want]);
  assert.equal(native.defaultRoute(),r.want==='own'?undefined:r.want);
  routes.push('unexpected');
  assert.deepEqual(native.allowedRoutes(),[r.want]);
});
const req=key=>({enabled:true,allowedModels:[key],defaultModel:key});
await Promise.all([run(ctx,{action:'run',childModels:req('a'),want:'a',delay:10}),
  run(ctx,{action:'run',childModels:req('b'),want:'b',delay:2}),
  run(ctx,{action:'run',childModels:req('a'),noSubagents:true,want:'own'}),
  run(ctx,{action:'run',want:'own'}),run(ctx,{action:'schedule',childModels:req('a'),want:'own'})]);
assert.deepEqual(native.allowedRoutes(),['own']);
cleanup.forEach(cb=>cb());
assert.deepEqual(native.allowedRoutes(),['own']);
"""],cwd=Path(__file__).resolve().parents[1],check=True)
