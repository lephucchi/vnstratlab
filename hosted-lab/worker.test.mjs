import assert from 'node:assert/strict';
import { test } from 'node:test';
import worker from './worker.mjs';
import { assessDchart, scheduledSignals, signalPage } from './signals.mjs';

const email = 'owner@example.com';
const ctx = { access: { getIdentity: async () => ({ email }) } };
const request = new Request('https://lab.example.com/');

function signalBars(close, volume) {
  const start = Date.UTC(2025, 1, 20) / 1000;
  return {
    s: 'ok', t: Array.from({ length: 21 }, (_, i) => start + i * 86_400),
    c: [...Array(20).fill(10), close], v: [...Array(20).fill(1000), volume],
  };
}

test('requires volume confirmation and excludes the decision bar from both ranges', () => {
  const date = '2025-03-12';
  assert.equal(assessDchart('CII', signalBars(10.5, 1500), date).reason, 'unconfirmed_up');
  assert.equal(assessDchart('CII', signalBars(10.5, 1501), date).signal, 'add');
  assert.equal(assessDchart('REE', signalBars(9.5, 1501), date).signal, 'trim');
  const inside = assessDchart('REE', signalBars(10, 2000), date);
  assert.equal(inside.signal, 'hold');
  assert.equal(inside.upper, 10_000);
  assert.throws(() => assessDchart('REE', signalBars(9, 2000), date), /discontinuity/);
  assert.throws(() => assessDchart('REE', signalBars(10, 2000), '2025-03-13'), /incomplete/);
});

test('hides the current action for stale signals and leaves the timer inert by default', async () => {
  await scheduledSignals({ scheduledTime: Date.UTC(2025, 2, 12, 9) }, {});
  const signal = assessDchart('CII', signalBars(10.5, 2000), '2025-03-12');
  const env = { PORTFOLIO: { get: async () => ({ size: 200, json: async () => ({
    session: '2025-03-12', source: 'Fixture', signals: [signal],
  }) }) } };
  const active = await signalPage(env, {}, Date.UTC(2025, 2, 13, 8, 59));
  assert.match(await active.text(), /Cân nhắc mua thêm/);
  const stale = await signalPage(env, {}, Date.UTC(2025, 2, 13, 9));
  const page = await stale.text();
  assert.match(page, /Chờ phiên mới/);
  assert.doesNotMatch(page, /Cân nhắc mua thêm/);
});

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
const exampleRows = [
  { ticker: 'AAA', market: 'HOSE', boughtOn: '2025-01-02', cost: '4000000', shares: '1000', mark: '5000', target: '5000', volume: '1000' },
  { ticker: 'BBB', market: 'HNX', shares: '100', mark: '4500', reviewBelow: '5000' },
  { ticker: 'CCC', market: 'UPCOM', shares: '200', mark: '6500', volume: '10000' },
];

function submit(action, values = {}, origin = 'https://lab.example.com', rows = exampleRows) {
  const body = new URLSearchParams({ action, format: 'holdings', cash: '1000000', percent: '10', ...values });
  for (const row of rows) {
    for (const field of ['ticker', 'market', 'boughtOn', 'cost', 'shares', 'mark', 'reviewBelow', 'target', 'volume']) {
      body.append(field, row[field] ?? '');
    }
  }
  return new Request(portfolioUrl, {
    method: 'POST',
    headers: { Origin: origin },
    body,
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
  assert.match(body, /02\/01\/2025/);
  assert.match(body, /\+1\.000\.000[^<]+\+25/);
  assert.match(body, /Thanh khoản ước tính: 10 phiên/);
  assert.match(body, /Đạt mốc mục tiêu/);
  assert.match(body, /Chạm ngưỡng xem lại vị thế/);
  assert.match(body, /CCC <small>UPCoM/);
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
  assert.equal((await worker.fetch(submit('save', {}, 'https://lab.example.com', [{ ...exampleRows[0], boughtOn: '2025-02-30' }]), env, ctx)).status, 400);
  assert.equal((await worker.fetch(submit('save', { percent: '101' }), env, ctx)).status, 400);
  assert.equal((await worker.fetch(submit('save', { rows: 'x'.repeat(70_000) }), env, ctx)).status, 400);
  assert.equal((await worker.fetch(submit('save', { rows: 'HOSE,AAA,1,500,1' }), env, ctx)).status, 400);
  assert.equal((await worker.fetch(submit('save', { etag: '*' }), env, ctx)).status, 400);
});

test('preserves old holdings and supports a purchase with amount and date before pricing', async () => {
  const env = {
    OWNER_EMAIL: email,
    PORTFOLIO: { get: async () => ({ size: 150, httpEtag: '"legacy"', json: async () => ({
      cash: 42, participation: 1000, positions: [{ ticker: 'AAA', market: 'HOSE', shares: 100, mark: 5000, volume: null }],
    }) }) },
  };
  const previous = await worker.fetch(new Request(portfolioUrl), env, ctx);
  assert.match(await previous.text(), /<dd>500\.000[^<]+<\/dd>/);
  const unpriced = { ticker: 'AAA', market: 'HOSE', boughtOn: '2025-10-02', cost: '900000' };
  const preview = await worker.fetch(submit('preview', {}, 'https://lab.example.com', [unpriced, unpriced]), env, ctx);
  const content = await preview.text();
  assert.match(content, /1\.800\.000/);
  assert.match(content, /Cập nhật giá hiện tại/);
  assert.match(content, /Tài sản đã định giá/);
  const add = await worker.fetch(submit('add', {}, 'https://lab.example.com', [unpriced]), env, ctx);
  assert.match(await add.text(), /Khoản 2/);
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
