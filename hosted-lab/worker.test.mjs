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

const portfolioUrl = 'https://lab.example.com/portfolio';
const exampleRows = ['HOSE,AAA,1000,5000,1000', 'HNX,BBB,100,4500,', 'UPCOM,CCC,200,6500,10000'].join('\n');

function submit(action, values = {}, origin = 'https://lab.example.com') {
  return new Request(portfolioUrl, {
    method: 'POST',
    headers: { Origin: origin },
    body: new URLSearchParams({ action, cash: '1000000', percent: '10', rows: exampleRows, ...values }),
  });
}

test('previews values and liquidity for all three markets without writing', async () => {
  const env = {
    OWNER_EMAIL: email,
    PORTFOLIO: { put: () => assert.fail('preview must not write') },
  };
  const response = await worker.fetch(submit('preview'), env, ctx);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('Cache-Control'), 'private, no-store');
  const body = await response.text();
  assert.match(body, /7\.750\.000/);
  assert.match(body, /AAA<\/th><td>HOSE<\/td><td>1\.000<\/td><td>5\.000\.000[^<]+<\/td><td>10<\/td>/);
  assert.match(body, /BBB<\/th><td>HNX.*Thiếu dữ liệu/);
  assert.match(body, /CCC<\/th><td>UPCoM/);
});

test('denies other origins and invalid portfolios before writing', async () => {
  const env = {
    OWNER_EMAIL: email,
    PORTFOLIO: {
      get: () => assert.fail('unexpected read'),
      put: () => assert.fail('unexpected write'),
    },
  };
  assert.equal((await worker.fetch(new Request(portfolioUrl), env, {})).status, 403);
  assert.equal((await worker.fetch(submit('save', {}, 'https://elsewhere.example.com'), env, ctx)).status, 403);
  assert.equal((await worker.fetch(submit('save', { rows: 'HOSE,AAA,1,500,1\nHOSE,AAA,2,500,2' }), env, ctx)).status, 400);
  assert.equal((await worker.fetch(submit('save', { percent: '101' }), env, ctx)).status, 400);
  assert.equal((await worker.fetch(submit('save', { rows: 'x'.repeat(35_000) }), env, ctx)).status, 400);
  assert.equal((await worker.fetch(submit('save', { etag: '*' }), env, ctx)).status, 400);
});

test('saves to the portfolio bucket with conditional writes and rejects conflicting edits', async () => {
  let saved;
  const env = {
    OWNER_EMAIL: email,
    LAB: { get: () => assert.fail('portfolio must not read the snapshot') },
    PORTFOLIO: {
      get: async (key) => {
        assert.equal(key, 'portfolio.json');
        return saved ? { size: saved.length, httpEtag: '"rev1"', json: async () => JSON.parse(saved) } : null;
      },
      put: async (key, body, { onlyIf }) => {
        assert.equal(key, 'portfolio.json');
        if (saved && onlyIf.get('If-Match') !== '"rev1"') return null;
        if (!saved) assert.equal(onlyIf.get('If-None-Match'), '*');
        saved = body;
        return { etag: 'rev1' };
      },
    },
  };
  const response = await worker.fetch(submit('save'), env, ctx);
  assert.equal(response.status, 303);
  assert.equal(response.headers.get('Location'), '/portfolio?saved=1');
  assert.equal(JSON.parse(saved).positions.length, 3);
  const initial = await worker.fetch(new Request(portfolioUrl), env, ctx);
  assert.match(await initial.text(), /name="etag" value="&quot;rev1&quot;"/);
  const stale = await worker.fetch(submit('save', { cash: '2' }), env, ctx);
  assert.equal(stale.status, 409);
  assert.equal(JSON.parse(saved).cash, 1_000_000);
  assert.equal((await worker.fetch(submit('save', { cash: '200', etag: '"rev1"' }), env, ctx)).status, 303);
  assert.equal(JSON.parse(saved).cash, 200);
});
