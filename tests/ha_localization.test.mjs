import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';

const source=await readFile(new URL('../custom_components/gtfs_hub/www/localize.js',import.meta.url));
const {resolveLanguage,validateLanguage,translate,editorConfig}=await import(`data:text/javascript;base64,${source.toString('base64')}`);

test('only explicit auto follows HA and unsupported HA languages fall back to English',()=>{
  assert.equal(resolveLanguage(undefined,'en'),'cs');
  assert.equal(resolveLanguage('cs','en'),'cs');
  assert.equal(resolveLanguage('en','cs'),'en');
  assert.equal(resolveLanguage('auto','cs-CZ'),'cs');
  assert.equal(resolveLanguage('auto','en_US'),'en');
  assert.equal(resolveLanguage('auto','hu-HU'),'en');
  assert.equal(resolveLanguage('auto',undefined),'en');
  for(const value of [null,'','default','xx','__proto__','toString',42]) assert.throws(()=>validateLanguage(value));
  for(const value of [undefined,'auto','cs','en']) validateLanguage(value);
});

test('whole-message placeholders preserve provider text and vehicle counts use locale plural rules',()=>{
  const name='Česká & Šilingrovo náměstí';
  assert.equal(translate('en','alerts.source_stale',{name}),`${name}: alerts are out of date`);
  assert.equal(translate('cs','map.vehicles',{count:1,time:'14:00'}),'1 vozidlo · 14:00');
  assert.equal(translate('cs','map.vehicles',{count:2,time:'14:00'}),'2 vozidla · 14:00');
  assert.equal(translate('cs','map.vehicles',{count:5,time:'14:00'}),'5 vozidel · 14:00');
  assert.equal(translate('en','map.vehicles',{count:1,time:'14:00'}),'1 vehicle · 14:00');
  assert.equal(translate('en','map.vehicles',{count:2,time:'14:00'}),'2 vehicles · 14:00');
});

test('editor default is a UI-only value and never migrates persisted configurations',()=>{
  const original={entity:'sensor.a',title:'Česká'};
  assert.deepEqual(editorConfig(original,{language:'default',title:'Nový nadpis'}),{...original,title:'Nový nadpis'});
  assert.deepEqual(original,{entity:'sensor.a',title:'Česká'});
  assert.deepEqual(editorConfig({...original,language:'en'},{title:'Nový nadpis'}),{...original,title:'Nový nadpis',language:'en'});
});
