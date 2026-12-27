import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const root = new URL('../frontend/', import.meta.url);
const read = (path, encoding) => readFile(new URL(path, root), encoding);

test('the install shell and every declared PWA icon are shipped', async () => {
  const page = await read('index.html', 'utf8');
  const manifest = JSON.parse(await read('manifest.webmanifest', 'utf8'));
  const listeners = new Map();
  const cached = [];
  vm.runInNewContext(await read('sw.js', 'utf8'), {
    self: {
      addEventListener: (name, fn) => listeners.set(name, fn),
      skipWaiting() {},
    },
    caches: { open: async () => ({ addAll: (paths) => Promise.all(paths.map(async (path) => {
      await read(path === './' ? 'index.html' : path);
      cached.push(path);
    })) }) },
  });
  let install;
  listeners.get('install')({ waitUntil: (promise) => { install = promise; } });
  await install;
  assert.ok(cached.includes('index.html'));
  assert.ok(cached.includes('manifest.webmanifest'));

  const apple = page.match(/rel="apple-touch-icon" href="([^"]+)"/)[1];
  const appleIcon = await read(apple);
  assert.equal(appleIcon.readUInt32BE(16), 180);
  assert.equal(appleIcon.readUInt32BE(20), 180);
  for (const icon of manifest.icons) {
    const data = await read(icon.src);
    if (icon.type === 'image/png') {
      assert.equal(data.subarray(1, 4).toString(), 'PNG');
      assert.equal(`${data.readUInt32BE(16)}x${data.readUInt32BE(20)}`, icon.sizes);
    }
  }
  assert.ok(manifest.icons.some((icon) => icon.sizes === '192x192'));
  assert.ok(manifest.icons.some((icon) => icon.sizes === '512x512' && icon.purpose === 'maskable'));
});
