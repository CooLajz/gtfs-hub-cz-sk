import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

const base = new URL('../custom_components/gtfs_hub/www/', import.meta.url);
const helper = await readFile(new URL('board-visibility.js', base));

test('all cards wait for HA startup and use the replacement registry and HTMLElement', async () => {
  for (const name of ['departures', 'alerts', 'map']) {
    const type = `gtfs-hub-${name}-card`;
    const source = (await readFile(new URL(`${type}.js`, base), 'utf8'))
      .replace('./board-visibility.js', `data:text/javascript;base64,${helper.toString('base64')}`);
    let waiting;
    const reachedWait = new Promise(resolve => { waiting = resolve; });
    const oldDefinitions = new Map();
    globalThis.HTMLElement = class OldHTMLElement {};
    globalThis.window = {};
    globalThis.document = { querySelector: selector => selector === 'home-assistant' ? {} : null };
    globalThis.customElements = {
      get: name => { if (name === "home-assistant") waiting(); return oldDefinitions.get(name); },
      define: (name, value) => oldDefinitions.set(name, value),
      whenDefined: () => { throw new Error("Must not wait on the old registry"); },
    };
    const loading = import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`);
    await reachedWait;
    assert.equal(oldDefinitions.size, 0);
    class FinalHTMLElement {}
    globalThis.HTMLElement = FinalHTMLElement;
    const finalDefinitions = new Map();
    globalThis.customElements = {
      get: name => name === "home-assistant" ? FinalHTMLElement : finalDefinitions.get(name),
      define: (name, value) => finalDefinitions.set(name, value),
    };
    await loading;
    assert.equal(oldDefinitions.size, 0);
    for (const tag of [type, `${type}-editor`]) {
      assert.equal(Object.getPrototypeOf(finalDefinitions.get(tag).prototype), FinalHTMLElement.prototype);
    }
    assert.equal(window.customCards[0].type, type);
  }
});
