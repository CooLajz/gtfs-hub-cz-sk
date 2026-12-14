import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import {alertMarkup as webMarkup} from '../web/src/alerts.js';
const elements=new Map();
globalThis.HTMLElement=class {attachShadow(){this.shadowRoot={innerHTML:'',querySelectorAll:()=>[],append(){}};}};
globalThis.customElements={get:n=>elements.get(n),define:(n,v)=>elements.set(n,v)};
globalThis.window={};
const helper = await readFile(new URL('../custom_components/gtfs_hub/www/board-visibility.js', import.meta.url));
const localize = await readFile(new URL('../custom_components/gtfs_hub/www/localize.js', import.meta.url));
const source=await readFile(new URL('../custom_components/gtfs_hub/www/gtfs-hub-alerts-card.js',import.meta.url));
const {collectAlerts,alertMarkup}=await import(`data:text/javascript;base64,${Buffer.from(source.toString().replace('./board-visibility.js', `data:text/javascript;base64,${helper.toString('base64')}`).replace('./localize.js', `data:text/javascript;base64,${localize.toString('base64')}`)).toString('base64')}`);
const now=Date.now();
const alert={id:'1',key:'same',title:'Výluka',description:'Popis',matched_lines:['25'],scope:'line'};
const state=(alerts,extra={})=>({state:'unknown',attributes:{alerts,alerts_stale:false,generated_at:new Date(now).toISOString(),...extra}});
test('merges duplicate alerts across multiple sensors and retains matching lines and sources',()=>{
  const states={'sensor.a':state([alert],{stop_name:'A'}),'sensor.b':state([{...alert,matched_lines:['26']}],{stop_name:'B'})};
  const result=collectAlerts(states,['sensor.a','sensor.b','sensor.a'],now);
  assert.equal(result.alerts.length,1);assert.deepEqual(result.alerts[0].matched_lines,['25','26']);
  assert.deepEqual(result.alerts[0].sources,['A','B']);assert.deepEqual(result.issues,[]);
  states['sensor.b']=state([{...alert,description:'Jiný popis'}]);
  assert.equal(collectAlerts(states,['sensor.a','sensor.b'],now).alerts.length,2);
});
test('unavailable, old, unsupported and disabled sources cannot report an all clear',()=>{
  const states={'sensor.good':state([alert]),'sensor.old':state([alert],{generated_at:'2000-01-01'}),
    'sensor.off':state([alert],{realtime_enabled:false}),'sensor.legacy':state([], {alerts_supported:false})};
  const r=collectAlerts(states,Object.keys(states).concat('sensor.missing'),now);
  assert.equal(r.alerts.length,1);assert.equal(r.issues.length,4);
  assert.equal(collectAlerts({'sensor.a':state([])},['sensor.a'],now).alerts.length,0);
});
test('card escapes provider text and unsafe links and validates sensor selections',()=>{
  const Card=elements.get('gtfs-hub-alerts-card');const c=new Card();
  assert.throws(()=>c.setConfig({entities:[]}),/alespoň/);
  c.setConfig({entities:['sensor.a']});
  c.hass={states:{'sensor.a':state([{...alert,description:'<img src=x onerror=alert(1)>',url:'javascript:alert(1)'}])}};
  assert.ok(!c.shadowRoot.innerHTML.includes('<img'));assert.ok(c.shadowRoot.innerHTML.includes('&lt;img'));
  assert.ok(!c.shadowRoot.innerHTML.includes('href="javascript:'));
});

test('web and HA preserve server formatting and reject markup outside the formatting subset',()=>{
  const html='<p>Výluka <strong>linky 25</strong> a <em>26</em>.</p><ul><li>Náhradní zastávka</li></ul>';
  for(const markup of [alertMarkup,webMarkup]) {
    assert.equal(markup({...alert,description_html:html}),html);
    for(const unsafe of ['<img src=x onerror=evil()>','<p onclick="evil()">Výluka</p>',
      '<script>evil()</script>','<svg><text>Test</text></svg>','<a href="javascript:evil()">Test</a>']) {
      assert.equal(markup({...alert,description_html:unsafe}),'Popis');
    }
    assert.equal(markup({...alert,description_html:'&lt;img src=x&gt;'}),'&lt;img src=x&gt;');
    assert.equal(markup({...alert,description:'A & B\nDruhý řádek'}),'A &amp; B\nDruhý řádek');
  }
  const c=new (elements.get('gtfs-hub-alerts-card'))();
  c.setConfig({entities:['sensor.a']});
  c.hass={states:{'sensor.a':state([{...alert,description_html:html}])}};
  assert.ok(c.shadowRoot.innerHTML.includes(html));
  assert.ok(c.shadowRoot.innerHTML.includes('class="description rich"'));
});

test('alert chrome follows per-card language without translating provider messages or stop names',()=>{
  const Card=elements.get('gtfs-hub-alerts-card'),card=new Card();
  const hass={language:'en',states:{'sensor.a':state([alert],{stop_name:'Česká'})}};
  assert.equal(Card.getStubConfig(hass).language,'auto');
  card.setConfig({entities:['sensor.a'],language:'auto'});card.hass=hass;
  assert.match(card.shadowRoot.innerHTML,/Service alerts/);
  assert.match(card.shadowRoot.innerHTML,/Lines: 25/);
  assert.match(card.shadowRoot.innerHTML,/Výluka/);
  assert.match(card.shadowRoot.innerHTML,/Popis/);
  assert.match(card.shadowRoot.innerHTML,/Česká/);
  card.hass={...hass,language:'cs'};
  assert.match(card.shadowRoot.innerHTML,/Upozornění GTFS Hub/);
  card.setConfig({entities:['sensor.a']});card.hass=hass;
  assert.match(card.shadowRoot.innerHTML,/Upozornění GTFS Hub/);
  assert.equal(Object.hasOwn(card.config,'language'),false);
  card.setConfig({entities:['sensor.a'],language:'en'});
  card.hass={...hass,states:{'sensor.a':state([],{stop_name:'Česká',alerts_stale:true})}};
  assert.match(card.shadowRoot.innerHTML,/Česká: alerts are out of date/);
});

test('alert editor saves unrelated fields without adding language and preserves explicit auto',()=>{
  let form;
  globalThis.document={createElement:()=>form={addEventListener(type,listener){this[type]=listener;}}};
  globalThis.CustomEvent=class {constructor(type,options){this.type=type;Object.assign(this,options);}};
  const Editor=elements.get('gtfs-hub-alerts-card-editor'),editor=new Editor(),events=[];
  editor.dispatchEvent=event=>events.push(event);
  editor.setConfig({entities:['sensor.a']});editor.hass={language:'en'};
  const cachedOptions=new WeakMap();
  const options=()=>{
    const selector=form.schema.find(s=>s.name==='language').selector;
    if(!cachedOptions.has(selector))cachedOptions.set(selector,selector.select.options);
    return cachedOptions.get(selector);
  };
  assert.equal(options()[0].label,'Čeština (výchozí)');
  form['value-changed']({stopPropagation(){},detail:{value:{...form.data,title:'Výluky'}}});
  assert.equal(Object.hasOwn(events.at(-1).detail.config,'language'),false);
  form['value-changed']({stopPropagation(){},detail:{value:{...form.data,language:'auto'}}});
  assert.equal(events.at(-1).detail.config.language,'auto');
  assert.equal(options()[0].label,'Czech (default)');
  assert.equal(form.computeLabel({name:'title'}),'Custom title (optional)');
});
