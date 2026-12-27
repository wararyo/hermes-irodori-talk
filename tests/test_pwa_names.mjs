import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const read = (name) => readFile(new URL(`../frontend/${name}`, import.meta.url), 'utf8');

test('AudioIO constructs the processor registered by the cached worklet', async () => {
  const worklet = await read('worklet.js');
  const processors = new Map();
  const audio = (await read('audio.js')).replace('export class AudioIO', 'class AudioIO');
  const AudioIO = vm.runInNewContext(
    `${audio}\nAudioIO`,
    {
      window: {}, navigator: { userAgent: '' },
      AudioWorkletNode: class {
        constructor(_context, name) {
          assert.equal(name, 'irodori-talk');
          assert.equal(processors.get(name)?.name, 'IrodoriTalkProcessor');
          this.port = {};
        }
        connect() {}
      },
    },
  );
  const io = new AudioIO({});
  io.ctx = {
    audioWorklet: { async addModule(name) {
      assert.equal(name, 'worklet.js');
      vm.runInNewContext(worklet, {
        AudioWorkletProcessor: class {},
        registerProcessor: (name, Processor) => processors.set(name, Processor),
      });
    } },
    createMediaStreamSource: () => ({ connect() {} }),
  };
  io.stream = { getAudioTracks: () => [{ addEventListener() {} }] };
  await io.connect();
  assert.equal(processors.size, 1);
});

test('the Android companion globals agree across page entry points', async () => {
  const page = await read('index.html');
  const dataset = {};
  const edges = new Map();
  const window = { IrodoriTalkApp: { top: () => 12, bottom: () => 16 }, location: { search: '?card' }, document: {
    body: { dataset }, documentElement: { style: { setProperty: (key, value) => edges.set(key, value) } },
  } };
  window.window = window;
  vm.runInNewContext(page.match(/<script>([\s\S]*?)<\/script>/)[1], window);
  assert.equal(dataset.mode, 'card');
  assert.deepEqual([...edges], [['--top', '12px'], ['--bottom', '16px']]);
  assert.match(await read('audio.js'), /window\.IrodoriTalkApp\?\.voice/);
  const app = await read('app.js');
  assert.match(app, /const app = window\.IrodoriTalkApp\b/);
  assert.match(app, /window\.irodoriTalk = \{ stop, place: setPlace \}/);
});

test('the worker caches the renamed shell together and retires the old generation', async () => {
  const events = new Map();
  const old = ['hermes-irodori-talk-shell-1'];
  const deleted = [];
  let assets, claimed = false;
  vm.runInNewContext(await read('sw.js'), {
    self: { addEventListener: (name, handler) => events.set(name, handler), skipWaiting() {},
      clients: { claim() { claimed = true; } } },
    caches: {
      async open(name) {
        assert.equal(name, 'hermes-irodori-talk-shell-2');
        old.push(name);
        return { async addAll(paths) { assets = paths; } };
      },
      async keys() { return old; },
      async delete(name) { deleted.push(name); },
    },
  });
  for (const event of ['install', 'activate']) {
    let done;
    events.get(event)({ waitUntil(promise) { done = promise; } });
    await done;
  }
  for (const path of ['index.html', 'app.js', 'audio.js', 'worklet.js']) assert.ok(assets.includes(path), path);
  assert.deepEqual(deleted, ['hermes-irodori-talk-shell-1']);
  assert.equal(claimed, true);
});
