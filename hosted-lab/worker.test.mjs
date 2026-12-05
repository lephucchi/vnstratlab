import assert from 'node:assert/strict';
import { test } from 'node:test';
import worker from './worker.mjs';

const email = 'owner@example.com';
const ctx = { access: { getIdentity: async () => ({ email }) } };
const request = new Request('https://lab.example.com/');

test('denies requests without the verified owner identity before reading R2', async () => {
  const env = { OWNER_EMAIL: email, LAB: { get: () => assert.fail('unexpected R2 read') } };
  assert.equal((await worker.fetch(request, env, {})).status, 403);
  const stranger = { access: { getIdentity: async () => ({ email: 'other@example.com' }) } };
  assert.equal((await worker.fetch(request, env, stranger)).status, 403);
});

test('serves only the synthetic snapshot with private cache headers', async () => {
  const env = { OWNER_EMAIL: email, LAB: { get: async (key) => {
    assert.equal(key, 'private-lab/latest.json');
    return { size: 250, json: async () => ({
      source: 'synthetic', through: '<bad>', trials: 3,
      books: [{ book: 'short', date: '2026-12-04', equity: 11e6, cash_available: 11e6, positions_value: 0 }],
      selections: [{ horizon: 'short', status: 'hold_benchmark', benchmark_weight: 1 }],
    }) };
  } } };
  const response = await worker.fetch(request, env, ctx);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('Cache-Control'), 'private, no-store');
  const content = await response.text();
  assert.match(content, /Dữ liệu giả lập/);
  assert.match(content, /&lt;bad&gt;/);
  assert.match(content, /Giữ benchmark S17/);
});

test('rejects writes, unknown routes and oversized or real snapshots', async () => {
  const env = { OWNER_EMAIL: email, LAB: { get: async () => ({
    size: 128_001, json: () => assert.fail('unexpected read of oversized snapshot'),
  }) } };
  assert.equal((await worker.fetch(new Request(request, { method: 'POST' }), env, ctx)).status, 405);
  assert.equal((await worker.fetch(new Request('https://lab.example.com/raw'), env, ctx)).status, 404);
  assert.equal((await worker.fetch(request, env, ctx)).status, 503);
  env.LAB.get = async () => ({ size: 100, json: async () => ({ source: 'yahoo', books: [], selections: [] }) });
  assert.equal((await worker.fetch(request, env, ctx)).status, 503);
});
