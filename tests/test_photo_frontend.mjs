import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const app = await readFile(new URL('../frontend/app.js', import.meta.url), 'utf8');
const net = await readFile(new URL('../frontend/net-v2.js', import.meta.url), 'utf8');
assert.doesNotMatch(app.slice(app.indexOf('async function shoot()'), app.indexOf('// 声の出口')), /setTimeout|createObjectURL/);
assert.match(app, /photo_id/);
assert.match(app, /api\/photo\//);

const { LinkV2 } = await import(`data:text/javascript;base64,${Buffer.from(net).toString('base64')}`);
const requests = [];
globalThis.fetch = async (path, options) => {
  requests.push([path, options.method, options.headers['X-Session'], options.signal]);
  return Response.json({ id: 'photo-1' });
};
const link = new LinkV2({});
const signal = new AbortController().signal;
assert.equal((await link.savePhoto(new Blob(), 'original-call', signal)).id, 'photo-1');
LinkV2.session = 'new-call';
await link.armPhoto('photo-1', 'original-call', signal);
await link.dropPhoto('photo-1', 'original-call');
assert.deepEqual(requests, [
  ['api/photo', 'POST', 'original-call', signal],
  ['api/photo/photo-1', 'PUT', 'original-call', signal],
  ['api/photo/photo-1', 'DELETE', 'original-call', undefined],
]);
