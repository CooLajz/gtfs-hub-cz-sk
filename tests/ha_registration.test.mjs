import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import test from 'node:test';

const base = new URL('../custom_components/gtfs_hub/www/', import.meta.url);
const helper = await readFile(new URL('board-visibility.js', base));
const localize = await readFile(new URL('localize.js', base));

test('all cards wait for HA startup and use the replacement registry and HTMLElement', async () => {
  for (const name of ['departures', 'alerts', 'map']) {
    const type = `gtfs-hub-${name}-card`;
    const source = (await readFile(new URL(`${type}.js`, base), 'utf8'))
      .replace('./board-visibility.js', `data:text/javascript;base64,${helper.toString('base64')}`)
      .replace('./localize.js', `data:text/javascript;base64,${localize.toString('base64')}`);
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

test('cards forward their asset version to the shared dictionary import', async () => {
  const definitions = new Map();
  globalThis.document = undefined;
  globalThis.HTMLElement = class {};
  globalThis.customElements = { get: name => definitions.get(name), define: (name, value) => definitions.set(name, value) };
  globalThis.window = {};
  globalThis.dictionaryVersions = [];
  const probe = `${localize}\nglobalThis.dictionaryVersions.push(new URL(import.meta.url).search);`;
  const directory = await mkdtemp(join(tmpdir(), 'gtfs-card-localization-'));
  try {
    await writeFile(join(directory, 'localize.mjs'), probe);
    for (const name of ['departures', 'alerts', 'map']) {
      const source = (await readFile(new URL(`gtfs-hub-${name}-card.js`, base), 'utf8'))
        .replace('./board-visibility.js', `data:text/javascript;base64,${helper.toString('base64')}`)
        .replace('./localize.js', './localize.mjs');
      const path = join(directory, `${name}.mjs`);
      await writeFile(path, source);
      for (const version of ['before', 'after']) await import(`${pathToFileURL(path)}?v=${version}`);
    }
    assert.deepEqual(globalThis.dictionaryVersions, ['?v=before', '?v=after']);
  } finally {
    delete globalThis.dictionaryVersions;
    await rm(directory, { recursive: true, force: true });
  }
});
